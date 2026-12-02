import json
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from videogen import generate, longform
from videogen.genvis import chain, cloudflare, usage
from videogen.longform import render
from videogen.longform.script import Line
from videogen.topics import Job


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    for k in ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN", "KAGGLE_USERNAME", "KAGGLE_KEY", "GENVIS_ORDER"):
        monkeypatch.delenv(k, raising=False)


def cf_on(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "a")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "t")


# ---------- Shorts: gateway wiring + budget ----------
def fake_openreels(captured, score):
    def run(cmd, env, cwd):
        captured.append((cmd, env))
        out = Path(cmd[cmd.index("-o") + 1])
        if "--dry-run" in cmd:
            d = out / "run1"
            d.mkdir(parents=True, exist_ok=True)
            (d / "score.json").write_text(json.dumps(score))
        else:
            d = out / "run1"
            (d / "assets").mkdir(parents=True, exist_ok=True)
            (d / "final.mp4").write_bytes(b"v")
            (d / "score.json").write_text(Path(cmd[cmd.index("--score") + 1]).read_text())
    return run


def score(types):
    return {"scenes": [{"visual_type": t, "script_line": f"line {i}", "visual_prompt": f"p{i}"} for i, t in enumerate(types)]}


def test_ai_short_uses_gateway_and_caps_to_budget(monkeypatch, tmp_path):
    cf_on(monkeypatch)
    monkeypatch.setenv("CF_DAILY_NEURONS", str(int(cloudflare.neuron_cost(768, 1152, 4) * 3 + 1)))   # budget for 3 images
    cap = []
    monkeypatch.setattr(generate, "_run", fake_openreels(cap, score(["ai_image", "ai_image", "text_card", "ai_image", "ai_image", "ai_image"])))
    monkeypatch.setattr(generate, "ground_score", lambda s, j: s)
    monkeypatch.setattr(generate, "refine_stock_queries", lambda s, t: s)
    monkeypatch.setattr(generate.postprocess, "finalize", lambda v, a=None, **k: (v, []))
    res = generate._generate(Job(category="c", topic="T", visuals="ai"), tmp_path, None)
    dry_cmd, dry_env = cap[0]
    assert dry_env["OPENAI_BASE_URL"].startswith("http://127.0.0.1:") and dry_env["OPENAI_API_KEY"] == "local"
    assert dry_cmd[dry_cmd.index("--image-provider") + 1] == "openai"
    assert not any(k.startswith("CLOUDFLARE_") for k in dry_env)                    # creds never reach OpenReels
    replay = json.loads(next(Path(res.run_dir.parent).glob("score.sanitized.json")).read_text())
    types = [s["visual_type"] for s in replay["scenes"]]
    assert 2 <= types.count("ai_image") <= 3 and "stock_video" in types        # capped at 3; golden rule may turn one into a text card
    import requests
    with pytest.raises(requests.ConnectionError):                                   # gateway shut down afterwards
        requests.get(dry_env["OPENAI_BASE_URL"] + "/models", timeout=2)


def test_ai_short_without_generator_falls_back_to_stock(monkeypatch, tmp_path):
    cap = []
    monkeypatch.setattr(generate, "_run", fake_openreels(cap, score(["ai_image", "stock_video", "ai_image"])))
    monkeypatch.setattr(generate, "ground_score", lambda s, j: s)
    monkeypatch.setattr(generate, "refine_stock_queries", lambda s, t: s)
    monkeypatch.setattr(generate.postprocess, "finalize", lambda v, a=None, **k: (v, []))
    res = generate._generate(Job(category="c", topic="T", visuals="mixed"), tmp_path, None)
    cmd, env = cap[0]
    assert "OPENAI_BASE_URL" not in env and cmd[cmd.index("--image-provider") + 1] == "gemini"
    replay = json.loads(next(Path(res.run_dir.parent).glob("score.sanitized.json")).read_text())
    assert "ai_image" not in [s["visual_type"] for s in replay["scenes"]]


def test_cloudflare_budget_shrinks_as_it_is_used(monkeypatch):
    cf_on(monkeypatch)
    monkeypatch.setenv("CF_DAILY_NEURONS", "1500")
    before = generate.ai_scene_budget(Job(category="c", topic="T", visuals="ai"))
    usage.add("cloudflare", "day", 1000)
    assert before == 5 and generate.ai_scene_budget(Job(category="c", topic="T", visuals="ai")) == 1
    assert generate.ai_scene_budget(Job(category="c", topic="T", visuals="stock")) == 0


# ---------- long-form visuals ----------
def lines(n=6):
    return [Line(f"sentence {i}.", f"q{i}", f"vivid scene {i}") for i in range(n)]


def test_make_visuals_modes_and_prompts(monkeypatch, tmp_path):
    seen = {}

    def fake_images(prompts, w, h, out):
        seen["prompts"], seen["size"] = prompts, (w, h)
        out.mkdir(parents=True, exist_ok=True)
        res = []
        for i, _ in enumerate(prompts):
            p = out / f"img_{i:03d}.png"
            p.write_bytes(b"x")
            res.append(p if i != 1 else None)                       # one failure: that line falls back to stock
        return res

    monkeypatch.setattr(chain, "configured", lambda: ["cloudflare"])
    monkeypatch.setattr(chain, "images", fake_images)
    monkeypatch.setattr(chain, "animate", lambda items, out: {i["id"]: Path(f"/m/{i['id']}.mp4") for i in items})
    job = Job(category="c", topic="T", visuals="ai", image_style="oil painting")
    vis = longform.make_visuals(job, lines(), tmp_path)
    assert seen["size"] == (1024, 576) and seen["prompts"][0].startswith("vivid scene 0. oil painting") and "no mockery" in seen["prompts"][0]
    assert sorted(vis) == [0, 2, 3, 4, 5] and 1 not in vis
    motion = [i for i, v in vis.items() if "motion" in v]
    assert motion == [0, 3] or len(motion) == 2                      # first and middle shot get hero clips
    mixed = longform.make_visuals(Job(category="c", topic="T", visuals="mixed"), lines(), tmp_path)
    assert all(i % 2 == 0 for i in mixed)
    assert longform.make_visuals(Job(category="c", topic="T", visuals="stock"), lines(), tmp_path) == {}
    monkeypatch.setattr(chain, "configured", lambda: [])
    assert longform.make_visuals(job, lines(), tmp_path) == {}       # nothing configured: stock fallback, no crash


# ---------- renderer (real ffmpeg) ----------
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def ff(*a):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *a], check=True)


@needs_ffmpeg
def test_kenburns_all_motions_and_pingpong(tmp_path):
    img = tmp_path / "a.png"
    Image.new("RGB", (1024, 576), (180, 90, 30)).save(img)
    from videogen import postprocess
    for idx in range(4):
        out = render.render_kenburns(img, 2.0, tmp_path / f"kb{idx}.mp4", 640, 360, 30, idx)
        info = postprocess.probe(out)
        assert (info["width"], info["height"]) == (640, 360) and abs(info["duration"] - 2.0) < 0.2
    clip = tmp_path / "c.mp4"
    ff("-f", "lavfi", "-i", "testsrc=s=320x180:r=24:d=2", "-pix_fmt", "yuv420p", str(clip))
    pp = render.pingpong(clip, tmp_path / "pp.mp4")
    assert abs(postprocess.probe(pp)["duration"] - 4.0) < 0.3


@needs_ffmpeg
def test_render_uses_generated_visuals_before_stock(tmp_path, monkeypatch):
    from videogen.longform import voice
    from videogen.longform.script import Script, Section
    monkeypatch.setenv("LONGFORM_RES", "640x360")
    monkeypatch.setenv("LONGFORM_PRESET", "ultrafast")
    img = tmp_path / "a.png"
    Image.new("RGB", (1024, 576), (20, 90, 160)).save(img)
    audio = []
    for i in range(3):
        a = tmp_path / f"a{i}.wav"
        ff("-f", "lavfi", "-i", "sine=f=300:d=1.2", "-ar", "24000", "-ac", "1", "-c:a", "pcm_f32le", str(a))
        audio.append(a)

    class Stock:
        calls = 0

        def pick(self, q, need, fallback=""):
            Stock.calls += 1
            return None, "x"

    script = Script(["T"], "T", "p", [], "mysterious_ambient", [
        Section("cold_open", "Cold open", [Line("one.", "q"), Line("two.", "q"), Line("three.", "q")])])
    res = render.render(script, audio, Stock(), tmp_path / "out", with_music=False, visuals={0: {"image": img}, 2: {"image": img}})
    assert Stock.calls == 1 and abs(res.duration - 3 * 1.2) < 0.2    # only line 1 used stock (-> text card)
    assert res.video.exists()
