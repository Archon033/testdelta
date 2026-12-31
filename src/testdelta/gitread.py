"""Read-only access to Git revisions and the current working tree.

Only plumbing/query commands are used; target code is never checked out or executed.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


class TestDeltaError(Exception):
    """A user-facing failure that prevents an audit from running."""


class GitError(TestDeltaError):
    pass


def _git(repo: Path, args: list[str]) -> bytes:
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_PAGER"] = "cat"
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            shell=False,
            check=False,
        )
    except OSError as exc:
        raise GitError(f"could not start git: {exc}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise GitError(detail or f"git {' '.join(args[:2])} failed with exit {proc.returncode}")
    return proc.stdout


def discover_repo(path: str | Path = ".") -> Path:
    candidate = Path(path).expanduser()
    if not candidate.exists():
        raise GitError(f"repository path does not exist: {candidate}")
    if not candidate.is_dir():
        raise GitError(f"repository path is not a directory: {candidate}")
    try:
        raw = _git(candidate, ["rev-parse", "--show-toplevel"])
    except GitError as exc:
        raise GitError(f"not inside a Git work tree: {candidate}: {exc}") from exc
    return Path(os.fsdecode(raw.rstrip(b"\r\n"))).resolve()


def resolve_commit(repo: Path, revision: str) -> str:
    if not revision or "\x00" in revision:
        raise GitError("a non-empty Git revision is required")
    try:
        raw = _git(repo, ["rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}"])
    except GitError as exc:
        raise GitError(f"cannot resolve revision {revision!r} to a commit: {exc}") from exc
    commit = raw.decode("ascii", errors="strict").strip()
    if not commit:
        raise GitError(f"cannot resolve revision {revision!r} to a commit")
    return commit


class Snapshot:
    def paths(self) -> list[str]:
        raise NotImplementedError

    def read(self, path: str) -> bytes:
        raise NotImplementedError


class CommitSnapshot(Snapshot):
    """A commit's blobs read directly from the object database."""

    def __init__(self, repo: Path, commit: str) -> None:
        self.repo = repo
        self.commit = commit
        self._objects: dict[str, str] = {}
        out = _git(repo, ["ls-tree", "-r", "-z", "--full-tree", commit])
        for entry in out.split(b"\0"):
            if not entry:
                continue
            meta, sep, raw_path = entry.partition(b"\t")
            if not sep:
                continue
            parts = meta.split(b" ")
            if len(parts) != 3:
                continue
            mode, kind, oid = parts
            if kind != b"blob" or mode not in (b"100644", b"100755"):
                continue
            self._objects[os.fsdecode(raw_path)] = oid.decode("ascii")

    def paths(self) -> list[str]:
        return sorted(self._objects)

    def read(self, path: str) -> bytes:
        try:
            oid = self._objects[path]
        except KeyError as exc:
            raise GitError(f"path {path!r} is not a regular file in commit {self.commit}") from exc
        return _git(self.repo, ["cat-file", "blob", oid])


class WorktreeSnapshot(Snapshot):
    """Tracked files currently present plus non-ignored untracked files.

    Deleted tracked files are absent. Symlinks are deliberately not followed.
    """

    def __init__(self, repo: Path) -> None:
        self.repo = repo
        tracked = _git(repo, ["ls-files", "-z", "--cached"])
        untracked = _git(repo, ["ls-files", "-z", "--others", "--exclude-standard"])
        names = {os.fsdecode(item) for item in (tracked + untracked).split(b"\0") if item}
        self._files: dict[str, Path] = {}
        root = repo.resolve()
        for name in sorted(names):
            candidate = root.joinpath(*name.split("/"))
            try:
                if candidate.is_symlink() or not candidate.is_file():
                    continue
                resolved = candidate.resolve(strict=True)
                resolved.relative_to(root)
            except (OSError, ValueError):
                continue
            self._files[name] = candidate

    def paths(self) -> list[str]:
        return sorted(self._files)

    def read(self, path: str) -> bytes:
        try:
            candidate = self._files[path]
            return candidate.read_bytes()
        except (KeyError, OSError) as exc:
            raise GitError(f"cannot read working-tree file {path!r}: {exc}") from exc


@dataclass(frozen=True)
class Target:
    kind: str
    label: str
    commit: str
    snapshot: Snapshot


def make_target(repo: Path, revision: str | None) -> Target:
    head = resolve_commit(repo, "HEAD")
    if revision is None:
        return Target("worktree", "worktree", head, WorktreeSnapshot(repo))
    commit = resolve_commit(repo, revision)
    return Target("commit", revision, commit, CommitSnapshot(repo, commit))

