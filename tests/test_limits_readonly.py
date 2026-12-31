from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from conftest import findings
from testdelta.cli import main


def test_unparseable_target_is_incomplete_without_removal_claim(make_repo, audit):
    repo = make_repo({"tests/test_a.py": "def test_one():\n    assert 1 == 1\n"})
    repo.write("tests/test_a.py", "def broken(:\n    pass\n")
    code, report = audit(repo)
    assert code == 3
    assert report["status"] == "incomplete"
    assert report["complete"] is False
    assert report["findings"] == []
    [limit] = report["limitations"]
    assert limit["kind"] == "parse_error"
    assert limit["path"] == "tests/test_a.py"
    assert str(repo.root) not in json.dumps(report)


def test_invalid_pyproject_is_a_limitation_not_clear(make_repo, audit):
    base = "[tool.pytest.ini_options]\naddopts = '-q'\n"
    repo = make_repo({"pyproject.toml": base, "tests/test_a.py": "def test_a():\n    assert True\n"})
    repo.write("pyproject.toml", "[tool.pytest.ini_options\naddopts = '-q'\n")
    code, report = audit(repo)
    assert code == 3
    assert report["status"] == "incomplete"
    assert report["findings"] == []
    [limit] = report["limitations"]
    assert limit["path"] == "pyproject.toml"
    assert limit["kind"] == "config_parse_error"


def test_findings_with_a_limiting_file_still_return_one(make_repo, audit):
    repo = make_repo({"tests/test_a.py": "def test_a():\n    assert 1 == 1\n"})
    repo.delete("tests/test_a.py")
    repo.write("tests/test_broken.py", "not valid python !!!")
    code, report = audit(repo)
    assert code == 1
    assert report["status"] == "findings"
    assert report["complete"] is False
    assert findings(report, rule="TD-F002")
    assert report["limitations"][0]["path"] == "tests/test_broken.py"


def test_audit_never_executes_target_test_or_helper_module(make_repo, tmp_path, audit):
    marker = tmp_path / "EXECUTED_MARKER"
    # Either form would create the marker if this file were imported or executed.
    source = f"""from pathlib import Path\nPath({str(marker)!r}).write_text('imported')\n\ndef test_canary():\n    Path({str(marker)!r}).write_text('executed')\n    assert True\n"""
    repo = make_repo({"tests/test_canary.py": source, "tests/helper.py": source.replace("test_canary", "helper")})
    code, report = audit(repo)
    assert code == 0
    assert report["findings"] == []
    assert not marker.exists()


def test_audit_does_not_modify_files_or_git_state(make_repo, audit):
    repo = make_repo({"tests/test_a.py": "def test_a():\n    assert 1 == 1\n", "src/app.py": "VALUE = 1\n"})
    repo.write("tests/test_a.py", "def test_a():\n    assert 1 == 1\n    assert 2 == 2\n")
    before_status = repo.status()
    before = {str(path.relative_to(repo.root)): (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
              for path in repo.root.rglob("*") if path.is_file() and ".git" not in path.parts}
    code, report = audit(repo)
    assert code == 0
    after = {str(path.relative_to(repo.root)): (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
             for path in repo.root.rglob("*") if path.is_file() and ".git" not in path.parts}
    assert before == after
    assert repo.status() == before_status


def test_ignored_malformed_file_is_not_part_of_the_audit(make_repo, audit):
    repo = make_repo({".gitignore": "ignored/\n", "tests/test_a.py": "def test_a():\n    assert True\n"})
    repo.write("ignored/test_bad.py", "this is not python !!!")
    code, report = audit(repo)
    assert code == 0
    assert report["complete"] is True
    assert report["limitations"] == []


def test_pep263_encoded_source_is_supported(make_repo, audit):
    repo = make_repo({"tests/test_a.py": "def test_a():\n    assert 1 == 1\n"})
    data = "# -*- coding: latin-1 -*-\n# caf\u00e9\ndef test_a():\n    assert 1 == 1\n".encode("latin-1")
    (repo.root / "tests/test_a.py").write_bytes(data)
    code, report = audit(repo)
    assert code == 0
    assert report["complete"] is True


def test_bad_target_revision_returns_two(make_repo, capsys):
    repo = make_repo({"tests/test_a.py": "def test_a():\n    assert True\n"})
    code = main(["check", str(repo.root), "--base", "HEAD", "--target", "missing-ref"])
    assert code == 2
    assert "cannot resolve" in capsys.readouterr().err


def test_reports_do_not_embed_absolute_repository_path(make_repo, capsys):
    repo = make_repo({"tests/test_a.py": "def test_a():\n    assert True\n"})
    code = main(["check", str(repo.root), "--base", "HEAD", "--json"])
    out = capsys.readouterr().out
    assert code == 0
    assert str(repo.root) not in out
    assert json.loads(out)["target"]["kind"] == "worktree"
