"""Title / description / hashtags for the uploads, written by the same free LLM that wrote the script."""
from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass, field

import requests

from . import characters, disclaimer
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
    language: str = "en"
    kind: str = "main"

    def youtube_description(self) -> str:
        tags = " ".join(f"#{t}" for t in self.hashtags[:10])
        credit = "" if "Footage:" in self.description or self.kind == "cartoon" else "\n\nFootage: Pexels / Pixabay contributors."
        note = disclaimer.text(self.language, kids=self.kind == "cartoon")
        return f"{self.description}{credit}\n\n{note}\n\n{tags}".replace("\n\n\n\n", "\n\n").strip()

    def instagram_caption(self) -> str:
        tags = " ".join(f"#{t}" for t in self.hashtags[:8])
        note = disclaimer.text(self.language, short=True, kids=self.kind == "cartoon")
        body = f"{self.ig_hook or self.title}\n\n{self.description}\n\n{note}\n\n{tags}".replace("\n\n\n\n", "\n\n").strip()
        return body[:2200]


def _clean_tags(tags: list[str]) -> list[str]:
    out, seen = [], set()
    for t in tags:
        t = re.sub(r"[^\w\u0900-\u0963\u0966-\u097f]", "", str(t))
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out


LANG_NOTE = {"hi": ("Write the title, ig_hook and description in Hindi (Devanagari) and end the description with one English "
                    "summary sentence for search. Hashtags: a mix of Hindi (Devanagari) and English tags.\n")}


KIDS_NOTE = ("This is a cartoon for young children: a warm, playful, child-friendly title (no clickbait, no scary words) and a "
             "description that states the moral of the story. Hashtags include kids/stories words.\n")


def fallback_metadata(job: Job, score: dict) -> Metadata:
    script = " ".join(s["script_line"] for s in score.get("scenes", []))
    first = (score.get("scenes") or [{}])[0].get("script_line", "")
    is_dev = any("\u0900" <= ch <= "\u097f" for ch in first)
    raw_title = (first if (job.language == "hi" and is_dev and first) else job.topic)[:95]
    title = characters.proofread_devanagari(raw_title)
    return Metadata(
        title=title,
        language=job.language,
        kind=job.kind,
        description=characters.proofread_devanagari(script[:400]),
        hashtags=_clean_tags(["shorts", "reels", job.category, *job.hashtags]),
    )


OPENROUTER_URL = "https://openrouter.ai/api/v1"
OPENROUTER_MODEL = "nvidia/nemotron-3-ultra-550b-a55b:free"
GROQ_URL = "https://api.groq.com/openai/v1"
GROQ_MODEL = "openai/gpt-oss-120b"
LITE = "gemini-flash-lite-latest"


def _auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _gemini_models(light_first: bool) -> list[str]:
    primary = os.getenv("LLM_MODEL") or LITE
    full = "gemini-2.5-flash" if primary == LITE else primary
    fb = os.getenv("LLM_FALLBACK_MODEL", full if primary == LITE else LITE)
    chain = [LITE, full] if light_first else [primary, fb]
    return list(dict.fromkeys(m for m in chain if m and m.lower() != "none"))


def backends(light: bool = False) -> list[tuple[str, str, str, dict[str, str]]]:
    """Ordered (name, base_url, model, headers) candidates for our own LLM calls (scripts, titles, fact-checks).
    TEXT_LLM_PROVIDER=auto (default) prefers Groq when GROQ_API_KEY is set, then Gemini, then a custom endpoint."""
    pref = os.getenv("TEXT_LLM_PROVIDER", "auto").lower()
    out: list[tuple[str, str, str, dict[str, str]]] = []
    if os.getenv("GROQ_API_KEY") and pref in ("auto", "groq"):
        out.append(("groq", GROQ_URL, os.getenv("GROQ_MODEL", GROQ_MODEL), _auth(os.environ["GROQ_API_KEY"])))
    if os.getenv("GOOGLE_API_KEY") and os.getenv("LLM_PROVIDER", "gemini") == "gemini" and pref in ("auto", "groq", "gemini"):
        light_first = light or bool(out)     # behind Groq, try the high-quota light model before the 20/day one
        out += [("gemini", GEMINI_OPENAI_URL, m, _auth(os.environ["GOOGLE_API_KEY"])) for m in _gemini_models(light_first)]
    if os.getenv("OPENROUTER_API_KEY") and pref in ("auto", "openrouter"):     # free-model router: the last free safety net
        out.append(("openrouter", OPENROUTER_URL, os.getenv("OPENROUTER_MODEL", OPENROUTER_MODEL),
                    {**_auth(os.environ["OPENROUTER_API_KEY"]), "X-Title": "videogen"}))
    if os.getenv("LLM_PROVIDER") == "openai-compatible" and os.getenv("LLM_BASE_URL"):
        key = os.getenv("OPENREELS_LLM_API_KEY")
        out.append(("custom", os.environ["LLM_BASE_URL"].rstrip("/"), os.getenv("LLM_MODEL", ""), _auth(key) if key else {}))
    return out


def _endpoint() -> bool:
    return bool(backends())


def _daily_quota(text: str) -> bool:
    return any(x in text for x in ("PerDay", "per day", "per-day", "(TPD)", "(RPD)"))


def chat(prompt: str, temperature: float = 0.7, retries: int = 4, timeout: int = 180, light: bool = False,
         reasoning: str = "low", max_tokens: int | None = None) -> str:
    """One chat completion across the configured backends (Groq -> Gemini -> OpenRouter -> custom). Waits out per-minute 429s
    using Retry-After, skips to the next backend on daily-quota / oversized-request errors."""
    chain = backends(light)
    if not chain:
        raise RuntimeError("No LLM configured (set GROQ_API_KEY or GOOGLE_API_KEY, or LLM_BASE_URL)")
    last: Exception | None = None
    for name, base, model, headers in chain:
        body: dict = {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": temperature}
        if name == "groq":     # TPM (8k on the free tier) counts max_tokens, so size it to the prompt
            body["max_tokens"] = max_tokens or max(800, min(4000, 7500 - len(prompt) // 3))
            if "json" in prompt.lower():           # Groq rejects JSON mode for prompts that never mention JSON
                body["response_format"] = {"type": "json_object"}
            if "gpt-oss" in model:
                body["reasoning_effort"] = reasoning
        elif max_tokens:
            body["max_tokens"] = max_tokens
        for attempt in range(retries + 1):
            try:
                r = requests.post(f"{base}/chat/completions", headers=headers, timeout=timeout, json=body)
            except (requests.RequestException, OSError) as e:
                last = e
                if attempt < retries:
                    time.sleep(min(2 * (attempt + 1), 10))
                    continue
                break
            if r.status_code == 413 or (r.status_code == 429 and _daily_quota(r.text)):
                last = RuntimeError(f"{name}/{model}: quota or request size exceeded")
                break
            if r.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                try:
                    wait = float(r.headers.get("retry-after", ""))
                except ValueError:
                    wait = min(10 * 2 ** attempt, 90)
                time.sleep(min(wait + 1, 90))
                continue
            if r.ok:
                try:
                    text = r.json()["choices"][0]["message"].get("content") or ""
                except (ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
                    last = RuntimeError(f"{name}/{model}: invalid reply ({e})")
                    break
                if text.strip():
                    return text
                last = RuntimeError(f"{name}/{model}: empty reply")
                break
            last = requests.HTTPError(f"{r.status_code} from {name}/{model}")
            break
        log.warning("LLM backend %s/%s failed (%s); trying next", name, model, last)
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
        f"{LANG_NOTE.get(job.language, '')}{KIDS_NOTE if job.kind == 'cartoon' else ''}Topic: {job.topic}\nCategory: {job.category}\nNarration:\n{script}"
    )
    try:
        data = extract_json(chat(prompt, light=True))
        raw_tags = data.get("hashtags", [])
        if isinstance(raw_tags, str):
            raw_tags = [x.strip() for x in re.split(r"[\s,]+", raw_tags) if x.strip()]
        elif not isinstance(raw_tags, list):
            raw_tags = []
        meta = _with_link(Metadata(
            title=str(data["title"]).strip()[:95] or fb.title,
            ig_hook=str(data.get("ig_hook", "")).strip()[:150],
            description=str(data["description"]).strip()[:1000] or fb.description.split("\n\nFull video:")[0],
            hashtags=_clean_tags(["shorts", "reels", *raw_tags, *job.hashtags]),
            language=job.language,
            kind=job.kind,
        ), job)
        meta.title = characters.proofread_devanagari(meta.title)
        meta.description = characters.proofread_devanagari(meta.description)
        if meta.ig_hook:
            meta.ig_hook = characters.proofread_devanagari(meta.ig_hook)
        return meta
    except Exception as e:  # metadata must never block an upload
        log.warning("LLM metadata failed (%s); using fallback", e)
        return fb
