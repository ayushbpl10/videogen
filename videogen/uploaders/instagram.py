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
from ..secure import redact

log = logging.getLogger("videogen.instagram")


def _key(name: str, profile: str = "") -> str:
    return f"{profile.upper()}_IG_{name}" if profile else f"IG_{name}"


def configured(profile: str = "") -> bool:
    return bool(os.getenv(_key("USER_ID", profile)) and os.getenv(_key("ACCESS_TOKEN", profile)))


def _v() -> str:
    return os.getenv("IG_GRAPH_VERSION", "v23.0")


def _graph(path: str) -> str:
    return f"https://graph.facebook.com/{_v()}/{path}"


def _auth(profile: str = "") -> dict[str, str]:
    return {"Authorization": f"Bearer {os.environ[_key('ACCESS_TOKEN', profile)]}"}


def _check(r: requests.Response) -> dict:
    try:
        data = r.json()
    except ValueError:
        data = {"raw": r.text}
    if not r.ok or "error" in data:
        raise RuntimeError(redact(f"Instagram API error {r.status_code}: {data}"))
    return data


def check(profile: str = "") -> str:
    r = requests.get(_graph(os.environ[_key("USER_ID", profile)]), headers=_auth(profile), params={"fields": "username"}, timeout=30)
    return _check(r)["username"]


FULL_METRICS = "views,reach,shares,saved,likes,comments,total_interactions,ig_reels_avg_watch_time,reels_skip_rate"
CORE_METRICS = "views,reach,shares,saved,likes,comments"


def metrics(media_id: str, since: date | None = None, profile: str = "") -> dict:
    """Reel insights (lifetime). ig_reels_avg_watch_time is in ms; reels_skip_rate = share skipping in first 3s."""
    for names in (FULL_METRICS, CORE_METRICS):
        r = requests.get(_graph(f"{media_id}/insights"), headers=_auth(profile), params={"metric": names}, timeout=30)
        if r.ok:
            return {d["name"]: d["values"][0]["value"] for d in r.json().get("data", [])}
        last = r.text
    raise RuntimeError(redact(f"Instagram insights failed: {last}"))


def upload(video: Path, meta: Metadata, trial: bool = False, poll_interval: float = 5, timeout: float = 600,
           profile: str = "", youtube_url: str = "") -> str:
    """Publish a Reel. `profile` picks the account's credentials ("" = main, "cartoon" = CARTOON_IG_*).
    `youtube_url`, when set, is added to the caption to drive reach back to YouTube."""
    if (meta.language or "").strip().lower() != "hi":
        raise ValueError(f"Instagram uploads are strictly Hindi-only (got language={meta.language!r})")
    ig_id, token = os.environ[_key("USER_ID", profile)], os.environ[_key("ACCESS_TOKEN", profile)]
    data = {
        "media_type": "REELS",
        "upload_type": "resumable",
        "caption": meta.instagram_caption(youtube_url=youtube_url),
        "share_to_feed": "true",
        "thumb_offset": os.getenv("IG_THUMB_OFFSET_MS", "1500"),
    }
    if trial:
        data["trial_params"] = json.dumps({"graduation_strategy": os.getenv("IG_TRIAL_STRATEGY", "SS_PERFORMANCE")})
    size = video.stat().st_size
    container = ""
    for attempt in range(3):
        r = requests.post(_graph(f"{ig_id}/media"), headers=_auth(profile), timeout=60, data=data)
        created = _check(r)
        container = created["id"]
        upload_uri = created.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{_v()}/{container}"
        with video.open("rb") as f:
            r = requests.post(
                upload_uri,
                headers={"Authorization": f"OAuth {token}", "offset": "0", "file_size": str(size),
                         "Content-Type": "video/mp4"},
                data=f, timeout=600,
            )
        try:
            _check(r)
            break
        except RuntimeError as e:
            if "ProcessingFailedError" in str(e) and attempt < 2:
                log.warning("instagram rupload ProcessingFailedError (attempt %d/3); retrying with fresh container", attempt + 1)
                time.sleep(min(poll_interval, 3))
                continue
            raise

    deadline = time.time() + timeout
    while True:
        r = requests.get(_graph(container), headers=_auth(profile), timeout=30, params={"fields": "status_code,status"})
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

    r = requests.post(_graph(f"{ig_id}/media_publish"), headers=_auth(profile), timeout=60, data={"creation_id": container})
    media_id = _check(r)["id"]
    log.info("instagram published media %s", media_id)
    return media_id
