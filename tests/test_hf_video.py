import json
import time
from pathlib import Path
from unittest.mock import MagicMock
from urllib.error import HTTPError

import pytest

from videogen.genvis import ProviderExhausted, chain, hf_video, kaggle_gpu, usage


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("HF_TOKEN", raising=False)
    return tmp_path


def test_configured(monkeypatch):
    assert not hf_video.configured()
    monkeypatch.setenv("HF_TOKEN", "hf_test")
    assert hf_video.configured()
    assert hf_video._auth_headers().get("Authorization") == "Bearer hf_test"


def mock_stream(lines: list[str]):
    raw = "\n".join(lines).encode("utf-8")
    m = MagicMock()
    m.read.return_value = raw
    m.__enter__.return_value = m
    m.__exit__.return_value = None
    return m


def test_generate_clip_success_text_and_image(monkeypatch, tmp_path):
    monkeypatch.setenv("HF_TOKEN", "hf_test")
    calls = []

    def mock_urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        calls.append(url)
        if "call/text_to_video" in url and not url.endswith("evt123"):
            return mock_stream([json.dumps({"event_id": "evt123"})])
        if url.endswith("evt123"):
            data_line = json.dumps([{"url": "https://cdn.example.com/video.mp4"}])
            return mock_stream([f"data: {data_line}"])
        if "cdn.example.com" in url:
            m = MagicMock()
            m.read.return_value = b"\x00\x00\x00\x20ftypmp42"
            m.__enter__.return_value = m
            m.__exit__.return_value = None
            return m
        raise RuntimeError(f"unexpected url: {url}")

    monkeypatch.setattr(hf_video, "urlopen", mock_urlopen)
    monkeypatch.setattr(hf_video.time, "sleep", lambda s: None)

    # text-to-video
    mp4 = hf_video.generate_clip("Jatayu soaring", duration=2)
    assert mp4.startswith(b"\x00\x00\x00\x20ftyp")
    assert usage.get("hf_video", "day") > 0

    # image-to-video
    img = tmp_path / "i.png"
    img.write_bytes(b"\x89PNG")
    mp4_i2v = hf_video.generate_clip("Jatayu soaring", image=img, duration=2)
    assert mp4_i2v.startswith(b"\x00\x00\x00\x20ftyp")


def test_generate_clip_quota_and_http_errors(monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "hf_test")

    # 429 quota
    def mock_429(*a, **k):
        raise HTTPError("url", 429, "Too Many Requests", {}, None)

    monkeypatch.setattr(hf_video, "urlopen", mock_429)
    with pytest.raises(ProviderExhausted, match="ZeroGPU quota"):
        hf_video.generate_clip("prompt")
    assert usage.is_exhausted("hf_video", "day")

    # Already exhausted
    with pytest.raises(ProviderExhausted, match="daily ZeroGPU quota used up"):
        hf_video.generate_clip("prompt")

    # Other HTTP error
    usage.add("hf_video", "day", 0)  # reset
    monkeypatch.setattr(usage, "is_exhausted", lambda *a: False)

    def mock_500(*a, **k):
        raise HTTPError("url", 500, "Internal Error", {}, None)

    monkeypatch.setattr(hf_video, "urlopen", mock_500)
    with pytest.raises(RuntimeError, match="HTTP 500"):
        hf_video.generate_clip("prompt")


def test_generate_clip_timeout_and_error_status(monkeypatch):
    monkeypatch.setenv("HF_TOKEN", "hf_test")

    # submit returns no event_id
    monkeypatch.setattr(hf_video, "urlopen", lambda *a, **k: mock_stream([json.dumps({})]))
    with pytest.raises(RuntimeError, match="no event_id"):
        hf_video.generate_clip("prompt")

    # Space returns error status in event stream
    def mock_error_event(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "evt_err" in url:
            return mock_stream([f"data: {json.dumps({'status': 'error', 'message': 'OOM'})}"])
        return mock_stream([json.dumps({"event_id": "evt_err"})])

    monkeypatch.setattr(hf_video, "urlopen", mock_error_event)
    monkeypatch.setattr(hf_video.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError, match="ZeroGPU error"):
        hf_video.generate_clip("prompt")

    # timeout
    calls_t = iter([0.0, 0.0, 200.0])
    monkeypatch.setattr(hf_video.time, "time", lambda: next(calls_t))

    def mock_timeout(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "evt_to" in url:
            return mock_stream(["data: null"])
        return mock_stream([json.dumps({"event_id": "evt_to"})])

    monkeypatch.setattr(hf_video, "urlopen", mock_timeout)
    with pytest.raises(RuntimeError, match="timed out"):
        hf_video.generate_clip("prompt")


def test_generate_clip_relative_url_and_poll_quota_exhausted(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data_clean"))
    monkeypatch.setenv("HF_TOKEN", "hf_test")

    # relative url
    def mock_rel(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "evt_rel" in url:
            return mock_stream([f"data: {json.dumps([{'url': '/file=video.mp4'}])}"])
        if "video.mp4" in url:
            m = MagicMock()
            m.read.return_value = b"\x00\x00\x00\x20ftyp"
            m.__enter__.return_value = m
            m.__exit__.return_value = None
            return m
        return mock_stream([json.dumps({"event_id": "evt_rel"})])

    monkeypatch.setattr(hf_video, "urlopen", mock_rel)
    monkeypatch.setattr(hf_video.time, "sleep", lambda s: None)
    assert hf_video.generate_clip("p").startswith(b"\x00\x00\x00\x20ftyp")

    # 429 during poll
    calls_poll = []

    def mock_poll_429(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "evt_p429" in url:
            raise HTTPError(url, 429, "Too Many Requests", {}, None)
        return mock_stream([json.dumps({"event_id": "evt_p429"})])

    monkeypatch.setattr(hf_video, "urlopen", mock_poll_429)
    with pytest.raises(ProviderExhausted, match="ZeroGPU quota exhausted during generation"):
        hf_video.generate_clip("p")


def test_generate_clip_transient_poll_error(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data_clean2"))
    monkeypatch.setenv("HF_TOKEN", "hf_test")
    # 502 during poll (continues and succeeds next attempt)
    step = iter([
        mock_stream([json.dumps({"event_id": "evt_transient"})]),
        HTTPError("url", 502, "Bad Gateway", {}, None),
        mock_stream([f"data: {json.dumps([{'url': 'https://cdn.example.com/ok.mp4'}])}"]),
        MagicMock(read=lambda: b"\x00\x00\x00\x20ftyp", __enter__=lambda s: s, __exit__=lambda *a: None)
    ])
    def mock_poll_transient(req, timeout=None):
        res = next(step)
        if isinstance(res, Exception):
            raise res
        return res

    monkeypatch.setattr(hf_video, "urlopen", mock_poll_transient)
    monkeypatch.setattr(hf_video.time, "sleep", lambda s: None)
    assert hf_video.generate_clip("p").startswith(b"\x00\x00\x00\x20ftyp")


def test_animate_hf_and_chain_failover(monkeypatch, tmp_path):
    monkeypatch.setenv("HF_TOKEN", "hf_test")
    monkeypatch.setenv("GENVIS_MOTION", "true")

    # HF animate success and item failure
    calls = iter([b"\x00\x00\x00\x20ftyp", RuntimeError("clip failed")])

    def fake_clip(p, *a, **k):
        r = next(calls)
        if isinstance(r, Exception):
            raise r
        return r

    monkeypatch.setattr(hf_video, "generate_clip", fake_clip)
    out = hf_video.animate([{"id": "c1", "prompt": "p"}, {"id": "c_bad", "prompt": "p"}], tmp_path)
    assert "c1" in out and "c_bad" not in out and out["c1"].exists()

    # HF animate raises ProviderExhausted
    monkeypatch.setattr(hf_video, "generate_clip", MagicMock(side_effect=ProviderExhausted("hf_video", "quota")))
    with pytest.raises(ProviderExhausted):
        hf_video.animate([{"id": "c_ex", "prompt": "p"}], tmp_path)

    # chain.animate tries HF first
    monkeypatch.setattr(hf_video, "generate_clip", lambda p, *a, **k: b"\x00\x00\x00\x20ftyp")
    res = chain.animate([{"id": "c1", "prompt": "p"}], tmp_path)
    assert "c1" in res

    # HF exhausted -> falls back to Kaggle
    monkeypatch.setattr(hf_video, "animate", MagicMock(side_effect=ProviderExhausted("hf_video", "quota")))
    monkeypatch.setattr(kaggle_gpu, "configured", lambda: True)
    monkeypatch.setattr(kaggle_gpu, "animate", lambda items, out: {items[0]["id"]: out / f"{items[0]['id']}.mp4"})
    res2 = chain.animate([{"id": "c2", "prompt": "p"}], tmp_path)
    assert "c2" in res2

    # HF general exception -> falls back to Kaggle
    monkeypatch.setattr(hf_video, "animate", MagicMock(side_effect=RuntimeError("transient HF error")))
    res3 = chain.animate([{"id": "c3", "prompt": "p"}], tmp_path)
    assert "c3" in res3

    # Both fail -> returns {}
    monkeypatch.setattr(kaggle_gpu, "animate", MagicMock(side_effect=RuntimeError("kaggle error")))
    assert chain.animate([{"id": "c4", "prompt": "p"}], tmp_path) == {}

    # Motion disabled
    monkeypatch.setenv("GENVIS_MOTION", "false")
    assert chain.animate([{"id": "c5", "prompt": "p"}], tmp_path) == {}
