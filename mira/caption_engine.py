"""Captions from the words that were really spoken, at the times they were spoken.

Input is the list of surviving words with their times on the finished video (timeline_engine.map_words), so a
removed "um" never gets a caption and a cut never throws the text out of step. Words are never spread evenly
over the video. Lines break at sentences and commas, stay readable (length, reading speed), keep inside the safe
margins, and move out of the way of pictures and labels. Writes SRT, VTT and ASS (burned in by FFmpeg).
If there is no transcript, `from_script` makes an estimate that is clearly marked as needing review.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import speech

STYLE = {   # chars per line, lines, longest cue (s), font height / frame height, bottom margin / frame height
    "SHORT": {"chars": 20, "lines": 2, "max_s": 3.2, "font": 0.034, "margin": 0.20, "karaoke": True},
    "DOCUMENTARY": {"chars": 42, "lines": 2, "max_s": 6.0, "font": 0.046, "margin": 0.07, "karaoke": False},
}
MAX_CPS = 20.0                       # reading speed: characters per second
MIN_SECONDS, LEAD, HOLD = 0.8, 0.04, 0.20


@dataclass
class Cue:
    start: float
    end: float
    words: list[tuple[float, float, str]]
    estimated: bool = False
    position: str = "bottom"                       # bottom | top
    lines: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(w for _, _, w in self.words)

    @property
    def cps(self) -> float:
        return len(self.text) / max(self.end - self.start, 0.01)


def _wrap(text: str, chars: int, lines: int) -> list[str]:
    if len(text) <= chars:
        return [text]
    words, best = text.split(), None
    for i in range(1, len(words)):
        a, b = " ".join(words[:i]), " ".join(words[i:])
        cost = abs(len(a) - len(b)) + max(0, len(a) - chars) * 5 + max(0, len(b) - chars) * 5
        if best is None or cost < best[0]:
            best = (cost, [a, b])
    return best[1] if best and lines > 1 else [text]


def build(mapped: list[tuple[Any, float, float]], profile: str = "SHORT", duration: float | None = None) -> list[Cue]:
    """mapped: [(word, start, end)] on the finished video's clock; word has .text. Returns readable cues."""
    st = STYLE[profile]
    limit = st["chars"] * st["lines"]
    groups: list[list[tuple[float, float, str]]] = [[]]
    for w, a, b in mapped:
        cur = groups[-1]
        text = w.text
        if cur:
            prev = cur[-1][2]
            too_long = len(" ".join(x[2] for x in cur)) + 1 + len(text) > limit
            too_slow = b - cur[0][0] > st["max_s"]
            gap = a - cur[-1][1] > 0.55
            ended = prev.rstrip("\"')").endswith((".", "?", "!", "…"))
            comma = prev.endswith((",", ";", ":")) and len(cur) >= 3 and len(" ".join(x[2] for x in cur)) > limit * 0.55
            if too_long or too_slow or gap or ended or comma:
                groups.append([])
        groups[-1].append((a, b, text))
    cues = [Cue(g[0][0], g[-1][1], g) for g in groups if g]
    for n, c in enumerate(cues):                  # timing: a little lead and hold, never into the next cue
        nxt = cues[n + 1].words[0][0] if n + 1 < len(cues) else (duration or c.end + 1)
        prev_end = cues[n - 1].end if n else 0.0
        c.start = max(prev_end, c.words[0][0] - LEAD)
        c.end = min(max(c.words[-1][1] + HOLD, c.start + MIN_SECONDS, c.start + len(c.text) / MAX_CPS), nxt - 0.02)
        c.end = max(c.end, c.words[-1][1])
        c.lines = _wrap(c.text, st["chars"], st["lines"])
    return cues


def from_script(narration: list[str], seconds: float, size: int = 5) -> list[Cue]:
    """ESTIMATE only: the approved script spread over the video. Used when nothing could be transcribed.
    Every cue is marked estimated; the caller must say that these captions need review."""
    words = " ".join(narration).split()
    if not words or seconds <= 0:
        return []
    per, cues = seconds / len(words), []
    for i in range(0, len(words), size):
        chunk = words[i:i + size]
        ws = [((i + j) * per, (i + j + 1) * per, w) for j, w in enumerate(chunk)]
        cues.append(Cue(ws[0][0], ws[-1][1], ws, estimated=True, lines=[" ".join(chunk)]))
    return cues


# ------------------------------------------------------------------ placement

def _rect_hits(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def place(cues: list[Cue], size: tuple[int, int], profile: str, avoid: list[tuple[float, float, tuple]]) -> int:
    """Move a cue to the top when a picture or label would sit under it. Returns how many could not be kept clear."""
    W, H = size
    st = STYLE[profile]
    box_h = st["font"] * H * 1.35 * st["lines"]
    bottom = (0.08 * W, H - st["margin"] * H - box_h, 0.84 * W, box_h)
    top = (0.08 * W, 0.07 * H, 0.84 * W, box_h)
    unresolved = 0
    for c in cues:
        zones = [r for a, b, r in avoid if a < c.end and b > c.start]
        if not any(_rect_hits(bottom, r) for r in zones):
            c.position = "bottom"
        elif not any(_rect_hits(top, r) for r in zones):
            c.position = "top"
        else:
            unresolved += 1
    return unresolved


# ------------------------------------------------------------------ files

def _clock(t: float, sep: str) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02}{sep}{ms:03}"


def to_srt(cues: list[Cue], note: str = "") -> str:
    out = []
    for n, c in enumerate(cues, 1):
        out += [str(n), f"{_clock(c.start, ',')} --> {_clock(c.end, ',')}", ("[estimated] " if c.estimated else "") +
                "\n".join(c.lines or [c.text]), ""]
    return "\n".join(out)


def to_vtt(cues: list[Cue]) -> str:
    out = ["WEBVTT", ""]
    for c in cues:
        out += [f"{_clock(c.start, '.')} --> {_clock(c.end, '.')}", "\n".join(c.lines or [c.text]), ""]
    return "\n".join(out)


def _ass_clock(t: float) -> str:
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360_000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02}:{s:02}.{cs:02}"


def _esc(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")")


def to_ass(cues: list[Cue], size: tuple[int, int], profile: str, labels: list[dict] | None = None,
           font: str = "Arial") -> str:
    """ASS subtitles (burned in with FFmpeg's `ass` filter). `labels`: [{start, end, text, x, y}] small tags
    such as 'ARCHIVAL FOOTAGE - NASA' drawn with the same engine."""
    W, H = size
    st = STYLE[profile]
    fs = round(H * st["font"])
    mv = round(H * st["margin"])
    side = round(W * 0.08)
    head = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "WrapStyle: 2",
        "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, "
        "MarginR, MarginV, Encoding",
        f"Style: Caption,{font},{fs},&H0000E1FF,&H00FFFFFF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,{max(3, fs // 14)},1,2,{side},{side},{mv},1",
        f"Style: CaptionTop,{font},{fs},&H0000E1FF,&H00FFFFFF,&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,{max(3, fs // 14)},1,8,{side},{side},{round(H * 0.07)},1",
        f"Style: Label,{font},{round(fs * 0.5)},&H00FFFFFF,&H00FFFFFF,&H00000000,&HA0000000,1,0,0,0,100,100,0,0,3,2,0,7,{side // 2},{side // 2},{side // 2},1",
        "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    body = []
    for c in cues:
        style = "CaptionTop" if c.position == "top" else "Caption"
        if st["karaoke"] and not c.estimated:
            parts, total = [], c.start
            for a, b, w in c.words:                 # each word lights up as it is said
                lead = max(a - total, 0)
                length = max(b - max(a, total), 0.02)
                parts.append(f"{{\\k{round((lead + length) * 100)}}}{_esc(w)}")
                total = max(a, total) + length
            text = ""
            # wrap at the same place as the plain lines
            first = len(c.lines[0].split()) if len(c.lines) > 1 else None
            for n, p in enumerate(parts):
                text += ("\\N" if first is not None and n == first else " " if n else "") + p
        else:
            text = "\\N".join(_esc(x) for x in (c.lines or [c.text]))
        body.append(f"Dialogue: 0,{_ass_clock(c.start)},{_ass_clock(c.end)},{style},,0,0,0,,{text}")
    for lab in labels or []:
        body.append(f"Dialogue: 1,{_ass_clock(lab['start'])},{_ass_clock(lab['end'])},Label,,0,0,0,,"
                    f"{{\\pos({int(lab['x'])},{int(lab['y'])})}}{_esc(lab['text'])}")
    return "\n".join(head + body) + "\n"


def legacy(cues: list[Cue]) -> list[tuple[float, float, str]]:
    """The (start, end, text) lines the rest of Mira's video code expects (text remembers each word's time)."""
    return [speech.line([(a, b, w) for a, b, w in c.words]) if not c.estimated else (c.start, c.end, c.text)
            for c in cues]
