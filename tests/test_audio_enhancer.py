"""Phase 5a: audio enhancement keeps the original untouched and sounds natural."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from conftest import needs_ffmpeg
from mira import audio_enhancer as ae
from mira import speech_analyzer as sa
from mira.agents import agent5_video_production as a5


def noisy_voice(path: Path, hum: int = 60) -> Path:
    """Voice-like bursts over a hiss and a mains hum, as a video file."""
    expr = ("(0.2*sin(2*PI*230*t)+0.1*sin(2*PI*690*t))*(0.6+0.4*sin(2*PI*3*t))*between(mod(t,2),0,1.4)"       # 'speech' for 1.4 s of every 2
            f"+0.03*sin(2*PI*{hum}*t)+0.03*sin(2*PI*{hum * 2}*t)")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=320x240:r=30:d=8",
                    "-f", "lavfi", "-i", f"aevalsrc='{expr}':s=48000:d=8", "-f", "lavfi", "-i", "anoisesrc=d=8:c=white:a=0.02:r=48000",
                    "-filter_complex", "[1:a][2:a]amix=inputs=2:normalize=0[a]", "-map", "0:v", "-map", "[a]", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-shortest", str(path)], check=True)
    return path


def band_db(sound, lo: float, hi: float) -> float:
    import numpy as np
    n = len(sound)
    spec = np.abs(np.fft.rfft(sound * np.hanning(n))) / n
    f = np.fft.rfftfreq(n, 1 / 16000)
    return 20 * np.log10(spec[(f >= lo) & (f <= hi)].max() + 1e-12)


@needs_ffmpeg
def test_hum_and_noise_are_reduced_voice_kept_original_untouched(tmp_path):
    np = pytest.importorskip("numpy")
    src = noisy_voice(tmp_path / "noisy.mp4")
    sha = a5.file_sha256(src)
    rep = ae.enhance(src, tmp_path / "clean.wav")
    assert rep.used and rep.hum_hz == 60 and "bandreject" in rep.steps and "afftdn" in rep.steps
    assert rep.noise_floor_db_after < rep.noise_floor_db_before - 3
    assert abs(rep.voice_db_after - rep.voice_db_before) < 3                       # the voice was not squashed or boosted
    assert a5.file_sha256(src) == sha                                              # the original is never touched
    assert rep.path.suffix == ".wav" and rep.path != src                            # stored separately
    quiet_before = sa.load_sound(src)[int(1.5 * 16000):int(1.95 * 16000)]
    quiet_after = sa.load_sound(rep.path)[int(1.5 * 16000):int(1.95 * 16000)]
    assert band_db(quiet_after, 55, 65) < band_db(quiet_before, 55, 65) - 10        # the 60 Hz hum is gone from quiet parts


@needs_ffmpeg
def test_clean_recording_is_not_hum_filtered_and_unreadable_audio_keeps_original(tmp_path):
    pytest.importorskip("numpy")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=320x240:d=4",
                    "-f", "lavfi", "-i", "aevalsrc='0.3*sin(2*PI*200*t)*between(mod(t,2),0,1.4)':s=48000:d=4", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(tmp_path / "clean_in.mp4")], check=True)
    rep = ae.enhance(tmp_path / "clean_in.mp4", tmp_path / "out.wav")
    assert rep.hum_hz is None
    silent = ae.enhance(tmp_path / "missing.mp4", tmp_path / "x.wav")
    assert not silent.used and silent.notes and silent.path is None
