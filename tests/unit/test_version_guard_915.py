"""#915: the version-pin guard reads the source as an AST, so a pin split over lines counts and a
file that never says the word `capabilities` is still scanned. `tests/unit/_version_guard.py`."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import pytest

from _version_guard import SAMPLE_MARK, pinned_in_tests, version_pins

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


# ---- ④ the `# guard-sample` rule: the mark skips a line, never code --------------------------

def test_a_string_literal_sample_line_is_exempt():
    """Both paths: the indented sample does not parse (`IndentationError`), so it only ever meets the
    line scan; a module-level one parses, where a string's text is data and not a pin either way."""
    for literal in (repr(PIN), repr(PIN) + ","):
        assert version_pins(f"{literal}  # guard-sample\n") == []       # parses
        assert version_pins(f"    {literal}  # guard-sample\n") == []   # does not parse: the mark skips it


def test_a_sample_string_in_a_file_that_parses_is_not_a_pin(tmp_path):
    """The parsed scan reads code, not the text inside a string literal: a sample is data, marked or not."""
    for name, mark in (("test_plain_samples.py", ""), ("test_marked_samples.py", "  " + SAMPLE_MARK)):
        (tmp_path / name).write_text(f"S = [\n    {PIN!r},{mark}\n]\n", encoding="utf-8")
    assert pinned_in_tests(tmp_path) == []


def test_a_sample_line_without_the_mark_is_read_only_where_the_file_does_not_parse():
    assert version_pins(f"S = [\n    {PIN!r}\n]\n") == []               # parses: a string's text is data
    assert version_pins(f"    {PIN!r}\n") == [1]                        # does not parse: the line scan reads it


def test_the_mark_after_real_code_exempts_nothing():
    assert version_pins(f"{PIN}  # guard-sample\n") == [1]
    assert version_pins(f'assert "x" and caps["version"] == 12, "y"  # guard-sample\n') == [1]


def test_a_marked_real_pin_in_a_file_is_reported(tmp_path):
    (tmp_path / "test_marked.py").write_text(
        f'{PIN}  # guard-sample\n', encoding="utf-8")
    assert pinned_in_tests(tmp_path) == ["test_marked.py:1"]


# ---- ⑤ a payload bound to a name, and a whole-dict compare (review 1) ------------------------

@pytest.mark.parametrize("source, line", [
    ('payload = capabilities_payload()\nassert payload["version"] == 12', 2),
    ('caps = get()\nassert caps == {"version": 12, "lease_v1": "best_effort"}', 2),
    ('data = r.json()\nassert data["version"] == 12', 2),
    ('data = r.json()\nassert data.get("version") == 12', 2),
    ('assert resp.json() == {"version": 12, "x": 1}', 1),
])
def test_a_payload_read_into_a_name_is_reported_at_file_level(tmp_path, source, line):
    """Reading the payload into a name first (or comparing the whole dict) is the old guard's catch too."""
    (tmp_path / "test_bound.py").write_text(source + "\n", encoding="utf-8")
    assert pinned_in_tests(tmp_path) == [f"test_bound.py:{line}"]


def test_a_whole_dict_pin_on_some_other_payload_is_not_the_capabilities_one(tmp_path):
    (tmp_path / "test_state.py").write_text(
        'state = {}\nassert state == {"version": 1}\n', encoding="utf-8")
    assert pinned_in_tests(tmp_path) == []


# ---- the fallback: a file that does not parse is still looked at -----------------------------

def test_a_file_that_does_not_parse_is_scanned_line_by_line(tmp_path):
    (tmp_path / "test_broken.py").write_text(
        '# capabilities\nv = caps.get("version")\n    assert v == 12\n', encoding="utf-8")
    assert pinned_in_tests(tmp_path) == ["test_broken.py:3"]
