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


def accounts() -> list[tuple[str, str, str]]:
    """List of (name, account_id, api_token) tuples. Supports primary and secondary accounts (CLOUDFLARE_ACCOUNT_ID_2, etc.)."""
    out = []
    a1, t1 = os.getenv("CLOUDFLARE_ACCOUNT_ID"), os.getenv("CLOUDFLARE_API_TOKEN")
    if a1 and t1:
        out.append(("cloudflare", a1, t1))
    for i in range(2, 6):
        a, t = os.getenv(f"CLOUDFLARE_ACCOUNT_ID_{i}"), os.getenv(f"CLOUDFLARE_API_TOKEN_{i}")
        if a and t:
            out.append((f"cloudflare_{i}", a, t))
    return out


def configured() -> bool:
    return bool(accounts())


def neuron_cost(width: int, height: int, steps: int) -> float:
    """Published FLUX.1 schnell price: 4.80 neurons per 512x512 tile plus 9.60 per tile per step."""
    tiles = math.ceil(width / TILE) * math.ceil(height / TILE)
    return tiles * (4.8 + 9.6 * steps)


def daily_budget() -> float:
    """Self-imposed ceiling below Cloudflare's 10,000 so other uses of the account keep some headroom."""
    return float(os.getenv("CF_DAILY_NEURONS", "9000"))


def remaining() -> float:
    if not configured():
        return 0.0
    return sum(
        max(daily_budget() - usage.get(name, "day"), 0.0)
        for name, _, _ in accounts()
        if not usage.is_exhausted(name, "day")
    )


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


def _post_account(acct: str, token: str, prompt: str, steps: int, width: int | None, height: int | None) -> requests.Response:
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


def _post(prompt: str, steps: int, width: int | None, height: int | None) -> requests.Response:
    accts = accounts()
    acct, token = (accts[0][1], accts[0][2]) if accts else (os.environ["CLOUDFLARE_ACCOUNT_ID"], os.environ["CLOUDFLARE_API_TOKEN"])
    return _post_account(acct, token, prompt, steps, width, height)


def _is_quota_error(r: requests.Response) -> bool:
    text = r.text.lower()
    return r.status_code == 429 or '"code":4006' in text.replace(" ", "") or "daily free allocation" in text


def generate(prompt: str, width: int = 1024, height: int = 1024, steps: int = 4) -> bytes:
    """One image as PNG bytes. Rotates through configured accounts when an account reaches its daily quota."""
    if not configured():
        raise ProviderExhausted(NAME, "not configured")
    cost = neuron_cost(width, height, steps)
    if remaining() < cost:
        raise ProviderExhausted(NAME, f"daily budget used ({usage.get(NAME, 'day'):.0f}/{daily_budget():.0f} neurons)")
    last_err: Exception | None = None
    for name, acct, token in accounts():
        if usage.is_exhausted(name, "day") or (daily_budget() - usage.get(name, "day") < cost):
            continue
        req_cost = cost
        r = _post_account(acct, token, prompt, steps, width, height)
        if r.status_code == 400:       # model rejected custom dimensions: fall back to its default size and crop
            r = _post_account(acct, token, prompt, steps, None, None)
            req_cost = neuron_cost(1024, 1024, steps)
        if _is_quota_error(r):
            usage.mark_exhausted(name, "day")
            last_err = ProviderExhausted(name, f"Cloudflare ({name}) reports daily free allocation is used up")
            continue
        if not r.ok:
            raise RuntimeError(f"Cloudflare Workers AI HTTP {r.status_code}: {r.text[:200]}")
        data = r.json()
        if not data.get("success", True) or "image" not in (data.get("result") or {}):
            raise RuntimeError(f"Cloudflare Workers AI error: {str(data.get('errors'))[:200]}")
        cf_header = str(r.headers.get("cf-ai-neurons", "")).strip()
        if cf_header and cf_header.replace(".", "", 1).isdigit():
            req_cost = float(cf_header)
        usage.add(name, "day", req_cost)
        return _to_png(base64.b64decode(data["result"]["image"]), width, height)

    if remaining() <= 0:
        usage.mark_exhausted(NAME, "day")
    raise ProviderExhausted(NAME, f"All Cloudflare accounts exhausted for today ({last_err or 'budget reached'})")
