from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

MARKDOWN_SUFFIXES = (".md", ".markdown")


class SsvcError(Exception):
    pass


def init(path: str | Path = ".") -> Path:
    root = Path(path).resolve()
    repo = root / ".ssvc"
    if repo.exists():
        raise SsvcError(f"already initialized: {repo}")
    (repo / "objects").mkdir(parents=True)
    (repo / "commits").mkdir(parents=True)
    (repo / "HEAD").write_text("", encoding="utf-8")
    print(f"Initialized empty ssvc repository in {repo}")
    return root


def _find_root() -> Path:
    cwd = Path.cwd().resolve()
    for candidate in (cwd, *cwd.parents):
        if (candidate / ".ssvc").is_dir():
            return candidate
    raise SsvcError("not an ssvc repository (run 'ssvc init' first)")


def _snapshot(root: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    objects = root / ".ssvc" / "objects"
    for directory, subdirs, names in os.walk(root):
        subdirs[:] = sorted(name for name in subdirs if not name.startswith("."))
        for name in sorted(names):
            if name.startswith(".") or not name.endswith(MARKDOWN_SUFFIXES):
                continue
            path = Path(directory) / name
            if path.is_symlink():
                continue
            data = path.read_bytes()
            try:
                data.decode("utf-8")
            except UnicodeDecodeError:
                raise SsvcError(f"not UTF-8 markdown: {path.relative_to(root)}") from None
            digest = hashlib.sha256(data).hexdigest()
            files[path.relative_to(root).as_posix()] = digest
            blob = objects / digest
            if not blob.exists():
                blob.write_bytes(data)
    return files


def _head_id(root: Path) -> str | None:
    head = root / ".ssvc" / "HEAD"
    if not head.exists():
        return None
    return head.read_text(encoding="utf-8").strip() or None


def _load_commit(root: Path, commit_id: str) -> dict:
    path = root / ".ssvc" / "commits" / f"{commit_id}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SsvcError(f"unknown commit: {commit_id}") from None
    except json.JSONDecodeError:
        raise SsvcError(f"corrupt commit: {commit_id}") from None


def _canonical(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


def _short(commit_id: str) -> str:
    return commit_id[:12]


def commit(root: Path, message: str) -> str:
    root = Path(root).resolve()
    message = message.strip()
    if not message:
        raise SsvcError("commit message cannot be empty")
    files = _snapshot(root)
    parent = _head_id(root)
    if parent:
        if files == _load_commit(root, parent)["files"]:
            raise SsvcError("nothing to commit")
    payload = {
        "author": getpass.getuser(),
        "files": files,
        "message": message,
        "parent": parent,
        "time": datetime.now(UTC).isoformat(timespec="microseconds"),
    }
    commit_id = hashlib.sha256(_canonical(payload)).hexdigest()
    record = {"id": commit_id, **payload}
    path = root / ".ssvc" / "commits" / f"{commit_id}.json"
    path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (root / ".ssvc" / "HEAD").write_text(f"{commit_id}\n", encoding="utf-8")
    print(f"[{_short(commit_id)}] {message}")
    return commit_id


def _resolve_commit(root: Path, prefix: str) -> dict:
    prefix = prefix.strip()
    if not prefix:
        raise SsvcError("commit id cannot be empty")
    matches = sorted(
        path.stem
        for path in (root / ".ssvc" / "commits").glob("*.json")
        if path.stem.startswith(prefix)
    )
    if not matches:
        raise SsvcError(f"unknown commit: {prefix}")
    if len(matches) > 1:
        raise SsvcError(f"ambiguous commit: {prefix}")
    return _load_commit(root, matches[0])


def _safe_path(root: Path, name: str) -> Path:
    path = Path(name)
    if path.is_absolute() or ".." in path.parts:
        raise SsvcError(f"unsafe path in commit: {name}")
    return root / path


def checkout(root: Path, commit_id: str) -> str:
    root = Path(root).resolve()
    current_id = _head_id(root)
    if current_id is None:
        raise SsvcError("no commits to check out")
    current = _load_commit(root, current_id)
    if _snapshot(root) != current["files"]:
        raise SsvcError("working tree has uncommitted markdown changes; commit first")
    target = _resolve_commit(root, commit_id)
    objects = root / ".ssvc" / "objects"
    removed = {
        name: _safe_path(root, name)
        for name in current["files"]
        if name not in target["files"]
    }
    restored = {
        name: (_safe_path(root, name), objects / digest)
        for name, digest in target["files"].items()
    }
    for path, blob in restored.values():
        if path.is_dir():
            raise SsvcError(f"cannot restore over directory: {path.relative_to(root)}")
        if not blob.is_file():
            raise SsvcError(f"missing blob: {blob.name}")
    for path in removed.values():
        if path.is_dir():
            raise SsvcError(f"cannot remove directory: {path.relative_to(root)}")
    for path in removed.values():
        path.unlink(missing_ok=True)
    for path, blob in restored.values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(blob.read_bytes())
    (root / ".ssvc" / "HEAD").write_text(f"{target['id']}\n", encoding="utf-8")
    print(f"Checked out {_short(target['id'])}: {target['message']}")
    return target["id"]


def log(root: Path) -> list[dict]:
    root = Path(root).resolve()
    head = _head_id(root)
    if head is None:
        raise SsvcError("no commits yet")
    records = [
        _load_commit(root, path.stem)
        for path in (root / ".ssvc" / "commits").glob("*.json")
    ]
    if not records:
        raise SsvcError("no commits yet")
    records.sort(key=lambda record: record["time"], reverse=True)
    for record in records:
        when = datetime.fromisoformat(record["time"]).strftime("%Y-%m-%d %H:%M:%S UTC")
        marker = " (HEAD)" if record["id"] == head else ""
        print(f"{_short(record['id'])}{marker} {when} {record['message']}")
    return records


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
