"""Instagram Reels publishing via the Instagram Graph API (Facebook Login) using resumable upload,
so no public hosting of the video file is required."""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import date
from pathlib import Path

import requests

from ..metadata import Metadata

log = logging.getLogger("videogen.instagram")


def configured() -> bool:
    return bool(os.getenv("IG_USER_ID") and os.getenv("IG_ACCESS_TOKEN"))


def _v() -> str:
    return os.getenv("IG_GRAPH_VERSION", "v23.0")


def _graph(path: str) -> str:
    return f"https://graph.facebook.com/{_v()}/{path}"


def _check(r: requests.Response) -> dict:
    try:
        data = r.json()
    except ValueError:
        data = {"raw": r.text}
    if not r.ok or "error" in data:
        raise RuntimeError(f"Instagram API error {r.status_code}: {data}")
    return data


def check() -> str:
    r = requests.get(_graph(os.environ["IG_USER_ID"]),
                     params={"fields": "username", "access_token": os.environ["IG_ACCESS_TOKEN"]}, timeout=30)
    return _check(r)["username"]


FULL_METRICS = "views,reach,shares,saved,likes,comments,total_interactions,ig_reels_avg_watch_time,reels_skip_rate"
CORE_METRICS = "views,reach,shares,saved,likes,comments"


def metrics(media_id: str, since: date | None = None) -> dict:
    """Reel insights (lifetime). ig_reels_avg_watch_time is in ms; reels_skip_rate = share skipping in first 3s."""
    token = os.environ["IG_ACCESS_TOKEN"]
    for names in (FULL_METRICS, CORE_METRICS):
        r = requests.get(_graph(f"{media_id}/insights"), params={"metric": names, "access_token": token}, timeout=30)
        if r.ok:
            return {d["name"]: d["values"][0]["value"] for d in r.json().get("data", [])}
        last = r.text
    raise RuntimeError(f"Instagram insights failed: {last}")


def upload(video: Path, meta: Metadata, trial: bool = False, poll_interval: float = 5, timeout: float = 600) -> str:
    """Publish a Reel. `trial=True` publishes a Trial Reel (shown to non-followers first; graduates to
    followers per IG_TRIAL_STRATEGY: SS_PERFORMANCE (automatic, default) or MANUAL)."""
    ig_id, token = os.environ["IG_USER_ID"], os.environ["IG_ACCESS_TOKEN"]
    data = {
        "media_type": "REELS",
        "upload_type": "resumable",
        "caption": meta.instagram_caption(),
        "share_to_feed": "true",
        "thumb_offset": os.getenv("IG_THUMB_OFFSET_MS", "1500"),
        "access_token": token,
    }
    if trial:
        data["trial_params"] = json.dumps({"graduation_strategy": os.getenv("IG_TRIAL_STRATEGY", "SS_PERFORMANCE")})
    r = requests.post(_graph(f"{ig_id}/media"), timeout=60, data=data)
    container = _check(r)["id"]

    size = video.stat().st_size
    with video.open("rb") as f:
        r = requests.post(
            f"https://rupload.facebook.com/ig-api-upload/{_v()}/{container}",
            headers={"Authorization": f"OAuth {token}", "offset": "0", "file_size": str(size)},
            data=f, timeout=600,
        )
    _check(r)

    deadline = time.time() + timeout
    while True:
        r = requests.get(_graph(container), timeout=30,
                         params={"fields": "status_code,status", "access_token": token})
        st = _check(r)
        code = st.get("status_code")
        log.info("instagram container %s: %s", container, code)
        if code == "FINISHED":
            break
        if code in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram processing failed: {st}")
        if time.time() > deadline:
            raise TimeoutError(f"Instagram processing timed out: {st}")
        time.sleep(poll_interval)

    r = requests.post(_graph(f"{ig_id}/media_publish"), timeout=60,
                      data={"creation_id": container, "access_token": token})
    media_id = _check(r)["id"]
    log.info("instagram published media %s", media_id)
    return media_id
