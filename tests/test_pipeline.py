"""The whole Mira pipeline through the orchestrator: gates G1-G6, handoffs, failures and recovery.

Every external service is faked (see conftest.py). Tests that render video need FFmpeg.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from conftest import World, needs_ffmpeg
from mira import contracts
from mira.agents import agent1_trend_research as a1
from mira.agents import agent6_seo_publishing as a6
from mira.orchestrator import Blocked, OrchestratorError
from mira.retry import ClassifiedError, FailureClass
from mira.util import later


# ---------------------------------------------------------------- the happy path

@needs_ffmpeg
def test_full_flow_from_topics_to_lesson(world: World) -> None:
    o = world.orch
    wf = o.discover()
    assert world.state(wf) == "TOPIC_REVIEW"
    assert "1." in o.show(world.pending("G1")["approval_id"])

    o.decide(world.pending("G1")["approval_id"], "SELECT", actor_id="creator", topics=[1])
    assert world.state(wf) == "RESEARCH_REVIEW"
    dossier = o.show(world.pending("G2")["approval_id"])
    assert "VERIFIED" in dossier and "news-one.example.com" in dossier

    o.decide(world.pending("G2")["approval_id"], "APPROVED", actor_id="creator")
    assert world.state(wf) == "SCRIPT_REVIEW"
    o.decide(world.pending("G3")["approval_id"], "APPROVED", actor_id="creator")
    assert world.state(wf) == "RECORDING_PRODUCTION"
    brief = o.brief_file(wf)
    assert brief.is_file() and "Shot 1" in brief.read_text()

    o.produce(wf[:8], [world.recording()])
    assert world.state(wf) == "VIDEO_REVIEW"
    assert "1080x1920" in o.show(world.pending("G4")["approval_id"])
    o.decide(world.pending("G4")["approval_id"], "APPROVED", actor_id="creator")
    assert world.state(wf) == "PUBLISH_REVIEW"
    assert "Instagram" in o.show(world.pending("G5")["approval_id"])

    result = o.decide(world.pending("G5")["approval_id"], "APPROVED", actor_id="creator")
    assert "instagram.com/reel/test1" in result
    assert world.state(wf) == "PUBLISHED" and world.ig.uploads == 1

    assert o.analytics(min_age_hours=0)
    assert world.state(wf) == "ANALYTICS_REVIEW"
    assert "1200 views" in o.show(world.pending("G6")["approval_id"])
    o.decide(world.pending("G6")["approval_id"], "APPROVED", actor_id="creator")
    assert o.db.one("SELECT decision FROM a6_learning_reviews")["decision"] == "ACCEPTED"

    # Every handoff went through the outbox, was validated and delivered once.
    rows = o.db.all("SELECT message_type, state FROM orchestrator_outbox")
    assert {r["state"] for r in rows} == {"DELIVERED"}
    assert {r["message_type"] for r in rows} >= {"TrendCandidateBatch", "TopicShortlist", "ApprovedDossierHandoff",
                                                  "ApprovedScriptHandoff", "ApprovedMasterHandoff",
                                                  "PlatformPublishingPackage", "AnalyticsSnapshot"}
    assert o.db.one("SELECT COUNT(*) AS n FROM orchestrator_inbox")["n"] == len(rows)
    # Free: nothing ever cost money, and the audit log saw every step.
    assert o.db.one("SELECT COALESCE(SUM(cost_minor), 0) AS c FROM orchestrator_budget_reservations")["c"] == 0
    assert o.db.one("SELECT COUNT(*) AS n FROM audit_events WHERE actor_type = 'human'")["n"] >= 6


# ---------------------------------------------------------------- approvals

def test_only_you_can_approve(world: World) -> None:
    world.to_g1()
    a = world.pending("G1")["approval_id"]
    for actor in ("agent2", "orchestrator", "", "system"):
        with pytest.raises(PermissionError):
            world.orch.decide(a, "SELECT", actor_id=actor, topics=[1])


def test_decision_rules(world: World) -> None:
    world.to_g1()
    a = world.pending("G1")["approval_id"]
    with pytest.raises(OrchestratorError, match="G1 takes"):
        world.orch.decide(a, "APPROVED", actor_id="creator")
    with pytest.raises(OrchestratorError, match="short note"):
        world.orch.decide(a, "REJECT", actor_id="creator")
    with pytest.raises(OrchestratorError, match="Say which topic"):
        world.orch.decide(a, "SELECT", actor_id="creator")
    with pytest.raises(OrchestratorError, match="No topic number 9"):
        world.orch.decide(a, "SELECT", actor_id="creator", topics=[9])
    with pytest.raises(OrchestratorError, match="changed"):
        world.orch.decide(a, "SELECT", actor_id="creator", topics=[1], expected_checksum="deadbeef")


def test_same_decision_twice_is_not_repeated(world: World) -> None:
    world.to_g2()
    a = world.orch.db.one("SELECT approval_id FROM orchestrator_approvals WHERE gate = 'G1'")["approval_id"]
    assert "Already recorded" in world.orch.decide(a, "SELECT", actor_id="creator", topics=[1])
    assert world.orch.db.one("SELECT COUNT(*) AS n FROM research_requests")["n"] == 1
    with pytest.raises(OrchestratorError, match="already"):
        world.orch.decide(a, "REJECT", actor_id="creator", comments="no")


def test_expired_approval_cannot_be_used(world: World) -> None:
    world.to_g1()
    a = world.pending("G1")["approval_id"]
    with world.orch.db.tx() as con:
        con.execute("UPDATE orchestrator_approvals SET expires_at = ? WHERE approval_id = ?", (later(hours=-1), a))
    with pytest.raises(OrchestratorError, match="expired"):
        world.orch.decide(a, "SELECT", actor_id="creator", topics=[1])


def test_picking_two_topics_forks_a_second_workflow(world: World) -> None:
    wf = world.to_g1()
    world.orch.decide(world.pending("G1")["approval_id"], "SELECT", actor_id="creator", topics=[1, 2])
    child = world.orch.db.one("SELECT * FROM orchestrator_workflows WHERE parent_workflow_id = ?", (wf,))
    assert child and child["state"] == "RESEARCH_REVIEW" and world.state(wf) == "RESEARCH_REVIEW"
    assert len([a for a in world.orch.pending() if a["gate"] == "G2"]) == 2


def test_defer_then_resume_topics(world: World) -> None:
    wf = world.to_g1()
    a = world.pending("G1")["approval_id"]
    world.orch.decide(a, "DEFER", actor_id="creator")
    assert world.state(wf) == "PAUSED"
    world.orch.resume(wf[:8], actor_id="creator")
    assert world.state(wf) == "TOPIC_REVIEW"
    world.orch.decide(a, "SELECT", actor_id="creator", topics=[1])
    assert world.state(wf) == "RESEARCH_REVIEW"


def test_reject_topics_closes_workflow(world: World) -> None:
    wf = world.to_g1()
    world.orch.decide(world.pending("G1")["approval_id"], "REJECT", actor_id="creator", comments="not today")
    assert world.state(wf) == "CANCELLED"
    assert world.orch.db.one("SELECT COUNT(*) AS n FROM a2_editorial_feedback WHERE action = 'REJECTED'")["n"] >= 1


def test_fact_sheet_revision_makes_a_new_version(world: World) -> None:
    wf = world.to_g2()
    first = world.pending("G2")
    world.orch.decide(first["approval_id"], "REQUEST_DEEPER_RESEARCH", actor_id="creator", comments="dig deeper")
    second = world.pending("G2")
    assert second["version_id"] != first["version_id"] and world.state(wf) == "RESEARCH_REVIEW"
    old = world.orch.db.get("dossier_versions", "version_id", first["version_id"])
    assert old["state"] in ("REVISION_REQUESTED", "SUPERSEDED")
    depths = [r["depth_level"] for r in world.orch.db.all("SELECT depth_level FROM research_jobs")]
    assert len(depths) == 2 and max(depths) >= 2 and max(depths) > min(depths)


def test_script_that_needs_facts_goes_back_to_research(world: World) -> None:
    wf = world.to_g2()
    first = world.pending("G2")["version_id"]
    world.model.script_mode = "needs_research"
    world.orch.decide(world.pending("G2")["approval_id"], "APPROVED", actor_id="creator")
    assert world.state(wf) == "RESEARCH_REVIEW"
    assert world.pending("G2")["version_id"] != first


def test_clickbait_script_stops_and_resumes_after_fix(world: World) -> None:
    wf = world.to_g2()
    world.model.script_mode = "clickbait"
    with pytest.raises(Blocked, match="clickbait"):
        world.orch.decide(world.pending("G2")["approval_id"], "APPROVED", actor_id="creator")
    row = world.orch.find_workflow(wf)
    assert row["state"] == "BLOCKED" and "clickbait" in row["blocked_reason"]
    world.model.script_mode = "good"
    world.orch.resume(wf[:8], actor_id="creator")
    assert world.state(wf) == "SCRIPT_REVIEW"


def test_script_prompt_carries_the_script_guide(world: World) -> None:
    world.to_g3()
    prompt = world.model.script_prompts[-1]
    assert "Think first" in prompt and "Words: the most important rule" in prompt
    assert "Example 1" not in prompt                   # examples are for reading, never copied into scripts


def _script_body(world: World) -> dict:
    v = world.orch.db.get("a4_script_versions", "version_id", world.pending("G3")["version_id"])
    return json.loads(v["content_json"])


def test_flat_script_gets_one_rewrite(world: World) -> None:
    wf = world.to_g2()
    world.model.script_mode = "flat"
    world.orch.decide(world.pending("G2")["approval_id"], "APPROVED", actor_id="creator")
    assert world.state(wf) == "SCRIPT_REVIEW"
    assert world.model.calls.count("agent4") == 2
    assert "style: flat filler" in world.model.script_prompts[-1]
    flags = _script_body(world)["content_warnings_or_review_flags"]
    assert not any("filler" in f for f in flags)


def test_flat_script_after_rewrite_is_flagged_not_blocked(world: World) -> None:
    wf = world.to_g2()
    world.model.script_mode = "flat_always"
    world.orch.decide(world.pending("G2")["approval_id"], "APPROVED", actor_id="creator")
    assert world.state(wf) == "SCRIPT_REVIEW"           # style never blocks; you see it before approving
    flags = _script_body(world)["content_warnings_or_review_flags"]
    assert any(f.startswith("style:") and "hey guys" in f for f in flags)


def test_script_revision(world: World) -> None:
    wf = world.to_g3()
    first = world.pending("G3")
    world.orch.decide(first["approval_id"], "REQUEST_REVISIONS", actor_id="creator", comments="shorter please")
    assert world.state(wf) == "SCRIPT_REVIEW" and world.pending("G3")["version_id"] != first["version_id"]


# ---------------------------------------------------------------- discovery failures

def test_one_source_down_still_gives_topics(world: World) -> None:
    world.broken = {"arxiv"}
    world.to_g1()
    payload = json.loads(world.orch.db.one("SELECT payload_json FROM a2_shortlists")["payload_json"])
    assert any("arxiv" in x for x in payload["collection_limitations"])


def test_nothing_new_with_one_source_down_is_not_a_failure(world: World) -> None:
    world.to_g1()
    world.broken = {"gdelt"}
    again = world.orch.discover()                       # every story was seen by the first run
    assert world.state(again) == "CANCELLED"


def test_all_sources_down_blocks_then_resume_works(world: World) -> None:
    world.broken = {s.key for s in a1.REGISTRY}
    with pytest.raises(Blocked):
        world.orch.discover()
    wf = world.orch.workflows(True)[-1]
    assert wf["state"] == "BLOCKED" and "No trend source" in wf["blocked_reason"]
    world.broken = set()
    world.orch.resume(wf["workflow_id"][:8], actor_id="creator")
    assert world.state(wf["workflow_id"]) == "TOPIC_REVIEW"


def test_brief_model_hiccup_is_retried(world: World) -> None:
    world.model.fail_next = ClassifiedError(FailureClass.TRANSIENT, "503 from model")
    wf = world.to_g1()
    assert world.state(wf) == "TOPIC_REVIEW"


def test_quota_exhausted_pauses_the_model(world: World) -> None:
    world.model.fail_next = ClassifiedError(FailureClass.QUOTA_EXHAUSTED, "quota exhausted")
    with pytest.raises(Blocked):
        world.orch.discover()
    wf = world.orch.workflows(True)[-1]
    assert wf["blocked_owner"] == "you"
    assert world.orch.budget.paused("gemini")
    with pytest.raises(OrchestratorError, match="quota"):
        world.orch.resume(wf["workflow_id"][:8], actor_id="creator")


def test_daily_model_limit_keeps_it_free(tmp_path: Path) -> None:
    w = World(tmp_path, daily_limits={"gemini": 0, "google_news": 20, "arxiv": 10, "gdelt": 10, "openalex": 10,
                                       "crossref": 10, "youtube": 20})
    with pytest.raises(Blocked, match="Daily limit"):
        w.orch.discover()
    assert w.model.calls == []


# ---------------------------------------------------------------- outbox / inbox

def test_same_message_key_with_new_content_is_refused(world: World) -> None:
    wf = world.to_g1()
    row = world.orch.db.one("SELECT * FROM orchestrator_outbox WHERE message_type = 'TopicShortlist'")
    payload = json.loads(row["envelope_json"])["payload"]
    payload["diversity_notes"] = ["changed"]
    with pytest.raises(contracts.ContractError):
        world.orch._send(wf, producer="agent2", consumer="orchestrator", message_type="TopicShortlist",
                         payload=payload, key=row["idempotency_key"])


def test_redelivered_message_is_ignored(world: World) -> None:
    world.to_g1()
    with world.orch.db.tx() as con:
        con.execute("UPDATE orchestrator_outbox SET state = 'PENDING' WHERE message_type = 'TopicShortlist'")
    assert world.orch.dispatch()["duplicate"] == 1
    assert len([a for a in world.orch.pending() if a["gate"] == "G1"]) == 1


def test_broken_message_goes_to_dead_letter(world: World) -> None:
    wf = world.to_g1()
    row = world.orch.db.one("SELECT * FROM orchestrator_outbox WHERE message_type = 'TopicShortlist'")
    env = json.loads(row["envelope_json"])
    env["payload"]["recommended_topics"] = "not a list"
    with world.orch.db.tx() as con:
        con.execute("UPDATE orchestrator_outbox SET state = 'PENDING', idempotency_key = 'other', envelope_json = ? "
                    "WHERE message_id = ?", (json.dumps(env), row["message_id"]))
    assert world.orch.dispatch()["dead_letter"] == 1
    assert world.state(wf) == "BLOCKED"


# ---------------------------------------------------------------- control

def test_pause_resume_cancel(world: World) -> None:
    wf = world.to_g2()
    world.orch.pause(wf[:8], actor_id="creator", reason="busy")
    assert world.state(wf) == "PAUSED"
    world.orch.resume(wf[:8], actor_id="creator")
    assert world.state(wf) == "RESEARCH_REVIEW"
    world.orch.cancel(wf[:8], actor_id="creator", reason="not needed")
    assert world.state(wf) == "CANCELLED" and not world.orch.pending()


def test_source_recheck_finds_changes(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    wf = world.to_g3()
    assert "nothing changed" in world.orch.recheck(wf[:8])
    import conftest
    monkeypatch.setitem(conftest.PAGES, "https://news-one.example.com/ai-farmers", "Page removed. " * 30)
    assert "changed" in world.orch.recheck(wf[:8])


def test_backup_and_restore_check(world: World) -> None:
    world.to_g1()
    path = world.orch.backup()
    assert path.is_file()
    report = world.orch.restore_check()
    assert report["ok"] is True


def test_shortlist_export_and_import(world: World, tmp_path: Path) -> None:
    wf = world.to_g1()
    file = world.orch.export_shortlist(wf, tmp_path / "shortlists")
    other = World(tmp_path / "laptop")
    new_wf = other.orch.import_shortlist(file)
    assert other.state(new_wf) == "TOPIC_REVIEW" and other.pending("G1")
    with pytest.raises(OrchestratorError, match="already loaded"):
        other.orch.import_shortlist(file)


# ---------------------------------------------------------------- video and publishing

@needs_ffmpeg
def test_changed_video_file_cannot_be_approved(world: World) -> None:
    world.to_g4()
    a = world.pending("G4")
    path = Path(world.orch.db.one("SELECT s.path FROM a5_render_outputs o JOIN a5_assets s ON "
                                  "s.asset_id = o.asset_id WHERE o.master_version_id = ?",
                                  (a["version_id"],))["path"])
    path.write_bytes(path.read_bytes() + b"x")
    with pytest.raises(OrchestratorError, match="changed"):
        world.orch.decide(a["approval_id"], "APPROVED", actor_id="creator")


@needs_ffmpeg
def test_video_notes_are_read_and_the_video_is_edited_again(world: World) -> None:
    wf = world.to_g4()
    first = world.pending("G4")["approval_id"]
    said = world.orch.decide(first, "REQUEST_REVISIONS", actor_id="creator", comments="cut my first word")
    assert "Cut the first word" in said and world.state(wf) == "VIDEO_REVIEW"
    assert world.pending("G4")["approval_id"] != first
    starts = world.orch.db.all("SELECT t.source_start FROM a5_timeline_segments t JOIN a5_edit_projects p ON "
                               "p.project_id = t.project_id WHERE p.workflow_id = ? AND t.position = 0 "
                               "ORDER BY p.created_at", (wf,))
    assert starts[-1]["source_start"] > starts[0]["source_start"]     # the cut part is gone

    world.model.video_plan = {"cannot": ["add music"]}                  # nothing it can do: says so
    said = world.orch.decide(world.pending("G4")["approval_id"], "REQUEST_REVISIONS", actor_id="creator",
                             comments="add music")
    assert "add music" in said and world.state(wf) == "RECORDING_PRODUCTION"
    world.orch.produce(wf[:8], [world.recording("take2.mp4")])
    assert world.state(wf) == "VIDEO_REVIEW"


@needs_ffmpeg
def test_unclear_upload_is_checked_never_repeated(world: World) -> None:
    wf = world.to_g5()
    world.ig.mode = "timeout_after_upload"
    with pytest.raises(Blocked, match="unknown"):
        world.orch.decide(world.pending("G5")["approval_id"], "APPROVED", actor_id="creator")
    op = world.orch.db.one("SELECT * FROM a6_publish_operations")
    assert op["state"] == "UNKNOWN" and op["upload_ref"] == "container-1"
    assert world.orch.publish_due() == []                       # never re-uploads an unclear post
    assert "Still unclear" in world.orch.reconcile()[0]
    world.ig.found = {"published": True, "remote_id": "ig-1", "url": "https://www.instagram.com/reel/test1/"}
    assert "Published" in world.orch.reconcile()[0]
    assert world.state(wf) == "PUBLISHED" and world.ig.uploads == 1


@needs_ffmpeg
def test_refused_token_blocks_for_you_then_resume_posts(world: World) -> None:
    wf = world.to_g5()
    world.ig.mode = "permission"
    with pytest.raises(Blocked):
        world.orch.decide(world.pending("G5")["approval_id"], "APPROVED", actor_id="creator")
    row = world.orch.find_workflow(wf)
    assert row["state"] == "BLOCKED" and row["blocked_owner"] == "you"
    world.ig.mode = "ok"
    world.orch.resume(wf[:8], actor_id="creator")
    assert world.state(wf) == "PUBLISHED" and world.ig.uploads == 1


@needs_ffmpeg
def test_published_post_is_never_posted_twice(world: World) -> None:
    world.to_g5()
    world.orch.decide(world.pending("G5")["approval_id"], "APPROVED", actor_id="creator")
    op = world.orch.db.one("SELECT operation_id FROM a6_publish_operations")["operation_id"]
    assert a6.execute(world.orch.db, op, env={}, uploaders={"INSTAGRAM": world.ig.upload}) == "PUBLISHED"
    assert world.ig.uploads == 1


@needs_ffmpeg
def test_scheduled_post_waits_and_revoke_cancels_it(world: World) -> None:
    wf = world.to_g5()
    world.orch.repackage(wf[:8], "instagram", schedule=later(hours=5))
    msg = world.orch.decide(world.pending("G5")["approval_id"], "APPROVED", actor_id="creator")
    assert "publish-due" in msg
    assert world.orch.publish_due() == [] and world.ig.uploads == 0
    world.orch.revoke(world.orch.db.one("SELECT approval_id FROM a6_publish_operations")["approval_id"],
                      actor_id="creator", reason="changed my mind")
    assert world.orch.db.one("SELECT state FROM a6_publish_operations")["state"] == "CANCELLED"
    assert world.ig.uploads == 0


@needs_ffmpeg
def test_manual_upload_path(tmp_path: Path) -> None:
    w = World(tmp_path, publish_mode="manual")
    wf = w.to_g5()
    msg = w.orch.decide(w.pending("G5")["approval_id"], "APPROVED", actor_id="creator")
    assert "Upload it yourself" in msg and w.ig.uploads == 0
    op = w.orch.db.one("SELECT operation_id FROM a6_publish_operations")["operation_id"]
    w.orch.manual_done(op[:8], "https://www.instagram.com/reel/manual1/")
    assert w.state(wf) == "PUBLISHED"


@needs_ffmpeg
def test_no_platform_for_this_shape_blocks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    w = World(tmp_path)
    caps = json.loads(json.dumps(a6.capabilities()))
    caps["platforms"]["INSTAGRAM"]["aspect_ratios"] = ["16:9"]
    monkeypatch.setattr(a6, "capabilities", lambda: caps)
    wf = w.to_g4()
    with pytest.raises(Blocked, match="No turned-on platform"):
        w.orch.decide(w.pending("G4")["approval_id"], "APPROVED", actor_id="creator")
    assert w.state(wf) == "BLOCKED"


@needs_ffmpeg
def test_go_back_from_the_video_to_recording_or_script(world: World) -> None:
    o = world.orch
    wf = world.to_g4()
    first = world.pending("G4")["approval_id"]
    assert o.last_recording(wf)

    # Back to recording: the video is set aside and the recording step is open again.
    o.back_to_recording(wf, actor_id="creator")
    assert world.state(wf) == "RECORDING_PRODUCTION"
    assert o.db.one("SELECT state FROM orchestrator_approvals WHERE approval_id = ?", (first,))["state"] != "PENDING"

    # The same recording again, in the other look, without uploading it again.
    o.reedit(wf, actor_id="creator", style="visual")
    assert world.state(wf) == "VIDEO_REVIEW" and world.pending("G4")["approval_id"] != first
    o.reedit(wf, actor_id="creator", style="black")          # straight from the video step too
    assert world.state(wf) == "VIDEO_REVIEW"
    with pytest.raises(OrchestratorError):
        o.reedit(wf, actor_id="creator", style="pink")

    # Back to the script: a new version comes up for review; once approved, recording opens again.
    o.back_to_script(wf, actor_id="creator", notes="Make the ending shorter.")
    assert world.state(wf) == "SCRIPT_REVIEW"
    o.decide(world.pending("G3")["approval_id"], "APPROVED", actor_id="creator")
    assert world.state(wf) == "RECORDING_PRODUCTION"
    with pytest.raises(OrchestratorError):
        o.back_to_recording(world.to_g1(), actor_id="creator")


@needs_ffmpeg
def test_go_back_from_the_post_step_before_posting(tmp_path: Path) -> None:
    world = World(tmp_path, publish_mode="manual")
    o = world.orch
    wf = world.to_g5()
    o.decide(world.pending("G5")["approval_id"], "APPROVED", actor_id="creator")   # manual: waiting for your link
    assert world.state(wf) == "PUBLISHING"
    o.reedit(wf, actor_id="creator", style="visual")
    assert world.state(wf) == "VIDEO_REVIEW" and world.ig.uploads == 0
    assert o.db.one("SELECT COUNT(*) AS n FROM a6_publish_operations WHERE state = 'CANCELLED'")["n"] == 1
    o.decide(world.pending("G4")["approval_id"], "APPROVED", actor_id="creator")
    assert world.state(wf) == "PUBLISH_REVIEW"


@needs_ffmpeg
def test_the_visual_look_can_ask_for_its_pictures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mira import pictures
    from mira.agents import agent5_video_production as a5
    world = World(tmp_path)
    wf = world.to_g4()
    asked = []
    monkeypatch.setattr(pictures, "build", lambda db, model, *rest: asked.append(model) or [])
    real = a5.produce

    def produce(*args: Any, **kwargs: Any) -> str:
        kwargs["opt"].shots({}, 1.0)          # what the renderer does once it finds a face in the take
        return real(*args, **kwargs)

    monkeypatch.setattr(a5, "produce", produce)
    world.orch.reedit(wf, actor_id="creator", style="visual")
    assert asked and hasattr(asked[0], "generate_json")
