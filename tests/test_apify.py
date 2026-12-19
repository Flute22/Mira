"""Apify as a research source: backup in default mode, direct in apify mode, flagged, capped and never charged twice."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import World, _recent
from mira import apify
from mira.agents import agent1_trend_research as a1
from mira.budget import Budget
from mira.config import ConfigError, load_profile
from mira.db import Database
from mira.http import HttpError
from mira.orchestrator import OrchestratorError
from mira.retry import ClassifiedError, FailureClass
from mira.util import new_id

TOKEN = "apify_api_" + "x" * 30          # fake, only for tests


def _news() -> list[a1.Observation]:
    return [a1.Observation("google_news", "NEWS", "India launches free AI tools for farmers in Hindi",
                           "https://news-one.example.com/ai-farmers", "Farmers get free AI advice.", "News One",
                           _recent(3)),
            a1.Observation("arxiv", "RESEARCH", "Small language models that reason step by step",
                           "https://arxiv.org/abs/2612.00001", "A small model does school maths.", "arXiv",
                           _recent(8))]


def _reddit_post(via: str | None) -> a1.Observation:
    return a1.Observation("reddit", "SOCIAL", "Farmers in India try the new free AI advice tools",
                          "https://www.reddit.com/r/india/comments/abc123/farmers_ai/", "People share results.",
                          "r/india", _recent(2), via=via)


class Calls:
    def __init__(self) -> None:
        self.names: list[str] = []

    def make(self, name: str, result=None, error: Exception | None = None):
        def run() -> list[a1.Observation]:
            self.names.append(name)
            if error:
                raise error
            return list(result or [])
        return run


@pytest.fixture()
def setup(tmp_path: Path):
    db = Database(tmp_path / "a1.sqlite3")
    profile = load_profile(tmp_path / "none.json")
    return db, profile


def _run(db, profile, collectors, apify_fns, mode="default", limits=None):
    budget = Budget(db, limits or profile["daily_limits"])
    return a1.run(db, budget, {**profile, "research_mode": mode}, {}, workflow_id=_workflow(db),
                  correlation_id=new_id(), collectors=collectors, apify_collectors=apify_fns)


def _workflow(db: Database) -> str:
    from mira.db import insert
    from mira.util import now
    wf = new_id()
    with db.tx() as con:
        insert(con, "orchestrator_workflows", {"workflow_id": wf, "correlation_id": new_id(), "state": "DISCOVERING",
                                               "subject": "t", "options_json": "{}", "created_at": now(),
                                               "updated_at": now()})
    return wf


def _apify_sources(batch: dict) -> list[dict]:
    return [s for c in batch["candidate_records"] for s in c["source_records"] if "Apify" in s["source_name"]]


# ---------------------------------------------------------------- default mode: Apify only as backup

def test_default_mode_uses_free_sources_and_leaves_apify_alone(setup) -> None:
    db, profile = setup
    calls = Calls()
    free = {"google_news": calls.make("news", _news()[:1]), "arxiv": calls.make("arxiv", _news()[1:]),
            "reddit": calls.make("reddit", [_reddit_post(None)]), "youtube": calls.make("youtube", [])}
    backup = {"reddit": calls.make("apify-reddit", [_reddit_post("apify")])}
    batch = _run(db, profile, free, backup)
    assert "apify-reddit" not in calls.names and not _apify_sources(batch)


def test_default_mode_falls_back_to_apify_and_flags_it(setup) -> None:
    db, profile = setup
    calls = Calls()
    free = {"google_news": calls.make("news", _news()[:1]), "arxiv": calls.make("arxiv", _news()[1:]),
            "reddit": calls.make("reddit", error=ClassifiedError(FailureClass.PERMISSION, "HTTP 403"))}
    backup = {"reddit": calls.make("apify-reddit", [_reddit_post("apify")]),
              "youtube": calls.make("apify-youtube", [])}
    batch = _run(db, profile, free, backup)
    assert calls.names.count("apify-reddit") == 1
    assert "apify-youtube" in calls.names            # no YouTube key here, so the backup was tried
    found = _apify_sources(batch)
    assert found and found[0]["source_name"] == "reddit (via Apify)"
    assert found[0]["retrieval_status"] == "METADATA_ONLY_VIA_APIFY"
    cand = next(c for c in batch["candidate_records"] if c["source_records"] == [found[0]] or found[0] in
                c["source_records"])
    assert any(apify.FLAG in lim for lim in cand["limitations"])
    assert "apify" in cand["collection_provenance"]["providers"]
    assert any("used Apify as backup" in f for f in batch["partial_collection_flags"])
    row = db.one("SELECT flags_json FROM a1_source_observations WHERE provider = 'reddit'")
    assert apify.FLAG in json.loads(row["flags_json"])


# ---------------------------------------------------------------- apify mode: search with Apify

def test_apify_mode_searches_reddit_and_youtube_with_apify(setup) -> None:
    db, profile = setup
    calls = Calls()
    free = {"google_news": calls.make("news", _news()[:1]), "arxiv": calls.make("arxiv", _news()[1:]),
            "reddit": calls.make("reddit", [_reddit_post(None)]), "youtube": calls.make("youtube", [])}
    backup = {"reddit": calls.make("apify-reddit", [_reddit_post("apify")]),
              "youtube": calls.make("apify-youtube", [])}
    batch = _run(db, profile, free, backup, mode="apify")
    assert "reddit" not in calls.names and "youtube" not in calls.names
    assert {"apify-reddit", "apify-youtube", "news", "arxiv"} <= set(calls.names)
    assert _apify_sources(batch)
    providers = {r["provider"] for r in db.all("SELECT provider FROM a1_collector_attempts")}
    assert {"reddit (Apify)", "youtube (Apify)"} <= providers


def test_apify_mode_without_a_token_uses_free_sources(setup) -> None:
    db, profile = setup
    calls = Calls()
    free = {"google_news": calls.make("news", _news()[:1]), "arxiv": calls.make("arxiv", _news()[1:]),
            "reddit": calls.make("reddit", [_reddit_post(None)])}
    batch = _run(db, profile, free, {}, mode="apify")
    assert "reddit" in calls.names
    assert any("APIFY_TOKEN is not set" in f for f in batch["partial_collection_flags"])


def test_daily_apify_limit_is_respected(setup) -> None:
    db, profile = setup
    calls = Calls()
    free = {"google_news": calls.make("news", _news()[:1]), "arxiv": calls.make("arxiv", _news()[1:])}
    backup = {"reddit": calls.make("apify-reddit", [_reddit_post("apify")]),
              "youtube": calls.make("apify-youtube", [])}
    batch = _run(db, profile, free, backup, mode="apify", limits={**profile["daily_limits"], "apify": 1})
    assert len([n for n in calls.names if n.startswith("apify")]) == 1
    assert any("(Apify): skipped, daily limit reached" in f for f in batch["partial_collection_flags"])


def test_research_mode_is_picked_per_run(tmp_path: Path) -> None:
    w = World(tmp_path)
    wf = w.orch.discover("apify")
    assert w.orch._options(wf)["research_mode"] == "apify"
    with pytest.raises(OrchestratorError, match="default' or 'apify"):
        w.orch.discover("fast")


# ---------------------------------------------------------------- the Apify client

class FakeRequest:
    def __init__(self, answer=b"[]", error: Exception | None = None) -> None:
        self.answer, self.error, self.calls = answer, error, []

    def __call__(self, url, **kw):
        self.calls.append((url, kw))
        if self.error:
            raise self.error
        return self.answer


def test_run_actor_sends_token_in_header_with_caps(monkeypatch) -> None:
    fake = FakeRequest(json.dumps([{"title": f"t{i}"} for i in range(20)]).encode())
    monkeypatch.setattr(apify, "request", fake)
    rows = apify.run_actor({"APIFY_TOKEN": TOKEN}, apify.REDDIT_ACTOR, {"x": 1}, apify.ApifyLimits(5, 0.03))
    url, kw = fake.calls[0]
    assert url == "https://api.apify.com/v2/actors/apify~reddit-scraper/run-sync-get-dataset-items"
    assert TOKEN not in url and TOKEN not in json.dumps(kw["params"])
    assert kw["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert kw["params"]["maxItems"] == "5" and kw["params"]["maxTotalChargeUsd"] == "0.03"
    assert kw["retries"] == 1 and kw["method"] == "POST"
    assert len(rows) == 5


@pytest.mark.parametrize("status,failure", [(401, FailureClass.PERMISSION), (402, FailureClass.QUOTA_EXHAUSTED),
                                            (408, FailureClass.TRANSIENT)])
def test_run_actor_errors_are_classified_and_not_retried(monkeypatch, status, failure) -> None:
    fake = FakeRequest(error=HttpError(status, "no"))
    monkeypatch.setattr(apify, "request", fake)
    with pytest.raises(ClassifiedError) as exc:
        apify.run_actor({"APIFY_TOKEN": TOKEN}, apify.YOUTUBE_ACTOR, {}, apify.ApifyLimits())
    assert exc.value.failure is failure and len(fake.calls) == 1


def test_run_actor_needs_a_valid_token_and_actor(monkeypatch) -> None:
    monkeypatch.setattr(apify, "request", FakeRequest())
    with pytest.raises(ClassifiedError, match="APIFY_TOKEN is not set"):
        apify.run_actor({}, apify.REDDIT_ACTOR, {}, apify.ApifyLimits())
    with pytest.raises(ClassifiedError, match="does not look like"):
        apify.run_actor({"APIFY_TOKEN": "bad token!"}, apify.REDDIT_ACTOR, {}, apify.ApifyLimits())
    with pytest.raises(ClassifiedError, match="Bad Apify Actor"):
        apify.run_actor({"APIFY_TOKEN": TOKEN}, "../../evil", {}, apify.ApifyLimits())


def test_apify_items_become_flagged_observations(monkeypatch) -> None:
    reddit = [{"title": "AI tools for farmers", "url": "https://www.reddit.com/r/india/comments/a1/x/",
               "body": "text", "communityName": "india", "createdAt": "2026-12-19T01:00:00.000Z"},
              {"title": "adult", "url": "https://www.reddit.com/r/x/comments/a2/y/", "isNsfw": True},
              {"reasonCode": "empty", "reasonDescription": "nothing"}]
    monkeypatch.setattr(apify, "request", FakeRequest(json.dumps(reddit).encode()))
    got = a1.apify_reddit({"APIFY_TOKEN": TOKEN}, "AI", apify.ApifyLimits())
    assert len(got) == 1 and got[0].via == "apify" and got[0].publisher == "r/india"
    videos = [{"title": "New AI model explained", "url": "https://www.youtube.com/watch?v=abc",
               "channelName": "Tech", "date": "2026-12-19T02:00:00.000Z"},
              {"title": "not youtube", "url": "https://evil.example.com/v"}]
    monkeypatch.setattr(apify, "request", FakeRequest(json.dumps(videos).encode()))
    got = a1.apify_youtube({"APIFY_TOKEN": TOKEN}, "AI", apify.ApifyLimits())
    assert len(got) == 1 and got[0].source_type == "VIDEO" and got[0].via == "apify"


def test_free_reddit_feed_is_parsed(monkeypatch) -> None:
    feed = b"""<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom">
    <entry><title>India gets a new AI mission</title><link href="https://www.reddit.com/r/india/comments/z1/ai/"/>
    <category term="india" label="r/india"/><updated>2026-12-19T03:00:00+00:00</updated>
    <content type="html">&lt;p&gt;Big news&lt;/p&gt;</content></entry>
    <entry><title>Not https</title><link href="http://example.com/x"/></entry></feed>"""
    monkeypatch.setattr(a1, "request", lambda url, **kw: feed)
    got = a1.fetch_reddit("AI")
    assert len(got) == 1 and got[0].publisher == "r/india" and got[0].summary == "Big news" and got[0].via is None


# ---------------------------------------------------------------- settings keep it inside the free credit

def test_apify_settings_stay_inside_the_free_credit(tmp_path: Path) -> None:
    f = tmp_path / "mira.settings.json"
    for bad, msg in (({"research_mode": "turbo"}, "research_mode"),
                     ({"apify": {"max_items": 0, "max_usd_per_run": 0.04}}, "max_items"),
                     ({"apify": {"max_items": 8, "max_usd_per_run": 1}}, "max_usd_per_run"),
                     ({"daily_limits": {"apify": 10}}, "free credit")):
        f.write_text(json.dumps(bad))
        with pytest.raises(ConfigError, match=msg):
            load_profile(f)
    f.write_text(json.dumps({"research_mode": "APIFY"}))
    assert load_profile(f)["research_mode"] == "apify"
    p = load_profile(tmp_path / "none.json")
    assert p["daily_limits"]["apify"] * p["apify"]["max_usd_per_run"] * 31 <= 4.5
