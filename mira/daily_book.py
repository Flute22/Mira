"""Pick-a-book helper for the main account (no longer run by a timer: the daily post is the cloud's 8 AM post).

One book, as a review and a matching carousel.

At 9 AM (India time) Mira suggests 3 books, best first. You pick one in the app; Mira makes the review and the
carousel, checks every line against a trusted source, and posts both to your main account (IG_USER_ID) only.
Nothing posts to Soulnity. If you haven't
picked by 11 AM, Mira takes its top pick and does the same by itself. If the picks only appear later (Mira was
off at 9), you get two hours from when they appear. This only runs while Mira is running on your laptop.
"""
from __future__ import annotations

import datetime as dt
import secrets
from typing import Any

from . import carousel
from .llm import Prompt

SPACE = "main"                               # the daily book lives in, and posts to, your main account only
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
PICK_AT, POST_AT, GRACE = dt.time(9, 0), dt.time(11, 0), dt.timedelta(hours=2)

PICKS = Prompt("daily.books", "1", "suggest today's three books", """You plan an Instagram page of book reviews
and book summaries for curious young people in India. Suggest 3 well-known books you know well, that make a
story people enjoy and that have a Wikipedia page. Best pick first. Do not repeat any of these: {done}
Answer with JSON only: {{"books": [{{"title": "", "author": "", "why": "one line"}}]}}""")


def _books(raw: Any) -> list[dict[str, str]]:
    books = [{"title": str(b["title"])[:140], "by": str(b["author"])[:80], "why": str(b.get("why", ""))[:200]}
             for b in (raw or {}).get("books", []) if isinstance(b, dict) and b.get("title") and b.get("author")]
    if len(books) < 3:
        raise ValueError("Fewer than 3 books came back.")
    return books[:3]


def now_ist() -> dt.datetime:
    return dt.datetime.now(IST)


def deadline(day: dict[str, Any]) -> dt.datetime:
    """When Mira posts its top pick: the best hour (11 AM until insights show a better one), and never sooner
    than two hours after the picks appeared, so you always have time to choose."""
    shown = dt.datetime.fromisoformat(day["shown_at"])
    at = dt.time(int(day.get("post_hour", POST_AT.hour)))
    return max(dt.datetime.combine(shown.date(), at, IST), shown + GRACE)


def today(state: dict[str, Any], when: dt.datetime) -> dict[str, Any] | None:
    day = state.get("daily")
    return day if day and day.get("date") == when.date().isoformat() else None


def due(o: Any, when: dt.datetime | None = None) -> str:
    """What the daily timer should do now: "picks", "post" or ""."""
    when = when or now_ist()
    day = today(carousel.load(o.settings.data_dir, SPACE), when)
    if not day:
        return "picks" if when.timetz().replace(tzinfo=None) >= PICK_AT else ""
    if day["status"] == "waiting" and when >= deadline(day):
        return "post"
    return ""


def suggest(o: Any, when: dt.datetime | None = None) -> str:
    when = when or now_ist()
    data_dir = o.settings.data_dir
    state = carousel.load(data_dir, SPACE)
    done = "; ".join(p["topic"] for p in state["posts"][-60:]) or "none"
    books = o.gateway.run(PICKS, done=done, validate=_books)
    picks = [{"id": secrets.token_hex(4), "for": "daily", "kind": "book", "url": "", **b} for b in books]
    state["topics"] = [t for t in state["topics"] if t.get("for") != "daily"] + picks
    hour = int((state.get("best_time") or {}).get("hour", POST_AT.hour))
    state["daily"] = {"date": when.date().isoformat(), "shown_at": when.isoformat(), "picks": [p["id"] for p in picks],
                      "chosen": "", "by": "", "status": "waiting", "problem": "", "post_hour": hour}
    carousel._save(data_dir, state, SPACE)
    return f"Today's 3 books are ready. Pick one by {deadline(state['daily']).strftime('%I:%M %p').lstrip('0')}."


def _already_posted(o: Any, when: dt.datetime) -> bool:
    """True when something already went up on the main account today (for example from Mira in the cloud).
    When Instagram can't be asked, the daily book carries on as before."""
    from .cloud import posted_today
    try:
        return posted_today(o.env, now=when)
    except ValueError:
        return False


def choose(o: Any, topic_id: str = "", by: str = "you", when: dt.datetime | None = None) -> str:
    """Make (and, when connected, post) the review and the carousel of one of today's books."""
    when = when or now_ist()
    data_dir = o.settings.data_dir
    state = carousel.load(data_dir, SPACE)
    day = today(state, when)
    if not day:
        raise ValueError("There are no picks for today yet.")
    if day["status"] != "waiting":
        raise ValueError("Today's book is already chosen.")
    topic_id = topic_id or day["picks"][0]
    if topic_id not in day["picks"]:
        raise ValueError("Pick one of today's three books.")
    if by == "Mira" and _already_posted(o, when):
        day.update(status="skipped", by=by, problem="Your main account already has a post today.")
        carousel._save(data_dir, state, SPACE)
        return "Your main account already has a post today (from Mira in the cloud or from you), so Mira skips the daily book."
    day.update(chosen=topic_id, by=by, status="making")
    carousel._save(data_dir, state, SPACE)
    said, problems = [], []
    for made in ("review", "carousel"):
        try:
            said.append(carousel.make(o, topic_id, "auto", what_to_make=made, space=SPACE, post_now=True))
        except Exception as exc:  # noqa: BLE001 - one failing must not stop the other; both are reported
            problems.append(f"The {'review' if made == 'review' else 'carousel'} wasn't made: {exc}")
    state = carousel.load(data_dir, SPACE)
    day = today(state, when) or day
    day.update(status="failed" if problems else "done", problem=" ".join(problems)[:600])
    state["daily"] = day
    carousel._save(data_dir, state, SPACE)
    title = next((t["title"] for t in state["topics"] if t["id"] == topic_id), "today's book")
    head = f"Mira chose {title}, its top pick." if by == "Mira" else f"You chose {title}."
    return " ".join([head, *problems] if problems else [head, *said])
