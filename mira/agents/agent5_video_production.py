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

from .. import contracts, framing, pictures, speech, video_notes
from ..db import Database, insert, transition
from ..retry import ClassifiedError, FailureClass
from ..util import checksum, new_id, now, ref_uri

log = logging.getLogger(__name__)
ACTOR = "agent5"
PROFILES = {"SHORT": {"size": (1080, 1920), "aspect": "9:16"},
            "DOCUMENTARY": {"size": (1920, 1080), "aspect": "16:9"}}
ALLOWED_INPUT = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
MAX_INPUT_BYTES = 8 * 1024 ** 3                    # 8 GB per clip
RIGHTS_OK = {"CREATOR_OWNED", "LICENSED", "PERMISSION", "PUBLIC_DOMAIN", "CC_BY", "GENERATED_DISCLOSED"}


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
    # Edit planning: keep speech, cut long pauses; every output range maps to a source range.
    timeline, t = [], 0.0
    for a in originals:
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
                "output_end": round(seg["out"][1], 3), "reason": "speech kept; longer pauses removed"})

    work = Path(tempfile.mkdtemp(prefix="mira_edit_"))
    try:
        _step(db, project_id, "ROUGH_CUT", correlation_id)
        rough = work / "rough.mp4"
        framed_edit = bool(body["format"] == "SHORT" and opt.models and framing.ready(opt.models))
        width, height = profile["size"]
        if framed_edit:         # keep the whole picture: framing.py chooses what to show
            width, height = (originals[0]["meta"][k] // 2 * 2 for k in ("width", "height"))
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
        parts.append(f"[araw]loudnorm=I={opt.loudness}:TP=-1.5:LRA=11,aresample=48000[a]")
        _run([_tool("ffmpeg"), "-hide_banner", "-y", *inputs, "-filter_complex", ";".join(parts),
              "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
              "-c:a", "aac", "-b:a", "192k", str(rough)])
        rough_len = probe(rough)["duration"]

        # Transcription and scene matching: which script segments are missing from the recording?
        language = body["language"]
        cues = transcriber(rough, language) if opt.whisper else None
        caption_source = "transcript" if cues else "approved script"
        narration = [s["narration"] for s in body["segments"]]
        cues = speech.spell(cues, " ".join(narration)) if cues and hasattr(cues[0][2], "times") else cues
        cues = cues or captions_from_script(narration, rough_len)
        pickups = pickup_list(body, cues if caption_source == "transcript" else None, rough_len)

        _step(db, project_id, "FINAL_EDIT", correlation_id)
        srt = work / "captions.srt"
        write_srt(cues, srt)
        vf = "null"
        if opt.captions and cues:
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
        report.update({"caption_source": caption_source, "pickups_needed": pickups})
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
                       "stock_credits": sorted({v["source"].title() for v in stock}), "notes": made.notes})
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
