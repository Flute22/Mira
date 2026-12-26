"""Soulnity book carousels take their colours and feel from the book's own cover (mira/book_theme.py)."""

from __future__ import annotations

import base64
import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mira import book_theme as bt, carousel, cloud
from test_carousel import Gateway
from test_carousel_media import fake_media, post_of


def cover(bg: tuple[int, int, int], band: tuple[int, int, int]) -> str:
    """A made-up book cover: one background colour with a band of a second colour, as a data address."""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (300, 450), bg)
    ImageDraw.Draw(img).rectangle((40, 150, 260, 260), fill=band)
    raw = io.BytesIO()
    img.save(raw, "JPEG", quality=92)
    return "data:image/jpeg;base64," + base64.b64encode(raw.getvalue()).decode()


COVERS = {
    "navy and gold": ((20, 30, 70), (220, 170, 60)),
    "cream and orange": ((245, 242, 235), (230, 110, 30)),
    "red and white": ((200, 30, 40), (250, 250, 250)),
    "plain grey": ((128, 128, 128), (40, 40, 40)),
    "bright yellow and blue": ((250, 215, 30), (30, 80, 200)),
    "mid blue": ((70, 120, 190), (240, 240, 240)),
    "all black": ((5, 5, 5), (5, 5, 5)),
}


@pytest.mark.parametrize("name", COVERS)
def test_every_theme_is_easy_to_read(name: str) -> None:
    t = bt.from_cover(cover(*COVERS[name]))
    assert t and t["from"] == "cover" and t["font"] in ("serif", "sans")
    assert bt.contrast(t["ink"], t["paper"]) >= 7.0                 # main words: WCAG AAA
    assert bt.contrast(t["accent"], t["paper"]) >= 4.5              # labels: WCAG AA
    assert bt.contrast(t["soft"], t["paper"]) >= 4.5                # brand, handle, credits: WCAG AA
    assert all(len(t[k]) == 7 and t[k].startswith("#") for k in ("paper", "ink", "soft", "accent"))


def test_the_theme_follows_the_cover() -> None:
    navy = bt.from_cover(cover(*COVERS["navy and gold"]))
    cream = bt.from_cover(cover(*COVERS["cream and orange"]))
    bright = bt.from_cover(cover(*COVERS["bright yellow and blue"]))
    assert navy["dark"] and not cream["dark"] and not bright["dark"]
    paper = bt._rgb(navy["paper"])
    assert paper[2] > paper[0] and paper[2] > paper[1]               # still navy blue, not plain black
    gold = bt._rgb(navy["accent"])
    assert gold[0] > gold[2] and gold[1] > gold[2]                   # the gold band is the accent
    orange = bt._rgb(cream["accent"])
    assert orange[0] > orange[1] > orange[2]                         # the orange band is the accent
    yellow = bt._rgb(bright["paper"])
    assert yellow[0] > yellow[2] + 60 and yellow[1] > yellow[2] + 60  # a yellow slide for a yellow cover
    assert navy["font"] == "serif" and bright["font"] == "sans"      # moody book serif, bright cover clean sans


def test_the_same_cover_always_gives_the_same_theme() -> None:
    c = cover(*COVERS["red and white"])
    assert bt.from_cover(c) == bt.from_cover(c)


@pytest.mark.parametrize("bad", ["", "data:cover", "data:image/jpeg;base64,eA==", "data:image/jpeg;base64,!!!",
                                 "https://example.com/cover.jpg", None])
def test_no_usable_cover_means_no_theme(bad: Any) -> None:
    assert bt.from_cover(bad) is None


def test_pages_carry_the_theme_only_when_given() -> None:
    spec = {"title": "T", "subtitle": "S", "slides": [{"heading": "h", "text": "t"}] * 3, "takeaway": "Do it"}
    theme = bt.from_cover(cover(*COVERS["navy and gold"]))
    with_theme = carousel.pages(spec, "A book", "@me", "sage", theme=theme)
    assert all(p["theme"] == theme and p["look"] == "sage" for p in with_theme)     # the month's look stays as backup
    assert all("theme" not in p for p in carousel.pages(spec, "A book", "@me", "sage"))


def _painter(seen: list[list[dict[str, Any]]]) -> Any:
    def paint(slides: list[dict[str, Any]], out: Path, design: str = "Slide") -> None:
        seen.append(slides)
        out.mkdir(parents=True, exist_ok=True)
        for i, _ in enumerate(slides, 1):
            (out / f"{i:02d}.jpg").write_bytes(b"jpg")
    return paint


def test_soulnity_book_carousels_use_their_cover_and_main_stays_as_it_was(tmp_path: Path) -> None:
    seen: list[list[dict[str, Any]]] = []
    wiki = "Deep Work is a book by Cal Newport. " * 30
    real = cover(*COVERS["navy and gold"])
    facts = lambda *a: {"cover": real, "rating": ""}                # noqa: E731
    for space in ("soulnity", "main"):
        o = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path / space, pixabay_api_key=""), env={},
                            gateway=Gateway(), fetch=lambda url: wiki)
        carousel.topics(o, "carousel", articles=lambda: [{"title": "Sleep", "url": "https://www.example.com/a"}],
                        space=space)
        article, book = carousel.load(tmp_path / space, space)["topics"]
        carousel.make(o, book["id"], painter=_painter(seen), facts=facts, space=space)
        carousel.make(o, article["id"], painter=_painter(seen), facts=facts, space=space)
        carousel.make(o, book["id"], painter=_painter(seen), facts=lambda *a: {"cover": "", "rating": ""}, space=space)
        carousel.make(o, book["id"], painter=_painter(seen), facts=facts, what_to_make="review", space=space)
    soul_book, soul_article, soul_nocover, soul_review, main_book, main_article, main_nocover, main_review = seen
    assert soul_book[0]["cover"] == real and all(p["theme"]["dark"] for p in soul_book)
    assert soul_book[0]["brand"] == "SOULNITY"
    for slides in (soul_article, soul_nocover, main_book, main_article, main_nocover):
        assert all("theme" not in p for p in slides) and slides[0]["look"] in carousel.LOOKS
    assert "theme" not in soul_review[0] and "theme" not in main_review[0]          # reviews keep their own design
    assert [p["look"] for p in carousel.load(tmp_path / "soulnity")["posts"]] == [
        "cover", soul_article[0]["look"], soul_nocover[0]["look"], soul_book[0]["look"]]


def test_the_cloud_soulnity_book_uses_its_cover_and_the_main_post_does_not(tmp_path: Path) -> None:
    from PIL import Image
    seen: list[list[dict[str, Any]]] = []

    def painter(slides: list[dict[str, Any]], out: Path) -> None:
        seen.append(slides)
        for i in range(1, len(slides) + 1):
            Image.new("RGB", (108, 135), "white").save(out / f"{i:02d}.jpg")

    o = SimpleNamespace(env={"MAIN_HANDLE": "@me", "SOULNITY_HANDLE": "@_soulnity"},
                        settings=SimpleNamespace(data_dir=tmp_path, pixabay_api_key="", profile={}))
    real = cover(*COVERS["cream and orange"])
    book = {**post_of(), "kind": "book", "book": "B", "by": "A"}
    cloud.draw(o, "soulnity", book, tmp_path / "soul", painter, lambda *a: {"cover": real}, media=fake_media,
               clipper=lambda *a: [])
    main = {**post_of(), "kind": "book", "book": "B", "by": "A"}
    cloud.draw(o, "main", main, tmp_path / "main", painter, lambda *a: {"cover": real}, media=fake_media,
               clipper=lambda *a: [])
    bare = {**post_of(), "kind": "book", "book": "B", "by": "A", "theme": {"paper": "#000000"}}
    cloud.draw(o, "soulnity", bare, tmp_path / "bare", painter, lambda *a: {"cover": ""}, media=fake_media,
               clipper=lambda *a: [])
    soul, mine, plain = seen
    assert book["theme"]["from"] == "cover" and all(p["theme"] == book["theme"] for p in soul)
    assert soul[0]["cover"] == real and soul[0]["brand"] == "SOULNITY"
    assert [p["media"] for p in soul[1:-1]] == ["photo", "photo", "", ""]          # the real photos stay
    assert "theme" not in main and all("theme" not in p for p in mine)
    assert "theme" not in bare and all("theme" not in p and p["look"] == "classic" for p in plain)   # month's colour
