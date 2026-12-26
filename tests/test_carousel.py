"""Soulnity carousels, with a fake model, fake slides and a fake Instagram."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mira import carousel


class Gateway:
    def run(self, prompt: Any, **values: Any) -> Any:
        prompt.render(**{k: v for k, v in values.items() if k != "validate"})
        if prompt.prompt_id == "review.topics":
            return {"books": [{"title": "The Alchemist", "author": "Paulo Coelho", "why": "dreams"}]}
        if prompt.prompt_id == "review.write":
            return values["validate"]({"moods": ["Hopeful"], "themes": ["destiny"], "review": "A tale.",
                                       "caption": "Read it.", "hashtags": []})
        if prompt.prompt_id == "soulnity.check":
            n = values["lines"].count("\n") + 1                # every line passes, except any that says "made up"
            lines = values["lines"].split("\n")
            return values["validate"]({"checks": [{"n": i, "ok": "made up" not in lines[i - 1]} for i in range(1, n + 1)]})
        if prompt.prompt_id == "carousel.topics":
            return {"articles": [{"n": 1, "title": "Why sleep matters", "why": "health"}],
                    "books": [{"title": "Deep Work", "author": "Cal Newport", "why": "focus"}]}
        return values["validate"]({"title": "Deep Work", "slides": [{"heading": "A", "text": "b"}] * 3,
                                   "takeaway": "Try it", "caption": "A summary.", "hashtags": ["#books", "no"]})


def test_pick_a_topic_and_the_rest_happens(tmp_path: Path) -> None:
    wiki = "Deep Work is a book by Cal Newport. The Alchemist is a novel by Paulo Coelho. " * 20
    o = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path, pixabay_api_key=""), env={}, gateway=Gateway(),
                        fetch=lambda url: wiki)
    carousel.topics(o, "carousel", articles=lambda: [{"title": "Sleep", "url": "https://www.example.com/a"}])
    topics = carousel.load(tmp_path)["topics"]
    assert [(t["kind"], t["by"]) for t in topics] == [("article", "example.com"), ("book", "Cal Newport")]

    def painter(slides: list[dict[str, Any]], out: Path, design: str = "Slide") -> None:
        out.mkdir(parents=True, exist_ok=True)
        for i, _ in enumerate(slides, 1):
            (out / f"{i:02d}.jpg").write_bytes(b"jpg")

    assert "isn't connected" in carousel.make(o, topics[1]["id"], painter=painter)
    post = carousel.load(tmp_path)["posts"][0]
    assert (post["slides"], post["status"]) == (5, "ready") and "#books" in post["caption"]
    assert carousel.slide_path(tmp_path, post["id"], 5) and not carousel.slide_path(tmp_path, "../x", 1)

    nothing = {"cover": "", "rating": ""}                  # the same book topic makes both
    carousel.make(o, topics[1]["id"], painter=painter, facts=lambda *a: nothing, what_to_make="review")
    assert [t["made"] for t in carousel.load(tmp_path)["topics"] if t["id"] == topics[1]["id"]] == [["carousel", "review"]]

    carousel.topics(o, "review")
    review = [t for t in carousel.load(tmp_path)["topics"] if t["for"] == "review"][0]
    carousel.make(o, review["id"], painter=painter, facts=lambda *a: {"cover": "", "rating": ""})
    assert carousel.load(tmp_path)["posts"][-1]["slides"] == 1

    o.env = {k: "1" for k in carousel.KEYS} | {"IG_USER_ID": "main"}
    assert carousel.post(o, post["id"], send=lambda *a, **k: "https://instagram.com/p/x") == "Posted to the Soulnity account."
    assert carousel.load(tmp_path)["posts"][0]["status"] == "posted"


def test_publish_sends_each_slide_then_the_carousel(tmp_path: Path) -> None:
    files = [tmp_path / "01.jpg", tmp_path / "02.jpg"]
    for f in files:
        f.write_bytes(b"jpg")
    calls: list[str] = []
    tokens: dict[str, str] = {}

    def call(url: str, **kw: Any) -> bytes:
        calls.append(url.split("/", 4)[-1].split("?")[0])
        tokens[calls[-1]] = kw["headers"]["Authorization"]
        return json.dumps({"id": str(len(calls)), "images": [{"source": "https://cdn/x.jpg"}],
                           "access_token": "page-t", "status_code": "FINISHED",
                           "permalink": "https://instagram.com/p/y"}).encode()

    env = {"IG_USER_ID": "main", "IG_USER_ID_2": "ig", "FB_PAGE_ID": "page", "IG_ACCESS_TOKEN": "t"}
    assert carousel.publish(files, "hi", env, call=call) == "https://instagram.com/p/y"
    assert calls[0] == "page" and calls.count("page/photos") == 2 and calls.count("ig/media") == 3
    assert "ig/media_publish" in calls
    assert tokens["page/photos"] == "Bearer page-t" and tokens["ig/media"] == "Bearer t"   # slides go as the Page


def test_no_page_token_stops_before_any_upload(tmp_path: Path) -> None:
    calls: list[str] = []

    def call(url: str, **kw: Any) -> bytes:
        calls.append(url)
        return b"{}"                               # Facebook gave no Page token

    f = tmp_path / "01.jpg"
    f.write_bytes(b"jpg")
    env = {"IG_USER_ID": "main", "IG_USER_ID_2": "ig", "FB_PAGE_ID": "page", "IG_ACCESS_TOKEN": "t"}
    try:
        carousel.publish([f], "hi", env, call=call)
    except ValueError as exc:
        assert "pages_manage_posts" in str(exc)
    else:
        raise AssertionError("posted without the Page token")
    assert len(calls) == 1                         # only the token request, no slide was sent


def test_soulnity_never_posts_to_the_main_account(tmp_path: Path) -> None:
    sent: list[str] = []

    def call(url: str, **kw: Any) -> bytes:
        sent.append(url)
        return b"{}"

    files = [tmp_path / "01.jpg"]
    files[0].write_bytes(b"jpg")
    main_only = {"IG_USER_ID": "main", "IG_ACCESS_TOKEN": "t", "FB_PAGE_ID": "page"}
    for env, why in ((main_only, "IG_USER_ID_2"), ({**main_only, "IG_USER_ID_2": "main"}, "same as IG_USER_ID")):
        assert not carousel.connected(env) and why in carousel.problem(env)
        try:
            carousel.publish(files, "hi", env, call=call)
        except ValueError as exc:
            assert why in str(exc)
        else:
            raise AssertionError("posted without the Soulnity account")
    assert sent == []                          # nothing was sent anywhere


def test_colour_changes_each_month() -> None:
    import datetime as dt
    months = [dt.date(2026, 12, 5), dt.date(2027, 1, 5), dt.date(2027, 2, 5), dt.date(2027, 3, 5), dt.date(2027, 4, 5)]
    assert [carousel.month_look(d) for d in months] == ["classic", "sage", "night", "classic", "sage"]


def _painter(slides: list[dict[str, Any]], out: Path, design: str = "Slide") -> None:
    out.mkdir(parents=True, exist_ok=True)
    for i, _ in enumerate(slides, 1):
        (out / f"{i:02d}.jpg").write_bytes(b"jpg")


def test_lines_the_source_doesnt_support_are_cut(tmp_path: Path) -> None:
    class Inventing(Gateway):
        def run(self, prompt: Any, **values: Any) -> Any:
            if prompt.prompt_id == "carousel.summary":
                return values["validate"]({"title": "Deep Work", "slides": [{"heading": "A", "text": "true"}] * 3
                                           + [{"heading": "B", "text": "a made up number"}],
                                           "takeaway": "Try it", "caption": "A summary.", "hashtags": []})
            return super().run(prompt, **values)

    wiki = "Deep Work is a book by Cal Newport about focus. " * 30
    o = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path, pixabay_api_key=""), env={}, gateway=Inventing(),
                        fetch=lambda url: wiki)
    carousel.topics(o, "carousel", articles=lambda: [])
    book = carousel.load(tmp_path)["topics"][0]
    carousel.make(o, book["id"], painter=_painter, facts=lambda *a: {"cover": "", "rating": ""})   # no cover found
    post = carousel.load(tmp_path)["posts"][0]
    assert post["slides"] == 5 and "1 that couldn't be checked was cut" in post["checked"]   # cover + 3 + end
    assert post["look"] == carousel.month_look()                     # with a cover, test_book_theme.py covers it


def test_nothing_is_made_without_a_source_to_check_against(tmp_path: Path) -> None:
    o = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path, pixabay_api_key=""), env={}, gateway=Gateway(),
                        fetch=lambda url: "")
    carousel.topics(o, "carousel", articles=lambda: [])
    book = carousel.load(tmp_path)["topics"][0]
    try:
        carousel.make(o, book["id"], painter=_painter)
    except ValueError as exc:
        assert "trusted page" in str(exc)
    else:
        raise AssertionError("made a post with nothing to check it against")
    assert carousel.load(tmp_path)["posts"] == []


def test_each_space_posts_only_to_its_own_account(tmp_path: Path) -> None:
    sent: list[str] = []
    drawn: list[list[dict[str, Any]]] = []

    def send(files: list[Path], caption: str, env: dict[str, str], space: str = "soulnity") -> str:
        sent.append(space)
        assert "soulnity" not in caption.lower() or space == "soulnity"
        return "https://instagram.com/p/" + space

    def painter(slides: list[dict[str, Any]], out: Path, design: str = "Slide") -> None:
        drawn.append(slides)
        _painter(slides, out, design)

    wiki = "Deep Work is a book by Cal Newport. " * 30
    env = {"IG_USER_ID": "main", "IG_USER_ID_2": "soul", "IG_ACCESS_TOKEN": "t", "FB_PAGE_ID": "page",
           "MAIN_HANDLE": "@me", "SOULNITY_HANDLE": "@soul"}
    o = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path, pixabay_api_key=""), env=env, gateway=Gateway(),
                        fetch=lambda url: wiki)
    for space in ("main", "soulnity"):
        carousel.topics(o, "carousel", articles=lambda: [], space=space)
    real = carousel.publish
    carousel.publish = send                     # type: ignore[assignment]
    try:
        main_book = carousel.load(tmp_path, "main")["topics"][0]
        said = carousel.make(o, main_book["id"], painter=painter, space="main")       # Make only makes
        assert sent == [] and "not posted yet" in said
        assert carousel.load(tmp_path, "main")["posts"][0]["status"] == "ready"
        carousel.post(o, carousel.load(tmp_path, "main")["posts"][0]["id"], space="main")   # its own button
        soul_book = carousel.load(tmp_path, "soulnity")["topics"][0]
        carousel.make(o, soul_book["id"], painter=painter, space="soulnity")
    finally:
        carousel.publish = real                 # type: ignore[assignment]
    assert sent == ["main", "soulnity"]
    assert (drawn[0][0]["brand"], drawn[0][0]["handle"]) == ("", "@me")             # no Soulnity mark on main
    assert (drawn[1][0]["brand"], drawn[1][0]["handle"]) == ("SOULNITY", "@soul")
    main, soul = carousel.load(tmp_path, "main"), carousel.load(tmp_path, "soulnity")
    assert len(main["posts"]) == len(soul["posts"]) == 1                             # separate lists
    assert carousel.slide_path(tmp_path, main["posts"][0]["id"], 1, "main")
    assert not carousel.slide_path(tmp_path, main["posts"][0]["id"], 1, "soulnity")

    for space, missing in (("main", "IG_USER_ID"), ("soulnity", "IG_USER_ID_2")):   # a missing ID stops it
        bare = {k: v for k, v in env.items() if k != missing}
        assert missing in carousel.problem(bare, space)
        try:
            carousel.publish([tmp_path / "x.jpg"], "hi", bare, call=lambda *a, **k: b"{}", space=space)
        except ValueError as exc:
            assert missing in str(exc)
        else:
            raise AssertionError("posted without the account's ID")
    same = {**env, "IG_USER_ID_2": "main"}
    assert "same as" in carousel.problem(same, "main") and "same as" in carousel.problem(same, "soulnity")


def test_main_space_finds_its_own_page(tmp_path: Path) -> None:
    calls: list[str] = []

    def call(url: str, **kw: Any) -> bytes:
        calls.append(url.split("/", 4)[-1].split("?")[0])
        if "me/accounts" in url:
            return json.dumps({"data": [{"id": "soulpage", "access_token": "x", "instagram_business_account": {"id": "soul"}},
                                        {"id": "mainpage", "access_token": "m", "instagram_business_account": {"id": "main"}}]}).encode()
        return json.dumps({"id": "1", "images": [{"source": "https://cdn/x.jpg"}], "status_code": "FINISHED",
                           "permalink": "https://instagram.com/p/y"}).encode()

    f = tmp_path / "01.jpg"
    f.write_bytes(b"jpg")
    env = {"IG_USER_ID": "main", "IG_USER_ID_2": "soul", "IG_ACCESS_TOKEN": "t", "FB_PAGE_ID": "soulpage"}
    carousel.publish([f], "hi", env, call=call, space="main")
    assert "mainpage/photos" in calls and "soulpage/photos" not in calls and "main/media" in calls


def test_book_carousels_put_the_cover_on_the_first_slide(tmp_path: Path) -> None:
    drawn: list[list[dict[str, Any]]] = []

    def painter(slides: list[dict[str, Any]], out: Path, design: str = "Slide") -> None:
        drawn.append(slides)
        _painter(slides, out, design)

    wiki = "Deep Work is a book by Cal Newport. " * 30
    o = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path, pixabay_api_key=""), env={}, gateway=Gateway(),
                        fetch=lambda url: wiki)
    carousel.topics(o, "carousel", articles=lambda: [{"title": "Sleep", "url": "https://www.example.com/a"}])
    article, book = carousel.load(tmp_path)["topics"]
    carousel.make(o, book["id"], painter=painter, facts=lambda *a: {"cover": "data:image/jpeg;base64,eA==", "rating": ""})
    carousel.make(o, book["id"], painter=painter, facts=lambda *a: {"cover": "", "rating": ""})       # no cover found

    def broken(*a: Any) -> dict[str, str]:
        raise OSError("Open Library is down")

    carousel.make(o, book["id"], painter=painter, facts=broken)                                       # still made
    carousel.make(o, article["id"], painter=painter, facts=lambda *a: {"cover": "x", "rating": ""})
    assert [d[0]["cover"] for d in drawn] == ["data:image/jpeg;base64,eA==", "", "", ""]
    assert all(not s.get("cover") for d in drawn for s in d[1:])                                      # first slide only


def test_fact_check_reads_other_answer_shapes_and_says_why_it_failed() -> None:
    class Checker:
        def __init__(self, *answers: Any) -> None:
            self.answers, self.asked = list(answers), []

        def run(self, prompt: Any, **values: Any) -> Any:
            self.asked.append(values["lines"])
            return values["validate"](self.answers.pop(0))

    lines = ["one", "two", "three"]
    shapes = [
        {"checks": [{"n": 1, "ok": True}, {"n": 2, "ok": False}, {"n": 3, "ok": True}]},
        [{"n": "1", "ok": "true"}, {"n": "2", "ok": "no"}, {"n": "3:", "ok": True}],          # a bare list
        {"results": [{"line": 1, "supported": True}, {"line": 2, "pass": False}, {"line": 3, "ok": True}]},
    ]
    for answer in shapes:
        o = SimpleNamespace(gateway=Checker(answer))
        assert carousel.check(o, "source", lines) == [True, False, True]

    o = SimpleNamespace(gateway=Checker({"checks": [{"n": 1, "ok": True}]}, {"checks": [{"n": 1, "ok": True}]}))
    assert carousel.check(o, "source", lines) == [True, True, False]        # skipped lines asked again once
    assert o.gateway.asked[1] == "1: two\n2: three"

    for bad in ({"verdict": "fine"}, "all good", {"checks": []}):
        o = SimpleNamespace(gateway=Checker(bad))
        try:
            carousel.check(o, "source", lines)
        except ValueError as exc:
            assert "couldn't finish checking the facts" in str(exc) and "Nothing was made" in str(exc)
        else:
            raise AssertionError("an unreadable check passed")
