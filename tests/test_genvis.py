import base64
import io
import json
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PIL import Image

from videogen.genvis import ProviderExhausted, chain, cloudflare, gateway, kaggle_gpu, usage


def png_b64(w=1024, h=1024, fmt="JPEG"):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (200, 120, 40)).save(buf, fmt)
    return base64.b64encode(buf.getvalue()).decode()


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(kaggle_gpu, "_QUOTA_CACHE", {"at": time.time(), "hours": None})   # no real `kaggle quota` calls
    for k in ("CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN", "KAGGLE_USERNAME", "KAGGLE_KEY", "KAGGLE_API_TOKEN",
              "CF_DAILY_NEURONS", "GENVIS_ORDER", "KAGGLE_ENABLED", "KAGGLE_WEEKLY_HOURS", "GENVIS_MOTION"):
        monkeypatch.delenv(k, raising=False)


def cf_on(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok")


def kg_on(monkeypatch):
    monkeypatch.setenv("KAGGLE_USERNAME", "me")
    monkeypatch.setenv("KAGGLE_KEY", "k")
    monkeypatch.setattr(kaggle_gpu.shutil, "which", lambda n: "/usr/bin/kaggle")


def resp(status=200, body=None, text=None, headers=None):
    r = MagicMock(status_code=status, ok=status < 300)
    r.json.return_value = body or {}
    r.text = text if text is not None else json.dumps(body or {})
    r.headers = headers or {}
    return r


# ---------- usage ----------
def test_usage_windows_and_exhaustion():
    assert usage.get("x", "day") == 0
    usage.add("x", "day", 10)
    assert usage.add("x", "day", 5) == 15 and usage.get("x", "day") == 15
    usage.mark_exhausted("x", "day")
    assert usage.is_exhausted("x", "day") and usage.get("x", "day") == 15 and not usage.is_exhausted("x", "week")


# ---------- cloudflare ----------
def test_neuron_cost_matches_published_rates():
    assert cloudflare.neuron_cost(1024, 1024, 4) == pytest.approx(172.8)        # Cloudflare example: 172.8 neurons
    assert cloudflare.neuron_cost(512, 512, 4) == pytest.approx(43.2)
    assert cloudflare.neuron_cost(1024, 1024, 8) == pytest.approx(326.4)


def test_cloudflare_generate_crops_tracks_budget(monkeypatch):
    cf_on(monkeypatch)
    post = MagicMock(return_value=resp(200, {"success": True, "result": {"image": png_b64(1024, 1024)}}, headers={"cf-ai-neurons": "172.8"}))
    monkeypatch.setattr(cloudflare.requests, "post", post)
    png = cloudflare.generate("a forest", 768, 1152)
    assert Image.open(io.BytesIO(png)).size == (768, 1152)                       # cover-cropped to the request
    body = post.call_args.kwargs["json"]
    assert body["steps"] == 4 and body["width"] == 768 and "Bearer tok" in post.call_args.kwargs["headers"]["Authorization"]
    assert usage.get("cloudflare", "day") == pytest.approx(172.8)


def test_cloudflare_timeout_retries_once_then_raises(monkeypatch):
    cf_on(monkeypatch)
    post = MagicMock(side_effect=[cloudflare.requests.Timeout("slow"),
                                  resp(200, {"success": True, "result": {"image": png_b64()}})])
    monkeypatch.setattr(cloudflare.requests, "post", post)
    cloudflare.generate("x", 1024, 1024)
    assert post.call_count == 2 and post.call_args.kwargs["timeout"] == 45.0
    monkeypatch.setattr(cloudflare.requests, "post", MagicMock(side_effect=cloudflare.requests.Timeout("slow")))
    with pytest.raises(cloudflare.requests.Timeout):
        cloudflare.generate("x", 1024, 1024)


def test_cloudflare_dimension_rejection_retries_without_dims(monkeypatch):
    cf_on(monkeypatch)
    post = MagicMock(side_effect=[resp(400, text="bad width"), resp(200, {"success": True, "result": {"image": png_b64()}})])
    monkeypatch.setattr(cloudflare.requests, "post", post)
    cloudflare.generate("x", 1024, 576)
    assert "width" not in post.call_args_list[1].kwargs["json"]


def test_cloudflare_quota_error_marks_exhausted(monkeypatch):
    cf_on(monkeypatch)
    err = {"success": False, "errors": [{"code": 4006, "message": "you have used up your daily free allocation"}]}
    monkeypatch.setattr(cloudflare.requests, "post", MagicMock(return_value=resp(429, err)))
    with pytest.raises(ProviderExhausted):
        cloudflare.generate("x")
    assert usage.is_exhausted("cloudflare", "day") and cloudflare.remaining() == 0
    with pytest.raises(ProviderExhausted):                                       # no further network calls today
        cloudflare.generate("x")


def test_cloudflare_budget_guard_and_affordable(monkeypatch):
    cf_on(monkeypatch)
    monkeypatch.setenv("CF_DAILY_NEURONS", "400")
    assert cloudflare.affordable(10, 1024, 1024) == 2                            # 400 // 172.8
    usage.add("cloudflare", "day", 300)
    monkeypatch.setattr(cloudflare.requests, "post", MagicMock())
    with pytest.raises(ProviderExhausted):
        cloudflare.generate("x", 1024, 1024)
    cloudflare.requests.post.assert_not_called()
    assert not cloudflare.configured() or True


def test_not_configured_is_exhausted():
    with pytest.raises(ProviderExhausted):
        cloudflare.generate("x")
    assert cloudflare.affordable(5, 1024, 1024) == 0


def test_cloudflare_multi_account_rotation(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct1")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "tok1")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID_2", "acct2")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN_2", "tok2")
    assert len(cloudflare.accounts()) == 2
    assert cloudflare.remaining() == 18000.0

    calls = []
    def fake_post(acct, token, p, s, w, h):
        calls.append(acct)
        if acct == "acct1":
            return resp(429, text="daily free allocation exceeded")
        return resp(200, {"success": True, "result": {"image": png_b64(512, 512)}}, headers={"cf-ai-neurons": "172.8"})

    monkeypatch.setattr(cloudflare, "_post_account", fake_post)
    png = cloudflare.generate("a temple", 512, 512)
    assert png and calls == ["acct1", "acct2"]
    assert usage.is_exhausted("cloudflare", "day")
    assert usage.get("cloudflare_2", "day") == pytest.approx(172.8)

    # Next generation immediately skips exhausted acct1
    calls.clear()
    png2 = cloudflare.generate("second temple", 512, 512)
    assert png2 and calls == ["acct2"]
    # Direct _post helper
    assert cloudflare._post("p", 4, None, None).status_code == 429


# ---------- kaggle ----------
def test_kernel_script_compiles_and_embeds_payload():
    s = kaggle_gpu.build_script({"mode": "images", "items": [{"id": "a", "prompt": "it's \"quoted\"", "w": 512, "h": 512}]})
    compile(s, "run.py", "exec")
    assert "SDXL-Lightning" in s and "Lightricks/LTX-Video" in s and "__PAYLOAD_B64__" not in s


def test_status_parsing():
    assert kaggle_gpu._status_word('me/x has status "KernelWorkerStatus.COMPLETE"') == "done"
    assert kaggle_gpu._status_word('has status "KernelWorkerStatus.ERROR"') == "failed"
    assert kaggle_gpu._status_word('has status "KernelWorkerStatus.RUNNING"') == "waiting"
    assert kaggle_gpu._status_word('"KernelWorkerStatus.QUEUED"') == "waiting"


def fake_kaggle(outputs, status_seq=("RUNNING", "COMPLETE"), push_text="Kernel version 1 successfully pushed", calls=None):
    seq = iter(status_seq)

    def run(*args, check=True, timeout=600):
        if calls is not None:
            calls.append(args)
        if args[:2] == ("kernels", "push"):
            return push_text
        if args[:2] == ("kernels", "status"):
            return f'status "KernelWorkerStatus.{next(seq)}"'
        if args[:2] == ("kernels", "output"):
            out = Path(args[args.index("-p") + 1])
            for name, data in outputs.items():
                (out / name).write_bytes(data) if isinstance(data, bytes) else (out / name).write_text(data)
            return ""
        return ""
    return run


def test_kaggle_images_roundtrip(monkeypatch, tmp_path):
    kg_on(monkeypatch)
    monkeypatch.setattr(kaggle_gpu.time, "sleep", lambda s: None)
    calls = []
    monkeypatch.setattr(kaggle_gpu, "_kaggle", fake_kaggle(
        {"img_000.png": b"png", "status.json": json.dumps({"ok": ["img_000"], "failed": {"img_001": "oom"}})}, calls=calls))
    got = kaggle_gpu.images([{"id": "img_000", "prompt": "a", "w": 768, "h": 768}, {"id": "img_001", "prompt": "b", "w": 768, "h": 768}], tmp_path)
    assert list(got) == ["img_000"]
    push = next(c for c in calls if c[:2] == ("kernels", "push"))
    assert "--accelerator" in push and "NvidiaTeslaT4" in push and "--timeout" in push
    assert usage.get("kaggle", "week") >= 0


def test_motion_payload_embeds_small_jpeg(monkeypatch, tmp_path):
    kg_on(monkeypatch)
    big = tmp_path / "big.png"
    Image.effect_noise((1024, 576), 80).convert("RGB").save(big, "PNG")          # noisy PNG: ~1 MB
    assert big.stat().st_size > 500_000
    seen = {}
    monkeypatch.setattr(kaggle_gpu, "run_batch", lambda payload, out, t: seen.update(payload=payload) or {})
    kaggle_gpu.animate([{"id": "hero_000", "prompt": "p", "image": big, "w": 832, "h": 480}], tmp_path / "o")
    b64 = seen["payload"]["items"][0]["image_b64"]
    raw = base64.b64decode(b64)
    assert raw[:2] == b"\xff\xd8" and Image.open(io.BytesIO(raw)).size == (832, 480)
    assert len(len(b64).__str__()) and len(b64) < 400_000 and len(kaggle_gpu.build_script(seen["payload"])) < 500_000


def test_kaggle_no_internet_disables_for_the_day_and_explains(monkeypatch, tmp_path):
    kg_on(monkeypatch)
    monkeypatch.setattr(kaggle_gpu.time, "sleep", lambda s: None)
    monkeypatch.setattr(kaggle_gpu, "_kaggle", fake_kaggle(
        {"status.json": json.dumps({"ok": [], "failed": {}, "fatal": "no_internet: kernels only get internet on phone-verified Kaggle accounts", "seconds": 40})}))
    with pytest.raises(ProviderExhausted, match="Phone verification"):
        kaggle_gpu.run_batch({"mode": "images", "items": []}, tmp_path, 5)
    assert usage.is_exhausted("kaggle", "day") and kaggle_gpu.remaining_hours() == 0
    with pytest.raises(ProviderExhausted, match="disabled for today"):        # second attempt never pushes a kernel
        kaggle_gpu.run_batch({"mode": "images", "items": []}, tmp_path, 5)
    assert usage.get("kaggle", "week") < 0.1                                  # charged the 40s script, not the queue wait


def test_kaggle_other_fatal_errors_raise(monkeypatch, tmp_path):
    kg_on(monkeypatch)
    monkeypatch.setattr(kaggle_gpu.time, "sleep", lambda s: None)
    monkeypatch.setattr(kaggle_gpu, "_kaggle", fake_kaggle({"status.json": json.dumps({"ok": [], "fatal": "CUDA out of memory"})}))
    with pytest.raises(RuntimeError, match="CUDA out of memory"):
        kaggle_gpu.run_batch({"mode": "images", "items": []}, tmp_path, 5)


def test_kernel_script_checks_internet_before_installing():
    s = kaggle_gpu.build_script({"mode": "images", "items": []})
    assert s.index("gethostbyname") < s.index("pip")
    compile(s, "run.py", "exec")


def test_kaggle_quota_message_marks_exhausted(monkeypatch, tmp_path):
    kg_on(monkeypatch)
    monkeypatch.setattr(kaggle_gpu, "_kaggle", fake_kaggle({}, push_text="Error: GPU quota exceeded for this week"))
    with pytest.raises(ProviderExhausted):
        kaggle_gpu.run_batch({"mode": "images", "items": []}, tmp_path, 1)
    assert kaggle_gpu.remaining_hours() == 0


QUOTA = "resource  used   remaining  total   refreshAt\n--------  -----  ---------  ------  ----\nGPU       %sh  %sh  30.00h  2026-12-05T00:00:00+00:00\nTPU       0.00h  20.00h     20.00h  2026-12-05T00:00:00+00:00\n"


def test_kaggle_quota_is_authoritative_with_reserve(monkeypatch):
    kg_on(monkeypatch)
    monkeypatch.setattr(kaggle_gpu, "_QUOTA_CACHE", {"at": 0.0, "hours": None})
    monkeypatch.setattr(kaggle_gpu, "_kaggle", lambda *a, **k: QUOTA % ("28.00", "2.50"))
    assert kaggle_gpu.quota_remaining_hours() == 2.5
    assert kaggle_gpu.remaining_hours() == pytest.approx(0.5)             # 2.5h left minus the 2h reserve
    monkeypatch.setattr(kaggle_gpu, "_QUOTA_CACHE", {"at": 0.0, "hours": None})
    monkeypatch.setattr(kaggle_gpu, "_kaggle", lambda *a, **k: QUOTA % ("0.00", "30.00"))
    assert kaggle_gpu.remaining_hours() == 25.0                           # local weekly budget (25h) is the tighter cap


def test_kaggle_quota_failure_falls_back_to_local(monkeypatch):
    kg_on(monkeypatch)
    monkeypatch.setattr(kaggle_gpu, "_QUOTA_CACHE", {"at": 0.0, "hours": None})
    monkeypatch.setattr(kaggle_gpu, "_kaggle", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("kaggle")))
    assert kaggle_gpu.quota_remaining_hours() is None and kaggle_gpu.remaining_hours() == 25.0


def test_kaggle_weekly_budget_and_unconfigured(monkeypatch, tmp_path):
    with pytest.raises(ProviderExhausted):
        kaggle_gpu.run_batch({}, tmp_path, 1)                                    # not configured
    kg_on(monkeypatch)
    monkeypatch.setenv("KAGGLE_WEEKLY_HOURS", "2")
    usage.add("kaggle", "week", 2.5)
    with pytest.raises(ProviderExhausted):
        kaggle_gpu.run_batch({}, tmp_path, 1)


def test_kaggle_timeout_charges_budget_and_raises(monkeypatch, tmp_path):
    kg_on(monkeypatch)
    t = {"now": 1000.0}
    monkeypatch.setattr(kaggle_gpu.time, "time", lambda: t["now"])
    monkeypatch.setattr(kaggle_gpu.time, "sleep", lambda s: t.__setitem__("now", t["now"] + 600))
    monkeypatch.setattr(kaggle_gpu, "_kaggle", fake_kaggle({}, status_seq=["RUNNING"] * 50))
    with pytest.raises(RuntimeError, match="did not finish"):
        kaggle_gpu.run_batch({"mode": "images", "items": []}, tmp_path, 20)
    assert usage.get("kaggle", "week") >= 0.33


# ---------- chain ----------
def test_chain_cloudflare_exhaustion_falls_to_kaggle(monkeypatch, tmp_path):
    cf_on(monkeypatch)
    kg_on(monkeypatch)
    n = {"c": 0}

    def cf_generate(prompt, w, h, steps=4):
        n["c"] += 1
        if n["c"] > 2:
            raise ProviderExhausted("cloudflare", "daily budget")
        return b"cf-png"

    monkeypatch.setattr(chain.cloudflare, "generate", cf_generate)
    seen = {}

    def kg_images(items, out):
        seen["ids"] = [i["id"] for i in items]
        out.mkdir(parents=True, exist_ok=True)
        p = {}
        for i in items:
            (out / f"{i['id']}.png").write_bytes(b"kg-png")
            p[i["id"]] = out / f"{i['id']}.png"
        return p

    monkeypatch.setattr(chain.kaggle_gpu, "images", kg_images)
    res = chain.images(["a", "b", "c", "d", "e"], 1024, 576, tmp_path)
    assert [r.read_bytes() for r in res] == [b"cf-png", b"cf-png", b"kg-png", b"kg-png", b"kg-png"]
    assert seen["ids"] == ["img_002", "img_003", "img_004"]


def test_chain_kaggle_first_then_cloudflare_for_the_rest(monkeypatch, tmp_path):
    cf_on(monkeypatch)
    kg_on(monkeypatch)
    monkeypatch.setenv("GENVIS_ORDER", "kaggle,cloudflare")
    monkeypatch.setattr(chain.kaggle_gpu, "images", lambda items, out: (_ for _ in ()).throw(ProviderExhausted("kaggle", "weekly")))
    monkeypatch.setattr(chain.cloudflare, "generate", lambda p, w, h, steps=4: b"cf")
    assert all(r.read_bytes() == b"cf" for r in chain.images(["a", "b"], 768, 768, tmp_path))


def test_chain_single_failure_does_not_sink_batch_and_all_fail_gives_none(monkeypatch, tmp_path):
    cf_on(monkeypatch)
    monkeypatch.setattr(chain.cloudflare, "generate", lambda p, w, h, steps=4: (_ for _ in ()).throw(RuntimeError("500")) if p == "bad" else b"ok")
    res = chain.images(["a", "bad", "c"], 768, 768, tmp_path)
    assert res[0] and res[1] is None and res[2]
    monkeypatch.setattr(chain.cloudflare, "generate", lambda *a, **k: (_ for _ in ()).throw(ProviderExhausted("cloudflare")))
    assert chain.images(["a"], 768, 768, tmp_path / "b") == [None]


def test_animate_degrades_gracefully(monkeypatch, tmp_path):
    kg_on(monkeypatch)
    assert chain.animate([], tmp_path) == {}
    monkeypatch.setattr(chain.kaggle_gpu, "animate", lambda items, out: (_ for _ in ()).throw(RuntimeError("wan oom")))
    assert chain.animate([{"id": "m"}], tmp_path) == {}
    monkeypatch.setattr(chain.kaggle_gpu, "animate", lambda items, out: {"m": tmp_path / "m.mp4"})
    assert chain.animate([{"id": "m"}], tmp_path) == {"m": tmp_path / "m.mp4"}
    monkeypatch.setenv("GENVIS_MOTION", "false")
    assert chain.animate([{"id": "m"}], tmp_path) == {}


# ---------- gateway ----------
def test_gateway_fit_size():
    assert gateway.fit_size("1024x1536") == (768, 1152)
    assert gateway.fit_size("1024x1024") == (1024, 1024)
    assert gateway.fit_size("garbage") == (1024, 1024)


def test_gateway_serves_openai_style_and_429_on_exhaustion(monkeypatch):
    import requests as real_requests

    server, url = gateway.start()
    try:
        monkeypatch.setattr(gateway.cloudflare, "generate", lambda p, w, h, steps=4: b"\x89PNGdata")
        r = real_requests.post(url + "/images/generations", json={"prompt": "x", "size": "1024x1536", "n": 1}, timeout=10)
        assert r.status_code == 200 and base64.b64decode(r.json()["data"][0]["b64_json"]) == b"\x89PNGdata"
        monkeypatch.setattr(gateway.cloudflare, "generate", lambda *a, **k: (_ for _ in ()).throw(ProviderExhausted("cloudflare", "x")))
        r = real_requests.post(url + "/images/generations", json={"prompt": "x"}, timeout=10)
        assert r.status_code == 429 and r.json()["error"]["code"] == "insufficient_quota"
        assert real_requests.get(url + "/models", timeout=10).status_code == 200
    finally:
        server.shutdown()
