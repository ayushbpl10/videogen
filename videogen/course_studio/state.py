"""SHA-256 idempotent publish ledger so partial platform failures retry only what failed."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def file_sha256(path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def metadata_sha256(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass
class PublishLedger:
    path: Path
    data: dict[str, Any] = field(default_factory=lambda: {"version": 1, "courses": {}, "lectures": {}})

    @classmethod
    def load(cls, path: Path) -> "PublishLedger":
        if not path.is_file():
            return cls(path=path)
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        raw.setdefault("version", 1)
        raw.setdefault("courses", {})
        raw.setdefault("lectures", {})
        return cls(path=path, data=raw)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, sort_keys=True, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def get_course_ref(self, course_id: str, platform: str) -> dict[str, Any] | None:
        return self.data["courses"].get(course_id, {}).get(platform)

    def set_course_ref(self, course_id: str, platform: str, ref: dict[str, Any]) -> None:
        self.data["courses"].setdefault(course_id, {})[platform] = {
            **ref,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

    def get_lecture_entry(self, lecture_id: str, platform: str) -> dict[str, Any] | None:
        return self.data["lectures"].get(lecture_id, {}).get(platform)

    def needs_upload(self, lecture_id: str, platform: str, fingerprint: str) -> bool:
        entry = self.get_lecture_entry(lecture_id, platform)
        if not entry or entry.get("status") != "published":
            return True
        return entry.get("fingerprint") != fingerprint

    def record_lecture(
        self,
        lecture_id: str,
        platform: str,
        fingerprint: str,
        status: str,
        remote_id: str = "",
        remote_url: str = "",
        error: str = "",
    ) -> None:
        self.data["lectures"].setdefault(lecture_id, {})[platform] = {
            "status": status,
            "fingerprint": fingerprint,
            "remote_id": remote_id,
            "remote_url": remote_url,
            "error": error,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
