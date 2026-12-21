"""Learn from top reels: study how the most-watched AI reels are made. For research only.

Once a week (or `mira learn-reels`): find the most-viewed recent AI shorts, download a few with your own
AnyVideo app's command line, listen to them with faster-whisper, measure cuts and pacing, have Gemini note the
hook, structure and editing in its own words, then delete the videos.

Nothing from anyone's video is kept or reused: no video, no sound, no frames, no transcript. Only short notes
about technique, in data/top_reels/ on this computer (never on GitHub).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

from . import apify, speech
from .agents import agent1_trend_research as a1
from .llm import LLMError
from .retry import ClassifiedError, FailureClass
from .safety import DATA_RULE, fence

log = logging.getLogger("mira.top_reels")

FOLDER = "top_reels"
SEARCHES = ("AI tools #shorts", "AI news #shorts", "ChatGPT tips #shorts")
PER_RUN = 3                    # few downloads: enough to learn from, small on your internet and free limits
EVERY_DAYS = 7
MAX_SECONDS = 180              # longer isn't a reel
KEEP = 30                      # notes kept; older ones drop off
FRAME_AT = (0.4, 1.5, 3.0)     # seconds (the hook), then three points through the video
FRAME_SHARES = (0.35, 0.6, 0.9)
VIDEO = (".mp4", ".mkv", ".webm", ".mov")

SCHEMA = {"type": "OBJECT", "properties": {
    "hook_type": {"type": "STRING"}, "hook": {"type": "STRING"},
    "structure": {"type": "ARRAY", "items": {"type": "STRING"}},
    "storytelling": {"type": "STRING"}, "editing": {"type": "STRING"}, "pacing": {"type": "STRING"},
    "captions": {"type": "STRING"}, "on_screen_text": {"type": "STRING"},
    "takeaways": {"type": "ARRAY", "items": {"type": "STRING"}}},
    "required": ["hook_type", "hook", "structure", "storytelling", "editing", "pacing", "takeaways"]}

PROMPT = """You study why short videos get watched, to teach a small creator technique.
{data_rule}
The video below is someone else's. Describe HOW it is made, in your own words. Never quote its lines, and give no
advice that means copying its words, story, footage or look-alike branding.

Title and numbers: {about}
What is said, with the second each part starts:
{said}
The pictures are frames from 0.4 s, 1.5 s, 3 s, then about 35%, 60% and 90% through.

Answer as JSON: hook_type (a few words), hook (what the first 3 seconds do, one sentence), structure (the beats in
order, a few words each), storytelling, editing (cuts, zooms, b-roll, graphics), pacing, captions (style),
on_screen_text (style), takeaways (at most 4 short instructions any creator could apply to their own video)."""


# ------------------------------------------------------------------ settings and AnyVideo

def _read(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def anyvideo_folder(data_dir: Path, env: dict[str, str]) -> Path | None:
    """Where your AnyVideo source is: ANYVIDEO_DIR, or the folder you gave `mira learn-reels --anyvideo`."""
    where = (env.get("ANYVIDEO_DIR") or "").strip() or _read(data_dir / FOLDER / "config.json").get("anyvideo", "")
    return Path(where) if where else None


def set_anyvideo(data_dir: Path, folder: Path) -> None:
    folder = folder.resolve()
    if not (folder / "cli.py").is_file():
        raise ValueError(f"No cli.py in {folder}. That isn't AnyVideo with the command line.")
    _write(data_dir / FOLDER / "config.json", {"anyvideo": str(folder)})


def anyvideo(folder: Path, args: list[str], timeout: int = 900,
             run: Callable[..., Any] = subprocess.run) -> list[dict[str, Any]]:
    """Run AnyVideo's command line with its own Python, and read the JSON it prints."""
    python = folder / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file() or not (folder / "cli.py").is_file():
        raise ClassifiedError(FailureClass.PERMISSION, f"AnyVideo isn't ready in {folder} (needs cli.py and .venv).")
    safe = {k: v for k, v in os.environ.items()                       # AnyVideo needs none of Mira's keys
            if not re.search(r"KEY|TOKEN|SECRET|CODE|PASSWORD|IG_", k, re.IGNORECASE)}
    done = run([str(python), str(folder / "cli.py"), *args], capture_output=True, text=True, encoding="utf-8",
               errors="replace", timeout=timeout, cwd=str(folder),
               env={**safe, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"})
    lines = [line for line in (done.stdout or "").splitlines() if line.startswith("{")]
    if not lines:
        raise ClassifiedError(FailureClass.TRANSIENT, f"AnyVideo gave no answer: {(done.stderr or '')[-300:]}")
    answer = json.loads(lines[-1])
    if answer.get("error"):
        raise ClassifiedError(FailureClass.TRANSIENT, f"AnyVideo: {answer['error']}")
    return answer.get("results") or []


# ------------------------------------------------------------------ find

def find(o: Any, folder: Path, seen: set[str], count: int = PER_RUN,
         call: Callable[..., list[dict[str, Any]]] = anyvideo) -> list[dict[str, Any]]:
    """The most-viewed recent AI reels not studied yet. Free first: YouTube (no key), then an Instagram hashtag
    reel if your app is allowed to search them; Apify only when both find nothing, within its monthly cap."""
    terms = o.profile["ai_terms"]

    def about_ai(title: str) -> bool:
        return a1.is_about_ai(a1.Observation("youtube", "VIDEO", title, "https://www.youtube.com/"), terms)

    found: dict[str, dict[str, Any]] = {}
    for query in SEARCHES:
        try:
            for v in call(folder, ["search", query, "--limit", "25", "--period", "week"]):
                seconds, url = v.get("seconds") or 0, str(v.get("url") or "")
                if url.startswith("https://") and url not in seen and 5 <= seconds <= MAX_SECONDS \
                        and about_ai(str(v.get("title") or "")):
                    found[url] = {**v, "platform": "youtube"}
        except (ClassifiedError, subprocess.TimeoutExpired, ValueError) as exc:
            log.warning("YouTube search failed: %s", exc)
    picks = sorted(found.values(), key=lambda v: v.get("views") or 0, reverse=True)[:count]

    try:
        posts = a1.fetch_instagram(o.env, list(o.profile.get("instagram_hashtags") or [])[:2])
        reel = next((p for p in posts if "/reel/" in p.url and p.url not in seen), None)
        if reel:
            picks = picks[:max(count - 1, 0)] + [{"url": reel.url, "title": reel.title, "channel": reel.publisher,
                                                  "views": None, "platform": "instagram"}]
    except ClassifiedError as exc:
        log.info("Instagram reels skipped: %s", exc)

    if not picks and (o.env.get("APIFY_TOKEN") or "").strip():
        limits = a1.apify_limits(o.profile)
        spent, _ = apify.month_spend(o.env, 0, limits.max_usd_per_run)
        if spent < apify.MONTHLY_CAP_USD:
            try:
                o.budget.reserve("apify", "top_reels")
                rows = apify.run_actor(o.env, apify.YOUTUBE_ACTOR, apify.youtube_input("AI tools", limits), limits)
                picks = [{"url": r["url"], "title": str(r.get("title") or ""), "channel": r.get("channelName"),
                          "views": r.get("viewCount"), "platform": "youtube"} for r in rows
                         if str(r.get("url", "")).startswith("https://www.youtube.com/") and r["url"] not in seen]
                picks = sorted(picks, key=lambda v: v["views"] or 0, reverse=True)[:count]
            except Exception as exc:  # noqa: BLE001 - the last resort failing just means nothing today
                log.warning("Apify search failed: %s", exc)
    return picks


# ------------------------------------------------------------------ study one video

def _ffmpeg(*args: str, binary: str = "ffmpeg") -> subprocess.CompletedProcess:
    return subprocess.run([shutil.which(binary) or binary, *args], capture_output=True, timeout=600)


def measure(video: Path, words: list) -> tuple[dict[str, Any], list[bytes]]:
    """Length, cuts, speaking speed, and six frames for Gemini to look at."""
    probe = _ffmpeg("-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video),
                    binary="ffprobe")
    seconds = float(probe.stdout.decode().strip() or 0)
    scenes = _ffmpeg("-i", str(video), "-an", "-vf", "select='gt(scene,0.3)',showinfo", "-f", "null", "-")
    cuts = len(re.findall(rb"pts_time:", scenes.stderr))
    frames = []
    for n, at in enumerate([*FRAME_AT, *(seconds * s for s in FRAME_SHARES)]):
        out = video.parent / f"frame{n}.jpg"
        _ffmpeg("-v", "error", "-y", "-ss", f"{min(at, max(seconds - 0.2, 0)):.2f}", "-i", str(video), "-frames:v", "1",
                "-vf", "scale=360:-2", str(out))
        if out.is_file():
            frames.append(out.read_bytes())
    numbers = {"seconds": round(seconds, 1), "cuts": cuts, "seconds_per_shot": round(seconds / (cuts + 1), 1),
               "words_per_second": round(len(words) / seconds, 1) if seconds else 0,
               "words_in_first_3s": sum(1 for w in words if w[0] < 3)}
    return numbers, frames


def _said(words: list) -> str:
    lines = [f"{chunk[0][0]:.1f}s: " + " ".join(w[2] for w in chunk)
             for chunk in (words[i:i + 10] for i in range(0, len(words), 10))]
    return "\n".join(lines)[:6000] or "(no speech heard)"


def judge(o: Any, about: str, said: str, frames: list[bytes]) -> dict[str, Any]:
    """One Gemini call per video, counted against the daily limit like every other."""
    model = o.gateway.model
    reservation = o.budget.reserve(model.provider, "top_reels")
    try:
        got, _ = model.generate_json(PROMPT.format(data_rule=DATA_RULE, about=fence("about", about),
                                                   said=fence("speech", said)),
                                     temperature=0.2, images=frames, schema=SCHEMA)
    finally:
        o.budget.record(reservation)
    if not isinstance(got, dict) or not got.get("takeaways") or not got.get("hook"):
        raise LLMError("The notes on this video came back incomplete.")
    text = lambda v: re.sub(r"\s+", " ", str(v or "")).strip()[:300]          # noqa: E731
    return {**{k: text(got.get(k)) for k in ("hook_type", "hook", "storytelling", "editing", "pacing", "captions",
                                             "on_screen_text")},
            "structure": [text(x) for x in got.get("structure") or []][:8],
            "takeaways": [text(x) for x in got.get("takeaways") or []][:4]}


def study(o: Any, folder: Path, pick: dict[str, Any], call: Callable[..., list[dict[str, Any]]] = anyvideo,
          listen: Callable[[Path, str], list | None] = speech.words,
          look: Callable[..., tuple] = measure) -> dict[str, Any]:
    """Download one video into a temporary folder, take notes, and delete it (also when something fails)."""
    with tempfile.TemporaryDirectory(prefix="mira-reel-", ignore_cleanup_errors=True) as tmp:
        results = call(folder, ["download", pick["url"], "--out", tmp])
        files = [Path(f) for r in results if r.get("status") == "success" for f in r.get("files", [])
                 if f.lower().endswith(VIDEO)]
        if not files:
            raise ClassifiedError(FailureClass.TRANSIENT,
                                  (results[0].get("message") if results else "") or "Nothing was downloaded.")
        words = listen(files[0], "auto")            # many top reels aren't English
        if words is None:
            raise ClassifiedError(FailureClass.PERMISSION, "No speech recognition (faster-whisper) on this computer.")
        numbers, frames = look(files[0], words)
        about = f"{pick.get('title')} | {pick.get('channel')} | views: {pick.get('views') or 'unknown'} | {numbers}"
        notes = judge(o, about, _said(words), frames)
    return {"url": pick["url"], "title": str(pick.get("title") or "")[:140], "channel": pick.get("channel"),
            "views": pick.get("views"), "platform": pick.get("platform"),
            "studied_on": dt.date.today().isoformat(), "numbers": numbers, **notes}


# ------------------------------------------------------------------ run, keep, use

def _report(reels: list[dict[str, Any]]) -> str:
    out = ["# What top AI reels do", "", "Research notes only. Stays on this computer.", ""]
    for r in reversed(reels):
        n = r["numbers"]
        out += [f"## {r['title']}", f"{r['url']}  ({r.get('views') or '?'} views, studied {r['studied_on']})",
                f"- Length {n['seconds']} s, a new shot every {n['seconds_per_shot']} s, "
                f"{n['words_per_second']} words a second",
                f"- Hook ({r['hook_type']}): {r['hook']}", f"- Structure: {' > '.join(r['structure'])}",
                f"- Storytelling: {r['storytelling']}", f"- Editing: {r['editing']}", f"- Pacing: {r['pacing']}",
                f"- Captions: {r['captions']}", f"- On-screen text: {r['on_screen_text']}",
                *[f"- Try: {t}" for t in r["takeaways"]], ""]
    return "\n".join(out)


def due(data_dir: Path, env: dict[str, str], now: dt.date | None = None) -> bool:
    """Weekly, and only after you have set up AnyVideo for it."""
    if not anyvideo_folder(data_dir, env):
        return False
    last = _read(data_dir / FOLDER / "notes.json").get("run_on", "")
    return not last or ((now or dt.date.today()) - dt.date.fromisoformat(last)).days >= EVERY_DAYS


def run(o: Any, count: int = PER_RUN, **tools: Any) -> str:
    """Study up to `count` new top reels and save the notes."""
    data_dir = o.settings.data_dir
    folder = anyvideo_folder(data_dir, o.env)
    if not folder:
        raise ValueError('Tell Mira where AnyVideo is once: mira learn-reels --anyvideo "<its folder>"')
    path = data_dir / FOLDER / "notes.json"
    kept = _read(path)
    reels = kept.get("reels", [])
    call = tools.get("call", anyvideo)
    picks = find(o, folder, {r["url"] for r in reels}, min(count, 5), call=call)
    learned, problems = 0, []
    _write(path, {**kept, "reels": reels, "run_on": dt.date.today().isoformat()})   # a failed run waits a week too
    for pick in picks:
        try:
            reels.append(study(o, folder, pick, **tools))
            learned += 1
        except Exception as exc:  # noqa: BLE001 - one bad video must not stop the others
            log.warning("Couldn't study %s: %s", pick["url"], exc)
            problems.append(str(exc)[:160])
            continue
        reels = reels[-KEEP:]
        _write(path, {"run_on": dt.date.today().isoformat(), "reels": reels})
        (data_dir / FOLDER / "REELS.md").write_text(_report(reels), encoding="utf-8")
    if not picks:
        return "No new top reels found this time."
    return f"Studied {learned} of {len(picks)} top reels. Notes: {data_dir / FOLDER / 'REELS.md'}" + (
        f" Problems: {'; '.join(problems)}" if problems else "")


def lessons(data_dir: Path) -> str:
    """What the script writer is told: technique from the latest reels. "" until something has been studied."""
    reels = _read(data_dir / FOLDER / "notes.json").get("reels", [])[-6:]
    if not reels:
        return ""
    tips = list(dict.fromkeys(t for r in reversed(reels) for t in r.get("takeaways", [])[:2]))[:8]
    hooks = list(dict.fromkeys(r["hook_type"] for r in reversed(reels) if r.get("hook_type")))[:4]
    return ("Hook styles that are working: " + ", ".join(hooks) + ".\n" + "\n".join("- " + t for t in tips))[:900]
