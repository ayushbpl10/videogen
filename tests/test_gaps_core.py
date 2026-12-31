import json
from datetime import datetime
from unittest.mock import MagicMock

import pytest

from videogen import analytics
from videogen.metadata import Metadata
from videogen.topics import Job, State, load_topics, pick_next, _normalize_entry
from videogen.uploaders import instagram as ig


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for k in ("IG_USER_ID", "IG_ACCESS_TOKEN"):
        monkeypatch.delenv(k, raising=False)


def r(status=200, body=None, text=None, bad_json=False):
    m = MagicMock(status_code=status, ok=status < 300)
    if bad_json:
        m.json.side_effect = ValueError("no json")
    else:
        m.json.return_value = body if body is not None else {}
    m.text = text if text is not None else json.dumps(body or {})
    return m


# ---------- instagram ----------
def test_instagram_configured_check_and_errors(monkeypatch):
    assert not ig.configured()
    monkeypatch.setenv("IG_USER_ID", "1")
    monkeypatch.setenv("IG_ACCESS_TOKEN", "tok")
    assert ig.configured()
    monkeypatch.setattr(ig.requests, "get", lambda *a, **k: r(200, {"username": "me"}))
    assert ig.check() == "me"
    with pytest.raises(RuntimeError, match="Instagram API error 500"):
        ig._check(r(500, bad_json=True, text="boom"))                                # non-JSON error body
    with pytest.raises(RuntimeError):
        ig._check(r(200, {"error": {"message": "x"}}))
    assert ig._check(r(200, bad_json=True, text="plain")) == {"raw": "plain"}


def test_instagram_metrics_falls_back_to_core_then_fails(monkeypatch):
    monkeypatch.setenv("IG_ACCESS_TOKEN", "tok")
    seq = iter([r(400, text="unsupported metric"), r(200, {"data": [{"name": "reach", "values": [{"value": 5}]}]})])
    monkeypatch.setattr(ig.requests, "get", lambda *a, **k: next(seq))
    assert ig.metrics("M") == {"reach": 5}
    monkeypatch.setattr(ig.requests, "get", lambda *a, **k: r(400, text="nope tok"))
    with pytest.raises(RuntimeError, match="insights failed"):
        ig.metrics("M")


def upload_rig(monkeypatch, statuses, tmp_path):
    monkeypatch.setenv("IG_USER_ID", "1")
    monkeypatch.setenv("IG_ACCESS_TOKEN", "tok")
    seq = iter(statuses)
    posts = []
    monkeypatch.setattr(ig.requests, "post", lambda url, **k: posts.append((url, k)) or r(200, {"id": "C1" if "/media" in url and "publish" not in url else "M1"}))
    monkeypatch.setattr(ig.requests, "get", lambda *a, **k: r(200, {"status_code": next(seq)}))
    monkeypatch.setattr(ig.time, "sleep", lambda s: None)
    v = tmp_path / "v.mp4"
    v.write_bytes(b"video")
    return v, posts


def test_instagram_upload_polls_until_finished_with_trial(monkeypatch, tmp_path):
    v, posts = upload_rig(monkeypatch, ["IN_PROGRESS", "FINISHED"], tmp_path)
    assert ig.upload(v, Metadata("t", "d", ["x"], language="hi"), trial=True) == "M1"
    assert "trial_params" in posts[0][1]["data"]


def test_instagram_upload_error_and_timeout(monkeypatch, tmp_path):
    v, _ = upload_rig(monkeypatch, ["ERROR"], tmp_path)
    with pytest.raises(RuntimeError, match="processing failed"):
        ig.upload(v, Metadata("t", "d", ["x"], language="hi"))
    v, _ = upload_rig(monkeypatch, ["IN_PROGRESS"] * 5, tmp_path)
    clock = iter([0, 0, 1000, 2000, 3000])
    monkeypatch.setattr(ig.time, "time", lambda: next(clock))
    with pytest.raises(TimeoutError):
        ig.upload(v, Metadata("t", "d", ["x"], language="hi"), timeout=10)


# ---------- topics ----------
def write(tmp_path, text):
    p = tmp_path / "t.yaml"
    p.write_text(text)
    return p


def test_job_validation_errors():
    for kw, msg in (({"visuals": "x"}, "visuals"), ({"platform": "x"}, "platform"), ({"format": "x"}, "format"),
                    ({"cta": "x"}, "cta"), ({"upload": ["nope"]}, "unknown upload targets")):
        with pytest.raises(ValueError, match=msg):
            Job(category="c", topic="t", **kw).validate()


def test_load_topics_errors_and_entry_normalisation(tmp_path):
    for body in ("", "categories: []", "categories: {a: 3}", "categories: {a: {topics: []}}"):
        with pytest.raises(ValueError):
            load_topics(write(tmp_path, body))
    assert load_topics(write(tmp_path, "categories: {a: {topics: [x]}}"))["defaults"] == {}
    assert _normalize_entry({"topic": "T", "k": 1}) == {"topic": "T", "k": 1}
    with pytest.raises(ValueError, match="invalid topic entry"):
        _normalize_entry(123)
    cfg = load_topics(write(tmp_path, "categories: {a: {topics: [x]}}"))
    with pytest.raises(KeyError, match="unknown category"):
        pick_next(cfg, State(tmp_path / "s.json"), "zzz")


# ---------- analytics ----------
def test_collect_skips_records_without_valid_dates(tmp_path, monkeypatch):
    st = State(tmp_path / "s.json")
    st.data["history"] = [{"topic": "no date"}, {"topic": "bad", "created": "yesterday-ish"}]
    assert analytics.collect(st, now=datetime(2026, 12, 2)) == 0


def test_report_without_metrics_and_learning_flag(tmp_path, monkeypatch):
    assert "No metrics collected yet" in analytics.report(State(tmp_path / "s.json"))
    monkeypatch.setenv("LEARN_FROM_ANALYTICS", "false")
    assert analytics.learning_enabled() is False
