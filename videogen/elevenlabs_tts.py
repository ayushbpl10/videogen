"""ElevenLabs narration (multilingual v2 speaks Hindi well). Free plan: 10,000 credits a month, built-in voices only, and
published audio must be attributed to ElevenLabs ("elevenlabs.io" in the title) with no commercial use; see attribute().

Credits are checked before a video is voiced: if the month's balance cannot cover the whole script nothing is spent and the
caller falls back to Gemini TTS, so a video never ends up half in one voice."""
from __future__ import annotations

import io
import logging
import os
import re
import time
import wave
from pathlib import Path

import requests

from .longform import voice as _voice

log = logging.getLogger("videogen.elevenlabs")
BASE = "https://api.elevenlabs.io/v1"
DEFAULT_VOICE = "George"
DEFAULT_MODEL = "eleven_multilingual_v2"
SUFFIX = " | elevenlabs.io"
_CACHE: dict = {"sub": (0.0, None), "voices": (0.0, None)}


def configured() -> bool:
    return bool(os.getenv("ELEVENLABS_API_KEY"))


def _headers() -> dict[str, str]:
    return {"xi-api-key": os.environ["ELEVENLABS_API_KEY"]}


def _cached(key: str, fetch):
    at, val = _CACHE[key]
    if time.time() - at > 600:
        try:
            val = fetch()
        except Exception as e:
            log.warning("ElevenLabs %s lookup failed: %s", key, e)
            return None
        _CACHE[key] = (time.time(), val)
    return val


def subscription() -> dict | None:
    def fetch():
        r = requests.get(f"{BASE}/user/subscription", headers=_headers(), timeout=30)
        r.raise_for_status()
        return r.json()
    return _cached("sub", fetch)


def remaining() -> int | None:
    """Credits left this month, or None when the account cannot be read."""
    s = subscription()
    return None if s is None else max(int(s.get("character_limit") or 0) - int(s.get("character_count") or 0), 0)


def cost(texts: list[str]) -> int:
    """Credits a script will use: 1 per character, half for the Flash/Turbo models."""
    per = 0.5 if re.search(r"flash|turbo", os.getenv("ELEVENLABS_MODEL", DEFAULT_MODEL)) else 1.0
    return int(sum(len(t) for t in texts) * per) + 1


def attribution_needed() -> bool:
    """True unless the account is on a paid plan (unknown counts as free: the safe side)."""
    s = subscription()
    return s is None or s.get("tier", "free") == "free"


def attribute(title: str, limit: int = 95) -> str:
    """The free plan requires 'elevenlabs.io' in the title of published content."""
    if "elevenlabs.io" in title.lower():
        return title
    return title[:limit - len(SUFFIX)].rstrip() + SUFFIX


def resolve_voice(name: str) -> str:
    """A voice id from an id or a name prefix ('George' finds 'George - Warm, Captivating Storyteller')."""
    if re.fullmatch(r"[A-Za-z0-9]{20}", name):
        return name

    def fetch():
        r = requests.get(f"{BASE}/voices", headers=_headers(), timeout=30)
        r.raise_for_status()
        return {v["name"].lower(): v["voice_id"] for v in r.json()["voices"]}
    voices = _cached("voices", fetch) or {}
    for full, vid in voices.items():
        if full.startswith(name.lower()):
            return vid
    raise RuntimeError(f"ElevenLabs voice {name!r} not found (use a built-in voice name or a voice id)")


def _pick_voice(voice: str) -> str:
    """Kokoro-style names (af_heart) mean 'not chosen': use the configured ElevenLabs voice."""
    chosen = voice if voice and not re.fullmatch(r"[a-z]{2}_[a-z]+", voice) else (os.getenv("ELEVENLABS_VOICE") or DEFAULT_VOICE)
    return resolve_voice(chosen)


def synth_line(text: str, voice_id: str) -> bytes:
    """One line as 24 kHz mono 16-bit PCM."""
    r = requests.post(f"{BASE}/text-to-speech/{voice_id}", headers={**_headers(), "Content-Type": "application/json"},
                      params={"output_format": "pcm_24000"}, timeout=120,
                      json={"text": text, "model_id": os.getenv("ELEVENLABS_MODEL", DEFAULT_MODEL),
                            "voice_settings": {"stability": 0.5, "similarity_boost": 0.75, "style": 0.15}})
    if r.status_code != 200:
        raise RuntimeError(f"ElevenLabs HTTP {r.status_code}: {r.text[:160]}")
    return r.content


def synthesize(texts: list[str], voice: str, out_dir: Path, tail: float = 0.28) -> list[Path]:
    """One padded 24 kHz WAV per text. Refuses (spending nothing) if the month's credits cannot cover the whole script."""
    left, need = remaining(), cost(texts)
    if left is not None and left < need:
        raise RuntimeError(f"ElevenLabs has {left} credits left this month, this script needs {need}")
    out_dir.mkdir(parents=True, exist_ok=True)
    voice_id = _pick_voice(voice)
    log.info("synthesizing %d lines with ElevenLabs (%s credits, %s left)", len(texts), need, left)
    padded = []
    synthesized = False
    try:
        for i, text in enumerate(texts):
            raw, dst = out_dir / f"{i:04d}.raw.wav", out_dir / f"{i:04d}.wav"
            buf = io.BytesIO()
            with wave.open(buf, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(24000)
                w.writeframes(synth_line(text, voice_id))
                synthesized = True
            raw.write_bytes(buf.getvalue())
            _voice._ff("-i", str(raw), "-af", f"apad=pad_dur={tail}", "-ar", str(_voice.SR), "-ac", "1", "-c:a", "pcm_f32le", str(dst))
            padded.append(dst)
    finally:
        if synthesized:
            _CACHE["sub"] = (0.0, None)         # the balance changed: look it up again next time
    return padded
