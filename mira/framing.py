"""Mira's two reel looks, made on your computer.

black   you, cut out on a clean black background, face lit and sharpened, word-by-word captions
visual  show the proof: a photo of what you're talking about on top, you in your real room below, the spoken
        word in a label, and a card naming the source when you state a fact

cinema  warm cinema light on you, pictures and pages that follow your words (mira/cinema.py)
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

from . import speech

W, H, FPS = 1080, 1920, 30
HALF = H // 2
VIDEO_DIR = Path(__file__).resolve().parents[1] / "video"
MODELS = ("face.tflite", "selfie.tflite")
STYLES = ("black", "visual", "motion", "cinema", "mix")
HOOK_SECONDS, MIN_PART = (3.0, 6.0), 2.0     # mix: the cinematic hook's length; no part shorter than this
COLOURS = ("#ffe14d", "#7dff5a", "#5ef2ff", "#ff5a5a")     # the highlighted word, one colour per caption line
TOPS = {"Caption": 330, "Label": 890, "Proof": 420}         # where each text picture sits on the reel
FULL_LABEL = 330                     # the word goes above your head when you fill the screen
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
        for i, (word, when) in enumerate(zip(words, speech.times(start, end, text))):
            a, b = _frames(*when)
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
        for i, (word, when) in enumerate(zip(said, speech.times(start, end, text))):
            a, b = _frames(*when)
            bare = word.strip(".,!?;:\"'")
            if bare and b > a:
                words.append({"from": a, "to": b, "text": bare,
                              "key": any(c.isdigit() for c in bare) or (len(bare) > 1 and (bare.isupper() or
                                     (bare[0].isupper() and i > 0 and not said[i - 1].endswith((".", "?", "!")))))})
    return {"frames": total, "scenes": scenes, "words": words}


def _motion(src: Path, dst: Path, models: Path, cues: list, shots: list[dict]) -> Path:
    from . import cinema
    with tempfile.TemporaryDirectory(prefix="mira_motion_") as folder:
        work = Path(folder)
        public = work / "public"
        public.mkdir()
        plan = plan_motion(cues, shots, cinema.relight(src, public / "you.mp4", models))
        for scene in plan["scenes"]:
            names = []
            for photo in scene["photos"]:
                shutil.copy2(photo, public / Path(photo).name)
                names.append(Path(photo).name)
            scene["photos"] = names
        job = work / "job.json"
        job.write_text(json.dumps({"publicDir": str(public), "output": str(dst.resolve()),
                                   "props": {"video": "you.mp4", "x": 50, **plan}}), encoding="utf-8")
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


def frame_person(src: Path, dst: Path, models: Path, style: str = "black", cues: list | None = None,
                 cards: list | None = None) -> Path:
    """Write the finished 1080x1920 reel of `src`, with its sound.

    cues: [(start s, end s, spoken words)]; cards (visual style only): the moments from pictures.build().
    """
    if style not in STYLES:
        raise ValueError(f"The video style must be one of: {', '.join(STYLES)}")
    if style == "cinema":
        from . import cinema
        return cinema.render(src, dst, models, cues or [], cards or [])
    if style == "motion":
        return _motion(src, dst, models, cues or [], cards or [])
    if style == "mix":
        return _mix(src, dst, models, cues or [], cards or [])
    with tempfile.TemporaryDirectory(prefix="mira_text_") as folder:
        text = draw(Path(folder), plan_text(style, cues or [], cards or []))
        return _frame(src, dst, models, style, text, cards or [])


# ------------------------------------------------------------------ mix: all three looks in one video

def mix_parts(cues: list, cards: list[dict], seconds: float) -> list[tuple[float, float, str]]:
    """Which look each part of the video gets: a cinematic hook, motion graphics where a fact is said
    (a moment with a checked claim or a proof card), and visuals in between. [(start, end, style)]."""
    if seconds <= 0:
        return []
    low, high = HOOK_SECONDS
    hook = next((end for _, end, _ in cues if end >= low), min(4.0, seconds))
    hook = min(max(hook, low), high, seconds)
    parts: list[list] = [[0.0, hook, "cinema"]]
    for card in sorted(cards, key=lambda c: c["start"]):
        a, b = max(card["start"], hook), min(card["end"], seconds)
        if b <= a:
            continue
        style = "motion" if card.get("proof") or card.get("claim_ids") else "visual"
        if parts[-1][1] < a:                                   # a gap between moments: visuals
            parts.append([parts[-1][1], a, "visual"])
        parts.append([a, b, style])
    if parts[-1][1] < seconds:
        parts.append([parts[-1][1], seconds, "visual"])
    merged: list[list] = []
    for part in parts:
        if merged and (part[2] == merged[-1][2] or part[1] - part[0] < MIN_PART):
            merged[-1][1] = part[1]                             # same look, or too short: joins the one before
        else:
            merged.append(part)
    if len(merged) > 1 and merged[-1][1] - merged[-1][0] < MIN_PART:
        merged[-2][1] = merged.pop()[1]
    return [(round(a, 3), round(b, 3), s) for a, b, s in merged]


def _length(src: Path) -> float:
    out = subprocess.run([shutil.which("ffprobe") or "ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "default=nw=1:nk=1", str(src)], capture_output=True, text=True)
    try:
        return float(out.stdout.strip())
    except ValueError as exc:
        raise ValueError(f"Can't read the video's length: {src.name}") from exc


def _cut(src: Path, dst: Path, start: float, end: float) -> Path:
    done = subprocess.run([shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-y", "-i", str(src), "-ss", f"{start:.3f}",
                           "-to", f"{end:.3f}", "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
                           "-c:a", "aac", str(dst)], capture_output=True, text=True)
    if done.returncode or not dst.is_file():
        raise ValueError(f"Cutting the video for the mix failed: {done.stderr[-300:]}")
    return dst


def _join(parts: list[Path], spans: list[float], sound: Path, dst: Path) -> Path:
    """One video from the edited parts, each held to exactly its own length (so nothing drifts), with the
    original recording's sound under all of it."""
    cmd = [shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-y"]
    for p in parts:
        cmd += ["-i", str(p)]
    cmd += ["-i", str(sound)]
    chains = [f"[{i}:v]fps={FPS},scale={W}:{H},setsar=1,setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration={d:.3f},"
              f"trim=duration={d:.3f},setpts=PTS-STARTPTS[v{i}]" for i, d in enumerate(spans)]
    graph = ";".join(chains) + ";" + "".join(f"[v{i}]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=1:a=0[v]"
    cmd += ["-filter_complex", graph, "-map", "[v]", "-map", f"{len(parts)}:a?", "-t", f"{sum(spans):.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p", "-c:a", "aac", str(dst)]
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode or not dst.is_file():
        raise ValueError(f"Joining the mixed video failed: {done.stderr[-300:]}")
    return dst


def _within(cues: list, cards: list[dict], a: float, b: float) -> tuple[list, list[dict]]:
    """The captions and moments of one part, timed from the part's start."""
    part_cues = [(max(s, a) - a, min(e, b) - a, t) for s, e, t in cues if a <= (s + e) / 2 < b]
    part_cards = [{**c, "start": max(c["start"], a) - a, "end": min(c["end"], b) - a}
                  for c in cards if c["end"] > a and c["start"] < b]
    return part_cues, part_cards


def _mix(src: Path, dst: Path, models: Path, cues: list, cards: list[dict]) -> Path:
    parts = mix_parts(cues, cards, _length(src))
    with tempfile.TemporaryDirectory(prefix="mira_mix_") as folder:
        work, done = Path(folder), []
        for n, (a, b, style) in enumerate(parts):
            piece = _cut(src, work / f"in{n}.mp4", a, b)
            part_cues, part_cards = _within(cues, cards, a, b)
            # the hook's warm film look needs no pictures; motion and visuals use the moments' photos and cards
            done.append(frame_person(piece, work / f"out{n}.mp4", models, style, part_cues,
                                     [] if style == "cinema" else part_cards))
        return _join(done, [b - a for a, b, _ in parts], src, dst)


def _frame(src: Path, dst: Path, models: Path, style: str, words: list, shots: list) -> Path:
    import cv2
    import mediapipe as mp
    import numpy as np
    from mediapipe.tasks.python import BaseOptions, vision

    from . import cinema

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
    seen = face = alpha = img = None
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
                you, at = cinema.framed(cv2, np, frame, (fx, fy, fw))
                zoom = at[2] / max(fw, 1)
                move = np.float32([[zoom, 0, at[0] - fx * zoom], [0, zoom, at[1] - fy * zoom]])
                mask = cv2.warpAffine(alpha, move, (W, H), borderValue=0)
                wall = cv2.cvtColor(you, cv2.COLOR_BGR2HSV).astype(np.float32)
                wall = np.clip((wall[..., 2] - 55) / 45, 0, 1) * np.clip((115 - wall[..., 1]) / 35, 0, 1)
                solid = cv2.erode(mask, np.ones((9, 9), np.uint8))
                band = np.clip(solid - cv2.erode(solid, np.ones((31, 31), np.uint8)), 0, 1)
                mask = cv2.GaussianBlur((solid * (1 - band * wall)).astype(np.float32), (0, 0), 1.2)
                you = cinema.light(cv2, np, you, at)
                out = cv2.blendLinear(you, np.zeros_like(you), mask, 1.0 - mask)
            else:
                t = n / FPS
                shot = next((s for s in shots if s["start"] <= t < s["end"]), shots[-1] if shots else None)
                img = photos.get(str(shot["photo"])) if shot and shot.get("photo") else None
                size = HALF if img is not None else H          # no photo: you fill the screen
                if img is None:                                  # no photo: you fill the screen
                    panel = cinema.portrait(cv2, np, frame, (fx, fy, fw))
                else:                                            # your whole height below the photo: stays sharp
                    cw = min(wide, int(high * W / HALF))
                    ch = int(cw * HALF / W)
                    x0 = int(min(max(fx - cw / 2, 0), wide - cw))
                    y0 = high - ch
                    scale = W / cw
                    panel = cv2.resize(frame[y0:, x0:x0 + cw], (W, HALF), interpolation=cv2.INTER_LANCZOS4)
                    panel = cinema.light(cv2, np, panel, ((fx - x0) * scale, (fy - y0) * scale, fw * scale))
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
                    y = FULL_LABEL if kind == "Label" and style == "visual" and img is None else TOPS[kind]
                    spot = (slice(y + box[0].start, y + box[0].stop), box[1])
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
