"""Editorial QA: is the video GOOD, not only technically valid. Separate from the technical checks (size, fps, loudness,
black and frozen frames) which stay in agent5.qa(); this module adds them to one report.

Severity:  critical  must be fixed before the video is called production-ready (rights, cuts through words, missing
                     captions, an unrelated picture shown as real footage)
           major     a viewer or reviewer will notice; review before approving
           minor     polish
           info      what the editor did or could not do
The existing review and approval workflow is unchanged; a video with a critical issue is marked NOT production-ready.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from . import caption_engine, edit_planner
from .media_providers.base import CLEAR
from .timeline_engine import Timeline

SEV = ("critical", "major", "minor", "info")


@dataclass
class Report:
    checks: list[dict[str, Any]] = field(default_factory=list)

    def add(self, area: str, check: str, ok: bool, severity: str, detail: str = "") -> None:
        self.checks.append({"area": area, "check": check, "passed": ok, "severity": severity if not ok else "info", "detail": detail})

    def info(self, area: str, check: str, detail: str) -> None:
        self.checks.append({"area": area, "check": check, "passed": True, "severity": "info", "detail": detail})

    def count(self, sev: str) -> int:
        return sum(1 for c in self.checks if not c["passed"] and c["severity"] == sev)

    def to_dict(self) -> dict[str, Any]:
        return {"production_ready": self.count("critical") == 0, "critical": self.count("critical"), "major": self.count("major"),
                "minor": self.count("minor"), "checks": self.checks,
                "problems": [f"{c['area']}: {c['check']} - {c['detail']}" for c in self.checks if not c["passed"]]}


# ---------------------------------------------------------------- speech

def check_speech(rep: Report, transcripts: dict[str, Any], plans: dict[str, Any], tl: Timeline, protect: set[str]) -> None:
    kept_words, total, removed_words = [], 0, 0
    for aid, tr in transcripts.items():
        plan = plans[aid]
        inside = set(edit_planner.words_kept(tr, plan))
        total += len(tr.words)
        removed_words += len(tr.words) - len(inside)
        kept_words += [tr.words[i] for i in sorted(inside)]
        for d in plan.decisions:
            if d.applied and d.words:
                hit = [tr.words[i].norm for i in d.words if tr.words[i].norm in protect and d.kind not in ("hesitation", "stutter", "repeat")]
                rep.add("speech", "meaning kept", not hit, "critical", f"removal at {d.start:.2f}s touched {hit}" if hit else "")
                if d.kind in ("false_start", "abandoned", "hedge") and d.confidence < 0.6:
                    rep.add("speech", "uncertain cut applied", False, "major", f'"{d.text}" at {d.start:.2f}s was removed with confidence {d.confidence}')
    fillers = [w for w in kept_words if w.norm in edit_planner.HESITATION]
    rep.add("speech", "fillers removed", not fillers, "major", f"{len(fillers)} hesitation sound(s) remain: {[w.text for w in fillers][:5]}")
    doubled = [(a, b) for a, b in zip(kept_words, kept_words[1:])
               if a.norm == b.norm and a.norm not in edit_planner.EMPHASIS and a.norm not in edit_planner.GRAMMAR_DOUBLES
               and b.start - a.end < 0.8 and not a.text.rstrip().endswith((".", "?", "!"))]
    rep.add("speech", "accidental repeats removed", not doubled, "minor", f"repeated: {[a.text for a, _ in doubled][:5]}")
    share = removed_words / max(total, 1)
    rep.add("speech", "not over-edited", share <= 0.35, "major", f"{share:.0%} of the spoken words were removed")
    # cuts: never through a word, never a jarring jump
    cuts = tl.track("V0")
    bad = []
    for a, b in zip(cuts, cuts[1:]):
        if a.source_asset_id != b.source_asset_id or abs(a.src_end - b.src_start) < 1e-3:
            continue
        tr = transcripts.get(a.source_asset_id)
        if not tr:
            continue
        gone = {i for d in plans[a.source_asset_id].decisions if d.applied for i in d.words}
        for t in (a.src_end, b.src_start):
            for w in tr.words:
                if w.idx not in gone and w.start + 0.03 < t < w.end - 0.03:
                    bad.append((round(t, 2), w.text))
    rep.add("speech", "cuts avoid words", not bad, "critical", f"cut through: {bad[:4]}")
    pending = sum(len(p.review) for p in plans.values())
    rep.info("speech", "needs a human look", f"{pending} uncertain cut(s) were left in the video for review")


def check_join_continuity(rep: Report, sound: Any, tl: Timeline) -> None:
    """Room tone must not jump at a cut: compare the quiet level just before and after each join."""
    if sound is None:
        rep.info("speech", "cut continuity", "not measured (no audio analysis available)")
        return
    import numpy as np
    from .speech_analyzer import measures
    rms, _ = measures(sound)
    jumps = []
    for it in tl.track("V0")[1:]:
        k = int(it.start * 100)
        before, after = rms[max(0, k - 40):k], rms[k:k + 40]
        if len(before) > 5 and len(after) > 5:
            d = abs(20 * np.log10((np.percentile(after, 15) + 1e-6) / (np.percentile(before, 15) + 1e-6)))
            if d > 12:
                jumps.append((round(it.start, 2), round(float(d), 1)))
    rep.add("speech", "room tone continuous at cuts", not jumps, "major", f"level jumps (time, dB): {jumps[:4]}")


# ---------------------------------------------------------------- visuals

def check_visuals(rep: Report, tl: Timeline, vp: Any | None, face: tuple | None) -> None:
    items = [i for i in tl.track("V1") if i.status != "skipped"]
    if vp is None:
        rep.info("visuals", "visual pass", "no visuals were planned for this video")
        return
    needs = {n.idx: n for n in vp.needs}
    seen: set[tuple] = set()
    for it in items:
        p, lic, where = it.provenance, it.license, f"{it.op} at {it.start:.1f}s"
        rep.add("visuals", "traceable", bool(p.get("canonical_url") and p.get("provider")), "critical", f"{where} has no source page")
        rep.add("visuals", "licence cleared", lic.get("status") in ("CLEAR", "GENERATED"), "critical", f"{where}: licence {lic.get('status')}")
        label = it.params.get("label", "")
        rep.add("visuals", "labelled archival or illustrative", bool(label), "critical", f"{where} has no label")
        if label.startswith("ARCHIVAL"):
            ok = p.get("authenticity") in ("OFFICIAL_PUBLISHER", "INSTITUTIONAL_ARCHIVE") and it.confidence >= 0.6
            rep.add("visuals", "archival label is earned", ok, "critical", f"{where} is shown as real footage but is {p.get('authenticity')} "
                                                                            f"(match {it.confidence})")
        rep.add("visuals", "matches the narration", it.confidence >= 0.45, "major", f"{where}: match {it.confidence}")
        need = needs.get(it.params.get("sentence"))
        if need:
            rep.add("visuals", "at the right moment", need.anchor - 0.6 <= it.start <= need.end + 0.9, "major",
                    f"{where} but the subject is spoken at {need.anchor:.1f}s")
        key = (p.get("provider"), p.get("provider_item_id"))
        rep.add("visuals", "no duplicates", key not in seen, "major", f"{key} used twice")
        seen.add(key)
        g = it.params.get("geometry")
        if face and g and it.op in ("pip", "overlay"):
            fx, fy, fw, fh = face
            hit = g["x"] < fx + fw and fx < g["x"] + g["w"] and g["y"] < fy + fh and fy < g["y"] + g["h"]
            rep.add("visuals", "face stays visible", not hit, "major", f"{where} covers the speaker's face")
    covered = sum(i.length for i in items if i.op in ("cutaway", "graphic", "split", "side_by_side"))
    rep.add("visuals", "speaker not hidden too long", covered <= 0.55 * max(tl.duration, 1), "minor", f"{covered:.0f}s of {tl.duration:.0f}s covered")
    ops = [i.op for i in items]
    rep.add("visuals", "variety", not any(ops[i] == ops[i + 1] == ops[i + 2] for i in range(len(ops) - 2)), "minor", "the same layout three times in a row")
    review = [c for c in vp.candidates if c["decision"] == "REVIEW"]
    rep.info("visuals", "media waiting for review", f"{len(review)} candidate(s) with unclear rights or origin were NOT used")
    for s in vp.skipped:
        rep.info("visuals", "no picture used", f"sentence {s['sentence']}: {s['why']}")


# ---------------------------------------------------------------- background, audio, captions

def check_background(rep: Report, bg: Any | None) -> None:
    if bg is None:
        return
    if not bg.used:
        rep.info("background", "original kept", bg.reason)
        return
    rep.add("background", "person found in every frame", bg.coverage_min >= 0.04, "major", f"smallest coverage {bg.coverage_min:.0%}")
    rep.add("background", "no flicker", bg.flicker <= 0.03, "major", f"flicker level {bg.flicker}")
    rep.add("background", "soft natural edges", 0.05 <= bg.edge_softness <= 3.0, "minor", f"edge softness {bg.edge_softness}")


def check_audio(rep: Report, audio: list[Any]) -> None:
    for a in audio:
        if not a.used:
            rep.info("audio", "enhancement", "; ".join(a.notes) or "not applied")
            continue
        if None in (a.noise_floor_db_before, a.noise_floor_db_after, a.voice_db_before, a.voice_db_after):
            continue
        rep.add("audio", "noise reduced", a.noise_floor_db_after <= a.noise_floor_db_before + 0.5, "minor",
                f"noise floor {a.noise_floor_db_before} -> {a.noise_floor_db_after} dBFS")
        rep.add("audio", "voice level preserved", abs(a.voice_db_after - a.voice_db_before) <= 3.5, "major",
                f"voice {a.voice_db_before} -> {a.voice_db_after} dBFS")
        rep.info("audio", "enhancement", f"{', '.join(a.steps)}" + (f"; {a.hum_hz} Hz hum removed" if a.hum_hz else ""))


def check_captions(rep: Report, cues: list[caption_engine.Cue], mapped: list, profile: str, unresolved: int,
                   estimated: bool, tl: Timeline) -> None:
    st = caption_engine.STYLE[profile]
    if estimated:
        rep.add("captions", "based on a real transcript", False, "major", "no transcript: captions are an estimate from the script and need review")
        return
    shown = " ".join(c.text for c in cues).lower().split()
    wanted = [m[0].text.lower() for m in mapped]
    missing = len(wanted) - len(shown)
    rep.add("captions", "no missing words", missing <= max(0, len(wanted) * 0.01), "critical", f"{missing} spoken word(s) have no caption")
    by_time = {(round(a, 2)): w for w, a, _ in mapped}
    off = [c for c in cues if abs(c.words[0][0] - min(by_time, key=lambda t: abs(t - c.words[0][0]))) > 0.15] if by_time else []
    rep.add("captions", "in sync with the voice", not off, "major", f"{len(off)} caption(s) start away from the first word")
    fast = [c for c in cues if c.cps > 24]
    rep.add("captions", "readable speed", not fast, "minor", f"{len(fast)} caption(s) faster than 24 characters a second")
    wide = [c for c in cues if any(len(l) > st["chars"] + 6 for l in c.lines)]
    rep.add("captions", "short lines", not wide, "minor", f"{len(wide)} caption(s) with long lines")
    rep.add("captions", "clear of pictures", unresolved == 0, "major", f"{unresolved} caption(s) overlap a picture with nowhere else to go")
    over = [c for c in cues if c.end > tl.duration + 0.05]
    rep.add("captions", "inside the video", not over, "major", f"{len(over)} caption(s) run past the end")


# ---------------------------------------------------------------- technical (passed in from agent5.qa)

def merge_technical(rep: Report, tech: dict[str, Any], fps_expected: int = 30, av_gap: float | None = None) -> None:
    for f in tech.get("failures", []):
        rep.add("technical", "check", False, "critical", f)
    for w in tech.get("warnings", []):
        rep.add("technical", "warning", False, "minor", w)
    fps = tech.get("frame_rate")
    rep.add("technical", "frame rate", fps is None or abs(fps - fps_expected) < 0.6, "minor", f"{fps} fps, expected {fps_expected}")
    if av_gap is not None:
        rep.add("technical", "picture and sound the same length", av_gap <= 0.15, "major", f"differ by {av_gap:.2f}s")
    peak = tech.get("true_peak_dbfs")
    rep.add("technical", "peaks protected", peak is None or peak <= -0.5, "major", f"true peak {peak} dBFS")
    lufs = tech.get("loudness_lufs")
    rep.add("technical", "loudness", lufs is None or abs(lufs + 14) <= 3, "minor", f"{lufs} LUFS (target -14)")
    rep.info("technical", "resolution", f"{tech.get('width')}x{tech.get('height')} at {fps} fps, {tech.get('duration')}s")
