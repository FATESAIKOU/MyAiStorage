import _guard

import fcntl
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys

import pytest
from angareion.transport import HttpResponse
from angareion.usage import FileUsageLog, NullUsageLog, UsageRecord, UsageTransport, path_class


class Inner:
    def __init__(self, result): self.result = result
    def request(self, *args, **kwargs):
        if isinstance(self.result, Exception): raise self.result
        return self.result


class Sink:
    def __init__(self): self.records = []
    def append(self, record): self.records.append(record)


def record():
    return UsageRecord(1, '2026-01-01T00:00:00Z', 'project-pm-w1', 'read', 'GET', 'issues', 200, False)


@pytest.mark.parametrize('status', [200, 304, 401, 403, 429, 500])
def test_c1_response_and_conditional(status):
    sink = Sink(); response = HttpResponse(status, {}, b'')
    assert UsageTransport(Inner(response), log=sink).request('GET', '/repos/a/b/issues', headers={'if-NONE-match': 'private'}) is response
    assert len(sink.records) == 1 and sink.records[0].status == status and sink.records[0].conditional


def test_c2_each_transport_attempt():
    sink = Sink(); transport = UsageTransport(Inner(HttpResponse(200, {}, b'')), log=sink)
    for _ in range(3): transport.request('GET', '/repos/a/b/issues')
    assert len(sink.records) == 3


def test_c3_exception_preserved():
    error = TimeoutError('secret-canary'); sink = Sink()
    with pytest.raises(TimeoutError) as e: UsageTransport(Inner(error), log=sink).request('GET', '/')
    assert e.value is error and sink.records[0].status is None and 'secret-canary' not in str(sink.records)


def test_c4_failures_isolated(tmp_path):
    class Bad:
        def append(self, record): raise OSError()
    response = HttpResponse(200, {}, b'')
    assert UsageTransport(Inner(response), log=Bad()).request('GET', '/') is response
    assert UsageTransport(Inner(response), log=Bad(), clock=lambda: 1/0).request('GET', '/') is response
    NullUsageLog().append(record()); assert not (tmp_path / "usage").exists()


def test_c5_schema():
    sink = Sink(); UsageTransport(Inner(HttpResponse(200, {}, b'')), log=sink, identity='bad', command='bad').request('bad', '/')
    r = sink.records[0].fields()
    assert set(r) == {'version', 'at', 'identity', 'command', 'method', 'path_class', 'status', 'conditional'}
    assert r['at'].endswith('Z') and r['identity'] is None and r['command'] == 'unknown' and r['method'] == 'OTHER'


@pytest.mark.parametrize(('path', 'expected'), [('/repos/a/b/issues','issues'), ('/repos/a/b/issues/1?x=1','issue'), ('/repos/a/b/issues/1/comments','issue_comments'), ('/repos/a/b/issues/comments/2','issue_comment'), ('/repos/a/b/contents/a/b','repository_contents'), ('/repos/a/b/issues/no','other')])
def test_c6_classification_and_privacy(tmp_path, path, expected):
    sink = Sink(); log = FileUsageLog(tmp_path)
    response = HttpResponse(200, {'secret': 'canary-response'}, b'canary-body')
    for target in (sink, log): UsageTransport(Inner(response), log=target).request('GET', 'https://canary-host' + path + '?canary-query', headers={'Authorization':'canary-auth'}, body=b'canary-body')
    assert sink.records[0].path_class == expected
    assert 'canary' not in str(sink.records) and 'canary' not in (tmp_path/'usage/requests.jsonl').read_text()


@pytest.mark.parametrize(('value', 'expected'), [('2', 2), ('-1', None), ('x', None), (str(2**63), None)])
def test_c7_used(value, expected):
    sink = Sink(); UsageTransport(Inner(HttpResponse(304, {'X-RateLimit-Used': value}, b'')), log=sink).request('GET', '/')
    assert sink.records[0].ratelimit_used == expected


def test_c8_lazy(tmp_path):
    FileUsageLog(tmp_path); assert not (tmp_path / "usage").exists()


def _write(root, barrier):
    barrier.wait(); FileUsageLog(root).append(record())


def test_c9_processes_and_busy_lock(tmp_path):
    log = FileUsageLog(tmp_path); log.append(record())
    lock = os.open(tmp_path/'usage/requests.lock', os.O_RDWR); fcntl.flock(lock, fcntl.LOCK_EX)
    barrier = multiprocessing.Barrier(2); p = multiprocessing.Process(target=_write, args=(tmp_path, barrier)); p.start(); barrier.wait(); p.join(5)
    try:
        assert p.exitcode == 0 and len((tmp_path/'usage/requests.jsonl').read_text().splitlines()) == 1
    finally:
        if p.is_alive(): p.terminate(); p.join()
        os.close(lock)


def test_c10_rotation_permissions_symlink(tmp_path):
    line = len((json.dumps(record().fields(), separators=(',', ':'))+'\n').encode())
    log = FileUsageLog(tmp_path, max_bytes=line); log.append(record()); log.append(record())
    d = tmp_path/'usage'; assert (d/'requests.jsonl').stat().st_size == line and (d/'requests.jsonl.1').stat().st_size == line
    assert d.stat().st_mode & 0o777 == 0o700 and (d/'requests.jsonl').stat().st_mode & 0o777 == 0o600
    (d/'requests.jsonl').unlink(); victim = tmp_path/'victim'; victim.write_text('safe'); (d/'requests.jsonl').symlink_to(victim); log.append(record()); assert victim.read_text() == 'safe'


def test_c11_partial_tail(tmp_path):
    log = FileUsageLog(tmp_path); log.append(record()); path = tmp_path/'usage/requests.jsonl'
    with path.open('ab') as f: f.write(b'partial')
    log.append(record()); assert len([json.loads(x) for x in path.read_text().splitlines()]) == 2


def test_c12_offline(tmp_path):
    log = FileUsageLog(tmp_path); log.append(record()); path = tmp_path/'usage/requests.jsonl'
    with path.open('a') as f: f.write('invalid\n')
    script = Path(__file__).resolve().parents[2]/'scripts/angareion_usage.py'
    p = subprocess.run([sys.executable, str(script), str(path), str(path)], capture_output=True, text=True)
    assert p.returncode == 0 and 'project-pm-w1\tread\t200\t1\t0' in p.stdout and 'Skipped 1' in p.stderr
    assert subprocess.run([sys.executable, str(script), str(tmp_path/'missing')], capture_output=True).returncode == 1


def _cli_setup(monkeypatch, tmp_path, transport, callback):
    import angareion.cli as cli
    from angareion.config import Config
    from _angareion_fakes import StaticResolver, entity
    cfg = Config(identity='project-pm-w1', config_dir=tmp_path, registry_repo='owner/repo', registry_issue=3, state_dir=tmp_path/'state')
    import os
    if not os.environ.get('ANGAREION_IDENTITY'):
        monkeypatch.setenv('ANGAREION_IDENTITY', 'project-pm-w1')  # #759: reading needs an explicit identity
    monkeypatch.setattr(cli, 'load_config', lambda: cfg)
    monkeypatch.setattr(cli, 'load_token', lambda config: 'fake')
    clients = {}
    original = cli.RegistryClient
    def registry(*args, **kwargs):
        clients['registry'] = original(*args, **kwargs)
        return clients['registry']
    monkeypatch.setattr(cli, 'RegistryClient', registry)
    monkeypatch.setattr(cli, 'cmd_read', lambda args, config, app, token: callback(config, app.backend, clients['registry']))
    store = StaticResolver([entity()])
    return cli.main(['read'], store=store, transport=transport)


def test_c2_cli_shared_pagination_and_retries(monkeypatch, tmp_path):
    from _angareion_fakes import entity
    from angareion.registry import post_with_retries
    class Pages:
        def __init__(self): self.calls = []
        def request(self, method, url, headers=None, body=None, timeout=None):
            self.calls.append((method, url))
            if len(self.calls) == 1:
                return HttpResponse(200, {'Link': '<https://api.github.com/next>; rel="next"'}, b'[]')
            return HttpResponse(200, {}, b'[]' if method == 'GET' else b'{}')
    inner = Pages()
    def callback(config, backend, registry):
        assert backend.transport is registry.transport and isinstance(backend.transport, UsageTransport)
        backend._listing(entity(), None)
        registry.list_comments(1)
        return 0
    assert _cli_setup(monkeypatch, tmp_path, inner, callback) == 0
    lines = (tmp_path/'state/usage/requests.jsonl').read_text().splitlines()
    assert len(inner.calls) == len(lines) == 3

    class Retry:
        def __init__(self): self.calls = 0
        def request(self, *args, **kwargs):
            self.calls += 1
            return HttpResponse(500 if self.calls < 3 else 201, {}, b'{}')
    retry = Retry()
    def callback_retry(config, backend, registry):
        assert backend.transport is registry.transport
        post_with_retries(registry, 'test', sleeper=lambda _: None)
        return 0
    assert _cli_setup(monkeypatch, tmp_path/'retry', retry, callback_retry) == 0
    assert retry.calls == len((tmp_path/'retry/state/usage/requests.jsonl').read_text().splitlines()) == 3


def test_c3_client_error_mapping_and_validation():
    from _angareion_fakes import StaticResolver
    from angareion.backend import BackendError, BackendRef
    from angareion.github import GitHubIssuesBackend
    from angareion.registry import RegistryClient, RegistryError
    sink = Sink(); transport = UsageTransport(Inner(TimeoutError('private')), log=sink)
    backend = GitHubIssuesBackend(StaticResolver([]), transport=transport)
    with pytest.raises(ValueError): backend.create_channel('', BackendRef(name='x', type='github', repo='a/b'))
    assert not sink.records
    with pytest.raises(BackendError): backend._request('GET', '/repos/a/b/issues')
    with pytest.raises(RegistryError): RegistryClient('a/b', 1, transport=transport).list_comments(1)
    assert len(sink.records) == 2 and all(r.status is None for r in sink.records)


@pytest.mark.parametrize('stage', ['record', 'clock', 'open', 'permission', 'lock', 'rotation', 'write', 'close'])
@pytest.mark.parametrize('failed', [False, True])
def test_c4_faults_do_not_change_result_or_output(monkeypatch, tmp_path, capsys, stage, failed):
    import angareion.usage as usage
    root = tmp_path/'state'; log = FileUsageLog(root, max_bytes=200)
    if stage == 'rotation': log.append(record())
    response = HttpResponse(200, {}, b''); error = TimeoutError('original')
    def fail(*args, **kwargs): raise OSError('private failure')
    clock = None
    if stage == 'record': monkeypatch.setattr(usage, 'UsageRecord', fail)
    elif stage == 'clock': clock = fail
    elif stage == 'open': monkeypatch.setattr(usage.os, 'open', fail)
    elif stage == 'permission': monkeypatch.setattr(usage.os, 'fchmod', fail)
    elif stage == 'lock': monkeypatch.setattr(usage.fcntl, 'flock', fail)
    elif stage == 'rotation': monkeypatch.setattr(usage.os, 'replace', fail)
    elif stage == 'write': monkeypatch.setattr(usage.os, 'write', fail)
    elif stage == 'close':
        close = usage.os.close
        def failing_close(fd): close(fd); raise OSError('private failure')
        monkeypatch.setattr(usage.os, 'close', failing_close)
    wrapped = UsageTransport(Inner(error if failed else response), log=log, clock=clock)
    if failed:
        with pytest.raises(TimeoutError) as got: wrapped.request('GET', '/repos/a/b/issues')
        assert got.value is error
    else: assert wrapped.request('GET', '/repos/a/b/issues') is response
    output = capsys.readouterr(); assert output.out == output.err == ''


def test_c5_environment_identity_and_record_types(monkeypatch, tmp_path):
    from datetime import datetime, timezone, timedelta
    monkeypatch.setenv('ANGAREION_IDENTITY', 'other-impl-w2-2')
    inner = Inner(HttpResponse(200, {}, b'[]'))
    def callback(config, backend, registry):
        assert config.identity == 'other-impl-w2-2'
        backend.transport.request('GET', '/repos/a/b/issues')
        return 0
    assert _cli_setup(monkeypatch, tmp_path, inner, callback) == 0
    obj = json.loads((tmp_path/'state/usage/requests.jsonl').read_text())
    assert obj['identity'] == 'other-impl-w2-2'
    sink = Sink(); wrapped = UsageTransport(inner, log=sink, identity='project-pm-w1', clock=lambda: datetime(2026, 1, 1, 3, tzinfo=timezone(timedelta(hours=3))))
    wrapped.request('GET', '/')
    r = sink.records[0].fields()
    assert r['at'] == '2026-01-01T00:00:00Z' and r['identity'] == 'project-pm-w1'
    assert type(r['version']) is int and type(r['conditional']) is bool and type(r['status']) is int
    assert all(type(r[k]) is str for k in ('at', 'identity', 'command', 'method', 'path_class'))


@pytest.mark.parametrize(('url', 'expected'), [
    ('repos/o/r/issues', 'issues'), ('https://host/repos/o/r/issues/3?x#f', 'issue'),
    ('/repos/o/r/issues/3/comments', 'issue_comments'), ('/repos/o/r/issues/comments/3', 'issue_comment'),
    ('/repos/o/r/contents/private/file', 'repository_contents'), ('/repos/o/r/issues/three', 'other'),
    ('/repos/o/r/issues/1/comments/extra', 'other'), ('/repos/o/r/issues/', 'other'),
    ('/repos/o/r/contents/', 'other'), ('https://evil/repos/o/r/issues%2F3', 'other'),
])
def test_c6_path_shapes(url, expected): assert path_class(url) == expected


def test_c6_all_canaries_all_generations(tmp_path):
    sink = Sink(); log = FileUsageLog(tmp_path, max_bytes=220)
    response = HttpResponse(200, {'unused': 'canaryheader'}, b'canaryresponse')
    args = ('GET', 'https://canaryhost/repos/canaryowner/canaryrepo/contents/canarycontents?canaryquery#canaryfragment')
    for target in (sink, log, log, log):
        UsageTransport(Inner(response), log=target).request(*args, headers={'Authorization': 'canaryauth'}, body=b'canarybody')
    for target in (sink, log):
        with pytest.raises(TimeoutError): UsageTransport(Inner(TimeoutError('canaryexception')), log=target).request(*args)
    assert all(r.path_class == 'repository_contents' for r in sink.records)
    assert 'canary' not in repr(sink.records)
    for p in (tmp_path/'usage').glob('requests.jsonl*'): assert 'canary' not in p.read_text()


@pytest.mark.parametrize(('setting', 'enabled'), [(None, True), ('', True), ('on', True), ('1', True), ('off', False), ('0', False), ('bogus', False)])
def test_c8_cli_switch(monkeypatch, tmp_path, setting, enabled):
    if setting is None: monkeypatch.delenv('ANGAREION_USAGE', raising=False)
    else: monkeypatch.setenv('ANGAREION_USAGE', setting)
    inner = Inner(HttpResponse(200, {}, b'[]'))
    def callback(config, backend, registry): backend.transport.request('GET', '/repos/a/b/issues'); return 0
    assert _cli_setup(monkeypatch, tmp_path, inner, callback) == 0
    assert (tmp_path/'state/usage').exists() == enabled


def test_c8_library_no_implicit_log(tmp_path):
    from _angareion_fakes import StaticResolver
    from angareion.github import GitHubIssuesBackend
    from angareion.registry import RegistryClient
    inner = Inner(HttpResponse(200, {}, b'[]'))
    GitHubIssuesBackend(StaticResolver([]), transport=inner)._request('GET', '/repos/a/b/issues')
    RegistryClient('a/b', 1, transport=inner).list_comments(1)
    assert not (tmp_path/'usage').exists()


def _competing_writer(root, barrier, queue, index, limit):
    from dataclasses import replace
    import angareion.usage as usage
    original = usage.os.write
    written = []
    def write(fd, data):
        count = original(fd, data)
        if count == len(data): written.append(index)
        return count
    usage.os.write = write
    barrier.wait()
    log = FileUsageLog(root, max_bytes=limit)
    log.append(replace(record(), at=f'2026-01-01T00:00:{index:02}Z'))
    queue.put(written)


def _race_writers(root, count, limit):
    ctx = multiprocessing.get_context('fork'); barrier = ctx.Barrier(count + 1); queue = ctx.Queue()
    processes = [ctx.Process(target=_competing_writer, args=(root, barrier, queue, i, limit)) for i in range(count)]
    for p in processes: p.start()
    barrier.wait(timeout=5)
    try:
        results = [queue.get(timeout=5) for p in processes]
        for p in processes: p.join(5); assert p.exitcode == 0
        return [i for result in results for i in result]
    finally:
        for p in processes:
            if p.is_alive(): p.terminate(); p.join()
        queue.close()


def test_c9_concurrent_successes_are_complete(tmp_path):
    written = _race_writers(tmp_path, 12, 1024*1024)
    rows = [json.loads(line) for line in (tmp_path/'usage/requests.jsonl').read_text().splitlines()]
    assert written and sorted(int(r['at'][17:19]) for r in rows) == sorted(written)


def _busy_request(root, ready, queue):
    ready.wait()
    response = HttpResponse(200, {}, b'')
    actual = UsageTransport(Inner(response), log=FileUsageLog(root)).request('GET', '/repos/a/b/issues')
    queue.put(actual is response)


def test_c9_busy_lock_http_succeeds(tmp_path):
    log = FileUsageLog(tmp_path); log.append(record())
    fd = os.open(tmp_path/'usage/requests.lock', os.O_RDWR); fcntl.flock(fd, fcntl.LOCK_EX)
    event = multiprocessing.Event(); queue = multiprocessing.Queue()
    p = multiprocessing.Process(target=_busy_request, args=(tmp_path, event, queue)); p.start(); event.set()
    try:
        assert queue.get(timeout=5) is True
        p.join(5); assert p.exitcode == 0
        assert len((tmp_path/'usage/requests.jsonl').read_text().splitlines()) == 1
    finally:
        if p.is_alive(): p.terminate(); p.join()
        os.close(fd); queue.close()


def test_c10_concurrent_rotation_is_bounded(tmp_path):
    size = len((json.dumps(record().fields(), separators=(',', ':'))+'\n').encode())
    log = FileUsageLog(tmp_path, max_bytes=size * 2); log.append(record()); log.append(record())
    assert (tmp_path/'usage/requests.jsonl').stat().st_size == size * 2
    assert not (tmp_path/'usage/requests.jsonl.1').exists()
    _race_writers(tmp_path, 12, size * 2)
    directory = tmp_path/'usage'
    assert {p.name for p in directory.iterdir()} == {'requests.lock', 'requests.jsonl', 'requests.jsonl.1'}
    for path in (directory/'requests.jsonl', directory/'requests.jsonl.1'):
        assert path.stat().st_size <= size * 2
        for line in path.read_text().splitlines(): json.loads(line)
    assert (directory/'requests.lock').stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('failure', ['short', 'enospc'])
def test_c11_write_failure_repaired(monkeypatch, tmp_path, failure):
    import angareion.usage as usage
    log = FileUsageLog(tmp_path); log.append(record())
    original = usage.os.write
    def broken(fd, data):
        if failure == 'short': return original(fd, data[:10])
        raise OSError('ENOSPC')
    with monkeypatch.context() as m:
        m.setattr(usage.os, 'write', broken); log.append(record())
    log.append(record())
    lines = (tmp_path/'usage/requests.jsonl').read_text().splitlines()
    assert len(lines) == 2 and all(json.loads(line) for line in lines)


def test_c11_oversize_and_oversized_history(tmp_path):
    from dataclasses import replace
    log = FileUsageLog(tmp_path, max_bytes=400)
    log.append(replace(record(), at='x'*1100)); assert not (tmp_path/'usage').exists()
    log.append(record()); current = tmp_path/'usage/requests.jsonl'; old = tmp_path/'usage/requests.jsonl.1'
    current.write_bytes(b'x'*401); old.write_bytes(b'x'*401)
    log.append(record())
    assert len(current.read_bytes()) <= 400 and old.stat().st_size <= 400
    assert len([json.loads(x) for x in current.read_text().splitlines()]) == 1


def test_c11_rollback_failure_repairs_next_write(monkeypatch, tmp_path):
    import angareion.usage as usage
    log = FileUsageLog(tmp_path); log.append(record())
    write = usage.os.write
    def short(fd, data): return write(fd, data[:10])
    with monkeypatch.context() as m:
        m.setattr(usage.os, 'write', short)
        m.setattr(usage.os, 'ftruncate', lambda *a: (_ for _ in ()).throw(OSError()))
        log.append(record())
    log.append(record())
    lines = (tmp_path/'usage/requests.jsonl').read_text().splitlines()
    assert len(lines) == 2 and all(json.loads(line) for line in lines)


def _load_script():
    import importlib.util
    script = Path(__file__).resolve().parents[2]/'scripts/angareion_usage.py'
    spec = importlib.util.spec_from_file_location('usage_script', script); mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod


def test_c12_script_enums_match_writer():
    from angareion import usage
    mod = _load_script()
    assert mod.COMMANDS == usage.COMMANDS | {'unknown'}
    assert mod.METHODS == usage.METHODS | {'OTHER'}
    assert mod.CLASSES == usage.CLASSES


def test_c12_identity_matches_reference():
    import ainame
    from ainame import is_valid
    from angareion.usage import _identity
    mod = _load_script()
    names = ['project-pm-w1', 'p-impl-w1-1', 'p-rev-test-1', 'p-impl-pm-1', 'p-pm-w1-1', 'p-impl-w1-01', 'p-pm-1', 'x'*30+'-pm-a', 'p--pm-a', 'p-arch-a-99']
    # boundaries: exactly MAX_LEN, one over, exactly TEAM_MAX_LEN, one over
    team = 't'*ainame.TEAM_MAX_LEN
    pad = 'p'*(ainame.MAX_LEN - len(f'-pm-{team}'))
    names += [f'{pad}-pm-{team}', f'p{pad}-pm-{team}', f'p-pm-{team}', f'p-pm-{team}x']
    roles = list(ainame.ROLES) + ['x']
    for project in ['p', 'p-impl', '1', 'p--x']:
        for role in roles:
            for team in ['w1', 'pm', '1', 'longteam9']:
                for suffix in ['', '-1', '-0', '-01', '-99', '-100']:
                    names.append(f'{project}-{role}-{team}{suffix}')
    assert any(len(n) == ainame.MAX_LEN and is_valid(n) for n in names)
    assert any(is_valid(n) is False and len(n) == ainame.MAX_LEN + 1 for n in names)
    for name in names:
        assert bool(mod.IDENTITY.fullmatch(name)) == is_valid(name), name
        assert (_identity(name) == name) == is_valid(name), name
    for bad in (None, 5, b'p-pm-w1', ['p-pm-w1'], 'p-pm-w1' + 'x'*300, ''):
        assert _identity(bad) is None


def test_c12_multifile_bad_lines_and_offline(monkeypatch, tmp_path, capsys):
    import importlib.util
    import socket
    import sys
    script = Path(__file__).resolve().parents[2]/'scripts/angareion_usage.py'
    spec = importlib.util.spec_from_file_location('usage_script_test', script); mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    monkeypatch.setattr(socket, 'socket', lambda *a, **kw: pytest.fail('network attempted'))
    first = tmp_path/'a'; second = tmp_path/'b'
    base = record().fields(); base['ratelimit_used'] = 999
    one = dict(base, identity='z-pm-w1', conditional=True)
    two = dict(base, identity='a-pm-w1', status=None)
    first.write_text(json.dumps(one)+'\n'+json.dumps(dict(base, version=2))+'\n'+'x'*1025+'\ninvalid\n')
    second.write_text(json.dumps(two)+'\n'+json.dumps(two)+'\n')
    monkeypatch.setattr(sys, 'argv', ['usage', str(second), str(first), str(first)])
    assert mod.main() == 0
    out = capsys.readouterr()
    assert out.out.splitlines() == ['identity\tcommand\tstatus\trequests\tconditional_requests', 'a-pm-w1\tread\tunknown\t2\t0', 'z-pm-w1\tread\t200\t1\t1']
    assert out.err == 'Skipped 3 invalid lines\n'
    monkeypatch.setattr(sys, 'argv', ['usage', str(tmp_path/'missing')]); assert mod.main() == 1


@pytest.mark.parametrize('status', [200, 304])
@pytest.mark.parametrize(('header', 'expected'), [(None, None), ('0', 0), ('00000000000000000000002', 2), ('9223372036854775807', 2**63-1), ('+1', None), (' 2', None)])
def test_c7_header_boundaries_and_absence(status, header, expected):
    sink = Sink(); headers = {} if header is None else {'X-RATElimit-USED': header}
    inner = Inner(HttpResponse(status, headers, b''))
    UsageTransport(inner, log=sink).request('GET', '/')
    assert len(sink.records) == 1 and sink.records[0].ratelimit_used == expected
    assert ('ratelimit_used' in sink.records[0].fields()) == (expected is not None)


def test_c4_sink_failure_preserves_exception(capsys):
    class Bad:
        def append(self, record): raise RuntimeError('private')
    original = TimeoutError('original')
    with pytest.raises(TimeoutError) as caught:
        UsageTransport(Inner(original), log=Bad()).request('GET', '/')
    assert caught.value is original
    result = capsys.readouterr(); assert result.out == result.err == ''


def _fifo_append_returns(root):
    FileUsageLog(root).append(record())


@pytest.mark.parametrize('name', ['requests.jsonl', 'requests.jsonl.1', 'requests.lock'])
def test_w1_fifo_is_rejected_without_blocking(tmp_path, name):
    d = tmp_path/'usage'; d.mkdir(mode=0o700); os.mkfifo(d/name)
    reader = os.open(d/name, os.O_RDONLY | os.O_NONBLOCK)  # keeps any written bytes observable
    p = multiprocessing.get_context('fork').Process(target=_fifo_append_returns, args=(tmp_path,)); p.start(); p.join(5)
    try:
        assert p.exitcode == 0, 'append blocked or crashed on FIFO'
        assert os.read(reader, 10) == b''
    finally:
        os.close(reader)
        if p.is_alive(): p.terminate(); p.join()


def test_w1_usage_directory_symlink_not_followed(tmp_path):
    target = tmp_path/'target'; target.mkdir(); (tmp_path/'state').mkdir(); (tmp_path/'state/usage').symlink_to(target)
    FileUsageLog(tmp_path/'state').append(record())
    assert list(target.iterdir()) == []


def test_w1_lock_symlink_not_followed(tmp_path):
    d = tmp_path/'usage'; d.mkdir(mode=0o700); victim = tmp_path/'victim'; victim.write_text('safe')
    (d/'requests.lock').symlink_to(victim)
    FileUsageLog(tmp_path).append(record())
    assert victim.read_text() == 'safe' and not (d/'requests.jsonl').exists()


def test_w1_existing_loose_permissions_tightened(tmp_path):
    d = tmp_path/'usage'; d.mkdir()
    FileUsageLog(tmp_path).append(record()); FileUsageLog(tmp_path, max_bytes=1).append(record())
    for name, mode in (('requests.jsonl', 0o666), ('requests.jsonl.1', 0o644), ('requests.lock', 0o644)):
        (d/name).touch(); os.chmod(d/name, mode)
    os.chmod(d, 0o777)
    FileUsageLog(tmp_path).append(record())
    assert d.stat().st_mode & 0o777 == 0o700
    for name in ('requests.jsonl', 'requests.jsonl.1', 'requests.lock'):
        assert (d/name).stat().st_mode & 0o777 == 0o600, name


def test_w1_foreign_owner_file_rejected(monkeypatch, tmp_path):
    import angareion.usage as usage
    d = tmp_path/'usage'; d.mkdir(mode=0o700)
    real = os.fstat
    class Foreign:
        def __init__(self, st): self.st_mode, self.st_uid, self.st_size = st.st_mode, st.st_uid + 1, st.st_size
    monkeypatch.setattr(usage.os, 'fstat', lambda fd: Foreign(real(fd)))
    FileUsageLog(tmp_path).append(record())
    assert not (d/'requests.jsonl').exists()


def test_w1_foreign_owner_directory_rejected(monkeypatch, tmp_path):
    import angareion.usage as usage
    monkeypatch.setattr(usage.os, 'geteuid', lambda: os.geteuid() + 1)
    FileUsageLog(tmp_path).append(record())
    assert list((tmp_path/'usage').iterdir()) == []


def _cli_command(monkeypatch, tmp_path, argv, name):
    import angareion.cli as cli
    from angareion.config import Config
    from _angareion_fakes import StaticResolver, entity
    cfg = Config(identity='project-pm-w1', config_dir=tmp_path, registry_repo='owner/repo', registry_issue=3, state_dir=tmp_path/'state')
    monkeypatch.setenv('ANGAREION_IDENTITY', 'project-pm-w1')  # #759
    monkeypatch.setattr(cli, 'load_config', lambda: cfg)
    monkeypatch.setattr(cli, 'load_token', lambda config: 'fake')
    def callback(args, config, app, *rest):
        app.backend.transport.request('GET', '/repos/a/b/issues'); return 0
    monkeypatch.setattr(cli, 'cmd_' + name, callback)
    return cli.main(argv, store=StaticResolver([entity()]), transport=Inner(HttpResponse(200, {}, b'[]')))


@pytest.mark.parametrize('argv', [['read'], ['wait', '--timeout', '1'], ['log']])
def test_w2_cli_command_value_recorded(monkeypatch, tmp_path, argv):
    assert _cli_command(monkeypatch, tmp_path, argv, argv[0]) == 0
    obj = json.loads((tmp_path/'state/usage/requests.jsonl').read_text())
    assert obj['command'] == argv[0]


def test_l1_library_writes_nothing_under_state_or_home(tmp_path):
    from _angareion_fakes import StaticResolver
    from angareion.github import GitHubIssuesBackend
    from angareion.registry import RegistryClient
    inner = Inner(HttpResponse(200, {}, b'[]'))
    GitHubIssuesBackend(StaticResolver([]), transport=inner)._request('GET', '/repos/a/b/issues')
    RegistryClient('a/b', 1, transport=inner).list_comments(1)
    roots = {Path(os.environ['HOME']), Path(os.environ['ANGAREION_STATE_DIR']), tmp_path}
    for root in roots:
        assert not list(root.glob('**/usage')) if root.exists() else True


@pytest.mark.parametrize('exc', [KeyboardInterrupt, SystemExit])
def test_m15_base_exceptions_propagate(exc):
    class Bad:
        def append(self, record): raise exc()
    with pytest.raises(exc):
        UsageTransport(Inner(HttpResponse(200, {}, b'')), log=Bad()).request('GET', '/')
    with pytest.raises(exc):
        UsageTransport(Inner(TimeoutError('x')), log=Bad()).request('GET', '/')


@pytest.mark.parametrize(('status', 'expected'), [(99, None), (100, 100), (599, 599), (600, None), (700, None)])
def test_m21_status_range(status, expected):
    sink = Sink(); UsageTransport(Inner(HttpResponse(status, {}, b'')), log=sink).request('GET', '/')
    assert sink.records[0].status == expected


def test_m27_script_rejects_valid_json_over_line_limit(tmp_path, capsys, monkeypatch):
    import importlib.util
    script = Path(__file__).resolve().parents[2]/'scripts/angareion_usage.py'
    spec = importlib.util.spec_from_file_location('usage_script_long', script); mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    good = json.dumps(record().fields())
    path = tmp_path/'long'; path.write_text(good + ' '*1100 + '\n' + good + '\n')
    monkeypatch.setattr(sys, 'argv', ['usage', str(path)])
    assert mod.main() == 0
    out = capsys.readouterr()
    assert out.out.splitlines()[1:] == ['project-pm-w1\tread\t200\t1\t0'] and out.err == 'Skipped 1 invalid lines\n'
