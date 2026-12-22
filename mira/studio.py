"""The smart editor's stages, called from Agent 5 (agent5_video_production.py).

Each stage is a small function over the shared timeline; a stage that cannot run says why and the edit carries on
with the simpler method, never with a guess presented as fact.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import caption_engine, edit_planner, speech_analyzer
from .timeline_engine import Timeline

log = logging.getLogger(__name__)


@dataclass
class Smart:
    transcripts: dict[str, speech_analyzer.Transcript] = field(default_factory=dict)
    plans: dict[str, edit_planner.EditPlan] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    level: str = "balanced"

    @property
    def complete(self) -> bool:
        return bool(self.transcripts)


def protect_words(body: dict[str, Any]) -> set[str]:
    """Names and numbers of the approved script: a cut that would take one of them away waits for a human."""
    text = " ".join(s["narration"] for s in body["segments"])
    return {re.sub(r"\W+", "", w).lower() for w in text.split() if w[:1].isupper() and len(w) > 3 or any(c.isdigit() for c in w)}


def analyze(originals: list[dict[str, Any]], body: dict[str, Any], level: str,
            words_fn: Callable[..., list | None] | None = None) -> Smart:
    """Transcribe every original recording (what was said, never the script) and plan the cuts."""
    smart = Smart(level=level)
    protect = protect_words(body)
    for a in originals:
        tr = speech_analyzer.analyze(Path(a["path"]), a["meta"]["duration"], body["language"], words_fn=words_fn)
        if tr is None:
            smart.notes.append(f"{Path(a['path']).name}: no speech recogniser could run; the plain silence-based cut "
                               "was used and the captions need review")
            continue
        smart.transcripts[a["asset_id"]] = tr
        smart.plans[a["asset_id"]] = edit_planner.plan(tr, level, protect)
    return smart


def mapped_words(smart: Smart, tl: Timeline) -> list[tuple[Any, float, float]]:
    """Surviving words of every transcribed recording, with their times on the finished video."""
    out: list[tuple[Any, float, float]] = []
    for asset_id, tr in smart.transcripts.items():
        sub = Timeline(tl.size, tl.fps, tl.profile)
        sub.items = [i for i in tl.items if i.source_asset_id == asset_id]
        out += sub.map_words(tr.words)
    return sorted(out, key=lambda m: m[1])


def caption_cues(smart: Smart, tl: Timeline) -> list[caption_engine.Cue]:
    return caption_engine.build(mapped_words(smart, tl), tl.profile, tl.duration)
