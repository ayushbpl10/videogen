"""Dual-mode audio pipeline for Course Studio: human narration.wav override first, then TTS.

Uses the exact batch contract of videogen's existing TTS providers:
  synthesize(texts: list[str], voice: str, out_dir: Path, ...) -> list[Path]
Caches per-scene WAV files (`audio/<scene_id>.wav`) so re-runs do not burn TTS quota.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path

from .pronunciation import normalize_for_tts
from .storyboard import Storyboard

log = logging.getLogger("videogen.course_studio.tts")
COURSE_TTS_STYLE = "clear, warm, confident software engineering instructor at a steady, natural pace"
EDGE_VOICE_FALLBACKS = ("en-US-GuyNeural", "en-IN-PrabhatNeural", "en-US-AriaNeural", "en-US-AndrewNeural")


@dataclass(frozen=True)
class AudioSegment:
    scene_id: str
    path: Path | None
    duration_sec: float
    source: str  # human_override | gemini_tts | elevenlabs | edge_tts | cached | estimated


def audio_duration_sec(path: Path) -> float | None:
    """Measure real audio duration supporting PCM int16 WAV, pcm_f32le WAV, and MP3."""
    if shutil.which("ffprobe"):
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            try:
                return float(proc.stdout.strip())
            except ValueError:
                pass
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as wf:
                frames = wf.getnframes()
                rate = wf.getframerate()
                return frames / float(rate) if rate else None
        except (wave.Error, OSError):
            return None
    return None


def wav_duration_sec(path: Path) -> float:
    return audio_duration_sec(path) or 0.0


def build_tts_script(storyboard: Storyboard) -> list[dict[str, str]]:
    """Return exact caption text alongside pronunciation-normalized TTS text per scene."""
    return [
        {
            "scene_id": scene.id,
            "title": scene.title,
            "caption_text": scene.narration,
            "tts_text": normalize_for_tts(scene.narration, extra_rules=storyboard.extra_pronunciations),
        }
        for scene in storyboard.scenes
    ]


def _cached_segments(storyboard: Storyboard, audio_dir: Path) -> list[AudioSegment] | None:
    cached: list[AudioSegment] = []
    for scene in storyboard.scenes:
        wav = audio_dir / f"{scene.id}.wav"
        if not wav.is_file() or wav.stat().st_size < 100:
            return None
        dur = audio_duration_sec(wav) or scene.estimated_duration_sec()
        cached.append(AudioSegment(scene_id=scene.id, path=wav, duration_sec=round(dur, 2), source="cached"))
    return cached


def _edge_voice_candidates() -> list[str]:
    primary = os.getenv("COURSE_EDGE_VOICE", "en-US-GuyNeural").strip()
    out = [primary] if primary else []
    for v in EDGE_VOICE_FALLBACKS:
        if v not in out:
            out.append(v)
    return out


def _call_provider(provider: str, texts: list[str], raw_dir: Path) -> list[Path]:
    if provider == "edge_tts":
        from .. import edge_tts_provider
        last_exc: Exception | None = None
        for voice in _edge_voice_candidates():
            try:
                return edge_tts_provider.synthesize(texts, voice, raw_dir, language="en")
            except Exception as exc:
                last_exc = exc
                log.warning("Edge TTS voice '%s' failed (%s); trying next voice", voice, exc)
        assert last_exc is not None
        raise last_exc
    if provider == "gemini_tts":
        from .. import gemini_tts
        voice = os.getenv("COURSE_GEMINI_VOICE", os.getenv("GEMINI_TTS_VOICE", "Charon"))
        return gemini_tts.synthesize(texts, voice, raw_dir, style=COURSE_TTS_STYLE)
    if provider == "elevenlabs":
        from .. import elevenlabs_tts
        voice = os.getenv("COURSE_ELEVENLABS_VOICE", os.getenv("ELEVENLABS_VOICE", "George"))
        return elevenlabs_tts.synthesize(texts, voice, raw_dir)
    raise ValueError(f"Unsupported TTS provider: {provider}")


def _fallback_chain(provider: str) -> list[str]:
    if provider == "edge_tts":
        return ["edge_tts", "gemini_tts", "elevenlabs"]
    if provider == "gemini_tts":
        return ["gemini_tts", "edge_tts", "elevenlabs"]
    if provider == "elevenlabs":
        return ["elevenlabs", "edge_tts", "gemini_tts"]
    return [provider]


def synthesize_lecture_audio(
    storyboard: Storyboard,
    output_dir: Path,
    *,
    provider: str = "estimate",
    human_override: Path | None = None,
) -> list[AudioSegment]:
    """Resolve narration audio per scene (human override -> cache -> TTS fallback chain -> estimate)."""
    if human_override and human_override.is_file():
        dur = audio_duration_sec(human_override) or storyboard.total_estimated_sec
        return [AudioSegment(scene_id="__full__", path=human_override, duration_sec=round(dur, 2), source="human_override")]

    if provider == "estimate":
        return [
            AudioSegment(scene_id=scene.id, path=None, duration_sec=scene.estimated_duration_sec(), source="estimated")
            for scene in storyboard.scenes
        ]

    audio_dir = output_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    cached = _cached_segments(storyboard, audio_dir)
    if cached is not None:
        return cached

    tts_items = build_tts_script(storyboard)
    texts = [it["tts_text"] for it in tts_items]
    for candidate in _fallback_chain(provider):
        raw_dir = audio_dir / "_raw"
        try:
            wav_paths = _call_provider(candidate, texts, raw_dir)
            if len(wav_paths) != len(storyboard.scenes):
                raise RuntimeError(f"Provider '{candidate}' returned {len(wav_paths)} files for {len(storyboard.scenes)} scenes")
            segments: list[AudioSegment] = []
            for scene, src_wav in zip(storyboard.scenes, wav_paths):
                dst_wav = audio_dir / f"{scene.id}.wav"
                shutil.copy2(src_wav, dst_wav)
                dur = audio_duration_sec(dst_wav) or scene.estimated_duration_sec()
                segments.append(AudioSegment(scene_id=scene.id, path=dst_wav, duration_sec=round(dur, 2), source=candidate))
            shutil.rmtree(raw_dir, ignore_errors=True)
            return segments
        except Exception as exc:
            shutil.rmtree(raw_dir, ignore_errors=True)
            log.warning("TTS provider '%s' failed for %s (%s); trying next fallback", candidate, storyboard.lecture_id, exc)

    log.warning("All TTS providers failed for %s; falling back to silent estimate", storyboard.lecture_id)
    return [
        AudioSegment(scene_id=scene.id, path=None, duration_sec=scene.estimated_duration_sec(), source="estimated")
        for scene in storyboard.scenes
    ]
