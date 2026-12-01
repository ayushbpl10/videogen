"""Landscape stock video from Pexels / Pixabay (free keys). Picks unused clips, caches downloads."""
from __future__ import annotations

import hashlib
import logging
import os
import time
from pathlib import Path

import requests

log = logging.getLogger("videogen.longform.footage")


class Footage:
    def __init__(self, cache: Path):
        self.cache = cache
        cache.mkdir(parents=True, exist_ok=True)
        self.used: set[str] = set()
        self.queries: dict[str, list[tuple[str, str, float]]] = {}
        self.pexels = os.getenv("PEXELS_API_KEY")
        self.pixabay = os.getenv("PIXABAY_API_KEY")

    def _pexels(self, q: str) -> list[tuple[str, str, float]]:
        r = requests.get("https://api.pexels.com/videos/search", timeout=30,
                         headers={"Authorization": self.pexels},
                         params={"query": q, "orientation": "landscape", "size": "medium", "per_page": 15})
        r.raise_for_status()
        out = []
        for v in r.json().get("videos", []):
            files = [f for f in v["video_files"] if f.get("file_type") == "video/mp4" and 1280 <= f.get("width", 0) <= 1920]
            if files:
                best = max(files, key=lambda f: f["width"])
                out.append((f"pexels-{v['id']}", best["link"], float(v.get("duration", 0))))
        return out

    def _pixabay(self, q: str) -> list[tuple[str, str, float]]:
        r = requests.get("https://pixabay.com/api/videos/", timeout=30,
                         params={"key": self.pixabay, "q": q, "per_page": 15, "video_type": "film"})
        r.raise_for_status()
        out = []
        for h in r.json().get("hits", []):
            for size in ("large", "medium"):
                f = h["videos"].get(size)
                if f and f.get("url") and f.get("width", 0) >= 1280:
                    out.append((f"pixabay-{h['id']}", f["url"], float(h.get("duration", 0))))
                    break
        return out

    def _search(self, q: str) -> list[tuple[str, str, float]]:
        if q in self.queries:
            return self.queries[q]
        results: list[tuple[str, str, float]] = []
        for key, fn in ((self.pexels, self._pexels), (self.pixabay, self._pixabay)):
            if key and not results:
                try:
                    results = fn(q)
                    time.sleep(0.3)
                except Exception as e:
                    log.warning("footage search %r failed: %s", q, e)
        self.queries[q] = results
        return results

    def _download(self, cid: str, url: str) -> Path:
        if not url.startswith("https://"):
            raise ValueError(f"refusing non-https footage URL for {cid}")
        path = self.cache / f"{cid}.mp4"
        if not path.exists():
            tmp = path.with_suffix(".part")
            with requests.get(url, stream=True, timeout=120) as r:
                r.raise_for_status()
                with open(tmp, "wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        f.write(chunk)
            tmp.replace(path)
        return path

    def pick(self, query: str, need: float, fallback: str = "") -> tuple[Path | None, str]:
        """Return (clip path, clip id) for `query`, preferring unused clips long enough for `need` seconds."""
        for q in [x for x in (query, fallback) if x]:
            cands = [c for c in self._search(q) if c[0] not in self.used]
            cands.sort(key=lambda c: (c[2] < need, 0))
            for cid, url, _ in cands:
                try:
                    path = self._download(cid, url)
                except Exception as e:
                    log.warning("download %s failed: %s", cid, e)
                    continue
                self.used.add(cid)
                return path, cid
        return None, hashlib.md5(query.encode()).hexdigest()[:8]
