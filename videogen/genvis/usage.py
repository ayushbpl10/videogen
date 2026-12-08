"""Persistent free-tier accounting shared by all genvis providers (daily Cloudflare neurons, weekly Kaggle GPU hours)."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

_LOCK = threading.RLock()


def _path() -> Path:
    return Path(os.getenv("DATA_DIR", "/data")) / "genvis_usage.json"


def _utc_day() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _utc_week() -> str:
    y, w, _ = datetime.now(timezone.utc).isocalendar()
    return f"{y}-W{w:02d}"


def _load() -> dict:
    p = _path()
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def _save(d: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=2)
    os.replace(tmp, p)


def get(provider: str, scope: str) -> float:
    """Counter for `provider` in the current 'day' (UTC) or 'week' (ISO) window; resets automatically."""
    with _LOCK:
        key = _utc_day() if scope == "day" else _utc_week()
        rec = _load().get(provider, {})
        return float(rec.get("value", 0)) if rec.get("window") == key else 0.0


def add(provider: str, scope: str, amount: float) -> float:
    with _LOCK:
        d = _load()
        key = _utc_day() if scope == "day" else _utc_week()
        rec = d.get(provider, {})
        value = (float(rec.get("value", 0)) if rec.get("window") == key else 0.0) + amount
        entry = {"window": key, "value": value, "updated": int(time.time())}
        if rec.get("exhausted") == key:
            entry["exhausted"] = key
        d[provider] = entry
        _save(d)
        return value


def mark_exhausted(provider: str, scope: str) -> None:
    """Remember that the provider reported quota exhaustion for the rest of the window."""
    with _LOCK:
        d = _load()
        key = _utc_day() if scope == "day" else _utc_week()
        rec = d.get(provider, {})
        d[provider] = {**rec, "window": key, "value": float(rec.get("value", 0)) if rec.get("window") == key else 0.0,
                       "exhausted": key, "updated": int(time.time())}
        _save(d)


def is_exhausted(provider: str, scope: str) -> bool:
    with _LOCK:
        key = _utc_day() if scope == "day" else _utc_week()
        return _load().get(provider, {}).get("exhausted") == key
