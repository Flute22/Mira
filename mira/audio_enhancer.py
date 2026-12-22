"""Cleaner, natural-sounding speech, written to a NEW file; the original recording is never changed.

Steps (all FFmpeg filters, free): rumble filter, hum notch (50/60 Hz and harmonics, only when a hum is measured),
adaptive noise reduction (strength follows the measured noise floor), gentle clarity EQ, optional light compression,
and a peak limiter. Loudness is set later, once, on the finished edit. Afterwards the result is checked: if the
voice level moved too far or the sound clips, the cleaned file is thrown away and the original sound is used.
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import speech_analyzer


@dataclass
class AudioReport:
    used: bool
    path: Path | None
    steps: list[str] = field(default_factory=list)
    hum_hz: int | None = None
    noise_floor_db_before: float | None = None
    noise_floor_db_after: float | None = None
    voice_db_before: float | None = None
    voice_db_after: float | None = None
    peak_after: float | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = {k: v for k, v in self.__dict__.items() if k != "path"}
        d["path"] = str(self.path) if self.path else None
        return d


def _db(x: float) -> float:
    import math
    return round(20 * math.log10(max(x, 1e-6)), 1)


def measure(sound: Any) -> dict[str, float]:
    """Noise floor (quietest 10% of 10 ms blocks) and voice level (loudest 10%), in dBFS."""
    import numpy as np
    rms, _ = speech_analyzer.measures(sound)
    return {"noise": _db(float(np.percentile(rms, 10))), "voice": _db(float(np.percentile(rms, 90))),
            "peak": float(np.max(np.abs(sound)))}


def find_hum(sound: Any, rate: int = 16000) -> int | None:
    """50 or 60 Hz mains hum, if the quiet parts of the recording contain a clear spike there."""
    import numpy as np
    rms, _ = speech_analyzer.measures(sound)
    step = speech_analyzer.STEP
    quiet = rms <= np.percentile(rms, 10) * 1.6
    power, n = None, 0
    for a, b in speech_analyzer._spans(quiet, 20):               # each calm stretch of at least 0.3 s on its own
        seg = sound[a * step:b * step]
        spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)), n=rate)) ** 2      # 1 Hz resolution
        power = spec if power is None else power + spec
        n += 1
    if not n:
        return None
    spec = np.sqrt(power / n)
    freqs = np.fft.rfftfreq(rate, 1 / rate)
    best = None
    for f in (50, 60):
        at = spec[(freqs > f - 1.5) & (freqs < f + 1.5)].max()
        around = np.median(spec[((freqs > f - 20) & (freqs < f - 5)) | ((freqs > f + 5) & (freqs < f + 20))])
        ratio = at / max(around, 1e-9)
        if ratio > 6 and (best is None or ratio > best[1]):
            best = (f, ratio)
    return best[0] if best else None


def chain(hum: int | None, noise_db: float, compress: bool, strength: float = 1.0) -> list[str]:
    nr = round(min(18.0, max(6.0, (noise_db + 70) * 0.5)) * strength, 1)      # a noisier room gets more reduction
    nf = max(-75.0, min(-30.0, noise_db - 3))
    f = ["highpass=f=75"]
    if hum:
        f += [f"bandreject=f={hum * k}:width_type=q:w=40" for k in (1, 2, 3)]
    f += [f"afftdn=nr={nr}:nf={nf:.0f}:tn=1:nt=w",
          "equalizer=f=250:t=q:w=1:g=-1.5",              # a little less boxiness
          "equalizer=f=3200:t=q:w=0.9:g=2.0",            # a little more presence
          "equalizer=f=7500:t=h:w=2000:g=-1.0"]          # tame harsh hiss
    if compress:
        f.append("acompressor=threshold=-22dB:ratio=2.2:attack=20:release=250:makeup=2")
    f.append("alimiter=limit=0.89:level=disabled")
    return f


def enhance(src: Path, dst: Path, *, compress: bool = False, strength: float = 1.0) -> AudioReport:
    """Write a cleaned copy of src's sound to dst (wav, 48 kHz, same clock as the original: time 0 is time 0)."""
    ffmpeg = shutil.which("ffmpeg")
    sound = speech_analyzer.load_sound(src)
    if not ffmpeg or sound is None or len(sound) < 16000:
        return AudioReport(False, None, notes=["sound could not be analysed; original sound kept"])
    before = measure(sound)
    hum = find_hum(sound)
    filters = chain(hum, before["noise"], compress, strength)
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = [ffmpeg, "-v", "error", "-y", "-i", str(src), "-vn", "-af",
           "aresample=48000:first_pts=0," + ",".join(filters), "-ar", "48000", "-c:a", "pcm_s16le", str(dst)]
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    if done.returncode or not dst.is_file():
        return AudioReport(False, None, notes=[f"enhancement failed ({done.stderr[-120:].strip()}); original sound kept"])
    after_sound = speech_analyzer.load_sound(dst)
    if after_sound is None:
        return AudioReport(False, None, notes=["result could not be read; original sound kept"])
    after = measure(after_sound)
    rep = AudioReport(True, dst, steps=[f.split("=")[0] for f in filters], hum_hz=hum,
                      noise_floor_db_before=before["noise"], noise_floor_db_after=after["noise"],
                      voice_db_before=before["voice"], voice_db_after=after["voice"], peak_after=round(after["peak"], 3))
    if abs(after["voice"] - before["voice"]) > 4.0:
        dst.unlink(missing_ok=True)
        return AudioReport(False, None, notes=[f"the voice level moved {after['voice'] - before['voice']:+.1f} dB, which would "
                                               "not sound natural; original sound kept"])
    if after["peak"] >= 0.999:
        dst.unlink(missing_ok=True)
        return AudioReport(False, None, notes=["the cleaned sound would clip; original sound kept"])
    if after["noise"] > before["noise"] + 1:
        rep.notes.append("noise was not reduced")
    return rep
