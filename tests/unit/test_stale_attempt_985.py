import _guard  # noqa: F401

import pytest

from agora import inflight, store
from test_slow_remote_search_870 import (  # noqa: F401
    background, children, env, paths_, run, search, spawned, stamp, world,
)


def test_c985_1_stale_foreground_records_while_locked_and_success_invalidates(world, spawned, monkeypatch):
    world(1, local=True)
    stamp(7200)
    paths = paths_()
    original = store._note_stale_attempt
    seen = []

    def note(p, say):
        with inflight.hold(p.state) as got:
            seen.append(got)
        original(p, say)

    monkeypatch.setattr(store, '_note_stale_attempt', note)
    messages = []
    store.sync_or_defer(paths, messages.append)
    assert seen == ['busy']
    assert store._stale_attempt(paths) is False
    assert not spawned and not any('還沒完成' in s or '同步紀錄讀不到' in s for s in messages)
    stamp(7200)
    store.sync_or_defer(paths, messages.append)
    assert seen == ['busy', 'busy'] and not spawned


def test_c985_5_stale_attempt_warns_when_recent(world, spawned):
    world(1, local=True)
    stamp(7200)
    paths = paths_()
    (paths.state / 'stale-attempt').write_bytes((paths.state / 'last-sync').read_bytes())
    messages = []
    store.sync_or_defer(paths, messages.append)
    store.sync_or_defer(paths, messages.append)
    assert len(spawned) == 1
    assert sum('還沒完成' in s for s in messages) == 2


@pytest.mark.parametrize('bad', [b'', b'nan', b'\xff'])
def test_c985_6_bad_record_warns_and_is_repaired(world, spawned, bad):
    world(1, local=True)
    stamp(7200)
    paths = paths_()
    (paths.state / 'stale-attempt').write_bytes(bad)
    messages = []
    store.sync_or_defer(paths, messages.append)
    assert any('同步紀錄讀不到或壞了' in s for s in messages)
    assert (paths.state / 'stale-attempt').read_bytes() != bad
    assert not spawned


def test_c985_11_absent_lock_does_not_call_hook(world, spawned, monkeypatch):
    world(1, local=True)
    stamp(7200)
    paths = paths_()
    import contextlib

    @contextlib.contextmanager
    def absent(_):
        yield 'absent'

    monkeypatch.setattr(inflight, 'hold', absent)
    monkeypatch.setattr(store, '_sync_round', lambda *a, **kw: a[2])
    for _ in range(2):
        store.sync_or_defer(paths, lambda s: None)
    assert not (paths.state / 'stale-attempt').exists()
    assert not spawned


def test_c985_2_busy_after_decision_does_not_record(world, spawned, monkeypatch, capsys):
    world(1, local=True)
    stamp(7200)
    paths = paths_()
    original = store.sync

    def race(*args, **kwargs):
        with inflight.hold(paths.state) as got:
            assert got == 'held'
            return original(*args, **kwargs)

    monkeypatch.setattr(store, 'sync', race)
    store.sync_or_defer(paths, lambda s: None)
    assert not (paths.state / 'stale-attempt').exists()
    assert not spawned
    assert '另一個 agora 正在列 Drive' in capsys.readouterr().err
    monkeypatch.setattr(store, 'sync', original)
    store.sync_or_defer(paths, lambda s: None)
    assert (paths.state / 'stale-attempt').exists()
    assert not spawned


def test_c985_2_new_stamp_after_due_check_is_recorded(world, spawned, monkeypatch):
    import contextlib

    world(1, local=True)
    stamp(7200)
    paths = paths_()
    original = inflight.hold
    new_stamp = str(store.now() - 10)

    @contextlib.contextmanager
    def race(state):
        (state / 'last-sync').write_text(new_stamp)
        with original(state) as got:
            yield got

    monkeypatch.setattr(inflight, 'hold', race)
    monkeypatch.setattr(store, '_sync_round', lambda *a, **kw: a[2])
    store.sync_or_defer(paths, lambda s: None)
    assert (paths.state / 'stale-attempt').read_text() == new_stamp


def test_c985_3_other_round_finishing_invalidates_attempt(world, spawned, monkeypatch):
    world(1, local=True)
    stamp(7200)
    paths = paths_()

    original_round = store._sync_round
    def other_round(*args, **kwargs):
        with monkeypatch.context() as nested:
            nested.setattr(store, '_sync_round', original_round)
            nested.setenv('AGORA_NOW', str(store.now() - 7100))
            store.sync(paths, throttle=False, kick=False)
        return args[2]

    monkeypatch.setattr(store, '_sync_round', other_round)
    messages = []
    store.sync_or_defer(paths, messages.append)
    assert store._stale_attempt(paths) is False
    assert not any('還沒完成' in s for s in messages)


def test_c985_2_completed_before_due_check_does_not_record(world, spawned, monkeypatch):
    world(1, local=True)
    stamp(7200)
    paths = paths_()
    original = store.sync

    def race(*args, **kwargs):
        (paths.state / 'last-sync').write_text(str(store.now()))
        return original(*args, **kwargs)

    monkeypatch.setattr(store, 'sync', race)
    store.sync_or_defer(paths, lambda s: None)
    assert not (paths.state / 'stale-attempt').exists()
    assert not spawned


def test_c985_7_child_loses_lock_then_retry_after_window(world, spawned, env, capsys):
    import os
    import time
    from agora import sync_child
    from _deadline_744_world import calls

    world(1, local=True)
    stamp(7200)
    paths = paths_()
    last = paths.state / 'last-sync'
    (paths.state / 'stale-attempt').write_bytes(last.read_bytes())
    before = last.read_bytes()
    messages = []
    store.sync_or_defer(paths, messages.append)
    assert len(spawned) == 1
    with inflight.hold(paths.state) as got:
        assert got == 'held'
        assert sync_child.main(['--background']) == 0
    assert calls(env) == []
    store.sync_or_defer(paths, messages.append)
    assert len(spawned) == 1
    attempt = paths.state / 'bg-sync-attempt'
    old = time.time() - store.background_sync_interval_seconds() - 1     # #1044: max(BG_SYNC_RETRY_S, the throttle)
    os.utime(attempt, (old, old))
    store.sync_or_defer(paths, messages.append)
    assert len(spawned) == 2
    assert sync_child.main(['--background']) == 0
    assert last.read_bytes() != before
    capsys.readouterr()


def test_c985_11_flock_failure_two_foreground_searches(world, background, monkeypatch, run, env):
    import os
    from _deadline_744_world import calls

    world(1, local=True)
    stamp(7200)
    paths = paths_()
    real_flock = inflight.fcntl.flock
    state_stat = paths.state.stat()
    def broken(fd, operation):
        stat = os.fstat(fd if isinstance(fd, int) else fd.fileno())
        if (stat.st_dev, stat.st_ino) == (state_stat.st_dev, state_stat.st_ino):
            raise OSError('injected flock failure')
        return real_flock(fd, operation)
    monkeypatch.setattr(inflight.fcntl, 'flock', broken)
    monkeypatch.setenv('FAKE_RCLONE_FAIL', '-R')
    for _ in range(2):
        code, _, err = search(run)
        assert code == 0
        assert '連不上 Drive' in err
        assert '同步紀錄' not in err and '還沒完成' not in err
    assert sum('-R' in c for c in calls(env)) == 2
    assert not (paths.state / 'stale-attempt').exists()
    assert not (paths.state / 'bg-sync-attempt').exists()


def test_c985_9_remote_show_during_real_background_listing(world, children, monkeypatch, run, env, tmp_path):
    import os
    import select
    import signal
    from agora import inflight

    ulid = world(1, local=True)[0]
    paths = paths_()
    remote = env / 'agora' / 'sessions' / ulid / 'session.md'
    old = remote.read_text()
    remote.write_text(old.replace('## user\n', '## user\nremote-new-content\n', 1))
    code, out, _ = run('show', 'session', f'agora:{ulid}', '--local-only')
    assert code == 0 and 'remote-new-content' not in out
    stamp(7200)
    (paths.state / 'stale-attempt').write_bytes((paths.state / 'last-sync').read_bytes())
    fifo = tmp_path / 'ready.fifo'
    pidfile = tmp_path / 'listing.pid'
    os.mkfifo(fifo)
    fd = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    monkeypatch.setenv('FAKE_RCLONE_DELAY_MATCH', '-R')
    monkeypatch.setenv('FAKE_RCLONE_DELAY_SECONDS', '600')
    monkeypatch.setenv('FAKE_RCLONE_DELAY_PID', str(pidfile))
    monkeypatch.setenv('FAKE_RCLONE_READY_FIFO', str(fifo))
    listing_pid = None
    try:
        code, _, err = search(run)
        assert code == 0 and '還沒完成' in err and len(children) == 1
        assert select.select([fd], [], [], 30)[0], 'background listing did not arrive'
        assert os.read(fd, 100).strip() == b'ready'
        listing_pid = int(pidfile.read_text())
        assert children[0].poll() is None
        with inflight.hold(paths.state) as got:
            assert got == 'busy'
        for key in ('FAKE_RCLONE_DELAY_MATCH', 'FAKE_RCLONE_DELAY_SECONDS',
                    'FAKE_RCLONE_DELAY_PID', 'FAKE_RCLONE_READY_FIFO'):
            monkeypatch.delenv(key)
        code, out, err = run('show', 'session', f'agora:{ulid}', '--remote')
        assert code == 0 and 'remote-new-content' in out
        assert '另一個 agora' not in err and '還沒完成' not in err
        monkeypatch.setenv('FAKE_RCLONE_FAIL', '--config')
        code, out, err = run('show', 'session', f'agora:{ulid}', '--remote')
        assert code != 0 and out == ''
    finally:
        os.close(fd)
        if listing_pid is not None:
            try:
                os.kill(listing_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if children:
            children[0].wait(timeout=60)


def test_c985_4_killed_foreground_next_search_recovers(world, children, monkeypatch, run, tmp_path):
    import os
    import select
    import signal
    import subprocess
    import sys

    world(1, local=True)
    stamp(7200)
    paths = paths_()
    last = paths.state / 'last-sync'
    before = last.read_bytes()
    fifo = tmp_path / 'foreground-ready'
    os.mkfifo(fifo)
    fd = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    monkeypatch.setenv('FAKE_RCLONE_DELAY_MATCH', '-R')
    monkeypatch.setenv('FAKE_RCLONE_DELAY_SECONDS', '600')
    monkeypatch.setenv('FAKE_RCLONE_READY_FIFO', str(fifo))
    proc = subprocess.Popen([sys.executable, '-m', 'agora.cli', 'search', 'session', '--json'],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        assert select.select([fd], [], [], 30)[0]
        assert os.read(fd, 100).strip() == b'ready'
        assert (paths.state / 'stale-attempt').read_bytes() == before
        os.killpg(proc.pid, signal.SIGKILL)
        assert proc.wait(timeout=30) != 0
    finally:
        os.close(fd)
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=30)
    for key in ('FAKE_RCLONE_DELAY_MATCH', 'FAKE_RCLONE_DELAY_SECONDS', 'FAKE_RCLONE_READY_FIFO'):
        monkeypatch.delenv(key)
    code, _, err = search(run)
    assert code == 0 and '還沒完成' in err and len(children) == 1
    assert children[0].wait(timeout=120) == 0
    assert last.read_bytes() != before
    code, _, err = search(run)
    assert code == 0 and '還沒完成' not in err


def test_c985_8_overlapping_strict_timeouts_then_background(world, children, monkeypatch, run, tmp_path):
    import os
    import select
    import subprocess
    import sys

    world(1, local=True)
    stamp(7200)
    paths = paths_()
    last = paths.state / 'last-sync'
    before = last.read_bytes()
    (paths.state / 'stale-attempt').write_bytes(before)
    processes = []
    fds = []
    try:
        for i in range(2):
            fifo = tmp_path / f'strict-{i}'
            os.mkfifo(fifo)
            fd = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
            fds.append(fd)
            child_env = dict(os.environ)
            child_env.update(FAKE_RCLONE_DELAY_MATCH='-R', FAKE_RCLONE_DELAY_SECONDS='600',
                             FAKE_RCLONE_READY_FIFO=str(fifo), AGORA_REMOTE_DEADLINE_SECONDS='20',
                             # #1044: a `--strict` round that stops offers the whole round to a background
                             # child of its own; this test counts the parent's children only, so keep the
                             # two strict guests from starting theirs (the offer itself is
                             # test_show_targeted_1044.test_c5_search_strict_offers_background_sync_on_stop).
                             # R3 (PM ruling): no separate real-child integration test - the unstable timing is
                             # not worth it. The default-mode shape is already held by
                             # test_slow_remote_search_870.py::test_c870_6_the_child_holds_inflight_while_it_lists_and_a_search_meanwhile_starts_no_second_one
                             # (a real child holds `inflight` while it lists; a plain `search` meanwhile prints
                             # the "另一個 agora" line, answers from the local index, exits 0 and starts nothing).
                             AGORA_SYNC='inline')
            proc = subprocess.Popen([sys.executable, '-m', 'agora.cli', 'search', 'session', '--strict'],
                                    env=child_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
            processes.append(proc)
            assert select.select([fd], [], [], 15)[0]
            assert os.read(fd, 100).strip() == b'ready'
        assert all(p.poll() is None for p in processes)
        code, _, err = search(run)
        assert code == 0 and '還沒完成' in err and '另一個 agora' in err and not children
        for proc in processes:
            proc.communicate(timeout=40)
            assert proc.returncode == 11
        assert last.read_bytes() == before
        code, _, err = search(run)
        assert code == 0 and '還沒完成' in err and len(children) == 1
        assert children[0].wait(timeout=120) == 0
        assert last.read_bytes() != before
    finally:
        for fd in fds:
            os.close(fd)
        for proc in processes:
            try:
                proc.communicate(timeout=40)
            except subprocess.TimeoutExpired:
                import signal
                os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate(timeout=30)


@pytest.mark.parametrize('command', ['strict', 'show', 'show-no-sync', 'delete', 'edit', 'push', 'push-all', 'pull', 'search-no-sync', 'show-local'])
def test_c985_10_other_commands_ignore_records(world, background, monkeypatch, run, env, tmp_path, command, spawned):
    import shutil

    ulid = world(1, local=True)[0]
    stamp(7200)
    paths = paths_()
    monkeypatch.setenv('AGORA_NOW', '1900000000')
    sid = f'agora:{ulid}'
    commands = {
        'strict': ('search', 'session', '--strict', '--json'),
        'show': ('show', 'session', sid),
        'show-no-sync': ('show', 'session', sid, '--no-sync'),
        'delete': ('delete', 'session', sid, '--yes'),
        'edit': ('edit', 'session', sid, '--expect-tags', '[]', '--add-tag', 'example:test'),
        'push': ('push', 'session', sid),
        'push-all': ('push', 'session', '--all'),
        'pull': ('pull', 'session', sid),
        'search-no-sync': ('search', 'session', '--no-sync', '--json'),
        'show-local': ('show', 'session', sid, '--local-only'),
    }
    roots = [paths.cache, paths.state, env]
    backup = tmp_path / 'snapshot'
    backup.mkdir()
    for i, root in enumerate(roots):
        shutil.copytree(root, backup / str(i))
    answers = []
    for has_record in (False, True):
        for i, root in enumerate(roots):
            shutil.rmtree(root)
            shutil.copytree(backup / str(i), root)
        record = paths.state / 'stale-attempt'
        if has_record:
            record.write_bytes((paths.state / 'last-sync').read_bytes())
        answers.append(run(*commands[command]))
        assert record.exists() is has_record
        if command == 'show':
            # #1044 D-1044-1: a due `show` hands the whole round to the background child (and only `show`
            # here); it still never reads or writes the stale-attempt record.
            assert (paths.state / 'bg-sync-attempt').exists() and len(spawned) == len(answers)
        else:
            assert not (paths.state / 'bg-sync-attempt').exists() and not spawned
    assert answers[0][0] == 0, (command, answers[0])
    assert answers[0] == answers[1]


@pytest.mark.parametrize('route', ['busy', 'recent', 'spawn-fails'])
def test_c985_5_warning_on_all_local_return_routes(world, background, monkeypatch, route):
    world(1, local=True)
    stamp(7200)
    paths = paths_()
    (paths.state / 'stale-attempt').write_bytes((paths.state / 'last-sync').read_bytes())
    monkeypatch.setenv('FAKE_RCLONE_FAIL', '-R')
    monkeypatch.setattr(store, '_spawn_background_sync', lambda p: False)
    messages = []
    if route == 'recent':
        (paths.state / 'bg-sync-attempt').touch()
    if route == 'busy':
        with inflight.hold(paths.state) as got:
            assert got == 'held'
            store.sync_or_defer(paths, messages.append)
    else:
        store.sync_or_defer(paths, messages.append)
    assert any('還沒完成' in s for s in messages)


def test_c985_6_unreadable_and_unwritable_warns_without_escaping(world, spawned, monkeypatch):
    from pathlib import Path
    world(1, local=True)
    stamp(7200)
    paths = paths_()
    record = paths.state / 'stale-attempt'
    record.touch()
    real_read = Path.read_bytes
    def unreadable(path):
        if path == record:
            raise PermissionError('injected')
        return real_read(path)
    real_write = store.write_atomic
    def unwritable(path, text):
        if path == record:
            raise PermissionError('injected')
        return real_write(path, text)
    monkeypatch.setattr(Path, 'read_bytes', unreadable)
    monkeypatch.setattr(store, 'write_atomic', unwritable)
    monkeypatch.setenv('FAKE_RCLONE_FAIL', '-R')
    messages = []
    store.sync_or_defer(paths, messages.append)
    assert any('同步紀錄讀不到或壞了' in s for s in messages)
    assert any('寫不進同步紀錄' in s for s in messages)
    assert not spawned


def test_c985_5_rate_limited_first_search_and_retry(world, spawned, monkeypatch, run):
    world(1, local=True)
    stamp(7200)
    monkeypatch.setenv('FAKE_RCLONE_FAIL', '-R')
    monkeypatch.setenv('FAKE_RCLONE_FAIL_MESSAGE', 'googleapi: Error 429: Rate Limit Exceeded, rateLimitExceeded')
    code, _, err = search(run)
    assert code == 0 and '還沒完成' in err and '遠端限流中' in err
    assert store._stale_attempt(paths_()) is True
    code, _, err = search(run)
    assert code == 0 and '還沒完成' in err and len(spawned) == 1


def test_c985_6_record_directory_warns_and_does_not_escape(world, spawned, monkeypatch, run):
    world(1, local=True)
    stamp(7200)
    paths = paths_()
    (paths.state / 'stale-attempt').mkdir()
    monkeypatch.setenv('FAKE_RCLONE_FAIL', '-R')
    code, _, err = search(run)
    assert code == 0
    assert '同步紀錄讀不到或壞了' in err and '寫不進同步紀錄' in err
    assert not spawned


def test_c985_5_inline_offline_and_repeated_child_failure_warn(world, spawned, monkeypatch, run, capsys):
    import os
    import time
    from agora import sync_child
    world(1, local=True)
    stamp(7200)
    paths = paths_()
    (paths.state / 'stale-attempt').write_bytes((paths.state / 'last-sync').read_bytes())
    monkeypatch.setenv('FAKE_RCLONE_FAIL', '-R')
    monkeypatch.setenv('AGORA_SYNC', 'inline')
    code, _, err = search(run)
    assert code == 0 and '連不上 Drive' in err and '還沒完成' in err
    monkeypatch.delenv('AGORA_SYNC')
    for _ in range(2):
        attempt = paths.state / 'bg-sync-attempt'
        if attempt.exists():
            old = time.time() - store.background_sync_interval_seconds() - 1     # #1044: max(BG_SYNC_RETRY_S, the throttle)
            os.utime(attempt, (old, old))
        code, _, err = search(run)
        assert code == 0 and '還沒完成' in err
        assert sync_child.main(['--background']) == 0
        capsys.readouterr()
    assert len(spawned) == 2


def test_c985_1_stamp_bytes_are_copied_without_newline_conversion(world, spawned, monkeypatch):
    world(1, local=True)
    paths = paths_()
    value = f"{store.now() - 7200}\r\n".encode()
    (paths.state / 'last-sync').write_bytes(value)
    monkeypatch.setenv('FAKE_RCLONE_FAIL', '-R')
    store.sync_or_defer(paths, lambda s: None)
    assert (paths.state / 'stale-attempt').read_bytes() == value
    assert store._stale_attempt(paths) is True
