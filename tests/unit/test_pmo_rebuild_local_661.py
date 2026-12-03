import _guard

from pathlib import Path
import pytest
from _pmo_env import (pmo_env, PMO_IDENTITY, SECRETARY_IDENTITY, DISPATCH_CHANNEL,
                      ULID_1, VALID_WORK_BODY, seed_item, run_cli)
from _aicomm_fakes import make_message, put_local
from pmo import ledger, spool_reader
from pmo.receive_queue import ReceiveQueue


def setup_local(env):
    env.state_dir.mkdir(parents=True, exist_ok=True)
    queue = ReceiveQueue(env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    queue.initialize_cursor(None)
    msg = make_message(identity=SECRETARY_IDENTITY, to=PMO_IDENTITY, channel=DISPATCH_CHANNEL,
                       content=VALID_WORK_BODY, message_id=ULID_1)
    queue.accept_local(msg, '2026-01-02T00:01:00+00:00')
    return queue, msg


def test_rebuild_local_queue_restores_work_and_confirmed_ack_without_resend(pmo_env):
    queue, _ = setup_local(pmo_env)
    queue.set_stage(ULID_1, 'ack', 'sent', {'outgoing_id': '01ARZ3NDEKTSV4RRFFQ69G5FAV', 'at': '2026-01-02T00:02:00Z'})
    before = queue.cursor()
    queue.close()
    rc, out, err = run_cli(['inbox', 'rebuild'], pmo_env)
    assert rc == 0, err
    item = ledger.load_state(pmo_env.state_dir)['items'][ULID_1]
    assert item['ack_at'] == '2026-01-02T00:02:00Z'
    assert item['received_at'] == '2026-01-02T00:01:00+00:00'
    assert '[warn]' in out and not pmo_env.sends()
    queue = ReceiveQueue(pmo_env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    assert queue.cursor() == before and queue.get_stage(ULID_1, 'ack')[0] == 'sent'
    queue.close()


def test_rebuild_preserves_human_edited_local_item(pmo_env):
    queue, _ = setup_local(pmo_env)
    queue.close()
    seed_item(pmo_env, title='人工標題', schedule='立即開工', issue='demo#99', notes='人工備註', team='manual-team')
    before = ledger.load_state(pmo_env.state_dir)['items'][ULID_1]
    assert run_cli(['inbox', 'rebuild'], pmo_env)[0] == 0
    assert ledger.load_state(pmo_env.state_dir)['items'][ULID_1] == before
    assert not pmo_env.sends()


def test_rebuild_dry_run_reads_local_but_does_not_write_ledger_or_queue(pmo_env):
    queue, _ = setup_local(pmo_env)
    db_before = (pmo_env.state_dir / 'receive-queue.sqlite').read_bytes()
    queue.close()
    rc, out, err = run_cli(['inbox', 'rebuild', '--dry-run'], pmo_env)
    assert rc == 0, err
    assert ULID_1 in out and '[dry-run]' in out and '[warn]' in out
    assert not pmo_env.inbox_file().exists() and not pmo_env.sends()
    assert (pmo_env.state_dir / 'receive-queue.sqlite').read_bytes() == db_before


def test_rebuild_spool_only_preserves_unread_and_warns_incomplete(pmo_env, monkeypatch):
    monkeypatch.setenv('ANGAREION_IDENTITY', PMO_IDENTITY)
    root = Path(spool_reader.spool_root())
    local = spool_reader.ensure_reader(str(root), PMO_IDENTITY, configured_identity=PMO_IDENTITY)
    msg = make_message(identity=SECRETARY_IDENTITY, to=PMO_IDENTITY, channel=DISPATCH_CHANNEL,
                       content=VALID_WORK_BODY, message_id=ULID_1)
    path = put_local(root, PMO_IDENTITY, msg)
    rc, out, err = run_cli(['inbox', 'rebuild'], pmo_env)
    assert rc == 0, err
    assert ULID_1 in ledger.load_state(pmo_env.state_dir)['items']
    assert path.exists() and local.load_state() == {} and '[warn]' in out
    assert not pmo_env.sends()


def test_rebuild_does_not_accept_unresolved_conflicting_spool_body(pmo_env, monkeypatch):
    monkeypatch.setenv('ANGAREION_IDENTITY', PMO_IDENTITY)
    queue, msg = setup_local(pmo_env)
    queue.accept_remote([dict(msg, content=VALID_WORK_BODY.replace('修復測試', '衝突測試'))], b'{}', 'later')
    queue.close()
    root = Path(spool_reader.spool_root())
    spool_reader.ensure_reader(str(root), PMO_IDENTITY, configured_identity=PMO_IDENTITY)
    put_local(root, PMO_IDENTITY, msg)
    rc, out, err = run_cli(['inbox', 'rebuild'], pmo_env)
    assert rc == 0, err
    assert ULID_1 not in ledger.load_state(pmo_env.state_dir)['items']
    assert '[warn]' in out and not pmo_env.sends()


def test_rebuild_does_not_redeliver_already_processed_local_work(pmo_env):
    queue, _ = setup_local(pmo_env)
    queue.set_stage(ULID_1, 'done', 'done')
    queue.close()
    assert run_cli(['inbox', 'rebuild'], pmo_env)[0] == 0
    rc, out, err = run_cli(['inbox', 'read'], pmo_env)
    assert rc == 0, err
    assert '[inbox] 沒有新信件' in out
    assert ULID_1 not in out and '收到新工作' not in out and '[ack]' not in out
    assert not pmo_env.sends()
    queue = ReceiveQueue(pmo_env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    assert queue.get_stage(ULID_1, 'done') == ('done', None)
    queue.close()


def _snapshot_tree(root):
    return {str(path.relative_to(root)): ('dir' if path.is_dir() else path.read_bytes())
            for path in root.rglob('*') if not path.is_symlink()}


def test_dry_run_without_round_or_spool_lock_does_not_write_any_file(pmo_env, monkeypatch):
    monkeypatch.setenv('ANGAREION_IDENTITY', PMO_IDENTITY)
    queue, msg = setup_local(pmo_env)
    queue.close()
    root = Path(spool_reader.spool_root())
    local = spool_reader.ensure_reader(str(root), PMO_IDENTITY, configured_identity=PMO_IDENTITY)
    put_local(root, PMO_IDENTITY, msg)
    assert not (pmo_env.state_dir / 'receive-round.lock').exists()
    assert not Path(local.base, 'read.lock').exists()
    before = _snapshot_tree(pmo_env.tmp_path)
    home_before = _snapshot_tree(Path.home())
    rc, out, err = run_cli(['inbox', 'rebuild', '--dry-run'], pmo_env)
    assert rc == 0, err
    assert ULID_1 in out and '[dry-run]' in out
    assert _snapshot_tree(pmo_env.tmp_path) == before
    assert _snapshot_tree(Path.home()) == home_before


def test_dry_run_existing_lock_timeout_does_not_write(pmo_env, monkeypatch):
    import os
    import subprocess
    import sys
    from pmo import rebuild
    pmo_env.state_dir.mkdir(parents=True, exist_ok=True)
    lock = pmo_env.state_dir / 'receive-round.lock'
    script = '''
import sys
from pathlib import Path
from pmo._lock import path_lock
with path_lock(Path(sys.argv[1]), secure=True):
    print('locked', flush=True)
    sys.stdin.readline()
'''
    child = subprocess.Popen([sys.executable, '-c', script, str(lock)], env=os.environ.copy(),
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == 'locked'
        before = _snapshot_tree(pmo_env.tmp_path)
        monkeypatch.setattr(rebuild, 'DRY_RUN_LOCK_TIMEOUT', 0.05)
        rc, out, err = run_cli(['inbox', 'rebuild', '--dry-run'], pmo_env)
        assert rc == 2 and '失敗' in err
        assert _snapshot_tree(pmo_env.tmp_path) == before
    finally:
        child.stdin.write('\n')
        child.stdin.flush()
        assert child.wait(timeout=10) == 0
        child.stdin.close()
        child.stdout.close()


@pytest.mark.parametrize('kind', ['symlink', 'mode', 'owner'])
def test_dry_run_refuses_unsafe_existing_round_lock_without_writes(pmo_env, monkeypatch, kind):
    import os
    from pmo import _lock
    pmo_env.state_dir.mkdir(parents=True, exist_ok=True)
    lock = pmo_env.state_dir / 'receive-round.lock'
    if kind == 'symlink':
        target = pmo_env.tmp_path / 'outside'
        target.write_text('unchanged')
        lock.symlink_to(target)
    else:
        lock.touch(mode=0o600)
        if kind == 'mode':
            lock.chmod(0o666)
        else:
            monkeypatch.setattr(_lock.os, 'geteuid', lambda: -1)
    before = _snapshot_tree(pmo_env.tmp_path)
    rc, _, err = run_cli(['inbox', 'rebuild', '--dry-run'], pmo_env)
    assert rc == 2 and '失敗' in err
    assert _snapshot_tree(pmo_env.tmp_path) == before
    if kind == 'symlink':
        assert target.read_text() == 'unchanged'


def test_non_dry_run_rebuild_creates_round_lock(pmo_env):
    assert not (pmo_env.state_dir / 'receive-round.lock').exists()
    assert run_cli(['inbox', 'rebuild'], pmo_env)[0] == 0
    lock = pmo_env.state_dir / 'receive-round.lock'
    assert lock.exists() and (lock.stat().st_mode & 0o777) == 0o600


def test_rebuild_does_not_apply_call_ack_for_unresolved_conflict(pmo_env, monkeypatch):
    from pmo import rebuild
    queue, msg = setup_local(pmo_env)
    queue.accept_remote([dict(msg, content=VALID_WORK_BODY.replace('修復測試', '衝突測試'))], b'{}', 'later')
    queue.close()
    monkeypatch.setattr(rebuild, 'collect_call_acks', lambda *args: {ULID_1: '2026-01-02T00:02:00Z'})
    rc, out, err = run_cli(['inbox', 'rebuild'], pmo_env)
    assert rc == 0, err
    state = ledger.load_state(pmo_env.state_dir)
    assert ULID_1 not in state['items'] and ULID_1 not in state['notified']['call']
    assert '[warn]' in out and not pmo_env.sends()


def test_dry_run_rejects_unsafe_reentrant_existing_lock(pmo_env):
    from pmo._lock import path_lock
    pmo_env.state_dir.mkdir(parents=True, exist_ok=True)
    lock = pmo_env.state_dir / 'receive-round.lock'
    lock.touch(mode=0o600)
    lock.chmod(0o666)
    with path_lock(lock):
        before = _snapshot_tree(pmo_env.tmp_path)
        rc, _, err = run_cli(['inbox', 'rebuild', '--dry-run'], pmo_env)
        assert rc == 2 and '失敗' in err
        assert _snapshot_tree(pmo_env.tmp_path) == before


def test_dry_run_rejects_replaced_reentrant_lock_path(pmo_env):
    from pmo._lock import path_lock
    pmo_env.state_dir.mkdir(parents=True, exist_ok=True)
    lock = pmo_env.state_dir / 'receive-round.lock'
    target = pmo_env.tmp_path / 'outside'
    target.write_text('untouched')
    with path_lock(lock, secure=True):
        lock.unlink()
        lock.symlink_to(target)
        before = _snapshot_tree(pmo_env.tmp_path)
        rc, _, err = run_cli(['inbox', 'rebuild', '--dry-run'], pmo_env)
        assert rc == 2 and '失敗' in err
        assert target.read_text() == 'untouched'
        assert _snapshot_tree(pmo_env.tmp_path) == before


def test_rebuild_fills_missing_confirmed_ack_without_erasing_manual_fields(pmo_env):
    queue, _ = setup_local(pmo_env)
    queue.set_stage(ULID_1, 'ack', 'sent', {'outgoing_id': '01ARZ3NDEKTSV4RRFFQ69G5FAV', 'at': '2026-01-02T00:02:00Z'})
    queue.close()
    seed_item(pmo_env, title='人工標題', schedule='立即開工', issue='demo#99', ack_at=None)
    assert run_cli(['inbox', 'rebuild'], pmo_env)[0] == 0
    item = ledger.load_state(pmo_env.state_dir)['items'][ULID_1]
    assert item['title'] == '人工標題' and item['schedule'] == '立即開工' and item['issue'] == 'demo#99'
    assert item['ack_at'] == '2026-01-02T00:02:00Z'
    assert not pmo_env.sends()
