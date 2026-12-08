import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from videogen import longform, pipeline
from videogen import metadata as md
from videogen.longform import render, script as sc, voice
from videogen.longform.research import Sources
from videogen.topics import Job, State


def test_fact_check_drops_unsupported_numbers():
    src = "Voyager 1 launched in 1977 and is 24,000,000,000 km away."
    assert sc.unsupported_numbers("It launched in 1977.", src) == set()
    assert sc.unsupported_numbers("It launched in 1981.", src) == {"1981"}
    assert sc.unsupported_numbers("It has 3 instruments.", src) == set()      # small numbers are not checked
    assert sc.unsupported_numbers("It is 24000000000 km away.", src) == set()  # comma-insensitive
    lines = [sc.Line("Launched in 1977."), sc.Line("Weighs 722 kg."), sc.Line("Still talking."), sc.Line("Very far.")]
    kept, dropped = sc.ground(lines, src)
    assert dropped == 1 and [x.text for x in kept] == ["Launched in 1977.", "Still talking.", "Very far."]
    assert sc.ground(lines, "")[1] == 0


def test_chapter_lines_rules():
    ok = [(0.0, "Intro"), (30.0, "A"), (95.5, "B"), (3700.0, "C")]
    assert render.chapter_lines(ok) == ["0:00 Intro", "0:30 A", "1:35 B", "1:01:40 C"]
    assert render.chapter_lines(ok[:2]) == []                       # fewer than 3
    assert render.chapter_lines([(0.0, "I"), (5.0, "A"), (40.0, "B")]) == []   # chapter under 10s
    assert render.chapter_lines([(2.0, "I"), (30.0, "A"), (60.0, "B")]) == []  # must start at 0


def test_srt(tmp_path):
    segs = [render.Segment(2.5, Path("a"), chapter="C1"), render.Segment(3.0, Path("b"), text="Hello there."),
            render.Segment(1.0, Path("c"), text="Bye.")]
    out = render.write_srt(segs, tmp_path / "x.srt").read_text()
    assert "1\n00:00:02,500 --> 00:00:05,450\nHello there." in out and "2\n00:00:05,500" in out


def fake_chat(prompt, **kw):
    if "Plan ONE video" in prompt:
        return json.dumps({
            "title_options": ["A", "B", "C"], "thumbnail_text": "STILL ALIVE?", "promise": "You will know why.",
            "hashtags": ["space"], "music_mood": "bogus",
            "chapters": [{"title": f"Ch{i}", "points": ["p"], "open_loop": f"Q{i}?"} for i in range(1, 5)]})
    return json.dumps({"lines": [{"text": "Launched in 1977.", "query": "rocket launch"},
                                 {"text": "Wrong year 1999.", "query": "space"},
                                 {"text": "Still talking.", "query": "antenna"},
                                 {"text": "Far away.", "query": "stars"}]})


@pytest.fixture
def fake_llm(monkeypatch):
    monkeypatch.setattr(md, "chat", fake_chat)
    monkeypatch.setenv("LONGFORM_MINUTES", "6")


def test_write_script(fake_llm):
    job = Job(category="space", topic="Voyager", voice="af_heart", hashtags=["x"])
    s = sc.write_script(job, Sources("Voyager launched in 1977."))
    kinds = [x.kind for x in s.sections]
    assert kinds[0] == "cold_open" and kinds[-1] == "payoff" and kinds.count("chapter") == 4
    assert all("1999" not in ln.text for x in s.sections for ln in x.lines)   # fact-check applied
    assert s.music_mood == "mysterious_ambient" and s.chapters[0].open_loop == "Q1?"
    meta = longform.build_metadata(job, s, [(0, "Intro"), (40, "A"), (90, "B")], Sources("", [("Voyager 1", "http://w/V")]))
    assert "0:40 A" in meta.description and "http://w/V" in meta.description and meta.title == "A"
    shorts = longform.derive_shorts(job, s)
    assert len(shorts) == 3 and shorts[0]["format"] == "short" and "Open question" in shorts[0]["context"]


def test_pipeline_long_format_queues_shorts(tmp_path, monkeypatch):
    (tmp_path / "t.yaml").write_text("categories:\n  a:\n    format: long\n    topics: [Big topic]\n")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PEXELS_API_KEY", "test")
    calls = []

    def fake_long(job, runs):
        v = runs / "long.mp4"
        v.parent.mkdir(parents=True, exist_ok=True)
        v.write_bytes(b"v")
        calls.append(job.format)
        return longform.LongResult(v, v, v, md.Metadata("T", "D", ["a"]),
                                   [{"topic": "Big topic: Ch1", "context": "c", "format": "short"}], 480.0, None)

    monkeypatch.setattr(longform, "generate_long", fake_long)

    class YT:
        def configured(self): return True
        def upload(self, video, meta, **kw):
            calls.append(kw)
            return "VID1"

    monkeypatch.setitem(pipeline.UPLOADERS, "youtube", YT())
    monkeypatch.setitem(pipeline.UPLOADERS, "instagram", SimpleNamespace(configured=lambda: False))
    pipeline.run_once(str(tmp_path / "t.yaml"))
    assert calls[0] == "long" and calls[1]["shorts"] is False and "thumbnail" in calls[1]
    st = State(tmp_path / "data" / "state.json")
    assert st.data["queue"][0]["entry"]["link"] == "https://youtu.be/VID1"
    assert st.data["queue"][0]["category"] == "a" and st.data["history"][0]["duration"] == 480.0


def test_short_description_gets_link():
    job = Job(category="a", topic="T", link="https://youtu.be/X")
    m = md.generate_metadata(job, {"scenes": [{"script_line": "hi"}]})
    assert m.description.endswith("Full video: https://youtu.be/X")


def test_longform_voice_synthesizes_hindi(monkeypatch, tmp_path):
    calls = []
    from videogen import nativeshort
    monkeypatch.setattr(nativeshort, "_tts", lambda lang, texts, v, out, kids=False: calls.append((lang, texts, kids)) or ([tmp_path / "1.wav"], "gemini"))
    res = voice.synthesize(["श्री राम की कथा"], "Charon", tmp_path / "out", language="hi", kids=True)
    assert len(res) == 1 and calls == [("hi", ["श्री राम की कथा"], True)]


def test_pixabay_rendition_cache_and_attribution(tmp_path, monkeypatch):
    from unittest.mock import MagicMock
    from videogen.longform import footage
    vids = {"large": {"url": "u4k", "width": 3840}, "medium": {"url": "u1440", "width": 2560},
            "small": {"url": "u1080", "width": 1920}, "tiny": {"url": "u720", "width": 1280}}
    assert footage.Footage._closest_to_1080p(vids)["url"] == "u1080"
    assert footage.Footage._closest_to_1080p({"x": {"url": "u", "width": 640}}) is None
    monkeypatch.setenv("PIXABAY_API_KEY", "k")
    monkeypatch.delenv("PEXELS_API_KEY", raising=False)
    get = MagicMock(return_value=MagicMock(json=lambda: {"hits": [{"id": 7, "duration": 9, "videos": vids}]}))
    monkeypatch.setattr(footage.requests, "get", get)
    f = footage.Footage(tmp_path)
    assert f._search("sunrise") == [("pixabay-7", "u1080", 9.0)]
    footage.Footage(tmp_path)._search("sunrise")           # a new instance hits the 24h disk cache
    assert get.call_count == 1
    assert "safesearch" in get.call_args.kwargs["params"]
    assert "Pexels / Pixabay" in md.Metadata("T", "Short desc", ["a"]).youtube_description()


def test_cartoon_longform_script(monkeypatch):
    job = Job(category="moral_stories", topic="The lion and the mouse", kind="cartoon", format="long", language="hi")
    sources = Sources("fable", [])
    seen = []

    def fake_chat(prompt, **kw):
        seen.append(prompt)
        if "chapters" in prompt:
            return '{"title_options": ["Title"], "thumbnail_text": "Thumb", "promise": "Promise", "chapters": [{"title": "Ch1", "points": ["p1"], "open_loop": "loop?"}, {"title": "Ch2", "points": ["p2"], "open_loop": "loop2?"}, {"title": "Ch3", "points": ["p3"]}]}'
        return '{"lines": [{"text": "line one", "query": "lion"}]}'

    monkeypatch.setattr(md, "chat", fake_chat)
    script_obj = sc.write_script(job, sources)
    assert script_obj.title_options == ["Title"] and any("children aged 3-9" in p for p in seen)


def test_cards_chapter_card_english_and_hindi(tmp_path):
    from videogen.longform import cards
    p_en = tmp_path / "card_en.png"
    cards.chapter_card(p_en, 1, "The Beginning", 640, 360)
    assert p_en.exists()

    p_hi = tmp_path / "card_hi.png"
    cards.chapter_card(p_hi, 2, "धर्म का मार्ग", 640, 360)
    assert p_hi.exists()
