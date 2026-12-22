"""Phase 3: the unified timeline. Cuts must not drift picture or sound, originals must stay untouched."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from conftest import needs_ffmpeg
from mira import renderer
from mira import speech_analyzer as sa
from mira.agents import agent5_video_production as a5
from mira.timeline_engine import Timeline, TimelineError


def beep_recording(path: Path, beeps: list[float], seconds: float = 8.0) -> Path:
    """Picture flashes white and sound beeps at the same instants; a gap in between shows whether they drift."""
    flash = "+".join(f"between(T,{b},{b + 0.2})" for b in beeps)
    tone = "+".join(f"between(t,{b},{b + 0.2})" for b in beeps)
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"color=c=black:s=360x640:r=30:d={seconds},geq=lum='if(gt({flash},0),255,16)':cb=128:cr=128",
                    "-f", "lavfi", "-i", f"aevalsrc='0.5*sin(2*PI*880*t)*({tone})':s=48000:d={seconds}",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)], check=True)
    return path


def onsets(path: Path, what: str) -> list[float]:
    """Times the picture flashes, or the beep starts, in a rendered file."""
    import numpy as np
    if what == "audio":
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                             capture_output=True, check=True).stdout
        x = np.abs(np.frombuffer(raw, np.float32))
        on = np.convolve(x, np.ones(80) / 80, "same") > 0.05 * x.max()
        step = 16000
    else:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", "scale=8:8,format=gray,fps=100",
                              "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
        frames = np.frombuffer(raw, np.uint8).reshape(-1, 64).mean(axis=1)
        on = frames > 120
        step = 100
    edges = np.flatnonzero(on[1:] & ~on[:-1]) + 1
    return [e / step for e in edges]


def test_timeline_maps_times_both_ways():
    tl = Timeline.from_spans([("a", 1.0, 3.0), ("a", 5.0, 6.0)], (1080, 1920), "SHORT")
    assert tl.duration == 3.0
    assert tl.out_time(1.5) == 0.5 and tl.out_time(5.5) == 2.5 and tl.out_time(4.0) is None
    assert tl.src_time(2.5) == ("a", 5.5)


def test_timeline_refuses_media_without_a_licence_and_overlaps():
    tl = Timeline.from_spans([("a", 0.0, 6.0)], (1080, 1920), "SHORT")
    tl.add("V1", "cutaway", 1, 3, source_asset_id="a", params={})
    tl.add("V1", "overlay", 2, 4, source_asset_id="a", params={},
           license={"status": "CLEAR"}, provenance={"canonical_url": "https://x.example/p"})
    problems = tl.validate()
    assert any("no licence" in p for p in problems) and any("overlaps" in p for p in problems)
    with pytest.raises(TimelineError):
        tl.add("V1", "caption", 0, 1)


@needs_ffmpeg
def test_cuts_do_not_drift_picture_or_sound(tmp_path):
    beeps = [0.5, 2.0, 3.5, 5.0, 6.5]
    src = beep_recording(tmp_path / "beeps.mp4", beeps)
    before = a5.file_sha256(src)
    # drop 2.9-4.4 s (the beep at 3.5 goes); the remaining beeps must keep their place relative to the cuts
    tl = Timeline.from_spans([("x", 0.0, 2.9), ("x", 4.4, 8.0)], (360, 640), "SHORT")
    out = renderer.render_base(tl, {"x": src}, tmp_path / "out.mp4")
    expect = [tl.out_time(b) for b in beeps if tl.out_time(b) is not None]
    assert len(expect) == 4
    audio, video = onsets(out, "audio"), onsets(out, "video")
    assert len(audio) == len(video) == 4
    for a, v, e in zip(audio, video, expect):
        assert abs(a - e) < 0.06, (audio, expect)
        assert abs(v - e) < 0.07, (video, expect)
        assert abs(a - v) < 0.06                                     # picture and sound agree
    assert a5.file_sha256(src) == before                            # the original is never touched
    assert a5.probe(out)["duration"] == pytest.approx(tl.duration, abs=0.1)


@needs_ffmpeg
def test_removed_ranges_never_cut_through_words(tmp_path):
    raw = [(0.5, 0.9, "hello", .9), (1.0, 1.4, "um", .9), (1.5, 2.0, "there", .9)]
    tr = sa.build(raw, 3.0, "english")
    from mira import edit_planner as ep
    plan = ep.plan(tr, "balanced")
    tl = Timeline.from_spans([("x", a, b) for a, b in plan.keep], (360, 640), "SHORT")
    mapped = tl.map_words(tr.words)
    assert [w.text for w, _, _ in mapped] == ["hello", "there"]
    assert mapped[1][1] - mapped[0][2] < 0.4              # the gap left by "um" is natural, not a jump
