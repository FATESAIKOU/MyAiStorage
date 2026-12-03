"""`pmo inbox rebuild`：帳本從 Angareion 的過去重建（design §1.2、§3.2；T-3）。

D-5：收件帳本以 Angareion 為準，本機是快取，可以重建。重建的三個依據（§1.2，
全部經 `pmo.ports.AngareionPort.log`，不動游標）：

- 列舉派工信：`log --channel <派工 channel> --to <PMO>`；
- 單一工作的機械 ack 與回報：`log --from <PMO> --thread <工作 ID>`；
- 叫人 ack（拿 `notified.call`）：`log --from <PMO> --grep <# 收到叫人：> 開頭`
  ——它的 `in_reply_to` 是被叫的來信 id、`received_at` 是 ack 的時刻。

能重建／不能重建照 §1.2 的表：`team` 重建不出來（本機沒有值時留空並由回報
列出；本機有值就留著，見 `_keep_local`）；`notified.poke` 重建不出來（急件
去重只有本機有，重建照原樣留著，不洗掉也不多叫醒一次）。重建完在帳本上記
`rebuilt_at`（§3.4 新欄位）。

語意照現行工具：同一個工作 ID 再次讀到時「補發 ack、沿用既有的工單與排程、
不重開工單」——所以補發的 ack 要能沿用重建出來的 `issue`／`schedule`（§1.2
的最後一段；驗收測試在 `tests/unit/test_pmo_rebuild.py`）。

樣板的**回解**只吃 PMO 寄出的信的**已知欄位首行**（`# 收到工作：`／
`# 工作回報：`／`# 收到叫人：`），不是反解析全文；佔位字（「評估排程中」、
「無」）照 `build_ack_body`／`build_report_body` 的寫法回 None。
"""

from __future__ import annotations

import json
import os
from contextlib import nullcontext
import re
import sqlite3
from pathlib import Path
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Mapping

from . import inbox, ledger
from .runtime import Ctx
from .timeutil import iso_utc

__all__ = [
    "CALL_ACK_MARK",
    "PLACEHOLDER_ISSUE",
    "PLACEHOLDER_PR",
    "RebuildReport",
    "collect_call_acks",
    "collect_letters",
    "collect_pmo_letters_on_thread",
    "merge_rebuild",
    "parse_ack_body",
    "parse_call_ack_body",
    "parse_report_body",
    "rebuild",
]

#: 叫人 ack 的第一行（`inbox.build_call_ack_body` 寫出來的樣式）；重建拿它當
#: `angareion log --grep` 的字樣，別的信不吃到。
DRY_RUN_LOCK_TIMEOUT = 10.0

CALL_ACK_MARK = "# 收到叫人："

#: 樣板佔位字（照 `build_ack_body`／`build_report_body` 的寫法）：出現它等於
#: 「這欄沒有值」，重建回 None。
PLACEHOLDER_ISSUE = "評估排程中"
PLACEHOLDER_PR = "無"

CALL_ACK_TITLE_RE = re.compile(rf"^{re.escape(CALL_ACK_MARK)}\s*(\S+)\s*$", re.MULTILINE)
ACK_TITLE_RE = re.compile(r"^# 收到工作：\s*(\S+)\s*$", re.MULTILINE)
REPORT_TITLE_RE = re.compile(r"^# 工作回報：\s*(\S+)\s*$", re.MULTILINE)
ACK_ISSUE_RE = re.compile(r"^- 建立工單：\s*(.*?)\s*$", re.MULTILINE)
ACK_SCHEDULE_RE = re.compile(r"^- 預估安排：\s*(.*?)\s*$", re.MULTILINE)
REPORT_STATUS_RE = re.compile(r"^- 狀態：\s*(.*?)\s*$", re.MULTILINE)
REPORT_ISSUE_RE = re.compile(r"^- 相關工單：\s*(.*?)\s*$", re.MULTILINE)
REPORT_PR_RE = re.compile(r"^- 相關 PR：\s*(.*?)\s*$", re.MULTILINE)


def _ts(text: object) -> datetime | None:
    """ISO 時刻，能拆才比（拆不開的當「不可定序」，規則寫在使用處）。"""
    try:
        parsed = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _order_key(text: str) -> datetime:
    """挑最新／trim 用的可比時刻；拆不開的視為最早（文案無時刻的先放吃不到）。"""
    return _ts(text) or datetime.min.replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------- #
# 樣板回解（PMO 寄出的信 → 帳本欄位；只讀純函式）
# --------------------------------------------------------------------------- #


def _value_of(pattern: re.Pattern, body: str) -> str | None:
    match = pattern.search(body)
    return match.group(1).strip() if match else None


def _opt_field(value: str | None, *placeholders: str) -> str | None:
    """樣板的空值（「無」）與給定的佔位字都當「沒有值」回 None。"""
    if value is None or value == "" or value in (PLACEHOLDER_PR, *placeholders):
        return None
    return value


def parse_ack_body(body: str) -> dict | None:
    """機械 ack 的本文 → 工作 ID、建立工單、預估安排。

    不是 ack 的本文回 None。工單是佔位字（「評估排程中」）時回 None，照正路
    `process_messages` 寫進帳本的 `issue: None`；安排不在兩個合法值內的丟掉
    （樣板保證是其中之一，這裡只是不把壞值當真）。
    """
    match = ACK_TITLE_RE.search(body)
    if not match:
        return None
    schedule = _value_of(ACK_SCHEDULE_RE, body)
    return {
        "work_id": match.group(1),
        "issue": _opt_field(_value_of(ACK_ISSUE_RE, body), PLACEHOLDER_ISSUE),
        "schedule": schedule if schedule in inbox.VALID_SCHEDULES else None,
    }


def parse_report_body(body: str) -> dict | None:
    """工作回報的本文 → 工作 ID、狀態、相關工單、相關 PR。

    狀態不是回報樣板的合法值時丟掉（無法確信）；工單與 PR 是「無」回 None。
    """
    match = REPORT_TITLE_RE.search(body)
    if not match:
        return None
    status = _value_of(REPORT_STATUS_RE, body)
    return {
        "work_id": match.group(1),
        "status": status if status in inbox.REPORT_STATUS_MAP.values() else None,
        "issue": _opt_field(_value_of(REPORT_ISSUE_RE, body)),
        "pr": _opt_field(_value_of(REPORT_PR_RE, body)),
    }


def parse_call_ack_body(body: str) -> str | None:
    """叫人機械 ack 的本文 → 被叫那則信的 id（`notified.call` 的 key）。"""
    match = CALL_ACK_TITLE_RE.search(body)
    return match.group(1) if match else None


# --------------------------------------------------------------------------- #
# 從 log 記錄蒐集（純函式：吃 Message／dict，吐候選欄位）
# --------------------------------------------------------------------------- #


def collect_letters(messages: list, config) -> dict[str, dict]:
    """派工信的候選欄位，以工作 ID 為 key；同一工作 ID 重送留最早收到的。"""
    letters: dict[str, dict] = {}
    for msg in messages:
        data = inbox.as_dict(msg)
        work = inbox.parse_work_message(data, config)
        if work is None or not work.get("valid"):
            continue
        ulid = str(work["id"])
        candidate = {
            "id": ulid,
            "title": str(work["title"]),
            "level": str(work["level"]),
            "sender": str(work["sender"]),
            "channel": str(data.get("channel") or ""),
            "received_at": str(work["received_at"] or ""),
            "spec": str(work.get("spec", "")),
            "notes": str(work.get("notes", "")),
        }
        current = letters.get(ulid)
        if current is None:
            letters[ulid] = candidate
            continue
        new_dt, cur_dt = _ts(candidate["received_at"]), _ts(current["received_at"])
        if new_dt is not None and cur_dt is not None and new_dt < cur_dt:
            letters[ulid] = candidate
    return letters


def _keep_latest(entries: list[tuple[str, dict]]) -> dict | None:
    """時刻最新的一份（拆不開時刻的當最早；同時刻後到的贏，log 是照時間序）。"""
    if not entries:
        return None
    best = entries[0]
    for candidate in entries[1:]:
        if _order_key(candidate[0]) >= _order_key(best[0]):
            best = candidate
    return dict(best[1])


def collect_pmo_letters_on_thread(
    messages: list, pmo_identity: str, work_id: str
) -> tuple[dict | None, dict | None]:
    """一個工作的 thread 裡，PMO 的機械 ack 與回報（各留時刻最新的）。

    回的 ack 帶 `ack_at`（那封信的 `received_at`）：現行工具的 `ack_at` 就是
    發 ack 當下。首行工作 ID 與要重建的工作不符的信不吃——log 的 `--thread`
    之外多一道保險，假物件不過濾參數時也守得住。
    """
    acks: list[tuple[str, dict]] = []
    reports: list[tuple[str, dict]] = []
    for msg in messages:
        data = inbox.as_dict(msg)
        if str(data.get("from") or "") != pmo_identity:
            continue
        body = str(data.get("content") or "")
        when = str(data.get("received_at") or "")
        ack = parse_ack_body(body)
        if ack is not None and ack["work_id"] == work_id:
            acks.append((when, dict(ack, ack_at=when or None)))
            continue
        report = parse_report_body(body)
        if report is not None and report["work_id"] == work_id:
            reports.append(
                (when, dict(report, reported_at=when or None))
            )
    return _keep_latest(acks), _keep_latest(reports)


def collect_call_acks(messages: list, pmo_identity: str) -> dict[str, str]:
    """PMO 寄出的叫人 ack → `{來信 id: ack 時刻}`（`notified.call` 的重建源）。

    依據 §1.2：叫人 ack 的 `in_reply_to` 是被叫的來信 id。`in_reply_to` 缺了
    才退回首行那個 id（正路一定兩個都有）；都沒有的吃不下，留給下輪重 ack
    （去重帳少一筆的後果是多 ack 一次，不丟東西）。
    """
    calls: dict[str, str] = {}
    for msg in messages:
        data = inbox.as_dict(msg)
        if str(data.get("from") or "") != pmo_identity:
            continue
        body = str(data.get("content") or "")
        ref = str(data.get("in_reply_to") or "") or (parse_call_ack_body(body) or "")
        if not ref:
            continue
        when = str(data.get("received_at") or "")
        if ref not in calls or _order_key(when) >= _order_key(calls[ref]):
            calls[ref] = when
    return calls


# --------------------------------------------------------------------------- #
# 併帳（在帳本鎖內做；純函式：吃已驗過的帳本狀態 dict）
# --------------------------------------------------------------------------- #


#: 只能由 log 重建的欄位：log 回 None 代表「這次查不到」，不是「值沒了」。
#: `team` 也在這裡：§1.2 說它重建不出來，本機的值就是唯一的來源。
_LOG_ITEM_FIELDS = ("ack_at", "schedule", "issue", "status", "reported_at", "pr", "team")


def _newest_issue(ack: Mapping | None, report: Mapping | None) -> str | None:
    """`issue` 取 ack 與回報之中**較新那封**的值（`ack_at`／`reported_at`）。

    只有一封有值就用那一封（樣板的「評估排程中」／「無」已是 None）；同時刻
    （含兩封都缺時刻）以回報為準——回報是結果，工單欄以結果為準。
    """
    candidates: list[tuple[str, str]] = []
    if ack is not None and ack.get("issue") is not None:
        candidates.append((str(ack.get("ack_at") or ""), str(ack["issue"])))
    if report is not None and report.get("issue") is not None:
        candidates.append((str(report.get("reported_at") or ""), str(report["issue"])))
    if not candidates:
        return None
    best = candidates[0]
    for candidate in candidates[1:]:
        if _order_key(candidate[0]) >= _order_key(best[0]):
            best = candidate
    return best[1]


def _item_of(letter: Mapping, ack: Mapping | None, report: Mapping | None) -> dict:
    """重建出來的一筆項目（欄位照 §3.4；`team` 一律空，§1.2）。

    log 沒說的欄位留 None：更新既有項目時它代表「這次查不到，別洗掉本機的
    值」（`_keep_local`）；新增的項目再由 `merge_rebuild` 補 `status` 的預設值。
    `issue` 是例外：它取 ack 與回報之中較新那封的值（`_newest_issue`）。
    """
    ack_at = ack["ack_at"] if ack else None
    schedule = ack["schedule"] if ack else None
    issue = _newest_issue(ack, report)
    status, reported_at, pr = None, None, None
    if report is not None:
        status = report["status"]
        reported_at = report["reported_at"]
        pr = report["pr"]
    return {
        "id": letter["id"],
        "title": letter["title"],
        "level": letter["level"],
        "sender": letter["sender"],
        "channel": letter["channel"],
        "received_at": letter["received_at"],
        "ack_at": ack_at,
        "schedule": schedule,
        "issue": issue,
        "status": status,
        "reported_at": reported_at,
        "pr": pr,
        # §1.2：team 重建不出來（回報樣板沒有這一欄）——留空，由回報列出。
        "team": None,
        "spec": letter.get("spec", ""),
        "notes": letter.get("notes", ""),
    }


def _keep_local(existing: Mapping, rebuilt: Mapping) -> dict:
    """更新既有項目：log 回 None 的欄位保留既有的值，只覆寫 log 有值的欄位。

    後端的 log 有 limit，也可能根本沒有那封信（§1.2：過去沒帶 `in_reply_to`
    的舊 ack 重建不出來）。整筆重造會把本機的工單與排程洗成 None、狀態退回
    `scheduled`，下一輪 read 同一張工作就會補發 ack 並可能重開工單。`team`
    也走同一條規則：log 根本沒有這一欄（§1.2、D-17），本機的值是唯一來源。
    """
    merged = dict(rebuilt)
    for field in _LOG_ITEM_FIELDS:
        if merged[field] is None:
            merged[field] = existing.get(field)
    return merged


def _trim_calls(call_acks: Mapping[str, str]) -> dict[str, str]:
    """重建出的叫人去重帳，只留最近 `NOTIFIED_MAX` 筆（照 `mark_notified` 的帳）。"""
    ordered = sorted(call_acks.items(), key=lambda entry: (_order_key(entry[1]), entry[0]))
    kept = ordered[-inbox.NOTIFIED_MAX :] if len(ordered) > inbox.NOTIFIED_MAX else ordered
    return {ref: when for ref, when in kept}


def merge_rebuild(
    state: dict,
    letters: Mapping[str, Mapping],
    acks: Mapping[str, Mapping | None],
    reports: Mapping[str, Mapping | None],
    call_acks: Mapping[str, str],
    now: datetime,
) -> RebuildReport:
    """把重建結果**併**進帳本狀態（就地改 `state`）。

    一條規則：**log 沒說的一律保留本機的值**。「刪掉帳本 → rebuild」當然是
    整本重來；不刪檔時，帳本裡 log 沒涵蓋到的既有項目留著（後端的 log 有
    limit，沒看到的項目當還在快取裡）。同一條規則落到欄位與去重帳：

    - 項目欄位：log 回 None 的欄位（issue／schedule／ack_at／status／
      reported_at／pr／team）留舊值，只覆寫 log 有值的那幾個——否則查不到舊
      ack 的項目會被洗回 `scheduled`，下一輪 read 就補發 ack、可能重開工單。
    - `notified.call`：一律「既有 ∪ 重建」再修剪。log 只回一部分（`--since`
      窗口、後端 limit）時，窗口外的既有紀錄留著，否則重建會讓 PMO 對早就
      ack 過的叫人再 ack 一次。
    - `notified.poke`：急件去重沒有寄信、重建不出來（§1.2），照原樣留著；
      洗掉只會讓同一則急件被多叫醒一次。
    """
    items: dict = state["items"]
    added: list[str] = []
    updated: list[str] = []
    for ulid, letter in letters.items():
        rebuilt = _item_of(letter, acks.get(ulid), reports.get(ulid))
        if ulid in items:
            updated.append(ulid)
            items[ulid] = _keep_local(items[ulid], rebuilt)
        else:
            added.append(ulid)
            if rebuilt["status"] is None:  # 沒回報的新工作＝已收件排程中（照正路）
                rebuilt["status"] = "scheduled"
            items[ulid] = rebuilt
    # §1.2：team 重建不出來。結果裡 team 還是空的才列出來（本機有值的已被
    # `_keep_local` 留著，那些沒有東西要補）。
    team_blank = [ulid for ulid in letters if not items[ulid].get("team")]

    notified = ledger.normalize_state(state)["notified"]
    merged_calls = dict(notified.get("call") or {})
    merged_calls.update(_trim_calls(call_acks))
    notified["call"] = _trim_calls(merged_calls)
    # §1.2：急件叫醒去重沒有寄信、重建不出來——保留本機的紀錄，只反映筆數。
    poke_kept = len(notified.get("poke") or {})
    state["rebuilt_at"] = iso_utc(now)
    return RebuildReport(
        added=added,
        updated=updated,
        team_blank=team_blank,
        call_notified=len(notified["call"]),
        poke_kept=poke_kept,
    )


@dataclass(frozen=True)
class RebuildReport:
    """一次重建的差異，給指令印出去。"""

    added: list[str]
    updated: list[str]
    team_blank: list[str]
    call_notified: int
    poke_kept: int
    local_incomplete: bool = True


# --------------------------------------------------------------------------- #
# 指令本體（經 Angareion 埠；不動帳本以外的狀態）
# --------------------------------------------------------------------------- #


def rebuild(ctx: Ctx, since: str | None = None, dry_run: bool = False) -> RebuildReport:
    """Serialize rebuild with readers; do not move a cursor or send a message."""
    from ._lock import LockTimeout, path_lock
    from .errors import PMOError, SchemaError
    from .receive_round import guarded_round
    try:
        if not dry_run:
            return guarded_round(ctx, lambda: _rebuild_locked(ctx, since, False))
        # J-661-7: no existing round-lock inode means no reader has run;
        # inspect without creating it. Existing locks are opened without
        # O_CREAT, validated and held for the entire dry-run.
        from .round import precheck
        from .runtime import assert_pmo_identity
        assert_pmo_identity(ctx.config)
        precheck(ctx)
        lock = ctx.state_dir / 'receive-round.lock'
        try:
            os.lstat(lock)
        except FileNotFoundError:
            return _rebuild_locked(ctx, since, True)
        with path_lock(lock, timeout=DRY_RUN_LOCK_TIMEOUT, existing_only=True, secure=True):
            return _rebuild_locked(ctx, since, True)
    except (OSError, sqlite3.Error, LockTimeout) as error:
        raise SchemaError(f'重建本機資料失敗：{type(error).__name__}') from error
    except ValueError as error:
        if isinstance(error, PMOError):
            raise
        raise SchemaError('重建本機資料格式不合法') from error


def _local_records(ctx: Ctx, since: str | None, *, dry_run: bool) -> tuple[list[dict], dict[str, str], set[str], set[str]]:
    """Collect retained bodies without marking the spool or advancing the queue."""
    from . import spool_reader
    records = []
    confirmed = {}
    conflicts = set()
    direct_ids = set()
    path = ctx.state_dir / 'receive-queue.sqlite'
    if path.exists():
        db = sqlite3.connect(path.absolute().as_uri() + '?mode=ro', uri=True)
        try:
            row = db.execute("SELECT value FROM metadata WHERE key='identity'").fetchone()
            if row is None or row[0] != ctx.config.pmo_identity:
                raise ValueError('receive queue identity mismatch')
            conflicts = {row[0] for row in db.execute('SELECT id FROM messages WHERE conflict != 0')}
            for source, body, observed in db.execute("""SELECT e.source,e.body,e.observed_at FROM evidence e
                JOIN messages m ON m.id=e.id WHERE m.conflict=0 ORDER BY e.rowid"""):
                message = json.loads(body)
                if source == 'local':
                    message['received_at'] = observed
                    direct_ids.add(str(message['id']))
                if not since or not _ts(since) or not _ts(message.get('received_at')) or _ts(message['received_at']) >= _ts(since):
                    records.append(message)
            for mid, raw in db.execute("SELECT id,data FROM stages WHERE stage='ack' AND status='sent'"):
                detail = json.loads(raw) if raw else {}
                if detail.get('outgoing_id'):
                    confirmed[mid] = str(detail.get('at') or '')
        finally:
            db.close()
    root = spool_reader.spool_root()
    if root is not None:
        base = Path(root) / ctx.config.pmo_identity
        if base.exists() or base.is_symlink():
            reader = spool_reader.Reader(str(root), ctx.config.pmo_identity)
            try:
                lock = base / spool_reader.READ_LOCK
                use_lock = not dry_run or os.path.lexists(lock)
                context = reader.open_lock(blocking=True, timeout=1.0, existing_only=dry_run) if use_lock else nullcontext()
                with context:
                    state = reader.load_state()
                    messages, _bad = reader.scan(state)
                    records.extend(message for message in messages if message['id'] not in conflicts)
                    direct_ids.update(message['id'] for message in messages if message['id'] not in conflicts)
            except (spool_reader.SpoolError, OSError):
                pass  # The public report always warns that local history may be incomplete.
    return records, confirmed, conflicts, direct_ids


def _rebuild_locked(ctx: Ctx, since: str | None, dry_run: bool) -> RebuildReport:
    """收件帳本重建：先驗帳本 → 列舉 → 每個工作一個 thread → 叫人帳 → 併帳。

    `--since` 遞給每一次 log（後端做時間下界，§3.3 的 log 合約）；`dry_run`
    只算不寫。log 讀不到／輸出不合格式時 `PortError` 往上丟、帳本壞掉
    `SchemaError` 往上丟（設計 §3.2 的 exit 2，由 cli 的收尾對應）。
    """
    ledger.load_state(ctx.state_dir)  # 先驗帳本：壞了在打 log 之前就擋（exit 2）

    letters = collect_letters(
        ctx.deps.angareion.log(
            channel=ctx.config.dispatch_channel, to=ctx.config.pmo_identity, since=since
        ),
        ctx.config,
    )
    local_records, confirmed, conflicts, direct_ids = _local_records(ctx, since, dry_run=dry_run)
    letters = {mid: letter for mid, letter in letters.items() if mid not in conflicts}
    local_letters = collect_letters(local_records, ctx.config)
    for mid, letter in local_letters.items():
        letters.setdefault(mid, letter)
    call_acks = collect_call_acks(
        ctx.deps.angareion.log(
            sender=ctx.config.pmo_identity, grep=CALL_ACK_MARK, since=since
        ),
        ctx.config.pmo_identity,
    )

    call_acks = {mid: when for mid, when in call_acks.items() if mid not in conflicts}

    acks: dict[str, Mapping | None] = {}
    reports: dict[str, Mapping | None] = {}
    for ulid in letters:
        ack, report = collect_pmo_letters_on_thread(
            ctx.deps.angareion.log(sender=ctx.config.pmo_identity, thread=ulid, since=since),
            ctx.config.pmo_identity,
            ulid,
        )
        if ack is None and ulid in confirmed:
            ack = {'ack_at': confirmed[ulid] or None, 'schedule': None, 'issue': None}
        acks[ulid] = ack
        reports[ulid] = report

    for message in local_records:
        mid = str(message.get('id') or '')
        if mid in confirmed and mid not in letters and inbox.is_call(message, ctx.config) and inbox.is_secretary(message, ctx.config):
            call_acks.setdefault(mid, confirmed[mid])
    now = ctx.deps.now()
    lock = nullcontext() if dry_run else ledger.state_lock(ctx.state_dir)
    with lock:
        state = ledger.load_state(ctx.state_dir)  # 鎖內重讀，不蓋掉並行的寫入
        # Direct-only records cannot reconstruct later human edits. Keep all
        # existing fields, including unknown extensions, exactly as they were.
        preserved = {mid: dict(state['items'][mid]) for mid in direct_ids if mid in letters and mid in state['items']}
        report = merge_rebuild(state, letters, acks, reports, call_acks, now)
        for mid, existing in preserved.items():
            merged = state['items'][mid]
            if not existing.get('ack_at') and merged.get('ack_at'):
                existing['ack_at'] = merged['ack_at']
            state['items'][mid] = existing
        if not dry_run:
            ledger.save_state(ctx.state_dir, state, now=now)
    return report
