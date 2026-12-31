from __future__ import annotations

import re

from testdelta import __version__
from testdelta.cli import main


BASIC = """def add(a, b):\n    return a + b\n\ndef test_add():\n    assert add(2, 3) == 5\n"""


def test_clean_worktree_is_clear_and_has_stable_json(make_repo, audit):
    repo = make_repo({"tests/test_add.py": BASIC})
    code, report = audit(repo)
    assert code == 0
    assert report["schema_version"] == "2"
    assert report["status"] == "clear"
    assert report["complete"] is True
    assert report["base"]["ref"] == "HEAD"
    assert re.fullmatch(r"[0-9a-f]{40}", report["base"]["commit"])
    assert report["target"]["kind"] == "worktree"
    assert report["summary"] == {"facts": 0, "clues": 0, "limitations": 0}
    assert report["findings"] == []
    assert report["limitations"] == []
    assert report["execution"] is None
    assert "not prove" in report["status"].lower() or report["status"] == "clear"


def test_target_commit_mode(make_repo, audit):
    repo = make_repo({"tests/test_a.py": "def test_one():\n    assert 1 == 1\n"})
    base = repo._run("rev-parse", "HEAD")
    repo.write("tests/test_a.py", "def test_one():\n    assert 1 == 2\n    assert 2 == 2\n")
    repo.commit("newer")
    code, report = audit(repo, "--target", "HEAD", base=base)
    assert code == 1
    assert report["target"]["kind"] == "commit"
    assert report["target"]["label"] == "HEAD"
    assert report["target"]["commit"] != base


def test_text_output_is_concise_and_contains_rule(make_repo, capsys):
    repo = make_repo({"tests/test_a.py": "def test_one():\n    assert 1 == 1\n"})
    repo.write("tests/test_a.py", "def test_one():\n    pass\n")
    code = main(["check", str(repo.root), "--base", "HEAD"])
    out = capsys.readouterr().out
    assert code == 1
    assert "FACTS (1)" in out
    assert "CLUES (0)" in out
    assert "[TD-F003]" in out
    assert "assertion check(s) were removed" in out
    assert "cheat" not in out.lower()


def test_bad_revision_and_non_repository_are_exit_two(make_repo, tmp_path, capsys, monkeypatch):
    repo = make_repo({"tests/test_a.py": BASIC})
    assert main(["check", str(repo.root), "--base", "does-not-exist"]) == 2
    assert "error:" in capsys.readouterr().err
    plain = tmp_path / "plain"
    plain.mkdir()
    # pytest's temp directory is inside this project's own Git work tree.
    # Prevent discovery from climbing above the isolated temp directory.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    assert main(["check", str(plain), "--base", "HEAD"]) == 2
    assert "not inside a Git work tree" in capsys.readouterr().err
    assert main(["check", str(tmp_path / "missing"), "--base", "HEAD"]) == 2
    assert "does not exist" in capsys.readouterr().err


def test_version_flag(capsys):
    try:
        main(["--version"])
    except SystemExit as exc:
        assert exc.code == 0
    assert __version__ in capsys.readouterr().out
