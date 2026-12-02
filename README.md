# ssvc

Stupidly simple version control for Markdown content. No staging area, no branches, no binary files.

## Install

```sh
uv sync
uv run ssvc --help
```

## Usage

```sh
uv run ssvc init
# write .md or .markdown files
uv run ssvc commit -m "describe the change"
uv run ssvc log
uv run ssvc checkout <commit-id>
```

Commit ids can be abbreviated to any unique prefix. The id of each new commit is printed when it is created and stored in `.ssvc/HEAD`. `log` lists all commits newest first and marks the current one with `HEAD`.

Each commit snapshots every UTF-8 `.md` or `.markdown` file below the repository root, excluding hidden directories. Non-Markdown files are ignored. `checkout` restores a commit's Markdown files, removes Markdown files added since that commit, and leaves non-Markdown files alone. It refuses to run when the working tree has uncommitted Markdown changes.

Repository data lives in `.ssvc/`.

## Python API

The filesystem CLI above is unchanged. Content can also be committed directly, without a working tree:

```python
from ssvc import PostgresStore, commit_files, get_version, list_versions, log_versions

DATABASE_URL = "postgresql://..."

version_id = commit_files(
    {"block.md": answer.encode("utf-8")},
    "rewrite answer",
    {
        "author": "uptrail",
        "user_id": 42,
        "course_id": 7,
        "module_id": 11,
        "block_key": "intro:p3",
        "action": "rewrite",
        "prompt": "Explain this more simply",
    },
    dsn=DATABASE_URL,
)

versions = list_versions(DATABASE_URL, module_id=11, block_key="intro:p3")
version = get_version(DATABASE_URL, version_id)
log_versions(DATABASE_URL, module_id=11, block_key="intro:p3")
```

Pass `store=PostgresStore(DATABASE_URL)` instead of `dsn=...` when you want to construct the store yourself. `PostgresStore(dsn, connection=existing_conn)` reuses a connection instead of opening one per operation, and `list_versions`, `get_version`, and `log_versions` accept the same `store=` argument. Schema creation is cached per DSN; call `ensure_schema(DATABASE_URL)` once at app startup if you want it explicit. With neither `store` nor `dsn`, `SSVC_DSN` is used if set; otherwise the current filesystem repo is used. Install the optional driver with `uv sync --extra postgres`; the core package has no dependencies.

Files are validated as UTF-8 and content-addressed by `hash_bytes()`, which returns `blake2b-` plus a 128-bit BLAKE2b digest. Existing `sha256`-named blobs remain readable. Commit ids are `sha256` of the canonical payload, now including `author`, `user_id`, `course_id`, `module_id`, `block_key`, `action`, and `prompt`. `author` defaults to the OS user; the other meta fields default to `None`. The parent is the newest commit in the same scope (`user_id`, `course_id`, `module_id`, `block_key`), giving each `block_key` a linear chain. Committing content identical to that parent raises `SsvcError("nothing to commit")`. `list_versions` and `log_versions` return newest first; `log_versions` prints the same shape as `ssvc log`, marking the newest version in the filtered set with `HEAD`.

## Postgres schema

`PostgresStore(dsn)` creates the schema on construction. Re-running it is safe: `CREATE TABLE IF NOT EXISTS`, `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`, and `CREATE INDEX IF NOT EXISTS` are used throughout, and all queries are parameterized.

```sql
CREATE TABLE IF NOT EXISTS ssvc_blobs (
    digest TEXT PRIMARY KEY,
    bytes BYTEA NOT NULL
);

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
);

CREATE INDEX IF NOT EXISTS ssvc_commits_module_block_time_idx
    ON ssvc_commits (module_id, block_key, time DESC);
```

Each `files` value is a `{path: digest}` map pointing into `ssvc_blobs`.
