import _guard

import os
from pathlib import Path

import pytest
from _pmo_env import PMO_IDENTITY, pmo_env, run_cli
from pmo.receive_queue import ReceiveQueue
from pmo import spool_reader


@pytest.fixture
def cursor_world(pmo_env, monkeypatch, tmp_path):
    root = tmp_path / 'angareion-state'
    root.mkdir(mode=0o700)
    monkeypatch.setenv('ANGAREION_STATE_DIR', str(root))
    cursor = root / f'cursor-{PMO_IDENTITY}.json'
    cursor.write_bytes(b'{"target":{"position":"old"}}')
    os.chmod(cursor, 0o600)
    return pmo_env, root, cursor


def test_cutover_moves_old_cursor_before_reader_starts(cursor_world):
    env, root, cursor = cursor_world
    rc, _, err = run_cli(['inbox', 'cursor-cutover'], env)
    assert rc == 0, err
    retired = root / '.pmo-cursor-retired' / cursor.name
    assert not cursor.exists() and retired.read_bytes() == b'{"target":{"position":"old"}}'
    assert (retired.parent.stat().st_mode & 0o777) == 0o700
    queue = ReceiveQueue(env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    assert queue.cursor() == retired.read_bytes()
    assert queue.db.execute("SELECT value FROM metadata WHERE key='cursor_mode'").fetchone() == ('active',)
    queue.close()
    assert run_cli(['inbox', 'read'], env)[0] == 0


def test_cutover_fsync_failure_never_enables_reader_and_can_retry(cursor_world, monkeypatch):
    from pmo import cursor_cutover
    env, root, cursor = cursor_world
    real_sync = cursor_cutover._sync
    monkeypatch.setattr(cursor_cutover, '_sync', lambda path: (_ for _ in ()).throw(OSError('failed sync')))
    rc, _, err = run_cli(['inbox', 'cursor-cutover'], env)
    assert rc == 2 and '未完成' in err
    assert not cursor.exists()
    rc, _, err = run_cli(['inbox', 'read'], env)
    assert rc == 2 and '尚未完成' in err
    assert not (Path(spool_reader.spool_root()) / PMO_IDENTITY / 'ready.json').exists()
    monkeypatch.setattr(cursor_cutover, '_sync', real_sync)
    assert run_cli(['inbox', 'cursor-cutover'], env)[0] == 0
    assert run_cli(['inbox', 'read'], env)[0] == 0


def test_rollback_restores_committed_snapshot_and_stops_reader(cursor_world):
    env, root, cursor = cursor_world
    assert run_cli(['inbox', 'cursor-cutover'], env)[0] == 0
    queue = ReceiveQueue(env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    updated = b'{"target":{"position":"new"}}'
    queue.accept_remote([], updated, 'now')
    queue.close()
    local = spool_reader.ensure_reader(str(spool_reader.spool_root()), PMO_IDENTITY, configured_identity=PMO_IDENTITY)
    assert Path(local.base, 'ready.json').exists()
    assert run_cli(['inbox', 'cursor-rollback'], env)[0] == 0
    assert cursor.read_bytes() == updated
    assert not Path(local.base, 'ready.json').exists()
    rc, _, err = run_cli(['inbox', 'read'], env)
    assert rc == 2 and '已回退' in err


def test_rollback_refuses_unfinished_queue_and_unread_spool(cursor_world):
    from _aicomm_fakes import make_message, put_local
    env, _, _ = cursor_world
    assert run_cli(['inbox', 'cursor-cutover'], env)[0] == 0
    local = spool_reader.ensure_reader(str(spool_reader.spool_root()), PMO_IDENTITY, configured_identity=PMO_IDENTITY)
    msg = make_message(to=PMO_IDENTITY)
    put_local(Path(local.root), PMO_IDENTITY, msg)
    assert run_cli(['inbox', 'cursor-rollback'], env)[0] == 1
    assert Path(local.base, 'ready.json').exists()
    queue = ReceiveQueue(env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    assert queue.db.execute("SELECT value FROM metadata WHERE key='cursor_mode'").fetchone() == ('active',)
    queue.close()


@pytest.mark.parametrize('sync_point', [1, 2])
def test_cutover_each_directory_sync_failure_keeps_reader_disabled(cursor_world, monkeypatch, sync_point):
    from pmo import cursor_cutover
    env, root, cursor = cursor_world
    real_sync = cursor_cutover._sync
    calls = []
    def fail_at(path):
        calls.append(path)
        if len(calls) == sync_point:
            raise OSError('injected sync failure')
        return real_sync(path)
    monkeypatch.setattr(cursor_cutover, '_sync', fail_at)
    assert run_cli(['inbox', 'cursor-cutover'], env)[0] == 2
    assert not cursor.exists()
    rc, _, err = run_cli(['inbox', 'read'], env)
    assert rc == 2 and '尚未完成' in err
    assert not (Path(spool_reader.spool_root()) / PMO_IDENTITY / 'ready.json').exists()
    monkeypatch.setattr(cursor_cutover, '_sync', real_sync)
    assert run_cli(['inbox', 'cursor-cutover'], env)[0] == 0


def test_rollback_after_cursor_restore_sync_failure_is_retryable(cursor_world, monkeypatch):
    from pmo import cursor_cutover
    env, _, cursor = cursor_world
    assert run_cli(['inbox', 'cursor-cutover'], env)[0] == 0
    local = spool_reader.ensure_reader(str(spool_reader.spool_root()), PMO_IDENTITY, configured_identity=PMO_IDENTITY)
    real_sync = cursor_cutover._sync
    monkeypatch.setattr(cursor_cutover, '_sync', lambda path: (_ for _ in ()).throw(OSError('sync failure')))
    assert run_cli(['inbox', 'cursor-rollback'], env)[0] == 2
    assert cursor.read_bytes() == b'{"target":{"position":"old"}}'
    assert not Path(local.base, 'ready.json').exists()
    assert '已回退' in run_cli(['inbox', 'read'], env)[2]
    monkeypatch.setattr(cursor_cutover, '_sync', real_sync)
    assert run_cli(['inbox', 'cursor-rollback'], env)[0] == 0


def test_rollback_refuses_unfinished_queue(cursor_world):
    env, _, cursor = cursor_world
    assert run_cli(['inbox', 'cursor-cutover'], env)[0] == 0
    queue = ReceiveQueue(env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    queue.accept_local({'id': 'one', 'from': 'sender', 'to': 'pmo', 'content': 'body',
                        'at': '2026-01-01T00:00:00+00:00'}, 'now')
    queue.close()
    assert run_cli(['inbox', 'cursor-rollback'], env)[0] == 1
    assert not cursor.exists()
    queue = ReceiveQueue(env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    assert queue.db.execute("SELECT value FROM metadata WHERE key='cursor_mode'").fetchone() == ('active',)
    queue.close()


def test_absent_initial_snapshot_rollback_leaves_no_cursor(pmo_env, tmp_path, monkeypatch):
    root = tmp_path / 'angareion-state'
    root.mkdir(mode=0o700)
    monkeypatch.setenv('ANGAREION_STATE_DIR', str(root))
    assert run_cli(['inbox', 'cursor-cutover'], pmo_env)[0] == 0
    assert run_cli(['inbox', 'cursor-rollback'], pmo_env)[0] == 0
    assert not (root / f'cursor-{PMO_IDENTITY}.json').exists()


@pytest.mark.parametrize('operation', ['cutover', 'rollback'])
def test_cursor_switch_process_death_at_rename_is_recoverable(cursor_world, monkeypatch, operation):
    import subprocess
    import sys
    env, _, cursor = cursor_world
    monkeypatch.setenv('ANGAREION_IDENTITY', PMO_IDENTITY)
    if operation == 'rollback':
        assert run_cli(['inbox', 'cursor-cutover'], env)[0] == 0
        local = spool_reader.ensure_reader(str(spool_reader.spool_root()), PMO_IDENTITY,
                                           configured_identity=PMO_IDENTITY)
        assert Path(local.base, 'ready.json').exists()
    script = '''
import os, sys
from pmo import cli, cursor_cutover
cursor_cutover._sync = lambda path: os._exit(39)
sys.exit(cli.main(['inbox', 'cursor-' + sys.argv[1]]))
'''
    child = subprocess.run([sys.executable, '-c', script, operation], env=os.environ.copy(), timeout=30)
    assert child.returncode == 39
    queue = ReceiveQueue(env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    mode = queue.db.execute("SELECT value FROM metadata WHERE key='cursor_mode'").fetchone()
    queue.close()
    if operation == 'cutover':
        assert not cursor.exists() and mode is None
        assert '尚未完成' in run_cli(['inbox', 'read'], env)[2]
        assert run_cli(['inbox', 'cursor-cutover'], env)[0] == 0
    else:
        assert cursor.exists() and mode == ('legacy',)
        assert not Path(local.base, 'ready.json').exists()
        assert '已回退' in run_cli(['inbox', 'read'], env)[2]
        assert run_cli(['inbox', 'cursor-rollback'], env)[0] == 0


def test_tick_creates_messages_before_ready_after_cutover(pmo_env, tmp_path, monkeypatch):
    from pmo.fakes import FakeAngareion, FakeSidecar, FakeSidecars
    from pmo.runtime import Deps
    root = tmp_path / 'angareion-state'
    root.mkdir(mode=0o700)
    monkeypatch.setenv('ANGAREION_STATE_DIR', str(root))
    assert run_cli(['inbox', 'cursor-cutover'], pmo_env)[0] == 0
    original = spool_reader._write_ready
    observed = []
    def check(base, identity):
        assert Path(base, 'messages').is_dir()
        assert not Path(base, 'ready.json').exists()
        observed.append('messages-before-ready')
        return original(base, identity)
    monkeypatch.setattr(spool_reader, '_write_ready', check)
    sidecar = FakeSidecar()
    deps = Deps(angareion=FakeAngareion(), sidecar_for=FakeSidecars({}, default=sidecar))
    rc, _, err = run_cli(['tick'], pmo_env, deps=deps)
    assert rc == 0, err
    assert observed == ['messages-before-ready']
    assert Path(spool_reader.spool_root(), PMO_IDENTITY, 'ready.json').exists()


def test_rollback_refuses_unavailable_or_corrupt_spool(cursor_world, monkeypatch):
    env, _, cursor = cursor_world
    assert run_cli(['inbox', 'cursor-cutover'], env)[0] == 0
    monkeypatch.setenv('AICOMM_SPOOL_DIR', 'relative-not-allowed')
    rc, _, _ = run_cli(['inbox', 'cursor-rollback'], env)
    assert rc == 1 and not cursor.exists()
    monkeypatch.delenv('AICOMM_SPOOL_DIR')
    local = spool_reader.ensure_reader(str(spool_reader.spool_root()), PMO_IDENTITY, configured_identity=PMO_IDENTITY)
    Path(local.base, 'read.json').write_text('{broken')
    os.chmod(Path(local.base, 'read.json'), 0o600)
    rc, _, err = run_cli(['inbox', 'cursor-rollback'], env)
    assert rc == 2 and '未完成' in err
    assert Path(local.base, 'ready.json').exists() and not cursor.exists()
    queue = ReceiveQueue(env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    assert queue.db.execute("SELECT value FROM metadata WHERE key='cursor_mode'").fetchone() == ('active',)
    queue.close()


@pytest.mark.parametrize('mode', ['interrupted_cutover', 'legacy'])
def test_cursor_transition_stops_tick_before_watchdog(cursor_world, monkeypatch, mode):
    from datetime import datetime, timezone
    from _pmo_env import TEAM_KEY, fixed_now, seed_team_state
    from pmo import cursor_cutover, teamstate
    from pmo.fakes import FakeAngareion, FakeSidecar, FakeSidecars
    from pmo.runtime import Deps
    env, _, _ = cursor_world
    seed_team_state(env, ticket='demo#45', received_at='2026-01-01T00:00:00Z')
    if mode == 'interrupted_cutover':
        with monkeypatch.context() as fault:
            fault.setattr(cursor_cutover, '_sync', lambda path: (_ for _ in ()).throw(OSError('sync')))
            assert run_cli(['inbox', 'cursor-cutover'], env)[0] == 2
    else:
        assert run_cli(['inbox', 'cursor-cutover'], env)[0] == 0
        assert run_cli(['inbox', 'cursor-rollback'], env)[0] == 0
    sidecar = FakeSidecar()
    deps = Deps(angareion=FakeAngareion(), sidecar_for=FakeSidecars({}, default=sidecar),
                now=fixed_now(datetime(2026, 1, 2, tzinfo=timezone.utc)))
    rc, out, _ = run_cli(['tick'], env, deps=deps)
    assert rc == 2 and '[要本人處理]' in out
    assert not sidecar.pokes and not teamstate.load_state(env.state_dir, TEAM_KEY).get('ack_poke_at')


def test_cutover_invalid_original_cursor_is_error_without_ready(cursor_world):
    env, _, cursor = cursor_world
    cursor.write_text('{broken')
    rc, out, err = run_cli(['inbox', 'cursor-cutover'], env)
    assert rc == 2 and '損壞' in err
    assert cursor.read_text() == '{broken'
    assert not (Path(spool_reader.spool_root()) / PMO_IDENTITY / 'ready.json').exists()


def test_cutover_refuses_symlinked_cursor_before_snapshot_or_external_read(cursor_world):
    env, root, cursor = cursor_world
    outside = root.parent / 'outside-cursor'
    outside.write_bytes(b'{"target":{"position":"secret"}}')
    cursor.unlink()
    cursor.symlink_to(outside)
    rc, _, _ = run_cli(['inbox', 'cursor-cutover'], env)
    assert rc == 2
    assert cursor.is_symlink() and outside.read_bytes() == b'{"target":{"position":"secret"}}'
    queue = ReceiveQueue(env.state_dir / 'receive-queue.sqlite', PMO_IDENTITY)
    assert queue.db.execute("SELECT 1 FROM metadata WHERE key='cursor_present'").fetchone() is None
    queue.close()
    assert not (env.state_dir / f'cursor-{PMO_IDENTITY}.backup').exists()


def test_cutover_refuses_symlinked_state_root_before_moving_cursor(pmo_env, tmp_path, monkeypatch):
    outside = tmp_path / 'outside-state'
    outside.mkdir(mode=0o700)
    cursor = outside / f'cursor-{PMO_IDENTITY}.json'
    cursor.write_bytes(b'{"target":{"position":"old"}}')
    link = tmp_path / 'state-link'
    link.symlink_to(outside, target_is_directory=True)
    monkeypatch.setenv('ANGAREION_STATE_DIR', str(link))
    rc, _, err = run_cli(['inbox', 'cursor-cutover'], pmo_env)
    assert rc == 2 and '目錄不安全' in err
    assert cursor.read_bytes() == b'{"target":{"position":"old"}}'
    assert not (outside / '.pmo-cursor-retired').exists()
    assert not (pmo_env.state_dir / 'receive-queue.sqlite').exists()


def test_unmigrated_original_cursor_stops_tick_before_watchdog(cursor_world):
    from datetime import datetime, timezone
    from _pmo_env import TEAM_KEY, fixed_now, seed_team_state
    from pmo import teamstate
    from pmo.fakes import FakeAngareion, FakeSidecar, FakeSidecars
    from pmo.runtime import Deps
    env, _, cursor = cursor_world
    seed_team_state(env, ticket='demo#45', received_at='2026-01-01T00:00:00Z')
    sidecar = FakeSidecar()
    deps = Deps(angareion=FakeAngareion(), sidecar_for=FakeSidecars({}, default=sidecar),
                now=fixed_now(datetime(2026, 1, 2, tzinfo=timezone.utc)))
    rc, out, _ = run_cli(['tick'], env, deps=deps)
    assert rc == 2 and '舊游標仍在原路徑' in out
    assert cursor.exists() and not sidecar.pokes
    assert not teamstate.load_state(env.state_dir, TEAM_KEY).get('ack_poke_at')
    assert not (Path(spool_reader.spool_root()) / PMO_IDENTITY / 'ready.json').exists()
