"""Agent 1: Trend Research (blueprint doc 03).

Modules: controller, source registry, collectors, normaliser, language
processor, topic extraction, duplicate detection, trend signal engine, India
relevance engine, storage/output. No LLM: everything here is deterministic.

Output: a TrendCandidateBatch (validated against the blueprint schema).
The trend score measures attention, not truth (decision A-007).
"""

from __future__ import annotations

import html
import json
import logging
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable

from .. import apify, contracts
from ..budget import Budget, BudgetExceeded, ProviderPaused
from ..db import Database, insert, transition
from ..http import get_json, request
from ..retry import ClassifiedError, FailureClass, classify
from ..safety import detect_language, india_mentions, injection_flags
from ..util import checksum, iso, new_id, now, utc_now

log = logging.getLogger(__name__)
ATOM = "{http://www.w3.org/2005/Atom}"
COLLECTOR_VERSION = "a1-collectors-0.3"
RESEARCH_MODES = ("default", "apify")
APIFY_TARGETS = ("reddit", "youtube")      # sources Apify can stand in for
ACTOR = "agent1"
TREND_WINDOW_HOURS = 48
MAX_AGE_HOURS = 72          # older feed items are not news any more

# Trend score weights (blueprint: coverage growth 25, recency 20, spread 15, persistence 15,
# public interest 10, official/primary 10, India 5). Missing data counts as neutral (half).
WEIGHTS = {"coverage_growth": 25, "recency": 20, "cross_source_spread": 15, "persistence": 15,
           "public_interest": 10, "official_primary": 10, "india": 5}

TRACKING_PARAMS = re.compile(r"^(utm_.*|fbclid|gclid|mc_cid|mc_eid|ref|ref_src|igshid|si|oc|cmpid)$", re.I)
STOPWORDS = set("""a an and are as at be by for from has have how in into is it its new news of on or our says
that the their this to was what when where which who why will with you your after over amid just more than
about can could may might not now first also says said report reports latest""".split())
CATEGORIES = {
    "ai": r"\b(ai|artificial intelligence|llm|gpt|gemini|chatbot|machine learning|neural|openai|anthropic|deepmind|model)\b",
    "space": r"\b(isro|nasa|space|rocket|satellite|moon|mars|orbit|launch)\b",
    "science": r"\b(scientists?|study|research|physics|biology|chemistry|climate|genome|quantum)\b",
    "technology": r"\b(chip|semiconductor|smartphone|software|startup|robot\w*|5g|internet|cyber\w*|app)\b",
    "policy": r"\b(policy|law|regulat\w*|government|ministry|bill|rules)\b",
}


@dataclass
class Observation:
    provider: str
    source_type: str          # NEWS, RESEARCH, OFFICIAL, VIDEO, SCHOLARLY
    title: str
    url: str
    summary: str = ""
    publisher: str | None = None
    published_at: str | None = None
    observation_id: str = field(default_factory=new_id)
    canonical_url: str = ""
    language: str = "und"
    flags: list[str] = field(default_factory=list)
    seen_before: bool = False
    via: str | None = None    # "apify" when Apify fetched it (shown to you as a flag)


class _Cache:
    """Today's results per source (India date), in data/cache/research-YYYY-MM-DD.json. No folder: no cache."""

    def __init__(self, folder: Path | None):
        ist = utc_now() + timedelta(hours=5, minutes=30)
        self.path = folder / f"research-{ist.date().isoformat()}.json" if folder else None
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8")) if self.path and self.path.is_file() else {}
        except (OSError, json.JSONDecodeError):
            self.data = {}

    def get(self, label: str, hours: float) -> list[Observation] | None:
        kept = self.data.get(label)
        if not kept or utc_now() - datetime.fromisoformat(kept["at"]) > timedelta(hours=hours):
            return None
        fields = {"provider", "source_type", "title", "url", "summary", "publisher", "published_at", "via"}
        return [Observation(**{k: v for k, v in o.items() if k in fields}) for o in kept["items"]]   # fresh ids

    def put(self, label: str, got: list[Observation]) -> None:
        if not self.path:
            return
        self.data[label] = {"at": utc_now().isoformat(), "items": [
            {k: getattr(o, k) for k in ("provider", "source_type", "title", "url", "summary", "publisher",
                                        "published_at", "via")} for o in got]}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            for old in self.path.parent.glob("research-*.json"):        # only today's file is kept
                if old != self.path:
                    old.unlink(missing_ok=True)
            self.path.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            log.warning("Couldn't save today's research results: %s", exc)


@dataclass(frozen=True)
class SourceSpec:
    key: str
    name: str
    source_type: str
    required: bool
    needs_key: str | None = None


REGISTRY: list[SourceSpec] = [
    SourceSpec("google_news", "Google News RSS", "NEWS", True),
    SourceSpec("official_blogs", "AI company blogs (RSS)", "OFFICIAL", False),
    SourceSpec("india_tech", "Indian tech news (RSS)", "NEWS", False),
    SourceSpec("hackernews", "Hacker News search API", "NEWS", False),
    SourceSpec("producthunt", "Product Hunt AI feed", "NEWS", False),
    SourceSpec("arxiv", "arXiv API", "RESEARCH", False),
    SourceSpec("gdelt", "GDELT DOC 2.0", "NEWS", False),
    SourceSpec("youtube", "YouTube Data API", "VIDEO", False, needs_key="YOUTUBE_API_KEY"),
    SourceSpec("reddit", "Reddit search (public RSS)", "SOCIAL", False),
    SourceSpec("substack", "Substack newsletters (public RSS)", "NEWS", False),
    SourceSpec("instagram", "Instagram hashtags (Graph API)", "SOCIAL", False, needs_key="IG_ACCESS_TOKEN"),
]
IG_HASHTAG_HELP = ("Instagram hashtag search needs the \"Instagram Public Content Access\" feature on your Meta app "
                   "(Meta App Dashboard > App Review > Permissions and Features) and the instagram_basic permission "
                   "on IG_ACCESS_TOKEN. Mira skips Instagram until then; nothing else is affected.")
# Reddit's public feed often refuses Mira's requests, so your settings file leaves it off; Apify can stand in.


# ---------------------------------------------------------------- normaliser -------------

def clean_text(text: str | None, limit: int = 400) -> str:
    text = re.sub(r"<[^>]+>", " ", html.unescape(text or ""))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def canonical_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url.strip())
    host = (parts.hostname or "").lower().removeprefix("www.")
    query = urllib.parse.urlencode(sorted((k, v) for k, v in urllib.parse.parse_qsl(parts.query)
                                          if not TRACKING_PARAMS.match(k)))
    path = re.sub(r"/+$", "", parts.path) or "/"
    return urllib.parse.urlunsplit(("https", host, path, query, ""))


def to_utc(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()
    try:
        if re.fullmatch(r"\d{8}T\d{6}Z", value):                     # GDELT seendate
            dt = datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        elif re.fullmatch(r"\d{4}-\d\d-\d\d", value):
            dt = datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
        elif re.match(r"\d{4}-", value):                              # ISO; "Tue, ..." is not
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        else:
            dt = parsedate_to_datetime(value)                        # RSS pubDate
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return iso(dt)


def publisher_domain(url: str) -> str:
    host = (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")
    labels = host.split(".")
    if len(labels) >= 3 and labels[-2] in ("co", "com", "gov", "nic", "ac", "org", "net", "edu"):
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


# ---------------------------------------------------------------- collectors -------------

def fetch_google_news(query: str, region: str, language: str, limit: int = 30) -> list[Observation]:
    params = {"q": f"{query} when:2d", "hl": f"{language}-{region}", "gl": region, "ceid": f"{region}:{language}"}
    root = ET.fromstring(request("https://news.google.com/rss/search", params=params))
    out = []
    for node in root.iter("item"):
        link = (node.findtext("link") or "").strip()
        title = clean_text(node.findtext("title"))
        if not (title and link.startswith("https://")):
            continue
        source = node.find("source")
        out.append(Observation("google_news", "NEWS", title, link, clean_text(node.findtext("description")),
                               (source.text or "").strip() if source is not None else None,
                               to_utc(node.findtext("pubDate"))))
        if len(out) >= limit:
            break
    return out


def fetch_arxiv(categories: tuple[str, ...] = ("cs.AI", "cs.CL", "cs.LG"), limit: int = 30) -> list[Observation]:
    params = {"search_query": " OR ".join(f"cat:{c}" for c in categories), "sortBy": "submittedDate", "sortOrder": "descending",
              "max_results": str(limit)}
    root = ET.fromstring(request("https://export.arxiv.org/api/query", params=params))
    out = []
    for e in root.iter(f"{ATOM}entry"):
        link = (e.findtext(f"{ATOM}id") or "").strip().replace("http://", "https://", 1)
        title = clean_text(e.findtext(f"{ATOM}title"))
        if title and link.startswith("https://"):
            out.append(Observation("arxiv", "RESEARCH", title, link, clean_text(e.findtext(f"{ATOM}summary")),
                                   "arXiv", to_utc(e.findtext(f"{ATOM}published"))))
    return out


GDELT_WAIT = 6.0        # GDELT allows one request every 5 seconds


def fetch_gdelt(query: str, limit: int = 50) -> list[Observation]:
    def ask() -> Any:
        return get_json("https://api.gdeltproject.org/api/v2/doc/doc", retries=1,
                        params={"query": query, "mode": "artlist", "format": "json", "maxrecords": str(limit),
                                "timespan": f"{TREND_WINDOW_HOURS}h", "sort": "DateDesc"})

    try:
        data = ask()
    except ClassifiedError as exc:
        if exc.failure is not FailureClass.RATE_LIMITED:
            raise
        time.sleep(GDELT_WAIT)
        data = ask()
    out = []
    for a in data.get("articles", []) if isinstance(data, dict) else []:
        url, title = str(a.get("url", "")), clean_text(a.get("title"))
        if title and url.startswith("https://"):
            out.append(Observation("gdelt", "NEWS", title, url, "", a.get("domain") or a.get("sourcename"),
                                   to_utc(a.get("seendate"))))
    return out


def fetch_openalex(query: str, limit: int = 20) -> list[Observation]:
    since = (utc_now() - timedelta(days=7)).date().isoformat()
    data = get_json("https://api.openalex.org/works",
                    params={"search": query, "filter": f"from_publication_date:{since}",
                            "sort": "publication_date:desc", "per_page": str(limit)})
    out = []
    for w in data.get("results", []) if isinstance(data, dict) else []:
        url = w.get("doi") or w.get("id") or ""
        title = clean_text(w.get("display_name") or w.get("title"))
        src = ((w.get("primary_location") or {}).get("source") or {}).get("display_name")
        if title and str(url).startswith("https://"):
            out.append(Observation("openalex", "SCHOLARLY", title, url, "", src, to_utc(w.get("publication_date"))))
    return out


def _fresh(published: str | None, max_hours: int = MAX_AGE_HOURS) -> bool:
    """Dated within the last few days, and not more than a day ahead (a wrong date)."""
    if not published:
        return False
    age = utc_now() - datetime.fromisoformat(published.replace("Z", "+00:00"))
    return timedelta(hours=-24) <= age <= timedelta(hours=max_hours)


def parse_feed(data: bytes, provider: str, source_type: str, publisher: str, limit: int = 10,
               max_hours: int = MAX_AGE_HOURS) -> list[Observation]:
    """Newest fresh items of an RSS or Atom feed."""
    root = ET.fromstring(data.lstrip())
    out = []
    for node in [*root.iter("item"), *root.iter(f"{ATOM}entry")]:
        atom = node.tag.startswith(ATOM)
        ns = ATOM if atom else ""
        title = clean_text(node.findtext(f"{ns}title"))
        if atom:
            links = node.findall(f"{ATOM}link")
            link = next((x.get("href", "") for x in links if x.get("rel", "alternate") == "alternate"), "")
            summary = node.findtext(f"{ATOM}summary") or node.findtext(f"{ATOM}content")
            date = node.findtext(f"{ATOM}published") or node.findtext(f"{ATOM}updated")
        else:
            link = node.findtext("link") or ""
            summary, date = node.findtext("description"), node.findtext("pubDate")
        link, published = link.strip().replace("http://", "https://", 1), to_utc(date)
        if title and link.startswith("https://") and _fresh(published, max_hours):
            out.append(Observation(provider, source_type, title, link, clean_text(summary), publisher, published))
    out.sort(key=lambda o: o.published_at or "", reverse=True)
    return out[:limit]


def _each(provider: str, inputs: list[str], one: Callable[[str], list[Observation]]) -> list[Observation]:
    """Run several requests for one source, a second apart. One failing is logged; all failing is an error."""
    out: list[Observation] = []
    errors: list[Exception] = []
    for i, item in enumerate(inputs):
        if i:
            time.sleep(1.0)
        try:
            out.extend(one(item))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
            log.warning("%s: %s failed: %s", provider, item[:80], str(exc)[:200])
    if errors and len(errors) == len(inputs):
        raise errors[0]
    return out


def fetch_feeds(provider: str, source_type: str, urls: list[str]) -> list[Observation]:
    return _each(provider, urls, lambda url: parse_feed(request(url), provider, source_type, publisher_domain(url)))


SUBSTACK_MAX_HOURS = 7 * 24      # newsletters come out weekly, so a week counts as new


def fetch_substack(names: list[str], call: Callable[..., bytes] = request) -> list[Observation]:
    """New posts from each newsletter's public feed (name.substack.com/feed): read only, no login.
    A bad or missing feed is skipped and logged; it never stops the others or the search."""
    out: list[Observation] = []
    for i, name in enumerate(names):
        if i:
            time.sleep(1.0)
        url = f"https://{name}.substack.com/feed"
        try:
            out.extend(parse_feed(call(url, retries=1), "substack", "NEWS", f"{name}.substack.com", limit=5,
                                  max_hours=SUBSTACK_MAX_HOURS))
        except Exception as exc:  # noqa: BLE001 - a bad feed never blocks anything
            log.warning("substack: %s failed: %s", name, str(exc)[:200])
    return out


def fetch_instagram(env: dict[str, Any], hashtags: list[str], call: Callable[..., bytes] = request,
                    per_tag: int = 10) -> list[Observation]:
    """Top posts for each hashtag through the official Graph API (ig_hashtag_search, then top_media).
    Free; Meta allows 30 different hashtags a week, so the list is capped at 30. Needs the Instagram Public
    Content Access feature: without it this raises one clear PERMISSION error and the source is skipped."""
    ig, token = (env.get("IG_USER_ID") or "").strip(), (env.get("IG_ACCESS_TOKEN") or "").strip()
    if not (ig and token and hashtags):
        return []
    base = f"https://graph.facebook.com/{env.get('IG_GRAPH_VERSION') or 'v26.0'}"
    auth = {"Authorization": f"Bearer {token}"}

    def get(path: str, params: dict[str, str]) -> dict[str, Any]:
        try:
            return json.loads(call(f"{base}/{path}", params=params, headers=auth, retries=1) or b"{}")
        except ClassifiedError as exc:
            text = str(exc)
            if any(k in text for k in ('"code":10', '"code":200', '"code":190', "permission", "Permission",
                                        "Public Content", "(#10)", "(#200)")):
                raise ClassifiedError(FailureClass.PERMISSION, IG_HASHTAG_HELP) from exc
            raise

    out: list[Observation] = []
    for tag in hashtags[:30]:
        found = get("ig_hashtag_search", {"user_id": ig, "q": tag}).get("data") or []
        if not found:
            continue
        media = get(f"{found[0]['id']}/top_media", {"user_id": ig, "limit": str(per_tag),
                    "fields": "id,caption,permalink,timestamp,like_count,comments_count"}).get("data") or []
        for m in media:
            raw = str(m.get("caption") or "")
            caption, title = clean_text(raw, 600), clean_text(raw.strip().split("\n")[0], 140)
            link = str(m.get("permalink") or "")
            if title and link.startswith("https://"):
                out.append(Observation("instagram", "SOCIAL", title, link, caption, f"#{tag}",
                                       to_utc(m.get("timestamp"))))
    return out


def fetch_hackernews(queries: list[str], limit: int = 25) -> list[Observation]:
    since = int((utc_now() - timedelta(hours=MAX_AGE_HOURS)).timestamp())

    def one(query: str) -> list[Observation]:
        data = get_json("https://hn.algolia.com/api/v1/search",
                        params={"query": query, "tags": "story", "hitsPerPage": str(limit),
                                "numericFilters": f"points>30,created_at_i>{since}"})
        out = []
        for hit in data.get("hits", []) if isinstance(data, dict) else []:
            title = clean_text(hit.get("title"))
            url = str(hit.get("url") or f"https://news.ycombinator.com/item?id={hit.get('objectID')}")
            url = url.replace("http://", "https://", 1)
            if title and url.startswith("https://"):
                out.append(Observation("hackernews", "NEWS", title, url, clean_text(hit.get("story_text")),
                                       publisher_domain(url), to_utc(hit.get("created_at"))))
        return out

    return _each("hackernews", queries, one)


def fetch_youtube(api_key: str, region: str, limit: int = 20) -> list[Observation]:
    # videos.list chart=mostPopular costs 1 quota unit. Category 28 = Science & Technology.
    data = get_json("https://www.googleapis.com/youtube/v3/videos",
                    params={"part": "snippet", "chart": "mostPopular", "regionCode": region,
                            "videoCategoryId": "28", "maxResults": str(limit)},
                    headers={"X-Goog-Api-Key": api_key})
    return [Observation("youtube", "VIDEO", clean_text(v["snippet"]["title"]),
                        f"https://www.youtube.com/watch?v={v['id']}",
                        clean_text(v["snippet"].get("description")), v["snippet"].get("channelTitle"),
                        to_utc(v["snippet"].get("publishedAt")))
            for v in data.get("items", [])]


def fetch_reddit(query: str, limit: int = 25) -> list[Observation]:
    """Newest Reddit posts for the query from Reddit's public search feed (no key, free)."""
    root = ET.fromstring(request("https://www.reddit.com/search.rss",
                                 params={"q": query, "sort": "new", "t": "day", "limit": str(limit)}))
    out = []
    for e in root.iter(f"{ATOM}entry"):
        link_node = e.find(f"{ATOM}link")
        link = (link_node.get("href") if link_node is not None else "") or ""
        title = clean_text(e.findtext(f"{ATOM}title"))
        cat = e.find(f"{ATOM}category")
        sub = (cat.get("label") or cat.get("term")) if cat is not None else None
        if title and link.startswith("https://"):
            out.append(Observation("reddit", "SOCIAL", title, link, clean_text(e.findtext(f"{ATOM}content")),
                                   sub, to_utc(e.findtext(f"{ATOM}updated"))))
        if len(out) >= limit:
            break
    return out


def apify_reddit(env: dict[str, Any], query: str, limits: apify.ApifyLimits) -> list[Observation]:
    out = []
    for p in apify.run_actor(env, apify.REDDIT_ACTOR, apify.reddit_input(query, limits), limits):
        url, title = str(p.get("url") or ""), clean_text(p.get("title"))
        if p.get("reasonCode") or p.get("isNsfw") or not (title and url.startswith("https://")):
            continue
        sub = p.get("communityName")
        out.append(Observation("reddit", "SOCIAL", title, url, clean_text(p.get("body")),
                               f"r/{sub}" if sub else None, to_utc(p.get("createdAt")), via="apify"))
    return out


def apify_youtube(env: dict[str, Any], query: str, limits: apify.ApifyLimits) -> list[Observation]:
    out = []
    for v in apify.run_actor(env, apify.YOUTUBE_ACTOR, apify.youtube_input(query, limits), limits):
        url, title = str(v.get("url") or ""), clean_text(v.get("title"))
        if not (title and url.startswith("https://www.youtube.com/")):
            continue
        out.append(Observation("youtube", "VIDEO", title, url, clean_text(v.get("text")), v.get("channelName"),
                               to_utc(v.get("date")), via="apify"))
    return out


def apify_limits(profile: dict[str, Any]) -> apify.ApifyLimits:
    cfg = profile.get("apify") or {}
    return apify.ApifyLimits(int(cfg.get("max_items", 8)), float(cfg.get("max_usd_per_run", 0.04)))


def apify_collectors_for(profile: dict[str, Any], env: dict[str, str | None]) \
        -> dict[str, Callable[[], list[Observation]]]:
    """Apify stand-ins for Reddit and YouTube; empty when APIFY_TOKEN is not set."""
    if not env.get("APIFY_TOKEN"):
        return {}
    query, limits, safe_env = "artificial intelligence", apify_limits(profile), {"APIFY_TOKEN": env["APIFY_TOKEN"]}
    return {"reddit": lambda: apify_reddit(safe_env, query, limits),
            "youtube": lambda: apify_youtube(safe_env, query, limits)}


def collectors_for(profile: dict[str, Any], env: dict[str, str | None]) -> dict[str, Callable[[], list[Observation]]]:
    region, lang, feeds = profile["region"], profile["language"], profile["feeds"]
    funcs: dict[str, Callable[[], list[Observation]]] = {
        "google_news": lambda: _each("google_news", profile["search_queries"],
                                     lambda q: fetch_google_news(q, region, lang, limit=20)),
        "official_blogs": lambda: fetch_feeds("official_blogs", "OFFICIAL", feeds.get("official_blogs", [])),
        "india_tech": lambda: fetch_feeds("india_tech", "NEWS", feeds.get("india_tech", [])),
        "producthunt": lambda: fetch_feeds("producthunt", "NEWS", feeds.get("producthunt", [])),
        "hackernews": lambda: fetch_hackernews(profile["hackernews_queries"]),
        "arxiv": lambda: fetch_arxiv(),
        "gdelt": lambda: fetch_gdelt(profile["gdelt_query"]),
        "reddit": lambda: fetch_reddit("artificial intelligence"),
        "substack": lambda: fetch_substack(list(profile.get("substack") or [])),
    }
    safe = {k: env.get(k) for k in ("IG_USER_ID", "IG_ACCESS_TOKEN", "IG_GRAPH_VERSION")}
    funcs["instagram"] = lambda: fetch_instagram(safe, list(profile.get("instagram_hashtags") or []))   # [] without keys
    if env.get("YOUTUBE_API_KEY"):
        key = env["YOUTUBE_API_KEY"]
        funcs["youtube"] = lambda: fetch_youtube(key, region)
    return funcs


def is_about_ai(ob: Observation, terms: list[str]) -> bool:
    """The AI companies' own posts count as AI. Anything else must say so: once in the headline, or twice below."""
    if ob.source_type == "OFFICIAL":
        return True
    words = "|".join(re.escape(t.strip()) for t in sorted(terms, key=len, reverse=True))
    pattern = re.compile(rf"(?<![A-Za-z0-9])(?:{words})(?![A-Za-z0-9])", re.I)
    return bool(pattern.search(ob.title)) or len(pattern.findall(ob.summary)) >= 2


# ---------------------------------------------------------------- analysis -------------

def tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[\w']+", text.lower()) if len(w) > 2 and w not in STOPWORDS}


def similarity(a: str, b: str) -> float:
    ta, tb = tokens(a), tokens(b)
    return len(ta & tb) / len(ta | tb) if ta and tb else 0.0


def categorise(text: str) -> tuple[str, list[str]]:
    hits = [c for c, pat in CATEGORIES.items() if re.search(pat, text, re.I)]
    return (hits[0] if hits else "technology"), hits


def cluster(observations: list[Observation], threshold: float = 0.5) -> list[list[Observation]]:
    clusters: list[list[Observation]] = []
    for ob in observations:
        best, score = None, 0.0
        for c in clusters:
            s = max(similarity(ob.title, o.title) for o in c)
            if s > score:
                best, score = c, s
        if best is not None and score >= threshold:
            best.append(ob)
        else:
            clusters.append([ob])
    return clusters


def independent_groups(obs: list[Observation]) -> list[list[Observation]]:
    """One group per publisher; near-identical headlines from different outlets (syndication) count once."""
    groups: list[list[Observation]] = []
    for ob in obs:
        dom = publisher_domain(ob.url) if ob.provider != "google_news" else (ob.publisher or publisher_domain(ob.url))
        for g in groups:
            g_dom = g[0].publisher if g[0].provider == "google_news" else publisher_domain(g[0].url)
            if dom == g_dom or similarity(ob.title, g[0].title) >= 0.85:
                g.append(ob)
                break
        else:
            groups.append([ob])
    return groups


def india_relevance(obs: list[Observation], region: str) -> tuple[str, str]:
    title_hits = sorted({m for o in obs for m in india_mentions(o.title)})
    body_hits = sorted({m for o in obs for m in india_mentions(o.summary)})
    if title_hits:
        return "HIGH", f"Headline mentions {', '.join(title_hits[:3])}."
    if body_hits:
        return "MODERATE", f"Summary mentions {', '.join(body_hits[:3])}."
    if not any(o.summary or o.title for o in obs):
        return "UNKNOWN", "No text to check."
    if region == "IN" and any(o.provider == "google_news" for o in obs):
        return "LOW", "Found in the India news feed, but India is not mentioned."
    return "NONE", "No India link found in the sources. Not forced."


def trend_signals(obs: list[Observation], groups: int, india: str, ref: datetime) -> tuple[float, str, list[dict]]:
    dates = [datetime.fromisoformat(o.published_at.replace("Z", "+00:00")) for o in obs if o.published_at]
    neutral = 0.5
    signals: dict[str, tuple[float | None, Any, str]] = {}
    if dates:
        last24 = sum(1 for d in dates if ref - d <= timedelta(hours=24))
        prev24 = sum(1 for d in dates if timedelta(hours=24) < ref - d <= timedelta(hours=48))
        growth = (last24 + 1) / (prev24 + 1)
        signals["coverage_growth"] = (min(growth / 3, 1.0), round(growth, 2),
                                      f"{last24} items in the last 24h vs {prev24} the day before")
        age_h = max((ref - max(dates)).total_seconds() / 3600, 0)
        signals["recency"] = (max(0.0, 1 - age_h / 72), round(age_h, 1), f"newest item is {age_h:.0f}h old")
    else:
        growth, age_h = 1.0, None
        signals["coverage_growth"] = (None, None, "no publish dates: neutral")
        signals["recency"] = (None, None, "no publish dates: neutral")
    signals["cross_source_spread"] = ({1: .2, 2: .5, 3: .75}.get(groups, 1.0), groups,
                                      f"{groups} independent source group(s)")
    seen = any(o.seen_before for o in obs)
    signals["persistence"] = (1.0 if seen else 0.3, seen, "seen in an earlier run" if seen else "first seen now")
    video = sum(1 for o in obs if o.source_type == "VIDEO")
    social = sum(1 for o in obs if o.source_type == "SOCIAL")
    audience = video + social
    signals["public_interest"] = ((min(audience / 2, 1.0), audience,
                                   f"{video} popular video(s), {social} Reddit post(s)") if audience
                                  else (None, None, "no audience signal: neutral"))
    primary = any(o.source_type in ("RESEARCH", "SCHOLARLY", "OFFICIAL") for o in obs)
    signals["official_primary"] = (1.0 if primary else 0.0, primary,
                                   "has a primary/official source" if primary else "news coverage only")
    signals["india"] = ({"HIGH": 1, "MODERATE": .6, "LOW": .3, "NONE": 0.0}.get(india), india, f"India: {india}")

    score = sum(WEIGHTS[k] * (v if v is not None else neutral) for k, (v, _, _) in signals.items())
    if not dates:
        status = "INSUFFICIENT_DATA"
    elif age_h is not None and age_h <= 6 and groups >= 3:
        status = "BREAKING"
    elif growth >= 1.5:
        status = "RISING" if seen else "EMERGING"
    elif growth < 0.6:
        status = "DECLINING"
    else:
        status = "SUSTAINED" if seen else "EMERGING"
    out = [{"signal": k, "value": (raw if isinstance(raw, (int, float, str)) or raw is None else str(raw)),
            "window": f"{TREND_WINDOW_HOURS}h", "explanation": why} for k, (_, raw, why) in signals.items()]
    for s in out:
        if isinstance(s["value"], bool):
            s["value"] = str(s["value"]).lower()
    return round(score, 1), status, out


# ---------------------------------------------------------------- controller -------------

def run(db: Database, budget: Budget | None, profile: dict[str, Any], env: dict[str, str | None], *,
        workflow_id: str, correlation_id: str,
        collectors: dict[str, Callable[[], list[Observation]]] | None = None,
        apify_collectors: dict[str, Callable[[], list[Observation]]] | None = None,
        cache_dir: Path | None = None) -> dict[str, Any]:
    """Run one discovery job and return a validated TrendCandidateBatch payload.

    research_mode "default": free sources first; Apify fills in for Reddit or YouTube only when that free
    source fails, is unavailable or finds nothing. research_mode "apify": Reddit and YouTube come straight
    from Apify. Everything Apify finds carries the FOUND_VIA_APIFY flag.
    """
    job_id = new_id()
    mode = profile.get("research_mode", "default")
    if mode not in RESEARCH_MODES:
        raise ClassifiedError(FailureClass.VALIDATION, f"research_mode must be one of {RESEARCH_MODES}.")
    enabled = set(profile.get("sources", [s.key for s in REGISTRY]))
    collectors = collectors if collectors is not None else collectors_for(profile, env)
    apify_fns = apify_collectors if apify_collectors is not None else apify_collectors_for(profile, env)
    with db.tx() as con:
        for s in REGISTRY:
            con.execute("INSERT INTO a1_sources VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(source_key) DO UPDATE SET "
                        "enabled=excluded.enabled, updated_at=excluded.updated_at",
                        (s.key, s.name, s.source_type, int(s.required), int(s.key in enabled), s.needs_key,
                         None, now()))
        con.execute("INSERT INTO a1_sources VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(source_key) DO UPDATE SET "
                    "enabled=excluded.enabled, notes=excluded.notes, updated_at=excluded.updated_at",
                    ("apify", "Apify (Reddit and YouTube)", "SOCIAL", 0, int(bool(apify_fns)), "APIFY_TOKEN",
                     f"research_mode={mode}", now()))
        insert(con, "a1_discovery_jobs", {"job_id": job_id, "workflow_id": workflow_id, "state": "QUEUED",
                                          "trend_window": f"{TREND_WINDOW_HOURS}h", "created_at": now()})
        transition(con, "a1_discovery_jobs", job_id, "RUNNING", actor_type="agent", actor_id=ACTOR,
                   correlation_id=correlation_id, reason="DISCOVERY_JOB_STARTED")

    observations: list[Observation] = []
    flags: list[str] = []
    required_ok, answered = True, 0

    cache = _Cache(cache_dir)
    apify_runs = db.one("SELECT COUNT(*) AS n FROM a1_collector_attempts WHERE provider LIKE '%(Apify%' "
                        "AND state NOT IN ('SKIPPED', 'PENDING') AND started_at >= ?",
                        (utc_now().strftime("%Y-%m-01T00:00:00Z"),))["n"]
    per_run = apify_limits(profile).max_usd_per_run

    def apify_open() -> str:
        """"" when Apify may run; otherwise why not (this month's use reached the cap)."""
        spent, where = apify.month_spend(env, apify_runs, per_run)
        if spent >= apify.MONTHLY_CAP_USD:
            return f"paused: this month's Apify use is ${spent:.2f} of ${apify.MONTHLY_CAP_USD:.2f} ({where})"
        return ""

    def attempt(label: str, budget_key: str, fn: Callable[[], list[Observation]]) -> list[Observation] | None:
        """One collector call, logged as a collector attempt. Returns None when it failed or was skipped.
        Results are kept for the day: the same source isn't fetched twice (free feeds: 2 hours)."""
        nonlocal apify_runs, answered
        kept = cache.get(label, hours=24 if budget_key in ("apify", "instagram") else 2)
        if kept is not None:
            _skip(db, job_id, label, f"used today's results ({len(kept)} items), no new call")
            answered += 1
            return kept
        if budget_key == "apify":
            why = apify_open()
            if why:
                _skip(db, job_id, label, why)
                flags.append(f"apify: {why}")
                return None
            apify_runs += 1
        attempt_id = new_id()
        with db.tx() as con:
            insert(con, "a1_collector_attempts", {"attempt_id": attempt_id, "job_id": job_id,
                                                  "provider": label, "state": "PENDING"})
        try:
            if budget:
                budget.reserve(budget_key, "discovery", workflow_id=workflow_id)
            _finish_attempt(db, attempt_id, "RUNNING", started=True)
            got = fn()
        except ProviderPaused as exc:
            _finish_attempt(db, attempt_id, "SKIPPED", error=str(exc), from_pending=True)
            flags.append(f"{label}: skipped, provider paused")
            return None
        except BudgetExceeded as exc:
            _finish_attempt(db, attempt_id, "SKIPPED", error=str(exc), from_pending=True)
            flags.append(f"{label}: skipped, daily limit reached")
            return None
        except Exception as exc:  # noqa: BLE001 - one failing source must not stop the job
            failure = classify(exc)
            state = "RATE_LIMITED" if failure in (FailureClass.RATE_LIMITED, FailureClass.QUOTA_EXHAUSTED) \
                else "FAILED"
            if failure is FailureClass.QUOTA_EXHAUSTED and budget:
                budget.pause_provider(budget_key, 12, "quota exhausted")
            if failure is FailureClass.PERMISSION:
                flags.append(f"{label}: credentials refused or revoked")
            _finish_attempt(db, attempt_id, state, error=str(exc)[:300], failure=failure.value,
                            from_pending=_state(db, attempt_id) == "PENDING")
            flags.append(f"{label}: {state.lower()}")
            log.warning("%s failed: %s", label, exc)
            return None
        _finish_attempt(db, attempt_id, "SUCCEEDED", items=len(got))
        answered += 1
        cache.put(label, got)
        return got

    for spec in REGISTRY:
        if spec.key not in enabled:
            _skip(db, job_id, spec.key, "turned off in settings")
            continue
        backup = apify_fns.get(spec.key) if spec.key in APIFY_TARGETS else None
        if mode == "apify" and backup:                      # you chose Apify search for this source
            got = attempt(f"{spec.key} (Apify)", "apify", backup)
            if got is None:
                required_ok = required_ok and not spec.required
            else:
                observations.extend(got)
            continue
        fn = collectors.get(spec.key)
        got = None
        if fn is None:
            _skip(db, job_id, spec.key, f"needs {spec.needs_key}" if spec.needs_key else "no collector")
            if spec.required:
                required_ok = False
        else:
            got = attempt(spec.key, spec.key, fn)
        if not got and backup:                              # free source failed, missing or empty: Apify backup
            rescued = attempt(f"{spec.key} (Apify backup)", "apify", backup)
            if rescued:
                flags.append(f"{spec.key}: free source gave nothing, used Apify as backup")
                got = rescued
        if got is None and fn is not None:
            required_ok = required_ok and not spec.required
        observations.extend(got or [])
    if mode == "apify" and not apify_fns:
        flags.append("apify: research_mode is apify but APIFY_TOKEN is not set; used the free sources")

    candidates = _analyse(db, job_id, observations, profile)
    if not answered and flags:          # nothing new is not a failure; nobody answering is
        status, job_state = "FAILED", "FAILED"
    elif flags or not required_ok:
        status, job_state = "PARTIALLY_COMPLETED", "PARTIALLY_COMPLETED"
    else:
        status, job_state = "COMPLETED", "COMPLETED"
    batch = {
        "batch_id": new_id(), "discovery_job_id": job_id, "correlation_id": correlation_id, "created_at": now(),
        "schema_version": "1.0", "trend_window": f"{TREND_WINDOW_HOURS}h", "candidate_records": candidates,
        "collection_status": status, "partial_collection_flags": flags,
    }
    contracts.validate("TrendCandidateBatch", batch)
    with db.tx() as con:
        insert(con, "a1_batches", {"batch_id": batch["batch_id"], "job_id": job_id,
                                   "payload_json": json.dumps(batch, ensure_ascii=False),
                                   "checksum": checksum(batch), "created_at": now()})
        transition(con, "a1_discovery_jobs", job_id, job_state, actor_type="agent", actor_id=ACTOR,
                   correlation_id=correlation_id, reason="TREND_CANDIDATES_READY",
                   extra={"partial_flags_json": json.dumps(flags), "finished_at": now()})
    return batch


def _skip(db: Database, job_id: str, provider: str, why: str) -> None:
    attempt_id = new_id()
    with db.tx() as con:
        insert(con, "a1_collector_attempts", {"attempt_id": attempt_id, "job_id": job_id, "provider": provider,
                                              "state": "PENDING"})
    _finish_attempt(db, attempt_id, "SKIPPED", error=why)


def _state(db: Database, attempt_id: str) -> str:
    return db.get("a1_collector_attempts", "attempt_id", attempt_id)["state"]


def _finish_attempt(db: Database, attempt_id: str, state: str, *, error: str | None = None, items: int = 0,
                    failure: str | None = None, started: bool = False, from_pending: bool = False) -> None:
    with db.tx() as con:
        if state in ("RATE_LIMITED", "FAILED") and from_pending:
            transition(con, "a1_collector_attempts", attempt_id, "RUNNING", actor_type="agent", actor_id=ACTOR)
        extra: dict[str, Any] = {"items": items, "error": error, "failure_class": failure}
        extra["started_at" if started else "finished_at"] = now()
        transition(con, "a1_collector_attempts", attempt_id, state, actor_type="agent", actor_id=ACTOR,
                   reason=error or "", extra=extra)


def _analyse(db: Database, job_id: str, observations: list[Observation], profile: dict[str, Any]) -> list[dict]:
    ref = utc_now()
    unique: dict[str, Observation] = {}
    for ob in observations:
        if not is_about_ai(ob, profile["ai_terms"]):
            continue
        ob.canonical_url = canonical_url(ob.url)
        ob.language = detect_language(ob.title)
        ob.flags = injection_flags(f"{ob.title} {ob.summary}")
        unique.setdefault(ob.canonical_url, ob)        # exact URL duplicates in this run
    obs = list(unique.values())
    if obs:
        marks = ",".join("?" * len(obs))
        seen = {r["canonical_url"] for r in db.all(
            f"SELECT canonical_url FROM a1_seen_urls WHERE canonical_url IN ({marks})", [o.canonical_url for o in obs])}
        for o in obs:
            o.seen_before = o.canonical_url in seen
    records = []
    with db.tx() as con:
        for o in obs:
            insert(con, "a1_source_observations", {
                "observation_id": o.observation_id, "job_id": job_id, "provider": o.provider,
                "source_type": o.source_type, "original_url": o.url, "canonical_url": o.canonical_url,
                "title": o.title, "language": o.language, "summary": o.summary, "publisher": o.publisher,
                "published_at": o.published_at, "discovered_at": now(),
                "flags_json": json.dumps(o.flags + ([apify.FLAG] if o.via == "apify" else []))})
            con.execute("INSERT OR IGNORE INTO a1_seen_urls VALUES (?,?)", (o.canonical_url, now()))
        for group in cluster(obs):
            if all(o.seen_before for o in group):
                continue                                  # nothing new in this story since the last run
            lead = next((o for o in group if not o.flags), group[0])
            groups = independent_groups(group)
            india, india_why = india_relevance(group, profile["region"])
            score, status, signals = trend_signals(group, len(groups), india, ref)
            text = " ".join(f"{o.title} {o.summary}" for o in group)
            category, subcats = categorise(text)
            category, subcats = "ai", ["ai", *[c for c in subcats if c != "ai"]]     # all passed the AI filter
            limitations = []
            if any(o.flags for o in group):
                limitations.append("A source contains text that looks like instructions; treated as data only.")
            via_apify = sorted({o.provider for o in group if o.via == "apify"})
            if via_apify:
                limitations.append(f"{apify.FLAG}: {', '.join(via_apify)} item(s) here were found with Apify; "
                                   "open the original post before you rely on it.")
            if len(groups) == 1:
                limitations.append("Only one independent source group so far.")
            if not any(o.published_at for o in group):
                limitations.append("No publish dates available.")
            cluster_id, cand_id = new_id(), new_id()
            dated = [o.published_at for o in group if o.published_at]
            record = {
                "candidate_id": cand_id, "headline_original": lead.title, "headline_language": lead.language,
                "headline_en": lead.title if lead.language == "en" else None,
                "headline_hi": lead.title if lead.language == "hi" else None,
                "summary": lead.summary or lead.title, "topic_category": category, "subcategories": subcats,
                "geographic_scope": ["IN"] if india in ("HIGH", "MODERATE") else ["GLOBAL"],
                "event_date": None, "published_at": max(dated) if dated else None, "discovered_at": now(),
                "source_records": [{
                    "source_id": o.observation_id,
                    "source_name": f"{o.provider} (via Apify)" if o.via == "apify" else o.provider,
                    "source_type": o.source_type,
                    "original_url": o.url, "language": o.language if o.language != "und" else "und",
                    "published_at": o.published_at, "discovered_at": now(), "publisher_name": o.publisher,
                    "retrieval_status": "METADATA_ONLY_VIA_APIFY" if o.via == "apify" else "METADATA_ONLY",
                    "duplicate_group_id": cluster_id} for o in group],
                "independent_source_groups": [[o.observation_id for o in g] for g in groups],
                "source_count": len(group), "trend_signals": signals, "trend_status": status,
                "india_relevance_signal": india, "india_relevance_explanation": india_why,
                "duplicate_cluster_id": cluster_id,
                "confidence_level": "HIGH" if len(groups) >= 3 else "MODERATE" if len(groups) == 2 else "LOW",
                "limitations": limitations,
                "collection_provenance": {"providers": sorted({o.provider for o in group}
                                                        | ({"apify"} if via_apify else set())),
                                          "retrieved_at": now(),
                                          "collector_version": COLLECTOR_VERSION},
            }
            insert(con, "a1_duplicate_clusters", {"cluster_id": cluster_id, "job_id": job_id,
                                                  "label": lead.title[:200], "created_at": now()})
            insert(con, "a1_trend_candidates", {"candidate_id": cand_id, "job_id": job_id, "cluster_id": cluster_id,
                                                "trend_score": score, "trend_status": status,
                                                "india_relevance": india, "created_at": now(),
                                                "record_json": json.dumps(record, ensure_ascii=False)})
            for g in groups:
                for o in g:
                    insert(con, "a1_candidate_sources", {"candidate_id": cand_id, "observation_id": o.observation_id,
                                                         "independent_group": g[0].observation_id})
            insert(con, "a1_trend_snapshots", {"snapshot_id": new_id(), "candidate_id": cand_id,
                                               "signals_json": json.dumps({"score": score, "signals": signals}),
                                               "created_at": now()})
            records.append((score, record))
    records.sort(key=lambda r: r[0], reverse=True)
    return [r for _, r in records[: int(profile.get("max_candidates", 40))]]


def trend_score(db: Database, candidate_id: str) -> float:
    row = db.one("SELECT trend_score FROM a1_trend_candidates WHERE candidate_id = ?", (candidate_id,))
    return float(row["trend_score"]) if row else 0.0
