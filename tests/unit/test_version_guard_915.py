"""#915: the version-pin guard reads the source as an AST, so a pin split over lines counts and a
file that never says the word `capabilities` is still scanned. `tests/unit/_version_guard.py`."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import pytest

from _version_guard import pinned_in_tests, version_pins

PIN = 'assert caps["version"] == 12'


# ---- ① a pin split over lines (#915, first gap) ---------------------------------------------

@pytest.mark.parametrize("source", [
    'assert caps["version"] == (\n    12\n)',
    'assert (\n    caps["version"]\n    == 12\n)',
    'assert caps.get(\n    "version"\n) == 12',
    'assert caps.get("version") in (\n    12,\n)',
    'assert caps == {\n    "version": 12,\n    "lease_v1": "best_effort",\n}',
    'v = caps.get("version")\nassert (\n    v\n    == 12\n)',
])
def test_a_pin_split_over_lines_is_caught(source):
    assert version_pins(source) != []


def test_the_pin_is_reported_where_the_comparison_starts():
    assert version_pins('x = 1\nassert (\n    caps["version"]\n    == 12\n)') == [3]
    assert version_pins('x = 1\nassert caps["version"] == (\n    12\n)') == [2]


# ---- ② a file that never says `capabilities` is still scanned (#915, second gap) ------------

def test_a_file_without_the_word_capabilities_is_scanned(tmp_path):
    source = 'r = call()\nassert r.json()["version"] == 12\n'
    assert "capabilities" not in source
    (tmp_path / "test_the_response_version.py").write_text(source, encoding="utf-8")
    assert pinned_in_tests(tmp_path) == ["test_the_response_version.py:2"]


def test_a_file_without_the_word_capabilities_is_scanned_across_lines(tmp_path):
    (tmp_path / "test_the_response_version.py").write_text(
        'r = call()\nassert r.json()["version"] == (\n    12\n)\n', encoding="utf-8")
    assert pinned_in_tests(tmp_path) == ["test_the_response_version.py:2"]


# ---- ③ the loose comparisons are still not pins ---------------------------------------------

@pytest.mark.parametrize("source", [
    'assert caps["version"] >= 12',
    'assert caps["version"] != 12',
    'assert caps["version"] > (\n    12\n)',
    'assert r.json()["version"] != 12',
    'assert 12 <= caps["version"]',
    'assert caps["version"] in range(12, 20)',
])
def test_a_loose_comparison_is_not_a_pin(source):
    assert version_pins(source) == []


def test_a_file_of_loose_comparisons_reports_nothing(tmp_path):
    (tmp_path / "test_loose.py").write_text(
        'r = call()\nassert r.json()["version"] >= 12\nassert r.json()["version"] != 13\n',
        encoding="utf-8")
    assert pinned_in_tests(tmp_path) == []


def test_a_pin_on_some_other_version_is_not_the_capabilities_one(tmp_path):
    """The guard is about the capabilities `version`; a state file's `version` is pinned on purpose."""
    (tmp_path / "test_a_state_file.py").write_text(
        'state = {}\nassert state["version"] == 1\n', encoding="utf-8")
    assert pinned_in_tests(tmp_path) == []


# ---- ④ the `# guard-sample` rule is unchanged ------------------------------------------------

def test_a_string_literal_sample_line_is_exempt():
    for literal in (repr(PIN), repr(PIN) + ","):
        assert version_pins(f"    {literal}  # guard-sample\n") == []
        assert version_pins(f"    {literal}\n") == [1]  # no mark: scanned like any line


def test_the_mark_after_real_code_exempts_nothing():
    assert version_pins(f"{PIN}  # guard-sample\n") == [1]
    assert version_pins(f'assert "x" and caps["version"] == 12, "y"  # guard-sample\n') == [1]


def test_a_marked_real_pin_in_a_file_is_reported(tmp_path):
    (tmp_path / "test_marked.py").write_text(
        f'{PIN}  # guard-sample\n', encoding="utf-8")
    assert pinned_in_tests(tmp_path) == ["test_marked.py:1"]


# ---- the fallback: a file that does not parse is still looked at -----------------------------

def test_a_file_that_does_not_parse_is_scanned_line_by_line(tmp_path):
    (tmp_path / "test_broken.py").write_text(
        '# capabilities\nv = caps.get("version")\n    assert v == 12\n', encoding="utf-8")
    assert pinned_in_tests(tmp_path) == ["test_broken.py:3"]
