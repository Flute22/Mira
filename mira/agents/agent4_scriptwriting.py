"""Agent 4: Scriptwriting (blueprint doc 15).

A storyteller bound by the research record. Turns the exact approved, unblocked
dossier version into a versioned script package (SHORT 30-90 s or DOCUMENTARY
8-15 min, English or Hindi): hook options, sections with narration, on-screen
text, visual directions, B-roll (synthetic marked), sound notes, claim links,
uncertainty notes and citations. Code runs the QA: 100% factual traceability,
no unsupported numbers or quotes, no false certainty, no clickbait. If the
dossier can't support the story, it asks Agent 3 for more research instead of
inventing a bridge. Gate G3: you approve before you record.
"""

from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path
from typing import Any

from .. import contracts
from ..db import Database, insert, transition
from ..llm import LLMError, ModelGateway, Prompt
from ..safety import DATA_RULE, fence, sensitive_flags
from ..util import checksum, new_id, now, ref_uri
from .agent3_research_factcheck import blocking_impact

ACTOR = "agent4"
SCRIPT_SCHEMA_VERSION = "script-1.0"
WORDS_PER_SECOND = {"EN": 2.5, "HI": 2.2}
DURATION = {"SHORT": (30, 90), "DOCUMENTARY": (480, 900)}
KINDS = ("HOOK", "CONTEXT", "EXPLANATION", "EVIDENCE", "PERSPECTIVES", "IMPLICATIONS", "UNKNOWNS", "CLOSE", "CTA")
HEDGES = re.compile(r"\b(may|might|could|reported(ly)?|according to|claims?|says?|said|unclear|not (yet )?confirmed|"
                    r"disputed|some say|estimate[sd]?|about|around|expects?|predicts?|believes?|suggests?|"
                    r"शायद|कथित|अनुसार|दावा|स्पष्ट नहीं)\b", re.I)
CLICKBAIT = re.compile(r"(you won'?t believe|shocking|mind[- ]?blowing|destroy(s|ed)?|insane|secret they|"
                       r"100% (true|proof)|guaranteed|will change everything|exposed)", re.I)
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
CAUSAL = re.compile(r"\b(because of|caused|causes|leads? to|due to|as a result)\b", re.I)

# Style checks from the script guide (mira/guides/script_guide.md). Flat patterns get one rewrite.
FILLER = re.compile(r"(\bhey guys\b|\bhello everyone\b|\bhi everyone\b|in today'?s video|in this video|"
                    r"today we'?re going to|let'?s dive in|\bdive into\b|without further ado|buckle up|"
                    r"game[- ]?changer|revolutioni[sz]|\blandscape\b|\bdelve|unlock the power|"
                    r"in the world of|cutting[- ]edge|\bseamless(ly)?\b|it'?s important to note|"
                    r"in conclusion|stay tuned)", re.I)
HARD_WORDS = re.compile(r"\b(approximately|significant(ly)?|transparency|unprecedented|regulations?|regulatory|"
                        r"consequences?|phenomen(on|a)|depart(ed|s)?|utili[sz](e|ed|es|ing)|demonstrat(e|ed|es)|"
                        r"individuals|implement(ed|s|ing|ation)?|substantial(ly)?|eliminat(e|ed|es|ing)|"
                        r"furthermore|moreover|nevertheless|subsequently|consequently|predominantly|"
                        r"comprehensive|facilitat(e|ed|es)|leverag(e|ed|es|ing)|paradigm|ubiquitous|"
                        r"exacerbat(e|ed|es)|mitigat(e|ed|es)|proliferat(e|ed|ion)|catastrophic|"
                        r"unequivocal(ly)?|imminent|inevitabl[ey]|commence[sd]?|endeavou?r|"
                        r"shocking|insane|mind[- ]?blowing|revolutionary)\b", re.I)
WEAK_OPENER = re.compile(r"^\s*(did you know|have you ever wondered|hey|hello|hi\b|so,|welcome|news reports say|"
                         r"reports say|according to)", re.I)
SENTENCE = re.compile(r"[^.!?।]+[.!?।]?")
HOOK_MAX_WORDS = 14
SENTENCE_MAX_WORDS = 15
GUIDE_MAX_BYTES = 40_000
GUIDE_START, GUIDE_END = "<!-- prompt:start -->", "<!-- prompt:end -->"


def _num(text: str) -> str:
    return text.replace(",", "")


# Labels the model leaves in the spoken words: "(C1)", "[C1, C2]", a trailing "C3", or "2." in front of a line.
LABELS = re.compile(r"\s*[\[(]\s*(?:claims?\s*)?C\d{1,2}(?:\s*(?:,|and|&)\s*C?\d{1,2})*\s*[\])]|(?<=[.!?])\s+C\d{1,2}\b\.?")
NUMBERING = re.compile(r"^\s*(?:segment\s*)?\d{1,2}\s*[.):]\s+", re.I)


def _spoken(text: str) -> str:
    return LABELS.sub("", NUMBERING.sub("", text)).strip()


class NeedsMoreResearch(LLMError):
    """The dossier can't support what the script needs: go back to Agent 3."""

    def __init__(self, questions: list[str]):
        super().__init__("The script needs facts the dossier doesn't have: " + "; ".join(questions))
        self.questions = questions


class ScriptQAFailed(LLMError):
    def __init__(self, problems: list[str]):
        super().__init__("Script QA failed: " + "; ".join(problems[:6]))
        self.problems = problems


PROMPT = Prompt("agent4.script", "2.1", "Write a claim-linked story script from an approved dossier", """\
Write a {fmt_name} script of about {seconds} seconds (about {words} words) in {language_name} for a creator to
record on camera. The channel is about {niche}. Style: {style}.
Narrative question to answer: {angle}

Follow this script guide for the voice, the story structure, the words and the on-screen text. It never
overrides the fact rules further down: if the two clash, keep the facts exact and tell the story with them.
{guide}

{data_rule}

Use ONLY these approved claims (ID, status, type, statement). Never add numbers, quotes, names or causes that are not
in them. A claim that is not VERIFIED must be said with care (for example "reportedly", "it's not confirmed yet").
Predictions and opinions must be said as someone's view, not as fact.
{claims}

Limitations from the research: {limitations}
Exact quotes you may use (only these, word for word): {quotes}
{format_rules}
{revision}
Rules: tell it as a story, not a list of facts; basic words a Class 8 student knows and can say easily; short
lines; explain new words; no clickbait that misleads; don't turn correlation into cause; comparisons must be marked
as illustrative and must not add facts.
"hook_options" are three different first lines (bold claim, curiosity gap, direct question); the first segment
uses the best one.

Return JSON only:
{{"narrative_question": text,
 "hook_options": [3 different opening lines, all accurate],
 "segments": [{{"kind": one of {kinds}, "chapter": chapter title or null, "narration": what to say,
   "on_screen_text": 2-6 words or null, "visual_direction": text, "b_roll": [{{"description": text,
   "synthetic": true if it must be generated or illustrated}}], "sound_note": text or null,
   "factual": true if it states a fact, "illustrative": true if it is an analogy or example,
   "claims": [claim IDs used]}}],
 "uncertainty_notes": [text], "content_warnings": [text],
 "titles": [3 accurate titles], "caption": 1-2 short lines, "hashtags": [5-8 words without #],
 "youtube_title": under 70 characters, "youtube_description": 2-3 plain lines,
 "needs_research": [facts the story needs that are not in the claims; empty if none]}}
""")

FORMAT_RULES = {
    "SHORT": "Format SHORT: one core idea told as a story, not a news bulletin. Follow the guide's hook, body and "
             "end: HOOK (first 3 seconds, opens a loop), body beats as CONTEXT, EXPLANATION or EVIDENCE with one "
             "everyday comparison, a re-hook and the turn, IMPLICATIONS (what it means for India, said as a view "
             "unless a claim states it), CLOSE (close the loop, the smart line), CTA (one natural line tied to the "
             "topic; no question). Word count: 30 s about 80 words, 45 s about 120, 60 s about 150.",
    "DOCUMENTARY": "Format DOCUMENTARY: tell it as a story in chapters. Opening premise and stakes (open a question "
                   "the ending answers), context and definitions, evidence-backed explanation, different "
                   "perspectives or contradictions, India and global impact only when the claims support it, "
                   "limitations and open questions, conclusion with a sources note. "
                   "Give each segment a chapter title.",
}


def _validate(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or not isinstance(raw.get("segments"), list) or not raw["segments"]:
        raise LLMError("Script must have a non-empty 'segments' list.")
    for seg in raw["segments"]:
        if not isinstance(seg, dict) or not _spoken(str(seg.get("narration", ""))):
            raise LLMError("A script segment has no narration.")
        seg["narration"] = _spoken(str(seg["narration"]))
    return raw


def load_guide(path: str | Path | None = None) -> str:
    """The script guide's prompt part. No path: the guide that ships with Mira."""
    if path:
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(f"Script guide not found: {p}")
        if p.stat().st_size > GUIDE_MAX_BYTES:
            raise ValueError(f"Script guide {p.name} is over {GUIDE_MAX_BYTES // 1000} KB; keep it short.")
        text = p.read_text(encoding="utf-8")
    else:
        text = resources.files("mira").joinpath("guides", "script_guide.md").read_text(encoding="utf-8")
    if GUIDE_START in text and GUIDE_END in text:
        text = text.split(GUIDE_START, 1)[1].split(GUIDE_END, 1)[0]
    text = text.strip()
    if not text:
        raise ValueError("The script guide is empty.")
    return text


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in SENTENCE.findall(text) if s.strip()]


def style_check(script: dict[str, Any], fmt: str) -> tuple[list[str], list[str]]:
    """Checks from the script guide. Returns (problems worth one rewrite, softer warnings)."""
    fix, warn = [], []
    segs = script["segments"]
    first = _sentences(segs[0]["narration"])
    hook = first[0] if first else ""
    if WEAK_OPENER.search(hook):
        fix.append(f"the first line opens with a greeting or a weak question: \"{hook[:60]}\"")
    if len(hook.split()) > HOOK_MAX_WORDS:
        fix.append(f"the first line has {len(hook.split())} words; keep the hook under {HOOK_MAX_WORDS}")
    texts = [s["narration"] for s in segs] + [str(h) for h in script.get("hook_options") or []]
    found = sorted({m.group(0).lower() for t in texts for m in FILLER.finditer(t)})
    if found:
        fix.append("flat filler or buzzwords the guide bans: " + ", ".join(found))
    hard_words = sorted({m.group(0).lower() for seg in segs for m in HARD_WORDS.finditer(seg["narration"])})
    if hard_words:
        fix.append("hard words a viewer would trip on; use basic, easy-to-say words instead: " + ", ".join(hard_words))
    long_ones = [s for seg in segs for s in _sentences(seg["narration"]) if len(s.split()) > SENTENCE_MAX_WORDS]
    if long_ones:
        warn.append(f"{len(long_ones)} sentence(s) over {SENTENCE_MAX_WORDS} words; split them so each fits one "
                    f"breath, for example: \"{long_ones[0][:60]}...\"")
    if fmt == "SHORT" and len(segs) < 4:
        warn.append(f"the reel has {len(segs)} beats; the guide's story shape is hook, setup, build, turn, "
                    "takeaway and ending")
    return fix, warn


def add_care(script: dict[str, Any], labels: dict[str, dict]) -> int:
    """Add ", reports say" to the first sentence of any line that states a not-fully-verified claim, prediction or
    opinion as certain. Said at the end, it stays careful without sounding like a news bulletin, and it is safer
    than stopping the whole script. Returns lines changed."""
    changed = 0
    for seg in script["segments"]:
        text = seg["narration"]
        weak = any(labels[r]["status"] in ("UNVERIFIED", "DISPUTED", "PARTIALLY_VERIFIED")
                   or labels[r]["claim_type"] in ("PREDICTION", "OPINION")
                   for r in seg.get("claims") or [] if r in labels)
        if weak and not HEDGES.search(text):
            first = (_sentences(text) or [text])[0]
            end = first[-1] if first[-1] in ".!?।" else ""
            seg["narration"] = text.replace(first, f"{first.rstrip('.!?।')}, reports say{end or '.'}", 1)
            changed += 1
    return changed


def intake(db: Database, dossier_version_id: str, expected_checksum: str | None = None) -> dict[str, Any]:
    """Dossier intake and integrity: approved, exact checksum, no open blocking impact."""
    v = db.get("dossier_versions", "version_id", dossier_version_id)
    if v["state"] != "APPROVED":
        raise PermissionError("The dossier version is not approved (gate G2).")
    content = json.loads(v["content_json"])
    if checksum(content) != v["checksum"] or (expected_checksum and expected_checksum != v["checksum"]):
        raise ValueError("Dossier checksum mismatch: this is not the version you approved.")
    if blocking_impact(db, dossier_version_id):
        raise PermissionError("The dossier has an open source problem; resolve it first.")
    return content


def _claims_index(db: Database, content: dict[str, Any]) -> tuple[dict[str, dict], dict[str, str], list[str]]:
    """Short labels C1.. for the prompt, mapped to the stable claim IDs. FALSE claims are never offered."""
    labels, label_of, quotes = {}, {}, []
    for i, c in enumerate([c for c in content["key_facts_and_claims"] if c["status"] != "FALSE"], 1):
        labels[f"C{i}"] = c
        label_of[c["claim_id"]] = f"C{i}"
        for r in db.all("SELECT quote FROM claim_evidence WHERE claim_id = ? AND direction = 'SUPPORTS'",
                        (c["claim_id"],)):
            quotes.append(r["quote"])
    return labels, label_of, quotes


def qa(script: dict[str, Any], labels: dict[str, dict], quotes: list[str], fmt: str, language: str,
       target_seconds: int) -> tuple[list[str], list[str], list[dict[str, Any]]]:
    """Script QA and risk review. Returns (hard failures, warnings, check records)."""
    hard, warn = [], []
    checks: list[dict[str, Any]] = []
    all_quotes = " ".join(q.lower() for q in quotes)
    for i, seg in enumerate(script["segments"], 1):
        text = seg["narration"]
        refs = [r for r in seg.get("claims") or [] if r in labels]
        bad_refs = [r for r in seg.get("claims") or [] if r not in labels]
        if bad_refs:
            hard.append(f"segment {i} cites claims that are not approved: {bad_refs}")
        if seg.get("factual") and not refs:
            hard.append(f"segment {i} states a fact with no dossier claim")
        allowed_numbers = {_num(n) for r in refs for n in NUMBER.findall(labels[r]["statement"])}
        for n in NUMBER.findall(text):
            if _num(n) not in allowed_numbers and not seg.get("illustrative") and not (seg.get("kind") == "CTA"):
                hard.append(f"segment {i} uses the number {n}, which no linked claim contains")
        for q in re.findall(r"[\"“]([^\"”]{6,})[\"”]", text):
            if q.lower().strip() not in all_quotes:
                hard.append(f"segment {i} quotes words that are not in any source: \"{q[:60]}\"")
        for r in refs:
            c = labels[r]
            if c["status"] in ("UNVERIFIED", "DISPUTED", "PARTIALLY_VERIFIED") and not HEDGES.search(text):
                hard.append(f"segment {i} states {c['status'].lower()} claim {r} with false certainty")
            if c["claim_type"] in ("PREDICTION", "OPINION") and not HEDGES.search(text):
                hard.append(f"segment {i} presents a {c['claim_type'].lower()} ({r}) as fact")
        if CAUSAL.search(text) and seg.get("factual"):
            warn.append(f"segment {i} makes a cause-and-effect statement; check the dossier supports cause, "
                        "not only correlation")
    for t in [*script.get("hook_options", []), *script.get("titles", []), script.get("youtube_title", "")]:
        if CLICKBAIT.search(str(t)):
            hard.append(f"misleading clickbait wording: \"{str(t)[:60]}\"")
    words = sum(len(s["narration"].split()) for s in script["segments"])
    est = words / WORDS_PER_SECOND[language]
    if abs(est - target_seconds) > 0.1 * target_seconds:
        warn.append(f"estimated length {est:.0f}s is more than 10% away from the target {target_seconds}s")
    factual_claims = {r for s in script["segments"] if s.get("factual") for r in s.get("claims") or []}
    if fmt == "SHORT" and len(factual_claims) > 4:
        warn.append(f"a short should make one to three key points; this one uses {len(factual_claims)} claims")
    if fmt == "DOCUMENTARY":
        kinds = {s.get("kind") for s in script["segments"]}
        if "UNKNOWNS" not in kinds:
            warn.append("the documentary has no section on limitations and open questions")
        if not all(s.get("chapter") for s in script["segments"]):
            warn.append("some documentary segments have no chapter title")
    sens = sensitive_flags(" ".join(s["narration"] for s in script["segments"]))
    if sens:
        warn.append("sensitive subject: " + ", ".join(sens) + "; review the framing")
    checks.append({"check": "factual_traceability", "passed": not any("dossier claim" in h or "not approved" in h
                                                                     for h in hard)})
    checks.append({"check": "unsupported_numbers_quotes", "passed": not any("number" in h or "quotes" in h
                                                                           for h in hard)})
    checks.append({"check": "false_certainty", "passed": not any("certainty" in h or "as fact" in h for h in hard)})
    checks.append({"check": "clickbait", "passed": not any("clickbait" in h for h in hard)})
    checks.append({"check": "duration_estimate", "passed": not any("estimated length" in w for w in warn),
                   "estimated_seconds": round(est)})
    return hard, warn, checks


def run(db: Database, gateway: ModelGateway, dossier_version_id: str, *, workflow_id: str, correlation_id: str,
        fmt: str = "SHORT", target_seconds: int = 60, language: str = "EN", niche: str = "AI and technology",
        style: str = "friendly, clear, like talking to a friend", revision_notes: str | None = None,
        expected_checksum: str | None = None, guide: str | None = None) -> str:
    """Write, QA and submit a new script version for your review. Returns the script version ID."""
    if fmt not in DURATION or language not in WORDS_PER_SECOND:
        raise ValueError("format must be SHORT or DOCUMENTARY; language EN or HI")
    lo, hi = DURATION[fmt]
    if not lo <= target_seconds <= hi:
        raise ValueError(f"A {fmt.lower()} script must be {lo} to {hi} seconds.")
    content = intake(db, dossier_version_id, expected_checksum)
    labels, label_of, quotes = _claims_index(db, content)
    if not labels:
        raise NeedsMoreResearch(["The dossier has no usable claims."])
    claim_lines = "\n".join(f"{k} | {c['status']} | {c['claim_type']} | " + fence(k, c["statement"])
                            for k, c in labels.items())
    revision = ("Your editor asked for these changes (keep every fact tied to the claims):\n"
                + fence("editor notes", revision_notes)) if revision_notes else ""
    values = dict(fmt_name="short reel" if fmt == "SHORT" else "documentary", seconds=target_seconds,
                  words=int(target_seconds * WORDS_PER_SECOND[language]),
                  language_name="simple everyday English" if language == "EN" else
                  "simple everyday Hindi as people speak it (keep names and technical terms as they are)",
                  niche=niche, style=style,
                  angle=(content["storytelling_insights"]["questions"]
                         or [content["executive_summary"]["what_happened"]])[0], data_rule=DATA_RULE, claims=claim_lines,
                  limitations="; ".join(content["research_limitations"][:8]) or "none",
                  quotes=json.dumps(quotes[:20], ensure_ascii=False), format_rules=FORMAT_RULES[fmt],
                  revision=revision, kinds=", ".join(KINDS), guide=load_guide(guide))
    script = gateway.run(PROMPT, workflow_id=workflow_id, temperature=0.6, validate=_validate, **values)
    hard, warn, checks = qa(script, labels, quotes, fmt, language, target_seconds)
    style_fix, style_warn = style_check(script, fmt)
    if hard or style_fix:                            # one self-correction pass with the exact problems
        values["revision"] = (revision + "\nYour last draft failed these checks; fix every one:\n- "
                              + "\n- ".join(hard + [f"style: {p}" for p in style_fix]))
        script = gateway.run(PROMPT, workflow_id=workflow_id, temperature=0.4, validate=_validate, **values)
        hard, warn, checks = qa(script, labels, quotes, fmt, language, target_seconds)
        style_fix, style_warn = style_check(script, fmt)
    if hard and language == "EN" and (added := add_care(script, labels)):
        hard, warn, checks = qa(script, labels, quotes, fmt, language, target_seconds)
        warn.append(f'Mira added "News reports say" to {added} line(s) whose facts are not fully verified.')
    warn += [f"style: {p}" for p in style_fix + style_warn]   # style never blocks; you see it before approving
    checks.append({"check": "story_style", "passed": not style_fix, "problems": style_fix + style_warn})
    gaps = [str(q) for q in script.get("needs_research") or [] if str(q).strip()]
    if hard and gaps:
        raise NeedsMoreResearch(gaps)
    return _save(db, script, label_of, labels, dossier_version_id, workflow_id, correlation_id, fmt, language,
                 target_seconds, hard, warn, checks, content)


def _save(db: Database, script: dict[str, Any], label_of: dict[str, str], labels: dict[str, dict],
          dossier_version_id: str, workflow_id: str, correlation_id: str, fmt: str, language: str,
          target_seconds: int, hard: list[str], warn: list[str], checks: list[dict[str, Any]],
          content: dict[str, Any]) -> str:
    wps = WORDS_PER_SECOND[language]
    t, segments = 0.0, []
    for i, seg in enumerate(script["segments"]):
        dur = max(1.0, len(seg["narration"].split()) / wps)
        segments.append({
            "segment_id": new_id(), "position": i, "kind": seg.get("kind") if seg.get("kind") in KINDS else "EXPLANATION",
            "chapter": seg.get("chapter"), "narration": seg["narration"].strip(),
            "on_screen_text": seg.get("on_screen_text"), "visual_direction": str(seg.get("visual_direction") or ""),
            "b_roll": [b for b in seg.get("b_roll") or [] if isinstance(b, dict) and b.get("description")],
            "sound_note": seg.get("sound_note"), "factual": bool(seg.get("factual")),
            "illustrative": bool(seg.get("illustrative")),
            "claim_ids": [labels[r]["claim_id"] for r in seg.get("claims") or [] if r in labels],
            "start_seconds": round(t, 1), "end_seconds": round(t + dur, 1)})
        t += dur
    cited = {cid for s in segments for cid in s["claim_ids"]}
    sources = {s["source_id"]: s for s in content["evidence_and_citations"]}
    footnotes = []
    for c in content["key_facts_and_claims"]:
        if c["claim_id"] in cited:
            for pid in c["evidence"]:
                for s in sources.values():
                    if any(p["passage_id"] == pid for p in s["passages"]):
                        footnotes.append({"claim_id": c["claim_id"], "label": label_of[c["claim_id"]],
                                          "url": s["url"], "publisher": s["publisher"]})
    unc = [str(u) for u in script.get("uncertainty_notes") or [] if str(u).strip()]
    unc += [f"{label_of[c['claim_id']]} is {c['status'].lower()}: {c['explanation']}"
            for c in content["key_facts_and_claims"] if c["claim_id"] in cited and c["status"] != "VERIFIED"]
    body = {
        "schema_version": SCRIPT_SCHEMA_VERSION, "format": fmt, "language": language,
        "dossier_version_id": dossier_version_id, "target_duration_seconds": target_seconds,
        "estimated_seconds": round(t), "estimated_word_count": sum(len(s["narration"].split()) for s in segments),
        "narrative_question": str(script.get("narrative_question") or ""),
        "hook_options": [str(h) for h in script.get("hook_options") or []][:3],
        "approved_hook_candidate": segments[0]["narration"] if segments else "",
        "segments": segments,
        "uncertainty_and_disclosure_notes": unc,
        "citation_footnotes": footnotes,
        "content_warnings_or_review_flags": [str(w) for w in script.get("content_warnings") or []] + warn,
        "qa_failures": hard,
        "titles": [str(x) for x in script.get("titles") or []][:3],
        "caption": str(script.get("caption") or ""),
        "hashtags": [str(h).lstrip("#").strip() for h in script.get("hashtags") or [] if str(h).strip()][:8],
        "youtube_title": str(script.get("youtube_title") or "")[:100],
        "youtube_description": str(script.get("youtube_description") or ""),
        "synthetic_visuals": any(b.get("synthetic") for s in segments for b in s["b_roll"]),
        "production_requirements": production_requirements(fmt, segments),
    }
    with db.tx() as con:
        pkg = con.execute("SELECT package_id FROM a4_script_packages WHERE dossier_version_id = ? AND format = ? AND "
                          "language = ?", (dossier_version_id, fmt, language)).fetchone()
        package_id = pkg["package_id"] if pkg else new_id()
        if not pkg:
            insert(con, "a4_script_packages", {"package_id": package_id, "workflow_id": workflow_id,
                                               "dossier_version_id": dossier_version_id, "format": fmt,
                                               "language": language, "created_at": now()})
        n = con.execute("SELECT COALESCE(MAX(version_no), 0) FROM a4_script_versions WHERE package_id = ?",
                        (package_id,)).fetchone()[0]
        version_id = new_id()
        insert(con, "a4_script_versions", {"version_id": version_id, "package_id": package_id, "version_no": n + 1,
                                           "state": "DRAFT", "content_json": json.dumps(body, ensure_ascii=False),
                                           "checksum": checksum(body), "created_at": now()})
        for s in segments:
            insert(con, "a4_script_segments", {"segment_id": s["segment_id"], "version_id": version_id,
                                               "position": s["position"], "kind": s["kind"], "chapter": s["chapter"],
                                               "narration": s["narration"], "on_screen_text": s["on_screen_text"],
                                               "start_seconds": s["start_seconds"], "end_seconds": s["end_seconds"]})
            for cid in dict.fromkeys(s["claim_ids"]):
                insert(con, "a4_script_claim_links", {"segment_id": s["segment_id"], "claim_id": cid})
            for b in s["b_roll"]:
                insert(con, "a4_script_assets", {"asset_ref_id": new_id(), "version_id": version_id, "kind": "B_ROLL",
                                                 "description": str(b["description"]),
                                                 "synthetic": int(bool(b.get("synthetic")))})
        for c in checks:
            insert(con, "a4_script_qa_results", {"qa_id": new_id(), "version_id": version_id,
                                                 "check_name": c["check"], "passed": int(c["passed"]),
                                                 "details": json.dumps(c), "created_at": now()})
        transition(con, "a4_script_versions", version_id, "QA_PENDING", actor_type="agent", actor_id=ACTOR,
                   correlation_id=correlation_id)
        if hard:
            transition(con, "a4_script_versions", version_id, "DRAFT", actor_type="agent", actor_id=ACTOR,
                       correlation_id=correlation_id, reason="QA failed: " + "; ".join(hard)[:400])
        else:
            transition(con, "a4_script_versions", version_id, "READY_FOR_REVIEW", actor_type="agent", actor_id=ACTOR,
                       correlation_id=correlation_id, reason="QA passed")
    if hard:
        raise ScriptQAFailed(hard)
    return version_id


def production_requirements(fmt: str, segments: list[dict[str, Any]]) -> list[str]:
    reqs = ["Vertical 9:16, 1080x1920, face and voice clear" if fmt == "SHORT" else
            "Horizontal 16:9, 1920x1080, steady framing",
            "Quiet room; record each segment in one take if you can; pauses are cut automatically",
            f"About {round(segments[-1]['end_seconds']) if segments else 0} seconds of narration"]
    for s in segments:
        if s["on_screen_text"]:
            reqs.append(f"On-screen text at {s['start_seconds']:.0f}s: {s['on_screen_text']}")
        for b in s["b_roll"]:
            reqs.append(f"B-roll at {s['start_seconds']:.0f}s: {b['description']}"
                        + (" (AI-generated or illustrated: must be disclosed)" if b.get("synthetic") else ""))
    return reqs


def build_handoff(db: Database, version_id: str, *, approval_ref: str, approved_at: str,
                  recording_brief_ref: str | None = None) -> dict[str, Any]:
    v = db.get("a4_script_versions", "version_id", version_id)
    if v["state"] != "APPROVED":
        raise PermissionError("Only an approved script version can go to production (gate G3).")
    body = json.loads(v["content_json"])
    if checksum(body) != v["checksum"]:
        raise ValueError("Script content does not match its checksum.")
    pkg = db.get("a4_script_packages", "package_id", v["package_id"])
    links = db.all("SELECT l.segment_id, l.claim_id FROM a4_script_claim_links l JOIN a4_script_segments s "
                   "ON s.segment_id = l.segment_id WHERE s.version_id = ? ORDER BY s.position", (version_id,))
    handoff = {
        "script_package_id": pkg["package_id"], "script_version_id": version_id,
        "script_schema_version": SCRIPT_SCHEMA_VERSION, "dossier_version_id": pkg["dossier_version_id"],
        "script_checksum": v["checksum"], "human_approval_ref": approval_ref, "approved_at": approved_at,
        "format": pkg["format"], "language": pkg["language"],
        "target_duration_seconds": max(30, min(900, int(body["target_duration_seconds"]))),
        "script_payload_reference": ref_uri("script_version", version_id),
        "factual_claim_links": [{"script_segment_id": r["segment_id"], "dossier_claim_id": r["claim_id"]}
                                for r in links],
        "production_requirements": body["production_requirements"],
    }
    if recording_brief_ref:
        handoff["recording_brief_reference"] = recording_brief_ref
    contracts.validate("ApprovedScriptHandoff", handoff)
    return handoff


def as_text(body: dict[str, Any]) -> str:
    """The script you read while recording, with timings and claim labels."""
    out = [f"{body['format']} | {body['language']} | about {body['estimated_seconds']}s "
           f"(target {body['target_duration_seconds']}s)", "", "Hook options:"]
    out += [f"  {i}. {h}" for i, h in enumerate(body["hook_options"], 1)]
    out.append("")
    chapter = None
    for s in body["segments"]:
        if s["chapter"] and s["chapter"] != chapter:
            chapter = s["chapter"]
            out += ["", f"== {chapter} =="]
        cites = f"  [{len(s['claim_ids'])} claim(s)]" if s["claim_ids"] else ""
        out.append(f"[{s['start_seconds']:>5.0f}s] {s['kind']}: {s['narration']}{cites}")
        if s["on_screen_text"]:
            out.append(f"         screen: {s['on_screen_text']}")
        if s["visual_direction"]:
            out.append(f"         visual: {s['visual_direction']}")
    if body["uncertainty_and_disclosure_notes"]:
        out += ["", "Say these with care:"] + [f"- {u}" for u in body["uncertainty_and_disclosure_notes"]]
    if body["content_warnings_or_review_flags"]:
        out += ["", "Check before you approve:"] + [f"- {w}" for w in body["content_warnings_or_review_flags"]]
    out += ["", f"CAPTION: {body['caption']}", "#" + " #".join(body["hashtags"]) if body["hashtags"] else "",
            f"YOUTUBE TITLE: {body['youtube_title']}", body["youtube_description"], "", "Sources:"]
    out += sorted({f"- {f['publisher']}: {f['url']}" for f in body["citation_footnotes"]})
    return "\n".join(out)
