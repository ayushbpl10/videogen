"""Automated course & lecture QA checks (Udemy, YouTube, audio/video specs, AI disclosure)."""
from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .manifest import CourseManifest, LectureArtifact, UDEMY_AI_DISCLOSURE

UDEMY_MIN_LECTURES = 5
UDEMY_MIN_TOTAL_SECONDS = 30 * 60
MIN_HEIGHT = 720
TARGET_ASPECT = 16 / 9
ASPECT_TOLERANCE = 0.03


@dataclass
class QAReport:
    target: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors


def probe_media(video_path: Path) -> dict[str, Any] | None:
    """Run ffprobe when available; return None if ffprobe is not installed."""
    if not shutil.which("ffprobe"):
        return None
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,codec_name,width,height,channels,sample_rate",
            "-of",
            "json",
            str(video_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return {"error": proc.stderr.strip() or f"ffprobe exit {proc.returncode}"}
    return json.loads(proc.stdout)


def check_lecture(artifact: LectureArtifact, run_ffprobe: bool = True) -> QAReport:
    report = QAReport(target=artifact.lecture.id)
    missing = artifact.missing_required()
    for name in missing:
        report.errors.append(f"Missing required artifact: {name}")

    if not artifact.thumbnail:
        report.warnings.append("No custom thumbnail found (recommended 1280x720 JPG/PNG)")
    if not artifact.notes_md:
        report.warnings.append("No lesson_notes.md found (references/code summary recommended)")
    if artifact.narration_override:
        report.metadata["voice_source"] = "human_override"
    else:
        report.metadata["voice_source"] = "tts"

    if artifact.lecture.feature_stage in ("preview", "incubator") and not artifact.lecture.references:
        report.warnings.append(
            f"{artifact.lecture.feature_stage} feature lecture should link at least one official OpenJDK JEP reference"
        )

    if artifact.video and artifact.video.is_file() and run_ffprobe:
        info = probe_media(artifact.video)
        if info is None:
            report.warnings.append("ffprobe not installed; skipped A/V stream verification")
        elif "error" in info:
            report.errors.append(f"ffprobe failed: {info['error']}")
        else:
            streams = info.get("streams") or []
            v_streams = [s for s in streams if s.get("codec_type") == "video"]
            a_streams = [s for s in streams if s.get("codec_type") == "audio"]
            if not v_streams:
                report.errors.append("No video stream found")
            else:
                vs = v_streams[0]
                w = int(vs.get("width") or 0)
                h = int(vs.get("height") or 0)
                report.metadata["width"] = w
                report.metadata["height"] = h
                if h < MIN_HEIGHT:
                    report.errors.append(f"Video height {h}p is below Udemy minimum {MIN_HEIGHT}p")
                if w > 0 and h > 0:
                    aspect = w / h
                    if abs(aspect - TARGET_ASPECT) > ASPECT_TOLERANCE:
                        report.errors.append(f"Aspect ratio {aspect:.2f} is not 16:9 ({TARGET_ASPECT:.2f})")
            if not a_streams:
                report.errors.append("No audio stream found")
            else:
                a = a_streams[0]
                ch = int(a.get("channels") or 0)
                report.metadata["audio_channels"] = ch
                if ch < 2:
                    report.errors.append(f"Audio has {ch} channel(s); Udemy requires stereo/dual-mono (2 channels)")
            dur = float((info.get("format") or {}).get("duration") or 0.0)
            report.metadata["duration_sec"] = dur
            if dur <= 0:
                report.errors.append("Video duration is 0 seconds")

    return report


def check_course(course: CourseManifest, artifacts: list[LectureArtifact] | None = None) -> QAReport:
    report = QAReport(target=course.id)
    all_lectures = course.all_lectures()
    if len(all_lectures) < UDEMY_MIN_LECTURES:
        report.errors.append(f"Course has {len(all_lectures)} lectures; Udemy requires at least {UDEMY_MIN_LECTURES}")

    if course.ai_assisted:
        udemy_desc = course.udemy_description()
        if UDEMY_AI_DISCLOSURE.lower() not in udemy_desc.lower():
            report.errors.append(
                f"AI-assisted course description must include exact Udemy disclosure: '{UDEMY_AI_DISCLOSURE}'"
            )

    if not course.learning_objectives:
        report.warnings.append("No learning_objectives defined for landing page")
    if not course.requirements:
        report.warnings.append("No requirements defined for landing page")

    planned_total = sum(lec.duration_target_sec for lec in all_lectures)
    report.metadata["planned_lecture_count"] = len(all_lectures)
    report.metadata["planned_duration_sec"] = planned_total
    if planned_total < UDEMY_MIN_TOTAL_SECONDS:
        report.errors.append(
            f"Planned duration {planned_total // 60} min is below Udemy minimum {UDEMY_MIN_TOTAL_SECONDS // 60} min"
        )

    if artifacts is not None:
        ready = 0
        for art in artifacts:
            if not art.missing_required():
                ready += 1
        report.metadata["ready_lecture_count"] = ready

    return report
