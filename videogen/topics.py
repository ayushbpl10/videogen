"""Topics file loading, per-category option resolution and daily topic selection."""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

VISUALS = ("stock", "mixed", "ai")
PLATFORMS = ("youtube", "instagram", "tiktok")
UPLOAD_TARGETS = ("youtube", "instagram")

BUILTIN_DEFAULTS: dict[str, Any] = {
    "platform": "youtube",
    "visuals": "stock",
    "archetype": None,
    "pacing": None,
    "voice": "af_heart",
    "music": True,
    "upload": ["youtube", "instagram"],
    "direction": "",
    "hashtags": [],
    "cta": "send",
    "instagram_trial": False,
    "format": "short",
    "link": "",
    "kind": "main",
    "made_for_kids": False,
    "image_style": "epic cinematic illustration inspired by traditional Indian art, rich warm colors, dramatic lighting, "
                   "highly detailed, no text, no watermark",
}
FORMATS = ("short", "long")
KINDS = ("main", "cartoon")
LANGUAGES = ("en", "hi")
CTAS = ("send", "comment", "follow", "none")
ROTATABLE = ("archetype", "voice", "pacing")


@dataclass
class Job:
    category: str
    topic: str
    context: str = ""
    platform: str = "youtube"
    visuals: str = "stock"
    archetype: str | None = None
    pacing: str | None = None
    voice: str = "af_heart"
    music: bool = True
    upload: list[str] = field(default_factory=list)
    direction: str = ""
    hashtags: list[str] = field(default_factory=list)
    cta: str = "send"
    instagram_trial: bool = False
    format: str = "short"
    language: str = "hi"
    languages: list[str] = field(default_factory=lambda: ["hi"])
    link: str = ""
    image_style: str = ""
    kind: str = "main"
    made_for_kids: bool = False

    def validate(self) -> None:
        if self.visuals not in VISUALS:
            raise ValueError(f"visuals must be one of {VISUALS}, got {self.visuals!r}")
        if self.platform not in PLATFORMS:
            raise ValueError(f"platform must be one of {PLATFORMS}, got {self.platform!r}")
        if self.format not in FORMATS:
            raise ValueError(f"format must be one of {FORMATS}, got {self.format!r}")
        if self.language not in LANGUAGES or any(lang not in LANGUAGES for lang in self.languages):
            raise ValueError(f"language must be one of {LANGUAGES}, got {self.language!r} / {self.languages!r}")
        if self.format == "long" and self.language != "en":
            raise ValueError("long-form videos are English only for now")
        if self.kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}, got {self.kind!r}")
        if self.kind == "cartoon" and self.format == "long":
            raise ValueError("cartoons are vertical Shorts only")
        if self.cta not in CTAS:
            raise ValueError(f"cta must be one of {CTAS}, got {self.cta!r}")
        bad = [u for u in self.upload if u not in UPLOAD_TARGETS]
        if bad:
            raise ValueError(f"unknown upload targets {bad}; allowed: {UPLOAD_TARGETS}")


def load_topics(path: str | Path) -> dict[str, Any]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    cats = data.get("categories")
    if not isinstance(cats, dict) or not cats:
        raise ValueError(f"{path}: 'categories' must be a non-empty mapping")
    for name, cat in cats.items():
        if not isinstance(cat, dict) or not cat.get("topics"):
            raise ValueError(f"{path}: category {name!r} needs a non-empty 'topics' list")
    data.setdefault("defaults", {})
    return data


def _normalize_entry(entry: Any) -> dict[str, Any]:
    if isinstance(entry, str):
        return {"topic": entry}
    if isinstance(entry, dict) and entry.get("topic"):
        return dict(entry)
    raise ValueError(f"invalid topic entry: {entry!r}")


def build_job(
    cfg: dict[str, Any], category: str, entry: Any, overrides: dict[str, Any] | None = None, rotation: int = 0,
    chooser: Callable[[str, list], Any] | None = None,
) -> Job:
    """Precedence: CLI overrides > topic entry > category > file defaults > built-ins.

    `archetype`, `voice` and `pacing` may be lists; the item used is `rotation % len(list)` so a category
    does not look templated (YouTube's "inauthentic content" policy targets repetitive, template-like channels).
    A `chooser(dimension, options)` (see analytics.make_chooser) can replace plain round-robin.
    """
    cat = cfg["categories"].get(category, {})
    entry = _normalize_entry(entry)
    merged = dict(BUILTIN_DEFAULTS)
    for layer in (cfg.get("defaults", {}), {k: v for k, v in cat.items() if k != "topics"}, entry):
        merged.update({k: v for k, v in layer.items() if v is not None})
    merged.update({k: v for k, v in (overrides or {}).items() if v is not None})
    for key in ROTATABLE:
        if isinstance(merged[key], list):
            opts = merged[key]
            merged[key] = (chooser(key, opts) if chooser else opts[rotation % len(opts)]) if opts else None
    raw = merged.get("languages") or merged.get("language") or ("en" if merged.get("format") == "long" else "hi")
    languages = [str(x) for x in (raw if isinstance(raw, list) else [raw])]
    language = str(merged.get("language") or languages[0])
    if merged.get("format") == "long" and "language" not in (overrides or {}) and "language" not in entry and "language" not in cat:
        language, languages = "en", ["en"]
    job = Job(
        category=category,
        topic=str(merged["topic"]).strip(),
        context=str(merged.get("context") or "").strip(),
        platform=merged["platform"],
        visuals=merged["visuals"],
        archetype=merged["archetype"],
        pacing=merged["pacing"],
        voice=merged["voice"],
        music=bool(merged["music"]),
        upload=list(merged["upload"] or []),
        direction=str(merged.get("direction") or "").strip(),
        hashtags=[str(h).lstrip("#") for h in merged.get("hashtags") or []],
        cta=merged["cta"],
        language=language,
        languages=languages,
        instagram_trial=bool(merged["instagram_trial"]),
        format=merged["format"],
        link=str(merged.get("link") or ""),
        image_style=str(merged.get("image_style") or ""),
        kind=str(merged["kind"]),
        made_for_kids=bool(merged["made_for_kids"]),
    )
    if job.format == "long" or job.kind == "cartoon":      # long-form and the cartoon channel are YouTube only
        job.upload = [u for u in job.upload if u == "youtube"]
    job.validate()
    return job


class State:
    """Small JSON state file: rotation cursor, used topics, run history."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.data: dict[str, Any] = {"cursor": 0, "used": {}, "history": [], "pending": None}
        if self.path.exists():
            self.data.update(json.loads(self.path.read_text(encoding="utf-8")))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2)
        os.replace(tmp, self.path)

    def mark_used(self, category: str, topic: str) -> None:
        used = self.data["used"].setdefault(category, [])
        if topic not in used:
            used.append(topic)

    def add_history(self, record: dict[str, Any]) -> None:
        self.data["history"] = (self.data["history"] + [record])[-200:]


def pick_next(cfg: dict[str, Any], state: State, category: str | None = None) -> tuple[str, Any]:
    """Round-robin over categories; inside a category use the next unused topic (recycle when exhausted)."""
    names = list(cfg["categories"])
    if category is None:
        category = names[state.data["cursor"] % len(names)]
    elif category not in cfg["categories"]:
        raise KeyError(f"unknown category {category!r}; available: {names}")
    entries = cfg["categories"][category]["topics"]
    used = state.data["used"].get(category, [])
    unused = [e for e in entries if _normalize_entry(e)["topic"] not in used]
    if not unused:
        state.data["used"][category] = []
        unused = entries
    return category, unused[0]


def advance(cfg: dict[str, Any], state: State, category: str) -> None:
    names = list(cfg["categories"])
    state.data["cursor"] = (names.index(category) + 1) % len(names)
