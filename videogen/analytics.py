"""Feedback loop & content analytics: collect per-video metrics from YouTube and Instagram (main + cartoon),
sync backfilled library uploads, score them, break down performance by content parameters, and guide style choices."""
from __future__ import annotations

import json
import logging
import os
import random
import statistics
import zlib
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from .topics import ROTATABLE, State
from .uploaders import instagram, youtube

log = logging.getLogger("videogen.analytics")
FMT = "%Y-%m-%dT%H:%M:%S"
MIN_AGE_H = 48          # Instagram insights can lag up to 48h
MAX_AGE_D = 30
RECOLLECT_H = 24
PARAM_DIMS = ("category", "language", "duration_bucket", "publish_hour_utc", "hook", *ROTATABLE)


def _is_real_id(ident: Any) -> bool:
    s = str(ident or "").strip()
    return bool(s and not s.startswith(("SKIPPED", "FAILED")))


def _duration_bucket(duration: float | int | None) -> str | None:
    if not duration or duration <= 0:
        return None
    if duration < 30:
        return "<30s"
    if duration <= 60:
        return "30-60s"
    return "60s+"


def _param_value(rec: dict[str, Any], dim: str) -> str | None:
    if dim == "format":
        return str(rec.get("format") or (rec.get("style") or {}).get("format") or "short")
    if dim in ROTATABLE:
        v = (rec.get("style") or {}).get(dim)
        return str(v) if v not in (None, "") else None
    if dim == "duration_bucket":
        return _duration_bucket(rec.get("duration"))
    if dim == "publish_hour_utc":
        c = str(rec.get("created") or "")
        return f"{c[11:13]}:00 UTC" if len(c) >= 13 and c[11:13].isdigit() else None
    v = rec.get(dim)
    return str(v) if v not in (None, "") else None


def _avg(values: list[float]) -> float | None:
    return round(statistics.mean(values), 3) if values else None


def performance_score(metrics: dict[str, dict[str, float]], duration: float) -> float | None:
    """0..1 heuristic: 60% retention (avg % watched), 40% share rate, minus the 3-second skip rate (Instagram).
    Share rate saturates at 10% (shares/reach on Instagram, shares/views on YouTube)."""
    retention, shares = [], []
    yt, ig = metrics.get("youtube"), metrics.get("instagram")
    if yt and yt.get("views"):
        if yt.get("averageViewPercentage") is not None:
            retention.append(yt["averageViewPercentage"] / 100)
        shares.append(yt.get("shares", 0) / yt["views"])
    skip = 0.0
    if ig and ig.get("reach"):
        if ig.get("ig_reels_avg_watch_time") and duration:
            retention.append(min(ig["ig_reels_avg_watch_time"] / 1000 / duration, 1.0))
        shares.append(ig.get("shares", 0) / ig["reach"])
        skip = ig.get("reels_skip_rate", 0) or 0
        skip = skip / 100 if skip > 1 else skip
    if not retention and not shares:
        return None
    r = statistics.mean(retention) if retention else 0.0
    s = min(statistics.mean(shares) / 0.10, 1.0) if shares else 0.0
    return round(max(0.6 * r + 0.4 * s - 0.2 * skip, 0.0), 4)


def _match_history(history: list[dict[str, Any]], meta: dict[str, Any], folder_name: str) -> dict[str, Any] | None:
    uploaded = meta.get("uploaded") or {}
    yt_id = uploaded.get("youtube")
    created = str(meta.get("created") or "")
    topic = str(meta.get("topic") or "")
    for rec in history:
        done = rec.get("done") or {}
        if _is_real_id(yt_id) and done.get("youtube") == yt_id:
            return rec
        if created and rec.get("created") == created and topic and rec.get("topic") == topic:
            return rec
        vid = str(rec.get("video") or "")
        if folder_name and folder_name in vid:
            return rec
    return None


def sync_library_uploads(state: State, library_dir: Path | None = None) -> int:
    """Backfill YouTube/Instagram IDs and metadata fields (language, format, category, duration, style) from
    library/*/meta.json into state history so backfilled uploads are tracked by analytics."""
    lib = library_dir or (state.path.parent / "library")
    if not lib.exists():
        return 0
    profile = "cartoon" if state.path.name == "state_cartoon.json" else "main"
    history = state.data["history"]
    changed = 0
    for folder in sorted(lib.iterdir(), key=lambda p: p.name):
        if not folder.is_dir() or folder.name == "held":
            continue
        meta_path = folder / "meta.json"
        if not meta_path.exists():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
        except (ValueError, OSError):
            continue
        if meta.get("kind", "main") != profile:
            continue
        uploaded = meta.get("uploaded") or {}
        real_uploads = {t: uploaded[t] for t in ("youtube", "instagram") if _is_real_id(uploaded.get(t))}
        if not real_uploads:
            continue
        rec = _match_history(history, meta, folder.name)
        if rec is None:
            history.append({
                "created": str(meta.get("created") or "")[:19],
                "topic": str(meta.get("topic") or meta.get("title") or folder.name),
                "category": meta.get("category") or "",
                "language": meta.get("language") or "en",
                "format": meta.get("format") or "short",
                "duration": meta.get("duration") or 0,
                "hook": meta.get("ig_hook") or "",
                "style": meta.get("style") or {},
                "done": dict(real_uploads),
            })
            changed += 1
            continue
        rec_changed = False
        done = rec.setdefault("done", {})
        for t, ident in real_uploads.items():
            if not _is_real_id(done.get(t)):
                done[t] = ident
                rec_changed = True
        for field, default in (("language", "en"), ("format", "short"), ("category", "")):
            if not rec.get(field) and (meta.get(field) or default):
                rec[field] = meta.get(field) or default
                rec_changed = True
        if not rec.get("duration") and meta.get("duration"):
            rec["duration"] = meta["duration"]
            rec_changed = True
        if not rec.get("style") and isinstance(meta.get("style"), dict):
            rec["style"] = meta["style"]
            rec_changed = True
        if rec_changed:
            changed += 1
    if changed:
        state.save()
    return changed


def collect(state: State, now: datetime | None = None) -> int:
    """Fetch metrics for videos old enough and not collected recently. Returns number of records updated."""
    now = now or datetime.now()
    profile = "cartoon" if state.path.name == "state_cartoon.json" else ""
    sync_library_uploads(state)
    updated = 0
    for rec in state.data["history"]:
        try:
            created = datetime.strptime(rec["created"], FMT)
        except (KeyError, ValueError):
            continue
        age = now - created
        if age < timedelta(hours=MIN_AGE_H) or age > timedelta(days=MAX_AGE_D):
            continue
        last = rec.get("collected")
        if last:
            try:
                if now - datetime.strptime(last, FMT) < timedelta(hours=RECOLLECT_H):
                    continue
            except ValueError:
                pass
        metrics = rec.setdefault("metrics", {})
        ok_any = False
        for target, mod in (("youtube", youtube), ("instagram", instagram)):
            ident = rec.get("done", {}).get(target)
            is_cfg = mod.configured(profile) if profile else mod.configured()
            if not _is_real_id(ident) or not is_cfg:
                continue
            try:
                metrics[target] = (mod.metrics(ident, created.date(), profile=profile)
                                   if profile else mod.metrics(ident, created.date()))
                ok_any = True
            except Exception:
                log.exception("%s metrics failed for %s", target, ident)
        rec["score"] = performance_score(metrics, rec.get("duration", 0))
        if ok_any:
            rec["collected"] = now.strftime(FMT)
        updated += 1
    if updated:
        state.save()
    return updated


def _scored(history: list[dict], dim: str, option: str) -> list[float]:
    return [h["score"] for h in history if h.get("score") is not None and h.get("style", {}).get(dim) == option]


def make_chooser(history: list[dict], rotation: int, epsilon: float = 0.25) -> Callable[[str, list], Any]:
    """Return choose(dimension, options). Options with <2 scored samples are explored first (least-sampled,
    round-robin tie-break); afterwards the best mean wins except in an epsilon fraction of runs."""
    def choose(dim: str, options: list) -> Any:
        if len(options) == 1:
            return options[0]
        samples = {o: _scored(history, dim, o) for o in options}
        under = [o for o in options if len(samples[o]) < 2]
        rng = random.Random(zlib.crc32(f"{dim}:{rotation}".encode()))
        if under:
            fewest = min(len(samples[o]) for o in under)
            pool = [o for o in options if len(samples[o]) == fewest and o in under]
            return pool[rotation % len(pool)]
        if rng.random() < epsilon:
            return options[rotation % len(options)]
        return max(options, key=lambda o: statistics.mean(samples[o]))
    return choose


def learning_enabled() -> bool:
    return os.getenv("LEARN_FROM_ANALYTICS", "true").lower() in ("1", "true", "yes")


def _platform_summary(history: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    yt_rows = [h["metrics"]["youtube"] for h in history if (h.get("metrics") or {}).get("youtube")]
    ig_rows = [h["metrics"]["instagram"] for h in history if (h.get("metrics") or {}).get("instagram")]
    yt_views = sum(float(m.get("views") or 0) for m in yt_rows)
    yt_shares = sum(float(m.get("shares") or 0) for m in yt_rows)
    yt_ret = [float(m["averageViewPercentage"]) for m in yt_rows if m.get("averageViewPercentage") is not None]
    ig_views = sum(float(m.get("views") or 0) for m in ig_rows)
    ig_reach = sum(float(m.get("reach") or 0) for m in ig_rows)
    ig_shares = sum(float(m.get("shares") or 0) for m in ig_rows)
    ig_watch = [float(m["ig_reels_avg_watch_time"]) / 1000 for m in ig_rows if m.get("ig_reels_avg_watch_time")]
    ig_skip = [
        (float(m["reels_skip_rate"]) if float(m["reels_skip_rate"]) > 1 else float(m["reels_skip_rate"]) * 100)
        for m in ig_rows if m.get("reels_skip_rate") is not None
    ]
    return {
        "youtube": {
            "videos": len(yt_rows),
            "total_views": int(yt_views),
            "avg_views": round(yt_views / len(yt_rows), 1) if yt_rows else None,
            "avg_retention_pct": _avg(yt_ret),
            "total_shares": int(yt_shares),
            "share_rate_pct": round(100 * yt_shares / yt_views, 2) if yt_views else None,
        },
        "instagram": {
            "videos": len(ig_rows),
            "total_views": int(ig_views),
            "total_reach": int(ig_reach),
            "avg_reach": round(ig_reach / len(ig_rows), 1) if ig_rows else None,
            "avg_watch_s": _avg(ig_watch),
            "avg_skip_rate_pct": _avg(ig_skip),
            "total_shares": int(ig_shares),
            "share_rate_pct": round(100 * ig_shares / ig_reach, 2) if ig_reach else None,
            "total_likes": int(sum(float(m.get("likes") or 0) for m in ig_rows)),
            "total_comments": int(sum(float(m.get("comments") or 0) for m in ig_rows)),
            "total_saved": int(sum(float(m.get("saved") or 0) for m in ig_rows)),
        },
    }


def insights(state: State, min_samples: int = 2) -> dict[str, Any]:
    """Build parameter-driven cross-platform content insights from state history (YouTube + Instagram)."""
    history = state.data["history"]
    measured = [h for h in history if h.get("metrics")]
    scored = [h for h in history if h.get("score") is not None]
    params: dict[str, list[dict[str, Any]]] = {}
    recommendations: list[str] = []

    for dim in PARAM_DIMS:
        buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for h in history:
            if h.get("score") is None and not h.get("metrics"):
                continue
            val = _param_value(h, dim)
            if val is not None:
                buckets[val].append(h)
        rows: list[dict[str, Any]] = []
        for val, items in buckets.items():
            scores = [float(i["score"]) for i in items if i.get("score") is not None]
            yt_m = [i["metrics"]["youtube"] for i in items if (i.get("metrics") or {}).get("youtube")]
            ig_m = [i["metrics"]["instagram"] for i in items if (i.get("metrics") or {}).get("instagram")]
            yt_views = [float(m.get("views") or 0) for m in yt_m]
            yt_ret = [float(m["averageViewPercentage"]) for m in yt_m if m.get("averageViewPercentage") is not None]
            ig_reach = [float(m.get("reach") or 0) for m in ig_m]
            ig_skip = [
                (float(m["reels_skip_rate"]) if float(m["reels_skip_rate"]) > 1 else float(m["reels_skip_rate"]) * 100)
                for m in ig_m if m.get("reels_skip_rate") is not None
            ]
            ig_sh = sum(float(m.get("shares") or 0) for m in ig_m)
            ig_r_sum = sum(ig_reach)
            rows.append({
                "value": val,
                "count": len(items),
                "scored_count": len(scores),
                "avg_score": round(statistics.mean(scores), 4) if scores else None,
                "yt_avg_views": _avg(yt_views),
                "yt_avg_retention_pct": _avg(yt_ret),
                "ig_avg_reach": _avg(ig_reach),
                "ig_avg_skip_rate_pct": _avg(ig_skip),
                "ig_share_rate_pct": round(100 * ig_sh / ig_r_sum, 2) if ig_r_sum else None,
            })
        rows.sort(key=lambda r: (r["avg_score"] is None, -(r["avg_score"] or 0), -r["count"], r["value"]))
        if rows:
            params[dim] = rows
            eligible = [r for r in rows if r["scored_count"] >= min_samples and r["avg_score"] is not None]
            if len(eligible) >= 2:
                best, worst = eligible[0], eligible[-1]
                recommendations.append(
                    f"Best {dim}: '{best['value']}' (score {best['avg_score']:.2f}, n={best['scored_count']}) "
                    f"vs '{worst['value']}' ({worst['avg_score']:.2f}, n={worst['scored_count']})."
                )

    def _video_row(h: dict[str, Any]) -> dict[str, Any]:
        m = h.get("metrics") or {}
        yt, ig = m.get("youtube") or {}, m.get("instagram") or {}
        return {
            "created": str(h.get("created") or "")[:10],
            "topic": str(h.get("topic") or "")[:80],
            "score": h.get("score"),
            "category": h.get("category") or "",
            "language": h.get("language") or "",
            "format": h.get("format") or "short",
            "duration": h.get("duration") or 0,
            "yt_views": yt.get("views"),
            "yt_retention_pct": yt.get("averageViewPercentage"),
            "ig_reach": ig.get("reach"),
            "ig_skip_rate_pct": ig.get("reels_skip_rate"),
            "ig_shares": ig.get("shares"),
        }

    ranked = sorted(scored, key=lambda h: h["score"], reverse=True)
    if not recommendations:
        recommendations.append(f"Collecting baseline data (need >={min_samples} scored videos per option across >=2 options).")
    return {
        "profile": "cartoon" if state.path.name == "state_cartoon.json" else "main",
        "generated_at": datetime.now().replace(microsecond=0).isoformat(),
        "total_videos": len(history),
        "measured_videos": len(measured),
        "scored_videos": len(scored),
        "platforms": _platform_summary(history),
        "parameters": params,
        "top_videos": [_video_row(h) for h in ranked[:5]],
        "bottom_videos": [_video_row(h) for h in reversed(ranked[-5:])] if len(ranked) > 5 else [],
        "recommendations": recommendations,
    }


def report(state: State, limit: int = 15) -> str:
    rows = [h for h in state.data["history"] if h.get("metrics")][-limit:]
    if not rows:
        return "No metrics collected yet (needs videos older than 48h)."
    lines = ["date        score  topic"]
    for h in rows:
        lines.append(f"{h['created'][:10]}  {h.get('score') if h.get('score') is not None else '-':>5}  {h['topic'][:60]}")
        for t, m in h["metrics"].items():
            lines.append(f"            {t}: " + ", ".join(f"{k}={v}" for k, v in m.items()))
    data = insights(state)
    yt, ig = data["platforms"]["youtube"], data["platforms"]["instagram"]
    lines.append("\nPlatform summary:")
    lines.append(f"  youtube:   videos={yt['videos']} views={yt['total_views']} avg_ret={yt['avg_retention_pct']}% share_rate={yt['share_rate_pct']}%")
    lines.append(f"  instagram: videos={ig['videos']} reach={ig['total_reach']} avg_watch={ig['avg_watch_s']}s skip={ig['avg_skip_rate_pct']}% share_rate={ig['share_rate_pct']}%")
    lines.append("\nBest options by mean score (needs >=2 scored videos each):")
    for dim in ROTATABLE:
        opts = {h.get("style", {}).get(dim) for h in state.data["history"]} - {None}
        means = {o: statistics.mean(s) for o in opts if len(s := _scored(state.data["history"], dim, o)) >= 2}
        if means:
            lines.append(f"  {dim}: " + ", ".join(f"{o}={v:.2f}" for o, v in sorted(means.items(), key=lambda x: -x[1])))
    for dim in ("category", "language", "format", "duration_bucket", "publish_hour_utc"):
        items = [r for r in data["parameters"].get(dim, []) if r["scored_count"] >= 2 and r["avg_score"] is not None]
        if items:
            lines.append(f"  {dim}: " + ", ".join(f"{r['value']}={r['avg_score']:.2f}(n={r['scored_count']})" for r in items))
    lines.append("\nRecommendations:")
    for rec in data["recommendations"]:
        lines.append(f"  - {rec}")
    return "\n".join(lines)
