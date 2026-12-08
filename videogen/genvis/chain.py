"""Provider chain with failover in both directions: Cloudflare (sync, per image) <-> Kaggle (batch, minutes of latency)."""
from __future__ import annotations

import itertools
import logging
import os
from pathlib import Path

from .. import imgcheck
from . import ProviderExhausted, cloudflare, hf_video, kaggle_gpu, nereo, pollinations, usage

log = logging.getLogger("videogen.genvis.chain")


def order() -> list[str]:
    names = [n.strip().lower() for n in os.getenv("GENVIS_ORDER", "cloudflare,pollinations,nereo,kaggle").split(",") if n.strip()]
    return [n for n in names if n in ("cloudflare", "pollinations", "nereo", "kaggle")]


def configured() -> list[str]:
    ok = {"cloudflare": cloudflare.configured(), "pollinations": pollinations.configured(),
          "nereo": nereo.configured(), "kaggle": kaggle_gpu.configured()}
    return [n for n in order() if ok.get(n, False)]


def sync_images_available(width: int, height: int) -> int:
    """How many more images synchronous providers can serve today (used for budget-aware Shorts planning)."""
    cf = cloudflare.affordable(10_000, width, height) if cloudflare.configured() else 0
    ne = (max(0, int((nereo.budget_usd() - nereo.spent_today()) / nereo.PRICE_PER_IMAGE))
          if nereo.configured() and not usage.is_exhausted(nereo.NAME, "day") else 0)
    return cf + ne


def has_quota() -> bool:
    """True if at least one image provider in order() has quota remaining today."""
    for name in order():
        if name == "cloudflare":
            if cloudflare.configured() and cloudflare.remaining() > 0:
                return True
        elif name == "pollinations":
            if pollinations.configured() and not usage.is_exhausted(name, "day"):
                return True
        elif name == "nereo":
            if nereo.configured() and not usage.is_exhausted(name, "day") and nereo.spent_today() < nereo.budget_usd():
                return True
        elif name == "kaggle":
            if kaggle_gpu.configured() and not usage.is_exhausted(name, "day") and not usage.is_exhausted(name, "week"):
                return True
    return False


def images(prompts: list[str], width: int, height: int, out_dir: Path) -> list[Path | None]:
    """Generate one image per prompt, trying providers in GENVIS_ORDER and handing whatever is left to the next one.
    Entries are None where every provider failed or was exhausted (caller falls back to stock footage)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[Path | None] = [None] * len(prompts)
    for name in order():
        todo = [i for i, r in enumerate(results) if r is None]
        if not todo:
            break
        try:
            if name == "cloudflare":
                for w, h in ((width, height), _smaller(width, height)):    # budget gone at full size: finish at 2/3 size
                    for i in [i for i in todo if results[i] is None]:
                        try:
                            path = out_dir / f"img_{i:03d}.png"
                            path.write_bytes(cloudflare.generate(prompts[i], w, h))
                            results[i] = path
                        except ProviderExhausted:
                            break
                        except Exception as e:     # one bad image must not sink the batch
                            log.warning("cloudflare image %d failed: %s", i, e)
                    if all(results[i] for i in todo):
                        break
                if any(results[i] is None for i in todo):
                    log.info("cloudflare could not finish the batch (budget); trying next provider")
            elif name == "pollinations":
                for i in todo:
                    try:
                        path = out_dir / f"img_{i:03d}.png"
                        path.write_bytes(pollinations.generate(prompts[i], width, height))
                        results[i] = path
                    except ProviderExhausted:
                        raise
                    except Exception as e:
                        log.warning("pollinations image %d failed: %s", i, e)
            elif name == "nereo":
                for i in todo:
                    try:
                        path = out_dir / f"img_{i:03d}.png"
                        path.write_bytes(nereo.generate(prompts[i], width, height))
                        results[i] = path
                    except ProviderExhausted:
                        raise
                    except Exception as e:
                        log.warning("nereo image %d failed: %s", i, e)
            else:
                items = [{"id": f"img_{i:03d}", "prompt": prompts[i], "w": _snap(width), "h": _snap(height)} for i in todo]
                got = kaggle_gpu.images(items, out_dir / "kaggle")
                for i in todo:
                    if f"img_{i:03d}" in got:
                        results[i] = got[f"img_{i:03d}"]
        except ProviderExhausted as e:
            log.info("%s unavailable (%s); trying next provider", name, e.reason or e)
        except Exception as e:
            log.warning("%s failed (%s); trying next provider", name, e)
    done = sum(r is not None for r in results)
    log.info("generated %d/%d images (order: %s)", done, len(prompts), ",".join(order()))
    return results


def verified_images(prompts: list[str], narrations: list[str], width: int, height: int, out_dir: Path) -> list[Path | None]:
    """images() plus a vision check of every picture against its narration; weak ones are regenerated once with the
    reviewer's fix and the ones that stay wrong become None (callers then reuse a good neighbour or stock footage)."""
    first = images(prompts, width, height, out_dir)
    attempt = itertools.count(1)

    def regenerate(idx: list[int], new_prompts: list[str]) -> list[Path | None]:
        return images(new_prompts, width, height, out_dir / f"retry{next(attempt)}")
    return imgcheck.refine(first, narrations, prompts, regenerate)


def animate(items: list[dict], out_dir: Path) -> dict[str, Path]:
    """Hero motion clips via Hugging Face ZeroGPU (LTX-Video distilled) or Kaggle (LTX-Video 2B).
    Returns {} when unavailable so the caller keeps the still with dynamic Ken Burns motion."""
    if not items or os.getenv("GENVIS_MOTION", "true").lower() not in ("1", "true", "yes"):
        return {}
    out: dict[str, Path] = {}
    remaining = list(items)

    # 1. Try Hugging Face ZeroGPU (fastest, ~20s per clip)
    if hf_video.configured():
        try:
            got = hf_video.animate(remaining, out_dir / "hf")
            out.update(got)
            remaining = [it for it in remaining if it["id"] not in out]
        except ProviderExhausted as e:
            log.info("HF ZeroGPU video quota reached (%s); trying Kaggle", e.reason or e)
        except Exception as e:
            log.warning("HF ZeroGPU video failed (%s); trying Kaggle", e)

    # 2. Try Kaggle GPU runner
    if remaining and kaggle_gpu.configured():
        try:
            got = kaggle_gpu.animate(remaining, out_dir / "kaggle")
            out.update(got)
        except ProviderExhausted as e:
            log.info("Kaggle motion clips skipped: %s", e.reason or e)
        except Exception as e:
            log.warning("Kaggle motion clips failed (%s); using Ken Burns stills", e)

    return out


def _smaller(w: int, h: int) -> tuple[int, int]:
    """Two thirds of the size, snapped to multiples of 64 (about a third of the neurons for a portrait image)."""
    return max(256, (w * 2 // 3) // 64 * 64), max(256, (h * 2 // 3) // 64 * 64)


def _snap(v: int) -> int:
    return max(512, (v // 64) * 64)
