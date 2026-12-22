"""Speech analysis of the ORIGINAL recording: what was really said, word by word.

Transcribes the original (never the approved script) with word times and confidence, groups the words into
sentences, measures every pause, and listens to the sound itself for things Whisper tends to hide: breaths and
hesitation sounds ("uhh") that were not written down. Speakers: one voice is assumed (a presenter recording);
separating several voices needs pyannote, whose models are gated behind a sign-in, so it is not used.

Free and local: faster-whisper (MIT) with its built-in Silero VAD (MIT), via mira/speech.py.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import speech

RATE, STEP = 16000, 160            # analysis sound: 16 kHz, one measure per 10 ms
SENTENCE_END = (".", "?", "!", "…")


@dataclass
class Word:
    idx: int
    start: float
    end: float
    text: str
    prob: float | None = None
    sentence: int = 0

    @property
    def norm(self) -> str:
        return re.sub(r"[^\w'-]+", "", self.text.lower()).strip("-'") or self.text.lower()

    @property
    def punct_after(self) -> str:
        m = re.search(r"[,.;:!?…\-—]+$", self.text)
        return m.group() if m else ""


@dataclass
class Pause:
    after: int                    # index of the word before it (-1: before the first word)
    start: float
    end: float
    kind: str                     # sentence | clause | mid | edge
    breath: tuple[float, float] | None = None
    hesitation: tuple[float, float] | None = None     # a voiced sound nobody wrote down

    @property
    def length(self) -> float:
        return self.end - self.start


@dataclass
class Transcript:
    words: list[Word]
    sentences: list[tuple[int, int]]          # (first word, last word)
    pauses: list[Pause]
    duration: float
    language: str
    engine: str = "faster-whisper"
    source: str = "original recording"        # never the approved script
    speakers: str = "single speaker assumed"
    noise_floor: float = 0.0
    speech_level: float = 0.0
    notes: list[str] = field(default_factory=list)
    rms: Any = field(default=None, repr=False)      # loudness every 10 ms, for snapping cuts to quiet moments

    def text(self, a: int = 0, b: int | None = None) -> str:
        return " ".join(w.text for w in self.words[a:b])

    def sentence_text(self, n: int) -> str:
        a, b = self.sentences[n]
        return self.text(a, b + 1)

    def to_dict(self) -> dict[str, Any]:
        return {"source": self.source, "engine": self.engine, "language": self.language, "speakers": self.speakers,
                "duration": self.duration, "noise_floor": self.noise_floor, "speech_level": self.speech_level,
                "words": [asdict(w) for w in self.words], "sentences": self.sentences,
                "pauses": [{**asdict(p), "length": round(p.length, 3)} for p in self.pauses], "notes": self.notes}


# ------------------------------------------------------------------ the sound itself

def load_sound(path: Path) -> Any:
    """16 kHz mono samples as a numpy array (None when numpy or FFmpeg is missing)."""
    try:
        import numpy as np
    except ImportError:
        return None
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    done = subprocess.run([ffmpeg, "-v", "error", "-i", str(path), "-vn", "-af", "aresample=16000:first_pts=0",
                           "-ac", "1", "-f", "f32le", "-"], capture_output=True, timeout=600)
    return np.frombuffer(done.stdout, np.float32) if done.returncode == 0 and done.stdout else None


def measures(sound: Any) -> tuple[Any, Any]:
    """(loudness, zero-crossing rate) for every 10 ms."""
    import numpy as np
    n = len(sound) // STEP
    frames = sound[:n * STEP].reshape(n, STEP)
    rms = np.sqrt(np.mean(frames ** 2, axis=1))
    zcr = np.mean(np.abs(np.diff(np.signbit(frames).astype(np.int8), axis=1)), axis=1)
    return rms, zcr


def _spans(mask: Any, min_frames: int) -> list[tuple[int, int]]:
    out, start = [], None
    for i, on in enumerate(list(mask) + [False]):
        if on and start is None:
            start = i
        elif not on and start is not None:
            if i - start >= min_frames:
                out.append((start, i))
            start = None
    return out


def listen_in_gap(rms: Any, zcr: Any, a: float, b: float, floor: float, level: float):
    """(breath, hesitation) inside a gap between two words: each (start, end) in seconds or None.
    A breath is soft and hissy (many zero crossings); a hesitation is loud-ish and voiced (few)."""
    import numpy as np
    i, j = int(a * 100), min(int(b * 100), len(rms))
    if j - i < 8:
        return None, None
    r, z = rms[i:j], zcr[i:j]
    active = r > max(floor * 2.5, level * 0.05)
    breath = hesit = None
    for s, e in _spans(active, 12):
        loud = float(np.median(r[s:e]))
        hissy = float(np.median(z[s:e])) > 0.12
        if hissy and loud < level * 0.35 and e - s <= 70 and breath is None:
            breath = (round(a + s / 100, 3), round(a + e / 100, 3))
        elif not hissy and loud >= level * 0.25 and 15 <= e - s <= 100 and hesit is None:
            hesit = (round(a + s / 100, 3), round(a + e / 100, 3))
    return breath, hesit


# ------------------------------------------------------------------ the transcript

def build(raw: list, duration: float, language: str, sound: Any = None, engine: str = "faster-whisper") -> Transcript:
    """Words (start, end, text[, probability]) -> sentences, pauses and sound measures."""
    words = [Word(i, float(w[0]), float(w[1]), str(w[2]), float(w[3]) if len(w) > 3 and w[3] is not None else None)
             for i, w in enumerate(raw)]
    for i in range(1, len(words)):                       # Whisper timings can touch or cross by a few ms
        if words[i].start < words[i - 1].end:
            mid = (words[i].start + words[i - 1].end) / 2
            words[i - 1].end = words[i].start = round(mid, 3)
    sentences, first, n = [], 0, 0
    for w in words:
        w.sentence = n
        if w.text.rstrip("\"')").endswith(SENTENCE_END) or w.idx == len(words) - 1:
            sentences.append((first, w.idx))
            first, n = w.idx + 1, n + 1
    rms = zcr = None
    floor = level = 0.0
    if sound is not None and len(sound) >= STEP * 20:
        import numpy as np
        rms, zcr = measures(sound)
        floor = float(np.percentile(rms, 10))
        level = float(np.percentile(rms, 90))
    pauses: list[Pause] = []
    for i in range(-1, len(words)):
        a = words[i].end if i >= 0 else 0.0
        b = words[i + 1].start if i + 1 < len(words) else duration
        if b - a < 0.02:
            continue
        if i < 0 or i + 1 >= len(words):
            kind = "edge"
        elif words[i].text.rstrip("\"')").endswith(SENTENCE_END):
            kind = "sentence"
        elif words[i].punct_after:
            kind = "clause"
        else:
            kind = "mid"
        breath = hesit = None
        if rms is not None and b - a >= 0.2:
            breath, hesit = listen_in_gap(rms, zcr, a, b, floor, level)
        pauses.append(Pause(i, round(a, 3), round(b, 3), kind, breath, hesit))
    t = Transcript(words, sentences, pauses, duration, language, engine, noise_floor=round(floor, 5),
                   speech_level=round(level, 5), rms=rms)
    if any(w.prob is None for w in words):
        t.notes.append("word confidence not available from this recogniser")
    return t


def analyze(path: Path, duration: float, language: str = "english", *,
            words_fn: Callable[..., list | None] | None = None, sound: Any = None) -> Transcript | None:
    """Transcribe the original recording. None means no speech recogniser could run (the caller must say so and
    use the plain silence-based edit, with captions that need review; it must never substitute the script)."""
    fn = words_fn or speech.words
    try:
        raw = fn(path, language, True)
    except TypeError:
        raw = fn(path, language)
    except Exception:                       # recogniser failure never stops the edit
        return None
    if not raw:
        return None
    if sound is None:
        sound = load_sound(path)
    return build(raw, duration, language, sound)
