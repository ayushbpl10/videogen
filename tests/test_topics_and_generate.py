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


def test_rotation_lists(tmp_path):
    p = tmp_path / "t.yaml"
    p.write_text("categories:\n  a:\n    archetype: [x, y, z]\n    voice: [v1, v2]\n    topics: [T]\n")
    cfg = load_topics(p)
    picks = [build_job(cfg, "a", "T", rotation=i) for i in range(4)]
    assert [j.archetype for j in picks] == ["x", "y", "z", "x"]
    assert [j.voice for j in picks] == ["v1", "v2", "v1", "v2"]
    assert build_job(cfg, "a", "T", {"archetype": "q"}, rotation=1).archetype == "q"


def test_cta_and_hook_in_direction(cfg):
    send = build_direction(build_job(cfg, "a", "A2"))
    assert "Send this to someone" in send and "no greeting" in send
    assert "one-word comment" in build_direction(build_job(cfg, "a", "A2", {"cta": "comment"}))
    with pytest.raises(ValueError):
        build_job(cfg, "a", "A2", {"cta": "bogus"})


def test_refine_stock_queries(monkeypatch):
    from videogen import generate
    score = {"scenes": [
        {"visual_type": "stock_video", "visual_prompt": "Ancient forest, sun dapples, vertical video", "script_line": "a"},
        {"visual_type": "text_card", "visual_prompt": "The Price of Mastery", "script_line": "b"},
        {"visual_type": "stock_image", "visual_prompt": "Stern old man rejecting a student, vertical composition", "script_line": "c"}]}
    monkeypatch.setattr(generate, "chat", lambda *a, **k: '[{"i": 0, "query": "misty forest"}, {"i": 2, "query": "setting sun silhouette"}, {"i": 1, "query": "ignored"}]')
    out = generate.refine_stock_queries(score, "T")
    assert [s["visual_prompt"] for s in out["scenes"]] == ["misty forest", "The Price of Mastery", "setting sun silhouette"]
    score["scenes"][0]["visual_prompt"] = "Forest at dawn, vertical video"
    monkeypatch.setattr(generate, "chat", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("quota")))
    out = generate.refine_stock_queries(score, "T")
    assert out["scenes"][0]["visual_prompt"] == "Forest at dawn"   # boilerplate stripped even on failure


def test_sanitize_budget_caps_generated_images_and_zero_means_stock():
    types = ["ai_image", "stock_video", "ai_image", "ai_video", "text_card", "ai_image"]
    sc = lambda: {"scenes": [{"visual_type": t, "script_line": "x", "visual_prompt": "p"} for t in types]}  # noqa: E731
    out = sanitize_score(sc(), "mixed", ai_budget=2)
    got = [s["visual_type"] for s in out["scenes"]]
    assert got.count("ai_image") == 2 and "ai_video" not in got and got[:3] == ["ai_image", "stock_video", "ai_image"]
    assert _golden_ok(out)
    zero = sanitize_score(sc(), "ai", ai_budget=0)
    assert {s["visual_type"] for s in zero["scenes"]} <= {"stock_video", "stock_image", "text_card"} and _golden_ok(zero)
    full = sanitize_score(sc(), "ai", ai_budget=3)
    # three allowed images in a row would break the golden rule, so the third becomes a text card
    assert [s["visual_type"] for s in full["scenes"]].count("ai_image") <= 3 and _golden_ok(full)
    unlimited = sanitize_score(sc(), "ai")                         # budget None: every non-text scene is generated art
    assert "stock_video" not in [s["visual_type"] for s in unlimited["scenes"]]


def test_ai_mode_illustrates_middle_text_cards_but_keeps_hook_and_cta():
    types = ["text_card", "stock_video", "text_card", "ai_image", "text_card", "text_card"]
    out = sanitize_score({"scenes": [{"visual_type": t, "script_line": "x", "visual_prompt": "p"} for t in types]}, "ai",
                         stock_ok=True)
    got = [s["visual_type"] for s in out["scenes"]]
    assert got[0] == "text_card" and got[-1] == "text_card" and "text_card" not in got[1:-1] and _golden_ok(out)
    assert "stock_video" in got                                    # golden-rule break uses stock when it is available
    no_stock = sanitize_score({"scenes": [{"visual_type": t, "script_line": "x", "visual_prompt": "p"} for t in types]}, "ai")
    assert _golden_ok(no_stock)                                    # without stock the break falls back to a text card
    mixed = sanitize_score({"scenes": [{"visual_type": t, "script_line": "x", "visual_prompt": "p"} for t in types]}, "mixed")
    assert [s["visual_type"] for s in mixed["scenes"]].count("text_card") == 4          # mixed leaves the director's choice
