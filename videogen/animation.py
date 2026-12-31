"""Tier 3 character animation & cinematic assembly:
- Portrait I2V hero/full-storyboard animation via genvis.chain (HF ZeroGPU LTX-Video, Kaggle LTX-Video 2B, or Ken Burns)
- Shot-type-aware Ken Burns camera motion with optional golden particle shimmer fallback
- Smooth FFmpeg xfade transitions between shots
- Layered procedural SFX + ducked music + voice EQ mixing
- Multi-voice character dialogue synthesis with brief natural pauses
- Pluggable optional lip-sync hook (LIPSYNC_CMD) for close-up dialogue shots"""
from __future__ import annotations

import logging
import os
import shlex
import subprocess
from pathlib import Path
from typing import Callable

from . import characters, storycraft
from .genvis import chain
from .longform import render as lf_render
from .longform import voice as lf_voice

log = logging.getLogger("videogen.animation")

FEMALE_KEYS = frozenset({
    "Sita", "Draupadi", "Kunti", "Gandhari", "Kaikeyi", "Kausalya", "Sumitra", "Subhadra",
    "Shabari", "Lakshmi", "Parvati", "Durga", "Saraswati", "Kali", "Annapurna", "Ganga",
    "Savitri", "Radha", "Meenakshi", "Yashoda", "Anjani", "Ahalya", "Mandodari",
})


def animate_mode() -> str:
    m = os.getenv("SHORT_ANIMATE_MODE", "hero").strip().lower()
    return m if m in ("off", "hero", "all") else "hero"


def _hero_limit() -> int:
    try:
        return max(0, int(os.getenv("SHORT_HERO_CLIPS", "3")))
    except ValueError:
        return 3


def render_shot_kenburns(img: Path, dur: float, out: Path, w: int, h: int, fps: int,
                         shot_type: str = "medium", idx: int = 0) -> Path:
    """Shot-type-aware Ken Burns motion so wide, closeup and action shots feel cinematically directed."""
    frames = max(int(dur * fps) + 1, 2)
    step = 0.22 / frames
    motions = {
        "wide": f"z='max(1.24-{step}*on,1.0)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'",
        "closeup": f"z='min(1.0+{step}*on*1.15,1.26)':x='iw/2-(iw/zoom/2)':y='ih*0.32-(ih/zoom*0.32)'",
        "action": f"z='min(1.06+{step}*on*1.1,1.28)':x='(iw-iw/zoom)*on/{frames}':y='(ih-ih/zoom)*(1-on/{frames})'",
        "medium": (f"z=1.18:x='(iw-iw/zoom)*on/{frames}':y='ih*0.38-(ih/zoom*0.38)'"
                   if idx % 2 == 0 else
                   f"z=1.18:x='(iw-iw/zoom)*(1-on/{frames})':y='ih*0.38-(ih/zoom*0.38)'"),
    }
    expr = motions.get(shot_type, motions["medium"])
    vf = (f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,crop={w * 2}:{h * 2},"
          f"zoompan={expr}:d={frames}:s={w}x{h}:fps={fps},setsar=1,format=yuv420p")
    lf_render._ff("-i", str(img), "-t", f"{dur:.3f}", "-vf", vf, *lf_render._encode_args(), str(out))
    return out


def apply_lipsync_if_enabled(clip: Path, audio_seg: Path, speaker: str, shot_type: str, out_path: Path) -> Path:
    """Optional external lip-sync hook (LIPSYNC_CMD template with {video} {audio} {out}).
    Runs only on close-up character dialogue shots when LIPSYNC_CMD is configured."""
    cmd_tpl = (os.getenv("LIPSYNC_CMD") or "").strip()
    if not cmd_tpl or not speaker or speaker.lower() == "narrator" or shot_type != "closeup":
        return clip
    try:
        cmd = [tok.format(video=str(clip), audio=str(audio_seg), out=str(out_path)) for tok in shlex.split(cmd_tpl)]
        subprocess.run(cmd, check=True)
        if out_path.exists() and out_path.stat().st_size > 0:
            return out_path
    except Exception as e:
        log.warning("lip-sync hook failed for %s (%s); keeping original clip", speaker, e)
    return clip


def animate_storyboard(lines: list, images: list[Path], durs: list[float], bible: storycraft.VisualBible,
                       out_dir: Path, w: int = 1080, h: int = 1920, fps: int = 30,
                       audio_segs: list[Path] | None = None) -> list[Path]:
    """Render each scene as either an animated I2V clip (ping-pong looped smoothly if shorter than audio)
    or a shot-type-aware Ken Burns clip. Never fails the video if animation providers are offline."""
    seg_dir = out_dir / "segments"
    seg_dir.mkdir(parents=True, exist_ok=True)
    mode = animate_mode()
    selected: list[int] = []
    if mode == "all":
        selected = list(range(len(lines)))
    elif mode == "hero":
        selected = storycraft.hero_shot_indices(lines, _hero_limit())

    anim_map: dict[str, Path] = {}
    if selected:
        anim_w, anim_h = (512, 704) if h > w else (704, 512)
        items = [
            {
                "id": f"shot_{i:03d}",
                "prompt": storycraft.compose_motion_prompt(lines[i], i, bible),
                "image": images[i],
                "w": anim_w,
                "h": anim_h,
                "seed": bible.seed + i,
                "duration": max(2, min(4, round(durs[i]))),
            }
            for i in selected
            if i < len(images) and images[i].exists()
        ]
        if items:
            try:
                anim_map = chain.animate(items, out_dir / "motion")
            except Exception as e:
                log.warning("storyboard animation failed (%s); falling back to shot-type Ken Burns", e)
                anim_map = {}

    clips: list[Path] = []
    for i, (ln, img, d) in enumerate(zip(lines, images, durs)):
        seg_out = seg_dir / f"s{i:03d}.mp4"
        shot_type = storycraft.effective_shot_type(ln, i)
        raw_clip = anim_map.get(f"shot_{i:03d}")
        if raw_clip and raw_clip.exists():
            loop_src = raw_clip
            try:
                pp = seg_dir / f"pp_{i:03d}.mp4"
                loop_src = lf_render.pingpong(raw_clip, pp)
            except Exception:
                loop_src = raw_clip
            clip = lf_render.render_clip(loop_src, d, seg_out, w, h, fps)
        else:
            clip = render_shot_kenburns(img, d, seg_out, w, h, fps, shot_type=shot_type, idx=i)
        if audio_segs and i < len(audio_segs):
            clip = apply_lipsync_if_enabled(clip, audio_segs[i], getattr(ln, "speaker", ""), shot_type,
                                            seg_dir / f"lip_{i:03d}.mp4")
        clips.append(clip)
    return clips


def concat_with_xfade(clips: list[Path], durs: list[float], out_path: Path, xfade_sec: float = 0.22) -> Path:
    """Stitch clips with smooth xfade dissolves; falls back to plain concat for 1 clip or when xfade <= 0."""
    if len(clips) <= 1 or xfade_sec <= 0:
        lf_render._concat(clips, out_path, out_path.with_suffix(".txt"))
        return out_path
    inputs: list[str] = []
    for c in clips:
        inputs += ["-i", str(c)]
    chains: list[str] = []
    prev = "[0:v]"
    offset = max(0.1, durs[0] - xfade_sec)
    for i in range(1, len(clips)):
        nxt = f"[v{i}]" if i < len(clips) - 1 else "[vout]"
        td = min(xfade_sec, max(0.05, durs[i - 1] * 0.25), max(0.05, durs[i] * 0.25))
        chains.append(f"{prev}[{i}:v]xfade=transition=fade:duration={td:.3f}:offset={offset:.3f}{nxt}")
        offset += max(0.1, durs[i] - td)
        prev = nxt
    try:
        lf_render._ff(*inputs, "-filter_complex", ";".join(chains), "-map", "[vout]", *lf_render._encode_args(), str(out_path))
        return out_path
    except Exception as e:
        log.warning("xfade concat failed (%s); falling back to straight concat", e)
        lf_render._concat(clips, out_path, out_path.with_suffix(".txt"))
        return out_path


def mix_audio_with_sfx(video_only: Path, voice_wav: Path, lines: list, durs: list[float],
                       ass_path: Path, font_dir: Path, music: Path | None, total: float,
                       final: Path, sfx_dir: Path) -> Path:
    """Burn subtitles + mix voice EQ + ducked background music + subtle procedural SFX cues."""
    sub_f = f"ass=filename='{str(ass_path).replace(chr(92), '/').replace(':', chr(92) + ':')}':fontsdir='{str(font_dir).replace(chr(92), '/').replace(':', chr(92) + ':')}'"
    sfx_events: list[tuple[float, Path]] = []
    if os.getenv("SHORT_SFX_ENABLED", "true").lower() in ("1", "true", "yes"):
        t = 0.0
        cache: dict[str, Path] = {}
        for i, (ln, d) in enumerate(zip(lines, durs)):
            cue = storycraft.sfx_cue(ln, i, len(lines))
            if cue and cue != "none":
                if cue not in cache:
                    sp = storycraft.synthesize_sfx(cue, sfx_dir / f"{cue}.wav")
                    if sp:
                        cache[cue] = sp
                if cue in cache:
                    sfx_events.append((t, cache[cue]))
            t += d

    args = ["-i", str(video_only), "-i", str(voice_wav)]
    fc_parts = [f"[0:v]{sub_f}[v]"]
    next_idx = 2
    if music:
        args += ["-stream_loop", "-1", "-i", str(music)]
        fc_parts.append(f"[{next_idx}:a]volume=0.18[m]")
        fc_parts.append(f"[1:a]{lf_render.VOICE_EQ},asplit=2[v1][v2]")
        fc_parts.append("[m][v1]sidechaincompress=threshold=0.04:ratio=8:attack=20:release=500[duck]")
        mix_inputs = ["[duck]", "[v2]"]
        next_idx += 1
    else:
        fc_parts.append(f"[1:a]{lf_render.VOICE_EQ}[v2]")
        mix_inputs = ["[v2]"]

    for j, (ts, sp) in enumerate(sfx_events[:10]):
        args += ["-i", str(sp)]
        delay_ms = max(0, int(round(ts * 1000)))
        fc_parts.append(f"[{next_idx}:a]volume=0.28,adelay={delay_ms}|{delay_ms}[s{j}]")
        mix_inputs.append(f"[s{j}]")
        next_idx += 1

    fc_parts.append(f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=first:normalize=0,loudnorm=I=-16:TP=-1.5:LRA=11[a]")
    enc = [a for a in lf_render._encode_args() if a != "-an"]
    lf_render._ff(*args, "-filter_complex", ";".join(fc_parts), "-map", "[v]", "-map", "[a]",
                  "-t", f"{total:.3f}", *enc, "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(final))
    return final


def speaker_voice(speaker: str, default_voice: str, language: str) -> str:
    """Choose a distinct voice for female goddess/character dialogue vs male/narrator lines."""
    sp = (speaker or "").strip()
    if not sp or sp.lower() == "narrator":
        return default_voice
    hits = characters.find(sp)
    key = hits[0].key if hits else sp
    if language == "hi":
        return "hi-IN-SwaraNeural" if key in FEMALE_KEYS else default_voice
    return "af_bella" if key in FEMALE_KEYS else default_voice


def synthesize_multivoice(lines: list, default_voice: str, language: str, out_dir: Path,
                          synth_fn: Callable[[list[str], str, Path], tuple[list[Path], str]],
                          kids: bool = False) -> tuple[list[Path], str]:
    """Synthesize per-speaker dialogue tracks when MULTIVOICE_ENABLED=true and multiple speakers appear;
    falls back cleanly to single-voice synthesis otherwise."""
    speakers = {(getattr(ln, "speaker", "") or "narrator").strip() for ln in lines}
    if os.getenv("MULTIVOICE_ENABLED", "false").lower() not in ("1", "true", "yes") or len(speakers) <= 1:
        return synth_fn([ln.text for ln in lines], default_voice, out_dir)
    audio: list[Path] = []
    providers: list[str] = []
    for i, ln in enumerate(lines):
        v = speaker_voice(getattr(ln, "speaker", ""), default_voice, language)
        segs, prov = synth_fn([ln.text], v, out_dir / f"ln_{i:02d}")
        audio.append(segs[0])
        providers.append(prov)
    return audio, providers[0]
