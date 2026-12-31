"""Content-based snapshot identity and safe receipt destination checks."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

from .gitread import GitError, Snapshot, TestDeltaError

DIGEST_DOMAIN = b"testdelta.snapshot.v1\0"


def snapshot_digest(snapshot: Snapshot) -> str:
    """Hash relative paths and bytes, never timestamps or absolute paths."""
    outer = hashlib.sha256(DIGEST_DOMAIN)
    for relative in sorted(snapshot.paths()):
        data = snapshot.read(relative)
        digest = hashlib.sha256(data).digest()
        name = relative.encode("utf-8", errors="surrogateescape")
        outer.update(len(name).to_bytes(8, "big"))
        outer.update(name)
        outer.update(len(data).to_bytes(8, "big"))
        outer.update(digest)
    return outer.hexdigest()


def _git_status(repo: Path, args: list[str]) -> tuple[int, bytes, bytes]:
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_PAGER"] = "cat"
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        proc = subprocess.run(["git", "-C", str(repo), *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              env=env, shell=False, check=False)
    except OSError as exc:
        raise GitError(f"could not start git: {exc}") from exc
    return proc.returncode, proc.stdout, proc.stderr


def _is_tracked(repo: Path, relative: str) -> bool:
    code, out, err = _git_status(repo, ["ls-files", "-z", "--cached", "--", relative])
    if code != 0:
        raise GitError(err.decode("utf-8", errors="replace").strip() or "git ls-files failed")
    return bool(out)


def _is_ignored(repo: Path, relative: str) -> bool:
    code, _out, err = _git_status(repo, ["check-ignore", "--quiet", "--", relative])
    if code == 0:
        return True
    if code == 1:
        return False
    raise GitError(err.decode("utf-8", errors="replace").strip() or "git check-ignore failed")


def validate_receipt_destination(repo: Path, requested: str) -> Path:
    """Return an absolute destination; refuse paths that would alter source state."""
    if not requested or "\x00" in requested:
        raise TestDeltaError("receipt output path must not be empty")
    root = repo.resolve()
    raw = Path(requested).expanduser()
    destination = (root / raw).resolve() if not raw.is_absolute() else raw.resolve()
    try:
        relative = destination.relative_to(root)
    except ValueError:
        return destination
    posix = relative.as_posix()
    if posix == ".git" or posix.startswith(".git/"):
        raise TestDeltaError("refusing to store a receipt inside .git")
    if _is_tracked(repo, posix):
        raise TestDeltaError("receipt destination is a tracked file; choose an ignored or outside-repository path")
    if not _is_ignored(repo, posix):
        raise TestDeltaError("receipt destination is inside the worktree but not Git-ignored; choose an ignored or outside-repository path")
    return destination
