"""Unit tests for videogen.course_studio (compatible with both pytest and unittest)."""
from __future__ import annotations

import csv
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from videogen.course_studio import (
    PublishLedger,
    check_course,
    check_lecture,
    file_sha256,
    load_manifest,
    normalize_for_tts,
    resolve_artifact,
)
from videogen.course_studio.coderunner import build_java_command, run_java_file, sanitized_env
from videogen.course_studio.manifest import UDEMY_AI_DISCLOSURE
from videogen.course_studio.publishers import (
    CourseRemoteRef,
    artifact_fingerprint,
    get_publisher,
    list_publishers,
)
from videogen.course_studio.publishers.gumroad import GumroadPublisher
from videogen.course_studio.publishers.moodle import MoodlePublisher
from videogen.course_studio.publishers.teachable import TeachablePublisher
from videogen.course_studio.publishers.thinkific import ThinkificPublisher
from videogen.course_studio.publishers.udemy_bundle import UdemyBundlePublisher, export_quiz_csv
from videogen.course_studio.publishers.vimeo import VimeoPublisher
from videogen.course_studio.publishers.youtube import YouTubeCoursePublisher
from videogen.course_studio.renderer import build_lecture_package
from videogen.course_studio.storyboard import load_storyboard, tokenize_java_line
from videogen.course_studio.tts import build_tts_script, synthesize_lecture_audio

REPO_ROOT = Path(__file__).resolve().parent.parent
COURSE1_MANIFEST = REPO_ROOT / "config" / "courses" / "java_upgrade_25_27.yaml"
PILOT_DIR = REPO_ROOT / "courses" / "java-upgrade-25-27" / "s02-l01"


class TestCourseStudio(unittest.TestCase):
    def test_course1_manifest_loads_and_passes_course_qa(self) -> None:
        course = load_manifest(COURSE1_MANIFEST)
        self.assertEqual(course.id, "java-upgrade-25-27")
        self.assertEqual(len(course.sections), 8)
        self.assertGreaterEqual(len(course.all_lectures()), 40)
        self.assertTrue(course.udemy_description().startswith(UDEMY_AI_DISCLOSURE))
        report = check_course(course)
        self.assertTrue(report.ok, f"Unexpected QA errors: {report.errors}")
        jep512 = course.get_lecture("s02-l01")
        self.assertEqual(jep512.jeps, ("512",))
        self.assertEqual(jep512.file_stem, "02-01-compact-source-files-jep-512")
        self.assertIn("STABLE", jep512.stage_badge)
        preview = course.get_lecture("s04-l04")
        self.assertIn("--enable-preview", preview.stage_badge)

    def test_invalid_manifest_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.yaml"
            bad.write_text("sections: []\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_manifest(bad)

    def test_pronunciation_lexicon_rewrites_java_tokens(self) -> None:
        text = "JEP 512 lets javac run instanceof with ScopedValue and --enable-preview on JDK 25 LTS."
        spoken = normalize_for_tts(text, extra_rules={"Temurin": "teh-myoo-rin"})
        self.assertIn("J E P 512", spoken)
        self.assertIn("java C", spoken)
        self.assertIn("instance of", spoken)
        self.assertIn("Scoped Value", spoken)
        self.assertIn("dash dash enable preview", spoken)
        self.assertIn("J D K 25 L T S", spoken)
        self.assertIn("teh-myoo-rin", normalize_for_tts("Temurin build", {"Temurin": "teh-myoo-rin"}))

    def test_publish_ledger_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger_path = Path(tmp) / "ledger.json"
            ledger = PublishLedger.load(ledger_path)
            self.assertTrue(ledger.needs_upload("s02-l01", "youtube", "abc"))
            ledger.record_lecture("s02-l01", "youtube", "abc", "published", "vid1", "https://youtu.be/vid1")
            ledger.set_course_ref("c1", "youtube", {"remote_course_id": "PL1"})
            ledger.save()

            reloaded = PublishLedger.load(ledger_path)
            self.assertFalse(reloaded.needs_upload("s02-l01", "youtube", "abc"))
            self.assertTrue(reloaded.needs_upload("s02-l01", "youtube", "xyz"))
            self.assertTrue(reloaded.needs_upload("s02-l01", "vimeo", "abc"))
            self.assertEqual(reloaded.get_course_ref("c1", "youtube")["remote_course_id"], "PL1")

    def test_coderunner_sanitizes_env_and_runs_local_java(self) -> None:
        env = sanitized_env({"PATH": "/usr/bin", "YOUTUBE_REFRESH_TOKEN": "secret", "TEACHABLE_API_KEY": "k", "OK_VAR": "1"})
        self.assertNotIn("YOUTUBE_REFRESH_TOKEN", env)
        self.assertNotIn("TEACHABLE_API_KEY", env)
        self.assertEqual(env["OK_VAR"], "1")

        cmd, label = build_java_command(Path("Demo.java"), jdk="27", preview=True, add_modules=("jdk.incubator.vector",), use_docker=True)
        self.assertIn("eclipse-temurin:27-jdk", cmd)
        self.assertIn("--enable-preview", cmd)
        self.assertIn("jdk.incubator.vector", cmd)
        self.assertEqual(label, "eclipse-temurin:27-jdk")

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "HelloUpgrade.java"
            src.write_text('public class HelloUpgrade { public static void main(String[] args) { System.out.println("JAVA_OK"); } }\n', encoding="utf-8")
            res = run_java_file(src, jdk="21", use_docker=False)
            self.assertTrue(res.ok, res.stderr)
            self.assertIn("JAVA_OK", res.stdout)

    def test_udemy_bundle_export_and_quiz_csv(self) -> None:
        course = load_manifest(COURSE1_MANIFEST)
        lec = course.get_lecture("s02-l01")
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp) / "lib"
            lec_dir = lib / lec.id
            lec_dir.mkdir(parents=True)
            (lec_dir / "video_1080p.mp4").write_bytes(b"fake-mp4-data")
            (lec_dir / "captions_en.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\nJEP 512\n", encoding="utf-8")
            (lec_dir / "thumbnail_1280x720.jpg").write_bytes(b"fake-jpg")
            (lec_dir / "lesson_notes.md").write_text("# Notes\n", encoding="utf-8")
            (lec_dir / "code.zip").write_bytes(b"fake-zip")
            (lec_dir / "quiz.json").write_text(
                json.dumps([{"question": "Which JEP is compact source files?", "options": ["JEP 511", "JEP 512"], "correct": "2", "explanation": "JEP 512."}]),
                encoding="utf-8",
            )
            art = resolve_artifact(lec, lib)
            qa_rep = check_lecture(art, run_ffprobe=False)
            self.assertTrue(qa_rep.ok)
            self.assertEqual(qa_rep.metadata["voice_source"], "tts")
            self.assertEqual(len(artifact_fingerprint(art)), 64)

            pub = UdemyBundlePublisher(bundle_root=Path(tmp) / "bundles")
            remote = pub.sync_course_structure(course)
            result = pub.publish_lecture(course, art, remote)
            self.assertEqual(result.status, "published")

            out_dir = Path(remote.remote_course_id)
            guide = (out_dir / "UDEMY_UPLOAD_GUIDE.md").read_text(encoding="utf-8")
            self.assertIn(UDEMY_AI_DISCLOSURE, guide)
            self.assertTrue((out_dir / "videos" / f"{lec.file_stem}.mp4").is_file())
            self.assertTrue((out_dir / "captions" / f"{lec.file_stem}.en.srt").is_file())
            self.assertIn(file_sha256(art.video), (out_dir / "bundle_checksums.sha256").read_text(encoding="utf-8"))
            csv_path = out_dir / "quizzes" / f"{lec.file_stem}-quiz.csv"
            with csv_path.open("r", encoding="utf-8") as fh:
                rows = list(csv.reader(fh))
            self.assertEqual(rows[1][0], "Which JEP is compact source files?")
            self.assertEqual(rows[1][10], "2")

    def test_publishers_registry_and_dry_runs(self) -> None:
        course = load_manifest(COURSE1_MANIFEST)
        lec = course.get_lecture("s02-l01")
        names = {p["name"] for p in list_publishers()}
        self.assertEqual(names, {"udemy_bundle", "youtube", "teachable", "gumroad", "vimeo", "thinkific", "moodle"})
        with tempfile.TemporaryDirectory() as tmp:
            lec_dir = Path(tmp) / lec.id
            lec_dir.mkdir(parents=True)
            (lec_dir / "video_1080p.mp4").write_bytes(b"mp4")
            (lec_dir / "captions_en.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")
            art = resolve_artifact(lec, Path(tmp))

            for pub in (
                YouTubeCoursePublisher(),
                TeachablePublisher(api_key="k", course_id="1"),
                GumroadPublisher(access_token="t", product_id="p"),
                VimeoPublisher(access_token="v"),
                ThinkificPublisher(api_key="k", subdomain="s", course_id="1"),
                MoodlePublisher(base_url="https://m.example", token="tok"),
            ):
                ref = pub.sync_course_structure(course, dry_run=True)
                res = pub.publish_lecture(course, art, ref, dry_run=True)
                self.assertEqual(res.status, "dry_run")

        with self.assertRaises(KeyError):
            get_publisher("nonexistent")

    def test_qa_ffprobe_validation(self) -> None:
        course = load_manifest(COURSE1_MANIFEST)
        lec = course.get_lecture("s02-l01")
        with tempfile.TemporaryDirectory() as tmp:
            lec_dir = Path(tmp) / lec.id
            lec_dir.mkdir(parents=True)
            (lec_dir / "video_1080p.mp4").write_bytes(b"mp4")
            (lec_dir / "captions_en.srt").write_text("srt", encoding="utf-8")
            art = resolve_artifact(lec, Path(tmp))
            bad_probe = {
                "format": {"duration": "120"},
                "streams": [
                    {"codec_type": "video", "width": 640, "height": 480},
                    {"codec_type": "audio", "channels": 1},
                ],
            }
            with mock.patch("videogen.course_studio.qa.probe_media", return_value=bad_probe):
                rep = check_lecture(art, run_ffprobe=True)
                self.assertFalse(rep.ok)
                self.assertEqual(len(rep.errors), 3)

    def test_export_quiz_csv_dict_wrapper(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            q = Path(tmp) / "quiz.json"
            out = Path(tmp) / "out.csv"
            q.write_text(json.dumps({"questions": [{"question": "Q?", "options": [{"text": "A", "explanation": "ok"}], "correct": [1]}]}), encoding="utf-8")
            export_quiz_csv(q, out, domain="s01")
            self.assertTrue(out.is_file())

    def test_pilot_s02_l01_storyboard_and_svg_build(self) -> None:
        import xml.etree.ElementTree as ET
        import zipfile

        sb = load_storyboard(PILOT_DIR / "storyboard.json")
        self.assertEqual(sb.lecture_id, "s02-l01")
        self.assertEqual(len(sb.scenes), 10)
        tokens = tokenize_java_line('void main() { IO.println("hi"); // comment')
        kinds = {k for k, _ in tokens}
        self.assertTrue({"keyword", "type", "string", "comment"}.issubset(kinds))

        tts_items = build_tts_script(sb)
        self.assertIn("J E P 512", tts_items[0]["tts_text"])
        self.assertIn("JEP 512", tts_items[0]["caption_text"])

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "s02-l01"
            segs = synthesize_lecture_audio(sb, out_dir, provider="estimate")
            res = build_lecture_package(
                sb,
                out_dir,
                code_dir=PILOT_DIR / "code",
                quiz_json=PILOT_DIR / "quiz.json",
                segments=segs,
            )
            svgs = sorted(res.slides_dir.glob("*.svg"))
            self.assertEqual(len(svgs), 10)
            for svg in svgs:
                ET.fromstring(svg.read_text(encoding="utf-8"))
            ET.fromstring(res.thumbnail_svg.read_text(encoding="utf-8"))
            self.assertIn("loudnorm=I=-16:TP=-1.5:LRA=11", res.render_script.read_text(encoding="utf-8"))
            self.assertIn("-ac 2", res.render_script.read_text(encoding="utf-8"))
            self.assertIn("yuv420p", res.render_script.read_text(encoding="utf-8"))
            self.assertTrue(res.terminal_tape and res.terminal_tape.is_file())
            self.assertTrue(res.preview_html.is_file())
            with zipfile.ZipFile(res.code_zip) as zf:
                names = set(zf.namelist())
                self.assertTrue({"LegacyHello.java", "CompactHello.java", "CompactWithHelper.java", "PitfallNoPackage.java"}.issubset(names))
            csv_out = Path(tmp) / "s02-l01-quiz.csv"
            export_quiz_csv(out_dir / "quiz.json", csv_out, domain="s02")
            with csv_out.open("r", encoding="utf-8") as fh:
                rows = list(csv.reader(fh))
            self.assertEqual(len(rows), 5)  # header + 4 questions

    def test_all_44_lectures_build_valid_svgs(self) -> None:
        import xml.etree.ElementTree as ET

        course = load_manifest(COURSE1_MANIFEST)
        course_dir = REPO_ROOT / "courses" / "java-upgrade-25-27"
        self.assertEqual(len(course.all_lectures()), 44)
        with tempfile.TemporaryDirectory() as tmp:
            total_svgs = 0
            for lec in course.all_lectures():
                src = course_dir / lec.id
                sb_file = src / "storyboard.json"
                self.assertTrue(sb_file.is_file(), f"Missing storyboard for {lec.id}")
                sb = load_storyboard(sb_file)
                self.assertEqual(sb.lecture_id, lec.id)
                out_dir = Path(tmp) / lec.id
                res = build_lecture_package(
                    sb,
                    out_dir,
                    code_dir=src / "code" if (src / "code").is_dir() else None,
                    quiz_json=src / "quiz.json" if (src / "quiz.json").is_file() else None,
                )
                svgs = sorted(res.slides_dir.glob("*.svg"))
                self.assertEqual(len(svgs), len(sb.scenes))
                for svg in svgs:
                    ET.fromstring(svg.read_text(encoding="utf-8"))
                    total_svgs += 1
                ET.fromstring(res.thumbnail_svg.read_text(encoding="utf-8"))
                self.assertTrue(res.captions_srt.is_file())
                self.assertTrue(res.render_script.is_file())
            self.assertGreaterEqual(total_svgs, 100)

    def test_course1_has_all_44_quizzes_and_course2_reuses_shared_lectures(self) -> None:
        import xml.etree.ElementTree as ET
        from videogen.course_studio.renderer import render_course_index

        c1 = load_manifest(COURSE1_MANIFEST)
        c1_dir = REPO_ROOT / "courses" / c1.id
        for lec in c1.all_lectures():
            self.assertTrue((c1_dir / lec.id / "quiz.json").is_file(), f"Missing quiz.json for {lec.id}")

        c2_manifest = REPO_ROOT / "config" / "courses" / "java_scratch_25_27.yaml"
        c2 = load_manifest(c2_manifest)
        self.assertGreaterEqual(len(c2.all_lectures()), 30)
        reused = [l for l in c2.all_lectures() if l.source_course and l.source_lecture]
        self.assertGreaterEqual(len(reused), 15)
        for lec in c2.all_lectures():
            src_course = lec.source_course or c2.id
            src_lec = lec.source_lecture or lec.id
            sb_path = REPO_ROOT / "courses" / src_course / src_lec / "storyboard.json"
            self.assertTrue(sb_path.is_file(), f"Missing storyboard for Course 2 {lec.id} -> {sb_path}")
            sb = load_storyboard(sb_path)
            with tempfile.TemporaryDirectory() as tmp:
                res = build_lecture_package(sb, Path(tmp) / lec.id)
                ET.fromstring(res.thumbnail_svg.read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory() as tmp:
            idx = render_course_index(
                "Test Course",
                [(0, "Intro", [{"id": "l1", "title": "One", "badge": "STABLE", "stage": "stable", "slides": 3, "duration_sec": 60, "has_code": True, "has_quiz": True, "has_video": False, "source": "c1/s01"}])],
                Path(tmp) / "index.html",
            )
            html_text = idx.read_text(encoding="utf-8")
            self.assertIn("shared: c1/s01", html_text)
            self.assertIn("code.zip", html_text)

    def test_dashboard_collects_both_courses_escapes_html_and_guards_paths(self) -> None:
        from videogen.course_studio.dashboard import _safe_resolve, collect_status, render_dashboard_html, write_dashboard

        snap = collect_status(
            manifests_dir=REPO_ROOT / "config" / "courses",
            courses_dir=REPO_ROOT / "courses",
            library_root=REPO_ROOT / "data" / "courses",
            bundles_dir=REPO_ROOT / "data" / "bundles",
        )
        self.assertEqual(snap["totals"]["courses"], 2)
        self.assertEqual(snap["totals"]["lectures"], 76)  # 44 + 32
        self.assertEqual(snap["totals"]["slides"], 319)   # 193 + 126 (stale SVGs pruned!)
        self.assertEqual(snap["totals"]["built"], 76)
        self.assertEqual(len(snap["platforms"]), 7)

        # Ensure XSS-style characters in JSON payload cannot break </script> tag
        xss_snap = {**snap, "courses": [{**snap["courses"][0], "title": "</script><img src=x>"}]}
        rendered = render_dashboard_html(xss_snap)
        self.assertIn("<\\/script>", rendered)
        self.assertNotIn("</script><img src=x>", rendered)

        # Verify path traversal guard
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "lib"
            root.mkdir()
            (root / "ok.txt").write_text("hi", encoding="utf-8")
            self.assertIsNotNone(_safe_resolve("ok.txt", (root,)))
            self.assertIsNone(_safe_resolve("../secret.txt", (root,)))
            html_out, json_out, written_snap = write_dashboard(
                manifests_dir=REPO_ROOT / "config" / "courses",
                courses_dir=REPO_ROOT / "courses",
                library_root=REPO_ROOT / "data" / "courses",
                bundles_dir=REPO_ROOT / "data" / "bundles",
                out_html=Path(tmp) / "dashboard.html",
                out_json=Path(tmp) / "status.json",
            )
            self.assertTrue(html_out.is_file() and json_out.is_file())
            self.assertEqual(written_snap["totals"]["courses"], 2)
            rendered_html = html_out.read_text(encoding="utf-8")
            self.assertIn("Configuring &amp; Publishing Guide", rendered_html)
            self.assertIn("TEACHABLE_API_KEY", rendered_html)
            self.assertIn("GUMROAD_ACCESS_TOKEN", rendered_html)
            self.assertIn("VIMEO_ACCESS_TOKEN", rendered_html)
            self.assertIn("MOODLE_WS_TOKEN", rendered_html)
            self.assertIn("renderConfigGuide()", rendered_html)

    def test_workflow_automate_review_approve_reject_and_stale_reset(self) -> None:
        from videogen.course_studio.workflow import WorkflowStore, approve_lecture, reject_lecture, run_course_pipeline

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            courses_dir = t / "courses"
            lib_dir = t / "lib"
            bundles_dir = t / "bundles"
            lec_dir = courses_dir / "mini" / "l01"
            lec_dir.mkdir(parents=True)
            manifest = t / "mini.yaml"
            manifest.write_text(
                "course:\n"
                "  id: mini\n"
                "  title: Mini Course\n"
                "  ai_assisted: true\n"
                "sections:\n"
                "  - id: s0\n"
                "    title: Intro\n"
                "    lectures:\n"
                "      - id: l01\n"
                "        slug: hello\n"
                "        title: Hello\n",
                encoding="utf-8",
            )
            sb_file = lec_dir / "storyboard.json"
            sb_file.write_text(
                json.dumps({
                    "lecture_id": "l01",
                    "title": "Hello",
                    "scenes": [{"id": "s1", "kind": "title_hook", "title": "Hi", "narration": "Welcome to this short demo lecture covering Java twenty five cleanly."}],
                }),
                encoding="utf-8",
            )
            # First run without auto-approve -> built
            res1 = run_course_pipeline(manifest, courses_dir=courses_dir, library_root=lib_dir, bundles_dir=bundles_dir)
            self.assertEqual(res1["counts"], {"built": 1})
            store = WorkflowStore.load(lib_dir / "mini" / "workflow_state.json", course_id="mini")
            approve_lecture(store, "l01", reviewer="alice", note="looks great")
            self.assertEqual(store.get("l01")["status"], "approved")

            # Editing storyboard resets stale approval back to built
            sb_file.write_text(
                json.dumps({
                    "lecture_id": "l01",
                    "title": "Hello v2",
                    "scenes": [{"id": "s1", "kind": "title_hook", "title": "Hi v2", "narration": "Updated narration covering Java twenty five and twenty seven cleanly."}],
                }),
                encoding="utf-8",
            )
            res2 = run_course_pipeline(manifest, courses_dir=courses_dir, library_root=lib_dir, bundles_dir=bundles_dir)
            self.assertEqual(res2["counts"], {"built": 1})
            store = WorkflowStore.load(lib_dir / "mini" / "workflow_state.json", course_id="mini")
            self.assertIn("storyboard changed", store.get("l01")["review_note"])

            # Reject sets review_needed
            reject_lecture(store, "l01", reviewer="bob", note="fix pacing")
            self.assertEqual(store.get("l01")["status"], "review_needed")

            # Placeholder TODO triggers automated review_needed
            sb_file.write_text(
                json.dumps({
                    "lecture_id": "l01",
                    "title": "Hello TODO",
                    "scenes": [{"id": "s1", "kind": "title_hook", "title": "TODO fix", "narration": "Placeholder narration with TODO marker inside this test lecture."}],
                }),
                encoding="utf-8",
            )
            res3 = run_course_pipeline(manifest, courses_dir=courses_dir, library_root=lib_dir, bundles_dir=bundles_dir, auto_approve=True)
            self.assertEqual(res3["counts"], {"review_needed": 1})

    def test_youtube_channel_safety_guard(self) -> None:
        pub = YouTubeCoursePublisher(expected_channel="thegdportfolio")
        fake_yt = mock.MagicMock()
        # Title differs ('graphic designer'), handle matches '@thegdportfolio' -> MUST PASS!
        fake_yt._service.return_value.channels.return_value.list.return_value.execute.return_value = {
            "items": [{"snippet": {"title": "graphic designer", "customUrl": "@thegdportfolio"}}]
        }
        with mock.patch.dict("sys.modules", {"videogen.uploaders.youtube": fake_yt}):
            info = pub.validate_credentials()
            self.assertIn("graphic designer", info)
            self.assertIn("@thegdportfolio", info)
        # Completely unrelated channel -> MUST FAIL!
        fake_yt._service.return_value.channels.return_value.list.return_value.execute.return_value = {
            "items": [{"snippet": {"title": "OtherChannel", "customUrl": "@other"}}]
        }
        with mock.patch.dict("sys.modules", {"videogen.uploaders.youtube": fake_yt}):
            with self.assertRaises(RuntimeError):
                pub.validate_credentials()

    def test_tts_batch_provider_signature_and_cache(self) -> None:
        from videogen.course_studio.tts import _call_provider

        sb = load_storyboard(PILOT_DIR / "storyboard.json")
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "lec"
            fake_wavs = []
            raw_dir = out_dir / "audio" / "_raw"
            raw_dir.mkdir(parents=True)
            for i in range(len(sb.scenes)):
                p = raw_dir / f"{i:04d}.wav"
                p.write_bytes(b"RIFF" + b"\x00" * 200)
                fake_wavs.append(p)
            with mock.patch("videogen.course_studio.tts._call_provider", return_value=fake_wavs) as mocked_call:
                segs1 = synthesize_lecture_audio(sb, out_dir, provider="gemini_tts")
                self.assertEqual(mocked_call.call_count, 1)
                self.assertEqual(len(mocked_call.call_args[0][1]), len(sb.scenes))
                self.assertEqual(len(segs1), len(sb.scenes))
                self.assertEqual(segs1[0].source, "gemini_tts")
                # Second call MUST hit cache without calling TTS provider again!
                segs2 = synthesize_lecture_audio(sb, out_dir, provider="gemini_tts")
                self.assertEqual(mocked_call.call_count, 1)
                self.assertEqual(segs2[0].source, "cached")
            # Verify _call_provider passes (texts, voice, out_dir, ...)
            fake_gemini = mock.MagicMock()
            fake_gemini.synthesize.return_value = []
            with mock.patch.dict("sys.modules", {"videogen.gemini_tts": fake_gemini}):
                _call_provider("gemini_tts", ["hello"], Path(tmp))
                args, kwargs = fake_gemini.synthesize.call_args
                self.assertEqual(args[0], ["hello"])
                self.assertIsInstance(args[1], str)
                self.assertIsInstance(args[2], Path)
                self.assertIn("style", kwargs)

    def test_render_local_rasterizer_detection_and_missing_tools(self) -> None:
        from videogen.course_studio import render_local

        with mock.patch("videogen.course_studio.render_local.shutil.which", return_value=None):
            with mock.patch("videogen.course_studio.render_local._find_browser", return_value=None):
                missing = render_local.missing_render_tools()
                self.assertTrue(any("ffmpeg" in m for m in missing))
        with mock.patch("videogen.course_studio.render_local.shutil.which", side_effect=lambda x: "/usr/bin/rsvg-convert" if x == "rsvg-convert" else None):
            self.assertEqual(render_local.find_rasterizer(), "rsvg-convert")
        self.assertEqual(render_local._ffconcat_escape(Path("/tmp/a'b.png")), "/tmp/a'\\''b.png")
        with tempfile.TemporaryDirectory() as tmp:
            svg = Path(tmp) / "s.svg"
            png = Path(tmp) / "s.png"
            svg.write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
            with mock.patch("videogen.course_studio.render_local._find_browsers", return_value=["chrome", "msedge"]), \
                 mock.patch("videogen.course_studio.render_local.subprocess.run") as mocked_run:
                png.write_bytes(b"png")
                render_local.rasterize_svg(svg, png, 1920, 1080, rasterizer="browser")
                cmd = mocked_run.call_args[0][0]
                self.assertEqual(cmd[0], "chrome")
                self.assertTrue(any(arg.startswith("--user-data-dir=") for arg in cmd))
                self.assertIn("--disable-crash-reporter", cmd)
                self.assertIn("--no-first-run", cmd)
        self.assertLess(
            render_local.BROWSER_CANDIDATES.index(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            render_local.BROWSER_CANDIDATES.index(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        )

    def test_youtube_thumbnail_and_caption_errors_are_non_fatal(self) -> None:
        from videogen.course_studio.manifest import CourseManifest, Lecture, LectureArtifact, Section, VoiceConfig
        from videogen.course_studio.publishers.base import CourseRemoteRef

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            video = t / "video.mp4"
            thumb = t / "thumb.png"
            srt = t / "en.srt"
            video.write_bytes(b"mp4")
            thumb.write_bytes(b"png")
            srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n", encoding="utf-8")

            lec = Lecture(id="f00-l01", slug="intro", title="Intro", section_id="s0", section_index=1, lecture_index=1)
            course = CourseManifest(
                id="c1",
                title="C1",
                subtitle="",
                description="",
                language="en",
                audience="beginners",
                jdk_baseline="25",
                jdk_latest="27",
                ai_assisted=True,
                ai_disclosure="",
                repo_url="",
                voice=VoiceConfig(),
                requirements=(),
                learning_objectives=(),
                targets=(),
                sections=(Section(id="s0", title="S0", index=1, lectures=(lec,)),),
            )
            art = LectureArtifact(lecture=lec, directory=t, video=video, thumbnail=thumb, captions_srt=srt)
            ref = CourseRemoteRef(platform="youtube", course_id="c1", remote_course_id="PL123")

            fake_svc = mock.MagicMock()
            fake_svc.videos.return_value.insert.return_value.next_chunk.return_value = (None, {"id": "VID_OK"})
            fake_svc.thumbnails.return_value.set.return_value.execute.side_effect = RuntimeError("403 forbidden thumbnail")
            fake_svc.captions.return_value.insert.return_value.execute.side_effect = RuntimeError("403 forbidden caption")

            fake_yt = mock.MagicMock()
            fake_yt._service.return_value = fake_svc
            fake_yt.captions_enabled.return_value = True
            fake_http = mock.MagicMock()

            pub = YouTubeCoursePublisher(expected_channel="")
            with mock.patch.object(pub, "validate_credentials", return_value="graphic designer (@graphicdesigner-pl8ld)"), \
                 mock.patch.dict("sys.modules", {
                     "videogen.uploaders.youtube": fake_yt,
                     "googleapiclient": mock.MagicMock(),
                     "googleapiclient.http": fake_http,
                 }):
                res = pub.publish_lecture(course, art, ref, dry_run=False)
            self.assertEqual(res.status, "published")
            self.assertEqual(res.remote_id, "VID_OK")
            self.assertEqual(res.remote_url, "https://youtu.be/VID_OK")

    def test_portal_progress_store_derive_and_dashboard_api(self) -> None:
        import threading
        from urllib.error import HTTPError
        from urllib.request import Request, urlopen

        from videogen.course_studio.dashboard import serve_dashboard
        from videogen.course_studio.portals import PortalProgressStore, derive_portal_row

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            manifests_dir = t / "manifests"
            courses_dir = t / "courses"
            lib_dir = t / "lib"
            bundles_dir = t / "bundles"
            manifests_dir.mkdir()
            (courses_dir / "mini" / "l01").mkdir(parents=True)
            (manifests_dir / "mini.yaml").write_text(
                "course:\n  id: mini\n  title: Mini\nsections:\n  - id: s0\n    title: Intro\n    lectures:\n      - id: l01\n        slug: one\n        title: One\n",
                encoding="utf-8",
            )
            (courses_dir / "mini" / "l01" / "storyboard.json").write_text(
                json.dumps({"lecture_id": "l01", "title": "One", "scenes": [{"id": "s1", "kind": "title_hook", "title": "Hi", "narration": "Test narration line for portal tracker."}]}),
                encoding="utf-8",
            )

            store = PortalProgressStore.load(lib_dir / "portal_progress.json")
            with self.assertRaises(ValueError):
                store.update("mini", "udemy_bundle", live_url="javascript:alert(1)")
            with self.assertRaises(ValueError):
                store.update("mini", "udemy_bundle", status="bogus_status")

            yt_row = derive_portal_row(
                course_id="mini",
                portal_info={"name": "youtube", "tier": "api_full", "configured": "yes"},
                total_lectures=10,
                mp4_count=10,
                published_count=0,
                failed_count=1,
                last_error="uploadLimitExceeded",
                last_ledger_at="2026-12-30T03:00:00+00:00",
                remote_url="https://www.youtube.com/playlist?list=PL1",
                manual_entry={},
            )
            self.assertEqual(yt_row["status"], "blocked")
            self.assertIn("09:00", yt_row["next_action"])

            udemy_row = derive_portal_row(
                course_id="mini",
                portal_info={"name": "udemy_bundle", "tier": "bulk_bundle", "configured": "yes"},
                total_lectures=10,
                mp4_count=10,
                published_count=10,
                failed_count=0,
                last_error="",
                last_ledger_at="",
                remote_url="data/bundles/mini/udemy",
                manual_entry={},
            )
            self.assertEqual(udemy_row["status"], "ready_to_upload")

            srv = serve_dashboard(
                host="127.0.0.1",
                port=0,
                manifests_dir=manifests_dir,
                courses_dir=courses_dir,
                library_root=lib_dir,
                bundles_dir=bundles_dir,
            )
            port = srv.server_address[1]
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                req = Request(
                    f"http://127.0.0.1:{port}/api/portal-progress",
                    data=json.dumps({
                        "course_id": "mini",
                        "portal": "udemy_bundle",
                        "status": "submitted_for_review",
                        "live_url": "https://www.udemy.com/course/mini-java/",
                        "notes": "Uploaded all lectures",
                        "checklist": {"course_shell_created": True, "videos_uploaded": True},
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urlopen(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    saved = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(saved["ok"])

                with urlopen(f"http://127.0.0.1:{port}/api/portals", timeout=5) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    row = next(r for r in data["courses"][0]["portals"] if r["portal"] == "udemy_bundle")
                    self.assertEqual(row["status"], "submitted_for_review")
                    self.assertEqual(row["live_url"], "https://www.udemy.com/course/mini-java/")
                    self.assertTrue(row["checklist"]["videos_uploaded"])

                bad_req = Request(
                    f"http://127.0.0.1:{port}/api/portal-progress",
                    data=json.dumps({"course_id": "mini", "portal": "nonexistent"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(HTTPError) as ctx:
                    urlopen(bad_req, timeout=5)
                self.assertEqual(ctx.exception.code, 400)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_review_gate_signals_education_signoff_and_upload_blocker(self) -> None:
        import threading
        from urllib.error import HTTPError
        from urllib.request import Request, urlopen

        from videogen.course_studio.dashboard import serve_dashboard
        from videogen.course_studio.manifest import Lecture, LectureArtifact
        from videogen.course_studio.review_gate import ReviewGateStore, parse_srt_metrics, review_lecture
        from videogen.course_studio.storyboard import Scene, Storyboard
        from videogen.course_studio.tts import AudioSegment
        from videogen.course_studio.workflow import run_course_pipeline

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            # SRT metrics: 1 overlap + 1 valid
            srt = t / "captions_en.srt"
            srt.write_text(
                "1\n00:00:00,000 --> 00:00:04,000\nHello world from Java twenty five.\n\n"
                "2\n00:00:03,500 --> 00:00:08,000\nLet us learn records and sealed types.\n",
                encoding="utf-8",
            )
            sm = parse_srt_metrics(srt)
            self.assertEqual(sm["cues"], 2)
            self.assertEqual(sm["overlaps"], 1)
            self.assertEqual(sm["invalid_cues"], 0)

            # Create bad MP4 signals (excessive silence, clipping, black frame) + preview missing JEP
            mp4 = t / "video_1080p.mp4"
            mp4.write_bytes(b"0" * 60_000)
            slides = t / "slides"
            slides.mkdir()
            (slides / "01-s1.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
            lec = Lecture(id="l01", slug="one", title="One", section_id="s0", section_index=1, lecture_index=1, feature_stage="preview")
            sb = Storyboard(
                lecture_id="l01",
                title="One",
                subtitle="",
                jdk="27",
                feature_stage="preview",
                jeps=(),
                repo_path="",
                scenes=(Scene(id="s1", kind="title_hook", title="TODO fix", narration="Short narration covering Java.", references=({"label": "JEP 505", "url": "https://openjdk.org/jeps/505"},)),),
            )
            art = LectureArtifact(lecture=lec, directory=t, video=mp4, captions_srt=srt)
            bad_signals = {
                "ffprobe_ok": True,
                "ffmpeg_ok": True,
                "duration_sec": 10.0,
                "video": {"codec": "h264", "width": 1920, "height": 1080, "pix_fmt": "yuv420p", "fps": 30.0, "duration_sec": 10.0},
                "audio": {"codec": "aac", "channels": 2, "sample_rate": 48000, "duration_sec": 10.0},
                "audio_signals": {"silence_ratio_pct": 55.0, "silence_max_sec": 9.0, "integrated_lufs": -16.0, "true_peak_dbfs": 1.2},
                "video_signals": {"black_ratio_pct": 25.0, "black_max_sec": 4.0},
            }
            with mock.patch("videogen.course_studio.review_gate.analyze_media_signals", return_value=bad_signals):
                rep = review_lecture(lec, sb, art, run_signals=True)
            self.assertEqual(rep["verdict"], "fail")
            cats = {f["category"] for f in rep["findings"] if f["severity"] == "error"}
            self.assertTrue({"audio", "video", "accuracy"}.issubset(cats))

            # Store blocks approval while FAIL
            store = ReviewGateStore.load(t / "review_gate.json", course_id="mini")
            store.set_audit("l01", rep)
            store.save()
            with self.assertRaises(ValueError):
                store.set_human_signoff("l01", status="approved", checks={"facts_verified": True, "audio_checked": True, "video_checked": True, "learning_flow_ok": True})

            # Passing audit requires ALL 4 checkboxes to approve; changed fingerprint resets stale approval
            pass_audit = {**rep, "verdict": "pass", "errors_count": 0, "fingerprint": "fp1"}
            store.set_audit("l01", pass_audit)
            with self.assertRaises(ValueError):
                store.set_human_signoff("l01", status="approved", checks={"facts_verified": True})
            approved = store.set_human_signoff(
                "l01",
                status="approved",
                checks={"facts_verified": True, "audio_checked": True, "video_checked": True, "learning_flow_ok": True},
                reviewer="ayush",
            )
            self.assertEqual(approved["human"]["status"], "approved")
            reset_entry = store.set_audit("l01", {**pass_audit, "fingerprint": "fp2"})
            self.assertEqual(reset_entry["human"]["status"], "pending")

            # Verify workflow blocks upload when review_gate verdict is FAIL
            manifests_dir = t / "manifests"
            courses_dir = t / "courses"
            lib_dir = t / "lib"
            bundles_dir = t / "bundles"
            manifests_dir.mkdir()
            (courses_dir / "mini" / "l01").mkdir(parents=True)
            (lib_dir / "mini" / "l01").mkdir(parents=True)
            (lib_dir / "mini" / "l01" / "video_1080p.mp4").write_bytes(b"mp4")
            (manifests_dir / "mini.yaml").write_text(
                "course:\n  id: mini\n  title: Mini\nsections:\n  - id: s0\n    title: Intro\n    lectures:\n      - id: l01\n        slug: one\n        title: One\n",
                encoding="utf-8",
            )
            (courses_dir / "mini" / "l01" / "storyboard.json").write_text(
                json.dumps({"lecture_id": "l01", "title": "One", "scenes": [{"id": "s1", "kind": "title_hook", "title": "Hi", "narration": "Short voiced lecture covering Java twenty five cleanly."}]}),
                encoding="utf-8",
            )
            rg_store = ReviewGateStore.load(lib_dir / "mini" / "review_gate.json", course_id="mini")
            rg_store.set_audit("l01", rep)
            rg_store.save()

            fake_pub = mock.MagicMock()
            fake_pub.configured.return_value = True
            fake_seg = AudioSegment(scene_id="s1", path=None, duration_sec=5.0, source="edge_tts")
            with mock.patch("videogen.course_studio.workflow.synthesize_lecture_audio", return_value=[fake_seg]), \
                 mock.patch("videogen.course_studio.workflow.get_publisher", return_value=fake_pub):
                run_course_pipeline(
                    manifests_dir / "mini.yaml",
                    courses_dir=courses_dir,
                    library_root=lib_dir,
                    bundles_dir=bundles_dir,
                    auto_approve=True,
                    publish_targets=["youtube"],
                )
            self.assertEqual(fake_pub.publish_lecture.call_count, 0)

            # Verify dashboard GET /api/review-gate + POST /api/review-gate validation
            srv = serve_dashboard(
                host="127.0.0.1",
                port=0,
                manifests_dir=manifests_dir,
                courses_dir=courses_dir,
                library_root=lib_dir,
                bundles_dir=bundles_dir,
            )
            port = srv.server_address[1]
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()
            try:
                with urlopen(f"http://127.0.0.1:{port}/api/review-gate", timeout=5) as resp:
                    rg_api = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(rg_api["courses"][0]["summary"]["fail"], 1)
                bad_approve = Request(
                    f"http://127.0.0.1:{port}/api/review-gate",
                    data=json.dumps({"course_id": "mini", "lecture_id": "l01", "status": "approved", "checks": {"facts_verified": True, "audio_checked": True, "video_checked": True, "learning_flow_ok": True}}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(HTTPError) as ctx:
                    urlopen(bad_approve, timeout=5)
                self.assertEqual(ctx.exception.code, 400)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_autonomous_multi_portal_discovery_caps_isolation_and_vimeo_thinkific_embed(self) -> None:
        from videogen.course_studio.publishers.base import CourseRemoteRef, PublishResult
        from videogen.course_studio.tts import AudioSegment
        from videogen.course_studio.workflow import (
            is_haltable_publish_error,
            parse_upload_caps,
            resolve_publish_targets,
            run_course_pipeline,
        )

        # Ordering guarantees vimeo runs before thinkific
        ordered = resolve_publish_targets(["thinkific", "youtube", "vimeo"])
        self.assertEqual(ordered, ["youtube", "vimeo", "thinkific"])

        # Auto-discovery picks only configured platforms in safe order
        def fake_pub_for(name: str):
            m = mock.MagicMock()
            m.configured.return_value = name in ("udemy_bundle", "vimeo", "thinkific")
            return m

        with mock.patch("videogen.course_studio.workflow.get_publisher", side_effect=fake_pub_for):
            self.assertEqual(resolve_publish_targets(["auto"]), ["udemy_bundle", "vimeo", "thinkific"])

        self.assertTrue(is_haltable_publish_error("HttpError 400 uploadLimitExceeded"))
        self.assertTrue(is_haltable_publish_error("HTTP 429 Too Many Requests"))
        self.assertTrue(is_haltable_publish_error("invalid_grant"))
        self.assertFalse(is_haltable_publish_error("temporary network blip"))

        with mock.patch.dict("os.environ", {"COURSE_YOUTUBE_DAILY_LIMIT": "6"}):
            caps = parse_upload_caps("vimeo=3")
            self.assertEqual(caps, {"youtube": 6, "vimeo": 3})

        # Fault isolation + Vimeo->Thinkific embed wiring across two lectures
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            courses_dir = t / "courses"
            lib_dir = t / "lib"
            bundles_dir = t / "bundles"
            for lid in ("l01", "l02"):
                (courses_dir / "mini" / lid).mkdir(parents=True)
                (lib_dir / "mini" / lid).mkdir(parents=True)
                (lib_dir / "mini" / lid / "video_1080p.mp4").write_bytes(b"mp4")
                (courses_dir / "mini" / lid / "storyboard.json").write_text(
                    json.dumps({"lecture_id": lid, "title": f"Lec {lid}", "scenes": [{"id": "s1", "kind": "title_hook", "title": "Hi", "narration": "Voiced lecture covering modern Java twenty five features cleanly."}]}),
                    encoding="utf-8",
                )
            manifest = t / "mini.yaml"
            manifest.write_text(
                "course:\n  id: mini\n  title: Mini\nsections:\n  - id: s0\n    title: Intro\n    lectures:\n"
                "      - id: l01\n        slug: one\n        title: One\n"
                "      - id: l02\n        slug: two\n        title: Two\n",
                encoding="utf-8",
            )

            yt_pub = mock.MagicMock()
            yt_pub.configured.return_value = True
            yt_pub.sync_course_structure.return_value = CourseRemoteRef(platform="youtube", course_id="mini", remote_course_id="PL1")
            yt_pub.publish_lecture.side_effect = RuntimeError("HttpError 400 uploadLimitExceeded")

            vimeo_pub = mock.MagicMock()
            vimeo_pub.configured.return_value = True
            vimeo_pub.sync_course_structure.return_value = CourseRemoteRef(platform="vimeo", course_id="mini", remote_course_id="PR1")
            vimeo_pub.publish_lecture.side_effect = lambda c, a, r, **kw: PublishResult(
                platform="vimeo", lecture_id=a.lecture.id, status="published", remote_id=f"VM_{a.lecture.id}", remote_url=f"https://vimeo.com/VM_{a.lecture.id}"
            )

            thinkific_embeds: list[str] = []
            think_pub = mock.MagicMock()
            think_pub.configured.return_value = True
            think_pub.sync_course_structure.return_value = CourseRemoteRef(platform="thinkific", course_id="mini", remote_course_id="TH1")

            def think_publish(c, a, r, **kw):
                thinkific_embeds.append(kw.get("embed_url", ""))
                return PublishResult(platform="thinkific", lecture_id=a.lecture.id, status="published", remote_id=f"TH_{a.lecture.id}", remote_url=f"https://example.thinkific.com/{a.lecture.id}")

            think_pub.publish_lecture.side_effect = think_publish

            pubs = {"youtube": yt_pub, "vimeo": vimeo_pub, "thinkific": think_pub}
            fake_seg = AudioSegment(scene_id="s1", path=None, duration_sec=5.0, source="edge_tts")
            halted: set[str] = set()
            counts: dict[str, int] = {}
            with mock.patch("videogen.course_studio.workflow.synthesize_lecture_audio", return_value=[fake_seg]), \
                 mock.patch("videogen.course_studio.workflow.get_publisher", side_effect=lambda name: pubs[name]):
                run_course_pipeline(
                    manifest,
                    courses_dir=courses_dir,
                    library_root=lib_dir,
                    bundles_dir=bundles_dir,
                    auto_approve=True,
                    publish_targets=["youtube", "vimeo", "thinkific"],
                    halted_targets=halted,
                    upload_counts=counts,
                    max_uploads_per_target={"vimeo": 1},
                )
            # YouTube paused after 1st failure; Vimeo capped at 1; Thinkific STILL got l01 Vimeo embed URL!
            self.assertIn("youtube", halted)
            self.assertIn("vimeo", halted)
            self.assertEqual(yt_pub.publish_lecture.call_count, 1)
            self.assertEqual(vimeo_pub.publish_lecture.call_count, 1)
            self.assertEqual(counts.get("vimeo"), 1)
            self.assertIn("https://player.vimeo.com/video/VM_l01", thinkific_embeds)

    def test_course2_has_all_32_quizzes_and_covers_are_text_free(self) -> None:
        import xml.etree.ElementTree as ET
        from videogen.course_studio.covers import generate_course_cover

        c2 = load_manifest(REPO_ROOT / "config" / "courses" / "java_scratch_25_27.yaml")
        for lec in c2.all_lectures():
            src_course = lec.source_course or c2.id
            src_lec = lec.source_lecture or lec.id
            qpath = REPO_ROOT / "courses" / src_course / src_lec / "quiz.json"
            self.assertTrue(qpath.is_file(), f"Missing quiz.json for {lec.id} ({qpath})")
            data = json.loads(qpath.read_text(encoding="utf-8-sig"))
            qs = data if isinstance(data, list) else data.get("questions", [])
            self.assertGreaterEqual(len(qs), 1, f"Empty quiz.json for {lec.id}")
            for q in qs:
                self.assertTrue(str(q.get("explanation", "")).strip())

        with tempfile.TemporaryDirectory() as tmp:
            for cid in ("java-upgrade-25-27", "java-scratch-25-27"):
                svg_path, _ = generate_course_cover(cid, Path(tmp) / cid, render_png=False)
                raw = svg_path.read_text(encoding="utf-8")
                root = ET.fromstring(raw)
                text_nodes = [el for el in root.iter() if el.tag.endswith("text")]
                self.assertEqual(text_nodes, [], f"Udemy cover {cid} must contain zero <text> nodes")

    def test_broadcast_captions_srt_vtt_and_transcript(self) -> None:
        from videogen.course_studio.captions import build_caption_cues, render_srt_cues, render_transcript, render_vtt_cues
        from videogen.course_studio.tts import AudioSegment

        sb = load_storyboard(PILOT_DIR / "storyboard.json")
        segs = [AudioSegment(scene_id=s.id, path=None, duration_sec=max(6.0, len(s.narration.split()) * 0.4), source="edge_tts") for s in sb.scenes]
        cues = build_caption_cues(sb, segs)
        self.assertGreater(len(cues), len(sb.scenes), "Long narration should split into multiple short readable cues")
        prev_end = 0.0
        for c in cues:
            self.assertLessEqual(len(c.lines), 2)
            for ln in c.lines:
                self.assertLessEqual(len(ln), 42, f"Line exceeds 42 chars: {ln}")
            self.assertGreaterEqual(c.start_sec + 0.001, prev_end)
            self.assertGreater(c.end_sec, c.start_sec)
            prev_end = c.end_sec
        srt_text = render_srt_cues(sb, segs)
        vtt_text = render_vtt_cues(sb, segs)
        txt_text = render_transcript(sb, segs)
        self.assertIn("-->", srt_text)
        self.assertTrue(vtt_text.startswith("WEBVTT\n\n"))
        self.assertIn("[00:00]", txt_text)

    def test_platform_economics_india_gumroad_vs_udemy(self) -> None:
        from videogen.course_studio.economics import calculate_economics

        eco = calculate_economics(list_price_inr=1000.0, discount_pct=50.0, monthly_sales=10, fx_usd_inr=84.0, country="IN")
        self.assertEqual(eco["buyer_price_inr"], 500.0)
        by_id = {p["id"]: p for p in eco["platforms"]}
        # Udemy coupon nets 97% (₹485)
        self.assertAlmostEqual(by_id["udemy_coupon"]["net_per_sale_inr"], 485.0, places=1)
        self.assertEqual(by_id["udemy_coupon"]["net_pct"], 97.0)
        # Gumroad direct India = 12.9% + $0.80 (~₹131.70 fee on ₹500 -> ~₹368.30 / 73.7% net) + PayPal warning
        self.assertLess(by_id["gumroad_direct"]["net_pct"], 75.0)
        self.assertTrue(any("PayPal" in w for w in by_id["gumroad_direct"]["warnings"]))
        self.assertTrue(any("0.80" in w for w in by_id["gumroad_direct"]["warnings"]))
        self.assertEqual(by_id["gumroad_direct"]["min_payout_usd"], 10.0)
        self.assertIn("topmate_india", by_id)
        self.assertIn("payhip", by_id)
        mkt_names = {m["name"] for m in eco["additional_marketplaces"]}
        self.assertTrue(any("LinkedIn Learning" in n for n in mkt_names))
        self.assertTrue(any("Topmate" in n for n in mkt_names))
        self.assertEqual(eco["best_overall"], "udemy_coupon")
        self.assertEqual(by_id["udemy_coupon"]["decision"], "PUBLISH_NOW")
        self.assertEqual(by_id["vimeo_thinkific"]["decision"], "SKIP_FOR_NOW")
        # Own-audience mode: Moodle has highest net/sale; overtakes Udemy at high volume (100 sales/mo @ ₹2,000)
        own = calculate_economics(list_price_inr=2000.0, discount_pct=0.0, monthly_sales=30, fx_usd_inr=84.0, country="IN", audience_mode="own_audience")
        self.assertEqual(own["best_direct"], "moodle")
        self.assertTrue(all(p["publish_how"] for p in own["platforms"]))
        own_scale = calculate_economics(list_price_inr=2000.0, discount_pct=0.0, monthly_sales=200, fx_usd_inr=84.0, country="IN", audience_mode="own_audience")
        self.assertEqual(own_scale["best_overall"], "moodle")

    def test_gumroad_four_step_multipart_upload_and_per_course_ids(self) -> None:
        from videogen.course_studio.manifest import CourseManifest, Lecture, LectureArtifact, Section, VoiceConfig
        from videogen.course_studio.publishers.base import CourseRemoteRef
        from videogen.course_studio.publishers.gumroad import GumroadPublisher

        with mock.patch.dict(
            "os.environ",
            {
                "GUMROAD_ACCESS_TOKEN": "tok_secret",
                "GUMROAD_PRODUCT_ID": "DEFAULT_PID",
                "GUMROAD_PRODUCT_ID_JAVA_UPGRADE_25_27": "UPGRADE_PID",
            },
            clear=False,
        ):
            pub = GumroadPublisher()
            self.assertTrue(pub.configured())
            self.assertEqual(pub.resolve_product_id("java-upgrade-25-27"), "UPGRADE_PID")
            self.assertEqual(pub.resolve_product_id("java-scratch-25-27"), "DEFAULT_PID")

            with tempfile.TemporaryDirectory() as tmp:
                t = Path(tmp)
                video = t / "video_1080p.mp4"
                video.write_bytes(b"FAKE_MP4_DATA")
                srt = t / "captions_en.srt"
                srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHi\n", encoding="utf-8")
                lec = Lecture(id="f00-l01", slug="intro", title="Intro", section_id="f00", section_index=0, lecture_index=1)
                course = CourseManifest(
                    id="java-scratch-25-27",
                    title="Scratch",
                    subtitle="",
                    description="",
                    language="en",
                    audience="beginner",
                    jdk_baseline="25",
                    jdk_latest="27",
                    ai_assisted=True,
                    ai_disclosure="",
                    repo_url="",
                    voice=VoiceConfig(),
                    requirements=(),
                    learning_objectives=(),
                    targets=(),
                    sections=(Section(id="f00", title="Start", index=0, lectures=(lec,)),),
                )
                art = LectureArtifact(lecture=lec, directory=t, video=video, captions_srt=srt)
                ref = CourseRemoteRef(platform="gumroad", course_id=course.id, remote_course_id="SCRATCH_PID")

                calls: list[tuple[str, str]] = []
                put_jsons: list[dict] = []

                def fake_post(url, **kw):
                    calls.append(("POST", url))
                    resp = mock.MagicMock(ok=True, status_code=200)
                    if url.endswith("/files/presign"):
                        resp.json.return_value = {
                            "success": True,
                            "upload_id": "UID1",
                            "key": "attachments/k/test.mp4",
                            "file_url": "https://s3.amazonaws.com/gumroad/test.mp4",
                            "parts": [{"part_number": 1, "presigned_url": "https://s3.upload/p1"}],
                        }
                    else:
                        resp.json.return_value = {"success": True, "file_url": "https://s3.amazonaws.com/gumroad/final.mp4"}
                    return resp

                def fake_put(url, **kw):
                    calls.append(("PUT", url))
                    if "json" in kw:
                        put_jsons.append(kw["json"])
                    resp = mock.MagicMock(ok=True, status_code=200, headers={"ETag": '"etag1"'})
                    resp.json.return_value = {
                        "success": True,
                        "product": {
                            "files": [
                                {"id": "OLD_ID", "name": "old.mp4"},
                                {"id": "NEW_ID", "name": "00-01-intro.mp4"},
                            ]
                        },
                    }
                    return resp

                def fake_get(url, **kw):
                    calls.append(("GET", url))
                    resp = mock.MagicMock(ok=True, status_code=200)
                    resp.json.return_value = {
                        "success": True,
                        "product": {
                            "files": [
                                {"id": "OLD_ID", "url": "https://files.gumroad.com/signed?verify=xyz", "name": "old.mp4"}
                            ]
                        },
                    }
                    return resp

                with mock.patch("videogen.course_studio.publishers.gumroad.requests.post", side_effect=fake_post), \
                     mock.patch("videogen.course_studio.publishers.gumroad.requests.put", side_effect=fake_put), \
                     mock.patch("videogen.course_studio.publishers.gumroad.requests.get", side_effect=fake_get):
                    res = pub.publish_lecture(course, art, ref, dry_run=False)

                self.assertEqual(res.status, "published")
                self.assertEqual(res.remote_url, "https://s3.amazonaws.com/gumroad/final.mp4")
                # Existing signed files.gumroad.com URL MUST NOT be re-sent; pass existing id instead
                self.assertEqual(
                    put_jsons[0]["files"],
                    [
                        {"id": "OLD_ID", "name": "old.mp4"},
                        {"url": "https://s3.amazonaws.com/gumroad/final.mp4", "name": "00-01-intro.mp4"},
                    ],
                )
                self.assertEqual(
                    calls,
                    [
                        ("POST", "https://api.gumroad.com/v2/files/presign"),
                        ("PUT", "https://s3.upload/p1"),
                        ("POST", "https://api.gumroad.com/v2/files/complete"),
                        ("GET", "https://api.gumroad.com/v2/products/SCRATCH_PID"),
                        ("PUT", "https://api.gumroad.com/v2/products/SCRATCH_PID"),
                    ],
                )

                # HTTP 200 with {"success": false} MUST raise (never silently drop attachments)
                bad_resp = mock.MagicMock(ok=True, status_code=200, text='{"success":false,"message":"File URLs invalid"}')
                bad_resp.json.return_value = {"success": False, "message": "File URLs invalid"}
                with self.assertRaises(RuntimeError) as ctx:
                    pub._check_response(bad_resp, "Gumroad product attach")
                self.assertIn("File URLs invalid", str(ctx.exception))

    def test_workflow_pauses_youtube_after_upload_limit_exceeded(self) -> None:
        from videogen.course_studio.publishers.base import CourseRemoteRef
        from videogen.course_studio.tts import AudioSegment
        from videogen.course_studio.workflow import run_course_pipeline

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            courses_dir = t / "courses"
            lib_dir = t / "lib"
            bundles_dir = t / "bundles"
            for lid in ("l01", "l02"):
                d = courses_dir / "mini" / lid
                d.mkdir(parents=True)
                (d / "storyboard.json").write_text(
                    json.dumps({
                        "lecture_id": lid,
                        "title": f"Lecture {lid}",
                        "scenes": [{"id": "s1", "kind": "title_hook", "title": "Hi", "narration": "Short voiced lecture covering Java twenty five cleanly."}],
                    }),
                    encoding="utf-8",
                )
                mp4_dir = lib_dir / "mini" / lid
                mp4_dir.mkdir(parents=True)
                (mp4_dir / "video_1080p.mp4").write_bytes(b"mp4")

            manifest = t / "mini.yaml"
            manifest.write_text(
                "course:\n  id: mini\n  title: Mini\nsections:\n  - id: s0\n    title: Intro\n    lectures:\n"
                "      - id: l01\n        slug: one\n        title: One\n"
                "      - id: l02\n        slug: two\n        title: Two\n",
                encoding="utf-8",
            )
            fake_pub = mock.MagicMock()
            fake_pub.configured.return_value = True
            fake_pub.sync_course_structure.return_value = CourseRemoteRef(platform="youtube", course_id="mini", remote_course_id="PL1")
            fake_pub.publish_lecture.side_effect = RuntimeError("HttpError 400 uploadLimitExceeded")

            fake_seg = AudioSegment(scene_id="s1", path=None, duration_sec=5.0, source="edge_tts")
            with mock.patch("videogen.course_studio.workflow.synthesize_lecture_audio", return_value=[fake_seg]), \
                 mock.patch("videogen.course_studio.workflow.get_publisher", side_effect=lambda name: fake_pub if name == "youtube" else mock.MagicMock(publish_lecture=lambda *a, **k: mock.MagicMock(status="published", remote_id="u", remote_url="u"))):
                res = run_course_pipeline(
                    manifest,
                    courses_dir=courses_dir,
                    library_root=lib_dir,
                    bundles_dir=bundles_dir,
                    auto_approve=True,
                    publish_targets=["youtube"],
                )
            # Only l01 should attempt upload; l02 must be skipped cleanly for the rest of the run
            self.assertEqual(fake_pub.publish_lecture.call_count, 1)
            self.assertEqual(res["counts"].get("bundle_ready"), 2)

    def test_cmd_publish_defaults_ledger_to_library_dir(self) -> None:
        import argparse
        from videogen.course_studio.cli import _cmd_publish
        from videogen.course_studio.publishers.base import CourseRemoteRef, PublishResult

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            cwd_dir = t / "cwd"
            cwd_dir.mkdir()
            lib_dir = t / "custom_lib" / "mini"
            lec_dir = lib_dir / "l01"
            lec_dir.mkdir(parents=True)
            (lec_dir / "video_1080p.mp4").write_bytes(b"mp4")
            (lec_dir / "captions_en.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nHi\n", encoding="utf-8")
            manifest = t / "mini.yaml"
            manifest.write_text(
                "course:\n  id: mini\n  title: Mini\nsections:\n  - id: s0\n    title: Intro\n    lectures:\n"
                "      - id: l01\n        slug: one\n        title: One\n",
                encoding="utf-8",
            )
            fake_pub = mock.MagicMock()
            fake_pub.configured.return_value = True
            fake_pub.sync_course_structure.return_value = CourseRemoteRef(platform="gumroad", course_id="mini", remote_course_id="PID1")
            fake_pub.publish_lecture.return_value = PublishResult(
                platform="gumroad", lecture_id="l01", status="published", remote_id="R1", remote_url="https://example/r1"
            )
            args = argparse.Namespace(
                manifest=str(manifest),
                library_dir=str(lib_dir),
                ledger=None,
                target="gumroad",
                lecture=None,
                dry_run=False,
                force=False,
                sync_structure=False,
            )
            with mock.patch("videogen.course_studio.cli.get_publisher", return_value=fake_pub):
                with self.assertRaises(SystemExit) as ctx:
                    import os
                    prev = os.getcwd()
                    os.chdir(cwd_dir)
                    try:
                        _cmd_publish(args)
                    finally:
                        os.chdir(prev)
            self.assertEqual(ctx.exception.code, 0)
            self.assertTrue((lib_dir / "publish_ledger.json").is_file())
            self.assertFalse((cwd_dir / "data" / "courses" / "mini" / "publish_ledger.json").exists())


if __name__ == "__main__":
    unittest.main()
