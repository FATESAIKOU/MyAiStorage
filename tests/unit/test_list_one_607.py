"""#607: `Drive.list_one` is the boundary for "rclone said 0 but the output is not a file list".

rclone exiting 0 with output that `list_one` cannot read becomes one StoreError (returncode
None, a fixed message that never quotes the output). `_directed_look` then reads it as a
failed look, never as "not there" (C-2, C-4). A bad config file is not that case: `_run` keeps
its own errors (the boundary test below).

The output is faked by replacing `Drive._run` (the design allows it, §6): `_run` is the one
place rclone's stdout comes from, so the reading under test is the real `list_one`.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import shutil
import sys

import pytest

from agora import store
from test_segment_write import FAKE, _drive_folder, _stage, data_of, env  # noqa: F401

READ_FAIL = "rclone lsjson 的回應讀不懂（不是檔案清單的 JSON）"

# rclone's stdout (rc=0) that is not a file list. Each must come out as StoreError (C-2)
# except the empty ones, which are C-1's `{}`.
UNREADABLE = [
    "not json",
    "\n",                                              # only whitespace: not empty (C-1)
    "{}",
    '"abc"',
    "null",
    "[1]",
    '["x.bin"]',
    '[{"Path": "x"}]',                                 # no Name
    '[{"Name": 5}]',                                   # would have read as an orphan, "not there"
    '[{"Name": ""}]',
    '[{"Name": "session.md", "Hashes": []}]',
    '[{"Name": "x.bin", "Hashes": []}]',
    '[{"Name": "x.bin", "Hashes": 0}]',
    '[{"Name": "x.bin", "Hashes": false}]',
    '[{"Name": "x.bin", "Hashes": "abc"}]',
    '[{"Name": "x.bin", "Hashes": {"md5": null}}]',
    '[{"Name": "session.md", "Hashes": {"md5": 5}}]',
    "[" * 100000,                                      # RecursionError inside json.loads
    "directory not found",                             # the words, but not JSON
    '{"error": "directory not found"}',                # JSON, but not a list
]


# rclone's stdout is not UTF-8: `_run` raises UnicodeDecodeError, which list_one does not
# turn into StoreError (#607 J-1 withdrawn, C-2 note). Only the caller's `except` sees it.
NON_UTF8 = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")


def _drive_with_output(monkeypatch, output):
    """A real Drive whose rclone answers `output` (rc=0)."""
    drive = store.Drive(store.Paths.from_env())
    monkeypatch.setattr(store.Drive, "_run", lambda self, *a, **kw: output)
    return drive


# --- C-1: the good shapes, unchanged ------------------------------------------------------------


@pytest.mark.parametrize("output,expected", [
    ('[{"Name": "session.md", "Hashes": {"md5": "aa"}}]', {"session.md": "aa"}),   # md5 present
    ('[{"Name": "raw.bin"}]', {"raw.bin": ""}),                                    # Hashes absent
    ('[{"Name": "raw.bin", "Hashes": null}]', {"raw.bin": ""}),                    # Hashes null
    ('[{"Name": "raw.bin", "Hashes": {}}]', {"raw.bin": ""}),                      # object, no md5
], ids=["md5", "absent", "null", "empty-object"])
def test_list_one_good_shapes(monkeypatch, output, expected):
    assert _drive_with_output(monkeypatch, output).list_one("01ABC") == expected


# --- C-1: empty output is an empty folder, not a failure ----------------------------------------


@pytest.mark.parametrize("output", ["", "[]"], ids=["empty-string", "empty-list"])
def test_list_one_empty_output_is_empty_dict(monkeypatch, output):
    assert _drive_with_output(monkeypatch, output).list_one("01ABC") == {}


# --- C-2: unreadable output is one StoreError with a fixed, output-free message ------------------


@pytest.mark.parametrize("output", UNREADABLE, ids=[repr(o)[:40] for o in UNREADABLE])
def test_list_one_unreadable_raises_store_error(monkeypatch, output):
    drive = _drive_with_output(monkeypatch, output)
    with pytest.raises(store.StoreError) as info:
        drive.list_one("01ABC")
    assert info.value.returncode is None
    assert str(info.value) == READ_FAIL
    assert "directory not found" not in str(info.value)


def test_list_one_config_errors_are_not_unreadable_output():
    """C-2 boundary: `folder_id()` runs inside `_run`, before rclone; a bad config file raises
    its own ValueError and is not called "rclone 回應讀不懂"."""
    drive = store.Drive(store.Paths.from_env())   # the root ID is not set: folder_id() will read the file
    drive.settings_file.parent.mkdir(parents=True, exist_ok=True)
    drive.settings_file.write_text("{ not json")
    with pytest.raises(ValueError) as info:
        drive.list_one("01ABC")
    assert not isinstance(info.value, store.StoreError)


# --- C-4: `_directed_look` reads unreadable output as a failed look ----------------------------


@pytest.mark.parametrize("output", UNREADABLE, ids=[repr(o)[:40] for o in UNREADABLE])
def test_directed_look_unreadable_is_failed(monkeypatch, output):
    look = store._directed_look(_drive_with_output(monkeypatch, output), "01ABC")
    assert store._folder_state(look) == "failed"
    assert look.there is None


def test_directed_look_empty_output_is_empty_not_failed(monkeypatch):
    look = store._directed_look(_drive_with_output(monkeypatch, ""), "01ABC")
    assert store._folder_state(look) == "empty"


# --- C-6: one unreadable look does not stall the sync round -------------------------------------

A, B, C = "01" + "A" * 24, "01" + "B" * 24, "01" + "C" * 24


class _Marks:
    """Stands in for the Index: only `add_missing` is used by `_confirm_missing`."""
    def __init__(self):
        self.marked = []

    def add_missing(self, ulids):
        self.marked.extend(ulids)


def test_sync_unreadable_look_does_not_stall_the_round(monkeypatch):
    """C-6: A's look reads unreadable -> A is not marked, the cursor moves past it, B and C are
    asked after it, and the next round does not start on A again (the old behaviour: the
    exception escaped `_confirm_missing`, the cursor stayed on A, and A came first every round)."""
    asked = []

    def run(self, *args, **kw):
        ulid = args[1].split("/")[-1]
        asked.append(ulid)
        if ulid == A:
            return "not json"
        raise store.StoreError("rclone lsjson 失敗（rc=3）", returncode=3)     # the folder is not there

    monkeypatch.setattr(store.Drive, "_run", run)
    monkeypatch.setenv("AGORA_MISSING_LOOKS", "1")      # one look a round, so the rounds take turns
    paths = store.Paths.from_env()
    drive, marks = store.Drive(paths), _Marks()
    for _ in range(3):
        store._confirm_missing(paths, drive, marks, [A, B, C], lambda _line: None)
    assert asked == [A, B, C]
    assert marks.marked == [B, C]
    assert (paths.state / store.MISSING_CURSOR).read_text() == C


# --- C-8: `_recreated_by_us` reads unreadable as "not ours", and says why --------------------------


def test_recreated_by_us_unreadable_is_false(monkeypatch):
    drive = _drive_with_output(monkeypatch, "not json")
    lines, blocked = [], []
    assert store._recreated_by_us(drive, A, set(), lines.append, blocked) is False
    assert blocked == []
    assert len(lines) == 1 and "直接查也失敗" in lines[0] and "回應讀不懂" in lines[0], lines


# --- C-14: a segment download's own error stands when the look is unreadable ----------------------


def test_segments_gone_unreadable_keeps_the_download_error(monkeypatch):
    drive = _drive_with_output(monkeypatch, "not json")
    assert store._segments_gone(drive, A, ["chunks/1/0000.bin"]) is False


def test_sync_unreadable_look_does_not_stall_the_round_and_writes_last_sync(env, monkeypatch, tmp_path):
    """C-6 at the `sync` level (the real Drive, the fake rclone): three sessions, two really gone from
    Drive and one still there but missing from the listing whose own look reads unreadable. One look
    a round: round 1 asks the first one (unreadable: not marked, cursor on it), round 2 asks the next,
    round 3 the last, and the round never starts again on the first. Every round writes `last-sync`."""
    paths = store.Paths.from_env()
    ulids = [_stage(paths, data_of(1, tag=i))[0] for i in range(3)]
    store.upload_batch(store.Drive(paths), paths)
    store.sync(paths)                                   # all three are known here
    first, second, third = sorted(ulids)
    shutil.rmtree(_drive_folder(env, second))           # really gone: the look says "not there"
    shutil.rmtree(_drive_folder(env, third))
    monkeypatch.setenv("FAKE_RCLONE_OMIT", first)        # the listing misses it; its own look is unreadable
    wrapper = tmp_path / "rclone-look"
    wrapper.write_text(f'#!/bin/sh\ncase "$*" in *"lsjson gdrive:sessions/{first}"*) '
                       f'echo "<html>500</html>"; exit 0;; esac\n'
                       f'exec {sys.executable} {FAKE} "$@"\n')
    wrapper.chmod(0o755)
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_MISSING_LOOKS", "1")
    cursor, stamp = paths.state / store.MISSING_CURSOR, paths.state / "last-sync"

    store.sync(paths)                                   # round 1
    assert cursor.read_text() == first                  # the cursor moved past it
    assert store.Index(paths).missing_in_cloud() == []  # unreadable is not marked
    assert stamp.is_file()
    stamps = [float(stamp.read_text())]

    store.sync(paths)                                   # round 2: starts on the next one, not on first
    assert cursor.read_text() == second
    assert store.Index(paths).missing_in_cloud() == [second]
    stamps.append(float(stamp.read_text()))

    store.sync(paths)                                   # round 3
    assert cursor.read_text() == third
    assert store.Index(paths).missing_in_cloud() == sorted([second, third])
    stamps.append(float(stamp.read_text()))
    assert stamps == sorted(stamps)                     # last-sync is written by each round, in order
