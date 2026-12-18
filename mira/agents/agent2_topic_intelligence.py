"""Agent 2: Topic Intelligence.

Scores and merges Agent 1's candidates into a TopicShortlist.
Gate G1: you pick the topic. Nothing moves on without your pick.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import asdict
from typing import Any

from ..llm import Gemini, LLMError
from ..store import Store
from .agent1_trend_research import Item

log = logging.getLogger(__name__)

SCORING_MODEL_VERSION = "v1"

RANK_PROMPT = """You pick topics for short videos for a social media account about {niche}.
The audience is mostly in India and watches 30 to 90 second reels and YouTube videos.

Here are fresh items (index: source | title | summary):
{items}

Pick the {n} best topics. Score each one from 0 to 10 on:
"novelty" (is it new), "relevance" (does it matter to ordinary people, especially in India),
"clarity" (can it be explained simply in a short video), "evidence" (is it backed by a solid source).
Skip rumours, ads and duplicates. Merge items about the same story.

Return JSON only: a list of objects with keys
"title" (short, plain words), "angle" (one sentence: the hook for the video),
"novelty", "relevance", "clarity", "evidence" (numbers), "sources" (list of item indexes used).
"""

WEIGHTS = {"novelty": 0.25, "relevance": 0.35, "clarity": 0.2, "evidence": 0.2}


def _score(t: dict[str, Any]) -> float:
    total = 0.0
    for key, weight in WEIGHTS.items():
        value = min(max(float(t.get(key, 0)), 0.0), 10.0)
        total += weight * value
    return round(total, 2)


def rank(items: list[Item], llm: Gemini, niche: str, n: int = 5) -> list[dict[str, Any]]:
    if not items:
        return []
    listing = "\n".join(
        f"{i}: {it.source} | {it.title} | {it.summary[:200]}" for i, it in enumerate(items)
    )
    result = llm.generate_json(RANK_PROMPT.format(niche=niche, items=listing, n=n))
    if not isinstance(result, list):
        raise LLMError("Expected a JSON list of topics.")

    topics = []
    for t in result:
        try:
            idxs = sorted({int(i) for i in t.get("sources", []) if 0 <= int(i) < len(items)})
            if not idxs:
                continue  # every topic must trace to at least one real source
            topics.append({
                "title": str(t["title"]).strip(),
                "angle": str(t.get("angle", "")).strip(),
                "score": _score(t),
                "sources": [asdict(items[i]) for i in idxs],
            })
        except (KeyError, TypeError, ValueError) as exc:
            log.warning("Skipping a malformed topic: %s", exc)
    topics.sort(key=lambda t: t["score"], reverse=True)
    return topics[:n]


def run(items: list[Item], llm: Gemini, store: Store, niche: str, n: int = 5) -> list[int]:
    return [
        store.add_topic(t["title"], t["angle"], t["score"], t["sources"], str(uuid.uuid4()))
        for t in rank(items, llm, niche, n)
    ]
