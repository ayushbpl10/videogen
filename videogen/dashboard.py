"""Read-mostly web dashboard with tabs: Overview, Workflow (live diagram), Work done, Performance, Providers,
Settings, System. Standard library + psutil; self-contained HTML (no CDN).

Security: binds to 127.0.0.1 by default; set DASHBOARD_TOKEN to require a token (header, ?token= or cookie) and
DASHBOARD_HOST=0.0.0.0 to expose it. Secrets are never rendered, only whether a credential is configured. The only
write endpoint (POST /api/settings) takes JSON only, rejects cross-origin requests and edits whitelisted non-secret
settings (see settings.py)."""
from __future__ import annotations

import hmac
import html
import json
import logging
import os
import platform
import re
import shutil
import sys
import threading
import time
from collections import deque
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import events, mdrender, settings, status
from .genvis import chain, cloudflare, kaggle_gpu, usage
from .metadata import backends
from .topics import State, load_topics

log = logging.getLogger("videogen.dashboard")
STARTED = time.time()
SAMPLES: deque = deque(maxlen=180)
MEDIA_FILES = {"short.mp4": "video/mp4", "long.mp4": "video/mp4", "thumbnail.jpg": "image/jpeg",
               "captions.srt": "text/plain; charset=utf-8", "meta.json": "application/json"}
CREDENTIALS = {
    "YouTube upload": ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"),
    "Instagram upload": ("IG_USER_ID", "IG_ACCESS_TOKEN"),
    "Gemini (OpenReels + fallback)": ("GOOGLE_API_KEY",),
    "Groq (scripts, metadata)": ("GROQ_API_KEY",),
    "OpenRouter (free fallback)": ("OPENROUTER_API_KEY",),
    "Cloudflare images": ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"),
    "Kaggle GPU": ("KAGGLE_API_TOKEN",),
    "Pixabay footage": ("PIXABAY_API_KEY",),
    "Pexels footage": ("PEXELS_API_KEY",),
}
PAGES = [("overview", "Overview"), ("workflow", "Workflow"), ("work", "Work done"), ("performance", "Performance"),
         ("providers", "Providers"), ("settings", "Settings"), ("system", "System"), ("guide", "Guide")]
# live stage (status.py / pipeline) -> workflow nodes to highlight
STAGE_NODES = {"topic": ["topic"], "research": ["script"], "script": ["script"], "generating": ["script", "voice", "visuals", "render"],
               "voice": ["voice"], "visuals": ["visuals"], "render": ["render"], "produce": ["voice", "visuals", "render"],
               "postprocess": ["post"], "metadata": ["meta"], "uploading": ["upload"], "archive": ["archive"], "safety": ["safety"]}


def _data() -> Path:
    return Path(os.getenv("DATA_DIR", "/data"))


def _library() -> list[dict]:
    lib = _data() / "library"
    out = []
    for d in sorted(lib.iterdir(), reverse=True) if lib.exists() else []:
        mp = d / "meta.json"
        if not mp.exists():
            continue
        try:
            m = json.loads(mp.read_text(encoding="utf-8"))
        except ValueError:
            continue
        video = next((f for f in ("long.mp4", "short.mp4") if (d / f).exists()), None)
        m.update(dir=d.name, video=video, thumbnail=(d / "thumbnail.jpg").exists(),
                 size_mb=round(sum(f.stat().st_size for f in d.iterdir() if f.is_file()) / 1e6, 1))
        out.append(m)
    return out


def _next_run() -> str | None:
    from apscheduler.triggers.cron import CronTrigger

    tz = os.getenv("TZ", "UTC")
    try:
        trig = CronTrigger.from_crontab(os.getenv("SCHEDULE_CRON", "0 9 * * *"), timezone=tz)
        nxt = trig.get_next_fire_time(None, datetime.now(trig.timezone))
        return nxt.strftime("%Y-%m-%d %H:%M %Z") if nxt else None
    except Exception:
        return None


def _log_tail(n: int = 40) -> list[str]:
    p = os.getenv("LOG_FILE")
    candidates = [Path(p)] if p else [_data().parent / "logs" / "videogen.log", _data() / "videogen.log"]
    for c in candidates:
        if c.exists():
            return c.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
    return []


def _per_day(videos: list[dict], days: int = 14) -> list[tuple[str, int]]:
    today = datetime.now().date()
    keys = [(today - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]
    counts = {k: 0 for k in keys}
    for v in videos:
        d = str(v.get("created", ""))[:10]
        if d in counts:
            counts[d] += 1
    return list(counts.items())


def system_metrics() -> dict:
    """CPU / memory / disk / processes via psutil. Degrades to an 'unavailable' marker if psutil is missing."""
    try:
        import psutil
    except ImportError:
        return {"available": False}
    data = _data() if _data().exists() else Path(".")
    vm, du = psutil.virtual_memory(), psutil.disk_usage(str(data))
    me = psutil.Process()
    kids = []
    for c in me.children(recursive=True):
        try:
            kids.append({"name": c.name(), "rss_mb": round(c.memory_info().rss / 1e6)})
        except psutil.Error:
            continue
    return {"available": True, "cpu": psutil.cpu_percent(interval=None), "cpus": psutil.cpu_count(),
            "mem_pct": vm.percent, "mem_total_gb": round(vm.total / 1e9, 1), "mem_free_gb": round(vm.available / 1e9, 1),
            "disk_pct": du.percent, "disk_free_gb": round(du.free / 1e9, 1), "disk_total_gb": round(du.total / 1e9, 1),
            "uptime_h": round((time.time() - psutil.boot_time()) / 3600, 1), "proc_rss_mb": round(me.memory_info().rss / 1e6),
            "children": kids}


def sample_once() -> None:
    m = system_metrics()
    if m.get("available"):
        SAMPLES.append({"t": time.time(), "cpu": m["cpu"], "mem": m["mem_pct"]})


def _system_info() -> dict:
    try:
        from . import __version__ as version
    except ImportError:
        version = "dev"
    return {"version": version, "python": sys.version.split()[0], "platform": platform.platform(), "host": platform.node(),
            "pid": os.getpid(), "uptime_min": round((time.time() - STARTED) / 60, 1), "data_dir": str(_data()),
            "ffmpeg": bool(shutil.which("ffmpeg")), "node": bool(shutil.which(os.getenv("NODE_BIN", "node"))),
            "openreels": Path(os.getenv("OPENREELS_DIR", "/opt/openreels")).exists(),
            "topics_file": os.getenv("TOPICS_FILE", "/app/config/topics.yaml")}


def _workflow(creds: dict[str, bool]) -> list[dict]:
    order = [p.capitalize() for p in chain.configured()] or ["no generator configured"]
    targets = [n.split()[0] for n in ("YouTube upload", "Instagram upload") if creds.get(n)] or ["saved locally only"]
    return [
        {"id": "topic", "label": "Pick topic", "sub": "rotation + analytics chooser"},
        {"id": "script", "label": "Research & script", "sub": "Groq to Gemini, fact-check"},
        {"id": "safety", "label": "Safety review", "sub": "rules + LLM, hold if unsure"},
        {"id": "voice", "label": "Narration", "sub": "Kokoro (EN) / Gemini TTS (HI)"},
        {"id": "visuals", "label": "Visuals", "sub": " > ".join(order + ["stock"])},
        {"id": "render", "label": "Render", "sub": "Remotion / ffmpeg, captions, music"},
        {"id": "post", "label": "Post-process", "sub": "trim, H.264, compliance"},
        {"id": "meta", "label": "Metadata", "sub": "title, captions, hashtags"},
        {"id": "upload", "label": "Upload", "sub": ", ".join(targets)},
        {"id": "archive", "label": "Archive", "sub": "library + events log"},
        {"id": "analytics", "label": "Analytics loop", "sub": "scores feed topic styles"},
    ]


def _image_stats(evs: list[dict]) -> dict:
    checked = sum(e.get("checked", 0) for e in evs)
    return {"runs": len(evs), "checked": checked, "first_try_ok": sum(e.get("first_try_ok", 0) for e in evs),
            "regenerated": sum(e.get("regenerated", 0) for e in evs), "dropped": sum(e.get("dropped", 0) for e in evs)}


def collect() -> dict:
    """Everything the pages show, as plain JSON-serialisable data."""
    data = _data()
    state = State(data / "state.json")
    videos = _library()
    evs = events.recent(300)
    by = lambda k: [e for e in evs if e["kind"] == k]  # noqa: E731
    uploads_ok, uploads_failed, finished, failed_runs = by("upload_ok"), by("upload_failed"), by("run_finished"), by("run_failed")
    try:
        cfg = load_topics(os.getenv("TOPICS_FILE", "/app/config/topics.yaml"))
        topics = [{"category": name, "total": len(cat["topics"]), "used": len(state.data["used"].get(name, []))}
                  for name, cat in cfg["categories"].items()]
        names = list(cfg["categories"])
        nxt = names[state.data["cursor"] % len(names)]
    except (OSError, ValueError, KeyError):
        topics, nxt = [], None
    durations = [e.get("seconds", 0) for e in finished]
    creds = {name: all(os.getenv(k) for k in keys) for name, keys in CREDENTIALS.items()}
    sysm = system_metrics()
    per_target: dict[str, dict] = {}
    for e in uploads_ok:
        per_target.setdefault(e.get("target", "?"), {"ok": 0, "failed": 0})["ok"] += 1
    for e in uploads_failed:
        per_target.setdefault(e.get("target", "?"), {"ok": 0, "failed": 0})["failed"] += 1
    return {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "live": status.read(),
        "next_run": _next_run(),
        "schedule": {"cron": os.getenv("SCHEDULE_CRON", "0 9 * * *"), "tz": os.getenv("TZ", "UTC")},
        "kpi": {
            "videos_total": len(videos), "shorts": sum(v.get("format") != "long" for v in videos),
            "long": sum(v.get("format") == "long" for v in videos),
            "uploads_ok": len(uploads_ok), "uploads_failed": len(uploads_failed),
            "runs_ok": len(finished), "runs_failed": len(failed_runs),
            "avg_run_seconds": int(sum(durations) / len(durations)) if durations else 0,
            "library_mb": round(sum(v["size_mb"] for v in videos), 1),
            "disk_free_gb": round(shutil.disk_usage(data if data.exists() else Path(".")).free / 1e9, 1),
        },
        "imagecheck": _image_stats([e for e in evs if e["kind"] == "image_check"]),
        "perf": {"durations": durations[-15:], "min": min(durations, default=0), "max": max(durations, default=0),
                 "success_rate": round(100 * len(finished) / (len(finished) + len(failed_runs))) if finished or failed_runs else None,
                 "per_target": per_target, "errors": [e for e in evs if e["kind"] in ("run_failed", "upload_failed")][-8:]},
        "per_day": _per_day(videos),
        "videos": videos[:30],
        "by_category": {c: sum(v.get("category") == c for v in videos) for c in sorted({v.get("category", "?") for v in videos})},
        "topics": topics, "next_category": nxt,
        "queue": state.data.get("queue", []), "pending": bool(state.data.get("pending")),
        "held": state.data.get("held", []),
        "providers": {
            "cloudflare": {"configured": cloudflare.configured(), "neurons_used": round(usage.get("cloudflare", "day")),
                           "neurons_left": round(cloudflare.remaining()), "ceiling": round(cloudflare.daily_budget())},
            "kaggle": {"configured": kaggle_gpu.configured(), "usable_hours": round(kaggle_gpu.remaining_hours(), 1),
                       "cap": kaggle_gpu.weekly_budget_hours()},
            "llm": [{"name": n, "model": m} for n, _, m, _ in backends()],
            "image_order": chain.order(),
        },
        "credentials": creds,
        "workflow": _workflow(creds),
        "system": {**sysm, **_system_info()},
        "samples": list(SAMPLES),
        "settings": settings.snapshot(),
        "events": list(reversed(evs[-40:])),
        "log": _log_tail(),
        "scores": [{"topic": h["topic"], "score": h.get("score"), "created": h.get("created", "")[:10]}
                   for h in state.data["history"] if h.get("score") is not None][-12:],
    }


# ---------------------------------------------------------------- rendering helpers
E = html.escape


def _bar(cur: float, total: float, label: str = "") -> str:
    pct = 0 if not total else min(round(100 * cur / total), 100)
    cls = "hot" if pct >= 85 else ""
    return f'<div class="bar {cls}"><span style="width:{pct}%"></span></div> <small>{label or f"{cur:g}/{total:g}"}</small>'


def _bars(values: list[tuple[str, float]], height: int = 60) -> str:
    top = max([v for _, v in values] + [1])
    body = "".join(f'<rect x="{i * 22}" y="{height - 4 - (height - 8) * v / top:.1f}" width="18" '
                   f'height="{max((height - 8) * v / top, 1):.1f}" rx="2"><title>{E(str(k))}: {v:g}</title></rect>'
                   for i, (k, v) in enumerate(values))
    return f'<svg viewBox="0 0 {22 * max(len(values), 1)} {height}" class="chart">{body}</svg>'


def _spark(samples: list[dict], key: str) -> str:
    if len(samples) < 2:
        return "<small>collecting samples...</small>"
    pts = " ".join(f"{i * 300 / (len(samples) - 1):.1f},{50 - min(s[key], 100) / 2:.1f}" for i, s in enumerate(samples))
    return f'<svg viewBox="0 0 300 52" class="spark"><polyline points="{pts}" fill="none" stroke-width="2"/></svg>'


def _table(head: list[str], rows: list[list[str]]) -> str:
    th = "".join(f"<th>{E(h)}</th>" for h in head)
    return f"<table><tr>{th}</tr>{''.join('<tr>' + ''.join(f'<td>{c}</td>' for c in r) + '</tr>' for r in rows)}</table>"


def _section(title: str, body: str) -> str:
    return f"<section><h2>{E(title)}</h2>{body}</section>"


def _cards(items: list[tuple[str, str]]) -> str:
    return '<div class="cards">' + "".join(f'<div class="card"><b>{E(str(v))}</b><span>{E(l)}</span></div>' for l, v in items) + "</div>"


def _video_rows(videos: list[dict]) -> list[list[str]]:
    rows = []
    for v in videos:
        up = v.get("uploaded") or {}
        yt, ig = up.get("youtube"), up.get("instagram")
        links = []
        if yt and not str(yt).startswith("SKIPPED"):
            links.append(f'<a href="https://youtu.be/{E(str(yt))}" target="_blank">YouTube</a>')
        if ig and not str(ig).startswith("SKIPPED"):
            links.append(f"Instagram {E(str(ig))}")
        media = (f'<video controls preload="metadata" width="120" src="/media/{E(v["dir"])}/{E(v["video"])}"></video>'
                 if v.get("video") else "")
        thumb = f'<img width="120" src="/media/{E(v["dir"])}/thumbnail.jpg">' if v.get("thumbnail") else ""
        rows.append([media or thumb, f'<b>{E(v.get("title", ""))}</b><br><small>{E(v.get("topic", ""))} &middot; '
                     f'{E(v.get("category", ""))} &middot; {E(v.get("format", "short"))} &middot; {E(v.get("language", "en"))}</small>',
                     E(str(v.get("created", ""))[:16]), f'{v["size_mb"]} MB', " ".join(links) or "<small>not uploaded</small>"])
    return rows


def _event_rows(evs: list[dict]) -> list[list[str]]:
    return [[E(x["ts"]), f'<span class="{E(x["kind"])}">{E(x["kind"])}</span>',
             E(json.dumps({a: b for a, b in x.items() if a not in ("ts", "kind")}, default=str)[:170])] for x in evs]


# ---------------------------------------------------------------- pages
def page_overview(d: dict) -> str:
    k, live = d["kpi"], d["live"]
    alerts = [f"{n} not configured" for n, ok in d["credentials"].items() if not ok and n in ("YouTube upload", "Instagram upload")]
    alerts += [f'HELD for review: {E(h["topic"])}: {E("; ".join(h["reasons"])[:110])}' for h in d["held"]]
    alerts += [f'{e["kind"]}: {E(str(e.get("error", ""))[:90])}' for e in d["perf"]["errors"][-2:]]
    alert_html = "".join(f'<li class="warn">{a}</li>' for a in alerts) or '<li class="okline">no alerts</li>'
    cards = _cards([("Videos", k["videos_total"]), ("Shorts / Long", f'{k["shorts"]} / {k["long"]}'),
                    ("Uploads ok / failed", f'{k["uploads_ok"]} / {k["uploads_failed"]}'),
                    ("Runs ok / failed", f'{k["runs_ok"]} / {k["runs_failed"]}'), ("Avg run", f'{k["avg_run_seconds"] // 60} min'),
                    ("Library", f'{k["library_mb"]} MB'), ("Disk free", f'{k["disk_free_gb"]} GB')])
    now = (f'<b>{E(str(live.get("stage")))}</b> {E(str(live.get("topic", "")))} ({E(str(live.get("category", "")))})'
           if live.get("stage", "idle") != "idle" else "idle, waiting for the next scheduled run")
    return (_section("Right now", f"<p>{now}</p><p><small>next run: {E(str(d['next_run']))} &middot; pending uploads: {d['pending']}</small></p>")
            + _section("Overview", cards) + _section("Videos per day (14 days)", _bars(d["per_day"]))
            + _section("Alerts", f"<ul>{alert_html}</ul>")
            + _section("Latest videos", _table(["", "Title", "Created", "Size", "Links"], _video_rows(d["videos"][:3]))))


def page_workflow(d: dict) -> str:
    active = set(STAGE_NODES.get(d["live"].get("stage", "idle"), []))
    nodes = d["workflow"]
    w, h, gx, gy = 168, 62, 26, 60
    pos = {}
    for i, n in enumerate(nodes):
        row, col = divmod(i, 6)
        col = col if row == 0 else 5 - col                       # second row runs right-to-left (snake)
        pos[n["id"]] = (20 + col * (w + gx), 20 + row * (h + gy))
    marks = '<defs><marker id="ar" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8 z" fill="#789"/></marker></defs>'
    arrows = ""
    for a, b in zip(nodes, nodes[1:]):
        (x1, y1), (x2, y2) = pos[a["id"]], pos[b["id"]]
        if y1 == y2:
            sx, ex = (x1 + w, x2) if x2 > x1 else (x1, x2 + w)
            arrows += f'<line x1="{sx}" y1="{y1 + h // 2}" x2="{ex}" y2="{y2 + h // 2}" marker-end="url(#ar)"/>'
        else:
            arrows += f'<path d="M{x1 + w // 2},{y1 + h} V{y2}" marker-end="url(#ar)"/>'
    (ax, ay), (tx, ty) = pos["analytics"], pos["topic"]
    arrows += (f'<path class="loop" d="M{ax + w // 2},{ay + h} V{ay + h + 26} H{tx - 12} V{ty + h // 2} H{tx}" marker-end="url(#ar)"/>'
               f'<text x="{(ax + tx) // 2}" y="{ay + h + 22}" class="lbl">feedback</text>')
    boxes = ""
    for n in nodes:
        x, y = pos[n["id"]]
        cls = "node active" if n["id"] in active else "node"
        boxes += (f'<g class="{cls}"><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="9"/>'
                  f'<text x="{x + w // 2}" y="{y + 25}" class="t">{E(n["label"])}</text>'
                  f'<text x="{x + w // 2}" y="{y + 45}" class="s">{E(n["sub"][:30])}</text></g>')
    svg = f'<svg viewBox="0 0 {20 + 6 * (w + gx)} {20 + 2 * (h + gy) + 20}" class="flow">{marks}{arrows}{boxes}</svg>'
    stage = d["live"].get("stage", "idle")
    legend = (f"<p><small>Live stage: <b>{E(stage)}</b>. Highlighted boxes are running now. A Short's voice, visuals and render "
              "run together inside OpenReels; long-form runs them one by one.</small></p>")
    steps = _table(["Step", "What happens", "Provider / detail"], [
        [E(n["label"]), E(desc), E(n["sub"])] for n, desc in zip(nodes, (
            "Next topic from the rotation (or the analytics chooser's style pick).",
            "Researches the topic, writes the script and fact-checks every claim against sources.",
            "Checks script, image ideas and text for anything disrespectful; rewrites once, otherwise holds the video for you.",
            "Synthesises each line with the local Kokoro voice.",
            "Generates an illustration per scene; stock footage fills gaps; Kaggle adds motion clips (long-form).",
            "Assembles voice, visuals, captions and music into the video.",
            "Trims dead air, fixes pixel format, checks platform compliance.",
            "Writes platform-specific titles, captions and hashtags.",
            "Uploads to the configured platforms; failures are retried next run.",
            "Saves video + metadata to the library and logs events.",
            "Collects views and retention; scores feed future topic/style choices."))])
    return _section("Pipeline workflow", legend + svg) + _section("Stages", steps)


def _held_section(d: dict) -> str:
    if not d["held"]:
        return _section("Held for review", "<p><small>nothing is being held: every video passed the content review</small></p>")
    rows = [[E(h["topic"]), E(h.get("language", "en")), E("; ".join(h["reasons"])[:300]), E(h["when"][:16]),
             f"<code>videogen release {E(Path(h['folder']).name)}</code>" if h.get("folder") else "<small>blocked before rendering</small>"]
            for h in d["held"]]
    return _section("Held for review (not uploaded)", _table(["Topic", "Lang", "Why", "When", "Publish after checking"], rows))


def page_work(d: dict) -> str:
    cats = "".join(f"<li>{E(str(c))}: <b>{n}</b></li>" for c, n in d["by_category"].items()) or "<li>nothing yet</li>"
    queue = "".join(f'<li>{E(str(q.get("entry", {}).get("topic", "")))}</li>' for q in d["queue"]) or "<li>empty</li>"
    return (_held_section(d) + _section("All videos", _table(["", "Title", "Created", "Size", "Links"], _video_rows(d["videos"])))
            + _section("By category", f"<ul>{cats}</ul>") + _section("Queued Shorts (from long-form)", f"<ul>{queue}</ul>")
            + _section("Topic progress", _table(["Category", "Progress"], [
                [E(t["category"]) + (" <small>&larr; next</small>" if t["category"] == d["next_category"] else ""),
                 _bar(t["used"], t["total"])] for t in d["topics"]]))
            + _section("Activity", _table(["Time", "Event", "Details"], _event_rows(d["events"]))))


def page_performance(d: dict) -> str:
    p, s = d["perf"], d["system"]
    rate = "n/a" if p["success_rate"] is None else f'{p["success_rate"]}%'
    runs = _cards([("Success rate", rate), ("Fastest run", f'{p["min"] // 60}m {p["min"] % 60}s'),
                   ("Slowest run", f'{p["max"] // 60}m {p["max"] % 60}s'), ("Avg run", f'{d["kpi"]["avg_run_seconds"] // 60} min')])
    tgt = _table(["Target", "OK", "Failed"], [[E(t), str(v["ok"]), str(v["failed"])] for t, v in p["per_target"].items()]) \
        if p["per_target"] else "<p><small>no uploads yet</small></p>"
    if s.get("available"):
        res = (_cards([("CPU", f'{s["cpu"]:.0f}%'), ("Memory", f'{s["mem_pct"]:.0f}%'), ("Free RAM", f'{s["mem_free_gb"]} GB'),
                       ("Disk used", f'{s["disk_pct"]:.0f}%'), ("Host uptime", f'{s["uptime_h"]} h')])
               + f'<h3>CPU</h3>{_spark(d["samples"], "cpu")}<h3>Memory</h3>{_spark(d["samples"], "mem")}'
               + (_table(["Child process", "Memory"], [[E(c["name"]), f'{c["rss_mb"]} MB'] for c in s["children"]])
                  if s["children"] else "<p><small>no child processes running</small></p>"))
    else:
        res = "<p><small>install psutil for resource metrics</small></p>"
    scores = "".join(f'<li>{E(x["created"])} {E(x["topic"])}: <b>{x["score"]}</b></li>' for x in d["scores"]) \
        or "<li>no analytics yet (needs videos older than 48 hours)</li>"
    errs = _table(["Time", "Event", "Details"], _event_rows(p["errors"])) if p["errors"] else "<p><small>no errors recorded</small></p>"
    ic = d["imagecheck"]
    pct = f'{round(100 * ic["first_try_ok"] / ic["checked"])}%' if ic["checked"] else "n/a"
    imgs = _cards([("Images checked", ic["checked"]), ("Right first time", pct), ("Redrawn", ic["regenerated"]), ("Dropped", ic["dropped"])])
    return (_section("Image-vs-story check", imgs) + _section("Runs", runs + "<h3>Duration of recent runs (seconds)</h3>" + _bars([(str(i + 1), v) for i, v in enumerate(p["durations"])]))
            + _section("Uploads by platform", tgt) + _section("System resources", res)
            + _section("Video performance scores", f"<ul>{scores}</ul>") + _section("Recent errors", errs))


def page_providers(d: dict) -> str:
    pr = d["providers"]
    cf, kg = pr["cloudflare"], pr["kaggle"]
    budgets = _table(["Provider", "State", "Budget"], [
        ["Cloudflare images (FLUX)", "configured" if cf["configured"] else "not configured",
         _bar(cf["neurons_used"], cf["ceiling"], f'{cf["neurons_used"]} / {cf["ceiling"]} neurons used today')],
        ["Kaggle GPU (SDXL, Wan 2.2)", "configured" if kg["configured"] else "not configured",
         _bar(max(kg["cap"] - kg["usable_hours"], 0), kg["cap"], f'{kg["usable_hours"]} h usable this week of {kg["cap"]:g}')]])
    llm = _table(["Order", "Backend", "Model"], [[str(i + 1), E(b["name"]), E(b["model"])] for i, b in enumerate(pr["llm"])]) \
        if pr["llm"] else "<p><small>no text LLM configured</small></p>"
    creds = "".join(f'<li class="{"ok" if ok else "no"}">{E(n)}</li>' for n, ok in d["credentials"].items())
    return (_section("Free-tier budgets", budgets) + _section("Text LLM chain (first available wins)", llm)
            + _section("Image providers", f"<p>Order: <b>{E(' then '.join(pr['image_order']))}</b>; stock footage and text cards are the final fallback.</p>")
            + _section("Credentials configured", f"<ul>{creds}</ul><p><small>Secrets live in .env and are never shown.</small></p>"))


def page_settings(d: dict) -> str:
    groups: dict[str, list[dict]] = {}
    for s in d["settings"]:
        groups.setdefault(s["group"], []).append(s)
    out = ""
    for g, items in groups.items():
        rows = ""
        for s in items:
            k = E(s["key"])
            if s["kind"] == "bool":
                field = f'<select name="{k}"><option{" selected" if s["value"] == "true" else ""}>true</option><option{" selected" if s["value"] == "false" else ""}>false</option></select>'
            elif s["kind"] == "choice":
                field = f'<select name="{k}">' + "".join(f'<option{" selected" if c == s["value"] else ""}>{E(c)}</option>' for c in s["choices"]) + "</select>"
            else:
                field = f'<input name="{k}" value="{E(s["value"])}">'
            badge = ' <span class="badge">restart</span>' if s["restart"] else ""
            ov = ' <span class="badge ov">changed</span>' if s["overridden"] else ""
            rows += (f'<tr><td><b>{E(s["label"])}</b>{badge}{ov}<br><small>{k} &middot; default {E(s["default"])}'
                     f'{" &middot; " + E(s["help"]) if s["help"] else ""}</small></td><td>{field}</td></tr>')
        out += _section(g, f"<table>{rows}</table>")
    note = ('<p><small>Saved to settings.json and applied to the next run. Settings marked <i>restart</i> are read when the '
            "scheduler starts. API keys and tokens are not editable here (edit .env).</small></p>")
    return (note + f'<form id="sf">{out}<p><button type="submit">Save settings</button> <span id="msg"></span></p></form>'
            "<script>document.getElementById('sf').addEventListener('submit',async e=>{e.preventDefault();"
            "const u={};new FormData(e.target).forEach((v,k)=>u[k]=v);"
            "const r=await fetch('/api/settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({updates:u})});"
            "const j=await r.json();document.getElementById('msg').textContent=r.ok?'saved':'error: '+j.error;});</script>")


def page_system(d: dict) -> str:
    s, sc = d["system"], d["schedule"]
    rows = [("Version", s["version"]), ("Python", s["python"]), ("Platform", s["platform"]), ("Host", s["host"]),
            ("Process id", s["pid"]), ("Dashboard uptime", f'{s["uptime_min"]} min'), ("Data dir", s["data_dir"]),
            ("Topics file", s["topics_file"]), ("Schedule", f'{sc["cron"]} ({sc["tz"]})'), ("Next run", d["next_run"]),
            ("ffmpeg found", s["ffmpeg"]), ("node found", s["node"]), ("OpenReels found", s["openreels"])]
    if s.get("available"):
        rows += [("CPUs", s["cpus"]), ("Memory", f'{s["mem_total_gb"]} GB total'), ("Disk", f'{s["disk_free_gb"]} of {s["disk_total_gb"]} GB free')]
    return (_section("System", _table(["Item", "Value"], [[E(a), E(str(b))] for a, b in rows]))
            + _section("Log (latest lines)", f'<pre>{E(chr(10).join(d["log"]))}</pre>'))


GUIDE_PATH = Path(__file__).with_name("GUIDE.md")


def page_guide(d: dict) -> str:
    try:
        body, toc = mdrender.render(GUIDE_PATH.read_text(encoding="utf-8"))
    except OSError:
        return _section("Guide", "<p>GUIDE.md is missing from this installation.</p>")
    nav = "".join(f'<li><a href="#{a}">{E(t)}</a></li>' for t, a in toc)
    return f'<div class="guide"><aside><b>Contents</b><ul>{nav}</ul></aside><article>{body}</article></div>'


RENDERERS = {"overview": page_overview, "workflow": page_workflow, "work": page_work, "performance": page_performance,
             "providers": page_providers, "settings": page_settings, "system": page_system, "guide": page_guide}
CSS = """body{font:14px system-ui,sans-serif;margin:0;background:#0f1419;color:#e6e6e6}header{padding:14px 24px;background:#161c24}
h1{margin:0 0 6px;font-size:20px}nav{display:flex;flex-wrap:wrap;gap:4px;margin-top:10px}nav a{padding:6px 14px;border-radius:6px 6px 0 0;color:#9ab;text-decoration:none;background:#1d2530}
nav a.on{background:#0f1419;color:#fff;border-bottom:2px solid #4a9}main{padding:16px 24px;display:grid;gap:16px}section{background:#161c24;border-radius:10px;padding:14px 18px}
h2{margin:0 0 10px;font-size:15px;color:#9ab}h3{margin:12px 0 4px;font-size:13px;color:#9ab}.cards{display:flex;flex-wrap:wrap;gap:10px}
.card{background:#1d2530;border-radius:8px;padding:10px 16px;min-width:110px}.card b{display:block;font-size:20px}.card span{color:#9ab}
table{width:100%;border-collapse:collapse}td,th{padding:5px 8px;text-align:left;border-bottom:1px solid #243;vertical-align:top}small{color:#9ab}
.pill{display:inline-block;padding:3px 12px;border-radius:12px;background:#456}.pill.busy{background:#2a6}
.bar{height:8px;background:#243;border-radius:4px;overflow:hidden;width:180px;display:inline-block}.bar span{display:block;height:100%;background:#4a9}.bar.hot span{background:#d85}
.chart rect{fill:#4a9}.chart{max-width:520px;width:100%}.spark{max-width:520px;width:100%;background:#1d2530;border-radius:6px}.spark polyline{stroke:#7cf}
.ok:before{content:"\\2713 ";color:#4c8}.no:before{content:"\\2717 ";color:#e66}ul{margin:0;padding-left:18px}.warn{color:#fb6}.okline{color:#8e8}
.upload_failed,.run_failed{color:#f88}.upload_ok,.run_finished{color:#8e8}pre{margin:0;white-space:pre-wrap;font-size:12px;color:#bcd}a{color:#7cf}
.flow{width:100%;max-width:1000px}.flow .node rect{fill:#1d2530;stroke:#345;stroke-width:1.5}.flow .node.active rect{fill:#1d4a3a;stroke:#4c8;stroke-width:3;animation:p 1.2s infinite}
.flow .t{fill:#e6e6e6;font-size:13px;font-weight:600;text-anchor:middle}.flow .s{fill:#9ab;font-size:10.5px;text-anchor:middle}.flow line,.flow path{stroke:#789;stroke-width:2;fill:none}
.flow .loop{stroke-dasharray:6 4;stroke:#6a8}.flow .lbl{fill:#6a8;font-size:11px;text-anchor:middle}@keyframes p{50%{stroke-opacity:.4}}
input,select{background:#1d2530;color:#e6e6e6;border:1px solid #345;border-radius:4px;padding:5px 8px;min-width:200px}button{background:#2a6;color:#fff;border:0;border-radius:6px;padding:8px 18px;cursor:pointer}
.guide{display:grid;grid-template-columns:230px minmax(0,1fr);gap:24px;align-items:start}.guide aside{position:sticky;top:8px;background:#161c24;border-radius:10px;padding:12px 16px}
.guide aside ul{list-style:none;padding:0;margin:8px 0 0}.guide aside li{padding:3px 0}.guide article{background:#161c24;border-radius:10px;padding:8px 26px 20px;max-width:980px;line-height:1.55}
.guide h1{font-size:24px}.guide h2{font-size:18px;color:#cde;margin-top:28px;border-bottom:1px solid #243;padding-bottom:4px}.guide h3{font-size:15px;color:#bcd}
.guide pre{background:#0b0f14;border-radius:8px;padding:10px 14px;overflow-x:auto}.guide code{background:#1d2530;border-radius:4px;padding:1px 5px;font-size:12.5px}.guide pre code{background:none;padding:0}
@media(max-width:800px){.guide{grid-template-columns:1fr}}
.badge{font-size:10px;background:#543;border-radius:8px;padding:1px 7px}.badge.ov{background:#354}"""


def render_page(name: str, d: dict) -> str:
    live = d["live"]
    busy = live.get("stage", "idle") != "idle"
    detail = " ".join(E(str(live[x])) for x in ("category", "topic", "format", "target") if live.get(x))
    nav = "".join(f'<a href="/{"" if k == "overview" else k}" class="{"on" if k == name else ""}">{E(t)}</a>' for k, t in PAGES)
    refresh = "" if name == "settings" else "<script>setTimeout(()=>location.reload(),15000)</script>"
    since = f" {int(time.time() - live.get('since', time.time()))}s" if busy else ""
    return (f'<!doctype html><html><head><meta charset="utf-8"><title>videogen - {E(name)}</title>'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><style>{CSS}</style></head><body>'
            f'<header><h1>videogen <span class="pill{" busy" if busy else ""}">{E(str(live.get("stage", "idle")))}</span> '
            f'<small>{detail}{since}</small></h1><small>updated {E(d["generated_at"])} &middot; schedule {E(d["schedule"]["cron"])} '
            f'{E(d["schedule"]["tz"])} &middot; next run {E(str(d["next_run"]))}</small><nav>{nav}</nav></header>'
            f"<main>{RENDERERS[name](d)}</main>{refresh}</body></html>")


# ---------------------------------------------------------------- server
def _authorized(h: BaseHTTPRequestHandler, token: str, query: dict) -> tuple[bool, bool]:
    """Returns (allowed, set_cookie)."""
    if not token:
        return True, False
    given = (h.headers.get("Authorization", "").removeprefix("Bearer ") or h.headers.get("X-Dashboard-Token", ""))
    if given and hmac.compare_digest(given, token):
        return True, False
    if "token" in query and hmac.compare_digest(query["token"][0], token):
        return True, True
    cookie = re.search(r"dash_token=([^;]+)", h.headers.get("Cookie", ""))
    return bool(cookie and hmac.compare_digest(unquote(cookie.group(1)), token)), False


class Handler(BaseHTTPRequestHandler):
    token = ""

    def log_message(self, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, default=str).encode(), "application/json")

    def do_GET(self):
        url = urlparse(self.path)
        ok, cookie = _authorized(self, self.token, parse_qs(url.query))
        if not ok:
            return self._send(401, b"unauthorized: pass ?token=... or an Authorization: Bearer header", "text/plain")
        extra = {"Set-Cookie": f"dash_token={self.token}; HttpOnly; SameSite=Strict; Path=/"} if cookie else {}
        if url.path == "/healthz":
            return self._send(200, b"ok", "text/plain", extra)
        if url.path == "/api/status":
            return self._send(200, json.dumps(collect(), default=str).encode(), "application/json", extra)
        name = url.path.strip("/") or "overview"
        if name in RENDERERS:
            return self._send(200, render_page(name, collect()).encode(), "text/html; charset=utf-8", extra)
        m = re.fullmatch(r"/media/([^/]+)/([^/]+)", url.path)
        if m and m.group(2) in MEDIA_FILES:
            return self._media(unquote(m.group(1)), m.group(2))
        self._send(404, b"not found", "text/plain")

    def do_POST(self):
        url = urlparse(self.path)
        ok, _ = _authorized(self, self.token, parse_qs(url.query))
        if not ok:
            return self._json(401, {"error": "unauthorized"})
        if url.path != "/api/settings":
            return self._json(404, {"error": "not found"})
        origin = self.headers.get("Origin")
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json" or (
                origin and urlparse(origin).netloc != self.headers.get("Host")):
            return self._json(400, {"error": "JSON from the dashboard origin only"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            saved = settings.save(body["updates"])
        except (ValueError, KeyError, TypeError) as e:
            return self._json(400, {"error": str(e)})
        self._json(200, {"ok": True, "saved": saved})

    def _media(self, folder: str, name: str) -> None:
        lib = (_data() / "library").resolve()
        f = (lib / folder / name).resolve()
        if lib not in f.parents or not f.is_file():
            return self._send(404, b"not found", "text/plain")
        blob, total = f.read_bytes(), f.stat().st_size
        rng = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if rng and (rng.group(1) or rng.group(2)):
            start = int(rng.group(1)) if rng.group(1) else max(total - int(rng.group(2)), 0)
            end = min(int(rng.group(2)), total - 1) if rng.group(1) and rng.group(2) else total - 1
            if start > end:
                return self._send(416, b"", "text/plain", {"Content-Range": f"bytes */{total}"})
            return self._send(206, blob[start:end + 1], MEDIA_FILES[name],
                              {"Content-Range": f"bytes {start}-{end}/{total}", "Accept-Ranges": "bytes"})
        self._send(200, blob, MEDIA_FILES[name], {"Accept-Ranges": "bytes"})


def start(host: str | None = None, port: int | None = None) -> ThreadingHTTPServer:
    """Serve in a daemon thread (plus a resource sampler). Defaults: DASHBOARD_HOST 127.0.0.1, DASHBOARD_PORT 8765."""
    host = host or os.getenv("DASHBOARD_HOST", "127.0.0.1")
    port = int(os.getenv("DASHBOARD_PORT", "8765")) if port is None else port
    handler = type("BoundHandler", (Handler,), {"token": os.getenv("DASHBOARD_TOKEN", "")})
    server = ThreadingHTTPServer((host, port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stop = threading.Event()
    interval = float(os.getenv("DASH_SAMPLE_SECONDS", "20"))

    def sampler() -> None:
        sample_once()
        while not stop.wait(interval):
            sample_once()

    threading.Thread(target=sampler, daemon=True).start()
    orig = server.shutdown
    server.shutdown = lambda: (stop.set(), orig())[1]            # also stops the sampler
    log.info("dashboard on http://%s:%d (%s)", host, server.server_address[1], "token required" if handler.token else "no token")
    return server
