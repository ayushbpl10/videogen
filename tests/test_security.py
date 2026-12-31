from unittest.mock import MagicMock, patch

from videogen import secure
from videogen.metadata import Metadata
from videogen.uploaders import instagram


def test_child_env_strips_upload_credentials(monkeypatch):
    for k in ("YOUTUBE_REFRESH_TOKEN", "IG_ACCESS_TOKEN", "OPENREELS_LLM_API_KEY", "GROQ_API_KEY"):
        monkeypatch.setenv(k, "secret")
    monkeypatch.setenv("GOOGLE_API_KEY", "needed")
    env = secure.child_env({"X": "1"})
    assert not any(k.startswith(("YOUTUBE_", "IG_")) or k in ("OPENREELS_LLM_API_KEY", "GROQ_API_KEY") for k in env)
    assert env["GOOGLE_API_KEY"] == "needed" and env["X"] == "1"


def test_safe_arg_and_redact():
    assert secure.safe_arg("--yes rm") == "yes rm" and secure.safe_arg("---") == "untitled"
    assert "SECRET" not in secure.redact("GET /x?access_token=SECRET&a=1") and "a=1" in secure.redact("access_token=SECRET&a=1")


def test_instagram_token_only_in_header(tmp_path, monkeypatch):
    monkeypatch.setenv("IG_USER_ID", "1")
    monkeypatch.setenv("IG_ACCESS_TOKEN", "TOPSECRET")
    v = tmp_path / "v.mp4"
    v.write_bytes(b"x")
    ok = lambda p: MagicMock(ok=True, status_code=200, json=MagicMock(return_value=p))
    with patch.object(instagram.requests, "post") as post, patch.object(instagram.requests, "get") as get:
        post.side_effect = [ok({"id": "C"}), ok({"success": True}), ok({"id": "M"})]
        get.return_value = ok({"status_code": "FINISHED"})
        instagram.upload(v, Metadata("T", "D", language="hi"), poll_interval=0)
        instagram.metrics("M")
        instagram.check = None
    for c in [*post.call_args_list, *get.call_args_list]:
        assert "TOPSECRET" not in str(c.args) and "TOPSECRET" not in str(c.kwargs.get("params", "")) \
            and "TOPSECRET" not in str(c.kwargs.get("data", ""))
    assert all("TOPSECRET" in str(c.kwargs["headers"]) for c in post.call_args_list[:1])


def test_instagram_error_redacts_token():
    r = MagicMock(ok=False, status_code=400)
    r.json.return_value = {"error": {"message": "bad url ?access_token=LEAK123&x=1"}}
    try:
        instagram._check(r)
    except RuntimeError as e:
        assert "LEAK123" not in str(e)


def test_chat_falls_back_to_lite_on_daily_quota(monkeypatch):
    from videogen import metadata as md
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GOOGLE_API_KEY", "k")
    monkeypatch.setenv("LLM_MODEL", "gemini-2.5-flash")
    monkeypatch.delenv("LLM_FALLBACK_MODEL", raising=False)
    seen = []

    def post(url, json, **kw):
        seen.append(json["model"])
        if json["model"] == "gemini-2.5-flash":
            return MagicMock(status_code=429, ok=False, text="GenerateRequestsPerDayPerProjectPerModel-FreeTier")
        return MagicMock(status_code=200, ok=True, json=lambda: {"choices": [{"message": {"content": "hi"}}]})

    monkeypatch.setattr(md.requests, "post", post)
    assert md.chat("x") == "hi" and seen == ["gemini-2.5-flash", "gemini-flash-lite-latest"]
    seen.clear()
    assert md.chat("x", light=True) == "hi" and seen == ["gemini-flash-lite-latest"]
    seen.clear()
    monkeypatch.delenv("LLM_MODEL")                       # default: light model first, full Flash second
    assert md.chat("x") == "hi" and seen == ["gemini-flash-lite-latest"]


def test_generate_retries_with_fallback_model(monkeypatch, tmp_path):
    from videogen import generate
    from videogen.topics import Job
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    models = []

    def fake(job, root, model):
        models.append(model)
        if model is None:
            raise RuntimeError("quota")
        return "ok"

    monkeypatch.setattr(generate, "_generate", fake)
    assert generate.generate_video(Job(category="a", topic="t", language="en"), tmp_path) == "ok"
    assert models == [None, "gemini-2.5-flash"]            # default primary is Lite, so the retry uses the full Flash
    assert generate.primary_model() == "gemini-flash-lite-latest"
    monkeypatch.setenv("LLM_MODEL", "gemini-2.5-flash")
    assert generate.fallback_model() == "gemini-flash-lite-latest"
    monkeypatch.delenv("LLM_MODEL")
    monkeypatch.setenv("LLM_FALLBACK_MODEL", "none")
    models.clear()
    try:
        generate.generate_video(Job(category="a", topic="t", language="en"), tmp_path)
    except RuntimeError:
        pass
    assert models == [None]
    args = generate._cli_args(Job(category="a", topic="t"), tmp_path, "m1")
    assert args[args.index("--llm-model") + 1] == "m1" and "--no-stock-verify" in args
