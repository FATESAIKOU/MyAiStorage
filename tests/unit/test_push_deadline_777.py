import _guard

import json
from types import SimpleNamespace

import pytest

from agora import background, cache, cli, deadline, store
from agora.errors import InputError
from test_cache import drive, _header, sessions_on  # noqa: F401
from test_upload_batch import env, _stage  # noqa: F401


class Clock:
    def __init__(self):
        self.value = 0.0

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


def test_push_budget_setting_is_checked_only_for_push(monkeypatch):
    args = SimpleNamespace(action='push', no_sync=False)
    monkeypatch.delenv(deadline.PUSH_ENV, raising=False)
    cli._prepare_deadlines(args, False)
    assert args.deadline.budget() == 240
    monkeypatch.setenv(deadline.PUSH_ENV, '73')
    cli._prepare_deadlines(args, False)
    assert args.deadline.budget() == 73
    monkeypatch.setenv(deadline.PUSH_ENV, 'invalid')
    with pytest.raises(InputError):
        cli._prepare_deadlines(args, False)
    cli._prepare_deadlines(SimpleNamespace(action='pull', no_sync=False), False)


@pytest.mark.parametrize('value', ['0', '-1', 'nan', 'inf', '86401'])
def test_bad_push_budget_fails_before_recovery(monkeypatch, capsys, value):
    monkeypatch.setenv(deadline.PUSH_ENV, value)
    monkeypatch.setattr(cli, 'recover_pending', lambda *a, **kw: pytest.fail('recovery started'))
    assert cli.main(['push', 'session', '01ARZ3NDEKTSV4RRFFQ69G5FAV']) == 1
    assert deadline.PUSH_ENV in capsys.readouterr().err


def test_push_only_selected_outbox_and_done_are_touched(drive):
    paths = store.Paths.from_env()
    first, other = _header(), _header()
    a, b = first['id'][6:], other['id'][6:]
    store.stage(paths, first, '## user\na\n', b'a')
    store.stage(paths, other, '## user\nb\n', b'b')
    (paths.outbox / b).rename(paths.outbox / ('.done-' + b))
    assert cache.push(paths, [a.lower(), 'agora:' + a], {}) == (1, 0)
    assert (sessions_on(drive) / a / 'session.md').exists()
    assert not (sessions_on(drive) / b).exists()
    assert (paths.outbox / ('.done-' + b)).exists()


def test_wait_for_lock_uses_remaining_budget_and_reports_holder(monkeypatch, tmp_path):
    clock = Clock()
    d = deadline.Deadline(.45, clock=clock)
    waits = []
    monkeypatch.setattr(store, 'hold_upload_lock', lambda paths: None)
    monkeypatch.setattr(store, 'upload_holder_snapshot', lambda paths: '持有者未知')
    def sleep(sec):
        waits.append(sec)
        clock.advance(sec)
        assert len(waits) <= 10, 'the wait for the lock ignored the deadline'   # a guard, not a hang
    monkeypatch.setattr(cache.time, 'sleep', sleep)
    monkeypatch.setattr(store, 'push_outbox', lambda *a, **kw: pytest.fail('work started'))
    with pytest.raises(store.DeadlineExceeded) as caught:
        cache.push(store.Paths.from_env(), [], {}, deadline=d)
    assert caught.value.op == '等鎖' and caught.value.holder == '持有者未知'
    assert waits == pytest.approx([.2, .2, .05])


def test_owner_and_diagnostic_are_separate_and_snapshot_may_be_stale(monkeypatch):
    paths = store.Paths.from_env()
    monkeypatch.setattr(store.time, 'time', lambda: 1000)
    monkeypatch.setenv('AGORA_LEASE_OWNER', 'worker-test')
    monkeypatch.setenv('AGORA_LEASE_HOST', 'host-test')
    lock = store.hold_upload_lock(paths)
    try:
        background._record_owner(lock)
        owner = background.uploader_owner(paths)
        data = json.loads((paths.state / 'upload.lock.info').read_text())
        assert data['pid'] > 0 and data['started'] == 1000
        assert owner == 'worker-test'
        assert (paths.state / 'upload.lock').read_text() == 'agora-uploader-owner/2 worker-test host-test\n'
        monkeypatch.setattr(store.time, 'time', lambda: 1010)
        assert '10 秒' in store.upload_holder_snapshot(paths)
        assert '快照可能過期' in store.upload_holder_snapshot(paths)
    finally:
        lock.close()
    assert not (paths.state / 'upload.lock.info').exists()
    assert '未知' in store.upload_holder_snapshot(paths)


def test_deadline_during_session_copy_keeps_unconfirmed_outbox(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid = _stage(paths)
    clock = Clock()
    d = deadline.Deadline(3, clock=clock)
    drive = store.Drive(paths, deadline=d)
    real = store._copy_batch
    calls = []
    def copy(drive, paths, names, **kw):
        calls.append(list(names))
        if any(n.endswith('/session.md') for n in names):
            clock.advance(3)
            drive.check_deadline()
        return real(drive, paths, names, **kw)
    monkeypatch.setattr(store, '_copy_batch', copy)
    with pytest.raises(store.DeadlineExceeded) as caught:
        store.upload_batch(drive, paths, selected={ulid})
    assert caught.value.op == 'copy session.md'
    assert any('/seg-' in n for n in calls[0])
    assert (paths.outbox / ulid).is_dir()


def test_push_marker_reports_stage_and_total_outbox(monkeypatch, capsys):
    paths = store.Paths.from_env()
    paths.outbox.mkdir(parents=True)
    (paths.outbox / '.done-01ARZ3NDEKTSV4RRFFQ69G5FAV').mkdir()
    def fail(*args, **kwargs):
        raise store.DeadlineExceeded('expired', op='確認列表', budget=240, elapsed=240)
    monkeypatch.setattr(cache, 'push', fail)
    assert cli.main(['push', 'session', '01ARZ3NDEKTSV4RRFFQ69G5FAV']) == 11
    err = capsys.readouterr().err
    assert err.count('agora-deadline push ') == 1
    assert 'budget_seconds=240 elapsed_seconds=240' in err
    assert '確認列表' in err and 'outbox 1 筆' in err


@pytest.mark.parametrize('phase', ['copy raw', 'copy session.md', '確認列表'])
def test_timeout_each_phase_keeps_unconfirmed_outbox(env, monkeypatch, phase):
    paths = store.Paths.from_env()
    ulid = _stage(paths)
    clock = Clock()
    d = deadline.Deadline(10, clock=clock)
    drive = store.Drive(paths, deadline=d)
    calls = []
    real_copy, real_listing = store._copy_batch, store._listing_with_md5
    real_look = store._confirmation_look
    def copy(drive, paths, names, **kw):
        calls.append(drive.stage_now)
        if drive.stage_now == phase:
            clock.advance(10)
        drive.check_deadline()
        return real_copy(drive, paths, names, **kw)
    def listing(drive):
        if drive.stage_now == phase:
            clock.advance(10)
        drive.check_deadline()
        return real_listing(drive)
    def look(drive, looked_at):
        # C-2 (#817): the confirmation is a directed look now; the phase budget runs out here.
        if drive.stage_now == phase:
            clock.advance(10)
        drive.check_deadline()
        return real_look(drive, looked_at)
    monkeypatch.setattr(store, '_copy_batch', copy)
    monkeypatch.setattr(store, '_listing_with_md5', listing)
    monkeypatch.setattr(store, '_confirmation_look', look)
    with pytest.raises(store.DeadlineExceeded) as caught:
        store.upload_batch(drive, paths, selected={ulid})
    assert caught.value.op == phase
    assert (paths.outbox / ulid).is_dir()
    if phase == 'copy raw':
        assert calls == ['copy raw']
    if phase == 'copy session.md':
        assert calls == ['copy raw', 'copy session.md']


@pytest.fixture
def time_limit():
    """Fails the test by assertion when it runs past two minutes, instead of hanging the run."""
    import signal

    def expired(signum, frame):
        raise AssertionError('the test ran past its time limit')
    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(120)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, previous)


def test_real_hung_background_process_is_killed_and_retry_succeeds(env, monkeypatch, tmp_path, time_limit):
    import math
    import os
    import subprocess
    from pathlib import Path

    real_communicate = store._communicate
    def finite_limit(cmd, timeout):          # every rclone wait, setup included, must have a finite limit
        assert timeout is None or math.isfinite(timeout), 'a rclone wait without a finite limit'
        return real_communicate(cmd, timeout)
    monkeypatch.setattr(store, '_communicate', finite_limit)
    paths = store.Paths.from_env()
    ulid = _stage(paths)
    store.Drive(paths).folder_id()  # establish root before enabling the gate
    fifo = tmp_path / 'ready.fifo'
    os.mkfifo(fifo)
    pids = tmp_path / 'pids'
    monkeypatch.setenv('FAKE_RCLONE_DELAY_MATCH', 'copy')
    monkeypatch.setenv('FAKE_RCLONE_DELAY_SECONDS', '600')
    monkeypatch.setenv('FAKE_RCLONE_SPAWN_CHILD', str(pids))
    monkeypatch.setenv('FAKE_RCLONE_READY_FIFO', str(fifo))
    real_popen = subprocess.Popen
    seen = []

    class ControlledPopen(real_popen):
        def communicate(self, *args, **kwargs):
            if 'copy' in self.args and not seen:
                limit = kwargs.get('timeout')
                assert limit is not None and limit > 0
                with open(fifo) as ready:
                    assert ready.readline() == 'ready\n'
                seen.append((self.pid, limit))
                raise subprocess.TimeoutExpired(self.args, limit)
            return super().communicate(*args, **kwargs)

    monkeypatch.setattr(store.subprocess, 'Popen', ControlledPopen)
    assert background.run(paths) == 0
    assert seen and seen[0][1] == 1800
    parent, child = map(int, pids.read_text().split())
    assert parent == seen[0][0]
    def alive(pid):
        try:
            return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0] != 'Z'
        except FileNotFoundError:
            return False
    assert not alive(parent) and not alive(child)
    assert (paths.outbox / ulid).exists()
    lock = store.hold_upload_lock(paths)
    assert lock is not None
    lock.close()
    monkeypatch.setattr(store.subprocess, 'Popen', real_popen)
    for key in ('FAKE_RCLONE_DELAY_MATCH', 'FAKE_RCLONE_DELAY_SECONDS', 'FAKE_RCLONE_SPAWN_CHILD', 'FAKE_RCLONE_READY_FIFO'):
        monkeypatch.delenv(key)
    assert background.run(paths) == 0
    assert not (paths.outbox / ulid).exists()


@pytest.mark.parametrize('interrupt', ['sigterm', 'sigterm_during_spawn', 'keyboard'])
def test_push_interruption_reaps_own_rclone_and_releases_lock(env, monkeypatch, tmp_path, interrupt):
    import os
    import signal
    import subprocess
    from pathlib import Path

    paths = store.Paths.from_env()
    ulid = _stage(paths)
    store.Drive(paths).folder_id()
    fifo = tmp_path / 'ready.fifo'
    os.mkfifo(fifo)
    pids = tmp_path / 'pids'
    monkeypatch.setenv('FAKE_RCLONE_DELAY_MATCH', 'copy')
    monkeypatch.setenv('FAKE_RCLONE_DELAY_SECONDS', '600')
    monkeypatch.setenv('FAKE_RCLONE_SPAWN_CHILD', str(pids))
    monkeypatch.setenv('FAKE_RCLONE_READY_FIFO', str(fifo))
    original = subprocess.Popen
    seen = []

    def ready():
        with open(fifo) as pipe:
            assert pipe.readline() == 'ready\n'

    class InterruptedPopen(original):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            if 'copy' in self.args and interrupt == 'sigterm_during_spawn':
                ready()
                seen.append(self.pid)
                signal.raise_signal(signal.SIGTERM)

        def communicate(self, *args, **kwargs):
            if 'copy' in self.args and not seen:
                ready()
                seen.append(self.pid)
                if interrupt == 'sigterm':
                    signal.raise_signal(signal.SIGTERM)
                else:
                    raise KeyboardInterrupt()
            return super().communicate(*args, **kwargs)

    old = signal.getsignal(signal.SIGTERM)
    monkeypatch.setattr(store.subprocess, 'Popen', InterruptedPopen)
    code = cli.main(['push', 'session', ulid])
    assert code == (130 if interrupt == 'keyboard' else 143)
    assert signal.getsignal(signal.SIGTERM) is old
    parent, child = map(int, pids.read_text().split())
    assert seen == [parent]
    def alive(pid):
        try:
            return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0] != 'Z'
        except FileNotFoundError:
            return False
    assert not alive(parent) and not alive(child)
    assert (paths.outbox / ulid).is_dir()
    lock = store.hold_upload_lock(paths)
    assert lock is not None
    lock.close()


def test_recovery_and_push_share_deadline_and_expired_recovery_stops_push(monkeypatch, capsys):
    clock = Clock()
    d = deadline.Deadline(10, clock=clock)
    seen = []
    monkeypatch.setattr(deadline, 'from_env', lambda *a, **kw: d)
    def recover(paths, **kwargs):
        seen.append(kwargs['deadline'])
        clock.advance(10)
    monkeypatch.setattr(cli, 'recover_pending', recover)
    monkeypatch.setattr(cache, 'push', lambda *a, **kw: pytest.fail('push after recovery expiry'))
    assert cli.main(['push', 'session', '01ARZ3NDEKTSV4RRFFQ69G5FAV']) == 11
    assert seen == [d]
    assert '復原' in capsys.readouterr().err


def test_recovery_and_successful_push_receive_identical_deadline(monkeypatch):
    d = deadline.Deadline(10, clock=Clock())
    seen = []
    monkeypatch.setattr(deadline, 'from_env', lambda *a, **kw: d)
    monkeypatch.setattr(cli, 'recover_pending', lambda paths, **kw: seen.append(kw['deadline']))
    monkeypatch.setattr(cache, 'push', lambda *a, **kw: (seen.append(kw['deadline']) or (0, 0)))
    assert cli.main(['push', 'session', '01ARZ3NDEKTSV4RRFFQ69G5FAV']) == 0
    assert seen == [d, d]


def test_background_still_sends_every_outbox_entry(env):
    paths = store.Paths.from_env()
    first, second = _stage(paths, 'first'), _stage(paths, 'second')
    assert background.run(paths) == 0
    assert not (paths.outbox / first).exists()
    assert not (paths.outbox / second).exists()


def test_invalid_id_is_per_item_error_and_not_a_path(drive, capsys):
    paths = store.Paths.from_env()
    h = _header()
    ulid = h['id'][6:]
    store.stage(paths, h, '## user\nvalid\n', b'raw')
    assert cache.push(paths, ['agora:../../bad', ulid], {}) == (1, 1)
    assert '無效' in capsys.readouterr().err
    assert (sessions_on(drive) / ulid / 'session.md').exists()


def test_slow_listing_model_stops_before_later_work(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid = _stage(paths)
    store.mark_update(paths.outbox / ulid)
    clock = Clock()
    drive = store.Drive(paths, deadline=deadline.Deadline(240, clock=clock))
    listings = []
    def list_slow(drive):
        listings.append(drive.stage_now)
        clock.advance(110)
        return {ulid: {'session.md': 'present'}}
    def look_slow(drive, looked_at):
        # C-2 (#817): the last phase before the outbox loop is the directed confirmation.
        listings.append(drive.stage_now)
        clock.advance(110)
        return store._Look(True, {'session.md': 'present'})
    monkeypatch.setattr(store, '_listing_with_md5', list_slow)
    monkeypatch.setattr(store, '_confirmation_look', look_slow)
    # C-13 (#787): a <=K update round asks two directed looks before the copies and takes
    # the folder IDs from `drive.folder_ids()`, not from a listing (`_ids_of` is the >K
    # branch's). `_ids_of` is patched too so the >K shape stays covered by the same stub.
    monkeypatch.setattr(store, '_ids_of', lambda *a: {ulid: 'folder'})
    monkeypatch.setattr(store.Drive, 'folder_ids', lambda self: {ulid: 'folder'})
    monkeypatch.setattr(store, '_copy_batch', lambda *a, **kw: None)
    with pytest.raises(store.DeadlineExceeded):
        store.upload_batch(drive, paths, selected={ulid})
    assert listings == ['列表', '列表', '確認列表']
    assert clock.value == 330
    assert (paths.outbox / ulid).exists()


@pytest.mark.parametrize('listing_number', [1, 2])
def test_expiry_during_either_update_listing_starts_no_copy(env, monkeypatch, listing_number):
    """C-13 (#787): the two whole listings before the copies are the U > K branch's now, so
    K is lowered to 0 here - this test pins that branch's deadline behaviour, unchanged."""
    paths = store.Paths.from_env()
    monkeypatch.setattr(store, 'DIRECTED_BATCH_MAX', 0)
    ulid = _stage(paths)
    store.mark_update(paths.outbox / ulid)
    clock = Clock()
    drive = store.Drive(paths, deadline=deadline.Deadline(10, clock=clock))
    listings = []
    def listing(drive):
        listings.append(1)
        if len(listings) == listing_number:
            clock.advance(10)
        return {ulid: {'session.md': 'present'}}
    monkeypatch.setattr(store, '_listing_with_md5', listing)
    monkeypatch.setattr(store, '_copy_batch', lambda *a, **kw: pytest.fail('copy after expiry'))
    with pytest.raises(store.DeadlineExceeded) as caught:
        store.upload_batch(drive, paths, selected={ulid})
    assert caught.value.op == '列表'
    assert len(listings) == listing_number
    assert (paths.outbox / ulid).exists()


def test_confirmation_progress_keeps_unprocessed_entry(env, monkeypatch):
    paths = store.Paths.from_env()
    first, second = _stage(paths, 'first'), _stage(paths, 'second')
    clock = Clock()
    drive = store.Drive(paths, deadline=deadline.Deadline(10, clock=clock))
    checked = []
    original = store._entry_md5s
    def entry(folder, *, drive=None):
        result = original(folder, drive=drive)
        checked.append(folder.name.removeprefix('.done-'))
        clock.advance(10)
        return result
    monkeypatch.setattr(store, '_entry_md5s', entry)
    with pytest.raises(store.DeadlineExceeded):
        store.upload_batch(drive, paths, selected={first, second})
    assert len(checked) == 1
    assert not (paths.outbox / checked[0]).exists()
    remaining = ({first, second} - set(checked)).pop()
    assert (paths.outbox / remaining).is_dir()


def test_selected_deleted_update_rescue_does_not_touch_other_entry(env):
    from test_upload_batch import _deleted_on_drive, _kept_header
    paths = store.Paths.from_env()
    old = _deleted_on_drive(env, paths)
    folder = store.stage(paths, _kept_header(old, 'rescued'), '## user\nrescued\n', b'changed')
    store.mark_update(folder)
    other = _stage(paths, 'untouched')
    assert store.upload_batch(store.Drive(paths), paths, selected={old}) == []
    assert (paths.outbox / other).is_dir()
    assert not (env / 'agora' / 'sessions' / other).exists()
    uploaded = list((env / 'agora' / 'sessions').iterdir())
    assert len(uploaded) == 1 and uploaded[0].name != old


@pytest.mark.parametrize('single,expected', [(5, store.StoreError), (30, store.DeadlineExceeded)])
def test_short_call_timeout_is_distinct_even_if_cleanup_exhausts_budget(env, monkeypatch, single, expected):
    import subprocess
    clock = Clock()
    drive = store.Drive(store.Paths.from_env(), deadline=deadline.Deadline(10, clock=clock))
    def timeout(cmd, limit):
        clock.advance(15)  # includes the time spent reaping after timeout
        raise subprocess.TimeoutExpired(cmd, limit)
    monkeypatch.setattr(store, '_communicate', timeout)
    with pytest.raises(expected) as caught:
        drive._run('lsjson', 'gdrive:', root=False, timeout=single)
    assert type(caught.value) is expected


def test_selected_push_leaves_unselected_regular_entry(env):
    paths = store.Paths.from_env()
    first, second = _stage(paths, 'first'), _stage(paths, 'second')
    assert cache.push(paths, [first], {}) == (1, 0)
    assert not (paths.outbox / first).exists()
    assert (paths.outbox / second).is_dir()
    assert not (env / 'agora' / 'sessions' / second).exists()


def test_communicate_always_invokes_cleanup_on_interruption(monkeypatch):
    seen = []
    class Process:
        def __init__(self, *args, **kwargs):
            self.pid = 123456
        def communicate(self, *, timeout):
            raise KeyboardInterrupt()
    monkeypatch.setattr(store.subprocess, 'Popen', Process)
    monkeypatch.setattr(store, '_stop_group', lambda proc: seen.append(proc.pid))
    with pytest.raises(KeyboardInterrupt):
        store._communicate(['fake'], 10)
    assert seen == [123456]


def test_per_item_deadline_is_not_swallowed(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid = _stage(paths)
    store.upload_batch(store.Drive(paths), paths)
    monkeypatch.setattr(cache, '_push_mirrored', lambda *a, **kw: (_ for _ in ()).throw(
        store.DeadlineExceeded('expired', op='copy raw', budget=1, elapsed=1)))
    with pytest.raises(store.DeadlineExceeded):
        cache.push(paths, [ulid], {})


def test_sigterm_during_lock_acquisition_closes_lock(env, monkeypatch):
    import signal
    paths = store.Paths.from_env()
    original = store.hold_upload_lock
    acquired = []
    def interrupt_after_lock(paths):
        held = original(paths)
        acquired.append(held)
        signal.raise_signal(signal.SIGTERM)
        return held
    monkeypatch.setattr(store, 'hold_upload_lock', interrupt_after_lock)
    assert cli.main(['push', 'session', '01ARZ3NDEKTSV4RRFFQ69G5FAV']) == 143
    assert acquired[0].closed
    monkeypatch.setattr(store, 'hold_upload_lock', original)
    lock = original(paths)
    assert lock is not None
    lock.close()


def test_config_lock_deadline_keeps_push_phase(env, monkeypatch):
    drive = store.Drive(store.Paths.from_env(), deadline=deadline.Deadline(10, clock=Clock()))
    def fail():
        raise store.DeadlineExceeded('expired', op='lock', budget=10, elapsed=10)
    monkeypatch.setattr(drive, 'folder_id', fail)
    with drive.stage('列表'), pytest.raises(store.DeadlineExceeded) as caught:
        drive._run('lsjson', 'gdrive:sessions')
    assert caught.value.op == '列表'


def test_inline_recovery_upload_propagates_shared_deadline(monkeypatch, capsys):
    clock = Clock()
    d = deadline.Deadline(10, clock=clock)
    seen = []
    def start(paths, *, deadline):
        seen.append(deadline)
        clock.advance(10)
        return background.DEADLINE
    monkeypatch.setattr(background, 'start', start)
    with pytest.raises(store.DeadlineExceeded) as caught:
        cli._uploaded(store.Paths.from_env(), '01ARZ3NDEKTSV4RRFFQ69G5FAV', deadline=d, strict_deadline=True)
    assert seen == [d] and caught.value.op == '復原'
    assert 'agora-deadline upload' not in capsys.readouterr().err


def test_stale_diagnostic_is_not_evidence_of_a_held_lock():
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    (paths.state / 'upload.lock.info').write_text(json.dumps({'pid': 1, 'started': 1}))
    assert '快照可能過期' in store.upload_holder_snapshot(paths)
    assert not store.uploader_is_running(paths)


def test_deadline_while_comparing_puts_the_entry_back(env, monkeypatch):
    """#777 review M-1: the budget running out after `.done-` is set aside must not lose the entry."""
    paths = store.Paths.from_env()
    ulid = _stage(paths)
    clock = Clock()
    drive = store.Drive(paths, deadline=deadline.Deadline(3, clock=clock))
    real = store._entry_md5s
    def expire_then_compare(folder, *, drive=None):
        clock.advance(3)
        return real(folder, drive=drive)
    monkeypatch.setattr(store, '_entry_md5s', expire_then_compare)
    with pytest.raises(store.DeadlineExceeded):
        store.upload_batch(drive, paths, selected={ulid})
    assert ulid in store.outbox_ulids(paths)
    assert (paths.outbox / ulid).is_dir()
    assert not list(paths.outbox.glob('.done-*'))


def test_term_stops_a_child_started_during_the_block(monkeypatch):
    """#777 review M-2: the child must not inherit the SIGTERM block; TERM ends it within the grace."""
    import signal
    import subprocess
    started = []
    original = subprocess.Popen
    class Recording(original):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            started.append(self)
    monkeypatch.setattr(store.subprocess, 'Popen', Recording)
    # Short grace: a child that ignores TERM is KILLed after 0.5 s, and its status says so.
    monkeypatch.setattr(store, 'TERM_GRACE_SECONDS', 0.5)
    before = signal.pthread_sigmask(signal.SIG_BLOCK, set())
    with pytest.raises(subprocess.TimeoutExpired):
        store._communicate(['sleep', '30'], 0.2)
    assert started[0].returncode == -signal.SIGTERM
    assert signal.pthread_sigmask(signal.SIG_BLOCK, set()) == before


def test_rclone_call_limit_defaults_and_setting(monkeypatch):
    monkeypatch.delenv(store.RCLONE_CALL_TIMEOUT_ENV, raising=False)
    assert store.rclone_call_limit('copy') == 1800
    assert store.rclone_call_limit('moveto') == 1800
    assert store.rclone_call_limit('lsjson') == 300
    assert store.rclone_call_limit(None) == 300
    monkeypatch.setenv(store.RCLONE_CALL_TIMEOUT_ENV, '40')
    assert store.rclone_call_limit('copy') == 40 and store.rclone_call_limit('lsjson') == 40


@pytest.mark.parametrize('value', ['0', '-1', 'nan', 'inf', 'x'])
def test_bad_rclone_call_limit_is_an_input_error_before_any_work(monkeypatch, capsys, value):
    monkeypatch.setenv(store.RCLONE_CALL_TIMEOUT_ENV, value)
    monkeypatch.setattr(cli, 'recover_pending', lambda *a, **kw: pytest.fail('recovery started'))
    monkeypatch.setattr(cache, 'push', lambda *a, **kw: pytest.fail('push started'))
    assert cli.main(['push', 'session', '01ARZ3NDEKTSV4RRFFQ69G5FAV']) == 1
    err = capsys.readouterr().err
    assert store.RCLONE_CALL_TIMEOUT_ENV in err and '傳不上去' not in err


def test_stage_is_scoped_and_only_names_the_phase_inside_it(env):
    """#777 review arch 2: `stage` is a scope; checks only check; other commands keep `args[0]`."""
    paths = store.Paths.from_env()
    clock = Clock()
    drive = store.Drive(paths, deadline=deadline.Deadline(10, clock=clock))
    with drive.stage('列表'):
        with drive.stage('copy raw'):
            assert drive.stage_now == 'copy raw'
        assert drive.stage_now == '列表'
    assert drive.stage_now is None
    with pytest.raises(RuntimeError), drive.stage('本機確認'):
        raise RuntimeError('inside the phase')
    assert drive.stage_now is None
    drive.check_deadline('本機處理')
    assert drive.stage_now is None
    clock.advance(10)
    with pytest.raises(store.DeadlineExceeded) as caught:
        drive._run('lsjson', 'gdrive:', root=False)
    assert caught.value.op == 'lsjson'
    assert store.DeadlineExceeded('x', holder='h').holder == 'h'


def test_second_sigterm_during_cleanup_is_ignored(env, monkeypatch, tmp_path):
    """#777 arch 3: after the first SIGTERM the rest are ignored, so the cleanup always finishes."""
    import os
    import signal
    import subprocess
    from pathlib import Path

    paths = store.Paths.from_env()
    ulid = _stage(paths)
    store.Drive(paths).folder_id()
    fifo = tmp_path / 'ready.fifo'
    os.mkfifo(fifo)
    pids = tmp_path / 'pids'
    monkeypatch.setenv('FAKE_RCLONE_DELAY_MATCH', 'copy')
    monkeypatch.setenv('FAKE_RCLONE_DELAY_SECONDS', '600')
    monkeypatch.setenv('FAKE_RCLONE_SPAWN_CHILD', str(pids))
    monkeypatch.setenv('FAKE_RCLONE_READY_FIFO', str(fifo))
    original = subprocess.Popen
    seen = []

    class Interrupted(original):
        def communicate(self, *args, **kwargs):
            if 'copy' in self.args and not seen:
                with open(fifo) as pipe:
                    assert pipe.readline() == 'ready\n'
                seen.append(self.pid)
                signal.raise_signal(signal.SIGTERM)        # the first: unwinds into the cleanup
            return super().communicate(*args, **kwargs)

    real_killpg = os.killpg
    def killpg(pgid, sig):
        if sig == signal.SIGTERM:
            signal.raise_signal(signal.SIGTERM)            # the second, while the group is being stopped
        return real_killpg(pgid, sig)

    monkeypatch.setattr(store.subprocess, 'Popen', Interrupted)
    monkeypatch.setattr(store.os, 'killpg', killpg)
    try:
        assert cli.main(['push', 'session', ulid]) == 143
        parent, child = map(int, pids.read_text().split())
        assert seen == [parent]
        def alive(pid):
            try:
                return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0] != 'Z'
            except FileNotFoundError:
                return False
        assert not alive(parent) and not alive(child)
        assert (paths.outbox / ulid).is_dir()
        lock = store.hold_upload_lock(paths)
        assert lock is not None
        lock.close()
    finally:
        if pids.exists():                                  # our own children, by the pids we recorded
            for pid in map(int, pids.read_text().split()):
                try:
                    real_killpg(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass


def test_dead_holder_snapshot_says_the_holder_is_unknown(monkeypatch):
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    (paths.state / 'upload.lock.info').write_text(json.dumps({'pid': 4242, 'started': 1}))
    def gone(pid, sig):
        raise ProcessLookupError(pid)
    monkeypatch.setattr(store.os, 'kill', gone)
    assert store.upload_holder_snapshot(paths) == '持有者未知（殘留快照）'


def test_selected_restores_a_plain_old_entry_and_nothing_else(env):
    paths = store.Paths.from_env()
    ulid, other = _stage(paths, 'first'), _stage(paths, 'second')
    (paths.outbox / ulid).rename(paths.outbox / f'.old-{ulid}')
    (paths.outbox / other).rename(paths.outbox / f'.old-{other}')
    assert store.outbox_ulids(paths, {ulid}) == {ulid}
    assert (paths.outbox / ulid).is_dir() and (paths.outbox / f'.old-{other}').is_dir()
    assert not (paths.outbox / other).exists()


def test_outbox_folders_counts_a_set_aside_entry_once(env):
    paths = store.Paths.from_env()
    ulid = _stage(paths)
    (paths.outbox / ulid).rename(paths.outbox / f'.done-{ulid}')
    assert list(store.outbox_folders(paths)) == [ulid]
    (paths.outbox / ulid).mkdir()                          # an edit landed while it was compared
    assert list(store.outbox_folders(paths)) == [ulid]


def test_push_ids_are_upper_cased_and_pull_ids_are_not():
    from agora import cache as c
    lower = '01arz3ndektsv4rrffq69g5fav'
    assert c._split(lower, {}, upper=True) == ('agora', '01ARZ3NDEKTSV4RRFFQ69G5FAV')
    assert c._split('agora:' + lower, {}, upper=True) == ('agora', '01ARZ3NDEKTSV4RRFFQ69G5FAV')
    assert c._split(lower, {}) == ('agora', lower)
    assert c._split('agora:' + lower, {}) == ('agora', lower)


def test_sigterm_handler_is_only_installed_for_push(monkeypatch):
    import signal
    seen = []
    monkeypatch.setattr(cli, 'cmd_show_local_only', lambda args: seen.append(signal.getsignal(signal.SIGTERM)) or 0)
    before = signal.getsignal(signal.SIGTERM)
    assert cli.main(['show', 'session', '01ARZ3NDEKTSV4RRFFQ69G5FAV', '--local-only']) == 0
    assert seen == [before] and signal.getsignal(signal.SIGTERM) is before
