"""Structured failure logging and diagnosis reports for post-mortem analysis.

Every run failure, upload failure, safety hold, or provider exhaustion is recorded as a detailed,
unabridged diagnostic JSON file under DATA_DIR/failures/<timestamp>-<kind>-<slug>.json, along with an
append-only index in failures.jsonl. This captures the complete traceback, pipeline stage, job
parameters, provider errors, and system state for immediate troubleshooting via the dashboard or CLI.
"""
from __future__ import annotations

import json
import logging
import os
import platform
import re
import shutil
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Any

from . import events

log = logging.getLogger("videogen.failures")
_LOCK = threading.Lock()
MAX_RECORDS = 200
_REDACT_PATTERN = re.compile(r"(Bearer\s+|token=|key=|secret=)([A-Za-z0-9_.\-]{16,})", re.IGNORECASE)


def failures_dir() -> Path:
    return Path(os.getenv("DATA_DIR", "/data")) / "failures"


def _index_path() -> Path:
    return failures_dir() / "failures.jsonl"


def _sanitize(text: str) -> str:
    return _REDACT_PATTERN.sub(r"\1[REDACTED]", text)


def _system_snapshot() -> dict[str, Any]:
    out: dict[str, Any] = {
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "pid": os.getpid(),
    }
    try:
        total, _, free = shutil.disk_usage(failures_dir().parent)
        out["disk_free_gb"] = round(free / (1024 ** 3), 1)
        out["disk_total_gb"] = round(total / (1024 ** 3), 1)
    except OSError:
        pass
    try:
        import psutil
        v = psutil.virtual_memory()
        out["mem_free_mb"] = round(v.available / (1024 ** 2))
        out["mem_total_mb"] = round(v.total / (1024 ** 2))
        out["cpu_pct"] = psutil.cpu_percent(interval=None)
    except Exception:
        pass
    return out


def record_failure(
    kind: str,
    error: Exception | str,
    stage: str = "",
    job: Any = None,
    **context: Any,
) -> Path:
    """Record a failure diagnostic report to disk. Never raises: logging must not crash callers."""
    try:
        fdir = failures_dir()
        fdir.mkdir(parents=True, exist_ok=True)

        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        fid = f"fail-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"

        if isinstance(error, Exception):
            err_type = type(error).__name__
            err_msg = str(error)
            tb = traceback.format_exc()
            if tb.strip() == "NoneType: None":
                tb = ""
        else:
            err_type = "Failure"
            err_msg = str(error)
            tb = ""

        topic = getattr(job, "topic", "") if job else str(context.get("topic", ""))
        category = getattr(job, "category", "") if job else str(context.get("category", ""))
        language = getattr(job, "language", "") if job else str(context.get("language", ""))

        slug = re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-")[:40] or "run"
        file_name = f"{time.strftime('%Y%m%d-%H%M%S')}-{kind}-{slug}-{fid.rsplit('-', 1)[-1]}.json"
        target_file = fdir / file_name

        report: dict[str, Any] = {
            "id": fid,
            "timestamp": now,
            "kind": kind,
            "stage": stage or str(context.get("stage", "")),
            "topic": topic,
            "category": category,
            "language": language,
            "error_type": err_type,
            "error_message": _sanitize(err_msg),
            "traceback": _sanitize(tb) if tb else None,
            "job": {
                "topic": topic,
                "category": category,
                "language": language,
                "format": getattr(job, "format", context.get("format", "short")),
                "platform": getattr(job, "platform", context.get("platform", "youtube")),
                "visuals": getattr(job, "visuals", context.get("visuals", "ai")),
                "kind": getattr(job, "kind", context.get("kind", "main")),
            } if job or "format" in context else None,
            "context": {k: _sanitize(str(v)) for k, v in context.items() if k not in ("topic", "category", "language", "stage")},
            "system": _system_snapshot(),
        }

        # Write the full diagnosis JSON
        target_file.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

        # Append compact summary line to failures.jsonl index
        idx_entry = {
            "id": fid,
            "ts": now,
            "kind": kind,
            "stage": report["stage"],
            "topic": topic,
            "error_type": err_type,
            "error": report["error_message"][:200],
            "file": file_name,
        }
        with _LOCK:
            idx = _index_path()
            with idx.open("a", encoding="utf-8") as f:
                f.write(json.dumps(idx_entry, default=str) + "\n")

        events.emit("failure_logged", id=fid, failure_kind=kind, stage=report["stage"], topic=topic, error=err_msg[:200])
        log.info("failure log saved to %s (id: %s)", target_file, fid)

        # Prune old files if exceeding MAX_RECORDS
        prune_old_failures()
        return target_file
    except Exception as e:
        log.warning("failed to record failure diagnostic: %s", e)
        return Path(os.getenv("DATA_DIR", "/data")) / "failures" / "unwritten.json"


def list_failures(limit: int = 50) -> list[dict[str, Any]]:
    """Return recent failure summaries, newest first."""
    idx = _index_path()
    if not idx.exists():
        return []
    records = []
    try:
        for line in idx.read_text(encoding="utf-8").splitlines()[-1000:]:
            line = line.strip()
            if line:
                try:
                    records.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        return []
    return records[-limit:][::-1]


def get_failure(identifier: str) -> dict[str, Any] | None:
    """Retrieve the full failure report by ID or filename."""
    fdir = failures_dir()
    identifier = identifier.strip()

    # Direct filename match (confined strictly to failures_dir)
    fdir_resolved = fdir.resolve()
    direct = fdir / identifier
    if not identifier.endswith(".json"):
        direct = fdir / f"{identifier}.json"
    if fdir_resolved in direct.resolve().parents and direct.is_file():
        try:
            return json.loads(direct.read_text(encoding="utf-8-sig"))
        except (ValueError, OSError):
            return None

    # Search by ID in index or files
    for p in fdir.glob("*.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8-sig"))
            if data.get("id") == identifier:
                return data
        except (ValueError, OSError):
            continue
    return None


def prune_old_failures(max_files: int = MAX_RECORDS) -> int:
    """Remove older failure JSON files if count exceeds max_files."""
    fdir = failures_dir()
    if not fdir.exists():
        return 0
    files = sorted(fdir.glob("*.json"), key=lambda p: p.stat().st_mtime)
    excess = len(files) - max_files
    if excess <= 0:
        return 0
    deleted = 0
    for p in files[:excess]:
        try:
            p.unlink()
            deleted += 1
        except OSError:
            pass
    return deleted
