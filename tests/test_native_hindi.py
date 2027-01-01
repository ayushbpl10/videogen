import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from videogen import generate, metadata as md, nativeshort as ns, pipeline, safety, status
from videogen.longform.script import Line
from videogen.metadata import Metadata
from videogen.topics import Job, State, build_job, load_topics


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    return tmp_path


def hindi_job(**kw):
    return Job(category="ramayana", topic="Bharata and the sandals", language="hi", languages=["hi"], image_style="oil painting", **kw)


# ---------------- script ----------------
def script_json(n=7, mood="mysterious_ambient"):
    return json.dumps({"music_mood": mood, "lines": [{"text": f"पंक्ति {i}", "image_prompt": f"scene {i} of Rama"} for i in range(n)]})


def test_write_script_returns_lines_and_mood(monkeypatch):
    seen = {}
    monkeypatch.setattr(ns.md, "chat", lambda prompt, **k: seen.setdefault("p", prompt) and script_json())
    lines, mood = ns.write_script(hindi_job(), MagicMock(text="source text"))
    assert len(lines) == 7 and lines[0].image_prompt == "scene 0 of Rama" and mood == "mysterious_ambient"
    assert "Hindi" in seen["p"] and "Devanagari" in seen["p"] and "source text" in seen["p"] and "send-prompt" in seen["p"]


def test_write_script_cast_mood_fallback_and_retries(monkeypatch):
    job = Job(category="c", topic="Rama and Sita in exile", language="hi", languages=["hi"])
    seen = {}
    replies = iter(["not json", script_json(3), script_json(7, mood="made-up-mood")])
    monkeypatch.setattr(ns.md, "chat", lambda prompt, **k: seen.setdefault("p", prompt) and next(replies))
    lines, mood = ns.write_script(job, MagicMock(text=""))
    assert len(lines) == 7 and mood == ns.MOODS[0]                       # unusable replies retried; unknown mood replaced
    assert "Cast reference" in seen["p"] and "rely on the well-known" in seen["p"]
    monkeypatch.setattr(ns.md, "chat", lambda *a, **k: "never json")
    with pytest.raises(RuntimeError, match="could not write"):
        ns.write_script(job, MagicMock(text=""))


# ---------------- captions ----------------
def test_ass_helpers(tmp_path):
    assert ns.ass_time(0) == "0:00:00.00" and ns.ass_time(61.5) == "0:01:01.50" and ns.ass_time(3725.25) == "1:02:05.25"
    assert ns.chunks("एक दो तीन चार पाँच छह सात") == ["एक दो तीन चार", "पाँच छह सात"] and ns.chunks("") == [""]
    assert ns._fpath(Path("C:\\videogen\\x.ass")) == "C\\:/videogen/x.ass"
    out = ns.write_ass([(0.0, 2.0, "एक दो {तीन} चार\nपाँच छह"), (2.0, 1.0, "अंत")], tmp_path / "c.ass")
    text = out.read_text(encoding="utf-8")
    assert "PlayResX: 1080" in text and "Noto Sans Devanagari" in text and "{तीन}" not in text and "(तीन)" in text
    dialogue = [ln for ln in text.splitlines() if ln.startswith("Dialogue")]
    assert len(dialogue) == 3 and dialogue[0].startswith("Dialogue: 0,0:00:00.00,") and "अंत" in dialogue[-1] and r"\kf" in dialogue[-1]


# ---------------- narration and images ----------------
def test_tts_dispatch(monkeypatch, tmp_path):
    monkeypatch.setattr(ns.lf_voice, "synthesize", lambda t, v, d: ["kokoro-audio"])
    assert ns._tts("en", ["x"], "af_heart", tmp_path) == (["kokoro-audio"], "kokoro")


def test_images_fill_gaps_with_nearest_and_fail_when_none(monkeypatch, tmp_path):
    lines = [Line(f"l{i}", "", f"p{i}") for i in range(4)]
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    seen = {}
    monkeypatch.setattr(ns.chain, "images", lambda prompts, w, h, out: seen.update(p=prompts, size=(w, h)) or [a, None, None, b])
    out = ns._images(hindi_job(), lines, tmp_path)
    assert out == [a, a, b, b] and seen["size"] == (768, 1152) and all("oil painting" in p and "no mockery" in p for p in seen["p"])
    monkeypatch.setenv("ALLOW_TEXT_CARDS_ON_EXHAUSTION", "true")
    monkeypatch.setattr(ns.chain, "images", lambda *a: [None, None, None, None])
    cards_out = ns._images(hindi_job(), lines, tmp_path)
    assert len(cards_out) == 4 and all(c.exists() for c in cards_out)
    monkeypatch.setenv("ALLOW_TEXT_CARDS_ON_EXHAUSTION", "false")
    with pytest.raises(ns.ProviderExhausted):
        ns._images(hindi_job(), lines, tmp_path)
    # Main Short with <50% unique AI images also raises ProviderExhausted (prevents 1-image slideshow)
    monkeypatch.setattr(ns.chain, "images", lambda *a: [a_img if False else tmp_path / "a.png", None, None, None])
    with pytest.raises(ns.ProviderExhausted, match="unique illustrations"):
        ns._images(hindi_job(), lines, tmp_path)


# ---------------- rendering ----------------
def render_rig(monkeypatch, music):
    calls = {"ff": [], "kb": [], "concat": []}
    monkeypatch.setattr(ns.lf_voice, "duration", lambda p: 2.0)
    monkeypatch.setattr(ns.lf_render, "render_kenburns", lambda img, d, out, w, h, fps, i: calls["kb"].append((w, h, i)) or out)
    monkeypatch.setattr(ns.lf_render, "_concat", lambda parts, out, lst: calls["concat"].append(len(parts)))
    monkeypatch.setattr(ns.lf_render, "_ff", lambda *a: calls["ff"].append(a))
    monkeypatch.setattr(ns.lf_render, "_music", lambda mood: music)
    monkeypatch.setattr(ns.lf_render, "_encode_args", lambda: ["-c:v", "libx264"])
    return calls


@pytest.mark.parametrize("music", [Path("/m.mp3"), None])
def test_render_video_filters_for_music_and_plain(monkeypatch, tmp_path, music):
    calls = render_rig(monkeypatch, music)
    monkeypatch.setenv("SHORT_ANIMATE_MODE", "off")
    monkeypatch.setenv("SHORT_XFADE_SEC", "0")
    monkeypatch.setenv("SHORT_SFX_ENABLED", "false")
    lines = [Line("एक दो"), Line("तीन चार")]
    video, voice_wav, total = ns.render_video(lines, [tmp_path / "a.wav"] * 2, [tmp_path / "i.png"] * 2, "mood", tmp_path, with_music=bool(music))
    cmd = " ".join(map(str, calls["ff"][-1]))
    assert calls["concat"] == [2, 2] and total == 4.0
    assert "ass=filename=" in cmd and "fontsdir=" in cmd and "loudnorm" in cmd and (("sidechaincompress" in cmd) == bool(music))
    assert (tmp_path / "captions.ass").exists() and video.name == "short.mp4" and voice_wav.name == "voice.wav"
    music_off = render_rig(monkeypatch, Path("/m.mp3"))
    ns.render_video(lines, [tmp_path / "a.wav"] * 2, [tmp_path / "i.png"] * 2, "mood", tmp_path, with_music=False)
    assert "sidechaincompress" not in " ".join(map(str, music_off["ff"][-1]))


def ff(*a):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *a], check=True)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_real_vertical_render_with_burned_devanagari_captions(tmp_path, monkeypatch):
    from PIL import Image
    monkeypatch.setenv("LONGFORM_PRESET", "ultrafast")
    monkeypatch.setenv("OPENREELS_DIR", str(tmp_path / "none"))                      # no music: keeps the test fast
    img = tmp_path / "i.png"
    Image.new("RGB", (768, 1152), (30, 60, 120)).save(img)
    audio = []
    for i in range(2):
        a = tmp_path / f"a{i}.wav"
        ff("-f", "lavfi", "-i", "sine=f=300:d=1.5", "-ar", "24000", "-ac", "1", "-c:a", "pcm_f32le", str(a))
        audio.append(a)
    lines = [Line("भरत ने सिंहासन ठुकरा दिया"), Line("राम की खड़ाऊँ रखकर राज्य चलाया")]
    video, _, total = ns.render_video(lines, audio, [img, img], "mysterious_ambient", tmp_path / "out", with_music=True)
    from videogen import postprocess
    info = postprocess.probe(video)
    assert (info["width"], info["height"], info["vcodec"], info["pix_fmt"], info["acodec"]) == (1080, 1920, "h264", "yuv420p", "aac")
    assert abs(info["duration"] - total) < 0.4
    plain = tmp_path / "plain.mp4"
    ff("-f", "lavfi", "-i", "color=c=0x1e3c78:s=1080x1920:d=1:r=30", "-pix_fmt", "yuv420p", str(plain))
    frame_with, frame_without = tmp_path / "w.png", tmp_path / "wo.png"
    ff("-ss", "0.5", "-i", str(video), "-frames:v", "1", str(frame_with))
    ff("-ss", "0.5", "-i", str(plain), "-frames:v", "1", str(frame_without))
    bottom = lambda p: Image.open(p).convert("L").crop((0, 1300, 1080, 1560))        # noqa: E731
    assert max(bottom(frame_with).getdata()) > 200                                    # bright caption pixels exist
    assert max(bottom(frame_without).getdata()) < 120


# ---------------- end to end wiring ----------------
def test_generate_wires_every_stage(monkeypatch, tmp_path):
    stages = []
    monkeypatch.setattr(ns.status, "set_stage", lambda s, **k: stages.append(s))
    monkeypatch.setattr(ns.research, "gather", lambda job: MagicMock(text="src"))
    monkeypatch.setattr(ns, "write_script", lambda job, src: ([Line("एक", "", "p1"), Line("दो", "", "p2")], "mood"))
    monkeypatch.setattr(ns.factcheck, "check", lambda texts, src, topic, kind: {1: "दो (सुधारा)"})
    monkeypatch.setattr(ns.safety, "vet", lambda texts, topic, lang, label, **k: [t + "!" for t in texts])
    monkeypatch.setattr(ns, "_tts", lambda lang, texts, voice, d, **k: ([tmp_path / "a.wav"] * len(texts), "elevenlabs"))
    monkeypatch.setattr(ns, "_images", lambda job, lines, d, **k: [tmp_path / "i.png"] * len(lines))
    monkeypatch.setattr(ns, "render_video", lambda lines, audio, images, mood, out, with_music, **k: (tmp_path / "short.mp4", tmp_path / "v.wav", 4.0))
    monkeypatch.setattr(ns.postprocess, "finalize", lambda v, a: (v, ["fps 10"]))
    res = ns.generate(hindi_job(), tmp_path)
    assert [s["script_line"] for s in res.score["scenes"]] == ["एक!", "दो (सुधारा)!"] and res.score["scenes"][0]["visual_prompt"] == "p1!"
    assert res.score["language"] == "hi" and res.score["tts"] == "elevenlabs" and res.video == tmp_path / "short.mp4"
    assert stages == ["research", "script", "voice", "visuals", "render", "postprocess"]


def test_generate_video_dispatches_non_english_to_native(monkeypatch, tmp_path):
    called = {}
    monkeypatch.setattr(ns, "generate", lambda job, root: called.setdefault("job", job) and "native-result")
    assert generate.generate_video(hindi_job(), tmp_path) == "native-result" and called["job"].language == "hi"


def test_native_generate_propagates_a_safety_hold(monkeypatch, tmp_path):
    monkeypatch.setattr(ns.research, "gather", lambda job: MagicMock(text=""))
    monkeypatch.setattr(ns, "write_script", lambda job, src: ([Line("x", "", "p")], "m"))
    monkeypatch.setattr(ns.factcheck, "check", lambda *a: {})
    monkeypatch.setattr(ns.safety, "vet", lambda *a, **k: (_ for _ in ()).throw(safety.ContentBlocked(["why"])))
    with pytest.raises(safety.ContentBlocked):
        ns.generate(hindi_job(), tmp_path)


# ---------------- languages in topics, pipeline, cli, metadata, youtube ----------------
def cfg(tmp_path, body):
    p = tmp_path / "t.yaml"
    p.write_text(body)
    return load_topics(p)


def test_build_job_languages(tmp_path):
    c = cfg(tmp_path, "defaults: {languages: [en, hi]}\ncategories:\n  a: {topics: [X]}\n")
    j = build_job(c, "a", "X")
    assert (j.language, j.languages) == ("en", ["en", "hi"])
    j = build_job(c, "a", {"topic": "X", "language": "hi", "languages": ["hi"]})
    assert (j.language, j.languages) == ("hi", ["hi"])
    j = build_job(cfg(tmp_path, "categories:\n  a: {topics: [X]}\n"), "a", "X")
    assert (j.language, j.languages) == ("hi", ["hi"])
    j = build_job(cfg(tmp_path, "categories:\n  a: {topics: [X], language: hi}\n"), "a", "X")
    assert (j.language, j.languages) == ("hi", ["hi"])
    j_long = build_job(cfg(tmp_path, "categories:\n  a: {topics: [X], format: long, language: hi}\n"), "a", "X")
    assert j_long.format == "long" and j_long.language == "hi"
    with pytest.raises(ValueError, match="language must be"):
        Job(category="c", topic="t", language="en", languages=["en", "fr"]).validate()


def test_variants_queue_runs_the_other_language_the_same_day(tmp_path, monkeypatch):
    (tmp_path / "t.yaml").write_text("defaults: {languages: [en, hi]}\ncategories:\n  a: {topics: [A1, A2]}\n")
    video = tmp_path / "v.mp4"
    video.write_bytes(b"v")
    langs = []
    monkeypatch.setenv("PEXELS_API_KEY", "k")
    monkeypatch.setattr(generate, "generate_video", lambda job, runs: langs.append(job.language) or generate.Result(video, {"scenes": [{"script_line": "x"}]}, tmp_path))
    monkeypatch.setattr(pipeline.metadata, "generate_metadata", lambda j, s: Metadata("T", "D", [], language=j.language))
    monkeypatch.setattr(pipeline, "_duration", lambda v: 5.0)
    first = pipeline.run_once(str(tmp_path / "t.yaml"), upload=False)
    assert langs == ["en"] and first["variants"][0]["entry"]["language"] == "hi"
    st = State(tmp_path / "data" / "state.json")
    assert pipeline.sameday_pending() and st.data["queue"][0]["entry"]["topic"] == "A1" and st.data["queue"][0]["entry"]["languages"] == ["hi"]
    second = pipeline.run_once(str(tmp_path / "t.yaml"), upload=False)
    assert langs == ["en", "hi"] and second["job"]["language"] == "hi" and second["variants"] == []        # no further fan-out
    assert not pipeline.sameday_pending() and State(tmp_path / "data" / "state.json").data["used"] == {"a": ["A1"]}


def test_scheduler_runs_the_variants_after_the_main_video(monkeypatch):
    from videogen import cli
    runs, flags = [], iter([True, True, False])
    monkeypatch.setattr(cli.pipeline, "run_once", lambda f, profile="main": runs.append(f))
    monkeypatch.setattr(cli.pipeline, "sameday_pending", lambda profile="main": next(flags))
    cli._run_with_retries()
    assert len(runs) == 3                                                           # main + two variants
    runs.clear()
    monkeypatch.setenv("MAX_LANGUAGE_VARIANTS", "1")
    monkeypatch.setattr(cli.pipeline, "sameday_pending", lambda profile="main": True)
    cli._run_with_retries()
    assert len(runs) == 2                                                           # capped


def test_cli_language_flag(monkeypatch, capsys):
    import argparse
    from videogen import cli
    got = {}
    monkeypatch.setattr(cli.pipeline, "run_once", lambda f, c, t, o, upload, profile="main": got.update(o=o) or {"video": "v", "archive": "a", "done": {}})
    a = argparse.Namespace(category=None, topic=None, format=None, visuals=None, platform=None, archetype=None, pacing=None,
                           voice=None, no_music=False, direction=None, upload=None, no_upload=True, language="hi,en")
    cli.cmd_run(a)
    assert got["o"]["language"] == "hi" and got["o"]["languages"] == ["hi", "en"]
    a.language = "hi"
    cli.cmd_run(a)
    assert got["o"]["languages"] == ["hi"]
    a.language = None
    cli.cmd_run(a)
    assert got["o"]["language"] is None and got["o"]["languages"] is None


def test_hindi_metadata_prompt_fallback_and_language(monkeypatch):
    job = hindi_job()
    score = {"scenes": [{"script_line": "भरत ने राज्य ठुकरा दिया"}]}
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    fb = md.generate_metadata(job, score)
    assert fb.title == "भरत ने राज्य ठुकरा दिया" and fb.language == "hi"
    assert md.fallback_metadata(Job(category="c", topic="English Topic"), {"scenes": []}).title == "English Topic"
    monkeypatch.setenv("GOOGLE_API_KEY", "k")
    seen = {}
    monkeypatch.setattr(md, "chat", lambda prompt, **k: seen.setdefault("p", prompt) and json.dumps({"title": "शीर्षक", "ig_hook": "हुक", "description": "विवरण।", "hashtags": ["रामायण"]}))
    m = md.generate_metadata(job, score)
    assert "Hindi (Devanagari)" in seen["p"] and m.language == "hi" and m.title == "शीर्षक"


def test_youtube_declares_the_language(monkeypatch, tmp_path):
    from videogen.uploaders import youtube
    svc = MagicMock()
    svc.videos().insert.return_value.next_chunk.return_value = (None, {"id": "V"})
    monkeypatch.setattr(youtube, "_service", lambda profile="": svc)
    monkeypatch.setattr(youtube, "MediaFileUpload", MagicMock())
    youtube.upload(tmp_path / "v.mp4", Metadata("शीर्षक", "विवरण", ["a"], language="hi"))
    body = svc.videos().insert.call_args.kwargs["body"]["snippet"]
    assert body["defaultLanguage"] == "hi" and body["defaultAudioLanguage"] == "hi"


def test_safety_marks_its_stage(monkeypatch):
    monkeypatch.setenv("SAFETY_REVIEW", "true")
    monkeypatch.setattr(safety.md, "chat", lambda *a, **k: '{"issues": []}')
    safety.vet(["Rama kept his word."], "Rama", "en")
    assert status.read()["stage"] == "safety"


def test_dashboard_shows_safety_node_and_language(monkeypatch, tmp_path):
    from videogen import dashboard
    d = dashboard.collect()
    assert [n["id"] for n in d["workflow"]][:4] == ["topic", "script", "safety", "voice"] and len(d["workflow"]) == 11
    status.set_stage("safety")
    assert dashboard.render_page("workflow", dashboard.collect()).count('class="node active"') == 1
    lib = tmp_path / "data" / "library" / "2026-12-02-0900-x"
    lib.mkdir(parents=True)
    (lib / "short.mp4").write_bytes(b"x")
    (lib / "meta.json").write_text(json.dumps({"title": "T", "topic": "t", "category": "c", "format": "short", "language": "hi", "created": "2026-12-02T09:00:00"}))
    assert "&middot; hi</small>" in dashboard.render_page("work", dashboard.collect())
