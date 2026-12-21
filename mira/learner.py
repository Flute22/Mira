"""Mira's learning agent: reads your main account's Instagram insights and works out what does best.
It runs only in Mira on your laptop, and everything it learns stays there (data/learner.json and
data/LEARNED.md, never sent to GitHub). Mira in the cloud never reads insights.

Once a day, while Mira is open, it reads, through the official Graph API and IG_ACCESS_TOKEN (needs instagram_manage_insights):
  - every recent post and reel: reach, likes, comments, saves, shares, follows, views, and for reels the
    average watch time
  - stories that are still up (Instagram only shows a story's numbers while it is up, so 24 hours)
and keeps a running record, so numbers stay after Instagram stops showing them.

From that record it works out:
  - which format does best (carousel, single picture, reel, story)
  - which subjects do best, for the posts Mira made in the cloud (it knows their subject)
  - which headlines (hooks) did best and worst, written into LEARNED.md for you to read

It changes slowly, like the posting time: carousel for the first two weeks while it collects, then it fixes the
format; one more check after three months, and it only switches if another format is clearly better (15%+).
Subject leanings are worked out at most once a week, and only once there are enough posts.

Mira in the cloud can make carousels and single pictures (book reviews). The cloud doesn't read this file: if
you want it to follow what was learned, set "cloud": {"post_hour": .., "format": ..} in mira.settings.json.

Nothing here can stop a post: any insights error keeps what Mira already had.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
from typing import Any, Callable

from .http import request
from .retry import ClassifiedError

log = logging.getLogger("mira.learner")
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DEFAULT_FORMAT = "carousel"
MAKEABLE = ("carousel", "single")                # what Mira in the cloud can make today
FORMATS = ("carousel", "single", "reel", "video", "story")
ENOUGH_DAYS, ENOUGH_POSTS, MIN_PER_FORMAT, HALF_LIFE_DAYS = 14, 10, 3, 14.0
RECHECK, CLEARLY = dt.timedelta(days=90), 1.15
LEAN_EVERY, LEAN_MIN_POSTS = dt.timedelta(days=7), 6
PERMISSION = "instagram_manage_insights"
STATE_FILE, LEARNED_FILE = "learner.json", "LEARNED.md"        # both in data/, which stays on your laptop
CATEGORIES = ("AI", "technology", "future", "productivity", "learning", "education", "upskilling", "books")

# Instagram refuses a whole insights request if one metric doesn't fit the media type, so each type asks for
# its own list, and a smaller list if that fails.
METRICS = {
    "FEED": ("reach,likes,comments,saved,shares,follows,views", "reach,likes,comments,saved,shares"),
    "REELS": ("reach,likes,comments,saved,shares,views,ig_reels_avg_watch_time", "reach,likes,comments,saved,shares"),
    "STORY": ("reach,replies,shares,follows", "reach"),
}
NAMES = {"saved": "saves", "ig_reels_avg_watch_time": "watch_ms"}


def _now(now: dt.datetime | None) -> dt.datetime:
    return now or dt.datetime.now(IST)


def format_of(media: dict[str, Any]) -> str:
    product, kind = str(media.get("media_product_type") or "FEED"), str(media.get("media_type") or "")
    if product == "STORY":
        return "story"
    if product == "REELS":
        return "reel"
    return {"CAROUSEL_ALBUM": "carousel", "IMAGE": "single", "VIDEO": "video"}.get(kind, "single")


def score(m: dict[str, Any]) -> float:
    """One number per post: people reached, plus engagement, with saves, shares and follows counting most."""
    return float(m.get("reach", 0) + m.get("likes", 0) + m.get("comments", 0) + m.get("replies", 0)
                 + 3 * m.get("saves", 0) + 3 * m.get("shares", 0) + 5 * m.get("follows", 0))


def blank() -> dict[str, Any]:
    return {"posts": {}, "collected_on": "", "problem": "",
            "format": {"choice": DEFAULT_FORMAT, "locked_at": "", "rechecked_at": "", "checked_at": "",
                       "why": "Carousel, the default, while Mira collects two weeks of insights.", "leader": ""},
            "lean": {"updated_at": "", "best": [], "worst": [], "hooks": []}}


def collect(env: dict[str, str], seen: dict[str, Any], call: Callable[..., bytes] = request,
            now: dt.datetime | None = None) -> dict[str, Any]:
    """Read insights into the running record. Never raises: what can't be read is named in "problem"."""
    now = _now(now)
    ig, token = (env.get("IG_USER_ID") or "").strip(), (env.get("IG_ACCESS_TOKEN") or "").strip()
    seen = {**blank(), **seen}
    posts: dict[str, Any] = dict(seen["posts"])
    if not (ig and token):
        return {**seen, "problem": "Add IG_USER_ID and IG_ACCESS_TOKEN to learn from insights."}
    base = f"https://graph.facebook.com/{env.get('IG_GRAPH_VERSION') or 'v26.0'}"
    auth = {"Authorization": f"Bearer {token}"}
    problem = ""

    def get(path: str) -> dict[str, Any]:
        return json.loads(call(f"{base}/{path}", headers=auth, retries=1) or b"{}")

    try:
        granted = {p["permission"] for p in get("me/permissions").get("data", []) if p.get("status") == "granted"}
        if PERMISSION not in granted:
            problem = (f"Your token doesn't have {PERMISSION}, so Mira can't read insights yet. Make a new "
                       f"IG_ACCESS_TOKEN with {PERMISSION} and put it in .env.")
    except (ClassifiedError, ValueError, KeyError, TypeError) as exc:
        log.warning("Couldn't read permissions: %s", exc)
    fields = "id,timestamp,media_type,media_product_type,permalink,caption"
    media: list[dict[str, Any]] = []
    for path in (f"{ig}/media?fields={fields}&limit=50", f"{ig}/stories?fields={fields}"):
        try:
            media += get(path).get("data", [])
        except (ClassifiedError, ValueError, KeyError, TypeError) as exc:
            log.warning("Couldn't read %s: %s", path.split("?")[0].split("/")[-1], exc)
            if not problem:
                problem = "Mira couldn't read some of your posts today. It tries again tomorrow."
    for m in media:
        try:
            when = dt.datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z").astimezone(IST)
            mid = str(m["id"])
        except (KeyError, ValueError):
            continue
        product = str(m.get("media_product_type") or "FEED")
        old = posts.get(mid, {})
        metrics: dict[str, float] = dict(old.get("metrics", {}))
        for names in METRICS.get(product, METRICS["FEED"]):
            try:
                for item in get(f"{mid}/insights?metric={names}").get("data", []):
                    key = NAMES.get(item.get("name"), item.get("name"))
                    value = (item.get("values") or [{}])[0].get("value")
                    if value is None:
                        value = (item.get("total_value") or {}).get("value")
                    if isinstance(value, (int, float)):
                        metrics[key] = max(float(value), float(metrics.get(key, 0)))   # numbers only grow
                break
            except (ClassifiedError, ValueError, KeyError, TypeError):
                continue                                # try the shorter list, then keep what we had
        caption = str(m.get("caption") or "").strip().split("\n")[0][:120]
        posts[mid] = {**old, "when": when.isoformat(), "hour": when.hour, "format": format_of(m),
                      "permalink": str(m.get("permalink") or old.get("permalink", "")),
                      "headline": old.get("headline") or caption, "metrics": metrics,
                      "read_at": now.isoformat()}
    keep = sorted(posts.items(), key=lambda kv: kv[1]["when"], reverse=True)[:400]   # stays small
    return {**seen, "posts": dict(keep), "collected_on": now.date().isoformat(), "problem": problem}


def tag(seen: dict[str, Any], history: list[dict[str, Any]]) -> dict[str, Any]:
    """Join what Mira made in the cloud (subject, headline) to the posts Instagram shows, by the post's link."""
    by_link = {h["link"]: h for h in history if h.get("link")}
    for p in seen.get("posts", {}).values():
        made = by_link.get(p.get("permalink", ""))
        if made:
            p.update(category=made.get("category", ""), headline=made.get("topic", p.get("headline", "")),
                     by_mira=True)
    return seen


def averages(seen: dict[str, Any], now: dt.datetime, key: str = "format",
             only: Callable[[dict[str, Any]], bool] = lambda p: True) -> tuple[dict[str, float], dict[str, int]]:
    """The recent-weighted average score per format (or per subject), and how many posts each has."""
    total: dict[str, float] = {}
    weight: dict[str, float] = {}
    count: dict[str, int] = {}
    for p in seen.get("posts", {}).values():
        group = p.get(key)
        if not group or not p.get("metrics") or not only(p):
            continue
        age = (now - dt.datetime.fromisoformat(p["when"])).total_seconds() / 86400
        w = 0.5 ** (max(age, 0) / HALF_LIFE_DAYS)          # a post two weeks old counts half as much
        total[group] = total.get(group, 0) + w * score(p["metrics"])
        weight[group] = weight.get(group, 0) + w
        count[group] = count.get(group, 0) + 1
    return {g: total[g] / weight[g] for g in total if weight[g]}, count


def _enough(seen: dict[str, Any]) -> tuple[bool, int, float]:
    feed = [p for p in seen.get("posts", {}).values() if p.get("format") != "story" and p.get("metrics")]
    if not feed:
        return False, 0, 0.0
    times = [dt.datetime.fromisoformat(p["when"]) for p in feed]
    span = (max(times) - min(times)).total_seconds() / 86400
    return len(feed) >= ENOUGH_POSTS and span >= ENOUGH_DAYS - 1, len(feed), span


def best_format(seen: dict[str, Any], now: dt.datetime, current: str = DEFAULT_FORMAT) -> dict[str, Any]:
    """The format to keep making, and the overall leader (which may be one the cloud can't make yet)."""
    avg, count = averages(seen, now, only=lambda p: p.get("format") != "story")
    fair = {f: v for f, v in avg.items() if count.get(f, 0) >= MIN_PER_FORMAT}
    leader = max(fair, key=fair.get) if fair else ""
    base = fair.get(current, 0.0)
    choice = current
    for f in MAKEABLE:
        if f != current and f in fair and fair[f] >= CLEARLY * max(base, 1e-9) and fair[f] >= fair.get(choice, 0):
            choice = f
    return {"choice": choice, "leader": leader, "scores": {f: round(v, 1) for f, v in fair.items()},
            "counts": count}


def decide_format(seen: dict[str, Any], now: dt.datetime | None = None) -> dict[str, Any]:
    """Carousel while collecting; fix the format after two weeks; one more check after three months."""
    now = _now(now)
    fmt = {**blank()["format"], **seen.get("format", {})}
    if fmt.get("rechecked_at"):
        return fmt                                      # fixed for good
    if fmt.get("locked_at"):
        if now.date() < dt.date.fromisoformat(fmt["locked_at"]) + RECHECK:
            return fmt
        found = best_format(seen, now, fmt["choice"])
        done = {**fmt, "rechecked_at": now.date().isoformat(), "checked_at": now.isoformat(),
                "leader": found["leader"], "scores": found["scores"]}
        if found["choice"] != fmt["choice"]:
            return {**done, "choice": found["choice"], "switched_from": fmt["choice"],
                    "why": f"At the 3-month check {found['choice']} beat {fmt['choice']} clearly, so Mira switched."}
        return {**done, "why": f"{fmt['why']} At the 3-month check no format was clearly better, so it stays."}
    ok, n, span = _enough(seen)
    if not ok:
        return {**fmt, "checked_at": now.isoformat(),
                "why": (f"Carousel, the default: Mira needs about two weeks of posts to learn from (it has {n} "
                        f"post{'s' if n != 1 else ''} over {span:.0f} days).")}
    found = best_format(seen, now, DEFAULT_FORMAT)
    why = (f"{found['choice'].capitalize()}: it did clearly best of the formats Mira can make in the cloud."
           if found["choice"] != DEFAULT_FORMAT else
           "Carousel: no format Mira can make in the cloud did clearly better (15%+).")
    return {**fmt, "choice": found["choice"], "locked_at": now.date().isoformat(), "checked_at": now.isoformat(),
            "leader": found["leader"], "scores": found["scores"], "why": why}


def decide_lean(seen: dict[str, Any], now: dt.datetime | None = None) -> dict[str, Any]:
    """Which subjects and headlines did best, worked out at most once a week."""
    now = _now(now)
    lean = {**blank()["lean"], **seen.get("lean", {})}
    if lean.get("updated_at") and now - dt.datetime.fromisoformat(lean["updated_at"]) < LEAN_EVERY:
        return lean
    mine = [p for p in seen.get("posts", {}).values() if p.get("by_mira") and p.get("metrics")]
    ranked = sorted((p for p in seen.get("posts", {}).values() if p.get("metrics") and p.get("headline")
                     and p.get("format") != "story"), key=lambda p: score(p["metrics"]), reverse=True)
    hooks = [{"headline": p["headline"], "format": p["format"], "score": round(score(p["metrics"]))}
             for p in ranked[:3]]
    lows = [{"headline": p["headline"], "format": p["format"], "score": round(score(p["metrics"]))}
            for p in ranked[3:][-3:]]
    best: list[str] = []
    worst: list[str] = []
    if len(mine) >= LEAN_MIN_POSTS:
        avg, count = averages(seen, now, key="category", only=lambda p: bool(p.get("by_mira")))
        fair = sorted((c for c in avg if count[c] >= 2), key=avg.get, reverse=True)
        best, worst = fair[:2], (fair[2:][-1:] if len(fair) > 2 else [])
    return {"updated_at": now.isoformat(), "best": best, "worst": worst, "hooks": hooks, "low_hooks": lows}


def update(seen: dict[str, Any], env: dict[str, str], history: list[dict[str, Any]],
           call: Callable[..., bytes] = request, now: dt.datetime | None = None) -> dict[str, Any]:
    """The daily learning step. Any failure keeps what Mira already knew."""
    now = _now(now)
    try:
        seen = tag(collect(env, seen, call, now), history)
        seen["format"] = decide_format(seen, now)
        seen["lean"] = decide_lean(seen, now)
    except Exception as exc:  # noqa: BLE001 - learning must never stop a post
        log.warning("Learning step failed: %s", exc)
        seen = {**blank(), **seen, "collected_on": now.date().isoformat(),
                "problem": "Mira couldn't finish learning today. It keeps what it knew and tries again tomorrow."}
    return seen


def hint(seen: dict[str, Any]) -> str:
    """A short note for the topic picker, from what did best. Empty until there is enough to go on."""
    lean = seen.get("lean", {})
    parts = []
    if lean.get("best"):
        parts.append("Subjects that did best on this page lately: " + ", ".join(lean["best"]) + ".")
    if lean.get("worst"):
        parts.append("Did least well: " + ", ".join(lean["worst"]) + ".")
    if lean.get("hooks") and lean.get("best"):
        parts.append("Headlines that worked: " + "; ".join(h["headline"] for h in lean["hooks"][:3]) + ".")
    return " ".join(parts)


def summary(seen: dict[str, Any], best_time: dict[str, Any], history: list[dict[str, Any]],
            now: dt.datetime | None = None) -> str:
    """LEARNED.md: what Mira learned, in plain words."""
    now = _now(now)
    fmt, lean = {**blank()["format"], **seen.get("format", {})}, {**blank()["lean"], **seen.get("lean", {})}
    posts = seen.get("posts", {})
    avg, count = averages(seen, now)
    lines = ["# What Mira learned", "", f"Updated {now.strftime('%d %b %Y, %I:%M %p')} (India time). "
             "Mira writes this file on your laptop every day from your main account's Instagram insights. "
             "It stays on your laptop.", ""]
    if seen.get("problem"):
        lines += [f"**Needs you:** {seen['problem']}", ""]
    lines += ["## Format", "", f"- **Best to make:** {fmt['choice']}. {fmt.get('why', '')}"]
    if fmt.get("locked_at"):
        recheck = dt.date.fromisoformat(fmt["locked_at"]) + RECHECK
        lines.append(f"- Fixed on {fmt['locked_at']}; " + (f"checked again on {fmt['rechecked_at']}." if
                     fmt.get("rechecked_at") else f"one more check on {recheck.isoformat()}."))
    if fmt.get("leader") and fmt["leader"] not in MAKEABLE:
        lines.append(f"- **Best overall: {fmt['leader']}s.** Mira in the cloud can't make those yet.")
    if avg:
        lines += ["", "| Format | Posts | Average score |", "|---|---|---|"]
        lines += [f"| {f} | {count[f]} | {avg[f]:.0f} |" for f in sorted(avg, key=avg.get, reverse=True)]
        lines += ["", "Score = reach + likes + comments + 3 x saves + 3 x shares + 5 x follows, "
                  "recent posts counting more."]
    lines += ["", "## Posting time", "", f"- {best_time.get('why', '11 AM, the default.')}"]
    lines += ["", "## Subjects", ""]
    if lean.get("best"):
        lines.append(f"- **Did best:** {', '.join(lean['best'])}" +
                     (f". **Did least well:** {', '.join(lean['worst'])}." if lean.get("worst") else "."))
        lines.append("- Mira leans its daily topic toward the subjects that did best (checked once a week).")
    else:
        mine = sum(1 for p in posts.values() if p.get("by_mira") and p.get("metrics"))
        lines.append(f"- Not enough yet: Mira needs {LEAN_MIN_POSTS} of its own posts with insights (it has {mine}).")
    if lean.get("hooks"):
        lines += ["", "## Headlines", "", "Did best:"] + [f"- {h['headline']} ({h['format']}, score {h['score']})"
                                                         for h in lean["hooks"]]
        if lean.get("low_hooks"):
            lines += ["", "Did least well:"] + [f"- {h['headline']} ({h['format']}, score {h['score']})"
                                               for h in lean["low_hooks"]]
    stories = [p for p in posts.values() if p.get("format") == "story" and p.get("metrics")]
    if stories:
        reach = sum(p["metrics"].get("reach", 0) for p in stories) / len(stories)
        lines += ["", "## Stories", "", f"- {len(stories)} stories read, average reach {reach:.0f}."]
    recent = [h for h in history if h.get("status") == "posted"][-7:]
    if recent:
        lines += ["", "## Last posts from the cloud", ""]
        lines += [f"- {h['date']}: {h['topic']} ({h.get('format', 'carousel')}, {h.get('category', '')})"
                  + (f" {h['link']}" if h.get("link") else "") for h in reversed(recent)]
    lines += ["", "## Using this in the cloud", "", "Mira in the cloud doesn't read this file. To have it follow "
              "what Mira learned, set `\"cloud\": {\"post_hour\": 11, \"format\": \"carousel\"}` in "
              "mira.settings.json (format: carousel or single) and push it to GitHub."]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ on your laptop

def _read(path: Any) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def due(o: Any, now: dt.datetime | None = None) -> bool:
    """Once a day."""
    return _read(o.settings.data_dir / STATE_FILE).get("collected_on") != _now(now).date().isoformat()


def run_local(o: Any, call: Callable[..., bytes] = request, now: dt.datetime | None = None) -> dict[str, Any]:
    """The daily learning step on your laptop: read insights, update data/learner.json and data/LEARNED.md."""
    from . import best_time, carousel
    now = _now(now)
    data_dir = o.settings.data_dir
    history = [{"link": p["link"], "topic": p.get("topic", ""), "category": p.get("category", "")}
               for p in carousel.load(data_dir, "main").get("posts", []) if p.get("link")]
    cloud_file = data_dir.parent / "cloud" / "cloud.json"          # the cloud's topics, after a git pull
    history += [h for h in _read(cloud_file).get("history", []) if h.get("link")]
    seen = update(_read(data_dir / STATE_FILE), env=o.env, history=history, call=call, now=now)
    data_dir.mkdir(parents=True, exist_ok=True)
    tmp = data_dir / (STATE_FILE + ".tmp")
    tmp.write_text(json.dumps(seen, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(data_dir / STATE_FILE)
    (data_dir / LEARNED_FILE).write_text(summary(seen, best_time.current(o), history, now), encoding="utf-8")
    return seen
