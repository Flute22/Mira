"""Free voice that runs on your own computer (Kokoro, Apache 2.0 licence). No account, no key, no cost.

    python _tools/voice.py --setup                 download the voice once (about 350 MB)
    python _tools/voice.py "Some words" out.wav [--voice af_heart]
"""
import argparse, hashlib, json, os, sys, urllib.request
from pathlib import Path
import numpy as np

HERE = Path(__file__).resolve().parent
MODEL = Path(os.environ.get("SOULNITY_VOICE_DIR", HERE / "voice-model"))
BASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
FILES = {"kokoro-v1.0.onnx": "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5", "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d"}
RATE = 24000
_engine = None


def settings():
    return json.loads((HERE.parent / "_shared" / "settings.json").read_text(encoding="utf-8"))


def setup():
    MODEL.mkdir(parents=True, exist_ok=True)
    for name, want in FILES.items():
        path = MODEL / name
        if not path.is_file():
            print("downloading", name)
            part = path.with_suffix(".part")
            urllib.request.urlretrieve(BASE + name, part)
            part.replace(path)
        h = hashlib.sha256()
        with path.open("rb") as f:
            while block := f.read(1 << 20):
                h.update(block)
        if h.hexdigest() != want:
            sys.exit(f"{name} is damaged or changed. Delete it and run --setup again.")
    print("voice ready in", MODEL)


def speak(text, voice=None, speed=None):
    """Returns the sound as numbers from -1 to 1, at 24000 per second."""
    global _engine
    cfg = settings()
    voice, speed = voice or cfg["voice"], speed or cfg["voice_speed"]
    if _engine is None:
        if not all((MODEL / n).is_file() for n in FILES):
            sys.exit("The voice is not here yet. Run: python _tools/voice.py --setup")
        from kokoro_onnx import Kokoro
        _engine = Kokoro(str(MODEL / "kokoro-v1.0.onnx"), str(MODEL / "voices-v1.0.bin"))
    lang = {"a": "en-us", "b": "en-gb"}.get(voice[0], "en-us")
    sound, rate = _engine.create(text, voice=voice, speed=speed, lang=lang)
    if rate != RATE:
        raise RuntimeError(f"unexpected sound rate {rate}")
    sound = np.asarray(sound, np.float32).reshape(-1)
    loud = np.flatnonzero(np.abs(sound) > .01)
    return sound[max(0, loud[0] - 1200):loud[-1] + 2400] if len(loud) else sound


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("text", nargs="?")
    ap.add_argument("out", nargs="?")
    ap.add_argument("--voice")
    ap.add_argument("--setup", action="store_true")
    a = ap.parse_args()
    if a.setup:
        setup()
    elif a.text and a.out:
        import soundfile
        soundfile.write(a.out, speak(a.text, a.voice), RATE)
    else:
        ap.print_help()
