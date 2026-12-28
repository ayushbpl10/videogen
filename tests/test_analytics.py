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


def test_helpers_and_sync_library_uploads(tmp_path):
    import json
    st = State(tmp_path / "state.json")
    assert analytics.sync_library_uploads(st) == 0  # missing library dir

    lib = tmp_path / "library"
    (lib / "held").mkdir(parents=True)
    (lib / "file.txt").write_text("x")
    (lib / "no-meta").mkdir()
    (lib / "bad-json").mkdir()
    (lib / "bad-json" / "meta.json").write_text("{bad")
    (lib / "wrong-kind").mkdir()
    (lib / "wrong-kind" / "meta.json").write_text(json.dumps({"kind": "cartoon", "uploaded": {"youtube": "Y9"}}))
    (lib / "only-failed").mkdir()
    (lib / "only-failed" / "meta.json").write_text(json.dumps({"kind": "main", "uploaded": {"youtube": "FAILED: x"}}))
    (lib / "match-yt").mkdir()
    (lib / "match-yt" / "meta.json").write_text(json.dumps({
        "kind": "main", "created": "2026-11-28T10:00:00", "topic": "T1",
        "language": "hi", "format": "short", "category": "gita", "duration": 25,
        "style": {"archetype": "story"}, "uploaded": {"youtube": "Y1", "instagram": "IG1"},
    }))
    (lib / "match-date").mkdir()
    (lib / "match-date" / "meta.json").write_text(json.dumps({
        "kind": "main", "created": "2026-11-28T11:00:00", "topic": "T2",
        "uploaded": {"instagram": "IG2"},
    }))
    (lib / "match-folder").mkdir()
    (lib / "match-folder" / "meta.json").write_text(json.dumps({
        "kind": "main", "created": "2026-11-28T12:00:00", "topic": "T3",
        "uploaded": {"instagram": "IG3"},
    }))
    (lib / "new-entry").mkdir()
    (lib / "new-entry" / "meta.json").write_text(json.dumps({
        "kind": "main", "created": "2026-11-28T13:00:00", "topic": "T4",
        "duration": 75, "uploaded": {"youtube": "Y4", "instagram": "IG4"},
    }))

    st.data["history"] = [
        {"created": "2026-11-28T09:00:00", "topic": "T1", "done": {"youtube": "Y1"}},
        {"created": "2026-11-28T11:00:00", "topic": "T2", "done": {"instagram": "FAILED: err"}},
        {"created": "2026-11-28T08:00:00", "topic": "other", "video": "/data/match-folder/short.mp4", "done": {}},
    ]
    assert analytics.sync_library_uploads(st) == 4
    assert st.data["history"][0]["done"]["instagram"] == "IG1"
    assert st.data["history"][0]["language"] == "hi"
    assert st.data["history"][0]["duration"] == 25
    assert st.data["history"][0]["style"] == {"archetype": "story"}
    assert st.data["history"][1]["done"]["instagram"] == "IG2"
    assert st.data["history"][2]["done"]["instagram"] == "IG3"
    assert st.data["history"][3]["done"] == {"youtube": "Y4", "instagram": "IG4"}
    assert analytics.sync_library_uploads(st) == 0  # idempotent


def test_collect_cartoon_passes_profile_to_both_platforms_and_skips_failed(tmp_path, monkeypatch):
    st = State(tmp_path / "state_cartoon.json")
    st.data["history"] = [rec(60, done={"youtube": "CY1", "instagram": "CI1"}),
                          rec(60, done={"youtube": "FAILED: 403", "instagram": "SKIPPED: no creds"})]
    calls = []
    monkeypatch.setattr(analytics.youtube, "configured", lambda profile="": profile == "cartoon")
    monkeypatch.setattr(analytics.instagram, "configured", lambda profile="": profile == "cartoon")
    monkeypatch.setattr(analytics.youtube, "metrics", lambda i, d, profile="": calls.append(("y", profile, i)) or {"views": 50, "shares": 2})
    monkeypatch.setattr(analytics.instagram, "metrics", lambda i, d, profile="": calls.append(("i", profile, i)) or {"reach": 80, "shares": 4, "reels_skip_rate": 20})
    assert analytics.collect(st, NOW) == 2
    assert calls == [("y", "cartoon", "CY1"), ("i", "cartoon", "CI1")]


def test_insights_and_report_parameters_and_dashboard(tmp_path, monkeypatch):
    import argparse
    import json
    import threading
    import urllib.request
    from videogen import cli, dashboard, pipeline

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    st = State(tmp_path / "state.json")
    st.data["history"] = [
        rec(60, "fast", 0.8, category="ramayana", language="hi", format="short", duration=25, hook="h1",
            metrics={"youtube": {"views": 200, "averageViewPercentage": 70, "shares": 10},
                     "instagram": {"views": 300, "reach": 250, "ig_reels_avg_watch_time": 18000, "shares": 15, "reels_skip_rate": 0.2, "likes": 40, "comments": 5, "saved": 12}}),
        rec(61, "fast", 0.7, category="ramayana", language="hi", format="short", duration=45, hook="h1",
            metrics={"youtube": {"views": 180, "averageViewPercentage": 65, "shares": 8},
                     "instagram": {"views": 220, "reach": 200, "ig_reels_avg_watch_time": 25000, "shares": 10, "reels_skip_rate": 25}}),
        rec(62, "slow", 0.3, category="space", language="en", format="long", duration=90,
            metrics={"youtube": {"views": 50, "averageViewPercentage": 30, "shares": 0}}),
        rec(63, "slow", 0.2, category="space", language="en", format="long", duration=0,
            metrics={"youtube": {"views": 40, "averageViewPercentage": 25, "shares": 0}}),
        rec(64, "mid", 0.5, category="space", language="en", format="short", duration=40, created="bad-date"),
        rec(65, "mid", 0.4, category="space", language="en", format="short", duration=40, metrics={"youtube": {"views": 10}}),
        rec(66, "skip", None, category="space"),
    ]
    st.save()

    ins = analytics.insights(st)
    assert ins["platforms"]["youtube"]["videos"] == 5
    assert ins["platforms"]["instagram"]["videos"] == 2
    assert ins["platforms"]["instagram"]["avg_skip_rate_pct"] == 22.5
    assert len(ins["top_videos"]) == 5 and len(ins["bottom_videos"]) == 5
    assert any("Best category:" in r for r in ins["recommendations"])
    assert any("Best format:" in r for r in ins["recommendations"])

    rep = analytics.report(st)
    assert "Platform summary:" in rep and "Recommendations:" in rep and "category:" in rep

    monkeypatch.setattr(pipeline.youtube, "configured", lambda profile="": False)
    monkeypatch.setattr(pipeline.instagram, "configured", lambda profile="": profile == "cartoon")
    monkeypatch.setattr(pipeline.analytics, "collect", lambda s: 0)
    assert pipeline.collect_metrics() == 0
    assert (tmp_path / "analytics_main.json").exists()
    assert (tmp_path / "analytics_cartoon.json").exists()

    import io
    from contextlib import redirect_stdout
    buf = io.StringIO()
    with redirect_stdout(buf):
        cli.cmd_stats(argparse.Namespace(pipeline="main", json=True))
    assert "main" in json.loads(buf.getvalue())["profiles"]

    buf = io.StringIO()
    with redirect_stdout(buf):
        cli.cmd_stats(argparse.Namespace(pipeline="both", json=False))
    assert "=== MAIN ===" in buf.getvalue() and "=== CARTOON ===" in buf.getvalue()

    html_empty = dashboard._analytics_view({})
    assert "no parameter data yet" in html_empty
    html_full = dashboard.render_page("performance", dashboard.collect())
    assert "Content analytics (YouTube &amp; Instagram)" in html_full and "ramayana" in html_full

    srv = dashboard.start(host="127.0.0.1", port=0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}/api/analytics") as r:
            body = json.loads(r.read())
        assert "main" in body and "cartoon" in body
    finally:
        srv.shutdown()
