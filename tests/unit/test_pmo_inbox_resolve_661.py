import _guard

import json
import pytest
from _pmo_env import (pmo_env, PMO_IDENTITY, SECRETARY_IDENTITY, DISPATCH_CHANNEL,
                      ULID_1, VALID_WORK_BODY, config_data, seed_item, run_cli)
from pmo import ledger
from pmo.receive_queue import ReceiveQueue

OUTGOING = '01ARZ3NDEKTSV4RRFFQ69G5FAV'


def queue_for(env, *, work=True):
    env.state_dir.mkdir(parents=True, exist_ok=True)
    queue = ReceiveQueue(env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    msg = {'id': ULID_1, 'from': SECRETARY_IDENTITY, 'to': PMO_IDENTITY,
           'channel': DISPATCH_CHANNEL, 'content': VALID_WORK_BODY if work else '請問？',
           'at': '2026-01-01T00:00:00+00:00', 'urgency': 5}
    queue.accept_local(msg, '2026-01-01T00:01:00+00:00')
    queue.set_stage(ULID_1, 'ack', 'unknown', {'channel': DISPATCH_CHANNEL, 'at': 'now'})
    return queue, msg


@pytest.mark.parametrize('work', [True, False])
def test_resolve_sent_audits_and_updates_ledger_without_sending(pmo_env, work):
    queue, _ = queue_for(pmo_env, work=work)
    queue.close()
    if work:
        seed_item(pmo_env, ack_at=None)
    rc, out, err = run_cli(['inbox', 'resolve', ULID_1, '--action', 'ack', '--sent', OUTGOING], pmo_env)
    assert rc == 0, (out, err)
    assert not pmo_env.sends()
    queue = ReceiveQueue(pmo_env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    assert queue.get_stage(ULID_1, 'ack')[0] == 'sent'
    assert queue.get_stage(ULID_1, 'ack')[1]['outgoing_id'] == OUTGOING
    assert queue.get_stage(ULID_1, 'ledger:ack') == ('done', None)
    assert queue.db.execute('SELECT action,decision FROM resolution_audit').fetchall() == [('ack', 'sent')]
    queue.close()
    state = ledger.load_state(pmo_env.state_dir)
    assert state['items'][ULID_1]['ack_at'] if work else ULID_1 in state['notified']['call']
    rc, _, _ = run_cli(['inbox', 'resolve', ULID_1, '--action', 'ack', '--sent', OUTGOING], pmo_env)
    assert rc == 1


def test_resolve_not_sent_can_retry_and_audits(pmo_env):
    queue, _ = queue_for(pmo_env)
    queue.close()
    rc, _, err = run_cli(['inbox', 'resolve', ULID_1, '--action', 'ack', '--not-sent'], pmo_env)
    assert rc == 0, err
    assert not pmo_env.sends()
    queue = ReceiveQueue(pmo_env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    assert queue.get_stage(ULID_1, 'ack') is None
    assert queue.db.execute('SELECT decision FROM resolution_audit').fetchall() == [('not-sent',)]
    queue.close()
    assert run_cli(['inbox', 'resolve', ULID_1, '--action', 'ack', '--not-sent'], pmo_env)[0] == 1
    assert run_cli(['inbox', 'read'], pmo_env)[0] == 0
    assert len(pmo_env.sends()) == 1
    assert run_cli(['inbox', 'read'], pmo_env)[0] == 0
    assert len(pmo_env.sends()) == 1


def test_resolve_rejects_bad_or_absent_choices_without_state_change(pmo_env):
    queue, _ = queue_for(pmo_env)
    queue.close()
    for args in ([ULID_1, '--action', 'ack', '--sent', 'invalid'],
                 [ULID_1, '--action', 'ack', '--sent', OUTGOING, '--not-sent'],
                 [ULID_1, '--action', 'ack'],
                 ['missing', '--action', 'ack', '--not-sent']):
        assert run_cli(['inbox', 'resolve', *args], pmo_env)[0] == 1
    queue = ReceiveQueue(pmo_env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    assert queue.get_stage(ULID_1, 'ack')[0] == 'unknown'
    queue.close()


@pytest.mark.parametrize('keep', ['local', 'remote'])
def test_resolve_conflict_preserves_both_evidence_and_existing_stages(pmo_env, keep):
    queue, msg = queue_for(pmo_env)
    queue.initialize_cursor(None)
    remote = dict(msg, content='different body')
    assert queue.accept_remote([remote], b'{}', 'later') == ['conflict']
    queue.close()
    rc, _, err = run_cli(['inbox', 'resolve-conflict', ULID_1, '--keep', keep], pmo_env)
    assert rc == 0, err
    queue = ReceiveQueue(pmo_env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    source, body, conflict = queue.db.execute('SELECT source,body,conflict FROM messages').fetchone()
    assert source == keep and not conflict
    assert json.loads(body)['content'] == (msg['content'] if keep == 'local' else remote['content'])
    assert len(queue.db.execute('SELECT * FROM evidence').fetchall()) == 2
    audit = queue.db.execute("SELECT decision,detail FROM resolution_audit WHERE action='conflict'").fetchone()
    assert audit[0] == keep and len(json.loads(audit[1])) == 2
    assert queue.get_stage(ULID_1, 'ack')[0] == 'unknown'
    queue.close()
    assert not pmo_env.sends()
    assert run_cli(['inbox', 'resolve-conflict', ULID_1, '--keep', keep], pmo_env)[0] == 1


def test_sent_resolution_checkpoint_failure_recovers_on_next_round(pmo_env, monkeypatch):
    from pmo.errors import SchemaError
    queue, _ = queue_for(pmo_env)
    queue.close()
    seed_item(pmo_env, ack_at=None)
    real_save = ledger.save_state
    def fail(*args, **kwargs):
        raise SchemaError('injected ledger fault')
    monkeypatch.setattr(ledger, 'save_state', fail)
    rc, _, _ = run_cli(['inbox', 'resolve', ULID_1, '--action', 'ack', '--sent', OUTGOING], pmo_env)
    assert rc == 2
    queue = ReceiveQueue(pmo_env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    assert queue.get_stage(ULID_1, 'ack')[0] == 'sent'
    assert queue.get_stage(ULID_1, 'ledger:ack') is None
    assert queue.db.execute("SELECT count(*) FROM resolution_audit WHERE decision='sent'").fetchone() == (1,)
    queue.close()
    monkeypatch.setattr(ledger, 'save_state', real_save)
    rc, _, _ = run_cli(['inbox', 'read'], pmo_env)
    assert rc == 0
    assert ledger.load_state(pmo_env.state_dir)['items'][ULID_1]['ack_at']
    assert not pmo_env.sends()


def test_conflict_rejections_keep_evidence_and_stages(pmo_env):
    queue, msg = queue_for(pmo_env)
    queue.initialize_cursor(None)
    queue.accept_remote([dict(msg, content='different')], b'{}', 'later')
    with queue.db:
        queue.db.execute("DELETE FROM evidence WHERE id=? AND source='remote'", (ULID_1,))
    queue.close()
    for mid, keep in [(ULID_1, 'remote'), ('missing', 'local')]:
        rc, out, err = run_cli(['inbox', 'resolve-conflict', mid, '--keep', keep], pmo_env)
        assert rc == 1 and 'different' not in out + err
    queue = ReceiveQueue(pmo_env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    assert queue.db.execute('SELECT conflict FROM messages').fetchone() == (1,)
    assert queue.get_stage(ULID_1, 'ack')[0] == 'unknown'
    queue.close()


def test_resolve_waits_for_round_lock_and_timeout_leaves_unknown(pmo_env, monkeypatch):
    import os
    import subprocess
    import sys
    from pmo import inbox_resolve, receive_round
    queue, _ = queue_for(pmo_env)
    queue.close()
    script = '''
import sys
from pathlib import Path
from pmo._lock import path_lock
with path_lock(Path(sys.argv[1]), secure=True):
    print('locked', flush=True)
    sys.stdin.readline()
'''
    child = subprocess.Popen([sys.executable, '-c', script, str(pmo_env.state_dir / 'receive-round.lock')],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=os.environ.copy())
    try:
        assert child.stdout.readline().strip() == 'locked'
        monkeypatch.setattr(inbox_resolve, 'guarded_round',
                            lambda ctx, run: receive_round.guarded_round(ctx, run, timeout=0.05))
        rc, out, err = run_cli(['inbox', 'resolve', ULID_1, '--action', 'ack', '--not-sent'], pmo_env)
        assert rc == 2 and '未完成' in err
        assert VALID_WORK_BODY not in out + err
        queue = ReceiveQueue(pmo_env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
        assert queue.get_stage(ULID_1, 'ack')[0] == 'unknown'
        queue.close()
    finally:
        child.stdin.write('\n')
        child.stdin.flush()
        assert child.wait(timeout=10) == 0
        child.stdin.close()
        child.stdout.close()


def test_resolve_inflight_intent_after_reader_death_without_intermediate_tick(pmo_env):
    queue, _ = queue_for(pmo_env)
    with queue.db:
        queue.db.execute("UPDATE stages SET status='sending' WHERE id=? AND stage='ack'", (ULID_1,))
    queue.close()
    assert run_cli(['inbox', 'resolve', ULID_1, '--action', 'ack', '--not-sent'], pmo_env)[0] == 0
    queue = ReceiveQueue(pmo_env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    assert queue.get_stage(ULID_1, 'ack') is None
    assert queue.db.execute("SELECT decision FROM resolution_audit").fetchall() == [('not-sent',)]
    queue.close()
    assert not pmo_env.sends()


def test_unknown_warning_disappears_after_resolution(pmo_env):
    from pmo.receive_round import warn_unknown
    queue, _ = queue_for(pmo_env)
    logs = []
    warn_unknown(queue, logs.append)
    warn_unknown(queue, logs.append)
    assert len(logs) == 2
    queue.close()
    assert run_cli(['inbox', 'resolve', ULID_1, '--action', 'ack', '--not-sent'], pmo_env)[0] == 0
    queue = ReceiveQueue(pmo_env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    warn_unknown(queue, logs.append)
    assert len(logs) == 2
    queue.close()


def test_resolve_rejects_corrupt_body_without_printing_it(pmo_env):
    queue, _ = queue_for(pmo_env)
    with queue.db:
        queue.db.execute("UPDATE messages SET body=? WHERE id=?", ('{private-broken', ULID_1))
    queue.close()
    rc, out, err = run_cli(['inbox', 'resolve', ULID_1, '--action', 'ack', '--not-sent'], pmo_env)
    assert rc == 2 and '損壞' in err and 'private-broken' not in out + err
    queue = ReceiveQueue(pmo_env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    assert queue.get_stage(ULID_1, 'ack')[0] == 'unknown'
    queue.close()


@pytest.mark.parametrize('bad_id', ['', '01arz3ndektsv4rrffq69g5fav', '01ARZ3NDEKTSV4RRFFQ69G5FAI',
                                    '01ARZ3NDEKTSV4RRFFQ69G5FA', '01ARZ3NDEKTSV4RRFFQ69G5FAV0'])
def test_resolve_sent_rejects_every_invalid_ulid_shape(pmo_env, bad_id):
    queue, _ = queue_for(pmo_env)
    queue.close()
    assert run_cli(['inbox', 'resolve', ULID_1, '--action', 'ack', '--sent', bad_id], pmo_env)[0] == 1
    queue = ReceiveQueue(pmo_env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    assert queue.get_stage(ULID_1, 'ack')[0] == 'unknown'
    queue.close()
    assert not pmo_env.sends()


def test_resolve_sent_process_death_before_ledger_recovers(pmo_env, monkeypatch):
    import os
    import subprocess
    import sys
    monkeypatch.setenv('ANGAREION_IDENTITY', PMO_IDENTITY)
    queue, _ = queue_for(pmo_env)
    queue.close()
    seed_item(pmo_env, ack_at=None)
    script = '''
import os, sys
from pmo import cli, inbox_resolve
inbox_resolve.record_ack_in_ledger = lambda *a, **kw: os._exit(41)
sys.exit(cli.main(['inbox', 'resolve', sys.argv[1], '--action', 'ack', '--sent', sys.argv[2]]))
'''
    child = subprocess.run([sys.executable, '-c', script, ULID_1, OUTGOING],
                           env=os.environ.copy(), timeout=30)
    assert child.returncode == 41
    queue = ReceiveQueue(pmo_env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    assert queue.get_stage(ULID_1, 'ack')[0] == 'sent'
    assert queue.get_stage(ULID_1, 'ledger:ack') is None
    assert queue.db.execute('SELECT action,decision FROM resolution_audit').fetchall() == [('ack', 'sent')]
    queue.close()
    assert run_cli(['inbox', 'read'], pmo_env)[0] == 0
    assert ledger.load_state(pmo_env.state_dir)['items'][ULID_1]['ack_at']
    assert not pmo_env.sends()


def test_conflict_audit_failure_cannot_clear_conflict(pmo_env):
    from pmo.inbox_resolve import _audit_table
    queue, msg = queue_for(pmo_env)
    queue.initialize_cursor(None)
    queue.accept_remote([dict(msg, content='different')], b'{}', 'later')
    with queue.db:
        _audit_table(queue.db)
        queue.db.execute("CREATE TRIGGER fail_audit BEFORE INSERT ON resolution_audit BEGIN SELECT RAISE(ABORT, 'injected'); END")
    queue.close()
    rc, _, _ = run_cli(['inbox', 'resolve-conflict', ULID_1, '--keep', 'remote'], pmo_env)
    assert rc == 2
    queue = ReceiveQueue(pmo_env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    assert queue.db.execute('SELECT conflict FROM messages').fetchone() == (1,)
    assert len(queue.db.execute('SELECT * FROM evidence').fetchall()) == 2
    assert queue.db.execute('SELECT count(*) FROM resolution_audit').fetchone() == (0,)
    with queue.db:
        queue.db.execute('DROP TRIGGER fail_audit')
    queue.close()
    assert run_cli(['inbox', 'resolve-conflict', ULID_1, '--keep', 'remote'], pmo_env)[0] == 0
    assert not pmo_env.sends()


@pytest.mark.parametrize('command', [['inbox', 'read'], ['tick']])
def test_reader_round_lock_timeout_is_reported_and_fatal(pmo_env, monkeypatch, command):
    import os
    import subprocess
    import sys
    from pmo import receive_round
    from pmo.fakes import FakeAngareion, FakeSidecar, FakeSidecars
    from pmo.runtime import Deps
    pmo_env.state_dir.mkdir(parents=True, exist_ok=True)
    script = '''
import sys
from pathlib import Path
from pmo._lock import path_lock
with path_lock(Path(sys.argv[1]), secure=True):
    print('locked', flush=True)
    sys.stdin.readline()
'''
    child = subprocess.Popen([sys.executable, '-c', script, str(pmo_env.state_dir / 'receive-round.lock')],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=os.environ.copy())
    try:
        assert child.stdout.readline().strip() == 'locked'
        guarded = receive_round.guarded_round
        monkeypatch.setattr(receive_round, 'guarded_round', lambda ctx, run: guarded(ctx, run, timeout=0.05))
        sidecar, port = FakeSidecar(), FakeAngareion()
        deps = Deps(angareion=port, sidecar_for=FakeSidecars({}, default=sidecar))
        rc, out, err = run_cli(command, pmo_env, deps=deps)
        assert rc == 2 and 'round 鎖不可用' in out + err
        assert not port.read_calls and not sidecar.pokes
    finally:
        child.stdin.write('\n')
        child.stdin.flush()
        assert child.wait(timeout=10) == 0
        child.stdin.close()
        child.stdout.close()
