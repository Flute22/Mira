"""Mira in the cloud and its learning agent, with a fake model, fake slides and a fake Instagram."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mira import carousel, cloud, daily_book, learner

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


# ------------------------------------------------------------------ the daily run

class Gateway:
    def __init__(self) -> None:
        self.asked: list[dict[str, Any]] = []

    def run(self, prompt: Any, **values: Any) -> Any:
        prompt.render(**{k: v for k, v in values.items() if k != "validate"})
        self.asked.append(values)
        return {"articles": [{"n": 1, "title": "Explaining out loud makes you learn faster", "category": "learning"}],
                "book": {"title": "Make It Stick", "author": "Peter Brown", "category": "books"}}


def world(tmp_path: Path, posted: list[dt.datetime] | None = None) -> SimpleNamespace:
    api = Insta([media(f"x{i}", w) for i, w in enumerate(posted or [])])
    o = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path, pixabay_api_key="",
                                                 profile={"niche": "AI and learning", "feeds": {}}),
                        env=dict(ENV), gateway=Gateway(), fetch=lambda url: PAGE, api=api, made=[], stories=[])

    def make(o2: Any, tid: str, look: str, what_to_make: str = "", space: str = "", post_now: bool = False) -> str:
        state = carousel.load(tmp_path, space)
        topic = next(t for t in state["topics"] if t["id"] == tid)
        o.made.append((topic["title"], what_to_make, look, space, post_now))
        pid = f"p{len(state['posts']) + 1}"
        (carousel.folder(tmp_path, space) / pid).mkdir(parents=True)
        (carousel.folder(tmp_path, space) / pid / "01.jpg").write_bytes(b"jpg")
        state["posts"].append({"id": pid, "topic": topic["title"], "slides": 6, "status": "posted",
                               "link": f"https://instagram.com/p/{pid}"})
        carousel._save(tmp_path, state, space)
        return "Posted to your main account."

    o.make = make
    o.story = lambda files, caption, env, space, story: o.stories.append((files[0].name, space, story)) or ""
    return o


def articles(found: list[dict[str, str]]) -> Any:
    return lambda o, urls, titles: [a for a in found if cloud.fresh(a["title"], a["url"], urls, titles)]


TODAY = [{"title": "Explaining ideas out loud helps students learn faster", "url": "https://example.com/learn"},
         {"title": "A new chip launch", "url": "https://example.com/chip"}]


def test_waits_for_the_posting_time_then_posts_once(tmp_path: Path) -> None:
    o = world(tmp_path)
    assert cloud.plan(o, at(21, 9), call=o.api) == (False, "Waiting for 11 AM, today's posting time.")
    due, _ = cloud.plan(o, at(21, 11), call=o.api)
    assert due
    said = cloud.post(o, at(21, 11), call=o.api, find=articles(TODAY), make=o.make, story=o.story)
    assert "Posted today's carousel" in said and "story" in said
    title, made, look, space, post_now = o.made[0]
    assert (made, look, space, post_now) == ("carousel", "classic", "main", True)    # Dec 2026: cream
    assert o.stories == [("01.jpg", "main", True)]
    entry = cloud.load(tmp_path)["history"][-1]
    assert entry["status"] == "posted" and entry["category"] == "learning" and entry["url"] == TODAY[0]["url"]
    assert cloud.plan(o, at(21, 12), call=o.api) == (False, "Today is done (posted).")


def test_never_repeats_a_topic(tmp_path: Path) -> None:
    o = world(tmp_path)
    cloud.post(o, at(21, 11), call=o.api, find=articles(TODAY), make=o.make, story=o.story)
    o.made.clear()
    again = TODAY + [{"title": "Students who explain ideas out loud learn faster, study says",
                      "url": "https://other.example.org/explain"}]
    cloud.post(o, at(22, 11), call=o.api, find=articles(again), make=o.make, story=o.story)
    listed = o.gateway.asked[-1]["articles"]
    assert "out loud" not in listed and "chip" in listed            # the same idea from another site is left out
    assert "Explaining out loud" in o.gateway.asked[-1]["done"]


def test_skips_when_the_laptop_already_posted(tmp_path: Path) -> None:
    o = world(tmp_path, posted=[at(21, 10, 5)])
    due, why = cloud.plan(o, at(21, 11), call=o.api)
    assert not due and "already has a post today" in why
    assert cloud.post(o, at(21, 11), call=o.api, find=articles(TODAY), make=o.make) == "Today's post is already up."
    assert not o.made


def test_a_failed_post_is_never_tried_again_the_same_run(tmp_path: Path) -> None:
    o = world(tmp_path)

    def failing(o2: Any, tid: str, look: str, **kw: Any) -> str:
        state = carousel.load(tmp_path, "main")
        state["posts"].append({"id": "f", "topic": "x", "slides": 6, "status": "failed", "link": ""})
        carousel._save(tmp_path, state, "main")
        raise ValueError("The post didn't go out.")

    with pytest.raises(cloud.CloudError):
        cloud.post(o, at(21, 11), call=o.api, find=articles(TODAY), make=failing)
    assert len(carousel.load(tmp_path, "main")["posts"]) == 1
    assert cloud.load(tmp_path)["history"][-1]["status"] == "failed"


def test_an_unreadable_article_falls_back_to_the_book(tmp_path: Path) -> None:
    o = world(tmp_path)
    o.fetch = lambda url: "too short"
    cloud.post(o, at(21, 11), call=o.api, find=articles(TODAY), make=o.make, story=o.story)
    assert o.made[0][0] == "Make It Stick"
    assert cloud.load(tmp_path)["history"][-1]["kind"] == "book"


def test_single_picture_days_make_a_book_review(tmp_path: Path) -> None:
    o = world(tmp_path)
    o.settings.profile["cloud"] = {"format": "single"}
    cloud.post(o, at(21, 11), call=o.api, find=articles(TODAY), make=o.make, story=o.story)
    assert o.made[0][:2] == ("Make It Stick", "review")


def test_cant_tell_means_no_post(tmp_path: Path) -> None:
    o = world(tmp_path)
    o.env = {}
    with pytest.raises(ValueError):
        cloud.plan(o, at(21, 11), call=o.api)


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
    o = world(tmp_path)
    o.env["IG_ACCESS_TOKEN"] = SECRET

    def leaky(o2: Any, tid: str, look: str, **kw: Any) -> str:
        state = carousel.load(tmp_path, "main")
        state["posts"].append({"id": "f", "topic": "x", "slides": 6, "status": "failed", "link": "",
                               "problem": f"HTTP 400: bad token {SECRET}"})
        carousel._save(tmp_path, state, "main")
        raise ValueError(f"The post didn't go out. {SECRET}")

    with pytest.raises(cloud.CloudError) as err:
        cloud.post(o, at(21, 11), call=o.api, find=articles(TODAY), make=leaky)
    cloud.scrub(o)
    saved = [(tmp_path / "cloud.json").read_text(), (tmp_path / "carousels-main" / "state.json").read_text()]
    assert all(SECRET not in s for s in saved) and all("[hidden]" in s for s in saved)
    from mira.safety import main as leak_check
    assert leak_check([str(tmp_path / "cloud.json")]) == 0
    assert SECRET in str(err.value)                    # the raw error stays in memory; the command line cleans it


def test_the_command_line_prints_no_token(tmp_path: Path, monkeypatch: Any, capsys: Any) -> None:
    from mira import cli
    monkeypatch.setenv("IG_ACCESS_TOKEN", SECRET)

    def boom(o: Any, force: bool = False) -> Any:
        raise ValueError(f"Graph said: invalid {SECRET}")

    monkeypatch.setattr(cloud, "plan", boom)
    monkeypatch.setattr(cloud, "scrub", lambda o: None)
    monkeypatch.setattr(cli, "Orchestrator", lambda settings: SimpleNamespace(env={"IG_ACCESS_TOKEN": SECRET}))
    monkeypatch.setattr(cli, "load_settings", lambda: None)
    assert cli.main(["cloud-daily", "--plan"]) == 1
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


def test_the_cloud_reads_no_insights_and_saves_no_numbers(tmp_path: Path) -> None:
    o = world(tmp_path)
    o.settings.profile["cloud"] = {"post_hour": 13}
    assert cloud.plan(o, at(21, 12), call=o.api)[0] is False and cloud.plan(o, at(21, 13), call=o.api)[0]
    cloud.post(o, at(21, 13), call=o.api, find=articles(TODAY), make=o.make, story=o.story)
    assert not any("insights" in a or "permissions" in a for a in o.api.asked)
    saved = json.loads((tmp_path / "cloud.json").read_text())
    assert set(saved) == {"history"} and not (tmp_path / "LEARNED.md").exists()
    assert set(saved["history"][0]) <= {"date", "status", "topic", "url", "source_title", "kind", "category",
                                        "format", "link", "post_id", "at", "story"}


def test_bad_cloud_settings_fall_back_to_11_and_carousel(tmp_path: Path) -> None:
    o = world(tmp_path)
    o.settings.profile["cloud"] = {"post_hour": 4, "format": "reel"}
    assert cloud.choices(o) == (11, "carousel")


def test_the_laptop_learns_and_keeps_it_local(tmp_path: Path) -> None:
    items, numbers = _history({"carousel": 100, "single": 130}, days=6)
    data = tmp_path / "data"
    o = SimpleNamespace(settings=SimpleNamespace(data_dir=data), env=dict(ENV))
    assert learner.due(o, at(21, 9))
    seen = learner.run_local(o, Insta(items, numbers), at(21, 9))
    assert len(seen["posts"]) == 6 and not learner.due(o, at(21, 15)) and learner.due(o, at(22, 9))
    text = (data / "LEARNED.md").read_text()
    assert "stays on your laptop" in text and "post_hour" in text


def test_the_cloud_posts_at_8_am_ist(tmp_path: Path) -> None:
    """mira.settings.json sets 8 AM; the workflow tries three times an hour; the 02:33 UTC try is 8:03 AM IST."""
    o = world(tmp_path)
    o.settings.profile["cloud"] = {"post_hour": 8}
    assert cloud.choices(o)[0] == 8
    assert cloud.plan(o, at(21, 7, 30), call=o.api)[0] is False and cloud.plan(o, at(21, 8, 30), call=o.api)[0]
    root = Path(__file__).resolve().parents[1]
    assert json.loads((root / "mira.settings.json").read_text(encoding="utf-8"))["cloud"]["post_hour"] == 8
    assert 'cron: "13,33,53 2-16 * * *"' in (root / ".github/workflows/daily-post.yml").read_text(encoding="utf-8")


def test_an_outside_timer_can_start_the_run_without_forcing_a_post() -> None:
    """The backup alarm (README) calls workflow_dispatch with just a ref: it must stay available, still run only
    from main, and 'force' must stay off by default so the posting hour and the once-a-day rule decide."""
    root = Path(__file__).resolve().parents[1]
    text = (root / ".github/workflows/daily-post.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in text and "github.ref == 'refs/heads/main'" in text
    assert "default: false" in text and "group: daily-post" in text and "cancel-in-progress: false" in text
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "workflow_dispatch" not in readme and "daily-post.yml/dispatches" in readme and "Actions: Read and write" in readme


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


def test_a_book_already_posted_is_never_picked_again(tmp_path: Path) -> None:
    o = world(tmp_path)
    o.fetch = lambda url: "too short"                           # no article today: only the backup book is left
    o.api.media = [media("b1", at(20, 9), caption="Learn how small changes add up.\n\nA book by Peter Brown\n\n#books")]
    with pytest.raises(cloud.CloudError):
        cloud.post(o, at(21, 11), call=o.api, find=articles(TODAY), make=o.make, story=o.story)
    assert not o.made
    assert cloud.book_posted("Atomic Habits", "James Clear", ["This 2018 book... A book by James Clear"], [])
    assert cloud.book_posted("The Psychology of Money", "Morgan Housel", [], ["The Psychology of Money"])
    assert not cloud.book_posted("Make It Stick", "Peter Brown", ["A book by James Clear"], ["Deep Work"])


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
