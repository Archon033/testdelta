"""Shared evidence and report types. No rule logic lives here."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from .receipts import ExecutionAssessment

SCHEMA_VERSION = "2"

Certainty = Literal["fact", "clue"]


@dataclass(frozen=True)
class Finding:
    rule: str
    certainty: Certainty
    title: str
    path: str
    message: str
    symbol: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)

    def key(self) -> tuple[str, str, str, int, str]:
        line = int(self.evidence.get("line", 0) or 0)
        return (self.path, self.symbol or "", self.rule, line, self.message)

    def fingerprint(self) -> str:
        canonical = {
            "rule": self.rule,
            "path": self.path,
            "symbol": self.symbol,
            "evidence": self.evidence,
        }
        payload = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule": self.rule,
            "certainty": self.certainty,
            "title": self.title,
            "path": self.path,
            "symbol": self.symbol,
            "message": self.message,
            "evidence": self.evidence,
            "fingerprint": self.fingerprint(),
        }


@dataclass(frozen=True)
class Limitation:
    path: str
    kind: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"path": self.path, "kind": self.kind, "message": self.message}


@dataclass
class Report:
    base_ref: str
    base_commit: str
    target_kind: str
    target_label: str
    target_commit: str
    findings: list[Finding] = field(default_factory=list)
    limitations: list[Limitation] = field(default_factory=list)
    execution: ExecutionAssessment | None = None

    @property
    def facts(self) -> list[Finding]:
        return [item for item in self.findings if item.certainty == "fact"]

    @property
    def clues(self) -> list[Finding]:
        return [item for item in self.findings if item.certainty == "clue"]

    @property
    def complete(self) -> bool:
        return not self.limitations

    @property
    def status(self) -> str:
        if self.findings:
            return "findings"
        if self.execution is not None and not self.execution.ok:
            return "execution_review"
        if not self.complete:
            return "incomplete"
        return "clear"

    def exit_code(self) -> int:
        if self.findings or (self.execution is not None and not self.execution.ok):
            return 1
        return 0 if self.complete else 3

    def finalize(self) -> None:
        unique = {}
        for finding in self.findings:
            unique.setdefault(finding.key(), finding)
        self.findings = [unique[key] for key in sorted(unique)]
        self.limitations = sorted(set(self.limitations), key=lambda x: (x.path, x.kind, x.message))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "base": {"ref": self.base_ref, "commit": self.base_commit},
            "target": {"kind": self.target_kind, "label": self.target_label, "commit": self.target_commit},
            "status": self.status,
            "complete": self.complete,
            "summary": {"facts": len(self.facts), "clues": len(self.clues), "limitations": len(self.limitations)},
            "findings": [item.to_dict() for item in self.findings],
            "limitations": [item.to_dict() for item in self.limitations],
            "execution": None if self.execution is None else self.execution.to_dict(),
        }
