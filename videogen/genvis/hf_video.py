"""Hugging Face ZeroGPU video generation using Lightricks/ltx-video-distilled.

Calls the public Gradio Space running on shared NVIDIA H200 GPUs (5 free GPU minutes per day with HF_TOKEN).
Supports text-to-video and image-to-video for 2-4 second motion clips.
Raises ProviderExhausted on quota limits or queue timeouts so callers fall back to Kaggle or Ken Burns.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urljoin
from urllib.request import Request, urlopen

from . import ProviderExhausted, usage

log = logging.getLogger("videogen.genvis.hf_video")
NAME = "hf_video"
SPACE_HOST = "https://lightricks-ltx-video-distilled.hf.space"
DEFAULT_SPACE = "Lightricks/ltx-video-distilled"


def configured() -> bool:
    return bool(os.getenv("HF_TOKEN"))


def _auth_headers() -> dict[str, str]:
    h = {"User-Agent": "videogen"}
    tok = os.getenv("HF_TOKEN")
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def generate_clip(prompt: str, image: Path | bytes | None = None, duration: int = 2,
                  width: int = 704, height: int = 512, timeout_sec: int = 120) -> bytes:
    """Generate a 2-4 second MP4 video clip from a prompt and optional still image (raises ProviderExhausted or RuntimeError)."""
    if usage.is_exhausted(NAME, "day"):
        raise ProviderExhausted(NAME, "daily ZeroGPU quota used up")

    img_payload = None
    task_type = "text-to-video"
    if image:
        raw = image if isinstance(image, bytes) else Path(image).read_bytes()
        b64 = base64.b64encode(raw).decode("ascii")
        img_payload = f"data:image/png;base64,{b64}"
        task_type = "image-to-video"

    # payload matching Lightricks/ltx-video-distilled text_to_video endpoint
    data = [
        prompt[:500],                     # 16: Prompt
        "worst quality, inconsistent motion, blurry, distorted, extra limbs, text, watermark",  # 35: Neg prompt
        img_payload,                      # 14: image_n
        None,                             # 15: video_n
        height,                           # 44: Height
        width,                            # 45: Width
        task_type,                        # 34: task
        duration,                         # 27: Video Duration (seconds)
        9,                                # 22: Frames to use
        42,                               # 37: Seed
        True,                             # 38: Randomize Seed
        1.0,                              # 41: Guidance Scale
        True                              # 28: Improve Texture
    ]

    submit_url = f"{SPACE_HOST}/gradio_api/call/text_to_video"
    req_body = json.dumps({"data": data}).encode("utf-8")
    submit_req = Request(submit_url, data=req_body, headers={**_auth_headers(), "Content-Type": "application/json"})

    try:
        with urlopen(submit_req, timeout=30) as r:
            resp = json.loads(r.read())
            event_id = resp.get("event_id")
            if not event_id:
                raise RuntimeError("no event_id returned from ZeroGPU Space")
    except HTTPError as e:
        err_body = ""
        try:
            err_body = e.read().decode("utf-8", errors="replace") if getattr(e, "fp", None) else ""
        except Exception:
            pass
        if e.code in (402, 429) or "quota" in f"{e} {err_body}".lower():
            usage.mark_exhausted(NAME, "day")
            raise ProviderExhausted(NAME, f"Hugging Face ZeroGPU quota exhausted ({e})")
        raise RuntimeError(f"Hugging Face ZeroGPU HTTP {e.code}: {e.reason}")

    # Poll / stream SSE results from /gradio_api/call/text_to_video/<event_id>
    status_url = f"{SPACE_HOST}/gradio_api/call/text_to_video/{event_id}"
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        time.sleep(2.0)
        try:
            poll_req = Request(status_url, headers=_auth_headers())
            with urlopen(poll_req, timeout=20) as r:
                raw_text = r.read().decode("utf-8", errors="replace")
                event_name = ""
                for line in raw_text.splitlines():
                    if line.startswith("event:"):
                        event_name = line.removeprefix("event:").strip()
                    elif line.startswith("data:"):
                        payload = line.removeprefix("data:").strip()
                        if event_name == "error":
                            if "quota" in payload.lower():
                                usage.mark_exhausted(NAME, "day")
                                raise ProviderExhausted(NAME, f"ZeroGPU quota exhausted ({payload[:160]})")
                            raise RuntimeError(f"ZeroGPU error: {payload[:200]}")
                        if not payload or payload == "null":
                            continue
                        parsed = json.loads(payload)
                        if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict) and parsed[0].get("url"):
                            video_url = parsed[0]["url"]
                            if not video_url.startswith("http"):
                                video_url = urljoin(SPACE_HOST, video_url)
                            with urlopen(Request(video_url, headers=_auth_headers()), timeout=40) as vr:
                                usage.add(NAME, "day", duration / 60.0)  # track GPU minutes
                                return vr.read()
                        if isinstance(parsed, dict) and parsed.get("status") == "error":
                            raise RuntimeError(f"ZeroGPU error: {parsed.get('message') or parsed}")
        except HTTPError as e:
            if e.code in (402, 429):
                usage.mark_exhausted(NAME, "day")
                raise ProviderExhausted(NAME, "ZeroGPU quota exhausted during generation")
            continue
        except (OSError, TimeoutError):
            continue

    raise RuntimeError(f"Hugging Face ZeroGPU timed out after {timeout_sec}s")


def animate(items: list[dict], out_dir: Path) -> dict[str, Path]:
    """items: [{'id', 'prompt', 'image': Path, 'w', 'h'}] -> {id: mp4 path}."""
    out_dir.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}
    for item in items:
        dest = out_dir / f"{item['id']}.mp4"
        try:
            mp4_bytes = generate_clip(item["prompt"], item.get("image"), duration=item.get("duration", 2),
                                      width=item.get("w", 704), height=item.get("h", 512))
            dest.write_bytes(mp4_bytes)
            out[item["id"]] = dest
        except ProviderExhausted:
            raise
        except Exception as e:
            log.warning("HF ZeroGPU motion clip %s failed: %s", item["id"], e)
    return out
