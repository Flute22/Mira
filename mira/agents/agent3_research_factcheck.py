"""Agent 3: Research & Fact-Checking.

Reads the picked topic's sources and builds a ResearchDossier: a list of
short facts, each tied to the source it came from. Claims no source supports
are left out. Gate G2: you approve the dossier before a script is written.
"""

from __future__ import annotations

import html
import logging
import re
from typing import Any

from ..http import HttpError, request
from ..llm import Gemini, LLMError
from ..store import Store

log = logging.getLogger(__name__)

MAX_PAGE_BYTES = 2_000_000
MAX_TEXT_CHARS = 6_000


def page_text(url: str) -> str:
    """Best-effort plain text of a public https page. Returns '' on failure."""
    if not url.startswith("https://"):
        return ""
    try:
        raw = request(url, timeout=20, retries=2)[:MAX_PAGE_BYTES]
    except HttpError as exc:
        log.info("Could not read source page (%s)", exc.status)
        return ""
    text = raw.decode("utf-8", "replace")
    text = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()[:MAX_TEXT_CHARS]


DOSSIER_PROMPT = """You are a careful fact-checker for a short video about: {title}

Below are the sources. Write down only facts that the source text clearly states.
Do not add anything from your own knowledge. If sources disagree, say so in "note".

{sources}

Return JSON only with keys:
"facts": list of objects {{"id": "F1", "text": one short plain sentence, "source": source index,
          "confidence": "high" or "medium"}},
"uncertain": list of short strings about points that are unclear or disputed,
"summary": two plain sentences on what the story is.
"""


def _validate(body: Any, n_sources: int) -> dict[str, Any]:
    if not isinstance(body, dict) or not isinstance(body.get("facts"), list):
        raise LLMError("Dossier must be an object with a 'facts' list.")
    facts = []
    for i, f in enumerate(body["facts"], 1):
        try:
            src = int(f["source"])
            text = str(f["text"]).strip()
        except (KeyError, TypeError, ValueError):
            continue
        if text and 0 <= src < n_sources:
            facts.append({
                "id": f"F{i}",
                "text": text,
                "source": src,
                "confidence": "high" if f.get("confidence") == "high" else "medium",
            })
    if not facts:
        raise LLMError("No fact could be tied to a source. Pick another topic.")
    return {
        "facts": facts,
        "uncertain": [str(u) for u in body.get("uncertain", []) if str(u).strip()],
        "summary": str(body.get("summary", "")).strip(),
    }


def run(store: Store, llm: Gemini, topic_id: int) -> int:
    topic = store.get_topic(topic_id)
    if topic["status"] != "picked":
        raise PermissionError(f"Topic {topic_id} is not picked (gate G1). Run: mira pick {topic_id}")

    blocks = []
    for i, s in enumerate(topic["sources"]):
        text = page_text(s["url"]) or s.get("summary", "")
        blocks.append(f"[{i}] {s['title']} ({s['url']})\n{text}")
    body = _validate(
        llm.generate_json(DOSSIER_PROMPT.format(title=topic["title"], sources="\n\n".join(blocks)),
                          temperature=0.1),
        len(topic["sources"]),
    )
    body["sources"] = topic["sources"]
    return store.add_dossier(topic_id, body)


def as_text(body: dict[str, Any]) -> str:
    out = [body.get("summary", ""), ""]
    for f in body["facts"]:
        src = body["sources"][f["source"]]
        out.append(f"{f['id']} ({f['confidence']}): {f['text']}  <- {src['url']}")
    if body.get("uncertain"):
        out += ["", "Unclear:"] + [f"- {u}" for u in body["uncertain"]]
    return "\n".join(out)
