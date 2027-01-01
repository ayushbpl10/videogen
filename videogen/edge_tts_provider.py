"""Microsoft Edge Neural Text-to-Speech (free, keyless, neural voices).

Provides high-quality neural narration with zero API keys and no monthly character limits.
Supports English (en-IN-PrabhatNeural, en-US-GuyNeural) and Hindi (hi-IN-MadhurNeural, hi-IN-SwaraNeural).
When Edge TTS fails or encounters unsupported characters, callers automatically fall back to Gemini TTS.
"""
from __future__ import annotations

import asyncio
import io
import logging
import os
import shutil
import tempfile
import time
from pathlib import Path

from .longform import voice as _voice

log = logging.getLogger("videogen.edge_tts")

DEFAULT_VOICE_HI = "hi-IN-MadhurNeural"
DEFAULT_VOICE_EN = "en-IN-PrabhatNeural"
VOICE_MAP = {
    "hi": DEFAULT_VOICE_HI,
    "en": DEFAULT_VOICE_EN,
}


def configured() -> bool:
    return os.getenv("EDGE_TTS_ENABLED", "true").lower() in ("1", "true", "yes")


def resolve_voice(voice: str, language: str = "hi") -> str:
    if voice and ("Neural" in voice or "-" in voice):
        return voice
    env_v = os.getenv("EDGE_TTS_VOICE", "").strip()
    if env_v and env_v.lower().startswith(f"{language.lower()}-"):
        return env_v
    return VOICE_MAP.get(language, DEFAULT_VOICE_EN)


def synth_line(text: str, voice: str) -> bytes:
    """Synthesize one line of text into MP3 bytes using Edge TTS."""
    if not configured():
        raise RuntimeError("Edge TTS is disabled via EDGE_TTS_ENABLED=false")
    try:
        import edge_tts
    except ImportError as e:
        raise RuntimeError("edge-tts library is not installed") from e

    async def _generate() -> bytes:
        communicate = edge_tts.Communicate(text, voice)
        buf = io.BytesIO()
        async for chunk in communicate.stream():
            if chunk.get("type") == "audio":
                buf.write(chunk.get("data", b""))
        val = buf.getvalue()
        if len(val) < 200:
            raise RuntimeError("Edge TTS returned no audio data")
        return val

    retries = max(1, int(os.getenv("EDGE_TTS_RETRIES", "5")))
    delay = max(0.0, float(os.getenv("EDGE_TTS_RETRY_DELAY", "1.0")))
    last: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            prev_loop = asyncio.get_event_loop()
        except RuntimeError:
            prev_loop = None
        loop = asyncio.new_event_loop()
        try:
            asyncio.set_event_loop(loop)
            return loop.run_until_complete(asyncio.wait_for(_generate(), timeout=30.0))
        except Exception as e:
            last = e
            if attempt < retries:
                wait = delay * attempt
                log.warning("Edge TTS attempt %d/%d failed for voice %s (%s); retrying in %.1fs",
                            attempt, retries, voice, e, wait)
                if wait > 0:
                    time.sleep(wait)
        finally:
            asyncio.set_event_loop(prev_loop)
            loop.close()
    raise RuntimeError(f"Edge TTS synthesis failed for voice {voice}: {last}") from last


def synthesize(texts: list[str], voice: str, out_dir: Path, tail: float = 0.28, language: str = "hi") -> list[Path]:
    """Produce one 24 kHz mono WAV per text line, matching the voice pipeline contract."""
    out_dir.mkdir(parents=True, exist_ok=True)
    voice_name = resolve_voice(voice, language)
    log.info("synthesizing %d lines with Edge TTS voice %s", len(texts), voice_name)
    padded = []
    for i, text in enumerate(texts):
        raw_mp3 = out_dir / f"{i:04d}.raw.mp3"
        dst_wav = out_dir / f"{i:04d}.wav"
        data = synth_line(text, voice_name)
        raw_mp3.write_bytes(data)
        _voice._ff("-i", str(raw_mp3), "-af", f"apad=pad_dur={tail}", "-ar", str(_voice.SR), "-ac", "1", "-c:a", "pcm_f32le", str(dst_wav))
        padded.append(dst_wav)
    return padded
