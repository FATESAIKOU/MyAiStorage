"""#744 PR-D: `agora outbox status [--json]` - one snapshot of what waits in the outbox and why, without
touching the network, a lock or a single file (design `744-backoff-status.md`, C-42 ～ C-52, D-a ～ D-g).

It only reads and joins what other modules already keep: the outbox directory names (`store.outbox_folders`,
the read-only twin of `waiting_ulids`), `publish-results.jsonl` (#729, `publish_results.read_new`),
`outbox-errors.json` (`outbox_errors`), the back-off window (`backoff`), the lease owner and `/proc/locks`.
It never imports `store.Drive`, never syncs, never starts or probes the uploader with a lock, and never
repairs. A value it cannot know is `null` / `unknown` and the `sources` say why; that is not an error and
not "all is well".
"""

from __future__ import annotations

import calendar
import datetime as dt
import json
import math
import os
import re
import sys
import time
from pathlib import Path
from typing import Callable

from agora import background, backoff, deadline, lease, outbox_errors, publish_results, store
from agora.errors import InputError
from agora.exit_codes import EXIT_ERROR, EXIT_INPUT

JSON_VERSION = 1                     # C-46: fields are only ever added at the end of an object; a rename or removal bumps it
STALE_SECONDS_ENV = "AGORA_OUTBOX_STALE_SECONDS"
STALE_SECONDS_DEFAULT = 3600
STAGES = ("staged", "uploading", "retry-wait", "lease-refused", "owner-mismatch", "unknown")
KINDS = ("deadline", "rate-limited", "offline", "lease-conflict", "lease-unverified", "other")
USAGE = "[agora] 用法：agora outbox status [--json]"
LOCK_FILE = "upload.lock"
PROC_LOCKS = "/proc/locks"
_REFUSED_KIND = {"occupied": "lease-conflict", "lost": "lease-conflict", "stale-base": "lease-conflict",
                 "unverified": "lease-unverified"}
# `<n>: [-> ]FLOCK ADVISORY WRITE <pid> <major hex>:<minor hex>:<inode> <start> <end>`; `->` marks a waiter, not a holder
_LOCK_LINE = re.compile(r"^\s*\d+:\s+(?P<waiter>->\s+)?(?P<kind>[A-Z]+)\s+\S+\s+\S+\s+\d+\s+"
                        r"(?P<maj>[0-9a-fA-F]+):(?P<min>[0-9a-fA-F]+):(?P<ino>\d+)\s")
_STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_STAMP = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")


def _past(t: float) -> str | None:
    """A moment that has happened, to the second it fell in (a window still to come is `backoff.utc_stamp`);
    None when it is not a time that can be printed."""
    try:
        return dt.datetime.fromtimestamp(math.floor(t), dt.timezone.utc).strftime(_STAMP_FORMAT)
    except (OverflowError, ValueError, OSError):
        return None


def _epoch(stamp: str) -> float | None:
    """Seconds since the epoch of a `YYYY-MM-DDTHH:MM:SSZ` stamp; None when no such moment exists (`2026-02-30`,
    or a leap-second second 60 / 61, which `time.strptime` lets through)."""
    if not isinstance(stamp, str) or _STAMP.match(stamp) is None or int(stamp[17:19]) >= 60:
        return None
    try:
        return float(calendar.timegm(time.strptime(stamp, _STAMP_FORMAT)))
    except (ValueError, OverflowError):
        return None


def read_proc_locks() -> str | None:
    """`/proc/locks` as text, or None when it cannot be read (C-48)."""
    try:
        with open(PROC_LOCKS, "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError:
        return None


def _probe_lock(paths, proc_locks: Callable[[], str | None]) -> tuple[str, str]:
    """`(lock_holder, lock_probe)`: who holds `upload.lock`, found without taking it (C-48).

    `alive`: a `FLOCK` line of `/proc/locks` names the lock file's device and inode. `none`: the file is not
    there, or `/proc/locks` has no such line. `unknown`: `/proc/locks` or the file cannot be read, or the text
    is not a lock table. Whether a holder in another pid namespace shows up here is not verified (U-D2)."""
    try:
        st = os.stat(paths.state / LOCK_FILE)
    except (FileNotFoundError, NotADirectoryError):
        return "none", "ok"
    except OSError:
        return "unknown", "unavailable"
    try:
        text = proc_locks()
    except (OSError, ValueError):                         # an injected reader that cannot read is the same as no /proc/locks
        text = None
    if text is None:
        return "unknown", "unavailable"
    want = (os.major(st.st_dev), os.minor(st.st_dev), st.st_ino)
    parsed = holds = 0
    for line in text.splitlines():
        found = _LOCK_LINE.match(line)
        if found is None:
            continue
        parsed += 1
        if found["kind"] == "FLOCK" and not found["waiter"] \
                and (int(found["maj"], 16), int(found["min"], 16), int(found["ino"])) == want:
            holds += 1
    if parsed == 0 and text.strip():
        return "unknown", "unavailable"                   # something, but not a lock table
    return ("alive" if holds else "none"), "ok"


def _form(folder: Path) -> str:
    name = folder.name
    if name.startswith(".tmp-"):
        return "partial"
    return "set-aside" if name.startswith((".old-", ".done-")) else "outbox"


def _results(paths) -> tuple[str, dict[str, dict]]:
    """`(status, {id: its last row})` of `publish-results.jsonl`; a `lost` read says nothing (C-44 (2))."""
    state = paths.state
    if not any(os.path.exists(state / name) for name in (publish_results.RESULTS_FILE, publish_results.ROLLED_FILE)):
        return "missing", {}
    try:
        rows, _, lost = publish_results.read_new(state, None)
    except OSError:
        return "unreadable", {}
    return ("unreadable", {}) if lost else ("ok", publish_results.latest(rows))


def _last_error(ulid: str, row: dict | None, errors: dict[str, dict]) -> dict | None:
    """C-44 (5): the last row says it when a lease refused it; otherwise the upload path's record, if not older."""
    row_ts = row.get("ts") if row else None
    if row and row.get("result") == "refused" and row.get("code") in _REFUSED_KIND and _is_stamp(row_ts):
        return {"kind": _REFUSED_KIND[row["code"]], "at": row_ts}
    found = errors.get(ulid)
    if found is None:
        return None
    row_at = _epoch(row_ts) if row else None
    if row_at is not None and found["at"] < row_at:
        return None                                        # an attempt after it said nothing went wrong: it is old
    at = _past(found["at"])
    return None if at is None else {"kind": found["kind"], "at": at}


def _is_stamp(value: object) -> bool:
    return isinstance(value, str) and _epoch(value) is not None


def _number(value: float) -> float | int:
    return int(value) if value == int(value) else value


def stale_threshold(environ=os.environ) -> int:
    """Positive integer seconds from `AGORA_OUTBOX_STALE_SECONDS`, or 3600 for missing/invalid values."""
    raw = environ.get(STALE_SECONDS_ENV)
    if raw is None or re.fullmatch(r"[0-9]+", raw) is None:
        return STALE_SECONDS_DEFAULT
    try:
        val = int(raw)
    except ValueError:
        return STALE_SECONDS_DEFAULT
    return val if val > 0 else STALE_SECONDS_DEFAULT


def stale_alert(folders: dict[str, Path], *, now: float, threshold: int) -> dict | None:
    """Return alert metadata when the oldest waiting outbox entry exceeds `threshold` seconds."""
    oldest_ulid: str | None = None
    oldest_since: float | None = None
    for ulid, folder in folders.items():
        since = store.outbox_since(folder)
        if since is None:
            continue
        if oldest_since is None or since < oldest_since or (since == oldest_since and ulid < (oldest_ulid or "")):
            oldest_since = since
            oldest_ulid = ulid
    if oldest_ulid is None or oldest_since is None:
        return None
    age = now - oldest_since
    if not (age > threshold):
        return None
    return {
        "oldest_id": f"agora:{oldest_ulid}",
        "age_seconds": int(age),
        "threshold_seconds": threshold,
        "count": len(folders),
    }


def format_stale_marker(alert: dict) -> str:
    return (
        f"agora-outbox-stale count={alert['count']} oldest_id={alert['oldest_id']} "
        f"age_seconds={alert['age_seconds']} threshold_seconds={alert['threshold_seconds']}"
    )


def format_stale_text(alert: dict) -> str:
    return (
        f"[agora] 告警：outbox 最舊一筆（{alert['oldest_id']}）已積壓 {alert['age_seconds']} 秒"
        f"（門檻 {alert['threshold_seconds']} 秒，共 {alert['count']} 筆）"
    )


def _config() -> dict:
    """The settings that decide how long a call may take (C-46); a bad variable is `null`, never an error (D-c)."""
    def seconds(name: str, default: float) -> float | int | None:
        try:
            return _number(deadline.from_env(name, default).budget())
        except InputError:                                 # the variable is not legal
            return None
    cfg, bad = backoff.parse_config(os.environ)
    return {"remote_deadline_seconds": seconds(deadline.REMOTE_ENV, deadline.REMOTE_DEFAULT),
            "writeback_sync_deadline_seconds": seconds(deadline.WRITEBACK_SYNC_ENV, deadline.WRITEBACK_SYNC_DEFAULT),
            "backoff_max_seconds": None if backoff.CAP_ENV in bad else _number(cfg.cap)}


class Snapshot(dict):
    """The snapshot, as the plain dict `--json` prints; `window_over` is what the text needs and the JSON does not say:
    the record is valid but `now` is at or past its write timer (the two stamps round up, so they cannot tell)."""

    def __init__(self, data: dict, *, window_over: bool = False):
        super().__init__(data)
        self.window_over = window_over


def snapshot(paths, *, wall: Callable[[], float] = time.time,
             proc_locks: Callable[[], str | None] = read_proc_locks) -> Snapshot:
    """The whole picture (C-44, C-45), read now; the clock and `/proc/locks` are injected."""
    now = wall()
    sources = {}
    try:
        folders = store.outbox_folders(paths)
        sources["outbox"] = "ok"
    except OSError:
        folders, sources["outbox"] = {}, "unreadable"
    sources["publish_results"], rows = _results(paths)
    holder, sources["lock_probe"] = _probe_lock(paths, proc_locks)
    owner = background.uploader_owner(paths) if holder == "alive" else None
    try:
        mine = lease.owner_id()
    except ValueError:
        mine = None
    # the back-off record, once, as it is (C-76): one read of the file and one reading of the clock for everything below
    looked = store.backoff_for(paths).view(now)
    record = looked.record
    sources["rate_state"] = looked.source
    window_open = record is not None and now < record.writes_at          # a write may not go yet (C-45 (4), C-47)
    sources["outbox_errors"], errors = outbox_errors.read(paths.state)
    entries = []
    for ulid in sorted(folders):
        folder = folders[ulid]
        row = rows.get(f"agora:{ulid}")
        form = _form(folder)
        refused = bool(row) and row.get("result") == "refused"
        if holder == "alive":
            stage = "owner-mismatch" if owner and mine and owner != mine else "uploading"
        elif refused:
            stage = "lease-refused"
        elif holder == "none" and window_open:
            stage = "retry-wait"
        else:
            stage = "staged" if holder == "none" and form == "outbox" else "unknown"
        try:
            staged_at = _past(folder.stat().st_mtime)          # inferred: the last time this entry was staged
        except OSError:
            staged_at = None
        row_owner = row.get("owner") if row else None
        entries.append({
            "id": f"agora:{ulid}", "form": form, "stage": stage,
            "owner": row_owner if isinstance(row_owner, str) else None,
            "last_error": _last_error(ulid, row, errors),
            "last_attempt_at": row["ts"] if row and _is_stamp(row.get("ts")) else None,
            "staged_at": staged_at,
            "next_retry_at": backoff.utc_stamp(record.writes_at) if stage == "retry-wait" else None})
    stale = stale_alert(folders, now=now, threshold=stale_threshold(os.environ))
    order = ("outbox", "publish_results", "rate_state", "outbox_errors", "lock_probe")
    return Snapshot({
        "v": JSON_VERSION, "snapshot_at": backoff.utc_stamp(now),
        "uploader": {"lock_holder": holder, "owner": owner},
        "rate_limit": None if record is None else {
            "next_retry_at": backoff.utc_stamp(record.at("read")), "write_not_before": backoff.utc_stamp(record.writes_at),
            "consecutive": record.consecutive, "scope": record.scope},
        "config": _config(), "sources": {k: sources[k] for k in order}, "entries": entries,
        "stale": stale}, window_over=not window_open)


def _word(value: object) -> str:
    """One whitespace-free token for the text form; `-` is null."""
    return (re.sub(r"\s+", "_", str(value)) or "-") if value is not None else "-"


def render_text(snap: Snapshot) -> str:
    """C-47: one fixed shape per line, `-` for null."""
    lines = [f"outbox: {len(snap['entries'])} 筆（快照 {snap['snapshot_at']}，可能已過期）"]
    up = snap["uploader"]
    lines.append(f"上傳器：{up['lock_holder']}" + (f" owner={_word(up['owner'])}" if up["owner"] else ""))
    limit = snap["rate_limit"]
    if limit is not None:
        # the time the next write may go (D-g): the write timer, the same moment as a `retry-wait` entry's `next_retry`
        until, count = limit["write_not_before"], limit["consecutive"]
        if snap.window_over:
            lines.append(f"限流：窗已過（{until}，連續 {count} 次），下次呼叫即可重試")
        else:
            lines.append(f"限流：下次 {until} 連續 {count} 次")
    if snap.get("stale") is not None:
        lines.append(format_stale_text(snap["stale"]))
    for e in snap["entries"]:
        error = e["last_error"]
        lines.append(f"{e['id']} stage={e['stage']} kind={_word(error and error['kind'])} "
                     f"last_attempt={_word(e['last_attempt_at'])} next_retry={_word(e['next_retry_at'])} owner={_word(e['owner'])}")
    return "\n".join(lines) + "\n"


def render_json(snap: dict) -> str:
    """C-46: the object as built (the key order is the contract), UTF-8, one newline at the end."""
    return json.dumps(snap, ensure_ascii=False) + "\n"


def main(argv: list[str]) -> int:
    """`agora outbox status [--json]` (C-42, C-50): the exit code is 0 for any snapshot, 1 for a bad line, 2 for a bug."""
    if argv not in (["status"], ["status", "--json"]):
        print(USAGE, file=sys.stderr)
        return EXIT_INPUT
    try:
        snap = snapshot(store.Paths.from_env(), wall=store.now, proc_locks=read_proc_locks)
        if argv[-1] == "--json":
            from agora import pending_observations
            snap["sources"]["pending"], snap["pending"] = pending_observations.snapshot(store.Paths.from_env())
        text = render_json(snap) if argv[-1] == "--json" else render_text(snap)
    except Exception as e:                                 # noqa: BLE001 - nothing may leak a traceback or a half answer
        print(f"[agora] outbox status 內部錯誤：{type(e).__name__}：{e}", file=sys.stderr)
        return EXIT_ERROR
    sys.stdout.write(text)
    print(f"agora-outbox-status {len(snap['entries'])} entries snapshot_at={snap['snapshot_at']}", file=sys.stderr)
    return 0
