"""SQLite database for Mira (blueprint doc 22: one local-first DB, strict per-agent table ownership).

- UUID primary keys, UTC ISO 8601 timestamps, canonical JSON + SHA-256 checksums.
- Tables are prefixed by owner: orchestrator_, a1_ ... a6_; Agent 3 tables are unprefixed (as in the blueprint).
- A namespaced migration ledger records every applied migration.
- State changes and their audit event are committed in one transaction.
- Large media stay on disk; the DB stores paths and checksums only.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import states
from .util import new_id, now, sha256_text

CORE = """
CREATE TABLE audit_events (
  audit_event_id TEXT PRIMARY KEY, actor_type TEXT NOT NULL CHECK (actor_type IN ('human','agent','orchestrator','system')),
  actor_id TEXT NOT NULL, action_type TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
  correlation_id TEXT, details_json TEXT NOT NULL, occurred_at TEXT NOT NULL);
CREATE INDEX ix_audit_entity ON audit_events(entity_type, entity_id);
CREATE TRIGGER audit_events_no_update BEFORE UPDATE ON audit_events BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
CREATE TRIGGER audit_events_no_delete BEFORE DELETE ON audit_events BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;

CREATE TABLE orchestrator_workflows (
  workflow_id TEXT PRIMARY KEY, parent_workflow_id TEXT REFERENCES orchestrator_workflows(workflow_id),
  correlation_id TEXT NOT NULL, state TEXT NOT NULL, resume_state TEXT, blocked_reason TEXT, blocked_owner TEXT,
  subject TEXT, resume_action_json TEXT, options_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL);
CREATE UNIQUE INDEX ux_workflow_correlation ON orchestrator_workflows(correlation_id);
CREATE TABLE orchestrator_workflow_stages (
  stage_id TEXT PRIMARY KEY, workflow_id TEXT NOT NULL REFERENCES orchestrator_workflows(workflow_id),
  stage TEXT NOT NULL, entered_at TEXT NOT NULL);
CREATE TABLE orchestrator_tasks (
  task_id TEXT PRIMARY KEY, workflow_id TEXT REFERENCES orchestrator_workflows(workflow_id), stage TEXT NOT NULL,
  agent TEXT NOT NULL, state TEXT NOT NULL, idempotency_key TEXT NOT NULL UNIQUE, result_json TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE orchestrator_task_attempts (
  attempt_id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES orchestrator_tasks(task_id), attempt_no INTEGER NOT NULL,
  state TEXT NOT NULL, failure_class TEXT, error TEXT, started_at TEXT NOT NULL, finished_at TEXT,
  UNIQUE (task_id, attempt_no));
CREATE TABLE orchestrator_approvals (
  approval_id TEXT PRIMARY KEY, workflow_id TEXT REFERENCES orchestrator_workflows(workflow_id),
  gate TEXT NOT NULL CHECK (gate IN ('G1','G2','G3','G4','G5','G6')), entity_type TEXT NOT NULL,
  entity_id TEXT NOT NULL, version_id TEXT NOT NULL, checksum TEXT NOT NULL, scope_json TEXT NOT NULL,
  state TEXT NOT NULL, requested_by TEXT NOT NULL, requested_at TEXT NOT NULL, expires_at TEXT,
  decided_by TEXT, decided_at TEXT, decision TEXT, comments TEXT, decision_key TEXT UNIQUE,
  decision_fingerprint TEXT);
CREATE UNIQUE INDEX ux_one_pending_approval ON orchestrator_approvals(gate, version_id, scope_json) WHERE state = 'PENDING';
CREATE TABLE orchestrator_approval_events (
  event_id TEXT PRIMARY KEY, approval_id TEXT NOT NULL REFERENCES orchestrator_approvals(approval_id),
  event_type TEXT NOT NULL, actor_id TEXT NOT NULL, details_json TEXT NOT NULL, occurred_at TEXT NOT NULL);
CREATE TABLE orchestrator_outbox (
  message_id TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL, consumer TEXT NOT NULL, message_type TEXT NOT NULL,
  correlation_id TEXT NOT NULL, envelope_json TEXT NOT NULL, payload_checksum TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('PENDING','DELIVERED','DEAD_LETTER')), attempts INTEGER NOT NULL DEFAULT 0,
  next_attempt_at TEXT NOT NULL, last_error TEXT, created_at TEXT NOT NULL, delivered_at TEXT,
  UNIQUE (consumer, idempotency_key));
CREATE TABLE orchestrator_inbox (
  consumer TEXT NOT NULL, idempotency_key TEXT NOT NULL, message_id TEXT NOT NULL, payload_checksum TEXT NOT NULL,
  outcome_json TEXT, received_at TEXT NOT NULL, acknowledged_at TEXT, PRIMARY KEY (consumer, idempotency_key));
CREATE TABLE orchestrator_budget_reservations (
  reservation_id TEXT PRIMARY KEY, workflow_id TEXT, provider TEXT NOT NULL, purpose TEXT NOT NULL, day TEXT NOT NULL,
  units INTEGER NOT NULL, cost_minor INTEGER NOT NULL DEFAULT 0, currency TEXT NOT NULL DEFAULT 'INR',
  state TEXT NOT NULL CHECK (state IN ('RESERVED','USED','RELEASED')), actual_units INTEGER, actual_cost_minor INTEGER,
  created_at TEXT NOT NULL, settled_at TEXT);
CREATE TABLE orchestrator_provider_state (
  provider TEXT PRIMARY KEY, paused_until TEXT, reason TEXT, updated_at TEXT NOT NULL);
CREATE TABLE orchestrator_schedules (
  schedule_id TEXT PRIMARY KEY, kind TEXT NOT NULL, cron TEXT NOT NULL, enabled INTEGER NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE orchestrator_provider_credentials (
  credential_id TEXT PRIMARY KEY, provider TEXT NOT NULL, account_ref TEXT NOT NULL, secret_env_names TEXT NOT NULL,
  scopes TEXT, created_at TEXT NOT NULL);
CREATE TABLE orchestrator_prompts (
  prompt_id TEXT NOT NULL, version TEXT NOT NULL, sha256 TEXT NOT NULL, purpose TEXT NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY (prompt_id, version));
CREATE TABLE orchestrator_model_calls (
  call_id TEXT PRIMARY KEY, provider TEXT NOT NULL, model TEXT NOT NULL, prompt_id TEXT NOT NULL,
  prompt_version TEXT NOT NULL, workflow_id TEXT, latency_ms INTEGER, input_tokens INTEGER, output_tokens INTEGER,
  outcome TEXT NOT NULL, validated INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
"""

A1 = """
CREATE TABLE a1_sources (
  source_key TEXT PRIMARY KEY, name TEXT NOT NULL, source_type TEXT NOT NULL, required INTEGER NOT NULL,
  enabled INTEGER NOT NULL, needs_key TEXT, notes TEXT, updated_at TEXT NOT NULL);
CREATE TABLE a1_discovery_jobs (
  job_id TEXT PRIMARY KEY, workflow_id TEXT REFERENCES orchestrator_workflows(workflow_id), state TEXT NOT NULL,
  trend_window TEXT NOT NULL, partial_flags_json TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL,
  finished_at TEXT);
CREATE TABLE a1_collector_attempts (
  attempt_id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES a1_discovery_jobs(job_id), provider TEXT NOT NULL,
  state TEXT NOT NULL, items INTEGER NOT NULL DEFAULT 0, failure_class TEXT, error TEXT,
  started_at TEXT, finished_at TEXT);
CREATE TABLE a1_source_observations (
  observation_id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES a1_discovery_jobs(job_id), provider TEXT NOT NULL,
  source_type TEXT NOT NULL, original_url TEXT NOT NULL, canonical_url TEXT NOT NULL, title TEXT NOT NULL,
  language TEXT NOT NULL, summary TEXT NOT NULL, publisher TEXT, published_at TEXT, discovered_at TEXT NOT NULL,
  flags_json TEXT NOT NULL DEFAULT '[]');
CREATE TABLE a1_seen_urls (canonical_url TEXT PRIMARY KEY, first_seen TEXT NOT NULL);
CREATE TABLE a1_duplicate_clusters (
  cluster_id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES a1_discovery_jobs(job_id), label TEXT NOT NULL,
  created_at TEXT NOT NULL);
CREATE TABLE a1_trend_candidates (
  candidate_id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES a1_discovery_jobs(job_id),
  cluster_id TEXT NOT NULL REFERENCES a1_duplicate_clusters(cluster_id), trend_score REAL NOT NULL,
  trend_status TEXT NOT NULL, india_relevance TEXT NOT NULL, record_json TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE a1_candidate_sources (
  candidate_id TEXT NOT NULL REFERENCES a1_trend_candidates(candidate_id),
  observation_id TEXT NOT NULL REFERENCES a1_source_observations(observation_id), independent_group TEXT NOT NULL,
  PRIMARY KEY (candidate_id, observation_id));
CREATE TABLE a1_trend_snapshots (
  snapshot_id TEXT PRIMARY KEY, candidate_id TEXT NOT NULL REFERENCES a1_trend_candidates(candidate_id),
  signals_json TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE a1_batches (
  batch_id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES a1_discovery_jobs(job_id), payload_json TEXT NOT NULL,
  checksum TEXT NOT NULL, created_at TEXT NOT NULL);
"""

A2 = """
CREATE TABLE a2_scoring_models (version TEXT PRIMARY KEY, weights_json TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE a2_shortlists (
  shortlist_id TEXT PRIMARY KEY, workflow_id TEXT REFERENCES orchestrator_workflows(workflow_id), batch_id TEXT NOT NULL,
  state TEXT NOT NULL, scoring_model_version TEXT NOT NULL REFERENCES a2_scoring_models(version),
  payload_json TEXT NOT NULL, checksum TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE a2_topic_evaluations (
  evaluation_id TEXT PRIMARY KEY, shortlist_id TEXT NOT NULL REFERENCES a2_shortlists(shortlist_id),
  candidate_id TEXT NOT NULL, scoring_model_version TEXT NOT NULL, scores_json TEXT NOT NULL, score_total REAL,
  coverage REAL NOT NULL, eligible INTEGER NOT NULL, exclusion_reason TEXT, created_at TEXT NOT NULL);
CREATE TABLE a2_shortlist_items (
  topic_id TEXT PRIMARY KEY, shortlist_id TEXT NOT NULL REFERENCES a2_shortlists(shortlist_id), rank INTEGER NOT NULL,
  title_en TEXT NOT NULL, title_hi TEXT, item_json TEXT NOT NULL, checksum TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('PROPOSED','SELECTED','REJECTED','DEFERRED')), created_at TEXT NOT NULL);
CREATE TABLE a2_editorial_feedback (
  feedback_id TEXT PRIMARY KEY, topic_id TEXT NOT NULL REFERENCES a2_shortlist_items(topic_id),
  action TEXT NOT NULL CHECK (action IN ('SELECTED','REJECTED','DEFERRED','MORE_RESEARCH','ANGLE_REVISION')),
  comments TEXT, actor_id TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TRIGGER a2_feedback_append_only BEFORE UPDATE ON a2_editorial_feedback BEGIN SELECT RAISE(ABORT, 'feedback is append-only'); END;
"""

A3 = """
CREATE TABLE research_requests (
  request_id TEXT PRIMARY KEY, workflow_id TEXT REFERENCES orchestrator_workflows(workflow_id), topic_id TEXT NOT NULL,
  title_en TEXT NOT NULL, title_hi TEXT, payload_json TEXT NOT NULL, checksum TEXT NOT NULL,
  approval_ref TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE research_questions (
  question_id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES research_requests(request_id),
  text TEXT NOT NULL, position INTEGER NOT NULL);
CREATE TABLE research_jobs (
  job_id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES research_requests(request_id), state TEXT NOT NULL,
  depth_level INTEGER NOT NULL CHECK (depth_level IN (1,2,3)), depth_reasons_json TEXT NOT NULL,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE research_attempts (
  attempt_id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES research_jobs(job_id), attempt_no INTEGER NOT NULL,
  state TEXT NOT NULL, error TEXT, started_at TEXT NOT NULL, finished_at TEXT, UNIQUE (job_id, attempt_no));
CREATE TABLE sources (
  source_id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES research_jobs(job_id), url TEXT NOT NULL,
  title TEXT NOT NULL, publisher TEXT, source_type TEXT NOT NULL, is_primary INTEGER NOT NULL,
  independence_group TEXT NOT NULL, published_at TEXT, retrieved_at TEXT NOT NULL, retrieval_status TEXT NOT NULL,
  content_sha256 TEXT, flags_json TEXT NOT NULL DEFAULT '[]');
CREATE TABLE source_assessments (
  assessment_id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(source_id), model TEXT NOT NULL,
  components_json TEXT NOT NULL, score REAL, band TEXT NOT NULL, warning_flags_json TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE source_passages (
  passage_id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(source_id), text TEXT NOT NULL,
  position INTEGER NOT NULL);
CREATE TABLE claims (
  claim_id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES research_jobs(job_id), statement TEXT NOT NULL,
  claim_type TEXT NOT NULL CHECK (claim_type IN ('FACT','PREDICTION','OPINION','INTERPRETATION')),
  status TEXT NOT NULL CHECK (status IN ('VERIFIED','PARTIALLY_VERIFIED','DISPUTED','UNVERIFIED','FALSE')),
  importance TEXT NOT NULL CHECK (importance IN ('CRITICAL','IMPORTANT','SUPPORTING')),
  is_statistic INTEGER NOT NULL, explanation TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE claim_evidence (
  evidence_id TEXT PRIMARY KEY, claim_id TEXT NOT NULL REFERENCES claims(claim_id),
  source_id TEXT NOT NULL REFERENCES sources(source_id), passage_id TEXT NOT NULL REFERENCES source_passages(passage_id),
  direction TEXT NOT NULL CHECK (direction IN ('SUPPORTS','CONTRADICTS','CONTEXT')), quote TEXT NOT NULL);
CREATE TABLE dossiers (
  dossier_id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES research_jobs(job_id), created_at TEXT NOT NULL);
CREATE TABLE dossier_versions (
  version_id TEXT PRIMARY KEY, dossier_id TEXT NOT NULL REFERENCES dossiers(dossier_id), version_no INTEGER NOT NULL,
  state TEXT NOT NULL, content_json TEXT NOT NULL, checksum TEXT NOT NULL, created_at TEXT NOT NULL,
  submitted_at TEXT, UNIQUE (dossier_id, version_no));
CREATE TRIGGER dossier_content_immutable BEFORE UPDATE OF content_json, checksum ON dossier_versions
  WHEN OLD.state != 'DRAFT' BEGIN SELECT RAISE(ABORT, 'submitted dossier content is immutable'); END;
CREATE TABLE dossier_impact_events (
  event_id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES dossier_versions(version_id), kind TEXT NOT NULL,
  details TEXT NOT NULL, blocking INTEGER NOT NULL, created_at TEXT NOT NULL, resolved_at TEXT, resolution TEXT);
"""

A4 = """
CREATE TABLE a4_script_packages (
  package_id TEXT PRIMARY KEY, workflow_id TEXT REFERENCES orchestrator_workflows(workflow_id),
  dossier_version_id TEXT NOT NULL REFERENCES dossier_versions(version_id),
  format TEXT NOT NULL CHECK (format IN ('SHORT','DOCUMENTARY')), language TEXT NOT NULL CHECK (language IN ('EN','HI')),
  created_at TEXT NOT NULL);
CREATE TABLE a4_script_versions (
  version_id TEXT PRIMARY KEY, package_id TEXT NOT NULL REFERENCES a4_script_packages(package_id),
  version_no INTEGER NOT NULL, state TEXT NOT NULL, content_json TEXT NOT NULL, checksum TEXT NOT NULL,
  created_at TEXT NOT NULL, UNIQUE (package_id, version_no));
CREATE TRIGGER a4_script_immutable BEFORE UPDATE OF content_json, checksum ON a4_script_versions
  BEGIN SELECT RAISE(ABORT, 'script versions are immutable; make a new version'); END;
CREATE TABLE a4_script_segments (
  segment_id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES a4_script_versions(version_id),
  position INTEGER NOT NULL, kind TEXT NOT NULL, chapter TEXT, narration TEXT NOT NULL, on_screen_text TEXT,
  start_seconds REAL NOT NULL, end_seconds REAL NOT NULL);
CREATE TABLE a4_script_claim_links (
  segment_id TEXT NOT NULL REFERENCES a4_script_segments(segment_id),
  claim_id TEXT NOT NULL REFERENCES claims(claim_id), PRIMARY KEY (segment_id, claim_id));
CREATE TABLE a4_script_assets (
  asset_ref_id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES a4_script_versions(version_id),
  kind TEXT NOT NULL, description TEXT NOT NULL, synthetic INTEGER NOT NULL);
CREATE TABLE a4_script_qa_results (
  qa_id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES a4_script_versions(version_id), check_name TEXT NOT NULL,
  passed INTEGER NOT NULL, details TEXT NOT NULL, created_at TEXT NOT NULL);
"""

A5 = """
CREATE TABLE a5_assets (
  asset_id TEXT PRIMARY KEY, kind TEXT NOT NULL CHECK (kind IN ('ORIGINAL','DERIVED','SUBTITLE','THUMBNAIL','REPORT')),
  path TEXT NOT NULL, checksum TEXT NOT NULL, parent_asset_id TEXT REFERENCES a5_assets(asset_id),
  generated INTEGER NOT NULL DEFAULT 0, metadata_json TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TRIGGER a5_assets_immutable BEFORE UPDATE OF path, checksum ON a5_assets
  BEGIN SELECT RAISE(ABORT, 'assets are immutable; derived assets get new IDs'); END;
CREATE TABLE a5_asset_rights (
  asset_id TEXT PRIMARY KEY REFERENCES a5_assets(asset_id), rights_basis TEXT NOT NULL, attribution TEXT,
  synthetic INTEGER NOT NULL, disclosure TEXT);
CREATE TABLE a5_recording_sessions (
  session_id TEXT PRIMARY KEY, script_version_id TEXT NOT NULL REFERENCES a4_script_versions(version_id),
  brief_json TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE a5_edit_projects (
  project_id TEXT PRIMARY KEY, workflow_id TEXT REFERENCES orchestrator_workflows(workflow_id),
  script_version_id TEXT NOT NULL REFERENCES a4_script_versions(version_id), state TEXT NOT NULL,
  profile TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE a5_timeline_segments (
  segment_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES a5_edit_projects(project_id), position INTEGER NOT NULL,
  source_asset_id TEXT NOT NULL REFERENCES a5_assets(asset_id), source_start REAL NOT NULL, source_end REAL NOT NULL,
  output_start REAL NOT NULL, output_end REAL NOT NULL, reason TEXT NOT NULL);
CREATE TABLE a5_render_jobs (
  render_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES a5_edit_projects(project_id),
  attempt_no INTEGER NOT NULL, state TEXT NOT NULL CHECK (state IN ('RUNNING','SUCCEEDED','FAILED')),
  error TEXT, started_at TEXT NOT NULL, finished_at TEXT, UNIQUE (project_id, attempt_no));
CREATE TABLE a5_render_outputs (
  master_version_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES a5_edit_projects(project_id),
  render_id TEXT NOT NULL REFERENCES a5_render_jobs(render_id), asset_id TEXT NOT NULL REFERENCES a5_assets(asset_id),
  version_no INTEGER NOT NULL, checksum TEXT NOT NULL, duration_seconds REAL NOT NULL, resolution TEXT NOT NULL,
  aspect_ratio TEXT NOT NULL, state TEXT NOT NULL CHECK (state IN ('READY_FOR_REVIEW','APPROVED','REVISION_REQUESTED','REJECTED','SUPERSEDED')),
  created_at TEXT NOT NULL);
CREATE TABLE a5_qa_reports (
  qa_id TEXT PRIMARY KEY, master_version_id TEXT NOT NULL REFERENCES a5_render_outputs(master_version_id),
  passed INTEGER NOT NULL, report_json TEXT NOT NULL, created_at TEXT NOT NULL);
"""

A5_SMART = """
CREATE TABLE a5_timeline_items (
  item_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES a5_edit_projects(project_id),
  track TEXT NOT NULL, op TEXT NOT NULL, out_start REAL NOT NULL, out_end REAL NOT NULL,
  source_asset_id TEXT REFERENCES a5_assets(asset_id), src_start REAL NOT NULL, src_end REAL NOT NULL,
  params_json TEXT NOT NULL, confidence REAL NOT NULL, provenance_json TEXT NOT NULL, license_json TEXT NOT NULL,
  status TEXT NOT NULL);
CREATE INDEX a5_timeline_items_project ON a5_timeline_items(project_id, track, out_start);
CREATE TABLE a5_edit_decisions (
  decision_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES a5_edit_projects(project_id), seq INTEGER NOT NULL,
  kind TEXT NOT NULL, src_start REAL NOT NULL, src_end REAL NOT NULL, text TEXT NOT NULL, confidence REAL NOT NULL,
  suggested TEXT NOT NULL, applied INTEGER NOT NULL, outcome TEXT NOT NULL, reason TEXT NOT NULL, resolution TEXT);
CREATE TABLE a5_media_candidates (
  candidate_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES a5_edit_projects(project_id),
  sentence INTEGER, provider TEXT NOT NULL, provider_item_id TEXT NOT NULL, title TEXT NOT NULL,
  canonical_url TEXT, original_url TEXT, creator TEXT, published TEXT, licence TEXT, rights_status TEXT NOT NULL,
  authenticity TEXT NOT NULL, provenance_confidence REAL NOT NULL, relevance REAL NOT NULL,
  decision TEXT NOT NULL CHECK (decision IN ('INCLUDED','REVIEW','REJECTED','DUPLICATE','UNUSED')),
  reason TEXT NOT NULL, metadata_json TEXT NOT NULL, retrieved_at TEXT NOT NULL,
  asset_id TEXT REFERENCES a5_assets(asset_id), resolution TEXT);
CREATE INDEX a5_media_candidates_project ON a5_media_candidates(project_id, decision);
CREATE TABLE a5_provider_status (
  provider TEXT PRIMARY KEY, state TEXT NOT NULL, failures INTEGER NOT NULL, last_error TEXT,
  last_ok_at TEXT, checked_at TEXT NOT NULL);
"""

A6 = """
CREATE TABLE a6_platform_capabilities (
  platform TEXT NOT NULL, version TEXT NOT NULL, config_json TEXT NOT NULL, loaded_at TEXT NOT NULL,
  PRIMARY KEY (platform, version));
CREATE TABLE a6_platform_accounts (
  account_ref TEXT PRIMARY KEY, platform TEXT NOT NULL, label TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE a6_publishing_packages (
  package_id TEXT PRIMARY KEY, workflow_id TEXT REFERENCES orchestrator_workflows(workflow_id),
  master_version_id TEXT NOT NULL REFERENCES a5_render_outputs(master_version_id), platform TEXT NOT NULL,
  account_ref TEXT NOT NULL REFERENCES a6_platform_accounts(account_ref), created_at TEXT NOT NULL);
CREATE TABLE a6_package_versions (
  package_version_id TEXT PRIMARY KEY, package_id TEXT NOT NULL REFERENCES a6_publishing_packages(package_id),
  version_no INTEGER NOT NULL, state TEXT NOT NULL, content_json TEXT NOT NULL, checksum TEXT NOT NULL,
  validation_json TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE (package_id, version_no));
CREATE TRIGGER a6_package_immutable BEFORE UPDATE OF content_json, checksum ON a6_package_versions
  BEGIN SELECT RAISE(ABORT, 'package versions are immutable; make a new version'); END;
CREATE TABLE a6_publish_operations (
  operation_id TEXT PRIMARY KEY, package_version_id TEXT NOT NULL REFERENCES a6_package_versions(package_version_id),
  approval_id TEXT REFERENCES orchestrator_approvals(approval_id), kind TEXT NOT NULL CHECK (kind IN ('API','MANUAL')),
  state TEXT NOT NULL, upload_ref TEXT, remote_id TEXT, remote_url TEXT, evidence TEXT, created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL);
CREATE UNIQUE INDEX ux_one_live_publish ON a6_publish_operations(package_version_id)
  WHERE state IN ('APPROVED','SUBMITTING','PROCESSING','UNKNOWN','SCHEDULED','PUBLISHED');
CREATE TABLE a6_publish_attempts (
  attempt_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL REFERENCES a6_publish_operations(operation_id),
  attempt_no INTEGER NOT NULL, state TEXT NOT NULL, failure_class TEXT, error TEXT, started_at TEXT NOT NULL,
  finished_at TEXT, UNIQUE (operation_id, attempt_no));
CREATE TABLE a6_platform_posts (
  post_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL REFERENCES a6_publish_operations(operation_id),
  platform TEXT NOT NULL, remote_id TEXT NOT NULL, url TEXT, published_at TEXT NOT NULL);
CREATE TABLE a6_analytics_snapshots (
  snapshot_id TEXT PRIMARY KEY, post_id TEXT NOT NULL REFERENCES a6_platform_posts(post_id), state TEXT NOT NULL,
  payload_json TEXT, collected_at TEXT NOT NULL);
CREATE TABLE a6_analytics_metrics (
  snapshot_id TEXT NOT NULL REFERENCES a6_analytics_snapshots(snapshot_id), name TEXT NOT NULL, value REAL NOT NULL,
  unit TEXT NOT NULL, window TEXT NOT NULL, definition TEXT NOT NULL, PRIMARY KEY (snapshot_id, name, window));
CREATE TABLE a6_learning_reviews (
  review_id TEXT PRIMARY KEY, snapshot_id TEXT REFERENCES a6_analytics_snapshots(snapshot_id), proposal TEXT NOT NULL,
  decision TEXT CHECK (decision IN ('ACCEPTED','REJECTED')), actor_id TEXT, created_at TEXT NOT NULL, decided_at TEXT);
"""

MIGRATIONS: list[tuple[str, str, str]] = [
    ("orchestrator", "001_initial", CORE), ("agent1", "001_initial", A1), ("agent2", "001_initial", A2),
    ("agent3", "001_initial", A3), ("agent4", "001_initial", A4), ("agent5", "001_initial", A5), ("agent5", "002_smart_edit", A5_SMART),
    ("agent6", "001_initial", A6),
]

# Which lifecycle each state-bearing table follows (only code constants reach SQL identifiers).
STATEFUL: dict[str, tuple[str, str]] = {
    "orchestrator_workflows": ("workflow_id", "workflow"),
    "orchestrator_tasks": ("task_id", "task"),
    "orchestrator_approvals": ("approval_id", "approval"),
    "a1_discovery_jobs": ("job_id", "discovery_job"),
    "a1_collector_attempts": ("attempt_id", "collector_attempt"),
    "a2_shortlists": ("shortlist_id", "shortlist"),
    "research_jobs": ("job_id", "research_job"),
    "research_attempts": ("attempt_id", "research_attempt"),
    "dossier_versions": ("version_id", "dossier_version"),
    "a4_script_versions": ("version_id", "script"),
    "a5_edit_projects": ("project_id", "production_job"),
    "a6_package_versions": ("package_version_id", "package"),
    "a6_publish_operations": ("operation_id", "publish_op"),
    "a6_analytics_snapshots": ("snapshot_id", "analytics"),
}


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.migrate()

    def _open(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
        con.execute("PRAGMA busy_timeout = 5000")
        return con

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """One short transaction. Never make network calls inside it."""
        con = self._open()
        try:
            con.execute("BEGIN IMMEDIATE")
            yield con
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
        finally:
            con.close()

    def migrate(self) -> list[str]:
        applied = []
        con = self._open()
        try:
            con.execute("PRAGMA journal_mode = WAL")
            con.execute("CREATE TABLE IF NOT EXISTS schema_migrations (namespace TEXT NOT NULL, version TEXT NOT NULL,"
                        " checksum TEXT NOT NULL, applied_at TEXT NOT NULL, PRIMARY KEY (namespace, version))")
            done = {(r["namespace"], r["version"]): r["checksum"]
                    for r in con.execute("SELECT * FROM schema_migrations")}
            for ns, ver, sql in MIGRATIONS:
                digest = sha256_text(sql)
                if (ns, ver) in done:
                    if done[(ns, ver)] != digest:
                        raise RuntimeError(f"Migration {ns}/{ver} changed after it was applied.")
                    continue
                con.execute("BEGIN IMMEDIATE")
                try:
                    for stmt in _statements(sql):
                        con.execute(stmt)
                    con.execute("INSERT INTO schema_migrations VALUES (?,?,?,?)", (ns, ver, digest, now()))
                    con.execute("COMMIT")
                except BaseException:
                    con.execute("ROLLBACK")
                    raise
                applied.append(f"{ns}/{ver}")
        finally:
            con.close()
        return applied

    # ---- small repository helpers (table/column names are code constants, values are bound) ----
    def one(self, sql: str, args: tuple | list = ()) -> dict[str, Any] | None:
        con = self._open()
        try:
            row = con.execute(sql, args).fetchone()
            return dict(row) if row else None
        finally:
            con.close()

    def all(self, sql: str, args: tuple | list = ()) -> list[dict[str, Any]]:
        con = self._open()
        try:
            return [dict(r) for r in con.execute(sql, args)]
        finally:
            con.close()

    def get(self, table: str, key: str, value: str) -> dict[str, Any]:
        row = self.one(f"SELECT * FROM {table} WHERE {key} = ?", (value,))
        if row is None:
            raise KeyError(f"No {table} record {value}")
        return row


def _statements(sql: str) -> list[str]:
    """Split a migration into statements, keeping trigger bodies together."""
    out, buf = [], ""
    for line in sql.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            if buf.strip():
                out.append(buf.strip())
            buf = ""
    if buf.strip():
        raise RuntimeError("Incomplete SQL statement in migration")
    return out


def insert(con: sqlite3.Connection, table: str, row: dict[str, Any]) -> None:
    cols = ",".join(row)
    con.execute(f"INSERT INTO {table} ({cols}) VALUES ({','.join('?' * len(row))})", list(row.values()))


def audit(con: sqlite3.Connection, *, actor_type: str, actor_id: str, action: str, entity_type: str,
          entity_id: str, correlation_id: str | None = None, details: dict[str, Any] | None = None) -> None:
    insert(con, "audit_events", {
        "audit_event_id": new_id(), "actor_type": actor_type, "actor_id": actor_id, "action_type": action,
        "entity_type": entity_type, "entity_id": entity_id, "correlation_id": correlation_id,
        "details_json": json.dumps(details or {}, ensure_ascii=False, sort_keys=True), "occurred_at": now()})


def transition(con: sqlite3.Connection, table: str, entity_id: str, to: str, *, actor_type: str, actor_id: str,
               expected: str | None = None, correlation_id: str | None = None, reason: str = "",
               extra: dict[str, Any] | None = None) -> str:
    """Check and apply one lifecycle transition plus its audit event (same transaction). Returns old state."""
    key, machine = STATEFUL[table]
    row = con.execute(f"SELECT state FROM {table} WHERE {key} = ?", (entity_id,)).fetchone()
    if row is None:
        raise KeyError(f"No {table} record {entity_id}")
    current = row["state"]
    if expected is not None and current != expected:
        raise states.TransitionError(f"{machine} {entity_id[:8]} is {current}, expected {expected}")
    states.check(machine, current, to)
    sets = {"state": to, **(extra or {})}
    cols = [c for c in ("updated_at",) if _has_column(con, table, c)]
    sets.update({c: now() for c in cols})
    con.execute(f"UPDATE {table} SET {', '.join(f'{c} = ?' for c in sets)} WHERE {key} = ?",
                [*sets.values(), entity_id])
    audit(con, actor_type=actor_type, actor_id=actor_id, action=f"{machine.upper()}_{current}_TO_{to}",
          entity_type=machine, entity_id=entity_id, correlation_id=correlation_id,
          details={"from": current, "to": to, "reason": reason})
    return current


_COLUMNS: dict[str, set[str]] = {}


def _has_column(con: sqlite3.Connection, table: str, column: str) -> bool:
    if table not in _COLUMNS:
        _COLUMNS[table] = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
    return column in _COLUMNS[table]


# ---------------- backup and restore check (blueprint: daily, keep 30, monthly restore test) -------------

def backup(db: Database, folder: Path, keep: int = 30) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"mira-{now().replace(':', '').replace('-', '')}.db"
    src = sqlite3.connect(db.path)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)                       # SQLite online backup API: safe while Mira is running
    finally:
        dst.close()
        src.close()
    copies = sorted(folder.glob("mira-*.db"))
    for old in copies[:-keep]:
        old.unlink()
    return target


def restore_check(backup_file: Path, scratch_dir: Path) -> dict[str, Any]:
    """Restore a backup into a separate file and check it. Never touches the live database."""
    scratch_dir.mkdir(parents=True, exist_ok=True)
    trial = scratch_dir / f"restore-test-{backup_file.name}"
    shutil.copy2(backup_file, trial)
    con = sqlite3.connect(trial)
    try:
        integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
        fk_problems = con.execute("PRAGMA foreign_key_check").fetchall()
        migrations = con.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
    finally:
        con.close()
        trial.unlink(missing_ok=True)
    return {"integrity": integrity, "foreign_key_problems": len(fk_problems), "migrations": migrations,
            "ok": integrity == "ok" and not fk_problems and migrations == len(MIGRATIONS)}
