# ssvc

Stupidly simple version control for Markdown. No staging, no branches.

```sh
uv sync
uv run ssvc init
uv run ssvc commit -m "describe the change"
uv run ssvc log
uv run ssvc checkout <id>
```

Each commit snapshots every UTF-8 `.md` / `.markdown` file under the repo root, excluding hidden directories. Ids accept any unique prefix; the full id is printed on commit and stored in `.ssvc/HEAD`. `log` lists newest first, marking the current commit with `HEAD`. `checkout` refuses to run with uncommitted Markdown changes and leaves non-Markdown files alone.

## Python API

Same behavior without a working tree, backed by Postgres:

```python
from ssvc import commit_files, list_versions

version_id = commit_files({"block.md": b"..."}, "rewrite answer", {"module_id": 11}, dsn="postgresql://...")
list_versions("postgresql://...", module_id=11)
```

Pass `store=` instead of `dsn=` to reuse a connection; defaults to `SSVC_DSN` or the filesystem repo. Install with `uv sync --extra postgres`. Core has no dependencies.

Each `block_key` gets its own linear chain, scoped by `user_id`, `course_id`, `module_id`, `block_key`. Committing identical content raises `SsvcError("nothing to commit")`.

## Tests

```sh
uv run pytest
```
