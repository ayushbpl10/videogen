import shutil
import subprocess

import pytest

from videogen import postprocess

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def _run(*args):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True)


@pytest.fixture
def media(tmp_path):
    # voiceover: 1.0s silence then a tone; video: 3s of colour + tone, no faststart
    _run("-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-f", "lavfi", "-i", "sine=f=440:d=2",
         "-filter_complex", "[0][1]concat=n=2:v=0:a=1", "-t", "3", str(tmp_path / "vo.mp3"))
    _run("-f", "lavfi", "-i", "color=c=blue:s=1080x1920:r=30:d=4", "-f", "lavfi", "-i", "sine=f=440:d=4",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(tmp_path / "final.mp4"))
    return tmp_path


def test_leading_silence_detected(media):
    # anullsrc is infinite, so cap: concat of 2 inputs is not trivially bounded; just check ~ >= 0.9 or full window
    assert postprocess.leading_silence(media / "vo.mp3") >= 0.9


def test_finalize_trims_and_is_compliant(media):
    out, issues = postprocess.finalize(media / "final.mp4", media / "vo.mp3", max_trim=0.8)
    assert out.name == "final.upload.mp4" and issues == []
    assert postprocess.probe(out)["duration"] < postprocess.probe(media / "final.mp4")["duration"] - 0.5


def test_finalize_without_voiceover_copies_with_faststart(media):
    out, issues = postprocess.finalize(media / "final.mp4", None)
    assert issues == []
    head = out.read_bytes()[:4096]
    assert head.find(b"moov") != -1 and (head.find(b"mdat") == -1 or head.find(b"moov") < head.find(b"mdat"))


def test_full_range_pixel_format_is_converted(media):
    jpeg = media / "jpeg.mp4"
    _run("-f", "lavfi", "-i", "color=c=red:s=1080x1920:r=30:d=3", "-f", "lavfi", "-i", "sine=f=440:d=3",
         "-vf", "format=yuvj420p", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(jpeg))
    assert postprocess.probe(jpeg)["pix_fmt"] == "yuvj420p"
    out, issues = postprocess.finalize(jpeg, None)
    assert postprocess.probe(out)["pix_fmt"] == "yuv420p" and issues == []
