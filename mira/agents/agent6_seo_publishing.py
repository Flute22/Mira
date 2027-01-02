"""Agent 6: SEO and Publishing (blueprint doc 17).

From the approved master version only: a package per platform and account
(title, description, caption, hashtags, thumbnail, schedule, visibility),
checked against the versioned platform capabilities. You approve each package
(gate G5); that approval is bound to the exact package checksum, account,
visibility and schedule, so any change needs a new approval. Publishing uses
only official APIs, never retries an unclear upload blindly (it checks the
platform first), and always offers a manual upload folder. Analytics snapshots
keep metric definitions and feed your learning review (gate G6); they never
change scoring on their own.

Secrets only from environment variables / GitHub Secrets:
  Instagram: IG_USER_ID (your main account only), IG_ACCESS_TOKEN (Facebook Login for Business), optional
  IG_GRAPH_VERSION. IG_USER_ID_2 is the Soulnity account and is never used here.
  YouTube:   YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, YOUTUBE_REFRESH_TOKEN
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
from importlib import resources
from pathlib import Path
from typing import Any, Callable

from .. import contracts
from ..db import Database, insert, transition
from ..http import USER_AGENT, HttpError, _retry_after
from ..retry import ClassifiedError, FailureClass, classify
from ..util import checksum, checksum_file, new_id, now, parse_time, ref_uri, utc_now
from .agent4_scriptwriting import CLICKBAIT

log = logging.getLogger(__name__)
ACTOR = "agent6"
METRICS_VERSION = "mira-metrics-1.0"


class PublishError(ClassifiedError):
    pass


class PackageInvalid(ClassifiedError):
    def __init__(self, problems: list[str]):
        super().__init__(FailureClass.VALIDATION, "Package failed platform checks: " + "; ".join(problems))
        self.problems = problems


# ------------------------------------------------------------------ capability registry

def capabilities() -> dict[str, Any]:
    return json.loads(resources.files("mira.capabilities").joinpath("platforms.json").read_text(encoding="utf-8"))


def load_capabilities(db: Database) -> str:
    cfg = capabilities()
    with db.tx() as con:
        for platform, caps in cfg["platforms"].items():
            con.execute("INSERT OR IGNORE INTO a6_platform_capabilities VALUES (?,?,?,?)",
                        (platform, cfg["version"], json.dumps(caps), now()))
    return cfg["version"]


def register_account(db: Database, platform: str, label: str) -> str:
    """A named destination (no secrets stored). E.g. INSTAGRAM 'personal AI account'."""
    ref = f"{platform.lower()}:{re.sub(r'[^a-z0-9]+', '-', label.lower()).strip('-')}"
    with db.tx() as con:
        con.execute("INSERT OR IGNORE INTO a6_platform_accounts VALUES (?,?,?,?)", (ref, platform, label, now()))
    return ref


# ------------------------------------------------------------------ packaging and validation

def _approved_master(db: Database, master_version_id: str) -> dict[str, Any]:
    m = db.get("a5_render_outputs", "master_version_id", master_version_id)
    if m["state"] != "APPROVED":
        raise PermissionError("The master video is not approved yet (gate G4).")
    asset = db.get("a5_assets", "asset_id", m["asset_id"])
    path = Path(asset["path"])
    if not path.is_file() or checksum_file(path) != m["checksum"]:
        raise ValueError("The approved master file is missing or changed; make a new master version.")
    return {**m, "path": path, "asset": asset}


def _script_body(db: Database, master: dict[str, Any]) -> dict[str, Any]:
    project = db.get("a5_edit_projects", "project_id", master["project_id"])
    return json.loads(db.get("a4_script_versions", "version_id", project["script_version_id"])["content_json"])


def metadata_for(platform: str, body: dict[str, Any], default_hashtags: list[str],
                 made: dict[str, Any] | None = None) -> dict[str, Any]:
    """Accurate metadata from the approved script: main subject early, no stuffing, sources credited.
    `made`: the video's QA report; a faceless video says its voice is AI and credits the stock sites."""
    tags = list(dict.fromkeys(re.sub(r"[^\w]", "", t) for t in body["hashtags"] + default_hashtags if t))
    tags = [t for t in tags if t]
    sources = sorted({f"{f['publisher']}: {f['url']}" for f in body.get("citation_footnotes", [])})
    disclosure = ("\nSome visuals are illustrations or AI-generated." if body.get("synthetic_visuals") else "")
    if made and made.get("ai_voice"):
        disclosure += "\nThe voice in this video is AI-generated."
    if made and made.get("stock_credits"):
        disclosure += "\nVideo clips and pictures: " + ", ".join(made["stock_credits"]) + "."
    if platform == "INSTAGRAM":
        caption = body["caption"].strip() + disclosure
        if sources:
            caption += "\n\nSources: " + "; ".join(s.split(": ")[0] for s in sources[:4])
        caption += "\n\n" + " ".join(f"#{t}" for t in tags[:8])
        return {"title": None, "description": None, "caption": caption.strip(), "hashtags": tags[:8],
                "alt_text": body["titles"][0] if body.get("titles") else None}
    description = body["youtube_description"].strip() + disclosure
    if sources:
        description += "\n\nSources:\n" + "\n".join(sources)
    description += "\n\n" + " ".join(f"#{t}" for t in tags[:3])
    return {"title": (body["youtube_title"] or (body.get("titles") or [""])[0]).strip(),
            "description": description.strip(), "caption": None, "hashtags": tags[:15], "alt_text": None}


def validate_package(platform: str, caps: dict[str, Any], master: dict[str, Any], content: dict[str, Any]) -> \
        tuple[list[str], list[str]]:
    problems, warnings = [], []
    if not caps.get("enabled"):
        problems.append(f"{platform} is turned off in the platform settings")
    if master["aspect_ratio"] not in caps.get("aspect_ratios", []):
        problems.append(f"{platform} takes {', '.join(caps.get('aspect_ratios', []))} video; this master is "
                        f"{master['aspect_ratio']}")
    dur = master["duration_seconds"]
    if not caps.get("min_seconds", 0) <= dur <= caps.get("max_seconds", 10 ** 9):
        problems.append(f"length {dur:.0f}s is outside {platform}'s {caps['min_seconds']}-{caps['max_seconds']}s")
    size_mb = master["path"].stat().st_size / 1024 ** 2
    if size_mb > caps.get("max_file_mb", 10 ** 9):
        problems.append(f"file is {size_mb:.0f} MB; {platform} allows {caps['max_file_mb']} MB")
    md = content["metadata"]
    for field, limit in (("title", "title_max"), ("description", "description_max"), ("caption", "caption_max")):
        if md.get(field) and caps.get(limit) and len(md[field]) > caps[limit]:
            problems.append(f"{field} is {len(md[field])} characters; {platform} allows {caps[limit]}")
        for ch in caps.get("forbidden_chars", []):
            if md.get(field) and ch in md[field]:
                problems.append(f"{field} contains '{ch}', which {platform} does not allow")
    if caps.get("hashtags_max") is not None and len(md["hashtags"]) > caps["hashtags_max"]:
        problems.append(f"{len(md['hashtags'])} hashtags; {platform} allows {caps['hashtags_max']}")
    if caps.get("tags_total_max") and sum(len(t) for t in md["hashtags"]) > caps["tags_total_max"]:
        problems.append("tags are too long in total")
    if caps.get("mentions_max") is not None and md.get("caption") and \
            len(re.findall(r"@\w+", md["caption"])) > caps["mentions_max"]:
        problems.append("too many @ mentions")
    for field in ("title", "caption", "description"):
        if md.get(field) and CLICKBAIT.search(md[field]):
            problems.append(f"misleading clickbait wording in the {field}")
    sched = content["schedule"]
    if sched["visibility"] not in caps.get("visibility", []):
        problems.append(f"{platform} visibility {sched['visibility']} is not supported here")
    if sched["scheduled_at"]:
        if parse_time(sched["scheduled_at"]) <= utc_now():
            problems.append("the scheduled time is in the past")
        need = caps.get("schedule_requires")
        if need and sched["visibility"] != need:
            problems.append(f"{platform.title()} scheduling needs {need} visibility; it goes public at the set time")
        if not caps.get("native_scheduling"):
            warnings.append(f"{platform.title()} has no scheduling in its API; Mira posts it at the set time, so "
                            "run `mira publish-due` on your computer then (the video file is on your computer)")
    if platform == "YOUTUBE" and master["aspect_ratio"] == "9:16" and dur > 180:
        warnings.append("vertical videos over 3 minutes are not treated as Shorts")
    return problems, warnings


def build_package(db: Database, master_version_id: str, platform: str, account_ref: str, *, workflow_id: str,
                  correlation_id: str, visibility: str = "PUBLIC", scheduled_at: str | None = None,
                  timezone: str = "Asia/Kolkata", default_hashtags: list[str] | None = None,
                  overrides: dict[str, Any] | None = None) -> str:
    """Make a new package version for one platform and account. Returns package_version_id (READY_FOR_REVIEW)."""
    platform = platform.upper()
    caps = capabilities()["platforms"].get(platform)
    if caps is None:
        raise ValueError(f"Unknown platform {platform}")
    master = _approved_master(db, master_version_id)
    account = db.get("a6_platform_accounts", "account_ref", account_ref)
    if account["platform"] != platform:
        raise ValueError("That account belongs to another platform.")
    body = _script_body(db, master)
    report = db.one("SELECT report_json FROM a5_qa_reports WHERE master_version_id = ?", (master_version_id,))
    md = metadata_for(platform, body, default_hashtags or [], json.loads(report["report_json"]) if report else None)
    md.update({k: v for k, v in (overrides or {}).items() if k in md})
    thumbs = db.all("SELECT asset_id FROM a5_assets WHERE parent_asset_id = ? AND kind = 'THUMBNAIL' ORDER BY "
                    "created_at", (master["asset_id"],))
    content = {"platform": platform, "account_ref": account_ref, "master_version_id": master_version_id,
               "master_checksum": master["checksum"], "language": body["language"], "metadata": md,
               "thumbnail_asset_id": thumbs[1]["asset_id"] if caps.get("thumbnail") and len(thumbs) > 1 else
               (thumbs[0]["asset_id"] if caps.get("thumbnail") and thumbs else None),
               "schedule": {"scheduled_at": scheduled_at, "timezone": timezone, "visibility": visibility.upper()},
               "capabilities_version": capabilities()["version"]}
    problems, warnings = validate_package(platform, caps, master, content)
    with db.tx() as con:
        pkg = con.execute("SELECT package_id FROM a6_publishing_packages WHERE master_version_id = ? AND platform = ? "
                          "AND account_ref = ?", (master_version_id, platform, account_ref)).fetchone()
        package_id = pkg["package_id"] if pkg else new_id()
        if not pkg:
            insert(con, "a6_publishing_packages", {"package_id": package_id, "workflow_id": workflow_id,
                                                   "master_version_id": master_version_id, "platform": platform,
                                                   "account_ref": account_ref, "created_at": now()})
        for old in con.execute("SELECT package_version_id FROM a6_package_versions WHERE package_id = ? AND state IN "
                               "('DRAFT','READY_FOR_REVIEW')", (package_id,)).fetchall():
            transition(con, "a6_package_versions", old[0], "SUPERSEDED", actor_type="agent", actor_id=ACTOR,
                       correlation_id=correlation_id, reason="newer package version")
        n = con.execute("SELECT COALESCE(MAX(version_no), 0) FROM a6_package_versions WHERE package_id = ?",
                        (package_id,)).fetchone()[0]
        pvid = new_id()
        insert(con, "a6_package_versions", {
            "package_version_id": pvid, "package_id": package_id, "version_no": n + 1, "state": "DRAFT",
            "content_json": json.dumps(content, ensure_ascii=False), "checksum": checksum(content),
            "validation_json": json.dumps({"problems": problems, "warnings": warnings, "checked_at": now()}),
            "created_at": now()})
        transition(con, "a6_package_versions", pvid, "VALIDATING", actor_type="agent", actor_id=ACTOR,
                   correlation_id=correlation_id)
        transition(con, "a6_package_versions", pvid, "DRAFT" if problems else "READY_FOR_REVIEW", actor_type="agent",
                   actor_id=ACTOR, correlation_id=correlation_id,
                   reason="; ".join(problems)[:400] if problems else "platform checks passed")
    if problems:
        raise PackageInvalid(problems)
    return pvid


def approval_scope(content: dict[str, Any]) -> dict[str, Any]:
    """What a G5 approval binds to (doc 17 §8)."""
    return {"platform": content["platform"], "account_ref": content["account_ref"],
            "master_version_id": content["master_version_id"], "visibility": content["schedule"]["visibility"],
            "scheduled_at": content["schedule"]["scheduled_at"]}


def payload(db: Database, package_version_id: str) -> dict[str, Any]:
    v = db.get("a6_package_versions", "package_version_id", package_version_id)
    content = json.loads(v["content_json"])
    pkg = {
        "package_id": v["package_id"], "package_version_id": package_version_id, "platform": content["platform"],
        "connected_account_ref": content["account_ref"], "master_version_id": content["master_version_id"],
        "platform_asset_reference": ref_uri("master", content["master_version_id"]),
        "metadata": content["metadata"],
        "thumbnail_reference": ref_uri("asset", content["thumbnail_asset_id"]) if content["thumbnail_asset_id"]
        else None,
        "schedule": content["schedule"],
        "platform_validation_report": ref_uri("package_validation", package_version_id),
        "package_checksum": v["checksum"],
    }
    contracts.validate("PlatformPublishingPackage", pkg)
    return pkg


# ------------------------------------------------------------------ publishing operations

def _check_approval(db: Database, approval_id: str, package_version_id: str) -> tuple[dict, dict]:
    a = db.get("orchestrator_approvals", "approval_id", approval_id)
    v = db.get("a6_package_versions", "package_version_id", package_version_id)
    content = json.loads(v["content_json"])
    if a["gate"] != "G5" or a["state"] != "APPROVED":
        raise PermissionError("This package has no valid publishing approval (gate G5); it may have been revoked.")
    if a["expires_at"] and parse_time(a["expires_at"]) <= utc_now():
        raise PermissionError("The publishing approval has expired; approve the package again.")
    if a["version_id"] != package_version_id or a["checksum"] != v["checksum"] or \
            checksum(content) != v["checksum"] or json.loads(a["scope_json"]) != approval_scope(content):
        raise PermissionError("The approval was for a different package, account, visibility or schedule.")
    return a, content


def prepare(db: Database, package_version_id: str, approval_id: str, *, kind: str = "API",
            correlation_id: str | None = None) -> str:
    """Create the stable publish operation (the idempotency key for this post). Duplicate requests reuse it."""
    _check_approval(db, approval_id, package_version_id)
    with db.tx() as con:
        live = con.execute("SELECT operation_id FROM a6_publish_operations WHERE package_version_id = ? AND state IN "
                           "('APPROVED','SUBMITTING','PROCESSING','UNKNOWN','SCHEDULED','PUBLISHED')",
                           (package_version_id,)).fetchone()
        if live:
            return live[0]                     # duplicate publish request: same operation, nothing new
        op = new_id()
        insert(con, "a6_publish_operations", {"operation_id": op, "package_version_id": package_version_id,
                                              "approval_id": approval_id, "kind": kind, "state": "PREPARED",
                                              "created_at": now(), "updated_at": now()})
        transition(con, "a6_publish_operations", op, "APPROVED", actor_type="agent", actor_id=ACTOR,
                   correlation_id=correlation_id, reason="G5 approval checked")
    return op


def _op(db: Database, operation_id: str) -> tuple[dict, dict, dict]:
    op = db.get("a6_publish_operations", "operation_id", operation_id)
    v = db.get("a6_package_versions", "package_version_id", op["package_version_id"])
    content = json.loads(v["content_json"])
    return op, v, content


def _set(db: Database, operation_id: str, to: str, reason: str = "", **extra: Any) -> None:
    with db.tx() as con:
        transition(con, "a6_publish_operations", operation_id, to, actor_type="agent", actor_id=ACTOR, reason=reason,
                   extra=extra or None)


def _record_post(db: Database, operation_id: str, platform: str, remote_id: str, url: str | None) -> str:
    post_id = new_id()
    with db.tx() as con:
        insert(con, "a6_platform_posts", {"post_id": post_id, "operation_id": operation_id, "platform": platform,
                                          "remote_id": remote_id, "url": url, "published_at": now()})
    return post_id


def due(content: dict[str, Any]) -> bool:
    at = content["schedule"]["scheduled_at"]
    caps = capabilities()["platforms"][content["platform"]]
    return not at or caps.get("native_scheduling") or parse_time(at) <= utc_now()


def execute(db: Database, operation_id: str, *, env: dict[str, str] | None = None,
            uploaders: dict[str, Callable] | None = None) -> str:
    """Publish one approved operation. Returns its final state."""
    env = dict(os.environ) if env is None else env
    uploaders = uploaders or UPLOADERS
    op, v, content = _op(db, operation_id)
    if op["state"] in ("PUBLISHED", "SCHEDULED"):
        return op["state"]                          # already done: never publish twice
    if op["state"] == "UNKNOWN":
        raise PublishError(FailureClass.AMBIGUOUS_SIDE_EFFECT,
                           "The last upload's outcome is unknown; run reconcile before trying again.")
    if op["kind"] != "API":
        raise ValueError("This is a manual upload; confirm it with the post link instead.")
    try:
        _check_approval(db, op["approval_id"], op["package_version_id"])   # revoked before execution?
    except PermissionError as exc:
        _set(db, operation_id, "CANCELLED", str(exc))
        raise
    if not due(content):
        return "APPROVED"                            # waits for its time; the scheduled run picks it up
    platform = content["platform"]
    caps = capabilities()["platforms"][platform]
    if not caps.get("enabled") or not caps.get("api_publish") or platform not in uploaders:
        raise PublishError(FailureClass.POLICY, f"{platform} publishing is off; use the manual upload package.")
    master = _approved_master(db, content["master_version_id"])
    _set(db, operation_id, "SUBMITTING")
    attempt_id = new_id()
    with db.tx() as con:
        n = con.execute("SELECT COALESCE(MAX(attempt_no),0) FROM a6_publish_attempts WHERE operation_id = ?",
                        (operation_id,)).fetchone()[0]
        insert(con, "a6_publish_attempts", {"attempt_id": attempt_id, "operation_id": operation_id,
                                            "attempt_no": n + 1, "state": "RUNNING", "started_at": now()})
    progress: dict[str, Any] = {"stage": "START"}

    def note(stage: str, ref: str | None = None) -> None:          # store platform IDs as soon as they exist
        progress["stage"] = stage
        if ref:
            with db.tx() as con:
                con.execute("UPDATE a6_publish_operations SET upload_ref = ?, updated_at = ? WHERE operation_id = ?",
                            (ref, now(), operation_id))

    def finish(state: str, failure: str | None = None, error: str | None = None) -> None:
        with db.tx() as con:
            con.execute("UPDATE a6_publish_attempts SET state = ?, failure_class = ?, error = ?, finished_at = ? "
                        "WHERE attempt_id = ?", (state, failure, error, now(), attempt_id))

    thumb = None
    if content.get("thumbnail_asset_id"):
        thumb = Path(db.get("a5_assets", "asset_id", content["thumbnail_asset_id"])["path"])
    try:
        remote_id, url, scheduled = uploaders[platform](master["path"], content, env, note, thumb)
    except Exception as exc:  # noqa: BLE001 - every failure is classified and recorded
        failure = classify(exc)
        sent = progress["stage"] not in ("START", "AUTH")
        if sent and failure not in (FailureClass.PERMISSION, FailureClass.VALIDATION, FailureClass.POLICY):
            finish("UNKNOWN", FailureClass.AMBIGUOUS_SIDE_EFFECT.value, str(exc)[:500])
            _set(db, operation_id, "UNKNOWN", f"outcome unclear after {progress['stage']}: {type(exc).__name__}")
            raise PublishError(FailureClass.AMBIGUOUS_SIDE_EFFECT,
                               f"Upload outcome unknown ({type(exc).__name__}). Mira will check {platform} "
                               "before any retry: run reconcile.") from exc
        finish("FAILED", failure.value, str(exc)[:500])
        _set(db, operation_id, "FAILED", f"{failure.value}: {str(exc)[:300]}")
        raise
    finish("SUCCEEDED")
    _set(db, operation_id, "SCHEDULED" if scheduled else "PUBLISHED", remote_id=remote_id, remote_url=url)
    if not scheduled:
        _record_post(db, operation_id, platform, remote_id, url)
    return "SCHEDULED" if scheduled else "PUBLISHED"


def reconcile(db: Database, operation_id: str, *, env: dict[str, str] | None = None,
              checkers: dict[str, Callable] | None = None) -> str:
    """Check the platform for an UNKNOWN outcome. Never re-uploads."""
    env = dict(os.environ) if env is None else env
    checkers = checkers or CHECKERS
    op, _, content = _op(db, operation_id)
    if op["state"] != "UNKNOWN":
        return op["state"]
    found = checkers[content["platform"]](op, content, env)
    if found is None:
        return "UNKNOWN"                           # still unclear: try again later, do not upload again
    if found.get("published"):
        _set(db, operation_id, "PUBLISHED", "found on the platform", remote_id=found["remote_id"],
             remote_url=found.get("url"))
        _record_post(db, operation_id, content["platform"], found["remote_id"], found.get("url"))
        return "PUBLISHED"
    _set(db, operation_id, "FAILED", "platform confirms it was not posted; safe to approve a new attempt")
    return "FAILED"


def manual_package(db: Database, package_version_id: str, approval_id: str, out_dir: Path) -> tuple[str, Path]:
    """Manual upload fallback: exact approved file, metadata and a checklist. Returns (operation, folder)."""
    _, content = _check_approval(db, approval_id, package_version_id)
    master = _approved_master(db, content["master_version_id"])
    op = prepare(db, package_version_id, approval_id, kind="MANUAL")
    folder = Path(out_dir) / f"manual_{content['platform'].lower()}_{package_version_id[:8]}"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / master["path"].name
    shutil.copy2(master["path"], target)
    if checksum_file(target) != master["checksum"]:
        raise ValueError("The copied file does not match the approved master.")
    md = content["metadata"]
    (folder / "post.json").write_text(json.dumps(content, indent=2, ensure_ascii=False), encoding="utf-8")
    steps = [f"# Manual upload to {content['platform'].title()} ({content['account_ref']})", "",
             f"- [ ] Upload exactly this file: {target.name} (sha256 {master['checksum'][:16]}...)"]
    if md.get("title"):
        steps.append(f"- [ ] Title: {md['title']}")
    steps.append("- [ ] Paste the text below as the " + ("description" if md.get("description") else "caption"))
    steps += [f"- [ ] Visibility: {content['schedule']['visibility']}",
              f"- [ ] Time: {content['schedule']['scheduled_at'] or 'now'} ({content['schedule']['timezone']})",
              "- [ ] Do not change the video or the text: that needs a new approval",
              f"- [ ] After posting, run: mira manual-done {op[:8]} <post link>", "", "---", "",
              md.get("description") or md.get("caption") or ""]
    (folder / "CHECKLIST.md").write_text("\n".join(steps), encoding="utf-8")
    return op, folder


def confirm_manual(db: Database, operation_id: str, url: str) -> str:
    if not url.startswith("https://"):
        raise ValueError("Give the https:// link of the post.")
    op, _, content = _op(db, operation_id)
    if op["kind"] != "MANUAL":
        raise ValueError("Not a manual upload operation.")
    remote_id = url.rstrip("/").rsplit("/", 1)[-1]
    _set(db, operation_id, "SUBMITTING", "you uploaded it by hand")
    _set(db, operation_id, "PUBLISHED", "you confirmed the post link", remote_id=remote_id, remote_url=url,
         evidence=url)
    return _record_post(db, operation_id, content["platform"], remote_id, url)


# ------------------------------------------------------------------ HTTP for uploads (no blind retries)

def _env(env: dict[str, str], name: str) -> str:
    value = (env.get(name) or "").strip()
    if not value:
        raise PublishError(FailureClass.PERMISSION, f"{name} is not set. Add it to .env or GitHub Secrets.")
    return value


def _call(url: str, *, method: str = "GET", headers: dict[str, str] | None = None, data: Any = None,
          timeout: float = 60) -> tuple[int, dict[str, str], bytes]:
    if not url.startswith("https://"):
        raise PublishError(FailureClass.POLICY, "Only https:// addresses are allowed.")
    req = urllib.request.Request(url, data=data, method=method, headers={"User-Agent": USER_AGENT, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read(5_000_000)
    except urllib.error.HTTPError as exc:
        if exc.code == 308:                       # YouTube resumable "incomplete" status
            return 308, dict(exc.headers), b""
        body = exc.read(2000).decode("utf-8", "replace")
        raise HttpError(exc.code, body[:300], _retry_after(exc.headers.get("Retry-After")), body) from exc
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        raise HttpError(None, f"network error: {getattr(exc, 'reason', exc)}") from exc


def _json(resp: tuple[int, dict[str, str], bytes]) -> dict[str, Any]:
    try:
        return json.loads(resp[2] or b"{}")
    except json.JSONDecodeError as exc:
        raise PublishError(FailureClass.PERMANENT, "The platform sent a reply Mira could not read.") from exc


# ---------- Instagram Reels (official Graph API, resumable upload)

def _ig(env: dict[str, str]) -> tuple[str, str, str]:
    version = env.get("IG_GRAPH_VERSION", "v26.0")
    if not re.fullmatch(r"v\d+\.\d+", version):
        raise PublishError(FailureClass.VALIDATION, "IG_GRAPH_VERSION must look like v26.0")
    main = _env(env, "IG_USER_ID")              # your main account only; IG_USER_ID_2 is Soulnity's
    if main == (env.get("IG_USER_ID_2") or "").strip():
        raise PublishError(FailureClass.VALIDATION, "IG_USER_ID is the same as IG_USER_ID_2, the Soulnity "
                           "account. Put your main account's ID in IG_USER_ID.")
    return main, _env(env, "IG_ACCESS_TOKEN"), version


def upload_instagram(video: Path, content: dict[str, Any], env: dict[str, str], note: Callable,
                     thumb: Path | None = None, sleep: Callable[[float], None] = time.sleep) -> tuple[str, str, bool]:
    ig_id, token, version = _ig(env)
    base = f"https://graph.facebook.com/{version}"
    auth = {"Authorization": f"Bearer {token}"}
    note("AUTH")
    form = urllib.parse.urlencode({"media_type": "REELS", "upload_type": "resumable",
                                   "caption": content["metadata"]["caption"] or ""}).encode()
    container = _json(_call(f"{base}/{ig_id}/media", method="POST", headers=auth, data=form)).get("id")
    if not container:
        raise PublishError(FailureClass.PERMANENT, "Instagram did not create an upload container.")
    note("CONTAINER", f"ig_container:{container}")
    with open(video, "rb") as f:
        up = _json(_call(f"https://rupload.facebook.com/ig-api-upload/{version}/{container}", method="POST",
                         headers={"Authorization": f"OAuth {token}", "offset": "0",
                                  "file_size": str(video.stat().st_size),
                                  # without it Python sends the file in chunks, and Instagram closes the line
                                  "Content-Length": str(video.stat().st_size)}, data=f, timeout=900))
    if not up.get("success"):
        raise PublishError(FailureClass.AMBIGUOUS_SIDE_EFFECT, "Instagram did not confirm the upload.")
    note("PROCESSING")
    for _ in range(10):                    # Meta suggests checking about once a minute, for up to 5 minutes
        status = _json(_call(f"{base}/{container}?fields=status_code", headers=auth)).get("status_code")
        if status == "FINISHED":
            break
        if status in ("ERROR", "EXPIRED"):
            raise PublishError(FailureClass.VALIDATION, f"Instagram could not process the reel ({status}).")
        sleep(30)
    else:
        raise PublishError(FailureClass.AMBIGUOUS_SIDE_EFFECT, "Instagram is still processing the reel.")
    note("PUBLISHING")
    media_id = _json(_call(f"{base}/{ig_id}/media_publish", method="POST", headers=auth,
                           data=urllib.parse.urlencode({"creation_id": container}).encode())).get("id")
    if not media_id:
        raise PublishError(FailureClass.AMBIGUOUS_SIDE_EFFECT, "Instagram did not return the post ID.")
    link = _json(_call(f"{base}/{media_id}?fields=permalink", headers=auth)).get("permalink")
    return media_id, link, False


def check_instagram(op: dict[str, Any], content: dict[str, Any], env: dict[str, str]) -> dict[str, Any] | None:
    ig_id, token, version = _ig(env)
    base = f"https://graph.facebook.com/{version}"
    auth = {"Authorization": f"Bearer {token}"}
    ref = op.get("upload_ref") or ""
    if not ref.startswith("ig_container:"):
        return {"published": False}                    # nothing reached Instagram
    container = ref.split(":", 1)[1]
    try:
        status = _json(_call(f"{base}/{container}?fields=status_code", headers=auth)).get("status_code")
    except HttpError as exc:
        if exc.failure is FailureClass.TRANSIENT:
            return None
        raise
    if status != "PUBLISHED":
        return None if status == "IN_PROGRESS" else {"published": False}
    caption = (content["metadata"]["caption"] or "")[:80]
    media = _json(_call(f"{base}/{ig_id}/media?fields=id,caption,permalink&limit=10", headers=auth)).get("data", [])
    for m in media:
        if (m.get("caption") or "")[:80] == caption:
            return {"published": True, "remote_id": m["id"], "url": m.get("permalink")}
    return None


# ---------- YouTube (official Data API v3, resumable upload)

def _youtube_token(env: dict[str, str]) -> str:
    data = urllib.parse.urlencode({"client_id": _env(env, "YOUTUBE_CLIENT_ID"),
                                   "client_secret": _env(env, "YOUTUBE_CLIENT_SECRET"),
                                   "refresh_token": _env(env, "YOUTUBE_REFRESH_TOKEN"),
                                   "grant_type": "refresh_token"}).encode()
    try:
        token = _json(_call("https://oauth2.googleapis.com/token", method="POST", data=data,
                            headers={"Content-Type": "application/x-www-form-urlencoded"})).get("access_token")
    except HttpError as exc:
        if exc.status in (400, 401):                 # expired or revoked refresh token
            raise PublishError(FailureClass.PERMISSION, "YouTube sign-in has expired or was revoked; "
                                                        "make a new YOUTUBE_REFRESH_TOKEN.") from exc
        raise
    if not token:
        raise PublishError(FailureClass.PERMISSION, "Could not get a YouTube access token.")
    return token


def upload_youtube(video: Path, content: dict[str, Any], env: dict[str, str], note: Callable,
                   thumb: Path | None = None) -> tuple[str, str, bool]:
    note("AUTH")
    token = _youtube_token(env)
    md, sched = content["metadata"], content["schedule"]
    status: dict[str, Any] = {"privacyStatus": sched["visibility"].lower(), "selfDeclaredMadeForKids": False}
    scheduled = bool(sched["scheduled_at"])
    if scheduled:
        status.update({"privacyStatus": "private", "publishAt": sched["scheduled_at"]})
    meta = {"snippet": {"title": md["title"], "description": md["description"], "tags": md["hashtags"],
                        "categoryId": "28", "defaultLanguage": content["language"].lower()}, "status": status}
    size = video.stat().st_size
    start = _call("https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
                  method="POST", data=json.dumps(meta).encode(),
                  headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8",
                           "X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)})
    session = start[1].get("Location") or start[1].get("location")
    if not session:
        raise PublishError(FailureClass.PERMANENT, "YouTube did not start the upload.")
    note("SESSION", f"yt_session:{session}")
    with open(video, "rb") as f:
        done = _json(_call(session, method="PUT", data=f, timeout=1800,
                           headers={"Authorization": f"Bearer {token}", "Content-Type": "video/mp4",
                                    "Content-Length": str(size)}))
    video_id = done.get("id")
    if not video_id:
        raise PublishError(FailureClass.AMBIGUOUS_SIDE_EFFECT, "YouTube did not return the video ID.")
    note("UPLOADED")
    if thumb and thumb.is_file():
        try:
            with open(thumb, "rb") as f:
                _call(f"https://www.googleapis.com/upload/youtube/v3/thumbnails/set?videoId={video_id}",
                      method="POST", data=f, headers={"Authorization": f"Bearer {token}",
                                                      "Content-Type": "image/jpeg"})
        except HttpError as exc:                      # custom thumbnails need a verified channel
            log.warning("Thumbnail not set: %s", exc)
    return video_id, f"https://www.youtube.com/watch?v={video_id}", scheduled


def check_youtube(op: dict[str, Any], content: dict[str, Any], env: dict[str, str]) -> dict[str, Any] | None:
    ref = op.get("upload_ref") or ""
    if not ref.startswith("yt_session:"):
        return {"published": False}
    session = ref.split(":", 1)[1]
    token = _youtube_token(env)
    try:   # ask the resumable session how far the upload got (no data is sent)
        status, _, body = _call(session, method="PUT", data=b"",
                                headers={"Authorization": f"Bearer {token}", "Content-Range": "bytes */*",
                                         "Content-Length": "0"})
    except HttpError as exc:
        if exc.status == 404:                          # session expired without a finished upload
            return {"published": False}
        return None
    if status in (200, 201):
        vid = json.loads(body or b"{}").get("id")
        if vid:
            return {"published": True, "remote_id": vid, "url": f"https://www.youtube.com/watch?v={vid}"}
    return {"published": False} if status == 308 else None


UPLOADERS: dict[str, Callable] = {"INSTAGRAM": upload_instagram, "YOUTUBE": upload_youtube}
CHECKERS: dict[str, Callable] = {"INSTAGRAM": check_instagram, "YOUTUBE": check_youtube}


# ------------------------------------------------------------------ analytics and learning (G6)

DEFINITIONS = {
    "views": ("count", "Times the video was played, as the platform counts it"),
    "reach": ("accounts", "Unique accounts that saw the post (Instagram)"),
    "likes": ("count", "Likes"), "comments": ("count", "Comments"), "shares": ("count", "Shares"),
    "saves": ("count", "Saves (Instagram)"),
}


def fetch_instagram_metrics(remote_id: str, env: dict[str, str]) -> tuple[dict[str, float], list[str]]:
    _, token, version = _ig(env)
    base, auth = f"https://graph.facebook.com/{version}", {"Authorization": f"Bearer {token}"}
    out, limits = {}, []
    m = _json(_call(f"{base}/{remote_id}?fields=like_count,comments_count", headers=auth))
    out.update({"likes": m.get("like_count"), "comments": m.get("comments_count")})
    try:
        data = _json(_call(f"{base}/{remote_id}/insights?metric=reach,saved,shares,views", headers=auth))
        for item in data.get("data", []):
            name = {"saved": "saves"}.get(item.get("name"), item.get("name"))
            values = item.get("values") or [{}]
            out[name] = values[0].get("value")
    except HttpError as exc:
        limits.append(f"Instagram insights not available: {str(exc)[:120]}")
    return {k: float(v) for k, v in out.items() if isinstance(v, (int, float))}, limits


def fetch_youtube_metrics(remote_id: str, env: dict[str, str]) -> tuple[dict[str, float], list[str]]:
    token = _youtube_token(env)
    data = _json(_call(f"https://www.googleapis.com/youtube/v3/videos?part=statistics&id={remote_id}",
                       headers={"Authorization": f"Bearer {token}"}))
    stats = (data.get("items") or [{}])[0].get("statistics", {})
    names = {"viewCount": "views", "likeCount": "likes", "commentCount": "comments"}
    return {names[k]: float(v) for k, v in stats.items() if k in names}, \
        ["YouTube Data API gives totals only; watch time needs the YouTube Analytics API"]


FETCHERS: dict[str, Callable] = {"INSTAGRAM": fetch_instagram_metrics, "YOUTUBE": fetch_youtube_metrics}


def collect_analytics(db: Database, post_id: str, *, env: dict[str, str] | None = None,
                      fetchers: dict[str, Callable] | None = None) -> dict[str, Any]:
    env = dict(os.environ) if env is None else env
    fetchers = fetchers or FETCHERS
    post = db.get("a6_platform_posts", "post_id", post_id)
    op, _, content = _op(db, post["operation_id"])
    snap = new_id()
    with db.tx() as con:
        insert(con, "a6_analytics_snapshots", {"snapshot_id": snap, "post_id": post_id, "state": "SCHEDULED",
                                               "collected_at": now()})
        transition(con, "a6_analytics_snapshots", snap, "COLLECTING", actor_type="agent", actor_id=ACTOR)
    try:
        values, limits = fetchers[post["platform"]](post["remote_id"], env)
    except Exception as exc:  # noqa: BLE001
        with db.tx() as con:
            transition(con, "a6_analytics_snapshots", snap, "FAILED", actor_type="agent", actor_id=ACTOR,
                       reason=str(exc)[:300])
        raise
    age = max(0, int((utc_now() - parse_time(post["published_at"])).total_seconds()))
    window = f"lifetime_to_{age // 3600}h"
    metrics = [{"name": k, "value": v, "unit": DEFINITIONS[k][0], "window": window, "definition": DEFINITIONS[k][1]}
               for k, v in values.items() if k in DEFINITIONS]
    snapshot = {"snapshot_id": snap, "platform": post["platform"], "platform_post_id": post["remote_id"],
                "master_version_id": content["master_version_id"], "collected_at": now(),
                "content_age_seconds": age, "metric_definitions_version": METRICS_VERSION, "metrics": metrics,
                "source_api": "Instagram Graph API" if post["platform"] == "INSTAGRAM" else "YouTube Data API v3",
                "limitations": limits + ["Numbers from different platforms are not directly comparable"]}
    contracts.validate("AnalyticsSnapshot", snapshot)
    with db.tx() as con:
        for m in metrics:
            insert(con, "a6_analytics_metrics", {"snapshot_id": snap, **m})
        con.execute("UPDATE a6_analytics_snapshots SET payload_json = ? WHERE snapshot_id = ?",
                    (json.dumps(snapshot), snap))
        transition(con, "a6_analytics_snapshots", snap, "PARTIALLY_COLLECTED" if limits[:-1] or not metrics
                   else "COMPLETED", actor_type="agent", actor_id=ACTOR)
    return snapshot


def propose_learning(db: Database, snapshot_id: str) -> str:
    """Write a plain suggestion for your learning review (G6). It changes nothing until you accept it."""
    snap = json.loads(db.get("a6_analytics_snapshots", "snapshot_id", snapshot_id)["payload_json"])
    views = next((m["value"] for m in snap["metrics"] if m["name"] == "views"), None)
    past = db.all("SELECT m.value FROM a6_analytics_metrics m JOIN a6_analytics_snapshots s ON "
                  "s.snapshot_id = m.snapshot_id JOIN a6_platform_posts p ON p.post_id = s.post_id "
                  "WHERE m.name = 'views' AND p.platform = ? AND s.snapshot_id != ?",
                  (snap["platform"], snapshot_id))
    if views is None:
        text = "No view count yet; check again later."
    elif not past:
        text = f"First measured post on {snap['platform'].title()}: {views:.0f} views. Keep posting to build a baseline."
    else:
        avg = sum(p["value"] for p in past) / len(past)
        ratio = views / avg if avg else 0
        verdict = "above" if ratio >= 1.2 else "below" if ratio <= 0.8 else "close to"
        text = (f"{views:.0f} views, {verdict} your average of {avg:.0f} on {snap['platform'].title()}. "
                + ("Consider more topics like this one." if verdict == "above" else
                   "Consider a stronger first 3 seconds or a different angle." if verdict == "below" else
                   "No change suggested."))
    review_id = new_id()
    with db.tx() as con:
        insert(con, "a6_learning_reviews", {"review_id": review_id, "snapshot_id": snapshot_id, "proposal": text,
                                            "created_at": now()})
    return review_id
