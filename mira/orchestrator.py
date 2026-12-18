"""Central Orchestrator.

Routes work between the six agents, wraps every handoff in the blueprint's
MessageEnvelope, enforces the human gates (G1-G5) and the daily free-tier
limits. Agents never approve their own work.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from pathlib import Path
from typing import Any

from .agents import (
    agent1_trend_research as a1,
    agent2_topic_intelligence as a2,
    agent3_research_factcheck as a3,
    agent4_scriptwriting as a4,
    agent5_video_production as a5,
    agent6_seo_publishing as a6,
)
from .config import Settings
from .llm import Gemini
from .store import Store, now

log = logging.getLogger(__name__)

PAYLOAD_SCHEMA_VERSION = "mira-lite-0.1"  # lighter payloads; envelope follows blueprint v1.0


def envelope(producer: str, consumer: str, message_type: str, payload: dict[str, Any],
             correlation_id: str, idempotency_key: str) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return {
        "schema_version": "1.0",
        "message_id": str(uuid.uuid4()),
        "idempotency_key": idempotency_key,
        "correlation_id": correlation_id,
        "producer": producer,
        "consumer": consumer,
        "message_type": message_type,
        "created_at": now(),
        "payload_schema_version": PAYLOAD_SCHEMA_VERSION,
        "payload": payload,
        "payload_checksum": hashlib.sha256(body.encode("utf-8")).hexdigest(),
    }


class BudgetedGemini(Gemini):
    """Gemini client that stops at the daily call limit from mira.settings.json."""

    def __init__(self, store: Store, limit: int, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._store, self._limit = store, limit

    def generate_json(self, prompt: str, *, temperature: float = 0.4) -> Any:
        self._store.use_call("gemini", self._limit)
        return super().generate_json(prompt, temperature=temperature)


class Orchestrator:
    def __init__(self, settings: Settings, store: Store | None = None):
        self.settings = settings
        self.store = store or Store(settings.data_dir / "mira.db")
        self._llm: Gemini | None = None

    @property
    def llm(self) -> Gemini:
        if self._llm is None:
            limit = int(self.settings.profile.get("daily_limits", {}).get("gemini", 50))
            self._llm = BudgetedGemini(self.store, limit, self.settings.require_gemini(),
                                       self.settings.gemini_model)
        return self._llm

    def _handoff(self, producer: str, consumer: str, mtype: str, payload: dict[str, Any],
                 correlation_id: str, key: str) -> None:
        self.store.record_message(envelope(producer, consumer, mtype, payload, correlation_id, key))

    # Agent 1 -> Agent 2 -> you (G1)
    def discover(self) -> list[int]:
        items = a1.run(self.settings, self.store)
        if not items:
            log.info("No new items found.")
            return []
        batch_id = str(uuid.uuid4())
        self._handoff("agent1", "agent2", "TrendCandidateBatch",
                      {"batch_id": batch_id, "count": len(items), "urls": [i.url for i in items]},
                      batch_id, f"batch:{batch_id}")
        ids = a2.run(items, self.llm, self.store, self.settings.niche,
                     self.settings.profile["topics_per_day"])
        for tid in ids:
            t = self.store.get_topic(tid)
            self._handoff("agent2", "human", "TopicShortlist", {"topic_id": tid, "title": t["title"]},
                          t["correlation_id"], f"topic:{tid}")
        return ids

    def export_shortlist(self, topic_ids: list[int], folder: Path) -> Path:
        """Write today's shortlist as JSON (for import) and Markdown (easy to read on your phone)."""
        folder.mkdir(parents=True, exist_ok=True)
        topics = [self.store.get_topic(i) for i in topic_ids]
        stamp = now()[:16].replace(":", "")
        data = [{k: t[k] for k in ("title", "angle", "score", "sources", "correlation_id")} for t in topics]
        (folder / f"{stamp}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        lines = [f"# Mira topics {now()[:10]}", ""]
        for n, t in enumerate(topics, 1):
            lines += [f"## {n}. {t['title']} (score {t['score']})", "", t["angle"] or "", ""]
            lines += [f"- {s['source']}: {s['url']}" for s in t["sources"]] + [""]
        md = folder / f"{stamp}.md"
        md.write_text("\n".join(lines), encoding="utf-8")
        return md

    def import_shortlist(self, path: Path) -> list[int]:
        """Load a shortlist made by GitHub Actions into your local database. Safe to run twice."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Could not read shortlist {path}: {exc}") from exc
        ids = []
        for t in data:
            if self.store.has_correlation(t["correlation_id"]):
                continue
            ids.append(self.store.add_topic(t["title"], t.get("angle", ""), float(t.get("score", 0)),
                                            t["sources"], t["correlation_id"]))
        return ids

    # you picked (G1) -> Agent 3
    def research(self, topic_id: int) -> int:
        topic = self.store.get_topic(topic_id)
        dossier_id = a3.run(self.store, self.llm, topic_id)
        self._handoff("agent3", "human", "ResearchDossier", {"dossier_id": dossier_id},
                      topic["correlation_id"], f"dossier:{dossier_id}")
        return dossier_id

    # dossier approved (G2) -> Agent 4
    def write_script(self, dossier_id: int, fmt: str = "reel", seconds: int | None = None) -> int:
        p = self.settings.profile
        seconds = seconds or (p["reel_seconds"] if fmt == "reel" else p["youtube_seconds"])
        script_id = a4.run(self.store, self.llm, dossier_id, niche=p["niche"], fmt=fmt,
                           seconds=seconds, language=p["language"], style=p["script_style"])
        corr = self.store.get_topic(self.store.get_dossier(dossier_id)["topic_id"])["correlation_id"]
        self._handoff("agent4", "human", "ScriptPackage", {"script_id": script_id}, corr, f"script:{script_id}")
        return script_id

    # script approved (G3) + your recording -> Agent 5
    def edit_video(self, script_id: int, recording: Path, captions: bool = True) -> int:
        opt = a5.Options(captions=captions)
        video_id = a5.run(self.store, script_id, recording, self.settings.output_dir,
                          self.settings.language, opt)
        self._handoff("agent5", "human", "MasterVideoPackage", {"video_id": video_id},
                      self._corr_for_script(script_id), f"video:{video_id}")
        return video_id

    # video approved (G4) + your confirm per platform (G5) -> Agent 6
    def package(self, video_id: int, platform: str) -> Path:
        video = self.store.get_video(video_id)
        if video["status"] != "approved":
            raise PermissionError(f"Video {video_id} is not approved (gate G4).")
        pkg = a6.build_package(self.store.get_script(video["script_id"]), platform, self.settings.profile)
        return a6.write_manual_package(Path(video["output_path"]), pkg, self.settings.output_dir, platform)

    def publish(self, video_id: int, platform: str, confirmed: bool) -> str:
        if platform not in self.settings.profile["platforms"]:
            raise PermissionError(f"{platform} is not in your platforms list in mira.settings.json.")
        remote = a6.publish(self.store, video_id, platform, self.settings.profile, confirmed=confirmed)
        video = self.store.get_video(video_id)
        self._handoff("agent6", "platform", "PublishResult", {"video_id": video_id, "platform": platform,
                      "remote_id": remote}, self._corr_for_script(video["script_id"]),
                      f"publish:{video_id}:{platform}")
        return remote

    def _corr_for_script(self, script_id: int) -> str:
        script = self.store.get_script(script_id)
        return self.store.get_topic(self.store.get_dossier(script["dossier_id"])["topic_id"])["correlation_id"]
