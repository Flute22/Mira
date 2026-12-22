"""Agent 5's intelligent editor, end to end through the real pipeline (fake speech recogniser, real FFmpeg)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import World, needs_ffmpeg
from mira import timeline_engine as te
from mira.agents import agent5_video_production as a5

WORDS = [(0.3, 0.7, "Hello", .95), (0.8, 1.1, "um", .9), (1.2, 1.7, "today", .95), (1.8, 2.2, "the", .9),
         (2.3, 2.6, "the", .9), (2.7, 3.2, "telescope", .95), (4.9, 5.3, "works.", .95)]       # 1.7 s thinking pause


def fake_words(path, language, detail=False):
    return WORDS if detail else [w[:3] for w in WORDS]


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


@needs_ffmpeg
def test_smart_edit_full_workflow(world: World):
    world.orch.word_source = fake_words
    wf = world.to_recording()
    take = world.recording(seconds=6)
    original = a5.file_sha256(take)
    world.orch.produce(wf[:8], [take])
    db = world.orch.db
    master = db.one("SELECT * FROM a5_render_outputs ORDER BY created_at DESC")
    assert master["state"] == "READY_FOR_REVIEW"
    report = json.loads(db.one("SELECT report_json FROM a5_qa_reports WHERE master_version_id = ?",
                               (master["master_version_id"],))["report_json"])
    assert report["caption_source"].startswith("transcript (original")
    assert report["captions_need_review"] is False
    smart = report["smart_edit"]
    assert smart["level"] == "balanced" and smart["timeline_problems"] == []
    assert smart["speech"][0]["applied"] >= 3 and smart["speech"][0]["removed_seconds"] > 1.0
    # decisions and timeline items are on record
    kinds = {r["kind"] for r in db.all("SELECT kind FROM a5_edit_decisions")}
    assert {"hesitation", "stutter", "pause"} <= kinds
    assert db.one("SELECT COUNT(*) AS n FROM a5_timeline_items WHERE track = 'V0'")["n"] >= 2
    # captions say what was said, and nothing that was cut
    srt = next(Path(world.settings.output_dir).rglob("*.srt")).read_text(encoding="utf-8")
    assert "Hello" in srt and "telescope" in srt and " um" not in srt.lower()
    assert srt.lower().count("the the") == 0
    assert a5.file_sha256(take) == original                    # the original recording is untouched
    # approval and handoff to Agent 6 still work
    world.orch.decide(world.pending("G4")["approval_id"], "APPROVED", actor_id="creator")
    assert db.one("SELECT state FROM a5_render_outputs WHERE master_version_id = ?",
                  (master["master_version_id"],))["state"] == "APPROVED"


@needs_ffmpeg
def test_no_speech_recogniser_is_said_out_loud_and_captions_are_marked(world: World):
    world.orch.word_source = lambda *a, **k: None
    wf = world.to_recording()
    world.orch.produce(wf[:8], [world.recording(seconds=6)])
    db = world.orch.db
    report = json.loads(db.one("SELECT report_json FROM a5_qa_reports")["report_json"])
    assert report["caption_source"] == "approved script"
    assert report["captions_need_review"] is True
    assert any("no speech recogniser" in n for n in report["smart_edit"]["notes"])


@needs_ffmpeg
def test_review_queue_and_resolution(world: World):
    words = [(0.3, 0.7, "It", .9), (0.8, 1.2, "is", .9), (1.3, 1.6, "like,", .9), (1.7, 2.1, "good", .9)]
    world.orch.word_source = lambda p, l, d=False: words
    wf = world.to_recording()
    world.orch.settings = world.orch.settings.__class__(**{**world.orch.settings.__dict__, "edit_level": "conservative"})
    world.orch.produce(wf[:8], [world.recording(seconds=3)])
    db = world.orch.db
    project = db.one("SELECT project_id FROM a5_edit_projects")["project_id"]
    queue = te.review_queue(db, project)
    assert queue and queue[0]["kind"] == "edit"                 # conservative level: "like," waits for a human
    te.resolve_review(db, "edit", queue[0]["id"], "approve")
    assert not [q for q in te.review_queue(db, project) if q["id"] == queue[0]["id"]]


# ---------------------------------------------------------------- visuals through the real pipeline

VWORDS = [(0.3, 0.6, "Hello", .95), (0.7, 1.0, "um", .9), (1.1, 1.5, "NASA", .95), (1.6, 2.0, "launched", .95),
          (2.1, 2.2, "the", .9), (2.3, 2.6, "James", .95), (2.7, 3.0, "Webb", .95), (3.1, 3.5, "Space", .95),
          (3.6, 4.2, "Telescope.", .95), (4.4, 4.7, "It", .9), (4.8, 5.2, "works", .95), (5.3, 5.8, "well.", .95)]


def _hub():
    from test_media import Fake, item, jpeg
    from mira.media_providers import MediaHub
    from mira.media_providers.base import REVIEW, Authenticity, Rights

    class Murky(Fake):                      # a source whose licence is unclear: its picture must never be used
        def rights_of(self, i):
            return Rights(REVIEW, "UNKNOWN", "licence not stated")

    good = Fake("nasa", [item("nasa", "w1", "James Webb Space Telescope launch", description="NASA launches the James Webb "
                                                                                    "Space Telescope", published="2021-12-25",
                              publisher="NASA", creator="NASA")])
    murky = Murky("blog", [item("blog", "b1", "James Webb Space Telescope photo", description="NASA James Webb Space Telescope")])
    for p in (good, murky):
        p._fetch = lambda url, **kw: jpeg(url)
    return MediaHub([good, murky]), murky


@needs_ffmpeg
def test_visuals_are_placed_licensed_recorded_and_reach_the_handoff(world: World):
    hub, murky = _hub()
    world.orch.word_source = lambda p, l, d=False: VWORDS if d else [w[:3] for w in VWORDS]
    world.orch.media_hub = hub
    wf = world.to_recording()
    take = world.recording(seconds=7)
    original = a5.file_sha256(take)
    world.orch.produce(wf[:8], [take])
    db = world.orch.db
    master = db.one("SELECT * FROM a5_render_outputs ORDER BY created_at DESC")
    report = json.loads(db.one("SELECT report_json FROM a5_qa_reports WHERE master_version_id = ?",
                               (master["master_version_id"],))["report_json"])
    vis = report["smart_edit"]["visuals"]
    assert vis["used"] >= 1 and vis["credits"]
    assert report["editorial_qa"]["production_ready"] in (True, False) and "checks" in report["editorial_qa"]
    # the picture is on the timeline with where it came from and under what licence
    item_row = db.one("SELECT * FROM a5_timeline_items WHERE track = 'V1'")
    assert "nasa" in item_row["provenance_json"] and "PUBLIC_DOMAIN" in item_row["license_json"]
    # the unclear-licence candidate waited for a human and was never used
    cands = {r["provider"]: r["decision"] for r in db.all("SELECT provider, decision FROM a5_media_candidates")}
    assert cands.get("blog") == "REVIEW" and cands.get("nasa") == "INCLUDED"
    assert not db.all("SELECT * FROM a5_assets WHERE path LIKE '%blog_%'")
    # Agent 6's handoff lists the picture's licence next to the speaker's
    world.orch.decide(world.pending("G4")["approval_id"], "APPROVED", actor_id="creator")
    h = a5.build_handoff(db, master["master_version_id"], approval_ref="test", approved_at="2026-01-01T00:00:00Z")
    bases = {r["rights_basis"] for r in h["licence_and_attribution_records"]}
    assert "PUBLIC_DOMAIN" in bases and "CREATOR_OWNED" in bases
    assert a5.file_sha256(take) == original


@needs_ffmpeg
def test_all_sources_failing_never_stops_the_edit(world: World):
    from test_media import Fake
    from mira.media_providers import MediaHub
    from mira.retry import ClassifiedError, FailureClass
    hub = MediaHub([Fake("a", error=ClassifiedError(FailureClass.TRANSIENT, "503")), Fake("b", error=RuntimeError("boom"))])
    world.orch.word_source = lambda p, l, d=False: VWORDS if d else [w[:3] for w in VWORDS]
    world.orch.media_hub = hub
    wf = world.to_recording()
    world.orch.produce(wf[:8], [world.recording(seconds=7)])
    db = world.orch.db
    assert db.one("SELECT state FROM a5_render_outputs")["state"] == "READY_FOR_REVIEW"
    report = json.loads(db.one("SELECT report_json FROM a5_qa_reports")["report_json"])
    assert report["smart_edit"]["visuals"]["used"] == 0
    assert report["smart_edit"]["visuals"]["provider_errors"]
