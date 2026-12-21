"""Talk mode and the new start page: Mira answers out loud, never acts by itself, and every feature stays
reachable. No network: the model and the voice are faked."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import World
from test_web import Client, client  # noqa: F401  (fixture)
from mira import carousel, talk

PAGE = Path("mira/web_page.html").read_text(encoding="utf-8")


class Gateway:
    def __init__(self, answer: dict[str, Any]) -> None:
        self.answer, self.asked = answer, []

    def run(self, prompt, **values):
        self.asked.append(values)
        return self.answer


def test_reply_is_short_and_only_suggests_known_steps() -> None:
    g = Gateway({"say": "Sure!  I can find   new topics.", "action": "find_topics"})
    got = talk.reply(g, "find me something new", [{"who": "you", "text": "hi"}, {"who": "mira", "text": "Hello"}], "Nothing waiting.")
    assert got == {"say": "Sure! I can find new topics.", "action": "find_topics", "topic": "", "mood": "calm"}
    assert talk.reply(Gateway({"say": "Oh.", "action": "none", "mood": "concerned"}), "oops", [], "")["mood"] == "concerned"
    assert talk.MOODS["concerned"] != talk.MOODS["happy"]                # she sounds different too
    assert "Khushal: hi\nMira: Hello" in g.asked[0]["history"] and g.asked[0]["temperature"] == 0.6
    assert talk.reply(Gateway({"say": "ok", "action": "post_everything"}), "post it", [], "")["action"] == "none"
    with pytest.raises(ValueError):
        talk.reply(g, "   ", [], "")


def test_talk_and_speak_from_the_app(client: Client, monkeypatch) -> None:  # noqa: F811
    client.login()
    monkeypatch.setattr(talk, "reply", lambda g, said, h, st: {"say": "Heard: " + said, "action": "none", "topic": ""})
    status, _, out = client.request("POST", "/api/talk", {"text": "hello", "history": []})
    assert status == 200 and json.loads(out)["say"] == "Heard: hello"
    monkeypatch.setattr(talk, "speak", lambda text, mood="": b"ID3fake-mp3")
    status, headers, out = client.request("POST", "/api/speak", {"text": "Hello"})
    assert status == 200 and headers["Content-Type"] == "audio/mpeg" and out == b"ID3fake-mp3"

    def no_voice(text: str, mood: str = "") -> bytes:
        raise RuntimeError("No voice is set up. Run: pip install edge-tts")

    monkeypatch.setattr(talk, "speak", no_voice)
    assert client.request("POST", "/api/speak", {"text": "Hello"})[0] == 503
    assert client.request("POST", "/api/talk", {"text": "hi"}, headers={"X-Mira": "0"})[0] == 403


def test_your_own_book_idea(tmp_path: Path) -> None:
    idea = carousel.add_idea(tmp_path, "Atomic Habits by James Clear", space="main")
    assert (idea["title"], idea["by"], idea["kind"]) == ("Atomic Habits", "James Clear", "book")
    assert carousel.load(tmp_path, "main")["topics"][-1]["id"] == idea["id"]
    assert carousel.load(tmp_path, "soulnity")["topics"] == []                     # spaces stay apart
    with pytest.raises(ValueError):
        carousel.add_idea(tmp_path, "just some words", space="main")


def test_start_page_keeps_every_feature_reachable() -> None:
    for needed in ('id="newChat"', 'id="openSettings"', 'id="acMain"', 'id="acSoul"', 'id="discover"', 'id="own"',
                   "What should Mira make today?", '"Needs you"', '"Closed"', 'kind: "cards_post"', 'kind: "cards_make"',
                   'mix: "Mix"', '["mix", "Mix"', "startCall", "/api/talk", "/api/speak"):
        assert needed in PAGE, needed
    for chip in ('reel: ["Reel"', 'carousel: ["Carousel"', 'review: ["Book review"', 'ideas: ["Ideas"'):
        assert chip in PAGE, chip
    # talk never starts work without asking
    assert "if (await sure(step[0]" in PAGE


def test_start_page_offers_saved_reel_topics(client: Client, world: World) -> None:  # noqa: F811
    client.login()
    assert client.state()["reel_ideas"] == []                       # nothing researched yet
    client.act(kind="discover")
    ideas = client.state()["reel_ideas"]
    assert ideas and all(isinstance(t, str) and t for t in ideas)
    assert "data.reel_ideas" in PAGE
