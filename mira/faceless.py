"""Faceless videos: a whole reel made from the approved script. No recording, no upload.

    voice()     reads the script aloud with a free voice and notes when each word is said
    moments()   cuts the script into short moments (a new picture every few seconds), timed by that voice
    direct()    one model call: for every moment, the kind of shot, what to search for and the word to highlight
    gather()    free stock clips and pictures for each moment (Pixabay, and Pexels if you add its free key)
    plan()      scenes and word-by-word captions, in frames
    render()    Remotion (motion graphics, film look) or, if Node isn't set up, FFmpeg only

Free voices, in order: Microsoft Edge's online voices (pip install edge-tts, no key, needs internet), then the voice
built into Windows (offline). Only search words go to Pixabay and Pexels, and only the script text goes to the voice.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import logging
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import pictures
from .http import request
from .retry import ClassifiedError, FailureClass

log = logging.getLogger("mira.faceless")
W, H, FPS = 1080, 1920, 30
VIDEO_DIR = Path(__file__).resolve().parents[1] / "video"
SHOT_WORDS = 8                 # a new shot about every three seconds
OVERLAP = 0.4                  # seconds two shots share while one turns into the next
KINDS = ("clip", "photo", "illustration", "title", "number")
VISUAL_KINDS = ("clip", "photo", "illustration")
VOICES = {"en": "en-IN-PrabhatNeural", "hi": "hi-IN-MadhurNeural"}
MAX_CLIP_BYTES = 40_000_000
MAX_SEARCHES = 28              # Pixabay allows 100 requests a minute; stay well under it
CACHE_HOURS = 24               # Pixabay asks for search results to be kept for 24 hours
MEDIA = {".mp3", ".m4a", ".wav", ".ogg", ".aac"}


class FacelessError(ClassifiedError):
    def __init__(self, message: str, failure: FailureClass = FailureClass.PERMANENT):
        super().__init__(failure, message)


@dataclass
class Voice:
    path: Path
    words: list[tuple[float, float, str]]      # (start s, end s, word)
    seconds: float
    engine: str


@dataclass
class Made:
    video: Path
    voice: Voice
    cues: list[tuple[float, float, str]]       # subtitle lines, for the .srt
    scenes: list[dict[str, Any]]
    renderer: str
    notes: list[str] = field(default_factory=list)


def settings_of(profile: dict[str, Any]) -> dict[str, Any]:
    return {"voice": "", "rate": "+0%", "music_volume": 0.12, "renderer": "auto", **(profile.get("faceless") or {})}


def _tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise FacelessError(f"{name} is not installed. Install FFmpeg first.", FailureClass.PERMISSION)
    return path


def _run(args: list[str], cwd: Path | None = None, timeout: float = 1800) -> str:
    try:
        done = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd,
                              timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise FacelessError(f"{Path(args[0]).name} took too long", FailureClass.TRANSIENT) from exc
    if done.returncode:
        raise FacelessError(f"{Path(args[0]).stem} failed: {(done.stderr or done.stdout)[-700:]}")
    return done.stderr + done.stdout


def seconds_of(path: Path) -> float:
    out = _run([_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)], timeout=120)
    try:
        return float(json.loads(out[out.index("{"):])["format"]["duration"])
    except (ValueError, KeyError) as exc:
        raise FacelessError(f"Could not read {path.name}.", FailureClass.VALIDATION) from exc


# ------------------------------------------------------------------ voice

def narration(body: dict[str, Any]) -> str:
    return " ".join(" ".join(s["narration"].split()) for s in body["segments"] if s["narration"].strip())


def language_of(body: dict[str, Any]) -> str:
    return str(body.get("language") or "en").lower()[:2]


def voice_problem() -> str | None:
    """None when this computer has a free voice; otherwise what to install."""
    if importlib.util.find_spec("edge_tts") or sys.platform == "win32":
        return None
    return "No voice is set up. Run: pip install edge-tts"


def voice(text: str, language: str, folder: Path, cfg: dict[str, Any],
          engines: list[Callable[[str, str, dict[str, Any], Path], list]] | None = None) -> Voice:
    """The script read aloud, with when each word is said. Tries each free voice in turn."""
    folder.mkdir(parents=True, exist_ok=True)
    if engines is None:
        engines = []
        if importlib.util.find_spec("edge_tts"):
            engines.append(_edge)
        if sys.platform == "win32":
            engines.append(_windows)
    if not engines:
        raise FacelessError("No voice is set up. Run: pip install edge-tts", FailureClass.PERMISSION)
    problems = []
    for engine in engines:
        try:
            path, words = engine(text, language, cfg, folder)
            seconds = seconds_of(path)
            if seconds < 1:
                raise FacelessError("the voice came back empty", FailureClass.TRANSIENT)
            if not words or len(words) < len(text.split()) * 0.5:
                words = _heard(path, language) or estimate(text, seconds)
            return Voice(path, words, seconds, getattr(engine, "__name__", "voice").strip("_"))
        except Exception as exc:  # noqa: BLE001 - try the next voice
            log.warning("Voice %s failed (%s): %s", getattr(engine, "__name__", "?"), type(exc).__name__, exc)
            problems.append(f"{getattr(engine, '__name__', 'voice').strip('_')}: {str(exc)[:160]}")
    raise FacelessError("No voice worked. " + "; ".join(problems), FailureClass.TRANSIENT)


def own_voice(recording: Path, text: str, language: str, folder: Path) -> Voice:
    """Your own recording of the script (audio, or a video whose sound is used): no AI voice at all."""
    out = folder / "voice_you.m4a"
    _run([_tool("ffmpeg"), "-hide_banner", "-y", "-i", str(recording), "-vn", "-ac", "1", "-ar", "48000",
          "-c:a", "aac", "-b:a", "192k", str(out)], timeout=600)
    seconds = seconds_of(out)
    if seconds < 3:
        raise FacelessError("Your recording is under 3 seconds. Read the whole script and send it again.",
                            FailureClass.VALIDATION)
    return Voice(out, _heard(out, language) or estimate(text, seconds), seconds, "you")


def _edge(text: str, language: str, cfg: dict[str, Any], folder: Path) -> tuple[Path, list]:
    """Microsoft Edge's free online voices: natural, with the time of every word."""
    import edge_tts

    name = cfg.get("voice") or VOICES.get(language, VOICES["en"])
    out = folder / "voice_edge.mp3"

    async def talk() -> list:
        words, audio = [], bytearray()
        speaker = edge_tts.Communicate(text, name, rate=str(cfg.get("rate") or "+0%"), boundary="WordBoundary")
        async for chunk in speaker.stream():
            if chunk["type"] == "audio":
                audio.extend(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start = chunk["offset"] / 10_000_000
                words.append((start, start + chunk["duration"] / 10_000_000, chunk["text"]))
        out.write_bytes(bytes(audio))
        return words

    last: Exception | None = None
    for attempt in range(3):
        try:
            return out, asyncio.run(talk())
        except Exception as exc:  # noqa: BLE001 - network hiccups: wait and try again
            last = exc
            time.sleep(2 * (attempt + 1))
    raise FacelessError(f"the online voice failed: {type(last).__name__}", FailureClass.TRANSIENT)


_SAPI = r"""
param([string]$TextFile, [string]$WavFile)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$speaker = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
  $speaker.SetOutputToWaveFile($WavFile)
  $speaker.Speak([IO.File]::ReadAllText($TextFile, [Text.Encoding]::UTF8))
} finally { $speaker.Dispose() }
"""


def _windows(text: str, language: str, cfg: dict[str, Any], folder: Path) -> tuple[Path, list]:
    """The voice built into Windows: offline and always there, less natural."""
    script, words, out = folder / "voice.ps1", folder / "voice.txt", folder / "voice_windows.wav"
    script.write_text(_SAPI, encoding="utf-8")
    words.write_text(text, encoding="utf-8")       # the text goes in a file, never on the command line
    _run([shutil.which("powershell") or "powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
          "-File", str(script), str(words), str(out)], timeout=600)
    return out, []


def _heard(path: Path, language: str) -> list | None:
    """Real word times from speech recognition, when it is on this computer (see speech.py)."""
    try:
        from . import speech
        found = speech.words(path, language)
        return [(float(a), float(b), str(w)) for a, b, w in found] if found else None
    except Exception as exc:  # noqa: BLE001 - estimates are fine
        log.warning("Speech recognition for word times failed (%s)", type(exc).__name__)
        return None


def estimate(text: str, seconds: float) -> list[tuple[float, float, str]]:
    """Word times shared out by word length, when the voice doesn't say them."""
    said = text.split()
    if not said:
        return []
    lead = min(0.15, seconds * 0.05)
    weights = [len(w) + 2 + (4 if w.endswith((".", "?", "!")) else 1 if w.endswith(",") else 0) for w in said]
    unit, t, out = (seconds - 2 * lead) / sum(weights), lead, []
    for word, weight in zip(said, weights):
        out.append((round(t, 3), round(t + weight * unit, 3), word))
        t += weight * unit
    return out


def spoken(text: str, words: list) -> list[tuple[float, float, str]]:
    """The voice's word times with the script's own spelling and punctuation, when the counts match."""
    said = text.split()
    if len(said) == len(words):
        return [(a, b, w) for (a, b, _), w in zip(words, said)]
    return [(a, b, str(w)) for a, b, w in words]


# ------------------------------------------------------------------ moments

def moments(body: dict[str, Any], words: list, seconds: float) -> list[dict[str, Any]]:
    """The script cut into shots of about SHOT_WORDS words, ending at a sentence end where one is near,
    each timed by when the voice reaches it."""
    shots, at = [], 0
    total = sum(len(s["narration"].split()) for s in body["segments"]) or 1
    for seg in body["segments"]:
        said = seg["narration"].split()
        first = True
        while said:
            take = min(len(said), SHOT_WORDS)
            ends = [i + 1 for i in range(max(take - 3, 0), min(len(said), take + 3)) if said[i].endswith((".", "?", "!", ","))]
            if ends and len(said) > take:
                take = min(ends, key=lambda i: abs(i - SHOT_WORDS))
            if len(said) - take < 3:             # never leave a tiny shot at the end of a part
                take = len(said)
            piece, said = said[:take], said[take:]
            shots.append({"first_word": at, "count": len(piece), "words": " ".join(piece),
                          "claim_ids": (seg.get("claim_ids") or []) if first else [],
                          "headline": (seg.get("on_screen_text") or "") if first else ""})
            at += len(piece)
            first = False
    scale = len(words) / total if words else 0
    for shot in shots:
        n = min(int(shot["first_word"] * scale), len(words) - 1) if words else 0
        shot["start"] = words[n][0] if words and shot["first_word"] else 0.0
    for shot, nxt in zip(shots, shots[1:] + [None]):
        shot["end"] = nxt["start"] if nxt else seconds
    return [s for s in shots if s["end"] - s["start"] > 0.3] or [
        {"first_word": 0, "count": total, "words": narration(body), "claim_ids": [], "headline": "",
         "start": 0.0, "end": seconds}]


# ------------------------------------------------------------------ art direction

def direct(model: Any, shots: list[dict[str, Any]], topic: str, note: str = "") -> list[dict[str, Any]]:
    """For every moment: kind of shot, two searches, the word to highlight, and a short headline or number."""
    lines = "\n".join(f"{i + 1}. {s['words']}" for i, s in enumerate(shots))
    prompt = ("You direct a faceless short video: no presenter, only a voiceover over cinematic stock footage, "
              "pictures and animated text. These are its moments, in order. For each moment choose:\n"
              "- kind: \"clip\" (stock video, best for most moments), \"photo\", \"illustration\" (for abstract "
              "ideas), \"title\" (an animated headline on a dark background; use for the first moment and for at "
              "most one moment in five), or \"number\" (when the moment says one striking number)\n"
              "- searches: two stock searches of 2 or 3 plain English words, best first, for something a viewer "
              "instantly connects with the words: people doing things, places, objects, nature, cities, technology. "
              "No brand names, no text in the picture, never the same search twice\n"
              "- keyword: the one word of the moment to highlight\n"
              "- headline: for title and number moments, at most 5 words; otherwise empty\n"
              "- number: for number moments, the number as written (like 40% or 2 million); otherwise empty\n"
              'Answer as JSON: {"moments": [{"kind": "...", "searches": ["...", "..."], "keyword": "...", '
              '"headline": "...", "number": "..."}]}\n\n'
              f"The video is about: {topic[:200]}\n\n" + lines + pictures.wish(note))
    try:
        answer, _ = model.generate_json(prompt, temperature=0.3)
        found = answer["moments"] if isinstance(answer, dict) else []
    except Exception as exc:  # noqa: BLE001 - the video must still be made
        log.warning("Art direction unavailable (%s): using the script's own words", type(exc).__name__)
        found = []
    out = []
    for i, shot in enumerate(shots):
        item = found[i] if i < len(found) and isinstance(found[i], dict) else {}
        kind = str(item.get("kind", "")).lower()
        if kind not in KINDS:
            kind = "title" if i == 0 else "clip"
        number = str(item.get("number") or "")[:14]
        if kind == "number" and not number:
            kind = "clip"
        asked = [str(q)[:60] for q in item.get("searches") or [] if isinstance(q, str) and q.strip()]
        out.append({"kind": kind, "searches": (asked + pictures._keywords(shot["words"]))[:3],
                    "keyword": str(item.get("keyword") or "")[:30],
                    "headline": " ".join(str(item.get("headline") or shot.get("headline") or "").split()[:6])[:48],
                    "number": number})
    return out


# ------------------------------------------------------------------ stock clips and pictures

def _cached(folder: Path, name: str, fetch: Callable[[], Any]) -> Any:
    """Search results kept for 24 hours (Pixabay's rule). The key never goes into the name."""
    path = folder / "search-cache" / (hashlib.sha256(name.encode()).hexdigest()[:24] + ".json")
    if path.is_file() and time.time() - path.stat().st_mtime < CACHE_HOURS * 3600:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            pass
    data = fetch()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


def pixabay_videos(key: str, query: str, folder: Path, call: Callable[..., bytes] = request) -> list[dict[str, Any]]:
    def fetch() -> list[dict[str, Any]]:
        hits = json.loads(call("https://pixabay.com/api/videos/?" + urllib.parse.urlencode(
            {"key": key, "q": query[:100], "safesearch": "true", "per_page": 12}), retries=2))["hits"]
        out = []
        for h in hits:
            files = [f for f in (h.get("videos") or {}).values() if f.get("url") and f.get("width")]
            files = [f for f in files if (f.get("size") or 0) <= MAX_CLIP_BYTES and f["width"] <= 2600]
            if not files:
                continue
            best = max(files, key=lambda f: (min(f["height"], 1920) * min(f["width"], 1920)))
            out.append({"source": "pixabay", "id": h["id"], "media": "video", "url": best["url"],
                        "width": best["width"], "height": best["height"], "tags": h.get("tags", ""),
                        "thumb": best.get("thumbnail") or "", "seconds": h.get("duration") or 0,
                        "page": h.get("pageURL", ""), "credit": f"Pixabay ({h.get('user', 'creator')})"})
        return out
    return _cached(folder, f"pixabay-video|{query}", fetch)


def pixabay_images(key: str, query: str, kind: str, folder: Path,
                   call: Callable[..., bytes] = request) -> list[dict[str, Any]]:
    def fetch() -> list[dict[str, Any]]:
        hits = json.loads(call("https://pixabay.com/api/?" + urllib.parse.urlencode(
            {"key": key, "q": query[:100], "image_type": kind, "safesearch": "true", "per_page": 12,
             "orientation": "vertical"}), retries=2))["hits"]
        return [{"source": "pixabay", "id": h["id"], "media": "image", "url": h["largeImageURL"],
                 "width": h.get("imageWidth", 0), "height": h.get("imageHeight", 0), "tags": h.get("tags", ""),
                 "thumb": h.get("previewURL", ""), "page": h.get("pageURL", ""),
                 "credit": f"Pixabay ({h.get('user', 'creator')})"} for h in hits if h.get("largeImageURL")]
    return _cached(folder, f"pixabay-{kind}|{query}", fetch)


def pexels_videos(key: str, query: str, folder: Path, call: Callable[..., bytes] = request) -> list[dict[str, Any]]:
    def fetch() -> list[dict[str, Any]]:
        found = json.loads(call("https://api.pexels.com/videos/search?" + urllib.parse.urlencode(
            {"query": query[:100], "orientation": "portrait", "size": "medium", "per_page": 10}),
            headers={"Authorization": key}, retries=2))["videos"]
        out = []
        for v in found:
            files = [f for f in v.get("video_files") or [] if f.get("link") and f.get("width") and f.get("height")
                     and f.get("file_type") == "video/mp4" and f["width"] <= 2600 and f["height"] <= 2600]
            if not files:
                continue
            best = min(files, key=lambda f: abs(f["height"] - 1920))
            out.append({"source": "pexels", "id": v["id"], "media": "video", "url": best["link"],
                        "width": best["width"], "height": best["height"], "tags": v.get("url", "").replace("-", " "),
                        "thumb": v.get("image", ""), "seconds": v.get("duration") or 0, "page": v.get("url", ""),
                        "credit": f"Pexels ({(v.get('user') or {}).get('name', 'creator')})"})
        return out
    return _cached(folder, f"pexels-video|{query}", fetch)


def score(item: dict[str, Any], query: str) -> float:
    """Words of the search found in the item's tags, plus a little for tall pictures that fill a reel."""
    tags = set(re.findall(r"[a-z]+", str(item.get("tags", "")).lower()))
    hits = sum(1 for w in query.lower().split() if w in tags or w.rstrip("s") in tags)
    tall = 0.5 if item.get("height", 0) >= item.get("width", 1) else 0
    return hits + tall


def best(items: list[dict[str, Any]], query: str, used: set[str]) -> dict[str, Any] | None:
    fresh = [i for i in items if f"{i['source']}:{i['id']}" not in used]
    top = max(fresh, key=lambda i: score(i, query), default=None)    # max keeps the provider's order on ties
    return top if top and score(top, query) >= 1 else (fresh[0] if fresh else None)


def download(item: dict[str, Any], folder: Path, call: Callable[..., bytes] = request) -> Path:
    if not item["url"].startswith("https://"):
        raise FacelessError("A stock file address was not secure.", FailureClass.POLICY)
    ext = ".mp4" if item["media"] == "video" else (Path(urllib.parse.urlparse(item["url"]).path).suffix.lower() or ".jpg")
    if ext not in (".mp4", ".jpg", ".jpeg", ".png", ".webp"):
        ext = ".jpg"
    path = folder / f"{item['source']}_{int(item['id'])}_{item['media']}{ext}"
    if not path.is_file() or not path.stat().st_size:
        folder.mkdir(parents=True, exist_ok=True)
        data = call(item["url"], retries=2, timeout=120, limit=MAX_CLIP_BYTES + 1_000_000)
        partial = path.with_suffix(path.suffix + ".part")
        partial.write_bytes(data)
        partial.replace(path)
    return path


def gather(shots: list[dict[str, Any]], keys: dict[str, str | None], folder: Path,
           call: Callable[..., bytes] = request) -> list[str]:
    """A stock clip or picture for every moment that needs one. Returns notes about what couldn't be found."""
    used: set[str] = set()
    notes, searches = [], 0
    pixabay, pexels = keys.get("pixabay"), keys.get("pexels")
    if not (pixabay or pexels):
        for shot in shots:
            shot.setdefault("visual", None)
        return ["No PIXABAY_API_KEY or PEXELS_API_KEY, so moments without a real picture use animated text."]
    for shot in shots:
        if shot.get("visual"):                    # a real picture or clip was already found for this moment
            continue
        shot["visual"] = None
        want = shot["kind"] if shot["kind"] in VISUAL_KINDS else "clip"     # titles get a dim clip behind them
        for query in shot["searches"]:
            if searches >= MAX_SEARCHES:
                break
            options: list[dict[str, Any]] = []
            try:
                searches += 1
                if want == "clip":
                    if pexels:
                        options += pexels_videos(pexels, query, folder, call)
                    if pixabay:
                        options += pixabay_videos(pixabay, query, folder, call)
                if not options and pixabay:
                    options += pixabay_images(pixabay, query, "illustration" if want == "illustration" else "photo",
                                              folder, call)
            except Exception as exc:  # noqa: BLE001 - never log the address: it holds the key
                log.warning("Stock search '%s' failed (%s)", query, type(exc).__name__)
                continue
            pick = best(options, query, used)
            if not pick:
                continue
            try:
                shot["visual"] = {**pick, "path": str(download(pick, folder / "files", call))}
                used.add(f"{pick['source']}:{pick['id']}")
                break
            except Exception as exc:  # noqa: BLE001
                log.warning("Stock download failed (%s)", type(exc).__name__)
        if shot["visual"] is None and shot["kind"] in VISUAL_KINDS:
            shot["kind"] = "title"
            shot["headline"] = shot["headline"] or " ".join(shot["words"].split()[:5])
    missing = sum(1 for s in shots if s["visual"] is None and s["kind"] == "title")
    if missing > len(shots) // 2:
        notes.append("Few stock pictures were found, so many shots are animated text.")
    return notes


def real_first(model: Any, shots: list[dict[str, Any]], hub: Any, folder: Path, topic: str,
               budget: Any = None, fetch: Callable[..., bytes] | None = None) -> list[str]:
    """Real pictures and clips (carousel_media.for_shots) for the moments that name a real thing."""
    from . import carousel_media
    wanted = [s for s in shots if s["kind"] in VISUAL_KINDS]
    found = carousel_media.for_shots(model, wanted, folder, hub=hub, topic=topic, budget=budget, max_clips=4,
                                     fetch=fetch)
    used = []
    for shot, real in zip(wanted, found):
        if real.get("file"):
            shot["visual"] = {"source": real["source"], "id": real["url"], "media": "video" if real["clip"] else "image",
                              "url": real["url"], "path": real["file"], "credit": real["credit_full"]}
            used.append(real["credit_full"])
    return [f"Real pictures: {'; '.join(used)}"] if used else []


# ------------------------------------------------------------------ scenes and captions

def _key_word(word: str, keyword: str) -> bool:
    bare = word.strip(".,!?;:\"'()").lower()
    return bool(bare) and (bare == keyword.lower() or any(c.isdigit() for c in bare))


def plan(shots: list[dict[str, Any]], words: list, seconds: float, proofs: list[dict | None] | None = None) -> dict:
    total = max(1, round(seconds * FPS))
    scenes = []
    for i, shot in enumerate(shots):
        a, b = round(shot["start"] * FPS), round(shot["end"] * FPS)
        if b <= a:
            continue
        visual = shot.get("visual") or {}
        scenes.append({"from": a, "to": b, "kind": shot["kind"], "media": visual.get("media", ""),
                       "src": visual.get("path", ""), "keyword": shot.get("keyword", ""),
                       "headline": shot.get("headline", ""), "number": shot.get("number", ""),
                       "move": ("in", "left", "out", "right")[i % 4],
                       "proof": (proofs[i] if proofs and i < len(proofs) else None)})
    if not scenes:
        scenes = [{"from": 0, "to": total, "kind": "title", "media": "", "src": "", "keyword": "", "headline": "",
                   "number": "", "move": "in", "proof": None}]
    scenes[0]["from"], scenes[-1]["to"] = 0, total
    for s, nxt in zip(scenes, scenes[1:]):        # no gaps between scenes
        s["to"] = nxt["from"]

    captions, line = [], []

    def flush() -> None:
        if line:
            keyword = next((s["keyword"] for s in scenes if s["from"] <= line[0][0] * FPS < s["to"]), "")
            starts = [round(a * FPS) for a, _, _ in line]
            captions.append({"from": starts[0], "to": round(line[-1][1] * FPS) + 4,
                             "words": [{"text": w.strip('"'), "at": at, "key": _key_word(w, keyword)}
                                       for (_, _, w), at in zip(line, starts)]})
            line.clear()

    for w in words:
        line.append(w)
        if len(line) == 4 or w[2].endswith((".", "?", "!", ",")) or sum(len(x[2]) for x in line) > 20:
            flush()
    flush()
    for c, nxt in zip(captions, captions[1:]):
        c["to"] = min(c["to"], nxt["from"])
    return {"frames": total, "scenes": scenes, "captions": captions}


def cue_lines(words: list) -> list[tuple[float, float, str]]:
    """Subtitle lines of up to 5 words for the .srt file."""
    out = []
    for i in range(0, len(words), 5):
        group = words[i:i + 5]
        out.append((group[0][0], group[-1][1], " ".join(w for _, _, w in group)))
    return out


# ------------------------------------------------------------------ sound

def music(folder: Path, seed: str) -> Path | None:
    """One of your own music files from data/music (optional), the same one for the same video."""
    files = sorted(p for p in folder.glob("*") if p.suffix.lower() in MEDIA) if folder.is_dir() else []
    return random.Random(seed).choice(files) if files else None


def soundtrack(voice_path: Path, song: Path | None, volume: float, seconds: float, out: Path) -> Path:
    """The voice at -14 LUFS (what Instagram and YouTube expect), with your music quietly under it."""
    if song:
        graph = (f"[0:a]aresample=48000,loudnorm=I=-14:TP=-1.5:LRA=11[v];[1:a]aresample=48000,volume={volume:.3f},"
                 f"afade=t=in:d=1,afade=t=out:st={max(seconds - 2, 0):.2f}:d=2[m];"
                 "[v][m]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,aresample=48000[a]")
        args = ["-i", str(voice_path), "-stream_loop", "-1", "-i", str(song), "-filter_complex", graph, "-map", "[a]"]
    else:
        args = ["-i", str(voice_path), "-af", "aresample=48000,loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000"]
    _run([_tool("ffmpeg"), "-hide_banner", "-y", *args, "-t", f"{seconds:.3f}", "-c:a", "aac", "-b:a", "192k",
          "-ac", "2", str(out)])
    return out


# ------------------------------------------------------------------ pictures fitted to the reel

FIT = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1,fps={FPS}"
GRADE = "eq=contrast=1.06:saturation=0.9,colorbalance=rs=0.03:bs=-0.03:rh=0.04:bh=-0.04,vignette=PI/5"


DIM = "eq=brightness=-0.16:saturation=0.75"


def fit_clip(src: Path, dst: Path, seconds: float, grade: bool = False, dim: bool = False) -> Path:
    """A stock clip as an exact-length 1080x1920 silent video (looped if it is too short)."""
    _run([_tool("ffmpeg"), "-hide_banner", "-y", "-stream_loop", "-1", "-i", str(src), "-t", f"{seconds:.3f}",
          "-vf", FIT + ("," + GRADE if grade else "") + ("," + DIM if dim else ""), "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
          "-pix_fmt", "yuv420p", str(dst)])
    return dst


def fit_photo(src: Path, dst: Path, seconds: float, move: str, dim: bool = False) -> Path:
    """A still picture as a slow camera move (FFmpeg-only videos)."""
    frames = max(2, round(seconds * FPS))
    zoom = {"in": f"1.0+0.12*on/{frames}", "out": f"1.12-0.12*on/{frames}"}.get(move, "1.10")
    x = {"left": f"(iw-iw/zoom)*(1-on/{frames})", "right": f"(iw-iw/zoom)*on/{frames}"}.get(move, "(iw-iw/zoom)/2")
    vf = (f"scale={W * 2}:{H * 2}:force_original_aspect_ratio=increase,crop={W * 2}:{H * 2},setsar=1,"
          f"zoompan=z='{zoom}':x='{x}':y='(ih-ih/zoom)/2':d=1:s={W}x{H}:fps={FPS},{GRADE}" + (f",{DIM}" if dim else ""))
    _run([_tool("ffmpeg"), "-hide_banner", "-y", "-loop", "1", "-framerate", str(FPS), "-i", str(src),
          "-frames:v", str(frames), "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
          "-pix_fmt", "yuv420p", str(dst)])
    return dst


def backdrop(dst: Path, seconds: float, n: int) -> Path:
    """A slowly moving dark colour field for text shots without a picture."""
    colours = (("0x1c2a5e", "0x5b2d75"), ("0x123844", "0x2f6a80"), ("0x3a2413", "0x7a4a1e"))[n % 3]
    for source in (f"gradients=s={W}x{H}:c0={colours[0]}:c1={colours[1]}:speed=0.008:d={seconds:.3f}:r={FPS}",
                   f"color=c={colours[0]}:s={W}x{H}:d={seconds:.3f}:r={FPS}"):
        try:
            _run([_tool("ffmpeg"), "-hide_banner", "-y", "-f", "lavfi", "-i", source, "-vf", "vignette=PI/6",
                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p", str(dst)])
            return dst
        except FacelessError:
            continue                                    # older FFmpeg without gradients: plain colour
    raise FacelessError("Couldn't make a background.")


# ------------------------------------------------------------------ render: Remotion

def remotion_ready() -> bool:
    return bool(shutil.which("node")) and (VIDEO_DIR / "node_modules" / "remotion").is_dir()


def render_remotion(scenes: dict[str, Any], audio: Path, dst: Path, work: Path,
                    runner: Callable[[Path], None] | None = None) -> Path:
    public = work / "public"
    public.mkdir(parents=True, exist_ok=True)
    props = json.loads(json.dumps(scenes))
    for n, scene in enumerate(props["scenes"]):
        if not scene["src"]:
            continue
        if scene["media"] == "video":
            seconds = (scene["to"] - scene["from"]) / FPS + 2 * OVERLAP
            scene["src"] = fit_clip(Path(scene["src"]), public / f"shot{n:02}.mp4", seconds).name
        else:
            name = f"shot{n:02}{Path(scene['src']).suffix.lower()}"
            shutil.copy2(scene["src"], public / name)
            scene["src"] = name
    shutil.copy2(audio, public / "sound.m4a")
    job = work / "job.json"
    job.write_text(json.dumps({"id": "Faceless", "publicDir": str(public), "output": str(dst.resolve()),
                               "props": {**props, "audio": "sound.m4a", "overlap": round(OVERLAP * FPS)}}),
                   encoding="utf-8")
    if runner:
        runner(job)
    else:
        _run([shutil.which("node") or "node", "motion.mjs", str(job)], cwd=VIDEO_DIR, timeout=7200)
    if not dst.is_file() or not dst.stat().st_size:
        raise FacelessError("The motion graphics render made no file.")
    return dst


# ------------------------------------------------------------------ render: FFmpeg only

def _ass_time(frame: int) -> str:
    cs = round(frame * 100 / FPS)
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02}:{s:02}.{cs:02}"


def _ass_text(text: str) -> str:
    return re.sub(r"[{}\\]", "", text).replace("\n", " ")


def ass(scenes: dict[str, Any]) -> str:
    """Captions (the word being said in gold) and animated headlines, for FFmpeg's subtitle drawing."""
    head = ("[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\n"
            "ScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
            "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
            "MarginL, MarginR, MarginV, Encoding\n"
            "Style: Caption,Segoe UI Black,78,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,-1,0,0,0,100,100,0,0,1,"
            "5,3,2,80,80,430,1\n"
            "Style: Headline,Segoe UI Black,104,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,"
            "4,4,5,90,90,0,1\n"
            "Style: Big,Segoe UI Black,260,&H0057D2FF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,"
            "6,5,5,60,60,0,1\n"
            "Style: Proof,Segoe UI,40,&H00F0F0F0,&H00FFFFFF,&H00000000,&HB4000000,-1,0,0,0,100,100,0,0,3,"
            "14,0,8,90,90,170,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    events = []
    for s in scenes["scenes"]:
        a, b = _ass_time(s["from"] + 3), _ass_time(s["to"])
        if s["kind"] == "number" and s["number"]:
            events.append(f"Dialogue: 2,{a},{b},Big,,0,0,0,,{{\\fad(150,150)\\t(0,350,\\fscx100\\fscy100)"
                          f"\\fscx60\\fscy60\\pos(540,820)}}{_ass_text(s['number'])}")
            if s["headline"]:
                events.append(f"Dialogue: 2,{a},{b},Headline,,0,0,0,,{{\\fad(250,150)\\pos(540,1060)\\fs64}}"
                              f"{_ass_text(s['headline']).upper()}")
        elif s["kind"] == "title" and s["headline"]:
            events.append(f"Dialogue: 2,{a},{b},Headline,,0,0,0,,{{\\fad(200,150)\\fscx120\\fscy120"
                          f"\\t(0,400,\\fscx100\\fscy100)\\pos(540,860)}}{_ass_text(s['headline']).upper()}")
        if s.get("proof"):
            p = s["proof"]
            text = " | ".join(filter(None, [p.get("publisher"), p.get("stamp", "").lower()]))
            events.append(f"Dialogue: 1,{a},{b},Proof,,0,0,0,,{{\\fad(200,200)}}{_ass_text(text)}")
    for c in scenes["captions"]:
        for i, w in enumerate(c["words"]):
            end = c["words"][i + 1]["at"] if i + 1 < len(c["words"]) else c["to"]
            if end <= w["at"]:
                continue
            parts = []
            for j, x in enumerate(c["words"][:i + 1]):
                text = _ass_text(x["text"])
                parts.append(f"{{\\c&H0057D2FF&}}{text}{{\\c&H00FFFFFF&}}" if j == i else text)
            fade = "{\\fad(80,0)}" if i == 0 else ""
            events.append(f"Dialogue: 3,{_ass_time(w['at'])},{_ass_time(end)},Caption,,0,0,0,,{fade}"
                          + " ".join(parts))
    return head + "\n".join(events) + "\n"


def render_ffmpeg(scenes: dict[str, Any], audio: Path, dst: Path, work: Path) -> Path:
    parts, cross, list_ = [], OVERLAP, scenes["scenes"]
    for n, s in enumerate(list_):
        seconds = (s["to"] - s["from"]) / FPS + (cross if n + 1 < len(list_) else 0)
        out = work / f"part{n:02}.mp4"
        dim = s["kind"] in ("title", "number")          # text on top reads better on a darker picture
        if s["src"] and s["media"] == "video":
            fit_clip(Path(s["src"]), out, seconds, grade=True, dim=dim)
        elif s["src"]:
            fit_photo(Path(s["src"]), out, seconds, s["move"], dim=dim)
        else:
            backdrop(out, seconds, n)
        parts.append(out)
    (work / "faceless.ass").write_text(ass(scenes), encoding="utf-8")
    inputs = [x for p in parts for x in ("-i", str(p.name))]
    chain, last = [], "[0:v]"
    for n in range(1, len(parts)):
        kind = ("fade", "smoothleft", "fadeblack", "circleopen", "slideup")[n % 5]
        offset = list_[n]["from"] / FPS
        chain.append(f"{last}[{n}:v]xfade=transition={kind}:duration={cross}:offset={offset:.3f}[x{n}]")
        last = f"[x{n}]"
    chain.append(f"{last}format=yuv420p,ass=faceless.ass[v]")
    graph = ";".join(chain)
    _run([_tool("ffmpeg"), "-hide_banner", "-y", *inputs, "-i", str(audio.resolve()), "-filter_complex", graph,
          "-map", "[v]", "-map", f"{len(parts)}:a", "-c:v", "libx264", "-preset", "medium", "-crf", "19",
          "-pix_fmt", "yuv420p", "-r", str(FPS), "-c:a", "aac", "-b:a", "192k", "-shortest",
          "-movflags", "+faststart", str(dst.resolve())], cwd=work, timeout=3600)
    return dst


# ------------------------------------------------------------------ the whole thing

def make(body: dict[str, Any], out: Path, *, model: Any, profile: dict[str, Any], keys: dict[str, str | None],
         data_dir: Path, topic: str, note: str = "", proofs: Callable[[list[str]], dict | None] | None = None,
         voices: list | None = None, runner: Callable[[Path], None] | None = None,
         call: Callable[..., bytes] = request, recording: Path | None = None, hub: Any = None,
         budget: Any = None) -> Made:
    """Make the faceless reel from an approved script into `out`. With `hub` (media_providers), a moment that names a
    real thing (a person, a place, a machine) gets a real public-domain photo or clip first; stock fills the rest."""
    cfg = settings_of(profile)
    text = narration(body)
    if not text:
        raise FacelessError("The script has no lines to read.", FailureClass.VALIDATION)
    notes: list[str] = []
    work = Path(tempfile.mkdtemp(prefix="mira_faceless_"))
    try:
        said = (own_voice(recording, text, language_of(body), work) if recording
                else voice(text, language_of(body), work, cfg, voices))
        words = spoken(text, said.words)
        if said.engine not in ("edge", "you"):
            notes.append("Used the voice built into Windows (install edge-tts for a more natural voice).")
        shots = moments(body, words, said.seconds)
        for shot, d in zip(shots, direct(model, shots, topic, note)):
            shot.update(d)
        if hub is not None:
            notes += real_first(model, shots, hub, work / "real", topic, budget)
        notes += gather(shots, keys, data_dir / "stock", call)
        shown: set[str] = set()
        cards = []
        for shot in shots:
            card = proofs(shot["claim_ids"]) if proofs and shot["claim_ids"] else None
            cards.append(card if card and card.get("title") not in shown else None)
            if card:
                shown.add(card.get("title"))
        scenes = plan(shots, words, said.seconds, cards)
        song = music(data_dir / "music", topic)
        sound = soundtrack(said.path, song, float(cfg["music_volume"]), said.seconds, work / "sound.m4a")
        if song:
            notes.append(f"Music: {song.name}")
        renderer = "ffmpeg"
        want = cfg["renderer"]
        if want in ("auto", "remotion") and (remotion_ready() or runner):
            try:
                render_remotion(scenes, sound, out, work, runner)
                renderer = "remotion"
            except Exception as exc:  # noqa: BLE001 - FFmpeg can still make the video
                if want == "remotion":
                    raise
                log.warning("Motion graphics render failed, using FFmpeg: %s", str(exc)[-300:])
                notes.append("The motion graphics render failed, so FFmpeg made a simpler version.")
        elif want == "remotion":
            raise FacelessError("Remotion isn't set up: run npm install in the video folder.", FailureClass.PERMISSION)
        if renderer == "ffmpeg":
            render_ffmpeg(scenes, sound, out, work)
        kept = Path(out).with_name(Path(out).stem + "_voice" + said.path.suffix)
        shutil.copy2(said.path, kept)
        return Made(out, Voice(kept, said.words, said.seconds, said.engine), cue_lines(words), shots, renderer, notes)
    finally:
        shutil.rmtree(work, ignore_errors=True)
