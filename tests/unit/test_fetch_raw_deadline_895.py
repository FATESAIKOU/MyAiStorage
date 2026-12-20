import _guard  # noqa: F401

import pytest

from agora import cli, deadline, store
from test_cli import env, run  # noqa: F401


def tree(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob('*') if p.is_file()} if root.exists() else {}


@pytest.mark.parametrize('action', ['merge', 'continue', 'edit'])
@pytest.mark.parametrize('duration', [2.0, 0.5])
def test_fetch_raw_deadline(env, capsys, monkeypatch, tmp_path, action, duration):
    monkeypatch.setenv('AGORA_UPLOAD', 'inline')
    code, source, err = run(capsys, 'import', 'session', '--external-session-id', 'ses_a', '--agent', 'opencode')
    assert code == 0, err
    if action == 'merge':
        env.sessions['ses_b'] = ['other', 'answer']
        code, other, err = run(capsys, 'import', 'session', '--external-session-id', 'ses_b', '--agent', 'opencode')
        assert code == 0, err
        code, merged, err = run(capsys, 'merge', 'session', source, other, '--agent', 'opencode')
        assert code == 0, err
        target = merged
        args = ('merge', 'session', merged, source, '--agent', 'opencode')
    elif action == 'continue':
        target = source
        env.speak = False
        args = ('continue', 'session', source, '--agent', 'opencode', '--dir', str(tmp_path))
    else:
        target = source
        args = ('edit', 'session', source, '--add-tag', 'test:deadline')
    paths = store.Paths.from_env()
    ulid = target.split(':')[1]
    header = store.Index(paths).header(ulid)
    (paths.mirror / ulid / store.raw_name(header['agora']['raw'])).unlink()
    before = [tree(p) for p in (paths.mirror, paths.outbox, tmp_path / 'remote')]
    clock = [0.0]
    calls = []
    monkeypatch.setattr(cli, '_remote_deadline', lambda: deadline.Deadline(1, clock=lambda: clock[0]))
    real = store._communicate

    def communicate(cmd, limit):
        result = real(cmd, limit)
        if '--files-from' in cmd and f'gdrive:sessions/{ulid}' in cmd:
            calls.append(ulid)
            clock[0] += duration
        return result

    monkeypatch.setattr(store, '_communicate', communicate)
    code, out, err = run(capsys, *args)
    assert calls == [ulid]
    assert '舊 raw 讀不到' not in err
    assert '以本機版本繼續' not in err
    assert '以本機索引繼續' not in err
    if duration > 1:
        assert code == 11
        assert '遠端期限用完' in err
        assert not out
        assert 'agora-deadline' in err
        assert [tree(p) for p in (paths.mirror, paths.outbox, tmp_path / 'remote')] == before
    elif action == 'edit':
        assert code == 0, err
        assert 'test:deadline' in store.Index(paths).header(ulid)['tags']
    elif action == 'merge':
        assert code == 0, err
        assert out.startswith('agora:')
    else:
        assert code == 0, err
        assert not out and len(env.launched) == 1


def test_edit_local_raw_does_not_read_remote_deadline(env, capsys, monkeypatch):
    monkeypatch.setenv('AGORA_UPLOAD', 'inline')
    code, source, err = run(capsys, 'import', 'session', '--external-session-id', 'ses_a', '--agent', 'opencode')
    assert code == 0, err
    paths = store.Paths.from_env()
    ulid = source.split(':')[1]
    header = store.Index(paths).header(ulid)
    store.ensure_raw_file(paths, store.Drive(paths), ulid, header)
    monkeypatch.setenv('AGORA_REMOTE_DEADLINE_SECONDS', 'nope')
    code, out, err = run(capsys, 'edit', 'session', source, '--add-tag', 'test:local-raw')
    assert code == 0, err
    assert 'test:local-raw' in store.Index(paths).header(ulid)['tags']


def test_fetch_raw_deadline_factory_only_when_missing(env, capsys, monkeypatch):
    monkeypatch.setenv('AGORA_UPLOAD', 'inline')
    code, source, err = run(capsys, 'import', 'session', '--external-session-id', 'ses_a', '--agent', 'opencode')
    assert code == 0, err
    paths = store.Paths.from_env()
    ulid = source.split(':')[1]
    header = store.Index(paths).header(ulid)
    store.ensure_raw_file(paths, store.Drive(paths), ulid, header)

    # Local raw present: factory must not be called.
    monkeypatch.setattr(cli, '_remote_deadline', lambda: pytest.fail('deadline_factory called on local hit'))
    code, out, err = run(capsys, 'edit', 'session', source, '--add-tag', 'test:factory-local')
    assert code == 0, err

    # Local raw missing: factory called once and download is deadline-bounded.
    (paths.mirror / ulid / store.raw_name(header['agora']['raw'])).unlink()
    factory_calls = 0
    clock = [0.0]

    def make_deadline():
        nonlocal factory_calls
        factory_calls += 1
        return deadline.Deadline(1, clock=lambda: clock[0])

    monkeypatch.setattr(cli, '_remote_deadline', make_deadline)
    real = store._communicate

    def communicate(cmd, limit):
        result = real(cmd, limit)
        if '--files-from' in cmd and f'gdrive:sessions/{ulid}' in cmd:
            clock[0] += 2.0
        return result

    monkeypatch.setattr(store, '_communicate', communicate)
    code, out, err = run(capsys, 'edit', 'session', source, '--add-tag', 'test:factory-remote')
    assert factory_calls == 1
    assert code == 11
    assert '遠端期限用完' in err
    assert 'agora-deadline' in err


def test_ensure_raw_file_keeps_existing_deadline_without_calling_factory(env, capsys, monkeypatch):
    monkeypatch.setenv('AGORA_UPLOAD', 'inline')
    code, source, err = run(capsys, 'import', 'session', '--external-session-id', 'ses_a', '--agent', 'opencode')
    assert code == 0, err
    paths = store.Paths.from_env()
    ulid = source.split(':')[1]
    header = store.Index(paths).header(ulid)
    raw_path = paths.mirror / ulid / store.raw_name(header['agora']['raw'])
    raw_path.unlink(missing_ok=True)
    assert not raw_path.exists()

    existing = deadline.Deadline(30, clock=lambda: 0.0)
    drive = store.Drive(paths, deadline=existing)
    got = store.ensure_raw_file(
        paths,
        drive,
        ulid,
        header,
        deadline_factory=lambda: pytest.fail('deadline_factory called when drive.deadline is already set'),
    )
    assert got == raw_path and got.is_file()
    assert drive.deadline is existing


def test_fetch_raw_ensure_segmented_propagates_deadline_without_listing(env, capsys, monkeypatch):
    monkeypatch.setenv('AGORA_UPLOAD', 'inline')
    code, source, err = run(capsys, 'import', 'session', '--external-session-id', 'ses_a', '--agent', 'opencode')
    assert code == 0, err
    paths = store.Paths.from_env()
    ulid = source.split(':')[1]
    header = store.Index(paths).header(ulid)
    raw_path = paths.mirror / ulid / store.raw_name(header['agora']['raw'])
    raw_path.unlink(missing_ok=True)
    assert not raw_path.exists()

    stop = store.DeadlineExceeded('expired', op='download_segments', budget=1.0, elapsed=1.0)
    download_calls = []

    def fail_download(self, target_ulid, names, segdir):
        download_calls.append((target_ulid, list(names)))
        raise stop

    monkeypatch.setattr(store.Drive, 'download_segments', fail_download)
    monkeypatch.setattr(
        store.Drive,
        'list_one',
        lambda self, *args, **kwargs: pytest.fail('Drive.list_one must not be called on RemoteStop'),
    )
    drive = store.Drive(paths)

    with pytest.raises(store.DeadlineExceeded) as caught:
        store.fetch_raw(paths, drive, ulid, header, retry=True)

    assert caught.value is stop
    assert isinstance(caught.value, store.RemoteStop)
    assert len(download_calls) == 1 and download_calls[0][0] == ulid
    assert not (paths.cache / 'segments' / ulid).exists()
