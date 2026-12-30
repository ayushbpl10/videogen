"""Automated course lifecycle orchestrator:
planned -> authored -> built -> rendered -> qa_passed -> approved -> bundle_ready -> published.

Every transition is persisted in `<library_root>/<course_id>/workflow_state.json` with SHA-256
content hashes (so editing a storyboard invalidates stale approvals), automated review findings,
human reviewer sign-off, and exact blockers. Never fabricates missing MP4 renders or uploads.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .manifest import CourseManifest, Lecture, LectureArtifact, load_manifest, resolve_artifact
from .covers import generate_course_cover
from .publishers import CourseRemoteRef, PUBLISHERS, artifact_fingerprint, get_publisher
from .publishers.udemy_bundle import UdemyBundlePublisher, export_quiz_csv
from .qa import check_course, check_lecture
from .render_local import missing_render_tools, render_lecture_mp4
from .renderer import build_lecture_package, render_course_index
from .review_gate import ReviewGateStore
from .state import PublishLedger, file_sha256
from .storyboard import Storyboard, load_storyboard
from .tts import synthesize_lecture_audio

WORKFLOW_STATES = (
    "planned",
    "authored",
    "built",
    "rendered",
    "qa_passed",
    "review_needed",
    "approved",
    "bundle_ready",
    "published",
    "blocked",
)

STATE_RANK = {
    "planned": 0,
    "authored": 1,
    "built": 2,
    "rendered": 3,
    "qa_passed": 4,
    "review_needed": 2,
    "blocked": 1,
    "approved": 5,
    "bundle_ready": 6,
    "published": 7,
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tools_available_for_render() -> list[str]:
    return missing_render_tools()


@dataclass
class WorkflowStore:
    path: Path
    data: dict[str, Any] = field(default_factory=lambda: {"version": 1, "course_id": "", "updated_at": "", "lectures": {}})

    @classmethod
    def load(cls, path: Path, course_id: str = "") -> "WorkflowStore":
        if not path.is_file():
            return cls(path=path, data={"version": 1, "course_id": course_id, "updated_at": _now(), "lectures": {}})
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        raw.setdefault("version", 1)
        raw.setdefault("course_id", course_id)
        raw.setdefault("lectures", {})
        return cls(path=path, data=raw)

    def save(self) -> None:
        self.data["updated_at"] = _now()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, sort_keys=True, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def get(self, lecture_id: str) -> dict[str, Any]:
        return dict(self.data["lectures"].get(lecture_id) or {})

    def set(self, lecture_id: str, entry: dict[str, Any]) -> None:
        entry = {**entry, "updated_at": _now()}
        self.data["lectures"][lecture_id] = entry


def auto_review_lecture(
    lecture: Lecture,
    sb: Storyboard | None,
    artifact: LectureArtifact,
    *,
    run_ffprobe: bool = True,
) -> tuple[list[str], list[str]]:
    """Run automated editorial + technical review on a single lecture."""
    errors: list[str] = []
    warnings: list[str] = []

    if sb is None:
        return ["Missing storyboard.json"], warnings

    # Editorial / content quality checks
    if not sb.scenes:
        errors.append("Storyboard has zero scenes")
    for s in sb.scenes:
        words = len(s.narration.split())
        if words < 8:
            warnings.append(f"Scene '{s.id}' narration is very short ({words} words)")
        upper_blob = f"{s.title} {s.narration} {s.callout}".upper()
        for token in ("TODO", "FIXME", "LOREM IPSUM", "TBD"):
            if token in upper_blob:
                errors.append(f"Scene '{s.id}' contains placeholder text '{token}'")

    if lecture.feature_stage in ("preview", "incubator") and not any(s.references for s in sb.scenes) and not lecture.references:
        errors.append(f"{lecture.feature_stage} feature lecture must cite at least one official OpenJDK JEP reference")

    # SVG XML integrity checks
    slides_dir = artifact.directory / "slides"
    if not slides_dir.is_dir():
        errors.append("Missing rendered slides/ directory")
    else:
        svgs = sorted(slides_dir.glob("*.svg"))
        if len(svgs) != len(sb.scenes):
            errors.append(f"Slide count mismatch: {len(svgs)} SVGs vs {len(sb.scenes)} scenes")
        for svg in svgs:
            try:
                ET.fromstring(svg.read_text(encoding="utf-8"))
            except ET.ParseError as exc:
                errors.append(f"Invalid SVG XML in {svg.name}: {exc}")

    thumb_svg = artifact.directory / "thumbnail_1280x720.svg"
    if thumb_svg.is_file():
        try:
            ET.fromstring(thumb_svg.read_text(encoding="utf-8"))
        except ET.ParseError as exc:
            errors.append(f"Invalid thumbnail SVG XML: {exc}")
    else:
        warnings.append("Missing thumbnail_1280x720.svg")

    # Quiz JSON validity check
    if artifact.quiz_json and artifact.quiz_json.is_file():
        try:
            qdata = json.loads(artifact.quiz_json.read_text(encoding="utf-8-sig"))
            questions = qdata if isinstance(qdata, list) else qdata.get("questions", [])
            if not questions:
                warnings.append("quiz.json contains 0 questions")
            for qi, q in enumerate(questions, start=1):
                opts = q.get("options") or []
                if len(opts) < 2:
                    errors.append(f"Quiz Q{qi} has fewer than 2 answer options")
                correct = str(q.get("correct", "")).strip()
                if correct.isdigit() and not (1 <= int(correct) <= len(opts)):
                    errors.append(f"Quiz Q{qi} correct answer index {correct} out of range (1..{len(opts)})")
        except Exception as exc:
            errors.append(f"Invalid quiz.json: {exc}")
    else:
        warnings.append("No quiz.json found (recommended for Udemy Practice Tests)")

    # Technical A/V QA checks (only hard-fail missing MP4 if MP4 was expected; otherwise warn as pending render)
    qa_rep = check_lecture(artifact, run_ffprobe=run_ffprobe)
    for err in qa_rep.errors:
        if err == "Missing required artifact: video_1080p.mp4":
            warnings.append("MP4 video not rendered yet (requires rsvg-convert + ffmpeg)")
        else:
            errors.append(err)
    warnings.extend(qa_rep.warnings)
    return errors, warnings


def write_review_report(course: CourseManifest, store: WorkflowStore, out_path: Path, counts: dict[str, int]) -> Path:
    lines = [
        f"# Automated Review Report — {course.title}",
        "",
        f"> **Course ID:** `{course.id}` · **Updated:** `{store.data.get('updated_at', '')}`",
        "",
        "## State Summary",
    ]
    for st, cnt in sorted(counts.items()):
        lines.append(f"- **{st}:** {cnt}")
    lines.extend(["", "## Per-Lecture Status & Review Findings", ""])
    for sec in course.sections:
        lines.append(f"### Section {sec.index}: {sec.title}")
        for lec in sec.lectures:
            e = store.get(lec.id)
            st = e.get("status", "planned")
            errs = e.get("errors") or []
            warns = e.get("warnings") or []
            blockers = e.get("blockers") or []
            lines.append(f"- **`{lec.id}`** [{st}] — {lec.title}")
            for x in errs:
                lines.append(f"  - ERROR: {x}")
            for x in blockers:
                lines.append(f"  - BLOCKER: {x}")
            if warns:
                lines.append(f"  - Warnings ({len(warns)}): " + "; ".join(warns[:3]) + (" ..." if len(warns) > 3 else ""))
        lines.append("")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return out_path


def approve_lecture(
    store: WorkflowStore,
    lecture_id: str,
    *,
    reviewer: str = "manual",
    note: str = "",
) -> dict[str, Any]:
    entry = store.get(lecture_id)
    if not entry:
        raise KeyError(f"Lecture '{lecture_id}' has no workflow state yet; run automate first")
    if entry.get("errors"):
        raise ValueError(f"Cannot approve '{lecture_id}' with unresolved errors: {entry['errors']}")
    entry["status"] = "approved"
    entry["approved_by"] = reviewer
    entry["approved_at"] = _now()
    entry["review_note"] = note
    store.set(lecture_id, entry)
    store.save()
    return entry


def reject_lecture(
    store: WorkflowStore,
    lecture_id: str,
    *,
    reviewer: str = "manual",
    note: str,
) -> dict[str, Any]:
    entry = store.get(lecture_id)
    if not entry:
        raise KeyError(f"Lecture '{lecture_id}' has no workflow state yet")
    entry["status"] = "review_needed"
    entry["approved_by"] = ""
    entry["rejected_by"] = reviewer
    entry["review_note"] = note
    store.set(lecture_id, entry)
    store.save()
    return entry


# Safe dependency order so Vimeo video IDs exist in publish_ledger.json before Thinkific embeds them.
PUBLISH_ORDER: tuple[str, ...] = (
    "udemy_bundle",
    "youtube",
    "vimeo",
    "thinkific",
    "teachable",
    "gumroad",
    "moodle",
)


def resolve_publish_targets(raw_targets: list[str] | None) -> list[str]:
    """Expand 'auto' to every currently configured platform in safe dependency order."""
    if not raw_targets:
        return []
    requested = [t.strip() for t in raw_targets if t.strip()]
    if "auto" in requested:
        discovered = [name for name in PUBLISH_ORDER if name in PUBLISHERS and get_publisher(name).configured()]
        for name in requested:
            if name != "auto" and name not in discovered:
                discovered.append(name)
        return discovered
    # Preserve dependency order while keeping caller's explicit targets
    ordered = [name for name in PUBLISH_ORDER if name in requested]
    for name in requested:
        if name not in ordered:
            ordered.append(name)
    return ordered


def is_haltable_publish_error(err_text: str) -> bool:
    """True when an API error means the portal should pause for the rest of this run."""
    low = err_text.lower()
    markers = (
        "uploadlimitexceeded",
        "quotaexceeded",
        "ratelimit",
        "rate limit",
        "too many requests",
        "http 429",
        "httperror 429",
        "status 429",
        "(429)",
        "invalid_grant",
        "unauthorized",
        "(401)",
        "http 401",
    )
    return any(m in low for m in markers)


def parse_upload_caps(raw: str = "") -> dict[str, int]:
    """Load per-platform upload caps per run from CLI string ('youtube=8,vimeo=10') or env vars."""
    caps: dict[str, int] = {}
    yt_env = os.getenv("COURSE_YOUTUBE_DAILY_LIMIT", "").strip()
    if yt_env.isdigit() and int(yt_env) > 0:
        caps["youtube"] = int(yt_env)
    default_env = os.getenv("COURSE_MAX_UPLOADS_PER_TARGET", "").strip()
    if default_env.isdigit() and int(default_env) > 0:
        for name in PUBLISH_ORDER:
            if name != "udemy_bundle":
                caps.setdefault(name, int(default_env))
    if raw:
        for part in raw.split(","):
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            k = k.strip()
            v = v.strip()
            if k and v.isdigit() and int(v) > 0:
                caps[k] = int(v)
    return caps


def run_course_pipeline(
    manifest_path: str | Path,
    *,
    courses_dir: Path = Path("courses"),
    library_root: Path = Path("data/courses"),
    bundles_dir: Path = Path("data/bundles"),
    tts_provider: str = "estimate",
    render: bool = False,
    auto_approve: bool = False,
    publish_targets: list[str] | None = None,
    dry_run: bool = False,
    force: bool = False,
    section_filter: set[str] | None = None,
    lecture_filter: str | None = None,
    require_human_signoff: bool = False,
    halted_targets: set[str] | None = None,
    upload_counts: dict[str, int] | None = None,
    max_uploads_per_target: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Run the full automated lifecycle for one course and persist exact status per lecture."""
    course = load_manifest(manifest_path)
    course_lib = library_root / course.id
    review_store = ReviewGateStore.load(course_lib / "review_gate.json", course_id=course.id)
    store = WorkflowStore.load(course_lib / "workflow_state.json", course_id=course.id)
    ledger = PublishLedger.load(course_lib / "publish_ledger.json")
    course_qa = check_course(course)
    resolved_targets = resolve_publish_targets(publish_targets)

    missing_render_tools = _tools_available_for_render()
    udemy_pub = UdemyBundlePublisher(bundle_root=bundles_dir)
    udemy_ref = udemy_pub.sync_course_structure(course, dry_run=dry_run)
    udemy_out = Path(udemy_ref.remote_course_id)
    if not dry_run:
        cover_svg, cover_png = generate_course_cover(course.id, course_lib, render_png=render)
        if cover_png and cover_png.is_file():
            shutil.copy2(cover_png, udemy_out / "course_cover.png")
        shutil.copy2(cover_svg, udemy_out / "course_cover.svg")

    index_sections: list[tuple[int, str, list[dict[str, object]]]] = []
    counts: dict[str, int] = {}
    halted = halted_targets if halted_targets is not None else set()
    uploaded = upload_counts if upload_counts is not None else {}
    caps = max_uploads_per_target if max_uploads_per_target is not None else {}

    for sec in course.sections:
        if section_filter and sec.id not in section_filter:
            continue
        sec_items: list[dict[str, object]] = []
        for lec in sec.lectures:
            if lecture_filter and lec.id != lecture_filter:
                continue
            prev = store.get(lec.id)
            src_course = lec.source_course or course.id
            src_lec = lec.source_lecture or lec.id
            src_dir = courses_dir / src_course / src_lec
            sb_path = src_dir / "storyboard.json"
            out_dir = course_lib / lec.id

            blockers: list[str] = []
            if not sb_path.is_file():
                store.set(lec.id, {
                    "status": "planned",
                    "errors": [f"Missing storyboard: {sb_path}"],
                    "warnings": [],
                    "blockers": ["author storyboard.json"],
                    "source_hash": "",
                })
                counts["planned"] = counts.get("planned", 0) + 1
                continue

            sb = load_storyboard(sb_path)
            sb_hash = file_sha256(sb_path)
            stale_approval = bool(prev.get("status") in ("approved", "bundle_ready", "published") and prev.get("source_hash") != sb_hash)

            code_dir = src_dir / "code" if (src_dir / "code").is_dir() else None
            quiz_json = src_dir / "quiz.json" if (src_dir / "quiz.json").is_file() else None
            human_override = out_dir / "narration.wav"
            if not human_override.is_file() and (src_dir / "narration.wav").is_file():
                human_override = src_dir / "narration.wav"

            segs = synthesize_lecture_audio(
                sb,
                out_dir,
                provider=tts_provider,
                human_override=human_override if human_override.is_file() else None,
            )
            res = build_lecture_package(sb, out_dir, code_dir=code_dir, quiz_json=quiz_json, segments=segs)
            n_slides = len(list(res.slides_dir.glob("*.svg")))

            # Stage: Render MP4 if requested and tools are present (cross-platform Windows + Linux!)
            video_mp4 = out_dir / "video_1080p.mp4"
            if render and (force or not video_mp4.is_file()):
                if missing_render_tools:
                    blockers.append(f"render tools missing: {', '.join(missing_render_tools)}")
                else:
                    try:
                        render_lecture_mp4(
                            out_dir,
                            durations=[seg.duration_sec for seg in segs],
                            scene_ids=[s.id for s in sb.scenes],
                        )
                    except Exception as exc:
                        blockers.append(f"render failed: {exc}")
                        print(f"[{lec.id}] RENDER FAILED: {exc}", flush=True)
            elif not video_mp4.is_file():
                if missing_render_tools:
                    blockers.append(f"MP4 pending (install {', '.join(missing_render_tools)} and run --render)")
                else:
                    blockers.append("MP4 pending (run with --render)")

            art = resolve_artifact(lec, course_lib)
            errors, warnings = auto_review_lecture(lec, sb, art, run_ffprobe=video_mp4.is_file())

            # Always export quiz CSV into Udemy bundle when quiz exists (ready even ahead of MP4!)
            if quiz_json and not dry_run:
                export_quiz_csv(quiz_json, udemy_out / "quizzes" / f"{lec.file_stem}-quiz.csv", domain=sec.id)

            # Determine lifecycle state cleanly
            if errors:
                status = "review_needed"
            elif prev.get("status") in ("approved", "bundle_ready", "published") and not stale_approval:
                status = prev["status"]
            elif auto_approve and not errors:
                status = "approved"
            elif video_mp4.is_file():
                status = "qa_passed"
            else:
                status = "built"

            # Promote approved + MP4-ready lectures into udemy_bundle -> bundle_ready
            if status == "approved" and video_mp4.is_file():
                udemy_res = udemy_pub.publish_lecture(course, art, udemy_ref, dry_run=dry_run)
                if udemy_res.status in ("published", "dry_run") and not dry_run:
                    status = "bundle_ready"
                    ledger.record_lecture(lec.id, "udemy_bundle", artifact_fingerprint(art), "published", udemy_res.remote_id, udemy_res.remote_url)
                    ledger.save()

            audio_source = segs[0].source if segs else "estimated"
            has_real_audio = audio_source not in ("estimated", "")
            if not has_real_audio:
                blockers.append("silent narration (TTS failed or estimate mode — do not publish until voiced)")
                print(f"[{lec.id}] SKIPPED publish: silent narration (audio_source={audio_source})", flush=True)

            # Review Gate check: never upload lectures failing the automated A/V/education gate,
            # and optionally require explicit human sign-off (all 4 checks verified).
            rg_entry = review_store.get(lec.id)
            rg_auto = rg_entry.get("auto") or {}
            rg_human = rg_entry.get("human") or {}
            review_gate_ok = True
            if rg_auto.get("verdict") == "fail":
                review_gate_ok = False
                blockers.append(f"review gate FAIL (score {rg_auto.get('score', 0)}/100; {rg_auto.get('errors_count', 0)} error(s))")
                print(f"[{lec.id}] BLOCKED publish: review gate FAIL ({rg_auto.get('score', 0)}/100)", flush=True)
            elif require_human_signoff and rg_human.get("status") != "approved":
                review_gate_ok = False
                blockers.append(f"human review sign-off required (current: {rg_human.get('status', 'pending')})")
                print(f"[{lec.id}] BLOCKED publish: awaiting human review sign-off", flush=True)

            # Publish to requested live API targets if configured & MP4 ready & REALLY voiced & gate passed!
            published_platforms = dict(prev.get("published_platforms") or {})
            if resolved_targets and video_mp4.is_file() and has_real_audio and review_gate_ok and status in ("approved", "bundle_ready", "published"):
                for target in resolved_targets:
                    if target == "udemy_bundle":
                        continue
                    if target in halted:
                        blockers.append(f"{target}: paused for rest of this run (limit/auth)")
                        continue
                    cap = caps.get(target, 0)
                    if cap > 0 and uploaded.get(target, 0) >= cap:
                        halted.add(target)
                        blockers.append(f"{target}: reached per-run upload cap ({cap})")
                        print(f"[{course.id}] PAUSED {target}: reached per-run upload cap ({cap})", flush=True)
                        continue
                    pub = get_publisher(target)
                    if not dry_run and not pub.configured():
                        blockers.append(f"{target}: not configured")
                        print(f"[{lec.id}] SKIPPED {target}: not configured", flush=True)
                        continue
                    try:
                        existing_ref = ledger.get_course_ref(course.id, target)
                        remote = CourseRemoteRef.from_dict(target, course.id, existing_ref) if existing_ref else pub.sync_course_structure(course, dry_run=dry_run)
                        if not existing_ref and not dry_run:
                            ledger.set_course_ref(course.id, target, remote.to_dict())
                            ledger.save()
                            print(f"[{course.id}] CREATED {target} course/playlist -> {remote.url or remote.remote_course_id}", flush=True)
                        fp = artifact_fingerprint(art)
                        if not force and not dry_run and not ledger.needs_upload(lec.id, target, fp):
                            published_platforms[target] = "published"
                            continue
                        embed_url = ""
                        if target == "thinkific":
                            vimeo_entry = ledger.get_lecture_entry(lec.id, "vimeo") or {}
                            if vimeo_entry.get("remote_id"):
                                embed_url = f"https://player.vimeo.com/video/{vimeo_entry['remote_id']}"
                        pres = pub.publish_lecture(course, art, remote, dry_run=dry_run, embed_url=embed_url)
                        if pres.status == "published" and not dry_run:
                            ledger.record_lecture(lec.id, target, fp, "published", pres.remote_id, pres.remote_url)
                            ledger.save()
                            published_platforms[target] = "published"
                            uploaded[target] = uploaded.get(target, 0) + 1
                            status = "published"
                            print(f"[{lec.id}] PUBLISHED {target} -> {pres.remote_url or pres.remote_id}", flush=True)
                    except Exception as exc:
                        err_text = str(exc)
                        blockers.append(f"{target}: {err_text}")
                        print(f"[{lec.id}] FAILED {target}: {err_text}", flush=True)
                        if is_haltable_publish_error(err_text):
                            halted.add(target)
                            print(f"[{course.id}] PAUSED {target} uploads for rest of this run (limit/auth hit); other portals continue!", flush=True)
                        if not dry_run:
                            ledger.record_lecture(lec.id, target, artifact_fingerprint(art), "failed", error=err_text)
                            ledger.save()
            elif resolved_targets:
                for target in resolved_targets:
                    if target == "udemy_bundle":
                        continue
                    pub = get_publisher(target)
                    if not pub.configured():
                        blockers.append(f"{target}: not configured")

            approved_by = "auto-qa" if (auto_approve and not errors and status in ("approved", "bundle_ready", "published")) else ("" if stale_approval else prev.get("approved_by", ""))
            store.set(lec.id, {
                "status": status,
                "source_hash": sb_hash,
                "errors": errors,
                "warnings": warnings,
                "blockers": blockers,
                "approved_by": approved_by,
                "review_note": prev.get("review_note", "") if not stale_approval else "Approval reset: storyboard changed",
                "published_platforms": published_platforms,
                "slides": n_slides,
                "audio_source": audio_source,
                "has_video": video_mp4.is_file(),
                "has_quiz": bool(quiz_json),
            })
            counts[status] = counts.get(status, 0) + 1

            sec_items.append({
                "id": lec.id,
                "title": lec.title,
                "badge": lec.stage_badge,
                "stage": lec.feature_stage,
                "slides": n_slides,
                "duration_sec": res.total_duration_sec,
                "has_code": bool(res.code_zip),
                "has_quiz": bool(quiz_json),
                "has_video": video_mp4.is_file(),
                "source": f"{src_course}/{src_lec}" if (lec.source_course or lec.source_lecture) else "",
            })
        index_sections.append((sec.index, sec.title, sec_items))

    store.save()
    index_path = render_course_index(course.title, index_sections, course_lib / "index.html")
    report_path = write_review_report(course, store, course_lib / "COURSE_REVIEW_REPORT.md", counts)
    return {
        "course_id": course.id,
        "course_qa_ok": course_qa.ok,
        "counts": counts,
        "index_path": str(index_path),
        "review_report": str(report_path),
        "workflow_state": str(store.path),
    }
