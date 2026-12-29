"""YouTube Data API v3 upload (videos.insert, resumable) using an OAuth refresh token."""
from __future__ import annotations

import logging
import os
import re
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import requests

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


def scopes() -> list[str]:
    return BASE_SCOPES + ([CAPTION_SCOPE] if captions_enabled() else [])


SCOPES = scopes()


def _key(name: str, profile: str = "") -> str:
    """Environment variable for a credential. The cartoon channel has its own set: CARTOON_YOUTUBE_CLIENT_ID etc."""
    return f"{profile.upper()}_YOUTUBE_{name}" if profile else f"YOUTUBE_{name}"


def configured(profile: str = "") -> bool:
    return all(os.getenv(_key(k, profile)) for k in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN"))


def _creds(profile: str = "") -> Credentials:
    return Credentials(
        None,
        refresh_token=os.environ[_key("REFRESH_TOKEN", profile)],
        token_uri=TOKEN_URI,
        client_id=os.environ[_key("CLIENT_ID", profile)],
        client_secret=os.environ[_key("CLIENT_SECRET", profile)],
        scopes=scopes(),
    )


def _service(profile: str = ""):
    return build("youtube", "v3", credentials=_creds(profile), cache_discovery=False)


def check(profile: str = "") -> str:
    resp = _service(profile).channels().list(part="snippet", mine=True).execute()
    return resp["items"][0]["snippet"]["title"]


def _parse_iso_duration(duration: str) -> int:
    m = re.match(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$", duration or "")
    if not m:
        return 0
    h, mn, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mn * 60 + s


def list_uploads(profile: str = "", limit: int = 50) -> list[dict]:
    """Return recent uploads on the channel with snippet + duration metadata for bulk refresh."""
    svc = _service(profile)
    ch = svc.channels().list(part="contentDetails", mine=True).execute()
    items = ch.get("items") or []
    if not items:
        return []
    playlist_id = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
    ids: list[str] = []
    token = None
    while len(ids) < limit:
        batch = min(50, limit - len(ids))
        resp = svc.playlistItems().list(part="contentDetails", playlistId=playlist_id, maxResults=batch,
                                        pageToken=token).execute()
        for it in resp.get("items", []):
            ids.append(it["contentDetails"]["videoId"])
        token = resp.get("nextPageToken")
        if not token:
            break
    out: list[dict] = []
    for i in range(0, len(ids), 50):
        resp = svc.videos().list(part="snippet,contentDetails", id=",".join(ids[i:i + 50])).execute()
        for v in resp.get("items", []):
            sn = v.get("snippet", {})
            dur = _parse_iso_duration(v.get("contentDetails", {}).get("duration", ""))
            out.append({
                "id": v["id"],
                "title": sn.get("title", ""),
                "description": sn.get("description", ""),
                "tags": list(sn.get("tags") or []),
                "categoryId": sn.get("categoryId"),
                "language": sn.get("defaultAudioLanguage") or sn.get("defaultLanguage") or "en",
                "duration": dur,
                "shorts": "#shorts" in (sn.get("title", "") + " " + sn.get("description", "")).lower() or (0 < dur <= 180),
            })
    return out


def update_metadata(video_id: str, meta: Metadata, shorts: bool = True, profile: str = "") -> str:
    """Update an existing YouTube video's title, description and tags while preserving category/language."""
    svc = _service(profile)
    resp = svc.videos().list(part="snippet", id=video_id).execute()
    items = resp.get("items") or []
    if not items:
        raise RuntimeError(f"YouTube video not found: {video_id}")
    current = items[0]["snippet"]
    snippet = {
        "title": meta.title[:100],
        "description": meta.youtube_description(shorts=shorts),
        "tags": meta.youtube_api_tags(shorts=shorts),
        "categoryId": current.get("categoryId") or os.getenv(_key("CATEGORY_ID", profile), "1" if profile == "cartoon" else "27"),
        "defaultLanguage": current.get("defaultLanguage") or meta.language,
        "defaultAudioLanguage": current.get("defaultAudioLanguage") or meta.language,
    }
    try:
        svc.videos().update(part="snippet", body={"id": video_id, "snippet": snippet}).execute()
    except Exception as e:
        msg = str(e).lower()
        if any(x in msg for x in ("insufficientpermissions", "insufficient authentication scopes", "forbidden")):
            flag = f" --profile {profile}" if profile else ""
            raise RuntimeError(
                f"YouTube refused videos.update (missing youtube.force-ssl scope). "
                f"Set YOUTUBE_CAPTIONS=true in .env and re-run `videogen auth-youtube{flag}`."
            ) from e
        raise
    log.info("youtube updated metadata: https://youtu.be/%s", video_id)
    return video_id


def metrics(video_id: str, since: date, profile: str = "") -> dict:
    """YouTube Analytics (retention, engaged views, shares). Falls back to Data API public counters if the
    Analytics API is not enabled for the project. 'Stayed to watch' is not exposed by the API."""
    try:
        svc = build("youtubeAnalytics", "v2", credentials=_creds(profile), cache_discovery=False)
        cols = "views,engagedViews,averageViewDuration,averageViewPercentage,shares,likes,comments,subscribersGained"
        resp = svc.reports().query(ids="channel==MINE", startDate=since.isoformat(), endDate=date.today().isoformat(),
                                   metrics=cols, filters=f"video=={video_id}").execute()
        row = (resp.get("rows") or [[0] * len(cols.split(","))])[0]
        return dict(zip(cols.split(","), row))
    except Exception as e:
        log.warning("YouTube Analytics API unavailable (%s); using public counters", e)
        item = _service(profile).videos().list(part="statistics", id=video_id).execute()["items"][0]["statistics"]
        return {"views": int(item.get("viewCount", 0)), "likes": int(item.get("likeCount", 0)),
                "comments": int(item.get("commentCount", 0))}


def upload(video: Path, meta: Metadata, shorts: bool = True, thumbnail: str | None = None,
           captions: str | None = None, profile: str = "", made_for_kids: bool = False) -> str:
    """Upload a Short (default) or a long-form video (shorts=False) with optional custom thumbnail and SRT captions.
    `profile` picks the channel's credentials ("" = main channel, "cartoon" = the cartoon channel); `made_for_kids`
    is YouTube's COPPA audience declaration."""
    description = meta.youtube_description(shorts=shorts)
    body = {
        "snippet": {
            "title": meta.title[:100],
            "description": description,
            "tags": meta.youtube_api_tags(shorts=shorts),
            "categoryId": os.getenv(_key("CATEGORY_ID", profile), "1" if profile == "cartoon" else "27"),
            "defaultLanguage": meta.language,
            "defaultAudioLanguage": meta.language,
        },
        "status": {
            "privacyStatus": os.getenv("YOUTUBE_PRIVACY", "public"),
            "selfDeclaredMadeForKids": made_for_kids,
            "containsSyntheticMedia": os.getenv("YOUTUBE_SYNTHETIC_DISCLOSURE", "true").lower() in ("1", "true", "yes"),
        },
    }
    media = MediaFileUpload(str(video), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    svc = _service(profile)
    req = svc.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        try:
            status, resp = req.next_chunk()
            if status:
                log.info("youtube upload %d%%", int(status.progress() * 100))
        except Exception as e:
            if "quotaExceeded" in str(e):
                from ..genvis import ProviderExhausted
                raise ProviderExhausted("youtube", "YouTube daily upload quota exceeded") from e
            raise
    vid = resp["id"]
    log.info("youtube uploaded: https://youtu.be/%s", vid)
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


def delete_video(video_id: str, profile: str = "") -> None:
    """Permanently delete a YouTube video (requires youtube.force-ssl scope)."""
    svc = _service(profile)
    svc.videos().delete(id=video_id).execute()
    log.info("youtube deleted: https://youtu.be/%s", video_id)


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
    flow = InstalledAppFlow.from_client_config(cfg, scopes())
    creds = flow.run_local_server(host="localhost", bind_addr="0.0.0.0", port=8080, open_browser=False,
                                  access_type="offline", prompt="consent",
                                  authorization_prompt_message="Open this URL in your browser:\n{url}\n")
    print("\nAdd this to your .env:\nYOUTUBE_REFRESH_TOKEN=" + creds.refresh_token)


REDIRECT = "http://localhost"
AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"


def auth_url(profile: str) -> str:
    """Consent URL for a channel's OAuth *web* client whose only redirect URI is http://localhost: after approving, the
    browser lands on a page that fails to load; copy that page's address and pass it to `exchange_code`."""
    return AUTH_URI + "?" + urlencode({
        "client_id": os.environ[_key("CLIENT_ID", profile)], "redirect_uri": REDIRECT, "response_type": "code",
        "scope": " ".join(scopes()), "access_type": "offline", "prompt": "consent"})


def exchange_code(profile: str, code_or_url: str) -> str:
    """Trade the authorisation code (or the whole http://localhost/?code=... address) for a refresh token."""
    code = parse_qs(urlparse(code_or_url).query).get("code", [code_or_url])[0] if "code=" in code_or_url else code_or_url.strip()
    r = requests.post(TOKEN_URI, timeout=30, data={
        "code": code, "client_id": os.environ[_key("CLIENT_ID", profile)], "client_secret": os.environ[_key("CLIENT_SECRET", profile)],
        "redirect_uri": REDIRECT, "grant_type": "authorization_code"})
    token = r.json().get("refresh_token") if r.ok else None
    if not token:
        raise RuntimeError(f"Google did not return a refresh token ({r.status_code}: {r.text[:200]}); the code is single-use and "
                           "expires in minutes, so open the URL again and approve with the cartoon channel's account")
    return token
