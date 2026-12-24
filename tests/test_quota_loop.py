"""Tests for running until daily provider quotas are exhausted."""
import argparse
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from videogen import cli, pipeline
from videogen.genvis import ProviderExhausted, chain, cloudflare, kaggle_gpu, nereo, pollinations, usage
from videogen.nativeshort import Line, _images
from videogen.topics import Job, State
from videogen.uploaders import youtube


def test_chain_has_quota_across_providers(monkeypatch):
    # nothing configured
    monkeypatch.setattr(cloudflare, "configured", lambda: False)
    monkeypatch.setattr(pollinations, "configured", lambda: False)
    monkeypatch.setattr(nereo, "configured", lambda: False)
    monkeypatch.setattr(kaggle_gpu, "configured", lambda: False)
    assert not chain.has_quota()

    # cloudflare has quota
    monkeypatch.setattr(cloudflare, "configured", lambda: True)
    monkeypatch.setattr(usage, "is_exhausted", lambda *a: False)
    monkeypatch.setattr(cloudflare, "remaining", lambda: 1000)
    assert chain.has_quota()

    # cloudflare exhausted, pollinations has quota
    monkeypatch.setattr(cloudflare, "remaining", lambda: 0)
    monkeypatch.setattr(pollinations, "configured", lambda: True)
    assert chain.has_quota()

    # pollinations exhausted, nereo has budget
    def fake_exhausted(prov, window):
        return prov in ("cloudflare", "pollinations")
    monkeypatch.setattr(usage, "is_exhausted", fake_exhausted)
    monkeypatch.setattr(nereo, "configured", lambda: True)
    monkeypatch.setattr(nereo, "budget_usd", lambda: 1.0)
    monkeypatch.setattr(nereo, "spent_today", lambda: 0.1)
    assert chain.has_quota()

    # nereo spent out, kaggle has weekly hours
    monkeypatch.setattr(nereo, "spent_today", lambda: 1.0)
    monkeypatch.setattr(kaggle_gpu, "configured", lambda: True)
    assert chain.has_quota()

    # all exhausted
    monkeypatch.setattr(usage, "is_exhausted", lambda *a: True)
    assert not chain.has_quota()


def test_pipeline_videos_today_and_has_quota(tmp_path, monkeypatch):
    import time
    today = time.strftime("%Y-%m-%d")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    st = State(tmp_path / "state.json")
    st.add_history({"created": f"{today}T08:00:00"})
    st.add_history({"created": f"{today}T08:30:00"})
    st.add_history({"created": "2026-12-01T08:00:00"})
    st.save()
    assert pipeline.videos_today("main") == 2
    assert pipeline.videos_today("main", today) == 2
    assert pipeline.videos_today("main", "2026-12-01") == 1

    monkeypatch.setenv("MAX_VIDEOS_PER_DAY", "2")
    assert not pipeline.has_quota("main")  # reached ceiling

    monkeypatch.setenv("MAX_VIDEOS_PER_DAY", "5")
    monkeypatch.setattr(chain, "has_quota", lambda: True)
    assert pipeline.has_quota("main")
    monkeypatch.setattr(chain, "has_quota", lambda: False)
    assert not pipeline.has_quota("main")


def test_run_with_retries_loops_until_quota_exhausted(tmp_path, monkeypatch):
    runs = []
    quota = [True, False]
    monkeypatch.setattr(cli.pipeline, "due", lambda profile="main": True)
    monkeypatch.setattr(cli.pipeline, "sameday_pending", lambda profile="main": False)
    monkeypatch.setattr(cli.pipeline, "run_once", lambda f, profile="main": runs.append(len(runs)))
    monkeypatch.setattr(cli.pipeline, "has_quota", lambda profile="main": quota.pop(0) if quota else False)
    monkeypatch.setenv("RUN_UNTIL_EXHAUSTED", "true")

    cli._run_with_retries()
    assert len(runs) == 2  # ran twice then has_quota was False

    # when run_until_exhausted is false
    runs.clear()
    monkeypatch.setenv("RUN_UNTIL_EXHAUSTED", "false")
    monkeypatch.setattr(cli.pipeline, "has_quota", lambda profile="main": True)
    cli._run_with_retries()
    assert len(runs) == 1


def test_run_with_retries_stops_on_provider_exhausted(monkeypatch):
    runs = []
    def boom(*a, **k):
        runs.append(1)
        raise ProviderExhausted("cloudflare", "no neurons left")

    monkeypatch.setattr(cli.pipeline, "due", lambda profile="main": True)
    monkeypatch.setattr(cli.pipeline, "run_once", boom)
    monkeypatch.setenv("RUN_UNTIL_EXHAUSTED", "true")
    cli._run_with_retries()
    assert len(runs) == 1


def test_cmd_run_until_exhausted(tmp_path, monkeypatch, capsys):
    runs = []
    quota = [True, False]
    monkeypatch.setattr(cli.pipeline, "run_once", lambda f, c, t, o, upload, profile="main": runs.append(1) or {
        "video": "v.mp4", "archive": "a", "done": {"youtube": "ID"}})
    monkeypatch.setattr(cli.pipeline, "has_quota", lambda profile="main": quota.pop(0) if quota else False)
    a = argparse.Namespace(category=None, topic=None, format=None, visuals=None, platform=None, archetype=None,
                           pacing=None, voice=None, no_music=False, direction=None, upload=None, no_upload=True,
                           language=None, pipeline="main", until_exhausted=True)
    cli.cmd_run(a)
    assert len(runs) == 2

    # ProviderExhausted prints message and exits
    monkeypatch.setattr(cli.pipeline, "run_once", MagicMock(side_effect=ProviderExhausted("youtube", "quota exceeded")))
    cli.cmd_run(a)
    assert "daily quota exhausted" in capsys.readouterr().out

    # held result skips to next topic when until_exhausted=True and quota remains
    seq = [{"held": ["bad line"], "archive": None, "done": {}}, {"video": "v2.mp4", "archive": "a2", "done": {"youtube": "ID2"}}]
    q2 = [True, False]
    monkeypatch.setattr(cli.pipeline, "run_once", lambda f, c, t, o, upload, profile="main": seq.pop(0))
    monkeypatch.setattr(cli.pipeline, "has_quota", lambda profile="main": q2.pop(0) if q2 else False)
    cli.cmd_run(a)
    assert seq == [] and q2 == []


def test_nativeshort_images_raises_exhausted_or_uses_text_cards(tmp_path, monkeypatch):
    lines = [Line("text1"), Line("text2")]
    job = Job(category="ramayana", topic="topic", language="hi")
    monkeypatch.setattr(chain, "verified_images", lambda p, t, w, h, d: [None, None])

    # default: raises ProviderExhausted
    monkeypatch.setenv("ALLOW_TEXT_CARDS_ON_EXHAUSTION", "false")
    with pytest.raises(ProviderExhausted, match="all AI image generators exhausted"):
        _images(job, lines, tmp_path)

    # opt-in: text cards fallback
    monkeypatch.setenv("ALLOW_TEXT_CARDS_ON_EXHAUSTION", "true")
    cards = _images(job, lines, tmp_path)
    assert len(cards) == 2 and all(c.exists() for c in cards)


def test_youtube_upload_catches_quota_exceeded(monkeypatch, tmp_path):
    svc = MagicMock()
    req = svc.videos().insert.return_value
    req.next_chunk.side_effect = RuntimeError("403 Forbidden: quotaExceeded")
    monkeypatch.setattr(youtube, "_service", lambda profile="": svc)
    monkeypatch.setattr(youtube, "MediaFileUpload", MagicMock())
    from videogen.metadata import Metadata
    with pytest.raises(ProviderExhausted, match="YouTube daily upload quota exceeded"):
        youtube.upload(tmp_path / "v.mp4", Metadata("T", "D"))
