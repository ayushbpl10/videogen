"""One daily run: pick topic -> generate video -> upload to each target, resumable per target."""
from __future__ import annotations

import dataclasses
import logging
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from . import analytics, generate, metadata, postprocess
from .topics import Job, State, advance, build_job, load_topics, pick_next
from .uploaders import instagram, youtube

log = logging.getLogger("videogen.pipeline")
UPLOADERS = {"youtube": youtube, "instagram": instagram}
STATE_LOCK = threading.RLock()


def data_dir() -> Path:
    return Path(os.getenv("DATA_DIR", "/data"))


def _cleanup_runs(runs_dir: Path, keep: int, protect: Path | None) -> None:
    dirs = sorted((d for d in runs_dir.iterdir() if d.is_dir()), key=lambda d: d.stat().st_mtime)
    for d in dirs[:-keep] if keep > 0 else []:
        if protect and protect.is_relative_to(d):
            continue
        shutil.rmtree(d, ignore_errors=True)


def _duration(video: Path) -> float:
    try:
        return postprocess.probe(video)["duration"]
    except Exception:
        return 0.0


def _upload_all(pending: dict[str, Any], state: State) -> list[str]:
    """Upload to every target not yet done. Returns the list of targets that failed."""
    video = Path(pending["video"])
    meta = metadata.Metadata(**pending["meta"])
    failed = []
    for target in pending["targets"]:
        if target in pending["done"]:
            continue
        mod = UPLOADERS[target]
        if not mod.configured():
            log.error("%s requested but credentials are not set; skipping", target)
            pending["done"][target] = "SKIPPED:not-configured"
            continue
        try:
            pending["done"][target] = mod.upload(video, meta, **pending.get("opts", {}).get(target, {}))
        except Exception:
            log.exception("%s upload failed", target)
            failed.append(target)
        state.data["pending"] = pending
        state.save()
    return failed


def run_once(*args, **kwargs) -> dict[str, Any]:
    with STATE_LOCK:
        return _run_once(*args, **kwargs)


def collect_metrics() -> int:
    with STATE_LOCK:
        return analytics.collect(State(data_dir() / "state.json"))


def _run_once(
    topics_file: str,
    category: str | None = None,
    topic: str | None = None,
    overrides: dict[str, Any] | None = None,
    upload: bool = True,
) -> dict[str, Any]:
    """Raises RuntimeError if generation or any upload failed (pending uploads are retried on the next call)."""
    cfg = load_topics(topics_file)
    state = State(data_dir() / "state.json")
    manual = bool(category or topic)

    pending = state.data.get("pending")
    if pending and not manual and upload:
        log.info("resuming uploads for pending video: %s", pending["job"]["topic"])
    else:
        if topic:
            category = category or "custom"
            entry, from_file = topic, False
        else:
            category, entry = pick_next(cfg, state, category)
            from_file = True
        rotation = sum(1 for h in state.data["history"] if h.get("category") == category)
        chooser = analytics.make_chooser(state.data["history"], rotation) if analytics.learning_enabled() else None
        job = build_job(cfg, category, entry, overrides, rotation, chooser)
        log.info("category=%s topic=%r visuals=%s platform=%s", job.category, job.topic, job.visuals, job.platform)

        runs = data_dir() / "runs"
        runs.mkdir(parents=True, exist_ok=True)
        result = generate.generate_video(job, runs)
        meta = metadata.generate_metadata(job, result.score)
        log.info("video ready: %s | title: %s", result.video, meta.title)
        pending = {
            "job": dataclasses.asdict(job),
            "video": str(result.video),
            "meta": dataclasses.asdict(meta),
            "targets": job.upload,
            "opts": {"instagram": {"trial": job.instagram_trial}},
            "done": {},
            "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "style": {k: getattr(job, k) for k in ("archetype", "voice", "pacing", "visuals", "cta")},
            "hook": (result.score.get("scenes") or [{}])[0].get("script_line", ""),
            "duration": _duration(result.video),
        }
        if from_file:
            state.mark_used(job.category, job.topic)
            if not manual:
                advance(cfg, state, job.category)
        state.data["pending"] = pending if upload else None
        state.save()

    failed = _upload_all(pending, state) if upload else []
    if failed:
        raise RuntimeError(f"uploads failed for: {', '.join(failed)} (will be retried)")

    state.data["pending"] = None
    state.add_history({k: pending[k] for k in ("created", "video", "done", "style", "hook", "duration")}
                      | {"topic": pending["job"]["topic"], "category": pending["job"]["category"]})
    state.save()
    _cleanup_runs(data_dir() / "runs", int(os.getenv("KEEP_RUNS", "7")), None)
    return pending
