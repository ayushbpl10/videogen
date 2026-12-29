"""Tier 2 Thinkific API publisher (chapters + lessons embedding hosted Vimeo/Mux URLs)."""
from __future__ import annotations

import os
from typing import Any

import requests

from ..manifest import CourseManifest, LectureArtifact
from .base import CourseRemoteRef, PublishResult, redact_secret, require_env

BASE_URL = "https://api.thinkific.com/api/public/v1"


class ThinkificPublisher:
    name = "thinkific"
    tier = "api_hybrid"

    def __init__(self, api_key: str | None = None, subdomain: str | None = None, course_id: str | None = None) -> None:
        self._api_key = api_key
        self._subdomain = subdomain
        self._course_id = course_id

    @property
    def api_key(self) -> str:
        return self._api_key if self._api_key is not None else require_env("THINKIFIC_API_KEY")

    @property
    def subdomain(self) -> str:
        return self._subdomain if self._subdomain is not None else require_env("THINKIFIC_SUBDOMAIN")

    @property
    def course_id(self) -> str:
        return self._course_id if self._course_id is not None else require_env("THINKIFIC_COURSE_ID")

    def configured(self) -> bool:
        key = self._api_key if self._api_key is not None else os.getenv("THINKIFIC_API_KEY", "")
        sub = self._subdomain if self._subdomain is not None else os.getenv("THINKIFIC_SUBDOMAIN", "")
        cid = self._course_id if self._course_id is not None else os.getenv("THINKIFIC_COURSE_ID", "")
        return bool(key and sub and cid)

    def _headers(self) -> dict[str, str]:
        return {
            "X-Auth-API-Key": self.api_key,
            "X-Auth-Subdomain": self.subdomain,
            "Content-Type": "application/json",
        }

    def validate_credentials(self) -> str:
        resp = requests.get(f"{BASE_URL}/courses/{self.course_id}", headers=self._headers(), timeout=30)
        if not resp.ok:
            raise RuntimeError(redact_secret(f"Thinkific auth failed ({resp.status_code})", self.api_key))
        return f"Thinkific course OK: {resp.json().get('name', self.course_id)}"

    def sync_course_structure(self, course: CourseManifest, dry_run: bool = False) -> CourseRemoteRef:
        sections: dict[str, str] = {}
        for sec in course.sections:
            if dry_run:
                sections[sec.id] = f"DRY_{sec.id}"
            else:
                resp = requests.post(
                    f"{BASE_URL}/chapters",
                    headers=self._headers(),
                    json={"course_id": int(self.course_id), "name": sec.title},
                    timeout=30,
                )
                if not resp.ok:
                    raise RuntimeError(redact_secret(f"Thinkific chapter create failed ({resp.status_code})", self.api_key))
                sections[sec.id] = str(resp.json()["id"])
        return CourseRemoteRef(platform=self.name, course_id=course.id, remote_course_id=self.course_id, sections=sections)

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
        if not embed_url and not dry_run:
            raise ValueError(f"{lec.id}: Thinkific requires an external hosted embed_url (publish to Vimeo first)")
        if dry_run:
            return PublishResult(platform=self.name, lecture_id=lec.id, status="dry_run", remote_id=f"DRY_{lec.id}")

        payload: dict[str, Any] = {
            "chapter_id": int(remote.sections[lec.section_id]),
            "name": lec.title,
            "lessonable_type": "Multimedia",
            "free": lec.preview_free,
            "content_url": embed_url,
        }
        resp = requests.post(f"{BASE_URL}/lessons", headers=self._headers(), json=payload, timeout=30)
        if not resp.ok:
            raise RuntimeError(redact_secret(f"Thinkific lesson create failed ({resp.status_code})", self.api_key))
        data = resp.json()
        return PublishResult(
            platform=self.name,
            lecture_id=lec.id,
            status="published",
            remote_id=str(data["id"]),
            remote_url=embed_url,
        )
