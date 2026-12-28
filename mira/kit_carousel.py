"""The main account's carousels, made with the kit in mira-carousel/ (its README and STYLE-GUIDE say how it looks).

    make_post(o, "main", posted)   pick a topic -> check its facts -> write -> draw -> fix, or take a backup topic
    draw(post, out)                the slides again from the saved words, as the JPGs and the PDF the posting step uses

Only for the main account: only_main() stops everything else, before a topic is chosen and again before posting.
Words come from the Gemini model Mira already uses. Facts come from Agent 3's research and fact-check (every quote
is found word for word in a page Mira fetched). The kit's own files are used as they are and never changed here,
except that render.py adds the new drawings it has checked to mira-carousel/illustrations/.
"""
from __future__ import annotations

import importlib.util
import ipaddress
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Iterator

from . import crosspost, lessons
from .agents import agent1_trend_research as a1
from .agents import agent3_research_factcheck as a3
from .http import get_json
from .llm import LLMError, Prompt
from .safety import DATA_RULE, fence, without_secrets
from .util import sha256_text

log = logging.getLogger("mira.kit")
KIT = Path(__file__).resolve().parent.parent / "mira-carousel"
NAME, THEME = "Khushal Sinhmar", "paper"
FIXES = 3                       # times the model may correct one carousel before its topic is dropped
ROUNDS = 2                      # times topics are chosen in one run, three each, before giving up for now
FEWEST_FACTS = 4                # confirmed facts a carousel needs; with fewer, a backup topic is used
SAME = 0.45                     # titles this alike count as the same topic (as in lessons.py)
GROUPS = ("how AI works", "using AI well", "tech you use daily", "online safety", "reading numbers", "learning better",
          "work and career")
SOULNITY = re.compile(r"\b(books?|novels?|philosoph\w*|stoic\w*|histor(?:y|ical|ian)\w*|documentar(?:y|ies)|ancient)\b", re.I)
# Words a 15-year-old would stop at. Said in everyday words instead.
HARD = re.compile(r"\b(parameters?|inference|probabilit(?:y|ies)|probabilistic|distributions?|top[- ]?[pk]|self-attention|transformers?|"
                  r"tokens?|tokeni[sz]\w+|neural|stochastic|algorithms?|sampl(?:es|ing)|hallucinat\w+|utili[sz]\w+|leverag\w+|optimi[sz]\w+|"
                  r"LLMs?|large language models?|temp)\b", re.I)
SITES = {"google.com": "Google", "ibm.com": "IBM", "openai.com": "OpenAI", "claude.com": "Anthropic", "anthropic.com": "Anthropic",
         "amazon.com": "AWS", "huggingface.co": "Hugging Face", "promptingguide.ai": "Prompt Engineering Guide", "wikipedia.org": "Wikipedia",
         "nist.gov": "NIST", "ncsc.gov.uk": "UK National Cyber Security Centre", "unc.edu": "UNC Learning Center", "cornell.edu": "Cornell University",
         "openstax.org": "OpenStax", "pewresearch.org": "Pew Research Center", "ilo.org": "ILO", "cdc.gov": "CDC", "youtube.com": "YouTube",
         "youtube": "YouTube", "blog.youtube": "YouTube", "blog.google": "Google", "instagram.com": "Instagram", "wustl.edu": "Washington University",
         "washu.edu": "Washington University", "npci.org.in": "NPCI", "rbi.org.in": "RBI"}
FIRST_WORDS = re.compile(r"==|\(\(|\)\)|\*")


# Official pages Mira has opened and read (28 December 2026), by group. Add your own any time: [title, address].
LIBRARY = Path(__file__).resolve().parent / "kit_pages.json"
# Besides those sites: governments, universities, research and Wikipedia. One such page is enough to confirm a fact.
OFFICIAL = re.compile(r"(^|\.)(gov|gov\.[a-z]{2}|nic\.in|edu|ac\.[a-z]{2}|edu\.[a-z]{2}|int|npci\.org\.in|rbi\.org\.in|un\.org|wikipedia\.org|"
                      r"doi\.org|arxiv\.org|nature\.com|science\.org|ieee\.org|acm\.org|w3\.org|mozilla\.org)$")
KINDS = ("concept", "productivity", "workflow", "research")      # lessons.py sources with ideas for everyone


class KitError(RuntimeError):
    """No carousel could be made, or this isn't the main account."""


class NextTopic(Exception):
    """This topic can't become a good carousel: take a backup."""


# ------------------------------------------------------------------ the account

def only_main(auto: str, env: dict[str, str]) -> None:
    """Stop unless this is the main account, and its ID isn't Soulnity's by mistake."""
    if auto != "main":
        raise KitError("This carousel kit is only for the main account, never for Soulnity.")
    main, other = (env.get("IG_USER_ID") or "").strip(), (env.get("IG_USER_ID_2") or "").strip()
    if main and main == other:
        raise KitError("IG_USER_ID is the same as Soulnity's IG_USER_ID_2, so Mira stopped.")


# ------------------------------------------------------------------ talking to the model

class Chat(Prompt):
    """A prompt that is a whole conversation: turns are (role, text), role "user" or "model"."""

    def render(self, **values: Any) -> list[tuple[str, str]]:      # type: ignore[override]
        return list(values["turns"])


def _an_object(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise LLMError("Expected one JSON object.")          # the gateway asks again
    return raw


def _chat(step: str, purpose: str, file: str) -> Chat:
    """The version follows the kit's own prompt file, so the call log shows which wording was used."""
    text = (KIT / file).read_text(encoding="utf-8")
    return Chat(f"kit.{step}", sha256_text(text)[:12], purpose, text)


def kit_prompt() -> ModuleType:
    spec = importlib.util.spec_from_file_location("mira_carousel_prompt", KIT / "prompt.py")
    module = importlib.util.module_from_spec(spec)      # type: ignore[arg-type]
    spec.loader.exec_module(module)                     # type: ignore[union-attr]
    return module


_S, _B = {"type": "STRING"}, {"type": "BOOLEAN"}

PAGES = Prompt("kit.pages", "2", "find pages that can prove a topic", """Choose pages that can confirm or disprove
these points, for a careful fact check.

Topic: {topic}
Points:
{points}

Trusted pages Mira can read:
{library}

"library": numbers of up to 5 of these pages that are really about the topic, best first. An empty list if none fits.
"wikipedia": 2 or 3 short searches for Wikipedia articles about the subject itself, 1 to 4 words each, like
"Unified Payments Interface".
"pages": up to 3 other official pages (the organisation's own help page, a government or university page), full
address, only if you are sure the exact page exists. Never a home page.
Answer with JSON only: {{"library": [1], "wikipedia": ["..."], "pages": ["https://..."]}}""")

CONFIRM = Prompt("kit.confirm", "1", "is the surprise true?", """{data_rule}
You check an idea for a post against confirmed facts, before anything is written.

FACTS:
{facts}

TOPIC: {topic}
SURPRISE (what people often get wrong; it may be worded as the wrong belief or as the truth): {surprise}
POINTS:
{points}

"surprise_ok" is true only if the FACTS show that the truth behind the surprise is really so. For each point, "ok" is
true only if the FACTS confirm it. Use only the FACTS, not what you know.
Answer with JSON only: {{"surprise_ok": true, "why": "one line", "points": [{{"n": 1, "ok": true}}]}}""",
                 {"type": "OBJECT", "required": ["surprise_ok", "why", "points"], "properties": {
                     "surprise_ok": _B, "why": _S, "points": {"type": "ARRAY", "items": {
                         "type": "OBJECT", "required": ["n", "ok"], "properties": {"n": {"type": "INTEGER"}, "ok": _B}}}}})

TRUTH = Prompt("kit.truth", "2", "check the slides against the facts", """{data_rule}
You check a finished carousel before it goes out. Find every statement of fact about the real world that the FACTS
do not support, or that is stronger than the FACTS (for example "always" where they say "often").

These are fine, never report them: questions, opinions, advice and to-do items, a light remark about what people often
assume (without a number), simple everyday examples that explain
an idea already in the FACTS, numbers marked on that slide as example numbers, the same idea in simpler words, and
plain common sense.

FACTS:
{facts}

SLIDES:
{slides}

Answer with JSON only, an empty list if all is well:
{{"problems": [{{"slide": 1, "text": "the exact words", "why": "what the FACTS say instead"}}]}}""",
               {"type": "OBJECT", "required": ["problems"], "properties": {"problems": {"type": "ARRAY", "items": {
                   "type": "OBJECT", "required": ["slide", "text", "why"],
                   "properties": {"slide": {"type": "INTEGER"}, "text": _S, "why": _S}}}}})

EDITOR = Prompt("kit.editor", "1", "read the slides as a strict editor", """{data_rule}
You are a strict editor. The reader is 15 to 25, lives in India, and uses the normal ChatGPT, WhatsApp or UPI app on a
phone. They never saw this topic before.

FACTS:
{facts}

SLIDES:
{slides}

Report only real problems of these kinds, the worst first, at most 5:
- steps in the wrong order, or a step or label so vague that it says nothing
- advice this reader cannot follow in a normal phone app, such as changing a developer setting
- a technical word that is not explained on the same slide
- the first slide does not say the surprise clearly, or the slides wander away from it
- two slides that say the same thing, or an example that does not fit the idea
Do not report taste, length or missing sources. If the slides are fine, give an empty list.
Answer with JSON only: {{"problems": [{{"slide": 1, "text": "what is wrong", "why": "how to put it right, in one line"}}]}}""",
                TRUTH.schema)

CAPTION = Prompt("kit.caption", "2", "write the captions", """{data_rule}
Write the text that goes with this finished carousel, for students and young working people in India. Plain everyday
English a 15-year-old knows, no technical words, short sentences, no hype, no emojis, no em dashes, no links. Say only what the slides and facts say.

SLIDES:
{slides}

FACTS:
{facts}

Answer with JSON only:
{{"caption": "2 or 3 short sentences for Instagram; the first says the surprise",
  "linkedin": "60 to 130 words for working people, a line break between lines: the useful point first, then 3 to 5 short lines, then one honest question",
  "hashtags": ["#...", "3 to 5"]}}""")


# ------------------------------------------------------------------ 1. the topic

def research_today(day: Any, find: Callable[[str], list[dict[str, Any]]] = lessons.found_pages) \
        -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(what turned up today for this account, ideas that belong to Soulnity). Two kinds of source a day, in turn."""
    turn = day.toordinal()
    rows = [p for i in (turn, turn + 1) for p in find(KINDS[i % len(KINDS)])[:10]]
    return ([p for p in rows if not SOULNITY.search(p["title"])], [p for p in rows if SOULNITY.search(p["title"])])


def plain(text: Any) -> str:
    """A slide's words without the kit's marks."""
    return FIRST_WORDS.sub("", str(text or "")).strip()


def _read_topic(raw: Any) -> list[dict[str, Any]]:
    """The choice and its backups, best first."""
    if not isinstance(raw, dict):
        raise LLMError("Expected one JSON object with a topic.")
    out = []
    for t in [raw, *(raw.get("backups") or [])]:
        if isinstance(t, dict) and all(isinstance(t.get(k), str) and t[k].strip() for k in ("topic", "group", "surprise")):
            out.append({"topic": t["topic"].strip()[:160], "group": t["group"].strip(), "surprise": t["surprise"].strip()[:300],
                        "check": [str(c)[:300] for c in t.get("check") or [] if str(c).strip()][:4]})
    if not out:
        raise LLMError("No usable topic came back.")
    return out


def choose(o: Any, found: list[dict[str, Any]], posted: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Up to three topics to try, best first. The kit's rules are also held in code: a known group, not one of the
    last two groups, nothing for Soulnity, and nothing close to a past post."""
    prompt = kit_prompt().choose_topic("\n".join(f"- {p['title']} ({p['by']})" for p in found), _listed(posted), NAME)
    got = o.gateway.run(_chat("topic", "pick the main account's topic", "topic-prompt.md"), turns=[("user", prompt)],
                        validate=_read_topic, temperature=0.6)
    recent = [p["group"] for p in posted[:2] if p.get("group")]
    good = [t for t in got if t["group"] in GROUPS and t["group"] not in recent and not SOULNITY.search(t["topic"])
            and all(a1.similarity(t["topic"], p["title"]) < SAME for p in posted)]
    if not good:
        raise KitError("Every topic the model picked was too close to a past post or not for this account.")
    return good


def _listed(posted: list[dict[str, str]]) -> str:
    return "\n".join(f"- {p['title']}" + (f" [{p['group']}]" if p.get("group") else "") for p in posted[:80])


# ------------------------------------------------------------------ 2. the facts

def _public(url: Any) -> bool:
    """A normal public https address: no IP, no local name, no port, no login. The model suggests these addresses."""
    if not isinstance(url, str) or not url.startswith("https://"):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        host, extra = parts.hostname or "", parts.port or parts.username
    except ValueError:
        return False
    if extra or "." not in host or len(parts.path.strip("/")) < 3 or host.endswith((".local", ".internal", ".localhost")):
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        return True


def focus(text: str, words: set[str], keep: int = 5) -> str:
    """The parts of a long page that talk about these words, in page order. Agent 3 reads the first few parts of a
    page only, and an official page often has the rule further down."""
    parts = a3.passages(text, 80)
    if len(parts) <= keep:
        return text
    score = [len(words & a1.tokens(p)) for p in parts]
    best = sorted(sorted(range(len(parts)), key=lambda i: -score[i])[:keep])
    return " ".join(parts[i] for i in best)


def library() -> list[list[str]]:
    return [row for rows in json.loads(LIBRARY.read_text(encoding="utf-8")).values() for row in rows]


def official(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return bool(OFFICIAL.search(host)) or host in {urllib.parse.urlsplit(u).hostname for _, u in library()}


def wikipedia(search: str, ask: Callable[..., Any] = get_json) -> str:
    """The address of the English Wikipedia article that best fits a search (free, no key); "" when none does."""
    try:
        hits = ask("https://en.wikipedia.org/w/api.php", retries=2, params={
            "action": "query", "list": "search", "srsearch": search[:80], "srlimit": "1", "format": "json"})["query"]["search"]
        return "https://en.wikipedia.org/wiki/" + urllib.parse.quote(hits[0]["title"].replace(" ", "_"))
    except Exception as exc:  # noqa: BLE001 - one source less
        log.info("Wikipedia search failed: %s", str(exc)[:120])
        return ""


def pages_for(o: Any, topic: dict[str, Any], points: list[str], hints: list[str]) -> list[str]:
    """Addresses to read, best first: the library, Wikipedia, what turned up today, and pages the model names."""
    books = library()
    named = o.gateway.run(PAGES, topic=topic["topic"], points="\n".join(f"- {p}" for p in points), validate=_an_object,
                          library="\n".join(f"{i}. {title} ({urllib.parse.urlsplit(u).hostname})" for i, (title, u) in enumerate(books, 1)))
    picks = [books[n - 1][1] for n in named.get("library") or [] if isinstance(n, int) and 1 <= n <= len(books)][:5]
    wiki = [wikipedia(str(s)) for s in (named.get("wikipedia") or [])[:3]]
    return [u for u in dict.fromkeys([*picks, *wiki, *hints, *(named.get("pages") or [])[:3]]) if _public(u)]


def confirmed(o: Any, version: str) -> list[dict[str, Any]]:
    """The facts a carousel may use: Agent 3 marked them verified, or an official or trusted page says so in a quote
    that was found word for word. Never one that is disputed, or whose number doesn't match its quote."""
    content = json.loads(o.db.get("dossier_versions", "version_id", version)["content_json"])
    source = {s["source_id"]: s for s in content["evidence_and_citations"]}
    facts = []
    for c in content["key_facts_and_claims"]:
        if c["claim_type"] != "FACT" or c["status"] in ("DISPUTED", "FALSE") or "figure does not match" in c["explanation"]:
            continue
        rows = o.db.all("SELECT source_id FROM claim_evidence WHERE claim_id = ? AND direction = 'SUPPORTS'", (c["claim_id"],))
        backing = [s for r in rows if (s := source.get(r["source_id"])) and "POSSIBLE_PROMPT_INJECTION" not in s["flags"]]
        good = [s for s in backing if official(s["url"]) or s["band"] in a3.CREDIBLE]
        if good and (c["status"] == "VERIFIED" or any(official(s["url"]) for s in good)):
            facts.append({"fact": c["statement"], "sources": {s["url"]: s["publisher"] for s in good}})
    return facts


def research(o: Any, topic: dict[str, Any], hints: list[str]) -> dict[str, Any]:
    """Confirmed facts for one topic, by Agent 3's research and fact-check. Raises NextTopic when they are too thin or
    the surprise isn't true."""
    points = [topic["surprise"], *topic["check"]]
    urls = pages_for(o, topic, points, hints)
    words = a1.tokens(" ".join([topic["topic"], *points]))
    reader = o.fetch or lessons.read_page

    def fetch(url: str) -> str:
        return focus(reader(url), words)

    subject = {"topic_id": sha256_text(topic["topic"])[:16], "title_en": topic["topic"], "topic_summary": topic["surprise"],
               "recommended_angle": f"{topic['surprise']} Make 8 to 12 separate claims, each one plain fact about how this "
                                    "really works that a beginner can use, in everyday words a 15-year-old knows. Never claim what people believe or think.",
               "format_recommendation": "CAROUSEL", "source_references": [{"url": u} for u in urls],
               "risks_and_unknowns": [], "suggested_research_questions":
                   [f"What do the sources say about this? {p}" for p in points]
                   + ["What happens first, next and last? One claim for each step.", "Why does it work this way?",
                      "What goes wrong, or what are the limits?", "Which simple example do the sources give?",
                      "What do the sources advise an ordinary person to do? One claim for each piece of advice."]}
    wf = o._new_workflow(f"Carousel: {topic['topic']}")
    request_id = a3.create_request(o.db, workflow_id=wf, topic=subject, approval_ref="daily-carousel")
    try:
        version = a3.run(o.db, o.gateway, request_id, workflow_id=wf, correlation_id=o._wf(wf)["correlation_id"],
                         requested_depth=2, fetch=fetch, **({"search": o.search} if o.search else {}))
    except LLMError as exc:
        if lessons.out_of_gemini(exc):
            raise
        raise NextTopic(f"the facts could not be checked ({str(exc)[:160]})") from exc
    facts = confirmed(o, version)
    if len(facts) < FEWEST_FACTS:
        raise NextTopic(f"only {len(facts)} facts could be confirmed")
    text = "\n".join(f"{i}. {f['fact']} (source: {', '.join(dict.fromkeys(f['sources'].values()))})"
                     for i, f in enumerate(facts, 1))
    said = o.gateway.run(CONFIRM, data_rule=DATA_RULE, facts=fence("FACTS", text), topic=topic["topic"],
                         surprise=topic["surprise"], temperature=0, validate=_an_object,
                         points="\n".join(f"{i}. {p}" for i, p in enumerate(topic["check"], 1)) or "(none)")
    if said.get("surprise_ok") is not True:
        raise NextTopic(f"the surprise could not be confirmed ({str(said.get('why'))[:160]})")
    sure = {p.get("n") for p in said.get("points") or [] if isinstance(p, dict) and p.get("ok") is True}
    unsure = [p for i, p in enumerate(topic["check"], 1) if i not in sure]
    return {"facts": facts, "text": text, "unsure": unsure}


# ------------------------------------------------------------------ 3. words and slides

def render(data: dict[str, Any], out: Path) -> tuple[str, list[str]]:
    """Run the kit's render.py. ("", notes) when the slides are good, else (what to fix, notes). A crash of the slide
    maker itself is not the model's fault, so it raises instead of being sent back to it."""
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    file = out / "carousel.json"
    file.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    env = {**without_secrets(dict(os.environ)), "PYTHONUTF8": "1"}      # the slide maker never sees a key
    run = subprocess.run([sys.executable, str(KIT / "render.py"), str(file), "--out", str(out)], capture_output=True,
                         encoding="utf-8", errors="replace", env=env, timeout=300)
    notes = [n for n in run.stdout.splitlines() if n.startswith(("note:", "new drawing"))]
    if run.returncode == 0:
        return "", notes
    if run.returncode == 1 and run.stderr.strip() and "Traceback" not in run.stderr:
        return run.stderr.strip(), notes
    raise KitError("The slide maker broke: " + (run.stderr.strip().splitlines() or ["no reason given"])[-1][:300])


def slide_lines(data: dict[str, Any]) -> list[str]:
    """Every word on every slide, one line per slide."""
    out = []
    for n, s in enumerate(data["slides"], 1):
        rows = [" ".join(map(str, r)) if isinstance(r, list) else str(r)
                for k in ("typed", "bars", "steps", "items") for r in s.get(k) or []]
        parts = [s.get("title"), s.get("body"), s.get("lead"), *rows, s.get("center"), s.get("note")]
        out.append(f"slide {n}: " + " | ".join(plain(p) for p in parts if p))
    return out


def style_problems(data: dict[str, Any]) -> list[str]:
    """Rules of the style guide that the kit's own checks leave to the model."""
    slides, bad = data["slides"], []
    kinds = [s["layout"] for s in slides]
    if kinds[0] != "hook" or kinds[-1] != "hook":
        bad.append("the first and the last slide must use the hook layout")
    bad += [f"slide {n}: same layout as the slide before it" for n in range(2, len(kinds) + 1) if kinds[n - 1] == kinds[n - 2]]
    if len(set(kinds)) < 4:
        bad.append("use at least 4 different layouts")
    known = set(json.loads((KIT / "illustrations" / "index.json").read_text(encoding="utf-8"))) | set(data.get("new_art") or {})
    seen: set[str] = set()
    for n, s in enumerate(slides, 1):
        if (art := s.get("art")) is None:
            continue
        if art not in known:
            bad.append(f"slide {n}: there is no drawing called '{art}'")
        elif art in seen:
            bad.append(f"slide {n}: the drawing '{art}' is already used, pick another")
        seen.add(art)
    for line in slide_lines(data):
        slide, words = line.split(": ", 1)
        if "—" in words:
            bad.append(f"{slide}: do not use em dashes")
        if hard := list(dict.fromkeys(w.lower() for w in HARD.findall(words))):
            bad.append(f"{slide}: say {', '.join(repr(w) for w in hard)} in everyday words")
    return bad


def edited(o: Any, data: dict[str, Any], facts: str) -> list[str]:
    """What a strict editor would send back: wrong order, advice nobody can follow, unexplained words."""
    got = o.gateway.run(EDITOR, data_rule=DATA_RULE, facts=fence("FACTS", facts), slides="\n".join(slide_lines(data)),
                        temperature=0, validate=_an_object)
    return [f"slide {p.get('slide')}: {str(p['text'])[:200]} ({str(p.get('why'))[:200]})"
            for p in (got.get("problems") or [])[:5] if isinstance(p, dict) and p.get("text")]


def untrue(o: Any, data: dict[str, Any], facts: str) -> list[str]:
    """What the slides say that the facts don't. Numbers are checked in code, the rest by the model."""
    lines, bad = slide_lines(data), []
    for n, (s, line) in enumerate(zip(data["slides"], lines), 1):
        if "example" not in str(s.get("note", "")).lower() and lessons.invented(line.split(": ", 1)[1], facts):
            bad.append(f"slide {n}: it has a number or a quotation that is not in RESEARCH")
    got = o.gateway.run(TRUTH, data_rule=DATA_RULE, facts=fence("FACTS", facts), slides="\n".join(lines), temperature=0,
                        validate=_an_object)
    for p in got.get("problems") or []:
        if isinstance(p, dict) and p.get("text"):
            bad.append(f"slide {p.get('slide')}: \"{str(p['text'])[:120]}\" is not supported by RESEARCH "
                       f"({str(p.get('why'))[:160]}); say only what RESEARCH says, or cut it")
    return bad


def _read_carousel(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or not ("error" in raw or isinstance(raw.get("slides"), list)):
        raise LLMError("Expected one JSON object with slides.")      # the gateway asks again
    return raw


def write(o: Any, topic: dict[str, Any], known: dict[str, Any], posted: list[dict[str, str]], out: Path) \
        -> tuple[dict[str, Any], list[str]]:
    """The carousel's words, tried on the real slides. Problems go back to the model in the same chat, FIXES times at
    most; then NextTopic. Returns the words and a log of what went wrong on the way."""
    kit = kit_prompt()
    text = known["text"] + ("\n\nNOT CONFIRMED, so do not say these:\n" + "\n".join(f"- {u}" for u in known["unsure"])
                            if known["unsure"] else "")
    turns = [("user", kit.build(f"{topic['topic']}. The surprise: {topic['surprise']}", text, _listed(posted), NAME, THEME))]
    chat, went_wrong = _chat("write", "write the main account's carousel", "prompt.md"), []
    for attempt in range(FIXES + 1):
        data = o.gateway.run(chat, turns=turns, validate=_read_carousel, temperature=0.3 if attempt else 0.6)
        turns.append(("model", json.dumps(data, ensure_ascii=False)))
        if "error" in data:
            raise NextTopic(f"the facts were too thin: {str(data['error'])[:160]}")
        data.update(theme=THEME, name=NAME)                   # never the model's choice
        errors, notes = render(data, out)
        went_wrong += notes
        try:                                                  # is it true, clear and in the kit's style? All sent back at once
            false = untrue(o, data, known["text"])
            style = [*style_problems(data), *edited(o, data, known["text"])]
        except (KeyError, TypeError, AttributeError, IndexError):      # too broken to read; the kit's own errors say why
            if not errors:
                raise
            false, style = [], []
        if not errors and not false and (not style or attempt == FIXES):
            return data, went_wrong + [f"left as it is: {s}" for s in style]
        errors = "\n".join(filter(None, [errors, *false, *style]))
        went_wrong.append(f"try {attempt + 1}: " + errors.replace("\n", "; "))
        log.info("Carousel sent back: %s", errors)
        turns.append(("user", kit.fix(errors)))
    raise NextTopic(f"still not right after {FIXES} fixes: {went_wrong[-1][:300]}")


def captions(o: Any, data: dict[str, Any], known: dict[str, Any]) -> dict[str, Any]:
    """The words under the post, made from the finished slides. Any part that doesn't hold up is replaced by the
    slides' own titles."""
    titles = [plain(s["title"]) for s in data["slides"]]
    slides = "\n".join(slide_lines(data))
    safe = {"caption": f"{titles[0]} {titles[-1]}", "linkedin": "\n".join(titles), "hashtags": ["#AI", "#Tech", "#Learning"]}
    try:
        got = o.gateway.run(CAPTION, data_rule=DATA_RULE, slides=slides, facts=fence("FACTS", known["text"]))
    except LLMError as exc:
        if lessons.out_of_gemini(exc):
            raise
        got = {}
    got = got if isinstance(got, dict) else {}
    support, out = f"{known['text']}\n{slides}", dict(safe)
    drafts = {k: lessons.plain(got.get(k)) for k in ("caption", "linkedin")}
    drafts = {k: v for k, v in drafts.items() if v and "http" not in v and not lessons.invented(v, support)}
    if drafts:
        from . import carousel
        try:
            keep = carousel.check(o, support, [v.replace("\n", " ") for v in drafts.values()], limit=len(support))
        except ValueError:                                    # the check gave no answer: use the slides' own words
            keep = []
        out.update({k: v for (k, v), ok in zip(drafts.items(), keep) if ok})
    tags = [t for t in got.get("hashtags") or [] if re.fullmatch(r"#\w{2,40}", str(t)) and "soulnity" not in t.lower()]
    return {**out, "hashtags": tags[:5] or safe["hashtags"]}


# ------------------------------------------------------------------ all of it

def make_post(o: Any, auto: str, day: Any, posted: list[dict[str, str]],
              find: Callable[[str], list[dict[str, Any]]] = lessons.found_pages) -> dict[str, Any]:
    """Today's post for the main account, in the shape mira/cloud.py saves and sends. `posted`: past posts of the main
    account, newest first, as {"title", "group"}."""
    only_main(auto, o.env)
    found, for_soulnity = research_today(day, find)
    why: list[str] = []
    dropped: list[dict[str, str]] = []

    def topics() -> Iterator[dict[str, Any]]:
        for _ in range(ROUNDS):                               # a topic that failed is never offered again in this run
            yield from choose(o, found, [*posted, *dropped])

    with tempfile.TemporaryDirectory(prefix="mira-kit-", ignore_cleanup_errors=True) as tmp:
        for topic in topics():
            hints = [p["url"] for p in found if a1.similarity(topic["topic"], p["title"]) >= 0.3][:2]
            try:
                known = research(o, topic, hints)
                data, went_wrong = write(o, topic, known, posted, Path(tmp) / "slides")
            except NextTopic as exc:
                why.append(f"{topic['topic']}: {exc}")
                dropped.append({"title": topic["topic"], "group": ""})
                log.warning("Backup topic needed. %s", why[-1])
                continue
            words = captions(o, data, known)
            sources = {u: name for f in known["facts"] for u, name in f["sources"].items()}
            url = max(sources, key=lambda u: sum(u in f["sources"] for f in known["facts"]))
            names = list(dict.fromkeys(SITES.get(n, n) for n in [sources[url], *sources.values()]))[:4]
            post = {"maker": "kit", "carousel": data, "topic": topic["topic"], "group": topic["group"],
                    "title": plain(data["slides"][0]["title"]), "source_title": plain(data["slides"][0]["title"]),
                    "type": "kit", "kind": "article", "category": topic["group"], "url": url,
                    "source": "Facts checked with: " + ", ".join(names), "by": names[0], "facts": known["facts"],
                    "not_confirmed": known["unsure"], "went_wrong": went_wrong, "fell_back": " | ".join(why), "cut": 0,
                    "slides": data["slides"], "for_soulnity": for_soulnity, **words}
            link, tags = f"{post['source']}\n{url}", " ".join(post["hashtags"])
            post["instagram_text"] = "\n\n".join([post["caption"], link, tags])[:2200]
            post["linkedin_text"] = "\n\n".join([post["linkedin"], link, tags])[:2900]
            return post
    raise KitError("No topic became a good carousel today. " + " | ".join(why))


def draw(post: dict[str, Any], out: Path) -> list[Path]:
    """The slides from the saved words: 01.jpg, 02.jpg... (Instagram takes only JPG) and post.pdf for LinkedIn."""
    from PIL import Image
    errors, _ = render(post["carousel"], out)
    if errors:
        raise KitError("The saved carousel can't be drawn: " + errors[:300])
    files = []
    for png in sorted(out.glob("[0-9][0-9].png")):
        jpg = png.with_suffix(".jpg")
        with Image.open(png) as im:
            im.convert("RGB").save(jpg, "JPEG", quality=95, subsampling=0)
        png.unlink()
        files.append(jpg)
    if len(files) != len(post["carousel"]["slides"]):
        raise KitError("The slide maker left out a slide.")
    crosspost.pdf(files, out / "post.pdf", post["title"])
    return files
