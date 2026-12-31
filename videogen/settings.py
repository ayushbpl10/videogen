"""Editable, non-secret runtime settings. Values live in DATA_DIR/settings.json and are applied to os.environ at
startup and immediately when saved from the dashboard, so the next run uses them. Secrets (API keys, tokens) are never
stored or shown here; they stay in .env. Settings marked `restart` are only read when the scheduler starts."""
from __future__ import annotations

import json
import math
import os
import threading
from dataclasses import dataclass
from pathlib import Path

from .secure import atomic_write

_LOCK = threading.Lock()


@dataclass(frozen=True)
class Setting:
    key: str
    label: str
    group: str
    kind: str                       # str | int | float | bool | choice
    default: str
    help: str = ""
    choices: tuple[str, ...] = ()
    lo: float | None = None
    hi: float | None = None
    restart: bool = False


SPEC: tuple[Setting, ...] = (
    Setting("SCHEDULE_CRON", "Daily run (cron)", "Schedule", "str", "0 9 * * *", "5-field cron: minute hour day month weekday", restart=True),
    Setting("TZ", "Timezone", "Schedule", "str", "UTC", "IANA name, e.g. UTC or Asia/Kolkata", restart=True),
    Setting("RUN_EVERY_DAYS", "Make a video every N days", "Schedule", "int", "1", "2 = every other day (the schedule above fires daily; days in between are skipped)", lo=1, hi=30),
    Setting("CARTOON_ENABLED", "Run the cartoon channel", "Schedule", "bool", "true", "Needs CARTOON_YOUTUBE_* login; restart to (un)schedule", restart=True),
    Setting("CARTOON_SCHEDULE_CRON", "Cartoon run (cron)", "Schedule", "str", "0 15 * * *", "Separate from the main daily run", restart=True),
    Setting("CARTOON_RUN_EVERY_DAYS", "Cartoon every N days", "Schedule", "int", "1", lo=1, hi=30),
    Setting("RUN_UNTIL_EXHAUSTED", "Run until daily quota exhausted", "Schedule", "bool", "true", "Keep generating videos each day until quotas are exhausted"),
    Setting("MAX_VIDEOS_PER_DAY", "Daily video limit ceiling", "Schedule", "int", "10", "Maximum number of videos to produce per day before stopping", lo=1, hi=50),
    Setting("ANALYTICS_CRON", "Analytics collection (cron)", "Schedule", "str", "0 */12 * * *", restart=True),
    Setting("RUN_ON_START", "Run once when the scheduler starts", "Schedule", "bool", "false", restart=True),
    Setting("MAX_RETRIES", "Retries after a failed run", "Schedule", "int", "2", lo=0, hi=10),
    Setting("RETRY_DELAY_MINUTES", "Minutes between retries", "Schedule", "int", "30", lo=1, hi=720),
    Setting("YOUTUBE_PRIVACY", "YouTube privacy", "Uploads", "choice", "public", "Unaudited API projects are locked to private by YouTube",
            choices=("public", "unlisted", "private")),
    Setting("YOUTUBE_SYNTHETIC_DISCLOSURE", "Declare AI-generated media", "Uploads", "bool", "true", "YouTube altered/synthetic content label"),
    Setting("YOUTUBE_CAPTIONS", "Upload SRT captions (long-form)", "Uploads", "bool", "false", "Needs the broad youtube.force-ssl scope"),
    Setting("YOUTUBE_CATEGORY_ID", "YouTube category id", "Uploads", "str", "27", "27 = Education, 22 = People & Blogs"),
    Setting("IG_TRIAL_STRATEGY", "Instagram trial graduation", "Uploads", "choice", "SS_PERFORMANCE", choices=("SS_PERFORMANCE", "MANUAL")),
    Setting("FACT_CHECK", "Fact-check narration", "Generation", "bool", "true", "Rewrites unsupported claims against the sources"),
    Setting("STOCK_VERIFY", "Verify stock clips with an LLM", "Generation", "bool", "false", "Costs extra LLM calls per video"),
    Setting("TEXT_LLM_PROVIDER", "Text LLM order", "Generation", "choice", "auto", "auto = Groq, then Gemini, then OpenRouter", choices=("auto", "groq", "gemini", "openrouter")),
    Setting("IMAGE_CHECK", "Verify each image matches its story", "Safety", "bool", "true", "A vision model scores every illustration; weak ones are redrawn once"),
    Setting("IMAGE_MIN_SCORE", "Minimum image score (0-10)", "Safety", "int", "7", lo=1, hi=10),
    Setting("IMAGE_CHECK_ROUNDS", "Redraw attempts for weak images", "Safety", "int", "1", lo=0, hi=2),
    Setting("SAFETY_REVIEW", "Content safety review", "Safety", "bool", "true", "Checks script, image ideas, title and description; failures are held, never uploaded"),
    Setting("SAFETY_FAIL_OPEN", "Publish if the reviewer is down", "Safety", "bool", "false", "Off = the run fails and retries instead of publishing unreviewed content"),
    Setting("SAFETY_FIX_ROUNDS", "Rewrite attempts before holding", "Safety", "int", "2", lo=0, hi=4),
    Setting("VIDEO_CHECK", "Verify final video audio & visual relevance", "Safety", "bool", "true", "Checks audio stream, sync, and audio-to-visual relevance before upload"),
    Setting("VIDEO_CHECK_MIN_SCORE", "Minimum video QA score (0-10)", "Safety", "int", "6", lo=1, hi=10),
    Setting("VIDEO_PUBLISH_MIN_SCORE", "Publish gate minimum score (0-100)", "Safety", "int", "75", "Composite score across Audio (35), Video (35), Output (20), Polish (10)", lo=40, hi=100),
    Setting("MAX_VIDEO_QUALITY_CYCLES", "Max review-and-fix retry cycles", "Safety", "int", "4", "Repeats targeted fixes until the video clears the publish score gate", lo=1, hi=6),
    Setting("VIDEO_CHECK_FAIL_OPEN", "Publish if video QA API is unavailable", "Safety", "bool", "true", "Deterministic audio/sync checks always block broken videos"),
    Setting("DISCLAIMER", "Add the disclaimer to descriptions and captions", "Safety", "bool", "true"),
    Setting("HINDI_TTS", "Hindi narration order", "Generation", "choice", "elevenlabs,gemini,edge_tts",
            "The next provider takes over if one is out of credits",
            choices=("elevenlabs,gemini,edge_tts", "gemini,edge_tts,elevenlabs", "edge_tts", "elevenlabs,gemini", "gemini,elevenlabs")),
    Setting("ELEVENLABS_VOICE", "ElevenLabs voice (built-in name or id)", "Generation", "str", "George", "George, Brian, Daniel, Bill, Adam, Eric, Chris (male); Alice, Sarah, Lily (female)"),
    Setting("ELEVENLABS_MODEL", "ElevenLabs model", "Generation", "choice", "eleven_multilingual_v2", "Flash/Turbo use half the credits, lower quality",
            choices=("eleven_multilingual_v2", "eleven_flash_v2_5", "eleven_turbo_v2_5")),
    Setting("GEMINI_TTS_VOICE", "Hindi narration voice (Gemini TTS)", "Generation", "choice", "Charon", "Charon/Orus = steady male, Kore/Leda = female",
            choices=("Charon", "Orus", "Fenrir", "Puck", "Kore", "Leda", "Aoede", "Sulafat")),
    Setting("EDGE_TTS_ENABLED", "Use Edge Neural TTS", "Generation", "bool", "true", "Free, keyless neural TTS failover"),
    Setting("EDGE_TTS_VOICE", "Edge TTS voice", "Generation", "choice", "hi-IN-MadhurNeural", choices=("hi-IN-MadhurNeural", "hi-IN-SwaraNeural", "en-IN-PrabhatNeural", "en-US-GuyNeural")),
    Setting("MAX_LANGUAGE_VARIANTS", "Extra language versions per day", "Schedule", "int", "3", "How many other-language videos may follow a topic", lo=0, hi=5),
    Setting("EPIC_ARCHETYPE", "Default epic storytelling mode", "Generation", "choice", "auto", "Narrative tension style",
            choices=("auto", "dharma_sankat", "shaap_vardaan", "veer_gatha", "rahasya_bodh")),
    Setting("LEARN_FROM_ANALYTICS", "Learn styles from analytics", "Generation", "bool", "true"),
    Setting("LONGFORM_MINUTES", "Long-form target minutes", "Generation", "int", "8", lo=3, hi=15),
    Setting("LONGFORM_RES", "Long-form resolution", "Generation", "choice", "1280x720", choices=("1280x720", "1920x1080")),
    Setting("GENVIS_ORDER", "Image provider order", "Visuals", "choice", "cloudflare,pollinations,nereo,kaggle",
            "The next provider takes over when one is exhausted",
            choices=("cloudflare,pollinations,nereo,kaggle", "cloudflare,pollinations,kaggle", "cloudflare,kaggle", "pollinations,cloudflare,kaggle", "cloudflare", "pollinations", "nereo", "kaggle")),
    Setting("POLLINATIONS_ENABLED", "Use Pollinations free AI images", "Visuals", "bool", "true", "Free, fast cloud images when Cloudflare quota is used"),
    Setting("POLLINATIONS_MODEL", "Pollinations image model", "Visuals", "choice", "turbo", choices=("turbo", "flux")),
    Setting("NEREO_DAILY_BUDGET_USD", "Nereo daily budget (USD)", "Visuals", "float", "0.50", "Cap on daily fast image failover spend", lo=0.0, hi=10.0),
    Setting("NEREO_IMAGE_MODEL", "Nereo image model", "Visuals", "choice", "alibaba/z-image/text-to-image", choices=("alibaba/z-image/text-to-image", "bfl/flux-3-klein/text-to-image", "alibaba/qwen-image-3.0/text-to-image")),
    Setting("GENVIS_MOTION", "Generate motion clips (Kaggle)", "Visuals", "bool", "true"),
    Setting("CF_DAILY_NEURONS", "Cloudflare daily neuron ceiling", "Visuals", "int", "9000", "Cloudflare's own free limit is 10000", lo=500, hi=10000),
    Setting("CF_MAX_SIDE", "Shorts image long side (px)", "Visuals", "int", "1152", lo=512, hi=1536),
    Setting("KAGGLE_ENABLED", "Use Kaggle GPU", "Visuals", "bool", "true"),
    Setting("KAGGLE_WEEKLY_HOURS", "Kaggle weekly GPU cap (hours)", "Visuals", "float", "25", lo=0, hi=30),
    Setting("KAGGLE_RESERVE_HOURS", "Kaggle hours never used", "Visuals", "float", "2", lo=0, hi=30),
    Setting("KAGGLE_HERO_CLIPS", "Motion clips per long video", "Visuals", "int", "2", lo=0, hi=6),
    Setting("SHORT_ANIMATE_MODE", "Short character animation mode", "Visuals", "choice", "hero", "hero = animate hook/climax/payoff, all = every shot, off = Ken Burns only", choices=("hero", "all", "off")),
    Setting("SHORT_HERO_CLIPS", "Animated hero clips per Short", "Visuals", "int", "3", lo=0, hi=10),
    Setting("CHARACTER_SHEETS_ENABLED", "Cache character reference sheets", "Visuals", "bool", "true", "Reuse approved character portraits across shots and episodes"),
    Setting("CHARACTER_CONSISTENCY_GEMINI", "Use Gemini reference-image frames", "Visuals", "bool", "false", "Lock character faces via Gemini image editing when enabled"),
    Setting("MULTIVOICE_ENABLED", "Multi-voice character dialogue", "Generation", "bool", "false", "Use distinct voices for narrator vs goddess/character dialogue"),
    Setting("KARAOKE_CAPTIONS", "Word-by-word gold karaoke captions", "Visuals", "bool", "true", "Highlight each spoken Devanagari word as it is narrated"),
    Setting("SHORT_SFX_ENABLED", "Procedural devotional SFX cues", "Generation", "bool", "true", "Layer subtle bell/conch/flute/wind/whoosh transitions"),
    Setting("SHORT_XFADE_SEC", "Scene dissolve duration (s)", "Visuals", "float", "0.22", lo=0.0, hi=0.6),
)
BY_KEY = {s.key: s for s in SPEC}


def _path() -> Path:
    return Path(os.getenv("DATA_DIR", "/data")) / "settings.json"


def load() -> dict[str, str]:
    try:
        raw = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: str(v) for k, v in raw.items() if k in BY_KEY} if isinstance(raw, dict) else {}


def apply() -> None:
    """Make saved overrides the process environment (called at startup and after every save)."""
    for k, v in load().items():
        os.environ[k] = v


def validate(key: str, value) -> str:
    s = BY_KEY.get(key)
    if s is None:
        raise ValueError(f"unknown setting {key!r}")
    v = str(value).strip()
    if s.kind == "bool":
        if v.lower() not in ("true", "false", "1", "0", "yes", "no"):
            raise ValueError(f"{key}: expected true/false")
        return "true" if v.lower() in ("true", "1", "yes") else "false"
    if s.kind == "choice":
        if v not in s.choices:
            raise ValueError(f"{key}: must be one of {', '.join(s.choices)}")
        return v
    if s.kind in ("int", "float"):
        try:
            n = int(v) if s.kind == "int" else float(v)
        except ValueError:
            raise ValueError(f"{key}: expected a number") from None
        if math.isnan(n) or math.isinf(n):
            raise ValueError(f"{key}: expected a finite number")
        if (s.lo is not None and n < s.lo) or (s.hi is not None and n > s.hi):
            raise ValueError(f"{key}: must be between {s.lo} and {s.hi}")
        return str(n)
    if not v or len(v) > 100 or any(c in v for c in "\n\r\0"):
        raise ValueError(f"{key}: expected a short single-line value")
    if key in ("SCHEDULE_CRON", "CARTOON_SCHEDULE_CRON", "ANALYTICS_CRON"):
        from apscheduler.triggers.cron import CronTrigger
        try:
            CronTrigger.from_crontab(v)
        except ValueError as e:
            raise ValueError(f"{key}: invalid cron ({e})") from None
    return v


def save(updates: dict) -> dict[str, str]:
    """Validate everything first (all-or-nothing), then persist and apply. An empty value resets a key to its default."""
    clean: dict[str, str | None] = {}
    for k, v in updates.items():
        if k not in BY_KEY:
            raise ValueError(f"unknown setting {k!r}")
        clean[k] = None if str(v).strip() == "" else validate(k, v)
    with _LOCK:
        cur = load()
        for k, v in clean.items():
            if v is None:
                cur.pop(k, None)
                os.environ.pop(k, None)
            else:
                cur[k] = v
        p = _path()
        atomic_write(p, json.dumps(cur, indent=2))
        apply()
    return cur


def snapshot() -> list[dict]:
    over = load()
    return [{"key": s.key, "label": s.label, "group": s.group, "kind": s.kind, "default": s.default, "help": s.help,
             "choices": list(s.choices), "restart": s.restart, "overridden": s.key in over,
             "value": os.getenv(s.key, s.default)} for s in SPEC]
