"""#925 B2 C-925-B7: `python -m agora.credscan --rules-rev` (design 8.4, 8.6)."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import re
import subprocess
import sys

from agora import credscan

# Pinned on purpose: change a pattern and this goes red; then update the pin (that is what makes
# memrecall rescan its blocked nodes). Computed from the real PATTERNS of this branch.
PINNED_REV = "ecda85850f1b"


def _cli(*args: str):
    return subprocess.run([sys.executable, "-m", "agora.credscan", *args], capture_output=True, text=True)


def test_c925_b7_prints_12_hex_exit_0_without_a_file():
    p = _cli("--rules-rev")
    assert p.returncode == 0 and re.fullmatch(r"[0-9a-f]{12}\n", p.stdout) and p.stderr == ""


def test_c925_b7_same_rules_same_value():
    assert _cli("--rules-rev").stdout == _cli("--rules-rev").stdout == credscan.rules_rev() + "\n"


def test_c925_b7_changing_a_pattern_changes_the_value(monkeypatch):
    before = credscan.rules_rev()
    name, pat = credscan.PATTERNS[0]
    monkeypatch.setattr(credscan, "PATTERNS", ((name, re.compile(pat.pattern + "x")), *credscan.PATTERNS[1:]))
    assert credscan.rules_rev() != before


def test_c925_b7_changing_a_name_changes_the_value(monkeypatch):
    before = credscan.rules_rev()
    name, pat = credscan.PATTERNS[0]
    monkeypatch.setattr(credscan, "PATTERNS", ((name + "x", pat), *credscan.PATTERNS[1:]))
    assert credscan.rules_rev() != before


def test_c925_b7_pinned_value():
    assert credscan.rules_rev() == PINNED_REV, "PATTERNS changed: update PINNED_REV (memrecall will rescan blocked nodes)"


def test_c925_b7_scan_behaviour_is_unchanged_by_the_flag(tmp_path):
    f = tmp_path / "clean.txt"
    f.write_text("nothing here\n", encoding="utf-8")
    p = _cli(str(f))
    assert p.returncode == 0 and p.stdout == ""
