import _guard

import contextlib
import shutil
import sqlite3
from pathlib import Path

import pytest

from agora import cli, header as h, store
from test_upload_batch import env, _content_check_setup, _stage, _kept_header
import test_cli_sync as cs


def test_1_uploader_put_back_keeps_claimed_version(env, monkeypatch):
    paths = store.Paths.from_env()
    x = _stage(paths)
    folder = paths.outbox / x
    store.stage(paths, _kept_header(x, 'old'), 'old-content\n', b'old', update=True, kind='continue')
    real_stage = store.stage
    writer_blocked = False
    def fail_after_new(p, hdr, body, raw, *args, **kwargs):
        nonlocal writer_blocked
        try:
            with store.session_write_lock(p, x, timeout=0):
                real_stage(p, _kept_header(x, 'new'), 'new-content\n', b'new', update=True, kind='continue')
        except store.EditLockTimeout:
            writer_blocked = True
        raise OSError('injected failure')
    monkeypatch.setattr(store, 'stage', fail_after_new)
    store._rescue_deleted(paths, folder, x, lambda _: None)
    assert writer_blocked, 'writer acquired X lock during uploader rescue'
    contents = [p.read_text() for p in paths.outbox.glob('*/session.md')]
    contents += [p.read_text() for p in paths.outbox.glob('.done-*/session.md')]
    assert any('old-content' in text for text in contents), 'claimed old-content disappeared'


def test_1_foreground_put_back_keeps_claimed_version(tmp_path, monkeypatch, capsys):
    cs.env.__wrapped__(tmp_path, monkeypatch)
    a, x, agent, drive, hdr, body, raw, exported = cs._deleted_mid_run(capsys, 'later')
    paths = store.Paths.from_env()
    store.stage(paths, _kept_header(x, 'old'), 'old-content\n', b'old', update=True, kind='continue')
    record = {'agora_id': a, 'agent': 'opencode', 'dir': '/tmp', 'agent_session_id': 'ses_a', 'parent': {'id': a}}
    run = cli._Run(paths, record)
    run.state_path = tmp_path / 'continue-state.json'
    run.continue_state = {"written": []}
    real = cli._save
    writer_blocked = False
    def save_then_stage(*args, **kwargs):
        nonlocal writer_blocked
        result = real(*args, **kwargs)
        try:
            with store.session_write_lock(paths, x, timeout=0):
                store.stage(paths, _kept_header(x, 'new'), 'new-content\n', b'new', update=True, kind='continue')
        except store.EditLockTimeout:
            writer_blocked = True
        return result
    monkeypatch.setattr(cli, '_save', save_then_stage)
    cli._save_continue(paths, run, agent, exported, target_id=a, hdr=hdr, is_new=True)
    assert writer_blocked, 'writer acquired X lock during foreground rescue'
    docs = [p.read_text() for p in paths.outbox.glob('*/session.md')]
    docs += [p.read_text() for p in paths.outbox.glob('.done-*/session.md')]
    assert any('old-content' in doc for doc in docs), 'foreground discarded claimed old-content'


def test_3_child_raw_unavailable(env):
    paths, x, child = _content_check_setup(env)
    child_hdr = store.read_entry(paths.outbox / child)
    rawname = store.raw_name(child_hdr['agora']['raw'])
    (paths.outbox / child / rawname).unlink()
    (paths.mirror / child / rawname).unlink()
    store._rescue_deleted(paths, paths.outbox / x, x, lambda _: None)
    copies = list(paths.outbox.glob(f'*/{rawname}')) + list(paths.outbox.glob(f'.done-*/{rawname}'))
    assert copies, 'claimed raw disappeared; child raw is unavailable'


@pytest.mark.parametrize('reason', ['missing_id', 'not_continue', 'before_remember'])
def test_4_repeated_interrupts_keep_content(env, monkeypatch, reason):
    paths = store.Paths.from_env()
    x = _stage(paths)
    hdr = _kept_header(x, 'recover')
    if reason == 'missing_id': hdr['agora']['source'].pop('session_id')
    kind = 'edit' if reason == 'not_continue' else 'continue'
    store.stage(paths, hdr, 'recover-body\n', b'recover', update=True, kind=kind)
    real = store.remember
    def interrupt(p, folder, *args, **kwargs):
        if reason != 'before_remember': real(p, folder, *args, **kwargs)
        raise RuntimeError('interrupted')
    for _ in range(2):
        with monkeypatch.context() as m:
            m.setattr(store, 'remember', interrupt)
            with pytest.raises(RuntimeError, match='interrupted'):
                store._rescue_deleted(paths, paths.outbox / x, x, lambda _: None)
        store.restore_done(paths)
    copies = [p for p in paths.outbox.glob('*/session.md') if p.parent.name != x]
    assert len(copies) >= 1, f'{reason}: no rescued copy after two interruptions'
    assert all('recover-body' in p.read_text() for p in copies)


def test_5_foreground_holds_lock_until_release(tmp_path, monkeypatch, capsys):
    cs.env.__wrapped__(tmp_path, monkeypatch)
    a, x, agent, drive, hdr, body, raw, exported = cs._deleted_mid_run(capsys, 'later')
    paths = store.Paths.from_env()
    record = {'agora_id': a, 'agent': 'opencode', 'dir': '/tmp', 'agent_session_id': 'ses_a', 'parent': {'id': a}}
    run = cli._Run(paths, record)
    run.state_path = tmp_path / 'continue-state.json'
    run.continue_state = {"written": []}
    real = cli._save
    claim_kept = False
    def check_restore_after_save(*args, **kwargs):
        nonlocal claim_kept
        result = real(*args, **kwargs)
        store.restore_done(paths, timeout=0)
        claim_kept = (paths.outbox / f'.done-{x}').is_dir()
        return result
    monkeypatch.setattr(cli, '_save', check_restore_after_save)
    cli._save_continue(paths, run, agent, exported, target_id=a, hdr=hdr, is_new=True)
    assert claim_kept, 'restore_done(timeout=0) moved foreground claim before release'


def test_5_lock_failure_is_recovered_by_restore_done(env, monkeypatch):
    paths = store.Paths.from_env()
    x = _stage(paths)
    folder = paths.outbox / x
    done = paths.outbox / f'.done-{x}'
    folder.rename(done)
    def fail(*args, **kwargs):
        raise store.StoreError('injected lock failure')
    with monkeypatch.context() as m:
        m.setattr(store, 'session_write_lock', fail)
        store._put_back_locked(paths, x, done, folder)
    assert done.is_dir()
    store.restore_done(paths)
    assert folder.is_dir() and not done.exists()


def test_6_invalid_utf8_is_retained_without_exception(env):
    paths = store.Paths.from_env()
    x = _stage(paths)
    (paths.outbox / x / 'session.md').write_bytes(b'\xff')
    assert store._rescue_deleted(paths, paths.outbox / x, x, lambda _: None) is None
    assert (paths.outbox / x / 'session.md').read_bytes() == b'\xff'


def test_7_restore_done_blocked_during_uploader_read(env, monkeypatch):
    paths = store.Paths.from_env()
    x = _stage(paths)
    folder = paths.outbox / x
    done = paths.outbox / f'.done-{x}'
    real_read = Path.read_text
    checked = False
    def check_restore_during_read(path, *args, **kwargs):
        nonlocal checked
        if path == done / 'session.md' and not checked:
            checked = True
            store.restore_done(paths, timeout=0)
            assert done.is_dir(), 'restore_done(timeout=0) moved .done-X during read'
            assert not folder.exists(), 'outbox/X appeared during read'
        return real_read(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'read_text', check_restore_during_read)
    new_ulid = store._rescue_deleted(paths, folder, x, lambda _: None)
    assert checked
    assert new_ulid is not None and new_ulid != x


@pytest.mark.parametrize('exc_cls', [RuntimeError, KeyboardInterrupt])
def test_c3_uploader_releases_lock_on_return_and_exception(env, monkeypatch, exc_cls):
    paths = store.Paths.from_env()
    x = _stage(paths)
    # Normal return
    assert store._rescue_deleted(paths, paths.outbox / x, x, lambda _: None) is not None
    with store.session_write_lock(paths, x, timeout=0):
        pass
    # Exception in remember
    x2 = _stage(paths)
    def boom(*args, **kwargs):
        raise exc_cls('remember boom')
    monkeypatch.setattr(store, 'remember', boom)
    with pytest.raises(exc_cls, match='remember boom'):
        store._rescue_deleted(paths, paths.outbox / x2, x2, lambda _: None)
    with store.session_write_lock(paths, x2, timeout=0):
        pass


@pytest.mark.parametrize('exc_cls', [RuntimeError, KeyboardInterrupt])
def test_c3_foreground_releases_lock_on_return_and_exception(tmp_path, monkeypatch, capsys, exc_cls):
    cs.env.__wrapped__(tmp_path, monkeypatch)
    a, x, agent, drive, hdr, body, raw, exported = cs._deleted_mid_run(capsys, 'later')
    paths = store.Paths.from_env()
    record = {'agora_id': a, 'agent': 'opencode', 'dir': '/tmp', 'agent_session_id': 'ses_a', 'parent': {'id': a}}
    run = cli._Run(paths, record)
    run.state_path = tmp_path / 'continue-state.json'
    run.continue_state = {"written": []}
    cli._save_continue(paths, run, agent, exported, target_id=a, hdr=hdr, is_new=True)
    with store.session_write_lock(paths, x, timeout=0):
        pass
    # Exception in _save
    a2, x2, agent2, drive2, hdr2, body2, raw2, exported2 = cs._deleted_mid_run(capsys, 'later2')
    run2 = cli._Run(paths, {'agora_id': a2, 'agent': 'opencode', 'dir': '/tmp', 'agent_session_id': 'ses_a2', 'parent': {'id': a2}})
    run2.state_path = tmp_path / 'continue-state-2.json'
    run2.continue_state = {"written": []}
    def boom(*args, **kwargs):
        raise exc_cls('save boom')
    monkeypatch.setattr(cli, '_save', boom)
    with pytest.raises(exc_cls, match='save boom'):
        cli._save_continue(paths, run2, agent2, exported2, target_id=a2, hdr=hdr2, is_new=True)
    with store.session_write_lock(paths, x2, timeout=0):
        pass


@pytest.mark.parametrize('case', ['empty', 'busy', 'locked'])
def test_c3_claim_rescue_entry_non_claimed_releases_lock(env, monkeypatch, case):
    paths = store.Paths.from_env()
    x = h.new_ulid()
    folder = paths.outbox / x
    done = paths.outbox / f'.done-{x}'
    if case == 'busy':
        done.mkdir(parents=True)
    elif case == 'locked':
        x = _stage(paths)
        folder = paths.outbox / x
        done = paths.outbox / f'.done-{x}'
        real_lock = store.session_write_lock
        def fail_lock(*args, **kwargs):
            raise store.EditLockTimeout(x)
        monkeypatch.setattr(store, 'session_write_lock', fail_lock)
        with contextlib.ExitStack() as holding:
            assert cli._claim_rescue_entry(paths, x, holding) == 'locked'
        monkeypatch.setattr(store, 'session_write_lock', real_lock)
        with store.session_write_lock(paths, x, timeout=0):
            pass
        return
    with contextlib.ExitStack() as holding:
        assert cli._claim_rescue_entry(paths, x, holding) == case
    with store.session_write_lock(paths, x, timeout=0):
        pass


def test_c5_busy_when_other_holds_lock_and_done_exists(env, monkeypatch):
    paths = store.Paths.from_env()
    x = h.new_ulid()
    done = paths.outbox / f'.done-{x}'
    done.mkdir(parents=True)
    with store.session_write_lock(paths, x, timeout=0):
        def must_not_lock(*args, **kwargs):
            raise AssertionError('should not acquire session_write_lock when folder and tmp are absent')
        monkeypatch.setattr(store, 'session_write_lock', must_not_lock)
        with contextlib.ExitStack() as holding:
            assert cli._claim_rescue_entry(paths, x, holding) == 'busy'


def test_10_index_rebuild_is_not_under_x_lock(env, monkeypatch):
    paths = store.Paths.from_env()
    x = _stage(paths)
    (paths.cache / 'index.sqlite').unlink(missing_ok=True)
    real_rebuild = store.Index.rebuild_from_mirror
    called = False
    def checked_rebuild(self, *args, **kwargs):
        nonlocal called
        called = True
        with store.session_write_lock(paths, x, timeout=0):
            pass
        return real_rebuild(self, *args, **kwargs)
    monkeypatch.setattr(store.Index, 'rebuild_from_mirror', checked_rebuild)
    new_ulid = store._rescue_deleted(paths, paths.outbox / x, x, lambda _: None)
    assert called, 'Index.rebuild_from_mirror was not called'
    assert new_ulid is not None and new_ulid != x


@pytest.mark.parametrize('exc_cls', [OSError, sqlite3.OperationalError])
def test_10_index_open_failure_leaves_entry(env, monkeypatch, exc_cls):
    paths = store.Paths.from_env()
    x = _stage(paths)
    doc = paths.outbox / x / 'session.md'
    before = doc.read_bytes()
    entries_before = sorted(p.name for p in paths.outbox.iterdir())
    def broken_index(*args, **kwargs):
        raise exc_cls('index unavailable')
    monkeypatch.setattr(store, 'Index', broken_index)
    said = []
    assert store._rescue_deleted(paths, paths.outbox / x, x, said.append) is None
    assert doc.read_bytes() == before
    assert not (paths.outbox / f'.done-{x}').exists()
    assert sorted(p.name for p in paths.outbox.iterdir()) == entries_before
    assert said
