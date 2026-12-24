import json

import pytest

from mira import crosspost

ENV = {"MIRA_CROSSPOST": "facebook,linkedin", "IG_USER_ID": "main", "IG_USER_ID_2": "soul",
       "IG_ACCESS_TOKEN": "user-token-123", "LINKEDIN_ACCESS_TOKEN": "linkedin-token-123"}


def fake(calls):
    def send(url, **kw):
        calls.append((url, kw))
        head = {}
        if "me/accounts" in url:
            body = {"data": [{"id": "soulpage", "access_token": "s", "instagram_business_account": {"id": "soul"}},
                             {"id": "mainpage", "access_token": "m", "instagram_business_account": {"id": "main"}}]}
        elif "userinfo" in url:
            body = {"sub": "me"}
        elif "videos?action=initializeUpload" in url:
            body = {"value": {"video": "urn:li:video:1", "uploadToken": "",
                              "uploadInstructions": [{"uploadUrl": "https://up/1", "firstByte": 0, "lastByte": 2}]}}
        elif "images?action=initializeUpload" in url:
            body = {"value": {"image": "urn:li:image:1", "uploadUrl": "https://up/1"}}
        else:
            body, head = {"id": "new1"}, {"X-RestLi-Id": "urn:li:share:9", "ETag": "e1"}
        return 201, head, json.dumps(body).encode()
    return send


def files(tmp_path, n=2):
    out = []
    for i in range(n):
        out.append(tmp_path / f"{i}.jpg")
        out[-1].write_bytes(b"abc")
    return out


def test_off_until_switched_on_and_soulnity_stays_off_linkedin(tmp_path):
    calls = []
    assert crosspost.share(files(tmp_path), "c", {**ENV, "MIRA_CROSSPOST": ""}, send=fake(calls)) == {}
    assert not calls and crosspost.targets(ENV, "soulnity") == ["facebook"]


def test_pictures_go_to_the_main_page_and_profile(tmp_path):
    calls = []
    out = crosspost.share(files(tmp_path), "Read (this) #ai", ENV, send=fake(calls))
    assert out["facebook"]["link"].endswith("new1") and "urn:li:share:9" in out["linkedin"]["link"]
    urls = [u for u, _ in calls]
    assert any("mainpage/feed" in u for u in urls) and not any("soulpage" in u for u in urls)
    post = json.loads(calls[-1][1]["data"])
    assert post["commentary"] == "Read \\(this\\) #ai" and len(post["content"]["multiImage"]["images"]) == 2


def test_reels_go_as_video(tmp_path):
    calls = []
    out = crosspost.share(files(tmp_path, 1), "c", ENV, video=True, send=fake(calls))
    assert all("link" in r for r in out.values())
    assert any("mainpage/videos" in u for u, _ in calls)
    assert any("finalizeUpload" in u for u, _ in calls)


def test_a_failure_is_noted_and_hides_tokens(tmp_path):
    def broken(url, **kw):
        raise ValueError("bad linkedin-token-123")

    out = crosspost.share(files(tmp_path), "c", ENV, send=broken)
    assert "[hidden]" in out["linkedin"]["problem"] and "didn't go out" in crosspost.said(out)


def pdf_calls(tmp_path, answer):
    doc = tmp_path / "post.pdf"
    doc.write_bytes(b"%PDF")
    calls = []

    def send(url, **kw):
        calls.append((url, kw))
        if "documents?action=initializeUpload" in url:
            return 200, {}, json.dumps({"value": {"document": "urn:li:document:1", "uploadUrl": "https://up/1"}}).encode()
        if "/rest/documents/" in url:
            return 200, {}, b'{"status": "AVAILABLE"}'
        if "rest/posts" in url and isinstance(answer, Exception):
            raise answer
        return 201, {"x-restli-id": "urn:li:share:9"}, b'{"sub": "me"}'

    return calls, lambda space="main": crosspost.linkedin([doc], "c", ENV, space, False, send=send, title="Learn", sleep=lambda s: None)


def test_a_pdf_goes_out_as_a_document(tmp_path):
    calls, go = pdf_calls(tmp_path, None)
    assert "urn:li:share:9" in go()
    post = json.loads(calls[-1][1]["data"])
    assert post["content"] == {"media": {"id": "urn:li:document:1", "title": "Learn"}}
    assert any(u == "https://up/1" and kw["data"] == b"%PDF" for u, kw in calls)
    calls.clear()
    with pytest.raises(ValueError):
        go("soulnity")
    assert not calls


def test_unclear_and_clear_answers_from_linkedin(tmp_path):
    from mira.http import HttpError
    for answer in (HttpError(None, "network error: timed out"), HttpError(502, "bad gateway"), RuntimeError("cut off")):
        with pytest.raises(crosspost.Unclear):
            pdf_calls(tmp_path, answer)[1]()
    with pytest.raises(HttpError):
        pdf_calls(tmp_path, HttpError(401, "expired"))[1]()
    assert pdf_calls(tmp_path, HttpError(422, "DUPLICATE_POST"))[1]() == ""      # it is there already


def test_unclear_and_clear_answers_from_facebook(tmp_path):
    from mira.http import HttpError

    def go(step, answer):
        calls = []
        ok = fake(calls)

        def send(url, **kw):
            if step in url:
                raise answer
            return ok(url, **kw)
        return crosspost.facebook(files(tmp_path), "c", ENV, "main", False, send=send)

    for answer in (HttpError(None, "timed out"), HttpError(500, "oops"), HttpError(400, '{"error": {"is_transient": true}}')):
        with pytest.raises(crosspost.Unclear):
            go("/feed", answer)
    with pytest.raises(HttpError):
        go("/feed", HttpError(403, "no permission"))
    with pytest.raises(HttpError):                          # the hidden photos: nothing is up, so it may be tried again
        go("/photos", HttpError(500, "oops"))
