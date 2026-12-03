import _guard

import copy
import json
import os

import pytest
from aicomm import spool as sender
from pmo import spool_reader as spool

IDENTITY = 'demo-pm-t1'


def reader(tmp_path, monkeypatch):
    monkeypatch.setenv('ANGAREION_IDENTITY', IDENTITY)
    return spool.ensure_reader(str(tmp_path / 'spool'), IDENTITY, configured_identity=IDENTITY)


def test_identity_checked_before_creation(tmp_path, monkeypatch):
    monkeypatch.setenv('ANGAREION_IDENTITY', 'demo-pm-t2')
    with pytest.raises(spool.SpoolError):
        spool.ensure_reader(str(tmp_path / 'spool'), IDENTITY, configured_identity=IDENTITY)
    assert not (tmp_path / 'spool').exists()


def test_ready_last_and_missing_messages_falls_back(tmp_path, monkeypatch):
    original = spool._write_ready
    def checked(base, identity):
        assert os.path.isdir(os.path.join(base, 'messages'))
        assert not os.path.exists(os.path.join(base, 'ready.json'))
        return original(base, identity)
    monkeypatch.setattr(spool, '_write_ready', checked)
    local = reader(tmp_path, monkeypatch)
    assert sender.ready_is_valid(local.root, IDENTITY)
    os.rmdir(local.messages)
    assert not sender.ready_is_valid(local.root, IDENTITY)


def test_permissions_and_symlink_fail_closed(tmp_path, monkeypatch):
    root = tmp_path / 'spool'
    target = tmp_path / 'target'
    target.mkdir()
    root.symlink_to(target, target_is_directory=True)
    monkeypatch.setenv('ANGAREION_IDENTITY', IDENTITY)
    with pytest.raises(spool.SpoolError):
        spool.ensure_reader(str(root), IDENTITY, configured_identity=IDENTITY)
    root.unlink()
    root.mkdir(mode=0o755)
    with pytest.raises(spool.SpoolError):
        spool.ensure_reader(str(root), IDENTITY, configured_identity=IDENTITY)


def test_state_version_and_write_failure_preserve_original(tmp_path, monkeypatch):
    local = reader(tmp_path, monkeypatch)
    local.save_state({'01ARZ3NDEKTSV4RRFFQ69G5FAV': '2026-01-01T00:00:00+00:00'})
    path = os.path.join(local.base, 'read.json')
    before = open(path, 'rb').read()
    monkeypatch.setattr(spool.os, 'replace', lambda *a, **kw: (_ for _ in ()).throw(OSError('failure')))
    with pytest.raises(OSError):
        local.save_state({'other': 'x'})
    assert open(path, 'rb').read() == before
    with open(path, 'w') as stream:
        json.dump({'version': 2, 'read': {}}, stream)
    with pytest.raises(spool.SpoolError):
        local.load_state()


def test_lock_timeout(tmp_path, monkeypatch):
    local = reader(tmp_path, monkeypatch)
    with local.open_lock():
        with pytest.raises(spool.LockBusy):
            with local.open_lock(blocking=True, timeout=0.02):
                pass


def test_commit_precedes_marker_and_recovery(tmp_path, monkeypatch):
    from _aicomm_fakes import make_message, put_local
    from pmo.receive_queue import ReceiveQueue
    local = reader(tmp_path, monkeypatch)
    msg = make_message()
    put_local(tmp_path / 'spool', IDENTITY, msg)
    queue = ReceiveQueue(tmp_path / 'queue.db', IDENTITY)
    original = local.save_state
    def fail(state):
        assert queue.pending_markers() == [msg['id']]
        raise OSError('disk full')
    monkeypatch.setattr(local, 'save_state', fail)
    with pytest.raises(OSError):
        spool.receive_local(local, queue, observed_at='2026-01-01T00:00:00+00:00')
    assert local.load_state() == {}
    queue.close()
    queue = ReceiveQueue(tmp_path / 'queue.db', IDENTITY)
    monkeypatch.setattr(local, 'save_state', original)
    result, bad, warnings = spool.receive_local(local, queue, observed_at='2026-01-02T00:00:00+00:00')
    assert result == [(msg['id'], 'duplicate')]
    assert not bad and not warnings
    assert msg['id'] in local.load_state()
    assert queue.pending_markers() == []
    assert queue.db.execute('SELECT observed_at FROM messages').fetchone() == ('2026-01-01T00:00:00+00:00',)
    queue.close()


def test_bad_message_and_marked_conflict(tmp_path, monkeypatch):
    from _aicomm_fakes import make_message, put_local
    from pmo.receive_queue import ReceiveQueue
    local = reader(tmp_path, monkeypatch)
    msg = make_message()
    path = put_local(tmp_path / 'spool', IDENTITY, msg)
    queue = ReceiveQueue(tmp_path / 'queue.db', IDENTITY)
    queue.initialize_cursor(None)
    queue.accept_remote([msg], b'{}', '2026-01-01T00:00:00+00:00')
    local.save_state({msg['id']: '2026-01-01T00:00:00+00:00'})
    msg['content'] = 'different'
    path.write_text(json.dumps({'version': 1, 'message': msg, 'received_at': None}))
    result, bad, _ = spool.receive_local(local, queue, observed_at='2026-01-02T00:00:00+00:00')
    assert result == [(msg['id'], 'conflict')] and not bad
    assert queue.db.execute('SELECT conflict FROM messages').fetchone() == (1,)
    path.write_text('{broken')
    result, bad, _ = spool.receive_local(local, queue, observed_at='2026-01-02T00:00:00+00:00')
    assert not result and bad == [path.name] and path.exists()
    queue.close()


def test_shared_envelope_vectors_pmo():
    from _spool_vectors import ENVELOPE, MESSAGE
    from pmo import _spool_protocol
    assert _spool_protocol.read_envelope(ENVELOPE) == MESSAGE
    with pytest.raises(ValueError):
        _spool_protocol.read_envelope({**ENVELOPE, 'version': 2})


def _vector_cases(expect):
    from _spool_vectors import VECTORS
    return [
        pytest.param(copy.deepcopy(vector['envelope']), id=vector['name'])
        for vector in VECTORS
        if vector['expect'] == expect
    ]


@pytest.mark.parametrize('envelope', _vector_cases('accept'))
def test_pmo_accepts_shared_vector(envelope):
    from pmo import _spool_protocol
    assert _spool_protocol.read_envelope(envelope) == envelope['message']


@pytest.mark.parametrize('envelope', _vector_cases('reject'))
def test_pmo_rejects_shared_vector(envelope):
    from pmo import _spool_protocol
    with pytest.raises(ValueError):
        _spool_protocol.read_envelope(envelope)


@pytest.mark.parametrize('envelope', _vector_cases('pmo-rejects'))
def test_pmo_rejects_intentional_pmo_only_strict_vector(envelope):
    # Intentional (#677): these are exactly the frozen-contract rules pmo applies and
    # aicomm, as the writer of these files, does not.  See _spool_vectors.
    from pmo import _spool_protocol
    with pytest.raises(ValueError):
        _spool_protocol.read_envelope(envelope)


def test_failed_queue_commit_does_not_mark(tmp_path, monkeypatch):
    from _aicomm_fakes import make_message, put_local
    from pmo.receive_queue import ReceiveQueue
    local = reader(tmp_path, monkeypatch)
    msg = make_message()
    put_local(tmp_path / 'spool', IDENTITY, msg)
    queue = ReceiveQueue(tmp_path / 'queue.db', IDENTITY)
    monkeypatch.setattr(queue, 'accept_local', lambda *a: (_ for _ in ()).throw(OSError('commit failed')))
    with pytest.raises(OSError):
        spool.receive_local(local, queue, observed_at='2026-01-01T00:00:00+00:00')
    assert local.load_state() == {}
    assert queue.db.execute('SELECT count(*) FROM messages').fetchone() == (0,)
    queue.close()


@pytest.mark.parametrize('boundary', ['before_scan', 'before_queue', 'after_queue', 'after_marker'])
def test_local_process_death_and_restart(tmp_path, monkeypatch, boundary):
    import subprocess
    import sys
    from _aicomm_fakes import make_message, put_local
    from pmo.receive_queue import ReceiveQueue
    local = reader(tmp_path, monkeypatch)
    msg = make_message()
    put_local(tmp_path / 'spool', IDENTITY, msg)
    db = tmp_path / 'queue.db'
    script = '''
import os, sys
from pathlib import Path
from pmo import spool_reader
from pmo.receive_queue import ReceiveQueue
reader = spool_reader.ensure_reader(sys.argv[1], 'demo-pm-t1', configured_identity='demo-pm-t1')
queue = ReceiveQueue(Path(sys.argv[2]), 'demo-pm-t1')
if sys.argv[3] == 'before_scan':
    reader.scan = lambda state: os._exit(19)
elif sys.argv[3] == 'before_queue':
    queue.accept_local = lambda *args: os._exit(20)
elif sys.argv[3] == 'after_queue':
    reader.save_state = lambda state: os._exit(21)
else:
    queue.mark_recorded = lambda mid: os._exit(22)
spool_reader.receive_local(reader, queue, observed_at='2026-01-01T00:00:00+00:00')
'''
    done = subprocess.run([sys.executable, '-c', script, local.root, str(db), boundary], env=os.environ.copy(), timeout=30)
    assert done.returncode == {'before_scan': 19, 'before_queue': 20, 'after_queue': 21, 'after_marker': 22}[boundary]
    queue = ReceiveQueue(db, IDENTITY)
    early = boundary in ('before_scan', 'before_queue')
    assert queue.pending_markers() == ([] if early else [msg['id']])
    assert (msg['id'] in local.load_state()) == (boundary == 'after_marker')
    result, bad, warnings = spool.receive_local(local, queue, observed_at='2026-01-02T00:00:00+00:00')
    assert result == [(msg['id'], 'accepted' if early else 'duplicate')]
    assert not bad and not warnings
    assert queue.pending_markers() == []
    assert queue.db.execute('SELECT count(*) FROM messages').fetchone() == (1,)
    expected_at = '2026-01-02T00:00:00+00:00' if early else '2026-01-01T00:00:00+00:00'
    assert queue.db.execute('SELECT observed_at FROM messages').fetchone() == (expected_at,)
    queue.close()


def test_fsync_failure_does_not_create_tombstone(tmp_path, monkeypatch):
    from _aicomm_fakes import make_message, put_local
    from pmo.receive_queue import ReceiveQueue
    local = reader(tmp_path, monkeypatch)
    msg = make_message()
    put_local(tmp_path / 'spool', IDENTITY, msg)
    queue = ReceiveQueue(tmp_path / 'queue.db', IDENTITY)
    monkeypatch.setattr(spool.os, 'fsync', lambda fd: (_ for _ in ()).throw(OSError('fsync failure')))
    with pytest.raises(OSError):
        spool.receive_local(local, queue, observed_at='2026-01-01T00:00:00+00:00')
    assert local.load_state() == {}
    assert queue.pending_markers() == [msg['id']]
    queue.close()


def test_invalid_state_and_unknown_version_do_not_overwrite(tmp_path, monkeypatch):
    local = reader(tmp_path, monkeypatch)
    path = os.path.join(local.base, 'read.json')
    for content in ('broken', '{"version":2,"read":{}}', '{"version":1,"read":{"../oops":"x"}}'):
        with open(path, 'w') as stream:
            stream.write(content)
        os.chmod(path, 0o600)
        with pytest.raises(spool.SpoolError):
            local.load_state()
        with open(path) as stream:
            assert stream.read() == content


def test_refuses_unowned_spool(tmp_path, monkeypatch):
    root = tmp_path / 'spool'
    root.mkdir(mode=0o700)
    monkeypatch.setenv('ANGAREION_IDENTITY', IDENTITY)
    monkeypatch.setattr(spool, '_euid', lambda: -1)
    with pytest.raises(spool.SpoolError, match='所有'):
        spool.ensure_reader(str(root), IDENTITY, configured_identity=IDENTITY)
    assert not (root / IDENTITY / 'ready.json').exists()


def test_existing_incompatible_ready_is_not_overwritten(tmp_path, monkeypatch):
    local = reader(tmp_path, monkeypatch)
    path = os.path.join(local.base, 'ready.json')
    with open(path, 'w') as stream:
        stream.write('{"version": 2, "identity": "demo-pm-t1"}')
    with pytest.raises(spool.SpoolError):
        spool.ensure_reader(local.root, IDENTITY, configured_identity=IDENTITY)
    with open(path) as stream:
        assert json.load(stream)['version'] == 2


@pytest.mark.parametrize('change', [
    {'version': True}, {'version': 2}, {'received_at': '2026-01-01T00:00:00Z'},
    {'message': None}, {'extra': 'unsupported'},
])
def test_malformed_envelope_variants_rejected(change):
    from _spool_vectors import ENVELOPE
    from pmo import _spool_protocol
    with pytest.raises(ValueError):
        _spool_protocol.read_envelope({**ENVELOPE, **change})


@pytest.mark.parametrize('field,value', [
    ('id', 'bad'), ('at', 'bad'), ('from', 'bad/name'), ('to', 'bad/name'),
    ('channel', 'bad/channel'), ('urgency', True), ('content', None),
    ('attachments', [{}]), ('mentions', ['demo-pm-t1']), ('in_reply_to', 'bad'),
    ('datatype', 'unknown'),
])
def test_malformed_message_variants_rejected(field, value):
    from _spool_vectors import ENVELOPE, MESSAGE
    from pmo import _spool_protocol
    with pytest.raises(ValueError):
        _spool_protocol.read_envelope({**ENVELOPE, 'message': {**MESSAGE, field: value}})


def test_state_swap_to_symlink_at_open_is_refused(tmp_path, monkeypatch):
    local = reader(tmp_path, monkeypatch)
    local.save_state({'01ARZ3NDEKTSV4RRFFQ69G5FAV': '2026-01-01T00:00:00+00:00'})
    path = os.path.join(local.base, 'read.json')
    outside = tmp_path / 'outside'
    outside.write_text('{"version": 1, "read": {}}')
    outside.chmod(0o600)
    original = spool.os.open
    swapped = False
    def racing_open(name, flags, *args, **kwargs):
        nonlocal swapped
        if name == 'read.json' and not swapped:
            swapped = True
            os.unlink(path)
            os.symlink(outside, path)
        return original(name, flags, *args, **kwargs)
    monkeypatch.setattr(spool.os, 'open', racing_open)
    with pytest.raises(spool.SpoolError):
        local.load_state()
    assert swapped and outside.read_text() == '{"version": 1, "read": {}}'


def test_read_lock_interprocess_timeout_preserves_unread(tmp_path, monkeypatch):
    import subprocess
    import sys
    from _aicomm_fakes import make_message, put_local
    local = reader(tmp_path, monkeypatch)
    msg = make_message()
    path = put_local(tmp_path / 'spool', IDENTITY, msg)
    script = '''
import sys
from pmo.spool_reader import Reader
reader = Reader(sys.argv[1], sys.argv[2])
with reader.open_lock():
    print('locked', flush=True)
    sys.stdin.readline()
'''
    child = subprocess.Popen([sys.executable, '-c', script, local.root, IDENTITY],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == 'locked'
        with pytest.raises(spool.LockBusy):
            with local.open_lock(blocking=True, timeout=0.03):
                pytest.fail('lock acquired while child holds it')
        assert path.exists() and local.load_state() == {}
    finally:
        child.stdin.write('\n')
        child.stdin.flush()
        assert child.wait(timeout=10) == 0


@pytest.mark.parametrize('missing', ['version', 'message', 'received_at'])
def test_envelope_missing_required_field_is_rejected(missing):
    from _spool_vectors import ENVELOPE
    from pmo import _spool_protocol
    envelope = dict(ENVELOPE)
    del envelope[missing]
    with pytest.raises(ValueError):
        _spool_protocol.read_envelope(envelope)


@pytest.mark.parametrize('missing', [
    'id', 'at', 'from', 'to', 'channel', 'urgency', 'content', 'attachments',
    'mentions', 'in_reply_to', 'datatype',
])
def test_envelope_message_missing_required_field_is_rejected(missing):
    from _spool_vectors import ENVELOPE, MESSAGE
    from pmo import _spool_protocol
    message = dict(MESSAGE)
    del message[missing]
    with pytest.raises(ValueError):
        _spool_protocol.read_envelope({**ENVELOPE, 'message': message})


@pytest.mark.parametrize('change', [
    {'at': '2026-01-01T00:00:00'}, {'at': '2026-01-01T00:00:00+01:00'},
    {'urgency': -1}, {'urgency': 10}, {'mentions': None},
    {'attachments': [{'name': 'x', 'ref': ''}]},
    {'attachments': [{'name': '', 'inline': 'x'}]},
    {'attachments': [{'name': 'x', 'inline': 1}]},
    {'attachments': [{'name': 'x', 'ref': 'y', 'unexpected': 1}]},
    {'unexpected': 'value'},
])
def test_envelope_invalid_message_boundaries_are_rejected(change):
    from _spool_vectors import ENVELOPE, MESSAGE
    from pmo import _spool_protocol
    with pytest.raises(ValueError):
        _spool_protocol.read_envelope({**ENVELOPE, 'message': {**MESSAGE, **change}})


@pytest.mark.parametrize('point', ['write', 'flush', 'chmod', 'file_fsync', 'replace', 'directory_fsync'])
def test_marker_write_fault_boundaries_keep_queue_recoverable(tmp_path, monkeypatch, point):
    from _aicomm_fakes import make_message, put_local
    from pmo.receive_queue import ReceiveQueue
    local = reader(tmp_path, monkeypatch)
    msg = make_message()
    put_local(tmp_path / 'spool', IDENTITY, msg)
    queue = ReceiveQueue(tmp_path / 'queue.db', IDENTITY)
    original_fsync, original_replace, original_fchmod = spool.os.fsync, spool.os.replace, spool.os.fchmod
    original_fdopen = spool.os.fdopen
    calls = []
    def fsync(fd):
        calls.append(fd)
        if (point == 'file_fsync' and len(calls) == 1) or (point == 'directory_fsync' and len(calls) == 2):
            raise OSError('injected fsync fault')
        return original_fsync(fd)
    def replace(*args, **kwargs):
        if point == 'replace':
            raise OSError('injected replace fault')
        return original_replace(*args, **kwargs)
    def fchmod(*args):
        if point == 'chmod':
            raise OSError('injected chmod fault')
        return original_fchmod(*args)
    class FailingStream:
        def __init__(self, stream):
            self.stream = stream
        def __enter__(self):
            self.stream.__enter__()
            return self
        def __exit__(self, *args):
            return self.stream.__exit__(*args)
        def fileno(self):
            return self.stream.fileno()
        def write(self, data):
            if point == 'write':
                raise OSError('injected write fault')
            return self.stream.write(data)
        def flush(self):
            if point == 'flush':
                raise OSError('injected flush fault')
            return self.stream.flush()
    def fdopen(fd, mode, *args, **kwargs):
        stream = original_fdopen(fd, mode, *args, **kwargs)
        return FailingStream(stream) if mode == 'wb' else stream
    with monkeypatch.context() as fault:
        fault.setattr(spool.os, 'fdopen', fdopen)
        fault.setattr(spool.os, 'fsync', fsync)
        fault.setattr(spool.os, 'replace', replace)
        fault.setattr(spool.os, 'fchmod', fchmod)
        with pytest.raises(OSError):
            spool.receive_local(local, queue, observed_at='2026-01-01T00:00:00+00:00')
    assert queue.pending_markers() == [msg['id']]
    assert queue.db.execute('SELECT count(*) FROM messages').fetchone() == (1,)
    state = local.load_state()
    assert (msg['id'] in state) == (point == 'directory_fsync')
    result, bad, warnings = spool.receive_local(local, queue, observed_at='2026-01-02T00:00:00+00:00')
    assert result == [(msg['id'], 'duplicate')]
    assert not bad and not warnings
    assert queue.pending_markers() == []
    assert msg['id'] in local.load_state()
    assert not [name for name in os.listdir(local.base) if name.startswith('.tmp-')]
    queue.close()


def test_message_swapped_to_symlink_at_open_is_retained_and_not_delivered(tmp_path, monkeypatch):
    from _aicomm_fakes import make_message, put_local
    from pmo.receive_queue import ReceiveQueue
    local = reader(tmp_path, monkeypatch)
    msg = make_message()
    path = put_local(tmp_path / 'spool', IDENTITY, msg)
    outside = tmp_path / 'outside.json'
    outside.write_bytes(path.read_bytes())
    original_open = spool.os.open
    swapped = []
    def race_open(name, flags, *args, **kwargs):
        if name == path.name and not swapped:
            path.unlink()
            path.symlink_to(outside)
            swapped.append(True)
        return original_open(name, flags, *args, **kwargs)
    queue = ReceiveQueue(tmp_path / 'queue.db', IDENTITY)
    monkeypatch.setattr(spool.os, 'open', race_open)
    result, bad, _ = spool.receive_local(local, queue, observed_at='2026-01-01T00:00:00+00:00')
    assert swapped and not result and bad == [path.name]
    assert path.is_symlink() and outside.exists()
    assert local.load_state() == {}
    assert queue.db.execute('SELECT count(*) FROM messages').fetchone() == (0,)
    queue.close()


def test_message_permission_changes_after_open_are_rejected(tmp_path, monkeypatch):
    from _aicomm_fakes import make_message, put_local
    from pmo.receive_queue import ReceiveQueue
    local = reader(tmp_path, monkeypatch)
    msg = make_message()
    path = put_local(tmp_path / 'spool', IDENTITY, msg)
    original_open = spool.os.open
    changed = []
    def race_open(name, flags, *args, **kwargs):
        fd = original_open(name, flags, *args, **kwargs)
        if name == path.name and not changed:
            os.fchmod(fd, 0o644)
            changed.append(True)
        return fd
    queue = ReceiveQueue(tmp_path / 'queue.db', IDENTITY)
    monkeypatch.setattr(spool.os, 'open', race_open)
    result, bad, _ = spool.receive_local(local, queue, observed_at='2026-01-01T00:00:00+00:00')
    assert changed and not result and bad == [path.name]
    assert local.load_state() == {}
    assert queue.db.execute('SELECT count(*) FROM messages').fetchone() == (0,)
    queue.close()


def test_marker_recovery_requires_directory_sync_before_checkpoint(tmp_path, monkeypatch):
    from _aicomm_fakes import make_message, put_local
    from pmo.receive_queue import ReceiveQueue
    local = reader(tmp_path, monkeypatch)
    msg = make_message()
    put_local(tmp_path / 'spool', IDENTITY, msg)
    queue = ReceiveQueue(tmp_path / 'queue.db', IDENTITY)
    queue.accept_local(msg, '2026-01-01T00:00:00+00:00')
    local.save_state({msg['id']: '2026-01-01T00:00:00+00:00'})
    with monkeypatch.context() as fault:
        fault.setattr(local, 'sync_state_directory', lambda: (_ for _ in ()).throw(OSError('sync failed')))
        with pytest.raises(OSError, match='sync failed'):
            spool.receive_local(local, queue, observed_at='2026-01-02T00:00:00+00:00')
    assert queue.pending_markers() == [msg['id']]
    result, bad, warnings = spool.receive_local(local, queue, observed_at='2026-01-02T00:00:00+00:00')
    assert result == [(msg['id'], 'duplicate')] and not bad and not warnings
    assert queue.pending_markers() == []
    queue.close()


def test_state_write_directory_swap_cannot_touch_symlink_target(tmp_path, monkeypatch):
    local = reader(tmp_path, monkeypatch)
    base = __import__('pathlib').Path(local.base)
    moved = base.with_name(base.name + '-moved')
    outside = tmp_path / 'outside'
    outside.mkdir(mode=0o700)
    sentinel = outside / 'read.json'
    sentinel.write_text('outside must stay unchanged')
    original = spool._atomic_replace_at
    def swap_after_open(directory_fd, name, body):
        base.rename(moved)
        base.symlink_to(outside, target_is_directory=True)
        return original(directory_fd, name, body)
    monkeypatch.setattr(spool, '_atomic_replace_at', swap_after_open)
    local.save_state({'01ARZ3NDEKTSV4RRFFQ69G5FAV': '2026-01-01T00:00:00+00:00'})
    assert sentinel.read_text() == 'outside must stay unchanged'
    assert json.loads((moved / 'read.json').read_text())['read'] == {
        '01ARZ3NDEKTSV4RRFFQ69G5FAV': '2026-01-01T00:00:00+00:00'}
    assert base.is_symlink()
    with pytest.raises((spool.SpoolError, OSError)):
        local.load_state()


def test_cleanup_failure_warns_retains_body_then_retries(tmp_path, monkeypatch):
    from _aicomm_fakes import make_message, put_local
    from pmo.receive_queue import ReceiveQueue
    local = reader(tmp_path, monkeypatch)
    msg = make_message()
    path = put_local(tmp_path / 'spool', IDENTITY, msg)
    queue = ReceiveQueue(tmp_path / 'queue.db', IDENTITY)
    queue.accept_local(msg, '2000-01-01T00:00:00+00:00')
    queue.set_stage(msg['id'], 'done', 'done')
    local.save_state({msg['id']: '2000-01-01T00:00:00+00:00'})
    unlink = spool.os.unlink
    def deny_message(name, *args, **kwargs):
        if name == path.name:
            raise OSError('injected cleanup failure')
        return unlink(name, *args, **kwargs)
    with monkeypatch.context() as fault:
        fault.setattr(spool.os, 'unlink', deny_message)
        result, bad, warnings = spool.receive_local(local, queue, observed_at='2026-01-02T00:00:00+00:00')
    assert result == [(msg['id'], 'duplicate')] and not bad
    assert len(warnings) == 1 and '清理' in warnings[0]
    assert path.exists() and queue.pending_markers() == []
    assert queue.get_stage(msg['id'], 'done') == ('done', None)
    _, bad, warnings = spool.receive_local(local, queue, observed_at='2026-01-03T00:00:00+00:00')
    assert not bad and not warnings and not path.exists()
    assert msg['id'] in local.load_state()
    queue.close()
