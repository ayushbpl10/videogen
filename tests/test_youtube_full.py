import sys
import types
from datetime import date
from unittest.mock import MagicMock

import pytest

from videogen.metadata import Metadata
from videogen.uploaders import youtube


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for k in ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN", "YOUTUBE_PRIVACY", "YOUTUBE_CAPTIONS",
              "YOUTUBE_SYNTHETIC_DISCLOSURE", "YOUTUBE_CATEGORY_ID"):
        monkeypatch.delenv(k, raising=False)


def creds_on(monkeypatch):
    monkeypatch.setenv("YOUTUBE_CLIENT_ID", "cid")
    monkeypatch.setenv("YOUTUBE_CLIENT_SECRET", "sec")
    monkeypatch.setenv("YOUTUBE_REFRESH_TOKEN", "rt")


def test_configured_creds_and_service(monkeypatch):
    assert not youtube.configured()
    creds_on(monkeypatch)
    assert youtube.configured()
    c = youtube._creds()
    assert c.refresh_token == "rt" and c.client_id == "cid" and c.token_uri == youtube.TOKEN_URI
    build = MagicMock()
    monkeypatch.setattr(youtube, "build", build)
    youtube._service()
    assert build.call_args.args[:2] == ("youtube", "v3") and build.call_args.kwargs["cache_discovery"] is False


def test_check_returns_channel_title(monkeypatch):
    creds_on(monkeypatch)
    svc = MagicMock()
    svc.channels().list().execute.return_value = {"items": [{"snippet": {"title": "graphic designer"}}]}
    monkeypatch.setattr(youtube, "_service", lambda profile="": svc)
    assert youtube.check() == "graphic designer"


def test_metrics_analytics_defaults_and_fallback(monkeypatch):
    creds_on(monkeypatch)
    svc = MagicMock()
    svc.reports().query().execute.return_value = {"rows": [[10, 9, 20, 55.5, 1, 2, 3, 4]]}
    monkeypatch.setattr(youtube, "build", lambda *a, **k: svc)
    m = youtube.metrics("V", date(2026, 12, 1))
    assert m["views"] == 10 and m["averageViewPercentage"] == 55.5 and m["subscribersGained"] == 4
    svc.reports().query().execute.return_value = {}
    assert youtube.metrics("V", date(2026, 12, 1))["views"] == 0                  # no rows yet: zeros
    data = MagicMock()
    data.videos().list().execute.return_value = {"items": [{"statistics": {"viewCount": "7", "likeCount": "2"}}]}
    monkeypatch.setattr(youtube, "build", MagicMock(side_effect=RuntimeError("analytics api off")))
    monkeypatch.setattr(youtube, "_service", lambda profile="": data)
    assert youtube.metrics("V", date(2026, 12, 1)) == {"views": 7, "likes": 2, "comments": 0}


def upload_rig(monkeypatch, chunks=((None, {"id": "VID"}),)):
    creds_on(monkeypatch)
    svc = MagicMock()
    req = svc.videos().insert.return_value
    req.next_chunk.side_effect = list(chunks)
    monkeypatch.setattr(youtube, "_service", lambda profile="": svc)
    media = MagicMock()
    monkeypatch.setattr(youtube, "MediaFileUpload", media)
    return svc, media


META = Metadata("T" * 120, "desc", ["a", "b"])


def test_upload_short_body_progress_and_privacy(monkeypatch, tmp_path):
    status = MagicMock()
    status.progress.return_value = 0.5
    svc, _ = upload_rig(monkeypatch, [(status, None), (None, {"id": "VID"})])
    monkeypatch.setenv("YOUTUBE_PRIVACY", "unlisted")
    assert youtube.upload(tmp_path / "v.mp4", META) == "VID"
    body = svc.videos().insert.call_args.kwargs["body"]
    assert len(body["snippet"]["title"]) == 100 and "#Shorts" in body["snippet"]["description"]
    assert body["status"]["privacyStatus"] == "unlisted" and body["status"]["containsSyntheticMedia"] is True
    assert body["status"]["selfDeclaredMadeForKids"] is False and body["snippet"]["categoryId"] == "27"


def test_upload_long_form_has_no_shorts_tag_and_disclosure_off(monkeypatch, tmp_path):
    svc, _ = upload_rig(monkeypatch)
    monkeypatch.setenv("YOUTUBE_SYNTHETIC_DISCLOSURE", "false")
    youtube.upload(tmp_path / "v.mp4", Metadata("t", "d #shorts", ["x"]), shorts=False)
    body = svc.videos().insert.call_args.kwargs["body"]
    assert "#Shorts" not in body["snippet"]["description"] and body["status"]["containsSyntheticMedia"] is False
    youtube.upload.__defaults__                                                     # (shorts default stays True)


def test_upload_keeps_existing_shorts_tag(monkeypatch, tmp_path):
    svc, _ = upload_rig(monkeypatch)
    youtube.upload(tmp_path / "v.mp4", Metadata("t", "d #shorts", ["x"]))
    assert svc.videos().insert.call_args.kwargs["body"]["snippet"]["description"].lower().count("#shorts") == 1


def test_upload_thumbnail_and_captions_success_and_failure(monkeypatch, tmp_path):
    svc, media = upload_rig(monkeypatch)
    monkeypatch.setenv("YOUTUBE_CAPTIONS", "true")
    assert youtube.upload(tmp_path / "v.mp4", META, shorts=False, thumbnail="t.jpg", captions="c.srt") == "VID"
    assert svc.thumbnails().set.called and svc.captions().insert.called
    assert svc.captions().insert.call_args.kwargs["body"]["snippet"]["language"] == "en"
    # Hindi captions
    svc_hi, _ = upload_rig(monkeypatch)
    youtube.upload(tmp_path / "v.mp4", Metadata("T", "D", language="hi"), captions="c.srt")
    assert svc_hi.captions().insert.call_args.kwargs["body"]["snippet"]["language"] == "hi"
    svc2, _ = upload_rig(monkeypatch)
    svc2.thumbnails().set().execute.side_effect = RuntimeError("channel not verified")
    svc2.captions().insert().execute.side_effect = RuntimeError("scope")
    assert youtube.upload(tmp_path / "v.mp4", META, shorts=False, thumbnail="t.jpg", captions="c.srt") == "VID"   # never fails
    svc3, _ = upload_rig(monkeypatch)
    monkeypatch.setenv("YOUTUBE_CAPTIONS", "false")
    youtube.upload(tmp_path / "v.mp4", META, captions="c.srt")
    assert not svc3.captions().insert.called


def test_captions_enabled_flag(monkeypatch):
    assert not youtube.captions_enabled()
    monkeypatch.setenv("YOUTUBE_CAPTIONS", "yes")
    assert youtube.captions_enabled()


def test_authorize_prints_refresh_token(monkeypatch, capsys):
    creds_on(monkeypatch)
    flow = MagicMock()
    flow.run_local_server.return_value = MagicMock(refresh_token="REFRESH")
    factory = MagicMock(from_client_config=MagicMock(return_value=flow))
    mod = types.ModuleType("google_auth_oauthlib.flow")
    mod.InstalledAppFlow = factory
    monkeypatch.setitem(sys.modules, "google_auth_oauthlib.flow", mod)
    youtube.authorize()
    cfg = factory.from_client_config.call_args.args[0]["installed"]
    assert cfg["client_id"] == "cid" and cfg["token_uri"] == youtube.TOKEN_URI
    kw = flow.run_local_server.call_args.kwargs
    assert kw["host"] == "localhost" and kw["bind_addr"] == "0.0.0.0" and kw["port"] == 8080 and kw["open_browser"] is False
    assert "YOUTUBE_REFRESH_TOKEN=REFRESH" in capsys.readouterr().out


def test_upload_re_raises_non_quota_errors(monkeypatch, tmp_path):
    svc, _ = upload_rig(monkeypatch)
    svc.videos().insert.return_value.next_chunk.side_effect = RuntimeError("network glitch")
    with pytest.raises(RuntimeError, match="network glitch"):
        youtube.upload(tmp_path / "v.mp4", META)
