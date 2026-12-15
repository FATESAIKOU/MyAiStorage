"""Transaction boundaries for PMO receive rounds (#661).

The public round entry point prechecks state and serializes tick and inbox reads.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
from pathlib import Path

from .receive_queue import ReceiveQueue, validate_cursor



def clean_abandoned_work(work_parent: Path, identity: str) -> None:
    """Remove verified private work directories while the caller holds the round lock.

    Refuse symlinks, unexpected ownership and mode. The round lock ensures no
    other supported reader is using a work directory when this is called.
    """
    for item in work_parent.iterdir():
        if not re.fullmatch(r"receive-" + re.escape(identity) + r"-[a-z0-9_]{8}", item.name):
            continue
        info = item.lstat()
        if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700):
            raise OSError(f"unsafe receive work directory: {item.name}")
        shutil.rmtree(item)

def receive_remote_batch(queue: ReceiveQueue, port, identity: str, observed_at: str, *, work_parent: Path, log=None):
    """Read on a disposable copy of the cursor and read validator (#701 C-R19).

    The read validator (`read-<identity>.json`) is a cache: both files travel
    into the work directory and both are taken back, but a validator that cannot
    be written back only costs one more 200 next round, never the round.
    """
    # Valid PMO AI identities contain only ASCII lowercase letters, digits and '-'.
    # The Angareion slug leaves precisely those characters unchanged.
    if not identity or any(c not in 'abcdefghijklmnopqrstuvwxyz0123456789-' for c in identity):
        raise ValueError('invalid cursor identity')
    filename = 'cursor-' + identity + '.json'
    validator_name = 'read-' + identity + '.json'
    old = queue.cursor()
    validate_cursor(old)
    old_validator = queue.read_validator()
    clean_abandoned_work(work_parent, identity)
    with tempfile.TemporaryDirectory(prefix=f'receive-{identity}-', dir=work_parent) as tmp:
        directory = Path(tmp)
        target = directory / filename
        if old is not None:
            target.write_bytes(old)
            os.chmod(target, 0o600)
        validator_target = directory / validator_name
        if old_validator is not None:
            validator_target.write_bytes(old_validator)
            os.chmod(validator_target, 0o600)
        records = port.read_snapshot(str(directory))
        try:
            new = target.read_bytes()
        except FileNotFoundError:
            if old is not None:
                from .ports import PortError
                raise PortError('angareion read 的游標快照消失') from None
            new = None
        try:
            new_validator = validator_target.read_bytes()
        except FileNotFoundError:
            new_validator = None
        try:
            validate_cursor(new)
        except (ValueError, UnicodeDecodeError) as error:
            from .ports import PortError
            raise PortError('angareion read 的游標快照無效') from error
        queue.accept_remote(records, new, observed_at)
        try:
            queue.save_read_validator(new_validator)
        except (OSError, sqlite3.Error, ValueError) as error:
            # The validator is a cache (C-R19): losing it only makes the next
            # read unconditional (one extra 200). It must not fail the round.
            if log is not None:
                log(f'[warn] read 驗證器寫回失敗（本次略過，下次多一個 200）：{type(error).__name__}')
        return len(records)


def warn_unknown(queue: ReceiveQueue, log) -> None:
    """Warn once per round about unresolved actions, without message bodies."""
    rows = queue.db.execute("SELECT DISTINCT id FROM stages WHERE status='unknown' ORDER BY id").fetchall()
    ids = [row[0] for row in rows]
    if not ids:
        return
    suffix = f' (+{len(ids) - 10})' if len(ids) > 10 else ''
    log(f"[warn] unknown count={len(ids)} ids={','.join(ids[:10])}{suffix}")


def collect_sources(queue: ReceiveQueue, port, identity: str, observed_at: str, *,
                    work_parent: Path, spool_root: str | None, log, timeout: float = 1.0):
    """Stage both sources without holding the spool lock across the remote read.

    Caller must hold the round lock and validate the PMO identity first. A
    failure of the local spool leaves remote items pending their tombstones.
    This collection primitive does not execute the resulting side effects.
    """
    from . import spool_reader
    reader = None
    if spool_root is None:
        log('[warn] spool 不可用，遠端墓碑待補')
    else:
        try:
            reader = spool_reader.ensure_reader(spool_root, identity, configured_identity=identity)
            _, bad, warnings = spool_reader.receive_local(reader, queue, observed_at=observed_at, timeout=timeout)
            for name in bad:
                log(f'[warn] spool 壞檔：{name}')
            for warning in warnings:
                log(f'[warn] {warning}')
        except (spool_reader.SpoolError, OSError) as exc:
            log(f'[warn] spool 不可用，遠端墓碑待補：{exc}')
            reader = None
    count = receive_remote_batch(queue, port, identity, observed_at, work_parent=work_parent, log=log)
    if reader is not None:
        try:
            # Compare even marked local bodies under the same lock as tombstones.
            with reader.open_lock(blocking=True, timeout=timeout):
                _, bad, warnings = spool_reader.receive_local_locked(reader, queue, observed_at=observed_at)
                for name in bad:
                    log(f'[warn] spool 壞檔：{name}')
                for warning in warnings:
                    log(f'[warn] {warning}')
                bad_ids = {name[:-5] for name in bad if name.endswith('.json')}
                state = reader.load_state()
                pending = [mid for mid in queue.pending_markers() if mid not in bad_ids]
                if pending:
                    reader.mark_delivered(state, pending, now=observed_at)
                    for message_id in pending:
                        queue.mark_recorded(message_id)
        except (spool_reader.SpoolError, OSError) as exc:
            log(f'[warn] spool 不可用，遠端墓碑待補：{exc}')
    conflicts = [row[0] for row in queue.db.execute('SELECT id FROM messages WHERE conflict=1 ORDER BY id')]
    for mid in conflicts:
        log(f'[warn] spool／遠端內容衝突 id={mid}，停止處理')
    return count


def recover_uncertain_actions(queue: ReceiveQueue) -> int:
    """A prior process died in a send: require operator review, never resend."""
    with queue.db:
        result = queue.db.execute("UPDATE stages SET status='unknown' WHERE status='sending'")
        rows = queue.db.execute("SELECT id, stage, data FROM stages WHERE status='unknown'").fetchall()
        for message_id, action, data in rows:
            detail = json.loads(data) if data else {}
            text = (f"[warn] 發送 {action} 失敗或結果未知 id={message_id} action={action} channel={detail.get('channel', '-')} "
                    f"at={detail.get('at', '-')}：停止自動重送；查 log 後用 pmo inbox resolve，"
                    "無法確認就保留")
            queue.db.execute("INSERT OR IGNORE INTO stages VALUES (?, ?, 'pending', ?)",
                             (message_id, 'event:unknown:' + action, json.dumps({'text': text})))
        return result.rowcount


def begin_ack(queue: ReceiveQueue, message_id: str, channel: str, at: str) -> None:
    """Persist a send intent before entering the external operation."""
    if queue.get_stage(message_id, 'ack') is not None:
        raise ValueError('ack action already exists')
    queue.set_stage(message_id, 'ack', 'sending', {'channel': channel, 'at': at})


def finish_ack(queue: ReceiveQueue, message_id: str, outgoing_id: str) -> None:
    """Persist a definite send result; an interruption leaves `sending`."""
    stage = queue.get_stage(message_id, 'ack')
    if stage is None or stage[0] != 'sending' or not outgoing_id:
        raise ValueError('ack action is not sending')
    queue.set_stage(message_id, 'ack', 'sent', {**stage[1], 'outgoing_id': outgoing_id})


def persist_event(queue: ReceiveQueue, message_id: str, kind: str, text: str) -> None:
    """Persist an event before it is printed, without resetting an existing one."""
    stage = 'event:' + kind
    if queue.get_stage(message_id, stage) is None:
        queue.set_stage(message_id, stage, 'pending', {'text': text})


def emit_events(queue: ReceiveQueue, emit) -> None:
    """Output pending events, recording only successful flushes; crash can replay."""
    rows = queue.db.execute("""SELECT s.id, s.stage, s.data FROM stages s
        JOIN messages m ON m.id=s.id WHERE s.stage LIKE 'event:%'
        AND s.status='pending' AND m.conflict=0 ORDER BY s.id, s.stage""").fetchall()
    for message_id, stage, data in rows:
        emit(json.loads(data)['text'])
        queue.set_stage(message_id, stage, 'done')


def queued_messages(queue: ReceiveQueue) -> list[dict]:
    """Expose recoverable bodies with the pinned observation time for local mail."""
    rows = queue.db.execute("""SELECT m.source, m.body, m.observed_at FROM messages m
        WHERE m.conflict=0 AND NOT EXISTS (SELECT 1 FROM stages s WHERE s.id=m.id
        AND s.stage='done' AND s.status='done') ORDER BY m.rowid""").fetchall()
    result = []
    for source, body, observed in rows:
        record = json.loads(body)
        record['_pmo_receive_source'] = source
        if source == 'local':
            record['received_at'] = observed
        result.append(record)
    return result


def send_ack_once(queue: ReceiveQueue, message_id: str, channel: str, at: str, send):
    """Run one ack with a durable intent; an uncertain outcome is never retried.

    `send` returns the outgoing id. Only a proven pre-send failure permits
    another attempt; ambiguous errors and result-recording failures are unknown.
    """
    current = queue.get_stage(message_id, 'ack')
    if current is not None:
        if current[0] in ('unknown', 'sending'):
            return None
        if current[0] == 'sent':
            return current[1]['outgoing_id']
        raise ValueError('unexpected ack state')
    begin_ack(queue, message_id, channel, at)
    from .ports import SendNotStarted
    try:
        outgoing_id = send()
    except SendNotStarted:
        with queue.db:
            queue.db.execute("DELETE FROM stages WHERE id=? AND stage='ack' AND status='sending'", (message_id,))
        raise
    except Exception:
        recover_uncertain_actions(queue)
        raise
    try:
        finish_ack(queue, message_id, outgoing_id)
    except Exception:
        # If recording the result failed, it is just as uncertain as a failed
        # transport: the remote side may have already accepted the message.
        recover_uncertain_actions(queue)
        raise
    return outgoing_id


def guarded_round(ctx, run, *, timeout: float = 10.0):
    """Serialize a receive round after identity and existing-state preflight."""
    from ._lock import path_lock
    from .round import precheck
    from .runtime import assert_pmo_identity
    assert_pmo_identity(ctx.config)
    precheck(ctx)
    with path_lock(ctx.state_dir / 'receive-round.lock', timeout=timeout, secure=True):
        return run()


def record_ack_in_ledger(ctx, queue: ReceiveQueue, message_id: str, *, kind: str, work_id: str | None = None):
    """Apply a confirmed ack to the ledger idempotently, then checkpoint it."""
    from . import inbox, ledger
    from .timeutil import iso_utc
    stage = queue.get_stage(message_id, 'ack')
    if stage is None or stage[0] != 'sent':
        raise ValueError('ack has not been confirmed sent')
    if queue.get_stage(message_id, 'ledger:ack') == ('done', None):
        return
    with ledger.state_lock(ctx.state_dir):
        state = ledger.load_state(ctx.state_dir)
        if kind == 'call':
            inbox.mark_notified(state, 'call', message_id, now=ctx.deps.now())
        elif kind == 'work':
            item = state['items'].get(work_id or '')
            if item is None:
                raise ValueError('ack work item missing')
            if not item.get('ack_at'):
                item['ack_at'] = iso_utc(ctx.deps.now())
        else:
            raise ValueError('unsupported ack kind')
        ledger.save_state(ctx.state_dir, state, now=ctx.deps.now())
    queue.set_stage(message_id, 'ledger:ack', 'done')


def process_local_team(ctx, queue: ReceiveQueue, message: dict, *, timeout: float = 10.0,
                       lock_skipped: set[str] | None = None) -> bool:
    """Checkpoint one local team message without relying on a channel log.

    Event intents precede team-state writes, and each team has a separate
    checkpoint so a lock timeout never completes that team. The caller owns
    the round lock and must emit persisted events only after this returns true.
    """
    from . import teammsg, teamstate
    from ._lock import LockTimeout
    from .ticketkey import same_ticket
    from .timeutil import iso_utc, parse_ts

    mid = str(message['id'])
    sender = str(message.get('from') or '')
    channel = str(message.get('channel') or '')
    if sender == ctx.config.pmo_identity:
        return True
    if channel == ctx.config.dispatch_channel and sender == ctx.config.secretary_identity:
        return True
    persist_event(queue, mid, 'team-00-message', teammsg.format_msg_event(message))
    complete = True
    skipped = lock_skipped if lock_skipped is not None else set()
    for team in teammsg.active_teams(ctx.config):
        if team.pm != sender:
            continue
        if message.get('_pmo_receive_source') == 'local' and team.channel != channel:
            continue
        stage = 'team:' + team.key
        if team.key in skipped:
            complete = False
            continue
        if queue.get_stage(mid, stage) == ('done', None):
            continue
        try:
            with teamstate.state_lock(ctx.state_dir, team.key, timeout=timeout):
                state = teamstate.load_state(ctx.state_dir, team.key)
                ticket = str(state.get('ticket') or '')
                changed = False
                if not state.get('closed', True) and ticket:
                    received = parse_ts(message.get('received_at'))
                    dispatched = parse_ts(state.get('received_at'))
                    previous = parse_ts(state.get('pm_active_at'))
                    if (channel == team.channel and received is not None and dispatched is not None and received > dispatched
                            and (not same_ticket(state.get('pm_active_ticket'), ticket)
                                 or previous is None or received > previous)):
                        state['pm_active_at'] = message['received_at']
                        state['pm_active_ticket'] = ticket
                        changed = True
                    if not state.get('ack_at') and teammsg.is_ticket_ack(str(message.get('content') or ''), ticket):
                        persist_event(queue, mid, 'team-10-ack:' + team.key,
                                      f'[ack] {team.pm} 回了「收到 {ticket}」')
                        state['ack_at'] = iso_utc(ctx.deps.now())
                        changed = True
                    if changed:
                        state['updated_at'] = iso_utc(ctx.deps.now())
                        teamstate.save_state(ctx.state_dir, team.key, state)
                queue.set_stage(mid, stage, 'done')
        except LockTimeout:
            complete = False
            skipped.add(team.key)
            ctx.log(teamstate.lock_timeout_warning(team.key, timeout))
    return complete


def process_secretary_work(ctx, queue: ReceiveQueue, message: dict) -> bool:
    """Handle one formatted work request with replayable ledger and ack stages.

    This primitive deliberately handles work requests only; the caller must
    separately route calls, group handoffs, decisions and urgency events.
    """
    from . import inbox, ledger
    from .ports import PortError
    from .timeutil import iso_utc

    parsed = inbox.parse_work_message(message, ctx.config)
    if parsed is None:
        return False
    mid = str(message['id'])
    if not parsed['valid']:
        ctx.log(f"[inbox:unknown_format] 不合規訊息 id={mid}：{parsed.get('reason')}")
        persist_event(queue, mid, 'secretary-00-invalid',
                      f"[secretary] [warn] 收到不合規秘書訊息 id={mid}：{parsed.get('reason')}")
        queue.set_stage(mid, 'secretary:work', 'done')
        return True
    plan = queue.get_stage(mid, 'secretary:plan')
    with ledger.state_lock(ctx.state_dir):
        state = ledger.load_state(ctx.state_dir)
        if plan is None:
            is_new = parsed['id'] not in state['items']
            queue.set_stage(mid, 'secretary:plan', 'planned', {'new': is_new})
            plan = ('planned', {'new': is_new})
        if plan[1]['new']:
            persist_event(queue, mid, 'secretary-00-work',
                          f"[secretary] 收到新工作 {mid}：{parsed['title']}（{parsed['level']} 級）")
            if parsed['id'] not in state['items']:
                state['items'][parsed['id']] = {
                    'id': parsed['id'], 'title': parsed['title'], 'level': parsed['level'],
                    'sender': parsed['sender'], 'channel': ctx.config.dispatch_channel,
                    'received_at': parsed['received_at'] or iso_utc(ctx.deps.now()),
                    'ack_at': None, 'status': 'scheduled', 'schedule': '排入待開工佇列',
                    'issue': None, 'team': None, 'reported_at': None,
                    'spec': parsed.get('spec', ''), 'notes': parsed.get('notes', ''),
                }
                ledger.save_state(ctx.state_dir, state, now=ctx.deps.now())
        else:
            persist_event(queue, mid, 'secretary-00-work', f'[secretary] 工作 {mid} 已存在，略過重複處理')
    if not plan[1]['new'] and (queue.get_stage(mid, 'ack') or (None,))[0] == 'sent':
        record_ack_in_ledger(ctx, queue, mid, kind='work', work_id=mid)
    if plan[1]['new']:
        try:
            outgoing = send_ack_once(queue, mid, ctx.config.dispatch_channel, iso_utc(ctx.deps.now()),
                                     lambda: inbox.send_ack(ctx, mid, channel=ctx.config.dispatch_channel))
        except (PortError, OSError) as error:
            from .ports import SendNotStarted
            if isinstance(error, SendNotStarted):
                number = queue.db.execute("SELECT count(*) FROM stages WHERE id=? AND stage LIKE 'event:secretary-01-work-failed:%'", (mid,)).fetchone()[0]
                persist_event(queue, mid, f'secretary-01-work-failed:{number}', f'[warn] 發送 ack 失敗 id={mid}')
            return False
        if outgoing is None:
            return False
        persist_event(queue, mid, 'secretary-10-ack', f'[ack] 已向秘書發送 ack：收到工作 {mid}')
        record_ack_in_ledger(ctx, queue, mid, kind='work', work_id=mid)
    queue.set_stage(mid, 'secretary:work', 'done')
    return True


def process_secretary_call(ctx, queue: ReceiveQueue, message: dict) -> bool:
    """Handle a call with an independently checkpointed ack and ledger mark."""
    from . import inbox, ledger
    from .ports import PortError
    from .timeutil import iso_utc
    if not inbox.is_call(message, ctx.config):
        return False
    mid = str(message['id'])
    if not inbox.is_secretary(message, ctx.config):
        queue.set_stage(mid, 'secretary:call', 'done')
        return True
    with ledger.state_lock(ctx.state_dir):
        state = ledger.load_state(ctx.state_dir)
        notified = inbox.was_notified(state, 'call', mid)
    if notified and queue.get_stage(mid, 'ack') is None:
        persist_event(queue, mid, 'secretary-00-call', f'[secretary] 叫人 id={mid} 已 ack 過，略過重複 ack')
        queue.set_stage(mid, 'secretary:call', 'done')
        return True
    if inbox.is_suspected_dispatch(message, ctx.config):
        line = f"[secretary] 疑似派工，PMO 判讀 id={mid} channel={message.get('channel')}"
    else:
        line = f"[secretary] 叫人 id={mid} channel={message.get('channel')}"
    prior = queue.get_stage(mid, 'event:secretary-00-call')
    if prior is not None and prior[0] == 'done' and queue.get_stage(mid, 'ack') is None:
        number = queue.db.execute("SELECT count(*) FROM stages WHERE id=? AND stage LIKE 'event:secretary-00-call-retry:%'", (mid,)).fetchone()[0]
        persist_event(queue, mid, f'secretary-00-call-retry:{number}', line)
    else:
        persist_event(queue, mid, 'secretary-00-call', line)
    try:
        outgoing = send_ack_once(queue, mid, str(message.get('channel') or ''), iso_utc(ctx.deps.now()),
                                 lambda: inbox.send_call_ack(ctx, message))
    except (PortError, OSError) as error:
        from .ports import SendNotStarted
        if isinstance(error, SendNotStarted):
            number = queue.db.execute("SELECT count(*) FROM stages WHERE id=? AND stage LIKE 'event:secretary-01-call-failed:%'", (mid,)).fetchone()[0]
            persist_event(queue, mid, f'secretary-01-call-failed:{number}', f'[warn] 發送叫人 ack 失敗 id={mid}')
        return False
    if outgoing is None:
        return False
    record_ack_in_ledger(ctx, queue, mid, kind='call')
    queue.set_stage(mid, 'secretary:call', 'done')
    return True


def process_group_handoff(ctx, queue: ReceiveQueue, message: dict, *, timeout: float = 10.0) -> bool:
    """Durably record a group handoff before completing its receive stage."""
    from . import handoff, inbox, tickstate
    from ._lock import path_lock
    if not inbox.is_group_request(message, ctx.config):
        return False
    mid = str(message['id'])
    if queue.get_stage(mid, 'handoff') == ('done', None):
        return True
    persist_event(queue, mid, 'secretary-00-group', f'[group-handoff] {mid}')
    path = tickstate.tick_path(ctx.state_dir)
    with path_lock(tickstate.lock_path(path), timeout=timeout):
        state = tickstate.load_or_empty(path)
        state = handoff._recorded(state, ids=(mid,), now=ctx.deps.now())
        tickstate.save(path, state)
    queue.set_stage(mid, 'handoff', 'done')
    return True


def process_queue(ctx, queue: ReceiveQueue, *, team_lock_timeout: float = 10.0, emit=None,
                  lock_skipped: set[str] | None = None, handoffs: list[str] | None = None) -> bool:
    """Apply independent durable stages, and flush events after their effects."""
    from . import decision, inbox, ledger
    from .errors import SchemaError
    from .ports import PortError
    emit = emit or ctx.emit
    messages = queued_messages(queue)
    latest = decision.latest_decision_answers(messages)
    all_done = True
    secretary_failed: list[str] = []
    team_failed: list[str] = []
    for message in messages:
        mid = str(message['id'])
        secretary_done = False
        try:
            if queue.get_stage(mid, 'secretary:poke') is None:
                if inbox.should_poke(message, ctx.config):
                    with ledger.state_lock(ctx.state_dir):
                        state = ledger.load_state(ctx.state_dir)
                        if not inbox.was_notified(state, 'poke', mid):
                            persist_event(queue, mid, 'secretary-00-0-poke',
                                          f"[poke] 秘書急件 id={mid} urgency={message.get('urgency')}：叫醒 PMO")
                            inbox.mark_notified(state, 'poke', mid, now=ctx.deps.now())
                            ledger.save_state(ctx.state_dir, state, now=ctx.deps.now())
                        elif queue.get_stage(mid, 'event:secretary-00-0-poke') is None:
                            persist_event(queue, mid, 'secretary-00-0-poke',
                                          f'[dedupe] 秘書急件 id={mid} 已叫過，略過重複叫醒')
                queue.set_stage(mid, 'secretary:poke', 'done')
            if id(message) in latest:
                persist_event(queue, mid, 'secretary-01-decision', decision.format_decision_event(message, latest[id(message)]))
            submit = inbox.decision_submit_payload(message, ctx.config)
            secretary_done = True
            if submit is not None:
                persist_event(queue, mid, 'secretary-02-submit', inbox.format_decision_submit_event(message, submit))
            elif inbox.is_group_request(message, ctx.config):
                secretary_done = process_group_handoff(ctx, queue, message, timeout=team_lock_timeout)
                if secretary_done and handoffs is not None:
                    handoffs.append(mid)
            elif inbox.is_call(message, ctx.config):
                secretary_done = process_secretary_call(ctx, queue, message)
            elif inbox.parse_work_message(message, ctx.config) is not None:
                secretary_done = process_secretary_work(ctx, queue, message)
        except (OSError, SchemaError, PortError) as error:
            ctx.log(f'[warn] 秘書階段 id={mid}：{type(error).__name__}')
            secretary_failed.append(mid)
            secretary_done = False
        try:
            team_done = process_local_team(ctx, queue, message, timeout=team_lock_timeout, lock_skipped=lock_skipped)
        except (OSError, SchemaError, PortError) as error:
            ctx.log(f'[warn] 團隊階段 id={mid}：{type(error).__name__}')
            team_failed.append(mid)
            team_done = False
        if secretary_done and team_done:
            emit_events_for(queue, emit, mid)
            queue.set_stage(mid, 'done', 'done')
        else:
            all_done = False
            # This message event is independent of the team state lock. The
            # work/call intent is safe to show once its ack action is durable.
            if team_done:
                emit_events_for(queue, emit, mid, stage_prefix='event:team-')
            else:
                emit_events_for(queue, emit, mid, stage_prefix='event:team-00-message')
            if secretary_done:
                emit_events_for(queue, emit, mid, stage_prefix='event:secretary-')
            emit_events_for(queue, emit, mid, stage_prefix='event:secretary-00-work')
            emit_events_for(queue, emit, mid, stage_prefix='event:secretary-00-call')
            emit_events_for(queue, emit, mid, stage_prefix='event:secretary-01-call-failed:')
            emit_events_for(queue, emit, mid, stage_prefix='event:secretary-01-work-failed:')
            emit_events_for(queue, emit, mid, stage_prefix='event:unknown:')
    for stage, ids, detail in (
        ('秘書階段', secretary_failed, '這批信可能只處理了一部分'),
        ('團隊訊息階段', team_failed, '這些信未處理'),
    ):
        if ids:
            line = (f'[要本人處理] {stage}處理來信時出錯（state／磁碟），{detail}'
                    f'（已持久入列，後續會重試），id：{"、".join(ids)}；'
                    '如需人工查證可用 angareion read --since <時刻>')
            persist_event(queue, ids[0], 'error:' + stage, line)
            emit_events_for(queue, emit, ids[0], stage_prefix='event:error:' + stage)
    return all_done


def emit_events_for(queue: ReceiveQueue, emit, message_id: str, *, stage_prefix: str = 'event:') -> None:
    """Flush one message's persisted events, then individually mark them."""
    rows = queue.db.execute("""SELECT s.stage, s.data FROM stages s JOIN messages m ON m.id=s.id
        WHERE s.id=? AND s.stage LIKE 'event:%' AND s.status='pending' AND m.conflict=0
        ORDER BY s.stage""", (message_id,)).fetchall()
    for stage, data in rows:
        if not stage.startswith(stage_prefix):
            continue
        emit(json.loads(data)['text'])
        queue.set_stage(message_id, stage, 'done')


def run_receive_round(ctx, *, team_lock_timeout: float = 10.0, lock_skipped: set[str] | None = None,
                      handoffs: list[str] | None = None) -> list[str]:
    """Run durable collection and processing under one identity round lock.

    Until the phase-3 migration command has retired an existing original
    cursor, refuse to start readers or advertise readiness. The backup and DB
    snapshot are prepared under the lock so an operator can safely migrate.
    """
    from . import spool_reader
    from .ports import CursorNotMigrated, PortError
    from .timeutil import iso_utc
    identity = ctx.config.pmo_identity
    delivered: list[str] = []
    def output(line):
        ctx.emit(line)
        delivered.append(line)
    def run():
        queue = ReceiveQueue(ctx.state_dir / 'receive-queue.sqlite', identity)
        try:
            mode = queue.db.execute("SELECT value FROM metadata WHERE key='cursor_mode'").fetchone()
            if mode == ('legacy',):
                from .errors import SchemaError
                raise SchemaError('已回退至舊讀者，禁止新讀者啟動')
            configured = os.environ.get('ANGAREION_STATE_DIR')
            remote_state = Path(configured).expanduser() if configured else Path.home() / '.local/state/angareion'
            original = remote_state / f'cursor-{identity}.json'
            initialized = queue.db.execute("SELECT 1 FROM metadata WHERE key='cursor_present'").fetchone()
            if initialized is None:
                try:
                    queue.initialize_from_file(original, ctx.state_dir / f'cursor-{identity}.backup')
                except (OSError, ValueError, UnicodeDecodeError) as error:
                    from .errors import SchemaError
                    raise SchemaError('原始游標或備份無效') from error
            # 順序：切換閘門先於 angareion 呼叫；身分缺（exit 8）只在閘門通過後才有機會出現（既有行為）
            if original.exists() or original.is_symlink():
                raise CursorNotMigrated('舊游標仍在原路徑；停用同身份讀者並完成游標切換後才可收信')
            retired = remote_state / '.pmo-cursor-retired' / original.name
            if (retired.exists() or retired.is_symlink()) and mode != ('active',):
                from .errors import SchemaError
                raise SchemaError('游標切換尚未完成；禁止新讀者啟動')
            try:
                validate_cursor(queue.cursor())
            except (ValueError, UnicodeDecodeError) as error:
                from .errors import SchemaError
                raise SchemaError('收信游標快照無效') from error
            recover_uncertain_actions(queue)
            warn_unknown(queue, ctx.log)
            try:
                collect_sources(queue, ctx.deps.angareion, identity, iso_utc(ctx.deps.now()),
                                work_parent=ctx.state_dir, spool_root=spool_reader.spool_root(), log=ctx.log)
            except PortError as error:
                from .errors import ReadIdentityMissing
                if error.returncode == ReadIdentityMissing.EXIT_CODE:
                    raise ReadIdentityMissing(ReadIdentityMissing.MESSAGE) from error
                from .inbox import one_line_for_event
                ctx.log(f'[warn] angareion read：{one_line_for_event(error)}')
            process_queue(ctx, queue, team_lock_timeout=team_lock_timeout, emit=output,
                          lock_skipped=lock_skipped, handoffs=handoffs)
            from . import inbox
            seen_duplicates = set()
            for message in queue.duplicates:
                mid = str(message['id'])
                if mid in seen_duplicates or queue.get_stage(mid, 'done') != ('done', None):
                    continue
                seen_duplicates.add(mid)
                if inbox.should_poke(message, ctx.config):
                    output(f'[dedupe] 秘書急件 id={mid} 已叫過，略過重複叫醒')
                elif inbox.is_call(message, ctx.config) and inbox.is_secretary(message, ctx.config):
                    output(f'[secretary] 叫人 id={mid} 已 ack 過，略過重複 ack')
                else:
                    output(f'[dedupe] id={mid} 已處理，略過重複交付')
            return delivered
        finally:
            queue.close()
    import sqlite3
    from ._lock import LockTimeout
    from .errors import SchemaError
    try:
        return guarded_round(ctx, run)
    except sqlite3.Error as error:
        raise SchemaError(f'收信佇列不可用（{type(error).__name__}）') from error
    except (OSError, LockTimeout) as error:
        raise SchemaError(f'收信磁碟或 round 鎖不可用（{type(error).__name__}）') from error
