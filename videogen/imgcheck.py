"""Does the picture show the story? A vision model scores every generated illustration against its narration line and the
characters' traditional looks. Weak images are regenerated with the reviewer's fix; images that stay unusable are dropped so
callers reuse a good neighbour or stock footage instead of publishing a picture that contradicts the narration.

Vision backends (free tiers): Gemini flash-lite first, then an OpenRouter free vision model. With none configured, or if they
all fail, images are accepted unchecked (the text safety gate is unaffected)."""
from __future__ import annotations

import base64
import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import requests

from . import characters, events
from . import metadata as md
from .genvis import ProviderExhausted

log = logging.getLogger("videogen.imgcheck")
OPENROUTER_VISION = "nvidia/nemotron-3.5-super-vl:free"
PROMPT = """You verify an illustration for a devotional video about the Hindu epics with theological and iconographical precision.
Narration: {narration}
Expected traditional look of the characters named: {looks}

STRICT HINDU ICONOGRAPHY RULES (CRITICAL - SCORE 0-2 IF VIOLATED):
1. YOUTHFULNESS & CLEAN-SHAVEN: Rama, Lakshmana, Krishna, Bharata, Arjuna, and divine avatars MUST be depicted as youthful, radiant, and strictly clean-shaven. Depicting Rama, Lakshmana, or Krishna as an elderly man, or with a beard or moustache, is an unacceptable theological distortion (score 0-1).
2. DEITY FEATURES: Rama must have luminous dark blue-green (shyamavarna) skin carrying a bow. Krishna must have dark blue complexion and peacock feather. Hanuman must be a divine vanara (monkey face, fur, tail), NEVER a normal human man.
3. ELDERS VS AVATARS: Ascetic sages (Valmiki, Vashistha, Agastya) or aged elders (Dasharatha, Bhishma, Shabari) can be elderly, but divine avatars (Rama, Lakshmana, Sita, Krishna) must NEVER be elderly or aged.

Rate 0-10 how well the image follows Hindu iconography and shows the narration: right characters (exact traditional appearance), right setting and action.
List concrete problems: e.g. "Rama depicted as elderly/bearded", "wrong skin tone", "Hanuman depicted as human", "distorted anatomy", "watermark", "disrespectful/indecent".
Reply with JSON only: {{"score": <0-10>, "problems": ["..."], "fix": "one sentence telling the image generator what to change"}}"""


@dataclass
class Check:
    score: int
    problems: list[str] = field(default_factory=list)
    fix: str = ""

    @property
    def ok(self) -> bool:
        return self.score >= min_score()


def enabled() -> bool:
    return os.getenv("IMAGE_CHECK", "true").lower() in ("1", "true", "yes") and bool(_backends())


def min_score() -> int:
    return int(os.getenv("IMAGE_MIN_SCORE", "7"))


def floor_score() -> int:
    return int(os.getenv("IMAGE_FLOOR_SCORE", "4"))


def rounds() -> int:
    return int(os.getenv("IMAGE_CHECK_ROUNDS", "1"))


def _backends() -> list[tuple[str, str, str, dict[str, str]]]:
    out = []
    if os.getenv("GOOGLE_API_KEY"):
        out.append(("gemini", md.GEMINI_OPENAI_URL, md.LITE, md._auth(os.environ["GOOGLE_API_KEY"])))
    if os.getenv("OPENROUTER_API_KEY"):
        out.append(("openrouter", md.OPENROUTER_URL, os.getenv("OPENROUTER_VISION_MODEL", OPENROUTER_VISION),
                    md._auth(os.environ["OPENROUTER_API_KEY"])))
    return out


def check(image: Path | bytes, narration: str, prompt: str = "") -> Check | None:
    """Score one image; None when no vision model could be reached."""
    data = image if isinstance(image, bytes) else Path(image).read_bytes()
    looks = characters.describe(characters.find(f"{narration} {prompt}")[:3]) or "none named"
    content = [{"type": "text", "text": PROMPT.format(narration=narration, looks=looks)},
               {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(data).decode()}}]
    for name, base, model, headers in _backends():
        try:
            r = requests.post(f"{base}/chat/completions", headers=headers, timeout=90,
                              json={"model": model, "temperature": 0.1, "max_tokens": 500,
                                    "messages": [{"role": "user", "content": content}]})
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}")
            j = md.extract_json(r.json()["choices"][0]["message"]["content"])
            try:
                parts = str(j.get("score", "7")).strip().split("/")[0].split()
                raw_score = max(0, min(10, int(float(parts[0] if parts else "7"))))
            except (ValueError, TypeError):
                raw_score = 7
            raw_prob = j.get("problems") or []
            if isinstance(raw_prob, str):
                raw_prob = [raw_prob]
            problems = [str(p)[:160] for p in raw_prob][:5]
            fix = str(j.get("fix", ""))[:300]
            joined_prob = " ".join(problems).lower()
            context_text = f"{narration} {prompt}".lower()
            if any(t in joined_prob for t in ("elderly", "beard", "old man", "aged", "moustache", "gray hair", "grey hair", "white hair")):
                if re.search(r"\b(?:rama|ram|shri ram|krishna|lakshman|bharat|arjun)\b", context_text):
                    raw_score = min(raw_score, 1)
            if "human" in joined_prob and re.search(r"\b(?:hanuman|maruti|bajrangbali)\b", context_text):
                raw_score = min(raw_score, 1)
            return Check(raw_score, problems, fix)
        except Exception as e:
            log.warning("image check via %s failed: %s", name, e)
    return None


def improve_prompt(prompt: str, c: Check) -> str:
    """The original prompt plus what the reviewer said was wrong (trimmed to the generators' limits)."""
    extra = f" Correct these problems: {'; '.join(c.problems[:3])}. {c.fix}".rstrip()
    tail = next((f" {r}." for r in (characters.RESPECT, characters.CARTOON_RULES) if prompt.endswith(f" {r}.")), "")
    body = prompt[:-len(tail)] if tail else prompt
    room = max(1900 - len(extra) - len(tail), 200)
    return body[:room].rstrip() + extra + tail


def refine(paths: list[Path | None], narrations: list[str], prompts: list[str],
           regenerate: Callable[[list[int], list[str]], list[Path | None]]) -> list[Path | None]:
    """Check every image, regenerate the weak ones (callback), keep the better of old and new, and drop what stays below the
    floor (None). Returns the list in the original order."""
    if not enabled():
        return paths
    paths = list(paths)
    checks: dict[int, Check] = {}
    for i, p in enumerate(paths):
        c = check(p, narrations[i], prompts[i]) if p else None
        if c:
            checks[i] = c
    first = {i: c.score for i, c in checks.items()}
    bad = [i for i, c in checks.items() if not c.ok]
    regenerated = 0
    for _ in range(rounds()):
        if not bad:
            break
        fresh = regenerate(bad, [improve_prompt(prompts[i], checks[i]) for i in bad])
        regenerated += len(bad)
        still = []
        for i, np in zip(bad, fresh):
            c2 = check(np, narrations[i], prompts[i]) if np else None
            if np and (c2 is None or c2.score > checks[i].score):
                paths[i], checks[i] = np, c2 or Check(min_score())
            if not checks[i].ok:
                still.append(i)
        bad = still
    dropped = [i for i in bad if checks[i].score < floor_score()]
    for i in dropped:
        paths[i] = None
    scores = [c.score for c in checks.values()]
    events.emit("image_check", checked=len(checks), regenerated=regenerated, dropped=len(dropped),
                first_try_ok=sum(s >= min_score() for s in first.values()),
                avg=round(sum(scores) / len(scores), 1) if scores else None)
    return paths


def guarded(generate: Callable[[str], bytes], prompt: str, context: str) -> bytes:
    """One synchronous image (OpenReels asks for them one at a time): generate, check, retry once with the fix."""
    png = generate(prompt)
    if not enabled():
        return png
    c = check(png, context, prompt)
    if c is None or c.ok:
        return png
    try:
        better = generate(improve_prompt(prompt, c))
    except ProviderExhausted:                       # no budget left for a second try: keep what we have
        return png
    c2 = check(better, context, prompt)
    return better if c2 is None or c2.score >= c.score else png
