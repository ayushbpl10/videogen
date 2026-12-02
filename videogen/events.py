"""Append-only JSONL event log (runs, uploads, failures) used for the dashboard and basic stats."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

_LOCK = threading.Lock()
MAX_BYTES = 5 * 1024 * 1024


def _path() -> Path:
    return Path(os.getenv("DATA_DIR", "/data")) / "events.jsonl"


def emit(kind: str, **data) -> None:
    """Record one event. Never raises: observability must not break the pipeline."""
    try:
        p = _path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            if p.exists() and p.stat().st_size > MAX_BYTES:
                p.replace(p.with_suffix(".1.jsonl"))
            with p.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": kind, **data}, default=str) + "\n")
    except OSError:
        pass


def recent(n: int = 50, kinds: tuple[str, ...] | None = None) -> list[dict]:
    p = _path()
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines()[-2000:]:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if kinds is None or ev.get("kind") in kinds:
            out.append(ev)
    return out[-n:]
