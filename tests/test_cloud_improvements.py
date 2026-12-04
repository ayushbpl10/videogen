import json
import time
from pathlib import Path
from unittest.mock import MagicMock
from urllib.error import HTTPError

import pytest

from videogen import archetypes, dashboard, nativeshort as ns
from videogen.genvis import ProviderExhausted, chain, nereo, usage
from videogen.longform import cards, render as lf_render
from videogen.topics import Job


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    for k in ("NEREO_API_KEY", "NEREO_DAILY_BUDGET_USD", "NEREO_IMAGE_MODEL", "GENVIS_ORDER"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


# ---------------- archetypes ----------------
def test_detect_archetype_matches_keywords():
    assert archetypes.detect_archetype("Karna's vow and moral duty").key == "dharma_sankat"
    assert archetypes.detect_archetype("The curse of Parashurama and destiny").key == "shaap_vardaan"
    assert archetypes.detect_archetype("Abhimanyu fought bravely in battle").key == "veer_gatha"
    assert archetypes.detect_archetype("Yaksha Prashna: 4 questions of wisdom").key == "rahasya_bodh"
    assert archetypes.detect_archetype("Random story without keywords").key == "dharma_sankat"


def test_prompt_guidance_en_and_hi():
    arch = archetypes.EPIC_ARCHETYPES["dharma_sankat"]
    en = archetypes.prompt_guidance(arch, "en")
    assert "Narrative Archetype" in en and "Moral Dilemma" in en and "Dharma" in en
    hi = archetypes.prompt_guidance(arch, "hi")
    assert "कथा विधा" in hi and "धर्म संकट" in hi


# ---------------- nereo image generation ----------------
def test_nereo_configured_and_budget(monkeypatch):
    assert not nereo.configured()
    with pytest.raises(ProviderExhausted, match="NEREO_API_KEY not set"):
        nereo.generate("prompt")
    monkeypatch.setenv("NEREO_API_KEY", "nk")
    assert nereo.configured()
    assert nereo.budget_usd() == 0.50
    monkeypatch.setenv("NEREO_DAILY_BUDGET_USD", "1.25")
    assert nereo.budget_usd() == 1.25
    usage.add("nereo", "day", 1.50)
    with pytest.raises(ProviderExhausted, match="daily budget limit reached"):
        nereo.generate("prompt")


def test_nereo_generate_success_and_aspect_ratios(monkeypatch):
    monkeypatch.setenv("NEREO_API_KEY", "nk")
    calls = []

    def mock_post(url, headers, json, timeout):
        calls.append(json)
        r = MagicMock(status_code=200, ok=True)
        r.json.return_value = {"status_url": "https://api.nereo.io/status/123"}
        return r

    def mock_get(url, headers=None, timeout=None):
        r = MagicMock(status_code=200, ok=True)
        if "status" in url:
            r.json.return_value = {"status": "completed", "outputs": [{"url": "https://cdn.example.com/img.png"}]}
        else:
            r.content = b"\x89PNGnereo"
        return r

    monkeypatch.setattr(nereo.requests, "post", mock_post)
    monkeypatch.setattr(nereo.requests, "get", mock_get)
    monkeypatch.setattr(nereo.time, "sleep", lambda s: None)

    # vertical
    png = nereo.generate("Rama in forest", 768, 1152)
    assert png == b"\x89PNGnereo"
    assert calls[0]["aspect_ratio"] == "9:16"

    # landscape
    png_land = nereo.generate("Rama in forest", 1280, 720)
    assert calls[1]["aspect_ratio"] == "16:9"

    # square
    png_sq = nereo.generate("Rama in forest", 512, 512)
    assert calls[2]["aspect_ratio"] == "1:1"
    assert nereo.spent_today() > 0


def test_nereo_error_handling(monkeypatch):
    monkeypatch.setenv("NEREO_API_KEY", "nk")
    r_bad = MagicMock(status_code=402, ok=False, text="INSUFFICIENT_BALANCE")
    monkeypatch.setattr(nereo.requests, "post", lambda *a, **k: r_bad)
    with pytest.raises(ProviderExhausted, match="insufficient balance"):
        nereo.generate("prompt")

    r_500 = MagicMock(status_code=500, ok=False, text="server error")
    monkeypatch.setattr(nereo.requests, "post", lambda *a, **k: r_500)
    with pytest.raises(RuntimeError, match="HTTP 500"):
        nereo.generate("prompt")

    r_no_url = MagicMock(status_code=200, ok=True)
    r_no_url.json.return_value = {}
    monkeypatch.setattr(nereo.requests, "post", lambda *a, **k: r_no_url)
    with pytest.raises(RuntimeError, match="returned no status_url"):
        nereo.generate("prompt")


def test_nereo_poll_failure_and_timeout(monkeypatch):
    monkeypatch.setenv("NEREO_API_KEY", "nk")
    r_ok = MagicMock(status_code=200, ok=True)
    r_ok.json.return_value = {"status_url": "https://api.nereo.io/status/123"}
    monkeypatch.setattr(nereo.requests, "post", lambda *a, **k: r_ok)
    monkeypatch.setattr(nereo.time, "sleep", lambda s: None)

    # status: failed
    r_fail = MagicMock(status_code=200, ok=True)
    r_fail.json.return_value = {"status": "failed", "error": "nsfw detected"}
    monkeypatch.setattr(nereo.requests, "get", lambda *a, **k: r_fail)
    with pytest.raises(RuntimeError, match="nsfw detected"):
        nereo.generate("prompt")

    # status: failed with insufficient balance
    r_fail_bal = MagicMock(status_code=200, ok=True)
    r_fail_bal.json.return_value = {"status": "failed", "error": {"code": "INSUFFICIENT_BALANCE"}}
    monkeypatch.setattr(nereo.requests, "get", lambda *a, **k: r_fail_bal)
    with pytest.raises(ProviderExhausted, match="insufficient balance"):
        nereo.generate("prompt")

    # timeout
    calls_t = iter([0.0, 0.0, 70.0])
    monkeypatch.setattr(nereo.time, "time", lambda: next(calls_t))
    r_queued = MagicMock(status_code=200, ok=True)
    r_queued.json.return_value = {"status": "queued"}
    monkeypatch.setattr(nereo.requests, "get", lambda *a, **k: r_queued)
    with pytest.raises(RuntimeError, match="timed out"):
        nereo.generate("prompt")


def test_chain_order_includes_nereo(monkeypatch, tmp_path):
    monkeypatch.setenv("NEREO_API_KEY", "nk")
    assert "nereo" in chain.order()
    assert "nereo" in chain.configured()
    assert chain.sync_images_available(768, 1152) > 0


# ---------------- cards & thumbnails ----------------
def test_font_devanagari_and_fallback(tmp_path):
    f_latin = cards.font(24, "Hello world")
    f_dev = cards.font(24, "नमस्ते")
    assert f_latin is not None and f_dev is not None


def test_short_thumbnail_generation(tmp_path):
    out = tmp_path / "short_thumb.jpg"
    cards.short_thumbnail(out, "युधिष्ठिर का धर्म संकट", None, 540, 960)
    assert out.exists() and out.stat().st_size > 1000

    # with background
    from PIL import Image
    bg = tmp_path / "bg.png"
    Image.new("RGB", (300, 300), (40, 60, 100)).save(bg)
    out2 = tmp_path / "short_thumb2.jpg"
    cards.short_thumbnail(out2, "EPIC BATTLE", bg, 540, 960)
    assert out2.exists() and out2.stat().st_size > 1000


# ---------------- ken burns 6 motions & audio mastering ----------------
def test_kenburns_has_six_motions(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(lf_render, "_ff", lambda *a: calls.append(a))
    monkeypatch.setattr(lf_render, "_encode_args", lambda: ["-c:v", "libx264"])
    img = tmp_path / "i.png"
    img.write_bytes(b"x")
    for i in range(6):
        lf_render.render_kenburns(img, 2.0, tmp_path / f"o{i}.mp4", 640, 360, 30, i)
    # verify idx % 6 rotates across all 6 motions
    assert len(calls) == 6
    vf_list = [c[c.index("-vf") + 1] for c in calls]
    assert len(set(vf_list)) == 6


def test_audio_mixing_includes_voice_eq(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(lf_render, "_ff", lambda *a: calls.append(a))
    monkeypatch.setattr(lf_render, "_music", lambda mood: Path("/m.mp3"))
    monkeypatch.setattr(lf_render, "_concat", lambda *a: None)
    monkeypatch.setattr(lf_render.cards, "extract_frame", lambda *a: None)
    monkeypatch.setattr(lf_render, "write_srt", lambda *a: Path("/srt"))

    from videogen.longform.script import Line, Script, Section
    sc = Script(["T"], "Thumb", "P", [], "epic_cinematic", [Section("cold_open", "O", [Line("hello")])])
    seg = lf_render.Segment(2.0, tmp_path / "a.wav", tmp_path / "v.mp4", "hello")
    monkeypatch.setattr(lf_render.voice, "duration", lambda p: 2.0)
    monkeypatch.setattr(lf_render, "render_kenburns", lambda *a: Path("/v.mp4"))

    lf_render.render(sc, [tmp_path / "a.wav"], MagicMock(), tmp_path, with_music=True, visuals={0: {"image": Path("/i.png")}})
    cmd = " ".join(map(str, calls[-1]))
    assert "highpass=f=80" in cmd and "equalizer=f=3200" in cmd and "sidechaincompress" in cmd

    # without music
    calls.clear()
    lf_render.render(sc, [tmp_path / "a.wav"], MagicMock(), tmp_path, with_music=False, visuals={0: {"image": Path("/i.png")}})
    cmd_no_music = " ".join(map(str, calls[-1]))
    assert "highpass=f=80" in cmd_no_music and "equalizer=f=3200" in cmd_no_music and "sidechaincompress" not in cmd_no_music


def test_chain_images_via_nereo_success_and_failure(monkeypatch, tmp_path):
    monkeypatch.setenv("GENVIS_ORDER", "nereo")
    monkeypatch.setenv("NEREO_API_KEY", "nk")
    calls = []

    def fake_gen(prompt, w, h):
        calls.append(prompt)
        if "bad" in prompt:
            raise ValueError("bad prompt")
        return b"\x89PNGnereo"

    monkeypatch.setattr(nereo, "generate", fake_gen)
    res = chain.images(["good", "bad"], 768, 1152, tmp_path)
    assert res[0] == tmp_path / "img_000.png" and res[0].read_bytes() == b"\x89PNGnereo"
    assert res[1] is None


def test_nereo_poll_transient_error_and_bad_outputs(monkeypatch):
    monkeypatch.setenv("NEREO_API_KEY", "nk")
    r_ok = MagicMock(status_code=200, ok=True)
    r_ok.json.return_value = {"status_url": "https://api.nereo.io/status/123"}
    monkeypatch.setattr(nereo.requests, "post", lambda *a, **k: r_ok)
    monkeypatch.setattr(nereo.time, "sleep", lambda s: None)

    # 1. transient error on poll, then completed
    r_retry = MagicMock(status_code=500, ok=False)
    r_done = MagicMock(status_code=200, ok=True)
    r_done.json.return_value = {"status": "completed", "outputs": [{"url": "https://cdn.example.com/img.png"}]}
    r_img = MagicMock(status_code=200, ok=True, content=b"\x89PNG")
    monkeypatch.setattr(nereo.requests, "get", MagicMock(side_effect=[r_retry, r_done, r_img]))
    assert nereo.generate("prompt") == b"\x89PNG"

    # 2. completed with no output url
    r_empty = MagicMock(status_code=200, ok=True)
    r_empty.json.return_value = {"status": "completed", "outputs": []}
    monkeypatch.setattr(nereo.requests, "get", MagicMock(return_value=r_empty))
    with pytest.raises(RuntimeError, match="returned no output URL"):
        nereo.generate("prompt")

    # 3. failed image download
    r_bad_dl = MagicMock(status_code=404, ok=False)
    monkeypatch.setattr(nereo.requests, "get", MagicMock(side_effect=[r_done, r_bad_dl]))
    with pytest.raises(RuntimeError, match="failed to download Nereo output image"):
        nereo.generate("prompt")


def test_produce_short_passes_thumbnail_when_present(monkeypatch, tmp_path):
    from videogen import generate as gen_mod, pipeline
    from videogen.metadata import Metadata
    video = tmp_path / "final.mp4"
    video.write_bytes(b"v")
    thumb = tmp_path / "thumbnail.jpg"
    thumb.write_bytes(b"t")

    fake_res = gen_mod.Result(video=video, score={"scenes": [{"script_line": "hello"}]}, run_dir=tmp_path)
    monkeypatch.setattr(gen_mod, "generate_video", lambda job, runs: fake_res)
    monkeypatch.setattr(pipeline.metadata, "generate_metadata", lambda j, s: Metadata("Title", "Desc", []))
    monkeypatch.setattr(pipeline.safety, "vet_metadata", lambda m, t, l, kids=False: m)

    job = Job(category="c", topic="Topic", format="short")
    v, meta, hook, dur, opts, q, st = pipeline._produce(job, tmp_path / "runs")
    assert opts.get("youtube", {}).get("thumbnail") == str(thumb)


# ---------------- pollinations image generation ----------------
def test_pollinations_configured_and_generate(monkeypatch):
    from videogen.genvis import pollinations
    monkeypatch.setenv("POLLINATIONS_ENABLED", "true")
    assert pollinations.configured()
    monkeypatch.setenv("POLLINATIONS_ENABLED", "false")
    assert not pollinations.configured()
    with pytest.raises(ProviderExhausted, match="disabled via POLLINATIONS_ENABLED"):
        pollinations.generate("prompt")

    monkeypatch.setenv("POLLINATIONS_ENABLED", "true")
    # success
    mock_resp = MagicMock()
    mock_resp.status = 200
    mock_resp.read.return_value = b"\xff\xd8\xff" + b"x" * 2500
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = None
    monkeypatch.setattr(pollinations, "urlopen", lambda *a, **k: mock_resp)

    data = pollinations.generate("Rama in forest", 768, 1152)
    assert data.startswith(b"\xff\xd8\xff")
    assert usage.get("pollinations", "day") == 1

    # short invalid image
    mock_resp_short = MagicMock()
    mock_resp_short.status = 200
    mock_resp_short.read.return_value = b"short"
    mock_resp_short.__enter__.return_value = mock_resp_short
    mock_resp_short.__exit__.return_value = None
    monkeypatch.setattr(pollinations, "urlopen", lambda *a, **k: mock_resp_short)
    with pytest.raises(RuntimeError, match="invalid or empty"):
        pollinations.generate("prompt")

    # 503 Service Unavailable -> ProviderExhausted
    def mock_503(*a, **k):
        raise HTTPError("url", 503, "Service Unavailable", {}, None)
    monkeypatch.setattr(pollinations, "urlopen", mock_503)
    with pytest.raises(ProviderExhausted, match="Pollinations unavailable"):
        pollinations.generate("prompt")
    assert usage.is_exhausted("pollinations", "day")

    # already exhausted
    with pytest.raises(ProviderExhausted, match="daily pollinations quota reached"):
        pollinations.generate("prompt")

    # other HTTP error
    monkeypatch.setattr(usage, "is_exhausted", lambda *a: False)
    def mock_400(*a, **k):
        raise HTTPError("url", 400, "Bad Request", {}, None)
    monkeypatch.setattr(pollinations, "urlopen", mock_400)
    with pytest.raises(RuntimeError, match="HTTP 400"):
        pollinations.generate("prompt")

    # model fallback: flux fails with 503, turbo succeeds
    monkeypatch.setenv("POLLINATIONS_MODEL", "flux")
    calls_url = []
    def mock_flux_to_turbo(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        calls_url.append(url)
        if "model=flux" in url:
            raise HTTPError(url, 503, "Flux busy", {}, None)
        return mock_resp
    monkeypatch.setattr(pollinations, "urlopen", mock_flux_to_turbo)
    d_fb = pollinations.generate("Rama", 768, 1152)
    assert d_fb.startswith(b"\xff\xd8\xff")
    assert any("model=flux" in u for u in calls_url) and any("model=turbo" in u for u in calls_url)

    # connection exception
    monkeypatch.setattr(pollinations, "urlopen", MagicMock(side_effect=ConnectionResetError("reset")))
    with pytest.raises(ProviderExhausted, match="Pollinations unavailable"):
        pollinations.generate("prompt")


def test_chain_order_includes_pollinations(monkeypatch, tmp_path):
    monkeypatch.setenv("POLLINATIONS_ENABLED", "true")
    assert "pollinations" in chain.order()
    assert "pollinations" in chain.configured()

    # chain.images using pollinations
    monkeypatch.setenv("GENVIS_ORDER", "pollinations")
    calls = []
    def fake_pol_gen(prompt, w, h):
        calls.append(prompt)
        if "bad" in prompt:
            raise RuntimeError("pol failed")
        return b"\xff\xd8\xff" + b"x" * 2500

    from videogen.genvis import pollinations
    monkeypatch.setattr(pollinations, "generate", fake_pol_gen)
    res = chain.images(["good", "bad"], 768, 1152, tmp_path)
    assert res[0] is not None and res[1] is None


def test_pollinations_non_200_status(monkeypatch):
    from videogen.genvis import pollinations
    monkeypatch.setenv("POLLINATIONS_ENABLED", "true")
    mock_resp = MagicMock()
    mock_resp.status = 500
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = None
    monkeypatch.setattr(pollinations, "urlopen", lambda *a, **k: mock_resp)
    with pytest.raises(RuntimeError, match="Pollinations HTTP 500"):
        pollinations.generate("prompt")


def test_chain_images_pollinations_and_nereo_exhaustion(monkeypatch, tmp_path):
    from videogen.genvis import pollinations
    monkeypatch.setenv("POLLINATIONS_ENABLED", "true")
    monkeypatch.setenv("GENVIS_ORDER", "pollinations,nereo")
    monkeypatch.setattr(pollinations, "generate", MagicMock(side_effect=ProviderExhausted("pollinations", "quota")))
    monkeypatch.setattr(nereo, "configured", lambda: True)
    monkeypatch.setattr(nereo, "generate", MagicMock(side_effect=ProviderExhausted("nereo", "quota")))
    res = chain.images(["p1"], 768, 1152, tmp_path)
    assert res == [None]
