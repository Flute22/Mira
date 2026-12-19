"""Topic search: the AI filter, feed reading and the settings around them. No network."""

from __future__ import annotations

from datetime import timedelta
from email.utils import format_datetime
from pathlib import Path

import pytest

from mira.agents import agent1_trend_research as a1
from mira.config import ConfigError, load_profile
from mira.util import utc_now

TERMS = load_profile(Path("absent.json"))["ai_terms"]


def ob(title: str, summary: str = "", source_type: str = "NEWS") -> a1.Observation:
    return a1.Observation("x", source_type, title, "https://example.com/a", summary)


def test_only_ai_stories_are_kept() -> None:
    for title in ("New AI-powered editor", "How to use ChatGPT at work", "GPT-6 is here", "LLMs get cheaper"):
        assert a1.is_about_ai(ob(title), TERMS), title
    for title in ("Magnetic nanocomposite for methylene blue degradation", "Rain said to hit Mumbai",
                  "Survey of macroeconomic nowcasting"):
        assert not a1.is_about_ai(ob(title), TERMS), title
    assert not a1.is_about_ai(ob("Startup raises funds", "It may use AI."), TERMS)
    assert a1.is_about_ai(ob("Startup raises funds", "An AI chatbot firm."), TERMS)
    assert a1.is_about_ai(ob("Introducing our next release", source_type="OFFICIAL"), TERMS)


def test_feeds_keep_only_fresh_items() -> None:
    def item(n: int, hours: float) -> str:
        when = format_datetime(utc_now() - timedelta(hours=hours))
        return f"<item><title>Post {n}</title><link>http://example.com/{n}</link><pubDate>{when}</pubDate></item>"

    rss = f"<rss><channel>{item(1, 2)}{item(2, 200)}{item(3, -900)}{item(4, 30)}</channel></rss>".encode()
    got = a1.parse_feed(rss, "india_tech", "NEWS", "example.com")
    assert [o.title for o in got] == ["Post 1", "Post 4"] and got[0].url == "https://example.com/1"
    stamp = (utc_now() - timedelta(hours=1)).isoformat()
    atom = (f'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Tool</title><published>{stamp}</published>'
            '<link rel="alternate" href="https://example.com/t"/></entry></feed>').encode()
    assert [o.url for o in a1.parse_feed(atom, "producthunt", "NEWS", "ph")] == ["https://example.com/t"]


def test_dates_are_read_on_every_weekday() -> None:
    for day, name in enumerate(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"), start=14):
        assert a1.to_utc(f"{name}, {day} Dec 2026 10:00:00 GMT") == f"2026-12-{day}T10:00:00Z", name


def test_one_bad_address_does_not_lose_the_rest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(a1.time, "sleep", lambda s: None)

    def one(item: str):
        if item == "bad":
            raise ConnectionError("down")
        return [ob(item)]

    assert [o.title for o in a1._each("x", ["a", "bad", "b"], one)] == ["a", "b"]
    with pytest.raises(ConnectionError):
        a1._each("x", ["bad"], one)


def test_sources_and_limits(tmp_path: Path) -> None:
    profile = load_profile(tmp_path / "absent.json")
    collectors = a1.collectors_for(profile, {"YOUTUBE_API_KEY": "k"})
    assert set(collectors) == {s.key for s in a1.REGISTRY} == set(profile["sources"])
    assert all(profile["daily_limits"].get(key) for key in collectors)
    assert not {"openalex", "crossref"} & set(collectors)
    old = tmp_path / "old.json"
    old.write_text('{"sources": ["arxiv", "openalex", "crossref"]}', encoding="utf-8")
    assert load_profile(old)["sources"] == ["arxiv"]
    old.write_text('{"feeds": {"india_tech": ["file:///etc/passwd"]}}', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_profile(old)
