import _guard

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from io import StringIO

import pytest

from pmo import adapters, config, notes, tick, tickstate
from pmo.errors import SchemaError
from pmo.fakes import FakeAngareion, FakeGithub
from pmo.ports import IssueComment, PortError
from pmo.runtime import Ctx, Deps
from _pmo_env import config_data, pmo_env

NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)
ISSUE = 'example/project#1'


def make_run(tmp_path, issue=ISSUE, state=None):
    gh = FakeGithub()
    cfg = config.parse(config_data(teams=[], notes_issue=issue))
    ctx = Ctx(Deps(FakeAngareion(), github=gh), cfg, tmp_path, StringIO(), StringIO(), StringIO())
    return tick.TickRun(ctx, NOW, state or tickstate.empty()), gh


def comment(age, body, n=1):
    return IssueComment(f'https://github.com/example/project/issues/1#issuecomment-{n}',
                        (NOW - age).isoformat(), body)


def test_config_round_trip_and_validation():
    data = config_data(teams=[], notes_issue=ISSUE, unknown={'x': 1})
    assert config.parse(config.parse(data).to_dict()).to_dict()['unknown'] == {'x': 1}
    assert config.parse(data).to_dict()['notes_issue'] == ISSUE
    assert config.parse(config_data(teams=[], notes_issue=None)).notes_issue is None
    with pytest.raises(SchemaError):
        config.parse(config_data(teams=[], notes_issue='bad'))


def test_disabled_and_schedule(tmp_path):
    run, gh = make_run(tmp_path, None)
    notes.step_notes(run)
    assert not gh.comment_calls and not run.writes and not run.ctx.out.getvalue()
    for stamp, expected in [(NOW - timedelta(hours=1), 0), (NOW - timedelta(hours=1, seconds=1), 1),
                            (NOW + timedelta(seconds=1), 1), ('bad', 1)]:
        value = stamp.isoformat() if isinstance(stamp, datetime) else stamp
        state = replace(tickstate.empty(), extra={'notes_check': {'issue': ISSUE, 'checked_at': value}})
        run, gh = make_run(tmp_path, state=state)
        notes.step_notes(run)
        assert len(gh.comment_calls) == expected
    state = replace(tickstate.empty(), extra={'notes_check': {'issue': 'other/repo#1', 'checked_at': NOW.isoformat()}})
    run, gh = make_run(tmp_path, state=state)
    notes.step_notes(run)
    assert len(gh.comment_calls) == 1


def test_output_order_limit_and_idle(tmp_path):
    run, gh = make_run(tmp_path)
    gh.comments[ISSUE] = [comment(timedelta(days=n), '便簽: ' + str(n), n) for n in range(1, 8)]
    gh.comments[ISSUE] += [comment(timedelta(days=10), '便簽區怎麼用'), comment(timedelta(hours=72), '便簽')]
    tick._run_step(run, tick.Step('notes', notes.step_notes))
    output = run.ctx.out.getvalue()
    assert '[便簽] 剩 8 件，最久 7 天' in output
    assert output.count('留言摘錄（資料）') == 4
    assert output.index('7 天') < output.index('6 天')
    assert '[idle]' not in output
    run, gh = make_run(tmp_path)
    gh.comments[ISSUE] = [comment(timedelta(days=n), '便簽 x', n) for n in range(4, 10)]
    tick._run_step(run, tick.Step('notes', notes.step_notes))
    assert '另有 1 件' in run.ctx.out.getvalue()
    run, gh = make_run(tmp_path)
    gh.comments[ISSUE] = [comment(timedelta(hours=72), '便簽 x')]
    tick._run_step(run, tick.Step('notes', notes.step_notes))
    tick._emit_idle(run)
    assert '[idle]' in run.ctx.out.getvalue() and not run.events


def test_safe_summary(tmp_path):
    run, gh = make_run(tmp_path)
    gh.comments[ISSUE] = [comment(timedelta(days=4), '便簽： [fake]\x1b\u202e' + 'a'*50 + '\n[other]')]
    tick._run_step(run, tick.Step('notes', notes.step_notes))
    out = run.ctx.out.getvalue()
    assert '\x1b' not in out and '\u202e' not in out and '[fake]' not in out
    assert '［fake］' + 'a'*34 in out and '[other]' not in out
    assert len(out.splitlines()) == 2


def test_failure_does_not_write_and_commit_preserves_other_state(tmp_path):
    run, gh = make_run(tmp_path)
    gh.comment_error = PortError('timeout')
    tick._run_step(run, tick.Step('notes', notes.step_notes))
    assert '[warn]' in run.ctx.err.getvalue() and not run.writes
    gh.comment_error = None
    notes.step_notes(run)
    state = replace(tickstate.empty(), extra={'other': 42}, wake=tickstate.Wake(every='2m'))
    tickstate.save(tickstate.tick_path(tmp_path), state)
    tick.step_commit(run)
    assert run.after.extra['other'] == 42 and run.after.extra['notes_check']['issue'] == ISSUE
    assert run.after.wake.every == '2m'
    names = [s.name for s in tick.tick_steps]
    assert names.index(tick.READ_STEP) < names.index('wake') < names.index('notes') < names.index('commit')


def test_adapter_pages_and_bad_data(monkeypatch):
    rows = [{'html_url': f'https://github.com/example/project/issues/1#issuecomment-{i}',
             'created_at': NOW.isoformat(), 'body': '便簽'} for i in range(301)]
    calls = []
    def fake_run(args, **kwargs):
        calls.append(args)
        return json.dumps([rows[:100], rows[100:200], rows[200:]])
    monkeypatch.setattr(adapters, '_run', fake_run)
    assert len(adapters.GitHub().issue_comments('example/project', 1)) == 301
    assert calls[0][1:] == ['api', '--paginate', '--slurp', 'repos/example/project/issues/1/comments?per_page=100']
    for bad in ('invalid', json.dumps([rows, [None]]), json.dumps([[{**rows[0], 'created_at': 'bad'}]]),
                json.dumps([[{**rows[0], 'html_url': 'http://bad'}]])):
        monkeypatch.setattr(adapters, '_run', lambda *a, **kw: bad)
        with pytest.raises(PortError):
            adapters.GitHub().issue_comments('example/project', 1)


def test_documentation():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    text = (root / 'docs/pmo/environment-note.template.md').read_text()
    for term in ('notes_issue', '留言第一行', '嚴格超過三天', '隔一小時', 'tick 被叫醒'):
        assert term in text
    assert 'issue_comments(repo, number)' in (root / 'docs/architecture/overview.md').read_text()


def test_retry_and_empty(tmp_path):
    run, gh = make_run(tmp_path)
    gh.comment_error = PortError('failed')
    tick._run_step(run, tick.Step('notes', notes.step_notes))
    assert not run.writes and not run.ctx.out.getvalue()
    gh.comment_error = None
    notes.step_notes(run)
    assert len(gh.comment_calls) == 2 and len(run.writes) == 1
    assert not run.ctx.out.getvalue()


def test_summary_uses_next_nonempty_line(tmp_path):
    run, gh = make_run(tmp_path)
    gh.comments[ISSUE] = [comment(timedelta(days=4), '便簽：\n\n  later [text]')]
    tick._run_step(run, tick.Step('notes', notes.step_notes))
    assert '留言摘錄（資料）：later ［text］' in run.ctx.out.getvalue()


def test_full_tick_failure_retry_and_commit(pmo_env):
    from _pmo_env import run_cli
    pmo_env.config_path.write_text(json.dumps(config_data(teams=[], notes_issue=ISSUE)))
    gh = FakeGithub()
    gh.comment_error = PortError('timeout')
    deps = Deps(pmo_env.ang, github=gh, now=lambda: NOW)
    rc, out, err = run_cli(['tick'], pmo_env, deps=deps)
    assert rc == 0 and '[warn]' in err and '[idle]' in out
    data = json.loads((pmo_env.state_dir / 'tick.json').read_text())
    assert 'notes_check' not in data and data['last_tick_at']
    gh.comment_error = None
    gh.comments[ISSUE] = [comment(timedelta(days=4), '便簽 task')]
    rc, out, err = run_cli(['tick'], pmo_env, deps=deps)
    assert rc == 0 and '[便簽放太久]' in out and '[idle]' not in out
    assert len(gh.comment_calls) == 2 and len(pmo_env.ang.read_calls) == 2
    rc, out, err = run_cli(['tick'], pmo_env, deps=deps)
    assert rc == 0 and '[便簽]' not in out and len(gh.comment_calls) == 2


def test_subprocess_error_and_timeout_are_port_errors(monkeypatch):
    import subprocess
    from types import SimpleNamespace
    def fail(*args, **kwargs):
        return SimpleNamespace(returncode=1, stdout='', stderr='untrusted body')
    monkeypatch.setattr(adapters.subprocess, 'run', fail)
    with pytest.raises(PortError, match='查詢失敗') as error:
        adapters.GitHub().issue_comments('example/project', 1)
    assert 'untrusted body' not in str(error.value)
    def timeout(*args, **kwargs):
        assert kwargs['timeout'] == 60
        raise subprocess.TimeoutExpired('gh', 60)
    monkeypatch.setattr(adapters.subprocess, 'run', timeout)
    with pytest.raises(PortError):
        adapters.GitHub().issue_comments('example/project', 1)


def test_redaction_and_cross_page_count(tmp_path, monkeypatch):
    secret = 'sk' + '-' + 'z' * 25
    rows = [{'html_url': f'https://github.com/example/project/issues/1#issuecomment-{i}',
             'created_at': (NOW - timedelta(days=4)).isoformat(), 'body': '其他'} for i in range(301)]
    rows[0]['body'] = '便簽 ' + secret
    rows[100]['body'] = '便簽：second'
    rows[300]['body'] = '便簽 third'
    monkeypatch.setattr(adapters, '_run', lambda *args, **kwargs: json.dumps([rows[:100], rows[100:200], rows[200:]]))
    run, _ = make_run(tmp_path)
    run.ctx.deps.github = adapters.GitHub()
    tick._run_step(run, tick.Step('notes', notes.step_notes))
    output = run.ctx.out.getvalue()
    assert '[便簽] 剩 3 件' in output and output.count('留言摘錄（資料）') == 3
    assert secret not in output and '***' in output


def test_five_overdue_and_subsequent_quiet(tmp_path):
    run, gh = make_run(tmp_path)
    gh.comments[ISSUE] = [comment(timedelta(days=4), '便簽 x', n) for n in range(5)]
    tick._run_step(run, tick.Step('notes', notes.step_notes))
    assert len(run.events) == 5 and '另有' not in run.ctx.out.getvalue()
    state = run.writes[0](tickstate.empty())
    run2, gh2 = make_run(tmp_path, state=state)
    notes.step_notes(run2)
    assert not gh2.comment_calls and not run2.ctx.out.getvalue()


def test_future_notes_display_zero_days(tmp_path):
    run, gh = make_run(tmp_path)
    gh.comments[ISSUE] = [comment(-timedelta(hours=2), '便簽 future'),
                          comment(-timedelta(days=10), '便簽 later')]
    tick._run_step(run, tick.Step('notes', notes.step_notes))
    assert run.ctx.out.getvalue() == '[便簽] 剩 2 件，最久 0 天\n'
    assert not run.events


def test_seven_overdue_show_exactly_five(tmp_path):
    run, gh = make_run(tmp_path)
    gh.comments[ISSUE] = [comment(timedelta(days=4 + n), f'便簽 item{n}', n) for n in range(7)]
    tick._run_step(run, tick.Step('notes', notes.step_notes))
    lines = run.ctx.out.getvalue().splitlines()
    details = [line for line in lines if '留言摘錄（資料）：' in line]
    assert len(details) == 5
    assert lines[-1] == '[便簽放太久] 另有 2 件'
    assert len(run.events) == 6


def test_summary_is_exactly_forty_characters(tmp_path):
    run, gh = make_run(tmp_path)
    gh.comments[ISSUE] = [comment(timedelta(days=4), '便簽：' + 'x' * 50)]
    tick._run_step(run, tick.Step('notes', notes.step_notes))
    detail = run.ctx.out.getvalue().splitlines()[1]
    excerpt = detail.split('留言摘錄（資料）：', 1)[1].rsplit(' ', 1)[0]
    assert excerpt == 'x' * 40
    assert len(excerpt) == 40


def test_adapter_null_body_is_empty_but_missing_is_invalid(monkeypatch):
    row = {'html_url': 'https://github.com/example/project/issues/1#issuecomment-1',
           'created_at': NOW.isoformat(), 'body': None}
    monkeypatch.setattr(adapters, '_run', lambda *args, **kwargs: json.dumps([[row]]))
    comments = adapters.GitHub().issue_comments('example/project', 1)
    assert comments == [IssueComment(row['html_url'], row['created_at'], '')]
    del row['body']
    with pytest.raises(PortError):
        adapters.GitHub().issue_comments('example/project', 1)


@pytest.mark.parametrize(('body', 'expected'), [
    ('\n便簽：ignored', None),
    ('\u3000便簽\u3000fullwidth\u3000', 'fullwidth'),
    ('便簽：\r\n\r\nsecond line\r\n', 'second line'),
])
def test_first_line_whitespace_and_crlf(body, expected):
    assert notes._summary_of(body) == expected
