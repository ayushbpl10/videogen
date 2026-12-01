"""Source gathering for long-form: the channel owner's context first, then Wikipedia (free, no key)."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

import requests

from ..topics import Job

log = logging.getLogger("videogen.longform.research")
UA = {"User-Agent": "videogen/0.1 (+https://github.com/ayushbpl10/videogen)"}
API = "https://en.wikipedia.org/w/api.php"


@dataclass
class Sources:
    text: str = ""
    credits: list[tuple[str, str]] = field(default_factory=list)


def wikipedia(topic: str, articles: int = 2, max_chars: int = 9000) -> Sources:
    out = Sources()
    try:
        r = requests.get(API, headers=UA, timeout=30, params={
            "action": "query", "list": "search", "srsearch": topic, "format": "json", "srlimit": articles})
        r.raise_for_status()
        titles = [h["title"] for h in r.json()["query"]["search"]]
        for t in titles:
            r = requests.get(API, headers=UA, timeout=30, params={
                "action": "query", "prop": "extracts", "explaintext": 1, "exlimit": 1, "titles": t, "format": "json"})
            r.raise_for_status()
            page = next(iter(r.json()["query"]["pages"].values()))
            text = (page.get("extract") or "").strip()
            if text:
                out.text += f"\n\n# {t} (Wikipedia)\n{text[:max_chars]}"
                out.credits.append((t, "https://en.wikipedia.org/wiki/" + t.replace(" ", "_")))
    except Exception as e:
        log.warning("Wikipedia lookup failed: %s", e)
    return out


def gather(job: Job) -> Sources:
    src = wikipedia(job.topic)
    if job.context:
        src.text = f"# Channel owner context\n{job.context}\n" + src.text
    if not src.text.strip():
        log.warning("no sources found for %r; script will rely on model knowledge and skip number checks", job.topic)
    return src
