"""Inter-agent contracts (blueprint doc 20/21).

Every handoff is a MessageEnvelope that carries a payload checked against the
blueprint's JSON Schema (draft 2020-12, unknown fields rejected). A consumer
validates the contract before it accepts a payload.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime
from functools import lru_cache
from importlib import resources
from typing import Any
from urllib.parse import urlparse

from jsonschema import Draft202012Validator, FormatChecker
from jsonschema.exceptions import ValidationError

from .util import checksum, new_id, now

ENVELOPE_SCHEMA_VERSION = "1.0"
PAYLOAD_SCHEMA_VERSION = "1.0"
SCHEMA_FILE = "inter-agent-payloads-1.0.schema.json"

CONTRACTS = ("TrendCandidateBatch", "TopicShortlist", "ApprovedDossierHandoff", "ApprovedScriptHandoff",
             "ApprovedMasterHandoff", "PlatformPublishingPackage", "AnalyticsSnapshot")


class ContractError(ValueError):
    """A payload or envelope does not match its contract."""


_checker = FormatChecker()


@_checker.checks("uuid", raises=ValueError)
def _is_uuid(value: object) -> bool:
    return not isinstance(value, str) or str(uuid.UUID(value)) == value.lower()


@_checker.checks("date-time", raises=ValueError)
def _is_datetime(value: object) -> bool:
    if not isinstance(value, str):
        return True
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)", value):
        raise ValueError("not RFC 3339")
    datetime.fromisoformat(value.replace("Z", "+00:00"))
    return True


@_checker.checks("uri", raises=ValueError)
def _is_uri(value: object) -> bool:
    if not isinstance(value, str):
        return True
    parts = urlparse(value)
    if not parts.scheme or not (parts.netloc or parts.path) or any(c.isspace() for c in value):
        raise ValueError("not an absolute URI")
    return True


@lru_cache(maxsize=1)
def schema() -> dict[str, Any]:
    text = resources.files("mira.schemas").joinpath(SCHEMA_FILE).read_text(encoding="utf-8")
    return json.loads(text)


@lru_cache(maxsize=None)
def _validator(name: str) -> Draft202012Validator:
    root = schema()
    if name not in root["$defs"]:
        raise ContractError(f"Unknown contract {name}")
    sub = {"$schema": root["$schema"], "$defs": root["$defs"], "$ref": f"#/$defs/{name}"}
    return Draft202012Validator(sub, format_checker=_checker)


def validate(name: str, payload: dict[str, Any]) -> None:
    errors = sorted(_validator(name).iter_errors(payload), key=lambda e: list(e.absolute_path))
    if errors:
        first: ValidationError = errors[0]
        where = "/".join(str(p) for p in first.absolute_path) or "(root)"
        raise ContractError(f"{name} invalid at {where}: {first.message}")


def envelope(*, producer: str, consumer: str, message_type: str, payload: dict[str, Any],
             correlation_id: str, idempotency_key: str, contract: str | None = None) -> dict[str, Any]:
    """Build and check a MessageEnvelope. If `contract` is given the payload is validated first."""
    if contract:
        validate(contract, payload)
    env = {
        "schema_version": ENVELOPE_SCHEMA_VERSION,
        "message_id": new_id(),
        "idempotency_key": idempotency_key,
        "correlation_id": correlation_id,
        "producer": producer,
        "consumer": consumer,
        "message_type": message_type,
        "created_at": now(),
        "payload_schema_version": PAYLOAD_SCHEMA_VERSION,
        "payload": payload,
        "payload_checksum": checksum(payload),
        "trace_context": None,
    }
    validate("MessageEnvelope", env)
    return env


def accept(env: dict[str, Any], contract: str | None = None) -> dict[str, Any]:
    """Consumer side: check the envelope, its checksum and its payload contract."""
    validate("MessageEnvelope", env)
    if checksum(env["payload"]) != env["payload_checksum"]:
        raise ContractError("Payload checksum does not match. Message rejected.")
    if contract:
        validate(contract, env["payload"])
    return env["payload"]
