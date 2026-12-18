"""Agent 1: Trend Research.

Collects fresh candidate items from free, permitted sources (Google News RSS,
arXiv, YouTube Data API) and drops items already seen. Output: TrendCandidateBatch.
"""

from __future__ import annotations

import html
import logging
import re
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from typing import Any

from ..config import Settings
from ..http import HttpError, get_json, request
from ..store import Store

log = logging.getLogger(__name__)

ATOM = "{http://www.w3.org/2005/Atom}"


@dataclass
class Item:
    title: str
    url: str
    source: str
    summary: str = ""


def _clean(text: str, limit: int = 300) -> str:
    text = re.sub(r"<[^>]+>", " ", html.unescape(text or ""))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def fetch_google_news(query: str, region: str, language: str, limit: int = 20) -> list[Item]:
    params = {
        "q": f"{query} when:2d",
        "hl": f"{language}-{region}",
        "gl": region,
        "ceid": f"{region}:{language}",
    }
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(params)
    root = ET.fromstring(request(url))
    items = []
    for node in root.iter("item"):
        title = _clean(node.findtext("title", ""))
        link = (node.findtext("link") or "").strip()
        if title and link.startswith("https://"):
            items.append(Item(title, link, "Google News", _clean(node.findtext("description", ""))))
        if len(items) >= limit:
            break
    return items


def fetch_arxiv(category: str = "cs.AI", limit: int = 15) -> list[Item]:
    params = {
        "search_query": f"cat:{category}",
        "sortBy": "submittedDate",
        "sortOrder": "descending",
        "max_results": str(limit),
    }
    root = ET.fromstring(request("https://export.arxiv.org/api/query", params=params))
    items = []
    for entry in root.iter(f"{ATOM}entry"):
        title = _clean(entry.findtext(f"{ATOM}title", ""))
        link = (entry.findtext(f"{ATOM}id") or "").strip().replace("http://", "https://", 1)
        if title and link:
            items.append(Item(title, link, "arXiv", _clean(entry.findtext(f"{ATOM}summary", ""))))
    return items


def fetch_youtube_popular(api_key: str, region: str, limit: int = 15) -> list[Item]:
    # videos.list with chart=mostPopular costs 1 quota unit. Category 28 = Science & Technology.
    data = get_json(
        "https://www.googleapis.com/youtube/v3/videos",
        params={
            "part": "snippet",
            "chart": "mostPopular",
            "regionCode": region,
            "videoCategoryId": "28",
            "maxResults": str(limit),
        },
        headers={"X-Goog-Api-Key": api_key},
    )
    return [
        Item(
            _clean(v["snippet"]["title"]),
            f"https://www.youtube.com/watch?v={v['id']}",
            "YouTube",
            _clean(v["snippet"].get("description", "")),
        )
        for v in data.get("items", [])
    ]


def collect(settings: Settings) -> list[Item]:
    sources = [
        ("Google News", lambda: fetch_google_news(settings.niche, settings.region, settings.language)),
        ("arXiv", fetch_arxiv),
    ]
    if settings.youtube_api_key:
        key = settings.youtube_api_key
        sources.append(("YouTube", lambda: fetch_youtube_popular(key, settings.region)))

    items: list[Item] = []
    for name, fn in sources:
        try:
            got = fn()
            log.info("%s: %d items", name, len(got))
            items.extend(got)
        except (HttpError, ET.ParseError, KeyError) as exc:
            # One failing source must not stop the run.
            log.warning("%s failed: %s", name, exc)
    return items



def run(settings: Settings, store: Store) -> list[Item]:
    """Return only items Mira has not seen before."""
    items = collect(settings)
    fresh = store.filter_unseen([it.url for it in items])
    return [it for it in items if it.url in fresh]
