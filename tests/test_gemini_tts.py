import base64
import io
import wave
from unittest.mock import MagicMock

import pytest

from videogen import gemini_tts as g
from videogen.genvis import usage


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("GOOGLE_API_KEY", "k")
    monkeypatch.setenv("GEMINI_TTS_MIN_INTERVAL", "0")
    monkeypatch.delenv("GEMINI_TTS_MODELS", raising=False)
    monkeypatch.setattr(g.time, "sleep", lambda s: None)


def wav_bytes(frames=24000, rate=24000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x01\x00" * frames)
    return buf.getvalue()


def ok(part):
    r = MagicMock(status_code=200)
    r.json.return_value = {"candidates": [{"content": {"parts": [part]}}]}
    return r


def err(code, msg="", details=None, as_list=False):
    r = MagicMock(status_code=code, text=msg)
    body = {"error": {"message": msg, "details": details or []}}
    r.json.return_value = [body] if as_list else body
    return r


def test_decode_pcm_and_wav():
    pcm = b"\x02\x00" * 12000
    out = g.decode({"data": base64.b64encode(pcm).decode(), "mimeType": "audio/L16;codec=pcm;rate=16000"})
    with wave.open(io.BytesIO(out)) as w:
        assert w.getframerate() == 16000 and w.getnframes() == 12000
    out = g.decode({"data": base64.b64encode(pcm).decode(), "mimeType": "audio/L16"})            # no rate: 24 kHz default
    with wave.open(io.BytesIO(out)) as w:
        assert w.getframerate() == 24000
    ready = wav_bytes()
    assert g.decode({"data": base64.b64encode(ready).decode(), "mimeType": "audio/wav"}) == ready
    assert g.decode({"data": base64.b64encode(ready).decode(), "mimeType": ""}) == ready          # sniffed by RIFF header


def test_models_configured_and_usable(monkeypatch):
    assert g.models()[0] == "gemini-3.8-flash-lite-tts" and g.configured()
    monkeypatch.setenv("GEMINI_TTS_MODELS", "a, b")
    assert g.models() == ["a", "b"]
    usage.mark_exhausted("gemini-tts:a", "day")
    assert g.usable_models() == ["b"]
    monkeypatch.delenv("GOOGLE_API_KEY")
    assert not g.configured()
    with pytest.raises(RuntimeError, match="GOOGLE_API_KEY"):
        g.synth_line("x")


def test_error_parsing_variants():
    assert g._error(err(429, "slow", [{"retryDelay": "17s"}])) == ("slow", 17.0)
    assert g._error(err(429, "slow", as_list=True)) == ("slow", None)
    bad = MagicMock(text="raw body")
    bad.json.side_effect = ValueError
    assert g._error(bad) == ("raw body", None)
    odd = MagicMock(text="x")
    odd.json.return_value = "not a dict"
    assert g._error(odd) == ("x", None)


def test_synth_line_success_sends_voice_and_style(monkeypatch):
    monkeypatch.setenv("GEMINI_TTS_MODELS", "gemini-2.5-flash-preview-tts")
    post = MagicMock(return_value=ok({"inlineData": {"data": base64.b64encode(wav_bytes()).decode(), "mimeType": "audio/wav"}}))
    monkeypatch.setattr(g.requests, "post", post)
    out = g.synth_line("नमस्ते", "Kore")
    assert out[:4] == b"RIFF"
    body = post.call_args.kwargs["json"]
    # Legacy generateContent sends ONLY pure verbatim text (never prepends English style prompts)
    assert body["contents"][0]["parts"][0]["text"] == "नमस्ते"
    assert body["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Kore"
    assert post.call_args.kwargs["headers"]["x-goog-api-key"] == "k"
    g.synth_line("x", style="")
    assert post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"] == "x"

    # Gemini 3.8 TTS uses v1beta/interactions with speech_metadata.style annotation (text stays verbatim)
    monkeypatch.setenv("GEMINI_TTS_MODELS", "gemini-3.8-flash-lite-tts")
    ia_resp = MagicMock(status_code=200)
    ia_resp.json.return_value = {"steps": [{"type": "model_output", "content": [
        {"type": "audio", "data": base64.b64encode(wav_bytes()).decode(), "mime_type": "audio/wav"}
    ]}]}
    post = MagicMock(return_value=ia_resp)
    monkeypatch.setattr(g.requests, "post", post)
    out = g.synth_line("नमस्ते", "Leda", style="cheerful and warm")
    assert out[:4] == b"RIFF"
    assert post.call_args.args[0] == g.INTERACTIONS_URL
    item = post.call_args.kwargs["json"]["input"][0]["content"][0]
    assert item["text"] == "नमस्ते"
    assert item["annotations"] == [{"type": "speech_metadata", "style": "cheerful and warm"}]
    assert post.call_args.kwargs["json"]["generation_config"]["speech_config"] == [{"voice": "Leda"}]
    # Empty style omits annotations; output_audio fallback also works
    out_fb = MagicMock(status_code=200)
    out_fb.json.return_value = {"output_audio": {"data": base64.b64encode(wav_bytes()).decode(), "mime_type": "audio/wav"}}
    post.return_value = out_fb
    assert g.synth_line("x", "Kore", style="")[:4] == b"RIFF"
    assert "annotations" not in post.call_args.kwargs["json"]["input"][0]["content"][0]
    # No audio in interactions reply returns None -> RuntimeError
    bad_ia = MagicMock(status_code=200)
    bad_ia.json.return_value = {"steps": []}
    post.return_value = bad_ia
    with pytest.raises(RuntimeError, match="no audio in reply"):
        g.synth_line("x", "Kore")


def test_daily_quota_skips_model_for_the_day_and_falls_through(monkeypatch):
    monkeypatch.setenv("GEMINI_TTS_MODELS", "m1,m2")
    audio = ok({"inlineData": {"data": base64.b64encode(wav_bytes()).decode(), "mimeType": "audio/wav"}})
    post = MagicMock(side_effect=[err(429, "You exceeded your current quota: RequestsPerDay limit"), audio, audio])
    monkeypatch.setattr(g.requests, "post", post)
    g.synth_line("a")
    assert usage.is_exhausted("gemini-tts:m1", "day") and g.usable_models() == ["m2"]
    g.synth_line("b")
    assert post.call_count == 3 and "m2" in post.call_args.args[0]                    # m1 never retried today


def test_per_minute_429_waits_then_retries_and_503_moves_on(monkeypatch):
    monkeypatch.setenv("GEMINI_TTS_MODELS", "m1,m2")
    sleeps = []
    monkeypatch.setattr(g.time, "sleep", sleeps.append)
    audio = ok({"inlineData": {"data": base64.b64encode(wav_bytes()).decode(), "mimeType": "audio/wav"}})
    post = MagicMock(side_effect=[err(429, "rate", [{"retryDelay": "12s"}]), audio])
    monkeypatch.setattr(g.requests, "post", post)
    g.synth_line("a")
    assert 13.0 in sleeps and post.call_count == 2
    post = MagicMock(side_effect=[err(503, "overloaded"), audio])
    monkeypatch.setattr(g.requests, "post", post)
    g.synth_line("a")
    assert "m2" in post.call_args.args[0]


def test_all_models_failing_raises_with_reason(monkeypatch):
    monkeypatch.setenv("GEMINI_TTS_MODELS", "m1")
    empty = MagicMock(status_code=200)
    empty.json.return_value = {"candidates": [{"content": {"parts": []}}]}
    monkeypatch.setattr(g.requests, "post", MagicMock(return_value=empty))
    with pytest.raises(RuntimeError, match="no audio in reply"):
        g.synth_line("a")
    monkeypatch.setattr(g.requests, "post", MagicMock(side_effect=[err(429, "rate"), err(429, "rate"), err(429, "rate")]))
    with pytest.raises(RuntimeError, match="HTTP 429"):
        g.synth_line("a")
    usage.mark_exhausted("gemini-tts:m1", "day")
    with pytest.raises(RuntimeError, match="no Gemini TTS model available"):
        g.synth_line("a")


def test_throttle_spaces_calls(monkeypatch):
    monkeypatch.setenv("GEMINI_TTS_MIN_INTERVAL", "5")
    sleeps = []
    monkeypatch.setattr(g.time, "sleep", sleeps.append)
    g._last_call = g.time.time()
    g._throttle()
    assert sleeps and 0 < sleeps[0] <= 5


def test_synthesize_pads_each_line(tmp_path, monkeypatch):
    monkeypatch.setattr(g, "synth_line", lambda t, v, s: wav_bytes())
    ff = []
    monkeypatch.setattr(g._voice, "_ff", lambda *a: ff.append(a))
    out = g.synthesize(["एक", "दो"], "Kore", tmp_path / "o")
    assert [p.name for p in out] == ["0000.wav", "0001.wav"] and len(ff) == 2 and "apad=pad_dur=0.28" in ff[0]
    seen = []
    monkeypatch.setattr(g, "synth_line", lambda t, v, s: seen.append(v) or wav_bytes())
    g.synthesize(["x"], "af_heart", tmp_path / "o2")                                    # a Kokoro voice name -> Gemini default
    assert seen == [g.DEFAULT_VOICE]
