"""One guard for "no test pins the capabilities `version` to a number" (#826 C-13 / PR-H C-H3).

Two PRs bump the version in either order, so a test may say `>=` and never `== <n>`. Used by
`test_import_session_826.py` and `test_lease_host_826.py`; both carry sample lines that look like
pins. Those lines are one string literal each, ending in a `# guard-sample` comment, and only they
are skipped: a marked line that holds anything else (an `assert`, an assignment, a dict compare) is
scanned like every other line, and each file tests the guard on its own samples.
"""

import re
from pathlib import Path

#: A line that is one string literal (and an optional comma) followed by this comment is a sample for the
#: guard itself: the scan skips that line only. The same mark after real code exempts nothing.
SAMPLE_MARK = "# guard-sample"
_SAMPLE_LINE = re.compile(
    rf"""^\s*(?:'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")\s*,?\s*{re.escape(SAMPLE_MARK)}\s*$""")
#: The guard module's own docstring quotes pinned shapes; it holds no test.
GUARD_MODULE = "_version_guard.py"

_KEY = r"""(?:\[\s*['"]version['"]\s*\]|\.get\(\s*['"]version['"]\s*(?:,[^)]*)?\))"""
_IS = r"\bis\b(?!\s+not\b)"
_BIND = re.compile(rf"\b(\w+)\s*=\s*[^=\n]*{_KEY}")
_VERSION_ITEM = r"""['"]version['"]\s*:\s*\d"""
#: `caps == {"version": 12, ...}` and `{"version": 12, ...} == caps`, on one line.
_DICT = [re.compile(rf"==\s*\{{[^}}\n]*{_VERSION_ITEM}"),
         re.compile(rf"\{{[^}}\n]*{_VERSION_ITEM}[^}}\n]*\}}\s*==")]


def _compared(target: str) -> list[re.Pattern]:
    """`<target> == 12`, `<target> is 12`, `<target> in (12,)`, and `12 == <target>`, `12 is <target>`."""
    return [re.compile(rf"{target}\s*(?:==|{_IS}|\bin\b)\s*[(\[{{]?\s*\d"),
            re.compile(rf"\d[\w.]*\s*(?:==|{_IS})\s*[^=\n]*?{target}")]


_DIRECT = _compared(_KEY)


def version_pins(text: str) -> list[int]:
    """Line numbers (a string-literal line ending in `# guard-sample` is skipped) that compare a capabilities `version` to a literal number: directly
    (`caps["version"] == 12`, `caps.get("version") is 12`, `... in (12,)`, `12 == caps["version"]`),
    through a variable bound from it (`v = caps.get("version")` ... `assert v == 12`), or as a
    whole dict (`caps == {"version": 12, ...}`, one line)."""
    lines = [("" if _SAMPLE_LINE.match(line) else line) for line in text.splitlines()]
    names = {m.group(1) for line in lines if (m := _BIND.search(line))}
    by_name = [p for n in names for p in _compared(rf"\b{re.escape(n)}\b")]
    return [i for i, line in enumerate(lines, 1)
            if any(p.search(line) for p in _DIRECT + _DICT + by_name)]


def pinned_in_tests(tests_dir: Path) -> list[str]:
    """`<file>:<line>` for every pin in the test tree (only the string-literal lines marked `# guard-sample` left out)."""
    found = []
    for path in sorted(tests_dir.rglob("*.py")):
        if path.name == GUARD_MODULE:
            continue
        text = path.read_text(encoding="utf-8")
        if "capabilities" in text:
            found += [f"{path.name}:{n}" for n in version_pins(text)]
    return found
