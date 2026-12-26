import _guard

import pytest

from agora import cache, lease, publish, store
from test_push_all_874 import env, pinned, drain_cli, fail_everything, line, OFFLINE
from test_upload_batch import _stage
import test_lease_exit_695 as L


@pytest.fixture(autouse=True)
def explicit_failure_message(monkeypatch):
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", OFFLINE)


def update(tmp_path, monkeypatch, managed=False):
    a = L.machine(tmp_path, "a", monkeypatch)
    u = L._new(a)
    cache.pull(a, [u], {})
    L._edit_here(a, u)
    if managed:
        lease.mark_seen(a, u)
    return a, u


def fail_look(monkeypatch, target=None):
    original = store._confirmation_look
    calls = []
    def look(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2 and (target is None or target in str(args)):
            return store._Look(None, {}, store.StoreError(OFFLINE, returncode=1))
        return original(*args, **kwargs)
    monkeypatch.setattr(store, "_confirmation_look", look)
    return calls


def test_c991_1_unmanaged_update_offline(env, tmp_path, monkeypatch, capsys):
    a, u = update(tmp_path, monkeypatch)
    fail_everything(monkeypatch, OFFLINE)
    code, out, err = drain_cli(capsys)
    assert code == 13, err
    assert out == line(1)
    assert "agora-remote-offline" not in err
    assert (a.outbox / u).is_dir()


def test_c991_2_managed_update_offline(env, tmp_path, monkeypatch, capsys):
    a, u = update(tmp_path, monkeypatch, True)
    fail_everything(monkeypatch, OFFLINE)
    code, _, err = drain_cli(capsys)
    assert code == 13, err
    assert "agora-lease-" not in err
    assert (a.outbox / u).is_dir()


@pytest.mark.parametrize("managed", [False, True])
def test_c991_3_batch_listing_offline(env, tmp_path, monkeypatch, capsys, managed):
    update(tmp_path, monkeypatch, managed)
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)
    fail_everything(monkeypatch, OFFLINE)
    code, _, err = drain_cli(capsys)
    assert code == 13, err


def test_c991_4_second_directed_look_offline(env, tmp_path, monkeypatch, capsys):
    a, u = update(tmp_path, monkeypatch)
    calls = fail_look(monkeypatch)
    code, _, err = drain_cli(capsys)
    assert len(calls) >= 2
    assert code == 13, err
    assert (a.outbox / u).is_dir()


@pytest.mark.parametrize("managed", [False, True])
def test_c991_5_non_offline_failure(env, tmp_path, monkeypatch, capsys, managed):
    update(tmp_path, monkeypatch, managed)
    fail_everything(monkeypatch, "injected failure")
    code, _, err = drain_cli(capsys)
    assert code == (8 if managed else 3), err


def test_c991_6_conflict_without_offline(env, tmp_path, monkeypatch, capsys):
    a, u = update(tmp_path, monkeypatch, True)
    L._write_lease(env, u, L.OTHER, L.NOW + 300)
    code, _, err = drain_cli(capsys)
    assert code == 7, err
    assert f"agora-lease-conflict agora:{u}" in err


def test_c991_7_trash_only_offline(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    paths.trash_queue.mkdir(parents=True)
    (paths.trash_queue / "01HZ0000000000000000000001").write_text("")
    fail_everything(monkeypatch, OFFLINE)
    code, out, err = drain_cli(capsys)
    assert code == 3, err
    assert out == line(1)


def test_c991_8_conflict_and_offline(env, tmp_path, monkeypatch, capsys):
    a = L.machine(tmp_path, "a", monkeypatch)
    u, v = L._new(a), L._new(a)
    cache.pull(a, [u, v], {})
    L._edit_here(a, u)
    L._edit_here(a, v)
    lease.mark_seen(a, u)
    L._write_lease(env, u, L.OTHER, L.NOW + 300)
    original = store._confirmation_look
    def look(*args, **kwargs):
        if v in str(args):
            return store._Look(None, {}, store.StoreError(OFFLINE, returncode=1))
        return original(*args, **kwargs)
    monkeypatch.setattr(store, "_confirmation_look", look)
    code, out, err = drain_cli(capsys)
    assert code == 13, err
    assert out == line(2)
    assert not any(line.startswith("agora-lease-conflict ") for line in err.splitlines())
    assert (a.outbox / u).is_dir() and (a.outbox / v).is_dir()


def test_c991_9_error_record_still_counts(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    _stage(paths)
    monkeypatch.setattr(publish, "note_offline", lambda *args, **kwargs: None)
    fail_everything(monkeypatch, OFFLINE)
    code, _, err = drain_cli(capsys)
    assert code == 13, err
