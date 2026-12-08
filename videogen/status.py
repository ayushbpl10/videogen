"""Live 'what is the pipeline doing right now' marker, written by the pipeline and read by the dashboard."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path

_LOCK = threading.RLock()


def _path() -> Path:
    return Path(os.getenv("DATA_DIR", "/data")) / "status.json"


def set_stage(stage: str, **info) -> None:
    """Best-effort: a write failure must never break a run."""
    with _LOCK:
        try:
            p = _path()
            p.parent.mkdir(parents=True, exist_ok=True)
            prev = read()
            same = prev.get("stage") == stage
            carried = {} if stage == "idle" else {
                k: v for k, v in prev.items() if k in ("topic", "category", "format", "visuals") and k not in info
            }
            rec = {"stage": stage, "since": prev["since"] if same else time.time(), "pid": os.getpid(),
                   **carried, **info}
            fd, tmp = tempfile.mkstemp(dir=p.parent, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(rec, f)
            os.replace(tmp, p)
        except OSError:
            pass


def idle() -> None:
    set_stage("idle")


def _is_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        import psutil
        return psutil.pid_exists(pid)
    except Exception:
        try:
            os.kill(pid, 0)
            return True
        except (OSError, ProcessLookupError, AttributeError):
            return False


def read() -> dict:
    p = _path()
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        if d.get("stage", "idle") != "idle" and not _is_alive(d.get("pid")):
            return {"stage": "idle", "since": time.time()}
        return d
    except (OSError, ValueError):
        return {"stage": "idle", "since": time.time()}
