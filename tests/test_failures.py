"""Unit tests for structured failure logging and post-mortem analysis."""
import argparse
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from videogen import cli, dashboard, failures, pipeline
from videogen.topics import Job, State


@pytest.fixture(autouse=True)
def clean_failures(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    return tmp_path / "data" / "failures"


def test_record_failure_with_exception_and_redaction(tmp_path):
    job = Job(category="mahabharata", topic="Abhimanyu's bravery", language="hi", format="short")
    try:
        raise ValueError("Invalid secret key=sk-1234567890abcdef123456 in request")
    except ValueError as e:
        path = failures.record_failure("stage_failed", e, stage="script", job=job, custom_var="test Bearer abcdef1234567890123")

    assert path.exists()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["kind"] == "stage_failed"
    assert data["stage"] == "script"
    assert data["topic"] == "Abhimanyu's bravery"
    assert data["category"] == "mahabharata"
    assert data["language"] == "hi"
    assert data["error_type"] == "ValueError"
    assert "sk-[REDACTED]" in data["error_message"] or "[REDACTED]" in data["error_message"]
    assert "abcdef1234567890abcdef123456" not in data["error_message"]
    assert "Bearer [REDACTED]" in data["context"]["custom_var"] or "[REDACTED]" in data["context"]["custom_var"]
    assert data["traceback"] is not None
    assert "system" in data and "platform" in data["system"]


def test_record_failure_with_string_and_no_job(tmp_path):
    path = failures.record_failure("network_drop", "Connection reset by peer", stage="upload", topic="Solo Topic", category="ramayana")
    assert path.exists()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["error_type"] == "Failure"
    assert data["error_message"] == "Connection reset by peer"
    assert data["traceback"] is None
    assert data["topic"] == "Solo Topic"
    assert data["category"] == "ramayana"


def test_record_failure_never_crashes_on_disk_error(monkeypatch):
    monkeypatch.setattr(failures, "failures_dir", MagicMock(side_effect=PermissionError("read only")))
    p = failures.record_failure("error", "msg")
    assert p.name == "unwritten.json"


def test_list_and_get_failures(tmp_path):
    assert failures.list_failures() == []
    assert failures.get_failure("non_existent") is None

    p1 = failures.record_failure("fail1", "err1", stage="s1", topic="T1")
    p2 = failures.record_failure("fail2", "err2", stage="s2", topic="T2")

    recs = failures.list_failures(limit=10)
    assert len(recs) == 2
    assert recs[0]["kind"] == "fail2"  # newest first
    assert recs[1]["kind"] == "fail1"

    # Corrupt line in failures.jsonl is ignored safely
    idx = tmp_path / "data" / "failures" / "failures.jsonl"
    with idx.open("a", encoding="utf-8") as f:
        f.write("corrupted json line\n")
    recs_after = failures.list_failures(limit=10)
    assert len(recs_after) == 2

    # get_failure by direct filename
    rep1 = failures.get_failure(p1.name)
    assert rep1 is not None and rep1["kind"] == "fail1"

    # get_failure by ID
    rep2 = failures.get_failure(rep1["id"])
    assert rep2 is not None and rep2["topic"] == "T1"

    # get_failure by filename without .json
    rep3 = failures.get_failure(p1.stem)
    assert rep3 is not None and rep3["kind"] == "fail1"


def test_prune_old_failures(tmp_path):
    fdir = tmp_path / "data" / "failures"
    fdir.mkdir(parents=True)
    # No failures
    assert failures.prune_old_failures(max_files=5) == 0

    files = []
    for i in range(8):
        f = fdir / f"20261207-08000{i}-fail-t.json"
        f.write_text("{}", encoding="utf-8")
        files.append(f)

    deleted = failures.prune_old_failures(max_files=5)
    assert deleted == 3
    remaining = list(fdir.glob("*.json"))
    assert len(remaining) == 5


def test_cli_cmd_failures(tmp_path, capsys):
    # Empty
    cli.cmd_failures(argparse.Namespace(id=None, limit=20))
    assert "No failures recorded." in capsys.readouterr().out

    p = failures.record_failure("render_failed", "Out of memory", stage="render", topic="Big Topic", category="cat")
    data = json.loads(p.read_text(encoding="utf-8"))

    # Listing
    cli.cmd_failures(argparse.Namespace(id=None, limit=20))
    out = capsys.readouterr().out
    assert "Recent failures (1):" in out
    assert "render_failed" in out and "Big Topic" in out

    # Full report by ID
    cli.cmd_failures(argparse.Namespace(id=data["id"], limit=20))
    detail = capsys.readouterr().out
    assert f"FAILURE REPORT {data['id']}" in detail
    assert "Out of memory" in detail
    assert "Big Topic" in detail

    # Unknown ID
    cli.cmd_failures(argparse.Namespace(id="missing-id", limit=20))
    assert "No failure report found matching" in capsys.readouterr().out


def test_dashboard_failures_view_and_api(tmp_path):
    # _failures_view empty vs populated
    assert "no failure diagnostic logs" in dashboard._failures_view([])
    view = dashboard._failures_view([{"ts": "2026-12-07 08:00", "kind": "run_failed", "stage": "render", "topic": "Top", "error": "Err", "file": "f.json"}])
    assert "run_failed" in view and "Top" in view and "f.json" in view

    p = failures.record_failure("upload_failed", "Quota exceeded", stage="upload", topic="Topic 1")
    rep = json.loads(p.read_text(encoding="utf-8"))

    d = dashboard.collect()
    assert "failures" in d and len(d["failures"]) >= 1
    page = dashboard.page_performance(d)
    assert "Failure diagnosis logs" in page and "upload_failed" in page

    # HTTP Handler tests
    handler = dashboard.Handler.__new__(dashboard.Handler)
    handler.token = ""
    handler.headers = {}
    sent = {}
    handler._send = lambda code, body, ctype, extra=None: sent.update(code=code, body=body, ctype=ctype)

    # /api/failures
    handler.path = "/api/failures"
    handler.do_GET()
    assert sent["code"] == 200
    res_list = json.loads(sent["body"].decode())
    assert len(res_list) >= 1 and res_list[0]["kind"] == "upload_failed"

    # /api/failures/<id>
    handler.path = f"/api/failures/{rep['id']}"
    handler.do_GET()
    assert sent["code"] == 200
    res_obj = json.loads(sent["body"].decode())
    assert res_obj["id"] == rep["id"] and res_obj["stage"] == "upload"

    # /api/failures/unknown
    handler.path = "/api/failures/unknown_id"
    handler.do_GET()
    assert sent["code"] == 404


def test_pipeline_records_failure_on_run_exception(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(pipeline, "_run_once", MagicMock(side_effect=RuntimeError("pipeline crashed!")))
    monkeypatch.setattr(pipeline.events, "emit", lambda *a, **k: None)

    with pytest.raises(RuntimeError, match="pipeline crashed!"):
        pipeline.run_once("topics.yaml")

    recs = failures.list_failures()
    assert len(recs) == 1
    assert recs[0]["kind"] == "run_failed"
    assert "pipeline crashed!" in recs[0]["error"]


def test_system_snapshot_survives_os_and_psutil_errors(monkeypatch):
    import shutil
    monkeypatch.setattr(shutil, "disk_usage", MagicMock(side_effect=OSError("no disk")))
    import psutil
    monkeypatch.setattr(psutil, "virtual_memory", MagicMock(side_effect=RuntimeError("no mem")))
    snap = failures._system_snapshot()
    assert "platform" in snap and "disk_free_gb" not in snap and "mem_free_mb" not in snap


def test_record_failure_inactive_exception(tmp_path):
    # Exception passed directly without an active raise/except block
    path = failures.record_failure("test_fail", RuntimeError("no traceback"))
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["traceback"] is None


def test_list_failures_handles_oserror(tmp_path, monkeypatch):
    idx = tmp_path / "data" / "failures" / "failures.jsonl"
    idx.parent.mkdir(parents=True, exist_ok=True)
    idx.write_text("x", encoding="utf-8")
    monkeypatch.setattr(Path, "read_text", MagicMock(side_effect=OSError("locked")))
    assert failures.list_failures() == []


def test_get_failure_corrupted_json(tmp_path):
    fdir = tmp_path / "data" / "failures"
    fdir.mkdir(parents=True)
    bad1 = fdir / "bad1.json"
    bad1.write_text("corrupted json", encoding="utf-8")
    assert failures.get_failure("bad1") is None

    bad2 = fdir / "bad2.json"
    bad2.write_text("corrupted json", encoding="utf-8")
    assert failures.get_failure("some_random_id") is None


def test_prune_old_failures_handles_missing_dir_and_unlink_error(monkeypatch, tmp_path):
    monkeypatch.setattr(failures, "failures_dir", lambda: tmp_path / "nonexistent")
    assert failures.prune_old_failures() == 0

    fdir = tmp_path / "data" / "failures"
    fdir.mkdir(parents=True, exist_ok=True)
    f = fdir / "f1.json"
    f.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(failures, "failures_dir", lambda: fdir)
    monkeypatch.setattr(Path, "unlink", MagicMock(side_effect=OSError("locked")))
    assert failures.prune_old_failures(max_files=0) == 0


def test_cli_cmd_failures_prints_traceback_and_context(tmp_path, capsys):
    try:
        raise ValueError("simulated deep error")
    except ValueError as e:
        p = failures.record_failure("error_with_tb", e, stage="script", topic="Topic TB",
                                    context_key="custom_val")
    data = json.loads(p.read_text(encoding="utf-8"))
    cli.cmd_failures(argparse.Namespace(id=data["id"], limit=20))
    out = capsys.readouterr().out
    assert "Traceback:" in out and "simulated deep error" in out
    assert "Context:" in out and "custom_val" in out
