from pathlib import Path
from types import SimpleNamespace

import pytest

from videogen import generate, pipeline
from videogen.topics import State

YAML = """
categories:
  a: {topics: [A1, A2]}
  b: {topics: [B1]}
"""


class FakeUploader:
    def __init__(self, fail=0):
        self.fail, self.calls = fail, 0

    def configured(self):
        return True

    def upload(self, video, meta, **kw):
        self.calls += 1
        if self.calls <= self.fail:
            raise RuntimeError("boom")
        return f"id{self.calls}"


@pytest.fixture
def env(tmp_path, monkeypatch):
    (tmp_path / "t.yaml").write_text(YAML)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PEXELS_API_KEY", "test")
    gen_calls = []

    def fake_generate(job, runs):
        gen_calls.append(job.topic)
        v = runs / f"r{len(gen_calls)}" / "final.mp4"
        v.parent.mkdir(parents=True)
        v.write_bytes(b"v")
        return generate.Result(video=v, score={"scenes": [{"script_line": "hi"}]}, run_dir=v.parent)

    monkeypatch.setattr(generate, "generate_video", fake_generate)
    monkeypatch.setattr(pipeline.metadata, "generate_metadata",
                        lambda job, score: pipeline.metadata.fallback_metadata(job, score))
    return SimpleNamespace(topics=str(tmp_path / "t.yaml"), gen=gen_calls, tmp=tmp_path)


def test_daily_rotation_and_upload(env, monkeypatch):
    yt, ig = FakeUploader(), FakeUploader()
    monkeypatch.setitem(pipeline.UPLOADERS, "youtube", yt)
    monkeypatch.setitem(pipeline.UPLOADERS, "instagram", ig)
    r1 = pipeline.run_once(env.topics)
    pipeline.run_once(env.topics)
    pipeline.run_once(env.topics)
    assert env.gen == ["A1", "B1", "A2"]
    assert r1["done"] == {"youtube": "id1", "instagram": "id1"}
    assert State(env.tmp / "data" / "state.json").data["pending"] is None


def test_failed_upload_resumes_without_regenerating(env, monkeypatch):
    yt, ig = FakeUploader(), FakeUploader(fail=1)
    monkeypatch.setitem(pipeline.UPLOADERS, "youtube", yt)
    monkeypatch.setitem(pipeline.UPLOADERS, "instagram", ig)
    with pytest.raises(RuntimeError):
        pipeline.run_once(env.topics)
    pipeline.run_once(env.topics)
    assert env.gen == ["A1"]
    assert (yt.calls, ig.calls) == (1, 2)


def test_manual_topic_no_upload(env):
    r = pipeline.run_once(env.topics, topic="Adhoc", overrides={"visuals": "stock"}, upload=False)
    assert env.gen == ["Adhoc"] and Path(r["video"]).exists()
    assert State(env.tmp / "data" / "state.json").data["cursor"] == 0


def test_videos_archived_without_credentials(env, monkeypatch):
    nocreds = SimpleNamespace(configured=lambda: False)
    monkeypatch.setitem(pipeline.UPLOADERS, "youtube", nocreds)
    monkeypatch.setitem(pipeline.UPLOADERS, "instagram", nocreds)
    r = pipeline.run_once(env.topics)
    lib = Path(r["archive"])
    assert (lib / "short.mp4").read_bytes() == b"v" and lib.parent.name == "library"
    meta = __import__("json").loads((lib / "meta.json").read_text())
    assert meta["topic"] == "A1" and meta["uploaded"] == {"youtube": "SKIPPED:not-configured", "instagram": "SKIPPED:not-configured"}
    for i in range(8):                       # runs/ pruning must never touch library/
        pipeline.run_once(env.topics)
    assert len(list((env.tmp / "data" / "library").iterdir())) == 9


def test_missing_footage_key_fails_fast(env, monkeypatch):
    monkeypatch.delenv("PEXELS_API_KEY")
    monkeypatch.delenv("PIXABAY_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="PEXELS_API_KEY"):
        pipeline.run_once(env.topics)
    assert env.gen == []
    monkeypatch.setenv("ALLOW_NO_FOOTAGE", "true")
    pipeline.run_once(env.topics, upload=False)
    assert env.gen == ["A1"]


def test_upload_all_skips_instagram_for_non_hindi(env, monkeypatch):
    ig = FakeUploader()
    monkeypatch.setitem(pipeline.UPLOADERS, "instagram", ig)
    state = State(env.tmp / "data" / "state.json")
    v = env.tmp / "v.mp4"
    v.write_bytes(b"v")
    pending = {
        "job": {"topic": "T", "category": "c", "kind": "main", "language": "en"},
        "video": str(v),
        "meta": {"title": "T", "description": "D", "language": "en"},
        "targets": ["instagram"],
        "opts": {},
        "done": {},
    }
    assert pipeline._upload_all(pending, state) == []
    assert pending["done"]["instagram"] == "SKIPPED:non-hindi"
    assert ig.calls == 0
