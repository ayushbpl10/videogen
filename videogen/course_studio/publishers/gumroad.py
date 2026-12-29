"""Tier 1 Gumroad API v2 publisher (presigned multipart file upload up to 20 GB)."""
from __future__ import annotations

import os
from typing import Any

import requests

from ..manifest import CourseManifest, LectureArtifact
from .base import CourseRemoteRef, PublishResult, redact_secret, require_env

BASE_URL = "https://api.gumroad.com/v2"


class GumroadPublisher:
    name = "gumroad"
    tier = "api_full"

    def __init__(self, access_token: str | None = None, product_id: str | None = None) -> None:
        self._token = access_token
        self._product_id = product_id

    @property
    def token(self) -> str:
        return self._token if self._token is not None else require_env("GUMROAD_ACCESS_TOKEN")

    @property
    def product_id(self) -> str:
        return self._product_id if self._product_id is not None else require_env("GUMROAD_PRODUCT_ID")

    def configured(self) -> bool:
        tok = self._token if self._token is not None else os.getenv("GUMROAD_ACCESS_TOKEN", "")
        pid = self._product_id if self._product_id is not None else os.getenv("GUMROAD_PRODUCT_ID", "")
        return bool(tok and pid)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def validate_credentials(self) -> str:
        resp = requests.get(f"{BASE_URL}/user", headers=self._headers(), timeout=30)
        if not resp.ok:
            raise RuntimeError(redact_secret(f"Gumroad auth failed ({resp.status_code})", self.token))
        user = resp.json().get("user") or {}
        return f"Gumroad OK: {user.get('name', user.get('email', 'authenticated'))}"

    def sync_course_structure(self, course: CourseManifest, dry_run: bool = False) -> CourseRemoteRef:
        return CourseRemoteRef(
            platform=self.name,
            course_id=course.id,
            remote_course_id="DRY_PRODUCT" if dry_run else self.product_id,
            url="" if dry_run else f"https://app.gumroad.com/products/{self.product_id}/edit",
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
            raise ValueError(f"{lec.id}: cannot upload to Gumroad, missing {missing}")
        if dry_run:
            return PublishResult(platform=self.name, lecture_id=lec.id, status="dry_run", remote_id=f"DRY_{lec.id}")

        assert artifact.video is not None
        size = artifact.video.stat().st_size
        presign_resp = requests.post(
            f"{BASE_URL}/files/presign",
            headers=self._headers(),
            json={"filename": f"{lec.file_stem}.mp4", "file_size": size},
            timeout=60,
        )
        if not presign_resp.ok:
            raise RuntimeError(redact_secret(f"Gumroad presign failed ({presign_resp.status_code})", self.token))
        presign: dict[str, Any] = presign_resp.json()
        upload_url = presign.get("upload_url", "")
        file_url = presign.get("file_url") or presign.get("url") or upload_url
        if upload_url:
            with artifact.video.open("rb") as fh:
                put_resp = requests.put(upload_url, data=fh, timeout=600)
            if not put_resp.ok:
                raise RuntimeError(redact_secret(f"Gumroad upload failed ({put_resp.status_code})", self.token))
        return PublishResult(
            platform=self.name,
            lecture_id=lec.id,
            status="published",
            remote_id=str(presign.get("id", lec.file_stem)),
            remote_url=str(file_url),
        )
