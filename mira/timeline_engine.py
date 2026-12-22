"""One timeline (an edit decision list) that every edit operation shares.

Cuts, removals, background, B-roll, images, overlays, captions, audio and transitions all become Items on one
output clock, each with a start, an end, the source asset and the time inside that source, a track, the
operation, a confidence, where it came from and what licence allows it. The renderer reads only this, so a cut
made on the speech can never drift away from a picture or a caption placed on the same words.

Tracks:  V0 speaker picture | A0 speaker sound | BG background | V1 pictures and clips shown to the viewer
         TXT captions and labels | FX zooms and transitions | A1 music
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .db import Database, insert
from .util import new_id, now

TRACKS = ("V0", "A0", "BG", "V1", "TXT", "FX", "A1")
EXCLUSIVE = {"V0", "A0", "V1"}            # one thing at a time (V1 layouts may not stack)
NEEDS_LICENCE = {"V1", "A1"}              # outside material must say what allows its use
OPS = {"V0": {"cut"}, "A0": {"audio"}, "BG": {"background"},
       "V1": {"cutaway", "pip", "split", "side_by_side", "overlay", "graphic", "zoom_detail"},
       "TXT": {"caption", "label", "credit"}, "FX": {"fade", "punch_in", "push_in", "dissolve"}, "A1": {"music"}}


@dataclass
class Item:
    id: str
    track: str
    op: str
    start: float                       # on the finished video's clock
    end: float
    source_asset_id: str | None = None
    src_start: float = 0.0             # where in the source this part begins
    src_end: float = 0.0
    params: dict[str, Any] = field(default_factory=dict)
    confidence: float = 1.0
    provenance: dict[str, Any] = field(default_factory=dict)
    license: dict[str, Any] = field(default_factory=dict)
    status: str = "planned"            # planned | applied | review | skipped

    @property
    def length(self) -> float:
        return self.end - self.start


class TimelineError(ValueError):
    pass


class Timeline:
    def __init__(self, size: tuple[int, int], fps: int = 30, profile: str = "SHORT"):
        self.size, self.fps, self.profile = size, fps, profile
        self.items: list[Item] = []

    # ---- building
    def add(self, track: str, op: str, start: float, end: float, **kw: Any) -> Item:
        if track not in TRACKS:
            raise TimelineError(f"Unknown track {track}")
        if op not in OPS[track]:
            raise TimelineError(f"{op} does not belong on track {track}")
        if end < start:
            raise TimelineError(f"{op} ends before it starts")
        item = Item(kw.pop("id", None) or new_id(), track, op, round(start, 3), round(end, 3), **kw)
        self.items.append(item)
        return item

    @classmethod
    def from_spans(cls, spans: list[tuple[str, float, float]], size: tuple[int, int], profile: str, fps: int = 30,
                   fade: float = 0.012) -> "Timeline":
        """The base timeline: the speaker's kept ranges [(asset id, from, to)] one after another (picture and
        sound together), with a short sound fade at every join so a cut never clicks."""
        tl, t = cls(size, fps, profile), 0.0
        for n, (asset_id, a, b) in enumerate(spans):
            tl.add("V0", "cut", t, t + b - a, source_asset_id=asset_id, src_start=a, src_end=b,
                   params={"segment": n}, status="applied")
            tl.add("A0", "audio", t, t + b - a, source_asset_id=asset_id, src_start=a, src_end=b,
                   params={"fade": fade}, status="applied")
            if n:
                tl.add("FX", "fade", t - fade, t + fade, params={"kind": "audio join smoothing"}, status="applied")
            t += b - a
        return tl

    @classmethod
    def from_keep(cls, keep: list[tuple[float, float]], asset_id: str, size: tuple[int, int], profile: str,
                  fps: int = 30) -> "Timeline":
        return cls.from_spans([(asset_id, a, b) for a, b in keep], size, profile, fps)

    # ---- reading
    def track(self, name: str) -> list[Item]:
        return sorted((i for i in self.items if i.track == name), key=lambda i: (i.start, i.end))

    @property
    def duration(self) -> float:
        base = self.track("V0")
        return base[-1].end if base else 0.0

    def out_time(self, src_t: float) -> float | None:
        """Where a moment of the original recording lands in the finished video (None: it was cut out)."""
        for it in self.track("V0"):
            if it.src_start - 1e-6 <= src_t <= it.src_end + 1e-6:
                return round(it.start + src_t - it.src_start, 3)
        return None

    def src_time(self, out_t: float) -> tuple[str | None, float] | None:
        for it in self.track("V0"):
            if it.start - 1e-6 <= out_t <= it.end + 1e-6:
                return it.source_asset_id, round(it.src_start + out_t - it.start, 3)
        return None

    def map_words(self, words: list[Any]) -> list[tuple[Any, float, float]]:
        """Words of the original that survive the cuts, with their times in the finished video."""
        out = []
        for w in words:
            for it in self.track("V0"):
                if it.src_start - 1e-3 <= w.start and w.end <= it.src_end + 1e-3:
                    out.append((w, round(it.start + w.start - it.src_start, 3), round(it.start + w.end - it.src_start, 3)))
                    break
        return out

    # ---- checking
    def validate(self) -> list[str]:
        """Problems that must be fixed before rendering (empty list: fine)."""
        bad, total = [], self.duration
        for it in self.items:
            if it.start < -1e-6 or it.end > total + 0.05 and it.track != "FX":
                bad.append(f"{it.track}/{it.op} {it.start:.2f}-{it.end:.2f}s is outside the video (0-{total:.2f}s)")
            if it.track in NEEDS_LICENCE and it.status != "skipped":
                if not it.license.get("status") or not it.provenance.get("canonical_url"):
                    bad.append(f"{it.track}/{it.op} at {it.start:.2f}s has no licence or source page on record")
                elif it.license["status"] not in ("CLEAR", "GENERATED", "OWN") and it.status != "review":
                    bad.append(f"{it.op} at {it.start:.2f}s: licence {it.license['status']} is not cleared")
        for name in EXCLUSIVE:
            last = None
            for it in self.track(name):
                if it.status == "skipped":
                    continue
                if last and it.start < last.end - 1e-3:
                    bad.append(f"{name}: {last.op} ({last.start:.2f}-{last.end:.2f}s) overlaps {it.op} at {it.start:.2f}s")
                last = it
        return bad

    # ---- saving
    def to_dict(self) -> dict[str, Any]:
        return {"size": list(self.size), "fps": self.fps, "profile": self.profile, "duration": round(self.duration, 3),
                "items": [asdict(i) for i in sorted(self.items, key=lambda i: (i.start, TRACKS.index(i.track)))]}

    def save(self, path: Path) -> Path:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        return Path(path)

    @classmethod
    def load(cls, path: Path) -> "Timeline":
        d = json.loads(Path(path).read_text(encoding="utf-8"))
        tl = cls(tuple(d["size"]), d["fps"], d["profile"])
        tl.items = [Item(**i) for i in d["items"]]
        return tl


# ------------------------------------------------------------------ the database (tables: migration agent5/002)



def save_timeline(db: Database, project_id: str, tl: Timeline) -> int:
    with db.tx() as con:
        con.execute("DELETE FROM a5_timeline_items WHERE project_id = ?", (project_id,))
        for it in tl.items:
            insert(con, "a5_timeline_items", {
                "item_id": it.id, "project_id": project_id, "track": it.track, "op": it.op, "out_start": it.start,
                "out_end": it.end, "source_asset_id": it.source_asset_id, "src_start": it.src_start,
                "src_end": it.src_end, "params_json": json.dumps(it.params, ensure_ascii=False),
                "confidence": it.confidence, "provenance_json": json.dumps(it.provenance, ensure_ascii=False),
                "license_json": json.dumps(it.license, ensure_ascii=False), "status": it.status})
    return len(tl.items)


def save_decisions(db: Database, project_id: str, decisions: list[Any]) -> int:
    with db.tx() as con:
        con.execute("DELETE FROM a5_edit_decisions WHERE project_id = ?", (project_id,))
        for d in decisions:
            insert(con, "a5_edit_decisions", {
                "decision_id": new_id(), "project_id": project_id, "seq": d.id, "kind": d.kind, "src_start": d.start,
                "src_end": d.end, "text": d.text, "confidence": d.confidence, "suggested": d.suggested,
                "applied": int(d.applied), "outcome": d.outcome, "reason": d.reason, "resolution": None})
    return len(decisions)


def save_candidate(db: Database, project_id: str, c: dict[str, Any]) -> str:
    cid = new_id()
    with db.tx() as con:
        insert(con, "a5_media_candidates", {
            "candidate_id": cid, "project_id": project_id, "sentence": c.get("sentence"), "provider": c["provider"],
            "provider_item_id": c["provider_item_id"], "title": c["title"][:300], "canonical_url": c.get("canonical_url"),
            "original_url": c.get("original_url"), "creator": c.get("creator"), "published": c.get("published"),
            "licence": c.get("licence"), "rights_status": c["rights_status"], "authenticity": c["authenticity"],
            "provenance_confidence": c["provenance_confidence"], "relevance": c["relevance"],
            "decision": c["decision"], "reason": c["reason"][:500], "metadata_json": json.dumps(c.get("metadata", {}),
                                                                                              ensure_ascii=False),
            "retrieved_at": c.get("retrieved_at") or now(), "asset_id": c.get("asset_id"), "resolution": None})
    return cid


def save_provider_status(db: Database, health: dict[str, dict[str, Any]]) -> None:
    with db.tx() as con:
        for name, h in health.items():
            con.execute("DELETE FROM a5_provider_status WHERE provider = ?", (name,))
            insert(con, "a5_provider_status", {"provider": name, "state": h["state"], "failures": h["failures"],
                                               "last_error": h.get("last_error"), "last_ok_at": h.get("last_ok_at"),
                                               "checked_at": now()})


def review_queue(db: Database, project_id: str) -> list[dict[str, Any]]:
    """Everything a person should look at before this video is trusted: unsure cuts and unclear media rights."""
    out = [{"kind": "edit", "id": r["decision_id"], "at": r["src_start"], "what": f"{r['kind']}: \"{r['text']}\"",
            "why": r["reason"], "confidence": r["confidence"]}
           for r in db.all("SELECT * FROM a5_edit_decisions WHERE project_id = ? AND suggested = 'review' "
                           "AND applied = 0 AND resolution IS NULL ORDER BY src_start", (project_id,))]
    out += [{"kind": "media", "id": r["candidate_id"], "at": None, "what": f"{r['provider']}: {r['title']}",
             "why": r["reason"], "confidence": r["relevance"], "link": r["canonical_url"], "rights": r["rights_status"]}
            for r in db.all("SELECT * FROM a5_media_candidates WHERE project_id = ? AND decision = 'REVIEW' "
                            "AND resolution IS NULL", (project_id,))]
    return out


def resolve_review(db: Database, kind: str, ref_id: str, decision: str, actor: str = "creator") -> None:
    """Record a person's answer ('approve' or 'reject') to a review item. Media approved here is used by the
    next render of the video; nothing is changed in a video that already exists."""
    if decision not in ("approve", "reject"):
        raise ValueError("decision must be 'approve' or 'reject'")
    table, key = ("a5_edit_decisions", "decision_id") if kind == "edit" else ("a5_media_candidates", "candidate_id")
    with db.tx() as con:
        n = con.execute(f"UPDATE {table} SET resolution = ? WHERE {key} = ?", (f"{decision}:{actor}", ref_id)).rowcount
    if not n:
        raise KeyError(f"No such review item: {ref_id}")
