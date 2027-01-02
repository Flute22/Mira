"""Soulnity's day, inside Mira: write, check, paint and post. Run it from the Mira folder.

    python soulnity-kit/_tools/day.py book "Meditations by Marcus Aurelius"    plan a 10-day run
    python soulnity-kit/_tools/day.py choose                                   Mira picks the next book, if one is needed
    python soulnity-kit/_tools/day.py plan                                     what is due now?
    python soulnity-kit/_tools/day.py make [--all]                             write the day, paint what is due (--all: everything)
    python soulnity-kit/_tools/day.py send [--yes]                             post what was made and is due

It uses Mira's own parts: Gemini through her gateway (with her daily limit), her page reader, her line check, her
book review design and her Instagram code. It never changes Mira's files, and it only ever posts to IG_USER_ID_2.
Like Mira's daily post, "sending" is saved before anything goes out, so nothing is posted twice.
"""
import argparse, copy, dataclasses, datetime as dt, json, os, re, shutil, subprocess, sys, unicodedata, urllib.parse
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
KIT, MIRA = TOOLS.parent, TOOLS.parent.parent
sys.path[:0] = [str(TOOLS), str(MIRA)]

import scene                                                        # noqa: E402
import status                                                       # noqa: E402
from check import COVER, LETTERS, LIMITS, check, most, read_facts, words as count                                 # noqa: E402
from mira.budget import BudgetExceeded                             # noqa: E402
from mira import carousel, cloud, lessons                           # noqa: E402
from mira.agents import agent6_seo_publishing as a6                 # noqa: E402
from mira.http import get_json                                      # noqa: E402
from mira.llm import LLMError, Prompt                               # noqa: E402
from mira.retry import ClassifiedError, FailureClass                # noqa: E402
from mira.safety import DATA_RULE, fence, redact, without_secrets   # noqa: E402

TRIES, GAP = 2, dt.timedelta(minutes=45)       # the same as Mira's daily post
ACCOUNT = "IG_USER_ID_2"
LONG_REEL = 90                                  # spoken words; a shorter reel goes back once for more detail
AI_A_DAY = 30                                   # questions to Gemini a day: the key is shared with the main account's 8 AM post
BOOKS_A_TRY = 3                                 # books read in one search, so a bad day never eats the free AI calls
SLOTS = {"book review post": "book-review-post", "book reel": "book-reel", "book carousel": "book-carousel", "topic reel": "topic-reel"}
BAD_HOSTS = re.compile(r"(wikipedia|wikimedia|wikidata|archive|google|youtube|amazon|goodreads|facebook|twitter|x|doi|jstor|worldcat|isni|viaf|loc|imdb)\.(org|com|gov)$"
                       r"|(d-nb\.info|idref\.fr|nkp\.cz|bnf\.fr|bne\.es|nli\.org\.il|nla\.gov\.au|ndl\.go\.jp|sbn\.it|libris\.kb\.se|id\.worldcat\.org)$")       # library catalogues: slow, no text
GOOD_HOSTS = re.compile(r"(plato\.stanford\.edu|iep\.utm\.edu|britannica\.com|worldhistory\.org|gutenberg\.org|classics\.mit\.edu|accesstoinsight\.org"
                        r"|metmuseum\.org|unesco\.org|poetryfoundation\.org|\.edu|\.ac\.uk|bbc\.co\.uk|bbc\.com|theguardian\.com|nytimes\.com)$")


class Stop(RuntimeError):
    """Something needs Khushal, or can't be made today."""


# ---------------------------------------------------------------- prompts (a changed text needs a new version number)
PICK = Prompt("soulnity.topic", "1", "pick the Soulnity topic", """You choose the daily philosophy or history topic for @_soulnity.

{guide}

Never pick anything close to these earlier posts: {done}

Choose the 3 best topics, best first, by the scores above. Each needs an English Wikipedia page of its own. Answer with JSON only:
{{"topics": [{{"topic": "2 to 6 words", "wikipedia": "exact page title", "surprise": "one sentence", "use_today": "one sentence"}}]}}""")

IDEAS = Prompt("soulnity.book_ideas", "2", "plan ten days on a book", """Plan 10 days of Instagram posts about the book '{title}' by {author}.
""" + DATA_RULE + """
{guide}

Name 14 ideas, all different, in the order to post them: the first 10 that pass a fact check are used. Use only ideas that the source below
says outright, in its own strength. The first is the most surprising one.
{source}
Answer with JSON only: {{"ideas": [{{"idea": "one plain sentence", "reel": "the story or example to tell", "carousel": "what to teach and how to use it"}}]}}""")

FACTS = Prompt("soulnity.facts", "4", "collect facts", """Collect facts for a short post about: {about}
""" + DATA_RULE + """
{source}
Write 16 facts that help to tell it as a story with detail: who, where, when, what happened first and next, what was said, why, and what came of it. Look for: one real moment with a year or a place, one exact number, the reason behind it, and a doubt people have with its answer. All of them belong to this one subject. Begin with those a reader would find on more than one of the pages. One plain sentence each, everyday
English, exact names and numbers, no opinions of your own. Each one must say something: what happened, what was said, why, or how to do it. Never
"the page mentions" or "he talks about". Each must stand on its own and be said outright on a page. Answer with JSON only: {{"facts": ["..."]}}""")

WRITE = Prompt("soulnity.write", "4", "write a Soulnity post", """Write one {kind} for @_soulnity about: {about}

FACTS (the only facts you may use; give their number in "fact"):
{facts}

{rules}

# The first page
The title of the first slide, or the cover_title of a reel, is a hook: 3 to 5 words, 30 characters at most. It must fit on one or two short lines.

# A good example (learn the shape and pace, do not reuse its topic, lines or pictures)
{example}

{fixes}Answer with the JSON of the {kind} only.""")


STORY_CHECK = Prompt("soulnity.story_check", "2", "check a told story against its facts", """You check a post before it goes on Instagram. It is a story, told aloud to one listener.
""" + DATA_RULE + """
SOURCE:
{source}

LINES:
{lines}

A line fails only when it claims something that the SOURCE does not say, or says it stronger: an event, a number, a place, a cause, a feeling, a
quote, a scene. Read the whole SOURCE for each line: a line also fails when any sentence there says otherwise, above all about where, when or who. The same thing in other words or in the present tense is fine. These are not claims, so never fail a line for them: a question, "you
may say", a doubt of the listener, "here is the surprising part", a word about the listener's own day, a lesson that follows from the story.
Check every numbered line, one entry each. Answer with JSON only:
{{"checks": [{{"n": 1, "ok": true, "why": "a few words"}}]}}""")


# ---------------------------------------------------------------- small helpers
def cfg():
    return status.cfg()


def day_dir(day):
    return KIT / "days" / day.isoformat()


def rules(*names):
    return "\n\n".join((KIT / "_shared" / f"{n}.md").read_text(encoding="utf-8") for n in names)


def master(part):
    """Khushal's own script prompt, shared with Mira's script agent: its RESEARCH part or its SCRIPT part."""
    text = (MIRA / "mira" / "agents" / "prompts" / "story_master.md").read_text(encoding="utf-8")
    return text.split("# SCRIPT\n")[1].strip() if part == "script" else text.split("# SCRIPT\n")[0].split("# RESEARCH\n")[1].strip()


def write_file(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def load_day(day):
    path = day_dir(day) / "day.json"
    if not path.is_file():
        return {"posts": {}}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:      # without its memory it could post twice, so it stops
        raise Stop(f"{path.name} can't be read, so nothing is posted: {exc}") from exc


def save_day(o, day, rec):
    write_file(day_dir(day) / "day.json", redact(json.dumps(rec, ensure_ascii=False, indent=1), o.env))


def posted_titles():
    """Everything that went out before: this kit's log and Mira's own two lists."""
    log = (KIT / "log" / "posted.md").read_text(encoding="utf-8")
    out = [r.split("|")[4].strip() for r in log.splitlines() if re.match(r"\| \d{4}-", r)]
    for name in ("cloud.json", "soulnity.json"):
        try:
            hist = json.loads((MIRA / "cloud" / name).read_text(encoding="utf-8")).get("history", [])
            out += [h["topic"] for h in hist if h.get("topic")]
        except (OSError, ValueError):
            continue
    return out


def running():
    return next((b for b in status.books() if b.get("status") == "running"), None)


# ---------------------------------------------------------------- reading: at least two different websites
def host(url):
    return re.sub(r"^www\.", "", urllib.parse.urlsplit(url).netloc.lower())


def wiki(title):
    return "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.strip().replace(" ", "_"))


def outside_links(url):
    """The pages a Wikipedia article cites, best known first. Real links, never ones a model made up."""
    title = urllib.parse.unquote(url.rsplit("/", 1)[1])
    try:
        got = get_json("https://en.wikipedia.org/w/api.php", retries=2, params={
            "action": "query", "prop": "extlinks", "titles": title, "ellimit": "300", "redirects": "1", "format": "json", "formatversion": "2"})
        links = [x["url"] for p in got["query"]["pages"] for x in p.get("extlinks", [])]
    except (ClassifiedError, ValueError, KeyError, TypeError):
        return []
    links = ["https:" + u if u.startswith("//") else u.replace("http://", "https://", 1) for u in links]
    links = [u for u in dict.fromkeys(links) if u.startswith("https://") and not BAD_HOSTS.search(host(u)) and not u.lower().endswith((".pdf", ".jpg"))]
    return sorted(links, key=lambda u: not GOOD_HOSTS.search(host(u)))


def sources(o, first_url, must, links=outside_links, most=4, least=2):
    """[(url, text)]: the first page and up to three others, each from a different website and really about it."""
    read = o.fetch or lessons.read_page
    text = read(first_url)
    if len(text) < lessons.READABLE:
        raise Stop(f"there is no readable page at {first_url}")
    out, hosts = [(first_url, text)], {host(first_url)}
    for url in links(first_url)[:25]:
        if len(out) >= most:
            break
        if host(url) in hosts:
            continue
        text = read(url)
        if len(text) >= 1500 and all(m.lower() in text.lower() for m in must):
            out.append((url, text))
            hosts.add(host(url))
    if len(out) < least:
        raise Stop("only one website could be read, and every fact needs two")
    return out


def own_pages(o, urls, about="", each=14000, least=2):
    """[(url, text)], one per website, from the pages listed in book.md: for a book without a Wikipedia page of its own.
    With `about`, only the passages closest to that idea; without it, the opening of every page."""
    read, by_host = o.fetch or lessons.read_page, {}
    for url in urls:
        text = read(url)
        if len(text) > 800:
            by_host.setdefault(host(url), []).append((url, text))
    if len(by_host) < least:
        raise Stop("too few of this book's websites could be read")
    if not about:
        return [(rows[0][0], "\n\n".join(t[:3000] for _, t in rows)) for rows in by_host.values()]
    wanted = {w[:6].lower() for w in re.findall(r"[A-Za-z]{5,}", about)}
    out = []
    for rows in by_host.values():
        parts = [(url, t[i:i + 3500]) for url, t in rows for i in range(0, len(t), 3300)]
        parts.sort(key=lambda p: -sum(min(3, p[1].lower().count(w)) for w in wanted))
        out.append((parts[0][0], "\n\n".join(t for _, t in parts)[:each]))
    return out


def book_pages(o, b, about):
    urls = (b.get("pages") or "").split()
    return own_pages(o, urls, about, least=1) if urls else sources(o, b["page"], [b["author"].split()[-1]], least=1)


def packed(pages, each=14000):
    return "\n\n".join(fence(f"PAGE {i}, {host(u)}", t[:each]) for i, (u, t) in enumerate(pages, 1))


# a "fact" that only says that somebody talks about something carries no post
EMPTY = re.compile(r"\b(the|this) (text|page|article|source|discussions?|passage|interview)s? (\w+ )?(mention|highlight|discuss|describe|state|cover|note|explain)"
                   r"|\b(discuss(es|ed)?|talks? about|emphasi[sz]es? the importance|is a concept)\b", re.I)


def facts(o, about, pages, first_number=1, least=3, sites=2):
    """Facts that Mira's own line check finds on the pages, those on two websites first. With sites=1, facts found on
    one of them fill the list up; a fact found on none is always dropped."""
    def read(raw):
        got = [lessons.plain(f) for f in (raw or {}).get("facts", []) if isinstance(f, str) and f.strip() and not EMPTY.search(f)]
        if len(got) < least:
            raise LLMError("Too few facts came back.")
        return got[:16]
    found = o.gateway.run(FACTS, about=about, source=packed(pages), validate=read)
    proof = {f: [] for f in found}
    for url, text in pages:
        for f, ok in zip(found, carousel.check(o, text, found, limit=lessons.LONGEST)):
            if ok and not lessons.invented(f, text):
                proof[f].append(url)
    good = [(f.replace("|", "/"), u) for f, u in proof.items() if len(u) >= 2]
    if sites == 1:
        good += [(f.replace("|", "/"), u) for f, u in proof.items() if len(u) == 1]
    if len(good) < least:
        raise Stop(f"only {len(good)} facts were found on {'two websites' if sites > 1 else 'the pages'}")
    return [f"- F{n}: {f} | " + " | ".join(u[:3]) for n, (f, u) in enumerate(good, first_number)]


# ---------------------------------------------------------------- writing
def tidy(x):
    """Small repairs in code, so a good text is not thrown away for a picture that stands 20 pixels too far out."""
    if isinstance(x, str):
        return lessons.plain(x).replace("\u2013", "-")
    if isinstance(x, list):
        return [tidy(v) for v in x]
    if not isinstance(x, dict):
        return x
    if x.get("prop") in scene.PROPS:
        w, h = scene.size_of(x["prop"])
        x0, y0, x1, y1 = scene.AREA
        try:
            k = min(max(float(x.get("size", 1)), .2), 3, (x1 - x0) / w, (y1 - y0) / h)
            x = {**x, "size": round(k, 3), "x": round(min(max(float(x["x"]), x0 + w * k / 2), x1 - w * k / 2)),
                 "y": round(min(max(float(x["y"]), y0 + h * k), y1))}
        except (KeyError, TypeError, ValueError):
            pass
        return x
    return {k: v if k in ("slug", "hashtags", "fact") else tidy(v) for k, v in x.items()}


def lines_of(post):
    """(text, fact numbers) of everything that claims something."""
    if post["type"] == "reel":
        rows = [(q["say"], q["fact"]) for q in post["lines"]]
    else:
        rows = [(" ".join([str(s.get(k, "")) for k in ("title", "body", "quote")] + list(s.get("items", []))), s["fact"])
                for s in post["slides"] if s.get("fact")]
    return [(t, [f] if isinstance(f, str) else f) for t, f in rows]


TAGS = {"book": ["#books", "#reading", "#philosophy"], "topic": ["#philosophy", "#history", "#wisdom"]}
PLAIN_ART = {"seed": 3, "items": [{"prop": "sun", "x": 790, "y": 560, "size": .8}, {"prop": "hills", "x": 540, "y": 1000, "size": 1.1},
                                  {"prop": "ground", "x": 540, "y": 1140, "size": 1.2}]}


def letters(x):
    """Only signs the fonts can draw: an unusual letter loses its mark, an emoji goes."""
    if isinstance(x, str):
        x = re.sub(r"\s*\u2014\s*", ", ", x)
        x = "".join(c if LETTERS.fullmatch(c) else "".join(k for k in unicodedata.normalize("NFKD", c) if LETTERS.fullmatch(k)) for c in x)
        return re.sub(r" {2,}", " ", x).strip()
    if isinstance(x, list):
        return [letters(v) for v in x]
    return {k: letters(v) for k, v in x.items()} if isinstance(x, dict) else x


def sentences(t):
    return re.split(r"(?<=[.!?])\s+", t.strip())


def cut(t, limit):
    """Whole sentences up to the limit. A single sentence that is too long stays, for the checker to see."""
    out = ""
    for s in sentences(t):
        if out and count(f"{out} {s}") > limit:
            break
        out = f"{out} {s}".strip()
    return out


def good_art(a):
    """The picture without the things the painter does not know, or None when too little is left."""
    items = a.get("items") if isinstance(a, dict) else None
    items = [i for i in items if isinstance(i, dict) and not scene.problems({"items": [i, i]})][:14] if isinstance(items, list) else []
    return {"seed": a["seed"] if isinstance(a.get("seed"), int) else 3, "items": items} if len(items) >= 2 else None


def front(title, topic):
    """A first-page title that stays within two lines."""
    title = title.strip() if isinstance(title, str) else ""
    return title if 0 < len(title) <= COVER and count(title) <= most(6) else (topic if len(topic) <= COVER else topic[:COVER].rsplit(" ", 1)[0])


def four_words(topic):
    words = topic.split()
    words = (words[1:] if len(words) > 4 and words[0].lower() == "the" else words)[:4]
    while len(words) > 1 and words[-1].lower() in ("on", "of", "the", "a", "an", "and", "in", "to", "for", "by", "with", "from", "is"):
        words.pop()
    return " ".join(words)


def real_quote(text, truth):
    """True when a checked fact holds these words between quotation marks: our own summary is never shown as a quote."""
    said = [lessons.plain(q).lower().strip(" .,") for v in truth.values() for q in re.findall(r"[\"\u201c]([^\"\u201d]+)[\"\u201d]", v)]
    words = lessons.plain(text).lower().strip(" .,\"'\u201c\u201d")
    return bool(words) and any(words in q for q in said)


def repair(post, kind, known, truth=None):
    """Puts small slips right in code: tags, lengths, signs, pictures and fact numbers. Never adds a claim."""
    post = letters(post)
    about = post["about"]
    post["topic"] = four_words(str(post.get("topic") or "Soulnity"))
    slug = re.sub(r"[^a-z0-9]+", "-", str(post.get("slug") or post["topic"]).lower()).strip("-")[:50].strip("-")
    post["slug"] = slug if len(slug) > 2 else kind
    tags = post.get("hashtags")
    tags = tags if isinstance(tags, list) else str(tags or "").split()
    tags = list(dict.fromkeys("#" + re.sub(r"\W", "", str(t))[:30] for t in tags if len(re.sub(r"\W", "", str(t))) > 1))[:6]
    post["hashtags"] = tags if len(tags) >= 3 else list(dict.fromkeys(tags + TAGS[about]))[:6]
    if isinstance(post.get("caption"), str) and len(post["caption"]) > 1200:
        post["caption"] = post["caption"][:1200].rsplit(".", 1)[0] + "."

    def ref(q):
        """Fact numbers that exist. None left: the line is held against all the facts, so it is still checked."""
        f = q.get("fact")
        f = [x for x in ([f] if isinstance(f, str) else f if isinstance(f, list) else []) if x == "own" or x in known]
        q["fact"] = f or list(known)
    if post["type"] == "reel":
        out = []
        for q in post.get("lines") if isinstance(post.get("lines"), list) else []:
            if not isinstance(q, dict) or not isinstance(q.get("say"), str) or not q["say"].strip():
                continue
            ref(q)
            q["art"] = good_art(q.get("art")) or (PLAIN_ART if not out else "same")
            parts = sentences(q["say"])
            if count(q["say"]) > most(20 if out else 12) and len(parts) > 1:      # two sentences become two lines
                half = max(1, len(parts) // 2)
                out.append({**q, "say": " ".join(parts[:half])})
                q = {**q, "say": " ".join(parts[half:]), "art": "same"}
                q.pop("say_as", None)
                out[-1].pop("say_as", None)
            out.append(q)
        post["lines"] = out
        post["cover_title"] = front(post.get("cover_title"), post["topic"])
        say = post["end"].get("say") if isinstance(post.get("end"), dict) else post.get("end")
        post["end"] = {"say": say if isinstance(say, str) and 0 < count(say) <= most(14) else "What would you change today?"}
        return post
    out = []
    for q in post.get("slides") if isinstance(post.get("slides"), list) else []:
        if not isinstance(q, dict) or q.get("layout") not in LIMITS:
            continue
        if q["layout"] in ("cover", "end"):
            q.pop("fact", None)
            q["art"] = good_art(q.get("art")) or PLAIN_ART
            q["sub"] = q["sub"] if isinstance(q.get("sub"), str) and 0 < count(q["sub"]) <= most(LIMITS[q["layout"]]["sub"]) else "Save this for later"
        else:
            ref(q)
            if q["layout"] == "quote" and truth is not None and not real_quote(str(q.get("quote", "")), truth):
                q.update(layout="text", title="In one line", body=str(q.pop("quote", "")).strip(" \"\u201c\u201d"))
                q.pop("source", None)
            if q["layout"] == "idea":
                q["art"] = good_art(q.get("art"))
                if not q["art"]:
                    q.pop("art")
                    q["layout"] = "text"
            if isinstance(q.get("body"), str):
                q["body"] = cut(q["body"], most(LIMITS[q["layout"]]["body"]))
            if isinstance(q.get("items"), list):
                q["items"] = q["items"][:5]
        out.append(q)
    first = next((q for q in out if q["layout"] == "cover"), {"layout": "cover", "sub": "Save this for later", "art": PLAIN_ART})
    last = next((q for q in out if q["layout"] == "end"), {"layout": "end", "title": "Keep this one close", "sub": "Save this for later", "art": PLAIN_ART})
    first["title"] = front(first.get("title"), post["topic"])
    post["slides"] = [first, *[q for q in out if q["layout"] not in ("cover", "end")][:7], last]
    return post


def ours(line):
    """A line that may be our own: a question, a doubt, or a word to the listener. Anything that tells an event is checked."""
    return not re.search(r"\d", line) and bool(re.search(r"\?|\b(you|your|we|us|our|I|my)\b", line, re.I))


def story_check(o, source, lines):
    """Mira's line check for a told story. A line without an answer counts as not proven."""
    got = o.gateway.run(STORY_CHECK, source=source, lines="\n".join(f"{i}: {x}" for i, x in enumerate(lines, 1)), validate=carousel._verdicts, temperature=0)
    return [got.get(i, False) for i in range(1, len(lines) + 1)]


def unproven(o, post, truth):
    """Which lines, and whether the title and caption, say more than the facts do."""
    rows = post["lines"] if post["type"] == "reel" else post["slides"]
    asked = [q for q in rows if q.get("fact") and (any(x != "own" for x in q["fact"]) or "say" in q and not ours(q["say"]))]
    says = {id(q): q["say"] if "say" in q else " ".join([str(q.get(k, "")) for k in ("title", "body", "quote")] + list(q.get("items", []))) for q in asked}
    title = post["cover_title"] if post["type"] == "reel" else rows[0]["title"]
    source = "\n".join(truth.values())
    lines = [*(says[id(q)] for q in asked), title, post["caption"].replace("\n", " ")]
    ok = [good and not lessons.invented(t, source) for t, good in zip(lines, (story_check if post["type"] == "reel" else carousel.check)(o, source, lines))]
    if title == post["topic"]:      # only the name of the book or topic
        ok[-2] = True
    return [q for q, good in zip(asked, ok) if not good], ok[-2], ok[-1]


def fact_line(key, text):
    return {"say": text, "fact": [key], "art": "same"}


def fact_slide(key, text, n=0):
    return {"layout": "text", "title": ("Worth knowing", "Here is why", "Keep this in mind")[n % 3], "body": text, "fact": [key]}


def safe_caption(post, truth):
    return f"{post['topic']}.\n\n" + " ".join(list(truth.values())[:3:2]) + "\n\nSave this for later."


LEANS = re.compile(r"(he|she|they|it|this|that|these|those|his|her|their|its|but|so|then|instead)\b", re.I)


def with_leaning(rows, wrong):
    """A line that goes takes the next ones with it when they lean on it: "He said" must not end up about another person."""
    out, gone, known = [], False, set()
    for q in rows:
        text = str(q.get("say") or q.get("body") or "")
        names = set(re.findall(r"\b[A-Z][a-z]{2,}", text))
        if q in wrong:
            gone = bool(names - known - {"But", "And", "The", "Then", "Here", "You", "Yet", "Now", "What", "Why", "This", "That"})      # it brought in somebody new
            out.append(q)
        elif gone and LEANS.match(text):
            out.append(q)
        else:
            gone, known = False, known | names
    return out


def salvage(post, truth, wrong=(), title_ok=True, caption_ok=True):
    """What is true stays. A line that isn't proven goes, and a checked fact, word for word, takes its place when too few are left."""
    spare = {k: v for k, v in truth.items() if count(v) <= 26}
    if post["type"] == "reel":
        kept, art = [], None
        wrong = with_leaning(post["lines"], [*wrong, *(q for n, q in enumerate(post["lines"]) if count(q["say"]) > most(20 if n else 12))])
        for q in post["lines"]:
            if q in wrong:
                art = art or (q["art"] if q["art"] != "same" else None)
                continue
            if q["art"] == "same" and art:
                q = {**q, "art": art}
            art = None
            kept.append(q)
        said = {x for q in kept for x in q["fact"]}
        for k, v in spare.items():
            if len(kept) >= 5 and sum(count(q["say"]) for q in kept) >= 45:
                break
            if k not in said:
                kept.append(fact_line(k, v))
        if kept and count(kept[0]["say"]) > most(12):       # the first line is a short one
            kept.insert(0, {"say": f"{post['topic']}.", "fact": ["own"], "art": "same"})
        arts = sum(q["art"] != "same" for q in kept)
        if kept and kept[0]["art"] == "same":
            kept[0] = {**kept[0], "art": PLAIN_ART}
            arts += 1
        for i in range(len(kept) - 1, 0, -1):
            if arts < 2 and kept[i]["art"] == "same":
                kept[i] = {**kept[i], "art": {**PLAIN_ART, "seed": 8}}
                arts += 1
        post = {**post, "lines": kept[:16]}
        if not title_ok:
            post["cover_title"] = front("", post["topic"])
    else:
        first, *middle, last = post["slides"]
        wrong = with_leaning(middle, wrong)
        probe = {**post, "caption": "x" * 50}
        middle = [q for q in middle if q not in wrong and not check({**probe, "slides": [first, q, q, last]})]
        said = {x for q in middle for x in q["fact"]}
        for k, v in spare.items():
            if len(middle) >= 3:
                break
            if k not in said:
                middle.append(fact_slide(k, v, len(middle)))
        if not title_ok:
            named = [q["title"] for q in middle if q["layout"] == "idea" and len(q["title"]) <= COVER]      # proven with its slide
            first = {**first, "title": front(named[0] if named else "", post["topic"])}
        post = {**post, "slides": [first, *middle, last]}
    if not caption_ok or not isinstance(post.get("caption"), str) or len(post["caption"]) < 40:
        post["caption"] = safe_caption(post, truth)
    return post


def truth_of(fact_lines):
    return {re.match(r"- (F\d+)", f)[1]: letters(f.split(": ", 1)[1].split(" | ")[0]) for f in fact_lines}


def plain_post(kind, about, topic, truth):
    """A short post from checked facts alone, word for word: for when Gemini gives nothing usable."""
    shape = "reel" if kind.endswith("reel") else "carousel"
    post = {"type": shape, "about": about, "topic": four_words(topic), "caption": ""}
    post.update({"lines": []} if shape == "reel" else {"slides": []})
    return salvage(repair(post, kind, dict.fromkeys(truth, 1)), truth, caption_ok=False)


def mood_for(post, folder):
    """The feeling of a reel: "calm" unless the writer named another, and never an emotional reel right after an emotional one."""
    mood = post.get("mood") if post.get("mood") in ("sad", "hopeful", "wonder") else "calm"
    earlier = [p for day in sorted((KIT / "days").glob("*-*-*")) if day.name <= folder.name for p in (day / "book-reel.json", day / "topic-reel.json") if p.is_file()]
    if mood != "calm" and earlier and json.loads(earlier[-1].read_text(encoding="utf-8")).get("mood", "calm") != "calm":
        return "calm"
    return mood


def spoken(post):
    """Spoken words of a reel; 0 for no post and for a carousel, which has no length to reach."""
    return sum(count(q["say"]) for q in post["lines"]) if post and post["type"] == "reel" else 0


def write_post(o, kind, about, about_text, fact_lines, folder):
    """The JSON of one post. Small slips are repaired here; bigger ones go back to the writer once, and what is still
    wrong after that is cut or swapped for a checked fact. So a post is only lost when it can't be made true."""
    shape = "reel" if kind.endswith("reel") else "carousel"
    example = (KIT / "samples" / "day" / ("story-reel.json" if shape == "reel" else f"{kind}.json")).read_text(encoding="utf-8")
    truth = truth_of(fact_lines)
    known = dict.fromkeys(truth, 1)
    fixes, best = "", None
    for last in (False, True):
        try:
            raw = o.gateway.run(WRITE, kind=shape, about=about_text, facts=fence("FACTS", "\n".join(f"{k}: {v}" for k, v in truth.items())),
                                rules=("# SCRIPT\n" + master("script") + "\n\n" if shape == "reel" else "") + rules("writing", "storytelling", f"{shape}-guide", "picture-guide"),
                                example=json.dumps(json.loads(example), ensure_ascii=False), fixes=fixes,
                                validate=lambda x: x if isinstance(x, dict) else {})
            post = repair({**tidy(raw), "type": shape, "about": about}, kind, known, truth)
            found = check(post, known)
            if found and last:
                post = salvage(post, truth)
            if not found or last and not check(post, known):        # does each line say only what the facts say?
                wrong, title_ok, caption_ok = unproven(o, post, truth)
                good = salvage(post, truth, wrong, title_ok, caption_ok) if wrong or not title_ok or not caption_ok else post
                if not check(good, known) and (best is None or spoken(good) >= spoken(best)):
                    best = good
                short = shape == "reel" and spoken(good) < LONG_REEL
                if best and len(wrong) <= 1 and title_ok and not short:         # little was wrong: no second question to Gemini
                    break
                found += [f"the reel has only {spoken(good)} spoken words that hold. Write 105 to 135 in 11 to 15 lines: add detail from the FACTS, no filler"] if short else []
                found += [f'"{q.get("say") or q.get("title") or q.get("quote")}" says more than the facts do' for q in wrong]
                found += [] if title_ok else ["the first-page title says more than the facts do"]
        except (ClassifiedError, ValueError):
            if best:
                break
            raise
        fixes = ("Your last answer was:\n" + json.dumps(raw, ensure_ascii=False)[:9000] + "\n\nFix only these problems:\n- "
                 + "\n- ".join(dict.fromkeys(found + check(post, known, strict=True)[:6])) + "\n\n")
    if not best:
        raise Stop(f"{kind} could not be put right: " + "; ".join(found[:3]))
    if shape == "reel":
        best["mood"] = mood_for(best, folder)
    write_file(folder / f"{kind}.json", json.dumps(best, ensure_ascii=False, indent=1))
    return best


def leftover(o, day, kind):
    """A post of this kind that was written on an earlier day and never went up. None when Instagram can't be asked."""
    done = {lessons.plain(t).lower() for t in posted_titles()} if kind == "topic-reel" else set()
    up = None
    for path in sorted((KIT / "days").glob(f"*/{kind}.json"), reverse=True):
        try:
            then = dt.date.fromisoformat(path.parent.name)
            post = json.loads(path.read_text(encoding="utf-8"))
            if then >= day or load_day(then)["posts"].get(kind, {}).get("status") == "posted" or str(post["topic"]).lower() in done:
                continue
            if any(json.loads(p.read_text(encoding="utf-8")).get("from") == str(then) for p in (KIT / "days").glob(f"*/{kind}.json")):
                continue                                            # it was used before
            up = cloud.recent_posts(o.env, ACCOUNT, limit=50) if up is None else up
            if cloud._same_post(up, caption(then, kind)):
                continue
            refs = [q["fact"] for q in post.get("lines") or post.get("slides") if q.get("fact")]
            known = {x: 1 for f in refs for x in ([f] if isinstance(f, str) else f) if x != "own"}
            post = {**repair(post, kind, known), "from": str(then)}
            if not check(post, known):
                return post
        except (OSError, ValueError, KeyError, TypeError, Stop):
            continue
    return None


def backup(o, day, kind, topic, truth):
    """What goes out when writing failed: an unused post from an earlier day, or a plain one made of checked facts."""
    post = leftover(o, day, kind)
    if post is None and len(truth) >= 3:
        post = plain_post(kind, kind.split("-")[0], topic, truth)
        if check(post, dict.fromkeys(truth, 1)):
            post = None
    if post is None:
        return ""
    write_file(day_dir(day) / f"{kind}.json", json.dumps(post, ensure_ascii=False, indent=1))
    return f"a post written on {post['from']}" if post.get("from") else "a plain post from the checked facts"


def waiting_topics():
    """Topics that were written and never went up: they are kept as backups, so they are not picked again."""
    out = []
    for path in (KIT / "days").glob("*/topic.md"):
        if not (path.parent / "topic-reel.json").is_file():
            continue
        out.append(path.read_text(encoding="utf-8").splitlines()[0].lstrip("# ").strip())
    return list(dict.fromkeys(out))


def topic_words(o, day, folder):
    """Today's topic, with backups: the first one whose facts hold is used."""
    done = "; ".join([*posted_titles()[-120:], *waiting_topics()]) or "nothing yet"

    def read(raw):
        got = [t for t in (raw or {}).get("topics", []) if isinstance(t, dict) and t.get("topic") and t.get("wikipedia")]
        if not got:
            raise LLMError("No topic came back.")
        return got[:3]
    why, topics = [], o.gateway.run(PICK, guide=rules("topics"), done=done, validate=read)
    for sites, t in [(2, t) for t in topics] + [(1, t) for t in topics[:1]]:      # two websites; one good page only when all failed
        word = max(re.findall(r"[A-Za-z]{4,}", t["wikipedia"]) or [t["wikipedia"]], key=len)
        try:
            lines = facts(o, f"{t['topic']}. {t.get('surprise', '')}", sources(o, wiki(t["wikipedia"]), [word], least=sites), first_number=51, sites=sites)
        except Stop as exc:
            why.append(f"{t['topic']}: {exc}")
            continue
        write_file(folder / "topic.md", f"# {t['topic']}\n\n- Surprise: {t.get('surprise', '')}\n- Use today: {t.get('use_today', '')}\n"
                   + "".join(f"- Not used, {w}\n" for w in why))
        return t["topic"], f"{t['topic']}. The surprise: {t.get('surprise', '')} The use today: {t.get('use_today', '')}", lines
    raise Stop("no topic passed: " + " | ".join(why))


FAILS = (Stop, ClassifiedError, ValueError, StopIteration, KeyError, IndexError, TypeError, AttributeError)


def words(o, day, todo):
    """Write everything today still needs. One post failing does not stop the others, and a backup takes its place."""
    folder, problems = day_dir(day), []
    need = [k for k in todo if k != "book-review-post" and not (folder / f"{k}.json").is_file()]
    old = (folder / "facts.md").read_text(encoding="utf-8").splitlines() if (folder / "facts.md").is_file() else []
    have = [x for x in old if x.startswith("- F")]

    def keep(new):
        have.extend(new)
        write_file(folder / "facts.md", "# Checked facts for this day\n\nEach one was found on the pages named behind it.\n\n" + "\n".join(have) + "\n")

    def write(kind, about, about_text, mine, topic, truth):
        try:
            write_post(o, kind, about, about_text, mine, folder)
        except FAILS as exc:
            used = backup(o, day, kind, topic, truth)
            problems.append(f"{kind}: {exc}" + (f" Used {used}." if used else ""))
    book_need = [k for k in need if k.startswith("book")]
    if book_need:
        try:
            book = running()
            n = (day - dt.date.fromisoformat(book["start"])).days
            rows = [[c.strip() for c in r.strip("|").split("|")] for r in (KIT / "books" / book["folder"] / "book.md").read_text(encoding="utf-8").splitlines()
                    if re.match(r"\| \d+ \|", r)]
            idea = next(r for r in rows if r[0] == str(n))
            mine, why = [x for x in have if int(re.match(r"- F(\d+)", x)[1]) < 51 and not EMPTY.search(x)], ""
            if len(mine) < 5:       # none yet, or too thin to carry two posts
                try:
                    mine = facts(o, f"the book '{book['title']}' by {book['author']}, and this idea in it: {idea[1]}", book_pages(o, book, " ".join(idea[1:4])), first_number=2, sites=1)
                    mine.insert(0, f"- F1: {letters(idea[1])} | {book['page']}")        # the day's idea was checked when the book was planned
                    have[:] = [x for x in have if int(re.match(r"- F(\d+)", x)[1]) > 50]
                    keep(mine)
                except FAILS as exc:
                    why = str(exc)
            # the ideas in the plan were checked when the book was planned: today's and a few around it can carry a plain post
            plan = [r for r in rows if int(r[0]) <= max(n, 5)][-5:][::-1]
            truth = truth_of(mine) if len(mine) >= 3 else {f"F{i}": letters(r[1]) for i, r in enumerate(sorted(plan, key=lambda r: r[0] != str(n)), 1)}
            for k in book_need:
                if len(mine) < 3:
                    used = backup(o, day, k, book["title"], truth)
                    problems.append(f"{k}: {why}" + (f" Used {used}." if used else ""))
                    continue
                angle = idea[2] if k == "book-reel" else idea[3]
                write(k, "book", f"the book '{book['title']}' by {book['author']}. The idea of the day: {idea[1]} For this post: {angle}", mine, book["title"], truth)
        except FAILS as exc:
            problems.append(f"the book posts: {exc or 'this day is missing in book.md'}")
    if "topic-reel" in need:
        try:
            topic, about, mine = topic_words(o, day, folder)
            have = [x for x in have if int(re.match(r"- F(\d+)", x)[1]) < 51]
            keep(mine)
            write("topic-reel", "topic", about, mine, topic, truth_of(mine))
        except FAILS as exc:
            used = backup(o, day, "topic-reel", "", {})
            problems.append(f"the topic reel: {exc}" + (f" Used {used}." if used else ""))
    return problems


# ---------------------------------------------------------------- painting
def review(o, day, painter=None):
    """The one-picture book review, in the design Mira already uses. Made by Mira, not posted by her."""
    folder, book = day_dir(day), running()
    own = folder / ".review"
    mini = copy.copy(o)
    mini.settings = dataclasses.replace(o.settings, data_dir=own)
    if book.get("pages"):       # the review reads the book's own pages in place of Wikipedia
        about = "\n\n".join((o.fetch or lessons.read_page)(u)[:6000] for u in book["review"].split())
        mini.fetch = lambda url: about
    idea = carousel.add_idea(own, f"{book['title']} by {book['author']}", "soulnity")
    carousel.make(mini, idea["id"], "auto", what_to_make="review", space="soulnity", post_now=False, **({"painter": painter} if painter else {}))
    made = carousel.load(own, "soulnity")["posts"][-1]
    out = folder / "book-review-post"
    out.mkdir(parents=True, exist_ok=True)
    shutil.copy(carousel.folder(own, "soulnity") / made["id"] / "01.jpg", out / "01.jpg")
    write_file(folder / "book-review-post.json", json.dumps({"type": "review", "topic": book["title"], "text": made["caption"]}, ensure_ascii=False, indent=1))
    shutil.rmtree(own, ignore_errors=True)      # only this small folder that was made a moment ago


def files_of(day, kind):
    folder = day_dir(day)
    return [folder / f"{kind}.mp4"] if kind.endswith("reel") else sorted((folder / kind).glob("[0-9][0-9].jpg"))


def paint(o, day, kind):
    folder = day_dir(day)
    if files_of(day, kind) and all(f.is_file() for f in files_of(day, kind)):
        return
    if kind == "book-review-post":
        return review(o, day)
    tool, out = ("reel.py", f"{kind}.mp4") if kind.endswith("reel") else ("carousel.py", kind)
    done = subprocess.run([sys.executable, str(TOOLS / tool), str(folder / f"{kind}.json"), str(folder / out), "--theme", status.theme_today(day)],
                          env=without_secrets(dict(os.environ)), capture_output=True, text=True, encoding="utf-8", errors="replace")
    if done.returncode:
        raise Stop(f"{kind} could not be painted: {(done.stderr or done.stdout)[-400:]}")


# ---------------------------------------------------------------- the day
def due(day, now, rec):
    """What should go out now: its hour has come, it is not up yet, and it has tries left."""
    out = []
    for kind in [SLOTS[t] for t in status.plan(day)[1]]:
        spot = rec["posts"].get(kind, {})
        h, m = map(int, cfg()["post_times"][kind].split(":"))
        if spot.get("status") in ("posted", "unclear") or now < now.replace(hour=h, minute=m, second=0, microsecond=0):
            continue
        if spot.get("status") == "failed" and (spot["tries"] >= TRIES or now - dt.datetime.fromisoformat(spot["last"]) < GAP):
            continue
        out.append(kind)
    return out


def caption(day, kind):
    data = json.loads((day_dir(day) / f"{kind}.json").read_text(encoding="utf-8"))
    return (data.get("text") or data["caption"] + "\n\n" + " ".join(data["hashtags"]))[:2200]


def settle(o, day, rec):
    """A run that died while sending: ask Instagram whether that post is up."""
    for kind, spot in rec["posts"].items():
        if spot["status"] in ("ready", "sending"):      # left behind by an earlier run
            up = cloud.on_day(cloud.recent_posts(o.env, ACCOUNT, limit=20), day)
            ours = cloud._same_post(up, caption(day, kind))
            if ours:
                spot.update(status="posted", link=ours.get("permalink", ""))
                remember(day, kind)
            elif kind.endswith("reel"):     # Instagram may still be working on the video: never risk a second one
                spot.update(status="unclear", why="The run stopped while posting. Look on Instagram.")
            else:
                spot.update(status="failed", why="The run stopped before Instagram answered, and the post isn't up.")


def make(o, day, now, everything=False):
    rec = load_day(day)
    todo = [SLOTS[t] for t in status.plan(day)[1]]
    ask = o.gateway._once            # every real question, also the ones Mira's gateway repeats

    def counted(*a, **k):
        if rec.get("ai", 0) >= AI_A_DAY:
            raise LLMError(f"Soulnity used her {AI_A_DAY} questions to Gemini for today.", FailureClass.QUOTA_EXHAUSTED)
        rec["ai"] = rec.get("ai", 0) + 1
        return ask(*a, **k)
    o.gateway._once = counted
    try:
        return make_all(o, day, now, rec, todo, everything)
    finally:
        o.gateway._once = ask


def make_all(o, day, now, rec, todo, everything):
    problems, said, lost = words(o, day, todo), [], 0
    for kind in todo if everything else due(day, now, rec):
        if kind != "book-review-post" and not (day_dir(day) / f"{kind}.json").is_file():
            lost += 1
            continue
        try:
            paint(o, day, kind)
            said.append(kind)
        except (Stop, ValueError, ClassifiedError, OSError) as exc:
            lost += 1
            problems.append(f"{kind}: {exc}")
    rec["problems"] = [redact(p, o.env)[:400] for p in problems]
    save_day(o, day, rec)
    return f"Ready: {', '.join(said) or 'nothing new'}." + (" Problems: " + " | ".join(rec["problems"]) if problems else ""), bool(lost)


def note(o, day, now):
    """Mark what is about to be posted. The cloud run saves this to GitHub before send."""
    rec = load_day(day)
    settle(o, day, rec)
    for kind in due(day, now, rec):
        if files_of(day, kind) and all(f.is_file() for f in files_of(day, kind)):
            old = rec["posts"].get(kind, {})
            rec["posts"][kind] = {"status": "ready", "tries": old.get("tries", 0) + 1, "last": now.isoformat(), "why": "", "link": ""}
    save_day(o, day, rec)
    return ", ".join(k for k, s in rec["posts"].items() if s["status"] == "ready") or "nothing"


def remember(day, kind):
    path = KIT / "log" / "posted.md"
    data = json.loads((day_dir(day) / f"{kind}.json").read_text(encoding="utf-8"))
    title = str(data.get("topic", "")).replace("|", "/")
    head, line = "|---|---|---|---|---|\n", f"| {day} | {kind} | {data.get('about', 'book')} | {title} | posted |\n"
    text = path.read_text(encoding="utf-8")
    if line not in text:
        write_file(path, text.replace(head, head + line, 1))


def publish(o, day, kind):
    """To the Soulnity account only. Reels use Mira's reel uploader, pictures her carousel code."""
    if why := carousel.problem(o.env, "soulnity"):
        raise ValueError(why)
    if kind.endswith("reel"):
        # Mira's uploader posts to IG_USER_ID. It gets a copy of the settings in which that name holds the Soulnity account.
        env = {**o.env, "IG_USER_ID": o.env[ACCOUNT].strip(), "IG_USER_ID_2": (o.env.get("IG_USER_ID") or "").strip()}
        env["IG_GRAPH_VERSION"] = env.get("IG_GRAPH_VERSION") or "v26.0"
        for again in (False, True):
            steps = []
            try:
                return a6.upload_instagram(files_of(day, kind)[0], {"metadata": {"caption": caption(day, kind)}}, env, lambda step, *a: steps.append(step))[1] or ""
            except ClassifiedError as exc:
                if "PUBLISHING" in steps:           # Instagram was told to post it: it may be up, so never a second time
                    raise
                if again or exc.failure is not FailureClass.TRANSIENT:
                    raise Stop(f"the video did not reach Instagram: {exc}") from exc
    return carousel.publish(files_of(day, kind), caption(day, kind), o.env, space="soulnity")


def send(o, day, yes=False, post=publish):
    if not (yes or cfg()["auto_post"]):
        raise Stop("Posting is off. Look at the files first, then run send --yes, or set auto_post to true in _shared/settings.json.")
    rec, said, failed = load_day(day), [], []
    up = cloud.on_day(cloud.recent_posts(o.env, ACCOUNT, limit=20), day)
    for kind, spot in rec["posts"].items():
        if spot["status"] != "ready":
            continue
        ours = cloud._same_post(up, caption(day, kind))
        spot["status"] = "sending"
        save_day(o, day, rec)
        try:
            spot.update(link=ours.get("permalink", "") if ours else post(o, day, kind), status="posted")
            said.append(f"{kind}: {spot['link'] or 'posted'}")
        except Exception as exc:  # noqa: BLE001 - one post failing never stops the others
            unsure = isinstance(exc, ClassifiedError) and exc.failure in (FailureClass.AMBIGUOUS_SIDE_EFFECT, FailureClass.TRANSIENT)
            if unsure and not kind.endswith("reel"):        # a picture post is up at once or not at all, so Instagram knows
                try:
                    there = cloud._same_post(cloud.on_day(cloud.recent_posts(o.env, ACCOUNT, limit=20), day), caption(day, kind))
                    unsure = False
                    if there:
                        spot.update(status="posted", link=there.get("permalink", ""), why="")
                        remember(day, kind)
                        save_day(o, day, rec)
                        said.append(f"{kind}: {spot['link']}")
                        continue
                except ValueError:
                    pass
            spot.update(status="unclear" if unsure else "failed", why=redact(str(exc), o.env)[:400])
            failed.append(f"{kind}: {spot['why']}")
        if spot["status"] == "posted":
            remember(day, kind)
        save_day(o, day, rec)
    return " ".join(said) + (" Didn't go out: " + " | ".join(failed) if failed else "") or "Nothing was waiting.", bool(failed)


def book(o, text, start=None, urls=(), review_urls=()):
    """A new book: read about it, plan 10 days, and put it in line. `urls`: pages to read when it has no Wikipedia page,
    from at least two websites; `review_urls`: the ones about the book itself, for the review post."""
    m = re.fullmatch(r"\s*(.{2,140}?)\s+by\s+(.{2,80}?)\s*", text, re.I)
    if not m:
        raise Stop('Write it as "Title by Author".')
    title, author = m[1], m[2]
    slug = slug_of(title)
    path = KIT / "books" / slug / "book.md"
    if path.is_file():
        raise Stop(f"{title} already has a plan in books/{slug}.")
    if urls:
        page, pages = urls[0], own_pages(o, urls)
    else:
        _, page = carousel.book_source(o, title, author)
        if not page:
            raise Stop(f"There is no trusted page about {title}, so its facts can't be checked. Name pages to read with --pages.")
        pages = sources(o, page, [author.split()[-1]])

    def read(raw):
        got = [{k: lessons.plain(i.get(k)).replace("|", "/") for k in ("idea", "reel", "carousel")} for i in (raw or {}).get("ideas", []) if isinstance(i, dict)]
        got = [g for g in got if all(g.values())]
        if len(got) < cfg()["run_days"]:
            raise LLMError("Fewer ideas than days came back.")
        return got
    ideas = o.gateway.run(IDEAS, title=title, author=author, guide=rules("storytelling"), source=packed(pages, 40000 if urls else 14000), validate=read)
    whole = "\n\n".join(t[:40000 if urls else 14000] for _, t in pages)
    ideas = [i for i, ok in zip(ideas, carousel.check(o, whole, [i["idea"] for i in ideas], limit=200000)) if ok]
    if len(ideas) < cfg()["run_days"]:
        raise Stop(f"only {len(ideas)} ideas could be checked, {cfg()['run_days']} are needed. Run it again, or choose a book with more written about it.")
    state = "next" if running() else "running"
    begin = start or (status.today() + dt.timedelta(days=1))
    extra = f"pages: {' '.join(urls)}\nreview: {' '.join(review_urls or urls[:3])}\n" if urls else ""
    rows = "\n".join(f"| {n} | {i['idea']} | {i['reel']} | {i['carousel']} |" for n, i in enumerate(ideas[:cfg()["run_days"]], 1))
    write_file(path, f"---\ntitle: {title}\nauthor: {author}\nstatus: {state}\nstart: {begin if state == 'running' else ''}\npage: {page}\n{extra}---\n"
               f"# {title} - {cfg()['run_days']}-day plan\n\nDay 0 is the review post. Sources read: " + ", ".join(u for u, _ in pages) +
               f"\n\n| Day | The idea | Reel | Carousel |\n|---|---|---|---|\n{rows}\n")
    return f"{title} is planned. " + (f"Review post on {begin}, day 1 the day after." if state == "running" else "It starts when the running book is finished.")


def tries_file():
    return KIT / "books" / "choosing.json"


def tried(day):
    """How often Mira looked for a book today."""
    try:
        rec = json.loads(tries_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    return rec.get("tries", 0) if rec.get("date") == str(day) else 0


def needs_book(day):
    """No book is running, or the last day but one has come and nothing waits."""
    if any(b.get("status") == "next" for b in status.books()):
        return False
    now = running()
    return not now or (day - dt.date.fromisoformat(now["start"])).days >= cfg()["run_days"] - 1


def slug_of(title):
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:50]


def wanted():
    """The first book Khushal named in books/wanted.json that has no plan yet."""
    path = KIT / "books" / "wanted.json"
    rows = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []
    return next((b for b in rows if not (KIT / "books" / slug_of(b["title"]) / "book.md").is_file()), None)


def choose(o, now):
    """Mira picks the next book herself: never one that was posted or had its run, and only one whose ideas pass the checks."""
    day = now.date()
    mine = wanted()
    if not (cfg().get("auto_book") or mine) or not needs_book(day):
        return "No new book is needed.", False
    if tried(day) >= TRIES:
        return "Mira looked for a book twice today and found none. She tries again tomorrow.", False
    write_file(tries_file(), json.dumps({"date": str(day), "tries": tried(day) + 1}))
    h, m = map(int, cfg()["post_times"]["book-review-post"].split(":"))
    start = day if now < now.replace(hour=h, minute=m, second=0, microsecond=0) else day + dt.timedelta(days=1)
    if mine:            # his own choice first; when it fails, it is tried again and never swapped for another book
        return book(o, f"{mine['title']} by {mine['author']}", start, mine.get("pages", []), mine.get("review", [])), False
    done = [*posted_titles(), *lessons.POSTED_BOOKS, *(b["title"] for b in status.books())]
    taken = {lessons.plain(t).split(":")[0].strip().lower() for t in done}
    got = o.gateway.run(lessons.BOOKS, done="; ".join(done[-120:]))
    named = [(str(b["title"])[:140], str(b["author"])[:80]) for b in (got.get("books") if isinstance(got, dict) else None) or []
             if isinstance(b, dict) and b.get("title") and b.get("author")]
    why = []
    for title, author in dict.fromkeys([*named, *lessons.MORE_BOOKS]):
        if title.split(":")[0].strip().lower() in taken:
            continue
        if len(why) >= BOOKS_A_TRY:
            break
        try:
            return "Mira chose a book. " + book(o, f"{title} by {author}", start), False
        except BudgetExceeded:
            raise
        except (Stop, ClassifiedError, ValueError) as exc:
            why.append(f"{title}: {exc}")
    raise Stop("no book passed the checks: " + " | ".join(why))


def next_book(day):
    """When a run is over, close it and start the one that waits."""
    now = running()
    if now and (day - dt.date.fromisoformat(now["start"])).days <= cfg()["run_days"]:
        return
    for b, new in ((now, "done"), (next((b for b in status.books() if b.get("status") == "next"), None), "running")):
        if b:
            path = KIT / "books" / b["folder"] / "book.md"
            text = re.sub(r"(?m)^status:.*$", f"status: {new}", path.read_text(encoding="utf-8"), count=1)
            write_file(path, re.sub(r"(?m)^start:.*$", f"start: {day}", text, count=1) if new == "running" else text)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["book", "choose", "plan", "make", "note", "send"])
    ap.add_argument("text", nargs="?", default="")
    ap.add_argument("--start", type=dt.date.fromisoformat, help="book: the date of its review post")
    ap.add_argument("--pages", nargs="+", default=[], help="book: pages to read, when it has no Wikipedia page")
    ap.add_argument("--review-pages", nargs="+", default=[], help="book: which pages tell about the book itself")
    ap.add_argument("--all", action="store_true", help="make: paint the whole day now")
    ap.add_argument("--yes", action="store_true", help="send: you looked at the files")
    ap.add_argument("--output", type=Path, help="plan: file for GitHub Actions")
    a = ap.parse_args()
    os.chdir(MIRA)
    from mira.config import load_settings
    from mira.orchestrator import Orchestrator
    o, now, bad = Orchestrator(load_settings()), cloud.now_ist(), False
    day = now.date()
    try:
        if a.step == "book":
            said = book(o, a.text, a.start, a.pages, a.review_pages)
        elif a.step == "choose":
            next_book(day)
            said, bad = choose(o, now)
        elif a.step == "plan":
            next_book(day)
            say, _ = status.plan(day)
            ask = needs_book(day) and (not cfg().get("auto_book") or tried(day) >= TRIES)
            ready = due(day, now, load_day(day))
            said = "\n".join(say) + f"\nDue now: {', '.join(ready) or 'nothing'}"
            if a.output:
                with a.output.open("a", encoding="utf-8") as f:
                    f.write(f"post={'true' if ready else 'false'}\nreview={'true' if 'book-review-post' in ready else 'false'}\n"
                            f"ask={'true' if ask else 'false'}\n")
        elif a.step == "make":
            next_book(day)
            said, bad = make(o, day, now, a.all)
        elif a.step == "note":
            said = "About to post: " + note(o, day, now)
        else:
            if a.yes:
                note(o, day, now)
            said, bad = send(o, day, a.yes)
        print(redact(said, o.env))
    except Exception as exc:  # noqa: BLE001 - the message is cleaned before anything is printed
        sys.exit(redact(f"{type(exc).__name__ if not isinstance(exc, Stop) else 'Stopped'}: {exc}", o.env))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
