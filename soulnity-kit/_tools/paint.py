"""Ink and watercolour on paper. Everything is drawn by this code; no outside picture is ever used."""
import contextlib
from pathlib import Path
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONTS = Path(__file__).resolve().parent / "fonts"
S = 2  # drawn at twice the size, then made smaller, so the lines are clean


def hexc(h):
    return np.array([int(h[i:i + 2], 16) for i in (0, 2, 4)], np.float32) / 255


def font(kind, size):
    return ImageFont.truetype(str(FONTS / f"{kind}.ttf"), int(size))


def spline(p, n=14, closed=False):
    p = np.array(p, np.float32)
    if len(p) < 3 and not closed:
        return p[0] + (p[-1] - p[0]) * np.linspace(0, 1, 24)[:, None]
    q = np.vstack([p[-1], p, p[0], p[1]]) if closed else np.vstack([2 * p[0] - p[1], p, 2 * p[-1] - p[-2]])
    t, out = np.linspace(0, 1, n, endpoint=False)[:, None], []
    for i in range(1, len(q) - 2):
        a, b, c, d = q[i - 1:i + 3]
        out.append(.5 * (2 * b + (c - a) * t + (2 * a - 5 * b + 4 * c - d) * t ** 2 + (3 * b - a - 3 * c + d) * t ** 3))
    r = np.vstack(out)
    return r if closed else np.vstack([r, p[-1]])


def poly(p):
    p = np.array(p, np.float32)
    return np.vstack([a + (b - a) * np.linspace(0, 1, 12, endpoint=False)[:, None] for a, b in zip(p, np.roll(p, -1, 0))])


def ell(cx, cy, rx, ry, n=20, rot=0.):
    t = np.linspace(0, 2 * np.pi, n, endpoint=False)
    x, y, c, s = rx * np.cos(t), ry * np.sin(t), np.cos(rot), np.sin(rot)
    return np.c_[cx + x * c - y * s, cy + x * s + y * c]


class Art:
    def __init__(s, seed=1, paper="f7f0e3", w=1080, h=1350):
        s.w, s.h, s.W, s.H = w, h, w * S, h * S
        s.r = np.random.default_rng(seed)
        fine = s.nz(5) * .55 + s.nz(11) * .7 + s.nz(3) * .3
        rel = cv2.Sobel(fine, cv2.CV_32F, 1, 0, ksize=3) + cv2.Sobel(fine, cv2.CV_32F, 0, 1, ksize=3)
        s.hgt = fine
        s.a = np.ones((s.H, s.W, 3), np.float32) * hexc(paper) * (1 + np.clip(rel * .0085, -.045, .045) + s.nz(300) * .006)[..., None]
        s.paper = s.a.copy()
        s.big = [np.hstack([q, q[:, ::-1]]) for q in (s.nz(170), s.nz(70), s.nz(26))]
        s.ink = np.zeros((s.H, s.W), np.uint8)
        s.wx, s.wy = (s.nz(60) * 5 + s.nz(17) * 2.2 + s.nz(6) * .8 for _ in range(2))
        s.yy, s.xx = np.mgrid[0:s.H, 0:s.W].astype(np.float32)
        s.T = [(1., 1., 0., 0.)]  # x scale, y scale, x move, y move

    # ---- where to draw
    @contextlib.contextmanager
    def at(s, x, y, k=1., flip=False, ax=0., ay=0.):
        """Inside this block, the point (ax, ay) sits at (x, y) of the outer space, drawn k times the size."""
        a, b, c, d = s.T[-1]
        kx = -k if flip else k
        s.T.append((a * kx, b * k, a * (x - ax * kx) + c, b * (y - ay * k) + d))
        try:
            yield s
        finally:
            s.T.pop()

    def P(s, pts):
        a, b, c, d = s.T[-1]
        return np.array(pts, np.float32).reshape(-1, 2) * [a, b] + [c, d]

    @property
    def k(s):
        return s.T[-1][1]

    def nz(s, sc):
        g = s.r.standard_normal((s.H // sc + 3, s.W // sc + 3)).astype(np.float32)
        return cv2.resize(g, (s.W, s.H), interpolation=cv2.INTER_CUBIC)

    def _mask(s, page_pts):
        m = np.zeros((s.H, s.W), np.uint8)
        cv2.fillPoly(m, [(page_pts * S).round().astype(np.int32)], 255, cv2.LINE_AA)
        return m

    # ---- paint
    def wash(s, pts, col, k=.9, col2=None, wob=.4, edge=.35, var=.28, fade=None, dry=0, holes=()):
        """A watercolour patch. fade=(x0,y0,x1,y1): full colour at the first point, clear at the second."""
        p = s.P(pts) * S
        x0, y0 = np.clip(p.min(0).astype(int) - 60, 0, [s.W, s.H])
        x1, y1 = np.clip(p.max(0).astype(int) + 60, 0, [s.W, s.H])
        if x1 - x0 < 2 or y1 - y0 < 2:
            return
        m = np.zeros((y1 - y0, x1 - x0), np.uint8)
        cv2.fillPoly(m, [(p - [x0, y0]).round().astype(np.int32)], 255, cv2.LINE_AA)
        for h in holes:
            cv2.fillPoly(m, [(s.P(h) * S - [x0, y0]).round().astype(np.int32)], 0, cv2.LINE_AA)
        sl = (slice(y0, y1), slice(x0, x1))
        gx, gy = (s.xx[sl] - x0 + s.wx[sl] * wob).astype(np.float32), (s.yy[sl] - y0 + s.wy[sl] * wob).astype(np.float32)
        m = cv2.remap(m, gx, gy, cv2.INTER_LINEAR).astype(np.float32) / 255
        d = cv2.distanceTransform((m > .5).astype(np.uint8), cv2.DIST_L2, 3)
        roll, b = int(s.r.integers(0, 900)), []
        for i, q in enumerate(s.big):
            o = roll * (i + 1) % s.W
            b.append(q[y0:y1, x0 + o:x1 + o])
        t = b[0] * .55 + b[1] * .45 + b[2] * .2
        a = m * k * np.clip(1 + var * t + .10 * np.clip(-s.hgt[sl], -1, 1.5), .35, 1.6) + m * edge * np.exp(-d / 5.) * k
        if fade:
            (fx0, fy0), (fx1, fy1) = s.P([fade[:2], fade[2:]]) * S
            f = ((s.xx[sl] - fx0) * (fx1 - fx0) + (s.yy[sl] - fy0) * (fy1 - fy0)) / ((fx1 - fx0) ** 2 + (fy1 - fy0) ** 2)
            a *= np.clip(1.05 - f - b[1] * .07, 0, 1)
        if dry:
            a *= np.clip((s.hgt[sl] * .6 + b[2] * .5 + b[1] * .4 + 1.6 - dry * 2.2) * 3, 0, 1)
        a, c = np.clip(a, 0, 1.25)[..., None], hexc(col)
        if col2:
            mix = np.clip(.5 + t * .6, 0, 1)[..., None]
            c = c * (1 - mix) + hexc(col2) * mix
        s.a[sl] *= np.clip(1 - a * (1 - c), 0, 1).astype(np.float32)

    def cover(s, pts, col=None):
        """Clean paper (or a flat colour) again, so the next thing sits in front."""
        m = s._mask(s.P(pts))
        f = (m.astype(np.float32) / 255)[..., None]
        s.a = s.a * (1 - f) + (s.paper if col is None else hexc(col)) * f
        s.ink[m > 127] = 0

    def glow(s, x, y, rad, col="ffdf94", k=.85):
        (x, y), rad = s.P([(x, y)])[0] * S, rad * s.k * S * .5
        g = np.exp(-((s.xx - x) ** 2 + (s.yy - y) ** 2) / (2 * rad ** 2)) * k * np.clip(1 + s.big[1][:, :s.W] * .12, .6, 1.3)
        g = np.clip(g, 0, 1)[..., None]
        s.a = s.a * (1 - g) + s.paper * hexc(col) * g

    # ---- ink
    def _sm(s, L, n, sc):
        q = s.r.standard_normal((max(3, int(L / sc) + 3), 1)).astype(np.float32)
        return cv2.resize(q, (1, n), interpolation=cv2.INTER_CUBIC)[:, 0]

    def line(s, pts, w=3, sp=True, taper=(.35, .25), wob=.7):
        p = np.array(pts, np.float32)
        p = spline(p, 16) if sp else np.vstack([spline([a, b]) for a, b in zip(p[:-1], p[1:])])
        p, w = s.P(p), max(1.1, w * max(.3, s.k) ** .6)
        seg = np.r_[0, np.cumsum(np.linalg.norm(np.diff(p, axis=0), axis=1))]
        L = seg[-1]
        if L < 1:
            return
        n = max(8, int(L / 2))
        q, u = np.linspace(0, L, n), np.linspace(0, 1, n)
        p = np.c_[np.interp(q, seg, p[:, 0]), np.interp(q, seg, p[:, 1])] + np.c_[s._sm(L, n, 45), s._sm(L, n, 45)] * wob
        wd = w * (taper[0] + (1 - taper[0]) * np.minimum(1, u * 5)) * (taper[1] + (1 - taper[1]) * np.minimum(1, (1 - u) * 4))
        wd = (wd * np.clip(1 + s._sm(L, n, 30) * .17, .5, 1.5))[:, None] / 2
        d = np.gradient(p, axis=0)
        nn = np.c_[-d[:, 1], d[:, 0]] / (np.linalg.norm(d, axis=1, keepdims=True) + 1e-6)
        s._ink(np.vstack([p + nn * wd, (p - nn * wd)[::-1]]))

    def _ink(s, page_pts):
        cv2.fillPoly(s.ink, [(page_pts * S * 16).round().astype(np.int32)], 255, cv2.LINE_AA, 4)

    def blob(s, pts):
        s._ink(s.P(pts))

    def erase(s, pts):
        s.ink[s._mask(s.P(pts)) > 0] = 0

    # ---- ready shapes
    def shape(s, pts, col=None, col2=None, w=3., smooth=True, wob=.35, k=.92, var=.28, cover=True):
        """Clean the space behind, paint it, draw its outline."""
        o = spline(pts, closed=True) if smooth else poly(pts)
        if cover:
            s.cover(o)
        if col:
            s.wash(o, col, k, col2, wob=wob, var=var)
        if w and smooth:
            s.line(np.vstack([o, o[:2]])[::5], w)
        elif w:
            for a, b in zip(pts, list(pts[1:]) + [pts[0]]):
                s.line([a, b], w)

    def limb(s, pts, w, col, lw=2.):
        p = spline(pts)
        d = np.gradient(p, axis=0)
        n = np.c_[-d[:, 1], d[:, 0]] / (np.linalg.norm(d, axis=1, keepdims=True) + 1e-6) * w / 2
        o = np.vstack([p + n, (p - n)[::-1]])
        s.cover(o)
        s.wash(o, col, .92, wob=.15)
        s.line((p + n)[::6], lw)
        s.line((p - n)[::6], lw)

    def spots(s, n, box, cols, r=(1.5, 6)):
        for _ in range(n):
            q = r[0] + (r[1] - r[0]) * s.r.random() ** 3
            s.wash(ell(s.r.uniform(box[0], box[2]), s.r.uniform(box[1], box[3]), q, q * .9, 12), cols[s.r.integers(len(cols))], .7)

    def grass(s, x, y, n=9, h=30, sp=22, w=1.8):
        for _ in range(n):
            a, q, x0 = s.r.normal(0, .35), h * s.r.uniform(.5, 1.1), x + s.r.uniform(-sp, sp)
            s.line([(x0, y + s.r.uniform(-2, 2)), (x0 + a * q * .4, y - q * .6), (x0 + a * q, y - q)], w, taper=(1, .1), wob=.2)

    # ---- finish
    def ink_alpha(s, dry=.5):
        a = s.ink.astype(np.float32) / 255
        return np.clip(a * np.clip(1.9 - dry + s.hgt * .55 + s.big[2][:, :s.W] * .18, 0, 1) * .95, 0, 1)

    def flush(s, col="26201c"):
        a = s.ink_alpha()[..., None]
        s.a = s.a * (1 - a) + hexc(col) * a
        s.ink[:] = 0

    def write(s, text, x, y, size, kind="hand", col="26201c", anchor="la"):
        """One line of text in page units, printed on the paper grain."""
        im = Image.new("L", (s.W, s.H), 0)
        ImageDraw.Draw(im).text((x * S, y * S), text, font=font(kind, size * S), fill=255, anchor=anchor)
        a = (np.asarray(im).astype(np.float32) / 255 * np.clip(1.5 + s.hgt * .4, 0, 1) * .94)[..., None]
        s.a = s.a * (1 - a) + hexc(col) * a

    def image(s):
        return Image.fromarray((np.clip(s.a, 0, 1) * 255).astype(np.uint8)).resize((s.w, s.h), Image.LANCZOS)
