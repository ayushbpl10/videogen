import json
import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from videogen import analytics, dashboard, generate, metadata as md, pipeline
from videogen.genvis import ProviderExhausted, chain, cloudflare, gateway, kaggle_gpu, usage
from videogen.metadata import Metadata
from videogen.topics import Job, State


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    for k in ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN", "KAGGLE_USERNAME", "KAGGLE_KEY", "KAGGLE_API_TOKEN", "LLM_PROVIDER",
              "LLM_BASE_URL", "GROQ_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEY", "TEXT_LLM_PROVIDER", "OPENREELS_LLM_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(kaggle_gpu, "_QUOTA_CACHE", {"at": 1e18, "hours": None})


# ---------- dashboard ----------
def test_children_that_vanish_are_skipped(monkeypatch):
    import psutil
    kid = MagicMock()
    kid.name.side_effect = psutil.NoSuchProcess(1)
    monkeypatch.setattr(psutil.Process, "children", lambda self, recursive=False: [kid])
    assert dashboard.system_metrics()["children"] == []


# ---------- generate ----------
def test_direction_and_cli_args_cover_every_option(monkeypatch):
    job = Job(category="c", topic="T", direction="be gentle", archetype="warm_editorial", pacing="fast", music=False)
    assert "## Direction\nbe gentle" in generate.build_direction(job)
    monkeypatch.setenv("LLM_BASE_URL", "http://llm")
    monkeypatch.setenv("SEARCH_PROVIDER", "tavily")
    monkeypatch.setenv("STOCK_VERIFY", "true")
    args = generate._cli_args(job, Path("/o"), "m1")
    for pair in (["--llm-base-url", "http://llm"], ["--search-provider", "tavily"], ["--archetype", "warm_editorial"],
                 ["--pacing", "fast"], ["--llm-model", "m1"]):
        assert any(args[i:i + 2] == pair for i in range(len(args)))
    assert "--no-music" in args and "--stock-verify" in args and "--verification-model" in args


def test_fallback_model_only_for_gemini(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai-compatible")
    assert generate.fallback_model() is None


def test_refine_stock_queries_returns_early_without_stock_scenes():
    score = {"scenes": [{"visual_type": "ai_image", "visual_prompt": "x", "script_line": "y"}]}
    assert generate.refine_stock_queries(score, "T") is score


def test_run_and_run_dir_errors(monkeypatch, tmp_path):
    monkeypatch.setattr(generate.subprocess, "run", lambda *a, **k: MagicMock(returncode=3))
    with pytest.raises(RuntimeError, match="exited with code 3"):
        generate._run(["x"], {}, str(tmp_path))
    with pytest.raises(RuntimeError, match="no run directory"):
        generate._find_run_dir(tmp_path)


def generate_rig(monkeypatch, tmp_path, make_final):
    def fake_run(cmd, env, cwd):
        out = Path(cmd[cmd.index("-o") + 1])
        d = out / "run1"
        d.mkdir(parents=True, exist_ok=True)
        if "--dry-run" in cmd:
            (d / "score.json").write_text(json.dumps({"scenes": [{"visual_type": "stock_video", "script_line": "a", "visual_prompt": "p"}]}))
        elif make_final:
            (d / "final.mp4").write_bytes(b"v")
            (d / "score.json").write_text(json.dumps({"scenes": []}))
    monkeypatch.setattr(generate, "_run", fake_run)
    monkeypatch.setattr(generate, "ground_score", lambda s, j: s)
    monkeypatch.setattr(generate, "refine_stock_queries", lambda s, t: s)
    monkeypatch.setenv("PEXELS_API_KEY", "k")


def test_generate_without_final_video_fails_clearly(monkeypatch, tmp_path):
    generate_rig(monkeypatch, tmp_path, make_final=False)
    with pytest.raises(RuntimeError, match="no final.mp4"):
        generate._generate(Job(category="c", topic="T", visuals="stock"), tmp_path, None)


def test_generate_logs_compliance_issues(monkeypatch, tmp_path, caplog):
    generate_rig(monkeypatch, tmp_path, make_final=True)
    monkeypatch.setattr(generate.postprocess, "finalize", lambda v, a=None, **k: (v, ["pixel format yuvj420p"]))
    with caplog.at_level("WARNING"):
        generate._generate(Job(category="c", topic="T", visuals="stock"), tmp_path, None)
    assert "compliance: pixel format yuvj420p" in caplog.text


# ---------- metadata ----------
def test_custom_backend_with_and_without_key(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai-compatible")
    monkeypatch.setenv("LLM_BASE_URL", "http://llm/v1/")
    monkeypatch.setenv("LLM_MODEL", "m")
    assert md.backends() == [("custom", "http://llm/v1", "m", {})]
    monkeypatch.setenv("OPENREELS_LLM_API_KEY", "k")
    assert md.backends()[0][3] == {"Authorization": "Bearer k"}


def reply(status=200, content="ok", headers=None, text=""):
    r = MagicMock(status_code=status, ok=status < 300, headers=headers or {}, text=text)
    r.json.return_value = {"choices": [{"message": {"content": content}}]}
    return r


def test_chat_edge_cases(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "k")
    monkeypatch.setattr(md.time, "sleep", lambda s: None)
    post = MagicMock(return_value=reply(content="hello"))
    monkeypatch.setattr(md.requests, "post", post)
    assert md.chat("p", max_tokens=77) == "hello" and post.call_args.kwargs["json"]["max_tokens"] == 77   # non-Groq max_tokens
    monkeypatch.setattr(md.requests, "post", MagicMock(side_effect=[reply(429, headers={"retry-after": "abc"}), reply(content="after")]))
    assert md.chat("p") == "after"                                                                           # unparsable Retry-After
    monkeypatch.setattr(md.requests, "post", MagicMock(return_value=reply(content="  ")))
    with pytest.raises(RuntimeError, match="empty reply"):
        md.chat("p")
    monkeypatch.setattr(md.requests, "post", MagicMock(return_value=reply(400)))
    with pytest.raises(requests.HTTPError, match="400"):
        md.chat("p")


def test_extract_json_requires_json():
    assert md.extract_json('noise {"a": 1} tail') == {"a": 1}
    with pytest.raises(ValueError, match="no JSON"):
        md.extract_json("just words")


def test_generate_metadata_llm_path_and_fallback(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "k")
    job = Job(category="c", topic="Topic", hashtags=["mine"], link="https://youtu.be/x")
    score = {"scenes": [{"script_line": "line one"}]}
    monkeypatch.setattr(md, "chat", lambda *a, **k: json.dumps({"title": "A Title", "ig_hook": "Hook", "description": "Desc", "hashtags": ["Epic", "epic"]}))
    m = md.generate_metadata(job, score)
    assert m.title == "A Title" and m.ig_hook == "Hook" and "Full video: https://youtu.be/x" in m.description and "mine" in m.hashtags
    # hashtags as string or invalid type
    monkeypatch.setattr(md, "chat", lambda *a, **k: json.dumps({"title": "T", "description": "D", "hashtags": "#epic, #mythology"}))
    m2 = md.generate_metadata(job, score)
    assert "epic" in m2.hashtags and "mythology" in m2.hashtags
    monkeypatch.setattr(md, "chat", lambda *a, **k: json.dumps({"title": "T", "description": "D", "hashtags": 123}))
    assert md.generate_metadata(job, score).title == "T"
    monkeypatch.setattr(md, "chat", lambda *a, **k: "not json")
    assert md.generate_metadata(job, score).title == "Topic"


# ---------- pipeline ----------
def test_cleanup_runs_protects_the_active_run(tmp_path):
    runs = tmp_path / "runs"
    dirs = []
    for i in range(3):
        d = runs / f"r{i}"
        d.mkdir(parents=True)
        os.utime(d, (1000 + i, 1000 + i))
        dirs.append(d)
    pipeline._cleanup_runs(runs, keep=1, protect=dirs[0])
    assert dirs[0].exists() and not dirs[1].exists() and dirs[2].exists()


def test_collect_metrics_delegates(monkeypatch):
    monkeypatch.setattr(analytics, "collect", lambda state: 4)
    assert pipeline.collect_metrics() == 4


def test_queued_short_is_used_before_the_rotation(tmp_path, monkeypatch):
    (tmp_path / "t.yaml").write_text("categories:\n  a: {topics: [A1]}\n")
    st = State(tmp_path / "data" / "state.json")
    st.data["queue"] = [{"category": "a", "entry": {"topic": "From a long video", "link": "https://youtu.be/x"}}]
    st.save()
    video = tmp_path / "v.mp4"
    video.write_bytes(b"v")
    monkeypatch.setenv("PEXELS_API_KEY", "k")
    monkeypatch.setattr(generate, "generate_video", lambda job, runs: generate.Result(video, {"scenes": [{"script_line": "h"}]}, tmp_path))
    monkeypatch.setattr(pipeline.metadata, "generate_metadata", lambda j, s: Metadata("T", "D", []))
    res = pipeline.run_once(str(tmp_path / "t.yaml"), upload=False)
    assert res["job"]["topic"] == "From a long video"
    after = State(tmp_path / "data" / "state.json")
    assert after.data["queue"] == [] and after.data["used"] == {}


# ---------- genvis ----------
def test_chain_stops_when_everything_is_done_and_survives_provider_errors(monkeypatch, tmp_path):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "a")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "t")
    monkeypatch.setenv("KAGGLE_USERNAME", "u")
    monkeypatch.setenv("KAGGLE_KEY", "k")
    monkeypatch.setattr(kaggle_gpu.shutil, "which", lambda n: "/bin/kaggle")
    monkeypatch.setattr(chain.cloudflare, "generate", lambda p, w, h, steps=4: b"png")
    boom = MagicMock(side_effect=AssertionError("kaggle must not run when nothing is left"))
    monkeypatch.setattr(chain.kaggle_gpu, "images", boom)
    assert all(chain.images(["a", "b"], 512, 512, tmp_path))
    assert not boom.called
    monkeypatch.setattr(chain.cloudflare, "generate", lambda *a, **k: (_ for _ in ()).throw(ProviderExhausted("cloudflare")))
    monkeypatch.setattr(chain.pollinations, "generate", lambda *a, **k: (_ for _ in ()).throw(ProviderExhausted("pollinations")))
    monkeypatch.setattr(chain.kaggle_gpu, "images", MagicMock(side_effect=RuntimeError("kernel crashed")))
    assert chain.images(["a"], 512, 512, tmp_path / "b") == [None]
    monkeypatch.setattr(chain.kaggle_gpu, "animate", MagicMock(side_effect=ProviderExhausted("kaggle", "weekly")))
    assert chain.animate([{"id": "m"}], tmp_path) == {}


def test_cloudflare_http_and_payload_errors(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "a")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "t")

    def resp(status, body=None, text=""):
        r = MagicMock(status_code=status, ok=status < 300, text=text)
        r.json.return_value = body or {}
        return r
    monkeypatch.setattr(cloudflare.requests, "post", MagicMock(return_value=resp(500, text="server on fire")))
    with pytest.raises(RuntimeError, match="HTTP 500"):
        cloudflare.generate("x")
    monkeypatch.setattr(cloudflare.requests, "post", MagicMock(return_value=resp(200, {"success": False, "errors": ["bad"]})))
    with pytest.raises(RuntimeError, match="Cloudflare Workers AI error"):
        cloudflare.generate("x")
    monkeypatch.setattr(cloudflare.requests, "post", MagicMock(return_value=resp(200, {"success": True, "result": {}})))
    with pytest.raises(RuntimeError, match="error"):
        cloudflare.generate("x")
    assert usage.get("cloudflare", "day") == 0                                                # failures cost nothing


def test_gateway_404_and_500(monkeypatch):
    server, url = gateway.start()
    try:
        assert requests.post(url + "/chat/completions", json={}, timeout=5).status_code == 404
        monkeypatch.setattr(gateway.cloudflare, "generate", lambda *a, **k: (_ for _ in ()).throw(ValueError("boom")))
        r = requests.post(url + "/images/generations", json={"prompt": "x"}, timeout=5)
        assert r.status_code == 500 and "boom" in r.json()["error"]["message"]
    finally:
        server.shutdown()


# ---------- kaggle ----------
def test_kaggle_cli_wrapper_and_username(monkeypatch):
    run = MagicMock(return_value=MagicMock(stdout="out ", stderr="err", returncode=0))
    monkeypatch.setattr(kaggle_gpu.subprocess, "run", run)
    assert kaggle_gpu._kaggle("quota") == "out err" and run.call_args.args[0] == ["kaggle", "quota"]
    run.return_value = MagicMock(stdout=None, stderr="bad", returncode=2)
    with pytest.raises(RuntimeError, match="failed \\(2\\)"):
        kaggle_gpu._kaggle("kernels", "push")
    assert kaggle_gpu._kaggle("kernels", "push", check=False) == "bad"
    monkeypatch.setenv("KAGGLE_USERNAME", "me")
    assert kaggle_gpu._username() == "me"
    monkeypatch.delenv("KAGGLE_USERNAME")
    monkeypatch.setattr(kaggle_gpu, "_kaggle", lambda *a, **k: "- auth_method: X\n- username: graphicdesigner12\n")
    assert kaggle_gpu._username() == "graphicdesigner12"
    monkeypatch.setattr(kaggle_gpu, "_kaggle", lambda *a, **k: "nothing useful")
    with pytest.raises(RuntimeError, match="cannot determine"):
        kaggle_gpu._username()


def kg_run(monkeypatch, push, status_word, files=None):
    monkeypatch.setenv("KAGGLE_USERNAME", "me")
    monkeypatch.setenv("KAGGLE_KEY", "k")
    monkeypatch.setattr(kaggle_gpu.shutil, "which", lambda n: "/bin/kaggle")
    monkeypatch.setattr(kaggle_gpu.time, "sleep", lambda s: None)

    def run(*args, check=True, timeout=600):
        if args[:2] == ("kernels", "push"):
            return push
        if args[:2] == ("kernels", "status"):
            return f'"KernelWorkerStatus.{status_word}"'
        if args[:2] == ("kernels", "output") and files is not None:
            (Path(args[args.index("-p") + 1]) / "status.json").write_text(json.dumps(files))
        return ""
    monkeypatch.setattr(kaggle_gpu, "_kaggle", run)


def test_kaggle_push_error_and_silent_kernel_failure(monkeypatch, tmp_path):
    kg_run(monkeypatch, "Error: invalid kernel metadata", "COMPLETE")
    with pytest.raises(RuntimeError, match="kaggle push failed"):
        kaggle_gpu.run_batch({"mode": "images", "items": []}, tmp_path, 1)
    kg_run(monkeypatch, "Kernel version 3 successfully pushed", "ERROR", files={"ok": []})
    with pytest.raises(RuntimeError, match="see kernel log"):
        kaggle_gpu.run_batch({"mode": "images", "items": []}, tmp_path / "o", 1)


# ---------- reduced-size fallback and language in the library record ----------
def test_chain_finishes_at_two_thirds_size_when_the_full_size_budget_is_gone(monkeypatch, tmp_path):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "a")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "t")
    sizes = []

    def gen(prompt, w, h, steps=4):
        sizes.append((w, h))
        if (w, h) == (768, 1152) and len(sizes) > 2:
            raise ProviderExhausted("cloudflare", "budget")
        return b"png"
    monkeypatch.setattr(chain.cloudflare, "generate", gen)
    monkeypatch.setattr(chain.kaggle_gpu, "images", MagicMock(side_effect=AssertionError("must not queue on Kaggle")))
    res = chain.images(["a", "b", "c", "d"], 768, 1152, tmp_path)
    assert all(res) and sizes[:3] == [(768, 1152)] * 3 and sizes[3:] == [(512, 768)] * 2
    assert chain._smaller(1024, 576) == (640, 384) and chain._smaller(256, 256) == (256, 256)


def test_chain_hands_the_rest_to_the_next_provider_if_even_small_images_do_not_fit(monkeypatch, tmp_path):
    monkeypatch.setenv("KAGGLE_USERNAME", "u")
    monkeypatch.setenv("KAGGLE_KEY", "k")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "a")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "t")
    monkeypatch.setattr(kaggle_gpu.shutil, "which", lambda n: "/bin/kaggle")
    monkeypatch.setattr(chain.cloudflare, "generate", lambda *a, **k: (_ for _ in ()).throw(ProviderExhausted("cloudflare", "budget")))
    got = {}
    monkeypatch.setattr(chain.kaggle_gpu, "images", lambda items, out: got.setdefault("n", len(items)) and {})
    assert chain.images(["a", "b"], 768, 1152, tmp_path) == [None, None] and got["n"] == 2


def test_library_record_stores_the_language(tmp_path, monkeypatch):
    pending = {"job": {"topic": "T", "category": "c", "format": "short", "language": "hi"},
               "meta": {"title": "शीर्षक", "description": "d", "hashtags": []}, "video": str(tmp_path / "v.mp4"),
               "created": "2026-12-02T10:00:00", "targets": [], "done": {}}
    (tmp_path / "v.mp4").write_bytes(b"x")
    folder = pipeline.archive(pending)
    assert json.loads((folder / "meta.json").read_text(encoding="utf-8"))["language"] == "hi"
    pending["job"].pop("language")
    pending["created"] = "2026-12-02T10:01:00"
    assert json.loads((pipeline.archive(pending) / "meta.json").read_text(encoding="utf-8"))["language"] == "hi"


def test_groq_json_mode_only_for_json_prompts(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "g")
    post = MagicMock(return_value=reply(content="ok"))
    monkeypatch.setattr(md.requests, "post", post)
    md.chat("Rewrite this sentence politely.")
    assert "response_format" not in post.call_args.kwargs["json"]
    md.chat('Reply with JSON only: {"a": 1}')
    assert post.call_args.kwargs["json"]["response_format"] == {"type": "json_object"}
