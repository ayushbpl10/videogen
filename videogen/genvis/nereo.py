"""Nereo cloud image generation (Z-Image / FLUX 3 Klein). Fast failover when Cloudflare quota is used up.

Uses NEREO_API_KEY. Default model is alibaba/z-image/text-to-image ($0.00455/image, ~2 seconds).
Guarded by NEREO_DAILY_BUDGET_USD (default 0.50 USD / ~110 images) tracked in genvis_usage.json to prevent runaway spend.
"""
from __future__ import annotations

import logging
import os
import time
from pathlib import Path

import requests

from . import ProviderExhausted, usage

log = logging.getLogger("videogen.genvis.nereo")
NAME = "nereo"
DEFAULT_MODEL = "alibaba/z-image/text-to-image"
BASE = "https://api.nereo.io/api/v1"
PRICE_PER_IMAGE = 0.00455  # USD for z-image


def configured() -> bool:
    return bool(os.getenv("NEREO_API_KEY"))


def budget_usd() -> float:
    return float(os.getenv("NEREO_DAILY_BUDGET_USD", "0.50"))


def spent_today() -> float:
    return usage.get(NAME, "day")


def generate(prompt: str, width: int = 768, height: int = 1152) -> bytes:
    """Generate one image synchronously, polling status until complete (raises ProviderExhausted or RuntimeError)."""
    if not configured():
        raise ProviderExhausted(NAME, "NEREO_API_KEY not set")
    spent = spent_today()
    cap = budget_usd()
    if spent >= cap:
        raise ProviderExhausted(NAME, f"daily budget limit reached (${spent:.2f}/${cap:.2f} USD)")

    ar = "9:16" if height > width * 1.2 else ("16:9" if width > height * 1.2 else "1:1")
    model = os.getenv("NEREO_IMAGE_MODEL", DEFAULT_MODEL)
    headers = {"Authorization": f"Bearer {os.environ['NEREO_API_KEY']}", "Content-Type": "application/json"}
    body = {"prompt": prompt[:1000], "aspect_ratio": ar}

    r = requests.post(f"{BASE}/{model}", headers=headers, json=body, timeout=40)
    if r.status_code == 402 or "INSUFFICIENT" in r.text.upper():
        usage.mark_exhausted(NAME, "day")
        raise ProviderExhausted(NAME, "insufficient balance on Nereo account")
    if not r.ok:
        raise RuntimeError(f"Nereo HTTP {r.status_code}: {r.text[:200]}")

    job = r.json()
    status_url = job.get("status_url")
    if not status_url:
        raise RuntimeError("Nereo returned no status_url")

    start = time.time()
    while time.time() - start < 60:
        time.sleep(1.5)
        st_resp = requests.get(status_url, headers=headers, timeout=20)
        if not st_resp.ok:
            if st_resp.status_code in (401, 402, 403, 404):
                raise RuntimeError(f"Nereo status HTTP {st_resp.status_code}: {st_resp.text[:200]}")
            continue
        data = st_resp.json()
        st = data.get("status")
        if st == "completed":
            outputs = data.get("outputs") or []
            if not outputs or not outputs[0].get("url"):
                raise RuntimeError("Nereo completed but returned no output URL")
            img_resp = requests.get(outputs[0]["url"], timeout=30)
            if not img_resp.ok:
                raise RuntimeError(f"failed to download Nereo output image: HTTP {img_resp.status_code}")
            usage.add(NAME, "day", PRICE_PER_IMAGE)
            return img_resp.content
        if st == "failed":
            err = str(data.get("error") or "unknown error")
            if "INSUFFICIENT" in err.upper():
                usage.mark_exhausted(NAME, "day")
                raise ProviderExhausted(NAME, "insufficient balance on Nereo account")
            raise RuntimeError(f"Nereo generation failed: {err}")

    raise RuntimeError("Nereo generation timed out after 60s")
