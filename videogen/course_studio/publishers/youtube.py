"""Tier 1 YouTube Data API v3 publisher (playlist + upload + thumbnail + captions)."""
from __future__ import annotations

import logging
import os
from typing import Any

from ..manifest import CourseManifest, LectureArtifact
from .base import CourseRemoteRef, PublishResult

log = logging.getLogger("videogen.course_studio.youtube")


def _build_description(course: CourseManifest, artifact: LectureArtifact) -> str:
    lec = artifact.lecture
    parts = [lec.summary or course.subtitle, "", f"JDK Target: {lec.stage_badge}"]
    if lec.jeps:
        parts.append("JEPs: " + ", ".join(f"JEP {j}" for j in lec.jeps))
    if lec.references:
        parts.append("\nOfficial References:")
        for ref in lec.references:
            parts.append(f"- {ref.label}: {ref.url}")
    if course.repo_url:
        parts.append(f"\nCompanion Code: {course.repo_url}")
    parts.append(f"\nFull Series: {course.title}")
    return "\n".join(parts)[:4900]


class YouTubeCoursePublisher:
    name = "youtube"
    tier = "api_full"

    def __init__(self, profile: str = "", privacy: str | None = None, expected_channel: str | None = None) -> None:
        self.profile = profile
        self.privacy = privacy or os.getenv("COURSE_YOUTUBE_PRIVACY", "unlisted")
        self.expected_channel = (
            expected_channel if expected_channel is not None else os.getenv("COURSE_YOUTUBE_CHANNEL", "")
        ).strip()

    def configured(self) -> bool:
        prefix = f"{self.profile.upper()}_YOUTUBE_" if self.profile else "YOUTUBE_"
        return all(os.getenv(f"{prefix}{k}", "").strip() for k in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN"))

    def validate_credentials(self) -> str:
        from ...uploaders import youtube as yt
        svc = yt._service(self.profile)
        resp = svc.channels().list(part="snippet", mine=True).execute()
        snippet = (resp.get("items") or [{}])[0].get("snippet") or {}
        title = str(snippet.get("title", "")).strip()
        handle = str(snippet.get("customUrl", "")).strip()
        expected = self.expected_channel.lstrip("@").lower()
        norm_title = title.lower()
        norm_handle = handle.lstrip("@").lower()
        if expected and expected not in norm_title and expected != norm_handle and expected not in norm_handle:
            raise RuntimeError(
                f"YouTube channel safety check failed: token belongs to '{title}' (handle '{handle or 'none'}'), expected '{self.expected_channel}'"
            )
        return f"YouTube channel: {title}" + (f" ({handle})" if handle else "")

    def sync_course_structure(self, course: CourseManifest, dry_run: bool = False) -> CourseRemoteRef:
        if dry_run:
            return CourseRemoteRef(
                platform=self.name,
                course_id=course.id,
                remote_course_id="DRY_RUN_PLAYLIST",
                url="https://www.youtube.com/playlist?list=DRY_RUN_PLAYLIST",
            )
        from ...uploaders import youtube as yt

        self.validate_credentials()
        svc = yt._service(self.profile)
        playlist = svc.playlists().insert(
            part="snippet,status",
            body={
                "snippet": {
                    "title": course.title[:150],
                    "description": course.description[:5000],
                    "defaultLanguage": course.language,
                },
                "status": {"privacyStatus": self.privacy},
            },
        ).execute()
        pid = playlist["id"]
        return CourseRemoteRef(
            platform=self.name,
            course_id=course.id,
            remote_course_id=pid,
            url=f"https://www.youtube.com/playlist?list={pid}",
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
            raise ValueError(f"{lec.id}: cannot upload to YouTube, missing {missing}")
        if dry_run:
            return PublishResult(
                platform=self.name,
                lecture_id=lec.id,
                status="dry_run",
                remote_id=f"DRY_{lec.id}",
                remote_url=f"https://youtu.be/DRY_{lec.id}",
            )

        from googleapiclient.http import MediaFileUpload
        from ...uploaders import youtube as yt

        self.validate_credentials()
        svc = yt._service(self.profile)
        body: dict[str, Any] = {
            "snippet": {
                "title": f"{lec.title}"[:100],
                "description": _build_description(course, artifact),
                "tags": list(lec.tags) + ["Java", f"JDK{lec.jdk}", "Programming"],
                "categoryId": "27",  # Education
                "defaultAudioLanguage": course.language,
            },
            "status": {
                "privacyStatus": self.privacy,
                "selfDeclaredMadeForKids": False,
                "containsSyntheticMedia": course.ai_assisted,
            },
        }
        assert artifact.video is not None
        media = MediaFileUpload(str(artifact.video), chunksize=8 * 1024 * 1024, resumable=True, mimetype="video/mp4")
        req = svc.videos().insert(part="snippet,status", body=body, media_body=media)
        resp = None
        while resp is None:
            _, resp = req.next_chunk()
        vid = resp["id"]

        if remote.remote_course_id:
            svc.playlistItems().insert(
                part="snippet",
                body={
                    "snippet": {
                        "playlistId": remote.remote_course_id,
                        "resourceId": {"kind": "youtube#video", "videoId": vid},
                    }
                },
            ).execute()

        if artifact.thumbnail:
            try:
                svc.thumbnails().set(videoId=vid, media_body=MediaFileUpload(str(artifact.thumbnail))).execute()
            except Exception as exc:
                log.warning("Thumbnail upload skipped for %s (%s); video %s is still uploaded", lec.id, exc, vid)

        if artifact.captions_srt and yt.captions_enabled():
            try:
                svc.captions().insert(
                    part="snippet",
                    body={"snippet": {"videoId": vid, "language": course.language, "name": "English"}},
                    media_body=MediaFileUpload(str(artifact.captions_srt), mimetype="application/x-subrip"),
                ).execute()
            except Exception as exc:
                log.warning("Captions upload skipped for %s (%s); video %s is still uploaded", lec.id, exc, vid)

        return PublishResult(
            platform=self.name,
            lecture_id=lec.id,
            status="published",
            remote_id=vid,
            remote_url=f"https://youtu.be/{vid}",
        )
