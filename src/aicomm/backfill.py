"""aicomm backfill: put an explicitly named `send --direct` notice into its channel (#701 B2).

A direct notice B1 recorded as `delivered` only says the recipient's sidecar took the poke;
it is not a channel message. This command writes the same public summary into the channel the
notice named, with the `direct=<id>` ref, when an operator names that record explicitly. It
never scans the outbox on its own and never touches a record that is not `delivered`.

At-least-once, never exactly-once: the outbox is the only state, and it is written before the
message leaves and again after the answer. A crash after the claim and before the POST, a
lost answer, or a failed write-back all leave a record that may already be in the channel;
the next run reports it and leaves the decision to a person. `direct=<id>` is a clue for the
recipient, not a de-duplication guarantee (design D10–D13).

The lock is one file per id (`.<id>.lock`) whose inode never changes, flock'ed across
processes: the record itself is published by atomic rename, so locking it would lock a
different inode on every write. The lock file is kept after use (it is tiny and empty).

Nothing here imports `aicomm.cli`: the command line assembles the ports (the `angareion`
runner) and this module owns what a backfill does. Standard output and standard error are
read when they are used.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import sys
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Callable, NamedTuple

from aicomm import direct, exit_codes, protocol

# One lock file per id, a fixed inode beside the record: `<outbox>/.<id>.lock`, 0600.
LOCK_PREFIX = "."
LOCK_SUFFIX = ".lock"
LOCK_MODE = 0o600
# A corrupt record is set aside under this suffix and never deleted (design D12).
BAD_SUFFIX = ".bad"
# The claim is persisted in the record's own `status`; `backfilled` is the completion mark on
# a `delivered` record, not a second state machine (design §7.3 table).
STATUS_CLAIMED = "claimed"
BACKFILLED = "backfilled"
BACKFILL_REASON = "backfill_reason"
# The ref the channel message carries, so a recipient can spot a duplicate (design D13).
REF_NAME = "direct"
# The best-effort look at the channel: at most one `angareion log` per channel per run, and
# only the most recent page (design D11/D12: never assume the search is complete).
QUERY_LIMIT = 100

DONE = "done"
UNKNOWN = "unknown"
MANUAL = "manual"


@dataclass(frozen=True)
class Options:
    """What the command line selected: one outbox and the ids it named."""

    outbox: Path
    ids: tuple[str, ...]


@dataclass(frozen=True)
class Ports:
    """What the CLI hands in; `angareion` returns (exit code or None, stdout, stderr).

    `None` means the command could not be started at all: nothing was sent, which is the one
    failure this module can tell apart from "the answer is unknown".
    """

    angareion: Callable[[list[str]], tuple[int | None, str, str]]


class Outcome(NamedTuple):
    """One id's result: `done`, `unknown` (may have been posted) or `manual` (was not)."""

    kind: str
    message_id: str
    line: str
    done: bool = False


def _done(message_id: str, what: str) -> Outcome:
    return Outcome(DONE, message_id, f"backfill: {message_id} {what}", done=True)


def _unknown(message_id: str, why: str, hint: str | None = None) -> Outcome:
    line = f"backfill: {message_id} unknown - {why}；結果未知，人工核對，勿盲目重送"
    if hint is not None:
        line += f"\nbackfill: {message_id} 查詢：{hint}"
    return Outcome(UNKNOWN, message_id, line)


def _manual(message_id: str, why: str) -> Outcome:
    return Outcome(MANUAL, message_id, f"backfill: {message_id} manual - {why}；未補登，人工處理")


def _error(error: OSError) -> str:
    return error.strerror or str(error)


def _lock_path(outbox: Path, message_id: str) -> Path:
    return outbox / f"{LOCK_PREFIX}{message_id}{LOCK_SUFFIX}"


def _record_path(outbox: Path, message_id: str) -> Path:
    return outbox / f"{message_id}.json"


@contextlib.contextmanager
def _locked(path: Path):
    """Hold the id's fixed-inode lock; the OS releases it when the process dies."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, LOCK_MODE)
    try:
        os.fchmod(fd, LOCK_MODE)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _move_bad(source: Path, target: Path) -> None:
    """The one place a corrupt record is set aside; a seam for the tests."""
    os.replace(source, target)


def _record_problem(record: object, message_id: str) -> str | None:
    """Why this file is not a usable outbox record, or None when it is (design D12)."""
    if not isinstance(record, dict):
        return "不是 JSON 物件"
    if record.get("id") != message_id:
        return "id 與檔名不符"
    status = record.get("status")
    if not isinstance(status, str):
        return "沒有 status"
    if status != direct.STATUS_DELIVERED:
        return None  # not eligible, but nothing about the file itself is broken
    message = record.get("message")
    if not isinstance(message, dict):
        return "沒有 message"
    if not isinstance(message.get("content"), str):
        return "message 沒有 content"
    if not protocol.is_valid_channel(record.get("channel")):
        return "channel 不合法"
    if not protocol.is_valid_address(record.get("to")):
        return "to 不合法"
    return None


def _bad_name(path: Path) -> Path:
    """The first unused `<name>.bad`, then `.bad.1`, `.bad.2` …: old evidence is never lost."""
    target = path.with_name(path.name + BAD_SUFFIX)
    number = 0
    while os.path.lexists(target):
        number += 1
        target = path.with_name(f"{path.name}{BAD_SUFFIX}.{number}")
    return target


def _quarantine(outbox: Path, path: Path, message_id: str, why: str) -> Outcome:
    """Set a corrupt record aside under a free `<name>.bad[.N]`; if that fails, keep it."""
    target = _bad_name(path)
    try:
        _move_bad(path, target)
    except OSError as e:
        return _manual(message_id, f"損毀（{why}）且隔離失敗（{_error(e)}），原檔保留、跳過")
    return _manual(message_id, f"損毀（{why}），已隔離為 {target.name}")


def _read(path: Path) -> object:
    """The record's JSON value; raises `ValueError`/`OSError` for anything unreadable."""
    try:
        return json.loads(path.read_bytes().decode("utf-8"))
    except (UnicodeDecodeError, RecursionError) as e:  # too deep is unreadable too
        raise ValueError(str(e)) from None


def _one(outbox: Path, message_id: str, ports: Ports,
         queries: dict[str, frozenset[str] | None]) -> Outcome:
    """One id: lock, read, claim, POST, write back (design D10–D12)."""
    try:
        with _locked(_lock_path(outbox, message_id)):
            return _under_lock(outbox, message_id, ports, queries)
    except OSError as e:
        return _manual(message_id, f"無法取得鎖（{_error(e)}），未送出")


def _under_lock(outbox: Path, message_id: str, ports: Ports,
                queries: dict[str, frozenset[str] | None]) -> Outcome:
    path = _record_path(outbox, message_id)
    try:
        record = _read(path)
    except FileNotFoundError:
        return _manual(message_id, "outbox 沒有這筆（查無此 id）")
    except OSError as e:
        # A read error (EIO, permissions) says nothing about the file: keep it, report it.
        return _manual(message_id, f"讀不到（{_error(e)}），原檔保留")
    except ValueError:
        return _quarantine(outbox, path, message_id, "讀不懂")
    problem = _record_problem(record, message_id)
    if problem is not None:
        return _quarantine(outbox, path, message_id, problem)
    status = record["status"]
    if status == STATUS_CLAIMED:
        # The claim is on disk but no answer is: the POST may or may not have happened.
        hint = _query(ports, queries, record.get("channel"), message_id)
        return _unknown(message_id, "殘留 claimed（補登中斷或回應遺失）", hint)
    if status != direct.STATUS_DELIVERED:
        return _manual(message_id, f"status={status} 不是 delivered")
    if BACKFILLED in record:
        return _done(message_id, "already（已 backfilled）")
    return _post(outbox, path, record, message_id, ports, queries)


def _post(outbox: Path, path: Path, record: dict, message_id: str, ports: Ports,
          queries: dict[str, frozenset[str] | None]) -> Outcome:
    """Persist the claim, then send once; only a successful answer marks `backfilled`."""
    record = dict(record, status=STATUS_CLAIMED)
    try:
        direct.write_record(outbox, path.name, record)
    except (OSError, RuntimeError) as e:
        return _manual(message_id, f"寫 claim 失敗（{e}），未送出")
    argv = ["send", f"--channel={record['channel']}", f"--to={record['to']}",
            f"--body={record['message']['content']}", f"--ref={REF_NAME}={message_id}"]
    try:
        code, _out, _err = ports.angareion(argv)
    except Exception as e:  # noqa: BLE001 - the call may have posted and then failed
        return _finish_unknown(outbox, path, record, message_id, ports, queries,
                               f"補登呼叫失敗（{type(e).__name__}）")
    if code is None:
        # The command never started, so nothing was sent: put the record back to `delivered`.
        record["status"] = direct.STATUS_DELIVERED
        try:
            direct.write_record(outbox, path.name, record)
        except (OSError, RuntimeError) as e:
            # The claim stays on disk, so the next run reads it as `claimed` and reports
            # unknown; report the same thing now instead of a `manual` that says it is settled.
            hint = _query(ports, queries, record.get("channel"), message_id)
            return _unknown(
                message_id,
                f"angareion 起不來（當次確定沒送出）但寫不回 delivered（{e}），紀錄留在 claimed",
                hint)
        return _manual(message_id, "angareion 起不來，確定沒送出")
    if code != 0:
        return _finish_unknown(outbox, path, record, message_id, ports, queries,
                               f"angareion exit {code}")
    record = dict(record, status=direct.STATUS_DELIVERED, backfilled=protocol.now_iso())
    try:
        direct.write_record(outbox, path.name, record)
    except (OSError, RuntimeError) as e:
        # The message is in the channel and the claim is still on disk: a retry may duplicate.
        hint = _query(ports, queries, record.get("channel"), message_id)
        return _unknown(message_id, f"補寄成功但標記寫不回（{e}）", hint)
    return _done(message_id, "backfilled")


def _finish_unknown(outbox: Path, path: Path, record: dict, message_id: str, ports: Ports,
                    queries: dict[str, frozenset[str] | None], reason: str) -> Outcome:
    """Keep the failed POST as `unknown`; the outbox is the only place that says so."""
    record = dict(record, status=direct.STATUS_UNKNOWN, **{BACKFILL_REASON: reason})
    try:
        direct.write_record(outbox, path.name, record)
    except (OSError, RuntimeError) as e:
        hint = _query(ports, queries, record.get("channel"), message_id)
        return _unknown(message_id, f"{reason}；結果寫不回（留在 claimed，{e}）", hint)
    hint = _query(ports, queries, record.get("channel"), message_id)
    return _unknown(message_id, f"{reason}；可能已補寄", hint)


class _Queries(dict):
    """The per-run channel hints, plus `since`: the lower bound every hint read uses (#1090).

    Without it `log` reads only the last 72 hours, so a message older than that
    would be reported as not found; the bound is one hour before the earliest
    named message (`_hint_since`).
    """

    since: str | None = None


def _hint_since(ids: tuple[str, ...]) -> str | None:
    """One hour before the earliest time a named id encodes; None when no id has a readable time."""
    times = [moment for moment in (protocol.ulid_time(message_id) for message_id in ids) if moment is not None]
    if not times:
        return None
    return (min(times) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _query(ports: Ports, queries: dict[str, frozenset[str] | None],
           channel: object, message_id: str) -> str | None:
    """The best-effort ref hint; never a state change, never a claim that it is complete."""
    if not isinstance(channel, str) or not channel:
        return None
    if channel not in queries:
        queries[channel] = _recent_refs(ports, channel, getattr(queries, "since", None))
    refs = queries[channel]
    if refs is None:
        return "查詢頻道失敗或讀不懂（不代表不存在，仍須人工核對）"
    if message_id in refs:
        return "近期訊息有同一個 direct ref（不代表完整搜尋；仍可能重複，人工核對）"
    return "近期訊息查不到同一個 direct ref（不代表不存在；人工核對）"


def _recent_refs(ports: Ports, channel: str, since: str | None = None) -> frozenset[str] | None:
    """The `direct` refs on the channel's most recent page; None when that cannot be read."""
    scope = [f"--since={since}"] if since is not None else ["--all"]
    try:
        code, out, _err = ports.angareion(
            ["log", f"--channel={channel}", f"--limit={QUERY_LIMIT}", *scope, "--json"])
    except Exception:  # noqa: BLE001 - the hint is best effort; no answer means no hint
        return None
    if code != 0:
        return None
    if not out.strip():
        return frozenset()
    try:
        rows = json.loads(out)
    except (ValueError, RecursionError):
        return None
    if not isinstance(rows, list):
        return None
    refs: set[str] = set()
    for row in rows:
        attachments = row.get("attachments") if isinstance(row, dict) else None
        if not isinstance(attachments, list):
            continue
        for attachment in attachments:
            if (isinstance(attachment, dict) and attachment.get("name") == REF_NAME
                    and isinstance(attachment.get("ref"), str)):
                refs.add(attachment["ref"])
    return frozenset(refs)


def run(options: Options, *, ports: Ports) -> int:
    """Backfill every explicitly named record; returns the exit code (design D10–D13, D15).

    `0` every named record is in its channel (backfilled now or before); `6` at least one
    outcome is unknown (may have been posted - never resend blindly); `7` at least one record
    could not be backfilled without a person (not `delivered`, corrupt, not in the outbox).
    Unknown wins over manual: it is the one that must not be retried by hand either.
    """
    outcomes: list[Outcome] = []
    queries = _Queries()
    queries.since = _hint_since(options.ids)
    for message_id in options.ids:
        outcome = _one(options.outbox, message_id, ports, queries)
        sys.stderr.write(outcome.line + "\n")
        if outcome.done:
            sys.stdout.write(message_id + "\n")
        outcomes.append(outcome)
    sys.stdout.flush()
    if any(outcome.kind == UNKNOWN for outcome in outcomes):
        return exit_codes.EXIT_UNKNOWN
    if any(outcome.kind == MANUAL for outcome in outcomes):
        return exit_codes.EXIT_BACKFILL_MANUAL
    return exit_codes.EXIT_OK
