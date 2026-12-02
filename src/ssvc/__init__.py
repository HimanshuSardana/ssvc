from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MARKDOWN_SUFFIXES = (".md", ".markdown")
META_FIELDS = ("author", "user_id", "course_id", "module_id", "block_key", "action", "prompt")
SCOPE_FIELDS = ("user_id", "course_id", "module_id", "block_key")


class SsvcError(Exception):
    pass


class Store:
    def head(self, meta: dict[str, Any] | None = None) -> str | None:
        raise NotImplementedError

    def set_head(self, commit_id: str, meta: dict[str, Any] | None = None) -> None:
        raise NotImplementedError

    def put_blob(self, digest: str, data: bytes) -> None:
        raise NotImplementedError

    def get_blob(self, digest: str) -> bytes:
        raise NotImplementedError

    def put_commit(self, record: dict[str, Any]) -> None:
        raise NotImplementedError

    def get_commit(self, commit_id: str) -> dict[str, Any]:
        raise NotImplementedError

    def list_commits(
        self, module_id: str | None = None, block_key: str | None = None
    ) -> list[dict[str, Any]]:
        raise NotImplementedError


class FileStore(Store):
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()

    @property
    def repo(self) -> Path:
        return self.root / ".ssvc"

    @property
    def objects(self) -> Path:
        return self.repo / "objects"

    @property
    def commits(self) -> Path:
        return self.repo / "commits"

    @property
    def head_file(self) -> Path:
        return self.repo / "HEAD"

    def head(self, meta: dict[str, Any] | None = None) -> str | None:
        if not self.head_file.exists():
            return None
        return self.head_file.read_text(encoding="utf-8").strip() or None

    def set_head(self, commit_id: str, meta: dict[str, Any] | None = None) -> None:
        self.head_file.write_text(f"{commit_id}\n", encoding="utf-8")

    def put_blob(self, digest: str, data: bytes) -> None:
        blob = self.objects / digest
        if not blob.exists():
            blob.write_bytes(data)

    def get_blob(self, digest: str) -> bytes:
        blob = self.objects / digest
        try:
            return blob.read_bytes()
        except FileNotFoundError:
            raise SsvcError(f"unknown blob: {digest}") from None

    def put_commit(self, record: dict[str, Any]) -> None:
        path = self.commits / f"{record['id']}.json"
        path.write_text(
            json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

    def get_commit(self, commit_id: str) -> dict[str, Any]:
        path = self.commits / f"{commit_id}.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise SsvcError(f"unknown commit: {commit_id}") from None
        except json.JSONDecodeError:
            raise SsvcError(f"corrupt commit: {commit_id}") from None

    def list_commits(
        self, module_id: str | None = None, block_key: str | None = None
    ) -> list[dict[str, Any]]:
        records = [self.get_commit(path.stem) for path in self.commits.glob("*.json")]
        for field, value in (("module_id", module_id), ("block_key", block_key)):
            if value is not None:
                records = [record for record in records if record.get(field) == str(value)]
        return records


def init(path: str | Path = ".") -> Path:
    root = Path(path).resolve()
    store = FileStore(root)
    if store.repo.exists():
        raise SsvcError(f"already initialized: {store.repo}")
    store.objects.mkdir(parents=True)
    store.commits.mkdir(parents=True)
    store.head_file.write_text("", encoding="utf-8")
    print(f"Initialized empty ssvc repository in {store.repo}")
    return root


def _find_root() -> Path:
    cwd = Path.cwd().resolve()
    for candidate in (cwd, *cwd.parents):
        if (candidate / ".ssvc").is_dir():
            return candidate
    raise SsvcError("not an ssvc repository (run 'ssvc init' first)")


def _read_files(root: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for directory, subdirs, names in os.walk(root):
        subdirs[:] = sorted(name for name in subdirs if not name.startswith("."))
        for name in sorted(names):
            if name.startswith(".") or not name.endswith(MARKDOWN_SUFFIXES):
                continue
            path = Path(directory) / name
            if path.is_symlink():
                continue
            files[path.relative_to(root).as_posix()] = path.read_bytes()
    return files


def _validate_path(name: str) -> None:
    path = Path(name)
    if not name or path == Path(".") or path.is_absolute() or ".." in path.parts:
        raise SsvcError(f"unsafe path: {name}")


def _prepare_files(files: dict[str, bytes]) -> tuple[dict[str, str], dict[str, bytes]]:
    digests: dict[str, str] = {}
    blobs: dict[str, bytes] = {}
    for name, value in sorted(files.items()):
        _validate_path(name)
        if isinstance(value, str):
            data = value.encode("utf-8")
        elif isinstance(value, (bytes, bytearray, memoryview)):
            data = bytes(value)
        else:
            raise SsvcError(f"expected bytes for {name}")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            raise SsvcError(f"not UTF-8 markdown: {name}") from None
        digest = hashlib.sha256(data).hexdigest()
        digests[name] = digest
        blobs[digest] = data
    return digests, blobs


def _normalize_meta(meta: dict[str, Any] | None) -> dict[str, Any]:
    source = meta or {}
    normalized = {field: source.get(field) for field in META_FIELDS}
    for field, value in normalized.items():
        if value is not None and not isinstance(value, str):
            normalized[field] = str(value)
    if normalized["author"] is None:
        normalized["author"] = getpass.getuser()
    return normalized


def _canonical(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


def _short(commit_id: str) -> str:
    return commit_id[:12]


def commit_files(
    files: dict[str, bytes],
    message: str,
    meta: dict[str, Any] | None = None,
    *,
    store: Store | None = None,
) -> str:
    store = store or FileStore(_find_root())
    message = message.strip()
    if not message:
        raise SsvcError("commit message cannot be empty")
    prepared, blobs = _prepare_files(files)
    normalized_meta = _normalize_meta(meta)
    parent = store.head(normalized_meta)
    if parent and prepared == store.get_commit(parent)["files"]:
        raise SsvcError("nothing to commit")
    payload = {
        **normalized_meta,
        "files": prepared,
        "message": message,
        "parent": parent,
        "time": datetime.now(UTC).isoformat(timespec="microseconds"),
    }
    commit_id = hashlib.sha256(_canonical(payload)).hexdigest()
    record = {"id": commit_id, **payload}
    for digest, data in blobs.items():
        store.put_blob(digest, data)
    store.put_commit(record)
    store.set_head(commit_id, normalized_meta)
    return commit_id


def commit(root: Path, message: str) -> str:
    root = Path(root).resolve()
    commit_id = commit_files(_read_files(root), message, store=FileStore(root))
    print(f"[{_short(commit_id)}] {message}")
    return commit_id


def _resolve_commit(store: Store, prefix: str) -> dict[str, Any]:
    prefix = prefix.strip()
    if not prefix:
        raise SsvcError("commit id cannot be empty")
    matches = sorted(
        record["id"]
        for record in store.list_commits()
        if record["id"].startswith(prefix)
    )
    if not matches:
        raise SsvcError(f"unknown commit: {prefix}")
    if len(matches) > 1:
        raise SsvcError(f"ambiguous commit: {prefix}")
    return store.get_commit(matches[0])


def _safe_path(root: Path, name: str) -> Path:
    _validate_path(name)
    return root / name


def checkout(root: Path, commit_id: str) -> str:
    root = Path(root).resolve()
    store = FileStore(root)
    current_id = store.head()
    if current_id is None:
        raise SsvcError("no commits to check out")
    current = store.get_commit(current_id)
    if _prepare_files(_read_files(root))[0] != current["files"]:
        raise SsvcError("working tree has uncommitted markdown changes; commit first")
    target = _resolve_commit(store, commit_id)
    removed = {
        name: _safe_path(root, name)
        for name in current["files"]
        if name not in target["files"]
    }
    restored = {
        name: (_safe_path(root, name), digest)
        for name, digest in target["files"].items()
    }
    data = {
        name: store.get_blob(digest) for name, (_, digest) in restored.items()
    }
    for path, _ in restored.values():
        if path.is_dir():
            raise SsvcError(f"cannot restore over directory: {path.relative_to(root)}")
    for path in removed.values():
        if path.is_dir():
            raise SsvcError(f"cannot remove directory: {path.relative_to(root)}")
    for path in removed.values():
        path.unlink(missing_ok=True)
    for name, (path, _) in restored.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data[name])
    store.set_head(target["id"])
    print(f"Checked out {_short(target['id'])}: {target['message']}")
    return target["id"]


def _print_log(records: list[dict[str, Any]], head: str | None) -> list[dict[str, Any]]:
    if not records:
        raise SsvcError("no commits yet")
    records = sorted(records, key=lambda record: record["time"], reverse=True)
    for record in records:
        when = datetime.fromisoformat(record["time"]).strftime("%Y-%m-%d %H:%M:%S UTC")
        marker = " (HEAD)" if record["id"] == head else ""
        print(f"{_short(record['id'])}{marker} {when} {record['message']}")
    return records


def log(root: Path) -> list[dict[str, Any]]:
    store = FileStore(root)
    return _print_log(store.list_commits(), store.head())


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
