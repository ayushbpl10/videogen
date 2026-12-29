"""Hindi (and other non-English) narration with Gemini text-to-speech on the free tier.

Each line is one request. Models are tried in order; a model whose daily quota is exhausted is skipped for the rest
of the day (tracked in genvis_usage.json), per-minute 429s are waited out using the server's retry delay, and overload
(503) moves on to the next model. Output matches the Kokoro path: one 24 kHz mono WAV per line plus a short pause."""
from __future__ import annotations

import base64
import io
import logging
import os
import re
import time
import wave
from pathlib import Path

import requests

from .genvis import usage
from .longform import voice as _voice

log = logging.getLogger("videogen.gemini_tts")
URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
INTERACTIONS_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
DEFAULT_MODELS = ("gemini-3.8-flash-lite-tts", "gemini-3.8-flash-tts", "gemini-2.5-flash-preview-tts", "gemini-3.1-flash-tts-preview")
DEFAULT_VOICE = "Charon"
GEMINI_VOICES = {
    "Achernar", "Achird", "Algenib", "Algieba", "Alnilam", "Aoede", "Autonoe", "Callirrhoe", "Charon", "Despina",
    "Enceladus", "Erinome", "Fenrir", "Gacrux", "Iapetus", "Kore", "Laomedeia", "Leda", "Orus", "Puck", "Pulcherrima",
    "Rasalgethi", "Sadachbia", "Sadaltager", "Schedar", "Sulafat", "Umbriel", "Vindemiatrix", "Zephyr", "Zubenelgenubi",
}
DEFAULT_STYLE = "calm, warm, reverent storytelling voice at a natural, unhurried pace"
_last_call = 0.0


def models() -> list[str]:
    raw = os.getenv("GEMINI_TTS_MODELS")
    return [m.strip() for m in raw.split(",") if m.strip()] if raw else list(DEFAULT_MODELS)


def configured() -> bool:
    return bool(os.getenv("GOOGLE_API_KEY"))


def usable_models() -> list[str]:
    return [m for m in models() if not usage.is_exhausted(f"gemini-tts:{m}", "day")]


def decode(part: dict) -> bytes:
    """Gemini returns raw 16-bit PCM (2.5 models, 'audio/L16;rate=24000') or a ready WAV file (3.x models)."""
    data = base64.b64decode(part["data"])
    mime = part.get("mimeType", "")
    if "wav" in mime.lower() or data[:4] == b"RIFF":
        return data
    m = re.search(r"rate=(\d+)", mime)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(m.group(1)) if m else 24000)
        w.writeframes(data)
    return buf.getvalue()


def _error(r: requests.Response) -> tuple[str, float | None]:
    """(message, retry delay in seconds if the server gave one)."""
    try:
        err = r.json()
        err = (err[0] if err else {}) if isinstance(err, list) else err
        info = err.get("error") or {}
        msg = info.get("message", "")
        delay = next((d.get("retryDelay") for d in (info.get("details") or []) if isinstance(d, dict) and d.get("retryDelay")), None)
        sec = float(str(delay).rstrip("s")) if delay is not None else None
    except (ValueError, TypeError, AttributeError):
        msg, sec = r.text[:200], None
    return msg, sec


def _throttle() -> None:
    global _last_call
    wait = float(os.getenv("GEMINI_TTS_MIN_INTERVAL", "4")) - (time.time() - _last_call)
    if wait > 0:
        time.sleep(wait)
    _last_call = time.time()


def _extract_audio_part(data: dict, use_interactions: bool) -> dict | None:
    if use_interactions:
        steps = data.get("steps") or []
        audios = [c for s in steps if isinstance(s, dict) and s.get("type") == "model_output"
                  for c in (s.get("content") or []) if isinstance(c, dict) and c.get("type") == "audio" and c.get("data")]
        if audios:
            last = audios[-1]
            return {"data": last["data"], "mimeType": last.get("mime_type") or last.get("mimeType", "")}
        out = data.get("output_audio")
        if isinstance(out, dict) and out.get("data"):
            return {"data": out["data"], "mimeType": out.get("mime_type") or out.get("mimeType", "")}
        return None
    cands = data.get("candidates") or []
    parts = (cands[0].get("content") or {}).get("parts") or [] if cands else []
    if parts and isinstance(parts[0], dict) and "inlineData" in parts[0]:
        return parts[0]["inlineData"]
    return None


def synth_line(text: str, voice: str = DEFAULT_VOICE, style: str | None = None) -> bytes:
    """One line as WAV bytes. Raises RuntimeError when every model is exhausted or failing.
    Never prepends style instructions to the verbatim transcript text (prevents models from reading prompts aloud):
    Gemini 3.8 TTS uses the v1beta/interactions speech_metadata.style annotation; legacy models receive plain text."""
    if not configured():
        raise RuntimeError("GOOGLE_API_KEY is required for Gemini TTS")
    style_val = (DEFAULT_STYLE if style is None else style).strip().rstrip(":")
    last = "no Gemini TTS model available today"
    for model in usable_models():
        use_interactions = model.startswith("gemini-3.8-")
        if use_interactions:
            item: dict = {"type": "text", "text": text}
            if style_val:
                item["annotations"] = [{"type": "speech_metadata", "style": style_val}]
            url = INTERACTIONS_URL
            body = {
                "model": model,
                "input": [{"type": "user_input", "content": [item]}],
                "response_format": {"type": "audio"},
                "generation_config": {"speech_config": [{"voice": voice}]},
            }
        else:
            url = URL.format(model=model)
            body = {"contents": [{"parts": [{"text": text}]}],
                    "generationConfig": {"responseModalities": ["AUDIO"],
                                         "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}}}
        for attempt in range(3):
            _throttle()
            try:
                r = requests.post(url, headers={"x-goog-api-key": os.environ["GOOGLE_API_KEY"]}, json=body, timeout=120)
            except requests.RequestException as e:
                last = f"{model}: {e}"
                if attempt < 2:
                    time.sleep(min(2 * (attempt + 1), 10))
                    continue
                break
            if r.status_code == 200:
                try:
                    part = _extract_audio_part(r.json(), use_interactions)
                except (ValueError, AttributeError, TypeError):
                    part = None
                if part:
                    return decode(part)
                last = f"{model}: no audio in reply"
                break
            msg, delay = _error(r)
            last = f"{model}: HTTP {r.status_code} {msg[:160]}"
            if r.status_code == 429 and re.search(r"per ?day|daily|RPD|current quota|plan and billing", msg, re.I):
                usage.mark_exhausted(f"gemini-tts:{model}", "day")
                break
            if r.status_code == 429 and attempt < 2:
                time.sleep(min((delay or 20) + 1, 65))
                continue
            break
        log.warning("Gemini TTS model %s unavailable (%s); trying next", model, last)
    raise RuntimeError(f"Gemini TTS failed: {last}")


def synthesize(texts: list[str], voice: str, out_dir: Path, tail: float = 0.28, style: str | None = None) -> list[Path]:
    """One padded 24 kHz mono WAV per text, like longform.voice.synthesize."""
    out_dir.mkdir(parents=True, exist_ok=True)
    voice = voice if voice in GEMINI_VOICES else (os.getenv("GEMINI_TTS_VOICE") or DEFAULT_VOICE)
    log.info("synthesizing %d lines with Gemini TTS voice %s", len(texts), voice)
    padded = []
    for i, text in enumerate(texts):
        raw, dst = out_dir / f"{i:04d}.raw.wav", out_dir / f"{i:04d}.wav"
        raw.write_bytes(synth_line(text, voice, style))
        _voice._ff("-i", str(raw), "-af", f"apad=pad_dur={tail}", "-ar", str(_voice.SR), "-ac", "1", "-c:a", "pcm_f32le", str(dst))
        padded.append(dst)
    return padded
