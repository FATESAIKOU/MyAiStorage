"""One guard for "no test pins the capabilities `version` to a number" (#826 C-13 / PR-H C-H3).

Two PRs bump the version in either order, so a test may say `>=` and never `== <n>`. The text is
parsed with `ast` (#915), so a pin is an `ast.Compare` node that holds however the source is laid
out: a pin split over lines (inside parentheses) counts like a one-line one, which the old string
scan missed. A pin is a comparison of the capabilities `version` with a literal number (`==`, `is`,
`in (n, ...)`, a whole-dict `== {"version": n, ...}` with the payload on either side), directly or
through a name bound from it or from the payload itself (`payload = capabilities_payload()`).

`version_pins` answers "does this text pin a `version` at all" (the line scan plus the parsed scan).
`pinned_in_tests` reads the whole tree: a file that says `capabilities` is reported on every pin;
any other file only on a pin that reads the *capabilities* payload (a `["capabilities"]` step in the
chain, an HTTP response body (`r.json()`), `capabilities_payload()`, a name bound from one of those,
or a conventionally named `caps`), so a test pinning another `version` (a log cache, a state file)
is not mistaken for one. The old code skipped every file that did not contain the word
`capabilities`, which missed a pin in a file that reads the payload some other way (#915).

A file that does not parse is scanned line by line with the old regex, so a broken file still
gets a coarse look instead of passing silently (or crashing the guard); that fallback keeps the
word `capabilities` as its gate, since a regex has no other way to tell the payloads apart.

A file that says `capabilities` gets both scans: the line scan (the old rule) and the parsed scan with
no scope gate, so a pin the parsed scan sees through any name or response body is caught even where
the file never reads `["capabilities"]`. The parsed scan never reads a string literal's text, so a
pin written inside a string (a sample, a `python -c` program) is caught only by the line scan, and
only in a file that says `capabilities`. The `# guard-sample` mark skips a line of the line scan,
and only that line: a marked line that holds anything else (an `assert`, an assignment, a dict
compare) is scanned like every other line. Used by `test_import_session_826.py` and
`test_lease_host_826.py`; both carry sample lines that look like pins, written as one string literal
each, and each file tests the guard on its own samples.
"""

import ast
import re
from pathlib import Path

#: A line that is one string literal (and an optional comma) followed by this comment is a sample for the
#: guard itself: the line scan skips that line only. The same mark after real code exempts nothing.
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

#: Names conventionally holding the capabilities payload: `caps["version"]`.
_CAPS_NAMES = frozenset({"caps", "capabilities"})


def _line_pins(text: str) -> list[int]:
    """The old string scan: run on every text that says `capabilities`, and on text that does not parse."""
    lines = [("" if _SAMPLE_LINE.match(line) else line) for line in text.splitlines()]
    names = {m.group(1) for line in lines if (m := _BIND.search(line))}
    by_name = [p for n in names for p in _compared(rf"\b{re.escape(n)}\b")]
    return [i for i, line in enumerate(lines, 1)
            if any(p.search(line) for p in _DIRECT + _DICT + by_name)]


def _string(node: ast.expr, value: str) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value == value


def _number(node: ast.expr) -> bool:
    """A literal number (`12`, `12.0`); `True` is an `int` too and is not one."""
    return (isinstance(node, ast.Constant) and isinstance(node.value, (int, float))
            and not isinstance(node.value, bool))


def _numbers(node: ast.expr) -> bool:
    """A literal number, or a tuple/list/set holding one: `in (12,)`, `in [12, 13]`."""
    if _number(node):
        return True
    return isinstance(node, (ast.Tuple, ast.List, ast.Set)) and any(_number(e) for e in node.elts)


def _version_of(node: ast.expr) -> ast.expr | None:
    """The object a `version` is read from: `x["version"]`, `x.get("version"[, default])`."""
    if isinstance(node, ast.Subscript):
        return node.value if _string(node.slice, "version") else None
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
            and node.args and _string(node.args[0], "version")):
        return node.func.value
    return None


def _dict_pins_version(node: ast.expr) -> bool:
    """`{"version": 12, ...}` compared as a whole."""
    return isinstance(node, ast.Dict) and any(
        _string(key, "version") and _number(value) for key, value in zip(node.keys, node.values))


def _capabilities(node: ast.expr, scoped: set[str]) -> bool:
    """Does `node` (what a `version` is read from) hold the capabilities payload?"""
    while True:
        if isinstance(node, ast.Subscript):                    # `payload["capabilities"]`
            if _string(node.slice, "capabilities"):
                return True
            node = node.value
        elif isinstance(node, ast.Call):                      # `r.json()`, `capabilities_payload()`
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name == "json" or "capabilit" in name:
                return True
            node = func.value if isinstance(func, ast.Attribute) else func
        elif isinstance(node, ast.Name):
            return node.id in scoped or node.id in _CAPS_NAMES
        else:
            return False


def _assignments(tree: ast.AST) -> list[tuple[str, ast.expr]]:
    """`(name, value)` for every `<name> = <value>` (a plain name on the left)."""
    return [(t.id, node.value)
            for node in ast.walk(tree)
            if isinstance(node, (ast.Assign, ast.AnnAssign))
            for t in (node.targets if isinstance(node, ast.Assign) else [node.target])
            if isinstance(t, ast.Name)]


def _pins(text: str) -> list[tuple[int, bool]] | None:
    """`(line, reads the capabilities payload)` for every pin, or None when the text does not parse."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    bound = _assignments(tree)
    names = {name for name, value in bound if _version_of(value) is not None}
    scoped: set[str] = set()
    changed = True
    while changed:                                            # a name bound from a bound name
        changed = False
        for name, value in bound:
            if name in scoped:
                continue
            obj = _version_of(value)
            if _capabilities(value if obj is None else obj, scoped):
                scoped.add(name)
                changed = True

    def is_version(node: ast.expr) -> bool:
        return _version_of(node) is not None or (isinstance(node, ast.Name) and node.id in names)

    def is_scoped(node: ast.expr) -> bool:
        obj = _version_of(node)
        return _capabilities(node if obj is None else obj, scoped)

    found: dict[int, bool] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        chain = [node.left] + list(node.comparators)
        for i, op in enumerate(node.ops):
            left, right = chain[i], chain[i + 1]
            pinned = scoped_pin = False
            if isinstance(op, (ast.Eq, ast.Is)):
                if is_version(left) and _number(right):
                    pinned, scoped_pin = True, is_scoped(left)
                elif is_version(right) and _number(left):
                    pinned, scoped_pin = True, is_scoped(right)
                elif isinstance(op, ast.Eq) and _dict_pins_version(left):
                    pinned, scoped_pin = True, _capabilities(right, scoped)
                elif isinstance(op, ast.Eq) and _dict_pins_version(right):
                    pinned, scoped_pin = True, _capabilities(left, scoped)
            elif isinstance(op, ast.In) and is_version(left) and _numbers(right):
                pinned, scoped_pin = True, is_scoped(left)
            if pinned:
                found[node.lineno] = found.get(node.lineno, False) or scoped_pin
    return sorted(found.items())


def version_pins(text: str) -> list[int]:
    """Line numbers that compare a `version` to a literal number: directly (`caps["version"] == 12`,
    `caps.get("version") is 12`, `... in (12,)`, `12 == caps["version"]`), through a variable bound
    from it (`v = caps.get("version")` ... `assert v == 12`), or as a whole dict
    (`caps == {"version": 12, ...}`), however many lines that takes. The line scan runs on every
    text (a string-literal line ending in `# guard-sample` is skipped); the parsed scan adds the
    pins it sees, with no scope gate. Text that does not parse gets the line scan only."""
    pins = _pins(text)
    if pins is None:
        return _line_pins(text)
    return sorted(set(_line_pins(text)) | {line for line, _ in pins})


def pinned_in_tests(tests_dir: Path) -> list[str]:
    """`<file>:<line>` for every pin in the test tree. A file that says `capabilities` is reported on
    every pin (`version_pins`); any other file only on a pin that reads the capabilities payload
    (scoped). A file that does not parse is read by the line scan, and only when it says `capabilities`."""
    found = []
    for path in sorted(tests_dir.rglob("*.py")):
        if path.name == GUARD_MODULE:
            continue
        text = path.read_text(encoding="utf-8")
        if "capabilities" in text:
            found += [f"{path.name}:{line}" for line in version_pins(text)]
            continue
        found += [f"{path.name}:{line}" for line, scoped in (_pins(text) or []) if scoped]
    return found
