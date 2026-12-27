import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import hashlib
import json
import subprocess
import sys

import pytest

from agora import credscan
from memrecall.indexer import CredScan
from _memrecall_world import ULID_A, ULID_B, world  # noqa: F401


def surrounded(value, right='+'):
    return 'A' * 200 + value + right + 'B' * 200


@pytest.mark.parametrize(('value', 'name'), [
    ('ya' + '29.' + 'C' * 30, 'google-access-token'),
    ('GOCSPX' + '-' + 'C' * 30, 'google-client-secret'),
    ('gh' + 'p_' + 'C' * 30, 'github-token'),
    ('github' + '_pat_' + 'C' * 30, 'github-pat'),
    ('sk' + '-ant-' + 'C' * 30, 'anthropic-key'),
    ('sk' + '-' + 'C' * 30, 'sk-key'),
    ('xo' + 'xb-' + 'C' * 30, 'slack-token'),
    ('-----BEGIN ' + 'RSA PRIVATE' + ' KEY-----', 'private-key'),
    ('1/' + '/0' + 'C' * 20 + '_' + 'C' * 10, 'google-refresh-token'),
    ('AI' + 'za' + 'C' * 17 + '-' + 'C' * 17, 'google-api-key'),
], ids=['access', 'client', 'github', 'pat', 'anthropic', 'sk', 'slack', 'private', 'refresh', 'api'])
@pytest.mark.parametrize('right', ['+', '/'])
def test_c931_1_non_base64_matches_are_reported(value, name, right):
    assert name in [hit[0] for hit in credscan.scan_text(surrounded(value, right))]


@pytest.mark.parametrize('value', [
    'AK' + 'IA' + 'C' * 16,
    'AI' + 'za' + 'C' * 35,
    '1/' + '/0' + 'C' * 30,
], ids=['aws', 'api', 'refresh'])
def test_c931_2_base64_only_matches_remain_exempt(value):
    assert credscan.scan_text(surrounded(value)) == []


def test_c931_3_boundaries_image_and_secret_field():
    value = 'sk' + '-' + 'C' * 30
    assert credscan.scan_text(value)
    assert credscan.scan_text('A' * 200 + value)
    assert credscan.scan_text('A' * 99 + value + '+' + 'B' * 99)
    assert credscan.scan_line(json.dumps({'type': 'image', 'source': {'type': 'base64', 'data': surrounded(value)}})) == []
    pure = surrounded('AK' + 'IA' + 'C' * 16)
    assert credscan.scan_line(json.dumps({'base64': pure})) == []
    hits = credscan.scan_text('password=' + 'A' * 200 + '+' + 'B' * 200)
    assert [h[0] for h in hits] == ['secret-field']


def test_c931_4_cli_output_exit_and_rules_rev(tmp_path):
    value = 'sk' + '-' + 'C' * 30
    path = tmp_path / 'input.txt'
    path.write_text(surrounded(value), encoding='utf-8')
    p = subprocess.run([sys.executable, '-m', 'agora.credscan', str(path)], capture_output=True, text=True)
    assert p.returncode == 1 and p.stderr == ''
    digest = hashlib.sha256(value.encode()).hexdigest()[:8]
    assert p.stdout == f'{path}: 1 hit(s)\n  sk-key: 1\n    line 1 sk-key len={len(value)} kinds=3 sha256={digest}\n'
    p = subprocess.run([sys.executable, '-m', 'agora.credscan', '--rules-rev'], capture_output=True, text=True)
    assert p.returncode == 0 and p.stdout == 'ecda85850f1b\n' and p.stderr == ''


def test_c931_5_overlap_keeps_a_whole_input_hit():
    value = 'sk' + '-ant-' + 'C' * 30
    assert [h[0] for h in credscan.scan_text(surrounded(value))] == ['anthropic-key']
    overlapping = surrounded('ya' + '29.' + 'sk' + '-' + 'C' * 30)
    assert [h[0] for h in credscan.scan_text(overlapping)] == ['google-access-token']


def test_c931_4_index_new_content_blocked_unchanged_active_not_rescanned(world, tmp_path):
    value = surrounded('sk' + '-' + 'C' * 30)
    old_scanner = tmp_path / 'old_scanner.py'
    old_scanner.write_text('import sys\nif "--rules-rev" in sys.argv: print(' + repr(credscan.rules_rev()) + ')\n', encoding='utf-8')
    world.put(ULID_A, value)
    world.run(credscan=CredScan(world.state / 'scratch', cmd=[sys.executable, str(old_scanner)]))
    assert world.node(ULID_A)['state'] == 'active'
    world.put(ULID_B, value)
    result = world.run()
    assert world.node(ULID_A)['state'] == 'active' and world.shows(ULID_A) == 1
    assert world.node(ULID_B)['block_reason'] and result.blocked == [ULID_B]
    assert world.store.chunk_texts(ULID_B) == []


def test_c931_1_sk_context_and_uuid_branches():
    contextual = 'A' * 200 + '+ta' + 'sk' + '-' + 'C' * 30 + '+B' * 200
    uuid = 'sk' + '-lf-' + '12345678' + '-' + '1234' + '-' + '1234' + '-' + '1234' + '-' + '123456789abc'
    assert [h[0] for h in credscan.scan_text(contextual)] == ['sk-key']
    assert [h[0] for h in credscan.scan_text(surrounded(uuid))] == ['sk-key']
