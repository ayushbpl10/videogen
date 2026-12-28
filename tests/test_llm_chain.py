from unittest.mock import MagicMock

import pytest

from videogen import factcheck, generate
from videogen import metadata as md
from videogen.topics import Job


def resp(status=200, text="", content="hi", headers=None):
    return MagicMock(status_code=status, ok=status < 300, text=text, headers=headers or {},
                     json=lambda: {"choices": [{"message": {"content": content}}]})


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ("GROQ_API_KEY", "GOOGLE_API_KEY", "TEXT_LLM_PROVIDER", "GROQ_MODEL", "LLM_MODEL", "LLM_FALLBACK_MODEL",
              "LLM_BASE_URL", "OPENREELS_LLM_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setattr(md.time, "sleep", lambda s: None)
    md._EXHAUSTED_BACKENDS.clear()


def test_groq_preferred_then_gemini(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("GOOGLE_API_KEY", "k")
    names = [(n, m) for n, _, m, _ in md.backends()]
    assert names[0] == ("groq", "openai/gpt-oss-120b") and names[1][0] == "gemini"
    monkeypatch.setenv("TEXT_LLM_PROVIDER", "gemini")
    assert md.backends()[0][0] == "gemini"
    monkeypatch.setenv("TEXT_LLM_PROVIDER", "groq")
    assert [n for n, *_ in md.backends()][0] == "groq"


def test_groq_request_shape_and_daily_quota_fallthrough(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("GOOGLE_API_KEY", "k")
    calls = []

    def post(url, json, headers, **kw):
        calls.append((url, json))
        if "groq" in url:
            return resp(429, "Rate limit reached ... on tokens per day (TPD): Limit 200000")
        return resp(200, content="from gemini")

    monkeypatch.setattr(md.requests, "post", post)
    assert md.chat("prompt (reply with JSON)") == "from gemini"
    body = calls[0][1]
    assert body["response_format"] == {"type": "json_object"} and body["reasoning_effort"] == "low"
    assert 800 <= body["max_tokens"] <= 4000 and "api.groq.com" in calls[0][0]
    assert "generativelanguage" in calls[1][0] and "response_format" not in calls[1][1]
    # Second call skips Groq straight to Gemini without hitting Groq again
    calls.clear()
    assert md.chat("second prompt") == "from gemini"
    assert len(calls) == 1 and "generativelanguage" in calls[0][0]


def test_per_minute_429_waits_retry_after_then_succeeds(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "g")
    waits = []
    monkeypatch.setattr(md.time, "sleep", waits.append)
    seq = iter([resp(429, "tokens per minute (TPM)", headers={"retry-after": "7"}), resp(200, content="ok")])
    monkeypatch.setattr(md.requests, "post", lambda *a, **k: next(seq))
    assert md.chat("p") == "ok" and waits == [8.0]


def test_oversized_request_and_empty_reply_move_on(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("GOOGLE_API_KEY", "k")
    seq = iter([resp(413, "too large"), resp(200, content="  "), resp(200, content="finally")])
    monkeypatch.setattr(md.requests, "post", lambda *a, **k: next(seq))
    assert md.chat("p") == "finally"


def test_no_backend_raises(monkeypatch):
    with pytest.raises(RuntimeError, match="No LLM configured"):
        md.chat("x")


def test_factcheck_returns_fixes_and_distrusts_mass_flagging(monkeypatch):
    lines = ["a", "b", "c", "d", "e", "f"]
    monkeypatch.setattr(md, "chat", lambda *a, **k: '{"fixes": [{"i": 2, "reason": "x", "text": "fixed c"}, {"i": 99, "text": "bad index"}, {"i": "invalid", "text": "bad"}]}')
    assert factcheck.check(lines, "src", "T") == {2: "fixed c"}
    monkeypatch.setattr(md, "chat", lambda *a, **k: '{"fixes": [' + ",".join(f'{{"i": {i}, "text": "x"}}' for i in range(6)) + "]}")
    assert factcheck.check(lines, "src", "T") == {}                       # >50% flagged: distrust
    monkeypatch.setattr(md, "chat", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    assert factcheck.check(lines, "src", "T") == {}                       # never raises
    assert factcheck.check(lines, "   ", "T") == {}                       # no sources: nothing to check against
    monkeypatch.setenv("FACT_CHECK", "false")
    assert factcheck.check(lines, "src", "T") == {}


def test_ground_score_applies_fixes(monkeypatch):
    seen = {}
    monkeypatch.setattr(md, "chat", lambda prompt, **k: seen.setdefault("p", prompt) and '{"fixes": [{"i": 1, "text": "Fixed line."}]}')
    score = {"scenes": [{"script_line": "Ok line.", "visual_type": "stock_video"},
                        {"script_line": "He lifted the mountain to save the sun.", "visual_type": "text_card"}]}
    job = Job(category="r", topic="Jambavan", context="Jambavan reminded Hanuman.")
    out = generate.ground_score(score, job)
    assert out["scenes"][1]["script_line"] == "Fixed line." and out["scenes"][0]["script_line"] == "Ok line."
    assert "Jambavan reminded Hanuman." in seen["p"] and "1: He lifted the mountain" in seen["p"]


def test_openrouter_is_the_last_free_backend(monkeypatch):
    from videogen import metadata as md
    for k in ("GROQ_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEY", "TEXT_LLM_PROVIDER", "OPENROUTER_MODEL", "LLM_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("GOOGLE_API_KEY", "k")
    monkeypatch.setenv("OPENROUTER_API_KEY", "o")
    names = [b[0] for b in md.backends()]
    assert names[0] == "groq" and names[-2:] == ["openrouter", "openrouter"] and "gemini" in names
    last = md.backends()[-2:]
    assert last[0][1] == md.OPENROUTER_URL and last[0][2] == "nvidia/nemotron-3-ultra-550b-a55b:free" and last[0][3]["Authorization"] == "Bearer o"
    assert last[1][1] == md.OPENROUTER_URL and last[1][2] == "openrouter/free"
    monkeypatch.setenv("TEXT_LLM_PROVIDER", "openrouter")
    assert [b[0] for b in md.backends()] == ["openrouter", "openrouter"]
    monkeypatch.setenv("OPENROUTER_MODEL", "openrouter/free")
    assert [b[2] for b in md.backends()] == ["openrouter/free"]
    monkeypatch.setenv("OPENROUTER_MODEL", "nvidia/nemotron:free")
    assert [b[2] for b in md.backends()] == ["nvidia/nemotron:free", "openrouter/free"]
    monkeypatch.setenv("TEXT_LLM_PROVIDER", "gemini")
    assert "openrouter" not in [b[0] for b in md.backends()]
    assert md._daily_quota("Rate limit exceeded: free-models-per-day")


def test_chat_falls_through_to_openrouter_and_its_key_never_reaches_subprocesses(monkeypatch):
    from unittest.mock import MagicMock
    from videogen import metadata as md
    from videogen.secure import child_env
    for k in ("GROQ_API_KEY", "GOOGLE_API_KEY", "TEXT_LLM_PROVIDER", "LLM_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("OPENROUTER_API_KEY", "o")
    quota = MagicMock(status_code=429, text="free-models-per-day exhausted", headers={})
    good = MagicMock(status_code=200, ok=True)
    good.json.return_value = {"choices": [{"message": {"content": "hello"}}]}
    post = MagicMock(side_effect=[quota, good])
    monkeypatch.setattr(md.requests, "post", post)
    assert md.chat("hi") == "hello"
    assert "openrouter.ai" in post.call_args.args[0]
    assert "OPENROUTER_API_KEY" not in child_env()


def test_chat_retries_connection_error_and_falls_over(monkeypatch):
    import requests
    from videogen import metadata as md
    for k in ("GROQ_API_KEY", "GOOGLE_API_KEY", "TEXT_LLM_PROVIDER", "LLM_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "g")
    monkeypatch.setenv("GOOGLE_API_KEY", "k")
    monkeypatch.setattr(md.time, "sleep", lambda s: None)
    err = requests.ConnectionError("Connection aborted")
    ok = resp(200, content="from gemini")
    post = MagicMock(side_effect=[err, err, err, err, err, ok])
    monkeypatch.setattr(md.requests, "post", post)
    assert md.chat("hi") == "from gemini"
