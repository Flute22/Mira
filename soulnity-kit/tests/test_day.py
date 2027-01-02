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
            out = {"ideas": [{"idea": f"Idea {'abcdefghijkl'[i]} says that anger hurts the angry person first", "reel": "a story", "carousel": "a lesson"} for i in range(11)]}
        elif "facts that help to tell it" in prompt:
            out = {"facts": [f"Fact {c} says that Marcus wrote notes to himself in Greek" for c in "abcdefghi"]}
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
                del (out.get("lines") or out["slides"])[2:]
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
    monkeypatch.setattr(d.sources, "__defaults__", (lambda url: ["https://plato.stanford.edu/x"], 4, 2))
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
    assert min(n for f, n in facts.items() if f != "F1") >= 2 and "F51" in facts      # F1 is the day's idea, from the plan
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
    assert any("Fix only these problems" in p and "needs 4 to" in p for p in world.model.asked)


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


# ---------------------------------------------------------------- Soulnity does not skip a post
def sample(kind):
    return json.loads((SAMPLES / f"{kind}.json").read_text(encoding="utf-8"))


def answers(world, monkeypatch, change, bad=lambda line: False, topics=True):
    """The fake writer's answer goes through `change`; the fact check says no to lines for which `bad` is true."""
    plain = world.model.generate_json

    def reply(prompt, **k):
        out, used = plain(prompt, **k)
        if prompt.startswith("Write one"):
            world.writes = getattr(world, "writes", 0) + 1
            out = change(out)
        if "You check a post" in prompt:
            lines = [x for x in prompt.split("LINES:")[1].split("Check every")[0].strip().splitlines() if x]
            out = {"checks": [{"n": i, "ok": not bad(x)} for i, x in enumerate(lines, 1)]}
        return out, used
    monkeypatch.setattr(world.model, "generate_json", reply)


def test_small_slips_are_repaired_without_asking_again(world, monkeypatch):
    def slips(post):
        post["hashtags"] = ["mindful living", "#books!"]                       # 31 December and 2 January
        if post["type"] == "reel":
            post["lines"][0]["say"] = "This man ruled all of Rome, and he still struggled to get out of bed."      # 15 words, the limit was 12
            post["lines"][1]["art"] = {"items": [{"prop": "spaceship"}]}
            post["lines"][2]["fact"] = "F99"
            post["cover_title"] = "Why did the most powerful emperor in all of Rome hate his mornings?"
        else:
            post["slides"][0]["title"] = "Why did the most powerful emperor in all of Rome hate his mornings?"
            post["slides"][1]["body"] = "He wrote this for himself. " * 20
        return post
    start(world)
    answers(world, monkeypatch, slips)
    said, bad = d.make(world, DAY, at(20))
    assert not bad and "Problems" not in said and world.writes <= 4          # only a short reel is asked for twice
    for kind in ("book-reel", "book-carousel", "topic-reel"):
        post = json.loads((d.day_dir(DAY) / f"{kind}.json").read_text(encoding="utf-8"))
        title = post["cover_title"] if "lines" in post else post["slides"][0]["title"]
        assert not d.check(post) and len(title) <= d.COVER and len(post["hashtags"]) >= 3


def test_an_untrue_line_goes_and_the_post_stays(world, monkeypatch):
    def lies(post):
        (post.get("lines") or post["slides"])[2].update({"say": "He could fly."} if "lines" in post else {"body": "He could fly."})
        (post.get("lines") or post["slides"])[3].update({"say": "He could fly high."} if "lines" in post else {"title": "He could fly high."})
        return post
    start(world)
    answers(world, monkeypatch, lies, bad=lambda line: "could fly" in line)
    said, bad = d.make(world, DAY, at(20))
    assert not bad, said
    for kind in ("book-reel", "book-carousel", "topic-reel"):
        text = (d.day_dir(DAY) / f"{kind}.json").read_text(encoding="utf-8")
        assert "could fly" not in text and not d.check(json.loads(text))


def test_a_second_answer_that_never_comes_leaves_no_untrue_line(world, monkeypatch):
    start(world)
    row = [f"- F{i}: Marcus wrote this down as note number {i} | https://a.com | https://b.com" for i in range(1, 7)]
    folder = d.day_dir(DAY)
    d.write_file(folder / "facts.md", "\n".join(row))

    def lies(post):
        if world.writes > 1:
            raise ClassifiedError(FailureClass.QUOTA_EXHAUSTED, "no more")
        for q in post["lines"][1:4]:
            q["say"] = "He could fly."
        return post
    answers(world, monkeypatch, lies, bad=lambda line: "could fly" in line)
    post = d.write_post(world, "book-reel", "book", "x", row, folder)
    assert "could fly" not in json.dumps(post) and len(post["lines"]) >= 4 and not d.check(post)


def test_without_usable_words_a_plain_post_goes_out(world, monkeypatch):
    start(world)
    answers(world, monkeypatch, lambda post: {"nonsense": 1}, bad=lambda line: False)
    said, bad = d.make(world, DAY, at(20))
    assert not bad, said
    assert d.note(world, DAY, at(20)) == "book-reel, book-carousel, topic-reel"


def test_an_unused_post_is_the_backup_when_gemini_is_out(world, monkeypatch):
    start(world)
    old = dt.date(2027, 1, 2)
    d.write_file(d.day_dir(old) / "topic-reel.json", json.dumps({**sample("topic-reel"), "topic": "Kintsugi"}))
    d.save_day(world, old, {"posts": {"topic-reel": {"status": "unclear"}}})

    def out(prompt, **k):
        raise ClassifiedError(FailureClass.QUOTA_EXHAUSTED, "used up")
    monkeypatch.setattr(world.model, "generate_json", out)
    said, bad = d.make(world, DAY, at(20))
    assert not bad, said                                # the book posts come from the plan's own checked ideas
    assert json.loads((d.day_dir(DAY) / "topic-reel.json").read_text(encoding="utf-8"))["from"] == "2027-01-02"
    d.save_day(world, DAY, {"posts": {"topic-reel": {"status": "posted"}}})
    assert d.leftover(world, dt.date(2027, 1, 6), "topic-reel") is None       # used once
    (d.day_dir(DAY) / "topic-reel.json").unlink()
    world.wall.append({"timestamp": "2027-01-02T14:30:00+0000", "caption": d.caption(old, "topic-reel"), "permalink": "x"})
    assert d.leftover(world, DAY, "topic-reel") is None                       # it was up after all


def test_soulnity_leaves_ai_for_the_main_post(world, monkeypatch):
    start(world)
    monkeypatch.setattr(d, "AI_A_DAY", 3)
    asked = len(world.model.asked)
    d.make(world, DAY, at(20))
    assert len(world.model.asked) - asked <= 3 and d.load_day(DAY)["ai"] == 3


def test_a_reel_that_did_not_arrive_is_sent_again(world, monkeypatch):
    start(world)
    d.make(world, DAY, at(20))
    d.note(world, DAY, at(20))
    tries = []

    def broken(video, content, env, note):
        tries.append(1)
        note("CONTAINER")
        raise ClassifiedError(FailureClass.TRANSIENT, "Broken pipe")
    monkeypatch.setattr(d.a6, "upload_instagram", broken)
    monkeypatch.setattr(d.carousel, "publish", lambda *a, **k: "https://ig/c")
    d.send(world, DAY, True)
    spot = d.load_day(DAY)["posts"]["book-reel"]
    assert len(tries) == 4 and spot["status"] == "failed"

    def unsure(video, content, env, note):
        note("PUBLISHING")
        raise ClassifiedError(FailureClass.TRANSIENT, "Broken pipe")
    monkeypatch.setattr(d.a6, "upload_instagram", unsure)
    with pytest.raises(ClassifiedError):                # it may be up: never twice
        d.publish(world, DAY, "book-reel")


def test_the_first_page_has_two_lines_at_most():
    import carousel as painter
    for title in ("Anger hurts you first", "W" * 20 + " " + "W" * 22, "A Roman emperor's notes to himself every day"):
        for width, size in ((896, 88), (900, 96)):
            s = painter.two_lines(title, "title", size, width)
            assert len(painter.wrap(title, "title", s, width)) <= 2


def test_empty_facts_are_not_used(world):
    for line in ("The text mentions that happiness is a skill.", "Naval Ravikant discusses happiness in his podcasts.",
                 "The discussions highlight health and wealth.", "Specific knowledge is a concept discussed by Naval."):
        assert d.EMPTY.search(line)
    assert not d.EMPTY.search("Naval rated his happiness two out of ten, ten years ago.")
    start(world)
    d.write_file(d.day_dir(DAY) / "facts.md", "- F1: The text mentions calm | https://a.com | https://b.com\n")
    d.make(world, DAY, at(9))
    text = (d.day_dir(DAY) / "facts.md").read_text(encoding="utf-8")
    assert "The text mentions" not in text and "- F1: Idea a says" in text


def test_our_own_words_are_never_shown_as_a_quote():
    truth = {"F1": "Peace is the space between your thoughts.", "F2": 'He wrote: "Do every act as if it were your last."'}
    post = {**sample("book-carousel"), "type": "carousel", "about": "book"}
    for text, layout in (("Peace is the space between your thoughts", "text"), ("Do every act as if it were your last.", "quote")):
        post["slides"][1:-1] = [{"layout": "quote", "quote": text, "source": "The book", "fact": ["F1"]}]
        out = d.repair(json.loads(json.dumps(post)), "book-carousel", {"F1": 1, "F2": 1}, truth)
        assert out["slides"][1]["layout"] == layout


def test_a_line_that_leaned_on_an_untrue_one_goes_too():
    rows = [{"say": x} for x in ("Arjuna was afraid.", "Krishna drove the chariot.", "He said: do your duty.", "People still read it.")]
    assert d.with_leaning(rows, [rows[1]]) == rows[1:3]
    assert d.four_words("The Bhagavad Gita on Detachment") == "Bhagavad Gita on Detachment" and d.four_words("Notes of a king on war") == "Notes of a king"


def test_a_reel_is_sent_with_its_size(tmp_path, monkeypatch):
    """Without Content-Length, Python sends the video in chunks and Instagram closes the line ("Broken pipe")."""
    video, sent = tmp_path / "r.mp4", {}
    video.write_bytes(b"x" * 1234)

    def call(url, *, headers=None, **k):
        if "rupload" in url:
            sent.update(headers)
        return 200, {}, json.dumps({"id": "1", "success": True, "status_code": "FINISHED", "permalink": "https://ig/r"}).encode()
    monkeypatch.setattr(d.a6, "_call", call)
    env = {"IG_USER_ID": "222", "IG_USER_ID_2": "111", "IG_ACCESS_TOKEN": "t", "FB_PAGE_ID": "3"}
    assert d.a6.upload_instagram(video, {"metadata": {"caption": "c"}}, env, lambda *a: None)[1] == "https://ig/r"
    assert sent["Content-Length"] == sent["file_size"] == "1234"


def test_a_short_reel_goes_back_once_for_more_detail(world, monkeypatch):
    row = [f"- F{i}: Marcus wrote this down as note number {i} | https://a.com | https://b.com" for i in range(1, 9)]
    full = len(sample("book-reel")["lines"])

    def short_first(post):
        post["lines"] = post["lines"][:5] if world.writes == 1 else post["lines"]
        return post
    answers(world, monkeypatch, short_first)
    post = d.write_post(world, "book-reel", "book", "x", row, d.day_dir(DAY))
    assert world.writes == 2 and len(post["lines"]) == full and d.spoken(post) >= d.LONG_REEL
    world.writes = 0
    monkeypatch.setattr(d, "LONG_REEL", 500)            # never long enough: the longest true one still goes out
    assert d.spoken(d.write_post(world, "book-reel", "book", "x", row, d.day_dir(DAY))) > 90 and world.writes == 2


def test_music_follows_the_feeling():
    import numpy as np
    import reel
    plain = reel.music(12, 4)
    assert np.array_equal(plain, reel.music(12, 4, "no such mood"))         # unknown: the music every reel had before
    for mood in ("sad", "hopeful", "wonder"):
        m = reel.music(12, 4, mood)
        assert len(m) == len(plain) and np.isfinite(m).all() and .2 < np.abs(m).max() <= 1.4 and not np.array_equal(m, plain)


def test_emotion_is_the_exception(world):
    one, two, three = (d.day_dir(dt.date(2027, 1, n)) for n in (5, 6, 7))
    assert d.mood_for({}, one) == "calm" and d.mood_for({"mood": "angry"}, one) == "calm"
    assert d.mood_for({"mood": "sad"}, one) == "sad"
    d.write_file(one / "topic-reel.json", json.dumps({"mood": "sad"}))
    assert d.mood_for({"mood": "sad"}, two) == "calm"           # never two emotional reels in a row
    d.write_file(two / "book-reel.json", json.dumps({"mood": "calm"}))
    assert d.mood_for({"mood": "hopeful"}, three) == "hopeful"
