"""Static pytest source inventory. This module parses text and never imports target code."""

from __future__ import annotations

import ast
import copy
import hashlib
from collections import Counter
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Check:
    kind: str
    line: int
    normalized: str
    preview: str


@dataclass(frozen=True)
class SkipMark:
    kind: str
    condition: str | None = None


@dataclass(frozen=True)
class SkipCall:
    mode: str
    line: int
    preview: str


@dataclass
class ParamSet:
    argnames: str
    cases: Counter[str] = field(default_factory=Counter)
    previews: dict[str, str] = field(default_factory=dict)
    dynamic: bool = False


@dataclass
class FunctionInfo:
    path: str
    qualname: str
    name: str
    is_test: bool
    start: int
    end: int
    direct_checks: list[Check]
    checks: list[Check]
    helper_targets: set[str]
    called_names: frozenset[str]
    skip_marks: list[SkipMark]
    skip_calls: list[SkipCall]
    mock_calls: list[Check]
    params: list[ParamSet]
    body_dump: str
    body_fingerprint: str

    @property
    def test_id(self) -> str:
        return f"{self.path}::{self.qualname}"


@dataclass
class ModuleInfo:
    path: str
    functions: dict[str, FunctionInfo]
    tests: dict[str, FunctionInfo]


def _preview(text: str, limit: int = 180) -> str:
    compact = " ".join(text.split())
    return compact if len(compact) <= limit else compact[: limit - 3] + "..."


def _expr_preview(node: ast.AST) -> str:
    try:
        return _preview(ast.unparse(node))
    except Exception:
        return node.__class__.__name__


def _norm(node: ast.AST) -> str:
    try:
        return ast.unparse(node)
    except Exception:
        return ast.dump(node, include_attributes=False)


class _Imports:
    def __init__(self, tree: ast.Module) -> None:
        self.modules: dict[str, str] = {}
        self.symbols: dict[str, str] = {}
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.modules[alias.asname or alias.name.split(".")[0]] = alias.name if alias.asname else alias.name.split(".")[0]
            elif isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    self.symbols[alias.asname or alias.name] = f"{node.module}.{alias.name}"

    def dotted(self, node: ast.AST) -> str | None:
        parts: list[str] = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            base = self.modules.get(node.id, self.symbols.get(node.id, node.id))
            return ".".join([base, *reversed(parts)])
        return None

    def local_callee(self, call: ast.Call) -> str | None:
        return call.func.id if isinstance(call.func, ast.Name) else None


def _literal(node: ast.AST):
    try:
        return True, ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return False, None


def _decorator_name(dec: ast.AST, imports: _Imports) -> tuple[str | None, ast.Call | None]:
    call = dec if isinstance(dec, ast.Call) else None
    target = dec.func if isinstance(dec, ast.Call) else dec
    return imports.dotted(target), call


def _decorator_effect(dec: ast.AST, imports: _Imports) -> tuple[list[SkipMark], list[ParamSet]]:
    marks: list[SkipMark] = []
    params: list[ParamSet] = []
    name, call = _decorator_name(dec, imports)
    if not name:
        return marks, params
    arguments = call.args if call else []
    keywords = {kw.arg: kw.value for kw in call.keywords if kw.arg} if call else {}

    def condition_of(index: int, keyword: str = "condition") -> ast.AST | None:
        if len(arguments) > index:
            return arguments[index]
        return keywords.get(keyword)

    if name == "pytest.mark.skip":
        marks.append(SkipMark("skip"))
    elif name == "pytest.mark.skipif":
        cond = condition_of(0)
        if cond is not None:
            ok, value = _literal(cond)
            if ok and bool(value):
                marks.append(SkipMark("skip"))
            elif not (ok and value is False):
                marks.append(SkipMark("conditional_skip", _norm(cond)))
    elif name == "pytest.mark.xfail":
        cond = condition_of(0, "condition")
        if cond is None:
            marks.append(SkipMark("xfail"))
        else:
            ok, value = _literal(cond)
            if ok and value is True:
                marks.append(SkipMark("xfail"))
            elif not (ok and value is False):
                marks.append(SkipMark("conditional_xfail", _norm(cond)))
    elif name == "pytest.mark.parametrize" and len(arguments) >= 2:
        ok_names, names_value = _literal(arguments[0])
        if ok_names and isinstance(names_value, (str, list, tuple)):
            if isinstance(names_value, str):
                argnames = ",".join(part.strip() for part in names_value.split(","))
            else:
                argnames = ",".join(str(part).strip() for part in names_value)
            param = ParamSet(argnames=argnames)
            values = arguments[1]
            if isinstance(values, (ast.List, ast.Tuple, ast.Set)):
                for element in values.elts:
                    ok, literal = _literal(element)
                    if not ok:
                        param.dynamic = True
                        break
                    # Include type in the key so True and 1 do not collapse in a Counter.
                    key = repr((type(literal).__name__, literal))
                    param.cases[key] += 1
                    param.previews[key] = _expr_preview(element)
            else:
                param.dynamic = True
            params.append(param)
    elif name in ("unittest.skip", "pytest.mark.unittest_skip"):
        marks.append(SkipMark("skip"))
    elif name in ("unittest.skipIf", "unittest.skipUnless"):
        cond = condition_of(0)
        expected_when_present = name.endswith("skipIf")
        if cond is not None:
            ok, value = _literal(cond)
            if ok:
                if bool(value) == expected_when_present:
                    marks.append(SkipMark("skip"))
            else:
                marks.append(SkipMark("conditional_skip", _norm(cond)))
    elif name == "unittest.expectedFailure":
        marks.append(SkipMark("xfail"))
    return marks, params


class _FunctionVisitor(ast.NodeVisitor):
    """Collect checks, calls and skips inside one function, excluding nested definitions."""

    def __init__(self, imports: _Imports) -> None:
        self.imports = imports
        self.depth = 0
        self.conditional = 0
        self.direct_checks: list[Check] = []
        self.local_calls: list[Check] = []
        self.mock_calls: list[Check] = []
        self.skip_calls: list[SkipCall] = []

    def _add_check(self, kind: str, node: ast.AST, normalized: str | None = None) -> None:
        self.direct_checks.append(Check(kind, getattr(node, "lineno", 0), normalized or _norm(node), _expr_preview(node)))

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        if self.depth == 0:
            self.depth += 1
            for stmt in node.body:
                self.visit(stmt)
            self.depth -= 1

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.visit_FunctionDef(node)  # type: ignore[arg-type]

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        return

    def visit_Assert(self, node: ast.Assert) -> None:
        self._add_check("assert", node, _norm(node.test))
        self.generic_visit(node)

    def _control(self, node: ast.AST, fields: tuple[str, ...]) -> None:
        # Tests in the headers and unconditional bodies are visited too; skips in
        # any nested control-flow construct are never called unconditional here.
        self.conditional += 1
        for field_name in fields:
            value = getattr(node, field_name, None)
            if isinstance(value, ast.AST):
                self.visit(value)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, ast.AST):
                        self.visit(item)
        self.conditional -= 1

    def visit_If(self, node: ast.If) -> None:
        self.conditional += 1
        self.visit(node.test)
        self.conditional -= 1
        self._control(node, ("body", "orelse"))

    def visit_For(self, node: ast.For) -> None:
        self._control(node, ("target", "iter", "body", "orelse"))

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self._control(node, ("target", "iter", "body", "orelse"))

    def visit_While(self, node: ast.While) -> None:
        self._control(node, ("test", "body", "orelse"))

    def visit_Try(self, node: ast.Try) -> None:
        self._control(node, ("body", "handlers", "orelse", "finalbody"))

    def visit_With(self, node: ast.With) -> None:
        self._control(node, ("items", "body"))

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        self._control(node, ("items", "body"))

    def visit_Match(self, node: ast.Match) -> None:
        if hasattr(ast, "Match"):
            self._control(node, ("subject", "cases"))

    def visit_Call(self, node: ast.Call) -> None:
        name = self.imports.dotted(node.func) or ""
        local = self.imports.local_callee(node)
        if local:
            self.local_calls.append(Check("helper_call", node.lineno, local, _expr_preview(node)))
        if name in ("pytest.raises", "pytest.warns", "pytest.deprecated_call"):
            self._add_check("expects", node, _norm(node))
        elif name.startswith("unittest.mock.") and name.rsplit(".", 1)[-1] in {"patch", "patch.object", "patch.dict"}:
            self._add_mock(node, name)
        elif isinstance(node.func, ast.Attribute):
            method = node.func.attr
            base = self.imports.dotted(node.func.value) or ""
            if method.startswith("assert") and (base in {"self", "np.testing", "numpy.testing"} or base.endswith("TestCase")):
                self._add_check("assertion_call", node, _norm(node))
            elif base == "numpy.testing" and method.startswith("assert_"):
                self._add_check("assertion_call", node, _norm(node))
            elif method.startswith("assert_"):
                self._add_check("assertion_call", node, _norm(node))
            mock_base = base.split(".")[-1]
            if method in {"patch", "setattr", "delattr", "setitem", "delitem", "setenv", "delenv", "chdir", "syspath_prepend"} and mock_base in {"mock", "mocker", "monkeypatch", "patch"}:
                self._add_mock(node, f"{mock_base}.{method}")
        elif local in {"patch", "Mock", "MagicMock", "AsyncMock", "PropertyMock"} and self.imports.symbols.get(local, "").startswith("unittest.mock."):
            self._add_mock(node, self.imports.symbols[local])

        if name in {"pytest.skip", "pytest.xfail"}:
            mode = "conditional" if self.conditional else "direct"
            self.skip_calls.append(SkipCall(mode, node.lineno, _expr_preview(node)))
        self.generic_visit(node)

    def _add_mock(self, node: ast.Call, label: str) -> None:
        self.mock_calls.append(Check("mock", node.lineno, label, _expr_preview(node)))


def _strip_docstring(body: list[ast.stmt]) -> list[ast.stmt]:
    result = list(body)
    if result and isinstance(result[0], ast.Expr) and isinstance(result[0].value, ast.Constant) and isinstance(result[0].value.value, str):
        result = result[1:]
    return result or [ast.Pass()]


def _body_dump(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    body = copy.deepcopy(_strip_docstring(node.body))
    module = ast.Module(body=body, type_ignores=[])
    return ast.dump(module, annotate_fields=True, include_attributes=False)


def analyze_module(path: str, tree: ast.Module) -> ModuleInfo:
    imports = _Imports(tree)
    raw: dict[str, tuple[ast.FunctionDef | ast.AsyncFunctionDef, bool, list[SkipMark], list[ParamSet]]] = {}

    def add_function(node: ast.FunctionDef | ast.AsyncFunctionDef, qualname: str, is_test: bool, class_marks: list[SkipMark], class_params: list[ParamSet]) -> None:
        marks = list(class_marks)
        params = list(class_params)
        for dec in node.decorator_list:
            new_marks, new_params = _decorator_effect(dec, imports)
            marks.extend(new_marks)
            params.extend(new_params)
        raw[qualname] = (node, is_test, marks, params)

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            add_function(node, node.name, node.name.startswith("test_"), [], [])
        elif isinstance(node, ast.ClassDef):
            class_marks: list[SkipMark] = []
            class_params: list[ParamSet] = []
            for dec in node.decorator_list:
                marks, params = _decorator_effect(dec, imports)
                class_marks.extend(marks)
                class_params.extend(params)
            is_test_class = node.name.startswith("Test")
            for member in node.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    add_function(member, f"{node.name}.{member.name}", is_test_class and member.name.startswith("test_"), class_marks, class_params)

    visitor_results: dict[str, _FunctionVisitor] = {}
    for qualname, (node, _, _, _) in raw.items():
        visitor = _FunctionVisitor(imports)
        visitor.visit_FunctionDef(node)  # type: ignore[arg-type]
        visitor_results[qualname] = visitor

    # Find local helpers that carry checks, directly or transitively.
    bearing: set[str] = {q for q, v in visitor_results.items() if v.direct_checks}
    changed = True
    while changed:
        changed = False
        for q, v in visitor_results.items():
            if q not in bearing and any(call.normalized in bearing for call in v.local_calls):
                bearing.add(q)
                changed = True

    functions: dict[str, FunctionInfo] = {}
    for qualname, (node, is_test, marks, params) in raw.items():
        visitor = visitor_results[qualname]
        helper_checks = [call for call in visitor.local_calls if call.normalized in bearing]
        helper_targets = {call.normalized for call in helper_checks}
        checks = list(visitor.direct_checks) + helper_checks
        body_dump = _body_dump(node)
        functions[qualname] = FunctionInfo(
            path=path,
            qualname=qualname,
            name=node.name,
            is_test=is_test,
            start=node.lineno,
            end=getattr(node, "end_lineno", None) or node.lineno,
            direct_checks=list(visitor.direct_checks),
            checks=checks,
            helper_targets=helper_targets,
            called_names=frozenset(call.normalized for call in visitor.local_calls),
            skip_marks=sorted(set(marks), key=lambda m: (m.kind, m.condition or "")),
            skip_calls=list(visitor.skip_calls),
            mock_calls=list(visitor.mock_calls),
            params=params,
            body_dump=body_dump,
            body_fingerprint=hashlib.sha256(body_dump.encode("utf-8")).hexdigest(),
        )
    tests = {f.test_id: f for f in functions.values() if f.is_test}
    return ModuleInfo(path=path, functions=functions, tests=tests)


def affected_tests(module: ModuleInfo, helper_name: str) -> list[str]:
    affected: list[str] = []
    for test_id, test in module.tests.items():
        seen: set[str] = set()
        stack = list(test.helper_targets)
        found = False
        while stack:
            name = stack.pop()
            if name in seen:
                continue
            seen.add(name)
            if name == helper_name:
                found = True
                break
            helper = module.functions.get(name)
            if helper is not None:
                stack.extend(helper.helper_targets)
        if found:
            affected.append(test_id)
    return sorted(affected)
