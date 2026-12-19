"""Small shared helpers: IDs, UTC time, canonical JSON and checksums (blueprint: deterministic code)."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


def new_id() -> str:
    """Random UUID used for every record and message."""
    return str(uuid.uuid4())


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def now() -> str:
    """Current time as an ISO 8601 UTC string, e.g. 2026-12-18T10:00:00Z."""
    return iso(utc_now())


def iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_time(text: str) -> datetime:
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def later(**delta: float) -> str:
    return iso(utc_now() + timedelta(**delta))


def canonical_json(value: Any) -> str:
    """Stable JSON text: sorted keys, no extra spaces, UTF-8 kept as is."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def checksum(value: Any) -> str:
    """SHA-256 of the canonical JSON form of a value."""
    return sha256_text(canonical_json(value))


def checksum_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def file_uri(path: Path) -> str:
    return path.resolve().as_uri()


def ref_uri(kind: str, record_id: str) -> str:
    """Reference to a record stored in Mira's database (large payloads travel by reference)."""
    return f"mira://{kind}/{record_id}"
