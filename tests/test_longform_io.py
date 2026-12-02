import json
import time
from unittest.mock import MagicMock

import pytest

from videogen.longform import footage as fm
from videogen.longform import research, voice
from videogen.longform.footage import Footage
from videogen.topics import Job


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for k in ("PEXELS_API_KEY", "PIXABAY_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(fm.time, "sleep", lambda s: None)


def resp(body=None, ok=True, chunks=()):
    r = MagicMock()
    r.json.return_value = body or {}
    r.raise_for_status.side_effect = None if ok else RuntimeError("http 500")
    r.iter_content.return_value = list(chunks)
    r.__enter__ = lambda s: s
    r.__exit__ = lambda s, *a: False
    return r


# ---------- footage ----------
def test_pexels_filters_landscape_mp4(tmp_path, monkeypatch):
    monkeypatch.setenv("PEXELS_API_KEY", "k")
    body = {"videos": [
        {"id": 1, "duration": 12, "video_files": [{"file_type": "video/mp4", "width": 1280, "link": "https://a/1280"},
                                                  {"file_type": "video/mp4", "width": 1920, "link": "https://a/1920"},
                                                  {"file_type": "video/webm", "width": 1920, "link": "x"}]},
        {"id": 2, "duration": 5, "video_files": [{"file_type": "video/mp4", "width": 640, "link": "tiny"}]}]}
    monkeypatch.setattr(fm.requests, "get", MagicMock(return_value=resp(body)))
    assert Footage(tmp_path)._pexels("dawn") == [("pexels-1", "https://a/1920", 12.0)]


def test_pixabay_cache_throttle_and_rendition(tmp_path, monkeypatch):
    monkeypatch.setenv("PIXABAY_API_KEY", "k")
    hits = [{"id": 7, "duration": 9, "videos": {"large": {"url": "https://p/4k", "width": 3840},
                                                "medium": {"url": "https://p/1080", "width": 1920},
                                                "tiny": {"url": "https://p/t", "width": 480}}},
            {"id": 8, "videos": {}}]
    get = MagicMock(return_value=resp({"hits": hits}))
    monkeypatch.setattr(fm.requests, "get", get)
    f = Footage(tmp_path)
    f._last_pixabay = time.time()                                    # forces the throttle sleep branch
    assert f._pixabay("river") == [("pixabay-7", "https://p/1080", 9.0)]
    assert f._pixabay("river")[0][0] == "pixabay-7" and get.call_count == 1       # second call: 24h disk cache
    assert Footage._closest_to_1080p({}) is None


def test_search_order_fallback_errors_and_memo(tmp_path, monkeypatch):
    monkeypatch.setenv("PEXELS_API_KEY", "p")
    monkeypatch.setenv("PIXABAY_API_KEY", "x")
    f = Footage(tmp_path)
    monkeypatch.setattr(f, "_pexels", MagicMock(side_effect=RuntimeError("429")))
    monkeypatch.setattr(f, "_pixabay", MagicMock(return_value=[("pixabay-1", "https://u", 3.0)]))
    assert f._search("q") == [("pixabay-1", "https://u", 3.0)]
    f._search("q")
    assert f._pixabay.call_count == 1                                # memoised per query
    monkeypatch.setattr(f, "_pexels", MagicMock(return_value=[("pexels-9", "https://v", 4.0)]))
    assert f._search("other")[0][0] == "pexels-9" and f._pixabay.call_count == 1  # pixabay skipped when pexels answers
    assert Footage(tmp_path / "nokeys")._search("z") == []


def test_download_rules_and_cache(tmp_path, monkeypatch):
    f = Footage(tmp_path)
    with pytest.raises(ValueError):
        f._download("c", "http://insecure")
    get = MagicMock(return_value=resp(chunks=[b"ab", b"cd"]))
    monkeypatch.setattr(fm.requests, "get", get)
    p = f._download("c1", "https://ok/v.mp4")
    assert p.read_bytes() == b"abcd" and not p.with_suffix(".part").exists()
    f._download("c1", "https://ok/v.mp4")
    assert get.call_count == 1                                       # cached


def test_pick_prefers_long_enough_unused_and_falls_back(tmp_path, monkeypatch):
    f = Footage(tmp_path)
    monkeypatch.setattr(f, "_search", lambda q: {"main": [("a", "https://a", 2.0), ("b", "https://b", 10.0)],
                                                  "alt": [("c", "https://c", 10.0)]}.get(q, []))
    monkeypatch.setattr(f, "_download", lambda cid, url: tmp_path / f"{cid}.mp4")
    path, cid = f.pick("main", 6.0)
    assert cid == "b" and f.used == {"b"}
    assert f.pick("main", 6.0)[1] == "a"                             # b is used: next best
    assert f.pick("nothing", 1.0, fallback="alt")[1] == "c"          # fallback query
    path, cid = f.pick("nothing", 1.0)
    assert path is None and len(cid) == 8


def test_pick_skips_failed_downloads(tmp_path, monkeypatch):
    f = Footage(tmp_path)
    monkeypatch.setattr(f, "_search", lambda q: [("bad", "https://x", 9.0), ("good", "https://y", 9.0)])
    monkeypatch.setattr(f, "_download", lambda cid, url: (_ for _ in ()).throw(OSError("net")) if cid == "bad" else tmp_path / "g.mp4")
    assert f.pick("q", 5.0)[1] == "good"


# ---------- research ----------
def test_wikipedia_collects_extracts_and_credits(monkeypatch):
    seq = iter([resp({"query": {"search": [{"title": "Hanuman"}, {"title": "Empty"}]}}),
                resp({"query": {"pages": {"1": {"extract": "  A monkey god.  "}}}}),
                resp({"query": {"pages": {"2": {"extract": ""}}}})])
    monkeypatch.setattr(research.requests, "get", lambda *a, **k: next(seq))
    s = research.wikipedia("Hanuman", max_chars=6)
    assert "# Hanuman (Wikipedia)\nA monk" in s.text and s.credits == [("Hanuman", "https://en.wikipedia.org/wiki/Hanuman")]


def test_wikipedia_failure_returns_empty(monkeypatch):
    monkeypatch.setattr(research.requests, "get", MagicMock(side_effect=RuntimeError("offline")))
    s = research.wikipedia("x")
    assert s.text == "" and s.credits == []


def test_gather_adds_owner_context_and_warns(monkeypatch, caplog):
    monkeypatch.setattr(research, "wikipedia", lambda t: research.Sources("W", []))
    assert research.gather(Job(category="c", topic="T", context="ctx")).text.startswith("# Channel owner context\nctx\nW")
    monkeypatch.setattr(research, "wikipedia", lambda t: research.Sources())
    with caplog.at_level("WARNING"):
        assert research.gather(Job(category="c", topic="T")).text == ""
    assert "no sources found" in caplog.text


# ---------- voice ----------
def test_duration_and_silence_and_synthesize(tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        out = MagicMock(stdout=" 1.25\n")
        return out
    monkeypatch.setattr(voice.subprocess, "run", fake_run)
    assert voice.duration(tmp_path / "a.wav") == 1.25
    assert voice.silence(tmp_path / "s.wav", 0.5) == tmp_path / "s.wav" and "anullsrc=r=24000:cl=mono" in calls[-1]
    orr = tmp_path / "openreels"
    (orr / "src" / "providers" / "tts").mkdir(parents=True)
    monkeypatch.setenv("OPENREELS_DIR", str(orr))
    monkeypatch.setattr(voice, "WORKER_SRC", tmp_path / "worker.ts")
    (tmp_path / "worker.ts").write_text("//ts")
    calls.clear()
    paths = voice.synthesize(["one", "two"], "af_heart", tmp_path / "out")
    cfg = json.loads((tmp_path / "out" / "tts.json").read_text())
    assert cfg["voice"] == "af_heart" and [i["text"] for i in cfg["items"]] == ["one", "two"]
    assert paths == [tmp_path / "out" / "0000.wav", tmp_path / "out" / "0001.wav"]
    assert calls[0][0] == "node" and any("apad=pad_dur=0.28" in str(c) for c in calls[1])
    assert (orr / "src" / "providers" / "tts" / "videogen-kokoro-batch.ts").read_text() == "//ts"
