"""The best posting hour, learned from (fake) Instagram insights. Nothing here ever blocks a post."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mira import best_time, carousel, daily_book

IST = best_time.IST
NOW = dt.datetime(2027, 1, 20, 12, 0, tzinfo=IST)
ENV = {"IG_USER_ID": "main", "IG_USER_ID_2": "soul", "IG_ACCESS_TOKEN": "t"}


def instagram(posts: list[tuple[int, int, int]], permission: bool = True, broken: str = "") -> Any:
    """posts: (days ago, IST hour, reach)."""
    def call(url: str, **kw: Any) -> bytes:
        if broken and broken in url:
            raise ValueError("boom")
        if "me/permissions" in url:
            return json.dumps({"data": [{"permission": "instagram_manage_insights",
                                         "status": "granted" if permission else "declined"}]}).encode()
        if "online_followers" in url:
            return json.dumps({"data": [{"values": [{"value": {str(h): 10 for h in range(24)}}]}]}).encode()
        if "/media?" in url:
            out = []
            for i, (ago, hour, _) in enumerate(posts):
                t = (NOW - dt.timedelta(days=ago)).replace(hour=hour).astimezone(dt.timezone.utc)
                out.append({"id": f"m{i}", "timestamp": t.strftime("%Y-%m-%dT%H:%M:%S+0000"), "like_count": 1})
            return json.dumps({"data": out}).encode()
        i = int(url.rsplit("/", 1)[0].rsplit("/m", 1)[1])
        return json.dumps({"data": [{"name": "reach", "values": [{"value": posts[i][2]}]}]}).encode()
    return call


def test_too_little_data_keeps_eleven() -> None:
    seen = best_time.read(ENV, instagram([(1, 19, 900), (2, 19, 900)]), NOW)
    picked = best_time.choose(seen, NOW)
    assert picked["hour"] == 11 and "two weeks" in picked["why"]


def test_recent_results_move_the_time_and_stay_in_range() -> None:
    posts = [(d, 19, 1000) for d in range(1, 15)]                  # lately, 7 PM posts do well
    posts += [(d, 11, 300) for d in range(2, 16, 2)]
    posts += [(d, 8, 99999) for d in range(1, 15)]                  # 8 AM is outside 9 AM to 10 PM
    picked = best_time.choose(best_time.read(ENV, instagram(posts), NOW), NOW)
    assert picked["hour"] == 19 and "7 PM" in picked["why"]


def test_recent_posts_count_more() -> None:
    old_good = [(d, 13, 2000) for d in range(30, 60, 2)]           # a month ago 1 PM was best
    new_good = [(d, 20, 1200) for d in range(1, 15)]                # now 8 PM is
    picked = best_time.choose(best_time.read(ENV, instagram(old_good + new_good), NOW), NOW)
    assert picked["hour"] == 20


def test_missing_permission_is_named_and_nothing_breaks(tmp_path: Path) -> None:
    seen = best_time.read(ENV, instagram([], permission=False, broken="online_followers"), NOW)
    assert "instagram_manage_insights" in seen["problem"]
    o = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path), env=ENV)

    def down(url: str, **kw: Any) -> bytes:
        raise ValueError("Instagram is down")

    assert best_time.update(o, down, NOW)["hour"] == 11              # every call failing still gives a time
    assert best_time.due(o, NOW + dt.timedelta(days=1))              # and it tries again tomorrow


def _fixed_at_seven(tmp_path: Path) -> SimpleNamespace:
    o = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path), env=ENV)
    best_time.update(o, instagram([(1, 19, 900)] * 3), NOW)          # first days: not enough yet
    assert best_time.current(o)["hour"] == 11 and not best_time.current(o).get("locked_at")
    fixed = best_time.update(o, instagram([(d, 19, 1000) for d in range(1, 15)]), NOW + dt.timedelta(days=1))
    assert (fixed["hour"], fixed["locked_at"]) == (19, "2027-01-21")
    assert best_time.recheck_on(fixed) == "2027-04-21"
    return o


def never(url: str, **kw: Any) -> bytes:
    raise AssertionError("asked Instagram when it shouldn't")


def test_fixed_after_two_weeks_then_quiet_until_three_months(tmp_path: Path) -> None:
    o = _fixed_at_seven(tmp_path)
    for days in (2, 30, 88):                                         # no checks in between
        at = NOW + dt.timedelta(days=days)
        assert not best_time.due(o, at) and best_time.update(o, never, at)["hour"] == 19
    assert best_time.due(o, dt.datetime(2027, 4, 21, 10, tzinfo=IST))


def test_three_month_check_switches_only_when_clearly_better(tmp_path: Path) -> None:
    o = _fixed_at_seven(tmp_path)
    check = dt.datetime(2027, 4, 21, 10, tzinfo=IST)
    later = [(d, 13, 3000) for d in range(1, 15)] + [(d, 19, 1000) for d in range(1, 15)]
    switched = best_time.update(o, instagram(later), check)
    assert (switched["hour"], switched["switched_from"], switched["rechecked_at"]) == (13, 19, "2027-04-21")
    assert not best_time.due(o, check + dt.timedelta(days=200))      # that was the last check
    assert best_time.update(o, never, check + dt.timedelta(days=200))["hour"] == 13


def test_three_month_check_keeps_the_time_when_close(tmp_path: Path) -> None:
    o = _fixed_at_seven(tmp_path)
    check = dt.datetime(2027, 4, 22, 10, tzinfo=IST)
    close = [(d, 13, 1050) for d in range(1, 15)] + [(d, 19, 1000) for d in range(1, 15)]
    kept = best_time.update(o, instagram(close), check)
    assert kept["hour"] == 19 and kept["rechecked_at"] == "2027-04-22" and "stays" in kept["why"]


def test_three_month_check_that_cant_read_keeps_the_time_and_retries(tmp_path: Path) -> None:
    o = _fixed_at_seven(tmp_path)
    check = dt.datetime(2027, 4, 21, 10, tzinfo=IST)

    def down(url: str, **kw: Any) -> bytes:
        raise ValueError("Instagram is down")

    kept = best_time.update(o, down, check)
    assert kept["hour"] == 19 and not kept.get("rechecked_at")
    assert best_time.due(o, check + dt.timedelta(days=1))


def test_the_daily_auto_post_uses_the_chosen_hour(tmp_path: Path) -> None:
    state = carousel.load(tmp_path, "main")
    state["best_time"] = {"hour": 19, "why": "7 PM: test", "checked_at": NOW.isoformat(), "problem": ""}
    carousel._save(tmp_path, state, "main")

    class Gateway:
        def run(self, prompt: Any, **values: Any) -> Any:
            return values["validate"]({"books": [{"title": f"Book {i}", "author": "A B", "why": ""} for i in range(3)]})

    o = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path), env={}, gateway=Gateway())
    nine = dt.datetime(2027, 1, 20, 9, 0, tzinfo=IST)
    assert "7:00 PM" in daily_book.suggest(o, nine)
    assert daily_book.due(o, nine.replace(hour=18, minute=59)) == ""
    assert daily_book.due(o, nine.replace(hour=19)) == "post"
