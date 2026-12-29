"""Registry of tiered course publishing adapters."""
from __future__ import annotations

from typing import Any

from .base import CourseRemoteRef, PlatformPublisher, PublishResult, artifact_fingerprint
from .gumroad import GumroadPublisher
from .moodle import MoodlePublisher
from .teachable import TeachablePublisher
from .thinkific import ThinkificPublisher
from .udemy_bundle import UdemyBundlePublisher
from .vimeo import VimeoPublisher
from .youtube import YouTubeCoursePublisher

PUBLISHERS: dict[str, type[Any]] = {
    "udemy_bundle": UdemyBundlePublisher,
    "youtube": YouTubeCoursePublisher,
    "teachable": TeachablePublisher,
    "gumroad": GumroadPublisher,
    "vimeo": VimeoPublisher,
    "thinkific": ThinkificPublisher,
    "moodle": MoodlePublisher,
}


def get_publisher(name: str) -> PlatformPublisher:
    cls = PUBLISHERS.get(name)
    if cls is None:
        raise KeyError(f"Unknown publisher '{name}'. Available: {sorted(PUBLISHERS)}")
    return cls()


def list_publishers() -> list[dict[str, str]]:
    out = []
    for name in sorted(PUBLISHERS):
        pub = PUBLISHERS[name]()
        out.append({"name": name, "tier": pub.tier, "configured": "yes" if pub.configured() else "no"})
    return out


__all__ = [
    "CourseRemoteRef",
    "PUBLISHERS",
    "PlatformPublisher",
    "PublishResult",
    "artifact_fingerprint",
    "get_publisher",
    "list_publishers",
]
