"""LLM fact-check pass: flag narration lines whose claims are not supported by the sources (or contradict them)
and replace them with corrected sentences. Complements the deterministic number check in longform.script."""
from __future__ import annotations

import logging
import os

from . import metadata as md

log = logging.getLogger("videogen.factcheck")

PROMPT = """You are a strict fact-checker for a narrated {kind} about: {subject}
SOURCES (the channel's notes; treat as the ground truth):
{sources}

NARRATION LINES:
{lines}

Find lines that state a specific event, number, name, date or causal claim that is NOT in the SOURCES and is NOT widely accepted
common knowledge about the subject (for myths and epics: the standard traditional telling, e.g. Valmiki's Ramayana or Vyasa's
Mahabharata), or that contradicts the sources. Mood, paraphrase and rhetorical framing are allowed.
For each flagged line write a corrected sentence of similar length that stays within the sources.
Reply with JSON only: {{"fixes": [{{"i": 0, "reason": "short", "text": "corrected sentence"}}]}}
Use an empty list if every line is fine."""


def enabled() -> bool:
    return os.getenv("FACT_CHECK", "true").lower() in ("1", "true", "yes")


def check(lines: list[str], sources: str, subject: str, kind: str = "short video") -> dict[int, str]:
    """Return {line index: corrected text}. Never raises: on any failure the lines are left unchanged."""
    if not enabled() or not lines or not sources.strip():
        return {}
    try:
        numbered = "\n".join(f"{i}: {t}" for i, t in enumerate(lines))
        data = md.extract_json(md.chat(PROMPT.format(kind=kind, subject=subject, sources=sources[:6000], lines=numbered),
                                 temperature=0.1, reasoning="medium"))
        fixes = {}
        for f in data.get("fixes", []):
            try:
                idx = int(str(f.get("i", "")).strip())
                txt = str(f.get("text", "")).strip()
                if 0 <= idx < len(lines) and txt:
                    fixes[idx] = txt
            except (ValueError, TypeError):
                continue
        if len(fixes) > max(2, int(len(lines) * 0.5)):
            log.warning("fact-check flagged %d/%d lines; distrusting the result and keeping the original", len(fixes), len(lines))
            return {}
        for i, t in fixes.items():
            log.info("fact-check fixed line %d: %r -> %r", i, lines[i][:70], t[:70])
        return fixes
    except Exception as e:
        log.warning("fact-check skipped (%s)", e)
        return {}
