"""Small security helpers."""
from __future__ import annotations

import os
import re

# Credentials the OpenReels / Node subprocesses never need: upload tokens and the key of the LLM used only by our own code.
STRIPPED_PREFIXES = ("YOUTUBE_", "CARTOON_YOUTUBE_", "IG_", "CLOUDFLARE_", "KAGGLE_")
STRIPPED_NAMES = {"OPENREELS_LLM_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY", "ELEVENLABS_API_KEY",
                  "NEREO_API_KEY", "HF_TOKEN", "DASHBOARD_TOKEN"}


def child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for third-party subprocesses (OpenReels / Node): everything except credentials they do not use."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(STRIPPED_PREFIXES) and k not in STRIPPED_NAMES}
    env.update(extra or {})
    return env


def safe_arg(text: str) -> str:
    """Make free text safe to pass as a positional CLI argument (never parsed as an option)."""
    return re.sub(r"^[\s\-]+", "", text.replace("\x00", "")) or "untitled"


def redact(text: str) -> str:
    return re.sub(r"(access_token|key|token|secret)=([^&\s'\"]+)", r"\1=***", text, flags=re.I)
