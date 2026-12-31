import _guard

from types import SimpleNamespace

import pytest

from agora import cache, store
from test_push_same_md5_810 import world, _machine, _new_mirrored, _mark, _sent  # noqa: F401


def test_c1_locked_empty_same_version_skips_before_acquire(world, tmp_path, monkeypatch):
    paths = _machine(tmp_path, 'machine', monkeypatch)
    ulid = _new_mirrored(paths, 'same')
    monkeypatch.setenv('FAKE_RCLONE_LOG', str(tmp_path / 'calls.log'))
    mark = _mark(tmp_path)
    held = store.hold_upload_lock(paths)
    assert held is not None
    try:
        monkeypatch.setattr(store, 'acquire_upload_lock_nb', lambda paths: pytest.fail('attempted upload lock'))
        assert cache.push(paths, [ulid], {}) == (1, 0)
        assert _sent(tmp_path, mark, ulid) == []
    finally:
        held.close()


ID = '01ARZ3NDEKTSV4RRFFQ69G5FAV'


def test_c2_rechecks_each_round(monkeypatch):
    paths = store.Paths.from_env()
    checks = iter([False, True])
    calls = []
    monkeypatch.setattr(store, 'acquire_upload_lock_nb', lambda paths: calls.append('lock'))
    def pause(_):
        assert len(calls) <= 1, 'skip was not rechecked'
    monkeypatch.setattr(cache, 'time', SimpleNamespace(monotonic=cache.time.monotonic, sleep=pause))
    result = cache.wait_upload_lock(paths, store.Drive(paths), can_skip=lambda: next(checks))
    assert result is None
    assert calls == ['lock']


@pytest.mark.parametrize('prefix', ['', '.done-', '.old-', '.tmp-'])
def test_c3_pending_shapes_are_read_only(prefix):
    paths = store.Paths.from_env()
    entry = paths.outbox / (prefix + ID)
    entry.mkdir(parents=True)
    assert store.session_has_pending(paths, ID)
    assert entry.is_dir()
    assert not (paths.state / 'edit-locks').exists()


def test_c3_errors_and_bad(monkeypatch):
    paths = store.Paths.from_env()
    (paths.outbox / '.bad' / ID).mkdir(parents=True)
    assert not store.session_has_pending(paths, ID)
    def fail(*args, **kwargs):
        raise PermissionError('inaccessible')
    monkeypatch.setattr(type(paths.outbox), 'lstat', fail)
    assert store.session_has_pending(paths, ID)


def test_c3_dangling_pending_link_is_not_empty():
    paths = store.Paths.from_env()
    paths.outbox.mkdir(parents=True)
    (paths.outbox / ID).symlink_to('missing')
    assert store.session_has_pending(paths, ID)


def test_c4_invalid_input_does_not_enable_skip(monkeypatch):
    paths = store.Paths.from_env()
    seen = []
    monkeypatch.setattr(cache, '_can_skip_listing', lambda paths, selected, staged, not_exist: bool(selected) and not not_exist)
    def wait(paths, drive, deadline=None, *, can_skip=None):
        seen.append(can_skip)
        raise RuntimeError('stopped')
    monkeypatch.setattr(cache, 'wait_upload_lock', wait)
    for ids, options in [([], {}), ([ID, '../../bad'], {}), ([ID], {'not_exist_upload': True})]:
        with pytest.raises(RuntimeError, match='stopped'):
            cache.push(paths, ids, {}, **options)
    assert seen == [None, None, None]


def test_c5_new_pending_after_skip_is_not_published(world, tmp_path, monkeypatch, capsys):
    paths = _machine(tmp_path, 'machine', monkeypatch)
    ulid = _new_mirrored(paths, 'new')
    original = cache.wait_upload_lock
    def skip_then_stage(*args, **kwargs):
        result = original(*args, **kwargs)
        (paths.outbox / ulid).mkdir(parents=True)
        return result
    monkeypatch.setattr(cache, 'wait_upload_lock', skip_then_stage)
    monkeypatch.setattr(cache, '_push_mirrored', lambda *a, **kw: pytest.fail('sent old mirror'))
    assert cache.push(paths, [ulid], {}) == (0, 1)
    assert '還沒上傳成功，仍在 outbox' in capsys.readouterr().err


def test_c6_remote_lookup_still_runs(world, tmp_path, monkeypatch):
    paths = _machine(tmp_path, 'machine', monkeypatch)
    ulid = _new_mirrored(paths, 'look')
    seen = []
    monkeypatch.setattr(store, '_directed_look', lambda *a: seen.append(a) or store._Look(False, {}))
    monkeypatch.setattr(cache, '_push_mirrored', lambda *a, **kw: pytest.fail('sent absent item'))
    assert cache.push(paths, [ulid], {}) == (0, 0)
    assert len(seen) == 1


def test_c7_parked_outbox_blocks_but_bad_does_not():
    from agora import outbox_parked
    paths = store.Paths.from_env()
    entry = paths.outbox / ID
    entry.mkdir(parents=True)
    (entry / 'session.md').write_text('session')
    store.mark_update(entry, base_md5='a' * 32)
    md5 = store._outbox_session_md5(entry)
    outbox_parked.write(paths.state, {ID: {'md5': md5, 'base': 'a' * 32, 'remote': 'b' * 32, 'at': 1}})
    assert store.parked_ulids(paths) == {ID}
    assert store.session_has_pending(paths, ID)
    (paths.outbox / '.bad').mkdir()
    entry.rename(paths.outbox / '.bad' / ID)
    assert not store.session_has_pending(paths, ID)


def test_c8_expired_deadline_precedes_skip(monkeypatch):
    from agora import deadline
    paths = store.Paths.from_env()
    d = deadline.Deadline(1, clock=lambda: 1)
    monkeypatch.setattr(d, 'remaining', lambda: 0)
    monkeypatch.setattr(store, 'upload_holder_snapshot', lambda paths: 'holder')
    monkeypatch.setattr(store, 'acquire_upload_lock_nb', lambda paths: pytest.fail('acquired'))
    with pytest.raises(store.DeadlineExceeded) as caught:
        cache.wait_upload_lock(paths, store.Drive(paths, deadline=d), d,
                               can_skip=lambda: pytest.fail('checked after expiry'))
    assert caught.value.op == '等鎖'
    assert caught.value.holder == 'holder'


def test_c2_multiple_ids_and_locked_probe(monkeypatch):
    paths = store.Paths.from_env()
    other = '01ARZ3NDEKTSV4RRFFQ69G5FAW'
    (paths.outbox / other).mkdir(parents=True)
    assert not store.session_has_pending(paths, ID)
    assert store.session_has_pending(paths, other)
    with store.session_write_lock(paths, ID, timeout=0):
        assert store.session_has_pending(paths, ID)


def test_c3_probe_order_and_session_lock(monkeypatch):
    from pathlib import Path
    paths = store.Paths.from_env()
    (paths.outbox / '.bad' / ID).mkdir(parents=True)
    observed = []
    real_lstat = Path.lstat
    def lstat(path, *args, **kwargs):
        if path.parent == paths.outbox:
            observed.append(path.name)
            if len(observed) > 4:
                with pytest.raises(store.EditLockTimeout):
                    with store.session_write_lock(paths, ID, timeout=0):
                        pass
        return real_lstat(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'lstat', lstat)
    assert not store.session_has_pending(paths, ID)
    assert observed == [f'.old-{ID}', f'.tmp-{ID}', f'.done-{ID}', ID] * 2


def test_c3_done_arrives_before_lock_is_rechecked(monkeypatch):
    from contextlib import contextmanager

    paths = store.Paths.from_env()
    real_lock = store.session_write_lock
    calls = []
    @contextmanager
    def lock_after_arrival(paths, ulid, *, timeout):
        calls.append(ulid)
        (paths.outbox / f'.done-{ulid}').mkdir(parents=True)
        with real_lock(paths, ulid, timeout=timeout):
            yield
    monkeypatch.setattr(store, 'session_write_lock', lock_after_arrival)
    assert store.session_has_pending(paths, ID)
    assert calls == [ID]


def test_c4_missing_mirror_trash_and_limit(monkeypatch):
    paths = store.Paths.from_env()
    seen = []
    def wait(paths, drive, deadline=None, *, can_skip=None):
        seen.append(can_skip)
        raise RuntimeError('stopped')
    monkeypatch.setattr(cache, 'wait_upload_lock', wait)
    with pytest.raises(RuntimeError, match='stopped'):
        cache.push(paths, [ID], {})
    folder = paths.mirror / ID
    folder.mkdir(parents=True)
    (folder / 'session.md').touch()
    monkeypatch.setattr(store, 'queued_for_trash', lambda paths: {ID})
    with pytest.raises(RuntimeError, match='stopped'):
        cache.push(paths, [ID], {})
    monkeypatch.setattr(store, 'queued_for_trash', lambda paths: set())
    monkeypatch.setattr(store, 'DIRECTED_BATCH_MAX', 0)
    with pytest.raises(RuntimeError, match='stopped'):
        cache.push(paths, [ID], {})
    assert seen == [None, None, None]


def test_c3_old_and_tmp_are_not_restored():
    paths = store.Paths.from_env()
    old = paths.outbox / ('.old-' + ID)
    tmp = paths.outbox / ('.tmp-' + ID)
    old.mkdir(parents=True)
    tmp.mkdir()
    assert store.session_has_pending(paths, ID)
    assert old.is_dir() and tmp.is_dir() and not (paths.outbox / ID).exists()


@pytest.mark.parametrize('failure', ['offline', 'lease'])
def test_c6_remote_failure_and_lease_refusal_are_not_success(world, tmp_path, monkeypatch, capsys, failure):
    paths = _machine(tmp_path, 'machine', monkeypatch)
    ulid = _new_mirrored(paths, failure)
    monkeypatch.setattr(store, 'acquire_upload_lock_nb', lambda paths: pytest.fail('attempted upload lock'))
    if failure == 'offline':
        monkeypatch.setattr(store, '_directed_look', lambda *a: store._Look(None, {}, store.StoreError('offline')))
    else:
        monkeypatch.setattr(store, '_directed_look', lambda *a: store._Look(True, {'session.md': 'other'}))
        def refuse(*args, **kwargs):
            raise store.StoreError('lease refused')
        monkeypatch.setattr(cache, '_push_mirrored', refuse)
    assert cache.push(paths, [ulid], {}) == (0, 1)
    assert ('連不上 Drive' if failure == 'offline' else 'lease refused') in capsys.readouterr().err


def test_c2_background_finishes_between_rounds_before_releasing_lock(world, tmp_path, monkeypatch):
    import shutil
    paths = _machine(tmp_path, 'machine', monkeypatch)
    ulid = _new_mirrored(paths, 'background')
    shutil.copytree(paths.mirror / ulid, paths.outbox / ulid)
    held = store.hold_upload_lock(paths)
    assert held is not None
    attempts = []
    acquire = store.acquire_upload_lock_nb
    def try_lock(paths):
        attempts.append(1)
        return acquire(paths)
    def background_finishes(_):
        assert attempts == [1]
        shutil.rmtree(paths.outbox / ulid)
    monkeypatch.setattr(store, 'acquire_upload_lock_nb', try_lock)
    monkeypatch.setattr(cache, 'time', SimpleNamespace(monotonic=cache.time.monotonic, sleep=background_finishes))
    try:
        assert cache.push(paths, [ulid], {}) == (1, 0)
        assert attempts == [1] and not held.closed
    finally:
        held.close()


def test_c3_old_renamed_to_outbox_during_probe(monkeypatch):
    from pathlib import Path
    paths = store.Paths.from_env()
    old = paths.outbox / ('.old-' + ID)
    old.mkdir(parents=True)
    real_lstat = Path.lstat
    def move_before_read(path):
        if path == old:
            old.rename(paths.outbox / ID)
        return real_lstat(path)
    monkeypatch.setattr(Path, 'lstat', move_before_read)
    assert store.session_has_pending(paths, ID)
    assert (paths.outbox / ID).is_dir()


def test_c1_c8_cli_pending_lock_deadline_marker(world, tmp_path, monkeypatch, capsys):
    import shutil
    from agora import cli, deadline

    paths = _machine(tmp_path, 'machine', monkeypatch)
    ulid = _new_mirrored(paths, 'pending')
    shutil.copytree(paths.mirror / ulid, paths.outbox / ulid)
    ticks = [0.0]
    d = deadline.Deadline(1, clock=lambda: ticks[0])
    monkeypatch.setattr(deadline, 'from_env', lambda *args, **kwargs: d)
    monkeypatch.setattr(cli, 'recover_pending', lambda *args, **kwargs: None)
    attempts = []
    acquire = store.acquire_upload_lock_nb
    def acquire_counted(paths):
        attempts.append(1)
        return acquire(paths)
    def advance(seconds):
        assert len(attempts) <= 6
        ticks[0] += seconds
    monkeypatch.setattr(store, 'acquire_upload_lock_nb', acquire_counted)
    monkeypatch.setattr(cache, 'time', SimpleNamespace(monotonic=cache.time.monotonic, sleep=advance))
    held = store.hold_upload_lock(paths)
    assert held is not None
    try:
        capsys.readouterr()
        assert cli.main(['push', 'session', ulid]) == 11
        err = capsys.readouterr().err
        assert err.count('agora-deadline push ') == 1
        assert f'agora-deadline push agora:{ulid} budget_seconds=1 elapsed_seconds=1' in err.splitlines()
        assert '階段 等鎖' in err
        assert (paths.outbox / ulid).is_dir()
        assert attempts and not held.closed
    finally:
        held.close()


@pytest.mark.parametrize('refuse', [False, True], ids=['allowed', 'refused'])
def test_c6_locked_empty_different_remote_guard_copy_and_confirm(world, tmp_path, monkeypatch, capsys, refuse):
    from test_push_same_md5_810 import _calls, _count_list_one

    paths = _machine(tmp_path, 'machine', monkeypatch)
    ulid = _new_mirrored(paths, 'different')
    local = paths.mirror / ulid / 'session.md'
    cloud = world / 'agora' / 'sessions' / ulid / 'session.md'
    local.write_text(local.read_text() + '\nlocal edit\n')
    if refuse:
        cloud.write_text(cloud.read_text() + '\nremote edit\n')
    before = cloud.read_bytes()
    mark = _mark(tmp_path)
    held = store.hold_upload_lock(paths)
    assert held is not None
    monkeypatch.setattr(store, 'acquire_upload_lock_nb', lambda paths: pytest.fail('attempted upload lock'))
    try:
        result = cache.push(paths, [ulid], {})
        err = capsys.readouterr().err
        if refuse:
            assert result == (0, 1)
            assert cloud.read_bytes() == before
            assert _sent(tmp_path, mark, ulid) == []
            assert '不覆寫' in err
        else:
            assert result == (1, 0)
            assert cloud.read_bytes() == local.read_bytes()
            assert _sent(tmp_path, mark, ulid) == ['session.md']
            calls = _calls(tmp_path)[mark[0]:]
            assert _count_list_one(calls, ulid) >= 2
            looks = [i for i, call in enumerate(calls)
                     if 'lsjson' in call and f'gdrive:sessions/{ulid}' in call]
            assert any('copy' in call or 'copyto' in call for call in calls[looks[0] + 1:looks[-1]])
        assert not held.closed
    finally:
        held.close()


def test_c4_skip_then_trash_and_done_stays_directed(world, tmp_path, monkeypatch, capsys):
    import shutil

    paths = _machine(tmp_path, 'machine', monkeypatch)
    trash = _new_mirrored(paths, 'trash')
    pending = _new_mirrored(paths, 'pending')
    original = cache.wait_upload_lock
    def skip_then_change(*args, **kwargs):
        result = original(*args, **kwargs)
        assert result is None
        paths.trash_queue.mkdir(parents=True, exist_ok=True)
        (paths.trash_queue / trash).write_text('1')
        shutil.copytree(paths.mirror / pending, paths.outbox / ('.done-' + pending))
        return result
    monkeypatch.setattr(cache, 'wait_upload_lock', skip_then_change)
    monkeypatch.setattr(store, '_listing_with_md5', lambda *args, **kwargs: pytest.fail('whole listing'))
    monkeypatch.setattr(cache, '_push_mirrored', lambda *args, **kwargs: pytest.fail('sent mirror'))
    held = store.hold_upload_lock(paths)
    assert held is not None
    mark = _mark(tmp_path)
    try:
        capsys.readouterr()
        assert cache.push(paths, [trash, pending], {}) == (0, 2)
        err = capsys.readouterr().err
        assert f'{trash} 正在刪除，不能 push' in err
        assert '還沒上傳成功，仍在 outbox' in err
        assert _sent(tmp_path, mark, trash) == []
        assert _sent(tmp_path, mark, pending) == []
        assert (paths.outbox / ('.done-' + pending)).is_dir()
        assert not held.closed
    finally:
        held.close()


def test_c4_skip_then_mirror_disappears_stays_directed(world, tmp_path, monkeypatch, capsys):
    paths = _machine(tmp_path, 'machine', monkeypatch)
    ulid = _new_mirrored(paths, 'removed')
    original = cache.wait_upload_lock
    def skip_then_remove(*args, **kwargs):
        result = original(*args, **kwargs)
        assert result is None
        (paths.mirror / ulid / 'session.md').unlink()
        return result
    monkeypatch.setattr(cache, 'wait_upload_lock', skip_then_remove)
    monkeypatch.setattr(store, '_listing_with_md5', lambda *args, **kwargs: pytest.fail('whole listing'))
    held = store.hold_upload_lock(paths)
    assert held is not None
    mark = _mark(tmp_path)
    try:
        capsys.readouterr()
        assert cache.push(paths, [ulid], {}) == (0, 1)
        assert '本機沒有這個 Session，先 pull 或匯入' in capsys.readouterr().err
        assert _sent(tmp_path, mark, ulid) == []
        assert not held.closed
    finally:
        held.close()


def test_c5_cli_new_version_after_skip_prints_upload_failed(world, tmp_path, monkeypatch, capsys):
    import shutil
    from agora import cli

    paths = _machine(tmp_path, 'machine', monkeypatch)
    ulid = _new_mirrored(paths, 'late')
    wait = cache.wait_upload_lock
    def skip_then_stage(*args, **kwargs):
        result = wait(*args, **kwargs)
        assert result is None
        shutil.copytree(paths.mirror / ulid, paths.outbox / ulid)
        staged = paths.outbox / ulid / 'session.md'
        staged.write_text(staged.read_text() + '\nnew version\n')
        assert staged.read_bytes() != (paths.mirror / ulid / 'session.md').read_bytes()
        return result
    monkeypatch.setattr(cache, 'wait_upload_lock', skip_then_stage)
    monkeypatch.setattr(cli, 'recover_pending', lambda *args, **kwargs: None)
    monkeypatch.setattr(cache, '_push_mirrored', lambda *args, **kwargs: pytest.fail('sent old mirror'))
    held = store.hold_upload_lock(paths)
    assert held is not None
    try:
        capsys.readouterr()
        assert cli.main(['push', 'session', ulid]) == 2
        lines = capsys.readouterr().err.splitlines()
        assert [line for line in lines if line.startswith('agora-upload-failed ')] == [
            f'agora-upload-failed agora:{ulid}'
        ]
        assert '還沒上傳成功，仍在 outbox' in '\n'.join(lines)
        assert (paths.outbox / ulid).is_dir()
        assert not held.closed
    finally:
        held.close()
