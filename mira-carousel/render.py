"""Turn carousel.json into 1080x1350 PNG slides.

    pip install jinja2 playwright && playwright install chromium
    python render.py [carousel.json] [--theme paper|night] [--out slides]

Exit code 1 means the words need fixing; the reasons are printed, one per line, to send back to the AI.
A bad new drawing never stops a post: that slide is made without a drawing.
"""
import argparse, json, re, sys
from pathlib import Path
from jinja2 import Environment, FileSystemLoader, StrictUndefined
from markupsafe import Markup, escape
from playwright.sync_api import sync_playwright
from checks import ART, NAME, clean_drawing, problems

ROOT = Path(__file__).resolve().parent
RING = ('<span class="ring">\\1<svg viewBox="0 0 200 80" preserveAspectRatio="none" fill="none" stroke="var(--accent)" '
        'stroke-width="6" stroke-linecap="round"><path vector-effect="non-scaling-stroke" '
        'd="M150 8C90 -3 8 6 5 40C3 76 80 79 130 74C188 68 204 44 190 24C176 6 120 3 72 10"/></svg></span>')


def rich(text):
    """==highlight==, ((circle)) and *elegant*; everything else is escaped."""
    t = str(escape(text))
    t = re.sub(r"==(.+?)==", r"<mark>\1</mark>", t)
    t = re.sub(r"\(\((.+?)\)\)", RING, t)
    return Markup(re.sub(r"\*(.+?)\*", r"<em>\1</em>", t))


def art(name):
    path = ART / f"{name}.svg"
    if not NAME.fullmatch(name) or not path.is_file():
        print(f"note: no drawing called {name!r}, slide made without it")
        return ""
    return Markup(path.read_text(encoding="utf-8"))


def add_drawings(page, new):
    """Check each new drawing, then save it to the set with its line in index.json."""
    index_file = ART / "index.json"
    index = json.loads(index_file.read_text(encoding="utf-8"))
    for name, item in new.items():
        try:
            if not NAME.fullmatch(name) or name in index:
                raise ValueError("the name is taken or not simple-lowercase")
            svg, use = clean_drawing(item["shapes"]), str(item["use"]).strip()[:80]
            page.set_content(svg)
            x, y, w, h = page.evaluate("(() => { const b = document.querySelector('g').getBBox(); return [b.x, b.y, b.width, b.height] })()")
            if x < 0 or y < 0 or x + w > 620 or y + h > 430:
                raise ValueError("it goes outside the 620 x 430 canvas")
            if w < 180 or h < 180:
                raise ValueError("it is too small")
        except (ValueError, KeyError, TypeError) as err:
            print(f"note: new drawing {name!r} skipped: {err}")
            continue
        (ART / f"{name}.svg").write_text(svg, encoding="utf-8")
        index[name] = use
        print(f"new drawing saved: {name}")
    index_file.write_text(json.dumps(dict(sorted(index.items())), indent=2) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file", nargs="?", default=str(ROOT / "carousel.json"))
    ap.add_argument("--theme")
    ap.add_argument("--out", default=str(ROOT / "slides"))
    a = ap.parse_args()
    data = json.loads(Path(a.file).read_text(encoding="utf-8"))
    found = problems(data)
    if found:
        sys.exit("\n".join(found))
    theme = json.loads((ROOT / "themes.json").read_text(encoding="utf-8"))[a.theme or data["theme"]]
    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True, undefined=StrictUndefined)
    env.filters.update(rich=rich, art=art)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    tmp, bad = out / "_slide.html", []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1080, "height": 1350})
        try:
            if isinstance(data.get("new_art"), dict) and data["new_art"]:
                add_drawings(page, data["new_art"])
            for n, s in enumerate(data["slides"], 1):
                tmp.write_text(env.get_template(s["layout"] + ".html").render(
                    s=s, n=n, total=len(data["slides"]), theme=theme, name=data["name"], topic=data["topic"],
                    fonts=(ROOT / "fonts").as_uri()), encoding="utf-8")
                page.goto(tmp.resolve().as_uri())
                page.evaluate("document.fonts.ready")
                if n == 1:      # the first page has two lines of words at most: a long title gets smaller letters
                    page.evaluate("""() => { const h = document.querySelector('h1'); let s = 118;
                        const lines = () => Math.round(h.getBoundingClientRect().height / parseFloat(getComputedStyle(h).lineHeight));
                        while (s > 56 && lines() > 2) h.style.fontSize = (s -= 4) + 'px' }""")
                # text that leaves the 100px margins, or content taller than the slide
                if page.evaluate("""() => { const m = document.querySelector('main');
                    return m.scrollHeight > m.clientHeight + 2 || [...m.querySelectorAll('h1,p,li,span,div')]
                      .some(e => e.getBoundingClientRect().right > 1000) }"""):
                    bad.append(n)
                page.screenshot(path=str(out / f"{n:02d}.png"))
        finally:
            browser.close()
            tmp.unlink(missing_ok=True)
    print(f"{len(data['slides'])} slides -> {out}")
    if bad:
        sys.exit("\n".join(f"slide {n}: the text does not fit, make it shorter" for n in bad))


if __name__ == "__main__":
    main()
