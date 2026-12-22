"""Is this item authentic, may we use it, and how do we label it? Plus near-duplicate detection.

Two separate questions are answered and stored separately:
  authenticity   who actually published it (official publisher, institutional archive, a mirror, a community upload,
                 a repost or compilation)
  rights         whether the licence clearly allows this use (public domain, CC0, CC BY, CC BY-SA with credit)
Only items whose rights are clearly fine are included automatically; everything unclear goes to a human review queue.
An article is a research reference only: nothing here ever screenshots a page.
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .media_providers.base import (ARCHIVE, CLEAR, COMMUNITY, MIRROR, OFFICIAL, REJECTED, REVIEW, Authenticity,
                                   MediaItem, Rights)

SOURCE_LEVELS = (OFFICIAL, ARCHIVE)          # authentic enough to be called "archival" on screen


@dataclass
class Verdict:
    decision: str                # INCLUDED | REVIEW | REJECTED
    reason: str
    label: str                   # ARCHIVAL | ILLUSTRATIVE (how it is shown to the viewer)
    rights: Rights
    authenticity: Authenticity
    provenance: dict[str, Any]


def provenance_record(item: MediaItem, rights: Rights, auth: Authenticity) -> dict[str, Any]:
    """Everything needed to trace the item back to its publisher (stored with the asset and the timeline item)."""
    confidence = auth.confidence - (0.15 if not item.creator and not item.publisher else 0) - (0.1 if not item.published else 0)
    return {"provider": item.provider, "provider_item_id": item.item_id, "publisher": item.publisher,
            "canonical_url": item.canonical_url, "original_url": item.original_url, "creator": item.creator,
            "published": item.published, "description": item.description[:400], "retrieved_at": item.retrieved_at,
            "authenticity": auth.level, "authenticity_reason": auth.reason,
            "provenance_confidence": round(max(0.0, min(1.0, confidence)), 2),
            "rights_basis": rights.basis, "rights_status": rights.status, "rights_evidence": rights.evidence,
            "rights_verified_at": rights.verified_at, "conditions": rights.conditions, "credit": rights.attribution}


def judge(item: MediaItem, rights: Rights, auth: Authenticity, need: str, relevance: float,
          min_relevance: float = 0.45) -> Verdict:
    """INCLUDED only when the rights are clearly fine AND the item really shows what is being said."""
    prov = provenance_record(item, rights, auth)
    label = "ARCHIVAL" if auth.level in SOURCE_LEVELS and relevance >= 0.6 else "ILLUSTRATIVE"

    def v(decision: str, reason: str) -> Verdict:
        return Verdict(decision, reason, label, rights, auth, prov)

    if rights.status == REJECTED:
        return v("REJECTED", f"rights: {rights.reason}")
    if relevance < min_relevance:
        return v("REJECTED", f"not about what is being said (match {relevance:.2f})")
    if auth.level == "AGGREGATED_REPOST":
        return v("REJECTED", "a repost, compilation or reaction, not an official source")
    if rights.status != CLEAR:
        return v("REVIEW", f"rights need a human look: {rights.reason}")
    if need == "archival" and auth.level not in (OFFICIAL, ARCHIVE, MIRROR):
        return v("REVIEW", "the words describe a real event; this copy does not come from the publisher or an archive")
    return v("INCLUDED", f"{rights.basis} ({auth.level.lower().replace('_', ' ')}), match {relevance:.2f}")


def credit_line(item: MediaItem, rights: Rights) -> str:
    """The text shown or listed for credit, including what a CC licence asks for."""
    base = rights.attribution or item.attribution or item.publisher or item.provider
    if rights.basis in ("CC_BY", "CC_BY_SA"):
        return f"{base} ({rights.basis.replace('_', '-').replace('CC-', 'CC ')})"
    return base


# ------------------------------------------------------------------ near-duplicates

def fingerprint(path: Path, kind: str) -> int | None:
    """A 64-bit average hash of the picture (or of a video's frame at 1 s); similar pictures differ by few bits."""
    try:
        from PIL import Image
    except ImportError:
        return None
    src = path
    tmp = None
    if kind == "video":
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            return None
        tmp = path.with_suffix(".fp.png")
        done = subprocess.run([ffmpeg, "-v", "error", "-y", "-ss", "1", "-i", str(path), "-frames:v", "1", str(tmp)],
                              capture_output=True, timeout=120)
        if done.returncode or not tmp.is_file():
            return None
        src = tmp
    try:
        with Image.open(src) as im:
            px = list(im.convert("L").resize((8, 8)).tobytes())
    except Exception:
        return None
    finally:
        if tmp and tmp.exists():
            tmp.unlink()
    avg = sum(px) / 64
    return sum(1 << i for i, p in enumerate(px) if p >= avg)


def distance(a: int, b: int) -> int:
    return bin(a ^ b).count("1")
