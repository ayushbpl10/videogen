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


IG_ONLY_TAGS = frozenset({
    "reels", "reel", "igreels", "instareels", "instagram", "instagramreels",
    "reelsinstagram", "reelsindia", "explorepage", "explore",
})
SHORTS_ONLY_TAGS = frozenset({"shorts", "short", "ytshorts", "youtubeshorts", "youtubeshort"})
YT_DESCRIPTION_MAX_BYTES = 5000
YT_TAGS_MAX_CHARS = 480
YT_TAGS_MAX_COUNT = 30
YT_CTA = {
    "en": "Share this story with someone who would enjoy it, and subscribe for daily stories and wisdom. What lesson stood out to you? Let us know in the comments.",
    "hi": "अगर यह कथा आपको पसंद आई हो तो अपनों के साथ शेयर करें और रोज़ाना ऐसी ही प्रेरक कहानियों के लिए सब्सक्राइब करें। आपको इस कथा से क्या सीख मिली? कमेंट में बताएं।",
}
YT_KIDS_CTA = {
    "en": "Subscribe for more gentle moral stories and cartoons to enjoy with your family.",
    "hi": "परिवार और बच्चों के साथ देखने के लिए ऐसी ही प्यारी और शिक्षाप्रद कहानियों के लिए सब्सक्राइब करें।",
}


def _truncate_text(text: str, max_chars: int) -> str:
    text = " ".join(text.split()).strip()
    if len(text) <= max_chars:
        return text
    chunk = text[:max_chars]
    return f"{chunk.rsplit(' ', 1)[0].rstrip(',;:-')}..." if " " in chunk else chunk


def _fit_utf8(body: str, footer: str, limit: int = YT_DESCRIPTION_MAX_BYTES) -> str:
    full = f"{body}\n\n{footer}".strip() if footer else body.strip()
    if len(full.encode("utf-8")) <= limit:
        return full
    sep = "\n\n" if footer else ""
    budget = limit - len((sep + footer).encode("utf-8"))
    if budget <= 0:
        return footer.encode("utf-8")[:limit].decode("utf-8", errors="ignore").strip()
    trimmed = body.encode("utf-8")[:budget].decode("utf-8", errors="ignore").rstrip()
    return f"{trimmed}{sep}{footer}".strip()


def _clean_tags(tags: list[str]) -> list[str]:
    out, seen = [], set()
    for t in tags:
        t = re.sub(r"[^\w\u0900-\u0963\u0966-\u097f]", "", characters.proofread_devanagari(str(t)))
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out


def _clean_keywords(tags: list[str]) -> list[str]:
    out, seen = [], set()
    for t in tags:
        s = re.sub(r"[#<>]+", " ", characters.proofread_devanagari(str(t)))
        s = " ".join(s.split()).strip()
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
    return out


def _parse_tag_list(raw) -> list[str]:
    if isinstance(raw, str):
        return [x.strip() for x in re.split(r"[\s,]+", raw) if x.strip()]
    return [str(x).strip() for x in raw if str(x).strip()] if isinstance(raw, list) else []


def _parse_keyword_list(raw) -> list[str]:
    if isinstance(raw, str):
        return [x.strip() for x in raw.split(",") if x.strip()]
    return [str(x).strip() for x in raw if str(x).strip()] if isinstance(raw, list) else []


@dataclass
class Metadata:
    title: str
    description: str
    hashtags: list[str] = field(default_factory=list)
    ig_hook: str = ""
    title_options: list[str] = field(default_factory=list)
    language: str = "en"
    kind: str = "main"
    youtube_tags: list[str] = field(default_factory=list)

    def youtube_hashtags(self, shorts: bool = True, limit: int = 10) -> list[str]:
        skip = set(IG_ONLY_TAGS)
        if not shorts:
            skip |= SHORTS_ONLY_TAGS
        cleaned = [t for t in _clean_tags(self.hashtags) if t.lower() not in skip]
        if shorts:
            has_shorts_in_desc = "#shorts" in self.description.lower()
            rest = [t for t in cleaned if t.lower() != "shorts"]
            return (rest if has_shorts_in_desc else ["Shorts", *rest])[:limit]
        return cleaned[:limit]

    def youtube_api_tags(self, shorts: bool = True) -> list[str]:
        skip = set(IG_ONLY_TAGS)
        if not shorts:
            skip |= SHORTS_ONLY_TAGS
        raw = [*self.youtube_tags, *(["Shorts"] if shorts else []), *self.hashtags]
        out: list[str] = []
        used = 0
        for tag in _clean_keywords(raw):
            if tag.lower() in skip:
                continue
            cost = len(tag) + (2 if " " in tag else 0) + (1 if out else 0)
            if used + cost > YT_TAGS_MAX_CHARS or len(out) >= YT_TAGS_MAX_COUNT:
                break
            out.append(tag)
            used += cost
        return out

    def youtube_description(self, shorts: bool = True) -> str:
        tags = " ".join(f"#{t}" for t in self.youtube_hashtags(shorts=shorts))
        desc = self.description.strip()
        parts = [desc] if desc else []
        low = desc.lower()
        if "subscribe" not in low and "सब्सक्राइब" not in desc:
            cta_table = YT_KIDS_CTA if self.kind == "cartoon" else YT_CTA
            parts.append(cta_table.get(self.language, cta_table["en"]))
        if "Footage:" not in desc and self.kind != "cartoon":
            parts.append("Footage: Pexels / Pixabay contributors.")
        note = disclaimer.text(self.language, kids=self.kind == "cartoon")
        if note:
            parts.append(note)
        return _fit_utf8("\n\n".join(parts), tags)

    def instagram_caption(self, youtube_url: str = "") -> str:
        raw = [t for t in _clean_tags(self.hashtags) if t.lower() not in SHORTS_ONLY_TAGS]
        tags_list = _clean_tags([*raw[:7], "reels"]) if raw else ["reels"]
        tags = " ".join(f"#{t}" for t in tags_list[:8])
        note = disclaimer.text(self.language, short=True, kids=self.kind == "cartoon")
        yt_line = ""
        if youtube_url and youtube_url not in self.description:
            label = "यूट्यूब पर देखें" if self.language == "hi" else "Watch on YouTube"
            yt_line = f"{label}: {youtube_url}"
        parts = [self.ig_hook or self.title, self.description, yt_line, note, tags]
        body = "\n\n".join(p.strip() for p in parts if p and p.strip()).replace("\n\n\n\n", "\n\n").strip()
        return body[:2200]


LANG_NOTE = {
    "hi": (
        "Write the title, ig_hook and description in crisp, natural Hindi (Devanagari). "
        "Put the deity/character name in Hindi in the title for search (e.g., हनुमान जी, माँ दुर्गा, श्रीकृष्ण, महादेव). "
        "Include one faithful scripture/folklore reference line inside the description in Hindi "
        "(e.g., 'संदर्भ: वाल्मीकि रामायण, सुंदरकांड' or 'संदर्भ: दुर्गा सप्तशती, मार्कंडेय पुराण' or 'संदर्भ: लोक परंपरा / रामचरितमानस') "
        "using ONLY references present in the source context or narration — never invent verse numbers. "
        "End the description with one concise English summary sentence containing key English search terms (character/epic/scripture names). "
        "Hashtags: a mix of Hindi (Devanagari) and English tags. youtube_tags: a mix of Hindi and English search phrases "
        "(include deity + story + scripture terms).\n"
    ),
    "en": (
        "If the source context names a scripture or folklore tradition (e.g., Valmiki Ramayana, Sundara Kanda; "
        "Devi Mahatmya / Markandeya Purana; Bhagavata Purana), include one faithful reference sentence using ONLY "
        "the reference present in the source context or narration — never invent verse numbers.\n"
    ),
}


KIDS_NOTE = ("This is a cartoon for young children: a warm, playful, child-friendly title (no clickbait, no scary words) and a "
             "description that clearly states the moral of the story for parents and kids. Hashtags and youtube_tags include "
             "kids/moral-story words. Do not ask viewers to comment.\n")


_SCRIPTURE_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(r"\b(?:Valmiki(?:'s)?\s+Ramayana|Ramayana(?:\s+tradition)?|Ramcharitmanas|Hanuman\s+Chalisa|Krittivasi\s+Ramayana)\b[^.;]*", re.I),
    re.compile(r"\b(?:Bala|Ayodhya|Aranya|Kishkindha|Sundara|Yuddha|Uttara)\s+Kanda(?:\s+and\s+(?:Bala|Ayodhya|Aranya|Kishkindha|Sundara|Yuddha|Uttara)\s+Kanda)?\b", re.I),
    re.compile(r"\b(?:Adi|Sabha|Vana|Virata|Udyoga|Bhishma|Drona|Karna|Shalya|Sauptika|Shanti|Mahaprasthanika|Svargarohana)\s+Parva(?:\s+and\s+\w+\s+Parva)?\b", re.I),
    re.compile(r"\b(?:Bhagavad\s+Gita(?:\s*\([^)]+\))?|Devi\s+Mahatmya(?:\s*/\s*Durga\s+Saptashati)?|Durga\s+Saptashati|Devi\s+Bhagavata(?:\s+Purana)?)\b[^.;]*", re.I),
    re.compile(r"\b(?:Markandeya|Shiva|Vishnu|Bhagavata|Skanda|Padma|Vamana|Matsya|Linga|Brahmanda|Vayu|Garuda|Thiruvilaiyadal)\s+Purana\b[^.;]*", re.I),
    re.compile(r"\b(?:Katha|Kena|Mundaka)\s+Upanishad\b", re.I),
    re.compile(r"\b(?:Panchatantra|Hitopadesha|Jataka\s+tale|Kumarasambhava)\b", re.I),
    re.compile(r"\b(?:Popular\s+tradition|Regional\s*/\s*folk|Folk\s+tradition|Bhakti\s+tradition|Akbar\s+and\s+Birbal\s+tale)[^.;]*", re.I),
)


def extract_scripture_ref(context: str, topic: str = "") -> str:
    """Pull canonical scripture/folklore reference(s) mentioned in `context` (never fabricates verse numbers)."""
    text = (context or "").strip()
    if not text:
        return ""
    found: list[str] = []
    seen: set[str] = set()
    for pat in _SCRIPTURE_PATTERNS:
        for m in pat.finditer(text):
            val = " ".join(m.group(0).split()).strip(" ,.;:-")
            if len(val) > 90:
                val = val[:90].rsplit(" ", 1)[0].rstrip(" ,.;:-")
            key = val.lower()
            if val and key not in seen:
                seen.add(key)
                found.append(val)
    return "; ".join(found[:2])


def fallback_metadata(job: Job, score: dict) -> Metadata:
    script = " ".join(s["script_line"] for s in score.get("scenes", []))
    first = (score.get("scenes") or [{}])[0].get("script_line", "")
    is_dev = any("\u0900" <= ch <= "\u097f" for ch in first)
    raw_title = (first if (job.language == "hi" and is_dev and first) else job.topic)[:95]
    title = characters.proofread_devanagari(raw_title)
    summary = _truncate_text(characters.proofread_devanagari(script), 400)
    ref = extract_scripture_ref(job.context, job.topic)
    if ref:
        label = "संदर्भ" if job.language == "hi" else "Reference"
        summary = f"{summary}\n\n{label}: {ref}".strip()
    return Metadata(
        title=title,
        language=job.language,
        kind=job.kind,
        description=summary,
        hashtags=_clean_tags([*job.hashtags[:3], job.category, *job.hashtags[3:]]),
        youtube_tags=_clean_keywords([job.topic, job.category, *([ref] if ref else []), *job.hashtags]),
    )


OPENROUTER_URL = "https://openrouter.ai/api/v1"
OPENROUTER_MODEL = "nvidia/nemotron-3-ultra-550b-a55b:free"
OPENROUTER_FALLBACK_MODEL = "openrouter/free"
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
        or_models = list(dict.fromkeys([os.getenv("OPENROUTER_MODEL", OPENROUTER_MODEL), OPENROUTER_FALLBACK_MODEL]))
        or_headers = {**_auth(os.environ["OPENROUTER_API_KEY"]), "X-Title": "videogen"}
        out += [("openrouter", OPENROUTER_URL, m, or_headers) for m in or_models if m]
    if os.getenv("LLM_PROVIDER") == "openai-compatible" and os.getenv("LLM_BASE_URL"):
        key = os.getenv("OPENREELS_LLM_API_KEY")
        out.append(("custom", os.environ["LLM_BASE_URL"].rstrip("/"), os.getenv("LLM_MODEL", ""), _auth(key) if key else {}))
    return out


def _endpoint() -> bool:
    return bool(backends())


_EXHAUSTED_BACKENDS: dict[tuple[str, str], float] = {}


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
    now = time.time()
    for name, base, model, headers in chain:
        if now < _EXHAUSTED_BACKENDS.get((name, model), 0):
            continue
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
            if r.status_code == 413 or r.status_code == 404 or (r.status_code == 429 and _daily_quota(r.text)):
                if r.status_code in (404, 429):
                    _EXHAUSTED_BACKENDS[(name, model)] = now + 3600
                last = RuntimeError(f"{name}/{model}: quota, model missing, or request size exceeded ({r.status_code})")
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
    ref = extract_scripture_ref(job.context, job.topic)
    ctx_block = f"\nSource context:\n{job.context[:600]}" if job.context else ""
    ref_block = f"\nScripture/folklore reference: {ref}" if ref else ""
    prompt = (
        "Write high-CTR, SEO-friendly upload metadata for a short vertical video. Reply with JSON only: "
        '{"title": "<=60 chars for YouTube Shorts: strong emotional/curiosity hook with the main character/deity keyword, truthful and respectful, never promise something the video does not deliver", '
        '"ig_hook": "first line of the Instagram caption, <=90 chars, punchy curiosity wording distinct from the title, makes viewers stop scrolling", '
        '"description": "3-5 crisp sentences (280-650 chars): start with a strong keyword-rich hook line for search, summarize the story and key turning point, include an explicit faithful scripture/folklore reference (only if given in Source context/narration — never fabricate verse numbers), and end with the life lesson/moral. No hashtags, links, or disclaimers", '
        '"hashtags": ["8-10 high-reach relevant single-word tags without # (mix of broad niche, deity/epic/scripture, and topic/character tags; omit reels/shorts)"], '
        '"youtube_tags": ["6-10 searchable YouTube keyword phrases, 2-4 words each, no #"]}\n\n'
        f"{LANG_NOTE.get(job.language, '')}{KIDS_NOTE if job.kind == 'cartoon' else ''}"
        f"Topic: {job.topic}\nCategory: {job.category}{ref_block}{ctx_block}\nNarration:\n{script}"
    )
    try:
        data = extract_json(chat(prompt, light=True))
        raw_tags = _parse_tag_list(data.get("hashtags", []))
        raw_keywords = _parse_keyword_list(data.get("youtube_tags", []))
        meta = _with_link(Metadata(
            title=str(data["title"]).strip()[:95] or fb.title,
            ig_hook=str(data.get("ig_hook", "")).strip()[:150],
            description=str(data["description"]).strip()[:1200] or fb.description.split("\n\nFull video:")[0],
            hashtags=_clean_tags([*job.hashtags[:3], *raw_tags, *job.hashtags[3:]]),
            youtube_tags=_clean_keywords([*raw_keywords, job.topic, job.category, *([ref] if ref else []), *job.hashtags]),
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


_PRESERVED_PREFIXES = ("full video:", "voice:", "संदर्भ:", "reference:")


def _extract_preserved_sections(text: str) -> list[str]:
    """Keep Full video link, Voice credit, Chapters and Sources blocks when rewriting an old description."""
    blocks = [b.strip() for b in text.split("\n\n") if b.strip()]
    keep = []
    for b in blocks:
        low = b.lower()
        if low.startswith(_PRESERVED_PREFIXES) or low.startswith(("chapters:", "sources:")):
            keep.append(b)
    return keep


def _strip_generated_footer(text: str) -> str:
    """Remove auto-appended CTA, footage credit, disclaimer and hashtag lines so re-running enhance is idempotent."""
    known_ctas = {v.strip().lower() for v in (*YT_CTA.values(), *YT_KIDS_CTA.values())}
    kept = []
    for block in text.split("\n\n"):
        b = block.strip()
        if not b:
            continue
        low = b.lower()
        if low in known_ctas or low.startswith(("disclaimer:", "अस्वीकरण:", "footage: pexels")):
            continue
        if all(tok.startswith("#") for tok in b.split()):
            continue
        kept.append(b)
    return "\n\n".join(kept).strip()


def _preserve_title_attribution(new_title: str, old_title: str) -> str:
    if "elevenlabs.io" in old_title.lower() and "elevenlabs.io" not in new_title.lower():
        from . import elevenlabs_tts

        return elevenlabs_tts.attribute(new_title)
    return new_title


def enhance_metadata(meta: Metadata, topic: str = "", shorts: bool = True, context: str = "") -> Metadata:
    """Upgrade an existing video's title, description, hashtags and YouTube search tags for better reach.
    Preserves Full video links, Chapters, Sources, scripture references and ElevenLabs attribution; safe to run repeatedly."""
    clean_desc = _strip_generated_footer(meta.description)
    preserved = _extract_preserved_sections(clean_desc)
    base_desc = "\n\n".join(b.strip() for b in clean_desc.split("\n\n") if b.strip() and b.strip() not in preserved).strip()
    old_title = meta.title.strip()
    ref = extract_scripture_ref(context or base_desc, topic or old_title)
    merged_tags = _clean_tags([t for t in meta.hashtags if t.lower() not in (IG_ONLY_TAGS | SHORTS_ONLY_TAGS)])
    merged_keywords = _clean_keywords([*meta.youtube_tags, *([topic] if topic else []), *([ref] if ref else []), *merged_tags])
    out = Metadata(
        title=characters.proofread_devanagari(old_title or topic)[:95],
        description=characters.proofread_devanagari(clean_desc),
        hashtags=merged_tags,
        ig_hook=characters.proofread_devanagari(meta.ig_hook),
        title_options=list(meta.title_options),
        language=meta.language,
        kind=meta.kind,
        youtube_tags=merged_keywords,
    )
    if not _endpoint():
        return out
    fmt_label = "short vertical YouTube Short" if shorts else "long-form YouTube video"
    title_limit = 60 if shorts else 65
    ref_line = f"\nScripture/folklore reference: {ref}" if ref else ""
    prompt = (
        f"Rewrite and improve the YouTube metadata for this existing {fmt_label} so it gets better search discovery and CTR. "
        "Keep every claim faithful to the existing title/description and never invent verse numbers. Reply with JSON only: "
        f'{{"title": "<={title_limit} chars, compelling and curiosity-driven with main deity/character keyword, respectful and accurate", '
        '"description": "3-5 crisp sentences (280-650 chars): keyword-rich opening hook, clear summary, faithful scripture/folklore reference if known, and takeaway/lesson. No hashtags, links, or disclaimers", '
        '"hashtags": ["8-10 high-reach relevant single-word tags without # (omit reels/shorts)"], '
        '"youtube_tags": ["6-10 searchable YouTube keyword phrases, 2-4 words each, no #"]}\n\n'
        f"{LANG_NOTE.get(meta.language, '')}{KIDS_NOTE if meta.kind == 'cartoon' else ''}"
        f"Topic: {topic or old_title}{ref_line}\nExisting title: {old_title}\nExisting description:\n{base_desc or clean_desc}"
    )
    try:
        data = extract_json(chat(prompt, light=True))
        new_title = characters.proofread_devanagari(str(data.get("title", "")).strip()[:95]) or out.title
        out.title = _preserve_title_attribution(new_title, old_title)
        new_desc = characters.proofread_devanagari(str(data.get("description", "")).strip()[:1200]) or base_desc
        parts = [new_desc] if new_desc else []
        for b in preserved:
            if b.lower() not in new_desc.lower():
                parts.append(b)
        out.description = "\n\n".join(parts).strip()
        raw_tags = _parse_tag_list(data.get("hashtags", []))
        raw_keywords = _parse_keyword_list(data.get("youtube_tags", []))
        out.hashtags = _clean_tags([*raw_tags, *merged_tags])
        out.youtube_tags = _clean_keywords([*raw_keywords, *merged_keywords])
    except Exception as e:
        log.warning("LLM metadata enhancement failed for %r (%s); keeping cleaned metadata", old_title, e)
    return out
