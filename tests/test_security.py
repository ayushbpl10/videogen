from unittest.mock import MagicMock, patch

from videogen import secure
from videogen.metadata import Metadata
from videogen.uploaders import instagram


def test_child_env_strips_upload_credentials(monkeypatch):
    for k in ("YOUTUBE_REFRESH_TOKEN", "IG_ACCESS_TOKEN", "OPENREELS_LLM_API_KEY"):
        monkeypatch.setenv(k, "secret")
    monkeypatch.setenv("GOOGLE_API_KEY", "needed")
    env = secure.child_env({"X": "1"})
    assert not any(k.startswith(("YOUTUBE_", "IG_")) or k == "OPENREELS_LLM_API_KEY" for k in env)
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
        instagram.upload(v, Metadata("T", "D"), poll_interval=0)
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
