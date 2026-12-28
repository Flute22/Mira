"""Turn a picture written as JSON into a painting.

    python _tools/scene.py picture.json out.png [--theme cream|sage]
    python _tools/scene.py --list           names, sizes and meanings of everything you can draw

A picture is {"seed": 3, "items": [{"prop": "sun", "x": 700, "y": 560, "size": 1.0, "flip": false, "color": "d98f63"}]}.
The page is 1080 wide and 1350 high. x, y is where the BOTTOM MIDDLE of the thing stands. Items are drawn from back to front.
"""
import argparse, json, re, sys
from pathlib import Path
from paint import Art
from props import PROPS

THEMES = json.loads((Path(__file__).resolve().parent / "themes.json").read_text(encoding="utf-8"))
AREA = (30, 230, 1050, 1200)  # keep pictures inside this; words go above and below


def size_of(name):
    w, h = re.match(r"\s*(\d+)x(\d+)", PROPS[name].__doc__).groups()
    return int(w), int(h)


def problems(scene, where="picture"):
    """Everything wrong with a picture, as sentences for the writer. Empty means good."""
    items = scene.get("items") if isinstance(scene, dict) else None
    if not isinstance(items, list) or not 2 <= len(items) <= 14:
        return [f"{where}: 'items' needs 2 to 14 things"]
    bad = []
    for i, it in enumerate(items, 1):
        name = it.get("prop") if isinstance(it, dict) else None
        if name not in PROPS:
            bad.append(f"{where}: thing {i} '{name}' is not in the list")
            continue
        x, y, k = it.get("x"), it.get("y"), it.get("size", 1)
        if not all(type(v) in (int, float) for v in (x, y, k)) or not .2 <= k <= 3:
            bad.append(f"{where}: {name} needs numbers for x and y, and a size from 0.2 to 3")
            continue
        if "color" in it and not re.fullmatch(r"[0-9a-fA-F]{6}", str(it["color"])):
            bad.append(f"{where}: {name} color must be 6 hex digits, like d98f63")
        w, h = size_of(name)
        if x - w * k / 2 < AREA[0] - 25 or x + w * k / 2 > AREA[2] + 25 or y - h * k < AREA[1] - 25 or y > AREA[3] + 25:
            bad.append(f"{where}: {name} goes outside the page (keep x from {AREA[0]} to {AREA[2]}, y from {AREA[1]} to {AREA[3]})")
    return bad


def draw(A, scene):
    """Draw the items on an Art page. The caller may have moved or scaled the page with A.at(...)."""
    for it in scene["items"]:
        with A.at(it["x"], it["y"], it.get("size", 1), it.get("flip", False)):
            PROPS[it["prop"]](A, it.get("color"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file", nargs="?")
    ap.add_argument("out", nargs="?")
    ap.add_argument("--theme", default="cream", choices=["cream", "sage"])
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()
    if a.list:
        for n, f in PROPS.items():
            print(f"- {n} {f.__doc__.strip()}")
        return
    scene = json.loads(Path(a.file).read_text(encoding="utf-8"))
    bad = problems(scene)
    if bad:
        sys.exit("\n".join(bad))
    A = Art(scene.get("seed", 1), THEMES[a.theme]["paper"])
    draw(A, scene)
    A.flush()
    A.image().save(a.out)
    print("saved", a.out)


if __name__ == "__main__":
    main()
