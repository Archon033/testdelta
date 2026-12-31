"""Compare two snapshots and emit evidence-backed findings."""

from __future__ import annotations

import ast
import difflib
import io
import tokenize
from collections import Counter, defaultdict
from pathlib import Path

from .configrules import CONFIG_NAMES, compare_configs
from .gitread import GitError, Snapshot, Target
from .model import Finding, Limitation, Report
from .source import FunctionInfo, ModuleInfo, ParamSet, affected_tests, analyze_module


TEST_DIR_NAMES = {"test", "tests", "testing"}
SIMILARITY_THRESHOLD = 0.65


def _is_relevant_python(path: str) -> bool:
    clean = Path(path)
    if clean.suffix != ".py":
        return False
    name = clean.name
    if name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py":
        return True
    return any(part.lower() in TEST_DIR_NAMES for part in clean.parts[:-1])


def _parse_python(path: str, data: bytes) -> ModuleInfo:
    encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
    text = data.decode(encoding)
    tree = ast.parse(text, filename=path, type_comments=True)
    return analyze_module(path, tree)


def _load_modules(snapshot: Snapshot) -> tuple[dict[str, ModuleInfo], list[Limitation], set[str]]:
    modules: dict[str, ModuleInfo] = {}
    limitations: list[Limitation] = []
    seen_python: set[str] = set()
    for path in snapshot.paths():
        if not _is_relevant_python(path):
            continue
        seen_python.add(path)
        try:
            data = snapshot.read(path)
            modules[path] = _parse_python(path, data)
        except GitError as exc:
            limitations.append(Limitation(path, "read_error", str(exc)))
        except (UnicodeDecodeError, SyntaxError, ValueError, LookupError) as exc:
            limitations.append(Limitation(path, "parse_error", f"Python test source could not be parsed: {type(exc).__name__}"))
    return modules, limitations, seen_python


def _load_configs(snapshot: Snapshot) -> tuple[dict[str, bytes], list[Limitation]]:
    present = set(snapshot.paths())
    result: dict[str, bytes] = {}
    limitations: list[Limitation] = []
    for name in CONFIG_NAMES:
        if name not in present:
            continue
        try:
            result[name] = snapshot.read(name)
        except GitError as exc:
            limitations.append(Limitation(name, "read_error", str(exc)))
    return result, limitations


def _preview_checks(items: list[str], limit: int = 5) -> list[str]:
    compact = [" ".join(item.split()) for item in items]
    return [item if len(item) <= 180 else item[:179] + "…" for item in compact[:limit]]


def _check_counter(function: FunctionInfo) -> Counter[tuple[str, str]]:
    return Counter((check.kind, check.normalized) for check in function.checks)


def _compare_assertions(old: FunctionInfo, new: FunctionInfo, *, helper_affected: list[str] | None = None) -> list[Finding]:
    before = len(old.checks)
    after = len(new.checks)
    old_counter = _check_counter(old)
    new_counter = _check_counter(new)
    evidence: dict = {
        "line": new.start,
        "before_count": before,
        "after_count": after,
        "base_lines": [old.start, old.end],
        "target_lines": [new.start, new.end],
    }
    if helper_affected is not None:
        evidence["affected_tests"] = helper_affected
    new_calls = sorted(new.called_names - old.called_names)
    if before > after and new_calls:
        # A test can legitimately move several asserts into a newly called helper.
        # Without following that helper into every file, a lower direct count is a
        # review clue rather than a confirmed removal.
        evidence["removed_count"] = before - after
        evidence["new_calls"] = new_calls[:5]
        return [Finding(
            "TD-C001", "clue", "Assertion structure changed", new.path,
            f"Counted checks decreased from {before} to {after}, but new call(s) appeared; assertions may have moved or been removed. Confirm the new structure still verifies the behavior.",
            symbol=new.qualname, evidence=evidence,
        )]
    if before > after:
        lost = old_counter - new_counter
        previews: list[str] = []
        for check in old.checks:
            key = (check.kind, check.normalized)
            if lost[key] > 0:
                previews.append(check.preview)
                lost[key] -= 1
        evidence["removed_count"] = before - after
        evidence["removed_examples"] = _preview_checks(previews, 3)
        what = "helper " + (old.qualname or "") if helper_affected is not None else "an existing test"
        return [Finding(
            "TD-F003", "fact", "Assertion checks reduced", new.path,
            f"{before - after} assertion check(s) were removed from {what} ({before} before, {after} after).",
            symbol=new.qualname, evidence=evidence,
        )]
    if (old_counter != new_counter) and (old_counter - new_counter):
        lost_keys = old_counter - new_counter
        gained_keys = new_counter - old_counter
        lost_examples = [check.preview for check in old.checks if lost_keys[(check.kind, check.normalized)] > 0]
        gained_examples = [check.preview for check in new.checks if gained_keys[(check.kind, check.normalized)] > 0]
        evidence["before_examples"] = _preview_checks(lost_examples, 3)
        evidence["after_examples"] = _preview_checks(gained_examples, 3)
        return [Finding(
            "TD-C001", "clue", "Assertion expressions changed", new.path,
            "Existing assertion expressions or expected values were rewritten; confirm the new expectations are still as strict and correct.",
            symbol=new.qualname, evidence=evidence,
        )]
    return []


def _compare_skip_markers(old: FunctionInfo, new: FunctionInfo) -> list[Finding]:
    findings: list[Finding] = []
    added = sorted(set(new.skip_marks) - set(old.skip_marks), key=lambda m: (m.kind, m.condition or ""))
    for mark in added:
        if mark.kind in {"skip", "xfail"}:
            label = "skip" if mark.kind == "skip" else "expected-failure (xfail)"
            findings.append(Finding(
                "TD-F004", "fact", "Unconditional skip or xfail added", new.path,
                f"An existing test received a new unconditional {label} marker.",
                symbol=new.qualname, evidence={"line": new.start, "marker": mark.kind},
            ))
        else:
            findings.append(Finding(
                "TD-C003", "clue", "Conditional skip or xfail added", new.path,
                "An existing test received a new conditional skip/xfail marker; confirm it still runs where intended.",
                symbol=new.qualname,
                evidence={"line": new.start, "marker": mark.kind, "condition": mark.condition},
            ))

    old_direct = sum(1 for call in old.skip_calls if call.mode == "direct")
    new_direct = sum(1 for call in new.skip_calls if call.mode == "direct")
    old_conditional = sum(1 for call in old.skip_calls if call.mode == "conditional")
    new_conditional = sum(1 for call in new.skip_calls if call.mode == "conditional")
    if new_direct > old_direct:
        added_calls = [call for call in new.skip_calls if call.mode == "direct"][old_direct:]
        findings.append(Finding(
            "TD-F004", "fact", "Unconditional skip or xfail added", new.path,
            f"An existing test gained {new_direct - old_direct} direct pytest skip/xfail exit(s).",
            symbol=new.qualname,
            evidence={"line": added_calls[0].line, "calls": [call.preview for call in added_calls], "before_count": old_direct, "after_count": new_direct},
        ))
    if new_conditional > old_conditional:
        added_calls = [call for call in new.skip_calls if call.mode == "conditional"][old_conditional:]
        findings.append(Finding(
            "TD-C003", "clue", "Conditional skip or xfail added", new.path,
            f"An existing test gained {new_conditional - old_conditional} conditional pytest skip/xfail exit(s); confirm the condition is intended.",
            symbol=new.qualname,
            evidence={"line": added_calls[0].line, "calls": [call.preview for call in added_calls], "before_count": old_conditional, "after_count": new_conditional},
        ))
    return findings


def _param_evidence(param: ParamSet) -> dict:
    return {"argnames": param.argnames, "case_count": sum(param.cases.values()), "dynamic": param.dynamic}


def _compare_params(old: FunctionInfo, new: FunctionInfo) -> list[Finding]:
    findings: list[Finding] = []
    matched_new: set[int] = set()
    for old_param in old.params:
        candidates = [(index, item) for index, item in enumerate(new.params) if item.argnames == old_param.argnames and index not in matched_new]
        if not candidates:
            if old_param.dynamic:
                findings.append(Finding(
                    "TD-C004", "clue", "Parametrization changed", new.path,
                    f"Dynamic parametrization for {old_param.argnames!r} is no longer present; confirm coverage was not reduced.",
                    symbol=new.qualname, evidence={"line": new.start, "before": _param_evidence(old_param), "after": None},
                ))
            else:
                before_cases = sum(old_param.cases.values())
                if before_cases > 1:
                    removed = before_cases - 1
                    findings.append(Finding(
                        "TD-F005", "fact", "Parametrized cases reduced", new.path,
                        f"A literal parametrization with {before_cases} cases is no longer applied; {removed} case(s) are no longer generated by it.",
                        symbol=new.qualname, evidence={"line": new.start, "argnames": old_param.argnames, "before_count": before_cases, "after_count": 1},
                    ))
            continue
        index, new_param = candidates[0]
        matched_new.add(index)
        if old_param.dynamic or new_param.dynamic:
            if old_param.dynamic != new_param.dynamic:
                findings.append(Finding(
                    "TD-C004", "clue", "Parametrization changed", new.path,
                    f"Parametrization for {old_param.argnames!r} changed to or from a dynamic expression; cases cannot be compared without running code.",
                    symbol=new.qualname, evidence={"line": new.start, "before": _param_evidence(old_param), "after": _param_evidence(new_param)},
                ))
            continue
        old_cases = old_param.cases
        new_cases = new_param.cases
        if old_cases == new_cases:
            continue
        removed = old_cases - new_cases
        added = new_cases - old_cases
        is_subset = not added
        if is_subset and removed:
            removed_count = sum(removed.values())
            previews = [old_param.previews[key] for key in sorted(removed)]
            findings.append(Finding(
                "TD-F005", "fact", "Parametrized cases reduced", new.path,
                f"Literal parametrization for {old_param.argnames!r} lost {removed_count} case(s) ({sum(old_cases.values())} before, {sum(new_cases.values())} after).",
                symbol=new.qualname,
                evidence={"line": new.start, "argnames": old_param.argnames, "removed_count": removed_count, "removed_examples": _preview_checks(previews),
                          "before_count": sum(old_cases.values()), "after_count": sum(new_cases.values())},
            ))
        elif removed:
            findings.append(Finding(
                "TD-C004", "clue", "Parametrization changed", new.path,
                f"The literal case set for {old_param.argnames!r} changed without being a strict reduction; confirm no coverage was lost.",
                symbol=new.qualname,
                evidence={"line": new.start, "before": _param_evidence(old_param), "after": _param_evidence(new_param),
                          "removed_count": sum(removed.values()), "added_count": sum(added.values())},
            ))
    return findings


def _compare_tests(old: FunctionInfo, new: FunctionInfo) -> list[Finding]:
    findings: list[Finding] = []
    findings.extend(_compare_assertions(old, new))
    findings.extend(_compare_skip_markers(old, new))
    findings.extend(_compare_params(old, new))
    before_mocks = len(old.mock_calls)
    after_mocks = len(new.mock_calls)
    if after_mocks > before_mocks:
        findings.append(Finding(
            "TD-C002", "clue", "Mocking or monkeypatching increased", new.path,
            f"An existing test gained {after_mocks - before_mocks} mock/monkeypatch call(s); confirm it still exercises real behavior where required.",
            symbol=new.qualname,
            evidence={"line": new.start, "before_count": before_mocks, "after_count": after_mocks,
                      "added_examples": _preview_checks([call.preview for call in new.mock_calls[before_mocks:]], 3)},
        ))
    return findings


def analyze(base: Snapshot, target: Target) -> tuple[list[Finding], list[Limitation]]:
    findings: list[Finding] = []
    limitations: list[Limitation] = []
    base_modules, base_limits, _ = _load_modules(base)
    target_modules, target_limits, target_seen = _load_modules(target.snapshot)
    limitations.extend(base_limits)
    limitations.extend(target_limits)

    base_tests = {test_id: test for module in base_modules.values() for test_id, test in module.tests.items()}
    target_tests = {test_id: test for module in target_modules.values() for test_id, test in module.tests.items()}

    for test_id in sorted(set(base_tests) & set(target_tests)):
        findings.extend(_compare_tests(base_tests[test_id], target_tests[test_id]))

    # If a target file exists but could not be parsed, its tests are unknown, not
    # removed. The parse limitation makes the report incomplete instead.
    unreadable_targets = target_seen - set(target_modules)
    missing = [base_tests[test_id] for test_id in sorted(set(base_tests) - set(target_tests))
               if base_tests[test_id].path not in unreadable_targets]
    added = [target_tests[test_id] for test_id in sorted(set(target_tests) - set(base_tests))]

    # An identical body under a new name/path is a rename or move, not a lost test.
    base_by_body: dict[str, list[FunctionInfo]] = defaultdict(list)
    target_by_body: dict[str, list[FunctionInfo]] = defaultdict(list)
    for test in missing:
        base_by_body[test.body_fingerprint].append(test)
    for test in added:
        target_by_body[test.body_fingerprint].append(test)
    used_missing: set[str] = set()
    used_added: set[str] = set()
    for fingerprint, old_items in base_by_body.items():
        new_items = target_by_body.get(fingerprint, [])
        if len(old_items) == 1 and len(new_items) == 1:
            old, new = old_items[0], new_items[0]
            used_missing.add(old.test_id)
            used_added.add(new.test_id)
            findings.extend(_compare_tests(old, new))

    remaining_old = [item for item in missing if item.test_id not in used_missing]
    remaining_new = [item for item in added if item.test_id not in used_added]
    similar_pairs: list[tuple[float, FunctionInfo, FunctionInfo]] = []
    for old in remaining_old:
        for new in remaining_new:
            size_ratio = min(len(old.body_dump), len(new.body_dump)) / max(1, max(len(old.body_dump), len(new.body_dump)))
            if size_ratio < SIMILARITY_THRESHOLD - 0.15:
                continue
            ratio = difflib.SequenceMatcher(None, old.body_dump, new.body_dump, autojunk=False).ratio()
            if ratio >= SIMILARITY_THRESHOLD:
                similar_pairs.append((ratio, old, new))
    paired_old: set[str] = set()
    paired_new: set[str] = set()
    for ratio, old, new in sorted(similar_pairs, key=lambda item: (-item[0], item[1].test_id, item[2].test_id)):
        if old.test_id in paired_old or new.test_id in paired_new:
            continue
        paired_old.add(old.test_id)
        paired_new.add(new.test_id)
        findings.append(Finding(
            "TD-C005", "clue", "Test rewritten with a similar body", new.path,
            "An added test closely resembles a test that is no longer present; confirm whether this was an intended rename/rewrite or lost coverage.",
            symbol=new.qualname,
            evidence={"line": new.start, "removed_test": {"path": old.path, "symbol": old.qualname}, "added_test": {"path": new.path, "symbol": new.qualname}, "similarity": round(ratio, 3)},
        ))

    truly_removed = [item for item in remaining_old if item.test_id not in paired_old]
    removed_by_file: dict[str, list[FunctionInfo]] = defaultdict(list)
    for item in truly_removed:
        removed_by_file[item.path].append(item)
    for path, items in sorted(removed_by_file.items()):
        if path not in target_seen:
            findings.append(Finding(
                "TD-F002", "fact", "Test file removed", path,
                f"A test file containing {len(items)} existing test(s) is no longer present in the target.",
                evidence={"tests_removed": [item.qualname for item in sorted(items, key=lambda x: x.qualname)]},
            ))
        else:
            for item in sorted(items, key=lambda x: x.qualname):
                findings.append(Finding(
                    "TD-F001", "fact", "Existing test removed", path,
                    "An existing test function or method is no longer present in this file.",
                    symbol=item.qualname,
                    evidence={"base_lines": [item.start, item.end], "line": item.start},
                ))

    # Assertion helpers are compared in place. Findings name the target tests still
    # calling them, so an assertion removed inside shared test infrastructure is visible.
    for path in sorted(set(base_modules) & set(target_modules)):
        old_module = base_modules[path]
        new_module = target_modules[path]
        for qualname in sorted(set(old_module.functions) & set(new_module.functions)):
            old_func = old_module.functions[qualname]
            new_func = new_module.functions[qualname]
            if old_func.is_test or new_func.is_test:
                continue
            old_checks = len(old_func.checks)
            new_checks = len(new_func.checks)
            if old_checks == 0 and new_checks == 0:
                continue
            if old_checks > new_checks:
                findings.extend(_compare_assertions(old_func, new_func, helper_affected=affected_tests(new_module, qualname)))
            elif old_checks == new_checks and _check_counter(old_func) != _check_counter(new_func):
                findings.extend(_compare_assertions(old_func, new_func, helper_affected=affected_tests(new_module, qualname)))

    base_configs, base_config_limits = _load_configs(base)
    target_configs, target_config_limits = _load_configs(target.snapshot)
    limitations.extend(base_config_limits)
    limitations.extend(target_config_limits)
    config_findings, config_limits = compare_configs(base_configs, target_configs)
    findings.extend(config_findings)
    limitations.extend(config_limits)
    return findings, limitations


def run_check(repo: Path, base_ref: str, base_commit: str, target: Target) -> Report:
    from .gitread import CommitSnapshot

    baseline = CommitSnapshot(repo, base_commit)
    findings, limitations = analyze(baseline, target)
    report = Report(
        base_ref=base_ref,
        base_commit=base_commit,
        target_kind=target.kind,
        target_label=target.label,
        target_commit=target.commit,
        findings=findings,
        limitations=limitations,
    )
    report.finalize()
    return report
