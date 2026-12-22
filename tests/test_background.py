"""Phase 5b: background replacement with a safe fallback. The person mask is injected so these tests are exact."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from conftest import needs_ffmpeg
from mira import background_engine as be

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")


def clip(path: Path, seconds: int = 2) -> Path:
    """A red 'person' (an ellipse) in front of a green room, with sound."""
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"color=c=0x2a9d3a:s=360x640:r=30:d={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=300:duration={seconds}",
                    "-vf", "drawbox=x=110:y=170:w=140:h=300:color=0xcc2222:t=fill", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-shortest", str(path)], check=True)
    return path


def truth(rgb, stamp):
    """A perfect-ish mask: the red block, slightly soft."""
    m = ((rgb[..., 0] > 150) & (rgb[..., 1] < 90)).astype(np.float32)
    return cv2.GaussianBlur(m, (0, 0), 1.0)


@needs_ffmpeg
def test_background_is_replaced_and_person_is_kept(tmp_path):
    src = clip(tmp_path / "in.mp4")
    rep = be.process(src, tmp_path / "out.mp4", "studio", segmenter=truth)
    assert rep.used and rep.frames >= 55 and 0.1 < rep.coverage_mean < 0.4 and rep.flicker < 0.02
    cap = cv2.VideoCapture(str(tmp_path / "out.mp4"))
    cap.set(cv2.CAP_PROP_POS_FRAMES, 30)
    ok, frame = cap.read()
    assert ok
    person, room = frame[320, 180], frame[40, 30]                                   # BGR
    assert person[2] > 150 and person[1] < 90                                       # still red
    assert not (room[1] > 120 and room[0] < 90 and room[2] < 90)                    # no longer the green room
    sound = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(tmp_path / "out.mp4")],
                           capture_output=True, text=True).stdout
    assert "audio" in sound                                                         # the voice came along


@needs_ffmpeg
@pytest.mark.parametrize("mode", ["blur", "subtle_blur", "gradient", "image"])
def test_other_modes_work(tmp_path, mode):
    src = clip(tmp_path / "in.mp4", 1)
    pic = tmp_path / "bg.png"
    cv2.imwrite(str(pic), np.full((100, 200, 3), (200, 120, 40), np.uint8))
    rep = be.process(src, tmp_path / f"{mode}.mp4", mode, segmenter=truth, background=pic if mode == "image" else None)
    assert rep.used and (tmp_path / f"{mode}.mp4").is_file()


@needs_ffmpeg
def test_poor_segmentation_falls_back_to_the_original(tmp_path):
    src = clip(tmp_path / "in.mp4", 1)
    rep = be.process(src, tmp_path / "empty.mp4", "blur", segmenter=lambda rgb, t: np.zeros(rgb.shape[:2], np.float32))
    assert not rep.used and "not found" in rep.reason and not (tmp_path / "empty.mp4").exists()
    unstable = lambda rgb, t: truth(rgb, t) * (1.0 if (t // 33) % 2 == 0 else 0.15)          # the mask comes and goes
    rep = be.process(src, tmp_path / "flicker.mp4", "blur", segmenter=unstable)
    assert not rep.used and "flicker" in rep.reason
    full = be.process(src, tmp_path / "full.mp4", "blur", segmenter=lambda rgb, t: np.ones(rgb.shape[:2], np.float32))
    assert not full.used and "nearly the whole picture" in full.reason


@needs_ffmpeg
def test_missing_models_or_background_file_never_crash(tmp_path):
    src = clip(tmp_path / "in.mp4", 1)
    assert not be.process(src, tmp_path / "a.mp4", "blur", models=tmp_path / "nowhere").used
    assert not be.process(src, tmp_path / "b.mp4", "image", segmenter=truth, background=tmp_path / "missing.png").used
    assert not be.process(src, tmp_path / "c.mp4", "original").used
    with pytest.raises(ValueError):
        be.process(src, tmp_path / "d.mp4", "hologram", segmenter=truth)


@needs_ffmpeg
def test_mask_follows_a_moving_person_without_lag(tmp_path):
    """The smoothing must not smear: when the person moves, the new frame's mask moves with them."""
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=0x2a9d3a:s=360x640:r=30:d=2",
                    "-f", "lavfi", "-i", "color=c=0xcc2222:s=140x300:r=30:d=2", "-filter_complex", "[0][1]overlay=x='20+150*t':y=170",
                    "-pix_fmt", "yuv420p", str(tmp_path / "move.mp4")], check=True)
    out = tmp_path / "moved.mp4"
    assert be.process(tmp_path / "move.mp4", out, "gradient", segmenter=truth).used
    cap = cv2.VideoCapture(str(out))
    cap.set(cv2.CAP_PROP_POS_FRAMES, 50)
    ok, frame = cap.read()
    x = 20 + 150 * (50 / 30)
    assert frame[320, int(x + 70)][2] > 150                                          # the person is where they really are
    assert frame[320, int(x - 40)][2] < 120                                          # and nothing red trails behind them
