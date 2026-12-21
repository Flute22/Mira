"""Agent 3: Research and Fact-Checking (blueprint docs 05 to 14).

Builds a ten-section research dossier for the topic you picked at G1:
adaptive depth (levels 1 to 3 from five factors), source discovery, source
credibility models per source type, exact passages, claims with evidence links,
the six evidence rules, completion criteria, impact events and the
ApprovedDossierHandoff for Agent 4 after you approve at G2.

The model reads and proposes; code decides. Every quote the model cites must be
found word for word in the stored passage, statistics must match their quote,
and verification status comes from the evidence rules in code.
"""

from __future__ import annotations

import html
import json
import logging
import re
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable

from .. import contracts
from ..db import Database, insert, transition
from ..http import request
from ..llm import LLMError, ModelGateway, Prompt
from ..retry import ClassifiedError
from ..safety import DATA_RULE, detect_language, fence, india_mentions, injection_flags, sensitive_flags
from ..util import checksum, new_id, now, ref_uri, sha256_text
from .agent1_trend_research import publisher_domain, similarity

log = logging.getLogger(__name__)
ACTOR = "agent3"
DOSSIER_SCHEMA_VERSION = "dossier-1.0"
MAX_PAGE_BYTES, MAX_TEXT_CHARS, PASSAGE_CHARS = 2_000_000, 12_000, 600
SOURCES_PER_LEVEL = {1: 4, 2: 8, 3: 12}
PASSAGES_PER_SOURCE = {1: 6, 2: 5, 3: 4}

# Source credibility models (doc 05 §7). Weights in percent, each model sums to 100.
CREDIBILITY_MODELS: dict[str, dict[str, int]] = {
    "SCIENTIFIC": {"methodology": 30, "evidence_quality": 25, "peer_review": 15, "transparency": 15,
                   "author_expertise": 15},
    "GOVERNMENT": {"institutional_authority": 25, "evidence_quality": 25, "methodology": 20, "transparency": 20,
                   "freshness": 10},
    "JOURNALISM": {"reporting_accuracy": 30, "source_quality": 25, "editorial_standards": 20,
                   "transparency": 15, "timeliness": 10},
    "EXPERT": {"relevant_expertise": 30, "first_hand_knowledge": 25, "factual_support": 20,
               "transparency": 15, "context_accuracy": 10},
    "SOCIAL": {"identity_authenticity": 25, "first_hand_experience": 25, "supporting_evidence": 20,
               "context_consistency": 15, "manipulation_risk": 15},
}
WARNING_FLAGS = {"SUSPICIOUS_EVIDENCE", "MISLEADING_STATISTICS", "UNDISCLOSED_CONFLICT", "MISLEADING_HEADLINE",
                 "EDITED_QUOTATION", "COORDINATED_ACCOUNTS", "RETRACTION_OR_CORRECTION"}
CREDIBLE = {"HIGH", "MODERATE"}
SECTIONS = ("topic_overview", "executive_summary", "key_facts_and_claims", "evidence_and_citations",
            "statistics_and_data", "contradictions_and_alternatives", "expert_perspectives",
            "india_and_global_impact", "research_limitations", "storytelling_insights")


def band(score: float | None) -> str:
    if score is None:
        return "UNASSESSED"
    return "HIGH" if score >= 85 else "MODERATE" if score >= 65 else "LOW" if score >= 40 else "VERY_LOW"


def credibility(model: str, ratings: dict[str, Any]) -> tuple[float | None, list[str]]:
    """score = sum(weight x rating / 10). Missing criteria are recalculated proportionally and disclosed;
    if more than 40% of the weight is missing the source is UNASSESSED."""
    weights = CREDIBILITY_MODELS[model]
    have, total, missing = 0, 0.0, []
    for crit, w in weights.items():
        r = ratings.get(crit)
        if isinstance(r, (int, float)) and not isinstance(r, bool):
            have += w
            total += w * min(max(float(r), 0.0), 10.0) / 10
        else:
            missing.append(crit)
    if have < 60:
        return None, missing
    return round(total * 100 / have, 1), missing


def source_type(url: str) -> tuple[str, bool]:
    """Default model and primary flag from the address. The model's assessment can correct it."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if re.search(r"(\.gov|\.gov\.in|\.nic\.in|\.mil|europa\.eu|\.un\.org|who\.int|rbi\.org\.in)$", host):
        return "GOVERNMENT", True
    if re.search(r"(arxiv\.org|doi\.org|nature\.com|science\.org|ieee\.org|acm\.org|springer|sciencedirect|"
                 r"pubmed|nih\.gov|biorxiv|medrxiv|openalex\.org|semanticscholar)", host):
        return "SCIENTIFIC", True
    if re.search(r"(youtube\.com|youtu\.be|podcasts?\.|spotify\.com)", host):
        return "EXPERT", False
    if re.search(r"(reddit\.com|x\.com|twitter\.com|facebook\.com|instagram\.com|threads\.net|linkedin\.com)", host):
        return "SOCIAL", False
    if re.match(r"(blog|press|newsroom|about)\.", host):
        return "JOURNALISM", True                         # an organisation's own announcement
    return "JOURNALISM", False


# ---------------------------------------------------------------- fetching -------------------

# Aggregator links that only redirect with JavaScript: fetching them gives a stub page, never the article.
REDIRECT_HOSTS = ("news.google.com",)
STOPWORDS = {"the", "and", "for", "with", "that", "this", "from", "its", "has", "have", "are", "was", "were", "will",
             "into", "over", "about", "after", "says", "said", "new", "how", "what", "why", "who", "you", "your",
             "their", "they", "than", "more", "now", "can", "not", "but", "out", "all", "per"}


def is_redirect_link(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in REDIRECT_HOSTS)


def clean_headline(title: str, publisher: str | None = None) -> str:
    """The headline as published, without Google News' ' - Publisher' tail or a cut-off last word."""
    t = (title or "").strip()
    if publisher and t.lower().endswith(" - " + publisher.lower()):
        t = t[: -len(publisher) - 3]
    elif " - " in t:
        t = t.rsplit(" - ", 1)[0]
    return t.rstrip(" .…")


def keywords(text: str, limit: int = 6) -> list[str]:
    """Most telling words of a headline for keyword search (GDELT rejects words shorter than 3 letters)."""
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'+.-]*[A-Za-z0-9]", text)
    out: list[str] = []
    for w in words[:-1] if len(words) > 4 else words:      # the last word of a cut-off headline may be partial
        if len(w) >= 3 and w.lower() not in STOPWORDS and w.lower() not in (x.lower() for x in out):
            out.append(w)
    return out[:limit]


def fetch_page(url: str) -> str:
    """Plain text of a public https page; '' when it can't be read."""
    if not url.startswith("https://") or is_redirect_link(url):
        return ""
    try:
        raw = request(url, timeout=20, retries=2, limit=MAX_PAGE_BYTES)
    except ClassifiedError as exc:
        log.info("Could not read a source page: %s", exc)
        return ""
    text = raw.decode("utf-8", "replace")
    text = re.sub(r"(?is)<(script|style|noscript|nav|footer|header|svg)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()[:MAX_TEXT_CHARS]


def search_hackernews(query: str, limit: int = 10) -> list[dict[str, Any]]:
    """Hacker News search (free, no key): stories from the last week that link to the publisher's own page."""
    from ..http import get_json
    since = int(__import__("time").time()) - 7 * 24 * 3600
    data = get_json("https://hn.algolia.com/api/v1/search", retries=2,
                    params={"query": query, "tags": "story", "hitsPerPage": str(limit),
                            "numericFilters": f"created_at_i>{since}"})
    out = []
    for hit in data.get("hits", []) if isinstance(data, dict) else []:
        url = str(hit.get("url") or "").replace("http://", "https://", 1)
        if url.startswith("https://") and hit.get("title"):
            out.append({"url": url, "title": str(hit["title"]), "publisher": publisher_domain(url),
                        "published_at": hit.get("created_at")})
    return out


def search_bing_news(query: str, limit: int = 10) -> list[dict[str, Any]]:
    """Bing News RSS (free, no key). Unlike Google News, each item carries the publisher's own URL."""
    import xml.etree.ElementTree as ET
    root = ET.fromstring(request("https://www.bing.com/news/search", params={"q": query, "format": "rss"},
                                 retries=2))
    out = []
    for node in root.iter("item"):
        link = (node.findtext("link") or "").strip()
        url = (urllib.parse.parse_qs(urllib.parse.urlsplit(link).query).get("url") or [link])[0]
        url = url.replace("http://", "https://", 1)
        title = html.unescape(node.findtext("title") or "").strip()
        if url.startswith("https://") and title and not is_redirect_link(url):
            out.append({"url": url, "title": title, "publisher": publisher_domain(url), "published_at": None})
        if len(out) >= limit:
            break
    return out


def relevant(title: str, words: list[str]) -> bool:
    """A search hit counts only if its title shares enough key words with the story (no off-topic sources)."""
    have = {re.sub(r"['’]s$", "", w.lower()) for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9'’+.-]*", title or "")}
    hits = sum(1 for w in words if w.lower() in have or w.lower().rstrip("s") in have)
    return hits >= min(2, len(words))


def default_search(query: str, level: int) -> list[dict[str, Any]]:
    """Extra readable sources (all free, no keys): GDELT, Hacker News and Bing News RSS give publisher URLs;
    OpenAlex adds research at level 3. `query` is a headline, searched by its key words, not as an exact phrase.
    Only hits whose title matches the story are kept."""
    from .agent1_trend_research import fetch_gdelt, fetch_openalex
    words = keywords(query)
    if not words:
        return []
    searches: list[tuple[str, Callable[[], list[dict[str, Any]]]]] = [
        ("GDELT", lambda: [o.__dict__ for o in fetch_gdelt(" ".join(words[:4]) + " sourcelang:english", limit=10)]),
        ("Hacker News", lambda: search_hackernews(" ".join(words[:4]))),
        ("Bing News", lambda: search_bing_news(" ".join(words))),
    ]
    if level >= 3:
        searches.append(("OpenAlex", lambda: [o.__dict__ for o in fetch_openalex(" ".join(words), limit=5)]))
    found: list[dict[str, Any]] = []
    for name, run_search in searches:
        try:
            found += [r for r in run_search() if relevant(str(r.get("title", "")), words)]
        except (ClassifiedError, ValueError, SyntaxError) as exc:      # ET.ParseError is a SyntaxError
            log.info("%s search failed: %s", name, exc)
    return found


def has_readable_source(db: Database, candidate: dict[str, Any], fetch: Callable[[str], str],
                        search: Callable[[str, int], list[dict[str, Any]]]) -> bool:
    """Whether research could read at least one page for this story: its own links first, then a search by
    its headline (the same way research looks). Used so unreadable stories are never offered as topics."""
    records = candidate.get("source_records") or []
    if any(len(fetch(str(r.get("original_url", "")))) >= 200 for r in records):
        return True
    headlines = []
    for r in records:
        ob = db.one("SELECT title, publisher FROM a1_source_observations WHERE observation_id = ?",
                    (r.get("source_id"),))
        if ob:
            headlines.append(clean_headline(ob["title"], ob["publisher"]))
    for query in dict.fromkeys([*headlines[:2], candidate["headline_original"]]):
        try:
            hits = search(query, 1)
        except ClassifiedError as exc:
            log.info("Source search failed: %s", exc)
            continue
        if any(len(fetch(str(h.get("url", "")))) >= 200 for h in hits):
            return True
    return False


def passages(text: str, limit: int) -> list[str]:
    sentences = re.split(r"(?<=[.!?।])\s+", text)
    out, buf = [], ""
    for s in sentences:
        if len(buf) + len(s) > PASSAGE_CHARS and buf:
            out.append(buf.strip())
            buf = ""
            if len(out) >= limit:
                break
        buf += s + " "
    if buf.strip() and len(out) < limit:
        out.append(buf.strip())
    return [p for p in out if len(p) > 40]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[“”‘’\"']", "", text or "")).strip().lower()


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text or "")}


# ---------------------------------------------------------------- depth ----------------------

def choose_depth(topic: dict[str, Any], requested: int | None = None) -> tuple[int, dict[str, int]]:
    """Five factors (doc 05 §5.1), each 0-2: complexity, controversy, impact if wrong, novelty, evidence gap.
    You can always ask for deeper research; the level never goes down on your request."""
    text = f"{topic['title_en']} {topic['topic_summary']} {' '.join(topic.get('risks_and_unknowns', []))}"
    sens = sensitive_flags(text)
    evidence = (topic.get("score_breakdown", {}).get("evidence_readiness", {}) or {}).get("score", 5) or 0
    factors = {
        "complexity": 2 if re.search(r"\b(quantum|genome|architecture|protocol|regulation|policy|chip)\b", text, re.I)
        else 1 if len(topic.get("suggested_research_questions", [])) > 3 else 0,
        "controversy": 2 if re.search(r"\b(disput\w*|contradict\w*|controvers\w*|denied|allegedly)\b", text, re.I)
        else 1 if sens else 0,
        "impact_if_wrong": 2 if {"health", "elections_politics", "finance_advice", "legal"} & set(sens)
        else 1 if sens else 0,
        "novelty": 2 if topic.get("trend_status") in ("BREAKING", "EMERGING") else 0,
        "evidence_gap": 2 if evidence < 4 else 1 if evidence < 7 else 0,
    }
    total = sum(factors.values())
    level = 3 if total >= 6 or factors["impact_if_wrong"] == 2 else 2 if total >= 3 else 1
    if requested:
        level = max(level, min(3, requested))
    return level, factors


# ---------------------------------------------------------------- prompts --------------------

_S = {"type": "STRING"}
_CRITERIA = list(dict.fromkeys(c for model in CREDIBILITY_MODELS.values() for c in model))
ASSESS_SCHEMA = {"type": "OBJECT", "required": ["assessments"], "properties": {"assessments": {
    "type": "ARRAY", "items": {"type": "OBJECT", "required": ["source", "model", "is_primary", "ratings"],
    "properties": {"source": _S, "model": _S, "is_primary": {"type": "BOOLEAN"}, "notes": _S,
                   "warning_flags": {"type": "ARRAY", "items": _S},
                   "ratings": {"type": "OBJECT", "properties": {c: {"type": "NUMBER", "nullable": True}
                                                                for c in _CRITERIA}}}}}}}

ASSESS = Prompt("agent3.assess_sources", "1.0", "Rate sources with the blueprint credibility models", """\
You are a careful research assistant. {data_rule}
Rate each source below with the criteria of its model, 0 to 10, or null if you cannot tell from the text.
Models and criteria:
{models}
Sources:
{sources}
Return JSON only: {{"assessments": [{{"source": "S1", "model": one of {model_names}, "is_primary": true or false,
"ratings": {{criterion: number or null}}, "warning_flags": [only from {flags}], "notes": "one sentence"}}]}}
A warning is a suspicion, not proof. A person's own post can show their experience, not a general conclusion.
""", ASSESS_SCHEMA)

CLAIMS = Prompt("agent3.claims", "1.1", "Extract claims with exact quotes and draft dossier sections", """\
You are a fact-checker for a video about: {title}
Angle proposed: {angle}
Research questions:
{questions}
{data_rule}
Passages (each has an ID):
{passages}

Use ONLY these passages, never your own knowledge.
The first part of a passage ID names its source (S2P1 is source S2). For every claim, look through EVERY source and
give one evidence entry, with that source's own words, for each one that supports or contradicts it: a claim that four
sources report needs four entries. Never stop at the first source you find.
Do not stop at the announcement itself: also make claims about how it works, the wider trend it belongs to and what it
means for India, wherever the passages say so.
Return JSON only with keys:
"claims": list of {{"statement": one plain sentence, "claim_type": "FACT"|"PREDICTION"|"OPINION"|"INTERPRETATION",
  "importance": "CRITICAL"|"IMPORTANT"|"SUPPORTING", "is_statistic": true or false,
  "evidence": [{{"passage": passage ID, "direction": "SUPPORTS"|"CONTRADICTS"|"CONTEXT",
                "quote": exact words copied from that passage, 5 to 40 words}}],
  "answers_questions": [question numbers this claim helps answer]}},
"statistics": [{{"claim": claim index from 0, "figure": text, "unit": text, "date": text or null, "scope": text,
  "definition": text, "limitations": text}}],
"contradictions": [plain sentences naming the claims or figures that conflict],
"expert_perspectives": [{{"who": name or role as written, "view": one sentence, "passage": passage ID,
  "limitations": text}}],
"india_and_global_impact": [{{"point": one sentence, "claims": [claim indexes]}}] (only what the evidence supports;
  never invent an India link),
"storytelling_insights": {{"angles": [...], "hooks": [...], "questions": [...], "visuals": [...]}},
"executive_summary": {{"what_happened": text, "why_it_matters": text, "known": text, "uncertain": text}},
"gaps": [things you could not find]
""")


def _label(text: str, urls: dict[str, str]) -> str | None:
    """Which source a rating is about. Models add words around the label ("S1 (JOURNALISM ...)") or use the URL."""
    by_url = next((label for label, url in urls.items() if url == text.strip()), None)
    if by_url:                           # before the label search: an address may itself contain "s2"
        return by_url
    m = re.search(r"\bS(\d+)\b", text, re.I) or re.fullmatch(r"\s*(?:source\s*)?(\d+)\s*", text, re.I)
    if m and f"S{int(m[1])}" in urls:
        return f"S{int(m[1])}"
    return None


def _validate_assess(raw: Any, urls: dict[str, str] | None = None) -> list[dict[str, Any]]:
    items = raw.get("assessments") if isinstance(raw, dict) else raw      # some answers are a bare list
    if not isinstance(items, list):
        raise LLMError("Expected an 'assessments' list.")
    rows = [a for a in items if isinstance(a, dict) and isinstance(a.get("source"), str)]
    if urls:
        rows = [{**a, "source": label} for a in rows if (label := _label(a["source"], urls))]
        if not rows:                     # nothing to score: ask again rather than leave every source unassessed
            raise LLMError("The ratings did not name any of the sources.")
    return rows


def _validate_claims(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or not isinstance(raw.get("claims"), list):
        raise LLMError("Expected an object with a 'claims' list.")
    return raw


# ---------------------------------------------------------------- data classes ---------------

@dataclass
class Source:
    source_id: str
    url: str
    title: str
    publisher: str | None
    published_at: str | None
    text: str
    model: str = "JOURNALISM"
    is_primary: bool = False
    group: str = ""
    passages: list[tuple[str, str]] = field(default_factory=list)   # (passage_id, text)
    score: float | None = None
    band: str = "UNASSESSED"
    flags: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    status: str = "FETCHED"


@dataclass
class Claim:
    claim_id: str
    statement: str
    claim_type: str
    importance: str
    is_statistic: bool
    evidence: list[dict[str, Any]]
    questions: list[int]
    status: str = "UNVERIFIED"
    explanation: str = ""
    dropped_quotes: int = 0


# ---------------------------------------------------------------- main -----------------------

def create_request(db: Database, *, workflow_id: str, topic: dict[str, Any], approval_ref: str) -> str:
    """The orchestrator creates the authoritative ResearchRequest after your G1 pick, with stable question IDs."""
    request_id = new_id()
    payload = {"request_id": request_id, "topic_id": topic["topic_id"], "title_en": topic["title_en"],
               "title_hi": topic.get("title_hi"), "description": topic["topic_summary"],
               "angle": topic["recommended_angle"], "geographic_scope": ["IN", "GLOBAL"], "languages": ["en", "hi"],
               "format": topic["format_recommendation"], "existing_sources": topic["source_references"],
               "known_limitations": topic["risks_and_unknowns"]}
    with db.tx() as con:
        insert(con, "research_requests", {"request_id": request_id, "workflow_id": workflow_id,
                                          "topic_id": topic["topic_id"], "title_en": topic["title_en"],
                                          "title_hi": topic.get("title_hi"),
                                          "payload_json": json.dumps({**payload, "topic": topic}, ensure_ascii=False),
                                          "checksum": checksum(payload), "approval_ref": approval_ref,
                                          "created_at": now()})
        for i, q in enumerate(topic["suggested_research_questions"], 1):
            insert(con, "research_questions", {"question_id": new_id(), "request_id": request_id, "text": q,
                                               "position": i})
    return request_id


def run(db: Database, gateway: ModelGateway, request_id: str, *, workflow_id: str, correlation_id: str,
        requested_depth: int | None = None, revision_notes: str | None = None,
        fetch: Callable[[str], str] = fetch_page,
        search: Callable[[str, int], list[dict[str, Any]]] = default_search) -> str:
    """Research one request and submit a new dossier version. Returns the dossier version ID."""
    req = db.get("research_requests", "request_id", request_id)
    topic = json.loads(req["payload_json"])["topic"]
    questions = db.all("SELECT question_id, text FROM research_questions WHERE request_id = ? ORDER BY position",
                       (request_id,))
    level, factors = choose_depth(topic, requested_depth)
    job_id, attempt_id = new_id(), new_id()
    with db.tx() as con:
        insert(con, "research_jobs", {"job_id": job_id, "request_id": request_id, "state": "QUEUED",
                                      "depth_level": level, "depth_reasons_json": json.dumps(factors),
                                      "created_at": now(), "updated_at": now()})
        transition(con, "research_jobs", job_id, "VALIDATING", actor_type="agent", actor_id=ACTOR,
                   correlation_id=correlation_id)
    if not questions:
        with db.tx() as con:
            transition(con, "research_jobs", job_id, "FAILED", actor_type="agent", actor_id=ACTOR,
                       reason="request has no research questions")
        raise LLMError("The research request has no questions.")
    with db.tx() as con:
        transition(con, "research_jobs", job_id, "RESEARCHING", actor_type="agent", actor_id=ACTOR,
                   reason=f"depth level {level}")
        insert(con, "research_attempts", {"attempt_id": attempt_id, "job_id": job_id, "attempt_no": 1,
                                          "state": "RUNNING", "started_at": now()})
    try:
        version_id = _research(db, gateway, job_id, topic, questions, level, workflow_id, correlation_id,
                               revision_notes, fetch, search)
    except Exception as exc:
        with db.tx() as con:
            transition(con, "research_attempts", attempt_id, "FAILED", actor_type="agent", actor_id=ACTOR,
                       reason=str(exc)[:200], extra={"error": str(exc)[:500], "finished_at": now()})
            transition(con, "research_jobs", job_id, "FAILED", actor_type="agent", actor_id=ACTOR,
                       reason=str(exc)[:200])
        raise
    with db.tx() as con:
        transition(con, "research_attempts", attempt_id, "COMPLETED", actor_type="agent", actor_id=ACTOR,
                   extra={"finished_at": now()})
    return version_id


def _research(db: Database, gateway: ModelGateway, job_id: str, topic: dict[str, Any], questions: list[dict],
              level: int, workflow_id: str, correlation_id: str, revision_notes: str | None,
              fetch: Callable[[str], str], search: Callable[[str, int], list[dict[str, Any]]]) -> str:
    # 1. Discover sources: Agent 1's sources first, then a search for more. The search uses the headlines as
    #    published (Agent 1 stored them), not the rewritten topic title, and also runs when too few pages could be
    #    read, e.g. when Agent 1 only had Google News links, which redirect and can't be read.
    seeds, headlines = [], []
    for r in topic["source_references"]:
        ob = db.one("SELECT title, publisher, published_at FROM a1_source_observations WHERE observation_id = ?",
                    (r.get("source_id"),)) if r.get("source_id") else None
        title = clean_headline(ob["title"], ob["publisher"]) if ob else topic["title_en"]
        if ob and title not in headlines:
            headlines.append(title)
        seeds.append({"url": r["url"], "title": title, "publisher": ob["publisher"] if ob else None,
                      "published_at": ob["published_at"] if ob else None})
    seen, sources, inaccessible = set(), [], []

    def take(batch: list[dict[str, Any]]) -> None:
        for s in batch:
            if len(sources) >= SOURCES_PER_LEVEL[level]:
                return
            key = str(s.get("url", "")).split("#")[0]
            if key in seen or not key.startswith("https://"):
                continue
            seen.add(key)
            if is_redirect_link(key):
                # a Google News link only points at the story: the search by its headline below finds the
                # publisher's own page instead, so this is not an unreadable source
                continue
            text = fetch(key)
            if len(text) < 200:
                inaccessible.append(key)
                continue
            model, primary = source_type(key)
            src = Source(new_id(), key, s.get("title") or key, s.get("publisher") or publisher_domain(key),
                         s.get("published_at"), text, model, primary)
            src.flags = injection_flags(text)
            sources.append(src)

    take(seeds)
    if level >= 2 or len(sources) < 2 or any(is_redirect_link(str(s.get("url", ""))) for s in seeds):
        for query in dict.fromkeys([*headlines[:2], topic["title_en"]]):
            if len(sources) >= SOURCES_PER_LEVEL[level]:
                break
            try:
                take([{"url": s.get("url", ""), "title": s.get("title", ""), "publisher": s.get("publisher"),
                       "published_at": s.get("published_at")} for s in search(query, level)])
            except ClassifiedError as exc:
                log.info("Source search failed: %s", exc)
    if not sources:
        raise LLMError("No source page could be read: the topic's links could not be opened and a search "
                       f"found no readable copy ({len(inaccessible)} tried). Try again later or pick another topic.")
    # Independence: one group per publisher; near-identical text from different publishers is syndication.
    for i, src in enumerate(sources):
        src.group = publisher_domain(src.url)
        for prev in sources[:i]:
            if similarity(src.text[:800], prev.text[:800]) >= 0.85:
                src.group = prev.group
                src.flags.append("SYNDICATED_COPY")
        src.passages = [(new_id(), p) for p in passages(src.text, PASSAGES_PER_SOURCE[level])]

    # 2. Credibility per source type (model rates criteria, code computes the score and band).
    labels = {f"S{i + 1}": s for i, s in enumerate(sources)}
    models = "\n".join(f"{m}: {', '.join(c)}" for m, c in CREDIBILITY_MODELS.items())
    listing = "\n\n".join(f"{k} ({s.model} by default) {s.url}\n" + fence(k, s.text[:1500]) for k, s in labels.items())
    urls = {k: s.url for k, s in labels.items()}
    assessed = gateway.run(ASSESS, workflow_id=workflow_id, temperature=0.1,
                           validate=lambda raw: _validate_assess(raw, urls),
                           data_rule=DATA_RULE, models=models, sources=listing,
                           model_names=", ".join(CREDIBILITY_MODELS), flags=", ".join(sorted(WARNING_FLAGS)))
    for a in assessed:
        src = labels.get(a["source"])
        if not src:
            continue
        if a.get("model") in CREDIBILITY_MODELS:
            src.model = a["model"]
        src.is_primary = src.is_primary or bool(a.get("is_primary"))
        src.score, src.missing = credibility(src.model, a.get("ratings") or {})
        src.band = band(src.score)
        src.flags += sorted({f for f in a.get("warning_flags") or [] if f in WARNING_FLAGS})
    for src in sources:
        if "POSSIBLE_PROMPT_INJECTION" in src.flags and src.band in CREDIBLE:
            src.band = "LOW"                              # text that gives orders is not a credible source

    # 3. Claims with exact quotes.
    plabels: dict[str, tuple[Source, str, str]] = {}
    blocks = []
    for si, src in enumerate(sources, 1):
        for pi, (pid, text) in enumerate(src.passages, 1):
            label = f"S{si}P{pi}"
            plabels[label] = (src, pid, text)
            blocks.append(f"{label} [{src.publisher}, {src.band}]\n" + fence(label, text))
    qtext = "\n".join(f"{i}. {q['text']}" for i, q in enumerate(questions, 1))
    if revision_notes:
        qtext += "\n\nYour editor asked for these changes; address them:\n" + fence("editor notes", revision_notes)
    out = gateway.run(CLAIMS, workflow_id=workflow_id, temperature=0.1, validate=_validate_claims,
                      title=topic["title_en"], angle=topic["recommended_angle"], questions=qtext,
                      data_rule=DATA_RULE, passages="\n\n".join(blocks))
    claims = build_claims(out.get("claims", []), plabels, len(questions))
    if not claims:
        raise LLMError("No claim could be tied to an exact source passage.")

    # 4. Completion criteria (doc 05 §5.3) and the ten sections.
    content, complete = _dossier(topic, job_id, level, sources, claims, questions, out, inaccessible, plabels)
    return _save(db, job_id, sources, claims, content, complete, correlation_id)


def build_claims(raw: list[Any], plabels: dict[str, tuple[Source, str, str]], n_questions: int) -> list[Claim]:
    claims = []
    for c in raw:
        if not isinstance(c, dict) or not str(c.get("statement", "")).strip():
            continue
        ctype = c.get("claim_type") if c.get("claim_type") in ("FACT", "PREDICTION", "OPINION", "INTERPRETATION") \
            else "FACT"
        imp = c.get("importance") if c.get("importance") in ("CRITICAL", "IMPORTANT", "SUPPORTING") else "IMPORTANT"
        evidence, dropped = [], 0
        for e in c.get("evidence") or []:
            if not isinstance(e, dict):
                dropped += 1
                continue
            quote = str(e.get("quote", "")).strip()
            label = e.get("passage")
            if label not in plabels or _norm(quote) not in _norm(plabels[label][2]):
                # The model often copies a real quote but names the wrong passage: use the one that has it.
                label = next((k for k, v in plabels.items() if len(_norm(quote)) >= 25 and _norm(quote) in _norm(v[2])),
                             None)
            if label is None or len(_norm(quote)) < 8:
                dropped += 1                                # the quote is not in any source: not evidence
                continue
            src, pid, _ = plabels[label]
            direction = e.get("direction") if e.get("direction") in ("SUPPORTS", "CONTRADICTS", "CONTEXT") \
                else "CONTEXT"
            evidence.append({"source": src, "passage_id": pid, "direction": direction, "quote": quote})
        qs = sorted({int(q) for q in c.get("answers_questions") or []
                     if isinstance(q, (int, float)) and not isinstance(q, bool) and 1 <= int(q) <= n_questions})
        claim = Claim(new_id(), str(c["statement"]).strip(), ctype, imp, bool(c.get("is_statistic")), evidence, qs,
                      dropped_quotes=dropped)
        apply_evidence_rules(claim)
        claims.append(claim)
    return claims


def apply_evidence_rules(claim: Claim) -> None:
    """The six evidence rules (doc 05 §8.1). Status and type stay separate; source count alone is not enough."""
    sup = [e for e in claim.evidence if e["direction"] == "SUPPORTS"]
    con = [e for e in claim.evidence if e["direction"] == "CONTRADICTS"]
    cred_sup = [e for e in sup if e["source"].band in CREDIBLE]
    cred_con = [e for e in con if e["source"].band in CREDIBLE]
    groups = {e["source"].group for e in cred_sup}
    primary = any(e["source"].is_primary for e in cred_sup)
    high = any(e["source"].band == "HIGH" for e in cred_sup)
    notes: list[str] = []
    if cred_sup and cred_con:                                                    # rule 5: keep the conflict
        status = "DISPUTED"
        notes.append("Credible sources disagree; both sides are kept.")
    elif cred_con and not sup and (len({e["source"].group for e in cred_con}) >= 2
                                   or any(e["source"].band == "HIGH" and e["source"].is_primary for e in cred_con)):
        status = "FALSE"
        notes.append("Credible independent or primary evidence contradicts it.")
    elif claim.importance == "CRITICAL":                                         # rule 2 (and 3)
        if primary and len(groups) >= 2:
            status = "VERIFIED"
        elif primary and high:
            status = "PARTIALLY_VERIFIED"
            notes.append("Single authoritative primary source; not yet independently corroborated.")
        elif len(groups) >= 2:
            status = "PARTIALLY_VERIFIED"
            notes.append("Corroborated, but no primary evidence was found.")
        else:
            status = "UNVERIFIED"
    elif claim.importance == "IMPORTANT":                                        # rule 1 and rule 3
        if len(groups) >= 2:
            status = "VERIFIED"
        elif high:
            status = "VERIFIED"
            notes.append("Single highly authoritative source (limitation disclosed).")
        elif cred_sup:
            status = "PARTIALLY_VERIFIED"
            notes.append("Only one independent credible source.")
        else:
            status = "UNVERIFIED"
    else:
        status = "VERIFIED" if cred_sup else "PARTIALLY_VERIFIED" if sup else "UNVERIFIED"
    if claim.is_statistic and status in ("VERIFIED", "PARTIALLY_VERIFIED"):
        nums = _numbers(claim.statement)
        if nums and not any(nums <= _numbers(e["quote"]) for e in sup):
            status = "UNVERIFIED"
            notes.append("The figure does not match the figure in the quoted source text.")
    if claim.claim_type != "FACT" and status == "VERIFIED":                    # rule 4
        status = "PARTIALLY_VERIFIED"
        notes.append(f"This is a {claim.claim_type.lower()}, not an established fact: it is only confirmed that "
                     "a source said it.")
    if status == "UNVERIFIED":                                                   # rule 6 and §8.3
        why = "no supporting passage" if not sup else "supporting sources are not credible or independent enough"
        notes.append(f"Unverified: {why}. Options: research further, include it with a clear disclosure, or drop it.")
    if len(sup) > 1 and len({e["source"].group for e in sup}) == 1:
        notes.append("Several passages repeat one report; repetition is not independent corroboration.")
    if claim.dropped_quotes:
        notes.append(f"{claim.dropped_quotes} cited quote(s) were not found in the source and were ignored.")
    claim.status = status
    claim.explanation = " ".join(notes) or "Supported by credible, independent evidence."


def _dossier(topic: dict[str, Any], job_id: str, level: int, sources: list[Source], claims: list[Claim],
             questions: list[dict], out: dict[str, Any], inaccessible: list[str],
             plabels: dict[str, tuple[Source, str, str]]) -> tuple[dict[str, Any], dict[str, Any]]:
    by_index = dict(enumerate(claims))
    stats = []
    for s in out.get("statistics") or []:
        c = by_index.get(s.get("claim")) if isinstance(s, dict) and isinstance(s.get("claim"), int) else None
        if c and c.is_statistic:
            stats.append({"claim_id": c.claim_id, "figure": str(s.get("figure", "")), "unit": str(s.get("unit", "")),
                          "date": s.get("date"), "scope": str(s.get("scope", "")),
                          "definition": str(s.get("definition", "")), "status": c.status,
                          "sources": sorted({e["source"].source_id for e in c.evidence}),
                          "limitations": str(s.get("limitations", ""))})
    experts = []
    for e in out.get("expert_perspectives") or []:
        if isinstance(e, dict) and e.get("passage") in plabels:
            src, pid, _ = plabels[e["passage"]]
            experts.append({"who": str(e.get("who", "")), "view": str(e.get("view", "")), "source_id": src.source_id,
                            "passage_id": pid, "limitations": str(e.get("limitations", ""))})
    impact = []
    for p in out.get("india_and_global_impact") or []:
        if not isinstance(p, dict):
            continue
        refs = [by_index[i].claim_id for i in p.get("claims", []) if isinstance(i, int) and i in by_index]
        if refs:                                                  # only impact backed by a claim; never invented
            impact.append({"point": str(p.get("point", "")), "claim_ids": refs,
                           "mentions_india": bool(india_mentions(str(p.get("point", ""))))})
    answered = {q for c in claims for q in c.questions}
    contradictions = [str(x) for x in out.get("contradictions") or [] if str(x).strip()]
    contradictions += [f"{c.statement} ({c.status})" for c in claims if c.status in ("DISPUTED", "FALSE")]
    limitations = [f"Could not read: {u}" for u in inaccessible]
    limitations += [f"Unanswered question: {q['text']}" for i, q in enumerate(questions, 1) if i not in answered]
    limitations += [f"Unverified claim kept for your decision: {c.statement}" for c in claims if c.status == "UNVERIFIED"]
    limitations += [f"{s.publisher}: {', '.join(s.flags)}" for s in sources if s.flags]
    limitations += [f"{s.publisher}: credibility criteria not judged: {', '.join(s.missing)}" for s in sources
                    if s.missing]
    limitations += [str(g) for g in out.get("gaps") or [] if str(g).strip()]
    if not any(s.is_primary for s in sources):
        limitations.append("No primary source (official, research or the organisation itself) was examined.")
    complete = {
        "questions_addressed": len(answered) == len(questions),
        "critical_claims_resolved_or_listed": True,
        "primary_sources_examined": any(s.is_primary for s in sources),
        "contradictions_investigated": True,
        "limitations_documented": True,
        "unresolved_critical_claims": [c.claim_id for c in claims
                                       if c.importance == "CRITICAL" and c.status == "UNVERIFIED"],
    }
    summary = out.get("executive_summary") if isinstance(out.get("executive_summary"), dict) else {}
    story = out.get("storytelling_insights") if isinstance(out.get("storytelling_insights"), dict) else {}
    content = {
        "topic_overview": {"title_en": topic["title_en"], "title_hi": topic.get("title_hi"),
                           "trend_status": topic.get("trend_status"), "geographic_scope": ["IN", "GLOBAL"],
                           "research_date": now(), "depth_level": level, "job_id": job_id,
                           "source_languages": sorted({detect_language(s.text[:400]) for s in sources})},
        "executive_summary": {k: str(summary.get(k) or "unknown") for k in
                              ("what_happened", "why_it_matters", "known", "uncertain")},
        "key_facts_and_claims": [{"claim_id": c.claim_id, "statement": c.statement, "claim_type": c.claim_type,
                                  "status": c.status, "importance": c.importance, "is_statistic": c.is_statistic,
                                  "explanation": c.explanation, "evidence": [e["passage_id"] for e in c.evidence]}
                                 for c in claims],
        "evidence_and_citations": [{"source_id": s.source_id, "url": s.url, "publisher": s.publisher,
                                    "title": s.title, "published_at": s.published_at, "model": s.model,
                                    "is_primary": s.is_primary, "credibility_score": s.score, "band": s.band,
                                    "independence_group": s.group, "flags": s.flags,
                                    "passages": [{"passage_id": pid, "text": t} for pid, t in s.passages]}
                                   for s in sources],
        "statistics_and_data": stats,
        "contradictions_and_alternatives": contradictions,
        "expert_perspectives": experts,
        "india_and_global_impact": impact,
        "research_limitations": limitations,
        "storytelling_insights": {k: [str(x) for x in story.get(k, []) if str(x).strip()]
                                  for k in ("angles", "hooks", "questions", "visuals")},
        "completion": complete,
    }
    return content, complete


def _save(db: Database, job_id: str, sources: list[Source], claims: list[Claim], content: dict[str, Any],
          complete: dict[str, Any], correlation_id: str) -> str:
    req = db.one("SELECT request_id FROM research_jobs WHERE job_id = ?", (job_id,))
    prev = db.one("SELECT d.dossier_id, MAX(v.version_no) AS n FROM dossiers d JOIN research_jobs j ON j.job_id = d.job_id "
                  "JOIN dossier_versions v ON v.dossier_id = d.dossier_id WHERE j.request_id = ? "
                  "GROUP BY d.dossier_id", (req["request_id"],))
    version_id = new_id()
    with db.tx() as con:
        for s in sources:
            insert(con, "sources", {"source_id": s.source_id, "job_id": job_id, "url": s.url, "title": s.title,
                                    "publisher": s.publisher, "source_type": s.model, "is_primary": int(s.is_primary),
                                    "independence_group": s.group, "published_at": s.published_at,
                                    "retrieved_at": now(), "retrieval_status": s.status,
                                    "content_sha256": sha256_text(s.text), "flags_json": json.dumps(s.flags)})
            insert(con, "source_assessments", {"assessment_id": new_id(), "source_id": s.source_id, "model": s.model,
                                               "components_json": json.dumps({"missing": s.missing}),
                                               "score": s.score, "band": s.band,
                                               "warning_flags_json": json.dumps(s.flags), "created_at": now()})
            for pos, (pid, text) in enumerate(s.passages):
                insert(con, "source_passages", {"passage_id": pid, "source_id": s.source_id, "text": text,
                                                "position": pos})
        for c in claims:
            insert(con, "claims", {"claim_id": c.claim_id, "job_id": job_id, "statement": c.statement,
                                   "claim_type": c.claim_type, "status": c.status, "importance": c.importance,
                                   "is_statistic": int(c.is_statistic), "explanation": c.explanation,
                                   "created_at": now()})
            for e in c.evidence:
                insert(con, "claim_evidence", {"evidence_id": new_id(), "claim_id": c.claim_id,
                                               "source_id": e["source"].source_id, "passage_id": e["passage_id"],
                                               "direction": e["direction"], "quote": e["quote"]})
        dossier_id = prev["dossier_id"] if prev else new_id()
        if not prev:
            insert(con, "dossiers", {"dossier_id": dossier_id, "job_id": job_id, "created_at": now()})
        insert(con, "dossier_versions", {"version_id": version_id, "dossier_id": dossier_id,
                                         "version_no": (prev["n"] + 1) if prev else 1, "state": "DRAFT",
                                         "content_json": json.dumps(content, ensure_ascii=False),
                                         "checksum": checksum(content), "created_at": now()})
        transition(con, "dossier_versions", version_id, "SUBMITTED", actor_type="agent", actor_id=ACTOR,
                   correlation_id=correlation_id, reason="DOSSIER_SUBMISSION", extra={"submitted_at": now()})
        if not complete["questions_addressed"]:        # still goes to you, with the gaps listed
            transition(con, "research_jobs", job_id, "PARTIALLY_COMPLETED", actor_type="agent", actor_id=ACTOR,
                       correlation_id=correlation_id, reason="some questions unanswered")
        transition(con, "research_jobs", job_id, "AWAITING_HUMAN_REVIEW", actor_type="agent", actor_id=ACTOR,
                   correlation_id=correlation_id)
    return version_id


# ---------------------------------------------------------------- after review ----------------

def blocking_impact(db: Database, version_id: str) -> list[dict[str, Any]]:
    return db.all("SELECT * FROM dossier_impact_events WHERE version_id = ? AND blocking = 1 AND resolved_at IS NULL",
                  (version_id,))


def recheck_sources(db: Database, version_id: str, fetch: Callable[[str], str] = fetch_page) -> list[str]:
    """On-demand source check before reuse (doc 05 §9). A changed source behind a critical claim blocks handoff;
    the dossier itself is never rewritten."""
    content = json.loads(db.get("dossier_versions", "version_id", version_id)["content_json"])
    critical = {p for c in content["key_facts_and_claims"] if c["importance"] == "CRITICAL" for p in c["evidence"]}
    events = []
    for s in content["evidence_and_citations"]:
        row = db.one("SELECT content_sha256 FROM sources WHERE source_id = ?", (s["source_id"],))
        text = fetch(s["url"])
        if not text or not row or sha256_text(text) == row["content_sha256"]:
            continue
        lost = [p["passage_id"] for p in s["passages"] if _norm(p["text"])[:120] not in _norm(text)]
        is_blocking = any(pid in critical for pid in lost)
        kind = "CRITICAL_ISSUE" if is_blocking else "SIGNIFICANT_CORRECTION" if lost else "MINOR_UPDATE"
        with db.tx() as con:
            insert(con, "dossier_impact_events", {
                "event_id": new_id(), "version_id": version_id, "kind": kind,
                "details": f"{s['publisher']} changed; {len(lost)} quoted passage(s) no longer found.",
                "blocking": int(is_blocking), "created_at": now()})
        events.append(kind)
    return events


def resolve_impact(db: Database, event_id: str, resolution: str, actor_id: str) -> None:
    with db.tx() as con:
        con.execute("UPDATE dossier_impact_events SET resolved_at = ?, resolution = ? WHERE event_id = ? "
                    "AND resolved_at IS NULL", (now(), f"{resolution} (by {actor_id})", event_id))


def build_handoff(db: Database, version_id: str, *, approval_ref: str, approved_at: str) -> dict[str, Any]:
    """ApprovedDossierHandoff for Agent 4: only the exact approved version, never one with open blocking impact."""
    v = db.get("dossier_versions", "version_id", version_id)
    if v["state"] != "APPROVED":
        raise PermissionError("Only an approved dossier version can go to Agent 4.")
    content = json.loads(v["content_json"])
    if checksum(content) != v["checksum"]:
        raise ValueError("Dossier content does not match its checksum.")
    if blocking_impact(db, version_id):
        raise PermissionError("This dossier has an open source problem; resolve it before writing the script.")
    job = db.one("SELECT j.job_id, r.topic_id FROM dossiers d JOIN research_jobs j ON j.job_id = d.job_id "
                 "JOIN research_requests r ON r.request_id = j.request_id WHERE d.dossier_id = ?", (v["dossier_id"],))
    index = []
    for c in content["key_facts_and_claims"]:
        srcs = db.all("SELECT DISTINCT source_id FROM claim_evidence WHERE claim_id = ?", (c["claim_id"],))
        index.append({"claim_id": c["claim_id"], "passage_ids": c["evidence"],
                      "source_ids": [r["source_id"] for r in srcs]})
    handoff = {
        "handoff_id": new_id(), "research_job_id": job["job_id"], "topic_id": job["topic_id"],
        "dossier_id": v["dossier_id"], "dossier_version_id": version_id,
        "dossier_schema_version": DOSSIER_SCHEMA_VERSION, "content_checksum": v["checksum"],
        "human_approval_ref": approval_ref, "approved_at": approved_at, "impact_check_at": now(),
        "impact_status": "CLEAR", "dossier_payload_reference": ref_uri("dossier_version", version_id),
        "claim_ids": [c["claim_id"] for c in content["key_facts_and_claims"]],
        "evidence_reference_index": index,
        "limitations": content["research_limitations"] or ["none recorded"],
    }
    contracts.validate("ApprovedDossierHandoff", handoff)
    return handoff


def as_text(content: dict[str, Any]) -> str:
    """Human-readable dossier with the same stable IDs as the stored version."""
    o, es = content["topic_overview"], content["executive_summary"]
    lines = [f"# {o['title_en']}", f"Depth level {o['depth_level']} | job {o['job_id'][:8]}", "",
             "## 2. Executive summary", f"What happened: {es['what_happened']}",
             f"Why it matters: {es['why_it_matters']}", f"Known: {es['known']}", f"Uncertain: {es['uncertain']}", "",
             "## 3. Key facts and claims"]
    for c in content["key_facts_and_claims"]:
        lines.append(f"- [{c['claim_id'][:8]}] {c['status']} {c['claim_type'].lower()} ({c['importance'].lower()}): "
                     f"{c['statement']}")
        lines.append(f"  {c['explanation']}")
    lines += ["", "## 4. Evidence and citations"]
    for s in content["evidence_and_citations"]:
        lines.append(f"- [{s['source_id'][:8]}] {s['publisher']} | {s['band']} ({s['credibility_score']}) | "
                     f"{'primary' if s['is_primary'] else 'secondary'} | {s['url']}")
    for title, key in (("5. Statistics and data", "statistics_and_data"),
                       ("6. Contradictions and alternatives", "contradictions_and_alternatives"),
                       ("7. Expert perspectives", "expert_perspectives"),
                       ("8. India and global impact", "india_and_global_impact"),
                       ("9. Research limitations", "research_limitations")):
        items = content[key]
        lines += ["", f"## {title}"] + ([f"- {x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)}"
                                         for x in items] or ["- none"])
    lines += ["", "## 10. Storytelling insights"]
    for k, v in content["storytelling_insights"].items():
        lines.append(f"- {k}: {'; '.join(v) or 'none'}")
    return "\n".join(lines)
