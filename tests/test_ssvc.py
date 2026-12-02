import json

import pytest

import ssvc
from ssvc import (
    PostgresStore,
    SsvcError,
    checkout,
    commit,
    commit_files,
    get_version,
    hash_bytes,
    init,
    list_versions,
    log,
    log_versions,
    main,
)


class MemoryStore:
    def __init__(self):
        self.blobs = {}
        self.commits = {}
        self.heads = {}

    def _scope(self, meta):
        return tuple(
            str(meta.get(field)) if meta.get(field) is not None else None
            for field in ("user_id", "course_id", "module_id", "block_key")
        )

    def head(self, meta=None):
        return self.heads.get(self._scope(meta or {}))

    def set_head(self, commit_id, meta=None):
        self.heads[self._scope(meta or {})] = commit_id

    def put_blob(self, digest, data):
        self.blobs.setdefault(digest, bytes(data))

    def get_blob(self, digest):
        return self.blobs[digest]

    def put_commit(self, record):
        self.commits[record["id"]] = dict(record)

    def get_commit(self, commit_id):
        try:
            return self.commits[commit_id]
        except KeyError:
            raise SsvcError(f"unknown commit: {commit_id}") from None

    def list_commits(self, module_id=None, block_key=None):
        records = list(self.commits.values())
        for field, value in (("module_id", module_id), ("block_key", block_key)):
            if value is not None:
                records = [record for record in records if record.get(field) == str(value)]
        return sorted(records, key=lambda record: record["time"], reverse=True)


def test_init_creates_repository_and_rejects_reinit(tmp_path):
    root = tmp_path / "project"

    assert init(root) == root
    assert (root / ".ssvc" / "objects").is_dir()
    assert (root / ".ssvc" / "commits").is_dir()
    assert (root / ".ssvc" / "HEAD").read_text() == ""

    with pytest.raises(SsvcError, match="already initialized"):
        init(root)


def test_commit_snapshots_markdown_and_checkout_restores(tmp_path):
    root = tmp_path / "project"
    init(root)
    (root / "README.md").write_text("# first", encoding="utf-8")
    (root / "nested").mkdir()
    (root / "nested" / "page.markdown").write_text("page", encoding="utf-8")
    (root / "image.png").write_bytes(b"\x89PNG")

    first = commit(root, "first")
    record = json.loads((root / ".ssvc" / "commits" / f"{first}.json").read_text())
    index = json.loads((root / ".ssvc" / "index.json").read_text())
    assert index["README.md"]["digest"] == record["files"]["README.md"]
    assert index["nested/page.markdown"]["digest"] == record["files"]["nested/page.markdown"]
    assert record["parent"] is None
    assert record["files"] == {
        "README.md": hash_bytes(b"# first"),
        "nested/page.markdown": hash_bytes(b"page"),
    }
    assert (root / ".ssvc" / "objects" / record["files"]["README.md"]).read_bytes() == b"# first"

    with pytest.raises(SsvcError, match="nothing to commit"):
        commit(root, "again")

    (root / "README.md").write_text("# second", encoding="utf-8")
    (root / "later.md").write_text("later", encoding="utf-8")
    second = commit(root, "second")
    assert json.loads((root / ".ssvc" / "commits" / f"{second}.json").read_text())["parent"] == first
    unchanged_mtime = (root / "nested" / "page.markdown").stat().st_mtime_ns

    checkout(root, first[:8])
    assert (root / "README.md").read_text() == "# first"
    assert (root / "nested" / "page.markdown").read_text() == "page"
    assert not (root / "later.md").exists()
    assert (root / "nested" / "page.markdown").stat().st_mtime_ns == unchanged_mtime
    assert (root / "image.png").read_bytes() == b"\x89PNG"
    assert (root / ".ssvc" / "HEAD").read_text().strip() == first
    assert set(json.loads((root / ".ssvc" / "index.json").read_text())) == set(
        record["files"]
    )

    (root / "README.md").write_text("dirty", encoding="utf-8")
    with pytest.raises(SsvcError, match="uncommitted"):
        checkout(root, second)

    (root / "README.md").write_text("# first", encoding="utf-8")
    checkout(root, second[:8])
    assert (root / "README.md").read_text() == "# second"
    assert (root / "later.md").read_text() == "later"
    assert (root / ".ssvc" / "HEAD").read_text().strip() == second


def test_cli_dispatches_commands(tmp_path, monkeypatch, capsys):
    root = tmp_path / "project"
    assert main(["init", str(root)]) == 0
    monkeypatch.chdir(root)

    (root / "a.md").write_text("a", encoding="utf-8")
    assert main(["commit", "-m", "cli commit"]) == 0
    first = (root / ".ssvc" / "HEAD").read_text().strip()

    (root / "a.md").write_text("changed", encoding="utf-8")
    assert main(["commit", "-m", "second"]) == 0
    assert main(["checkout", first[:8]]) == 0
    assert (root / "a.md").read_text() == "a"

    assert main(["checkout", "deadbeef"]) == 1
    assert "unknown commit: deadbeef" in capsys.readouterr().err


def test_checkout_falls_back_without_index(tmp_path):
    root = tmp_path / "project"
    init(root)
    (root / "a.md").write_text("one", encoding="utf-8")
    first = commit(root, "first")
    (root / "a.md").write_text("two", encoding="utf-8")
    commit(root, "second")
    (root / ".ssvc" / "index.json").unlink()

    checkout(root, first[:8])
    assert (root / "a.md").read_text() == "one"
    assert (root / ".ssvc" / "index.json").exists()


def test_log_lists_all_commits_newest_first(tmp_path, capsys):
    root = tmp_path / "project"
    init(root)
    with pytest.raises(SsvcError, match="no commits yet"):
        log(root)

    (root / "a.md").write_text("a", encoding="utf-8")
    first = commit(root, "first")
    (root / "a.md").write_text("b", encoding="utf-8")
    second = commit(root, "second")
    capsys.readouterr()

    records = log(root)
    assert [record["id"] for record in records] == [second, first]
    out = capsys.readouterr().out
    assert out.index(second[:12]) < out.index(first[:12])
    assert f"{second[:12]} (HEAD)" in out

    checkout(root, first[:8])
    capsys.readouterr()
    log(root)
    out = capsys.readouterr().out
    assert f"{first[:12]} (HEAD)" in out
    assert second[:12] in out


def test_commit_files_keeps_parent_chain_per_block_key():
    store = MemoryStore()
    meta = {
        "user_id": 3,
        "course_id": 9,
        "module_id": 7,
        "block_key": "intro-1",
        "action": "rewrite",
        "prompt": "make it clearer",
    }

    first = ssvc.commit_files({"block.md": b"# one"}, "first", meta, store=store)
    assert store.commits[first]["parent"] is None
    assert store.commits[first]["module_id"] == "7"
    assert store.commits[first]["block_key"] == "intro-1"
    assert store.blobs[hash_bytes(b"# one")] == b"# one"

    with pytest.raises(SsvcError, match="nothing to commit"):
        ssvc.commit_files({"block.md": b"# one"}, "again", meta, store=store)

    second = ssvc.commit_files({"block.md": b"# two"}, "second", meta, store=store)
    other = ssvc.commit_files(
        {"block.md": b"# other"},
        "other",
        {**meta, "block_key": "intro-2"},
        store=store,
    )
    third = ssvc.commit_files({"block.md": b"# three"}, "third", meta, store=store)

    assert store.commits[second]["parent"] == first
    assert store.commits[third]["parent"] == second
    assert store.commits[other]["parent"] is None


def test_db_version_helpers_newest_first(monkeypatch, capsys):
    store = MemoryStore()
    meta = {"module_id": "m1", "block_key": "b1"}
    first = commit_files({"block.md": b"a"}, "first", meta, store=store)
    second = commit_files({"block.md": b"b"}, "second", meta, store=store)
    third = commit_files({"block.md": b"c"}, "third", meta, store=store)
    monkeypatch.setattr(ssvc, "PostgresStore", lambda dsn: store)

    versions = list_versions("dsn", module_id="m1", block_key="b1")
    assert [record["id"] for record in versions] == [third, second, first]
    assert get_version("dsn", first)["message"] == "first"

    records = log_versions("dsn", module_id="m1", block_key="b1")
    out = capsys.readouterr().out
    assert records == versions
    assert out.index("third") < out.index("second") < out.index("first")
    assert f"{third[:12]} (HEAD)" in out


def test_postgres_store_schema_and_parameterized_queries(monkeypatch):
    ssvc._SCHEMA_READY.clear()
    executed = []

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql, params=None):
            executed.append((sql, params))
            return self

        def fetchone(self):
            return None

        def fetchall(self):
            return []

    monkeypatch.setattr(ssvc, "_connect", lambda dsn: FakeConnection())
    store = PostgresStore("dsn")
    schema_sql = [sql for sql, _ in executed]
    assert any("CREATE TABLE IF NOT EXISTS ssvc_blobs" in sql for sql in schema_sql)
    assert any("CREATE TABLE IF NOT EXISTS ssvc_commits" in sql for sql in schema_sql)
    assert any(
        "CREATE INDEX IF NOT EXISTS" in sql and "module_id, block_key, time DESC" in sql
        for sql in schema_sql
    )
    assert any("ADD COLUMN IF NOT EXISTS block_key TEXT" in sql for sql in schema_sql)

    store.put_blob("abc", b"hello")
    sql, params = executed[-1]
    assert "INSERT INTO ssvc_blobs" in sql
    assert params == ("abc", b"hello")

    record = {
        "id": "c1",
        "parent": None,
        "author": "himanshu",
        "user_id": None,
        "course_id": None,
        "module_id": None,
        "block_key": "b1",
        "action": "rewrite",
        "prompt": "p",
        "message": "first",
        "time": "2026-01-01T00:00:00+00:00",
        "files": {"block.md": "abc"},
    }
    store.put_commit(record)
    sql, params = executed[-1]
    assert "%(files)s::jsonb" in sql
    assert params["id"] == "c1"
    assert params["block_key"] == "b1"
    assert params["files"] == json.dumps({"block.md": "abc"})

    store.head({"block_key": "b1"})
    sql, params = executed[-1]
    assert "block_key = %s" in sql
    assert params == ["b1"]


def test_schema_initialization_is_cached_per_dsn(monkeypatch):
    ssvc._SCHEMA_READY.clear()
    calls = []

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql, params=None):
            return self

    monkeypatch.setattr(ssvc, "_connect", lambda dsn: calls.append(dsn) or FakeConnection())
    PostgresStore("dsn-a")
    PostgresStore("dsn-a")
    assert calls == ["dsn-a"]

    ssvc.ensure_schema("dsn-a", force=True)
    assert calls == ["dsn-a", "dsn-a"]
    ssvc._SCHEMA_READY.clear()


def test_postgres_store_reuses_shared_connection(monkeypatch):
    opened = []

    class FakeConnection:
        def __init__(self):
            self.executed = []

        def execute(self, sql, params=None):
            self.executed.append((sql, params))
            return self

        def fetchone(self):
            return None

    monkeypatch.setattr(ssvc, "_connect", lambda dsn: opened.append(dsn) or FakeConnection())
    shared = FakeConnection()
    store = PostgresStore("dsn-shared", connection=shared, schema=False)

    store.head({"block_key": "b1"})
    assert opened == []
    assert any("SELECT id FROM ssvc_commits" in sql for sql, _ in shared.executed)
