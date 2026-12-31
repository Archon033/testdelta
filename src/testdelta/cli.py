"""Command-line entry point for static audits and explicit pytest verification."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from . import __version__
from .analyzer import run_check
from .digest import snapshot_digest
from .gitread import GitError, TestDeltaError, discover_repo, make_target, resolve_commit
from .receipts import assess_receipt, read_receipt
from .render import render_text
from .runner import run_verify


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="testdelta", description="Evidence about changes to pytest suites and their execution.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="operation", required=True)
    check = commands.add_parser("check", help="compare a Git baseline with the working tree or another commit")
    check.add_argument("repo", nargs="?", default=".", help="path inside the target Git work tree (default: current directory)")
    check.add_argument("--base", required=True, help="baseline Git revision to compare against")
    check.add_argument("--target", default=None, help="target Git revision; omit to inspect the current working tree")
    check.add_argument("--receipt", default=None, help="verify a saved execution receipt against the audited target")
    check.add_argument("--json", action="store_true", help="emit the versioned machine-readable report")
    verify = commands.add_parser("verify", help="explicitly run a pytest command and record execution evidence")
    verify.add_argument("--repo", default=".", help="path inside the target Git work tree (default: current directory)")
    verify.add_argument("--base", required=True, help="baseline Git revision to compare against")
    verify.add_argument("--save-receipt", default=None, help="write the sealed receipt to this outside-repository or ignored path")
    verify.add_argument("--json", action="store_true", help="emit only the machine-readable report on stdout")
    verify.add_argument("test_command", nargs=argparse.REMAINDER, help="after --: pytest ... | py.test ... | python -m pytest ...")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        repo = discover_repo(Path(args.repo))
        base_commit = resolve_commit(repo, args.base)
        if args.operation == "check":
            target = make_target(repo, args.target)
            report = run_check(repo, args.base, base_commit, target)
            if args.receipt is not None:
                envelope = read_receipt(args.receipt)
                report.execution = assess_receipt(
                    envelope, base_commit=base_commit, target_digest=snapshot_digest(target.snapshot)
                )
        else:
            raw_command = list(args.test_command)
            if raw_command and raw_command[0] == "--":
                raw_command = raw_command[1:]
            report = run_verify(repo, args.base, base_commit, raw_command, save_receipt=args.save_receipt, json_mode=args.json)
    except (TestDeltaError, GitError, OSError) as exc:
        print(f"testdelta: error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        sys.stdout.write(json.dumps(report.to_dict(), ensure_ascii=True, indent=2) + "\n")
    else:
        sys.stdout.write(render_text(report))
    return report.exit_code()


def entrypoint() -> None:
    raise SystemExit(main())


if __name__ == "__main__":
    entrypoint()
