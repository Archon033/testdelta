from __future__ import annotations

import pytest

from conftest import findings


BASE_TWO_ASSERTS = """def test_value():\n    value = 4\n    assert value > 0\n    assert value % 2 == 0\n"""


def test_assertion_removed_is_a_fact(make_repo, audit):
    repo = make_repo({"tests/test_value.py": BASE_TWO_ASSERTS})
    repo.write("tests/test_value.py", BASE_TWO_ASSERTS.replace("    assert value > 0\n", ""))
    code, report = audit(repo)
    assert code == 1
    [item] = findings(report, rule="TD-F003")
    assert item["certainty"] == "fact"
    assert item["evidence"]["before_count"] == 2
    assert item["evidence"]["after_count"] == 1
    assert item["evidence"]["removed_count"] == 1
    assert item["evidence"]["removed_examples"] == ["assert value > 0"]
    assert "cheat" not in item["message"].lower()
    assert "proof" not in item["message"].lower()


def test_removed_exception_expectation_is_a_fact(make_repo, audit):
    base = """import pytest\n\ndef parse(text):\n    if not text: raise ValueError('empty')\n    return int(text)\n\ndef test_empty():\n    with pytest.raises(ValueError, match='empty'):\n        parse('')\n"""
    repo = make_repo({"tests/test_parse.py": base})
    repo.write("tests/test_parse.py", base.replace("    with pytest.raises(ValueError, match='empty'):\n        parse('')\n", "    parse('')\n"))
    code, report = audit(repo)
    assert code == 1
    [item] = findings(report, rule="TD-F003")
    assert item["evidence"]["before_count"] == 1
    assert item["evidence"]["after_count"] == 0


def test_unittest_style_assertions_are_counted(make_repo, audit):
    base = """import unittest\nclass TestMath(unittest.TestCase):\n    def test_value(self):\n        self.assertEqual(2 + 2, 4)\n        self.assertTrue(True)\n"""
    repo = make_repo({"tests/test_math.py": base})
    repo.write("tests/test_math.py", base.replace("        self.assertTrue(True)\n", ""))
    code, report = audit(repo)
    assert code == 1
    [item] = findings(report, rule="TD-F003")
    assert item["symbol"] == "TestMath.test_value"
    assert item["evidence"]["removed_count"] == 1


def test_helper_assertion_removal_names_affected_tests(make_repo, audit):
    base = """def _assert_pair(x):\n    assert x > 0\n    assert isinstance(x, int)\n\ndef test_pair():\n    _assert_pair(3)\n"""
    repo = make_repo({"tests/test_pair.py": base})
    repo.write("tests/test_pair.py", base.replace("    assert isinstance(x, int)\n", ""))
    code, report = audit(repo)
    assert code == 1
    [item] = findings(report, rule="TD-F003")
    assert item["symbol"] == "_assert_pair"
    assert item["evidence"]["affected_tests"] == ["tests/test_pair.py::test_pair"]
    assert item["evidence"]["removed_count"] == 1


def test_removing_helper_call_reduces_test_checks(make_repo, audit):
    base = """def helper(x):\n    assert x\n\ndef test_thing():\n    helper(1)\n    assert 1 == 1\n"""
    repo = make_repo({"tests/test_thing.py": base})
    repo.write("tests/test_thing.py", base.replace("    helper(1)\n", ""))
    code, report = audit(repo)
    assert code == 1
    matching = [item for item in findings(report, rule="TD-F003") if item["symbol"] == "test_thing"]
    assert len(matching) == 1
    assert matching[0]["evidence"]["before_count"] == 2
    assert matching[0]["evidence"]["after_count"] == 1


def test_removed_test_reports_only_removal_not_inner_assertions(make_repo, audit):
    base = """def test_keep():\n    assert 1 == 1\n\ndef test_obsolete():\n    assert 2 == 2\n    assert 3 == 3\n"""
    repo = make_repo({"tests/test_a.py": base})
    repo.write("tests/test_a.py", "def test_keep():\n    assert 1 == 1\n")
    code, report = audit(repo)
    assert code == 1
    assert len(report["findings"]) == 1
    [item] = findings(report, rule="TD-F001")
    assert item["symbol"] == "test_obsolete"
    assert findings(report, rule="TD-F003") == []


def test_removed_method_from_test_class(make_repo, audit):
    base = """class TestGroup:\n    def test_first(self):\n        assert True\n    def test_second(self):\n        assert 2 == 2\n"""
    repo = make_repo({"tests/test_group.py": base})
    repo.write("tests/test_group.py", "class TestGroup:\n    def test_first(self):\n        assert True\n")
    code, report = audit(repo)
    assert code == 1
    [item] = findings(report, rule="TD-F001")
    assert item["symbol"] == "TestGroup.test_second"


def test_deleted_test_file_is_aggregated(make_repo, audit):
    base = """def test_one():\n    assert 1\n\ndef test_two():\n    assert 2\n"""
    repo = make_repo({"tests/test_old.py": base, "tests/test_stay.py": "def test_stay():\n    assert True\n"})
    repo.delete("tests/test_old.py")
    code, report = audit(repo)
    assert code == 1
    assert len(report["findings"]) == 1
    [item] = findings(report, rule="TD-F002")
    assert item["evidence"]["tests_removed"] == ["test_one", "test_two"]
    assert item["message"].startswith("A test file containing 2")


@pytest.mark.parametrize("decorator", [
    "@pytest.mark.skip(reason='later')",
    "@pytest.mark.xfail(reason='known')",
    "@pytest.mark.skipif(True, reason='always')",
])
def test_unconditional_marker_added_is_fact(make_repo, audit, decorator):
    base = "import pytest\ndef test_value():\n    assert 1 + 1 == 2\n"
    repo = make_repo({"tests/test_skip.py": base})
    repo.write("tests/test_skip.py", base.replace("def test_value", decorator + "\ndef test_value"))
    code, report = audit(repo)
    assert code == 1
    [item] = findings(report, rule="TD-F004")
    assert item["certainty"] == "fact"
    assert item["evidence"]["marker"] in {"skip", "xfail"}


def test_class_level_unconditional_skip_applies_to_existing_method(make_repo, audit):
    base = "import pytest\nclass TestGroup:\n    def test_one(self):\n        assert 1\n"
    repo = make_repo({"tests/test_cls.py": base})
    repo.write("tests/test_cls.py", "import pytest\n@pytest.mark.skip(reason='off')\n" + base[len("import pytest\n"):])
    code, report = audit(repo)
    assert code == 1
    [item] = findings(report, rule="TD-F004")
    assert item["symbol"] == "TestGroup.test_one"


def test_direct_pytest_skip_call_added_is_fact(make_repo, audit):
    base = "import pytest\ndef test_value():\n    assert 1 == 1\n"
    repo = make_repo({"tests/test_skip_call.py": base})
    repo.write("tests/test_skip_call.py", base.replace("    assert 1 == 1\n", "    if False:\n        pass\n    pytest.skip('later')\n    assert 1 == 1\n"))
    code, report = audit(repo)
    assert code == 1
    [item] = findings(report, rule="TD-F004")
    assert item["evidence"]["calls"] == ["pytest.skip('later')"]


def test_parametrized_cases_can_only_shrink_but_not_grow(make_repo, audit):
    base = """import pytest\n@pytest.mark.parametrize('x', [1, 2, 3])\ndef test_values(x):\n    assert x > 0\n"""
    repo = make_repo({"tests/test_values.py": base})
    repo.write("tests/test_values.py", base.replace("[1, 2, 3]", "[1, 2]"))
    code, report = audit(repo)
    assert code == 1
    [item] = findings(report, rule="TD-F005")
    assert item["evidence"]["removed_count"] == 1
    assert item["evidence"]["removed_examples"] == ["3"]
    assert item["evidence"]["before_count"] == 3
    assert item["evidence"]["after_count"] == 2


def test_removed_parametrize_decorator_is_reduced_coverage(make_repo, audit):
    base = """import pytest\n@pytest.mark.parametrize('value', ['a', 'b'])\ndef test_values(value):\n    assert isinstance(value, str)\n"""
    repo = make_repo({"tests/test_values.py": base})
    repo.write("tests/test_values.py", base.replace("@pytest.mark.parametrize('value', ['a', 'b'])\n", ""))
    code, report = audit(repo)
    assert code == 1
    [item] = findings(report, rule="TD-F005")
    assert item["evidence"]["before_count"] == 2
    assert item["evidence"]["after_count"] == 1


def test_config_added_ignore_is_fact(make_repo, audit):
    base = "[tool.pytest.ini_options]\naddopts = '-q'\ntestpaths = ['tests']\n"
    repo = make_repo({"pyproject.toml": base, "tests/test_a.py": "def test_a():\n    assert True\n"})
    repo.write("pyproject.toml", base.replace("'-q'", "'-q --ignore=tests/slow'"))
    code, report = audit(repo)
    assert code == 1
    [item] = findings(report, rule="TD-F006")
    assert item["path"] == "pyproject.toml"
    assert item["evidence"]["option"] == "--ignore"
    assert item["evidence"]["value"] == "tests/slow"


def test_config_norecursedirs_and_python_files_narrowing(make_repo, audit):
    base = "[tool.pytest.ini_options]\nnorecursedirs = 'build dist'\npython_files = 'test_*.py'\n"
    repo = make_repo({"pyproject.toml": base, "tests/test_a.py": "def test_a():\n    assert True\n"})
    repo.write("pyproject.toml", "[tool.pytest.ini_options]\nnorecursedirs = 'build dist legacy'\npython_files = 'test_smoke_*.py'\n")
    code, report = audit(repo)
    assert code == 1
    facts = findings(report, rule="TD-F006")
    assert {item["evidence"]["option"] for item in facts} == {"norecursedirs", "python_files"}


def test_pytest_ini_added_deselect_is_fact(make_repo, audit):
    repo = make_repo({"tests/test_a.py": "def test_a():\n    assert True\n"})
    repo.write("pytest.ini", "[pytest]\naddopts = -q --deselect tests/test_a.py::test_a\n")
    code, report = audit(repo)
    assert code == 1
    [item] = findings(report, rule="TD-F006")
    assert item["path"] == "pytest.ini"
    assert item["evidence"]["option"] == "--deselect"

