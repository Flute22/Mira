"""Orchestrator (blueprint doc 18): the only part that moves work between agents.

What it owns:
- Workflows and their lifecycle (doc 23), one per topic; extra picked topics fork child workflows.
- Tasks with stable idempotency keys, recorded attempts and bounded retries (only TRANSIENT/RATE_LIMITED).
- The transactional outbox and consumer inbox for every handoff (MessageEnvelope + payload contract).
- Approvals G1-G6: bound to the exact version, checksum and scope; no self-approval; revoke and expiry.
- Blocking with a reason and an owner, pause/resume/cancel, and resume checks (approval, source, budget).

Agents never call each other. Every message is validated, stored first, then delivered.
"""

from __future__ import annotations

import json
import re
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable

from . import cinema, contracts, crosspost, faceless, framing, pictures, top_reels, video_notes
from .agents import agent1_trend_research as a1
from .agents import agent2_topic_intelligence as a2
from .agents import agent3_research_factcheck as a3
from .agents import agent4_scriptwriting as a4
from .agents import agent5_video_production as a5
from .edit_planner import LEVELS as a5_levels
from .agents import agent6_seo_publishing as a6
from .budget import Budget
from .config import Settings
from .db import Database, audit, backup, insert, restore_check, transition
from .llm import Gemini, ModelGateway
from .retry import DELIVERY_POLICY, RETRYABLE, ClassifiedError, FailureClass, RetryPolicy, classify
from .util import canonical_json, checksum, checksum_file, later, new_id, now, parse_time, ref_uri, sha256_text, \
    utc_now

log = logging.getLogger(__name__)

ACTOR = "orchestrator"
NOT_HUMAN = {"orchestrator", "system", "agent1", "agent2", "agent3", "agent4", "agent5", "agent6"}
TASK_POLICY = RetryPolicy(max_attempts=3, base_seconds=2.0, cap_seconds=60.0)
TERMINAL = {"CANCELLED", "FAILED"}

GATE_DECISIONS = {
    "G1": {"SELECT", "REJECT", "DEFER", "MORE_RESEARCH", "ANGLE_REVISION"},
    "G2": {"APPROVED", "REQUEST_REVISIONS", "REQUEST_DEEPER_RESEARCH", "REJECTED"},
    "G3": {"APPROVED", "REQUEST_REVISIONS", "REJECTED"},
    "G4": {"APPROVED", "REQUEST_REVISIONS", "REJECTED"},
    "G5": {"APPROVED", "REQUEST_REVISIONS", "REJECTED"},
    "G6": {"APPROVED", "REJECTED"},
}
NEEDS_COMMENT = {"REJECT", "MORE_RESEARCH", "ANGLE_REVISION", "REQUEST_REVISIONS", "REQUEST_DEEPER_RESEARCH",
                 "REJECTED"}
APPROVAL_STATE = {"SELECT": "APPROVED", "MORE_RESEARCH": "APPROVED", "ANGLE_REVISION": "APPROVED",
                  "APPROVED": "APPROVED", "REJECT": "REJECTED", "REJECTED": "REJECTED",
                  "REQUEST_REVISIONS": "REVISION_REQUESTED", "REQUEST_DEEPER_RESEARCH": "REVISION_REQUESTED"}
POST_STAGES = ("PLATFORM_PACKAGING", "PUBLISH_REVIEW", "PUBLISHING")
REVIEW_STAGE = {"G1": "TOPIC_REVIEW", "G2": "RESEARCH_REVIEW", "G3": "SCRIPT_REVIEW", "G4": "VIDEO_REVIEW",
                "G5": "PUBLISH_REVIEW", "G6": "ANALYTICS_REVIEW"}
WENT_BACK = "You went back to recording."
GATE_NAMES = {"G1": "topic", "G2": "fact sheet", "G3": "script", "G4": "edited video", "G5": "post",
              "G6": "lesson"}
ENTITY_TABLES = {"shortlist": ("a2_shortlists", "shortlist_id"),
                 "dossier_version": ("dossier_versions", "version_id"),
                 "script_version": ("a4_script_versions", "version_id"),
                 "master_version": ("a5_render_outputs", "master_version_id"),
                 "package_version": ("a6_package_versions", "package_version_id")}


class OrchestratorError(RuntimeError):
    """A plain message for you: what is wrong and what to do."""


class Blocked(OrchestratorError):
    def __init__(self, workflow_id: str, message: str):
        super().__init__(message)
        self.workflow_id = workflow_id


class Orchestrator:
    def __init__(self, settings: Settings, *, db: Database | None = None, model: Any = None,
                 env: dict[str, str] | None = None, collectors: dict[str, Callable] | None = None,
                 apify_collectors: dict[str, Callable] | None = None,
                 fetch: Callable | None = None, search: Callable | None = None,
                 uploaders: dict[str, Callable] | None = None, checkers: dict[str, Callable] | None = None,
                 fetchers: dict[str, Callable] | None = None, transcriber: Callable | None = None,
                 word_source: Callable | None = None, media_hub: Any = None,
                 faceless_tools: dict[str, Any] | None = None, sleep: Callable[[float], None] = time.sleep):
        self.settings = settings
        self.profile = settings.profile
        self.db = db or Database(settings.data_dir / "mira.sqlite3")
        self.budget = Budget(self.db, self.profile["daily_limits"])
        self.env = dict(os.environ) if env is None else env
        self._model, self._gateway = model, None
        self.collectors, self.fetch, self.search = collectors, fetch, search
        self.apify_collectors = apify_collectors
        self.uploaders, self.checkers, self.fetchers = uploaders, checkers, fetchers
        self.transcriber = transcriber
        self.word_source = word_source
        self.media_hub = media_hub
        self.faceless_tools = faceless_tools or {}      # tests swap in a voice, stock search and renderer
        self.sleep = sleep
        self._dispatching = False
        a6.load_capabilities(self.db)

    # ------------------------------------------------------------------ plumbing

    @property
    def gateway(self) -> ModelGateway:
        if self._gateway is None:
            model = self._model or Gemini(self.settings.require_gemini(), self.settings.gemini_model)
            other = None if self._model else Gemini(self.settings.require_gemini(), self.settings.gemini_fallback_model)
            self._gateway = ModelGateway(self.db, model, self.budget, sleep=self.sleep, fallback=other)
        return self._gateway

    def _wf(self, wf_id: str) -> dict[str, Any]:
        return self.db.get("orchestrator_workflows", "workflow_id", wf_id)

    def _options(self, wf_id: str) -> dict[str, Any]:
        return json.loads(self._wf(wf_id)["options_json"] or "{}")

    def _new_workflow(self, subject: str, *, parent: str | None = None, state: str = "CREATED",
                      options: dict[str, Any] | None = None) -> str:
        wf_id = new_id()
        with self.db.tx() as con:
            insert(con, "orchestrator_workflows", {
                "workflow_id": wf_id, "parent_workflow_id": parent, "correlation_id": new_id(), "state": state,
                "subject": subject[:200], "options_json": json.dumps(options or {}), "created_at": now(),
                "updated_at": now()})
            insert(con, "orchestrator_workflow_stages", {"stage_id": new_id(), "workflow_id": wf_id, "stage": state,
                                                         "entered_at": now()})
            audit(con, actor_type="orchestrator", actor_id=ACTOR, action="WORKFLOW_CREATED" if not parent
                  else "WORKFLOW_FORKED", entity_type="workflow", entity_id=wf_id,
                  details={"parent": parent, "state": state, "subject": subject[:200]})
        return wf_id

    def _move(self, wf_id: str, to: str, reason: str = "", *, actor_type: str = "orchestrator",
              actor_id: str = ACTOR, extra: dict[str, Any] | None = None) -> None:
        if self._wf(wf_id)["state"] == to:
            return
        with self.db.tx() as con:
            transition(con, "orchestrator_workflows", wf_id, to, actor_type=actor_type, actor_id=actor_id,
                       correlation_id=self._wf_corr(con, wf_id), reason=reason, extra=extra)
            insert(con, "orchestrator_workflow_stages", {"stage_id": new_id(), "workflow_id": wf_id, "stage": to,
                                                         "entered_at": now()})

    @staticmethod
    def _wf_corr(con: Any, wf_id: str) -> str:
        return con.execute("SELECT correlation_id FROM orchestrator_workflows WHERE workflow_id = ?",
                           (wf_id,)).fetchone()[0]

    def _set(self, table: str, entity_id: str, to: str, reason: str = "", actor_id: str = ACTOR) -> None:
        """Idempotent lifecycle step: does nothing if the record is already in `to`."""
        from .db import STATEFUL
        key = STATEFUL[table][0]
        if self.db.get(table, key, entity_id)["state"] == to:
            return
        with self.db.tx() as con:
            transition(con, table, entity_id, to, actor_type="orchestrator", actor_id=actor_id, reason=reason)

    def _block(self, wf_id: str, exc: BaseException, action: str, args: dict[str, Any]) -> str:
        failure = classify(exc)
        owner = "you" if failure in (FailureClass.PERMISSION, FailureClass.POLICY, FailureClass.QUOTA_EXHAUSTED,
                                     FailureClass.VALIDATION, FailureClass.AMBIGUOUS_SIDE_EFFECT) else "mira"
        reason = f"{exc}"[:600] or type(exc).__name__
        wf = self._wf(wf_id)
        fields = {"blocked_reason": f"{failure.value}: {reason}", "blocked_owner": owner,
                  "resume_action_json": json.dumps({"name": action, "args": args})}
        if wf["state"] in ("BLOCKED", "PAUSED") or wf["state"] in TERMINAL:
            with self.db.tx() as con:
                con.execute("UPDATE orchestrator_workflows SET blocked_reason = ?, blocked_owner = ?, "
                            "resume_action_json = ?, updated_at = ? WHERE workflow_id = ?",
                            (*fields.values(), now(), wf_id))
                audit(con, actor_type="orchestrator", actor_id=ACTOR, action="WORKFLOW_BLOCK_UPDATED",
                      entity_type="workflow", entity_id=wf_id, details=fields)
        else:
            self._move(wf_id, "BLOCKED", reason[:200], extra={"resume_state": wf["state"], **fields})
        log.warning("workflow %s blocked (%s): %s", wf_id[:8], failure.value, reason)
        return reason

    def _guard(self, wf_id: str, action: str, **args: Any) -> Any:
        """Run one orchestrator step; on failure block the workflow with a reason, an owner and a resume step."""
        before = self._wf(wf_id)["state"]
        try:
            result = getattr(self, f"_act_{action}")(wf_id, **args)
        except Blocked:
            raise
        except Exception as exc:  # noqa: BLE001 - every failure is classified and recorded
            reason = self._block(wf_id, exc, action, args)
            raise Blocked(wf_id, f"{self._wf(wf_id)['subject']}: {reason}") from exc
        wf = self._wf(wf_id)
        if wf["state"] == "BLOCKED" and before != "BLOCKED":   # a handoff further down the line stopped it
            raise Blocked(wf_id, f"{wf['subject']}: {(wf['blocked_reason'] or '').split(': ', 1)[-1]}")
        return result

    # ------------------------------------------------------------------ tasks (idempotent, retried)

    def _task(self, wf_id: str, stage: str, agent: str, key: str, fn: Callable[[], Any]) -> Any:
        prior = self.db.all("SELECT * FROM orchestrator_tasks WHERE idempotency_key = ? OR "
                            "substr(idempotency_key, 1, ?) = ? ORDER BY created_at, rowid", (key, len(key) + 1, key + "#"))
        if prior and prior[-1]["state"] == "SUCCEEDED":
            return json.loads(prior[-1]["result_json"])        # done before: never repeat side effects
        task_id, task_key = new_id(), key if not prior else f"{key}#{len(prior) + 1}"
        with self.db.tx() as con:
            insert(con, "orchestrator_tasks", {"task_id": task_id, "workflow_id": wf_id, "stage": stage,
                                               "agent": agent, "state": "QUEUED", "idempotency_key": task_key,
                                               "created_at": now(), "updated_at": now()})
            transition(con, "orchestrator_tasks", task_id, "RUNNING", actor_type="orchestrator", actor_id=ACTOR)
        attempt = 1
        while True:
            attempt_id = new_id()
            with self.db.tx() as con:
                insert(con, "orchestrator_task_attempts", {"attempt_id": attempt_id, "task_id": task_id,
                                                           "attempt_no": attempt, "state": "RUNNING",
                                                           "started_at": now()})
            try:
                result = fn()
            except Exception as exc:
                failure = classify(exc)
                with self.db.tx() as con:
                    con.execute("UPDATE orchestrator_task_attempts SET state='FAILED', failure_class=?, error=?, "
                                "finished_at=? WHERE attempt_id=?", (failure.value, str(exc)[:500], now(),
                                                                     attempt_id))
                if failure in RETRYABLE and attempt < TASK_POLICY.max_attempts \
                        and not getattr(exc, "already_retried", False):
                    self.sleep(TASK_POLICY.delay(attempt, getattr(exc, "retry_after", None)))
                    attempt += 1
                    continue
                with self.db.tx() as con:
                    transition(con, "orchestrator_tasks", task_id, "FAILED", actor_type="orchestrator",
                               actor_id=ACTOR, reason=f"{failure.value}: {str(exc)[:200]}")
                raise
            with self.db.tx() as con:
                con.execute("UPDATE orchestrator_task_attempts SET state='SUCCEEDED', finished_at=? "
                            "WHERE attempt_id=?", (now(), attempt_id))
                transition(con, "orchestrator_tasks", task_id, "SUCCEEDED", actor_type="orchestrator",
                           actor_id=ACTOR, extra={"result_json": json.dumps(result, ensure_ascii=False)})
            return result

    # ------------------------------------------------------------------ outbox / inbox

    def _send(self, wf_id: str, *, producer: str, consumer: str, message_type: str, payload: dict[str, Any],
              key: str) -> str:
        """Validate and store a handoff before anything is delivered (transactional outbox)."""
        env = contracts.envelope(producer=producer, consumer=consumer, message_type=message_type, payload=payload,
                                 correlation_id=self._wf(wf_id)["correlation_id"], idempotency_key=key,
                                 contract=message_type)
        with self.db.tx() as con:
            old = con.execute("SELECT message_id, payload_checksum FROM orchestrator_outbox WHERE consumer = ? AND "
                              "idempotency_key = ?", (consumer, key)).fetchone()
            if old:
                if old["payload_checksum"] != env["payload_checksum"]:
                    raise contracts.ContractError(f"Message {key} was already sent with different content; "
                                                  "refusing to overwrite it.")
                return old["message_id"]                     # same key, same payload: return the earlier one
            insert(con, "orchestrator_outbox", {
                "message_id": env["message_id"], "idempotency_key": key, "consumer": consumer,
                "message_type": message_type, "correlation_id": env["correlation_id"],
                "envelope_json": json.dumps(env, ensure_ascii=False), "payload_checksum": env["payload_checksum"],
                "state": "PENDING", "attempts": 0, "next_attempt_at": now(), "created_at": now()})
        return env["message_id"]

    HANDLERS = {"TrendCandidateBatch": "_on_trend_batch", "TopicShortlist": "_on_shortlist",
                "ApprovedDossierHandoff": "_on_dossier", "ApprovedScriptHandoff": "_on_script",
                "ApprovedMasterHandoff": "_on_master", "PlatformPublishingPackage": "_on_package",
                "AnalyticsSnapshot": "_on_analytics"}

    def dispatch(self, limit: int = 200) -> dict[str, int]:
        """Deliver due messages. Safe to run again at any time (inbox de-duplicates)."""
        counts = {"delivered": 0, "retry_later": 0, "dead_letter": 0, "duplicate": 0}
        if self._dispatching:          # a handler sent a new message: the running loop below delivers it next
            return counts
        self._dispatching = True
        try:
            for _ in range(limit):
                row = self.db.one("SELECT * FROM orchestrator_outbox WHERE state = 'PENDING' AND next_attempt_at <= ? "
                                  "ORDER BY created_at, rowid LIMIT 1", (now(),))
                if not row:
                    break
                counts[self._deliver(row)] += 1
        finally:
            self._dispatching = False
        return counts

    def _deliver(self, row: dict[str, Any]) -> str:
        env = json.loads(row["envelope_json"])
        wf = self.db.one("SELECT workflow_id FROM orchestrator_workflows WHERE correlation_id = ?",
                         (row["correlation_id"],))
        wf_id = wf["workflow_id"] if wf else None
        seen = self.db.one("SELECT payload_checksum FROM orchestrator_inbox WHERE consumer = ? AND "
                           "idempotency_key = ?", (row["consumer"], row["idempotency_key"]))
        if seen:
            if seen["payload_checksum"] == row["payload_checksum"]:
                self._outbox(row["message_id"], "DELIVERED", attempts=row["attempts"], note="duplicate ignored")
                return "duplicate"
            exc: Exception = contracts.ContractError("Same message key arrived with different content.")
            return self._dead(row, wf_id, exc)
        try:
            payload = contracts.accept(env, row["message_type"])
            if wf_id is None:
                raise contracts.ContractError("Message has no known workflow.")
            if self._wf(wf_id)["state"] in TERMINAL:
                outcome: Any = {"skipped": "workflow is closed"}
            else:
                outcome = getattr(self, self.HANDLERS[row["message_type"]])(wf_id, payload)
        except Exception as exc:  # noqa: BLE001
            attempts = row["attempts"] + 1
            failure = classify(exc)
            if failure in RETRYABLE and attempts < DELIVERY_POLICY.max_attempts \
                    and not getattr(exc, "already_retried", False):
                wait = DELIVERY_POLICY.delay(attempts, getattr(exc, "retry_after", None))
                self._outbox(row["message_id"], "PENDING", attempts=attempts, error=str(exc),
                             next_at=later(seconds=wait))
                if wf_id:
                    self._block(wf_id, exc, "redeliver", {"message_id": row["message_id"]})
                return "retry_later"
            return self._dead({**row, "attempts": attempts}, wf_id, exc)
        with self.db.tx() as con:
            insert(con, "orchestrator_inbox", {"consumer": row["consumer"], "idempotency_key": row["idempotency_key"],
                                               "message_id": row["message_id"],
                                               "payload_checksum": row["payload_checksum"],
                                               "outcome_json": json.dumps(outcome, ensure_ascii=False, default=str),
                                               "received_at": now(), "acknowledged_at": now()})
        self._outbox(row["message_id"], "DELIVERED", attempts=row["attempts"] + 1)
        return "delivered"

    def _dead(self, row: dict[str, Any], wf_id: str | None, exc: Exception) -> str:
        self._outbox(row["message_id"], "DEAD_LETTER", attempts=row["attempts"], error=str(exc))
        if wf_id:
            self._block(wf_id, exc, "redeliver", {"message_id": row["message_id"]})
        return "dead_letter"

    def _outbox(self, message_id: str, state: str, *, attempts: int, error: str | None = None,
                next_at: str | None = None, note: str | None = None) -> None:
        with self.db.tx() as con:
            con.execute("UPDATE orchestrator_outbox SET state = ?, attempts = ?, last_error = COALESCE(?, last_error), "
                        "next_attempt_at = COALESCE(?, next_attempt_at), delivered_at = CASE WHEN ? = 'DELIVERED' "
                        "THEN ? ELSE delivered_at END WHERE message_id = ?",
                        (state, attempts, (error or note or None) and str(error or note)[:500], next_at, state, now(),
                         message_id))
            audit(con, actor_type="orchestrator", actor_id=ACTOR, action=f"MESSAGE_{state}", entity_type="message",
                  entity_id=message_id, details={"attempts": attempts, "error": (error or "")[:300]})

    def _act_redeliver(self, wf_id: str, message_id: str) -> dict[str, int]:
        with self.db.tx() as con:
            con.execute("UPDATE orchestrator_outbox SET state = 'PENDING', attempts = 0, next_attempt_at = ? "
                        "WHERE message_id = ? AND state != 'DELIVERED'", (now(), message_id))
        return self.dispatch()

    # ------------------------------------------------------------------ approvals

    def _request(self, wf_id: str, gate: str, entity_type: str, entity_id: str, version_id: str, digest: str,
                 scope: dict[str, Any] | None = None, hours: float | None = None) -> str:
        scope_json = canonical_json(scope or {})
        old = self.db.one("SELECT approval_id FROM orchestrator_approvals WHERE gate = ? AND version_id = ? AND "
                          "scope_json = ? AND state = 'PENDING'", (gate, version_id, scope_json))
        if old:
            return old["approval_id"]
        approval_id = new_id()
        with self.db.tx() as con:
            insert(con, "orchestrator_approvals", {
                "approval_id": approval_id, "workflow_id": wf_id, "gate": gate, "entity_type": entity_type,
                "entity_id": entity_id, "version_id": version_id, "checksum": digest, "scope_json": scope_json,
                "state": "PENDING", "requested_by": ACTOR, "requested_at": now(),
                "expires_at": later(hours=hours) if hours else None})
            self._event(con, approval_id, "REQUESTED", ACTOR, {"gate": gate, "version_id": version_id})
        return approval_id

    @staticmethod
    def _event(con: Any, approval_id: str, kind: str, actor: str, details: dict[str, Any]) -> None:
        insert(con, "orchestrator_approval_events", {"event_id": new_id(), "approval_id": approval_id,
                                                     "event_type": kind, "actor_id": actor,
                                                     "details_json": json.dumps(details, ensure_ascii=False),
                                                     "occurred_at": now()})

    def _retire_pending(self, wf_id: str, gate: str, entity_id: str, keep: str | None = None) -> None:
        """A newer version replaces the old one: its pending approval can no longer be used."""
        rows = self.db.all("SELECT approval_id FROM orchestrator_approvals WHERE workflow_id = ? AND gate = ? AND "
                           "entity_id = ? AND state = 'PENDING' AND approval_id != ?",
                           (wf_id, gate, entity_id, keep or ""))
        for r in rows:
            with self.db.tx() as con:
                transition(con, "orchestrator_approvals", r["approval_id"], "EXPIRED", actor_type="orchestrator",
                           actor_id=ACTOR, reason="replaced by a newer version")
                self._event(con, r["approval_id"], "SUPERSEDED", ACTOR, {})

    def find_approval(self, ref: str) -> dict[str, Any]:
        return self._find("orchestrator_approvals", "approval_id", ref)

    def find_workflow(self, ref: str) -> dict[str, Any]:
        return self._find("orchestrator_workflows", "workflow_id", ref)

    def _find(self, table: str, key: str, ref: str) -> dict[str, Any]:
        ref = ref.strip().lower()
        if len(ref) < 6:
            raise OrchestratorError("Use at least the first 6 characters of the ID.")
        rows = self.db.all(f"SELECT * FROM {table} WHERE substr({key}, 1, ?) = ?", (len(ref), ref))
        if not rows:
            raise OrchestratorError(f"Nothing found with ID {ref}. Run `mira status` to see the IDs.")
        if len(rows) > 1:
            raise OrchestratorError(f"ID {ref} matches more than one item; add more characters.")
        return rows[0]

    def _current_checksum(self, a: dict[str, Any]) -> str:
        if a["entity_type"] == "learning_review":
            return checksum(self.db.get("a6_learning_reviews", "review_id", a["version_id"])["proposal"])
        table, key = ENTITY_TABLES[a["entity_type"]]
        row = self.db.get(table, key, a["version_id"])
        if a["entity_type"] == "master_version":       # the file itself must still be the reviewed file
            path = Path(self.db.get("a5_assets", "asset_id", row["asset_id"])["path"])
            if not path.is_file() or checksum_file(path) != row["checksum"]:
                return "file-changed"
        return row["checksum"]

    def expire_due(self) -> int:
        rows = self.db.all("SELECT approval_id FROM orchestrator_approvals WHERE state IN ('PENDING','APPROVED') "
                           "AND expires_at IS NOT NULL AND expires_at <= ?", (now(),))
        for r in rows:
            with self.db.tx() as con:
                transition(con, "orchestrator_approvals", r["approval_id"], "EXPIRED", actor_type="system",
                           actor_id=ACTOR, reason="approval window ended")
                self._event(con, r["approval_id"], "EXPIRED", ACTOR, {})
        return len(rows)

    def decide(self, approval_ref: str, decision: str, *, actor_id: str, comments: str = "",
               topics: list[int] | None = None, expected_checksum: str | None = None,
               fmt: str | None = None, seconds: int | None = None, language: str | None = None) -> str:
        """Record your decision on one approval, then carry out what it means. Returns the next step."""
        self.expire_due()
        a = self.find_approval(approval_ref)
        gate, decision = a["gate"], decision.upper()
        if decision not in GATE_DECISIONS[gate]:
            raise OrchestratorError(f"{gate} takes: {', '.join(sorted(GATE_DECISIONS[gate]))}.")
        actor_id = (actor_id or "").strip()
        if not actor_id or actor_id.lower() in NOT_HUMAN or actor_id == a["requested_by"]:
            raise PermissionError("Approvals must come from you, never from Mira or an agent.")
        comments = (comments or "").strip()
        if decision in NEEDS_COMMENT and not comments:
            raise OrchestratorError("Please add a short note (-m) saying what to change or why.")
        if fmt and fmt.upper() not in a4.DURATION:
            raise OrchestratorError("Format must be SHORT or DOCUMENTARY.")
        fingerprint = checksum({"decision": decision, "comments": comments, "topics": sorted(topics or []),
                                "fmt": fmt, "seconds": seconds, "language": language})
        if a["state"] != "PENDING":
            if a["decision_fingerprint"] == fingerprint:
                return f"Already recorded: {decision.lower()} ({a['state'].lower()}). Nothing repeated."
            raise OrchestratorError(f"This {GATE_NAMES[gate]} approval is already {a['state'].lower()}.")
        wf = self._wf(a["workflow_id"])
        if wf["state"] != REVIEW_STAGE[gate]:
            raise OrchestratorError(f"The workflow is {wf['state'].lower()}, not waiting for this {GATE_NAMES[gate]}"
                                    " review. Run `mira status`.")
        current = self._current_checksum(a)
        if current != a["checksum"] or (expected_checksum and not a["checksum"].startswith(expected_checksum)):
            raise OrchestratorError(f"The {GATE_NAMES[gate]} changed after it was sent for review; "
                                    "look at it again (`mira show`).")
        if decision == "DEFER":
            return self._defer(a, actor_id, comments)
        picked: list[str] = []
        if gate == "G1" and decision in ("SELECT", "MORE_RESEARCH", "ANGLE_REVISION"):
            picked = self._topic_ids(a["version_id"], topics)
        options = {k: v for k, v in (("format", fmt and fmt.upper()), ("seconds", seconds),
                                     ("language", language and language.upper())) if v}
        n = self.db.one("SELECT COUNT(*) AS n FROM orchestrator_approvals WHERE gate = ? AND version_id = ? AND "
                        "scope_json = ? AND decision_key IS NOT NULL", (gate, a["version_id"], a["scope_json"]))["n"]
        key = f"{gate}:{a['version_id']}:{sha256_text(a['scope_json'])[:16]}:{n}"
        with self.db.tx() as con:
            transition(con, "orchestrator_approvals", a["approval_id"], APPROVAL_STATE[decision], actor_type="human",
                       actor_id=actor_id, correlation_id=wf["correlation_id"], reason=decision,
                       extra={"decided_by": actor_id, "decided_at": now(), "decision": decision,
                              "comments": comments or None, "decision_key": key,
                              "decision_fingerprint": fingerprint})
            self._event(con, a["approval_id"], "DECIDED", actor_id, {"decision": decision, "topics": picked,
                                                                     "options": options})
            if options:
                merged = {**json.loads(wf["options_json"] or "{}"), **options}
                con.execute("UPDATE orchestrator_workflows SET options_json = ? WHERE workflow_id = ?",
                            (json.dumps(merged), wf["workflow_id"]))
        result = self._guard(wf["workflow_id"], "effects", approval_id=a["approval_id"], topic_ids=picked)
        return result or self.next_step(wf["workflow_id"])

    def _topic_ids(self, shortlist_id: str, ranks: list[int] | None) -> list[str]:
        items = self.db.all("SELECT topic_id, rank FROM a2_shortlist_items WHERE shortlist_id = ? ORDER BY rank",
                            (shortlist_id,))
        if not ranks:
            raise OrchestratorError("Say which topic: --topic 1 (or several: --topic 1 --topic 3).")
        by_rank = {i["rank"]: i["topic_id"] for i in items}
        bad = [r for r in ranks if r not in by_rank]
        if bad:
            raise OrchestratorError(f"No topic number {bad[0]}; this list has 1 to {len(items)}.")
        return [by_rank[r] for r in dict.fromkeys(ranks)]

    def revoke(self, approval_ref: str, *, actor_id: str, reason: str) -> str:
        a = self.find_approval(approval_ref)
        if a["state"] != "APPROVED":
            raise OrchestratorError(f"Only an approved item can be revoked; this one is {a['state'].lower()}.")
        if not actor_id or actor_id.lower() in NOT_HUMAN:
            raise PermissionError("Only you can revoke an approval.")
        with self.db.tx() as con:
            transition(con, "orchestrator_approvals", a["approval_id"], "REVOKED", actor_type="human",
                       actor_id=actor_id, reason=reason)
            self._event(con, a["approval_id"], "REVOKED", actor_id, {"reason": reason})
        cancelled = 0
        for op in self.db.all("SELECT operation_id FROM a6_publish_operations WHERE approval_id = ? AND state IN "
                              "('PREPARED','APPROVED')", (a["approval_id"],)):
            self._set("a6_publish_operations", op["operation_id"], "CANCELLED", "approval revoked", actor_id)
            cancelled += 1
        wf = self._wf(a["workflow_id"])
        if wf["state"] not in TERMINAL | {"PAUSED", "PUBLISHED", "ANALYTICS_REVIEW"}:
            self._move(wf["workflow_id"], "PAUSED", "approval revoked", actor_type="human", actor_id=actor_id,
                       extra={"resume_state": wf["state"], "blocked_reason": f"You revoked the {GATE_NAMES[a['gate']]}"
                              f" approval: {reason}", "blocked_owner": "you"})
        return (f"Revoked. {cancelled} waiting post(s) cancelled. " if cancelled else "Revoked. ") + \
            "Anything already posted stays posted; delete it on the platform if needed."

    # ------------------------------------------------------------------ gate effects

    def _act_effects(self, wf_id: str, approval_id: str, topic_ids: list[str]) -> str | None:
        a = self.db.get("orchestrator_approvals", "approval_id", approval_id)
        if a["state"] not in ("APPROVED", "REVISION_REQUESTED", "REJECTED"):
            raise PermissionError(f"The approval is {a['state'].lower()} now; nothing to carry out.")
        return getattr(self, f"_effects_{a['gate'].lower()}")(wf_id, a, topic_ids)

    def _feedback(self, topic_ids: list[str], action: str, comments: str | None, actor: str) -> None:
        with self.db.tx() as con:
            for t in topic_ids:
                insert(con, "a2_editorial_feedback", {"feedback_id": new_id(), "topic_id": t, "action": action,
                                                      "comments": comments, "actor_id": actor, "created_at": now()})

    def _defer(self, a: dict[str, Any], actor_id: str, comments: str) -> str:
        sid = a["version_id"]
        items = [r["topic_id"] for r in self.db.all("SELECT topic_id FROM a2_shortlist_items WHERE shortlist_id = ? "
                                                    "AND state = 'PROPOSED'", (sid,))]
        self._feedback(items, "DEFERRED", comments or None, actor_id)
        with self.db.tx() as con:
            con.execute("UPDATE a2_shortlist_items SET state = 'DEFERRED' WHERE shortlist_id = ? AND state = "
                        "'PROPOSED'", (sid,))
            transition(con, "a2_shortlists", sid, "DEFERRED", actor_type="human", actor_id=actor_id)
            self._event(con, a["approval_id"], "DEFERRED", actor_id, {"comments": comments})
        self._move(a["workflow_id"], "PAUSED", "topics deferred", actor_type="human", actor_id=actor_id,
                   extra={"resume_state": "TOPIC_REVIEW", "blocked_reason": "You deferred these topics.",
                          "blocked_owner": "you"})
        return f"Deferred. When you're ready: mira resume {a['workflow_id'][:8]}"

    def _effects_g1(self, wf_id: str, a: dict[str, Any], topic_ids: list[str]) -> str:
        sid, actor, decision = a["version_id"], a["decided_by"], a["decision"]
        if decision == "REJECT":
            items = [r["topic_id"] for r in self.db.all("SELECT topic_id FROM a2_shortlist_items WHERE "
                                                        "shortlist_id = ? AND state = 'PROPOSED'", (sid,))]
            self._feedback(items, "REJECTED", a["comments"], actor)
            with self.db.tx() as con:
                con.execute("UPDATE a2_shortlist_items SET state='REJECTED' WHERE shortlist_id=? AND state='PROPOSED'",
                            (sid,))
            self._set("a2_shortlists", sid, "REJECTED", "you rejected the list", actor)
            self._move(wf_id, "CANCELLED", "topics rejected", actor_type="human", actor_id=actor)
            return "Rejected. Run `mira discover` for a fresh list."
        all_items = self.db.all("SELECT topic_id FROM a2_shortlist_items WHERE shortlist_id = ?", (sid,))
        action = "SELECTED" if decision == "SELECT" else decision
        if not self.db.one("SELECT 1 AS x FROM a2_editorial_feedback WHERE topic_id = ? AND action = ? AND "
                           "actor_id = ?", (topic_ids[0], action, actor)):
            self._feedback(topic_ids, action, a["comments"], actor)
        with self.db.tx() as con:
            for t in topic_ids:
                con.execute("UPDATE a2_shortlist_items SET state = 'SELECTED' WHERE topic_id = ?", (t,))
        self._set("a2_shortlists", sid, "SELECTED" if len(topic_ids) == len(all_items) else "PARTIALLY_SELECTED",
                  "you picked topics", actor)
        messages = []
        for i, topic_id in enumerate(topic_ids):
            item = self.db.get("a2_shortlist_items", "topic_id", topic_id)
            topic = json.loads(item["item_json"])
            if decision == "ANGLE_REVISION":
                topic["recommended_angle"] = a["comments"]      # your angle replaces Agent 2's
            if i == 0:
                target = wf_id
                with self.db.tx() as con:
                    con.execute("UPDATE orchestrator_workflows SET subject = ? WHERE workflow_id = ?",
                                (topic["title_en"][:200], wf_id))
                self._move(wf_id, "RESEARCHING", "topic picked", actor_type="human", actor_id=actor)
            else:
                target = self._task(wf_id, "TOPIC_REVIEW", ACTOR, f"fork:{a['approval_id']}:{topic_id}",
                                    lambda t=topic: self._new_workflow(t["title_en"], parent=wf_id,
                                                                       state="RESEARCHING",
                                                                       options=self._options(wf_id)))
            request_id = self._task(target, "RESEARCHING", ACTOR, f"request:{a['approval_id']}:{topic_id}",
                                    lambda t=topic, w=target: a3.create_request(self.db, workflow_id=w, topic=t,
                                                                               approval_ref=a["approval_id"]))
            try:
                self._guard(target, "research", request_id=request_id,
                            depth=3 if decision == "MORE_RESEARCH" else None, notes=None,
                            key=f"research:{request_id}:first")
                messages.append(f"{topic['title_en']}: fact sheet ready for you.")
            except Blocked as exc:
                messages.append(f"{topic['title_en']}: stopped. {exc}")
        return "\n".join(messages)

    def _act_research(self, wf_id: str, request_id: str, depth: int | None, notes: str | None, key: str) -> str:
        wf = self._wf(wf_id)
        extra = {k: v for k, v in (("fetch", self.fetch), ("search", self.search)) if v}
        version = self._task(wf_id, "RESEARCHING", "agent3", key, lambda: a3.run(
            self.db, self.gateway, request_id, workflow_id=wf_id, correlation_id=wf["correlation_id"],
            requested_depth=depth, revision_notes=notes, **extra))
        v = self.db.get("dossier_versions", "version_id", version)
        for old in self.db.all("SELECT version_id FROM dossier_versions WHERE dossier_id = ? AND version_id != ? AND "
                               "state IN ('SUBMITTED','REVISION_REQUESTED')", (v["dossier_id"], version)):
            self._set("dossier_versions", old["version_id"], "SUPERSEDED", "newer version")
        self._retire_pending(wf_id, "G2", v["dossier_id"])
        self._move(wf_id, "RESEARCH_REVIEW", "dossier submitted")
        self._request(wf_id, "G2", "dossier_version", v["dossier_id"], version, v["checksum"])
        return version

    def _request_of_dossier(self, version_id: str) -> tuple[str, dict[str, Any]]:
        row = self.db.one("SELECT j.request_id, j.job_id, j.depth_level, j.state FROM dossier_versions v JOIN "
                          "dossiers d ON d.dossier_id = v.dossier_id JOIN research_jobs j ON j.job_id = d.job_id "
                          "WHERE v.version_id = ?", (version_id,))
        latest = self.db.one("SELECT job_id, depth_level, state FROM research_jobs WHERE request_id = ? "
                             "ORDER BY created_at DESC, rowid DESC LIMIT 1", (row["request_id"],))
        return row["request_id"], latest

    def _effects_g2(self, wf_id: str, a: dict[str, Any], _: list[str]) -> str | None:
        version, actor, decision = a["version_id"], a["decided_by"], a["decision"]
        request_id, job = self._request_of_dossier(version)
        if decision == "APPROVED":
            self._set("dossier_versions", version, "APPROVED", "you approved the facts", actor)
            if job["state"] == "AWAITING_HUMAN_REVIEW":
                self._set("research_jobs", job["job_id"], "COMPLETED", "dossier approved", actor)
            handoff = self._task(wf_id, "RESEARCH_REVIEW", "agent3", f"handoff:{a['approval_id']}",
                                 lambda: a3.build_handoff(self.db, version, approval_ref=a["approval_id"],
                                                          approved_at=a["decided_at"]))
            self._send(wf_id, producer="agent3", consumer="agent4", message_type="ApprovedDossierHandoff",
                       payload=handoff, key=f"dossier:{version}")
            self.dispatch()
            return None
        if decision == "REJECTED":
            self._set("dossier_versions", version, "REJECTED", a["comments"] or "", actor)
            if job["state"] == "AWAITING_HUMAN_REVIEW":
                self._set("research_jobs", job["job_id"], "CANCELLED", "you rejected the dossier", actor)
            self._move(wf_id, "CANCELLED", "dossier rejected", actor_type="human", actor_id=actor)
            return "Rejected. This topic is closed."
        self._set("dossier_versions", version, "REVISION_REQUESTED", a["comments"] or "", actor)
        if job["state"] == "AWAITING_HUMAN_REVIEW":
            self._set("research_jobs", job["job_id"], "CANCELLED", "replaced by a revision", actor)
        depth = min(3, job["depth_level"] + 1) if decision == "REQUEST_DEEPER_RESEARCH" else None
        self._move(wf_id, "RESEARCHING", decision.lower(), actor_type="human", actor_id=actor)
        self._guard(wf_id, "research", request_id=request_id, depth=depth, notes=a["comments"],
                    key=f"research:{a['approval_id']}")
        return None

    def _on_dossier(self, wf_id: str, handoff: dict[str, Any]) -> str:
        self._move(wf_id, "SCRIPTING", "dossier handed to Agent 4")
        return self._act_script(wf_id, dossier_version=handoff["dossier_version_id"],
                                expected=handoff["content_checksum"], notes=None,
                                key=f"script:{handoff['handoff_id']}")

    def _act_script(self, wf_id: str, dossier_version: str, expected: str | None, notes: str | None,
                    key: str) -> str:
        wf, opts = self._wf(wf_id), self._options(wf_id)
        fmt = opts.get("format") or self.profile["script_format"]
        seconds = opts.get("seconds") or (self.profile["reel_seconds"] if fmt == "SHORT"
                                          else self.profile["youtube_seconds"])
        try:
            version = self._task(wf_id, "SCRIPTING", "agent4", key, lambda: a4.run(
                self.db, self.gateway, dossier_version, workflow_id=wf_id, correlation_id=wf["correlation_id"],
                fmt=fmt, target_seconds=seconds, language=opts.get("language") or self.profile["script_language"],
                niche=self.profile["niche"], style=self.profile["script_style"], revision_notes=notes,
                expected_checksum=expected, topic=wf["subject"],
                lessons=top_reels.lessons(self.settings.data_dir)))
        except a4.NeedsMoreResearch as exc:          # unsupported claim: back to Agent 3 with the open questions
            request_id, _ = self._request_of_dossier(dossier_version)
            self._move(wf_id, "RESEARCHING", "script needs more research")
            return self._act_research(wf_id, request_id=request_id, depth=None,
                                      notes="Open questions from scriptwriting: " + "; ".join(exc.questions),
                                      key=f"research:gap:{dossier_version}:{sha256_text(str(exc.questions))[:12]}")
        v = self.db.get("a4_script_versions", "version_id", version)
        for old in self.db.all("SELECT version_id FROM a4_script_versions WHERE package_id = ? AND version_id != ? "
                               "AND state IN ('READY_FOR_REVIEW','REVISION_REQUESTED','DRAFT')",
                               (v["package_id"], version)):
            self._set("a4_script_versions", old["version_id"], "SUPERSEDED", "newer version")
        self._retire_pending(wf_id, "G3", v["package_id"])
        self._move(wf_id, "SCRIPT_REVIEW", "script ready")
        self._request(wf_id, "G3", "script_version", v["package_id"], version, v["checksum"])
        return version

    def _effects_g3(self, wf_id: str, a: dict[str, Any], _: list[str]) -> str | None:
        version, actor, decision = a["version_id"], a["decided_by"], a["decision"]
        if decision == "APPROVED":
            self._set("a4_script_versions", version, "APPROVED", "you approved the script", actor)
            session_id = self._task(wf_id, "SCRIPT_REVIEW", "agent5", f"brief:{version}",
                                    lambda: a5.recording_brief(self.db, version)[0])
            handoff = self._task(wf_id, "SCRIPT_REVIEW", "agent4", f"handoff:{a['approval_id']}",
                                 lambda: a4.build_handoff(self.db, version, approval_ref=a["approval_id"],
                                                          approved_at=a["decided_at"],
                                                          recording_brief_ref=ref_uri("recording_session",
                                                                                      session_id)))
            self._send(wf_id, producer="agent4", consumer="agent5", message_type="ApprovedScriptHandoff",
                       payload=handoff, key=f"script:{version}")
            self.dispatch()
            return None
        pkg = self.db.get("a4_script_packages", "package_id", a["entity_id"])
        if decision == "REJECTED":
            self._set("a4_script_versions", version, "REJECTED", a["comments"] or "", actor)
            self._move(wf_id, "CANCELLED", "script rejected", actor_type="human", actor_id=actor)
            return "Rejected. This topic is closed."
        self._set("a4_script_versions", version, "REVISION_REQUESTED", a["comments"] or "", actor)
        self._move(wf_id, "SCRIPTING", "script revision", actor_type="human", actor_id=actor)
        self._guard(wf_id, "script", dossier_version=pkg["dossier_version_id"], expected=None, notes=a["comments"],
                    key=f"script:{a['approval_id']}")
        return None

    def _on_script(self, wf_id: str, handoff: dict[str, Any]) -> str:
        session = self.db.one("SELECT session_id, brief_json FROM a5_recording_sessions WHERE script_version_id = ? "
                              "ORDER BY created_at DESC, rowid DESC LIMIT 1", (handoff["script_version_id"],))
        brief = json.loads(session["brief_json"])
        path = self.brief_file(wf_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [f"# Recording brief: {self._wf(wf_id)['subject']}", "", f"Frame: {brief['frame']}", ""]
        lines += [f"- {g}" for g in brief["guidance"]] + [""]
        for s in brief["shots"]:
            lines += [f"## Shot {s['shot']} ({s['kind']}, about {s['about_seconds']} s)", "", s["say"], ""]
            if s.get("on_screen_text"):
                lines += [f"On screen: {s['on_screen_text']}", ""]
            if s.get("visual"):
                lines += [f"Visual: {s['visual']}", ""]
        if brief["say_with_care"]:
            lines += ["## Say with care", ""] + [f"- {n}" for n in brief["say_with_care"]] + [""]
        if brief["synthetic_visuals_to_disclose"]:
            lines += ["## AI-made visuals to label", ""] + [f"- {n}" for n in brief["synthetic_visuals_to_disclose"]]
        path.write_text("\n".join(lines), encoding="utf-8")
        path.with_suffix(".json").write_text(json.dumps(brief, indent=2, ensure_ascii=False), encoding="utf-8")
        self._move(wf_id, "RECORDING_PRODUCTION", "waiting for your recording")
        return str(path)

    def brief_file(self, wf_id: str) -> Path:
        return self.settings.output_dir / wf_id[:8] / "recording-brief.md"

    # ---- Agent 5: you record, Mira edits

    def produce(self, wf_ref: str, files: list[Path], *, rights: str = "CREATOR_OWNED", captions: bool = True,
                style: str | None = None) -> str:
        wf = self.find_workflow(wf_ref)
        if wf["state"] != "RECORDING_PRODUCTION":
            raise OrchestratorError(f"This topic is {wf['state'].lower()}, not waiting for a recording.")
        if not files:
            raise OrchestratorError("Give at least one video file.")
        if style not in (None, *framing.STYLES):
            raise OrchestratorError("The video style must be black, visual, motion or cinema.")
        script = self._approved_script(wf["workflow_id"])
        asset_ids = [a5.ingest(self.db, Path(f), rights_basis=rights) for f in files]
        self._guard(wf["workflow_id"], "produce", script_version=script["version_id"], asset_ids=asset_ids,
                    captions=captions, style=style or self.profile["video_style"])
        return self.next_step(wf["workflow_id"])

    def _approved_script(self, wf_id: str) -> dict[str, Any]:
        script = self.db.one("SELECT v.version_id, p.package_id, p.dossier_version_id FROM a4_script_versions v "
                             "JOIN a4_script_packages p ON p.package_id = v.package_id WHERE p.workflow_id = ? AND "
                             "v.state = 'APPROVED' ORDER BY v.created_at DESC, v.rowid DESC LIMIT 1", (wf_id,))
        if not script:
            raise OrchestratorError("No approved script for this topic.")
        return script

    # ---- going back a step, when you ask in the app

    def last_recording(self, wf_id: str) -> list[str]:
        """The recordings Mira edited last for this topic (empty if none yet)."""
        rows = self.db.all("SELECT t.source_asset_id FROM a5_timeline_segments t WHERE t.project_id = (SELECT "
                           "p.project_id FROM a5_edit_projects p WHERE p.workflow_id = ? AND EXISTS (SELECT 1 FROM "
                           "a5_timeline_segments s WHERE s.project_id = p.project_id) AND NOT EXISTS (SELECT 1 FROM "
                           "a5_timeline_segments s WHERE s.project_id = p.project_id AND s.reason LIKE ?) ORDER BY "
                           "p.created_at DESC, p.rowid DESC LIMIT 1) ORDER BY t.position", (wf_id, a5.FACELESS + "%"))
        return list(dict.fromkeys(r["source_asset_id"] for r in rows))

    def back_to_recording(self, wf_ref: str, *, actor_id: str) -> str:
        """From the video step back to the recording step. The edited video is set aside, not deleted."""
        wf = self.find_workflow(wf_ref)
        wf_id = wf["workflow_id"]
        if wf["state"] == "RECORDING_PRODUCTION":
            return "You're on the recording step."
        if wf["state"] in POST_STAGES:
            return self._unpost(wf_id, actor_id)
        if wf["state"] != "VIDEO_REVIEW":
            raise OrchestratorError("You can go back to recording from the video or post step only.")
        a = self.db.one("SELECT approval_id FROM orchestrator_approvals WHERE workflow_id = ? AND gate = 'G4' AND "
                        "state = 'PENDING' ORDER BY requested_at DESC, rowid DESC LIMIT 1", (wf_id,))
        if a:
            self.decide(a["approval_id"], "REQUEST_REVISIONS", actor_id=actor_id, comments=WENT_BACK)
        else:
            self._move(wf_id, "RECORDING_PRODUCTION", "you went back to recording", actor_type="human",
                       actor_id=actor_id)
        return "Back on the recording step. Upload a new recording, or edit the last one again."

    def _unpost(self, wf_id: str, actor_id: str) -> str:
        """Back from the post step: allowed only while nothing has gone to Instagram. Nothing is deleted."""
        ops = self.db.all("SELECT o.operation_id, o.state FROM a6_publish_operations o JOIN a6_package_versions v ON "
                          "v.package_version_id = o.package_version_id JOIN a6_publishing_packages k ON "
                          "k.package_id = v.package_id WHERE k.workflow_id = ?", (wf_id,))
        if any(o["state"] not in ("PREPARED", "APPROVED", "CANCELLED", "FAILED") for o in ops):
            raise OrchestratorError("This video is already being posted or is posted, so it can't be changed now.")
        with self.db.tx() as con:
            for o in ops:
                if o["state"] in ("PREPARED", "APPROVED"):
                    transition(con, "a6_publish_operations", o["operation_id"], "CANCELLED", actor_type="human",
                               actor_id=actor_id, reason="you went back to recording")
            for a in con.execute("SELECT approval_id FROM orchestrator_approvals WHERE workflow_id = ? AND gate = 'G5' "
                                 "AND state = 'PENDING'", (wf_id,)).fetchall():
                transition(con, "orchestrator_approvals", a[0], "EXPIRED", actor_type="human", actor_id=actor_id,
                           reason="you went back to recording")
        for m in self.db.all("SELECT o.master_version_id FROM a5_render_outputs o JOIN a5_edit_projects p ON "
                             "p.project_id = o.project_id WHERE p.workflow_id = ? AND o.state = 'APPROVED'", (wf_id,)):
            self._master_state(m["master_version_id"], "SUPERSEDED", actor_id)
        self._move(wf_id, "RECORDING_PRODUCTION", "you went back to recording", actor_type="human", actor_id=actor_id)
        return "Back on the recording step. Nothing was posted. Upload a new recording, or edit the last one again."

    def reedit(self, wf_ref: str, *, actor_id: str, style: str | None = None) -> str:
        """Edit your last recording again (in the look you pick) without uploading it again."""
        wf = self.find_workflow(wf_ref)
        wf_id = wf["workflow_id"]
        if style not in (None, *framing.STYLES):
            raise OrchestratorError("The video style must be black, visual, motion or cinema.")
        assets = self.last_recording(wf_id)
        if not assets:
            raise OrchestratorError("There is no recording for this topic yet. Upload one first.")
        if wf["state"] == "VIDEO_REVIEW" or wf["state"] in POST_STAGES:
            self.back_to_recording(wf_id, actor_id=actor_id)
        if self._wf(wf_id)["state"] != "RECORDING_PRODUCTION":
            raise OrchestratorError("This topic isn't at the recording, video or post step.")
        script = self._approved_script(wf_id)
        self._guard(wf_id, "produce", script_version=script["version_id"], asset_ids=assets, captions=True,
                    style=style or self.profile["video_style"])
        return self.next_step(wf_id)

    # ---- option 2: a faceless video, made from the script with no recording

    def faceless(self, wf_ref: str, *, actor_id: str, note: str = "", recording: Path | None = None) -> str:
        """Make the video from the approved script alone: AI voice, stock clips, motion graphics and captions."""
        wf = self.find_workflow(wf_ref)
        wf_id = wf["workflow_id"]
        if wf["state"] == "VIDEO_REVIEW" or wf["state"] in POST_STAGES:
            self.back_to_recording(wf_id, actor_id=actor_id)
        if self._wf(wf_id)["state"] != "RECORDING_PRODUCTION":
            raise OrchestratorError("A faceless video can be made at the recording, video or post step.")
        problem = None if recording or self.faceless_tools.get("voices") else faceless.voice_problem()
        if problem:
            raise OrchestratorError(problem)
        options = json.loads(self._wf(wf_id)["options_json"] or "{}")
        script = self._approved_script(wf_id)["version_id"]
        kept = options.pop("faceless_voice", None) or {}
        if not recording and note.strip() and kept.get("script") == script and Path(kept["path"]).is_file():
            recording = Path(kept["path"])          # changing pictures keeps your voice; a new script can't
        if recording:
            options["faceless_voice"] = {"path": str(recording), "script": script}
        note = "\n".join(filter(None, [options.get("faceless_note", ""), note.strip()]))[-800:]
        with self.db.tx() as con:
            con.execute("UPDATE orchestrator_workflows SET options_json = ? WHERE workflow_id = ?",
                        (json.dumps({**options, "video_look": "faceless", "faceless_note": note}), wf_id))
        self._guard(wf_id, "faceless", script_version=script, note=note, recording=str(recording or ""))
        return self.next_step(wf_id)

    def _act_faceless(self, wf_id: str, script_version: str, note: str = "", recording: str = "") -> str:
        wf = self._wf(wf_id)
        made = self.db.one("SELECT COUNT(*) AS n FROM a5_edit_projects WHERE script_version_id = ?",
                           (script_version,))["n"]
        key = f"faceless:{script_version}:{made}:{checksum({'note': note, 'recording': recording})[:12]}"
        tools = self.faceless_tools

        def build(body: dict[str, Any], target: Path) -> Any:
            return faceless.make(
                body, target, model=self.gateway.model, profile=self.profile,
                keys={"pixabay": self.settings.pixabay_api_key, "pexels": self.settings.pexels_api_key},
                data_dir=self.settings.data_dir, topic=wf["subject"], note=note,
                proofs=lambda ids: pictures.proof(self.db, ids), voices=tools.get("voices"),
                runner=tools.get("runner"), call=tools.get("call") or faceless.request,
                recording=Path(recording) if recording else None, hub=self._real_hub(), budget=self.budget)

        master = self._task(wf_id, "RECORDING_PRODUCTION", "agent5", key, lambda: a5.produce_faceless(
            self.db, script_version, self.settings.output_dir / wf_id[:8], workflow_id=wf_id,
            correlation_id=wf["correlation_id"], maker=build))
        return self._master_ready(wf_id, master)

    def back_to_script(self, wf_ref: str, *, actor_id: str, notes: str) -> str:
        """From the recording or video step back to the script: Mira writes a new one with your notes."""
        wf = self.find_workflow(wf_ref)
        wf_id = wf["workflow_id"]
        if not notes.strip():
            raise OrchestratorError("Say what should change in the script.")
        if wf["state"] == "VIDEO_REVIEW" or wf["state"] in POST_STAGES:
            self.back_to_recording(wf_id, actor_id=actor_id)
        if self._wf(wf_id)["state"] != "RECORDING_PRODUCTION":
            raise OrchestratorError("You can go back to the script from the recording, video or post step only.")
        script = self._approved_script(wf_id)
        made = self.db.one("SELECT COUNT(*) AS n FROM a4_script_versions WHERE package_id = ?",
                           (script["package_id"],))["n"]
        self._move(wf_id, "SCRIPTING", "you asked for a new script", actor_type="human", actor_id=actor_id)
        self._guard(wf_id, "script", dossier_version=script["dossier_version_id"], expected=None, notes=notes,
                    key=f"script:back:{script['version_id']}:{made}")
        return "A new script is ready for you to check."

    def revise_video(self, wf_id: str, master: str, notes: str) -> str:
        """Your notes on the video, read by Mira and turned into a new edit of the same recording."""
        m = self.db.get("a5_render_outputs", "master_version_id", master)
        srt = self.db.one("SELECT path FROM a5_assets WHERE kind = 'SUBTITLE' AND parent_asset_id = ?", (m["asset_id"],))
        try:
            text = Path(srt["path"]).read_text(encoding="utf-8") if srt else ""
        except OSError:
            text = ""
        options = json.loads(self._wf(wf_id)["options_json"] or "{}")
        look = options.get("video_look") or self.profile["video_style"]
        captions = options.get("video_captions", True)
        plan = video_notes.plan(self.gateway, notes, text, look, captions, workflow_id=wf_id)
        timeline = self.db.all("SELECT source_asset_id, source_start, output_start, output_end FROM "
                               "a5_timeline_segments WHERE project_id = ? ORDER BY position", (m["project_id"],))
        remove = options.get("video_remove", []) + video_notes.to_source(plan["remove"], timeline)
        look = plan["look"] or look
        captions = captions if plan["captions"] is None else plan["captions"]
        pictures_note = "\n".join(filter(None, [options.get("video_pictures", ""), plan["pictures"]]))[-800:]
        with self.db.tx() as con:
            con.execute("UPDATE orchestrator_workflows SET options_json = ? WHERE workflow_id = ?", (json.dumps(
                {**options, "video_look": look, "video_captions": captions, "video_remove": remove,
                 "video_pictures": pictures_note}), wf_id))
        if not (plan["look"] or plan["captions"] is not None or plan["remove"] or plan["pictures"]):
            return ("Mira couldn't turn your note into a change it can make: "
                    + ("; ".join(plan["cannot"]) or "it can change the look, the subtitles, the pictures, or cut parts")
                    + ". You're back on the recording step: record again or edit again.")
        self._guard(wf_id, "produce", script_version=self._approved_script(wf_id)["version_id"],
                    asset_ids=self.last_recording(wf_id), captions=captions, style=look, remove=remove,
                    pictures_note=pictures_note)
        done = plan["summary"] or "Your changes are made."
        if plan["cannot"]:
            done += " Mira can't do this part: " + "; ".join(plan["cannot"]) + "."
        return done + " Watch the new video."

    def _act_produce(self, wf_id: str, script_version: str, asset_ids: list[str], captions: bool,
                     style: str = "black", remove: list | None = None, pictures_note: str = "") -> str:
        wf = self._wf(wf_id)
        redo = self.db.one("SELECT COUNT(*) AS n FROM a5_render_outputs o JOIN a5_edit_projects p ON p.project_id = "
                           "o.project_id WHERE p.script_version_id = ? AND o.state IN ('REVISION_REQUESTED',"
                           "'SUPERSEDED')", (script_version,))["n"]
        key = f"produce:{script_version}:{checksum(asset_ids)[:16]}:{captions}:{style}:{redo}"
        if remove or pictures_note:
            key += ":" + checksum({"remove": remove or [], "pictures": pictures_note})[:12]
        extra = {"transcriber": self.transcriber} if self.transcriber else {}
        master = self._task(wf_id, "RECORDING_PRODUCTION", "agent5", key, lambda: a5.produce(
            self.db, script_version, asset_ids, self.settings.output_dir / wf_id[:8], workflow_id=wf_id,
            correlation_id=wf["correlation_id"], opt=a5.Options(
                smart=self.settings.smart_edit and (self.transcriber is None or self.word_source is not None),
                level=self.settings.edit_level if self.settings.edit_level in a5_levels else "balanced",
                word_source=self.word_source, enhance_audio=self.settings.enhance_audio,
                background=self.settings.background_mode, media_hub=self._visual_hub(),
                captions=captions, models=self.settings.data_dir / "models", style=style, remove=remove,
                shots=lambda body, seconds: (cinema.build if (style or self.profile["video_style"]) == "cinema"
                                             else pictures.build)(self.db, self.gateway.model, self.settings.pixabay_api_key, body,
                                                           seconds, self.settings.data_dir / "pictures",
                                                           pictures_note, hub=self._real_hub(),
                                                           budget=self.budget)), **extra))
        with self.db.tx() as con:
            options = json.loads(con.execute("SELECT options_json FROM orchestrator_workflows WHERE workflow_id = ?",
                                             (wf_id,)).fetchone()[0] or "{}")
            if options.get("video_look") == "faceless":       # a recording again: its own look from now on
                con.execute("UPDATE orchestrator_workflows SET options_json = ? WHERE workflow_id = ?",
                            (json.dumps({**options, "video_look": style}), wf_id))
        return self._master_ready(wf_id, master)

    def _real_hub(self):
        """The media sources for real photos and clips in every video look ("real_media" in mira.settings.json):
        the one given, or the free default; None when it is off."""
        if self.media_hub is not None:
            return self.media_hub
        return self._default_media_hub() if self.profile.get("real_media") else None

    def _visual_hub(self):
        """The media sources for visuals: the one given, or a free default when MIRA_VISUALS is on; otherwise none."""
        if self.media_hub is not None:
            return self.media_hub
        if not self.settings.visuals:
            return None
        return self._default_media_hub()

    def _default_media_hub(self):
        if getattr(self, "_default_hub", None) is None:
            from .media_providers import MediaHub
            st = self.settings
            self._default_hub = MediaHub(cache_dir=st.data_dir / "media_cache",
                                         keys={"nasa": st.nasa_api_key, "smithsonian": st.smithsonian_api_key,
                                               "europeana": st.europeana_api_key})
        return self._default_hub

    def _master_ready(self, wf_id: str, master: str) -> str:
        """A new master version: older ones waiting for review are set aside and you are asked (gate G4)."""
        m = self.db.get("a5_render_outputs", "master_version_id", master)
        with self.db.tx() as con:
            for old in con.execute("SELECT o.master_version_id FROM a5_render_outputs o JOIN a5_edit_projects p ON "
                                   "p.project_id = o.project_id WHERE p.workflow_id = ? AND o.state = "
                                   "'READY_FOR_REVIEW' AND o.master_version_id != ?", (wf_id, master)).fetchall():
                con.execute("UPDATE a5_render_outputs SET state = 'SUPERSEDED' WHERE master_version_id = ?",
                            (old[0],))
                audit(con, actor_type="orchestrator", actor_id=ACTOR, action="MASTER_SUPERSEDED",
                      entity_type="master_version", entity_id=old[0])
        for old in self.db.all("SELECT entity_id FROM orchestrator_approvals WHERE workflow_id = ? AND gate = 'G4' "
                               "AND state = 'PENDING'", (wf_id,)):
            self._retire_pending(wf_id, "G4", old["entity_id"])
        self._move(wf_id, "VIDEO_REVIEW", "edited video ready")
        self._request(wf_id, "G4", "master_version", m["project_id"], master, m["checksum"])
        return master

    def _master_state(self, master: str, to: str, actor: str) -> None:
        with self.db.tx() as con:
            con.execute("UPDATE a5_render_outputs SET state = ? WHERE master_version_id = ?", (to, master))
            audit(con, actor_type="human", actor_id=actor, action=f"MASTER_{to}", entity_type="master_version",
                  entity_id=master)

    def _effects_g4(self, wf_id: str, a: dict[str, Any], _: list[str]) -> str | None:
        master, actor, decision = a["version_id"], a["decided_by"], a["decision"]
        project = a["entity_id"]
        if decision == "APPROVED":
            self._master_state(master, "APPROVED", actor)
            self._set("a5_edit_projects", project, "APPROVED", "you approved the video", actor)
            handoff = self._task(wf_id, "VIDEO_REVIEW", "agent5", f"handoff:{a['approval_id']}",
                                 lambda: a5.build_handoff(self.db, master, approval_ref=a["approval_id"],
                                                          approved_at=a["decided_at"]))
            self._send(wf_id, producer="agent5", consumer="agent6", message_type="ApprovedMasterHandoff",
                       payload=handoff, key=f"master:{master}")
            self.dispatch()
            return None
        self._master_state(master, "REJECTED" if decision == "REJECTED" else "REVISION_REQUESTED", actor)
        self._set("a5_edit_projects", project, "REVISION_REQUESTED", a["comments"] or "", actor)
        if decision == "REJECTED":
            self._move(wf_id, "CANCELLED", "video rejected", actor_type="human", actor_id=actor)
            return "Rejected. This topic is closed."
        self._move(wf_id, "RECORDING_PRODUCTION", "video revision", actor_type="human", actor_id=actor)
        if a["comments"] and a["comments"] != WENT_BACK and a5.is_faceless(self.db, project):
            self.faceless(wf_id, actor_id=actor, note=a["comments"])
            return "A new faceless video with your notes is ready to watch."
        if a["comments"] != WENT_BACK and self.last_recording(wf_id):
            return self.revise_video(wf_id, master, a["comments"])
        return (f"Noted: {a['comments']}\nRecord again if needed, then: mira produce {wf_id[:8]} <video files>"
                " (add --no-captions to skip captions).")

    # ---- Agent 6: packages, G5, publishing

    def _platforms(self) -> list[str]:
        caps = a6.capabilities()["platforms"]
        return [p.upper() for p in self.profile["platforms"] if caps.get(p.upper(), {}).get("enabled")]

    def _on_master(self, wf_id: str, handoff: dict[str, Any]) -> list[str]:
        self._move(wf_id, "PLATFORM_PACKAGING", "master handed to Agent 6")
        made, skipped = [], []
        for platform in self._platforms():
            caps = a6.capabilities()["platforms"][platform]
            if handoff["aspect_ratio"] not in caps["aspect_ratios"]:
                skipped.append(f"{platform.title()} needs {' or '.join(caps['aspect_ratios'])}")
                continue
            made.append(self._act_package(wf_id, master=handoff["master_version_id"], platform=platform,
                                          overrides=None, scheduled_at=None, key=f"package:{handoff['master_version_id']}"
                                          f":{platform}"))
        if not made:
            raise ClassifiedError(FailureClass.VALIDATION, "No turned-on platform takes this video ("
                                  + "; ".join(skipped or ["no platform is turned on in mira.settings.json"]) + ").")
        self.dispatch()
        return made

    def _act_package(self, wf_id: str, master: str, platform: str, overrides: dict[str, Any] | None,
                     scheduled_at: str | None, key: str) -> str:
        wf = self._wf(wf_id)
        account = a6.register_account(self.db, platform, self.profile["accounts"].get(platform.lower(), "main"))
        visibility = "PUBLIC" if platform != "YOUTUBE" else self.profile["youtube_privacy"].upper()
        if platform == "YOUTUBE" and scheduled_at:
            visibility = "PRIVATE"                  # YouTube schedules only private uploads
        pv = self._task(wf_id, "PLATFORM_PACKAGING", "agent6", key, lambda: a6.build_package(
            self.db, master, platform, account, workflow_id=wf_id, correlation_id=wf["correlation_id"],
            visibility=visibility, scheduled_at=scheduled_at, timezone=self.profile["timezone"],
            default_hashtags=self.profile["default_hashtags"], overrides=overrides))
        self._send(wf_id, producer="agent6", consumer="orchestrator", message_type="PlatformPublishingPackage",
                   payload=a6.payload(self.db, pv), key=f"package:{pv}")
        return pv

    def repackage(self, wf_ref: str, platform: str, *, caption: str | None = None, title: str | None = None,
                  description: str | None = None, hashtags: list[str] | None = None,
                  schedule: str | None = None) -> str:
        """Make a new package version (after you asked for changes, or to schedule it)."""
        wf = self.find_workflow(wf_ref)
        if wf["state"] not in ("PLATFORM_PACKAGING", "PUBLISH_REVIEW", "PUBLISHED"):
            raise OrchestratorError(f"This topic is {wf['state'].lower()}; packaging comes after the video is "
                                    "approved.")
        master = self.db.one("SELECT o.master_version_id FROM a5_render_outputs o JOIN a5_edit_projects p ON "
                             "p.project_id = o.project_id WHERE p.workflow_id = ? AND o.state = 'APPROVED' "
                             "ORDER BY o.created_at DESC, o.rowid DESC LIMIT 1", (wf["workflow_id"],))
        if not master:
            raise OrchestratorError("No approved video for this topic.")
        platform = platform.upper()
        if platform not in self._platforms():
            raise OrchestratorError(f"{platform.title()} is not turned on in mira.settings.json.")
        overrides = {k: v for k, v in (("caption", caption), ("title", title), ("description", description),
                                       ("hashtags", hashtags)) if v}
        when = None
        if schedule:
            try:
                when = parse_time(schedule).isoformat().replace("+00:00", "Z")
            except ValueError as exc:
                raise OrchestratorError("Time must look like 2026-12-20T18:30:00+05:30.") from exc
        if wf["state"] == "PUBLISHED":
            self._move(wf["workflow_id"], "PUBLISH_REVIEW", "another platform")
        self._move(wf["workflow_id"], "PLATFORM_PACKAGING", "new package version")
        self._guard(wf["workflow_id"], "package", master=master["master_version_id"], platform=platform,
                    overrides=overrides or None, scheduled_at=when,
                    key=f"package:{master['master_version_id']}:{platform}:{checksum([overrides, when])[:16]}:"
                        f"{new_id()[:8]}")
        self.dispatch()
        return self.next_step(wf["workflow_id"])

    def _on_package(self, wf_id: str, pkg: dict[str, Any]) -> str:
        v = self.db.get("a6_package_versions", "package_version_id", pkg["package_version_id"])
        content = json.loads(v["content_json"])
        self._move(wf_id, "PUBLISH_REVIEW", "package ready")
        self._retire_pending(wf_id, "G5", v["package_id"])
        at = content["schedule"]["scheduled_at"]
        hours = self.profile["approval_hours"]["G5"]
        if at:                                        # approval must still be valid at the scheduled time
            hours = max(hours, (parse_time(at) - utc_now()).total_seconds() / 3600 + 2)
        return self._request(wf_id, "G5", "package_version", v["package_id"], pkg["package_version_id"],
                             v["checksum"], scope=a6.approval_scope(content), hours=hours)

    def _effects_g5(self, wf_id: str, a: dict[str, Any], _: list[str]) -> str | None:
        pv, actor, decision = a["version_id"], a["decided_by"], a["decision"]
        if decision == "APPROVED":
            self._set("a6_package_versions", pv, "APPROVED", "you approved the post", actor)
            if self.profile["publish_mode"] == "manual":
                return self.manual(a["approval_id"])
            self._move(wf_id, "PUBLISHING", "you approved the post", actor_type="human", actor_id=actor)
            return self._act_publish(wf_id, approval_id=a["approval_id"], package_version=pv)
        self._set("a6_package_versions", pv, "REJECTED" if decision == "REJECTED" else "REVISION_REQUESTED",
                  a["comments"] or "", actor)
        platform = json.loads(self.db.get("a6_package_versions", "package_version_id", pv)["content_json"])["platform"]
        if decision == "REJECTED":
            others = self.db.one("SELECT COUNT(*) AS n FROM orchestrator_approvals WHERE workflow_id = ? AND gate = "
                                 "'G5' AND state = 'PENDING'", (wf_id,))["n"]
            posted = self.db.one("SELECT COUNT(*) AS n FROM a6_platform_posts p JOIN a6_publish_operations o ON "
                                 "o.operation_id = p.operation_id JOIN a6_package_versions v ON "
                                 "v.package_version_id = o.package_version_id JOIN a6_publishing_packages k ON "
                                 "k.package_id = v.package_id WHERE k.workflow_id = ?", (wf_id,))["n"]
            if not others and not posted:
                self._move(wf_id, "CANCELLED", "post rejected", actor_type="human", actor_id=actor)
            return f"Not posting to {platform.title()}."
        self._move(wf_id, "PLATFORM_PACKAGING", "post revision", actor_type="human", actor_id=actor)
        return (f"Noted: {a['comments']}\nMake the new version with, for example:\n"
                f"  mira package {wf_id[:8]} {platform.lower()} --caption \"...\"")

    def _act_publish(self, wf_id: str, approval_id: str, package_version: str) -> str:
        wf = self._wf(wf_id)
        op = a6.prepare(self.db, package_version, approval_id, correlation_id=wf["correlation_id"])
        state = self._execute(op)
        return self._after_publish(wf_id, op, state)

    def _execute(self, op: str) -> str:
        """a6.execute, then the same reel on Facebook and LinkedIn, only when this call is what published it."""
        before = self.db.get("a6_publish_operations", "operation_id", op)["state"]
        state = a6.execute(self.db, op, env=self.env, uploaders=self.uploaders)
        self._also = ""
        if state == "PUBLISHED" and before != "PUBLISHED" and crosspost.targets(self.env):
            try:
                content = a6._op(self.db, op)[2]
                if content["platform"] == "INSTAGRAM":
                    video = a6._approved_master(self.db, content["master_version_id"])["path"]
                    self._also = crosspost.said(crosspost.share([video], content["metadata"]["caption"] or "",
                                                                self.env, video=True))
            except Exception as exc:  # noqa: BLE001 - the reel is already up
                self._also = f" Facebook and LinkedIn were skipped: {type(exc).__name__}."
        return state

    def _after_publish(self, wf_id: str, op: str, state: str) -> str:
        row = self.db.get("a6_publish_operations", "operation_id", op)
        if state in ("PUBLISHED", "SCHEDULED"):
            wf = self._wf(wf_id)
            if wf["state"] == "BLOCKED":
                self._clear_block(wf_id)
            self._move(wf_id, "PUBLISHED", f"post {state.lower()}")
            return f"{state.title()}: {row['remote_url'] or row['remote_id']}{getattr(self, '_also', '')}"
        if state == "APPROVED":
            return ("Approved. It posts at the set time: keep your computer on and run `mira publish-due` then "
                    "(Instagram's API has no scheduling).")
        raise OrchestratorError(f"Post {state.lower()}.")

    def _clear_block(self, wf_id: str) -> None:
        with self.db.tx() as con:
            con.execute("UPDATE orchestrator_workflows SET blocked_reason = NULL, blocked_owner = NULL, "
                        "resume_action_json = NULL WHERE workflow_id = ?", (wf_id,))

    def _op_workflow(self, op: str) -> str:
        return self.db.one("SELECT k.workflow_id FROM a6_publish_operations o JOIN a6_package_versions v ON "
                           "v.package_version_id = o.package_version_id JOIN a6_publishing_packages k ON "
                           "k.package_id = v.package_id WHERE o.operation_id = ?", (op,))["workflow_id"]

    def publish_due(self) -> list[str]:
        """Post approved items whose scheduled time has come (Instagram has no native scheduling)."""
        out = []
        for op in self.db.all("SELECT operation_id FROM a6_publish_operations WHERE state = 'APPROVED' AND "
                              "kind = 'API'"):
            wf_id = self._op_workflow(op["operation_id"])
            try:
                state = self._execute(op["operation_id"])
                if state != "APPROVED":
                    out.append(self._after_publish(wf_id, op["operation_id"], state))
            except Exception as exc:  # noqa: BLE001
                self._block(wf_id, exc, "publish_op", {"operation_id": op["operation_id"]})
                out.append(f"Stopped: {exc}")
        return out

    def _act_publish_op(self, wf_id: str, operation_id: str) -> str:
        op = self.db.get("a6_publish_operations", "operation_id", operation_id)
        if op["state"] in ("FAILED", "CANCELLED"):
            return self._act_publish(wf_id, op["approval_id"], op["package_version_id"])
        return self._after_publish(wf_id, operation_id, self._execute(operation_id))

    def manual(self, approval_ref: str) -> str:
        a = self.find_approval(approval_ref)
        if a["gate"] != "G5":
            raise OrchestratorError("That is not a publishing approval.")
        op, folder = a6.manual_package(self.db, a["version_id"], a["approval_id"],
                                       self.settings.output_dir / a["workflow_id"][:8])
        wf = self._wf(a["workflow_id"])
        if wf["state"] == "PUBLISH_REVIEW":
            self._move(a["workflow_id"], "PUBLISHING", "manual upload")
        return f"Upload it yourself from: {folder}\nThen run: mira manual-done {op[:8]} <post link>"

    def manual_done(self, op_ref: str, url: str) -> str:
        op = self._find("a6_publish_operations", "operation_id", op_ref)
        a6.confirm_manual(self.db, op["operation_id"], url)
        wf_id = self._op_workflow(op["operation_id"])
        if self._wf(wf_id)["state"] == "PUBLISH_REVIEW":
            self._move(wf_id, "PUBLISHING", "manual upload")
        self._move(wf_id, "PUBLISHED", "you confirmed the post")
        return f"Recorded: {url}"

    def reconcile(self) -> list[str]:
        """Check the platform for posts whose outcome was unclear. Never uploads again."""
        out = []
        for op in self.db.all("SELECT operation_id FROM a6_publish_operations WHERE state = 'UNKNOWN'"):
            wf_id = self._op_workflow(op["operation_id"])
            state = a6.reconcile(self.db, op["operation_id"], env=self.env, checkers=self.checkers)
            if state == "PUBLISHED":
                out.append(self._after_publish(wf_id, op["operation_id"], state))
            elif state == "FAILED":
                self._block(wf_id, OrchestratorError("The platform confirms it was not posted. `mira resume` "
                                                     "tries again with the same approval."),
                            "publish_op", {"operation_id": op["operation_id"]})
                out.append("Not posted (confirmed). Run `mira resume` to try again.")
            else:
                out.append("Still unclear; Mira will check again next time. Nothing was uploaded twice.")
        return out

    # ---- analytics and learning (G6)

    def analytics(self, min_age_hours: float = 24) -> list[str]:
        out = []
        for post in self.db.all("SELECT p.post_id, p.published_at FROM a6_platform_posts p WHERE NOT EXISTS ("
                                "SELECT 1 FROM a6_analytics_snapshots s WHERE s.post_id = p.post_id AND s.state IN "
                                "('COMPLETED','PARTIALLY_COLLECTED'))"):
            if (utc_now() - parse_time(post["published_at"])).total_seconds() < min_age_hours * 3600:
                continue
            wf_id = self._op_workflow(self.db.get("a6_platform_posts", "post_id", post["post_id"])["operation_id"])
            try:
                snap = a6.collect_analytics(self.db, post["post_id"], env=self.env, fetchers=self.fetchers)
            except Exception as exc:  # noqa: BLE001 - one post failing must not stop the others
                out.append(f"Could not read numbers yet: {exc}")
                continue
            self._send(wf_id, producer="agent6", consumer="orchestrator", message_type="AnalyticsSnapshot",
                       payload=snap, key=f"analytics:{snap['snapshot_id']}")
            out.append(f"Numbers saved for {self._wf(wf_id)['subject']}.")
        self.dispatch()
        return out

    def _on_analytics(self, wf_id: str, snap: dict[str, Any]) -> str:
        review_id = a6.propose_learning(self.db, snap["snapshot_id"])
        if self._wf(wf_id)["state"] == "PUBLISHED":
            self._move(wf_id, "ANALYTICS_REVIEW", "numbers in")
        proposal = self.db.get("a6_learning_reviews", "review_id", review_id)["proposal"]
        return self._request(wf_id, "G6", "learning_review", snap["snapshot_id"], review_id, checksum(proposal))

    def _effects_g6(self, wf_id: str, a: dict[str, Any], _: list[str]) -> str:
        decision = "ACCEPTED" if a["decision"] == "APPROVED" else "REJECTED"
        with self.db.tx() as con:
            con.execute("UPDATE a6_learning_reviews SET decision = ?, actor_id = ?, decided_at = ? WHERE review_id = ? "
                        "AND decision IS NULL", (decision, a["decided_by"], now(), a["version_id"]))
        return f"Lesson {decision.lower()}. It is kept as a note; it never changes scoring by itself."

    # ------------------------------------------------------------------ entry points

    def discover(self, research_mode: str | None = None, about: str | None = None) -> str:
        """Find topics from your sources, or (with `about`) only ones on the subject you typed.

        research_mode overrides mira.settings.json for this run: "default" or "apify".
        """
        mode = (research_mode or self.profile.get("research_mode") or "default").strip().lower()
        if mode not in a1.RESEARCH_MODES:
            raise OrchestratorError("Research mode must be 'default' or 'apify'.")
        about = " ".join((about or "").split())[:120]
        wf_id = self._new_workflow(f"About: {about}" if about else f"Topics for {now()[:10]}",
                                   options={"research_mode": mode})
        self._move(wf_id, "DISCOVERING", "daily discovery")
        self._guard(wf_id, "discover")
        return wf_id

    def _search_profile(self, wf_id: str) -> dict[str, Any]:
        """The settings for this search. A typed subject is kept in the topic's name, so Try again keeps it."""
        subject = self._wf(wf_id)["subject"]
        if not subject.startswith("About: "):
            return self.profile
        about = subject[len("About: "):]
        query = about if re.search(r"\bAI\b", about, re.I) else f"{about} AI"
        return {**self.profile, "search_queries": [query], "sources": ["google_news"],
                "niche": f"{self.profile['niche']}. This time the creator asked for: {about}. Only suggest topics "
                         "that match it"}

    def _act_discover(self, wf_id: str) -> str:
        wf = self._wf(wf_id)
        def collect() -> dict[str, Any]:
            profile = {**self._search_profile(wf_id), "research_mode": self._options(wf_id).get("research_mode")
                       or self.profile.get("research_mode", "default")}
            got = a1.run(self.db, self.budget, profile, self.env, workflow_id=wf_id,
                         correlation_id=wf["correlation_id"], collectors=self.collectors,
                         apify_collectors=self.apify_collectors,
                         cache_dir=None if self.collectors is not None else self.settings.data_dir / "cache")
            if got["collection_status"] == "FAILED":       # every source failed: stop here, resume tries again
                raise ClassifiedError(FailureClass.PERMANENT, "No trend source answered: "
                                      + "; ".join(got["partial_collection_flags"]))
            return got

        batch = self._task(wf_id, "DISCOVERING", "agent1", f"discover:{wf_id}", collect)
        self._send(wf_id, producer="agent1", consumer="agent2", message_type="TrendCandidateBatch", payload=batch,
                   key=f"batch:{batch['batch_id']}")
        self.dispatch()
        return batch["batch_id"]

    def _on_trend_batch(self, wf_id: str, batch: dict[str, Any]) -> str:
        scores = {c["candidate_id"]: a1.trend_score(self.db, c["candidate_id"]) for c in batch["candidate_records"]}
        shortlist = self._task(wf_id, "DISCOVERING", "agent2", f"shortlist:{batch['batch_id']}", lambda: a2.run(
            self.db, self.gateway, batch, niche=self._search_profile(wf_id)["niche"], workflow_id=wf_id, trend_scores=scores,
            readable=lambda c: a3.has_readable_source(self.db, c, self.fetch or a3.fetch_page,
                                                      self.search or a3.default_search)))
        self._send(wf_id, producer="agent2", consumer="orchestrator", message_type="TopicShortlist",
                   payload=shortlist, key=f"shortlist:{shortlist['shortlist_id']}")
        return shortlist["shortlist_id"]

    def _on_shortlist(self, wf_id: str, shortlist: dict[str, Any]) -> str | None:
        if not shortlist["recommended_topics"]:
            self._move(wf_id, "CANCELLED", "no topic passed the checks today")
            return None
        self._move(wf_id, "TOPIC_REVIEW", "shortlist ready")
        row = self.db.get("a2_shortlists", "shortlist_id", shortlist["shortlist_id"])
        return self._request(wf_id, "G1", "shortlist", shortlist["shortlist_id"], shortlist["shortlist_id"],
                             row["checksum"], scope={"topic_ids": [t["topic_id"] for t in
                                                                   shortlist["recommended_topics"]]},
                             hours=self.profile["approval_hours"]["G1"])

    def export_shortlist(self, wf_id: str, folder: Path) -> Path | None:
        row = self.db.one("SELECT payload_json FROM a2_shortlists WHERE workflow_id = ? ORDER BY created_at DESC, rowid DESC "
                          "LIMIT 1", (wf_id,))
        if not row:
            return None
        payload = json.loads(row["payload_json"])
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{now()[:10]}-{payload['shortlist_id'][:8]}.json"
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return path

    def import_shortlist(self, path: Path) -> str:
        """Load a shortlist made by the daily GitHub run, so you can pick a topic on your computer."""
        shortlist = json.loads(Path(path).read_text(encoding="utf-8"))
        contracts.validate("TopicShortlist", shortlist)
        if self.db.one("SELECT 1 AS x FROM a2_shortlists WHERE shortlist_id = ?", (shortlist["shortlist_id"],)):
            raise OrchestratorError("This shortlist is already loaded. Run `mira status`.")
        wf_id = self._new_workflow(f"Topics from {Path(path).name}", state="DISCOVERING")
        with self.db.tx() as con:
            con.execute("UPDATE orchestrator_workflows SET correlation_id = ? WHERE workflow_id = ?",
                        (shortlist["correlation_id"], wf_id))
            con.execute("INSERT OR IGNORE INTO a2_scoring_models VALUES (?,?,?)",
                        (shortlist["scoring_model_version"], json.dumps(a2.WEIGHTS), now()))
        a2._save(self.db, shortlist, "imported", wf_id, [])
        self._send(wf_id, producer="agent2", consumer="orchestrator", message_type="TopicShortlist",
                   payload=shortlist, key=f"shortlist:{shortlist['shortlist_id']}")
        self.dispatch()
        return wf_id

    # ---- control: pause / resume / cancel

    def pause(self, wf_ref: str, *, actor_id: str, reason: str = "") -> str:
        wf = self.find_workflow(wf_ref)
        if wf["state"] in TERMINAL | {"PAUSED", "BLOCKED", "PUBLISHED", "ANALYTICS_REVIEW"}:
            raise OrchestratorError(f"Can't pause: it is {wf['state'].lower()}.")
        self._move(wf["workflow_id"], "PAUSED", reason or "you paused it", actor_type="human", actor_id=actor_id,
                   extra={"resume_state": wf["state"], "blocked_reason": reason or "You paused it.",
                          "blocked_owner": "you"})
        return f"Paused. Continue with: mira resume {wf['workflow_id'][:8]}"

    def resume(self, wf_ref: str, *, actor_id: str, notes: str | None = None) -> str:
        wf = self.find_workflow(wf_ref)
        wf_id = wf["workflow_id"]
        if wf["state"] not in ("PAUSED", "BLOCKED"):
            raise OrchestratorError(f"Nothing to resume: it is {wf['state'].lower()}.")
        self.expire_due()
        action = json.loads(wf["resume_action_json"] or "null")
        args = (action or {}).get("args", {})
        # Resume checks (doc 18): approval still valid, no open source problem, budget available.
        if args.get("approval_id"):
            a = self.db.get("orchestrator_approvals", "approval_id", args["approval_id"])
            if a["state"] in ("EXPIRED", "REVOKED"):
                raise OrchestratorError(f"The approval this step used is {a['state'].lower()}; it needs a new one.")
        dossier = self.db.one("SELECT v.version_id FROM dossier_versions v JOIN dossiers d ON d.dossier_id = "
                              "v.dossier_id JOIN research_jobs j ON j.job_id = d.job_id JOIN research_requests r ON "
                              "r.request_id = j.request_id WHERE r.workflow_id = ? AND v.state = 'APPROVED' ORDER BY "
                              "v.created_at DESC, v.rowid DESC LIMIT 1", (wf_id,))
        if dossier and a3.blocking_impact(self.db, dossier["version_id"]) and wf["resume_state"] in (
                "SCRIPTING", "SCRIPT_REVIEW", "RECORDING_PRODUCTION"):
            raise OrchestratorError("A source behind a key fact changed. Check it with `mira recheck` first.")
        hold = self.budget.paused("gemini")
        if hold and wf["resume_state"] in ("DISCOVERING", "RESEARCHING", "SCRIPTING"):
            raise OrchestratorError(f"The free Gemini quota is paused until {hold[0]}; try after that.")
        if notes and "notes" in args:
            args["notes"] = notes
        target = wf["resume_state"]
        if target == "TOPIC_REVIEW":
            sl = self.db.one("SELECT shortlist_id FROM a2_shortlists WHERE workflow_id = ? AND state = 'DEFERRED'",
                             (wf_id,))
            if sl:
                with self.db.tx() as con:
                    con.execute("UPDATE a2_shortlist_items SET state = 'PROPOSED' WHERE shortlist_id = ? AND state = "
                                "'DEFERRED'", (sl["shortlist_id"],))
                self._set("a2_shortlists", sl["shortlist_id"], "READY_FOR_HUMAN_REVIEW", "you resumed", actor_id)
        self._move(wf_id, target, "resumed", actor_type="human", actor_id=actor_id)
        self._clear_block(wf_id)
        if action:
            if action["name"] == "effects":
                pass                                  # the decision is recorded; just carry it out again
            self._guard(wf_id, action["name"], **args)
        return self.next_step(wf_id)

    def cancel(self, wf_ref: str, *, actor_id: str, reason: str) -> str:
        wf = self.find_workflow(wf_ref)
        if wf["state"] in TERMINAL | {"PUBLISHED", "ANALYTICS_REVIEW"}:
            raise OrchestratorError(f"Can't cancel: it is {wf['state'].lower()}.")
        for a in self.db.all("SELECT approval_id FROM orchestrator_approvals WHERE workflow_id = ? AND state = "
                             "'PENDING'", (wf["workflow_id"],)):
            with self.db.tx() as con:
                transition(con, "orchestrator_approvals", a["approval_id"], "EXPIRED", actor_type="human",
                           actor_id=actor_id, reason="workflow cancelled")
        for op in self.db.all("SELECT o.operation_id FROM a6_publish_operations o JOIN a6_package_versions v ON "
                              "v.package_version_id = o.package_version_id JOIN a6_publishing_packages k ON "
                              "k.package_id = v.package_id WHERE k.workflow_id = ? AND o.state IN ('PREPARED',"
                              "'APPROVED')", (wf["workflow_id"],)):
            self._set("a6_publish_operations", op["operation_id"], "CANCELLED", "workflow cancelled", actor_id)
        self._move(wf["workflow_id"], "CANCELLED", reason, actor_type="human", actor_id=actor_id)
        return "Cancelled."

    def closed_by_you(self, wf_id: str) -> str | None:
        """The step a topic was at when you closed it, or None if it can't be brought back (rejected, or
        closed by Mira, or posting had started)."""
        wf = self._wf(wf_id)
        if wf["state"] != "CANCELLED":
            return None
        row = self.db.one("SELECT actor_type, details_json FROM audit_events WHERE entity_type = 'workflow' AND "
                          "entity_id = ? AND action_type LIKE '%_TO_CANCELLED' ORDER BY rowid DESC LIMIT 1", (wf_id,))
        if not row or row["actor_type"] != "human":
            return None
        details = json.loads(row["details_json"])
        if details["reason"].endswith("rejected") or details["from"] == "PUBLISHING":
            return None
        return details["from"]

    def reopen(self, wf_ref: str, *, actor_id: str) -> str:
        """Undo "close topic": back to the step it was at, asking you again for any answer it was waiting on.
        CANCELLED is final for Mira itself; only this, on your request, leaves it."""
        wf = self.find_workflow(wf_ref)
        wf_id = wf["workflow_id"]
        before = self.closed_by_you(wf_id)
        if not before:
            raise OrchestratorError("This topic can't be brought back.")
        stage = wf["resume_state"] if before in ("BLOCKED", "PAUSED") else before
        gate = next((g for g, s in REVIEW_STAGE.items() if s == stage), None)
        with self.db.tx() as con:
            con.execute("UPDATE orchestrator_workflows SET state = ?, updated_at = ? WHERE workflow_id = ? AND "
                        "state = 'CANCELLED'", (before, now(), wf_id))
            insert(con, "orchestrator_workflow_stages", {"stage_id": new_id(), "workflow_id": wf_id,
                                                         "stage": before, "entered_at": now()})
            audit(con, actor_type="human", actor_id=actor_id, action="WORKFLOW_REOPENED", entity_type="workflow",
                  entity_id=wf_id, correlation_id=wf["correlation_id"], details={"to": before})
        a = self.db.one("SELECT * FROM orchestrator_approvals WHERE workflow_id = ? AND gate = ? ORDER BY "
                        "requested_at DESC, rowid DESC LIMIT 1", (wf_id, gate)) if gate else None
        if a and a["state"] == "EXPIRED":
            self._request(wf_id, gate, a["entity_type"], a["entity_id"], a["version_id"], a["checksum"],
                          json.loads(a["scope_json"]), self.profile["approval_hours"].get(gate))
        return "Topic restored."

    def recheck(self, wf_ref: str) -> str:
        """Check the approved dossier's sources again before reuse (doc 05)."""
        wf = self.find_workflow(wf_ref)
        dossier = self.db.one("SELECT v.version_id FROM dossier_versions v JOIN dossiers d ON d.dossier_id = "
                              "v.dossier_id JOIN research_jobs j ON j.job_id = d.job_id JOIN research_requests r ON "
                              "r.request_id = j.request_id WHERE r.workflow_id = ? AND v.state = 'APPROVED' ORDER BY "
                              "v.created_at DESC, v.rowid DESC LIMIT 1", (wf["workflow_id"],))
        if not dossier:
            raise OrchestratorError("No approved fact sheet for this topic yet.")
        events = a3.recheck_sources(self.db, dossier["version_id"], **({"fetch": self.fetch} if self.fetch else {}))
        if not events:
            return "Sources checked: nothing changed."
        return "Sources changed: " + ", ".join(e.lower().replace("_", " ") for e in events) + \
            (". A key fact is affected: ask for a revision before going on." if "CRITICAL_ISSUE" in events else ".")

    # ---- backup

    def backup(self) -> Path:
        return backup(self.db, self.settings.data_dir / "backups")

    def restore_check(self) -> dict[str, Any]:
        copies = sorted((self.settings.data_dir / "backups").glob("mira-*.db"))
        if not copies:
            raise OrchestratorError("No backups yet. Run `mira backup` first.")
        return restore_check(copies[-1], self.settings.data_dir / "restore-test")

    # ------------------------------------------------------------------ reading

    def pending(self) -> list[dict[str, Any]]:
        self.expire_due()
        return self.db.all("SELECT a.*, w.subject FROM orchestrator_approvals a JOIN orchestrator_workflows w ON "
                           "w.workflow_id = a.workflow_id WHERE a.state = 'PENDING' ORDER BY a.requested_at")

    def workflows(self, everything: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM orchestrator_workflows"
        if not everything:
            sql += " WHERE state NOT IN ('CANCELLED','FAILED','ANALYTICS_REVIEW')"
        return self.db.all(sql + " ORDER BY created_at, rowid")

    def next_step(self, wf_id: str) -> str:
        wf = self._wf(wf_id)
        short, state = wf_id[:8], wf["state"]
        pending = self.db.one("SELECT approval_id, gate FROM orchestrator_approvals WHERE workflow_id = ? AND state = "
                              "'PENDING' ORDER BY requested_at DESC, rowid DESC LIMIT 1", (wf_id,))
        if state in ("BLOCKED", "PAUSED"):
            who = "Mira" if wf["blocked_owner"] == "mira" else "you"
            return f"Stopped ({who} to fix): {wf['blocked_reason']}\nThen: mira resume {short}"
        if pending:
            p = pending["approval_id"][:8]
            if pending["gate"] == "G1":
                return f"Pick a topic: mira show {p}, then mira decide {p} select --topic 1"
            return (f"Check the {GATE_NAMES[pending['gate']]}: mira show {p}, then mira decide {p} approve "
                    f"(or revise -m \"what to change\")")
        if state == "RECORDING_PRODUCTION":
            return f"Record it using {self.brief_file(wf_id)}, then: mira produce {short} <your video files>"
        if state == "PUBLISHING":
            return "Posting is in progress or waits for its time (`mira publish-due`)."
        if state == "PUBLISHED":
            return "Posted. In a day or two: mira analytics"
        return f"{state.lower().replace('_', ' ')}"

    def show(self, approval_ref: str) -> str:
        a = self.find_approval(approval_ref)
        gate = a["gate"]
        if gate == "G1":
            rows = self.db.all("SELECT item_json FROM a2_shortlist_items WHERE shortlist_id = ? ORDER BY rank",
                               (a["version_id"],))
            lines = []
            for r in rows:
                t = json.loads(r["item_json"])
                lines += [f"{t['rank']}. {t['title_en']}  (score {t['score_total']:.0f}, {t['format_recommendation']})",
                          f"   Why now: {t['why_now']}", f"   Angle: {t['recommended_angle']}",
                          f"   Risks: {'; '.join(t['risks_and_unknowns']) or 'none noted'}"]
                lines += [f"   - {s['url']}" for s in t["source_references"][:3]]
            return "\n".join(lines)
        if gate == "G2":
            return a3.as_text(json.loads(self.db.get("dossier_versions", "version_id", a["version_id"])
                                         ["content_json"]))
        if gate == "G3":
            body = json.loads(self.db.get("a4_script_versions", "version_id", a["version_id"])["content_json"])
            return a4.as_text(body)                 # includes the QA warnings under "Check before you approve"
        if gate == "G4":
            m = self.db.get("a5_render_outputs", "master_version_id", a["version_id"])
            path = self.db.get("a5_assets", "asset_id", m["asset_id"])["path"]
            qa = self.db.one("SELECT report_json FROM a5_qa_reports WHERE master_version_id = ?", (a["version_id"],))
            report = json.loads(qa["report_json"]) if qa else {}
            issues = report.get("issues") or report.get("warnings") or []
            return (f"Video: {path}\nLength: {m['duration_seconds']:.0f} s, {m['resolution']} ({m['aspect_ratio']})"
                    + ("\nCheck these:\n- " + "\n- ".join(map(str, issues)) if issues else "\nAutomatic checks: OK"))
        if gate == "G5":
            content = json.loads(self.db.get("a6_package_versions", "package_version_id", a["version_id"])
                                 ["content_json"])
            md = content["metadata"]
            when = content["schedule"]["scheduled_at"] or "as soon as you approve"
            text = md.get("caption") or md.get("description") or ""
            title = f"Title: {md['title']}\n" if md.get("title") else ""
            return (f"Platform: {content['platform'].title()} ({content['account_ref']})\n"
                    f"Visibility: {content['schedule']['visibility'].lower()}, time: {when}\n{title}\n{text}")
        return self.db.get("a6_learning_reviews", "review_id", a["version_id"])["proposal"]

