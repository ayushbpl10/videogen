"""Pre-publish video QA gate: verifies audio integrity, A/V sync, and audio-to-visual relevance before upload.

Two layers:
1. Deterministic FFmpeg / ffprobe checks (zero API cost): ensures a valid video + audio stream, audible volume,
   no extended silence or black screens, and aligned audio/video durations.
2. Free-tier multimodal QA: sends a compact video proxy (audio + 1 fps visuals) to Google Gemini's free tier
   (or extracted keyframes to OpenRouter's free vision fallback) to verify spoken language, audio correctness,
   and that on-screen visuals match what is being narrated.
"""
from __future__ import annotations

import base64
import logging
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import requests

from . import events, imgcheck, postprocess, safety
from . import metadata as md

log = logging.getLogger("videogen.videocheck")
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GROQ_WHISPER_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
MAX_INLINE_BYTES = 15 * 1024 * 1024
PROMPT_LEAK_RE = re.compile(
    r"(?:"
    r"narrat(?:e|ing)\s+in\b"
    r"|in\s+a\s+(?:cheerful|calm|warm|playful|reverent|gentle|excited|dramatic|happy|sad|soft)\b[^.:\n]{0,50}\b(?:manner|tone|voice|style|pace)\b"
    r"|storytell(?:er|ing)\s+voice\b"
    r"|unhurried\s+pace\b"
    r"|for\s+young\s+children,\s+at\s+a\s+natural\b"
    r"|\b(?:create|make|generate|write|produce)\s+(?:in\s+a\s+\w+\s+manner|(?:a|an|the|this)\s+(?:\w+\s+){0,2}(?:video|short|reel|cartoon)\b)"
    r"|\b(?:speak|read|deliver)\s+(?:this\s+aloud|in\s+a\s+\w+\s+(?:voice|tone|manner))\b"
    r"|\b(?:voice-?over|narrator|stage\s+direction|sound\s+effect|background\s+music|sfx|bgm)\s*:"
    r"|\b(?:as\s+an\s+ai|language\s+model|here\s+is\s+(?:a|the)\s+script)\b"
    r"|नरेट\s+इन\b|स्टोरी\s*टेलिं|अनहरिड\s+पेस|चीयरफुल|रेवरेंट\s+स्टोरी"
    r")",
    re.I,
)
_LEADING_DIRECTION_RE = re.compile(r"^(?:narrate\s+in\b[^:\n]{0,140}:\s*|(?:narrator|voice-?over|direction|style|tone)\s*:\s*)", re.I)
_BRACKET_DIRECTION_RE = re.compile(r"\[(?:music|sfx|cheerful|happy|sad|warm|gentle|playful|pause|laugh|whisper|narrator|tone|scene|visual|camera)[^\]]*\]\s*", re.I)
QA_PROMPT = """You are a strict pre-publish video quality reviewer. Inspect BOTH the audio track and visual frames of this video.
Expected topic: {topic}
Expected spoken language: {language}
Target audience: {audience}
Intended script excerpt:
{script}

Check carefully for:
1. audio_ok: Clear audible narration matching the topic (no silent/corrupted audio, wrong audio track, abrupt cutoff, OR spoken prompt/TTS/stage instructions such as "narrate in a cheerful voice", "unhurried pace", "create a video", or director notes read aloud).
2. language_match: Spoken audio is genuinely in {language} (not the wrong language).
3. visual_match: Visuals shown across the video correspond accurately to what the narrator is speaking about at each moment (no mismatched scenes or off-topic clips).
4. Quality & captions: No unreadable/garbled captions (including Devanagari text), broken frames, watermarks, or inappropriate imagery.

Reply with JSON only:
{{"score": <0-10>, "audio_ok": true/false, "visual_match": true/false, "language_match": true/false, "issues": ["short concrete issue"]}}"""


@dataclass
class VideoQA:
    score: int
    audio_ok: bool = True
    visual_match: bool = True
    language_match: bool = True
    issues: list[str] = field(default_factory=list)


def enabled() -> bool:
    return os.getenv("VIDEO_CHECK", "true").lower() in ("1", "true", "yes")


def min_score() -> int:
    return int(os.getenv("VIDEO_CHECK_MIN_SCORE", "6"))


def fail_open() -> bool:
    return os.getenv("VIDEO_CHECK_FAIL_OPEN", "true").lower() in ("1", "true", "yes")


def _run_cmd(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)


def check_signals(video: Path) -> list[str]:
    """Deterministic FFmpeg/ffprobe checks for audio presence, volume, sync drift, silence, and black frames."""
    if not postprocess._have_ffmpeg():
        return []
    issues: list[str] = []
    try:
        info = postprocess.probe(video)
    except Exception:
        return ["unreadable or corrupt video stream"]
    if info["width"] <= 0 or info["height"] <= 0 or info["duration"] < 1.0:
        issues.append(f"invalid video geometry or duration ({info['duration']:.1f}s)")
    if not info.get("acodec"):
        issues.append("missing audio stream (video is silent)")
        return issues

    sp = _run_cmd(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration", "-print_format", "json", str(video)])
    if sp.returncode == 0:
        try:
            streams = md.extract_json(sp.stdout).get("streams", [])
            durs = {s["codec_type"]: float(s["duration"]) for s in streams if s.get("duration") and s.get("codec_type") in ("video", "audio")}
            max_drift = float(os.getenv("VIDEO_MAX_AV_DRIFT", "2.5"))
            if "video" in durs and "audio" in durs and abs(durs["video"] - durs["audio"]) > max_drift:
                issues.append(f"audio/video duration mismatch ({durs['audio']:.1f}s audio vs {durs['video']:.1f}s video)")
        except (ValueError, TypeError, KeyError):
            pass

    proc = _run_cmd([
        "ffmpeg", "-hide_banner", "-i", str(video),
        "-af", "volumedetect,silencedetect=n=-45dB:d=6.0",
        "-vf", "blackdetect=d=2.5:pix_th=0.10",
        "-f", "null", "-",
    ])
    stderr = proc.stderr or ""
    mean_m = re.search(r"mean_volume:\s*(-?[\d.]+)\s*dB", stderr)
    max_m = re.search(r"max_volume:\s*(-?[\d.]+)\s*dB", stderr)
    if (mean_m and float(mean_m.group(1)) <= -55.0) or (max_m and float(max_m.group(1)) <= -35.0):
        issues.append("audio track is effectively silent")
    if re.search(r"silence_duration:\s*([\d.]+)", stderr):
        issues.append("extended unexpected silence in audio")
    if re.search(r"black_duration:\s*([\d.]+)", stderr):
        issues.append("extended black frames in video")
    return issues


def _make_review_proxy(video: Path, work: Path) -> Path:
    """Downscale long/large renders to a small 1-fps review MP4 preserving full audio within inline API caps."""
    if video.stat().st_size <= 12 * 1024 * 1024 or not postprocess._have_ffmpeg():
        return video
    proxy = work / "qa_proxy.mp4"
    proc = _run_cmd([
        "ffmpeg", "-y", "-loglevel", "error", "-i", str(video),
        "-vf", "scale='min(480,iw)':-2,fps=1",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "32", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "48k", "-ac", "1", "-movflags", "+faststart", str(proxy),
    ])
    return proxy if proc.returncode == 0 and proxy.exists() and proxy.stat().st_size > 0 else video


def _extract_keyframes(video: Path, work: Path, duration: float, count: int = 4) -> list[Path]:
    frames: list[Path] = []
    if not postprocess._have_ffmpeg() or duration <= 0:
        return frames
    for idx in range(count):
        at = max(0.1, duration * (idx + 0.5) / count)
        dst = work / f"frame_{idx}.jpg"
        proc = _run_cmd(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{at:.2f}", "-i", str(video),
                         "-frames:v", "1", "-q:v", "4", str(dst)])
        if proc.returncode == 0 and dst.exists():
            frames.append(dst)
    return frames


def _parse_qa_json(raw: str) -> VideoQA:
    j = md.extract_json(raw)
    try:
        parts = str(j.get("score", "7")).strip().split("/")[0].split()
        score = max(0, min(10, int(float(parts[0] if parts else "7"))))
    except (ValueError, TypeError):
        score = 7
    raw_issues = j.get("issues") or []
    if isinstance(raw_issues, str):
        raw_issues = [raw_issues]
    issues = [str(x)[:160] for x in raw_issues if str(x).strip()][:5]
    return VideoQA(
        score=score,
        audio_ok=bool(j.get("audio_ok", True)),
        visual_match=bool(j.get("visual_match", True)),
        language_match=bool(j.get("language_match", True)),
        issues=issues,
    )


def _check_gemini_video(video: Path, prompt: str) -> VideoQA | None:
    key = os.getenv("GOOGLE_API_KEY")
    if not key:
        return None
    with tempfile.TemporaryDirectory() as td:
        sample = _make_review_proxy(video, Path(td))
        blob = sample.read_bytes()
    if len(blob) > MAX_INLINE_BYTES:
        return None
    b64 = base64.b64encode(blob).decode()
    models = list(dict.fromkeys([os.getenv("VIDEO_CHECK_MODEL", md.LITE), "gemini-2.5-flash"]))
    body = {"contents": [{"parts": [
        {"inline_data": {"mime_type": "video/mp4", "data": b64}},
        {"text": prompt},
    ]}], "generationConfig": {"temperature": 0.1, "maxOutputTokens": 400}}
    for model in models:
        try:
            r = requests.post(GEMINI_URL.format(model=model), headers={"x-goog-api-key": key}, json=body, timeout=120)
            if r.status_code != 200:
                raise RuntimeError(f"HTTP {r.status_code}")
            cands = r.json().get("candidates") or []
            parts = (cands[0].get("content") or {}).get("parts") or [] if cands else []
            text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))
            return _parse_qa_json(text)
        except Exception as e:
            log.warning("video QA via gemini/%s failed: %s", model, e)
    return None


def _check_openrouter_keyframes(video: Path, prompt: str) -> VideoQA | None:
    key = os.getenv("OPENROUTER_API_KEY")
    if not key or not postprocess._have_ffmpeg():
        return None
    try:
        dur = postprocess.probe(video)["duration"]
    except Exception:
        return None
    with tempfile.TemporaryDirectory() as td:
        frames = _extract_keyframes(video, Path(td), dur)
        if not frames:
            return None
        content: list[dict] = [{"type": "text", "text": prompt}]
        for f in frames:
            content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(f.read_bytes()).decode()}})
    model = os.getenv("OPENROUTER_VISION_MODEL", imgcheck.OPENROUTER_VISION)
    try:
        r = requests.post(
            f"{md.OPENROUTER_URL}/chat/completions",
            headers={**md._auth(key), "X-Title": "videogen"},
            json={"model": model, "temperature": 0.1, "max_tokens": 400, "messages": [{"role": "user", "content": content}]},
            timeout=90,
        )
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        return _parse_qa_json(r.json()["choices"][0]["message"]["content"])
    except Exception as e:
        log.warning("video QA via openrouter failed: %s", e)
        return None


def check_content(video: Path, topic: str, language: str = "en", script_text: str = "", kids: bool = False) -> VideoQA | None:
    lang_label = "Hindi (Devanagari)" if language == "hi" else "English"
    audience = "children aged 3-9 (gentle cartoon fable)" if kids else "devotional Hindu epics audience"
    prompt = QA_PROMPT.format(topic=topic, language=lang_label, audience=audience, script=script_text[:2500] or "(none)")
    return _check_gemini_video(video, prompt) or _check_openrouter_keyframes(video, prompt)


def find_prompt_leak(text: str) -> str | None:
    """Return the matched snippet if spoken audio or script text contains leaked TTS/prompt/stage directions."""
    m = PROMPT_LEAK_RE.search(text or "")
    if not m:
        return None
    s = max(0, m.start() - 20)
    e = min(len(text), m.end() + 50)
    return " ".join(text[s:e].split())


def strip_prompt_directions(text: str) -> str:
    """Remove leading TTS direction prefixes and bracketed stage directions from narration text."""
    cleaned = _BRACKET_DIRECTION_RE.sub("", text or "").strip()
    cleaned = _LEADING_DIRECTION_RE.sub("", cleaned).strip()
    return " ".join(cleaned.split())


def check_spoken_prompt_leak(video: Path) -> str | None:
    """Transcribe up to 60s of the rendered video's audio via Groq Whisper and return a matched leak snippet if the
    narrator spoke prompt/TTS/stage instructions aloud. Returns None when clean, disabled, or Whisper is unavailable."""
    key = os.getenv("GROQ_API_KEY")
    if not key or not postprocess._have_ffmpeg() or not video.exists():
        return None
    max_sec = str(int(os.getenv("VIDEO_AUDIO_AUDIT_SECONDS", "60")))
    with tempfile.TemporaryDirectory() as td:
        clip = Path(td) / "audit.mp3"
        proc = _run_cmd([
            "ffmpeg", "-y", "-loglevel", "error", "-t", max_sec, "-i", str(video),
            "-vn", "-ac", "1", "-ar", "16000", "-b:a", "24k", str(clip),
        ])
        if proc.returncode != 0 or not clip.exists() or clip.stat().st_size == 0:
            return None
        try:
            with clip.open("rb") as f:
                r = requests.post(
                    GROQ_WHISPER_URL,
                    headers={"Authorization": f"Bearer {key}"},
                    files={"file": ("audit.mp3", f, "audio/mpeg")},
                    data={"model": os.getenv("AUDIO_AUDIT_MODEL", "whisper-large-v3-turbo"), "response_format": "text"},
                    timeout=60,
                )
            if r.status_code != 200:
                log.warning("audio prompt-leak audit unavailable (HTTP %s)", r.status_code)
                return None
            return find_prompt_leak(r.text)
        except Exception as e:
            log.warning("audio prompt-leak audit failed: %s", e)
            return None


def verify(video: Path, topic: str, language: str = "en", script_text: str = "", kids: bool = False) -> VideoQA | None:
    """Run deterministic signal checks + spoken prompt-leak audit + multimodal QA.
    Raises safety.ContentBlocked on quality, prompt-leak, or relevance failures."""
    if not enabled():
        return None
    sig_issues = check_signals(video)
    if sig_issues:
        events.emit("video_check_failed", topic=topic, reasons=sig_issues[:5])
        raise safety.ContentBlocked([f"video QA: {x}" for x in sig_issues])
    leak = check_spoken_prompt_leak(video)
    if leak:
        detail = [f"video QA: spoken prompt leak detected ({leak})"]
        events.emit("video_check_failed", topic=topic, reasons=detail)
        raise safety.ContentBlocked(detail)
    qa = check_content(video, topic, language, script_text, kids)
    if qa is None:
        if not fail_open():
            raise RuntimeError("video QA reviewer unavailable; not publishing unverified video")
        log.warning("video QA reviewer unavailable; continuing after deterministic checks passed")
        return None
    reasons = []
    if not qa.audio_ok:
        reasons.append("audio track incorrect or unusable")
    if not qa.language_match:
        reasons.append(f"audio language mismatch (expected {language})")
    if not qa.visual_match:
        reasons.append("visuals do not match spoken audio")
    if qa.score < min_score():
        reasons.append(f"video QA score {qa.score}/10 below minimum {min_score()}")
    if reasons:
        detail = [f"video QA: {r}" for r in reasons + qa.issues[:4]]
        events.emit("video_check_failed", topic=topic, score=qa.score, reasons=detail[:5])
        raise safety.ContentBlocked(detail)
    events.emit("video_check_ok", topic=topic, score=qa.score)
    log.info("video QA passed (%d/10) for %r", qa.score, topic)
    return qa
