"""Safe local/Docker Java snippet runner to capture verified stdout/stderr before rendering."""
from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

SENSITIVE_PREFIXES = (
    "YOUTUBE_",
    "IG_",
    "TEACHABLE_",
    "THINKIFIC_",
    "GUMROAD_",
    "VIMEO_",
    "MOODLE_",
    "UDEMY_",
    "CLOUDFLARE_",
    "KAGGLE_",
    "ELEVENLABS_",
    "GOOGLE_API_KEY",
    "GROQ_API_KEY",
    "OPENAI_API_KEY",
)


@dataclass(frozen=True)
class RunResult:
    command: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str
    jdk_image: str = ""

    @property
    def ok(self) -> bool:
        return self.returncode == 0


def sanitized_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Strip publishing/AI secrets before executing any sample Java code subprocess."""
    src = dict(os.environ if base is None else base)
    return {
        k: v
        for k, v in src.items()
        if not any(k == p or k.startswith(p) for p in SENSITIVE_PREFIXES)
    }


def build_java_command(
    source_file: Path,
    *,
    jdk: str = "25",
    preview: bool = False,
    add_modules: tuple[str, ...] = (),
    use_docker: bool | None = None,
) -> tuple[list[str], str]:
    """Return command list and JDK descriptor for running a single-file or demo Java source."""
    java_flags: list[str] = []
    if preview:
        java_flags.append("--enable-preview")
    if add_modules:
        java_flags.extend(["--add-modules", ",".join(add_modules)])

    if use_docker is None:
        use_docker = bool(shutil.which("docker")) and not bool(os.getenv("COURSE_JAVA_LOCAL"))

    if use_docker:
        image = f"eclipse-temurin:{jdk}-jdk"
        resolved = source_file.resolve()
        cmd = [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "-v",
            f"{resolved.parent}:/work:ro",
            "-w",
            "/work",
            image,
            "java",
            *java_flags,
            resolved.name,
        ]
        return cmd, image

    cmd = ["java", *java_flags, str(source_file)]
    return cmd, f"local-jdk-{jdk}"


def run_java_file(
    source_file: Path,
    *,
    jdk: str = "25",
    preview: bool = False,
    add_modules: tuple[str, ...] = (),
    use_docker: bool | None = None,
    timeout_sec: int = 30,
) -> RunResult:
    """Execute a Java snippet and capture verified stdout/stderr without leaking secrets."""
    cmd, label = build_java_command(
        source_file,
        jdk=jdk,
        preview=preview,
        add_modules=add_modules,
        use_docker=use_docker,
    )
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        env=sanitized_env(),
        check=False,
    )
    return RunResult(
        command=tuple(cmd),
        returncode=proc.returncode,
        stdout=proc.stdout,
        stderr=proc.stderr,
        jdk_image=label,
    )
