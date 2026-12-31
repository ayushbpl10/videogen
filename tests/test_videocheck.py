"""Tests for the pre-publish video QA gate (videogen/videocheck.py)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from videogen import generate, metadata as md, pipeline, safety, videocheck
from videogen.topics import Job


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIDEO_CHECK", "true")
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    return tmp_path


def test_settings_and_disabled(monkeypatch, tmp_path):
    assert videocheck.enabled() and videocheck.min_score() == 6 and videocheck.fail_open()
    monkeypatch.setenv("VIDEO_CHECK", "false")
    assert not videocheck.enabled()
    assert videocheck.verify(tmp_path / "v.mp4", "T") is None


def test_check_signals_all_branches(monkeypatch, tmp_path):
    v = tmp_path / "v.mp4"
    v.write_bytes(b"mp4")

    # Missing ffmpeg -> returns []
    monkeypatch.setattr(videocheck.postprocess, "_have_ffmpeg", lambda: False)
    assert videocheck.check_signals(v) == []

    # Probe failure
    monkeypatch.setattr(videocheck.postprocess, "_have_ffmpeg", lambda: True)
    monkeypatch.setattr(videocheck.postprocess, "probe", MagicMock(side_effect=RuntimeError("bad file")))
    assert videocheck.check_signals(v) == ["unreadable or corrupt video stream"]

    # Invalid geometry / missing audio
    monkeypatch.setattr(videocheck.postprocess, "probe", lambda p: {
        "width": 0, "height": 0, "duration": 0.4, "acodec": None,
    })
    issues = videocheck.check_signals(v)
    assert any("invalid video geometry" in i for i in issues) and any("missing audio" in i for i in issues)

    # Good probe, A/V drift + silent volume + extended silence + black screen
    monkeypatch.setattr(videocheck.postprocess, "probe", lambda p: {
        "width": 1080, "height": 1920, "duration": 20.0, "acodec": "aac",
    })
    ffprobe_ok = SimpleNamespace(
        returncode=0,
        stdout=json.dumps({"streams": [
            {"codec_type": "video", "duration": "20.0"},
            {"codec_type": "audio", "duration": "14.0"},
        ]}),
        stderr="",
    )
    ffmpeg_bad = SimpleNamespace(
        returncode=0,
        stdout="",
        stderr="mean_volume: -65.0 dB\nmax_volume: -40.0 dB\nsilence_duration: 7.5\nblack_duration: 3.1\n",
    )
    seq = iter([ffprobe_ok, ffmpeg_bad])
    monkeypatch.setattr(videocheck, "_run_cmd", lambda cmd: next(seq))
    issues = videocheck.check_signals(v)
    assert len(issues) == 4
    assert any("duration mismatch" in i for i in issues)
    assert any("effectively silent" in i for i in issues)
    assert any("unexpected silence" in i for i in issues)
    assert any("black frames" in i for i in issues)

    # Bad ffprobe JSON tolerated + clean ffmpeg output passes
    ffprobe_bad_json = SimpleNamespace(returncode=0, stdout="not json", stderr="")
    ffmpeg_good = SimpleNamespace(returncode=0, stdout="", stderr="mean_volume: -18.0 dB\nmax_volume: -2.0 dB\n")
    seq2 = iter([ffprobe_bad_json, ffmpeg_good])
    monkeypatch.setattr(videocheck, "_run_cmd", lambda cmd: next(seq2))
    assert videocheck.check_signals(v) == []


def test_review_proxy_keyframes_and_parse_qa(monkeypatch, tmp_path):
    v = tmp_path / "big.mp4"
    v.write_bytes(b"0" * 100)
    monkeypatch.setattr(videocheck.postprocess, "_have_ffmpeg", lambda: True)
    assert videocheck._make_review_proxy(v, tmp_path) == v  # small file returned directly

    # Large file proxy path
    big = tmp_path / "huge.mp4"
    big.write_bytes(b"x" * (13 * 1024 * 1024))
    proxy_out = tmp_path / "qa_proxy.mp4"

    def fake_run(cmd):
        if str(proxy_out) in cmd:
            proxy_out.write_bytes(b"proxy")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if "frame_" in cmd[-1]:
            Path(cmd[-1]).write_bytes(b"jpg")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(videocheck, "_run_cmd", fake_run)
    assert videocheck._make_review_proxy(big, tmp_path) == proxy_out
    frames = videocheck._extract_keyframes(v, tmp_path, 12.0, count=2)
    assert len(frames) == 2

    # Zero duration / no ffmpeg returns []
    assert videocheck._extract_keyframes(v, tmp_path, 0.0) == []

    # _parse_qa_json edge cases
    qa1 = videocheck._parse_qa_json('{"score": "8/10", "audio_ok": true, "visual_match": true, "language_match": true, "issues": "minor"}')
    assert qa1.score == 8 and qa1.issues == ["minor"]
    qa2 = videocheck._parse_qa_json('{"score": "bad", "issues": null}')
    assert qa2.score == 7 and qa2.issues == []


def test_gemini_and_openrouter_backends(monkeypatch, tmp_path):
    v = tmp_path / "v.mp4"
    v.write_bytes(b"mp4bytes")

    # No keys configured -> returns None
    assert videocheck.check_content(v, "T") is None

    # Gemini too large after proxy -> returns None
    monkeypatch.setenv("GOOGLE_API_KEY", "gk")
    monkeypatch.setattr(videocheck, "MAX_INLINE_BYTES", 4)
    assert videocheck._check_gemini_video(v, "prompt") is None

    # Gemini failure -> falls back to OpenRouter keyframes
    monkeypatch.setattr(videocheck, "MAX_INLINE_BYTES", 1024 * 1024)
    monkeypatch.setenv("OPENROUTER_API_KEY", "ok")
    monkeypatch.setattr(videocheck.postprocess, "_have_ffmpeg", lambda: True)
    monkeypatch.setattr(videocheck.postprocess, "probe", lambda p: {"duration": 10.0})

    def fake_extract(vid, work, dur, count=4):
        p = work / "f0.jpg"
        p.write_bytes(b"jpg")
        return [p]

    monkeypatch.setattr(videocheck, "_extract_keyframes", fake_extract)
    bad_r = MagicMock(status_code=429)
    or_ok = MagicMock(status_code=200)
    or_ok.json.return_value = {"choices": [{"message": {"content": json.dumps({
        "score": 9, "audio_ok": True, "visual_match": True, "language_match": True, "issues": [],
    })}}]}
    monkeypatch.setattr(videocheck.requests, "post", MagicMock(side_effect=[bad_r, bad_r, or_ok]))
    qa = videocheck.check_content(v, "Rama", "hi", "राम की कथा", kids=False)
    assert qa is not None and qa.score == 9

    # Gemini succeeds directly
    gem_ok = MagicMock(status_code=200)
    gem_ok.json.return_value = {"candidates": [{"content": {"parts": [{"text": json.dumps({
        "score": 8, "audio_ok": True, "visual_match": True, "language_match": True, "issues": [],
    })}]}}]}
    monkeypatch.setattr(videocheck.requests, "post", MagicMock(return_value=gem_ok))
    assert videocheck.check_content(v, "Lion", "en", "", kids=True).score == 8

    # OpenRouter probe / empty frames / HTTP errors return None
    monkeypatch.delenv("GOOGLE_API_KEY")
    monkeypatch.setattr(videocheck, "_extract_keyframes", lambda *a: [])
    assert videocheck._check_openrouter_keyframes(v, "p") is None
    monkeypatch.setattr(videocheck, "_extract_keyframes", fake_extract)
    monkeypatch.setattr(videocheck.requests, "post", MagicMock(return_value=MagicMock(status_code=500)))
    assert videocheck._check_openrouter_keyframes(v, "p") is None
    monkeypatch.setattr(videocheck.postprocess, "probe", MagicMock(side_effect=RuntimeError("bad")))
    assert videocheck._check_openrouter_keyframes(v, "p") is None


def test_verify_blocking_fail_open_and_pipeline_integration(monkeypatch, tmp_path):
    v = tmp_path / "v.mp4"
    v.write_bytes(b"v")

    # Signal failure blocks
    monkeypatch.setattr(videocheck, "check_signals", lambda p, fmt="": ["missing audio stream"])
    with pytest.raises(safety.ContentBlocked, match="missing audio stream"):
        videocheck.verify(v, "T")

    # No backend reachable: fail_open=true returns None, fail_open=false raises RuntimeError
    monkeypatch.setattr(videocheck, "check_signals", lambda p, fmt="": [])
    monkeypatch.setattr(videocheck, "check_content", lambda *a: None)
    assert videocheck.verify(v, "T") is None
    monkeypatch.setenv("VIDEO_CHECK_FAIL_OPEN", "false")
    with pytest.raises(RuntimeError, match="unavailable"):
        videocheck.verify(v, "T")

    # Mismatched audio / visuals / language / low score -> ContentBlocked
    monkeypatch.setattr(videocheck, "check_content", lambda *a: videocheck.VideoQA(
        score=3, audio_ok=False, visual_match=False, language_match=False, issues=["wrong audio"],
    ))
    with pytest.raises(safety.ContentBlocked, match="visuals do not match"):
        videocheck.verify(v, "T", "hi")

    # Passing QA
    monkeypatch.setattr(videocheck, "check_content", lambda *a: videocheck.VideoQA(score=9))
    assert videocheck.verify(v, "T", "hi").score == 9

    # Pipeline holds video when videocheck raises ContentBlocked
    (tmp_path / "t.yaml").write_text("categories:\n  a:\n    topics: [T1]\n", encoding="utf-8")
    monkeypatch.setenv("ALLOW_NO_FOOTAGE", "true")
    monkeypatch.setattr(generate, "generate_video", lambda job, runs: generate.Result(
        v, {"scenes": [{"script_line": "x"}]}, runs))
    monkeypatch.setattr(videocheck, "verify", MagicMock(side_effect=safety.ContentBlocked(["video QA: bad audio"])))
    res = pipeline.run_once(str(tmp_path / "t.yaml"))
    assert res["held"] == ["video QA: bad audio"] and Path(res["archive"]).exists()


def test_run_cmd_real_subprocess(tmp_path):
    res = videocheck._run_cmd(["python3", "-c", "print('ok')"])
    assert res.returncode == 0 and res.stdout.strip() == "ok"


def test_prompt_leak_detection_stripping_and_autofix(monkeypatch, tmp_path):
    # Pure text helpers
    assert videocheck.find_prompt_leak("एक दिन राम वन को गए।") is None
    assert "cheerful" in videocheck.find_prompt_leak("Narrate in Hindi in a cheerful, warm voice: नमस्ते")
    assert "cheerful" in videocheck.find_prompt_leak("create in a cheerful manner video about Krishna")
    assert videocheck.find_prompt_leak("नरेट इन हिंदी इन अ काम, वाम, रेवरेंट स्टोरी टेलिंग वोईस") is not None
    assert videocheck.strip_prompt_directions("[cheerful] Narrate in Hindi in a calm voice: नमस्ते राम।") == "नमस्ते राम।"
    assert videocheck.strip_prompt_directions("Narrator: Hello world [pause]") == "Hello world"

    # check_spoken_prompt_leak edge cases
    v = tmp_path / "clip.mp4"
    v.write_bytes(b"mp4")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    assert videocheck.check_spoken_prompt_leak(v) is None
    monkeypatch.setenv("GROQ_API_KEY", "gk")
    monkeypatch.setattr(videocheck.postprocess, "_have_ffmpeg", lambda: True)

    def ff_fail(cmd):
        return SimpleNamespace(returncode=1, stdout="", stderr="err")

    monkeypatch.setattr(videocheck, "_run_cmd", ff_fail)
    assert videocheck.check_spoken_prompt_leak(v) is None

    def ff_ok(cmd):
        Path(cmd[-1]).write_bytes(b"mp3data")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(videocheck, "_run_cmd", ff_ok)
    monkeypatch.setattr(videocheck.requests, "post", MagicMock(return_value=MagicMock(status_code=429, text="rate")))
    assert videocheck.check_spoken_prompt_leak(v) is None
    monkeypatch.setattr(videocheck.requests, "post", MagicMock(side_effect=RuntimeError("network")))
    assert videocheck.check_spoken_prompt_leak(v) is None
    monkeypatch.setattr(videocheck.requests, "post", MagicMock(return_value=MagicMock(status_code=200, text="एक दिन राम वन गए")))
    assert videocheck.check_spoken_prompt_leak(v) is None
    monkeypatch.setattr(videocheck.requests, "post", MagicMock(return_value=MagicMock(
        status_code=200, text="Narrate in Hindi, in a calm, warm, reverent storytelling voice at a natural, unhurried pace."
    )))
    leak = videocheck.check_spoken_prompt_leak(v)
    assert leak and "Narrate in Hindi" in leak

    # verify() blocks when spoken prompt leak is detected
    monkeypatch.setattr(videocheck, "check_signals", lambda p, fmt="": [])
    with pytest.raises(safety.ContentBlocked, match="spoken prompt leak"):
        videocheck.verify(v, "Rama", "hi", "राम")

    # pipeline._produce auto-fixes spoken prompt leak once using clean edge_tts narration
    calls = []
    monkeypatch.setattr(pipeline.generate, "generate_video", lambda j, r: calls.append(pipeline.os.environ.get("HINDI_TTS")) or SimpleNamespace(
        video=v, score={"tts": "gemini", "scenes": [{"script_line": "नमस्ते"}]}, run_dir=tmp_path
    ))
    monkeypatch.setattr(pipeline.metadata, "generate_metadata", lambda j, s: md.Metadata("T", "D", ["hi"]))
    monkeypatch.setattr(pipeline.safety, "vet_metadata", lambda m, *a, **k: m)
    monkeypatch.setattr(pipeline, "_duration", lambda p: 30.0)
    monkeypatch.delenv("HINDI_TTS", raising=False)
    monkeypatch.setenv("HINDI_TTS", "gemini,edge_tts")
    ver_calls = iter([safety.ContentBlocked(["video QA: spoken prompt leak detected (narrate in Hindi)"]), videocheck.VideoQA(score=8)])
    def fake_verify(*a, **k):
        res = next(ver_calls)
        if isinstance(res, Exception):
            raise res
        return res
    monkeypatch.setattr(pipeline.videocheck, "verify", fake_verify)
    out = pipeline._produce(Job(category="ramayana", topic="Rama", language="hi"), tmp_path)
    assert out[0] == v and calls == ["gemini,edge_tts", "edge_tts"]
    assert pipeline.os.environ["HINDI_TTS"] == "gemini,edge_tts"  # restored cleanly

    # Also covers restoring when HINDI_TTS was unset beforehand
    monkeypatch.delenv("HINDI_TTS", raising=False)
    ver_calls2 = iter([safety.ContentBlocked(["video QA: spoken prompt leak detected (x)"]), videocheck.VideoQA(score=8)])
    monkeypatch.setattr(pipeline.videocheck, "verify", lambda *a, **k: (_ for _ in ()).throw(r) if isinstance((r := next(ver_calls2)), Exception) else r)
    pipeline._produce(Job(category="ramayana", topic="Rama", language="hi"), tmp_path)
    assert "HINDI_TTS" not in pipeline.os.environ
