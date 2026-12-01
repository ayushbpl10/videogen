from datetime import datetime, timedelta

from videogen import analytics
from videogen.topics import State, build_job, load_topics

NOW = datetime(2026, 11, 30, 12, 0, 0)


def rec(age_h, style_val=None, score=None, **kw):
    r = {"created": (NOW - timedelta(hours=age_h)).strftime(analytics.FMT), "topic": "t", "category": "a",
         "done": {"youtube": "Y1", "instagram": "I1"}, "duration": 40, "style": {"archetype": style_val}}
    if score is not None:
        r["score"] = score
    return r | kw


def test_performance_score_combines_platforms():
    s = analytics.performance_score(
        {"youtube": {"views": 1000, "averageViewPercentage": 80, "shares": 50},
         "instagram": {"reach": 1000, "ig_reels_avg_watch_time": 30000, "shares": 100, "reels_skip_rate": 0.25}}, 40)
    # retention mean(0.8, 0.75)=0.775 ; shares mean(0.05, 0.10)=0.075 -> 0.75 ; 0.6*0.775+0.4*0.75-0.2*0.25
    assert abs(s - 0.715) < 1e-3
    assert analytics.performance_score({}, 40) is None


def test_collect_respects_age_window_and_recollect(tmp_path, monkeypatch):
    st = State(tmp_path / "s.json")
    st.data["history"] = [rec(10), rec(60), rec(60, collected=(NOW - timedelta(hours=2)).strftime(analytics.FMT)),
                          rec(24 * 40)]
    calls = []
    monkeypatch.setattr(analytics.youtube, "configured", lambda: True)
    monkeypatch.setattr(analytics.instagram, "configured", lambda: True)
    monkeypatch.setattr(analytics.youtube, "metrics",
                        lambda i, d: calls.append(("y", i)) or {"views": 100, "averageViewPercentage": 50, "shares": 5})
    monkeypatch.setattr(analytics.instagram, "metrics",
                        lambda i, d: calls.append(("i", i)) or {"reach": 100, "shares": 5, "ig_reels_avg_watch_time": 20000})
    assert analytics.collect(st, NOW) == 1
    assert calls == [("y", "Y1"), ("i", "I1")]
    done = st.data["history"][1]
    assert done["score"] is not None and set(done["metrics"]) == {"youtube", "instagram"}
    assert State(tmp_path / "s.json").data["history"][1]["score"] == done["score"]


def test_collect_survives_platform_failure(tmp_path, monkeypatch):
    st = State(tmp_path / "s.json")
    st.data["history"] = [rec(60)]
    monkeypatch.setattr(analytics.youtube, "configured", lambda: True)
    monkeypatch.setattr(analytics.instagram, "configured", lambda: False)
    monkeypatch.setattr(analytics.youtube, "metrics", lambda i, d: (_ for _ in ()).throw(RuntimeError("x")))
    assert analytics.collect(st, NOW) == 1
    assert st.data["history"][0]["score"] is None


def test_chooser_explores_then_exploits():
    opts = ["x", "y", "z"]
    h = []
    seen = []
    for i in range(6):  # exploration: each option gets 2 samples before exploiting
        pick = analytics.make_chooser(h, i)("archetype", opts)
        seen.append(pick)
        h.append(rec(100, pick, score={"x": 0.2, "y": 0.9, "z": 0.4}[pick]))
    assert sorted(seen) == ["x", "x", "y", "y", "z", "z"]
    picks = [analytics.make_chooser(h, i)("archetype", opts) for i in range(6, 106)]
    assert picks.count("y") > 60 and set(picks) <= set(opts)
    assert analytics.make_chooser(h, 0)("archetype", ["only"]) == "only"


def test_build_job_uses_chooser(tmp_path):
    p = tmp_path / "t.yaml"
    p.write_text("categories:\n  a:\n    archetype: [x, y]\n    topics: [T]\n")
    job = build_job(load_topics(p), "a", "T", chooser=lambda dim, opts: opts[-1])
    assert job.archetype == "y"


def test_report_lists_best_options(tmp_path):
    st = State(tmp_path / "s.json")
    st.data["history"] = [rec(60, "x", 0.2, metrics={"youtube": {"views": 1}}), rec(60, "x", 0.3),
                          rec(60, "y", 0.8), rec(60, "y", 0.7)]
    out = analytics.report(st)
    assert "archetype: y=0.75, x=0.25" in out
