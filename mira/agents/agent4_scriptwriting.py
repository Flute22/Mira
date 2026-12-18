"""Agent 4: Scriptwriting.

Turns an approved ResearchDossier into a script for you to record.
Every factual line must point to a dossier fact ID.
Gate G3: you approve the script before you record.
"""

from __future__ import annotations

from typing import Any

from ..llm import Gemini, LLMError
from ..store import Store

WORDS_PER_SECOND = 2.5  # normal speaking pace

SCRIPT_PROMPT = """Write a {seconds}-second {fmt} script that a creator will record on camera.
Account topic: {niche}. Story: {title}. Hook idea: {angle}

Use ONLY these checked facts. Do not add numbers, quotes or claims that are not here.
{facts}
{uncertain}
Style: {style}

Rules:
- Simple everyday {language_name}, short sentences, like talking to a friend.
- About {words} words in total.
- First line must make people stop scrolling.
- Last line asks people to follow or comment.

Return JSON only with keys:
"hook" (first line),
"lines": list of {{"text": what to say, "on_screen": 2-5 words of on-screen text,
          "facts": list of fact IDs this line uses, empty for hook or call to action}},
"caption" (Instagram caption, 1-2 short lines),
"hashtags" (5-8 hashtags without #),
"youtube_title" (under 70 characters, no clickbait),
"youtube_description" (2-3 plain lines).
"""

LANGUAGES = {"en": "English", "hi": "Hindi"}


def _validate(body: Any, fact_ids: set[str]) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise LLMError("Script is not a JSON object.")
    for key in ("hook", "lines", "caption", "hashtags", "youtube_title", "youtube_description"):
        if key not in body:
            raise LLMError(f"Script is missing '{key}'.")
    if not isinstance(body["lines"], list) or not body["lines"]:
        raise LLMError("Script has no lines.")
    for line in body["lines"]:
        if not isinstance(line, dict) or not str(line.get("text", "")).strip():
            raise LLMError("A script line has no text.")
        used = [str(f) for f in line.get("facts") or []]
        unknown = [f for f in used if f not in fact_ids]
        if unknown:
            raise LLMError(f"Script cites facts that are not in the dossier: {unknown}")
        line["facts"] = used
    body["hashtags"] = [str(h).lstrip("#").strip() for h in body["hashtags"] if str(h).strip()][:8]
    body["youtube_title"] = str(body["youtube_title"])[:100]
    return body


def run(store: Store, llm: Gemini, dossier_id: int, *, niche: str, fmt: str = "reel",
        seconds: int = 45, language: str = "en", style: str = "") -> int:
    if fmt not in ("reel", "youtube"):
        raise ValueError("fmt must be 'reel' or 'youtube'")
    if not 15 <= seconds <= 900:
        raise ValueError("seconds must be between 15 and 900")

    dossier = store.get_dossier(dossier_id)
    if dossier["status"] != "approved":
        raise PermissionError(f"Dossier {dossier_id} is not approved (gate G2). Run: mira approve dossier {dossier_id}")
    topic = store.get_topic(dossier["topic_id"])
    body = dossier["body"]

    facts = "\n".join(f"{f['id']}: {f['text']}" for f in body["facts"])
    uncertain = ""
    if body.get("uncertain"):
        uncertain = "Say these are unclear if you mention them: " + "; ".join(body["uncertain"])
    prompt = SCRIPT_PROMPT.format(
        seconds=seconds, fmt=fmt, niche=niche, title=topic["title"], angle=topic["angle"] or "",
        facts=facts, uncertain=uncertain, style=style or "friendly and clear",
        language_name=LANGUAGES.get(language, "English"), words=int(seconds * WORDS_PER_SECOND),
    )
    script = _validate(llm.generate_json(prompt, temperature=0.6), {f["id"] for f in body["facts"]})
    script["seconds"] = seconds
    script["sources"] = sorted({body["sources"][f["source"]]["url"] for f in body["facts"]})
    return store.add_script(dossier_id, fmt, script)


def as_text(body: dict[str, Any]) -> str:
    """Readable script for review and recording."""
    out = [f"HOOK: {body['hook']}", ""]
    for i, line in enumerate(body["lines"], 1):
        cites = f"  ({', '.join(line['facts'])})" if line.get("facts") else ""
        out.append(f"{i}. {line['text']}{cites}")
        if line.get("on_screen"):
            out.append(f"   [screen: {line['on_screen']}]")
    out += ["", f"CAPTION: {body['caption']}", "#" + " #".join(body["hashtags"]),
            "", f"YOUTUBE TITLE: {body['youtube_title']}", body["youtube_description"],
            "", "Sources:"] + body.get("sources", [])
    return "\n".join(out)
