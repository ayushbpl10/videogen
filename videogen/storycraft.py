"""Tier 1 storytelling craft: Visual Bible continuity, shot framing, animation motion prompts,
hero-shot selection, procedural devotional SFX synthesis, and word-by-word karaoke ASS captions."""
from __future__ import annotations

import hashlib
import logging
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import characters
from . import metadata as md

log = logging.getLogger("videogen.storycraft")

SHOT_FRAMING: dict[str, str] = {
    "wide": "wide establishing cinematic shot showing the full environment and scale",
    "medium": "medium cinematic two-shot framing upper bodies, expressions and gesture clearly",
    "closeup": "expressive close-up portrait shot focusing tightly on face, eyes and emotion, shallow depth of field",
    "action": "dynamic low-angle action shot with dramatic movement, billowing garments and energy",
}

DEFAULT_SHOT_ARC = ("wide", "medium", "action", "closeup", "medium", "action", "closeup", "wide")

SFX_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("conch", ("शंख", "युद्ध", "कुरुक्षेत्र", "battle", "war", "conch", "army")),
    ("thunder", ("वज्र", "तूफान", "बिजली", "lightning", "thunder", "storm", "roar")),
    ("flute", ("बांसुरी", "मुरली", "वृंदावन", "flute", "vrindavan", "dance")),
    ("wind", ("समुद्र", "महासागर", "आकाश", "पर्वत", "ocean", "sky", "leap", "mountain", "wind")),
    ("bell", ("मंदिर", "पूजा", "प्रार्थना", "वरदान", "आरती", "temple", "prayer", "blessing", "bell", "devotion")),
)


@dataclass
class VisualBible:
    """Single-video visual continuity bible shared across every generated storyboard frame and animation clip."""
    setting: str
    time_of_day: str
    palette: str
    lighting: str
    camera_arc: str
    character_looks: dict[str, str] = field(default_factory=dict)
    seed: int = 42

    def as_prompt_suffix(self) -> str:
        bits = [
            f"consistent setting: {self.setting}",
            f"time: {self.time_of_day}",
            f"palette: {self.palette}",
            f"lighting: {self.lighting}",
            "same characters, faces, crowns and outfits across every frame",
        ]
        return "; ".join(bits)


def story_seed(topic: str) -> int:
    """Deterministic 31-bit integer seed derived from the topic so all shots share visual cohesion."""
    digest = hashlib.sha256((topic or "videogen").encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % (2**31 - 1) or 42


def _fallback_bible(job, named: list) -> VisualBible:
    cartoon = getattr(job, "kind", "main") == "cartoon"
    return VisualBible(
        setting=f"sacred epic landscape matching {job.topic}",
        time_of_day="warm golden sunrise to twilight glow",
        palette=("bright cheerful storybook saffron, sky blue, emerald and warm gold"
                 if cartoon else "rich royal crimson, warm saffron gold, deep indigo and luminous amber"),
        lighting=("soft warm sunlit fairytale glow" if cartoon else "cinematic golden-hour volumetric rays and soft rim light"),
        camera_arc="wide establishing -> medium character action -> emotional close-up -> inspiring payoff",
        character_looks={c.key: c.look for c in named},
        seed=story_seed(job.topic),
    )


def build_visual_bible(job, lines: list, raw_bible: dict | None = None) -> VisualBible:
    """Build a cohesive visual bible from an LLM-supplied dict, a lightweight LLM call, or deterministic fallback."""
    named = characters.find(f"{job.topic} {getattr(job, 'context', '')} " + " ".join(ln.text for ln in lines))
    fb = _fallback_bible(job, named)
    if isinstance(raw_bible, dict) and raw_bible:
        looks = dict(fb.character_looks)
        if isinstance(raw_bible.get("character_looks"), dict):
            looks.update({str(k): str(v) for k, v in raw_bible["character_looks"].items() if v})
        return VisualBible(
            setting=str(raw_bible.get("setting") or fb.setting).strip()[:200],
            time_of_day=str(raw_bible.get("time_of_day") or fb.time_of_day).strip()[:120],
            palette=str(raw_bible.get("palette") or fb.palette).strip()[:180],
            lighting=str(raw_bible.get("lighting") or fb.lighting).strip()[:180],
            camera_arc=str(raw_bible.get("camera_arc") or fb.camera_arc).strip()[:180],
            character_looks=looks,
            seed=fb.seed,
        )
    return fb


def effective_shot_type(line, idx: int) -> str:
    st = (getattr(line, "shot_type", "") or "").strip().lower()
    if st in SHOT_FRAMING:
        return st
    return DEFAULT_SHOT_ARC[idx % len(DEFAULT_SHOT_ARC)]


def compose_shot_prompt(line, idx: int, bible: VisualBible, job, cartoon: bool = False) -> str:
    """Combine framing cue, line action, visual bible, house art style and canonical character iconography."""
    shot_key = effective_shot_type(line, idx)
    framing = SHOT_FRAMING[shot_key]
    core = (line.image_prompt or line.text).strip().rstrip(". ")
    style = (getattr(job, "image_style", "") or "").strip().rstrip(". ")
    raw = f"{framing}. {core}. {bible.as_prompt_suffix()}."
    if style:
        raw = f"{raw} {style}"
    return characters.enrich_prompt(raw, line.text, cartoon=cartoon)


def compose_motion_prompt(line, idx: int, bible: VisualBible) -> str:
    """Build a crisp I2V motion prompt describing character movement, cloth/hair sway and camera drift."""
    custom = (getattr(line, "motion_prompt", "") or "").strip()
    if custom:
        return f"{custom}. Smooth natural cinematic motion, {bible.lighting}, keep face and outfit consistent."
    shot_key = effective_shot_type(line, idx)
    cam = {
        "wide": "slow cinematic drone push forward, clouds and golden dust drifting",
        "medium": "gentle camera arc, character breathing, subtle head turn, cloth and hair swaying softly",
        "closeup": "delicate push-in on expressive blinking eyes, warm light shimmering on face",
        "action": "dynamic forward tracking shot, energetic heroic movement, flowing robes and glowing particles",
    }[shot_key]
    base = (line.image_prompt or line.text).strip()[:220]
    return f"{base}. {cam}. Keep character identity, face and attire steady, no morphing."


def hero_shot_indices(lines: list, max_clips: int = 3) -> list[int]:
    """Select the highest-impact shots to animate when using a limited GPU budget: hook, climax/action, payoff."""
    n = len(lines)
    if n == 0 or max_clips <= 0:
        return []
    if max_clips >= n:
        return list(range(n))
    picked: list[int] = [0]
    if max_clips >= 2 and n > 1:
        action_idxs = [i for i in range(1, n - 1) if (getattr(lines[i], "shot_type", "") or "").lower() == "action"]
        mid = action_idxs[0] if action_idxs else n // 2
        picked.append(mid)
    if max_clips >= 3 and n > 2 and (n - 1) not in picked:
        picked.append(n - 1)
    for i in range(n):
        if len(picked) >= max_clips:
            break
        if i not in picked:
            picked.append(i)
    return sorted(picked)


def sfx_cue(line, idx: int, total: int) -> str:
    """Return a subtle devotional SFX name ('bell'|'conch'|'whoosh'|'flute'|'wind'|'thunder'|'none')."""
    explicit = (getattr(line, "sfx", "") or "").strip().lower()
    if explicit in ("bell", "conch", "whoosh", "flute", "wind", "thunder", "none"):
        return explicit
    if idx == 0:
        return "bell"
    txt = f"{getattr(line, 'text', '')} {getattr(line, 'image_prompt', '')}".lower()
    for name, kws in SFX_KEYWORDS:
        if any(kw in txt for kw in kws):
            return name
    if idx == total - 1:
        return "bell"
    return "whoosh"


def synthesize_sfx(name: str, out_path: Path, dur: float = 1.4) -> Path | None:
    """Synthesize a clean, royalty-free devotional SFX clip using FFmpeg lavfi sources (zero external assets)."""
    if not name or name == "none":
        return None
    out_path.parent.mkdir(parents=True, exist_ok=True)
    d = max(0.4, min(dur, 4.0))
    filters: dict[str, list[str]] = {
        "bell": ["-f", "lavfi", "-i", f"sine=f=528:d={d:.2f}", "-f", "lavfi", "-i", f"sine=f=1056:d={d:.2f}",
                 "-filter_complex", f"[0:a]volume=0.22,afade=t=in:d=0.01,afade=t=out:st=0.05:d={d-0.05:.2f}[a];"
                 f"[1:a]volume=0.10,afade=t=in:d=0.01,afade=t=out:st=0.02:d={max(0.2, d*0.6):.2f}[b];"
                 "[a][b]amix=inputs=2:normalize=0"],
        "conch": ["-f", "lavfi", "-i", f"sine=f=196:d={d:.2f}", "-f", "lavfi", "-i", f"sine=f=392:d={d:.2f}",
                  "-filter_complex", f"[0:a]volume=0.18,afade=t=in:d=0.35,afade=t=out:st={max(0.4, d-0.5):.2f}:d=0.5[a];"
                  f"[1:a]volume=0.09,afade=t=in:d=0.4,afade=t=out:st={max(0.4, d-0.5):.2f}:d=0.5[b];"
                  "[a][b]amix=inputs=2:normalize=0,lowpass=f=900"],
        "flute": ["-f", "lavfi", "-i", f"sine=f=587:d={d:.2f}", "-filter_complex",
                  f"volume=0.16,vibrato=f=5:d=0.15,afade=t=in:d=0.18,afade=t=out:st={max(0.2, d-0.4):.2f}:d=0.4,lowpass=f=1600"],
        "wind": ["-f", "lavfi", "-i", f"anoisesrc=c=pink:d={d:.2f}:a=0.12", "-filter_complex",
                 f"bandpass=f=450:w=300,afade=t=in:d=0.25,afade=t=out:st={max(0.3, d-0.4):.2f}:d=0.4"],
        "thunder": ["-f", "lavfi", "-i", f"anoisesrc=c=brown:d={d:.2f}:a=0.28", "-filter_complex",
                    f"lowpass=f=160,afade=t=in:d=0.08,afade=t=out:st=0.2:d={max(0.2, d-0.2):.2f}"],
        "whoosh": ["-f", "lavfi", "-i", f"anoisesrc=c=pink:d={min(d, 0.7):.2f}:a=0.18", "-filter_complex",
                   f"bandpass=f=850:w=600,afade=t=in:d=0.12,afade=t=out:st=0.18:d={max(0.15, min(d, 0.7)-0.18):.2f}"],
    }
    args = filters.get(name)
    if not args:
        return None
    try:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args, "-ar", "44100", "-ac", "1", str(out_path)], check=True)
        return out_path
    except Exception as e:
        log.warning("sfx %s synthesis failed: %s", name, e)
        return None


def karaoke_chunks(text: str, dur: float, max_words: int = 4) -> list[tuple[float, str]]:
    """Build ASS karaoke-tagged chunks (gold active-word sweep) sized proportionally to word length."""
    words = [w for w in text.replace("{", "(").replace("}", ")").replace("\n", " ").split() if w]
    if not words:
        return [(max(dur, 0.1), "")]
    groups = [words[i:i + max_words] for i in range(0, len(words), max_words)]
    total_chars = sum(len(w) for w in words) or 1
    out: list[tuple[float, str]] = []
    for grp in groups:
        grp_chars = sum(len(w) for w in grp)
        grp_dur = max(0.2, dur * grp_chars / total_chars)
        k_parts = []
        for w in grp:
            cs = max(8, round(dur * 100 * len(w) / total_chars))
            k_parts.append(rf"{{\kf{cs}}}{w}")
        out.append((grp_dur, " ".join(k_parts)))
    return out


def extract_visual_bible_dict(data) -> dict | None:
    """Safely pull an optional `visual_bible` dict from an LLM script JSON response."""
    if isinstance(data, dict) and isinstance(data.get("visual_bible"), dict):
        return data["visual_bible"]
    return None
