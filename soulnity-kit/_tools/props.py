"""The things a picture can be made of. Each one is drawn standing on the point (0, 0): x goes right, up is minus y.
A docstring starts with "width x height" at size 1, then says what it is good for. scene.py reads those."""
import numpy as np
from paint import ell, poly, spline

INK, WOOD, WOOD2, CLAY, BRASS = "26201c", "a5683c", "8c5330", "c0683c", "d2a045"
SKIN, SKIN2, RED, OCHRE, TEAL, BLUE, SAGE, CREAM, GREEN = "b97f58", "8a5a3c", "b4452f", "d9a441", "3f6f78", "56688c", "8fa06c", "f0e2c4", "5f7d4c"
BOOKS = [RED, OCHRE, CREAM, BLUE, SAGE, "c97b4a", "6e3b44", "e8c9a0", "3b5560", "d98f86"]
PROPS = {}


def prop(f):
    PROPS[f.__name__] = f
    return f


# ---------------------------------------------------------------- sky and land
@prop
def wash(A, c=None):
    """760x560 a soft patch of colour behind things: sky, mood, night (use a dark blue)"""
    c = c or "9fbbd8"
    p = spline([(-325, -160), (-370, -330), (-270, -470), (-110, -510), (20, -560), (200, -530), (340, -420), (360, -250), (310, -100), (160, -40), (-140, -30)], closed=True)
    A.wash(p, c, .8, wob=3., var=.35, fade=(0, -540, 0, 60))
    A.wash(p, c, .35, wob=4.6, var=.5, edge=.6, fade=(200, -500, -200, 0))


@prop
def sun(A, c=None):
    """240x240 day, a new start, evening"""
    A.wash(ell(0, -120, 118, 116, 30), c or "dd7a3d", .9, "cf5f31" if not c else None, wob=.8, var=.2)


@prop
def moon(A, c=None):
    """170x170 night, quiet, being alone (put it over a dark wash)"""
    A.glow(0, -84, 210, "fbf1d4", .5)
    A.cover(ell(0, -84, 84, 84, 40))
    A.wash(ell(0, -84, 82, 82, 40), c or "f3dfa8", .6, "f0d48e")
    for x, y, r in [(-22, -102, 15), (22, -62, 21), (14, -114, 8)]:
        A.wash(ell(x, y, r, r * .75), "d8bf86", .5)


@prop
def stars(A, c=None):
    """620x340 small stars, only over a dark wash"""
    for _ in range(26):
        r = A.r.uniform(1.4, 3.4)
        A.cover(ell(A.r.uniform(-300, 300), A.r.uniform(-340, 0), r, r, 10), "fdf6e2")


@prop
def cloud(A, c=None):
    """260x90 a passing thought, weather, distance"""
    A.wash(spline([(-125, -10), (-105, -45), (-60, -50), (-30, -85), (30, -80), (60, -52), (110, -48), (128, -14), (40, -2), (-60, -2)], closed=True), c or "a9b9c6", .55, wob=1.6)


@prop
def rain(A, c=None):
    """420x300 a hard time, sadness"""
    for _ in range(46):
        x, y, q = A.r.uniform(-205, 205), A.r.uniform(-300, -30), A.r.uniform(16, 34)
        A.line([(x, y), (x - q * .25, y + q)], 1.8, taper=(.2, .8), wob=.1)


@prop
def birds(A, c=None):
    """150x90 freedom, morning, letting go"""
    for x, y, k in [(-30, -30, 1.1), (20, -58, .85), (-62, -66, .7), (56, -20, .65)]:
        A.line([(x - 17 * k, y - 6 * k), (x - 7 * k, y - 9 * k), (x, y)], 2.3)
        A.line([(x, y), (x + 8 * k, y - 10 * k), (x + 19 * k, y - 5 * k)], 2.3)


@prop
def mountains(A, c=None):
    """860x300 a big goal, something hard, far away"""
    top = [(-430, 0), (-330, -110), (-220, -160), (-110, -240), (-20, -150), (80, -200), (195, -300), (300, -190), (420, 0)]
    A.cover(np.vstack([spline(top), [(420, 0), (-430, 0)]]))
    A.wash(np.vstack([spline(top), [(420, 0), (-430, 0)]]), c or "9db4bf", .7, "b7bfcc" if not c else None, wob=1.4, fade=(0, -290, 0, 40))
    for x, y in [(195, -300), (-110, -240)]:
        A.line([(x - 48, y + 48), (x - 12, y + 8), (x + 2, y), (x + 14, y + 10), (x + 50, y + 54)], 2.2)
        A.line([(x + 2, y + 2), (x + 8, y + 26), (x - 6, y + 52)], 1.5)


@prop
def hills(A, c=None):
    """880x150 soft land for things to stand on"""
    top = [(-440, 0), (-300, -84), (-150, -112), (0, -76), (160, -140), (300, -100), (440, 0)]
    o = np.vstack([spline(top), [(440, 0), (-440, 0)]])
    A.cover(o)
    A.wash(o, c or SAGE, .75, "b6a35c" if not c else None, wob=1.3, fade=(0, -130, 0, 50))
    A.line([(-250, -98), (-150, -114), (-60, -92)], 2.2)
    A.line([(80, -112), (160, -142), (270, -112)], 2.2)


@prop
def ground(A, c=None):
    """760x40 the shadow that things stand on; put it first"""
    A.wash([(-330, -8), (0, -18), (340, -8), (380, 8), (160, 26), (-240, 24), (-380, 8)], c or "a59c98", .5, wob=2., dry=.1)
    A.line([(-350, -4), (-230, -8)], 2.4)
    A.line([(250, -8), (365, -3)], 2.4)


@prop
def river(A, c=None):
    """900x300 time passing, calm, change; boats go on it"""
    cols = [c] * 3 if c else ["9db9bd", "86a6b0", "b5c6c2"]
    for _ in range(36):
        y = A.r.uniform(-290, 0)
        L = A.r.uniform(90, 300) * (.65 + (y + 300) / 520)
        x, h = A.r.uniform(-450, 450 - L), A.r.uniform(3, 10)
        A.wash(spline([(x, y), (x + L * .3, y - h), (x + L, y - 1), (x + L * .6, y + h)], closed=True), cols[A.r.integers(3)], .55, wob=1.2, dry=.25)
    for _ in range(8):
        x, y = A.r.uniform(-400, 320), A.r.uniform(-80, 0)
        A.line([(x, y), (x + 35, y - 5), (x + 80, y + 1)], 1.8)


@prop
def path(A, c=None):
    """260x380 a journey, a choice, step by step"""
    m = spline([(20, 0), (-70, -80), (-10, -170), (70, -225), (15, -290), (-10, -330), (25, -375)], 18)
    w = np.linspace(1, 0, len(m)) ** 1.4 * 56 + 5
    d = np.gradient(m, axis=0)
    n = np.c_[-d[:, 1], d[:, 0]] / np.linalg.norm(d, axis=1, keepdims=True) * [1., .5]
    a, b = m + n * w[:, None], m - n * w[:, None]
    o = np.vstack([a, b[::-1]])
    A.cover(o)
    A.wash(o, c or "cf9d63", .8, "dcb27c" if not c else None)
    A.line(a[::14], 2.6)
    A.line(b[::14], 2.6)


# ---------------------------------------------------------------- plants
@prop
def tree(A, c=None):
    """420x520 patience, growing slowly, shade, a teacher's place"""
    g = c or GREEN
    trunk = np.vstack([spline([(-34, 0), (-18, -90), (-30, -190), (-6, -290)]), spline([(22, -290), (14, -190), (30, -90), (52, 0)])])
    for x, y, r in [(-110, -330, 84), (100, -330, 86), (0, -400, 100), (-60, -430, 74), (70, -430, 78), (-160, -290, 48), (165, -295, 50)]:
        A.wash(ell(x, y, r, r * .74, 16), g, .5, "9cb46a", wob=3.4, edge=.4)
    A.cover(trunk)
    A.wash(trunk, "8a6246", .9, "6b4a36", wob=.6)
    A.line([(-34, 0), (-18, -90), (-30, -190), (-6, -290)], 5)
    A.line([(52, 0), (30, -90), (14, -190), (22, -290)], 5)
    for p in ([(-20, -210), (-80, -280), (-150, -310)], [(16, -220), (80, -290), (150, -320)], [(8, -280), (0, -350), (20, -430)], [(-4, -290), (-50, -360), (-70, -420)]):
        A.line(p, 6, taper=(1, .1))
    for x in (-14, 6, 22):
        A.line([(x, -20), (x - 6, -90), (x - 4, -170)], 1.6)
    for _ in range(170):
        a, q = A.r.uniform(0, 6.28), A.r.random() ** .5
        x, y, l, t = 215 * q * np.cos(a), -375 + 130 * q * np.sin(a), A.r.uniform(7, 13), A.r.uniform(0, 6.28)
        A.wash(ell(x, y, l, l * .45, 8, t), "4d6a3c" if A.r.random() < .6 else "7f9a58", .75, edge=0, wob=.2)


@prop
def leaf_branch(A, c=None):
    """420x240 a quiet corner; hangs in from the right side, use flip for the left"""
    A.line([(210, -200), (90, -170), (-40, -120), (-190, -110)], 6, taper=(1, .1))
    for i, (x, y) in enumerate([(120, -176), (70, -160), (20, -140), (-30, -122), (-80, -114), (-130, -110), (-180, -108)]):
        for d in (-1, 1):
            if d < 0 and i % 2:
                continue
            t, L = 1.35 * d + A.r.uniform(-.25, .25), A.r.uniform(58, 78)
            tip = np.array([x + np.cos(t + .5 * d) * L * .6, y + np.sin(t) * L])
            v = (tip - [x, y]) / np.linalg.norm(tip - [x, y])
            n = np.array([-v[1], v[0]])
            b = np.array([x, y]) + v * 16
            p = [b, b + v * 12 + n * 20, b + v * L * .55 + n * 15, tip + v * 14, b + v * L * .55 - n * 15, b + v * 12 - n * 20]
            A.shape(p, c or "6f9150", "93ad63" if not c else None, 2.2, k=.85)
            A.line([(x, y), b, tip + v * 6], 1.6)


@prop
def lotus(A, c=None):
    """230x130 a clean mind in a messy place"""
    c = c or "d98f9a"
    for x, w, h in [(-88, 30, 70), (88, 30, 70), (-52, 30, 98), (52, 30, 98), (0, 32, 122)]:
        t = x * .55
        A.shape([(t * .35, -8), (x * .7 - w, -h * .45), (x, -h), (x * .7 + w, -h * .45)], c, "e9b7ba", 2.6)
        A.line([(t * .4, -12), (x * .9, -h * .8)], 1.3)
    A.shape([(-115, -6), (-60, -22), (0, -14), (60, -22), (115, -6), (50, 10), (-50, 10)], "7fa05a", GREEN, 2.6)


@prop
def grass(A, c=None):
    """120x40 a small touch at the foot of things"""
    A.grass(-24, 0, 9, 34, 28)
    A.grass(34, 2, 7, 26, 22)


@prop
def falling_leaves(A, c=None):
    """420x360 change, endings, letting go"""
    for _ in range(18):
        x, y, t, q = A.r.uniform(-200, 200), A.r.uniform(-350, -10), A.r.uniform(0, 3), A.r.uniform(9, 16)
        A.wash(ell(x, y, q, q * .45, 10, t), c or ["d8702a", "d9a441", "b4452f"][A.r.integers(3)], .9)
        A.line([(x - np.cos(t) * q * 1.2, y - np.sin(t) * q * 1.2), (x + np.cos(t) * q, y + np.sin(t) * q)], 1.4)


@prop
def flower_pot(A, c=None):
    """130x170 care, small daily work"""
    A.shape([(-34, 0), (-46, -34), (-36, -62), (36, -62), (46, -34), (34, 0)], c or CLAY, "b05a34" if not c else None)
    A.line([(-43, -64), (43, -64)], 5)
    for fx, fy, r in [(-28, -118, 21), (14, -140, 24), (44, -102, 19), (-4, -92, 16)]:
        A.line([(0, -64), ((fx + 4) / 2, (fy - 60) / 2), (fx, fy)], 2.2)
        A.cover(ell(fx, fy, r * .9, r * .9))
        for k in range(12):
            a = k * np.pi / 6
            A.wash(ell(fx + np.cos(a) * r * .66, fy + np.sin(a) * r * .66, r * .4, r * .27, 10, a), "e8912c", .9, "f0a93a", wob=.2)
        A.wash(ell(fx, fy, r * .5, r * .5), "d8702a", .8)
        for k in range(9):
            a = k * .7
            A.line([(fx + np.cos(a) * r * .35, fy + np.sin(a) * r * .35), (fx + np.cos(a + .5) * r * .95, fy + np.sin(a + .5) * r * .95)], 1.4, wob=.2)
    for lx, ly, a in [(-52, -84, 3.6), (62, -78, -.4), (-24, -78, 4.1)]:
        A.wash(ell(lx, ly, 16, 7, 12, a), "7fa05a", .95)


# ---------------------------------------------------------------- places
@prop
def temple(A, c=None):
    """130x260 old India, faith, history"""
    c = c or "c98a63"
    o = np.vstack([spline([(-60, -60), (-56, -120), (-38, -185), (-10, -225)]), spline([(10, -225), (38, -185), (56, -120), (60, -60)])])
    A.shape([(-64, 0), (-64, -62), (64, -62), (64, 0)], c, smooth=False)
    A.cover(o)
    A.wash(o, c, .9, "b9765a")
    A.line([(-60, -60), (-56, -120), (-38, -185), (-10, -225)], 3.2)
    A.line([(60, -60), (56, -120), (38, -185), (10, -225)], 3.2)
    for q in (88, 116, 144, 172, 198):
        w = 59 - max(0, q - 100) * .42
        A.line([(-w, -q), (w, -q)], 1.8)
    A.shape(ell(0, -231, 17, 8, 12), OCHRE, w=2.4)
    A.line([(0, -238), (0, -272)], 2.4)
    A.line([(0, -272), (26, -264), (2, -254)], 2.2)
    A.blob(np.vstack([ell(0, -30, 13, 16)[10:], [(13, 0), (-13, 0)]]))
    A.line([(-78, 0), (78, 0)], 4)


@prop
def stupa(A, c=None):
    """300x210 Buddhism, stillness"""
    c = c or "d8b98a"
    dome = np.vstack([ell(0, -46, 112, 104, 40)[20:], [(112, -46), (-112, -46)]])
    A.shape([(-138, 0), (-138, -46), (138, -46), (138, 0)], c, smooth=False)
    A.cover(dome)
    A.wash(dome, c, .9, "c9a06c")
    A.line(ell(0, -46, 112, 104, 40)[20:].tolist() + [(112, -46)], 3.4)
    A.shape([(-24, -148), (-24, -176), (24, -176), (24, -148)], c, w=2.6, smooth=False)
    A.line([(0, -176), (0, -222)], 3)
    for y, w in [(-186, 26), (-198, 20), (-210, 13)]:
        A.line([(-w, y), (0, y - 4), (w, y)], 3)
    for x in range(-126, 130, 18):
        A.line([(x, -4), (x, -42)], 1.8)
    A.line([(-138, -24), (138, -24)], 1.8)
    A.line([(-90, -84), (0, -78), (90, -84)], 1.6)


@prop
def greek_temple(A, c=None):
    """360x230 Greece and Rome, the Stoics, Socrates"""
    c = c or "e2d3b4"
    for y, w in [(0, 180), (-12, 168), (-24, 156)]:
        A.shape([(-w, y), (-w, y - 12), (w, y - 12), (w, y)], c, w=2.4, smooth=False)
    A.wash([(-140, -36), (140, -36), (140, -150), (-140, -150)], "8fa0a8", .6)
    for x in (-125, -75, -25, 25, 75, 125):
        A.shape([(x - 12, -36), (x - 10, -148), (x + 10, -148), (x + 12, -36)], c, w=2.6, smooth=False)
        A.line([(x - 3, -42), (x - 3, -142)], 1.1)
        A.line([(x + 4, -42), (x + 4, -142)], 1.1)
        A.line([(x - 15, -149), (x + 15, -149)], 3)
    A.shape([(-158, -152), (-158, -172), (158, -172), (158, -152)], c, w=2.6, smooth=False)
    A.shape([(-172, -174), (0, -230), (172, -174)], c, "cdb98f", w=3, smooth=False)
    A.line([(-120, -181), (0, -219), (120, -181)], 1.6, sp=False)


@prop
def roman_tent(A, c=None):
    """260x190 war, a camp, writing far from home"""
    c = c or "c9b08a"
    A.shape([(-130, 0), (-20, -170), (0, -170), (-40, 0)], c, "b89a70", smooth=False)
    A.shape([(-20, -170), (130, 0), (40, 0), (0, -170)], c, "d8c19c", smooth=False)
    A.shape([(-40, 0), (-8, -164), (40, 0)], "5a3f30", w=2.6, smooth=False)
    A.glow(0, -30, 60)
    A.line([(-10, -166), (-10, -196)], 3)
    A.shape([(-10, -196), (28, -190), (24, -178), (-10, -180)], RED, w=2, smooth=False)
    for x in (-150, 150):
        A.line([(x * .55, -70), (x, 0)], 1.8)


@prop
def ghat(A, c=None):
    """600x270 an old river town, Banaras, many lives in one place"""
    A.wash([(-300, 0), (-300, -80), (-240, -80), (-235, -150), (-210, -210), (-190, -250), (-170, -210), (-146, -150), (-142, -90), (-80, -90), (-78, -130), (-58, -170), (-40, -130), (-36, -80), (50, -70), (54, -110), (100, -115), (104, -58), (190, -40), (290, 0)], c or "a9a7ab", .62, "c2ab98", wob=.7)
    for p in [[(-235, -80), (-230, -150), (-190, -250)], [(-190, -250), (-150, -150), (-142, -82)], [(-78, -80), (-76, -130), (-58, -170)], [(-58, -170), (-40, -130), (-36, -80)]]:
        A.line(p, 2.4)
    A.line([(-190, -250), (-189, -282)], 2.2)
    A.line([(-189, -282), (-167, -275), (-188, -267)], 1.8)
    for y, a, b in [(-170, -220, -158), (-130, -230, -150), (-196, -212, -166), (-110, -76, -38)]:
        A.line([(a, y), (b, y)], 1.4)
    A.blob(ell(-189, -98, 9, 16))
    A.blob(ell(-57, -90, 6, 10))
    A.line([(54, -58), (54, -110), (100, -115), (104, -56)], 2.2, sp=False)
    for q in range(5):
        A.line([(-290 + q * 6, -62 + q * 13), (100 + q * 45, -54 + q * 11)], 1.7, wob=1.3)


@prop
def city(A, c=None):
    """560x300 modern life, noise, everyone busy"""
    for i, x in enumerate(range(-280, 270, 62)):
        h, w = A.r.uniform(140, 290), A.r.uniform(50, 62)
        A.shape([(x, 0), (x, -h), (x + w, -h), (x + w, 0)], c or ["8b97a6", "a7aeb8", "7a8494", "b9b2a8"][i % 4], w=2.6, smooth=False)
        for wy in np.arange(-h + 18, -16, 26):
            for wx in (x + 9, x + 24, x + 39):
                if A.r.random() < .75:
                    A.wash([(wx, wy), (wx + 9, wy), (wx + 9, wy + 13), (wx, wy + 13)], "5b6572" if A.r.random() < .6 else "e8b04a", .8, wob=.1)


@prop
def door(A, c=None):
    """200x300 a choice, a new start; light comes out of it"""
    fr = np.vstack([ell(0, -200, 92, 92, 40)[20:], [(92, 0), (-92, 0)]])
    A.cover(fr)
    A.wash(fr, "c98a63", .8)
    A.line([(-92, 0), (-92, -200)] + ell(0, -200, 92, 92, 40)[21:].tolist() + [(92, -200), (92, 0)], 3.4)
    inn = np.vstack([ell(0, -196, 68, 70, 40)[20:], [(68, 0), (-68, 0)]])
    A.cover(inn, "fdf3cf")
    A.wash(inn, "f6d68a", .6)
    A.shape([(-68, 0), (-66, -196), (-46, -246), (-34, -230), (-32, 22)], c or TEAL, w=3, smooth=False)
    A.line([(-58, -30), (-58, -170)], 1.6)
    A.shape(ell(-41, -110, 4, 4, 8), OCHRE, w=1.6)
    A.line(ell(0, -196, 68, 70, 40)[22:].tolist() + [(68, 0)], 2.6)
    A.wash([(-30, 8), (68, 2), (130, 46), (0, 50)], "f3cf7c", .5, wob=1.)
    A.line([(-110, 0), (-92, 0)], 3)
    A.line([(92, 0), (125, 0)], 3)


@prop
def steps(A, c=None):
    """320x230 progress, one thing at a time; goes up to the right"""
    for i in range(6):
        x, y = -160 + i * 52, -(i + 1) * 36
        A.shape([(x, 0), (x, y), (160, y), (160, 0)], c or "d3b58c", w=0, smooth=False, k=.55)
        A.line([(x, y + 36), (x, y), (min(160, x + 56), y)], 3.2, sp=False)
    A.line([(160, -216), (160, 0), (-160, 0)], 3.2, sp=False)


@prop
def window(A, c=None):
    """240x300 looking out, hope, the world outside"""
    A.shape([(-120, 0), (-120, -300), (120, -300), (120, 0)], "d8b98a", w=3.4, smooth=False)
    A.shape([(-98, -20), (-98, -278), (98, -278), (98, -20)], c or "a9c6da", "d6e2e2", w=2.6, smooth=False)
    A.line([(0, -22), (0, -276)], 5, taper=(1, 1))
    A.line([(-96, -150), (96, -150)], 5, taper=(1, 1))
    A.shape([(-138, 8), (-138, -10), (138, -10), (138, 8)], WOOD, w=3, smooth=False)


@prop
def bridge(A, c=None):
    """420x150 connection, moving from one state to another"""
    o = np.vstack([spline([(-210, -40), (-90, -112), (0, -130), (90, -112), (210, -40)]), [(210, 0), (110, 0)], ell(0, 0, 110, 84, 40)[20:][::-1], [(-110, 0), (-210, 0)]])
    A.cover(o)
    A.wash(o, c or "b99a78", .85, "a58462")
    A.line([(-210, -40), (-90, -112), (0, -130), (90, -112), (210, -40)], 3.6)
    A.line(ell(0, 0, 110, 84, 40)[20:].tolist() + [(110, 0)], 3.4)
    A.line([(-210, -62), (-90, -134), (0, -152), (90, -134), (210, -62)], 2.6)
    for x, y in [(-150, -78), (-90, -112), (-30, -127), (30, -127), (90, -112), (150, -78)]:
        A.line([(x, y), (x, y - 22)], 2.4)


@prop
def shelf(A, c=None):
    """400x330 a home library, reading for years"""
    for r in range(3):
        y = -r * 115
        with A.at(-175, y - 14):
            _row(A, 9 if r != 1 else 6, 62, 90)
        if r == 1:
            with A.at(115, y - 14, .55):
                pot(A)
        A.shape([(-200, y), (-200, y - 14), (200, y - 14), (200, y)], c or WOOD, WOOD2 if not c else None, smooth=False)


# ---------------------------------------------------------------- books, writing, light
def _row(A, n, lo, hi, x=0.):
    for i in range(n):
        w, h, lean = A.r.uniform(18, 31), A.r.uniform(lo, hi), i == n - 1 and n > 3
        p = np.array([(x + 34, 0), (x + 4, -h), (x + 4 + w, -h - 7), (x + 34 + w, 0)] if lean else [(x, 0), (x, -h), (x + w, -h), (x + w, 0)])
        A.cover(p)
        A.wash(p + (p.mean(0) - p) * .07, BOOKS[int(A.r.integers(len(BOOKS)))], .95)
        for a, b in zip(p[:-1], p[1:]):
            A.line([a, b], 2.4)
        for t in ([.16, .22] if A.r.random() < .5 else [.78]):
            A.line([p[0] + (p[1] - p[0]) * t, p[3] + (p[2] - p[3]) * t], 1.6)
        x += w + 1.5
    return x


@prop
def books_row(A, c=None):
    """260x140 a list of books, a reading habit"""
    _row(A, 9, 96, 138, -125)


@prop
def book_stack(A, c=None):
    """300x190 reading a lot; people can sit on it (top is at 184)"""
    y = 0
    for i, (col, col2, a, b, h) in enumerate([("8c3b2e", "a34a35", -140, 135, 42), (TEAL, "54796c", -118, 124, 34), ("cf9440", "dbab58", -146, 128, 42), (BLUE, "6a7fa3", -112, 110, 32), ("a8583a", "b96c46", -130, 118, 36)]):
        A.shape([(a, y), (a - 5, y - h / 2), (a, y - h), (b, y - h), (b, y)], None, w=0, smooth=False)
        A.wash([(b - 32, y - h + 5), (b - 3, y - h + 5), (b - 3, y - 5), (b - 32, y - 5)], "e6d3ab", .8, wob=.2)
        A.wash([(a - 3, y), (a - 6, y - h / 2), (a - 2, y - h), (b - 28, y - h), (b - 28, y)], col, .92, col2)
        A.wash([(b - 30, y - h), (b, y - h), (b, y - h + 5), (b - 30, y - h + 5)], col, .9, wob=.1)
        A.wash([(b - 30, y - 5), (b, y - 5), (b, y), (b - 30, y)], col, .9, wob=.1)
        A.line([(a, y), (a - 6, y - h / 2), (a, y - h)], 3)
        for q in (y, y - h):
            A.line([(a, q), (b, q)], 3)
        A.line([(b - 28, y), (b - 26, y - h / 2), (b - 28, y - h)], 2.4)
        for q in (.36, .62):
            A.line([(b - 24, y - h * q), (b - 6, y - h * q)], 1.1)
        for x in (a + 28, a + 36, b - 58, b - 50):
            A.line([(x, y - 2), (x - 1, y - h / 2), (x, y - h + 2)], 1.7)
        y -= h


@prop
def open_book(A, c=None):
    """460x170 knowledge, the main idea; things can stand on it or rise from it (page fold is at 0,-125)"""
    c = c or "3f6660"
    for d in (-1, 1):
        T, B = [(0, -125), (d * 52, -147), (d * 125, -149), (d * 200, -128)], [(d * 232, -14), (d * 150, -36), (d * 62, -34), (0, -6)]
        a, b = spline(T), spline(B)
        o = np.vstack([[a[-1] + [d * 12, 22]], b + [0, 30], b[::-1] + [0, 10]])
        A.cover(np.vstack([a, b, b[::-1] + [0, 22]]))
        A.wash(o, c, .95)
        A.wash(np.vstack([b, b[::-1] + [0, 21]]), "dcc094", .75, "caa676", wob=.2)
        A.wash(np.vstack([a, b]), "efe0c0", .5, "f3e8d0", edge=.5)
        A.line(T, 3.2)
        A.line(B, 3.2)
        A.line([a[-1], b[0]], 3)
        for q in (7, 14):
            A.line(b[::10] + [0, q], 1.2)
        A.line(b[::10] + [0, 21], 2.8)
        A.line(b[::10] + [0, 31], 3)
        for q in range(4):
            y = -112 + q * 21
            A.line([(d * (34 + q * 3), y + 4), (d * 110, y - 9), (d * (178 + q * 8), y + 2)], 1.4, wob=1.2)
    A.line([(0, -125), (-1, -60), (0, -4)], 2.4)


@prop
def closed_book(A, c=None):
    """180x230 one book, the book of the series; shown from the front"""
    c = c or RED
    A.shape([(-78, 0), (-78, -226), (92, -226), (92, 0)], "e6d3ab", w=2.6, smooth=False)
    A.shape([(-90, -4), (-90, -230), (80, -230), (80, -4)], c, w=3.4, smooth=False)
    A.line([(-68, -8), (-68, -226)], 2)
    A.shape([(-46, -196), (-46, -130), (58, -130), (58, -196)], "f0e2c4", w=2, smooth=False)
    A.line([(-28, -172), (40, -172)], 2)
    A.line([(-16, -154), (28, -154)], 1.6)
    A.shape(ell(6, -66, 17, 17, 14), OCHRE, w=2)


@prop
def scroll(A, c=None):
    """300x130 old texts, scriptures, palm leaf pages tied with a cloth"""
    for i, (y, col) in enumerate([(0, "cfa35e"), (-30, "dcb774"), (-60, "e6c78a")]):
        a, b = -145 + i * 6, 145 - i * 5
        A.shape([(a, y), (a, y - 32), (b, y - 36), (b, y - 4)], col, w=2.8, smooth=False)
        for k in (12, 21):
            A.line([(a + 26, y - k), (b - 26 - A.r.uniform(0, 60), y - k - 3)], 1.2, wob=1.4)
    A.shape([(-22, 2), (-24, -98), (6, -99), (8, 0)], c or RED, w=2.2, smooth=False)
    A.line([(4, -58), (40, -30), (30, 12)], 2.4)


@prop
def inkpot(A, c=None):
    """150x190 writing, a diary, notes to yourself"""
    A.shape([(-58, 0), (-62, -40), (-34, -62), (-32, -78), (32, -78), (34, -62), (62, -40), (58, 0)], c or BLUE, w=3)
    A.line([(-38, -80), (38, -80)], 5)
    A.line([(4, -80), (40, -150), (92, -222)], 3)
    A.shape([(34, -138), (40, -186), (74, -226), (108, -240), (104, -200), (76, -160)], CREAM, "e8d9b8", 2.4)
    A.line([(38, -146), (70, -190), (104, -236)], 1.8)
    for q in (.3, .5, .7):
        A.line([(38 + 66 * q, -146 - 90 * q), (44 + 66 * q, -176 - 78 * q)], 1.2)


@prop
def paper(A, c=None):
    """200x250 a letter, one page, a note to self"""
    A.shape([(-96, 0), (-100, -238), (92, -248), (100, -8)], c or "f3e6c8", "ecd9b2" if not c else None, w=3, smooth=False, k=.7)
    for i in range(7):
        A.line([(-72, -206 + i * 26), (60 - A.r.uniform(0, 50), -210 + i * 26)], 1.8, wob=1.3)


@prop
def diya(A, c=None):
    """140x130 light, prayer, learning, hope"""
    A.glow(58, -86, 130)
    A.shape([(-62, -40), (-40, -10), (-14, -1), (22, -1), (46, -18), (68, -46), (20, -36), (-20, -36)], c or CLAY, "a04f2c", w=0)
    A.line([(-62, -41), (-40, -10), (-14, -1), (22, -1), (46, -18), (70, -47)], 3.4)
    A.line([(-62, -41), (0, -32), (70, -47)], 3)
    A.line([(-60, -42), (0, -50), (66, -48)], 2.2)
    A.shape([(58, -48), (42, -74), (54, -104), (60, -128), (74, -92), (70, -62)], "ef9a2c", "f3b340", 2.4)
    A.wash(spline([(58, -52), (52, -72), (59, -92), (66, -70)], closed=True), "d9542a", .6)


@prop
def candle(A, c=None):
    """70x190 a late night, one small light, time running out"""
    A.glow(0, -160, 120)
    A.shape([(-22, -8), (-22, -118), (-6, -126), (8, -114), (22, -122), (22, -8)], c or "f0e2c4", "e3cf9f", smooth=False)
    A.line([(-10, -120), (-11, -84)], 2)
    A.shape([(-36, 0), (-36, -9), (36, -9), (36, 0)], BRASS, w=2.8, smooth=False)
    A.line([(0, -118), (1, -134)], 2.4)
    A.shape([(0, -130), (-13, -148), (-3, -172), (3, -190), (14, -156), (10, -138)], "ef9a2c", "f3b340", 2.4)


@prop
def lantern(A, c=None):
    """70x120 finding your way in the dark"""
    A.glow(0, -46, 105)
    A.shape([(-20, -20), (-24, -66), (24, -66), (20, -20)], "f0b13f", w=3, smooth=False, k=.7)
    A.wash(spline([(0, -60), (8, -38), (0, -26), (-8, -38)], closed=True), "d8602a", .95)
    for y, w in [(-68, 30), (-18, 28), (-2, 32)]:
        A.line([(-w, y), (w, y)], 4.4)
    for x in (-26, 26):
        A.line([(x, -2), (x, -16)], 3)
    A.line([(-24, -70), (-10, -90), (10, -90), (24, -70)], 3)
    A.line([(-12, -91), (-14, -118), (14, -118), (12, -91)], 2.6)


# ---------------------------------------------------------------- things
@prop
def clock(A, c=None):
    """190x200 time, a deadline, a day"""
    for x in (-52, 52):
        A.line([(x, -26), (x * 1.35, 0)], 6)
        A.shape(ell(x * 1.1, -176, 26, 22, 14, x * .01), BRASS, w=2.8)
    A.shape(ell(0, -98, 86, 86, 30), c or CREAM, "f3e8d0" if not c else None, 4, k=.7)
    for k in range(12):
        a = k * np.pi / 6
        A.line([(np.cos(a) * 68, -98 + np.sin(a) * 68), (np.cos(a) * 77, -98 + np.sin(a) * 77)], 2.4)
    A.line([(0, -98), (0, -154)], 4.4, taper=(1, .5))
    A.line([(0, -98), (38, -78)], 5, taper=(1, .5))
    A.blob(ell(0, -98, 5, 5))


@prop
def hourglass(A, c=None):
    """120x210 a short life, time running out"""
    g = np.vstack([spline([(-42, -192), (-40, -150), (-6, -106), (-40, -60), (-42, -16)]), spline([(42, -16), (40, -60), (6, -106), (40, -150), (42, -192)])])
    A.cover(g)
    A.wash(g, "c9dada", .45)
    A.wash([(-34, -152), (34, -152), (4, -108), (-4, -108)], c or OCHRE, .95)
    A.wash([(-38, -18), (-22, -46), (0, -60), (22, -46), (38, -18)], c or OCHRE, .95)
    A.line([(0, -106), (0, -58)], 2)
    A.line([(-42, -192), (-40, -150), (-6, -106), (-40, -60), (-42, -16)], 2.8)
    A.line([(42, -192), (40, -150), (6, -106), (40, -60), (42, -16)], 2.8)
    for y in (0, -192):
        A.shape([(-56, y), (-56, y - 16), (56, y - 16), (56, y)], WOOD, w=3, smooth=False)


@prop
def phone(A, c=None):
    """120x220 the noise of today, scrolling, messages"""
    A.shape([(-56, -8), (-56, -212), (-46, -220), (46, -220), (56, -212), (56, -8), (46, 0), (-46, 0)], "3a3f48", w=3.4, smooth=False)
    A.shape([(-46, -22), (-46, -200), (46, -200), (46, -22)], c or "a9c6da", "cfdde0" if not c else None, w=2, smooth=False)
    for i, (y, w) in enumerate([(-178, 52), (-146, 40), (-114, 58), (-82, 36)]):
        x = -38 if i % 2 == 0 else 38 - w
        A.shape([(x, y + 22), (x, y), (x + w, y), (x + w, y + 22)], ["f0e2c4", "e8b04a"][i % 2], w=1.6, smooth=False)
    A.shape(ell(48, -214, 17, 17, 14), "d8432a", w=2.2)


@prop
def cup(A, c=None):
    """140x140 a pause, chai, a slow morning"""
    A.line([(48, -66), (84, -62), (78, -24), (40, -22)], 5)
    A.shape([(-52, -80), (-42, -14), (-20, 0), (26, 0), (46, -14), (54, -80)], c or CLAY, "b05a34" if not c else None)
    A.shape(ell(1, -80, 53, 12, 20), "6b3f25", w=2.8)
    for x in (-16, 12):
        A.line([(x, -100), (x - 11, -118), (x + 5, -132), (x - 4, -150)], 2.2)


@prop
def pot(A, c=None):
    """110x100 an empty or full mind, old daily life"""
    A.shape([(-26, 0), (-48, -34), (-36, -68), (-16, -80), (-18, -96), (18, -96), (16, -80), (36, -68), (48, -34), (26, 0)], c or BRASS, "b9822f" if not c else None)
    A.wash(spline([(12, -6), (38, -34), (26, -66), (20, -34)], closed=True), "8c5a24", .5)
    A.line([(-25, -97), (0, -94), (25, -97)], 4)
    A.line([(-43, -54), (0, -46), (43, -54)], 2)
    A.line([(-48, -42), (0, -34), (48, -42)], 2)


@prop
def bowl(A, c=None):
    """150x80 a monk's bowl, having enough"""
    A.shape([(-72, -64), (-56, -18), (-22, 0), (22, 0), (56, -18), (72, -64)], c or "4d3a31", "6b4a36" if not c else None)
    A.shape(ell(0, -64, 73, 12, 20), "2f241f", w=2.8)


@prop
def key(A, c=None):
    """200x80 an answer, a way in"""
    A.shape(ell(-66, -40, 36, 36, 20), c or BRASS, w=3.2)
    A.cover(ell(-66, -40, 17, 17, 16))
    A.line(ell(-66, -40, 17, 17, 16).tolist() + [(-49, -40)], 2.6)
    A.shape([(-32, -34), (-32, -47), (98, -47), (98, -34)], c or BRASS, w=2.8, smooth=False)
    for x in (62, 84):
        A.shape([(x, -34), (x, -10), (x + 13, -10), (x + 13, -34)], c or BRASS, w=2.4, smooth=False)


@prop
def balance(A, c=None):
    """260x240 fairness, a choice, two sides"""
    col = c or BRASS
    A.shape([(-5, -8), (-5, -210), (5, -210), (5, -8)], col, w=2.6, smooth=False)
    A.shape([(-52, 0), (-34, -14), (34, -14), (52, 0)], col, w=3, smooth=False)
    A.line([(-105, -178), (0, -206), (105, -218)], 5, taper=(.8, .8))
    for x, y in [(-105, -178), (105, -218)]:
        for d in (-34, 34):
            A.line([(x, y), (x + d, y + 88)], 1.8)
        A.shape(np.vstack([ell(x, y + 88, 38, 24, 24)[:13]]), col, w=2.8, smooth=False)
    A.shape(ell(0, -216, 9, 9, 12), RED, w=2.2)


@prop
def mirror(A, c=None):
    """150x230 knowing yourself, being honest"""
    A.shape(ell(0, -140, 70, 88, 30), c or BRASS, "b9822f" if not c else None, 3.4)
    A.shape(ell(0, -140, 54, 71, 30), "bcd3da", "e2ecec", 2.4)
    A.line([(-24, -112), (12, -176)], 2)
    A.line([(-6, -106), (24, -160)], 1.6)
    A.shape([(-10, -54), (-13, -12), (0, 0), (13, -12), (10, -54)], c or BRASS, w=3)


@prop
def crown(A, c=None):
    """170x100 power, fame, ego"""
    A.shape([(-80, 0), (-86, -78), (-44, -40), (0, -98), (44, -40), (86, -78), (80, 0)], c or OCHRE, "e0b456" if not c else None, 3.2, smooth=False)
    A.line([(-78, -16), (78, -16)], 2.4)
    for x, y in [(-86, -82), (0, -103), (86, -82)]:
        A.shape(ell(x, y, 8, 8, 10), RED, w=2.2)
    for x in (-46, 0, 46):
        A.shape(ell(x, -9, 5, 5, 8), TEAL, w=1.4)


@prop
def arrow(A, c=None):
    """320x40 a problem that hurts now, pain, a wound"""
    A.line([(-140, -20), (120, -20)], 5.5, taper=(1, 1), wob=.4)
    A.shape([(116, -36), (160, -20), (116, -4), (126, -20)], c or "6a7078", w=2.8, smooth=False)
    for i in range(3):
        x = -140 + i * 17
        A.shape([(x, -20), (x - 16, -38), (x, -38), (x + 15, -20), (x, -2), (x - 16, -2)], RED, w=1.8, smooth=False)


@prop
def bed(A, c=None):
    """340x150 morning, tiredness, not wanting to get up"""
    for x in (-160, 160):
        A.shape([(x - 9, 0), (x - 9, -112 if x < 0 else -78), (x + 9, -112 if x < 0 else -78), (x + 9, 0)], WOOD, w=2.8, smooth=False)
    A.shape([(-152, -28), (-152, -50), (152, -50), (152, -28)], WOOD2, w=2.8, smooth=False)
    A.shape([(-148, -52), (-146, -84), (-72, -88), (-66, -54)], "f3ead4", w=2.6)
    A.shape([(-92, -48), (-84, -86), (-30, -106), (40, -92), (110, -98), (152, -74), (152, -36), (20, -34)], c or BLUE, "7a8db2" if not c else None, 3.2)
    for p in ([(-50, -92), (-40, -66), (-52, -40)], [(20, -94), (34, -66), (24, -38)], [(92, -94), (100, -68), (88, -38)]):
        A.line(p, 1.8)


@prop
def chair(A, c=None):
    """120x210 someone is missing, waiting, a seat for thinking"""
    col = c or WOOD
    for x in (-46, 42):
        A.shape([(x, -96), (x, -208), (x + 9, -208), (x + 9, -96)], col, w=2.4, smooth=False)
    for y in (-190, -160, -130):
        A.shape([(-38, y), (-38, y - 13), (43, y - 13), (43, y)], col, w=2.2, smooth=False)
    for x in (-52, 48):
        A.shape([(x, 0), (x, -90), (x + 9, -90), (x + 9, 0)], col, w=2.4, smooth=False)
    A.shape([(-62, -84), (-54, -102), (58, -102), (66, -84)], col, WOOD2, 3, smooth=False)


@prop
def umbrella(A, c=None):
    """240x250 protection, staying calm in bad weather"""
    A.line([(0, -150), (0, -22), (14, -4), (30, -20)], 4.6, taper=(1, 1))
    top = ell(0, -138, 118, 104, 40)[20:]
    o = np.vstack([top, spline([(118, -138), (92, -152), (60, -138), (30, -152), (0, -138), (-30, -152), (-60, -138), (-92, -152), (-118, -138)])])
    A.cover(o)
    A.wash(o, c or RED, .92, "c25b38" if not c else None)
    A.line(top.tolist() + [(118, -138)], 3.4)
    A.line([(118, -138), (92, -152), (60, -138), (30, -152), (0, -138), (-30, -152), (-60, -138), (-92, -152), (-118, -138)], 2.8)
    for x in (-60, 0, 60):
        A.line([(0, -242), (x * .8, -200), (x, -140)], 1.9)
    A.line([(0, -242), (0, -258)], 3.4)


@prop
def boat(A, c=None):
    """420x170 a journey, letting the river carry you; people can sit in it (deck is at 80)"""
    rim, keel = [(-205, -120), (-120, -92), (0, -80), (120, -92), (205, -128)], [(205, -128), (140, -44), (0, 0), (-130, -34), (-205, -120)]
    o = np.vstack([spline(rim), spline(keel)])
    A.cover(o)
    A.wash(o, c or "7a4a30", .88, "5f3a2a" if not c else None)
    A.line(rim, 4.4)
    A.line(keel, 4.8)
    A.line([(-168, -84), (0, -52), (166, -88)], 2)
    A.line([(-130, -58), (0, -30), (130, -62)], 1.7)
    A.line([(-205, -120), (-220, -138), (-216, -152)], 4.4)
    A.line([(205, -128), (222, -150), (218, -164)], 4.4)
    A.wash(spline([(-150, 4), (0, 14), (160, -2), (80, 28), (-70, 30)], closed=True), "4d5a62", .5, wob=1.6, dry=.3)


# ---------------------------------------------------------------- people: small, from behind or the side, never a clear face
def _hair_back(A, x, y, bun=False):
    if bun:
        A.shape(ell(x, y - 46, 14, 13, 14), "3a2a26", w=2.4)
    A.shape([(x - 24, y), (x - 26, y - 24), (x - 12, y - 42), (x + 10, y - 43), (x + 26, y - 26), (x + 24, y), (x + 10, y + 14), (x - 10, y + 14)], "3a2a26", "241a18", 2.8)


@prop
def person_sitting(A, c=None):
    """180x240 someone thinking or looking out, seen from behind; can sit on books, steps, land"""
    A.shape([(-80, 4), (-70, -26), (-38, -46), (0, -50), (40, -46), (74, -24), (84, 6), (0, 14)], "56688c", "6a7fa3", 3.2)
    for a, b in [(-26, -56), (4, 2), (30, 58)]:
        A.line([(a, -40), ((a + b) / 2, -18), (b, 4)], 1.8)
    A.shape([(-38, -42), (-44, -86), (-50, -126), (-34, -152), (-12, -162), (14, -162), (36, -150), (50, -124), (44, -82), (38, -42), (0, -36)], c or "e0c48e", "d9b06e" if not c else None, 3.4)
    A.line([(-32, -134), (-34, -98), (-28, -64)], 1.8)
    A.line([(32, -132), (32, -98), (28, -60)], 1.8)
    A.shape([(-9, -158), (-9, -178), (10, -178), (10, -158)], SKIN, w=0, smooth=False)
    _hair_back(A, 0, -190)


@prop
def girl_reading(A, c=None):
    """200x230 reading calmly, seen from the side; can sit in the boat, on books, on land"""
    A.shape([(-60, 2), (-58, -56), (-36, -108), (4, -124), (38, -96), (52, -52), (82, -18), (74, 6), (10, 12)], c or OCHRE, "cc8f33" if not c else None, 3.4)
    for p in ([(-22, -102), (-14, -56), (-28, -8)], [(10, -100), (6, -54), (28, -12)], [(34, -56), (46, -28)]):
        A.line(p, 1.8)
    A.shape(ell(26, -146, 22, 26, 24, .35), SKIN, w=2.2)
    A.line([(34, -147), (39, -145), (45, -148)], 1.6, wob=.1)
    A.shape([(46, -166), (28, -182), (2, -170), (-7, -146), (4, -126), (15, -132), (20, -150), (38, -158)], "3a2a26", "241a18", 2)
    A.shape(ell(-12, -168, 12, 11, 12), "3a2a26", w=2)
    A.shape([(62, -58), (90, -50), (118, -68), (122, -42), (92, -22), (62, -34)], RED if c != RED else TEAL, w=2.4, smooth=False)
    A.line([(90, -50), (92, -22)], 2)


@prop
def walker(A, c=None):
    """110x230 a traveller or seeker with a stick, seen from behind"""
    for x, y in [(-16, 0), (20, -6)]:
        A.limb([(x * .8, -48), (x, -22), (x, y)], 13, SKIN2)
    A.shape([(-42, -56), (-38, -130), (-24, -180), (22, -180), (38, -128), (48, -50), (8, -42)], c or "d2702f", "c85f28" if not c else None, 3.2)
    for p in ([(12, -172), (-8, -116), (-26, -66)], [(26, -140), (14, -94), (18, -54)], [(-14, -170), (-24, -120)]):
        A.line(p, 1.9)
    A.limb([(30, -150), (50, -128), (62, -138)], 11, SKIN2)
    A.line([(60, 6), (56, -100), (52, -206)], 4.6, taper=(1, .8))
    A.shape([(-8, -176), (-8, -192), (10, -192), (10, -176)], SKIN2, w=0, smooth=False)
    A.shape(ell(1, -206, 18, 21, 18), "3a2a26", "241a18", 2.6)
    A.shape(ell(3, -232, 10, 10, 12), "3a2a26", w=2.2)


@prop
def monk(A, c=None):
    """190x210 meditation, the Buddha's students, being still; seen from the front, no face"""
    A.shape([(-92, 2), (-84, -26), (-44, -42), (0, -30), (44, -42), (84, -26), (92, 2), (40, 14), (-40, 14)], c or "c9772c", "d98f3d" if not c else None, 3.2)
    A.shape([(-44, -34), (-52, -90), (-44, -128), (-14, -144), (16, -144), (44, -128), (52, -90), (44, -34), (0, -22)], c or "d98f3d", "c9772c" if not c else None, 3.2)
    A.shape([(6, -142), (30, -138), (46, -118), (34, -98), (18, -112)], SKIN, w=2)
    for p in ([(8, -140), (-14, -92), (-40, -48)], [(20, -114), (0, -72), (-18, -36)], [(-30, -126), (-38, -88)]):
        A.line(p, 1.9)
    A.shape(ell(0, -30, 26, 10, 14), SKIN, w=2.2)
    A.shape([(-9, -140), (-9, -156), (9, -156), (9, -140)], SKIN, w=0, smooth=False)
    A.shape(ell(0, -174, 22, 26, 20), SKIN, "a56e49", 2.6)
    A.line([(-12, -172), (-8, -169), (-4, -172)], 1.6, wob=.1)
    A.line([(4, -172), (8, -169), (12, -172)], 1.6, wob=.1)


@prop
def robed_man(A, c=None):
    """130x260 a teacher, philosopher or king standing, seen from behind"""
    A.shape([(-50, 0), (-46, -90), (-52, -160), (-34, -194), (-10, -204), (16, -204), (38, -192), (54, -158), (50, -86), (58, 0), (4, 8)], c or "ece0c6", "d9c8a2" if not c else None, 3.4)
    A.shape([(-34, -194), (-10, -204), (16, -204), (38, -192), (48, -140), (10, -92), (-36, -40), (-48, -70), (-20, -130)], RED if c != RED else OCHRE, "a34a35", 2.8)
    for p in ([(-16, -186), (-22, -130), (-40, -74)], [(14, -190), (4, -136), (-20, -84)], [(24, -80), (22, -40), (28, -4)], [(0, -70), (-4, -30), (0, 2)], [(42, -110), (40, -60), (46, -8)]):
        A.line(p, 1.9)
    A.shape([(-9, -200), (-9, -216), (10, -216), (10, -200)], SKIN, w=0, smooth=False)
    A.shape(ell(1, -234, 21, 25, 20), "5b4636", "4a382c", 2.6)
    for k in range(7):
        a = np.pi + k * np.pi / 6
        A.line([(1 + np.cos(a) * 12, -236 + np.sin(a) * 12), (1 + np.cos(a + .4) * 21, -236 + np.sin(a + .4) * 22)], 1.6, wob=.2)


@prop
def phone_person(A, c=None):
    """190x220 a young person bent over a phone, tired of scrolling; seen from the side"""
    A.shape([(-54, 2), (-50, -40), (-10, -52), (44, -74), (72, -60), (60, -20), (86, -4), (80, 8), (10, 10)], "4b5568", "5d6880", 3.2)
    A.line([(66, -62), (50, -28), (40, 2)], 2)
    A.shape([(-50, -30), (-62, -84), (-46, -134), (-10, -152), (22, -134), (22, -92), (2, -46)], c or SAGE, "a3b27e" if not c else None, 3.4)
    A.line([(-34, -116), (-44, -80), (-36, -42)], 1.8)
    A.limb([(6, -122), (26, -88), (58, -96)], 17, c or SAGE)
    A.shape(ell(30, -164, 21, 24, 20, .7), SKIN, w=2.2)
    A.shape([(44, -186), (22, -198), (-4, -184), (-8, -158), (6, -142), (16, -152), (22, -170), (38, -176)], "3a2a26", "241a18", 2)
    A.glow(74, -112, 50, "dfeaf2", .8)
    A.shape(ell(62, -98, 11, 9, 12), SKIN, w=2)
    A.shape([(60, -96), (74, -128), (84, -124), (70, -92)], "2f343c", w=2.2, smooth=False)


@prop
def crowd(A, c=None):
    """520x170 other people, opinions, society"""
    for x in np.linspace(-240, 240, 13):
        h, col = A.r.uniform(110, 145), c or ["8b97a6", "a59c98", "7a8494", "b3a694"][int(A.r.integers(4))]
        x += A.r.uniform(-8, 8)
        A.shape([(x - 25, 0), (x - 28, -h * .55), (x - 12, -h * .76), (x + 12, -h * .76), (x + 28, -h * .55), (x + 25, 0)], col, w=2.3)
        A.shape(ell(x, -h * .88, 13, 16, 14), col, w=2.2)
