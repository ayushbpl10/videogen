"""Broadcast-grade caption generator: short 2-line timed cues in SRT, WebVTT (.vtt), and transcript TXT.

Follows Udemy / YouTube / Vimeo readability guidelines:
  - max 42 characters per line, max 2 lines per cue (~84 chars)
  - proportional timing inside each scene's real audio duration (monotonic, non-overlapping)
  - exports SubRip (.srt), WebVTT (.vtt), and timestamped plain transcript (.txt)
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

from .storyboard import Storyboard
from .tts import AudioSegment

MAX_LINE_CHARS = 42
MAX_LINES_PER_CUE = 2
MAX_CUE_CHARS = MAX_LINE_CHARS * MAX_LINES_PER_CUE

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class CaptionCue:
    index: int
    start_sec: float
    end_sec: float
    lines: tuple[str, ...]

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def fmt_srt_ts(seconds: float) -> str:
    ms = int(round(max(0.0, seconds) * 1000))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def fmt_vtt_ts(seconds: float) -> str:
    return fmt_srt_ts(seconds).replace(",", ".")


def fmt_mmss(seconds: float) -> str:
    total = int(max(0.0, seconds))
    m, s = divmod(total, 60)
    return f"{m:02d}:{s:02d}"


def _wrap_two_lines(text: str, max_line: int = MAX_LINE_CHARS) -> tuple[str, ...]:
    """Wrap text into at most 2 balanced lines targeting <= max_line chars each."""
    words = text.split()
    if not words:
        return ("",)
    joined = " ".join(words)
    if len(joined) <= max_line:
        return (joined,)
    # Balance split near midpoint while respecting max_line
    best_idx = 1
    best_diff = 10**9
    for i in range(1, len(words)):
        l1 = " ".join(words[:i])
        l2 = " ".join(words[i:])
        if len(l1) <= max_line and len(l2) <= max_line:
            diff = abs(len(l1) - len(l2))
            if diff < best_diff:
                best_diff = diff
                best_idx = i
    if best_diff < 10**9:
        return (" ".join(words[:best_idx]), " ".join(words[best_idx:]))
    # Greedy fallback
    line1_words: list[str] = []
    cur = 0
    for w in words:
        add = len(w) + (1 if line1_words else 0)
        if cur + add <= max_line or not line1_words:
            line1_words.append(w)
            cur += add
        else:
            break
    line2 = " ".join(words[len(line1_words) :])
    return (" ".join(line1_words), line2) if line2 else (" ".join(line1_words),)


def _fits_two_lines(text: str, max_line: int = MAX_LINE_CHARS) -> bool:
    lines = _wrap_two_lines(text, max_line)
    return len(lines) <= MAX_LINES_PER_CUE and all(len(ln) <= max_line for ln in lines)


def _chunk_text_for_cues(text: str, max_cue_chars: int = MAX_CUE_CHARS) -> list[str]:
    """Split narration into readable chunks guaranteed to wrap cleanly into <=2 lines x 42 chars."""
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        return []
    # Protect common abbreviations so we don't split mid-sentence
    protected = cleaned
    for abbr in ("e.g.", "i.e.", "vs.", "etc."):
        protected = protected.replace(abbr, abbr.replace(".", "\u0000"))
    raw_sentences = [s.replace("\u0000", ".").strip() for s in _SENTENCE_SPLIT_RE.split(protected) if s.strip()]

    chunks: list[str] = []
    for sent in raw_sentences:
        if len(sent) <= max_cue_chars and _fits_two_lines(sent):
            chunks.append(sent)
            continue
        # Split long sentence on commas/semicolons/dashes first, then word-pack strictly
        parts = [p.strip() for p in re.split(r"(?<=[,;:])\s+|\s+—\s+", sent) if p.strip()]
        buf = ""
        for p in parts:
            candidate = f"{buf} {p}".strip() if buf else p
            if _fits_two_lines(candidate):
                buf = candidate
                continue
            if buf:
                chunks.append(buf)
                buf = ""
            if _fits_two_lines(p):
                buf = p
                continue
            cur_words: list[str] = []
            for w in p.split():
                cand_w = " ".join([*cur_words, w])
                if cur_words and not _fits_two_lines(cand_w):
                    chunks.append(" ".join(cur_words))
                    cur_words = [w]
                else:
                    cur_words.append(w)
            if cur_words:
                buf = " ".join(cur_words)
        if buf:
            chunks.append(buf)
    return chunks


def build_caption_cues(sb: Storyboard, segments: Sequence[AudioSegment]) -> list[CaptionCue]:
    """Generate monotonic, non-overlapping 2-line caption cues timed to real audio durations."""
    durations = (
        [max(0.5, float(seg.duration_sec)) for seg in segments]
        if len(segments) == len(sb.scenes)
        else [max(0.5, float(s.estimated_duration_sec())) for s in sb.scenes]
    )
    cues: list[CaptionCue] = []
    cursor = 0.0
    idx = 1
    for scene, dur in zip(sb.scenes, durations):
        chunks = _chunk_text_for_cues(scene.narration)
        if not chunks:
            cursor += dur
            continue
        weights = [max(1, len(ch)) for ch in chunks]
        total_w = float(sum(weights))
        scene_end = cursor + dur
        seg_start = cursor
        for ci, (ch, w) in enumerate(zip(chunks, weights)):
            if ci == len(chunks) - 1:
                seg_end = max(seg_start + 0.35, scene_end - 0.06)
            else:
                span = dur * (w / total_w)
                seg_end = min(scene_end - 0.06, seg_start + max(0.8, span))
            cues.append(
                CaptionCue(
                    index=idx,
                    start_sec=round(seg_start, 3),
                    end_sec=round(max(seg_start + 0.35, seg_end), 3),
                    lines=_wrap_two_lines(ch),
                )
            )
            idx += 1
            seg_start = min(scene_end, seg_end + 0.04)
        cursor = scene_end
    return cues


def render_srt_cues(sb: Storyboard, segments: Sequence[AudioSegment]) -> str:
    cues = build_caption_cues(sb, segments)
    return "\n".join(
        f"{c.index}\n{fmt_srt_ts(c.start_sec)} --> {fmt_srt_ts(c.end_sec)}\n{c.text}\n"
        for c in cues
    )


def render_vtt_cues(sb: Storyboard, segments: Sequence[AudioSegment]) -> str:
    cues = build_caption_cues(sb, segments)
    header = "WEBVTT\n\n"
    body = "\n".join(
        f"{fmt_vtt_ts(c.start_sec)} --> {fmt_vtt_ts(c.end_sec)}\n{c.text}\n"
        for c in cues
    )
    return header + body


def render_transcript(sb: Storyboard, segments: Sequence[AudioSegment]) -> str:
    durations = (
        [max(0.5, float(seg.duration_sec)) for seg in segments]
        if len(segments) == len(sb.scenes)
        else [max(0.5, float(s.estimated_duration_sec())) for s in sb.scenes]
    )
    lines = [f"{sb.title}", "=" * len(sb.title), ""]
    t = 0.0
    for scene, dur in zip(sb.scenes, durations):
        lines.append(f"[{fmt_mmss(t)}] {scene.title}")
        lines.append(scene.narration.strip())
        lines.append("")
        t += dur
    return "\n".join(lines).rstrip() + "\n"
