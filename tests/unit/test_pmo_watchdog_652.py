import _guard

from datetime import datetime, timedelta, timezone
from io import StringIO

import pytest

from pmo import dispatch, due, teammsg, teamstate
from pmo.config import parse as parse_config
from pmo.errors import SchemaError
from pmo.runtime import Ctx, Deps
from pmo.ticketkey import same_ticket
from _pmo_env import (
    PMO_IDENTITY,
    SECRETARY_IDENTITY,
    TEAM_CHANNEL,
    TEAM_KEY,
    TEAM_PM,
    config_data,
    pmo_env,
    seed_team_state,
)

NOW = datetime(2026, 11, 28, 12, tzinfo=timezone.utc)
MARKS = ('ack_at', 'ack_poke_at', 'ack_escalated_at', 'pm_active_at', 'pm_active_ticket')


def context(env):
    return Ctx(deps=Deps(angareion=env.ang, now=lambda: NOW), config=parse_config(config_data()),
               state_dir=env.state_dir, out=StringIO(), err=StringIO(), inp=StringIO())


@pytest.mark.parametrize('old,closed,new,kept', [
    ('FATESAIKOU/MyLinuxPool#1945', False, 'MyLinuxPool#1945', True),
    ('MyLinuxPool#1945', False, 'mylinuxpool#1945', True),
    ('orgA/api#3', False, 'orgB/api#3', True),
    ('repo#3', True, 'repo#3', False),
    ('repo#3', None, 'repo#3', True),
    ('repo#3', 'missing', 'repo#3', False),
    ('repo#3', False, 'repo#4', False),
    ('', False, 'repo#3', False),
    ('  OWNER/Repo#03  ', False, 'repo#3', False),
    ('ABC', False, 'abc', True),
])
def test_dispatch_same_round_vectors(pmo_env, old, closed, new, kept):
    seed_team_state(pmo_env, ticket=old, **{key: 'marker' for key in MARKS})
    state = teamstate.load_state(pmo_env.state_dir, TEAM_KEY)
    if closed == 'missing':
        state.pop('closed', None)
    else:
        state['closed'] = closed
    teamstate.save_state(pmo_env.state_dir, TEAM_KEY, state)
    ctx = context(pmo_env)
    dispatch._record_dispatch(ctx, ctx.config.teams[0], ticket=new, message_id='id', received_at='2026-11-28T12:00:00Z')
    result = teamstate.load_state(pmo_env.state_dir, TEAM_KEY)
    assert all((result.get(key) == 'marker') == kept for key in MARKS)


def test_activity_strict_boundary_channel_and_ack_independent(pmo_env):
    seed_team_state(pmo_env, ticket='demo#45', received_at='2026-11-28T12:00:00Z')
    ctx = context(pmo_env)
    def message(mid, stamp, **kw):
        return {'id': mid, 'from': TEAM_PM, 'channel': TEAM_CHANNEL, 'received_at': stamp, 'content': '進度', **kw}
    for msg in [message('1', '2026-11-28T12:00:00Z'), message('2', '2026-11-28T11:59:59Z'),
                message('3', 'bad'), message('4', '2026-11-28T12:00:01Z', channel='other')]:
        teammsg.process_team_messages(ctx, [msg])
        assert 'pm_active_at' not in teamstate.load_state(pmo_env.state_dir, TEAM_KEY)
    teammsg.process_team_messages(ctx, [message('5', '2026-11-28T12:01:00Z')])
    teammsg.process_team_messages(ctx, [message('6', '2026-11-28T12:00:01Z')])
    state = teamstate.load_state(pmo_env.state_dir, TEAM_KEY)
    assert (state['pm_active_at'], state['pm_active_ticket']) == ('2026-11-28T12:01:00Z', 'demo#45')
    assert not state.get('ack_at')
    events = teammsg.process_team_messages(ctx, [message('7', '2026-11-28T12:02:00Z', content='收到 demo#45')])
    assert any(event.startswith('[ack]') for event in events)
    assert teamstate.load_state(pmo_env.state_dir, TEAM_KEY)['ack_at']


def test_deadline_activity_and_no_ack():
    st = {'ticket': 'owner/repo#1', 'received_at': '2026-11-28T12:00:00Z',
          'pm_active_at': '2026-11-28T12:01:00Z', 'pm_active_ticket': 'repo#1'}
    assert due.watchdog_deadline(st, NOW) == NOW + timedelta(minutes=10)
    st['ack_poke_at'] = '2026-11-28T12:10:00Z'
    assert due.watchdog_deadline(st, NOW) is None
    st['pm_active_ticket'] = 'repo#2'
    assert due.watchdog_deadline(st, NOW) == NOW + timedelta(minutes=20)
    for value in (None, True):
        st['ack_required'] = value
        assert due.watchdog_deadline(st, NOW) == NOW + timedelta(minutes=20)
    st['ack_required'] = False
    assert due.watchdog_deadline(st, NOW) is None


@pytest.mark.parametrize('field,value', [('ack_required', 0), ('ack_required', 'false'), ('pm_active_at', 1), ('pm_active_ticket', [])])
def test_new_schema_rejects_wrong_types(field, value):
    with pytest.raises(SchemaError):
        teamstate.parse({field: value})


@pytest.mark.parametrize('name,start,activity,poke,resend,no_ack', [
    ('MAS', '14:39:02', '14:41:06', '14:49:02', None, False),
    ('MCQ', '16:13:32', '16:20:18', '16:23:32', None, False),
    ('MCC', '16:42:24', '17:07:52', '17:42:34', None, False),
    ('LGW', '13:44:07', '13:45:40', '13:54:07', '14:02:35', False),
    ('w3', '13:57:14', None, None, None, True),
    ('w2', '06:18:04', '06:20:25', '06:28:04', None, False),
    ('control', '16:42:17', None, '17:42:34', None, False),
])
def test_replay_seven_cases(pmo_env, name, start, activity, poke, resend, no_ack):
    from dataclasses import replace
    from pmo import tick, tickstate
    date = '2026-12-01' if name == 'w2' else '2026-11-28'
    stamp = lambda t: f'{date}T{t}Z'
    dt = lambda t: datetime.fromisoformat(stamp(t).replace('Z', '+00:00'))
    ticket = 'repo#1945' if name == 'w2' else 'repo#1'
    seed_team_state(pmo_env, ticket=ticket, received_at=stamp(start), dispatched_at=stamp(start), ack_required=False if no_ack else True)
    ctx = context(pmo_env)
    team = replace(ctx.config.teams[0], sidecar='worker')
    events = []
    def do_tick(t):
        run = tick.TickRun(ctx, t, tickstate.TickState())
        tick._watchdog_for(run, team)
        events.extend(run.events)
    if activity:
        msg = {'id': 'a', 'from': TEAM_PM, 'channel': TEAM_CHANNEL, 'received_at': stamp(activity),
               'content': '收到 #1945 設計小修 r3.10' if name == 'w2' else '進度'}
        teammsg.process_team_messages(ctx, [msg])
    if poke:
        do_tick(dt(poke))
    if resend:
        dispatch._record_dispatch(ctx, team, ticket=ticket, message_id='again', received_at=stamp(resend))
    do_tick((dt(poke) if poke else dt(start)) + timedelta(minutes=10))
    assert sum('watchdog-poke' in event for event in events) == (0 if no_ack else 1)
    assert sum('[要本人處理]' in event for event in events) == (1 if name == 'control' else 0)
    if name == 'w2':
        assert not teamstate.load_state(pmo_env.state_dir, TEAM_KEY).get('ack_at')


def test_mcc_on_time_tick_escalates_before_activity(pmo_env):
    from dataclasses import replace
    from pmo import tick, tickstate
    seed_team_state(pmo_env, ticket='repo#292', received_at='2026-11-28T16:42:24Z')
    ctx = context(pmo_env)
    team = replace(ctx.config.teams[0], sidecar='worker')
    events = []
    for time in ('2026-11-28T16:52:24+00:00', '2026-11-28T17:02:24+00:00'):
        run = tick.TickRun(ctx, datetime.fromisoformat(time), tickstate.TickState())
        tick._watchdog_for(run, team)
        events += run.events
    assert sum('watchdog-poke' in e for e in events) == 1
    assert sum('[要本人處理]' in e for e in events) == 1


def test_claim_revalidates_ticket_and_activity(pmo_env):
    from dataclasses import replace
    from pmo import tick, tickstate
    seed_team_state(pmo_env, ticket='repo#2', received_at='2026-11-28T11:00:00Z', ack_poke_at='2026-11-28T11:10:00Z')
    ctx = context(pmo_env)
    team = replace(ctx.config.teams[0], sidecar='worker')
    run = tick.TickRun(ctx, NOW, tickstate.TickState())
    expected = datetime(2026, 11, 28, 11, 20, tzinfo=timezone.utc)
    assert not tick._claim(run, team, 'ack_escalated_at', 'repo#1', expected)
    st = teamstate.load_state(pmo_env.state_dir, TEAM_KEY)
    st.update(pm_active_at='2026-11-28T11:20:00Z', pm_active_ticket='repo#2')
    teamstate.save_state(pmo_env.state_dir, TEAM_KEY, st)
    assert not tick._claim(run, team, 'ack_escalated_at', 'repo#2', expected)
    assert not teamstate.load_state(pmo_env.state_dir, TEAM_KEY).get('ack_escalated_at')


def test_no_ack_send_then_normal_send(pmo_env):
    from test_pmo_dispatch import dispatch_deps, TICKET
    from _pmo_env import run_cli, PMO_IDENTITY
    _, _, deps = dispatch_deps(pmo_env, every=None)
    args = ['send', TEAM_KEY, TICKET, '--body', '通知']
    rc, out, err = run_cli(args + ['--no-ack'], pmo_env, deps=deps, identity=PMO_IDENTITY)
    assert (rc, err) == (0, '')
    assert '[wake-hint]' not in out and '通知' in out
    assert teamstate.load_state(pmo_env.state_dir, TEAM_KEY)['ack_required'] is False
    rc, out, err = run_cli(args, pmo_env, deps=deps, identity=PMO_IDENTITY)
    assert (rc, err) == (0, '')
    assert '[wake-hint]' in out
    assert 'ack_required' not in teamstate.load_state(pmo_env.state_dir, TEAM_KEY)


@pytest.mark.parametrize('tui', [False, True])
def test_no_ack_open_template_verbatim(tui):
    from dataclasses import replace
    from pmo import open as pmo_open
    team = replace(parse_config(config_data()).teams[0], tui=tui)
    since, ticket, pmo = '2026-11-28T12:00:00Z', 'repo#1', 'demo-pmo-m1'
    sep = ' ' if tui else '\n'
    expected = (f'你是 team PM（{team.pm}）。照你的 harness 工作。指示在 Angareion：用{sep}'
        f'`angareion read --channel {team.channel} --since {since} --json` 讀，只處理工單號是 {ticket} 的那幾則，用訊息 id 去重。'
        f'{"" if tui else chr(10)}這是通知，讀到後不用回「收到 {ticket}」；有實質問題再回報。'
        '讀不到 channel（exit 1）或讀不到這張單的指示，就等 60 秒再試，最多 5 次，還是不行就回報 PMO 後停下來。'
        f'{"" if tui else chr(10)}做完或有問題，用 `aicomm send --channel {team.channel} --to {pmo} --body -` 回報（PR 連結直接寫在 body）。')
    assert pmo_open.input_for(team, since, ticket, pmo, no_ack=True) == expected


def test_bad_schema_tick_exits_two(pmo_env):
    from _pmo_env import run_cli, PMO_IDENTITY
    seed_team_state(pmo_env, ticket='repo#1', ack_required='false')
    rc, out, err = run_cli(['tick'], pmo_env, identity=PMO_IDENTITY)
    assert rc == 2
    assert '[要本人處理]' in out + err and 'SchemaError' in out + err


def test_claim_rejects_changed_deadline(pmo_env):
    from pmo import tick, tickstate
    seed_team_state(pmo_env, ticket='repo#1', received_at='2026-11-28T11:01:00Z')
    ctx = context(pmo_env)
    run = tick.TickRun(ctx, NOW, tickstate.TickState())
    original_deadline = datetime(2026, 11, 28, 11, 10, tzinfo=timezone.utc)
    assert not tick._claim(run, ctx.config.teams[0], 'ack_poke_at', 'repo#1', original_deadline)
    assert not teamstate.load_state(pmo_env.state_dir, TEAM_KEY).get('ack_poke_at')


def test_activity_seen_closed_and_missing_dispatch_time(pmo_env):
    ctx = context(pmo_env)
    msg = {'id': 'seen', 'from': TEAM_PM, 'channel': TEAM_CHANNEL,
           'received_at': '2026-11-28T12:01:00Z', 'content': 'progress'}
    seed_team_state(pmo_env, ticket='repo#1', received_at='2026-11-28T12:00:00Z')
    assert teammsg.process_team_messages(ctx, [msg], {'seen'}) == []
    st = teamstate.load_state(pmo_env.state_dir, TEAM_KEY)
    assert 'pm_active_at' not in st
    for changes in ({'closed': True}, {'closed': False, 'received_at': 'bad'}, {'closed': False, 'ticket': ''}):
        st.update(changes)
        teamstate.save_state(pmo_env.state_dir, TEAM_KEY, st)
        teammsg.process_team_messages(ctx, [msg])
        assert 'pm_active_at' not in teamstate.load_state(pmo_env.state_dir, TEAM_KEY)


@pytest.mark.parametrize('tui', [False, True])
def test_open_selects_no_ack_from_state(pmo_env, tui):
    from test_pmo_open import ready_env, deps_with, run_open
    sidecar = ready_env(pmo_env, overrides={'tui': tui})
    st = teamstate.load_state(pmo_env.state_dir, TEAM_KEY)
    st['ack_required'] = False
    teamstate.save_state(pmo_env.state_dir, TEAM_KEY, st)
    deps, _ = deps_with(sidecar)
    rc, _, err = run_open(pmo_env, deps)
    assert (rc, err) == (0, '')
    assert '不用回' in sidecar.payloads[0]['input']
    assert '讀到後先回一則' not in sidecar.payloads[0]['input']


def test_activity_after_poke_removes_wake_next_due(pmo_env):
    from _pmo_env import set_config, make_deps, run_wake
    set_config(pmo_env)
    seed_team_state(pmo_env, ticket='repo#1', received_at='2026-10-19T10:00:00Z',
                    ack_poke_at='2026-10-19T10:10:00Z', pm_active_at='2026-10-19T10:12:00Z',
                    pm_active_ticket='repo#1')
    deps, _ = make_deps()
    rc, out, err = run_wake(pmo_env, deps, 'show')
    assert (rc, err) == (0, '')
    assert 'next-due=-' in out


def test_late_read_after_same_ticket_redispatch_is_rejected(pmo_env):
    seed_team_state(pmo_env, ticket='repo#1', received_at='2026-11-28T14:02:35Z')
    msg = {'id': 'late', 'from': TEAM_PM, 'channel': TEAM_CHANNEL,
           'received_at': '2026-11-28T13:45:40Z', 'content': 'progress'}
    teammsg.process_team_messages(context(pmo_env), [msg])
    assert 'pm_active_at' not in teamstate.load_state(pmo_env.state_dir, TEAM_KEY)


# --------------------------------------------------------------------------- #
# 第 1 次退回補測（審查者中-1）：設計 §4「另測」點名、但上面沒寫的三支。
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize('partial', [
    {'pm_active_at': '2026-11-28T12:01:00Z'},
    {'pm_active_ticket': 'repo#1'},
])
def test_partial_activity_fields_are_not_activity(pmo_env, partial):
    """缺任一活動欄都不算活動（C-1／C-8），due 與 watchdog 照現行升級。

    控制組（兩欄都在）在同一個狀態上必須回 `None`：拿掉任一欄才轉回
    `poke+10m`，所以改壞「成對才算」的那道門就會紅。
    """
    from dataclasses import replace
    from pmo import tick, tickstate
    full = {'ticket': 'repo#1', 'received_at': '2026-11-28T12:00:00Z',
            'ack_poke_at': '2026-11-28T12:10:00Z',
            'pm_active_at': '2026-11-28T12:01:00Z', 'pm_active_ticket': 'repo#1'}
    assert due.watchdog_deadline(full, NOW) is None
    st = dict(full)
    for missing in ('pm_active_at', 'pm_active_ticket'):
        if missing not in partial:
            st.pop(missing)
    assert due.watchdog_deadline(st, NOW) == NOW + timedelta(minutes=20)
    seed_team_state(pmo_env, **st)
    ctx = context(pmo_env)
    team = replace(ctx.config.teams[0], sidecar='worker')
    run = tick.TickRun(ctx, datetime(2026, 11, 28, 12, 20, tzinfo=timezone.utc), tickstate.TickState())
    tick._watchdog_for(run, team)
    assert sum('[要本人處理]' in event for event in run.events) == 1
    assert teamstate.load_state(pmo_env.state_dir, TEAM_KEY).get('ack_escalated_at')


@pytest.mark.parametrize('sender', [
    PMO_IDENTITY, SECRETARY_IDENTITY, 'demo2-impl-m1-1', 'demo-observer-m1', '',
])
def test_non_team_pm_sender_does_not_record_activity(pmo_env, sender):
    """非 team PM 的寄件者不記活動（C-2）；控制組是同一位 team PM。"""
    seed_team_state(pmo_env, ticket='demo#45', received_at='2026-11-28T12:00:00Z')
    msg = {'id': f'from-{sender or "none"}', 'channel': TEAM_CHANNEL,
           'received_at': '2026-11-28T12:01:00Z', 'content': '進度'}
    if sender:
        msg['from'] = sender
    teammsg.process_team_messages(context(pmo_env), [msg])
    st = teamstate.load_state(pmo_env.state_dir, TEAM_KEY)
    assert 'pm_active_at' not in st and 'pm_active_ticket' not in st
    teammsg.process_team_messages(
        context(pmo_env),
        [{'id': 'from-team-pm', 'from': TEAM_PM, 'channel': TEAM_CHANNEL,
          'received_at': '2026-11-28T12:02:00Z', 'content': '進度'}],
    )
    st = teamstate.load_state(pmo_env.state_dir, TEAM_KEY)
    assert (st['pm_active_at'], st['pm_active_ticket']) == ('2026-11-28T12:02:00Z', 'demo#45')


def test_same_ticket_closed_redispatch_new_round_pokes_then_escalates(pmo_env):
    """同單關單重派：清掉五欄後，新一輪無活動時先 poke 再升級（J-652-10、§4）。

    端到端（可控時鐘），每一輪各自斷言自己的事件與記號：12:10 只有 poke、還沒
    升級且 `ack_escalated_at` 空；12:20 只有一次升級、`ack_escalated_at` 有值、
    不再多一次 poke。舊一輪的活動與 ack 記號若是留下來，12:20 的升級會被活動
    擋掉（`[要本人處理]` 0 次）；`ack_poke_at` 若是留下來，12:10 就跳過 poke
    直接升級（poke 0 次）；順序顛倒（先升級或首輪就升級）則第一輪的斷言會紅。
    """
    from dataclasses import replace
    from pmo import tick, tickstate
    seed_team_state(
        pmo_env, ticket='repo#7', received_at='2026-11-28T09:00:00Z', closed=True,
        ack_at='2026-11-28T09:01:00Z', ack_poke_at='2026-11-28T09:10:00Z',
        ack_escalated_at='2026-11-28T09:20:00Z',
        pm_active_at='2026-11-28T09:05:00Z', pm_active_ticket='repo#7',
    )
    before = teamstate.load_state(pmo_env.state_dir, TEAM_KEY)
    assert before['pm_active_at'] and before['ack_poke_at']  # 舊一輪確實有記號
    ctx = context(pmo_env)
    team = replace(ctx.config.teams[0], sidecar='worker')
    dispatch._record_dispatch(ctx, team, ticket='repo#7', message_id='again',
                              received_at='2026-11-28T12:00:00Z')
    after = teamstate.load_state(pmo_env.state_dir, TEAM_KEY)
    for field in MARKS:
        assert after.get(field) is None, field
    def do_tick(time):
        run = tick.TickRun(ctx, datetime.fromisoformat(time), tickstate.TickState())
        tick._watchdog_for(run, team)
        return run.events

    # 第一輪（12:10）：只 poke，還沒升級。
    first = do_tick('2026-11-28T12:10:00+00:00')
    assert sum('watchdog-poke' in event for event in first) == 1
    assert not any('[要本人處理]' in event for event in first)
    after_first = teamstate.load_state(pmo_env.state_dir, TEAM_KEY)
    assert after_first['ack_poke_at'] == '2026-11-28T12:10:00Z'
    assert after_first.get('ack_escalated_at') is None

    # 第二輪（12:20）：升級恰一次，不再多一次 poke。
    second = do_tick('2026-11-28T12:20:00+00:00')
    assert sum('[要本人處理]' in event for event in second) == 1
    assert not any('watchdog-poke' in event for event in second)
    after_second = teamstate.load_state(pmo_env.state_dir, TEAM_KEY)
    assert after_second['ack_escalated_at'] == '2026-11-28T12:20:00Z'
