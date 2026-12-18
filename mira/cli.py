"""Command line for Mira. Run `python -m mira --help`."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .agents import agent3_research_factcheck as a3, agent4_scriptwriting as a4
from .config import ConfigError, load_settings
from .llm import LLMError
from .orchestrator import Orchestrator
from .agents.agent5_video_production import VideoError
from .agents.agent6_seo_publishing import PublishError


def _print_topics(orch: Orchestrator, status: str | None) -> None:
    topics = orch.store.list("topic", status)
    if not topics:
        print("No topics yet. Run: python -m mira discover")
    for t in topics:
        print(f"[{t['id']}] ({t['status']}, score {t['score']}) {t['title']}")
        if t["angle"]:
            print(f"     {t['angle']}")
        for s in t["sources"]:
            print(f"     - {s['source']}: {s['url']}")


def _show(orch: Orchestrator, entity: str, item_id: int) -> None:
    if entity == "dossier":
        d = orch.store.get_dossier(item_id)
        print(f"Dossier {item_id} ({d['status']})\n")
        print(a3.as_text(d["body"]))
    elif entity == "script":
        s = orch.store.get_script(item_id)
        print(f"Script {item_id} ({s['format']}, {s['status']})\n")
        print(a4.as_text(s["body"]))
    else:
        v = orch.store.get_video(item_id)
        print(json.dumps({k: v[k] for k in ("id", "script_id", "status", "output_path")}, indent=2))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mira", description="Mira: your six-agent content helper.")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("discover", help="Agents 1+2: find and rank fresh topics")
    c.add_argument("--export", type=Path, help="Also save the shortlist to this folder")
    c = sub.add_parser("import", help="Load a shortlist file made by GitHub Actions")
    c.add_argument("path", type=Path)
    t = sub.add_parser("topics", help="List topics")
    t.add_argument("--all", action="store_true", help="Show every status, not only new ones")

    for name, help_text in (("pick", "G1: pick a topic"), ("research", "Agent 3: build the fact sheet")):
        c = sub.add_parser(name, help=help_text)
        c.add_argument("topic_id", type=int)

    for name in ("approve", "reject"):
        c = sub.add_parser(name, help=f"{name.title()} a topic, dossier, script or video")
        c.add_argument("entity", choices=["topic", "dossier", "script", "video"])
        c.add_argument("item_id", type=int)
        c.add_argument("-m", "--comment", default="")

    c = sub.add_parser("show", help="Show a dossier, script or video")
    c.add_argument("entity", choices=["dossier", "script", "video"])
    c.add_argument("item_id", type=int)

    c = sub.add_parser("script", help="Agent 4: write a script from an approved dossier")
    c.add_argument("dossier_id", type=int)
    c.add_argument("--format", choices=["reel", "youtube"], default="reel")
    c.add_argument("--seconds", type=int)

    c = sub.add_parser("edit", help="Agent 5: edit your recording for an approved script")
    c.add_argument("script_id", type=int)
    c.add_argument("recording", type=Path)
    c.add_argument("--no-captions", action="store_true")

    for name, help_text in (("package", "Agent 6: make a folder to upload by hand"),
                            ("publish", "Agent 6: post an approved video (G5)")):
        c = sub.add_parser(name, help=help_text)
        c.add_argument("video_id", type=int)
        c.add_argument("platform", choices=["instagram", "youtube"])
        if name == "publish":
            c.add_argument("--yes", action="store_true", help="Confirm posting (gate G5)")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    try:
        orch = Orchestrator(load_settings())
        if args.cmd == "discover":
            ids = orch.discover()
            print(f"{len(ids)} new topic(s).")
            if args.export and ids:
                print(f"Saved: {orch.export_shortlist(ids, args.export)}")
            _print_topics(orch, "proposed")
        elif args.cmd == "import":
            ids = orch.import_shortlist(args.path)
            print(f"Imported {len(ids)} topic(s).")
            _print_topics(orch, "proposed")
        elif args.cmd == "topics":
            _print_topics(orch, None if args.all else "proposed")
        elif args.cmd == "pick":
            orch.store.decide("topic", args.topic_id, True)
            print(f"Picked topic {args.topic_id}. Next: python -m mira research {args.topic_id}")
        elif args.cmd == "research":
            d = orch.research(args.topic_id)
            _show(orch, "dossier", d)
            print(f"\nNext: check the facts, then python -m mira approve dossier {d}")
        elif args.cmd in ("approve", "reject"):
            entity = args.entity
            orch.store.decide(entity, args.item_id, args.cmd == "approve", args.comment)
            print(f"{args.cmd.title()}d {entity} {args.item_id}.")
        elif args.cmd == "show":
            _show(orch, args.entity, args.item_id)
        elif args.cmd == "script":
            s = orch.write_script(args.dossier_id, args.format, args.seconds)
            _show(orch, "script", s)
            print(f"\nNext: python -m mira approve script {s}, then record it.")
        elif args.cmd == "edit":
            v = orch.edit_video(args.script_id, args.recording, not args.no_captions)
            print(f"Edited video {v}: {orch.store.get_video(v)['output_path']}")
            print(f"Watch it, then: python -m mira approve video {v}")
        elif args.cmd == "package":
            print(f"Upload folder ready: {orch.package(args.video_id, args.platform)}")
        elif args.cmd == "publish":
            remote = orch.publish(args.video_id, args.platform, args.yes)
            print(f"Posted to {args.platform}: {remote}")
    except (ConfigError, LLMError, VideoError, PublishError, PermissionError,
            KeyError, ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0
