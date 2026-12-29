"""Drive OpenReels (research -> script -> TTS -> visuals -> render) and produce final.mp4."""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from . import archetypes, characters, postprocess, safety, status, videocheck
from . import factcheck
from .genvis import ProviderExhausted, chain, gateway
from .metadata import chat, extract_json
from .secure import child_env, safe_arg
from .topics import Job

log = logging.getLogger("videogen.generate")

STOCK_TYPES = ("stock_video", "stock_image")
STOCK_ONLY_DIRECTION = (
    "VISUAL CONSTRAINT: use ONLY stock_video, stock_image and text_card scenes. "
    "Never use ai_image or ai_video. Write stock-search-friendly visual prompts: 2-4 words naming concrete "
    "real-world things that exist in stock libraries (landscapes, water, fire, sky, architecture, objects, hands, "
    "animals). Never describe people or characters in a visual prompt."
)


@dataclass
class Result:
    video: Path
    score: dict
    run_dir: Path


HOOK_RULES = (
    "Viewers decide in about one second. Scene 1 must open on the surprising result, the problem, or the "
    "bold claim itself: no greeting, no intro, no title card, no 'did you know'. Keep the first sentence under "
    "10 words and start speaking immediately. Plant a second curiosity beat by about 7 seconds. "
    "Keep a visual change at least every 3 seconds."
)
CTA_RULES = {
    "send": "The FINAL scene must be a send-prompt that makes people share it privately, such as 'Send this to "
            "someone who still believes X.' (shares/sends are Instagram's strongest signal for reaching new people). "
            "Do NOT use 'drop your answer below' or 'follow for more'.",
    "comment": "The FINAL scene must be a specific, easy-to-answer question that invites a one-word comment.",
    "follow": "The FINAL scene must tease the next video in the series and invite a follow.",
    "none": "The FINAL scene must end on a strong closing line that loops back to the opening hook. No call-to-action.",
}


def build_direction(job: Job) -> str:
    parts = [f"# Creative Brief: {job.topic}", f"Category: {job.category}"]
    parts += ["", "## Hook", HOOK_RULES, "", "## Ending", CTA_RULES[job.cta]]
    arch = archetypes.EPIC_ARCHETYPES.get(job.archetype or "") or archetypes.detect_archetype(job.topic, job.context)
    parts += ["", archetypes.prompt_guidance(arch, job.language)]
    if job.direction:
        parts += ["", "## Direction", job.direction]
    if job.context:
        parts += [
            "",
            "## Source context supplied by the channel owner",
            "Treat this as the starting point and angle. Verify and extend it with web research; "
            "do not state anything the research contradicts.",
            "",
            job.context,
        ]
    if job.visuals == "stock":
        parts += ["", "## Visuals", STOCK_ONLY_DIRECTION]
    elif job.visuals in ("ai", "mixed") and job.image_style:
        parts += ["", "## Visuals",
                  "Prefer ai_image scenes: write each visual_prompt as one vivid illustration of the narration "
                  f"(setting, subject, action, light). House art style: {job.image_style}."]
        cast = characters.cast_guide(f"{job.topic} {job.context}")
        if cast:
            parts += ["", cast]
    return "\n".join(parts) + "\n"


GOLDEN_ALT = {"ai_image": "text_card", "stock_video": "stock_image", "stock_image": "stock_video"}


def sanitize_score(score: dict, visuals: str, ai_budget: int | None = None, stock_ok: bool = False) -> dict:
    """Force scene visual types to match the category's `visuals` mode and what can actually be produced, keeping
    OpenReels' golden rule (never 3 consecutive scenes of the same visual_type).

    stock: stock footage only.  ai: generated art wherever possible.  mixed: keep the director's mix (ai_video becomes
    ai_image).  `ai_budget` caps the number of generated images (free-tier budget); the excess becomes stock footage,
    and 0 means no generator is available so the video is built from stock only. `stock_ok` says stock footage is
    available, so the golden-rule break in a run of illustrations is a stock clip instead of a text card."""
    scenes = score["scenes"]
    if visuals != "stock" and ai_budget == 0:
        visuals = "stock"
    for sc in scenes:
        if sc.get("script_line"):
            sc["script_line"] = videocheck.strip_prompt_directions(sc["script_line"])
        t = sc["visual_type"]
        if visuals == "stock" and t in ("ai_image", "ai_video"):
            sc["visual_type"] = "stock_video"
        elif visuals == "ai" and t in (*STOCK_TYPES, "ai_video"):
            sc["visual_type"] = "ai_image"
        elif visuals == "mixed" and t == "ai_video":
            sc["visual_type"] = "ai_image"
    if visuals == "ai":
        # text cards are for the hook and the closing call-to-action only; illustrate everything in between
        cards = [i for i, sc in enumerate(scenes) if sc["visual_type"] == "text_card"]
        for i in cards:
            if 0 < i < len(scenes) - 1:
                scenes[i]["visual_type"] = "ai_image"
    if ai_budget is not None and visuals != "stock":
        ai_idx = [i for i, sc in enumerate(scenes) if sc["visual_type"] == "ai_image"]
        for i in ai_idx[ai_budget:]:
            scenes[i]["visual_type"] = "stock_video"
    alt = {**GOLDEN_ALT, **({"ai_image": "stock_video"} if stock_ok and visuals != "stock" else {})}
    for i in range(2, len(scenes)):
        t = scenes[i]["visual_type"]
        if scenes[i - 1]["visual_type"] == t == scenes[i - 2]["visual_type"] and t in alt:
            scenes[i]["visual_type"] = alt[t]
    return score


def vet_score(score: dict, job: Job) -> dict:
    """Safety-review the narration and image ideas before any voice or image is produced (raises ContentBlocked)."""
    scenes = score["scenes"]
    n = len(scenes)
    out = safety.vet([sc["script_line"] for sc in scenes] + [sc.get("visual_prompt", "") for sc in scenes],
                     job.topic, job.language, "script")
    for sc, line, prompt in zip(scenes, out[:n], out[n:]):
        sc["script_line"] = line
        if sc.get("visual_prompt"):
            sc["visual_prompt"] = prompt
    return score


def ai_scene_budget(job: Job) -> int:
    """How many generated images this Short can afford right now (Cloudflare is the only synchronous provider that
    OpenReels' one-image-at-a-time requests can use)."""
    if job.visuals == "stock":
        return 0
    return min(chain.sync_images_available(*gateway.fit_size("1024x1536")), 12)


LITE = "gemini-flash-lite-latest"


FULL = "gemini-2.5-flash"


def primary_model() -> str | None:
    """Gemini free tier: the light model has ~500 requests/day, the full Flash only ~20, so Lite goes first."""
    return os.getenv("LLM_MODEL") or (LITE if os.getenv("LLM_PROVIDER", "gemini") == "gemini" else None)


def fallback_model() -> str | None:
    """Second attempt for a failed run. Disabled with LLM_FALLBACK_MODEL=none."""
    if os.getenv("LLM_PROVIDER", "gemini") != "gemini":
        return None
    val = os.getenv("LLM_FALLBACK_MODEL", FULL if primary_model() == LITE else LITE)
    return None if val.lower() in ("", "none") else val


QUERY_PROMPT = """You choose stock-footage search queries (Pexels/Pixabay) for a short narrated video.
For each scene give ONE query of 2-4 words that a stock library surely contains and that matches the meaning or mood of the narration.
Rules: concrete, filmable things only (landscapes, forests, rivers, fire and flames, sky, mountains, temples and ancient architecture,
animals, objects, close-ups of hands, silhouettes, weather). Never describe people (no age, ethnicity, titles like king or prince,
no character names) because stock libraries return unrelated modern portraits. No words like vertical, composition, cinematic.
Vary the queries between scenes. Reply with JSON only: {{"queries": [{{"i": 0, "query": "..."}}]}}
Topic: {topic}
Scenes:
{scenes}"""
_BOILERPLATE = re.compile(r",?\s*(vertical|portrait)\s*(video|composition|shot)?\b", re.I)


def refine_stock_queries(score: dict, topic: str) -> dict:
    """Replace long descriptive visual prompts of stock scenes with short searchable queries (1 light-model call).
    On any failure the original prompts are kept (with boilerplate such as 'vertical video' removed)."""
    idx = [i for i, sc in enumerate(score["scenes"]) if sc["visual_type"] in STOCK_TYPES]
    for i in idx:
        score["scenes"][i]["visual_prompt"] = _BOILERPLATE.sub("", score["scenes"][i]["visual_prompt"]).strip()
    if not idx:
        return score
    try:
        scenes = "\n".join(f'{i}: narration="{score["scenes"][i]["script_line"]}" idea="{score["scenes"][i]["visual_prompt"]}"' for i in idx)
        data = extract_json(chat(QUERY_PROMPT.format(topic=topic, scenes=scenes), temperature=0.4, light=True))
        items = data.get("queries", []) if isinstance(data, dict) else data
        for item in items:
            i, q = int(item["i"]), re.sub(r"\s+", " ", str(item["query"])).strip()[:60]
            if i in idx and 1 <= len(q.split()) <= 6:
                score["scenes"][i]["visual_prompt"] = q
    except Exception as e:
        log.warning("stock query refinement failed (%s); keeping original prompts", e)
    return score


def ground_score(score: dict, job: Job) -> dict:
    """Fact-check the narration against the topic's context and fix unsupported claims (text_card scenes included)."""
    sources = "\n".join(x for x in (job.context, job.direction) if x)
    fixes = factcheck.check([sc["script_line"] for sc in score["scenes"]], sources, job.topic)
    for i, text in fixes.items():
        score["scenes"][i]["script_line"] = text
    return score


def _cli_args(job: Job, out_dir: Path, model: str | None = None, image_provider: str | None = None) -> list[str]:
    provider = os.getenv("LLM_PROVIDER", "gemini")
    args = [
        "--provider", provider,
        "--tts-provider", os.getenv("TTS_PROVIDER", "kokoro"),
        "--kokoro-voice", job.voice,
        "--platform", job.platform,
        "--image-provider", image_provider or os.getenv("IMAGE_PROVIDER", "gemini"),
        "--no-video",
        "-o", str(out_dir),
        "--yes",
    ]
    if model or primary_model():
        args += ["--llm-model", model or primary_model()]
    if os.getenv("LLM_BASE_URL"):
        args += ["--llm-base-url", os.environ["LLM_BASE_URL"]]
    if os.getenv("SEARCH_PROVIDER"):
        args += ["--search-provider", os.environ["SEARCH_PROVIDER"]]
    if job.archetype:
        args += ["--archetype", job.archetype]
    if job.pacing:
        args += ["--pacing", job.pacing]
    if not job.music:
        args.append("--no-music")
    verify = os.getenv("STOCK_VERIFY", "false").lower() in ("1", "true", "yes")
    args.append("--stock-verify" if verify else "--no-stock-verify")
    if verify and provider == "gemini":
        args += ["--verification-model", os.getenv("VERIFICATION_MODEL", LITE)]
    return args


def _run(cmd: list[str], env: dict[str, str], cwd: str) -> None:
    log.info("running: %s", " ".join(cmd))
    proc = subprocess.run(cmd, env=env, cwd=cwd)
    if proc.returncode != 0:
        raise RuntimeError(f"openreels exited with code {proc.returncode}")


def _find_run_dir(out_dir: Path) -> Path:
    runs = sorted((p for p in out_dir.iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime)
    if not runs:
        raise RuntimeError(f"OpenReels produced no run directory in {out_dir}")
    return runs[-1]


def generate_video(job: Job, work_root: Path) -> Result:
    if job.language != "en" or job.kind == "cartoon":   # OpenReels is English only, and cartoons use our own renderer
        from . import nativeshort

        return nativeshort.generate(job, work_root)
    try:
        return _generate(job, work_root, None)
    except (safety.ContentBlocked, ProviderExhausted):
        raise
    except Exception as e:
        fb = fallback_model()
        if not fb:
            raise
        log.warning("generation failed (%s); retrying once with fallback model %s", e, fb)
        return _generate(job, work_root, fb)


def _generate(job: Job, work_root: Path, model: str | None) -> Result:
    openreels = os.getenv("OPENREELS_DIR", "/opt/openreels")
    tsx = str(Path(openreels) / "node_modules" / "tsx" / "dist" / "cli.mjs")
    entry = str(Path(openreels) / "src" / "index.ts")
    base_dir = work_root / time.strftime("%Y%m%d-%H%M%S")
    out_dir, n = base_dir, 1
    while out_dir.exists():
        n += 1
        out_dir = base_dir.with_name(f"{base_dir.name}-{n}")
    out_dir.mkdir(parents=True)

    budget = ai_scene_budget(job)
    effective = job.visuals if (job.visuals == "stock" or budget > 0) else "stock"
    if effective != job.visuals:
        log.warning("visuals=%s but no image generator has budget today (Cloudflare); building this video from stock footage",
                    job.visuals)
        job = dataclasses.replace(job, visuals="stock")
    server = None
    env = child_env()
    image_provider = None
    if job.visuals in ("ai", "mixed"):
        server, url = gateway.start()
        env.update(OPENAI_BASE_URL=url, OPENAI_API_KEY="local")      # OpenReels' OpenAI image client -> our gateway
        image_provider = "openai"
    # OpenReels validates the image-provider key even when no AI image is ever requested.
    elif not env.get("GOOGLE_API_KEY"):
        env["GOOGLE_API_KEY"] = "unused-stock-mode"
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", delete=False, dir=out_dir) as f:
            f.write(build_direction(job))
            direction_path = f.name

        base = [os.getenv("NODE_BIN", "node"), tsx, entry]
        common = _cli_args(job, out_dir, model, image_provider)
        status.set_stage("script")
        _run(base + [safe_arg(job.topic), "--dry-run", "--direction", direction_path] + common, env, openreels)
        dry_dir = _find_run_dir(out_dir)
        score = sanitize_score(json.loads((dry_dir / "score.json").read_text(encoding="utf-8")), job.visuals,
                               budget if job.visuals != "stock" else None,
                               stock_ok=bool(os.getenv("PEXELS_API_KEY") or os.getenv("PIXABAY_API_KEY")))
        score = ground_score(score, job)
        score = refine_stock_queries(score, job.topic)
        score = vet_score(score, job)
        score_path = out_dir / "score.sanitized.json"
        score_path.write_text(json.dumps(score, indent=2), encoding="utf-8")
        status.set_stage("produce")
        _run(base + [safe_arg(job.topic), "--score", str(score_path)] + common, env, openreels)
    finally:
        if server:
            server.shutdown()

    run_dirs = [p for p in out_dir.iterdir() if p.is_dir() and (p / "final.mp4").exists()]
    if not run_dirs:
        raise RuntimeError("OpenReels finished but no final.mp4 was found")
    run_dir = max(run_dirs, key=lambda p: p.stat().st_mtime)
    score = json.loads((run_dir / "score.json").read_text(encoding="utf-8"))
    status.set_stage("postprocess")
    video, issues = postprocess.finalize(run_dir / "final.mp4", run_dir / "assets" / "voiceover.mp3")
    for issue in issues:
        log.warning("compliance: %s", issue)
    return Result(video=video, score=score, run_dir=run_dir)
