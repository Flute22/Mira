"""The daily book (main account): 9 AM picks, your pick or Mira's top pick at 11 AM, review and carousel of one book."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mira import carousel, daily_book as daily

from test_carousel import Gateway, _painter

IST = daily.IST


class Books(Gateway):
    def run(self, prompt: Any, **values: Any) -> Any:
        if prompt.prompt_id == "daily.books":
            return values["validate"]({"books": [{"title": "Deep Work", "author": "Cal Newport", "why": "focus"},
                                                 {"title": "Sapiens", "author": "Yuval Noah Harari", "why": "us"},
                                                 {"title": "Atomic Habits", "author": "James Clear", "why": "habits"}]})
        return super().run(prompt, **values)


def world(tmp_path: Path, monkeypatch: Any) -> SimpleNamespace:
    made: list[tuple[str, str]] = []
    real = carousel.make

    def make(o: Any, topic_id: str, look: str = "classic", **kw: Any) -> str:
        made.append((topic_id, kw["what_to_make"]))
        return real(o, topic_id, look, painter=_painter, facts=lambda *a: {"cover": "", "rating": ""}, **kw)

    monkeypatch.setattr(carousel, "make", make)
    wiki = "Deep Work is a book by Cal Newport. Sapiens by Harari. " * 30
    o = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path, pixabay_api_key=""), env={}, gateway=Books(),
                        fetch=lambda url: wiki, made=made)
    return o


def at(hour: int, minute: int = 0, day: int = 21) -> dt.datetime:
    return dt.datetime(2026, 12, day, hour, minute, tzinfo=IST)


def test_picks_at_nine_and_mira_posts_its_top_pick_at_eleven(tmp_path: Path, monkeypatch: Any) -> None:
    o = world(tmp_path, monkeypatch)
    assert daily.due(o, at(8, 59)) == ""
    assert daily.due(o, at(9, 0)) == "picks"
    assert "Pick one by 11:00 AM" in daily.suggest(o, at(9, 0))
    day = carousel.load(tmp_path, "main")["daily"]
    assert len(day["picks"]) == 3 and daily.due(o, at(10, 59)) == ""
    assert daily.due(o, at(11, 0)) == "post"
    said = daily.choose(o, by="Mira", when=at(11, 0))
    assert "Mira chose Deep Work" in said
    assert [w for _, w in o.made] == ["review", "carousel"] and {t for t, _ in o.made} == {day["picks"][0]}
    state = carousel.load(tmp_path, "main")
    assert state["daily"]["status"] == "done" and len(state["posts"]) == 2
    assert daily.due(o, at(12, 0)) == ""                 # one book a day
    assert daily.due(o, at(9, 0, day=22)) == "picks"     # and the next day starts again


def test_your_pick_wins_and_late_picks_get_two_hours(tmp_path: Path, monkeypatch: Any) -> None:
    o = world(tmp_path, monkeypatch)
    daily.suggest(o, at(14, 0))                          # Mira was off at 9
    assert daily.due(o, at(15, 59)) == "" and daily.due(o, at(16, 0)) == "post"
    second = carousel.load(tmp_path, "main")["daily"]["picks"][1]
    assert "You chose Sapiens" in daily.choose(o, second, when=at(14, 30))
    assert {t for t, _ in o.made} == {second}
    try:
        daily.choose(o, by="Mira", when=at(16, 0))
    except ValueError as exc:
        assert "already chosen" in str(exc)
    else:
        raise AssertionError("posted a second book the same day")


def test_daily_picks_stay_out_of_the_ideas_list(tmp_path: Path, monkeypatch: Any) -> None:
    o = world(tmp_path, monkeypatch)
    daily.suggest(o, at(9))
    carousel.topics(o, "review", space="main")                         # new ideas don't remove today's picks
    state = carousel.load(tmp_path, "main")
    assert all(any(t["id"] == p for t in state["topics"]) for p in state["daily"]["picks"])


def test_the_daily_auto_post_still_posts_by_itself(tmp_path: Path, monkeypatch: Any) -> None:
    """Make in the main space no longer posts, but the 11 AM daily book still does, with no click."""
    o = world(tmp_path, monkeypatch)
    o.env = {"IG_USER_ID": "main", "IG_USER_ID_2": "soul", "IG_ACCESS_TOKEN": "t", "MAIN_HANDLE": "@me"}
    sent: list[str] = []
    monkeypatch.setattr(carousel, "publish", lambda files, caption, env, space="soulnity", **k:
                        sent.append(space) or "https://instagram.com/p/" + space)
    daily.suggest(o, at(9, 0))
    assert daily.due(o, at(11, 0)) == "post"
    daily.choose(o, by="Mira", when=at(11, 0))
    posts = carousel.load(tmp_path, "main")["posts"]
    assert sent == ["main", "main"] and all(p["status"] == "posted" for p in posts)   # review and carousel
    assert carousel.load(tmp_path, "main")["daily"]["status"] == "done"
