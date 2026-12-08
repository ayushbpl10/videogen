"""Feedback loop: collect per-video metrics from YouTube/Instagram, score them, and use the scores to pick
among the archetype/voice/pacing options a category lists (epsilon-greedy with deterministic exploration)."""
from __future__ import annotations

import logging
import os
import random
import statistics
import zlib
from datetime import datetime, timedelta
from typing import Any, Callable

from .topics import ROTATABLE, State
from .uploaders import instagram, youtube

log = logging.getLogger("videogen.analytics")
FMT = "%Y-%m-%dT%H:%M:%S"
MIN_AGE_H = 48          # Instagram insights can lag up to 48h
MAX_AGE_D = 30
RECOLLECT_H = 24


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


def collect(state: State, now: datetime | None = None) -> int:
    """Fetch metrics for videos old enough and not collected recently. Returns number of records updated."""
    now = now or datetime.now()
    profile = "cartoon" if state.path.name == "state_cartoon.json" else ""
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
            is_cfg = mod.configured(profile) if (target == "youtube" and profile) else mod.configured()
            if not ident or str(ident).startswith("SKIPPED") or not is_cfg:
                continue
            try:
                metrics[target] = (mod.metrics(ident, created.date(), profile=profile)
                                   if (target == "youtube" and profile) else mod.metrics(ident, created.date()))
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


def report(state: State, limit: int = 15) -> str:
    rows = [h for h in state.data["history"] if h.get("metrics")][-limit:]
    if not rows:
        return "No metrics collected yet (needs videos older than 48h)."
    lines = ["date        score  topic"]
    for h in rows:
        lines.append(f"{h['created'][:10]}  {h.get('score') if h.get('score') is not None else '-':>5}  {h['topic'][:60]}")
        for t, m in h["metrics"].items():
            lines.append(f"            {t}: " + ", ".join(f"{k}={v}" for k, v in m.items()))
    lines.append("\nBest options by mean score (needs >=2 scored videos each):")
    for dim in ROTATABLE:
        opts = {h.get("style", {}).get(dim) for h in state.data["history"]} - {None}
        means = {o: statistics.mean(s) for o in opts if len(s := _scored(state.data["history"], dim, o)) >= 2}
        if means:
            lines.append(f"  {dim}: " + ", ".join(f"{o}={v:.2f}" for o, v in sorted(means.items(), key=lambda x: -x[1])))
    return "\n".join(lines)
