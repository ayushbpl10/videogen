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
