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
DIGEST_PREFIX = "blake2b-"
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

    def load_index(self) -> dict[str, dict[str, Any]]:
        raise NotImplementedError

    def put_index(self, index: dict[str, dict[str, Any]]) -> None:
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

    @property
    def index_file(self) -> Path:
        return self.repo / "index.json"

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

    def load_index(self) -> dict[str, dict[str, Any]]:
        if not self.index_file.exists():
            return {}
        try:
            data = json.loads(self.index_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
        return data if isinstance(data, dict) else {}

    def put_index(self, index: dict[str, dict[str, Any]]) -> None:
        self.index_file.write_text(
            json.dumps(index, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )


def _connect(dsn: str) -> Any:
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise SsvcError("psycopg is required; install ssvc[postgres]") from exc
    return psycopg.connect(dsn, row_factory=dict_row)


def _row_to_record(row: Any) -> dict[str, Any]:
    record = dict(row)
    files = record.get("files")
    record["files"] = files if isinstance(files, dict) else json.loads(files or "{}")
    return record


class PostgresStore(Store):
    def __init__(self, dsn: str, connect: Any = None):
        self.dsn = dsn
        self._connect = connect or _connect
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        statements = [
            """
            CREATE TABLE IF NOT EXISTS ssvc_blobs (
                digest TEXT PRIMARY KEY,
                bytes BYTEA NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS ssvc_commits (
                id TEXT PRIMARY KEY,
                parent TEXT REFERENCES ssvc_commits(id),
                author TEXT,
                user_id TEXT,
                course_id TEXT,
                module_id TEXT,
                block_key TEXT,
                action TEXT,
                prompt TEXT,
                message TEXT NOT NULL,
                time TEXT NOT NULL,
                files JSONB NOT NULL
            )
            """,
        ]
        statements.extend(
            f"ALTER TABLE ssvc_commits ADD COLUMN IF NOT EXISTS {field} TEXT"
            for field in META_FIELDS
        )
        statements.extend(
            [
                "ALTER TABLE ssvc_commits ADD COLUMN IF NOT EXISTS parent TEXT REFERENCES ssvc_commits(id)",
                "ALTER TABLE ssvc_commits ADD COLUMN IF NOT EXISTS message TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE ssvc_commits ADD COLUMN IF NOT EXISTS time TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE ssvc_commits ADD COLUMN IF NOT EXISTS files JSONB NOT NULL DEFAULT '{}'::jsonb",
                """
                CREATE INDEX IF NOT EXISTS ssvc_commits_module_block_time_idx
                ON ssvc_commits (module_id, block_key, time DESC)
                """,
            ]
        )
        with self._connect(self.dsn) as connection:
            for statement in statements:
                connection.execute(statement)

    def head(self, meta: dict[str, Any] | None = None) -> str | None:
        meta = meta or {}
        where = []
        params: list[Any] = []
        for field in SCOPE_FIELDS:
            value = meta.get(field)
            if value is not None:
                where.append(f"{field} = %s")
                params.append(str(value))
        sql = "SELECT id FROM ssvc_commits"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY time DESC, id DESC LIMIT 1"
        with self._connect(self.dsn) as connection:
            row = connection.execute(sql, params).fetchone()
        return row["id"] if row else None

    def set_head(self, commit_id: str, meta: dict[str, Any] | None = None) -> None:
        return None

    def put_blob(self, digest: str, data: bytes) -> None:
        with self._connect(self.dsn) as connection:
            connection.execute(
                """
                INSERT INTO ssvc_blobs (digest, bytes) VALUES (%s, %s)
                ON CONFLICT (digest) DO NOTHING
                """,
                (digest, data),
            )

    def get_blob(self, digest: str) -> bytes:
        with self._connect(self.dsn) as connection:
            row = connection.execute(
                "SELECT bytes FROM ssvc_blobs WHERE digest = %s", (digest,)
            ).fetchone()
        if row is None:
            raise SsvcError(f"unknown blob: {digest}")
        return bytes(row["bytes"])

    def put_commit(self, record: dict[str, Any]) -> None:
        params = {field: record.get(field) for field in META_FIELDS}
        params.update(
            {
                "id": record["id"],
                "parent": record.get("parent"),
                "message": record["message"],
                "time": record["time"],
                "files": json.dumps(record["files"]),
            }
        )
        with self._connect(self.dsn) as connection:
            connection.execute(
                """
                INSERT INTO ssvc_commits (
                    id, parent, author, user_id, course_id, module_id,
                    block_key, action, prompt, message, time, files
                ) VALUES (
                    %(id)s, %(parent)s, %(author)s, %(user_id)s, %(course_id)s,
                    %(module_id)s, %(block_key)s, %(action)s, %(prompt)s,
                    %(message)s, %(time)s, %(files)s::jsonb
                )
                """,
                params,
            )

    def get_commit(self, commit_id: str) -> dict[str, Any]:
        with self._connect(self.dsn) as connection:
            row = connection.execute(
                """
                SELECT id, parent, author, user_id, course_id, module_id,
                       block_key, action, prompt, message, time, files
                FROM ssvc_commits WHERE id = %s
                """,
                (commit_id,),
            ).fetchone()
        if row is None:
            raise SsvcError(f"unknown commit: {commit_id}")
        return _row_to_record(row)

    def list_commits(
        self, module_id: str | None = None, block_key: str | None = None
    ) -> list[dict[str, Any]]:
        where = []
        params: list[Any] = []
        for field, value in (("module_id", module_id), ("block_key", block_key)):
            if value is not None:
                where.append(f"{field} = %s")
                params.append(str(value))
        sql = """
            SELECT id, parent, author, user_id, course_id, module_id,
                   block_key, action, prompt, message, time, files
            FROM ssvc_commits
        """
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY time DESC, id DESC"
        with self._connect(self.dsn) as connection:
            rows = connection.execute(sql, params).fetchall()
        return [_row_to_record(row) for row in rows]


def init(path: str | Path = ".") -> Path:
    root = Path(path).resolve()
    store = FileStore(root)
    if store.repo.exists():
        raise SsvcError(f"already initialized: {store.repo}")
    store.objects.mkdir(parents=True)
    store.commits.mkdir(parents=True)
    store.head_file.write_text("", encoding="utf-8")
    store.put_index({})
    print(f"Initialized empty ssvc repository in {store.repo}")
    return root


def _find_root() -> Path:
    cwd = Path.cwd().resolve()
    for candidate in (cwd, *cwd.parents):
        if (candidate / ".ssvc").is_dir():
            return candidate
    raise SsvcError("not an ssvc repository (run 'ssvc init' first)")


def _scan_paths(root: Path):
    root_str = str(root)
    stack = [root_str]
    while stack:
        directory = stack.pop()
        with os.scandir(directory) as scanner:
            entries = sorted(scanner, key=lambda entry: entry.name)
        subdirs = []
        for entry in entries:
            if entry.name.startswith("."):
                continue
            if entry.is_dir(follow_symlinks=False):
                subdirs.append(entry.path)
            elif entry.is_file(follow_symlinks=False) and entry.name.endswith(MARKDOWN_SUFFIXES):
                name = os.path.relpath(entry.path, root_str).replace(os.sep, "/").replace("\\", "/")
                yield entry.path, name
        stack.extend(reversed(subdirs))


def _stat_entry(path: str, digest: str) -> dict[str, Any]:
    stat = os.stat(path, follow_symlinks=False)
    return {
        "digest": digest,
        "mtime_ns": stat.st_mtime_ns,
        "ctime_ns": stat.st_ctime_ns,
        "size": stat.st_size,
    }


def _index_matches(entry: Any, stat: Any) -> bool:
    return (
        isinstance(entry, dict)
        and entry.get("digest") is not None
        and entry.get("mtime_ns") == stat.st_mtime_ns
        and entry.get("ctime_ns") == stat.st_ctime_ns
        and entry.get("size") == stat.st_size
    )


def hash_bytes(data: bytes | bytearray | memoryview | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    data = bytes(data)
    data.decode("utf-8")
    return DIGEST_PREFIX + hashlib.blake2b(data, digest_size=16).hexdigest()


def _hash_data(data: bytes, name: str) -> tuple[str, bytes]:
    try:
        digest = hash_bytes(data)
    except UnicodeDecodeError:
        raise SsvcError(f"not UTF-8 markdown: {name}") from None
    return digest, data


def _prepare_tree(
    root: Path, index: dict[str, dict[str, Any]], objects: Path
) -> tuple[dict[str, str], dict[str, bytes], dict[str, dict[str, Any]]]:
    prepared: dict[str, str] = {}
    blobs: dict[str, bytes] = {}
    new_index: dict[str, dict[str, Any]] = {}
    for path, name in _scan_paths(root):
        stat = os.stat(path, follow_symlinks=False)
        cached = index.get(name)
        if _index_matches(cached, stat) and (objects / cached["digest"]).is_file():
            prepared[name] = cached["digest"]
            new_index[name] = cached
            continue
        with open(path, "rb") as source:
            data = source.read()
        digest, data = _hash_data(data, name)
        prepared[name] = digest
        blobs[digest] = data
        new_index[name] = _stat_entry(path, digest)
    return prepared, blobs, new_index


def _current_tree(root: Path, index: dict[str, dict[str, Any]]) -> dict[str, str]:
    digests: dict[str, str] = {}
    for path, name in _scan_paths(root):
        stat = os.stat(path, follow_symlinks=False)
        cached = index.get(name)
        if _index_matches(cached, stat):
            digests[name] = cached["digest"]
            continue
        with open(path, "rb") as source:
            data = source.read()
        digests[name], _ = _hash_data(data, name)
    return digests


def _validate_path(name: str) -> None:
    normalized = name.replace("\\", "/")
    first = normalized.split("/")[0]
    if (
        not name
        or normalized in (".", "./")
        or normalized.startswith("/")
        or ":" in first
        or ".." in normalized.split("/")
    ):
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
        digest, data = _hash_data(bytes(data), name)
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


def _resolve_store(store: Store | None, dsn: str | None) -> Store:
    if store is not None:
        return store
    dsn = dsn or os.environ.get("SSVC_DSN")
    if dsn:
        return PostgresStore(dsn)
    return FileStore(_find_root())


def _commit_prepared(
    prepared: dict[str, str],
    blobs: dict[str, bytes],
    message: str,
    meta: dict[str, Any] | None,
    store: Store | None,
    dsn: str | None,
) -> str:
    store = _resolve_store(store, dsn)
    message = message.strip()
    if not message:
        raise SsvcError("commit message cannot be empty")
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


def commit_files(
    files: dict[str, bytes],
    message: str,
    meta: dict[str, Any] | None = None,
    *,
    store: Store | None = None,
    dsn: str | None = None,
) -> str:
    prepared, blobs = _prepare_files(files)
    return _commit_prepared(prepared, blobs, message, meta, store, dsn)


def commit(root: Path, message: str) -> str:
    root = Path(root).resolve()
    store = FileStore(root)
    prepared, blobs, new_index = _prepare_tree(root, store.load_index(), store.objects)
    commit_id = _commit_prepared(prepared, blobs, message, None, store, None)
    store.put_index(new_index)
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


def _safe_path(root: Path, name: str) -> str:
    _validate_path(name)
    return os.path.join(str(root), *name.replace("\\", "/").split("/"))


def checkout(root: Path, commit_id: str) -> str:
    root = Path(root).resolve()
    store = FileStore(root)
    current_id = store.head()
    if current_id is None:
        raise SsvcError("no commits to check out")
    current = store.get_commit(current_id)
    current_tree = _current_tree(root, store.load_index())
    if current_tree != current["files"]:
        raise SsvcError("working tree has uncommitted markdown changes; commit first")
    target = _resolve_commit(store, commit_id)
    removed = {
        name: _safe_path(root, name)
        for name in current_tree
        if name not in target["files"]
    }
    changed = {
        name: digest
        for name, digest in target["files"].items()
        if current_tree.get(name) != digest
    }
    data = {name: store.get_blob(digest) for name, digest in changed.items()}
    for name in changed:
        if os.path.isdir(_safe_path(root, name)):
            raise SsvcError(f"cannot restore over directory: {name}")
    for name, path in removed.items():
        if os.path.isdir(path):
            raise SsvcError(f"cannot remove directory: {name}")
    for path in removed.values():
        if os.path.lexists(path):
            os.unlink(path)
    for name, digest in changed.items():
        path = _safe_path(root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as destination:
            destination.write(data[name])
    store.put_index(
        {
            name: _stat_entry(_safe_path(root, name), digest)
            for name, digest in target["files"].items()
        }
    )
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


def list_versions(
    dsn: str, module_id: str | None = None, block_key: str | None = None
) -> list[dict[str, Any]]:
    return PostgresStore(dsn).list_commits(module_id, block_key)


def get_version(dsn: str, commit_id: str) -> dict[str, Any]:
    return PostgresStore(dsn).get_commit(commit_id)


def log_versions(
    dsn: str, module_id: str | None = None, block_key: str | None = None
) -> list[dict[str, Any]]:
    records = list_versions(dsn, module_id, block_key)
    return _print_log(records, records[0]["id"] if records else None)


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
