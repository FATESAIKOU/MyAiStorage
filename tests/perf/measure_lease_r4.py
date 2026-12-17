#!/usr/bin/env python3
"""Measure the cross-machine lease costs MLP#2244 R-4 asks for (MAS#711).

NOT a pytest test: run by hand from the worktree root::

    uv run python tests/perf/measure_lease_r4.py --dry-run
    uv run python tests/perf/measure_lease_r4.py --i-have-authorization \
        --cache-dir /tmp/lease-r4-cache --state-dir /tmp/lease-r4-state

What it measures, on the test sessions it creates itself (4 at most):

* ``D``       one ``agora lease inspect`` on a session we hold: the directed look
              plus the lease read.
* ``W``       one ``agora lease acquire`` on a free session: look, write, read back.
* ``Q``       one ``agora lease renew``: look, write, read back (the write-after-read
              the design calls Q).
* ``release`` one ``agora lease release``: look, delete, confirm.

Every action is measured once per round, all on the same session, and the round
ends with the lease released so the next round starts from a free session. Round 1
is *cold*: cache and state are wiped first, so the first call of each action pays
a fresh cache/state. Rounds 2..N are *hot* (continuous). The JSON has every
sample (seconds, exit code, cold) and p50/p95/max, split cold/hot and overall.

Stop losses (all of them are covered by tests/unit/test_measure_lease_r4.py):

1. rclone target outside the test folder: a wrapper around rclone only lets through the
   calls agora itself sends (a subcommand and flag allowlist, each flag's value checked:
   ``--config`` is the very file this run chose, ``--drive-root-folder-id`` is the folder
   id this run resolved and wrote to a root-id file the wrapper reads on every call (no
   file: no rooted call), ``--files-from`` is this run's own listing under its temp dirs)
   and exits 97 (writing a marker) for anything else - an unknown flag such as
   ``--drive-team-drive``, a boolean flag carrying a value, another remote or an
   on-the-fly backend, a target token that contains ``:`` but is not ``gdrive:`` plus a
   path under ``AGORA_FOLDER_NAME``, a non-root root listing that is not exactly
   ``lsjson gdrive: --dirs-only``, or a rooted purge/delete/deletefile/copyto that names
   the folder root itself or anything but ``sessions``. The run stops at once and does
   not release/delete through Drive.
2. any 403/429, or three rclone failures in a row: stop. The wrapper writes each
   real rclone run's rc and stderr to a record, because the lease CLI turns them
   into exit 8 and drops rclone's words; the run reads that record, not agora's
   output.
3. 55 minutes total: stop.

On a stop it still prints what it measured and tries to release the leases; a
failure while setting up, measuring, cleaning up, or listing the residue is
recorded in the JSON (never a traceback that hides what was measured) and still
runs the cleanup for the sessions it created. At the end it releases, deletes its
sessions with ``agora delete session``, and prints what is left on Drive under the
test folder and in cache/state. Drive's trash is not listed (the JSON says so
explicitly); it never prints session content or credentials.

The folder must be ``AGORA_FOLDER_NAME=agora-test-r4`` (or that prefix followed by
letters, digits, ``_`` or ``-``). ``--dry-run`` routes rclone to
``tests/fakes/fake_rclone.py`` and needs no authorization; a real run takes
``--i-have-authorization``. A real run needs its own empty cache/state directories
(the cold round wipes them).

Cost and the call limit: one round is about 15 rclone calls (D 2, W 4, Q 5,
release 4), so the default 20 rounds plus setup/cleanup is about 315 calls. R-4
asks for about 200: that is ``--rounds 12`` (12 x 15 + ~15 = ~195). ``--max-calls``
(default 350) is the stop loss for it: the wrapper counts every rclone call, and
a count over the limit aborts like any other stop loss (partial results printed,
leases released, sessions deleted).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO / "src"))

FAKE_RCLONE = REPO / "tests" / "fakes" / "fake_rclone.py"
PERF_DIR = Path(__file__).resolve().parent

#: The test folder's name prefix; anything else is refused before touching Drive.
FOLDER_PREFIX = "agora-test-r4"
#: A folder name that is exactly the prefix plus safe characters: no "/", "..", or space.
FOLDER_RE = re.compile(r"agora-test-r4[A-Za-z0-9_-]*")
#: 20 rounds per action, as R-4 asks.
ROUNDS = 20
#: Sessions in the playground (R-4 says at most 4).
SESSIONS = 4
#: R-4's total time stop loss.
BUDGET_S = 55 * 60
#: R-4's consecutive-unexpected-result stop loss.
STREAK_LIMIT = 3
#: One round's rclone calls: D 2, W 4, Q 5, release 4 (plus ~15 for setup/cleanup).
CALLS_PER_ROUND = 15
#: R-4's about-200 Drive operations: --rounds 12 gives 12 x 15 + ~15 = ~195 calls.
CALLS_BUDGET_ROUNDS = 12
#: Default stop loss on rclone calls (the owner's ruling on MAS#711: 20 rounds is ~315).
MAX_CALLS = 350
#: The wrapper's exit code for "target outside the test folder".
GUARD_RC = 97
#: The only rclone subcommands agora sends on the measured paths (grep of
#: src/agora/store.py, cache.py and lease.py, 2026-12-07). Anything else is off-target.
RCLONE_SUBCOMMANDS = frozenset({
    "lsjson", "copy", "copyto", "delete", "mkdir", "purge", "deletefile",
})
#: The flags agora sends and that carry a value; each has its own rule
#: (`_flag_value_violation`). Anything else that starts with ``-`` is refused.
RCLONE_VALUE_FLAGS = frozenset({
    "--config", "--ask-password", "--drive-root-folder-id",
    "--transfers", "--checkers", "--include", "--files-from",
})
#: The flags agora sends that take no value; ``--flag=value`` is refused.
RCLONE_BOOLEAN_FLAGS = frozenset({
    "-R", "--no-traverse", "--hash", "--fast-list", "--files-only",
    "--dirs-only", "--ignore-times", "--checksum",
})
#: The only flags the non-root ``lsjson gdrive: --dirs-only`` exemption may carry.
#: ``_run`` always adds the ``--config`` / ``--ask-password=false`` pair, and the
#: listing itself is store.py:662 and cache.py:391. Nothing else: ``-R`` there
#: would recursively list the whole real Drive root.
NONROOT_LSJSON_FLAGS = frozenset({"--config", "--ask-password", "--dirs-only"})
#: The names agora really puts at the top of its folder (grep of src/agora,
#: 2026-12-07: only ``sessions``: store.py/lease.py/cache.py).
RCLONE_ROOTED_NAMES = frozenset({"sessions"})
#: Rooted subcommands that act on a path, so they may not act on the folder root or
#: on a name agora never uses (review 5, 中2). ``rmdir`` / ``moveto`` are refused
#: even earlier: they are not in ``RCLONE_SUBCOMMANDS`` (stricter than the rule).
RCLONE_ROOT_TARGET_SUBCOMMANDS = frozenset({
    "purge", "delete", "deletefile", "copyto", "moveto", "rmdir",
})
#: One lease command may legitimately sit in acquire's 30 s settle plus the read-back.
CALL_TIMEOUT = 180
#: AGENTS.md「測試隔離」: every agent store must point inside the playground.
ISOLATION_VARS = ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME",
                  "CLAUDE_CONFIG_DIR", "OPENCODE_CONFIG_CONTENT", "CODEX_HOME")
#: Injected failure switches that must not ride into the run from the caller's shell.
FAKE_VARS = ("FAKE_RCLONE_FAIL", "FAKE_RCLONE_FAIL_RC", "FAKE_RCLONE_FAIL_MESSAGE",
             "FAKE_RCLONE_DELAY", "FAKE_RCLONE_HOLD", "FAKE_RCLONE_GATE",
             "FAKE_RCLONE_VIEW", "FAKE_RCLONE_OMIT", "FAKE_RCLONE_OMIT_FROM",
             "FAKE_RCLONE_OMIT_FILES", "FAKE_RCLONE_OMIT_FILES_FROM", "FAKE_RCLONE_DUP",
             "FAKE_RCLONE_NOT_FOUND_RC", "FAKE_RCLONE_NO_DIR_ID",
             "FAKE_RCLONE_FILES_FROM_SILENT", "FAKE_RCLONE_RECORD_STDIN",
             "FAKE_RCLONE_PURGE_AFTER", "FAKE_RCLONE_CLEAN_AFTER",
             "FAKE_RCLONE_BULK_PARTIAL")


class Refused(RuntimeError):
    """A startup condition is not met: exit 2 before anything touches Drive."""


# ---------------------------------------------------------------------------
# Startup guards
# ---------------------------------------------------------------------------

def check_start(folder: str, *, dry_run: bool, authorized: bool) -> None:
    """Refuse anything that is not the isolated test folder, or a real run without authorization."""
    if not isinstance(folder, str) or not FOLDER_RE.fullmatch(folder):
        raise Refused(f"AGORA_FOLDER_NAME={folder!r} 不是 {FOLDER_PREFIX!r} 加上安全字元；"
                      "這支腳本只對自己的測試資料夾操作")
    if not dry_run and not authorized:
        raise Refused("對真 Drive 量測要帶 --i-have-authorization（或先用 --dry-run）")


def _under_folder(rel: str, folder: str) -> bool:
    """True when `rel`, normalised, stays inside `folder` (no absolute path, no `..` escape)."""
    norm = posixpath.normpath(rel)
    if norm.startswith("/") or norm == ".." or norm.startswith("../"):
        return False
    return norm == folder or norm.startswith(folder + "/")


def _target_violation(target: str, folder: str, root: str | None, cmd: str, *,
                      words: list[str], flags: frozenset[str]) -> str | None:
    """Why one argv value that carries ``:`` is off-target, or None.

    Fail-closed, one rule for every spelling (review 3 on MAS#711): a value that
    contains ``:`` is only ever allowed as ``gdrive:`` plus a path that stays under
    the test folder. That refuses, without listing them one by one, a local path
    with a colon (``/tmp/a:b``), another remote (``work:``, ``GDRIVE:``,
    ``gdrive2:``), an rclone on-the-fly backend (``:drive:``), and a connection
    string that overrides a remote option (``gdrive,opt=x:``). A value without
    ``:`` is a flag or a plain local path; the existing rules allow it.

    The two non-root exemptions are exact shapes (review 5): the bootstrap
    ``mkdir gdrive:<folder>`` (and paths under it), and the one listing agora reads
    the Drive root with, ``lsjson gdrive: --dirs-only`` (store.py:662, cache.py:391)
    carrying at most ``_run``'s ``--config`` / ``--ask-password`` pair - never
    ``-R`` / ``--hash`` / anything else, which would list the whole real Drive root.
    """
    if ":" not in target:
        return None
    if target.startswith(":"):
        return f"target {target!r} 是 rclone on-the-fly backend，不是 gdrive:"
    if not target.startswith("gdrive:"):
        head = target.partition(":")[0]
        if not head or "/" in head:
            return f"target {target!r} 是含 ':' 的本地路徑，一律視為越界（只允許 gdrive:…）"
        return f"remote {head!r} in {target!r} is not gdrive（含 ':' 的值只允許 gdrive:…）"
    rel = target[len("gdrive:"):]
    if root is not None:
        if not root or rel.startswith("/") or ".." in rel.split("/"):
            return f"target {target!r} escapes the folder root {root!r}"
        if cmd in RCLONE_ROOT_TARGET_SUBCOMMANDS:
            head = rel.split("/")[0] if rel else ""
            if head not in RCLONE_ROOTED_NAMES:
                return (f"target {target!r} 在 root 模式下不是 "
                        f"{sorted(RCLONE_ROOTED_NAMES)} 之下（不對資料夾根或白名單外的名稱動作）")
        return None
    if cmd == "mkdir" and _under_folder(rel, folder):
        return None
    if cmd == "lsjson" and rel == "" and words == ["lsjson", "gdrive:"] \
            and "--dirs-only" in flags and flags <= NONROOT_LSJSON_FLAGS:
        return None
    return f"target {target!r} is not under {folder!r}"


def _is_under(path: Path, root: Path) -> bool:
    """True when `path` (resolved) stays inside `root` (resolved); a symlink that leaves it is not."""
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, ValueError):
        return False


def _flag_value_violation(flag: str, value: str, *, config: str | None,
                          tmp_roots: tuple[str, ...],
                          expected_root: str | None) -> str | None:
    """Why one whitelisted flag's value is off-target, or None.

    Each value rule is the one agora's own calls need (grep of src/agora/store.py and
    the lease path, 2026-12-07): ``--config`` must be exactly the file ``make_env``
    chose, ``--drive-root-folder-id`` the very folder this run resolved and wrote to
    its root-id file, ``--transfers`` / ``--checkers`` integers, ``--include`` /
    ``--files-from`` colon-free (the fail-closed colon rule is about targets, not
    just positionals), and ``--files-from`` a listing the script itself wrote under
    its own temp dirs.
    """
    if flag == "--config":
        if config is None:
            return f"--config {value!r} 沒有 MEASURE_R4_CONF 可比對（fail-closed）"
        if value != config:
            return f"--config {value!r} 不是 make_env 指定的 {config!r}"
        return None
    if flag == "--ask-password":
        # agora always turns the prompt off; letting it prompt would fight the agent for
        # the terminal, and any other value is not a shape agora sends.
        return None if value == "false" else f"--ask-password={value!r} 不是 false"
    if flag == "--drive-root-folder-id":
        if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            return f"--drive-root-folder-id {value!r} 不是 [A-Za-z0-9_-]+"
        if expected_root is None:
            return ("--drive-root-folder-id 沒有 MEASURE_R4_ROOT 可比對（root-id 檔不存在，"
                    "fail-closed）")
        if value != expected_root:
            return (f"--drive-root-folder-id {value!r} 不是量測資料夾的 {expected_root!r}"
                    "（MEASURE_R4_ROOT 的 root-id）")
        return None
    if flag in ("--transfers", "--checkers"):
        return None if re.fullmatch(r"[0-9]+", value) else f"{flag} {value!r} 不是整數"
    if flag == "--include":
        return None if value and ":" not in value else f"--include {value!r} 不得含 ':'"
    if flag == "--files-from":
        if not value or ":" in value:
            return f"--files-from {value!r} 不得含 ':'"
        listing = Path(value)
        if not listing.is_absolute():
            return f"--files-from {value!r} 不是絕對路徑"
        if not tmp_roots:
            return f"--files-from {value!r} 沒有 MEASURE_R4_TMP 可比對（fail-closed）"
        if not any(_is_under(listing, Path(root)) for root in tmp_roots):
            return f"--files-from {value!r} 不在腳本暫存目錄下"
        return None
    return f"flag {flag!r} 不在白名單"


def guard_violation(argv: list[str], folder: str, *, config: str | None = None,
                    tmp_roots: tuple[str, ...] = (),
                    expected_root: str | None = None) -> str | None:
    """The reason this rclone argv would leave the test folder, or None.

    Fail-closed over the *shape* of the call (review 4 on MAS#711). Before this the
    guard listed what it refused and missed a flag it did not know
    (``--drive-team-drive``, ``--config`` pointing at another file); now only the
    calls agora itself sends are allowed at all:

    * the subcommand (the first token that is neither a flag nor a flag's value) must
      be one agora sends (``RCLONE_SUBCOMMANDS``);
    * every flag must be in ``RCLONE_VALUE_FLAGS`` / ``RCLONE_BOOLEAN_FLAGS`` - an
      unknown flag, a boolean flag carrying ``=value``, or ``--`` is off-target;
    * each value flag follows ``_flag_value_violation`` (``--config`` is the very file
      ``make_env`` chose, ``--drive-root-folder-id`` is the folder this run resolved
      into ``MEASURE_R4_ROOT``, ``--files-from`` is this script's own listing, ...);
    * every positional value keeps the fail-closed colon rule (``_target_violation``):
      a value that contains ``:`` must be ``gdrive:`` under the test folder.

    The subcommand is found by parsing, not by skipping a fixed set of words, so the
    non-root ``mkdir`` / ``lsjson`` exemptions no longer depend on flag order. With
    ``--drive-root-folder-id`` every relative ``gdrive:`` path is under that root, and
    the rooted path-mutating subcommands must name something agora really keeps under
    it; without a root id the only two calls allowed are the bootstrap
    ``mkdir gdrive:<folder>`` and the exact ``lsjson gdrive: --dirs-only`` shape that
    reads the root to find it. ``expected_root=None`` (no root-id file) refuses every
    rooted call - fail-closed, not "trust the value the caller sent".
    """
    root = None
    words: list[str] = []
    flags: set[str] = set()
    i = 0
    while i < len(argv):
        word = argv[i]
        if not word.startswith("-"):
            words.append(word)
            i += 1
            continue
        if word == "--":
            return "argv 含 '--' 終止符，不在白名單"
        flag, equals, inline = word.partition("=")
        if flag in RCLONE_VALUE_FLAGS:
            flags.add(flag)
            if equals:
                value = inline
                i += 1
            else:
                if i + 1 >= len(argv):
                    return f"rclone {flag} 沒有值"
                value = argv[i + 1]
                i += 2
            if (reason := _flag_value_violation(flag, value, config=config,
                                                tmp_roots=tmp_roots,
                                                expected_root=expected_root)) is not None:
                return reason
            if flag == "--drive-root-folder-id":
                root = value
            continue
        if word in RCLONE_BOOLEAN_FLAGS:
            flags.add(word)
            i += 1
            continue
        return f"flag {word!r} 不在白名單"
    if not words:
        return "empty rclone command"
    cmd, params = words[0], words[1:]
    if cmd not in RCLONE_SUBCOMMANDS:
        return f"rclone 子指令 {cmd!r} 不在白名單"
    for target in params:
        if (reason := _target_violation(target, folder, root, cmd, words=words,
                                        flags=frozenset(flags))) is not None:
            return reason
    return None


def write_wrapper(path: Path, *, calls_log: Path, marker: Path) -> None:
    """Write the rclone guard: same check as `guard_violation`, then run the real rclone.

    On an off-target argv it writes `marker` and exits 97 without calling Drive. On
    every real call it appends `{"argv", "rc", "stderr"}` to ``MEASURE_R4_RESULTS``
    (when set) - the lease CLI turns every rclone failure into exit 8 and drops
    rclone's words, so this record is the only place 403/429 stays readable.
    """
    source = f'''#!{sys.executable}
import json, os, subprocess, sys
sys.path.insert(0, {str(PERF_DIR)!r})
from measure_lease_r4 import GUARD_RC, guard_violation

folder_dir = os.environ["MEASURE_R4_FOLDER"]
config = os.environ.get("MEASURE_R4_CONF")
tmp_roots = tuple(p for p in os.environ.get("MEASURE_R4_TMP", "").split(os.pathsep) if p)
# The folder id this run resolved, read on every call: no file means every rooted
# call is refused (fail-closed), so a run that never got that far cannot touch Drive.
root_file = os.environ.get("MEASURE_R4_ROOT")
expected_root = None
if root_file:
    try:
        expected_root = open(root_file, encoding="utf-8").read().strip() or None
    except OSError:
        expected_root = None
argv = sys.argv[1:]
with open(os.environ["MEASURE_R4_CALLS"], "a", encoding="utf-8") as log:
    log.write(json.dumps(argv) + "\\n")
bad = guard_violation(argv, folder_dir, config=config, tmp_roots=tmp_roots,
                      expected_root=expected_root)
if bad:
    with open(os.environ["MEASURE_R4_MARKER"], "a", encoding="utf-8") as log:
        log.write(json.dumps({{"argv": argv, "why": bad}}) + "\\n")
    sys.exit(GUARD_RC)
real = os.environ.get("MEASURE_R4_REAL_RCLONE", "rclone")
try:
    proc = subprocess.run([real] + argv, capture_output=True)
    rc, out, err = proc.returncode, proc.stdout, proc.stderr
except OSError as e:
    rc, out = 127, b""
    err = ("wrapper could not start %s: %s\\n" % (real, e)).encode("utf-8")
sys.stdout.buffer.write(out)
sys.stdout.buffer.flush()
sys.stderr.buffer.write(err)
sys.stderr.buffer.flush()
results = os.environ.get("MEASURE_R4_RESULTS")
if results:
    with open(results, "a", encoding="utf-8") as log:
        log.write(json.dumps({{"argv": argv, "rc": rc,
                               "stderr": err.decode("utf-8", "replace")}}) + "\\n")
sys.exit(rc)
'''
    path.write_text(source, encoding="utf-8")
    path.chmod(0o755)


def ensure_empty_dir(path: Path, what: str) -> None:
    """The cold round wipes cache/state, so refusing a non-empty directory is the safety net."""
    if path.exists():
        if not path.is_dir():
            raise Refused(f"{what}={path} 不是目錄")
        if any(path.iterdir()):
            raise Refused(f"{what}={path} 不是空的；冷量測會清掉它，請給一個全新目錄")


def assert_isolated(home_root: Path, cache: Path, state: Path, config: Path, *,
                    dirs_must_be_inside: bool, config_must_be_inside: bool) -> None:
    """AGENTS.md「測試隔離」: refuse unless the paths are where we think they are.

    A dry run keeps everything under one temp root. A real run may take its own
    cache/state/config (rclone.conf lives there); HOME and TMPDIR still stay in a
    temp root, and cache/state/config must be exactly the ones we set.
    """
    from agora.store import Paths
    paths = Paths.from_env()
    for name, got, expected in (("cache", paths.cache, cache), ("state", paths.state, state),
                                ("config", paths.config, config)):
        assert got.resolve() == expected.resolve(), f"NOT ISOLATED: {name}={got} != {expected}"
    for name, got in (("cache", paths.cache), ("state", paths.state)):
        if dirs_must_be_inside:
            assert got.resolve().is_relative_to(home_root.resolve()), \
                f"NOT ISOLATED: {name}={got} not under {home_root}"
    if config_must_be_inside:
        assert paths.config.resolve().is_relative_to(home_root.resolve()), \
            f"NOT ISOLATED: config={paths.config} not under {home_root}"
    assert Path(os.environ["HOME"]).resolve().is_relative_to(home_root.resolve()), \
        "NOT ISOLATED: HOME"
    assert Path(os.environ["TMPDIR"]).resolve().is_relative_to(home_root.resolve()), \
        "NOT ISOLATED: TMPDIR"


def make_env(home_root: Path, *, dry_run: bool, cache: Path, state: Path,
             folder: str) -> Path:
    """Point the run at the playground and route rclone through the guard wrapper."""
    for var in ISOLATION_VARS + FAKE_VARS:
        os.environ.pop(var, None)
    home = home_root / "home"
    (home / ".claude").mkdir(parents=True)
    remote = home_root / "remote"
    remote.mkdir()
    config = home_root / "config" if dry_run else Path(
        os.environ.get("AGORA_CONFIG") or os.path.expanduser("~/.config/agora"))
    if dry_run:
        config.mkdir(parents=True, exist_ok=True)
    elif not (config / "rclone.conf").exists():
        raise Refused(f"真 Drive 量測需要 rclone.conf：{config}/rclone.conf 不存在")
    fake_exec = home_root / "fake-rclone-exec"
    fake_exec.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE_RCLONE}" "$@"\n',
                         encoding="utf-8")
    fake_exec.chmod(0o755)
    before = os.environ.get("AGORA_RCLONE") or "rclone"
    wrapper = home_root / "rclone-guard"
    write_wrapper(wrapper, calls_log=home_root / "rclone-calls.log",
                  marker=home_root / "path-violation.log")
    pythonpath = os.pathsep.join(
        [str(REPO / "src")] + ([os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else []))
    os.environ.update({
        "HOME": str(home),
        "TMPDIR": str(home_root),
        "AGORA_CLAUDE_HOME": str(home),
        "AGORA_CODEX_HOME": str(home / ".codex"),
        "AGORA_AGY_HOME": str(home / ".gemini"),
        "AGORA_CONFIG": str(config),
        "AGORA_CACHE_DIR": str(cache),
        "AGORA_STATE_DIR": str(state),
        "AGORA_FOLDER_NAME": folder,
        "AGORA_UPLOAD": "inline",
        "AGORA_CLAUDE_CMD": "/nonexistent/claude",
        "AGORA_OPENCODE_CMD": "/nonexistent/opencode",
        "AGORA_CODEX_CMD": "/nonexistent/codex",
        "AGORA_AGY_CMD": "/nonexistent/agy",
        "AGORA_RCLONE": str(wrapper),
        "MEASURE_R4_FOLDER": folder,
        "MEASURE_R4_CONF": str(config / "rclone.conf"),
        "MEASURE_R4_TMP": os.pathsep.join(str(p) for p in (home_root, cache, state, config)),
        "MEASURE_R4_CALLS": str(home_root / "rclone-calls.log"),
        "MEASURE_R4_MARKER": str(home_root / "path-violation.log"),
        "MEASURE_R4_ROOT": str(home_root / "root-id"),
        "MEASURE_R4_RESULTS": str(home_root / "rclone-results.log"),
        "MEASURE_R4_REAL_RCLONE": str(fake_exec) if dry_run else before,
        "PYTHONPATH": pythonpath,
        "PYTHONUNBUFFERED": "1",
    })
    if dry_run:
        os.environ["FAKE_REMOTE"] = str(remote)
        os.environ["ANGAREION_IDENTITY"] = "measure-lease-r4"
        os.environ["AGORA_LEASE_SETTLE"] = "0"   # the fake needs no settle, and 20 x 30 s is not the point here
    else:
        os.environ["ANGAREION_IDENTITY"] = (os.environ.get("ANGAREION_IDENTITY")
                                            or "measure-lease-r4")
        os.environ.pop("AGORA_LEASE_SETTLE", None)   # a real run measures the real settle
    return config


# ---------------------------------------------------------------------------
# Stop losses
# ---------------------------------------------------------------------------

class Stopper:
    """The three stop losses of R-4, all driven by injected clocks (never a wall-clock sleep in tests)."""

    def __init__(self, clock=time.monotonic, *, budget_s: float = BUDGET_S,
                 streak_limit: int = STREAK_LIMIT, started: float | None = None,
                 max_calls: int | None = MAX_CALLS):
        self.clock = clock
        self.started = clock() if started is None else started
        self.budget_s = budget_s
        self.streak_limit = streak_limit
        self.max_calls = max_calls
        self.streak = 0
        self.reason: str | None = None

    def elapsed(self) -> float:
        return self.clock() - self.started

    def time_reason(self) -> str | None:
        if self.reason is not None:
            return self.reason
        if self.elapsed() >= self.budget_s:
            self.reason = f"total time budget {self.budget_s:.0f}s reached"
            return self.reason
        return None

    def observe(self, rc: int, stderr: str, *, guard: bool = False) -> str | None:
        """One rclone-backed command's outcome; returns the stop reason once one is hit."""
        if self.reason is not None:
            return self.reason
        if guard or rc == GUARD_RC:
            self.reason = "rclone target outside the test folder (path stop loss)"
            return self.reason
        if re.search(r"\b(403|429)\b", stderr or ""):
            self.reason = "Drive answered 403/429; stopping instead of hammering it"
            return self.reason
        if rc == 0:
            self.streak = 0
            return None
        self.streak += 1
        if self.streak >= self.streak_limit:
            self.reason = f"{self.streak} unexpected results in a row (last exit {rc})"
        return self.reason

    def check_calls(self, count: int) -> str | None:
        """The rclone call stop loss: over ``max_calls`` (never at exactly it)."""
        if self.reason is not None:
            return self.reason
        if self.max_calls is not None and count > self.max_calls:
            self.reason = (f"rclone call budget {self.max_calls} exceeded ({count} calls); "
                           f"use --rounds {CALLS_BUDGET_ROUNDS} for about 200")
        return self.reason


class DriveWatch:
    """What the guard wrapper itself saw: the path marker and each real rclone result.

    The lease CLI turns every rclone failure into exit 8 and drops rclone's words
    (``lease_cli``'s ``unverified``), so the measured command's stderr cannot say
    403/429 and its rc cannot say "off-target". The wrapper writes the marker for
    an off-target call and one ``{argv, rc, stderr}`` record per real rclone run;
    this reads them after every measured command, so the stop losses act on the
    real chain instead of on what the lease layer chose to repeat.
    """

    def __init__(self, marker: Path, results: Path | None, *,
                 streak_limit: int = STREAK_LIMIT):
        self.marker = marker
        self.results = results
        self.streak_limit = streak_limit
        self.seen = 0
        self.streak = 0

    def marker_hit(self) -> bool:
        """True once the wrapper has recorded an off-target argv (the path stop loss)."""
        try:
            return bool(self.marker.read_text(encoding="utf-8").strip())
        except OSError:
            return False

    def new_records(self) -> list[dict]:
        """The records appended since the last call (never raises on a missing/broken file)."""
        if self.results is None:
            return []
        try:
            lines = self.results.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        fresh, self.seen = lines[self.seen:], len(lines)
        out = []
        for line in fresh:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    def check(self) -> str | None:
        """The stop reason the wrapper's own records show, or None."""
        if self.marker_hit():
            return "rclone target outside the test folder (path stop loss)"
        for record in self.new_records():
            if re.search(r"\b(403|429)\b", record.get("stderr") or ""):
                return "Drive answered 403/429; stopping instead of hammering it"
            if record.get("rc") == 0:
                self.streak = 0
            else:
                self.streak += 1
                if self.streak >= self.streak_limit:
                    return (f"{self.streak} rclone failures in a row "
                            f"(last exit {record.get('rc')})")
        return None


# ---------------------------------------------------------------------------
# Measurement
# ---------------------------------------------------------------------------

@dataclass
class Sample:
    """One timed lease command; no stdout, no stderr, no session content."""
    action: str
    seconds: float
    rc: int
    cold: bool


def percentile(values: list[float], p: float) -> float | None:
    """Nearest-rank percentile (no interpolation), so small n stays honest."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return ordered[rank - 1]


def summarize(samples: list[Sample], action: str) -> dict:
    mine = [s for s in samples if s.action == action]
    cold = [s for s in mine if s.cold]
    hot = [s for s in mine if not s.cold]
    times = [s.seconds for s in mine]
    hot_times = [s.seconds for s in hot]
    return {
        "n": len(mine),
        "cold": ({"seconds": cold[0].seconds, "rc": cold[0].rc} if cold else None),
        "hot": {"n": len(hot),
                "p50": percentile(hot_times, 50), "p95": percentile(hot_times, 95),
                "max": max(hot_times) if hot_times else None},
        "p50": percentile(times, 50),
        "p95": percentile(times, 95),
        "max": max(times) if times else None,
        "errors": sum(1 for s in mine if s.rc != 0),
    }


def measure(*, rounds: int, sessions: list[str], run, clock=time.monotonic,
            stop: Stopper, cold_start, calls=None, watch: "DriveWatch | None" = None,
            samples: list[Sample] | None = None) -> tuple[list[Sample], str | None]:
    """One measured W/Q/D/release per round on a rotating session; round 1 is cold.

    `run(action, ulid)` returns `(rc, stderr, seconds)`; `cold_start()` wipes
    cache/state once; `stop` decides when to give up; `calls()` (optional) is the
    rclone call counter for the call-budget stop loss; `watch` (optional) reads the
    guard wrapper's own marker/results after every command, so an off-target call
    or a 403/429 stops at once even when the lease layer swallowed it; `samples`
    (optional) is filled in place so partial results survive an exception. Returns
    the samples taken and the stop reason (None when every round finished).
    """
    samples = [] if samples is None else samples
    for round_no in range(1, rounds + 1):
        if (reason := stop.time_reason()) is not None:
            return samples, reason
        if calls is not None and (reason := stop.check_calls(calls())) is not None:
            return samples, reason
        cold = round_no == 1
        if cold:
            cold_start()
        target = sessions[(round_no - 1) % len(sessions)]
        for action in ("W", "Q", "D", "release"):
            if (reason := stop.time_reason()) is not None:
                return samples, reason
            rc, stderr, seconds = run(action, target)
            samples.append(Sample(action, seconds, rc, cold))
            if watch is not None and (reason := watch.check()) is not None:
                stop.reason = reason
                return samples, reason
            if (reason := stop.observe(rc, stderr)) is not None:
                return samples, reason
            if calls is not None and (reason := stop.check_calls(calls())) is not None:
                return samples, reason
    return samples, None


def run_lease(env: dict, action: str, ulid: str) -> tuple[int, str, float]:
    """One real `python -m agora.cli lease <action>` in a child process."""
    cli_action = {"D": "inspect", "W": "acquire", "Q": "renew"}.get(action, action)
    started = time.perf_counter()
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "agora.cli", "lease", cli_action,
             "--session", f"agora:{ulid}", "--json"],
            cwd=str(REPO), env=env, capture_output=True, text=True, timeout=CALL_TIMEOUT)
        return proc.returncode, proc.stderr, time.perf_counter() - started
    except subprocess.TimeoutExpired:
        return -1, f"timed out after {CALL_TIMEOUT}s", time.perf_counter() - started


# ---------------------------------------------------------------------------
# Sessions, cleanup, residue
# ---------------------------------------------------------------------------

def synthetic_document(ulid: str, index: int) -> str:
    """The smallest valid session document: a header and one synthetic line, nothing real."""
    from agora import header as h
    stamp = h.now_iso()
    header = {
        "type": "Session", "title": f"synthetic lease-r4 {index}", "tags": [],
        "id": f"agora:{ulid}", "refs": [], "case": None,
        "agora": {"header": 2, "created_at": stamp, "updated_at": stamp,
                  "relation": "import", "parents": [],
                  "source": {"agent": "synthetic", "session_id": f"lease-r4-{index}",
                             "created_at": stamp}},
    }
    return h.dump_document(header, f"synthetic lease-r4 session {index}\n")


def create_sessions(paths, home_root: Path, count: int, *, allow_existing: bool,
                    created: list[str] | None = None,
                    root_id_file: Path | None = None) -> list[str]:
    """Upload `count` synthetic session folders; refuse a test folder that already has sessions.

    `created` (optional) is appended to as soon as each upload succeeds, so a failure
    halfway still names the sessions that are on Drive and must be cleaned up.
    `root_id_file` (optional) is where the folder id this run resolved is written: the
    guard wrapper only lets ``--drive-root-folder-id`` through when its value is that
    id, so every rooted call after this point has a known target.
    """
    from agora import header as h, store
    drive = store.Drive(paths)
    folder_id = drive.folder_id()
    if root_id_file is not None:
        root_id_file.write_text(folder_id, encoding="utf-8")
    existing = drive.list_sessions() or {}
    if existing and not allow_existing:
        raise Refused(f"測試資料夾裡已經有 {len(existing)} 個 session；"
                      "這是獨立新資料夾的要求，要沿用請加 --allow-existing")
    ids = [] if created is None else created
    for i in range(count):
        ulid = h.new_ulid()
        local = home_root / f"session-{i}.md"
        local.write_text(synthetic_document(ulid, i), encoding="utf-8")
        drive.upload(local, ulid, "session.md")
        ids.append(ulid)
        print(f"[probe] created synthetic session {ulid}", file=sys.stderr, flush=True)
    return ids


def best_effort_release(run, sessions: list[str]) -> list[dict]:
    """Try to release every session; failures are reported, never raised."""
    out = []
    for ulid in sessions:
        rc, stderr, seconds = run("release", ulid)
        out.append({"session": ulid, "rc": rc, "seconds": round(seconds, 3)})
        print(f"[probe] release {ulid}: exit {rc}", file=sys.stderr, flush=True)
    return out


def delete_sessions(env: dict, sessions: list[str]) -> dict:
    """`agora delete session <ids> --yes` (one call), the R-4 cleanup step."""
    ids = ",".join(f"agora:{ulid}" for ulid in sessions)
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "agora.cli", "delete", "session", ids, "--yes"],
            cwd=str(REPO), env=env, capture_output=True, text=True, timeout=CALL_TIMEOUT)
    except subprocess.TimeoutExpired:
        return {"rc": -1, "error": f"delete timed out after {CALL_TIMEOUT}s"}
    return {"rc": proc.returncode,
            "stderr_tail": proc.stderr.strip().splitlines()[-3:] if proc.stderr else []}


def local_residue(*dirs: Path) -> dict:
    """Names (never contents) still under the local cache/state directories."""
    listed = {}
    for path in dirs:
        entries = []
        if path.exists():
            for item in sorted(path.rglob("*")):
                if len(entries) >= 50:
                    entries.append("...")
                    break
                entries.append(str(item.relative_to(path)))
        listed[str(path)] = entries
    return listed


def drive_residue(paths) -> list[str]:
    """Session IDs still under the test folder (a recursive listing, names only)."""
    from agora import store
    drive = store.Drive(paths)
    return sorted((drive.list_sessions() or {}))


def count_calls(path: Path) -> int:
    try:
        return sum(1 for _ in path.open(encoding="utf-8"))
    except OSError:
        return 0


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="agora lease cost probe (#711 / MLP#2244 R-4)")
    ap.add_argument("--dry-run", action="store_true",
                    help="use tests/fakes/fake_rclone.py; never touches real Drive")
    ap.add_argument("--i-have-authorization", action="store_true",
                    help="a real Drive run has the owner's single authorization")
    ap.add_argument("--cache-dir", type=Path, help="empty AGORA_CACHE_DIR for a real run")
    ap.add_argument("--state-dir", type=Path, help="empty AGORA_STATE_DIR for a real run")
    ap.add_argument("--config-dir", type=Path,
                    help="AGORA_CONFIG (with rclone.conf) for a real run; default from the env")
    ap.add_argument("--sessions", type=int, default=SESSIONS, help="test sessions to create (<= 4)")
    ap.add_argument("--rounds", type=int, default=ROUNDS, help="measured rounds per action")
    ap.add_argument("--max-calls", type=int, default=MAX_CALLS,
                    help=f"rclone call stop loss (default {MAX_CALLS}; one round is about "
                         f"{CALLS_PER_ROUND} calls, so 20 rounds is about 315 and "
                         f"--rounds {CALLS_BUDGET_ROUNDS} is about 195)")
    ap.add_argument("--out", type=Path, help="also write the JSON here")
    ap.add_argument("--keep", action="store_true", help="keep the temp playground")
    ap.add_argument("--allow-existing", action="store_true",
                    help="proceed even if the test folder already has sessions")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    started_at = time.time()
    started_mono = time.monotonic()
    folder = os.environ.get("AGORA_FOLDER_NAME") or FOLDER_PREFIX
    try:
        check_start(folder, dry_run=args.dry_run, authorized=args.i_have_authorization)
        if not args.dry_run and (args.cache_dir is None or args.state_dir is None):
            raise Refused("真 Drive 量測要 --cache-dir 與 --state-dir（兩個都要是空目錄）")
        if not 1 <= args.sessions <= 4:
            raise Refused("--sessions 只能是 1..4")
        if args.rounds < 1:
            raise Refused("--rounds 至少 1")
        if args.max_calls < 1:
            raise Refused("--max-calls 至少 1")
        if args.config_dir is not None and not args.dry_run:
            os.environ["AGORA_CONFIG"] = str(args.config_dir)
    except Refused as e:
        print(f"[probe] 拒絕：{e}", file=sys.stderr)
        return 2

    home_root = Path(tempfile.mkdtemp(prefix="agora-lease-r4-"))
    cache = args.cache_dir.resolve() if args.cache_dir else home_root / "cache"
    state = args.state_dir.resolve() if args.state_dir else home_root / "state"
    try:
        try:
            if args.cache_dir is not None:
                ensure_empty_dir(cache, "AGORA_CACHE_DIR")
            if args.state_dir is not None:
                ensure_empty_dir(state, "AGORA_STATE_DIR")
            config = make_env(home_root, dry_run=args.dry_run, cache=cache, state=state,
                              folder=folder)
            from agora import store
            assert_isolated(home_root, cache, state, config,
                            dirs_must_be_inside=args.cache_dir is None,
                            config_must_be_inside=args.dry_run)
        except Refused as e:
            print(f"[probe] 拒絕：{e}", file=sys.stderr)
            return 2

        paths = store.Paths.from_env()
        print(f"[probe] agora from {store.__file__}", file=sys.stderr, flush=True)
        print(f"[probe] folder={folder} cache={cache} state={state} "
              f"config={config} HOME={os.environ['HOME']} TMPDIR={os.environ['TMPDIR']}",
              file=sys.stderr, flush=True)
        env = dict(os.environ)
        calls_log = Path(os.environ["MEASURE_R4_CALLS"])
        marker_path = Path(os.environ["MEASURE_R4_MARKER"])
        results_path = Path(os.environ["MEASURE_R4_RESULTS"])
        estimated_calls = args.rounds * CALLS_PER_ROUND + 15
        print(f"[probe] estimated rclone calls: {estimated_calls} "
              f"({args.rounds} rounds x ~{CALLS_PER_ROUND} + ~15 setup/cleanup); "
              f"stop loss --max-calls {args.max_calls}", file=sys.stderr, flush=True)

        # Any failure below walks one abort protocol: release/delete what was created,
        # put the residue (and any failure reading it) in the JSON, and print it.
        samples: list[Sample] = []
        sessions: list[str] = []
        aborted: str | None = None
        error: str | None = None
        watch = DriveWatch(marker_path, results_path)
        root_id_file = Path(os.environ["MEASURE_R4_ROOT"])
        try:
            create_sessions(paths, home_root, args.sessions,
                            allow_existing=args.allow_existing, created=sessions,
                            root_id_file=root_id_file)
        except Refused as e:
            print(f"[probe] 拒絕：{e}", file=sys.stderr)
            return 2
        except Exception as e:      # noqa: BLE001 - the abort protocol wants every failure
            error = f"setup failed: {type(e).__name__}: {e}"
            aborted = error
            print(f"[probe] {error}", file=sys.stderr, flush=True)
        if aborted is None:
            try:
                samples, aborted = measure(
                    rounds=args.rounds, sessions=sessions,
                    run=lambda action, ulid: run_lease(env, action, ulid),
                    stop=Stopper(max_calls=args.max_calls),
                    cold_start=lambda: _cold_start(cache, state),
                    calls=lambda: count_calls(calls_log), watch=watch, samples=samples)
            except Exception as e:      # noqa: BLE001
                error = f"measure failed: {type(e).__name__}: {e}"
                aborted = aborted or error
                print(f"[probe] {error}", file=sys.stderr, flush=True)
        if watch.marker_hit() and "path stop loss" not in (aborted or ""):
            # an off-target call during setup is still the path stop loss
            marker_reason = "rclone target outside the test folder (path stop loss)"
            aborted = marker_reason if aborted is None else f"{aborted}; {marker_reason}"
        print(f"[probe] measured {len(samples)} samples, aborted={aborted!r}",
              file=sys.stderr, flush=True)

        path_stopped = aborted is not None and "path stop loss" in aborted
        cleanup: dict = {}
        try:
            if path_stopped:
                # A path stop loss means Drive is off-limits until a human looks: do not
                # touch it, and say so, rather than trying release/delete through it.
                cleanup["release"] = "skipped: path stop loss"
                cleanup["delete"] = "skipped: path stop loss"
            elif not sessions:
                cleanup["release"] = "no sessions created"
                cleanup["delete"] = "no sessions created"
            else:
                if aborted is not None:
                    cleanup["released"] = best_effort_release(
                        lambda action, ulid: run_lease(env, action, ulid), sessions)
                _clear_rate_state(state)
                cleanup["delete"] = delete_sessions(env, sessions)
        except Exception as e:      # noqa: BLE001 - cleanup must never hide the JSON
            error = error or f"cleanup failed: {type(e).__name__}: {e}"
            cleanup["error"] = error
            aborted = aborted or error
            print(f"[probe] {error}", file=sys.stderr, flush=True)

        residue: dict = {"drive_sessions": None, "local": local_residue(cache, state)}
        if path_stopped:
            residue["drive_sessions"] = "skipped: path stop loss"
        else:
            try:
                residue["drive_sessions"] = drive_residue(paths)
            except Exception as e:  # noqa: BLE001 - a failed residue check is a field, not a raise
                residue["drive_error"] = f"{type(e).__name__}: {e}"
                if aborted is None:
                    aborted = f"drive residue check failed: {e}"
                print(f"[probe] residue check failed: {e}", file=sys.stderr, flush=True)
        deleted = cleanup.get("delete")
        residue["drive_trash"] = {
            "checked": False,
            "note": "垃圾桶未清點：這支腳本不列 Drive 垃圾桶；delete 的語意是移到垃圾桶，"
                    "請到 Drive 垃圾桶確認這些測試 session",
            "maybe_trashed": list(sessions)
            if isinstance(deleted, dict) and deleted.get("rc") == 0 else [],
        }
        cleanup["aborted"] = aborted is not None

        result = {
            "issue": 711,
            "mode": "dry-run" if args.dry_run else "real",
            "folder": folder,
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started_at)),
            "elapsed_s": round(time.monotonic() - started_mono, 3),
            "rounds": args.rounds,
            "max_calls": args.max_calls,
            "sessions": sessions,
            "error": error,
            "samples": {action: [asdict(s) for s in samples if s.action == action]
                        for action in ("D", "W", "Q", "release")},
            "summary": {action: summarize(samples, action)
                        for action in ("D", "W", "Q", "release")},
            "aborted": aborted,
            "cleanup": cleanup,
            "residue": residue,
            "drive": {"measured_operations": len(samples),
                      "estimated_calls": estimated_calls,
                      "rclone_calls": count_calls(calls_log)},
        }
        text = json.dumps(result, ensure_ascii=False, indent=2)
        print(text)
        if args.out:
            args.out.write_text(text + "\n", encoding="utf-8")
        print(f"[probe] measured operations={len(samples)} "
              f"rclone calls={result['drive']['rclone_calls']}; drive residue="
              f"{residue['drive_sessions']}", file=sys.stderr, flush=True)
        return 1 if aborted else 0
    finally:
        if args.keep:
            print(f"[probe] kept {home_root}", file=sys.stderr, flush=True)
        else:
            shutil.rmtree(home_root, ignore_errors=True)


def _clear_rate_state(state: Path) -> None:
    """Forget the back-off record in the script's own state dir before the delete step (#744).

    A 403/429 stop writes ``rate-state.json`` there and `agora delete` is gated by it, which
    would leave the sessions this run created on Drive. The directory is this run's, empty at
    the start; deleting the file is the documented reset. One delete call follows, as before.

    This deliberately bypasses the C-37 gate for that single cleanup call (the script owns the
    sessions it created); if Drive still refuses, they stay on Drive and show up in ``residue``.
    """
    from agora import backoff
    (state / backoff.STATE_FILE).unlink(missing_ok=True)


def _cold_start(cache: Path, state: Path) -> None:
    """The cold round: fresh cache/state, as R-4 defines it."""
    for path in (cache, state):
        shutil.rmtree(path, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
