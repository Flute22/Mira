"""A carousel colour theme taken from a book's own cover, for Soulnity book carousels.

    from_cover(cover)   cover: the "data:image/...;base64," picture from carousel.book_facts.
                        Returns {"paper", "ink", "soft", "accent", "dark", "font", "from"} or None.

Everything runs here, on this computer, with Pillow: no service is asked, nothing is paid for.
How it works:
  - the cover is shrunk and cut down to its 6 main colours (Pillow's median cut, so the same cover always gives
    the same theme);
  - the biggest colour becomes the slide background ("paper"). A dark cover gives a dark, moody slide; a light or
    bright cover gives a light slide in the cover's own colour;
  - the most colourful other colour becomes the accent (labels and the tint of the drawings);
  - a bright, colourful cover gets the clean sans-serif font, every other cover keeps the book serif.
Every colour is then moved, only as far as needed, until the words are easy to read (WCAG contrast): main text at
least 7:1 against the background (AAA), the accent and the small grey words at least 4.5:1 (AA).
None means "no usable cover": the caller then keeps this month's colour.
"""

from __future__ import annotations

import base64
import binascii
import colorsys
import io
import logging
from typing import Any

log = logging.getLogger("mira.book_theme")

INK_MIN, SMALL_MIN = 7.0, 4.5           # contrast against the background: main text; accent and small grey words
DARK_BELOW = 0.18                       # covers whose main colour is darker than this get a dark slide
MAX_BYTES = 8_000_000                   # a cover bigger than this is not opened
RGB = tuple[float, float, float]


def _hex(c: RGB) -> str:
    return "#" + "".join(f"{max(0, min(255, round(v))):02x}" for v in c)


def _mix(a: RGB, b: RGB, t: float) -> RGB:
    """a moved a share t (0..1) of the way to b."""
    return tuple(x + (y - x) * t for x, y in zip(a, b))  # type: ignore[return-value]


def luminance(c: RGB) -> float:
    """WCAG relative luminance of an sRGB colour (0..255 per channel)."""
    def lin(v: float) -> float:
        v = max(0.0, min(255.0, v)) / 255
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(v) for v in c)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: RGB | str, b: RGB | str) -> float:
    """WCAG contrast ratio, 1 to 21."""
    la, lb = (luminance(_rgb(x)) for x in (a, b))
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _rgb(c: RGB | str) -> RGB:
    if isinstance(c, str):
        h = c.lstrip("#")
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    return c


def _sat(c: RGB) -> float:
    return colorsys.rgb_to_hls(*(v / 255 for v in c))[2]


def _hue_gap(a: RGB, b: RGB) -> float:
    ha = colorsys.rgb_to_hls(*(v / 255 for v in a))[0]
    hb = colorsys.rgb_to_hls(*(v / 255 for v in b))[0]
    d = abs(ha - hb)
    return min(d, 1 - d)


def _distance(a: RGB, b: RGB) -> float:
    return sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5


def _round(c: RGB) -> RGB:
    """The colour as it will be written (whole numbers 0..255), so every check is made on what is drawn."""
    return tuple(float(max(0, min(255, round(v)))) for v in c)  # type: ignore[return-value]


def _until(start: RGB, toward: RGB, ok: Any) -> RGB:
    """`start` moved toward `toward` in small steps until ok(colour) holds (it holds at `toward` itself)."""
    for step in range(51):
        c = _round(_mix(start, toward, step / 50))
        if ok(c):
            return c
    return _round(toward)


def palette(raw: bytes, colours: int = 6) -> list[tuple[float, RGB]]:
    """The cover's main colours, biggest share first: [(share 0..1, (r, g, b))]."""
    from PIL import Image
    with Image.open(io.BytesIO(raw)) as img:
        img = img.convert("RGB")
        img.thumbnail((96, 96))
        q = img.quantize(colors=colours, method=Image.Quantize.MEDIANCUT)
        pal = q.getpalette() or []
        counts = q.getcolors() or []
    total = sum(n for n, _ in counts) or 1
    out = [(n / total, (float(pal[i * 3]), float(pal[i * 3 + 1]), float(pal[i * 3 + 2]))) for n, i in counts]
    return sorted(out, key=lambda x: -x[0])


def _decode(cover: str) -> bytes:
    if not isinstance(cover, str) or not cover.startswith("data:image/") or ";base64," not in cover:
        return b""
    data = cover.split(";base64,", 1)[1]
    if len(data) > MAX_BYTES * 4 // 3 + 4:
        return b""
    try:
        return base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return b""


def theme(colours: list[tuple[float, RGB]]) -> dict[str, Any]:
    """The theme from a cover's main colours (see palette)."""
    main = colours[0][1]
    dark = luminance(main) < DARK_BELOW
    white, black = (250.0, 248.0, 244.0), (12.0, 12.0, 14.0)
    if dark:                                  # deep, moody slide in the cover's own dark colour, light words
        ink = _round(_mix(white, main, 0.06))
        paper = _until(main, black, lambda c: contrast(c, ink) >= INK_MIN)
    else:                                     # light slide in the cover's own colour, dark words
        ink = _round(_mix(black, main, 0.12))
        paper = _until(main, white, lambda c: contrast(c, ink) >= INK_MIN)
    # the accent: the most colourful other colour that is really there and stands apart from the background
    others = [c for share, c in colours[1:] if share >= 0.02 and _distance(c, paper) > 60]
    vivid = sorted(others, key=lambda c: -(_sat(c) + 0.5 * _hue_gap(c, paper)))
    start = vivid[0] if vivid and _sat(vivid[0]) >= 0.25 else (main if _distance(main, paper) > 60 else
                                                               (vivid[0] if vivid else ink))
    accent = _until(start, ink, lambda c: contrast(c, paper) >= SMALL_MIN)
    # the small grey words (brand, handle, credits): as soft as they can be while still easy to read
    soft = ink
    for step in range(30, -1, -1):
        c = _round(_mix(ink, paper, step / 50))
        if contrast(c, paper) >= SMALL_MIN:
            soft = c
            break
    colourful = sum(share * _sat(c) for share, c in colours) >= 0.45
    return {"paper": _hex(paper), "ink": _hex(ink), "soft": _hex(soft), "accent": _hex(accent), "dark": dark,
            "font": "sans" if colourful and not dark else "serif", "from": "cover"}


def from_cover(cover: str) -> dict[str, Any] | None:
    """The theme for this cover, or None when there is no cover or it can't be read (keep the month's colour)."""
    raw = _decode(cover)
    if not raw or len(raw) > MAX_BYTES:
        return None
    try:
        colours = palette(raw)
    except Exception as exc:  # noqa: BLE001 - a cover that can't be read just means: keep the month's colour
        log.warning("The cover's colours couldn't be read (%s); the month's colour is used.", type(exc).__name__)
        return None
    if not colours:
        return None
    return theme(colours)
