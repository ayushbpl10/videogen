"""Shared interfaces and helpers for tiered multi-platform course publishers."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..manifest import CourseManifest, LectureArtifact
from ..state import file_sha256, metadata_sha256


@dataclass(frozen=True)
class CourseRemoteRef:
    platform: str
    course_id: str
    remote_course_id: str
    url: str = ""
    sections: dict[str, str] = field(default_factory=dict)  # section_id -> remote_section_id
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "course_id": self.course_id,
            "remote_course_id": self.remote_course_id,
            "url": self.url,
            "sections": dict(self.sections),
            "extra": dict(self.extra),
        }

    @classmethod
    def from_dict(cls, platform: str, course_id: str, data: dict[str, Any]) -> "CourseRemoteRef":
        return cls(
            platform=platform,
            course_id=course_id,
            remote_course_id=str(data.get("remote_course_id", "")),
            url=str(data.get("url", "")),
            sections=dict(data.get("sections") or {}),
            extra=dict(data.get("extra") or {}),
        )


@dataclass(frozen=True)
class PublishResult:
    platform: str
    lecture_id: str
    status: str  # published | dry_run | skipped
    remote_id: str = ""
    remote_url: str = ""
    details: dict[str, Any] = field(default_factory=dict)


class PlatformPublisher(Protocol):
    name: str
    tier: str  # api_full | api_hybrid | bulk_bundle

    def configured(self) -> bool: ...

    def validate_credentials(self) -> str: ...

    def sync_course_structure(self, course: CourseManifest, dry_run: bool = False) -> CourseRemoteRef: ...

    def publish_lecture(
        self,
        course: CourseManifest,
        artifact: LectureArtifact,
        remote: CourseRemoteRef,
        *,
        dry_run: bool = False,
        embed_url: str = "",
    ) -> PublishResult: ...


def require_env(name: str) -> str:
    val = os.getenv(name, "").strip()
    if not val:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return val


def redact_secret(text: str, secret: str) -> str:
    if secret and len(secret) >= 4:
        return text.replace(secret, "***REDACTED***")
    return text


def artifact_fingerprint(artifact: LectureArtifact) -> str:
    """Deterministic SHA-256 fingerprint across media + key metadata."""
    meta = {
        "id": artifact.lecture.id,
        "title": artifact.lecture.title,
        "summary": artifact.lecture.summary,
        "jdk": artifact.lecture.jdk,
        "feature_stage": artifact.lecture.feature_stage,
        "jeps": list(artifact.lecture.jeps),
        "preview_free": artifact.lecture.preview_free,
        "video_sha": file_sha256(artifact.video) if artifact.video and artifact.video.is_file() else "",
        "srt_sha": file_sha256(artifact.captions_srt) if artifact.captions_srt and artifact.captions_srt.is_file() else "",
        "thumb_sha": file_sha256(artifact.thumbnail) if artifact.thumbnail and artifact.thumbnail.is_file() else "",
    }
    return metadata_sha256(meta)
