"""Command line for Mira. Run `python -m mira --help`.

Every ID can be shortened to its first 6+ characters, as `mira status` shows them.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from .cloud import CloudError as CloudFailed
from .config import ConfigError, load_settings
from .contracts import ContractError
from .orchestrator import Blocked, GATE_NAMES, Orchestrator, OrchestratorError
from .retry import ClassifiedError
from .states import TransitionError

# What each word means at each gate (blueprint doc 18: G1 picks topics, G2-G5 approve versions, G6 lessons).
VERBS = {
    "approve": {"G1": "SELECT", "*": "APPROVED"},
    "select": {"G1": "SELECT"},
    "reject": {"G1": "REJECT", "*": "REJECTED"},
    "revise": {"G1": "ANGLE_REVISION", "G2": "REQUEST_REVISIONS", "G3": "REQUEST_REVISIONS",
               "G4": "REQUEST_REVISIONS", "G5": "REQUEST_REVISIONS"},
    "angle": {"G1": "ANGLE_REVISION"},
    "deeper": {"G1": "MORE_RESEARCH", "G2": "REQUEST_DEEPER_RESEARCH"},
    "more-research": {"G1": "MORE_RESEARCH", "G2": "REQUEST_DEEPER_RESEARCH"},
    "defer": {"G1": "DEFER"},
}


def _actor() -> str:
    """Who is deciding. Set MIRA_ACTOR to your name if you like; it is only written to the audit log."""
    return (os.environ.get("MIRA_ACTOR") or "creator").strip()


def _status(orch: Orchestrator, everything: bool) -> None:
    flows = orch.workflows(everything)
    if not flows:
        print("Nothing in progress. Start with: mira discover")
        return
    for wf in flows:
        line = f"[{wf['workflow_id'][:8]}] {wf['state'].lower().replace('_', ' '):<22} {wf['subject'] or ''}"
        print(line)
        print("    " + orch.next_step(wf["workflow_id"]).replace("\n", "\n    "))
    waiting = orch.pending()
    if waiting:
        print("\nWaiting for you:")
        for a in waiting:
            until = f", answer by {a['expires_at'][:16].replace('T', ' ')} UTC" if a["expires_at"] else ""
            print(f"  {a['approval_id'][:8]}  {a['gate']} {GATE_NAMES[a['gate']]:<12} {a['subject'] or ''}{until}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mira", description="Mira: your six-agent content helper.")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("status", help="What is in progress and what waits for you")
    c.add_argument("--all", action="store_true", help="Also show closed items")

    c = sub.add_parser("discover", help="Agents 1 and 2: find and rank fresh topics")
    c.add_argument("--export", type=Path, help="Also save the shortlist JSON to this folder")
    c.add_argument("--research", choices=["default", "apify"], type=str.lower,
                   help="default: free sources, Apify only as backup. apify: Reddit and YouTube through Apify. "
                        "Overrides research_mode in mira.settings.json (or MIRA_RESEARCH_MODE).")
    c = sub.add_parser("learn-reels", help="Study how top AI reels are made (research notes, videos deleted)")
    c.add_argument("--anyvideo", type=Path, help="Your AnyVideo folder (with cli.py); remembered after the first time")
    c.add_argument("--count", type=int, default=3, help="How many videos (at most 5)")
    c = sub.add_parser("import", help="Load a shortlist file made by the daily GitHub run")
    c.add_argument("path", type=Path)

    c = sub.add_parser("show", help="Show what an approval is about (topics, facts, script, video, post)")
    c.add_argument("approval")

    c = sub.add_parser("decide", help="Answer an approval")
    c.add_argument("approval")
    c.add_argument("verb", choices=sorted(VERBS))
    c.add_argument("-m", "--message", default="", help="Your note (needed for reject, revise, deeper, angle)")
    c.add_argument("--topic", type=int, action="append", help="Topic number from the list (G1); repeat for more")
    c.add_argument("--format", choices=["SHORT", "DOCUMENTARY"], type=str.upper, help="Script format for this topic")
    c.add_argument("--seconds", type=int, help="Script length for this topic")
    c.add_argument("--language", choices=["EN", "HI"], type=str.upper, help="Script language for this topic")
    c.add_argument("--checksum", help="Only decide if the item still has this checksum (from mira show)")

    c = sub.add_parser("revoke", help="Take back an approval (cancels posts that haven't gone out)")
    c.add_argument("approval")
    c.add_argument("-m", "--message", required=True)

    for name, help_text in (("pause", "Pause a topic"), ("cancel", "Close a topic for good")):
        c = sub.add_parser(name, help=help_text)
        c.add_argument("workflow")
        c.add_argument("-m", "--message", default="" if name == "pause" else None, required=name == "cancel")
    c = sub.add_parser("resume", help="Continue a paused or stopped topic")
    c.add_argument("workflow")
    c.add_argument("--notes", help="Replace the notes for the step being retried")

    sub.add_parser("dispatch", help="Deliver any waiting messages between agents")

    c = sub.add_parser("produce", help="Agent 5: edit your recording(s) for the approved script")
    c.add_argument("workflow")
    c.add_argument("files", type=Path, nargs="+")
    c.add_argument("--no-captions", action="store_true")
    c.add_argument("--rights", default="CREATOR_OWNED",
                   help="Who owns the footage: CREATOR_OWNED (default), LICENSED, PERMISSION, ...")
    c.add_argument("--level", choices=("conservative", "balanced", "aggressive"),
                   help="How much to cut: fillers, repeats, false starts, long pauses (default: balanced)")
    c.add_argument("--background", choices=("original", "blur", "subtle_blur", "gradient", "studio"),
                   help="Replace or soften the background (falls back to the original if the result is not clean)")
    c.add_argument("--visuals", action="store_true",
                   help="Add archival and illustrative pictures from free official sources (NASA, Wikimedia, museums...)")
    c.add_argument("--no-enhance", action="store_true", help="Do not clean the voice (noise, hum)")

    c = sub.add_parser("review", help="Agent 5: cuts and pictures that wait for your decision")
    c.add_argument("workflow")
    c = sub.add_parser("review-decide", help="Answer one item of the review list")
    c.add_argument("kind", choices=("edit", "media"))
    c.add_argument("item")
    c.add_argument("answer", choices=("approve", "reject"))

    c = sub.add_parser("faceless", help="Agent 5: make a faceless video from the approved script (no recording)")
    c.add_argument("workflow")
    c.add_argument("--note", default="", help="What you want in the pictures, like 'more city shots at night'")

    c = sub.add_parser("package", help="Agent 6: make a new post version (changes or scheduling)")
    c.add_argument("workflow")
    c.add_argument("platform", choices=["instagram", "youtube"])
    c.add_argument("--caption")
    c.add_argument("--title")
    c.add_argument("--description")
    c.add_argument("--hashtag", action="append", dest="hashtags")
    c.add_argument("--schedule", help="When to post, like 2026-12-20T18:30:00+05:30")

    c = sub.add_parser("manual", help="Make a folder to upload an approved post by hand")
    c.add_argument("approval")
    c = sub.add_parser("manual-done", help="Record the link of a post you uploaded by hand")
    c.add_argument("operation")
    c.add_argument("url")

    sub.add_parser("publish-due", help="Post approved items whose time has come")
    sub.add_parser("reconcile", help="Check posts whose result was unclear (never uploads twice)")
    c = sub.add_parser("analytics", help="Read the numbers of posts older than a day")
    c.add_argument("--min-age-hours", type=float, default=24)
    c = sub.add_parser("recheck", help="Check the sources of a topic's approved fact sheet again")
    c.add_argument("workflow")
    c = sub.add_parser("cloud-daily", help="The two daily posts: main (Instagram, LinkedIn and Facebook) and soulnity (a book)")
    c.add_argument("auto", nargs="?", choices=["main", "soulnity"], default="main")
    c.add_argument("step", nargs="?", choices=["plan", "make", "send", "tell", "dry-run"], default="plan",
                   help="plan: is it time? make: write and draw it. send: post it. tell: open GitHub issues if needed. "
                        "dry-run: make it for any day and post nothing")
    c.add_argument("--force", action="store_true", help="Don't wait for today's posting time (still never posts twice)")
    c.add_argument("--extra", action="store_true",
                   help="One more, new post today after today's own one (by hand only; at most one extra a day)")
    c.add_argument("--output", type=Path, help="With plan: add post=true/false to this file (GITHUB_OUTPUT)")
    c.add_argument("--kit", action="store_true",
                   help="With dry-run main: use the kit in mira-carousel/ even while it is switched off for the daily post")
    c.add_argument("--day", help="With dry-run: which day, like 2026-12-25 (tomorrow if left out)")
    sub.add_parser("backup", help="Copy the database to data/backups (keeps 30)")
    sub.add_parser("restore-check", help="Test that the latest backup restores")
    return p


def run(args: argparse.Namespace, orch: Orchestrator) -> None:
    cmd, who = args.cmd, _actor()
    if cmd == "status":
        _status(orch, args.all)
    elif cmd == "discover":
        try:
            wf = orch.discover(research_mode=args.research or os.environ.get("MIRA_RESEARCH_MODE") or None)
        finally:
            orch.dispatch()
        if args.export:
            saved = orch.export_shortlist(wf, args.export)
            if saved:
                print(f"Saved: {saved}")
        print(orch.next_step(wf))
    elif cmd == "learn-reels":
        from . import top_reels
        if args.anyvideo:
            top_reels.set_anyvideo(orch.settings.data_dir, args.anyvideo)
        print(top_reels.run(orch, count=max(1, args.count)))
    elif cmd == "import":
        print(orch.next_step(orch.import_shortlist(args.path)))
    elif cmd == "show":
        a = orch.find_approval(args.approval)
        print(f"{a['gate']} {GATE_NAMES[a['gate']]} ({a['state'].lower()}), checksum {a['checksum'][:12]}\n")
        print(orch.show(args.approval))
    elif cmd == "decide":
        gate = orch.find_approval(args.approval)["gate"]
        table = VERBS[args.verb]
        decision = table.get(gate) or table.get("*")
        if gate == "G6" and decision not in ("APPROVED", "REJECTED"):
            decision = None
        if not decision:
            raise OrchestratorError(f"'{args.verb}' doesn't apply to a {GATE_NAMES[gate]} ({gate}).")
        print(orch.decide(args.approval, decision, actor_id=who, comments=args.message, topics=args.topic,
                          expected_checksum=args.checksum, fmt=args.format, seconds=args.seconds,
                          language=args.language))
    elif cmd == "revoke":
        print(orch.revoke(args.approval, actor_id=who, reason=args.message))
    elif cmd == "pause":
        print(orch.pause(args.workflow, actor_id=who, reason=args.message))
    elif cmd == "resume":
        print(orch.resume(args.workflow, actor_id=who, notes=args.notes))
    elif cmd == "cancel":
        print(orch.cancel(args.workflow, actor_id=who, reason=args.message))
    elif cmd == "dispatch":
        print(orch.dispatch())
    elif cmd == "review":
        from .timeline_engine import review_queue
        wf = orch.find_workflow(args.workflow)
        rows = [r for p in orch.db.all("SELECT project_id FROM a5_edit_projects WHERE workflow_id = ?", (wf["workflow_id"],))
                for r in review_queue(orch.db, p["project_id"])]
        for r in rows:
            at = f" at {r['at']:.1f}s" if r["at"] is not None else ""
            link = f"\n      {r['link']}" if r.get("link") else ""
            print(f"[{r['kind']}] {r['id']}{at}  {r['what']}\n      why: {r['why']}{link}")
        if not rows:
            print("Nothing is waiting for you.")
    elif cmd == "review-decide":
        from .timeline_engine import resolve_review
        resolve_review(orch.db, args.kind, args.item, args.answer, actor=who)
        print("Recorded.")
    elif cmd == "produce":
        import dataclasses
        over = {k: v for k, v in {"edit_level": args.level, "background_mode": args.background}.items() if v}
        if args.visuals:
            over["visuals"] = True
        if args.no_enhance:
            over["enhance_audio"] = False
        if over:
            orch.settings = dataclasses.replace(orch.settings, **over)
        print(orch.produce(args.workflow, args.files, rights=args.rights, captions=not args.no_captions))
    elif cmd == "faceless":
        print(orch.faceless(args.workflow, actor_id=who, note=args.note))
    elif cmd == "package":
        print(orch.repackage(args.workflow, args.platform, caption=args.caption, title=args.title,
                             description=args.description, hashtags=args.hashtags, schedule=args.schedule))
    elif cmd == "manual":
        print(orch.manual(args.approval))
    elif cmd == "manual-done":
        print(orch.manual_done(args.operation, args.url))
    elif cmd == "publish-due":
        print("\n".join(orch.publish_due()) or "Nothing is due.")
    elif cmd == "reconcile":
        print("\n".join(orch.reconcile()) or "Nothing to check.")
    elif cmd == "analytics":
        print("\n".join(orch.analytics(args.min_age_hours)) or "No posts are old enough yet.")
    elif cmd == "recheck":
        print(orch.recheck(args.workflow))
    elif cmd == "cloud-daily":
        from . import cloud
        from .safety import redact
        from . import alerts
        due, said = False, ""
        try:
            if args.step == "plan":
                due, said = cloud.plan(orch, force=args.force, auto=args.auto, extra=args.extra)
            elif args.step == "make":
                said = cloud.make(orch, args.auto, force=args.force, extra=args.extra)
            elif args.step == "send":
                said = cloud.send(orch, args.auto, extra=args.extra)
            elif args.step == "tell":
                said = alerts.tell(orch, args.auto)
            else:
                import datetime as dt
                root = Path(__file__).resolve().parent.parent
                day = dt.date.fromisoformat(args.day) if args.day else cloud.now_ist().date() + dt.timedelta(days=1)
                if args.kit:
                    if args.auto != "main":
                        raise ValueError("The kit is only for the main account.")
                    orch.profile["cloud"] = {**(orch.profile.get("cloud") or {}), "main_carousel": "kit"}
                said = cloud.dry_run(orch, args.auto, day, root / "output" / "dry-run", root / "cloud")
            print(redact(said, orch.env))
        except Exception as exc:  # noqa: BLE001 - the message is cleaned before anything is printed
            raise CloudFailed(redact(str(exc), orch.env)) from None
        finally:
            cloud.scrub(orch)
        if args.output and args.step == "plan":
            with args.output.open("a", encoding="utf-8") as f:
                tell = due or cloud.needs_you(orch, args.auto)
                f.write(f"post={'true' if due else 'false'}\ntell={'true' if tell else 'false'}\n")
    elif cmd == "backup":
        print(f"Saved: {orch.backup()}")
    elif cmd == "restore-check":
        report = orch.restore_check()
        print("The latest backup restores fine." if report.get("ok") else f"Backup check failed: {report}")


class _Redact(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        from .safety import redact
        record.msg, record.args = redact(record.getMessage(), dict(os.environ)), None
        return True


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    for handler in logging.getLogger().handlers:      # no key or token ever reaches a log, even in an error
        handler.addFilter(_Redact())
    try:
        run(args, Orchestrator(load_settings()))
    except Blocked as exc:
        print(f"Stopped: {exc}\nSee `mira status`; fix it, then `mira resume {exc.workflow_id[:8]}`.", file=sys.stderr)
        return 2
    except CloudFailed as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except (ConfigError, ContractError, OrchestratorError, ClassifiedError, TransitionError, PermissionError,
            KeyError, ValueError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0
