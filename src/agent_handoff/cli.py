from __future__ import annotations

import argparse
import sys

import anyio

from .config import HandoffError


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="agent-handoff",
        description="Lets coding agents on this computer hand work to each other.",
        epilog="Without a command it runs the MCP server, which the agents do by themselves.",
    )
    commands = parser.add_subparsers(dest="command", metavar="command")
    setup = commands.add_parser("setup", help="register with every installed agent")
    setup.add_argument("--remove", action="store_true", help="undo that")
    commands.add_parser("tasks", help="list recent tasks")
    commands.add_parser("show", help="show one task and its result").add_argument("id")
    commands.add_parser("cancel", help="stop a task").add_argument("id")
    commands.add_parser("_work").add_argument("id")
    args = parser.parse_args()

    if args.command is None and sys.stdin.isatty():
        parser.print_help()
        return
    for stream in (sys.stdout, sys.stderr) if args.command else ():
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    try:
        _run(args)
    except HandoffError as err:
        sys.exit(str(err))
    except KeyboardInterrupt:
        sys.exit(130)


def _run(args: argparse.Namespace) -> None:
    if args.command == "_work":
        from .worker import run_task

        run_task(args.id)
    elif args.command == "setup":
        from .setup import setup

        if not setup(args.remove):
            sys.exit(1)
    else:
        from . import server, tasks
        from .store import list_tasks, load_task

        if args.command is None:
            server.server.run()
        elif args.command == "tasks":
            recent = [server.describe(task, False) for task in list_tasks()[:30]]
            print("\n".join(recent) or "There are no tasks yet.")
        elif args.command == "show":
            print(server.describe(load_task(args.id), True))
        elif args.command == "cancel":
            print(server.describe(anyio.run(tasks.cancel_task, args.id), False))
