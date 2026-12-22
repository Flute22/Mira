"""Remove or replace the background behind the speaker, or keep the original when the result would look bad.

Reuses framing.py's person model (MediaPipe selfie segmentation, Apache-2.0) and its edge refinement (a guided
filter that snaps the mask to the real outline, which is what keeps hair edges clean). Added here: smoothing of the
mask over time (no flicker), colour clean-up of the outline (no halo from the old background), a soft contact shadow,
and a quality check that falls back to the untouched original when the mask is not trustworthy.

Backgrounds: blur, subtle_blur, gradient, studio, image, video, original. Needs opencv and mediapipe (optional extras:
pip install mediapipe opencv-python-headless) plus the model file in data/models.
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import framing

MODES = ("original", "blur", "subtle_blur", "gradient", "studio", "image", "video")


@dataclass
class BackgroundReport:
    used: bool
    mode: str
    reason: str = ""
    frames: int = 0
    coverage_mean: float = 0.0
    coverage_min: float = 0.0
    flicker: float = 0.0
    edge_softness: float = 0.0
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


WORK_SIDE = 640           # longest side (pixels) on which the person is found and the mask refined


def available(models: Path | None) -> bool:
    try:
        import cv2  # noqa: F401
        import mediapipe  # noqa: F401
    except ImportError:
        return False
    return bool(models and (models / "selfie.tflite").is_file())


def detect_face(path: Path, models: Path | None, t: float = 1.0) -> tuple[float, float, float, float] | None:
    """The speaker's face (x, y, w, h) in pixels at time t: MediaPipe if present, else OpenCV's Haar detector."""
    try:
        import cv2
    except ImportError:
        return None
    cap = cv2.VideoCapture(str(path))
    cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
    ok, frame = cap.read()
    cap.release()
    if not ok:
        return None
    try:
        cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        faces = cascade.detectMultiScale(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), 1.1, 5, minSize=(60, 60))
    except Exception:
        return None
    if not len(faces):
        return None
    x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
    return float(x), float(y), float(w), float(h)


def _backdrop(cv2, np, mode: str, size: tuple[int, int], image: Path | None, params: dict[str, Any]):
    """A function frame -> background picture (same size) for the chosen mode."""
    w, h = size
    if mode in ("gradient", "studio"):
        top = np.array(params.get("top", (62, 48, 34) if mode == "studio" else (70, 40, 30)), np.float32)    # BGR
        bottom = np.array(params.get("bottom", (22, 16, 12) if mode == "studio" else (30, 20, 15)), np.float32)
        t = np.linspace(0, 1, h, dtype=np.float32)[:, None, None]
        base = top * (1 - t) + bottom * t
        base = np.broadcast_to(base, (h, w, 3)).copy()
        if mode == "studio":                          # a soft light behind the head and a gentle vignette
            yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
            glow = np.exp(-(((xx - w / 2) / (0.45 * w)) ** 2 + ((yy - 0.3 * h) / (0.35 * h)) ** 2))[..., None]
            vig = 1 - 0.35 * (((xx - w / 2) / (w / 2)) ** 2 + ((yy - h / 2) / (h / 2)) ** 2)[..., None]
            base = np.clip(base + glow * 38, 0, 255) * np.clip(vig, 0.55, 1)
        const = base.astype(np.uint8)
        return lambda frame, n: const
    if mode == "image":
        pic = cv2.imdecode(np.fromfile(str(image), np.uint8), cv2.IMREAD_COLOR)
        if pic is None:
            raise ValueError("The background picture could not be read.")
        s = max(w / pic.shape[1], h / pic.shape[0])
        pic = cv2.resize(pic, (int(pic.shape[1] * s) + 1, int(pic.shape[0] * s) + 1), interpolation=cv2.INTER_AREA)
        y0, x0 = (pic.shape[0] - h) // 2, (pic.shape[1] - w) // 2
        const = np.ascontiguousarray(pic[y0:y0 + h, x0:x0 + w])
        return lambda frame, n: const
    if mode == "video":
        cap = cv2.VideoCapture(str(image))
        if not cap.isOpened():
            raise ValueError("The background video could not be read.")

        def nxt(frame, n):
            ok, f = cap.read()
            if not ok:
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                ok, f = cap.read()
            s = max(w / f.shape[1], h / f.shape[0])
            f = cv2.resize(f, (int(f.shape[1] * s) + 1, int(f.shape[0] * s) + 1))
            y0, x0 = (f.shape[0] - h) // 2, (f.shape[1] - w) // 2
            return np.ascontiguousarray(f[y0:y0 + h, x0:x0 + w])
        return nxt
    sigma = 9 if mode == "subtle_blur" else 22
    dim = 1.0 if mode == "subtle_blur" else 0.85

    def blurred(frame, n):                       # blur a quarter-size copy: same look, a tenth of the time
        small = cv2.resize(frame, (max(w // 4, 1), max(h // 4, 1)), interpolation=cv2.INTER_AREA)
        small = cv2.GaussianBlur(small, (0, 0), sigma / 4)
        return (cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR) * dim).astype(np.uint8)
    return blurred


def _segmenter(models: Path):
    import mediapipe as mp
    from mediapipe.tasks.python import BaseOptions, vision
    seg = vision.ImageSegmenter.create_from_options(vision.ImageSegmenterOptions(
        base_options=BaseOptions(model_asset_buffer=(models / "selfie.tflite").read_bytes()),
        running_mode=vision.RunningMode.VIDEO, output_confidence_masks=True))

    def run(rgb, stamp_ms: int):
        image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
        return seg.segment_for_video(image, stamp_ms).confidence_masks[0].numpy_view().reshape(rgb.shape[:2]).copy()
    run.close = seg.close                                   # type: ignore[attr-defined]
    return run


def process(src: Path, dst: Path, mode: str, models: Path | None = None, *, background: Path | None = None,
            params: dict[str, Any] | None = None, segmenter: Callable[[Any, int], Any] | None = None,
            min_coverage: float = 0.04, max_coverage: float = 0.92, max_flicker: float = 0.035) -> BackgroundReport:
    """Write dst with the new background. Returns used=False (and writes nothing) when the mode is 'original', a
    dependency is missing, or the person mask is not good enough; the caller then keeps src."""
    if mode == "original":
        return BackgroundReport(False, mode, "original background kept (as requested)")
    if mode not in MODES:
        raise ValueError(f"The background must be one of: {', '.join(MODES)}")
    if mode in ("image", "video") and not (background and Path(background).is_file()):
        return BackgroundReport(False, mode, "no background file was given; original background kept")
    if segmenter is None and not available(models):
        return BackgroundReport(False, mode, "person model, MediaPipe or OpenCV is not installed; original background kept")
    import cv2
    import numpy as np
    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        return BackgroundReport(False, mode, "the video could not be read; original background kept")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    scale = min(1.0, WORK_SIDE / max(w, h))
    sw, sh = max(int(w * scale) // 2 * 2, 2), max(int(h * scale) // 2 * 2, 2)
    seg = segmenter or _segmenter(models)                  # type: ignore[arg-type]
    backdrop = _backdrop(cv2, np, mode, (w, h), Path(background) if background else None, params or {})
    partial = dst.with_suffix(".bg.mp4")
    enc = subprocess.Popen([shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
                            "-s", f"{w}x{h}", "-r", f"{fps:.3f}", "-i", "-", "-i", str(src), "-map", "0:v", "-map", "1:a?",
                            "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", "-pix_fmt", "yuv420p", "-c:a", "copy",
                            "-shortest", str(partial)], stdin=subprocess.PIPE)
    prev = prev_gray = None
    cover, flick, soft = [], [], []
    n = 0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            # the person is found and refined on a smaller copy (<= WORK_SIDE px): same result, a fraction of the time
            small_f = cv2.resize(frame, (sw, sh), interpolation=cv2.INTER_AREA) if scale < 1 else frame
            gray = cv2.cvtColor(small_f, cv2.COLOR_BGR2GRAY)
            raw = np.clip(seg(cv2.cvtColor(small_f, cv2.COLOR_BGR2RGB), int(n * 1000 / fps)), 0, 1).astype(np.float32)
            mask = framing._refine(cv2, np, raw, gray)                      # snaps to hair and clothing edges
            if prev is not None:                                           # smooth in time, but follow real movement
                moved = cv2.dilate((cv2.absdiff(cv2.GaussianBlur(gray, (5, 5), 0), prev_gray) > 14).astype(np.uint8),
                                   np.ones((9, 9), np.uint8)).astype(np.float32)
                keep = 0.55 * (1 - moved) + 0.08 * moved                 # how much of the last mask to keep
                still = (moved < 0.5)
                diff = np.abs(mask - prev)
                flick.append(float(diff[still & (diff > 0)].mean()) if (still & (diff > 0)).any() else 0.0)
                mask = mask * (1 - keep) + prev * keep
            prev, prev_gray = mask, cv2.GaussianBlur(gray, (5, 5), 0)
            cover.append(float((mask > 0.5).mean()))
            band_s = (mask > 0.05) & (mask < 0.95)
            soft.append(float(band_s.mean() / max((mask > 0.5).mean(), 1e-3)))
            # the outline's colour comes from the inside of the person, not from the old background
            m3s = mask[..., None]
            inner_s = cv2.blur(small_f.astype(np.float32) * m3s, (15, 15)) / (cv2.blur(mask, (15, 15))[..., None] + 1e-3)
            shift = int(sh * 0.012)
            sm = cv2.resize(np.roll(mask, shift, axis=0), (max(sw // 4, 1), max(sh // 4, 1)))
            shadow_s = cv2.GaussianBlur(sm, (0, 0), sh * 0.0025)
            inner_u8 = np.clip(inner_s, 0, 255).astype(np.uint8)
            if scale < 1:
                mask = np.ascontiguousarray(cv2.resize(mask, (w, h), interpolation=cv2.INTER_LINEAR))
                band = cv2.resize(band_s.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST).astype(bool)
                inner_u8 = cv2.resize(inner_u8, (w, h), interpolation=cv2.INTER_LINEAR)
            else:
                band = band_s
            fg = frame.copy()
            fg[band] = inner_u8[band]                                          # only the outline is recoloured
            bg = backdrop(frame, n)
            if bg.dtype != np.uint8:
                bg = np.clip(bg, 0, 255).astype(np.uint8)
            if mode not in ("blur", "subtle_blur"):                         # match the new background's light to the person
                gain = float(np.clip((frame.mean() + 20) / (bg.mean() + 20), 0.8, 1.25))
                bg = cv2.convertScaleAbs(bg, alpha=gain)
            dark = (0.22 * cv2.resize(shadow_s, (w, h)) * (1 - mask)).astype(np.float32)   # a soft contact shadow outside the person
            bg = cv2.blendLinear(bg, np.zeros_like(bg), 1 - dark, dark)
            out = cv2.blendLinear(fg, bg, mask, 1 - mask)
            enc.stdin.write(out.tobytes())                                   # type: ignore[union-attr]
            n += 1
    finally:
        cap.release()
        getattr(seg, "close", lambda: None)()
        enc.stdin.close()                                                    # type: ignore[union-attr]
        enc.wait()
    rep = BackgroundReport(True, mode, frames=n, coverage_mean=round(float(np.mean(cover)) if cover else 0, 3),
                           coverage_min=round(float(np.percentile(cover, 5)) if cover else 0, 3),
                           flicker=round(float(np.mean(flick)) if flick else 0, 4),
                           edge_softness=round(float(np.mean(soft)) if soft else 0, 3))
    problems = []
    if n < 5 or enc.returncode or not partial.is_file():
        problems.append("the new video could not be written")
    if rep.coverage_mean < min_coverage or rep.coverage_min < min_coverage * 0.5:
        problems.append(f"the person was not found in enough frames (covers {rep.coverage_mean:.0%} on average)")
    if rep.coverage_mean > max_coverage:
        problems.append("the mask covers nearly the whole picture")
    if rep.flicker > max_flicker:
        problems.append(f"the outline flickers (level {rep.flicker:.3f})")
    if problems:
        partial.unlink(missing_ok=True)
        return BackgroundReport(False, mode, "; ".join(problems) + "; original background kept", n, rep.coverage_mean,
                                rep.coverage_min, rep.flicker, rep.edge_softness)
    partial.replace(dst)
    return rep
