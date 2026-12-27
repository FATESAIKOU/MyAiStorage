import _guard  # noqa: F401

import json
import pytest
from agora import header as h
from agora import cli
from test_cli_fork import (env, during_agent, run, _import, _fork, header_of,
                           document_of, paths, _fork_session)  # noqa: F401


def test_import_role_preserves_content(env, capsys):
    code, sid, err = _import(capsys, '--add-tag', 'role:R')
    assert code == 0, err
    hdr = header_of(sid)
    assert hdr['title'] == 'R' and hdr['description'] == '把 CSV 轉成 Markdown 表格'
    assert '好的，三個步驟' in document_of(sid)
    assert hdr['agora']['raw']['md5']


@pytest.mark.parametrize('agent', ['opencode', 'claude'])
def test_continue_role_same_and_cross_agent(env, capsys, agent):
    _, sid, _ = _import(capsys, '--header', 'title=X')
    env.name = agent
    code, out, err = run(capsys, 'continue', 'session', sid, '--agent', agent, '--dir', '/tmp', '--add-tag', 'role:R')
    assert code == 0, err
    assert out == sid and header_of(sid)['title'] == 'R'


def test_fork_role_initial_save_and_pending(env, capsys, during_agent):
    _, a, _ = _import(capsys, '--header', 'title=X')
    before = document_of(a)
    env.speak = False
    seen = {}
    def peek():
        seen['fork'] = _fork_session()
        seen['pending'] = json.loads(next(paths().pending.glob('*.json')).read_text())
    during_agent(peek)
    code, b, err = _fork(capsys, a, '--add-tag', 'role:R')
    assert code == 0, err
    assert seen['fork']['title'] == seen['pending']['title'] == header_of(b)['title'] == 'R'
    assert document_of(a) == before


@pytest.mark.parametrize('remove_operator', [False, True])
def test_fork_then_edit_role(env, capsys, remove_operator):
    _, a, _ = _import(capsys, '--header', 'title=X', '--header', 'tags=[role:operator, role:R]')
    env.speak = False
    _, b, _ = _fork(capsys, a, '--header', 'tags=[role:operator]')
    assert header_of(b)['title'] == 'X-fork'
    extra = ['--header', 'tags=[]'] if remove_operator else []
    code, _, err = run(capsys, 'edit', 'session', b, *extra, '--add-tag', 'role:R')
    assert code == 0, err
    assert header_of(b)['title'] == 'R'


@pytest.mark.parametrize('action', ['import', 'continue', 'fork', 'edit'])
def test_explicit_title_wins_on_all_paths(env, capsys, action):
    if action == 'import':
        code, sid, err = _import(capsys, '--header', 'title=X', '--add-tag', 'role:R')
    else:
        _, sid, _ = _import(capsys)
        if action == 'fork':
            code, sid, err = _fork(capsys, sid, '--header', 'title=X', '--add-tag', 'role:R')
        elif action == 'continue':
            code, sid, err = run(capsys, 'continue', 'session', sid, '--agent', 'opencode', '--dir', '/tmp', '--header', 'title=X', '--add-tag', 'role:R')
        else:
            code, sid, err = run(capsys, 'edit', 'session', sid, '--header', 'title=X', '--add-tag', 'role:R')
    assert code == 0, err
    assert header_of(sid)['title'] == 'X'


def test_role_order_and_duplicate(env, capsys):
    _, sid, _ = _import(capsys, '--header', 'title=X', '--header', 'tags=[role:A, role:operator]')
    code, _, err = run(capsys, 'edit', 'session', sid, '--add-tag', 'role:B', '--add-tag', 'role:C', '--add-tag', 'role:B', '--add-tag', 'role:A')
    assert code == 0, err
    assert header_of(sid)['title'] == 'C'
    assert header_of(sid)['tags'] == ['role:A', 'role:operator', 'role:B', 'role:C']
    run(capsys, 'edit', 'session', sid, '--header', 'title=X')
    run(capsys, 'edit', 'session', sid, '--add-tag', 'role:A')
    assert header_of(sid)['title'] == 'X'


@pytest.mark.parametrize('updates,tags,expected', [
    ({'tags': ['x']}, ['role:B'], 'B'),
    ({'tags': ['role:B']}, ['role:B'], 'X'),
    ({'tags': []}, ['role:A'], 'A'),
    ({'tags': ['role:B']}, [], 'X'),
    ({'tags': []}, [], 'X'),
    ({'tags': None}, [], 'X'),
    ({'tags': ['role:operator', 'role:A']}, [], 'X'),
    ({'description': 'new'}, [], 'X'),
    ({}, ['ordinary'], 'X'),
    ({}, ['ai:R', 'Role:R', 'role:', 'role:   '], 'X'),
    ({}, ['role:007'], '007'),
    ({'title': ''}, ['role:B'], ''),
    ({'title': None}, ['role:B'], None),
])
def test_overlay_and_role_rules(env, capsys, updates, tags, expected):
    _, sid, _ = _import(capsys, '--header', 'title=X', '--header', 'tags=[role:A, role:operator]')
    hdr = header_of(sid)
    result = h.apply_user_overlay(hdr, updates, add_tags=tags)
    assert result['title'] == expected


def test_non_string_historical_tag(env, capsys):
    _, sid, _ = _import(capsys)
    hdr = header_of(sid)
    hdr['tags'] = [42, {'old': 'tag'}]
    assert h.apply_user_overlay(hdr, {}, add_tags=['role: R '])['title'] == ' R '


def test_existing_role_fork_fallback_and_plain_continue(env, capsys):
    _, a, _ = _import(capsys, '--header', 'title=X', '--header', 'tags=[role:A, role:operator]')
    code, out, err = run(capsys, 'continue', 'session', a, '--agent', 'opencode', '--dir', '/tmp')
    assert code == 0, err
    assert out == a and header_of(a)['title'] == 'X'
    code, b, err = _fork(capsys, a, '--add-tag', 'role:A')
    assert code == 0, err
    assert header_of(b)['title'] == 'X-fork'


def test_role_edit_only_header(env, capsys):
    _, sid, _ = _import(capsys)
    before = header_of(sid)['agora']['raw']
    code, _, err = run(capsys, 'edit', 'session', sid, '--add-tag', 'role:R')
    assert code == 0, err
    assert header_of(sid)['title'] == 'R' and header_of(sid)['agora']['raw'] == before


def test_header_file_precedence_and_header_only(env, capsys, tmp_path):
    _, sid, _ = _import(capsys, '--header', 'title=X', '--header', 'tags=[role:A]')
    f = tmp_path / 'header.yaml'
    f.write_text('title: file\ntags: [role:B]\n')
    code, _, err = run(capsys, 'edit', 'session', sid, '--header-file', str(f), '--header', 'title=cli', '--add-tag', 'role:C')
    assert code == 0, err
    assert header_of(sid)['title'] == 'cli'
    f.write_text('tags: [role:D]\n')
    code, _, err = run(capsys, 'edit', 'session', sid, '--header-file', str(f))
    assert code == 0, err
    assert header_of(sid)['title'] == 'cli'


def test_editor_role_does_not_derive_title(env, capsys, tmp_path, monkeypatch):
    _, sid, _ = _import(capsys, '--header', 'title=X', '--header', 'tags=[old]')
    script = tmp_path / 'editor'
    script.write_text('#!/bin/sh\nsed "s/- old/- role:R/" "$1" > "$1.tmp" && mv "$1.tmp" "$1"\n')
    script.chmod  (0o755)
    monkeypatch.setenv('EDITOR', str(script))
    code, _, err = run(capsys, 'edit', 'session', sid)
    assert code == 0, err
    assert header_of(sid)['title'] == 'X' and header_of(sid)['tags'] == ['role:R']


def test_continue_repeated_role_and_overlay(env, capsys):
    _, sid, _ = _import(capsys, '--header', 'title=X')
    args = ['continue', 'session', sid, '--agent', 'opencode', '--dir', '/tmp', '--add-tag', 'role:R']
    for _ in range(2):
        code, out, err = run(capsys, *args)
        assert code == 0, err
        assert out == sid and header_of(sid)['title'] == 'R' and header_of(sid)['tags'].count('role:R') == 1
    for _ in range(2):
        code, _, err = run(capsys, *args, '--header', 'tags=[x]')
        assert code == 0, err
        assert header_of(sid)['title'] == 'R' and header_of(sid)['tags'] == ['x', 'role:R']


def test_merge_header_role_preserves_merge_title(env, capsys):
    _, a, _ = _import(capsys, '--header', 'title=A')
    env.sessions['ses_b'] = ['Second', 'OK']
    _, b, _ = run(capsys, 'import', 'session', '--external-session-id', 'ses_b', '--agent', 'opencode', '--header', 'title=B')
    code, merged, err = run(capsys, 'merge', 'session', a, b, '--agent', 'opencode', '--header', 'tags=[role:R]')
    assert code == 0, err
    assert header_of(merged)['title'] == 'merge: A + B'


def test_interrupted_continue_recovers_role_title(env, capsys):
    _, sid, _ = _import(capsys, '--header', 'title=X')
    env.sessions['ses_x'] = ['question', 'answer']
    loaded = h.agora_of(header_of(sid))['raw']['md5']      # #1011: the version this continue loaded
    record = {'agora_id': sid, 'agent': 'opencode', 'agent_session_id': 'ses_x',
              'dir': '/tmp', 'before_count': 1, 'parent': {'id': sid, 'raw_md5': loaded},
              'title': 'X', 'header_updates': {}, 'add_tags': ['role:R']}
    _, lock = cli._write_pending(paths(), record)
    lock.close()
    run(capsys, 'search', 'session')
    assert header_of(sid)['title'] == 'R'
    assert header_of(sid)['tags'].count('role:R') == 1
