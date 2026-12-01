from __future__ import annotations

import argparse
import logging
import os
import sys
import time

from . import analytics, pipeline
from .topics import State, load_topics, pick_next
from .uploaders import instagram, youtube

log = logging.getLogger("videogen")


def load_dotenv() -> None:
    """Load KEY=VALUE lines from $ENV_FILE (native installs); real environment variables win."""
    path = os.getenv("ENV_FILE")
    if not path or not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8-sig"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            v = v.strip().strip('"').strip("'")
            if v:
                os.environ.setdefault(k.strip(), v)


def _topics_file() -> str:
    return os.getenv("TOPICS_FILE", "/app/config/topics.yaml")


def _run_with_retries() -> None:
    retries, delay = int(os.getenv("MAX_RETRIES", "2")), int(os.getenv("RETRY_DELAY_MINUTES", "30"))
    for attempt in range(retries + 1):
        try:
            pipeline.run_once(_topics_file())
            return
        except Exception:
            log.exception("daily run failed (attempt %d/%d)", attempt + 1, retries + 1)
            if attempt < retries:
                time.sleep(delay * 60)


def cmd_serve(_: argparse.Namespace) -> None:
    from apscheduler.schedulers.blocking import BlockingScheduler
    from apscheduler.triggers.cron import CronTrigger

    cron = os.getenv("SCHEDULE_CRON", "0 9 * * *")
    sched = BlockingScheduler(timezone=os.getenv("TZ", "UTC"))
    sched.add_job(_run_with_retries, CronTrigger.from_crontab(cron, timezone=os.getenv("TZ", "UTC")),
                  max_instances=1, coalesce=True, misfire_grace_time=3600)
    log.info("scheduler started: cron=%r tz=%s", cron, os.getenv("TZ", "UTC"))
    sched.add_job(pipeline.collect_metrics, CronTrigger.from_crontab(os.getenv("ANALYTICS_CRON", "0 */12 * * *"),
                  timezone=os.getenv("TZ", "UTC")), max_instances=1, coalesce=True)
    if os.getenv("RUN_ON_START", "false").lower() in ("1", "true", "yes"):
        _run_with_retries()
    sched.start()


def cmd_run(a: argparse.Namespace) -> None:
    overrides = {
        "visuals": a.visuals, "platform": a.platform, "archetype": a.archetype, "pacing": a.pacing,
        "voice": a.voice, "music": False if a.no_music else None,
        "upload": a.upload.split(",") if a.upload else None, "direction": a.direction, "format": a.format,
    }
    res = pipeline.run_once(_topics_file(), a.category, a.topic, overrides, upload=not a.no_upload)
    print(f"video: {res['video']}\nsaved: {res.get('archive')}\nuploads: {res['done']}")


def cmd_list(_: argparse.Namespace) -> None:
    cfg = load_topics(_topics_file())
    state = State(pipeline.data_dir() / "state.json")
    nxt_cat, nxt = pick_next(cfg, state)
    for name, cat in cfg["categories"].items():
        used = state.data["used"].get(name, [])
        print(f"[{name}] {len(cat['topics'])} topics, {len(used)} used" + ("  <- next" if name == nxt_cat else ""))
    print(f"\nnext: {nxt_cat}: {nxt if isinstance(nxt, str) else nxt['topic']}")
    print(f"pending uploads: {bool(state.data.get('pending'))}")


def cmd_stats(_: argparse.Namespace) -> None:
    n = pipeline.collect_metrics()
    print(f"collected metrics for {n} video(s)\n")
    print(analytics.report(State(pipeline.data_dir() / "state.json")))


def cmd_check(_: argparse.Namespace) -> None:
    ok = True
    for name, mod in (("youtube", youtube), ("instagram", instagram)):
        if not mod.configured():
            print(f"{name}: NOT CONFIGURED")
            continue
        try:
            print(f"{name}: OK ({mod.check()})")
        except Exception as e:
            ok = False
            print(f"{name}: FAILED ({e})")
    sys.exit(0 if ok else 1)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    load_dotenv()
    p = argparse.ArgumentParser(prog="videogen")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the daily scheduler (default)").set_defaults(fn=cmd_serve)

    r = sub.add_parser("run", help="generate (+upload) one video now")
    r.add_argument("--category")
    r.add_argument("--topic", help="ad-hoc topic (not taken from topics file)")
    r.add_argument("--format", choices=["short", "long"], help="long = 16:9 documentary (YouTube only)")
    r.add_argument("--visuals", choices=["stock", "mixed", "ai"])
    r.add_argument("--platform", choices=["youtube", "instagram", "tiktok"])
    r.add_argument("--archetype")
    r.add_argument("--pacing", choices=["fast", "moderate", "cinematic"])
    r.add_argument("--voice")
    r.add_argument("--no-music", action="store_true")
    r.add_argument("--direction", help="extra creative direction text")
    r.add_argument("--upload", help="comma list: youtube,instagram")
    r.add_argument("--no-upload", action="store_true", help="only generate the video")
    r.set_defaults(fn=cmd_run)

    sub.add_parser("list", help="show categories and the next topic").set_defaults(fn=cmd_list)
    sub.add_parser("stats", help="collect and show performance metrics + best-performing styles").set_defaults(fn=cmd_stats)
    sub.add_parser("check", help="verify YouTube/Instagram credentials").set_defaults(fn=cmd_check)
    sub.add_parser("auth-youtube", help="one-time OAuth to get YOUTUBE_REFRESH_TOKEN").set_defaults(
        fn=lambda _: youtube.authorize())
    a = p.parse_args()
    a.fn(a)
