"""Long-form (16:9, ~6-15 min) generation: sources -> outline/chapters -> Kokoro -> stock footage -> ffmpeg
render -> thumbnail + chapters + SRT, plus Short ideas derived from the same research."""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path

from .. import characters
from .. import metadata as md
from .. import safety
from .. import status
from ..topics import Job
from .. import genvis  # noqa: F401
from ..genvis import chain
from . import cards, render, research, script as script_mod, voice
from .footage import Footage

log = logging.getLogger("videogen.longform")


@dataclass
class LongResult:
    video: Path
    thumbnail: Path
    srt: Path
    meta: md.Metadata
    shorts: list[dict]
    duration: float
    script: script_mod.Script


def build_metadata(job: Job, sc: script_mod.Script, chapters: list[tuple[float, str]],
                   sources: research.Sources) -> md.Metadata:
    parts = [sc.promise]
    if sc.description and sc.description.strip() and sc.description.strip() != sc.promise.strip():
        parts += ["", sc.description.strip()]
    ch = render.chapter_lines(chapters)
    if ch:
        parts += ["", "Chapters:", *ch]
    if sources.credits:
        parts += ["", "Sources:", *[f"- {t}: {u}" for t, u in sources.credits]]
    return md.Metadata(title=characters.proofread_devanagari(sc.title_options[0][:100]),
                       description=characters.proofread_devanagari("\n".join(parts)),
                       hashtags=sc.hashtags, title_options=sc.title_options,
                       language=job.language, kind=job.kind,
                       youtube_tags=sc.youtube_tags)


def derive_shorts(job: Job, sc: script_mod.Script, count: int = 3) -> list[dict]:
    """Short-form topics (with context) taken from the strongest chapters of the same research."""
    out = []
    for ch in sc.chapters[:count]:
        context = " ".join(ln.text for ln in ch.lines)
        if ch.open_loop:
            context += f"\nOpen question to build the hook around: {ch.open_loop}"
        out.append({"topic": f"{job.topic}: {ch.title}", "context": context, "format": "short",
                    "kind": job.kind, "made_for_kids": job.made_for_kids, "language": job.language,
                    "languages": job.languages})
    return out


def _ai_indices(job: Job, lines: list) -> list[int]:
    """Which global line indices get generated art: all for `ai`, every other line for `mixed` (stock fills the rest)."""
    if job.visuals == "ai":
        return list(range(len(lines)))
    return list(range(0, len(lines), 2)) if job.visuals == "mixed" else []


def make_visuals(job: Job, lines: list, out_dir: Path) -> dict[int, dict]:
    """Generated stills (Cloudflare <-> Kaggle failover) plus a couple of Kaggle motion 'hero' clips. Anything that
    fails is simply absent, so render() falls back to stock footage / text cards."""
    idxs = _ai_indices(job, lines)
    if not idxs or not chain.configured():
        if idxs:
            log.warning("visuals=%s but no generator is configured (CLOUDFLARE_* / KAGGLE_*); using stock footage", job.visuals)
        return {}
    style = job.image_style
    prompts = [characters.enrich_prompt(f"{(lines[i].image_prompt or lines[i].text).rstrip('. ')}. {style}".strip(), lines[i].text,
                                        cartoon=job.kind == "cartoon")
               for i in idxs]
    imgs = chain.verified_images(prompts, [lines[i].text for i in idxs], 1024, 576, out_dir / "images")
    visuals: dict[int, dict] = {i: {"image": p} for i, p in zip(idxs, imgs) if p}
    n_hero = int(os.getenv("KAGGLE_HERO_CLIPS", "2"))
    have = sorted(visuals)
    heroes = [have[0], have[len(have) // 2]][:n_hero] if have and n_hero > 0 else []
    items = [{"id": f"hero_{i:03d}", "prompt": f"{lines[i].image_prompt or lines[i].text}. slow cinematic camera movement, gentle natural motion",
              "image": visuals[i]["image"], "w": 832, "h": 480} for i in dict.fromkeys(heroes)]
    clips = chain.animate(items, out_dir / "motion")
    for it in items:
        if it["id"] in clips:
            visuals[int(it["id"].split("_")[1])]["motion"] = clips[it["id"]]
    log.info("generated visuals: %d stills, %d motion clips for %d lines", len(visuals), len(clips), len(lines))
    return visuals


def prune_cache(cache: Path, days: int = 14) -> None:
    cutoff = time.time() - days * 86400
    for f in cache.glob("*"):
        if f.is_file() and f.stat().st_mtime < cutoff:
            f.unlink(missing_ok=True)


def generate_long(job: Job, work_root: Path) -> LongResult:
    out_dir = work_root / ("long-" + time.strftime("%Y%m%d-%H%M%S"))
    out_dir.mkdir(parents=True, exist_ok=True)
    status.set_stage("research")
    sources = research.gather(job)
    status.set_stage("script")
    sc = script_mod.write_script(job, sources)
    lines = [ln for s in sc.sections for ln in s.lines]
    kids = job.kind == "cartoon"
    n = len(lines)
    vetted = safety.vet([ln.text for ln in lines] + [ln.image_prompt for ln in lines] + [sc.thumbnail_text],
                        job.topic, job.language, "script", kids=kids)
    for ln, text, prompt in zip(lines, vetted[:n], vetted[n:2 * n]):
        ln.text = characters.proofread_devanagari(text)
        ln.image_prompt = prompt
    sc.thumbnail_text = characters.proofread_devanagari(vetted[-1])
    (out_dir / "script.json").write_text(json.dumps(dataclasses.asdict(sc), indent=2, ensure_ascii=False), encoding="utf-8")
    log.info("script ready: %d sections, %d lines, ~%d words", len(sc.sections), len(lines),
             sum(len(ln.text.split()) for ln in lines))
    status.set_stage("voice")
    audio = voice.synthesize([ln.text for ln in lines], job.voice, out_dir / "tts", language=job.language, kids=kids)
    cache = work_root / "footage-cache"
    status.set_stage("visuals")
    visuals = make_visuals(job, lines, out_dir / "genvis")
    status.set_stage("render")
    res = render.render(sc, audio, Footage(cache), out_dir, with_music=job.music, visuals=visuals)
    prune_cache(cache)
    status.set_stage("postprocess")
    thumb = cards.thumbnail(out_dir / "thumbnail.jpg", characters.proofread_devanagari(sc.thumbnail_text), res.thumb_frame)
    meta = build_metadata(job, sc, res.chapters, sources)
    return LongResult(res.video, thumb, res.srt, meta, derive_shorts(job, sc), res.duration, sc)
