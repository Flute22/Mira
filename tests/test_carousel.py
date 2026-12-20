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
    assert carousel.post(o, post["id"], send=lambda *a: "https://instagram.com/p/x") == "Posted to Instagram."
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
    carousel.make(o, book["id"], painter=_painter)
    post = carousel.load(tmp_path)["posts"][0]
    assert post["slides"] == 5 and "1 that couldn't be checked was cut" in post["checked"]   # cover + 3 + end
    assert post["look"] == carousel.month_look()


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


def test_main_account_only_when_you_choose_it(tmp_path: Path) -> None:
    sent: list[str] = []

    def send(files: list[Path], caption: str, env: dict[str, str], account: str = carousel.ACCOUNT) -> str:
        sent.append(account)
        return "https://instagram.com/p/" + account

    wiki = "Deep Work is a book by Cal Newport. " * 30
    env = {"IG_USER_ID": "main", "IG_USER_ID_2": "soul", "IG_ACCESS_TOKEN": "t", "FB_PAGE_ID": "page"}
    o = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path, pixabay_api_key=""), env=env, gateway=Gateway(),
                        fetch=lambda url: wiki)
    carousel.topics(o, "carousel", articles=lambda: [])
    book = carousel.load(tmp_path)["topics"][0]
    real = carousel.publish
    carousel.publish = send                     # type: ignore[assignment]
    try:
        carousel.make(o, book["id"], painter=_painter)                   # Soulnity only, by default
        assert sent == ["IG_USER_ID_2"]
        carousel.make(o, book["id"], painter=_painter, also_main=True)   # both, when you choose it
        assert sent == ["IG_USER_ID_2", "IG_USER_ID_2", "IG_USER_ID"]
        first = carousel.load(tmp_path)["posts"][0]
        assert carousel.post(o, first["id"], to="main") == "Posted to your main account too."
        post = carousel.load(tmp_path)["posts"][0]
        assert (post["status"], post["main_status"]) == ("posted", "posted")
    finally:
        carousel.publish = real                 # type: ignore[assignment]
    o.env = {k: v for k, v in env.items() if k != "IG_USER_ID"}
    assert "IG_USER_ID" in carousel.main_problem(o.env)
    try:
        carousel.publish([tmp_path / "x.jpg"], "hi", o.env, call=lambda *a, **k: b"{}", account=carousel.MAIN)
    except ValueError as exc:
        assert "IG_USER_ID" in str(exc)
    else:
        raise AssertionError("posted without the main account's ID")
