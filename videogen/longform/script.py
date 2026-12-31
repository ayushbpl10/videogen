"""Long-form scripting: outline -> cold open -> chapters that end on open loops -> payoff, with a
deterministic number check that drops claims whose figures are not in the sources."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from .. import archetypes, characters, factcheck
from .. import metadata as md
from .research import Sources
from ..topics import Job

log = logging.getLogger("videogen.longform.script")
WPM = 150
MOODS = ("epic_cinematic", "tense_electronic", "chill_lofi", "uplifting_pop",
         "mysterious_ambient", "warm_acoustic", "dark_cinematic", "dreamy_ethereal")


@dataclass
class Line:
    text: str
    query: str = ""
    image_prompt: str = ""
    shot_type: str = ""
    motion_prompt: str = ""
    speaker: str = ""
    emotion: str = ""
    sfx: str = ""


@dataclass
class Section:
    kind: str                   # cold_open | chapter | payoff
    title: str
    lines: list[Line] = field(default_factory=list)
    open_loop: str = ""


@dataclass
class Script:
    title_options: list[str]
    thumbnail_text: str
    promise: str
    hashtags: list[str]
    music_mood: str
    sections: list[Section]
    description: str = ""
    youtube_tags: list[str] = field(default_factory=list)

    @property
    def chapters(self) -> list[Section]:
        return [s for s in self.sections if s.kind == "chapter"]


_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _numbers(text: str) -> set[str]:
    return {m.group(0).replace(",", "").rstrip(".") for m in _NUM.finditer(text)}


def unsupported_numbers(line: str, source: str) -> set[str]:
    """Numbers/years in `line` (11 and above, or any year-like value) that never occur in `source`."""
    src = _numbers(source)
    return {n for n in _numbers(line) if (len(n.split(".")[0]) >= 2 and float(n) > 10) and n not in src}


def ground(lines: list[Line], source: str) -> tuple[list[Line], int]:
    if not source.strip():
        return lines, 0
    kept = [ln for ln in lines if not unsupported_numbers(ln.text, source)]
    dropped = len(lines) - len(kept)
    return (kept if len(kept) >= max(3, len(lines) // 2) else lines), dropped


def _target_minutes() -> float:
    import os
    return min(max(float(os.getenv("LONGFORM_MINUTES", "8")), 3.0), 15.0)


def _mood(value: str) -> str:
    return value if value in MOODS else "mysterious_ambient"


OUTLINE_PROMPT = """You are the head writer of a documentary-style YouTube channel. Plan ONE video.
Reply with JSON only:
{{"title_options": ["3 distinct titles, <=65 chars, curiosity-driven, each must be true to the video"],
 "thumbnail_text": "<=4 words, NOT a repeat of the title, creates a question or tension",
 "promise": "one sentence: the specific thing the viewer will know by the end",
 "description": "2-4 SEO-rich sentences introducing the story, key characters/themes, and takeaway (no hashtags or disclaimers)",
 "hashtags": ["8-10 high-reach single-word tags without # (omit reels/shorts)"],
 "youtube_tags": ["6-10 searchable YouTube keyword phrases, 2-4 words each, no #"],
 "music_mood": "one of {moods}",
 "chapters": [{{"title": "short chapter title", "points": ["2-4 concrete facts from SOURCES"], "open_loop": "a question this chapter ends on that the next chapter answers"}}]}}
Use exactly {n} chapters. Topic: {topic}
{direction}
SOURCES (only use facts found here):
{sources}"""

SECTION_PROMPT = """Write the narration for the {kind} of a YouTube documentary about: {topic}
Video promise: {promise}
{role}
Rules: {rules}, no greetings ("hey guys", "welcome back"), no filler, no "in this video".
Use ONLY facts and figures that appear in SOURCES; if unsure, leave the number out. About {words} words in total.
Each sentence becomes one shot: give each a concrete stock-footage search query (2-4 words, something that physically exists
and can be filmed; never abstract words like "concept" or "success").
{image_rule}Reply with JSON only: {{"lines": [{{"text": "one sentence", "query": "stock footage query"{image_field}}}]}}
Outline context: {outline}
SOURCES:
{sources}"""


IMAGE_RULE = ("Also give each sentence an image_prompt: one vivid sentence (15-30 words) describing a single illustration of what "
              "the sentence says (setting, subject, action, light). Describe the scene, not the words; no text in the image; "
              "keep the art style out of it (it is added separately).\n")


def _lines(data) -> list[Line]:
    items = data["lines"] if isinstance(data, dict) else data
    return [
        Line(
            str(i["text"]).strip(),
            str(i.get("query", "")).strip(),
            str(i.get("image_prompt", "")).strip(),
            str(i.get("shot_type", "")).strip().lower(),
            str(i.get("motion_prompt", "")).strip(),
            str(i.get("speaker", "")).strip(),
            str(i.get("emotion", "")).strip().lower(),
            str(i.get("sfx", "")).strip().lower(),
        )
        for i in items
        if str(i.get("text", "")).strip()
    ]


def _section(kind, title, topic, promise, role, words, outline, sources, ai_images=False, language="en", kids=False) -> list[Line]:
    rules = "spoken Hindi in Devanagari script only, short clear sentences, no English words" if language == "hi" else "spoken English, short clear sentences"
    if kids:
        rules += ", cheerful and gentle for small children aged 3-9, simple vocabulary, positive moral tone"
    prompt = SECTION_PROMPT.format(kind=kind, topic=topic, promise=promise, role=role, words=words,
                                   outline=outline, sources=sources[:9000] or "(none)",
                                   rules=rules,
                                   image_rule=IMAGE_RULE if ai_images else "",
                                   image_field=', "image_prompt": "illustration description"' if ai_images else "")
    for attempt in range(3):
        try:
            raw_lines = _lines(md.extract_json(md.chat(prompt, temperature=0.6)))
            return [Line(characters.proofread_devanagari(ln.text), ln.query, ln.image_prompt) for ln in raw_lines]
        except Exception as e:
            log.warning("section %r attempt %d failed: %s", title, attempt + 1, e)
    raise RuntimeError(f"could not write section {title!r}")


def write_script(job: Job, sources: Sources) -> Script:
    minutes = _target_minutes()
    n = max(4, min(7, round(minutes / 1.4)))
    arch_guide = ""
    if job.kind != "cartoon":
        arch = archetypes.EPIC_ARCHETYPES.get(getattr(job, "archetype", None) or "") or archetypes.detect_archetype(job.topic, job.context)
        arch_guide = archetypes.prompt_guidance(arch, job.language)
    direction = (f"Creative direction: {job.direction}\n" if job.direction else "") + arch_guide
    if job.language == "hi":
        direction += ("\nLanguage: write titles, thumbnail text, promise, description and chapters in Hindi in Devanagari script only, "
                      "no English words; for hashtags and youtube_tags use a mix of Hindi (Devanagari) and English search terms.")
    if job.kind == "cartoon":
        direction += "\nAudience: children aged 3-9. Cheerful animated storybook style, simple clear words, gentle chapters with a kind moral at the end."
    outline = md.extract_json(md.chat(OUTLINE_PROMPT.format(
        moods=", ".join(MOODS), n=n, topic=job.topic, direction=direction, sources=sources.text[:12000] or "(none)")))
    chapters = outline["chapters"][:n]
    if len(chapters) < 3:
        raise RuntimeError("outline has fewer than 3 chapters")
    promise = str(outline["promise"]).strip()
    brief = "; ".join(f"{i + 1}. {c['title']}" for i, c in enumerate(chapters))
    total_words = int(minutes * WPM)
    per_chapter = int(total_words * 0.78 / len(chapters))
    sections: list[Section] = []

    def add(kind, title, role, words, open_loop=""):
        lines = _section(kind, title, job.topic, promise, role, words, brief, sources.text,
                         ai_images=job.visuals in ("ai", "mixed"),
                         language=job.language, kids=job.kind == "cartoon")
        lines, dropped = ground(lines, sources.text)
        if dropped:
            log.info("fact-check dropped %d line(s) in %r", dropped, title)
        for i, text in factcheck.check([ln.text for ln in lines], sources.text, job.topic, "documentary").items():
            lines[i].text = characters.proofread_devanagari(text)
        sections.append(Section(kind, characters.proofread_devanagari(title), lines, characters.proofread_devanagari(open_loop)))

    add("cold_open", "Cold open",
        "Open on the single most surprising consequence or question from the topic, state the stakes, then promise the "
        f"payoff in one sentence ('{promise}'). End by pulling the viewer into chapter 1.", int(total_words * 0.07))
    for i, c in enumerate(chapters):
        nxt = chapters[i + 1]["title"] if i + 1 < len(chapters) else "the final answer"
        role = (f"Chapter {i + 1}: {c['title']}. Cover: {'; '.join(map(str, c.get('points', [])))}. "
                f"End on this open loop so the viewer must continue: {c.get('open_loop', '')} (next: {nxt}).")
        add("chapter", c["title"], role, per_chapter, str(c.get("open_loop", "")))
    add("payoff", "Payoff", f"Answer the opening question in full and land the promise. End with one sentence "
        "pointing to a related next video, not a generic 'like and subscribe'.", int(total_words * 0.12))

    raw_tags = md._parse_tag_list(outline.get("hashtags") or [])
    raw_keywords = md._parse_keyword_list(outline.get("youtube_tags") or [])
    desc = characters.proofread_devanagari(str(outline.get("description") or "").strip())
    return Script(
        title_options=[characters.proofread_devanagari(str(t).strip()) for t in outline["title_options"]][:3] or [characters.proofread_devanagari(job.topic)],
        thumbnail_text=characters.proofread_devanagari(str(outline.get("thumbnail_text") or job.topic)[:40]),
        promise=characters.proofread_devanagari(promise),
        hashtags=md._clean_tags([*job.hashtags[:3], *raw_tags, job.category, "documentary", "explained", *job.hashtags[3:]]),
        music_mood=_mood(str(outline.get("music_mood", ""))),
        sections=sections,
        description=desc,
        youtube_tags=md._clean_keywords([*raw_keywords, job.topic, job.category, *job.hashtags]),
    )
