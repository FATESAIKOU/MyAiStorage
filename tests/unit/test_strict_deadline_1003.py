import _guard  # noqa: F401

import json

import pytest
from agora import cli, store
from _deadline_744_world import world, run, env, budget, slow, calls  # noqa: F401

ADVICE = 'AGORA_REMOTE_DEADLINE_SECONDS=1800 agora search session --strict --limit 1'

@pytest.mark.parametrize('bulk', [False, True])
def test_c1_batch_partial_and_c3_resume(world, env, run, monkeypatch, capsys, bulk):
    ids = world(14)
    capsys.readouterr()
    if bulk:
        monkeypatch.setattr(store, 'BULK_FILES_FROM_MAX', 0)
    name = 'BULK' if bulk else 'FILES_FROM'
    monkeypatch.setenv(f'FAKE_RCLONE_{name}_PARTIAL', '2')
    monkeypatch.setenv(f'FAKE_RCLONE_{name}_PARTIAL_HANG', '1')
    budget(monkeypatch, 2)
    code, out, err = run('search', 'session', '--strict')
    assert code == 11 and out == '' and err.startswith('agora-deadline search-strict ')
    landed = [u for u in ids if (store.Paths.from_env().mirror / u / 'session.md').exists()]
    assert len(landed) == 2
    lines = err.splitlines()
    hint = next(i for i, line in enumerate(lines) if 'search session --no-sync' in line)
    assert lines[hint + 1:] == [f'[agora] 本輪要更新的 session.md 還有 {len(ids)-len(landed)} 個沒抓到。加大期限跑一次：{ADVICE}（沒做完就再跑一次）']
    paths = store.Paths.from_env()
    assert all(store.Index(paths).header(u) is not None for u in landed)
    stage_stats = {u: ((paths.staging / u / 'session.md').stat().st_ino,
                       (paths.staging / u / 'session.md').stat().st_ctime_ns) for u in landed}
    mark = len(calls(env))
    copy_log = env.parent / 'copies.log'
    copy_mark = len(copy_log.read_text().splitlines())
    monkeypatch.delenv(f'FAKE_RCLONE_{name}_PARTIAL_HANG')
    monkeypatch.delenv(f'FAKE_RCLONE_{name}_PARTIAL')
    budget(monkeypatch, 30)
    assert run('search', 'session', '--strict')[0] == 0
    second = [c for c in calls(env)[mark:] if 'copy' in c]
    assert len(second) == 1 and '--checksum' in second[0]
    assert second[0][second[0].index('copy') + 2] == str(paths.staging)
    rows = [json.loads(row) for row in copy_log.read_text().splitlines()[copy_mark:]]
    sent = {item['name'] for row in rows for item in row['files']}
    assert not sent.intersection(f'{u}/session.md' for u in landed)
    assert all(((paths.staging / u / 'session.md').stat().st_ino,
                (paths.staging / u / 'session.md').stat().st_ctime_ns) == stage_stats[u] for u in landed)


def test_c2_small_batch_discarded(world, run, monkeypatch, capsys):
    world(3); capsys.readouterr()
    monkeypatch.setenv('FAKE_RCLONE_PARTIAL_HANG', '--files-from')
    budget(monkeypatch, 2)
    code, out, err = run('search', 'session', '--strict')
    assert code == 11 and out == '' and '還有 3 個沒抓到' in err

@pytest.mark.parametrize('count,match', [(2, 'lsjson'), (1, 'copyto')])
def test_c4_unknown_listing_and_single(world, run, monkeypatch, capsys, count, match):
    world(count); capsys.readouterr()
    slow(monkeypatch, match); budget(monkeypatch, 2)
    code, out, err = run('search', 'session', '--strict')
    assert code == 11 and out == '' and '沒抓到' not in err and ADVICE in err

@pytest.mark.parametrize('budget_value', [60, 1800, 2000])
def test_c5_budget_hint(run, monkeypatch, budget_value):
    def fail(*args, **kwargs):
        raise store.DeadlineExceeded('test', budget=budget_value)
    monkeypatch.setattr(cli, 'ACTIONS', {**cli.ACTIONS, 'search': fail})
    code, out, err = run('search', 'session', '--strict')
    assert code == 11 and out == ''
    if budget_value < 1800:
        assert ADVICE in err
    else:
        assert f'目前期限是 {budget_value} 秒，再跑一次接著做' in err and ADVICE not in err


def test_c6_success_has_no_advice(world, run, capsys):
    world(1); capsys.readouterr()
    code, _, err = run('search', 'session', '--strict')
    assert code == 0 and ADVICE not in err


def test_c4_lock_does_not_report_count(world, run, monkeypatch, capsys):
    world(3); capsys.readouterr()
    def locked(*args, **kwargs):
        raise store.DeadlineExceeded('lock', op='lock', budget=60)
    monkeypatch.setattr(store.Drive, 'download_many', locked)
    code, out, err = run('search', 'session', '--strict')
    assert code == 11 and out == '' and '沒抓到' not in err and ADVICE in err


def test_c6_rate_limit_has_no_advice(run, monkeypatch):
    from agora import backoff
    def limited(*args, **kwargs):
        raise store.RateLimited(backoff.Hold(100, 10, 1, 'default'))
    monkeypatch.setattr(cli, 'ACTIONS', {**cli.ACTIONS, 'search': limited})
    code, out, err = run('search', 'session', '--strict')
    assert code == 12 and out == '' and ADVICE not in err


def test_c2_current_mirror_excluded_old_mirror_counted(world, env, run, monkeypatch, capsys):
    ids = world(4); capsys.readouterr()
    paths = store.Paths.from_env()
    store.Index(paths)
    for u in ids[-2:]:
        target = paths.mirror / u / 'session.md'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((env / 'agora' / 'sessions' / u / 'session.md').read_bytes())
    (paths.mirror / ids[-1] / 'session.md').write_text('old version')
    monkeypatch.setenv('FAKE_RCLONE_PARTIAL_HANG', '--files-from')
    budget(monkeypatch, 2)
    code, out, err = run('search', 'session', '--strict')
    assert code == 11 and out == '' and '還有 3 個沒抓到' in err
    assert store.Index(paths).header(ids[-2]) is not None


def test_c2_invalid_header_and_missing_raw_are_not_unfetched(world, env, run, monkeypatch, capsys):
    ids = world(12); capsys.readouterr()
    root = env / 'agora' / 'sessions'
    # #1044 C-6: the first batch is the newest ten, so the two the partial copy lands are the newest
    # two - the broken pair goes there, or the round never fetches them at all.
    (root / ids[-1] / 'session.md').write_text('invalid header')
    for raw in (root / ids[-2]).iterdir():
        if raw.name != 'session.md':
            raw.unlink()
    monkeypatch.setenv('FAKE_RCLONE_FILES_FROM_PARTIAL', '2')
    monkeypatch.setenv('FAKE_RCLONE_FILES_FROM_PARTIAL_HANG', '1')
    budget(monkeypatch, 2)
    code, out, err = run('search', 'session', '--strict')
    assert code == 11 and out == '' and '還有 10 個沒抓到' in err
    assert '讀不到' in err and '還沒寫完' in err
    assert store.Index(store.Paths.from_env()).header(ids[-1]) is None
    assert store.Index(store.Paths.from_env()).header(ids[-2]) is None


def test_c3_resume_crosses_to_small_batch(world, env, run, monkeypatch, capsys):
    ids = world(12); capsys.readouterr()
    monkeypatch.setenv('FAKE_RCLONE_FILES_FROM_PARTIAL', '4')
    monkeypatch.setenv('FAKE_RCLONE_FILES_FROM_PARTIAL_HANG', '1')
    budget(monkeypatch, 2)
    assert run('search', 'session', '--strict')[0] == 11
    paths = store.Paths.from_env()
    landed = {u for u in ids if (paths.mirror / u / 'session.md').exists()}
    assert len(landed) == 4 and all(store.Index(paths).header(u) for u in landed)
    mark = len(calls(env))
    copy_log = env.parent / 'copies.log'
    copy_mark = len(copy_log.read_text().splitlines())
    monkeypatch.delenv('FAKE_RCLONE_FILES_FROM_PARTIAL')
    monkeypatch.delenv('FAKE_RCLONE_FILES_FROM_PARTIAL_HANG')
    budget(monkeypatch, 30)
    assert run('search', 'session', '--strict')[0] == 0
    copy = [c for c in calls(env)[mark:] if 'copy' in c]
    assert len(copy) == 1 and '--files-from' in copy[0] and '--checksum' not in copy[0]
    rows = [json.loads(row) for row in copy_log.read_text().splitlines()[copy_mark:]]
    sent = {f['name'] for row in rows for f in row['files']}
    assert sent == {f'{u}/session.md' for u in set(ids) - landed}


def assert_unknown(code, out, err):
    assert code == 11 and out == ''
    advice = [line for line in err.splitlines() if ADVICE in line]
    assert advice == [f'[agora] 加大期限跑一次：{ADVICE}（沒做完就再跑一次）']
    assert '沒抓到' not in err


def test_c4_recover_exhausts_shared_budget(world, run, monkeypatch, capsys):
    from test_recover_deadline_744 import _pending, ULID_X
    world(1, local=True); capsys.readouterr()
    pending = _pending(store.Paths.from_env(), ULID_X)
    monkeypatch.setattr(cli, '_collect_new', lambda *a: None)
    monkeypatch.setattr(cli, 'load_agent', lambda *a: object())
    slow(monkeypatch, '--fast-list'); budget(monkeypatch, 2)
    assert_unknown(*run('search', 'session', '--strict'))
    assert pending.exists()


@pytest.mark.parametrize('call_timeout', [False, True])
def test_c4_fallback_to_single_then_deadline(world, env, run, monkeypatch, capsys, call_timeout):
    world(8); capsys.readouterr()
    if call_timeout:
        monkeypatch.setenv('AGORA_RCLONE_CALL_TIMEOUT_SECONDS', '0.4')
        slow(monkeypatch, '--files-from,copyto', 8)
        budget(monkeypatch, 2)
    else:
        monkeypatch.setenv('FAKE_RCLONE_FAIL', '--files-from')
        slow(monkeypatch, 'copyto', 8)
        budget(monkeypatch, 2)
    code, out, err = run('search', 'session', '--strict')
    assert_unknown(code, out, err)
    assert '批次下載失敗' in err
    assert any('copyto' in c for c in calls(env))


def test_c4_json_lease_read_timeout(world, run, monkeypatch, capsys):
    (u,) = world(1, local=True); capsys.readouterr()
    monkeypatch.setenv('AGORA_LEASE_SETTLE', '0')
    monkeypatch.setenv('ANGAREION_IDENTITY', 'alice')
    assert run('lease', 'acquire', '--session', u, '--json')[0] == 0
    slow(monkeypatch, 'copyto'); budget(monkeypatch, 2)
    assert_unknown(*run('search', 'session', '--strict', '--json'))


def test_c4_batch_stopped_but_n_zero(world, env, run, monkeypatch, capsys):
    # #1044 C-6: ten names stay inside one batch, so the stop still publishes all of them from
    # staging; with twelve, the second batch is never attempted and its two are "not fetched".
    ids = world(10); capsys.readouterr()
    paths = store.Paths.from_env()
    for u in ids:
        target = paths.staging / u / 'session.md'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((env / 'agora' / 'sessions' / u / 'session.md').read_bytes())
    monkeypatch.setenv('FAKE_RCLONE_FILES_FROM_PARTIAL', '2')
    monkeypatch.setenv('FAKE_RCLONE_FILES_FROM_PARTIAL_HANG', '1')
    budget(monkeypatch, 2)
    assert_unknown(*run('search', 'session', '--strict'))
    assert all(store.Index(paths).header(u) for u in ids)


@pytest.mark.parametrize('failure,expected', [('rate', 12), ('offline', 2), ('other', 2)])
def test_c6_listing_failure_has_no_advice(world, run, monkeypatch, capsys, failure, expected):
    world(2); capsys.readouterr()
    monkeypatch.setenv('FAKE_RCLONE_FAIL', '--fast-list')
    messages = {'rate': 'googleapi: Error 429: Rate Limit Exceeded, rateLimitExceeded',
                'offline': 'dial tcp: lookup x: no such host', 'other': 'backend error'}
    monkeypatch.setenv('FAKE_RCLONE_FAIL_MESSAGE', messages[failure])
    code, out, err = run('search', 'session', '--strict')
    assert code == expected and out == '' and ADVICE not in err and '沒抓到' not in err


def test_c6_partial_batch_rate_limit_has_no_advice(world, run, monkeypatch, capsys):
    ids = world(12); capsys.readouterr()
    monkeypatch.setenv('FAKE_RCLONE_FILES_FROM_PARTIAL', '2')
    monkeypatch.setenv('FAKE_RCLONE_FILES_FROM_PARTIAL_MESSAGE',
                       'googleapi: Error 429: Rate Limit Exceeded, rateLimitExceeded')
    code, out, err = run('search', 'session', '--strict')
    assert code == 12 and out == '' and ADVICE not in err and '沒抓到' not in err
    assert sum((store.Paths.from_env().mirror / u / 'session.md').exists() for u in ids) == 2


@pytest.mark.parametrize('argv', [
    ['show', 'session', '01ARZ3NDEKTSV4RRFFQ69G5FAV'],
    ['search', 'session'],
    ['push', 'session', '01ARZ3NDEKTSV4RRFFQ69G5FAV'],
])
def test_c7_other_commands_do_not_print_new_hint(run, monkeypatch, argv):
    def stopped(*args, **kwargs):
        raise store.DeadlineExceeded('test', budget=60)
    monkeypatch.setattr(cli, 'ACTIONS', {**cli.ACTIONS, argv[0]: stopped})
    code, out, err = run(*argv)
    assert code == 11 and out == '' and err.startswith('agora-deadline ')
    assert ADVICE not in err and '沒抓到' not in err and '再跑一次接著做' not in err
    assert len(err.splitlines()) == 2


def test_c7_show_remote_deadline_unchanged(world, run, monkeypatch, capsys):
    (u,) = world(1); capsys.readouterr()
    slow(monkeypatch, 'copyto'); budget(monkeypatch, 2)
    code, out, err = run('show', 'session', u, '--remote')
    assert code == 11 and out == '' and err.startswith('agora-deadline show-remote ')
    assert ADVICE not in err and '沒抓到' not in err and '再跑一次接著做' not in err


def test_c7_show_real_deadline_has_no_new_hint(world, run, monkeypatch, capsys):
    (u,) = world(1); capsys.readouterr()
    # #1044 D-1044-1: `show` asks Drive about this one session (no `-R --fast-list` to slow down).
    slow(monkeypatch, f'sessions/{u}'); budget(monkeypatch, 2)
    code, out, err = run('show', 'session', u)
    assert code == 11 and out == '' and err.startswith('agora-deadline show ')
    assert ADVICE not in err and '沒抓到' not in err and '再跑一次接著做' not in err


def test_c7_push_real_deadline_has_no_new_hint(env, run, monkeypatch):
    from test_segment_write import _stage, data_of
    _stage(store.Paths.from_env(), data_of(1))
    monkeypatch.setenv('AGORA_UPLOAD', 'inline')
    monkeypatch.setenv('AGORA_PUSH_DEADLINE_SECONDS', '2')
    slow(monkeypatch, 'copy', 8)
    code, _, err = run('push', 'session', '--all')
    assert code == 11 and 'agora-deadline push ' in err
    assert ADVICE not in err and '沒抓到' not in err and '再跑一次接著做' not in err
