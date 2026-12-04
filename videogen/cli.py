from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path

from . import analytics, pipeline, settings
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
    val = os.getenv("TOPICS_FILE")
    if val:
        return val
    candidates = (
        Path.cwd() / "topics.yaml",
        Path.cwd() / "config" / "topics.yaml",
        Path(__file__).resolve().parent.parent / "topics.yaml",
        Path(__file__).resolve().parent.parent / "config" / "topics.yaml",
        Path("/app/config/topics.yaml"),
    )
    for c in candidates:
        if c.exists():
            return str(c)
    return "/app/config/topics.yaml"


def _run_with_retries() -> None:
    retries, delay = int(os.getenv("MAX_RETRIES", "2")), int(os.getenv("RETRY_DELAY_MINUTES", "30"))
    if not pipeline.due():
        log.info("skipping today: videos are made every %s days", os.getenv("RUN_EVERY_DAYS"))
        return
    for attempt in range(retries + 1):
        try:
            pipeline.run_once(_topics_file())
            for _ in range(int(os.getenv("MAX_LANGUAGE_VARIANTS", "3"))):
                if not pipeline.sameday_pending():
                    break
                pipeline.run_once(_topics_file())
            return
        except Exception:
            log.exception("daily run failed (attempt %d/%d)", attempt + 1, retries + 1)
            if attempt < retries:
                time.sleep(delay * 60)


def cmd_serve(_: argparse.Namespace) -> None:
    from apscheduler.schedulers.blocking import BlockingScheduler
    from apscheduler.triggers.cron import CronTrigger

    if os.getenv("DASHBOARD_PORT", "8765") not in ("", "0", "off"):
        from . import dashboard

        dashboard.start()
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
        "language": a.language.split(",")[0] if a.language else None, "languages": a.language.split(",") if a.language else None,
    }
    res = pipeline.run_once(_topics_file(), a.category, a.topic, overrides, upload=not a.no_upload)
    if res.get("held"):
        print("HELD for human review, nothing was uploaded:\n  - " + "\n  - ".join(res["held"]))
        print(f"review folder: {res.get('archive')}\nafter checking it, publish with: videogen release <folder name>")
        return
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
    for h in state.data.get("held", []):
        print(f"HELD: {h['topic']} ({h['language']}): {'; '.join(h['reasons'])[:120]}" + (f"  -> release {Path(h['folder']).name}" if h.get("folder") else ""))


def cmd_release(a: argparse.Namespace) -> None:
    res = pipeline.release(a.name)
    print(f"released: {res['folder']}\nuploads: {res['done']}")


def cmd_stats(_: argparse.Namespace) -> None:
    n = pipeline.collect_metrics()
    print(f"collected metrics for {n} video(s)\n")
    print(analytics.report(State(pipeline.data_dir() / "state.json")))


def cmd_dashboard(_: argparse.Namespace) -> None:
    from . import dashboard

    server = dashboard.start()
    print(f"dashboard: http://{server.server_address[0]}:{server.server_address[1]}  (Ctrl+C to stop)")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        server.shutdown()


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
    getattr(sys.stdout, "reconfigure", lambda **k: None)(encoding="utf-8", errors="backslashreplace")
    getattr(sys.stderr, "reconfigure", lambda **k: None)(encoding="utf-8", errors="backslashreplace")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    load_dotenv()
    settings.apply()
    p = argparse.ArgumentParser(prog="videogen")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the daily scheduler (default)").set_defaults(fn=cmd_serve)

    r = sub.add_parser("run", help="generate (+upload) one video now")
    r.add_argument("--category")
    r.add_argument("--topic", help="ad-hoc topic (not taken from topics file)")
    r.add_argument("--format", choices=["short", "long"], help="long = 16:9 documentary (YouTube only)")
    r.add_argument("--visuals", choices=["stock", "mixed", "ai"])
    r.add_argument("--language", help="en, hi, or a comma list such as en,hi (first = made now, the rest follow today)")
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
    rl = sub.add_parser("release", help="upload a video that was held for review, after you checked it")
    rl.add_argument("name", help="folder name under library/held")
    rl.set_defaults(fn=cmd_release)
    sub.add_parser("dashboard", help="serve the read-only web dashboard").set_defaults(fn=cmd_dashboard)
    sub.add_parser("check", help="verify YouTube/Instagram credentials").set_defaults(fn=cmd_check)
    sub.add_parser("auth-youtube", help="one-time OAuth to get YOUTUBE_REFRESH_TOKEN").set_defaults(
        fn=lambda _: youtube.authorize())
    a = p.parse_args()
    a.fn(a)
