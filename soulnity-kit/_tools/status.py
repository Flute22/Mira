"""What has to be made today, read from the files. Changes nothing.

    python _tools/status.py [--date 2027-01-04]
"""
import argparse, datetime as dt, json, re
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent


def cfg():
    return json.loads((ROOT / "_shared" / "settings.json").read_text(encoding="utf-8"))


def today():
    return dt.datetime.now(ZoneInfo(cfg()["timezone"])).date()


def theme_today(day=None):
    """One colour theme for a whole month, then the next."""
    c, day = cfg(), day or today()
    y, m = map(int, c["theme_first_month"].split("-"))
    return c["theme_order"][max(0, (day.year - y) * 12 + day.month - m) % len(c["theme_order"])]


def books():
    out = []
    for f in sorted((ROOT / "books").glob("*/book.md")):
        head = f.read_text(encoding="utf-8").split("---")[1]
        out.append({"folder": f.parent.name, **dict(re.findall(r"^(\w+):[ \t]*(.*?)[ \t]*$", head, re.M))})
    return out


def plan(day):
    """(sentences to show, list of things to make)"""
    c, say, todo = cfg(), [f"{day} | theme {theme_today(day)}"], []
    now = next((b for b in books() if b.get("status") == "running"), None)
    nxt = next((b for b in books() if b.get("status") == "next"), None)
    n = (day - dt.date.fromisoformat(now["start"])).days if now else None  # day 0 is the review post
    if now and 0 <= n <= c["run_days"]:
        if n == 0:
            say.append(f"{now['title']}: review day, before the series starts")
            todo.append("book review post")
        else:
            say.append(f"{now['title']}: day {n} of {c['run_days']}")
            todo += ["book reel", "book carousel"]
    wanted = "Mira picks {} (day.py choose)" if c.get("auto_book") else "ASK KHUSHAL: which book {}?"
    if now and n >= c["run_days"] - 1 and not nxt:
        say.append(wanted.format("the next book" if c.get("auto_book") else "is next"))
    if now and n > c["run_days"]:
        say.append(f"{now['title']} is finished: set its status to done" + (f", and {nxt['title']} to running with start: {day}" if nxt else ""))
    if not now:
        say.append(f"no book is running: start {nxt['title']} (status running, start: {day})" if nxt else wanted.format("a book" if c.get("auto_book") else "do we start with"))
    todo.append("topic reel")
    return say, todo


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", type=dt.date.fromisoformat, default=None)
    d = ap.parse_args().date or today()
    lines, make = plan(d)
    print("\n".join(lines))
    folder = ROOT / "days" / str(d)
    for t in make:
        name = t.replace(" ", "-")
        made = [p for p in (f"{name}.mp4", f"{name}/01.jpg", f"{name}/01.png") if (folder / p).is_file()]
        print(f"- {t}: {'made' if made else 'to do'}")
