import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from videogen import postprocess
from videogen.longform import cards, render, voice
from videogen.longform.script import Line, Script, Section

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def ff(*a):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *a], check=True)


class FakeFootage:
    def __init__(self, clip):
        self.clip, self.calls = clip, []

    def pick(self, query, need, fallback=""):
        self.calls.append(query)
        return (self.clip, "id") if query != "nothing" else (None, "x")


def test_render_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setenv("LONGFORM_RES", "640x360")
    monkeypatch.setenv("LONGFORM_PRESET", "ultrafast")
    clip = tmp_path / "clip.mp4"
    ff("-f", "lavfi", "-i", "testsrc=s=1280x720:r=24:d=2", "-pix_fmt", "yuv420p", str(clip))
    audio = []
    for i in range(5):
        raw = tmp_path / f"raw{i}.wav"
        ff("-f", "lavfi", "-i", f"sine=f={300 + 50 * i}:d=1.2", "-ar", "24000", "-ac", "1", "-c:a", "pcm_f32le", str(raw))
        padded = tmp_path / f"a{i}.wav"
        ff("-i", str(raw), "-af", "apad=pad_dur=0.3", "-ar", "24000", "-ac", "1", "-c:a", "pcm_f32le", str(padded))
        audio.append(padded)
    script = Script(["T"], "WHY STILL ALIVE", "p", [], "mysterious_ambient", [
        Section("cold_open", "Cold open", [Line("Hook line.", "rocket"), Line("Second.", "nothing")]),
        Section("chapter", "First chapter", [Line("Body one.", "a"), Line("Body two.", "b")]),
        Section("payoff", "Payoff", [Line("The end.", "c")])])
    ff_calls = FakeFootage(clip)
    res = render.render(script, audio, ff_calls, tmp_path / "out", with_music=False)

    info = postprocess.probe(res.video)
    assert (info["width"], info["height"]) == (640, 360) and info["acodec"] == "aac" and info["vcodec"] == "h264"
    expected = 5 * 1.5 + render.CARD_SECONDS
    assert abs(info["duration"] - expected) < 0.6 and abs(res.duration - expected) < 0.05
    assert res.chapters == [(0.0, "Intro"), (pytest.approx(3.0), "First chapter")]
    assert res.srt.read_text().count("-->") == 5
    assert res.thumb_frame and res.thumb_frame.exists()

    thumb = cards.thumbnail(tmp_path / "t.jpg", "Why still alive", res.thumb_frame)
    img = Image.open(thumb)
    assert img.size == (1280, 720) and thumb.stat().st_size < 2_000_000
    assert cards.thumbnail(tmp_path / "t2.jpg", "No background", None).exists()


def test_voice_silence_and_duration(tmp_path):
    s = voice.silence(tmp_path / "s.wav", 1.0)
    assert abs(voice.duration(s) - 1.0) < 0.05
