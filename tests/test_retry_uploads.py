"""Unit tests for retrying unuploaded or failed videos in library."""
import argparse
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests

from videogen import cli, dashboard, pipeline
from videogen.metadata import Metadata
from videogen.topics import State


def test_retry_unuploaded_nonexistent_lib(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "nonexistent"))
    assert pipeline.retry_unuploaded() == {}


def test_retry_unuploaded_scans_and_uploads(tmp_path, monkeypatch):
    lib = tmp_path / "data" / "library"
    lib.mkdir(parents=True)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))

    # Folder 1: held directory (ignored)
    (lib / "held").mkdir()

    # Folder 2: no meta.json (ignored)
    (lib / "folder_no_meta").mkdir()

    # Folder 3: corrupt meta.json (ignored)
    f3 = lib / "f3"
    f3.mkdir()
    (f3 / "meta.json").write_text("{corrupt json", encoding="utf-8")

    # Folder 4: already uploaded (ignored)
    f4 = lib / "f4"
    f4.mkdir()
    (f4 / "meta.json").write_text(json.dumps({"uploaded": {"youtube": "EXISTING_ID"}}), encoding="utf-8")

    # Folder 4b: currently pending archive (ignored)
    f_pend = lib / "f_pend"
    f_pend.mkdir()
    (f_pend / "meta.json").write_text(json.dumps({"uploaded": {}}), encoding="utf-8")
    st = State(tmp_path / "data" / "state.json")
    st.data["pending"] = {"archive": str(f_pend)}
    st.save()

    # Folder 5: cartoon video when profile="main" (ignored)
    f5 = lib / "f5"
    f5.mkdir()
    (f5 / "meta.json").write_text(json.dumps({"kind": "cartoon", "uploaded": {}}), encoding="utf-8")

    # Folder 6: main video with no video file (ignored)
    f6 = lib / "f6"
    f6.mkdir()
    (f6 / "meta.json").write_text(json.dumps({"kind": "main", "uploaded": {}}), encoding="utf-8")

    # Folder 7: valid main video needing upload
    f7 = lib / "f7"
    f7.mkdir()
    (f7 / "short.mp4").write_bytes(b"vid")
    (f7 / "thumbnail.jpg").write_bytes(b"thumb")
    (f7 / "captions.srt").write_bytes(b"srt")
    (f7 / "meta.json").write_text(json.dumps({
        "topic": "T7", "title": "अषोक वाटिका", "description": "D7", "kind": "main", "format": "short", "uploaded": {}
    }), encoding="utf-8")

    uploaded = []
    class FakeYT:
        def configured(self, profile=""): return True
        def upload(self, video, meta, **opts):
            uploaded.append((video.name, meta.title, opts))
            return "NEW_YT_ID"

    monkeypatch.setitem(pipeline.UPLOADERS, "youtube", FakeYT())

    res = pipeline.retry_unuploaded("main")
    assert res == {"f7": "NEW_YT_ID"}
    assert len(uploaded) == 1
    assert uploaded[0][0] == "short.mp4" and "अशोक" in uploaded[0][1]  # proofread
    assert uploaded[0][2]["thumbnail"] is not None and uploaded[0][2]["captions"] is not None

    # meta.json updated
    m_after = json.loads((f7 / "meta.json").read_text(encoding="utf-8"))
    assert m_after["uploaded"]["youtube"] == "NEW_YT_ID"


def test_retry_unuploaded_handles_unconfigured_channel_and_upload_error(tmp_path, monkeypatch):
    lib = tmp_path / "data" / "library"
    lib.mkdir(parents=True)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))

    f = lib / "f"
    f.mkdir()
    (f / "short.mp4").write_bytes(b"vid")
    (f / "meta.json").write_text(json.dumps({"title": "T", "uploaded": {}}), encoding="utf-8")

    # Unconfigured channel
    class UnconfYT:
        def configured(self, profile=""): return False
    monkeypatch.setitem(pipeline.UPLOADERS, "youtube", UnconfYT())
    assert pipeline.retry_unuploaded("main") == {}

    # Upload error handled
    class FailYT:
        def configured(self, profile=""): return True
        def upload(self, *a, **k): raise RuntimeError("upload error")
    monkeypatch.setitem(pipeline.UPLOADERS, "youtube", FailYT())
    assert pipeline.retry_unuploaded("main") == {}


def test_cmd_retry_uploads_cli(tmp_path, monkeypatch, capsys):
    # None found
    monkeypatch.setattr(pipeline, "retry_unuploaded", lambda profile="main": {})
    cli.cmd_retry_uploads(argparse.Namespace(pipeline="main"))
    assert "No pending or failed uploads found" in capsys.readouterr().out

    # Retried
    monkeypatch.setattr(pipeline, "retry_unuploaded", lambda profile="main": {"f1": "VID1", "f1:instagram": "IG1"})
    cli.cmd_retry_uploads(argparse.Namespace(pipeline="main"))
    out = capsys.readouterr().out
    assert "Retried 2 upload(s)" in out and "https://youtu.be/VID1" in out and "media IG1" in out


def test_retry_unuploaded_instagram_backfill(tmp_path, monkeypatch):
    lib = tmp_path / "data" / "library"
    lib.mkdir(parents=True)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))

    # Short already on YouTube, missing/skipped on Instagram -> should post to Instagram
    f_ig = lib / "short-ig"
    f_ig.mkdir()
    (f_ig / "short.mp4").write_bytes(b"vid")
    (f_ig / "meta.json").write_text(json.dumps({
        "kind": "main", "format": "short", "title": "Old Short", "description": "D",
        "uploaded": {"youtube": "YT_OK", "instagram": "SKIPPED:not-configured"},
    }), encoding="utf-8")

    # Short that fails Instagram upload -> error caught cleanly
    f_fail = lib / "short-ig-fail"
    f_fail.mkdir()
    (f_fail / "short.mp4").write_bytes(b"vid")
    (f_fail / "meta.json").write_text(json.dumps({
        "kind": "main", "format": "short", "title": "Fail Short", "description": "D",
        "uploaded": {"youtube": "YT_OK2"},
    }), encoding="utf-8")

    # Long-form video -> never posted to Instagram
    f_long = lib / "long-only"
    f_long.mkdir()
    (f_long / "long.mp4").write_bytes(b"vid")
    (f_long / "meta.json").write_text(json.dumps({
        "kind": "main", "format": "long", "title": "Long", "description": "D",
        "uploaded": {"youtube": "YT_LONG"},
    }), encoding="utf-8")

    # English Short -> strictly excluded from Instagram uploads
    f_en = lib / "en-short"
    f_en.mkdir()
    (f_en / "short.mp4").write_bytes(b"vid")
    (f_en / "meta.json").write_text(json.dumps({
        "kind": "main", "format": "short", "language": "en", "title": "English Short", "description": "D",
        "targets": ["youtube", "instagram"], "uploaded": {"youtube": "YT_EN"},
    }), encoding="utf-8")

    seen_ig = []

    class FakeIG:
        def configured(self): return True
        def upload(self, video, meta, youtube_url=""):
            seen_ig.append((meta.title, youtube_url))
            if meta.title == "Fail Short":
                raise RuntimeError("ig failed")
            return "IG_MEDIA_1"

    monkeypatch.setitem(pipeline.UPLOADERS, "instagram", FakeIG())
    res = pipeline.retry_unuploaded("main")
    assert res == {"short-ig:instagram": "IG_MEDIA_1"}
    assert ("Old Short", "https://youtu.be/YT_OK") in seen_ig
    assert json.loads((f_ig / "meta.json").read_text(encoding="utf-8"))["uploaded"]["instagram"] == "IG_MEDIA_1"
    assert "instagram" not in json.loads((f_long / "meta.json").read_text(encoding="utf-8"))["uploaded"]
    assert "instagram" not in json.loads((f_en / "meta.json").read_text(encoding="utf-8"))["uploaded"]

    # Cartoon channel Instagram backfill uses profile="cartoon"
    f_cart = lib / "cartoon-ig"
    f_cart.mkdir()
    (f_cart / "short.mp4").write_bytes(b"vid")
    (f_cart / "meta.json").write_text(json.dumps({
        "kind": "cartoon", "format": "short", "title": "Kids", "description": "D",
        "uploaded": {"youtube": "CYT_OK"},
    }), encoding="utf-8")
    seen_prof = []

    class CartoonIG:
        def configured(self, profile=""):
            seen_prof.append(("cfg", profile))
            return profile == "cartoon"

        def upload(self, video, meta, profile="", youtube_url=""):
            seen_prof.append(("up", profile, youtube_url))
            return "CIG_1"

    monkeypatch.setitem(pipeline.UPLOADERS, "instagram", CartoonIG())
    assert pipeline.retry_unuploaded("cartoon") == {"cartoon-ig:instagram": "CIG_1"}
    assert seen_prof == [("cfg", "cartoon"), ("up", "cartoon", "https://youtu.be/CYT_OK")]


def test_dashboard_api_retry_uploads(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    srv = dashboard.start("127.0.0.1", 0)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        r = requests.post(base + "/api/retry-uploads", json={"pipeline": "main"}, timeout=5)
        assert r.status_code == 200 and r.json()["ok"] is True
        r2 = requests.post(base + "/api/retry-uploads", data=b"{broken", headers={"Content-Type": "application/json"}, timeout=5)
        assert r2.status_code == 200 and r2.json()["ok"] is True
    finally:
        srv.shutdown()


def test_utf8_bom_meta_json_is_read_by_pipeline_analytics_and_dashboard(tmp_path, monkeypatch):
    from videogen import analytics
    from videogen.topics import State

    data_dir = tmp_path / "data"
    folder = data_dir / "library" / "bom-cartoon"
    folder.mkdir(parents=True)
    (folder / "short.mp4").write_bytes(b"vid")
    (folder / "meta.json").write_text(json.dumps({
        "kind": "cartoon", "format": "short", "title": "Kids BOM", "description": "D",
        "created": "2026-12-20T10:00:00", "targets": ["youtube", "instagram"],
        "uploaded": {"youtube": "CYT_BOM"},
    }), encoding="utf-8-sig")
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setitem(pipeline.UPLOADERS, "instagram", type("IG", (), {
        "configured": lambda self, profile="": profile == "cartoon",
        "upload": lambda self, video, meta, profile="", youtube_url="": "CIG_BOM",
    })())

    assert len(dashboard._library()) == 1
    assert pipeline.verify_library("cartoon")["total"] == 1
    assert pipeline.retry_unuploaded("cartoon") == {"bom-cartoon:instagram": "CIG_BOM"}
    assert analytics.sync_library_uploads(State(data_dir / "state_cartoon.json")) == 1
