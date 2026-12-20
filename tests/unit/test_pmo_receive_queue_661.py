import _guard

import os
import sys

import pytest
from pmo.receive_queue import ReceiveQueue

import _sqlite_fault_vfs

_VFS_UNAVAILABLE = _sqlite_fault_vfs.unavailable_reason()
_vfs_capable = pytest.mark.skipif(
    _VFS_UNAVAILABLE is not None, reason='SQLite fault VFS cannot be registered: %s' % _VFS_UNAVAILABLE)


def message(content='body', at='2026-01-01T00:00:00+00:00'):
    return {'id': 'one', 'from': 'sender', 'to': 'pmo', 'content': content, 'at': at}


def test_remote_batch_and_cursor_are_atomic(tmp_path):
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    queue.initialize_cursor(None)
    queue.accept_remote([message()], b'{"target": {"position": "1"}}', 'now')
    with pytest.raises(KeyError):
        queue.accept_remote([{**message(), 'id': 'two'}, {}], b'{"target": {"position": "2"}}', 'later')
    assert queue.cursor() == b'{"target": {"position": "1"}}'
    assert queue.db.execute('SELECT id FROM messages').fetchall() == [('one',)]
    queue.close()
    reopened = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    assert reopened.cursor() == b'{"target": {"position": "1"}}'
    reopened.close()


def test_identity_and_empty_batch_snapshot(tmp_path):
    path = tmp_path / 'queue.db'
    queue = ReceiveQueue(path, 'pmo')
    queue.initialize_cursor(None)
    queue.accept_remote([], b'{"target": {"position": "new", "pages": {"2": {"position": "p"}}}}', 'now')
    assert queue.cursor() == b'{"target": {"position": "new", "pages": {"2": {"position": "p"}}}}'
    queue.close()
    with pytest.raises(ValueError, match='identity'):
        ReceiveQueue(path, 'other')


@pytest.mark.parametrize('first', ['local', 'remote'])
def test_duplicate_conflict_and_marker_survive_reopen(tmp_path, first):
    path = tmp_path / 'queue.db'
    queue = ReceiveQueue(path, 'pmo')
    queue.initialize_cursor(None)
    def accept(source, msg):
        return queue.accept_local(msg, 'now') if source == 'local' else queue.accept_remote([msg], b'{}', 'now')[0]
    second = 'remote' if first == 'local' else 'local'
    assert accept(first, message()) == 'accepted'
    queue.set_stage('one', 'ack', 'unknown', {'channel': 'team'})
    assert accept(second, message(at='2025-12-31T19:00:00-05:00')) == 'duplicate'
    assert accept(second, message('different')) == 'conflict'
    assert queue.pending_markers() == ['one']
    queue.mark_recorded('one')
    queue.close()
    queue = ReceiveQueue(path, 'pmo')
    assert queue.pending_markers() == []
    assert queue.get_stage('one', 'ack') == ('unknown', {'channel': 'team'})
    assert queue.db.execute('SELECT conflict FROM messages').fetchone() == (1,)
    assert queue.db.execute('SELECT source FROM evidence ORDER BY source').fetchall() == [('local',), ('remote',)]
    queue.close()


def test_bad_initial_cursor_does_not_initialize(tmp_path):
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    for invalid in (b'[]', b'bad'):
        with pytest.raises(ValueError):
            queue.initialize_cursor(invalid)
    with pytest.raises(ValueError, match='not initialized'):
        queue.cursor()
    queue.close()


def test_cursor_initialization_backup_and_invalid_entries(tmp_path):
    path = tmp_path / 'queue.db'
    source = tmp_path / 'cursor.json'
    backup = tmp_path / 'cursor.backup'
    queue = ReceiveQueue(path, 'pmo')
    for raw in (b'{"target": {"id": "old"}}', b'{"target": {"position": 42}}',
                b'{"target": {"position": null, "pages": {"0": {"position": null}}}}'):
        source.write_bytes(raw)
        with pytest.raises(ValueError):
            queue.initialize_from_file(source, backup)
        assert not backup.exists()
    raw = b'{"to:pmo:team": {"position": "x", "at": null, "seen": [], "pages": {"2": {"position": "y", "at": null, "seen": []}}}}'
    source.write_bytes(raw)
    queue.initialize_from_file(source, backup)
    assert queue.cursor() == raw == backup.read_bytes()
    assert source.read_bytes() == raw
    queue.close()


@pytest.mark.parametrize('boundary', ['before_commit', 'after_commit'])
def test_process_death_at_batch_transaction_boundary(tmp_path, boundary):
    import os
    import subprocess
    import sys
    from pathlib import Path
    path = tmp_path / 'queue.db'
    q = ReceiveQueue(path, 'pmo')
    q.initialize_cursor(None)
    q.close()
    script = '''
import os, sys
from pathlib import Path
from pmo.receive_queue import ReceiveQueue
q = ReceiveQueue(Path(sys.argv[1]), 'pmo')
msg = {'id':'one', 'from':'sender', 'to':'pmo', 'content':'body', 'at':'2026-01-01T00:00:00+00:00'}
if sys.argv[2] == 'before_commit':
    with q.db:
        q._accept(msg, 'remote', 'now')
        q._save_cursor(b'{}')
        os._exit(17)
q.accept_remote([msg], b'{}', 'now')
os._exit(18)
'''
    done = subprocess.run([sys.executable, '-c', script, str(path), boundary], env=os.environ.copy(), timeout=30)
    assert done.returncode == (17 if boundary == 'before_commit' else 18)
    q = ReceiveQueue(path, 'pmo')
    assert q.cursor() == (None if boundary == 'before_commit' else b'{}')
    assert q.db.execute('SELECT count(*) FROM messages').fetchone()[0] == (0 if boundary == 'before_commit' else 1)
    q.close()


def test_unknown_and_conflict_cannot_be_automatically_advanced(tmp_path):
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    queue.accept_local(message(), 'now')
    queue.set_stage('one', 'ack', 'unknown', {'channel': 'team'})
    with pytest.raises(ValueError, match='resolution'):
        queue.set_stage('one', 'ack', 'pending')
    queue.initialize_cursor(None)
    queue.accept_remote([message('other')], b'{}', 'later')
    with pytest.raises(ValueError, match='conflict'):
        queue.set_stage('one', 'other', 'done')
    queue.close()


def test_remote_write_failure_preserves_snapshot_and_batch(tmp_path):
    import sqlite3
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    queue.initialize_cursor(None)
    queue.db.execute('PRAGMA query_only=ON')
    with pytest.raises(sqlite3.OperationalError):
        queue.accept_remote([message()], b'{}', 'now')
    queue.db.execute('PRAGMA query_only=OFF')
    assert queue.cursor() is None
    assert queue.db.execute('SELECT count(*) FROM messages').fetchone() == (0,)
    queue.close()


def test_bad_remote_output_never_advances_cursor(tmp_path):
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    queue.initialize_cursor(None)
    for raw in (b'', b'[', b'{}', b'[null]', b'[{"id":"one"}]'):
        with pytest.raises((ValueError, KeyError)):
            queue.accept_remote_output(raw, b'{}', 'now')
        assert queue.cursor() is None
        assert queue.db.execute('SELECT count(*) FROM messages').fetchone() == (0,)
    assert queue.accept_remote_output(b'[]', b'{}', 'now') == []
    assert queue.cursor() == b'{}'
    queue.close()


@pytest.mark.parametrize('failed_sync', [1, 2])
def test_cursor_backup_fsync_failure_can_retry_without_initializing(tmp_path, monkeypatch, failed_sync):
    import os
    from pmo import receive_queue
    source, backup = tmp_path / 'cursor.json', tmp_path / 'cursor.backup'
    raw = b'{"target": {"position": "one", "at": null, "seen": []}}'
    source.write_bytes(raw)
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    real_fsync = os.fsync
    calls = []
    def fail_fsync(fd):
        calls.append(fd)
        if len(calls) == failed_sync:
            raise OSError('injected backup fsync failure')
        return real_fsync(fd)
    with monkeypatch.context() as fault:
        fault.setattr(receive_queue.os, 'fsync', fail_fsync)
        with pytest.raises(OSError):
            queue.initialize_from_file(source, backup)
    with pytest.raises(ValueError, match='not initialized'):
        queue.cursor()
    assert source.read_bytes() == raw
    if failed_sync == 1:
        assert not backup.exists()
    else:
        assert backup.read_bytes() == raw
    queue.initialize_from_file(source, backup)
    assert queue.cursor() == raw
    queue.close()


@pytest.mark.parametrize('point', ['write', 'flush'])
def test_cursor_backup_write_failure_cleans_own_partial_file(tmp_path, monkeypatch, point):
    import os
    from pmo import receive_queue
    source, backup = tmp_path / 'cursor.json', tmp_path / 'cursor.backup'
    raw = b'{"target": {"position": "one"}}'
    source.write_bytes(raw)
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    real_fdopen = os.fdopen
    class BrokenWriter:
        def __init__(self, stream):
            self.stream = stream
        def __enter__(self):
            return self
        def __exit__(self, *exc):
            self.stream.close()
        def write(self, data):
            if point == 'write':
                self.stream.write(data[:1])
                raise OSError('injected partial write')
            return self.stream.write(data)
        def flush(self):
            if point == 'flush':
                raise OSError('injected flush failure')
            return self.stream.flush()
        def fileno(self):
            return self.stream.fileno()
    def fail_fdopen(fd, mode, *args, **kwargs):
        stream = real_fdopen(fd, mode, *args, **kwargs)
        return BrokenWriter(stream) if mode == 'wb' else stream
    with monkeypatch.context() as fault:
        fault.setattr(receive_queue.os, 'fdopen', fail_fdopen)
        with pytest.raises(OSError):
            queue.initialize_from_file(source, backup)
    assert not backup.exists() and source.read_bytes() == raw
    with pytest.raises(ValueError, match='not initialized'):
        queue.cursor()
    queue.initialize_from_file(source, backup)
    assert queue.cursor() == backup.read_bytes() == raw
    queue.close()


def test_sqlite_full_during_remote_batch_preserves_old_cursor_and_messages(tmp_path):
    import sqlite3
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    queue.initialize_cursor(b'{"target":{"position":"old"}}')
    queue.accept_remote([message()], b'{"target":{"position":"old"}}', 'now')
    page_count = queue.db.execute('PRAGMA page_count').fetchone()[0]
    queue.db.execute(f'PRAGMA max_page_count={page_count}')
    huge = {**message('x' * 200000), 'id': 'two'}
    with pytest.raises(sqlite3.OperationalError, match='full'):
        queue.accept_remote([huge], b'{"target":{"position":"new"}}', 'later')
    assert queue.cursor() == b'{"target":{"position":"old"}}'
    assert queue.db.execute('SELECT id FROM messages').fetchall() == [('one',)]
    queue.close()
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    assert queue.cursor() == b'{"target":{"position":"old"}}'
    assert queue.db.execute('SELECT id FROM messages').fetchall() == [('one',)]
    queue.close()


@pytest.mark.parametrize('target', ['messages', 'evidence', 'cursor_present', 'cursor'])
def test_remote_transaction_rolls_back_at_each_table_write(tmp_path, target):
    import sqlite3
    db = tmp_path / 'queue.db'
    queue = ReceiveQueue(db, 'pmo')
    old = b'{"target":{"position":"old"}}'
    new = b'{"target":{"position":"new"}}'
    queue.initialize_cursor(old)
    queue.accept_remote([message()], old, 'now')
    if target in ('messages', 'evidence'):
        sql = f"CREATE TRIGGER fail_write BEFORE INSERT ON {target} BEGIN SELECT RAISE(ABORT, 'injected'); END"
    else:
        sql = ("CREATE TRIGGER fail_write BEFORE INSERT ON metadata WHEN NEW.key = '" + target +
               "' BEGIN SELECT RAISE(ABORT, 'injected'); END")
    queue.db.execute(sql)
    with pytest.raises(sqlite3.IntegrityError, match='injected'):
        queue.accept_remote([{**message(), 'id': 'two'}], new, 'later')
    queue.db.execute('DROP TRIGGER fail_write')
    assert queue.cursor() == old
    assert queue.db.execute('SELECT id FROM messages').fetchall() == [('one',)]
    assert queue.db.execute('SELECT id FROM evidence').fetchall() == [('one',)]
    queue.close()
    queue = ReceiveQueue(db, 'pmo')
    assert queue.cursor() == old
    assert queue.db.execute('SELECT id FROM messages').fetchall() == [('one',)]
    queue.close()


@pytest.mark.parametrize('operation', ['conflict_evidence', 'conflict_flag', 'stage', 'marker'])
def test_queue_state_write_faults_preserve_last_commit(tmp_path, operation):
    import sqlite3
    db = tmp_path / 'queue.db'
    queue = ReceiveQueue(db, 'pmo')
    queue.initialize_cursor(None)
    queue.accept_local(message(), 'now')
    if operation == 'conflict_evidence':
        trigger = "CREATE TRIGGER fail_write BEFORE INSERT ON evidence BEGIN SELECT RAISE(ABORT, 'injected'); END"
        run = lambda: queue.accept_remote([message('different')], b'{}', 'later')
    elif operation == 'conflict_flag':
        trigger = "CREATE TRIGGER fail_write BEFORE UPDATE OF conflict ON messages BEGIN SELECT RAISE(ABORT, 'injected'); END"
        run = lambda: queue.accept_remote([message('different')], b'{}', 'later')
    elif operation == 'stage':
        trigger = "CREATE TRIGGER fail_write BEFORE INSERT ON stages BEGIN SELECT RAISE(ABORT, 'injected'); END"
        run = lambda: queue.set_stage('one', 'ack', 'sending', {'channel': 'team'})
    else:
        trigger = "CREATE TRIGGER fail_write BEFORE UPDATE OF marker ON messages BEGIN SELECT RAISE(ABORT, 'injected'); END"
        run = lambda: queue.mark_recorded('one')
    queue.db.execute(trigger)
    with pytest.raises(sqlite3.IntegrityError, match='injected'):
        run()
    queue.db.execute('DROP TRIGGER fail_write')
    assert queue.cursor() is None
    assert queue.db.execute('SELECT conflict, marker FROM messages').fetchone() == (0, 'needs_marker')
    assert queue.db.execute('SELECT source FROM evidence').fetchall() == [('local',)]
    assert queue.get_stage('one', 'ack') is None
    queue.close()
    queue = ReceiveQueue(db, 'pmo')
    assert queue.cursor() is None
    assert queue.pending_markers() == ['one']
    queue.close()


@pytest.mark.parametrize('operation', ['remote', 'local', 'stage', 'marker'])
@pytest.mark.parametrize('failed_sync', [1, 2, 3])
@_vfs_capable
def test_sqlite_vfs_sync_failure_remains_atomic(tmp_path, failed_sync, operation):
    import os
    import subprocess
    import sys
    from pathlib import Path
    db = tmp_path / 'queue.db'
    queue = ReceiveQueue(db, 'pmo')
    old = b'{"target":{"position":"old"}}'
    queue.initialize_cursor(old)
    queue.accept_remote([message()], old, 'now')
    queue.close()
    script = r'''
import sqlite3, sys
from pathlib import Path
from _sqlite_fault_vfs import SyncFaultVfs
from pmo.receive_queue import ReceiveQueue
fault = SyncFaultVfs()
connect = sqlite3.connect
sqlite3.connect = lambda path, *a, **kw: connect('file:' + str(path) + '?vfs=pmo_test_sync_fault', uri=True)
q = ReceiveQueue(Path(sys.argv[1]), 'pmo')
fault.fail_at = int(sys.argv[2])
msg = {'id':'two', 'from':'sender', 'to':'pmo', 'content':'body', 'at':'2026-01-01T00:00:00+00:00'}
failed = False
try:
    if sys.argv[3] == 'remote':
        q.accept_remote([msg], b'{"target":{"position":"new"}}', 'later')
    elif sys.argv[3] == 'local':
        q.accept_local(msg, 'later')
    elif sys.argv[3] == 'stage':
        q.set_stage('one', 'ack', 'sending', {'channel': 'team'})
    else:
        q.mark_recorded('one')
except sqlite3.Error:
    failed = True
assert failed, 'SQLite did not surface the injected fsync error'
assert fault.sync_count >= fault.fail_at, (fault.sync_count, fault.fail_at)
fault.fail_at = 0
q.close()
q = ReceiveQueue(Path(sys.argv[1]), 'pmo')
ids = [r[0] for r in q.db.execute('SELECT id FROM messages ORDER BY id')]
if sys.argv[3] == 'remote':
    assert (ids, q.cursor()) in [(['one'], b'{"target":{"position":"old"}}'),
                                 (['one', 'two'], b'{"target":{"position":"new"}}')]
elif sys.argv[3] == 'local':
    assert ids in (['one'], ['one', 'two'])
    assert q.cursor() == b'{"target":{"position":"old"}}'
elif sys.argv[3] == 'stage':
    assert q.get_stage('one', 'ack') in (None, ('sending', {'channel': 'team'}))
    assert ids == ['one']
else:
    assert q.db.execute("SELECT marker FROM messages WHERE id='one'").fetchone()[0] in ('needs_marker', 'marked')
    assert ids == ['one']
q.close()
'''
    env = os.environ.copy()
    unit_path = str(Path(__file__).resolve().parent)
    env['PYTHONPATH'] = unit_path + os.pathsep + str(Path(unit_path).parent) + os.pathsep + env.get('PYTHONPATH', '')
    result = subprocess.run([sys.executable, '-c', script, str(db), str(failed_sync), operation],
                            env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('operation', ['remote', 'local', 'stage', 'marker'])
@_vfs_capable
def test_sqlite_vfs_each_write_failure_remains_atomic(tmp_path, operation):
    import os
    import shutil
    import subprocess
    import sys
    from pathlib import Path
    template = tmp_path / 'template.db'
    queue = ReceiveQueue(template, 'pmo')
    old = b'{"target":{"position":"old"}}'
    queue.initialize_cursor(old)
    queue.accept_remote([message()], old, 'now')
    queue.close()
    script = r'''
import sqlite3, sys
from pathlib import Path
from _sqlite_fault_vfs import SyncFaultVfs
from pmo.receive_queue import ReceiveQueue
fault = SyncFaultVfs()
connect = sqlite3.connect
sqlite3.connect = lambda path, *a, **kw: connect('file:' + str(path) + '?vfs=pmo_test_sync_fault', uri=True)
q = ReceiveQueue(Path(sys.argv[1]), 'pmo')
fault.count_writes = True
fault.fail_write_at = int(sys.argv[2])
msg = {'id':'two', 'from':'sender', 'to':'pmo', 'content':'body', 'at':'2026-01-01T00:00:00+00:00'}
failed = False
try:
    if sys.argv[3] == 'remote':
        q.accept_remote([msg], b'{"target":{"position":"new"}}', 'later')
    elif sys.argv[3] == 'local':
        q.accept_local(msg, 'later')
    elif sys.argv[3] == 'stage':
        q.set_stage('one', 'ack', 'sending', {'channel': 'team'})
    else:
        q.mark_recorded('one')
except sqlite3.Error:
    failed = True
if fault.fail_write_at:
    assert failed and fault.write_count >= fault.fail_write_at, (failed, fault.write_count, fault.fail_write_at)
fault.count_writes = False
q.close()
q = ReceiveQueue(Path(sys.argv[1]), 'pmo')
ids = [r[0] for r in q.db.execute('SELECT id FROM messages ORDER BY id')]
if sys.argv[3] == 'remote':
    assert (ids, q.cursor()) in [(['one'], b'{"target":{"position":"old"}}'),
                                 (['one', 'two'], b'{"target":{"position":"new"}}')]
elif sys.argv[3] == 'local':
    assert ids in (['one'], ['one', 'two'])
    assert q.cursor() == b'{"target":{"position":"old"}}'
elif sys.argv[3] == 'stage':
    assert q.get_stage('one', 'ack') in (None, ('sending', {'channel': 'team'}))
    assert ids == ['one']
else:
    assert q.db.execute("SELECT marker FROM messages WHERE id='one'").fetchone()[0] in ('needs_marker', 'marked')
    assert ids == ['one']
q.close()
print(fault.write_count)
'''
    env = os.environ.copy()
    unit_path = str(Path(__file__).resolve().parent)
    env['PYTHONPATH'] = unit_path + os.pathsep + str(Path(unit_path).parent) + os.pathsep + env.get('PYTHONPATH', '')
    def run(fail_at):
        db = tmp_path / f'case-{fail_at}.db'
        shutil.copy2(template, db)
        return subprocess.run([sys.executable, '-c', script, str(db), str(fail_at), operation],
                              env=env, capture_output=True, text=True, timeout=30)
    baseline = run(0)
    assert baseline.returncode == 0, baseline.stderr
    count = int(baseline.stdout.strip())
    assert count > 0
    print(f'{operation}: {count} SQLite xWrite positions')
    for fail_at in range(1, count + 1):
        result = run(fail_at)
        assert result.returncode == 0, f'xWrite #{fail_at}/{count}: {result.stderr}'


def test_sqlite_vfs_is_required_on_python_313_plus():
    if sys.version_info >= (3, 13):
        assert _VFS_UNAVAILABLE is None, 'the VFS tests must run on 3.13+: %s' % _VFS_UNAVAILABLE


def test_sqlite_vfs_is_required_with_dynamic_libsqlite3():
    if '_sqlite3' not in sys.builtin_module_names:
        assert _VFS_UNAVAILABLE is None, 'dynamic libsqlite3 must be usable: %s' % _VFS_UNAVAILABLE


def test_sqlite_vfs_strict_mode_forbids_skip():
    if os.environ.get('PMO_REQUIRE_SQLITE_VFS') == '1':
        assert _VFS_UNAVAILABLE is None, _VFS_UNAVAILABLE
