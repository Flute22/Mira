"""The Mix look: a cinematic hook, motion graphics where a fact is said, and visuals in between."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from mira import framing


CUES = [(0.0, 1.8, "Did you know"), (1.8, 3.6, "AI can now read"), (3.6, 8.0, "your handwriting"),
        (8.0, 14.0, "In 2025 it got 95 percent right"), (14.0, 20.0, "so try it today")]


def test_each_part_gets_its_look() -> None:
    cards = [{"start": 3.6, "end": 8.0, "words": "your handwriting", "claim_ids": [], "proof": None},
             {"start": 8.0, "end": 14.0, "words": "95 percent", "claim_ids": ["c1"], "proof": {"title": "Study"}},
             {"start": 14.0, "end": 20.0, "words": "try it", "claim_ids": [], "proof": None}]
    assert framing.mix_parts(CUES, cards, 20.0) == [(0.0, 3.6, "cinema"), (3.6, 8.0, "visual"),
                                                    (8.0, 14.0, "motion"), (14.0, 20.0, "visual")]


def test_no_tiny_parts_and_a_short_video_still_works() -> None:
    cards = [{"start": 4.0, "end": 5.0, "claim_ids": ["c"], "proof": None},       # a 1 s fact: too short alone
             {"start": 5.0, "end": 12.0, "claim_ids": [], "proof": None}]
    parts = framing.mix_parts(CUES, cards, 12.0)
    assert parts[0][2] == "cinema" and all(b - a >= framing.MIN_PART for a, b, _ in parts)
    assert parts[-1][1] == 12.0 and all(p[1] == q[0] for p, q in zip(parts, parts[1:]))   # no gaps
    assert framing.mix_parts([], [], 2.5) == [(0.0, 2.5, "cinema")]
    assert framing.mix_parts([], [], 0) == []


def test_mix_edits_each_part_and_joins_them(tmp_path: Path, monkeypatch: Any) -> None:
    made: list[tuple[str, list, list]] = []

    def fake_frame(src: Path, dst: Path, models: Path, style: str = "black", cues: Any = None, cards: Any = None) -> Path:
        if style == "mix":
            return real(src, dst, models, style, cues, cards)
        made.append((style, cues, cards))
        dst.write_bytes(b"part")
        return dst

    real = framing.frame_person
    monkeypatch.setattr(framing, "frame_person", fake_frame)
    monkeypatch.setattr(framing, "_length", lambda src: 20.0)
    def write(dst: Path, data: bytes) -> Path:
        dst.write_bytes(data)
        return dst

    monkeypatch.setattr(framing, "_cut", lambda src, dst, a, b: write(dst, b"cut"))
    joined: list[int] = []
    monkeypatch.setattr(framing, "_join", lambda parts, spans, sound, dst: joined.append(len(parts)) or write(dst, b"x"))
    cards = [{"start": 8.0, "end": 14.0, "claim_ids": ["c1"], "proof": {"title": "Study"}, "photo": None}]
    out = framing.frame_person(tmp_path / "in.mp4", tmp_path / "out.mp4", tmp_path, "mix", CUES, cards)
    assert out.read_bytes() == b"x" and joined == [len(made)]
    assert [m[0] for m in made] == ["cinema", "visual", "motion", "visual"]
    assert made[0][2] == []                                           # the hook needs no pictures
    style, cues, part_cards = made[2]
    assert cues == [(0.0, 6.0, "In 2025 it got 95 percent right")] and part_cards[0]["start"] == 0.0


def test_the_single_looks_are_unchanged() -> None:
    assert framing.STYLES[:4] == ("black", "visual", "motion", "cinema")


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs FFmpeg")
def test_cut_and_join_make_one_video(tmp_path: Path) -> None:
    import subprocess
    src = tmp_path / "src.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=270x480:rate=30:duration=4",
                    "-f", "lavfi", "-i", "sine=duration=4", "-shortest", "-c:v", "libx264", "-c:a", "aac", str(src)],
                   check=True)
    a = framing._cut(src, tmp_path / "a.mp4", 0, 2)
    b = framing._cut(src, tmp_path / "b.mp4", 1, 2)            # a part that came back too short
    out = framing._join([a, b], [2.0, 2.0], src, tmp_path / "out.mp4")
    assert abs(framing._length(out) - 4.0) < 0.15                # still the full length, with the sound
