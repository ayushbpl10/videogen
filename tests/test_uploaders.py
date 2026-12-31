import json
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
    meta = Metadata("T", "D", ["a"], language="hi")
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
            instagram.upload(video, Metadata("T", "D", language="hi"))


def test_instagram_rejects_non_hindi(tmp_path, monkeypatch):
    monkeypatch.setenv("IG_USER_ID", "1")
    monkeypatch.setenv("IG_ACCESS_TOKEN", "t")
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    with patch.object(instagram.requests, "post") as post:
        with pytest.raises(ValueError, match="Hindi-only"):
            instagram.upload(video, Metadata("T", "D", language="en"))
        post.assert_not_called()


def test_fallback_metadata_and_caption():
    job = Job(category="space", topic="Why Venus is hot", hashtags=["#science"])
    m = fallback_metadata(job, {"scenes": [{"script_line": "Venus is hot."}]})
    assert m.title == "Why Venus is hot" and "science" in m.hashtags
    assert len(Metadata("T", "d" * 5000, ["a"]).instagram_caption()) <= 2200


def test_instagram_trial_and_cover(tmp_path, monkeypatch):
    monkeypatch.setenv("IG_USER_ID", "1")
    monkeypatch.setenv("IG_ACCESS_TOKEN", "t")
    monkeypatch.setenv("IG_TRIAL_STRATEGY", "MANUAL")
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    with patch.object(instagram.requests, "post") as post, patch.object(instagram.requests, "get") as get:
        post.side_effect = [_resp({"id": "C"}), _resp({"success": True}), _resp({"id": "M"})]
        get.return_value = _resp({"status_code": "FINISHED"})
        instagram.upload(video, Metadata("T", "D", language="hi"), trial=True, poll_interval=0)
        data = post.call_args_list[0].kwargs["data"]
        assert data["thumb_offset"] == "1500" and json.loads(data["trial_params"]) == {"graduation_strategy": "MANUAL"}
        post.side_effect = [_resp({"id": "C"}), _resp({"success": True}), _resp({"id": "M"})]
        instagram.upload(video, Metadata("T", "D", language="hi"), poll_interval=0)
        assert "trial_params" not in post.call_args_list[3].kwargs["data"]


def test_instagram_caption_uses_hook():
    m = Metadata("Title", "Desc", ["a"], ig_hook="Hook line")
    assert m.instagram_caption().startswith("Hook line")


def test_instagram_cartoon_profile_env_keys(monkeypatch):
    monkeypatch.delenv("IG_USER_ID", raising=False)
    monkeypatch.delenv("IG_ACCESS_TOKEN", raising=False)
    monkeypatch.setenv("CARTOON_IG_USER_ID", "999")
    monkeypatch.setenv("CARTOON_IG_ACCESS_TOKEN", "ctok")
    assert not instagram.configured() and instagram.configured("cartoon")
    assert instagram._key("USER_ID", "cartoon") == "CARTOON_IG_USER_ID"
    assert instagram._auth("cartoon") == {"Authorization": "Bearer ctok"}


def test_instagram_retries_processing_failed_error(tmp_path, monkeypatch):
    monkeypatch.setenv("IG_USER_ID", "1")
    monkeypatch.setenv("IG_ACCESS_TOKEN", "t")
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x" * 10)
    with patch.object(instagram.requests, "post") as post, patch.object(instagram.requests, "get") as get:
        post.side_effect = [
            _resp({"id": "C1"}),
            _resp({"debug_info": {"type": "ProcessingFailedError", "message": "Request processing failed"}}, ok=False, status=400),
            _resp({"id": "C2"}),
            _resp({"success": True}),
            _resp({"id": "M2"}),
        ]
        get.return_value = _resp({"status_code": "FINISHED"})
        assert instagram.upload(video, Metadata("T", "D", language="hi"), poll_interval=0) == "M2"
    assert post.call_count == 5

    # Exhausting all 3 retries re-raises ProcessingFailedError
    fail = _resp({"debug_info": {"type": "ProcessingFailedError", "message": "Request processing failed"}}, ok=False, status=400)
    with patch.object(instagram.requests, "post") as post:
        post.side_effect = [_resp({"id": "C1"}), fail, _resp({"id": "C2"}), fail, _resp({"id": "C3"}), fail]
        with pytest.raises(RuntimeError, match="ProcessingFailedError"):
            instagram.upload(video, Metadata("T", "D", language="hi"), poll_interval=0)


def test_youtube_delete_video(monkeypatch):
    from unittest.mock import MagicMock
    from videogen.uploaders import youtube

    svc = MagicMock()
    monkeypatch.setattr(youtube, "_service", lambda profile="": svc)
    youtube.delete_video("VID123", profile="cartoon")
    svc.videos.return_value.delete.assert_called_once_with(id="VID123")
    svc.videos.return_value.delete.return_value.execute.assert_called_once()
