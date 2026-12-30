"""Thorough pre-upload Review Gate checking Audio, Video, Captions, Accuracy, and Learning Quality.

Combines:
  1. Real ffprobe + ffmpeg signal analysis (silence ratio, LUFS loudness, true peak clipping,
     black frames, resolution, fps, codec, stereo, A/V stream drift, SRT sync)
  2. Educational & technical accuracy checks (speaking pace WPM, scene structure, slide density,
     placeholder text, OpenJDK JEP citations, quiz validity & explanations, companion code sanity)
  3. Persistent human sign-off checklist (facts, audio, video, learning flow) invalidated
     automatically whenever the lecture MP4/storyboard/SRT/quiz SHA-256 fingerprint changes.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .manifest import CourseManifest, Lecture, LectureArtifact, load_manifest, resolve_artifact
from .state import file_sha256
from .storyboard import Storyboard, load_storyboard

SIGN_OFF_CHECKS: tuple[tuple[str, str], ...] = (
    ("facts_verified", "Facts, JDK versions & JEPs verified"),
    ("audio_checked", "Audio listened: clear voice, pace & no glitches"),
    ("video_checked", "Video watched: readable slides/code & synced captions"),
    ("learning_flow_ok", "Explanations, examples & quiz support learning"),
)

PLACEHOLDER_TOKENS = (
    "TODO",
    "FIXME",
    "TBD",
    "LOREM IPSUM",
    "INSERT HERE",
    "REPLACE ME",
    "COMING SOON",
    "EXAMPLE.COM",
)

_SRT_TIME_RE = re.compile(r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})")
_SILENCE_DUR_RE = re.compile(r"silence_duration:\s*([0-9.]+)")
_BLACK_DUR_RE = re.compile(r"black_duration:\s*([0-9.]+)")
_LUFS_I_RE = re.compile(r"\bI:\s*(-?[0-9.]+)\s*LUFS")
_TRUE_PEAK_RE = re.compile(r"\bPeak:\s*(-?[0-9.]+)\s*dBFS")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    payload = json.dumps(data, indent=2, ensure_ascii=False)
    tmp.write_text(payload, encoding="utf-8")
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt < 5:
                time.sleep(0.15 * (attempt + 1))
    # Final fallback for Windows transient file locks while a reader holds the handle
    path.write_text(payload, encoding="utf-8")
    try:
        tmp.unlink(missing_ok=True)
    except OSError:
        pass


def _hms_to_sec(h: str, m: str, s: str, ms: str) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def _parse_fps(raw: str) -> float:
    raw = (raw or "").strip()
    if "/" in raw:
        num, den = raw.split("/", 1)
        try:
            d = float(den)
            return float(num) / d if d else 0.0
        except ValueError:
            return 0.0
    try:
        return float(raw)
    except ValueError:
        return 0.0


def lecture_content_fingerprint(
    artifact: LectureArtifact,
    sb_path: Path | None,
) -> str:
    """Hash all assets relevant to educational/AV sign-off so any edit resets stale approval."""
    import hashlib

    h = hashlib.sha256()
    for label, p in (
        ("sb", sb_path),
        ("mp4", artifact.video),
        ("srt", artifact.captions_srt),
        ("quiz", artifact.quiz_json),
        ("notes", artifact.notes_md),
    ):
        if p and p.is_file():
            h.update(f"{label}:{file_sha256(p)}\n".encode("utf-8"))
        else:
            h.update(f"{label}:MISSING\n".encode("utf-8"))
    return h.hexdigest()


def parse_srt_metrics(srt_path: Path) -> dict[str, Any]:
    """Validate SRT structure, monotonic timestamps, overlaps, and spoken word count."""
    text = srt_path.read_text(encoding="utf-8-sig", errors="replace")
    blocks = [b.strip() for b in re.split(r"\r?\n\r?\n+", text.strip()) if b.strip()]
    cues = 0
    prev_end = 0.0
    overlaps = 0
    invalid = 0
    max_end = 0.0
    words = 0
    for block in blocks:
        lines = block.splitlines()
        m = None
        time_idx = -1
        for i, line in enumerate(lines[:3]):
            m = _SRT_TIME_RE.search(line)
            if m:
                time_idx = i
                break
        if not m:
            continue
        start = _hms_to_sec(*m.groups()[:4])
        end = _hms_to_sec(*m.groups()[4:])
        cues += 1
        if end <= start or start < 0:
            invalid += 1
        if start + 0.05 < prev_end:
            overlaps += 1
        prev_end = max(prev_end, end)
        max_end = max(max_end, end)
        cue_text = " ".join(lines[time_idx + 1 :])
        words += len(cue_text.split())
    return {
        "cues": cues,
        "invalid_cues": invalid,
        "overlaps": overlaps,
        "end_sec": round(max_end, 2),
        "words": words,
    }


def analyze_media_signals(video_path: Path) -> dict[str, Any]:
    """Inspect real MP4 streams (ffprobe) plus silence, loudness/clipping, and black frames (ffmpeg)."""
    out: dict[str, Any] = {"ffprobe_ok": False, "ffmpeg_ok": False}
    if not shutil.which("ffprobe"):
        out["ffprobe_missing"] = True
        return out

    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration,size:stream=codec_type,codec_name,width,height,pix_fmt,r_frame_rate,channels,sample_rate,duration",
            "-of",
            "json",
            str(video_path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if probe.returncode != 0:
        out["ffprobe_error"] = probe.stderr.strip() or f"ffprobe exit {probe.returncode}"
        return out

    info = json.loads(probe.stdout)
    fmt = info.get("format") or {}
    streams = info.get("streams") or []
    v_streams = [s for s in streams if s.get("codec_type") == "video"]
    a_streams = [s for s in streams if s.get("codec_type") == "audio"]
    total_dur = float(fmt.get("duration") or 0.0)
    size_bytes = int(fmt.get("size") or video_path.stat().st_size)

    out["ffprobe_ok"] = True
    out["duration_sec"] = round(total_dur, 2)
    out["size_bytes"] = size_bytes
    if v_streams:
        vs = v_streams[0]
        out["video"] = {
            "codec": vs.get("codec_name", ""),
            "width": int(vs.get("width") or 0),
            "height": int(vs.get("height") or 0),
            "pix_fmt": vs.get("pix_fmt", ""),
            "fps": round(_parse_fps(vs.get("r_frame_rate", "")), 2),
            "duration_sec": round(float(vs.get("duration") or total_dur), 2),
        }
    if a_streams:
        aus = a_streams[0]
        out["audio"] = {
            "codec": aus.get("codec_name", ""),
            "channels": int(aus.get("channels") or 0),
            "sample_rate": int(aus.get("sample_rate") or 0),
            "duration_sec": round(float(aus.get("duration") or total_dur), 2),
        }

    if not shutil.which("ffmpeg"):
        out["ffmpeg_missing"] = True
        return out

    # Single-pass audio analysis: silencedetect + ebur128 loudness & peak
    if a_streams:
        aproc = subprocess.run(
            [
                "ffmpeg",
                "-nostats",
                "-i",
                str(video_path),
                "-vn",
                "-af",
                "silencedetect=noise=-40dB:d=2.0,ebur128=peak=true",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        stderr_a = aproc.stderr or ""
        silences = [float(x) for x in _SILENCE_DUR_RE.findall(stderr_a)]
        lufs_matches = _LUFS_I_RE.findall(stderr_a)
        peak_matches = _TRUE_PEAK_RE.findall(stderr_a)
        total_silence = round(sum(silences), 2)
        out["audio_signals"] = {
            "silence_events": len(silences),
            "silence_total_sec": total_silence,
            "silence_max_sec": round(max(silences), 2) if silences else 0.0,
            "silence_ratio_pct": round((100.0 * total_silence / total_dur) if total_dur > 0 else 0.0, 1),
            "integrated_lufs": float(lufs_matches[-1]) if lufs_matches else None,
            "true_peak_dbfs": float(peak_matches[-1]) if peak_matches else None,
        }
        out["ffmpeg_ok"] = True

    # Video black-frame scan
    if v_streams:
        vproc = subprocess.run(
            [
                "ffmpeg",
                "-nostats",
                "-i",
                str(video_path),
                "-an",
                "-vf",
                "blackdetect=d=1.5:pix_th=0.05",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        stderr_v = vproc.stderr or ""
        blacks = [float(x) for x in _BLACK_DUR_RE.findall(stderr_v)]
        total_black = round(sum(blacks), 2)
        out["video_signals"] = {
            "black_events": len(blacks),
            "black_total_sec": total_black,
            "black_max_sec": round(max(blacks), 2) if blacks else 0.0,
            "black_ratio_pct": round((100.0 * total_black / total_dur) if total_dur > 0 else 0.0, 1),
        }
        out["ffmpeg_ok"] = True

    return out


def _add_finding(
    findings: list[dict[str, str]],
    severity: str,
    category: str,
    message: str,
) -> None:
    findings.append({"severity": severity, "category": category, "message": message})


def review_lecture(
    lecture: Lecture,
    sb: Storyboard | None,
    artifact: LectureArtifact,
    *,
    sb_path: Path | None = None,
    code_dir: Path | None = None,
    run_signals: bool = True,
) -> dict[str, Any]:
    """Run thorough Audio, Video, Captions, Accuracy & Education checks on one lecture."""
    findings: list[dict[str, str]] = []
    scores = {"audio": 100, "video": 100, "education": 100, "accuracy": 100, "captions": 100}
    metrics: dict[str, Any] = {}

    def err(cat: str, msg: str, pen: int = 35) -> None:
        _add_finding(findings, "error", cat, msg)
        scores[cat] = max(0, scores[cat] - pen)

    def warn(cat: str, msg: str, pen: int = 12) -> None:
        _add_finding(findings, "warning", cat, msg)
        scores[cat] = max(0, scores[cat] - pen)

    # 1. Storyboard & Educational Quality
    narration_words = 0
    if sb is None:
        err("education", "Missing storyboard.json", 100)
        err("accuracy", "Cannot verify content without storyboard.json", 100)
    else:
        metrics["scenes"] = len(sb.scenes)
        if not sb.scenes:
            err("education", "Storyboard has zero scenes", 80)
        elif len(sb.scenes) < 2:
            warn("education", "Single-scene lecture; add intro/recap for stronger learner retention", 15)

        all_refs: list[str] = [r.url for r in lecture.references]
        combined_text_parts: list[str] = [lecture.title, lecture.summary]
        dense_slides = 0
        for sc in sb.scenes:
            narration_words += len(sc.narration.split())
            blob = f"{sc.title} {sc.narration} {sc.callout}"
            combined_text_parts.append(blob)
            upper_blob = blob.upper()
            for tok in PLACEHOLDER_TOKENS:
                if tok in upper_blob:
                    err("accuracy", f"Scene '{sc.id}' contains placeholder text '{tok}'", 40)
            for ref in sc.references:
                url = ref.get("url", "") if isinstance(ref, dict) else getattr(ref, "url", "")
                if url:
                    all_refs.append(str(url))
            if len(sc.narration.split()) < 8:
                warn("education", f"Scene '{sc.id}' narration is very brief ({len(sc.narration.split())} words)", 8)
            bullets = getattr(sc, "bullets", ()) or ()
            if len(bullets) > 8:
                dense_slides += 1
        if dense_slides:
            warn("education", f"{dense_slides} slide(s) have >8 bullets (may overwhelm learners)", 10)
        metrics["narration_words"] = narration_words

        # Factual / JEP checks
        combined_lower = " ".join(combined_text_parts).lower()
        if lecture.feature_stage in ("preview", "incubator"):
            has_openjdk_ref = any("openjdk.org/jeps" in u.lower() or "jep" in u.lower() for u in all_refs)
            if not has_openjdk_ref:
                err("accuracy", f"{lecture.feature_stage} lecture must cite an official OpenJDK JEP URL", 45)
            if lecture.feature_stage not in combined_lower:
                warn("accuracy", f"Narration/slides should explicitly state this is a '{lecture.feature_stage}' feature", 15)
        for jep in lecture.jeps:
            if str(jep) not in combined_lower:
                warn("accuracy", f"Manifest lists JEP {jep} but it is never mentioned in storyboard", 10)

    # 2. Slides XML check
    slides_dir = artifact.directory / "slides"
    if not slides_dir.is_dir():
        err("video", "Missing slides/ directory", 30)
    else:
        svgs = sorted(slides_dir.glob("*.svg"))
        metrics["slides"] = len(svgs)
        if sb and len(svgs) != len(sb.scenes):
            err("video", f"Slide count mismatch: {len(svgs)} SVGs vs {len(sb.scenes)} scenes", 30)
        for svg in svgs:
            try:
                ET.fromstring(svg.read_text(encoding="utf-8"))
            except ET.ParseError as exc:
                err("video", f"Invalid SVG XML in {svg.name}: {exc}", 30)

    # 3. Quiz & Code Learning Checks
    if artifact.quiz_json and artifact.quiz_json.is_file():
        try:
            qdata = json.loads(artifact.quiz_json.read_text(encoding="utf-8-sig"))
            questions = qdata if isinstance(qdata, list) else qdata.get("questions", [])
            metrics["quiz_questions"] = len(questions)
            if not questions:
                warn("education", "quiz.json has 0 questions", 12)
            missing_expl = 0
            for qi, q in enumerate(questions, start=1):
                opts = q.get("options") or []
                if len(opts) < 2:
                    err("accuracy", f"Quiz Q{qi} has fewer than 2 answer options", 25)
                corr = str(q.get("correct", "")).strip()
                if corr.isdigit() and not (1 <= int(corr) <= len(opts)):
                    err("accuracy", f"Quiz Q{qi} correct answer index {corr} out of range (1..{len(opts)})", 30)
                if not str(q.get("explanation") or "").strip():
                    missing_expl += 1
            if missing_expl:
                warn("education", f"{missing_expl} quiz question(s) missing learning explanations", 10)
        except Exception as exc:
            err("accuracy", f"Invalid quiz.json: {exc}", 30)
    else:
        warn("education", "No quiz.json (quizzes reinforce retention & enable Udemy Practice Tests)", 10)

    if code_dir and code_dir.is_dir():
        java_files = sorted(code_dir.rglob("*.java"))
        metrics["java_files"] = len(java_files)
        for jf in java_files:
            src = jf.read_text(encoding="utf-8", errors="replace")
            if not src.strip():
                err("accuracy", f"Empty Java demo file: {jf.name}", 25)
            elif src.count("{") != src.count("}"):
                err("accuracy", f"Unbalanced braces in Java demo: {jf.name}", 30)
            for tok in ("TODO", "FIXME"):
                if tok in src.upper():
                    warn("accuracy", f"Placeholder '{tok}' in Java demo {jf.name}", 10)

    # 4. Captions (SRT) Check
    srt_metrics: dict[str, Any] = {}
    if not artifact.captions_srt or not artifact.captions_srt.is_file():
        err("captions", "Missing captions_en.srt", 80)
    else:
        srt_metrics = parse_srt_metrics(artifact.captions_srt)
        metrics["srt"] = srt_metrics
        if srt_metrics["cues"] == 0:
            err("captions", "captions_en.srt contains 0 valid subtitle cues", 80)
        if srt_metrics["invalid_cues"] > 0:
            err("captions", f"SRT has {srt_metrics['invalid_cues']} invalid timestamp cue(s)", 40)
        if srt_metrics["overlaps"] > 0:
            warn("captions", f"SRT has {srt_metrics['overlaps']} overlapping timestamp(s)", 15)
        if narration_words >= 20 and srt_metrics["words"] < int(narration_words * 0.7):
            warn("captions", f"SRT covers only {srt_metrics['words']}/{narration_words} spoken words", 20)

    # 5. Media (Audio & Video Signal) Checks
    media: dict[str, Any] = {}
    if not artifact.video or not artifact.video.is_file():
        err("video", "Missing video_1080p.mp4", 100)
        err("audio", "Missing video_1080p.mp4 (cannot verify audio)", 100)
    else:
        fsize = artifact.video.stat().st_size
        metrics["mp4_bytes"] = fsize
        if fsize < 50_000:
            err("video", f"MP4 file suspiciously small ({fsize} bytes)", 80)
        if run_signals:
            media = analyze_media_signals(artifact.video)
            metrics["media"] = media
            if media.get("ffprobe_missing"):
                warn("video", "ffprobe not installed; skipped deep stream inspection", 10)
                warn("audio", "ffprobe not installed; skipped deep audio inspection", 10)
            elif media.get("ffprobe_error"):
                err("video", f"ffprobe failed: {media['ffprobe_error']}", 80)
            elif media.get("ffprobe_ok"):
                dur = float(media.get("duration_sec") or 0.0)
                v = media.get("video") or {}
                a = media.get("audio") or {}
                if dur <= 0:
                    err("video", "Video duration is 0 seconds", 90)
                if not v:
                    err("video", "No video stream found", 90)
                else:
                    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
                    if h < 720:
                        err("video", f"Resolution {w}x{h} below Udemy 720p minimum", 60)
                    elif h < 1080:
                        warn("video", f"Resolution {w}x{h} below recommended 1080p", 12)
                    if w > 0 and h > 0 and abs((w / h) - (16 / 9)) > 0.03:
                        err("video", f"Aspect ratio {w}x{h} is not 16:9", 35)
                    if v.get("codec") not in ("h264",):
                        warn("video", f"Video codec '{v.get('codec')}' (recommended: h264)", 10)
                    if v.get("pix_fmt") not in ("yuv420p",):
                        warn("video", f"Pixel format '{v.get('pix_fmt')}' (recommended: yuv420p)", 10)
                    if float(v.get("fps") or 0) < 24:
                        warn("video", f"Frame rate {v.get('fps')} fps is below 24 fps", 10)
                if not a:
                    err("audio", "No audio stream found", 100)
                else:
                    ch = int(a.get("channels") or 0)
                    sr = int(a.get("sample_rate") or 0)
                    if ch < 2:
                        err("audio", f"Audio has {ch} channel(s); stereo (2ch) required", 35)
                    if sr < 44100:
                        warn("audio", f"Audio sample rate {sr} Hz below 44100 Hz", 15)
                    if v:
                        v_dur = float(v.get("duration_sec") or 0)
                        a_dur = float(a.get("duration_sec") or 0)
                        if a_dur - v_dur > 0.5:
                            err("audio", f"Audio may be cut off at end (audio={a_dur}s > video={v_dur}s)", 40)
                        elif v_dur - a_dur > 5.0:
                            err("audio", f"Trailing silence/hold too long (video={v_dur}s, audio={a_dur}s)", 35)
                        elif v_dur - a_dur > 1.5:
                            warn("audio", f"Final slide holds {v_dur - a_dur:.1f}s after narration ends (video={v_dur}s, audio={a_dur}s)", 8)

                # Caption sync vs actual video duration
                if srt_metrics.get("end_sec") and dur > 0:
                    drift = abs(float(srt_metrics["end_sec"]) - dur)
                    if drift > 8.0:
                        err("captions", f"Caption end ({srt_metrics['end_sec']}s) drifts {drift:.1f}s from video ({dur:.1f}s)", 35)
                    elif drift > 3.5:
                        warn("captions", f"Caption end ({srt_metrics['end_sec']}s) differs {drift:.1f}s from video ({dur:.1f}s)", 12)

                # Speaking pace (WPM) using real audio duration
                if dur > 0 and narration_words > 0:
                    wpm = round(narration_words / (dur / 60.0), 1)
                    metrics["speaking_wpm"] = wpm
                    if wpm < 40 or wpm > 220:
                        err("education", f"Speaking pace {wpm} WPM is extreme (target 110–170 WPM)", 40)
                    elif wpm < 95 or wpm > 185:
                        warn("education", f"Speaking pace {wpm} WPM outside comfortable 95–185 WPM learning band", 12)

                # Audio signals (silence + loudness + clipping)
                asig = media.get("audio_signals")
                if asig:
                    sil_pct = float(asig.get("silence_ratio_pct") or 0.0)
                    sil_max = float(asig.get("silence_max_sec") or 0.0)
                    lufs = asig.get("integrated_lufs")
                    peak = asig.get("true_peak_dbfs")
                    if sil_pct >= 40.0 or sil_max >= 8.0:
                        err("audio", f"Excessive silence detected ({sil_pct}% total, max gap {sil_max}s)", 50)
                    elif sil_pct >= 20.0 or sil_max >= 3.5:
                        warn("audio", f"Noticeable silence gap ({sil_pct}% total, max gap {sil_max}s)", 15)
                    if lufs is not None:
                        if lufs < -35.0:
                            err("audio", f"Audio nearly silent/inaudible ({lufs} LUFS; target -16 LUFS)", 60)
                        elif lufs > -6.0:
                            err("audio", f"Audio excessively loud/compressed ({lufs} LUFS; target -16 LUFS)", 40)
                        elif lufs < -20.0 or lufs > -12.0:
                            warn("audio", f"Loudness {lufs} LUFS outside -20..-12 LUFS target band", 12)
                    if peak is not None:
                        if peak > 0.0:
                            err("audio", f"Audio clipping detected (true peak {peak} dBFS > 0.0)", 45)
                        elif peak > -0.5:
                            warn("audio", f"Audio peak very hot ({peak} dBFS; recommended <= -1.0 dBFS)", 10)

                # Video black-frame signals
                vsig = media.get("video_signals")
                if vsig:
                    b_pct = float(vsig.get("black_ratio_pct") or 0.0)
                    b_max = float(vsig.get("black_max_sec") or 0.0)
                    if b_pct >= 20.0 or b_max >= 3.0:
                        err("video", f"Black/blank video detected ({b_pct}% total, max {b_max}s)", 55)
                    elif b_max >= 1.5:
                        warn("video", f"Brief black segment detected ({b_max}s)", 12)

    if not artifact.notes_md or not artifact.notes_md.is_file():
        warn("education", "Missing lesson_notes.md summary/references", 8)

    errors_count = sum(1 for f in findings if f["severity"] == "error")
    warnings_count = sum(1 for f in findings if f["severity"] == "warning")
    overall_score = round(
        scores["audio"] * 0.28
        + scores["video"] * 0.24
        + scores["education"] * 0.20
        + scores["accuracy"] * 0.20
        + scores["captions"] * 0.08
    )
    if errors_count > 0:
        verdict = "fail"
    elif overall_score < 75 or warnings_count >= 3:
        verdict = "needs_attention"
    else:
        verdict = "pass"

    return {
        "lecture_id": lecture.id,
        "title": lecture.title,
        "file_stem": lecture.file_stem,
        "feature_stage": lecture.feature_stage,
        "jdk": lecture.jdk,
        "fingerprint": lecture_content_fingerprint(artifact, sb_path),
        "checked_at": _now(),
        "verdict": verdict,
        "score": overall_score,
        "scores": scores,
        "errors_count": errors_count,
        "warnings_count": warnings_count,
        "findings": findings,
        "metrics": metrics,
    }


class ReviewGateStore:
    """Persists automated audit results & human educational sign-offs per course."""

    def __init__(self, path: Path, data: dict[str, Any] | None = None) -> None:
        self.path = path
        self.data: dict[str, Any] = data if isinstance(data, dict) else {"version": 1, "course_id": "", "updated_at": "", "lectures": {}}
        if "lectures" not in self.data or not isinstance(self.data["lectures"], dict):
            self.data["lectures"] = {}

    @classmethod
    def load(cls, path: Path, course_id: str = "") -> ReviewGateStore:
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8-sig"))
                loaded.setdefault("course_id", course_id)
                return cls(path, loaded)
            except (json.JSONDecodeError, OSError):
                pass
        return cls(path, {"version": 1, "course_id": course_id, "updated_at": "", "lectures": {}})

    def get(self, lecture_id: str) -> dict[str, Any]:
        entry = self.data["lectures"].get(lecture_id) or {}
        return dict(entry) if isinstance(entry, dict) else {}

    def set_audit(self, lecture_id: str, audit: dict[str, Any]) -> dict[str, Any]:
        existing = self.get(lecture_id)
        old_fp = str(existing.get("auto", {}).get("fingerprint") or existing.get("fingerprint") or "")
        human = dict(existing.get("human") or {})
        new_fp = str(audit.get("fingerprint") or "")
        if old_fp and new_fp and old_fp != new_fp and human.get("status") == "approved":
            human = {
                "status": "pending",
                "checks": {k: False for k, _ in SIGN_OFF_CHECKS},
                "reviewer": "",
                "note": "Reset automatically: lecture assets changed since last sign-off",
                "updated_at": _now(),
            }
        elif not human:
            human = {
                "status": "pending",
                "checks": {k: False for k, _ in SIGN_OFF_CHECKS},
                "reviewer": "",
                "note": "",
                "updated_at": "",
            }
        entry = {
            "lecture_id": lecture_id,
            "fingerprint": new_fp,
            "auto": audit,
            "human": human,
            "updated_at": _now(),
        }
        self.data["lectures"][lecture_id] = entry
        return entry

    def set_human_signoff(
        self,
        lecture_id: str,
        *,
        status: str,
        checks: dict[str, bool] | None = None,
        reviewer: str = "owner",
        note: str = "",
    ) -> dict[str, Any]:
        if status not in ("pending", "approved", "changes_requested"):
            raise ValueError(f"Invalid sign-off status: {status}")
        entry = self.get(lecture_id)
        if not entry:
            raise KeyError(f"Lecture '{lecture_id}' has not been audited by the review gate yet")
        auto_verdict = str((entry.get("auto") or {}).get("verdict") or "")
        valid_keys = {k for k, _ in SIGN_OFF_CHECKS}
        cur_checks = dict((entry.get("human") or {}).get("checks") or {})
        if checks is not None:
            for k, v in checks.items():
                if k in valid_keys:
                    cur_checks[k] = bool(v)
        normalized = {k: bool(cur_checks.get(k, False)) for k, _ in SIGN_OFF_CHECKS}
        if status == "approved":
            if auto_verdict == "fail":
                raise ValueError(f"Cannot approve '{lecture_id}' while automated review gate verdict is FAIL")
            if not all(normalized.values()):
                raise ValueError("All 4 sign-off checks (facts, audio, video, learning flow) must be checked to approve")
        entry["human"] = {
            "status": status,
            "checks": normalized,
            "reviewer": str(reviewer).strip()[:80] or "owner",
            "note": str(note).strip()[:1000],
            "updated_at": _now(),
        }
        entry["updated_at"] = _now()
        self.data["lectures"][lecture_id] = entry
        self.save()
        return entry

    def save(self) -> None:
        self.data["updated_at"] = _now()
        _atomic_write_json(self.path, self.data)


def run_course_review_gate(
    manifest_path: str | Path,
    *,
    courses_dir: Path = Path("courses"),
    library_root: Path = Path("data/courses"),
    run_signals: bool = True,
    lecture_filter: str | None = None,
) -> dict[str, Any]:
    """Run deep audio/video/education review gate for one course and write JSON + Markdown reports."""
    course = load_manifest(manifest_path)
    course_lib = library_root / course.id
    store = ReviewGateStore.load(course_lib / "review_gate.json", course_id=course.id)

    verdict_counts = {"pass": 0, "needs_attention": 0, "fail": 0}
    human_counts = {"approved": 0, "changes_requested": 0, "pending": 0}
    scores_all: list[int] = []

    for lec in course.all_lectures():
        if lecture_filter and lec.id != lecture_filter:
            continue
        src_course = lec.source_course or course.id
        src_lec = lec.source_lecture or lec.id
        src_dir = courses_dir / src_course / src_lec
        sb_path = src_dir / "storyboard.json"
        sb = load_storyboard(sb_path) if sb_path.is_file() else None
        code_dir = src_dir / "code" if (src_dir / "code").is_dir() else None
        art = resolve_artifact(lec, course_lib)

        audit = review_lecture(lec, sb, art, sb_path=sb_path if sb_path.is_file() else None, code_dir=code_dir, run_signals=run_signals)
        entry = store.set_audit(lec.id, audit)

        verdict_counts[audit["verdict"]] = verdict_counts.get(audit["verdict"], 0) + 1
        h_st = str((entry.get("human") or {}).get("status") or "pending")
        human_counts[h_st] = human_counts.get(h_st, 0) + 1
        scores_all.append(int(audit["score"]))
        print(
            f"[{course.id}/{lec.id}] gate={audit['verdict'].upper()} score={audit['score']} "
            f"(A={audit['scores']['audio']} V={audit['scores']['video']} E={audit['scores']['education']} "
            f"Ac={audit['scores']['accuracy']} C={audit['scores']['captions']}) "
            f"err={audit['errors_count']} warn={audit['warnings_count']}",
            flush=True,
        )

    store.save()
    report_path = course_lib / "REVIEW_GATE_REPORT.md"
    write_review_gate_markdown(course, store, report_path, verdict_counts, human_counts, scores_all)
    return {
        "course_id": course.id,
        "verdict_counts": verdict_counts,
        "human_counts": human_counts,
        "avg_score": round(sum(scores_all) / len(scores_all), 1) if scores_all else 0.0,
        "review_gate_json": str(store.path),
        "review_gate_report": str(report_path),
    }


def write_review_gate_markdown(
    course: CourseManifest,
    store: ReviewGateStore,
    out_path: Path,
    verdict_counts: dict[str, int],
    human_counts: dict[str, int],
    scores_all: list[int],
) -> Path:
    avg = round(sum(scores_all) / len(scores_all), 1) if scores_all else 0.0
    lines = [
        f"# Educational & A/V Review Gate — {course.title}",
        "",
        f"> **Course ID:** `{course.id}` · **Avg Score:** `{avg}/100` · **Updated:** `{store.data.get('updated_at', '')}`",
        "",
        "## Summary",
        f"- **Auto Gate:** pass=`{verdict_counts.get('pass', 0)}` · needs_attention=`{verdict_counts.get('needs_attention', 0)}` · fail=`{verdict_counts.get('fail', 0)}`",
        f"- **Human Sign-off:** approved=`{human_counts.get('approved', 0)}` · changes_requested=`{human_counts.get('changes_requested', 0)}` · pending=`{human_counts.get('pending', 0)}`",
        "",
        "## Per-Lecture Findings",
        "",
    ]
    for sec in course.sections:
        lines.append(f"### Section {sec.index}: {sec.title}")
        for lec in sec.lectures:
            e = store.get(lec.id)
            auto = e.get("auto") or {}
            human = e.get("human") or {}
            if not auto:
                lines.append(f"- **`{lec.id}`** [not audited] — {lec.title}")
                continue
            sc = auto.get("scores") or {}
            lines.append(
                f"- **`{lec.id}`** [{auto.get('verdict', 'unknown')} · {auto.get('score', 0)}/100 · human={human.get('status', 'pending')}] "
                f"— {lec.title} *(A:{sc.get('audio')} V:{sc.get('video')} E:{sc.get('education')} Ac:{sc.get('accuracy')} C:{sc.get('captions')})*"
            )
            for f in auto.get("findings") or []:
                lines.append(f"  - **{f['severity'].upper()} [{f['category']}]:** {f['message']}")
        lines.append("")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return out_path
