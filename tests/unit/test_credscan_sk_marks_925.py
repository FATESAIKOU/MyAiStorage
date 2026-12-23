"""#925 C-925-B2d: the static `_SK_MARKS` class covers every Mn/Mc/Me/Cf code point.

`credscan._SK_MARKS` is a hand-kept literal (not computed at import: ~0.3 s per process, and the
pattern text feeds `--rules-rev`). When Python's `unicodedata` gains marks this test goes red; then
regenerate the literal with this script and paste its output over `_SK_MARKS` in credscan.py
(also update the pinned rules revision if there is one). The CI matrix includes 3.14 (Unicode 16);
when a Python upgrade brings new marks, regenerate with the newest version in the matrix:

    import unicodedata
    rs = []
    for cp in range(0x110000):
        if unicodedata.category(chr(cp)) in ("Mn", "Mc", "Me", "Cf"):
            if rs and rs[-1][1] == cp - 1:
                rs[-1][1] = cp
            else:
                rs.append([cp, cp])
    esc = lambda c: f"\\u{c:04x}" if c < 0x10000 else f"\\U{c:08x}"
    print("".join(esc(a) if a == b else f"{esc(a)}-{esc(b)}" for a, b in rs))
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import re
import unicodedata

from agora import credscan

_CATS = ("Mn", "Mc", "Me", "Cf")


def test_b2d_marks_class_covers_every_mark_and_format_code_point():
    marks = re.compile(f"[{credscan._SK_MARKS}]")
    missing = [
        f"U+{cp:04X}"
        for cp in range(0x110000)
        if unicodedata.category(chr(cp)) in _CATS and not marks.fullmatch(chr(cp))
    ]
    assert not missing, (
        f"{len(missing)} mark/format code points not in credscan._SK_MARKS "
        f"(Python {_s.version.split()[0]}, Unicode {unicodedata.unidata_version}); first: {missing[:10]}. "
        "Regenerate the literal with the script at the top of this file. The CI matrix includes 3.14 "
        "(Unicode 16); when a Python upgrade brings new marks, regenerate with the newest version in the matrix."
    )


def test_b2d_named_samples_are_covered():
    marks = re.compile(f"[{credscan._SK_MARKS}]")
    for cp in (0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF, 0x00AD, 0x200E, 0x202A, 0x2061, 0x2066, 0x0301, 0x0600, 0xE0041):
        assert marks.fullmatch(chr(cp)), f"U+{cp:04X}"


def test_b2d_word_start_lookbehind_has_width_two():
    assert re.compile(f"(?<={credscan._SK_W})x")
    assert re.search(f"(?<={credscan._SK_W})x", "ta" + "x") is not None
