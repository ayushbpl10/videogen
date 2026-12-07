import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from videogen import dashboard, events, imgcheck
from videogen.genvis import ProviderExhausted, chain, gateway


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    for k in ("GOOGLE_API_KEY", "OPENROUTER_API_KEY", "IMAGE_CHECK", "IMAGE_MIN_SCORE", "IMAGE_FLOOR_SCORE", "IMAGE_CHECK_ROUNDS",
              "OPENROUTER_VISION_MODEL"):
        monkeypatch.delenv(k, raising=False)


def keys(monkeypatch, gemini=True, openrouter=False):
    if gemini:
        monkeypatch.setenv("GOOGLE_API_KEY", "g")
    if openrouter:
        monkeypatch.setenv("OPENROUTER_API_KEY", "o")


def reply(score=9, problems=(), fix="", status=200, wrap=True):
    r = MagicMock(status_code=status)
    text = json.dumps({"score": score, "problems": list(problems), "fix": fix})
    r.json.return_value = {"choices": [{"message": {"content": f"```json\n{text}\n```" if wrap else text}}]}
    return r


# ---------------- configuration ----------------
def test_enabled_needs_a_vision_backend_and_the_switch(monkeypatch):
    assert not imgcheck.enabled()                                   # no key: images are accepted unchecked
    keys(monkeypatch)
    assert imgcheck.enabled() and imgcheck.min_score() == 7 and imgcheck.floor_score() == 4 and imgcheck.rounds() == 1
    monkeypatch.setenv("IMAGE_CHECK", "false")
    assert not imgcheck.enabled()
    monkeypatch.setenv("IMAGE_MIN_SCORE", "9")
    monkeypatch.setenv("IMAGE_FLOOR_SCORE", "2")
    monkeypatch.setenv("IMAGE_CHECK_ROUNDS", "2")
    assert (imgcheck.min_score(), imgcheck.floor_score(), imgcheck.rounds()) == (9, 2, 2)


def test_backend_order_and_models(monkeypatch):
    keys(monkeypatch, openrouter=True)
    assert [b[0] for b in imgcheck._backends()] == ["gemini", "openrouter"]
    assert imgcheck._backends()[1][2] == imgcheck.OPENROUTER_VISION
    monkeypatch.setenv("OPENROUTER_VISION_MODEL", "x/vl:free")
    assert imgcheck._backends()[1][2] == "x/vl:free"


# ---------------- check ----------------
def test_check_parses_scores_and_sends_the_image_and_expected_looks(monkeypatch, tmp_path):
    keys(monkeypatch)
    post = MagicMock(return_value=reply(8, ["a", "b", "c", "d", "e", "f"], "draw Hanuman as a vanara"))
    monkeypatch.setattr(imgcheck.requests, "post", post)
    img = tmp_path / "i.png"
    img.write_bytes(b"\x89PNG")
    c = imgcheck.check(img, "Hanuman crossed the ocean", "dawn")
    assert c.score == 8 and c.ok and len(c.problems) == 5 and c.fix.startswith("draw Hanuman")
    content = post.call_args.kwargs["json"]["messages"][0]["content"]
    assert "monkey-faced" in content[0]["text"] and content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    post2 = MagicMock(return_value=reply(9))
    monkeypatch.setattr(imgcheck.requests, "post", post2)
    assert imgcheck.check(b"bytes", "A quiet river", "").problems == [] and "none named" in post2.call_args.kwargs["json"]["messages"][0]["content"][0]["text"]


@pytest.mark.parametrize("raw,expected", [(15, 10), (-3, 0), (6.6, 6), ("8/10", 8), ("invalid", 7)])
def test_scores_are_clamped(monkeypatch, raw, expected):
    keys(monkeypatch)
    monkeypatch.setattr(imgcheck.requests, "post", MagicMock(return_value=reply(raw, wrap=False)))
    assert imgcheck.check(b"x", "n").score == expected


def test_check_handles_string_problems(monkeypatch):
    keys(monkeypatch)
    r = MagicMock(status_code=200)
    r.json.return_value = {"choices": [{"message": {"content": json.dumps({"score": "8.5", "problems": "Single problem string", "fix": "fix"})}}]}
    monkeypatch.setattr(imgcheck.requests, "post", MagicMock(return_value=r))
    c = imgcheck.check(b"x", "n")
    assert c.score == 8 and c.problems == ["Single problem string"]


def test_strict_iconography_clamping_for_avatars(monkeypatch):
    keys(monkeypatch)
    # Rama depicted as elderly/bearded -> clamped to 1
    post_old_rama = MagicMock(return_value=reply(8, ["Rama is depicted as an elderly bearded man"], "Draw Rama youthful and clean-shaven"))
    monkeypatch.setattr(imgcheck.requests, "post", post_old_rama)
    c_rama = imgcheck.check(b"png", "Lord Rama blessed the devotee")
    assert c_rama.score <= 1

    # Hanuman depicted as human -> clamped to 1
    post_human_h = MagicMock(return_value=reply(9, ["Hanuman looks like a normal human without monkey features"], "Draw Hanuman as a vanara"))
    monkeypatch.setattr(imgcheck.requests, "post", post_human_h)
    c_h = imgcheck.check(b"png", "Hanuman stood with folded hands")
    assert c_h.score <= 1


def test_check_falls_back_to_the_next_backend_then_gives_up(monkeypatch):
    keys(monkeypatch, openrouter=True)
    post = MagicMock(side_effect=[reply(status=503), reply(5)])
    monkeypatch.setattr(imgcheck.requests, "post", post)
    assert imgcheck.check(b"x", "n").score == 5 and "openrouter" in post.call_args.args[0]
    monkeypatch.setattr(imgcheck.requests, "post", MagicMock(side_effect=requests.ConnectionError("down")))
    assert imgcheck.check(b"x", "n") is None
    keys(monkeypatch, gemini=False)
    monkeypatch.delenv("GOOGLE_API_KEY")
    monkeypatch.delenv("OPENROUTER_API_KEY")
    assert imgcheck.check(b"x", "n") is None                        # no backend at all


def test_improve_prompt_appends_the_fix_and_respects_the_limit():
    c = imgcheck.Check(3, ["Hanuman looks human", "no ocean", "text visible", "ignored fourth"], "Draw Hanuman as a vanara.")
    out = imgcheck.improve_prompt("a scene", c)
    assert out.startswith("a scene Correct these problems: Hanuman looks human; no ocean; text visible.") and out.endswith("vanara.")
    assert "ignored fourth" not in out and len(imgcheck.improve_prompt("x" * 5000, c)) <= 1900


# ---------------- refine ----------------
def checks(monkeypatch, scores):
    """check() returns the next scripted score for each call (None = reviewer unreachable)."""
    seq = iter(scores)
    monkeypatch.setattr(imgcheck, "check", lambda img, n, p="": (lambda s: None if s is None else imgcheck.Check(s, ["wrong"], "fix it"))(next(seq)))


def test_refine_disabled_returns_input_unchanged():
    paths = [Path("a.png"), None]
    assert imgcheck.refine(paths, ["n", "n"], ["p", "p"], lambda *a: pytest.fail("no regeneration")) == paths


def test_refine_all_good_makes_no_redraws_and_records_stats(monkeypatch):
    keys(monkeypatch)
    checks(monkeypatch, [9, 8])
    out = imgcheck.refine([Path("a.png"), Path("b.png")], ["n1", "n2"], ["p1", "p2"], lambda *a: pytest.fail("no regeneration"))
    assert out == [Path("a.png"), Path("b.png")]
    ev = events.recent()[-1]
    assert ev["kind"] == "image_check" and ev["checked"] == 2 and ev["first_try_ok"] == 2 and ev["regenerated"] == 0 and ev["avg"] == 8.5


def test_refine_redraws_weak_images_and_keeps_the_better_one(monkeypatch):
    keys(monkeypatch)
    checks(monkeypatch, [3, 9, 5, 9, 4])           # first pass: 3, 9; redraws score 5 (better than 3, still weak) -> kept
    asked = {}
    out = imgcheck.refine([Path("a.png"), Path("b.png")], ["n1", "n2"], ["p1", "p2"],
                          lambda idx, prompts: asked.update(idx=idx, prompts=prompts) or [Path("a2.png")])
    assert out == [Path("a2.png"), Path("b.png")] and asked["idx"] == [0] and "Correct these problems: wrong" in asked["prompts"][0]


def test_refine_keeps_the_original_when_the_redraw_is_worse_or_missing(monkeypatch):
    keys(monkeypatch)
    checks(monkeypatch, [6, 2])                    # redraw scores 2 < 6: original stays (6 >= floor 4, so not dropped)
    assert imgcheck.refine([Path("a.png")], ["n"], ["p"], lambda i, p: [Path("a2.png")]) == [Path("a.png")]
    checks(monkeypatch, [6])
    assert imgcheck.refine([Path("a.png")], ["n"], ["p"], lambda i, p: [None]) == [Path("a.png")]


def test_refine_drop_semantics_are_exact(monkeypatch):
    keys(monkeypatch)
    checks(monkeypatch, [2, 1])                    # redraw (1) is worse: original (2) kept but below the floor (4): dropped
    assert imgcheck.refine([Path("a.png")], ["n"], ["p"], lambda i, p: [Path("a2.png")]) == [None]
    assert events.recent()[-1]["dropped"] == 1


def test_refine_trusts_an_unreviewable_redraw_and_skips_missing_images(monkeypatch):
    keys(monkeypatch)
    checks(monkeypatch, [3, None])                 # redraw cannot be checked: accepted at the minimum score
    out = imgcheck.refine([Path("a.png"), None], ["n", "n"], ["p", "p"], lambda i, p: [Path("a2.png")])
    assert out == [Path("a2.png"), None]
    checks(monkeypatch, [None])                    # reviewer unreachable for the first pass: nothing to act on
    assert imgcheck.refine([Path("a.png")], ["n"], ["p"], lambda *a: pytest.fail("no redraw")) == [Path("a.png")]
    assert events.recent()[-1]["avg"] is None


def test_refine_with_zero_rounds_never_redraws(monkeypatch):
    keys(monkeypatch)
    monkeypatch.setenv("IMAGE_CHECK_ROUNDS", "0")
    checks(monkeypatch, [3])
    assert imgcheck.refine([Path("a.png")], ["n"], ["p"], lambda *a: pytest.fail("no redraw")) == [None]     # 3 < floor: dropped
    checks(monkeypatch, [5])
    assert imgcheck.refine([Path("a.png")], ["n"], ["p"], lambda *a: pytest.fail("no redraw")) == [Path("a.png")]  # weak but usable


# ---------------- guarded (one image at a time) ----------------
def test_guarded_paths(monkeypatch):
    gen = MagicMock(side_effect=lambda p: b"img:" + p.encode()[:20])
    assert imgcheck.guarded(gen, "prompt", "ctx") == b"img:prompt" and gen.call_count == 1       # disabled: no check
    keys(monkeypatch)
    for script, expect in (([9], b"img:prompt"), ([None], b"img:prompt")):                      # fine / reviewer unreachable
        checks(monkeypatch, script)
        assert imgcheck.guarded(MagicMock(side_effect=lambda p: b"img:" + p.encode()[:20]), "prompt", "ctx") == expect
    checks(monkeypatch, [3, 8])                                                                  # redraw is better
    assert imgcheck.guarded(MagicMock(side_effect=lambda p: p.encode()[:12]), "prompt", "ctx").startswith(b"prompt Corre")
    checks(monkeypatch, [5, 2])                                                                  # redraw is worse: first kept
    assert imgcheck.guarded(MagicMock(side_effect=lambda p: p.encode()[:12]), "prompt", "ctx") == b"prompt"
    checks(monkeypatch, [3, None])                                                               # redraw unreviewable: use it
    assert imgcheck.guarded(MagicMock(side_effect=lambda p: p.encode()[:12]), "prompt", "ctx").startswith(b"prompt Corre")
    checks(monkeypatch, [3])
    calls = iter([b"first", ProviderExhausted("cloudflare", "budget")])

    def gen_exhausted(p):
        r = next(calls)
        if isinstance(r, Exception):
            raise r
        return r
    assert imgcheck.guarded(gen_exhausted, "prompt", "ctx") == b"first"                           # no budget for a redraw


# ---------------- integration ----------------
def test_chain_verified_images_redraws_in_a_retry_folder(monkeypatch, tmp_path):
    keys(monkeypatch)
    calls = []

    def fake_images(prompts, w, h, out):
        calls.append((list(prompts), out.name))
        return [out / f"{i}.png" for i in range(len(prompts))]
    monkeypatch.setattr(chain, "images", fake_images)
    checks(monkeypatch, [2, 9, 9])
    res = chain.verified_images(["p1", "p2"], ["n1", "n2"], 768, 1152, tmp_path)
    assert calls[0][1] == tmp_path.name and calls[1][1] == "retry1" and "Correct these problems" in calls[1][0][0]
    assert res[0].parent.name == "retry1" and res[1].parent == tmp_path


def test_gateway_checks_each_image(monkeypatch):
    keys(monkeypatch)
    sent = []
    monkeypatch.setattr(gateway.cloudflare, "generate", lambda p, w, h, steps=4: sent.append(p) or b"\x89PNGdata")
    checks(monkeypatch, [2, 9])
    srv, url = gateway.start()
    try:
        r = requests.post(url + "/images/generations", json={"prompt": "Hanuman leaps over the ocean", "size": "1024x1536"}, timeout=10)
    finally:
        srv.shutdown()
    assert r.status_code == 200 and len(sent) == 2 and "Correct these problems" in sent[1]


def test_dashboard_reports_image_check_stats(monkeypatch):
    events.emit("image_check", checked=10, regenerated=3, dropped=1, first_try_ok=7, avg=7.4)
    events.emit("image_check", checked=6, regenerated=0, dropped=0, first_try_ok=6, avg=8.8)
    d = dashboard.collect()
    assert d["imagecheck"] == {"runs": 2, "checked": 16, "first_try_ok": 13, "regenerated": 3, "dropped": 1}
    page = dashboard.render_page("performance", d)
    assert "Image-vs-story check" in page and "81%" in page
    assert "n/a" in dashboard.render_page("performance", {**d, "imagecheck": dashboard._image_stats([])})
