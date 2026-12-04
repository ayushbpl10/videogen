"""YouTube Data API v3 upload (videos.insert, resumable) using an OAuth refresh token."""
from __future__ import annotations

import logging
import os
from datetime import date
from pathlib import Path

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from ..metadata import Metadata

log = logging.getLogger("videogen.youtube")
TOKEN_URI = "https://oauth2.googleapis.com/token"
BASE_SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly"]
CAPTION_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"  # broad (can manage/delete); opt-in only


def captions_enabled() -> bool:
    return os.getenv("YOUTUBE_CAPTIONS", "false").lower() in ("1", "true", "yes")


SCOPES = BASE_SCOPES + ([CAPTION_SCOPE] if captions_enabled() else [])


def configured() -> bool:
    return all(os.getenv(k) for k in ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"))


def _creds() -> Credentials:
    return Credentials(
        None,
        refresh_token=os.environ["YOUTUBE_REFRESH_TOKEN"],
        token_uri=TOKEN_URI,
        client_id=os.environ["YOUTUBE_CLIENT_ID"],
        client_secret=os.environ["YOUTUBE_CLIENT_SECRET"],
        scopes=SCOPES,
    )


def _service():
    return build("youtube", "v3", credentials=_creds(), cache_discovery=False)


def check() -> str:
    resp = _service().channels().list(part="snippet", mine=True).execute()
    return resp["items"][0]["snippet"]["title"]


def metrics(video_id: str, since: date) -> dict:
    """YouTube Analytics (retention, engaged views, shares). Falls back to Data API public counters if the
    Analytics API is not enabled for the project. 'Stayed to watch' is not exposed by the API."""
    try:
        svc = build("youtubeAnalytics", "v2", credentials=_creds(), cache_discovery=False)
        cols = "views,engagedViews,averageViewDuration,averageViewPercentage,shares,likes,comments,subscribersGained"
        resp = svc.reports().query(ids="channel==MINE", startDate=since.isoformat(), endDate=date.today().isoformat(),
                                   metrics=cols, filters=f"video=={video_id}").execute()
        row = (resp.get("rows") or [[0] * len(cols.split(","))])[0]
        return dict(zip(cols.split(","), row))
    except Exception as e:
        log.warning("YouTube Analytics API unavailable (%s); using public counters", e)
        item = _service().videos().list(part="statistics", id=video_id).execute()["items"][0]["statistics"]
        return {"views": int(item.get("viewCount", 0)), "likes": int(item.get("likeCount", 0)),
                "comments": int(item.get("commentCount", 0))}


def upload(video: Path, meta: Metadata, shorts: bool = True, thumbnail: str | None = None,
           captions: str | None = None) -> str:
    """Upload a Short (default) or a long-form video (shorts=False) with optional custom thumbnail and SRT captions."""
    description = meta.youtube_description()
    if shorts and "#shorts" not in description.lower():
        description += " #Shorts"
    body = {
        "snippet": {
            "title": meta.title[:100],
            "description": description[:5000],
            "tags": meta.hashtags[:15],
            "categoryId": os.getenv("YOUTUBE_CATEGORY_ID", "27"),
            "defaultLanguage": meta.language,
            "defaultAudioLanguage": meta.language,
        },
        "status": {
            "privacyStatus": os.getenv("YOUTUBE_PRIVACY", "public"),
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": os.getenv("YOUTUBE_SYNTHETIC_DISCLOSURE", "true").lower() in ("1", "true", "yes"),
        },
    }
    media = MediaFileUpload(str(video), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    req = _service().videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        status, resp = req.next_chunk()
        if status:
            log.info("youtube upload %d%%", int(status.progress() * 100))
    vid = resp["id"]
    log.info("youtube uploaded: https://youtu.be/%s", vid)
    svc = _service()
    if thumbnail:
        try:
            svc.thumbnails().set(videoId=vid, media_body=MediaFileUpload(thumbnail, mimetype="image/jpeg")).execute()
        except Exception as e:  # needs a verified channel; never fail the upload for it
            log.warning("custom thumbnail not set: %s", e)
    if captions and captions_enabled():
        try:
            lang = getattr(meta, "language", "en") or "en"
            name = "Hindi" if lang == "hi" else "English"
            svc.captions().insert(part="snippet", body={"snippet": {"videoId": vid, "language": lang, "name": name}},
                                  media_body=MediaFileUpload(captions, mimetype="application/octet-stream")).execute()
        except Exception as e:  # needs the youtube.force-ssl scope (re-run auth-youtube)
            log.warning("captions not uploaded: %s", e)
    return vid


def authorize() -> None:
    """One-time interactive OAuth to obtain a refresh token (prints it; nothing is stored)."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    cfg = {"installed": {
        "client_id": os.environ["YOUTUBE_CLIENT_ID"],
        "client_secret": os.environ["YOUTUBE_CLIENT_SECRET"],
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": TOKEN_URI,
        "redirect_uris": ["http://localhost"],
    }}
    flow = InstalledAppFlow.from_client_config(cfg, SCOPES)
    creds = flow.run_local_server(host="localhost", bind_addr="0.0.0.0", port=8080, open_browser=False,
                                  access_type="offline", prompt="consent",
                                  authorization_prompt_message="Open this URL in your browser:\n{url}\n")
    print("\nAdd this to your .env:\nYOUTUBE_REFRESH_TOKEN=" + creds.refresh_token)
