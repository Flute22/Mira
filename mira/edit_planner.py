"""Decides what to cut from the speech: fillers, stutters, restarts and over-long pauses.

Works on the transcript of what was REALLY said (speech_analyzer). Every finding becomes a Decision with a
confidence. Only decisions that are confident enough for the chosen level are applied; the unsure ones are kept
in the video and listed for a human to look at. Meaningful repetition ("very, very", "no, no, no") is kept.

Levels: conservative (hesitation sounds and clear stutters only), balanced (default: plus discourse fillers,
repeated words and phrases, restarts, long pauses), aggressive (plus hedges, abandoned fragments, short pauses).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from .speech_analyzer import Transcript

LEVELS = ("conservative", "balanced", "aggressive")
NEVER = 1.01                       # a threshold nothing reaches: that kind is only ever reviewed
REVIEW_FLOOR = 0.40                # below this a finding is recorded as "keep"
THRESHOLD = {
    "conservative": {"hesitation": .85, "stutter": .85, "discourse": NEVER, "repeat": NEVER, "false_start": NEVER,
                     "hedge": NEVER, "abandoned": NEVER, "hesit_sound": NEVER},
    "balanced": {"hesitation": .70, "stutter": .70, "discourse": .70, "repeat": .75, "false_start": .75,
                 "hedge": NEVER, "abandoned": NEVER, "hesit_sound": NEVER},
    "aggressive": {"hesitation": .50, "stutter": .50, "discourse": .50, "repeat": .50, "false_start": .50,
                   "hedge": .50, "abandoned": .50, "hesit_sound": .50},
}
PAUSES = {   # longest pause kept as it is, and what a longer one is shortened to (seconds)
    "conservative": (1.20, 0.70), "balanced": (0.80, 0.45), "aggressive": (0.50, 0.30)}
PAUSE_KIND = {"sentence": 1.25, "clause": 1.0, "mid": 0.8}      # a pause between sentences may be longer
KEEP_AIR = 0.12                    # natural silence kept on each side of a removed word
LEAD, TAIL = 0.25, 0.40            # silence kept before the first and after the last word

HESITATION = {"um": .95, "uh": .95, "uhm": .95, "umm": .95, "uhh": .95, "er": .9, "erm": .9, "hmm": .85,
              "hm": .8, "mm": .8, "mmm": .8, "em": .8, "eh": .7, "ah": .7, "ahh": .7}
HEDGES = {"actually", "basically", "literally", "honestly", "obviously", "essentially", "seriously"}
OPENERS = {"so", "well", "right", "okay", "ok", "anyway", "alright"}
LIKE_MEANING_BEFORE = {"would", "'d", "feel", "felt", "look", "looks", "looked", "sound", "sounds", "seem", "seems",
                       "taste", "tastes", "smell", "i", "we", "you", "they", "people", "don't", "do", "did",
                       "didn't", "to", "not", "much", "more", "something", "anything", "nothing", "what", "just",
                       "just", "who", "never", "really", "also", "will", "can", "could", "might", "may"}
FUNCTION = {"the", "a", "an", "i", "we", "you", "he", "she", "it", "they", "to", "of", "in", "on", "at", "and",
            "or", "but", "is", "are", "was", "were", "be", "that", "this", "my", "our", "your", "for", "with",
            "as", "so", "if", "then", "there", "its", "his", "her", "their", "by", "from", "have", "has"}
GRAMMAR_DOUBLES = {"that", "had"}              # "that that" and "had had" can be correct English
EMPHASIS = {"very", "really", "so", "no", "yes", "more", "much", "many", "big", "long", "far", "never", "always",
            "again", "too", "hard", "fast", "little", "bit", "ha", "wow", "please", "go", "come", "wait", "stop",
            "now", "here", "there", "one", "ever", "just"}


@dataclass
class Decision:
    id: int
    kind: str
    start: float
    end: float
    text: str
    confidence: float
    suggested: str                 # remove | keep | review
    reason: str
    words: list[int] = field(default_factory=list)
    applied: bool = False
    cut: list[tuple[float, float]] = field(default_factory=list)      # the real removed ranges after snapping

    @property
    def outcome(self) -> str:
        if self.applied:
            return "removed " + ", ".join(f"{a:.2f}-{b:.2f}s" for a, b in self.cut)
        return {"review": "kept in the video; needs a human look", "keep": "kept (meaning or emphasis)"}.get(
            self.suggested, "kept")


@dataclass
class EditPlan:
    level: str
    decisions: list[Decision]
    keep: list[tuple[float, float]]               # source ranges that stay, in order
    duration: float
    natural_pauses_kept: int = 0

    @property
    def removed_seconds(self) -> float:
        return round(self.duration - sum(b - a for a, b in self.keep), 3)

    @property
    def review(self) -> list[Decision]:
        return [d for d in self.decisions if d.suggested == "review" and not d.applied]

    def report(self) -> dict[str, Any]:
        """The edit decision report: original timestamp, issue, suggested action, confidence, applied edit."""
        rows = [{"id": d.id, "original_start": round(d.start, 3), "original_end": round(d.end, 3), "issue": d.kind,
                 "text": d.text, "suggested_action": d.suggested, "confidence": round(d.confidence, 2),
                 "applied": d.applied, "applied_edit": d.outcome, "reason": d.reason} for d in self.decisions]
        return {"level": self.level, "original_seconds": round(self.duration, 3),
                "edited_seconds": round(self.duration - self.removed_seconds, 3),
                "removed_seconds": self.removed_seconds, "applied": sum(d.applied for d in self.decisions),
                "needs_review": len(self.review), "natural_pauses_kept": self.natural_pauses_kept,
                "keep_ranges": [[round(a, 3), round(b, 3)] for a, b in self.keep], "decisions": rows}


# ------------------------------------------------------------------ finding things to cut

class _Finder:
    def __init__(self, tr: Transcript, level: str, protect: set[str]):
        self.tr, self.level, self.protect = tr, level, protect
        self.found: list[Decision] = []
        self.flagged: set[int] = set()

    def add(self, kind: str, words: list[int], conf: float, reason: str, suggested: str | None = None,
            span: tuple[float, float] | None = None, text: str | None = None) -> Decision:
        w = self.tr.words
        probs = [w[i].prob for i in words if w[i].prob is not None]
        if probs and sum(probs) / len(probs) < 0.5 and kind not in ("hesitation", "stutter"):
            conf = max(0.0, conf - 0.15)
            reason += " (the recogniser was unsure of these words)"
        if suggested is None:
            need = THRESHOLD[self.level][kind]
            suggested = "remove" if conf >= need else "review" if conf >= REVIEW_FLOOR else "keep"
        a, b = span or (w[words[0]].start, w[words[-1]].end)
        d = Decision(len(self.found) + 1, kind, a, b, text if text is not None else self.tr.text(words[0], words[-1] + 1),
                     round(conf, 2), suggested, reason, list(words))
        self.found.append(d)
        if suggested == "remove":
            self.flagged.update(words)
        return d

    # --- helpers
    def gap_before(self, i: int) -> float:
        w = self.tr.words
        return w[i].start - (w[i - 1].end if i else 0.0)

    def gap_after(self, i: int) -> float:
        w = self.tr.words
        return (w[i + 1].start if i + 1 < len(w) else self.tr.duration) - w[i].end

    def flanked(self, i: int, j: int | None = None) -> bool:
        """Words i..j set apart by a comma or a pause: how a filler sounds."""
        w, j = self.tr.words, i if j is None else j
        before = i == 0 or bool(w[i - 1].punct_after) or self.gap_before(i) >= 0.2
        after = bool(w[j].punct_after) or self.gap_after(j) >= 0.2 or j + 1 == len(w)
        return before and after or (bool(w[j].punct_after) and (i == 0 or self.gap_before(i) >= 0.12))

    # --- fillers
    def fillers(self) -> None:
        w, n = self.tr.words, len(self.tr.words)
        for i, word in enumerate(w):
            t = word.norm
            nxt = w[i + 1].norm if i + 1 < n else ""
            prv = w[i - 1].norm if i else ""
            if t in HESITATION:
                self.add("hesitation", [i], HESITATION[t], f'hesitation sound "{t}"')
            elif t == "you" and nxt == "know" and prv not in ("do", "did", "if", "would", "don't", "as", "and", "i"):
                if self.flanked(i, i + 1):
                    self.add("discourse", [i, i + 1], 0.8, 'filler phrase "you know" set apart by pauses')
                else:
                    self.add("discourse", [i, i + 1], 0.30, '"you know" may carry meaning here')
            elif t == "i" and nxt == "mean" and (i == 0 or w[i - 1].punct_after or self.gap_before(i) >= 0.2):
                self.add("discourse", [i, i + 1], 0.72 if w[i + 1].punct_after else 0.5, 'filler phrase "I mean"')
            elif t == "like":
                if self.flanked(i):
                    self.add("discourse", [i], 0.8, '"like" set apart by commas or pauses (filler, not a comparison)')
                elif prv in LIKE_MEANING_BEFORE:
                    self.add("discourse", [i], 0.10, '"like" is a verb or comparison here')
                else:
                    self.add("discourse", [i], 0.45, '"like" may be a filler')
            elif t in HEDGES:
                conf = 0.55 if self.flanked(i) else 0.25
                self.add("hedge", [i], conf, f'"{t}" is often an unnecessary hedge (can also carry contrast)')
            elif t in OPENERS and (i == 0 or w[i - 1].text.rstrip("\"')").endswith((".", "?", "!"))) \
                    and (w[i].punct_after or self.gap_after(i) >= 0.25):
                self.add("hedge", [i], 0.55, f'sentence-opening "{t}" followed by a pause')

    # --- hesitations nobody wrote down
    def silent_hesitations(self) -> None:
        for p in self.tr.pauses:
            if p.hesitation:
                a, b = p.hesitation
                self.add("hesit_sound", [], 0.6, "a voiced sound in a gap that the transcript has no word for",
                         span=(a, b), text="[hesitation sound]")

    # --- repetition, restarts
    def repeats(self) -> None:
        w = self.tr.words
        clean = [i for i in range(len(w)) if i not in self.flagged]
        used: set[int] = set()
        p = 0
        while p < len(clean):
            hit = False
            for n in (5, 4, 3, 2, 1):
                a, b = clean[p:p + n], clean[p + n:p + 2 * n]
                if len(a) < n or len(b) < n or used & set(a):
                    continue
                if [w[i].norm for i in a] != [w[i].norm for i in b] or not w[a[0]].norm:
                    continue
                if w[a[-1]].text.rstrip("\"')").endswith((".", "?", "!")):     # a new sentence, not a stutter
                    continue
                gap = w[b[0]].start - w[a[-1]].end
                if gap > 1.2:
                    continue
                self._repeat(a, b, gap, clean)
                used.update(a)
                hit = True
                p += n
                break
            if not hit:
                p += 1
        for i, word in enumerate(w):               # "th- the": a broken-off start of the next word
            if word.text.endswith("-") and len(word.norm) <= 3 and i + 1 < len(w) and w[i + 1].norm.startswith(word.norm):
                if i not in self.flagged:
                    self.add("stutter", [i], 0.9, "word broken off and said again")

    def _repeat(self, a: list[int], b: list[int], gap: float, clean: list[int]) -> None:
        w = self.tr.words
        run = a
        norm = [w[i].norm for i in a]
        if len(a) == 1:
            t = norm[0]
            nn = clean.index(b[0]) + 1
            third = clean[nn] if nn < len(clean) else None
            triple = third is not None and w[third].norm == t
            if t in EMPHASIS or triple and w[a[0]].punct_after:
                self.add("repeat", a, 0.15, f'"{t}" repeated for emphasis', suggested="keep")
                return
            if t in GRAMMAR_DOUBLES:
                self.add("repeat", a, 0.20, f'"{t} {t}" can be correct grammar', suggested="keep")
                return
            if t in FUNCTION:
                self.add("stutter", run, 0.9 if gap < 0.5 else 0.7, f'"{t}" said twice in a row (stutter)')
                return
            self.add("repeat", run, 0.78 if gap < 0.5 else 0.6, f'"{t}" said twice; the second take stays')
            return
        conf = 0.85 if gap < 0.6 else 0.7
        d = self.add("false_start", run, conf, f'phrase "{" ".join(norm)}" restarted; the second take stays')
        if d.suggested == "remove" and any(any(ch.isdigit() for ch in w[i].text) or w[i].norm in self.protect
                                           for i in run):
            d.suggested, d.reason = "review", d.reason + " (contains a number or name)"
            self.flagged.difference_update(run)

    def abandoned(self) -> None:
        w = self.tr.words
        for n, (a, b) in enumerate(self.tr.sentences[:-1]):
            last = w[b].text
            if b - a + 1 <= 5 and last.endswith(("-", "—", "–", "...", "…")) and not self.flagged.intersection(range(a, b + 1)):
                c, d = self.tr.sentences[n + 1]
                nxt = {w[i].norm for i in range(c, min(d + 1, c + 6))}
                mine = {w[i].norm for i in range(a, b + 1)} - FUNCTION
                shared = bool(mine & nxt) or w[a].norm == w[c].norm
                self.add("abandoned", list(range(a, b + 1)), 0.7 if shared else 0.5,
                         "sentence dropped halfway" + (" and started again" if shared else ""))

    def run(self) -> list[Decision]:
        self.fillers()
        self.repeats()
        self.abandoned()
        self.silent_hesitations()
        return self.found


# ------------------------------------------------------------------ turning decisions into cuts

def _subtract(spans: list[tuple[float, float]], holes: list[tuple[float, float]]) -> list[tuple[float, float]]:
    for ha, hb in sorted(holes):
        nxt = []
        for a, b in spans:
            if hb <= a or ha >= b:
                nxt.append((a, b))
                continue
            if ha - a > 0.005:
                nxt.append((a, ha))
            if b - hb > 0.005:
                nxt.append((hb, b))
        spans = nxt
    return spans


def _snap(rms: Any, t: float, lo: float, hi: float, reach: float = 0.03) -> float:
    """Move a cut to the quietest instant within `reach` seconds, never outside [lo, hi]."""
    if rms is None or hi <= lo:
        return min(max(t, lo), hi)
    a, b = int(max(lo, t - reach) * 100), int(min(hi, t + reach) * 100) + 1
    a, b = max(a, 0), min(b, len(rms))
    if b - a < 2:
        return min(max(t, lo), hi)
    k = a + int(rms[a:b].argmin())
    return min(max(k / 100, lo), hi)


def _gap_cut(tr: Transcript, i: int, j: int) -> tuple[float, float]:
    """The range to remove for words i..j: the words and most of the silence around them, keeping a little air."""
    w = tr.words
    prev_end = w[i - 1].end if i else 0.0
    next_start = w[j + 1].start if j + 1 < len(w) else tr.duration
    before, after = w[i].start - prev_end, next_start - w[j].end
    a = prev_end + (min(KEEP_AIR, before) if before >= 0.06 else before / 2)
    b = next_start - (min(KEEP_AIR, after) if after >= 0.06 else after / 2)
    return a, b


def plan(tr: Transcript, level: str = "balanced", protect: set[str] | None = None) -> EditPlan:
    if level not in LEVELS:
        raise ValueError(f"The editing level must be one of: {', '.join(LEVELS)}")
    finder = _Finder(tr, level, protect or set())
    decisions = finder.run()
    w, rms = tr.words, tr.rms
    removals: list[tuple[float, float]] = []

    for d in decisions:                                       # words and sounds to remove
        if d.suggested != "remove":
            continue
        if d.words:
            runs: list[list[int]] = [[d.words[0]]]
            for i in d.words[1:]:
                if i == runs[-1][-1] + 1:
                    runs[-1].append(i)
                else:
                    runs.append([i])
            cuts = [_gap_cut(tr, r[0], r[-1]) for r in runs]
        else:
            cuts = [(d.start - 0.02, d.end + 0.02)]
        d.cut = [(round(a, 3), round(b, 3)) for a, b in cuts if b - a >= 0.05]
        d.applied = bool(d.cut)
        removals += d.cut

    max_pause, target = PAUSES[level]                       # long pauses are shortened, natural ones stay
    natural = 0
    for p in tr.pauses:
        if p.kind == "edge":
            if p.after == -1 and p.length > LEAD + 0.15:
                removals.append((0.0, p.end - LEAD))
            elif p.after != -1 and p.length > TAIL + 0.15:
                removals.append((p.start + TAIL, tr.duration))
            continue
        mult = PAUSE_KIND[p.kind]
        if p.length <= max_pause * mult:
            natural += p.length >= 0.25
            continue
        keep_len = target * mult
        a, b = p.start + keep_len * 0.45, p.end - keep_len * 0.55
        holes = [(p.breath[0] - 0.05, p.breath[1] + 0.05)] if p.breath and level != "aggressive" else []
        for ra, rb in _subtract([(a, b)], holes):
            if rb - ra >= 0.1:
                dec = Decision(len(decisions) + 1, "pause", ra, rb, f"{p.length:.2f}s {p.kind} pause", 0.95, "remove",
                               f"pause longer than {max_pause * mult:.2f}s shortened to about {keep_len:.2f}s",
                               applied=True, cut=[(round(ra, 3), round(rb, 3))])
                decisions.append(dec)
                removals.append((ra, rb))

    # Never cut into a word that stays: words only leave through a decision about that word.
    gone = {i for d in decisions if d.applied for i in d.words}
    safe = [(max(0.0, w[i].start), w[i].end) for i in range(len(w)) if i not in gone]
    merged: list[tuple[float, float]] = []
    for a, b in sorted(removals):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    cuts = []
    for a, b in merged:
        for pa, pb in _subtract([(a, b)], safe):
            sa = _snap(rms, pa, pa - 0.03, pa + 0.03) if pa > 0 else pa
            sb = _snap(rms, pb, pb - 0.03, pb + 0.03) if pb < tr.duration else pb
            for xa, xb in _subtract([(sa, sb)], safe):             # snapping must not touch a kept word either
                if xb - xa >= 0.05:
                    cuts.append((xa, xb))
    keep = _subtract([(0.0, tr.duration)], cuts)
    keep = [(a, b) for a, b in keep if b - a >= 0.08]
    for d in decisions:                                      # the real ranges, after snapping
        if d.applied:
            d.cut = [(round(max(a, ca), 3), round(min(b, cb), 3)) for a, b in d.cut for ca, cb in cuts
                     if ca < b and cb > a]
            d.applied = bool(d.cut)
    decisions.sort(key=lambda d: d.start)
    for n, d in enumerate(decisions, 1):
        d.id = n
    return EditPlan(level, decisions, keep or [(0.0, tr.duration)], tr.duration, natural)


def words_kept(tr: Transcript, ep: EditPlan) -> list[int]:
    """Indexes of words that are fully inside the kept ranges (what the finished video still says)."""
    out = []
    for w in tr.words:
        if any(a - 0.001 <= w.start and w.end <= b + 0.001 for a, b in ep.keep):
            out.append(w.idx)
    return out
