"""Canonical course manifest schema and artifact resolution."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

VALID_STAGES = ("stable", "preview", "incubator")
UDEMY_AI_DISCLOSURE = "This course contains the use of artificial intelligence"


@dataclass(frozen=True)
class Reference:
    label: str
    url: str


@dataclass(frozen=True)
class VoiceConfig:
    mode: str = "tts_with_human_override"
    draft_provider: str = "kokoro"
    production_provider: str = "gemini_tts"
    fallback_provider: str = "elevenlabs"


@dataclass(frozen=True)
class Lecture:
    id: str
    slug: str
    title: str
    section_id: str
    section_index: int
    lecture_index: int
    jdk: str = "25"
    feature_stage: str = "stable"
    jeps: tuple[str, ...] = ()
    preview_free: bool = False
    duration_target_sec: int = 600
    summary: str = ""
    references: tuple[Reference, ...] = ()
    tags: tuple[str, ...] = ()
    source_course: str = ""
    source_lecture: str = ""

    @property
    def file_stem(self) -> str:
        return f"{self.section_index:02d}-{self.lecture_index:02d}-{self.slug}"

    @property
    def stage_badge(self) -> str:
        if self.feature_stage == "preview":
            return f"PREVIEW (JDK {self.jdk} --enable-preview)"
        if self.feature_stage == "incubator":
            return f"INCUBATOR (JDK {self.jdk} --add-modules)"
        return f"STABLE (JDK {self.jdk})"


@dataclass(frozen=True)
class Section:
    id: str
    title: str
    index: int
    lectures: tuple[Lecture, ...] = ()


@dataclass(frozen=True)
class CourseManifest:
    id: str
    title: str
    subtitle: str
    description: str
    language: str
    audience: str
    jdk_baseline: str
    jdk_latest: str
    ai_assisted: bool
    ai_disclosure: str
    repo_url: str
    voice: VoiceConfig
    requirements: tuple[str, ...]
    learning_objectives: tuple[str, ...]
    targets: tuple[str, ...]
    sections: tuple[Section, ...]

    def all_lectures(self) -> list[Lecture]:
        return [lec for sec in self.sections for lec in sec.lectures]

    def get_lecture(self, lecture_id: str) -> Lecture:
        for lec in self.all_lectures():
            if lec.id == lecture_id:
                return lec
        raise KeyError(f"Lecture not found in manifest: {lecture_id}")

    def udemy_description(self) -> str:
        desc = self.description.strip()
        if self.ai_assisted:
            phrase = self.ai_disclosure.strip() or UDEMY_AI_DISCLOSURE
            if not desc.lower().startswith(phrase.lower()):
                return f"{phrase}\n\n{desc}"
        return desc


@dataclass(frozen=True)
class LectureArtifact:
    lecture: Lecture
    directory: Path
    video: Path | None = None
    captions_srt: Path | None = None
    thumbnail: Path | None = None
    notes_md: Path | None = None
    code_zip: Path | None = None
    quiz_json: Path | None = None
    narration_override: Path | None = None

    def missing_required(self) -> list[str]:
        missing: list[str] = []
        if not self.video or not self.video.is_file():
            missing.append("video_1080p.mp4")
        if not self.captions_srt or not self.captions_srt.is_file():
            missing.append("captions_en.srt")
        return missing


def _pick_file(directory: Path, *names: str) -> Path | None:
    for name in names:
        candidate = directory / name
        if candidate.is_file():
            return candidate
    return None


def resolve_artifact(lecture: Lecture, library_root: Path) -> LectureArtifact:
    """Resolve rendered lecture files inside `<library_root>/<course_id>/<lecture.id>/`."""
    d = library_root / lecture.id
    return LectureArtifact(
        lecture=lecture,
        directory=d,
        video=_pick_file(d, "video_1080p.mp4", "long.mp4", f"{lecture.file_stem}.mp4"),
        captions_srt=_pick_file(d, "captions_en.srt", "captions.srt", f"{lecture.file_stem}.srt"),
        thumbnail=_pick_file(d, "thumbnail_1280x720.jpg", "thumbnail.jpg", "thumbnail.png"),
        notes_md=_pick_file(d, "lesson_notes.md", "notes.md"),
        code_zip=_pick_file(d, "code.zip", f"{lecture.file_stem}-code.zip"),
        quiz_json=_pick_file(d, "quiz.json"),
        narration_override=_pick_file(d, "narration.wav", "narration_override.wav"),
    )


def _require_str(mapping: dict[str, Any], key: str, ctx: str) -> str:
    val = mapping.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"{ctx}: missing or empty required field '{key}'")
    return val.strip()


def load_manifest(path: str | Path) -> CourseManifest:
    """Load and validate a course YAML manifest."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError("Course manifest must be a YAML mapping")
    c = raw.get("course")
    if not isinstance(c, dict):
        raise ValueError("Course manifest missing top-level 'course' mapping")

    voice_raw = c.get("voice") or {}
    voice = VoiceConfig(
        mode=str(voice_raw.get("mode", "tts_with_human_override")),
        draft_provider=str(voice_raw.get("draft_provider", "kokoro")),
        production_provider=str(voice_raw.get("production_provider", "gemini_tts")),
        fallback_provider=str(voice_raw.get("fallback_provider", "elevenlabs")),
    )

    sections_raw = raw.get("sections")
    if not isinstance(sections_raw, list) or not sections_raw:
        raise ValueError("Course manifest must contain at least one section")

    seen_ids: set[str] = set()
    sections: list[Section] = []
    for s_idx, s_raw in enumerate(sections_raw):
        if not isinstance(s_raw, dict):
            raise ValueError(f"Section index {s_idx} must be a mapping")
        sec_id = _require_str(s_raw, "id", f"section[{s_idx}]")
        sec_title = _require_str(s_raw, "title", f"section[{sec_id}]")
        lectures_raw = s_raw.get("lectures")
        if not isinstance(lectures_raw, list) or not lectures_raw:
            raise ValueError(f"Section '{sec_id}' must contain at least one lecture")

        lectures: list[Lecture] = []
        for l_idx, l_raw in enumerate(lectures_raw, start=1):
            if not isinstance(l_raw, dict):
                raise ValueError(f"Section '{sec_id}' lecture[{l_idx}] must be a mapping")
            lec_id = _require_str(l_raw, "id", f"section[{sec_id}].lecture[{l_idx}]")
            if lec_id in seen_ids:
                raise ValueError(f"Duplicate lecture id: {lec_id}")
            seen_ids.add(lec_id)
            stage = str(l_raw.get("feature_stage", "stable")).strip().lower()
            if stage not in VALID_STAGES:
                raise ValueError(f"Lecture '{lec_id}': invalid feature_stage '{stage}' (expected {VALID_STAGES})")
            refs = tuple(
                Reference(label=str(r["label"]).strip(), url=str(r["url"]).strip())
                for r in (l_raw.get("references") or [])
                if isinstance(r, dict) and r.get("label") and r.get("url")
            )
            lectures.append(
                Lecture(
                    id=lec_id,
                    slug=_require_str(l_raw, "slug", f"lecture[{lec_id}]"),
                    title=_require_str(l_raw, "title", f"lecture[{lec_id}]"),
                    section_id=sec_id,
                    section_index=s_idx,
                    lecture_index=l_idx,
                    jdk=str(l_raw.get("jdk", c.get("jdk_baseline", "25"))),
                    feature_stage=stage,
                    jeps=tuple(str(j) for j in (l_raw.get("jeps") or [])),
                    preview_free=bool(l_raw.get("preview_free", False)),
                    duration_target_sec=int(l_raw.get("duration_target_sec", 600)),
                    summary=str(l_raw.get("summary", "")).strip(),
                    references=refs,
                    tags=tuple(str(t) for t in (l_raw.get("tags") or [])),
                    source_course=str(l_raw.get("source_course", "")).strip(),
                    source_lecture=str(l_raw.get("source_lecture", "")).strip(),
                )
            )
        sections.append(Section(id=sec_id, title=sec_title, index=s_idx, lectures=tuple(lectures)))

    ai_assisted = bool(c.get("ai_assisted", True))
    ai_disclosure = str(c.get("ai_disclosure", UDEMY_AI_DISCLOSURE if ai_assisted else "")).strip()
    return CourseManifest(
        id=_require_str(c, "id", "course"),
        title=_require_str(c, "title", "course"),
        subtitle=str(c.get("subtitle", "")).strip(),
        description=str(c.get("description", "")).strip(),
        language=str(c.get("language", "en")).strip(),
        audience=str(c.get("audience", "intermediate")).strip(),
        jdk_baseline=str(c.get("jdk_baseline", "25")).strip(),
        jdk_latest=str(c.get("jdk_latest", "27")).strip(),
        ai_assisted=ai_assisted,
        ai_disclosure=ai_disclosure,
        repo_url=str(c.get("repo_url", "")).strip(),
        voice=voice,
        requirements=tuple(str(x) for x in (c.get("requirements") or [])),
        learning_objectives=tuple(str(x) for x in (c.get("learning_objectives") or [])),
        targets=tuple(str(x) for x in (c.get("targets") or [])),
        sections=tuple(sections),
    )
