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

from . import analytics, edge_tts_provider, events, failures, mdrender, settings, status
from .genvis import chain, cloudflare, hf_video, kaggle_gpu, nereo, pollinations, usage
from .metadata import backends
from .topics import State, load_topics
from .uploaders import instagram, youtube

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
    "ElevenLabs narration": ("ELEVENLABS_API_KEY",),
    "Nereo (fast visual failover)": ("NEREO_API_KEY",),
    "Hugging Face ZeroGPU (LTX-Video)": ("HF_TOKEN",),
    "YouTube cartoon channel": ("CARTOON_YOUTUBE_CLIENT_ID", "CARTOON_YOUTUBE_CLIENT_SECRET", "CARTOON_YOUTUBE_REFRESH_TOKEN"),
    "Instagram cartoon channel": ("CARTOON_IG_USER_ID", "CARTOON_IG_ACCESS_TOKEN"),
}
PAGES = [("overview", "Overview"), ("health", "Health"), ("workflow", "Workflow"), ("work", "Work done"), ("performance", "Performance"),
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
            m = json.loads(mp.read_text(encoding="utf-8-sig"))
        except ValueError:
            continue
        video = next((f for f in ("long.mp4", "short.mp4") if (d / f).exists()), None)
        m.update(dir=d.name, video=video, thumbnail=(d / "thumbnail.jpg").exists(),
                 size_mb=round(sum(f.stat().st_size for f in d.iterdir() if f.is_file()) / 1e6, 1))
        out.append(m)
    return out


def _next_run() -> str | None:
    """Next scheduled run; with RUN_EVERY_DAYS=N it is the first fire time at least N days after the last video."""
    from apscheduler.triggers.cron import CronTrigger

    tz = os.getenv("TZ", "UTC")
    try:
        trig = CronTrigger.from_crontab(os.getenv("SCHEDULE_CRON", "0 9 * * *"), timezone=tz)
        base = datetime.now(trig.timezone)
        every = int(os.getenv("RUN_EVERY_DAYS", "1"))
        made = [h["created"][:10] for h in State(_data() / "state.json").data["history"] if h.get("created")]
        if every > 1 and made:
            earliest = datetime.fromisoformat(max(made)).replace(tzinfo=trig.timezone) + timedelta(days=every)
            base = max(base, earliest.replace(hour=0, minute=0, second=0) - timedelta(seconds=1))
        nxt = trig.get_next_fire_time(None, base)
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
        {"id": "voice", "label": "Narration", "sub": "Kokoro EN, ElevenLabs HI"},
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


def _cartoon_info() -> dict:
    """The separate children's cartoon pipeline: channel login, topic progress, held items, last run."""
    path = os.getenv("CARTOON_TOPICS_FILE") or str(Path(os.getenv("TOPICS_FILE", "/app/config/topics.yaml")).with_name("cartoons.yaml"))
    state = State(_data() / "state_cartoon.json")
    try:
        cats = [{"category": n, "total": len(c["topics"]), "used": len(state.data["used"].get(n, []))}
                for n, c in load_topics(path)["categories"].items()]
    except (OSError, ValueError):
        cats = []
    return {"configured": youtube.configured("cartoon"), "categories": cats, "held": len(state.data.get("held", [])),
            "last": (state.data["history"] or [{}])[-1].get("created"), "every_days": os.getenv("CARTOON_RUN_EVERY_DAYS", "1")}


def _load_verification(profile: str) -> dict | None:
    p = _data() / f"verification_{profile}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError):
        return None


_AUTH_CHANNELS = (
    ("youtube", youtube, ""),
    ("youtube-cartoon", youtube, "cartoon"),
    ("instagram", instagram, ""),
    ("instagram-cartoon", instagram, "cartoon"),
)


def _check_channel_auth(mod, profile: str, live: bool) -> dict:
    configured = bool(mod.configured(profile) if profile else mod.configured())
    if not configured:
        return {"configured": False, "status": "not_configured", "account": "", "error": ""}
    if not live:
        return {"configured": True, "status": "configured", "account": "", "error": ""}
    try:
        acct = mod.check(profile) if profile else mod.check()
        return {"configured": True, "status": "ok", "account": str(acct), "error": ""}
    except Exception as e:
        return {"configured": True, "status": "error", "account": "", "error": str(e)[:200]}


def health_snapshot(live_auth: bool = False) -> dict:
    """System health, channel auth states, core tool checks and latest verification gate snapshots."""
    auth = {name: _check_channel_auth(mod, prof, live_auth) for name, mod, prof in _AUTH_CHANNELS}
    sys_info = _system_info()
    ver = {p: _load_verification(p) for p in ("main", "cartoon")}
    any_error = any(a["status"] == "error" for a in auth.values())
    any_cfg = any(a["configured"] for a in auth.values())
    ver_issues = sum(len((v or {}).get("issues") or []) for v in ver.values())
    missing_tools = any(not sys_info[k] for k in ("ffmpeg", "node", "openreels"))
    overall = "unhealthy" if (any_error or not any_cfg) else ("degraded" if (ver_issues or missing_tools) else "healthy")
    return {
        "status": overall,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "live": status.read(),
        "auth": auth,
        "verification": ver,
        "tools": {k: sys_info[k] for k in ("ffmpeg", "node", "openreels")},
        "credentials": {name: all(os.getenv(k) for k in keys) for name, keys in CREDENTIALS.items()},
        "recent_failures": len(failures.list_failures(limit=25)),
    }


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
        "failures": failures.list_failures(limit=25),
        "providers": {
            "cloudflare": {"configured": cloudflare.configured(), "neurons_used": round(usage.get("cloudflare", "day")),
                           "neurons_left": round(cloudflare.remaining()), "ceiling": round(cloudflare.daily_budget())},
            "pollinations": {"configured": pollinations.configured(), "count": round(usage.get("pollinations", "day"))},
            "nereo": {"configured": nereo.configured(), "spent": round(nereo.spent_today(), 3),
                      "budget": round(nereo.budget_usd(), 2)},
            "hf_video": {"configured": hf_video.configured(), "minutes_used": round(usage.get("hf_video", "day"), 2), "cap": 5.0},
            "kaggle": {"configured": kaggle_gpu.configured(), "usable_hours": round(kaggle_gpu.remaining_hours(), 1),
                       "cap": kaggle_gpu.weekly_budget_hours()},
            "edge_tts": {"configured": edge_tts_provider.configured()},
            "llm": [{"name": n, "model": m} for n, _, m, _ in backends()],
            "image_order": chain.order(),
        },
        "credentials": creds,
        "health": health_snapshot(live_auth=False),
        "cartoon": _cartoon_info(),
        "workflow": _workflow(creds),
        "system": {**sysm, **_system_info()},
        "samples": list(SAMPLES),
        "settings": settings.snapshot(),
        "events": list(reversed(evs[-40:])),
        "log": _log_tail(),
        "scores": [{"topic": h["topic"], "score": h.get("score"), "created": h.get("created", "")[:10]}
                   for h in state.data["history"] if h.get("score") is not None][-12:],
        "analytics": analytics_snapshot(),
    }


# ---------------------------------------------------------------- rendering helpers
E = html.escape


def _clip(text: str, n: int = 26) -> str:
    return text[:n] + "\u2026" if len(text) > n else text


def _bar(cur: float, total: float, label: str = "") -> str:
    pct = 0 if not total else min(round(100 * cur / total), 100)
    cls = "hot" if pct >= 85 else ""
    return f'<div class="bar {cls}"><span style="width:{pct}%"></span></div> <small>{label or f"{cur:g}/{total:g}"}</small>'


def _bars(values: list[tuple[str, float]], height: int = 60) -> str:
    top = max([v for _, v in values] + [1])
    body = "".join(f'<rect x="{i * 22 + 2}" y="{height - 4 - (height - 8) * v / top:.1f}" width="14" '
                   f'height="{max((height - 8) * v / top, 1):.1f}" rx="4"><title>{E(str(k))}: {v:g}</title></rect>'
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
                     E(str(v.get("created", ""))[:16].replace("T", " ")), f'{v["size_mb"]} MB', " ".join(links) or "<small>not uploaded</small>"])
    return rows


def _event_rows(evs: list[dict]) -> list[list[str]]:
    return [[E(x["ts"]), f'<span class="{E(x["kind"])}">{E(x["kind"])}</span>',
             E(json.dumps({a: b for a, b in x.items() if a not in ("ts", "kind")}, default=str)[:170])] for x in evs]


# ---------------------------------------------------------------- pages
def page_overview(d: dict) -> str:
    k, live = d["kpi"], d["live"]
    alerts = [f"{n} not configured" for n, ok in d["credentials"].items() if not ok and n in ("YouTube upload", "Instagram upload")]
    alerts += [f'HELD for review: {E(h["topic"])}: {E("; ".join(h["reasons"])[:110])}' for h in d["held"]]
    alerts += [f'{E(str(e["kind"]))}: {E(str(e.get("error", ""))[:90])}' for e in d["perf"]["errors"][-2:]]
    alert_html = "".join(f'<li class="warn">{a}</li>' for a in alerts) or '<li class="okline">no alerts</li>'
    cards = _cards([("Videos", k["videos_total"]), ("Shorts / Long", f'{k["shorts"]} / {k["long"]}'),
                    ("Uploads ok / failed", f'{k["uploads_ok"]} / {k["uploads_failed"]}'),
                    ("Runs ok / failed", f'{k["runs_ok"]} / {k["runs_failed"]}'), ("Avg run", f'{k["avg_run_seconds"] // 60} min'),
                    ("Library", f'{k["library_mb"]} MB'), ("Disk free", f'{k["disk_free_gb"]} GB')])
    now = (f'<b>{E(str(live.get("stage")))}</b> {E(str(live.get("topic", "")))} ({E(str(live.get("category", "")))})'
           if live.get("stage", "idle") != "idle" else "idle, waiting for the next scheduled run")
    active = set(STAGE_NODES.get(live.get("stage", "idle"), []))
    strip = '<div class="strip">' + "".join(f'<span class="step{" on" if n["id"] in active else ""}">{E(n["label"])}</span>' for n in d["workflow"]) + "</div>"
    return (_section("Right now", f'<div class="hero"><div>{now}</div><small>{"uploads waiting to be retried" if d["pending"] else "no uploads waiting"}</small></div>{strip}')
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
                  f'<text x="{x + w // 2}" y="{y + 45}" class="s">{E(_clip(n["sub"]))}</text><title>{E(n["sub"])}</title></g>')
    svg = f'<svg viewBox="0 0 {20 + 6 * (w + gx)} {20 + 2 * (h + gy) + 20}" class="flow">{marks}{arrows}{boxes}</svg>'
    stage = d["live"].get("stage", "idle")
    legend = (f"<p><small>Live stage: <b>{E(stage)}</b>. Highlighted boxes are running now. A Short's voice, visuals and render "
              "run together inside OpenReels; long-form runs them one by one.</small></p>")
    steps = _table(["Step", "What happens", "Provider / detail"], [
        [E(n["label"]), E(desc), E(n["sub"])] for n, desc in zip(nodes, (
            "Next topic from the rotation (or the analytics chooser's style pick).",
            "Researches the topic, writes the script and fact-checks every claim against sources.",
            "Checks script, image ideas and text for anything disrespectful; rewrites once, otherwise holds the video for you.",
            "Synthesises each line: Kokoro (English, local) or ElevenLabs / Gemini TTS (Hindi).",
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
    rows = [[E(h["topic"]), E(h.get("language", "en")), E("; ".join(h["reasons"])[:300]), E(h["when"][:16].replace("T", " ")),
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


def analytics_snapshot() -> dict:
    return {p: analytics.insights(State(_data() / ("state.json" if p == "main" else f"state_{p}.json")))
            for p in ("main", "cartoon")}


def _analytics_view(ins: dict) -> str:
    main = ins.get("main") or {}
    yt = (main.get("platforms") or {}).get("youtube") or {}
    ig = (main.get("platforms") or {}).get("instagram") or {}
    cards = _cards([
        ("YT videos", yt.get("videos", 0)),
        ("YT views", yt.get("total_views", 0)),
        ("YT avg ret", f"{yt['avg_retention_pct']}%" if yt.get("avg_retention_pct") is not None else "n/a"),
        ("IG videos", ig.get("videos", 0)),
        ("IG reach", ig.get("total_reach", 0)),
        ("IG avg skip", f"{ig['avg_skip_rate_pct']}%" if ig.get("avg_skip_rate_pct") is not None else "n/a"),
    ])
    recs = "".join(f"<li>{E(r)}</li>" for r in main.get("recommendations") or [])
    p_rows = []
    for dim, rows in (main.get("parameters") or {}).items():
        for r in rows[:5]:
            p_rows.append([E(dim), E(r["value"]), str(r["count"]),
                           f"{r['avg_score']:.2f}" if r["avg_score"] is not None else "-",
                           str(r["yt_avg_views"]) if r["yt_avg_views"] is not None else "-",
                           str(r["ig_avg_reach"]) if r["ig_avg_reach"] is not None else "-"])
    ptbl = _table(["Parameter", "Value", "Videos", "Avg Score", "YT Avg Views", "IG Avg Reach"], p_rows) \
        if p_rows else "<p><small>no parameter data yet (needs videos older than 48 hours)</small></p>"
    return f"{cards}<ul>{recs}</ul>{ptbl}"


def _failures_view(items: list[dict]) -> str:
    if not items:
        return "<p><small>no failure diagnostic logs recorded</small></p>"
    rows = []
    for it in items:
        file_name = it.get("file", it.get("id"))
        file_link = f'<code>{E(file_name)}</code>'
        top = f' &middot; topic: <b>{E(it.get("topic"))}</b>' if it.get("topic") else ""
        details = (f'<b>{E(it.get("kind", ""))}</b> (stage: <i>{E(it.get("stage", "unknown"))}</i>){top}<br>'
                   f'<small style="color:var(--err)">{E(it.get("error", ""))}</small>')
        rows.append([E(str(it.get("ts", ""))), details, file_link])
    return _table(["Time", "Failure Diagnostic Summary", "Report File"], rows)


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
            + _section("Content analytics (YouTube & Instagram)", _analytics_view(d.get("analytics", {})))
            + _section("Video performance scores", f"<ul>{scores}</ul>") + _section("Recent errors", errs)
            + _section("Failure diagnosis logs (stored in DATA_DIR/failures)", _failures_view(d.get("failures", []))))


def page_providers(d: dict) -> str:
    pr = d["providers"]
    cf, kg, nr = pr["cloudflare"], pr["kaggle"], pr.get("nereo", {"configured": False, "spent": 0, "budget": 0})
    hf = pr.get("hf_video", {"configured": False, "minutes_used": 0, "cap": 5.0})
    pol = pr.get("pollinations", {"configured": True, "count": 0})
    et = pr.get("edge_tts", {"configured": True})
    cf_state = f"{len(cloudflare.accounts())} account(s) active" if cf["configured"] else "not configured"
    rows = [
        ["Cloudflare images (FLUX)", cf_state,
         _bar(cf["neurons_used"], cf["ceiling"], f'{cf["neurons_used"]} / {cf["ceiling"]} neurons used today')],
        ["Pollinations images (Turbo/FLUX)", "configured" if pol["configured"] else "not configured",
         f'{pol["count"]} images generated today (free, fast failover)'],
        ["Nereo failover (Z-Image)", "configured" if nr["configured"] else "not configured",
         _bar(nr["spent"], nr["budget"], f'${nr["spent"]:.2f} / ${nr["budget"]:.2f} USD spent today')],
        ["Hugging Face ZeroGPU (LTX-Video)", "configured" if hf["configured"] else "not configured",
         _bar(hf["minutes_used"], hf["cap"], f'{hf["minutes_used"]} / {hf["cap"]} GPU min used today')],
        ["Microsoft Edge Neural TTS", "configured" if et["configured"] else "not configured",
         "Unlimited keyless voices (Madhur, Swara, Prabhat)"],
        ["Kaggle GPU (SDXL, LTX-Video)", "configured" if kg["configured"] else "not configured",
         _bar(max(kg["cap"] - kg["usable_hours"], 0), kg["cap"], f'{kg["usable_hours"]} h usable this week of {kg["cap"]:g}')]]
    budgets = _table(["Provider", "State", "Budget"], rows)
    llm = _table(["Order", "Backend", "Model"], [[str(i + 1), E(b["name"]), E(b["model"])] for i, b in enumerate(pr["llm"])]) \
        if pr["llm"] else "<p><small>no text LLM configured</small></p>"
    creds = "".join(f'<li class="{"ok" if ok else "no"}">{E(n)}</li>' for n, ok in d["credentials"].items())
    ct = d.get("cartoon") or {"configured": False, "categories": [], "held": 0, "last": None, "every_days": "1"}
    login = "connected" if ct["configured"] else "not connected: run <code>videogen auth-youtube --profile cartoon</code>"
    crows = [[E(c["category"]), _bar(c["used"], c["total"], f'{c["used"]} of {c["total"]} stories told')] for c in ct["categories"]]
    cartoon = (f'<p>Channel login: <b>{login}</b> &middot; a story every {E(str(ct["every_days"]))} days in Hindi and English &middot; '
               f'made for kids &middot; held for review: <b>{ct["held"]}</b> &middot; last video: {E(str(ct["last"] or "none yet"))}</p>'
               + (_table(["Story list", "Progress"], crows) if crows else ""))
    return (_section("Free-tier budgets", budgets) + _section("Text LLM chain (first available wins)", llm)
            + _section("Cartoon channel (children, separate pipeline)", cartoon)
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


def page_health(d: dict) -> str:
    h = d["health"]
    st = h["status"]
    color = {"healthy": "var(--accent2)", "degraded": "var(--warn)", "unhealthy": "var(--bad)"}[st]
    banner = (f'<div class="hero"><div><b style="color:{color}">{E(st.upper())}</b>'
              f' &middot; <small>checked {E(h["generated_at"])}</small></div>'
              f'<button id="btnLiveAuth" onclick="checkLiveAuth()" style="padding:7px 16px;font-size:12px">Check Live Auth</button></div>'
              f'<div id="liveAuthBox"></div>'
              '<script>function checkLiveAuth(){const b=document.getElementById("btnLiveAuth");b.disabled=true;b.innerText="Checking...";'
              'fetch("/api/health?live=1").then(r=>r.json()).then(j=>{'
              'const rows=Object.entries(j.auth).map(([k,v])=>"<tr><td><b>"+k+"</b></td><td>"+v.status+"</td><td>"+(v.account||v.error||"-")+"</td></tr>").join("");'
              'document.getElementById("liveAuthBox").innerHTML="<h3>Live check ("+j.status.toUpperCase()+")</h3><table><tr><th>Channel</th><th>Status</th><th>Account / Error</th></tr>"+rows+"</table>";'
              'b.disabled=false;b.innerText="Check Live Auth";}).catch(e=>{b.disabled=false;b.innerText="Check Live Auth";alert("Health check failed: "+e);});}</script>')
    auth_rows = []
    for name, info in h["auth"].items():
        cls = "ok" if info["configured"] else "no"
        label = info["status"].replace("_", " ")
        auth_rows.append([f"<b>{E(name)}</b>", f'<span class="{cls}">{E(label)}</span>',
                          E(info["account"] or info["error"] or "-")])
    ver_rows = []
    issue_items = []
    for prof, v in h["verification"].items():
        if not v:
            ver_rows.append([f"<b>{E(prof)}</b>", "-", "-", "-", "-", "<small>not run yet</small>"])
            continue
        iss = v.get("issues") or []
        ver_rows.append([f"<b>{E(prof)}</b>", str(v.get("total", 0)), f'{v.get("yt_ok", 0)}/{v.get("total", 0)}',
                         f'{v.get("ig_ok", 0)}/{v.get("shorts_total", 0)}', f'{v.get("meta_ok", 0)}/{v.get("total", 0)}',
                         f'<span class="{"no" if iss else "ok"}">{len(iss)}</span>'])
        issue_items += [f'<li><b>{E(prof)}</b> / {E(it["folder"])}: {E("; ".join(it.get("problems") or []))}</li>' for it in iss[:10]]
    tools_rows = [[E(k), f'<span class="{"ok" if ok else "no"}">{"ok" if ok else "missing"}</span>'] for k, ok in h["tools"].items()]
    tools_rows.append(["Recent failures", E(str(h["recent_failures"]))])
    tools_rows.append(["Live stage", E(str(h["live"].get("stage", "idle")))])
    cred_rows = [[E(k), f'<span class="{"ok" if ok else "no"}">{"set" if ok else "missing"}</span>'] for k, ok in h["credentials"].items()]
    issues_html = f'<ul>{"".join(issue_items)}</ul>' if issue_items else '<p class="okline">No verification gaps recorded.</p>'
    return (_section("System health", banner)
            + _section("Channel authentication", _table(["Channel", "Status", "Account / Error"], auth_rows))
            + _section("Verification gate", _table(["Pipeline", "Total", "YouTube", "Instagram Shorts", "Metadata", "Issues"], ver_rows) + issues_html)
            + _section("Runtime checks", _table(["Check", "Status"], tools_rows))
            + _section("Provider credentials (presence only)", _table(["Integration", "Configured"], cred_rows)))


RENDERERS = {"overview": page_overview, "health": page_health, "workflow": page_workflow, "work": page_work, "performance": page_performance,
             "providers": page_providers, "settings": page_settings, "system": page_system, "guide": page_guide}
CSS = """:root{--bg:#0a0f1e;--bg2:#0d1428;--panel:#121a30;--panel2:#18223d;--line:#222f50;--text:#e8edf8;--muted:#8e9bbd;--accent:#7b8cff;--accent2:#27d3a8;--warn:#f6bf4a;--bad:#ff6b7d;--shadow:0 8px 28px rgba(0,0,0,.35)}
@media(prefers-color-scheme:light){:root{--bg:#f3f5fb;--bg2:#ffffff;--panel:#ffffff;--panel2:#f0f3fb;--line:#dde3f2;--text:#18213a;--muted:#667394;--accent:#4f5df0;--accent2:#0ea581;--warn:#b7791f;--bad:#d1384b;--shadow:0 6px 22px rgba(30,45,90,.10)}}
*{box-sizing:border-box}body{margin:0;font:14px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:radial-gradient(1100px 500px at 85% -10%,rgba(123,140,255,.14),transparent 60%),var(--bg);color:var(--text)}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}small{color:var(--muted)}code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.app{display:grid;grid-template-columns:252px minmax(0,1fr);min-height:100vh}
.side{position:sticky;top:0;height:100vh;padding:22px 16px;background:var(--bg2);border-right:1px solid var(--line);display:flex;flex-direction:column;gap:18px}
.brand{display:flex;align-items:center;gap:11px;padding:2px 8px}.logo{width:38px;height:38px;border-radius:11px;background:linear-gradient(135deg,var(--accent),var(--accent2));display:grid;place-items:center;color:#fff;font-size:17px;box-shadow:0 6px 18px rgba(123,140,255,.45)}
.brand b{display:block;font-size:17px;letter-spacing:.2px}.brand small{font-size:11px}
nav{display:flex;flex-direction:column;gap:3px}nav a{display:flex;align-items:center;gap:11px;padding:9px 12px;border-radius:10px;color:var(--muted);font-weight:500;transition:.15s}
nav a::before{content:attr(data-i);width:22px;height:22px;border-radius:7px;background:var(--panel2);display:grid;place-items:center;font-size:12px;color:var(--muted);transition:.15s}
nav a:hover{background:var(--panel);color:var(--text);text-decoration:none}nav a.on{background:linear-gradient(90deg,rgba(123,140,255,.20),rgba(123,140,255,.04));color:var(--text);box-shadow:inset 3px 0 0 var(--accent)}
nav a.on::before{background:var(--accent);color:#fff}
.live{margin-top:auto;background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:13px 14px}.live .row{display:flex;align-items:center;gap:8px;font-weight:600}
.dot{width:9px;height:9px;border-radius:50%;background:var(--muted)}.busy .dot{background:var(--accent2);box-shadow:0 0 0 0 rgba(39,211,168,.6);animation:pulse 1.6s infinite}
@keyframes pulse{70%{box-shadow:0 0 0 9px rgba(39,211,168,0)}100%{box-shadow:0 0 0 0 rgba(39,211,168,0)}}
.live small{display:block;margin-top:5px;line-height:1.35}
.content{min-width:0}.top{display:flex;justify-content:space-between;align-items:flex-end;gap:16px;flex-wrap:wrap;padding:26px 32px 6px}
.top h1{margin:0;font-size:26px;letter-spacing:-.3px}.top small{font-size:12.5px}.chips{display:flex;gap:8px;flex-wrap:wrap}
.chip{display:inline-flex;align-items:center;gap:7px;padding:5px 12px;border-radius:999px;background:var(--panel);border:1px solid var(--line);font-size:12.5px;color:var(--muted)}.chip b{color:var(--text);font-weight:600}
main{padding:14px 32px 40px;display:grid;gap:18px}
section{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:18px 22px;box-shadow:var(--shadow)}
h2{margin:0 0 14px;font-size:12px;font-weight:700;letter-spacing:.9px;text-transform:uppercase;color:var(--muted);display:flex;align-items:center;gap:9px}h2::before{content:"";width:4px;height:14px;border-radius:2px;background:linear-gradient(var(--accent),var(--accent2))}
h3{margin:14px 0 5px;font-size:13px;color:var(--muted)}p{margin:6px 0}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(138px,1fr));gap:12px}
.card{background:var(--panel2);border:1px solid var(--line);border-radius:13px;padding:14px 16px;position:relative;overflow:hidden}.card::after{content:"";position:absolute;inset:0 auto 0 0;width:3px;background:linear-gradient(var(--accent),var(--accent2))}
.card b{display:block;font-size:24px;font-weight:700;letter-spacing:-.4px}.card span{color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.5px}
.strip{display:flex;flex-wrap:wrap;gap:8px}.step{padding:7px 13px;border-radius:999px;border:1px solid var(--line);background:var(--panel2);color:var(--muted);font-size:12.5px;font-weight:500}
.step.on{background:linear-gradient(90deg,var(--accent),var(--accent2));color:#fff;border-color:transparent;box-shadow:0 4px 16px rgba(39,211,168,.35);animation:glow 1.6s infinite}@keyframes glow{50%{opacity:.78}}
.hero{display:flex;justify-content:space-between;gap:20px;flex-wrap:wrap;align-items:center;margin-bottom:14px}.hero b{font-size:18px}
table{width:100%;border-collapse:separate;border-spacing:0}th{font-size:11px;text-transform:uppercase;letter-spacing:.7px;color:var(--muted);font-weight:600;text-align:left;padding:8px 10px;border-bottom:1px solid var(--line)}
td{padding:11px 10px;border-bottom:1px solid var(--line);vertical-align:middle}tr:last-child td{border-bottom:0}tbody tr:hover td{background:rgba(123,140,255,.06)}
video,img{border-radius:9px;background:#000;display:block}
.pill{display:inline-block;padding:3px 12px;border-radius:999px;background:var(--panel2);border:1px solid var(--line);font-size:12px}.pill.busy{background:rgba(39,211,168,.15);border-color:var(--accent2);color:var(--accent2)}
.bar{height:8px;background:var(--panel2);border-radius:5px;overflow:hidden;width:200px;display:inline-block;vertical-align:middle;border:1px solid var(--line)}.bar span{display:block;height:100%;background:linear-gradient(90deg,var(--accent),var(--accent2));border-radius:5px}.bar.hot span{background:linear-gradient(90deg,var(--warn),var(--bad))}
.chart rect{fill:url(#g)}.chart{max-width:640px;width:100%;height:96px}.chart rect{fill:var(--accent)}.spark{max-width:560px;width:100%;background:var(--panel2);border-radius:10px}.spark polyline{stroke:var(--accent2)}
.ok:before{content:"\\2713 ";color:var(--accent2);font-weight:700}.no:before{content:"\\2717 ";color:var(--bad);font-weight:700}ul{margin:0;padding-left:18px}.warn{color:var(--warn)}.okline{color:var(--accent2)}
.upload_failed,.run_failed,.content_held,.run_held{color:var(--bad)}.upload_ok,.run_finished,.content_fixed{color:var(--accent2)}pre{margin:0;white-space:pre-wrap;font-size:12px;color:var(--muted);font-family:ui-monospace,Menlo,Consolas,monospace}
.flow{width:100%;max-width:1100px}.flow .node rect{fill:var(--panel2);stroke:var(--line);stroke-width:1.5}.flow .node.active rect{fill:rgba(39,211,168,.16);stroke:var(--accent2);stroke-width:3;animation:p 1.2s infinite}
.flow .t{fill:var(--text);font-size:13px;font-weight:600;text-anchor:middle}.flow .s{fill:var(--muted);font-size:10.5px;text-anchor:middle}.flow line,.flow path{stroke:var(--muted);stroke-width:2;fill:none;opacity:.7}
.flow .loop{stroke-dasharray:6 4;stroke:var(--accent2)}.flow .lbl{fill:var(--accent2);font-size:11px;text-anchor:middle}@keyframes p{50%{stroke-opacity:.4}}
input,select{background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:9px;padding:8px 11px;min-width:220px;font:inherit}input:focus,select:focus{outline:2px solid var(--accent);border-color:transparent}
button{background:linear-gradient(135deg,var(--accent),var(--accent2));color:#fff;border:0;border-radius:10px;padding:10px 22px;cursor:pointer;font-weight:600;box-shadow:0 6px 18px rgba(123,140,255,.35)}button:hover{filter:brightness(1.08)}
.guide{display:grid;grid-template-columns:230px minmax(0,1fr);gap:22px;align-items:start}.guide aside{position:sticky;top:12px;background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:14px 16px}
.guide aside ul{list-style:none;padding:0;margin:8px 0 0}.guide aside li{padding:4px 0}.guide article{background:var(--panel);border:1px solid var(--line);border-radius:16px;padding:10px 30px 24px;max-width:1000px;line-height:1.65}
.guide h1{font-size:26px}.guide h2{font-size:19px;text-transform:none;letter-spacing:0;color:var(--text);margin-top:30px;border-bottom:1px solid var(--line);padding-bottom:6px}.guide h2::before{display:none}.guide h3{font-size:15px;color:var(--text)}
.guide pre{background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:12px 16px;overflow-x:auto;color:var(--text)}.guide code{background:var(--panel2);border-radius:5px;padding:1px 6px;font-size:12.5px}.guide pre code{background:none;padding:0}
.badge{font-size:10px;background:rgba(246,191,74,.18);color:var(--warn);border-radius:8px;padding:1px 8px}.badge.ov{background:rgba(39,211,168,.16);color:var(--accent2)}
@media(max-width:900px){.app{grid-template-columns:1fr}.side{position:static;height:auto;flex-direction:row;flex-wrap:wrap;align-items:center;padding:12px 14px;border-right:0;border-bottom:1px solid var(--line)}
nav{flex-direction:row;overflow-x:auto;flex:1 1 100%;order:3}nav a{white-space:nowrap}.live{display:none}.top,main{padding-left:16px;padding-right:16px}.guide{grid-template-columns:1fr}}"""


ICONS = {"overview": "\u25a6", "health": "\u2764", "workflow": "\u21c4", "work": "\u25b6", "performance": "\u2197", "providers": "\u25c8",
         "settings": "\u2699", "system": "\u2630", "guide": "?"}


TRIGGER_SCRIPT = """<script>
function triggerRun(p){
  const m=p==='cartoon'?document.getElementById('btnTrigCartoon'):document.getElementById('btnTrigMain');
  if(m){m.disabled=true;m.innerText='Starting...';}
  fetch('/api/trigger',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({pipeline:p})})
  .then(r=>r.json()).then(data=>{
    alert(data.message||data.error||(data.ok?'Run started!':'Could not trigger run'));
    location.reload();
  }).catch(e=>{
    alert('Error: '+e);
    if(m){m.disabled=false;m.innerText=p==='cartoon'?'\u25b6 Run Cartoon':'\u25b6 Run Now';}
  });
}
</script>"""


def render_page(name: str, d: dict) -> str:
    live = d["live"]
    busy = live.get("stage", "idle") != "idle"
    stage = E(str(live.get("stage", "idle")))
    detail = " &middot; ".join(E(str(live[x])) for x in ("category", "topic", "format", "target") if live.get(x))
    nav = "".join(f'<a href="/{"" if k == "overview" else k}" data-i="{ICONS.get(k, "")}" class="{"on" if k == name else ""}">{E(t)}</a>'
                  for k, t in PAGES)
    refresh = "" if name == "settings" else "<script>setTimeout(()=>location.reload(),15000)</script>"
    since = f" &middot; {int(time.time() - live.get('since', time.time()))}s" if busy else ""
    title = dict(PAGES)[name]
    n = int(os.getenv("RUN_EVERY_DAYS", "1"))
    every = f", every {n} days" if n > 1 else ""
    has_triggers = name not in ("guide", "settings")
    trig_chips = (f'<button id="btnTrigMain" onclick="triggerRun(\'main\')" style="padding:6px 14px;font-size:12px;margin-left:6px">&#9654; Run Now</button>'
                  f'<button id="btnTrigCartoon" onclick="triggerRun(\'cartoon\')" style="padding:6px 14px;font-size:12px;margin-left:4px;background:linear-gradient(135deg,#e17055,#d63031)">&#9654; Run Cartoon</button>') if has_triggers else ""
    trig_script = TRIGGER_SCRIPT if has_triggers else ""
    return (f'<!doctype html><html><head><meta charset="utf-8"><title>videogen - {E(name)}</title>'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><style>{CSS}</style></head><body><div class="app">'
            f'<aside class="side"><div class="brand"><div class="logo">&#9654;</div><div><b>videogen</b><small>autonomous video studio</small></div></div>'
            f'<nav>{nav}</nav><div class="live{" busy" if busy else ""}"><div class="row"><span class="dot"></span>'
            f'<span class="pill{" busy" if busy else ""}">{stage}</span></div><small>{detail or "waiting for the next run"}{since}</small>'
            f'<small>next run {E(str(d["next_run"]))}</small></div></aside>'
            f'<div class="content"><div class="top"><div><h1>{E(title)}</h1><small>updated {E(d["generated_at"])}</small></div>'
            f'<div class="chips"><span class="chip">schedule <b>{E(d["schedule"]["cron"])} {E(d["schedule"]["tz"])}{every}</b></span>'
            f'<span class="chip">next run <b>{E(str(d["next_run"]))}</b></span>{trig_chips}</div></div>'
            f"<main>{RENDERERS[name](d)}</main></div></div>{refresh}{trig_script}</body></html>")


def _async_trigger(profile: str = "main") -> None:
    from . import cli, pipeline
    log.info("manual trigger initiated from dashboard for profile %s", profile)
    try:
        topics_file = cli._topics_file(profile)
        pipeline.run_once(topics_file, profile=profile)
        while pipeline.sameday_pending(profile=profile):
            pipeline.run_once(topics_file, profile=profile)
    except Exception as e:
        log.exception("manually triggered run failed: %s", e)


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


_TRIGGER_LOCK = threading.Lock()
_ACTIVE_TRIGGER: threading.Thread | None = None


def _parse_pipeline(handler: BaseHTTPRequestHandler) -> str | None:
    try:
        body = json.loads(handler.rfile.read(int(handler.headers.get("Content-Length", 0))) or b"{}")
    except Exception:
        body = {}
    profile = body.get("pipeline", "main") if isinstance(body, dict) else "main"
    return profile if profile in ("main", "cartoon") else None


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
        if url.path == "/api/health":
            live_auth = parse_qs(url.query).get("live", ["0"])[0] in ("1", "true", "yes")
            return self._send(200, json.dumps(health_snapshot(live_auth=live_auth), default=str).encode(), "application/json", extra)
        if url.path == "/api/analytics":
            return self._send(200, json.dumps(analytics_snapshot(), default=str).encode(), "application/json", extra)
        if url.path == "/api/status":
            return self._send(200, json.dumps(collect(), default=str).encode(), "application/json", extra)
        if url.path == "/api/failures":
            return self._send(200, json.dumps(failures.list_failures(limit=50), default=str).encode(), "application/json", extra)
        mf = re.fullmatch(r"/api/failures/([^/]+)", url.path)
        if mf:
            rep = failures.get_failure(unquote(mf.group(1)))
            if rep:
                return self._send(200, json.dumps(rep, default=str).encode(), "application/json", extra)
            return self._send(404, b"failure report not found", "text/plain")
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
        if url.path not in ("/api/settings", "/api/trigger", "/api/retry-uploads"):
            return self._json(404, {"error": "not found"})
        origin = self.headers.get("Origin")
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json" or (
                origin and urlparse(origin).netloc != self.headers.get("Host")):
            return self._json(400, {"error": "JSON from the dashboard origin only"})
        if url.path == "/api/retry-uploads":
            profile = _parse_pipeline(self)
            if not profile:
                return self._json(400, {"error": "invalid pipeline"})
            if status.read().get("stage", "idle") != "idle":
                return self._json(409, {"ok": False, "error": "Pipeline is currently busy"})
            from . import pipeline
            res = pipeline.retry_unuploaded(profile=profile)
            return self._json(200, {"ok": True, "retried": res})
        if url.path == "/api/trigger":
            global _ACTIVE_TRIGGER
            profile = _parse_pipeline(self)
            if not profile:
                return self._json(400, {"error": "invalid pipeline"})
            with _TRIGGER_LOCK:
                cur_stage = status.read().get("stage", "idle")
                if cur_stage != "idle" or (_ACTIVE_TRIGGER is not None and _ACTIVE_TRIGGER.is_alive()):
                    return self._json(409, {"ok": False, "error": f"Pipeline is currently busy ({cur_stage})"})
                t = threading.Thread(target=_async_trigger, args=(profile,), daemon=True)
                _ACTIVE_TRIGGER = t
                t.start()
            t.join(0.05)
            return self._json(200, {"ok": True, "message": f"{profile.capitalize()} pipeline run started"})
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
