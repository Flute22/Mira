"""Mira's small web app for your laptop and phone: `python -m mira.web` (or double-click Mira-App.bat).

It calls the same Orchestrator methods as the command line, so every gate rule still applies.
It is for your home network only: it answers private addresses, needs MIRA_APP_CODE, and uses plain HTTP.
"""

from __future__ import annotations

import hmac
import ipaddress
import io
import json
import logging
import os
import re
import secrets
import socket
import sys
import threading
import time
import webbrowser
import zipfile
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from . import best_time, carousel, daily_book, faceless, framing, learner, listen, talk, top_reels
from .cli import VERBS
from .config import SOURCES, ConfigError, load_profile, load_settings, save_search_settings
from .orchestrator import GATE_NAMES, Blocked, Orchestrator

log = logging.getLogger(__name__)

PORT = 8765
MIN_CODE = 6
MAX_UPLOAD = 2 * 1024 ** 3
VIDEO_TYPES = {".mp4": "video/mp4", ".mov": "video/quicktime", ".m4v": "video/mp4", ".webm": "video/webm",
               ".mkv": "video/x-matroska"}
VOICE_TYPES = (".mp3", ".m4a", ".wav", ".aac", ".ogg", ".opus", ".flac")
HEARING = listen.Listener()
PAGE = Path(__file__).with_name("web_page.html")


def is_home_address(ip: str) -> bool:
    """True for this computer and private home-network addresses only."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    addr = getattr(addr, "ipv4_mapped", None) or addr
    return addr.is_loopback or addr.is_private or addr.is_link_local


class App:
    """State shared by all requests: the access code, signed-in sessions and the one running job."""

    def __init__(self, code: str, make_orchestrator: Callable[[], Orchestrator], actor: str = "creator",
                 settings_path: Path | None = None):
        if len(code) < MIN_CODE:
            raise ValueError(f"MIRA_APP_CODE needs at least {MIN_CODE} characters.")
        self.code, self.make, self.actor = code, make_orchestrator, actor
        self.settings_path = settings_path or Path.cwd() / "mira.settings.json"
        self.sessions: set[str] = set()
        self.failures: list[float] = []
        self.lock = threading.Lock()
        self.began = 0.0                        # when the running job started
        self.job: dict[str, Any] = {"running": False, "name": "", "message": "", "ok": True}

    # ---- sign in

    def login(self, code: str) -> str | None:
        """A new session token, or None. Five wrong codes in five minutes stop all tries for a while."""
        with self.lock:
            now = time.monotonic()
            self.failures = [t for t in self.failures if now - t < 300]
            if len(self.failures) >= 5:
                raise PermissionError("Too many wrong codes. Wait five minutes and try again.")
            if not hmac.compare_digest(code.encode(), self.code.encode()):
                self.failures.append(now)
                return None
            token = secrets.token_urlsafe(32)
            self.sessions.add(token)
            return token

    # ---- jobs: one at a time, in the background, because research and video take minutes

    def start(self, name: str, work: Callable[[Orchestrator], Any]) -> bool:
        with self.lock:
            if self.job["running"]:
                return False
            self.job = {"running": True, "name": name, "message": "", "ok": True}
        began = time.monotonic()
        self.began = began

        def run() -> None:
            try:
                result, ok = work(self.make()), True
            except Exception as exc:  # noqa: BLE001 - shown to you in the app
                log.warning("%s failed: %s", name, exc)
                result, ok = str(exc) or type(exc).__name__, False
            with self.lock:
                message = result if isinstance(result, str) else ""
                if ok and ("mira " in message):     # command-line hints mean nothing in the app
                    message = "Done."
                self.job = {"running": False, "name": name, "message": message[:600] or "Done.", "ok": ok,
                            "seconds": round(time.monotonic() - began)}

        threading.Thread(target=run, daemon=True).start()
        return True

    def daily(self, every: float = 60.0) -> None:
        """The daily book timer (main account): 9 AM picks, then Mira's top pick at 11 AM. Runs while Mira is open."""
        def loop() -> None:
            tried: dict[str, float] = {}
            while True:
                time.sleep(every)
                try:
                    o = self.make()
                    if best_time.due(o):                # daily until fixed, then one 3-month check
                        try:
                            best_time.update(o)
                        except Exception as exc:  # noqa: BLE001
                            log.warning("Best time check failed: %s", exc)
                    if learner.due(o):                  # once a day: insights -> data/LEARNED.md (stays here)
                        try:
                            learner.run_local(o)
                        except Exception as exc:  # noqa: BLE001
                            log.warning("Learning step failed: %s", exc)
                    # weekly, after `mira learn-reels` was set up once; on its own thread so posting isn't held up
                    if top_reels.due(o.settings.data_dir, o.env) and not any(
                            t.name == "top-reels" for t in threading.enumerate()):
                        threading.Thread(target=lambda: log.info("%s", top_reels.run(self.make())),
                                         name="top-reels", daemon=True).start()
                    step = daily_book.due(o)
                    if step and time.monotonic() - tried.get(step, -1e9) < 1800:
                        continue                        # failed lately: try again in half an hour, not every minute
                    if step:
                        tried[step] = time.monotonic()
                    if step == "picks":
                        self.start("Finding today's books", daily_book.suggest)
                    elif step == "post":
                        self.start("Posting today's book", lambda o: daily_book.choose(o, by="Mira"))
                except Exception as exc:  # noqa: BLE001 - try again next minute
                    log.warning("Daily book check failed: %s", exc)
        threading.Thread(target=loop, daemon=True).start()

    # ---- reading

    def state(self) -> dict[str, Any]:
        # The job is looked at first: a job that says "finished" then has all its results in what is read after it.
        with self.lock:
            job = dict(self.job)
        if job["running"]:
            job["seconds"] = round(time.monotonic() - self.began)
        o = self.make()
        pending = o.pending()
        flows = []
        for wf in o.workflows():
            item = {"id": wf["workflow_id"], "subject": wf["subject"], "state": wf["state"],
                    "problem": wf["blocked_reason"] if wf["state"] in ("BLOCKED", "PAUSED") else None}
            if wf["state"] in ("RECORDING_PRODUCTION", "VIDEO_REVIEW", "PUBLISH_REVIEW", "PUBLISHING"):
                item["has_recording"] = bool(o.last_recording(wf["workflow_id"]))
            if wf["state"] in ("RECORDING_PRODUCTION", "VIDEO_REVIEW"):
                item["faceless"] = self._faceless(o)
            if wf["state"] in ("RECORDING_PRODUCTION", "VIDEO_REVIEW", "PLATFORM_PACKAGING", "PUBLISH_REVIEW"):
                item["own_voice"] = True
                brief = o.brief_file(wf["workflow_id"])
                item["brief"] = brief.read_text(encoding="utf-8") if brief.is_file() else ""
            if wf["state"] == "PUBLISHING":
                op = o.db.one("SELECT o.operation_id FROM a6_publish_operations o JOIN a6_package_versions v ON "
                              "v.package_version_id = o.package_version_id JOIN a6_publishing_packages k ON "
                              "k.package_id = v.package_id WHERE k.workflow_id = ? AND o.kind != 'API' "
                              "ORDER BY o.rowid DESC LIMIT 1", (wf["workflow_id"],))
                item["manual_operation"] = op["operation_id"] if op else None
            if wf["state"] in ("PUBLISH_REVIEW", "PUBLISHING"):
                item["post"] = self._post(o, wf["workflow_id"])
            if wf["state"] == "PLATFORM_PACKAGING":
                item["platforms"] = o.profile["platforms"]
            flows.append(item)
        closed = [{"id": wf["workflow_id"], "subject": wf["subject"]} for wf in o.workflows(True)
                  if o.closed_by_you(wf["workflow_id"])]
        spaces = {name: {**carousel.load(o.settings.data_dir, name), "connected": carousel.connected(o.env, name),
                         "problem": carousel.problem(o.env, name)} for name in carousel.SPACES}
        spaces["soulnity"]["handle"] = (o.env.get("SOULNITY_HANDLE") or "").strip()
        spaces["main"]["best_time"] = {**best_time.current(o), "recheck_on": best_time.recheck_on(best_time.current(o))}
        return {"job": job, "spaces": spaces, "closed": closed, "workflows": flows, "approvals": [self._approval(o, a) for a in pending],
                "reel_ideas": self.reel_ideas(o)}

    @staticmethod
    def reel_ideas(o: Orchestrator, limit: int = 4) -> list[str]:
        """Reel topics Mira's research already ranked and saved, newest search first. Reading only: no new calls.
        Subjects you have already started are left out."""
        started = {str(w["subject"]).casefold() for w in o.workflows()}
        out: list[str] = []
        words: list[set[str]] = []
        for row in o.db.all("SELECT title_en FROM a2_shortlist_items ORDER BY created_at DESC, rank LIMIT 60"):
            title = str(row["title_en"] or "").strip()
            own = {w for w in re.findall(r"\w{4,}", title.casefold())}
            if title and title.casefold() not in started and not any(len(own & w) >= 2 for w in words) \
                    and title not in out:
                out.append(title)
                words.append(own)
            if len(out) >= limit:
                break
        return out

    def _approval(self, o: Orchestrator, a: dict[str, Any]) -> dict[str, Any]:
        item: dict[str, Any] = {"id": a["approval_id"], "gate": a["gate"], "name": GATE_NAMES[a["gate"]],
                                "subject": a["subject"], "checksum": a["checksum"], "expires": a["expires_at"]}
        if a["gate"] == "G1":
            rows = o.db.all("SELECT item_json FROM a2_shortlist_items WHERE shortlist_id = ? ORDER BY rank",
                            (a["version_id"],))
            keys = ("rank", "title_en", "score_total", "format_recommendation", "why_now", "recommended_angle",
                    "risks_and_unknowns")
            item["topics"] = []
            for row in rows:
                t = json.loads(row["item_json"])
                item["topics"].append({**{k: t[k] for k in keys},
                                       "sources": [s["url"] for s in t["source_references"][:3]]})
        else:
            item["text"] = str(o.show(a["approval_id"]))
            item["has_video"] = self.video_path(o, a["approval_id"]) is not None
        return item

    @staticmethod
    def _faceless(o: Orchestrator) -> dict[str, Any]:
        """What the faceless option needs on this computer, in plain words."""
        missing = [p for p in [faceless.voice_problem()] if p]
        if not (o.settings.pixabay_api_key or o.settings.pexels_api_key):
            missing.append("Add a free PIXABAY_API_KEY (or PEXELS_API_KEY) to .env for stock clips; "
                           "without one the video is animated text only.")
        return {"ready": not faceless.voice_problem(), "notes": missing,
                "motion": faceless.remotion_ready()}

    @staticmethod
    def _post(o: Orchestrator, wf_id: str) -> dict[str, Any] | None:
        """What you need to post it yourself: the video (by its G5 approval), the caption and the folder."""
        a = o.db.one("SELECT approval_id, version_id FROM orchestrator_approvals WHERE workflow_id = ? AND gate = 'G5' "
                     "ORDER BY requested_at DESC, rowid DESC LIMIT 1", (wf_id,))
        if not a:
            return None
        v = o.db.get("a6_package_versions", "package_version_id", a["version_id"])
        content = json.loads(v["content_json"])
        md = content.get("metadata", {})
        tags = " ".join("#" + t for t in md.get("hashtags") or [])
        text = (md.get("caption") or md.get("description") or "").strip()
        caption = text if not tags or tags in text else (text + "\n\n" + tags).strip()
        folder = o.settings.output_dir / wf_id[:8] / f"manual_{content['platform'].lower()}_{a['version_id'][:8]}"
        return {"video": a["approval_id"], "caption": caption, "platform": content["platform"],
                "folder": str(folder) if folder.is_dir() else None}

    @staticmethod
    def video_path(o: Orchestrator, approval_id: str) -> Path | None:
        """The video behind a G4 or G5 approval. Paths come from the database, never from the request."""
        a = o.find_approval(approval_id)
        if a["gate"] == "G4":
            master = a["version_id"]
        elif a["gate"] == "G5":
            row = o.db.one("SELECT o.master_version_id FROM a5_render_outputs o JOIN a5_edit_projects p ON "
                           "p.project_id = o.project_id WHERE p.workflow_id = ? AND o.state = 'APPROVED' "
                           "ORDER BY o.created_at DESC, o.rowid DESC LIMIT 1", (a["workflow_id"],))
            if not row:
                return None
            master = row["master_version_id"]
        else:
            return None
        m = o.db.get("a5_render_outputs", "master_version_id", master)
        path = Path(o.db.get("a5_assets", "asset_id", m["asset_id"])["path"])
        return path if path.is_file() else None

    # ---- search settings

    def search_settings(self) -> dict[str, Any]:
        profile = load_profile(self.settings_path)
        return {"search_queries": profile["search_queries"], "ai_terms": profile["ai_terms"],
                "sources": profile["sources"], "all_sources": list(SOURCES), "substack": profile["substack"],
                "instagram_hashtags": profile["instagram_hashtags"], "apify": self.apify_usage()}

    def apify_usage(self) -> str:
        """This month's Apify use, for the settings page. Never fails the page."""
        from . import apify
        from .agents.agent1_trend_research import apify_limits
        try:
            o = self.make()
            if not (o.env.get("APIFY_TOKEN") or "").strip():
                return "Apify isn't set up (no APIFY_TOKEN in .env), so it's never used."
            runs = o.db.one("SELECT COUNT(*) AS n FROM a1_collector_attempts WHERE provider LIKE '%(Apify%' AND "
                            "state NOT IN ('SKIPPED', 'PENDING') AND started_at >= strftime('%Y-%m-01T00:00:00Z', "
                            "'now')")["n"]
            spent, where = apify.month_spend(o.env, runs, apify_limits(o.profile).max_usd_per_run)
            state = "paused until next month" if spent >= apify.MONTHLY_CAP_USD else "used only as a last resort"
            return f"Apify this month: ${spent:.2f} of ${apify.MONTHLY_CAP_USD:.2f} ({where}); {state}."
        except Exception as exc:  # noqa: BLE001
            return f"Couldn't check Apify use: {type(exc).__name__}."

    def save_settings(self, body: dict[str, Any]) -> None:
        with self.lock:
            save_search_settings(self.settings_path, body)

    # ---- talk mode

    def talk_status(self) -> str:
        """A few plain lines on where things stand, for Mira's spoken replies. No secrets, no links."""
        o = self.make()
        lines = []
        if self.job["running"]:
            lines.append(f"Busy right now: {self.job['name']}.")
        waiting = [a["subject"] for a in o.pending()][:5]
        lines.append("Waiting for Khushal: " + ("; ".join(waiting) if waiting else "nothing") + ".")
        for space in carousel.SPACES:
            s = carousel.load(o.settings.data_dir, space)
            ideas = [t["title"] for t in s["topics"] if t.get("for") != "daily"][-3:]
            lines.append(f"{space} space: {len(s['posts'])} posts made; latest ideas: "
                         + ("; ".join(ideas) if ideas else "none") + ".")
        return "\n".join(lines)

    def talk(self, body: dict[str, Any]) -> dict[str, str]:
        history = body.get("history") if isinstance(body.get("history"), list) else []
        return talk.reply(self.make().gateway, str(body.get("text", "")), history, self.talk_status())

    # ---- actions

    def action(self, body: dict[str, Any]) -> bool:
        """Start the job for one button press. False means another job is still running."""
        kind = str(body.get("kind", ""))
        ref, note = str(body.get("id", "")), str(body.get("message", "")).strip()
        who = self.actor
        space = str(body.get("space", ""))
        if kind in ("cards_idea", "cards_topics", "cards_make", "cards_post") and space not in carousel.SPACES:
            raise ValueError("Pick a space first.")
        if kind == "cards_idea":                 # your own book idea, added straight to Ideas (no model call)
            carousel.add_idea(self.make().settings.data_dir, note, space=space)
            return True
        if kind == "cards_topics":
            what = "review" if body.get("what") == "review" else "carousel"
            return self.start("Finding topics", lambda o: carousel.topics(o, what, space=space))
        if kind == "cards_make":
            look = str(body.get("look", ""))
            made = "review" if body.get("what") == "review" else "carousel"
            return self.start("Making your post", lambda o: carousel.make(o, ref, look, what_to_make=made,
                                                                           space=space))
        if kind == "cards_post":
            return self.start("Posting to Instagram", lambda o: carousel.post(o, ref, space=space))
        if kind == "daily_pick":
            return self.start("Making today's book", lambda o: daily_book.choose(o, ref))
        if kind == "discover":
            def discover(o: Orchestrator) -> str:
                try:
                    wf = o.discover(about=note)
                finally:
                    o.dispatch()
                if o.find_workflow(wf)["state"] == "CANCELLED":
                    return ("Nothing found for that. Try other words." if note
                            else "Nothing new since the last search. Try again later.")
                return "New topics are ready."
            return self.start("Finding topics", discover)
        if kind == "decide":
            verb = str(body.get("verb", ""))
            if verb not in ("approve", "reject", "revise"):
                raise ValueError("Unknown choice.")
            topics = [int(t) for t in body.get("topics") or []]
            digest = str(body.get("checksum", ""))
            if not digest:
                raise ValueError("Reload the page and try again.")

            def decide(o: Orchestrator) -> str:
                gate = o.find_approval(ref)["gate"]
                decision = VERBS[verb].get(gate) or VERBS[verb].get("*")
                if not decision:
                    raise ValueError(f"You can't {verb} a {GATE_NAMES[gate]}.")
                try:
                    return o.decide(ref, decision, actor_id=who, comments=note, topics=topics or None,
                                    expected_checksum=digest)
                except Blocked as exc:      # the choice is saved; the step after it stopped
                    raise RuntimeError(f"Your choice is saved, but the next step stopped. {exc} "
                                       "Use Try again on the topic when you're ready.") from exc
            return self.start("Saving your decision", decide)
        if kind == "resume":
            return self.start("Trying again", lambda o: o.resume(ref, actor_id=who))
        if kind == "cancel":
            return self.start("Closing the topic",
                              lambda o: o.cancel(ref, actor_id=who, reason=note or "closed in the app"))
        if kind == "back":
            to = str(body.get("to", ""))
            if to == "record":
                return self.start("Going back to recording", lambda o: o.back_to_recording(ref, actor_id=who))
            if to == "script":
                return self.start("Writing a new script",
                                  lambda o: o.back_to_script(ref, actor_id=who, notes=note))
            raise ValueError("You can go back to the script or the recording.")
        if kind == "reedit":
            style = str(body.get("style", ""))
            if style not in framing.STYLES:
                raise ValueError("Pick a look: black background or with visuals.")
            return self.start("Editing your video", lambda o: o.reedit(ref, actor_id=who, style=style))
        if kind == "faceless":
            return self.start("Making your faceless video", lambda o: o.faceless(ref, actor_id=who, note=note))
        if kind == "reopen":
            return self.start("Restoring the topic", lambda o: o.reopen(ref, actor_id=who))
        if kind == "package":
            platform, caption = str(body.get("platform", "")), note or None
            return self.start("Making a new post version",
                              lambda o: o.repackage(ref, platform, caption=caption))
        if kind == "manual-done":
            if not note.startswith("https://"):
                raise ValueError("Paste the full post link, starting with https://")
            return self.start("Saving the post link", lambda o: o.manual_done(ref, note))
        raise ValueError("Unknown action.")


class Handler(BaseHTTPRequestHandler):
    app: App
    server_version, sys_version = "Mira", ""
    timeout = 60
    unread = 0          # bytes of the request body not read yet

    def log_message(self, fmt: str, *args: Any) -> None:
        log.debug(fmt, *args)

    # ---- plumbing

    def _send(self, status: int, body: bytes, content_type: str, headers: dict[str, str] | None = None) -> None:
        self._drain()
        self.send_response(status)
        base = {"Content-Type": content_type, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"}
        for key, value in {**base, **(headers or {})}.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _read(self, size: int) -> bytes:
        chunk = self.rfile.read(min(size, self.unread))
        self.unread -= len(chunk)
        return chunk

    def _drain(self) -> None:
        """Take in the rest of a refused request first, or Windows drops the connection before the reply."""
        limit = MAX_UPLOAD if self._signed_in() else 64_000     # strangers don't get to send us gigabytes
        if self.unread <= limit:
            while self.unread and self._read(1 << 20):
                pass

    def _json(self, status: int, data: dict[str, Any], headers: dict[str, str] | None = None) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False, default=str).encode(), "application/json", headers)

    def _allowed_caller(self) -> bool:
        """Home-network callers only, addressed by IP or this computer's name (stops DNS rebinding)."""
        host = urlsplit("//" + self.headers.get("Host", "")).hostname or ""
        names = {"localhost", socket.gethostname().lower(), socket.gethostname().lower() + ".local"}
        return is_home_address(self.client_address[0]) and (host in names or is_home_address(host))

    def _signed_in(self) -> bool:
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        return "mira" in cookie and cookie["mira"].value in self.app.sessions

    def _length(self, limit: int) -> int:
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 <= length <= limit:
            raise ValueError("That is too big.")
        return length

    def _body(self) -> dict[str, Any]:
        data = json.loads(self._read(self._length(20_000)) or b"{}")
        if not isinstance(data, dict):
            raise ValueError("Bad request.")
        return data

    # ---- routes

    def _carousel(self, url: Any) -> None:
        """One slide, or with all=1 every slide of the post in one zip file."""
        query = parse_qs(url.query)
        number = query.get("n", [""])[0]
        space = query.get("space", ["soulnity"])[0]
        if space not in carousel.SPACES:
            return self._json(404, {"error": "No slide."})
        prefix = "soulnity" if space == "soulnity" else "post"
        if query.get("all"):                     # every slide in one zip file
            data_dir, post_id = self.app.make().settings.data_dir, query.get("id", [""])[0]
            paths = [p for n in range(1, 21) if (p := carousel.slide_path(data_dir, post_id, n, space))]
            if not paths:
                return self._json(404, {"error": "No slides."})
            packed = io.BytesIO()
            with zipfile.ZipFile(packed, "w") as z:
                for p in paths:
                    z.write(p, f"{prefix}-{p.name}")
            return self._send(200, packed.getvalue(), "application/zip",
                              {"Content-Disposition": f'attachment; filename="{prefix}-{post_id}.zip"'})
        path = carousel.slide_path(self.app.make().settings.data_dir, query.get("id", [""])[0],
                                   int(number) if number.isdigit() else 0, space)
        if not path:
            return self._json(404, {"error": "No slide."})
        extra = {"Content-Disposition": f'attachment; filename="{prefix}-{path.name}"'} \
            if query.get("download") else None
        return self._send(200, path.read_bytes(), "image/jpeg", extra)

    def do_GET(self) -> None:  # noqa: N802
        if not self._allowed_caller():
            return self._json(403, {"error": "Home network only."})
        url = urlsplit(self.path)
        if url.path == "/":
            return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        if not self._signed_in():
            return self._json(401, {"error": "Enter your access code."})
        try:
            if url.path == "/api/state":
                return self._json(200, self.app.state())
            if url.path == "/api/settings":
                return self._json(200, self.app.search_settings())
            if url.path == "/carousel":
                return self._carousel(url)
            if url.path == "/mira/face.jpg":          # your picture of Mira, kept on this computer only
                face = self.app.make().settings.data_dir / "character" / "face.jpg"
                if face.is_file():
                    return self._send(200, face.read_bytes(), "image/jpeg")
                return self._json(404, {"error": "No picture."})
            if url.path == "/video":
                query = parse_qs(url.query)
                return self._video(query.get("id", [""])[0], query.get("download", [""])[0] == "1")
            return self._json(404, {"error": "Not found."})
        except (ConnectionError, TimeoutError):
            return None
        except Exception as exc:  # noqa: BLE001
            log.warning("GET %s failed: %s", url.path, exc)
            return self._json(500, {"error": str(exc)[:300]})

    do_HEAD = do_GET  # noqa: N815

    def do_POST(self) -> None:  # noqa: N802
        length = self.headers.get("Content-Length", "")
        self.unread = int(length) if length.isdigit() else 0
        # The custom header can't be sent by another website without permission this server never gives.
        if not self._allowed_caller() or self.headers.get("X-Mira") != "1":
            return self._json(403, {"error": "Not allowed."})
        url = urlsplit(self.path)
        try:
            if url.path == "/api/login":
                token = self.app.login(str(self._body().get("code", "")))
                if not token:
                    return self._json(401, {"error": "Wrong code."})
                return self._json(200, {"ok": True}, {
                    "Set-Cookie": f"mira={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000"})
            if not self._signed_in():
                return self._json(401, {"error": "Enter your access code."})
            if url.path == "/api/settings":
                self.app.save_settings(self._body())
                return self._json(200, {"ok": True})
            if url.path == "/api/hear":          # talk mode: your voice to words, on this computer
                sound = self._read(self._length(listen.MAX_BYTES))
                try:
                    return self._json(200, {"text": HEARING.hear(sound, parse_qs(url.query).get("final") == ["1"])})
                except RuntimeError as exc:
                    return self._json(503, {"error": str(exc)})
            if url.path == "/api/talk":
                try:
                    return self._json(200, self.app.talk(self._body()))
                except ValueError:
                    raise
                except Exception as exc:  # noqa: BLE001 - a model problem: say it, keep the call going
                    log.warning("Talk reply failed: %s", exc)
                    return self._json(503, {"error": "I couldn't think of an answer just now. "
                                                     + str(exc)[:160]})
            if url.path == "/api/speak":
                try:
                    body = self._body()
                    audio = talk.speak(str(body.get("text", "")), mood=str(body.get("mood", "")))
                except RuntimeError as exc:
                    return self._json(503, {"error": str(exc)})
                return self._send(200, audio, "audio/mpeg")
            if url.path == "/api/action":
                started = self.app.action(self._body())
            elif url.path == "/api/upload":
                query = parse_qs(url.query)
                started = self._upload(query.get("id", [""])[0], query.get("name", [""])[0],
                                       query.get("style", ["black"])[0], query.get("voice", [""])[0] == "1")
            else:
                return self._json(404, {"error": "Not found."})
            if not started:
                return self._json(409, {"error": "Mira is still busy. Wait for it to finish."})
            return self._json(202, {"ok": True})
        except PermissionError as exc:
            return self._json(429, {"error": str(exc)})
        except (ValueError, KeyError, TypeError, ConfigError) as exc:
            return self._json(400, {"error": str(exc)[:300]})

    def _upload(self, workflow_id: str, name: str, style: str = "black", voice: bool = False) -> bool:
        """Save your recording (the raw request body), then let Agent 5 edit it."""
        if style not in framing.STYLES:
            raise ValueError("Pick a video style: black background, visuals, motion graphics, cinematic or mix.")
        suffix = Path(name).suffix.lower()
        allowed = (*VIDEO_TYPES, *VOICE_TYPES) if voice else tuple(VIDEO_TYPES)
        if suffix not in allowed:
            raise ValueError(f"Choose {'an audio' if voice else 'a video'} file (" + ", ".join(allowed) + ").")
        if self.app.job["running"]:
            return False
        length = self._length(MAX_UPLOAD)
        if not length:
            raise ValueError("The file is empty.")
        folder = self.app.make().settings.data_dir / "uploads"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{secrets.token_hex(8)}{suffix}"
        left = length
        with path.open("wb") as out:
            while left and (chunk := self._read(min(left, 1 << 20))):
                out.write(chunk)
                left -= len(chunk)
        if left:
            path.unlink(missing_ok=True)
            raise ValueError("The upload stopped part way. Try again.")
        if voice:                          # a faceless video that uses your recording instead of the AI voice
            who = self.app.actor
            return self.app.start("Making your faceless video",
                                  lambda o: o.faceless(workflow_id, actor_id=who, recording=path))
        return self.app.start("Editing your video", lambda o: o.produce(workflow_id, [path], style=style))

    def _video(self, approval_id: str, download: bool = False) -> None:
        """Send a video, in pieces when asked (phones need this to play and seek)."""
        path = self.app.video_path(self.app.make(), approval_id)
        if not path:
            return self._json(404, {"error": "No video."})
        size = path.stat().st_size
        start, end, status = 0, size - 1, 200
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if match and any(match.groups()):
            first, last = match.groups()
            if first:
                start, end = int(first), min(int(last or size - 1), size - 1)
            else:
                start = max(size - int(last), 0)
            if start > end:
                return self._send(416, b"", "text/plain", {"Content-Range": f"bytes */{size}"})
            status = 206
        self.send_response(status)
        self.send_header("Content-Type", VIDEO_TYPES.get(path.suffix.lower(), "video/mp4"))
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        if download:                       # "Download the video" saves it instead of playing it
            self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return None
        with path.open("rb") as video:
            video.seek(start)
            left = end - start + 1
            while left:
                chunk = video.read(min(left, 1 << 18))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)
        return None


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"    # on Windows this would let a second copy share the port


def make_server(app: App, host: str, port: int) -> Server:
    return Server((host, port), type("BoundHandler", (Handler,), {"app": app}))


def home_addresses() -> list[str]:
    """This computer's addresses on the home network, the most likely one first. Sends nothing."""
    found: list[str] = []
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("10.255.255.255", 1))
        found.append(probe.getsockname()[0])
    except OSError:
        pass
    finally:
        probe.close()
    try:
        found += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    return [ip for ip in dict.fromkeys(found) if is_home_address(ip) and not ip.startswith(("127.", "169.254."))]


def main() -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    load_settings()                                     # reads .env
    code = os.environ.get("MIRA_APP_CODE", "").strip()
    try:
        app = App(code, lambda: Orchestrator(load_settings()),
                  actor=(os.environ.get("MIRA_ACTOR") or "creator").strip())
    except ValueError:
        print(f"Set MIRA_APP_CODE in .env to a code of at least {MIN_CODE} characters, then start again.")
        return 1
    try:
        server = make_server(app, "0.0.0.0", PORT)
    except OSError as exc:
        print(f"Could not start on port {PORT} ({exc}). Is Mira already running?")
        return 1
    app.daily()
    print("Mira is running. Keep this window open; close it to stop.\n")
    print(f"  On this laptop: http://localhost:{PORT}")
    for ip in home_addresses():
        print(f"  On your phone (same Wi-Fi): http://{ip}:{PORT}")
    webbrowser.open(f"http://localhost:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
