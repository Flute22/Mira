"""Learn from top reels: the videos are deleted, only notes about technique stay. No network, no real model."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from mira import top_reels
from mira.retry import ClassifiedError

NOTES = {"hook_type": "bold claim", "hook": "Shows the result first.", "structure": ["result", "how", "ask"],
         "storytelling": "one problem", "editing": "a cut every few seconds", "pacing": "fast",
         "takeaways": ["Show the result in the first second."]}


class Model:
    provider = "gemini"

    def generate_json(self, prompt, **kw):
        return dict(NOTES), {}


class Budget:
    def reserve(self, *a, **k):
        return object()

    def record(self, *a, **k):
        pass


def orch(tmp_path: Path):
    return SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path), env={"ANYVIDEO_DIR": str(tmp_path)},
                           profile={"ai_terms": ["AI"], "instagram_hashtags": []}, budget=Budget(),
                           gateway=SimpleNamespace(model=Model()))


def fake_call(made: list):
    def call(folder, args):
        if args[0] == "search":
            return [{"url": "https://www.youtube.com/watch?v=a", "title": "AI trick", "views": 5, "seconds": 30},
                    {"url": "https://www.youtube.com/watch?v=b", "title": "AI news", "views": 90, "seconds": 40},
                    {"url": "https://www.youtube.com/watch?v=c", "title": "Cooking", "views": 999, "seconds": 40},
                    {"url": "https://www.youtube.com/watch?v=d", "title": "AI course", "views": 999, "seconds": 4000}]
        video = Path(args[args.index("--out") + 1]) / "v.mp4"
        video.write_bytes(b"x")
        made.append(video)
        return [{"status": "success", "files": [str(video)]}]
    return call


def look(video, words):
    return {"seconds": 30, "cuts": 9, "seconds_per_shot": 3.0, "words_per_second": 2.5, "words_in_first_3s": 8}, []


def test_notes_are_kept_and_videos_deleted(tmp_path: Path) -> None:
    made: list = []
    o = orch(tmp_path)
    assert top_reels.lessons(tmp_path) == ""
    out = top_reels.run(o, call=fake_call(made), listen=lambda p, lang: [(0.0, 0.5, "secretwords")], look=look)
    assert "Studied 2 of 2" in out                          # not the cooking video, not the hour-long one
    assert made and not any(v.exists() or v.parent.exists() for v in made)
    saved = (tmp_path / "top_reels" / "notes.json").read_text(encoding="utf-8")
    assert json.loads(saved)["reels"][0]["url"].endswith("v=b")                    # most viewed first
    assert "secretwords" not in saved                       # no transcript is kept
    assert "Show the result" in top_reels.lessons(tmp_path)
    assert not top_reels.due(tmp_path, o.env)
    assert "No new top reels" in top_reels.run(o, call=fake_call(made))            # none studied twice


def test_video_is_deleted_when_study_fails(tmp_path: Path) -> None:
    made: list = []

    def broken(path, lang):
        raise RuntimeError("no speech model")

    with pytest.raises(RuntimeError):
        top_reels.study(orch(tmp_path), tmp_path, {"url": "https://x/y"}, call=fake_call(made), listen=broken)
    assert made and not made[0].parent.exists()


def test_off_until_set_up_and_needs_the_command_line(tmp_path: Path) -> None:
    assert not top_reels.due(tmp_path, {})
    with pytest.raises(ValueError):
        top_reels.set_anyvideo(tmp_path, tmp_path)
    with pytest.raises(ClassifiedError):
        top_reels.anyvideo(tmp_path, ["search", "AI"])
