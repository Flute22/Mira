"""renderer.composite with real FFmpeg: every layout shows the picture where planned and keeps length and sound."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from conftest import needs_ffmpeg
from mira import renderer
from mira import visual_intelligence as vi
from mira.agents.agent5_video_production import probe
from mira.timeline_engine import Timeline

SIZE = (360, 640)


def ff(*args):
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def frame_color(video: Path, t: float, x: int, y: int) -> tuple[int, int, int]:
    raw = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", str(t), "-i", str(video), "-frames:v", "1",
                          "-vf", f"crop=1:1:{x}:{y},format=rgb24", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    return raw[0], raw[1], raw[2]


@pytest.fixture
def media(tmp_path):
    base = tmp_path / "base.mp4"
    ff("-f", "lavfi", "-i", f"color=c=0x303030:s={SIZE[0]}x{SIZE[1]}:r=30:d=8", "-f", "lavfi", "-i", "sine=frequency=300:d=8",
       "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(base))
    red = tmp_path / "red.png"
    ff("-f", "lavfi", "-i", "color=c=red:s=640x480", "-frames:v", "1", str(red))
    blue = tmp_path / "blue.mp4"
    ff("-f", "lavfi", "-i", "color=c=blue:s=640x360:r=25:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(blue))
    return base, red, blue


@needs_ffmpeg
@pytest.mark.parametrize("layout", ["cutaway", "overlay", "pip", "split", "graphic", "zoom_detail"])
def test_each_layout_shows_the_picture_in_its_place_and_keeps_length_and_sound(tmp_path, media, layout):
    base, red, blue = media
    tl = Timeline.from_spans([("a", 0.0, 8.0)], SIZE, "SHORT")
    g = vi.geometry(layout, SIZE, (120.0, 200.0, 100.0, 120.0), "SHORT")
    it = tl.add("V1", g["layout"], 2.0, 6.0, params={**g, "media_kind": "image", "label": "ILLUSTRATIVE IMAGE"},
                provenance={"provider": "t", "canonical_url": "u"}, license={"status": "CLEAR"})
    out = renderer.composite(tl, base, {it.id: red}, tmp_path / f"out_{layout}.mp4")
    meta = probe(out)
    assert abs(meta["duration"] - 8.0) < 0.2 and meta["audio_codec"]
    box = g["geometry"]
    r, gr, b = frame_color(out, 4.0, box["x"] + box["w"] // 2, box["y"] + box["h"] // 2)
    assert r > 150 and b < 100, (layout, (r, gr, b))               # the picture is there at the planned moment
    r0, _, b0 = frame_color(out, 0.5, box["x"] + box["w"] // 2, box["y"] + box["h"] // 2)
    assert r0 < 100                                                   # and not before it


@needs_ffmpeg
def test_video_pictures_and_missing_files_are_handled(tmp_path, media):
    base, red, blue = media
    tl = Timeline.from_spans([("a", 0.0, 8.0)], SIZE, "SHORT")
    g = vi.geometry("cutaway", SIZE, None, "SHORT")
    a = tl.add("V1", "cutaway", 1.0, 3.5, params={**g, "media_kind": "video", "available": 2.0, "label": "ARCHIVAL FOOTAGE"},
               provenance={"provider": "t", "canonical_url": "u"}, license={"status": "CLEAR"})
    b = tl.add("V1", "cutaway", 5.0, 7.0, params={**g, "media_kind": "image", "label": "ILLUSTRATIVE IMAGE"},
               provenance={"provider": "t", "canonical_url": "u"}, license={"status": "CLEAR"})
    out = renderer.composite(tl, base, {a.id: blue}, tmp_path / "o.mp4")           # b has no file: skipped, not a crash
    assert abs(probe(out)["duration"] - 8.0) < 0.2
    assert frame_color(out, 1.5, 180, 320)[2] > 150
    assert frame_color(out, 6.0, 180, 320)[2] < 100
