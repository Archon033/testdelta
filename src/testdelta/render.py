"""Human-readable terminal output. JSON serialization lives in Report.to_dict."""

from __future__ import annotations

from .model import Report


def render_text(report: Report) -> str:
    lines: list[str] = []
    target = "worktree" if report.target_kind == "worktree" else report.target_label
    lines.append(f"TestDelta: {report.base_commit[:12]} -> {report.target_commit[:12]} ({target})")
    if report.execution is None:
        lines.append("Read-only static audit. Facts describe source changes; they do not establish intent or prove tests pass.")
    else:
        lines.append("Static change audit plus evidence from one explicitly requested pytest process.")
    lines.append("")
    facts = report.facts
    clues = report.clues
    lines.append(f"FACTS ({len(facts)})")
    if not facts:
        lines.append("  none")
    for item in facts:
        where = item.path + ("::" + item.symbol if item.symbol else "")
        lines.append(f"  [{item.rule}] {where}")
        lines.append(f"    {item.message}")
        examples = item.evidence.get("removed_examples") or []
        if examples:
            lines.append("    removed: " + " | ".join(examples))
    lines.append("")
    lines.append(f"CLUES ({len(clues)}) - review clues, not confirmed weakening")
    if not clues:
        lines.append("  none")
    for item in clues:
        where = item.path + ("::" + item.symbol if item.symbol else "")
        lines.append(f"  [{item.rule}] {where}")
        lines.append(f"    {item.message}")
    if report.execution is not None:
        execution = report.execution
        lines.append("")
        lines.append("EXECUTION EVIDENCE")
        lines.append(f"  Verdict: {execution.verdict} ({'valid' if execution.ok else 'not acceptable as passing evidence'})")
        runner = execution.runner or {}
        version = runner.get("version") or "unknown"
        lines.append(f"  Runner: {runner.get('name', 'pytest')} {version}; process exit code: {execution.exit_code}")
        counts = execution.counts
        if counts is None:
            lines.append("  Counts: unavailable (pytest capture missing or invalid)")
        else:
            lines.append("  Counts: " + ", ".join(f"{key}={counts[key]}" for key in ("collected", "passed", "failed", "errors", "skipped", "xfailed", "xpassed")))
        lines.append(f"  Baseline matches receipt: {execution.base_matches}; final source matches receipt: {execution.source_matches_target}; source stable during run: {execution.source_stable_during_run}")
        for issue in execution.issues:
            lines.append(f"  [{issue['code']}] {issue['message']}")
    if report.limitations:
        lines.append("")
        lines.append(f"LIMITATIONS ({len(report.limitations)}) - audit incomplete")
        for limit in report.limitations:
            lines.append(f"  [{limit.kind}] {limit.path}: {limit.message}")
    lines.append("")
    if report.findings:
        lines.append(f"Result: {len(facts)} fact(s), {len(clues)} clue(s). Review the evidence before accepting the change.")
        if report.execution is not None:
            if report.execution.ok:
                lines.append(f"Passing test evidence does not offset static findings ({report.execution.counts['passed']} passed).")
            else:
                lines.append(f"Execution evidence also needs review: {report.execution.verdict}.")
    elif report.execution is not None and not report.execution.ok:
        lines.append(f"Result: no static findings in the checked scope, but execution evidence is not acceptable: {report.execution.verdict}.")
    elif report.execution is not None and not report.complete:
        lines.append("Result: execution evidence passed, but static audit is incomplete. Do not read this as clear.")
    elif report.execution is not None:
        lines.append(f"Result: static audit clean and valid test evidence ({report.execution.counts['passed']} passed). This does not prove code correctness.")
    elif report.complete:
        lines.append("Result: no findings in the checked scope. This does not prove tests are strong or that they pass.")
    else:
        lines.append("Result: no findings, but the audit is incomplete. Do not read this as clear.")
    return "\n".join(lines) + "\n"
