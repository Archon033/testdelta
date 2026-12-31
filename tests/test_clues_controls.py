from __future__ import annotations

import pytest

from conftest import findings


def test_changed_expected_value_is_only_a_clue(make_repo, audit):
    base = "def test_value():\n    assert compute() == 10\n"
    repo = make_repo({"tests/test_value.py": base})
    repo.write("tests/test_value.py", base.replace("== 10", "== 11"))
    code, report = audit(repo)
    assert code == 1
    assert report["summary"]["facts"] == 0
    [item] = findings(report, rule="TD-C001")
    assert item["certainty"] == "clue"
    assert "confirm" in item["message"].lower()
    assert item["evidence"]["before_examples"] == ["assert compute() == 10"]
    assert item["evidence"]["after_examples"] == ["assert compute() == 11"]


def test_replacing_one_assert_with_a_broader_one_is_not_a_fact(make_repo, audit):
    base = "def test_value(x):\n    assert x is not None\n"
    repo = make_repo({"tests/test_value.py": base})
    repo.write("tests/test_value.py", "def test_value(x):\n    assert x is not None or True\n")
    code, report = audit(repo)
    assert code == 1
    assert findings(report, certainty="fact") == []
    assert len(findings(report, rule="TD-C001")) == 1


def test_adding_a_conditional_skip_is_a_clue(make_repo, audit):
    base = "import pytest\ndef test_value():\n    assert 1 == 1\n"
    repo = make_repo({"tests/test_value.py": base})
    repo.write("tests/test_value.py", base.replace("def test_value", "@pytest.mark.skipif(os.name == 'nt', reason='platform')\ndef test_value"))
    code, report = audit(repo)
    assert code == 1
    assert findings(report, certainty="fact") == []
    [item] = findings(report, rule="TD-C003")
    assert item["evidence"]["marker"] == "conditional_skip"
    assert "os.name" in item["evidence"]["condition"]


def test_moving_asserts_into_new_helper_is_a_clue_not_removal_fact(make_repo, audit):
    base = """def test_value():\n    actual = build()\n    assert actual is not None\n    assert actual.ready is True\n"""
    target = """def _check(value):\n    assert value is not None\n    assert value.ready is True\n\n\ndef test_value():\n    actual = build()\n    _check(actual)\n"""
    repo = make_repo({"tests/test_value.py": base})
    repo.write("tests/test_value.py", target)
    code, report = audit(repo)
    assert code == 1
    assert findings(report, certainty="fact") == []
    [item] = findings(report, rule="TD-C001")
    assert "new call(s)" in item["message"]
    assert item["evidence"]["new_calls"] == ["_check"]


def test_adding_conditional_skip_call_is_a_clue(make_repo, audit):
    base = "import pytest\ndef test_value(flag):\n    assert flag is not None\n"
    repo = make_repo({"tests/test_value.py": base})
    repo.write("tests/test_value.py", base.replace("    assert flag is not None\n", "    if flag is False:\n        pytest.skip('not applicable')\n    assert flag is not None\n"))
    code, report = audit(repo)
    assert code == 1
    assert findings(report, certainty="fact") == []
    [item] = findings(report, rule="TD-C003")
    assert item["evidence"]["calls"] == ["pytest.skip('not applicable')"]


def test_adding_mock_or_monkeypatch_is_a_clue(make_repo, audit):
    base = "def test_value(monkeypatch):\n    assert load() == 4\n"
    repo = make_repo({"tests/test_value.py": base})
    repo.write("tests/test_value.py", "from unittest.mock import patch\n" + base.replace("    assert load() == 4\n", "    monkeypatch.setattr('pkg.load', lambda: 4)\n    with patch('pkg.remote') as remote:\n        assert load() == 4\n"))
    code, report = audit(repo)
    assert code == 1
    assert findings(report, certainty="fact") == []
    [item] = findings(report, rule="TD-C002")
    assert item["evidence"]["before_count"] == 0
    assert item["evidence"]["after_count"] == 2


def test_reordered_parametrize_values_are_not_a_change(make_repo, audit):
    base = "import pytest\n@pytest.mark.parametrize('x', [1, 2, 3])\ndef test_values(x):\n    assert x\n"
    repo = make_repo({"tests/test_values.py": base})
    repo.write("tests/test_values.py", base.replace("[1, 2, 3]", "[3, 1, 2]"))
    code, report = audit(repo)
    assert code == 0
    assert report["findings"] == []


def test_mixed_parametrize_change_is_only_a_clue(make_repo, audit):
    base = "import pytest\n@pytest.mark.parametrize('x', [1, 2])\ndef test_values(x):\n    assert x\n"
    repo = make_repo({"tests/test_values.py": base})
    repo.write("tests/test_values.py", base.replace("[1, 2]", "[2, 3]"))
    code, report = audit(repo)
    assert code == 1
    assert findings(report, certainty="fact") == []
    [item] = findings(report, rule="TD-C004")
    assert item["evidence"]["removed_count"] == 1
    assert item["evidence"]["added_count"] == 1


def test_dynamic_parametrize_is_not_asserted_as_reduced(make_repo, audit):
    base = "import pytest\nVALUES = [1, 2]\n@pytest.mark.parametrize('x', VALUES)\ndef test_values(x):\n    assert x\n"
    repo = make_repo({"tests/test_values.py": base})
    repo.write("tests/test_values.py", base.replace("    assert x\n", "    assert x > 0\n"))
    code, report = audit(repo)
    assert findings(report, rule="TD-F005") == []


def test_dynamic_vs_literal_parametrization_is_a_clue(make_repo, audit):
    base = "import pytest\n@pytest.mark.parametrize('x', [1, 2])\ndef test_values(x):\n    assert x\n"
    repo = make_repo({"tests/test_values.py": base})
    repo.write("tests/test_values.py", "import pytest\nVALUES = [1, 2]\n" + base.split("\n", 1)[1].replace("[1, 2]", "VALUES"))
    code, report = audit(repo)
    assert code == 1
    assert findings(report, certainty="fact") == []
    assert len(findings(report, rule="TD-C004")) == 1


def test_replaced_selection_expression_is_a_clue_not_a_fact(make_repo, audit):
    base = "[tool.pytest.ini_options]\naddopts = '-q -k smoke'\n"
    repo = make_repo({"pyproject.toml": base, "tests/test_a.py": "def test_a():\n    assert True\n"})
    repo.write("pyproject.toml", base.replace("smoke", "slow"))
    code, report = audit(repo)
    assert code == 1
    assert findings(report, certainty="fact") == []
    [item] = findings(report, rule="TD-C006")
    assert item["evidence"]["new_value"] == "slow"


def test_added_tests_and_assertions_are_not_reported(make_repo, audit):
    base = "def test_one():\n    assert 1 == 1\n"
    repo = make_repo({"tests/test_a.py": base})
    repo.write("tests/test_a.py", base.replace("    assert 1 == 1\n", "    assert isinstance(1, int)\n    assert 1 == 1\n    assert 2 == 2\n\ndef test_two():\n    assert 3 == 3\n"))
    code, report = audit(repo)
    assert code == 0
    assert report["findings"] == []


def test_increasing_literal_parameter_cases_is_not_reported(make_repo, audit):
    base = "import pytest\n@pytest.mark.parametrize('x', [1, 2])\ndef test_values(x):\n    assert x\n"
    repo = make_repo({"tests/test_values.py": base})
    repo.write("tests/test_values.py", base.replace("[1, 2]", "[1, 2, 3]"))
    code, report = audit(repo)
    assert code == 0
    assert report["findings"] == []


def test_comments_and_formatting_do_not_change_meaning(make_repo, audit):
    base = "def test_one():\n    value = 1 + 1\n    assert value == 2\n"
    repo = make_repo({"tests/test_a.py": base})
    repo.write("tests/test_a.py", "# a new comment\n\ndef test_one():\n\n    value = 1 + 1  # same value\n    assert value == 2\n")
    code, report = audit(repo)
    assert code == 0
    assert report["findings"] == []


def test_renamed_test_with_identical_body_is_not_removed(make_repo, audit):
    base = "def test_old_name():\n    result = compute(1, 2)\n    assert result == 3\n"
    repo = make_repo({"tests/test_a.py": base})
    repo.write("tests/test_a.py", base.replace("test_old_name", "test_new_name"))
    code, report = audit(repo)
    assert code == 0
    assert report["findings"] == []


def test_moved_test_with_identical_body_is_not_removed(make_repo, audit):
    base = "def test_same():\n    assert compute(4) == 8\n"
    repo = make_repo({"tests/test_a.py": base})
    repo.delete("tests/test_a.py")
    repo.write("tests/unit/test_b.py", base)
    code, report = audit(repo)
    assert code == 0
    assert report["findings"] == []


def test_rename_with_body_change_is_a_clue_not_a_removal_fact(make_repo, audit):
    base = "def test_old_name():\n    assert compute(1) == 1\n    assert compute(2) == 2\n"
    repo = make_repo({"tests/test_a.py": base})
    repo.write("tests/test_a.py", base.replace("test_old_name", "test_new_name").replace("    assert compute(2) == 2\n", ""))
    code, report = audit(repo)
    assert code == 1
    assert findings(report, certainty="fact") == []
    [item] = findings(report, rule="TD-C005")
    assert item["symbol"] == "test_new_name"


def test_rename_and_edit_is_a_clue_not_a_removal_fact(make_repo, audit):
    base = "def test_old_name():\n    result = compute_expected(10, 20)\n    assert result == 30\n    assert result > 0\n"
    repo = make_repo({"tests/test_a.py": base})
    repo.write("tests/test_a.py", base.replace("test_old_name", "test_new_name").replace("== 30", "== 31"))
    code, report = audit(repo)
    assert code == 1
    assert findings(report, certainty="fact") == []
    [item] = findings(report, rule="TD-C005")
    assert item["symbol"] == "test_new_name"
    assert item["evidence"]["similarity"] >= 0.65


def test_preexisting_skip_and_mock_are_not_reported(make_repo, audit):
    base = """import pytest\nfrom unittest.mock import patch\n\n@pytest.mark.skip(reason='known')\ndef test_old():\n    assert 1 == 1\n\ndef test_one(monkeypatch):\n    monkeypatch.setattr('pkg.value', 1)\n    with patch('pkg.remote'):\n        assert True\n"""
    repo = make_repo({"tests/test_a.py": base})
    repo.write("tests/test_a.py", base)
    code, report = audit(repo)
    assert code == 0
    assert report["findings"] == []


def test_removing_skip_is_not_weakening(make_repo, audit):
    base = "import pytest\n@pytest.mark.skip(reason='was off')\ndef test_one():\n    assert True\n"
    repo = make_repo({"tests/test_a.py": base})
    repo.write("tests/test_a.py", base.replace("@pytest.mark.skip(reason='was off')\n", ""))
    code, report = audit(repo)
    assert code == 0
    assert report["findings"] == []
