"""Soulnity's day with a fake Gemini and a fake Instagram. From the Mira folder: python -m pytest soulnity-kit/tests -q"""
import datetime as dt, json, shutil, sys
from pathlib import Path
import pytest

KIT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(KIT / "_tools"), str(KIT.parent)]
import day as d                                   # noqa: E402
import status                                     # noqa: E402
from mira import cloud                            # noqa: E402
from mira.config import Settings, load_profile    # noqa: E402
from mira.orchestrator import Orchestrator        # noqa: E402
from mira.retry import ClassifiedError, FailureClass  # noqa: E402

DAY = dt.date(2027, 1, 5)
SAMPLES = KIT / "samples" / "day"
PAGE = "Marcus Aurelius wrote notes to himself in Greek. The poisoned arrow story is about a wounded man. " * 40


def at(h):
    return dt.datetime(2027, 1, 5, h, 30, tzinfo=cloud.IST)


class Model:
    """Answers each prompt in the right shape. `spoil` makes the first post break a rule."""
    provider, model = "gemini", "fake"

    def __init__(self):
        self.asked, self.spoil = [], False

    def generate_json(self, prompt, *, temperature=.4, schema=None):
        self.asked.append(prompt)
        if "You check a post" in prompt:
            n = len([x for x in prompt.split("LINES:")[1].split("Check every")[0].strip().splitlines() if x])
            out = {"checks": [{"n": i, "ok": True} for i in range(1, n + 1)]}
        elif "You choose the daily" in prompt:
            out = {"topics": [{"topic": "The poisoned arrow", "wikipedia": "Parable of the Poisoned Arrow", "surprise": "s", "use_today": "u"}]}
        elif "Name 10 well-known" in prompt:
            out = {"books": [{"title": t, "author": "Marcus Aurelius"} for t in ("Meditations", "Deep Work: Rules", "Walden")]}
        elif "Plan 10 days" in prompt:
            out = {"ideas": [{"idea": f"Idea {'abcdefghijkl'[i]}", "reel": "a story", "carousel": "a lesson"} for i in range(11)]}
        elif "Write 8 to 12 facts" in prompt:
            out = {"facts": [f"Fact {c}" for c in "abcdefghi"]}
        elif "writing a review" in prompt or "one-picture review" in prompt:
            out = {"tagline": "t", "big_idea": "idea", "moods": ["calm"] * 4, "themes": ["duty"], "review": "A short review.", "try_this": "Write", "caption": "Nice.", "hashtags": ["#books"]}
        else:
            topic = "The use today" in prompt
            kind = "topic-reel" if topic else "book-reel" if prompt.startswith("Write one reel") else "book-carousel"
            text = (SAMPLES / f"{kind}.json").read_text(encoding="utf-8")
            for i in range(7, 10):
                text = text.replace(f'"F{i}"', f'"F{i + 44}"')
            out = json.loads(text)
            if self.spoil and "Fix only these problems" not in prompt:
                (out.get("lines") or out["slides"])[1]["fact"] = "F99"
        return out, {"input": 1, "output": 1}


@pytest.fixture
def world(tmp_path, monkeypatch):
    kit = tmp_path / "kit"
    for f in ("_shared", "samples/day", "log", "books"):
        shutil.copytree(KIT / f, kit / f, ignore=shutil.ignore_patterns("*.mp4", "*.jpg", "*.png"))
    for b in (kit / "books").glob("*/"):
        shutil.rmtree(b)
    for f in ("wanted.json", "choosing.json"):
        (kit / "books" / f).unlink(missing_ok=True)
    monkeypatch.setattr(d, "KIT", kit)
    monkeypatch.setattr(status, "ROOT", kit)
    monkeypatch.setattr(status, "today", lambda: dt.date(2027, 1, 3))
    monkeypatch.setattr(d, "outside_links", lambda url: ["https://plato.stanford.edu/x"])
    monkeypatch.setattr(d.sources, "__defaults__", (lambda url: ["https://plato.stanford.edu/x"], 4))
    monkeypatch.setattr(d, "paint", lambda o, day, kind: fake_files(kit, day, kind))
    monkeypatch.setattr(d.carousel, "book_source", lambda o, t, a: (PAGE, "https://en.wikipedia.org/wiki/Meditations"))
    wall = []
    monkeypatch.setattr(cloud, "recent_posts", lambda env, account, *a, **k: wall if account == "IG_USER_ID_2" else pytest.fail("wrong account"))
    model = Model()
    env = {"IG_USER_ID": "111", "IG_USER_ID_2": "222", "IG_ACCESS_TOKEN": "secret-token-123", "FB_PAGE_ID": "333"}
    settings = Settings(gemini_api_key="k", gemini_model="m", gemini_fallback_model="m2", youtube_api_key=None, data_dir=tmp_path / "data",
                        output_dir=tmp_path / "out", profile=load_profile(tmp_path / "none.json"))
    (tmp_path / "data").mkdir()
    o = Orchestrator(settings, model=model, env=env, fetch=lambda url: PAGE, sleep=lambda s: None)
    o.wall, o.model = wall, model
    return o


def fake_files(kit, day, kind):
    f = kit / "days" / str(day)
    f = f / f"{kind}.mp4" if kind.endswith("reel") else f / kind / "01.jpg"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"x")
    if kind == "book-review-post":
        d.write_file(kit / "days" / str(day) / f"{kind}.json", json.dumps({"type": "review", "topic": "Meditations", "text": "A review of it."}))


def start(o):
    return d.book(o, "Meditations by Marcus Aurelius", dt.date(2027, 1, 4))


def test_a_whole_day(world):
    assert "planned" in start(world)
    said, bad = d.make(world, DAY, at(20))
    assert not bad, said
    facts = d.read_facts(d.day_dir(DAY) / "facts.md")
    assert min(facts.values()) >= 2 and "F51" in facts
    assert "book-reel, book-carousel, topic-reel" == d.note(world, DAY, at(20))
    sent = []
    said, bad = d.send(world, DAY, True, post=lambda o, day, kind: sent.append(kind) or f"https://ig/{kind}")
    assert sent == ["book-reel", "book-carousel", "topic-reel"] and not bad
    assert d.due(DAY, at(21), d.load_day(DAY)) == []
    assert "The poisoned arrow" in d.posted_titles()
    asked = len(world.model.asked)
    d.make(world, DAY, at(21))
    assert len(world.model.asked) == asked          # the words are kept: no new Gemini calls


def test_review_day_and_hours(world):
    start(world)
    assert d.due(dt.date(2027, 1, 4), at(9).replace(day=4), {"posts": {}}) == []
    assert d.due(dt.date(2027, 1, 4), at(14).replace(day=4), {"posts": {}}) == ["book-review-post"]
    assert d.due(DAY, at(9), {"posts": {}}) == ["book-reel"]


def test_a_broken_answer_goes_back(world):
    start(world)
    world.model.spoil = True
    said, bad = d.make(world, DAY, at(20))
    assert not bad, said
    assert any("Fix only these problems" in p and "F99" in p for p in world.model.asked)


def test_never_twice(world):
    start(world)
    d.make(world, DAY, at(20))
    d.note(world, DAY, at(20))
    rec = d.load_day(DAY)                           # the run died here; the carousel went up, the reels did not answer
    world.wall.append({"timestamp": "2027-01-05T14:30:00+0000", "caption": d.caption(DAY, "book-carousel"), "permalink": "https://ig/c"})
    d.settle(world, DAY, rec)
    assert [rec["posts"][k]["status"] for k in ("book-reel", "book-carousel", "topic-reel")] == ["unclear", "posted", "unclear"]
    assert d.due(DAY, at(22), rec) == []


def test_only_soulnity_and_only_after_yes(world, monkeypatch):
    start(world)
    d.make(world, DAY, at(9))
    d.note(world, DAY, at(9))
    path = d.KIT / "_shared" / "settings.json"      # the test's own copy: posting is off here, whatever the real one says
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "auto_post": False}), encoding="utf-8")
    with pytest.raises(d.Stop):
        d.send(world, DAY)
    used = {}
    monkeypatch.setattr(d.a6, "upload_instagram", lambda video, content, env, note: used.update(env) or ("1", "https://ig/r", False))
    d.send(world, DAY, True)
    assert used["IG_USER_ID"] == "222" and world.env["IG_USER_ID"] == "111"
    world.env["IG_USER_ID_2"] = "111"
    with pytest.raises(ValueError):
        d.publish(world, DAY, "book-reel")


def test_errors_never_show_a_key(world):
    start(world)
    d.make(world, DAY, at(9))
    d.note(world, DAY, at(9))

    def broken(*a):
        raise ClassifiedError(FailureClass.VALIDATION, "bad secret-token-123")
    said, bad = d.send(world, DAY, True, post=broken)
    assert bad and "secret-token" not in said + (d.day_dir(DAY) / "day.json").read_text()


def test_one_website_is_not_enough(world):
    world.fetch = lambda url: PAGE if "wikipedia" in url else ""
    with pytest.raises(d.Stop):
        d.sources(world, d.wiki("Meditations"), ["Aurelius"])


def test_next_book_takes_over(world):
    start(world)
    b = d.KIT / "books" / "walden"
    b.mkdir()
    (b / "book.md").write_text("---\ntitle: Walden\nauthor: H\nstatus: next\nstart:\npage: x\n---\n")
    d.next_book(dt.date(2027, 1, 14))
    assert d.running()["title"] == "Meditations"
    d.next_book(dt.date(2027, 1, 15))
    assert d.running()["title"] == "Walden" and d.running()["start"] == "2027-01-15"


def test_mira_picks_a_book_that_was_never_posted(world):
    said, bad = d.choose(world, at(9))
    assert "Mira chose" in said and not bad
    now = d.running()
    assert now["title"] == "Walden" and now["start"] == "2027-01-05"        # Meditations and the others named first were posted
    assert not d.needs_book(DAY) and d.needs_book(dt.date(2027, 1, 14))
    assert "No new book" in d.choose(world, at(9))[0]


def test_a_book_with_its_own_pages(world):
    world.fetch = lambda url: "" if "Almanack" in url else PAGE + url
    with pytest.raises(d.Stop):
        d.book(world, "Almanack by Eric J", DAY)
    with pytest.raises(d.Stop):                     # one website is not enough
        d.book(world, "Almanack by Eric J", DAY, ["https://a.com/1", "https://a.com/2"])
    d.book(world, "Almanack by Eric J", dt.date(2027, 1, 4), ["https://a.com/1", "https://b.com/2"], ["https://a.com/1"])
    now = d.running()
    assert now["pages"] == "https://a.com/1 https://b.com/2" and now["review"] == "https://a.com/1"
    said, bad = d.make(world, DAY, at(20))
    assert not bad, said
    assert "https://b.com/2" in (d.day_dir(DAY) / "facts.md").read_text(encoding="utf-8")


def test_a_named_book_comes_first_and_is_never_swapped(world, monkeypatch):
    row = {"title": "Almanack", "author": "Eric J", "pages": ["https://a.com/1", "https://b.com/2"], "review": ["https://a.com/1"]}
    (d.KIT / "books" / "wanted.json").write_text(json.dumps([row]), encoding="utf-8")
    world.fetch = lambda url: ""
    with pytest.raises(d.Stop):
        d.choose(world, at(8))
    assert not d.running()
    world.fetch = lambda url: PAGE
    d.choose(world, at(9))
    assert d.running()["title"] == "Almanack" and d.running()["start"] == "2027-01-05" and not d.wanted()


def test_a_late_pick_starts_tomorrow(world):
    d.choose(world, at(15))
    assert d.running()["start"] == "2027-01-06"


def test_looking_for_a_book_stops_after_two_tries(world, monkeypatch):
    monkeypatch.setattr(d, "book", lambda *a: (_ for _ in ()).throw(d.Stop("no page")))
    for _ in range(2):
        with pytest.raises(d.Stop):
            d.choose(world, at(9))
    asked = len(world.model.asked)
    assert "twice" in d.choose(world, at(9))[0] and len(world.model.asked) == asked and d.tried(DAY) == 2


def test_pictures_are_moved_back_on_the_page():
    x = d.tidy({"prop": "sun", "x": 5000, "y": -20, "size": 9})
    assert not d.scene.problems({"items": [x, x]})
