"""Instagram Reels publishing via the Instagram Graph API (Facebook Login) using resumable upload,
so no public hosting of the video file is required."""
from __future__ import annotations

import logging
import os
import time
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


def upload(video: Path, meta: Metadata, poll_interval: float = 5, timeout: float = 600) -> str:
    ig_id, token = os.environ["IG_USER_ID"], os.environ["IG_ACCESS_TOKEN"]
    r = requests.post(_graph(f"{ig_id}/media"), timeout=60, data={
        "media_type": "REELS",
        "upload_type": "resumable",
        "caption": meta.instagram_caption(),
        "share_to_feed": "true",
        "access_token": token,
    })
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
