"""Careful research: free sources first, Apify only as a capped last resort, Instagram hashtags that skip
cleanly, results kept for the day, and no repeat Gemini calls for the same check. No network."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from test_apify import Calls, _news, _reddit_post, _run, setup  # noqa: F401  (fixture)
from mira import apify
from mira.agents import agent1_trend_research as a1
from mira.db import Database
from mira.http import HttpError
from mira.llm import ModelGateway, Prompt
from mira.retry import ClassifiedError, FailureClass
from mira.util import new_id

ENV = {"IG_USER_ID": "17841", "IG_ACCESS_TOKEN": "t"}


@pytest.fixture(autouse=True)
def fresh_spend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(apify, "_spend", {})


def test_apify_stops_at_the_monthly_cap(setup, monkeypatch) -> None:  # noqa: F811
    db, profile = setup
    calls = Calls()
    monkeypatch.setattr(apify, "month_spend", lambda env, runs, per_run, call=None: (4.61, "Apify's usage page"))
    got = _run(db, profile, {"google_news": calls.make("news", _news()), "reddit": calls.make("reddit", [])},
               {"reddit": calls.make("apify-reddit", [_reddit_post("apify")])})
    assert "apify-reddit" not in calls.names and "news" in calls.names           # free first, Apify paused
    assert any("$4.61 of $4.50" in f for f in got.get("flags", []) + json.dumps(got).split('"'))


def test_apify_is_the_last_resort_below_the_cap(setup, monkeypatch) -> None:  # noqa: F811
    db, profile = setup
    calls = Calls()
    monkeypatch.setattr(apify, "month_spend", lambda env, runs, per_run, call=None: (1.0, "x"))
    _run(db, profile, {"google_news": calls.make("news", _news()), "reddit": calls.make("reddit", [_reddit_post(None)])},
         {"reddit": calls.make("apify-reddit", [_reddit_post("apify")])})
    assert "apify-reddit" not in calls.names                                     # free Reddit answered
    _run(db, profile, {"google_news": calls.make("news", _news()), "reddit": calls.make("reddit2", [])},
         {"reddit": calls.make("apify-reddit", [_reddit_post("apify")])})
    assert "apify-reddit" in calls.names                                         # free gave nothing: backup


def test_month_spend_reads_apify_then_counts_runs() -> None:
    usage = json.dumps({"data": {"current": {"monthlyUsageUsd": 2.345}}}).encode()
    env = {"APIFY_TOKEN": "apify_api_" + "x" * 30}
    assert apify.month_spend(env, 3, 0.04, call=lambda *a, **k: usage) == (2.345, "Apify's usage page")
    apify._spend.clear()

    def down(*a: Any, **k: Any) -> bytes:
        raise HttpError(500, "down")

    spent, where = apify.month_spend(env, 3, 0.04, call=down)
    assert round(spent, 2) == 0.12 and "3 runs" in where


def test_results_are_kept_for_the_day(setup, tmp_path: Path) -> None:  # noqa: F811
    db, profile = setup
    calls = Calls()
    collectors = {"google_news": calls.make("news", _news())}
    for _ in range(2):
        a1.run(db, None, {**profile, "research_mode": "default"}, {}, workflow_id=_wf(db), correlation_id=new_id(),
               collectors=collectors, apify_collectors={}, cache_dir=tmp_path / "cache")
    assert calls.names.count("news") == 1                                         # the second run used today's
    assert list((tmp_path / "cache").glob("research-*.json"))


def _wf(db: Database) -> str:
    from test_apify import _workflow
    return _workflow(db)


def test_instagram_hashtags_search_and_skip_cleanly() -> None:
    asked: list[str] = []

    def call(url: str, params: dict[str, str] | None = None, **kw: Any) -> bytes:
        asked.append(url.rsplit("/", 1)[-1])
        if url.endswith("ig_hashtag_search"):
            return json.dumps({"data": [{"id": "h" + params["q"]}]}).encode()
        return json.dumps({"data": [{"caption": "AI tools that save hours\nmore text", "permalink":
                                     "https://www.instagram.com/p/abc/", "timestamp": "2026-12-21T05:00:00+0000"}]}).encode()

    got = a1.fetch_instagram(ENV, ["aitools", "chatgpt"], call)
    assert [o.title for o in got] == ["AI tools that save hours"] * 2 and got[0].publisher == "#aitools"
    assert asked == ["ig_hashtag_search", "top_media", "ig_hashtag_search", "top_media"]
    assert a1.fetch_instagram({}, ["aitools"], call) == []                        # no keys: nothing, no error

    def refused(url: str, **kw: Any) -> bytes:
        raise HttpError(400, '{"error":{"message":"(#10) To use \'Instagram Public Content Access\'...","code":10}}')

    with pytest.raises(ClassifiedError) as err:
        a1.fetch_instagram(ENV, ["aitools"], refused)
    assert err.value.failure is FailureClass.PERMISSION and "Instagram Public Content Access" in str(err.value)


def test_instagram_refusal_never_stops_research(setup) -> None:  # noqa: F811
    db, profile = setup
    calls = Calls()
    refused = ClassifiedError(FailureClass.PERMISSION, a1.IG_HASHTAG_HELP)
    got = _run(db, profile, {"google_news": calls.make("news", _news()), "instagram": calls.make("ig", error=refused)}, {})
    assert got["collection_status"] != "FAILED" and "news" in calls.names


class Counting:
    provider, model = "fake", "fake-1"

    def __init__(self) -> None:
        self.calls = 0

    def generate_json(self, prompt: str, *, temperature: float = 0.4, schema: Any = None) -> tuple[Any, dict]:
        self.calls += 1
        return {"n": self.calls}, {"input": 1, "output": 1}


def test_the_same_check_is_not_asked_twice(tmp_path: Path) -> None:
    model = Counting()
    gateway = ModelGateway(Database(tmp_path / "m.sqlite3"), model)
    check = Prompt("test.check", "1", "a check", "Is {x} true?")
    first = gateway.run(check, x="the sky is blue", temperature=0)
    assert gateway.run(check, x="the sky is blue", temperature=0) == first and model.calls == 1
    gateway.run(check, x="water is wet", temperature=0)                          # a different question: asked
    assert model.calls == 2
    ideas = Prompt("test.ideas", "1", "ideas", "Ideas about {x}")
    gateway.run(ideas, x="AI", temperature=0.7)
    gateway.run(ideas, x="AI", temperature=0.7)                                  # ideas stay fresh
    assert model.calls == 4
