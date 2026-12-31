"""Pytest plugin loaded only inside the explicitly requested test subprocess.

It records outcome counts and pytest's final status into a temporary file.
It does not alter test results, edit tests, or print to stdout.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path

_counts: Counter[str] = Counter()


def pytest_configure(config) -> None:  # type: ignore[no-untyped-def]
    _counts.clear()


def pytest_runtest_logreport(report) -> None:  # type: ignore[no-untyped-def]
    # Fallback for sessions where the terminal reporter is unavailable.
    if report.when == "setup":
        if report.failed:
            _counts["errors"] += 1
        elif report.skipped:
            _counts["xfailed" if hasattr(report, "wasxfail") else "skipped"] += 1
    elif report.when == "call":
        if report.passed:
            _counts["xpassed" if hasattr(report, "wasxfail") else "passed"] += 1
        elif report.failed:
            _counts["failed"] += 1
        elif report.skipped:
            _counts["xfailed" if hasattr(report, "wasxfail") else "skipped"] += 1
    elif report.when == "teardown" and report.failed:
        _counts["errors"] += 1


def pytest_collectreport(report) -> None:  # type: ignore[no-untyped-def]
    if report.failed:
        _counts["errors"] += 1


def pytest_sessionfinish(session, exitstatus: int) -> None:  # type: ignore[no-untyped-def]
    target = os.environ.get("TESTDELTA_CAPTURE_PATH")
    if not target:
        return
    try:
        import pytest

        reporter = session.config.pluginmanager.getplugin("terminalreporter")
        if reporter is not None:
            stats = reporter.stats
            counts = {
                "collected": int(getattr(session, "testscollected", 0)),
                "passed": len(stats.get("passed", [])),
                "failed": len(stats.get("failed", [])),
                "skipped": len(stats.get("skipped", [])),
                "xfailed": len(stats.get("xfailed", [])),
                "xpassed": len(stats.get("xpassed", [])),
                "errors": len(stats.get("error", [])),
            }
        else:
            counts = {
                "collected": int(getattr(session, "testscollected", 0)),
                "passed": _counts["passed"], "failed": _counts["failed"], "skipped": _counts["skipped"],
                "xfailed": _counts["xfailed"], "xpassed": _counts["xpassed"], "errors": _counts["errors"],
            }
        payload = {"pytest_version": str(pytest.__version__), "exit_status": int(exitstatus), "counts": counts}
        destination = Path(target)
        temporary = destination.with_name(destination.name + ".tmp")
        temporary.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        os.replace(temporary, destination)
    except Exception:
        # Capture failure must never change pytest's outcome. The wrapper notices
        # the missing file and reports incomplete evidence.
        return
