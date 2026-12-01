"""Title / description / hashtags for the uploads, written by the same free LLM that wrote the script."""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field

import requests

from .topics import Job

log = logging.getLogger("videogen.metadata")
GEMINI_OPENAI_URL = "https://generativelanguage.googleapis.com/v1beta/openai"


@dataclass
class Metadata:
    title: str
    description: str
    hashtags: list[str] = field(default_factory=list)
    ig_hook: str = ""

    def youtube_description(self) -> str:
        tags = " ".join(f"#{t}" for t in self.hashtags[:10])
        return f"{self.description}\n\n{tags}".strip()

    def instagram_caption(self) -> str:
        tags = " ".join(f"#{t}" for t in self.hashtags[:8])
        return f"{self.ig_hook or self.title}\n\n{self.description}\n\n{tags}".strip()[:2200]


def _clean_tags(tags: list[str]) -> list[str]:
    out, seen = [], set()
    for t in tags:
        t = re.sub(r"[^\w]", "", str(t))
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out


def fallback_metadata(job: Job, score: dict) -> Metadata:
    script = " ".join(s["script_line"] for s in score.get("scenes", []))
    return Metadata(
        title=job.topic[:95],
        description=script[:400],
        hashtags=_clean_tags(["shorts", "reels", job.category, *job.hashtags]),
    )


def _endpoint() -> tuple[str, str, dict[str, str]] | None:
    provider = os.getenv("LLM_PROVIDER", "gemini")
    if provider == "gemini" and os.getenv("GOOGLE_API_KEY"):
        return (GEMINI_OPENAI_URL, os.getenv("LLM_MODEL", "gemini-2.5-flash"),
                {"Authorization": f"Bearer {os.environ['GOOGLE_API_KEY']}"})
    if provider == "openai-compatible" and os.getenv("LLM_BASE_URL"):
        headers = {"Authorization": f"Bearer {os.environ['OPENREELS_LLM_API_KEY']}"} if os.getenv("OPENREELS_LLM_API_KEY") else {}
        return os.environ["LLM_BASE_URL"].rstrip("/"), os.getenv("LLM_MODEL", ""), headers
    return None


def generate_metadata(job: Job, score: dict) -> Metadata:
    fb = fallback_metadata(job, score)
    ep = _endpoint()
    if not ep:
        return fb
    base, model, headers = ep
    script = "\n".join(s["script_line"] for s in score.get("scenes", []))
    prompt = (
        "Write upload metadata for a short vertical video. Reply with JSON only: "
        '{"title": "<=60 chars for YouTube Shorts: put the hook in the title, curiosity-driven, never promise something the video does not deliver", '
        '"ig_hook": "first line of the Instagram caption, <=90 chars, different wording from the title, makes people want to watch", '
        '"description": "2-3 sentences, <=350 chars", "hashtags": ["6-10 relevant tags without #"]}\n\n'
        f"Topic: {job.topic}\nCategory: {job.category}\nNarration:\n{script}"
    )
    try:
        r = requests.post(
            f"{base}/chat/completions",
            headers=headers,
            json={"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.7},
            timeout=90,
        )
        r.raise_for_status()
        text = r.json()["choices"][0]["message"]["content"]
        data = json.loads(re.search(r"\{.*\}", text, re.S).group(0))
        return Metadata(
            title=str(data["title"]).strip()[:95] or fb.title,
            ig_hook=str(data.get("ig_hook", "")).strip()[:150],
            description=str(data["description"]).strip()[:1000] or fb.description,
            hashtags=_clean_tags(["shorts", "reels", *data.get("hashtags", []), *job.hashtags]),
        )
    except Exception as e:  # metadata must never block an upload
        log.warning("LLM metadata failed (%s); using fallback", e)
        return fb
