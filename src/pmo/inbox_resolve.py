"""Offline, audited recovery of uncertain sends and conflicting receives."""
from __future__ import annotations

import json
import sqlite3

from . import inbox
from .errors import PMOError, SchemaError, UsageError
from .receive_queue import ReceiveQueue, _canonical
from .receive_round import guarded_round, record_ack_in_ledger
from .timeutil import iso_utc


def add_parsers(sub):
    resolve = sub.add_parser('resolve', help='查證後復原結果不明的 ack')
    resolve.add_argument('id')
    resolve.add_argument('--action', choices=['ack'], required=True)
    decision = resolve.add_mutually_exclusive_group(required=True)
    decision.add_argument('--sent', metavar='OUTGOING_ID')
    decision.add_argument('--not-sent', action='store_true')
    conflict = sub.add_parser('resolve-conflict', help='查證後選定衝突信件版本')
    conflict.add_argument('id')
    conflict.add_argument('--keep', choices=['local', 'remote'], required=True)


def _queue(ctx):
    path = ctx.state_dir / 'receive-queue.sqlite'
    if not path.is_file():
        raise UsageError('收信佇列不存在')
    db = sqlite3.connect(path.absolute().as_uri() + '?mode=ro', uri=True)
    try:
        identity = db.execute("SELECT value FROM metadata WHERE key='identity'").fetchone()
        if identity != (ctx.config.pmo_identity,):
            raise SchemaError('收信佇列身份不符或損壞')
    finally:
        db.close()
    return ReceiveQueue(path, ctx.config.pmo_identity)


def _audit_table(db):
    db.execute('''CREATE TABLE IF NOT EXISTS resolution_audit (
        sequence INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL,
        action TEXT NOT NULL, decision TEXT NOT NULL, at TEXT NOT NULL,
        detail TEXT NOT NULL)''')


def resolve(ctx, message_id: str, *, action: str, sent: str | None, not_sent: bool):
    if action != 'ack' or (sent is None) == (not not_sent):
        raise UsageError('必須選擇一種 ack 復原方式')
    if sent is not None and not inbox.ULID_RE.fullmatch(sent):
        raise UsageError('outgoing id 不是合法的 26 碼 ULID')
    def run():
        queue = _queue(ctx)
        try:
            with queue.db:
                row = queue.db.execute('SELECT body, conflict FROM messages WHERE id=?', (message_id,)).fetchone()
                stage = queue.get_stage(message_id, 'ack')
                if row is None or row[1] or stage is None or stage[0] not in ('unknown', 'sending'):
                    raise UsageError(f'沒有可復原的 ack id={message_id}')
                body = json.loads(row[0])
                parsed = inbox.parse_work_message(body, ctx.config)
                if parsed is not None and parsed.get('valid'):
                    kind = 'work'
                elif inbox.is_call(body, ctx.config) and inbox.is_secretary(body, ctx.config):
                    kind = 'call'
                else:
                    raise UsageError(f'無法判定 ack 類型 id={message_id}')
                detail = dict(stage[1] or {})
                if sent is None:
                    queue.db.execute("DELETE FROM stages WHERE id=? AND stage='ack'", (message_id,))
                    decision = 'not-sent'
                else:
                    detail['outgoing_id'] = sent
                    queue.db.execute("UPDATE stages SET status='sent', data=? WHERE id=? AND stage='ack'",
                                     (json.dumps(detail), message_id))
                    decision = 'sent'
                queue.db.execute("DELETE FROM stages WHERE id=? AND stage='event:unknown:ack'", (message_id,))
                _audit_table(queue.db)
                queue.db.execute('INSERT INTO resolution_audit(id,action,decision,at,detail) VALUES (?,?,?,?,?)',
                    (message_id, action, decision, iso_utc(ctx.deps.now()), json.dumps(detail)))
            if sent is not None:
                record_ack_in_ledger(ctx, queue, message_id, kind=kind, work_id=message_id)
        finally:
            queue.close()
    return guarded_round(ctx, run)


def resolve_conflict(ctx, message_id: str, *, keep: str):
    if keep not in ('local', 'remote'):
        raise UsageError('必須選擇 local 或 remote')
    def run():
        queue = _queue(ctx)
        try:
            with queue.db:
                row = queue.db.execute('SELECT conflict FROM messages WHERE id=?', (message_id,)).fetchone()
                records = queue.db.execute('SELECT source,body,observed_at FROM evidence WHERE id=? ORDER BY source',
                                           (message_id,)).fetchall()
                selected = next((item for item in records if item[0] == keep), None)
                if row is None or not row[0] or selected is None or len(records) < 2:
                    raise UsageError(f'沒有可選定的衝突版本 id={message_id}')
                source, body, observed = selected
                canonical = _canonical(json.loads(body))
                _audit_table(queue.db)
                queue.db.execute('INSERT INTO resolution_audit(id,action,decision,at,detail) VALUES (?,?,?,?,?)',
                    (message_id, 'conflict', keep, iso_utc(ctx.deps.now()), json.dumps(records)))
                queue.db.execute('UPDATE messages SET source=?,body=?,observed_at=?,canonical=?,conflict=0 WHERE id=?',
                                 (source, body, observed, canonical, message_id))
        finally:
            queue.close()
    return guarded_round(ctx, run)


def dispatch(ctx, args):
    from ._lock import LockTimeout
    try:
        if args.inbox_cmd == 'resolve':
            resolve(ctx, args.id, action=args.action, sent=args.sent, not_sent=args.not_sent)
        else:
            resolve_conflict(ctx, args.id, keep=args.keep)
    except (OSError, sqlite3.Error, LockTimeout) as error:
        raise SchemaError(f'收信復原未完成：{type(error).__name__}') from error
    except ValueError as error:
        if isinstance(error, PMOError):
            raise
        raise SchemaError('收信復原資料損壞') from error
    ctx.emit(f'[inbox] 已記錄復原 id={args.id}')
    return 0
