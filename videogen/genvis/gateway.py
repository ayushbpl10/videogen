"""Tiny OpenAI-compatible image endpoint on 127.0.0.1 that serves OpenReels' AI-image scenes from Cloudflare FLUX.

OpenReels is pointed at it with OPENAI_BASE_URL (its OpenAI SDK client honours that), so Shorts can use free generated
images with no OpenReels patch. OpenReels asks for one image at a time, so only the synchronous provider applies here.
Credentials stay in this process; the OpenReels subprocess only sees a dummy key."""
from __future__ import annotations

import base64
import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .. import characters, imgcheck
from . import ProviderExhausted, cloudflare, nereo

log = logging.getLogger("videogen.genvis.gateway")


def fit_size(size: str | None, max_side: int | None = None) -> tuple[int, int]:
    """'1024x1536' -> keep the aspect ratio but cap the long side (neurons scale with area); multiples of 64."""
    max_side = max_side or int(os.getenv("CF_MAX_SIDE", "1152"))
    try:
        w, h = (int(x) for x in str(size or "").lower().split("x"))
    except ValueError:
        w, h = 1024, 1024
    if w <= 0 or h <= 0:
        w, h = 1024, 1024
    scale = min(1.0, max_side / max(w, h))
    snap = lambda v: max(512, round(v * scale / 64) * 64)  # noqa: E731
    return snap(w), snap(h)


def _generate_sync(prompt: str, w: int, h: int) -> bytes:
    try:
        return cloudflare.generate(prompt, w, h)
    except ProviderExhausted:
        if nereo.configured():
            return nereo.generate(prompt, w, h)
        raise


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(200, {"data": [{"id": "flux-1-schnell", "object": "model"}]})

    def do_POST(self):
        if not self.path.endswith("/images/generations"):
            return self._send(404, {"error": {"message": "not found"}})
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            w, h = fit_size(req.get("size", "1024x1024"))
            png = imgcheck.guarded(lambda p: _generate_sync(p, w, h), characters.enrich_prompt(req["prompt"]), req["prompt"])
            self._send(200, {"created": 0, "data": [{"b64_json": base64.b64encode(png).decode()}]})
        except ProviderExhausted as e:
            self._send(429, {"error": {"message": str(e), "type": "insufficient_quota", "code": "insufficient_quota"}})
        except Exception as e:
            log.warning("gateway image request failed: %s", e)
            self._send(500, {"error": {"message": str(e)[:300]}})


def start() -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    log.info("image gateway listening on %s", url)
    return server, url
