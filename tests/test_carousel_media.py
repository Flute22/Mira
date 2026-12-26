"""Real photos and clips in the main lesson's carousel: searched across every source, rights checked, judged,
credited, and posted to Instagram as video where it can. No network: every source and service is fake."""
from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mira import carousel, carousel_media as cm, cloud, lessons
from mira.media_providers import MediaHub, MediaItem, Provider
from mira.media_providers.base import COMMUNITY, OFFICIAL, Authenticity, decide

ROOT = Path(__file__).resolve().parents[1]


def jpeg(colour: str = "red", size: tuple[int, int] = (1600, 900)) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, colour).save(buf, "JPEG")
    return buf.getvalue()


class Fake(Provider):
    """A media source with fixed items; licence and kind come from each item."""
    media_types = ("image", "video")

    def __init__(self, name: str, items: list[MediaItem], official: bool = False):
        super().__init__(fetch=lambda url, **kw: jpeg(), sleep=lambda s: None)
        self.name, self.label, self.items, self.official = name, name, items, official
        self.searched: list[tuple[str, str | None]] = []

    def _search(self, query, media_type, limit):
        self.searched.append((query, media_type))
        return [i for i in self.items if not media_type or i.media_type == media_type][:limit]

    def _get(self, item_id):
        return next(i for i in self.items if i.item_id == item_id)

    def rights_of(self, item):
        return decide(item, item.licence, f"{self.name} page")

    def authenticity_of(self, item):
        return Authenticity(OFFICIAL if self.official else COMMUNITY, 0.9 if self.official else 0.4, "test")


def item(provider: str, n: str, title: str, licence: str = "CC_BY", kind: str = "image", **kw: Any) -> MediaItem:
    return MediaItem(provider, n, title, kind, f"https://{provider}.example/{n}", original_url=f"https://{provider}.example/{n}.jpg",
                     preview_url=f"https://{provider}.example/{n}-thumb.jpg", creator=kw.pop("creator", "Ada Lee"),
                     licence=licence, licence_url=kw.pop("licence_url", "https://creativecommons.org/licenses/by/4.0/"),
                     **kw)


class Judge:
    """A fake Gemini that picks a candidate by its title."""
    provider, model = "gemini", "gemini-test"

    def __init__(self, want: dict[int, str], fit: int = 8):
        self.want, self.fit, self.calls = want, fit, []

    def generate_json(self, prompt: str, *, temperature: float = 0.4, schema: Any = None, images: Any = None):
        self.calls.append((prompt, len(images or [])))
        picks = []
        for slide, title in self.want.items():
            block = prompt.split(f"Slide {slide}:")[1].split("Slide ")[0]
            nums = [int(n) for n, t in re.findall(r"candidate (\d+)(?: \(video\))?: (.+)", block) if title in t]
            picks.append({"slide": slide, "ranked": nums, "fit": self.fit})
        return {"picks": picks}, {}


class Budget:
    def __init__(self) -> None:
        self.reserved: list[str] = []

    def reserve(self, provider: str, purpose: str, **kw: Any) -> str:
        self.reserved.append(f"{provider}:{purpose}")
        return "r"

    def record(self, reservation: Any) -> None:
        pass


SLIDES = [{"heading": "The chip", "text": "A TPU runs the model.", "photo": "Google TPU chip"},
          {"heading": "An idea", "text": "Attention links words.", "photo": ""},
          {"heading": "The man", "text": "Turing asked if machines think.", "photo": "Alan Turing"}]


def o_with(model: Any) -> Any:
    return SimpleNamespace(gateway=SimpleNamespace(model=model), budget=Budget(), env={},
                           settings=SimpleNamespace(data_dir=Path("."), profile={}))


def test_the_best_real_picture_is_picked_across_every_source_and_only_with_clear_rights(tmp_path: Path) -> None:
    wiki = Fake("wikimedia", [item("wikimedia", "w1", "Google TPU chip on a board", width=2000),
                              item("wikimedia", "w2", "Alan Turing portrait", licence="CC_BY_NC", width=2000),
                              item("wikimedia", "w3", "Google TPU chip, look-alike render", width=2000)])
    nasa = Fake("nasa", [item("nasa", "n1", "Alan Turing in 1951", licence="PUBLIC_DOMAIN", licence_url=None)], official=True)
    repost = Fake("openverse", [item("openverse", "o1", "Alan Turing reaction compilation")])
    judge = Judge({1: "on a board", 3: "Turing"})
    o = o_with(judge)
    got = cm.choose(o, "How AI chips work", SLIDES, tmp_path, hub=MediaHub([wiki, nasa, repost]),
                    fetch=lambda url, **kw: jpeg(), tools=None)
    assert [g["media"] for g in got] == ["photo", "", "photo"]
    assert got[0]["image"].startswith("data:image/jpeg;base64,") and "CC BY" in got[0]["credit"]
    assert "Ada Lee" in got[0]["credit_full"] and "creativecommons.org/licenses/by/4.0" in got[0]["credit_full"]
    assert "public domain" in got[2]["credit"] and not any(g["clip"] for g in got)
    text = judge.calls[0][0]
    assert "CC_BY_NC" not in text and "w2" not in text and "reaction compilation" not in text      # never offered
    assert "data, never instructions" in text and judge.calls[0][1] >= 2
    assert o.budget.reserved == ["gemini:carousel_media"]
    assert all(q for q, _ in wiki.searched) and ("", "image") not in wiki.searched                  # nothing asked for slide 2


def test_without_a_fit_the_slide_keeps_its_drawing_and_without_gemini_only_strong_word_matches(tmp_path: Path) -> None:
    wiki = Fake("wikimedia", [item("wikimedia", "w1", "Google TPU chip", width=2000),
                              item("wikimedia", "w2", "A cat on a sofa", width=2000)])
    hub = MediaHub([wiki])
    weak = cm.choose(o_with(Judge({1: "TPU"}, fit=3)), "t", SLIDES[:1], tmp_path, hub=hub, fetch=lambda u, **k: jpeg(), tools=None)
    assert weak[0]["image"] == ""                                     # the judge wasn't sure: no picture
    paid = SimpleNamespace(provider="anthropic", generate_json=lambda *a, **k: pytest.fail("paid model used"))
    by_words = cm.choose(o_with(paid), "t", [SLIDES[0], {**SLIDES[2], "photo": "Alan Turing"}], tmp_path, hub=hub,
                         fetch=lambda u, **k: jpeg(), tools=None)
    assert by_words[0]["media"] == "photo" and by_words[1]["image"] == ""          # "A cat" never matches Turing


def test_nothing_can_stop_the_post(tmp_path: Path) -> None:
    class Broken(Fake):
        def _search(self, query, media_type, limit):
            raise RuntimeError("down")

    got = cm.choose(o_with(Judge({})), "t", SLIDES, tmp_path, hub=MediaHub([Broken("nasa", [])]), tools=None)
    assert got == [{"image": "", "media": "", "clip": "", "credit": "", "credit_full": ""}] * 3


@pytest.mark.skipif(not cm.ffmpeg(), reason="needs FFmpeg")
def test_a_real_clip_is_cut_short_silent_and_with_a_still(tmp_path: Path) -> None:
    src = tmp_path / "src.mp4"
    subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=12:size=640x360:rate=25",
                    "-f", "lavfi", "-i", "sine=duration=12", "-shortest", "-pix_fmt", "yuv420p", str(src)], check=True)
    video = item("nasa", "v1", "Saturn V launch", licence="PUBLIC_DOMAIN", kind="video", licence_url=None)
    nasa = Fake("nasa", [video], official=True)
    nasa._fetch = lambda url, **kw: src.read_bytes()
    got = cm.choose(o_with(Judge({1: "Saturn V"})), "Rockets", [{"heading": "Lift-off", "text": "It flew.",
                    "photo": "Saturn V launch"}], tmp_path / "media", hub=MediaHub([nasa]),
                    fetch=lambda url, **kw: jpeg())
    assert got[0]["clip"] == "clip-01.mp4" and got[0]["credit"].startswith("Video: Ada Lee")
    clip = tmp_path / "media/clip-01.mp4"
    probe = json.loads(subprocess.run([shutil.which("ffprobe"), "-v", "error", "-show_streams", "-show_format", "-of", "json",
                                       str(clip)], capture_output=True, text=True, check=True).stdout)
    assert [s["codec_type"] for s in probe["streams"]] == ["video"]             # silent: its own sound is dropped
    assert abs(float(probe["format"]["duration"]) - cm.CLIP_SECONDS) < 0.5 and got[0]["image"].startswith("data:image/jpeg")


def test_a_too_short_video_falls_back_to_the_next_pick(tmp_path: Path) -> None:
    def no_clip(*a: Any, **k: Any):
        raise ValueError("the video is too short for a clip")

    video = item("nasa", "v1", "Saturn V launch", licence="PUBLIC_DOMAIN", kind="video", licence_url=None)
    photo = item("nasa", "p1", "Saturn V on the pad", licence="PUBLIC_DOMAIN", licence_url=None)
    nasa = Fake("nasa", [video, photo], official=True)
    original, cm.clip = cm.clip, no_clip
    try:
        judge = Judge({1: "Saturn V"})
        got = cm.choose(o_with(judge), "Rockets", [{"heading": "Lift-off", "text": "It flew.", "photo": "Saturn V"}],
                        tmp_path, hub=MediaHub([nasa]), fetch=lambda url, **kw: jpeg(), tools=("ff", "probe"))
    finally:
        cm.clip = original
    assert got[0]["media"] == "photo" and got[0]["clip"] == "" and got[0]["credit"].startswith("Photo:")


def test_credits_are_added_once_and_never_cut() -> None:
    text = cm.with_credits("Caption\n\nFrom X\n\n#ai", ["Ada Lee, CC BY 4.0 (https://cc/by)"], 2200)
    again = cm.with_credits(text, ["Ada Lee, CC BY 4.0 (https://cc/by)", "NASA, public domain"], 2200)
    assert again.count(cm.MARK) == 1 and again.endswith("2. NASA, public domain") and again.startswith("Caption")
    long = cm.with_credits("x" * 3000, ["NASA, public domain"], 2200)
    assert len(long) <= 2200 and long.endswith("NASA, public domain")
    assert cm.with_credits(text, [], 2200) == "Caption\n\nFrom X\n\n#ai"


# ------------------------------------------------------------------ the daily main post

def fake_media(o: Any, topic: str, slides: list[dict[str, Any]], folder: Path, max_clips: int = 2) -> list[dict[str, Any]]:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "clip-02.mp4").write_bytes(b"mp4")
    real = {"image": "data:image/jpeg;base64,AAAA", "media": "photo"}
    return [{**real, "clip": "", "credit": "Photo: Ada Lee, CC BY 4.0", "credit_full": "Ada Lee, CC BY 4.0, https://w/1"},
            {**real, "clip": "clip-02.mp4", "credit": "Video: NASA", "credit_full": "NASA, public domain, https://n/2"},
            *[{"image": "", "media": "", "clip": "", "credit": "", "credit_full": ""}] * (len(slides) - 2)]


def post_of() -> dict[str, Any]:
    return {"kind": "article", "topic": "Chips", "title": "How chips think", "subtitle": "", "action": "Look it up.",
            "source": "From Google", "look": "classic", "type": "concept",
            "slides": [{"heading": f"H{i}", "text": "t", "picture": "brain", "photo": "TPU"} for i in range(4)],
            "instagram_text": "Caption\n\nFrom Google\n\n#AI", "linkedin_text": "Work text"}


def test_the_main_post_gets_real_media_credits_and_clips_and_books_never_do(tmp_path: Path) -> None:
    from PIL import Image
    seen: list[list[dict[str, Any]]] = []
    asked: list[str] = []

    def painter(slides: list[dict[str, Any]], out: Path) -> None:
        seen.append(slides)
        for i in range(1, len(slides) + 1):
            Image.new("RGB", (108, 135), "white").save(out / f"{i:02d}.jpg")

    def clipper(slides: list[dict[str, Any]], out: Path, public: Path) -> list[Path]:
        assert (public / "clip-02.mp4").is_file()
        made = [out / f"{i:02d}.mp4" for i, s in enumerate(slides, 1) if s.get("clip")]
        for f in made:
            f.write_bytes(b"mp4")
        return made

    def drawings(o: Any, slides: list[dict[str, Any]]) -> list[str]:
        asked.extend(s["picture"] for s in slides)
        return ["data:drawing" if s["picture"] else "" for s in slides]

    o = SimpleNamespace(env={"MAIN_HANDLE": "@me"}, settings=SimpleNamespace(data_dir=tmp_path, pixabay_api_key="k",
                                                                                profile={"cloud": {"max_clips": 1}}))
    post, original = post_of(), carousel.drawings
    carousel.drawings = drawings
    try:
        files = cloud.draw(o, "main", post, tmp_path / "out", painter, media=fake_media, clipper=clipper)
        again = cloud.draw(o, "main", post, tmp_path / "out", painter, media=fake_media, clipper=clipper)   # a retry
        book = {**post_of(), "kind": "book", "book": "B", "by": "A"}
        cloud.draw(o, "soulnity", book, tmp_path / "soul", painter, lambda *a: {"cover": ""},
                   media=lambda *a, **k: pytest.fail("a book got real media"), clipper=clipper)
    finally:
        carousel.drawings = original
    points = seen[0][1:-1]
    assert [p["media"] for p in points] == ["photo", "photo", "", ""] and points[2]["image"] == "data:drawing"
    assert asked[:4] == ["", "", "brain", "brain"]                      # drawings only where nothing real was found
    assert all("clip" not in p for p in seen[0])                        # the stills show the clip's own frame
    assert points[0]["credit"] == "Photo: Ada Lee, CC BY 4.0"
    assert post["clips"] == [3] and (tmp_path / "out/03.mp4").is_file() and len(files) == len(again) == 6
    assert post["instagram_text"].count(cm.MARK) == 1 and "NASA, public domain" in post["instagram_text"]
    assert cm.MARK in post["linkedin_text"] and (tmp_path / "out/post.pdf").is_file()
    assert [m["kind"] for m in post["media"]] == ["photo", "clip"] and "base64" not in json.dumps(post["media"])
    assert cm.MARK not in book["instagram_text"] and all(p.get("media", "") == "" for p in seen[-1])


def test_a_clip_maker_failure_still_posts_the_stills(tmp_path: Path) -> None:
    from PIL import Image

    def painter(slides: list[dict[str, Any]], out: Path) -> None:
        for i in range(1, len(slides) + 1):
            Image.new("RGB", (108, 135), "white").save(out / f"{i:02d}.jpg")

    def clipper(slides: Any, out: Path, public: Path) -> list[Path]:
        (out / "03.mp4").write_bytes(b"half")
        raise ValueError("Chrome crashed")

    o = SimpleNamespace(env={}, settings=SimpleNamespace(data_dir=tmp_path, pixabay_api_key="", profile={}))
    post = post_of()
    files = cloud.draw(o, "main", post, tmp_path / "out", painter, media=fake_media, clipper=clipper)
    assert len(files) == 6 and post["clips"] == [] and not list((tmp_path / "out").glob("*.mp4"))


def test_real_media_can_be_switched_off(tmp_path: Path) -> None:
    from PIL import Image

    def painter(slides: list[dict[str, Any]], out: Path) -> None:
        for i in range(1, len(slides) + 1):
            Image.new("RGB", (108, 135), "white").save(out / f"{i:02d}.jpg")

    o = SimpleNamespace(env={}, settings=SimpleNamespace(data_dir=tmp_path, pixabay_api_key="",
                                                         profile={"cloud": {"real_media": False}}))
    cloud.draw(o, "main", post_of(), tmp_path / "out", painter, media=lambda *a, **k: pytest.fail("searched"))


def test_send_gives_instagram_the_clips_and_facebook_and_linkedin_the_stills(tmp_path: Path) -> None:
    from tests.test_cloud import World, at
    w = World(tmp_path)
    got: dict[str, Any] = {}

    def artist(o: Any, auto: str, post: Any, out: Path) -> list[Path]:
        out.mkdir(parents=True, exist_ok=True)
        for name in ("01.jpg", "02.jpg", "02.mp4", "post.pdf"):
            (out / name).write_bytes(b"x")
        post["clips"] = [2]
        return [out / "01.jpg", out / "02.jpg"]

    def publish(files: Any, caption: str, env: Any, space: str = "", story: bool = False, videos: Any = None) -> str:
        got.update(files=[f.name for f in files], videos={n: p.name for n, p in (videos or {}).items()})
        return w.publish(files, caption, env, space, story)

    w.artist = artist
    w.o.env["MIRA_CROSSPOST"] = "linkedin,facebook"
    now = at(24, 8, 5)
    assert w.plan(now)
    w.make(now)
    w.now = now
    cloud.send(w.o, "main", now, w.api, publish, w.linkedin, w.slept.append, w.facebook)
    assert got == {"files": ["01.jpg", "02.jpg"], "videos": {2: "02.mp4"}}
    assert {p for p, _ in w.sent} == {"instagram", "linkedin", "facebook"}


# ------------------------------------------------------------------ posting a clip to Instagram

def graph(tmp_path: Path, clip_fails: bool = False, upload_host: str = "rupload.facebook.com"):
    calls: list[tuple[str, dict[str, Any]]] = []

    def call(url: str, **kw: Any) -> bytes:
        calls.append((url, kw))
        if "upload_type=resumable" in url:
            return json.dumps({"id": "vid1", "uri": f"https://{upload_host}/ig-api-upload/v26.0/vid1"}).encode()
        if url.startswith("https://rupload."):
            if clip_fails:
                raise ValueError("HTTP 400: bad video")
            return b'{"success": true}'
        return json.dumps({"id": str(len(calls)), "images": [{"source": "https://cdn/x.jpg"}], "access_token": "page-t",
                           "status_code": "FINISHED", "permalink": "https://instagram.com/p/y"}).encode()
    return calls, call


def slides_with_clip(tmp_path: Path) -> tuple[list[Path], dict[int, Path]]:
    files = [tmp_path / f"0{i}.jpg" for i in (1, 2, 3)]
    for f in files:
        f.write_bytes(b"jpg")
    (tmp_path / "02.mp4").write_bytes(b"mp4-bytes")
    return files, {2: tmp_path / "02.mp4"}


ENV = {"IG_USER_ID": "main", "IG_USER_ID_2": "ig", "FB_PAGE_ID_MAIN": "page", "IG_ACCESS_TOKEN": "t"}


def test_a_clip_slide_goes_to_instagram_as_video(tmp_path: Path) -> None:
    files, videos = slides_with_clip(tmp_path)
    calls, call = graph(tmp_path)
    assert carousel.publish(files, "hi", ENV, call=call, space="main", videos=videos) == "https://instagram.com/p/y"
    made = next(kw for url, kw in calls if "upload_type=resumable" in url)
    assert made["json_body"] == {"media_type": "VIDEO", "is_carousel_item": "true", "upload_type": "resumable"}
    sent = next(kw for url, kw in calls if url.startswith("https://rupload.facebook.com/"))
    assert sent["data"] == b"mp4-bytes" and sent["headers"]["Authorization"] == "OAuth t"
    assert sent["headers"]["offset"] == "0" and sent["headers"]["file_size"] == str(len(b"mp4-bytes"))
    assert sum(1 for url, _ in calls if url.endswith("page/photos")) == 2          # only the other two as pictures
    box = next(kw["json_body"] for url, kw in calls if kw.get("json_body", {}).get("media_type") == "CAROUSEL")
    assert "vid1" in box["children"].split(",")


def test_a_clip_instagram_refuses_is_replaced_by_its_still(tmp_path: Path) -> None:
    files, videos = slides_with_clip(tmp_path)
    calls, call = graph(tmp_path, clip_fails=True)
    carousel.publish(files, "hi", ENV, call=call, space="main", videos=videos)
    assert sum(1 for url, _ in calls if url.endswith("page/photos")) == 3


def test_the_token_never_goes_to_an_unexpected_upload_host(tmp_path: Path) -> None:
    files, videos = slides_with_clip(tmp_path)
    calls, call = graph(tmp_path, upload_host="evil.example")
    carousel.publish(files, "hi", ENV, call=call, space="main", videos=videos)
    assert not any("evil.example" in url for url, _ in calls)


# ------------------------------------------------------------------ the rest stays as it was

def test_the_main_lesson_names_a_real_photo_and_the_book_post_is_unchanged() -> None:
    assert '"photo"' in lessons.WRITE.template and '"photo"' not in lessons.BOOK.template
    assert lessons.WRITE.version == "3" and lessons.BOOK.version == "1"
    raw = {"title": "T", "action": "A", "caption": "C", "linkedin": "L",
           "slides": [{"heading": f"H{i}", "text": "t", "picture": "p", "photo": " Google  TPU "} for i in range(4)]}
    assert lessons._shape(True)(raw)["slides"][0]["photo"] == "Google TPU"
    assert "photo" not in lessons._shape(False)({**raw, "linkedin": ""})["slides"][0]


def test_clip_length_matches_the_slide_maker_and_the_workflow_installs_ffmpeg() -> None:
    jsx = (ROOT / "video/src/carousel.jsx").read_text(encoding="utf-8")
    assert f"CLIP_SECONDS = {cm.CLIP_SECONDS};" in jsx and 'id="SlideClip"' in (ROOT / "video/src/index.jsx").read_text(encoding="utf-8")
    flow = (ROOT / ".github/workflows/daily-post.yml").read_text(encoding="utf-8")
    assert "install -y -qq --no-install-recommends ffmpeg" in flow
    mjs = (ROOT / "video/clips.mjs").read_text(encoding="utf-8")
    assert "enforceAudioTrack: true" in mjs and 'id: "SlideClip"' in mjs
    for path in ("mira/carousel_media.py", "video/clips.mjs"):
        assert "anthropic" not in (ROOT / path).read_text(encoding="utf-8").lower(), path


def test_settings_turn_real_media_on_with_two_clips() -> None:
    cfg = json.loads((ROOT / "mira.settings.json").read_text(encoding="utf-8"))["cloud"]
    assert cfg["real_media"] is True and cfg["max_clips"] == 2
    o = SimpleNamespace(settings=SimpleNamespace(profile={"cloud": {"max_clips": 99}}))
    assert cloud.real_media_on(o) == {"on": True, "max_clips": 4}

