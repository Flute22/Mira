"""Lifecycle state machines (blueprint doc 23).

Each domain object has its own lifecycle. A transition is allowed only if it
is listed here; the Orchestrator commits the new state and an audit event in
one database transaction.
"""

from __future__ import annotations


class TransitionError(RuntimeError):
    """A requested state change is not allowed."""


def _chain(*states: str) -> dict[str, set[str]]:
    return {a: {b} for a, b in zip(states, states[1:])}


_STAGES = ("CREATED", "DISCOVERING", "TOPIC_REVIEW", "RESEARCHING", "RESEARCH_REVIEW", "SCRIPTING",
           "SCRIPT_REVIEW", "RECORDING_PRODUCTION", "VIDEO_REVIEW", "PLATFORM_PACKAGING", "PUBLISH_REVIEW",
           "PUBLISHING", "PUBLISHED", "ANALYTICS_REVIEW")
_CONTROL = {"PAUSED", "BLOCKED", "FAILED", "CANCELLED"}

WORKFLOW: dict[str, set[str]] = _chain(*_STAGES)
# Revision loops: a review stage can send work back to the stage that made it.
WORKFLOW["RESEARCH_REVIEW"] |= {"RESEARCHING"}
WORKFLOW["SCRIPT_REVIEW"] |= {"SCRIPTING", "RESEARCHING"}      # unsupported claim goes back to Agent 3
WORKFLOW["SCRIPTING"] |= {"RESEARCHING"}       # Agent 4 found a gap the dossier cannot cover
WORKFLOW["VIDEO_REVIEW"] |= {"RECORDING_PRODUCTION"}
WORKFLOW["RECORDING_PRODUCTION"] |= {"SCRIPTING"}             # you asked for a new script before recording
for _stage in ("PLATFORM_PACKAGING", "PUBLISH_REVIEW", "PUBLISHING"):   # a new video, while nothing is posted yet
    WORKFLOW[_stage] |= {"RECORDING_PRODUCTION"}
WORKFLOW["PUBLISH_REVIEW"] |= {"PLATFORM_PACKAGING"}
WORKFLOW["PUBLISHING"] |= {"PUBLISH_REVIEW"}                   # another platform after the first post
WORKFLOW["PUBLISHED"] |= {"PUBLISH_REVIEW"}
WORKFLOW["ANALYTICS_REVIEW"] = {"PUBLISH_REVIEW"}
for _s in _STAGES[:-1] + ("ANALYTICS_REVIEW",):
    WORKFLOW.setdefault(_s, set())
    WORKFLOW[_s] |= {"PAUSED", "BLOCKED", "FAILED", "CANCELLED"}
# PAUSED / BLOCKED return to the stage they left (checked by the Orchestrator).
WORKFLOW["PAUSED"] = set(_STAGES) | {"CANCELLED", "BLOCKED"}
WORKFLOW["BLOCKED"] = set(_STAGES) | {"CANCELLED", "PAUSED", "FAILED"}
WORKFLOW["FAILED"] = {"CANCELLED"}          # not restartable automatically; recovery is a human choice
WORKFLOW["CANCELLED"] = set()
WORKFLOW["PUBLISHED"] |= {"ANALYTICS_REVIEW"}
WORKFLOW["PUBLISHED"] -= {"PAUSED", "FAILED"}

APPROVAL = {"PENDING": {"APPROVED", "REVISION_REQUESTED", "REJECTED", "EXPIRED"},
            "APPROVED": {"REVOKED", "EXPIRED"},
            "REVISION_REQUESTED": set(), "REJECTED": set(), "EXPIRED": set(), "REVOKED": set()}

TASK = {"QUEUED": {"RUNNING", "CANCELLED"},
        "RUNNING": {"SUCCEEDED", "PARTIALLY_SUCCEEDED", "FAILED", "CANCELLED", "TIMED_OUT"},
        "SUCCEEDED": set(), "PARTIALLY_SUCCEEDED": set(), "FAILED": set(), "CANCELLED": set(), "TIMED_OUT": set()}

DISCOVERY_JOB = {"QUEUED": {"RUNNING", "CANCELLED"},
                 "RUNNING": {"COMPLETED", "PARTIALLY_COMPLETED", "FAILED", "CANCELLED"},
                 "COMPLETED": set(), "PARTIALLY_COMPLETED": set(), "FAILED": set(), "CANCELLED": set()}

COLLECTOR_ATTEMPT = {"PENDING": {"RUNNING", "SKIPPED"},
                     "RUNNING": {"SUCCEEDED", "RATE_LIMITED", "FAILED"},
                     "SUCCEEDED": set(), "RATE_LIMITED": set(), "FAILED": set(), "SKIPPED": set()}

SHORTLIST = {"DRAFT": {"READY_FOR_HUMAN_REVIEW", "SUPERSEDED"},
             "READY_FOR_HUMAN_REVIEW": {"SELECTED", "PARTIALLY_SELECTED", "REJECTED", "DEFERRED", "SUPERSEDED"},
             "PARTIALLY_SELECTED": {"SELECTED", "SUPERSEDED"},
             "DEFERRED": {"READY_FOR_HUMAN_REVIEW", "SUPERSEDED"},
             "SELECTED": {"SUPERSEDED"}, "REJECTED": {"SUPERSEDED"}, "SUPERSEDED": set()}

RESEARCH_JOB = {"QUEUED": {"VALIDATING", "CANCELLED"},
                "VALIDATING": {"RESEARCHING", "FAILED", "CANCELLED"},
                "RESEARCHING": {"PARTIALLY_COMPLETED", "AWAITING_HUMAN_REVIEW", "FAILED", "CANCELLED"},
                "PARTIALLY_COMPLETED": {"AWAITING_HUMAN_REVIEW", "RESEARCHING", "FAILED", "CANCELLED"},
                "AWAITING_HUMAN_REVIEW": {"COMPLETED", "RESEARCHING", "CANCELLED"},
                "FAILED": {"QUEUED"},       # explicit re-queue only
                "COMPLETED": set(), "CANCELLED": set()}

RESEARCH_ATTEMPT = {"RUNNING": {"COMPLETED", "PARTIALLY_COMPLETED", "FAILED", "CANCELLED"},
                    "COMPLETED": set(), "PARTIALLY_COMPLETED": set(), "FAILED": set(), "CANCELLED": set()}

DOSSIER_VERSION = {"DRAFT": {"SUBMITTED"},
                   "SUBMITTED": {"APPROVED", "REVISION_REQUESTED", "REJECTED", "SUPERSEDED"},
                   "APPROVED": {"SUPERSEDED"}, "REVISION_REQUESTED": {"SUPERSEDED"},
                   "REJECTED": {"SUPERSEDED"}, "SUPERSEDED": set()}

SCRIPT = {"DRAFT": {"QA_PENDING", "SUPERSEDED"},
          "QA_PENDING": {"READY_FOR_REVIEW", "DRAFT", "SUPERSEDED"},
          "READY_FOR_REVIEW": {"APPROVED", "REVISION_REQUESTED", "REJECTED", "SUPERSEDED"},
          "APPROVED": {"SUPERSEDED"}, "REVISION_REQUESTED": {"SUPERSEDED"},
          "REJECTED": {"SUPERSEDED"}, "SUPERSEDED": set()}

PRODUCTION_JOB = _chain("QUEUED", "ASSET_INGESTION", "ASSET_VALIDATION", "TRANSCRIPTION", "EDIT_PLANNING",
                        "ROUGH_CUT", "FINAL_EDIT", "RENDERING", "QA", "READY_FOR_REVIEW")
PRODUCTION_JOB["READY_FOR_REVIEW"] = {"APPROVED", "REVISION_REQUESTED"}
PRODUCTION_JOB["RENDERING"] |= {"RENDERING"}        # retry a failed render from durable state
for _s in list(PRODUCTION_JOB):
    if _s != "READY_FOR_REVIEW":
        PRODUCTION_JOB[_s] |= {"FAILED", "CANCELLED"}
PRODUCTION_JOB.update({"APPROVED": set(), "REVISION_REQUESTED": set(), "FAILED": set(), "CANCELLED": set()})

PACKAGE = {"DRAFT": {"VALIDATING", "SUPERSEDED"},
           "VALIDATING": {"READY_FOR_REVIEW", "DRAFT", "SUPERSEDED"},
           "READY_FOR_REVIEW": {"APPROVED", "REVISION_REQUESTED", "REJECTED", "SUPERSEDED"},
           "APPROVED": {"SUPERSEDED"}, "REVISION_REQUESTED": {"SUPERSEDED"},
           "REJECTED": {"SUPERSEDED"}, "SUPERSEDED": set()}

PUBLISH_OP = {"PREPARED": {"APPROVED", "CANCELLED"},
              "APPROVED": {"SUBMITTING", "CANCELLED"},
              "SUBMITTING": {"PROCESSING", "PUBLISHED", "SCHEDULED", "FAILED", "UNKNOWN"},
              "PROCESSING": {"PUBLISHED", "SCHEDULED", "FAILED", "UNKNOWN"},
              "UNKNOWN": {"PUBLISHED", "SCHEDULED", "FAILED"},   # only after checking the platform
              "SCHEDULED": {"PUBLISHED", "CANCELLED"},
              "PUBLISHED": set(), "FAILED": set(), "CANCELLED": set()}

ANALYTICS = {"SCHEDULED": {"COLLECTING"},
             "COLLECTING": {"COMPLETED", "PARTIALLY_COLLECTED", "FAILED"},
             "COMPLETED": set(), "PARTIALLY_COLLECTED": set(), "FAILED": set()}

MACHINES: dict[str, dict[str, set[str]]] = {
    "workflow": WORKFLOW, "approval": APPROVAL, "task": TASK, "discovery_job": DISCOVERY_JOB,
    "collector_attempt": COLLECTOR_ATTEMPT, "shortlist": SHORTLIST, "research_job": RESEARCH_JOB,
    "research_attempt": RESEARCH_ATTEMPT, "dossier_version": DOSSIER_VERSION, "script": SCRIPT,
    "production_job": PRODUCTION_JOB, "package": PACKAGE, "publish_op": PUBLISH_OP, "analytics": ANALYTICS,
}

TERMINAL = {name: {s for s, nxt in m.items() if not nxt} for name, m in MACHINES.items()}


def check(machine: str, current: str, nxt: str) -> None:
    table = MACHINES[machine]
    if current not in table:
        raise TransitionError(f"{machine}: unknown state {current}")
    if nxt not in table[current]:
        raise TransitionError(f"{machine}: {current} -> {nxt} is not allowed")
