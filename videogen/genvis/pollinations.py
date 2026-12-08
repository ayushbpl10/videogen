"""Pollinations free cloud image generation (FLUX / Turbo).

Fast (3-5s), completely free, and requires no API key.
Serves as an immediate cloud failover when Cloudflare's daily free neuron quota is used up,
ensuring videos always have rich, full-color AI illustrations and never fall back to blank cards.
"""
from __future__ import annotations

import logging
import os
import random
import urllib.parse
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from . import ProviderExhausted, usage

log = logging.getLogger("videogen.genvis.pollinations")
NAME = "pollinations"
BASE = "https://image.pollinations.ai/prompt"


def configured() -> bool:
    return os.getenv("POLLINATIONS_ENABLED", "true").lower() in ("1", "true", "yes")


def generate(prompt: str, width: int = 768, height: int = 1152) -> bytes:
    """Generate one image synchronously from Pollinations (raises ProviderExhausted or RuntimeError)."""
    if not configured():
        raise ProviderExhausted(NAME, "disabled via POLLINATIONS_ENABLED=false")
    if usage.is_exhausted(NAME, "day"):
        raise ProviderExhausted(NAME, "daily pollinations quota reached")

    model_pref = os.getenv("POLLINATIONS_MODEL", "turbo")
    models = [model_pref] if model_pref == "turbo" else [model_pref, "turbo"]
    seed = random.randint(1, 999999)
    safe_prompt = urllib.parse.quote(prompt[:1200], safe="")

    last_err: Exception | None = None
    saw_quota = False
    for model in models:
        url = f"{BASE}/{safe_prompt}?width={width}&height={height}&model={model}&nologo=true&seed={seed}"
        req = Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) videogen/1.0"})
        try:
            with urlopen(req, timeout=45) as r:
                if r.status != 200:
                    raise RuntimeError(f"Pollinations HTTP {r.status}")
                ctype = getattr(r, "headers", None)
                ctype_val = ctype.get("Content-Type") if ctype else ""
                if isinstance(ctype_val, str) and any(t in ctype_val.lower() for t in ("html", "text/", "json")):
                    raise RuntimeError(f"Pollinations returned non-image content ({ctype_val})")
                data = r.read()
                if len(data) < 2000:
                    raise RuntimeError("Pollinations returned an invalid or empty image")
                usage.add(NAME, "day", 1)
                return data
        except HTTPError as e:
            last_err = e
            if e.code in (402, 429, 503):
                saw_quota = True
                continue
            raise RuntimeError(f"Pollinations HTTP {e.code}: {e.reason}") from e
        except (ConnectionError, OSError) as e:
            last_err = e
            continue

    if saw_quota:
        usage.mark_exhausted(NAME, "day")
    raise ProviderExhausted(NAME, f"Pollinations unavailable ({last_err})")
