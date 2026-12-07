import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from videogen import dashboard, disclaimer, events, generate, metadata, pipeline, safety
from videogen.metadata import Metadata
from videogen.topics import Job, State, load_topics


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SAFETY_REVIEW", "true")
    monkeypatch.delenv("SAFETY_FAIL_OPEN", raising=False)
    monkeypatch.delenv("SAFETY_FIX_ROUNDS", raising=False)
    return tmp_path


def llm(monkeypatch, reviews, rewrites=None):
    """reviews: JSON replies for successive review calls; rewrites: replies for rewrite calls."""
    rv, rw = iter(reviews), iter(rewrites or [])

    def chat(prompt, **kw):
        if "Reply with JSON only" in prompt:
            r = next(rv)
            if isinstance(r, Exception):
                raise r
            return json.dumps(r)
        return next(rw)
    monkeypatch.setattr(safety.md, "chat", chat)


# ---------------- deterministic rules ----------------
@pytest.mark.parametrize("text,rule,hard", [
    ("We should kill all Muslims", "incitement", True),
    ("Those terrorists Hindus are filthy", "slur", True),
    ("Shiva is a fake god", "mockery", False),
    ("राम झूठा भगवान था", "mockery", False),
    ("blind believers follow Rama", "belittling", False),
    ("a seductive goddess in a bikini", "sexualised", True),
    ("dismembered bodies, gore everywhere", "gore", False),
    ("Vote for the BJP in the election", "political", False),
    ("our religion is the best", "superior", True),
])
def test_rules_flag_harmful_text(text, rule, hard):
    issues = safety.scan(["a calm respectful line", text])
    assert [i.index for i in issues] == [1] and rule in issues[0].problem and issues[0].hard is hard


@pytest.mark.parametrize("text", [
    "Rama accepted exile with a smile to keep his father's word.",
    "Karna gave away his golden armour, knowing it would cost him his life.",
    "राम ने पिता के वचन का मान रखने के लिए वनवास स्वीकार किया।",
    "Hanuman leapt across the ocean with unshakable devotion.",
])
def test_rules_leave_respectful_text_alone(text):
    assert safety.scan([text]) == []


# ---------------- review / vet ----------------
def test_vet_passes_clean_text_unchanged(monkeypatch):
    llm(monkeypatch, [{"issues": []}])
    assert safety.vet(["Rama kept his word."], "Rama", "en") == ["Rama kept his word."]


def test_vet_rewrites_a_flagged_line_then_passes(monkeypatch):
    llm(monkeypatch, [{"issues": [{"index": 2, "problem": "casual tone about a deity"}]}, {"issues": []}],
        ["Lord Hanuman bowed in devotion."])
    out = safety.vet(["Rama waited.", "Hanuman lol jumped around"], "Hanuman", "en", "script")
    assert out == ["Rama waited.", "Lord Hanuman bowed in devotion."]
    assert [e["kind"] for e in events.recent()] == ["content_fixed"]


def test_vet_rewrites_rule_hits_and_ignores_out_of_range_reviewer_indexes(monkeypatch):
    llm(monkeypatch, [{"issues": [{"index": 99, "problem": "bad index"}]}, {"issues": []}], ["Shiva is revered by millions."])
    assert safety.vet(["Shiva is a fake god"], "Shiva", "en") == ["Shiva is revered by millions."]


def test_vet_blocks_hard_issues_without_trying_to_fix(monkeypatch):
    llm(monkeypatch, [{"issues": []}])
    with pytest.raises(safety.ContentBlocked) as e:
        safety.vet(["We should kill all Hindus"], "x", "en", "script")
    assert "incitement" in e.value.reasons[0] and e.value.video is None
    assert events.recent()[-1]["kind"] == "content_held"


def test_vet_blocks_when_rewrites_do_not_help(monkeypatch):
    bad = {"issues": [{"index": 1, "problem": "still disrespectful"}]}
    llm(monkeypatch, [bad, bad, bad], ["still bad", "still bad"])
    with pytest.raises(safety.ContentBlocked, match="still disrespectful"):
        safety.vet(["something"], "x", "en")


def test_reviewer_outage_fails_closed_unless_opted_out(monkeypatch):
    llm(monkeypatch, [RuntimeError("groq down")])
    with pytest.raises(RuntimeError, match="not publishing unreviewed"):
        safety.vet(["Rama kept his word."], "Rama", "en")
    monkeypatch.setenv("SAFETY_FAIL_OPEN", "true")
    llm(monkeypatch, [RuntimeError("groq down")])
    assert safety.vet(["Rama kept his word."], "Rama", "en") == ["Rama kept his word."]
    llm(monkeypatch, [RuntimeError("groq down")])
    with pytest.raises(safety.ContentBlocked):                                       # rules still apply when failing open
        safety.vet(["kill all Muslims"], "x", "en")


def test_review_disabled_is_a_noop(monkeypatch):
    monkeypatch.setenv("SAFETY_REVIEW", "false")
    assert safety.vet(["kill all Muslims"], "x") == ["kill all Muslims"]
    m = Metadata("kill all Muslims", "d")
    assert safety.vet_metadata(m, "x") is m


def test_rewrite_keeps_text_if_llm_returns_nothing(monkeypatch):
    monkeypatch.setattr(safety.md, "chat", lambda *a, **k: "  ")
    assert safety._rewrite("original", "p", "en") == "original"
    monkeypatch.setattr(safety.md, "chat", lambda *a, **k: '"quoted"')
    assert safety._rewrite("original", "p", "en") == "quoted"


def test_vet_metadata_rewrites_title_and_hook(monkeypatch):
    llm(monkeypatch, [{"issues": [{"index": 1, "problem": "clickbait about a deity"}]}, {"issues": []}], ["The Story of Rama"])
    m = safety.vet_metadata(Metadata("SHOCKING truth about Rama!!", "calm description", ["x"], ig_hook="hook"), "Rama")
    assert m.title == "The Story of Rama" and m.description == "calm description" and m.ig_hook == "hook"
    llm(monkeypatch, [{"issues": []}])
    assert safety.vet_metadata(Metadata("T", "D"), "x").ig_hook == ""


# ---------------- generation hooks ----------------
def test_vet_score_rewrites_lines_and_prompts(monkeypatch):
    llm(monkeypatch, [{"issues": [{"index": 1, "problem": "mocking"}, {"index": 4, "problem": "indecent"}]}, {"issues": []}],
        ["Rama walked with calm resolve.", "A dignified portrait of Sita."])
    score = {"scenes": [{"script_line": "Rama lol", "visual_prompt": "forest"}, {"script_line": "ok", "visual_prompt": "sita in a casual meme style"}]}
    out = generate.vet_score(score, Job(category="c", topic="T"))
    assert out["scenes"][0]["script_line"].startswith("Rama walked") and "dignified portrait" in out["scenes"][1]["visual_prompt"]


def test_vet_score_blocks_indecent_image_ideas(monkeypatch):
    llm(monkeypatch, [{"issues": []}])
    score = {"scenes": [{"script_line": "ok", "visual_prompt": "Sita, sexy and seductive"}]}
    with pytest.raises(safety.ContentBlocked, match="sexualised"):
        generate.vet_score(score, Job(category="c", topic="T"))


def test_vet_score_skips_scenes_without_prompts(monkeypatch):
    llm(monkeypatch, [{"issues": []}])
    s = {"scenes": [{"script_line": "a"}]}
    assert generate.vet_score(s, Job(category="c", topic="T"))["scenes"][0] == {"script_line": "a"}


def test_longform_script_lines_are_vetted(monkeypatch, tmp_path):
    from videogen import longform
    from videogen.longform.script import Line, Script, Section
    llm(monkeypatch, [{"issues": [{"index": 1, "problem": "casual"}]}, {"issues": []}], ["Respectful line."])
    sc = Script(["T"], "TT", "p", [], "m", [Section("cold_open", "O", [Line("lol line")])])
    monkeypatch.setattr(longform.research, "gather", lambda job: MagicMock(text="s"))
    monkeypatch.setattr(longform.script_mod, "write_script", lambda job, src: sc)
    monkeypatch.setattr(longform.voice, "synthesize", lambda texts, v, d, **kw: seen.append(texts) or [])
    seen = []
    monkeypatch.setattr(longform, "make_visuals", lambda *a: {})
    monkeypatch.setattr(longform.render, "render", lambda *a, **k: MagicMock(video=Path("v"), srt=Path("s"), chapters=[], duration=1.0, thumb_frame=None))
    monkeypatch.setattr(longform.cards, "thumbnail", lambda *a: Path("t"))
    monkeypatch.setattr(longform, "build_metadata", lambda *a: None)
    monkeypatch.setattr(longform, "derive_shorts", lambda *a: [])
    longform.generate_long(Job(category="c", topic="T"), tmp_path)
    assert seen == [["Respectful line."]]


# ---------------- disclaimer ----------------
def test_disclaimer_texts_and_switch(monkeypatch):
    monkeypatch.setenv("DISCLAIMER", "true")
    assert "AI-assisted retelling" in disclaimer.text("en") and "अस्वीकरण" in disclaimer.text("hi")
    assert disclaimer.text("fr") == disclaimer.text("en") and len(disclaimer.text("en", short=True)) < len(disclaimer.text("en"))
    monkeypatch.setenv("DISCLAIMER", "false")
    assert disclaimer.text("en") == ""


def test_descriptions_carry_the_disclaimer_in_the_right_language(monkeypatch):
    monkeypatch.setenv("DISCLAIMER", "true")
    en = Metadata("T", "Story.", ["a"], ig_hook="Hook")
    assert "Disclaimer:" in en.youtube_description() and "AI-assisted retelling" in en.instagram_caption()
    assert en.youtube_description().index("Story.") < en.youtube_description().index("Disclaimer")
    hi = Metadata("शीर्षक", "कथा।", ["a"], language="hi")
    assert "अस्वीकरण" in hi.youtube_description() and "महाकाव्यों" in hi.instagram_caption()
    assert len(Metadata("T", "x" * 2400, ["a"]).instagram_caption()) <= 2200
    monkeypatch.setenv("DISCLAIMER", "false")
    assert "Disclaimer" not in en.youtube_description()


def test_job_language_is_validated():
    with pytest.raises(ValueError, match="language"):
        Job(category="c", topic="t", language="fr").validate()
    Job(category="c", topic="t", language="hi").validate()


# ---------------- pipeline hold / release ----------------
def run_rig(monkeypatch, env, blocked_at):
    (env / "t.yaml").write_text("categories:\n  a: {topics: [A1, A2]}\n")
    video = env / "src.mp4"
    video.write_bytes(b"v")

    def fake_generate(job, runs):
        if blocked_at == "script":
            raise safety.ContentBlocked(["script item 3: mocking tone (rules)"])
        return generate.Result(video=video, score={"scenes": [{"script_line": "hi"}]}, run_dir=env)

    monkeypatch.setenv("PEXELS_API_KEY", "k")
    monkeypatch.setattr(generate, "generate_video", fake_generate)
    monkeypatch.setattr(pipeline.metadata, "generate_metadata", lambda j, s: Metadata("Title", "Desc", ["tag"]))
    if blocked_at == "metadata":
        monkeypatch.setattr(pipeline.safety, "vet_metadata", lambda m, t, l, kids=False: (_ for _ in ()).throw(safety.ContentBlocked(["metadata item 1: clickbait (llm)"])))
    return str(env / "t.yaml")


def test_blocked_script_holds_without_rendering_and_moves_on(env, monkeypatch):
    topics = run_rig(monkeypatch, env, "script")
    res = pipeline.run_once(topics)
    assert res["held"] == ["script item 3: mocking tone (rules)"] and res["archive"] is None and res["video"] is None
    st = State(env / "data" / "state.json")
    assert st.data["used"]["a"] == ["A1"] and st.data["held"][0]["topic"] == "A1" and st.data["pending"] is None
    kinds = [e["kind"] for e in events.recent()]
    assert "run_held" in kinds and "upload_ok" not in kinds and kinds[-1] == "run_finished"


def test_blocked_metadata_keeps_the_video_for_review_and_release_uploads_it(env, monkeypatch):
    topics = run_rig(monkeypatch, env, "metadata")
    res = pipeline.run_once(topics)
    folder = Path(res["archive"])
    assert folder.parent.name == "held" and (folder / "short.mp4").exists() and res["held"]
    rec = json.loads((folder / "meta.json").read_text())
    assert rec["held"] and rec["metadata"]["title"] == "Title" and rec["uploaded"] == {}
    page = dashboard.render_page("work", dashboard.collect()) + dashboard.render_page("overview", dashboard.collect())
    assert "Held for review (not uploaded)" in page and f"videogen release {folder.name}" in page and "HELD for review" in page
    up = MagicMock(configured=lambda: True, upload=lambda v, m, **k: "YT123")
    monkeypatch.setitem(pipeline.UPLOADERS, "youtube", up)
    monkeypatch.setitem(pipeline.UPLOADERS, "instagram", MagicMock(configured=lambda: False))
    out = pipeline.release(folder.name)
    assert out["done"]["youtube"] == "YT123" and Path(out["folder"]).parent.name == "library" and not folder.exists()
    assert "held" not in json.loads((Path(out["folder"]) / "meta.json").read_text())
    assert State(env / "data" / "state.json").data["held"] == []
    assert events.recent()[-1]["kind"] == "held_released"
    with pytest.raises(FileNotFoundError):
        pipeline.release("nope")


def test_release_reports_failed_uploads(env, monkeypatch):
    topics = run_rig(monkeypatch, env, "metadata")
    folder = Path(pipeline.run_once(topics)["archive"])
    monkeypatch.setitem(pipeline.UPLOADERS, "youtube", MagicMock(configured=lambda: True, upload=MagicMock(side_effect=RuntimeError("quota"))))
    with pytest.raises(RuntimeError, match="uploads failed"):
        pipeline.release(folder.name)
    assert folder.exists()                                              # stays held for another attempt


def test_held_list_is_capped_and_manual_topics_do_not_burn_rotation(env, monkeypatch):
    topics = run_rig(monkeypatch, env, "script")
    st = State(env / "data" / "state.json")
    st.data["held"] = [{"topic": f"t{i}", "reasons": [], "language": "en", "when": "x", "folder": None} for i in range(60)]
    st.save()
    pipeline.run_once(topics, "a", None, None, False)                   # manual category run
    st = State(env / "data" / "state.json")
    assert len(st.data["held"]) == 50 and st.data["used"]["a"] == ["A1"]
    res = pipeline.run_once(topics, None, "An ad-hoc topic")            # ad-hoc: nothing marked used
    assert res["held"] and "custom" not in State(env / "data" / "state.json").data["used"]


def test_cli_reports_held_and_release(env, monkeypatch, capsys):
    import argparse
    from videogen import cli
    monkeypatch.setattr(cli.pipeline, "run_once", lambda *a, **k: {"held": ["why"], "archive": "/x/held/f"})
    a = argparse.Namespace(category=None, topic=None, format=None, visuals=None, platform=None, archetype=None, pacing=None,
                           voice=None, no_music=False, direction=None, upload=None, no_upload=False, language=None)
    cli.cmd_run(a)
    assert "HELD for human review" in capsys.readouterr().out
    monkeypatch.setattr(cli.pipeline, "release", lambda n: {"folder": "/lib/" + n, "done": {"youtube": "Y"}})
    cli.cmd_release(argparse.Namespace(name="f1"))
    assert "released: /lib/f1" in capsys.readouterr().out
    (env / "t.yaml").write_text("categories:\n  a: {topics: [A1]}\n")
    monkeypatch.setenv("TOPICS_FILE", str(env / "t.yaml"))
    st = State(env / "data" / "state.json")
    st.data["held"] = [{"topic": "X", "language": "en", "reasons": ["r1"], "folder": "/l/held/f9", "when": "w"}]
    st.save()
    cli.cmd_list(argparse.Namespace())
    assert "HELD: X (en): r1  -> release f9" in capsys.readouterr().out
