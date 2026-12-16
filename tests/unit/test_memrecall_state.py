"""memrecall state directory and CLI shell (C-14, C-11 index part)."""

from __future__ import annotations
import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import os
import stat
import sys

import pytest

from memrecall import cli, store
from _memrecall_world import ULID_A, world  # noqa: F401


def test_c14_state_dir_under_tmp_is_refused_with_exit_3(monkeypatch, capsys):
    # the real rule, unpatched: pytest's tmp_path really is under /tmp
    for var in ("XDG_STATE_HOME",):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("MEMRECALL_STATE_DIR", "/tmp/memrecall-test-must-not-exist")
    assert cli.main(["index", "--all"]) == 3
    assert not os.path.exists("/tmp/memrecall-test-must-not-exist")
    assert "/tmp" in capsys.readouterr().err
    with pytest.raises(store.StateDirError):
        store.resolve_state_dir({"HOME": "/tmp/h"})


def test_c14_symlink_into_tmp_is_refused(tmp_path, monkeypatch):
    link = tmp_path / "link"
    link.symlink_to("/tmp")
    with pytest.raises(store.StateDirError):
        store.resolve_state_dir({"MEMRECALL_STATE_DIR": str(link / "x")})


def test_c14_default_location_is_under_home_state(monkeypatch):
    monkeypatch.setattr(store, "FORBIDDEN_ROOTS", ())
    got = store.resolve_state_dir({"HOME": "/home/someone"})
    assert str(got) == "/home/someone/.local/state/memrecall"


def test_c14_index_file_is_0600_and_dir_0700_even_if_it_pre_existed_loose(world):
    mode = lambda p: stat.S_IMODE(os.stat(p).st_mode)  # noqa: E731
    assert mode(world.store.path) == 0o600 and mode(world.state) == 0o700
    world.store.close()
    os.chmod(world.store.path, 0o644)
    reopened = store.Store(world.state)
    assert mode(reopened.path) == 0o600
    reopened.close()
    world.store = store.Store(world.state)


def test_c14_index_file_symlinked_into_forbidden_root_is_refused(world, tmp_path, monkeypatch):
    forbidden = tmp_path / "forbidden"
    forbidden.mkdir()
    for dangling in (False, True):
        state = tmp_path / f"s{dangling}"
        state.mkdir()
        target = forbidden / f"idx{dangling}.sqlite3"
        if not dangling:
            target.touch()
        (state / store.DB_NAME).symlink_to(target)
        with pytest.raises(store.StateDirError):
            store.Store(state)
        assert dangling is False or not target.exists()       # a refused open creates nothing


def test_c14_existing_loose_state_dir_is_tightened_to_0700(world):
    world.store.close()
    os.chmod(world.state, 0o755)
    reopened = store.Store(world.state)
    assert stat.S_IMODE(os.stat(world.state).st_mode) == 0o700
    reopened.close()
    world.store = store.Store(world.state)


def test_c14_scratch_file_for_credscan_is_private(world):
    world.put(ULID_A, "x\n")
    world.run()
    assert not list((world.state / "scratch").iterdir())      # removed after use
    assert stat.S_IMODE(os.stat(world.state / "scratch").st_mode) == 0o700


def test_status_without_an_index_exits_3_and_does_not_create_one(world, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(tmp_path / "other-state"))
    assert cli.main(["status"]) == 3
    assert not (tmp_path / "other-state").exists()


def test_cli_index_then_status_and_agora_down_is_exit_3(world, monkeypatch, capsys):
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(world.state))
    monkeypatch.setenv("MEMRECALL_AGORA_CMD", f"{sys.executable} {world.cli.cmd[1]}")
    world.put(ULID_A, "some text\n")
    assert cli.main(["index", "--once", "--all"]) == 0
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "索引完整" in out and "nodes: 1" in out and "last_run_ok: 1" in out
    world.set(search_exit=1)
    assert cli.main(["index", "--all"]) == 3
    assert cli.main(["status"]) == 0
    assert "last_run_ok: 0" in capsys.readouterr().out


def test_cli_version_and_usage(capsys):
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out.startswith("memrecall ")
    assert cli.main(["no-such-command"]) == 2
    assert cli.main(["find"]) == 2                 # the query is required
