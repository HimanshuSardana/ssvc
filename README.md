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
