"""#624: `store.really_gone` is the public entry for the "is it gone" rule (#152 / #164).

The rule itself does not change: a listing left the id out (or showed a folder without
`session.md`), so one directed look decides. Only "not there" or "orphans" is gone; a
folder that answers, an empty one, or a failed look is not a deletion; a response we
cannot read is a failed look too (#607: False, never raised, when the root ID is set). T-1 asks `really_gone` itself - the
`_lost_in_cloud` answer (#608 T-6) is a different layer and is not reused here.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import inspect
import shutil
import sys

import pytest

from agora import cache, cli, store
from test_directed_confirm import world  # noqa: F401
from test_segment_write import FAKE, _drive_folder, data_of, env  # noqa: F401


def _say():
    lines = []
    return lines, lines.append


def _remove_files(folder):
    for path in folder.iterdir():
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()


# --- T-1: what `really_gone` itself answers -------------------------------------------------


@pytest.mark.parametrize("case,answer,said", [
    ("gone", True, None),                 # rclone says the folder is not there
    ("orphans", True, "孤兒"),             # files but no session.md
    ("alive", False, "直接查還在"),         # session.md is there
    ("empty", False, "直接查是空的"),       # folder answers with nothing in it
    ("failed", False, "直接查也失敗"),       # the look itself failed
])
def test_t1_really_gone_answers_the_six_way_table(world, monkeypatch, case, answer, said):
    paths, x, y, env = world
    folder = _drive_folder(env, x)
    if case == "gone":
        shutil.rmtree(folder)
    elif case == "orphans":
        (folder / "session.md").unlink()               # only what a broken purge leaves
    elif case == "empty":
        _remove_files(folder)                          # the folder still answers
    elif case == "failed":
        def broken(self, ulid, **kw):
            raise store.StoreError("rclone lsjson 失敗（rc=1）：500 backend error")
        monkeypatch.setattr(store.Drive, "list_one", broken)

    lines, say = _say()
    assert store.really_gone(store.Drive(paths), x, say) is answer
    if said is not None:
        assert any(said in line for line in lines), lines


def test_really_gone_unreadable_is_false(world, monkeypatch):
    """#607 C-5 (flips T-1): rclone exits 0 but the output is not the file list `list_one`
    reads, with the root ID set. That is a failed look: False, one line that says so."""
    paths, x, y, env = world
    drive = store.Drive(paths)
    monkeypatch.setattr(store.Drive, "_run", lambda self, *a, **kw: "這不是 JSON\r\n")

    lines, say = _say()
    assert store.really_gone(drive, x, say) is False
    assert len(lines) == 1 and "直接查也失敗" in lines[0] and "回應讀不懂" in lines[0], lines


def test_really_gone_bootstrap_unreadable_still_raises(world, monkeypatch, tmp_path):
    """#607 C-5 (bootstrap, J-6): with the root ID not set yet, `folder_id()` reads the root
    listing itself; a bad reply there still raises (not changed by #607, kept on purpose)."""
    paths, x, y, env = world
    wrapper = tmp_path / "rclone-bad-root"
    wrapper.write_text(f'#!/bin/sh\n'
                       f'case "$*" in *"lsjson gdrive: --dirs-only"*) echo "not json"; exit 0;; esac\n'
                       f'exec {sys.executable} {FAKE} "$@"\n')
    wrapper.chmod(0o755)
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_FOLDER_NAME", "agora-bootstrap-607")   # no root ID for this name yet

    with pytest.raises(ValueError):
        store.really_gone(store.Drive(paths), x, lambda _line: None)


# --- T-2: a bad look-timeout setting is an error --------------------------------------------


@pytest.mark.parametrize("value", ["not-a-number", "0", "-3"])
def test_t2_a_bad_look_timeout_is_a_StoreError(world, monkeypatch, value):
    paths, x, y, env = world
    monkeypatch.setenv("AGORA_LOOK_TIMEOUT_SECONDS", value)

    with pytest.raises(store.StoreError):
        store.really_gone(store.Drive(paths), x, lambda _line: None)


# --- T-3: the old private name is gone ------------------------------------------------------


def test_t3_the_old_private_name_is_gone_and_no_module_mentions_it():
    assert callable(store.really_gone)
    assert not hasattr(store, "_really_gone")
    for module in (store, cli, cache):
        assert "_really_gone" not in inspect.getsource(module), module.__name__
