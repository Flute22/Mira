"""Phase 4: media sources, rights and authenticity, and choosing pictures for what is said. No network."""
from __future__ import annotations

import io
import json
from types import SimpleNamespace as W

import pytest

from mira import media_verification as mv
from mira import visual_intelligence as vi
from mira.media_providers import MediaHub, MediaItem, Provider
from mira.media_providers import archives, official
from mira.media_providers.base import CLEAR, REJECTED, REVIEW, Authenticity, Rights, licence_from_url
from mira.retry import ClassifiedError, FailureClass
from mira.timeline_engine import Timeline


def fake_fetch(table: dict[str, object], calls: list | None = None):
    def fetch(url, params=None, headers=None, retries=None, timeout=None, limit=None, **kw):
        if calls is not None:
            calls.append(url)
        for key, body in table.items():
            if key in url:
                if isinstance(body, Exception):
                    raise body
                return body if isinstance(body, bytes) else json.dumps(body).encode()
        raise AssertionError(f"unexpected request {url}")
    return fetch


def jpeg(seed: str = "") -> bytes:
    """A picture with a pattern that depends on `seed` (different seeds look different to the duplicate check)."""
    import random
    from PIL import Image
    rnd = random.Random(seed)
    small = Image.new("L", (8, 8))
    small.putdata([rnd.randrange(256) for _ in range(64)])
    buf = io.BytesIO()
    small.resize((640, 360), Image.NEAREST).convert("RGB").save(buf, "JPEG")
    return buf.getvalue()


NASA_SEARCH = {"collection": {"items": [
    {"data": [{"nasa_id": "PIA11195", "center": "JPL", "title": "James Webb Space Telescope mirror segments",
               "description": "Mirror segments of the James Webb Space Telescope tested at NASA.", "media_type": "image",
               "secondary_creator": "NASA/JPL-Caltech", "date_created": "2008-09-24T16:13:12Z", "keywords": ["James Webb Space Telescope"]}],
     "links": [{"rel": "preview", "href": "https://images-assets.nasa.gov/image/PIA11195/PIA11195~thumb.jpg"}]},
    {"data": [{"nasa_id": "GETTY1", "center": "HQ", "title": "James Webb launch crowd", "description": "Photo © Getty Images, used with permission.",
               "media_type": "image", "secondary_creator": "Getty Images"}], "links": []}]}}


def test_nasa_item_has_provenance_and_clear_rights():
    p = official.NasaProvider(fetch=fake_fetch({"images-api.nasa.gov/search": NASA_SEARCH}), sleep=lambda s: None)
    a, b = p.search_media("James Webb Space Telescope", "image")
    assert a.canonical_url == "https://images.nasa.gov/details/PIA11195" and a.publisher == "NASA (JPL)"
    r = p.verify_rights(a)
    assert r.status == CLEAR and r.basis == "PUBLIC_DOMAIN" and "NASA" in (r.attribution or "")
    assert p.authenticity(a).level == "OFFICIAL_PUBLISHER"
    assert p.verify_rights(b).status == REVIEW                # a third-party notice: a human decides


def test_wikimedia_licences_cc_by_sa_needs_credit_and_nc_is_refused():
    def page(i, lic, url, artist="Jane Doe", restrictions=""):
        return {"title": f"File:Webb{i}.jpg", "index": i, "imageinfo": [{"url": f"https://upload.wikimedia.org/webb{i}.jpg", "mediatype": "BITMAP",
                "descriptionurl": f"https://commons.wikimedia.org/wiki/File:Webb{i}.jpg", "width": 3000, "height": 2000,
                "extmetadata": {"LicenseShortName": {"value": lic}, "LicenseUrl": {"value": url}, "Artist": {"value": f"<a>{artist}</a>"},
                                "Restrictions": {"value": restrictions}, "ObjectName": {"value": f"Webb {i}"}}}]}
    data = {"query": {"pages": {"1": page(1, "CC BY-SA 4.0", "https://creativecommons.org/licenses/by-sa/4.0/"),
                                "2": page(2, "CC BY-NC 2.0", "https://creativecommons.org/licenses/by-nc/2.0/"),
                                "3": page(3, "Public domain", "", artist="NASA"),
                                "4": page(4, "CC BY 4.0", "https://creativecommons.org/licenses/by/4.0/", restrictions="personality rights")}}}
    p = official.WikimediaProvider(fetch=fake_fetch({"wikimedia.org/w/api.php": data}), sleep=lambda s: None)
    items = {i.title: i for i in p.search_media("webb")}
    r = {k: p.verify_rights(v) for k, v in items.items()}
    assert r["Webb 1"].status == CLEAR and r["Webb 1"].basis == "CC_BY_SA" and any("share-alike" in c for c in r["Webb 1"].conditions)
    assert r["Webb 2"].status == REJECTED
    assert r["Webb 3"].status == CLEAR and r["Webb 3"].basis == "PUBLIC_DOMAIN"
    assert r["Webb 4"].status == REVIEW and "personality" in r["Webb 4"].reason
    assert p.authenticity(items["Webb 3"]).level == "MIRROR_OF_OFFICIAL"       # credited to NASA, but a Commons copy


def test_smithsonian_and_met_use_the_cc0_flag_and_the_new_met_endpoint():
    si = {"response": {"rows": [{"id": "x1", "title": "Apollo capsule", "unitCode": "NASM", "content": {
        "descriptiveNonRepeating": {"record_link": "https://si.edu/object/x1", "unit_name": "National Air and Space Museum",
                                    "online_media": {"media": [{"type": "Images", "content": "https://ids.si.edu/x1.jpg", "usage": {"access": "CC0"}}]}},
        "freetext": {}}}, {"id": "x2", "title": "Closed", "content": {"descriptiveNonRepeating": {"online_media": {"media": [
            {"type": "Images", "content": "https://ids.si.edu/x2.jpg", "usage": {"access": "Usage conditions apply"}}]}}, "freetext": {}}}]}}
    calls: list = []
    p = official.SmithsonianProvider(fetch=fake_fetch({"api.si.edu": si}, calls), sleep=lambda s: None)
    a, b = p.search_media("apollo")
    assert p.verify_rights(a).status == CLEAR and p.verify_rights(b).status == REVIEW
    met = official.MetProvider(fetch=fake_fetch({
        "/v1.1/search": {"total": 1, "objectIDs": [436524]},
        "/v1/objects/436524": {"objectID": 436524, "isPublicDomain": True, "primaryImage": "https://images.metmuseum.org/a.jpg",
                               "title": "Sunflowers", "artistDisplayName": "Vincent van Gogh", "objectURL": "https://www.metmuseum.org/art/collection/search/436524",
                               "creditLine": "Rogers Fund", "objectDate": "1887"}}, calls), sleep=lambda s: None)
    (s,) = met.search_media("sunflowers")
    assert any("/v1.1/search" in c for c in calls) and not any(c.endswith("/v1/search") for c in calls)    # the retired endpoint is not used
    assert met.verify_rights(s).basis == "CC0" and met.authenticity(s).level == "OFFICIAL_PUBLISHER"


def test_europeana_maps_rights_urls_and_loc_without_a_clear_statement_goes_to_review():
    eu = {"items": [{"id": "/1/a", "title": ["Apollo film"], "type": "VIDEO", "edmIsShownBy": ["https://m.example/a.mp4"], "dataProvider": ["Museon"],
                     "rights": ["http://creativecommons.org/publicdomain/zero/1.0/"], "guid": "https://www.europeana.eu/item/1/a"},
                    {"id": "/1/b", "title": ["Closed"], "type": "IMAGE", "edmIsShownBy": ["https://m.example/b.jpg"], "dataProvider": ["X"],
                     "rights": ["http://creativecommons.org/licenses/by-nc/4.0/"]}]}
    p = official.EuropeanaProvider(fetch=fake_fetch({"europeana.eu": eu}), sleep=lambda s: None)
    a, b = p.search_media("apollo")
    assert p.verify_rights(a).status == CLEAR and p.verify_rights(b).status == REJECTED
    loc = official.LocProvider(fetch=fake_fetch({"loc.gov/photos": {"results": [
        {"url": "https://www.loc.gov/item/2001/", "title": "Launch", "image_url": ["https://tile.loc.gov/a.jpg"], "rights": ["No known restrictions on publication."]}]}}), sleep=lambda s: None)
    (l,) = loc.search_media("launch")
    assert loc.verify_rights(l).status == REVIEW


def test_internet_archive_needs_an_explicit_licence_and_openverse_is_checked_at_the_source():
    ia = {"response": {"docs": [{"identifier": "a1", "title": "Moon film", "mediatype": "movies", "licenseurl": "https://creativecommons.org/publicdomain/mark/1.0/"},
                                {"identifier": "a2", "title": "Moon reaction compilation", "mediatype": "movies", "collection": ["opensource_movies"]}]}}
    p = archives.InternetArchiveProvider(fetch=fake_fetch({"advancedsearch": ia}), sleep=lambda s: None)
    a, b = p.search_media("moon")
    assert p.verify_rights(a).status == CLEAR and p.verify_rights(b).status == REVIEW
    assert p.authenticity(b).level == "AGGREGATED_REPOST"
    ov_data = {"results": [{"id": "o1", "title": "Webb", "url": "https://flickr.example/o1.jpg", "foreign_landing_url": "https://images.nasa.gov/details/PIA11195",
                            "license": "by", "license_url": "https://creativecommons.org/licenses/by/2.0/", "creator": "NASA Goddard", "source": "nasa"},
                           {"id": "o2", "title": "Webb 2", "url": "https://flickr.example/o2.jpg", "foreign_landing_url": "https://www.flickr.com/photos/1/2",
                            "license": "cc0", "creator": "someone", "source": "flickr"}]}
    nasa = official.NasaProvider(fetch=fake_fetch({"/asset/PIA11195": {"collection": {"items": [{"href": "http://x/PIA11195~orig.jpg"}, {"href": "http://x/metadata.json"}]}},
                                                   "metadata.json": {"AVAIL:Title": "Mirror", "AVAIL:Center": "JPL", "AVAIL:SecondaryCreator": "NASA/JPL-Caltech"}}), sleep=lambda s: None)
    ov = archives.OpenverseProvider(fetch=fake_fetch({"openverse.org": ov_data}), sleep=lambda s: None)
    hub = MediaHub([nasa, ov])
    one, two = ov.search_media("webb")
    r1, r2 = hub.verify(one)[0], hub.verify(two)[0]
    assert r1.status == CLEAR and "original source" in r1.evidence          # re-verified at NASA, not trusted from the index
    assert r2.status == REVIEW and "search index" in r2.reason             # Flickr copy: a person decides, CC0 claim or not


class Fake(Provider):
    media_types = ("image", "video")

    def __init__(self, name, items=None, error=None, **kw):
        super().__init__(sleep=lambda s: None, **kw)
        self.name, self.label, self.items, self.error, self.calls = name, name, items or [], error, 0

    def _search(self, query, media_type, limit):
        self.calls += 1
        if self.error:
            raise self.error
        return list(self.items)

    def rights_of(self, item):
        return Rights(CLEAR, "PUBLIC_DOMAIN", "test", attribution="Test credit")

    def authenticity_of(self, item):
        return Authenticity("OFFICIAL_PUBLISHER", 0.9, "test")


def item(provider, i, title, kind="image", **kw):
    return MediaItem(provider, i, title, kind, f"https://{provider}.example/{i}", original_url=f"https://{provider}.example/{i}.jpg",
                     width=1920, height=1080, **kw)


def test_one_provider_down_never_stops_the_others_and_is_skipped_after_repeated_failures():
    down = Fake("down", error=ClassifiedError(FailureClass.TRANSIENT, "503"))
    good = Fake("good", [item("good", "1", "James Webb Space Telescope")])
    now = [1000.0]
    hub = MediaHub([down, good], down_after=2, cooldown=100, clock=lambda: now[0])
    items, errors = hub.search(["a", "b", "c"])
    assert [i.item_id for i in items] == ["1"] and "down" in errors
    assert hub.status()["down"]["state"] == "DOWN" and hub.status()["good"]["state"] == "OK"
    before = down.calls
    hub.search(["a"])
    assert down.calls == before                                  # skipped while cooling down
    now[0] += 200
    hub.search(["a"])
    assert down.calls > before                                   # tried again later


def test_duplicates_across_sources_are_merged_and_cache_avoids_repeat_requests(tmp_path):
    a = Fake("a", [item("a", "1", "Apollo 11 launch from Cape Kennedy")])
    b = Fake("b", [item("b", "9", "Apollo 11 Launch from Cape Kennedy")])
    assert len(MediaHub([a, b]).search(["apollo"])[0]) == 1
    calls: list = []
    p = official.NasaProvider(fetch=fake_fetch({"images-api.nasa.gov/search": NASA_SEARCH}, calls), cache_dir=tmp_path, sleep=lambda s: None)
    p.search_media("webb"), p.search_media("webb")
    assert len(calls) == 1


def test_rate_limit_waits_between_requests():
    waited: list[float] = []
    t = [0.0]
    p = official.NasaProvider(fetch=fake_fetch({"images-api.nasa.gov/search": NASA_SEARCH}), sleep=lambda s: (waited.append(s), t.__setitem__(0, t[0] + s)),
                              clock=lambda: t[0])
    p.search_media("a"), p.search_media("b")
    assert waited and waited[0] == pytest.approx(0.5, abs=0.01)


def test_bot_check_page_is_a_provider_problem_not_a_crash():
    loc = official.LocProvider(fetch=fake_fetch({"loc.gov": b"<!DOCTYPE html><title>Just a moment...</title>"}), sleep=lambda s: None)
    hub = MediaHub([loc, Fake("ok", [item("ok", "1", "Launch")])])
    items, errors = hub.search(["launch"])
    assert items and "blocking automated requests" in errors["loc"]


# ---------------------------------------------------------------- choosing pictures for what is said

def mapped(text: str, start: float = 0.5):
    out, t = [], start
    for w in text.split():
        out.append((W(text=w), round(t, 2), round(t + 0.3, 2)))
        t += 0.34
    return out


def test_sentences_give_targeted_queries_not_generic_ones():
    n = vi.analyze(mapped("NASA launched the James Webb Space Telescope on Christmas Day 2021."))[0]
    assert n.kind == "archival" and n.media == "video" and 2021 in n.years
    assert n.queries[0] == "NASA James Webb Space Telescope" and all("space" not in q or "Webb" in q or "Telescope" in q for q in n.queries)
    stat = vi.analyze(mapped("Sales grew 45 percent last year."))[0]
    assert stat.kind == "statistic" and stat.numbers == ["45 percent"]
    assert vi.analyze(mapped("Honestly it was a hard week for all of us."))[0].kind == "none"


def test_relevance_prefers_the_actual_subject_over_generic_space_pictures():
    need = vi.analyze(mapped("NASA launched the James Webb Space Telescope on Christmas Day 2021."))[0]
    webb = item("nasa", "1", "James Webb Space Telescope launch", description="NASA launches the James Webb Space Telescope", published="2021-12-25")
    generic = item("x", "2", "Galaxy and stars in outer space", description="a beautiful space background")
    old = item("x", "3", "Apollo 11 launch", description="rocket", published="1969-07-16")
    r = [vi.relevance(i, need) for i in (webb, generic, old)]
    assert r[0] > 0.8 and r[1] < 0.3 and r[2] < 0.3


def test_geometry_keeps_the_face_clear_and_stays_inside_the_frame():
    face = (400.0, 500.0, 280.0, 350.0)
    for layout in ("pip", "overlay"):
        g = vi.geometry(layout, (1080, 1920), face, "SHORT")
        b = g["geometry"]
        if g["layout"] == layout:
            assert not vi._hit((b["x"], b["y"], b["w"], b["h"]), (face[0] - 30, face[1] - 70, face[2] + 60, face[3] + 120))
            assert b["x"] >= 0 and b["x"] + b["w"] <= 1080 and b["y"] + b["h"] <= 1920
    sp = vi.geometry("split", (1080, 1920), face, "SHORT")["speaker"]
    assert sp["cy"] <= face[1] and sp["cy"] + sp["ch"] >= face[1] + face[3] * 0.5        # the face is inside the speaker crop


def hub_of(tmp_path, *providers):
    for p in providers:
        p._fetch = lambda url, **kw: jpeg(url)
    return MediaHub(list(providers))


def run_plan(tmp_path, hub, text, profile="SHORT"):
    tl = Timeline.from_spans([("a", 0.0, 14.0)], (1080, 1920) if profile == "SHORT" else (1920, 1080), profile)
    needs = vi.analyze(mapped(text, 0.6), profile)
    return tl, vi.plan(needs, tl, hub, tmp_path / "media")


SENT = "NASA launched the James Webb Space Telescope on Christmas Day 2021. Sales grew 45 percent last year."


def test_relevant_official_media_is_placed_at_the_spoken_moment_with_provenance(tmp_path):
    nasa = Fake("nasa", [item("nasa", "w1", "James Webb Space Telescope launch", "video", description="NASA launches the James Webb Space Telescope",
                              published="2021-12-25", publisher="NASA (KSC)", creator="NASA")])
    hub = hub_of(tmp_path, nasa)
    tl, vp = run_plan(tmp_path, hub, SENT)
    shots = tl.track("V1")
    assert shots and shots[0].provenance["provider"] == "nasa" and shots[0].license["status"] == "CLEAR"
    need = vp.needs[0]
    assert shots[0].start >= need.anchor - 0.2 and shots[0].start <= need.end                  # at the words, not elsewhere
    assert shots[0].params["label"].startswith("ARCHIVAL")                                   # real publisher: labelled as such
    assert tl.validate() == [] or all("outside" not in p for p in tl.validate())
    kinds = [s.params.get("label") for s in shots]
    assert any(k == "ILLUSTRATIVE GRAPHIC" for k in kinds)                                    # the statistic got a clearly generated graphic
    assert all(c["decision"] in ("INCLUDED", "UNUSED", "REVIEW", "REJECTED", "DUPLICATE") for c in vp.candidates)


def test_all_sources_irrelevant_means_no_picture_not_a_random_one(tmp_path):
    junk = Fake("junk", [item("junk", "1", "Beach sunset with palm trees", description="relaxing holiday"),
                         item("junk", "2", "Office desk with laptop", description="stock photo")])
    tl, vp = run_plan(tmp_path, hub_of(tmp_path, junk), "NASA launched the James Webb Space Telescope on Christmas Day 2021.")
    assert not tl.track("V1") and vp.skipped
    assert all(c["decision"] == "REJECTED" for c in vp.candidates)


def test_unclear_licence_goes_to_review_and_is_never_placed(tmp_path):
    class Unclear(Fake):
        def rights_of(self, item):
            return Rights(REVIEW, "UNKNOWN", "no licence stated")
    p = Unclear("ia", [item("ia", "1", "James Webb Space Telescope launch", "video", description="NASA launches the James Webb Space Telescope")])
    tl, vp = run_plan(tmp_path, hub_of(tmp_path, p), "NASA launched the James Webb Space Telescope on Christmas Day 2021.")
    assert not tl.track("V1")
    assert [c["decision"] for c in vp.candidates] == ["REVIEW"]


def test_a_down_provider_during_planning_does_not_stop_the_edit(tmp_path):
    down = Fake("down", error=ConnectionError("offline"))
    ok = Fake("ok", [item("ok", "1", "James Webb Space Telescope mirror", description="NASA James Webb Space Telescope", published="2021")])
    tl, vp = run_plan(tmp_path, hub_of(tmp_path, down, ok), "The James Webb Space Telescope mirror is gold.")
    assert tl.track("V1") and "down" in vp.provider_errors


def test_pictures_vary_and_never_repeat(tmp_path):
    items = [item("ok", str(i), f"{name} telescope image", description=f"{name} telescope", published="2020")
             for i, name in enumerate(["Hubble", "Webb", "Spitzer", "Chandra"])]
    text = ("The Hubble telescope orbits Earth. The Webb telescope sees infrared light. The Spitzer telescope studied dust. "
            "The Chandra telescope watches x-rays.")
    tl = Timeline.from_spans([("a", 0.0, 30.0)], (1080, 1920), "SHORT")
    vp = vi.plan(vi.analyze(mapped(text, 0.6)), tl, hub_of(tmp_path, Fake("ok", items)), tmp_path / "m")
    shots = tl.track("V1")
    files = [s.params["file"] for s in shots]
    assert len(files) == len(set(files)) and len(files) >= 2
    ops = [s.op for s in shots]
    assert all(not (ops[i] == ops[i + 1] == ops[i + 2]) for i in range(len(ops) - 2))
    assert all(b.start >= a.end for a, b in zip(shots, shots[1:]))


def test_judge_labels_and_refusals():
    it = item("x", "1", "Apollo 11 landing")
    clear, auth_ok = Rights(CLEAR, "PUBLIC_DOMAIN", "ok"), Authenticity("OFFICIAL_PUBLISHER", 0.9, "")
    assert mv.judge(it, clear, auth_ok, "archival", 0.9).label == "ARCHIVAL"
    community = Authenticity("COMMUNITY_HOSTED", 0.4, "")
    assert mv.judge(it, clear, community, "archival", 0.9).decision == "REVIEW"            # a real event, but not from the publisher
    assert mv.judge(it, clear, community, "scientific", 0.9).label == "ILLUSTRATIVE"
    assert mv.judge(it, Rights(REJECTED, "CC_BY_NC", "nc"), auth_ok, "scientific", 0.9).decision == "REJECTED"
    assert mv.judge(it, clear, Authenticity("AGGREGATED_REPOST", 0.8, ""), "scientific", 0.9).decision == "REJECTED"
    assert licence_from_url("https://creativecommons.org/licenses/by-sa/4.0/") == "CC_BY_SA"


def test_greetings_and_holidays_are_not_subjects_to_search_for():
    needs = vi.analyze(mapped("Our crew just wanted to say Happy Thanksgiving to all our friends."))
    assert needs[0].entities == [] and needs[0].kind in ("none", "concept")


def test_one_unfetchable_museum_object_does_not_fail_the_whole_source():
    calls = {"n": 0}

    def fetch(url, params=None, **kw):
        if "v1.1/search" in url:
            return b'{"objectIDs": [1, 2]}'
        calls["n"] += 1
        if url.endswith("/1"):
            raise ClassifiedError(FailureClass.PERMANENT, 'HTTP 404: {"message":"Not a valid object"}')
        return json.dumps({"objectID": 2, "title": "Vase", "primaryImage": "https://x/y.jpg", "objectURL": "https://met/2",
                           "isPublicDomain": True}).encode()
    items = official.MetProvider(fetch=fetch, sleep=lambda s: None).search_media("vase", "image", 5)
    assert [i.item_id for i in items] == ["2"]
