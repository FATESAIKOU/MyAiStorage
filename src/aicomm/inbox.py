"""aicomm inbox: what the `inbox` command does, apart from its command line.

`aicomm.cli` parses the command line and assembles the ports; this module owns what an
inbox does: look at this identity's local spool first, read Angareion when it has to, merge
the two sources and record what was delivered. With `--wait` it watches the local spool
next to today's `angareion wait` child. Standard output and standard error are read when
they are used, so a caller's redirection is honoured; nothing here imports `cli`.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
from dataclasses import dataclass
from typing import Callable, NamedTuple

from aicomm import exit_codes, protocol, spool


@dataclass(frozen=True)
class InboxOptions:
    wait: float | None
    mentioned: bool
    json: bool


@dataclass(frozen=True)
class InboxPorts:
    angareion: Callable[[list[str], str | None], tuple[int, str, str]]
    relay: Callable[[str, str], None]


def run(options: InboxOptions, *, ports: InboxPorts) -> int:
    """The `inbox` command: the local spool first, then Angareion, with or without --wait.

    `cli` has already refused a `--wait` that is not finite and non-negative (a usage error,
    before anything is made). The reader is made here, in the order the CLI made it: a run
    without a usable identity or spool reads Angareion only.
    """
    if options.wait is None:
        reader = _local_reader()
        if reader is not None:
            return _deliver_with_remote(options, reader, ports)
        return _read_remote(options, ports)
    return _inbox_wait(options, _local_reader(), ports)


# The local read side of the spool (#653): where this identity's waiting messages come
# from, and what to say when it cannot be read (publishing is the send path's).
SPOOL_WARN = "aicomm: 本機 spool 不可用（{reason}）；只讀 Angareion。"
SPOOL_READ_STOPPED = "aicomm: {reason}；本機 spool 停止讀取（不當成空的）。"
SPOOL_BAD_FILE = "aicomm: 本機 spool 的信件壞掉、保留不動：{name}"
SPOOL_REMOTE_FAILED_LOCAL_KEPT = "aicomm: 這次沒讀完；上面 {count} 則同機訊息還沒記已讀，下次會再出現。"
SPOOL_LOCAL_FAILED_REMOTE_DELIVERED = "aicomm: 同機收信區沒讀到；上面的遠端訊息照常交付。"
SPOOL_LOCAL_FAILED_INCOMPLETE = "aicomm: 這次沒讀完；同機收信區沒讀到。"
SPOOL_REMOTE_UNREADABLE = "aicomm: 讀不懂 angareion read 的 JSON，遠端輸出無法合併、已原樣轉出。"
# `--json`: stdout must stay one JSON document, so the unmergeable remote text goes to
# stderr instead, after this line (J-653-24).
SPOOL_REMOTE_RAW = "aicomm: 以下是讀不懂的遠端輸出原文："
# `--wait`: the parent looks at the local spool at most this often (design §3; J-653-20).
WAIT_POLL_INTERVAL = 1.0


EMPTY_INBOX_HINT = (
    "aicomm: 沒有新信。若剛被叫醒卻是空的，可能已被同一個身分的其他讀者（例如背景讀信任務）讀走；"
    "先看它的輸出，要補讀用 angareion read --since <時刻>（RFC 3339，例如 2026-10-25T03:00:00Z；不移動游標）。"
    "要補查用 aicomm log（不動游標）。"
)


def _is_empty_read(out: str, as_json: bool) -> bool:
    if not out.strip():
        return True
    if as_json:
        try:
            return json.loads(out) == []
        except (ValueError, RecursionError):  # too deep is unreadable too (#420)
            return False
    return False


class _Batch(NamedTuple):
    """One held lock: the local messages waiting, and the read state they go into."""

    reader: spool.Reader
    read: dict[str, str]
    messages: list[dict]


def _local_identity() -> str | None:
    """The identity, only when it is a legal non-empty address (design §1)."""
    value = os.environ.get("ANGAREION_IDENTITY")
    return value if value and protocol.is_valid_address(value) else None


def _local_reader() -> spool.Reader | None:
    """This identity's local inbox, creating `messages/` and the ready marker last.

    None means "no local path this run": no identity, an unusable override, or a root we
    cannot make or verify. The caller then reads Angareion only.
    """
    identity = _local_identity()
    if identity is None:
        return None
    root = spool.spool_root()
    if root is None:
        if os.environ.get(spool.SPOOL_ENV) is not None:
            sys.stderr.write(SPOOL_WARN.format(reason=f"{spool.SPOOL_ENV} 不是絕對路徑") + "\n")
        return None
    try:
        return spool.ensure_reader(root, identity)
    except (spool.SpoolError, OSError) as e:
        sys.stderr.write(SPOOL_WARN.format(reason=e) + "\n")
        return None


@contextlib.contextmanager
def _local_session(reader: spool.Reader | None, *, blocking: bool):
    """The reader's lock around one local scan/delivery, yielding a `_Batch` or None.

    `blocking=False` is the `--wait` poll: a reader that already holds the lock simply
    costs this round's local look, never the wait's deadline (J-653-20, brief ⑤-2).
    """
    if reader is None:
        yield None, False
        return
    try:
        lock = reader.open_lock(blocking=blocking)
        lock.__enter__()
    except spool.LockBusy:
        yield None, False
        return
    except (spool.SpoolError, OSError) as e:
        sys.stderr.write(SPOOL_READ_STOPPED.format(reason=e) + "\n")
        yield None, True
        return
    try:
        try:
            state = reader.load_state()
            messages, bad = reader.scan(state)
        except spool.SpoolError as e:
            sys.stderr.write(SPOOL_READ_STOPPED.format(reason=e) + "\n")
            yield None, True
            return
        for name in bad:
            sys.stderr.write(SPOOL_BAD_FILE.format(name=name) + "\n")
        for warning in reader.cleanup(state):
            sys.stderr.write(f"aicomm: {warning}\n")
        yield _Batch(reader, state, messages), False
    finally:
        lock.__exit__(None, None, None)


def _json_items(messages: list[dict]) -> list[dict]:
    """The frozen message shape plus `received_at`, in Angareion's JSON layout."""
    return [{**{key: message.get(key) for key in protocol.MESSAGE_KEYS},
             "received_at": message.get("received_at")} for message in messages]


def _emit(messages: list[dict], as_json: bool) -> None:
    """Write the messages in Angareion's two layouts; the caller marks read after this."""
    if as_json:
        body = json.dumps(_json_items(messages), indent=2, ensure_ascii=False) + "\n"
    else:
        body = "".join(protocol.format_message(message) for message in messages)
    sys.stdout.write(body)
    sys.stdout.flush()


def _merge_sources(remote: list[dict], local: list[dict]) -> list[dict]:
    """Both sources as one list: deduplicated by id (the remote copy wins), `(at, id)` order."""
    merged: list[dict] = []
    seen: set[str] = set()
    for message in [*remote, *local]:
        message_id = message.get("id")
        if isinstance(message_id, str) and message_id in seen:
            continue
        if isinstance(message_id, str):
            seen.add(message_id)
        merged.append(message)
    merged.sort(key=protocol.sort_key)
    return merged


def _parse_read_json(text: str) -> list[dict] | None:
    """`angareion read --json`'s array, or None when the output is not one.

    A list holding anything but message objects is not that array either: the caller
    passes the raw output through instead of quietly dropping the odd items (J-653-23).
    """
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, list):
        return None
    if not all(isinstance(item, dict) for item in data):
        return None
    return data


def _read_remote(options: InboxOptions, ports: InboxPorts) -> int:
    """Read Angareion exactly as before (no local reader this run)."""
    read = ["read"] + (["--mentioned"] if options.mentioned else []) + (["--json"] if options.json else [])
    code, out, err = ports.angareion(read, None)
    ports.relay(out, err)
    if code == exit_codes.EXIT_OK and _is_empty_read(out, options.json):
        sys.stderr.write(EMPTY_INBOX_HINT + "\n")
    return code


def _finish_delivery(local_failed: bool, has_messages: bool) -> int:
    """Emit the end-of-read stderr notice and return the exit code (#1100)."""
    if local_failed:
        sys.stderr.write((SPOOL_LOCAL_FAILED_REMOTE_DELIVERED if has_messages
                          else SPOOL_LOCAL_FAILED_INCOMPLETE) + "\n")
        return exit_codes.EXIT_OK if has_messages else exit_codes.EXIT_BACKEND
    if not has_messages:
        sys.stderr.write(EMPTY_INBOX_HINT + "\n")
    return exit_codes.EXIT_OK


def _deliver_with_remote(options: InboxOptions, reader: spool.Reader | None,
                         ports: InboxPorts) -> int:
    """Deliver the local messages together with one Angareion read, merged and ordered.

    The network read happens **outside** the spool lock (design §2: the lock never covers
    a network call); the local set is read again under the lock afterwards, so a message
    another reader delivered meanwhile is not delivered twice.
    """
    code, out, err = ports.angareion(
        ["read"] + (["--mentioned"] if options.mentioned else []) + ["--json"], None)
    remote = _parse_read_json(out) if code == exit_codes.EXIT_OK else None
    with _local_session(reader, blocking=True) as (batch, local_failed):
        local = batch.messages if batch is not None else []
        if code != exit_codes.EXIT_OK:
            # The remote read failed: show local messages without marking read, relay remote
            # stdout/stderr, and keep the remote error's exit code (#1100).
            if local:
                _emit(local, options.json)
                if options.json:
                    ports.relay("", err)
                    if out:
                        sys.stderr.write(out if out.endswith("\n") else out + "\n")
                else:
                    ports.relay(out, err)
                sys.stderr.write(SPOOL_REMOTE_FAILED_LOCAL_KEPT.format(count=len(local)) + "\n")
            else:
                ports.relay(out, err)
            return code
        if err:
            # A successful read can still carry a warning from Angareion; show it too.
            sys.stderr.write(err)
        if not local and options.json:
            # `--json` with no local mail: pass remote output through verbatim (#420, #1100).
            ports.relay(out, "")
            return _finish_delivery(local_failed, not _is_empty_read(out, True))
        if remote is None and not local and not out.strip():
            remote = []
        if remote is None:
            # `angareion read` already moved its cursor, so whatever it printed is the only
            # copy of the remote mail left: emit it verbatim (to stderr under `--json`).
            sys.stderr.write(SPOOL_REMOTE_UNREADABLE + "\n")
            if local_failed:
                sys.stderr.write(SPOOL_LOCAL_FAILED_REMOTE_DELIVERED + "\n")
            if options.json:
                _emit_locals(batch, options)
                if out:
                    sys.stderr.write(SPOOL_REMOTE_RAW + "\n")
                    sys.stderr.write(out if out.endswith("\n") else out + "\n")
                return exit_codes.EXIT_OK
            if local:
                _emit_locals(batch, options)
            if out:
                sys.stdout.write(out)
                sys.stdout.flush()
            return exit_codes.EXIT_OK
        merged = _merge_sources(remote, local)
        _emit(merged, options.json)
        if local:
            _mark(batch)
        return _finish_delivery(local_failed, bool(merged))


def _emit_locals(batch: _Batch, options: InboxOptions) -> None:
    _emit(batch.messages, options.json)
    _mark(batch)


def _mark(batch: _Batch) -> None:
    """Record the local ids just flushed; a failed record only means a possible replay."""
    try:
        batch.reader.mark_delivered(batch.read, [message["id"] for message in batch.messages])
    except (spool.SpoolError, OSError) as e:
        sys.stderr.write(f"aicomm: 本機已讀狀態沒寫成（下次可能重播）：{e}\n")


def _wait_command(options: InboxOptions) -> list[str]:
    """Today's `angareion wait` invocation, unchanged (`--json` never goes to `wait`)."""
    return (["wait"] + (["--mentioned"] if options.mentioned else [])
            + ["--timeout", f"{options.wait:g}"])


def _spawn_wait(options: InboxOptions) -> subprocess.Popen | None:
    try:
        return subprocess.Popen(["angareion", *_wait_command(options)],
                                stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8")
    except OSError as e:
        sys.stderr.write(f"aicomm: 無法執行 angareion：{e}\n")
        return None


class _WaitInterrupted(Exception):
    """A SIGTERM/SIGINT that arrived while the wait child was running."""

    def __init__(self, signum: int) -> None:
        super().__init__(f"signal {signum}")
        self.signum = signum


@contextlib.contextmanager
def _signal_guard(child: subprocess.Popen):
    """Reap the child on SIGTERM/SIGINT, then die by the same signal (not exit 0).

    The parent may be killed with SIGKILL, which cannot be caught: the child then ends on
    its own `--timeout`, about five seconds later at the latest (its last network check's
    budget) - an inference, not measured (design §3; brief N3/N4).
    """
    previous: dict[int, object] = {}

    def handler(signum: int, frame) -> None:
        raise _WaitInterrupted(signum)

    try:
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                previous[sig] = signal.getsignal(sig)
                signal.signal(sig, handler)
            except (ValueError, OSError, TypeError):
                previous.pop(sig, None)
        yield
    except _WaitInterrupted as interrupted:
        _terminate(child)
        for sig in previous:
            try:
                signal.signal(sig, signal.SIG_DFL)
            except (ValueError, OSError, TypeError):
                pass
        os.kill(os.getpid(), interrupted.signum)
        raise
    finally:
        for sig, old in previous.items():
            try:
                signal.signal(sig, old)
            except (ValueError, OSError, TypeError):
                pass


def _terminate(child: subprocess.Popen) -> None:
    """Stop and reap the wait child: our own pid handle, never a name lookup."""
    if child.poll() is None:
        try:
            child.terminate()
        except OSError:
            pass
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                child.kill()
            except OSError:
                pass
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
    try:
        child.communicate(timeout=5)
    except (subprocess.TimeoutExpired, ValueError, OSError):
        pass


def _deliver_local_if_any(options: InboxOptions, reader: spool.Reader) -> bool:
    """One non-blocking local look inside the wait loop; True when it delivered something."""
    with _local_session(reader, blocking=False) as (batch, _failed):
        if batch is None or not batch.messages:
            return False
        _emit_locals(batch, options)
        return True


def _inbox_wait(options: InboxOptions, reader: spool.Reader | None, ports: InboxPorts) -> int:
    """Wait for either source: today's `angareion wait` child, plus the local spool."""
    child = _spawn_wait(options)
    if child is None:
        return exit_codes.EXIT_BACKEND
    if reader is None:
        with _signal_guard(child):
            try:
                out, err = child.communicate()
            finally:
                _terminate(child)  # a write failure or any other error still reaps our child
        ports.relay(out, err)
        if child.returncode != exit_codes.EXIT_OK:
            return child.returncode
        return _inbox_read_after_wait(options, None, ports)

    with _signal_guard(child):
        try:
            # Every round looks at the local spool first and at the child second; the first
            # round is the initial look the design asks for (design §3).
            while True:
                if _deliver_local_if_any(options, reader):  # local first ...
                    return exit_codes.EXIT_OK
                try:  # ... then the child, waiting at most one poll interval for it
                    child.wait(timeout=WAIT_POLL_INTERVAL)
                    break
                except subprocess.TimeoutExpired:
                    continue
            # The child ended with any code: one last local look comes first (brief ⑤-1).
            if _deliver_local_if_any(options, reader):
                return exit_codes.EXIT_OK
            out, err = child.communicate()
        finally:
            # Whatever leaves the loop - a delivered local message, a BrokenPipeError from
            # printing it, any other exception - our own child is stopped and reaped here
            # (J-653-22; only the pid we spawned, never a name lookup).
            _terminate(child)
    ports.relay(out, err)
    if child.returncode != exit_codes.EXIT_OK:  # 3 = timeout, 2 or other = the child's own answer
        return child.returncode
    return _inbox_read_after_wait(options, reader, ports)


def _inbox_read_after_wait(options: InboxOptions, reader: spool.Reader | None,
                           ports: InboxPorts) -> int:
    """The read half of `inbox --wait`: both sources, exactly as a plain `inbox`."""
    if reader is not None:
        return _deliver_with_remote(options, reader, ports)
    return _read_remote(options, ports)
