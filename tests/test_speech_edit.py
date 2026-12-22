"""Phase 2: what was said -> what to cut. Transcripts are written by hand, so no speech model is needed."""
from __future__ import annotations

import pytest

from mira import edit_planner as ep
from mira import speech_analyzer as sa


def say(text: str, gap: float = 0.08, start: float = 0.5, pauses: dict[int, float] | None = None,
        dur: float = 0.3) -> list[tuple]:
    """'um' 0.5 s... : words one after another; pauses[i] adds silence after word i."""
    out, t = [], start
    for i, w in enumerate(text.split()):
        out.append((round(t, 3), round(t + dur, 3), w, 0.95))
        t += dur + gap + (pauses or {}).get(i, 0.0)
    return out


def tr_of(text: str, **kw) -> sa.Transcript:
    raw = say(text, **kw)
    return sa.build(raw, raw[-1][1] + 0.6, "english")


def issues(plan, applied=None):
    return [(d.kind, d.text) for d in plan.decisions if (applied is None or d.applied == applied)]


def test_many_fillers_removed_and_meaning_kept():
    tr = tr_of("So um today uh I want to, you know, talk about um the new telescope, uh really")
    plan = ep.plan(tr, "balanced")
    removed = {d.text.lower().strip(",") for d in plan.decisions if d.applied}
    assert {"um", "uh", "you know"} <= {r.strip(",") for r in removed}
    kept = [tr.words[i].norm for i in ep.words_kept(tr, plan)]
    for word in ("today", "want", "talk", "about", "new", "telescope", "really"):
        assert word in kept
    assert "um" not in kept and "uh" not in kept


def test_accidental_repeats_are_removed_but_emphasis_is_kept():
    tr = tr_of("We went to the the shop and it was very very big and I said no, no, no")
    plan = ep.plan(tr, "balanced")
    applied = issues(plan, True)
    assert ("stutter", "the") in applied
    kept = [tr.words[i].norm for i in ep.words_kept(tr, plan)]
    assert kept.count("very") == 2 and kept.count("no") == 3
    assert any(d.kind == "repeat" and d.suggested == "keep" for d in plan.decisions)


def test_restart_phrase_keeps_second_take():
    tr = tr_of("We went to the uh we went to the store yesterday")
    plan = ep.plan(tr, "balanced")
    kept = " ".join(tr.words[i].norm for i in ep.words_kept(tr, plan))
    assert kept == "we went to the store yesterday"


def test_conservative_reviews_what_balanced_removes():
    tr = tr_of("It is the new design, you know, and it was a really good one actually")
    cons, bal = ep.plan(tr, "conservative"), ep.plan(tr, "balanced")
    assert not any(d.applied for d in cons.decisions)
    assert any(d.applied and d.kind == "discourse" for d in bal.decisions)
    assert cons.review                      # uncertain cases wait for a human, they are not deleted


def test_aggressive_removes_hedges_balanced_does_not():
    tr = tr_of("Well, this is, basically, a very good plan for the team")
    assert not any(d.applied and d.kind == "hedge" for d in ep.plan(tr, "balanced").decisions)
    assert any(d.applied and d.kind == "hedge" for d in ep.plan(tr, "aggressive").decisions)


def test_like_as_verb_is_kept_but_filler_like_is_cut():
    tr = tr_of("I like the camera but it was, like, huge")
    plan = ep.plan(tr, "balanced")
    kept = [tr.words[i].norm for i in ep.words_kept(tr, plan)]
    assert kept.count("like") == 1 and kept[1] == "like"


def test_long_pause_shortened_natural_pause_preserved():
    # 2.0 s thinking pause inside a sentence, 0.5 s natural pause after a sentence
    raw = say("The telescope sees far. It was built in space by many teams", pauses={3: 0.5 - 0.08, 6: 2.0})
    tr = sa.build(raw, raw[-1][1] + 0.6, "english")
    plan = ep.plan(tr, "balanced")
    kinds = [d for d in plan.decisions if d.kind == "pause"]
    assert len(kinds) == 1 and kinds[0].start > raw[6][1] and kinds[0].end < raw[7][0]
    assert plan.natural_pauses_kept >= 1
    assert plan.removed_seconds >= 1.0


def test_no_word_is_ever_cut_through():
    tr = tr_of("So um I think uh the the plan is, you know, to go go to the the moon and and back", gap=0.03)
    for level in ep.LEVELS:
        plan = ep.plan(tr, level)
        gone = {i for d in plan.decisions if d.applied for i in d.words}
        for w in tr.words:
            if w.idx in gone:
                continue
            assert any(a <= w.start + 1e-6 and w.end <= b + 1e-6 for a, b in plan.keep), (level, w)


def test_abandoned_sentence_is_reviewed_not_deleted_in_balanced():
    tr = tr_of("I was going to- I was going to tell you about the launch tomorrow", pauses={3: 0.6})
    plan = ep.plan(tr, "balanced")
    kept = " ".join(tr.words[i].norm for i in ep.words_kept(tr, plan))
    assert kept.endswith("i was going to tell you about the launch tomorrow")


def test_hesitation_sound_nobody_wrote_down(tmp_path):
    np = pytest.importorskip("numpy")
    sr = 16000
    t = np.arange(sr * 3) / sr
    speech = np.where(((t < 0.8) | ((t > 1.9) & (t < 2.7))), 0.3 * np.sin(2 * np.pi * 150 * t), 0.0005)
    humm = (t > 1.1) & (t < 1.5)                          # voiced, but no word for it
    sound = (speech + np.where(humm, 0.12 * np.sin(2 * np.pi * 140 * t), 0)).astype(np.float32)
    raw = [(0.1, 0.7, "hello", .9), (2.0, 2.6, "there", .9)]
    tr = sa.build(raw, 3.0, "english", sound)
    assert tr.pauses[1].hesitation and 1.0 < tr.pauses[1].hesitation[0] < 1.3
    bal, agg = ep.plan(tr, "balanced"), ep.plan(tr, "aggressive")
    assert any(d.kind == "hesit_sound" and d.suggested == "review" for d in bal.decisions)
    assert any(d.kind == "hesit_sound" and d.applied for d in agg.decisions)


def test_report_has_every_field_the_user_asked_for():
    tr = tr_of("Um hello there")
    rep = ep.plan(tr, "balanced").report()
    row = rep["decisions"][0]
    assert {"original_start", "original_end", "issue", "suggested_action", "confidence", "applied_edit"} <= set(row)
    assert rep["level"] == "balanced" and rep["edited_seconds"] < rep["original_seconds"]


def test_unknown_level_is_refused():
    with pytest.raises(ValueError):
        ep.plan(tr_of("hello there"), "extreme")
