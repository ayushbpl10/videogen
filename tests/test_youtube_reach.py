import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from videogen import cli, metadata, pipeline, safety
from videogen.longform import build_metadata, script as lf_script
from videogen.longform.research import Sources
from videogen.metadata import Metadata
from videogen.topics import Job
from videogen.uploaders import youtube


def test_truncate_and_fit_utf8_helpers():
    assert metadata._truncate_text("short text", 20) == "short text"
    cut = metadata._truncate_text("one two three four five", 14)
    assert cut.endswith("...") and len(cut) <= 17 and "four" not in cut
    assert metadata._truncate_text("a" * 30, 10) == "a" * 10

    assert metadata._fit_utf8("hello", "") == "hello"
    # Multi-byte Hindi chars exceed byte limit while staying under char count
    hindi_body = "राम" * 600
    fitted = metadata._fit_utf8(hindi_body, "#Shorts #Ramayana", limit=500)
    assert len(fitted.encode("utf-8")) <= 500 and fitted.endswith("#Shorts #Ramayana")
    # Footer alone exceeds limit
    tiny = metadata._fit_utf8("body", "x" * 100, limit=10)
    assert len(tiny.encode("utf-8")) <= 10


def test_tag_and_keyword_parsers_and_cleaners():
    assert metadata._parse_tag_list("a, b c") == ["a", "b", "c"]
    assert metadata._parse_tag_list(["x", "", "y"]) == ["x", "y"]
    assert metadata._parse_tag_list(123) == []

    assert metadata._parse_keyword_list("foo bar, baz qux") == ["foo bar", "baz qux"]
    assert metadata._parse_keyword_list(["one two", " "]) == ["one two"]
    assert metadata._parse_keyword_list(None) == []

    assert metadata._clean_tags(["#सिता", "सिता!", "Ram", "ram"]) == ["सीता", "Ram"]
    assert metadata._clean_keywords(["#Arjuna <story>", "Arjuna story", "  "]) == ["Arjuna story"]


def test_youtube_hashtags_and_api_tags_filtering_and_limits():
    meta = Metadata(
        title="Test",
        description="Story body",
        hashtags=["mahabharata", "reels", "krishna", "shorts", "dharma", "instagram"],
        youtube_tags=["Arjuna focus story", "Mahabharata lessons", "#bad<tag>", "reels"],
    )
    yt_short_tags = meta.youtube_hashtags(shorts=True)
    assert yt_short_tags[0] == "Shorts"
    assert "reels" not in [t.lower() for t in yt_short_tags]
    assert "instagram" not in [t.lower() for t in yt_short_tags]
    assert yt_short_tags.count("Shorts") == 1

    yt_long_tags = meta.youtube_hashtags(shorts=False)
    assert "shorts" not in [t.lower() for t in yt_long_tags]
    assert "reels" not in [t.lower() for t in yt_long_tags]
    assert yt_long_tags[:2] == ["mahabharata", "krishna"]

    api_short = meta.youtube_api_tags(shorts=True)
    assert "Arjuna focus story" in api_short and "bad tag" in api_short
    assert "reels" not in [t.lower() for t in api_short]
    assert "Shorts" in api_short

    api_long = meta.youtube_api_tags(shorts=False)
    assert "shorts" not in [t.lower() for t in api_long] and "reels" not in [t.lower() for t in api_long]

    # Enforce 480-char total budget and 30-tag cap
    many = Metadata("T", "D", youtube_tags=[f"keyword phrase number {i}" for i in range(40)])
    packed = many.youtube_api_tags(shorts=False)
    assert len(packed) <= metadata.YT_TAGS_MAX_COUNT
    total_cost = sum(len(t) + (2 if " " in t else 0) for t in packed) + max(0, len(packed) - 1)
    assert total_cost <= metadata.YT_TAGS_MAX_CHARS


def test_youtube_description_cta_and_instagram_separation(monkeypatch):
    monkeypatch.setenv("DISCLAIMER", "true")
    en = Metadata("T", "Great story.", ["mahabharata", "reels", "krishna"])
    desc_en = en.youtube_description(shorts=True)
    assert "subscribe" in desc_en.lower() and "comments" in desc_en.lower()
    assert "#Shorts" in desc_en and "#reels" not in desc_en.lower()
    assert desc_en.index("Great story.") < desc_en.index("Disclaimer:") < desc_en.index("#Shorts")

    # Kids video must NOT ask viewers to comment
    kids = Metadata("T", "Kind fable.", ["kidsstories", "cartoon"], language="hi", kind="cartoon")
    desc_kids = kids.youtube_description(shorts=True)
    assert "परिवार" in desc_kids and "कमेंट" not in desc_kids and "Pexels" not in desc_kids

    # Do not duplicate CTA if description already contains subscribe
    has_cta = Metadata("T", "Please subscribe for more.", ["ramayana"])
    assert has_cta.youtube_description(shorts=False).lower().count("subscribe") == 1

    # Instagram keeps #reels and drops #shorts
    ig = Metadata("T", "Body", ["shorts", "ramayana", "hanuman"]).instagram_caption()
    assert "#reels" in ig and "#shorts" not in ig.lower()
    ig_empty = Metadata("T", "Body", []).instagram_caption()
    assert ig_empty.endswith("#reels")
    assert "Watch on YouTube: https://youtu.be/ABC" in Metadata("T", "Body", ["ramayana"]).instagram_caption("https://youtu.be/ABC")
    assert "यूट्यूब पर देखें: https://youtu.be/ABC" in Metadata("T", "Body", ["रामायण"], language="hi").instagram_caption("https://youtu.be/ABC")
    # Avoid duplicating link if already inside description
    assert Metadata("T", "Full video: https://youtu.be/ABC", ["ramayana"]).instagram_caption("https://youtu.be/ABC").count("https://youtu.be/ABC") == 1


def test_generate_metadata_orders_curated_hashtags_and_youtube_tags(monkeypatch):
    job = Job(category="mahabharata", topic="Ekalavya", hashtags=["mahabharata", "krishna", "dharma", "storytime"])
    monkeypatch.setattr(metadata, "_endpoint", lambda: True)
    monkeypatch.setattr(metadata, "chat", lambda *a, **k: json.dumps({
        "title": "Ekalavya's Unmatched Devotion",
        "ig_hook": "Can devotion beat privilege?",
        "description": "Ekalavya learned archery on his own and amazed Drona.",
        "hashtags": ["ekalavya", "archery", "reels", "shorts"],
        "youtube_tags": ["Ekalavya story", "Mahabharata moral story"],
    }))
    m = metadata.generate_metadata(job, {"scenes": [{"script_line": "line"}]})
    assert m.hashtags[:3] == ["mahabharata", "krishna", "dharma"]
    assert "ekalavya" in m.hashtags and "Ekalavya story" in m.youtube_tags
    assert "reels" not in m.youtube_hashtags(shorts=True)
    assert m.youtube_hashtags(shorts=True)[0] == "Shorts"


def test_enhance_metadata_and_idempotency(monkeypatch):
    monkeypatch.setenv("DISCLAIMER", "true")
    monkeypatch.setattr(metadata, "_endpoint", lambda: False)
    base = Metadata(
        title="Old Title (elevenlabs.io)",
        description="A story about courage.\n\nFull video: https://youtu.be/FULL1\n\nVoice: elevenlabs.io",
        hashtags=["reels", "shorts", "ramayana", "hanuman"],
        language="en",
    )
    rendered = base.youtube_description(shorts=True)
    # Feeding an already-decorated description back into enhance must not duplicate footer blocks
    rebuilt = metadata.enhance_metadata(Metadata(base.title, rendered, base.hashtags), topic="Hanuman courage", shorts=True)
    assert "Disclaimer:" not in rebuilt.description
    assert "Footage:" not in rebuilt.description
    assert "Full video: https://youtu.be/FULL1" in rebuilt.description
    assert "Voice: elevenlabs.io" in rebuilt.description
    assert "reels" not in [t.lower() for t in rebuilt.hashtags]
    final_desc = rebuilt.youtube_description(shorts=True)
    assert final_desc.count("Disclaimer:") == 1 and final_desc.lower().count("#shorts") == 1

    # LLM enhancement path preserves attribution & preserved blocks
    monkeypatch.setattr(metadata, "_endpoint", lambda: True)
    seen = []
    monkeypatch.setattr(metadata, "chat", lambda prompt, **k: seen.append(prompt) or json.dumps({
        "title": "Why Hanuman Never Gave Up",
        "description": "Hanuman crossed the ocean with faith and wisdom. True strength serves others.",
        "hashtags": ["hanuman", "courage", "reels"],
        "youtube_tags": ["Hanuman Lanka story", "Ramayana lessons"],
    }))
    up = metadata.enhance_metadata(base, topic="Hanuman", shorts=True)
    assert "elevenlabs.io" in up.title and "Full video: https://youtu.be/FULL1" in up.description
    assert "hanuman" in up.hashtags and "Hanuman Lanka story" in up.youtube_tags
    assert "short vertical YouTube Short" in seen[0]

    # Long-form + empty LLM fields + exception fallback
    monkeypatch.setattr(metadata, "chat", lambda *a, **k: json.dumps({"title": "", "description": "", "hashtags": []}))
    lf = metadata.enhance_metadata(Metadata("Keep Title", "Keep Desc\n\nChapters:\n0:00 Start", ["ramayana"]), shorts=False)
    assert lf.title == "Keep Title" and "Chapters:\n0:00 Start" in lf.description

    monkeypatch.setattr(metadata, "chat", MagicMock(side_effect=RuntimeError("boom")))
    errored = metadata.enhance_metadata(Metadata("Fallback Title", "Fallback Desc", ["gita"]), shorts=False)
    assert errored.title == "Fallback Title" and "gita" in errored.hashtags

    # _preserve_title_attribution leaves normal titles untouched
    assert metadata._preserve_title_attribution("New", "Old") == "New"
    # _strip_generated_footer ignores empty blocks
    assert metadata._strip_generated_footer("Body\n\n\n\n#tag1 #tag2") == "Body"


def test_scripture_reference_extraction_and_hindi_metadata(monkeypatch):
    from videogen.topics import load_topics, build_job
    from pathlib import Path

    assert metadata.extract_scripture_ref("") == ""
    assert metadata.extract_scripture_ref("A story with no known text") == ""
    ref = metadata.extract_scripture_ref("Valmiki Ramayana, Sundara Kanda. Hanuman crossed the ocean to find Sita.")
    assert "Valmiki Ramayana" in ref and "Sundara Kanda" in ref
    long_ref = metadata.extract_scripture_ref("Devi Mahatmya / Durga Saptashati " + "and very long ancient commentary " * 5)
    assert len(long_ref) <= 90

    # Fallback metadata attaches scripture reference in Hindi (संदर्भ:) and English (Reference:)
    job_hi = Job(
        category="goddesses_shakti",
        topic="Maa Durga and Mahishasura",
        context="Devi Mahatmya / Durga Saptashati, Markandeya Purana. Maa Durga defeated ego calmly.",
        language="hi",
        languages=["hi"],
        hashtags=["maadurga", "shakti"],
    )
    monkeypatch.setattr(metadata, "_endpoint", lambda: False)
    fb_hi = metadata.fallback_metadata(job_hi, {"scenes": [{"script_line": "माँ दुर्गा की शांत शक्ति।"}]})
    assert "संदर्भ:" in fb_hi.description and "Devi Mahatmya" in fb_hi.description
    fb_en = metadata.fallback_metadata(
        Job(category="puranas_devotees", topic="Nachiketa", context="Katha Upanishad. Wisdom over gold.", language="en", languages=["en"]),
        {"scenes": [{"script_line": "Nachiketa asked brave questions."}]},
    )
    assert "Reference: Katha Upanishad" in fb_en.description

    # Enhance preserves संदर्भ: block and passes reference into prompt
    monkeypatch.setattr(metadata, "_endpoint", lambda: True)
    seen = []
    monkeypatch.setattr(metadata, "chat", lambda prompt, **k: seen.append(prompt) or json.dumps({
        "title": "माँ दुर्गा की शांत शक्ति",
        "description": "अहंकार पर शांत साहस की विजय।",
        "hashtags": ["माँदुर्गा", "shakti"],
        "youtube_tags": ["Maa Durga story"],
    }))
    up = metadata.enhance_metadata(
        Metadata("माँ दुर्गा", "कथा का सार।\n\nसंदर्भ: दुर्गा सप्तशती, मार्कंडेय पुराण", ["maadurga"], language="hi"),
        topic="Maa Durga and Mahishasura",
        context="Devi Mahatmya / Durga Saptashati, Markandeya Purana.",
        shorts=True,
    )
    assert "संदर्भ: दुर्गा सप्तशती, मार्कंडेय पुराण" in up.description
    assert "Scripture/folklore reference:" in seen[0] and "संदर्भ:" in seen[0]

    # Every single topic in config/topics.yaml loads and validates cleanly
    cfg = load_topics(Path(__file__).resolve().parent.parent / "config" / "topics.yaml")
    assert {"mahabharata", "ramayana", "goddesses_shakti", "puranas_devotees"} <= set(cfg["categories"])
    for cname, cat in cfg["categories"].items():
        assert len(cat["topics"]) >= 12
        for entry in cat["topics"]:
            j = build_job(cfg, cname, entry)
            assert j.language == "hi" and len(j.context) > 80


def test_longform_build_metadata_includes_description_and_tags():
    job = Job(category="ramayana", topic="Hanuman", hashtags=["ramayana", "hanuman", "dharma", "storytime"])
    sc = lf_script.Script(
        title_options=["Title 1"],
        thumbnail_text="THUMB",
        promise="You will learn Hanuman's courage.",
        hashtags=["ramayana", "hanuman"],
        music_mood="epic_cinematic",
        sections=[],
        description="Full story of the leap to Lanka and key life lessons.",
        youtube_tags=["Hanuman journey to Lanka", "Sundara Kanda explained"],
    )
    meta = build_metadata(job, sc, [(0, "Intro")], Sources("", [("Valmiki", "https://example.com")]))
    assert "Full story of the leap to Lanka" in meta.description
    assert meta.description.startswith("You will learn Hanuman's courage.")
    assert meta.youtube_tags == ["Hanuman journey to Lanka", "Sundara Kanda explained"]


def test_youtube_list_uploads_and_update_metadata(monkeypatch):
    assert youtube._parse_iso_duration("PT1H2M3S") == 3723
    assert youtube._parse_iso_duration("PT45S") == 45
    assert youtube._parse_iso_duration("") == 0

    svc = MagicMock()
    monkeypatch.setattr(youtube, "_service", lambda profile="": svc)
    # Empty channel response
    svc.channels().list().execute.return_value = {"items": []}
    assert youtube.list_uploads() == []

    # Paginated uploads
    svc.channels().list().execute.return_value = {"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]}
    svc.playlistItems().list().execute.side_effect = [
        {"items": [{"contentDetails": {"videoId": "V1"}}], "nextPageToken": "P2"},
        {"items": [{"contentDetails": {"videoId": "V2"}}]},
    ]
    svc.videos().list().execute.return_value = {"items": [
        {"id": "V1", "snippet": {"title": "Short vid", "description": "desc", "tags": ["t1"], "categoryId": "27",
                                 "defaultAudioLanguage": "hi"}, "contentDetails": {"duration": "PT40S"}},
        {"id": "V2", "snippet": {"title": "Long doc", "description": "deep dive", "tags": [], "categoryId": "27",
                                 "defaultLanguage": "en"}, "contentDetails": {"duration": "PT10M5S"}},
    ]}
    listed = youtube.list_uploads(limit=10)
    assert len(listed) == 2 and listed[0]["shorts"] is True and listed[0]["language"] == "hi"
    assert listed[1]["shorts"] is False and listed[1]["duration"] == 605

    # update_metadata: missing video
    svc.videos().list().execute.return_value = {"items": []}
    with pytest.raises(RuntimeError, match="not found"):
        youtube.update_metadata("MISSING", Metadata("T", "D"))

    # update_metadata: success preserves categoryId & languages
    svc.videos().list().execute.return_value = {"items": [{"snippet": {
        "categoryId": "22", "defaultLanguage": "en", "defaultAudioLanguage": "en",
    }}]}
    assert youtube.update_metadata("V1", Metadata("New Title", "New desc", ["ramayana", "reels"]), shorts=True) == "V1"
    body = svc.videos().update.call_args.kwargs["body"]
    assert body["id"] == "V1" and body["snippet"]["categoryId"] == "22"
    assert "#Shorts" in body["snippet"]["description"] and "#reels" not in body["snippet"]["description"].lower()

    # update_metadata: scope error guidance
    svc.videos().update().execute.side_effect = RuntimeError("HttpError 403 insufficientPermissions")
    with pytest.raises(RuntimeError, match="YOUTUBE_CAPTIONS=true"):
        youtube.update_metadata("V1", Metadata("T", "D"), profile="cartoon")

    # update_metadata: non-scope error re-raised
    svc.videos().update().execute.side_effect = RuntimeError("network down")
    with pytest.raises(RuntimeError, match="network down"):
        youtube.update_metadata("V1", Metadata("T", "D"))


def test_pipeline_refresh_metadata_and_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(safety, "vet_metadata", lambda m, *a, **k: m)
    monkeypatch.setattr(youtube, "configured", lambda profile="": True)
    monkeypatch.setattr(metadata, "enhance_metadata", lambda m, topic="", shorts=True: Metadata(
        title=f"Better: {m.title}", description=m.description or "Enhanced summary.",
        hashtags=["ramayana", "hanuman"], language=m.language, kind=m.kind, youtube_tags=["Ramayana story"],
    ))

    # No library dir & no YT uploads
    monkeypatch.setattr(youtube, "list_uploads", lambda profile="", limit=50: [])
    assert pipeline.refresh_metadata() == []
    cli.cmd_refresh_metadata(SimpleNamespace(pipeline="main", dry_run=True, local_only=False, limit=10))
    assert "No videos found" in capsys.readouterr().out

    # Create mixed library folders (held, file, no meta, corrupt, cartoon, main uploaded, main unuploaded, safety fail)
    lib = tmp_path / "library"
    (lib / "held").mkdir(parents=True)
    (lib / "plain.txt").write_text("x")
    (lib / "nometa").mkdir()
    bad = lib / "corrupt"
    bad.mkdir()
    (bad / "meta.json").write_text("{bad")
    cart = lib / "cartoon-1"
    cart.mkdir()
    (cart / "meta.json").write_text(json.dumps({"kind": "cartoon", "title": "Kids"}))
    ok_up = lib / "main-up"
    ok_up.mkdir()
    (ok_up / "meta.json").write_text(json.dumps({
        "kind": "main", "topic": "Shabari", "title": "Old Shabari", "description": "desc",
        "format": "short", "uploaded": {"youtube": "YT1"},
    }))
    ok_fail = lib / "main-yt-err"
    ok_fail.mkdir()
    (ok_fail / "meta.json").write_text(json.dumps({
        "kind": "main", "topic": "Jatayu", "title": "Old Jatayu", "description": "desc",
        "format": "long", "uploaded": {"youtube": "YT_ERR"},
    }))
    ok_local = lib / "main-local"
    ok_local.mkdir()
    (ok_local / "meta.json").write_text(json.dumps({
        "kind": "main", "topic": "Sita", "title": "Old Sita", "description": "desc",
        "format": "short", "uploaded": {},
    }))
    ok_held = lib / "main-safety"
    ok_held.mkdir()
    (ok_held / "meta.json").write_text(json.dumps({
        "kind": "main", "topic": "Blocked", "title": "Blocked", "description": "desc",
        "format": "short", "uploaded": {},
    }))

    monkeypatch.setattr(youtube, "list_uploads", lambda profile="", limit=50: [
        {"id": "YT1", "title": "Already local", "description": "", "tags": [], "language": "en", "shorts": True},
        {"id": "YT_REMOTE", "title": "Remote Old", "description": "old", "tags": ["gita"], "language": "hi", "shorts": True},
        {"id": "YT_REMOTE_ERR", "title": "Remote Err", "description": "old", "tags": [], "language": "en", "shorts": False},
        {"id": "YT_REMOTE_SAFE", "title": "Remote SafeBlock", "description": "old", "tags": [], "language": "en", "shorts": True},
    ])

    def fake_vet(m, topic, *a, **k):
        if "Blocked" in topic or "SafeBlock" in topic:
            raise safety.ContentBlocked(["blocked"])
        return m

    def fake_update(vid, meta, shorts=True, profile=""):
        if "ERR" in vid:
            raise RuntimeError("scope error")
        return vid

    monkeypatch.setattr(safety, "vet_metadata", fake_vet)
    monkeypatch.setattr(youtube, "update_metadata", fake_update)

    # Dry-run writes nothing
    preview = pipeline.refresh_metadata(dry_run=True)
    assert any(r["source"] == "main-up" and r["updated_youtube"] is False for r in preview)
    assert json.loads((ok_up / "meta.json").read_text())["title"] == "Old Shabari"

    # Real run updates local meta.json + remote YouTube uploads
    res = pipeline.refresh_metadata(dry_run=False)
    by_src = {r["source"]: r for r in res}
    assert by_src["main-up"]["updated_youtube"] is True
    assert "scope error" in by_src["main-yt-err"]["error"]
    assert by_src["main-local"]["video_id"] is None
    assert "safety:" in by_src["main-safety"]["error"]
    assert by_src["youtube:YT_REMOTE"]["updated_youtube"] is True
    assert "scope error" in by_src["youtube:YT_REMOTE_ERR"]["error"]
    assert "safety:" in by_src["youtube:YT_REMOTE_SAFE"]["error"]
    assert "YT1" not in {r["video_id"] for r in res if r["source"].startswith("youtube:")}
    assert json.loads((ok_up / "meta.json").read_text())["title"] == "Better: Old Shabari"

    # CLI output formatting
    monkeypatch.setattr(pipeline, "refresh_metadata", lambda **kw: [
        {"source": "a", "video_id": "V1", "old_title": "O", "new_title": "N", "hashtags": ["Shorts", "ramayana"], "updated_youtube": True},
        {"source": "b", "video_id": "V2", "old_title": "O2", "new_title": "N2", "hashtags": ["ramayana"], "updated_youtube": False, "error": "boom"},
    ])
    cli.cmd_refresh_metadata(SimpleNamespace(pipeline="main", dry_run=False, local_only=False, limit=10))
    out = capsys.readouterr().out
    assert "[YT updated]" in out and "[ERROR: boom]" in out and "#Shorts" in out


def test_refresh_metadata_stops_youtube_updates_after_scope_error(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(safety, "vet_metadata", lambda m, *a, **k: m)
    monkeypatch.setattr(youtube, "configured", lambda profile="": True)
    monkeypatch.setattr(metadata, "enhance_metadata", lambda m, topic="", shorts=True: m)
    lib = tmp_path / "library"
    for name, vid in (("v1", "YT1"), ("v2", "YT2")):
        d = lib / name
        d.mkdir(parents=True)
        (d / "meta.json").write_text(json.dumps({
            "kind": "main", "title": name, "description": "d", "format": "short", "uploaded": {"youtube": vid},
        }))
    calls = []

    def scope_fail(vid, meta, shorts=True, profile=""):
        calls.append(vid)
        raise RuntimeError("missing youtube.force-ssl scope")

    monkeypatch.setattr(youtube, "update_metadata", scope_fail)
    monkeypatch.setattr(youtube, "list_uploads", lambda **kw: [
        {"id": "YT3", "title": "Remote", "description": "d", "tags": [], "language": "en", "shorts": True}
    ])
    res = pipeline.refresh_metadata(dry_run=False)
    assert calls == ["YT1"] and len(res) == 2

    # Also test scope error occurring during remote uploads loop
    (lib / "v1" / "meta.json").unlink()
    (lib / "v2" / "meta.json").unlink()
    calls.clear()
    monkeypatch.setattr(youtube, "list_uploads", lambda **kw: [
        {"id": "R1", "title": "R1", "description": "d", "tags": [], "language": "en", "shorts": True},
        {"id": "R2", "title": "R2", "description": "d", "tags": [], "language": "en", "shorts": True},
    ])
    res_remote = pipeline.refresh_metadata(dry_run=False)
    assert calls == ["R1"] and len(res_remote) == 1


def test_verify_library_and_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setitem(pipeline.UPLOADERS, "instagram", SimpleNamespace(configured=lambda profile="": True))
    # Empty library passes cleanly
    s0 = pipeline.verify_library("main")
    assert s0["total"] == 0 and s0["issues"] == []
    assert (tmp_path / "verification_main.json").exists()
    with pytest.raises(SystemExit) as e0:
        cli.cmd_verify(SimpleNamespace(pipeline="main"))
    assert e0.value.code == 0

    lib = tmp_path / "library"
    (lib / "held").mkdir(parents=True)
    (lib / "plain.txt").write_text("x")
    (lib / "nometa").mkdir()
    bad = lib / "badjson"
    bad.mkdir()
    (bad / "meta.json").write_text("{nope")
    cart = lib / "cartoon1"
    cart.mkdir()
    (cart / "meta.json").write_text(json.dumps({"kind": "cartoon", "format": "short", "uploaded": {}}))
    ok_v = lib / "ok-short"
    ok_v.mkdir()
    (ok_v / "meta.json").write_text(json.dumps({
        "kind": "main", "format": "short", "hashtags": ["ramayana"],
        "youtube_description": "Story.\n\n#Shorts #ramayana",
        "uploaded": {"youtube": "YT1", "instagram": "IG1"},
    }))
    bad_v = lib / "bad-short"
    bad_v.mkdir()
    (bad_v / "meta.json").write_text(json.dumps({
        "kind": "main", "format": "short", "hashtags": [],
        "youtube_description": "Story #reels",
        "uploaded": {"youtube": "FAILED:upload", "instagram": "SKIPPED:not-configured"},
    }))

    en_v = lib / "en-short"
    en_v.mkdir()
    (en_v / "meta.json").write_text(json.dumps({
        "kind": "main", "format": "short", "language": "en", "hashtags": ["ramayana"],
        "youtube_description": "Story.\n\n#Shorts #ramayana",
        "uploaded": {"youtube": "YT_EN"},
    }))

    s = pipeline.verify_library("main")
    assert s["total"] == 3 and s["yt_ok"] == 2 and s["ig_ok"] == 1 and s["shorts_total"] == 2 and s["meta_ok"] == 2
    assert len(s["issues"]) == 1 and len(s["issues"][0]["problems"]) == 3
    with pytest.raises(SystemExit) as e1:
        cli.cmd_verify(SimpleNamespace(pipeline="main"))
    assert e1.value.code == 1
    out = capsys.readouterr().out
    assert "bad-short" in out and "missing YouTube" in out and "missing Instagram" in out


def test_dashboard_health_page_and_api(tmp_path, monkeypatch):
    import requests
    from videogen import dashboard

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DASHBOARD_TOKEN", "")
    (tmp_path / "verification_main.json").write_text(json.dumps({
        "total": 2, "yt_ok": 2, "shorts_total": 2, "ig_ok": 1, "meta_ok": 2,
        "issues": [{"folder": "v2", "problems": ["missing Instagram (none)"]}],
    }))
    (tmp_path / "verification_cartoon.json").write_text("{bad")

    monkeypatch.setattr(dashboard.youtube, "configured", lambda profile="": profile == "")
    monkeypatch.setattr(dashboard.youtube, "check", lambda profile="": "Main YT")
    monkeypatch.setattr(dashboard.instagram, "configured", lambda profile="": profile == "cartoon")
    monkeypatch.setattr(dashboard.instagram, "check", lambda profile="": (_ for _ in ()).throw(RuntimeError("expired")))

    h_cached = dashboard.health_snapshot(live_auth=False)
    assert h_cached["status"] == "degraded"
    assert h_cached["auth"]["youtube"]["status"] == "configured"
    assert h_cached["auth"]["youtube-cartoon"]["status"] == "not_configured"
    assert h_cached["verification"]["cartoon"] is None

    h_live = dashboard.health_snapshot(live_auth=True)
    assert h_live["status"] == "unhealthy"
    assert h_live["auth"]["youtube"]["account"] == "Main YT"
    assert h_live["auth"]["instagram-cartoon"]["status"] == "error"

    srv = dashboard.start("127.0.0.1", 0)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        r_html = requests.get(f"{base}/health", timeout=5)
        assert r_html.status_code == 200 and "System health" in r_html.text and "Check Live Auth" in r_html.text
        r_api = requests.get(f"{base}/api/health?live=1", timeout=5)
        assert r_api.status_code == 200 and r_api.json()["auth"]["youtube"]["status"] == "ok"

        # Healthy state renders green message with no gaps
        (tmp_path / "verification_main.json").write_text(json.dumps({
            "total": 1, "yt_ok": 1, "shorts_total": 1, "ig_ok": 1, "meta_ok": 1, "issues": [],
        }))
        monkeypatch.setattr(dashboard, "_system_info", lambda: {
            "version": "1", "python": "3.11", "platform": "linux", "host": "h", "pid": 1,
            "uptime_min": 1.0, "data_dir": str(tmp_path), "ffmpeg": True, "node": True,
            "openreels": True, "topics_file": "t.yaml",
        })
        monkeypatch.setattr(dashboard.instagram, "configured", lambda profile="": False)
        assert dashboard.health_snapshot(live_auth=True)["status"] == "healthy"
        r_ok = requests.get(f"{base}/health", timeout=5)
        assert r_ok.status_code == 200 and "HEALTHY" in r_ok.text and "No verification gaps recorded." in r_ok.text
    finally:
        srv.shutdown()
