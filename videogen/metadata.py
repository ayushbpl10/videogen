"""Title / description / hashtags for the uploads, written by the same free LLM that wrote the script."""
from __future__ import annotations

import json
import logging
import os
import re
import time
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
    title_options: list[str] = field(default_factory=list)

    def youtube_description(self) -> str:
        tags = " ".join(f"#{t}" for t in self.hashtags[:10])
        credit = "" if "Footage:" in self.description else "\n\nFootage: Pexels / Pixabay contributors."
        return f"{self.description}{credit}\n\n{tags}".strip()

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


def _models(primary: str, lite_first: bool) -> list[str]:
    lite = "gemini-flash-lite-latest"
    if os.getenv("LLM_PROVIDER", "gemini") != "gemini":
        return [primary]
    fb = os.getenv("LLM_FALLBACK_MODEL", lite)
    chain = [lite, primary] if lite_first else [primary, fb]
    return list(dict.fromkeys(m for m in chain if m and m.lower() != "none"))


def chat(prompt: str, temperature: float = 0.7, retries: int = 4, timeout: int = 180, light: bool = False) -> str:
    """One chat completion against the configured free LLM (Gemini OpenAI-compat or any OpenAI-compatible
    endpoint). Retries 429/5xx with exponential backoff, since free tiers are rate limited."""
    ep = _endpoint()
    if not ep:
        raise RuntimeError("No LLM configured (set LLM_PROVIDER + GOOGLE_API_KEY or LLM_BASE_URL)")
    base, primary, headers = ep
    last: Exception | None = None
    for model in _models(primary, light):
        for attempt in range(retries + 1):
            r = requests.post(f"{base}/chat/completions", headers=headers, timeout=timeout,
                              json={"model": model, "messages": [{"role": "user", "content": prompt}],
                                    "temperature": temperature})
            if r.status_code == 429 and "PerDay" in r.text:      # daily quota: waiting won't help, try next model
                last = RuntimeError(f"daily quota exhausted for {model}")
                break
            if r.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(min(10 * 2 ** attempt, 90))
                continue
            if r.ok:
                return r.json()["choices"][0]["message"]["content"]
            last = requests.HTTPError(f"{r.status_code} from {model}")
            break
    raise last or RuntimeError("chat failed")


def extract_json(text: str):
    m = re.search(r"(\{.*\}|\[.*\])", text, re.S)
    if not m:
        raise ValueError("no JSON in LLM reply")
    return json.loads(m.group(1))


def _with_link(meta: Metadata, job: Job) -> Metadata:
    if job.link:
        meta.description = f"{meta.description}\n\nFull video: {job.link}".strip()
    return meta


def generate_metadata(job: Job, score: dict) -> Metadata:
    fb = _with_link(fallback_metadata(job, score), job)
    if not _endpoint():
        return fb
    script = "\n".join(s["script_line"] for s in score.get("scenes", []))
    prompt = (
        "Write upload metadata for a short vertical video. Reply with JSON only: "
        '{"title": "<=60 chars for YouTube Shorts: put the hook in the title, curiosity-driven, never promise something the video does not deliver", '
        '"ig_hook": "first line of the Instagram caption, <=90 chars, different wording from the title, makes people want to watch", '
        '"description": "2-3 sentences, <=350 chars", "hashtags": ["6-10 relevant tags without #"]}\n\n'
        f"Topic: {job.topic}\nCategory: {job.category}\nNarration:\n{script}"
    )
    try:
        data = extract_json(chat(prompt, light=True))
        return _with_link(Metadata(
            title=str(data["title"]).strip()[:95] or fb.title,
            ig_hook=str(data.get("ig_hook", "")).strip()[:150],
            description=str(data["description"]).strip()[:1000] or fb.description.split("\n\nFull video:")[0],
            hashtags=_clean_tags(["shorts", "reels", *data.get("hashtags", []), *job.hashtags]),
        ), job)
    except Exception as e:  # metadata must never block an upload
        log.warning("LLM metadata failed (%s); using fallback", e)
        return fb
