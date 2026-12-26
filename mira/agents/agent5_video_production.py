"""Agent 5: Video Production (blueprint doc 16).

Turns the approved script and YOUR recordings into a master video:
recording brief and shot list -> asset ingestion and validation (originals are
never changed) -> transcription (Whisper if installed, otherwise your script) ->
scene matching and pickup list -> edit plan (every timeline segment traced to a
source clip) -> pause cuts and loudness -> platform size and captions ->
render -> QA (black frames, frozen frames, silence, loudness, duration, aspect)
-> master version for your review (gate G4). produce_faceless() makes the master from the script alone
(AI voice and stock footage, see mira/faceless.py) and then goes through the same QA and review. Only the approved master version
can go to Agent 6. FFmpeg is free: https://ffmpeg.org/download.html
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .. import (audio_enhancer, background_engine, caption_engine, contracts, editorial_qa, framing, pictures, renderer,
                speech, studio, video_notes, visual_intelligence)
from ..db import Database, insert, transition
from ..retry import ClassifiedError, FailureClass
from ..timeline_engine import Timeline, save_candidate, save_decisions, save_provider_status, save_timeline
from ..util import checksum, new_id, now, ref_uri

log = logging.getLogger(__name__)
ACTOR = "agent5"
PROFILES = {"SHORT": {"size": (1080, 1920), "aspect": "9:16"},
            "DOCUMENTARY": {"size": (1920, 1080), "aspect": "16:9"}}
ALLOWED_INPUT = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
MAX_INPUT_BYTES = 8 * 1024 ** 3                    # 8 GB per clip
RIGHTS_OK = {"CREATOR_OWNED", "LICENSED", "PERMISSION", "PUBLIC_DOMAIN", "CC0", "CC_BY", "CC_BY_SA", "GENERATED_DISCLOSED"}


class VideoError(ClassifiedError):
    def __init__(self, message: str, failure: FailureClass = FailureClass.PERMANENT):
        super().__init__(failure, message)


@dataclass
class Options:
    silence_db: float = -35.0      # quieter than this counts as a pause
    min_pause: float = 0.6         # only cut pauses longer than this (seconds)
    keep_pad: float = 0.15         # keep a little air around speech (seconds)
    loudness: float = -14.0        # target loudness (LUFS) used by most social apps
    captions: bool = True
    font_size: int = 13
    whisper: bool = True           # use faster-whisper if it is installed
    models: Path | None = None     # face and person models; with them, reels get the framed Remotion edit
    style: str = "black"           # black: you on black; visual: photos and proof cards on top, you below
    shots: Callable[[dict, float], list] | None = None    # the visual look's photos and proof cards
    remove: list | None = None     # [asset id, start, end]: parts of the recording you asked to cut
    # --- the intelligent editor (off here so older callers behave exactly as before; Mira's own app turns it on)
    smart: bool = False            # transcribe the original, cut fillers/repeats/pauses by word, captions from words
    level: str = "balanced"        # conservative | balanced | aggressive
    word_source: Callable[..., list | None] | None = None   # (path, language, detail) -> words; default: speech.words
    enhance_audio: bool = False    # write a cleaned copy of the voice (never over the original) and use it in the edit
    background: str = "original"   # original | blur | subtle_blur | gradient | studio | image | video
    background_file: Path | None = None
    media_hub: Any = None          # a media_providers.MediaHub: with one, the editor adds archival/illustrative visuals


# ------------------------------------------------------------------ FFmpeg helpers

def _tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise VideoError(f"{name} is not installed. Install FFmpeg first.", FailureClass.PERMISSION)
    return path


def _run(args: list[str], cwd: Path | None = None, timeout: float = 3600) -> str:
    try:
        proc = subprocess.run(args, capture_output=True, text=True, cwd=cwd, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise VideoError(f"{Path(args[0]).name} took too long", FailureClass.TRANSIENT) from exc
    if proc.returncode != 0:
        raise VideoError(f"{Path(args[0]).name} failed: {proc.stderr[-800:]}")
    return proc.stderr + proc.stdout


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def probe(path: Path) -> dict[str, Any]:
    """Media metadata: duration, size, frame rate, audio channels and codecs."""
    out = subprocess.run([_tool("ffprobe"), "-v", "error", "-show_entries",
                          "format=duration,format_name:stream=codec_type,codec_name,width,height,r_frame_rate,channels",
                          "-of", "json", str(path)], capture_output=True, text=True, check=False, timeout=120)
    try:
        info = json.loads(out.stdout)
        duration = float(info["format"]["duration"])
    except (KeyError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise VideoError(f"Could not read the video {path.name}; it may be corrupt or incomplete.",
                         FailureClass.VALIDATION) from exc
    video = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    audio = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    fps = None
    if video and video.get("r_frame_rate", "0/0") != "0/0":
        num, _, den = video["r_frame_rate"].partition("/")
        fps = round(float(num) / float(den or 1), 3)
    return {"duration": round(duration, 3), "container": info["format"].get("format_name"),
            "width": video.get("width") if video else None, "height": video.get("height") if video else None,
            "frame_rate": fps, "video_codec": video.get("codec_name") if video else None,
            "audio_codec": audio.get("codec_name") if audio else None,
            "audio_channels": audio.get("channels") if audio else None}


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


def write_srt(cues: list[tuple[float, float, str]], path: Path) -> None:
    lines = []
    for n, (a, b, text) in enumerate(cues, 1):
        lines += [str(n), f"{_srt_time(a)} --> {_srt_time(b)}", text.replace("\n", " "), ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def captions_from_script(narration: list[str], duration: float, size: int = 5) -> list[tuple[float, float, str]]:
    """Spread the approved script's words over the edited video (used when Whisper is not installed)."""
    words = " ".join(narration).split()
    if not words or duration <= 0:
        return []
    per_word = duration / len(words)
    out, t = [], 0.0
    for i in range(0, len(words), size):
        chunk = words[i:i + size]
        out.append((t, t + len(chunk) * per_word, " ".join(chunk)))
        t += len(chunk) * per_word
    return out


def transcribe(path: Path, language: str) -> list[tuple[float, float, str]] | None:
    """Speech to text with word timings, free and on your own computer (see speech.py)."""
    try:
        words = speech.words(path, language)
    except Exception as exc:                 # transcription failure must not stop the edit (doc 16 §11)
        log.warning("Transcription failed, using the script instead: %s", exc)
        return None
    if not words:
        return None
    lines: list[list] = [[]]
    for word in words:                       # up to 5 words a line; a pause starts a new one
        if lines[-1] and (len(lines[-1]) == 5 or word[0] - lines[-1][-1][1] > 0.6):
            lines.append([])
        lines[-1].append(word)
    return [speech.line(group) for group in lines]


# ------------------------------------------------------------------ intake and brief

def _approved_script(db: Database, script_version_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    v = db.get("a4_script_versions", "version_id", script_version_id)
    if v["state"] != "APPROVED":
        raise PermissionError("The script is not approved yet (gate G3).")
    body = json.loads(v["content_json"])
    if checksum(body) != v["checksum"]:
        raise ValueError("Script content does not match its checksum.")
    return v, body


def recording_brief(db: Database, script_version_id: str) -> tuple[str, dict[str, Any]]:
    """Shot list and presenter guidance for the approved script. Returns (session ID, brief)."""
    _, body = _approved_script(db, script_version_id)
    profile = PROFILES[body["format"]]
    shots = [{"shot": i + 1, "segment_id": s["segment_id"], "kind": s["kind"], "say": s["narration"],
              "about_seconds": round(s["end_seconds"] - s["start_seconds"]),
              "on_screen_text": s["on_screen_text"], "visual": s["visual_direction"],
              "b_roll": s["b_roll"]} for i, s in enumerate(body["segments"])]
    brief = {
        "script_version_id": script_version_id, "format": body["format"], "language": body["language"],
        "frame": f"{profile['size'][0]}x{profile['size'][1]} ({profile['aspect']})",
        "guidance": ["You record the presenter footage and voice yourself.",
                     "Quiet room, light on your face, phone at eye level, record a 5 second test first.",
                     "Read each shot as written; facts must not change. Pauses are cut for you.",
                     "If you fluff a line, pause two seconds and say it again; keep going."],
        "shots": shots,
        "synthetic_visuals_to_disclose": [b["description"] for s in body["segments"] for b in s["b_roll"]
                                          if b.get("synthetic")],
        "say_with_care": body["uncertainty_and_disclosure_notes"],
    }
    session_id = new_id()
    with db.tx() as con:
        insert(con, "a5_recording_sessions", {"session_id": session_id, "script_version_id": script_version_id,
                                              "brief_json": json.dumps(brief, ensure_ascii=False),
                                              "created_at": now()})
    return session_id, brief


def ingest(db: Database, path: Path, *, rights_basis: str = "CREATOR_OWNED", attribution: str | None = None,
           kind: str = "ORIGINAL", synthetic: bool = False, disclosure: str | None = None) -> str:
    """Register a recording or media file. The original is never modified; edits make new derived assets."""
    path = Path(path).resolve()
    if not path.is_file():
        raise VideoError(f"File not found: {path.name}. If an upload was cut off, send it again.",
                         FailureClass.VALIDATION)
    if kind == "ORIGINAL" and path.suffix.lower() not in ALLOWED_INPUT:
        raise VideoError(f"Unsupported file type {path.suffix}; use mp4, mov, mkv, webm or m4v.",
                         FailureClass.VALIDATION)
    if path.stat().st_size > MAX_INPUT_BYTES:
        raise VideoError("The file is larger than 8 GB; split it into parts.", FailureClass.VALIDATION)
    meta = probe(path) if kind in ("ORIGINAL", "DERIVED") else {}
    digest = file_sha256(path)
    existing = db.one("SELECT asset_id FROM a5_assets WHERE checksum = ? AND kind = ?", (digest, kind))
    if existing:                                   # same file sent twice: one asset
        return existing["asset_id"]
    asset_id = new_id()
    with db.tx() as con:
        insert(con, "a5_assets", {"asset_id": asset_id, "kind": kind, "path": str(path), "checksum": digest,
                                  "parent_asset_id": None, "generated": int(synthetic),
                                  "metadata_json": json.dumps(meta), "created_at": now()})
        insert(con, "a5_asset_rights", {"asset_id": asset_id, "rights_basis": rights_basis.upper(),
                                        "attribution": attribution, "synthetic": int(synthetic),
                                        "disclosure": disclosure})
    return asset_id


def _derived(con, path: Path, kind: str, parent: str | None, meta: dict[str, Any] | None = None) -> str:
    asset_id = new_id()
    insert(con, "a5_assets", {"asset_id": asset_id, "kind": kind, "path": str(path), "checksum": file_sha256(path),
                              "parent_asset_id": parent, "generated": 0, "metadata_json": json.dumps(meta or {}),
                              "created_at": now()})
    insert(con, "a5_asset_rights", {"asset_id": asset_id, "rights_basis": "CREATOR_OWNED", "attribution": None,
                                    "synthetic": 0, "disclosure": None})
    return asset_id


def validate_assets(db: Database, asset_ids: list[str]) -> list[dict[str, Any]]:
    problems, assets = [], []
    for aid in asset_ids:
        a = db.get("a5_assets", "asset_id", aid)
        rights = db.get("a5_asset_rights", "asset_id", aid)
        meta = json.loads(a["metadata_json"])
        p = Path(a["path"])
        if not p.is_file() or file_sha256(p) != a["checksum"]:
            problems.append(f"{p.name}: missing or changed since it was added")
        if rights["rights_basis"] not in RIGHTS_OK:
            problems.append(f"{p.name}: licence is not clear ({rights['rights_basis']}); confirm the rights first")
        if rights["synthetic"] and not rights["disclosure"]:
            problems.append(f"{p.name}: AI-generated media needs a disclosure line")
        if a["kind"] == "ORIGINAL":
            if not meta.get("video_codec") or not meta.get("audio_codec"):
                problems.append(f"{p.name}: needs both picture and sound")
            if (meta.get("duration") or 0) < 1:
                problems.append(f"{p.name}: shorter than one second")
        assets.append({**a, "meta": meta, "rights": rights})
    if problems:
        failure = FailureClass.POLICY if any("licence" in x or "disclosure" in x for x in problems) \
            else FailureClass.VALIDATION
        raise VideoError("; ".join(problems), failure)
    return assets


# ------------------------------------------------------------------ production

def _step(db: Database, project_id: str, to: str, correlation_id: str, reason: str = "") -> None:
    with db.tx() as con:
        transition(con, "a5_edit_projects", project_id, to, actor_type="agent", actor_id=ACTOR,
                   correlation_id=correlation_id, reason=reason)


def produce(db: Database, script_version_id: str, asset_ids: list[str], out_dir: Path, *, workflow_id: str,
            correlation_id: str, opt: Options | None = None,
            transcriber: Callable[[Path, str], list[tuple[float, float, str]] | None] = transcribe) -> str:
    """Make a master video version from your recordings. Returns the master version ID (READY_FOR_REVIEW)."""
    opt = opt or Options()
    _, body = _approved_script(db, script_version_id)
    profile_name = body["format"]
    project_id = new_id()
    with db.tx() as con:
        insert(con, "a5_edit_projects", {"project_id": project_id, "workflow_id": workflow_id,
                                         "script_version_id": script_version_id, "state": "QUEUED",
                                         "profile": profile_name, "created_at": now(), "updated_at": now()})
    try:
        return _produce(db, project_id, body, asset_ids, Path(out_dir), correlation_id, opt, transcriber)
    except BaseException as exc:
        with db.tx() as con:
            state = con.execute("SELECT state FROM a5_edit_projects WHERE project_id = ?", (project_id,)).fetchone()[0]
            if state not in ("FAILED", "READY_FOR_REVIEW", "CANCELLED"):
                transition(con, "a5_edit_projects", project_id, "FAILED", actor_type="agent", actor_id=ACTOR,
                           correlation_id=correlation_id, reason=str(exc)[:400])
        raise


def _concat_rough(originals: list[dict[str, Any]], timeline: list[dict[str, Any]], rough: Path, width: int,
                  height: int, loudness: float) -> None:
    """The original cut-and-join render (used when the smart editor is off)."""
    inputs, parts, labels = [], [], []
    index = {a["asset_id"]: n for n, a in enumerate(originals)}
    for a in originals:
        inputs += ["-i", a["path"]]
    for i, seg in enumerate(timeline):
        n, (s, e) = index[seg["asset"]["asset_id"]], seg["src"]
        parts.append(f"[{n}:v]trim=start={s:.3f}:end={e:.3f},setpts=PTS-STARTPTS,"
                     f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                     f"crop={width}:{height},setsar=1,fps=30[v{i}]")
        # first_pts=0 first: a webcam's sound often starts after its picture, and that gap must be kept
        parts.append(f"[{n}:a]aresample=48000:first_pts=0,atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS,"
                     f"aformat=channel_layouts=stereo[a{i}]")
        labels.append(f"[v{i}][a{i}]")
    parts.append(f"{''.join(labels)}concat=n={len(timeline)}:v=1:a=1[v][araw]")
    parts.append(f"[araw]loudnorm=I={loudness}:TP=-1.5:LRA=11,aresample=48000[a]")
    _run([_tool("ffmpeg"), "-hide_banner", "-y", *inputs, "-filter_complex", ";".join(parts),
          "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
          "-c:a", "aac", "-b:a", "192k", str(rough)])


def _smart_report(db: Database, project_id: str, smart: studio.Smart, tl: Timeline, work: Path, out_dir: Path,
                  opt: Options) -> tuple[dict[str, Any], list[tuple[Path, str]]]:
    """Save the timeline, the edit decisions and their reports; describe the smart edit for the QA report."""
    tag = f"mira_{project_id[:8]}"
    extras: list[tuple[Path, str]] = []
    decisions = [d for plan in smart.plans.values() for d in plan.decisions]
    problems = tl.validate()
    save_timeline(db, project_id, tl)
    save_decisions(db, project_id, decisions)
    edl = tl.save(out_dir / f"{tag}_timeline.json")
    reports = {aid: {"transcript": smart.transcripts[aid].to_dict(), **plan.report()} for aid, plan in smart.plans.items()}
    edit_report = out_dir / f"{tag}_edit_decisions.json"
    edit_report.write_text(json.dumps(reports, indent=2, ensure_ascii=False), encoding="utf-8")
    extras += [(edl, "REPORT"), (edit_report, "REPORT")]
    for ext in ("vtt", "ass"):
        if (work / f"captions.{ext}").is_file():
            shutil.copyfile(work / f"captions.{ext}", out_dir / f"{tag}.{ext}")
            extras.append((out_dir / f"{tag}.{ext}", "SUBTITLE"))
    speech_info = [{"engine": smart.transcripts[aid].engine, "words": len(smart.transcripts[aid].words),
                    "source": smart.transcripts[aid].source, "speakers": smart.transcripts[aid].speakers,
                    **{k: v for k, v in plan.report().items() if k not in ("decisions", "keep_ranges")}}
                   for aid, plan in smart.plans.items()]
    return {"smart_edit": {"level": smart.level, "speech": speech_info, "notes": smart.notes,
                           "timeline_problems": problems, "timeline_items": len(tl.items),
                           "edit_decision_report": edit_report.name, "timeline_file": edl.name}}, extras


def _register_visuals(db: Database, project_id: str, vplan: visual_intelligence.VisualPlan, hub, out_dir: Path,
                      first_position: int) -> dict[str, Any]:
    """Keep the pictures that were used (outside the temporary folder), record where each came from and under what
    licence, tie them to the timeline so Agent 6's licence list includes them, and store every candidate considered."""
    tag = f"mira_{project_id[:8]}"
    folder = out_dir / f"{tag}_media"
    folder.mkdir(parents=True, exist_ok=True)
    asset_of: dict[str, str] = {}
    credits: list[str] = []
    pos = first_position
    for it in vplan.items:
        if it.status == "skipped" or it.id not in vplan.media:
            continue
        src = vplan.media[it.id]
        keep = folder / f"{it.start:06.1f}_{src.name}"
        shutil.copyfile(src, keep)
        lic, prov = it.license, it.provenance
        generated = prov.get("authenticity") == "GENERATED"
        basis = "GENERATED_DISCLOSED" if generated else lic.get("basis", "")
        if basis not in RIGHTS_OK:           # defence in depth: nothing without a clear licence is ever kept
            it.status = "skipped"
            continue
        meta = {"role": "visual", "label": it.params.get("label"), "provenance": prov, "licence": lic,
                "source_page": prov.get("canonical_url")}
        with db.tx() as con:
            aid = _generated(con, keep, basis, lic.get("credit"), generated,
                             lic.get("credit") if generated else None, meta)
            insert(con, "a5_timeline_segments", {
                "segment_id": new_id(), "project_id": project_id, "position": pos, "source_asset_id": aid,
                "source_start": 0.0, "source_end": round(it.length, 3), "output_start": round(it.start, 3),
                "output_end": round(it.end, 3),
                "reason": f"visual: {it.params.get('label')} ({it.op}) - {prov.get('provider')} {prov.get('provider_item_id')}"})
        pos += 1
        it.params["asset_id"] = aid
        asset_of[it.id] = aid
        credits.append(f"{it.start:5.1f}-{it.end:5.1f}s  {it.params.get('label')}: {lic.get('credit', '')}  <{prov.get('canonical_url')}>")
    for rec in vplan.candidates:
        if rec.get("decision") == "INCLUDED" and not any(rec.get("asset_path") == str(vplan.media.get(i.id)) for i in vplan.items
                                                         if i.id in asset_of):
            rec["decision"] = "UNUSED"
        save_candidate(db, project_id, rec)
    if hub is not None:
        save_provider_status(db, hub.status() if hasattr(hub, "status") else {})
    credit_file = None
    if credits:
        credit_file = out_dir / f"{tag}_credits.txt"
        credit_file.write_text("Visuals in this video and where they come from:\n" + "\n".join(credits) + "\n", encoding="utf-8")
    return {"assets": asset_of, "credits_file": credit_file, "credits": credits}


def _produce(db: Database, project_id: str, body: dict[str, Any], asset_ids: list[str], out_dir: Path,
             correlation_id: str, opt: Options, transcriber) -> str:
    profile = PROFILES[body["format"]]
    _step(db, project_id, "ASSET_INGESTION", correlation_id)
    if not asset_ids:
        raise VideoError("No recordings were given.", FailureClass.VALIDATION)
    _step(db, project_id, "ASSET_VALIDATION", correlation_id)
    assets = validate_assets(db, asset_ids)
    originals = [a for a in assets if a["kind"] == "ORIGINAL"]
    if not originals:
        raise VideoError("At least one of your own recordings is needed.", FailureClass.VALIDATION)
    need = sum(Path(a["path"]).stat().st_size for a in originals) * 3
    out_dir.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(out_dir).free < need:          # never delete originals to make room
        raise VideoError("Not enough free disk space for the edit; free some space and try again.",
                         FailureClass.QUOTA_EXHAUSTED)

    _step(db, project_id, "TRANSCRIPTION", correlation_id)
    smart = studio.analyze(originals, body, opt.level, opt.word_source) if opt.smart else None
    # Edit planning: keep speech, cut what is not worth keeping; every output range maps to a source range.
    timeline, t = [], 0.0
    for a in originals:
        if smart and a["asset_id"] in smart.plans:       # word by word, from what was really said
            spans = list(smart.plans[a["asset_id"]].keep)
        else:                                            # plain silence detection
            spans = speech_segments(Path(a["path"]), a["meta"]["duration"], opt)
        spans = video_notes.cut(spans, [(s, e) for aid, s, e in opt.remove or [] if aid == a["asset_id"]])
        for s, e in spans:
            timeline.append({"asset": a, "src": (s, e), "out": (t, t + e - s)})
            t += e - s
    _step(db, project_id, "EDIT_PLANNING", correlation_id)
    with db.tx() as con:
        for i, seg in enumerate(timeline):
            insert(con, "a5_timeline_segments", {
                "segment_id": new_id(), "project_id": project_id, "position": i,
                "source_asset_id": seg["asset"]["asset_id"], "source_start": round(seg["src"][0], 3),
                "source_end": round(seg["src"][1], 3), "output_start": round(seg["out"][0], 3),
                "output_end": round(seg["out"][1], 3),
                "reason": "speech kept; fillers, repeats and long pauses removed" if smart and
                seg["asset"]["asset_id"] in smart.plans else "speech kept; longer pauses removed"})

    work = Path(tempfile.mkdtemp(prefix="mira_edit_"))
    try:
        _step(db, project_id, "ROUGH_CUT", correlation_id)
        rough = work / "rough.mp4"
        own_composition = smart is not None and (opt.media_hub is not None or opt.background != "original")
        # the framed reel look (framing.py) is kept by default; asking for pictures or a new background uses the editor's own composition
        framed_edit = bool(body["format"] == "SHORT" and opt.models and framing.ready(opt.models) and not own_composition)
        width, height = profile["size"]
        if framed_edit:         # keep the whole picture: framing.py chooses what to show
            width, height = (originals[0]["meta"][k] // 2 * 2 for k in ("width", "height"))
        tl = Timeline.from_spans([(seg["asset"]["asset_id"], seg["src"][0], seg["src"][1]) for seg in timeline],
                                 profile["size"], body["format"])
        audio_reports: list[audio_enhancer.AudioReport] = []
        enhanced: dict[str, Path] = {}
        if smart is not None and opt.enhance_audio:
            for a in originals:      # a separate cleaned file; the recording itself is only read
                rep_a = audio_enhancer.enhance(Path(a["path"]), work / f"clean_{a['asset_id'][:8]}.wav")
                audio_reports.append(rep_a)
                if rep_a.used and rep_a.path:
                    enhanced[a["asset_id"]] = rep_a.path
        if smart is not None:           # the shared timeline drives the render (fades at every join, peak limiter)
            renderer.render_base(tl, {a["asset_id"]: Path(a["path"]) for a in originals}, rough,
                                 size=(width, height), loudness=opt.loudness, audio=enhanced or None)
        else:
            _concat_rough(originals, timeline, rough, width, height, opt.loudness)
        rough_len = probe(rough)["duration"]
        bg_report = None
        if smart is not None and opt.background != "original" and not framed_edit:
            bg_out = work / "rough_bg.mp4"
            try:
                bg_report = background_engine.process(rough, bg_out, opt.background, opt.models, background=opt.background_file)
            except Exception as exc:       # a failed background never costs the video: the original one stays
                bg_report = background_engine.BackgroundReport(False, opt.background, f"background step failed ({str(exc)[:80]}); original kept")
            if bg_report.used and bg_out.is_file() and abs(probe(bg_out)["duration"] - rough_len) < 0.3:
                rough = bg_out
            elif bg_report.used:
                bg_report.used, bg_report.reason = False, "background output did not match the video length; original kept"
        vplan, face, avoid, labels = None, None, [], []
        if smart is not None and opt.media_hub is not None and not framed_edit and smart.transcripts:
            face = background_engine.detect_face(rough, opt.models, min(1.0, rough_len / 2))
            try:
                needs = visual_intelligence.analyze(studio.mapped_words(smart, tl), body["format"])
                vplan = visual_intelligence.plan(needs, tl, opt.media_hub, work / "media", face=face)
                if vplan.items:
                    composed = work / "composed.mp4"
                    try:
                        renderer.composite(tl, rough, vplan.media, composed)
                        if composed.is_file() and abs(probe(composed)["duration"] - rough_len) < 0.3:
                            rough = composed
                        else:
                            raise renderer.RenderError("composited video has the wrong length")
                    except renderer.RenderError as exc:
                        for it in vplan.items:
                            it.status = "skipped"
                        vplan.skipped.append({"sentence": "all", "why": f"pictures could not be added: {str(exc)[:100]}"})
                    for it in vplan.items:
                        if it.status != "skipped":
                            it.status = "applied"
                            g = it.params["geometry"]
                            avoid.append((it.start, it.end, (g["x"], g["y"], g["w"], g["h"])))
                            pad = int(tl.size[0] * 0.015)
                            labels.append({"start": it.start, "end": it.end, "text": it.params["label"],
                                           "x": g["x"] + pad, "y": g["y"] + pad})
            except Exception as exc:        # discovery never stops the edit
                log.warning("visual pass failed: %s", exc)
                if vplan is None:
                    vplan = visual_intelligence.VisualPlan([])
                vplan.skipped.append({"sentence": "all", "why": f"visual search failed: {str(exc)[:100]}"})

        # Transcription and scene matching: which script segments are missing from the recording?
        language = body["language"]
        narration = [s["narration"] for s in body["segments"]]
        cue_objs: list[caption_engine.Cue] | None = None
        captions_need_review = False
        unresolved = 0
        if smart is not None and len(smart.transcripts) == len(originals):
            cue_objs = studio.caption_cues(smart, tl)          # the words really said, at the times they were said
            unresolved = caption_engine.place(cue_objs, tl.size, body["format"], avoid)
            cues = caption_engine.legacy(cue_objs)
            caption_source = "transcript (original recording, word timings)"
        else:
            cues = transcriber(rough, language) if opt.whisper else None
            caption_source = "transcript" if cues else "approved script"
            cues = speech.spell(cues, " ".join(narration)) if cues and hasattr(cues[0][2], "times") else cues
            cues = cues or captions_from_script(narration, rough_len)
            captions_need_review = caption_source == "approved script"
        pickups = pickup_list(body, cues if caption_source != "approved script" else None, rough_len)

        _step(db, project_id, "FINAL_EDIT", correlation_id)
        srt = work / "captions.srt"
        if cue_objs is not None:
            srt.write_text(caption_engine.to_srt(cue_objs), encoding="utf-8")
            (work / "captions.vtt").write_text(caption_engine.to_vtt(cue_objs), encoding="utf-8")
            (work / "captions.ass").write_text(caption_engine.to_ass(cue_objs, tl.size, body["format"], labels), encoding="utf-8")
        else:
            write_srt(cues, srt)
        vf = "null"
        if opt.captions and cues and cue_objs is not None:
            vf = "ass=captions.ass"
        elif opt.captions and cues:
            margin = 48 if body["format"] == "SHORT" else 15   # of 288: below the chin, above the app buttons
            style = (f"FontSize={opt.font_size},Bold=1,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
                     f"BorderStyle=1,Outline=2,Alignment=2,MarginV={margin}")
            vf = f"subtitles=captions.srt:force_style='{style}'"

        if framed_edit:
            try:
                titled = framing.frame_person(rough, work / "framed.mp4", opt.models, opt.style,
                                              cues if opt.captions else [],
                                              pictures.retime(opt.shots(body, rough_len), cues, rough_len)
                                              if opt.shots and opt.style != "black" else [])
            except ValueError as exc:
                raise VideoError(str(exc)) from exc
            rough, vf = titled, "null"        # the text is already drawn

        _step(db, project_id, "RENDERING", correlation_id)
        out_name = f"mira_{project_id[:8]}_{body['format'].lower()}.mp4"
        final = _render(db, project_id, work, rough, None if framed_edit else vf, out_dir / out_name)

        _step(db, project_id, "QA", correlation_id)
        report = qa(final, body, profile, rough_len)
        report.update({"caption_source": caption_source, "pickups_needed": pickups,
                       "captions_need_review": captions_need_review})
        extras: list[tuple[Path, str]] = []
        if smart is not None:
            visuals = None
            if vplan is not None:
                visuals = _register_visuals(db, project_id, vplan, opt.media_hub, out_dir, len(timeline))
                if visuals["credits_file"]:
                    extras.append((visuals["credits_file"], "REPORT"))
            fields, more = _smart_report(db, project_id, smart, tl, work, out_dir, opt)
            extras += more
            report.update(fields)
            report["smart_edit"].update({
                "audio": [r.to_dict() for r in audio_reports], "background": bg_report.to_dict() if bg_report else None,
                "visuals": None if vplan is None else {
                    "needs": [n.to_dict() for n in vplan.needs], "used": len([i for i in vplan.items if i.status != "skipped"]),
                    "skipped": vplan.skipped, "provider_errors": vplan.provider_errors, "credits": visuals["credits"] if visuals else [],
                    "candidates_considered": len(vplan.candidates)}})
            mapped = studio.mapped_words(smart, tl)
            ed = editorial_qa.Report()
            editorial_qa.check_speech(ed, smart.transcripts, smart.plans, tl, studio.protect_words(body))
            editorial_qa.check_visuals(ed, tl, vplan, face)
            editorial_qa.check_background(ed, bg_report)
            editorial_qa.check_audio(ed, audio_reports)
            editorial_qa.check_captions(ed, cue_objs or [], mapped, body["format"], unresolved, cue_objs is None, tl)
            if captions_need_review:
                ed.add("captions", "based on a real transcript", False, "major",
                       "the recording could not be transcribed, so captions come from the approved script and need review")
            editorial_qa.merge_technical(ed, report)
            ed.add("timeline", "valid", not tl.validate(), "critical", "; ".join(tl.validate()))
            report["editorial_qa"] = ed.to_dict()
            report["production_ready"] = report["passed"] and ed.to_dict()["production_ready"]
        if not report["passed"]:
            raise VideoError("The render failed QA: " + "; ".join(report["failures"]))

        # Store master, subtitles, thumbnails, QA report; master version waits for your review.
        thumbs = thumbnails(final, out_dir, project_id, report["duration"])
        srt_out = out_dir / f"mira_{project_id[:8]}.srt"
        shutil.copyfile(srt, srt_out)
        report_path = out_dir / f"mira_{project_id[:8]}_qa.json"
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        with db.tx() as con:
            render_id = con.execute("SELECT render_id FROM a5_render_jobs WHERE project_id = ? AND state = "
                                    "'SUCCEEDED' ORDER BY attempt_no DESC", (project_id,)).fetchone()[0]
            master_asset = _derived(con, final, "DERIVED", originals[0]["asset_id"], probe(final))
            _derived(con, srt_out, "SUBTITLE", master_asset)
            for th in thumbs:
                _derived(con, th, "THUMBNAIL", master_asset)
            report_asset = _derived(con, report_path, "REPORT", master_asset)
            for extra, kind in extras:
                _derived(con, extra, kind, master_asset, {"role": extra.name})
            n = con.execute("SELECT COUNT(*) FROM a5_render_outputs r JOIN a5_edit_projects p ON "
                            "p.project_id = r.project_id WHERE p.script_version_id = (SELECT script_version_id "
                            "FROM a5_edit_projects WHERE project_id = ?)", (project_id,)).fetchone()[0]
            master_version_id = new_id()
            w, h = profile["size"]
            insert(con, "a5_render_outputs", {
                "master_version_id": master_version_id, "project_id": project_id, "render_id": render_id,
                "asset_id": master_asset, "version_no": n + 1, "checksum": file_sha256(final),
                "duration_seconds": report["duration"], "resolution": f"{w}x{h}",
                "aspect_ratio": profile["aspect"], "state": "READY_FOR_REVIEW", "created_at": now()})
            insert(con, "a5_qa_reports", {"qa_id": report_asset, "master_version_id": master_version_id,
                                          "passed": 1, "report_json": json.dumps(report, ensure_ascii=False),
                                          "created_at": now()})
            transition(con, "a5_edit_projects", project_id, "READY_FOR_REVIEW", actor_type="agent", actor_id=ACTOR,
                       correlation_id=correlation_id, reason="QA passed")
        return master_version_id
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ------------------------------------------------------------------ faceless: no recording at all

FACELESS = "faceless:"          # timeline reasons of a faceless edit start with this
AI_VOICE = "AI-generated voiceover (free text-to-speech)"


def is_faceless(db: Database, project_id: str) -> bool:
    return bool(db.one("SELECT 1 FROM a5_timeline_segments WHERE project_id = ? AND reason LIKE ? LIMIT 1",
                       (project_id, FACELESS + "%")))


def _generated(con, path: Path, rights: str, attribution: str | None, synthetic: bool, disclosure: str | None,
               meta: dict[str, Any]) -> str:
    digest = file_sha256(path)
    row = con.execute("SELECT asset_id FROM a5_assets WHERE checksum = ? AND kind = 'ORIGINAL'", (digest,)).fetchone()
    if row:                                        # the same stock clip in two videos: one asset
        return row[0]
    asset_id = new_id()
    insert(con, "a5_assets", {"asset_id": asset_id, "kind": "ORIGINAL", "path": str(path), "checksum": digest,
                              "parent_asset_id": None, "generated": int(synthetic), "metadata_json": json.dumps(meta),
                              "created_at": now()})
    insert(con, "a5_asset_rights", {"asset_id": asset_id, "rights_basis": rights, "attribution": attribution,
                                    "synthetic": int(synthetic), "disclosure": disclosure})
    return asset_id


def produce_faceless(db: Database, script_version_id: str, out_dir: Path, *, workflow_id: str, correlation_id: str,
                     maker: Callable[[dict[str, Any], Path], Any]) -> str:
    """Make a master video from the approved script alone: AI voice, stock clips, motion graphics, captions.
    `maker(body, target)` builds the video (see mira/faceless.py). Returns the master version ID."""
    _, body = _approved_script(db, script_version_id)
    profile = PROFILES[body["format"]]
    project_id = new_id()
    with db.tx() as con:
        insert(con, "a5_edit_projects", {"project_id": project_id, "workflow_id": workflow_id,
                                         "script_version_id": script_version_id, "state": "QUEUED",
                                         "profile": body["format"], "created_at": now(), "updated_at": now()})
    try:
        for state in ("ASSET_INGESTION", "ASSET_VALIDATION", "TRANSCRIPTION", "EDIT_PLANNING", "ROUGH_CUT",
                      "FINAL_EDIT"):
            _step(db, project_id, state, correlation_id, "faceless video")
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(out_dir).free < 2 * 1024 ** 3:
            raise VideoError("Not enough free disk space for the video; free 2 GB and try again.",
                             FailureClass.QUOTA_EXHAUSTED)
        _step(db, project_id, "RENDERING", correlation_id)
        target = out_dir / f"mira_{project_id[:8]}_faceless.mp4"
        render_id = new_id()
        with db.tx() as con:
            insert(con, "a5_render_jobs", {"render_id": render_id, "project_id": project_id, "attempt_no": 1,
                                           "state": "RUNNING", "started_at": now()})
        try:
            made = maker(body, target)
            meta = probe(made.video)
        except Exception as exc:
            with db.tx() as con:
                con.execute("UPDATE a5_render_jobs SET state = 'FAILED', error = ?, finished_at = ? WHERE render_id = ?",
                            (str(exc)[:1000], now(), render_id))
            if isinstance(exc, ClassifiedError):
                raise
            raise VideoError(f"Making the faceless video failed: {exc}") from exc
        with db.tx() as con:
            con.execute("UPDATE a5_render_jobs SET state = 'SUCCEEDED', finished_at = ? WHERE render_id = ?",
                        (now(), render_id))

        _step(db, project_id, "QA", correlation_id)
        report = qa(made.video, body, profile, made.voice.seconds)
        stock = [s["visual"] for s in made.scenes if s.get("visual")]
        report.update({"caption_source": "voice timings", "pickups_needed": [], "faceless": True,
                       "ai_voice": made.voice.engine != "you", "voice_engine": made.voice.engine, "renderer": made.renderer,
                       "stock_credits": sorted({v["source"].title() for v in stock if v.get("source") in ("pixabay", "pexels")}
                                        | {v["credit"] for v in stock if v.get("source") not in ("pixabay", "pexels") and v.get("credit")}), "notes": made.notes})
        ai = report["ai_voice"]
        if ai:
            report["synthetic_visual_disclosures"] = [AI_VOICE] + report["synthetic_visual_disclosures"]
        if not report["passed"]:
            raise VideoError("The faceless video failed QA: " + "; ".join(report["failures"]))
        thumbs = thumbnails(made.video, out_dir, project_id, report["duration"])
        srt_out = out_dir / f"mira_{project_id[:8]}.srt"
        write_srt(made.cues, srt_out)
        report_path = out_dir / f"mira_{project_id[:8]}_qa.json"
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        with db.tx() as con:
            voice = _generated(con, made.voice.path, "GENERATED_DISCLOSED" if ai else "CREATOR_OWNED", None, ai,
                               AI_VOICE if ai else None,
                               {"duration": made.voice.seconds, "engine": made.voice.engine})
            insert(con, "a5_timeline_segments", {
                "segment_id": new_id(), "project_id": project_id, "position": 0, "source_asset_id": voice,
                "source_start": 0.0, "source_end": round(made.voice.seconds, 3), "output_start": 0.0,
                "output_end": round(made.voice.seconds, 3), "reason": FACELESS + (" AI voiceover" if ai else " your own voice")})
            for i, shot in enumerate(made.scenes, 1):
                v = shot.get("visual")
                if not v or not Path(v["path"]).is_file():
                    continue
                asset = _generated(con, Path(v["path"]), "LICENSED", f"{v['credit']} {v.get('page', '')}".strip(),
                                   False, None, {"source": v["source"], "source_id": v["id"], "media": v["media"]})
                insert(con, "a5_timeline_segments", {
                    "segment_id": new_id(), "project_id": project_id, "position": i, "source_asset_id": asset,
                    "source_start": 0.0, "source_end": round(shot["end"] - shot["start"], 3),
                    "output_start": round(shot["start"], 3), "output_end": round(shot["end"], 3),
                    "reason": f"{FACELESS} {shot['kind']} for: {shot['words'][:80]}"})
            master_asset = _derived(con, made.video, "DERIVED", voice, meta)
            _derived(con, srt_out, "SUBTITLE", master_asset)
            for th in thumbs:
                _derived(con, th, "THUMBNAIL", master_asset)
            report_asset = _derived(con, report_path, "REPORT", master_asset)
            n = con.execute("SELECT COUNT(*) FROM a5_render_outputs r JOIN a5_edit_projects p ON "
                            "p.project_id = r.project_id WHERE p.script_version_id = ?",
                            (script_version_id,)).fetchone()[0]
            master_version_id = new_id()
            w, h = profile["size"]
            insert(con, "a5_render_outputs", {
                "master_version_id": master_version_id, "project_id": project_id, "render_id": render_id,
                "asset_id": master_asset, "version_no": n + 1, "checksum": file_sha256(made.video),
                "duration_seconds": report["duration"], "resolution": f"{w}x{h}",
                "aspect_ratio": profile["aspect"], "state": "READY_FOR_REVIEW", "created_at": now()})
            insert(con, "a5_qa_reports", {"qa_id": report_asset, "master_version_id": master_version_id,
                                          "passed": 1, "report_json": json.dumps(report, ensure_ascii=False),
                                          "created_at": now()})
            transition(con, "a5_edit_projects", project_id, "READY_FOR_REVIEW", actor_type="agent", actor_id=ACTOR,
                       correlation_id=correlation_id, reason="QA passed (faceless)")
        return master_version_id
    except BaseException as exc:
        with db.tx() as con:
            state = con.execute("SELECT state FROM a5_edit_projects WHERE project_id = ?", (project_id,)).fetchone()[0]
            if state not in ("FAILED", "READY_FOR_REVIEW", "CANCELLED"):
                transition(con, "a5_edit_projects", project_id, "FAILED", actor_type="agent", actor_id=ACTOR,
                           correlation_id=correlation_id, reason=str(exc)[:400])
        raise


def _render(db: Database, project_id: str, work: Path, rough: Path, vf: str | None, target: Path,
            attempts: int = 2) -> Path:
    """Render with recorded attempts. The output is written to a temp file and moved in only when complete."""
    last: Exception | None = None
    for _ in range(attempts):
        render_id = new_id()
        with db.tx() as con:
            n = con.execute("SELECT COALESCE(MAX(attempt_no), 0) FROM a5_render_jobs WHERE project_id = ?",
                            (project_id,)).fetchone()[0]
            insert(con, "a5_render_jobs", {"render_id": render_id, "project_id": project_id, "attempt_no": n + 1,
                                           "state": "RUNNING", "started_at": now()})
        partial = work / "render.partial.mp4"
        try:
            video = ["-c", "copy"] if vf is None else [
                "-vf", vf, "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p", "-r", "30",
                "-c:a", "aac", "-b:a", "160k"]
            _run([_tool("ffmpeg"), "-hide_banner", "-y", "-i", str(rough), *video, "-movflags", "+faststart",
                  str(partial)], cwd=work)
            probe(partial)                                  # a corrupt render never passes downstream
            if target.exists():
                target = target.with_name(f"{target.stem}_{render_id[:6]}{target.suffix}")
            shutil.move(str(partial), target)
            with db.tx() as con:
                con.execute("UPDATE a5_render_jobs SET state = 'SUCCEEDED', finished_at = ? WHERE render_id = ?",
                            (now(), render_id))
            return target
        except VideoError as exc:
            last = exc
            with db.tx() as con:
                con.execute("UPDATE a5_render_jobs SET state = 'FAILED', error = ?, finished_at = ? "
                            "WHERE render_id = ?", (str(exc)[:1000], now(), render_id))
    raise VideoError(f"Rendering failed after {attempts} tries: {last}")


def pickup_list(body: dict[str, Any], transcript: list[tuple[float, float, str]] | None,
                recorded_seconds: float) -> list[str]:
    """Script segments that seem to be missing from the recording (doc 16: request pickups, never fabricate)."""
    if transcript:
        spoken = set(re.findall(r"\w+", " ".join(c[2] for c in transcript).lower()))
        missing = []
        for s in body["segments"]:
            words = [w for w in re.findall(r"\w+", s["narration"].lower()) if len(w) > 3]
            if words and sum(w in spoken for w in words) / len(words) < 0.5:
                missing.append(f"Record again: \"{s['narration'][:80]}\"")
        return missing
    expected = body["estimated_seconds"]
    if expected and recorded_seconds < 0.6 * expected:
        return [f"The recording is {recorded_seconds:.0f}s but the script needs about {expected}s; "
                "some lines may be missing."]
    return []


def qa(path: Path, body: dict[str, Any], profile: dict[str, Any], rough_seconds: float) -> dict[str, Any]:
    """Technical QA of the render. Hard failures block review; warnings go to you."""
    meta = probe(path)
    failures, warnings = [], []
    w, h = profile["size"]
    if (meta["width"], meta["height"]) != (w, h):
        failures.append(f"size is {meta['width']}x{meta['height']}, expected {w}x{h}")
    if not meta["audio_codec"]:
        failures.append("no sound track")
    if abs(meta["duration"] - rough_seconds) > 1.0:
        failures.append("render length does not match the edit (possible cut-off render)")
    lo, hi = (30, 90) if body["format"] == "SHORT" else (480, 900)
    if not lo * 0.9 <= meta["duration"] <= hi * 1.1:
        warnings.append(f"length {meta['duration']:.0f}s is outside the {body['format'].lower()} range {lo}-{hi}s")
    if body["format"] == "SHORT" and meta["duration"] > 90:
        warnings.append("Instagram reels over 90s may not be shown as reels")
    text = _run([_tool("ffmpeg"), "-hide_banner", "-nostats", "-i", str(path), "-vf",
                 "blackdetect=d=0.5:pix_th=0.10,freezedetect=n=-60dB:d=2", "-af",
                 "silencedetect=noise=-45dB:d=2,ebur128=peak=true", "-f", "null", "-"])
    black = sum(float(x) for x in re.findall(r"black_duration:([\d.]+)", text))
    frozen = sum(float(x) for x in re.findall(r"freeze_duration: ([\d.]+)", text))
    silent = sum(float(x) for x in re.findall(r"silence_duration: ([\d.]+)", text))
    loud = re.findall(r"I:\s+(-?[\d.]+) LUFS", text)
    peak = re.findall(r"Peak:\s+(-?[\d.]+) dBFS", text)
    integrated = float(loud[-1]) if loud else None
    true_peak = float(peak[-1]) if peak else None
    if black > 0.5 * meta["duration"]:
        failures.append("most of the video is black")
    elif black:
        warnings.append(f"{black:.1f}s of black frames")
    if frozen:
        warnings.append(f"{frozen:.1f}s of frozen picture (fine if you stood still)")
    if silent > 0.3 * meta["duration"]:
        failures.append("more than 30% of the video is silent")
    elif silent:
        warnings.append(f"{silent:.1f}s of long silence")
    if integrated is not None and abs(integrated - (-14)) > 3:
        warnings.append(f"loudness is {integrated} LUFS (target -14)")
    if true_peak is not None and true_peak > -0.5:
        warnings.append(f"sound may clip (peak {true_peak} dBFS)")
    synthetic = [b["description"] for s in body["segments"] for b in s["b_roll"] if b.get("synthetic")]
    return {"passed": not failures, "failures": failures, "warnings": warnings, "duration": meta["duration"],
            "width": meta["width"], "height": meta["height"], "frame_rate": meta["frame_rate"],
            "loudness_lufs": integrated, "true_peak_dbfs": true_peak, "black_seconds": round(black, 2),
            "frozen_seconds": round(frozen, 2), "silent_seconds": round(silent, 2),
            "synthetic_visual_disclosures": synthetic, "checked_at": now()}


def thumbnails(path: Path, out_dir: Path, project_id: str, duration: float) -> list[Path]:
    out = []
    for i, frac in enumerate((0.2, 0.5, 0.8), 1):
        target = out_dir / f"mira_{project_id[:8]}_thumb{i}.jpg"
        try:
            _run([_tool("ffmpeg"), "-hide_banner", "-y", "-ss", f"{duration * frac:.2f}", "-i", str(path),
                  "-frames:v", "1", "-q:v", "3", str(target)])
            out.append(target)
        except VideoError as exc:
            log.warning("Thumbnail %s failed: %s", i, exc)
    return out


def build_handoff(db: Database, master_version_id: str, *, approval_ref: str, approved_at: str) -> dict[str, Any]:
    m = db.get("a5_render_outputs", "master_version_id", master_version_id)
    if m["state"] != "APPROVED":
        raise PermissionError("Only an approved master version can go to publishing (gate G4).")
    asset = db.get("a5_assets", "asset_id", m["asset_id"])
    if file_sha256(Path(asset["path"])) != m["checksum"]:
        raise ValueError("The master file changed after approval; make a new version.")
    project = db.get("a5_edit_projects", "project_id", m["project_id"])
    script = db.get("a4_script_versions", "version_id", project["script_version_id"])
    language = json.loads(script["content_json"])["language"]
    children = db.all("SELECT asset_id, kind FROM a5_assets WHERE parent_asset_id = ?", (m["asset_id"],))
    sources = db.all("SELECT DISTINCT source_asset_id FROM a5_timeline_segments WHERE project_id = ?",
                     (m["project_id"],))
    rights = [db.get("a5_asset_rights", "asset_id", r["source_asset_id"]) for r in sources]
    report = db.one("SELECT qa_id FROM a5_qa_reports WHERE master_version_id = ?", (master_version_id,))
    handoff = {
        "master_video_id": m["project_id"], "master_version_id": master_version_id, "master_checksum": m["checksum"],
        "script_version_id": project["script_version_id"], "human_approval_ref": approval_ref,
        "approved_at": approved_at, "duration_seconds": max(1, round(m["duration_seconds"])),
        "resolution": m["resolution"], "aspect_ratio": m["aspect_ratio"], "language": language,
        "asset_reference": ref_uri("asset", m["asset_id"]),
        "subtitle_asset_references": [ref_uri("asset", c["asset_id"]) for c in children if c["kind"] == "SUBTITLE"],
        "thumbnail_candidate_references": [ref_uri("asset", c["asset_id"]) for c in children
                                           if c["kind"] == "THUMBNAIL"],
        "licence_and_attribution_records": [{"asset_id": r["asset_id"], "rights_basis": r["rights_basis"],
                                             "attribution": r["attribution"]} for r in rights],
        "qa_report_reference": ref_uri("qa_report", report["qa_id"]),
    }
    contracts.validate("ApprovedMasterHandoff", handoff)
    return handoff
