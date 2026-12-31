"""Tests for Tier 1 (storycraft), Tier 2 (charsheet), and Tier 3 (animation) modules."""
from __future__ import annotations

import base64
from pathlib import Path
from unittest.mock import MagicMock

from videogen import animation, characters, charsheet, nativeshort, storycraft
from videogen.longform.script import Line, _lines
from videogen.topics import Job


def _job(kind="main", lang="hi", topic="Hanuman leaps over the ocean"):
    return Job(category="ramayana", topic=topic, kind=kind, language=lang, languages=[lang], image_style="miniature art")


# ---------------- Tier 1: storycraft ----------------
def test_visual_bible_seed_prompts_and_shot_selection():
    job = _job()
    lines = [
        Line("हनुमान ने छलांग लगाई", image_prompt="Hanuman leaps", shot_type="wide", motion_prompt="Hanuman leaps high"),
        Line("महासागर शांत था", image_prompt="ocean calm", shot_type="medium"),
        Line("राक्षस ने रोका", image_prompt="Surasa appears", shot_type="action"),
        Line("सीता ने अंगूठी देखी", image_prompt="Sita smiles", shot_type="closeup"),
        Line("भक्ति की जीत", image_prompt="golden sunrise"),
    ]
    assert storycraft.story_seed("A") == storycraft.story_seed("A")
    assert storycraft.story_seed("") > 0

    vb_fb = storycraft.build_visual_bible(job, lines)
    assert "Hanuman" in vb_fb.character_looks and "consistent setting" in vb_fb.as_prompt_suffix()

    vb_llm = storycraft.build_visual_bible(job, lines, raw_bible={
        "setting": "Golden Lanka shore",
        "time_of_day": "dawn",
        "palette": "saffron and indigo",
        "lighting": "soft rim light",
        "camera_arc": "wide to close",
        "character_looks": {"Hanuman": "golden fur, mace"},
    })
    assert vb_llm.setting == "Golden Lanka shore" and vb_llm.character_looks["Hanuman"] == "golden fur, mace"
    assert storycraft.extract_visual_bible_dict({"visual_bible": {"setting": "X"}}) == {"setting": "X"}
    assert storycraft.extract_visual_bible_dict({"lines": []}) is None

    p0 = storycraft.compose_shot_prompt(lines[0], 0, vb_llm, job)
    assert "wide establishing" in p0 and "Golden Lanka shore" in p0 and "miniature art" in p0
    p4 = storycraft.compose_shot_prompt(lines[4], 4, vb_llm, _job(kind="cartoon"), cartoon=True)
    assert "medium cinematic" in p4

    assert "Hanuman leaps high" in storycraft.compose_motion_prompt(lines[0], 0, vb_llm)
    assert "dynamic forward tracking" in storycraft.compose_motion_prompt(lines[2], 2, vb_llm)

    assert storycraft.hero_shot_indices([], 3) == []
    assert storycraft.hero_shot_indices(lines, 0) == []
    assert storycraft.hero_shot_indices(lines, 10) == [0, 1, 2, 3, 4]
    assert storycraft.hero_shot_indices(lines, 3) == [0, 2, 4]
    assert storycraft.hero_shot_indices(lines, 4) == [0, 1, 2, 4]


def test_sfx_cues_synthesis_and_karaoke(tmp_path, monkeypatch):
    assert storycraft.sfx_cue(Line("x", sfx="conch"), 1, 3) == "conch"
    assert storycraft.sfx_cue(Line("intro"), 0, 3) == "bell"
    assert storycraft.sfx_cue(Line("कुरुक्षेत्र में शंख बजा"), 1, 4) == "conch"
    assert storycraft.sfx_cue(Line("बांसुरी की धुन"), 1, 4) == "flute"
    assert storycraft.sfx_cue(Line("plain middle line"), 1, 4) == "whoosh"
    assert storycraft.sfx_cue(Line("end"), 3, 4) == "bell"

    assert storycraft.synthesize_sfx("none", tmp_path / "x.wav") is None
    assert storycraft.synthesize_sfx("unknown", tmp_path / "x.wav") is None
    ok_calls = []
    monkeypatch.setattr(storycraft.subprocess, "run", lambda cmd, check=True: ok_calls.append(cmd))
    for name in ("bell", "conch", "flute", "wind", "thunder", "whoosh"):
        assert storycraft.synthesize_sfx(name, tmp_path / f"{name}.wav") == tmp_path / f"{name}.wav"
    assert len(ok_calls) == 6

    def boom(*a, **k):
        raise RuntimeError("no ffmpeg")
    monkeypatch.setattr(storycraft.subprocess, "run", boom)
    assert storycraft.synthesize_sfx("bell", tmp_path / "fail.wav") is None

    empty_k = storycraft.karaoke_chunks("", 2.0)
    assert empty_k == [(2.0, "")]
    chunks = storycraft.karaoke_chunks("श्री राम वन गए थे", 4.0, max_words=3)
    assert len(chunks) == 2 and r"\kf" in chunks[0][1]

    # _lines parses new optional storytelling fields
    parsed = _lines({"lines": [{"text": "Hi", "shot_type": "CLOSEUP", "motion_prompt": "m",
                                "speaker": "Sita", "emotion": "calm", "sfx": "bell"}]})
    assert parsed[0].shot_type == "closeup" and parsed[0].speaker == "Sita" and parsed[0].sfx == "bell"


# ---------------- Tier 2: charsheet ----------------
def test_charsheet_cache_mapping_and_gemini_frame(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CHARACTER_SHEETS_ENABLED", "true")
    job = _job()
    han = characters.find("Hanuman")[0]

    src_img = tmp_path / "gen.png"
    src_img.write_bytes(b"PNGDATA")
    # Generates once, then hits cache without invoking generator again
    calls = []
    p1 = charsheet.ensure_ref_sheet(han, job, generator=lambda pr, w, h, o: calls.append(pr) or [src_img])
    p2 = charsheet.ensure_ref_sheet(han, job, generator=lambda pr, w, h, o: calls.append(pr) or [src_img])
    assert p1 == p2 and p1.exists() and len(calls) == 1
    assert charsheet.load_refs("Hanuman flew") == [("Hanuman", p1)]

    # Disabled env returns empty / None for uncached char
    monkeypatch.setenv("CHARACTER_SHEETS_ENABLED", "false")
    rama = characters.find("Rama")[0]
    assert charsheet.ensure_ref_sheet(rama, job) is None
    assert charsheet.ensure_episode_sheets([Line("Rama")], job) == {}

    # Re-enable: generator returning None or raising exception handled cleanly
    monkeypatch.setenv("CHARACTER_SHEETS_ENABLED", "true")
    assert charsheet.ensure_ref_sheet(rama, job, generator=lambda *a: [None]) is None
    assert charsheet.ensure_ref_sheet(rama, job, generator=MagicMock(side_effect=RuntimeError("boom"))) is None

    monkeypatch.setattr(charsheet, "ensure_ref_sheet", lambda ch, j: p1 if ch.key == "Hanuman" else None)
    ep = charsheet.ensure_episode_sheets([Line("Hanuman and Rama")], job)
    assert ep == {"Hanuman": p1}
    assert charsheet.ref_images_for_lines([Line("Hanuman leaps"), Line("empty")], ep) == [[p1], []]

    # Gemini reference-conditioned frame: disabled, HTTP fail, exception, missing inline, success
    out = tmp_path / "frame.png"
    monkeypatch.setenv("CHARACTER_CONSISTENCY_GEMINI", "false")
    assert charsheet.generate_consistent_frame("p", [p1], out) is None
    monkeypatch.setenv("CHARACTER_CONSISTENCY_GEMINI", "true")
    monkeypatch.setenv("GOOGLE_API_KEY", "k")
    assert charsheet.generate_consistent_frame("p", [tmp_path / "missing.png"], out) is None

    monkeypatch.setattr(charsheet.requests, "post", lambda *a, **k: MagicMock(ok=False, status_code=429))
    assert charsheet.generate_consistent_frame("p", [p1], out) is None
    monkeypatch.setattr(charsheet.requests, "post", MagicMock(side_effect=RuntimeError("net")))
    assert charsheet.generate_consistent_frame("p", [p1], out) is None
    monkeypatch.setattr(charsheet.requests, "post", lambda *a, **k: MagicMock(
        ok=True, json=lambda: {"candidates": [{"content": {"parts": [{"text": "no image"}]}}]}
    ))
    assert charsheet.generate_consistent_frame("p", [p1], out) is None
    b64 = base64.b64encode(b"FAKEPNG").decode("ascii")
    monkeypatch.setattr(charsheet.requests, "post", lambda *a, **k: MagicMock(
        ok=True, json=lambda: {"candidates": [{"content": {"parts": [{"inlineData": {"data": b64}}]}}]}
    ))
    got = charsheet.generate_consistent_frame("p", [p1], out)
    assert got == out and out.read_bytes() == b"FAKEPNG"


# ---------------- Tier 3: animation ----------------
def test_animation_modes_xfade_sfx_multivoice_and_lipsync(tmp_path, monkeypatch):
    img = tmp_path / "i.png"
    img.write_bytes(b"png")
    aud = tmp_path / "a.wav"
    aud.write_bytes(b"wav")
    clip = tmp_path / "c.mp4"
    clip.write_bytes(b"mp4")
    lines = [
        Line("Hook", shot_type="wide", speaker="narrator"),
        Line("Battle", shot_type="action", speaker="Durga"),
        Line("End", shot_type="closeup", speaker="Durga"),
    ]
    vb = storycraft.build_visual_bible(_job(), lines)

    monkeypatch.setattr(animation.lf_render, "_ff", lambda *a: Path(a[-1]).write_bytes(b"mp4"))
    monkeypatch.setattr(animation.lf_render, "pingpong", lambda s, d: d.write_bytes(b"pp") and d or d)
    monkeypatch.setattr(animation.lf_render, "render_clip", lambda s, d, o, w, h, f: o.write_bytes(b"clip") and o or o)
    monkeypatch.setattr(animation.lf_render, "_concat", lambda c, o, t: o.write_bytes(b"cat"))

    # hero mode animates & loops; fallback works when chain.animate raises
    monkeypatch.setenv("SHORT_ANIMATE_MODE", "hero")
    monkeypatch.setenv("SHORT_HERO_CLIPS", "bad")
    assert animation._hero_limit() == 3
    monkeypatch.setenv("SHORT_HERO_CLIPS", "2")
    monkeypatch.setattr(animation.chain, "animate", lambda items, out: {items[0]["id"]: clip})
    res_clips = animation.animate_storyboard(lines, [img] * 3, [2.0, 2.0, 2.0], vb, tmp_path, audio_segs=[aud] * 3)
    assert len(res_clips) == 3

    # pingpong error falls back to raw clip
    monkeypatch.setattr(animation.lf_render, "pingpong", MagicMock(side_effect=RuntimeError("pp fail")))
    monkeypatch.setenv("SHORT_ANIMATE_MODE", "all")
    assert len(animation.animate_storyboard(lines, [img] * 3, [2.0, 2.0, 2.0], vb, tmp_path)) == 3

    # chain.animate error falls back to Ken Burns
    monkeypatch.setattr(animation.chain, "animate", MagicMock(side_effect=RuntimeError("gpu down")))
    assert len(animation.animate_storyboard(lines, [img] * 3, [2.0, 2.0, 2.0], vb, tmp_path)) == 3

    # lip-sync hook: no-op when unset, runs when set on closeup character shot, falls back on error
    monkeypatch.delenv("LIPSYNC_CMD", raising=False)
    assert animation.apply_lipsync_if_enabled(clip, aud, "Durga", "closeup", tmp_path / "lip.mp4") == clip
    monkeypatch.setenv("LIPSYNC_CMD", "fake-lip {video} {audio} {out}")
    monkeypatch.setattr(animation.subprocess, "run", lambda cmd, check=True: Path(cmd[-1]).write_bytes(b"lip"))
    assert animation.apply_lipsync_if_enabled(clip, aud, "Durga", "closeup", tmp_path / "lip.mp4") == tmp_path / "lip.mp4"
    monkeypatch.setattr(animation.subprocess, "run", MagicMock(side_effect=RuntimeError("lip boom")))
    assert animation.apply_lipsync_if_enabled(clip, aud, "Durga", "closeup", tmp_path / "lip2.mp4") == clip

    # invalid SHORT_ANIMATE_MODE defaults to hero
    monkeypatch.setenv("SHORT_ANIMATE_MODE", "weird")
    assert animation.animate_mode() == "hero"

    # xfade: single clip, multi-clip success, multi-clip failure fallback
    assert animation.concat_with_xfade([clip], [2.0], tmp_path / "one.mp4") == tmp_path / "one.mp4"
    assert animation.concat_with_xfade([clip, clip, clip], [2.0, 2.0, 2.0], tmp_path / "xf.mp4", 0.2) == tmp_path / "xf.mp4"
    monkeypatch.setattr(animation.lf_render, "_ff", MagicMock(side_effect=RuntimeError("xf fail")))
    assert animation.concat_with_xfade([clip, clip], [2.0, 2.0], tmp_path / "xf2.mp4", 0.2) == tmp_path / "xf2.mp4"

    # mix_audio_with_sfx with & without music
    ass = tmp_path / "c.ass"
    ass.write_text("[Events]\n", encoding="utf-8")
    monkeypatch.setattr(animation.lf_render, "_ff", lambda *a: Path(a[-1]).write_bytes(b"final"))
    monkeypatch.setattr(storycraft, "synthesize_sfx", lambda name, p: (p.parent.mkdir(parents=True, exist_ok=True) or p.write_bytes(b"sfx")) and p)
    music = tmp_path / "m.mp3"
    music.write_bytes(b"m")
    assert animation.mix_audio_with_sfx(clip, aud, lines, [2.0, 2.0, 2.0], ass, tmp_path, music, 6.0, tmp_path / "f1.mp4", tmp_path / "sfx")
    assert animation.mix_audio_with_sfx(clip, aud, lines, [2.0, 2.0, 2.0], ass, tmp_path, None, 6.0, tmp_path / "f2.mp4", tmp_path / "sfx")

    # multi-voice speaker selection & synthesis
    assert animation.speaker_voice("narrator", "George", "hi") == "George"
    assert animation.speaker_voice("Durga", "George", "hi") == "hi-IN-SwaraNeural"
    assert animation.speaker_voice("Sita", "af_heart", "en") == "af_bella"
    seen = []
    def synth(texts, voice, od):
        seen.append((texts[0], voice))
        return [aud], "edge_tts"
    monkeypatch.setenv("MULTIVOICE_ENABLED", "false")
    assert animation.synthesize_multivoice(lines, "George", "hi", tmp_path, synth)[1] == "edge_tts"
    seen.clear()
    monkeypatch.setenv("MULTIVOICE_ENABLED", "true")
    segs, prov = animation.synthesize_multivoice(lines, "George", "hi", tmp_path, synth)
    assert len(segs) == 3 and prov == "edge_tts" and seen[0][1] == "George" and seen[1][1] == "hi-IN-SwaraNeural"

    # write_ass supports both karaoke and static fallback
    ak = nativeshort.write_ass([(0.0, 2.0, "श्री राम गए")], tmp_path / "k.ass", karaoke=True)
    ast = nativeshort.write_ass([(0.0, 2.0, "श्री राम गए")], tmp_path / "s.ass", karaoke=False)
    assert r"\kf" in ak.read_text(encoding="utf-8") and r"\kf" not in ast.read_text(encoding="utf-8")
