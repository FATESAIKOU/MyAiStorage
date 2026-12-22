"""#915: the version-pin guard reads the source as an AST, so a pin split over lines counts and a
file that never says the word `capabilities` is still scanned. `tests/unit/_version_guard.py`.

Every literal that holds pin text is a sample: a line that is only the literal ends in `# guard-sample`
so the line scan skips it (the parsed scan never reads a literal at all)."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import pytest

from _version_guard import SAMPLE_MARK, pinned_in_tests, version_pins

MIXED = (
    'assert "x" and caps["version"] == 12, "y"  # guard-sample'  # guard-sample
)
PIN = (
    'assert caps["version"] == 12'  # guard-sample
)

#: The origin/main guard (#826), kept as text so the subset tests can run it without importing the old file.
OLD_GUARD = r'''
import re
from pathlib import Path

SAMPLE_MARK = "# guard-sample"
_SAMPLE_LINE = re.compile(
    rf"""^\s*(?:'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")\s*,?\s*{re.escape(SAMPLE_MARK)}\s*$""")
GUARD_MODULE = "_version_guard.py"
_KEY = r"""(?:\[\s*['"]version['"]\s*\]|\.get\(\s*['"]version['"]\s*(?:,[^)]*)?\))"""
_IS = r"\bis\b(?!\s+not\b)"
_BIND = re.compile(rf"\b(\w+)\s*=\s*[^=\n]*{_KEY}")
_VERSION_ITEM = r"""['"]version['"]\s*:\s*\d"""
_DICT = [re.compile(rf"==\s*\{{[^}}\n]*{_VERSION_ITEM}"),
         re.compile(rf"\{{[^}}\n]*{_VERSION_ITEM}[^}}\n]*\}}\s*==")]


def _compared(target):
    return [re.compile(rf"{target}\s*(?:==|{_IS}|\bin\b)\s*[(\[{{]?\s*\d"),
            re.compile(rf"\d[\w.]*\s*(?:==|{_IS})\s*[^=\n]*?{target}")]


_DIRECT = _compared(_KEY)


def version_pins(text):
    lines = [("" if _SAMPLE_LINE.match(line) else line) for line in text.splitlines()]
    names = {m.group(1) for line in lines if (m := _BIND.search(line))}
    by_name = [p for n in names for p in _compared(rf"\b{re.escape(n)}\b")]
    return [i for i, line in enumerate(lines, 1)
            if any(p.search(line) for p in _DIRECT + _DICT + by_name)]


def pinned_in_tests(tests_dir):
    found = []
    for path in sorted(tests_dir.rglob("*.py")):
        if path.name == GUARD_MODULE:
            continue
        text = path.read_text(encoding="utf-8")
        if "capabilities" in text:
            found += [f"{path.name}:{n}" for n in version_pins(text)]
    return found
'''
OLD = {}
exec(compile(OLD_GUARD, "<origin/main _version_guard.py>", "exec"), OLD)


# ---- ① a pin split over lines (#915, first gap) ---------------------------------------------

@pytest.mark.parametrize("source", [
    'assert caps["version"] == (\n    12\n)',  # guard-sample
    'assert (\n    caps["version"]\n    == 12\n)',  # guard-sample
    'assert caps.get(\n    "version"\n) == 12',  # guard-sample
    'assert caps.get("version") in (\n    12,\n)',  # guard-sample
    'assert caps == {\n    "version": 12,\n    "lease_v1": "best_effort",\n}',  # guard-sample
    'v = caps.get("version")\nassert (\n    v\n    == 12\n)',  # guard-sample
])
def test_a_pin_split_over_lines_is_caught(source):
    assert version_pins(source) != []


def test_the_pin_is_reported_where_the_comparison_starts():
    assert version_pins('x = 1\nassert (\n    caps["version"]\n    == 12\n)') == [3]
    assert version_pins('x = 1\nassert caps["version"] == (\n    12\n)') == [2]


# ---- ② a file that never says `capabilities` is still scanned (#915, second gap) ------------

def test_a_file_without_the_word_capabilities_is_scanned(tmp_path):
    source = (
        'r = call()\nassert r.json()["version"] == 12\n'  # guard-sample
    )
    assert "capabilities" not in source
    (tmp_path / "test_the_response_version.py").write_text(source, encoding="utf-8")
    assert pinned_in_tests(tmp_path) == ["test_the_response_version.py:2"]


def test_a_file_without_the_word_capabilities_is_scanned_across_lines(tmp_path):
    (tmp_path / "test_the_response_version.py").write_text(
        'r = call()\nassert r.json()["version"] == (\n    12\n)\n', encoding="utf-8")
    assert pinned_in_tests(tmp_path) == ["test_the_response_version.py:2"]


# ---- ③ the loose comparisons are still not pins ---------------------------------------------

@pytest.mark.parametrize("source", [
    'assert caps["version"] >= 12',  # guard-sample
    'assert caps["version"] != 12',  # guard-sample
    'assert caps["version"] > (\n    12\n)',  # guard-sample
    'assert r.json()["version"] != 12',  # guard-sample
    'assert 12 <= caps["version"]',  # guard-sample
    'assert caps["version"] in range(12, 20)',  # guard-sample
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
        'state = {}\nassert state["version"] == 1\n',  # guard-sample
        encoding="utf-8")
    assert pinned_in_tests(tmp_path) == []


# ---- ④ the `# guard-sample` rule: the mark skips a line, never code --------------------------

def test_a_string_literal_sample_line_is_exempt():
    """Both paths: the indented sample does not parse (`IndentationError`), so it only ever meets the
    line scan; a module-level one parses, where the line scan still skips the marked line."""
    for literal in (repr(PIN), repr(PIN) + ","):
        assert version_pins(f"{literal}  # guard-sample\n") == []       # parses
        assert version_pins(f"    {literal}  # guard-sample\n") == []   # does not parse: the mark skips it


def test_an_unmarked_sample_in_a_file_that_says_capabilities_is_a_pin():
    """The line scan reads a sample literal's line unless the line is marked: restored #826 behaviour."""
    assert version_pins(f"# capabilities\nS = [\n    {PIN!r}\n]\n") == [3]   # parses, unmarked
    assert version_pins(f"    {PIN!r}\n") == [1]                            # does not parse
    assert version_pins(f"# capabilities\nS = [\n    {PIN!r},  {SAMPLE_MARK}\n]\n") == []


def test_a_sample_string_in_a_file_without_the_word_is_not_a_pin(tmp_path):
    """Without the word the parsed scan alone runs, and it never reads a literal's text."""
    for name, mark in (("test_plain_samples.py", ""), ("test_marked_samples.py", "  " + SAMPLE_MARK)):
        (tmp_path / name).write_text(f"S = [\n    {PIN!r},{mark}\n]\n", encoding="utf-8")
    assert pinned_in_tests(tmp_path) == []


def test_the_mark_after_real_code_exempts_nothing():
    assert version_pins(f"{PIN}  # guard-sample\n") == [1]
    assert version_pins(f"{MIXED}\n") == [1]


def test_a_marked_real_pin_in_a_file_is_reported(tmp_path):
    (tmp_path / "test_marked.py").write_text(
        f'{PIN}  # guard-sample\n', encoding="utf-8")
    assert pinned_in_tests(tmp_path) == ["test_marked.py:1"]


# ---- ⑤ a payload bound to a name, and a whole-dict compare (review 1) ------------------------

@pytest.mark.parametrize("source, line", [
    (
        'payload = capabilities_payload()\nassert payload["version"] == 12',  # guard-sample
        2,
    ),
    (
        'caps = get()\nassert caps == {"version": 12, "lease_v1": "best_effort"}',  # guard-sample
        2,
    ),
    (
        'data = r.json()\nassert data["version"] == 12',  # guard-sample
        2,
    ),
    (
        'data = r.json()\nassert data.get("version") == 12',  # guard-sample
        2,
    ),
    (
        'assert resp.json() == {"version": 12, "x": 1}',  # guard-sample
        1,
    ),
])
def test_a_payload_read_into_a_name_is_reported_at_file_level(tmp_path, source, line):
    """Reading the payload into a name first (or comparing the whole dict) is the old guard's catch too."""
    (tmp_path / "test_bound.py").write_text(source + "\n", encoding="utf-8")
    assert pinned_in_tests(tmp_path) == [f"test_bound.py:{line}"]


def test_a_whole_dict_pin_on_some_other_payload_is_not_the_capabilities_one(tmp_path):
    (tmp_path / "test_state.py").write_text(
        'state = {}\nassert state == {"version": 1}\n',  # guard-sample
        encoding="utf-8")
    assert pinned_in_tests(tmp_path) == []


# ---- ⑥ a file that says `capabilities`: the old catches stay caught (#915, review 2) ----------
# The old guard read every `version` in such a file; the new one must catch each of these too.

@pytest.mark.parametrize("body, line", [
    (
        'assert json.loads(b)["version"] == 12',  # guard-sample
        2,
    ),
    (
        'data = json.loads(b)\nassert data["version"] == 12',  # guard-sample
        3,
    ),
    (
        'info = get_info()\nassert info["version"] == 12',  # guard-sample
        3,
    ),
    (
        'assert resp["version"] == 12',  # guard-sample
        2,
    ),
    (
        'assert self.caps["version"] == 12',  # guard-sample
        2,
    ),
    (
        'subprocess.run(["python", "-c", \'assert caps["version"] == 12\'])',  # guard-sample
        2,
    ),
    (
        'pytester.makepyfile(t=\'assert caps["version"] == 12\')',  # guard-sample
        2,
    ),
    (
        'S = \'assert caps["version"] == 12\'',  # guard-sample
        2,
    ),
])
def test_a_file_that_says_capabilities_keeps_the_old_catches(tmp_path, body, line):
    (tmp_path / "test_old_catch.py").write_text("# capabilities\n" + body + "\n", encoding="utf-8")
    assert pinned_in_tests(tmp_path) == [f"test_old_catch.py:{line}"]


# ---- ⑦ the new scan is a superset of the old one (the old guard run on the same texts) -------

BATTERY = [
    'assert caps["version"] == 12',  # guard-sample
    'assert caps.get("version") == 12',  # guard-sample
    'assert caps.get("version", 0) == 12',  # guard-sample
    'assert caps["version"] in (12,)',  # guard-sample
    'assert 12 == caps["version"]',  # guard-sample
    'assert caps["version"] is 12',  # guard-sample
    'v = caps.get("version")\nassert v == 12',  # guard-sample
    'assert caps == {"version": 12, "lease_v1": "best_effort"}',  # guard-sample
    'assert {"lease_v1": "best_effort", "version": 12} == caps',  # guard-sample
    'assert r.json()["version"] == 12',  # guard-sample
    'assert resp.json() == {"version": 12, "x": 1}',  # guard-sample
    'payload = capabilities_payload()\nassert payload["version"] == 12',  # guard-sample
    'assert payload["capabilities"]["version"] == 13',  # guard-sample
    'assert json.loads(b)["version"] == 12',  # guard-sample
    'data = json.loads(b)\nassert data["version"] == 12',  # guard-sample
    'info = get_info()\nassert info["version"] == 12',  # guard-sample
    'assert resp["version"] == 12',  # guard-sample
    'assert self.caps["version"] == 12',  # guard-sample
    'subprocess.run(["python", "-c", \'assert caps["version"] == 12\'])',  # guard-sample
    'pytester.makepyfile(t=\'assert caps["version"] == 12\')',  # guard-sample
    'S = \'assert caps["version"] == 12\'',  # guard-sample
    'assert caps["version"] == (\n    12\n)',  # guard-sample
    'assert caps["version"] >= 12',  # guard-sample
    'state = {}\nassert state["version"] == 1',  # guard-sample
    '    assert caps["version"] == 12',  # guard-sample
]


@pytest.mark.parametrize("source", BATTERY)
def test_the_new_text_scan_is_a_superset_of_the_old_one(source):
    assert set(OLD["version_pins"](source)) <= set(version_pins(source))


def test_the_new_file_scan_is_a_superset_of_the_old_one(tmp_path):
    for i, source in enumerate(BATTERY):
        (tmp_path / f"test_battery_{i:02}.py").write_text("# capabilities\n" + source + "\n", encoding="utf-8")
    old = set(OLD["pinned_in_tests"](tmp_path))
    assert old, "the battery must hold pins the old guard caught"
    assert old <= set(pinned_in_tests(tmp_path))


# ---- the fallback: a file that does not parse is still looked at -----------------------------

def test_a_file_that_does_not_parse_is_scanned_line_by_line(tmp_path):
    (tmp_path / "test_broken.py").write_text(
        '# capabilities\nv = caps.get("version")\n    assert v == 12\n', encoding="utf-8")
    assert pinned_in_tests(tmp_path) == ["test_broken.py:3"]
