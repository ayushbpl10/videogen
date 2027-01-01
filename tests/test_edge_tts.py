"""Unit tests for Edge Neural TTS provider."""
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from videogen import edge_tts_provider
from videogen import nativeshort as ns


def test_configured_and_resolve_voice(monkeypatch):
    assert edge_tts_provider.configured()
    monkeypatch.setenv("EDGE_TTS_ENABLED", "false")
    assert not edge_tts_provider.configured()

    monkeypatch.setenv("EDGE_TTS_ENABLED", "true")
    # explicit voice
    assert edge_tts_provider.resolve_voice("hi-IN-SwaraNeural") == "hi-IN-SwaraNeural"
    assert edge_tts_provider.resolve_voice("en-US-GuyNeural") == "en-US-GuyNeural"
    # default voice per language
    assert edge_tts_provider.resolve_voice("", "hi") == "hi-IN-MadhurNeural"
    assert edge_tts_provider.resolve_voice("", "en") == "en-IN-PrabhatNeural"
    # env override applies only when locale matches (prevents Hindi voice on English scripts)
    monkeypatch.setenv("EDGE_TTS_VOICE", "hi-IN-SwaraNeural")
    assert edge_tts_provider.resolve_voice("", "hi") == "hi-IN-SwaraNeural"
    assert edge_tts_provider.resolve_voice("", "en") == "en-IN-PrabhatNeural"


def test_synth_line_disabled(monkeypatch):
    monkeypatch.setenv("EDGE_TTS_ENABLED", "false")
    with pytest.raises(RuntimeError, match="disabled via EDGE_TTS_ENABLED"):
        edge_tts_provider.synth_line("text", "voice")


def test_synth_line_missing_library(monkeypatch):
    monkeypatch.setenv("EDGE_TTS_ENABLED", "true")
    real_import = __import__

    def fake_import(name, *args, **kwargs):
        if name == "edge_tts":
            raise ImportError("no edge_tts")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", fake_import)
    with pytest.raises(RuntimeError, match="edge-tts library is not installed"):
        edge_tts_provider.synth_line("text", "voice")


def test_synth_line_success_and_empty(monkeypatch):
    monkeypatch.setenv("EDGE_TTS_ENABLED", "true")
    monkeypatch.setenv("EDGE_TTS_RETRIES", "2")
    sleeps = []
    monkeypatch.setattr(edge_tts_provider.time, "sleep", sleeps.append)

    # Mock edge_tts module and Communicate
    mod = types.ModuleType("edge_tts")

    class FakeCommunicate:
        def __init__(self, text, voice):
            self.text = text
            self.voice = voice

        async def stream(self):
            if "empty" in self.text:
                yield {"type": "not_audio", "data": b""}
            elif "fail" in self.text:
                raise ValueError("stream failed")
            else:
                yield {"type": "audio", "data": b"ID3" + b"x" * 250}

    mod.Communicate = FakeCommunicate
    monkeypatch.setitem(sys.modules, "edge_tts", mod)

    audio = edge_tts_provider.synth_line("hello", "voice")
    assert audio.startswith(b"ID3") and len(audio) > 200

    # empty audio raises
    with pytest.raises(RuntimeError, match="returned no audio"):
        edge_tts_provider.synth_line("empty", "voice")

    # exception in stream raises
    with pytest.raises(RuntimeError, match="synthesis failed"):
        edge_tts_provider.synth_line("fail", "voice")
    assert len(sleeps) == 2


def test_synth_line_retries_transient_error(monkeypatch):
    monkeypatch.setenv("EDGE_TTS_ENABLED", "true")
    monkeypatch.setenv("EDGE_TTS_RETRIES", "3")
    monkeypatch.setenv("EDGE_TTS_RETRY_DELAY", "0.5")
    sleeps = []
    monkeypatch.setattr(edge_tts_provider.time, "sleep", sleeps.append)

    calls = {"n": 0}
    mod = types.ModuleType("edge_tts")

    class FlakyCommunicate:
        def __init__(self, text, voice):
            self.text = text

        async def stream(self):
            calls["n"] += 1
            if calls["n"] < 3:
                raise ConnectionError("close code 1006")
            yield {"type": "audio", "data": b"ID3" + b"y" * 250}

    mod.Communicate = FlakyCommunicate
    monkeypatch.setitem(sys.modules, "edge_tts", mod)

    audio = edge_tts_provider.synth_line("retry me", "hi-IN-MadhurNeural")
    assert audio.startswith(b"ID3")
    assert calls["n"] == 3 and sleeps == [0.5, 1.0]


def test_synthesize_produces_padded_wavs(monkeypatch, tmp_path):
    monkeypatch.setattr(edge_tts_provider, "synth_line", lambda text, voice: b"mp3data")
    ff_calls = []
    monkeypatch.setattr(edge_tts_provider._voice, "_ff", lambda *args: ff_calls.append(args))

    out = edge_tts_provider.synthesize(["line 1", "line 2"], "voice", tmp_path / "tts")
    assert len(out) == 2
    assert (tmp_path / "tts" / "0000.raw.mp3").read_bytes() == b"mp3data"
    assert (tmp_path / "tts" / "0001.raw.mp3").read_bytes() == b"mp3data"
    assert len(ff_calls) == 2


def test_nativeshort_tts_uses_edge_tts(monkeypatch, tmp_path):
    monkeypatch.setenv("HINDI_TTS", "edge_tts")
    monkeypatch.setattr(edge_tts_provider, "configured", lambda: True)
    monkeypatch.setattr(edge_tts_provider, "synthesize", lambda texts, voice, out: [tmp_path / "1.wav"])

    wavs, provider = ns._tts("hi", ["line 1"], "voice", tmp_path)
    assert provider == "edge_tts" and len(wavs) == 1
