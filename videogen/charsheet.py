"""Tier 2 character consistency: persistent canonical character reference sheets (`DATA_DIR/characters/<key>.png`)
reused across every shot and every episode, plus optional Gemini reference-image frame generation."""
from __future__ import annotations

import base64
import logging
import os
import re
from pathlib import Path
from typing import Callable

import requests

from . import characters
from .genvis import chain

log = logging.getLogger("videogen.charsheet")
GEMINI_IMG_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def _enabled() -> bool:
    return os.getenv("CHARACTER_SHEETS_ENABLED", "true").lower() in ("1", "true", "yes")


def _gemini_ref_enabled() -> bool:
    return (os.getenv("CHARACTER_CONSISTENCY_GEMINI", "false").lower() in ("1", "true", "yes")
            and bool(os.getenv("GOOGLE_API_KEY")))


def characters_dir() -> Path:
    d = Path(os.getenv("DATA_DIR", "/data")) / "characters"
    d.mkdir(parents=True, exist_ok=True)
    return d


def sheet_path(char_key: str, cartoon: bool = False) -> Path:
    slug = re.sub(r"[^a-z0-9]+", "_", char_key.lower()).strip("_") or "char"
    prefix = "cartoon_" if cartoon else ""
    return characters_dir() / f"{prefix}{slug}.png"


def load_refs(text: str, cartoon: bool = False, limit: int = 2) -> list[tuple[str, Path]]:
    """Return existing cached reference sheet paths matching characters named in `text`."""
    out: list[tuple[str, Path]] = []
    for ch in characters.find(text):
        p = sheet_path(ch.key, cartoon=cartoon)
        if p.exists() and p.stat().st_size > 0:
            out.append((ch.key, p))
            if len(out) >= limit:
                break
    return out


def ensure_ref_sheet(char: characters.Character, job, generator: Callable | None = None) -> Path | None:
    """Return the cached canonical portrait sheet for `char`, creating it once via `genvis.chain` if missing."""
    cartoon = getattr(job, "kind", "main") == "cartoon"
    dest = sheet_path(char.key, cartoon=cartoon)
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    if not _enabled():
        return None
    rules = characters.CARTOON_RULES if cartoon else characters.RESPECT
    style = (getattr(job, "image_style", "") or "").strip()
    prompt = (
        f"Canonical character reference portrait of {char.key} ({char.role}). {char.look}. "
        f"Centered front-facing full-character view on a clean soft neutral background, sharp facial details, "
        f"consistent costume and ornaments. {style}. {rules}."
    )
    gen = generator or (lambda prompts, w, h, out: chain.images(prompts, w, h, out))
    tmp_dir = characters_dir() / "_tmp"
    try:
        got = gen([prompt], 768, 1024, tmp_dir)
        src = got[0] if got else None
        if src and Path(src).exists():
            dest.write_bytes(Path(src).read_bytes())
            log.info("saved character reference sheet: %s", dest.name)
            return dest
    except Exception as e:
        log.warning("character sheet generation failed for %s: %s", char.key, e)
    return None


def ensure_episode_sheets(lines: list, job, limit: int = 3) -> dict[str, Path]:
    """Ensure cached reference sheets exist for the primary characters in this episode."""
    if not _enabled():
        return {}
    blob = f"{job.topic} {getattr(job, 'context', '')} " + " ".join(ln.text for ln in lines)
    refs: dict[str, Path] = {}
    for ch in characters.find(blob)[:limit]:
        p = ensure_ref_sheet(ch, job)
        if p:
            refs[ch.key] = p
    return refs


def ref_images_for_lines(lines: list, episode_refs: dict[str, Path], limit: int = 2) -> list[list[Path]]:
    """Map each storyboard line to its matching cached character reference portrait(s)."""
    mapped: list[list[Path]] = []
    for ln in lines:
        hits = []
        for ch in characters.find(f"{getattr(ln, 'image_prompt', '')} {getattr(ln, 'text', '')}"):
            if ch.key in episode_refs:
                hits.append(episode_refs[ch.key])
                if len(hits) >= limit:
                    break
        mapped.append(hits)
    return mapped


def generate_consistent_frame(prompt: str, ref_paths: list[Path], out_path: Path,
                              aspect: str = "9:16") -> Path | None:
    """Optional Tier 2 Gemini image-reference generator that locks character faces/costumes from cached sheets.
    Returns None when disabled, unconfigured, or on API error so `genvis.chain` seamlessly handles the frame."""
    if not _gemini_ref_enabled() or not ref_paths:
        return None
    model = os.getenv("GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image-preview")
    parts: list[dict] = []
    for rp in ref_paths[:2]:
        if rp.exists():
            parts.append({
                "inline_data": {
                    "mime_type": "image/png",
                    "data": base64.b64encode(rp.read_bytes()).decode("ascii"),
                }
            })
    if not parts:
        return None
    parts.append({
        "text": (
            f"Keep the exact same character face, crown, hair, skin tone and clothing from the reference image(s). "
            f"Generate a vertical {aspect} cinematic illustration: {prompt}"
        )
    })
    url = GEMINI_IMG_URL.format(model=model)
    try:
        r = requests.post(
            url,
            headers={"x-goog-api-key": os.environ["GOOGLE_API_KEY"], "Content-Type": "application/json"},
            json={"contents": [{"parts": parts}], "generationConfig": {"responseModalities": ["IMAGE"]}},
            timeout=90,
        )
        if not r.ok:
            log.warning("Gemini reference frame HTTP %d; falling back to genvis chain", r.status_code)
            return None
        cands = (r.json().get("candidates") or [{}])[0].get("content", {}).get("parts", [])
        for part in cands:
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(base64.b64decode(inline["data"]))
                return out_path
    except Exception as e:
        log.warning("Gemini reference frame failed (%s); falling back to genvis chain", e)
    return None
