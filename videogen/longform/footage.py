"""Landscape stock video from Pexels / Pixabay (free keys). Picks unused clips, caches downloads."""
from __future__ import annotations

import hashlib
import json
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
        self._last_pixabay = 0.0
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

    @staticmethod
    def _closest_to_1080p(videos: dict) -> dict | None:
        """Pixabay's 'large' is often 4K; pick the rendition whose width is closest to 1920 (min 1280)."""
        cands = [f for f in videos.values() if f.get("url") and 1280 <= f.get("width", 0) <= 2560]
        return min(cands, key=lambda f: abs(f["width"] - 1920)) if cands else None

    def _pixabay_hits(self, q: str) -> list[dict]:
        """Search results cached on disk for 24h (Pixabay API terms) and throttled to stay under 100 req/min."""
        path = self.cache / f"pixabay-search-{hashlib.md5(q.encode()).hexdigest()}.json"
        if path.exists() and time.time() - path.stat().st_mtime < 86400:
            return json.loads(path.read_text(encoding="utf-8"))
        wait = 0.7 - (time.time() - self._last_pixabay)
        if wait > 0:
            time.sleep(wait)
        self._last_pixabay = time.time()
        r = requests.get("https://pixabay.com/api/videos/", timeout=30,
                         params={"key": self.pixabay, "q": q[:100], "per_page": 15, "video_type": "film", "safesearch": "true"})
        r.raise_for_status()
        hits = r.json().get("hits", [])
        path.write_text(json.dumps(hits), encoding="utf-8")
        return hits

    def _pixabay(self, q: str) -> list[tuple[str, str, float]]:
        out = []
        for h in self._pixabay_hits(q):
            f = self._closest_to_1080p(h.get("videos", {}))
            if f:
                out.append((f"pixabay-{h['id']}", f["url"], float(h.get("duration", 0))))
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
