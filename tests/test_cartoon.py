"""The separate children's cartoon pipeline: topics, kids-safe script/review/metadata, own YouTube channel and state."""
import argparse
import dataclasses
import json
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse

import pytest

from videogen import characters, cli, dashboard, disclaimer, generate, metadata, pipeline, safety, settings
from videogen import nativeshort as ns
from videogen.genvis import ProviderExhausted
from videogen.longform.script import MOODS, Line
from videogen.metadata import Metadata
from videogen.topics import Job, State, build_job, load_topics
from videogen.uploaders import youtube

CARTOONS = Path(__file__).resolve().parent.parent / "config" / "cartoons.yaml"


def cartoon_job(lang="hi", **kw):
    return Job(category="moral_stories", topic="The lion and the mouse", context="ctx", kind="cartoon", made_for_kids=True,
               language=lang, languages=[lang], image_style="cute", **kw)


# ---------------- topics ----------------
def test_cartoon_topics_file_is_valid_and_every_story_is_grounded():
    cfg = load_topics(CARTOONS)
    assert set(cfg["categories"]) == {"moral_stories", "mythology_kids"}
    for name, cat in cfg["categories"].items():
        assert len(cat["topics"]) >= 12
        for entry in cat["topics"]:
            assert len(entry["context"]) > 100
            job = build_job(cfg, name, entry)
            assert (job.kind, job.made_for_kids, job.language, job.languages) == ("cartoon", True, "hi", ["hi", "en"])
            expected_upload = ["youtube"] if job.format == "long" else ["youtube", "instagram"]
            assert job.upload == expected_upload and job.format in ("short", "long") and "cartoon" in job.image_style


def test_job_kind_validation_and_cartoon_instagram_routing():
    with pytest.raises(ValueError, match="kind must be"):
        Job(category="c", topic="t", kind="movie").validate()
    # Cartoons support both short and long formats; long-form stays YouTube-only
    job_long = Job(category="c", topic="t", kind="cartoon", format="long", language="en", languages=["en"])
    job_long.validate()
    assert job_long.format == "long" and job_long.kind == "cartoon"
    cfg = {"categories": {"a": {"topics": ["X"], "kind": "cartoon", "upload": ["youtube", "instagram"]}}}
    job = build_job(cfg, "a", "X")
    assert job.kind == "cartoon" and job.upload == ["youtube", "instagram"] and job.made_for_kids is False
    assert build_job({**cfg, "categories": {"a": {"topics": ["X"], "kind": "cartoon", "format": "long", "upload": ["youtube", "instagram"]}}}, "a", "X").upload == ["youtube"]
    assert build_job({**cfg, "categories": {"a": {"topics": ["X"], "kind": "cartoon", "language": "en", "languages": ["en"], "upload": ["youtube", "instagram"]}}}, "a", "X").upload == ["youtube"]
    assert build_job({"categories": {"a": {"topics": ["X"]}}}, "a", "X").kind == "main"


# ---------------- characters, disclaimer, metadata ----------------
def test_enrich_prompt_uses_the_cartoon_rules():
    out = characters.enrich_prompt("Krishna plays the flute", cartoon=True)
    assert characters.CARTOON_RULES in out and characters.RESPECT not in out and "dark blue skin" in out
    assert characters.RESPECT in characters.enrich_prompt("Krishna plays the flute")
    tiny = characters.enrich_prompt("Krishna plays the flute", cartoon=True, max_chars=400)
    assert tiny.endswith(characters.CARTOON_RULES + ".") and "dark blue skin" not in tiny


def test_kids_disclaimer(monkeypatch):
    monkeypatch.setenv("DISCLAIMER", "true")
    assert "made for children" in disclaimer.text("en", kids=True) and disclaimer.text("en", kids=True) != disclaimer.text("en")
    assert "बच्चों" in disclaimer.text("hi", short=True, kids=True) and "बच्चों" in disclaimer.text("hi", kids=True)


def test_cartoon_metadata(monkeypatch):
    monkeypatch.setenv("DISCLAIMER", "true")
    job = cartoon_job("en")
    fb = metadata.fallback_metadata(job, {"scenes": [{"script_line": "Once upon a time"}]})
    assert fb.kind == "cartoon"
    assert "Pexels" not in fb.youtube_description() and "made for children" in fb.youtube_description()
    assert "AI-generated cartoon" in fb.instagram_caption()
    assert "Pexels" in Metadata("t", "d").youtube_description()
    seen = []
    monkeypatch.setattr(metadata, "_endpoint", lambda: True)
    monkeypatch.setattr(metadata, "chat", lambda prompt, **k: seen.append(prompt) or json.dumps(
        {"title": "A kind mouse", "description": "A moral story.", "hashtags": ["kids"], "ig_hook": "h"}))
    meta = metadata.generate_metadata(job, {"scenes": [{"script_line": "x"}]})
    assert meta.kind == "cartoon" and "cartoon for young children" in seen[0]
    metadata.generate_metadata(dataclasses.replace(job, kind="main"), {"scenes": [{"script_line": "x"}]})
    assert "cartoon for young children" not in seen[1]


# ---------------- child-safety review ----------------
def test_kids_rules_flag_adult_words_only_for_children(monkeypatch):
    assert safety.scan(["the lion would kill the deer"]) == []
    issues = safety.scan(["the lion would kill the deer", "खून बह गया"], kids=True)
    assert [i.problem for i in issues] == ["not suitable for young children"] * 2 and not any(i.hard for i in issues)


def test_kids_review_and_rewrite_use_the_children_prompts(monkeypatch):
    monkeypatch.setenv("SAFETY_REVIEW", "true")
    prompts = []

    def chat(prompt, **k):
        prompts.append(prompt)
        return "he gently shooed the bug away" if prompt.startswith("Rewrite") else '{"issues": []}'
    monkeypatch.setattr(safety.md, "chat", chat)
    assert safety.vet(["the lion would kill the bug"], "t", "en", kids=True) == ["he gently shooed the bug away"]
    assert sum("aged 3-9" in p for p in prompts) == len(prompts) >= 3
    meta = Metadata("A kind story", "d")
    assert safety.vet_metadata(meta, "t", "en", kids=True) is meta
    prompts.clear()
    safety.review(["x"], "t", "en")
    assert "devotional" in prompts[0] and "aged 3-9" not in prompts[0]


# ---------------- script, narration, illustrations ----------------
def script_reply(n=8):
    return json.dumps({"music_mood": MOODS[0], "lines": [{"text": f"line {i}", "image_prompt": f"p{i}"} for i in range(n)]})


def test_cartoon_script_uses_the_children_prompt(monkeypatch):
    seen = []
    monkeypatch.setattr(ns.md, "chat", lambda prompt, **k: seen.append(prompt) or script_reply())
    lines, mood = ns.write_script(cartoon_job("en"), SimpleNamespace(text="the story outline"))
    assert len(lines) == 8 and mood == MOODS[0]
    assert "children aged 3-9" in seen[0] and "the story outline" in seen[0] and "Hindu epics" not in seen[0] and "Cast reference" not in seen[0]
    ns.write_script(cartoon_job("hi", ), SimpleNamespace(text=""))
    assert "rely on the well-known telling" in seen[1] and "Hindi" in seen[1]
    job = dataclasses.replace(cartoon_job("en"), topic="Little Krishna lifts the Govardhan hill")
    ns.write_script(job, SimpleNamespace(text="x"))
    assert "Cast reference" in seen[2]


def test_cartoon_hindi_narration_prefers_gemini_with_a_kids_voice(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(ns.gemini_tts, "configured", lambda: True)
    monkeypatch.setattr(ns.gemini_tts, "synthesize", lambda texts, voice, out, style=None: calls.append((voice, style)) or ["g.wav"])
    monkeypatch.setattr(ns.elevenlabs_tts, "configured", lambda: True)
    monkeypatch.setattr(ns.elevenlabs_tts, "synthesize", lambda *a: ["e.wav"])
    assert ns._tts("hi", ["x"], "af_heart", tmp_path, kids=True) == (["g.wav"], "gemini")
    assert calls[0][0] == "Leda" and calls[0][1] == ""
    monkeypatch.setenv("CARTOON_GEMINI_VOICE", "Puck")
    ns._tts("hi", ["x"], "af_heart", tmp_path, kids=True)
    assert calls[1][0] == "Puck"
    assert ns._tts("hi", ["x"], "af_heart", tmp_path) == (["e.wav"], "elevenlabs")          # grown-up channel keeps ElevenLabs first


def test_cartoon_illustrations_are_required(monkeypatch, tmp_path):
    lines = [Line("a", "", "p1"), Line("b", "", "p2"), Line("c", "", "p3")]
    prompts = []
    monkeypatch.setattr(ns.chain, "verified_images", lambda p, texts, w, h, d: prompts.append(p) or [None, None, None])
    with pytest.raises(ProviderExhausted, match="only 0 of 3"):
        ns._images(cartoon_job(), lines, tmp_path)
    assert characters.CARTOON_RULES in prompts[0][0] and characters.RESPECT not in prompts[0][0]
    monkeypatch.setattr(ns.chain, "verified_images", lambda *a: [tmp_path / "1.png", None, tmp_path / "3.png"])
    assert ns._images(cartoon_job(), lines, tmp_path) == [tmp_path / "1.png", tmp_path / "1.png", tmp_path / "3.png"]


def test_cartoon_generate_vets_and_voices_for_children(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(ns.status, "set_stage", lambda s, **k: None)
    monkeypatch.setattr(ns.research, "gather", lambda job: MagicMock(text="src"))
    monkeypatch.setattr(ns, "write_script", lambda job, src: ([Line("एक", "", "p1")], "mood"))
    monkeypatch.setattr(ns.factcheck, "check", lambda *a: {})
    monkeypatch.setattr(ns.safety, "vet", lambda texts, topic, lang, label, **k: seen.update(vet=k) or texts)
    monkeypatch.setattr(ns, "_tts", lambda lang, texts, voice, d, **k: seen.update(tts=k) or ([tmp_path / "a.wav"], "gemini"))
    monkeypatch.setattr(ns, "_images", lambda job, lines, d, **k: [tmp_path / "i.png"])
    monkeypatch.setattr(ns.cards, "short_thumbnail", lambda *a, **k: None)
    monkeypatch.setattr(ns, "render_video", lambda *a, **k: (tmp_path / "short.mp4", tmp_path / "v.wav", 4.0))
    monkeypatch.setattr(ns.postprocess, "finalize", lambda v, a: (v, []))
    ns.generate(cartoon_job(), tmp_path)
    assert seen == {"vet": {"kids": True}, "tts": {"kids": True}}


def test_cartoons_use_the_native_renderer_even_in_english(monkeypatch, tmp_path):
    monkeypatch.setattr(ns, "generate", lambda job, root: "native")
    assert generate.generate_video(cartoon_job("en"), tmp_path) == "native"


# ---------------- own YouTube channel ----------------
def test_cartoon_channel_credentials(monkeypatch):
    for k in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN"):
        monkeypatch.delenv(f"YOUTUBE_{k}", raising=False)
        monkeypatch.setenv(f"CARTOON_YOUTUBE_{k}", k.lower())
    assert youtube._key("CLIENT_ID", "cartoon") == "CARTOON_YOUTUBE_CLIENT_ID" and youtube._key("CLIENT_ID") == "YOUTUBE_CLIENT_ID"
    assert youtube.configured("cartoon") and not youtube.configured()
    creds = youtube._creds("cartoon")
    assert (creds.refresh_token, creds.client_id, creds.client_secret) == ("refresh_token", "client_id", "client_secret")
    svc = MagicMock()
    svc.channels().list().execute.return_value = {"items": [{"snippet": {"title": "Kids Channel"}}]}
    monkeypatch.setattr(youtube, "_service", lambda profile="": svc)
    assert youtube.check("cartoon") == "Kids Channel"


def test_cartoon_upload_is_made_for_kids_on_the_cartoon_channel(monkeypatch, tmp_path):
    svc, used = MagicMock(), []
    svc.videos().insert.return_value.next_chunk.side_effect = [(None, {"id": "VID"})] * 2
    monkeypatch.setattr(youtube, "_service", lambda profile="": used.append(profile) or svc)
    monkeypatch.setattr(youtube, "MediaFileUpload", MagicMock())
    assert youtube.upload(tmp_path / "v.mp4", Metadata("T", "D"), profile="cartoon", made_for_kids=True) == "VID"
    body = svc.videos().insert.call_args.kwargs["body"]
    assert body["status"]["selfDeclaredMadeForKids"] is True and body["snippet"]["categoryId"] == "1" and used == ["cartoon"]
    monkeypatch.setenv("CARTOON_YOUTUBE_CATEGORY_ID", "27")
    youtube.upload(tmp_path / "v.mp4", Metadata("T", "D"), profile="cartoon", made_for_kids=True)
    assert svc.videos().insert.call_args.kwargs["body"]["snippet"]["categoryId"] == "27"


def test_cartoon_channel_oauth_helpers(monkeypatch):
    monkeypatch.setenv("CARTOON_YOUTUBE_CLIENT_ID", "cid")
    monkeypatch.setenv("CARTOON_YOUTUBE_CLIENT_SECRET", "sec")
    q = parse_qs(urlparse(youtube.auth_url("cartoon")).query)
    assert q["client_id"] == ["cid"] and q["redirect_uri"] == ["http://localhost"] and q["access_type"] == ["offline"]
    assert "youtube.upload" in q["scope"][0] and q["prompt"] == ["consent"]
    post = MagicMock(return_value=MagicMock(ok=True, status_code=200, json=lambda: {"refresh_token": "RT"}))
    monkeypatch.setattr(youtube.requests, "post", post)
    assert youtube.exchange_code("cartoon", "http://localhost/?code=4%2F0AbC&scope=x") == "RT"
    sent = post.call_args.kwargs["data"]
    assert sent["code"] == "4/0AbC" and sent["client_id"] == "cid" and sent["client_secret"] == "sec" and sent["redirect_uri"] == "http://localhost"
    assert youtube.exchange_code("cartoon", " 4/0Raw ") == "RT" and post.call_args.kwargs["data"]["code"] == "4/0Raw"
    post.return_value = MagicMock(ok=False, status_code=400, text="invalid_grant")
    with pytest.raises(RuntimeError, match="refresh token"):
        youtube.exchange_code("cartoon", "x")
    post.return_value = MagicMock(ok=True, status_code=200, json=lambda: {"access_token": "a"})
    with pytest.raises(RuntimeError, match="refresh token"):
        youtube.exchange_code("cartoon", "x")


# ---------------- pipeline: own state, channel, schedule ----------------
CARTOON_YAML = """
defaults: {kind: cartoon, visuals: ai, made_for_kids: true, languages: [hi, en], upload: [youtube, instagram]}
categories:
  moral_stories: {topics: [{topic: "The lion and the mouse", context: "x"}]}
"""


def test_state_path_and_channel_opts(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    assert pipeline.state_path() == tmp_path / "state.json" and pipeline.state_path("cartoon") == tmp_path / "state_cartoon.json"
    assert pipeline.channel_opts({"kind": "main"}) == pipeline.channel_opts({}) == pipeline.channel_opts(Job(category="c", topic="t")) == {}
    want = {"profile": "cartoon", "made_for_kids": True}
    assert pipeline.channel_opts({"kind": "cartoon", "made_for_kids": True}) == want == pipeline.channel_opts(cartoon_job())
    assert pipeline.channel_opts({"kind": "cartoon"}) == {"profile": "cartoon", "made_for_kids": False}


def test_cartoon_run_has_its_own_state_channel_and_kids_flag(tmp_path, monkeypatch):
    (tmp_path / "c.yaml").write_text(CARTOON_YAML)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    seen = {"configured": []}

    class Channel:
        def configured(self, profile=""):
            seen["configured"].append(profile)
            return True

        def upload(self, video, meta, **kw):
            seen.update(kw=kw, meta=meta)
            return "VID"

    def fake_generate(job, runs):
        v = runs / "r" / "final.mp4"
        v.parent.mkdir(parents=True)
        v.write_bytes(b"v")
        return generate.Result(video=v, score={"scenes": [{"script_line": "hi"}]}, run_dir=v.parent)

    monkeypatch.setitem(pipeline.UPLOADERS, "youtube", Channel())
    ig_seen = []

    class IgChannel:
        def configured(self, profile=""):
            ig_seen.append(("cfg", profile))
            return True

        def upload(self, video, meta, **kw):
            ig_seen.append(("up", kw.get("profile")))
            return "IG1"

    monkeypatch.setitem(pipeline.UPLOADERS, "instagram", IgChannel())
    monkeypatch.setattr(generate, "generate_video", fake_generate)
    monkeypatch.setattr(pipeline.metadata, "generate_metadata", lambda job, score: pipeline.metadata.fallback_metadata(job, score))
    res = pipeline.run_once(str(tmp_path / "c.yaml"), profile="cartoon")
    assert res["done"] == {"youtube": "VID", "instagram": "IG1"}
    assert ig_seen == [("cfg", "cartoon"), ("up", "cartoon")]
    assert seen["kw"]["profile"] == "cartoon" and seen["kw"]["made_for_kids"] is True and seen["configured"] == ["cartoon"]
    assert seen["meta"].kind == "cartoon"
    data = tmp_path / "data"
    assert (data / "state_cartoon.json").exists() and not (data / "state.json").exists()
    assert json.loads(next((data / "library").glob("*/meta.json")).read_text(encoding="utf-8"))["kind"] == "cartoon"
    assert pipeline.sameday_pending("cartoon") and not pipeline.sameday_pending()      # the English version follows today


def test_cartoon_schedule_defaults_to_every_two_days(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    assert pipeline.due(profile="cartoon")
    st = State(tmp_path / "state_cartoon.json")
    st.add_history({"created": "2026-12-02T10:00:00"})
    st.save()
    assert pipeline.due(date(2026, 12, 3), profile="cartoon")                           # daily by default
    monkeypatch.setenv("CARTOON_RUN_EVERY_DAYS", "2")
    assert not pipeline.due(date(2026, 12, 3), profile="cartoon") and pipeline.due(date(2026, 12, 4), profile="cartoon")


def test_releasing_a_held_cartoon_uses_the_cartoon_channel_and_state(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    job = cartoon_job("hi", upload=["youtube"])
    folder = tmp_path / "library" / "held" / "f1"
    folder.mkdir(parents=True)
    (folder / "short.mp4").write_bytes(b"v")
    (folder / "meta.json").write_text(json.dumps({
        "topic": "T", "format": "short", "targets": ["youtube"], "held": ["x"],
        "metadata": dataclasses.asdict(Metadata("T", "D", kind="cartoon", language="hi")), "job": dataclasses.asdict(job)}))
    st = State(tmp_path / "state_cartoon.json")
    st.data["held"] = [{"folder": str(folder)}]
    st.save()
    seen = {}

    class Channel:
        def configured(self, profile=""):
            return True

        def upload(self, video, meta, **kw):
            seen.update(kw)
            return "ID"

    monkeypatch.setitem(pipeline.UPLOADERS, "youtube", Channel())
    assert pipeline.release("f1")["done"] == {"youtube": "ID"}
    assert seen["profile"] == "cartoon" and seen["made_for_kids"] is True and seen["shorts"] is True
    assert State(tmp_path / "state_cartoon.json").data["held"] == []


# ---------------- cli ----------------
def test_cartoon_topics_file_resolution(tmp_path, monkeypatch):
    monkeypatch.setenv("CARTOON_TOPICS_FILE", "/x/cartoons.yaml")
    assert cli._topics_file("cartoon") == "/x/cartoons.yaml"
    monkeypatch.delenv("CARTOON_TOPICS_FILE")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "cartoons.yaml").write_text("categories: {}\n")
    assert cli._topics_file("cartoon") == str(tmp_path / "cartoons.yaml")
    (tmp_path / "cartoons.yaml").unlink()
    monkeypatch.setattr(cli.Path, "exists", lambda self: False)
    assert cli._topics_file("cartoon") == "/app/config/cartoons.yaml"


def test_run_with_retries_for_the_cartoon_channel(monkeypatch):
    runs = []
    monkeypatch.setattr(cli.pipeline, "due", lambda profile="main": profile == "cartoon")
    monkeypatch.setattr(cli.pipeline, "sameday_pending", lambda profile="main": len(runs) < 2)
    monkeypatch.setattr(cli.pipeline, "run_once", lambda f, profile="main": runs.append((Path(f).name, profile)))
    monkeypatch.setenv("CARTOON_TOPICS_FILE", "/x/cartoons.yaml")
    cli._run_with_retries("main")
    assert runs == []
    cli._run_with_retries("cartoon")
    assert runs == [("cartoons.yaml", "cartoon")] * 2


def test_cmd_run_and_list_for_the_cartoon_pipeline(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CARTOON_TOPICS_FILE", str(CARTOONS))
    got = {}
    monkeypatch.setattr(cli.pipeline, "run_once", lambda f, c, t, o, upload, profile="main": got.update(f=f, profile=profile) or
                        {"video": "v.mp4", "archive": "a", "done": {}})
    a = argparse.Namespace(category=None, topic=None, format=None, visuals=None, platform=None, archetype=None, pacing=None, voice=None,
                           no_music=False, direction=None, upload=None, no_upload=True, language=None, pipeline="cartoon")
    cli.cmd_run(a)
    assert got == {"f": str(CARTOONS), "profile": "cartoon"}
    cli.cmd_list(argparse.Namespace(pipeline="cartoon"))
    out = capsys.readouterr().out
    assert "[moral_stories] 14 topics, 0 used  <- next" in out and "[mythology_kids] 22 topics" in out and "next: moral_stories: The clever rabbit" in out


def test_cmd_auth_flows(monkeypatch, capsys):
    yt = MagicMock()
    yt.auth_url.return_value = "https://accounts.example/auth"
    yt.exchange_code.return_value = "RT123"
    monkeypatch.setattr(cli, "youtube", yt)
    cli.cmd_auth(argparse.Namespace(profile=None, code=None))
    assert yt.authorize.called
    cli.cmd_auth(argparse.Namespace(profile="cartoon", code=None))
    out = capsys.readouterr().out
    assert "https://accounts.example/auth" in out and "--profile cartoon --code" in out
    cli.cmd_auth(argparse.Namespace(profile="cartoon", code="http://localhost/?code=abc"))
    yt.exchange_code.assert_called_with("cartoon", "http://localhost/?code=abc")
    assert "CARTOON_YOUTUBE_REFRESH_TOKEN=RT123" in capsys.readouterr().out


def test_cmd_check_reports_the_cartoon_channel(monkeypatch, capsys):
    monkeypatch.setattr(cli, "youtube", MagicMock(configured=lambda profile="": True, check=lambda profile="": f"channel-{profile or 'main'}"))
    monkeypatch.setattr(cli, "instagram", MagicMock(configured=lambda profile="": False))
    with pytest.raises(SystemExit):
        cli.cmd_check(argparse.Namespace())
    out = capsys.readouterr().out
    assert "youtube: OK (channel-main)" in out and "youtube-cartoon: OK (channel-cartoon)" in out


def test_cartoon_job_is_scheduled_only_with_its_own_login(monkeypatch):
    from tests.test_cli import fake_scheduler

    sched = fake_scheduler(monkeypatch)
    monkeypatch.setenv("DASHBOARD_PORT", "off")
    monkeypatch.setattr(cli.youtube, "configured", lambda profile="": bool(profile))
    cli.cmd_serve(argparse.Namespace())
    cartoon = [c for c in sched.add_job.call_args_list if c.kwargs.get("id") == "cartoon"]
    assert len(cartoon) == 1 and cartoon[0].kwargs["args"] == ["cartoon"] and sched.add_job.call_count == 3
    sched.add_job.reset_mock()
    monkeypatch.setenv("CARTOON_ENABLED", "false")
    cli.cmd_serve(argparse.Namespace())
    assert sched.add_job.call_count == 2


@pytest.mark.parametrize("argv,fn", [(["list", "--pipeline", "cartoon"], "cmd_list"), (["run", "--pipeline", "cartoon", "--no-upload"], "cmd_run"),
                                     (["auth-youtube", "--profile", "cartoon", "--code", "x"], "cmd_auth")])
def test_main_accepts_the_cartoon_flags(monkeypatch, argv, fn):
    called = []
    monkeypatch.setattr(cli, fn, lambda a: called.append(a))
    monkeypatch.setattr(sys, "argv", ["videogen", *argv])
    cli.main()
    assert len(called) == 1 and getattr(called[0], "pipeline", getattr(called[0], "profile", None)) == "cartoon"


# ---------------- dashboard and settings ----------------
def test_dashboard_shows_the_cartoon_channel(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TOPICS_FILE", str(tmp_path / "topics.yaml"))
    for k in ("DASHBOARD_TOKEN", "LOG_FILE"):
        monkeypatch.delenv(k, raising=False)
    info = dashboard._cartoon_info()                                           # no cartoons.yaml next to topics.yaml, no history
    assert info["categories"] == [] and info["last"] is None and info["held"] == 0 and info["every_days"] == "1"
    monkeypatch.setenv("CARTOON_TOPICS_FILE", str(CARTOONS))
    st = State(tmp_path / "data" / "state_cartoon.json")
    st.mark_used("moral_stories", "The blue jackal")
    st.add_history({"created": "2026-12-04T15:00:00"})
    st.data["held"] = [{"folder": "x"}]
    st.save()
    info = dashboard._cartoon_info()
    assert info["categories"][0] == {"category": "moral_stories", "total": 14, "used": 1} and info["held"] == 1 and info["last"] == "2026-12-04T15:00:00"
    d = dashboard.collect()
    assert "YouTube cartoon channel" in d["credentials"] and d["cartoon"]["categories"]
    page = dashboard.page_providers(d)
    assert "Cartoon channel" in page and "not connected" in page and "moral_stories" in page and "1 of 14 stories told" in page
    for k in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN"):
        monkeypatch.setenv(f"CARTOON_YOUTUBE_{k}", "x")
    assert "connected" in dashboard.page_providers(dashboard.collect()) and "not connected" not in dashboard.page_providers(dashboard.collect())
    d.pop("cartoon")                                                           # data from an older version still renders
    assert "Cartoon channel" in dashboard.page_providers(d)


def test_cartoon_settings_are_editable():
    keys = {s.key for s in settings.SPEC}
    assert {"CARTOON_ENABLED", "CARTOON_SCHEDULE_CRON", "CARTOON_RUN_EVERY_DAYS", "RUN_UNTIL_EXHAUSTED", "MAX_VIDEOS_PER_DAY"} <= keys
