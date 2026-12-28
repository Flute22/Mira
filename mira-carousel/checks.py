"""Checks on what the AI wrote, before anything is drawn. Problems are plain sentences you can send back to it."""
import json, re
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ART = ROOT / "illustrations"
NAME = re.compile(r"[a-z][a-z0-9-]{1,30}")
FIELDS = {  # layout: text fields and their word limits
    "hook": {"title": 9, "note": 8}, "text": {"title": 9, "body": 26}, "bars": {"title": 9, "lead": 5, "note": 8},
    "loop": {"title": 9, "center": 5}, "steps": {"title": 9}, "picture": {"title": 9, "body": 26}, "note": {"title": 6}}
NEEDS_ART = {"hook", "bars", "picture"}
SHAPES = {"path": {"d"}, "circle": {"cx", "cy", "r"}, "ellipse": {"cx", "cy", "rx", "ry"},
          "rect": {"x", "y", "width", "height", "rx"}, "line": {"x1", "y1", "x2", "y2"}}
STYLE = {"fill": {"none", "currentColor", "var(--card)", "var(--accent)", "var(--bg)", "#141414"},
         "stroke": {"none", "currentColor", "var(--accent)", "#141414"}}
SVG = ('<svg viewBox="0 0 620 430" xmlns="http://www.w3.org/2000/svg"><filter id="w"><feTurbulence type="fractalNoise" '
       'baseFrequency=".018" numOctaves="2" seed="4"/><feDisplacementMap in="SourceGraphic" scale="7"/></filter>'
       '<g fill="none" stroke="currentColor" stroke-width="5" stroke-linecap="round" stroke-linejoin="round" '
       'filter="url(#w)">%s</g></svg>\n')


def clean_drawing(shapes):
    """Rebuild a drawing from allowed shapes only, so no script, link or outside file can get in."""
    if not isinstance(shapes, str) or len(shapes) > 12000 or "<!" in shapes or "<?" in shapes:
        raise ValueError("shapes must be plain SVG shapes under 12000 characters")
    try:
        root = ET.fromstring(f"<g>{shapes}</g>")
    except ET.ParseError as err:
        raise ValueError(f"the SVG is broken ({err})") from None
    out = []
    for el in root:
        if el.tag not in SHAPES or len(el):
            raise ValueError(f"<{el.tag}> is not allowed; use only {', '.join(SHAPES)}")
        attrs = []
        for k, v in el.attrib.items():
            ok = (v in STYLE[k] if k in STYLE else
                  re.fullmatch(r"[MLHVCSQTAZmlhvcsqtaz0-9eE\s,.+-]+", v) if k == "d" and k in SHAPES[el.tag] else
                  re.fullmatch(r"-?\d+(\.\d+)?", v) if k in SHAPES[el.tag] or k == "stroke-width" else False)
            if not ok:
                raise ValueError(f'{k}="{v[:40]}" is not allowed on <{el.tag}>')
            attrs.append(f'{k}="{v}"')
        out.append(f"<{el.tag} {' '.join(attrs)}/>")
    if not 3 <= len(out) <= 60:
        raise ValueError("use 3 to 60 shapes")
    return SVG % "".join(out)


def words(text):
    return len(re.sub(r"==|\(\(|\)\)|\*", "", text).split())


def problems(data):
    """Everything wrong with the words and the structure. An empty list means good to draw."""
    bad = [f"'{k}' is missing" for k in ("theme", "name", "topic", "slides") if not data.get(k)]
    if bad:
        return bad
    if data["theme"] not in json.loads((ROOT / "themes.json").read_text(encoding="utf-8")):
        bad.append(f"unknown theme '{data['theme']}'")
    slides = data["slides"]
    if not isinstance(slides, list) or not all(isinstance(s, dict) for s in slides):
        return bad + ["'slides' must be a list of objects"]
    if not 6 <= len(slides) <= 8:
        bad.append(f"use 6 to 8 slides, not {len(slides)}")

    def text(n, what, value, limit):
        if not isinstance(value, str) or not value.strip():
            bad.append(f"slide {n}: {what} is missing")
        elif words(value) > limit:
            bad.append(f"slide {n}: {what} has {words(value)} words, the limit is {limit}")

    for n, s in enumerate(slides, 1):
        kind = s.get("layout")
        if kind not in FIELDS:
            bad.append(f"slide {n}: unknown layout '{kind}'")
            continue
        for field, limit in FIELDS[kind].items():
            text(n, field, s.get(field), limit)
        if kind in NEEDS_ART and not isinstance(s.get("art"), str):
            bad.append(f"slide {n}: art is missing")
        for extra in ("unit", "last"):
            if extra in s and not (isinstance(s[extra], str) and 0 < len(s[extra]) <= 5):
                bad.append(f"slide {n}: {extra} must be 1 to 5 characters")
        key, low, high, limit = {"text": ("typed", 2, 4, 1), "loop": ("steps", 4, 4, 6), "note": ("items", 3, 4, 8),
                                 "steps": ("steps", 3, 4, 10), "bars": ("bars", 2, 4, 1)}.get(kind, (None,) * 4)
        if not key:
            continue
        rows = s.get(key)
        if not isinstance(rows, list) or not low <= len(rows) <= high:
            bad.append(f"slide {n}: {key} needs {low if low == high else f'{low} to {high}'} entries")
            continue
        if kind in ("steps", "bars"):
            if not all(isinstance(r, list) and len(r) == 2 for r in rows):
                bad.append(f"slide {n}: each entry in {key} must be a pair")
                continue
            for r in rows:
                text(n, f"a {key} label", r[0], 2 if kind == "steps" else 1)
            if kind == "steps":
                for r in rows:
                    text(n, "a steps line", r[1], limit)
            else:
                nums = [r[1] for r in rows]
                if not all(type(x) in (int, float) and 0 <= x <= 100 for x in nums) or nums[0] <= 0 or nums != sorted(nums, reverse=True):
                    bad.append(f"slide {n}: bars need numbers from 0 to 100, biggest first")
        else:
            for r in rows:
                text(n, f"one of the {key}", r, limit)
    return bad
