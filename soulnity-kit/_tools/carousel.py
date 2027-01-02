"""Carousel or single post JSON -> 1080x1350 JPG slides.

    python _tools/carousel.py day/book-carousel.json day/book-carousel [--theme cream|sage|night]

Ends with code 1 and the reasons if something is wrong or does not fit.
"""
import argparse, json, sys
from pathlib import Path
import cv2
import numpy as np
from check import check
from paint import Art, S, font, hexc, spline
from scene import THEMES, draw
from status import theme_today
from voice import settings

M = 92  # side margin


def wrap(text, kind, size, width):
    f, lines, cur = font(kind, size), [], ""
    for w in text.split():
        if cur and f.getlength(f"{cur} {w}") > width:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    lines.append(cur)
    # no single short word alone on the last line
    if len(lines) > 1 and len(lines[-1].split()) == 1 and len(lines[-2].split()) > 2:
        *rest, last = lines[-2].split()
        lines[-2], lines[-1] = " ".join(rest), f"{last} {lines[-1]}"
    return lines


class Page:
    def __init__(p, theme, seed):
        p.t = THEMES[theme]
        p.A, p.words, p.fits = Art(seed, p.t["card"] or p.t["paper"]), [], True
        p.bg = Art(seed + 50, p.t["paper"]) if p.t["card"] else None

    def text(p, text, kind, size, y, gap=1.2, col="ink", center=False, width=1080 - 2 * M, x=M):
        for ln in wrap(text, kind, size, width):
            p.words.append((ln, 540 if center else x, y, size, kind, p.t[col], "ma" if center else "la"))
            y += size * gap
        return y

    def art(p, scene, top, bottom):
        """The picture area of a scene is y 230 to 1200; fit it between top and bottom."""
        k = min(1., (bottom - top) / 970)
        if k < .4:
            p.fits = False
            return
        p.box = (540 - 510 * k, top, 540 + 510 * k, bottom)
        with p.A.at(540, (top + bottom) / 2 + 485 * k, k, ax=540, ay=1200):
            draw(p.A, scene)

    def done(p):
        p.A.flush(THEMES["cream"]["ink"] if p.bg else p.t["ink"])
        out = p.A
        if p.bg:  # dark page: the painting sits on it like a torn paper card
            out = p.bg
            if hasattr(p, "box"):
                x0, y0, x1, y1 = p.box
                x0, x1 = max(56, x0 - 24), min(1024, x1 + 24)
                r = np.random.default_rng(3)
                edge = [(x, y0 + r.normal(0, 3)) for x in np.arange(x0, x1, 14)] + [(x1 + r.normal(0, 3), y) for y in np.arange(y0, y1, 14)]
                edge += [(x, y1 + r.normal(0, 3)) for x in np.arange(x1, x0, -14)] + [(x0 + r.normal(0, 3), y) for y in np.arange(y1, y0, -14)]
                m = out._mask(np.array(edge, np.float32)).astype(np.float32)[..., None] / 255
                out.a = out.a * (1 - m) + p.A.a * m
        for w in p.words:
            out.write(*w)
        return out.image()


def two_lines(text, kind, size, width, least=50):
    """The biggest size at which a first-page title stays within two lines."""
    while size > least and len(wrap(text, kind, size, width)) > 2:
        size -= 2
    return size


def slide(q, n, total, topic, theme, seed):
    """One slide as a picture, and True if everything fits. Long words get a smaller letter before they fail."""
    for z in (1, .92, .84, .76):
        im, fits = draw_slide(q, n, total, topic, theme, seed, z)
        if fits:
            break
    return im, fits


def draw_slide(q, n, total, topic, theme, seed, z=1):
    p, k, last = Page(theme, seed), q["layout"], 1236
    if total > 1:
        p.words.append((topic, M, 62, 26, "body", p.t["muted"], "la"))
        p.words.append((f"{n}/{total}", 1080 - M, 62, 26, "body", p.t["muted"], "ra"))
    p.words.append((settings()["handle"], 540, 1282, 26, "body", p.t["muted"], "ma"))
    if k in ("cover", "end"):
        size = two_lines(q["title"], "title", 88 if k == "cover" else 78 * z, 1080 - 2 * M) if k == "cover" else 78 * z
        rows = len(wrap(q["title"], "title", size, 1080 - 2 * M))
        y = p.text(q["title"], "title", size, 128, 1.16, center=True)
        if k == "end" or rows == 1:         # the first page never has more than two lines of words
            sub = 54 * z
            while k == "cover" and sub > 34 and len(wrap(q["sub"], "hand", sub, 1080 - 2 * M)) > 1:
                sub -= 2
            y = p.text(q["sub"], "hand", sub, y + 16, 1.1, "accent", True)
        p.art(q["art"], y + 24, last)
    elif k == "idea":
        t, b = wrap(q["title"], "title", 58 * z, 1080 - 2 * M), wrap(q["body"], "body", 38 * z, 1080 - 2 * M)
        y = last - len(b) * 55 * z - len(t) * 68 * z - 14
        p.art(q["art"], 122, y - 34)
        y = p.text(q["title"], "title", 58 * z, y, 68 / 58)
        p.text(q["body"], "body", 38 * z, y + 14, 55 / 38)
    else:
        blocks = {"text": [("title", "title", 70, 1.16, "ink", 34), ("body", "body", 44, 1.5, "ink", 0)],
                  "quote": [("quote", "hand", 84, 1.12, "ink", 40), ("source", "body", 34, 1.3, "muted", 0)],
                  "list": [("title", "title", 66, 1.16, "ink", 44)]}[k]
        blocks = [(f, kd, s * z, g, c, sp) for f, kd, s, g, c, sp in blocks]
        h = sum(len(wrap(q[f], kd, s, 1080 - 2 * M)) * s * g + sp for f, kd, s, g, _, sp in blocks)
        rows = [wrap(r, "body", 42, 780) for r in q.get("items", [])]
        h += sum(len(r) * 56 + 40 for r in rows)
        y = (1350 - h) / 2
        p.fits = h < 1030
        with_line = y - 46
        p.A.line([(M, with_line), (M + 90, with_line - 3), (M + 170, with_line)], 7) if not p.bg else p.bg.line([(M, with_line), (M + 170, with_line)], 7)
        (p.bg or p.A).flush(p.t["accent"])
        for f, kd, s, g, c, sp in blocks:
            y = p.text(q[f], kd, s, y, g, c) + sp
        for i, r in enumerate(q.get("items", []), 1):
            p.words.append((str(i), M, y - 16, 66, "hand", p.t["accent"], "la"))
            y = p.text(r, "body", 42, y, 56 / 42, width=780, x=M + 72) + 40
    return p.done(), p.fits


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("out")
    ap.add_argument("--theme", choices=list(THEMES))
    a = ap.parse_args()
    data = json.loads(Path(a.file).read_text(encoding="utf-8"))
    bad = check(data)
    if data.get("type") == "reel":
        bad.append("this is a reel, use reel.py")
    if bad:
        sys.exit("\n".join(bad))
    theme, out = a.theme or theme_today(), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    slides = [{**data, "layout": "cover"}] if data["type"] == "post" else data["slides"]
    for old in out.glob("[0-9][0-9].jpg"):
        if int(old.stem) > len(slides):
            old.unlink()
    for n, q in enumerate(slides, 1):
        im, fits = slide(q, n, len(slides), data["topic"], theme, q.get("art", {}).get("seed", n * 7))
        im.save(out / f"{n:02d}.jpg", quality=94, subsampling=0)
        if not fits:
            bad.append(f"slide {n}: the words take too much space, make them shorter")
    if bad:
        sys.exit("\n".join(bad))
    print(f"{len(slides)} slides, theme {theme} -> {out}")


if __name__ == "__main__":
    main()
