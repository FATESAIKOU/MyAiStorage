import _guard

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from _aicomm_fakes import aicomm_world as world
from aicomm import spool


GUARD = r'''
import os, socket

def check(address):
    if not isinstance(address, tuple) or address[0] not in ('127.0.0.1', '::1'):
        with open(os.environ['EXTERNAL_LOG'], 'a') as f: f.write(repr(address) + '\n')
        raise OSError('non-loopback blocked')
for method in ('connect', 'connect_ex'):
    original = getattr(socket.socket, method)
    def make(original):
        def guarded(self, address):
            check(address)
            return original(self, address)
        return guarded
    setattr(socket.socket, method, make(original))
original_sendto = socket.socket.sendto
def sendto(self, data, *args):
    check(args[-1])
    return original_sendto(self, data, *args)
socket.socket.sendto = sendto
original_sendmsg = socket.socket.sendmsg
def sendmsg(self, buffers, *args):
    if len(args) >= 3: check(args[2])
    return original_sendmsg(self, buffers, *args)
socket.socket.sendmsg = sendmsg

if os.environ.get('FAULT') in ('publish-fail', 'publish-unknown'):
    from aicomm import spool
    real_link = os.link
    def link(src, dst, *args, **kwargs):
        with open(os.environ['PUBLISH_LOG'], 'a') as f: f.write('link\n')
        if os.environ['FAULT'] == 'publish-unknown':
            real_link(src, dst, *args, **kwargs)
        raise OSError('injected link failure')
    os.link = link
    if os.environ['FAULT'] == 'publish-unknown':
        spool._judge_existing = lambda target, body: (spool.PUBLISH_UNKNOWN, ('injected unverifiable result',))
if os.environ.get('FAULT') == 'get-timeout':
    import aicomm.cli
    real_request = aicomm.cli._request
    def timeout_get(method, url, *args):
        if method == 'GET' and not os.path.exists(os.environ['TIMEOUT_LOG']):
            with open(os.environ['TIMEOUT_LOG'], 'a') as f: f.write('GET\n')
            raise TimeoutError('injected timeout')
        return real_request(method, url, *args)
    aicomm.cli._request = timeout_get
'''

WRAPPER = r'''#!PYTHON
import os, sys
from pathlib import Path
from angareion import cli
from angareion.config import Config
from angareion.backend import Entity
from angareion.transport import HttpResponse
class Store:
    def ensure_fresh(self): pass
    def entity_for(self, channel):
        return Entity(channel=channel, backend='github-main', repo='owner/repo', issue=10)
class Transport:
    def request(self, method, url, headers=None, body=None, timeout=None):
        with open(os.environ['HTTP_LOG'], 'a') as f: f.write(method + '\n')
        if method == 'GET': return HttpResponse(200, {}, b'{"number":10,"title":"team-demo","comments":0,"state":"open"}')
        if method == 'POST':
            with open(os.environ['REMOTE_BODY'], 'ab') as f: f.write(body + b'\n')
            return HttpResponse(201, {}, b'{}')
        raise AssertionError(method)
base = Path(os.environ['FAKE_BASE'])
config = Config(identity='demo-pm-t2', config_dir=base, registry_repo='owner/repo', registry_issue=1,
                token_file=base / 'unused', state_dir=base / 'state', config_file=base / 'unused-config')
cli.load_config = lambda: config
cli.load_token = lambda config: 'fake-token'
with open(os.environ['BACKEND_LOG'], 'a') as f: f.write('start\n')
# The fake backend accepts the invalid sender to observe routing; real Angareion can reject it.
if os.environ.get('FAULT') == 'bad-identity': os.environ['ANGAREION_IDENTITY'] = 'demo-pm-t2'
sys.exit(cli.main(sys.argv[1:], store=Store(), transport=Transport()))
'''


def lines(path):
    return path.read_text().splitlines() if path.exists() else []


@pytest.mark.parametrize('case', [
    'no-wake', 'self', 'no-ready', 'bad-identity', 'different-spool',
    'get-status', 'get-malformed', 'get-timeout', 'publish-fail', 'publish-unknown', 'poke-fail',
])
def test_send_routing_subprocess_matrix(world, tmp_path, case):
    target = 'demo-pm-t1'
    world.sidecar.agents[target] = {'id': target, 'state': 'idle'}
    if case != 'no-ready':
        spool.ensure_reader(str(world.spool_root), target)
    if case == 'get-status':
        world.sidecar.raw[target] = (503, b'{}')
    elif case == 'get-malformed':
        world.sidecar.raw[target] = (200, b'invalid json')
    elif case == 'poke-fail':
        world.sidecar.poke_status = 503

    (tmp_path / 'sitecustomize.py').write_text(GUARD)
    wrapper = tmp_path / 'angareion'
    wrapper.write_text(WRAPPER.replace('PYTHON', sys.executable, 1))
    wrapper.chmod(0o755)
    env = os.environ.copy()
    env.update(ANGAREION_IDENTITY=target if case == 'self' else 'demo-pm-t2',
               ANGAREION_USAGE='off', AICOMM_SPOOL_DIR=str(world.spool_root),
               AICOMM_SIDECAR=world.sidecar.url, PATH=str(tmp_path) + os.pathsep + env['PATH'],
               PYTHONPATH=str(tmp_path), FAULT=case, FAKE_BASE=str(tmp_path),
               EXTERNAL_LOG=str(tmp_path / 'external'), BACKEND_LOG=str(tmp_path / 'backend'),
               HTTP_LOG=str(tmp_path / 'http'), REMOTE_BODY=str(tmp_path / 'remote'),
               PUBLISH_LOG=str(tmp_path / 'publish'), TIMEOUT_LOG=str(tmp_path / 'timeout'))
    if case == 'different-spool':
        env['AICOMM_SPOOL_DIR'] = str(tmp_path / 'other-spool')
    if case == 'bad-identity':
        env['ANGAREION_IDENTITY'] = 'invalid identity'
    argv = [sys.executable, '-m', 'aicomm', 'send', '--channel', 'team-demo',
            '--to', target, '--body', 'hello']
    if case == 'no-wake':
        argv.append('--no-wake')
    result = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert lines(tmp_path / 'external') == []
    local_cases = {'no-wake', 'self', 'publish-unknown', 'poke-fail'}
    local_files = list((Path(world.spool_root) / target / 'messages').glob('*.json'))
    assert len(local_files) == (1 if case in local_cases else 0)
    if case in local_cases:
        assert json.loads(local_files[0].read_text())['message']['content'] == 'hello'
        assert lines(tmp_path / 'backend') == []
        assert lines(tmp_path / 'http') == []
        assert not (tmp_path / 'remote').exists()
    else:
        assert lines(tmp_path / 'backend') == ['start']
        assert lines(tmp_path / 'http') == ['GET', 'POST']
        assert len(lines(tmp_path / 'remote')) == 1
    methods = [request['method'] for request in world.sidecar.requests]
    if case in {'no-wake', 'self', 'publish-unknown'}:
        assert methods == ['GET']
    elif case == 'poke-fail':
        assert methods == ['GET', 'POST']
    if case in {'publish-fail', 'publish-unknown'}:
        assert lines(tmp_path / 'publish') == ['link']
    if case == 'publish-unknown':
        assert '勿重送' in result.stderr
    if case == 'poke-fail':
        assert 'wake:' in result.stderr
    if case == 'get-timeout':
        assert lines(tmp_path / 'timeout') == ['GET']
