"""Persistent cross-portal publishing progress tracker (manual + automated state)."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

PORTAL_STATUSES = (
    "not_started",
    "ready_to_upload",
    "in_progress",
    "submitted_for_review",
    "live",
    "blocked",
    "skipped",
)

UDEMY_CHECKLIST: tuple[tuple[str, str], ...] = (
    ("course_shell_created", "Course shell created"),
    ("ai_disclosure_added", "AI disclosure on line 1"),
    ("videos_uploaded", "Videos bulk-uploaded"),
    ("captions_attached", "SRT captions attached"),
    ("quizzes_imported", "Quiz CSVs imported"),
    ("submitted_for_review", "Submitted for review"),
    ("live", "Live on Udemy"),
)

API_CHECKLIST: tuple[tuple[str, str], ...] = (
    ("credentials_configured", "Credentials in .env"),
    ("dry_run_passed", "Dry-run verified"),
    ("course_synced", "Course/playlist synced"),
    ("videos_uploaded", "Videos uploaded"),
    ("review_complete", "QA / thumbnails checked"),
    ("live", "Live / public"),
)


def checklist_for_portal(portal: str) -> tuple[tuple[str, str], ...]:
    return UDEMY_CHECKLIST if portal == "udemy_bundle" else API_CHECKLIST


def _validate_url(url: str) -> str:
    clean = url.strip()
    if not clean:
        return ""
    parsed = urlparse(clean)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid URL (must start with http:// or https://): {clean}")
    return clean[:500]


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


class PortalProgressStore:
    """Stores manual status, checklists, live URLs, and notes per (course_id, portal)."""

    def __init__(self, path: Path, data: dict[str, Any] | None = None) -> None:
        self.path = path
        self.data: dict[str, Any] = data if isinstance(data, dict) else {"courses": {}}
        if "courses" not in self.data or not isinstance(self.data["courses"], dict):
            self.data["courses"] = {}

    @classmethod
    def load(cls, path: Path) -> PortalProgressStore:
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                return cls(path, loaded)
            except (json.JSONDecodeError, OSError):
                return cls(path)
        return cls(path)

    def get(self, course_id: str, portal: str) -> dict[str, Any]:
        c_map = self.data["courses"].get(course_id) or {}
        entry = c_map.get(portal) or {}
        return entry if isinstance(entry, dict) else {}

    def update(
        self,
        course_id: str,
        portal: str,
        *,
        status: str | None = None,
        live_url: str | None = None,
        notes: str | None = None,
        checklist: dict[str, bool] | None = None,
        check: list[str] | None = None,
        uncheck: list[str] | None = None,
    ) -> dict[str, Any]:
        valid_keys = {k for k, _ in checklist_for_portal(portal)}
        existing = dict(self.get(course_id, portal))
        cur_checks = dict(existing.get("checklist") or {})

        if status is not None and status != "":
            if status not in PORTAL_STATUSES:
                raise ValueError(f"Invalid status '{status}'. Allowed: {', '.join(PORTAL_STATUSES)}")
            existing["status"] = status
        if live_url is not None:
            existing["live_url"] = _validate_url(live_url)
        if notes is not None:
            existing["notes"] = str(notes).strip()[:1000]
        if checklist is not None:
            for k, v in checklist.items():
                if k in valid_keys:
                    cur_checks[k] = bool(v)
        for k in check or ():
            if k in valid_keys:
                cur_checks[k] = True
        for k in uncheck or ():
            if k in valid_keys:
                cur_checks[k] = False

        existing["checklist"] = {k: bool(cur_checks.get(k, False)) for k, _ in checklist_for_portal(portal)}
        existing["updated_at"] = datetime.now(timezone.utc).isoformat()

        self.data["courses"].setdefault(course_id, {})[portal] = existing
        self.save()
        return existing

    def save(self) -> None:
        _atomic_write_json(self.path, self.data)


def derive_portal_row(
    *,
    course_id: str,
    portal_info: dict[str, str],
    total_lectures: int,
    mp4_count: int,
    published_count: int,
    failed_count: int,
    last_error: str,
    last_ledger_at: str,
    remote_url: str,
    manual_entry: dict[str, Any],
) -> dict[str, Any]:
    """Merge automated ledger/env facts with manual checklist & overrides."""
    pname = portal_info["name"]
    tier = portal_info["tier"]
    configured = portal_info.get("configured") == "yes"
    defs = checklist_for_portal(pname)
    stored_checks = manual_entry.get("checklist") or {}
    checks: dict[str, bool] = {k: bool(stored_checks.get(k, False)) for k, _ in defs}

    # Auto-tick objective facts without erasing manual ticks
    if pname != "udemy_bundle" and configured:
        checks["credentials_configured"] = True
    if remote_url and pname != "udemy_bundle":
        checks["course_synced"] = True
    if total_lectures > 0 and published_count >= total_lectures and pname != "udemy_bundle":
        checks["videos_uploaded"] = True
    if pname == "udemy_bundle" and total_lectures > 0 and published_count >= total_lectures:
        # Bundle is fully built locally (does not mean uploaded to Udemy web yet)
        pass

    manual_status = str(manual_entry.get("status") or "").strip()
    if manual_status in PORTAL_STATUSES and manual_status != "not_started":
        effective_status = manual_status
    elif pname == "udemy_bundle":
        if checks.get("live"):
            effective_status = "live"
        elif checks.get("submitted_for_review"):
            effective_status = "submitted_for_review"
        elif any(checks.values()):
            effective_status = "in_progress"
        elif total_lectures > 0 and mp4_count >= total_lectures:
            effective_status = "ready_to_upload"
        elif mp4_count > 0:
            effective_status = "in_progress"
        else:
            effective_status = "not_started"
    else:
        if total_lectures > 0 and published_count >= total_lectures:
            effective_status = "live"
        elif published_count > 0:
            effective_status = "in_progress"
        elif failed_count > 0:
            effective_status = "blocked"
        elif configured and mp4_count > 0:
            effective_status = "ready_to_upload"
        else:
            effective_status = "not_started"

    live_url = str(manual_entry.get("live_url") or "")
    display_url = live_url or (remote_url if remote_url.startswith("http") else "")
    notes = str(manual_entry.get("notes") or "")
    updated_at = str(manual_entry.get("updated_at") or last_ledger_at or "")

    # Actionable next step hint
    if effective_status == "live":
        next_action = "Live — share link"
    elif effective_status == "skipped":
        next_action = "Skipped intentionally"
    elif effective_status == "submitted_for_review":
        next_action = "Waiting for platform review"
    elif pname == "udemy_bundle":
        if mp4_count < total_lectures:
            next_action = f"Render remaining MP4s ({mp4_count}/{total_lectures})"
        else:
            missing_step = next((lbl for k, lbl in defs if not checks.get(k)), "")
            next_action = f"Next: {missing_step}" if missing_step else "All manual steps checked"
    elif not configured:
        next_action = f"Add {pname.upper()} keys to .env"
    elif "uploadLimitExceeded" in last_error or "quotaExceeded" in last_error:
        next_action = "Daily YouTube cap hit — auto-retries at 09:00"
    elif failed_count > 0:
        next_action = f"Fix error ({failed_count} failed)"
    elif mp4_count == 0:
        next_action = "Render MP4s first"
    elif published_count < total_lectures:
        next_action = f"Ready to upload ({total_lectures - published_count} remaining)"
    else:
        next_action = "All lectures uploaded"

    done_checks = sum(1 for v in checks.values() if v)
    return {
        "course_id": course_id,
        "portal": pname,
        "tier": tier,
        "configured": configured,
        "status": effective_status,
        "manual_status": manual_status,
        "published_count": published_count,
        "failed_count": failed_count,
        "total_lectures": total_lectures,
        "mp4_count": mp4_count,
        "live_url": live_url,
        "remote_url": remote_url if remote_url.startswith("http") else "",
        "display_url": display_url,
        "bundle_path": remote_url if pname == "udemy_bundle" else "",
        "notes": notes,
        "last_error": last_error[:300],
        "updated_at": updated_at,
        "next_action": next_action,
        "checklist": checks,
        "checklist_labels": [{"key": k, "label": lbl, "done": checks[k]} for k, lbl in defs],
        "checklist_done": done_checks,
        "checklist_total": len(defs),
    }
