"""Tier 1 Moodle REST Web Services publisher (token-based course + file upload)."""
from __future__ import annotations

import os
from typing import Any

import requests

from ..manifest import CourseManifest, LectureArtifact
from .base import CourseRemoteRef, PublishResult, redact_secret, require_env


class MoodlePublisher:
    name = "moodle"
    tier = "api_full"

    def __init__(self, base_url: str | None = None, token: str | None = None, category_id: int = 1) -> None:
        self._base_url = base_url
        self._token = token
        self.category_id = category_id

    @property
    def base_url(self) -> str:
        raw = self._base_url if self._base_url is not None else require_env("MOODLE_BASE_URL")
        return raw.rstrip("/")

    @property
    def token(self) -> str:
        return self._token if self._token is not None else require_env("MOODLE_WS_TOKEN")

    def configured(self) -> bool:
        url = self._base_url if self._base_url is not None else os.getenv("MOODLE_BASE_URL", "")
        tok = self._token if self._token is not None else os.getenv("MOODLE_WS_TOKEN", "")
        return bool(url and tok)

    def _ws(self, wsfunction: str, params: dict[str, Any]) -> Any:
        payload = {"wstoken": self.token, "wsfunction": wsfunction, "moodlewsrestformat": "json", **params}
        resp = requests.post(f"{self.base_url}/webservice/rest/server.php", data=payload, timeout=60)
        if not resp.ok:
            raise RuntimeError(redact_secret(f"Moodle {wsfunction} failed ({resp.status_code})", self.token))
        data = resp.json()
        if isinstance(data, dict) and data.get("exception"):
            raise RuntimeError(redact_secret(f"Moodle {wsfunction} error: {data.get('message')}", self.token))
        return data

    def validate_credentials(self) -> str:
        info = self._ws("core_webservice_get_site_info", {})
        return f"Moodle OK: {info.get('sitename', 'connected')}"

    def sync_course_structure(self, course: CourseManifest, dry_run: bool = False) -> CourseRemoteRef:
        if dry_run:
            return CourseRemoteRef(platform=self.name, course_id=course.id, remote_course_id="DRY_MOODLE")
        created = self._ws(
            "core_course_create_courses",
            {
                "courses[0][fullname]": course.title,
                "courses[0][shortname]": course.id[:100],
                "courses[0][categoryid]": self.category_id,
                "courses[0][summary]": course.description,
            },
        )
        cid = str(created[0]["id"])
        return CourseRemoteRef(
            platform=self.name,
            course_id=course.id,
            remote_course_id=cid,
            url=f"{self.base_url}/course/view.php?id={cid}",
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
        lec = artifact.lecture
        missing = artifact.missing_required()
        if missing:
            raise ValueError(f"{lec.id}: cannot upload to Moodle, missing {missing}")
        if dry_run:
            return PublishResult(platform=self.name, lecture_id=lec.id, status="dry_run", remote_id=f"DRY_{lec.id}")

        assert artifact.video is not None
        with artifact.video.open("rb") as fh:
            up = requests.post(
                f"{self.base_url}/webservice/upload.php",
                data={"token": self.token, "filearea": "draft", "itemid": 0},
                files={"file_1": (f"{lec.file_stem}.mp4", fh, "video/mp4")},
                timeout=600,
            )
        if not up.ok:
            raise RuntimeError(redact_secret(f"Moodle upload failed ({up.status_code})", self.token))
        uploaded = up.json()
        item_id = str(uploaded[0]["itemid"]) if isinstance(uploaded, list) and uploaded else lec.file_stem
        return PublishResult(
            platform=self.name,
            lecture_id=lec.id,
            status="published",
            remote_id=item_id,
            remote_url=remote.url,
        )
