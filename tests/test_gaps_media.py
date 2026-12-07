import json
import os
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from videogen import longform, postprocess, status
from videogen.longform import cards, render, script as script_mod, voice
from videogen.longform.script import Line, Script, Section
from videogen.topics import Job


# ---------- postprocess ----------
GOOD = {"vcodec": "h264", "pix_fmt": "yuv420p", "fps": 30.0, "width": 1080, "height": 1920, "acodec": "aac",
        "duration": 40.0, "size": 5_000_000}


def test_compliance_issues_each_rule():
    assert postprocess.compliance_issues(GOOD) == []
    bad = {**GOOD, "vcodec": "vp9", "pix_fmt": "yuvj420p", "fps": 10.0, "width": 3840, "acodec": "opus",
           "duration": 1.0, "size": 400_000_000}
    issues = " | ".join(postprocess.compliance_issues(bad))
    for needle in ("video codec vp9", "pixel format yuvj420p", "frame rate 10.0", "width 3840", "audio codec opus",
                   "duration 1.0s", "size 400MB"):
        assert needle in issues


def silence_proc(stderr):
    return MagicMock(stderr=stderr)


def test_leading_silence_detection(monkeypatch, tmp_path):
    run = lambda s: monkeypatch.setattr(postprocess.subprocess, "run", lambda *a, **k: silence_proc(s))  # noqa: E731
    run("silence_start: 0\nsilence_end: 0.9")
    assert postprocess.leading_silence(tmp_path / "a.mp3") == 0.9
    run("silence_start: 0")
    assert postprocess.leading_silence(tmp_path / "a.mp3", window=2.5) == 2.5      # never ended inside the window
    run("silence_start: 1.2\nsilence_end: 1.5")
    assert postprocess.leading_silence(tmp_path / "a.mp3") == 0.0                 # speech starts immediately
    run("")
    assert postprocess.leading_silence(tmp_path / "a.mp3") == 0.0


def test_probe_parses_streams(monkeypatch, tmp_path):
    data = {"streams": [{"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p", "width": 8, "height": 8,
                         "avg_frame_rate": "30000/1001"}, {"codec_type": "audio", "codec_name": "aac"}],
            "format": {"duration": "2.5", "size": "100"}}
    monkeypatch.setattr(postprocess.subprocess, "run", lambda *a, **k: MagicMock(stdout=json.dumps(data)))
    info = postprocess.probe(tmp_path / "v.mp4")
    assert info["acodec"] == "aac" and round(info["fps"], 2) == 29.97 and info["duration"] == 2.5
    del data["streams"][1]
    data["streams"][0]["avg_frame_rate"] = "0/0"
    assert postprocess.probe(tmp_path / "v.mp4") | {} and postprocess.probe(tmp_path / "v.mp4")["acodec"] is None


def finalize_rig(monkeypatch, lead, info):
    cmds = []
    monkeypatch.setattr(postprocess, "_have_ffmpeg", lambda: True)
    monkeypatch.setattr(postprocess, "leading_silence", lambda a: lead)
    monkeypatch.setattr(postprocess.subprocess, "run", lambda cmd, **k: cmds.append(cmd))
    monkeypatch.setattr(postprocess, "probe", lambda p: info)
    return cmds


def test_finalize_variants(monkeypatch, tmp_path):
    v = tmp_path / "final.mp4"
    v.write_bytes(b"x")
    vo = tmp_path / "vo.mp3"
    vo.write_bytes(b"x")
    monkeypatch.setattr(postprocess, "_have_ffmpeg", lambda: False)
    assert postprocess.finalize(v) == (v, [])                                      # no ffmpeg: original untouched
    cmds = finalize_rig(monkeypatch, 0.6, GOOD)
    out, issues = postprocess.finalize(v, vo)
    assert out.name == "final.upload.mp4" and issues == [] and "-ss" in cmds[0] and "libx264" in cmds[0]
    cmds = finalize_rig(monkeypatch, 0.0, GOOD)
    postprocess.finalize(v, vo)
    assert "copy" in cmds[0] and "-ss" not in cmds[0]                              # nothing to trim: stream copy
    cmds = finalize_rig(monkeypatch, 0.0, {**GOOD, "pix_fmt": "yuvj420p"})
    (tmp_path / "final.fixed.mp4").write_bytes(b"x")
    postprocess.finalize(v)
    assert len(cmds) == 2 and "format=yuv420p" in " ".join(cmds[1])                # colour-format repair pass
    monkeypatch.setattr(postprocess.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("ffmpeg died")))
    assert postprocess.finalize(v) == (v, [])                                      # never raises


# ---------- cards / status ----------
def test_font_fallbacks(monkeypatch, tmp_path):
    monkeypatch.setenv("FONT_PATH", str(tmp_path / "nofont.ttf"))
    monkeypatch.setattr(cards, "CANDIDATES", [])
    assert cards.font(20) is not None                                             # Pillow default font


def test_idle_when_status_file_vanishes(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "nowhere"))
    monkeypatch.setattr(status, "set_stage", lambda *a, **k: None)
    status.idle()


# ---------- render orchestration (ffmpeg stubbed) ----------
def render_rig(monkeypatch, tmp_path, n_lines, music=None):
    calls = {"clip": [], "kb": [], "pp": [], "ff": [], "still": []}
    monkeypatch.setattr(render, "_res", lambda: (640, 360))
    monkeypatch.setattr(voice, "duration", lambda p: 2.0)
    monkeypatch.setattr(voice, "silence", lambda p, s: p)
    monkeypatch.setattr(cards, "chapter_card", lambda p, n, t, w, h: p)
    monkeypatch.setattr(cards, "text_shot", lambda p, t, w, h: p)
    monkeypatch.setattr(cards, "extract_frame", lambda v, p, t: p)
    monkeypatch.setattr(render, "render_still", lambda *a: calls["still"].append(a) or a[3 - 1 + 0] if False else calls["still"].append(a) or a[3])
    monkeypatch.setattr(render, "render_clip", lambda *a: calls["clip"].append(a))
    monkeypatch.setattr(render, "render_kenburns", lambda *a: calls["kb"].append(a))
    monkeypatch.setattr(render, "pingpong", lambda c, o: calls["pp"].append(c) or o)
    monkeypatch.setattr(render, "_concat", lambda parts, out, lst: None)
    monkeypatch.setattr(render, "_ff", lambda *a: calls["ff"].append(a))
    monkeypatch.setattr(render, "_music", lambda mood: music)
    monkeypatch.setattr(render, "write_srt", lambda segs, p: p)
    lines = [Line(f"line {i}", f"q{i}") for i in range(n_lines)]
    sc = Script(["T"], "T", "p", [], "mood", [Section("cold_open", "Open", lines[:1]), Section("chapter", "One", lines[1:])])
    footage = MagicMock()
    footage.pick.side_effect = lambda q, d, fallback="": (Path("/x/clip.mp4"), "c") if q == "q1" else (None, "n")
    return sc, [tmp_path / f"a{i}.wav" for i in range(n_lines)], footage, calls


def test_render_branches_motion_image_stock_card_and_music(monkeypatch, tmp_path):
    sc, audio, footage, calls = render_rig(monkeypatch, tmp_path, 16, music=tmp_path / "m.mp3")
    vis = {0: {"image": tmp_path / "i.png", "motion": tmp_path / "m.mp4"}, 2: {"image": tmp_path / "i.png"}}
    res = render.render(sc, audio, footage, tmp_path / "w", visuals=vis)
    assert len(calls["pp"]) == 1 and len(calls["kb"]) == 1 and len(calls["clip"]) == 2    # hero loop + still; stock + hero clip
    assert calls["still"] and res.duration > 0 and res.chapters[0] == (0.0, "Intro") and res.chapters[1][1] == "One"
    assert any("sidechaincompress" in " ".join(map(str, c)) for c in calls["ff"])           # music ducking mix
    sc, audio, footage, calls = render_rig(monkeypatch, tmp_path, 3, music=None)
    render.render(sc, audio, footage, tmp_path / "w2", with_music=True)
    assert any("loudnorm" in " ".join(map(str, c)) and "sidechaincompress" not in " ".join(map(str, c)) for c in calls["ff"])


def test_music_picks_matching_track(monkeypatch, tmp_path):
    d = tmp_path / "assets" / "music"
    d.mkdir(parents=True)
    (d / "mysterious-ambient-1.mp3").write_bytes(b"x")
    monkeypatch.setenv("OPENREELS_DIR", str(tmp_path))
    assert render._music("mysterious_ambient").name == "mysterious-ambient-1.mp3"
    assert render._music("epic_orchestral") is None
    monkeypatch.setenv("OPENREELS_DIR", str(tmp_path / "none"))
    assert render._music("x") is None


# ---------- script writer ----------
def test_section_retries_then_gives_up(monkeypatch):
    monkeypatch.setattr(script_mod.md, "chat", MagicMock(side_effect=RuntimeError("llm down")))
    with pytest.raises(RuntimeError, match="could not write section"):
        script_mod._section("chapter", "T", "topic", "p", "r", 100, "brief", "src")
    assert script_mod.md.chat.call_count == 3


def test_write_script_rejects_thin_outline(monkeypatch):
    monkeypatch.setattr(script_mod.md, "chat", lambda *a, **k: "x")
    monkeypatch.setattr(script_mod.md, "extract_json", lambda t: {"promise": "p", "chapters": [{"title": "a"}, {"title": "b"}]})
    monkeypatch.setattr(script_mod, "_target_minutes", lambda: 6)
    with pytest.raises(RuntimeError, match="fewer than 3"):
        script_mod.write_script(Job(category="c", topic="T"), MagicMock(text="src"))


def test_write_script_logs_dropped_lines_and_applies_factcheck(monkeypatch, caplog):
    outline = {"promise": "p", "title_options": ["A", "B", "C"], "thumbnail_text": "TT", "music_mood": "mysterious_ambient",
               "chapters": [{"title": f"c{i}", "open_loop": "?"} for i in range(5)]}
    monkeypatch.setattr(script_mod.md, "chat", lambda *a, **k: "x")
    monkeypatch.setattr(script_mod.md, "extract_json", lambda t: outline)
    monkeypatch.setattr(script_mod, "_target_minutes", lambda: 6)
    monkeypatch.setattr(script_mod, "_section", lambda *a, **k: [Line("one."), Line("two.")])
    monkeypatch.setattr(script_mod, "ground", lambda lines, src: (lines, 1))
    monkeypatch.setattr(script_mod.factcheck, "check", lambda texts, src, topic, kind: {0: "fixed one."})
    with caplog.at_level("INFO"):
        sc = script_mod.write_script(Job(category="c", topic="T", direction="be kind"), MagicMock(text="src"))
    assert "fact-check dropped 1 line" in caplog.text and sc.sections[0].lines[0].text == "fixed one."


# ---------- longform package ----------
def test_prune_cache_removes_only_old_files(tmp_path):
    old, new = tmp_path / "old.mp4", tmp_path / "new.mp4"
    old.write_bytes(b"x")
    new.write_bytes(b"x")
    (tmp_path / "sub").mkdir()
    os.utime(old, (time.time() - 30 * 86400,) * 2)
    longform.prune_cache(tmp_path)
    assert not old.exists() and new.exists() and (tmp_path / "sub").exists()


def test_generate_long_wires_every_stage(monkeypatch, tmp_path):
    sc = Script(["T"], "TT", "p", [], "m", [Section("cold_open", "O", [Line("a b c."), Line("d e.")])])
    monkeypatch.setattr(longform.research, "gather", lambda job: MagicMock(text="s"))
    monkeypatch.setattr(longform.script_mod, "write_script", lambda job, src: sc)
    monkeypatch.setattr(longform.voice, "synthesize", lambda texts, v, d, **kw: [d / f"{i}.wav" for i in range(len(texts))])
    monkeypatch.setattr(longform, "make_visuals", lambda job, lines, d: {0: {}})
    rendered = MagicMock(video=tmp_path / "long.mp4", srt=tmp_path / "c.srt", chapters=[(0.0, "Intro")], duration=9.0,
                         thumb_frame=tmp_path / "f.png")
    monkeypatch.setattr(longform.render, "render", lambda *a, **k: rendered)
    monkeypatch.setattr(longform.cards, "thumbnail", lambda out, text, frame: out)
    monkeypatch.setattr(longform, "build_metadata", lambda job, sc, ch, src: "META")
    monkeypatch.setattr(longform, "derive_shorts", lambda job, sc: ["SHORT"])
    res = longform.generate_long(Job(category="c", topic="T"), tmp_path)
    assert res.video == rendered.video and res.meta == "META" and res.shorts == ["SHORT"] and res.duration == 9.0
    assert json.loads(next(tmp_path.glob("long-*/script.json")).read_text())["thumbnail_text"] == "TT"
