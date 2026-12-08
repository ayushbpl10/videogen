"""Final-file checks and fixes: trim dead air before the first word, make the file Instagram-spec compliant
(moov atom first, H.264/yuv420p/AAC), and report anything that would make a platform reject it."""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
from pathlib import Path

log = logging.getLogger("videogen.postprocess")

IG_MAX_BYTES = 300 * 1024 * 1024
IG_MIN_S, IG_MAX_S = 3, 15 * 60


def _have_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def probe(video: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(video)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=True,
    ).stdout
    data = json.loads(out)
    v = next(s for s in data["streams"] if s["codec_type"] == "video")
    a = next((s for s in data["streams"] if s["codec_type"] == "audio"), None)
    num, den = (v.get("avg_frame_rate") or "0/1").split("/")
    return {
        "vcodec": v["codec_name"], "pix_fmt": v.get("pix_fmt"), "width": v["width"], "height": v["height"],
        "fps": float(num) / float(den or 1) if float(den or 1) else 0.0,
        "acodec": a["codec_name"] if a else None,
        "duration": float(data["format"]["duration"]), "size": int(data["format"]["size"]),
    }


def leading_silence(audio: Path, noise_db: int = -35, window: float = 3.0) -> float:
    """Seconds of silence at the very start of `audio` (0 if speech starts immediately)."""
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-t", str(window), "-i", str(audio),
         "-af", f"silencedetect=n={noise_db}dB:d=0.1", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    starts = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", proc.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", proc.stderr)]
    if starts and starts[0] <= 0.05:
        return ends[0] if ends else window
    return 0.0


def compliance_issues(info: dict) -> list[str]:
    issues = []
    if info["vcodec"] not in ("h264", "hevc"):
        issues.append(f"video codec {info['vcodec']} (Instagram needs H.264/HEVC)")
    if info["pix_fmt"] != "yuv420p":
        issues.append(f"pixel format {info['pix_fmt']} (needs yuv420p)")
    if not 23 <= info["fps"] <= 60:
        issues.append(f"frame rate {info['fps']:.1f} (needs 23-60)")
    if info["width"] > 1920:
        issues.append(f"width {info['width']} (max 1920)")
    if info["acodec"] != "aac":
        issues.append(f"audio codec {info['acodec']} (needs AAC)")
    if not IG_MIN_S <= info["duration"] <= IG_MAX_S:
        issues.append(f"duration {info['duration']:.1f}s (Instagram: 3s-15min)")
    if info["size"] > IG_MAX_BYTES:
        issues.append(f"size {info['size'] / 1e6:.0f}MB (Instagram max 300MB)")
    return issues


def finalize(video: Path, voiceover: Path | None = None, min_trim: float = 0.35,
             max_trim: float = 0.8, keep: float = 0.12) -> tuple[Path, list[str]]:
    """Return (file to upload, remaining compliance issues). Never raises on ffmpeg problems: falls back to `video`."""
    if not _have_ffmpeg():
        log.warning("ffmpeg/ffprobe not found; skipping post-processing")
        return video, []
    out = video.with_name("final.upload.mp4")
    try:
        lead = leading_silence(voiceover) if voiceover and voiceover.exists() else 0.0
        trim = min(max(lead - keep, 0.0), max_trim) if lead >= min_trim else 0.0
        if trim:
            log.info("trimming %.2fs of dead air before the first word", trim)
            cmd = ["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{trim:.3f}", "-i", str(video),
                   "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
                   "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-movflags", "+faststart", str(out)]
        else:
            cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-c", "copy",
                   "-movflags", "+faststart", str(out)]
        subprocess.run(cmd, check=True)
        info = probe(out)
        if info["pix_fmt"] != "yuv420p":      # e.g. yuvj420p (full-range JPEG colours) is rejected by Instagram
            log.info("converting pixel format %s -> yuv420p", info["pix_fmt"])
            fixed = out.with_name("final.fixed.mp4")
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(out), "-vf", "scale=out_range=tv,format=yuv420p",
                            "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-c:a", "copy",
                            "-movflags", "+faststart", str(fixed)], check=True)
            fixed.replace(out)
            info = probe(out)
        return out, compliance_issues(info)
    except Exception as e:
        log.warning("post-processing failed (%s); uploading the original render", e)
        return video, []
