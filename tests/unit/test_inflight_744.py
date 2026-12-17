"""#744 PR-C1e, C-57 v3: `inflight.hold` - a flock on the state directory itself, leaving nothing behind.

The mutual exclusion is tested across processes (a child holds, the parent asks) and never by waiting
for time: a child blocks on its stdin until the test lets it go.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import ast
import pathlib
import signal
import subprocess
import sys

import pytest

from agora import inflight

HOLDER = (
    "import sys\n"
    "from pathlib import Path\n"
    "from agora import inflight\n"
    "with inflight.hold(Path(sys.argv[1])) as state:\n"
    "    print(state, flush=True)\n"
    "    sys.stdin.read()\n"
)


def start_holder(state: pathlib.Path) -> subprocess.Popen:
    """Another process that holds the state directory until its stdin is closed."""
    proc = subprocess.Popen([sys.executable, "-c", HOLDER, str(state)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "held"
    return proc


def release(proc: subprocess.Popen) -> None:
    proc.stdin.close()
    assert proc.wait(timeout=30) == 0
    proc.stdout.close()


@pytest.fixture
def state(tmp_path):
    d = tmp_path / "state"
    d.mkdir()
    return d


def entries(d: pathlib.Path) -> dict:
    return {str(p.relative_to(d)): p.read_bytes() if p.is_file() else None for p in sorted(d.rglob("*"))}


# ---- the three answers ---------------------------------------------------------------------

def test_c57_a_free_directory_is_held_and_then_free_again(state):
    with inflight.hold(state) as got:
        assert got == "held"
    with inflight.hold(state) as again:
        assert again == "held"


def test_c57_another_process_holding_it_makes_us_busy_until_it_lets_go(state):
    holder = start_holder(state)
    try:
        with inflight.hold(state) as got:
            assert got == "busy"
    finally:
        release(holder)
    with inflight.hold(state) as got:
        assert got == "held"


def test_c57_a_second_hold_in_the_same_process_is_busy_too(state):
    with inflight.hold(state) as outer:
        assert outer == "held"
        with inflight.hold(state) as inner:
            assert inner == "busy"
        # the busy one closed its own descriptor: it must not have taken the lock down with it
        with inflight.hold(state) as inner_again:
            assert inner_again == "busy"
    with inflight.hold(state) as got:
        assert got == "held"


def test_c57_the_lock_is_released_when_the_block_raises(state):
    with pytest.raises(RuntimeError):
        with inflight.hold(state) as got:
            assert got == "held"
            raise RuntimeError("the round failed")
    with inflight.hold(state) as got:
        assert got == "held"


def test_c57_a_holder_that_dies_hard_leaves_no_lock_behind(state):
    holder = start_holder(state)
    holder.send_signal(signal.SIGKILL)
    holder.wait(timeout=30)
    holder.stdin.close()
    holder.stdout.close()
    with inflight.hold(state) as got:
        assert got == "held"


def test_c57_a_child_started_while_holding_does_not_inherit_the_lock(state):
    sleeper = None
    try:
        with inflight.hold(state) as got:
            assert got == "held"
            sleeper = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"],
                                       stdin=subprocess.PIPE)
        with inflight.hold(state) as after:       # the sleeper is still alive and must not keep it
            assert after == "held"
    finally:
        if sleeper is not None:
            sleeper.stdin.close()
            sleeper.wait(timeout=30)


# ---- "absent" and "leaves nothing" ---------------------------------------------------------

def test_c57_a_missing_directory_is_absent_and_is_not_made(tmp_path):
    missing = tmp_path / "no" / "state"
    with inflight.hold(missing) as got:
        assert got == "absent"
        assert not missing.exists() and not missing.parent.exists()
    assert not missing.exists() and not missing.parent.exists()


def test_c57_a_path_that_is_not_a_directory_is_absent(tmp_path):
    plain = tmp_path / "state"
    plain.write_text("x")
    with inflight.hold(plain) as got:
        assert got == "absent"
    assert plain.read_text() == "x"


def test_c57_holding_creates_no_file_and_changes_none(state):
    (state / "last-sync").write_text("1")
    (state / "keep").mkdir()
    before = entries(state)
    with inflight.hold(state):
        assert entries(state) == before
    assert entries(state) == before
    holder = start_holder(state)
    try:
        with inflight.hold(state):
            pass
    finally:
        release(holder)
    assert entries(state) == before


# ---- the module is a leaf -------------------------------------------------------------------

def test_c57_inflight_imports_only_the_standard_library():
    tree = ast.parse(pathlib.Path(inflight.__file__).read_text())
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            names.add((node.module or "").split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            names.add("<relative>")
    assert names <= set(sys.stdlib_module_names) | {"__future__"}, names
    assert not any(isinstance(n, ast.Call) and getattr(n.func, "attr", "") in ("mkdir", "touch", "write_text", "write_bytes")
                   for n in ast.walk(tree)), "the lock must not create anything"
