import json
import os
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from videogen import dashboard, events, pipeline, status
from videogen.genvis import usage
from videogen.topics import State


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "t.yaml").write_text("categories:\n  a: {topics: [A1, A2]}\n  b: {topics: [B1]}\n")
    monkeypatch.setenv("TOPICS_FILE", str(tmp_path / "t.yaml"))
    for k in ("DASHBOARD_TOKEN", "LOG_FILE", "SCHEDULE_CRON", "TZ"):
        monkeypatch.delenv(k, raising=False)
    return tmp_path


def make_video(root: Path, name: str, **meta):
    d = root / "data" / "library" / name
    d.mkdir(parents=True)
    (d / "short.mp4").write_bytes(b"0123456789" * 100)
    (d / "meta.json").write_text(json.dumps({"title": "T <b>", "topic": "A1", "category": "a", "format": "short",
                                             "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                             "uploaded": {"youtube": "VID1", "instagram": "SKIPPED:not-configured"}, **meta}))
    return d


# ---------- events ----------
def test_events_roundtrip_filter_rotate_and_bad_lines(env):
    assert events.recent() == []
    events.emit("a", x=1)
    events.emit("b", y=Path("/p"))
    with events._path().open("a") as f:
        f.write("not json\n")
    assert [e["kind"] for e in events.recent()] == ["a", "b"]
    assert [e["kind"] for e in events.recent(kinds=("b",))] == ["b"]
    assert events.recent(1)[0]["kind"] == "b"
    events.MAX_BYTES, old = 10, events.MAX_BYTES
    try:
        events.emit("c")
        assert events._path().with_suffix(".1.jsonl").exists()
    finally:
        events.MAX_BYTES = old


def test_events_never_raise(env, monkeypatch):
    monkeypatch.setenv("DATA_DIR", "/proc/definitely/not/writable")
    events.emit("x")


# ---------- status ----------
def test_status_stages_and_idle(env):
    assert status.read()["stage"] == "idle"
    status.set_stage("generating", topic="T", category="a")
    s1 = status.read()
    assert s1["stage"] == "generating" and s1["topic"] == "T" and s1["pid"] == os.getpid()
    time.sleep(0.01)
    status.set_stage("generating", target="x")                     # same stage keeps its start time and old topic
    s2 = status.read()
    assert s2["since"] == s1["since"] and s2["topic"] == "T" and s2["target"] == "x"
    status.set_stage("uploading")
    assert status.read()["since"] >= s1["since"]
    status.idle()
    assert status.read()["stage"] == "idle" and "topic" not in status.read()


def test_status_tolerates_failures(env, monkeypatch):
    status._path().parent.mkdir(parents=True)
    status._path().write_text("{broken")
    assert status.read()["stage"] == "idle"
    status.idle()                                                  # unreadable file: no crash
    monkeypatch.setenv("DATA_DIR", "/proc/not/writable")
    status.set_stage("x")


def test_status_recovers_from_dead_pid(env, monkeypatch):
    assert not status._is_alive(None)
    assert status._is_alive(os.getpid())
    # fallback to os.kill when psutil fails
    monkeypatch.setattr("psutil.pid_exists", MagicMock(side_effect=RuntimeError("no psutil")))
    assert status._is_alive(os.getpid())
    assert not status._is_alive(999999)

    status.set_stage("generating", topic="T")
    p = status._path()
    d = json.loads(p.read_text(encoding="utf-8"))
    d["pid"] = 999999
    p.write_text(json.dumps(d), encoding="utf-8")
    assert status.read()["stage"] == "idle"


# ---------- collect / render ----------
def test_collect_aggregates_everything(env, monkeypatch):
    make_video(env, "2026-12-02-0900-a1")
    make_video(env, "2026-12-02-0901-long", format="long")
    (env / "data" / "library" / "2026-12-02-0901-long" / "long.mp4").write_bytes(b"x")
    (env / "data" / "library" / "2026-12-02-0901-long" / "thumbnail.jpg").write_bytes(b"x")
    (env / "data" / "library" / "empty").mkdir()
    bad = env / "data" / "library" / "bad"
    bad.mkdir()
    (bad / "meta.json").write_text("{nope")
    st = State(env / "data" / "state.json")
    st.data["used"] = {"a": ["A1"]}
    st.data["queue"] = [{"category": "a", "entry": {"topic": "Q1"}}]
    st.data["pending"] = {"x": 1}
    st.data["history"] = [{"topic": "A1", "score": 0.5, "created": "2026-12-01T10:00:00"}, {"topic": "no score"}]
    st.save()
    for e in ("run_finished", "run_failed", "upload_ok", "upload_failed"):
        events.emit(e, seconds=120)
    monkeypatch.setenv("LOG_FILE", str(env / "x.log"))
    (env / "x.log").write_text("line1\nline2\n")
    d = dashboard.collect()
    assert d["kpi"]["videos_total"] == 2 and d["kpi"]["shorts"] == 1 and d["kpi"]["long"] == 1
    assert d["kpi"]["uploads_ok"] == 1 and d["kpi"]["runs_failed"] == 1 and d["kpi"]["avg_run_seconds"] == 120
    assert d["topics"] == [{"category": "a", "total": 2, "used": 1}, {"category": "b", "total": 1, "used": 0}]
    assert d["next_category"] == "a" and d["pending"] and d["queue"][0]["entry"]["topic"] == "Q1"
    assert d["scores"] == [{"topic": "A1", "score": 0.5, "created": "2026-12-01"}]
    assert d["log"] == ["line1", "line2"] and d["next_run"] and sum(c for _, c in d["per_day"]) == 2
    assert d["credentials"]["YouTube upload"] is False and len(d["events"]) == 4
    json.dumps(d, default=str)


def test_collect_without_topics_file_or_data(env, monkeypatch):
    monkeypatch.setenv("TOPICS_FILE", str(env / "missing.yaml"))
    monkeypatch.setenv("DATA_DIR", str(env / "nothing-here"))
    d = dashboard.collect()
    assert d["topics"] == [] and d["next_category"] is None and d["videos"] == [] and d["log"] == []


def test_next_run_and_log_fallbacks(env, monkeypatch):
    monkeypatch.setenv("SCHEDULE_CRON", "not a cron")
    assert dashboard._next_run() is None
    monkeypatch.setenv("SCHEDULE_CRON", "0 0 31 2 *")              # Feb 31st never fires
    assert dashboard._next_run() is None
    logs = env / "logs"
    logs.mkdir()
    (logs / "videogen.log").write_text("a\nb\nc\n")
    assert dashboard._log_tail(2) == ["b", "c"]
    (logs / "videogen.log").unlink()
    (env / "data").mkdir(exist_ok=True)
    (env / "data" / "videogen.log").write_text("z\n")
    assert dashboard._log_tail() == ["z"]


def test_render_html_escapes_and_shows_links(env):
    make_video(env, "2026-12-02-0900-a1", thumbnail_note="x")
    (env / "data" / "library" / "2026-12-02-0900-a1" / "thumbnail.jpg").write_bytes(b"x")
    long = make_video(env, "2026-12-02-0901-l", format="long", uploaded={"youtube": "SKIPPED:x", "instagram": "IGID"})
    (long / "short.mp4").unlink()
    events.emit("upload_failed", error="<script>alert(1)</script>")
    status.set_stage("generating", topic="<i>x</i>", category="a")
    usage.add("cloudflare", "day", 100)
    d = dashboard.collect()
    page = dashboard.render_page("work", d) + dashboard.render_page("providers", d) + dashboard.render_page("overview", d)
    assert "https://youtu.be/VID1" in page and "Instagram IGID" in page and "T &lt;b&gt;" in page
    assert "<script>alert(1)" not in page and "&lt;script&gt;alert(1)" in page and "&lt;i&gt;x&lt;/i&gt;" in page
    assert "neurons used today" in page and "generating" in page and "/media/2026-12-02-0900-a1/short.mp4" in page
    idle = dashboard.render_page("performance", {**dashboard.collect(), "scores": []}) + \
        dashboard.render_page("work", {**dashboard.collect(), "queue": []})
    assert "no analytics yet" in idle and "<li>empty</li>" in idle


def test_bar_and_chart_edge_cases():
    assert "0/0" in dashboard._bar(0, 0) and "width:50%" in dashboard._bar(1, 2) and "hot" in dashboard._bar(95, 100)
    assert "<svg" in dashboard._bars([("2026-12-01", 0)]) and "<svg" in dashboard._bars([])


# ---------- HTTP server ----------
@pytest.fixture
def server(env):
    make_video(env, "2026-12-02-0900-a1")
    srv = dashboard.start("127.0.0.1", 0)
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_http_routes_and_media(server):
    assert requests.get(server + "/healthz", timeout=5).text == "ok"
    assert requests.get(server + "/", timeout=5).headers["Content-Type"].startswith("text/html")
    assert "kpi" in requests.get(server + "/api/status", timeout=5).json()
    assert requests.get(server + "/nope", timeout=5).status_code == 404
    r = requests.get(server + "/media/2026-12-02-0900-a1/short.mp4", timeout=5)
    assert r.status_code == 200 and len(r.content) == 1000 and r.headers["Accept-Ranges"] == "bytes"
    r = requests.get(server + "/media/2026-12-02-0900-a1/short.mp4", headers={"Range": "bytes=10-19"}, timeout=5)
    assert r.status_code == 206 and r.content == b"0123456789" and r.headers["Content-Range"] == "bytes 10-19/1000"
    assert requests.get(server + "/media/2026-12-02-0900-a1/short.mp4", headers={"Range": "bytes=990-"}, timeout=5).status_code == 206
    suffix = requests.get(server + "/media/2026-12-02-0900-a1/short.mp4", headers={"Range": "bytes=-5"}, timeout=5)
    assert suffix.status_code == 206 and len(suffix.content) == 5
    assert requests.get(server + "/media/2026-12-02-0900-a1/short.mp4", headers={"Range": "bytes=50-10"}, timeout=5).status_code == 416
    assert requests.get(server + "/media/2026-12-02-0900-a1/short.mp4", headers={"Range": "junk"}, timeout=5).status_code == 200


def test_http_media_is_confined_to_the_library(server, env):
    secret = env / "data" / "state.json"
    secret.write_text("{}")
    assert requests.get(server + "/media/2026-12-02-0900-a1/state.json", timeout=5).status_code == 404       # not whitelisted
    assert requests.get(server + "/media/..%2F../short.mp4", timeout=5).status_code == 404
    assert requests.get(server + "/media/nonexistent/short.mp4", timeout=5).status_code == 404
    assert requests.get(server + "/media/2026-12-02-0900-a1/long.mp4", timeout=5).status_code == 404         # whitelisted but absent


def test_http_token_auth(env, monkeypatch):
    monkeypatch.setenv("DASHBOARD_TOKEN", "s3cret")
    srv = dashboard.start("127.0.0.1", 0)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert requests.get(base + "/api/status", timeout=5).status_code == 401
        assert requests.get(base + "/api/status?token=wrong", timeout=5).status_code == 401
        assert requests.get(base + "/api/status", headers={"Authorization": "Bearer nope"}, timeout=5).status_code == 401
        assert requests.get(base + "/api/status", headers={"Authorization": "Bearer s3cret"}, timeout=5).status_code == 200
        assert requests.get(base + "/api/status", headers={"X-Dashboard-Token": "s3cret"}, timeout=5).status_code == 200
        s = requests.Session()
        r = s.get(base + "/?token=s3cret", timeout=5)
        assert r.status_code == 200 and "dash_token=s3cret" in r.headers["Set-Cookie"] and "HttpOnly" in r.headers["Set-Cookie"]
        assert s.get(base + "/api/status", timeout=5).status_code == 200            # cookie keeps the session
        assert requests.get(base + "/api/status", headers={"Cookie": "dash_token=bad"}, timeout=5).status_code == 401
    finally:
        srv.shutdown()


# ---------- pipeline integration ----------
class FakeUp:
    def __init__(self, fail=False):
        self.fail = fail

    def configured(self):
        return True

    def upload(self, video, meta, **kw):
        if self.fail:
            raise RuntimeError("boom")
        return "ID1"


def test_pipeline_emits_events_and_status(env, monkeypatch):
    from videogen import generate

    def fake_generate(job, runs):
        v = runs / "r" / "final.mp4"
        v.parent.mkdir(parents=True, exist_ok=True)
        v.write_bytes(b"v")
        return generate.Result(video=v, score={"scenes": [{"script_line": "hi"}]}, run_dir=v.parent)

    monkeypatch.setenv("PEXELS_API_KEY", "k")
    monkeypatch.setattr(generate, "generate_video", fake_generate)
    monkeypatch.setattr(pipeline.metadata, "generate_metadata", lambda j, s: pipeline.metadata.fallback_metadata(j, s))
    monkeypatch.setitem(pipeline.UPLOADERS, "youtube", FakeUp())
    monkeypatch.setitem(pipeline.UPLOADERS, "instagram", FakeUp(fail=True))
    with pytest.raises(RuntimeError):
        pipeline.run_once(os.environ["TOPICS_FILE"])
    kinds = [e["kind"] for e in events.recent()]
    assert kinds[0] == "run_started" and "video_ready" in kinds and "upload_ok" in kinds and "upload_failed" in kinds
    assert "run_failed" in kinds and status.read()["stage"] == "idle"
    monkeypatch.setitem(pipeline.UPLOADERS, "instagram", FakeUp())
    pipeline.run_once(os.environ["TOPICS_FILE"])                    # resumes the pending upload, no regeneration
    assert events.recent()[-1]["kind"] == "run_finished"


# ---------- tabs, workflow, settings, system ----------
@pytest.mark.parametrize("name", [n for n, _ in dashboard.PAGES])
def test_every_tab_renders_with_navigation(env, name):
    page = dashboard.render_page(name, dashboard.collect())
    assert page.startswith("<!doctype html>") and all(f">{t}</a>" in page for _, t in dashboard.PAGES)
    assert f'class="on">{dict(dashboard.PAGES)[name]}</a>' in page
    assert ("setTimeout" in page) == (name != "settings")                 # settings never auto-reloads under your edits


def test_workflow_highlights_the_live_stage(env):
    status.set_stage("produce", topic="T", category="a")
    page = dashboard.render_page("workflow", dashboard.collect())
    assert page.count('class="node active"') == 3 and "feedback" in page and "Analytics loop" in page
    status.idle()
    assert 'class="node active"' not in dashboard.render_page("workflow", dashboard.collect())
    status.set_stage("topic")
    assert dashboard.render_page("workflow", dashboard.collect()).count('class="node active"') == 1


def test_workflow_nodes_reflect_configured_providers(env, monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "a")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "t")
    for k in ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"):
        monkeypatch.setenv(k, "x")
    nodes = {n["id"]: n["sub"] for n in dashboard.collect()["workflow"]}
    assert "Cloudflare" in nodes["visuals"] and nodes["upload"] == "YouTube"


def test_performance_page_with_and_without_psutil(env, monkeypatch):
    for kind, extra in (("run_finished", {"seconds": 600}), ("run_failed", {"error": "x"}), ("upload_ok", {"target": "youtube"}),
                        ("upload_failed", {"target": "instagram"})):
        events.emit(kind, **extra)
    dashboard.SAMPLES.clear()
    dashboard.sample_once()
    dashboard.sample_once()
    page = dashboard.render_page("performance", dashboard.collect())
    assert "50%" in page and "10m 0s" in page and "youtube" in page and "<polyline" in page and "CPU" in page
    import builtins
    real = builtins.__import__
    monkeypatch.setattr(builtins, "__import__", lambda n, *a, **k: (_ for _ in ()).throw(ImportError()) if n == "psutil" else real(n, *a, **k))
    assert dashboard.system_metrics() == {"available": False}
    dashboard.sample_once()                                               # no crash without psutil
    assert "install psutil" in dashboard.render_page("performance", dashboard.collect())
    assert "CPUs" not in dashboard.render_page("system", dashboard.collect())


def test_spark_needs_two_samples():
    assert "collecting" in dashboard._spark([], "cpu") and "<polyline" in dashboard._spark([{"cpu": 1}, {"cpu": 99}], "cpu")


def test_system_metrics_lists_child_processes(env, monkeypatch):
    import subprocess
    import sys
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
    try:
        m = dashboard.system_metrics()
        assert m["available"] and any("python" in c["name"].lower() for c in m["children"]) and m["cpus"] >= 1
        assert "child process" in dashboard.render_page("performance", dashboard.collect()).lower()
    finally:
        child.kill()


def test_system_and_provider_pages(env, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "g")
    sysp = dashboard.render_page("system", dashboard.collect())
    assert "ffmpeg found" in sysp and "Schedule" in sysp and "CPUs" in sysp
    prov = dashboard.render_page("providers", dashboard.collect())
    assert "groq" in prov and "Free-tier budgets" in prov and "never shown" in prov
    monkeypatch.delenv("GROQ_API_KEY")
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    assert "no text LLM configured" in dashboard.render_page("providers", dashboard.collect())


def test_sampler_thread_collects_and_stops(env, monkeypatch):
    monkeypatch.setenv("DASH_SAMPLE_SECONDS", "0.02")
    dashboard.SAMPLES.clear()
    srv = dashboard.start("127.0.0.1", 0)
    time.sleep(0.2)
    srv.shutdown()
    assert len(dashboard.SAMPLES) >= 2


def test_settings_page_lists_every_group_and_values(env, monkeypatch):
    monkeypatch.setenv("YOUTUBE_PRIVACY", "unlisted")
    from videogen import settings
    settings.save({"MAX_RETRIES": "5", "FACT_CHECK": "false"})
    page = dashboard.render_page("settings", dashboard.collect())
    assert all(f"<h2>{g}</h2>" in page for g in ("Schedule", "Uploads", "Generation", "Visuals", "Safety"))
    assert 'name="MAX_RETRIES" value="5"' in page and 'class="badge ov">changed' in page and 'class="badge">restart' in page
    assert '<option selected>unlisted</option>' in page and "edit .env" in page


def test_http_every_tab_and_settings_post(env, monkeypatch):
    srv = dashboard.start("127.0.0.1", 0)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    h = {"Content-Type": "application/json"}
    try:
        for name, _ in dashboard.PAGES:
            assert requests.get(f"{base}/{'' if name == 'overview' else name}", timeout=5).status_code == 200
        ok = requests.post(base + "/api/settings", json={"updates": {"MAX_RETRIES": "4"}}, timeout=5)
        assert ok.status_code == 200 and ok.json()["saved"]["MAX_RETRIES"] == "4" and os.environ["MAX_RETRIES"] == "4"
        bad = requests.post(base + "/api/settings", json={"updates": {"MAX_RETRIES": "99"}}, timeout=5)
        assert bad.status_code == 400 and "between" in bad.json()["error"]
        assert requests.post(base + "/api/settings", json={"updates": {"NOT_A_SETTING": "1"}}, timeout=5).status_code == 400
        assert requests.post(base + "/api/settings", json={"nope": 1}, timeout=5).status_code == 400
        assert requests.post(base + "/api/settings", data="x=1", timeout=5).status_code == 400            # not JSON
        assert requests.post(base + "/api/settings", json={"updates": {}}, headers={"Origin": "http://evil.example"}, timeout=5).status_code == 400
        same = requests.post(base + "/api/settings", json={"updates": {}}, headers={"Origin": base}, timeout=5)
        assert same.status_code == 200
        assert requests.post(base + "/api/other", json={}, headers=h, timeout=5).status_code == 404
        assert requests.post(base + "/api/settings", data=b"{broken", headers=h, timeout=5).status_code == 400
        # /api/trigger
        monkeypatch.setattr(dashboard, "_async_trigger", lambda profile="main": None)
        trig = requests.post(base + "/api/trigger", json={"pipeline": "main"}, timeout=5)
        assert trig.status_code == 200 and trig.json()["ok"] is True
        assert requests.post(base + "/api/trigger", data=b"{broken", headers=h, timeout=5).status_code == 200
        # when pipeline is busy
        monkeypatch.setattr(dashboard.status, "read", lambda: {"stage": "generating"})
        busy = requests.post(base + "/api/trigger", json={"pipeline": "main"}, timeout=5)
        assert busy.status_code == 409 and busy.json()["ok"] is False
    finally:
        srv.shutdown()
        os.environ.pop("MAX_RETRIES", None)


def test_async_trigger_runs_pipeline(monkeypatch):
    called = []
    flags = iter([True, False])
    monkeypatch.setattr(pipeline, "run_once", lambda f, profile="main": called.append(profile))
    monkeypatch.setattr(pipeline, "sameday_pending", lambda profile="main": next(flags))
    dashboard._async_trigger("main")
    assert called == ["main", "main"]
    monkeypatch.setattr(pipeline, "run_once", MagicMock(side_effect=RuntimeError("async boom")))
    dashboard._async_trigger("cartoon")  # handles error cleanly without raising


def test_http_settings_post_requires_token(env, monkeypatch):
    monkeypatch.setenv("DASHBOARD_TOKEN", "tk")
    srv = dashboard.start("127.0.0.1", 0)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert requests.post(base + "/api/settings", json={"updates": {}}, timeout=5).status_code == 401
        assert requests.post(base + "/api/settings", json={"updates": {}}, headers={"X-Dashboard-Token": "tk"}, timeout=5).status_code == 200
    finally:
        srv.shutdown()
