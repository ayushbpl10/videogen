"""Long-form narration with the same free local Kokoro model OpenReels uses, in one batch process."""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path

from ..secure import child_env

log = logging.getLogger("videogen.longform.voice")
WORKER_SRC = Path(__file__).with_name("kokoro_batch.ts")
SR = 24000


def _ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


def duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return float(out.strip())


def synthesize(texts: list[str], voice: str, out_dir: Path, tail: float = 0.28, language: str = "en", kids: bool = False) -> list[Path]:
    """One WAV per text, each followed by `tail` seconds of silence (natural sentence gap).
    Returns the padded WAV paths in order."""
    out_dir.mkdir(parents=True, exist_ok=True)
    is_hindi = language == "hi" or any("\u0900" <= ch <= "\u097f" for ch in "".join(texts))
    if is_hindi:
        from .. import nativeshort
        wavs, _ = nativeshort._tts("hi", texts, voice, out_dir, kids=kids)
        return wavs
    openreels = Path(os.getenv("OPENREELS_DIR", "/opt/openreels"))
    worker = openreels / "src" / "providers" / "tts" / "videogen-kokoro-batch.ts"
    shutil.copyfile(WORKER_SRC, worker)
    raw = out_dir / "raw"
    raw.mkdir(exist_ok=True)
    cfg = out_dir / "tts.json"
    cfg.write_text(json.dumps({"voice": voice, "outDir": str(raw),
                               "items": [{"id": f"{i:04d}", "text": t} for i, t in enumerate(texts)]}))
    tsx = openreels / "node_modules" / "tsx" / "dist" / "cli.mjs"
    log.info("synthesizing %d lines with Kokoro voice %s", len(texts), voice)
    subprocess.run([os.getenv("NODE_BIN", "node"), str(tsx), str(worker), str(cfg)], cwd=openreels, env=child_env(), check=True,
                   timeout=3 * 3600)
    padded = []
    for i in range(len(texts)):
        src, dst = raw / f"{i:04d}.wav", out_dir / f"{i:04d}.wav"
        _ff("-i", str(src), "-af", f"apad=pad_dur={tail}", "-ar", str(SR), "-ac", "1", "-c:a", "pcm_f32le", str(dst))
        padded.append(dst)
    return padded


def silence(path: Path, seconds: float) -> Path:
    _ff("-f", "lavfi", "-i", f"anullsrc=r={SR}:cl=mono", "-t", f"{seconds:.3f}", "-c:a", "pcm_f32le", str(path))
    return path
