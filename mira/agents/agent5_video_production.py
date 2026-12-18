"""Agent 5: Video Production.

Edits YOUR recording (original stays untouched):
  1. cuts long pauses,
  2. evens out the sound level,
  3. adds captions (from Whisper if installed, otherwise timed from the approved script),
  4. makes the platform size (reel 1080x1920 or YouTube 1920x1080).
Gate G4: you watch and approve the edited video before it can be posted.
Needs FFmpeg installed (free): https://ffmpeg.org/download.html
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..store import Store

log = logging.getLogger(__name__)

SIZES = {"reel": (1080, 1920), "youtube": (1920, 1080)}
ALLOWED_INPUT = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}


class VideoError(RuntimeError):
    pass


@dataclass
class Options:
    silence_db: float = -35.0      # quieter than this counts as a pause
    min_pause: float = 0.6         # only cut pauses longer than this (seconds)
    keep_pad: float = 0.15         # keep a little air around speech (seconds)
    loudness: float = -14.0        # target loudness (LUFS) used by most social apps
    captions: bool = True
    font_size: int = 16


def _tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise VideoError(f"{name} is not installed. Install FFmpeg first.")
    return path


def _run(args: list[str]) -> str:
    proc = subprocess.run(args, capture_output=True, text=True)
    if proc.returncode != 0:
        raise VideoError(f"{Path(args[0]).name} failed: {proc.stderr[-800:]}")
    return proc.stderr + proc.stdout


def probe_duration(path: Path) -> float:
    out = subprocess.run(
        [_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, check=False)
    try:
        return float(json.loads(out.stdout)["format"]["duration"])
    except (KeyError, ValueError, json.JSONDecodeError) as exc:
        raise VideoError(f"Could not read the video: {path.name}") from exc


def speech_segments(path: Path, duration: float, opt: Options) -> list[tuple[float, float]]:
    log_text = _run([_tool("ffmpeg"), "-hide_banner", "-nostats", "-i", str(path), "-af",
                     f"silencedetect=noise={opt.silence_db}dB:d={opt.min_pause}", "-f", "null", "-"])
    starts = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", log_text)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", log_text)]
    silences = list(zip(starts, ends + [duration] * (len(starts) - len(ends))))

    keep, cursor = [], 0.0
    for s, e in silences:
        if s - cursor > 0.05:
            keep.append((max(0.0, cursor - opt.keep_pad), min(duration, s + opt.keep_pad)))
        cursor = e
    if duration - cursor > 0.05:
        keep.append((max(0.0, cursor - opt.keep_pad), duration))
    merged: list[tuple[float, float]] = []
    for a, b in keep:                      # padding can make neighbours overlap
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged or [(0.0, duration)]


def _srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def _chunks(words: list[str], size: int = 5) -> list[str]:
    return [" ".join(words[i:i + size]) for i in range(0, len(words), size)]


def captions_from_script(script: dict[str, Any], duration: float) -> list[tuple[float, float, str]]:
    """Spread the script's words over the edited video (used when Whisper is not installed)."""
    words = " ".join([script["hook"]] + [ln["text"] for ln in script["lines"]
                                         if ln["text"].strip() != script["hook"].strip()]).split()
    if not words:
        return []
    per_word = duration / len(words)
    out, t = [], 0.0
    for chunk in _chunks(words):
        n = len(chunk.split())
        out.append((t, t + n * per_word, chunk))
        t += n * per_word
    return out


def captions_from_whisper(path: Path, language: str) -> list[tuple[float, float, str]] | None:
    try:
        from faster_whisper import WhisperModel  # optional, free, runs on your laptop
    except ImportError:
        return None
    model = WhisperModel("small", device="auto", compute_type="int8")
    segments, _ = model.transcribe(str(path), language=language, word_timestamps=True)
    words = [w for seg in segments for w in (seg.words or [])]
    out = []
    for i in range(0, len(words), 5):
        group = words[i:i + 5]
        out.append((group[0].start, group[-1].end, " ".join(w.word.strip() for w in group)))
    return out


def write_srt(cues: list[tuple[float, float, str]], path: Path) -> None:
    lines = []
    for n, (a, b, text) in enumerate(cues, 1):
        lines += [str(n), f"{_srt_time(a)} --> {_srt_time(b)}", text.replace("\n", " "), ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def edit(source: Path, output: Path, fmt: str, script: dict[str, Any],
         language: str = "en", opt: Options | None = None) -> Path:
    opt = opt or Options()
    if fmt not in SIZES:
        raise ValueError("fmt must be 'reel' or 'youtube'")
    source = source.resolve()
    if not source.is_file() or source.suffix.lower() not in ALLOWED_INPUT:
        raise VideoError(f"Not a supported video file: {source}")
    output = output.resolve()
    if output == source:
        raise VideoError("Output must not overwrite your original recording.")
    output.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = _tool("ffmpeg")

    with tempfile.TemporaryDirectory(prefix="mira_") as tmp_dir:
        tmp = Path(tmp_dir)
        cut = tmp / "cut.mp4"

        # Pass 1: remove pauses and even out loudness.
        keep = speech_segments(source, probe_duration(source), opt)
        # trim + concat works the same on every FFmpeg version (select/setpts does not).
        parts, labels = [], []
        for i, (a, b) in enumerate(keep):
            parts.append(f"[0:v]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[v{i}]")
            parts.append(f"[0:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[a{i}]")
            labels.append(f"[v{i}][a{i}]")
        parts.append(f"{''.join(labels)}concat=n={len(keep)}:v=1:a=1[v][araw]")
        parts.append(f"[araw]loudnorm=I={opt.loudness}:TP=-1.5:LRA=11,aresample=48000[a]")
        _run([ffmpeg, "-hide_banner", "-y", "-i", str(source),
              "-filter_complex", ";".join(parts), "-map", "[v]", "-map", "[a]",
              "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
              "-c:a", "aac", "-b:a", "160k", str(cut)])

        # Pass 2: platform size + captions.
        w, h = SIZES[fmt]
        vf = (f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}" if fmt == "reel"
              else f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2")
        if opt.captions:
            cues = captions_from_whisper(cut, language) or captions_from_script(script, probe_duration(cut))
            write_srt(cues, tmp / "captions.srt")
            margin = 300 if fmt == "reel" else 60
            style = (f"FontSize={opt.font_size},Bold=1,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
                     f"BorderStyle=1,Outline=2,Alignment=2,MarginV={margin // 4}")
            vf += f",subtitles=captions.srt:force_style='{style}'"
        # Run inside the temp dir so the subtitles path needs no escaping.
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-y", "-i", str(cut), "-vf", vf,
             "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p",
             "-r", "30", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(output)],
            capture_output=True, text=True, cwd=tmp)
        if proc.returncode != 0:
            raise VideoError(f"ffmpeg failed: {proc.stderr[-800:]}")
    return output


def run(store: Store, script_id: int, source: Path, out_dir: Path,
        language: str = "en", opt: Options | None = None) -> int:
    script = store.get_script(script_id)
    if script["status"] != "approved":
        raise PermissionError(f"Script {script_id} is not approved (gate G3). Run: mira approve script {script_id}")
    output = out_dir / f"mira_script{script_id}_{script['format']}_{source.stem}.mp4"
    edit(source, output, script["format"], script["body"], language, opt)
    return store.add_video(script_id, source.resolve(), output)
