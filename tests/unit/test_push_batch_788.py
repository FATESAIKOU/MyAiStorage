import _guard

import json
import os
import subprocess
import sys
from pathlib import Path

from agora import cache, cli, deadline, header as h, store
from test_cache import drive, _header, sessions_on  # noqa: F401


def _calls(drive_root: Path) -> list[str]:
    log = drive_root.parent / 'calls.log'
    return log.read_text().splitlines() if log.exists() else []


def _copies(drive_root: Path) -> list[dict]:
    log = drive_root.parent / 'copies.log'
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _full_listings(calls: list[str]) -> list[str]:
    return [c for c in calls if '"lsjson"' in c and '"-R"' in c]


def test_push_selected_in_mirror_not_in_outbox_skips_confirm_listing(drive):
    paths = store.Paths.from_env()
    header = _header()
    uid = header['id'][6:]
    # Put the session in mirror (not in outbox)
    (paths.mirror / uid).mkdir(parents=True)
    (paths.mirror / uid / 'session.md').write_text(h.dump_document(header, '## user\nhi\n'))
    (sessions_on(drive) / uid).mkdir(parents=True)
    (sessions_on(drive) / uid / 'session.md').write_text(h.dump_document(header, '## user\nhi\n'))

    assert cache.push(paths, [uid], {}) == (1, 0)

    # Before #788 fix, _upload_batch ran _listing_with_md5 even with empty entries,
    # causing 2 full listings (1 from cache.push + 1 from _upload_batch).
    # #788 left 1 (cache.push's own); #789 then removes that one too for a mirror id
    # that can be pushed from a directed look, so a full listing is 0 here.
    full = _full_listings(_calls(drive))
    assert full == [], f'#789: directed push should do no full listing, got {full}'


def test_push_selected_in_outbox_still_confirms_and_keeps_md5_mismatch(drive, monkeypatch):
    paths = store.Paths.from_env()
    header = _header()
    uid = header['id'][6:]
    store.stage(paths, header, '## user\nhi\n', b'raw-bytes')

    # Corrupt the uploaded session.md on Drive right after copy so the confirmation's
    # directed look sees a md5 that is not the bytes we sent (C-2, #817).
    orig_copy = store._copy_batch
    def corrupt_after_copy(drv, p, files, **kw):
        orig_copy(drv, p, files, **kw)
        if any(f.endswith('/session.md') for f in files):
            (sessions_on(drive) / uid / 'session.md').write_text('corrupted-on-drive')

    monkeypatch.setattr(store, '_copy_batch', corrupt_after_copy)
    looks = []
    real_look = store.Drive.list_one

    def counted_look(self, looked_at, **kw):
        looks.append(looked_at)
        return real_look(self, looked_at, **kw)

    monkeypatch.setattr(store.Drive, 'list_one', counted_look)

    pushed, failed = cache.push(paths, [uid], {})
    assert (pushed, failed) == (0, 1)
    assert (paths.outbox / uid).is_dir()
    # The confirmation is the directed look, exactly once for the one entry. The one whole
    # listing in this round is `cache.push`'s own: `store.stage` writes no mirror `session.md`,
    # so `_can_skip_listing` takes C-1(c1)'s "no mirror => do not skip" (`cache.py:314-320`).
    # It is not PR-1 (#815) - that has landed, and it is why mirror ids list nothing.
    assert looks == [uid], f'directed confirmation expected once, got {looks}'
    assert len(_full_listings(_calls(drive))) == 1, _full_listings(_calls(drive))


def test_push_lock_held_by_other_process_hits_deadline_exit_11(drive, monkeypatch, capsys):
    paths = store.Paths.from_env()
    header = _header()
    uid = header['id'][6:]
    store.stage(paths, header, '## user\nhi\n', b'raw-bytes')

    # Start a child process that holds upload.lock and signals readiness via stdout pipe
    script = (
        "import sys; from agora import store; "
        "paths = store.Paths.from_env(); "
        "lock = store.hold_upload_lock(paths); "
        "assert lock is not None; "
        "sys.stdout.write('LOCKED\\n'); sys.stdout.flush(); "
        "sys.stdin.read()"
    )
    proc = subprocess.Popen(
        [sys.executable, '-c', script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        ready = proc.stdout.readline()
        assert ready.strip() == 'LOCKED', f'child failed: {proc.stderr.read()}'

        monkeypatch.setenv(deadline.PUSH_ENV, '0.05')
        rc = cli.main(['push', 'session', uid])
        assert rc == 11
        err_lines = [l for l in capsys.readouterr().err.splitlines() if l.strip()]
        deadline_lines = [l for l in err_lines if l.startswith('agora-deadline push ')]
        assert len(deadline_lines) == 1, f'expected 1 deadline line, got: {err_lines}'
        assert _calls(drive) == [], f'no rclone work should start, got: {_calls(drive)}'
    finally:
        proc.stdin.close()
        proc.wait(timeout=5)


def test_retry_after_partial_upload_new_vs_update(drive, monkeypatch):
    paths = store.Paths.from_env()
    # Use a small segment size so we get at least 2 segments
    monkeypatch.setenv('AGORA_RAW_CHUNK', '4096')

    # 1. New session (not .update) interrupted after segments are copied (before session.md)
    h_new = _header()
    u_new = h_new['id'][6:]
    raw_new = os.urandom(4096 * 2 + 10)  # 3 segments with AGORA_RAW_CHUNK=4096
    store.stage(paths, h_new, '## user\nnew\n', raw_new)

    now = [0.0]
    d = deadline.Deadline(1.0, clock=lambda: now[0])
    orig_copy = store._copy_batch
    def expire_after_raw(drv, p, files, **kw):
        orig_copy(drv, p, files, **kw)
        if any(not f.endswith('/session.md') for f in files):
            now[0] = 2.0

    with monkeypatch.context() as m:
        m.setattr(store, '_copy_batch', expire_after_raw)
        try:
            cache.push(paths, [u_new], {}, deadline=d)
        except store.DeadlineExceeded:
            pass

    # Clear calls.log and copies.log to observe what the retry sends
    (drive.parent / 'calls.log').unlink()
    (drive.parent / 'copies.log').unlink()
    assert cache.push(paths, [u_new], {}) == (1, 0)
    # M1: new session retry's copy call must include --ignore-times
    retry_calls = [json.loads(c) for c in _calls(drive)]
    copy_calls = [c for c in retry_calls if 'copy' in c]
    assert copy_calls and all('--ignore-times' in c for c in copy_calls), copy_calls

    retry_new_copies = _copies(drive)
    files_sent = [f for row in retry_new_copies for f in row['files']]
    names = [f.get('path') or f.get('name') or '' for f in files_sent]
    assert sum(1 for n in names if n.endswith('.md')) == 1
    assert sum(1 for n in names if not n.endswith('.md')) == 3
    assert all(f['size'] > 0 for f in files_sent)

    # 2. .update session: first push v1, then stage .update with extra segments, interrupt, then retry
    h_upd = _header()
    u_upd = h_upd['id'][6:]
    raw_v1 = os.urandom(4096)
    store.stage(paths, h_upd, '## user\nv1\n', raw_v1)
    assert cache.push(paths, [u_upd], {}) == (1, 0)

    raw_v2 = raw_v1 + os.urandom(4096 + 10)  # 3 segments total; 1st already on Drive
    store.stage(paths, h_upd, '## user\nv2\n', raw_v2)
    (paths.outbox / u_upd / '.update').touch()

    # M2: .update interrupted with only 1 of 2 new segments landed on Drive
    def partial_raw_then_fail(drv, p, files, **kw):
        if any(not f.endswith('/session.md') for f in files):
            assert len(files) >= 2, files
            orig_copy(drv, p, files[:1], **kw)
            raise store.StoreError('simulated partial segment upload')
        orig_copy(drv, p, files, **kw)

    with monkeypatch.context() as m:
        m.setattr(store, '_copy_batch', partial_raw_then_fail)
        assert cache.push(paths, [u_upd], {}) == (0, 1)

    (drive.parent / 'copies.log').unlink()
    assert cache.push(paths, [u_upd], {}) == (1, 0)
    retry_upd_copies = _copies(drive)
    upd_files_sent = [f for row in retry_upd_copies for f in row['files']]
    upd_names = [f.get('path') or f.get('name') or '' for f in upd_files_sent]
    # .update retry only sends the 1 remaining missing segment + session.md
    assert sum(1 for n in upd_names if n.endswith('.md')) == 1
    assert sum(1 for n in upd_names if not n.endswith('.md')) == 1
    assert all(f['size'] > 0 for f in upd_files_sent)
