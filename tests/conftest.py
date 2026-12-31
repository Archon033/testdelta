from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from testdelta.cli import main


class TempRepo:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self._run("init", "-b", "main")
        self._run("config", "user.name", "Test Person")
        self._run("config", "user.email", "test@example.invalid")

    def _run(self, *args: str) -> str:
        proc = subprocess.run(["git", *args], cwd=self.root, capture_output=True, text=True, check=True)
        return proc.stdout.strip()

    def write(self, relative: str, text: str) -> None:
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")

    def delete(self, relative: str) -> None:
        (self.root / relative).unlink()

    def commit(self, message: str = "baseline") -> str:
        self._run("add", "-A")
        self._run("commit", "-m", message)
        return self._run("rev-parse", "HEAD")

    def status(self) -> str:
        return self._run("status", "--porcelain")


@pytest.fixture
def make_repo(tmp_path: Path):
    def factory(files: dict[str, str], *, commit: bool = True) -> TempRepo:
        repo = TempRepo(tmp_path / "subject")
        for relative, text in files.items():
            repo.write(relative, text)
        if commit:
            repo.commit()
        return repo

    return factory


@pytest.fixture
def audit(capsys):
    def call(repo: TempRepo, *extra: str, base: str = "HEAD") -> tuple[int, dict]:
        code = main(["check", str(repo.root), "--base", base, "--json", *extra])
        captured = capsys.readouterr()
        assert captured.err == ""
        return code, json.loads(captured.out)

    return call


def findings(report: dict, *, rule: str | None = None, certainty: str | None = None) -> list[dict]:
    result = report["findings"]
    if rule is not None:
        result = [item for item in result if item["rule"] == rule]
    if certainty is not None:
        result = [item for item in result if item["certainty"] == certainty]
    return result
