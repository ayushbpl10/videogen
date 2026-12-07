"""Cloudflare Workers AI text-to-image (FLUX.1 schnell, Apache-2.0) on the free 10,000 neurons/day allowance."""
from __future__ import annotations

import base64
import io
import logging
import math
import os

import requests

from . import ProviderExhausted, usage

log = logging.getLogger("videogen.genvis.cloudflare")
NAME = "cloudflare"
MODEL = "@cf/black-forest-labs/flux-1-schnell"
TILE = 512


def configured() -> bool:
    return bool(os.getenv("CLOUDFLARE_ACCOUNT_ID") and os.getenv("CLOUDFLARE_API_TOKEN"))


def neuron_cost(width: int, height: int, steps: int) -> float:
    """Published FLUX.1 schnell price: 4.80 neurons per 512x512 tile plus 9.60 per tile per step."""
    tiles = math.ceil(width / TILE) * math.ceil(height / TILE)
    return tiles * (4.8 + 9.6 * steps)


def daily_budget() -> float:
    """Self-imposed ceiling below Cloudflare's 10,000 so other uses of the account keep some headroom."""
    return float(os.getenv("CF_DAILY_NEURONS", "9000"))


def remaining() -> float:
    if not configured() or usage.is_exhausted(NAME, "day"):
        return 0.0
    return max(daily_budget() - usage.get(NAME, "day"), 0.0)


def affordable(count: int, width: int, height: int, steps: int = 4) -> int:
    """How many images of this size fit in today's remaining budget (capped at `count`)."""
    per = neuron_cost(width, height, steps)
    return min(count, int(remaining() // per)) if per else 0


def _to_png(data: bytes, width: int, height: int) -> bytes:
    from PIL import Image

    img = Image.open(io.BytesIO(data)).convert("RGB")
    if (img.width, img.height) != (width, height):          # cover-crop to the requested aspect ratio
        scale = max(width / img.width, height / img.height)
        img = img.resize((max(width, round(img.width * scale)), max(height, round(img.height * scale))))
        left, top = (img.width - width) // 2, (img.height - height) // 2
        img = img.crop((left, top, left + width, top + height))
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def _post(prompt: str, steps: int, width: int | None, height: int | None) -> requests.Response:
    acct, token = os.environ["CLOUDFLARE_ACCOUNT_ID"], os.environ["CLOUDFLARE_API_TOKEN"]
    body: dict = {"prompt": prompt[:2000], "steps": steps}
    if width and height:
        body.update(width=width, height=height)
    url = f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/run/{MODEL}"
    for attempt in range(2):            # a hung connection once cost 120s: fail fast and retry once
        try:
            return requests.post(url, headers={"Authorization": f"Bearer {token}"}, json=body,
                                 timeout=float(os.getenv("CF_TIMEOUT_S", "45")))
        except (requests.Timeout, requests.ConnectionError) as e:
            if attempt:
                raise
            log.warning("Cloudflare request %s; retrying once", type(e).__name__)


def _is_quota_error(r: requests.Response) -> bool:
    text = r.text.lower()
    return r.status_code == 429 or '"code":4006' in text.replace(" ", "") or "daily free allocation" in text


def generate(prompt: str, width: int = 1024, height: int = 1024, steps: int = 4) -> bytes:
    """One image as PNG bytes. Raises ProviderExhausted when the free allowance is spent."""
    if not configured():
        raise ProviderExhausted(NAME, "not configured")
    cost = neuron_cost(width, height, steps)
    if remaining() < cost:
        raise ProviderExhausted(NAME, f"daily budget used ({usage.get(NAME, 'day'):.0f}/{daily_budget():.0f} neurons)")
    r = _post(prompt, steps, width, height)
    if r.status_code == 400:       # model rejected custom dimensions: fall back to its default size and crop
        r = _post(prompt, steps, None, None)
        cost = neuron_cost(1024, 1024, steps)
    if _is_quota_error(r):
        usage.mark_exhausted(NAME, "day")
        raise ProviderExhausted(NAME, "Cloudflare reports the daily free allocation is used up")
    if not r.ok:
        raise RuntimeError(f"Cloudflare Workers AI HTTP {r.status_code}: {r.text[:200]}")
    data = r.json()
    if not data.get("success", True) or "image" not in (data.get("result") or {}):
        raise RuntimeError(f"Cloudflare Workers AI error: {str(data.get('errors'))[:200]}")
    cf_header = str(r.headers.get("cf-ai-neurons", "")).strip()
    if cf_header and cf_header.replace(".", "", 1).isdigit():
        cost = float(cf_header)
    usage.add(NAME, "day", cost)
    return _to_png(base64.b64decode(data["result"]["image"]), width, height)
