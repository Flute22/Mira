"""When each word is said, so the subtitles follow your voice.

Uses faster-whisper, free and on your own computer. If Mira's own Python doesn't have it, it borrows the one in
your live-captions project (next to the Mira folder, or MIRA_SPEECH_DIR): that project's Python runs this very file
and prints the words. Nothing is downloaded and nothing leaves the PC.
"""
from __future__ import annotations

import sys

if __name__ == "__main__":
    del sys.path[0]          # run as a file: don't let mira/http.py stand in for Python's own http

import difflib
import importlib.util
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

LANGUAGES = {"english": "en", "hindi": "hi"}


class Line(str):
    """A subtitle line that remembers when each of its words is said (`.times`, seconds)."""

    times: list[tuple[float, float]]


def line(words: list) -> tuple[float, float, str]:
    """(start, end, Line) from [(start, end, word), ...]."""
    text = Line(" ".join(w for _, _, w in words))
    text.times = [(a, b) for a, b, _ in words]
    return words[0][0], words[-1][1], text


def spell(cues: list, script: str) -> list:
    """Where you said a word of the script and it was only heard slightly wrong (a name, say), use the script's
    spelling. Words you made up on the spot stay as heard; the timing never changes."""
    def bare(word: str) -> str:
        return re.sub(r"\W+", "", word).lower()

    heard = [w for _, _, text in cues for w in text.split()]
    written = script.split()
    fixed = list(heard)
    matcher = difflib.SequenceMatcher(None, [bare(w) for w in heard], [bare(w) for w in written], autojunk=False)
    for tag, a, b, c, d in matcher.get_opcodes():
        if tag == "replace" and b - a == d - c:
            for i, j in zip(range(a, b), range(c, d)):
                if difflib.SequenceMatcher(None, bare(heard[i]), bare(written[j])).ratio() >= 0.6:
                    tail = re.search(r"\W*$", heard[i]).group()
                    fixed[i] = re.sub(r"\W+$", "", written[j]) + tail
    # names you said out of the script's order (after starting a line again, say)
    names = {bare(w): re.sub(r"\W+$", "", w) for w in written if w[:1].isupper() and len(bare(w)) > 3}
    for i, word in enumerate(fixed):
        if word[:1].isupper() and len(bare(word)) > 3 and bare(word) not in {bare(w) for w in written}:
            close = difflib.get_close_matches(bare(word), names, n=1, cutoff=0.65)
            if close:
                fixed[i] = names[close[0]] + re.search(r"\W*$", word).group()
    out, at = [], 0
    for start, end, text in cues:
        count = len(text.split())
        new = Line(" ".join(fixed[at:at + count]))
        new.times = getattr(text, "times", [])
        out.append((start, end, new))
        at += count
    return out


def times(start: float, end: float, text: str) -> list[tuple[float, float]]:
    """When each word of a subtitle line is on. A word stays until the next begins, so nothing blinks.
    A line without real timings (no speech recognition) shares its time equally."""
    count = len(text.split())
    real = getattr(text, "times", None)
    if real and len(real) == count:
        starts = [a for a, _ in real]
        return list(zip(starts, starts[1:] + [end]))
    return [(start + (end - start) * i / count, start + (end - start) * (i + 1) / count) for i in range(count)]


def borrowed() -> tuple[Path, Path] | None:
    """(Python, models folder) of the live-captions project, if it is there."""
    home = Path(os.environ.get("MIRA_SPEECH_DIR") or Path(__file__).resolve().parents[2] / "live-captions")
    python = home / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    return (python, home / "models") if python.is_file() and (home / "models" / "hub").is_dir() else None


def words(path: Path, language: str, detail: bool = False) -> list | None:
    """[(start, end, word), ...], or None when there is no speech recognition on this computer.
    detail=True also gives each word's confidence: (start, end, word, probability) and asks Whisper to keep
    "um" and "uh" in the text (so the editor can find them) instead of tidying them away."""
    code = "auto" if language == "auto" else LANGUAGES.get(language.lower(), language.lower()[:2])
    if importlib.util.find_spec("faster_whisper"):
        return _listen(str(path), code, detail)
    found = borrowed()
    if not found:
        return None
    python, models = found
    done = subprocess.run([str(python), str(Path(__file__).resolve()), str(path), code, *(["detail"] if detail else [])],
                          capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=1800,
                          env={**os.environ, "HF_HOME": str(models), "HF_HUB_OFFLINE": "1", "PYTHONUTF8": "1"})
    if done.returncode:
        raise RuntimeError(f"Speech recognition failed: {done.stderr.strip()[-300:]}")
    return [tuple(w) for w in json.loads(done.stdout.strip().splitlines()[-1])]


# Whisper normally drops hesitations; a prompt that contains some makes it write them down.
DISFLUENT_PROMPT = "Umm, let me think, like, hmm... Okay, so, uh, I I mean, you know, we went to the, we went to the shop."


def _listen(path: str, language: str, detail: bool = False) -> list:
    """The best model that works here: the graphics card first, then the processor."""
    for spec in ("nvidia.cublas", "nvidia.cudnn"):
        try:
            found = importlib.util.find_spec(spec)
        except (ImportError, ValueError):
            continue
        for place in (found.submodule_search_locations or []) if found else []:
            bin_dir = Path(place) / "bin"
            if bin_dir.is_dir():
                os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
    import numpy as np
    from faster_whisper import WhisperModel

    # ffmpeg reads the sound: the audio library that comes with faster-whisper fails on some versions
    raw = subprocess.run([shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-i", path, "-vn", "-af",
                          "aresample=16000:first_pts=0", "-ac", "1", "-f", "f32le", "-"], capture_output=True, check=True).stdout
    sound = np.frombuffer(raw, np.float32)
    error: Exception | None = None
    for model, device, compute in (("large-v3-turbo", "cuda", "int8_float16"), ("small", "cpu", "int8")):
        try:
            segments, _ = WhisperModel(model, device=device, compute_type=compute).transcribe(
                sound, language=None if language == "auto" else language, word_timestamps=True, vad_filter=True, condition_on_previous_text=False,
                initial_prompt=DISFLUENT_PROMPT if detail and language in ("en", "auto") else None)
            words: list = []
            for w in (w for seg in segments for w in (seg.words or []) if w.word.strip()):
                prob = round(float(getattr(w, "probability", 1.0)), 3)
                if words and not w.word.startswith(" "):                   # "entry" + "-level" is one word
                    words[-1] = (words[-1][0], round(w.end, 3), words[-1][2] + w.word.strip(), min(words[-1][3], prob))
                else:
                    words.append((round(w.start, 3), round(w.end, 3), w.word.strip(), prob))
            words = _to_the_voice(np, words, sound)
            return words if detail else [w[:3] for w in words]
        except Exception as exc:  # noqa: BLE001 - driver, memory, missing model: try the next one
            error = exc
    raise RuntimeError(f"No usable speech model: {error}")


def _to_the_voice(np, words: list, sound):   # type: ignore[no-untyped-def]
    """After a pause Whisper often starts a word early: move such a start to where your voice is actually heard."""
    step = 320                                                             # 20 ms at 16 kHz
    loud = np.sqrt(np.mean(sound[:len(sound) // step * step].reshape(-1, step) ** 2, axis=1))
    if not len(loud):
        return words
    quiet = 0.1 * float(np.percentile(loud, 95))
    out = []
    for start, end, word, *more in words:
        k, last = int(start * 50), min(int((end - 0.1) * 50), len(loud))
        while k < last and loud[k] < quiet:
            k += 1
        out.append((round(max(start, k / 50), 3), end, word, *more))
    return out


if __name__ == "__main__":
    print(json.dumps(_listen(sys.argv[1], sys.argv[2], len(sys.argv) > 3 and sys.argv[3] == "detail")))
