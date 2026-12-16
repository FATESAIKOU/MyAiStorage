import _guard

import math
import os
import signal
import subprocess
from pathlib import Path

import pytest

from agora import background, store
from test_upload_batch import env, _stage  # noqa: F401


@pytest.fixture
def time_limit():
    """Fails the test by assertion when it runs past two minutes, instead of hanging the run."""
    def expired(signum, frame):
        raise AssertionError('the test ran past its time limit')

    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(120)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, previous)


def test_real_hung_background_list_is_killed_and_retry_succeeds(env, monkeypatch, tmp_path, time_limit):
    """#785: a whole listing that hangs is killed at its 300 s limit, the lock comes free and
    the next round sends what the killed one did not.

    PR-3 (C-13) moved the two pre-copy whole listings of an update round to directed looks,
    so the recursive listing a background round still makes is the confirmation's - and a
    round of more than `DIRECTED_BATCH_MAX` entries is the one that keeps it (C-11). The
    hang is staged there: 17 new sessions in the outbox, no update, so the round's own
    copies land and its confirmation is the `lsjson -R` that hangs. Everything #785 guards
    is unchanged: the child is killed, the lock is released, and the next round sends the
    entries the killed one left behind.
    """
    real_communicate = store._communicate

    def finite_limit(cmd, timeout):  # every rclone wait, setup included, must have a finite limit
        assert timeout is None or math.isfinite(timeout), 'a rclone wait without a finite limit'
        return real_communicate(cmd, timeout)

    monkeypatch.setattr(store, '_communicate', finite_limit)
    paths = store.Paths.from_env()
    entries = [_stage(paths) for _ in range(store.DIRECTED_BATCH_MAX + 1)]
    assert len(store.outbox_ulids(paths)) == len(entries) == 17
    store.Drive(paths).folder_id()  # establish root before enabling the gate

    fifo = tmp_path / 'ready.fifo'
    os.mkfifo(fifo)
    pids = tmp_path / 'pids'
    monkeypatch.setenv('FAKE_RCLONE_DELAY_MATCH', 'lsjson')
    monkeypatch.setenv('FAKE_RCLONE_DELAY_SECONDS', '600')
    monkeypatch.setenv('FAKE_RCLONE_READY_FIFO', str(fifo))

    real_popen = subprocess.Popen
    seen = []

    class ControlledPopen(real_popen):
        def __init__(self, args, *pargs, **kwargs):
            if 'lsjson' in args and '-R' in args and not seen:
                env_map = dict(kwargs.get('env') or os.environ)
                env_map['FAKE_RCLONE_SPAWN_CHILD'] = str(pids)
                kwargs['env'] = env_map
            super().__init__(args, *pargs, **kwargs)

        def communicate(self, *args, **kwargs):
            if 'lsjson' in self.args and '-R' in self.args and not seen:
                limit = kwargs.get('timeout')
                assert limit is not None and limit > 0
                with open(fifo) as ready:
                    assert ready.readline() == 'ready\n'
                seen.append((self.pid, limit))
                raise subprocess.TimeoutExpired(self.args, limit)
            return super().communicate(*args, **kwargs)

    monkeypatch.setattr(store.subprocess, 'Popen', ControlledPopen)
    assert background.run(paths) == 0
    assert seen and seen[0][1] == 300, seen

    parent, child = map(int, pids.read_text().split())
    assert parent == seen[0][0]

    def alive(pid):
        try:
            return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0] != 'Z'
        except FileNotFoundError:
            return False

    assert not alive(parent) and not alive(child)
    assert sorted(store.outbox_ulids(paths)) == sorted(entries)

    lock = store.hold_upload_lock(paths)
    assert lock is not None
    lock.close()

    monkeypatch.setattr(store.subprocess, 'Popen', real_popen)
    for key in ('FAKE_RCLONE_DELAY_MATCH', 'FAKE_RCLONE_DELAY_SECONDS', 'FAKE_RCLONE_READY_FIFO'):
        monkeypatch.delenv(key)

    assert background.run(paths) == 0
    assert store.outbox_ulids(paths) == set()
