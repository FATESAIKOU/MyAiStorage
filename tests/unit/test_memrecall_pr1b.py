import _guard

import sys

import pytest

from memrecall import cli, store
from memrecall.agora_cli import AgoraCli
from _memrecall_world import ULID_A, ULID_B, ULID_C, world  # noqa: F401


def test_c22_limit_resume_and_list_order(world, monkeypatch, capsys):
    monkeypatch.setenv('MEMRECALL_MAX_SHOW_PER_RUN', '1')
    monkeypatch.setenv('MEMRECALL_STATE_DIR', str(world.state))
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
    assert cli.main(['index']) == 2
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
    assert cli.main(['index']) == 0
    world.store = store.Store(world.state)
    assert world.store.get_meta('schema_version') == str(store.SCHEMA_VERSION)
    assert world.store.chunk_texts(ULID_A) == ['rebuilt']


def test_c23_new_database_has_version(world):
    assert world.store.get_meta('schema_version') == str(store.SCHEMA_VERSION)


def test_c24_yaml_datetime_is_normalized_recursively(monkeypatch):
    text = "---\nagora:\n  created_at: 2026-01-01T02:00:01+02:00\n  nested: [2026-01-01T00:00:01Z, '2026-01-01T00:00:01Z']\n---\nbody"
    monkeypatch.setattr(AgoraCli, '_run', lambda self, args: text)
    header, _ = AgoraCli().show_session('agora:x')
    assert header['agora']['created_at'] == '2026-01-01T00:00:01Z'
    assert header['agora']['nested'] == ['2026-01-01T00:00:01Z'] * 2


def test_c22_default_limit_and_failed_shows_consume_budget(world, monkeypatch):
    monkeypatch.delenv('MEMRECALL_MAX_SHOW_PER_RUN', raising=False)
    for i in range(21):
        world.put(f'01JA{i:022d}', show_exit=1)
    result = world.run()
    assert world.shows() == 20 and result.deferred == 1
    assert len(result.unindexed) == 21
