"""Substack newsletters as a read-only topic source: public feeds only, and a bad feed never blocks anything."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from mira import config
from mira.agents import agent1_trend_research as a1


def feed(*posts: tuple[str, int]) -> bytes:
    """posts: (title, days ago)."""
    items = "".join(
        f"<item><title>{t}</title><link>https://x.substack.com/p/{i}</link><description>About AI {t}</description>"
        f"<pubDate>{(a1.utc_now() - timedelta(days=d)).strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate></item>"
        for i, (t, d) in enumerate(posts))
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>X</title>{items}</channel></rss>'.encode()


def test_reads_new_posts_and_skips_bad_feeds(monkeypatch: Any) -> None:
    monkeypatch.setattr(a1.time, "sleep", lambda s: None)
    asked: list[str] = []

    def call(url: str, **kw: Any) -> bytes:
        asked.append(url)
        if "broken" in url:
            raise OSError("feed is down")
        if "junk" in url:
            return b"<html>not a feed"
        return feed(("Fresh AI idea", 2), ("Old one", 30))

    got = a1.fetch_substack(["broken", "junk", "good"], call)
    assert asked == ["https://broken.substack.com/feed", "https://junk.substack.com/feed", "https://good.substack.com/feed"]
    assert [o.title for o in got] == ["Fresh AI idea"]                      # a week counts as new; a month doesn't
    assert got[0].provider == "substack" and got[0].publisher == "good.substack.com"

    def down(url: str, **kw: Any) -> bytes:
        raise OSError("no internet")

    assert a1.fetch_substack(["a", "b"], down) == []                         # every feed failing: still no error
    assert a1.fetch_substack([], down) == []


def test_substack_runs_alongside_other_sources() -> None:
    profile = config.load_profile(Path("does-not-exist.json"))
    profile["substack"] = ["good"]
    assert "substack" in a1.collectors_for(profile, {}) and "reddit" in a1.collectors_for(profile, {})
    assert "substack" in [s.key for s in a1.REGISTRY]


def test_the_newsletter_list_is_saved_and_checked(tmp_path: Path) -> None:
    path = tmp_path / "mira.settings.json"
    path.write_text(json.dumps({"sources": ["google_news"]}), encoding="utf-8")
    saved = config.save_search_settings(path, {"substack": ["OneUsefulThing", "https://lenny.substack.com/feed",
                                                            "lenny.substack.com"], "sources": ["google_news", "substack"]})
    assert saved["substack"] == ["oneusefulthing", "lenny"] and "substack" in saved["sources"]
    assert config.load_profile(path)["substack"] == ["oneusefulthing", "lenny"]
    config.save_search_settings(path, {"substack": ["lenny"]})              # remove one
    assert config.load_profile(path)["substack"] == ["lenny"]
    for bad in (["evil.com/feed"], ["../x"], ["a b"]):
        with pytest.raises(config.ConfigError):
            config.save_search_settings(path, {"substack": bad})
    assert config.load_profile(path)["substack"] == ["lenny"]                # a bad entry changes nothing
