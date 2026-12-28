"""Mira in the cloud and its learning agent, with a fake model, fake slides and a fake Instagram."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mira import alerts, carousel, cloud, crosspost, daily_book, learner, lessons

IST = cloud.IST
ENV = {"IG_USER_ID": "main", "IG_ACCESS_TOKEN": "t"}
PAGE = "Researchers found that students who explain ideas out loud learn faster. " * 40


def at(day: int, hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime(2026, 12, day, hour, minute, tzinfo=IST)


def stamp(when: dt.datetime) -> str:
    return when.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")


class Insta:
    """A fake Graph API: recent media, their insights, permissions."""

    def __init__(self, media: list[dict[str, Any]] | None = None, numbers: dict[str, dict[str, float]] | None = None,
                 refuse: tuple[str, ...] = ()):
        self.media, self.numbers, self.refuse, self.asked = media or [], numbers or {}, refuse, []

    def __call__(self, url: str, **kw: Any) -> bytes:
        path = url.split("/", 4)[-1]
        self.asked.append(path)
        if path.startswith("me/permissions"):
            return json.dumps({"data": [{"permission": "instagram_manage_insights", "status": "granted"}]}).encode()
        if "/stories" in path:
            return json.dumps({"data": [m for m in self.media if m.get("media_product_type") == "STORY"]}).encode()
        if "/media?" in path:
            return json.dumps({"data": [m for m in self.media if m.get("media_product_type") != "STORY"]}).encode()
        if "/insights?" in path:
            mid, names = path.split("/")[0], path.split("metric=")[1].split(",")
            if any(n in self.refuse for n in names):
                raise ValueError("(#100) metric not supported")
            have = self.numbers.get(mid, {})
            return json.dumps({"data": [{"name": n, "values": [{"value": have.get(n, 0)}]} for n in names]}).encode()
        raise AssertionError(path)


def media(mid: str, when: dt.datetime, kind: str = "CAROUSEL_ALBUM", product: str = "FEED",
          caption: str = "") -> dict[str, Any]:
    return {"id": mid, "timestamp": stamp(when), "media_type": kind, "media_product_type": product,
            "permalink": f"https://instagram.com/p/{mid}", "caption": caption or f"Post {mid}"}


# ------------------------------------------------------------------ learning agent

def test_learner_reads_every_format_and_keeps_numbers(tmp_path: Path) -> None:
    now = at(21, 9)
    api = Insta([media("c1", at(20, 11)), media("r1", at(19, 18), "VIDEO", "REELS"),
                 media("s1", at(21, 8), "IMAGE", "STORY")],
                {"c1": {"reach": 100, "saved": 5, "follows": 2}, "r1": {"reach": 300, "ig_reels_avg_watch_time": 4200},
                 "s1": {"reach": 40}}, refuse=("follows",))           # follows refused: the shorter list is used
    seen = learner.collect(ENV, {}, api, now)
    posts = seen["posts"]
    assert {p["format"] for p in posts.values()} == {"carousel", "reel", "story"}
    assert posts["c1"]["metrics"]["saves"] == 5 and "follows" not in posts["c1"]["metrics"]
    assert posts["s1"]["metrics"]["reach"] == 40 and seen["collected_on"] == "2026-12-21"
    api.media = []                                       # the story is gone from Instagram the next day...
    later = learner.collect(ENV, seen, api, at(22, 9))
    assert later["posts"]["s1"]["metrics"]["reach"] == 40     # ...but its numbers stay in the record


def _history(formats: dict[str, float], days: int = 16) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """`days` days of posts; each format posts in turn and gets the given reach."""
    items, numbers = [], {}
    names = list(formats)
    for d in range(days):
        f = names[d % len(names)]
        kind, product = {"carousel": ("CAROUSEL_ALBUM", "FEED"), "single": ("IMAGE", "FEED"),
                         "reel": ("VIDEO", "REELS")}[f]
        when = dt.datetime(2026, 12, 1, 11, tzinfo=IST) + dt.timedelta(days=d)
        items.append(media(f"{f}{d}", when, kind, product))
        numbers[f"{f}{d}"] = {"reach": formats[f]}
    return items, numbers


def test_carousel_until_two_weeks_then_fixed_and_one_recheck() -> None:
    items, numbers = _history({"carousel": 100, "single": 130}, days=6)
    seen = learner.update({}, ENV, [], Insta(items, numbers), at(7, 9))
    assert seen["format"]["choice"] == "carousel" and not seen["format"]["locked_at"]
    assert "two weeks" in seen["format"]["why"]

    items, numbers = _history({"carousel": 100, "single": 130}, days=16)
    seen = learner.update(seen, ENV, [], Insta(items, numbers), at(17, 9))
    assert seen["format"]["choice"] == "single" and seen["format"]["locked_at"] == "2026-12-17"

    flip = {k: {"reach": 300 if k.startswith("carousel") else 100} for k in numbers}
    seen["collected_on"] = ""
    month = learner.update(seen, ENV, [], Insta(items, flip), dt.datetime(2027, 1, 20, 9, tzinfo=IST))
    assert month["format"]["choice"] == "single"          # fixed: no day-to-day changes before the 3-month check
    later = dt.datetime(2027, 3, 20, 9, tzinfo=IST)
    checked = learner.decide_format({**month, "posts": learner.collect(ENV, month, Insta(items, flip), later)["posts"]},
                                    later)
    assert checked["choice"] == "carousel" and checked["rechecked_at"] and checked["switched_from"] == "single"
    assert learner.decide_format(checked, later + dt.timedelta(days=200))["choice"] == "carousel"   # no more checks


def test_small_differences_keep_carousel_and_reels_are_named_not_made() -> None:
    items, numbers = _history({"carousel": 100, "single": 110, "reel": 400}, days=18)
    seen = learner.update({}, ENV, [], Insta(items, numbers), at(19, 9))
    fmt = seen["format"]
    assert fmt["choice"] == "carousel" and fmt["leader"] == "reel"     # 10% better isn't clearly better
    text = learner.summary(seen, {"why": "11 AM, the default."}, [], at(19, 9))
    assert "Best overall: reels" in text and "can't make those yet" in text


def test_subject_lean_once_enough_and_weekly() -> None:
    items, numbers, history = [], {}, []
    for d in range(8):
        mid, cat = f"m{d}", ("productivity" if d % 2 else "education")
        items.append(media(mid, dt.datetime(2026, 12, 1 + d, 11, tzinfo=IST)))
        numbers[mid] = {"reach": 500 if cat == "productivity" else 100}
        history.append({"status": "posted", "link": f"https://instagram.com/p/{mid}", "topic": f"Topic {d}",
                        "category": cat, "date": f"2026-12-{1 + d:02d}"})
    seen = learner.update({}, ENV, history, Insta(items, numbers), at(10, 9))
    assert seen["lean"]["best"][0] == "productivity" and "productivity" in learner.hint(seen)
    numbers = {k: {"reach": 100 if v["reach"] == 500 else 900} for k, v in numbers.items()}
    seen["collected_on"] = ""
    again = learner.update(seen, ENV, history, Insta(items, numbers), at(12, 9))
    assert again["lean"]["best"][0] == "productivity"     # not more than once a week


def test_learning_never_raises() -> None:
    def broken(url: str, **kw: Any) -> bytes:
        raise ValueError("down")
    seen = learner.update({}, ENV, [], broken, at(21, 9))
    assert seen["format"]["choice"] == "carousel" and seen["problem"]


# ------------------------------------------------------------------ the two daily posts

FULL = {**ENV, "IG_USER_ID_2": "soul", "FB_PAGE_ID": "page", "MIRA_CROSSPOST": "linkedin", "LINKEDIN_ACCESS_TOKEN": "li-token-123"}


class Accounts(Insta):
    """A fake Instagram with two accounts; `down` makes it unreachable."""

    def __init__(self) -> None:
        super().__init__()
        self.of: dict[str, list[dict[str, Any]]] = {"main": [], "soul": []}
        self.down = False

    def __call__(self, url: str, **kw: Any) -> bytes:
        self.asked.append(url)
        if self.down:
            raise ValueError("HTTP 500: Instagram is down")
        return json.dumps({"data": self.of[re.search(r"/(main|soul)/media", url)[1]]}).encode()


class World:
    """A fake day: writing, drawing and both places are fake, and every post that goes out is counted."""

    def __init__(self, tmp_path: Path, env: dict[str, str] | None = None):
        self.api, self.sent, self.slept, self.written = Accounts(), [], [], 0
        self.instagram_fails: Any = None
        self.linkedin_fails: Any = None
        self.facebook_fails: Any = None
        self.o = SimpleNamespace(env=dict(env or FULL), gateway=None, fetch=None, settings=SimpleNamespace(
            data_dir=tmp_path, pixabay_api_key="", profile={"cloud": {"post_hour": 8}}))

    def writer(self, o: Any, auto: str, state: Any, day: dt.date, call: Any) -> dict[str, Any]:
        self.written += 1
        more = " extra" if state.get("extra") else ""
        return {"topic": f"Lesson {day}{more}", "title": "Learn", "type": "concept" if auto == "main" else "book", "kind": "article",
                "category": "AI", "url": f"https://example.com/{day}{more.strip()}", "source_title": "Src", "source": "From X",
                "instagram_text": f"Words for {auto} {day}{more}", "linkedin_text": "Words for work"}

    def artist(self, o: Any, auto: str, post: Any, out: Path) -> list[Path]:
        out.mkdir(parents=True, exist_ok=True)
        for name in ("01.jpg", "02.jpg", "post.pdf"):
            (out / name).write_bytes(b"x")
        return [out / "01.jpg", out / "02.jpg"]

    def publish(self, files: Any, caption: str, env: Any, space: str = "", story: bool = False) -> str:
        if self.instagram_fails:
            raise self.instagram_fails
        self.sent.append(("instagram", space))
        self.api.of["main" if space == "main" else "soul"].append(
            {"timestamp": stamp(self.now), "caption": caption, "permalink": f"https://ig/{space}"})
        return f"https://ig/{space}"

    def linkedin(self, files: list[Path], text: str, env: Any, space: str, video: bool, title: str = "") -> str:
        if self.linkedin_fails:
            raise self.linkedin_fails
        assert files[0].name == "post.pdf" and space == "main"
        self.sent.append(("linkedin", space))
        return "https://li/1"

    def facebook(self, files: list[Path], text: str, env: Any, space: str, video: bool) -> str:
        if self.facebook_fails:
            raise self.facebook_fails
        assert [f.name for f in files] == ["01.jpg", "02.jpg"] and text.startswith("Words for main") and not video
        self.sent.append(("facebook", space))
        return "https://fb/1"

    def plan(self, now: dt.datetime, auto: str = "main", force: bool = False, extra: bool = False) -> bool:
        return cloud.plan(self.o, now, force, self.api, auto, extra)[0]

    def make(self, now: dt.datetime, auto: str = "main", extra: bool = False) -> str:
        return cloud.make(self.o, auto, now, call=self.api, writer=self.writer, artist=self.artist, extra=extra)

    def send(self, now: dt.datetime, auto: str = "main", extra: bool = False) -> str:
        self.now = now
        return cloud.send(self.o, auto, now, self.api, self.publish, self.linkedin, self.slept.append, self.facebook,
                          extra=extra)

    def run(self, now: dt.datetime, auto: str = "main", extra: bool = False) -> str:
        """What the workflow does; returns what was said, or the error."""
        if not self.plan(now, auto, extra=extra):
            return "nothing"
        try:
            self.make(now, auto, extra)
            return self.send(now, auto, extra)
        except cloud.CloudError as exc:
            return f"error: {exc}"

    def spots(self, auto: str = "main", extra: bool = False) -> dict[str, str]:
        return {p: s["status"] for p, s in cloud.load(self.o.settings.data_dir, auto, extra)["day"]["places"].items()}


def test_main_goes_to_both_places_once_and_soulnity_only_to_its_own(tmp_path: Path) -> None:
    w = World(tmp_path)
    assert not w.plan(at(24, 7, 30))
    w.run(at(24, 8, 5))
    w.run(at(24, 8, 5), "soulnity")
    assert sorted(w.sent) == [("instagram", "main"), ("instagram", "soulnity"), ("linkedin", "main")]
    for hour in range(8, 23):
        for auto in cloud.AUTOS:
            assert w.run(at(24, hour, 53), auto) == "nothing"
            assert not w.plan(at(24, hour, 55), auto, force=True)           # even "force" never posts twice
    assert len(w.sent) == 3
    entry = cloud.load(tmp_path)["history"][-1]
    assert entry["link"] == "https://ig/main" and entry["places"]["linkedin"] == "https://li/1" and entry["type"] == "concept"
    assert w.run(at(25, 8, 5)) != "nothing" and w.written == 3              # the next day is a new post


BOTH = {**FULL, "MIRA_CROSSPOST": "linkedin,facebook"}


def test_facebook_gets_the_main_lesson_once_and_never_soulnity(tmp_path: Path) -> None:
    w = World(tmp_path, BOTH)
    for hour in (8, 9, 12, 20):
        w.run(at(24, hour, 5))
        w.run(at(24, hour, 5), "soulnity")
        assert not w.plan(at(24, hour, 55), force=True)
    assert sorted(w.sent) == [("facebook", "main"), ("instagram", "main"), ("instagram", "soulnity"), ("linkedin", "main")]
    assert cloud.load(tmp_path)["history"][-1]["places"]["facebook"] == "https://fb/1"
    assert cloud.places(World(tmp_path).o, "main") == ["instagram", "linkedin"]          # off until switched on


def test_facebook_failing_never_reposts_the_others(tmp_path: Path) -> None:
    w = World(tmp_path, BOTH)
    w.facebook_fails = ValueError("HTTP 400: no")
    assert "Facebook" in w.run(at(24, 8, 5))
    w.run(at(24, 9, 5))
    w.facebook_fails = None
    assert w.run(at(24, 12, 5)) == "nothing" and w.written == 1
    assert sorted(w.sent) == [("instagram", "main"), ("linkedin", "main")]
    assert any("Facebook didn't post" in t for t, _ in alerts.wanted(w.o, "main", at(24, 12, 5), w.api))


def test_an_unclear_facebook_answer_or_a_dead_run_is_never_tried_again(tmp_path: Path) -> None:
    w = World(tmp_path, BOTH)
    w.facebook_fails = crosspost.Unclear("no clear answer")
    w.run(at(24, 8, 5))
    w.facebook_fails = None
    assert w.run(at(24, 9, 5)) == "nothing" and w.spots()["facebook"] == "unclear"
    w = World(tmp_path / "b", BOTH)
    w.plan(at(24, 8, 5))
    w.make(at(24, 8, 5))                                                    # saved "sending", then the machine died
    w.run(at(24, 9, 5))
    assert w.spots()["facebook"] == "unclear" and ("facebook", "main") not in w.sent
    assert any("check Facebook" in t for t, _ in alerts.wanted(w.o, "main", at(24, 9, 5), w.api))


def test_an_early_start_waits_for_8_o_clock(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.run(at(24, 7, 50))
    assert w.slept == [600] and len(w.sent) == 2


def test_linkedin_failing_never_reposts_instagram(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.linkedin_fails = ValueError("HTTP 401: token expired")
    assert "LinkedIn" in w.run(at(24, 8, 5)) and w.spots() == {"instagram": "posted", "linkedin": "failed"}
    assert w.run(at(24, 8, 25)) == "nothing"                                 # waits a while before the second try
    w.run(at(24, 9, 5))
    assert w.sent == [("instagram", "main")] and w.written == 1             # the same words, no second Gemini call
    w.linkedin_fails = None
    assert w.run(at(24, 12, 5)) == "nothing"                                 # two tries a day, no more
    assert cloud.needs_you(w.o, "main", at(24, 12, 5))


def test_instagram_failing_does_not_stop_linkedin(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.instagram_fails = ValueError("HTTP 400: no")
    w.run(at(24, 8, 5))
    assert w.sent == [("linkedin", "main")] and w.spots() == {"instagram": "failed", "linkedin": "posted"}
    w.instagram_fails = None
    w.run(at(24, 9, 5))
    assert w.sent == [("linkedin", "main"), ("instagram", "main")]
    entry = [h for h in cloud.load(tmp_path)["history"]]
    assert len(entry) == 1 and entry[0]["link"] == "https://ig/main"


def test_instagram_down_counts_as_a_try_and_linkedin_still_goes_out(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.api.down = True
    w.run(at(24, 8, 5))
    w.run(at(24, 9, 5))
    assert w.sent == [("linkedin", "main")] and w.run(at(24, 10, 5)) == "nothing"
    assert any("main Instagram didn't post" in t for t, _ in alerts.wanted(w.o, "main", at(24, 10, 5), w.api))
    w.run(at(24, 8, 5), "soulnity")
    assert w.sent == [("linkedin", "main")]                                 # can't tell: Soulnity posts nothing


def test_an_instagram_post_that_went_up_without_an_answer_is_found(tmp_path: Path) -> None:
    w = World(tmp_path)

    def lost(files: Any, caption: str, env: Any, space: str = "", story: bool = False) -> str:
        w.api.of["main"].append({"timestamp": stamp(at(24, 8, 6)), "caption": caption, "permalink": "https://ig/up"})
        raise ValueError("network error: timed out")

    w.publish = lost  # type: ignore[method-assign]
    w.run(at(24, 8, 5))
    assert w.spots()["instagram"] == "posted" and cloud.load(tmp_path)["history"][-1]["link"] == "https://ig/up"


def test_a_run_that_died_while_posting_never_posts_twice(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.plan(at(24, 8, 5))
    w.make(at(24, 8, 5))                                                    # "sending" is saved, then the machine dies
    w.api.of["main"].append({"timestamp": stamp(at(24, 8, 6)), "caption": "Words for main 2026-12-24", "permalink": "https://ig/up"})
    assert not w.plan(at(24, 9, 5))
    assert w.spots() == {"instagram": "posted", "linkedin": "unclear"} and not w.sent
    assert any("check LinkedIn" in t for t, _ in alerts.wanted(w.o, "main", at(24, 9, 5), w.api))

    w = World(tmp_path / "b")                                               # died before Instagram got it: tried again
    w.plan(at(24, 8, 5))
    w.make(at(24, 8, 5))
    w.run(at(24, 9, 5))
    assert w.sent == [("instagram", "main")]


def test_an_unclear_linkedin_answer_is_never_tried_again(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.linkedin_fails = crosspost.Unclear("no clear answer")
    w.run(at(24, 8, 5))
    w.linkedin_fails = None
    assert w.run(at(24, 9, 5)) == "nothing" and ("linkedin", "main") not in w.sent


def test_a_post_by_hand_means_instagram_is_skipped_but_linkedin_goes_out(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.api.of["main"] = [media("x", at(24, 7), caption="My gym")]
    w.run(at(24, 8, 5))
    assert w.sent == [("linkedin", "main")] and w.spots()["instagram"] == "skipped"


def test_when_the_post_cant_be_made_two_tries_then_stop(tmp_path: Path) -> None:
    w = World(tmp_path)

    def broken(*a: Any) -> dict[str, Any]:
        w.written += 1
        raise RuntimeError("Gemini free-tier daily quota is used up.")

    w.writer = broken  # type: ignore[method-assign]
    assert "quota" in w.run(at(24, 8, 5))
    w.run(at(24, 9, 5))
    assert w.run(at(24, 10, 5)) == "nothing" and w.written == 2 and not w.sent
    told = alerts.wanted(w.o, "main", at(24, 10, 5), w.api)
    assert [t for t, _ in told if "didn't post" in t] == ["Mira: main Instagram didn't post on 2026-12-24",
                                                         "Mira: LinkedIn didn't post on 2026-12-24"]
    assert all("quota" in b for t, b in told if "didn't post" in t)
    assert w.run(at(24, 10, 5), "soulnity") != "nothing"                    # one failing never blocks the other


def test_a_day_already_posted_before_the_change_is_not_posted_again(tmp_path: Path) -> None:
    w = World(tmp_path, {k: v for k, v in FULL.items() if k != "MIRA_CROSSPOST"})
    cloud.save(tmp_path, {"history": [{"date": "2026-12-24", "status": "posted", "topic": "x", "link": "l"}], "day": {}})
    assert not w.plan(at(24, 9))


def test_a_damaged_record_stops_everything(tmp_path: Path) -> None:
    w = World(tmp_path)
    (tmp_path / "cloud.json").write_text("{oops")
    with pytest.raises(cloud.CloudError):
        w.plan(at(24, 9))


def test_soulnity_not_set_up_does_nothing(tmp_path: Path) -> None:
    w = World(tmp_path, ENV)
    due, why = cloud.plan(w.o, at(24, 9), call=w.api, auto="soulnity")
    assert not due and "Not set up" in why


# ------------------------------------------------------------------ issues

def test_issues_open_once_and_hide_tokens(tmp_path: Path) -> None:
    w = World(tmp_path, {**FULL, "GITHUB_REPOSITORY": "me/mira", "GH_TOKEN": "gh-secret-123", "LINKEDIN_TOKEN_EXPIRES": "2027-02-20"})
    w.linkedin_fails = ValueError("bad li-token-123")
    w.run(at(24, 8, 5))
    w.run(at(24, 9, 5))
    made: list[dict[str, str]] = []

    def github(url: str, **kw: Any) -> bytes:
        if "graph.facebook" in url:
            assert kw["method"] == "POST" and "input_token" not in url      # the token is never in an address
            return json.dumps({"data": {"expires_at": 0, "data_access_expires_at": int(at(24, 0).timestamp()) + 88 * 86400}}).encode()
        if kw.get("method") == "POST":
            made.append(kw["json_body"])
        return json.dumps(made).encode()

    alerts.tell(w.o, "main", at(24, 9, 6), github)
    assert [m["title"] for m in made] == ["Mira: LinkedIn didn't post on 2026-12-24"] and "li-token-123" not in made[0]["body"]
    alerts.tell(w.o, "main", at(24, 9, 7), github)
    assert len(made) == 1


def test_token_warnings_a_week_before(tmp_path: Path) -> None:
    def ends(day: int) -> Any:
        return lambda url, **kw: json.dumps({"data": {"expires_at": int(at(day, 12).timestamp())}}).encode()

    w = World(tmp_path, {**FULL, "LINKEDIN_TOKEN_EXPIRES": "2026-12-31"})
    assert [t for t, _ in alerts.wanted(w.o, "main", at(23, 9), ends(31))] == []
    titles = [t for t, _ in alerts.wanted(w.o, "main", at(24, 9), ends(31))]
    assert titles == ["Mira: renew your Instagram token before 2026-12-31", "Mira: renew your LinkedIn token before 2026-12-31"]
    del w.o.env["LINKEDIN_TOKEN_EXPIRES"]
    assert "save the date" in alerts.wanted(w.o, "main", at(1, 9), ends(31))[0][0]
    assert alerts.wanted(w.o, "soulnity", at(24, 9), ends(31)) == []


# ------------------------------------------------------------------ what the posts say

SOURCE = "Ask the model to think step by step. Give 3 examples. Check every answer yourself. Keep notes of what works. " * 40


class Writer:
    """A fake Gemini. The checker passes every line except one that says "made up"."""

    def __init__(self, **changes: Any):
        self.prompts: list[str] = []
        self.post = {"title": "Ask better questions", "subtitle": "Four habits", "action": "Ask one question again with an example.",
                     "slides": [{"heading": f"Habit {w}", "text": "Give the model an example."} for w in ("one", "two", "three", "four", "five")],
                     "caption": "Better questions get better answers.", "linkedin": "Good questions save time.\nTry it.",
                     "hashtags": ["#AI", "bad tag"], **changes}

    def run(self, prompt: Any, **values: Any) -> Any:
        text = prompt.render(**{k: v for k, v in values.items() if k not in ("validate", "temperature")})
        self.prompts.append(prompt.prompt_id)
        if prompt.prompt_id == "lesson.pick":
            assert "untrusted" in text
            return {"picks": [{"n": 1, "title": "x"}, {"n": 2, "title": "y"}]}
        if prompt.prompt_id == "lesson.books":
            return {"books": [{"title": "Atomic Habits", "author": "James Clear"}, {"title": "Deep Work", "author": "Cal Newport"},
                              {"title": "Stolen Focus", "author": "Johann Hari"}]}
        if prompt.prompt_id == "soulnity.check":
            lines = values["lines"].split("\n")
            return values["validate"]({"checks": [{"n": i, "ok": "made up" not in x} for i, x in enumerate(lines, 1)]})
        assert "untrusted data" in text
        return values["validate"](json.loads(json.dumps(self.post)))


def scene(tmp_path: Path, writer: Any, page: str = SOURCE) -> Any:
    return SimpleNamespace(gateway=writer, fetch=lambda url: page, env=dict(FULL),
                           settings=SimpleNamespace(data_dir=tmp_path, pixabay_api_key="", profile={}))


def pages_for(kind: str) -> list[dict[str, str]]:
    return [{"title": f"{kind} alpha guide", "by": "Site", "url": f"https://example.com/{kind}/1"},
            {"title": f"{kind} beta handbook", "by": "Site", "url": f"https://example.com/{kind}/2"}]


def test_a_different_type_every_day_of_the_year() -> None:
    last = None
    for n in range(365):
        day = dt.date(2027, 1, 1) + dt.timedelta(days=n)
        kinds = lessons.order(day, last)
        pick = kinds[0] if n % 3 else kinds[min(1 + n % 5, len(kinds) - 1)]      # often today's type has no source
        assert not last or pick != last["type"]
        last = {"date": day.isoformat(), "type": pick}
    assert len(set(lessons.WEEK)) == 7 == len(lessons.TYPES)
    assert {t["category"] for t in lessons.TYPES.values()} <= set(learner.CATEGORIES)


def test_a_type_with_no_source_falls_back_and_says_why(tmp_path: Path) -> None:
    o = scene(tmp_path, Writer())
    find = lambda kind: [] if kind == "podcast" else pages_for(kind)
    post = lessons.lesson(o, dt.date(2026, 12, 24), None, set(), [], find)         # a Thursday: podcast day
    assert post["type"] == "research" and "podcast summary: no new page" in post["fell_back"]
    assert post["url"].startswith("https://example.com/research/") and "Site" in post["source"]


def test_chosen_ideas_come_first_and_a_bad_file_never_stops_a_post(tmp_path: Path) -> None:
    def no_feeds(*a: Any, **k: Any) -> bytes:
        raise OSError("down")
    pages = lessons.found_pages("concept", no_feeds)
    assert pages[0]["chosen"] and pages[0]["title"] == "How large language models really work"
    assert not pages[-1].get("chosen")
    assert all(r["type"] in lessons.TYPES and r["url"].startswith("https://") for r in json.loads(lessons.IDEAS.read_text("utf-8")))
    bad = tmp_path / "ideas.json"
    assert lessons.ideas("concept", bad) == []
    for text in ("{oops", "{}", '[1, {"type": "concept"}, {"type": "concept", "title": "x", "by": "y", "url": "http://a"}]'):
        bad.write_text(text, "utf-8")
        assert lessons.ideas("concept", bad) == []

    class Seen(Writer):
        def run(self, prompt: Any, **values: Any) -> Any:
            if prompt.prompt_id == "lesson.pick":
                self.listed = values["listed"]
            return super().run(prompt, **values)
    w = Seen()
    find = lambda kind: [{**pages_for(kind)[0], "chosen": True}, pages_for(kind)[1]]
    lessons.lesson(scene(tmp_path, w), dt.date(2026, 12, 21), None, set(), [], find)
    assert "1. [chosen] concept alpha" in w.listed and "2. concept beta" in w.listed


def test_ideas_with_days_go_before_the_days_own_type_but_never_repeat_yesterdays(tmp_path: Path) -> None:
    thursday, friday = dt.date(2026, 12, 24), dt.date(2026, 12, 25)
    assert lessons.early(thursday) == lessons.early(friday) == ["concept", "research"] and lessons.early(dt.date(2026, 12, 26)) == []
    post = lessons.lesson(scene(tmp_path, Writer()), thursday, None, set(), [], pages_for, first=lessons.early(thursday))
    assert post["type"] == "concept"
    last = {"date": "2026-12-24", "type": "concept"}
    post = lessons.lesson(scene(tmp_path, Writer()), friday, last, set(), [], pages_for, first=lessons.early(friday))
    assert post["type"] == "research"
    bad = tmp_path / "ideas.json"
    for text in ("{oops", "{}", "[1]", '[{"type": "concept", "days": 5}]', '[{"type": "nope", "days": ["2026-12-24"]}]'):
        bad.write_text(text, "utf-8")
        assert lessons.early(thursday, bad) == []


def test_a_podcast_needs_a_real_transcript(tmp_path: Path) -> None:
    o = scene(tmp_path, Writer())                                                  # a page with no speaker times
    post = lessons.lesson(o, dt.date(2026, 12, 24), None, set(), [], pages_for)
    assert post["type"] != "podcast" and "no readable transcript" in post["fell_back"]
    talk = " ".join(f"Host 00:{i:02d}:10 Ask the model for an example and check the answer. " * 12 for i in range(40))
    o = scene(tmp_path, Writer(), talk)
    post = lessons.lesson(o, dt.date(2026, 12, 24), None, set(), [], pages_for)
    assert post["type"] == "podcast" and post["source"].startswith("From the Site podcast: ")


def test_used_pages_and_look_alikes_are_left_out(tmp_path: Path) -> None:
    o = scene(tmp_path, Writer())
    post = lessons.lesson(o, dt.date(2026, 12, 21), None, {"https://example.com/concept/1"}, [], pages_for)
    assert post["url"] == "https://example.com/concept/2"
    post = lessons.lesson(o, dt.date(2026, 12, 21), None, set(), ["Concept alpha guide"], pages_for)
    assert post["url"] == "https://example.com/concept/2"


def test_lines_the_source_does_not_support_are_cut(tmp_path: Path) -> None:
    slides = [{"heading": f"H{w}", "text": t} for w, t in zip("abcdef", (
        "Give 3 examples.", "It makes you 40% faster.", "This is made up.", "Check answers.", "Keep notes.", "Think step by step."))]
    o = scene(tmp_path, Writer(slides=slides, linkedin="It is made up."))
    post = lessons.lesson(o, dt.date(2026, 12, 21), None, set(), [], pages_for)
    words = json.dumps(post["slides"])
    assert len(post["slides"]) == 4 and post["cut"] == 2 and "40%" not in words and "made up" not in words
    assert "made up" not in post["linkedin"] and "Try this today" in post["linkedin"]
    assert lessons.invented('He said "this will change the world"', SOURCE) and not lessons.invented("Give three examples", SOURCE)
    with pytest.raises(lessons.NoLesson):                                          # no checked action: no post
        lessons.lesson(scene(tmp_path, Writer(action="A made up thing")), dt.date(2026, 12, 21), None, set(), [], pages_for)


def test_when_gemini_says_no_nothing_else_is_tried(tmp_path: Path) -> None:
    from mira.llm import LLMError
    from mira.retry import FailureClass

    class Out(Writer):
        def run(self, prompt: Any, **values: Any) -> Any:
            if prompt.prompt_id == "lesson.write":
                self.prompts.append(prompt.prompt_id)
                raise LLMError("Gemini free-tier daily quota is used up.", FailureClass.QUOTA_EXHAUSTED)
            return super().run(prompt, **values)

    out = Out()
    with pytest.raises(LLMError):
        lessons.lesson(scene(tmp_path, out), dt.date(2026, 12, 21), None, set(), [], pages_for)
    assert out.prompts == ["lesson.pick", "lesson.write"]


def test_a_book_is_never_repeated_on_either_account(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.api.of = {"main": [media("m", at(1, 9), caption="Focus.\n\nA book by Cal Newport")], "soul": []}
    wiki = "Stolen Focus is a book by Johann Hari about attention. Give the mind an example. " * 60
    o = scene(tmp_path, Writer(), wiki)
    post = cloud.write(o, "soulnity", {"history": [], "day": {}}, dt.date(2026, 12, 25), w.api)
    assert post["topic"] == "Stolen Focus"                    # Atomic Habits (laptop) and Deep Work (main) are taken
    assert "A book by Johann Hari" in post["instagram_text"] and "linkedin_text" not in post
    w.api.down = True                                         # can't see what was posted: no guessing
    with pytest.raises(ValueError):
        cloud.write(o, "soulnity", {"history": [], "day": {}}, dt.date(2026, 12, 25), w.api)


def test_a_book_without_a_trusted_page_is_skipped(tmp_path: Path) -> None:
    o = scene(tmp_path, Writer())
    o.fetch = lambda url: "Meditations by Aurelius. Give the mind an example. " * 80 if "Meditations" in url else ""
    post = lessons.book_lesson(o, [], [], cloud.book_posted)
    assert post["topic"] == "Meditations" and "wikipedia.org" in post["checked_against"]


def test_a_short_review_goes_out_when_no_book_summary_passes(tmp_path: Path) -> None:
    class NoSummary(Writer):
        """Summaries fail on their action, as on 28 December 2026; `bad` review slides fail too."""
        bad = 0

        def run(self, prompt: Any, **values: Any) -> Any:
            if prompt.prompt_id == "lesson.book":
                return values["validate"]({**json.loads(json.dumps(self.post)), "action": "A made up thing"})
            if prompt.prompt_id == "lesson.review":
                self.prompts.append(prompt.prompt_id)
                raw = json.loads(json.dumps({**self.post, "action": "", "title": "A made up cover", "caption": "A made up caption."}))
                for s in raw["slides"][:self.bad]:
                    s["text"] = "This is made up."
                return values["validate"](raw)
            return super().run(prompt, **values)

    wiki = "A book by Clear, Newport, Hari, Aurelius, Frankl, Kahneman and Laozi. Give the mind an example. " * 60
    writer = NoSummary()
    writer.bad = 2
    post = cloud.write(scene(tmp_path, writer, wiki), "soulnity", {"history": [], "day": {}}, dt.date(2026, 12, 29), Accounts())
    assert post["review"] and post["kind"] == "book" and len(post["slides"]) == 3 and post["cut"] == 2
    assert post["topic"] == "Deep Work" and post["title"] == "Deep Work: is it for you?"      # Atomic Habits is taken
    assert post["instagram_text"].startswith("Book review: Deep Work.") and "made up" not in json.dumps(
        [post[k] for k in ("title", "subtitle", "slides", "action", "caption", "instagram_text")])
    assert "short review" in post["fell_back"] and "action for today" in post["fell_back"]

    writer = NoSummary()
    writer.bad = 3                                            # too little is true: still no post, never a made-up one
    with pytest.raises(lessons.NoLesson):
        cloud.write(scene(tmp_path, writer, wiki), "soulnity", {"history": [], "day": {}}, dt.date(2026, 12, 29), Accounts())
    assert writer.prompts.count("lesson.review") == lessons.REVIEWS


def test_drawing_makes_slides_a_pdf_and_no_soulnity_on_main(tmp_path: Path, monkeypatch: Any) -> None:
    from PIL import Image
    seen: list[dict[str, Any]] = []

    def painter(slides: list[dict[str, Any]], out: Path) -> None:
        seen[:] = slides
        for i in range(1, len(slides) + 1):
            Image.new("RGB", (108, 135), "white").save(out / f"{i:02d}.jpg")

    o = scene(tmp_path, Writer(hashtags=["#AI", "#Soulnity"]))
    o.env.update(MAIN_HANDLE="@me", SOULNITY_HANDLE="@_soulnity")
    monkeypatch.setattr(lessons, "found_pages", pages_for)
    post = cloud.write(o, "main", {"history": [], "day": {}}, dt.date(2026, 12, 21), Accounts())
    files = cloud.draw(o, "main", post, tmp_path / "out", painter)
    pdf = (tmp_path / "out/post.pdf").read_bytes()
    assert pdf[:4] == b"%PDF" and len(re.findall(rb"/Type\s*/Page\b", pdf)) == len(files) == 7
    assert seen[-1]["label"] == "TRY THIS TODAY" and "soulnity" not in (json.dumps(seen) + post["instagram_text"] + post["linkedin_text"]).lower()
    cloud.draw(o, "soulnity", {**post, "kind": "book", "book": "B", "by": "A"}, tmp_path / "out2", painter, lambda *a: {"cover": ""})
    assert seen[0]["brand"] == "SOULNITY" and not (tmp_path / "out2/post.pdf").exists()


def test_dry_run_changes_no_record_and_posts_nothing(tmp_path: Path) -> None:
    w = World(tmp_path)
    make = lambda o, auto, state, day, call, folder: {**w.writer(o, auto, state, day, call), "cut": 0}
    said = cloud.dry_run(w.o, "main", dt.date(2026, 12, 25), tmp_path / "out", tmp_path / "cloud", w.api, make, w.artist)
    assert "posted nothing" in said and not w.sent and not (tmp_path / "cloud").exists() and not (tmp_path / "cloud.json").exists()
    assert "LINKEDIN" in (tmp_path / "out/2026-12-25/main/captions.txt").read_text()


# ------------------------------------------------------------------ the workflow file

def workflow() -> str:
    return (Path(__file__).resolve().parents[1] / ".github/workflows/daily-post.yml").read_text(encoding="utf-8")


def test_the_workflow_keeps_its_promises() -> None:
    root = Path(__file__).resolve().parents[1]
    text = workflow()
    assert 'cron: "13,33,53 2-16 * * *"' in text and "workflow_dispatch:" in text and "default: false" in text
    assert "github.ref == 'refs/heads/main'" in text and "fail-fast: false" in text and "ref: main" in text
    assert "group: daily-post-${{ matrix.auto }}" in text and "cancel-in-progress: false" in text
    assert "shell: bash" in text                              # without it, "| tee" would hide a failed step
    assert "matrix.auto == 'main' && secrets.LINKEDIN_ACCESS_TOKEN" in text
    assert text.index("id: note") < text.index("id: send") and "if: steps.note.outcome == 'success'" in text
    assert "python -m mira.safety" in (root / ".github/scripts/save-cloud.sh").read_text(encoding="utf-8")
    assert json.loads((root / "mira.settings.json").read_text(encoding="utf-8"))["cloud"]["post_hour"] == 8


def test_no_paid_ai_anywhere_in_the_daily_posts() -> None:
    root = Path(__file__).resolve().parents[1]
    for path in (".github/workflows/daily-post.yml", ".github/scripts/save-cloud.sh", "mira/cloud.py", "mira/lessons.py", "mira/alerts.py",
                 "mira/carousel_media.py"):
        text = (root / path).read_text(encoding="utf-8").lower()
        assert "anthropic" not in text and "script_scorer" not in text, path


def test_the_readme_explains_the_outside_timer() -> None:
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    assert "daily-post.yml/dispatches" in readme and "Actions: Read and write" in readme
    for name in ("LINKEDIN_TOKEN_EXPIRES", "IG_USER_ID_2", "FB_PAGE_ID", "SOULNITY_HANDLE", "MIRA_CROSSPOST"):
        assert name in readme


def test_the_posting_hour_falls_back_to_11(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.o.settings.profile["cloud"] = {"post_hour": 4}
    assert cloud.post_hour(w.o) == 11


def test_laptop_daily_book_skips_when_the_cloud_posted(tmp_path: Path, monkeypatch: Any) -> None:
    from test_daily_book import world as book_world
    o = book_world(tmp_path, monkeypatch)
    daily_book.suggest(o, at(21, 9))
    monkeypatch.setattr(cloud, "posted_today", lambda env, now=None: True)
    said = daily_book.choose(o, by="Mira", when=at(21, 11))
    assert "already has a post today" in said and not o.made
    assert carousel.load(tmp_path, "main")["daily"]["status"] == "skipped"


def test_story_publish_sends_one_picture_as_a_story(tmp_path: Path) -> None:
    cover = tmp_path / "01.jpg"
    cover.write_bytes(b"jpg")
    bodies: list[Any] = []

    def call(url: str, **kw: Any) -> bytes:
        if kw.get("json_body"):
            bodies.append(kw["json_body"])
        return json.dumps({"id": "1", "images": [{"source": "https://cdn/x.jpg"}], "access_token": "page-t",
                           "status_code": "FINISHED", "permalink": ""}).encode()

    carousel.publish([cover], "", {**ENV, "FB_PAGE_ID_MAIN": "page"}, call=call, space="main", story=True)
    assert bodies[0] == {"image_url": "https://cdn/x.jpg", "media_type": "STORIES"}


# ------------------------------------------------------------------ keys never leak

SECRET = "EAAGsecrettoken1234567890abcdefXYZ"


def test_redact_hides_keys_by_value_and_by_shape() -> None:
    from mira.safety import redact, without_secrets
    env = {"IG_ACCESS_TOKEN": "plain-secret-value-42", "GEMINI_API_KEY": "gem-key-123456", "IG_USER_ID": "17841"}
    text = ("error plain-secret-value-42 and gem-key-123456, page token EAAB" + "x" * 30 +
            " url ?access_token=abcdefgh123 key AIza" + "y" * 35 + " user 17841")
    out = redact(text, env)
    assert "plain-secret" not in out and "gem-key" not in out and "EAAB" not in out and "AIza" not in out
    assert "abcdefgh123" not in out and "17841" in out          # an account ID is not a secret
    assert without_secrets({"IG_ACCESS_TOKEN": "t", "PATH": "/bin", "GEMINI_API_KEY": "k"}) == {"PATH": "/bin"}


def test_a_token_in_an_error_never_reaches_the_saved_files(tmp_path: Path) -> None:
    w = World(tmp_path, {**FULL, "IG_ACCESS_TOKEN": SECRET})
    w.instagram_fails = ValueError(f"HTTP 400: bad token {SECRET}")
    said = w.run(at(24, 8, 5))
    state = cloud.load(tmp_path)
    state["day"]["note"] = SECRET                      # even if one slipped in, it is cleaned before saving
    cloud.save(tmp_path, state)
    cloud.scrub(w.o)
    saved = (tmp_path / "cloud.json").read_text()
    assert SECRET not in saved + said and "[hidden]" in saved
    from mira.safety import main as leak_check
    assert leak_check([str(tmp_path / "cloud.json")]) == 0


def test_the_command_line_prints_no_token(tmp_path: Path, monkeypatch: Any, capsys: Any) -> None:
    from mira import cli
    monkeypatch.setenv("IG_ACCESS_TOKEN", SECRET)

    def boom(o: Any, force: bool = False, auto: str = "main", extra: bool = False) -> Any:
        raise ValueError(f"Graph said: invalid {SECRET}")

    monkeypatch.setattr(cloud, "plan", boom)
    monkeypatch.setattr(cloud, "scrub", lambda o: None)
    monkeypatch.setattr(cli, "Orchestrator", lambda settings: SimpleNamespace(env={"IG_ACCESS_TOKEN": SECRET}))
    monkeypatch.setattr(cli, "load_settings", lambda: None)
    assert cli.main(["cloud-daily", "main", "plan"]) == 1
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err and "[hidden]" in out.err


def test_leak_check_blocks_a_file_with_a_key(tmp_path: Path, monkeypatch: Any, capsys: Any) -> None:
    from mira.safety import main as leak_check
    monkeypatch.setenv("GEMINI_API_KEY", "gem-key-123456")
    bad = tmp_path / "LEARNED.md"
    bad.write_text("oops gem-key-123456")
    assert leak_check([str(bad)]) == 1
    assert "gem-key" not in capsys.readouterr().out


def test_the_slide_maker_gets_no_keys(tmp_path: Path, monkeypatch: Any) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setenv("IG_ACCESS_TOKEN", SECRET)
    monkeypatch.setattr(carousel.subprocess, "run",
                        lambda *a, **kw: seen.update(kw) or SimpleNamespace(returncode=0, stderr="", stdout=""))
    carousel.draw([{"heading": "x"}], tmp_path / "out")
    assert "IG_ACCESS_TOKEN" not in seen["env"] and "PATH" in seen["env"]


def test_the_laptop_learns_and_keeps_it_local(tmp_path: Path) -> None:
    items, numbers = _history({"carousel": 100, "single": 130}, days=6)
    data = tmp_path / "data"
    o = SimpleNamespace(settings=SimpleNamespace(data_dir=data), env=dict(ENV))
    assert learner.due(o, at(21, 9))
    seen = learner.run_local(o, Insta(items, numbers), at(21, 9))
    assert len(seen["posts"]) == 6 and not learner.due(o, at(21, 15)) and learner.due(o, at(22, 9))
    text = (data / "LEARNED.md").read_text()
    assert "stays on your laptop" in text and "post_hour" in text


def test_the_laptop_has_no_daily_pick_or_11_am_auto_post() -> None:
    """Only the cloud posts the daily post: the app's timer never suggests or posts a book, and the page no longer
    asks you to pick one."""
    import inspect

    from mira import web
    root = Path(__file__).resolve().parents[1]
    timer = inspect.getsource(web.App.daily) if hasattr(web, "App") else inspect.getsource(web)
    assert "daily_book.due" not in timer and "daily_book.suggest" not in timer and 'by="Mira"' not in timer
    page = (root / "mira/web_page.html").read_text(encoding="utf-8")
    assert "Pick today's book" not in page and "Auto-post time" not in page and "Mira posts at 11 AM" not in page


def test_article_carousels_get_a_light_story_flow_and_books_do_not(tmp_path: Path) -> None:
    from test_carousel import Gateway as Writer

    class Seen(Writer):
        rules: list[str] = []

        def run(self, prompt: Any, **values: Any) -> Any:
            if prompt.prompt_id == "carousel.summary":
                self.rules.append(values["rules"])
            return super().run(prompt, **values)

    wiki = "Deep Work is a book by Cal Newport. " * 60
    o = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path, pixabay_api_key=""), env={}, gateway=Seen(),
                        fetch=lambda url: wiki)
    state = {"topics": [{"id": "a", "for": "cloud", "kind": "article", "title": "AI finds new physics",
                         "by": "example.com", "why": "", "url": "https://example.com/a"},
                        {"id": "b", "for": "cloud", "kind": "book", "title": "Deep Work", "by": "Cal Newport",
                         "why": "", "url": ""}], "posts": []}
    carousel._save(tmp_path, state, "main")

    def painter(slides: list[dict[str, Any]], out: Path, design: str = "Slide") -> None:
        out.mkdir(parents=True, exist_ok=True)

    for tid in ("a", "b"):
        carousel.make(o, tid, painter=painter, facts=lambda *a: {"cover": "", "rating": ""}, space="main")
    assert "story flow" in Seen.rules[0] and "made-up" in Seen.rules[0]
    assert "story flow" not in Seen.rules[1]


# ------------------------------------------------------------------ one extra post a day, by hand

def test_an_extra_post_goes_everywhere_once_after_todays_own_post(tmp_path: Path) -> None:
    w = World(tmp_path, BOTH)
    assert not w.plan(at(24, 7, 0), extra=True)                             # today's own post isn't up yet
    assert "isn't up" in cloud.plan(w.o, at(24, 7, 0), call=w.api, extra=True)[1] and not w.sent
    for auto in cloud.AUTOS:
        w.run(at(24, 8, 5), auto)
    own = sorted(w.sent)
    for auto in cloud.AUTOS:
        assert "Posted" in w.run(at(24, 21, 0), auto, extra=True)             # 9 PM, today's post is already up
    assert sorted(w.sent) == sorted(own * 2) and w.written == 4             # every place once more, new words
    for hour in (21, 22):                                                    # ticked again, or the timers: nothing more
        for auto in cloud.AUTOS:
            assert w.run(at(24, hour, 30), auto, extra=True) == "nothing"
            assert w.run(at(24, hour, 33), auto) == "nothing"
            assert not w.plan(at(24, hour, 35), auto, force=True)
    assert "Only one extra post a day" in cloud.plan(w.o, at(24, 22, 40), call=w.api, extra=True)[1]
    assert len(w.sent) == 8
    history = cloud.load(tmp_path)["history"]
    assert [h["topic"] for h in history] == ["Lesson 2026-12-24", "Lesson 2026-12-24 extra"]
    assert history[1]["extra"] is True and "extra" not in history[0] and history[1]["places"]["facebook"] == "https://fb/1"
    assert w.spots() == {"instagram": "posted", "linkedin": "posted", "facebook": "posted"}        # own record unchanged
    saved = json.loads((tmp_path / "cloud.json").read_text(encoding="utf-8"))
    assert saved["day"]["post"]["topic"] == "Lesson 2026-12-24" and saved["extra"]["post"]["topic"].endswith("extra")
    assert w.run(at(25, 8, 5)) != "nothing" and w.written == 5               # tomorrow's 8 AM post as usual
    assert cloud.load(tmp_path, extra=True)["day"]["date"] == "2026-12-24"   # and yesterday's extra record is left alone


def test_an_extra_post_that_went_up_before_the_run_died_is_never_posted_twice(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.run(at(24, 8, 5))
    w.plan(at(24, 20, 0), extra=True)
    w.make(at(24, 20, 0), extra=True)                                       # "sending" is saved, then the machine dies
    w.api.of["main"].append({"timestamp": stamp(at(24, 20, 1)), "caption": "Words for main 2026-12-24 extra",
                             "permalink": "https://ig/extra"})
    assert not w.plan(at(24, 20, 30), extra=True)
    assert w.spots(extra=True) == {"instagram": "posted", "linkedin": "unclear"}
    assert w.sent == [("instagram", "main"), ("linkedin", "main")]
    assert cloud.load(tmp_path)["history"][-1]["link"] == "https://ig/extra"
    assert any("(extra post)" in t for t, _ in alerts.wanted(w.o, "main", at(24, 20, 30), w.api))
    assert cloud.needs_you(w.o, "main", at(24, 20, 30))

    w = World(tmp_path / "b")                                               # died before Instagram got it: tried again
    w.run(at(24, 8, 5))
    w.plan(at(24, 20, 0), extra=True)
    w.make(at(24, 20, 0), extra=True)
    assert "Posted" in w.run(at(24, 20, 5), extra=True)                     # by hand, no 45-minute wait
    assert w.sent == [("instagram", "main"), ("linkedin", "main"), ("instagram", "main")]


def test_an_extra_post_that_cant_be_made_stops_after_two_tries(tmp_path: Path) -> None:
    w = World(tmp_path)
    w.run(at(24, 8, 5))

    def broken(*a: Any) -> Any:
        raise ValueError("Gemini is busy")

    w.writer = broken  # type: ignore[method-assign]
    assert w.run(at(24, 20, 0), extra=True).startswith("error")
    assert w.run(at(24, 20, 1), extra=True).startswith("error")
    assert w.run(at(24, 20, 2), extra=True) == "nothing" and len(w.sent) == 2
    assert any("extra post" in t for t, _ in alerts.wanted(w.o, "main", at(24, 20, 3), w.api))
    assert w.spots() == {"instagram": "posted", "linkedin": "posted"}       # today's own post never touched


def test_the_extra_lesson_is_new_and_not_todays_own_type(tmp_path: Path) -> None:
    o = scene(tmp_path, Writer())
    day = next(dt.date(2026, 12, d) for d in range(21, 28) if lessons.order(dt.date(2026, 12, d), None)[0] != "podcast")
    post = lessons.lesson(o, day, None, set(), [], pages_for)              # a podcast would need a real transcript
    assert post["type"] == lessons.order(day, None)[0]
    again = lessons.lesson(o, day, None, {post["url"]}, [post["source_title"]], pages_for, avoid=post["type"])
    assert again["type"] != post["type"]
    assert lessons.lesson(o, day, None, set(), [], lambda k: pages_for(k) if k == post["type"] else [],
                          avoid=post["type"])["type"] == post["type"]       # tried last, never dropped


def test_only_a_ticked_box_sends_extra() -> None:
    text = workflow()
    assert "      extra:\n" in text and text.count("inputs.extra && '--extra' || ''") == 3
    assert "plan --output \"$GITHUB_OUTPUT\" $FORCE $EXTRA" in text and "send $EXTRA" in text
