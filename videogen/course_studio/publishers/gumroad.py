"""Tier 1 Gumroad API v2 publisher (real 4-step S3 multipart upload + per-course product IDs).

Official Gumroad API v2 file flow:
  1. POST /v2/files/presign  -> upload_id, key, file_url, parts[{part_number, presigned_url}]
  2. PUT  <presigned_url>    -> raw binary chunks (100 MB parts), capture ETag header
  3. POST /v2/files/complete -> finalize multipart upload (calls /files/abort on failure)
  4. PUT  /v2/products/:id   -> attach canonical file_url + display name (preserving existing files)
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import requests

from ..manifest import CourseManifest, LectureArtifact
from .base import CourseRemoteRef, PublishResult, redact_secret, require_env

BASE_URL = "https://api.gumroad.com/v2"
PART_SIZE_BYTES = 100 * 1024 * 1024  # Gumroad uses 100 MB S3 multipart parts


def _course_env_key(course_id: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "_", course_id).strip("_").upper()
    return f"GUMROAD_PRODUCT_ID_{slug}"


class GumroadPublisher:
    name = "gumroad"
    tier = "api_full"

    def __init__(self, access_token: str | None = None, product_id: str | None = None) -> None:
        self._token = access_token
        self._product_id = product_id

    @property
    def token(self) -> str:
        return self._token if self._token is not None else require_env("GUMROAD_ACCESS_TOKEN")

    def resolve_product_id(self, course_id: str = "") -> str:
        if self._product_id is not None:
            return self._product_id
        if course_id:
            per_course = os.getenv(_course_env_key(course_id), "").strip()
            if per_course:
                return per_course
        return require_env("GUMROAD_PRODUCT_ID")

    @property
    def product_id(self) -> str:
        return self.resolve_product_id("")

    def configured(self) -> bool:
        tok = self._token if self._token is not None else os.getenv("GUMROAD_ACCESS_TOKEN", "")
        if not tok:
            return False
        if self._product_id is not None:
            return bool(self._product_id)
        if os.getenv("GUMROAD_PRODUCT_ID", "").strip():
            return True
        return any(k.startswith("GUMROAD_PRODUCT_ID_") and v.strip() for k, v in os.environ.items())

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def validate_credentials(self) -> str:
        resp = requests.get(f"{BASE_URL}/user", headers=self._headers(), timeout=30)
        if not resp.ok:
            raise RuntimeError(redact_secret(f"Gumroad auth failed ({resp.status_code})", self.token))
        user = resp.json().get("user") or {}
        return f"Gumroad OK: {user.get('name', user.get('email', 'authenticated'))}"

    def sync_course_structure(self, course: CourseManifest, dry_run: bool = False) -> CourseRemoteRef:
        pid = "DRY_PRODUCT" if dry_run else self.resolve_product_id(course.id)
        return CourseRemoteRef(
            platform=self.name,
            course_id=course.id,
            remote_course_id=pid,
            url="" if dry_run else f"https://app.gumroad.com/products/{pid}/edit",
        )

    def _abort_upload(self, upload_id: str, key: str) -> None:
        if not upload_id or not key:
            return
        try:
            requests.post(
                f"{BASE_URL}/files/abort",
                headers=self._headers(),
                data={"access_token": self.token, "upload_id": upload_id, "key": key},
                timeout=30,
            )
        except Exception:
            pass

    def _upload_file(self, file_path: Path, filename: str) -> str:
        size = file_path.stat().st_size
        presign_resp = requests.post(
            f"{BASE_URL}/files/presign",
            headers=self._headers(),
            data={"access_token": self.token, "filename": filename, "file_size": size},
            timeout=60,
        )
        if not presign_resp.ok:
            raise RuntimeError(redact_secret(f"Gumroad presign failed ({presign_resp.status_code}): {presign_resp.text[:200]}", self.token))
        presign: dict[str, Any] = presign_resp.json()
        upload_id = str(presign.get("upload_id") or "")
        key = str(presign.get("key") or "")
        parts = list(presign.get("parts") or [])
        file_url = str(presign.get("file_url") or "")
        if not upload_id or not key or not parts:
            raise RuntimeError("Gumroad presign response missing upload_id, key, or parts")

        completed_parts: list[tuple[int, str]] = []
        try:
            with file_path.open("rb") as fh:
                for part in sorted(parts, key=lambda p: int(p.get("part_number", 0))):
                    pnum = int(part["part_number"])
                    purl = str(part["presigned_url"])
                    chunk = fh.read(PART_SIZE_BYTES)
                    put_resp = requests.put(purl, data=chunk, timeout=600)
                    if not put_resp.ok:
                        raise RuntimeError(f"Gumroad S3 part {pnum} upload failed ({put_resp.status_code})")
                    etag = str(put_resp.headers.get("ETag") or put_resp.headers.get("etag") or "").strip()
                    if not etag:
                        raise RuntimeError(f"Gumroad S3 part {pnum} missing ETag header")
                    completed_parts.append((pnum, etag))
        except Exception:
            self._abort_upload(upload_id, key)
            raise

        complete_data: list[tuple[str, Any]] = [
            ("access_token", self.token),
            ("upload_id", upload_id),
            ("key", key),
        ]
        for pnum, etag in completed_parts:
            complete_data.append(("parts[][part_number]", str(pnum)))
            complete_data.append(("parts[][etag]", etag))

        comp_resp = requests.post(
            f"{BASE_URL}/files/complete",
            headers=self._headers(),
            data=complete_data,
            timeout=60,
        )
        if not comp_resp.ok:
            self._abort_upload(upload_id, key)
            raise RuntimeError(redact_secret(f"Gumroad complete failed ({comp_resp.status_code}): {comp_resp.text[:200]}", self.token))
        comp_json: dict[str, Any] = comp_resp.json()
        final_url = str(comp_json.get("file_url") or file_url)
        if not final_url:
            raise RuntimeError("Gumroad complete response missing file_url")
        return final_url

    def _attach_file_to_product(self, product_id: str, file_url: str, display_name: str) -> None:
        # Preserve any files already attached to the product before sending PUT /v2/products/:id
        existing_files: list[dict[str, str]] = []
        get_resp = requests.get(f"{BASE_URL}/products/{product_id}", headers=self._headers(), timeout=30)
        if get_resp.ok:
            prod = (get_resp.json().get("product") or {})
            for f in prod.get("files") or []:
                u = str(f.get("url") or "")
                n = str(f.get("name") or "")
                if u and n != display_name:
                    existing_files.append({"url": u, "name": n})
        existing_files.append({"url": file_url, "name": display_name})

        payload: list[tuple[str, str]] = [("access_token", self.token)]
        for f in existing_files:
            payload.append(("files[][url]", f["url"]))
            payload.append(("files[][name]", f["name"]))

        upd_resp = requests.put(
            f"{BASE_URL}/products/{product_id}",
            headers=self._headers(),
            data=payload,
            timeout=60,
        )
        if not upd_resp.ok:
            raise RuntimeError(redact_secret(f"Gumroad product attach failed ({upd_resp.status_code}): {upd_resp.text[:200]}", self.token))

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
        pid = remote.remote_course_id if (remote.remote_course_id and remote.remote_course_id != "DRY_PRODUCT") else self.resolve_product_id(course.id)
        filename = f"{lec.file_stem}.mp4"
        file_url = self._upload_file(artifact.video, filename)
        self._attach_file_to_product(pid, file_url, filename)
        return PublishResult(
            platform=self.name,
            lecture_id=lec.id,
            status="published",
            remote_id=f"{pid}:{lec.file_stem}",
            remote_url=str(file_url),
        )
