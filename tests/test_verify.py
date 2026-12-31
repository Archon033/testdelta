from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from conftest import findings
from testdelta.cli import main
from testdelta.receipts import body_digest


PASSING = """def add(a, b):\n    return a + b\n\ndef test_add():\n    assert add(2, 3) == 5\n\ndef test_multiply():\n    assert 3 * 4 == 12\n"""


def _verify(capsys, repo, *pytest_args: str, base: str = "HEAD", save: Path | None = None, json_mode: bool = True):
    argv = ["verify", "--repo", str(repo.root), "--base", base]
    if save is not None:
        argv += ["--save-receipt", str(save)]
    if json_mode:
        argv += ["--json"]
    argv += ["--", sys.executable, "-m", "pytest", *pytest_args]
    code = main(argv)
    captured = capsys.readouterr()
    report = json.loads(captured.out) if json_mode and captured.out.strip().startswith("{") else None
    return code, report, captured


def _check_receipt(capsys, repo, receipt: Path, *, base: str = "HEAD"):
    code = main(["check", str(repo.root), "--base", base, "--receipt", str(receipt), "--json"])
    captured = capsys.readouterr()
    return code, json.loads(captured.out)


def test_real_pytest_pass_produces_valid_receipt_and_check_round_trip(make_repo, tmp_path, capsys):
    repo = make_repo({"tests/test_math.py": PASSING})
    receipt = tmp_path / "outside-receipt.json"
    code, report, captured = _verify(capsys, repo, "-q", save=receipt)
    assert code == 0
    assert report["schema_version"] == "2"
    assert report["status"] == "clear" and report["complete"] is True
    assert report["findings"] == [] and report["execution"]["ok"] is True
    execution = report["execution"]
    assert execution["verdict"] == "passed_with_evidence"
    assert execution["runner"]["name"] == "pytest" and execution["runner"]["version"]
    assert execution["exit_code"] == 0
    assert execution["counts"] == {"collected": 2, "passed": 2, "failed": 0, "skipped": 0, "xfailed": 0, "xpassed": 0, "errors": 0}
    assert execution["base_matches"] is True and execution["source_matches_target"] is True and execution["source_stable_during_run"] is True
    assert execution["issues"] == []
    assert str(repo.root) not in captured.out and sys.executable not in captured.out
    assert "[100%]" in captured.err  # pytest stdout is routed to stderr in JSON mode
    assert repo.status() == ""

    saved_raw = receipt.read_text(encoding="utf-8")
    saved = json.loads(saved_raw)
    assert saved["receipt_sha256"] == body_digest(saved["receipt"])
    assert saved["receipt"]["base_commit"] == repo._run("rev-parse", "HEAD")
    assert str(repo.root) not in saved_raw and sys.executable not in saved_raw
    assert saved["receipt"]["counts"]["passed"] == 2

    checked_code, checked = _check_receipt(capsys, repo, receipt)
    assert checked_code == 0
    assert checked["execution"]["verdict"] == "passed_with_evidence"
    assert checked["execution"]["receipt_sha256"] == saved["receipt_sha256"]
    assert checked["execution"]["counts"] == execution["counts"]


def test_failing_test_is_real_evidence_not_a_clean_pass(make_repo, tmp_path, capsys):
    repo = make_repo({"tests/test_bad.py": "def test_ok():\n    assert 1 == 1\n\ndef test_broken():\n    assert 1 == 2\n"})
    receipt = tmp_path / "failed.json"
    code, report, _ = _verify(capsys, repo, "-q", save=receipt)
    assert code == 1 and report["findings"] == []
    assert report["status"] == "execution_review"
    execution = report["execution"]
    assert execution["ok"] is False and execution["verdict"] == "tests_failed"
    assert execution["counts"]["passed"] == 1 and execution["counts"]["failed"] == 1
    assert execution["exit_code"] == 1 and "tests_failed" in {item["code"] for item in execution["issues"]}
    assert receipt.exists()
    checked_code, checked = _check_receipt(capsys, repo, receipt)
    assert checked_code == 1 and checked["execution"]["verdict"] == "tests_failed"


def test_collection_error_is_reported_as_test_error(make_repo, tmp_path, capsys):
    repo = make_repo({"tests/test_missing_import.py": "import not_installed_anywhere_xyz\n\ndef test_x():\n    assert True\n"})
    code, report, _ = _verify(capsys, repo, "-q", save=tmp_path / "error.json")
    assert code == 1
    assert report["execution"]["ok"] is False and report["execution"]["verdict"] == "test_errors"
    assert report["execution"]["counts"]["errors"] >= 1
    assert "test_errors" in {item["code"] for item in report["execution"]["issues"]}


def test_all_skipped_is_no_passing_evidence(make_repo, tmp_path, capsys):
    repo = make_repo({"tests/test_skip.py": "import pytest\n\n@pytest.mark.skip(reason='later')\ndef test_skipped():\n    assert True\n"})
    code, report, _ = _verify(capsys, repo, save=tmp_path / "skip.json")
    assert code == 1 and report["findings"] == []
    assert report["execution"]["verdict"] == "no_tests_executed"
    assert report["execution"]["counts"]["skipped"] == 1 and report["execution"]["counts"]["passed"] == 0


def test_xfail_and_xpass_counts_need_a_real_passing_test(make_repo, tmp_path, capsys):
    source = """import pytest\n\n@pytest.mark.xfail\ndef test_expected_failure():\n    assert False\n\n@pytest.mark.xfail\ndef test_unexpected_pass():\n    assert True\n\ndef test_real_pass():\n    assert 2 + 2 == 4\n"""
    repo = make_repo({"tests/test_outcomes.py": source})
    code, report, _ = _verify(capsys, repo, save=tmp_path / "mixed.json")
    assert code == 0
    counts = report["execution"]["counts"]
    assert counts["passed"] == 1 and counts["xfailed"] == 1 and counts["xpassed"] == 1 and counts["failed"] == 0
    assert report["execution"]["verdict"] == "passed_with_evidence"


def test_only_xfail_is_not_passing_evidence(make_repo, tmp_path, capsys):
    repo = make_repo({"tests/test_xfail.py": "import pytest\n\n@pytest.mark.xfail\ndef test_expected_failure():\n    assert False\n"})
    code, report, _ = _verify(capsys, repo, save=tmp_path / "only-xfail.json")
    assert code == 1
    assert report["execution"]["verdict"] == "no_tests_executed"
    assert report["execution"]["counts"]["xfailed"] == 1 and report["execution"]["counts"]["passed"] == 0


def test_receipt_becomes_stale_after_source_edit(make_repo, tmp_path, capsys):
    repo = make_repo({"tests/test_math.py": PASSING})
    receipt = tmp_path / "pass.json"
    assert _verify(capsys, repo, "-q", save=receipt)[0] == 0
    repo.write("tests/test_math.py", PASSING + "\n# changed after the test run\n")
    code, report = _check_receipt(capsys, repo, receipt)
    assert code == 1 and report["findings"] == []
    execution = report["execution"]
    assert execution["verdict"] == "receipt_source_stale" and execution["ok"] is False
    assert execution["source_matches_target"] is False and execution["base_matches"] is True
    assert "receipt_source_stale" in {item["code"] for item in execution["issues"]}


def test_receipt_for_other_baseline_is_rejected_even_with_same_tree(make_repo, tmp_path, capsys):
    repo = make_repo({"tests/test_math.py": PASSING})
    receipt = tmp_path / "base.json"
    assert _verify(capsys, repo, save=receipt)[0] == 0
    repo._run("commit", "--allow-empty", "-m", "new baseline only")
    code, report = _check_receipt(capsys, repo, receipt)
    assert code == 1
    execution = report["execution"]
    assert execution["verdict"] == "receipt_base_mismatch"
    assert execution["base_matches"] is False and execution["source_matches_target"] is True


def test_modified_receipt_is_corrupt(make_repo, tmp_path, capsys):
    repo = make_repo({"tests/test_math.py": PASSING})
    receipt = tmp_path / "edit.json"
    assert _verify(capsys, repo, save=receipt)[0] == 0
    envelope = json.loads(receipt.read_text(encoding="utf-8"))
    envelope["receipt"]["counts"]["passed"] = 999
    receipt.write_text(json.dumps(envelope), encoding="utf-8")
    code, report = _check_receipt(capsys, repo, receipt)
    assert code == 1 and report["execution"]["verdict"] == "receipt_corrupt"
    assert report["execution"]["counts"]["passed"] == 999
    assert report["execution"]["issues"][0]["code"] == "receipt_corrupt"


@pytest.mark.parametrize("content", ["not json", "[]", '{"receipt_sha256":"bad","receipt":{}}', '{"receipt_sha256":"' + 'a'*64 + '","receipt":{"receipt_version":"99","kind":"testdelta.execution_receipt"}}'])
def test_unreadable_or_wrong_schema_receipt_exits_two(make_repo, tmp_path, capsys, content):
    repo = make_repo({"tests/test_math.py": PASSING})
    receipt = tmp_path / "invalid.json"
    receipt.write_text(content, encoding="utf-8")
    code = main(["check", str(repo.root), "--base", "HEAD", "--receipt", str(receipt)])
    assert code == 2
    assert "receipt" in capsys.readouterr().err.lower()


def test_source_changed_during_test_run_is_detected(make_repo, tmp_path, capsys):
    source = """from pathlib import Path\n\ndef test_creates_untracked_output():\n    Path('during-run.txt').write_text('created by the test', encoding='utf-8')\n    assert True\n"""
    repo = make_repo({"tests/test_artifact.py": source})
    code, report, _ = _verify(capsys, repo, save=tmp_path / "changed.json")
    assert code == 1 and report["findings"] == []
    execution = report["execution"]
    assert execution["counts"]["passed"] == 1 and execution["exit_code"] == 0
    assert execution["verdict"] == "source_changed_during_run"
    assert execution["source_stable_during_run"] is False
    assert execution["source_matches_target"] is True  # target digest includes the same final tree
    assert (repo.root / "during-run.txt").exists()


def test_missing_capture_cannot_be_reported_as_passed(make_repo, tmp_path, capsys):
    repo = make_repo({"tests/test_math.py": PASSING})
    code, report, _ = _verify(capsys, repo, "-p", "no:testdelta.pytest_capture", save=tmp_path / "nocap.json")
    assert code == 1 and report["findings"] == []
    execution = report["execution"]
    assert execution["ok"] is False and execution["verdict"] == "capture_missing"
    assert execution["counts"] is None and execution["runner"]["version"] is None
    assert execution["issues"][0]["code"] == "capture_missing"


def test_pass_receipt_does_not_offset_static_weakening(make_repo, tmp_path, capsys):
    base = "def test_value():\n    assert 1 == 1\n    assert 2 == 2\n"
    repo = make_repo({"tests/test_value.py": base})
    repo.write("tests/test_value.py", "def test_value():\n    assert 2 == 2\n")
    code, report, _ = _verify(capsys, repo, save=tmp_path / "weakened.json")
    assert code == 1
    assert report["execution"]["ok"] is True and report["execution"]["counts"]["passed"] == 1
    assert [item["rule"] for item in findings(report)] == ["TD-F003"]
    assert report["status"] == "findings"


def test_text_report_has_separate_execution_section(make_repo, tmp_path, capsys):
    repo = make_repo({"tests/test_math.py": PASSING})
    code, report, captured = _verify(capsys, repo, "-q", json_mode=False)
    assert code == 0 and report is None
    assert "FACTS (0)" in captured.out and "CLUES (0)" in captured.out
    assert "EXECUTION EVIDENCE" in captured.out
    assert "Verdict: passed_with_evidence (valid)" in captured.out
    assert "passed=2" in captured.out and "exit code: 0" in captured.out
    assert "Result: static audit clean and valid test evidence (2 passed)." in captured.out


def test_receipt_path_inside_repo_must_be_ignored_and_untracked(make_repo, tmp_path, capsys):
    marker = tmp_path / "SHOULD_NOT_EXIST"
    source = f"from pathlib import Path\ndef test_canary():\n    Path({str(marker)!r}).write_text('ran')\n    assert True\n"
    repo = make_repo({".gitignore": "receipts/\n", "tests/test_canary.py": source, "tracked.txt": "keep\n"})
    for target in (repo.root / "receipt.json", repo.root / "tracked.txt"):
        code = main(["verify", "--repo", str(repo.root), "--base", "HEAD", "--save-receipt", str(target), "--", sys.executable, "-m", "pytest", "-q"])
        assert code == 2 and not marker.exists()
        assert "receipt destination" in capsys.readouterr().err

    allowed = repo.root / "receipts" / "valid.json"
    code = main(["verify", "--repo", str(repo.root), "--base", "HEAD", "--save-receipt", str(allowed), "--json", "--", sys.executable, "-m", "pytest", "-q"])
    report = json.loads(capsys.readouterr().out)
    assert code == 0 and allowed.exists() and marker.exists()
    assert report["execution"]["verdict"] == "passed_with_evidence"
    check_code = main(["check", str(repo.root), "--base", "HEAD", "--receipt", str(allowed), "--json"])
    assert check_code == 0 and json.loads(capsys.readouterr().out)["execution"]["ok"] is True


def test_unsupported_command_is_rejected_without_execution(make_repo, tmp_path, capsys):
    repo = make_repo({"tests/test_math.py": PASSING})
    marker = tmp_path / "EXECUTED"
    code = main(["verify", "--repo", str(repo.root), "--base", "HEAD", "--", sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).write_text('ran')"])
    assert code == 2 and not marker.exists()
    err = capsys.readouterr().err
    assert "only accepts direct pytest" in err


def test_missing_pytest_executable_exits_two_without_receipt(make_repo, tmp_path, capsys):
    repo = make_repo({"tests/test_math.py": PASSING})
    receipt = tmp_path / "nope.json"
    code = main(["verify", "--repo", str(repo.root), "--base", "HEAD", "--save-receipt", str(receipt), "--", str(tmp_path / "missing-dir" / "pytest.exe"), "-q"])
    assert code == 2 and not receipt.exists()
    assert "could not start pytest" in capsys.readouterr().err


def test_direct_pytest_console_and_positional_separator(make_repo, tmp_path, capsys):
    repo = make_repo({"tests/test_math.py": PASSING})
    executable = Path(sys.executable).with_name("pytest.exe" if os.name == "nt" else "pytest")
    if not executable.is_file():
        pytest.skip("this interpreter has no adjacent pytest console script")
    save = tmp_path / "direct.json"
    code = main(["verify", "--repo", str(repo.root), "--base", "HEAD", "--save-receipt", str(save), "--json", "--", str(executable), "-q", "--", "tests/test_math.py"])
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert code == 0 and "[100%]" in captured.err
    assert report["execution"]["ok"] is True and report["execution"]["counts"]["passed"] == 2
    assert save.is_file()


def test_no_tests_collected_is_a_runner_failure_with_capture(make_repo, tmp_path, capsys):
    repo = make_repo({"README.md": "no tests here\n"})
    code, report, _ = _verify(capsys, repo, "-q", save=tmp_path / "none.json")
    assert code == 1 and report["execution"]["ok"] is False
    assert report["execution"]["exit_code"] == 5
    assert report["execution"]["verdict"] == "runner_failed"
    assert {"runner_failed", "no_tests_executed"} <= {item["code"] for item in report["execution"]["issues"]}


def test_assessment_marks_inconsistent_capture_and_corrupt_hash(tmp_path):
    from testdelta.receipts import assess_receipt, seal_receipt

    digest = "0" * 64
    body = {
        "receipt_version": "1", "kind": "testdelta.execution_receipt", "started_at": "2026-01-01T00:00:00.000Z",
        "finished_at": "2026-01-01T00:00:01.000Z", "duration_ms": 1000, "base_commit": "a" * 40,
        "source": {"before": digest, "after": digest, "head": "b" * 40},
        "runner": {"name": "pytest", "version": "9.2.0", "command_sha256": "c" * 64},
        "process": {"exit_code": 0}, "pytest": {"exit_status": 1},
        "counts": {"collected": 1, "passed": 1, "failed": 0, "skipped": 0, "xfailed": 0, "xpassed": 0, "errors": 0},
    }
    envelope = seal_receipt(body)
    result = assess_receipt(envelope, base_commit="a" * 40, target_digest=digest)
    assert result.ok is False and result.verdict == "capture_inconsistent"
    envelope["receipt"]["counts"]["passed"] = 0
    assert assess_receipt(envelope, base_commit="a" * 40, target_digest=digest).verdict == "receipt_corrupt"
