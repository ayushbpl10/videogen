"""One daily run: pick topic -> generate video -> upload to each target, resumable per target."""
from __future__ import annotations

import dataclasses
import json
import logging
import re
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


def require_footage(job: Job) -> None:
    """Stock-footage videos without a Pexels/Pixabay key render as blank frames (OpenReels' AI-image fallback has
    no free quota), so fail fast instead of saving useless videos. Bypass with ALLOW_NO_FOOTAGE=true."""
    if job.visuals != "stock" or os.getenv("ALLOW_NO_FOOTAGE", "false").lower() in ("1", "true", "yes"):
        return
    if not (os.getenv("PEXELS_API_KEY") or os.getenv("PIXABAY_API_KEY")):
        raise RuntimeError("PEXELS_API_KEY (or PIXABAY_API_KEY) is required for stock visuals: without it videos "
                           "render as blank frames. Get a free key at https://www.pexels.com/api/")


def archive(pending: dict[str, Any]) -> Path:
    """Copy the finished video (+ thumbnail/captions and metadata) into DATA_DIR/library, which is never pruned,
    so videos persist on disk even when no upload credentials are configured."""
    job, meta = pending["job"], pending["meta"]
    slug = re.sub(r"[^a-z0-9]+", "-", job["topic"].lower()).strip("-")[:50] or "video"
    base = data_dir() / "library" / f"{pending['created'][:10]}-{pending['created'][11:13]}{pending['created'][14:16]}-{slug}"
    dest, n = base, 1
    while dest.exists():
        n += 1
        dest = base.with_name(f"{base.name}-{n}")
    dest.mkdir(parents=True)
    name = "long" if job.get("format") == "long" else "short"
    shutil.copy2(pending["video"], dest / f"{name}.mp4")
    for key, fname in (("thumbnail", "thumbnail.jpg"), ("captions", "captions.srt")):
        src = pending.get("opts", {}).get("youtube", {}).get(key)
        if src and Path(src).exists():
            shutil.copy2(src, dest / fname)
    (dest / "meta.json").write_text(json.dumps({
        "topic": job["topic"], "category": job["category"], "format": job.get("format", "short"),
        "title": meta["title"], "description": meta["description"], "hashtags": meta["hashtags"],
        "instagram_caption": metadata.Metadata(**meta).instagram_caption(),
        "created": pending["created"], "targets": pending["targets"], "uploaded": pending["done"],
    }, indent=2, ensure_ascii=False), encoding="utf-8")
    return dest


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
        queued = None
        if topic:
            category = category or "custom"
            entry, from_file = topic, False
        elif not category and state.data.get("queue"):
            queued = state.data["queue"].pop(0)
            category, entry, from_file = queued["category"], queued["entry"], False
            log.info("using queued short derived from a long-form video: %s", queued["entry"]["topic"])
        else:
            category, entry = pick_next(cfg, state, category)
            from_file = True
        rotation = sum(1 for h in state.data["history"] if h.get("category") == category)
        chooser = analytics.make_chooser(state.data["history"], rotation) if analytics.learning_enabled() else None
        job = build_job(cfg, category, entry, overrides, rotation, chooser)
        log.info("category=%s topic=%r format=%s visuals=%s platform=%s",
                 job.category, job.topic, job.format, job.visuals, job.platform)

        require_footage(job)
        runs = data_dir() / "runs"
        runs.mkdir(parents=True, exist_ok=True)
        if job.format == "long":
            from . import longform

            lr = longform.generate_long(job, runs)
            video, meta, hook, duration = lr.video, lr.meta, lr.meta.title, lr.duration
            opts = {"youtube": {"shorts": False, "thumbnail": str(lr.thumbnail), "captions": str(lr.srt)}}
            queue_after = [{"category": job.category, "entry": e} for e in lr.shorts]
            style = {"voice": job.voice, "format": "long"}
        else:
            result = generate.generate_video(job, runs)
            video, meta = result.video, metadata.generate_metadata(job, result.score)
            hook = (result.score.get("scenes") or [{}])[0].get("script_line", "")
            duration = _duration(video)
            opts = {"instagram": {"trial": job.instagram_trial}}
            queue_after = []
            style = {k: getattr(job, k) for k in ("archetype", "voice", "pacing", "visuals", "cta")}
        log.info("video ready: %s | title: %s", video, meta.title)
        pending = {
            "job": dataclasses.asdict(job),
            "video": str(video),
            "meta": dataclasses.asdict(meta),
            "targets": job.upload,
            "opts": opts,
            "queue_after": queue_after,
            "done": {},
            "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "style": style,
            "hook": hook,
            "duration": duration,
        }
        if from_file:
            state.mark_used(job.category, job.topic)
            if not manual:
                advance(cfg, state, job.category)
        pending["archive"] = str(archive(pending))
        log.info("saved to %s", pending["archive"])
        state.data["pending"] = pending if upload else None
        state.save()

    failed = _upload_all(pending, state) if upload else []
    if failed:
        raise RuntimeError(f"uploads failed for: {', '.join(failed)} (will be retried)")

    yt_id = pending["done"].get("youtube")
    if pending.get("queue_after") and yt_id and not str(yt_id).startswith("SKIPPED"):
        for item in pending["queue_after"]:
            item["entry"]["link"] = f"https://youtu.be/{yt_id}"
        state.data.setdefault("queue", []).extend(pending["queue_after"])
        log.info("queued %d derived short(s)", len(pending["queue_after"]))
    if pending.get("archive"):
        meta_path = Path(pending["archive"]) / "meta.json"
        if meta_path.exists():
            m = json.loads(meta_path.read_text(encoding="utf-8"))
            m["uploaded"] = pending["done"]
            meta_path.write_text(json.dumps(m, indent=2, ensure_ascii=False), encoding="utf-8")
    state.data["pending"] = None
    state.add_history({k: pending[k] for k in ("created", "video", "done", "style", "hook", "duration")}
                      | {"topic": pending["job"]["topic"], "category": pending["job"]["category"]})
    state.save()
    _cleanup_runs(data_dir() / "runs", int(os.getenv("KEEP_RUNS", "7")), None)
    return pending
