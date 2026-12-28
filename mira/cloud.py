"""Mira in the cloud: two separate daily posts at 8 AM (India time), with your laptop off.

  main      one useful tech lesson, to your main Instagram account, your LinkedIn profile (as a swipeable PDF)
            and the Facebook Page linked to that Instagram account
  soulnity  one book summary, to the Soulnity Instagram account only

.github/workflows/daily-post.yml runs each one as its own job, so one failing never stops the other:
  1. plan()    what still has to go out today? Nothing before the posting time, nothing twice.
  2. make()    pick a page or book, write it, check every line, draw it; then note "sending" for each place
               and save that to GitHub BEFORE anything is posted
  3. send()    post to each place by itself; one failing never stops the other
  4. alerts    (mira/alerts.py) a GitHub issue after two failed tries, or when a token is about to run out

Why nothing goes out twice: each place has its own record for the day. "sending" is saved first, so if a run dies
half way, the next one knows. Instagram is then asked whether the post is up. An unclear LinkedIn or
Facebook post is never tried again: you get an issue instead.

The words are kept for the day, so a second try posts the same thing and needs no new Gemini call.

One extra post a day (Run workflow by hand with "extra" ticked): once today's own post is up, it makes one more,
new post per account and sends it to the same places. It has its own record ("extra" in the same file), so it never
changes today's own post or tomorrow's, and it goes out at most once a day. The timers never send "extra".
The cloud never reads your insights and never saves numbers: only topics, the words of the post, and links.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import logging
import re
import shutil
import time
from pathlib import Path
from typing import Any, Callable

from . import carousel, carousel_media, crosspost, kit_carousel, lessons
from .http import request
from .retry import ClassifiedError
from .safety import redact

log = logging.getLogger("mira.cloud")
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DEFAULT_HOUR = 11
LEAD = dt.timedelta(minutes=20)                 # a run may start this early, make the post, and wait for the hour
TRIES, GAP = 2, dt.timedelta(minutes=45)        # failed tries per place per day, and the wait between them
AUTOS: dict[str, dict[str, Any]] = {
    "main": {"state": "cloud.json", "places": ("instagram", "linkedin", "facebook"), "account": "IG_USER_ID"},
    "soulnity": {"state": "soulnity.json", "places": ("instagram",), "account": "IG_USER_ID_2"},
}
DONE = ("posted", "skipped", "unclear")


class CloudError(RuntimeError):
    """The daily post could not be made or posted; the workflow fails and tells you."""


def now_ist() -> dt.datetime:
    return dt.datetime.now(IST)


def place_name(auto: str, place: str) -> str:
    return crosspost.NAMES.get(place) or ("Soulnity Instagram" if auto == "soulnity" else "main Instagram")


# ------------------------------------------------------------------ memory (the cloud/ folder)

def load(data_dir: Path, auto: str = "main", extra: bool = False) -> dict[str, Any]:
    """The history and one day's record: today's own post, or with `extra` the extra post. The other record is
    kept as it is ("kept") and saved back untouched."""
    path = data_dir / AUTOS[auto]["state"]
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        state = {}
    except (OSError, json.JSONDecodeError) as exc:       # without its memory Mira could post twice, so it stops
        raise CloudError(f"Mira couldn't read {path.name}, so it posts nothing: {exc}") from exc
    own, more = dict(state.get("day") or {}), dict(state.get("extra") or {})
    out: dict[str, Any] = {"history": list(state.get("history", [])), "day": more if extra else own,
                           "kept": own if extra else more}
    if extra:
        out["extra"] = True
    return out


def save(data_dir: Path, state: dict[str, Any], auto: str = "main") -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / AUTOS[auto]["state"]
    day, kept = state.get("day") or {}, state.get("kept") or {}
    own, more = (kept, day) if state.get("extra") else (day, kept)
    data: dict[str, Any] = {"history": state["history"], "day": own}
    if more:
        data["extra"] = more
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def scrub(o: Any) -> None:
    """Remove any key or token from every file the workflow saves to the (public) repo. Belt and braces: Mira
    never writes one on purpose, but an error message from a service could carry one."""
    for auto in AUTOS.values():
        path = o.settings.data_dir / auto["state"]
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        clean = redact(text, o.env)
        if clean != text:
            path.write_text(clean, encoding="utf-8")


# ------------------------------------------------------------------ what is on Instagram?

def recent_posts(env: dict[str, str], account: str, call: Callable[..., bytes] = request,
                 limit: int = 100) -> list[dict[str, Any]]:
    """The account's newest posts and reels: time, caption, link. Raises ValueError when Instagram can't be asked."""
    ig, token = (env.get(account) or "").strip(), (env.get("IG_ACCESS_TOKEN") or "").strip()
    if not (ig and token):
        raise ValueError(f"{account} and IG_ACCESS_TOKEN are needed to check today's posts.")
    try:
        data = json.loads(call(f"https://graph.facebook.com/{env.get('IG_GRAPH_VERSION') or 'v26.0'}/{ig}/media"
                               f"?fields=timestamp,caption,permalink&limit={limit}",
                               headers={"Authorization": f"Bearer {token}"}, retries=2) or b"{}")
        return list(data["data"])
    except (ClassifiedError, ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"Mira couldn't check the posts on Instagram: {exc}") from exc


def on_day(posts: list[dict[str, Any]], day: dt.date) -> list[dict[str, Any]]:
    out = []
    for m in posts:
        try:
            if dt.datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z").astimezone(IST).date() == day:
                out.append(m)
        except (KeyError, ValueError):
            continue
    return out


def posted_today(env: dict[str, str], call: Callable[..., bytes] = request, now: dt.datetime | None = None,
                 account: str = "IG_USER_ID") -> bool:
    """True when the account has a post or reel from today (India time). Stories don't count.
    Raises ValueError when it can't tell, so nothing ever posts twice by guesswork."""
    return bool(on_day(recent_posts(env, account, call, limit=10), (now or now_ist()).date()))


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower()).split())


def _same_post(posts: list[dict[str, Any]], caption: str) -> dict[str, Any] | None:
    want = _norm(caption)[:120]
    return next((m for m in posts if want and _norm(m.get("caption", ""))[:120] == want), None)


def book_posted(title: str, author: str, captions: list[str], titles: list[str]) -> bool:
    """True when this book was posted before: its title is in a caption or an earlier topic, or a caption says
    "A book by <author>" (Mira's book posts always do)."""
    t, a = _norm(title), _norm(author)
    short = _norm(title.split(":")[0])
    for text in [_norm(c) for c in captions] + [_norm(x) for x in titles]:
        words = f" {text} "
        if (t and f" {t} " in words) or (short and f" {short} " in words) or (a and f"a book by {a}" in text) \
                or (text and len(text) > 8 and f" {text} " in f" {t} "):
            return True
    return False


# ------------------------------------------------------------------ plan

def post_hour(o: Any) -> int:
    """The posting hour, from mira.settings.json ("cloud": {"post_hour": 8}). 8 to 22, else 11."""
    hour = (o.settings.profile.get("cloud") or {}).get("post_hour", DEFAULT_HOUR)
    return hour if isinstance(hour, int) and not isinstance(hour, bool) and 8 <= hour <= 22 else DEFAULT_HOUR


def _opening(o: Any, now: dt.datetime) -> dt.datetime:
    return now.replace(hour=post_hour(o), minute=0, second=0, microsecond=0)


def places(o: Any, auto: str) -> list[str]:
    """Where this post goes. LinkedIn and Facebook only when switched on (MIRA_CROSSPOST), and never
    for Soulnity."""
    return [p for p in AUTOS[auto]["places"]
            if p == "instagram" or (auto == "main" and p in crosspost.targets(o.env, "main"))]


def _today(state: dict[str, Any], day: dt.date) -> dict[str, Any]:
    if state["day"].get("date") != day.isoformat():
        state["day"] = {"date": day.isoformat(), "places": {}, "post": None}
        if not state.get("extra") and any(h.get("date") == day.isoformat() and h.get("status") in ("posted", "skipped") for h in state["history"]
               if "places" not in h):                        # a post from before places were kept one by one
            state["day"]["places"]["instagram"] = {"status": "posted", "tries": 0, "why": "Already up today."}
    return state["day"]


def _settle(o: Any, auto: str, state: dict[str, Any], day: dt.date, call: Callable[..., bytes]) -> None:
    """Clear up what an earlier run left: "sending" with no answer, and Instagram posts that are up after all."""
    today = _today(state, day)
    for place, name in crosspost.NAMES.items():
        spot = today["places"].get(place)
        if spot and spot["status"] == "sending":
            spot.update(status="unclear", why=f"The run stopped while posting to {name}, so the post may be up.")
    spot = today["places"].get("instagram")
    if spot and spot["status"] in DONE:
        return
    up = on_day(recent_posts(o.env, AUTOS[auto]["account"], call, limit=10), day)
    ours = _same_post(up, (today["post"] or {}).get("instagram_text", ""))
    if ours:
        today["places"]["instagram"] = {**(spot or {"tries": 1}), "status": "posted", "link": ours.get("permalink", ""), "why": ""}
        _remember(state, auto)
    elif up and not state.get("extra"):                # an extra post follows today's own one by design
        today["places"]["instagram"] = {**(spot or {"tries": 0}), "status": "skipped",
                                        "why": "Something else already went up on this account today."}
    elif spot and spot["status"] == "sending":
        spot.update(status="failed", why="The run stopped before Instagram answered, and the post isn't up.")


def due(o: Any, auto: str, state: dict[str, Any], now: dt.datetime, force: bool = False) -> list[str]:
    """The places that still need today's post and may be tried now."""
    out = []
    for place in places(o, auto):
        spot = _today(state, now.date())["places"].get(place) or {}
        if spot.get("status") in (*DONE, "sending"):
            continue
        if not force and spot.get("tries", 0) >= TRIES:
            continue
        if not (force or state.get("extra")) and spot.get("last") and now - dt.datetime.fromisoformat(spot["last"]) < GAP:
            continue
        out.append(place)
    return out


def own_post_done(o: Any, auto: str, state: dict[str, Any], day: dt.date) -> str:
    """With `extra`: "" when today's own post is up (or settled) on Instagram and nothing of it is still being sent,
    else why the extra post waits."""
    own = state.get("kept") or {}
    spots = (own.get("places") or {}) if own.get("date") == day.isoformat() else {}
    if (spots.get("instagram") or {}).get("status") not in DONE:
        return "Today's own post isn't up on Instagram yet, so the extra post waits for it."
    if any(s.get("status") == "sending" for s in spots.values()):
        return "Today's own post is still being sent, so the extra post waits for it."
    return ""


def plan(o: Any, now: dt.datetime | None = None, force: bool = False, call: Callable[..., bytes] = request,
         auto: str = "main", extra: bool = False) -> tuple[bool, str]:
    """Say whether there is something to post now, and why. Reads no insights. With `extra` (by hand only): one
    more post today, after today's own one, at most once a day."""
    now = now or now_ist()
    force = force and not extra
    if not (force or extra) and now < _opening(o, now) - LEAD:
        return False, f"Waiting for {_opening(o, now).strftime('%I %p').lstrip('0')}, today's posting time."
    if problem := carousel.problem(o.env, auto):
        if places(o, auto) == ["instagram"]:
            return False, f"Not set up yet: {problem}"
    state = load(o.settings.data_dir, auto, extra)
    if extra and (wait := own_post_done(o, auto, state, now.date())):
        return False, wait
    before = copy.deepcopy(state)
    try:
        _settle(o, auto, state, now.date(), call)
    except ValueError as exc:                        # Instagram can't be asked: a failed try, and the others may still go out
        log.warning("%s", exc)
        spot = _today(state, now.date())["places"].setdefault("instagram", {"status": "failed", "tries": 0})
        if spot["status"] == "sending":              # that try is counted already; Mira looks again before the next one
            spot.update(status="failed", why=redact(str(exc), o.env)[:400])
        elif "instagram" in due(o, auto, state, now, force):
            spot.update(status="failed", tries=spot["tries"] + 1, last=now.isoformat(), why=redact(str(exc), o.env)[:400])
        force = False
    todo = due(o, auto, state, now, force)
    if state != before:
        save(o.settings.data_dir, state, auto)
    if todo:
        if extra:
            return True, "Time for the extra post to " + " and ".join(place_name(auto, p) for p in todo) + "."
        return True, "Time to post to " + " and ".join(place_name(auto, p) for p in todo) + "."
    spots = _today(state, now.date())["places"]
    if extra and spots and all(s["status"] in DONE for s in spots.values()):
        return False, "Today's extra post is done. Only one extra post a day. " + " ".join(
            f"{place_name(auto, p)}: {s['status']}." for p, s in spots.items())
    return False, "Nothing to post now. " + " ".join(f"{place_name(auto, p)}: {s['status']}." for p, s in spots.items())


def needs_you(o: Any, auto: str = "main", now: dt.datetime | None = None) -> bool:
    """True when a place gave up for today, on today's own post or the extra one, so you should hear about it
    (mira/alerts.py)."""
    today = (now or now_ist()).date().isoformat()
    for extra in (False, True):
        day = load(o.settings.data_dir, auto, extra)["day"]
        if day.get("date") == today and any(s["status"] == "unclear" or (s["status"] == "failed" and s.get("tries", 0) >= TRIES)
                                            for s in (day.get("places") or {}).values()):
            return True
    return False


# ------------------------------------------------------------------ make

def _captions(o: Any, account: str, call: Callable[..., bytes]) -> list[str]:
    return [str(m.get("caption") or "")[:2200] for m in recent_posts(o.env, account, call)]


def kit_on(o: Any, auto: str) -> bool:
    """True when the main account's carousels come from the kit in mira-carousel/ (mira.settings.json "cloud":
    {"main_carousel": "kit"}). Anything else keeps the earlier lesson carousel. Soulnity never uses the kit."""
    cfg = (getattr(o.settings, "profile", None) or {}).get("cloud") or {}
    return auto == "main" and cfg.get("main_carousel") == "kit"


IDEAS_FOR_SOULNITY = "ideas-for-soulnity.json"       # only a list for you to read; nothing in Soulnity uses it


def _keep_for_soulnity(folder: Path, rows: list[dict[str, Any]], day: dt.date) -> None:
    path = folder / IDEAS_FOR_SOULNITY
    try:
        have = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        have = []
    known = {r.get("url") for r in have}
    new = [{"title": r["title"], "by": r["by"], "url": r["url"], "found": day.isoformat()} for r in rows if r["url"] not in known]
    if new:
        path.write_text(json.dumps((new + have)[:200], ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def _write_with_kit(o: Any, auto: str, state: dict[str, Any], day: dt.date, call: Callable[..., bytes],
                    real: bool) -> dict[str, Any]:
    """Today's words from the kit. The past posts it sees are the main account's only, newest first."""
    kit_carousel.only_main(auto, o.env)
    own = ((state.get("kept") or {}).get("post") or {}) if state.get("extra") else {}
    past = ([own] if own else []) + [h for h in reversed(state["history"]) if h.get("topic")]
    posted = [{"title": t, "group": h.get("group", "")} for h in past
              for t in dict.fromkeys((h["topic"], h.get("source_title") or h["topic"]))]
    try:
        posted += [{"title": c.split("\n")[0][:120], "group": ""} for c in _captions(o, "IG_USER_ID", call) if c]
    except ValueError as exc:                                # Mira's own list is enough
        log.warning("%s", exc)
    post = kit_carousel.make_post(o, auto, day, posted)
    ideas = post.pop("for_soulnity", [])
    if real:                                                 # a dry run changes no record
        _keep_for_soulnity(o.settings.data_dir, ideas, day)
    return post


def write(o: Any, auto: str, state: dict[str, Any], day: dt.date, call: Callable[..., bytes] = request,
          state_dir: Path | None = None) -> dict[str, Any]:
    """Today's words, never a page or book used before."""
    if kit_on(o, auto):
        return _write_with_kit(o, auto, state, day, call, real=state_dir is None)
    folder = state_dir or o.settings.data_dir
    titles, urls = [], set()
    for name in AUTOS:                                       # both automations' own records
        history = state["history"] if name == auto else load(folder, name)["history"]
        titles += [t for h in history for t in (h.get("topic"), h.get("source_title")) if t]
        urls |= {h["url"] for h in history if h.get("url")}
    own = ((state.get("kept") or {}).get("post") or {}) if state.get("extra") else {}
    titles += [t for t in (own.get("topic"), own.get("source_title")) if t]      # never the same as today's own post
    urls |= {own["url"]} if own.get("url") else set()
    if auto == "main":
        try:
            titles += [c.split("\n")[0][:120] for c in _captions(o, "IG_USER_ID", call) if c]
        except ValueError as exc:                            # LinkedIn may still go out without Instagram
            log.warning("%s", exc)
        last = next((h for h in reversed(state["history"]) if h.get("type") and not h.get("extra")), None)
        post = lessons.lesson(o, day, last, urls, list(dict.fromkeys(titles)), find=lessons.found_pages,
                              first=[] if own else lessons.early(day), avoid=own.get("type", ""))
        link = f"{post['source']}\n{post['url']}"
        tags = " ".join(t for t in post["hashtags"] if "soulnity" not in t.lower())
        post["linkedin_text"] = "\n\n".join(filter(None, [post["linkedin"], link, tags]))[:2900]
    else:                                                    # a book must be new on both accounts: no guessing
        try:
            captions = _captions(o, "IG_USER_ID_2", call)
            if (o.env.get("IG_USER_ID") or "").strip():
                captions += _captions(o, "IG_USER_ID", call)
        except ValueError:
            if state_dir is None:                            # the real post: never guess which books went out
                raise
            captions = []                                    # a preview has no Instagram access: Mira's own list only
        post = lessons.book_lesson(o, captions, list(dict.fromkeys(titles)), book_posted)
        link, tags = f"{post['topic']}. {post['source']}", " ".join(post["hashtags"])
    post["instagram_text"] = "\n\n".join(filter(None, [post["caption"], link, tags]))[:2200]
    post["look"] = carousel.month_look(day)
    return post


def real_media_on(o: Any) -> dict[str, Any]:
    """The cloud's real-picture settings (mira.settings.json "cloud"): real_media off unless set to true, max_clips 2."""
    cloud_cfg = (getattr(o.settings, "profile", None) or {}).get("cloud") or {}
    return {"on": cloud_cfg.get("real_media", False) is True,
            "max_clips": max(0, min(int(cloud_cfg.get("max_clips", carousel_media.MAX_CLIPS) or 0), 4))}


def draw(o: Any, auto: str, post: dict[str, Any], out: Path, painter: Callable[..., None] = carousel.draw,
         facts: Callable[[str, str], dict[str, str]] = carousel.book_facts,
         media: Callable[..., list[dict[str, Any]]] = carousel_media.choose,
         clipper: Callable[..., list[Path]] = carousel.draw_clips) -> list[Path]:
    """The slides, and for the main account the PDF for LinkedIn. Both posts get real photos and up to two short
    real clips (Instagram only) on their point slides where they fit, with their credits in every caption; a book
    keeps its own cover on the first slide. A post written with the kit is drawn by the kit."""
    if post.get("maker") == "kit":
        kit_carousel.only_main(auto, o.env)
        post["media_on"] = False
        return kit_carousel.draw(post, out)
    cover = ""
    if post["kind"] == "book":
        try:
            cover = facts(post["book"], post["by"]).get("cover", "")
        except Exception:  # noqa: BLE001 - the cover is a nice-to-have, never a reason to fail
            cover = ""
    brand = carousel.SPACES[auto]["brand"]
    shutil.rmtree(out, ignore_errors=True)                   # only this automation's own slides folder
    out.mkdir(parents=True, exist_ok=True)
    found: list[dict[str, Any]] = []
    wanted = real_media_on(o)
    if wanted["on"]:                                         # both posts; a book keeps its cover slide
        found = media(o, post["topic"], post["slides"], out / "media", max_clips=wanted["max_clips"])
    real = [bool(m.get("image")) for m in found]
    # a Pixabay drawing only for the slides that got no real picture
    plain_slides = [{**sl, "picture": "" if i < len(real) and real[i] else sl.get("picture", "")}
                    for i, sl in enumerate(post["slides"])]
    theme = carousel.cover_theme(cover) if auto == "soulnity" and cover else None    # a Soulnity book: its cover's colours
    post.pop("theme", None)
    if theme:
        post["theme"] = theme
    slides = carousel.pages({**post, "takeaway": post["action"]}, post["source"], carousel.handle_for(o.env, auto),
                            post["look"], carousel.drawings(o, plain_slides), cover, brand, found, theme)
    for i, s in enumerate(slides[1:-1], 1):
        s["label"] = str(i)
    slides[-1]["label"] = "TRY THIS TODAY"
    painter([{k: v for k, v in s.items() if k != "clip"} for s in slides], out)      # stills: the clip's own frame
    files = [out / f"{i:02d}.jpg" for i in range(1, len(slides) + 1)]
    if missing := [f.name for f in files if not f.is_file()]:
        raise CloudError("The slide maker left out " + ", ".join(missing))
    clips: list[Path] = []
    if any(s.get("clip") for s in slides):
        try:
            clips = clipper(slides, out, out / "media")
        except Exception as exc:  # noqa: BLE001 - the stills still go out; the clips are a bonus
            log.warning("Clip slides skipped: %s", redact(str(exc), o.env)[:300])
            for f in out.glob("*.mp4"):
                f.unlink()
    post["media"], post["media_on"] = carousel_media.provenance(found), wanted["on"]
    post["clips"] = [int(f.stem) for f in clips]
    credits = [m["credit_full"] for m in found if m.get("image")]
    if "instagram_text" in post:
        post["instagram_text"] = carousel_media.with_credits(post["instagram_text"], credits, 2200)
    if post.get("linkedin_text"):
        post["linkedin_text"] = carousel_media.with_credits(post["linkedin_text"], credits, 2900)
    if auto == "main":
        crosspost.pdf(files, out / "post.pdf", post["title"])
    return files


def slides_folder(data_dir: Path, auto: str, extra: bool = False) -> Path:
    return data_dir / "slides" / (f"{auto}-extra" if extra else auto)


def make(o: Any, auto: str = "main", now: dt.datetime | None = None, force: bool = False,
         call: Callable[..., bytes] = request, writer: Callable[..., dict[str, Any]] = write,
         artist: Callable[..., list[Path]] = draw, extra: bool = False) -> str:
    """Write and draw today's post (or with `extra` the extra one), then note "sending" for each place. Posts
    nothing. Raises CloudError when it can't be made; that counts as a failed try for every place that was waiting
    for it."""
    now = now or now_ist()
    data_dir = o.settings.data_dir
    state = load(data_dir, auto, extra)
    if extra and (wait := own_post_done(o, auto, state, now.date())):
        return wait
    today = _today(state, now.date())
    todo = due(o, auto, state, now, force and not extra)
    if not todo:
        return "Nothing to post now."
    problem = ""
    try:
        if not today["post"]:
            today["post"] = writer(o, auto, state, now.date(), call)
            save(data_dir, state, auto)
        files = artist(o, auto, today["post"], slides_folder(data_dir, auto, extra))
        today["post"]["pages"] = len(files)
    except Exception as exc:  # noqa: BLE001 - whatever it was, it is one failed try, with its reason
        problem = redact(str(exc), o.env)[:600] or type(exc).__name__
    for place in todo:
        spot = today["places"].setdefault(place, {"tries": 0})
        spot.update(status="failed" if problem else "sending", tries=spot["tries"] + 1, last=now.isoformat(),
                    why=f"The post couldn't be made. {problem}" if problem else "")
    save(data_dir, state, auto)
    if problem:
        raise CloudError(f"The post couldn't be made. {problem}")
    post = today["post"]
    return ("Extra post. " if extra else "") + (f"Made: {post['topic']} ({_kind_name(post, auto)}). {post['source']}."
            + (f" Other types were skipped: {post['fell_back']}" if post.get("fell_back") else "")
            + f" {media_said(post)}")


def _kind_name(post: dict[str, Any], auto: str) -> str:
    if post.get("maker") == "kit":
        return post["group"]
    return lessons.TYPES[post["type"]]["name"] if auto == "main" else "book"


def media_said(post: dict[str, Any]) -> str:
    """One line for the run's summary: how many slides got a real photo or clip."""
    if post.get("media_on") is False:
        return "Real pictures are off, so the slides use drawings."
    found, total = post.get("media") or [], len(post.get("slides") or [])
    clips = sum(1 for m in found if m.get("kind") == "clip")
    if not found:
        return f"Real pictures: none of {total} slides found one that fits, so they kept their drawings."
    return f"Real pictures: {len(found)} of {total} slides" + (f", {clips} as a clip." if clips else ".")


# ------------------------------------------------------------------ send

def _remember(state: dict[str, Any], auto: str) -> None:
    """One line in the history per day, as soon as the post is up anywhere, so it is never used again."""
    today, post = state["day"], state["day"]["post"]
    if not post:
        return
    extra = bool(state.get("extra"))
    entry = next((h for h in state["history"] if h.get("date") == today["date"] and "places" in h
                  and bool(h.get("extra")) == extra), None)
    if entry is None:
        entry = {"date": today["date"], "status": "posted", "topic": post["topic"], "type": post["type"], "url": post["url"],
                 "source_title": post["source_title"], "kind": post["kind"], "category": post["category"],
                 "format": "carousel", "link": "", "places": {}}
        if extra:
            entry["extra"] = True
        if post.get("group"):                                # the kit never uses one of the last two groups
            entry["group"] = post["group"]
        state["history"].append(entry)
    for place, spot in today["places"].items():
        if spot["status"] in ("posted", "unclear"):
            entry["places"][place] = spot.get("link", "")
    entry["link"] = entry["places"].get("instagram", "")


def _to_instagram(o: Any, auto: str, post: dict[str, Any], files: list[Path], day: dt.date, call: Callable[..., bytes],
                  publish: Callable[..., str], sleep: Callable[[float], None],
                  clips: dict[int, Path] | None = None, extra: bool = False) -> str:
    account = AUTOS[auto]["account"]
    up = on_day(recent_posts(o.env, account, call, limit=10), day)       # last look before posting
    if extra:                                                # today's own post is up by design; never this one twice
        if ours := _same_post(up, post["instagram_text"]):
            return str(ours.get("permalink") or "")
    elif up:
        raise ValueError("Something went up on this account a moment ago, so Mira didn't post.")
    try:
        if clips:                                            # the clip slides go up as video, the rest as pictures
            return publish(files, post["instagram_text"], o.env, space=auto, videos=clips)
        return publish(files, post["instagram_text"], o.env, space=auto)
    except Exception as exc:
        sleep(30)                                            # no clear answer: is it up after all?
        try:
            ours = _same_post(on_day(recent_posts(o.env, account, call, limit=10), day), post["instagram_text"])
        except ValueError:
            ours = None                                      # the next run looks again before it tries again
        if ours:
            return str(ours.get("permalink") or "")
        raise exc


def send(o: Any, auto: str = "main", now: dt.datetime | None = None, call: Callable[..., bytes] = request,
         publish: Callable[..., str] = carousel.publish, linkedin: Callable[..., str] = crosspost.linkedin,
         sleep: Callable[[float], None] = time.sleep, facebook: Callable[..., str] = crosspost.facebook,
         extra: bool = False) -> str:
    """Post to every place noted "sending". Each is tried once and saved at once. Raises CloudError if one failed."""
    data_dir = o.settings.data_dir
    now = now or now_ist()
    state = load(data_dir, auto, extra)
    if state["day"].get("date") != now.date().isoformat() or not state["day"].get("post"):
        raise CloudError(f"There is no {'extra ' if extra else ''}post for today to send.")
    post, folder = state["day"]["post"], slides_folder(data_dir, auto, extra)
    if post.get("maker") == "kit":                           # the last look at the account before anything goes out
        try:
            kit_carousel.only_main(auto, o.env)
        except kit_carousel.KitError as exc:
            raise CloudError(str(exc)) from exc
    files = [folder / f"{i:02d}.jpg" for i in range(1, post["pages"] + 1)]
    clips = {n: folder / f"{n:02d}.mp4" for n in post.get("clips") or [] if (folder / f"{n:02d}.mp4").is_file()}
    wait = (_opening(o, now) - now).total_seconds()
    if not extra and 0 < wait <= LEAD.total_seconds():
        sleep(wait)
    said, failed = [], []
    for place, spot in state["day"]["places"].items():
        if spot["status"] != "sending":
            continue
        name = place_name(auto, place)
        try:
            if place != "instagram" and auto != "main":
                raise ValueError(f"Only the main account goes to {name}.")
            if place == "linkedin":
                link = linkedin([folder / "post.pdf"], post["linkedin_text"], o.env, "main", False, title=post["title"])
            elif place == "facebook":
                link = facebook(files, post["instagram_text"], o.env, "main", False)
            else:
                link = _to_instagram(o, auto, post, files, now.date(), call, publish, sleep, clips, extra)
            spot.update(status="posted", link=link, why="")
            said.append(f"Posted to {name}: {link or 'no link came back'}")
        except Exception as exc:  # noqa: BLE001 - one place failing never stops the other
            spot.update(status="unclear" if isinstance(exc, crosspost.Unclear) else "failed",
                        why=redact(str(exc), o.env)[:400] or type(exc).__name__)
            failed.append(f"{name}: {spot['why']}")
        if spot["status"] in ("posted", "unclear"):
            _remember(state, auto)
        save(data_dir, state, auto)
        if place == "instagram" and auto == "main" and spot["status"] == "posted" and not extra and _wants_story(o):
            said.append(_story(files[0], o.env, publish))
    if failed:
        raise CloudError(" ".join([*said, "Didn't go out:", *failed]))
    return " ".join(said) or "Nothing was waiting to be sent."


def _wants_story(o: Any) -> bool:
    return bool((o.settings.profile.get("stories") or {}).get("teaser", False))


def _story(cover: Path, env: dict[str, str], publish: Callable[..., str]) -> str:
    """The cover slide as a story. A failure is noted, never a reason to fail the day."""
    try:
        publish([cover], "", env, space="main", story=True)
        return "The cover is up as a story too."
    except Exception as exc:  # noqa: BLE001
        log.warning("Story failed: %s", exc)
        return "The story didn't go up."


# ------------------------------------------------------------------ dry run

# Everything that could post or read an account. A dry run never has any of them, so it can't post anywhere.
POSTING_KEYS = ("IG_ACCESS_TOKEN", "FB_PAGE_TOKEN", "LINKEDIN_ACCESS_TOKEN", "IG_USER_ID", "IG_USER_ID_2",
                "FB_PAGE_ID", "FB_PAGE_ID_MAIN", "MIRA_CROSSPOST")


def dry_run(o: Any, auto: str, day: dt.date, out: Path, state_dir: Path, call: Callable[..., bytes] = request,
            writer: Callable[..., dict[str, Any]] = write, artist: Callable[..., list[Path]] = draw) -> str:
    """Everything except posting, for any day: slides, clips, the PDF, the captions and a preview page (README.md,
    with every slide and where each real photo or clip came from) in `out`. Changes no record. It runs with no
    account key at all (POSTING_KEYS are taken away first), so it can't post or reach any account."""
    kept = o.env
    o.env = {k: v for k, v in kept.items() if k not in POSTING_KEYS}
    try:
        state = load(state_dir, auto)
        post = writer(o, auto, state, day, call, state_dir)
        out = out / day.isoformat() / auto
        files = artist(o, auto, post, out)
    finally:
        o.env = kept
    text = f"INSTAGRAM\n\n{post['instagram_text']}\n"
    if auto == "main":
        text += f"\n\nLINKEDIN\n\n{post['linkedin_text']}\n"
    text += f"\n\nABOUT\n\ntype: {post['type']}\nskipped types: {post.get('fell_back') or 'none'}\nslides cut by the check: {post['cut']}\n"
    (out / "captions.txt").write_text(text, encoding="utf-8")
    if post.get("maker") == "kit":
        (out / "facts.txt").write_text(kit_report(post), encoding="utf-8")
    (out / "README.md").write_text(preview_page(auto, day, post, files, out), encoding="utf-8")
    return f"Made {len(files)} slides, posted nothing: {out}. {media_said(post)}"


def kit_report(post: dict[str, Any]) -> str:
    """The facts behind a kit carousel and everything that went wrong while making it."""
    lines = [f"TOPIC: {post['topic']} [{post['group']}]", "", "FACTS USED"]
    for i, f in enumerate(post["facts"], 1):
        lines += [f"{i}. {f['fact']}", *(f"   {name}: {url}" for url, name in f["sources"].items())]
    lines += ["", "COULD NOT BE CONFIRMED, SO LEFT OUT", *([f"- {p}" for p in post["not_confirmed"]] or ["- nothing"])]
    lines += ["", "TOPICS DROPPED FIRST", f"- {post['fell_back'] or 'none'}"]
    lines += ["", "SENT BACK TO THE MODEL, AND NOTES", *([f"- {p}" for p in post["went_wrong"]] or ["- nothing"])]
    return "\n".join(lines) + "\n"


def preview_page(auto: str, day: dt.date, post: dict[str, Any], files: list[Path], out: Path) -> str:
    """A page GitHub shows with the pictures in it: every slide, the clips, and where each real one came from."""
    name = "Main account (tech lesson)" if auto == "main" else "Soulnity (book)"
    lines = [f"# {name}, {day.isoformat()}", "", "A preview only: nothing was posted anywhere.", "",
             f"**{post.get('topic', '')}**. {post.get('source', '')}", "", media_said(post), ""]
    credit = {int(m["slide"]): m for m in post.get("media") or [] if str(m.get("slide", "")).isdigit()}
    for n, f in enumerate(files, 1):
        lines.append(f"## Slide {n}")
        lines.append(f"![Slide {n}]({f.name})")
        clip = out / f"{n:02d}.mp4"
        if clip.is_file():
            lines.append(f"[Play the clip for slide {n}]({clip.name})")
        real = credit.get(n - 1)                             # media counts the idea slides; slide 1 is the cover
        lines.append(f"{'Real clip' if real and real['kind'] == 'clip' else 'Real photo'}: {real['credit']}"
                     if real else "No real photo: a drawing or text only." if 1 < n < len(files) else "")
        lines.append("")
    lines += ["## Instagram caption", "", "```", post.get("instagram_text", ""), "```"]
    if post.get("linkedin_text"):
        lines += ["", "## LinkedIn text", "", "```", post["linkedin_text"], "```"]
    return "\n".join(lines) + "\n"
