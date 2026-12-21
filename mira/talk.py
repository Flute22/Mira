"""Talk mode: speak to Mira and hear it answer, like a call. All free.

The browser turns your speech into text (its own speech recognition), Mira answers in a few short spoken
sentences (one Gemini call), and the answer is read aloud with edge-tts (Microsoft's free online voices).
Mira never acts on its own from talk: when you ask it to start something, it suggests the step and the page
asks you to confirm, the same as pressing the button.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from .llm import Prompt

log = logging.getLogger(__name__)

VOICE = "en-IN-NeerjaNeural"          # a natural, warm Indian English voice (free)
VOICE_HI = "hi-IN-SwaraNeural"
# The mood of each reply picks her face (web_page.html) and how her voice sounds: (speed, pitch).
MOODS = {"calm": ("+4%", "+0Hz"), "happy": ("+9%", "+14Hz"), "concerned": ("-7%", "-6Hz"),
         "thinking": ("-4%", "-2Hz"), "asking": ("+3%", "+6Hz")}
MAX_TURNS = 8                          # how much of the conversation Mira sees
MAX_SAY = 600                          # characters read aloud per reply
ACTIONS = ("none", "find_topics", "make_reel", "carousel_ideas", "review_ideas", "open_ideas", "open_needs")

TALK = Prompt(
    "talk.reply", "2", "Spoken reply in talk mode",
    """You are Mira, Khushal's friendly assistant for his Instagram reels, carousels and book reviews.
You are on a voice call with him, so answer the way a person talks: one to three short sentences, warm and
plain, no lists, no markdown, no emoji. Answer in the language he used (English or Hindi).

What Mira can do (only suggest these; never claim you already did something):
- find_topics: search today's AI news for new reel topics
- make_reel: start a reel about a subject he names (put the subject in "topic")
- carousel_ideas / review_ideas: get new carousel or book review ideas
- open_ideas: show the carousel and book review ideas; open_needs: show what is waiting for him
If he asks for one of these, say you can do it and set "action"; the app asks him to confirm.
Otherwise "action" is "none".

"mood" is how you feel saying this reply, so your face and voice match it: happy (good news, something went well,
a greeting), concerned (he made a mistake, something failed or he is worried: gentle and caring, never angry or
blaming), thinking (weighing something up), asking (you need an answer from him), calm (anything else).

Where things stand right now:
{status}

The call so far:
{history}

Khushal just said: {said}""",
    schema={"type": "OBJECT", "properties": {
        "say": {"type": "STRING"},
        "action": {"type": "STRING", "enum": list(ACTIONS)},
        "topic": {"type": "STRING"}, "mood": {"type": "STRING", "enum": list(MOODS)}},
        "required": ["say", "action", "mood"]},
)


def _clean(text: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()[:limit]


def reply(gateway: Any, said: str, history: list[dict[str, Any]], status: str) -> dict[str, str]:
    """Mira's answer to what you just said: {"say", "action", "topic", "mood"}."""
    said = _clean(said, 500)
    if not said:
        raise ValueError("I didn't catch that. Try again.")
    lines = []
    for turn in history[-MAX_TURNS:]:
        who = "Mira" if turn.get("who") == "mira" else "Khushal"
        lines.append(f"{who}: {_clean(turn.get('text'), 300)}")
    got = gateway.run(TALK, said=said, history="\n".join(lines) or "(just started)", status=status or "(nothing yet)",
                      temperature=0.6)
    action = str(got.get("action") or "none")
    return {"say": _clean(got.get("say"), MAX_SAY) or "Sorry, say that again?",
            "action": action if action in ACTIONS else "none",
            "topic": _clean(got.get("topic"), 140),
            "mood": got.get("mood") if got.get("mood") in MOODS else "calm"}


def speak(text: str, voice: str = "", mood: str = "calm") -> bytes:
    """The text read aloud (MP3), with edge-tts, in the tone of the mood. Raises RuntimeError when no voice can be made."""
    text = _clean(text, MAX_SAY)
    if not text:
        raise ValueError("Nothing to say.")
    try:
        import edge_tts
    except ImportError as exc:
        raise RuntimeError("No voice is set up. Run: pip install edge-tts") from exc
    name = voice or (VOICE_HI if re.search(r"[\u0900-\u097F]", text) else VOICE)

    rate, pitch = MOODS.get(mood, MOODS["calm"])

    async def run() -> bytes:
        audio = bytearray()
        async for chunk in edge_tts.Communicate(text, name, rate=rate, pitch=pitch).stream():
            if chunk["type"] == "audio":
                audio.extend(chunk["data"])
        return bytes(audio)

    last: Exception | None = None
    for _ in range(2):
        try:
            audio = asyncio.run(run())
            if audio:
                return audio
        except Exception as exc:  # noqa: BLE001 - a network hiccup: try once more
            last = exc
    raise RuntimeError(f"The voice didn't come through ({type(last).__name__ if last else 'empty'}).")
