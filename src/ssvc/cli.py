from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ssvc", description="Simple Markdown version control")
    commands = parser.add_subparsers(dest="command", required=True)

    init_parser = commands.add_parser("init", help="create an ssvc repository")
    init_parser.add_argument("path", nargs="?", default=".")

    commit_parser = commands.add_parser("commit", help="snapshot all Markdown files")
    commit_parser.add_argument("-m", "--message", required=True)

    checkout_parser = commands.add_parser("checkout", help="restore a commit")
    checkout_parser.add_argument("commit", help="full or abbreviated commit id")

    commands.add_parser("log", help="list all commits, newest first")

    args = parser.parse_args(argv)

    from ssvc import SsvcError, _find_root, checkout, commit, init, log

    try:
        if args.command == "init":
            init(args.path)
        elif args.command == "commit":
            commit(_find_root(), args.message)
        elif args.command == "checkout":
            checkout(_find_root(), args.commit)
        else:
            log(_find_root())
    except (SsvcError, OSError) as exc:
        print(f"ssvc: {exc}", file=sys.stderr)
        return 1
    return 0
