import _guard

import sys
from types import SimpleNamespace

import pytest

from memrecall import cli, store
from memrecall.agora_cli import AgoraCli
from _memrecall_world import ULID_A, ULID_B, ULID_C, world  # noqa: F401


def test_c22_limit_resume_and_list_order(world, monkeypatch, capsys):
    monkeypatch.setenv('MEMRECALL_MAX_SHOW_PER_RUN', '1')
    monkeypatch.setenv('MEMRECALL_STATE_DIR', str(world.state))
    monkeypatch.setenv('MEMRECALL_AGORA_CMD', f'{sys.executable} {world.cli.cmd[1]}')
    monkeypatch.setattr(cli, 'time', SimpleNamespace(time=lambda: world.now, monotonic=lambda: 0))
    for u in (ULID_C, ULID_A, ULID_B):
        world.put(u, u)
    r = world.run()
    assert r.deferred == 2 and world.shows() == 1
    assert world.node(ULID_C)['state'] == 'active'
    assert world.node(ULID_A)['note'] == 'deferred'
    assert cli.main(['status']) == 0
    assert capsys.readouterr().out.startswith('索引不完整\n')
    world.run()
    world.run()
    assert world.shows() == 3 and world.store.counts()['unindexed'] == 0
    assert cli.main(['status']) == 0
    assert capsys.readouterr().out.startswith('索引完整\n')


def test_c22_existing_update_precedes_new_and_retains_deferred_content(world, monkeypatch):
    world.put(ULID_B, 'old content')
    world.put(ULID_C, 'old other')
    world.run()
    old = world.node(ULID_C)['body_sha256'], world.store.chunk_texts(ULID_C)
    world.put(ULID_A, 'new entry')
    world.put(ULID_B, 'changed first')
    world.put(ULID_C, 'changed second')
    monkeypatch.setenv('MEMRECALL_MAX_SHOW_PER_RUN', '1')
    world.run()
    assert world.node(ULID_B)['state'] == 'active'
    assert world.node(ULID_C)['note'] == 'deferred'
    assert (world.node(ULID_C)['body_sha256'], world.store.chunk_texts(ULID_C)) == old
    world.run()
    assert world.node(ULID_C)['state'] == 'active'
    assert world.store.chunk_texts(ULID_C) == ['changed second']


@pytest.mark.parametrize('value', ['0', '-1', 'x', '1.5'])
def test_c22_invalid_limit_is_usage_error(world, monkeypatch, capsys, value):
    monkeypatch.setenv('MEMRECALL_STATE_DIR', str(world.state))
    monkeypatch.setenv('MEMRECALL_MAX_SHOW_PER_RUN', value)
    assert cli.main(['index', '--all']) == 2
    assert 'MEMRECALL_MAX_SHOW_PER_RUN' in capsys.readouterr().err


@pytest.mark.parametrize('version', ['missing', '999'])
def test_c23_version_mismatch_status_and_rebuild(world, monkeypatch, capsys, version):
    monkeypatch.setenv('MEMRECALL_STATE_DIR', str(world.state))
    monkeypatch.setenv('MEMRECALL_AGORA_CMD', f'{sys.executable} {world.cli.cmd[1]}')
    world.put(ULID_A, 'rebuilt')
    world.store.db.execute("DELETE FROM meta WHERE key='schema_version'")
    if version != 'missing':
        world.store.set_meta('schema_version', version)
    world.store.close()
    assert cli.main(['status']) == 3
    assert 'memrecall index' in capsys.readouterr().err
    assert cli.main(['index', '--all']) == 0
    world.store = store.Store(world.state)
    assert world.store.get_meta('schema_version') == str(store.SCHEMA_VERSION)
    assert world.store.chunk_texts(ULID_A) == ['rebuilt']


def test_c23_new_database_has_version(world):
    assert world.store.get_meta('schema_version') == str(store.SCHEMA_VERSION)


def test_c24_yaml_datetime_is_normalized_recursively(monkeypatch):
    text = "---\nagora:\n  created_at: 2026-01-01T02:00:01+02:00\n  nested: [2026-01-01T00:00:01Z, '2026-01-01T00:00:01Z']\n---\nbody"
    monkeypatch.setattr(AgoraCli, '_run', lambda self, args, **kwargs: text)
    header, _ = AgoraCli().show_session('agora:x')
    assert header['agora']['created_at'] == '2026-01-01T00:00:01Z'
    assert header['agora']['nested'] == ['2026-01-01T00:00:01Z'] * 2


def test_c22_default_limit_and_failed_shows_consume_budget(world, monkeypatch):
    monkeypatch.delenv('MEMRECALL_MAX_SHOW_PER_RUN', raising=False)
    for i in range(21):
        world.put(f'01JA{i:022d}', show_exit=1)
    result = world.run()
    assert world.shows() == 20 and result.deferred == 1     # the 21st row has not failed yet
    assert len(result.unindexed) == 21


def _shows_per_round(world, rounds):
    seen, per = 0, []
    for _ in range(rounds):
        world.run()
        per.append(world.shows() - seen)
        seen = world.shows()
    return per


def test_c22_failed_rows_neither_starve_healthy_nor_go_untried(world, monkeypatch):
    monkeypatch.delenv('MEMRECALL_MAX_SHOW_PER_RUN', raising=False)
    bad = [f'01JB{i:022d}' for i in range(25)]
    good = [f'01JC{i:022d}' for i in range(30)]
    for u in bad:
        world.put(u, show_exit=1)
    for u in good:
        world.put(u, u)
    per = _shows_per_round(world, 8)
    assert max(per) <= 20
    assert all(world.node(u)['state'] == 'active' for u in good)
    assert all(world.shows(u) >= 1 for u in bad)           # rotation reached every failed row
    assert sum(world.shows(u) for u in bad) > len(bad)      # and goes on retrying them
    assert all(world.node(u)['note'] == 'show_failed' for u in bad)


def test_c22_one_slot_alternates_between_failed_and_healthy(world, monkeypatch):
    monkeypatch.setenv('MEMRECALL_MAX_SHOW_PER_RUN', '1')
    world.put(ULID_A, show_exit=1)
    world.put(ULID_B, 'b')
    world.put(ULID_C, 'c')
    assert _shows_per_round(world, 5) == [1] * 5
    assert world.node(ULID_B)['state'] == world.node(ULID_C)['state'] == 'active'
    assert world.shows(ULID_A) == 3        # rounds 1 (first sight), 2 and 4 (even: its turn)


def test_c24_quoted_non_utc_string_is_normalized(monkeypatch):
    text = ("---\nagora:\n  created_at: '2026-01-01T09:00:00+09:00'\n  updated_at: 2026-01-01T09:00:00+09:00\n"
            "  other: '2026-01-01T00:00:00'\ntitle: '2026-01-01T09:00:00+09:00'\n---\nbody")
    monkeypatch.setattr(AgoraCli, '_run', lambda self, args, **kwargs: text)
    header, _ = AgoraCli().show_session('agora:x')
    assert header['agora']['created_at'] == header['agora']['updated_at'] == '2026-01-01T00:00:00Z'
    assert header['agora']['other'] == '2026-01-01T00:00:00Z'
    assert header['title'] == '2026-01-01T09:00:00+09:00'      # only the agora mapping is touched


def test_c22_deferred_node_with_unchanged_body_is_not_rescanned(world, monkeypatch):
    class Scan:
        def __init__(self):
            self.texts = []

        def scan(self, text):
            self.texts.append(text)
            return {}

    world.put(ULID_A, 'body a')
    world.put(ULID_B, 'body b')
    world.run(credscan=Scan())
    world.put(ULID_B, 'body b', title='T2', fp='sha256:moved')
    world.put(ULID_A, 'body a', title='T1', fp='sha256:moved')      # listed last: deferred first
    monkeypatch.setenv('MEMRECALL_MAX_SHOW_PER_RUN', '1')
    world.run(credscan=Scan())
    assert world.node(ULID_A)['note'] == 'deferred'
    chunks = world.store.chunk_texts(ULID_A)
    scan = Scan()
    world.run(credscan=scan)
    assert world.node(ULID_A)['state'] == 'active' and world.node(ULID_A)['title'] == 'T1'
    assert world.store.chunk_texts(ULID_A) == chunks
    assert scan.texts == ['T1'] and not any('body a' in t for t in scan.texts)


def test_unbalanced_quotes_in_agora_cmd_is_unavailable(world, monkeypatch, capsys):
    monkeypatch.setenv('MEMRECALL_STATE_DIR', str(world.state))
    monkeypatch.setenv('MEMRECALL_AGORA_CMD', '"unbalanced')
    assert cli.main(['index', '--all']) == 3
    assert 'unavailable' in capsys.readouterr().err


@pytest.mark.parametrize('rc', [1, 9, 10])
def test_c22_failed_row_keeps_one_slot_while_healthy_backlog_lasts(world, monkeypatch, rc):
    world.put(ULID_A, show_exit=rc)
    world.run()
    assert world.shows(ULID_A) == 1
    for i in range(10):
        world.put(f'01JC{i:022d}', f'c{i}')
    monkeypatch.setenv('MEMRECALL_MAX_SHOW_PER_RUN', '2')
    world.run()
    assert world.shows(ULID_A) == 2 and world.shows() == 3      # one slot for A, one for a new row
