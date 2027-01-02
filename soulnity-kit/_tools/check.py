"""Checks what the writer wrote, before anything is drawn.

    python _tools/check.py day-folder/book-reel.json --facts day-folder/facts.md

Prints one problem per line and ends with code 1, or prints "pass". Send the problems back to the writer.
"""
import argparse, json, re, sys
from pathlib import Path
import scene

SLACK, COVER = 1.35, 44      # a text may run this far over its word limit; most characters of a first-page title (two lines)
LIMITS = {  # carousel layout: field -> most words
    "cover": {"title": 6, "sub": 6}, "idea": {"title": 8, "body": 28}, "text": {"title": 9, "body": 36},
    "list": {"title": 8}, "quote": {"quote": 24, "source": 9}, "end": {"title": 10, "sub": 9}}
ART = {"cover", "idea", "end"}
BANNED = ["game-changer", "game changer", "unlock", "dive in", "delve", "let that sink in", "in today's world", "tapestry", "timeless wisdom", "journey of self"]
LETTERS = re.compile(r"[\x20-\x7e\u00a0-\u00ff\u2018\u2019\u201c\u201d\u2026]*")


def words(t):
    return len(re.findall(r"[\w'\u2019%-]+", t))


def read_facts(path):
    """facts.md lines look like: - F1: the fact | https://source-one | https://source-two"""
    out = {}
    for m in re.finditer(r"^- (F\d+): (.+)$", Path(path).read_text(encoding="utf-8"), re.M):
        parts = [p.strip() for p in m[2].split(" | ")]
        hosts = {re.sub(r"^https?://(www\.)?", "", p).split("/")[0] for p in parts[1:] if re.match(r"https?://", p)}
        out[m[1]] = len(hosts)
    return out


def most(limit):
    return round(limit * SLACK) + 1


def check(data, facts=None, strict=False):
    """What stops a post. Small things (a few words too many, a worn phrase) only count when `strict`."""
    bad = []

    def text(where, value, limit):
        if not isinstance(value, str) or not value.strip():
            bad.append(f"{where} is missing")
            return
        if words(value) > (limit if strict else most(limit)):
            bad.append(f"{where} has {words(value)} words, the limit is {limit}")
        if not LETTERS.fullmatch(value):
            bad.append(f"{where} has a sign the fonts cannot draw (no long dashes, emojis or marks like a line over a letter)")
        for b in BANNED if strict else ():
            if b in value.lower():
                bad.append(f"{where} uses '{b}', say it in plain words")
        if strict and re.search(r"\bnot (just|only|about)\b.+\b(it's|it is|but)\b", value, re.I):
            bad.append(f"{where} uses the 'not X, it's Y' pattern, say it directly")

    def front(where, value):
        if isinstance(value, str) and len(value) > COVER:
            bad.append(f"{where} has {len(value)} characters, the first page takes {COVER} at most")

    def fact(where, ref):
        for r in ([ref] if isinstance(ref, str) else ref if isinstance(ref, list) and ref else [None]):
            if r == "own":
                continue
            if not isinstance(r, str) or not re.fullmatch(r"F\d+", r):
                bad.append(f"{where} needs 'fact': a number from facts.md like F2, or 'own' for our own explanation")
            elif facts is not None and r not in facts:
                bad.append(f"{where} uses {r}, which is not in facts.md")
            elif facts is not None and facts[r] < 1:
                bad.append(f"{r} has no source in facts.md")

    kind = data.get("type")
    if kind not in ("reel", "carousel", "post"):
        return ["'type' must be reel, carousel or post"]
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,60}", str(data.get("slug", ""))):
        bad.append("'slug' must be short, lowercase, with dashes")
    if kind != "post" and data.get("about") not in ("book", "topic"):
        bad.append("'about' must be book or topic")
    text("topic", data.get("topic"), 4)
    cap = data.get("caption")
    if not isinstance(cap, str) or not 40 <= len(cap) <= 1200:
        bad.append("caption needs 40 to 1200 characters")
    tags = data.get("hashtags")
    if not isinstance(tags, list) or not 3 <= len(tags) <= 6 or not all(re.fullmatch(r"#\w{2,30}", str(t)) for t in tags):
        bad.append("hashtags needs 3 to 6 tags like #books")

    if kind == "reel":
        lines = data.get("lines")
        if not isinstance(lines, list) or not 4 <= len(lines) <= 16 or not all(isinstance(q, dict) for q in lines):
            return bad + ["a reel needs 4 to 16 lines"]
        text("cover_title", data.get("cover_title"), 6)
        front("cover_title", data.get("cover_title"))
        arts = 0
        for n, q in enumerate(lines, 1):
            text(f"line {n}", q.get("say"), 12 if n == 1 else 20)
            fact(f"line {n}", q.get("fact"))
            if q.get("art") == "same" and n > 1:
                continue
            arts += 1
            bad += scene.problems(q.get("art"), f"line {n} picture")
        if not 2 <= arts <= 10:
            bad.append(f"a reel needs 2 to 10 pictures, not {arts}")
        total = sum(words(str(q.get("say", ""))) for q in lines)
        if not 35 <= total <= 165:
            bad.append(f"the reel has {total} spoken words, keep it from 35 to 165")
        text("end", (data.get("end") or {}).get("say"), 14)
    elif kind == "post":
        text("title", data.get("title"), 10)
        text("sub", data.get("sub"), 10)
        fact("post", data.get("fact"))
        bad += scene.problems(data.get("art"), "post picture")
    else:
        slides = data.get("slides")
        if not isinstance(slides, list) or not 4 <= len(slides) <= 9 or not all(isinstance(q, dict) for q in slides):
            return bad + ["a carousel needs 4 to 9 slides"]
        kinds = [q.get("layout") for q in slides]
        if kinds[0] != "cover" or kinds[-1] != "end":
            bad.append("the first slide must be 'cover' and the last 'end'")
        for n, q in enumerate(slides, 1):
            k = q.get("layout")
            if k not in LIMITS:
                bad.append(f"slide {n}: unknown layout '{k}'")
                continue
            for f, limit in LIMITS[k].items():
                text(f"slide {n} {f}", q.get(f), limit)
            if k == "cover":
                front(f"slide {n} title", q.get("title"))
            if k in ART:
                bad += scene.problems(q.get("art"), f"slide {n} picture")
            if k == "list":
                rows = q.get("items")
                if not isinstance(rows, list) or not 3 <= len(rows) <= 5:
                    bad.append(f"slide {n}: a list needs 3 to 5 items")
                else:
                    for r in rows:
                        text(f"slide {n} item", r, 9)
            if k not in ("cover", "end") or "fact" in q:
                fact(f"slide {n}", q.get("fact"))
            if k == "quote" and q.get("fact") == "own":
                bad.append(f"slide {n}: a quote needs a fact number that proves the words and the source")
    return bad


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--facts", required=True)
    a = ap.parse_args()
    try:
        found = check(json.loads(Path(a.file).read_text(encoding="utf-8")), read_facts(a.facts))
    except (ValueError, OSError) as err:
        found = [f"the file cannot be read: {err}"]
    if found:
        sys.exit("\n".join(found))
    print("pass")
