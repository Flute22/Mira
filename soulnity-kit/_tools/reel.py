"""Reel JSON -> a 1080x1920 video with voice, soft music, and pictures that paint themselves.

    python _tools/reel.py day/book-reel.json day/book-reel.mp4 [--theme cream|sage|night] [--silent]

Also saves a cover picture next to the video (book-reel-cover.jpg). --silent makes a quick test without the voice.
"""
import argparse, json, shutil, subprocess, sys, tempfile
from pathlib import Path
import cv2
import numpy as np
import soundfile
from carousel import two_lines, wrap
from check import check
from paint import Art, hexc
from scene import THEMES, draw
from status import theme_today
from voice import RATE, settings, speak

W, H, FPS = 1080, 1920, 24
UP = 140        # how far the 1350-high picture area sits below the top of the video
TEXT_Y = 1372   # words start here; Instagram's own buttons cover the lowest part
GAP, FADE, INK, SOAK = .42, .28, .9, 1.7   # seconds


def ffmpeg():
    exe = shutil.which("ffmpeg")
    if not exe:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
    return exe


def small(a):
    return cv2.resize((np.clip(a, 0, 1) * 255).astype(np.uint8), (W, H), interpolation=cv2.INTER_AREA)


def paint(scene, paper):
    """(paint without lines, ink strength) at video size."""
    A = Art(scene.get("seed", 1), paper, W, H)
    with A.at(0, UP):
        draw(A, scene)
    ink = cv2.resize(A.ink_alpha(), (W, H), interpolation=cv2.INTER_AREA)
    return small(A.a), ink


def blur_noise(seed, sizes):
    r, out = np.random.default_rng(seed), np.zeros((H, W), np.float32)
    for sc, k in sizes:
        out += k * cv2.resize(r.standard_normal((H // sc + 3, W // sc + 3)).astype(np.float32), (W, H), interpolation=cv2.INTER_CUBIC)
    out -= out.min()
    return out / out.max()


def captions(text, ink):
    """Words as (word mask, box) so they can appear one after another."""
    size = 84 if len(text) < 58 else 74
    while size > 48 and len(wrap(text, "hand", size, 930)) * size * 1.04 > 390:
        size -= 4
    A, out, y = Art(1, "ffffff", W, 420), [], 30
    from paint import font
    f = font("hand", size)
    for ln in wrap(text, "hand", size, 930):
        x = (W - f.getlength(ln)) / 2
        for w in ln.split():
            out.append((w, x, y))
            x += f.getlength(w + " ")
        y += size * 1.04
    if y > 330:
        raise SystemExit(f"these words are too long for the screen: {text}")
    layers = []
    for w, x, y0 in out:
        A.a[:] = 1
        A.write(w, x, y0, size, "hand", "000000")
        m = cv2.resize(1 - A.a[..., 0], (W, 420), interpolation=cv2.INTER_AREA)
        ys, xs = np.flatnonzero(m.max(1) > .02), np.flatnonzero(m.max(0) > .02)
        b = (ys[0], ys[-1] + 1, xs[0], xs[-1] + 1)
        layers.append((np.clip(m[b[0]:b[1], b[2]:b[3]], 0, 1), b, len(w) + 2))
    return layers


CALM = [(146.8, 220., 293.7, 349.2), (116.5, 174.6, 293.7, 349.2), (174.6, 220., 261.6, 349.2), (130.8, 196., 261.6, 329.6)]
# the feeling of a reel: (four chords, seconds between two piano notes). "calm" is the pad alone.
MOODS = {"calm": (CALM, 0),
         "sad": ([(146.8, 220., 293.7, 349.2), (116.5, 174.6, 233.1, 293.7), (98., 196., 233.1, 293.7), (110., 164.8, 220., 329.6)], 1.3),
         "hopeful": ([(174.6, 220., 261.6, 349.2), (130.8, 196., 261.6, 329.6), (146.8, 220., 293.7, 349.2), (116.5, 174.6, 233.1, 349.2)], 1.08),
         "wonder": ([(174.6, 220., 261.6, 329.6), (196., 246.9, 293.7, 392.), (164.8, 196., 246.9, 329.6), (110., 220., 261.6, 329.6)], 1.3)}


def piano(seconds, mood, seed):
    """Slow, soft single piano notes over the pad, with a long room behind them. Made in code too."""
    chords, gap = MOODS[mood]
    n, r, out = int(seconds * RATE), np.random.default_rng(seed), np.zeros(int(seconds * RATE), np.float32)
    t = np.arange(int(4 * RATE)) / RATE
    for k in range(int((seconds - 4) / gap)):
        at = .6 + k * gap + r.uniform(0, .05)
        if k % 8 == 7:                                      # a breath now and then
            continue
        f = chords[int((at + 1.6) / 6.5) % 4][(1, 3, 2, 3, 1, 2, 3)[k % 7]] * (2 if k % 5 == 3 else 1)
        note = sum(np.sin(2 * np.pi * f * h * t) * np.exp(-t * (1.1 + .9 * h)) / h ** 1.9 for h in (1, 2, 3, 4))
        note *= np.clip(t / .012, 0, 1) * np.clip((4 - t) / .5, 0, 1) * r.uniform(.65, 1)
        i = int(at * RATE)
        out[i:i + len(note)] += note[:max(0, n - i)].astype(np.float32)
    room = r.standard_normal(int(2.4 * RATE)) * np.exp(-np.arange(int(2.4 * RATE)) / RATE * 2.6)
    size = 1 << (n + len(room)).bit_length()
    wet = np.fft.irfft(np.fft.rfft(out, size) * np.fft.rfft(room, size), size)[:n]
    out = out / np.abs(out).max() + .35 * wet / np.abs(wet).max()
    out *= np.clip((seconds - np.arange(n) / RATE) / 2.5, 0, 1)
    return (out / np.abs(out).max()).astype(np.float32)


def music(seconds, seed, mood="calm"):
    """A quiet warm chord pad made from plain sine waves, so there is no licence to worry about, and soft piano on top
    when the reel has a feeling of its own."""
    if mood not in MOODS:
        mood = "calm"
    n = int(seconds * RATE)
    t, out, r = np.arange(n) / RATE, np.zeros(n, np.float32), np.random.default_rng(seed)
    chords = MOODS[mood][0]
    step = 6.5
    for i in range(int(seconds / step) + 2):
        env = np.clip(1 - np.abs(t - (i + .5) * step + step * .25) / (step * .85), 0, 1) ** 1.4
        for f in chords[i % 4]:
            for d in (-.25, .3):
                out += (env * np.sin(2 * np.pi * (f + d) * t + r.uniform(0, 6)) * (180 / f) ** .8).astype(np.float32)
    out *= np.clip(t / 1.5, 0, 1) * np.clip((seconds - t) / 2., 0, 1)
    out /= np.abs(out).max()
    return out if mood == "calm" else .5 * out + .85 * piano(seconds, mood, seed)


def card(img, w, angle, paper):
    """A small torn-paper copy of a picture for the last scene. Returns picture and mask."""
    c = cv2.resize(img[UP + 190:UP + 1240], (w, int(w * 1050 / W)), interpolation=cv2.INTER_AREA)
    c = cv2.copyMakeBorder(c, 9, 9, 9, 9, cv2.BORDER_CONSTANT, value=(255, 253, 247))
    pad = int(w * .12)
    m = cv2.copyMakeBorder(np.full(c.shape[:2], 255, np.uint8), pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
    c = cv2.copyMakeBorder(c, pad, pad, pad, pad, cv2.BORDER_REPLICATE)
    h2, w2 = m.shape
    R = cv2.getRotationMatrix2D((w2 / 2, h2 / 2), angle, 1)
    return cv2.warpAffine(c, R, (w2, h2), flags=cv2.INTER_LINEAR), cv2.warpAffine(m, R, (w2, h2)).astype(np.float32) / 255


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("out")
    ap.add_argument("--theme", choices=list(THEMES))
    ap.add_argument("--silent", action="store_true")
    a = ap.parse_args()
    data = json.loads(Path(a.file).read_text(encoding="utf-8"))
    bad = check(data) if data.get("type") == "reel" else ["this is not a reel"]
    if bad:
        sys.exit("\n".join(bad))
    th = THEMES[a.theme or theme_today()]
    paper = th["card"] or th["paper"]      # night keeps light paper, so the paintings stay readable
    ink = hexc(THEMES["cream"]["ink"] if th["card"] else th["ink"]) * 255
    lines = data["lines"] + [{"say": data["end"]["say"], "art": "collage"}]

    # voice first: every picture lasts as long as its words
    sounds = [np.zeros(int(RATE * (len(q["say"]) / 15 + .4)), np.float32) if a.silent else speak(q.get("say_as") or q["say"]) for q in lines]
    starts, t = [], .35
    for s in sounds:
        starts.append(t)
        t += len(s) / RATE + GAP
    total = t + 2.1
    if not 10 <= total <= 89:
        sys.exit(f"the reel would be {total:.0f} seconds, keep it from 10 to 89: change the number of words")

    blank = small(Art(2, paper, W, H).a)
    shots, cur = [], None
    for q in data["lines"]:
        if q["art"] != "same":
            cur = len(shots)
            shots.append(paint(q["art"], paper))
        q["shot"] = cur
    f_ink = .62 * np.linspace(0, 1, W, dtype=np.float32)[None] + .38 * blur_noise(3, [(160, 1.), (40, .3)])
    f_soak = blur_noise(9, [(240, 1.), (90, .5), (24, .14)])
    full = [np.clip(c * (1 - i[..., None]) + ink * i[..., None], 0, 255).astype(np.uint8) for c, i in shots]

    # last scene: all the pictures together
    n = len(full)
    cols = 2 if n <= 4 else 3
    rows, w = -(-n // cols), {2: 470, 3: 335}[cols]
    cell_h, r, cards = min(w * 1.02, 1080 / -(-n // cols)), np.random.default_rng(5), []
    for i, im in enumerate(full):
        row, col = divmod(i, cols)
        in_row = min(cols, n - row * cols)
        cx = W / 2 + (col - (in_row - 1) / 2) * w * 1.06 + r.uniform(-8, 8)
        cy = 800 + (row - (rows - 1) / 2) * cell_h * 1.04 + r.uniform(-12, 12)
        cards.append((*card(im, w, r.uniform(-5, 5), paper), int(cx), int(cy)))

    cap = [captions(q["say"], ink) for q in lines]
    tmp = Path(tempfile.mkdtemp(prefix="soulnity-"))
    voice = np.zeros(int(total * RATE), np.float32)
    for s, at in zip(sounds, starts):
        i = int(at * RATE)
        voice[i:i + len(s)] += s
    soundfile.write(tmp / "voice.wav", voice, RATE)
    soundfile.write(tmp / "music.wav", music(total, 4, data.get("mood", "calm")) * .5, RATE)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    clean = ("[1:a]highpass=f=70,equalizer=f=190:t=q:w=1:g=2,equalizer=f=6800:t=q:w=1:g=-2,"
             "acompressor=threshold=-20dB:ratio=2.2:attack=12:release=180,loudnorm=I=-16:TP=-1.5,aresample=48000[v];"
             "[2:a]lowpass=f=1500,volume=-16dB,aresample=48000[m];[v][m]amix=inputs=2:normalize=0,alimiter=limit=0.95[a]")
    pipe = subprocess.Popen([ffmpeg(), "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
                             "-i", str(tmp / "voice.wav"), "-i", str(tmp / "music.wav"), "-filter_complex", clean, "-map", "0:v", "-map", "[a]",
                             "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
                             "-t", f"{total:.3f}", "-movflags", "+faststart", str(out)], stdin=subprocess.PIPE)

    def mix(under, over, m):
        return (under + (over.astype(np.float32) - under) * m[..., None])

    begin = {}   # when each picture starts, a little before its words
    for q, s in zip(data["lines"], starts):
        begin.setdefault(q["shot"], 0. if q["shot"] == 0 else s - GAP)
    col_t = starts[-1] - GAP
    try:
        for fr in range(int(total * FPS)):
            now = fr / FPS
            li = max(0, sum(s - GAP / 2 <= now for s in starts) - 1)
            if now >= col_t:
                frame, u = blank.astype(np.float32), now - col_t
                if u < FADE:
                    frame = cv2.addWeighted(full[-1], 1 - u / FADE, blank, u / FADE, 0).astype(np.float32)
                for i, (im, m, cx, cy) in enumerate(cards):
                    p = np.clip((u - FADE - i * .16) / .35, 0, 1)
                    if p > 0:
                        p = 1 - (1 - p) ** 3
                        y0, x0 = int(cy - m.shape[0] / 2 + (1 - p) * 60), int(cx - m.shape[1] / 2)
                        ya, xa, yb, xb = max(0, y0), max(0, x0), min(H, y0 + m.shape[0]), min(W, x0 + m.shape[1])
                        part, mm = im[ya - y0:yb - y0, xa - x0:xb - x0], m[ya - y0:yb - y0, xa - x0:xb - x0] * p
                        frame[ya:yb, xa:xb] = mix(frame[ya:yb, xa:xb], part, mm)
            else:
                si = max(i for i, b in begin.items() if b <= now)
                u = now - begin[si]
                old = max(0., 1 - u / FADE) if si else 0.
                u += 0 if si else .7
                if u > SOAK + .4:
                    frame = full[si]
                else:   # the old picture fades while the new one is being drawn
                    color, i_a = shots[si]
                    base = cv2.addWeighted(full[si - 1], old, blank, 1 - old, 0).astype(np.float32) if old else blank.astype(np.float32)
                    ms = np.clip((u - .3) / SOAK * 1.25 - f_soak, 0, .2) * 5
                    mi = np.clip(u / INK * 1.2 - f_ink, 0, .1) * 10 * i_a
                    frame = mix(mix(base, color, ms), np.broadcast_to(ink, blank.shape).astype(np.float32), mi)
                end = min([b for b in begin.values() if b > begin[si]] + [col_t])
                z = 1 + .035 * (now - begin[si]) / max(.1, end - begin[si])   # slow move closer
                frame = cv2.warpAffine(np.clip(frame, 0, 255).astype(np.uint8), np.float32([[z, 0, W / 2 * (1 - z)], [0, z, 850 * (1 - z)]]), (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
                frame = frame.astype(np.float32)
            # words appear as they are spoken
            at, dur, done = starts[li], len(sounds[li]) / RATE, 0
            all_c = sum(c for *_, c in cap[li])
            for m, (y0, y1, x0, x1), c in cap[li]:
                p = np.clip((now - at - dur * .94 * done / all_c + .12) / .16, 0, 1)
                done += c
                if p > 0:
                    sl = (slice(TEXT_Y + y0, TEXT_Y + y1), slice(x0, x1))
                    frame[sl] = mix(frame[sl], np.broadcast_to(ink, (*m.shape, 3)), m * p)
            pipe.stdin.write(np.clip(frame, 0, 255).astype(np.uint8).tobytes())
    finally:
        pipe.stdin.close()
        code = pipe.wait()
        shutil.rmtree(tmp, ignore_errors=True)
    if code:
        sys.exit("ffmpeg could not finish the video")

    A = Art(2, paper, W, H)   # cover picture for the profile grid (the grid shows the middle part)
    with A.at(0, 330):
        draw(A, data["lines"][0]["art"])
    A.flush(THEMES["cream"]["ink"] if th["card"] else th["ink"])
    y = 330
    size = two_lines(data["cover_title"], "title", 96, 900)
    for ln in wrap(data["cover_title"], "title", size, 900):
        A.write(ln, W / 2, y, size, "title", THEMES["cream"]["ink"], "ma")
        y += size * 1.16
    A.image().save(out.with_name(out.stem + "-cover.jpg"))
    print(f"{total:.0f} seconds -> {out}")


if __name__ == "__main__":
    main()
