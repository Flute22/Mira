"""Your words as you say them in talk mode, on your own computer (for browsers like Brave that can't do it).

The free faster-whisper models in the live-captions project (see speech.py) are kept loaded in one helper
process while you talk: a small one writes the words as you speak, the big one reads the finished sentence
again. The helper closes after a few quiet minutes, which frees the graphics memory. No sound is saved and
nothing leaves the PC.
"""
from __future__ import annotations

import sys

if __name__ == "__main__":
    del sys.path[0]          # run as a file: don't let mira/http.py stand in for Python's own http

import importlib.util
import json
import os
import subprocess
import threading
from pathlib import Path
from typing import Any

IDLE_SECONDS = 180
MAX_BYTES = 30 * 16000 * 2          # 30 s of 16 kHz, 16-bit, one channel


class Listener:
    """One helper process, one request at a time."""

    def __init__(self, command: list[str] | None = None) -> None:
        self.command = command                 # tests swap in a small stand-in
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.idle: threading.Timer | None = None

    def _start(self) -> subprocess.Popen:
        env = {**os.environ, "HF_HUB_OFFLINE": "1", "PYTHONUTF8": "1"}
        command = self.command
        if not command:
            from .speech import borrowed
            found = borrowed()
            if not found:
                raise RuntimeError("Mira can't hear on this computer: the live-captions speech model isn't there.")
            python, models = found
            command, env["HF_HOME"] = [str(python), str(Path(__file__).resolve())], str(models)
        return subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env=env)

    def hear(self, sound: bytes, final: bool) -> str:
        """The words in `sound` (16 kHz 16-bit mono). Empty sound only loads the models."""
        if len(sound) > MAX_BYTES or len(sound) % 2:
            raise ValueError("That piece of sound is too long or broken.")
        with self.lock:
            if self.idle:
                self.idle.cancel()
            if not self.proc or self.proc.poll() is not None:
                self.proc = self._start()
            proc = self.proc
            guard = threading.Timer(90, proc.kill)          # a stuck model must not hang Mira
            guard.start()
            try:
                proc.stdin.write(f"{int(final)} {len(sound)}\n".encode() + sound)
                proc.stdin.flush()
                answer = json.loads(proc.stdout.readline())
            except (OSError, ValueError) as exc:
                self._stop()
                raise RuntimeError("The speech model stopped. Press the mic again.") from exc
            finally:
                guard.cancel()
            self.idle = threading.Timer(IDLE_SECONDS, self.close)
            self.idle.daemon = True
            self.idle.start()
        if answer.get("error"):
            raise RuntimeError("The speech model couldn't start: " + str(answer["error"])[:200])
        return str(answer.get("text", ""))

    def _stop(self) -> None:
        if self.proc:
            self.proc.kill()
            self.proc = None

    def close(self) -> None:
        with self.lock:
            self._stop()


def _serve() -> None:
    """The helper: reads "final size" then that much sound, answers one JSON line each time."""
    for spec in ("nvidia.cublas", "nvidia.cudnn"):
        try:
            found = importlib.util.find_spec(spec)
        except (ImportError, ValueError):
            continue
        for place in (found.submodule_search_locations or []) if found else []:
            if (Path(place) / "bin").is_dir():
                os.environ["PATH"] = str(Path(place) / "bin") + os.pathsep + os.environ.get("PATH", "")
    models: dict[bool, Any] = {}
    failed = ""
    try:
        import numpy as np
        from faster_whisper import WhisperModel
        try:
            models = {False: WhisperModel("small", device="cuda", compute_type="int8_float16"),
                      True: WhisperModel("large-v3-turbo", device="cuda", compute_type="int8_float16")}
            list(models[True].transcribe(np.zeros(16000, np.float32), language="en")[0])
        except Exception:  # noqa: BLE001 - no graphics card (or it is full): the processor, smaller models
            models = {False: WhisperModel("base", device="cpu", compute_type="int8"),
                      True: WhisperModel("small", device="cpu", compute_type="int8")}
    except Exception as exc:  # noqa: BLE001
        failed = f"{type(exc).__name__}: {exc}"
    language = "en"
    source, out = sys.stdin.buffer, sys.stdout
    while head := source.readline():
        final, size = (int(n) for n in head.split())
        raw = source.read(size)
        try:
            text = ""
            if failed:
                raise RuntimeError(failed)
            if raw:
                sound = np.frombuffer(raw, np.int16).astype(np.float32) / 32768
                if final:                       # English or Hindi, whichever this sounds more like
                    chances = dict(models[True].detect_language(sound)[2])
                    language = "hi" if chances.get("hi", 0) > chances.get("en", 0) else "en"
                segments, _ = models[bool(final)].transcribe(
                    sound, language=language, beam_size=1, vad_filter=True, without_timestamps=True,
                    condition_on_previous_text=False)
                text = " ".join(s.text.strip() for s in segments).strip()
                if final:
                    language = "en"
            out.write(json.dumps({"text": text}) + "\n")
        except Exception as exc:  # noqa: BLE001 - say it, keep serving
            out.write(json.dumps({"error": f"{type(exc).__name__}: {exc}"}) + "\n")
        out.flush()


if __name__ == "__main__":
    _serve()
