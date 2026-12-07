import json
from datetime import date, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from videogen import cli, dashboard, elevenlabs_tts as el, generate, nativeshort as ns, pipeline
from videogen.metadata import Metadata
from videogen.topics import State


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    for k in ("ELEVENLABS_API_KEY", "ELEVENLABS_VOICE", "ELEVENLABS_MODEL", "HINDI_TTS", "RUN_EVERY_DAYS", "GOOGLE_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(el, "_CACHE", {"sub": (0.0, None), "voices": (0.0, None)})
    return tmp_path


def on(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "xi")


def resp(status=200, body=None, content=b"", text=""):
    r = MagicMock(status_code=status, content=content, text=text)
    r.json.return_value = body or {}
    r.raise_for_status.side_effect = None if status < 400 else RuntimeError(f"HTTP {status}")
    return r


SUB_FREE = {"tier": "free", "character_limit": 10000, "character_count": 1000}


# ---------------- account ----------------
def test_subscription_is_cached_and_failures_are_tolerated(monkeypatch):
    on(monkeypatch)
    get = MagicMock(return_value=resp(body=SUB_FREE))
    monkeypatch.setattr(el.requests, "get", get)
    assert el.configured() and el.remaining() == 9000 and el.remaining() == 9000 and get.call_count == 1
    assert get.call_args.kwargs["headers"] == {"xi-api-key": "xi"}
    monkeypatch.setattr(el, "_CACHE", {"sub": (0.0, None), "voices": (0.0, None)})
    monkeypatch.setattr(el.requests, "get", MagicMock(return_value=resp(500)))
    assert el.subscription() is None and el.remaining() is None


def test_cost_counts_half_for_flash_models(monkeypatch):
    assert el.cost(["abcd", "ef"]) == 7
    monkeypatch.setenv("ELEVENLABS_MODEL", "eleven_flash_v2_5")
    assert el.cost(["abcd", "ef"]) == 4


def test_attribution_rules(monkeypatch):
    on(monkeypatch)
    monkeypatch.setattr(el, "subscription", lambda: {"tier": "free"})
    assert el.attribution_needed()
    monkeypatch.setattr(el, "subscription", lambda: {"tier": "starter"})
    assert not el.attribution_needed()
    monkeypatch.setattr(el, "subscription", lambda: None)
    assert el.attribution_needed()                                            # unknown: assume the free terms
    assert el.attribute("A short title") == "A short title | elevenlabs.io"
    assert el.attribute("Already by ELEVENLABS.IO") == "Already by ELEVENLABS.IO"
    long = el.attribute("x" * 200)
    assert len(long) == 95 and long.endswith("| elevenlabs.io")


# ---------------- voices ----------------
def test_voice_resolution(monkeypatch):
    on(monkeypatch)
    voices = {"voices": [{"name": "George - Warm, Captivating Storyteller", "voice_id": "JBFqnCBsd6RMkjVDRZzb"},
                         {"name": "Alice - Clear", "voice_id": "Xb7hH8MSUJpSbSDYk0k2"}]}
    get = MagicMock(return_value=resp(body=voices))
    monkeypatch.setattr(el.requests, "get", get)
    assert el.resolve_voice("george") == "JBFqnCBsd6RMkjVDRZzb" and el.resolve_voice("Alice") == "Xb7hH8MSUJpSbSDYk0k2"
    assert el.resolve_voice("JBFqnCBsd6RMkjVDRZzb") == "JBFqnCBsd6RMkjVDRZzb" and get.call_count == 1
    with pytest.raises(RuntimeError, match="not found"):
        el.resolve_voice("Nobody")
    assert el._pick_voice("af_heart") == "JBFqnCBsd6RMkjVDRZzb"               # Kokoro-style name: use the configured voice
    monkeypatch.setenv("ELEVENLABS_VOICE", "Alice")
    assert el._pick_voice("af_heart") == "Xb7hH8MSUJpSbSDYk0k2" and el._pick_voice("George") == "JBFqnCBsd6RMkjVDRZzb"
    monkeypatch.setattr(el, "_CACHE", {"sub": (0.0, None), "voices": (0.0, None)})
    monkeypatch.setattr(el.requests, "get", MagicMock(side_effect=RuntimeError("down")))
    with pytest.raises(RuntimeError, match="not found"):
        el.resolve_voice("George")


# ---------------- synthesis ----------------
def test_synth_line_request_and_errors(monkeypatch):
    on(monkeypatch)
    post = MagicMock(return_value=resp(content=b"\x01\x00" * 10))
    monkeypatch.setattr(el.requests, "post", post)
    monkeypatch.setenv("ELEVENLABS_MODEL", "eleven_flash_v2_5")
    assert el.synth_line("नमस्ते", "VID") == b"\x01\x00" * 10
    kw = post.call_args.kwargs
    assert post.call_args.args[0].endswith("/text-to-speech/VID") and kw["params"] == {"output_format": "pcm_24000"}
    assert kw["json"]["model_id"] == "eleven_flash_v2_5" and kw["json"]["text"] == "नमस्ते"
    monkeypatch.setattr(el.requests, "post", MagicMock(return_value=resp(401, text="quota_exceeded")))
    with pytest.raises(RuntimeError, match="HTTP 401"):
        el.synth_line("x", "VID")


def test_synthesize_refuses_when_credits_are_short_and_pads_each_line(monkeypatch, tmp_path):
    on(monkeypatch)
    monkeypatch.setattr(el, "subscription", lambda: {"tier": "free", "character_limit": 10, "character_count": 5})
    post = MagicMock()
    monkeypatch.setattr(el.requests, "post", post)
    with pytest.raises(RuntimeError, match="5 credits left"):
        el.synthesize(["a long enough line"], "George", tmp_path)
    assert not post.called                                                    # nothing spent
    monkeypatch.setattr(el, "subscription", lambda: {"tier": "free", "character_limit": 10000, "character_count": 0})
    monkeypatch.setattr(el, "resolve_voice", lambda n: "VID")
    monkeypatch.setattr(el, "synth_line", lambda t, v: b"\x01\x00" * 2400)
    ff = []
    monkeypatch.setattr(el._voice, "_ff", lambda *a: ff.append(a))
    out = el.synthesize(["एक", "दो"], "af_heart", tmp_path / "o")
    assert [p.name for p in out] == ["0000.wav", "0001.wav"] and len(ff) == 2 and "apad=pad_dur=0.28" in ff[0]
    assert (tmp_path / "o" / "0000.raw.wav").exists() and el._CACHE["sub"] == (0.0, None)
    monkeypatch.setattr(el, "subscription", lambda: None)                      # unknown balance: try anyway
    assert len(el.synthesize(["x"], "George", tmp_path / "o2")) == 1


# ---------------- Hindi provider order ----------------
def providers(monkeypatch, el_ok=True, gem_ok=True, el_fail=False, gem_fail=False, edge_ok=False, edge_fail=False):
    monkeypatch.setattr(ns.elevenlabs_tts, "configured", lambda: el_ok)
    monkeypatch.setattr(ns.gemini_tts, "configured", lambda: gem_ok)
    monkeypatch.setattr(ns.edge_tts_provider, "configured", lambda: edge_ok)

    def synth(name, fail):
        def f(texts, voice, d):
            if fail:
                raise RuntimeError(f"{name} broke")
            return [Path(name)]
        return f
    monkeypatch.setattr(ns.elevenlabs_tts, "synthesize", synth("eleven", el_fail))
    monkeypatch.setattr(ns.gemini_tts, "synthesize", synth("gemini", gem_fail))
    monkeypatch.setattr(ns.edge_tts_provider, "synthesize", synth("edge", edge_fail))


def test_hindi_prefers_elevenlabs_then_falls_back(monkeypatch, tmp_path):
    providers(monkeypatch)
    assert ns._tts("hi", ["x"], "af_heart", tmp_path) == ([Path("eleven")], "elevenlabs")
    providers(monkeypatch, el_fail=True)
    assert ns._tts("hi", ["x"], "Charon", tmp_path) == ([Path("gemini")], "gemini")
    providers(monkeypatch, el_ok=False)
    assert ns._tts("hi", ["x"], "Charon", tmp_path)[1] == "gemini"
    monkeypatch.setenv("HINDI_TTS", "gemini,elevenlabs, bogus")
    providers(monkeypatch)
    assert ns._tts("hi", ["x"], "Charon", tmp_path)[1] == "gemini"
    providers(monkeypatch, gem_fail=True)
    assert ns._tts("hi", ["x"], "Charon", tmp_path)[1] == "elevenlabs"


def test_hindi_with_no_working_provider_fails_clearly(monkeypatch, tmp_path):
    providers(monkeypatch, el_ok=False, gem_ok=False)
    with pytest.raises(RuntimeError, match="none configured"):
        ns._tts("hi", ["x"], "Charon", tmp_path)
    providers(monkeypatch, el_fail=True, gem_fail=True)
    with pytest.raises(RuntimeError, match="gemini broke"):
        ns._tts("hi", ["x"], "Charon", tmp_path)


# ---------------- attribution in the pipeline ----------------
def attribution_rig(monkeypatch, tmp_path, tts, free):
    (tmp_path / "t.yaml").write_text("categories:\n  a: {topics: [A1]}\n")
    video = tmp_path / "v.mp4"
    video.write_bytes(b"v")
    monkeypatch.setenv("PEXELS_API_KEY", "k")
    monkeypatch.setattr(generate, "generate_video", lambda job, runs: generate.Result(video, {"scenes": [{"script_line": "x"}], "tts": tts}, tmp_path))
    monkeypatch.setattr(pipeline.metadata, "generate_metadata", lambda j, s: Metadata("Bharata and the sandals", "Desc.", []))
    monkeypatch.setattr(pipeline, "_duration", lambda v: 5.0)
    monkeypatch.setattr(pipeline.elevenlabs_tts, "attribution_needed", lambda: free)
    return str(tmp_path / "t.yaml")


@pytest.mark.parametrize("tts,free,credited", [("elevenlabs", True, True), ("elevenlabs", False, False), ("gemini", True, False)])
def test_title_credits_elevenlabs_only_when_required(monkeypatch, tmp_path, tts, free, credited):
    res = pipeline.run_once(attribution_rig(monkeypatch, tmp_path, tts, free), upload=False)
    assert res["meta"]["title"].endswith("| elevenlabs.io") is credited and ("Voice: elevenlabs.io" in res["meta"]["description"]) is credited


# ---------------- every N days ----------------
def history(tmp_path, *dates):
    st = State(tmp_path / "data" / "state.json")
    st.data["history"] = [{"created": f"{d}T09:00:00", "topic": "t", "category": "c"} for d in dates]
    st.save()


def test_due_follows_run_every_days(tmp_path, monkeypatch):
    assert pipeline.due()                                                       # default: every day
    monkeypatch.setenv("RUN_EVERY_DAYS", "2")
    assert pipeline.due(date(2026, 12, 2))                                      # no history yet
    history(tmp_path, "2026-12-01", "2026-11-20")
    assert not pipeline.due(date(2026, 12, 2)) and pipeline.due(date(2026, 12, 3)) and pipeline.due(date(2026, 12, 9))
    st = State(tmp_path / "data" / "state.json")
    st.data["history"].append({"topic": "no date"})
    st.save()
    assert pipeline.due(date(2026, 12, 3))                                      # records without a date are ignored


def test_scheduler_skips_the_off_days(monkeypatch):
    runs = []
    monkeypatch.setenv("RUN_EVERY_DAYS", "2")
    monkeypatch.setattr(cli.pipeline, "due", lambda profile="main": False)
    monkeypatch.setattr(cli.pipeline, "run_once", lambda f, profile="main": runs.append(f))
    cli._run_with_retries()
    assert runs == []
    monkeypatch.setattr(cli.pipeline, "due", lambda profile="main": True)
    monkeypatch.setattr(cli.pipeline, "sameday_pending", lambda profile="main": False)
    cli._run_with_retries()
    assert len(runs) == 1


def test_dashboard_next_run_waits_for_the_off_day(tmp_path, monkeypatch):
    monkeypatch.setenv("SCHEDULE_CRON", "0 9 * * *")
    monkeypatch.setenv("TZ", "UTC")
    today = datetime.now()
    history(tmp_path, today.strftime("%Y-%m-%d"))
    every1 = dashboard._next_run()
    monkeypatch.setenv("RUN_EVERY_DAYS", "3")
    every3 = dashboard._next_run()
    assert every3 > every1 and every3[:10] > every1[:10]
    st = State(tmp_path / "data" / "state.json")
    st.data["history"] = []
    st.save()
    assert dashboard._next_run() == every1                                      # nothing made yet: next cron time
