"""End-to-end test of the six agents with a fake Gemini and a generated test video.

No network and no API keys needed. Real FFmpeg is used when installed.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from mira.agents import agent1_trend_research as a1
from mira.agents import agent6_seo_publishing as a6
from mira.config import Settings, load_profile
from mira.llm import LLMError, _extract_json
from mira.orchestrator import Orchestrator
from mira.store import Store

NEWS_RSS = b"""<?xml version="1.0"?><rss><channel>
<item><title>India launches new AI mission for farmers</title>
<link>https://example.com/ai-farmers</link><description>The plan gives free AI tools to 1 lakh farmers.</description></item>
<item><title>Bad link item</title><link>http://insecure.example.com/x</link></item>
</channel></rss>"""

ARXIV_ATOM = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><id>http://arxiv.org/abs/2612.00001v1</id><title>Small models that reason</title>
<summary>We show a small model can match larger ones on maths.</summary></entry></feed>"""


class FakeLLM:
    """Returns canned JSON based on which agent is asking."""

    def __init__(self) -> None:
        self.calls = 0

    def generate_json(self, prompt: str, *, temperature: float = 0.4) -> Any:
        self.calls += 1
        if "Pick the" in prompt:
            return [
                {"title": "AI help for farmers", "angle": "Free AI for 1 lakh farmers",
                 "novelty": 8, "relevance": 9, "clarity": 8, "evidence": 7, "sources": [0]},
                {"title": "No source topic", "angle": "x", "novelty": 9, "relevance": 9,
                 "clarity": 9, "evidence": 9, "sources": [99]},
            ]
        if "fact-checker" in prompt:
            return {"facts": [{"id": "F1", "text": "The plan gives free AI tools to 1 lakh farmers.",
                               "source": 0, "confidence": "high"},
                              {"id": "F9", "text": "Bad source", "source": 7}],
                    "uncertain": [], "summary": "India has a new AI plan for farmers."}
        if "script that a creator will record" in prompt:
            return {"hook": "Farmers just got free AI.",
                    "lines": [{"text": "Farmers just got free AI.", "on_screen": "Free AI", "facts": []},
                              {"text": "One lakh farmers get free AI tools.", "on_screen": "1 lakh", "facts": ["F1"]},
                              {"text": "Follow for more simple AI news.", "on_screen": "Follow", "facts": []}],
                    "caption": "Free AI for farmers", "hashtags": ["#AI", "farming"],
                    "youtube_title": "Free AI tools for farmers", "youtube_description": "What it means."}
        raise AssertionError("unexpected prompt")


@pytest.fixture()
def orch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Orchestrator:
    def fake_request(url: str, **_: Any) -> bytes:
        if "news.google.com" in url:
            return NEWS_RSS
        if "arxiv.org" in url:
            return ARXIV_ATOM
        raise AssertionError(url)

    monkeypatch.setattr(a1, "request", fake_request)
    monkeypatch.setattr("mira.agents.agent3_research_factcheck.request",
                        lambda url, **_: b"<html><body>The plan gives free AI tools.</body></html>")
    settings = Settings(gemini_api_key="test", gemini_model="gemini-2.5-flash-lite",
                        youtube_api_key=None, data_dir=tmp_path, output_dir=tmp_path / "out",
                        profile=load_profile(tmp_path / "missing.json"))
    o = Orchestrator(settings, Store(tmp_path / "mira.db"))
    o._llm = FakeLLM()
    return o


def test_agent1_skips_insecure_links_and_dedupes(orch: Orchestrator) -> None:
    first = a1.run(orch.settings, orch.store)
    assert [i.url for i in first] == ["https://example.com/ai-farmers", "https://arxiv.org/abs/2612.00001v1"]
    assert a1.run(orch.settings, orch.store) == []  # already seen


def test_gates_block_skipping_steps(orch: Orchestrator) -> None:
    [tid] = orch.discover()
    with pytest.raises(PermissionError):
        orch.research(tid)  # G1 not passed
    orch.store.decide("topic", tid, True)
    did = orch.research(tid)
    with pytest.raises(PermissionError):
        orch.write_script(did)  # G2 not passed


def test_topics_without_real_sources_are_dropped(orch: Orchestrator) -> None:
    ids = orch.discover()
    assert len(ids) == 1
    assert orch.store.get_topic(ids[0])["title"] == "AI help for farmers"


def test_dossier_keeps_only_sourced_facts(orch: Orchestrator) -> None:
    [tid] = orch.discover()
    orch.store.decide("topic", tid, True)
    d = orch.store.get_dossier(orch.research(tid))
    assert [f["id"] for f in d["body"]["facts"]] == ["F1"]


def test_script_rejects_unknown_fact_ids(orch: Orchestrator) -> None:
    from mira.agents.agent4_scriptwriting import _validate
    with pytest.raises(LLMError):
        _validate({"hook": "h", "lines": [{"text": "x", "facts": ["F7"]}], "caption": "c",
                   "hashtags": [], "youtube_title": "t", "youtube_description": "d"}, {"F1"})


def test_handoffs_use_blueprint_envelope(orch: Orchestrator) -> None:
    orch.discover()
    with orch.store.connect() as db:
        env = json.loads(db.execute("SELECT envelope_json FROM messages LIMIT 1").fetchone()[0])
    for key in ("schema_version", "message_id", "idempotency_key", "correlation_id", "producer",
                "consumer", "message_type", "created_at", "payload_schema_version", "payload",
                "payload_checksum"):
        assert key in env
    assert len(env["payload_checksum"]) == 64


def test_daily_limit_stops_calls(orch: Orchestrator) -> None:
    for _ in range(3):
        orch.store.use_call("gemini", 3)
    with pytest.raises(RuntimeError):
        orch.store.use_call("gemini", 3)


def test_extract_json_handles_fences() -> None:
    assert _extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    with pytest.raises(LLMError):
        _extract_json("not json")


needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg not installed")


def _make_recording(path: Path) -> None:
    """3 s tone, 2 s silence, 3 s tone, on a 1280x720 test picture."""
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=30:duration=8",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
         "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=2",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
         "-filter_complex", "[1:a][2:a][3:a]concat=n=3:v=0:a=1[a]",
         "-map", "0:v", "-map", "[a]",
         "-c:v", "libx264", "-c:a", "aac", "-shortest", str(path)], check=True)


@needs_ffmpeg
def test_full_flow_to_publish_package(orch: Orchestrator, tmp_path: Path) -> None:
    from mira.agents.agent5_video_production import probe_duration

    [tid] = orch.discover()
    orch.store.decide("topic", tid, True)                     # G1
    did = orch.research(tid)
    orch.store.decide("dossier", did, True)                   # G2
    sid = orch.write_script(did, "reel", 30)
    orch.store.decide("script", sid, True)                    # G3

    rec = tmp_path / "my recording.mp4"                       # space in name on purpose
    _make_recording(rec)
    before = rec.read_bytes()
    vid = orch.edit_video(sid, rec)
    out = Path(orch.store.get_video(vid)["output_path"])

    assert rec.read_bytes() == before                         # original untouched
    from mira.agents.agent5_video_production import Options, speech_segments
    segs = speech_segments(rec, probe_duration(rec), Options())
    assert probe_duration(out) < 7.0, f"pause not cut, speech found at {segs}"
    info = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
         "-of", "json", str(out)], capture_output=True, text=True, check=True).stdout)
    assert info["streams"][0] == {"width": 1080, "height": 1920}

    with pytest.raises(PermissionError):
        orch.publish(vid, "youtube", confirmed=True)          # G4 not passed
    orch.store.decide("video", vid, True)                     # G4
    with pytest.raises(PermissionError):
        orch.publish(vid, "youtube", confirmed=False)         # G5 not confirmed

    folder = orch.package(vid, "instagram")
    post = json.loads((folder / "post.json").read_text())
    assert "#AI" in post["caption"] and "##" not in post["caption"]


@needs_ffmpeg
def test_unclear_upload_is_never_retried(orch: Orchestrator, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    [tid] = orch.discover()
    orch.store.decide("topic", tid, True)
    did = orch.research(tid); orch.store.decide("dossier", did, True)
    sid = orch.write_script(did, "reel", 30); orch.store.decide("script", sid, True)
    rec = tmp_path / "r.mp4"; _make_recording(rec)
    vid = orch.edit_video(sid, rec, captions=False); orch.store.decide("video", vid, True)

    def boom(*_: Any) -> str:
        raise ConnectionResetError("network cut")
    monkeypatch.setitem(a6.UPLOADERS, "instagram", boom)
    with pytest.raises(a6.PublishError, match="unknown"):
        orch.publish(vid, "instagram", confirmed=True)
    with pytest.raises(RuntimeError, match="already sent"):
        orch.publish(vid, "instagram", confirmed=True)
    with pytest.raises(PermissionError, match="platforms list"):   # YouTube is off by default
        orch.publish(vid, "youtube", confirmed=True)


def test_shortlist_export_import_roundtrip(orch: Orchestrator, tmp_path: Path) -> None:
    ids = orch.discover()
    md = orch.export_shortlist(ids, tmp_path / "shortlists")
    assert "AI help for farmers" in md.read_text()
    other = Orchestrator(orch.settings, Store(tmp_path / "laptop.db"))
    assert len(other.import_shortlist(md.with_suffix(".json"))) == 1
    assert other.import_shortlist(md.with_suffix(".json")) == []  # no duplicates
