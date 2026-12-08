"""Pillow-drawn images: chapter title cards, text-only fallback shots, and the YouTube thumbnail."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .. import characters

DEV_FONT = Path(__file__).resolve().parent.parent / "assets" / "fonts" / "NotoSansDevanagari-Bold.ttf"
CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
]
ACCENT = (255, 214, 10)


def font(size: int, text: str = "") -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if text and any("\u0900" <= ch <= "\u097f" for ch in text) and DEV_FONT.exists():
        return ImageFont.truetype(str(DEV_FONT), size)
    for p in [os.getenv("FONT_PATH", ""), *CANDIDATES]:
        if p and os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size)


def wrap(draw: ImageDraw.ImageDraw, text: str, fnt, max_w: int) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if draw.textlength(trial, font=fnt) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    return lines + ([cur] if cur else [])


def _gradient(w: int, h: int, top=(14, 18, 28), bottom=(36, 52, 84)) -> Image.Image:
    img = Image.new("RGB", (w, h))
    px = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(h - 1, 1)
        px.line([(0, y), (w, y)], fill=tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
    return img


def _centered(img: Image.Image, text: str, size: int, y: int, fill, stroke=0) -> int:
    text = characters.proofread_devanagari(text)
    d = ImageDraw.Draw(img)
    fnt = font(size, text)
    for ln in wrap(d, text, fnt, int(img.width * 0.82)):
        w = d.textlength(ln, font=fnt)
        d.text(((img.width - w) / 2, y), ln, font=fnt, fill=fill, stroke_width=stroke, stroke_fill=(0, 0, 0))
        y += int(size * 1.18)
    return y


def chapter_card(path: Path, n: int, title: str, w: int, h: int) -> Path:
    img = _gradient(w, h)
    is_dev = any("\u0900" <= ch <= "\u097f" for ch in title)
    ch_label = f"अध्याय {n}" if is_dev else f"CHAPTER {n}"
    y = _centered(img, ch_label, int(h * 0.05), int(h * 0.36), ACCENT)
    _centered(img, title if is_dev else title.upper(), int(h * 0.09), y + int(h * 0.02), (255, 255, 255))
    img.save(path)
    return path


def text_shot(path: Path, text: str, w: int, h: int) -> Path:
    img = _gradient(w, h, (20, 20, 30), (50, 40, 70))
    _centered(img, text, int(h * 0.06), int(h * 0.30), (255, 255, 255))
    img.save(path)
    return path


def extract_frame(video: Path, out: Path, at: float = 1.0) -> Path | None:
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", str(at), "-i", str(video), "-frames:v", "1", str(out)])
    return out if r.returncode == 0 and out.exists() else None


def thumbnail(out: Path, text: str, background: Path | None, w: int = 1280, h: int = 720) -> Path:
    """1280x720 JPEG: darkened footage frame, left-weighted gradient, 1-3 huge words in white/yellow."""
    if background and background.exists():
        bg = Image.open(background).convert("RGB")
        scale = max(w / bg.width, h / bg.height)
        bg = bg.resize((int(bg.width * scale), int(bg.height * scale)))
        bg = bg.crop(((bg.width - w) // 2, (bg.height - h) // 2, (bg.width - w) // 2 + w, (bg.height - h) // 2 + h))
        bg = Image.blend(bg.filter(ImageFilter.GaussianBlur(1)), Image.new("RGB", (w, h), (0, 0, 0)), 0.25)
    else:
        bg = _gradient(w, h)
    shade = Image.new("L", (w, h))
    sd = ImageDraw.Draw(shade)
    for x in range(w):
        sd.line([(x, 0), (x, h)], fill=int(190 * max(0.0, 1 - x / (w * 0.85))))
    bg.paste(Image.new("RGB", (w, h), (0, 0, 0)), mask=shade)
    d = ImageDraw.Draw(bg)
    words = text.upper().split()
    size = 190 if len(words) <= 2 else 150
    fnt = font(size, text)
    lines = wrap(d, " ".join(words), fnt, int(w * 0.62))[:3]
    y = (h - len(lines) * int(size * 1.05)) // 2
    for i, ln in enumerate(lines):
        d.text((60, y), ln, font=fnt, fill=ACCENT if i == len(lines) - 1 else (255, 255, 255),
               stroke_width=8, stroke_fill=(0, 0, 0))
        y += int(size * 1.05)
    bg.save(out, "JPEG", quality=88, optimize=True)
    return out


def short_thumbnail(out: Path, text: str, background: Path | None, w: int = 1080, h: int = 1920) -> Path:
    """1080x1920 vertical thumbnail / poster for Shorts: cinematic gradient overlay, gold accent banner."""
    text = characters.proofread_devanagari(text)
    if background and background.exists():
        bg = Image.open(background).convert("RGB")
        scale = max(w / bg.width, h / bg.height)
        bg = bg.resize((int(bg.width * scale), int(bg.height * scale)))
        bg = bg.crop(((bg.width - w) // 2, (bg.height - h) // 2, (bg.width - w) // 2 + w, (bg.height - h) // 2 + h))
        bg = Image.blend(bg.filter(ImageFilter.GaussianBlur(1)), Image.new("RGB", (w, h), (0, 0, 0)), 0.20)
    else:
        bg = _gradient(w, h)
    shade = Image.new("L", (w, h))
    sd = ImageDraw.Draw(shade)
    for y in range(h):
        factor = max(0.0, 1.0 - abs(y - h * 0.5) / (h * 0.5))
        sd.line([(0, y), (w, y)], fill=int(160 * (1 - factor * 0.5)))
    bg.paste(Image.new("RGB", (w, h), (0, 0, 0)), mask=shade)
    d = ImageDraw.Draw(bg)
    words = text.split()
    size = 120 if len(words) <= 4 else 96
    fnt = font(size, text)
    lines = wrap(d, " ".join(words), fnt, int(w * 0.85))[:4]
    y = int(h * 0.60) - (len(lines) * int(size * 1.1)) // 2
    for i, ln in enumerate(lines):
        d.text((int(w * 0.08), y), ln, font=fnt, fill=ACCENT if i == 0 or i == len(lines) - 1 else (255, 255, 255),
               stroke_width=7, stroke_fill=(0, 0, 0))
        y += int(size * 1.15)
    bg.save(out, "JPEG", quality=90, optimize=True)
    return out
