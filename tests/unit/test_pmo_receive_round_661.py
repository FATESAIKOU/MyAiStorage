import _guard

import json
from pathlib import Path

import pytest
from _pmo_env import pmo_env

from angareion.config import Config, save_config
from pmo import adapters
from pmo.receive_queue import ReceiveQueue
from pmo.receive_round import receive_remote_batch

# These #661 contracts use fixed 2026-01 fixture dates and exercise from-start mode;
# the default 72-hour first-read window is anchored to the wall clock and would drop them.


@pytest.fixture(autouse=True)
def _from_start(monkeypatch):
    monkeypatch.setenv('ANGAREION_FIRST_READ_WINDOW_HOURS', '0')


@pytest.fixture
def snapshot_world(tmp_path, monkeypatch):
    identity = 'demo-pm-t1'
    clone = tmp_path / 'clone'
    clone.mkdir()
    config_file = tmp_path / 'config.json'
    token_file = tmp_path / 'absent-token'
    config = Config(identity=identity, config_dir=clone, registry_repo='owner/repo', registry_issue=1,
                    token_file=token_file, state_dir=tmp_path / 'legacy', config_file=config_file)
    save_config(config, config_file)
    data = tmp_path / 'backend.json'
    payload = {'now': '2026-01-02T00:00:00Z', 'channels': ['one', 'two'], 'messages': [
        {'id': '01ARZ3NDEKTSV4RRFFQ69G5FAV', 'from': 'demo-impl-t1-1', 'to': identity,
         'channel': 'one', 'content': 'hello', 'at': '2026-01-01T00:00:00+00:00',
         'number': 1, 'received_at': '2026-01-01T00:00:00Z'},
        {'id': '01ARZ3NDEKTSV4RRFFQ69G5FAW', 'from': 'demo-impl-t1-1', 'to': None,
         'channel': 'two', 'content': 'old broadcast', 'at': '2026-01-01T00:00:00+00:00',
         'number': 2, 'received_at': '2026-01-01T00:00:00Z'}]}
    data.write_text(json.dumps(payload))
    monkeypatch.setenv('ANGAREION_CONFIG', str(config_file))
    monkeypatch.setenv('ANGAREION_IDENTITY', identity)
    monkeypatch.setenv('ANGAREION_TOKEN_FILE', str(token_file))
    monkeypatch.setenv('ANGAREION_STATE_DIR', str(tmp_path / 'legacy'))
    monkeypatch.setenv('ANGAREION_USAGE', 'off')
    monkeypatch.setenv('FAKE_ANGAREION_DATA', str(data))
    monkeypatch.setattr(adapters, 'ANGAREION_COMMAND', str(Path(__file__).resolve().parents[1] / 'fakes/fake_angareion.py'))
    return identity, tmp_path, data


def test_actual_cli_adapter_snapshot_and_restart(snapshot_world):
    identity, tmp_path, _ = snapshot_world
    path = tmp_path / 'queue.db'
    queue = ReceiveQueue(path, identity)
    queue.initialize_cursor(None)
    assert receive_remote_batch(queue, adapters.Angareion(), identity, '2026-01-02T00:00:00+00:00', work_parent=tmp_path) == 1
    raw = queue.cursor()
    cursor = json.loads(raw)
    assert len(cursor) == 2
    assert all(key.startswith('to:') for key in cursor)
    assert len(queue.db.execute('SELECT id FROM messages').fetchall()) == 1
    assert not (tmp_path / 'legacy').exists()
    queue.close()
    queue = ReceiveQueue(path, identity)
    assert receive_remote_batch(queue, adapters.Angareion(), identity, '2026-01-03T00:00:00+00:00', work_parent=tmp_path) == 0
    assert len(queue.db.execute('SELECT id FROM messages').fetchall()) == 1
    queue.close()


def test_invalid_output_does_not_commit_snapshot(tmp_path):
    class BadPort:
        def read_snapshot(self, directory):
            Path(directory, 'cursor-demo-pm-t1.json').write_text('{}')
            return [{}]
    queue = ReceiveQueue(tmp_path / 'queue.db', 'demo-pm-t1')
    queue.initialize_cursor(None)
    with pytest.raises(KeyError):
        receive_remote_batch(queue, BadPort(), 'demo-pm-t1', 'now', work_parent=tmp_path)
    assert queue.cursor() is None
    assert not list(tmp_path.glob('receive-*'))
    queue.close()


def test_spool_unavailable_remote_commits_and_later_marks(snapshot_world):
    from pmo.receive_round import collect_sources
    identity, tmp_path, _ = snapshot_world
    queue = ReceiveQueue(tmp_path / 'queue.db', identity)
    queue.initialize_cursor(None)
    logs = []
    assert collect_sources(queue, adapters.Angareion(), identity, '2026-01-02T00:00:00+00:00',
                           work_parent=tmp_path, spool_root=None, log=logs.append) == 1
    assert queue.pending_markers() == ['01ARZ3NDEKTSV4RRFFQ69G5FAV']
    assert any('[warn]' in line for line in logs)
    assert collect_sources(queue, adapters.Angareion(), identity, '2026-01-03T00:00:00+00:00',
                           work_parent=tmp_path, spool_root=str(tmp_path / 'spool'), log=logs.append) == 0
    assert queue.pending_markers() == []
    queue.close()


def test_unknown_warning_repeats_and_truncates(tmp_path):
    from pmo.receive_round import warn_unknown
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    for n in range(12):
        message = {'id': f'id{n:02d}', 'from': 'sender', 'to': 'pmo', 'content': 'secret body',
                   'at': '2026-01-01T00:00:00+00:00'}
        queue.accept_local(message, 'now')
        queue.set_stage(message['id'], 'ack', 'unknown')
    logs = []
    warn_unknown(queue, logs.append)
    warn_unknown(queue, logs.append)
    assert len(logs) == 2 and logs[0] == logs[1]
    assert 'unknown count=12' in logs[0] and '(+2)' in logs[0]
    assert 'id09' in logs[0] and 'id10' not in logs[0] and 'secret body' not in logs[0]
    queue.close()


def test_missing_cursor_after_read_does_not_commit(tmp_path):
    from pmo.ports import PortError
    class BadPort:
        def read_snapshot(self, directory):
            Path(directory, 'cursor-demo-pm-t1.json').unlink()
            return []
    queue = ReceiveQueue(tmp_path / 'queue.db', 'demo-pm-t1')
    queue.initialize_cursor(b'{}')
    with pytest.raises(PortError, match='游標快照消失'):
        receive_remote_batch(queue, BadPort(), 'demo-pm-t1', 'now', work_parent=tmp_path)
    assert queue.cursor() == b'{}'
    queue.close()


def test_child_dies_after_cursor_advance_before_commit(snapshot_world):
    import os
    import subprocess
    import sys
    identity, tmp_path, _ = snapshot_world
    db = tmp_path / 'queue.db'
    queue = ReceiveQueue(db, identity)
    queue.initialize_cursor(None)
    queue.close()
    fake = Path(__file__).resolve().parents[1] / 'fakes/fake_angareion.py'
    script = '''
import os, sys
from pathlib import Path
from pmo import adapters
from pmo.receive_queue import ReceiveQueue
from pmo.receive_round import receive_remote_batch
adapters.ANGAREION_COMMAND = sys.argv[3]
queue = ReceiveQueue(Path(sys.argv[1]), 'demo-pm-t1')
def crash(*a, **kw):
    assert list(Path(sys.argv[2]).glob('receive-demo-pm-t1-*/cursor-demo-pm-t1.json'))
    os._exit(23)
queue.accept_remote = crash
receive_remote_batch(queue, adapters.Angareion(), 'demo-pm-t1', 'now', work_parent=Path(sys.argv[2]))
'''
    result = subprocess.run([sys.executable, '-c', script, str(db), str(tmp_path), str(fake)],
                            env=os.environ.copy(), timeout=30)
    assert result.returncode == 23
    queue = ReceiveQueue(db, identity)
    assert queue.cursor() is None
    assert not queue.db.execute('SELECT id FROM messages').fetchall()
    assert receive_remote_batch(queue, adapters.Angareion(), identity, 'now', work_parent=tmp_path) == 1
    assert queue.db.execute('SELECT id FROM messages').fetchall() == [('01ARZ3NDEKTSV4RRFFQ69G5FAV',)]
    queue.close()


def test_interrupted_ack_becomes_unknown_not_resent(tmp_path):
    from pmo.receive_round import begin_ack, finish_ack, recover_uncertain_actions, warn_unknown
    path = tmp_path / 'queue.db'
    queue = ReceiveQueue(path, 'pmo')
    message = {'id': 'one', 'from': 'sender', 'to': 'pmo', 'content': 'private',
               'at': '2026-01-01T00:00:00+00:00'}
    queue.accept_local(message, 'now')
    begin_ack(queue, 'one', 'team', 'now')
    queue.close()
    queue = ReceiveQueue(path, 'pmo')
    assert recover_uncertain_actions(queue) == 1
    assert queue.get_stage('one', 'ack') == ('unknown', {'channel': 'team', 'at': 'now'})
    with pytest.raises(ValueError):
        begin_ack(queue, 'one', 'team', 'now')
    with pytest.raises(ValueError):
        finish_ack(queue, 'one', 'outgoing')
    logs = []
    warn_unknown(queue, logs.append)
    assert len(logs) == 1 and 'one' in logs[0] and 'private' not in logs[0]
    queue.close()


def test_broken_output_retains_persisted_event_for_restart(tmp_path):
    from pmo.receive_round import emit_events, persist_event
    path = tmp_path / 'queue.db'
    queue = ReceiveQueue(path, 'pmo')
    message = {'id': 'one', 'from': 'sender', 'to': 'pmo', 'content': 'private',
               'at': '2026-01-01T00:00:00+00:00'}
    queue.accept_local(message, 'now')
    persist_event(queue, 'one', 'notify', '[msg] id=one')
    with pytest.raises(BrokenPipeError):
        emit_events(queue, lambda line: (_ for _ in ()).throw(BrokenPipeError()))
    queue.close()
    queue = ReceiveQueue(path, 'pmo')
    output = []
    emit_events(queue, output.append)
    assert output == ['[msg] id=one']
    persist_event(queue, 'one', 'notify', '[msg] id=one')
    emit_events(queue, output.append)
    assert output == ['[msg] id=one']
    queue.close()


def test_local_message_uses_pinned_observation_time(tmp_path):
    from pmo.receive_round import queued_messages
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    msg = {'id': 'one', 'from': 'sender', 'to': 'pmo', 'content': 'body', 'received_at': None,
           'at': '2026-01-01T00:00:00+00:00'}
    queue.accept_local(msg, '2026-01-02T12:00:00+00:00')
    assert queued_messages(queue)[0]['received_at'] == '2026-01-02T12:00:00+00:00'
    queue.accept_local(msg, '2026-01-03T12:00:00+00:00')
    assert queued_messages(queue)[0]['received_at'] == '2026-01-02T12:00:00+00:00'
    queue.set_stage('one', 'done', 'done')
    assert queued_messages(queue) == []
    queue.close()


def test_queued_local_observation_drives_team_activity_and_ack(pmo_env, tmp_path):
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import TEAM_CHANNEL, TEAM_KEY, TEAM_PM, config_data, seed_team_state
    from pmo import teammsg, teamstate
    from pmo.config import parse
    from pmo.receive_round import queued_messages
    from pmo.runtime import Ctx, Deps
    stamp = '2026-11-28T12:01:00+00:00'
    seed_team_state(pmo_env, ticket='demo#45', received_at='2026-11-28T12:00:00Z')
    context = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 11, 28, 12, 1, tzinfo=timezone.utc)),
                  config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    msg = {'id': 'one', 'from': TEAM_PM, 'to': 'demo-pm-m1', 'channel': TEAM_CHANNEL,
           'content': '收到 demo#45', 'received_at': None, 'at': '2026-11-28T11:00:00+00:00'}
    queue.accept_local(msg, stamp)
    events = teammsg.process_team_messages(context, queued_messages(queue))
    state = teamstate.load_state(pmo_env.state_dir, TEAM_KEY)
    assert state['pm_active_at'] == stamp
    assert state['ack_at'] and any(event.startswith('[ack]') for event in events)
    queue.close()


def test_abandoned_work_cleanup_refuses_symlinks_and_bad_modes(tmp_path):
    from pmo.receive_round import clean_abandoned_work
    abandoned = tmp_path / 'receive-demo-pm-t1-12345678'
    abandoned.mkdir(mode=0o700)
    (abandoned / 'cursor').write_text('data')
    unrelated = tmp_path / 'unrelated'
    unrelated.mkdir()
    other_identity = tmp_path / 'receive-demo-pm-t2-abcdefgh'
    other_identity.mkdir(mode=0o700)
    clean_abandoned_work(tmp_path, 'demo-pm-t1')
    assert not abandoned.exists() and unrelated.exists() and other_identity.exists()
    abandoned.symlink_to(unrelated, target_is_directory=True)
    with pytest.raises(OSError, match='unsafe'):
        clean_abandoned_work(tmp_path, 'demo-pm-t1')
    assert unrelated.exists()
    abandoned.unlink()
    abandoned.mkdir(mode=0o755)
    with pytest.raises(OSError, match='unsafe'):
        clean_abandoned_work(tmp_path, 'demo-pm-t1')


def test_ack_timeout_persisted_unknown_and_never_resent(tmp_path):
    from pmo.receive_round import send_ack_once, warn_unknown
    path = tmp_path / 'queue.db'
    queue = ReceiveQueue(path, 'pmo')
    msg = {'id': 'one', 'from': 'sender', 'to': 'pmo', 'content': 'private',
           'at': '2026-01-01T00:00:00+00:00'}
    queue.accept_local(msg, 'now')
    calls = []
    def timed_out():
        calls.append('sent')
        raise TimeoutError('result unknown')
    with pytest.raises(TimeoutError):
        send_ack_once(queue, 'one', 'team', 'now', timed_out)
    queue.close()
    queue = ReceiveQueue(path, 'pmo')
    assert send_ack_once(queue, 'one', 'team', 'later', timed_out) is None
    assert calls == ['sent']
    logs = []
    warn_unknown(queue, logs.append)
    warn_unknown(queue, logs.append)
    assert len(logs) == 2 and all('one' in line and 'private' not in line for line in logs)
    queue.close()


def test_ack_send_result_persisted_and_not_resent(tmp_path):
    from pmo.receive_round import send_ack_once
    path = tmp_path / 'queue.db'
    queue = ReceiveQueue(path, 'pmo')
    msg = {'id': 'one', 'from': 'sender', 'to': 'pmo', 'content': 'private',
           'at': '2026-01-01T00:00:00+00:00'}
    queue.accept_local(msg, 'now')
    calls = []
    def sent():
        calls.append('sent')
        return '01ARZ3NDEKTSV4RRFFQ69G5FAV'
    expected = sent.__annotations__.get('return') or '01ARZ3NDEKTSV4RRFFQ69G5FAV'
    assert send_ack_once(queue, 'one', 'team', 'now', sent) == expected
    queue.close()
    queue = ReceiveQueue(path, 'pmo')
    assert send_ack_once(queue, 'one', 'team', 'later', sent) == expected
    assert calls == ['sent']
    queue.close()


def test_guarded_round_checks_identity_before_lock(pmo_env, monkeypatch):
    from io import StringIO
    from _pmo_env import config_data
    from pmo.config import parse
    from pmo.receive_round import guarded_round
    from pmo.runtime import Ctx, Deps
    from pmo.errors import IdentityMismatch
    context = Ctx(deps=Deps(angareion=pmo_env.ang), config=parse(config_data()), state_dir=pmo_env.state_dir,
                  out=StringIO(), err=StringIO(), inp=StringIO())
    monkeypatch.setenv('ANGAREION_IDENTITY', 'demo-pm-m2')
    with pytest.raises(IdentityMismatch):
        guarded_round(context, lambda: pytest.fail('must not run'))
    assert not (pmo_env.state_dir / 'receive-round.lock').exists()


def test_actual_cli_multi_page_snapshot(snapshot_world):
    identity, tmp_path, data = snapshot_world
    payload = json.loads(data.read_text())
    payload['retired'] = {'one': [{'issue': 10, 'until': '2026-01-02T00:00:00Z'}]}
    payload['messages'].append({'id': '01ARZ3NDEKTSV4RRFFQ69G5FAX', 'from': 'demo-impl-t1-1',
        'to': identity, 'channel': 'one', 'content': 'retired', 'at': '2026-01-01T00:00:01+00:00',
        'number': 3, 'received_at': '2026-01-01T00:00:01Z', 'page': 10})
    data.write_text(json.dumps(payload))
    queue = ReceiveQueue(tmp_path / 'queue.db', identity)
    queue.initialize_cursor(None)
    assert receive_remote_batch(queue, adapters.Angareion(), identity, 'now', work_parent=tmp_path) == 2
    snapshot = json.loads(queue.cursor())
    entry = next(value for key, value in snapshot.items() if key.endswith(':one'))
    assert {'1', '10'} <= set(entry['pages'])
    assert receive_remote_batch(queue, adapters.Angareion(), identity, 'later', work_parent=tmp_path) == 0
    assert len(queue.db.execute('SELECT id FROM messages').fetchall()) == 2
    queue.close()


def test_new_identity_first_read_broadcast_time_and_later_delivery(snapshot_world):
    identity, tmp_path, data = snapshot_world
    queue = ReceiveQueue(tmp_path / 'queue.db', identity)
    queue.initialize_cursor(None)
    assert receive_remote_batch(queue, adapters.Angareion(), identity, 'first', work_parent=tmp_path) == 1
    before = {row[0] for row in queue.db.execute('SELECT id FROM messages')}
    assert '01ARZ3NDEKTSV4RRFFQ69G5FAW' not in before
    payload = json.loads(data.read_text())
    payload['now'] = '2026-01-02T00:05:00Z'
    payload['messages'].append({'id': '01ARZ3NDEKTSV4RRFFQ69G5FAY', 'from': 'demo-impl-t1-1',
        'to': None, 'channel': 'two', 'content': 'new broadcast', 'at': '2026-01-02T00:01:00+00:00',
        'number': 3, 'received_at': '2026-01-02T00:01:00Z'})
    data.write_text(json.dumps(payload))
    assert receive_remote_batch(queue, adapters.Angareion(), identity, 'later', work_parent=tmp_path) == 1
    assert {row[0] for row in queue.db.execute('SELECT id FROM messages')} == before | {'01ARZ3NDEKTSV4RRFFQ69G5FAY'}
    queue.close()


def test_send_process_death_after_external_effect_is_unknown(tmp_path):
    import os
    import subprocess
    import sys
    path = tmp_path / 'queue.db'
    receipt = tmp_path / 'sent'
    queue = ReceiveQueue(path, 'pmo')
    queue.accept_local({'id': 'one', 'from': 'sender', 'to': 'pmo', 'content': 'body',
                        'at': '2026-01-01T00:00:00+00:00'}, 'now')
    queue.close()
    script = '''
import os, sys
from pathlib import Path
from pmo.receive_queue import ReceiveQueue
from pmo.receive_round import send_ack_once
queue = ReceiveQueue(Path(sys.argv[1]), 'pmo')
def send():
    Path(sys.argv[2]).write_text('sent')
    os._exit(24)
send_ack_once(queue, 'one', 'team', 'now', send)
'''
    proc = subprocess.run([sys.executable, '-c', script, str(path), str(receipt)],
                          env=os.environ.copy(), timeout=30)
    assert proc.returncode == 24 and receipt.read_text() == 'sent'
    from pmo.receive_round import recover_uncertain_actions, send_ack_once
    queue = ReceiveQueue(path, 'pmo')
    assert recover_uncertain_actions(queue) == 1
    assert queue.get_stage('one', 'ack')[0] == 'unknown'
    assert send_ack_once(queue, 'one', 'team', 'later', lambda: pytest.fail('resent')) is None
    queue.close()


@pytest.mark.parametrize('boundary', ['before_output', 'after_output'])
def test_crash_after_event_output_before_mark_replays(tmp_path, boundary):
    import os
    import subprocess
    import sys
    from pmo.receive_round import emit_events, persist_event
    path = tmp_path / 'queue.db'
    output_file = tmp_path / 'output'
    queue = ReceiveQueue(path, 'pmo')
    queue.accept_local({'id': 'one', 'from': 'sender', 'to': 'pmo', 'content': 'body',
                        'at': '2026-01-01T00:00:00+00:00'}, 'now')
    persist_event(queue, 'one', 'notify', '[msg] id=one')
    queue.close()
    script = '''
import os, sys
from pathlib import Path
from pmo.receive_queue import ReceiveQueue
from pmo.receive_round import emit_events
queue = ReceiveQueue(Path(sys.argv[1]), 'pmo')
def emit(line):
    if sys.argv[3] == 'before_output':
        os._exit(24)
    with open(sys.argv[2], 'w') as out:
        out.write(line)
        out.flush()
        os.fsync(out.fileno())
    os._exit(25)
emit_events(queue, emit)
'''
    proc = subprocess.run([sys.executable, '-c', script, str(path), str(output_file), boundary],
                          env=os.environ.copy(), timeout=30)
    assert proc.returncode == (24 if boundary == 'before_output' else 25)
    if boundary == 'before_output':
        assert not output_file.exists()
    else:
        assert output_file.read_text() == '[msg] id=one'
    queue = ReceiveQueue(path, 'pmo')
    replayed = []
    emit_events(queue, replayed.append)
    assert replayed == ['[msg] id=one']
    emit_events(queue, replayed.append)
    assert replayed == ['[msg] id=one']
    queue.close()


def test_ack_ledger_checkpoint_retries_after_failure(pmo_env, tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import config_data
    from pmo import inbox, ledger
    from pmo.config import parse
    from pmo.receive_round import record_ack_in_ledger, send_ack_once
    from pmo.runtime import Ctx, Deps
    ctx = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    queue.accept_local({'id': 'one', 'from': 'sender', 'to': 'pmo', 'content': 'body',
                        'at': '2026-01-01T00:00:00+00:00'}, 'now')
    send_ack_once(queue, 'one', 'team', 'now', lambda: '01ARZ3NDEKTSV4RRFFQ69G5FAV')
    real_set_stage = queue.set_stage
    def fail_once(message_id, stage, status, data=None):
        if stage == 'ledger:ack':
            raise OSError('failed checkpoint')
        return real_set_stage(message_id, stage, status, data)
    monkeypatch.setattr(queue, 'set_stage', fail_once)
    with pytest.raises(OSError):
        record_ack_in_ledger(ctx, queue, 'one', kind='call')
    assert inbox.was_notified(ledger.load_state(ctx.state_dir), 'call', 'one')
    monkeypatch.setattr(queue, 'set_stage', real_set_stage)
    record_ack_in_ledger(ctx, queue, 'one', kind='call')
    record_ack_in_ledger(ctx, queue, 'one', kind='call')
    assert queue.get_stage('one', 'ledger:ack') == ('done', None)
    queue.close()


def test_unknown_notice_has_recovery_instructions_without_body(tmp_path):
    from pmo.receive_round import begin_ack, emit_events, recover_uncertain_actions
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    queue.accept_local({'id': 'one', 'from': 'sender', 'to': 'pmo', 'content': 'private',
                        'at': '2026-01-01T00:00:00+00:00'}, 'now')
    begin_ack(queue, 'one', 'team', 'time')
    assert recover_uncertain_actions(queue) == 1
    assert recover_uncertain_actions(queue) == 0
    out = []
    emit_events(queue, out.append)
    assert len(out) == 1
    assert all(part in out[0] for part in ('id=one', 'action=ack', 'channel=team', 'at=time',
                                             '停止自動重送', 'pmo inbox resolve', '無法確認就保留'))
    assert 'private' not in out[0]
    queue.close()


def test_guarded_round_serializes_processes_and_times_out(pmo_env, monkeypatch):
    import os
    import subprocess
    import sys
    from io import StringIO
    from _pmo_env import config_data, PMO_IDENTITY
    from pmo._lock import LockTimeout
    from pmo.config import parse
    from pmo.receive_round import guarded_round
    from pmo.runtime import Ctx, Deps
    monkeypatch.setenv('ANGAREION_IDENTITY', PMO_IDENTITY)
    ctx = Ctx(deps=Deps(angareion=pmo_env.ang), config=parse(config_data()), state_dir=pmo_env.state_dir,
              out=StringIO(), err=StringIO(), inp=StringIO())
    script = '''
import sys
from pathlib import Path
from pmo._lock import path_lock
with path_lock(Path(sys.argv[1]), timeout=1, secure=True):
    print('locked', flush=True)
    sys.stdin.readline()
'''
    child = subprocess.Popen([sys.executable, '-c', script, str(ctx.state_dir / 'receive-round.lock')],
                             env=os.environ.copy(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == 'locked'
        with pytest.raises(LockTimeout):
            guarded_round(ctx, lambda: pytest.fail('ran while locked'), timeout=0.03)
    finally:
        child.stdin.write('\n')
        child.stdin.flush()
        assert child.wait(timeout=10) == 0
    assert guarded_round(ctx, lambda: 'done', timeout=0.1) == 'done'


def test_local_ack_wrong_channel_cannot_stop_watchdog(pmo_env, tmp_path):
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import TEAM_KEY, TEAM_PM, config_data, seed_team_state
    from pmo import teammsg, teamstate
    from pmo.config import parse
    from pmo.receive_round import queued_messages
    from pmo.runtime import Ctx, Deps
    seed_team_state(pmo_env, ticket='demo#45', received_at='2026-11-28T12:00:00Z')
    context = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 11, 28, 12, 1, tzinfo=timezone.utc)),
                  config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    msg = {'id': 'one', 'from': TEAM_PM, 'to': 'demo-pm-m1', 'channel': 'other-channel',
           'content': '收到 demo#45', 'received_at': None, 'at': '2026-11-28T11:00:00+00:00'}
    queue.accept_local(msg, '2026-11-28T12:01:00+00:00')
    teammsg.process_team_messages(context, queued_messages(queue))
    state = teamstate.load_state(pmo_env.state_dir, TEAM_KEY)
    assert not state.get('ack_at') and not state.get('pm_active_at')
    queue.close()


def test_local_team_stages_persist_event_and_ack(pmo_env, tmp_path):
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import TEAM_CHANNEL, TEAM_KEY, TEAM_PM, config_data, seed_team_state
    from pmo import teamstate
    from pmo.config import parse
    from pmo.receive_round import emit_events, process_local_team, queued_messages
    from pmo.runtime import Ctx, Deps
    seed_team_state(pmo_env, ticket='demo#45', received_at='2026-11-28T12:00:00Z')
    ctx = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 11, 28, 12, 1, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    msg = {'id': 'one', 'from': TEAM_PM, 'to': 'demo-pm-m1', 'channel': TEAM_CHANNEL,
           'content': '收到 demo#45', 'received_at': None, 'at': '2026-11-28T11:00:00+00:00', 'urgency': 5}
    queue.accept_local(msg, '2026-11-28T12:01:00+00:00')
    local = queued_messages(queue)[0]
    assert process_local_team(ctx, queue, local)
    assert process_local_team(ctx, queue, local)
    state = teamstate.load_state(ctx.state_dir, TEAM_KEY)
    assert state['ack_at'] and state['pm_active_at'] == '2026-11-28T12:01:00+00:00'
    out = []
    emit_events(queue, out.append)
    assert len(out) == 2 and sum(line.startswith('[ack]') for line in out) == 1
    assert queue.get_stage('one', 'team:' + TEAM_KEY) == ('done', None)
    queue.close()


def test_local_team_lock_timeout_keeps_stage_for_retry(pmo_env, tmp_path, monkeypatch):
    from contextlib import contextmanager
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import TEAM_CHANNEL, TEAM_KEY, TEAM_PM, config_data, seed_team_state
    from pmo import teamstate
    from pmo._lock import LockTimeout
    from pmo.config import parse
    from pmo.receive_round import process_local_team, queued_messages
    from pmo.runtime import Ctx, Deps
    seed_team_state(pmo_env, ticket='demo#45', received_at='2026-11-28T12:00:00Z')
    ctx = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 11, 28, 12, 1, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    msg = {'id': 'one', 'from': TEAM_PM, 'to': 'demo-pm-m1', 'channel': TEAM_CHANNEL,
           'content': '收到 demo#45', 'at': '2026-11-28T11:00:00+00:00', 'urgency': 5}
    queue.accept_local(msg, '2026-11-28T12:01:00+00:00')
    local = queued_messages(queue)[0]
    original = teamstate.state_lock
    @contextmanager
    def blocked(*args, **kwargs):
        raise LockTimeout(tmp_path / 'team.lock', 0.1)
        yield
    monkeypatch.setattr(teamstate, 'state_lock', blocked)
    assert not process_local_team(ctx, queue, local, timeout=0.1)
    assert queue.get_stage('one', 'team:' + TEAM_KEY) is None
    assert not teamstate.load_state(ctx.state_dir, TEAM_KEY).get('ack_at')
    monkeypatch.setattr(teamstate, 'state_lock', original)
    assert process_local_team(ctx, queue, local, timeout=0.1)
    assert teamstate.load_state(ctx.state_dir, TEAM_KEY)['ack_at']
    queue.close()


def test_secretary_work_stages_and_replay_do_not_resend(pmo_env, tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import config_data, PMO_IDENTITY, SECRETARY_IDENTITY, DISPATCH_CHANNEL, ULID_1, VALID_WORK_BODY
    from pmo import ledger
    from pmo.config import parse
    from pmo.receive_round import emit_events, process_secretary_work, queued_messages
    from pmo.runtime import Ctx, Deps
    monkeypatch.setenv('ANGAREION_IDENTITY', PMO_IDENTITY)
    ctx = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())
    queue = ReceiveQueue(tmp_path / 'queue.db', PMO_IDENTITY)
    msg = {'id': ULID_1, 'from': SECRETARY_IDENTITY, 'to': PMO_IDENTITY, 'channel': DISPATCH_CHANNEL,
           'content': VALID_WORK_BODY, 'at': '2026-01-01T00:00:00+00:00', 'urgency': 5}
    queue.accept_local(msg, '2026-01-01T00:01:00+00:00')
    record = queued_messages(queue)[0]
    assert process_secretary_work(ctx, queue, record)
    assert process_secretary_work(ctx, queue, record)
    assert len(pmo_env.ang.sent) == 1
    assert ledger.load_state(ctx.state_dir)['items'][ULID_1]['ack_at']
    out = []
    emit_events(queue, out.append)
    assert len(out) == 2 and out[0].startswith('[secretary]') and out[1].startswith('[ack]')
    queue.close()


def test_existing_work_never_triggers_duplicate_ack(pmo_env, tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import config_data, PMO_IDENTITY, SECRETARY_IDENTITY, DISPATCH_CHANNEL, ULID_1, VALID_WORK_BODY
    from pmo import ledger
    from pmo.config import parse
    from pmo.receive_round import process_secretary_work, queued_messages
    from pmo.runtime import Ctx, Deps
    monkeypatch.setenv('ANGAREION_IDENTITY', PMO_IDENTITY)
    ctx = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())
    state = ledger.load_state(ctx.state_dir)
    state['items'][ULID_1] = {'id': ULID_1, 'received_at': '2026-01-01T00:00:00Z', 'title': 'manual'}
    ledger.save_state(ctx.state_dir, state, now=ctx.deps.now())
    queue = ReceiveQueue(tmp_path / 'queue.db', PMO_IDENTITY)
    queue.accept_local({'id': ULID_1, 'from': SECRETARY_IDENTITY, 'to': PMO_IDENTITY,
        'channel': DISPATCH_CHANNEL, 'content': VALID_WORK_BODY, 'at': '2026-01-01T00:00:00+00:00'}, 'now')
    assert process_secretary_work(ctx, queue, queued_messages(queue)[0])
    assert not pmo_env.ang.sent
    assert ledger.load_state(ctx.state_dir)['items'][ULID_1]['title'] == 'manual'
    queue.close()


def test_secretary_call_ack_replayed_without_duplicate_send(pmo_env, tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import config_data, PMO_IDENTITY, SECRETARY_IDENTITY, ULID_1
    from pmo import inbox, ledger
    from pmo.config import parse
    from pmo.receive_round import process_secretary_call, queued_messages
    from pmo.runtime import Ctx, Deps
    monkeypatch.setenv('ANGAREION_IDENTITY', PMO_IDENTITY)
    ctx = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())
    queue = ReceiveQueue(tmp_path / 'queue.db', PMO_IDENTITY)
    queue.accept_local({'id': ULID_1, 'from': SECRETARY_IDENTITY, 'to': PMO_IDENTITY,
        'channel': 'team-other', 'content': '請看看', 'at': '2026-01-01T00:00:00+00:00'}, 'now')
    record = queued_messages(queue)[0]
    assert process_secretary_call(ctx, queue, record)
    assert process_secretary_call(ctx, queue, record)
    assert len(pmo_env.ang.sent) == 1
    assert inbox.was_notified(ledger.load_state(ctx.state_dir), 'call', ULID_1)
    queue.close()


def test_group_handoff_persisted_before_stage_complete(pmo_env, tmp_path):
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import config_data, PMO_IDENTITY, SECRETARY_IDENTITY, DISPATCH_CHANNEL, ULID_1
    from pmo import tickstate
    from pmo.config import parse
    from pmo.receive_round import process_group_handoff, queued_messages
    from pmo.runtime import Ctx, Deps
    ctx = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())
    queue = ReceiveQueue(tmp_path / 'queue.db', PMO_IDENTITY)
    queue.accept_local({'id': ULID_1, 'from': SECRETARY_IDENTITY, 'to': PMO_IDENTITY,
        'channel': DISPATCH_CHANNEL, 'content': '# 建群請求：grp-demo', 'at': '2026-01-01T00:00:00+00:00'}, 'now')
    message = queued_messages(queue)[0]
    assert process_group_handoff(ctx, queue, message)
    state = tickstate.load_or_empty(tickstate.tick_path(ctx.state_dir))
    assert ULID_1 in state.handoffs and state.last_tick_at is None
    assert queue.get_stage(ULID_1, 'handoff') == ('done', None)
    assert process_group_handoff(ctx, queue, message)
    assert tickstate.load_or_empty(tickstate.tick_path(ctx.state_dir)) == state
    queue.close()


def test_process_queue_team_ack_then_no_replay(pmo_env, tmp_path):
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import TEAM_CHANNEL, TEAM_KEY, TEAM_PM, config_data, seed_team_state
    from pmo import teamstate
    from pmo.config import parse
    from pmo.receive_round import process_queue
    from pmo.runtime import Ctx, Deps
    seed_team_state(pmo_env, ticket='demo#45', received_at='2026-11-28T12:00:00Z')
    out = StringIO()
    ctx = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 11, 28, 12, 1, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=out, err=StringIO(), inp=StringIO())
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    queue.accept_local({'id': 'one', 'from': TEAM_PM, 'to': 'demo-pm-m1', 'channel': TEAM_CHANNEL,
        'content': '收到 demo#45', 'at': '2026-11-28T11:00:00+00:00', 'urgency': 5}, '2026-11-28T12:01:00+00:00')
    assert process_queue(ctx, queue)
    assert teamstate.load_state(ctx.state_dir, TEAM_KEY)['ack_at']
    first = out.getvalue()
    assert '[msg] id=one' in first and '[ack]' in first
    assert process_queue(ctx, queue)
    assert out.getvalue() == first
    queue.close()


def test_team_state_write_before_checkpoint_replays_events_without_double_ack(pmo_env, tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import TEAM_CHANNEL, TEAM_KEY, TEAM_PM, config_data, seed_team_state
    from pmo import teamstate
    from pmo.config import parse
    from pmo.receive_round import emit_events_for, process_local_team, queued_messages
    from pmo.runtime import Ctx, Deps
    seed_team_state(pmo_env, ticket='demo#45', received_at='2026-11-28T12:00:00Z')
    ctx = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 11, 28, 12, 1, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    queue.accept_local({'id': 'one', 'from': TEAM_PM, 'to': 'demo-pm-m1', 'channel': TEAM_CHANNEL,
        'content': '收到 demo#45', 'at': '2026-11-28T11:00:00+00:00', 'urgency': 5}, '2026-11-28T12:01:00+00:00')
    msg = queued_messages(queue)[0]
    original = queue.set_stage
    def fail_checkpoint(mid, stage, status, data=None):
        if stage == 'team:' + TEAM_KEY:
            raise OSError('checkpoint failed')
        return original(mid, stage, status, data)
    monkeypatch.setattr(queue, 'set_stage', fail_checkpoint)
    with pytest.raises(OSError):
        process_local_team(ctx, queue, msg)
    assert teamstate.load_state(ctx.state_dir, TEAM_KEY)['ack_at']
    monkeypatch.setattr(queue, 'set_stage', original)
    assert process_local_team(ctx, queue, msg)
    lines = []
    emit_events_for(queue, lines.append, 'one')
    assert len(lines) == 2 and sum(line.startswith('[ack]') for line in lines) == 1
    queue.close()


def test_durable_round_actual_cli_delivers_once(snapshot_world):
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import config_data
    from pmo.config import parse
    from pmo.receive_round import run_receive_round
    from pmo.runtime import Ctx, Deps
    identity, tmp_path, _ = snapshot_world
    state = tmp_path / 'pmo-state'
    out = StringIO()
    ctx = Ctx(deps=Deps(angareion=adapters.Angareion(), now=lambda: datetime(2026, 1, 2, tzinfo=timezone.utc)),
              config=parse(config_data(pmo_identity=identity)), state_dir=state, out=out, err=StringIO(), inp=StringIO())
    events = run_receive_round(ctx)
    assert len(events) == 1 and '01ARZ3NDEKTSV4RRFFQ69G5FAV' in events[0]
    assert out.getvalue().count('[msg]') == 1
    assert run_receive_round(ctx) == []
    assert out.getvalue().count('[msg]') == 1


def test_original_cursor_blocks_ready_until_migrated(snapshot_world):
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import config_data
    from pmo.config import parse
    from pmo.ports import PortError
    from pmo.receive_round import run_receive_round
    from pmo.runtime import Ctx, Deps
    identity, tmp_path, _ = snapshot_world
    old = tmp_path / 'legacy'
    old.mkdir()
    old_cursor = old / ('cursor-' + identity + '.json')
    old_cursor.write_bytes(b'{}')
    state = tmp_path / 'pmo-state'
    ctx = Ctx(deps=Deps(angareion=adapters.Angareion(), now=lambda: datetime(2026, 1, 2, tzinfo=timezone.utc)),
              config=parse(config_data(pmo_identity=identity)), state_dir=state, out=StringIO(), err=StringIO(), inp=StringIO())
    with pytest.raises(PortError, match='舊游標'):
        run_receive_round(ctx)
    assert (state / ('cursor-' + identity + '.backup')).read_bytes() == b'{}'
    assert old_cursor.exists()
    assert not (Path.home() / '.local/state/aicomm/spool' / identity / 'ready.json').exists()


def test_durable_round_local_ack_processed_before_watchdog(snapshot_world, pmo_env):
    from dataclasses import replace
    from datetime import datetime, timezone
    from io import StringIO
    from _aicomm_fakes import make_message, put_local
    from _pmo_env import TEAM_CHANNEL, TEAM_KEY, TEAM_PM, config_data, seed_team_state
    from pmo import teamstate, tick, tickstate
    from pmo.config import parse
    from pmo.receive_round import run_receive_round
    from pmo.runtime import Ctx, Deps
    identity, tmp_path, _ = snapshot_world
    state = pmo_env.state_dir
    seed_team_state(pmo_env, ticket='demo#45', received_at='2026-01-01T00:00:00Z')
    out = StringIO()
    ctx = Ctx(deps=Deps(angareion=adapters.Angareion(), now=lambda: datetime(2026, 1, 2, tzinfo=timezone.utc)),
              config=parse(config_data(pmo_identity=identity)), state_dir=state, out=out, err=StringIO(), inp=StringIO())
    from pmo.spool_reader import spool_root
    root = Path(spool_root())
    msg = make_message(identity=TEAM_PM, to=identity, channel=TEAM_CHANNEL, content='收到 demo#45')
    put_local(root, identity, msg)
    events = run_receive_round(ctx)
    assert any(line.startswith('[ack]') for line in events)
    assert teamstate.load_state(state, TEAM_KEY)['ack_at']
    run = tick.TickRun(ctx, datetime(2026, 1, 2, tzinfo=timezone.utc), tickstate.TickState())
    team = replace(ctx.config.teams[0], sidecar='worker')
    tick._watchdog_for(run, team)
    assert not any('watchdog' in line for line in run.events)


def test_durable_round_local_secretary_work_sends_once(pmo_env, monkeypatch):
    from datetime import datetime, timezone
    from io import StringIO
    from _aicomm_fakes import make_message, put_local
    from _pmo_env import config_data, PMO_IDENTITY, SECRETARY_IDENTITY, DISPATCH_CHANNEL, ULID_1, VALID_WORK_BODY
    from pmo import ledger
    from pmo.config import parse
    from pmo.fakes import FakeAngareion
    from pmo.receive_round import run_receive_round
    from pmo.runtime import Ctx, Deps
    from pmo.spool_reader import spool_root
    class OfflinePort(FakeAngareion):
        def read_snapshot(self, state_dir):
            return []
    monkeypatch.setenv('ANGAREION_IDENTITY', PMO_IDENTITY)
    port = OfflinePort()
    out = StringIO()
    ctx = Ctx(deps=Deps(angareion=port, now=lambda: datetime(2026, 1, 2, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=out, err=StringIO(), inp=StringIO())
    msg = make_message(identity=SECRETARY_IDENTITY, to=PMO_IDENTITY, channel=DISPATCH_CHANNEL,
                       content=VALID_WORK_BODY, message_id=ULID_1)
    put_local(Path(spool_root()), PMO_IDENTITY, msg)
    assert any(line.startswith('[ack]') for line in run_receive_round(ctx))
    assert len(port.sent) == 1 and ledger.load_state(ctx.state_dir)['items'][ULID_1]['ack_at']
    assert run_receive_round(ctx) == [] and len(port.sent) == 1


@pytest.mark.parametrize('observed,expected', [
    ('2026-11-28T11:59:59+00:00', False),
    ('2026-11-28T12:00:00+00:00', False),
    ('2026-11-28T12:00:01+00:00', True),
])
def test_local_team_activity_observation_boundaries(pmo_env, tmp_path, observed, expected):
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import TEAM_CHANNEL, TEAM_KEY, TEAM_PM, config_data, seed_team_state
    from pmo import teamstate
    from pmo.config import parse
    from pmo.receive_round import process_local_team, queued_messages
    from pmo.runtime import Ctx, Deps
    seed_team_state(pmo_env, ticket='demo#45', received_at='2026-11-28T12:00:00Z')
    ctx = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 11, 28, 12, 1, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    queue.accept_local({'id': 'one', 'from': TEAM_PM, 'to': 'demo-pm-m1', 'channel': TEAM_CHANNEL,
        'content': '進度', 'at': '2026-11-27T00:00:00+00:00', 'urgency': 5}, observed)
    assert process_local_team(ctx, queue, queued_messages(queue)[0])
    state = teamstate.load_state(ctx.state_dir, TEAM_KEY)
    assert bool(state.get('pm_active_at')) is expected
    if expected:
        assert state['pm_active_at'] == observed
    queue.close()


def test_durable_round_remote_failure_still_processes_local_ack(pmo_env, monkeypatch):
    from datetime import datetime, timezone
    from io import StringIO
    from _aicomm_fakes import make_message, put_local
    from _pmo_env import TEAM_CHANNEL, TEAM_KEY, TEAM_PM, PMO_IDENTITY, config_data, seed_team_state
    from pmo import teamstate
    from pmo.config import parse
    from pmo.fakes import FakeAngareion
    from pmo.ports import PortError
    from pmo.receive_round import run_receive_round
    from pmo.runtime import Ctx, Deps
    from pmo.spool_reader import spool_root
    class FailingPort(FakeAngareion):
        def read_snapshot(self, state_dir):
            raise PortError('offline')
    monkeypatch.setenv('ANGAREION_IDENTITY', PMO_IDENTITY)
    seed_team_state(pmo_env, ticket='demo#45', received_at='2026-01-01T00:00:00Z')
    err = StringIO()
    ctx = Ctx(deps=Deps(angareion=FailingPort(), now=lambda: datetime(2026, 1, 2, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=err, inp=StringIO())
    msg = make_message(identity=TEAM_PM, to=PMO_IDENTITY, channel=TEAM_CHANNEL, content='收到 demo#45')
    put_local(Path(spool_root()), PMO_IDENTITY, msg)
    assert any(line.startswith('[ack]') for line in run_receive_round(ctx))
    assert teamstate.load_state(ctx.state_dir, TEAM_KEY)['ack_at']
    assert '[warn] angareion read' in err.getvalue()


def test_secretary_stage_failure_does_not_skip_team_stage(pmo_env, tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import TEAM_CHANNEL, TEAM_KEY, TEAM_PM, config_data, seed_team_state
    from pmo import inbox, receive_round, teamstate
    from pmo.config import parse
    from pmo.runtime import Ctx, Deps
    seed_team_state(pmo_env, ticket='demo#45', received_at='2026-11-28T12:00:00Z')
    ctx = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 11, 28, 12, 1, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    queue.accept_local({'id': 'one', 'from': TEAM_PM, 'to': 'demo-pm-m1', 'channel': TEAM_CHANNEL,
        'content': '收到 demo#45', 'at': '2026-11-28T11:00:00+00:00', 'urgency': 5}, '2026-11-28T12:01:00+00:00')
    monkeypatch.setattr(inbox, 'is_call', lambda *args: (_ for _ in ()).throw(OSError('failure')))
    assert not receive_round.process_queue(ctx, queue)
    assert teamstate.load_state(ctx.state_dir, TEAM_KEY)['ack_at']
    assert queue.get_stage('one', 'done') is None
    queue.close()


def test_fake_port_replays_snapshot_after_uncommitted_batch(tmp_path, monkeypatch):
    from pmo.fakes import FakeAngareion
    from pmo.ports import Message
    monkeypatch.setenv('ANGAREION_IDENTITY', 'demo-pm-t1')
    msg = Message(message_id='01ARZ3NDEKTSV4RRFFQ69G5FAV', sender='demo-impl-t1-1',
                  to='demo-pm-t1', channel='team', received_at='2026-01-01T00:00:00Z', body='body')
    port = FakeAngareion([msg])
    queue = ReceiveQueue(tmp_path / 'queue.db', 'demo-pm-t1')
    queue.initialize_cursor(None)
    original = queue.accept_remote
    monkeypatch.setattr(queue, 'accept_remote', lambda *a: (_ for _ in ()).throw(OSError('failed commit')))
    with pytest.raises(OSError):
        receive_remote_batch(queue, port, 'demo-pm-t1', 'now', work_parent=tmp_path)
    assert queue.cursor() is None
    monkeypatch.setattr(queue, 'accept_remote', original)
    assert receive_remote_batch(queue, port, 'demo-pm-t1', 'later', work_parent=tmp_path) == 1
    assert queue.db.execute('SELECT id FROM messages').fetchall() == [(msg.message_id,)]
    assert receive_remote_batch(queue, port, 'demo-pm-t1', 'later', work_parent=tmp_path) == 0
    queue.close()


def test_tick_reads_local_ack_before_watchdog(pmo_env):
    from datetime import datetime, timezone
    from _aicomm_fakes import make_message, put_local
    from _pmo_env import TEAM_CHANNEL, TEAM_KEY, TEAM_PM, PMO_IDENTITY, fixed_now, run_cli, seed_team_state
    from pmo import teamstate
    from pmo.fakes import FakeAngareion, FakeSidecar, FakeSidecars
    from pmo.runtime import Deps
    from pmo.spool_reader import spool_root

    seed_team_state(pmo_env, ticket='demo#45', received_at='2026-01-01T00:00:00Z')
    put_local(Path(spool_root()), PMO_IDENTITY, make_message(
        identity=TEAM_PM, to=PMO_IDENTITY, channel=TEAM_CHANNEL, content='收到 demo#45'))
    sidecar = FakeSidecar()
    deps = Deps(angareion=FakeAngareion(), sidecar_for=FakeSidecars({}, default=sidecar),
                now=fixed_now(datetime(2026, 1, 2, tzinfo=timezone.utc)))
    rc, out, err = run_cli(['tick'], pmo_env, deps=deps, identity=PMO_IDENTITY)
    assert rc == 0, err
    assert '[ack]' in out
    assert teamstate.load_state(pmo_env.state_dir, TEAM_KEY)['ack_at']
    assert not sidecar.pokes


def test_inbox_then_tick_does_not_repeat_local_ack(pmo_env):
    from datetime import datetime, timezone
    from _aicomm_fakes import make_message, put_local
    from _pmo_env import TEAM_CHANNEL, TEAM_KEY, TEAM_PM, PMO_IDENTITY, fixed_now, run_cli, seed_team_state
    from pmo import teamstate
    from pmo.fakes import FakeAngareion, FakeSidecar, FakeSidecars
    from pmo.runtime import Deps
    from pmo.spool_reader import spool_root

    seed_team_state(pmo_env, ticket='demo#45', received_at='2026-01-01T00:00:00Z')
    put_local(Path(spool_root()), PMO_IDENTITY, make_message(
        identity=TEAM_PM, to=PMO_IDENTITY, channel=TEAM_CHANNEL, content='收到 demo#45'))
    sidecar = FakeSidecar()
    deps = Deps(angareion=FakeAngareion(), sidecar_for=FakeSidecars({}, default=sidecar),
                now=fixed_now(datetime(2026, 1, 2, tzinfo=timezone.utc)))
    rc, out, err = run_cli(['inbox', 'read'], pmo_env, deps=deps, identity=PMO_IDENTITY)
    assert rc == 0, err
    assert '[ack]' in out
    assert teamstate.load_state(pmo_env.state_dir, TEAM_KEY)['ack_at']
    rc, out, err = run_cli(['tick'], pmo_env, deps=deps, identity=PMO_IDENTITY)
    assert rc == 0, err
    assert '[ack]' not in out
    assert not sidecar.pokes


def test_invalid_remote_snapshot_preserves_cursor_and_processes_local(pmo_env, monkeypatch):
    from datetime import datetime, timezone
    from io import StringIO
    from _aicomm_fakes import make_message, put_local
    from _pmo_env import TEAM_CHANNEL, TEAM_KEY, TEAM_PM, PMO_IDENTITY, config_data, seed_team_state
    from pmo import teamstate
    from pmo.config import parse
    from pmo.fakes import FakeAngareion
    from pmo.receive_round import run_receive_round
    from pmo.runtime import Ctx, Deps
    from pmo.spool_reader import spool_root

    class BrokenSnapshot(FakeAngareion):
        def read_snapshot(self, directory):
            Path(directory, f'cursor-{PMO_IDENTITY}.json').write_text('{')
            return []

    monkeypatch.setenv('ANGAREION_IDENTITY', PMO_IDENTITY)
    seed_team_state(pmo_env, ticket='demo#45', received_at='2026-01-01T00:00:00Z')
    put_local(Path(spool_root()), PMO_IDENTITY, make_message(
        identity=TEAM_PM, to=PMO_IDENTITY, channel=TEAM_CHANNEL, content='收到 demo#45'))
    err = StringIO()
    ctx = Ctx(deps=Deps(angareion=BrokenSnapshot(), now=lambda: datetime(2026, 1, 2, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=err, inp=StringIO())
    assert any(line.startswith('[ack]') for line in run_receive_round(ctx))
    assert teamstate.load_state(ctx.state_dir, TEAM_KEY)['ack_at']
    assert '游標快照無效' in err.getvalue()
    queue = ReceiveQueue(ctx.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    assert queue.cursor() is None
    queue.close()


def test_killed_reader_workdir_is_cleaned_next_round(tmp_path):
    import os
    import subprocess
    import sys
    db = tmp_path / 'queue.db'
    queue = ReceiveQueue(db, 'demo-pm-t1')
    queue.initialize_cursor(None)
    queue.close()
    script = '''
import sys, time
from pathlib import Path
from pmo.receive_queue import ReceiveQueue
from pmo.receive_round import receive_remote_batch
class PausedPort:
    def read_snapshot(self, directory):
        Path(directory, 'cursor-demo-pm-t1.json').write_text('{}')
        print('ready', flush=True)
        while True:
            time.sleep(1)
queue = ReceiveQueue(Path(sys.argv[1]), 'demo-pm-t1')
receive_remote_batch(queue, PausedPort(), 'demo-pm-t1', 'now', work_parent=Path(sys.argv[2]))
'''
    proc = subprocess.Popen([sys.executable, '-c', script, str(db), str(tmp_path)],
                            stdout=subprocess.PIPE, text=True, env=os.environ.copy())
    try:
        assert proc.stdout.readline().strip() == 'ready'
        assert len(list(tmp_path.glob('receive-demo-pm-t1-*'))) == 1
    finally:
        proc.kill()
        proc.wait(timeout=10)
        proc.stdout.close()
    queue = ReceiveQueue(db, 'demo-pm-t1')
    assert queue.cursor() is None
    # An empty read commits its own snapshot and removes the abandoned copy.
    class EmptyPort:
        def read_snapshot(self, directory):
            return []
    assert receive_remote_batch(queue, EmptyPort(), 'demo-pm-t1', 'later', work_parent=tmp_path) == 0
    assert not list(tmp_path.glob('receive-demo-pm-t1-*'))
    assert queue.cursor() is None
    queue.close()


def test_definite_send_failure_retries_but_ambiguous_failure_does_not(tmp_path):
    from pmo.ports import PortError, SendNotStarted
    from pmo.receive_round import send_ack_once
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    for mid in ('definite', 'ambiguous'):
        queue.accept_local({'id': mid, 'from': 'sender', 'to': 'pmo', 'content': 'body',
                            'at': '2026-01-01T00:00:00+00:00'}, 'now')
    def fail_definite():
        raise SendNotStarted('no child')
    with pytest.raises(SendNotStarted):
        send_ack_once(queue, 'definite', 'team', 'now', fail_definite)
    assert queue.get_stage('definite', 'ack') is None
    assert send_ack_once(queue, 'definite', 'team', 'later', lambda: 'outgoing') == 'outgoing'
    def fail_ambiguous():
        raise PortError('child failed without send outcome')
    with pytest.raises(PortError):
        send_ack_once(queue, 'ambiguous', 'team', 'now', fail_ambiguous)
    assert queue.get_stage('ambiguous', 'ack')[0] == 'unknown'
    assert send_ack_once(queue, 'ambiguous', 'team', 'later', lambda: pytest.fail('resent')) is None
    queue.close()


@pytest.mark.parametrize('command', [['inbox', 'read'], ['tick']])
def test_corrupt_queue_stops_before_ready_or_watchdog(pmo_env, command):
    from _pmo_env import PMO_IDENTITY, run_cli
    from pmo.fakes import FakeAngareion, FakeSidecar, FakeSidecars
    from pmo.runtime import Deps
    from pmo.spool_reader import spool_root
    queue_path = pmo_env.state_dir / 'receive-queue.sqlite'
    queue_path.parent.mkdir(parents=True, exist_ok=True)
    queue_path.write_bytes(b'not a sqlite database')
    sidecar = FakeSidecar()
    deps = Deps(angareion=FakeAngareion(), sidecar_for=FakeSidecars({}, default=sidecar))
    rc, out, err = run_cli(command, pmo_env, deps=deps, identity=PMO_IDENTITY)
    assert rc == 2
    assert '收信佇列不可用' in out + err
    assert queue_path.read_bytes() == b'not a sqlite database'
    assert not (Path(spool_root()) / PMO_IDENTITY / 'ready.json').exists()
    assert not sidecar.pokes


@pytest.mark.parametrize('sender_ok,channel_ok,body,closed,observed,expected', [
    (True, True, '收到 demo#45', False, '2026-11-28T11:59:59+00:00', True),
    (True, True, '收到 demo#45', False, '2026-11-28T12:00:00+00:00', True),
    (True, True, '收到 demo#45', False, '2026-11-28T12:00:01+00:00', True),
    (False, True, '收到 demo#45', False, '2026-11-28T12:00:01+00:00', False),
    (True, False, '收到 demo#45', False, '2026-11-28T12:00:01+00:00', False),
    (True, True, '收到 demo#46', False, '2026-11-28T12:00:01+00:00', False),
    (True, True, '收到 demo#45', True, '2026-11-28T12:00:01+00:00', False),
])
def test_local_ack_ticket_sender_channel_closed_and_time_boundaries(
        pmo_env, tmp_path, sender_ok, channel_ok, body, closed, observed, expected):
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import TEAM_CHANNEL, TEAM_KEY, TEAM_PM, config_data, seed_team_state
    from pmo import teamstate
    from pmo.config import parse
    from pmo.receive_round import process_local_team, queued_messages
    from pmo.runtime import Ctx, Deps
    seed_team_state(pmo_env, ticket='demo#45', closed=closed, received_at='2026-11-28T12:00:00Z')
    ctx = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 11, 28, 12, 1, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    queue.accept_local({'id': 'one', 'from': TEAM_PM if sender_ok else 'other-pm-m1',
        'to': 'demo-pm-m1', 'channel': TEAM_CHANNEL if channel_ok else 'other',
        'content': body, 'at': '2026-11-27T00:00:00+00:00', 'urgency': 5}, observed)
    assert process_local_team(ctx, queue, queued_messages(queue)[0])
    assert bool(teamstate.load_state(ctx.state_dir, TEAM_KEY).get('ack_at')) is expected
    queue.close()


@pytest.mark.parametrize('failure', ['root_mode', 'bad_state', 'lock'])
def test_spool_failure_variants_preserve_remote_and_recover(snapshot_world, failure):
    import os
    from pmo import spool_reader
    from pmo.receive_round import collect_sources
    identity, tmp_path, _ = snapshot_world
    root = tmp_path / 'fault-spool'
    local = spool_reader.ensure_reader(str(root), identity, configured_identity=identity)
    queue = ReceiveQueue(tmp_path / 'queue.db', identity)
    queue.initialize_cursor(None)
    logs = []
    lock = None
    if failure == 'root_mode':
        os.chmod(root, 0o755)
    elif failure == 'bad_state':
        state_path = Path(local.base) / 'read.json'
        state_path.write_text('{bad')
        os.chmod(state_path, 0o600)
    else:
        lock = local.open_lock(blocking=True, timeout=0.1)
        lock.__enter__()
    try:
        assert collect_sources(queue, adapters.Angareion(), identity, '2026-01-02T00:00:00+00:00',
            work_parent=tmp_path, spool_root=str(root), log=logs.append, timeout=0.05) == 1
        assert queue.pending_markers() == ['01ARZ3NDEKTSV4RRFFQ69G5FAV']
        assert len(queue.db.execute('SELECT id FROM messages').fetchall()) == 1
        assert any('[warn]' in line for line in logs)
    finally:
        if failure == 'root_mode':
            os.chmod(root, 0o700)
        elif failure == 'bad_state':
            state_path.unlink()
        else:
            lock.__exit__(None, None, None)
    assert collect_sources(queue, adapters.Angareion(), identity, '2026-01-03T00:00:00+00:00',
        work_parent=tmp_path, spool_root=str(root), log=logs.append, timeout=0.05) == 0
    assert queue.pending_markers() == []
    assert len(queue.db.execute('SELECT id FROM messages').fetchall()) == 1
    queue.close()


def test_ack_sent_but_result_checkpoint_fails_is_unknown(tmp_path, monkeypatch):
    from pmo import receive_round
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    queue.accept_local({'id': 'one', 'from': 'sender', 'to': 'pmo', 'content': 'body',
                        'at': '2026-01-01T00:00:00+00:00'}, 'now')
    sent = []
    def deliver():
        sent.append('effect')
        return '01ARZ3NDEKTSV4RRFFQ69G5FAV'
    def fail_checkpoint(*args):
        raise OSError('result write failed')
    monkeypatch.setattr(receive_round, 'finish_ack', fail_checkpoint)
    with pytest.raises(OSError):
        receive_round.send_ack_once(queue, 'one', 'team', 'now', deliver)
    queue.close()
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    assert queue.get_stage('one', 'ack')[0] == 'unknown'
    assert receive_round.send_ack_once(queue, 'one', 'team', 'later', deliver) is None
    assert sent == ['effect']
    queue.close()


@pytest.mark.parametrize('boundary', ['before_marker', 'after_marker'])
def test_child_death_after_remote_commit_before_marker_recovers(snapshot_world, boundary):
    import os
    import subprocess
    import sys
    from pmo.receive_round import collect_sources
    identity, tmp_path, _ = snapshot_world
    db, root = tmp_path / 'queue.db', tmp_path / 'spool'
    queue = ReceiveQueue(db, identity)
    queue.initialize_cursor(None)
    queue.close()
    fake = Path(__file__).resolve().parents[1] / 'fakes/fake_angareion.py'
    script = '''
import os, sys
from pathlib import Path
from pmo import adapters, spool_reader
from pmo.receive_queue import ReceiveQueue
from pmo.receive_round import collect_sources
adapters.ANGAREION_COMMAND = sys.argv[3]
queue = ReceiveQueue(Path(sys.argv[1]), 'demo-pm-t1')
if sys.argv[5] == 'before_marker':
    spool_reader.Reader.mark_delivered = lambda *args, **kwargs: os._exit(26)
else:
    queue.mark_recorded = lambda *args, **kwargs: os._exit(34)
collect_sources(queue, adapters.Angareion(), 'demo-pm-t1', '2026-01-02T00:00:00+00:00',
                work_parent=Path(sys.argv[2]), spool_root=sys.argv[4], log=print)
'''
    child = subprocess.run([sys.executable, '-c', script, str(db), str(tmp_path), str(fake), str(root), boundary],
                           env=os.environ.copy(), timeout=30)
    assert child.returncode == (26 if boundary == 'before_marker' else 34)
    queue = ReceiveQueue(db, identity)
    assert queue.cursor() is not None
    assert queue.pending_markers() == ['01ARZ3NDEKTSV4RRFFQ69G5FAV']
    from pmo import spool_reader
    local = spool_reader.ensure_reader(str(root), identity, configured_identity=identity)
    assert ('01ARZ3NDEKTSV4RRFFQ69G5FAV' in local.load_state()) == (boundary == 'after_marker')
    assert queue.db.execute('SELECT count(*) FROM messages').fetchone() == (1,)
    assert collect_sources(queue, adapters.Angareion(), identity, '2026-01-03T00:00:00+00:00',
        work_parent=tmp_path, spool_root=str(root), log=lambda line: None) == 0
    assert queue.pending_markers() == []
    assert queue.db.execute('SELECT count(*) FROM messages').fetchone() == (1,)
    queue.close()


def test_child_death_after_team_state_before_checkpoint_recovers(pmo_env, tmp_path):
    import os
    import subprocess
    import sys
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import TEAM_CHANNEL, TEAM_KEY, TEAM_PM, config_data, seed_team_state
    from pmo import teamstate
    from pmo.config import parse
    from pmo.receive_round import emit_events_for, process_local_team, queued_messages
    from pmo.runtime import Ctx, Deps
    seed_team_state(pmo_env, ticket='demo#45', received_at='2026-11-28T12:00:00Z')
    config_file, db = tmp_path / 'config.json', tmp_path / 'queue.db'
    config_file.write_text(json.dumps(config_data()))
    queue = ReceiveQueue(db, 'pmo')
    queue.accept_local({'id': 'one', 'from': TEAM_PM, 'to': 'demo-pm-m1', 'channel': TEAM_CHANNEL,
                        'content': '收到 demo#45', 'at': '2026-11-28T11:00:00+00:00', 'urgency': 5},
                       '2026-11-28T12:01:00+00:00')
    queue.close()
    script = '''
import json, os, sys
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from pmo import teamstate
from pmo.config import parse
from pmo.fakes import FakeAngareion
from pmo.receive_queue import ReceiveQueue
from pmo.receive_round import process_local_team, queued_messages
from pmo.runtime import Ctx, Deps
ctx = Ctx(deps=Deps(angareion=FakeAngareion(), now=lambda: datetime(2026, 11, 28, 12, 1, tzinfo=timezone.utc)),
          config=parse(json.loads(Path(sys.argv[1]).read_text())), state_dir=Path(sys.argv[2]),
          out=StringIO(), err=StringIO(), inp=StringIO())
queue = ReceiveQueue(Path(sys.argv[3]), 'pmo')
save = teamstate.save_state
def crash(*args, **kwargs):
    save(*args, **kwargs)
    os._exit(27)
teamstate.save_state = crash
process_local_team(ctx, queue, queued_messages(queue)[0])
'''
    child = subprocess.run([sys.executable, '-c', script, str(config_file), str(pmo_env.state_dir), str(db)],
                           env=os.environ.copy(), timeout=30)
    assert child.returncode == 27
    assert teamstate.load_state(pmo_env.state_dir, TEAM_KEY)['ack_at']
    queue = ReceiveQueue(db, 'pmo')
    assert queue.get_stage('one', 'team:' + TEAM_KEY) is None
    ctx = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 11, 28, 12, 2, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())
    assert process_local_team(ctx, queue, queued_messages(queue)[0])
    events = []
    emit_events_for(queue, events.append, 'one')
    assert sum(line.startswith('[ack]') for line in events) == 1
    assert queue.get_stage('one', 'team:' + TEAM_KEY) == ('done', None)
    queue.close()


def test_child_death_after_ack_ledger_before_checkpoint_recovers(pmo_env, tmp_path):
    import os
    import subprocess
    import sys
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import config_data
    from pmo import inbox, ledger
    from pmo.config import parse
    from pmo.receive_round import record_ack_in_ledger
    from pmo.runtime import Ctx, Deps
    db, config_file = tmp_path / 'queue.db', tmp_path / 'config.json'
    config_file.write_text(json.dumps(config_data()))
    queue = ReceiveQueue(db, 'pmo')
    queue.accept_local({'id': 'one', 'from': 'sender', 'to': 'pmo', 'content': 'body',
                        'at': '2026-01-01T00:00:00+00:00'}, 'now')
    queue.set_stage('one', 'ack', 'sent', {'outgoing_id': '01ARZ3NDEKTSV4RRFFQ69G5FAV'})
    queue.close()
    script = '''
import json, os, sys
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from pmo.config import parse
from pmo.fakes import FakeAngareion
from pmo.receive_queue import ReceiveQueue
from pmo.receive_round import record_ack_in_ledger
from pmo.runtime import Ctx, Deps
ctx = Ctx(deps=Deps(angareion=FakeAngareion(), now=lambda: datetime(2026, 1, 2, tzinfo=timezone.utc)),
          config=parse(json.loads(Path(sys.argv[1]).read_text())), state_dir=Path(sys.argv[2]),
          out=StringIO(), err=StringIO(), inp=StringIO())
queue = ReceiveQueue(Path(sys.argv[3]), 'pmo')
save = queue.set_stage
def crash(mid, stage, status, data=None):
    if stage == 'ledger:ack':
        os._exit(28)
    return save(mid, stage, status, data)
queue.set_stage = crash
record_ack_in_ledger(ctx, queue, 'one', kind='call')
'''
    child = subprocess.run([sys.executable, '-c', script, str(config_file), str(pmo_env.state_dir), str(db)],
                           env=os.environ.copy(), timeout=30)
    assert child.returncode == 28
    assert inbox.was_notified(ledger.load_state(pmo_env.state_dir), 'call', 'one')
    queue = ReceiveQueue(db, 'pmo')
    assert queue.get_stage('one', 'ledger:ack') is None
    ctx = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 1, 3, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())
    record_ack_in_ledger(ctx, queue, 'one', kind='call')
    assert queue.get_stage('one', 'ledger:ack') == ('done', None)
    assert pmo_env.sends() == []
    queue.close()


def test_child_death_after_ack_result_before_ledger_does_not_resend(tmp_path):
    import os
    import subprocess
    import sys
    from pmo.receive_round import send_ack_once
    db, receipt = tmp_path / 'queue.db', tmp_path / 'sent'
    queue = ReceiveQueue(db, 'pmo')
    queue.accept_local({'id': 'one', 'from': 'sender', 'to': 'pmo', 'content': 'body',
                        'at': '2026-01-01T00:00:00+00:00'}, 'now')
    queue.close()
    script = '''
import os, sys
from pathlib import Path
from pmo import receive_round
from pmo.receive_queue import ReceiveQueue
queue = ReceiveQueue(Path(sys.argv[1]), 'pmo')
finish = receive_round.finish_ack
def crash(*args):
    finish(*args)
    os._exit(29)
receive_round.finish_ack = crash
def send():
    Path(sys.argv[2]).write_text('sent')
    return '01ARZ3NDEKTSV4RRFFQ69G5FAV'
receive_round.send_ack_once(queue, 'one', 'team', 'now', send)
'''
    child = subprocess.run([sys.executable, '-c', script, str(db), str(receipt)],
                           env=os.environ.copy(), timeout=30)
    assert child.returncode == 29 and receipt.read_text() == 'sent'
    queue = ReceiveQueue(db, 'pmo')
    assert queue.get_stage('one', 'ack')[0] == 'sent'
    assert send_ack_once(queue, 'one', 'team', 'later', lambda: pytest.fail('resent')) == '01ARZ3NDEKTSV4RRFFQ69G5FAV'
    queue.close()


def test_spool_unavailable_round_outputs_remote_and_later_repairs(snapshot_world, monkeypatch):
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import config_data
    from pmo import spool_reader
    from pmo.config import parse
    from pmo.receive_round import run_receive_round
    from pmo.runtime import Ctx, Deps
    identity, tmp_path, _ = snapshot_world
    root = tmp_path / 'spool'
    output, errors = StringIO(), StringIO()
    ctx = Ctx(deps=Deps(angareion=adapters.Angareion(), now=lambda: datetime(2026, 1, 2, tzinfo=timezone.utc)),
              config=parse(config_data(pmo_identity=identity)), state_dir=tmp_path / 'pmo-state',
              out=output, err=errors, inp=StringIO())
    monkeypatch.setattr(spool_reader, 'spool_root', lambda: None)
    events = run_receive_round(ctx)
    assert sum('[msg]' in event for event in events) == 1
    assert '01ARZ3NDEKTSV4RRFFQ69G5FAV' in output.getvalue()
    assert '[warn] spool 不可用' in errors.getvalue()
    queue = ReceiveQueue(ctx.state_dir / 'receive-queue.sqlite', identity)
    assert queue.pending_markers() == ['01ARZ3NDEKTSV4RRFFQ69G5FAV']
    queue.close()
    monkeypatch.setattr(spool_reader, 'spool_root', lambda: str(root))
    assert run_receive_round(ctx) == []
    assert output.getvalue().count('[msg]') == 1
    queue = ReceiveQueue(ctx.state_dir / 'receive-queue.sqlite', identity)
    assert queue.pending_markers() == []
    queue.close()


def test_child_death_after_handoff_write_before_checkpoint_recovers(pmo_env, tmp_path):
    import os
    import subprocess
    import sys
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import config_data, PMO_IDENTITY, SECRETARY_IDENTITY, DISPATCH_CHANNEL, ULID_1
    from pmo import tickstate
    from pmo.config import parse
    from pmo.receive_round import process_group_handoff, queued_messages
    from pmo.runtime import Ctx, Deps
    db, config_file = tmp_path / 'queue.db', tmp_path / 'config.json'
    config_file.write_text(json.dumps(config_data()))
    queue = ReceiveQueue(db, PMO_IDENTITY)
    queue.accept_local({'id': ULID_1, 'from': SECRETARY_IDENTITY, 'to': PMO_IDENTITY,
        'channel': DISPATCH_CHANNEL, 'content': '# 建群請求：grp-demo', 'at': '2026-01-01T00:00:00+00:00'}, 'now')
    queue.close()
    script = '''
import json, os, sys
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from pmo import tickstate
from pmo.config import parse
from pmo.fakes import FakeAngareion
from pmo.receive_queue import ReceiveQueue
from pmo.receive_round import process_group_handoff, queued_messages
from pmo.runtime import Ctx, Deps
ctx = Ctx(deps=Deps(angareion=FakeAngareion(), now=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)),
          config=parse(json.loads(Path(sys.argv[1]).read_text())), state_dir=Path(sys.argv[2]),
          out=StringIO(), err=StringIO(), inp=StringIO())
queue = ReceiveQueue(Path(sys.argv[3]), sys.argv[4])
save = tickstate.save
def crash(*args, **kwargs):
    save(*args, **kwargs)
    os._exit(30)
tickstate.save = crash
process_group_handoff(ctx, queue, queued_messages(queue)[0])
'''
    child = subprocess.run([sys.executable, '-c', script, str(config_file), str(pmo_env.state_dir), str(db), PMO_IDENTITY],
                           env=os.environ.copy(), timeout=30)
    assert child.returncode == 30
    state = tickstate.load_or_empty(tickstate.tick_path(pmo_env.state_dir))
    assert ULID_1 in state.handoffs and state.last_tick_at is None
    queue = ReceiveQueue(db, PMO_IDENTITY)
    assert queue.get_stage(ULID_1, 'handoff') is None
    ctx = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())
    assert process_group_handoff(ctx, queue, queued_messages(queue)[0])
    assert tickstate.load_or_empty(tickstate.tick_path(ctx.state_dir)) == state
    assert queue.get_stage(ULID_1, 'handoff') == ('done', None)
    queue.close()


@pytest.mark.parametrize('point', ['open', 'write', 'flush', 'file_fsync', 'replace', 'directory_fsync'])
def test_team_write_fault_recovers_without_losing_ack_event(pmo_env, tmp_path, monkeypatch, point):
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import TEAM_CHANNEL, TEAM_KEY, TEAM_PM, config_data, seed_team_state
    from pmo import _io, teamstate
    from pmo.config import parse
    from pmo.errors import SchemaError
    from pmo.receive_round import emit_events_for, process_local_team, queued_messages
    from pmo.runtime import Ctx, Deps
    seed_team_state(pmo_env, ticket='demo#45', received_at='2026-11-28T12:00:00Z')
    ctx = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 11, 28, 12, 1, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    queue.accept_local({'id': 'one', 'from': TEAM_PM, 'to': 'demo-pm-m1', 'channel': TEAM_CHANNEL,
                        'content': '收到 demo#45', 'at': '2026-11-28T11:00:00+00:00', 'urgency': 5},
                       '2026-11-28T12:01:00+00:00')
    message = queued_messages(queue)[0]
    fsync, replace, path_open = _io.os.fsync, _io.os.replace, Path.open
    calls = []
    def fail_fsync(fd):
        calls.append(fd)
        if (point == 'file_fsync' and len(calls) == 1) or (point == 'directory_fsync' and len(calls) == 2):
            raise OSError('injected fsync failure')
        return fsync(fd)
    def fail_replace(*args, **kwargs):
        if point == 'replace':
            raise OSError('injected replace failure')
        return replace(*args, **kwargs)
    class FailingStateStream:
        def __init__(self, stream):
            self.stream = stream
        def __enter__(self):
            self.stream.__enter__()
            return self
        def __exit__(self, *args):
            return self.stream.__exit__(*args)
        def fileno(self):
            return self.stream.fileno()
        def write(self, text):
            if point == 'write':
                raise OSError('injected write failure')
            return self.stream.write(text)
        def flush(self):
            if point == 'flush':
                raise OSError('injected flush failure')
            return self.stream.flush()
    def fail_open(path, *args, **kwargs):
        if '.tmp.' in path.name:
            if point == 'open':
                raise OSError('injected open failure')
            return FailingStateStream(path_open(path, *args, **kwargs))
        return path_open(path, *args, **kwargs)
    with monkeypatch.context() as fault:
        fault.setattr(Path, 'open', fail_open)
        fault.setattr(_io.os, 'fsync', fail_fsync)
        fault.setattr(_io.os, 'replace', fail_replace)
        with pytest.raises(SchemaError):
            process_local_team(ctx, queue, message)
    assert queue.get_stage('one', 'team:' + TEAM_KEY) is None
    assert bool(teamstate.load_state(ctx.state_dir, TEAM_KEY)['ack_at']) == (point == 'directory_fsync')
    assert process_local_team(ctx, queue, message)
    events = []
    emit_events_for(queue, events.append, 'one')
    assert sum(event.startswith('[ack]') for event in events) == 1
    assert teamstate.load_state(ctx.state_dir, TEAM_KEY)['ack_at']
    queue.close()


@pytest.mark.parametrize('kind', ['ledger', 'handoff'])
@pytest.mark.parametrize('point', ['open', 'write', 'flush', 'file_fsync', 'replace', 'directory_fsync'])
def test_ledger_and_handoff_write_faults_retry_idempotently(pmo_env, tmp_path, monkeypatch, kind, point):
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import config_data, PMO_IDENTITY, SECRETARY_IDENTITY, DISPATCH_CHANNEL, ULID_1
    from pmo import _io, inbox, ledger, tickstate
    from pmo.config import parse
    from pmo.errors import SchemaError
    from pmo.receive_round import process_group_handoff, queued_messages, record_ack_in_ledger
    from pmo.runtime import Ctx, Deps
    ctx = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())
    queue = ReceiveQueue(tmp_path / 'queue.db', PMO_IDENTITY)
    queue.accept_local({'id': ULID_1, 'from': SECRETARY_IDENTITY, 'to': PMO_IDENTITY,
        'channel': DISPATCH_CHANNEL, 'content': '# 建群請求：grp-demo', 'at': '2026-01-01T00:00:00+00:00'}, 'now')
    if kind == 'ledger':
        queue.set_stage(ULID_1, 'ack', 'sent', {'outgoing_id': '01ARZ3NDEKTSV4RRFFQ69G5FAV'})
        run = lambda: record_ack_in_ledger(ctx, queue, ULID_1, kind='call')
        checkpoint = 'ledger:ack'
    else:
        run = lambda: process_group_handoff(ctx, queue, queued_messages(queue)[0])
        checkpoint = 'handoff'
    fsync, replace, path_open = _io.os.fsync, _io.os.replace, Path.open
    calls = []
    def fail_fsync(fd):
        calls.append(fd)
        if (point == 'file_fsync' and len(calls) == 1) or (point == 'directory_fsync' and len(calls) == 2):
            raise OSError('injected fsync failure')
        return fsync(fd)
    def fail_replace(*args, **kwargs):
        if point == 'replace':
            raise OSError('injected replace failure')
        return replace(*args, **kwargs)
    class FailingStateStream:
        def __init__(self, stream):
            self.stream = stream
        def __enter__(self):
            self.stream.__enter__()
            return self
        def __exit__(self, *args):
            return self.stream.__exit__(*args)
        def fileno(self):
            return self.stream.fileno()
        def write(self, text):
            if point == 'write':
                raise OSError('injected write failure')
            return self.stream.write(text)
        def flush(self):
            if point == 'flush':
                raise OSError('injected flush failure')
            return self.stream.flush()
    def fail_open(path, *args, **kwargs):
        if '.tmp.' in path.name:
            if point == 'open':
                raise OSError('injected open failure')
            return FailingStateStream(path_open(path, *args, **kwargs))
        return path_open(path, *args, **kwargs)
    with monkeypatch.context() as fault:
        fault.setattr(Path, 'open', fail_open)
        fault.setattr(_io.os, 'fsync', fail_fsync)
        fault.setattr(_io.os, 'replace', fail_replace)
        with pytest.raises(SchemaError):
            run()
    assert queue.get_stage(ULID_1, checkpoint) is None
    if kind == 'ledger':
        changed = inbox.was_notified(ledger.load_state(ctx.state_dir), 'call', ULID_1)
    else:
        changed = ULID_1 in tickstate.load_or_empty(tickstate.tick_path(ctx.state_dir)).handoffs
    assert changed == (point == 'directory_fsync')
    run()
    assert queue.get_stage(ULID_1, checkpoint) == ('done', None)
    if kind == 'ledger':
        assert inbox.was_notified(ledger.load_state(ctx.state_dir), 'call', ULID_1)
    else:
        state = tickstate.load_or_empty(tickstate.tick_path(ctx.state_dir))
        assert ULID_1 in state.handoffs and state.last_tick_at is None
    assert pmo_env.sends() == []
    queue.close()


@pytest.mark.parametrize('command', [['inbox', 'read'], ['tick']])
def test_corrupt_saved_cursor_stops_before_ready_or_watchdog(pmo_env, command):
    from _pmo_env import PMO_IDENTITY, run_cli
    from pmo.fakes import FakeAngareion, FakeSidecar, FakeSidecars
    from pmo.runtime import Deps
    from pmo.spool_reader import spool_root
    pmo_env.state_dir.mkdir(parents=True, exist_ok=True)
    queue = ReceiveQueue(pmo_env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    queue.initialize_cursor(b'{}')
    with queue.db:
        queue.db.execute("UPDATE metadata SET value=? WHERE key='cursor'", (b'bad',))
    queue.close()
    sidecar = FakeSidecar()
    deps = Deps(angareion=FakeAngareion(), sidecar_for=FakeSidecars({}, default=sidecar))
    rc, out, err = run_cli(command, pmo_env, deps=deps, identity=PMO_IDENTITY)
    assert rc == 2
    assert '收信游標快照無效' in out + err
    assert not deps.angareion.read_calls
    assert not (Path(spool_root()) / PMO_IDENTITY / 'ready.json').exists()
    assert not sidecar.pokes


def test_invalid_initial_cursor_reports_error_before_ready(snapshot_world, pmo_env):
    from _pmo_env import run_cli
    from pmo.fakes import FakeAngareion
    from pmo.runtime import Deps
    identity, tmp_path, _ = snapshot_world
    legacy = tmp_path / 'legacy'
    legacy.mkdir()
    cursor = legacy / f'cursor-{identity}.json'
    cursor.write_text('{bad')
    # Use matching test seat and config without invoking a real backend.
    config = json.loads(pmo_env.config_path.read_text())
    config['pmo_identity'] = identity
    pmo_env.config_path.write_text(json.dumps(config))
    port = FakeAngareion()
    rc, out, err = run_cli(['inbox', 'read'], pmo_env, deps=Deps(angareion=port), identity=identity)
    assert rc == 2
    assert '原始游標或備份無效' in out + err
    assert cursor.read_text() == '{bad' and not port.read_calls
    assert not (Path.home() / '.local/state/aicomm/spool' / identity / 'ready.json').exists()


@pytest.mark.parametrize('exit_code,expected', [(0, 'sent'), (1, 'retry'), (2, 'unknown'),
                                                 (3, 'unknown'), (4, 'unknown'), (-9, 'unknown')])
def test_angareion_send_exit_code_controls_ack_retry(tmp_path, monkeypatch, exit_code, expected):
    from pmo.ports import PortError, SendNotStarted
    from pmo.receive_round import send_ack_once
    class Child:
        returncode = exit_code
        def communicate(self, input=None, timeout=None):
            return ('01ARZ3NDEKTSV4RRFFQ69G5FAV', 'arbitrary stderr')
        def poll(self):
            return self.returncode
    monkeypatch.setattr(adapters.subprocess, 'Popen', lambda *args, **kwargs: Child())
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    queue.accept_local({'id': 'one', 'from': 'sender', 'to': 'pmo', 'content': 'body',
                        'at': '2026-01-01T00:00:00+00:00'}, 'now')
    send = lambda: adapters.Angareion().send(channel='team', to='demo-pm-t1', body='body')
    if expected == 'sent':
        assert send_ack_once(queue, 'one', 'team', 'now', send) == '01ARZ3NDEKTSV4RRFFQ69G5FAV'
        assert queue.get_stage('one', 'ack')[0] == 'sent'
    elif expected == 'retry':
        with pytest.raises(SendNotStarted) as caught:
            send_ack_once(queue, 'one', 'team', 'now', send)
        assert caught.value.returncode == 1
        assert queue.get_stage('one', 'ack') is None
        assert send_ack_once(queue, 'one', 'team', 'later', lambda: 'new-id') == 'new-id'
    else:
        with pytest.raises(PortError) as caught:
            send_ack_once(queue, 'one', 'team', 'now', send)
        assert not isinstance(caught.value, SendNotStarted)
        assert caught.value.returncode == exit_code
        assert queue.get_stage('one', 'ack')[0] == 'unknown'
        assert send_ack_once(queue, 'one', 'team', 'later', lambda: pytest.fail('resent')) is None
    queue.close()


@pytest.mark.parametrize('exc', [FileNotFoundError('missing'), PermissionError('denied'), OSError('exec')])
def test_angareion_exec_failure_is_retryable(tmp_path, monkeypatch, exc):
    from pmo.ports import SendNotStarted
    from pmo.receive_round import send_ack_once
    def fail_start(*args, **kwargs):
        raise exc
    monkeypatch.setattr(adapters.subprocess, 'Popen', fail_start)
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    queue.accept_local({'id': 'one', 'from': 'sender', 'to': 'pmo', 'content': 'body',
                        'at': '2026-01-01T00:00:00+00:00'}, 'now')
    with pytest.raises(SendNotStarted):
        send_ack_once(queue, 'one', 'team', 'now',
                      lambda: adapters.Angareion().send(channel='team', to='demo-pm-t1', body='body'))
    assert queue.get_stage('one', 'ack') is None
    assert send_ack_once(queue, 'one', 'team', 'later', lambda: 'new-id') == 'new-id'
    queue.close()


@pytest.mark.parametrize('failure', ['timeout', 'oserror'])
def test_angareion_error_after_exec_is_unknown_and_child_reaped(tmp_path, monkeypatch, failure):
    import subprocess
    from pmo.ports import PortError, SendNotStarted
    from pmo.receive_round import send_ack_once
    class Child:
        returncode = None
        killed = False
        def communicate(self, input=None, timeout=None):
            if self.killed:
                self.returncode = -9
                return ('', '')
            if failure == 'timeout':
                raise subprocess.TimeoutExpired('angareion', 1)
            raise OSError('communication failed')
        def kill(self):
            self.killed = True
        def poll(self):
            return self.returncode
        def wait(self):
            self.returncode = -9
    child = Child()
    monkeypatch.setattr(adapters.subprocess, 'Popen', lambda *args, **kwargs: child)
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    queue.accept_local({'id': 'one', 'from': 'sender', 'to': 'pmo', 'content': 'body',
                        'at': '2026-01-01T00:00:00+00:00'}, 'now')
    with pytest.raises(PortError) as caught:
        send_ack_once(queue, 'one', 'team', 'now',
                      lambda: adapters.Angareion().send(channel='team', to='demo-pm-t1', body='body'))
    assert not isinstance(caught.value, SendNotStarted)
    assert child.killed and child.returncode == -9
    assert queue.get_stage('one', 'ack')[0] == 'unknown'
    assert send_ack_once(queue, 'one', 'team', 'later', lambda: pytest.fail('resent')) is None
    queue.close()


@pytest.mark.parametrize('exit_code', [1, 2, 3, 4])
def test_real_child_send_exit_classification(tmp_path, monkeypatch, exit_code):
    import os
    import sys
    from pmo.ports import PortError, SendNotStarted
    fake = tmp_path / 'angareion-fake'
    fake.write_text(f'#!{sys.executable}\nimport sys\nsys.stdin.read()\nsys.exit({exit_code})\n')
    fake.chmod(0o700)
    monkeypatch.setattr(adapters, 'ANGAREION_COMMAND', str(fake))
    with pytest.raises(PortError) as caught:
        adapters.Angareion().send(channel='team', to='demo-pm-t1', body='body')
    assert caught.value.returncode == exit_code
    assert isinstance(caught.value, SendNotStarted) is (exit_code == 1)


def test_delayed_old_local_activity_suppresses_escalation_in_same_tick(pmo_env):
    from datetime import datetime, timezone
    from _aicomm_fakes import make_message, put_local
    from _pmo_env import TEAM_CHANNEL, TEAM_KEY, TEAM_PM, PMO_IDENTITY, fixed_now, run_cli, seed_team_state
    from pmo import teamstate
    from pmo.fakes import FakeAngareion, FakeSidecar, FakeSidecars
    from pmo.runtime import Deps
    from pmo.spool_reader import spool_root
    seed_team_state(pmo_env, ticket='demo#45', received_at='2026-01-01T00:00:00Z',
                    ack_poke_at='2026-01-01T00:10:00Z')
    old = make_message(identity=TEAM_PM, to=PMO_IDENTITY, channel=TEAM_CHANNEL, content='進度更新')
    old['at'] = '2025-12-31T00:00:00+00:00'
    put_local(Path(spool_root()), PMO_IDENTITY, old)
    sidecar = FakeSidecar()
    deps = Deps(angareion=FakeAngareion(), sidecar_for=FakeSidecars({}, default=sidecar),
                now=fixed_now(datetime(2026, 1, 2, tzinfo=timezone.utc)))
    rc, out, err = run_cli(['tick'], pmo_env, deps=deps, identity=PMO_IDENTITY)
    assert rc == 0, err
    state = teamstate.load_state(pmo_env.state_dir, TEAM_KEY)
    assert state['pm_active_at'] == '2026-01-02T00:00:00Z'
    assert not state.get('ack_at') and not state.get('ack_escalated_at')
    assert '[escalate]' not in out and not sidecar.pokes


def test_real_send_timeout_is_unknown_and_child_is_reaped(tmp_path, monkeypatch):
    import os
    import subprocess
    import sys
    from pmo.ports import PortError, SendNotStarted
    from pmo.receive_round import send_ack_once
    fake, pid_file = tmp_path / 'fake-send', tmp_path / 'child.pid'
    fake.write_text(f'#!{sys.executable}\nimport os, sys, time\nsys.stdin.read()\n'
                    f'open({str(pid_file)!r}, "w").write(str(os.getpid()))\ntime.sleep(30)\n')
    fake.chmod(0o700)
    monkeypatch.setattr(adapters, 'ANGAREION_COMMAND', str(fake))
    monkeypatch.setattr(adapters, '_TIMEOUT', 0.5)
    queue = ReceiveQueue(tmp_path / 'queue.db', 'pmo')
    queue.accept_local({'id': 'one', 'from': 'sender', 'to': 'pmo', 'content': 'body',
                        'at': '2026-01-01T00:00:00+00:00'}, 'now')
    with pytest.raises(PortError) as caught:
        send_ack_once(queue, 'one', 'team', 'now',
                      lambda: adapters.Angareion().send(channel='team', to='demo-pm-t1', body='body'))
    assert not isinstance(caught.value, SendNotStarted)
    assert pid_file.exists()
    with pytest.raises(ChildProcessError):
        os.waitpid(int(pid_file.read_text()), os.WNOHANG)
    assert queue.get_stage('one', 'ack')[0] == 'unknown'
    assert send_ack_once(queue, 'one', 'team', 'later', lambda: pytest.fail('resent')) is None
    queue.close()


def test_unknown_ack_warning_remains_visible_across_cli_ticks(pmo_env):
    from datetime import datetime, timezone
    from _aicomm_fakes import make_message, put_local
    from _pmo_env import (DISPATCH_CHANNEL, PMO_IDENTITY, SECRETARY_IDENTITY, ULID_1,
                          VALID_WORK_BODY, fixed_now, run_cli)
    from pmo.fakes import FakeAngareion, FakeSidecar, FakeSidecars
    from pmo.runtime import Deps
    from pmo.spool_reader import spool_root
    class TimedOutPort(FakeAngareion):
        attempts = 0
        def send(self, **kwargs):
            self.attempts += 1
            raise TimeoutError('result unknown')
    port = TimedOutPort()
    sidecar = FakeSidecar()
    deps = Deps(angareion=port, sidecar_for=FakeSidecars({}, default=sidecar),
                now=fixed_now(datetime(2026, 1, 2, tzinfo=timezone.utc)))
    msg = make_message(identity=SECRETARY_IDENTITY, to=PMO_IDENTITY, channel=DISPATCH_CHANNEL,
                       content=VALID_WORK_BODY, message_id=ULID_1)
    put_local(Path(spool_root()), PMO_IDENTITY, msg)
    rc, out, err = run_cli(['inbox', 'read'], pmo_env, deps=deps, identity=PMO_IDENTITY)
    assert rc == 0, err
    assert '結果未知' in out and port.attempts == 1
    for _ in range(2):
        rc, out, err = run_cli(['tick'], pmo_env, deps=deps, identity=PMO_IDENTITY)
        assert rc == 0
        assert '[warn] unknown count=1' in err and ULID_1 in err
        assert VALID_WORK_BODY not in err
        assert port.attempts == 1


@pytest.mark.parametrize('boundary', ['before_read', 'empty_after_commit'])
def test_remote_early_and_empty_batch_process_death_recovers(tmp_path, boundary):
    import os
    import subprocess
    import sys
    db = tmp_path / 'queue.db'
    queue = ReceiveQueue(db, 'demo-pm-t1')
    queue.initialize_cursor(None)
    queue.close()
    script = '''
import os, sys
from pathlib import Path
from pmo.receive_queue import ReceiveQueue
from pmo.receive_round import receive_remote_batch
queue = ReceiveQueue(Path(sys.argv[1]), 'demo-pm-t1')
class Port:
    def read_snapshot(self, directory):
        if sys.argv[3] == 'before_read':
            os._exit(31)
        Path(directory, 'cursor-demo-pm-t1.json').write_bytes(b'{}')
        return []
if sys.argv[3] == 'empty_after_commit':
    save = queue.accept_remote
    def crash(*args, **kwargs):
        save(*args, **kwargs)
        os._exit(32)
    queue.accept_remote = crash
receive_remote_batch(queue, Port(), 'demo-pm-t1', 'now', work_parent=Path(sys.argv[2]))
'''
    child = subprocess.run([sys.executable, '-c', script, str(db), str(tmp_path), boundary],
                           env=os.environ.copy(), timeout=30)
    assert child.returncode == (31 if boundary == 'before_read' else 32)
    queue = ReceiveQueue(db, 'demo-pm-t1')
    assert queue.cursor() == (None if boundary == 'before_read' else b'{}')
    assert queue.db.execute('SELECT count(*) FROM messages').fetchone() == (0,)
    class EmptyPort:
        def read_snapshot(self, directory):
            Path(directory, 'cursor-demo-pm-t1.json').write_bytes(b'{}')
            return []
    assert receive_remote_batch(queue, EmptyPort(), 'demo-pm-t1', 'later', work_parent=tmp_path) == 0
    assert queue.cursor() == b'{}'
    assert not list(tmp_path.glob('receive-demo-pm-t1-*'))
    queue.close()


def test_child_death_after_ack_intent_before_send_is_unknown(tmp_path):
    import os
    import subprocess
    import sys
    from pmo.receive_round import recover_uncertain_actions, send_ack_once
    db, receipt = tmp_path / 'queue.db', tmp_path / 'sent'
    queue = ReceiveQueue(db, 'pmo')
    queue.accept_local({'id': 'one', 'from': 'sender', 'to': 'pmo', 'content': 'body',
                        'at': '2026-01-01T00:00:00+00:00'}, 'now')
    queue.close()
    script = '''
import os, sys
from pathlib import Path
from pmo import receive_round
from pmo.receive_queue import ReceiveQueue
queue = ReceiveQueue(Path(sys.argv[1]), 'pmo')
begin = receive_round.begin_ack
def crash(*args):
    begin(*args)
    os._exit(33)
receive_round.begin_ack = crash
def send():
    Path(sys.argv[2]).write_text('sent')
    return '01ARZ3NDEKTSV4RRFFQ69G5FAV'
receive_round.send_ack_once(queue, 'one', 'team', 'now', send)
'''
    child = subprocess.run([sys.executable, '-c', script, str(db), str(receipt)],
                           env=os.environ.copy(), timeout=30)
    assert child.returncode == 33 and not receipt.exists()
    queue = ReceiveQueue(db, 'pmo')
    assert queue.get_stage('one', 'ack')[0] == 'sending'
    assert recover_uncertain_actions(queue) == 1
    assert queue.get_stage('one', 'ack')[0] == 'unknown'
    assert send_ack_once(queue, 'one', 'team', 'later', lambda: pytest.fail('resent')) is None
    queue.close()


def test_new_identity_broadcast_matrix_across_channels_pages_and_restart(snapshot_world):
    identity, tmp_path, data = snapshot_world
    payload = json.loads(data.read_text())
    payload['now'] = '2026-01-02T00:00:00Z'
    payload['retired'] = {
        'one': [{'issue': 10, 'until': '2026-01-03T00:00:00Z'}],
        'two': [{'issue': 11, 'until': '2026-01-03T00:00:00Z'}],
    }
    payload['messages'] = []
    expected, excluded = set(), set()
    alphabet = '0123456789ABCDEFGHJKMNPQRSTVWXYZ'
    counter = 0
    for channel, retired in [('one', 10), ('two', 11)]:
        for page in (None, retired):
            for direct in (False, True):
                for label, stamp in [('old', '2026-01-01T23:59:59Z'),
                                     ('equal', '2026-01-02T00:00:00Z'),
                                     ('later', '2026-01-02T00:00:01Z')]:
                    mid = '01ARZ3NDEKTSV4RRFFQ69G5FA' + alphabet[counter]
                    counter += 1
                    item = {'id': mid, 'from': 'demo-impl-t1-1', 'to': identity if direct else None,
                            'channel': channel, 'content': f'{label} {direct}', 'at': stamp,
                            'number': counter, 'received_at': stamp}
                    if page is not None:
                        item['page'] = page
                    payload['messages'].append(item)
                    (excluded if not direct and label == 'old' else expected).add(mid)
    data.write_text(json.dumps(payload))
    db = tmp_path / 'queue.db'
    queue = ReceiveQueue(db, identity)
    queue.initialize_cursor(None)
    assert receive_remote_batch(queue, adapters.Angareion(), identity, 'first', work_parent=tmp_path) == len(expected)
    actual = {row[0] for row in queue.db.execute('SELECT id FROM messages')}
    assert actual == expected and actual.isdisjoint(excluded)
    cursor = json.loads(queue.cursor())
    for channel, retired in [('one', 10), ('two', 11)]:
        entry = next(value for key, value in cursor.items() if key.endswith(':' + channel))
        assert {str(retired), '1' if channel == 'one' else '2'} <= set(entry['pages'])
    queue.close()
    queue = ReceiveQueue(db, identity)
    assert receive_remote_batch(queue, adapters.Angareion(), identity, 'restart', work_parent=tmp_path) == 0
    assert {row[0] for row in queue.db.execute('SELECT id FROM messages')} == expected
    queue.close()


@pytest.mark.parametrize('boundary', ['before_ledger', 'after_ledger'])
def test_child_death_around_new_work_ledger_write_recovers(pmo_env, tmp_path, monkeypatch, boundary):
    import os
    import subprocess
    import sys
    from datetime import datetime, timezone
    from io import StringIO
    from _pmo_env import config_data, PMO_IDENTITY, SECRETARY_IDENTITY, DISPATCH_CHANNEL, ULID_1, VALID_WORK_BODY
    from pmo import ledger
    from pmo.config import parse
    from pmo.receive_round import process_secretary_work, queued_messages
    from pmo.runtime import Ctx, Deps
    monkeypatch.setenv('ANGAREION_IDENTITY', PMO_IDENTITY)
    db, config_file = tmp_path / 'queue.db', tmp_path / 'config.json'
    config_file.write_text(json.dumps(config_data()))
    queue = ReceiveQueue(db, PMO_IDENTITY)
    queue.accept_local({'id': ULID_1, 'from': SECRETARY_IDENTITY, 'to': PMO_IDENTITY,
                        'channel': DISPATCH_CHANNEL, 'content': VALID_WORK_BODY,
                        'at': '2026-01-01T00:00:00+00:00', 'urgency': 5}, '2026-01-01T00:01:00+00:00')
    queue.close()
    script = '''
import json, os, sys
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from pmo import ledger
from pmo.config import parse
from pmo.fakes import FakeAngareion
from pmo.receive_queue import ReceiveQueue
from pmo.receive_round import process_secretary_work, queued_messages
from pmo.runtime import Ctx, Deps
ctx = Ctx(deps=Deps(angareion=FakeAngareion(), now=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)),
          config=parse(json.loads(Path(sys.argv[1]).read_text())), state_dir=Path(sys.argv[2]),
          out=StringIO(), err=StringIO(), inp=StringIO())
queue = ReceiveQueue(Path(sys.argv[3]), sys.argv[4])
save = ledger.save_state
def crash(*args, **kwargs):
    if sys.argv[5] == 'before_ledger':
        os._exit(35)
    save(*args, **kwargs)
    os._exit(36)
ledger.save_state = crash
process_secretary_work(ctx, queue, queued_messages(queue)[0])
'''
    child = subprocess.run([sys.executable, '-c', script, str(config_file), str(pmo_env.state_dir),
                            str(db), PMO_IDENTITY, boundary], env=os.environ.copy(), timeout=30)
    assert child.returncode == (35 if boundary == 'before_ledger' else 36)
    queue = ReceiveQueue(db, PMO_IDENTITY)
    assert queue.get_stage(ULID_1, 'secretary:plan') == ('planned', {'new': True})
    assert (ULID_1 in ledger.load_state(pmo_env.state_dir)['items']) == (boundary == 'after_ledger')
    assert queue.get_stage(ULID_1, 'ack') is None
    ctx = Ctx(deps=Deps(angareion=pmo_env.ang, now=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)),
              config=parse(config_data()), state_dir=pmo_env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())
    record = queued_messages(queue)[0]
    assert process_secretary_work(ctx, queue, record)
    assert process_secretary_work(ctx, queue, record)
    assert len(pmo_env.ang.sent) == 1
    state = ledger.load_state(pmo_env.state_dir)
    assert list(state['items']) == [ULID_1] and state['items'][ULID_1]['ack_at']
    queue.close()
