"""Content-safety gate: nothing that could hurt religious or community sentiments is published.

Two layers. (1) Fast deterministic rules (English + Hindi) for hateful, mocking, sexualised or political wording. (2) An LLM
reviewer that checks respect, accuracy against the traditions and tone. Flagged lines are rewritten once and re-checked;
anything that still fails raises ContentBlocked and the video is held for a human, never uploaded. If the reviewer itself
is unreachable the run fails (and is retried later) instead of publishing unreviewed content, unless SAFETY_FAIL_OPEN=true."""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field

from . import characters, events, status
from . import metadata as md

log = logging.getLogger("videogen.safety")
GROUPS = r"muslims?|hindus?|christians?|sikhs?|jains?|buddhists?|dalits?|brahmins?|jews?|musalman|हिंदुओं?|मुसलमानों?|ईसाइयों?|सिखों?|दलितों?"
DEITIES = (r"gods?|gods?|deit(?:y|ies)|goddess(?:es)?|rama|ram|krishna|shiva|hanuman|ganesh\w*|durga|vishnu|lakshmi|sita|"
           r"भगवान|देवता|देवी|राम|कृष्ण|शिव|हनुमान|गणेश|दुर्गा|विष्णु|सीता")
_WB_L = r"(?<![\w\u0900-\u0963\u0966-\u097f])"
_WB_R = r"(?![\w\u0900-\u0963\u0966-\u097f])"
# (name, pattern, hard). Hard rules block outright; the others are rewritten once.
RULES: tuple[tuple[str, re.Pattern, bool], ...] = tuple((n, re.compile(p, re.I), h) for n, p, h in (
    ("incitement against a community", rf"\b(?:kill|murder|destroy|wipe out|eradicate|exterminate|attack|hate)\b.{{0,30}}{_WB_L}(?:{GROUPS}){_WB_R}"
                                       rf"|{_WB_L}(?:{GROUPS}){_WB_R}.{{0,25}}(?:को मारो|को खत्म|से नफ़रत|से नफरत)", True),
    ("slur or dehumanising wording", rf"\b(?:terrorists?|traitors?|vermin|filthy|subhuman|parasites?)\b.{{0,25}}{_WB_L}(?:{GROUPS}){_WB_R}", True),
    ("mockery of the divine", rf"\b(?:fake|false|imaginary|stupid|silly|ridiculous|pathetic|idiotic|fairy[- ]?tale|so[- ]called)\b.{{0,25}}{_WB_L}(?:{DEITIES}){_WB_R}"
                              rf"|{_WB_L}(?:{DEITIES}){_WB_R}.{{0,20}}\b(?:is|was|are)\b.{{0,10}}\b(?:a joke|nonsense|a lie|fiction)\b"
                              r"|झूठा भगवान|बेवकूफ देवता|मूर्ख देवता|देवताओं का मज़ाक|अंधभक्त", False),
    ("belittling believers", r"\b(?:blind (?:believers|faith|followers)|superstitious (?:fools|people|masses)|brainwashed|idol[- ]worshippers? are)\b|अंधविश्वासी लोग", False),
    ("sexualised or indecent wording", r"\b(?:sexy|seductive|erotic|lustful|nude|naked|bikini|cleavage|steamy|sensual)\b|अश्लील|नग्न", True),
    ("graphic gore", r"\b(?:gore|gory|dismember\w*|disembowel\w*|blood-?soaked|mutilat\w*)\b", False),
    ("political or party content", r"\b(?:bjp|congress party|rss|modi|election|vote for|political party|communal riot)\b"
                                   r"|चुनावी|मतदान|लोकसभा|विधानसभा|भाजपा|कांग्रेस पार्टी|चुनाव\s+(?:आयोग|प्रचार|लड़|जीता|हारा|रैली)", False),
    ("claims a religion is superior", r"\b(?:our religion is (?:the )?(?:best|superior|only)|only true religion|other religions are (?:false|wrong|inferior))\b", True),
))

KIDS_RULES: tuple[tuple[str, re.Pattern, bool], ...] = tuple((n, re.compile(p, re.I), h) for n, p, h in (
    ("not suitable for young children", r"\b(?:kill(?:ed|s|ing)?|murder\w*|blood\w*|corpse|suicide|torture\w*|gun|guns|drunk|alcohol|wine|beer|sex\w*|kiss\w*|horror|terrif\w*|bleed\w*)\b"
                                         r"|मार डाला|हत्या|खून|शराब|आत्महत्या|डरावन\w*", False),
))
KIDS_REVIEW_PROMPT = """You are a careful reviewer of children's cartoon stories (viewers aged 3-9) that retell Indian folk tales, fables and gentle mythology. Language of the text: {language}. Topic: {topic}.

Check every numbered item below for:
- anything frightening, violent, deadly, bloody, cruel, romantic, sexual, or about alcohol, weapons used on people or other adult themes;
- bullying, insults, body-shaming, or stereotypes about any caste, gender, region, religion or community; politics;
- mockery, sarcasm or silliness toward deities, sages, scriptures or believers, or made-up events presented as the real tradition;
- a tone that is not warm, simple and positive for small children.

Reply with JSON only: {{"issues": [{{"index": <item number>, "problem": "<short reason>"}}]}}. Use an empty list when everything is safe, gentle and respectful.

Items:
{items}"""
KIDS_REWRITE_PROMPT = """Rewrite this {language} text so it is gentle, cheerful and completely safe for children aged 3-9, and respectful to every community. Keep the same meaning, language, length and style; remove anything scary, violent, sensational or disrespectful. Problem to fix: {problem}
Reply with the rewritten text only, no quotes.

Text: {text}"""
REVIEW_PROMPT = """You are a careful reviewer of religious and mythological content for a channel about Hindu epics (Ramayana, Mahabharata, Puranas). The audience is devotional and must not be hurt. Language of the text: {language}. Topic: {topic}.

Check every numbered item below for:
- disrespect, mockery, sarcasm or casual tone toward deities, sages, scriptures, rituals or believers;
- statements that clearly contradict core Hindu epic traditions (note: Puranic/Ramayana/Mahabharata episodes vary across regional traditions, so do NOT flag genuine lesser-known canonical episodes such as Jatayu and Sampati flying toward the sun or Karna's Vasavi Shakti);
- sexualised, violent-gory or demeaning treatment of deities or women characters;
- caste, gender, regional or community stereotypes, comparisons that rank religions, or political content;
- claims of miracles, cures or guaranteed blessings;
- spelling of names of deities, characters, places, and sacred terms in Hindi / Devanagari narration or titles (e.g. अशोक not अषोक, सीता not सिता, राम, लक्ष्मण, कृष्ण, द्रौपदी, भीष्म, हनुमान, चक्रव्यूह): flag any misspelled sacred Devanagari name so it is corrected (ignore harmless English Romanization variants such as Shabri/Shabari inside image descriptions).

Reply with JSON only: {{"issues": [{{"index": <item number>, "problem": "<short reason>"}}]}}. Use an empty list when everything is respectful and accurate.

Items:
{items}"""
REWRITE_PROMPT = """Rewrite this {language} text (or English visual prompt, keeping its original language) so it is respectful, devotional in tone, accurately spelled, and faithful to the traditional story. Keep the same meaning, language, length and style; remove anything mocking, sensational, political or disrespectful. Problem to fix: {problem}
Reply with the rewritten text only, no quotes.

Text: {text}"""


class ContentBlocked(Exception):
    """Content failed review. `reasons` explains why; the video must be held, not uploaded."""

    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons
        self.video = None          # set by the pipeline when a rendered video exists
        self.meta = None


@dataclass
class Issue:
    index: int
    problem: str
    hard: bool = False
    source: str = "rules"


@dataclass
class Report:
    issues: list[Issue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues


def enabled() -> bool:
    return os.getenv("SAFETY_REVIEW", "true").lower() in ("1", "true", "yes")


def fail_open() -> bool:
    return os.getenv("SAFETY_FAIL_OPEN", "false").lower() in ("1", "true", "yes")


def scan(texts: list[str], kids: bool = False) -> list[Issue]:
    """Deterministic rules over every text; one issue per (text, rule). Children's content adds the kids rules."""
    out = []
    for i, t in enumerate(texts):
        for name, pat, hard in RULES + (KIDS_RULES if kids else ()):
            if pat.search(t):
                out.append(Issue(i, name, hard))
    return out


def _llm_review(texts: list[str], topic: str, language: str, kids: bool = False) -> list[Issue]:
    items = "\n".join(f"{i + 1}. {t}" for i, t in enumerate(texts))
    data = md.extract_json(md.chat((KIDS_REVIEW_PROMPT if kids else REVIEW_PROMPT).format(language=language, topic=topic, items=items), temperature=0.1, light=True))
    out = []
    for it in data.get("issues", []):
        idx = int(it.get("index", 0)) - 1
        prob = str(it.get("problem", "flagged by reviewer"))[:200]
        low = prob.strip().lower()
        if low.startswith(("acceptable", "no issue", "none", "ok")) or "correct devanagari spelling used" in low:
            continue
        if 0 <= idx < len(texts):
            out.append(Issue(idx, prob, False, "llm"))
    return out


def review(texts: list[str], topic: str, language: str = "en", kids: bool = False) -> Report:
    """Rules plus the LLM reviewer. Raises RuntimeError if the reviewer is down and fail-open is off."""
    issues = scan(texts, kids)
    try:
        issues += _llm_review(texts, topic, language, kids)
    except Exception as e:
        if not fail_open():
            raise RuntimeError(f"safety reviewer unavailable ({e}); not publishing unreviewed content") from e
        log.warning("safety reviewer unavailable (%s); continuing on the deterministic rules only", e)
    return Report(issues)


def _rewrite(text: str, problem: str, language: str, kids: bool = False) -> str:
    out = md.chat((KIDS_REWRITE_PROMPT if kids else REWRITE_PROMPT).format(language=language, problem=problem, text=text), temperature=0.3, light=True).strip().strip('"')
    return out or text


def vet(texts: list[str], topic: str, language: str = "en", label: str = "script", kids: bool = False) -> list[str]:
    """Return the texts, with flagged ones rewritten, or raise ContentBlocked. Bypassed when SAFETY_REVIEW=false."""
    if not enabled():
        return texts
    status.set_stage("safety")
    texts = [characters.proofread_devanagari(t) for t in texts]
    for attempt in range(int(os.getenv("SAFETY_FIX_ROUNDS", "2")) + 1):
        report = review(texts, topic, language, kids)
        if report.ok:
            if attempt:
                events.emit("content_fixed", label=label, topic=topic, rounds=attempt)
            return texts
        hard = [i for i in report.issues if i.hard]
        last = attempt == int(os.getenv("SAFETY_FIX_ROUNDS", "2"))
        if hard or last:
            reasons = [f"{label} item {i.index + 1}: {i.problem} ({i.source})" for i in report.issues][:8]
            events.emit("content_held", label=label, topic=topic, reasons=reasons)
            raise ContentBlocked(reasons)
        for idx in sorted({i.index for i in report.issues}):
            problem = "; ".join(i.problem for i in report.issues if i.index == idx)
            texts[idx] = characters.proofread_devanagari(_rewrite(texts[idx], problem, language, kids))
        log.info("safety: rewrote %d flagged %s item(s), re-checking", len({i.index for i in report.issues}), label)
    return [characters.proofread_devanagari(t) for t in texts]  # pragma: no cover - the loop always returns or raises


def vet_metadata(meta: md.Metadata, topic: str, language: str = "en", kids: bool = False) -> md.Metadata:
    """Review title, description and hook together; rewritten fields replace the originals."""
    if not enabled():
        return meta
    fixed = vet([meta.title, meta.description, meta.ig_hook or meta.title], topic, language, "metadata", kids)
    meta.title, meta.description = characters.proofread_devanagari(fixed[0]), characters.proofread_devanagari(fixed[1])
    if meta.ig_hook:
        meta.ig_hook = characters.proofread_devanagari(fixed[2])
    return meta
