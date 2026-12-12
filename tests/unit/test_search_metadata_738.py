import _guard  # noqa: F401

import json

from agora import cli, store
from test_search_json import _header, remote  # noqa: F401


def _search_headers(capsys, headers, *flags):
    paths = store.Paths.from_env()
    for header in headers:
        folder = store.stage(paths, header, 'body\n', b'{}')
        store.remember(paths, folder)
    assert cli.main(['search', 'session', '--json', '--no-sync', *flags]) == 0
    return {row['id']: row for row in json.loads(capsys.readouterr().out)}


def test_pr0_parents_from_header_and_missing_defaults_to_empty(remote, capsys):
    with_parents = _header(session_id='with-parents')
    parents = [{'id': 'agora:01ARZ3NDEKTSV4RRFFQ69G5FAV', 'raw_md5': 'abc'},
               {'id': 'agora:01ARZ3NDEKTSV4RRFFQ69G5FAW', 'raw_md5': None}]
    with_parents['agora']['parents'] = parents
    missing = _header(session_id='missing-parents')
    del missing['agora']['parents']
    rows = _search_headers(capsys, [with_parents, missing], '--fingerprint')
    assert rows[with_parents['id']]['parents'] == parents
    assert rows[missing['id']]['parents'] == []


def test_pr0_created_at_from_header_and_missing_defaults_to_null(remote, capsys):
    present = _header(session_id='created-present', created_at='2026-01-02T03:04:05Z')
    missing = _header(session_id='created-missing')
    del missing['agora']['created_at']
    rows = _search_headers(capsys, [present, missing])
    assert rows[present['id']]['created_at'] == '2026-01-02T03:04:05Z'
    assert rows[missing['id']]['created_at'] is None
