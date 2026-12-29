"""Tier 1 Teachable API v2 publisher (sections, lectures, pre-signed /v2/uploads, attachments)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import requests

from ..manifest import CourseManifest, LectureArtifact
from .base import CourseRemoteRef, PublishResult, redact_secret, require_env

BASE_URL = "https://developers.teachable.com/v2"


class TeachablePublisher:
    name = "teachable"
    tier = "api_full"

    def __init__(self, api_key: str | None = None, course_id: str | None = None) -> None:
        self._api_key = api_key
        self._course_id = course_id

    @property
    def api_key(self) -> str:
        return self._api_key if self._api_key is not None else require_env("TEACHABLE_API_KEY")

    @property
    def course_id(self) -> str:
        return self._course_id if self._course_id is not None else require_env("TEACHABLE_COURSE_ID")

    def configured(self) -> bool:
        key = self._api_key if self._api_key is not None else os.getenv("TEACHABLE_API_KEY", "")
        cid = self._course_id if self._course_id is not None else os.getenv("TEACHABLE_COURSE_ID", "")
        return bool(key and cid)

    def _headers(self) -> dict[str, str]:
        return {"apiKey": self.api_key, "accept": "application/json", "content-type": "application/json"}

    def _req(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        resp = requests.request(method, f"{BASE_URL}{path}", headers=self._headers(), timeout=60, **kwargs)
        if not resp.ok:
            raise RuntimeError(redact_secret(f"Teachable {method} {path} failed ({resp.status_code}): {resp.text[:300]}", self.api_key))
        return resp.json() if resp.content else {}

    def validate_credentials(self) -> str:
        data = self._req("GET", f"/products/courses/{self.course_id}")
        return f"Teachable course OK: {data.get('name', self.course_id)}"

    def sync_course_structure(self, course: CourseManifest, dry_run: bool = False) -> CourseRemoteRef:
        sections: dict[str, str] = {}
        for sec in course.sections:
            if dry_run:
                sections[sec.id] = f"DRY_{sec.id}"
            else:
                res = self._req("POST", f"/products/courses/{self.course_id}/sections", json={"name": sec.title})
                sections[sec.id] = str(res["id"])
        return CourseRemoteRef(
            platform=self.name,
            course_id=course.id,
            remote_course_id=self.course_id,
            sections=sections,
        )

    def _presigned_upload(self, lecture_id: str, file_path: Path, purpose: str) -> str:
        ext = file_path.suffix.lstrip(".") or "mp4"
        ticket = self._req(
            "POST",
            "/uploads",
            json={"type": "lecture", "id": int(lecture_id), "purpose": purpose, "extension": ext},
        )
        upload_url = ticket["upload_url"]
        field_name = ticket.get("file_field_name", "file")
        extra_body = ticket.get("upload_body") or {}
        with file_path.open("rb") as fh:
            up = requests.request(
                ticket.get("upload_method", "POST"),
                upload_url,
                data=extra_body,
                files={field_name: (file_path.name, fh)},
                timeout=600,
            )
        if not up.ok:
            raise RuntimeError(redact_secret(f"Teachable file upload failed ({up.status_code})", self.api_key))
        return str(ticket["url"])

    def publish_lecture(
        self,
        course: CourseManifest,
        artifact: LectureArtifact,
        remote: CourseRemoteRef,
        *,
        dry_run: bool = False,
        embed_url: str = "",
    ) -> PublishResult:
        lec = artifact.lecture
        missing = artifact.missing_required()
        if missing:
            raise ValueError(f"{lec.id}: cannot upload to Teachable, missing {missing}")
        if dry_run:
            return PublishResult(platform=self.name, lecture_id=lec.id, status="dry_run", remote_id=f"DRY_{lec.id}")

        section_id = remote.sections[lec.section_id]
        created = self._req(
            "POST",
            f"/products/courses/{remote.remote_course_id}/sections/{section_id}/lectures",
            json={"name": lec.title, "is_previewable": lec.preview_free},
        )
        lecture_remote_id = str(created["id"])
        assert artifact.video is not None
        cdn_url = self._presigned_upload(lecture_remote_id, artifact.video, purpose="video")
        self._req(
            "POST",
            f"/products/courses/{remote.remote_course_id}/lectures/{lecture_remote_id}/attachments",
            json={"kind": "video", "downloadable": False, "file": {"url": cdn_url}},
        )
        return PublishResult(
            platform=self.name,
            lecture_id=lec.id,
            status="published",
            remote_id=lecture_remote_id,
            remote_url=cdn_url,
        )
