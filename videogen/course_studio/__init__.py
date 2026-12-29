"""Course Studio: multi-lecture technical tutorial pipeline and tiered multi-platform publisher."""
from .manifest import (
    CourseManifest,
    Lecture,
    LectureArtifact,
    Reference,
    Section,
    VoiceConfig,
    load_manifest,
    resolve_artifact,
)
from .pronunciation import normalize_for_tts
from .qa import QAReport, check_course, check_lecture
from .state import PublishLedger, file_sha256

__all__ = [
    "CourseManifest",
    "Lecture",
    "LectureArtifact",
    "PublishLedger",
    "QAReport",
    "Reference",
    "Section",
    "VoiceConfig",
    "check_course",
    "check_lecture",
    "file_sha256",
    "load_manifest",
    "normalize_for_tts",
    "resolve_artifact",
]
