import _guard

from pathlib import Path

from agora import cli, store
from test_cli_sync import env, _import, _continue, paths
from test_list_one_607 import UNREADABLE


def test_c13_written_session_reopens_without_full_listing(env, capsys, monkeypatch, tmp_path):
    """C-13: write back, upload inline, and inspect the next launch boundary."""
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    code, session, err = _import(capsys)
    assert code == 0, err
    code, _, err = _continue(capsys, session)
    assert code == 0, err
    ulid = session.split(":")[1]
    assert ulid not in store.outbox_folders(paths())
    log = tmp_path / "calls.log"
    log.write_text("")
    calls = []
    def stop_at_child(paths_, state):
        calls.extend(log.read_text().splitlines())
        raise KeyboardInterrupt("launch boundary")
    monkeypatch.setattr(cli, "_start_child", stop_at_child)
    code, _, _ = _continue(capsys, session)
    assert code == 130
    listing = [line for line in calls if "lsjson" in line]
    assert len(listing) == 1
    assert "-R" not in listing[0]
    assert f"sessions/{ulid}" in listing[0]


def test_c13_real_fake_agent_writeback(claude_lab, capsys, monkeypatch, tmp_path):
    """C-13: fake Claude writes back; the next launch uses one directed look."""
    from test_cli_sync import _import_claude, _continue_claude, _script
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    session = _import_claude(capsys)
    _script(claude_lab, monkeypatch, "append:written,exit")
    code, _, err = _continue_claude(capsys, claude_lab, session)
    assert code == 0, err
    ulid = session.split(":")[1]
    assert ulid not in store.outbox_folders(paths())
    assert "written" in (paths().mirror / ulid / "session.md").read_text()
    log = tmp_path / "calls.log"
    log.write_text("")
    observed = []
    def stop(paths_, state):
        observed.extend(log.read_text().splitlines())
        raise KeyboardInterrupt
    monkeypatch.setattr(cli, "_start_child", stop)
    code, _, err = _continue_claude(capsys, claude_lab, session)
    assert code == 130, (err, observed)
    import json
    calls = [json.loads(line) for line in observed]
    lists = [c for c in calls if "lsjson" in c]
    assert len(lists) == 1 and "-R" not in lists[0], calls
    assert any(f"sessions/{ulid}" in arg for arg in lists[0]), calls


from test_cli_sync import claude_lab

import copy
import hashlib
import json
import sqlite3
import sys

import pytest

from test_store import remote, _save, _header, calls, FAKE


@pytest.fixture
def ready(remote):
    p = store.Paths.from_env()
    ulid = _save(p, _header())
    index = store.sync(p)
    header = index.header(ulid)
    store.ensure_raw_file(p, store.Drive(p), ulid, header)
    (p.state / "last-sync").write_text("0")
    (remote.parent / "calls.log").write_text("")
    return p, index, ulid, remote


def files_for(ready):
    _, _, ulid, remote = ready
    return {p.name: hashlib.md5(p.read_bytes()).hexdigest()
            for p in (remote / "agora" / "sessions" / ulid).iterdir() if p.is_file()}


class Look:
    def __init__(self, files=None, error=None, action=None):
        self.files, self.error, self.action, self.calls = files, error, action, []
    def known_root(self):
        return "fake-root"
    def list_one(self, ulid, *, timeout):
        self.calls.append((ulid, timeout))
        if self.action:
            self.action()
        if self.error:
            raise self.error
        return self.files


def snapshot(p, index):
    roots = [p.state, p.mirror, p.outbox, p.trash_queue, p.cache / store.PENDING_INDEX]
    dirs = {}
    for root in roots:
        if root.exists():
            for f in root.rglob('*'):
                if f.is_file():
                    dirs[str(f)] = (hashlib.md5(f.read_bytes()).hexdigest(), f.stat().st_mtime_ns)
    tables = [index.db.execute('SELECT * FROM ' + table + ' ORDER BY ulid').fetchall()
              for table in ('sessions', 'cloud_missing')]
    return dirs, tables


def checked_seen(ready, drive, monkeypatch):
    """C-10: observe write entry points, SQLite changes and persistent files."""
    p, index, ulid, _ = ready
    before, config, changes = snapshot(p, index), config_snapshot(p), index.db.total_changes
    warnings = []
    def forbidden(*args, **kwargs):
        pytest.fail('unexpected write or Drive operation')
    with monkeypatch.context() as m:
        m.setattr(store.Index, '__init__', forbidden)
        m.setattr(store.Index, '_tx', forbidden)
        m.setattr(store, 'write_atomic', forbidden)
        m.setattr(store, 'copy_atomic', forbidden)
        m.setattr(store, '_config_lock', forbidden)
        for name in dir(store.Drive):
            if not name.startswith('_') and callable(getattr(store.Drive, name)) and name not in ('known_root', 'list_one'):
                m.setattr(store.Drive, name, forbidden)
        result = store.seen_current(p, index, ulid, drive, warn=warnings.append)
    assert index.db.total_changes == changes
    assert snapshot(p, index) == before
    assert config_snapshot(p) == config
    return result, warnings


def test_c5_c10_current(ready, monkeypatch):
    p, index, ulid, _ = ready
    drive = Look(files_for(ready))
    result, warnings = checked_seen(ready, drive, monkeypatch)
    assert result == index.row(ulid)[1]
    assert drive.calls == [(ulid, store.look_timeout())]
    assert warnings == []


@pytest.mark.parametrize('condition', ['outbox', 'old', 'done', 'trash', 'pending', 'missing_row',
                                      'empty_md5', 'marked', 'no_mirror', 'mirror_changed'])
def test_c6_c10_local_miss(ready, monkeypatch, condition):
    p, index, ulid, _ = ready
    if condition in ('outbox', 'old', 'done'):
        p.outbox.mkdir(parents=True, exist_ok=True)
        (p.outbox / ({'outbox': '', 'old': '.old-', 'done': '.done-'}[condition] + ulid)).mkdir()
    elif condition == 'trash':
        p.trash_queue.mkdir(parents=True, exist_ok=True)
        (p.trash_queue / ulid).touch()
    elif condition == 'pending':
        (p.cache / store.PENDING_INDEX).mkdir(parents=True, exist_ok=True)
        (p.cache / store.PENDING_INDEX / ulid).touch()
    elif condition == 'missing_row':
        index.drop(ulid)
    elif condition == 'empty_md5':
        index.db.execute('UPDATE sessions SET md5=? WHERE ulid=?', ('', ulid))
    elif condition == 'marked':
        index.add_missing([ulid])
    elif condition == 'no_mirror':
        (p.mirror / ulid / 'session.md').unlink()
    else:
        (p.mirror / ulid / 'session.md').write_text('changed')
    drive = Look(files_for(ready))
    assert checked_seen(ready, drive, monkeypatch) == (None, [])
    assert not drive.calls
    if condition == 'old':
        assert (p.outbox / ('.old-' + ulid)).is_dir()


@pytest.mark.parametrize('condition,reason', [
    ('error', '查詢失敗或逾時'), ('timeout', '查詢失敗或逾時'), ('rc3', '不存在'),
    ('notfound', '不存在'), ('empty', '空資料夾'), ('orphans', '只剩孤兒檔'),
    ('different', '內容與本機不同'), ('empty_md5', '內容與本機不同'),
    ('missing_raw', 'raw 與 header 不符'), ('bad_raw', 'raw 與 header 不符'),
    ('unknown_raw', 'raw 是這個版本不讀的格式')])
def test_c7_c10_directed_miss(ready, monkeypatch, condition, reason):
    p, index, ulid, _ = ready
    files = files_for(ready)
    raw_name = next(k for k in files if k.startswith('seg-'))
    error = None
    if condition in ('error', 'timeout', 'rc3', 'notfound'):
        error = store.StoreError({'error': 'offline', 'timeout': 'timeout', 'rc3': 'gone',
                                  'notfound': 'directory not found'}[condition],
                                 returncode=3 if condition == 'rc3' else None)
    elif condition == 'empty': files = {}
    elif condition == 'orphans': files.pop('session.md')
    elif condition == 'different': files['session.md'] = 'different'
    elif condition == 'empty_md5': files['session.md'] = ''
    elif condition == 'missing_raw': files.pop(raw_name)
    elif condition == 'bad_raw': files[raw_name] = 'different'
    elif condition == 'unknown_raw':
        header = index.header(ulid)
        header['agora']['raw'] = {'layout': 'future'}
        index.db.execute('UPDATE sessions SET header=? WHERE ulid=?', (json.dumps(header), ulid))
    drive = Look(files, error)
    result, warnings = checked_seen(ready, drive, monkeypatch)
    assert result is None and len(warnings) == 1 and reason in warnings[0]
    assert len(drive.calls) == 1


@pytest.mark.parametrize('condition', ['row', 'md5', 'trash', 'outbox', 'bad_header', 'null_header', 'not_object'])
def test_c8_c10_local_error(ready, monkeypatch, condition):
    p, index, ulid, _ = ready
    def fail(*args, **kwargs):
        raise sqlite3.OperationalError('bad index') if condition == 'row' else OSError('read failed')
    if condition == 'row': monkeypatch.setattr(index, 'row', fail)
    elif condition == 'md5': monkeypatch.setattr(store, 'md5_file', fail)
    elif condition == 'trash': monkeypatch.setattr(store, 'queued_for_trash', fail)
    elif condition == 'outbox': monkeypatch.setattr(store, 'outbox_folders', fail)
    elif condition == 'null_header': index.db.execute('UPDATE sessions SET header=NULL WHERE ulid=?', (ulid,))
    elif condition == 'not_object': index.db.execute('UPDATE sessions SET header=? WHERE ulid=?', ('[]', ulid))
    else: index.db.execute('UPDATE sessions SET header=? WHERE ulid=?', ('{bad', ulid))
    drive = Look(files_for(ready))
    result, warnings = checked_seen(ready, drive, monkeypatch)
    assert result is None and len(warnings) == 1 and '本機狀態讀不到' in warnings[0]
    assert not drive.calls


@pytest.mark.parametrize('output', UNREADABLE, ids=[repr(o)[:40] for o in UNREADABLE])
def test_c7_unreadable_response(ready, monkeypatch, output):
    """#607 C-13: rclone's output for the one look is not a file list on the real Drive -> None,
    exactly one warning, exactly one rclone look. Every one of them is now a failed look
    ("沒有定論（查詢失敗或逾時）"): output that is not decodable text no longer reaches this
    `except`, `_run` answers a StoreError and `_directed_look` a failed look (#634 C-1, C-7),
    so that case is tested with real bytes in `test_undecodable_reply_634.py` (T-7)."""
    p, index, ulid, _ = ready
    looks = []
    def run(self, *args, **kw):
        looks.append(args)
        return output
    monkeypatch.setattr(store.Drive, '_run', run)
    warnings = []
    assert store.seen_current(p, index, ulid, store.Drive(p), warn=warnings.append) is None
    assert len(warnings) == 1, warnings
    assert len(looks) == 1
    assert f'直接查 {ulid} 沒有定論（查詢失敗或逾時），改走完整同步' == warnings[0]


def test_c7_real_drive_not_json(ready, monkeypatch, tmp_path):
    """C-7 (v7 B, real Drive): rclone exits 0 for the one look but prints something that is not JSON.
    #607 C-13: that is now a failed look, so the warning is the "查詢失敗或逾時" one."""
    p, index, ulid, _ = ready
    seen = tmp_path / 'garbage-look.log'
    wrapper = tmp_path / 'rclone-not-json'
    wrapper.write_text(f'#!/bin/sh\n'
                       f'case "$*" in *"lsjson gdrive:sessions/{ulid}"*) echo "$*" >> {seen}; echo "not json"; exit 0;; esac\n'
                       f'exec {sys.executable} {FAKE} "$@"\n')
    wrapper.chmod(0o755)
    monkeypatch.setenv('AGORA_RCLONE', str(wrapper))
    warnings = []
    assert store.seen_current(p, index, ulid, warn=warnings.append) is None
    assert len(warnings) == 1 and '沒有定論（查詢失敗或逾時）' in warnings[0] and '回應讀不懂' not in warnings[0]
    assert len(seen.read_text().splitlines()) == 1


@pytest.mark.parametrize('step', ['before', 'after'])
def test_c8b_type_error_propagates(ready, monkeypatch, step):
    """C-8b (v7 A): md5_file raising TypeError is a program error: it propagates, not None.
    'before' is the step-4 mirror check; 'after' is the step-6 re-check after the look."""
    p, index, ulid, _ = ready
    real_md5 = store.md5_file
    looked = []
    def md5(path):
        if step == 'before' or looked:
            raise TypeError('md5 input')
        return real_md5(path)
    monkeypatch.setattr(store, 'md5_file', md5)
    drive = Look(files_for(ready), action=lambda: looked.append(True))
    warnings = []
    with pytest.raises(TypeError):
        store.seen_current(p, index, ulid, drive, warn=warnings.append)
    assert warnings == []
    assert len(drive.calls) == (0 if step == 'before' else 1)


def test_c9_bad_timeout(ready, monkeypatch):
    p, index, ulid, _ = ready
    assert store.seen_current(p, index, ulid, Look(files_for(ready))) is not None
    monkeypatch.setenv('AGORA_LOOK_TIMEOUT_SECONDS', 'abc')
    with pytest.raises(store.StoreError):
        store.seen_current(p, index, ulid, Look(files_for(ready)))


@pytest.mark.parametrize('change', ['marked', 'header_same_md5', 'header_new_md5',
                                    'outbox', 'trash', 'pending', 'mirror'])
def test_c11_recheck_after_look(ready, change):
    p, index, ulid, _ = ready
    def change_local():
        if change == 'marked':
            other = store.Index(p); other.add_missing([ulid])
        elif change.startswith('header'):
            other = store.Index(p); md5, header = other.row(ulid)
            header['title'] = 'changed'
            other.put(ulid, md5 if change == 'header_same_md5' else 'different', header, '')
        elif change == 'outbox':
            p.outbox.mkdir(parents=True, exist_ok=True); (p.outbox / ulid).mkdir()
        elif change == 'trash':
            p.trash_queue.mkdir(parents=True, exist_ok=True); (p.trash_queue / ulid).touch()
        elif change == 'pending':
            (p.cache / store.PENDING_INDEX).mkdir(parents=True, exist_ok=True)
            (p.cache / store.PENDING_INDEX / ulid).touch()
        else:
            (p.mirror / ulid / 'session.md').write_text('changed')
    drive = Look(files_for(ready), action=change_local)
    warnings = []
    assert store.seen_current(p, index, ulid, drive, warn=warnings.append) is None
    assert len(drive.calls) == 1 and warnings == []
    if change == 'marked': assert not index.cloud_has(ulid)
    elif change == 'outbox': assert (p.outbox / ulid).exists()
    elif change == 'trash': assert (p.trash_queue / ulid).exists()
    elif change == 'pending': assert (p.cache / store.PENDING_INDEX / ulid).exists()
    elif change == 'mirror': assert (p.mirror / ulid / 'session.md').read_text() == 'changed'
    else: assert index.header(ulid)['title'] == 'changed'


def cli_continue(capsys, ulid, *extra):
    from test_cli_sync import run
    return run(capsys, 'continue', 'session', 'agora:' + ulid, '--agent', 'opencode',
               '--dir', '/tmp', *extra)


def read_calls(remote):
    log = remote.parent / 'calls.log'
    return [json.loads(line) for line in log.read_text().splitlines()]


def assert_one_look(calls_, ulid):
    lists = [c for c in calls_ if 'lsjson' in c]
    assert len(lists) == 1 and '-R' not in lists[0]
    assert any(f'sessions/{ulid}' in arg for arg in lists[0])
    assert not [c for c in calls_ if any(x in c for x in ('copy', 'copyto'))
                and any(i + 1 < len(c) and c[i + 1].startswith('gdrive:') for i, x in enumerate(c) if x in ('copy', 'copyto'))]


@pytest.mark.parametrize('extra', [(), ('--fork',), ('--headless', '--headless-port', '24681')])
def test_c1_launch_boundary(ready, capsys, monkeypatch, extra):
    p, index, ulid, remote = ready
    before = (p.state / 'last-sync').read_bytes()
    observed = []
    def stop(paths_, state):
        observed.append((read_calls(remote), state))
        raise KeyboardInterrupt
    monkeypatch.setattr(cli, '_start_child', stop)
    code, _, _ = cli_continue(capsys, ulid, *extra)
    assert code == 130 and len(observed) == 1
    assert_one_look(observed[0][0], ulid)
    assert (p.state / 'last-sync').read_bytes() == before


@pytest.mark.parametrize('case', ['allowed', 'refused', 'none'])
def test_c3_cross_agent_order_and_verified_header(ready, capsys, monkeypatch, case):
    p, index, ulid, remote = ready
    events = []
    header = copy.deepcopy(index.header(ulid))
    header['title'] = 'verified header'
    if case == 'refused': header['agora']['source']['agent'] = 'agy'
    original_refuse = cli._refuse_cross_agent_source
    original_header = cli._refuse_cross_agent_header
    def source(*args):
        events.append('source')
        return original_refuse(*args)
    def direct(hdr, agent):
        events.append(('header', hdr))
        return original_header(hdr, agent)
    def seen(*args):
        events.append('seen')
        return None if case == 'none' else header
    def sync(*args, **kw):    # #824: _presync refreshes the target with `store.refresh_one`, passing deadline=
        events.append('sync')
        return 'current'
    def gone(*args): events.append('gone')
    def start(paths_, state):
        events.append(('start', state['parent']))
        raise KeyboardInterrupt
    monkeypatch.setattr(cli, '_refuse_cross_agent_source', source)
    monkeypatch.setattr(cli, '_refuse_cross_agent_header', direct)
    monkeypatch.setattr(store, 'seen_current', seen)
    monkeypatch.setattr(store, 'refresh_one', sync)
    monkeypatch.setattr(cli, '_refuse_if_gone', gone)
    monkeypatch.setattr(cli, '_start_child', start)
    code, _, _ = cli_continue(capsys, ulid)
    assert events[0] == 'source' and events[2] == 'seen'
    if case == 'allowed':
        assert code == 130 and events[3:] == [('header', header), ('start', header)]
    elif case == 'refused':
        assert code != 0 and events[3:] == [('header', header)]
    else:
        assert code == 130 and events[3] == 'sync' and events[4] == 'source'
        assert events[6] == 'gone' and events[7][0] == 'start'


def test_c4_changed_drive_uses_sync_header(ready, capsys, monkeypatch):
    from agora import header as h
    p, index, ulid, remote = ready
    md = remote / 'agora' / 'sessions' / ulid / 'session.md'
    header, body = h.split_document(md.read_text())
    header['title'] = 'new on Drive'
    md.write_text(h.dump_document(header, body))
    observed = []
    def stop(paths_, state):
        observed.append((read_calls(remote), state['parent']))
        raise KeyboardInterrupt
    monkeypatch.setattr(cli, '_start_child', stop)
    code, _, err = cli_continue(capsys, ulid)
    assert code == 130 and '內容與本機不同' in err
    # #824: the pre-write refresh is one directed look and one download of that session.md, no whole listing
    assert not any('lsjson' in c and '-R' in c for c in observed[0][0])
    assert any('copyto' in c and f'gdrive:sessions/{ulid}/session.md' in c for c in observed[0][0])
    assert observed[0][1]['title'] == 'new on Drive'


def test_c9_cli_timeout(ready, capsys, monkeypatch):
    p, index, ulid, remote = ready
    assert store.seen_current(p, index, ulid, Look(files_for(ready))) is not None
    monkeypatch.setenv('AGORA_LOOK_TIMEOUT_SECONDS', 'abc')
    started = []
    monkeypatch.setattr(cli, '_start_child', lambda *args: started.append(True))
    code, _, _ = cli_continue(capsys, ulid)
    assert code != 0 and not started
    assert not any('lsjson' in c and '-R' in c for c in read_calls(remote))


@pytest.mark.parametrize('remove_raw', [False, True], ids=['c2', 'c12'])
def test_c2_c12_real_agent_boundary(claude_lab, capsys, monkeypatch, tmp_path, remove_raw):
    """C-2/C-12: snapshot calls at the fake agent's first instruction."""
    import sys
    from test_cli_sync import _import_claude, _continue_claude, FAKE_CLAUDE
    monkeypatch.setenv('AGORA_UPLOAD', 'inline')
    session = _import_claude(capsys)
    ulid = session.split(':')[1]
    p = paths()
    header = store.Index(p).header(ulid)
    raw = header['agora']['raw']
    mirror_raw = p.mirror / ulid / store.raw_name(raw)
    assert mirror_raw.exists()
    if remove_raw:
        mirror_raw.unlink()
    calls_file = tmp_path / 'calls.log'
    calls_file.write_text('')
    snapshot_file = tmp_path / 'at-agent.jsonl'
    raw_file = tmp_path / 'at-agent-raw'
    wrapper = tmp_path / 'observe-claude'
    wrapper.write_text(f'''#!{sys.executable}
import os, pathlib, shutil, sys
shutil.copyfile({str(calls_file)!r}, {str(snapshot_file)!r})
sid = sys.argv[sys.argv.index('--resume') + 1]
home = pathlib.Path(os.environ['AGORA_CLAUDE_HOME']) / '.claude' / 'projects'
source = next(home.glob('*/' + sid + '.jsonl'))
shutil.copyfile(source, {str(raw_file)!r})
os.execv({sys.executable!r}, [{sys.executable!r}, {str(FAKE_CLAUDE)!r}, *sys.argv[1:]])
''')
    wrapper.chmod(0o755)
    monkeypatch.setenv('AGORA_CLAUDE_CMD', str(wrapper))
    monkeypatch.setenv('FAKE_AGENT_MODE', 'noop')
    real_start = cli._start_child
    parent_boundary = []
    def start(paths_, state):
        parent_boundary.append((read_calls(claude_lab['remote']), copy.deepcopy(state['parent'])))
        payload = real_start(paths_, state)
        parent_boundary.append(payload['parent_md5'])
        return payload
    monkeypatch.setattr(cli, '_start_child', start)
    code, _, err = _continue_claude(capsys, claude_lab, session)
    assert code == 0, err
    assert len(parent_boundary) == 2
    assert_one_look(parent_boundary[0][0], ulid)
    agent_calls = [json.loads(line) for line in snapshot_file.read_text().splitlines()]
    listings = [c for c in agent_calls if 'lsjson' in c]
    assert len(listings) == 1 and '-R' not in listings[0]
    assert any(f'sessions/{ulid}' in x for x in listings[0])
    downloads = [c for c in agent_calls if any(x in c for x in ('copy', 'copyto'))
                 and any(i + 1 < len(c) and c[i + 1].startswith('gdrive:') for i, x in enumerate(c) if x in ('copy', 'copyto'))]
    if remove_raw:
        assert downloads and all(f'sessions/{ulid}' in ' '.join(c) for c in downloads)
    else:
        assert not downloads
    assert parent_boundary[1] == parent_boundary[0][1]['agora']['raw']['md5']


@pytest.mark.parametrize('action', ['show', 'edit', 'merge', 'search'])
def test_c14_other_commands_baseline(claude_lab, capsys, monkeypatch, tmp_path, action):
    """C-14: compare complete Drive argv sequences with the pre-change baseline."""
    import os
    import re
    from test_cli_sync import _import_claude, run
    monkeypatch.setenv('AGORA_UPLOAD', 'inline')
    monkeypatch.setenv('EDITOR', 'true')
    session = _import_claude(capsys)
    ulid = session.split(':')[1]
    (tmp_path / 'calls.log').write_text('')
    (paths().state / 'last-sync').write_text('0')
    monkeypatch.setenv('FAKE_CLAUDE_REPLY', json.dumps({'purpose': 'purpose', 'decisions': [], 'progress': 'progress', 'open_questions': []}))
    if action == 'search': argv = ['search', 'session']
    elif action == 'merge': argv = ['merge', 'session', session, '--agent', 'claude']
    else: argv = [action, 'session', session]
    code, _, err = run(capsys, *argv)
    assert code == 0, err
    seq = read_calls(claude_lab['remote'])
    def normalize(arg):
        arg = arg.replace(str(tmp_path), '<TMP>').replace(ulid, '<TARGET>')
        arg = re.sub(r'01[0-9A-HJKMNP-TV-Z]{24}', '<NEWID>', arg)
        arg = re.sub(r'\.files-from-\d+-\d+\.txt', '.files-from-<N>.txt', arg)
        arg = re.sub(r'batch-\d+', 'batch-<N>', arg)
        return arg
    seq = [[normalize(a) for a in call] for call in seq]
    if os.environ.get('RECORD_602_BASELINE'):
        print('BASELINE ' + action + ' ' + json.dumps(seq, ensure_ascii=False))
    else:
        assert seq == C14_BASELINE[action]


# edit's sequence changed on purpose in #608 PR-2 (C-3): the existence check is one directed look instead of a whole listing; the other commands are unchanged
# #824: the pre-write refresh of edit and merge is one directed look at the target (it was one whole listing);
# edit's second look is `_refuse_if_gone`'s, unchanged.
# #1044 (D-1044-1): plain `show` is one directed look at the target (it was one whole `lsjson sessions -R`);
# it no longer lists the tree, so the only path in its one call is the id it was given.
# merge's last call changed on purpose in #787 PR-2 (C-2): the confirmation of the round that saves
# the merged session is one directed look at that folder when the round has <=16 entries (it is one),
# so the pre-change whole listing `lsjson gdrive:sessions -R --fast-list --hash` is gone; the id is a
# new session, hence <NEWID>. >16 entries still confirms with that one whole listing (C-11).
C14_BASELINE = {'show': [['--config', '<TMP>/config/rclone.conf', '--ask-password=false', '--drive-root-folder-id', 'agora', 'lsjson', 'gdrive:sessions/<TARGET>', '--hash', '--files-only']], 'edit': [['--config', '<TMP>/config/rclone.conf', '--ask-password=false', '--drive-root-folder-id', 'agora', 'lsjson', 'gdrive:sessions/<TARGET>', '--hash', '--files-only'], ['--config', '<TMP>/config/rclone.conf', '--ask-password=false', '--drive-root-folder-id', 'agora', 'lsjson', 'gdrive:sessions/<TARGET>', '--hash', '--files-only']], 'merge': [['--config', '<TMP>/config/rclone.conf', '--ask-password=false', '--drive-root-folder-id', 'agora', 'lsjson', 'gdrive:sessions/<TARGET>', '--hash', '--files-only'], ['--config', '<TMP>/config/rclone.conf', '--ask-password=false', '--drive-root-folder-id', 'agora', 'copy', '<TMP>/state/batch-<N>', 'gdrive:sessions', '--no-traverse', '--ignore-times', '--files-from', '<TMP>/state/.files-from-<N>.txt'], ['--config', '<TMP>/config/rclone.conf', '--ask-password=false', '--drive-root-folder-id', 'agora', 'copy', '<TMP>/state/batch-<N>', 'gdrive:sessions', '--no-traverse', '--ignore-times', '--files-from', '<TMP>/state/.files-from-<N>.txt'], ['--config', '<TMP>/config/rclone.conf', '--ask-password=false', '--drive-root-folder-id', 'agora', 'lsjson', 'gdrive:sessions/<NEWID>', '--hash', '--files-only']], 'search': [['--config', '<TMP>/config/rclone.conf', '--ask-password=false', '--drive-root-folder-id', 'agora', 'lsjson', 'gdrive:sessions', '-R', '--fast-list', '--hash', '--files-only']]}


def config_snapshot(p):
    result = {}
    for name in ('config.json', 'config.json.lock'):
        f = p.config / name
        result[name] = (f.read_bytes(), f.stat().st_mtime_ns) if f.exists() else None
    return result


def checked_real(ready, monkeypatch):
    """C-10: inspect real Drive's config and permitted public operations."""
    p, index, ulid, remote = ready
    before, config, changes = snapshot(p, index), config_snapshot(p), index.db.total_changes
    before_calls = read_calls(remote)
    warnings, methods = [], []
    def forbidden(*args, **kwargs):
        pytest.fail('unexpected write or Drive operation')
    real_folder_id = store.Drive.folder_id
    real_known = store.Drive.known_root
    real_list = store.Drive.list_one
    def known(drive):
        methods.append('known_root')
        return real_known(drive)
    def listing(drive, *args, **kwargs):
        methods.append('list_one')
        return real_list(drive, *args, **kwargs)
    def folder(drive):
        assert methods[-1] == 'list_one'
        return real_folder_id(drive)
    with monkeypatch.context() as m:
        m.setattr(store.Index, '__init__', forbidden)
        m.setattr(store.Index, '_tx', forbidden)
        m.setattr(store, 'write_atomic', forbidden)
        m.setattr(store, 'copy_atomic', forbidden)
        m.setattr(store, '_config_lock', forbidden)
        for name in dir(store.Drive):
            # check_deadline only compares the clock and raises (#777); it never reaches Drive
            if not name.startswith('_') and callable(getattr(store.Drive, name)) and name not in ('known_root', 'list_one', 'folder_id', 'check_deadline'):
                m.setattr(store.Drive, name, forbidden)
        m.setattr(store.Drive, 'known_root', known)
        m.setattr(store.Drive, 'list_one', listing)
        m.setattr(store.Drive, 'folder_id', folder)
        result = store.seen_current(p, index, ulid, warn=warnings.append)
    assert index.db.total_changes == changes
    assert snapshot(p, index) == before
    assert config_snapshot(p) == config
    return result, warnings, methods, read_calls(remote)[len(before_calls):]


@pytest.mark.parametrize('case', ['absent', 'other', 'changed_name', 'old_format', 'non_object'])
def test_c6_c10_missing_root(ready, monkeypatch, case):
    p, _, _, _ = ready
    config = p.config / 'config.json'
    if case == 'absent': config.unlink()
    elif case == 'other': config.write_text(json.dumps({'folders': {'different': 'id'}}))
    elif case == 'changed_name': monkeypatch.setenv('AGORA_FOLDER_NAME', 'different')
    elif case == 'old_format': config.write_text(json.dumps({'folder_id': 'old'}))
    else: config.write_text('[]')
    result, warnings, methods, calls_ = checked_real(ready, monkeypatch)
    assert result is None and warnings == [] and calls_ == []
    assert methods == ['known_root']


@pytest.mark.parametrize('case', ['bad_json', 'read_error'])
def test_c8_c10_drive_construction_error(ready, monkeypatch, case):
    p, index, ulid, remote = ready
    config = p.config / 'config.json'
    if case == 'bad_json': config.write_text('{bad')
    else:
        real_read = Path.read_text
        def read(path, *args, **kwargs):
            if path == config:
                raise OSError('configuration unreadable')
            return real_read(path, *args, **kwargs)
        monkeypatch.setattr(Path, 'read_text', read)
    result, warnings, methods, calls_ = checked_real(ready, monkeypatch)
    assert result is None and len(warnings) == 1 and '本機狀態讀不到' in warnings[0]
    assert methods == [] and calls_ == []


def test_c5_c10_real_drive_one_read_only_look(ready, monkeypatch):
    p, index, ulid, _ = ready
    result, warnings, methods, calls_ = checked_real(ready, monkeypatch)
    assert result == index.row(ulid)[1] and warnings == []
    assert methods == ['known_root', 'list_one']
    assert_one_look(calls_, ulid)
    assert len(calls_) == 1


@pytest.mark.parametrize('case,expected', [('present', 'agora'), ('renamed', 'named-id'),
    ('absent', None), ('no_folders', None), ('other', None), ('empty', None),
    ('bad_folders', None), ('non_object', None), ('old_format', None), ('non_string', None)])
def test_c15_known_root_read_only(ready, monkeypatch, case, expected):
    p, _, _, remote = ready
    config = p.config / 'config.json'
    if case == 'absent': config.unlink()
    elif case == 'renamed':
        monkeypatch.setenv('AGORA_FOLDER_NAME', 'alternate')
        config.write_text(json.dumps({'folders': {'alternate': 'named-id'}, 'folder_id': 'old'}))
    elif case == 'no_folders': config.write_text('{}')
    elif case == 'other': config.write_text(json.dumps({'folders': {'other': 'id'}}))
    elif case == 'empty': config.write_text(json.dumps({'folders': {'agora': ''}}))
    elif case == 'bad_folders': config.write_text(json.dumps({'folders': []}))
    elif case == 'non_object': config.write_text('[]')
    elif case == 'old_format': config.write_text(json.dumps({'folder_id': 'old'}))
    elif case == 'non_string': config.write_text(json.dumps({'folders': {'agora': 123}}))
    drive = store.Drive(p)
    before_settings, before_config, before_calls = copy.deepcopy(drive.settings), config_snapshot(p), read_calls(remote)
    def forbidden(*args, **kwargs): pytest.fail('known_root must not write or contact Drive')
    with monkeypatch.context() as m:
        m.setattr(store, '_config_lock', forbidden)
        m.setattr(store, 'write_atomic', forbidden)
        m.setattr(store.Drive, '_run', forbidden)
        result = drive.known_root()
    assert result == expected
    assert drive.settings == before_settings and config_snapshot(p) == before_config
    assert read_calls(remote) == before_calls


def test_c15_same_drive_look_does_not_initialize(ready, monkeypatch):
    p, _, ulid, remote = ready
    drive = store.Drive(p)
    config, settings = config_snapshot(p), copy.deepcopy(drive.settings)
    def forbidden(*args, **kwargs): pytest.fail('unexpected initialization')
    with monkeypatch.context() as m:
        m.setattr(store, '_config_lock', forbidden)
        m.setattr(store, 'write_atomic', forbidden)
        assert drive.known_root()
        files = drive.list_one(ulid, timeout=store.look_timeout())
    assert 'session.md' in files
    assert_one_look(read_calls(remote), ulid)
    assert len(read_calls(remote)) == 1 and config_snapshot(p) == config
    # folder_id's documented in-memory cleanup is allowed only during list_one.
    assert settings.get('folders') == drive.settings.get('folders')
