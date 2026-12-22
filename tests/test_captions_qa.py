"""Caption engine (sync, readability, placement, formats, fallback) and editorial QA."""
from __future__ import annotations

from mira import caption_engine as ce, editorial_qa as eq
from mira.speech_analyzer import Word
from mira.timeline_engine import Timeline


def mapped(text: str, step: float = 0.4, t0: float = 0.5):
    out, t = [], t0
    for i, w in enumerate(text.split()):
        out.append((Word(i, t, t + step * 0.8, w), t, t + step * 0.8))
        t += step
    return out


TEXT = "The James Webb Space Telescope looks at the oldest galaxies ever seen. It sees infrared light that we cannot."


def test_cues_follow_the_words_and_stay_readable():
    for profile in ("SHORT", "DOCUMENTARY"):
        m = mapped(TEXT)
        cues = ce.build(m, profile, 10.0)
        assert " ".join(c.text for c in cues).split() == TEXT.split()          # nothing lost, nothing invented
        st = ce.STYLE[profile]
        for c in cues:
            assert c.start <= c.words[0][0] + 0.001 and c.end >= c.words[-1][1] - 0.001
            assert len(c.lines) <= st["lines"] and all(len(l) <= st["chars"] + 6 for l in c.lines)
            assert c.end - c.start <= st["max_s"] + 0.3
        assert all(a.end <= b.start + 1e-6 for a, b in zip(cues, cues[1:]))      # never overlap each other


def test_formats_are_valid_and_karaoke_only_for_short():
    cues = ce.build(mapped(TEXT), "SHORT", 10.0)
    srt, vtt, ass = ce.to_srt(cues), ce.to_vtt(cues), ce.to_ass(cues, (1080, 1920), "SHORT")
    assert srt.startswith("1\n") and " --> " in srt and "," in srt.split("\n")[1]
    assert vtt.startswith("WEBVTT") and "." in vtt.split("\n")[2]
    assert "PlayResX: 1080" in ass and "\\k" in ass
    assert "\\k" not in ce.to_ass(ce.build(mapped(TEXT), "DOCUMENTARY", 10.0), (1920, 1080), "DOCUMENTARY")


def test_captions_move_away_from_a_picture_and_report_when_they_cannot():
    cues = ce.build(mapped(TEXT), "SHORT", 10.0)
    bottom_zone = (0, 1500, 1080, 400)
    left = ce.place(cues, (1080, 1920), "SHORT", [(0, 10, bottom_zone)])
    assert left == 0 and all(c.position == "top" for c in cues)
    both = [(0, 10, bottom_zone), (0, 10, (0, 0, 1080, 400))]
    assert ce.place(cues, (1080, 1920), "SHORT", both) == len(cues)


def test_script_fallback_is_marked_as_an_estimate():
    cues = ce.from_script(["Free AI for farmers works in Hindi."], 6.0)
    assert cues and all(c.estimated for c in cues)
    assert "\\k" not in ce.to_ass(cues, (1080, 1920), "SHORT")


def test_editorial_qa_blocks_production_ready_on_unlicensed_unlabelled_or_misleading_pictures():
    tl = Timeline.from_spans([("a", 0.0, 10.0)], (1080, 1920), "SHORT")
    ok = {"provider": "nasa", "provider_item_id": "1", "canonical_url": "https://x", "authenticity": "OFFICIAL_PUBLISHER"}
    tl.add("V1", "overlay", 2.0, 5.0, params={"label": "ARCHIVAL FOOTAGE", "geometry": {"x": 0, "y": 0, "w": 300, "h": 200}},
           confidence=0.9, provenance=ok, license={"status": "CLEAR", "basis": "PUBLIC_DOMAIN"})
    rep = eq.Report()

    class VP:
        needs, candidates, skipped = [], [], []
    eq.check_visuals(rep, tl, VP, None)
    assert rep.to_dict()["production_ready"] is True
    tl2 = Timeline.from_spans([("a", 0.0, 10.0)], (1080, 1920), "SHORT")
    tl2.add("V1", "overlay", 2.0, 5.0, params={"label": "ARCHIVAL FOOTAGE", "geometry": {"x": 0, "y": 0, "w": 300, "h": 200}},
            confidence=0.3, provenance={**ok, "authenticity": "COMMUNITY_HOSTED"}, license={"status": "REVIEW"})
    rep2 = eq.Report()
    eq.check_visuals(rep2, tl2, VP, None)
    d = rep2.to_dict()
    assert d["production_ready"] is False and d["critical"] >= 2
    assert any("licence" in p for p in d["problems"]) and any("real footage" in p for p in d["problems"])


def test_editorial_qa_flags_a_face_covered_by_a_picture_and_weak_captions():
    tl = Timeline.from_spans([("a", 0.0, 10.0)], (1080, 1920), "SHORT")
    ok = {"provider": "p", "provider_item_id": "1", "canonical_url": "https://x", "authenticity": "OFFICIAL_PUBLISHER"}
    tl.add("V1", "pip", 2.0, 5.0, params={"label": "ILLUSTRATIVE IMAGE", "geometry": {"x": 400, "y": 500, "w": 300, "h": 200}},
           confidence=0.9, provenance=ok, license={"status": "CLEAR"})
    rep = eq.Report()

    class VP:
        needs, candidates, skipped = [], [], []
    eq.check_visuals(rep, tl, VP, (420.0, 520.0, 200.0, 200.0))
    assert any("face" in p for p in rep.to_dict()["problems"])
    rep = eq.Report()
    eq.check_captions(rep, [], mapped("a b c d e f g h i j"), "SHORT", 0, False, tl)
    assert any("no caption" in p for p in rep.to_dict()["problems"]) and rep.to_dict()["production_ready"] is False
    rep = eq.Report()
    eq.check_captions(rep, [], [], "SHORT", 0, True, tl)
    assert any("estimate" in p for p in rep.to_dict()["problems"])
