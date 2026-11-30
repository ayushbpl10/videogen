from unittest.mock import MagicMock, patch

import pytest

from videogen.metadata import Metadata, fallback_metadata
from videogen.topics import Job
from videogen.uploaders import instagram


def _resp(payload, ok=True, status=200):
    r = MagicMock(ok=ok, status_code=status)
    r.json.return_value = payload
    return r


def test_instagram_flow(tmp_path, monkeypatch):
    monkeypatch.setenv("IG_USER_ID", "123")
    monkeypatch.setenv("IG_ACCESS_TOKEN", "tok")
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x" * 10)
    meta = Metadata("T", "D", ["a"])
    with patch.object(instagram.requests, "post") as post, patch.object(instagram.requests, "get") as get:
        post.side_effect = [_resp({"id": "C1"}), _resp({"success": True}), _resp({"id": "M1"})]
        get.side_effect = [_resp({"status_code": "IN_PROGRESS"}), _resp({"status_code": "FINISHED"})]
        assert instagram.upload(video, meta, poll_interval=0) == "M1"
    create, upload, publish = post.call_args_list
    assert create.kwargs["data"]["media_type"] == "REELS" and create.kwargs["data"]["upload_type"] == "resumable"
    assert "rupload.facebook.com" in upload.args[0] and upload.kwargs["headers"]["file_size"] == "10"
    assert publish.kwargs["data"]["creation_id"] == "C1"


def test_instagram_error(tmp_path, monkeypatch):
    monkeypatch.setenv("IG_USER_ID", "1")
    monkeypatch.setenv("IG_ACCESS_TOKEN", "t")
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    with patch.object(instagram.requests, "post") as post:
        post.return_value = _resp({"error": {"message": "bad"}}, ok=False, status=400)
        with pytest.raises(RuntimeError):
            instagram.upload(video, Metadata("T", "D"))


def test_fallback_metadata_and_caption():
    job = Job(category="space", topic="Why Venus is hot", hashtags=["#science"])
    m = fallback_metadata(job, {"scenes": [{"script_line": "Venus is hot."}]})
    assert m.title == "Why Venus is hot" and "science" in m.hashtags
    assert len(Metadata("T", "d" * 5000, ["a"]).instagram_caption()) <= 2200
