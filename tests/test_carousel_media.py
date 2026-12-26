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
    assert got == [{"image": "", "media": "", "clip": "", "file": "", "source": "", "url": "", "credit": "",
                    "credit_full": ""}] * 3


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


def test_both_posts_get_real_media_credits_and_clips_and_a_book_keeps_its_cover(tmp_path: Path) -> None:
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
                                                                                profile={"cloud": {"real_media": True, "max_clips": 1}}))
    post, original = post_of(), carousel.drawings
    carousel.drawings = drawings
    try:
        files = cloud.draw(o, "main", post, tmp_path / "out", painter, media=fake_media, clipper=clipper)
        again = cloud.draw(o, "main", post, tmp_path / "out", painter, media=fake_media, clipper=clipper)   # a retry
        book = {**post_of(), "kind": "book", "book": "B", "by": "A"}
        cloud.draw(o, "soulnity", book, tmp_path / "soul", painter, lambda *a: {"cover": "data:cover"},
                   media=fake_media, clipper=clipper)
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
    soul = seen[-1]
    assert soul[0]["kind"] == "cover" and soul[0]["cover"] == "data:cover" and soul[0]["brand"] == "SOULNITY"
    assert [p["media"] for p in soul[1:-1]] == ["photo", "photo", "", ""] and book["clips"] == [3]
    assert cm.MARK in book["instagram_text"] and not (tmp_path / "soul/post.pdf").exists()


def test_a_clip_maker_failure_still_posts_the_stills(tmp_path: Path) -> None:
    from PIL import Image

    def painter(slides: list[dict[str, Any]], out: Path) -> None:
        for i in range(1, len(slides) + 1):
            Image.new("RGB", (108, 135), "white").save(out / f"{i:02d}.jpg")

    def clipper(slides: Any, out: Path, public: Path) -> list[Path]:
        (out / "03.mp4").write_bytes(b"half")
        raise ValueError("Chrome crashed")

    o = SimpleNamespace(env={}, settings=SimpleNamespace(data_dir=tmp_path, pixabay_api_key="",
                                                         profile={"cloud": {"real_media": True}}))
    post = post_of()
    files = cloud.draw(o, "main", post, tmp_path / "out", painter, media=fake_media, clipper=clipper)
    assert len(files) == 6 and post["clips"] == [] and not list((tmp_path / "out").glob("*.mp4"))


def test_real_media_is_off_unless_switched_on(tmp_path: Path) -> None:
    from PIL import Image

    def painter(slides: list[dict[str, Any]], out: Path) -> None:
        for i in range(1, len(slides) + 1):
            Image.new("RGB", (108, 135), "white").save(out / f"{i:02d}.jpg")

    for profile in ({"cloud": {"real_media": False}}, {}, {"cloud": {}}):
        o = SimpleNamespace(env={}, settings=SimpleNamespace(data_dir=tmp_path, pixabay_api_key="", profile=profile))
        post = post_of()
        cloud.draw(o, "main", post, tmp_path / "out", painter, media=lambda *a, **k: pytest.fail("searched"))
        assert cm.MARK not in post["instagram_text"] and cloud.media_said(post).startswith("Real pictures are off")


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

def test_every_post_names_a_real_photo_for_each_slide() -> None:
    assert all('"photo"' in p.template for p in (lessons.WRITE, lessons.BOOK, carousel.SUMMARY))
    assert (lessons.WRITE.version, lessons.BOOK.version, carousel.SUMMARY.version) == ("4", "3", "6")
    for p in (lessons.WRITE, lessons.BOOK, carousel.SUMMARY):           # never left empty for an idea
        assert "always fill this" in p.template and "empty when" not in p.template
    raw = {"title": "T", "action": "A", "caption": "C", "linkedin": "L",
           "slides": [{"heading": f"H{i}", "text": "t", "picture": "p", "photo": " Google  TPU "} for i in range(4)]}
    assert lessons._shape(True)(raw)["slides"][0]["photo"] == "Google TPU"
    assert lessons._shape(False)({**raw, "linkedin": ""})["slides"][0]["photo"] == "Google TPU"


def test_clip_length_matches_the_slide_maker_and_the_workflow_installs_ffmpeg() -> None:
    jsx = (ROOT / "video/src/carousel.jsx").read_text(encoding="utf-8")
    assert f"CLIP_SECONDS = {cm.CLIP_SECONDS};" in jsx and 'id="SlideClip"' in (ROOT / "video/src/index.jsx").read_text(encoding="utf-8")
    flow = (ROOT / ".github/workflows/daily-post.yml").read_text(encoding="utf-8")
    assert "install -y -qq --no-install-recommends ffmpeg" in flow
    mjs = (ROOT / "video/clips.mjs").read_text(encoding="utf-8")
    assert "enforceAudioTrack: true" in mjs and 'id: "SlideClip"' in mjs
    for path in ("mira/carousel_media.py", "video/clips.mjs"):
        assert "anthropic" not in (ROOT / path).read_text(encoding="utf-8").lower(), path


def test_real_photos_and_clips_are_switched_off_everywhere_for_now() -> None:
    settings = json.loads((ROOT / "mira.settings.json").read_text(encoding="utf-8"))
    assert settings["cloud"]["real_media"] is False and settings["real_media"] is False      # his call, Dec 26
    o = SimpleNamespace(settings=SimpleNamespace(profile={"cloud": {"real_media": True, "max_clips": 99}}))
    assert cloud.real_media_on(o) == {"on": True, "max_clips": 4}



# ------------------------------------------------------------------ the laptop app and the video agents

def test_the_laptop_carousel_gets_real_photos_when_switched_on(tmp_path: Path) -> None:
    from tests.test_carousel import Gateway
    wiki = "Deep Work is a book by Cal Newport. " * 40
    asked: list[Any] = []

    def media(o: Any, topic: str, slides: list[dict[str, Any]], work: Path, **kw: Any) -> list[dict[str, Any]]:
        asked.append(topic)
        return fake_media(o, topic, slides, work)

    o = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path, pixabay_api_key="", profile={"real_media": True}),
                        env={}, gateway=Gateway(), fetch=lambda url: wiki)
    state = {"topics": [{"id": "b1", "for": "carousel", "kind": "book", "title": "Deep Work", "by": "Cal Newport",
                         "why": "", "url": ""}], "posts": []}
    carousel._save(tmp_path, state)
    seen: list[Any] = []

    def painter(slides: list[dict[str, Any]], out: Path, design: str = "Slide") -> None:
        seen[:] = slides
        out.mkdir(parents=True, exist_ok=True)
        for i, _ in enumerate(slides, 1):
            (out / f"{i:02d}.jpg").write_bytes(b"jpg")

    original = carousel_media_choose = cm.choose
    cm.choose = media
    try:
        carousel.make(o, "b1", painter=painter, facts=lambda *a: {"cover": "", "rating": ""})
        o.settings.profile = {}
        carousel.make(o, "b1", painter=painter, facts=lambda *a: {"cover": "", "rating": ""})
    finally:
        cm.choose = original
    assert asked == ["Deep Work"] and carousel_media_choose is original                     # off: never searched
    first, second = carousel.load(tmp_path)["posts"]
    assert cm.MARK in first["caption"] and cm.MARK not in second["caption"]


def test_a_clip_made_on_the_laptop_goes_to_instagram_as_video(tmp_path: Path) -> None:
    o = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path), env={"IG_USER_ID_2": "ig", "IG_ACCESS_TOKEN": "t",
                                                                           "FB_PAGE_ID": "p", "IG_USER_ID": "main"})
    carousel._save(tmp_path, {"topics": [], "posts": [{"id": "x1", "slides": 3, "caption": "c", "status": "ready"}]})
    out = carousel.folder(tmp_path) / "x1"
    out.mkdir(parents=True)
    for n in (1, 2, 3):
        (out / f"0{n}.jpg").write_bytes(b"jpg")
    (out / "02.mp4").write_bytes(b"mp4")
    got: dict[str, Any] = {}
    carousel.post(o, "x1", send=lambda files, caption, env, space, videos=None: got.update(v=videos) or "https://ig/x")
    assert got["v"] == {2: out / "02.mp4"}


def test_named_things_get_real_public_domain_media_in_the_videos_and_the_rest_stays_stock(tmp_path: Path) -> None:
    from mira import faceless, pictures
    nasa = Fake("nasa", [item("nasa", "n1", "James Webb Space Telescope mirror", licence="PUBLIC_DOMAIN", licence_url=None)],
                official=True)
    wiki = Fake("wikimedia", [item("wikimedia", "w1", "James Webb Space Telescope model", width=2000)])   # CC BY: not here
    hub = MediaHub([nasa, wiki])
    judge = Judge({1: "James Webb"})
    shots = [{"words": "NASA built the James Webb Space Telescope.", "kind": "clip", "headline": ""},
             {"words": "Most people never look up.", "kind": "clip", "headline": ""}]
    notes = faceless.real_first(judge, shots, hub, tmp_path / "f", "Space", None, fetch=lambda url, **kw: jpeg())
    assert shots[0]["visual"]["media"] == "image" and Path(shots[0]["visual"]["path"]).is_file()
    assert shots[0]["visual"]["source"] == "nasa"                     # the CC BY copy needs a credit: not in videos
    assert "visual" not in shots[1] and notes and "Ada Lee" in notes[0]
    assert ("", "image") not in nasa.searched and ("", "image") not in wiki.searched        # nothing named: no search
    seen = [{k: v for k, v in s.items() if k != "visual"} for s in shots]
    pictures.real_photos(Judge({1: "James Webb"}), seen, hub, tmp_path / "p", fetch=lambda url, **kw: jpeg())
    assert isinstance(seen[0].get("photo"), Path) and seen[0]["photo"].is_file() and "photo" not in seen[1]


def test_video_agents_only_search_when_real_media_is_on(tmp_path: Path) -> None:
    from mira.orchestrator import Orchestrator
    on = Orchestrator.__new__(Orchestrator)
    on.media_hub, on.profile, on.settings = None, {"real_media": True}, SimpleNamespace(
        data_dir=tmp_path, nasa_api_key=None, smithsonian_api_key=None, europeana_api_key=None, visuals=False)
    assert isinstance(on._real_hub(), MediaHub) and on._visual_hub() is None
    on.profile = {}
    assert on._real_hub() is None


def test_a_slide_about_an_idea_still_gets_a_real_photo_search() -> None:
    assert cm.query_for({"photo": "", "picture": "sun rising simple line"}) == "sun rising"
    assert cm.query_for({"photo": "", "picture": "line drawing of dials"}) == "dials"
    assert cm.query_for({"photo": "Google TPU chip", "picture": "chip"}) == "Google TPU chip"
    assert cm.query_for({"photo": "", "picture": "simple line drawing"}) == ""


def test_an_idea_slide_without_photo_words_is_searched_by_its_drawing_words(tmp_path: Path) -> None:
    wiki = Fake("wikimedia", [item("wikimedia", "w1", "Sun rising over the sea", width=2000)])
    got = cm.choose(o_with(Judge({1: "Sun rising"})), "Meaning", [{"heading": "Hope", "text": "Each day is new.",
                    "photo": "", "picture": "sun rising simple line"}], tmp_path, hub=MediaHub([wiki]),
                    fetch=lambda url, **kw: jpeg(), tools=None)
    assert got[0]["media"] == "photo" and ("sun rising", "image") in wiki.searched


def test_the_run_summary_says_how_many_slides_got_real_pictures() -> None:
    assert "none of 5" in cloud.media_said({"slides": [{}] * 5, "media": []})
    assert cloud.media_said({"slides": [{}] * 5, "media": [{"kind": "photo"}, {"kind": "clip"}]}) == \
        "Real pictures: 2 of 5 slides, 1 as a clip."


# ------------------------------------------------------------------ previews: made, shown, never posted

def test_a_preview_has_no_account_key_and_shows_every_slide_with_its_source(tmp_path: Path) -> None:
    seen_env: list[dict[str, str]] = []
    full = {"IG_ACCESS_TOKEN": "t", "IG_USER_ID": "main", "IG_USER_ID_2": "soul", "LINKEDIN_ACCESS_TOKEN": "li",
            "FB_PAGE_ID": "p", "FB_PAGE_ID_MAIN": "pm", "FB_PAGE_TOKEN": "pt", "MIRA_CROSSPOST": "linkedin,facebook",
            "GEMINI_API_KEY": "g", "MAIN_HANDLE": "@me"}
    o = SimpleNamespace(env=dict(full), settings=SimpleNamespace(data_dir=tmp_path, profile={}))

    def writer(o: Any, auto: str, state: Any, day: Any, call: Any, folder: Any) -> dict[str, Any]:
        seen_env.append(dict(o.env))
        return {**post_of(), "cut": 0, "linkedin_text": "Work text"}

    def artist(o: Any, auto: str, post: Any, out: Path) -> list[Path]:
        seen_env.append(dict(o.env))
        out.mkdir(parents=True, exist_ok=True)
        files = [out / f"{i:02d}.jpg" for i in range(1, 7)]
        for f in files:
            f.write_bytes(b"jpg")
        (out / "03.mp4").write_bytes(b"mp4")
        post["media"] = [{"slide": "1", "kind": "photo", "credit": "Ada Lee, CC BY 4.0, https://w/1"},
                         {"slide": "2", "kind": "clip", "credit": "NASA, public domain, https://n/2"}]
        return files

    import datetime as dt
    said = cloud.dry_run(o, "main", dt.date(2026, 12, 27), tmp_path / "out", tmp_path / "cloud", lambda *a, **k: b"",
                         writer, artist)
    assert "posted nothing" in said and "2 of 4 slides, 1 as a clip" in said
    for env in seen_env:
        assert not set(env) & set(cloud.POSTING_KEYS) and env["GEMINI_API_KEY"] == "g" and env["MAIN_HANDLE"] == "@me"
    assert o.env == full                                                # given back after the preview
    page = (tmp_path / "out/2026-12-27/main/README.md").read_text(encoding="utf-8")
    assert "nothing was posted" in page and "![Slide 1](01.jpg)" in page and "![Slide 6](06.jpg)" in page
    assert "Real photo: Ada Lee, CC BY 4.0, https://w/1" in page.split("## Slide 2")[1].split("## Slide 3")[0]
    slide3 = page.split("## Slide 3")[1].split("## Slide 4")[0]
    assert "[Play the clip for slide 3](03.mp4)" in slide3 and "Real clip: NASA" in slide3
    assert "No real photo" in page.split("## Slide 4")[1] and "## LinkedIn text" in page


def test_only_a_preview_may_go_without_reading_instagram(tmp_path: Path) -> None:
    from tests.test_cloud import Writer, scene
    o = scene(tmp_path, Writer())
    o.env = {}                                                          # no Instagram access at all
    o.fetch = lambda url: "Meditations is a book by Marcus Aurelius about Stoic philosophy. " * 80
    import datetime as dt
    with pytest.raises(ValueError):
        cloud.write(o, "soulnity", {"history": [], "day": {}}, dt.date(2026, 12, 27), lambda *a, **k: b"")
    post = cloud.write(o, "soulnity", {"history": [], "day": {}}, dt.date(2026, 12, 27), lambda *a, **k: b"", tmp_path)
    assert post["kind"] == "book"


def test_the_preview_workflow_can_never_post() -> None:
    flow = (ROOT / ".github/workflows/preview.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in flow and "schedule" not in flow and "pull_request" not in flow
    secrets = set(re.findall(r"secrets\.([A-Z_0-9]+)", flow))
    assert secrets == {"GEMINI_API_KEY", "PIXABAY_API_KEY", "MAIN_HANDLE", "SOULNITY_HANDLE"}
    assert " send" not in flow and "dry-run" in flow and "push -q -f" in flow and "previews" in flow
    assert "python -m mira.safety" in flow and "branches-ignore: [previews]" in (ROOT / ".github/workflows/ci.yml").read_text()
