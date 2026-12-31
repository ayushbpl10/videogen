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

from . import analytics, characters, elevenlabs_tts, events, failures, generate, metadata, postprocess, safety, settings, status, videocheck
from .genvis import ProviderExhausted, usage
from .topics import Job, State, advance, build_job, load_topics, pick_next
from .uploaders import instagram, youtube

log = logging.getLogger("videogen.pipeline")
UPLOADERS = {"youtube": youtube, "instagram": instagram}
STATE_LOCK = threading.RLock()


def data_dir() -> Path:
    return Path(os.getenv("DATA_DIR", "/data"))


def state_path(profile: str = "main") -> Path:
    """The main channel keeps state.json; the cartoon channel has its own rotation, history and held list."""
    return data_dir() / ("state.json" if profile == "main" else f"state_{profile}.json")


def channel_opts(job: Any) -> dict[str, Any]:
    """YouTube upload options that select a job's channel and audience (cartoons: own channel, made for kids)."""
    kind, kids = (job.get("kind", "main"), job.get("made_for_kids", False)) if isinstance(job, dict) else (job.kind, job.made_for_kids)
    return {} if kind == "main" else {"profile": kind, "made_for_kids": bool(kids)}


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


META_FIELDS = {"title", "description", "hashtags", "ig_hook", "title_options", "language", "kind", "youtube_tags"}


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
    safe_meta = {k: v for k, v in meta.items() if k in META_FIELDS}
    meta_obj = metadata.Metadata(**safe_meta)
    (dest / "meta.json").write_text(json.dumps({
        "topic": job["topic"], "category": job["category"], "format": job.get("format", "short"),
        "language": job.get("language", "hi"), "kind": job.get("kind", "main"),
        "made_for_kids": bool(job.get("made_for_kids", False)),
        "title": meta["title"], "description": meta["description"], "hashtags": meta["hashtags"],
        "youtube_tags": meta.get("youtube_tags", []),
        "youtube_description": meta_obj.youtube_description(shorts=job.get("format") != "long"),
        "instagram_caption": meta_obj.instagram_caption(),
        "created": pending["created"], "targets": pending["targets"], "uploaded": pending["done"],
    }, indent=2, ensure_ascii=False), encoding="utf-8")
    return dest


def _is_auth_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return type(exc).__name__ == "RefreshError" or "invalid_grant" in msg or "token has been expired or revoked" in msg


def _upload_all(pending: dict[str, Any], state: State) -> list[str]:
    """Upload to every target not yet done. Returns the list of targets that failed."""
    video = Path(pending["video"])
    safe_meta = {k: v for k, v in pending["meta"].items() if k in META_FIELDS}
    meta = metadata.Metadata(**safe_meta)
    pending["upload_attempts"] = int(pending.get("upload_attempts", 0)) + 1
    failed = []
    for target in pending["targets"]:
        if target in pending["done"]:
            continue
        mod = UPLOADERS[target]
        job_kind = pending.get("job", {}).get("kind", "main")
        if target == "youtube":
            profile = "cartoon" if job_kind == "cartoon" else ""
            made_for_kids = bool(pending.get("job", {}).get("made_for_kids", False)) if job_kind == "cartoon" else False
            pending.setdefault("opts", {}).setdefault("youtube", {})
            pending["opts"]["youtube"]["profile"] = profile
            pending["opts"]["youtube"]["made_for_kids"] = made_for_kids
        else:
            if target == "instagram":
                job_lang = str(pending.get("job", {}).get("language") or meta.language or "").strip().lower()
                if job_lang != "hi":
                    log.info("skipping instagram upload for non-Hindi video (language=%r)", job_lang)
                    pending["done"][target] = "SKIPPED:non-hindi"
                    state.data["pending"] = pending
                    state.save()
                    continue
            profile = "cartoon" if job_kind == "cartoon" else ""
            if profile:
                pending.setdefault("opts", {}).setdefault(target, {})["profile"] = profile
            yt_id = str(pending["done"].get("youtube") or "")
            if target == "instagram" and yt_id and not yt_id.startswith(("FAILED", "SKIPPED")):
                pending.setdefault("opts", {}).setdefault("instagram", {})["youtube_url"] = f"https://youtu.be/{yt_id}"
        if not (mod.configured(profile) if profile else mod.configured()):
            log.error("%s requested but credentials are not set; skipping", target)
            pending["done"][target] = "SKIPPED:not-configured"
            continue
        status.set_stage("uploading", target=target)
        try:
            pending["done"][target] = mod.upload(video, meta, **pending.get("opts", {}).get(target, {}))
            events.emit("upload_ok", target=target, id=pending["done"][target], title=meta.title)
        except Exception as e:
            log.exception("%s upload failed", target)
            if isinstance(e, ProviderExhausted):
                pending["quota_error"] = e.reason or str(e)
                usage.mark_exhausted(f"{target}:{job_kind}", "day")
            elif _is_auth_error(e):
                pending["auth_error"] = True
            events.emit("upload_failed", target=target, error=str(e)[:300], title=meta.title)
            failures.record_failure("upload_failed", e, stage="upload", target=target,
                                    topic=pending.get("job", {}).get("topic", ""),
                                    category=pending.get("job", {}).get("category", ""), title=meta.title)
            failed.append(target)
        state.data["pending"] = pending
        state.save()
    return failed


def run_once(*args, **kwargs) -> dict[str, Any]:
    with STATE_LOCK:
        settings.apply()
        started = time.time()
        events.emit("run_started")
        status.set_stage("topic")
        try:
            result = _run_once(*args, **kwargs)
        except Exception as e:
            events.emit("run_failed", error=str(e)[:300], seconds=int(time.time() - started))
            stg = status.read().get("stage", "generating")
            failures.record_failure("run_failed", e, stage=stg, seconds=int(time.time() - started))
            status.idle()
            raise
        events.emit("run_finished", topic=result["job"]["topic"], category=result["job"]["category"],
                    format=result["job"].get("format", "short"), seconds=int(time.time() - started),
                    uploaded={k: v for k, v in result["done"].items()}, archive=result.get("archive"))
        status.idle()
        return result


def collect_metrics() -> int:
    with STATE_LOCK:
        total = 0
        for profile in ("main", "cartoon"):
            if profile == "cartoon" and not (youtube.configured("cartoon") or instagram.configured("cartoon")):
                continue
            st = State(state_path(profile))
            total += analytics.collect(st)
            ins = analytics.insights(st)
            out = data_dir() / f"analytics_{profile}.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(ins, indent=2, ensure_ascii=False), encoding="utf-8")
        return total


def _produce_once(job: Job, runs: Path):
    if job.format == "long":
        from . import longform

        lr = longform.generate_long(job, runs)
        video, meta, hook, duration = lr.video, lr.meta, lr.meta.title, lr.duration
        script_text = " ".join(ln.text for s in lr.script.sections for ln in s.lines) if lr.script else ""
        tts = "elevenlabs" if (job.language == "hi" and (lr.video.parent / "tts" / "elevenlabs").exists()) else None
        opts = {"youtube": {"shorts": False, "thumbnail": str(lr.thumbnail), "captions": str(lr.srt), **channel_opts(job)}}
        queue_after = [{"category": job.category, "entry": e} for e in lr.shorts]
        style = {"voice": job.voice, "format": "long"}
    else:
        result = generate.generate_video(job, runs)
        status.set_stage("metadata")
        tts = result.score.get("tts")
        video, meta = result.video, metadata.generate_metadata(job, result.score)
        script_text = " ".join(s.get("script_line", "") for s in result.score.get("scenes", []))
        hook = (result.score.get("scenes") or [{}])[0].get("script_line", "")
        duration = _duration(video)
        opts = {"instagram": {"trial": job.instagram_trial}}
        thumb = result.run_dir / "thumbnail.jpg"
        if thumb.exists():
            opts["youtube"] = {"thumbnail": str(thumb)}
        if channel_opts(job):
            opts["youtube"] = {**opts.get("youtube", {}), **channel_opts(job)}
        queue_after = []
        style = {k: getattr(job, k) for k in ("archetype", "voice", "pacing", "visuals", "cta")}
    meta.language, meta.kind = job.language, job.kind
    return video, meta, hook, duration, opts, queue_after, style, script_text, tts


def _produce(job: Job, runs: Path):
    """Automated feedback & quality-scoring loop: generates, cleans metadata, scores across Audio (35),
    Video (35), Output (20) & Polish (10), and repeats targeted fixes (loudness normalization, clean edge_tts
    narration, visual re-render) up to MAX_VIDEO_QUALITY_CYCLES until a video clears VIDEO_PUBLISH_MIN_SCORE."""
    max_cycles = videocheck.max_quality_cycles()
    tts_env = "CARTOON_HINDI_TTS" if job.kind == "cartoon" else "HINDI_TTS"
    prev_tts = os.environ.get(tts_env)
    last_video = last_meta = None
    try:
        for attempt in range(1, max_cycles + 1):
            video, meta, hook, duration, opts, queue_after, style, script_text, tts = _produce_once(job, runs)
            meta = videocheck.fix_metadata_issues(meta, job.topic, job.language)
            last_video, last_meta = video, meta
            try:
                meta = safety.vet_metadata(meta, job.topic, job.language, kids=job.kind == "cartoon")
                videocheck.verify(video, job.topic, job.language, script_text, kids=job.kind == "cartoon",
                                  meta=meta, fmt=job.format, attempt=attempt)
                if tts == "elevenlabs" and elevenlabs_tts.attribution_needed():
                    meta.title = elevenlabs_tts.attribute(meta.title)
                    meta.description += "\n\nVoice: elevenlabs.io"
                return video, meta, hook, duration, opts, queue_after, style
            except safety.ContentBlocked as blocked:
                joined = " ".join(str(r) for r in (blocked.reasons or [])).lower()
                if "effectively silent" in joined:
                    norm = videocheck.auto_normalize_audio(video, video.with_name("normalized.mp4"))
                    if norm:
                        events.emit("video_check_autofix", topic=job.topic, reason="low_volume",
                                    action="normalize_audio", attempt=attempt)
                        videocheck.verify(norm, job.topic, job.language, script_text, kids=job.kind == "cartoon",
                                          meta=meta, fmt=job.format, attempt=attempt)
                        if tts == "elevenlabs" and elevenlabs_tts.attribution_needed():
                            meta.title = elevenlabs_tts.attribute(meta.title)
                            meta.description += "\n\nVoice: elevenlabs.io"
                        return norm, meta, hook, duration, opts, queue_after, style
                is_audio = any(k in joined for k in ("spoken prompt leak", "language mismatch",
                                                    "audio track incorrect", "missing audio", "silence"))
                is_visual = any(k in joined for k in ("frozen frames", "black frames", "orientation mismatch",
                                                      "visuals do not match", "composite video score", "below minimum"))
                if attempt < max_cycles and (is_audio or is_visual):
                    action = "retry_edge_tts" if (is_audio and job.language == "hi") else "rerender_video"
                    log.warning("quality cycle %d/%d failed for %r (%s); applying %s",
                                attempt, max_cycles, job.topic, joined[:140], action)
                    events.emit("video_check_autofix", topic=job.topic, reason="quality_cycle_retry",
                                action=action, attempt=attempt)
                    if action == "retry_edge_tts":
                        os.environ[tts_env] = "edge_tts"
                    continue
                blocked.video, blocked.meta = last_video, last_meta
                raise
    finally:
        if prev_tts is None:
            os.environ.pop(tts_env, None)
        else:
            os.environ[tts_env] = prev_tts


def _variants(job: Job, entry: Any) -> list[dict[str, Any]]:
    """Queue items for the other languages of a topic. A variant itself never fans out again."""
    base = {"topic": entry} if isinstance(entry, str) else dict(entry)
    return [{"category": job.category, "sameday": True, "entry": {**base, "language": lang, "languages": [lang]}}
            for lang in job.languages if lang != job.language]


def due(today: Any = None, profile: str = "main") -> bool:
    """False when RUN_EVERY_DAYS (CARTOON_RUN_EVERY_DAYS for the cartoon channel) is 2 or more and a video was already
    made fewer than that many days ago."""
    n = int(os.getenv("RUN_EVERY_DAYS" if profile == "main" else f"{profile.upper()}_RUN_EVERY_DAYS", "1"))
    if n <= 1:
        return True
    from datetime import date

    made = [h["created"][:10] for h in State(state_path(profile)).data["history"] if h.get("created")]
    if not made:
        return True
    today = today or date.today()
    return (today - date.fromisoformat(max(made))).days >= n


def sameday_pending(profile: str = "main") -> bool:
    """True when the next queued item is another language of the topic just made (to be produced right away)."""
    q = State(state_path(profile)).data.get("queue") or []
    return bool(q and q[0].get("sameday"))


def videos_today(profile: str = "main", today: str | None = None) -> int:
    """How many videos were produced today for this channel profile."""
    today = today or time.strftime("%Y-%m-%d")
    st = State(state_path(profile))
    return sum(1 for h in st.data.get("history", []) if str(h.get("created", ""))[:10] == today)


def has_quota(profile: str = "main") -> bool:
    """True if there is quota available today to generate another video."""
    max_videos = int(os.getenv("MAX_VIDEOS_PER_DAY", "10"))
    if videos_today(profile) >= max_videos:
        log.info("%s has reached daily ceiling of %d videos", profile, max_videos)
        return False
    if usage.is_exhausted(f"youtube:{profile}", "day"):
        log.info("%s YouTube daily upload quota exhausted", profile)
        return False
    from .genvis import chain
    return chain.has_quota()


def _hold(state: State, job: Job, reasons: list[str], video: Path | None, meta: Any) -> dict[str, Any]:
    """Keep a blocked video (if one was rendered) in library/held for human review; nothing is uploaded."""
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    slug = re.sub(r"[^a-z0-9]+", "-", job.topic.lower()).strip("-")[:50] or "video"
    folder = None
    if video and Path(video).exists():
        base = data_dir() / "library" / "held" / f"{stamp[:10]}-{stamp[11:13]}{stamp[14:16]}-{slug}"
        folder, n = base, 1
        while folder.exists():
            n += 1
            folder = base.with_name(f"{base.name}-{n}")
        folder.mkdir(parents=True)
        shutil.copy2(video, folder / ("long.mp4" if job.format == "long" else "short.mp4"))
        (folder / "meta.json").write_text(json.dumps({
            "topic": job.topic, "category": job.category, "format": job.format, "language": job.language,
            "title": getattr(meta, "title", job.topic), "description": getattr(meta, "description", ""),
            "hashtags": getattr(meta, "hashtags", []), "created": stamp, "targets": job.upload, "uploaded": {},
            "held": reasons, "metadata": dataclasses.asdict(meta) if meta else None, "job": dataclasses.asdict(job),
        }, indent=2, ensure_ascii=False), encoding="utf-8")
    record = {"topic": job.topic, "category": job.category, "language": job.language, "reasons": reasons,
              "when": stamp, "folder": str(folder) if folder else None}
    state.data.setdefault("held", []).append(record)
    state.data["held"] = state.data["held"][-50:]
    events.emit("run_held", topic=job.topic, category=job.category, reasons=reasons[:3])
    failures.record_failure("content_held", "; ".join(reasons), stage="safety", job=job, reasons=reasons)
    log.warning("HELD for human review (%s): %s", job.topic, "; ".join(reasons))
    return {"job": dataclasses.asdict(job), "video": str(video) if video else None,
            "archive": str(folder) if folder else None, "done": {}, "held": reasons}


def release(name: str) -> dict[str, Any]:
    """Upload a held video after a human has reviewed it: `videogen release <folder name under library/held>`."""
    with STATE_LOCK:
        folder = data_dir() / "library" / "held" / name
        meta_path = folder / "meta.json"
        if not meta_path.exists():
            raise FileNotFoundError(f"no held video named {name!r} in {folder.parent}")
        rec = json.loads(meta_path.read_text(encoding="utf-8-sig"))
        video = next(folder / f for f in ("long.mp4", "short.mp4") if (folder / f).exists())
        meta = metadata.Metadata(**rec["metadata"])
        job = rec["job"]
        pending = {"job": job, "video": str(video), "meta": rec["metadata"], "targets": rec["targets"],
                   "opts": {"youtube": {"shorts": rec["format"] != "long", **channel_opts(job)}}, "done": {}}
        state = State(state_path(job.get("kind", "main")))
        prev_pending = state.data.get("pending")
        try:
            failed = _upload_all(pending, state)
            if failed:
                raise RuntimeError(f"uploads failed for: {', '.join(failed)}")
            rec["uploaded"], rec["released"] = pending["done"], time.strftime("%Y-%m-%dT%H:%M:%S")
            rec.pop("held", None)
            meta_path.write_text(json.dumps(rec, indent=2, ensure_ascii=False), encoding="utf-8")
            base_dest = folder.parent.parent / name
            dest, n = base_dest, 1
            while dest.exists():
                n += 1
                dest = base_dest.with_name(f"{base_dest.name}-{n}")
            shutil.move(str(folder), str(dest))
            state.data["held"] = [h for h in state.data.get("held", []) if h.get("folder") != str(folder)]
            events.emit("held_released", title=meta.title, uploaded=pending["done"])
            return {"folder": str(dest), "done": pending["done"]}
        finally:
            state.data["pending"] = prev_pending
            state.save()
            status.idle()


def retry_unuploaded(profile: str = "main") -> dict[str, str]:
    """Scan DATA_DIR/library and retry uploading any videos with missing, skipped, or failed YouTube/Instagram uploads."""
    lib = data_dir() / "library"
    if not lib.exists():
        return {}
    with STATE_LOCK:
        results: dict[str, str] = {}
        st = State(state_path(profile))
        prev_stage = status.read().get("stage", "idle")
        yt_stopped = False
        try:
            for folder in sorted(lib.iterdir(), key=lambda p: p.name):
                if not folder.is_dir() or folder.name == "held":
                    continue
                meta_path = folder / "meta.json"
                if not meta_path.exists():
                    continue
                try:
                    m = json.loads(meta_path.read_text(encoding="utf-8-sig"))
                except (ValueError, OSError):
                    continue

                if m.get("kind", "main") != profile:
                    continue

                if st.data.get("pending"):
                    pend_archive = st.data["pending"].get("archive")
                    if pend_archive and Path(pend_archive).name == folder.name:
                        continue

                targets = m.get("targets")
                is_short = m.get("format", "short") != "long"
                lang = str(m.get("language") or "hi").strip().lower()
                ig_mod = UPLOADERS["instagram"]
                ig_prof = "" if profile == "main" else profile
                want_yt = not yt_stopped and (targets is None or "youtube" in targets)
                want_ig = is_short and lang == "hi" and (ig_mod.configured(ig_prof) if ig_prof else ig_mod.configured()) and (
                    targets is None or "instagram" in targets
                )

                uploaded = m.get("uploaded", {})
                yt_id = uploaded.get("youtube")
                need_yt = want_yt and not (yt_id and not str(yt_id).startswith(("FAILED", "SKIPPED")))
                ig_id = uploaded.get("instagram")
                need_ig = want_ig and not (ig_id and not str(ig_id).startswith(("FAILED", "SKIPPED")))
                if not need_yt and not need_ig:
                    continue

                v = folder / ("long.mp4" if m.get("format") == "long" else "short.mp4")
                if not v.exists():
                    v = folder / "short.mp4" if (folder / "short.mp4").exists() else folder / "long.mp4"
                    if not v.exists():
                        continue

                safe_meta = {k: val for k, val in m.items() if k in META_FIELDS}
                safe_meta.setdefault("title", folder.name)
                safe_meta.setdefault("description", "")
                meta_obj = metadata.Metadata(**safe_meta)
                meta_obj.title = characters.proofread_devanagari(meta_obj.title)
                meta_obj.description = characters.proofread_devanagari(meta_obj.description)

                if need_yt:
                    mod = UPLOADERS["youtube"]
                    if not (mod.configured(profile) if profile != "main" else mod.configured()):
                        log.warning("cannot retry %s: youtube %s channel not configured", folder.name, profile)
                    else:
                        thumb = folder / "thumbnail.jpg"
                        captions = folder / "captions.srt"
                        opts = {
                            "shorts": is_short,
                            "thumbnail": str(thumb) if thumb.exists() else None,
                            "captions": str(captions) if captions.exists() else None,
                            **channel_opts(m),
                        }
                        status.set_stage("uploading", target="youtube")
                        try:
                            vid = mod.upload(v, meta_obj, **opts)
                            uploaded["youtube"] = vid
                            m["uploaded"] = uploaded
                            meta_path.write_text(json.dumps(m, indent=2, ensure_ascii=False), encoding="utf-8")
                            events.emit("upload_ok", target="youtube", id=vid, title=meta_obj.title)
                            results[folder.name] = vid
                            log.info("retried upload succeeded for %s: https://youtu.be/%s", folder.name, vid)
                            created_ts = m.get("created", time.strftime("%Y-%m-%dT%H:%M:%S"))
                            topic_name = m.get("topic", folder.name)
                            if not any(h.get("video") == str(v) or (h.get("topic") == topic_name and h.get("created") == created_ts)
                                       for h in st.data.get("history", [])):
                                st.add_history({
                                    "created": created_ts,
                                    "video": str(v),
                                    "done": uploaded,
                                    "topic": topic_name,
                                    "category": m.get("category", "unknown"),
                                })
                            st.save()
                        except Exception as e:
                            log.exception("retry upload failed for %s", folder.name)
                            events.emit("upload_failed", target="youtube", error=str(e)[:300], title=meta_obj.title)
                            failures.record_failure("upload_retry_failed", e, stage="upload", target="youtube",
                                                    topic=m.get("topic", ""), category=m.get("category", ""), folder=folder.name)
                            if isinstance(e, ProviderExhausted):
                                usage.mark_exhausted(f"youtube:{profile}", "day")
                                yt_stopped = True
                            elif _is_auth_error(e):
                                log.error("YouTube %s OAuth token expired/revoked; run `videogen auth-youtube%s`",
                                          profile, f" --profile {profile}" if profile != "main" else "")
                                yt_stopped = True

                if need_ig:
                    status.set_stage("uploading", target="instagram")
                    yt_done = str(uploaded.get("youtube") or "")
                    ig_kw: dict[str, Any] = {}
                    if ig_prof:
                        ig_kw["profile"] = ig_prof
                    if yt_done and not yt_done.startswith(("FAILED", "SKIPPED")):
                        ig_kw["youtube_url"] = f"https://youtu.be/{yt_done}"
                    try:
                        media_id = ig_mod.upload(v, meta_obj, **ig_kw)
                        uploaded["instagram"] = media_id
                        m["uploaded"] = uploaded
                        meta_path.write_text(json.dumps(m, indent=2, ensure_ascii=False), encoding="utf-8")
                        events.emit("upload_ok", target="instagram", id=media_id, title=meta_obj.title)
                        results[f"{folder.name}:instagram"] = media_id
                        log.info("retried instagram upload succeeded for %s: %s", folder.name, media_id)
                    except Exception as e:
                        log.exception("retry instagram upload failed for %s", folder.name)
                        events.emit("upload_failed", target="instagram", error=str(e)[:300], title=meta_obj.title)
                        failures.record_failure("upload_retry_failed", e, stage="upload", target="instagram",
                                                topic=m.get("topic", ""), category=m.get("category", ""), folder=folder.name)
        finally:
            if prev_stage == "idle":
                status.idle()
            else:
                status.set_stage(prev_stage)
        return results


def refresh_metadata(profile: str = "main", dry_run: bool = False, update_youtube: bool = True,
                     limit: int = 50) -> list[dict[str, Any]]:
    """Upgrade titles, descriptions, hashtags and YouTube tags on existing archived videos and live YouTube uploads.
    Safe to run repeatedly (idempotent) and supports dry_run to preview changes first."""
    results: list[dict[str, Any]] = []
    seen_yt: set[str] = set()
    yt_prof = "" if profile == "main" else profile
    can_yt = update_youtube and youtube.configured(yt_prof)
    yt_update_ok = can_yt
    lib = data_dir() / "library"
    if lib.exists():
        for folder in sorted(lib.iterdir(), key=lambda p: p.name):
            if not folder.is_dir() or folder.name == "held":
                continue
            meta_path = folder / "meta.json"
            if not meta_path.exists():
                continue
            try:
                rec = json.loads(meta_path.read_text(encoding="utf-8-sig"))
            except (ValueError, OSError):
                continue
            if rec.get("kind", "main") != profile:
                continue
            shorts = rec.get("format") != "long"
            old_title = str(rec.get("title") or folder.name)
            safe_meta = {k: v for k, v in rec.items() if k in META_FIELDS}
            safe_meta.setdefault("title", old_title)
            safe_meta.setdefault("description", "")
            meta_obj = metadata.Metadata(**safe_meta)
            topic = str(rec.get("topic") or old_title)
            upgraded = metadata.enhance_metadata(meta_obj, topic=topic, shorts=shorts)
            try:
                upgraded = safety.vet_metadata(upgraded, topic, upgraded.language, kids=upgraded.kind == "cartoon")
            except Exception as e:
                log.warning("refresh skipped %s (safety: %s)", folder.name, e)
                results.append({"source": folder.name, "video_id": None, "old_title": old_title,
                                "new_title": upgraded.title, "hashtags": upgraded.youtube_hashtags(shorts=shorts),
                                "updated_youtube": False, "error": f"safety: {e}"})
                continue
            yt_id = str((rec.get("uploaded") or {}).get("youtube") or "")
            is_real_yt = bool(yt_id and not yt_id.startswith(("FAILED", "SKIPPED")))
            if is_real_yt:
                seen_yt.add(yt_id)
            updated_yt = False
            err = None
            if not dry_run:
                rec["title"] = upgraded.title
                rec["description"] = upgraded.description
                rec["hashtags"] = upgraded.hashtags
                rec["youtube_tags"] = upgraded.youtube_tags
                rec["youtube_description"] = upgraded.youtube_description(shorts=shorts)
                rec["instagram_caption"] = upgraded.instagram_caption()
                meta_path.write_text(json.dumps(rec, indent=2, ensure_ascii=False), encoding="utf-8")
                if yt_update_ok and is_real_yt:
                    try:
                        youtube.update_metadata(yt_id, upgraded, shorts=shorts, profile=yt_prof)
                        updated_yt = True
                    except Exception as e:
                        err = str(e)
                        log.warning("failed updating YouTube video %s: %s", yt_id, e)
                        if "youtube.force-ssl" in err:
                            yt_update_ok = False
            item: dict[str, Any] = {
                "source": folder.name,
                "video_id": yt_id if is_real_yt else None,
                "old_title": old_title,
                "new_title": upgraded.title,
                "hashtags": upgraded.youtube_hashtags(shorts=shorts),
                "updated_youtube": updated_yt,
            }
            if err:
                item["error"] = err
            results.append(item)

    if can_yt and (dry_run or yt_update_ok):
        for v in youtube.list_uploads(profile=yt_prof, limit=limit):
            vid = v["id"]
            if vid in seen_yt:
                continue
            shorts = bool(v.get("shorts", True))
            lang = "hi" if str(v.get("language", "")).lower().startswith("hi") else "en"
            meta_obj = metadata.Metadata(
                title=v.get("title", ""),
                description=v.get("description", ""),
                hashtags=list(v.get("tags") or []),
                language=lang,
                kind=profile,
                youtube_tags=list(v.get("tags") or []),
            )
            upgraded = metadata.enhance_metadata(meta_obj, topic=v.get("title", ""), shorts=shorts)
            try:
                upgraded = safety.vet_metadata(upgraded, v.get("title", ""), lang, kids=profile == "cartoon")
            except Exception as e:
                log.warning("refresh skipped YouTube %s (safety: %s)", vid, e)
                results.append({"source": f"youtube:{vid}", "video_id": vid, "old_title": v.get("title", ""),
                                "new_title": upgraded.title, "hashtags": upgraded.youtube_hashtags(shorts=shorts),
                                "updated_youtube": False, "error": f"safety: {e}"})
                continue
            updated_yt = False
            err = None
            if not dry_run:
                if not yt_update_ok:
                    continue
                try:
                    youtube.update_metadata(vid, upgraded, shorts=shorts, profile=yt_prof)
                    updated_yt = True
                except Exception as e:
                    err = str(e)
                    log.warning("failed updating YouTube video %s: %s", vid, e)
                    if "youtube.force-ssl" in err:
                        yt_update_ok = False
            item = {
                "source": f"youtube:{vid}",
                "video_id": vid,
                "old_title": v.get("title", ""),
                "new_title": upgraded.title,
                "hashtags": upgraded.youtube_hashtags(shorts=shorts),
                "updated_youtube": updated_yt,
            }
            if err:
                item["error"] = err
            results.append(item)
    return results


def verify_library(profile: str = "main") -> dict[str, Any]:
    """Post-run feedback & verification gate: audit every archived video in DATA_DIR/library for YouTube upload,
    Instagram Short upload (when configured), and clean refreshed metadata. Persists verification_<profile>.json
    and records a failure report when any gaps remain."""
    lib = data_dir() / "library"
    ig_prof = "" if profile == "main" else profile
    ig_mod = UPLOADERS["instagram"]
    check_ig = bool(ig_mod.configured(ig_prof) if ig_prof else ig_mod.configured())
    total = yt_ok = ig_ok = shorts_total = meta_ok = 0
    issues: list[dict[str, Any]] = []
    if lib.exists():
        for folder in sorted(lib.iterdir(), key=lambda p: p.name):
            if not folder.is_dir() or folder.name == "held":
                continue
            meta_path = folder / "meta.json"
            if not meta_path.exists():
                continue
            try:
                m = json.loads(meta_path.read_text(encoding="utf-8-sig"))
            except (ValueError, OSError):
                continue
            if m.get("kind", "main") != profile:
                continue
            total += 1
            probs: list[str] = []
            is_short = m.get("format", "short") != "long"
            lang = str(m.get("language") or "hi").strip().lower()
            uploaded = m.get("uploaded") or {}
            yt_id = str(uploaded.get("youtube") or "")
            if yt_id and not yt_id.startswith(("FAILED", "SKIPPED")):
                yt_ok += 1
            else:
                probs.append(f"missing YouTube ({yt_id or 'none'})")
            if is_short and check_ig and lang == "hi":
                shorts_total += 1
                ig_id = str(uploaded.get("instagram") or "")
                if ig_id and not ig_id.startswith(("FAILED", "SKIPPED")):
                    ig_ok += 1
                else:
                    probs.append(f"missing Instagram ({ig_id or 'none'})")
            yd = str(m.get("youtube_description") or "")
            tags = m.get("hashtags") or []
            yd_low = yd.lower()
            m_ok = bool(yd and tags and "#reels" not in yd_low and (not is_short or "#shorts" in yd_low))
            if m_ok:
                meta_ok += 1
            else:
                probs.append("metadata needs refresh")
            if probs:
                issues.append({"folder": folder.name, "format": m.get("format", "short"), "problems": probs})
    summary: dict[str, Any] = {
        "profile": profile, "total": total, "yt_ok": yt_ok, "shorts_total": shorts_total,
        "ig_ok": ig_ok, "meta_ok": meta_ok, "issues": issues,
    }
    report_path = data_dir() / f"verification_{profile}.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    if issues:
        events.emit("verification_failed", profile=profile, total=total, yt_ok=yt_ok,
                    ig_ok=ig_ok, shorts_total=shorts_total, meta_ok=meta_ok, issue_count=len(issues))
        failures.record_failure("verification_failed", f"{len(issues)} video(s) failed verification",
                                stage="verify", profile=profile, summary=summary)
        log.warning("verification gate (%s): %d/%d video(s) have gaps (yt=%d/%d ig=%d/%d meta=%d/%d)",
                    profile, len(issues), total, yt_ok, total, ig_ok, shorts_total, meta_ok, total)
    else:
        events.emit("verification_ok", profile=profile, total=total, yt_ok=yt_ok,
                    ig_ok=ig_ok, shorts_total=shorts_total, meta_ok=meta_ok)
        log.info("verification gate (%s): OK (%d/%d videos verified)", profile, total, total)
    return summary


def _record_done(pending: dict[str, Any], state: State, upload: bool) -> None:
    if pending.get("archive"):
        meta_path = Path(pending["archive"]) / "meta.json"
        if meta_path.exists():
            m = json.loads(meta_path.read_text(encoding="utf-8-sig"))
            m["uploaded"] = pending["done"]
            meta_path.write_text(json.dumps(m, indent=2, ensure_ascii=False), encoding="utf-8")
    if upload:
        state.data["pending"] = None
    state.add_history({k: pending[k] for k in ("created", "video", "done", "style", "hook", "duration")}
                      | {"topic": pending["job"]["topic"], "category": pending["job"]["category"]})
    state.save()


def _run_once(
    topics_file: str,
    category: str | None = None,
    topic: str | None = None,
    overrides: dict[str, Any] | None = None,
    upload: bool = True,
    profile: str = "main",
) -> dict[str, Any]:
    """Raises RuntimeError if generation or any upload failed (pending uploads are retried on the next call)."""
    cfg = load_topics(topics_file)
    state = State(state_path(profile))
    manual = bool(category or topic)

    pending = state.data.get("pending")
    if pending and not manual and upload:
        log.info("resuming uploads for pending video: %s", pending["job"]["topic"])
    else:
        if upload and not manual:
            retry_unuploaded(profile)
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
        status.set_stage("generating", topic=job.topic, category=job.category, format=job.format, visuals=job.visuals)

        require_footage(job)
        runs = data_dir() / "runs"
        runs.mkdir(parents=True, exist_ok=True)
        try:
            video, meta, hook, duration, opts, queue_after, style = _produce(job, runs)
        except safety.ContentBlocked as blocked:
            if from_file:                       # do not retry the same topic tomorrow; a human decides via `release`
                state.mark_used(job.category, job.topic)
                if not manual:
                    advance(cfg, state, job.category)
            held = _hold(state, job, blocked.reasons, blocked.video, blocked.meta)
            state.save()
            return held
        log.info("video ready: %s | title: %s", video, meta.title)
        events.emit("video_ready", topic=job.topic, category=job.category, format=job.format, title=meta.title,
                    duration=round(float(duration or 0), 1))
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
            "variants": _variants(job, entry),
        }
        if from_file:
            state.mark_used(job.category, job.topic)
            if not manual:
                advance(cfg, state, job.category)
        status.set_stage("archive")
        pending["archive"] = str(archive(pending))
        log.info("saved to %s", pending["archive"])
        if upload:
            state.data["pending"] = pending
        state.save()

    failed = _upload_all(pending, state) if upload else []
    if failed:
        max_attempts = int(os.getenv("MAX_PENDING_UPLOAD_RETRIES", "3"))
        q_err = pending.get("quota_error")
        if q_err or pending.get("auth_error") or pending.get("upload_attempts", 0) >= max_attempts:
            tag = "FAILED:quota-exceeded" if q_err else ("FAILED:auth-expired" if pending.get("auth_error") else "FAILED:upload")
            for t in failed:
                pending["done"][t] = tag
            _record_done(pending, state, upload)
            if q_err:
                raise ProviderExhausted("youtube", str(q_err))
            raise RuntimeError(f"uploads failed for: {', '.join(failed)} (archived for retry-uploads)")
        raise RuntimeError(f"uploads failed for: {', '.join(failed)} (will be retried)")

    yt_id = pending["done"].get("youtube")
    if pending.get("queue_after") and yt_id and not str(yt_id).startswith("SKIPPED"):
        for item in pending["queue_after"]:
            item["entry"]["link"] = f"https://youtu.be/{yt_id}"
        state.data.setdefault("queue", []).extend(pending["queue_after"])
        log.info("queued %d derived short(s)", len(pending["queue_after"]))
    if pending.get("variants"):                  # the same topic in the other language(s), made later today
        state.data["queue"] = pending["variants"] + state.data.get("queue", [])
        log.info("queued %d language variant(s) for today", len(pending["variants"]))
    _record_done(pending, state, upload)
    runs_dir = data_dir() / "runs"
    if runs_dir.exists():
        _cleanup_runs(runs_dir, int(os.getenv("KEEP_RUNS", "7")), None)
    return pending
