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
from typing import Any, Callable

from .. import contracts
from ..budget import Budget, ProviderPaused
from ..db import Database, insert, transition
from ..http import get_json, request
from ..retry import ClassifiedError, FailureClass, classify
from ..safety import detect_language, india_mentions, injection_flags
from ..util import checksum, iso, new_id, now, utc_now

log = logging.getLogger(__name__)
ATOM = "{http://www.w3.org/2005/Atom}"
COLLECTOR_VERSION = "a1-collectors-0.2"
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
]
# Reddit is not collected: its public feeds refused Mira's requests (404) and allow about one a minute.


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


def _fresh(published: str | None) -> bool:
    """Dated within the last few days, and not more than a day ahead (a wrong date)."""
    if not published:
        return False
    age = utc_now() - datetime.fromisoformat(published.replace("Z", "+00:00"))
    return timedelta(hours=-24) <= age <= timedelta(hours=MAX_AGE_HOURS)


def parse_feed(data: bytes, provider: str, source_type: str, publisher: str, limit: int = 10) -> list[Observation]:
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
        if title and link.startswith("https://") and _fresh(published):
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
    }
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
    signals["public_interest"] = ((min(video / 2, 1.0), video, f"{video} popular video(s)") if video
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
        collectors: dict[str, Callable[[], list[Observation]]] | None = None) -> dict[str, Any]:
    """Run one discovery job and return a validated TrendCandidateBatch payload."""
    job_id = new_id()
    enabled = set(profile.get("sources", [s.key for s in REGISTRY]))
    collectors = collectors if collectors is not None else collectors_for(profile, env)
    with db.tx() as con:
        for s in REGISTRY:
            con.execute("INSERT INTO a1_sources VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(source_key) DO UPDATE SET "
                        "enabled=excluded.enabled, updated_at=excluded.updated_at",
                        (s.key, s.name, s.source_type, int(s.required), int(s.key in enabled), s.needs_key,
                         None, now()))
        insert(con, "a1_discovery_jobs", {"job_id": job_id, "workflow_id": workflow_id, "state": "QUEUED",
                                          "trend_window": f"{TREND_WINDOW_HOURS}h", "created_at": now()})
        transition(con, "a1_discovery_jobs", job_id, "RUNNING", actor_type="agent", actor_id=ACTOR,
                   correlation_id=correlation_id, reason="DISCOVERY_JOB_STARTED")

    observations: list[Observation] = []
    flags: list[str] = []
    required_ok, answered = True, 0
    for spec in REGISTRY:
        attempt_id = new_id()
        with db.tx() as con:
            insert(con, "a1_collector_attempts", {"attempt_id": attempt_id, "job_id": job_id,
                                                  "provider": spec.key, "state": "PENDING"})
        fn = collectors.get(spec.key)
        if spec.key not in enabled or fn is None:
            why = "turned off in settings" if spec.key not in enabled else f"needs {spec.needs_key}"
            _finish_attempt(db, attempt_id, "SKIPPED", error=why)
            if spec.required and spec.key in enabled:
                required_ok = False
            continue
        try:
            if budget:
                budget.reserve(spec.key, "discovery", workflow_id=workflow_id)
            _finish_attempt(db, attempt_id, "RUNNING", started=True)
            got = fn()
        except ProviderPaused as exc:
            _finish_attempt(db, attempt_id, "SKIPPED", error=str(exc), from_pending=True)
            flags.append(f"{spec.key}: skipped, provider paused")
            required_ok = required_ok and not spec.required
            continue
        except Exception as exc:  # noqa: BLE001 - one failing source must not stop the job
            failure = classify(exc)
            state = "RATE_LIMITED" if failure in (FailureClass.RATE_LIMITED, FailureClass.QUOTA_EXHAUSTED) else "FAILED"
            if failure is FailureClass.QUOTA_EXHAUSTED and budget:
                budget.pause_provider(spec.key, 12, "quota exhausted")
            if failure is FailureClass.PERMISSION:
                flags.append(f"{spec.key}: credentials refused or revoked")
            _finish_attempt(db, attempt_id, state, error=str(exc)[:300], failure=failure.value,
                            from_pending=_state(db, attempt_id) == "PENDING")
            flags.append(f"{spec.key}: {state.lower()}")
            required_ok = required_ok and not spec.required
            log.warning("%s failed: %s", spec.name, exc)
            continue
        _finish_attempt(db, attempt_id, "SUCCEEDED", items=len(got))
        answered += 1
        observations.extend(got)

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
                "published_at": o.published_at, "discovered_at": now(), "flags_json": json.dumps(o.flags)})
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
                    "source_id": o.observation_id, "source_name": o.provider, "source_type": o.source_type,
                    "original_url": o.url, "language": o.language if o.language != "und" else "und",
                    "published_at": o.published_at, "discovered_at": now(), "publisher_name": o.publisher,
                    "retrieval_status": "METADATA_ONLY", "duplicate_group_id": cluster_id} for o in group],
                "independent_source_groups": [[o.observation_id for o in g] for g in groups],
                "source_count": len(group), "trend_signals": signals, "trend_status": status,
                "india_relevance_signal": india, "india_relevance_explanation": india_why,
                "duplicate_cluster_id": cluster_id,
                "confidence_level": "HIGH" if len(groups) >= 3 else "MODERATE" if len(groups) == 2 else "LOW",
                "limitations": limitations,
                "collection_provenance": {"providers": sorted({o.provider for o in group}), "retrieved_at": now(),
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
