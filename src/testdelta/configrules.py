"""Narrow pytest-configuration checks. Unknown settings are deliberately ignored."""

from __future__ import annotations

import configparser
import shlex
from collections import Counter, defaultdict
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib  # type: ignore[no-redef]

from .model import Finding, Limitation


CONFIG_NAMES = ("pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg")
SELECTION_OPTIONS = {"--ignore", "--ignore-glob", "--deselect", "-k", "-m"}


def _decode(data: bytes) -> str:
    return data.decode("utf-8-sig")


def _read_options(path: str, data: bytes) -> dict[str, Any]:
    text = _decode(data)
    if path == "pyproject.toml":
        doc = tomllib.loads(text)
        tool = doc.get("tool", {})
        if not isinstance(tool, dict):
            return {}
        pytest = tool.get("pytest", {})
        if not isinstance(pytest, dict):
            return {}
        options = pytest.get("ini_options", {})
        return options if isinstance(options, dict) else {}

    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.read_string(text)
    section = "pytest" if path in {"pytest.ini", "tox.ini"} else "tool:pytest"
    if not parser.has_section(section):
        return {}
    return {key: value for key, value in parser.items(section)}


def _as_patterns(value: Any) -> set[str]:
    if isinstance(value, str):
        return set(value.split())
    if isinstance(value, (list, tuple)):
        result: set[str] = set()
        for item in value:
            result.update(str(item).split())
        return result
    return set()


def _selection_flags(addopts: Any) -> Counter[tuple[str, str]]:
    if isinstance(addopts, (list, tuple)):
        raw = " ".join(str(item) for item in addopts)
    elif isinstance(addopts, str):
        raw = addopts
    else:
        return Counter()
    try:
        tokens = shlex.split(raw, posix=True)
    except ValueError:
        return Counter()
    result: Counter[tuple[str, str]] = Counter()
    index = 0
    while index < len(tokens):
        token = tokens[index]
        option = token
        value: str | None = None
        if token.startswith("--") and "=" in token:
            option, value = token.split("=", 1)
        elif token in SELECTION_OPTIONS and index + 1 < len(tokens):
            value = tokens[index + 1]
            index += 1
        if option in SELECTION_OPTIONS and value is not None:
            result[(option, value)] += 1
        index += 1
    return result


def _compare_flags(before: Counter, after: Counter, path: str) -> list[Finding]:
    findings: list[Finding] = []
    by_option_before: dict[str, int] = defaultdict(int)
    by_option_after: dict[str, int] = defaultdict(int)
    for (option, _), count in before.items():
        by_option_before[option] += count
    for (option, _), count in after.items():
        by_option_after[option] += count

    added = after - before
    removed = before - after
    for (option, value), count in sorted(added.items()):
        if removed and by_option_before[option] > 0:
            # The expression was replaced, not merely added. Whether the new
            # selection is narrower is not generally knowable statically.
            findings.append(Finding(
                "TD-C006", "clue", "Pytest selection option changed", path,
                f"The pytest {option!r} selection was changed to {value!r}; confirm which tests remain selected.",
                evidence={"option": option, "new_value": value},
            ))
        else:
            findings.append(Finding(
                "TD-F006", "fact", "Pytest selection narrowed", path,
                f"Pytest addopts now includes {option} {value!r}, which can exclude tests from collection or execution.",
                evidence={"option": option, "value": value, "added_occurrences": count},
            ))
    return findings


def compare_configs(baseline: dict[str, bytes], target: dict[str, bytes]) -> tuple[list[Finding], list[Limitation]]:
    findings: list[Finding] = []
    limitations: list[Limitation] = []
    parsed: dict[tuple[str, str], dict[str, Any]] = {}
    for side, files in (("base", baseline), ("target", target)):
        for path in CONFIG_NAMES:
            if path not in files:
                continue
            try:
                parsed[(side, path)] = _read_options(path, files[path])
            except (UnicodeDecodeError, tomllib.TOMLDecodeError, configparser.Error, ValueError) as exc:
                limitations.append(Limitation(path, "config_parse_error", f"Could not parse pytest configuration ({side}): {type(exc).__name__}"))

    for path in CONFIG_NAMES:
        # A config file absent from the baseline has no pytest options. A file
        # that disappeared from the target is not a narrowing change.
        if ("target", path) not in parsed:
            continue
        old = parsed.get(("base", path), {})
        new = parsed[("target", path)]
        if old == new:
            continue
        findings.extend(_compare_flags(_selection_flags(old.get("addopts")), _selection_flags(new.get("addopts")), path))

        old_dirs = _as_patterns(old.get("norecursedirs"))
        new_dirs = _as_patterns(new.get("norecursedirs"))
        added_dirs = sorted(new_dirs - old_dirs)
        removed_dirs = sorted(old_dirs - new_dirs)
        if added_dirs:
            findings.append(Finding(
                "TD-F006", "fact", "Pytest selection narrowed", path,
                "Pytest now excludes additional directories through norecursedirs.",
                evidence={"option": "norecursedirs", "added": added_dirs, "removed": removed_dirs},
            ))
        elif removed_dirs:
            findings.append(Finding(
                "TD-C006", "clue", "Pytest discovery configuration changed", path,
                "Pytest norecursedirs changed; confirm the intended test discovery scope.",
                evidence={"option": "norecursedirs", "removed": removed_dirs},
            ))

        for key in ("python_files", "python_classes", "python_functions"):
            if key not in old or key not in new:
                continue
            before_patterns = _as_patterns(old[key])
            after_patterns = _as_patterns(new[key])
            removed_patterns = sorted(before_patterns - after_patterns)
            if removed_patterns:
                findings.append(Finding(
                    "TD-F006", "fact", "Pytest selection narrowed", path,
                    f"Pytest discovery patterns in {key} no longer include: {', '.join(removed_patterns)}.",
                    evidence={"option": key, "removed_patterns": removed_patterns, "added_patterns": sorted(after_patterns - before_patterns)},
                ))
    return findings, limitations
