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


def test_pr0_new_keys_come_last_in_fixed_order(remote, capsys):
    row = next(iter(_search_headers(capsys, [_header(session_id='order')], '--fingerprint').values()))
    assert list(row)[-3:] == ['content_fingerprint', 'parents', 'created_at']
    plain = next(iter(_search_headers(capsys, [_header(session_id='order2')]).values()))
    assert list(plain)[-2:] == ['parents', 'created_at']
    assert list(plain)[-3] == 'checked_at'


def test_pr0_fork_session_parents_pass_through_verbatim(remote, capsys):
    hdr = _header(session_id='forked', relation='fork')
    parents = [{'id': 'agora:01ARZ3NDEKTSV4RRFFQ69G5FAV', 'raw_md5': 'd41d8cd9'}]
    hdr['agora']['parents'] = parents
    merged = _header(session_id='merged', relation='merge')
    merged['agora']['parents'] = parents + [{'id': 'agora:01ARZ3NDEKTSV4RRFFQ69G5FAW', 'raw_md5': 'e'}]
    rows = _search_headers(capsys, [hdr, merged])
    assert rows[hdr['id']]['parents'] == parents
    assert rows[merged['id']]['parents'] == merged['agora']['parents']
    assert rows[hdr['id']]['relation'] == 'fork'


def test_pr0_created_at_is_normalised_to_utc_z(remote, capsys):
    import datetime as dt
    cases = {
        'dt-naive': (dt.datetime(2026, 1, 2, 3, 4, 5), '2026-01-02T03:04:05Z'),
        'dt-utc': (dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.timezone.utc), '2026-01-02T03:04:05Z'),
        'dt-offset': (dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.timezone(dt.timedelta(hours=9))),
                      '2026-01-01T18:04:05Z'),
        'quoted': ('2026-01-02T03:04:05Z', '2026-01-02T03:04:05Z'),
        'quoted-offset': ('2026-01-01T09:00:00+09:00', '2026-01-01T00:00:00Z'),
        'quoted-naive': ('2026-01-02T03:04:05', '2026-01-02T03:04:05Z'),
        'quoted-garbage': ('not-a-Tdate', 'not-a-Tdate'),
    }
    headers = {k: _header(session_id=k, created_at=v[0]) for k, v in cases.items()}
    rows = _search_headers(capsys, list(headers.values()))
    for k, (_, want) in cases.items():
        assert rows[headers[k]['id']]['created_at'] == want, k
