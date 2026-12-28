"""Regression tests for bugs identified and fixed during codebase review."""
from __future__ import annotations

import asyncio
import json
import threading
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.error import HTTPError

import pytest
import requests

from videogen import (
    analytics,
    archetypes,
    characters,
    cli,
    dashboard,
    edge_tts_provider,
    elevenlabs_tts,
    failures,
    gemini_tts,
    generate,
    imgcheck,
    longform,
    mdrender,
    metadata as md,
    nativeshort as ns,
    pipeline,
    safety,
    secure,
    settings,
    status,
)
from videogen.genvis import ProviderExhausted, chain, cloudflare, gateway, hf_video, nereo, pollinations, usage
from videogen.longform import render as lf_render, script as lf_script
from videogen.topics import Job, State, build_job, load_topics, pick_next
from videogen.uploaders import youtube


@pytest.fixture(autouse=True)
def _clean_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    return tmp_path


# ---------------- Devanagari, safety, characters, imgcheck, archetypes ----------------
def test_clean_tags_preserves_devanagari_matras_and_chat_malformed_json(monkeypatch):
    tags = md._clean_tags(["#रामायण", "महाभारत", "श्रीमद्भगवद्गीता", "हिंदी!", "रामायण"])
    assert tags == ["रामायण", "महाभारत", "श्रीमद्भगवद्गीता", "हिंदी"]

    bad_200 = MagicMock(ok=True, status_code=200)
    bad_200.json.return_value = {"error": {"message": "bad"}}
    good_200 = MagicMock(ok=True, status_code=200)
    good_200.json.return_value = {"choices": [{"message": {"content": "ok"}}]}
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("GOOGLE_API_KEY", "k")
    monkeypatch.setattr(md.requests, "post", MagicMock(side_effect=[bad_200, good_200]))
    assert md.chat("hello") == "ok"


def test_safety_catches_hindi_groups_and_deities_with_matras():
    assert [(i.problem, i.hard) for i in safety.scan(["kill मुसलमानों को"])] == [("incitement against a community", True)]
    assert [(i.problem, i.hard) for i in safety.scan(["terrorists सिखों हैं"])] == [("slur or dehumanising wording", True)]
    assert [(i.problem, i.hard) for i in safety.scan(["fake सीता"])] == [("mockery of the divine", False)]
    assert [(i.problem, i.hard) for i in safety.scan(["stupid देवता"])] == [("mockery of the divine", False)]


def test_characters_find_devanagari_boundaries_and_imgcheck_word_boundaries(monkeypatch):
    assert characters.find("रामायण की कथा") == []
    assert characters.find("एक भीमकाय राक्षस") == []
    assert [c.key for c in characters.find("राम और सीता")] == ["Rama", "Sita"]

    monkeypatch.setenv("GOOGLE_API_KEY", "k")
    r_elder = MagicMock(status_code=200)
    r_elder.json.return_value = {"choices": [{"message": {"content": json.dumps({
        "score": "", "problems": None, "fix": "none",
    })}}]}
    monkeypatch.setattr(imgcheck.requests, "post", MagicMock(return_value=r_elder))
    chk = imgcheck.check(b"png", "Sage Valmiki in ashram", "dramatic lighting")
    assert chk is not None and chk.score == 7 and chk.problems == []

    r_eld_prob = MagicMock(status_code=200)
    r_eld_prob.json.return_value = {"choices": [{"message": {"content": json.dumps({
        "score": "8", "problems": ["elderly man with beard"], "fix": "keep young",
    })}}]}
    monkeypatch.setattr(imgcheck.requests, "post", MagicMock(return_value=r_eld_prob))
    assert imgcheck.check(b"png", "Sage Dasharatha", "dramatic lighting").score == 8
    assert imgcheck.check(b"png", "Lord Rama smiling", "dramatic lighting").score == 1

    r_hanuman = MagicMock(status_code=200)
    r_hanuman.json.return_value = {"choices": [{"message": {"content": json.dumps({
        "score": "8", "problems": ["looks like a normal human"], "fix": "monkey face",
    })}}]}
    monkeypatch.setattr(imgcheck.requests, "post", MagicMock(return_value=r_hanuman))
    assert imgcheck.check(b"png", "Hanuman leaped", "").score == 1

    enriched = characters.enrich_prompt("A " * 1100, "Rama")
    improved = imgcheck.improve_prompt(enriched, imgcheck.Check(3, ["too dark"], "brighten"))
    assert improved.endswith(f" {characters.RESPECT}.")


def test_archetypes_sacrifice_and_hindi_matra_words():
    assert archetypes.detect_archetype("A warrior's sacrifice").key == "veer_gatha"
    assert archetypes.detect_archetype("नियति का खेल").key == "shaap_vardaan"
    assert archetypes.detect_archetype("माया का जाल").key == "rahasya_bodh"


# ---------------- longform, topics, generate ----------------
def test_longform_script_string_hashtags_cartoon_and_render_short_thumb(monkeypatch, tmp_path):
    job = Job(category="moral_stories", topic="Kind rabbit", kind="cartoon", format="long", language="hi")
    seen = []

    def fake_chat(prompt, **kw):
        seen.append(prompt)
        if "chapters" in prompt:
            return json.dumps({
                "title_options": ["T1"], "thumbnail_text": "Thumb", "promise": "Promise",
                "hashtags": "rabbit",
                "chapters": [
                    {"title": "अषोक वन", "points": ["p1"], "open_loop": "सिता कहां"},
                    {"title": "Ch2", "points": ["p2"], "open_loop": "L2"},
                    {"title": "Ch3", "points": ["p3"], "open_loop": "L3"},
                ],
            })
        return json.dumps({"lines": [{"text": "एक खरगोश था", "query": "rabbit", "image_prompt": "rabbit"}]})

    monkeypatch.setattr(md, "chat", fake_chat)
    sc = lf_script.write_script(job, MagicMock(text="src"))
    assert "rabbit" in sc.hashtags and not any("dharma_sankat" in p.lower() for p in seen)
    assert sc.chapters[0].title == "अशोक वन" and sc.chapters[0].open_loop == "सीता कहां"

    # render uses min(1.0, duration * 0.5) when first segment < 1.0s
    extracted = []
    monkeypatch.setattr(lf_render, "_res", lambda: (640, 360))
    monkeypatch.setattr(lf_render.voice, "duration", lambda p: 0.6)
    monkeypatch.setattr(lf_render.cards, "chapter_card", lambda p, n, t, w, h: p)
    monkeypatch.setattr(lf_render.cards, "text_shot", lambda p, t, w, h: p)
    monkeypatch.setattr(lf_render.cards, "extract_frame", lambda v, p, at: extracted.append(at) or p)
    monkeypatch.setattr(lf_render, "render_still", lambda *a: a[3])
    monkeypatch.setattr(lf_render, "_concat", lambda *a: None)
    monkeypatch.setattr(lf_render, "_ff", lambda *a: None)
    monkeypatch.setattr(lf_render, "_music", lambda m: None)
    monkeypatch.setattr(lf_render, "write_srt", lambda segs, p: p)
    footage = MagicMock()
    footage.pick.return_value = (None, "")
    lf_render.render(sc, [tmp_path / "a.wav"] * len([ln for s in sc.sections for ln in s.lines]),
                     footage, tmp_path / "out", with_music=False)
    assert extracted == [0.3]


def test_topics_language_precedence_and_stripped_pick_next(tmp_path):
    p = tmp_path / "t.yaml"
    p.write_text(
        "defaults:\n  language: hi\ncategories:\n  a:\n    languages: [en]\n    topics:\n      - '  Spaced Topic  '\n",
        encoding="utf-8",
    )
    cfg = load_topics(p)
    st = State(tmp_path / "state.json")
    job = build_job(cfg, "a", cfg["categories"]["a"]["topics"][0])
    assert job.language == "en" and job.languages == ["en"]
    st.mark_used("a", job.topic)
    assert pick_next(cfg, st, "a")[1] == "  Spaced Topic  "


def test_generate_no_retry_on_content_blocked_or_exhausted_and_dir_collision(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    calls = []

    def fail_cb(job, root, model):
        calls.append(model)
        raise safety.ContentBlocked(["blocked"])

    with monkeypatch.context() as mp:
        mp.setattr(generate, "_generate", fail_cb)
        with pytest.raises(safety.ContentBlocked):
            generate.generate_video(Job(category="a", topic="t", language="en"), tmp_path)
        assert calls == [None]

        calls.clear()
        mp.setattr(generate, "_generate", lambda j, r, m: calls.append(m) or (_ for _ in ()).throw(ProviderExhausted("x")))
        with pytest.raises(ProviderExhausted):
            generate.generate_video(Job(category="a", topic="t", language="en"), tmp_path)
        assert calls == [None]

    # refine_stock_queries handles {"queries": [...]} dict wrapper
    monkeypatch.setattr(generate, "chat", lambda *a, **k: json.dumps({"queries": [{"i": 0, "query": "calm river"}]}))
    sc = {"scenes": [{"visual_type": "stock_video", "visual_prompt": "old", "script_line": "x"}]}
    assert generate.refine_stock_queries(sc, "T")["scenes"][0]["visual_prompt"] == "calm river"

    # _generate out_dir collision deduplication
    monkeypatch.setattr(generate.time, "strftime", lambda fmt: "20261208-090000")
    (tmp_path / "20261208-090000").mkdir()
    monkeypatch.setattr(generate, "ai_scene_budget", lambda j: 0)
    monkeypatch.setattr(generate, "_run", lambda *a: (_ for _ in ()).throw(RuntimeError("stop")))
    with pytest.raises(RuntimeError, match="stop"):
        generate._generate(Job(category="a", topic="t", language="en", visuals="stock"), tmp_path, None)
    assert (tmp_path / "20261208-090000-2").is_dir()


# ---------------- genvis failover & TTS ----------------
def test_genvis_cloudflare_gateway_nereo_pollinations_hf_usage(monkeypatch, tmp_path):
    # usage.add preserves exhausted flag
    usage.mark_exhausted("p1", "day")
    usage.add("p1", "day", 5)
    assert usage.is_exhausted("p1", "day")

    # cloudflare multi-account quota check & non-mutated cost & partial remaining
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "a1")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "t1")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID_2", "a2")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN_2", "t2")
    monkeypatch.setenv("CF_DAILY_NEURONS", "200")
    usage.mark_exhausted("cloudflare", "day")
    assert chain.has_quota()  # account 2 still has budget
    usage.add("cloudflare_2", "day", 100)  # 100 left < 172.8 (1024x1024)
    with pytest.raises(ProviderExhausted):
        cloudflare.generate("p", 1024, 1024)
    assert not usage.is_exhausted("cloudflare_2", "day") and cloudflare.remaining() == 100.0

    # gateway fit_size("0x0") / None and Nereo failover
    assert gateway.fit_size("0x0") == (1024, 1024)
    assert gateway.fit_size(None) == (1024, 1024)
    with monkeypatch.context() as mp:
        mp.setattr(gateway.cloudflare, "generate", MagicMock(side_effect=ProviderExhausted("cloudflare")))
        mp.setattr(gateway.nereo, "configured", lambda: True)
        mp.setattr(gateway.nereo, "generate", lambda p, w, h: b"\x89PNGnereo")
        assert gateway._generate_sync("p", 512, 512) == b"\x89PNGnereo"

    # nereo 402 marks day exhausted; 401 status poll fails fast
    monkeypatch.setenv("NEREO_API_KEY", "nk")
    r402 = MagicMock(status_code=402, ok=False, text="INSUFFICIENT")
    monkeypatch.setattr(nereo.requests, "post", lambda *a, **k: r402)
    with pytest.raises(ProviderExhausted):
        nereo.generate("p")
    assert usage.is_exhausted("nereo", "day")

    monkeypatch.setattr(usage, "is_exhausted", lambda *a: False)
    r_ok = MagicMock(status_code=200, ok=True)
    r_ok.json.return_value = {"status_url": "https://api.nereo.io/s/1"}
    r401 = MagicMock(status_code=401, ok=False, text="unauthorized")
    monkeypatch.setattr(nereo.requests, "post", lambda *a, **k: r_ok)
    monkeypatch.setattr(nereo.requests, "get", lambda *a, **k: r401)
    monkeypatch.setattr(nereo.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError, match="HTTP 401"):
        nereo.generate("p")

    # pollinations rejects html content-type & quotes slashes
    monkeypatch.setenv("POLLINATIONS_ENABLED", "true")
    seen_urls = []
    html_resp = MagicMock(status=200, headers={"Content-Type": "text/html"})
    html_resp.__enter__.return_value = html_resp
    html_resp.__exit__.return_value = None

    def fake_pol(req, timeout=None):
        seen_urls.append(req.full_url)
        return html_resp

    monkeypatch.setattr(pollinations, "urlopen", fake_pol)
    with pytest.raises(RuntimeError, match="non-image"):
        pollinations.generate("a/b")
    assert "a%2Fb" in seen_urls[0]

    # hf_video event: error (quota & generic) + TimeoutError retry in poll
    monkeypatch.setenv("HF_TOKEN", "hf")
    monkeypatch.setattr(hf_video.time, "sleep", lambda s: None)

    def stream_lines(lines):
        m = MagicMock()
        m.read.return_value = "\n".join(lines).encode()
        m.__enter__.return_value = m
        m.__exit__.return_value = None
        return m

    step_err = iter([
        stream_lines([json.dumps({"event_id": "e1"})]),
        stream_lines(["event: error", 'data: "You exceeded GPU quota"']),
    ])
    monkeypatch.setattr(hf_video, "urlopen", lambda *a, **k: next(step_err))
    with pytest.raises(ProviderExhausted, match="quota exhausted"):
        hf_video.generate_clip("p")

    monkeypatch.setattr(usage, "is_exhausted", lambda *a: False)
    step_gen = iter([
        stream_lines([json.dumps({"event_id": "e2"})]),
        TimeoutError("sse chunk timeout"),
        stream_lines(["event: error", 'data: "OOM"']),
    ])

    def fake_hf_open(*a, **k):
        v = next(step_gen)
        if isinstance(v, Exception):
            raise v
        return v

    monkeypatch.setattr(hf_video, "urlopen", fake_hf_open)
    with pytest.raises(RuntimeError, match="ZeroGPU error"):
        hf_video.generate_clip("p")


def test_tts_providers_hardening(monkeypatch, tmp_path):
    # gemini_tts: RequestException retry, invalid 200 JSON, non-Gemini voice "George" fallback
    monkeypatch.setenv("GOOGLE_API_KEY", "gk")
    monkeypatch.setenv("GEMINI_TTS_MODELS", "m1")
    monkeypatch.setattr(gemini_tts, "_throttle", lambda: None)
    monkeypatch.setattr(gemini_tts.time, "sleep", lambda s: None)
    bad_json = MagicMock(status_code=200)
    bad_json.json.side_effect = ValueError("bad json")
    monkeypatch.setattr(gemini_tts.requests, "post", MagicMock(side_effect=[requests.Timeout("t"), bad_json]))
    with pytest.raises(RuntimeError, match="no audio in reply"):
        gemini_tts.synth_line("hi")

    monkeypatch.setattr(gemini_tts.requests, "post", MagicMock(side_effect=[requests.Timeout("t1"), requests.Timeout("t2"), requests.Timeout("t3")]))
    with pytest.raises(RuntimeError, match="Gemini TTS failed"):
        gemini_tts.synth_line("hi")

    seen_voices = []
    monkeypatch.setattr(gemini_tts, "synth_line", lambda t, v, s: seen_voices.append(v) or b"RIFF")
    monkeypatch.setattr(gemini_tts._voice, "_ff", lambda *a: None)
    gemini_tts.synthesize(["a"], "George", tmp_path / "gtts")
    assert seen_voices == [gemini_tts.DEFAULT_VOICE]

    # edge_tts_provider: works in a thread with no prior event loop & empty EDGE_TTS_VOICE
    monkeypatch.setenv("EDGE_TTS_ENABLED", "true")
    monkeypatch.setenv("EDGE_TTS_VOICE", "")
    assert edge_tts_provider.resolve_voice("", "hi") == edge_tts_provider.DEFAULT_VOICE_HI
    mod = MagicMock()
    async def fake_stream():
        yield {"type": "audio", "data": b"x" * 300}
    mod.Communicate.return_value.stream = fake_stream
    monkeypatch.setitem(__import__("sys").modules, "edge_tts", mod)
    out_box = []
    t = threading.Thread(target=lambda: out_box.append(edge_tts_provider.synth_line("hi", "v")))
    t.start()
    t.join()
    assert out_box == [b"x" * 300]

    # elevenlabs_tts: lookup failure doesn't poison cache for 600s, null counts safe, partial synth clears sub cache
    monkeypatch.setenv("ELEVENLABS_API_KEY", "ek")
    monkeypatch.setattr(elevenlabs_tts, "_CACHE", {"sub": (0.0, None), "voices": (0.0, None)})
    monkeypatch.setattr(elevenlabs_tts.requests, "get", MagicMock(side_effect=RuntimeError("temp")))
    assert elevenlabs_tts.subscription() is None
    ok_sub = MagicMock()
    ok_sub.json.return_value = {"character_limit": None, "character_count": None}
    monkeypatch.setattr(elevenlabs_tts.requests, "get", MagicMock(return_value=ok_sub))
    assert elevenlabs_tts.remaining() == 0

    monkeypatch.setattr(elevenlabs_tts, "remaining", lambda: 1000)
    monkeypatch.setattr(elevenlabs_tts, "resolve_voice", lambda n: "VID")
    monkeypatch.setattr(elevenlabs_tts, "synth_line", MagicMock(side_effect=[b"\x01\x00" * 100, RuntimeError("mid fail")]))
    monkeypatch.setattr(elevenlabs_tts._voice, "_ff", lambda *a: None)
    elevenlabs_tts._CACHE["sub"] = (9e12, {"tier": "free"})
    with pytest.raises(RuntimeError, match="mid fail"):
        elevenlabs_tts.synthesize(["a", "b"], "George", tmp_path / "el")
    assert elevenlabs_tts._CACHE["sub"] == (0.0, None)


# ---------------- pipeline, analytics, youtube, dashboard, failures, settings, mdrender ----------------
def test_pipeline_cartoon_archive_retry_release_hold_and_longform_el(monkeypatch, tmp_path):
    lib = tmp_path / "data" / "library"
    # archive writes made_for_kids; retry_unuploaded honors targets and cartoon profile
    vid = tmp_path / "v.mp4"
    vid.write_bytes(b"v")
    arch = pipeline.archive({
        "job": {"topic": "Rabbit", "category": "moral", "format": "short", "language": "hi",
                "kind": "cartoon", "made_for_kids": True},
        "meta": {"title": "T", "description": "D", "hashtags": [], "language": "hi", "kind": "cartoon"},
        "video": str(vid), "created": "2026-12-08T09:00:00", "targets": ["youtube"], "done": {},
    })
    assert json.loads((arch / "meta.json").read_text(encoding="utf-8"))["made_for_kids"] is True

    # --no-upload / instagram-only video in library is skipped by retry_unuploaded
    ig_only = lib / "ig-only"
    ig_only.mkdir(parents=True)
    (ig_only / "short.mp4").write_bytes(b"v")
    (ig_only / "meta.json").write_text(json.dumps({
        "kind": "cartoon", "targets": ["instagram"], "uploaded": {}, "title": "IG"
    }), encoding="utf-8")

    yt_calls = []
    class YT:
        def configured(self, profile=""): return True
        def upload(self, v, m, **opts):
            yt_calls.append(opts)
            return "YT_CARTOON"
        def metrics(self, vid, since, profile=""):
            return {"views": 5}

    monkeypatch.setitem(pipeline.UPLOADERS, "youtube", YT())
    res = pipeline.retry_unuploaded("cartoon")
    assert list(res.values()) == ["YT_CARTOON"] and yt_calls[0]["made_for_kids"] is True

    # release deduplicates existing destination & clears pending
    held_dir = lib / "held" / "h1"
    held_dir.mkdir(parents=True)
    (held_dir / "short.mp4").write_bytes(b"v")
    (held_dir / "meta.json").write_text(json.dumps({
        "format": "short", "targets": ["youtube"],
        "metadata": {"title": "T", "description": "D", "hashtags": []},
        "job": {"topic": "T", "category": "a", "kind": "main", "made_for_kids": False},
    }), encoding="utf-8")
    (lib / "h1").mkdir()
    rel = pipeline.release("h1")
    assert Path(rel["folder"]).name == "h1-2" and State(pipeline.state_path("main")).data["pending"] is None

    # _hold deduplicates same-minute collisions
    monkeypatch.setattr(pipeline.time, "strftime", lambda fmt: "2026-12-08T09:00:00")
    st = State(pipeline.state_path("main"))
    r1 = pipeline._hold(st, Job(category="a", topic="हिंदी"), ["reason"], vid, None)
    r2 = pipeline._hold(st, Job(category="a", topic="हिंदी"), ["reason"], vid, None)
    assert Path(r1["archive"]).name != Path(r2["archive"]).name

    # longform Hindi with tts/elevenlabs dir gets attribution in _produce
    lf_dir = tmp_path / "runs" / "long-1"
    (lf_dir / "tts" / "elevenlabs").mkdir(parents=True)
    lvid = lf_dir / "long.mp4"
    lvid.write_bytes(b"v")
    monkeypatch.setattr(longform, "generate_long", lambda j, r: longform.LongResult(
        lvid, lvid, lvid, md.Metadata("Title", "Desc", ["a"]), [], 60.0, None))
    monkeypatch.setattr(pipeline.safety, "vet_metadata", lambda m, *a, **k: m)
    monkeypatch.setattr(pipeline.elevenlabs_tts, "attribution_needed", lambda: True)
    _, meta_out, *_ = pipeline._produce(Job(category="a", topic="T", format="long", language="hi"), tmp_path / "runs")
    assert "elevenlabs.io" in meta_out.title

    # collect_metrics collects cartoon channel when configured
    monkeypatch.setattr(pipeline.youtube, "configured", lambda p="": p == "cartoon")
    monkeypatch.setattr(pipeline.analytics, "collect", lambda s: 2 if s.path.name == "state_cartoon.json" else 1)
    assert pipeline.collect_metrics() == 3


def test_analytics_youtube_scopes_dashboard_failures_secure_settings_mdrender(monkeypatch, tmp_path):
    # analytics: invalid collected timestamp tolerated + failed metrics does not stamp collected
    st = State(tmp_path / "state_cartoon.json")
    created = (datetime.now() - timedelta(hours=60)).strftime(analytics.FMT)
    st.data["history"] = [{"created": created, "collected": "bad-date", "done": {"youtube": "V1"}, "duration": 30}]
    with monkeypatch.context() as mp:
        mp.setattr(analytics.youtube, "configured", lambda p="": True)
        mp.setattr(analytics.instagram, "configured", lambda profile="": False)
        mp.setattr(analytics.youtube, "metrics", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("api down")))
        assert analytics.collect(st) == 1
        assert st.data["history"][0].get("collected") == "bad-date"

    # youtube dynamic scopes() and profile metrics()
    monkeypatch.setenv("YOUTUBE_CAPTIONS", "true")
    assert youtube.CAPTION_SCOPE in youtube.scopes()
    monkeypatch.setenv("CARTOON_YOUTUBE_CLIENT_ID", "cid")
    monkeypatch.setenv("CARTOON_YOUTUBE_CLIENT_SECRET", "cs")
    monkeypatch.setenv("CARTOON_YOUTUBE_REFRESH_TOKEN", "rt")
    svc = MagicMock()
    svc.reports.return_value.query.return_value.execute.return_value = {"rows": [[10, 8, 20, 50, 1, 2, 0, 1]]}
    monkeypatch.setattr(youtube, "build", lambda *a, **k: svc)
    assert youtube.metrics("V1", datetime.now().date(), profile="cartoon")["views"] == 10

    # failures path traversal blocked & same-second collision avoided
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    secret_json = tmp_path / "data" / "state.json"
    secret_json.parent.mkdir(parents=True, exist_ok=True)
    secret_json.write_text('{"secret": 1}', encoding="utf-8")
    assert failures.get_failure("../state.json") is None
    f1 = failures.record_failure("err", RuntimeError("a"), topic="same")
    f2 = failures.record_failure("err", RuntimeError("b"), topic="same")
    assert f1 != f2 and f1.exists() and f2.exists()

    # dashboard invalid pipeline, busy retry-uploads, and XSS escape on kind
    srv = dashboard.start("127.0.0.1", 0)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert requests.post(base + "/api/retry-uploads", json={"pipeline": "../bad"}, timeout=5).status_code == 400
        assert requests.post(base + "/api/trigger", json={"pipeline": 123}, timeout=5).status_code == 400
        monkeypatch.setattr(dashboard.status, "read", lambda: {"stage": "generating"})
        assert requests.post(base + "/api/retry-uploads", json={"pipeline": "main"}, timeout=5).status_code == 409
    finally:
        srv.shutdown()

    # secure strips cartoon/provider secrets
    monkeypatch.setenv("CARTOON_YOUTUBE_REFRESH_TOKEN", "secret-rt")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "secret-el")
    env_child = secure.child_env()
    assert "CARTOON_YOUTUBE_REFRESH_TOKEN" not in env_child and "ELEVENLABS_API_KEY" not in env_child

    # settings validates CARTOON_SCHEDULE_CRON & NaN/inf
    with pytest.raises(ValueError, match="finite"):
        settings.validate("NEREO_DAILY_BUDGET_USD", "nan")
    with pytest.raises(ValueError, match="finite"):
        settings.validate("NEREO_DAILY_BUDGET_USD", "inf")
    with pytest.raises(ValueError, match="invalid cron"):
        settings.validate("CARTOON_SCHEDULE_CRON", "bad cron")

    # dashboard page_overview escapes e["kind"]
    d = dashboard.collect()
    d["perf"]["errors"] = [{"kind": "<script>alert(1)</script>", "error": "boom"}]
    html_out = dashboard.page_overview(d)
    assert "<script>alert(1)</script>" not in html_out and "&lt;script&gt;alert(1)&lt;/script&gt;" in html_out

    # mdrender NUL bytes don't collide
    assert mdrender.inline("\x000\x00 `ok`") == "0 <code>ok</code>"


def test_longform_generate_long_vets_prompts_thumb_and_writes_post_vet_script_json(monkeypatch, tmp_path):
    sc = lf_script.Script(
        ["T"], "अषोक थंब", "p", [], "m",
        [lf_script.Section("cold_open", "O", [lf_script.Line("अषोक वन", "", "prompt 1")])],
    )
    monkeypatch.setattr(longform.research, "gather", lambda job: MagicMock(text="s"))
    monkeypatch.setattr(longform.script_mod, "write_script", lambda job, src: sc)
    monkeypatch.setattr(longform.safety, "vet", lambda texts, *a, **k: [t.replace("अषोक", "अशोक") for t in texts])
    monkeypatch.setattr(longform.voice, "synthesize", lambda texts, v, d, **kw: [d / "0.wav"])
    monkeypatch.setattr(longform, "make_visuals", lambda *a: {})
    monkeypatch.setattr(longform.render, "render", lambda *a, **k: MagicMock(
        video=tmp_path / "long.mp4", srt=tmp_path / "c.srt", chapters=[(0.0, "Intro")], duration=5.0, thumb_frame=None))
    monkeypatch.setattr(longform.cards, "thumbnail", lambda out, text, frame: out)
    monkeypatch.setattr(longform, "build_metadata", lambda *a: md.Metadata("T", "D", []))
    monkeypatch.setattr(longform, "derive_shorts", lambda *a: [])
    res = longform.generate_long(Job(category="c", topic="T"), tmp_path)
    saved = json.loads(next(tmp_path.glob("long-*/script.json")).read_text(encoding="utf-8"))
    assert saved["sections"][0]["lines"][0]["text"] == "अशोक वन"
    assert saved["thumbnail_text"] == "अशोक थंब" and res.script.thumbnail_text == "अशोक थंब"


def test_pipeline_no_upload_preserves_pending_and_resume_without_runs_dir(monkeypatch, tmp_path):
    (tmp_path / "t.yaml").write_text("categories:\n  a:\n    topics: [T1, T2]\n", encoding="utf-8")
    vid = tmp_path / "v.mp4"
    vid.write_bytes(b"v")
    st = State(pipeline.state_path("main"))
    st.data["pending"] = {
        "job": {"topic": "Pending", "category": "a", "format": "short", "kind": "main", "made_for_kids": False},
        "video": str(vid), "meta": {"title": "P", "description": "D", "hashtags": []},
        "targets": ["youtube"], "opts": {"youtube": {}}, "done": {}, "created": "2026-12-08T08:00:00",
        "style": {}, "hook": "", "duration": 10.0, "variants": [], "queue_after": [],
    }
    st.save()
    monkeypatch.setenv("ALLOW_NO_FOOTAGE", "true")
    monkeypatch.setattr(generate, "generate_video", lambda job, runs: generate.Result(
        vid, {"scenes": [{"script_line": "x"}]}, runs))
    monkeypatch.setattr(pipeline.safety, "vet_metadata", lambda m, *a, **k: m)
    pipeline.run_once(str(tmp_path / "t.yaml"), topic="NoUpload", upload=False)
    assert State(pipeline.state_path("main")).data["pending"]["job"]["topic"] == "Pending"

    # Now resume pending even when DATA_DIR/runs does not exist
    import shutil
    shutil.rmtree(tmp_path / "data" / "runs", ignore_errors=True)
    class YT:
        def configured(self, profile=""): return True
        def upload(self, v, m, **kw): return "VID_RESUMED"
    monkeypatch.setitem(pipeline.UPLOADERS, "youtube", YT())
    out = pipeline.run_once(str(tmp_path / "t.yaml"), upload=True)
    assert out["done"]["youtube"] == "VID_RESUMED" and State(pipeline.state_path("main")).data["pending"] is None


def test_pipeline_retires_pending_on_auth_error_or_max_retries_and_safety_false_positives(monkeypatch, tmp_path):
    (tmp_path / "t.yaml").write_text("categories:\n  a:\n    topics: [T1, T2, T3]\n", encoding="utf-8")
    vid = tmp_path / "v.mp4"
    vid.write_bytes(b"v")
    monkeypatch.setenv("ALLOW_NO_FOOTAGE", "true")
    monkeypatch.setattr(generate, "generate_video", lambda job, runs: generate.Result(
        vid, {"scenes": [{"script_line": "x"}]}, runs))
    monkeypatch.setattr(pipeline.safety, "vet_metadata", lambda m, *a, **k: m)

    # Auth error (invalid_grant) retires pending so next run generates a fresh video
    class RefreshError(Exception):
        pass

    class AuthFailYT:
        def configured(self, profile=""): return True
        def upload(self, v, m, **kw): raise RefreshError("invalid_grant: Token has been expired or revoked.")

    monkeypatch.setitem(pipeline.UPLOADERS, "youtube", AuthFailYT())
    with pytest.raises(RuntimeError, match="archived for retry-uploads"):
        pipeline.run_once(str(tmp_path / "t.yaml"))
    st = State(pipeline.state_path("main"))
    assert st.data["pending"] is None and len(st.data["history"]) == 1
    assert st.data["history"][0]["done"]["youtube"] == "FAILED:auth-expired"

    # retry_unuploaded stops early on auth error instead of spamming every folder
    lib = tmp_path / "data" / "library"
    for name in ("a1", "a2"):
        d = lib / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "short.mp4").write_bytes(b"v")
        (d / "meta.json").write_text(json.dumps({"kind": "main", "title": name, "uploaded": {}}), encoding="utf-8")
    calls = []
    class CountAuthFailYT:
        def configured(self, profile=""): return True
        def upload(self, v, m, **kw):
            calls.append(m.title)
            raise RefreshError("invalid_grant")
    monkeypatch.setitem(pipeline.UPLOADERS, "youtube", CountAuthFailYT())
    assert pipeline.retry_unuploaded("main") == {} and len(calls) == 1

    # Transient errors retire after MAX_PENDING_UPLOAD_RETRIES
    monkeypatch.setenv("MAX_PENDING_UPLOAD_RETRIES", "2")
    class TransientFailYT:
        def configured(self, profile=""): return True
        def upload(self, v, m, **kw): raise RuntimeError("503 unavailable")
    monkeypatch.setitem(pipeline.UPLOADERS, "youtube", TransientFailYT())
    with pytest.raises(RuntimeError, match="will be retried"):
        pipeline.run_once(str(tmp_path / "t.yaml"))
    assert State(pipeline.state_path("main")).data["pending"] is not None
    with pytest.raises(RuntimeError, match="archived for retry-uploads"):
        pipeline.run_once(str(tmp_path / "t.yaml"))
    assert State(pipeline.state_path("main")).data["pending"] is None

    # Safety fixes: Hindi "चुनाव" (choice) not political; "Acceptable." ignored; proofread runs before review
    assert safety.scan(["सही चुनाव करना जरूरी है"]) == []
    monkeypatch.setattr(safety.md, "chat", lambda *a, **k: json.dumps({"issues": [
        {"index": 1, "problem": "Acceptable."},
        {"index": 2, "problem": "अशोक (correct Devanagari spelling used here)"},
    ]}))
    assert safety._llm_review(["line1", "line2"], "T", "hi") == []
    monkeypatch.setenv("SAFETY_REVIEW", "true")
    seen_review = []
    monkeypatch.setattr(safety, "review", lambda texts, *a, **k: seen_review.extend(texts) or safety.Report([]))
    out = safety.vet(["इन्द्र और भीमा वानपर्व में"], "T", "hi")
    assert seen_review == ["इंद्र और भीम वन पर्व में"] and out == ["इंद्र और भीम वन पर्व में"]

    # cli.cmd_auth supports --profile main and --code without profile
    import argparse
    monkeypatch.setattr(cli.youtube, "auth_url", lambda p: f"https://auth/{p or 'main'}")
    monkeypatch.setattr(cli.youtube, "exchange_code", lambda p, c: f"tok-{p or 'main'}")
    cli.cmd_auth(argparse.Namespace(profile="main", code=None))
    cli.cmd_auth(argparse.Namespace(profile=None, code="4/0code"))

    # secure.atomic_write retries transient PermissionError and cleans up tmp on permanent failure
    target = tmp_path / "atomic.json"
    calls_rep = []
    real_replace = __import__("os").replace

    def flaky_replace(src, dst):
        calls_rep.append(src)
        if len(calls_rep) < 3:
            raise PermissionError("WinError 5")
        return real_replace(src, dst)

    monkeypatch.setattr(secure.time, "sleep", lambda s: None)
    monkeypatch.setattr(secure.os, "replace", flaky_replace)
    secure.atomic_write(target, '{"ok": true}')
    assert target.read_text(encoding="utf-8") == '{"ok": true}' and len(calls_rep) == 3

    monkeypatch.setattr(secure.os, "replace", MagicMock(side_effect=PermissionError("locked")))
    with pytest.raises(PermissionError):
        secure.atomic_write(target, "{}")
    assert not list(tmp_path.glob("*.tmp"))

    # cmd_run prints clear message when held before video rendering (archive=None)
    monkeypatch.setattr(cli.pipeline, "run_once", lambda *a, **k: {"held": ["script issue"], "archive": None})
    cli.cmd_run(argparse.Namespace(
        category=None, topic=None, visuals=None, platform=None, archetype=None, pacing=None, voice=None,
        no_music=False, upload=None, direction=None, format=None, language=None, no_upload=False,
        pipeline="main", until_exhausted=False,
    ))


def test_youtube_quota_exceeded_stops_pipeline(monkeypatch, tmp_path):
    (tmp_path / "qt.yaml").write_text("categories:\n  a:\n    topics: [Q1, Q2]\n", encoding="utf-8")
    monkeypatch.setenv("ALLOW_NO_FOOTAGE", "true")
    vid_q = tmp_path / "vq.mp4"
    vid_q.write_bytes(b"v")
    monkeypatch.setattr(generate, "generate_video", lambda job, runs: generate.Result(
        vid_q, {"scenes": [{"script_line": "x"}]}, runs))
    monkeypatch.setattr(pipeline.safety, "vet_metadata", lambda m, *a, **k: m)
    monkeypatch.setattr(pipeline.videocheck, "verify", lambda *a, **k: None)

    class QuotaYT:
        def configured(self, profile=""): return True
        def upload(self, v, m, **kw): raise ProviderExhausted("youtube", "quotaExceeded")

    monkeypatch.setitem(pipeline.UPLOADERS, "youtube", QuotaYT())
    with pytest.raises(ProviderExhausted, match="quotaExceeded"):
        pipeline.run_once(str(tmp_path / "qt.yaml"))
    assert not pipeline.has_quota("main")
    assert pipeline.retry_unuploaded("main") == {}
