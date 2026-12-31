"""Explicit pytest verification: capture real execution evidence around a run."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from .digest import snapshot_digest, validate_receipt_destination
from .gitread import GitError, TestDeltaError, WorktreeSnapshot, resolve_commit
from .receipts import COUNT_KEYS, RECEIPT_VERSION, assess_receipt, seal_receipt, write_receipt

PYTHON_NAME = re.compile(r"^python(?:\d+(?:\.\d+)*)?\.exe$|^python(?:\d+(?:\.\d+)*)?$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def prepare_pytest_command(argv: list[str], *, cache_dir: str | None = None) -> list[str]:
    if not argv:
        raise TestDeltaError("verify requires an explicit pytest command after --")
    executable = argv[0]
    base = Path(executable).name.lower()
    injected = ["-p", "testdelta.pytest_capture"]
    if cache_dir is not None:
        # Keep pytest's own cache writes outside the source snapshot. Insert
        # before user arguments so an explicit user override still wins and
        # a later `--` separator cannot turn these into test node IDs.
        injected.extend(["-o", f"cache_dir={cache_dir}"])
    if base in {"pytest", "pytest.exe", "py.test", "py.test.exe"}:
        return [executable, *injected, *argv[1:]]
    if PYTHON_NAME.match(base) and len(argv) >= 3 and argv[1:3] == ["-m", "pytest"]:
        return [executable, "-m", "pytest", *injected, *argv[3:]]
    raise TestDeltaError("verify only accepts direct pytest/py.test or python -m pytest commands; no shell was executed")


def _external_temp_parent(repo: Path) -> Path:
    root = repo.resolve()
    names = ["TEMP", "TMP", "LOCALTEMP"]
    raw_candidates = [os.environ.get(name) for name in names]
    raw_candidates.extend([
        str(Path.home() / "AppData" / "Local" / "Temp"),
        "/tmp", "/var/tmp",
        str(root.parent),  # last resort: sibling of the worktree, never inside it
    ])
    checked: set[Path] = set()
    for raw in raw_candidates:
        if not raw:
            continue
        candidate = Path(raw).expanduser()
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            continue
        if resolved in checked or not resolved.is_dir():
            continue
        checked.add(resolved)
        try:
            resolved.relative_to(root)
            continue
        except ValueError:
            pass
        # Existence is not enough: an ACL may allow listing a temp directory
        # while denying writes. Probe and clean up before handing it to pytest.
        probe = resolved / f".testdelta-probe-{os.getpid()}-{time.time_ns()}"
        try:
            with open(probe, "xb") as handle:
                handle.write(b"ok")
            probe.unlink()
        except OSError:
            continue
        # Return the long, normalized path: Windows 8.3 aliases such as
        # ADMINI~1 are ambiguous to some child tools.
        return resolved
    raise TestDeltaError("no temporary directory outside the repository is available for pytest capture")


def _read_capture(path: Path) -> tuple[dict | None, str | None]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        version = raw.get("pytest_version")
        status = raw.get("exit_status")
        counts = raw.get("counts")
        if not isinstance(version, str) or not isinstance(status, int) or isinstance(status, bool):
            return None, None
        if not isinstance(counts, dict) or set(counts) != set(COUNT_KEYS):
            return None, None
        if any(not isinstance(counts[key], int) or isinstance(counts[key], bool) or counts[key] < 0 for key in COUNT_KEYS):
            return None, None
        return {"pytest_version": version, "exit_status": status, "counts": {key: counts[key] for key in COUNT_KEYS}}, version
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, AttributeError, TypeError):
        return None, None


def execute_pytest(repo: Path, raw_command: list[str], *, json_mode: bool = False) -> dict:
    prepare_pytest_command(raw_command)
    import_root = str(Path(__file__).resolve().parent.parent)
    command_sha = hashlib.sha256("\0".join(raw_command).encode("utf-8", errors="surrogateescape")).hexdigest()
    with tempfile.TemporaryDirectory(prefix="testdelta-capture-", dir=str(_external_temp_parent(repo))) as temporary:
        capture_path = Path(temporary) / "capture.json"
        # Other untracked files created by tests intentionally remain observable.
        command = prepare_pytest_command(raw_command, cache_dir=str(Path(temporary) / "pytest-cache"))
        env = os.environ.copy()
        existing_pythonpath = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = import_root + (os.pathsep + existing_pythonpath if existing_pythonpath else "")
        env["TESTDELTA_CAPTURE_PATH"] = str(capture_path)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        # Pytest's tmp_path/basetemp and other test temp files must not land
        # inside the subject worktree and contaminate the source snapshot.
        env["TMP"] = env["TEMP"] = env["TMPDIR"] = temporary
        started_at = _utc_now()
        start_clock = time.monotonic()
        try:
            completed = subprocess.run(command, cwd=str(repo), env=env, shell=False, check=False,
                                       stdout=subprocess.PIPE if json_mode else None,
                                       stderr=subprocess.PIPE if json_mode else None)
            exit_code = int(completed.returncode)
            child_stdout = completed.stdout if json_mode else None
            child_stderr = completed.stderr if json_mode else None
        except KeyboardInterrupt:
            exit_code = 130
            child_stdout = None
            child_stderr = None
        except OSError as exc:
            raise TestDeltaError(f"could not start pytest command: {exc}") from exc
        duration_ms = max(0, int((time.monotonic() - start_clock) * 1000))
        finished_at = _utc_now()
        if child_stdout:
            sys.stderr.write(child_stdout.decode("utf-8", errors="replace"))
        if child_stderr:
            sys.stderr.write(child_stderr.decode("utf-8", errors="replace"))
        if child_stdout or child_stderr:
            sys.stderr.flush()
        captured, runner_version = _read_capture(capture_path)
        return {
            "started_at": started_at, "finished_at": finished_at, "duration_ms": duration_ms,
            "exit_code": exit_code, "capture": captured, "runner_version": runner_version,
            "command_sha256": command_sha,
        }


def run_verify(repo: Path, base_ref: str, base_commit: str, raw_command: list[str], *, save_receipt: str | None = None, json_mode: bool = False) -> object:
    from .analyzer import run_check
    from .gitread import Target

    prepare_pytest_command(raw_command)  # reject unsupported commands before any side effect
    destination = None
    if save_receipt is not None:
        destination = validate_receipt_destination(repo, save_receipt)
        if destination.exists() and destination.is_dir():
            raise TestDeltaError("receipt destination is a directory")
    head = resolve_commit(repo, "HEAD")
    before_digest = snapshot_digest(WorktreeSnapshot(repo))
    result = execute_pytest(repo, raw_command, json_mode=json_mode)
    # Always take a fresh list of existing, tracked and non-ignored untracked files.
    after_snapshot = WorktreeSnapshot(repo)
    after_digest = snapshot_digest(after_snapshot)
    captured = result["capture"]
    body = {
        "receipt_version": RECEIPT_VERSION,
        "kind": "testdelta.execution_receipt",
        "started_at": result["started_at"],
        "finished_at": result["finished_at"],
        "duration_ms": result["duration_ms"],
        "base_commit": base_commit,
        "source": {"before": before_digest, "after": after_digest, "head": head},
        "runner": {"name": "pytest", "version": result["runner_version"], "command_sha256": result["command_sha256"]},
        "process": {"exit_code": result["exit_code"]},
        "pytest": None if captured is None else {"exit_status": captured["exit_status"]},
        "counts": None if captured is None else captured["counts"],
    }
    envelope = seal_receipt(body)
    if destination is not None:
        try:
            write_receipt(destination, envelope)
        except OSError as exc:
            raise TestDeltaError(f"pytest ran, but saving the receipt failed: {exc}") from exc
    target = Target("worktree", "worktree", head, after_snapshot)
    report = run_check(repo, base_ref, base_commit, target)
    report.execution = assess_receipt(envelope, base_commit=base_commit, target_digest=after_digest)
    return report
