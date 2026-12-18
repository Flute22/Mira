"""SQLite state: topics, dossiers, scripts, videos and approvals (local-first, per blueprint)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS seen_items (
    url TEXT PRIMARY KEY,
    first_seen TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS topics (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    title TEXT NOT NULL,
    angle TEXT,
    score REAL,
    sources_json TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'proposed'
        CHECK (status IN ('proposed', 'picked', 'rejected'))
);
CREATE TABLE IF NOT EXISTS dossiers (
    id INTEGER PRIMARY KEY,
    topic_id INTEGER NOT NULL REFERENCES topics(id),
    created_at TEXT NOT NULL,
    body_json TEXT NOT NULL,
    checksum TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'approved', 'rejected'))
);
CREATE TABLE IF NOT EXISTS scripts (
    id INTEGER PRIMARY KEY,
    dossier_id INTEGER NOT NULL REFERENCES dossiers(id),
    created_at TEXT NOT NULL,
    format TEXT NOT NULL CHECK (format IN ('reel', 'youtube')),
    body_json TEXT NOT NULL,
    checksum TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'approved', 'rejected'))
);
CREATE TABLE IF NOT EXISTS videos (
    id INTEGER PRIMARY KEY,
    script_id INTEGER NOT NULL REFERENCES scripts(id),
    created_at TEXT NOT NULL,
    source_path TEXT NOT NULL,
    output_path TEXT NOT NULL,
    checksum TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'approved', 'rejected'))
);
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    gate TEXT NOT NULL CHECK (gate IN ('G1', 'G2', 'G3', 'G4', 'G5')),
    entity TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    checksum TEXT,
    decision TEXT NOT NULL CHECK (decision IN ('approved', 'rejected')),
    scope TEXT,
    comment TEXT
);
CREATE TABLE IF NOT EXISTS messages (
    message_id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    correlation_id TEXT NOT NULL,
    producer TEXT NOT NULL,
    consumer TEXT NOT NULL,
    message_type TEXT NOT NULL,
    created_at TEXT NOT NULL,
    envelope_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS usage (
    day TEXT NOT NULL,
    provider TEXT NOT NULL,
    calls INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, provider)
);
CREATE TABLE IF NOT EXISTS publications (
    id INTEGER PRIMARY KEY,
    video_id INTEGER NOT NULL REFERENCES videos(id),
    platform TEXT NOT NULL CHECK (platform IN ('youtube', 'instagram')),
    created_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('started', 'published', 'failed', 'unknown')),
    remote_id TEXT,
    detail TEXT,
    UNIQUE (video_id, platform)
);
"""

GATES = {"topic": "G1", "dossier": "G2", "script": "G3", "video": "G4"}
TABLES = {"topic": "topics", "dossier": "dossiers", "script": "scripts", "video": "videos"}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def checksum_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def checksum_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Store:
    def __init__(self, path: Path):
        self.path = path
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    # --- Agent 1 ---
    def filter_unseen(self, urls: list[str]) -> set[str]:
        if not urls:
            return set()
        with self.connect() as db:
            marks = ",".join("?" * len(urls))
            seen = {r["url"] for r in db.execute(f"SELECT url FROM seen_items WHERE url IN ({marks})", urls)}
            db.executemany("INSERT OR IGNORE INTO seen_items(url, first_seen) VALUES (?, ?)",
                           [(u, now()) for u in urls])
        return set(urls) - seen

    def has_correlation(self, correlation_id: str) -> bool:
        with self.connect() as db:
            return db.execute("SELECT 1 FROM topics WHERE correlation_id = ?", (correlation_id,)).fetchone() is not None

    # --- generic reads ---
    def _get(self, entity: str, entity_id: int) -> dict[str, Any]:
        with self.connect() as db:
            row = db.execute(f"SELECT * FROM {TABLES[entity]} WHERE id = ?", (entity_id,)).fetchone()
        if row is None:
            raise KeyError(f"No {entity} with id {entity_id}")
        out = dict(row)
        for key in ("sources_json", "body_json"):
            if key in out:
                out[key.removesuffix("_json") if key == "body_json" else "sources"] = json.loads(out.pop(key))
        return out

    def list(self, entity: str, status: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        sql = f"SELECT id FROM {TABLES[entity]}"
        args: list[Any] = []
        if status:
            sql += " WHERE status = ?"
            args.append(status)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self.connect() as db:
            ids = [r["id"] for r in db.execute(sql, args)]
        return [self._get(entity, i) for i in ids]

    def get_topic(self, i: int) -> dict[str, Any]: return self._get("topic", i)
    def get_dossier(self, i: int) -> dict[str, Any]: return self._get("dossier", i)
    def get_script(self, i: int) -> dict[str, Any]: return self._get("script", i)
    def get_video(self, i: int) -> dict[str, Any]: return self._get("video", i)

    # --- writes ---
    def add_topic(self, title: str, angle: str, score: float, sources: list[dict[str, Any]],
                  correlation_id: str) -> int:
        with self.connect() as db:
            cur = db.execute(
                "INSERT INTO topics(created_at, title, angle, score, sources_json, correlation_id) "
                "VALUES (?,?,?,?,?,?)",
                (now(), title, angle, score, json.dumps(sources, ensure_ascii=False), correlation_id))
            return int(cur.lastrowid)

    def _add_body(self, table: str, parent_col: str, parent_id: int, body: dict[str, Any],
                  extra: dict[str, Any] | None = None) -> int:
        text = json.dumps(body, ensure_ascii=False, sort_keys=True)
        cols = {parent_col: parent_id, "created_at": now(), "body_json": text,
                "checksum": checksum_text(text), **(extra or {})}
        with self.connect() as db:
            cur = db.execute(
                f"INSERT INTO {table}({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                list(cols.values()))
            return int(cur.lastrowid)

    def add_dossier(self, topic_id: int, body: dict[str, Any]) -> int:
        return self._add_body("dossiers", "topic_id", topic_id, body)

    def add_script(self, dossier_id: int, fmt: str, body: dict[str, Any]) -> int:
        return self._add_body("scripts", "dossier_id", dossier_id, body, {"format": fmt})

    def add_video(self, script_id: int, source: Path, output: Path) -> int:
        with self.connect() as db:
            cur = db.execute(
                "INSERT INTO videos(script_id, created_at, source_path, output_path, checksum) VALUES (?,?,?,?,?)",
                (script_id, now(), str(source), str(output), checksum_file(output)))
            return int(cur.lastrowid)

    # --- human approval gates (G1-G4); agents never call this ---
    def decide(self, entity: str, entity_id: int, approved: bool, comment: str = "") -> None:
        item = self._get(entity, entity_id)
        if entity == "video" and checksum_file(Path(item["output_path"])) != item["checksum"]:
            raise RuntimeError("Video file changed since it was made. Re-run the video agent.")
        decision = "approved" if approved else "rejected"
        status = ("picked" if approved else "rejected") if entity == "topic" else decision
        with self.connect() as db:
            db.execute(f"UPDATE {TABLES[entity]} SET status = ? WHERE id = ?", (status, entity_id))
            db.execute(
                "INSERT INTO approvals(created_at, gate, entity, entity_id, checksum, decision, comment) "
                "VALUES (?,?,?,?,?,?,?)",
                (now(), GATES[entity], entity, entity_id, item.get("checksum"), decision, comment))

    # --- orchestrator: message log and usage budget ---
    def record_message(self, env: dict[str, Any]) -> bool:
        """Store a handoff envelope. Returns False if this idempotency key was already handled."""
        with self.connect() as db:
            try:
                db.execute(
                    "INSERT INTO messages(message_id, idempotency_key, correlation_id, producer, consumer, "
                    "message_type, created_at, envelope_json) VALUES (?,?,?,?,?,?,?,?)",
                    (env["message_id"], env["idempotency_key"], env["correlation_id"], env["producer"],
                     env["consumer"], env["message_type"], env["created_at"],
                     json.dumps(env, ensure_ascii=False)))
            except sqlite3.IntegrityError:
                return False
        return True

    def use_call(self, provider: str, daily_limit: int) -> int:
        """Count one external call against today's limit. Raises if the limit is reached."""
        day = now()[:10]
        with self.connect() as db:
            row = db.execute("SELECT calls FROM usage WHERE day = ? AND provider = ?", (day, provider)).fetchone()
            used = row["calls"] if row else 0
            if used >= daily_limit:
                raise RuntimeError(f"Daily limit for {provider} reached ({daily_limit}). Mira stops here to stay free.")
            db.execute(
                "INSERT INTO usage(day, provider, calls) VALUES (?,?,1) "
                "ON CONFLICT(day, provider) DO UPDATE SET calls = calls + 1", (day, provider))
            return used + 1

    # --- G5 and publishing ---
    def record_g5(self, video_id: int, platform: str) -> None:
        video = self.get_video(video_id)
        with self.connect() as db:
            db.execute(
                "INSERT INTO approvals(created_at, gate, entity, entity_id, checksum, decision, scope) "
                "VALUES (?,?,?,?,?,?,?)",
                (now(), "G5", "video", video_id, video["checksum"], "approved", platform))

    def start_publication(self, video_id: int, platform: str) -> None:
        """Claim the publish slot. Fails if this video was already sent to this platform."""
        with self.connect() as db:
            try:
                db.execute(
                    "INSERT INTO publications(video_id, platform, created_at, status) VALUES (?,?,?,?)",
                    (video_id, platform, now(), "started"))
            except sqlite3.IntegrityError as exc:
                raise RuntimeError(
                    f"Video {video_id} was already sent to {platform}. Check the platform before retrying."
                ) from exc

    def finish_publication(self, video_id: int, platform: str, status: str,
                           remote_id: str | None = None, detail: str = "") -> None:
        with self.connect() as db:
            db.execute(
                "UPDATE publications SET status = ?, remote_id = ?, detail = ? WHERE video_id = ? AND platform = ?",
                (status, remote_id, detail[:500], video_id, platform))
