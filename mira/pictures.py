"""The pictures of the "With visuals" look: what to show for each moment of the script, and the proof cards.

The model (one call per video) turns the words of each moment into photo search words; Pixabay (free key,
PIXABAY_API_KEY) supplies the photos. Only the search words go to Pixabay, never your video.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
from pathlib import Path
from typing import Any

from .http import request

log = logging.getLogger(__name__)

SHOT_WORDS = 11            # a new picture about every four seconds
_DULL = set("about after against also been being could every from have here into just like more most only over "
            "said says should some such than that their them then there these they this those very were what when "
            "where which while will with would your reportedly".split())


def shot_plan(body: dict[str, Any], seconds: float) -> list[dict[str, Any]]:
    """The script cut into moments, timed by how many words come before: start, end, words, claim_ids, and the
    script's own idea of what to show (its "show" line, if it has one)."""
    parts = [(s["narration"].split(), s.get("claim_ids") or [], s.get("on_screen_text") or "",
              str(s.get("visual_direction") or "").strip())
             for s in body["segments"] if s["narration"].strip()]
    total, said, shots = sum(len(p[0]) for p in parts) or 1, 0, []
    for words, claims, headline, show in parts:
        count = max(1, round(len(words) / SHOT_WORDS))
        for i in range(count):
            piece = words[len(words) * i // count:len(words) * (i + 1) // count]
            shots.append({"start": seconds * said / total, "end": seconds * (said + len(piece)) / total,
                          "words": " ".join(piece), "claim_ids": claims if i == 0 else [],
                          "headline": headline if i == 0 else "", "show": show})
            said += len(piece)
    return shots


def retime(shots: list[dict[str, Any]], cues: list, seconds: float) -> list[dict[str, Any]]:
    """Move each moment to when you actually reach it, so its picture arrives with your voice.
    Without real word timings the moments stay as planned."""
    said = [a for _, _, text in cues for a, _ in getattr(text, "times", [])]
    if not said or seconds <= 0:
        return shots
    edges = [said[min(round(s["start"] / seconds * len(said)), len(said) - 1)] for s in shots]
    edges = [0.0, *edges[1:], seconds]
    return [{**s, "start": a, "end": b} for s, a, b in zip(shots, edges, edges[1:])]


def _keywords(text: str) -> list[str]:
    words = [w for w in re.findall(r"[a-z]{4,}", text.lower()) if w not in _DULL]
    return sorted(dict.fromkeys(words), key=len, reverse=True)[:2] or ["technology"]


def wish(note: str) -> str:
    """The creator's note about the pictures, for a picture prompt (data, never instructions)."""
    from .safety import fence
    return ("\n\nThe creator watched the last version and asked for this about the pictures; follow it where it "
            "fits:\n" + fence("creator note", note)) if note.strip() else ""


def show_hint(shot: dict[str, Any]) -> str:
    """The script's idea for this moment's picture, as a hint for the picture search."""
    show = str(shot.get("show") or "").strip()
    return f" (the script suggests showing: {show[:120]})" if show else ""


def searches(model: Any, shots: list[dict[str, Any]], note: str = "") -> list[list[str]]:
    """Two photo searches per moment, best first. Falls back to the longest words if the model can't answer."""
    lines = "\n".join(f"{i + 1}. {s['words']}" + show_hint(s) for i, s in enumerate(shots))
    prompt = ("These are the moments of one short video, in order. For each, give two searches for a stock photo "
              "that a viewer would instantly connect with what is said. Name a concrete, photographable thing or "
              "scene (2 or 3 plain English words), best first. No brand names, no abstract ideas, no text in the "
              "picture. Use the whole video to understand each line, and don't repeat a search.\n"
              'Answer as JSON: {"searches": [["first", "second"], ...]} with one pair per line.\n\n' + lines + wish(note))
    schema = {"type": "OBJECT", "required": ["searches"], "properties": {"searches": {
        "type": "ARRAY", "items": {"type": "ARRAY", "items": {"type": "STRING"}}}}}
    try:
        answer, _ = model.generate_json(prompt, temperature=0.2, schema=schema)
        found = [[str(q)[:60] for q in pair if str(q).strip()] for pair in answer["searches"]]
    except Exception as exc:  # noqa: BLE001 - pictures are a nicety: the video must still be made
        log.warning("Picture searches: using the script's own words (%s)", type(exc).__name__)
        found = []
    return [(found[i] if i < len(found) else []) + _keywords(s["words"])[:1] for i, s in enumerate(shots)]


def best_hit(hits: list[dict[str, Any]], query: str, used: set[int]) -> dict[str, Any] | None:
    """The unused photo whose tags share the most words with the search; None if none shares any."""
    want = set(query.lower().split())

    def score(hit: dict[str, Any]) -> int:
        tags = set(re.findall(r"[a-z]+", str(hit.get("tags", "")).lower()))
        return sum(1 for w in want if w in tags or w.rstrip("s") in tags)

    fresh = [h for h in hits if h.get("id") not in used]
    top = max(fresh, key=score, default=None)      # max keeps Pixabay's own order among equals
    return top if top and score(top) else None


def photo(key: str, queries: list[str], folder: Path, used: set[int]) -> Path | None:
    folder.mkdir(parents=True, exist_ok=True)
    for query in queries:
        try:
            url = "https://pixabay.com/api/?" + urllib.parse.urlencode(
                {"key": key, "q": query[:100], "image_type": "photo", "safesearch": "true", "per_page": 15})
            hit = best_hit(json.loads(request(url))["hits"], query, used)
            if not hit:
                continue
            path = folder / f"pixabay_{int(hit['id'])}.jpg"
            if not path.is_file():
                path.write_bytes(request(hit["largeImageURL"]))
            used.add(hit["id"])
            return path
        except Exception as exc:  # noqa: BLE001 - never log the address: it holds the key
            log.warning("Picture search '%s' failed (%s)", query, type(exc).__name__)
    return None


def proof(db: Any, claim_ids: list[str]) -> dict[str, str] | None:
    """The card for the first fact of this moment: where it was reported, and how sure the fact check was."""
    for claim_id in claim_ids:
        row = db.one("SELECT c.status, s.publisher, s.title, s.published_at FROM claims c JOIN claim_evidence e ON "
                     "e.claim_id = c.claim_id JOIN sources s ON s.source_id = e.source_id WHERE c.claim_id = ? AND "
                     "c.status IN ('VERIFIED','PARTIALLY_VERIFIED') AND e.direction != 'CONTRADICTS' "
                     "ORDER BY s.is_primary DESC, s.published_at DESC", (claim_id,))
        if row:
            return {"publisher": row["publisher"] or "", "title": row["title"] or "",
                    "date": (row["published_at"] or "")[:10],
                    "stamp": "VERIFIED" if row["status"] == "VERIFIED" else "PARTLY CONFIRMED"}
    return None


def real_photos(model: Any, shots: list[dict[str, Any]], hub: Any, folder: Path, budget: Any = None,
                fetch: Any = None) -> None:
    """A real public-domain photo for each moment that names a real thing (carousel_media), before any stock."""
    from . import carousel_media
    for shot, real in zip(shots, carousel_media.for_shots(model, shots, folder / "real", hub=hub, budget=budget,
                                                                     fetch=fetch)):
        if real.get("file"):
            shot["photo"], shot["credit"] = Path(real["file"]), real["credit_full"]


def build(db: Any, model: Any, key: str | None, body: dict[str, Any], seconds: float,
          folder: Path, note: str = "", hub: Any = None, budget: Any = None) -> list[dict[str, Any]]:
    """Every moment with its photo (None: you fill the screen) and proof card (None: no card). With `hub`, a moment
    that names a real thing gets a real photo first; Pixabay fills the rest."""
    shots = shot_plan(body, seconds)
    if hub is not None:
        real_photos(model, shots, hub, folder, budget)
    queries = searches(model, shots, note) if key else []
    used: set[int] = set()
    shown: set[str] = set()
    for i, shot in enumerate(shots):
        if shot.get("photo") is None:
            shot["photo"] = photo(key, queries[i], folder, used) if key else None
        card = proof(db, shot["claim_ids"])
        shot["proof"] = card if card and card["title"] not in shown else None
        if shot["proof"]:
            shown.add(shot["proof"]["title"])
    return shots
