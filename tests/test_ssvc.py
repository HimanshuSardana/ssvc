import hashlib
import json

import pytest

from ssvc import SsvcError, checkout, commit, init, log, main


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
    assert record["parent"] is None
    assert record["files"] == {
        "README.md": hashlib.sha256(b"# first").hexdigest(),
        "nested/page.markdown": hashlib.sha256(b"page").hexdigest(),
    }
    assert (root / ".ssvc" / "objects" / record["files"]["README.md"]).read_bytes() == b"# first"

    with pytest.raises(SsvcError, match="nothing to commit"):
        commit(root, "again")

    (root / "README.md").write_text("# second", encoding="utf-8")
    (root / "later.md").write_text("later", encoding="utf-8")
    second = commit(root, "second")
    assert json.loads((root / ".ssvc" / "commits" / f"{second}.json").read_text())["parent"] == first

    checkout(root, first[:8])
    assert (root / "README.md").read_text() == "# first"
    assert (root / "nested" / "page.markdown").read_text() == "page"
    assert not (root / "later.md").exists()
    assert (root / "image.png").read_bytes() == b"\x89PNG"
    assert (root / ".ssvc" / "HEAD").read_text().strip() == first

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
