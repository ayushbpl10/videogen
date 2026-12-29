"""Tier 2 Vimeo API publisher (tus resumable upload + domain-locked private embeds)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import requests

from ..manifest import CourseManifest, LectureArtifact
from .base import CourseRemoteRef, PublishResult, redact_secret, require_env

BASE_URL = "https://api.vimeo.com"


class VimeoPublisher:
    name = "vimeo"
    tier = "api_hybrid"

    def __init__(self, access_token: str | None = None, embed_domain: str | None = None) -> None:
        self._token = access_token
        self._embed_domain = embed_domain

    @property
    def token(self) -> str:
        return self._token if self._token is not None else require_env("VIMEO_ACCESS_TOKEN")

    def configured(self) -> bool:
        tok = self._token if self._token is not None else os.getenv("VIMEO_ACCESS_TOKEN", "")
        return bool(tok)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"bearer {self.token}",
            "Accept": "application/vnd.vimeo.*+json;version=3.4",
            "Content-Type": "application/json",
        }

    def validate_credentials(self) -> str:
        resp = requests.get(f"{BASE_URL}/me", headers=self._headers(), timeout=30)
        if not resp.ok:
            raise RuntimeError(redact_secret(f"Vimeo auth failed ({resp.status_code})", self.token))
        return f"Vimeo OK: {resp.json().get('name', 'authenticated')}"

    def sync_course_structure(self, course: CourseManifest, dry_run: bool = False) -> CourseRemoteRef:
        if dry_run:
            return CourseRemoteRef(platform=self.name, course_id=course.id, remote_course_id="DRY_PROJECT")
        resp = requests.post(
            f"{BASE_URL}/me/projects",
            headers=self._headers(),
            json={"name": course.title[:128]},
            timeout=30,
        )
        if not resp.ok:
            raise RuntimeError(redact_secret(f"Vimeo project create failed ({resp.status_code})", self.token))
        uri = resp.json().get("uri", "")
        return CourseRemoteRef(platform=self.name, course_id=course.id, remote_course_id=uri.rsplit("/", 1)[-1], url=uri)

    def _tus_upload(self, upload_link: str, video_path: Path) -> None:
        with video_path.open("rb") as fh:
            resp = requests.patch(
                upload_link,
                headers={
                    "Tus-Resumable": "1.0.0",
                    "Upload-Offset": "0",
                    "Content-Type": "application/offset+octet-stream",
                },
                data=fh,
                timeout=900,
            )
        if not resp.ok:
            raise RuntimeError(redact_secret(f"Vimeo tus upload failed ({resp.status_code})", self.token))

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
            raise ValueError(f"{lec.id}: cannot upload to Vimeo, missing {missing}")
        if dry_run:
            return PublishResult(
                platform=self.name,
                lecture_id=lec.id,
                status="dry_run",
                remote_id=f"DRY_{lec.id}",
                remote_url=f"https://vimeo.com/DRY_{lec.id}",
            )

        assert artifact.video is not None
        domain = self._embed_domain or os.getenv("VIMEO_EMBED_DOMAIN", "").strip()
        privacy: dict[str, Any] = {"view": "disable" if domain else "unlisted", "embed": "whitelist" if domain else "public"}
        resp = requests.post(
            f"{BASE_URL}/me/videos",
            headers=self._headers(),
            json={
                "upload": {"approach": "tus", "size": artifact.video.stat().st_size},
                "name": lec.title[:128],
                "description": lec.summary[:5000],
                "privacy": privacy,
            },
            timeout=60,
        )
        if not resp.ok:
            raise RuntimeError(redact_secret(f"Vimeo video init failed ({resp.status_code})", self.token))
        data = resp.json()
        uri = data["uri"]
        vid = uri.rsplit("/", 1)[-1]
        self._tus_upload(data["upload"]["upload_link"], artifact.video)
        if domain:
            requests.put(
                f"{BASE_URL}/videos/{vid}/privacy/domains/{domain}",
                headers=self._headers(),
                timeout=30,
            )
        return PublishResult(
            platform=self.name,
            lecture_id=lec.id,
            status="published",
            remote_id=vid,
            remote_url=data.get("link", f"https://vimeo.com/{vid}"),
            details={"embed_url": f"https://player.vimeo.com/video/{vid}"},
        )
