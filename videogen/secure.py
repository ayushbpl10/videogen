"""Small security helpers."""
from __future__ import annotations

import os
import re

SECRET_PREFIXES = ("YOUTUBE_", "IG_", "OPENREELS_LLM_API_KEY")


def child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for third-party subprocesses (OpenReels / Node): everything except upload credentials."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(SECRET_PREFIXES[:2]) and k != SECRET_PREFIXES[2]}
    env.update(extra or {})
    return env


def safe_arg(text: str) -> str:
    """Make free text safe to pass as a positional CLI argument (never parsed as an option)."""
    return re.sub(r"^[\s\-]+", "", text.replace("\x00", "")) or "untitled"


def redact(text: str) -> str:
    return re.sub(r"(access_token|key|token|secret)=([^&\s'\"]+)", r"\1=***", text, flags=re.I)
