"""The web app: access code, home-network limit, buttons, upload and video. Services are faked (conftest)."""

from __future__ import annotations

import json
import threading
import time
from http.client import HTTPConnection
from typing import Any, Iterator

import pytest

from conftest import World, needs_ffmpeg
from mira import web
from mira.config import ConfigError

CODE = "test-code-123"


class Client:
    def __init__(self, port: int) -> None:
        self.port, self.cookie = port, ""

    def request(self, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None):
        con = HTTPConnection("127.0.0.1", self.port, timeout=30)
        head = {"X-Mira": "1", "Cookie": self.cookie, **(headers or {})}
        data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
        con.request(method, path, data, head)
        res = con.getresponse()
        out = res.read()
        con.close()
        return res.status, res.headers, out

    def login(self, code: str = CODE) -> int:
        status, headers, _ = self.request("POST", "/api/login", {"code": code})
        if status == 200:
            self.cookie = headers["Set-Cookie"].split(";")[0]
        return status

    def state(self) -> dict[str, Any]:
        return json.loads(self.request("GET", "/api/state")[2])

    def finish(self) -> dict[str, Any]:
        for _ in range(3000):
            state = self.state()
            if not state["job"]["running"]:
                return state
            time.sleep(0.1)
        raise AssertionError("job did not finish")

    def act(self, **body: Any) -> dict[str, Any]:
        status, _, out = self.request("POST", "/api/action", body)
        assert status == 202, out
        return self.finish()


@pytest.fixture
def client(world: World) -> Iterator[Client]:
    app = web.App(CODE, world.new_orchestrator)
    server = web.make_server(app, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield Client(server.server_address[1])
    server.shutdown()
    server.server_close()


def test_nothing_works_without_the_code(client: Client) -> None:
    assert client.request("GET", "/")[0] == 200                       # only the sign-in page
    assert client.request("GET", "/api/state")[0] == 401
    assert client.request("GET", "/video?id=abcdef")[0] == 401
    assert client.request("POST", "/api/action", {"kind": "discover"})[0] == 401
    assert client.request("POST", "/api/upload?id=abcdef&name=a.mp4", b"x")[0] == 401
    assert client.login("wrong-code") == 401
    assert client.login() == 200
    assert client.request("GET", "/api/state")[0] == 200


def test_repeated_wrong_codes_are_stopped(client: Client) -> None:
    for _ in range(5):
        assert client.login("wrong-code") == 401
    assert client.login() == 429


def test_short_code_is_refused(world: World) -> None:
    for code in ("", "123"):
        with pytest.raises(ValueError):
            web.App(code, world.new_orchestrator)


def test_only_home_network_and_own_page(client: Client) -> None:
    for ip in ("127.0.0.1", "192.168.1.20", "10.0.0.4", "172.16.3.9", "::ffff:192.168.0.5"):
        assert web.is_home_address(ip)
    for ip in ("8.8.8.8", "1.1.1.1", "::ffff:8.8.8.8", "evil.example.com"):
        assert not web.is_home_address(ip)
    client.login()
    assert client.request("GET", "/api/state", headers={"Host": "evil.example.com"})[0] == 403
    assert client.request("POST", "/api/action", {"kind": "discover"}, headers={"X-Mira": ""})[0] == 403


def test_find_topics_then_pick_and_reject(client: Client, world: World) -> None:
    client.login()
    state = client.act(kind="discover")
    g1 = state["approvals"][0]
    assert g1["gate"] == "G1" and g1["topics"][0]["score_total"] > 0

    # A stale page (wrong checksum) can't decide, and nothing changes.
    state = client.act(kind="decide", id=g1["id"], verb="approve", topics=[1], checksum="000000000000")
    assert not state["job"]["ok"] and state["approvals"][0]["gate"] == "G1"

    state = client.act(kind="decide", id=g1["id"], verb="approve", topics=[1], checksum=g1["checksum"])
    g2 = state["approvals"][0]
    assert state["job"]["ok"] and g2["gate"] == "G2" and "VERIFIED" in g2["text"]

    state = client.act(kind="decide", id=g2["id"], verb="reject", message="not for me", checksum=g2["checksum"])
    assert state["job"]["ok"] and not state["approvals"] and not state["workflows"]
    assert world.ig.uploads == 0


@needs_ffmpeg
def test_upload_recording_and_watch_video(client: Client, world: World) -> None:
    wf = world.to_recording()
    client.login()
    assert "Shot 1" in client.state()["workflows"][0]["brief"]
    take = world.recording().read_bytes()
    assert client.request("POST", f"/api/upload?id={wf}&name=notes.txt", take)[0] == 400
    assert client.request("POST", f"/api/upload?id={wf}&name=take.mp4&style=pink", take)[0] == 400
    assert client.request("POST", f"/api/upload?id={wf}&name=take.mp4&style=visual", take)[0] == 202
    g4 = client.finish()["approvals"][0]
    assert g4["gate"] == "G4" and g4["has_video"]

    status, headers, body = client.request("GET", f"/video?id={g4['id']}")
    assert status == 200 and headers["Content-Type"] == "video/mp4" and len(body) == int(headers["Content-Length"])
    status, headers, part = client.request("GET", f"/video?id={g4['id']}", headers={"Range": "bytes=0-99"})
    assert status == 206 and part == body[:100] and headers["Content-Range"] == f"bytes 0-99/{len(body)}"
    assert world.ig.uploads == 0

    # Back to the recording step from the video, then the same recording edited again in the other look.
    assert client.state()["workflows"][0]["has_recording"]
    state = client.act(kind="back", to="record", id=wf)
    assert state["job"]["ok"] and state["workflows"][0]["state"] == "RECORDING_PRODUCTION" and not state["approvals"]
    assert client.request("POST", "/api/action", {"kind": "reedit", "id": wf, "style": "pink"})[0] == 400
    state = client.act(kind="reedit", id=wf, style="black")
    assert state["job"]["ok"] and state["approvals"][0]["gate"] == "G4"


def test_a_closed_topic_can_be_restored(client: Client, world: World) -> None:
    client.login()
    g1 = client.act(kind="discover")["approvals"][0]
    g2 = client.act(kind="decide", id=g1["id"], verb="approve", topics=[1], checksum=g1["checksum"])["approvals"][0]
    wf = client.state()["workflows"][0]["id"]
    state = client.act(kind="cancel", id=wf)
    assert not state["workflows"] and not state["approvals"] and state["closed"][0]["id"] == wf
    state = client.act(kind="reopen", id=wf)
    assert state["job"]["ok"] and not state["closed"] and state["workflows"][0]["state"] == "RESEARCH_REVIEW"
    assert state["approvals"], (state["job"], state["workflows"], state["closed"])
    again = state["approvals"][0]
    assert again["gate"] == "G2" and again["id"] != g2["id"]
    state = client.act(kind="decide", id=again["id"], verb="approve", checksum=again["checksum"])
    assert state["job"]["ok"] and state["approvals"][0]["gate"] == "G3"
    g3 = state["approvals"][0]                                       # a rejected topic stays closed
    state = client.act(kind="decide", id=g3["id"], verb="reject", message="no", checksum=g3["checksum"])
    assert not state["closed"]


def test_you_can_ask_for_your_own_topic(client: Client, world: World) -> None:
    client.login()
    state = client.act(kind="discover", message="study  tips")
    assert state["job"]["ok"] and state["approvals"][0]["gate"] == "G1"
    wf = state["workflows"][0]["id"]
    o = world.new_orchestrator()
    profile = o._search_profile(wf)
    assert profile["search_queries"] == ["study tips AI"] and profile["sources"] == ["google_news"]


def test_search_settings_can_be_changed_and_bad_ones_refused(world: World, tmp_path) -> None:
    path = tmp_path / "mira.settings.json"
    path.write_text('{"region": "IN"}', encoding="utf-8")
    app = web.App(CODE, world.new_orchestrator, settings_path=path)
    app.save_settings({"search_queries": ["AI tools"], "sources": ["hackernews"], "feeds": {"x": ["file:///c"]}})
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved == {"region": "IN", "search_queries": ["AI tools"], "sources": ["hackernews"]}
    for bad in ({"sources": []}, {"sources": ["myspace"]}, {"search_queries": []}, {"ai_terms": "AI"}):
        with pytest.raises(ConfigError):
            app.save_settings(bad)
    assert json.loads(path.read_text(encoding="utf-8")) == saved and not list(tmp_path.glob("*.new"))


def test_settings_need_the_code(client: Client) -> None:
    assert client.request("GET", "/api/settings")[0] == 401
    assert client.request("POST", "/api/settings", {"sources": ["arxiv"]})[0] == 401


def test_all_carousel_slides_download_as_one_zip(tmp_path, monkeypatch):
    import io
    import zipfile
    from mira import carousel, web

    folder = tmp_path / "carousels" / "p1"
    folder.mkdir(parents=True)
    for n in (1, 2, 3):
        (folder / f"{n:02d}.jpg").write_bytes(b"jpg")
    monkeypatch.setattr(carousel, "slide_path",
                        lambda d, post, n, space="soulnity": folder / f"{n:02d}.jpg" if post == "p1" and 1 <= n <= 3 else None)
    sent = {}

    class Fake(web.Handler):
        def __init__(self):
            self.app = type("A", (), {"make": lambda s: type("O", (), {"settings": type("S", (), {"data_dir": tmp_path})()})()})()

        def _send(self, code, body, kind, extra=None):
            sent.update(code=code, body=body, kind=kind)

    handler = Fake()
    handler._carousel(web.urlsplit("/carousel?id=p1&all=1"))
    assert sent["kind"] == "application/zip"
    assert sorted(zipfile.ZipFile(io.BytesIO(sent["body"])).namelist()) == [
        "soulnity-01.jpg", "soulnity-02.jpg", "soulnity-03.jpg"]


@needs_ffmpeg
def test_faceless_option_from_the_app(client: Client, world: World, tmp_path, monkeypatch) -> None:
    from test_faceless import _world
    wf = _world(world, tmp_path, monkeypatch=monkeypatch)
    client.login()
    item = client.state()["workflows"][0]
    assert "faceless" in item and isinstance(item["faceless"]["notes"], list)
    state = client.act(kind="faceless", id=wf)
    assert state["job"]["ok"], state["job"]
    assert state["approvals"][0]["gate"] == "G4" and state["approvals"][0]["has_video"]
