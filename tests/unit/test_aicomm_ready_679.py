import _guard

import json
import os

import pytest

from aicomm import cli, exit_codes, spool


def test_ready_repeat_preserves_messages_and_state(monkeypatch, tmp_path):
    monkeypatch.setenv('ANGAREION_IDENTITY', 'myaistorage-pm-w1')
    root = tmp_path / 'spool'
    monkeypatch.setenv('AICOMM_SPOOL_DIR', str(root))
    assert cli.main(['ready']) == exit_codes.EXIT_OK
    base = root / 'myaistorage-pm-w1'
    assert json.loads((base / 'ready.json').read_text()) == {'version': 1, 'identity': 'myaistorage-pm-w1'}
    (base / 'messages' / 'existing').write_text('message')
    (base / 'read.json').write_text('state')
    assert cli.main(['ready']) == exit_codes.EXIT_OK
    assert (base / 'messages' / 'existing').read_text() == 'message'
    assert (base / 'read.json').read_text() == 'state'


def test_ready_messages_precede_marker(monkeypatch, tmp_path):
    monkeypatch.setenv('ANGAREION_IDENTITY', 'myaistorage-pm-w1')
    monkeypatch.setenv('AICOMM_SPOOL_DIR', str(tmp_path / 'spool'))
    original = spool._write_ready
    def check(base, identity):
        assert (tmp_path / 'spool' / identity / 'messages').is_dir()
        original(base, identity)
    monkeypatch.setattr(spool, '_write_ready', check)
    assert cli.main(['ready']) == exit_codes.EXIT_OK


@pytest.mark.parametrize('identity', ['', '../other', 'BAD ID'])
def test_ready_rejects_identity(monkeypatch, tmp_path, capsys, identity):
    monkeypatch.setenv('ANGAREION_IDENTITY', identity)
    monkeypatch.setenv('AICOMM_SPOOL_DIR', str(tmp_path / 'spool'))
    assert cli.main(['ready']) == exit_codes.EXIT_USAGE
    assert capsys.readouterr().err
    assert not (tmp_path / 'spool').exists()


def test_ready_rejects_arguments(monkeypatch, capsys):
    monkeypatch.setenv('ANGAREION_IDENTITY', 'myaistorage-pm-w1')
    assert cli.main(['ready', 'bob']) == exit_codes.EXIT_USAGE
    assert capsys.readouterr().err


@pytest.mark.parametrize('failure', ['relative', 'symlink', 'mode', 'owner', 'fsync'])
def test_ready_rejects_unsafe_or_failed_spool(monkeypatch, tmp_path, capsys, failure):
    monkeypatch.setenv('ANGAREION_IDENTITY', 'myaistorage-pm-w1')
    root = tmp_path / 'spool'
    if failure == 'relative':
        monkeypatch.setenv('AICOMM_SPOOL_DIR', 'relative')
    else:
        monkeypatch.setenv('AICOMM_SPOOL_DIR', str(root))
        if failure == 'symlink':
            root.symlink_to(tmp_path, target_is_directory=True)
        elif failure == 'mode':
            root.mkdir(mode=0o755)
            root.chmod(0o755)
        elif failure == 'owner':
            monkeypatch.setattr(spool, '_euid', lambda: os.geteuid() + 1)
        else:
            monkeypatch.setattr(os, 'fsync', lambda fd: (_ for _ in ()).throw(OSError('fsync failed')))
    assert cli.main(['ready']) == exit_codes.EXIT_BACKEND
    assert capsys.readouterr().err
    assert not (root / 'myaistorage-pm-w1' / 'ready.json').exists()


def test_ready_subprocess_starts_no_backend_and_makes_no_connections(monkeypatch, tmp_path):
    import subprocess
    import sys

    guard = tmp_path / 'sitecustomize.py'
    guard.write_text('''import socket\nimport os\n_original = socket.socket.connect\ndef connect(self, address):\n    with open(os.environ["CONNECTION_LOG"], "a") as f: f.write(repr(address) + "\\n")\n    raise RuntimeError("unexpected connection")\nsocket.socket.connect = connect\nsocket.socket.connect_ex = connect\nsocket.socket.sendto = connect\n''')
    fake = tmp_path / 'angareion'
    fake.write_text('#!/bin/sh\nprintf launched >> "$BACKEND_LOG"\nexit 1\n')
    fake.chmod(0o755)
    env = os.environ.copy()
    env.update(ANGAREION_IDENTITY='myaistorage-pm-w1', AICOMM_SPOOL_DIR=str(tmp_path / 'spool'),
               PATH=str(tmp_path) + os.pathsep + env['PATH'], PYTHONPATH=str(tmp_path),
               CONNECTION_LOG=str(tmp_path / 'connections'), BACKEND_LOG=str(tmp_path / 'backend'))
    result = subprocess.run([sys.executable, '-m', 'aicomm', 'ready'], env=env, capture_output=True, text=True)
    assert result.returncode == exit_codes.EXIT_OK, result.stderr
    assert not (tmp_path / 'connections').exists()
    assert not (tmp_path / 'backend').exists()
    assert (tmp_path / 'spool' / 'myaistorage-pm-w1' / 'ready.json').exists()


from _aicomm_fakes import aicomm_world as world


def test_eligible_send_subprocess_has_no_backend_or_non_loopback(world, tmp_path):
    import subprocess
    import sys

    target = 'demo-pm-t1'
    world.sidecar.agents[target] = {'id': target, 'state': 'idle'}
    spool.ensure_reader(str(world.spool_root), target)
    (tmp_path / 'sitecustomize.py').write_text('''import socket, os\n_original = socket.socket.connect\ndef connect(self, address):\n    if not isinstance(address, tuple) or address[0] not in ("127.0.0.1", "::1"):\n        with open(os.environ["CONNECTION_LOG"], "a") as f: f.write(repr(address) + "\\n")\n        raise RuntimeError("non-loopback blocked")\n    return _original(self, address)\nsocket.socket.connect = connect\n_original_ex = socket.socket.connect_ex\ndef connect_ex(self, address):\n    if not isinstance(address, tuple) or address[0] not in ("127.0.0.1", "::1"):\n        with open(os.environ["CONNECTION_LOG"], "a") as f: f.write(repr(address) + "\\n")\n        raise RuntimeError("non-loopback blocked")\n    return _original_ex(self, address)\nsocket.socket.connect_ex = connect_ex\n_original_sendto = socket.socket.sendto\ndef sendto(self, data, *args):\n    address = args[-1]\n    if not isinstance(address, tuple) or address[0] not in ("127.0.0.1", "::1"):\n        with open(os.environ["CONNECTION_LOG"], "a") as f: f.write(repr(address) + "\\n")\n        raise RuntimeError("non-loopback blocked")\n    return _original_sendto(self, data, *args)\nsocket.socket.sendto = sendto\n''')
    fake = tmp_path / 'angareion'
    fake.write_text('#!/bin/sh\nprintf launched >> "$BACKEND_LOG"\nexit 1\n')
    fake.chmod(0o755)
    env = os.environ.copy()
    env.update(ANGAREION_IDENTITY='demo-pm-t2', AICOMM_SPOOL_DIR=str(world.spool_root),
               AICOMM_SIDECAR=world.sidecar.url, PATH=str(tmp_path) + os.pathsep + env['PATH'],
               PYTHONPATH=str(tmp_path), CONNECTION_LOG=str(tmp_path / 'connections'),
               BACKEND_LOG=str(tmp_path / 'backend'))
    result = subprocess.run([sys.executable, '-m', 'aicomm', 'send', '--channel', 'team-demo',
                             '--to', target, '--body', 'hello'], env=env, capture_output=True, text=True)
    assert result.returncode == exit_codes.EXIT_OK, result.stderr
    assert not (tmp_path / 'connections').exists()
    assert not (tmp_path / 'backend').exists()
    assert [r['method'] for r in world.sidecar.requests] == ['GET', 'POST']
    assert len(list((__import__('pathlib').Path(world.spool_root) / target / 'messages').glob('*.json'))) == 1


def test_ready_rejects_missing_identity(monkeypatch, capsys):
    monkeypatch.delenv('ANGAREION_IDENTITY', raising=False)
    assert cli.main(['ready']) == exit_codes.EXIT_USAGE
    assert capsys.readouterr().err


def test_ready_reports_write_failure(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv('ANGAREION_IDENTITY', 'myaistorage-pm-w1')
    monkeypatch.setenv('AICOMM_SPOOL_DIR', str(tmp_path / 'spool'))
    def fail(*args):
        raise OSError('write failed')
    monkeypatch.setattr(spool, '_write_ready', fail)
    assert cli.main(['ready']) == exit_codes.EXIT_BACKEND
    assert 'write failed' in capsys.readouterr().err
    assert not (tmp_path / 'spool' / 'myaistorage-pm-w1' / 'ready.json').exists()


def test_fallback_subprocess_uses_one_get_and_post(world, tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    wrapper = tmp_path / 'angareion'
    wrapper.write_text('''#!%s
import os, sys, json
from pathlib import Path
from angareion import cli
from angareion.config import Config
from angareion.backend import Entity
from angareion.transport import HttpResponse
class Store:
    def ensure_fresh(self): pass
    def entity_for(self, channel):
        return Entity(channel=channel, backend="github-main", repo="owner/repo", issue=10)
class Transport:
    def request(self, method, url, headers=None, body=None, timeout=None):
        with open(os.environ["HTTP_LOG"], "a") as f: f.write(method + "\\n")
        if method == "GET": return HttpResponse(200, {}, b'{"number":10,"title":"team-demo","comments":0,"state":"open"}')
        if method == "POST": return HttpResponse(201, {}, b'{}')
        raise AssertionError(method)
base = Path(os.environ["FAKE_BASE"])
config = Config(identity="demo-pm-t2", config_dir=base, registry_repo="owner/repo", registry_issue=1,
                token_file=base / "unused", state_dir=base / "state", config_file=base / "unused-config")
cli.load_config = lambda: config
cli.load_token = lambda config: "fake-token"
with open(os.environ["BACKEND_LOG"], "a") as f: f.write("start\\n")
sys.exit(cli.main(sys.argv[1:], store=Store(), transport=Transport()))
''' % sys.executable)
    wrapper.chmod(0o755)
    env = os.environ.copy()
    env.update(ANGAREION_IDENTITY='demo-pm-t2', ANGAREION_USAGE='off', AICOMM_SPOOL_DIR=str(world.spool_root),
               AICOMM_SIDECAR=world.sidecar.url, PATH=str(tmp_path) + os.pathsep + env['PATH'],
               HTTP_LOG=str(tmp_path / 'http'), BACKEND_LOG=str(tmp_path / 'backend'), FAKE_BASE=str(tmp_path))
    result = subprocess.run([sys.executable, '-m', 'aicomm', 'send', '--channel', 'team-demo',
                             '--to', 'demo-pm-t1', '--no-wake', '--body', 'hello'], env=env, capture_output=True, text=True)
    assert result.returncode == exit_codes.EXIT_OK, result.stderr
    assert (tmp_path / 'backend').read_text().splitlines() == ['start']
    assert (tmp_path / 'http').read_text().splitlines() == ['GET', 'POST']
    assert not list(Path(world.spool_root).glob('**/messages/*.json'))
