"""Execution receipt format, integrity envelope and evidence assessment."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .gitread import TestDeltaError

RECEIPT_VERSION = "1"
COUNT_KEYS = ("collected", "passed", "failed", "skipped", "xfailed", "xpassed", "errors")


class ReceiptError(TestDeltaError):
    """The receipt cannot be read as a TestDelta receipt at all."""


def canonical_bytes(body: dict[str, Any]) -> bytes:
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def body_digest(body: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_bytes(body)).hexdigest()


def seal_receipt(body: dict[str, Any]) -> dict[str, Any]:
    return {"receipt": body, "receipt_sha256": body_digest(body)}


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_envelope(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ReceiptError("receipt must be a JSON object")
    claimed = value.get("receipt_sha256")
    body = value.get("receipt")
    if not isinstance(claimed, str) or len(claimed) != 64 or any(c not in "0123456789abcdef" for c in claimed):
        raise ReceiptError("receipt_sha256 must be a 64-character lowercase SHA-256 hex digest")
    if not isinstance(body, dict):
        raise ReceiptError("receipt body must be an object")
    if body.get("receipt_version") != RECEIPT_VERSION or body.get("kind") != "testdelta.execution_receipt":
        raise ReceiptError("unsupported receipt version or kind")
    for key in ("started_at", "finished_at", "duration_ms", "base_commit", "source", "runner", "process", "counts"):
        if key not in body:
            raise ReceiptError(f"receipt body is missing {key}")
    if not isinstance(body["base_commit"], str) or len(body["base_commit"]) != 40 or any(c not in "0123456789abcdef" for c in body["base_commit"]):
        raise ReceiptError("receipt base_commit is invalid")
    if not _is_int(body["duration_ms"]) or body["duration_ms"] < 0:
        raise ReceiptError("receipt duration_ms is invalid")
    source = body["source"]
    if not isinstance(source, dict) or any(not isinstance(source.get(k), str) for k in ("before", "after", "head")):
        raise ReceiptError("receipt source digests are invalid")
    if any(len(source[k]) != 64 or any(c not in "0123456789abcdef" for c in source[k]) for k in ("before", "after")):
        raise ReceiptError("receipt source digests are invalid")
    if len(source["head"]) != 40 or any(c not in "0123456789abcdef" for c in source["head"]):
        raise ReceiptError("receipt source digests are invalid")
    runner = body["runner"]
    if not isinstance(runner, dict) or runner.get("name") != "pytest" or not isinstance(runner.get("command_sha256"), str):
        raise ReceiptError("receipt runner is invalid")
    if len(runner.get("command_sha256", "")) != 64 or any(c not in "0123456789abcdef" for c in runner.get("command_sha256", "")):
        raise ReceiptError("receipt runner command digest is invalid")
    if runner.get("version") is not None and not isinstance(runner.get("version"), str):
        raise ReceiptError("receipt runner version is invalid")
    process = body["process"]
    if not isinstance(process, dict) or not _is_int(process.get("exit_code")):
        raise ReceiptError("receipt process exit code is invalid")
    counts = body["counts"]
    if counts is not None:
        if not isinstance(counts, dict) or any(k not in counts or not _is_int(counts[k]) or counts[k] < 0 for k in COUNT_KEYS):
            raise ReceiptError("receipt test counts are invalid")
    pytest_info = body.get("pytest")
    if pytest_info is not None:
        if not isinstance(pytest_info, dict) or not _is_int(pytest_info.get("exit_status")):
            raise ReceiptError("receipt pytest status is invalid")
    return value


def write_receipt(path: Path, envelope: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(envelope, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    handle = None
    temporary: str | None = None
    try:
        handle = tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=path.parent, prefix=".receipt-", suffix=".tmp", delete=False)
        temporary = handle.name
        handle.write(payload)
        handle.close()
        handle = None
        os.replace(temporary, path)
        temporary = None
    finally:
        if handle is not None:
            handle.close()
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def read_receipt(path: str | Path) -> dict[str, Any]:
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise ReceiptError(f"cannot read receipt: {exc}") from exc
    if len(raw) > 2_000_000:
        raise ReceiptError("receipt file is unreasonably large")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ReceiptError("receipt is not valid UTF-8 JSON") from exc
    return _validate_envelope(value)


@dataclass
class ExecutionAssessment:
    verdict: str
    ok: bool
    receipt_sha256: str | None
    runner: dict[str, Any] | None = None
    exit_code: int | None = None
    counts: dict[str, int] | None = None
    base_matches: bool | None = None
    source_matches_target: bool | None = None
    source_stable_during_run: bool | None = None
    issues: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "ok": self.ok,
            "receipt_sha256": self.receipt_sha256,
            "runner": self.runner,
            "exit_code": self.exit_code,
            "counts": self.counts,
            "base_matches": self.base_matches,
            "source_matches_target": self.source_matches_target,
            "source_stable_during_run": self.source_stable_during_run,
            "issues": self.issues,
        }


def _issue(code: str, message: str) -> dict[str, str]:
    return {"code": code, "message": message}


VERDICT_PRIORITY = (
    "receipt_corrupt",
    "receipt_base_mismatch",
    "receipt_source_stale",
    "source_changed_during_run",
    "capture_missing",
    "test_errors",
    "tests_failed",
    "capture_inconsistent",
    "runner_failed",
    "no_tests_executed",
)


def assess_receipt(envelope: dict[str, Any], *, base_commit: str, target_digest: str) -> ExecutionAssessment:
    body = envelope["receipt"]
    claimed = envelope["receipt_sha256"]
    source = body["source"]
    process = body["process"]
    runner = body["runner"]
    counts = body.get("counts")
    pytest_info = body.get("pytest")
    exit_code = process["exit_code"]
    if body_digest(body) != claimed:
        return ExecutionAssessment(
            verdict="receipt_corrupt", ok=False, receipt_sha256=claimed, runner=runner, exit_code=exit_code,
            counts=counts, issues=[_issue("receipt_corrupt", "Receipt content does not match its recorded SHA-256; it was changed or damaged after writing.")],
        )

    issues: list[dict[str, str]] = []
    base_matches = body["base_commit"] == base_commit
    stable = source["before"] == source["after"]
    source_matches = source["after"] == target_digest
    if not base_matches:
        issues.append(_issue("receipt_base_mismatch", "The test run was based on a different commit than the audited baseline."))
    if not stable:
        issues.append(_issue("source_changed_during_run", "The worktree content changed while the tests were running; the result is not evidence about one stable final source state."))
    if not source_matches:
        issues.append(_issue("receipt_source_stale", "The audited source differs from the final worktree content recorded by the test run."))

    pytest_status = pytest_info.get("exit_status") if isinstance(pytest_info, dict) else None
    if counts is None or pytest_status is None:
        issues.append(_issue("capture_missing", "Pytest ended without a valid TestDelta capture; execution counts are unavailable."))
    else:
        if pytest_status != exit_code:
            issues.append(_issue("capture_inconsistent", f"Pytest session status {pytest_status} does not match the process exit code {exit_code}."))
        if counts["errors"] > 0:
            issues.append(_issue("test_errors", f"Pytest reported {counts['errors']} collection, setup, or cleanup error(s)."))
        if counts["failed"] > 0:
            issues.append(_issue("tests_failed", f"Pytest reported {counts['failed']} failed test(s)."))
        if exit_code != 0 and counts["errors"] == 0 and counts["failed"] == 0:
            issues.append(_issue("runner_failed", f"Pytest exited with status {exit_code} without reporting a passing session."))
        if counts["passed"] <= 0 and counts["errors"] == 0 and counts["failed"] == 0:
            issues.append(_issue("no_tests_executed", "No tests actually passed; skipped or expected-failure cases are not passing evidence."))

    codes = {item["code"] for item in issues}
    if not codes:
        verdict = "passed_with_evidence"
    else:
        verdict = next(code for code in VERDICT_PRIORITY if code in codes)
    return ExecutionAssessment(
        verdict=verdict, ok=not issues, receipt_sha256=claimed, runner=runner, exit_code=exit_code, counts=counts,
        base_matches=base_matches, source_matches_target=source_matches, source_stable_during_run=stable, issues=issues,
    )
