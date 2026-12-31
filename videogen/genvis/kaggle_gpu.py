"""Kaggle notebook GPUs (free, ~30 GPU-hours/week) as a *batch* image / motion generator, driven by the official
`kaggle` CLI: push a script kernel, poll until it finishes, download its output files.

Kaggle jobs have minutes of queue + model-load latency, so work is submitted as one batch per video, never per image.
Needs a phone-verified Kaggle account (internet access in kernels) and KAGGLE_USERNAME + KAGGLE_KEY
(or KAGGLE_API_TOKEN)."""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import ProviderExhausted, usage

log = logging.getLogger("videogen.genvis.kaggle")
NAME = "kaggle"
SLUG = "videogen-gen"

KERNEL_TEMPLATE = r'''
import base64, io, json, os, subprocess, sys, time, traceback
P = json.loads(base64.b64decode("__PAYLOAD_B64__"))
OUT = "/kaggle/working"
status = {"mode": P["mode"], "ok": [], "failed": {}}
def save():
    with open(os.path.join(OUT, "status.json"), "w", encoding="utf-8") as _f:
        json.dump(status, _f)
import socket
socket.setdefaulttimeout(8)
try:
    socket.gethostbyname("huggingface.co")
except Exception:
    status["fatal"] = "no_internet: kernels only get internet on phone-verified Kaggle accounts"
    save()
    sys.exit(0)
subprocess.call([sys.executable, "-m", "pip", "install", "-q", "-U", "diffusers", "transformers", "accelerate",
                 "sentencepiece", "imageio", "imageio-ffmpeg", "safetensors", "ftfy"])
import torch
from PIL import Image
t0 = time.time()
try:
    if P["mode"] == "images":
        from diffusers import StableDiffusionXLPipeline, UNet2DConditionModel, EulerDiscreteScheduler
        from huggingface_hub import hf_hub_download
        from safetensors.torch import load_file
        base = "stabilityai/stable-diffusion-xl-base-1.0"
        unet = UNet2DConditionModel.from_config(base, subfolder="unet").to("cuda", torch.float16)
        unet.load_state_dict(load_file(hf_hub_download("ByteDance/SDXL-Lightning", "sdxl_lightning_4step_unet.safetensors"), device="cuda"))
        pipe = StableDiffusionXLPipeline.from_pretrained(base, unet=unet, torch_dtype=torch.float16, variant="fp16").to("cuda")
        pipe.scheduler = EulerDiscreteScheduler.from_config(pipe.scheduler.config, timestep_spacing="trailing")
        for it in P["items"]:
            try:
                kw = {"num_inference_steps": 4, "guidance_scale": 0, "width": it["w"], "height": it["h"]}
                if it.get("seed") is not None:
                    kw["generator"] = torch.Generator("cuda").manual_seed(int(it["seed"]))
                img = pipe(it["prompt"], **kw).images[0]
                img.save(os.path.join(OUT, it["id"] + ".png")); status["ok"].append(it["id"])
            except Exception as e:
                status["failed"][it["id"]] = repr(e)[:300]
            save()
    else:
        # Lightricks LTX-Video 2B image-to-video (fits Kaggle T4 16GB VRAM cleanly with model CPU offload and VAE tiling).
        from diffusers import LTXImageToVideoPipeline
        from diffusers.utils import export_to_video
        mid = "Lightricks/LTX-Video"
        pipe = LTXImageToVideoPipeline.from_pretrained(mid, torch_dtype=torch.bfloat16)
        pipe.enable_model_cpu_offload()
        pipe.vae.enable_tiling()
        neg = "worst quality, inconsistent motion, blurry, distorted, extra limbs, text, watermark"
        for it in P["items"]:
            try:
                w, h = it["w"] - (it["w"] % 32), it["h"] - (it["h"] % 32)
                img = Image.open(io.BytesIO(base64.b64decode(it["image_b64"]))).convert("RGB").resize((w, h))
                kw = {"image": img, "prompt": it["prompt"], "negative_prompt": neg, "height": h, "width": w,
                      "num_frames": P.get("frames", 49), "guidance_scale": 3.0, "num_inference_steps": P.get("steps", 20)}
                if it.get("seed") is not None:
                    kw["generator"] = torch.Generator("cpu").manual_seed(int(it["seed"]))
                frames = pipe(**kw).frames[0]
                export_to_video(frames, os.path.join(OUT, it["id"] + ".mp4"), fps=24); status["ok"].append(it["id"])
            except Exception as e:
                status["failed"][it["id"]] = repr(e)[:300]; traceback.print_exc()
            save()
except Exception as e:
    status["fatal"] = repr(e)[:500]; traceback.print_exc()
status["seconds"] = int(time.time() - t0)
save()
'''


def configured() -> bool:
    has_cred = bool(os.getenv("KAGGLE_API_TOKEN") or (os.getenv("KAGGLE_USERNAME") and os.getenv("KAGGLE_KEY")))
    return has_cred and bool(shutil.which("kaggle")) and os.getenv("KAGGLE_ENABLED", "true").lower() in ("1", "true", "yes")


def weekly_budget_hours() -> float:
    return float(os.getenv("KAGGLE_WEEKLY_HOURS", "25"))


_QUOTA_CACHE: dict = {"at": 0.0, "hours": None}
_GPU_ROW = re.compile(r"^\s*GPU\s+([\d.]+)h\s+([\d.]+)h\s+([\d.]+)h", re.M)


def quota_remaining_hours() -> float | None:
    """GPU hours Kaggle says are left this week (`kaggle quota`), cached for 5 minutes. None if unavailable."""
    if time.time() - _QUOTA_CACHE["at"] < 300:
        return _QUOTA_CACHE["hours"]
    hours = None
    try:
        m = _GPU_ROW.search(_kaggle("quota", check=False, timeout=60))
        hours = float(m.group(2)) if m else None
    except Exception as e:
        log.debug("kaggle quota unavailable: %s", e)
    _QUOTA_CACHE.update(at=time.time(), hours=hours)
    return hours


def remaining_hours() -> float:
    """Usable GPU hours: Kaggle's own remaining quota minus a reserve, else our local weekly estimate."""
    if not configured() or usage.is_exhausted(NAME, "week") or usage.is_exhausted(NAME, "day"):
        return 0.0
    local = max(weekly_budget_hours() - usage.get(NAME, "week"), 0.0)
    official = quota_remaining_hours()
    if official is None:
        return local
    return min(local, max(official - float(os.getenv("KAGGLE_RESERVE_HOURS", "2")), 0.0))


def _username() -> str:
    if os.getenv("KAGGLE_USERNAME"):
        return os.environ["KAGGLE_USERNAME"]
    out = _kaggle("config", "view")           # token auth: the CLI prints the username
    for line in out.splitlines():
        if "username" in line.lower():
            return line.split(":")[-1].strip()
    raise RuntimeError("cannot determine Kaggle username; set KAGGLE_USERNAME")


def _kaggle(*args: str, check: bool = True, timeout: int = 600) -> str:
    """Run the kaggle CLI, returning combined stdout/stderr. Seam for tests."""
    proc = subprocess.run(["kaggle", *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, env=os.environ.copy())
    out = (proc.stdout or "") + (proc.stderr or "")
    if check and proc.returncode != 0:
        raise RuntimeError(f"kaggle {' '.join(args[:2])} failed ({proc.returncode}): {out[-400:]}")
    return out


def _small_jpeg_b64(path: Path, w: int, h: int) -> str:
    """The image travels inside the pushed script, and Kaggle rejects large scripts (HTTP 400): send it at the model's
    input size as a JPEG (tens of KB)."""
    import io

    from PIL import Image

    img = Image.open(path).convert("RGB")
    scale = max(w / img.width, h / img.height)
    img = img.resize((max(w, round(img.width * scale)), max(h, round(img.height * scale))))
    left, top = (img.width - w) // 2, (img.height - h) // 2
    buf = io.BytesIO()
    img.crop((left, top, left + w, top + h)).save(buf, "JPEG", quality=88)
    return base64.b64encode(buf.getvalue()).decode()


def build_script(payload: dict) -> str:
    return KERNEL_TEMPLATE.replace("__PAYLOAD_B64__", base64.b64encode(json.dumps(payload).encode()).decode())


def _status_word(text: str) -> str:
    t = text.lower()
    if "complete" in t:
        return "done"
    if "error" in t or "cancel" in t or "fail" in t or "unauthorized" in t or "forbidden" in t:
        return "failed"
    return "waiting"


def run_batch(payload: dict, out_dir: Path, timeout_min: float, poll_s: float = 30.0) -> dict:
    """Push the kernel, wait for it, download outputs into out_dir. Returns the kernel's status.json (or {})."""
    if not configured():
        raise ProviderExhausted(NAME, "not configured (need kaggle CLI + KAGGLE_USERNAME/KAGGLE_KEY)")
    if usage.is_exhausted(NAME, "day"):
        raise ProviderExhausted(NAME, "disabled for today after a failed run (see log)")
    if remaining_hours() <= 0:
        raise ProviderExhausted(NAME, f"weekly GPU budget used ({usage.get(NAME, 'week'):.1f}/{weekly_budget_hours():.0f} h)")
    user = _username()
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as kdir:
        (Path(kdir) / "run.py").write_text(build_script(payload), encoding="utf-8")
        (Path(kdir) / "kernel-metadata.json").write_text(json.dumps({
            "id": f"{user}/{SLUG}", "title": SLUG, "code_file": "run.py", "language": "python", "kernel_type": "script",
            "is_private": "true", "enable_gpu": "true", "enable_internet": "true", "dataset_sources": [],
            "competition_sources": [], "kernel_sources": [], "model_sources": []}))
        push = _kaggle("kernels", "push", "-p", kdir, "--accelerator", "NvidiaTeslaT4", "--timeout",
                       str(int(timeout_min * 60)), check=False)
    if "quota" in push.lower() or "limit" in push.lower() or "too many" in push.lower():
        usage.mark_exhausted(NAME, "week")
        raise ProviderExhausted(NAME, push.strip()[-200:])
    if ("error" in push.lower() or "unauthorized" in push.lower() or "forbidden" in push.lower()) and "successfully" not in push.lower():
        raise RuntimeError(f"kaggle push failed: {push.strip()[-300:]}")
    started = time.time()
    state = "waiting"
    while time.time() - started < timeout_min * 60:
        time.sleep(poll_s)
        state = _status_word(_kaggle("kernels", "status", f"{user}/{SLUG}", check=False))
        if state != "waiting":
            break
    elapsed_h = (time.time() - started) / 3600
    if state == "waiting":
        usage.add(NAME, "week", elapsed_h)
        raise RuntimeError(f"kaggle kernel did not finish within {timeout_min:.0f} min (it may still be running)")
    _kaggle("kernels", "output", f"{user}/{SLUG}", "-p", str(out_dir), check=False)
    status_file = out_dir / "status.json"
    result = json.loads(status_file.read_text()) if status_file.exists() else {}
    # queue time does not consume GPU quota: charge the script's own runtime when the kernel reports it
    usage.add(NAME, "week", min(elapsed_h, float(result["seconds"]) / 3600 + 0.02) if result.get("seconds") else elapsed_h)
    if result.get("fatal") and not result.get("ok"):
        if "no_internet" in result["fatal"]:
            usage.mark_exhausted(NAME, "day")
            raise ProviderExhausted(NAME, f"{result['fatal']} (Kaggle: Settings -> Phone verification)")
        raise RuntimeError(f"kaggle kernel failed: {result['fatal']}")
    if state == "failed" and not result.get("ok"):
        raise RuntimeError(f"kaggle kernel failed: {result.get('fatal') or 'see kernel log'}")
    return result


def images(items: list[dict], out_dir: Path, timeout_min: float | None = None) -> dict[str, Path]:
    """items: [{'id', 'prompt', 'w', 'h'}] -> {id: png path} for the ones that were produced (SDXL-Lightning 4-step)."""
    timeout_min = timeout_min or float(os.getenv("KAGGLE_IMAGE_TIMEOUT_MIN", "30"))
    run_batch({"mode": "images", "items": items}, out_dir, timeout_min)
    return {i["id"]: out_dir / f"{i['id']}.png" for i in items if (out_dir / f"{i['id']}.png").exists()}


def animate(items: list[dict], out_dir: Path, timeout_min: float | None = None) -> dict[str, Path]:
    """items: [{'id', 'prompt', 'image': Path, 'w', 'h'}] -> {id: mp4 path}. Wan 2.2 TI2V-5B image-to-video, a few
    short hero clips per video (experimental, slow on free GPUs)."""
    timeout_min = timeout_min or float(os.getenv("KAGGLE_MOTION_TIMEOUT_MIN", "75"))
    payload = {"mode": "motion", "frames": int(os.getenv("KAGGLE_MOTION_FRAMES", "49")),
               "steps": int(os.getenv("KAGGLE_MOTION_STEPS", "25")),
               "items": [{"id": i["id"], "prompt": i["prompt"], "w": i["w"], "h": i["h"],
                          "image_b64": _small_jpeg_b64(Path(i["image"]), i["w"], i["h"])} for i in items]}
    run_batch(payload, out_dir, timeout_min)
    return {i["id"]: out_dir / f"{i['id']}.mp4" for i in items if (out_dir / f"{i['id']}.mp4").exists()}
