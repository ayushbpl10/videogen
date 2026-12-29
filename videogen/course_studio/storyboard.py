"""Structured lecture storyboard schema and pure-Python Java syntax highlighter."""
from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

VALID_SCENE_KINDS = (
    "title_hook",
    "diagram",
    "code_diff",
    "code_walkthrough",
    "terminal",
    "comparison",
    "reference",
    "quiz",
)

JAVA_KEYWORDS = frozenset({
    "abstract", "assert", "boolean", "break", "byte", "case", "catch", "char", "class",
    "const", "continue", "default", "do", "double", "else", "enum", "extends", "final",
    "finally", "float", "for", "goto", "if", "implements", "import", "instanceof", "int",
    "interface", "long", "module", "native", "new", "non-sealed", "open", "opens",
    "package", "permits", "private", "protected", "public", "record", "requires", "return",
    "sealed", "short", "static", "strictfp", "super", "switch", "synchronized", "this",
    "throw", "throws", "transient", "try", "uses", "var", "void", "volatile", "when",
    "while", "with", "yield", "true", "false", "null",
})

_TOKEN_RE = re.compile(
    r"(?P<comment>//[^\n]*|/\*[\s\S]*?\*/)"
    r"|(?P<string>\"\"\"[\s\S]*?\"\"\"|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*')"
    r"|(?P<annotation>@[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<number>\b\d[\d_]*(?:\.\d[\d_]*)?[lLfFdD]?\b)"
    r"|(?P<ident>\b[A-Za-z_][A-Za-z0-9_]*\b)"
)

TOKEN_COLORS = {
    "plain": "#e5e9f0",
    "comment": "#7f8c9f",
    "string": "#a3be8c",
    "annotation": "#ebcb8b",
    "number": "#b48ead",
    "keyword": "#81a1c1",
    "type": "#8fbcbb",
}


def tokenize_java_line(line: str) -> list[tuple[str, str]]:
    """Tokenize a single line of Java code into `(kind, text)` pairs for SVG/HTML rendering."""
    tokens: list[tuple[str, str]] = []
    pos = 0
    for m in _TOKEN_RE.finditer(line):
        if m.start() > pos:
            tokens.append(("plain", line[pos:m.start()]))
        kind = m.lastgroup or "plain"
        text = m.group(0)
        if kind == "ident":
            if text in JAVA_KEYWORDS:
                kind = "keyword"
            elif text[0].isupper():
                kind = "type"
            else:
                kind = "plain"
        tokens.append((kind, text))
        pos = m.end()
    if pos < len(line):
        tokens.append(("plain", line[pos:]))
    return tokens or [("plain", "")]


def highlight_java_html(code: str) -> str:
    """Return syntax-highlighted HTML spans safe for embedding inside `<pre><code>`."""
    out_lines: list[str] = []
    for line in code.splitlines():
        parts = [
            f'<span style="color:{TOKEN_COLORS[kind]}">{html.escape(tok)}</span>'
            for kind, tok in tokenize_java_line(line)
        ]
        out_lines.append("".join(parts))
    return "\n".join(out_lines)


@dataclass(frozen=True)
class Scene:
    id: str
    kind: str
    title: str
    narration: str
    subtitle: str = ""
    bullets: tuple[str, ...] = ()
    code_left: str = ""
    code_right: str = ""
    label_left: str = "Before (Java 8 / 17 / 21)"
    label_right: str = "After (Java 25 LTS)"
    code: str = ""
    highlight_lines: tuple[int, ...] = ()
    command: str = ""
    output: str = ""
    exit_code: int = 0
    callout: str = ""
    diagram_svg: str = ""
    diagram_steps: tuple[str, ...] = ()
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()
    references: tuple[dict[str, str], ...] = ()
    options: tuple[str, ...] = ()
    answer_index: int = -1
    explanation: str = ""
    duration_override_sec: float | None = None

    def estimated_duration_sec(self, wpm: float = 150.0) -> float:
        if self.duration_override_sec is not None:
            return max(2.0, float(self.duration_override_sec))
        words = max(1, len(self.narration.split()))
        return round(max(4.0, (words / wpm) * 60.0 + 1.0), 2)


@dataclass(frozen=True)
class Storyboard:
    lecture_id: str
    title: str
    subtitle: str
    jdk: str
    feature_stage: str
    jeps: tuple[str, ...]
    repo_path: str
    scenes: tuple[Scene, ...]
    extra_pronunciations: dict[str, str] = field(default_factory=dict)

    @property
    def total_estimated_sec(self) -> float:
        return round(sum(s.estimated_duration_sec() for s in self.scenes), 2)

    @property
    def stage_badge(self) -> str:
        if self.feature_stage == "preview":
            return f"PREVIEW · JDK {self.jdk} --enable-preview"
        if self.feature_stage == "incubator":
            return f"INCUBATOR · JDK {self.jdk} --add-modules"
        return f"STABLE · JDK {self.jdk} LTS" if self.jdk == "25" else f"STABLE · JDK {self.jdk}"


def load_storyboard(path: str | Path) -> Storyboard:
    raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    scenes_raw = raw.get("scenes")
    if not isinstance(scenes_raw, list) or not scenes_raw:
        raise ValueError("Storyboard must contain a non-empty 'scenes' list")

    scenes: list[Scene] = []
    seen: set[str] = set()
    for idx, sr in enumerate(scenes_raw, start=1):
        sid = str(sr.get("id") or f"scene-{idx:02d}")
        if sid in seen:
            raise ValueError(f"Duplicate scene id: {sid}")
        seen.add(sid)
        kind = str(sr.get("kind", "")).strip()
        if kind not in VALID_SCENE_KINDS:
            raise ValueError(f"Scene '{sid}': invalid kind '{kind}' (expected {VALID_SCENE_KINDS})")
        scenes.append(
            Scene(
                id=sid,
                kind=kind,
                title=str(sr.get("title", "")).strip(),
                narration=str(sr.get("narration", "")).strip(),
                subtitle=str(sr.get("subtitle", "")).strip(),
                bullets=tuple(str(b) for b in (sr.get("bullets") or [])),
                code_left=str(sr.get("code_left", "")),
                code_right=str(sr.get("code_right", "")),
                label_left=str(sr.get("label_left", "Before (Java 8 / 17 / 21)")),
                label_right=str(sr.get("label_right", "After (Java 25 LTS)")),
                code=str(sr.get("code", "")),
                highlight_lines=tuple(int(n) for n in (sr.get("highlight_lines") or [])),
                command=str(sr.get("command", "")),
                output=str(sr.get("output", "")),
                exit_code=int(sr.get("exit_code", 0)),
                callout=str(sr.get("callout", "")),
                diagram_svg=str(sr.get("diagram_svg", "")),
                diagram_steps=tuple(str(x) for x in (sr.get("diagram_steps") or [])),
                columns=tuple(str(c) for c in (sr.get("columns") or [])),
                rows=tuple(tuple(str(cell) for cell in row) for row in (sr.get("rows") or [])),
                references=tuple(dict(r) for r in (sr.get("references") or [])),
                options=tuple(str(o) for o in (sr.get("options") or [])),
                answer_index=int(sr.get("answer_index", -1)),
                explanation=str(sr.get("explanation", "")),
                duration_override_sec=sr.get("duration_override_sec"),
            )
        )

    return Storyboard(
        lecture_id=str(raw["lecture_id"]),
        title=str(raw["title"]),
        subtitle=str(raw.get("subtitle", "")),
        jdk=str(raw.get("jdk", "25")),
        feature_stage=str(raw.get("feature_stage", "stable")),
        jeps=tuple(str(j) for j in (raw.get("jeps") or [])),
        repo_path=str(raw.get("repo_path", "")),
        scenes=tuple(scenes),
        extra_pronunciations={str(k): str(v) for k, v in (raw.get("extra_pronunciations") or {}).items()},
    )
