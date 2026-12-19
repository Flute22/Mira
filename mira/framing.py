"""Mira's two reel looks, made on your computer.

black   you, cut out on a clean black background, face lit and sharpened, word-by-word captions
visual  show the proof: a photo of what you're talking about on top, you in your real room below, the spoken
        word in a label, and a card naming the source when you state a fact

motion  animated headlines, floating photos, source pop-ups and flash cuts around your video

Needs the optional packages mediapipe and opencv-python-headless, two Google model files in data/models, and
Node.js with `npm install` done in video/ (Remotion draws the text and cards). Without them Mira edits the simple way.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

W, H, FPS = 1080, 1920, 30
HALF = H // 2
VIDEO_DIR = Path(__file__).resolve().parents[1] / "video"
MODELS = ("face.tflite", "selfie.tflite")
STYLES = ("black", "visual", "motion")
COLOURS = ("#ffe14d", "#7dff5a", "#5ef2ff", "#ff5a5a")     # the highlighted word, one colour per caption line
TOPS = {"Caption": 1230, "Label": 890, "Proof": 420}        # where each text picture sits on the reel
PROOF_SECONDS = 3.5


def ready(models: Path) -> bool:
    """True when everything the better editor needs is installed."""
    try:
        import cv2  # noqa: F401
        import mediapipe  # noqa: F401
    except ImportError:
        return False
    return (bool(shutil.which("node")) and (VIDEO_DIR / "node_modules" / "@remotion" / "renderer").is_dir()
            and all((models / m).is_file() for m in MODELS))


# ------------------------------------------------------------------ text and cards (drawn by Remotion)

def _frames(start: float, end: float) -> tuple[int, int]:
    return round(start * FPS), round(end * FPS)


def plan_text(style: str, cues: list, cards: list[dict]) -> list[dict]:
    """Every picture to draw, with when it shows: [{"id", "props", "from", "to"}]."""
    stills = []
    if style == "visual":
        for shot in cards:
            if shot.get("proof"):
                a, b = _frames(shot["start"], min(shot["end"], shot["start"] + PROOF_SECONDS))
                stills.append({"id": "Proof", "props": shot["proof"], "from": a, "to": b})
    for c, (start, end, text) in enumerate(cues):
        words = text.split()
        for i, word in enumerate(words):
            a, b = _frames(start + (end - start) * i / len(words), start + (end - start) * (i + 1) / len(words))
            if b <= a:
                continue
            if style == "visual":
                label = word.strip(".,!?;:\"'").upper()
                if label:
                    stills.append({"id": "Label", "props": {"text": label}, "from": a, "to": b})
            else:
                stills.append({"id": "Caption", "props": {"text": text, "now": i, "colour": COLOURS[c % 4]},
                               "from": a, "to": b})
    return stills


def draw(work: Path, stills: list[dict]) -> list[tuple[int, int, Path, str]]:
    """Remotion draws each picture once (the same label twice is drawn once). Returns (from, to, picture, kind)."""
    unique: dict[str, dict] = {}
    for s in stills:
        key = json.dumps([s["id"], s["props"]], sort_keys=True)
        if key not in unique:
            unique[key] = {"id": s["id"], "props": s["props"], "output": str(work / f"text{len(unique)}.png")}
        s["output"] = unique[key]["output"]
    if unique:
        job = work / "text.json"
        job.write_text(json.dumps(list(unique.values())), encoding="utf-8")
        done = subprocess.run([shutil.which("node") or "node", "stills.mjs", str(job)], cwd=VIDEO_DIR,
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        if done.returncode:
            raise ValueError(f"Drawing the captions and cards failed: {(done.stderr or done.stdout)[-600:]}")
    return [(s["from"], s["to"], Path(s["output"]), s["id"]) for s in stills]


def _sticker(cv2, np, path: Path):   # type: ignore[no-untyped-def]
    """A picture cut down to what is drawn on it, ready to lay over a frame (cards are kept whole)."""
    image = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_UNCHANGED)
    if image.shape[2] == 3 or image[..., 3].min() == 255:
        return (slice(0, image.shape[0]), slice(0, image.shape[1])), image[..., :3].copy(), None, None
    ys, xs = np.nonzero(image[..., 3])
    box = (slice(ys.min(), ys.max() + 1), slice(xs.min(), xs.max() + 1))
    alpha = image[box][..., 3].astype(np.float32) / 255
    return box, image[box][..., :3].copy(), alpha, 1.0 - alpha


# ------------------------------------------------------------------ the motion graphics reel

def plan_motion(cues: list, shots: list[dict], seconds: float) -> dict:
    """Scenes (what is on screen) and words (what is said), in frames."""
    scenes: list[dict] = []
    used: list[str] = []
    waiting = None          # a source card the opening headline had no room for
    for i, shot in enumerate(shots):
        a, b = _frames(shot["start"], shot["end"])
        if b <= a:
            continue
        photo = str(shot["photo"]) if shot.get("photo") else None
        if photo:
            used.append(photo)
        scene = {"from": a, "to": b, "text": shot.get("headline") or "", "photos": [], "proof": None}
        proof = shot.get("proof") or waiting
        if not scenes and scene["text"]:
            scene["kind"], waiting = "title", shot.get("proof")
        elif proof:
            scene.update(kind="source", proof=proof)
            waiting = None
        elif photo and len(scenes) % 3 != 2:            # every third scene is just you
            scene.update(kind="photos", photos=list(dict.fromkeys(used[::-1]))[:2])
        else:
            scene["kind"] = "talk"
        scenes.append(scene)
    total = round(seconds * FPS)
    if not scenes:
        scenes = [{"from": 0, "to": total, "kind": "talk", "text": "", "photos": [], "proof": None}]
    scenes[-1]["to"] = total
    words = []
    for start, end, text in cues:
        said = text.split()
        for i, word in enumerate(said):
            a, b = _frames(start + (end - start) * i / len(said), start + (end - start) * (i + 1) / len(said))
            bare = word.strip(".,!?;:\"'")
            if bare and b > a:
                words.append({"from": a, "to": b, "text": bare,
                              "key": any(c.isdigit() for c in bare) or (len(bare) > 1 and (bare.isupper() or
                                     (bare[0].isupper() and i > 0 and not said[i - 1].endswith((".", "?", "!")))))})
    return {"frames": total, "scenes": scenes, "words": words}


def _where_you_are(src: Path, models: Path) -> tuple[float, float]:
    """(how far left-to-right your face sits, as a percentage to frame the crop on it; the length in seconds)."""
    import cv2
    import mediapipe as mp
    from mediapipe.tasks.python import BaseOptions, vision

    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        raise ValueError(f"Can't read the video: {src}")
    frames, fps = cap.get(cv2.CAP_PROP_FRAME_COUNT), cap.get(cv2.CAP_PROP_FPS) or FPS
    wide, high = cap.get(cv2.CAP_PROP_FRAME_WIDTH), cap.get(cv2.CAP_PROP_FRAME_HEIGHT)
    at = []
    options = vision.FaceDetectorOptions(base_options=BaseOptions(model_asset_buffer=(models / "face.tflite")
                                                                  .read_bytes()))
    with vision.FaceDetector.create_from_options(options) as faces:
        for k in range(1, 6):
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(frames * k / 6))
            ok, frame = cap.read()
            found = ok and faces.detect(mp.Image(image_format=mp.ImageFormat.SRGB,
                                                 data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))).detections
            if found:
                b = max((d.bounding_box for d in found), key=lambda b: b.width)
                at.append(b.origin_x + b.width / 2)
    cap.release()
    centre = sorted(at)[len(at) // 2] if at else wide / 2
    shown = high * W / H                                        # the width of an upright crop
    x = 50.0 if wide <= shown else min(max((centre - shown / 2) / (wide - shown), 0), 1) * 100
    return x, frames / fps


def _motion(src: Path, dst: Path, models: Path, cues: list, shots: list[dict]) -> Path:
    x, seconds = _where_you_are(src, models)
    plan = plan_motion(cues, shots, seconds)
    with tempfile.TemporaryDirectory(prefix="mira_motion_") as folder:
        work = Path(folder)
        public = work / "public"
        public.mkdir()
        shutil.copy2(src, public / "you.mp4")
        for scene in plan["scenes"]:
            names = []
            for photo in scene["photos"]:
                shutil.copy2(photo, public / Path(photo).name)
                names.append(Path(photo).name)
            scene["photos"] = names
        job = work / "job.json"
        job.write_text(json.dumps({"publicDir": str(public), "output": str(dst.resolve()),
                                   "props": {"video": "you.mp4", "x": x, **plan}}), encoding="utf-8")
        done = subprocess.run([shutil.which("node") or "node", "motion.mjs", str(job)], cwd=VIDEO_DIR,
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        if done.returncode or not dst.is_file():
            raise ValueError(f"Making the motion graphics failed: {(done.stderr or done.stdout)[-600:]}")
    return dst


# ------------------------------------------------------------------ the picture

def _refine(cv2, np, mask, gray):   # type: ignore[no-untyped-def]
    """Snap the rough person mask to the real edges in the picture (a small guided filter)."""
    size = (gray.shape[1] // 2, gray.shape[0] // 2)
    guide = cv2.resize(gray, size).astype(np.float32) / 255
    rough = cv2.resize(mask, size)

    def mean(a):   # type: ignore[no-untyped-def]
        return cv2.boxFilter(a, -1, (13, 13))

    mg, mm = mean(guide), mean(rough)
    a = (mean(guide * rough) - mg * mm) / (mean(guide * guide) - mg * mg + 2e-3)
    fine = np.clip((mean(a) * guide + mean(mm - a * mg) - 0.5) * 2.2 + 0.45, 0, 1)
    # only the outline is refined: the inside of you stays fully solid, far from you stays fully background
    solid = cv2.erode((rough > 0.6).astype(np.float32), np.ones((11, 11), np.uint8))
    near = cv2.dilate((rough > 0.4).astype(np.float32), np.ones((7, 7), np.uint8))
    fine = np.maximum(np.minimum(fine, near), solid).astype(np.float32)
    return cv2.resize(fine, (gray.shape[1], gray.shape[0]))


def _room(cv2, np, image, face):   # type: ignore[no-untyped-def]
    """Keep your real room: a little warmer, darker toward the corners, a little sharper. No cut-out, no glow."""
    h, w = image.shape[:2]
    y, x = np.ogrid[0:h // 8, 0:w // 8]
    fx, fy = face[0] / 8, face[1] / 8
    far = ((x - fx) / (w / 8)) ** 2 + ((y - fy) / (h / 8)) ** 2
    shade = cv2.resize(np.clip(1.08 - 0.85 * far, 0.55, 1.08).astype(np.float32), (w, h))
    image = cv2.multiply(image, cv2.merge([shade * 0.94, shade, shade * 1.06]), dtype=cv2.CV_8U)
    soft = cv2.GaussianBlur(image, (0, 0), 1.4)
    return cv2.addWeighted(image, 1.35, soft, -0.35, 0)


def _enhance(cv2, np, image, face, lut):   # type: ignore[no-untyped-def]
    """Light on the face, brighter mid-tones and sharper detail. `face` = (x, y, width) in `image` pixels."""
    h, w = image.shape[:2]
    y, x = np.ogrid[0:h // 8, 0:w // 8]
    fx, fy, fw = (v / 8 for v in face)
    glow = np.exp(-(((x - fx) / (fw * 1.1)) ** 2 + ((y - fy) / (fw * 1.3)) ** 2)).astype(np.float32)
    light = cv2.resize(1.0 + 0.30 * glow, (w, h))
    image = cv2.multiply(image, cv2.merge([light, light, light]), dtype=cv2.CV_8U)
    image = cv2.LUT(image, lut)
    soft = cv2.GaussianBlur(image, (0, 0), 1.6)
    return cv2.addWeighted(image, 1.7, soft, -0.7, 0)         # sharper eyes, hair and beard


def frame_person(src: Path, dst: Path, models: Path, style: str = "black", cues: list | None = None,
                 cards: list | None = None) -> Path:
    """Write the finished 1080x1920 reel of `src`, with its sound.

    cues: [(start s, end s, spoken words)]; cards (visual style only): the moments from pictures.build().
    """
    if style not in STYLES:
        raise ValueError(f"The video style must be one of: {', '.join(STYLES)}")
    if style == "motion":
        return _motion(src, dst, models, cues or [], cards or [])
    with tempfile.TemporaryDirectory(prefix="mira_text_") as folder:
        text = draw(Path(folder), plan_text(style, cues or [], cards or []))
        return _frame(src, dst, models, style, text, cards or [])


def _frame(src: Path, dst: Path, models: Path, style: str, words: list, shots: list) -> Path:
    import cv2
    import mediapipe as mp
    import numpy as np
    from mediapipe.tasks.python import BaseOptions, vision

    v = (np.arange(256) / 255) ** 0.9                     # a little brighter, with more contrast
    lut = np.clip(255 * (0.65 * v + 0.35 * (0.5 - 0.5 * np.cos(np.pi * v))), 0, 255).astype(np.uint8)
    rim = np.array([150, 130, 100], np.float32)               # a cool edge light, like a studio back light

    def options(cls, name, **more):   # type: ignore[no-untyped-def]
        # model_asset_buffer: MediaPipe can't open Windows paths with spaces or drive letters reliably
        return cls(base_options=BaseOptions(model_asset_buffer=(models / name).read_bytes()),
                   running_mode=vision.RunningMode.VIDEO, **more)

    def sticker(path: Path):   # type: ignore[no-untyped-def]
        if path not in stickers:
            stickers[path] = _sticker(cv2, np, path)
        return stickers[path]

    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        raise ValueError(f"Can't read the video: {src}")
    encoder = subprocess.Popen(
        [shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
         "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-i", str(src), "-map", "0:v", "-map", "1:a?",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p", "-c:a", "aac",
         "-shortest", str(dst)], stdin=subprocess.PIPE)
    seen = face = alpha = None
    stickers: dict[Path, tuple] = {}
    photos: dict[str, object] = {}
    for shot in shots:
        if shot.get("photo"):
            photos[str(shot["photo"])] = cv2.imdecode(np.fromfile(shot["photo"], np.uint8), cv2.IMREAD_COLOR)
    people = (vision.ImageSegmenter.create_from_options(options(
        vision.ImageSegmenterOptions, "selfie.tflite", output_confidence_masks=True)) if style == "black" else None)
    with vision.FaceDetector.create_from_options(options(vision.FaceDetectorOptions, "face.tflite")) as faces:
        n = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            high, wide = frame.shape[:2]
            image = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            stamp = n * 1000 // FPS
            if n % 3 == 0:                                      # the face moves slowly; no need to look every frame
                found = faces.detect_for_video(image, stamp).detections
                if found:
                    b = max((d.bounding_box for d in found), key=lambda b: b.width)
                    seen = np.array([b.origin_x + b.width / 2, b.origin_y + b.height / 2, b.width], np.float32)
            if seen is None:
                seen = np.array([wide / 2, high * 0.4, wide / 6], np.float32)
            face = seen.copy() if face is None else face + 0.04 * (seen - face)        # follow gently
            fx, fy, fw = (float(v) for v in face)

            if style == "black":
                person = people.segment_for_video(image, stamp).confidence_masks[0].numpy_view()
                person = _refine(cv2, np, person.reshape(high, wide), cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
                alpha = person if alpha is None else cv2.addWeighted(person, 0.7, alpha, 0.3, 0)
                # head and shoulders: the face about a third of the screen wide, eyes a little above the middle
                zoom = min(max(W / wide, 400 / max(fw, 1)), 2.0 * 1080 / min(high, wide))
                ty = max(800 - fy * zoom, 1500 - high * zoom)
                move = np.float32([[zoom, 0, W / 2 - fx * zoom], [0, zoom, ty]])
                you = cv2.warpAffine(frame, move, (W, H), flags=cv2.INTER_LINEAR, borderValue=0)
                you = _enhance(cv2, np, you, (W / 2, fy * zoom + ty, fw * zoom), lut)
                mask = cv2.warpAffine(alpha, move, (W, H), borderValue=0)
                mask = cv2.GaussianBlur(cv2.erode(mask, np.ones((5, 5), np.uint8)), (5, 5), 0)
                bottom = min(1500, int(high * zoom + ty))         # a soft fade where the picture ends
                mask[bottom - 160:bottom] *= np.linspace(1, 0, 160, dtype=np.float32)[:, None]
                mask[bottom:] = 0
                little = cv2.resize(mask, (270, 480), interpolation=cv2.INTER_AREA)
                edge = cv2.resize(np.clip(cv2.GaussianBlur(little, (0, 0), 3) - little, 0, 1) * 0.6, (W, H))
                out = cv2.blendLinear(you, np.zeros_like(you), mask, 1.0 - mask)
                out = np.clip(out + edge[..., None] * rim, 0, 255).astype(np.uint8)
            else:
                t = n / FPS
                shot = next((s for s in shots if s["start"] <= t < s["end"]), shots[-1] if shots else None)
                img = photos.get(str(shot["photo"])) if shot and shot.get("photo") else None
                size = HALF if img is not None else H          # no photo: you fill the screen
                # you, in your real room, framed around your face
                ch = int(min(high, max(fw * 2.7, high * 0.45))) if img is not None else high
                cw = min(wide, int(ch * W / size))
                ch = int(cw * size / W)
                x0 = int(min(max(fx - cw / 2, 0), wide - cw))
                y0 = int(min(max(fy - ch * 0.42, 0), high - ch))
                panel = cv2.resize(frame[y0:y0 + ch, x0:x0 + cw], (W, size), interpolation=cv2.INTER_CUBIC)
                panel = _room(cv2, np, panel, ((fx - x0) * W / cw, (fy - y0) * size / ch))
                if img is None:
                    out = panel
                else:                                          # the photo on top, slowly pushing in
                    p = min(max((t - shot["start"]) / max(shot["end"] - shot["start"], 0.1), 0), 1)
                    zoom = max(W / img.shape[1], HALF / img.shape[0]) * (1.01 + 0.07 * p)
                    move = np.float32([[zoom, 0, W / 2 - img.shape[1] * zoom / 2],
                                       [0, zoom, HALF / 2 - img.shape[0] * zoom / 2]])
                    top = cv2.warpAffine(img, move, (W, HALF), flags=cv2.INTER_LINEAR,
                                         borderMode=cv2.BORDER_REPLICATE)
                    out = np.vstack([top, panel])

            for start, end, path, kind in words:
                if start <= n < end:
                    box, ink, a, rest = sticker(path)
                    spot = (slice(TOPS[kind] + box[0].start, TOPS[kind] + box[0].stop), box[1])
                    out[spot] = ink if a is None else cv2.blendLinear(ink, out[spot], a, rest)
            encoder.stdin.write(out.tobytes())
            n += 1
    if people:
        people.close()
    cap.release()
    encoder.stdin.close()
    if encoder.wait() or not n:
        raise ValueError("Editing the video failed.")
    return dst
