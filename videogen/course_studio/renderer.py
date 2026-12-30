"""Lecture visual renderer & packager (SVG 1080p slides, HTML preview, SRT, notes, VHS, FFmpeg recipe).

Pure Python stdlib so slides/notes/SRT/preview/code.zip/render.sh build anywhere, while automatically
emitting Udemy/YouTube-compliant 1080p30 H.264 + AAC stereo -16 LUFS assembly scripts.
"""
from __future__ import annotations

import html
import json
import textwrap
import zipfile
from dataclasses import dataclass
from pathlib import Path

from .captions import render_srt_cues, render_transcript, render_vtt_cues
from .storyboard import TOKEN_COLORS, Scene, Storyboard, highlight_java_html, tokenize_java_line
from .tts import AudioSegment, build_tts_script

BG = "#0f141e"
SURFACE = "#171e2d"
SURFACE_ALT = "#1e273a"
BORDER = "#2d3a54"
TEXT = "#eceff4"
MUTED = "#9aa7be"
ACCENT = "#f5b82e"
CYAN = "#62d0d8"
GREEN = "#8fbc6a"
RED = "#e06c75"
WIDTH = 1920
HEIGHT = 1080
FONT_UI = "DejaVu Sans, Segoe UI, Inter, Arial, sans-serif"
FONT_MONO = "DejaVu Sans Mono, JetBrains Mono, Fira Code, Consolas, monospace"


@dataclass(frozen=True)
class LectureBuildResult:
    lecture_id: str
    output_dir: Path
    slides_dir: Path
    preview_html: Path
    thumbnail_svg: Path
    captions_srt: Path
    notes_md: Path
    tts_script_json: Path
    render_script: Path
    terminal_tape: Path | None
    code_zip: Path | None
    total_duration_sec: float


def _esc(val: str) -> str:
    return html.escape(val, quote=True)


def _fmt_srt_ts(seconds: float) -> str:
    ms = int(round(max(0.0, seconds) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _wrap_text(text: str, max_chars: int) -> list[str]:
    lines: list[str] = []
    for raw in text.splitlines():
        if not raw.strip():
            lines.append("")
        else:
            lines.extend(textwrap.wrap(raw, width=max_chars, break_long_words=True, replace_whitespace=False))
    return lines or [""]


def _svg_code_block(
    code: str,
    x: int,
    y: int,
    w: int,
    h: int,
    label: str = "",
    label_color: str = CYAN,
    highlight_lines: tuple[int, ...] = (),
    font_size: int = 24,
) -> str:
    parts = [
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="16" fill="{SURFACE}" stroke="{BORDER}" stroke-width="2"/>',
    ]
    code_y = y + 36
    if label:
        parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="52" rx="16" fill="{SURFACE_ALT}"/>')
        parts.append(f'<text x="{x + 28}" y="{y + 34}" fill="{label_color}" font-family="{FONT_UI}" font-size="22" font-weight="700">{_esc(label)}</text>')
        code_y = y + 92

    line_h = int(font_size * 1.48)
    max_lines = max(1, (y + h - code_y - 16) // line_h)
    lines = code.splitlines()[:max_lines]
    for idx, line in enumerate(lines, start=1):
        ly = code_y + (idx - 1) * line_h
        if idx in highlight_lines:
            parts.append(
                f'<rect x="{x + 6}" y="{ly - font_size + 4}" width="{w - 12}" height="{line_h}" rx="6" fill="#293855" opacity="0.9"/>'
            )
            parts.append(
                f'<rect x="{x + 6}" y="{ly - font_size + 4}" width="6" height="{line_h}" fill="{ACCENT}"/>'
            )
        parts.append(
            f'<text x="{x + 24}" y="{ly}" fill="#5c6a82" font-family="{FONT_MONO}" font-size="{font_size - 2}">{idx:>2}</text>'
        )
        tspans = "".join(
            f'<tspan fill="{TOKEN_COLORS[kind]}">{_esc(tok)}</tspan>'
            for kind, tok in tokenize_java_line(line)
        )
        parts.append(
            f'<text x="{x + 74}" y="{ly}" xml:space="preserve" font-family="{FONT_MONO}" font-size="{font_size}">{tspans}</text>'
        )
    return "\n".join(parts)


def _svg_header(sb: Storyboard, scene: Scene, idx: int, total: int) -> str:
    pct = int(round((idx / max(total, 1)) * (WIDTH - 160)))
    badge_color = "#e06c75" if sb.feature_stage == "preview" else ("#b48ead" if sb.feature_stage == "incubator" else GREEN)
    jeps_label = (" · " + " ".join(f"JEP {j}" for j in sb.jeps)) if sb.jeps else ""
    return f"""
  <rect x="0" y="0" width="{WIDTH}" height="{HEIGHT}" fill="{BG}"/>
  <rect x="0" y="0" width="{WIDTH}" height="8" fill="{ACCENT}"/>
  <text x="80" y="68" fill="{MUTED}" font-family="{FONT_UI}" font-size="22" font-weight="600">{_esc(sb.lecture_id.upper())}{_esc(jeps_label)}</text>
  <rect x="1430" y="34" width="410" height="44" rx="22" fill="{SURFACE_ALT}" stroke="{badge_color}" stroke-width="2"/>
  <text x="1635" y="64" text-anchor="middle" fill="{badge_color}" font-family="{FONT_UI}" font-size="20" font-weight="700">{_esc(sb.stage_badge)}</text>
  <text x="80" y="148" fill="{TEXT}" font-family="{FONT_UI}" font-size="52" font-weight="800">{_esc(scene.title)}</text>
  <rect x="80" y="1028" width="{WIDTH - 160}" height="8" rx="4" fill="{SURFACE_ALT}"/>
  <rect x="80" y="1028" width="{pct}" height="8" rx="4" fill="{ACCENT}"/>
  <text x="80" y="1062" fill="{MUTED}" font-family="{FONT_UI}" font-size="18">Java 8 / 17 / 21 → 25–27 Upgrade Series</text>
  <text x="{WIDTH - 80}" y="1062" text-anchor="end" fill="{MUTED}" font-family="{FONT_UI}" font-size="18">Scene {idx} / {total}</text>
"""


def _svg_callout(text: str, y: int = 918) -> str:
    if not text:
        return ""
    lines = _wrap_text(text, 98)[:2]
    t = "".join(
        f'<text x="120" y="{y + 38 + i * 32}" fill="{TEXT}" font-family="{FONT_UI}" font-size="24">{_esc(ln)}</text>'
        for i, ln in enumerate(lines)
    )
    return (
        f'<rect x="80" y="{y}" width="{WIDTH - 160}" height="86" rx="12" fill="{SURFACE_ALT}" stroke="{ACCENT}" stroke-width="2"/>'
        f'<rect x="80" y="{y}" width="8" height="86" rx="4" fill="{ACCENT}"/>'
        f'{t}'
    )


def render_scene_svg(sb: Storyboard, scene: Scene, idx: int, total: int) -> str:
    """Render a crisp 1920x1080 vector SVG slide for any scene type."""
    body: list[str] = [_svg_header(sb, scene, idx, total)]

    if scene.kind == "title_hook":
        if scene.subtitle:
            for i, ln in enumerate(_wrap_text(scene.subtitle, 62)[:2]):
                body.append(f'<text x="80" y="{240 + i * 48}" fill="{CYAN}" font-family="{FONT_UI}" font-size="34" font-weight="600">{_esc(ln)}</text>')
        by = 380
        body.append(f'<rect x="80" y="340" width="{WIDTH - 160}" height="520" rx="20" fill="{SURFACE}" stroke="{BORDER}" stroke-width="2"/>')
        body.append(f'<text x="130" y="405" fill="{ACCENT}" font-family="{FONT_UI}" font-size="26" font-weight="700">WHAT YOU WILL MASTER</text>')
        for i, bullet in enumerate(scene.bullets[:6]):
            body.append(f'<circle cx="145" cy="{470 + i * 68}" r="10" fill="{ACCENT}"/>')
            body.append(f'<text x="178" y="{480 + i * 68}" fill="{TEXT}" font-family="{FONT_UI}" font-size="30">{_esc(bullet)}</text>')
    elif scene.kind == "code_diff":
        body.append(_svg_code_block(scene.code_left, 80, 200, 855, 690, scene.label_left, RED, font_size=22))
        body.append(_svg_code_block(scene.code_right, 985, 200, 855, 690, scene.label_right, GREEN, scene.highlight_lines, font_size=22))
        body.append(_svg_callout(scene.callout))
    elif scene.kind == "code_walkthrough":
        body.append(_svg_code_block(scene.code, 80, 200, WIDTH - 160, 690, scene.subtitle or "Verified Java Source", CYAN, scene.highlight_lines, font_size=27))
        body.append(_svg_callout(scene.callout))
    elif scene.kind == "terminal":
        term_text = f"$ {scene.command}\n\n{scene.output}\n[exit code: {scene.exit_code}]"
        body.append(f'<rect x="80" y="200" width="{WIDTH - 160}" height="690" rx="16" fill="#090c12" stroke="{BORDER}" stroke-width="2"/>')
        body.append(f'<rect x="80" y="200" width="{WIDTH - 160}" height="52" rx="16" fill="{SURFACE_ALT}"/>')
        body.append(f'<circle cx="118" cy="226" r="9" fill="#e06c75"/><circle cx="148" cy="226" r="9" fill="#ebcb8b"/><circle cx="178" cy="226" r="9" fill="#a3be8c"/>')
        body.append(f'<text x="215" y="234" fill="{MUTED}" font-family="{FONT_MONO}" font-size="20">terminal — verified JDK execution</text>')
        for i, line in enumerate(_wrap_text(term_text, 92)[:18]):
            color = ACCENT if line.startswith("$ ") else (GREEN if "[exit code: 0]" in line else (RED if "error:" in line.lower() or "exit code: 1" in line else TEXT))
            body.append(f'<text x="116" y="{306 + i * 33}" xml:space="preserve" fill="{color}" font-family="{FONT_MONO}" font-size="24">{_esc(line)}</text>')
        body.append(_svg_callout(scene.callout))
    elif scene.kind == "diagram":
        steps = list(scene.diagram_steps)[:5]
        if scene.diagram_svg:
            body.append(f'<g transform="translate(80,210)">{scene.diagram_svg}</g>')
        elif steps:
            box_w = min(320, (WIDTH - 160 - (len(steps) - 1) * 40) // max(1, len(steps)))
            for i, step in enumerate(steps):
                bx = 80 + i * (box_w + 40)
                body.append(f'<rect x="{bx}" y="300" width="{box_w}" height="280" rx="18" fill="{SURFACE}" stroke="{CYAN if i % 2 == 0 else ACCENT}" stroke-width="3"/>')
                body.append(f'<text x="{bx + box_w // 2}" y="352" text-anchor="middle" fill="{ACCENT}" font-family="{FONT_UI}" font-size="24" font-weight="700">STEP {i + 1}</text>')
                for li, ln in enumerate(_wrap_text(step, 20)[:4]):
                    body.append(f'<text x="{bx + box_w // 2}" y="{414 + li * 34}" text-anchor="middle" fill="{TEXT}" font-family="{FONT_UI}" font-size="24">{_esc(ln)}</text>')
                if i < len(steps) - 1:
                    ax = bx + box_w + 8
                    body.append(f'<line x1="{ax}" y1="440" x2="{ax + 24}" y2="440" stroke="{ACCENT}" stroke-width="4"/>')
                    body.append(f'<polygon points="{ax + 24},430 {ax + 34},440 {ax + 24},450" fill="{ACCENT}"/>')
        if scene.bullets:
            for i, b in enumerate(scene.bullets[:3]):
                body.append(f'<text x="110" y="{680 + i * 54}" fill="{TEXT}" font-family="{FONT_UI}" font-size="28">• {_esc(b)}</text>')
        body.append(_svg_callout(scene.callout))
    elif scene.kind == "comparison":
        cols = list(scene.columns) or ["Aspect", "Java 8 / 17 / 21", "Java 25 (JEP 512)"]
        col_w = (WIDTH - 160) // len(cols)
        body.append(f'<rect x="80" y="210" width="{WIDTH - 160}" height="74" rx="12" fill="{SURFACE_ALT}"/>')
        for ci, c in enumerate(cols):
            body.append(f'<text x="{110 + ci * col_w}" y="256" fill="{ACCENT}" font-family="{FONT_UI}" font-size="26" font-weight="700">{_esc(c)}</text>')
        for ri, row in enumerate(scene.rows[:7]):
            ry = 294 + ri * 84
            fill = SURFACE if ri % 2 == 0 else "#131926"
            body.append(f'<rect x="80" y="{ry}" width="{WIDTH - 160}" height="76" rx="8" fill="{fill}" stroke="{BORDER}" stroke-width="1"/>')
            for ci, cell in enumerate(row[:len(cols)]):
                body.append(f'<text x="{110 + ci * col_w}" y="{ry + 48}" fill="{TEXT}" font-family="{FONT_UI}" font-size="24">{_esc(cell[:46])}</text>')
        body.append(_svg_callout(scene.callout))
    elif scene.kind == "reference":
        body.append(f'<rect x="80" y="220" width="{WIDTH - 160}" height="640" rx="20" fill="{SURFACE}" stroke="{BORDER}" stroke-width="2"/>')
        y = 300
        for ref in scene.references[:6]:
            body.append(f'<circle cx="136" cy="{y - 8}" r="9" fill="{CYAN}"/>')
            body.append(f'<text x="168" y="{y}" fill="{TEXT}" font-family="{FONT_UI}" font-size="30" font-weight="700">{_esc(ref.get("label", ""))}</text>')
            body.append(f'<text x="168" y="{y + 38}" fill="{CYAN}" font-family="{FONT_MONO}" font-size="23">{_esc(ref.get("url", ""))}</text>')
            y += 102
        if sb.repo_path:
            body.append(f'<text x="130" y="810" fill="{ACCENT}" font-family="{FONT_MONO}" font-size="26">Companion Code: {_esc(sb.repo_path)}</text>')
        body.append(_svg_callout(scene.callout))
    elif scene.kind == "quiz":
        for i, ln in enumerate(_wrap_text(scene.subtitle, 64)[:2]):
            body.append(f'<text x="80" y="{240 + i * 48}" fill="{TEXT}" font-family="{FONT_UI}" font-size="34" font-weight="700">{_esc(ln)}</text>')
        for i, opt in enumerate(scene.options[:4]):
            oy = 360 + i * 116
            is_ans = i == scene.answer_index
            stroke = GREEN if is_ans else BORDER
            body.append(f'<rect x="80" y="{oy}" width="{WIDTH - 160}" height="92" rx="14" fill="{SURFACE}" stroke="{stroke}" stroke-width="{3 if is_ans else 2}"/>')
            badge = f"{chr(65 + i)}" + (" ✓" if is_ans else "")
            body.append(f'<text x="120" y="{oy + 56}" fill="{GREEN if is_ans else ACCENT}" font-family="{FONT_UI}" font-size="28" font-weight="800">{badge}</text>')
            body.append(f'<text x="190" y="{oy + 56}" fill="{TEXT}" font-family="{FONT_UI}" font-size="28">{_esc(opt)}</text>')
        body.append(_svg_callout(scene.explanation or scene.callout))

    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" width="{WIDTH}" height="{HEIGHT}">\n{"".join(body)}\n</svg>\n'


def render_thumbnail_svg(sb: Storyboard) -> str:
    jeps = " ".join(f"JEP {j}" for j in sb.jeps) if sb.jeps else f"JDK {sb.jdk}"
    title_lines = _wrap_text(sb.title, 22)[:3]
    title_svg = "".join(
        f'<text x="72" y="{290 + i * 88}" fill="{TEXT}" font-family="{FONT_UI}" font-size="68" font-weight="900">{_esc(ln)}</text>'
        for i, ln in enumerate(title_lines)
    )
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720" width="1280" height="720">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#0f141e"/>
      <stop offset="100%" stop-color="#1e2f4f"/>
    </linearGradient>
  </defs>
  <rect width="1280" height="720" fill="url(#bg)"/>
  <rect x="0" y="0" width="1280" height="12" fill="{ACCENT}"/>
  <rect x="72" y="76" width="320" height="58" rx="29" fill="{ACCENT}"/>
  <text x="232" y="114" text-anchor="middle" fill="#0f141e" font-family="{FONT_UI}" font-size="28" font-weight="900">{_esc(jeps)}</text>
  <text x="420" y="114" fill="{CYAN}" font-family="{FONT_UI}" font-size="26" font-weight="700">JAVA 8/17/21 → 25–27</text>
  {title_svg}
  <text x="72" y="640" fill="{MUTED}" font-family="{FONT_MONO}" font-size="26">VERIFIED CODE · REAL OUTPUT · {_esc(sb.lecture_id.upper())}</text>
</svg>
"""


def render_srt(sb: Storyboard, segments: list[AudioSegment]) -> str:
    """Build broadcast-grade 2-line SRT subtitles timed to audio segments (or draft estimates)."""
    return render_srt_cues(sb, segments)


def render_vtt(sb: Storyboard, segments: list[AudioSegment]) -> str:
    """Build Udemy/HTML5 WebVTT (.vtt) subtitles timed to audio segments."""
    return render_vtt_cues(sb, segments)


def render_lesson_notes(sb: Storyboard) -> str:
    lines = [
        f"# {sb.title}",
        "",
        f"> **Lecture ID:** `{sb.lecture_id}` · **Badge:** `{sb.stage_badge}` · **Estimated Duration:** ~{sb.total_estimated_sec / 60:.1f} min",
        "",
    ]
    if sb.subtitle:
        lines.extend([sb.subtitle, ""])
    if sb.repo_path:
        lines.extend([f"**Companion Code:** `{sb.repo_path}`", ""])

    for idx, scene in enumerate(sb.scenes, start=1):
        lines.append(f"## {idx}. {scene.title}")
        lines.append("")
        lines.append(scene.narration)
        lines.append("")
        if scene.code_left or scene.code_right:
            lines.append(f"**{scene.label_left}**")
            lines.append("```java\n" + scene.code_left.strip() + "\n```")
            lines.append(f"**{scene.label_right}**")
            lines.append("```java\n" + scene.code_right.strip() + "\n```")
            lines.append("")
        if scene.code:
            lines.append("```java\n" + scene.code.strip() + "\n```")
            lines.append("")
        if scene.command:
            lines.append("```bash\n$ " + scene.command + "\n" + scene.output.strip() + "\n```")
            lines.append("")
        if scene.references:
            for ref in scene.references:
                lines.append(f"- [{ref.get('label', ref.get('url', ''))}]({ref.get('url', '')})")
            lines.append("")
        if scene.options:
            for oi, opt in enumerate(scene.options):
                mark = " ✅" if oi == scene.answer_index else ""
                lines.append(f"- {chr(65 + oi)}. {opt}{mark}")
            if scene.explanation:
                lines.append(f"\n*Answer note:* {scene.explanation}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_preview_html(sb: Storyboard, segments: list[AudioSegment]) -> str:
    """Standalone interactive browser preview of all SVG slides + narration + highlighted code."""
    durations = (
        [seg.duration_sec for seg in segments]
        if len(segments) == len(sb.scenes)
        else [s.estimated_duration_sec() for s in sb.scenes]
    )
    payload = [
        {
            "id": scene.id,
            "title": scene.title,
            "kind": scene.kind,
            "duration": dur,
            "narration": scene.narration,
            "svg_file": f"slides/{idx:02d}-{scene.id}.svg",
        }
        for idx, (scene, dur) in enumerate(zip(sb.scenes, durations), start=1)
    ]
    data_json = json.dumps(payload, ensure_ascii=False)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<title>{_esc(sb.title)} — Preview</title>
<style>
  body {{ margin:0; font-family:{FONT_UI}; background:#0b0f17; color:{TEXT}; display:flex; flex-direction:column; align-items:center; padding:20px; }}
  .frame {{ width:min(1280px, 95vw); aspect-ratio:16/9; border:2px solid {BORDER}; border-radius:12px; overflow:hidden; background:{BG}; }}
  .frame img {{ width:100%; height:100%; display:block; }}
  .controls {{ width:min(1280px, 95vw); display:flex; gap:12px; align-items:center; margin:14px 0; }}
  button {{ background:{SURFACE_ALT}; color:{TEXT}; border:1px solid {BORDER}; padding:10px 18px; border-radius:8px; cursor:pointer; font-weight:700; }}
  button:hover {{ border-color:{ACCENT}; }}
  .notes {{ width:min(1280px, 95vw); background:{SURFACE}; border:1px solid {BORDER}; border-radius:10px; padding:16px 20px; line-height:1.55; }}
  .meta {{ color:{MUTED}; font-size:14px; margin-left:auto; }}
</style>
</head>
<body>
  <div class="frame"><img id="slide" alt="slide"/></div>
  <div class="controls">
    <button onclick="go(-1)">← Prev</button>
    <button onclick="go(1)">Next →</button>
    <span id="label"></span>
    <span class="meta" id="meta"></span>
  </div>
  <div class="notes"><strong id="title"></strong><p id="narration"></p></div>
<script>
const SCENES = {data_json};
let i = 0;
function show() {{
  const s = SCENES[i];
  document.getElementById('slide').src = s.svg_file;
  document.getElementById('label').textContent = `Scene ${{i + 1}} / ${{SCENES.length}} (${{s.kind}})`;
  document.getElementById('meta').textContent = `~${{s.duration.toFixed(1)}}s`;
  document.getElementById('title').textContent = s.title;
  document.getElementById('narration').textContent = s.narration;
}}
function go(d) {{ i = (i + d + SCENES.length) % SCENES.length; show(); }}
document.addEventListener('keydown', e => {{ if (e.key === 'ArrowRight') go(1); if (e.key === 'ArrowLeft') go(-1); }});
show();
</script>
</body>
</html>
"""


def render_vhs_tape(sb: Storyboard) -> str | None:
    term_scenes = [s for s in sb.scenes if s.kind == "terminal" and s.command]
    if not term_scenes:
        return None
    lines = [
        "Output terminal.mp4",
        "Set FontSize 22",
        "Set Width 1920",
        "Set Height 1080",
        'Set Theme "Nord"',
        "Set TypingSpeed 40ms",
        "",
    ]
    for s in term_scenes:
        lines.append(f"# {s.title}")
        lines.append(f'Type "{s.command}"')
        lines.append("Enter")
        lines.append("Sleep 3s")
        lines.append("")
    return "\n".join(lines)


def render_ffmpeg_script(sb: Storyboard, segments: list[AudioSegment]) -> str:
    """Emit a deterministic 1080p30 H.264 + AAC stereo -16 LUFS assembly script."""
    durations = (
        [seg.duration_sec for seg in segments]
        if len(segments) == len(sb.scenes)
        else [s.estimated_duration_sec() for s in sb.scenes]
    )
    lines = [
        "#!/usr/bin/env bash",
        "# Udemy & YouTube compliant 1080p30 H.264 yuv420p + AAC stereo 48kHz -16 LUFS assembly",
        "set -euo pipefail",
        'cd "$(dirname "$0")"',
        "mkdir -p build",
        "",
        "# 1. Convert SVG slides to 1920x1080 PNG (requires cairosvg, inkscape, or chromium)",
        "for f in slides/*.svg; do",
        '  out="build/$(basename "${f%.svg}.png")"',
        '  if command -v rsvg-convert >/dev/null; then',
        '    rsvg-convert -w 1920 -h 1080 "$f" -o "$out"',
        '  else',
        '    echo "Install librsvg2-bin (rsvg-convert) or cairosvg to rasterize $f" >&2; exit 1',
        "  fi",
        "done",
        "",
        "# 2. Build timed slide concat list",
        ": > build/slides.txt",
    ]
    for idx, (scene, dur) in enumerate(zip(sb.scenes, durations), start=1):
        png_name = f"build/{idx:02d}-{scene.id}.png"
        lines.append(f"printf \"file '%s'\\nduration %.2f\\n\" \"$PWD/{png_name}\" {dur:.2f} >> build/slides.txt")
    last_png = f"build/{len(sb.scenes):02d}-{sb.scenes[-1].id}.png"
    lines.append(f"printf \"file '%s'\\n\" \"$PWD/{last_png}\" >> build/slides.txt")
    lines.extend([
        "",
        "# 3. Mux narration audio (human override narration.wav if present, else concat audio/*.mp3|wav)",
        'AUDIO_IN="narration.wav"',
        'if [ ! -f "$AUDIO_IN" ]; then',
        '  AUDIO_IN="build/silent_fallback.wav"',
        f"  ffmpeg -y -f lavfi -i anullsrc=r=48000:cl=stereo -t {sum(durations):.2f} \"$AUDIO_IN\"",
        "fi",
        "",
        "# 4. Assemble final video_1080p.mp4 (-16 LUFS stereo 48kHz, H.264 High yuv420p, CRF 18, +faststart)",
        'ffmpeg -y -f concat -safe 0 -i build/slides.txt -i "$AUDIO_IN" \\',
        '  -vf "scale=1920:1080,fps=30,format=yuv420p" \\',
        '  -af "loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000" \\',
        '  -c:v libx264 -profile:v high -preset medium -crf 18 -pix_fmt yuv420p \\',
        '  -c:a aac -ac 2 -b:a 192k -movflags +faststart -shortest \\',
        '  video_1080p.mp4',
        "",
        "# 5. Rasterize 1280x720 thumbnail",
        "rsvg-convert -w 1280 -h 720 thumbnail_1280x720.svg -o thumbnail_1280x720.jpg",
    ])
    return "\n".join(lines) + "\n"


def package_code_zip(code_dir: Path, out_zip: Path) -> Path:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(code_dir.rglob("*")):
            if p.is_file():
                zf.write(p, arcname=str(p.relative_to(code_dir)))
    return out_zip


def build_lecture_package(
    sb: Storyboard,
    output_dir: Path,
    *,
    code_dir: Path | None = None,
    quiz_json: Path | None = None,
    segments: list[AudioSegment] | None = None,
) -> LectureBuildResult:
    """Build complete lecture deliverable package (SVG slides, HTML preview, SRT, notes, recipe, zip)."""
    output_dir.mkdir(parents=True, exist_ok=True)
    slides_dir = output_dir / "slides"
    slides_dir.mkdir(parents=True, exist_ok=True)
    for stale_svg in slides_dir.glob("*.svg"):
        stale_svg.unlink()

    segs = segments or [AudioSegment(scene_id=s.id, path=None, duration_sec=s.estimated_duration_sec(), source="estimated") for s in sb.scenes]
    total = len(sb.scenes)
    for idx, scene in enumerate(sb.scenes, start=1):
        svg = render_scene_svg(sb, scene, idx, total)
        (slides_dir / f"{idx:02d}-{scene.id}.svg").write_text(svg, encoding="utf-8")

    thumb_svg = output_dir / "thumbnail_1280x720.svg"
    thumb_svg.write_text(render_thumbnail_svg(sb), encoding="utf-8")

    srt_path = output_dir / "captions_en.srt"
    srt_path.write_text(render_srt(sb, segs), encoding="utf-8")

    vtt_path = output_dir / "captions_en.vtt"
    vtt_path.write_text(render_vtt(sb, segs), encoding="utf-8")

    transcript_path = output_dir / "transcript_en.txt"
    transcript_path.write_text(render_transcript(sb, segs), encoding="utf-8")

    notes_path = output_dir / "lesson_notes.md"
    notes_path.write_text(render_lesson_notes(sb), encoding="utf-8")

    tts_path = output_dir / "tts_script.json"
    tts_path.write_text(json.dumps(build_tts_script(sb), indent=2, ensure_ascii=False), encoding="utf-8")

    preview_path = output_dir / "preview.html"
    preview_path.write_text(render_preview_html(sb, segs), encoding="utf-8")

    render_sh = output_dir / "render.sh"
    render_sh.write_text(render_ffmpeg_script(sb, segs), encoding="utf-8")

    tape_content = render_vhs_tape(sb)
    tape_path: Path | None = None
    if tape_content:
        tape_path = output_dir / "terminal.tape"
        tape_path.write_text(tape_content, encoding="utf-8")

    code_zip: Path | None = None
    if code_dir and code_dir.is_dir():
        code_zip = package_code_zip(code_dir, output_dir / "code.zip")

    if quiz_json and quiz_json.is_file():
        (output_dir / "quiz.json").write_text(quiz_json.read_text(encoding="utf-8"), encoding="utf-8")

    total_sec = round(sum(seg.duration_sec for seg in segs), 2)
    return LectureBuildResult(
        lecture_id=sb.lecture_id,
        output_dir=output_dir,
        slides_dir=slides_dir,
        preview_html=preview_path,
        thumbnail_svg=thumb_svg,
        captions_srt=srt_path,
        notes_md=notes_path,
        tts_script_json=tts_path,
        render_script=render_sh,
        terminal_tape=tape_path,
        code_zip=code_zip,
        total_duration_sec=total_sec,
    )


def render_course_index(
    course_title: str,
    sections: list[tuple[int, str, list[dict[str, object]]]],
    out_path: Path,
) -> Path:
    """Write a standalone dark-theme HTML course index linking all lecture previews, notes & assets."""
    total_lectures = sum(len(items) for _, _, items in sections)
    total_slides = sum(int(item["slides"]) for _, _, items in sections for item in items)
    total_sec = sum(float(item["duration_sec"]) for _, _, items in sections for item in items)

    blocks: list[str] = []
    for sec_idx, sec_title, items in sections:
        li_rows: list[str] = []
        for item in items:
            lid = str(item["id"])
            title = _esc(str(item["title"]))
            badge = _esc(str(item["badge"]))
            stage = str(item["stage"])
            slides = int(item["slides"])
            mins = float(item["duration_sec"]) / 60.0
            badge_cls = "preview" if stage == "preview" else ("incubator" if stage == "incubator" else "stable")
            extras = [f'<a href="{lid}/lesson_notes.md">notes</a>']
            if item.get("has_code"):
                extras.append(f'<a href="{lid}/code.zip">code.zip</a>')
            if item.get("has_quiz"):
                extras.append(f'<a href="{lid}/quiz.json">quiz</a>')
            if item.get("has_video"):
                extras.append(f'<a href="{lid}/video_1080p.mp4">MP4</a>')
            reused = f' <span class="meta">[shared: {item["source"]}]</span>' if item.get("source") else ""
            li_rows.append(
                f'<li><a href="{lid}/preview.html"><strong>{lid}</strong> — {title}</a> '
                f'<span class="badge {badge_cls}">{badge}</span> '
                f'<span class="meta">({slides} slides, ~{mins:.1f} min)</span>{reused} '
                f'· {" · ".join(extras)}</li>'
            )
        blocks.append(f'<h2>Section {sec_idx}: {_esc(sec_title)}</h2><ul>{"".join(li_rows)}</ul>')

    html_doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"/><title>{_esc(course_title)}</title>
<style>
  body {{ font-family:{FONT_UI}; background:{BG}; color:{TEXT}; max-width:1160px; margin:0 auto; padding:32px; line-height:1.7; }}
  h1 {{ color:{ACCENT}; margin-bottom:6px; }}
  h2 {{ color:{CYAN}; border-bottom:1px solid {BORDER}; padding-bottom:6px; margin-top:28px; }}
  a {{ color:#88c0d0; text-decoration:none; }} a:hover {{ text-decoration:underline; }}
  .badge {{ font-size:12px; padding:2px 8px; border-radius:10px; border:1px solid {BORDER}; margin-left:6px; }}
  .stable {{ color:{GREEN}; }} .preview {{ color:{RED}; }} .incubator {{ color:#b48ead; }}
  .meta {{ color:{MUTED}; font-size:13px; }}
</style></head>
<body>
  <h1>{_esc(course_title)}</h1>
  <p class="meta">{len(sections)} sections · {total_lectures} lectures · {total_slides} SVG slides (1920×1080) · ~{total_sec / 60.0:.1f} min narration</p>
  {"".join(blocks)}
</body></html>
"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(html_doc, encoding="utf-8")
    return out_path

