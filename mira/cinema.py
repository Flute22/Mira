"""The cinematic reel: warm soft light on you, a dimmed room, and pictures that follow what you say.

    build()   picks the moments and their pictures (one model call to plan, one to choose from thumbnails)
    plan()    turns them into scenes and captions, in frames
    render()  relights your recording frame by frame, then Remotion lays the scenes over it

Only picture search words go to Pixabay, and only Pixabay thumbnails go to the model. Your video never leaves.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import shutil
import subprocess
import tempfile
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from . import pictures, speech
from .http import request

log = logging.getLogger("mira.cinema")
W, H, FPS = 1080, 1920, 30
VIDEO_DIR = Path(__file__).resolve().parents[1] / "video"
CYCLE = ("cards", "paper", "art", "cards", "talk")
WANT = {"cards": 3, "paper": 1, "art": 1, "talk": 0, "source": 0}


# ------------------------------------------------------------------ which pictures

def kinds(shots: list[dict[str, Any]]) -> list[str]:
    out, i = [], 0
    for n, shot in enumerate(shots):
        if shot.get("proof") and n:
            out.append("source")
        else:
            out.append(CYCLE[i % len(CYCLE)])
            i += 1
    return out


def _searches(model: Any, shots: list[dict[str, Any]], note: str = "") -> list[dict[str, Any]]:
    lines = "\n".join(f"{i + 1}. ({s['kind']}, needs {WANT[s['kind']]}) {s['words']}" + pictures.show_hint(s)
                      for i, s in enumerate(shots))
    prompt = ("You are the art director of a short, beautiful video. These are its moments, in order. For every "
              "moment give the pictures it needs as stock picture searches (2 or 3 plain English words each), one "
              "search per picture, each showing something a viewer instantly connects with those exact words: a "
              "person doing something, a place, an object, a painting-like scene. No brand names, no text in the "
              "picture, never the same search twice. Also give the one word of the moment to highlight.\n"
              'Answer as JSON: {"moments": [{"searches": ["..."], "keyword": "..."}]}\n\n' + lines
              + pictures.wish(note))
    try:
        answer, _ = model.generate_json(prompt, temperature=0.3)
        found = answer["moments"]
    except Exception as exc:  # noqa: BLE001 - the video must still be made
        log.warning("Art direction unavailable (%s): using the script's own words", type(exc).__name__)
        found = []
    out = []
    for i, s in enumerate(shots):
        item = found[i] if i < len(found) and isinstance(found[i], dict) else {}
        asked = [str(q)[:60] for q in item.get("searches", []) if str(q).strip()]
        out.append({"searches": (asked + pictures._keywords(s["words"]) * 2)[:WANT[s["kind"]]],
                    "keyword": str(item.get("keyword", ""))[:30]})
    return out


def candidates(key: str, query: str, used: set[int], call: Callable[..., bytes] = request) -> list[dict[str, Any]]:
    """Up to four Pixabay pictures for one search, with their thumbnails."""
    for kind in ("illustration", "photo") if "paint" in query or "drawing" in query else ("photo",):
        try:
            hits = json.loads(call("https://pixabay.com/api/?" + urllib.parse.urlencode(
                {"key": key, "q": query[:100], "image_type": kind, "safesearch": "true", "per_page": 20}),
                retries=1))["hits"]
            fresh = [h for h in hits if h.get("id") not in used][:4]
            out = [{"id": h["id"], "url": h["previewURL"], "tags": h.get("tags", ""),
                    "thumb": call(h["previewURL"], retries=1)} for h in fresh]
            if out:
                return out
        except Exception as exc:  # noqa: BLE001 - never log the address: it holds the key
            log.warning("Picture search '%s' failed (%s)", query, type(exc).__name__)
    return []


def _choose(model: Any, wanted: list[dict[str, Any]]) -> list[int]:
    """Let the model look at the thumbnails and pick the one that fits each line; -1 means none fit."""
    images, lines = [], []
    for n, w in enumerate(wanted, 1):
        first = len(images)
        images += [c["thumb"] for c in w["options"]]
        lines.append(f"Line {n}: \"{w['words']}\" (searched: {w['query']}). Pictures {first + 1} to {len(images)}.")
    prompt = ("For each line of a video, pick the picture that a viewer would connect with it most strongly and "
              "that is tasteful and clear. Answer 0 when none of them really fits.\n"
              'Answer as JSON: {"picks": [picture number per line]}\n\n' + "\n".join(lines))
    try:
        answer, _ = model.generate_json(prompt, temperature=0.1, images=images)
        picks = [int(p) for p in answer["picks"]]
    except Exception as exc:  # noqa: BLE001
        log.warning("Choosing pictures by eye failed (%s): using the search order", type(exc).__name__)
        picks = []
    out, first = [], 0
    for n, w in enumerate(wanted):
        pick = picks[n] - first - 1 if n < len(picks) else 0
        if n < len(picks) and picks[n] == 0:
            pick = -1
        out.append(pick if -1 <= pick < len(w["options"]) else 0)
        first += len(w["options"])
    return out


def download(option: dict[str, Any], folder: Path, call: Callable[..., bytes] = request) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"pixabay_{int(option['id'])}_640.jpg"
    if not path.is_file():
        path.write_bytes(call(option["url"].replace("_150.", "_640."), retries=1))
    return path


def build(db: Any, model: Any, key: str | None, body: dict[str, Any], seconds: float,
          folder: Path, note: str = "", hub: Any = None, budget: Any = None) -> list[dict[str, Any]]:
    """Every moment with its kind, pictures, highlighted word and source card. With `hub`, a moment that names a
    real thing gets a real public-domain photo first (carousel_media); Pixabay adds the rest."""
    shots = pictures.shot_plan(body, seconds)
    shown: set[str] = set()
    for shot in shots:
        card = pictures.proof(db, shot["claim_ids"])
        shot["proof"] = card if card and card["title"] not in shown else None
        if shot["proof"]:
            shown.add(shot["proof"]["title"])
    for shot, kind in zip(shots, kinds(shots)):
        shot["kind"], shot["pictures"], shot["keyword"] = kind, [], ""
    if hub is not None:
        wanted = [s for s in shots if WANT[s["kind"]] > 0]
        pictures.real_photos(model, wanted, hub, folder, budget)
        for shot in wanted:
            real = shot.pop("photo", None)
            if real is not None:                  # the real one first; Pixabay may add more for a card shot
                shot["pictures"].append(real)
    if not key:
        return shots
    directed = _searches(model, shots, note)
    used: set[int] = set()
    wanted = []
    for shot, d in zip(shots, directed):
        shot["keyword"] = d["keyword"]
        for query in d["searches"]:
            options = candidates(key, query, used)
            used.update(o["id"] for o in options)
            if options:
                wanted.append({"shot": shot, "words": shot["words"], "query": query, "options": options})
    for w, pick in zip(wanted, _choose(model, wanted) if wanted else []):
        if pick >= 0:
            try:
                w["shot"]["pictures"].append(download(w["options"][pick], folder))
            except Exception as exc:  # noqa: BLE001
                log.warning("Picture download failed (%s)", type(exc).__name__)
    return shots


# ------------------------------------------------------------------ scenes and captions

def plan(cues: list, shots: list[dict[str, Any]], seconds: float) -> dict[str, Any]:
    total = round(seconds * FPS)
    scenes = []
    for shot in shots:
        a, b = round(shot["start"] * FPS), round(shot["end"] * FPS)
        if b <= a:
            continue
        kind, pics = shot.get("kind", "talk"), [str(p) for p in shot.get("pictures", [])]
        if (kind in ("cards", "paper", "art") and not pics) or (kind == "source" and not shot.get("proof")):
            kind = "talk"
        number = re.search(r"\b(\d+|two|three|four|five|six|seven|eight|nine|ten)\b", shot["words"], re.I)
        scenes.append({"from": a, "to": b, "kind": kind, "pictures": pics, "proof": shot.get("proof"),
                       "keyword": shot.get("keyword", ""),
                       "number": _digits(number.group(1)) if number and kind == "paper" else ""})
    if not scenes:
        scenes = [{"from": 0, "to": total, "kind": "talk", "pictures": [], "proof": None, "keyword": "", "number": ""}]
    scenes[-1]["to"] = total

    words = []
    for start, end, text in cues:
        said = text.split()
        for i, (word, (a, b)) in enumerate(zip(said, speech.times(start, end, text))):
            words.append((a, b, word, i > 0 and not said[i - 1].endswith((".", "?", "!"))))
    captions, line = [], []

    def flush() -> None:
        if line:
            captions.append({"from": round(line[0][0] * FPS), "to": round(line[-1][1] * FPS),
                             "words": [{"text": w.strip('"'), "at": round(a * FPS),
                                        "key": _key(w, mid, scenes, a)} for a, _, w, mid in line]})
            line.clear()

    for w in words:
        line.append(w)
        if len(line) == 4 or w[2].endswith((".", "?", "!", ",")) or sum(len(x[2]) for x in line) > 18:
            flush()
    flush()
    return {"frames": total, "scenes": scenes, "captions": captions}


def _digits(word: str) -> str:
    names = ("two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
    return str(names.index(word.lower()) + 2) if word.lower() in names else word


def _key(word: str, mid_sentence: bool, scenes: list[dict[str, Any]], at: float) -> bool:
    bare = word.strip(".,!?;:\"'")
    chosen = next((s["keyword"] for s in scenes if s["from"] <= at * FPS < s["to"]), "")
    if chosen:
        return bare.lower() == chosen.lower()
    if bare.lower() in ("new", "the", "a", "an", "and"):
        return False
    return any(c.isdigit() for c in bare) or (len(bare) > 1 and (bare.isupper() or (mid_sentence and bare[0].isupper())))


# ------------------------------------------------------------------ light

# Brightness in -> brightness out: skin and clothes come up, a bright wall comes down. It is the same for every
# pixel of one brightness, so there is no outline anywhere and no detail is blurred away.
CURVE_IN = (0, 25, 60, 95, 130, 165, 200, 230, 255)
CURVE_OUT = (0, 22, 72, 120, 151, 167, 176, 185, 200)


def framed(cv2, np, frame, face):   # type: ignore[no-untyped-def]
    """Your picture fitted to 1080x1920 without cutting you out. Returns it and the face (x, y, width) in it.
    A wide recording sits at the bottom at no more than 1.25x, and your wall continues above it."""
    fx, fy, fw = face
    high, wide = frame.shape[:2]
    tall = high / wide >= 1.5
    zoom = max(W / wide, H / high) if tall else max(min(1350 / high, 1.6 * max(W / wide, 1)), W / wide)
    left = float(min(max(fx * zoom - W / 2, 0), wide * zoom - W))
    top = H - high * zoom
    move = np.float32([[zoom, 0, -left], [0, zoom, top]])
    you = cv2.warpAffine(frame, move, (W, H), flags=cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_REPLICATE)
    if top > 1:
        join = int(top)
        # your wall's colour in each column: the bright end of the top eighth, so a picture hanging there
        # or the top of your hair doesn't count
        row = np.percentile(frame[:high // 8], 80, axis=0).astype(np.uint8)[None]
        row = cv2.warpAffine(row, np.float32([[zoom, 0, -left], [0, 1, 0]]), (W, 1), borderMode=cv2.BORDER_REPLICATE)
        row = cv2.GaussianBlur(row, (0, 0), sigmaX=25, sigmaY=1)
        fill = np.repeat(row, join + 60, axis=0)
        blend = np.ones((join + 60, 1), np.float32)
        blend[join:] = np.linspace(1, 0, 60, dtype=np.float32)[:, None]
        blend = np.repeat(blend, W, axis=1)
        you[:join + 60] = cv2.blendLinear(fill, you[:join + 60], blend, 1 - blend)
    return you, (fx * zoom - left, fy * zoom + top, fw * zoom)


def light(cv2, np, image, face):   # type: ignore[no-untyped-def]
    """Warm, soft light and crisper detail over the whole picture. `face` = (x, y, width) in `image` pixels."""
    cx, cy, cw = face
    h, w = image.shape[:2]
    y, x = np.mgrid[0:h // 8, 0:w // 8].astype(np.float32) * 8
    ramp = np.arange(256, dtype=np.float32)
    gain_of = (np.interp(ramp, CURVE_IN, CURVE_OUT) / np.maximum(ramp, 1)).astype(np.float32)
    gain_of[0] = 1.0
    gain = gain_of[cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)]
    # lamp-like light: a wide, very soft pool on you that fades out slowly toward the corners
    pool = np.exp(-(((x - cx - cw * 0.2) / 640) ** 2 + ((y - cy - cw * 0.3) / 800) ** 2))
    key = np.exp(-(((x - cx - cw * 0.3) / (cw * 0.9)) ** 2 + ((y - cy) / (cw * 1.2)) ** 2))
    level = (0.58 + 0.48 * pool + 0.07 * key).astype(np.float32)
    tint = cv2.merge([level * 0.87, level * 0.975, level * 1.05])                 # warm white
    out = image.astype(np.float32) * gain[..., None] * cv2.resize(tint, (w, h), interpolation=cv2.INTER_CUBIC)
    out = np.clip(out, 0, 255).astype(np.uint8)
    fine = cv2.GaussianBlur(out, (0, 0), 1.3)                                     # eyes, hair and fabric
    return cv2.addWeighted(out, 1.3, fine, -0.3, 0)


def portrait(cv2, np, frame, face):   # type: ignore[no-untyped-def]
    """framed() then light(): the look of your whole picture, never a cut-out."""
    return light(cv2, np, *framed(cv2, np, frame, face))


def relight(src: Path, dst: Path, models: Path) -> float:
    """Your real recording as a 1080x1920 picture with warmer, softer light. You are never cut out of your room:
    the whole frame is graded together, so hair and shoulders stay exactly as the camera saw them.
    Returns the length in seconds."""
    import cv2
    import mediapipe as mp
    import numpy as np
    from mediapipe.tasks.python import BaseOptions, vision

    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        raise ValueError(f"Can't read the video: {src}")
    encoder = subprocess.Popen(
        [shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
         "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-i", str(src), "-map", "0:v", "-map", "1:a?",
         "-c:v", "libx264", "-preset", "medium", "-crf", "15", "-pix_fmt", "yuv420p", "-g", "30", "-c:a", "aac",
         "-shortest", str(dst)], stdin=subprocess.PIPE)
    face = seen = None
    n = 0
    options = vision.FaceDetectorOptions(
        base_options=BaseOptions(model_asset_buffer=(models / "face.tflite").read_bytes()),
        running_mode=vision.RunningMode.VIDEO)
    with vision.FaceDetector.create_from_options(options) as faces:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            high, wide = frame.shape[:2]
            if n % 3 == 0:
                image = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
                found = faces.detect_for_video(image, n * 1000 // FPS).detections
                if found:
                    b = max((d.bounding_box for d in found), key=lambda b: b.width)
                    seen = np.array([b.origin_x + b.width / 2, b.origin_y + b.height / 2, b.width], np.float32)
            if seen is None:
                seen = np.array([wide / 2, high * 0.4, wide / 6], np.float32)
            face = seen.copy() if face is None else face + 0.03 * (seen - face)
            fx, fy, fw = (float(v) for v in face)

            out = portrait(cv2, np, frame, (fx, fy, fw))
            encoder.stdin.write(out.tobytes())
            n += 1
    cap.release()
    encoder.stdin.close()
    if encoder.wait() or not n:
        raise ValueError("Lighting the video failed.")
    return n / FPS


def _as_file(path: str, public: Path) -> str:
    name = Path(path).name
    shutil.copy2(path, public / name)
    return name


def render(src: Path, dst: Path, models: Path, cues: list, shots: list[dict[str, Any]]) -> Path:
    with tempfile.TemporaryDirectory(prefix="mira_cinema_") as folder:
        work = Path(folder)
        public = work / "public"
        public.mkdir()
        seconds = relight(src, public / "you.mp4", models)
        scenes = plan(cues, shots, seconds)
        for scene in scenes["scenes"]:
            scene["pictures"] = [_as_file(p, public) for p in scene["pictures"]]
        job = work / "job.json"
        job.write_text(json.dumps({"id": "Cinema", "publicDir": str(public), "output": str(dst.resolve()),
                                   "props": {"video": "you.mp4", **scenes}}), encoding="utf-8")
        done = subprocess.run([shutil.which("node") or "node", "motion.mjs", str(job)], cwd=VIDEO_DIR,
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        if done.returncode or not dst.is_file():
            raise ValueError(f"Making the cinematic reel failed: {(done.stderr or done.stdout)[-600:]}")
    return dst
