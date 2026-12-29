from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path

from . import analytics, failures, pipeline, settings
from .topics import State, load_topics, pick_next
from .uploaders import instagram, youtube

log = logging.getLogger("videogen")


def load_dotenv() -> None:
    """Load KEY=VALUE lines from $ENV_FILE (native installs); real environment variables win."""
    path = os.getenv("ENV_FILE")
    if not path or not os.path.exists(path):
        return
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                v = v.strip().strip('"').strip("'")
                if v:
                    os.environ.setdefault(k.strip(), v)


def _topics_file(profile: str = "main") -> str:
    """The topics file of a pipeline: topics.yaml (TOPICS_FILE) or, for the cartoon channel, cartoons.yaml (CARTOON_TOPICS_FILE)."""
    name = "topics" if profile == "main" else "cartoons"
    val = os.getenv("TOPICS_FILE" if profile == "main" else f"{profile.upper()}_TOPICS_FILE")
    if val:
        return val
    candidates = (
        Path.cwd() / f"{name}.yaml",
        Path.cwd() / "config" / f"{name}.yaml",
        Path(__file__).resolve().parent.parent / f"{name}.yaml",
        Path(__file__).resolve().parent.parent / "config" / f"{name}.yaml",
        Path(f"/app/config/{name}.yaml"),
    )
    for c in candidates:
        if c.exists():
            return str(c)
    return f"/app/config/{name}.yaml"


def _run_with_retries(profile: str = "main") -> None:
    settings.apply()
    retries, delay = int(os.getenv("MAX_RETRIES", "2")), int(os.getenv("RETRY_DELAY_MINUTES", "30"))
    if not pipeline.due(profile=profile):
        log.info("skipping today: %s videos are made every few days (RUN_EVERY_DAYS)", profile)
        return
    pipeline.retry_unuploaded(profile=profile)
    run_until_exhausted = os.getenv("RUN_UNTIL_EXHAUSTED", "true").lower() in ("1", "true", "yes")
    topics_path = _topics_file(profile)

    while True:
        success = False
        for attempt in range(retries + 1):
            try:
                pipeline.run_once(topics_path, profile=profile)
                for _ in range(int(os.getenv("MAX_LANGUAGE_VARIANTS", "3"))):
                    if not pipeline.sameday_pending(profile=profile):
                        break
                    pipeline.run_once(topics_path, profile=profile)
                success = True
                break
            except pipeline.ProviderExhausted as e:
                log.info("daily provider quota exhausted (%s); stopping for today", e)
                failures.record_failure("provider_exhausted", e, stage="quota", profile=profile)
                return
            except Exception:
                log.exception("%s run failed (attempt %d/%d)", profile, attempt + 1, retries + 1)
                if attempt < retries:
                    time.sleep(delay * 60)
        if not success or not run_until_exhausted or not pipeline.has_quota(profile=profile):
            break
    pipeline.verify_library(profile=profile)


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
    if os.getenv("CARTOON_ENABLED", "true").lower() in ("1", "true", "yes") and youtube.configured("cartoon"):
        ccron = os.getenv("CARTOON_SCHEDULE_CRON", "0 15 * * *")
        sched.add_job(_run_with_retries, CronTrigger.from_crontab(ccron, timezone=os.getenv("TZ", "UTC")), args=["cartoon"],
                      id="cartoon", max_instances=1, coalesce=True, misfire_grace_time=3600)
        log.info("cartoon channel scheduled: cron=%r", ccron)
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
    profile = getattr(a, "pipeline", "main")
    until_exhausted = getattr(a, "until_exhausted", False)
    while True:
        try:
            res = pipeline.run_once(_topics_file(profile), a.category, a.topic, overrides, upload=not a.no_upload, profile=profile)
        except pipeline.ProviderExhausted as e:
            print(f"daily quota exhausted: {e}")
            return
        if res.get("held"):
            print("HELD for human review, nothing was uploaded:\n  - " + "\n  - ".join(res["held"]))
            if res.get("archive"):
                print(f"review folder: {res['archive']}\nafter checking it, publish with: videogen release <folder name>")
            else:
                print("held before video rendering; no folder to release")
            if not until_exhausted or a.topic or not pipeline.has_quota(profile=profile):
                return
            continue
        print(f"video: {res['video']}\nsaved: {res.get('archive')}\nuploads: {res['done']}")
        if not until_exhausted or a.topic or not pipeline.has_quota(profile=profile):
            break


def cmd_list(a: argparse.Namespace) -> None:
    profile = getattr(a, "pipeline", "main")
    cfg = load_topics(_topics_file(profile))
    state = State(pipeline.state_path(profile))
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


def cmd_failures(a: argparse.Namespace) -> None:
    if getattr(a, "id", None):
        rep = failures.get_failure(a.id)
        if not rep:
            print(f"No failure report found matching {a.id!r}")
            return
        print(f"--- FAILURE REPORT {rep.get('id')} ---")
        print(f"Time:       {rep.get('timestamp')}")
        print(f"Kind:       {rep.get('kind')} (Stage: {rep.get('stage')})")
        print(f"Topic:      {rep.get('topic') or '(none)'} [{rep.get('category') or '?'}] ({rep.get('language') or '?'})")
        print(f"Error Type: {rep.get('error_type')}")
        print(f"Message:    {rep.get('error_message')}")
        if rep.get("traceback"):
            print(f"\nTraceback:\n{rep['traceback']}")
        if rep.get("context"):
            print(f"\nContext:\n{json.dumps(rep['context'], indent=2)}")
        if rep.get("system"):
            print(f"\nSystem State:\n{json.dumps(rep['system'], indent=2)}")
        return

    recs = failures.list_failures(limit=getattr(a, "limit", 20) or 20)
    if not recs:
        print("No failures recorded.")
        return
    print(f"Recent failures ({len(recs)}):")
    print(f"{'TIME':<20} {'KIND':<18} {'STAGE':<12} {'TOPIC':<30} {'ERROR'}")
    print("-" * 105)
    for r in recs:
        top = (r.get("topic") or "")[:28]
        err = (r.get("error") or "")[:35]
        print(f"{r.get('ts', ''):<20} {r.get('kind', ''):<18} {r.get('stage', ''):<12} {top:<30} {err}")
    print("\nRun `videogen failures <id>` for full diagnosis report.")


def cmd_retry_uploads(a: argparse.Namespace) -> None:
    profile = getattr(a, "pipeline", "main")
    res = pipeline.retry_unuploaded(profile=profile)
    if not res:
        print(f"No pending or failed uploads found for {profile}.")
        return
    print(f"Retried {len(res)} upload(s) for {profile}:")
    for folder, vid in res.items():
        if folder.endswith(":instagram"):
            print(f"  - {folder}: media {vid}")
        else:
            print(f"  - {folder}: https://youtu.be/{vid}")


def cmd_refresh_metadata(a: argparse.Namespace) -> None:
    profile = getattr(a, "pipeline", "main")
    res = pipeline.refresh_metadata(
        profile=profile,
        dry_run=bool(a.dry_run),
        update_youtube=not a.local_only,
        limit=a.limit,
    )
    if not res:
        print(f"No videos found to refresh for {profile}.")
        return
    mode = "Preview" if a.dry_run else "Refreshed"
    print(f"{mode} metadata for {len(res)} video(s) ({profile}):")
    for r in res:
        status_note = f" [ERROR: {r['error']}]" if r.get("error") else (" [YT updated]" if r.get("updated_youtube") else "")
        print(f"  - {r['source']}{status_note}\n      old: {r['old_title']}\n      new: {r['new_title']}\n      tags: {' '.join('#' + t for t in r['hashtags'])}")


def cmd_verify(a: argparse.Namespace) -> None:
    profile = getattr(a, "pipeline", "main")
    s = pipeline.verify_library(profile=profile)
    print(f"Verification ({profile}): total={s['total']} yt={s['yt_ok']}/{s['total']} "
          f"ig={s['ig_ok']}/{s['shorts_total']} meta={s['meta_ok']}/{s['total']} issues={len(s['issues'])}")
    for it in s["issues"][:25]:
        print(f"  - {it['folder']}: {'; '.join(it['problems'])}")
    sys.exit(1 if s["issues"] else 0)


def cmd_stats(a: argparse.Namespace) -> None:
    n = pipeline.collect_metrics()
    prof = getattr(a, "pipeline", "both")
    profiles = ("main", "cartoon") if prof == "both" else (prof,)
    if getattr(a, "json", False):
        out = {p: analytics.insights(State(pipeline.state_path(p))) for p in profiles}
        print(json.dumps({"collected": n, "profiles": out}, indent=2, ensure_ascii=False))
        return
    print(f"collected metrics for {n} video(s)\n")
    for p in profiles:
        print(f"=== {p.upper()} ===")
        print(analytics.report(State(pipeline.state_path(p))))
        print()


def cmd_dashboard(_: argparse.Namespace) -> None:
    from . import dashboard

    server = dashboard.start()
    print(f"dashboard: http://{server.server_address[0]}:{server.server_address[1]}  (Ctrl+C to stop)")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        server.shutdown()


def cmd_auth(a: argparse.Namespace) -> None:
    if not a.profile and not a.code:
        return youtube.authorize()
    prof = "" if a.profile in (None, "main") else a.profile
    if a.code:
        key = f"{prof.upper()}_YOUTUBE_REFRESH_TOKEN" if prof else "YOUTUBE_REFRESH_TOKEN"
        print(f"Add this to your .env:\n{key}={youtube.exchange_code(prof, a.code)}")
    else:
        print("Open this URL signed in as the owner of the channel, approve, then copy the ADDRESS of the page that fails to "
              f"load (http://localhost/?code=...) and run:\n  videogen auth-youtube --profile {a.profile} --code \"<address>\"\n\n"
              + youtube.auth_url(prof))


def cmd_check(_: argparse.Namespace) -> None:
    ok = True
    for name, mod, profile in (("youtube", youtube, ""), ("youtube-cartoon", youtube, "cartoon"),
                               ("instagram", instagram, ""), ("instagram-cartoon", instagram, "cartoon")):
        if not (mod.configured(profile) if profile else mod.configured()):
            print(f"{name}: NOT CONFIGURED")
            continue
        try:
            print(f"{name}: OK ({mod.check(profile) if profile else mod.check()})")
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
    r.add_argument("--pipeline", choices=["main", "cartoon"], default="main", help="cartoon = the separate children's cartoon channel")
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
    r.add_argument("--until-exhausted", action="store_true", help="keep generating videos in rotation until daily quota is exhausted")
    r.set_defaults(fn=cmd_run)

    ls = sub.add_parser("list", help="show categories and the next topic")
    ls.add_argument("--pipeline", choices=["main", "cartoon"], default="main")
    ls.set_defaults(fn=cmd_list)
    st_p = sub.add_parser("stats", help="collect and show performance metrics + parameter analytics")
    st_p.add_argument("--pipeline", choices=["main", "cartoon", "both"], default="both")
    st_p.add_argument("--json", action="store_true", help="output structured JSON insights")
    st_p.set_defaults(fn=cmd_stats)
    rl = sub.add_parser("release", help="upload a video that was held for review, after you checked it")
    rl.add_argument("name", help="folder name under library/held")
    rl.set_defaults(fn=cmd_release)
    f_p = sub.add_parser("failures", help="list or inspect stored failure diagnosis logs")
    f_p.add_argument("id", nargs="?", help="failure ID or filename to inspect in full")
    f_p.add_argument("--limit", type=int, default=20, help="how many recent failures to list (default 20)")
    f_p.set_defaults(fn=cmd_failures)
    ru = sub.add_parser("retry-uploads", help="retry all unuploaded or failed videos in library")
    ru.add_argument("--pipeline", choices=["main", "cartoon"], default="main")
    ru.set_defaults(fn=cmd_retry_uploads)
    rm = sub.add_parser("refresh-metadata", help="upgrade titles, descriptions and hashtags on old archived and YouTube videos")
    rm.add_argument("--pipeline", choices=["main", "cartoon"], default="main")
    rm.add_argument("--dry-run", action="store_true", help="preview changes without writing files or calling YouTube update")
    rm.add_argument("--local-only", action="store_true", help="only update library/*/meta.json, skip live YouTube updates")
    rm.add_argument("--limit", type=int, default=50, help="max YouTube uploads to scan (default 50)")
    rm.set_defaults(fn=cmd_refresh_metadata)
    vf = sub.add_parser("verify", help="verify all archived videos have YouTube/Instagram uploads and refreshed metadata")
    vf.add_argument("--pipeline", choices=["main", "cartoon"], default="main")
    vf.set_defaults(fn=cmd_verify)
    sub.add_parser("dashboard", help="serve the read-only web dashboard").set_defaults(fn=cmd_dashboard)
    sub.add_parser("check", help="verify YouTube/Instagram credentials").set_defaults(fn=cmd_check)
    au = sub.add_parser("auth-youtube", help="one-time OAuth to get a YouTube refresh token")
    au.add_argument("--profile", choices=["main", "cartoon"], help="authorise a channel (prints a URL; then re-run with --code)")
    au.add_argument("--code", help="the http://localhost/?code=... address (or the code) you were redirected to")
    au.set_defaults(fn=cmd_auth)
    from .course_studio import cli as course_cli
    course_cli.register_subparser(sub)
    a = p.parse_args()
    a.fn(a)
