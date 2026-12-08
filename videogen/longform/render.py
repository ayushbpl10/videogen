"""ffmpeg assembly of the 16:9 video: per-line clips, chapter cards, ducked music, SRT, chapter timestamps."""
from __future__ import annotations

import logging
import os
import random
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import cards, voice
from .footage import Footage
from .script import Script

log = logging.getLogger("videogen.longform.render")
CARD_SECONDS = 2.5


@dataclass
class Segment:
    duration: float
    audio: Path
    video: Path | None = None
    text: str = ""
    chapter: str | None = None


@dataclass
class Result:
    video: Path
    srt: Path
    chapters: list[tuple[float, str]]
    duration: float
    thumb_frame: Path | None


def _res() -> tuple[int, int]:
    w, h = os.getenv("LONGFORM_RES", "1920x1080").lower().split("x")
    return int(w), int(h)


def _ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


def _encode_args() -> list[str]:
    return ["-c:v", "libx264", "-preset", os.getenv("LONGFORM_PRESET", "veryfast"),
            "-crf", os.getenv("LONGFORM_CRF", "23"), "-pix_fmt", "yuv420p", "-an"]


def _vf(w: int, h: int, fps: int) -> str:
    return f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1,fps={fps},format=yuv420p"


def render_clip(clip: Path, dur: float, out: Path, w: int, h: int, fps: int) -> Path:
    _ff("-stream_loop", "-1", "-ss", "0.4", "-i", str(clip), "-t", f"{dur:.3f}", "-vf", _vf(w, h, fps), *_encode_args(), str(out))
    return out


def render_still(png: Path, dur: float, out: Path, w: int, h: int, fps: int) -> Path:
    _ff("-loop", "1", "-framerate", str(fps), "-i", str(png), "-t", f"{dur:.3f}", "-vf", _vf(w, h, fps), *_encode_args(), str(out))
    return out


VOICE_EQ = "highpass=f=80,equalizer=f=300:t=q:w=1.5:g=-2.5,equalizer=f=3200:t=q:w=1.2:g=2.5,acompressor=threshold=-18dB:ratio=3:attack=15:release=100"


def render_kenburns(img: Path, dur: float, out: Path, w: int, h: int, fps: int, idx: int = 0) -> Path:
    """Slow zoom/pan over a still image (alternating style per shot so consecutive stills do not feel identical)."""
    frames = max(int(dur * fps) + 1, 2)
    step = 0.25 / frames
    motions = [
        f"z='min(1+{step}*on,1.25)':x='iw/2-(iw/zoom/2)':y='ih*0.35-(ih/zoom*0.35)'",
        f"z='max(1.25-{step}*on,1.0)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'",
        f"z=1.18:x='(iw-iw/zoom)*on/{frames}':y='ih*0.4-(ih/zoom*0.4)'",
        f"z=1.18:x='(iw-iw/zoom)*(1-on/{frames})':y='ih*0.4-(ih/zoom*0.4)'",
        f"z='min(1.05+{step}*on*0.8,1.22)':x='(iw-iw/zoom)*on/{frames}':y='(ih-ih/zoom)*(1-on/{frames})'",
        f"z='max(1.22-{step}*on*0.8,1.05)':x='(iw-iw/zoom)*(1-on/{frames})':y='(ih-ih/zoom)*on/{frames}'",
    ]
    vf = (f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,crop={w * 2}:{h * 2},"
          f"zoompan={motions[idx % len(motions)]}:d={frames}:s={w}x{h}:fps={fps},setsar=1,format=yuv420p")
    _ff("-i", str(img), "-t", f"{dur:.3f}", "-vf", vf, *_encode_args(), str(out))
    return out


def pingpong(clip: Path, out: Path) -> Path:
    """Forward + reversed copy so a short generated clip can loop under a longer line without a visible jump cut."""
    _ff("-i", str(clip), "-filter_complex", "[0:v]split[a][b];[b]reverse[r];[a][r]concat=n=2:v=1[v]", "-map", "[v]",
        "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(out))
    return out


def fmt_ts(sec: float, srt: bool = False) -> str:
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}" if srt else (f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}")


def write_srt(segments: list[Segment], path: Path) -> Path:
    t, n, out = 0.0, 1, []
    for seg in segments:
        if seg.text:
            out.append(f"{n}\n{fmt_ts(t, True)} --> {fmt_ts(t + seg.duration - 0.05, True)}\n{seg.text}\n")
            n += 1
        t += seg.duration
    path.write_text("\n".join(out), encoding="utf-8")
    return path


def chapter_lines(chapters: list[tuple[float, str]]) -> list[str]:
    """YouTube chapter rules: at least 3, first at 0:00, each at least 10s long. Returns [] if they cannot be met."""
    if len(chapters) < 3 or chapters[0][0] != 0:
        return []
    if any(b[0] - a[0] < 10 for a, b in zip(chapters, chapters[1:])):
        return []
    return [f"{fmt_ts(t)} {title}" for t, title in chapters]


def _concat(paths: list[Path], out: Path, lst: Path, codec_copy: bool = True) -> None:
    lst.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in paths), encoding="utf-8")
    _ff("-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out))


def _music(mood: str) -> Path | None:
    d = Path(os.getenv("OPENREELS_DIR", "/opt/openreels")) / "assets" / "music"
    tracks = sorted(d.glob(f"{mood.replace('_', '-')}-*.mp3")) if d.exists() else []
    return random.choice(tracks) if tracks else None


def render(script: Script, texts_audio: list[Path], footage: Footage, work: Path, with_music: bool = True,
           visuals: dict[int, dict] | None = None) -> Result:
    """`visuals` maps a global line index to {'image': Path, 'motion': Path|None} (generated art); lines without an
    entry use stock footage, then a text card."""
    w, h = _res()
    fps = 30
    seg_dir = work / "segments"
    seg_dir.mkdir(parents=True, exist_ok=True)
    segments: list[Segment] = []
    idx = 0
    chapter_no = 0
    prev_query = ""
    for section in script.sections:
        if section.kind == "chapter":
            chapter_no += 1
            png = cards.chapter_card(seg_dir / f"card{chapter_no}.png", chapter_no, section.title, w, h)
            sil = voice.silence(seg_dir / f"card{chapter_no}.wav", CARD_SECONDS)
            vid = render_still(png, CARD_SECONDS, seg_dir / f"card{chapter_no}.mp4", w, h, fps)
            segments.append(Segment(CARD_SECONDS, sil, vid, "", section.title))
        for line in section.lines:
            audio = texts_audio[idx]
            dur = voice.duration(audio)
            vis = (visuals or {}).get(idx) or {}
            out = seg_dir / f"s{idx:04d}.mp4"
            if vis.get("motion"):
                render_clip(pingpong(vis["motion"], seg_dir / f"pp{idx:04d}.mp4"), dur, out, w, h, fps)
            elif vis.get("image"):
                render_kenburns(vis["image"], dur, out, w, h, fps, idx)
            else:
                clip, _ = footage.pick(line.query or section.title, dur,
                                       fallback=section.title if line.query != section.title else "")
                if clip:
                    render_clip(clip, dur, out, w, h, fps)
                else:
                    render_still(cards.text_shot(seg_dir / f"s{idx:04d}.png", line.text, w, h), dur, out, w, h, fps)
            segments.append(Segment(dur, audio, out, line.text))
            idx += 1
            if idx % 15 == 0:
                log.info("rendered %d/%d shots", idx, len(texts_audio))

    video_only = work / "video_only.mp4"
    _concat([s.video for s in segments], video_only, work / "video.txt")
    voice_wav = work / "voice.wav"
    _concat([s.audio for s in segments], voice_wav, work / "audio.txt")
    total = sum(s.duration for s in segments)

    music = _music(script.music_mood) if with_music else None
    final = work / "long.mp4"
    if music:
        fc = (f"[1:a]volume=0.20[m];[2:a]{VOICE_EQ},asplit=2[v1][v2];"
              "[m][v1]sidechaincompress=threshold=0.04:ratio=8:attack=20:release=500[duck];"
              "[duck][v2]amix=inputs=2:duration=shortest:normalize=0,loudnorm=I=-16:TP=-1.5:LRA=11[a]")
        _ff("-i", str(video_only), "-stream_loop", "-1", "-i", str(music), "-i", str(voice_wav),
            "-filter_complex", fc,
            "-map", "0:v", "-map", "[a]", "-t", f"{total:.3f}", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
            "-movflags", "+faststart", str(final))
    else:
        _ff("-i", str(video_only), "-i", str(voice_wav), "-map", "0:v", "-map", "1:a",
            "-af", f"{VOICE_EQ},loudnorm=I=-16:TP=-1.5:LRA=11",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(final))

    t, chapters = 0.0, [(0.0, "Intro")]
    for s in segments:
        if s.chapter:
            chapters.append((t, s.chapter))
        t += s.duration
    first_line = next((s for s in segments if s.text), None)
    thumb_at = min(1.0, max(0.0, first_line.duration * 0.5)) if first_line else 1.0
    thumb_frame = cards.extract_frame(first_line.video, work / "thumb_frame.png", thumb_at) if first_line else None
    return Result(final, write_srt(segments, work / "captions.srt"), chapters, total, thumb_frame)
