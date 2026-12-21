"""The best hour to post on your main account, learned from Instagram insights.

Mira reads, through the official Graph API and your IG_ACCESS_TOKEN (needs instagram_manage_insights):
  - when your followers are online, by hour
  - how each recent post did (reach, likes, saves, shares), by the hour it went out
and scores each hour from 9 AM to 10 PM (India time), recent posts counting more. For the first two weeks
Likes alone are never enough: the daily auto-post stays at 11 AM until Mira can actually read your insights.
From that day it learns for two weeks (checked once a day), then fixes the time to the best hour. It checks once more, three months after that: if another hour is
now clearly better (at least 15% higher score), it switches to it; otherwise the time stays. No checks after that.

Nothing here can stop a post: any insights error just keeps the time Mira already had.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
from typing import Any, Callable
from zoneinfo import ZoneInfo

from . import carousel
from .http import request
from .retry import ClassifiedError

log = logging.getLogger("mira.best_time")
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
PACIFIC = ZoneInfo("America/Los_Angeles")      # Instagram gives "followers online" by Pacific-time hour
SPACE, DEFAULT_HOUR, EARLIEST, LATEST = "main", 11, 9, 22
ENOUGH_DAYS, ENOUGH_POSTS, HALF_LIFE_DAYS, EVERY = 14, 10, 14.0, dt.timedelta(days=1)
RECHECK, CLEARLY = dt.timedelta(days=90), 1.15        # one more look after three months; 15% better to switch
PERMISSION = "instagram_manage_insights"


def _hour(h: int) -> str:
    return dt.time(h).strftime("%I %p").lstrip("0")


def read(env: dict[str, str], call: Callable[..., bytes] = request, now: dt.datetime | None = None) -> dict[str, Any]:
    """What Instagram says. Never raises: what can't be read is left out and named in "problem"."""
    now = now or dt.datetime.now(IST)
    out: dict[str, Any] = {"online": {}, "posts": [], "problem": "", "insights": False}
    ig, token = (env.get("IG_USER_ID") or "").strip(), (env.get("IG_ACCESS_TOKEN") or "").strip()
    if not (ig and token):
        out["problem"] = "Add IG_USER_ID and IG_ACCESS_TOKEN to .env to learn the best time."
        return out
    base = f"https://graph.facebook.com/{env.get('IG_GRAPH_VERSION') or 'v26.0'}"
    auth = {"Authorization": f"Bearer {token}"}

    def get(path: str) -> dict[str, Any]:
        return json.loads(call(f"{base}/{path}", headers=auth, retries=1) or b"{}")

    try:
        granted = {p["permission"] for p in get("me/permissions").get("data", []) if p.get("status") == "granted"}
        if PERMISSION not in granted:
            out["problem"] = (f"Your token doesn't have {PERMISSION}, so Mira can't read insights. Make a new "
                              f"IG_ACCESS_TOKEN with {PERMISSION} added. Until then it keeps the current time.")
    except (ClassifiedError, ValueError, KeyError, TypeError) as exc:
        log.warning("Couldn't read permissions: %s", exc)
    try:
        values = get(f"{ig}/insights?metric=online_followers&period=lifetime")["data"][0]["values"]
        day = dt.datetime.now(PACIFIC).date()
        for hour, count in (values[-1].get("value") or {}).items():
            at = dt.datetime.combine(day, dt.time(int(hour)), PACIFIC).astimezone(IST)
            out["online"][at.hour] = out["online"].get(at.hour, 0) + float(count)
    except (ClassifiedError, ValueError, KeyError, IndexError, TypeError) as exc:
        log.warning("Couldn't read followers online: %s", exc)
    try:
        media = get(f"{ig}/media?fields=id,timestamp,like_count&limit=50").get("data", [])
    except (ClassifiedError, ValueError, KeyError, TypeError) as exc:
        log.warning("Couldn't read posts: %s", exc)
        media = []
    for m in media:
        try:
            when = dt.datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z").astimezone(IST)
        except (KeyError, ValueError):
            continue
        post = {"when": when.isoformat(), "hour": when.hour, "likes": int(m.get("like_count") or 0),
                "reach": 0, "saves": 0, "shares": 0}
        try:
            for item in get(f"{m['id']}/insights?metric=reach,saved,shares").get("data", []):
                key = {"reach": "reach", "saved": "saves", "shares": "shares"}.get(item.get("name"))
                if key:
                    post[key] = int((item.get("values") or [{}])[0].get("value") or 0)
                    out["insights"] = True          # real insights, not just likes
        except (ClassifiedError, ValueError, KeyError, TypeError):
            pass                                    # likes alone still count
        out["posts"].append(post)
    if out["online"]:
        out["insights"] = True
    if out["problem"]:
        out["insights"] = False                     # without the permission, nothing here counts as insights
    return out


def choose(seen: dict[str, Any], now: dt.datetime | None = None, since: str = "") -> dict[str, Any]:
    """The best hour between 9 AM and 10 PM, and why. 11 AM until Mira can read real insights, and for the two
    weeks after that (since: the day insights could first be read)."""
    now = now or dt.datetime.now(IST)
    if not seen.get("insights"):
        return {"hour": DEFAULT_HOUR, "checked_at": now.isoformat(), "posts": 0,
                "problem": seen.get("problem") or "Mira couldn't read your Instagram insights today.",
                "why": f"{_hour(DEFAULT_HOUR)}, the default: Mira waits until it can read your Instagram insights. "
                       "Likes alone aren't enough to choose a time."}
    if since:
        ready = dt.date.fromisoformat(since) + dt.timedelta(days=ENOUGH_DAYS)
        if now.date() < ready:
            return {"hour": DEFAULT_HOUR, "checked_at": now.isoformat(), "posts": 0, "problem": "",
                    "insights_since": since,
                    "why": f"{_hour(DEFAULT_HOUR)} while Mira learns from your insights (since "
                           f"{dt.date.fromisoformat(since):%d %b}). It picks the best hour on {ready:%d %b}."}
    posts = [p for p in seen.get("posts", []) if EARLIEST <= p["hour"] <= LATEST]
    span = 0.0
    if posts:
        times = [dt.datetime.fromisoformat(p["when"]) for p in posts]
        span = (max(times) - min(times)).total_seconds() / 86400
    result = {"hour": DEFAULT_HOUR, "checked_at": now.isoformat(), "problem": seen.get("problem", ""),
              "posts": len(posts)}
    if len(posts) < ENOUGH_POSTS or span < ENOUGH_DAYS - 1:
        result["why"] = (f"{_hour(DEFAULT_HOUR)}, the default: Mira needs about two weeks of posts to learn from "
                         f"(it has {len(posts)} post{'s' if len(posts) != 1 else ''} over {span:.0f} days).")
        return result
    score: dict[int, float] = {}
    count: dict[int, int] = {}
    for p in posts:
        age = (now - dt.datetime.fromisoformat(p["when"])).total_seconds() / 86400
        w = 0.5 ** (max(age, 0) / HALF_LIFE_DAYS)       # a post two weeks old counts half as much
        value = p["reach"] + p["likes"] + 3 * p["saves"] + 3 * p["shares"]
        score[p["hour"]] = score.get(p["hour"], 0) + w * value
        count[p["hour"]] = count.get(p["hour"], 0) + 1
    avg = {h: score[h] / count[h] for h in score}
    top = max(avg.values()) or 1
    online = {h: v for h, v in seen.get("online", {}).items() if EARLIEST <= int(h) <= LATEST}
    most = max(online.values(), default=0) or 1
    hours = range(EARLIEST, LATEST + 1)
    total = {h: 0.7 * avg.get(h, 0) / top + 0.3 * online.get(h, 0) / most for h in hours}
    best = max(hours, key=lambda h: (total[h], -abs(h - DEFAULT_HOUR)))
    if best not in avg and not online:
        best = max(avg, key=avg.get)
    reason = (f"posts that went out around {_hour(best)} did best lately" if best in avg and avg[best] == top
              else f"many of your followers are online around {_hour(best)}")
    result.update(hour=best, locked_at=now.date().isoformat(), scores={str(h): round(v, 4) for h, v in total.items()},
                  why=f"{_hour(best)}: {reason} (from {len(posts)} posts over {span:.0f} days, recent ones counting more).")
    return result


def _recheck(o: Any, before: dict[str, Any], call: Callable[..., bytes], now: dt.datetime) -> dict[str, Any]:
    """The three-month check: switch only if another hour is now clearly better."""
    try:
        new = choose(read(o.env, call, now), now)            # needs real insights to give scores
    except Exception as exc:  # noqa: BLE001 - never let insights stop posting
        log.warning("Three-month check failed: %s", exc)
        new = {}
    scores = new.get("scores")
    if not scores:                               # couldn't read enough: keep the time, try again tomorrow
        return {**before, "checked_at": now.isoformat(),
                "problem": new.get("problem") or "Mira couldn't read your insights for the 3-month check. It tries again tomorrow."}
    old, best = int(before["hour"]), int(new["hour"])
    done = {**before, "checked_at": now.isoformat(), "rechecked_at": now.date().isoformat(), "problem": ""}
    if best != old and scores.get(str(best), 0) >= CLEARLY * max(scores.get(str(old), 0), 1e-9):
        return {**done, "hour": best, "switched_from": old,
                "why": f"{new['why']} At the 3-month check it beat {_hour(old)} clearly, so Mira switched."}
    return {**done, "why": f"{before.get('why', '')} At the 3-month check no hour was clearly better, so it stays."}


def current(o: Any) -> dict[str, Any]:
    found = carousel.load(o.settings.data_dir, SPACE).get("best_time")
    if found and found.get("locked_at") and not found.get("insights_since"):
        # fixed by older code from likes alone: not a real choice, so back to 11 AM until insights can be read
        return {"hour": DEFAULT_HOUR, "checked_at": "", "problem": found.get("problem", ""),
                "why": f"{_hour(DEFAULT_HOUR)}, the default: Mira waits until it can read your Instagram insights."}
    return found or {
        "hour": DEFAULT_HOUR, "why": f"{_hour(DEFAULT_HOUR)}, the default, until Mira has checked your insights.",
        "checked_at": "", "problem": ""}


def recheck_on(found: dict[str, Any]) -> str:
    """The date of the one three-month check, or "" before the time is fixed."""
    if not found.get("locked_at"):
        return ""
    return (dt.date.fromisoformat(found["locked_at"]) + RECHECK).isoformat()


def due(o: Any, now: dt.datetime | None = None) -> bool:
    """Once a day while collecting; then only on (or after) the three-month check, once."""
    now = now or dt.datetime.now(IST)
    found = current(o)
    if found.get("rechecked_at"):
        return False
    checked = found.get("checked_at")
    recent = checked and now - dt.datetime.fromisoformat(checked) < EVERY
    if found.get("locked_at"):
        return now.date().isoformat() >= recheck_on(found) and not recent
    return not recent


def update(o: Any, call: Callable[..., bytes] = request, now: dt.datetime | None = None) -> dict[str, Any]:
    """Read insights and, once there is enough, fix the best hour; check once more after three months.
    Any failure keeps the time Mira already had."""
    now = now or dt.datetime.now(IST)
    before = current(o)
    if before.get("rechecked_at") or (before.get("locked_at") and now.date().isoformat() < recheck_on(before)):
        return before                            # fixed: the same time until the one check, and after it
    if before.get("locked_at"):
        found = _recheck(o, before, call, now)
        state = carousel.load(o.settings.data_dir, SPACE)
        state["best_time"] = found
        carousel._save(o.settings.data_dir, state, SPACE)
        return found
    try:
        seen = read(o.env, call, now)
        since = before.get("insights_since") or (now.date().isoformat() if seen.get("insights") else "")
        found = {**choose(seen, now, since), **({"insights_since": since} if since else {})}
    except Exception as exc:  # noqa: BLE001 - never let insights stop posting
        log.warning("Best time check failed: %s", exc)
        found = {**before, "hour": DEFAULT_HOUR, "checked_at": now.isoformat(),
                 "problem": "Mira couldn't read your insights today. It tries again tomorrow."}
    state = carousel.load(o.settings.data_dir, SPACE)
    state["best_time"] = found
    carousel._save(o.settings.data_dir, state, SPACE)
    return found
