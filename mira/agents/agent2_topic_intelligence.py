"""Agent 2: Topic Intelligence (blueprint doc 04).

Turns Agent 1's TrendCandidateBatch into a TopicShortlist of at most five topics
(fewer when quality isn't met). The model writes the editorial judgement and the
six qualitative scores; code computes trend momentum, India relevance and
timeliness, the weighted total, eligibility, duplicates and diversity.
Gate G1 (your pick) happens in the orchestrator. Agent 2 never decides for you.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Callable

from .. import contracts
from ..db import Database, insert, transition
from ..llm import LLMError, ModelGateway, Prompt
from ..retry import ClassifiedError, FailureClass
from ..safety import DATA_RULE, fence, sensitive_flags
from ..util import checksum, new_id, now, utc_now
from .agent1_trend_research import similarity

log = logging.getLogger(__name__)
ACTOR = "agent2"
SCORING_MODEL_VERSION = "a2-score-1.0"
# Blueprint weights (percent). Sum = 100.
WEIGHTS = {"trend_momentum": 15, "audience_relevance": 15, "storytelling_potential": 15, "novelty": 15,
           "educational_value": 10, "india_relevance": 10, "evidence_readiness": 10, "visual_potential": 5,
           "timeliness": 5}
MODEL_CRITERIA = ("audience_relevance", "storytelling_potential", "novelty", "educational_value",
                  "evidence_readiness", "visual_potential")
MAX_TOPICS, MAX_TO_MODEL, QUALITY_FLOOR, DUPLICATE_DAYS = 5, 30, 45.0, 14
BATCH_SIZE = 5              # candidates per model call: short answers fail less, and one failure loses only one batch
HARD_FLAGS = {"RUMOUR_ONLY", "ADVERTISING", "HARMFUL", "NO_CLEAR_STORY", "PRIVATE_PERSON",
              "COMMON_STORY"}

_S = {"type": "STRING"}
_LIST = {"type": "ARRAY", "items": _S}


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "OBJECT", "properties": props, "required": list(props)}


SCHEMA = _obj({"evaluations": {"type": "ARRAY", "items": _obj({
    "index": {"type": "INTEGER"},
    **{k: _S for k in ("title_en", "topic_summary", "why_now", "audience_value", "recommended_angle",
                       "storytelling_potential", "educational_value", "evidence_readiness")},
    "risks_and_unknowns": _LIST, "suggested_research_questions": _LIST, "format_recommendation": _S,
    "scores": _obj({c: _obj({"score": {"type": "NUMBER", "nullable": True}, "reason": _S}) for c in MODEL_CRITERIA}),
    "hard_flags": _LIST})}})

PROMPT = Prompt("agent2.evaluate", "1.3", "Score and brief trend candidates for a creator's video topics", """\
You help an Indian creator who makes short reels and longer YouTube videos about {niche}.
{data_rule}

Candidates (index, category, trend status, India signal, sources, headline, summary):
{candidates}

The creator wants bold, surprising, idea-driven topics, not routine news. For audience_relevance,
storytelling_potential and novelty: give 8 to 10 only to a candidate that would make someone stop scrolling (a
surprising finding, a big question about the future, or an idea that changes how a viewer works, learns or lives).
Give 0 to 4 to routine news: launches, funding, deals, hiring or layoff figures, lawsuits, policy updates and
company announcements. Uniqueness matters most: score novelty low when the story is one that every outlet and creator
is already repeating (AI taking jobs, a new model or app, AI in classrooms in general), and high only when most
viewers would not have heard of it and would want to tell a friend. Add the hard flag COMMON_STORY to a story that is only the usual talk about AI taking
or changing jobs and hiring, or a routine launch, funding round, deal, lawsuit or policy update. In "recommended_angle", lead with the bold idea, without exaggerating what the text says.

For EACH candidate return one JSON object. Use plain, everyday English. Do not invent facts that are not in
the candidate text; say "unknown" when you can't tell. Keys:
"index": the candidate index,
"title_en": a short plain English title,
"topic_summary": what happened, in one or two sentences,
"why_now": why it matters now,
"audience_value": why the audience should care,
"recommended_angle": the strongest educational angle,
"storytelling_potential", "educational_value", "evidence_readiness": one sentence each,
"risks_and_unknowns": list of things that could make a video misleading or incomplete,
"suggested_research_questions": list of 2 to 5 questions the fact-checker should answer,
"format_recommendation": one of "SHORT", "DOCUMENTARY", "BOTH", "UNDECIDED",
"scores": an object with keys {criteria}; each value is {{"score": 0-10 or null if you can't judge,
"reason": one sentence}},
"hard_flags": list using only these words when they apply: {flags}.
Return JSON only: {{"evaluations": [ ... ]}}.
""", SCHEMA)


def _validate(raw: Any) -> list[dict[str, Any]]:
    items = raw.get("evaluations") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise LLMError("Agent 2 expected a list of evaluations.")
    out = []
    for ev in items:
        if not isinstance(ev, dict) or not isinstance(ev.get("index"), int):
            continue
        scores = ev.get("scores") if isinstance(ev.get("scores"), dict) else {}
        clean: dict[str, Any] = {}
        for c in MODEL_CRITERIA:
            s = scores.get(c) if isinstance(scores.get(c), dict) else {}
            val = s.get("score")
            val = None if val is None else min(max(float(val), 0.0), 10.0) if isinstance(val, (int, float)) else None
            clean[c] = {"score": val, "reason": str(s.get("reason") or "").strip() or "no reason given"}
        ev["scores"] = clean
        ev["hard_flags"] = sorted({f for f in ev.get("hard_flags") or [] if f in HARD_FLAGS})
        out.append(ev)
    if items and not out:
        raise LLMError("Agent 2 output had no usable evaluations.")
    return out


def _text(value: Any, fallback: str) -> str:
    text = str(value or "").strip()
    return text if text else fallback


def _computed(cand: dict[str, Any], trend_score: float) -> dict[str, dict[str, Any]]:
    india = {"HIGH": 10, "MODERATE": 7, "LOW": 3, "NONE": 0}.get(cand["india_relevance_signal"])
    momentum = {"BREAKING": 10, "RISING": 8, "EMERGING": 6, "SUSTAINED": 5, "DECLINING": 2}.get(cand["trend_status"])
    if momentum is not None:
        momentum = round(min(10.0, 0.5 * momentum + 0.05 * trend_score), 1)
    timeliness = None
    if cand.get("published_at"):
        age_h = (utc_now() - datetime.fromisoformat(cand["published_at"].replace("Z", "+00:00"))).total_seconds() / 3600
        if age_h >= -24:                                            # further ahead is a wrong date: unknown
            timeliness = round(min(10.0, max(0.0, 10 - age_h / 7.2)), 1)  # 0h -> 10, 72h -> 0
    return {
        "trend_momentum": {"score": momentum, "reason": f"{cand['trend_status']}; trend score {trend_score:.0f}/100"
                           if momentum is not None else "not enough data to judge momentum"},
        "india_relevance": {"score": india, "reason": cand["india_relevance_explanation"]},
        "timeliness": {"score": timeliness, "reason": f"published {cand['published_at']}" if timeliness is not None
                       else "no publish date"},
    }


def score(scores: dict[str, dict[str, Any]]) -> tuple[float, float, dict[str, Any]]:
    """Weighted total out of 100, normalised over the criteria that could be judged. UNKNOWN scores 0 in the
    breakdown but is left out of the total, and lowers coverage instead."""
    breakdown, have, total = {}, 0, 0.0
    for c, w in WEIGHTS.items():
        s = scores[c]
        if s["score"] is None:
            breakdown[c] = {"score": 0, "weight": w / 100, "reason": f"UNKNOWN: {s['reason']}"}
        else:
            breakdown[c] = {"score": s["score"], "weight": w / 100, "reason": s["reason"]}
            have += w
            total += s["score"] * w
    value = round(total / have * 10, 1) if have else 0.0
    return value, have / 100, breakdown


def run(db: Database, gateway: ModelGateway, batch: dict[str, Any], *, niche: str, workflow_id: str,
        trend_scores: dict[str, float] | None = None,
        readable: Callable[[dict[str, Any]], bool] | None = None) -> dict[str, Any]:
    contracts.validate("TrendCandidateBatch", batch)
    trend_scores = trend_scores or {}
    shortlist_id = new_id()
    with db.tx() as con:
        con.execute("INSERT OR IGNORE INTO a2_scoring_models VALUES (?,?,?)",
                    (SCORING_MODEL_VERSION, json.dumps(WEIGHTS), now()))
    cands = batch["candidate_records"]
    recent = db.all("SELECT title_en FROM a2_shortlist_items WHERE created_at >= datetime('now', ?)",
                    (f"-{DUPLICATE_DAYS} days",))
    evaluations: list[tuple[dict[str, Any], dict[str, Any] | None, str | None]] = []
    eligible = []
    for c in cands:
        reason = None
        if c["source_count"] == 1 and any("looks like instructions" in lim for lim in c["limitations"]):
            reason = "only source looks like an instruction, not news"
        elif any(similarity(c["headline_original"], r["title_en"]) >= 0.6 for r in recent):
            reason = f"already shortlisted in the last {DUPLICATE_DAYS} days"
        if reason:
            evaluations.append((c, None, reason))
        else:
            eligible.append(c)
    eligible.sort(key=lambda c: trend_scores.get(c["candidate_id"], 0), reverse=True)
    to_model, overflow = eligible[:MAX_TO_MODEL], eligible[MAX_TO_MODEL:]
    for c in overflow:
        evaluations.append((c, None, f"lower trend score than the top {MAX_TO_MODEL}"))

    model_out: dict[int, dict[str, Any]] = {}
    failed: list[Exception] = []
    for start in range(0, len(to_model), BATCH_SIZE):
        batch_in = to_model[start:start + BATCH_SIZE]
        listing = "\n".join(
            f"{i}: {c['topic_category']} | {c['trend_status']} | India {c['india_relevance_signal']} | "
            f"{c['source_count']} sources | " + fence("headline", c["headline_original"]) + " | "
            + fence("summary", c["summary"][:300]) for i, c in enumerate(batch_in))
        try:
            result = gateway.run(PROMPT, workflow_id=workflow_id, temperature=0.3, validate=_validate,
                                 niche=niche, data_rule=DATA_RULE, candidates=listing,
                                 criteria=", ".join(MODEL_CRITERIA), flags=", ".join(sorted(HARD_FLAGS)))
        except ClassifiedError as exc:
            if exc.failure in (FailureClass.PERMISSION, FailureClass.QUOTA_EXHAUSTED):
                raise
            log.warning("Scoring candidates %d-%d failed: %s", start + 1, start + len(batch_in), str(exc)[:200])
            failed.append(exc)
            continue
        model_out.update({start + ev["index"]: ev for ev in result if 0 <= ev["index"] < len(batch_in)})
    if failed and not model_out:
        raise failed[-1]

    scored = []
    for i, c in enumerate(to_model):
        ev = model_out.get(i)
        if ev is None:
            evaluations.append((c, None, "the model gave no evaluation"))
            continue
        if ev["hard_flags"]:
            evaluations.append((c, ev, "hard flag: " + ", ".join(ev["hard_flags"])))
            continue
        all_scores = {**ev["scores"], **_computed(c, trend_scores.get(c["candidate_id"], 50.0))}
        total, coverage, breakdown = score(all_scores)
        ev.update(score_total=total, coverage=coverage, breakdown=breakdown)
        if total < QUALITY_FLOOR:
            evaluations.append((c, ev, f"score {total} is below the quality floor {QUALITY_FLOOR}"))
            continue
        scored.append((c, ev))
        evaluations.append((c, ev, None))

    # Diversity: avoid near-identical topics and more than two from one category. Explain any reordering.
    scored.sort(key=lambda p: p[1]["score_total"], reverse=True)
    picked: list[tuple[dict, dict]] = []
    diversity_notes: list[str] = []
    excluded: list[str] = []
    mixed = len({c["topic_category"] for c, _ in scored}) > 1
    for c, ev in scored:
        twin = next((p for p in picked if similarity(ev.get("title_en", ""), p[1].get("title_en", "")) >= 0.5), None)
        same_cat = sum(1 for p in picked if p[0]["topic_category"] == c["topic_category"])
        if twin:
            excluded.append(f"{_text(ev.get('title_en'), c['headline_original'])}: too close to "
                            f"'{twin[1].get('title_en')}'")
            continue
        if len(picked) >= MAX_TOPICS:
            break
        if readable and not readable(c):
            excluded.append(f"{_text(ev.get('title_en'), c['headline_original'])}: no page about it could be read")
            ev["unreadable"] = True
            continue
        if mixed and same_cat >= 2:
            ev["diversity_penalty"] = True
            diversity_notes.append(f"'{ev.get('title_en')}' moved down: already two {c['topic_category']} topics.")
            continue
        picked.append((c, ev))
    for c, ev in scored:
        if ev.get("diversity_penalty") and not ev.get("unreadable") and len(picked) < MAX_TOPICS:
            picked.append((c, ev))
    picked = picked[:MAX_TOPICS]
    if not diversity_notes:
        diversity_notes.append("No reordering for diversity was needed.")
    for c, ev, why in evaluations:
        if why:
            excluded.append(f"{c['headline_original'][:120]}: {why}")

    topics = []
    for rank, (c, ev) in enumerate(picked, start=1):
        risks = [str(r) for r in ev.get("risks_and_unknowns") or [] if str(r).strip()]
        risks += [f"Sensitive topic ({f}): handle with extra care." for f in sensitive_flags(
            f"{c['headline_original']} {c['summary']}")]
        risks += c["limitations"]
        questions = [str(q) for q in ev.get("suggested_research_questions") or [] if str(q).strip()][:5]
        topics.append({
            "topic_id": new_id(), "rank": rank,
            "title_en": _text(ev.get("title_en"), c.get("headline_en") or c["headline_original"]),
            "title_hi": c.get("headline_hi"),                     # never translated or made up
            "topic_summary": _text(ev.get("topic_summary"), c["summary"]),
            "why_now": _text(ev.get("why_now"), "unknown"),
            "audience_value": _text(ev.get("audience_value"), "unknown"),
            "trend_status": c["trend_status"],
            "trend_evidence_summary": "; ".join(s["explanation"] for s in c["trend_signals"][:3]) or "no signals",
            "india_relevance": c["india_relevance_signal"],
            "india_relevance_explanation": c["india_relevance_explanation"],
            "recommended_angle": _text(ev.get("recommended_angle"), "unknown"),
            "storytelling_potential": _text(ev.get("storytelling_potential"), "unknown"),
            "educational_value": _text(ev.get("educational_value"), "unknown"),
            "evidence_readiness": _text(ev.get("evidence_readiness"), "unknown"),
            "format_recommendation": ev.get("format_recommendation") if ev.get("format_recommendation") in
            ("SHORT", "DOCUMENTARY", "BOTH", "UNDECIDED") else "UNDECIDED",
            "score_total": ev["score_total"], "score_breakdown": ev["breakdown"],
            "risks_and_unknowns": risks or ["none found yet"],
            "source_references": [{"candidate_id": c["candidate_id"], "source_id": s["source_id"],
                                   "url": s["original_url"]} for s in c["source_records"]],
            "suggested_research_questions": questions or [f"What exactly happened: {c['headline_original'][:150]}?"],
        })
    limitations = list(batch["partial_collection_flags"])
    if batch["collection_status"] != "COMPLETED":
        limitations.append(f"Trend collection was {batch['collection_status'].lower()}.")
    if len(topics) < MAX_TOPICS:
        limitations.append(f"Only {len(topics)} topic(s) met the quality bar.")
    shortlist = {
        "shortlist_id": shortlist_id, "correlation_id": batch["correlation_id"], "created_at": now(),
        "schema_version": "1.0", "scoring_model_version": SCORING_MODEL_VERSION,
        "candidates_evaluated": len(cands), "recommended_topics": topics, "diversity_notes": diversity_notes,
        "excluded_topic_summary": excluded[:50], "collection_limitations": limitations,
    }
    contracts.validate("TopicShortlist", shortlist)
    _save(db, shortlist, batch["batch_id"], workflow_id, evaluations)
    return shortlist


def _save(db: Database, shortlist: dict[str, Any], batch_id: str, workflow_id: str,
          evaluations: list[tuple[dict, dict | None, str | None]]) -> None:
    sid = shortlist["shortlist_id"]
    with db.tx() as con:
        insert(con, "a2_shortlists", {"shortlist_id": sid, "workflow_id": workflow_id, "batch_id": batch_id,
                                      "state": "DRAFT", "scoring_model_version": SCORING_MODEL_VERSION,
                                      "payload_json": json.dumps(shortlist, ensure_ascii=False),
                                      "checksum": checksum(shortlist), "created_at": now(), "updated_at": now()})
        for c, ev, why in evaluations:
            insert(con, "a2_topic_evaluations", {
                "evaluation_id": new_id(), "shortlist_id": sid, "candidate_id": c["candidate_id"],
                "scoring_model_version": SCORING_MODEL_VERSION,
                "scores_json": json.dumps((ev or {}).get("breakdown") or (ev or {}).get("scores") or {}),
                "score_total": (ev or {}).get("score_total"), "coverage": (ev or {}).get("coverage", 0.0),
                "eligible": int(why is None), "exclusion_reason": why, "created_at": now()})
        for t in shortlist["recommended_topics"]:
            insert(con, "a2_shortlist_items", {"topic_id": t["topic_id"], "shortlist_id": sid, "rank": t["rank"],
                                               "title_en": t["title_en"], "title_hi": t["title_hi"],
                                               "item_json": json.dumps(t, ensure_ascii=False),
                                               "checksum": checksum(t), "state": "PROPOSED", "created_at": now()})
        transition(con, "a2_shortlists", sid, "READY_FOR_HUMAN_REVIEW", actor_type="agent", actor_id=ACTOR,
                   correlation_id=shortlist["correlation_id"], reason="SHORTLIST_READY")
