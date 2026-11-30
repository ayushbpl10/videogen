import pytest

from videogen.generate import build_direction, sanitize_score
from videogen.topics import State, advance, build_job, load_topics, pick_next

YAML = """
defaults: {visuals: stock, voice: af_heart, hashtags: [base]}
categories:
  a:
    pacing: fast
    topics:
      - topic: A1
        context: ctx1
      - A2
  b:
    visuals: mixed
    topics: [B1]
"""


@pytest.fixture
def cfg(tmp_path):
    p = tmp_path / "t.yaml"
    p.write_text(YAML)
    return load_topics(p)


def test_precedence(cfg):
    j = build_job(cfg, "a", cfg["categories"]["a"]["topics"][0], {"pacing": "cinematic"})
    assert (j.visuals, j.pacing, j.context, j.hashtags) == ("stock", "cinematic", "ctx1", ["base"])
    assert build_job(cfg, "b", "B1").visuals == "mixed"
    assert build_job(cfg, "b", {"topic": "B1", "visuals": "stock"}).visuals == "stock"


def test_invalid_option(cfg):
    with pytest.raises(ValueError):
        build_job(cfg, "a", "A2", {"visuals": "bogus"})


def test_rotation_and_recycle(cfg, tmp_path):
    st = State(tmp_path / "s.json")
    seq = []
    for _ in range(5):
        cat, entry = pick_next(cfg, st)
        seq.append((cat, entry if isinstance(entry, str) else entry["topic"]))
        st.mark_used(cat, seq[-1][1])
        advance(cfg, st, cat)
    assert seq == [("a", "A1"), ("b", "B1"), ("a", "A2"), ("b", "B1"), ("a", "A1")]


def test_state_roundtrip(tmp_path):
    st = State(tmp_path / "s.json")
    st.mark_used("a", "A1")
    st.save()
    assert State(tmp_path / "s.json").data["used"] == {"a": ["A1"]}


def _score(types):
    return {"scenes": [{"visual_type": t, "script_line": "x", "visual_prompt": "p"} for t in types]}


def _golden_ok(score):
    t = [s["visual_type"] for s in score["scenes"]]
    return not any(t[i] == t[i - 1] == t[i - 2] for i in range(2, len(t)))


def test_sanitize_stock_removes_ai_and_keeps_golden_rule():
    s = sanitize_score(_score(["ai_image", "ai_video", "ai_image", "text_card", "ai_image", "ai_image", "stock_image"]), "stock")
    types = {x["visual_type"] for x in s["scenes"]}
    assert types <= {"stock_video", "stock_image", "text_card"}
    assert _golden_ok(s)


def test_sanitize_ai_and_mixed():
    s = sanitize_score(_score(["stock_video", "stock_image", "stock_video", "stock_video", "stock_image"]), "ai")
    assert {x["visual_type"] for x in s["scenes"]} <= {"ai_image", "text_card"}
    assert _golden_ok(s)
    m = _score(["ai_image", "stock_video", "ai_image"])
    assert sanitize_score(m, "mixed") == m


def test_direction_contains_context_and_constraint(cfg):
    j = build_job(cfg, "a", cfg["categories"]["a"]["topics"][0])
    d = build_direction(j)
    assert "ctx1" in d and "ONLY stock_video" in d
    assert "ONLY stock_video" not in build_direction(build_job(cfg, "b", "B1"))
