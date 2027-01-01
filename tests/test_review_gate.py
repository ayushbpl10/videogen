"""Tests for the unified pre-publish Review & Auto-Fix Gate (audio, video, output)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from videogen import pipeline, safety, videocheck
from videogen.metadata import Metadata
from videogen.topics import Job


def test_output_review_and_autofix():
    bad = Metadata(title='{ "x": 1 }', description="Narrate in Hindi: story #reels", language="hi")
    issues = videocheck.review_output(bad, "english script only", "Hanuman", "hi")
    assert any("JSON braces" in i for i in issues)
    assert any("prompt direction" in i for i in issues)
    assert any("#reels" in i for i in issues)
    assert any("Devanagari" in i for i in issues)

    empty = Metadata(title="", description="कथा", language="hi")
    assert any("empty title" in i for i in videocheck.review_output(empty, "राम", "Rama", "hi"))

    dirty = Metadata(title="श्री रामा की कथा {}", description="अषोक वृक्ष #reels", ig_hook="सिता की कहानी {}", language="hi")
    fixed = videocheck.fix_metadata_issues(dirty, "Rama", "hi")
    assert "राम" in fixed.title and "{" not in fixed.title
    assert "अशोक" in fixed.description and "#reels" not in fixed.description
    assert "सीता" in fixed.ig_hook and "{" not in fixed.ig_hook


def test_plan_fixes_normalize_and_save_report(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    assert videocheck.plan_fixes(["spoken prompt leak"], [], ["bad title"], "hi") == ["fix_metadata", "retry_edge_tts"]
    assert videocheck.plan_fixes(["audio track is effectively silent"], [], [], "en") == ["normalize_audio"]
    assert videocheck.plan_fixes([], ["extended frozen frames in video"], [], "hi") == ["rerender_video"]
    assert videocheck.plan_fixes(["missing audio"], [], [], "en") == ["regenerate_audio"]

    rep = videocheck.ReviewReport(topic="Maa Durga", language="hi", fmt="short", passed=True, score=9)
    saved = videocheck.save_review_report(rep)
    assert saved and saved.exists() and json.loads(saved.read_text(encoding="utf-8"))["score"] == 9

    # auto_normalize_audio: missing file -> None; success -> out_path
    v = tmp_path / "v.mp4"
    v.write_bytes(b"vid")
    monkeypatch.setattr(videocheck.postprocess, "_have_ffmpeg", lambda: True)
    assert videocheck.auto_normalize_audio(tmp_path / "nope.mp4", tmp_path / "o.mp4") is None
    monkeypatch.setattr(videocheck, "_run_cmd", lambda cmd: SimpleNamespace(returncode=0, stderr=""))
    out = tmp_path / "norm.mp4"
    out.write_bytes(b"ok")
    assert videocheck.auto_normalize_audio(v, out) == out
    monkeypatch.setattr(videocheck, "_run_cmd", lambda cmd: SimpleNamespace(returncode=1, stderr="err"))
    assert videocheck.auto_normalize_audio(v, tmp_path / "fail.mp4") is None


def test_check_signals_orientation_and_freeze(tmp_path, monkeypatch):
    v = tmp_path / "v.mp4"
    v.write_bytes(b"vid")
    monkeypatch.setattr(videocheck.postprocess, "_have_ffmpeg", lambda: True)
    monkeypatch.setattr(videocheck.postprocess, "probe", lambda p: {"width": 1920, "height": 1080, "duration": 10.0, "acodec": "aac"})
    monkeypatch.setattr(videocheck, "_run_cmd", lambda cmd: SimpleNamespace(
        returncode=0, stdout='{"streams": []}', stderr="freeze_duration: 5.0\nmean_volume: -20.0 dB\nmax_volume: -3.0 dB"
    ))
    iss_s = videocheck.check_signals(v, fmt="short")
    assert any("landscape" in x for x in iss_s) and any("frozen" in x for x in iss_s)

    monkeypatch.setattr(videocheck.postprocess, "probe", lambda p: {"width": 1080, "height": 1920, "duration": 10.0, "acodec": "aac"})
    iss_l = videocheck.check_signals(v, fmt="long")
    assert any("portrait" in x for x in iss_l)


def test_produce_autofix_normalize_and_visual_retry(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    v = tmp_path / "s.mp4"
    v.write_bytes(b"v")
    norm = tmp_path / "normalized.mp4"
    norm.write_bytes(b"vn")
    calls = {"gen": 0, "verify": 0}

    def fake_gen(job, runs):
        calls["gen"] += 1
        return SimpleNamespace(video=v, score={"tts": "edge_tts", "scenes": [{"script_line": "राम"}]}, run_dir=tmp_path)

    monkeypatch.setattr(pipeline.generate, "generate_video", fake_gen)
    monkeypatch.setattr(pipeline.metadata, "generate_metadata", lambda j, s: Metadata("राम कथा", "कथा का सार।", ["ram"], language="hi"))
    monkeypatch.setattr(pipeline.safety, "vet_metadata", lambda m, *a, **k: m)
    monkeypatch.setattr(pipeline, "_duration", lambda p: 10.0)
    monkeypatch.setattr(pipeline.videocheck, "auto_normalize_audio", lambda src, dst: norm)

    def fake_verify_norm(video, *a, **k):
        calls["verify"] += 1
        if calls["verify"] == 1:
            raise safety.ContentBlocked(["video QA: audio track is effectively silent"])
        return None

    monkeypatch.setattr(pipeline.videocheck, "verify", fake_verify_norm)
    job = Job(category="ramayana", topic="Rama", language="hi", languages=["hi"])
    out_v, *_ = pipeline._produce(job, tmp_path)
    assert out_v == norm and calls["verify"] == 2 and calls["gen"] == 1

    # Frozen frame triggers one visual re-render retry
    calls.update(gen=0, verify=0)

    def fake_verify_vis(video, *a, **k):
        calls["verify"] += 1
        if calls["verify"] == 1:
            raise safety.ContentBlocked(["video QA: extended frozen frames in video"])
        return None

    monkeypatch.setattr(pipeline.videocheck, "verify", fake_verify_vis)
    pipeline._produce(job, tmp_path)
    assert calls["gen"] == 2 and calls["verify"] == 2


def test_video_scoring_mechanism_and_threshold(monkeypatch):
    meta_ok = Metadata("माँ दुर्गा कथा", "कथा का सार।\n\nसंदर्भ: दुर्गा सप्तशती", ["durga"], language="hi")
    score, bd, crit = videocheck.score_video([], [], [], videocheck.VideoQA(score=9), meta_ok, "hi")
    assert score >= 90 and not crit and bd == {"audio": 35, "video": 32, "output": 20, "polish": 10}

    # Spoken prompt leak zeroes audio and triggers critical blocker
    s_leak, bd_l, crit_l = videocheck.score_video(["spoken prompt leak"], [], [], None, meta_ok, "hi")
    assert crit_l and bd_l["audio"] == 0 and s_leak < 75

    # Missing scripture ref reduces polish by 5; bad visual score caps video
    s_no_ref, bd_nr, crit_nr = videocheck.score_video([], [], [], videocheck.VideoQA(score=4), Metadata("राम", "साधारण कथा", language="hi"), "hi")
    assert not crit_nr and bd_nr["polish"] == 5 and bd_nr["video"] == 14 and s_no_ref < 75

    # Threshold & cycle helpers handle bad env safely
    monkeypatch.setenv("VIDEO_PUBLISH_MIN_SCORE", "bad")
    monkeypatch.setenv("MAX_VIDEO_QUALITY_CYCLES", "bad")
    assert videocheck.publish_min_score() == 75 and videocheck.max_quality_cycles() == 4
    monkeypatch.setenv("VIDEO_PUBLISH_MIN_SCORE", "85")
    monkeypatch.setenv("MAX_VIDEO_QUALITY_CYCLES", "3")
    assert videocheck.publish_min_score() == 85 and videocheck.max_quality_cycles() == 3


def test_review_script_and_clipping_and_short_duration(tmp_path, monkeypatch):
    # Clean script passes
    assert videocheck.review_script("", "hi", "short") == []
    good_hi = " ".join(["राम ने धर्म की रक्षा की और सभी का सम्मान किया।"] * 4)
    assert videocheck.review_script(" ".join(f"शब्द{i}" for i in range(40)), "hi", "short") == []

    # Markdown, stage directions, speaker label, duplicate sentence, word count, English bleed
    bad = "**राम** [music] Narrator: शुरू। यह बहुत लंबी कहानी है। यह बहुत लंबी कहानी है। hello world test video script"
    issues = videocheck.review_script(bad, "hi", "short")
    assert any("markdown" in x for x in issues)
    assert any("stage direction" in x for x in issues)
    assert any("speaker/scene label" in x for x in issues)
    assert any("duplicate repeated" in x for x in issues)
    assert any("word count" in x for x in issues)
    assert any("English/Latin" in x for x in issues)

    # Scoring penalizes clipping, duplicates, word count, and marks markdown critical
    s_clip, bd_c, crit_c = videocheck.score_video(["audio clipping/distortion detected"], [], [], None, None, "hi")
    assert not crit_c and bd_c["audio"] == 20
    s_dup, bd_d, crit_d = videocheck.score_video([], [], ["script: duplicate repeated sentences detected", "script: Short word count out of range"], None, None, "hi")
    assert not crit_d and bd_d["output"] == 2
    s_md, bd_m, crit_m = videocheck.score_video([], [], ["script: raw markdown leaked"], None, None, "hi")
    assert crit_m and bd_m["output"] == 0

    # Audio clipping & Short duration bounds in check_signals
    v = tmp_path / "c.mp4"
    v.write_bytes(b"v")
    monkeypatch.setattr(videocheck.postprocess, "_have_ffmpeg", lambda: True)
    monkeypatch.setattr(videocheck.postprocess, "probe", lambda p: {"width": 1080, "height": 1920, "duration": 4.0, "acodec": "aac"})
    monkeypatch.setattr(videocheck, "_run_cmd", lambda cmd: SimpleNamespace(
        returncode=0, stdout='{"streams": []}', stderr="mean_volume: -14.0 dB\nmax_volume: 0.0 dB"
    ))
    sig = videocheck.check_signals(v, fmt="short")
    assert any("duration out of range" in x for x in sig) and any("clipping" in x for x in sig)
