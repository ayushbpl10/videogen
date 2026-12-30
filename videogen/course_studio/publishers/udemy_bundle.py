"""Tier 3 compliant Udemy Release Bundle exporter (Bulk Video Uploader + Practice Test CSV).

Udemy provides no public write API to create courses or upload videos, and browser automation
violates Udemy ToS. This exporter prepares a verified, drop-ready folder with exact AI disclosure.
"""
from __future__ import annotations

import csv
import json
import os
import shutil
from pathlib import Path
from typing import Any

from ..manifest import CourseManifest, LectureArtifact
from ..state import file_sha256
from .base import CourseRemoteRef, PublishResult

PRACTICE_TEST_HEADERS = [
    "Question",
    "Question Type",
    "Answer Option 1",
    "Explanation 1",
    "Answer Option 2",
    "Explanation 2",
    "Answer Option 3",
    "Explanation 3",
    "Answer Option 4",
    "Explanation 4",
    "Correct Answers",
    "Overall Explanation",
    "Domain",
]


def export_quiz_csv(quiz_json_path: Path, out_csv: Path, domain: str = "") -> Path:
    """Convert lecture quiz.json into Udemy Practice Test bulk-import CSV format."""
    data = json.loads(quiz_json_path.read_text(encoding="utf-8-sig"))
    questions: list[dict[str, Any]] = data if isinstance(data, list) else data.get("questions", [])
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(PRACTICE_TEST_HEADERS)
        for q in questions:
            opts = list(q.get("options") or [])[:4]
            while len(opts) < 4:
                opts.append({"text": "", "explanation": ""})
            row = [q.get("question", ""), q.get("type", "multiple-choice")]
            for opt in opts:
                if isinstance(opt, dict):
                    row.extend([opt.get("text", ""), opt.get("explanation", "")])
                else:
                    row.extend([str(opt), ""])
            correct = q.get("correct", "1")
            if isinstance(correct, list):
                correct = ",".join(str(x) for x in correct)
            row.extend([str(correct), q.get("explanation", ""), q.get("domain", domain)])
            writer.writerow(row)
    return out_csv


def render_upload_guide(course: CourseManifest, exported_lectures: list[dict[str, Any]]) -> str:
    """Generate copy-paste Udemy course metadata + ordered checklist."""
    lines = [
        f"# Udemy Release Guide: {course.title}",
        "",
        "## Course Landing Page Copy",
        f"- **Title:** {course.title}",
        f"- **Subtitle:** {course.subtitle}",
        f"- **Language:** {course.language}",
        f"- **Audience Level:** {course.audience}",
        f"- **Companion Repo:** {course.repo_url}",
        "",
        "### Course Description (includes mandatory AI disclosure if enabled)",
        "```text",
        course.udemy_description(),
        "```",
        "",
        "### Learning Objectives",
    ]
    for obj in course.learning_objectives:
        lines.append(f"- {obj}")
    lines.append("")
    lines.append("### Requirements")
    for req in course.requirements:
        lines.append(f"- {req}")
    lines.extend([
        "",
        "## Bulk Upload Instructions",
        "1. Open Udemy Instructor Dashboard -> **Curriculum** -> **Bulk Uploader**.",
        "2. Drag all files from `videos/` into the uploader at once.",
        "3. Create the sections and lectures listed below, attaching each video, `.srt` caption, and `resources/` ZIP.",
        "4. If publishing a Practice Test, import the generated CSV files from `quizzes/` via **Bulk Upload**.",
        "5. Verify the exact AI disclosure sentence remains at the top of the course description before submitting.",
        "",
        "## Curriculum Order",
    ])
    for sec in course.sections:
        lines.append(f"\n### Section {sec.index}: {sec.title}")
        for lec in sec.lectures:
            preview = " **[FREE PREVIEW]**" if lec.preview_free else ""
            status = next((x["status"] for x in exported_lectures if x["id"] == lec.id), "planned")
            lines.append(
                f"- `{lec.file_stem}` — {lec.title} `{lec.stage_badge}`{preview} *(status: {status})*"
            )
    return "\n".join(lines) + "\n"


class UdemyBundlePublisher:
    name = "udemy_bundle"
    tier = "bulk_bundle"

    def __init__(self, bundle_root: Path | None = None) -> None:
        default_root = Path(os.getenv("COURSE_BUNDLE_DIR", "data/bundles"))
        self.bundle_root = bundle_root or default_root

    def configured(self) -> bool:
        return True

    def validate_credentials(self) -> str:
        return f"local bundle exporter ready ({self.bundle_root})"

    def _course_dir(self, course: CourseManifest) -> Path:
        return self.bundle_root / course.id / "udemy"

    def sync_course_structure(self, course: CourseManifest, dry_run: bool = False) -> CourseRemoteRef:
        out_dir = self._course_dir(course)
        if not dry_run:
            for sub in ("videos", "captions", "resources", "quizzes", "thumbnails"):
                (out_dir / sub).mkdir(parents=True, exist_ok=True)
            guide = render_upload_guide(course, [])
            (out_dir / "UDEMY_UPLOAD_GUIDE.md").write_text(guide, encoding="utf-8")
            manifest_out = {
                "course_id": course.id,
                "title": course.title,
                "udemy_description": course.udemy_description(),
                "ai_assisted": course.ai_assisted,
                "sections": [
                    {
                        "id": s.id,
                        "index": s.index,
                        "title": s.title,
                        "lectures": [
                            {
                                "id": lec.id,
                                "file_stem": lec.file_stem,
                                "title": lec.title,
                                "stage": lec.stage_badge,
                                "preview_free": lec.preview_free,
                            }
                            for lec in s.lectures
                        ],
                    }
                    for s in course.sections
                ],
            }
            (out_dir / "manifest.json").write_text(json.dumps(manifest_out, indent=2), encoding="utf-8")
        return CourseRemoteRef(
            platform=self.name,
            course_id=course.id,
            remote_course_id=str(out_dir),
            url=str(out_dir),
            sections={s.id: f"{s.index:02d}-{s.id}" for s in course.sections},
        )

    def publish_lecture(
        self,
        course: CourseManifest,
        artifact: LectureArtifact,
        remote: CourseRemoteRef,
        *,
        dry_run: bool = False,
        embed_url: str = "",
    ) -> PublishResult:
        out_dir = Path(remote.remote_course_id)
        lec = artifact.lecture
        stem = lec.file_stem
        missing = artifact.missing_required()
        if missing:
            raise ValueError(f"{lec.id}: cannot export to Udemy bundle, missing {missing}")

        if dry_run:
            return PublishResult(
                platform=self.name,
                lecture_id=lec.id,
                status="dry_run",
                remote_id=stem,
                remote_url=str(out_dir / "videos" / f"{stem}.mp4"),
            )

        checksums: dict[str, str] = {}
        assert artifact.video is not None and artifact.captions_srt is not None
        dst_video = out_dir / "videos" / f"{stem}.mp4"
        dst_srt = out_dir / "captions" / f"{stem}.en.srt"
        shutil.copy2(artifact.video, dst_video)
        shutil.copy2(artifact.captions_srt, dst_srt)
        checksums[f"videos/{dst_video.name}"] = file_sha256(dst_video)
        checksums[f"captions/{dst_srt.name}"] = file_sha256(dst_srt)
        src_vtt = artifact.directory / "captions_en.vtt"
        if src_vtt.is_file():
            dst_vtt = out_dir / "captions" / f"{stem}.en.vtt"
            shutil.copy2(src_vtt, dst_vtt)
            checksums[f"captions/{dst_vtt.name}"] = file_sha256(dst_vtt)

        if artifact.thumbnail:
            dst_thumb = out_dir / "thumbnails" / f"{stem}{artifact.thumbnail.suffix}"
            shutil.copy2(artifact.thumbnail, dst_thumb)
            checksums[f"thumbnails/{dst_thumb.name}"] = file_sha256(dst_thumb)
        if artifact.code_zip:
            dst_zip = out_dir / "resources" / f"{stem}-code.zip"
            shutil.copy2(artifact.code_zip, dst_zip)
            checksums[f"resources/{dst_zip.name}"] = file_sha256(dst_zip)
        if artifact.notes_md:
            dst_notes = out_dir / "resources" / f"{stem}-notes.md"
            shutil.copy2(artifact.notes_md, dst_notes)
            checksums[f"resources/{dst_notes.name}"] = file_sha256(dst_notes)
        if artifact.quiz_json:
            dst_csv = out_dir / "quizzes" / f"{stem}-quiz.csv"
            export_quiz_csv(artifact.quiz_json, dst_csv, domain=lec.section_id)
            checksums[f"quizzes/{dst_csv.name}"] = file_sha256(dst_csv)

        checksum_file = out_dir / "bundle_checksums.sha256"
        existing: dict[str, str] = {}
        if checksum_file.is_file():
            for line in checksum_file.read_text(encoding="utf-8").splitlines():
                parts = line.split("  ", 1)
                if len(parts) == 2:
                    existing[parts[1]] = parts[0]
        existing.update(checksums)
        checksum_file.write_text(
            "".join(f"{digest}  {rel}\n" for rel, digest in sorted(existing.items())),
            encoding="utf-8",
        )

        return PublishResult(
            platform=self.name,
            lecture_id=lec.id,
            status="published",
            remote_id=stem,
            remote_url=str(dst_video),
            details={"files": sorted(checksums.keys())},
        )
