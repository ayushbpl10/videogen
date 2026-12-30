"""Cross-platform SVG->PNG rasterizer and FFmpeg MP4 muxer (Windows + Linux + macOS).

Supports rasterizer fallback chain:
  1. rsvg-convert (librsvg2-bin)
  2. cairosvg (Python package)
  3. inkscape
  4. Headless Chromium / Google Chrome / Microsoft Edge (built into Windows VMs & Docker!)
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

log = logging.getLogger("videogen.course_studio.render_local")

BROWSER_CANDIDATES = (
    "chromium",
    "chromium-browser",
    "google-chrome",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "msedge",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)


def _find_browsers() -> list[str]:
    found_list: list[str] = []
    for cand in BROWSER_CANDIDATES:
        found = shutil.which(cand)
        if found and found not in found_list:
            found_list.append(found)
            continue
        p = Path(cand)
        if p.is_file() and str(p) not in found_list:
            found_list.append(str(p))
    return found_list


def _find_browser() -> str | None:
    browsers = _find_browsers()
    return browsers[0] if browsers else None


def find_rasterizer() -> str | None:
    """Return name of the best available SVG->PNG rasterizer, or None."""
    if shutil.which("rsvg-convert"):
        return "rsvg-convert"
    try:
        import cairosvg  # noqa: F401
        return "cairosvg"
    except (ImportError, OSError):
        pass
    if shutil.which("inkscape"):
        return "inkscape"
    if _find_browser():
        return "browser"
    return None


def missing_render_tools() -> list[str]:
    missing: list[str] = []
    if not find_rasterizer():
        missing.append("svg-rasterizer (rsvg-convert / cairosvg / Edge / Chrome)")
    if not shutil.which("ffmpeg"):
        missing.append("ffmpeg")
    return missing


def rasterize_svg(svg_path: Path, png_path: Path, width: int, height: int, rasterizer: str | None = None) -> Path:
    """Convert an SVG file to a PNG of exact dimensions using the detected backend."""
    backend = rasterizer or find_rasterizer()
    if backend is None:
        raise RuntimeError("No SVG rasterizer available (install rsvg-convert, cairosvg, Edge, or Chrome)")
    png_path.parent.mkdir(parents=True, exist_ok=True)
    if backend == "rsvg-convert":
        subprocess.run(
            ["rsvg-convert", "-w", str(width), "-h", str(height), str(svg_path), "-o", str(png_path)],
            check=True,
        )
    elif backend == "cairosvg":
        import cairosvg
        cairosvg.svg2png(url=str(svg_path), write_to=str(png_path), output_width=width, output_height=height)
    elif backend == "inkscape":
        subprocess.run(
            ["inkscape", str(svg_path), "--export-type=png", f"--export-width={width}", f"--export-height={height}", f"--export-filename={png_path}"],
            check=True,
        )
    elif backend == "browser":
        browsers = _find_browsers()
        if not browsers:
            raise RuntimeError("No Chromium/Chrome/Edge browser found for SVG rasterization")
        last_exc: Exception | None = None
        for browser in browsers:
            try:
                with tempfile.TemporaryDirectory(prefix="vg_svg_", ignore_cleanup_errors=True) as tmp_profile:
                    subprocess.run(
                        [
                            browser,
                            "--headless=new",
                            "--disable-gpu",
                            "--no-sandbox",
                            "--no-first-run",
                            "--disable-crash-reporter",
                            "--disable-extensions",
                            f"--user-data-dir={tmp_profile}",
                            f"--window-size={width},{height}",
                            f"--screenshot={png_path.resolve()}",
                            svg_path.resolve().as_uri(),
                        ],
                        check=True,
                        capture_output=True,
                        timeout=60,
                    )
                if png_path.is_file() and png_path.stat().st_size > 0:
                    last_exc = None
                    break
            except Exception as exc:
                last_exc = exc
                log.warning("Browser SVG rasterization failed with %s (%s); trying next browser", browser, exc)
        if last_exc is not None:
            raise last_exc
    else:
        raise ValueError(f"Unknown rasterizer: {backend}")
    return png_path


def _ffconcat_escape(path: Path) -> str:
    return path.resolve().as_posix().replace("'", "'\\''")


def render_lecture_mp4(
    output_dir: Path,
    durations: list[float],
    scene_ids: list[str],
    *,
    width: int = 1920,
    height: int = 1080,
    fps: int = 30,
) -> Path:
    """Rasterize SVG slides + thumbnail and mux Udemy/YouTube-compliant 1080p30 -16 LUFS MP4."""
    missing = missing_render_tools()
    if missing:
        raise RuntimeError(f"Cannot render MP4; missing: {', '.join(missing)}")

    rasterizer = find_rasterizer()
    slides_dir = output_dir / "slides"
    build_dir = output_dir / "build"
    build_dir.mkdir(parents=True, exist_ok=True)

    pngs: list[Path] = []
    for idx, sid in enumerate(scene_ids, start=1):
        svg = slides_dir / f"{idx:02d}-{sid}.svg"
        if not svg.is_file():
            raise FileNotFoundError(f"Missing slide SVG: {svg}")
        png = build_dir / f"{idx:02d}-{sid}.png"
        rasterize_svg(svg, png, width, height, rasterizer=rasterizer)
        pngs.append(png)

    # Thumbnail rasterization
    thumb_svg = output_dir / "thumbnail_1280x720.svg"
    if thumb_svg.is_file():
        thumb_png = build_dir / "thumbnail_1280x720.png"
        rasterize_svg(thumb_svg, thumb_png, 1280, 720, rasterizer=rasterizer)
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(thumb_png), "-q:v", "2", str(output_dir / "thumbnail_1280x720.jpg")],
            check=True,
        )

    concat_txt = build_dir / "slides.txt"
    lines: list[str] = []
    for png, dur in zip(pngs, durations):
        lines.append(f"file '{_ffconcat_escape(png)}'")
        lines.append(f"duration {max(1.0, float(dur)):.2f}")
    lines.append(f"file '{_ffconcat_escape(pngs[-1])}'")
    concat_txt.write_text("\n".join(lines) + "\n", encoding="utf-8")

    total_sec = sum(max(1.0, float(d)) for d in durations)
    human_wav = output_dir / "narration.wav"
    audio_dir = output_dir / "audio"
    scene_audio = [
        p for sid in scene_ids
        for p in (audio_dir / f"{sid}.wav", audio_dir / f"{sid}.mp3")
        if p.is_file()
    ]

    if human_wav.is_file():
        audio_in = human_wav
    elif len(scene_audio) == len(scene_ids) and scene_audio:
        audio_list = build_dir / "audio.txt"
        audio_list.write_text("\n".join(f"file '{_ffconcat_escape(p)}'" for p in scene_audio) + "\n", encoding="utf-8")
        merged = build_dir / "narration_merged.wav"
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(audio_list), "-ar", "48000", "-ac", "2", str(merged)],
            check=True,
        )
        audio_in = merged
    else:
        silent = build_dir / "silent_fallback.wav"
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{total_sec:.2f}", str(silent)],
            check=True,
        )
        audio_in = silent

    out_mp4 = output_dir / "video_1080p.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(concat_txt),
            "-i", str(audio_in),
            "-vf", f"scale={width}:{height},fps={fps},format=yuv420p",
            "-af", "loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000",
            "-c:v", "libx264", "-profile:v", "high", "-preset", "medium", "-crf", "18",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-ac", "2", "-b:a", "192k",
            "-movflags", "+faststart", "-shortest",
            str(out_mp4),
        ],
        check=True,
    )
    return out_mp4
