import _guard

import copy
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from agora import cli, header as h, store


def header(ulid=None):
    return {"type": "Session", "title": "test", "tags": [], "refs": [], "case": None,
            "id": f"agora:{ulid or h.new_ulid()}",
            "agora": {"header": 2, "created_at": "2026-10-02T00:00:00Z",
                      "updated_at": "2026-10-02T00:00:00Z", "relation": "import", "parents": [],
                      "source": {"agent": "opencode", "session_id": "test"}}}


@pytest.fixture
def drive(tmp_path, monkeypatch):
    root = tmp_path / 'remote'
    root.mkdir()
    fake = Path(__file__).resolve().parents[1] / 'fakes' / 'fake_rclone.py'
    wrapper = tmp_path / 'rclone'
    wrapper.write_text(f'#!/bin/sh\nexec {sys.executable} {fake} "$@"\n')
    wrapper.chmod(0o755)
    monkeypatch.setenv('FAKE_REMOTE', str(root))
    monkeypatch.setenv('AGORA_RCLONE', str(wrapper))
    monkeypatch.setenv('AGORA_UPLOAD', 'inline')
    return root


def test_c1_upload_immediately_after_publish(drive, monkeypatch):
    paths = store.Paths.from_env()
    hdr = header()
    ulid = hdr['id'].split(':')[1]
    rename = Path.rename
    def publish_and_upload(path, target):
        result = rename(path, target)
        if path.name == '.tmp-' + ulid:
            assert store.upload_batch(store.Drive(paths), paths) == []
        return result
    monkeypatch.setattr(Path, 'rename', publish_and_upload)
    sid, sent = cli._save(paths, hdr, 'new body', b'{"new": 1}', upload=False)
    assert sid == hdr['id'] and sent is None
    assert not (paths.outbox / ulid).exists()
    assert 'new body' in (paths.mirror / ulid / 'session.md').read_text()
    mirror = paths.mirror / ulid
    assert (mirror / store.raw_name(h.agora_of(hdr)['raw'])).read_bytes() == b'{"new": 1}'
    assert store.Index(paths).header(ulid)['title'] == 'test'
    assert store.Index(paths).md5(ulid) == store.md5_file(mirror / 'session.md')
    remote = drive / 'agora' / 'sessions' / ulid
    assert 'new body' in (remote / 'session.md').read_text()
    assert b''.join((remote / segment['file']).read_bytes()
                    for segment in h.agora_of(hdr)['raw']['segments']) == b'{"new": 1}'


@pytest.mark.parametrize('failure', ['index', 'first', 'second'])
@pytest.mark.parametrize('old_outbox', [False, True])
def test_c2_failure_rolls_back_all_state(monkeypatch, failure, old_outbox):
    paths = store.Paths.from_env()
    hdr = header()
    ulid = hdr['id'].split(':')[1]
    store.stage(paths, copy.deepcopy(hdr), 'old', b'{"old": 1}')
    if not old_outbox:
        import shutil
        shutil.rmtree(paths.outbox / ulid)
    mirror = paths.mirror / ulid
    (mirror / 'raw-extra').write_bytes(b'old extra')
    marker = paths.cache / store.PENDING_INDEX / ulid
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    before = store._tree_state(mirror)
    index = store.Index(paths)
    index.add_missing([ulid])
    before_index = store._index_state(index, ulid)
    old = store._tree_state(paths.outbox / ulid)
    if failure == 'index':
        def fail(*args, **kwargs):
            raise sqlite3.OperationalError('injected')
        monkeypatch.setattr(store.Index, 'put', fail)
    else:
        rename = Path.rename
        def fail(path, target):
            if failure == 'first' and path == paths.outbox / ulid:
                raise OSError('first rename')
            if failure == 'second' and path == paths.outbox / ('.tmp-' + ulid):
                raise OSError('second rename')
            return rename(path, target)
        monkeypatch.setattr(Path, 'rename', fail)
    if failure == 'first' and not old_outbox:
        pytest.skip('first rename requires an existing outbox')
    with pytest.raises((OSError, sqlite3.Error)):
        store.stage(paths, copy.deepcopy(hdr), 'new', b'{"new": 1}')
    assert store._tree_state(mirror) == before
    assert store._index_state(index, ulid) == before_index
    assert store._tree_state(paths.outbox / ulid) == old
    assert marker.exists()


@pytest.mark.parametrize('point', ['remember-marked', 'remember-written', 'between-swap-renames'])
@pytest.mark.parametrize('old_outbox', [False, True])
def test_c3_crash_warns_and_keeps_evidence(monkeypatch, point, old_outbox):
    paths = store.Paths.from_env()
    hdr = header()
    ulid = hdr['id'].split(':')[1]
    if old_outbox:
        store.stage(paths, copy.deepcopy(hdr), 'old', None)
    if point == 'between-swap-renames' and not old_outbox:
        pytest.skip('F1 requires an old entry')
    import json
    code = ('import json,sys,os,signal; from agora import store; '
            'store._fault=lambda point: os.kill(os.getpid(), signal.SIGKILL) if point == sys.argv[2] else None; '
            'store.stage(store.Paths.from_env(),json.loads(sys.argv[1]),"new",None)')
    env = dict(os.environ, AGORA_TEST_FAULT=point)
    result = subprocess.run([sys.executable, '-c', code, json.dumps(hdr), point], env=env, timeout=20)
    assert result.returncode == -9
    tmp = paths.outbox / ('.tmp-' + ulid)
    assert (tmp / store._REMEMBER_MARKER).exists()
    indexed = store.Index(paths).md5(ulid)
    if point == 'remember-marked':
        assert (indexed is not None) == old_outbox
        assert indexed != store.md5_file(tmp / 'session.md')
    else:
        assert indexed == store.md5_file(tmp / 'session.md')
    if point == 'between-swap-renames':
        assert ulid in store._swap_remnants(paths)
    notices = []
    monkeypatch.setattr(store, 'sync_due', lambda paths: False)
    store.sync(paths, throttle=True, warn=notices.append)
    assert any(ulid in line and '未確認' in line for line in notices)
    with pytest.raises(store.StoreError, match='未確認'):
        store.stage(paths, copy.deepcopy(hdr), 'later', None)
    assert tmp.exists()


def test_c2_failed_restore_keeps_backup_and_tmp(monkeypatch):
    paths = store.Paths.from_env()
    hdr = header()
    ulid = hdr['id'].split(':')[1]
    store.stage(paths, copy.deepcopy(hdr), 'old', b'{"old": 1}')
    rename = Path.rename
    def fail(path, target):
        if path == paths.outbox / ('.tmp-' + ulid):
            raise OSError('swap failed')
        if path == paths.mirror / ulid:
            raise OSError('restore failed')
        return rename(path, target)
    monkeypatch.setattr(Path, 'rename', fail)
    with pytest.raises(store.StoreError, match='本機還原失敗'):
        store.stage(paths, copy.deepcopy(hdr), 'new', b'{"new": 1}')
    assert (paths.outbox / ('.tmp-' + ulid) / store._REMEMBER_MARKER).exists()
    assert list(paths.mirror.glob('.remember-' + ulid + '-*'))


def test_c2_concurrent_mirror_update_is_not_overwritten(monkeypatch):
    paths = store.Paths.from_env()
    hdr = header()
    ulid = hdr['id'].split(':')[1]
    store.stage(paths, copy.deepcopy(hdr), 'old', None)
    rename = Path.rename
    def fail(path, target):
        if path == paths.outbox / ('.tmp-' + ulid):
            (paths.mirror / ulid / 'session.md').write_text('other writer')
            raise OSError('swap failed')
        return rename(path, target)
    monkeypatch.setattr(Path, 'rename', fail)
    with pytest.raises(store.StoreError, match='本機還原失敗'):
        store.stage(paths, copy.deepcopy(hdr), 'new', None)
    assert (paths.mirror / ulid / 'session.md').read_text() == 'other writer'
    assert list(paths.mirror.glob('.remember-' + ulid + '-*'))


def test_c3_marker_fsynced_before_remember_and_removed_after_publish(monkeypatch):
    paths = store.Paths.from_env()
    hdr = header()
    events = []
    write = store._write_file
    sync_dir = store._fsync_dir
    remember = store.remember
    def record_write(path, data):
        result = write(path, data)
        events.append(('write', path.name))
        return result
    def record_sync(path):
        events.append(('fsync', path.name))
        return sync_dir(path)
    def record_remember(*args, **kwargs):
        events.append(('remember', ''))
        return remember(*args, **kwargs)
    monkeypatch.setattr(store, '_write_file', record_write)
    monkeypatch.setattr(store, '_fsync_dir', record_sync)
    monkeypatch.setattr(store, 'remember', record_remember)
    folder = store.stage(paths, hdr, 'body', None)
    marked = events.index(('write', store._REMEMBER_MARKER))
    remembered = events.index(('remember', ''))
    assert marked < remembered
    assert ('fsync', '.tmp-' + folder.name) in events[marked + 1:remembered]
    assert not (folder / store._REMEMBER_MARKER).exists()


def test_c1_old_order_reproduces_missing_file(drive, monkeypatch):
    paths = store.Paths.from_env()
    hdr = header()
    actual = store.remember
    monkeypatch.setattr(store, 'remember', lambda *args, **kwargs: None)
    folder = store.stage(paths, hdr, 'new body', None)
    assert store.upload_batch(store.Drive(paths), paths) == []
    with pytest.raises(FileNotFoundError):
        actual(paths, folder)


def test_c3_live_stage_is_not_reported_as_crashed(monkeypatch):
    import threading
    paths = store.Paths.from_env()
    hdr = header()
    reached = threading.Event()
    release = threading.Event()
    errors = []
    actual = store.remember
    def wait_in_remember(*args, **kwargs):
        reached.set()
        assert release.wait(10)
        return actual(*args, **kwargs)
    def write():
        try:
            store.stage(paths, hdr, 'body', None)
        except BaseException as exc:
            errors.append(exc)
    monkeypatch.setattr(store, 'remember', wait_in_remember)
    thread = threading.Thread(target=write)
    thread.start()
    try:
        assert reached.wait(10)
        notices = []
        store._warn_unconfirmed(paths, notices.append)
        assert notices == []
    finally:
        release.set()
        thread.join(timeout=10)
    assert not thread.is_alive()
    assert not errors


def test_c2_concurrent_index_update_is_not_overwritten(monkeypatch):
    paths = store.Paths.from_env()
    hdr = header()
    ulid = hdr['id'].split(':')[1]
    store.stage(paths, copy.deepcopy(hdr), 'old', None)
    rename = Path.rename
    def fail(path, target):
        if path == paths.outbox / ('.tmp-' + ulid):
            store.Index(paths).add_missing([ulid])
            raise OSError('swap failed')
        return rename(path, target)
    monkeypatch.setattr(Path, 'rename', fail)
    with pytest.raises(store.StoreError, match='索引已被其他寫入改動'):
        store.stage(paths, copy.deepcopy(hdr), 'new', None)
    assert not store.Index(paths).cloud_has(ulid)
    assert list(paths.mirror.glob('.remember-' + ulid + '-*'))


@pytest.mark.parametrize('failure', ['index', 'publish'])
def test_c2_new_session_failure_removes_new_mirror_and_index(monkeypatch, failure):
    paths = store.Paths.from_env()
    hdr = header()
    ulid = hdr['id'].split(':')[1]
    if failure == 'index':
        def fail(*args, **kwargs):
            raise sqlite3.OperationalError('injected')
        monkeypatch.setattr(store.Index, 'put', fail)
    else:
        rename = Path.rename
        def fail(path, target):
            if path == paths.outbox / ('.tmp-' + ulid):
                raise OSError('publish failed')
            return rename(path, target)
        monkeypatch.setattr(Path, 'rename', fail)
    with pytest.raises((OSError, sqlite3.Error)):
        store.stage(paths, hdr, 'new', b'{}')
    assert not (paths.outbox / ulid).exists()
    assert not (paths.mirror / ulid).exists()
    assert store.Index(paths).header(ulid) is None


def test_c3_offline_sync_warns_before_return():
    paths = store.Paths.from_env()
    hdr = header()
    ulid = hdr['id'].split(':')[1]
    tmp = paths.outbox / ('.tmp-' + ulid)
    tmp.mkdir(parents=True)
    (tmp / store._REMEMBER_MARKER).write_text('unconfirmed')
    class Offline:
        deadline = None
        def list_sessions(self):
            raise store.StoreError('offline')
    notices = []
    store.sync(paths, drive=Offline(), kick=False, warn=notices.append)
    assert any(ulid in line and '未確認' in line for line in notices)
    assert tmp.exists()


def test_c3_published_marker_does_not_discard_entry(drive):
    import json
    paths = store.Paths.from_env()
    hdr = header()
    ulid = hdr['id'].split(':')[1]
    code = ('import json,sys,os,signal; from agora import store; '
            'store._fault=lambda point: os.kill(os.getpid(),signal.SIGKILL) if point == "remember-published" else None; '
            'store.stage(store.Paths.from_env(),json.loads(sys.argv[1]),"new",None)')
    result = subprocess.run([sys.executable, '-c', code, json.dumps(hdr)], timeout=20)
    assert result.returncode == -9
    folder = paths.outbox / ulid
    assert (folder / store._REMEMBER_MARKER).is_file()
    assert store.upload_batch(store.Drive(paths), paths) == []
    assert 'new' in (drive / 'agora' / 'sessions' / ulid / 'session.md').read_text()


def test_c1_edit_survives_immediate_confirmation(drive, monkeypatch, capsys):
    paths = store.Paths.from_env()
    hdr = header()
    ulid = hdr['id'].split(':')[1]
    store.stage(paths, copy.deepcopy(hdr), 'old body', b'{"raw": 1}')
    assert store.upload_batch(store.Drive(paths), paths) == []
    rename = Path.rename
    uploaded = []
    def publish_and_upload(path, target):
        result = rename(path, target)
        if path.name == '.tmp-' + ulid:
            assert store.upload_batch(store.Drive(paths), paths) == []
            uploaded.append(True)
        return result
    monkeypatch.setattr(Path, 'rename', publish_and_upload)
    assert cli.main(['edit', 'session', hdr['id'], '--add-tag', 'edited']) == 0
    assert uploaded
    assert not (paths.outbox / ulid).exists()
    mirror_hdr = h.split_document((paths.mirror / ulid / 'session.md').read_text())[0]
    drive_hdr = h.split_document((drive / 'agora' / 'sessions' / ulid / 'session.md').read_text())[0]
    assert mirror_hdr['tags'] == ['edited']
    assert drive_hdr['tags'] == ['edited']
    assert store.Index(paths).header(ulid)['tags'] == ['edited']


def test_c2_concurrent_outbox_version_keeps_all_evidence(monkeypatch):
    paths = store.Paths.from_env()
    hdr = header()
    ulid = hdr['id'].split(':')[1]
    store.stage(paths, copy.deepcopy(hdr), 'old', None)
    rename = Path.rename
    def replace_during_swap(path, target):
        if path == paths.outbox / ('.tmp-' + ulid):
            target.mkdir()
            (target / 'session.md').write_text('other writer')
            raise FileExistsError('concurrent writer')
        return rename(path, target)
    monkeypatch.setattr(Path, 'rename', replace_during_swap)
    with pytest.raises(store.StoreError, match='outbox 已被並行改寫'):
        store.stage(paths, copy.deepcopy(hdr), 'new', None)
    assert (paths.outbox / ulid / 'session.md').read_text() == 'other writer'
    assert (paths.outbox / ('.old-' + ulid) / 'session.md').is_file()
    assert (paths.outbox / ('.tmp-' + ulid) / store._REMEMBER_MARKER).is_file()
    assert list(paths.mirror.glob('.remember-' + ulid + '-*'))


def test_c2_missing_outbox_backup_reports_failed_restore(monkeypatch):
    import shutil
    paths = store.Paths.from_env()
    hdr = header()
    ulid = hdr['id'].split(':')[1]
    store.stage(paths, copy.deepcopy(hdr), 'old', None)
    rename = Path.rename
    def lose_old_then_fail(path, target):
        if path == paths.outbox / ('.tmp-' + ulid):
            shutil.rmtree(paths.outbox / ('.old-' + ulid))
            raise OSError('swap failed')
        return rename(path, target)
    monkeypatch.setattr(Path, 'rename', lose_old_then_fail)
    with pytest.raises(store.StoreError, match='舊版已消失，無法還原'):
        store.stage(paths, copy.deepcopy(hdr), 'new', None)
    assert (paths.outbox / ('.tmp-' + ulid) / store._REMEMBER_MARKER).exists()
    assert list(paths.mirror.glob('.remember-' + ulid + '-*'))


def test_c2_mirror_copy_failure_restores_without_changing_index(monkeypatch):
    paths = store.Paths.from_env()
    hdr = header()
    ulid = hdr['id'].split(':')[1]
    store.stage(paths, copy.deepcopy(hdr), 'old', b'{"old": 1}')
    before = store._tree_state(paths.mirror / ulid)
    index = store.Index(paths)
    before_index = store._index_state(index, ulid)
    copy_file = store.copy_atomic
    def fail_raw(src, dst, **kwargs):
        if dst.name.startswith('raw-'):
            raise OSError('mirror raw copy failed')
        return copy_file(src, dst, **kwargs)
    monkeypatch.setattr(store, 'copy_atomic', fail_raw)
    with pytest.raises(OSError, match='mirror raw copy failed'):
        store.stage(paths, copy.deepcopy(hdr), 'new', b'{"new": 1}')
    assert store._tree_state(paths.mirror / ulid) == before
    assert store._index_state(index, ulid) == before_index


@pytest.mark.parametrize('raw', [b'{"x":"\xff"}', b'{"x":"\xc3'])
def test_c2_invalid_raw_fails_before_publication(raw):
    paths = store.Paths.from_env()
    hdr = header()
    ulid = hdr['id'].split(':')[1]
    with pytest.raises(UnicodeDecodeError):
        store.stage(paths, hdr, 'new', raw)
    assert not (paths.outbox / ulid).exists()
    assert not (paths.mirror / ulid).exists()
    assert store.Index(paths).header(ulid) is None
