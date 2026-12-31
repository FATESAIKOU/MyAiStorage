"""Drive storage, the local mirror and the search index (design.md section 4).

Layout on Drive, addressed by folder ID (never by name):

    <root>/sessions/<ULID>/session.md            header + reading version
    <root>/sessions/<ULID>/raw-<md5[:12]>.json   the agent's original export

Writes go through the outbox: raw first, session.md last, then both are
checked against Drive's md5 before the outbox entry is removed. A reader
that finds a session.md whose raw is missing or has another md5 treats the
session as unfinished and skips it.
"""

from __future__ import annotations

import codecs
import contextlib
import errno
import fcntl
import copy
import hashlib
from datetime import datetime, timezone
import json
import math
import re
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml

from agora import backoff, inflight, remote_words, stage_timing
from agora import header as h
from agora.deadline import Deadline
from agora.errors import InputError

# A slow listing should release the uploader lock; copying large raws gets more time.
RCLONE_CALL_TIMEOUT_ENV = "AGORA_RCLONE_CALL_TIMEOUT_SECONDS"
RCLONE_LIST_TIMEOUT = 300.0
RCLONE_COPY_TIMEOUT = 1800.0
#: The rclone commands that move bytes; everything else is a listing or a small call.
RCLONE_COPY_COMMANDS = frozenset({"copy", "copyto", "move", "moveto"})

SYNC_THROTTLE_S = 300
#: #870: a due plain `search` hands its sync to a detached child only while the index is no older than
#: this (seconds, strictly greater means "too old": the first attempt runs in the foreground).
BACKGROUND_MAX_AGE_S = 3600
#: #870: at most one background sync attempt per this many seconds (mtime of <state>/bg-sync-attempt).
BG_SYNC_RETRY_S = 60
#: The words sync's offline line starts with; the interactive mode tells "offline" by them (#491).
OFFLINE_NOTE = "連不上 Drive"
#: #1044 C-7: the one wording of "somebody else on this machine is listing"; `sync_child` reads it
#: back to record why its round did nothing (the busy path returns without a listing).
BUSY_NOTE = "另一個 agora 正在列 Drive"
#: #364: bulk downloads of changed session.md. At or above this many still-needed
#: sessions, one list-style `copy --include "*/session.md"` beats one rclone run that
#: resolves each path (`--files-from --no-traverse`, about 0.64 s a file in the
#: measurement); the staging copy is a fixed cost of a listing plus local md5s, so 10
#: (about 6 s) is where they cross. Only speed depends on it, never the result.
BULK_DOWNLOAD_MIN = 10
#: #835 M-1: up to this many still-needed sessions go into the shadow by one `--files-from`
#: copy of just those names; more (a cold start) keep the list-style copy of the whole tree.
BULK_FILES_FROM_MAX = 2000
#: #1044 C-6: the ceiling of one batch, not its size. `download_many` publishes when it returns,
#: so the size of a batch follows what is left of the deadline (`_bulk_batch_size`); 200 names on
#: the `--files-from` path is about 200 s at `BULK_FILE_SECONDS`, which no 60 s round can finish.
BULK_BATCH_SIZE = 200
#: #1044 C-6: about one second per name on the `--files-from` path (an estimate: the 12-29 Mac
#: recovery measured 1,370 s for 1,345 sessions, about 1.02 s a session). It only decides how many
#: names a batch may carry; it does not promise that every batch finishes inside the budget.
BULK_FILE_SECONDS = 1.0
#: Parallelism of that one list-style run (142 s against 245 s at the default 4).
BULK_TRANSFERS = 16
BULK_CHECKERS = 16
#: Bumped when the index's tables change: the index is a cache of the mirror, so
#: a new shape is rebuilt from the mirror rather than migrated (design, T1 3.1).
INDEX_VERSION = 2
#: What an unfinished session looked like the last time we downloaded it (#119):
#: `{ulid: {session_md5, raw_manifest, raw_fingerprint, legacy}}` (version 2; a version 1
#: file is ignored). Local state, never uploaded.
UNFINISHED_FILE = "unfinished.json"


class StoreError(RuntimeError):
    """Drive or local storage failed in a way the user has to know about.

    `returncode` is the rclone exit status when a run produced one: a caller that
    has to tell「資料夾不存在」(rc=3) from other failures reads it instead of
    parsing the message. It is None for errors that never got a process answer.
    `rclone_returncode` carries the rclone exit status separately on errors that
    report a failed download without setting `returncode`.
    """

    def __init__(self, message: str, *, returncode: int | None = None,
                 rclone_returncode: int | None = None):
        super().__init__(message)
        self.returncode = returncode
        self.rclone_returncode = rclone_returncode


class RemoteStop(StoreError):
    """Remote work has to stop now, and nothing may be inferred from it (#744 C-24, C-25).

    The one base of the stops, so a new kind needs no new `except` in front of every
    `except StoreError`. `cli_op` / `cli_id` are what the command layer names the marker line by
    (C-12); `tag` sets them and returns the error.
    """
    cli_op: str | None = None
    cli_id: str | None = None
    cli_note: str | None = None

    def tag(self, op: str, agora_id: str | None = None) -> "RemoteStop":
        self.cli_op, self.cli_id = op, agora_id
        return self


class DeadlineExceeded(RemoteStop):
    """The command's single remote deadline ran out (#744 PR-B, C-5).

    A `StoreError`, so unaware callers still see "Drive failed" - which is exactly the
    danger: every `except StoreError` that falls back or carries on must let this one
    through first. `op` is an internal label only (never printed as a marker line).
    """

    def __init__(self, message: str, *, op: str = "", budget: float = 0.0, elapsed: float = 0.0,
                 holder: str | None = None):
        super().__init__(message)
        self.op = op
        self.budget = budget
        self.elapsed = elapsed
        self.unfetched: int | None = None
        self.holder = holder              # who held the upload lock, when the wait for it ran out (#777 C-9)


class RateLimited(RemoteStop):
    """Drive said "too many requests", or this state directory already knows it did (#744, C-26).

    A `RemoteStop` since C1c, so it leaves every place a `DeadlineExceeded` leaves (C-24, C-70) and
    the command layer answers exit 12 (C-33). `returncode` is always None (rclone's own status and
    words stay in `__cause__`, never in the message), so no `rc == 3` or "directory not found" check
    can read a rate limit as "it is not there" (C-53). Two sources, one type: the gate in
    `Drive._run` (no rclone was started) and a run that was just limited (the record was written first).
    """

    def __init__(self, hold: "backoff.Hold"):
        super().__init__(f"遠端限流中，{backoff.utc_stamp(hold.until)} 之後再試")
        self.hold = hold


class PushTerminated(BaseException):
    """SIGTERM during `agora push`: cli turns the signal into this, so it unwinds through the
    cleanup (lock released, children reaped) and the command exits 143 (#777 C-5)."""


def _env_path(var: str, default: str) -> Path:
    return Path(os.environ.get(var) or os.path.expanduser(default))


@dataclass
class Paths:
    config: Path
    cache: Path
    state: Path

    @classmethod
    def from_env(cls) -> "Paths":
        return cls(
            config=_env_path("AGORA_CONFIG", "~/.config/agora"),
            cache=_env_path("AGORA_CACHE_DIR", "~/.cache/agora"),
            state=_env_path("AGORA_STATE_DIR", "~/.local/state/agora"),
        )

    mirror = property(lambda s: s.cache / "sessions")
    outbox = property(lambda s: s.state / "outbox")
    pending = property(lambda s: s.state / "pending")
    trash_queue = property(lambda s: s.state / "trash-queue")   # waiting for the Drive trash
    reading = property(lambda s: s.cache / "reading")   # agent sessions' full text (design 5.10)
    #: #364: the resumable copy of Drive's session.md files, kept across runs. Under
    #: `cache`, so `os.replace` into the mirror stays on one filesystem, and outside
    #: `mirror` (`sessions/`), so `rebuild_from_mirror` can never read it.
    staging = property(lambda s: s.cache / "download-staging")
    staging_lock = property(lambda s: s.cache / "download-staging.lock")


def now() -> float:
    """Seconds since the epoch; AGORA_NOW pins it for tests."""
    pinned = os.environ.get("AGORA_NOW")
    return float(pinned) if pinned else time.time()


def md5_file(path: Path) -> str:
    digest = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _md5_deadlined(path: Path, drive: "Drive | None") -> str:
    with stage_timing.span("local"):       # #1067: local work of the hold, not Drive
        if drive is None or drive.deadline is None:
            return md5_file(path)
        digest = hashlib.md5()
        with open(path, "rb") as source:
            while True:
                drive.check_deadline("本機處理")
                chunk = source.read(1 << 20)
                if not chunk:
                    break
                digest.update(chunk)
        drive.check_deadline()
        return digest.hexdigest()


def _fault(point: str) -> None:
    """Crash on purpose at a named point (AGORA_TEST_FAULT), to test recovery."""
    if os.environ.get("AGORA_TEST_FAULT") == point:
        os._exit(137)


#: What a terminal that went away leaves behind: EIO (the pty was hung up, SIGHUP)
#: and EPIPE (the reader closed the pipe). Nothing else is swallowed (#107 M2).
_GONE_ERRNOS = (errno.EIO, errno.EPIPE)


def _say_on(stream_name: str, message: str, *, flush: bool = False) -> bool:
    """One line on `stream_name`; says whether it was written (#107).

    A SIGHUP closes the pty: the write raises EIO and the bytes the stream could not
    write stay pending in it, so the interpreter leaves 120 at shutdown whatever this
    run had decided. Only those two errnos count as「終端不見了」: the stream is pointed
    at /dev/null (the rest of the run is silent, the exit code stays the run's own) and
    the line is reported as not written. Any other OSError - ENOSPC, a non-blocking
    stream's BlockingIOError - is a real failure and goes on to the caller.
    """
    stream = getattr(sys, stream_name)
    try:
        print(message, file=stream, flush=flush)
        return True
    except OSError as e:
        if e.errno not in _GONE_ERRNOS:
            raise
        try:
            setattr(sys, stream_name, open(os.devnull, "w", encoding="utf-8"))
        except OSError:
            pass
        return False


def say(message: str, *, flush: bool = False) -> bool:
    """One stderr line a hung-up terminal may cost, never the work behind it (#107).

    For the lines on `continue`'s closing path (the last write-back, the pending lock
    being released, the agent-failure line): there the terminal may take the line,
    never the work.
    """
    return _say_on("stderr", message, flush=flush)


def say_out(message: str, *, flush: bool = False) -> bool:
    """One stdout line with the same protection (#107 M1): the id is the answer."""
    return _say_on("stdout", message, flush=flush)


class _GoneTerminalText:
    """A stdout/stderr stand-in for a stretch whose lines a hung-up terminal may cost.

    `background.py` keeps its own bare prints (not #107's business), but when the
    uploader runs in this process (`AGORA_UPLOAD=inline`) instead of detached, its
    lines sit on `continue`'s closing path like the rest. Only EIO/EPIPE - the
    terminal is gone - cost the line; every other error still reaches the caller.
    A stream that failed once is `gone` for good: its pending bytes would blow up the
    interpreter's shutdown flush and take the exit code with them (120).
    """

    def __init__(self, stream) -> None:
        self._stream = stream
        self.gone = False

    def write(self, text: str):
        if self.gone:
            return len(text)
        try:
            return self._stream.write(text)
        except OSError as e:
            if e.errno not in _GONE_ERRNOS:
                raise
            self.gone = True
        return len(text)

    def flush(self) -> None:
        if self.gone:
            return
        try:
            self._stream.flush()
        except OSError as e:
            if e.errno not in _GONE_ERRNOS:
                raise
            self.gone = True

    def __getattr__(self, name):
        return getattr(self._stream, name)


def _devnull():
    """A quiet place to point a stream that just lost its terminal; None if it fails."""
    try:
        return open(os.devnull, "w", encoding="utf-8")
    except OSError:
        return None


@contextlib.contextmanager
def terminal_may_be_gone():
    """Run a stretch whose own progress lines a hung-up terminal may cost (#107).

    The streams are put back afterwards - unless one of them lost the terminal, in
    which case it stays on /dev/null: a failed stream still holds the bytes it could
    not write, and the interpreter's last flush of it would leave 120 behind whatever
    this run decided.
    """
    out, err = _GoneTerminalText(sys.stdout), _GoneTerminalText(sys.stderr)
    saved_out, saved_err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = out, err
    try:
        yield
    finally:
        sys.stdout = (_devnull() if out.gone else None) or saved_out
        sys.stderr = (_devnull() if err.gone else None) or saved_err


def warn(message: str) -> None:
    """One line on stderr; stdout keeps only the results (spec「進度」)."""
    print(f"[agora] {message}", file=sys.stderr)


def progress(word: str, k: int, total: int, item: str = "") -> None:
    """The `k/N` line per item (T1 R3), on stderr."""
    print(f"[agora] {word} {k}/{total}  {item}".rstrip(), file=sys.stderr)


def write_atomic(path: Path, text: str) -> None:
    """Write a file so a reader sees the old one or the new one, never half of
    either. The staging name is unique: two merges over one source, or two
    sessions cached side by side, must not share it (K4, S1-9)."""
    handle, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)   # gone on success; a leftover never clutters


class _Utf8Reader:
    """A read-through for `shutil.copyfileobj` that rejects what `read_text` rejected.

    The incremental decoder keeps at most one character's bytes, so checking a raw
    costs no second copy of it (B1b-1). Only `read` is needed: that is all
    `copyfileobj` asks for.
    """

    def __init__(self, fileobj):
        self._file = fileobj
        self._decoder = codecs.getincrementaldecoder("utf-8")()

    def read(self, size: int = -1) -> bytes:
        data = self._file.read(size)
        if data:
            self._decoder.decode(data)
        else:
            self._decoder.decode(b"", final=True)   # a sequence cut off at EOF
        return data


def copy_atomic(src: Path, dst: Path, *, utf8: bool = False) -> None:
    """Copy a file so a reader sees the old one or the new one, never half of either.

    The staging name and the rename are `write_atomic`'s; the bytes are streamed, so
    a 100 MB raw does not become a second 100 MB string on its way to the mirror
    (B1b-1). `utf8` makes the copy reject the bytes `read_text` used to reject -
    without holding them - so the callers that catch UnicodeDecodeError keep
    catching it; the bytes themselves are still copied exactly, newlines and all.
    (The text round trip turned a bare CRLF into LF; no producer writes one - a raw is
    JSON, whose newlines are escaped - so the exact copy is the faithful one, and
    the mirror's md5 matches the header's. Do not "restore" the old conversion.)
    """
    handle, tmp = tempfile.mkstemp(dir=dst.parent, prefix=dst.name, suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as out, open(src, "rb") as source:
            shutil.copyfileobj(_Utf8Reader(source) if utf8 else source, out, 1 << 20)
        os.replace(tmp, dst)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _write_file(path: Path, data: bytes) -> None:
    """Write a file and get it onto the disk before anyone reads it back.

    A periodic write-back stages a session every few minutes for hours on end; a power
    cut in the middle of one used to be able to leave a `session.md` that is short but
    whole-looking, and that is exactly the version Drive would then be sent.
    """
    with open(path, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _fsync_dir(path: Path) -> None:
    """Make a rename or a removal durable: the directory entry is a write of its own."""
    try:
        fd = os.open(path, getattr(os, "O_DIRECTORY", os.O_RDONLY))
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass          # a filesystem that will not sync a directory (some network mounts)
    finally:
        os.close(fd)


def _md5(entry: dict) -> str:
    """The md5 Drive reported for a file, or "" when it has none."""
    return (entry.get("Hashes") or {}).get("md5", "")


#: #634: rclone's reply is not decodable text - no answer, never "not there".
_UNREADABLE_REPLY = "rclone 的輸出不是可解碼的 UTF-8 文字（讀不懂，沒有定論）"

#: #633: a whole `sessions/` listing whose reply is not the shape the reader reads.
_UNREADABLE_LISTING = "rclone lsjson 的回應讀不懂（sessions 列表不是預期的 JSON 形狀）"


@contextlib.contextmanager
def _reading_listing(out: str):
    """One whole `sessions/` reply, read: rc=0 but not a JSON list is unreadable (#633).

    `_run` is the caller's, outside this conversion: its StoreError keeps its returncode
    and text, and a non-UTF-8 reply is not this ticket's (#634, C-5). An empty reply is
    not an empty listing (H-1): `[]` is. The caller's field reads stay inside the with,
    so one entry of the wrong shape is one StoreError, never a partial list.
    """
    try:
        entries = json.loads(out)
        if not isinstance(entries, list):
            raise ValueError("not a list")
        yield entries
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise StoreError(_UNREADABLE_LISTING) from None


# --- the raw's layout on Drive (design A, C.3, E; #168) ----------------------------------

RAW_LAYOUT = "chunks/1"

_HEX32 = re.compile(r"[0-9a-f]{32}")


def raw_layout(raw: dict | None) -> str | None:
    """The `layout` a header's `raw` declares, when it is a string; None otherwise.

    None is *not* "declares none": `3` or `[]` come back as None too. Whoever has to
    tell "no layout" from "a layout this version does not know" asks `raw_kind`.
    """
    layout = raw.get("layout") if isinstance(raw, dict) else None
    return layout if isinstance(layout, str) else None


def raw_segments(raw: dict | None) -> list[dict]:
    """The manifest: `raw.segments` as written, [] when there is none."""
    segs = raw.get("segments") if isinstance(raw, dict) else None
    return segs if isinstance(segs, list) else []


def _derived_name(raw: dict) -> str | None:
    md5 = raw.get("md5")
    if isinstance(md5, str) and _HEX32.fullmatch(md5):
        return f"raw-{md5[:12]}.json"
    return None


def raw_name(raw: dict) -> str:
    """The whole raw's file name in the mirror (Drive has only its segments).

    Always derived from `raw.md5` - `raw-<md5[:12]>.json` (design A.2) - and never
    from anything else in the header: a header is what another machine wrote, and a
    name taken from it can walk out of the mirror (`../../x`). The md5 has to be 32
    lowercase hex characters, or there is no name (StoreError).
    """
    name = _derived_name(raw) if isinstance(raw, dict) else None
    if name is None:
        raise StoreError("raw 標頭的 md5 不是 32 位小寫 hex，沒有可用的檔名")
    return name


def _safe_basename(name: object) -> bool:
    """A manifest name we may download or delete: a plain file name, nothing more."""
    return (isinstance(name, str) and bool(name) and name == os.path.basename(name)
            and "\\" not in name and "/" not in name and ".." not in name
            and not name.startswith("."))


#: A segment's name, and only that (design A.1): `seg-<gen>-<seq>-<md5[:12]>.part`, lower case.
#: Nothing else may be a segment - least of all `session.md` (or `SESSION.MD` on a volume that
#: ignores case), which would overwrite the completion marker.
_SEGMENT_NAME = re.compile(r"^seg-([0-9]{4,})-([0-9]{4,})-([0-9a-f]{12})\.part$")
RESERVED_NAMES = {"session.md"}


def _is_segment_name(name: object, md5: object = None) -> bool:
    """Is `name` a legal segment name - and, when `md5` is given, is its prefix that md5's?"""
    if not isinstance(name, str) or name.casefold() in RESERVED_NAMES:
        return False
    m = _SEGMENT_NAME.match(name)
    if not m:
        return False
    return md5 is None or (isinstance(md5, str) and m.group(3) == md5[:12])


def _manifest_ok(raw: dict) -> bool:
    """The static checks on a `chunks/1` manifest (design E.1), without any listing."""
    segs = raw_segments(raw)
    size = raw.get("size")
    if (not segs or not isinstance(size, int) or isinstance(size, bool)
            or _derived_name(raw) is None):
        return False
    total = 0
    seen: set[str] = set()
    for seg in segs:
        if not isinstance(seg, dict):
            return False
        seg_size = seg.get("size")
        if (not _safe_basename(seg.get("file")) or not isinstance(seg_size, int)
                or isinstance(seg_size, bool) or seg_size < 0
                or not isinstance(seg.get("md5"), str) or not _HEX32.fullmatch(seg["md5"])
                or not _is_segment_name(seg["file"], seg["md5"])
                or seg["file"].casefold() in seen):          # the same segment twice
            return False
        seen.add(seg["file"].casefold())
        total += seg_size
    return total == size


def raw_complete(raw: dict | None, files: dict) -> bool | None:
    """Is the raw this header names whole on Drive? True / False / **None**.

    None is not "no": it is a raw this version does not read (no `layout`, or one it
    does not know). The caller marks it unusable and keeps the session - it neither
    waits for Drive nor deletes anything (design E.1). `files` is Drive's listing of
    the one session folder, `{name: md5}`.
    """
    if raw is None:
        return True                    # no raw (a merge, a hand-written one): whole by itself
    if not isinstance(raw, dict) or raw_layout(raw) != RAW_LAYOUT:
        return None
    return _manifest_ok(raw) and all(
        files.get(seg["file"]) == seg["md5"] for seg in raw_segments(raw))


def raw_kind(raw: object) -> str:
    """How this version reads the header's raw: none / chunks / legacy.

    `none` is only "the key is missing or null". Everything else that is not a
    well-formed `chunks/1` manifest is `legacy` - "do not read it, do not delete it":
    no `layout` (the one-file raw older versions wrote), a layout this version does not
    know (any string but `chunks/1`, and any non-string value), a `raw` that is not a
    mapping or is an empty value (`[]`, `""`, `0`, `{}`), and a `chunks/1` whose manifest
    is not sound (bad whole md5, unsafe names, sizes that do not add up): a corrupt
    header is not "still being written", so the session stays and only its raw is
    unusable.
    """
    if raw is None:
        return "none"
    if isinstance(raw, dict) and raw.get("layout") == RAW_LAYOUT and _manifest_ok(raw):
        return "chunks"
    return "legacy"


def raw_state(raw: object, files: dict) -> bool | None:
    """True / False / None for sync: none and whole -> True, not yet whole -> False,
    a raw this version does not read -> None."""
    kind = raw_kind(raw)
    if kind == "none":
        return True
    if kind == "legacy":
        return None
    return raw_complete(raw, files)


def raw_manifest(raw: dict) -> list[tuple[str, str]]:
    """[(file, md5)] of everything on Drive the raw consists of."""
    return [(str(seg.get("file")), str(seg.get("md5"))) for seg in raw_segments(raw)
            if isinstance(seg, dict)]


def raw_fingerprint(manifest: list, files: dict) -> str:
    """md5 of the canonical JSON of the manifest's (file, md5) and what Drive lists
    for each now: the same fingerprint means a re-download could not answer differently
    (`unfinished.json` v2)."""
    rows = [[name, md5, files.get(name, "")] for name, md5 in manifest]
    return hashlib.md5(json.dumps(rows, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


LEGACY_RAW_MESSAGE = ("這個 Session 的 raw 是舊格式或未知格式，這個版本不讀它；"
                      "要重新匯入請用 agora import … --as-new")


def require_usable_raw(header: dict) -> None:
    """StoreError, up front, for a session whose raw this version does not read (C.3).

    A session with no raw (a merge) passes - it has nothing to refuse.
    """
    if raw_kind(h.agora_of(header).get("raw")) == "legacy":
        raise StoreError(LEGACY_RAW_MESSAGE)


def _env_positive_int(name: str, default: int) -> int:
    """An integer environment setting; a bad value is an error, never the default."""
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    try:
        number = int(value)
    except ValueError:
        raise StoreError(f"{name}={value!r} 不是整數") from None
    if number <= 0:
        raise StoreError(f"{name}={value!r} 要大於 0")
    return number


def raw_chunk_size() -> int:
    """`AGORA_RAW_CHUNK`: bytes per sealed segment (default 4 MiB; tests use 4096)."""
    return _env_positive_int("AGORA_RAW_CHUNK", 4 * 1024 * 1024)


def raw_orphan_grace() -> int:
    """`AGORA_RAW_ORPHAN_GRACE`: seconds an unreferenced segment is left alone (default 3600)."""
    return _env_positive_int("AGORA_RAW_ORPHAN_GRACE", 3600)


LOCK_POLL_SECONDS = 0.2


def _deadline_error(deadline: Deadline, op: str) -> DeadlineExceeded:
    return DeadlineExceeded(f"遠端期限用完（{op}，預算 {deadline.budget():g} 秒）",
                            op=op, budget=deadline.budget(), elapsed=deadline.elapsed())


def _flock(lock, deadline: Deadline | None) -> None:
    """Take the exclusive lock; with a deadline poll `LOCK_NB` and give up when it is gone
    (C-4: waiting on another process's lock is part of the command's budget)."""
    if deadline is None:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return
    while True:
        if deadline.expired():
            raise _deadline_error(deadline, "lock")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError:
            time.sleep(min(LOCK_POLL_SECONDS, max(deadline.remaining(), 0.0)))


@contextlib.contextmanager
def _config_lock(paths: Paths, *, deadline: Deadline | None = None):
    """Held around every read-merge-write of config.json (and the first-time folder
    lookup it guards), so processes on this machine never race on it."""
    paths.config.mkdir(parents=True, exist_ok=True)
    with open(paths.config / "config.json.lock", "a") as lock:
        _flock(lock, deadline)
        yield


@contextlib.contextmanager
def _staging_lock(paths: Paths, *, wait: bool = True, deadline: Deadline | None = None):
    """Held while a bulk download writes the staging copy (#364, C-12, C-15).

    `wait=True` queues: the process ahead leaves a warm staging copy behind, so the one
    that waits carries on from it. A process that dies drops the lock with its fd.
    `wait=False` yields False when somebody else holds it - the trim's way: that process
    is writing there right now and its listing may be newer than ours.
    """
    paths.cache.mkdir(parents=True, exist_ok=True)
    with open(paths.staging_lock, "a") as lock:
        if wait:
            _flock(lock, deadline)
            yield True
            return
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


TERM_GRACE_SECONDS = 2.0


def rclone_call_limit(command: str | None) -> float:
    """The most seconds one rclone `command` may run (C-8): `AGORA_RCLONE_CALL_TIMEOUT_SECONDS` when
    it is set, else the copy default for copy/move and the listing default for the rest.

    A bad setting is a StoreError. `cli` asks once, before a command starts (InputError there), so
    it is never read as one item's failure."""
    raw = os.environ.get(RCLONE_CALL_TIMEOUT_ENV, "")
    if not raw:
        return RCLONE_COPY_TIMEOUT if command in RCLONE_COPY_COMMANDS else RCLONE_LIST_TIMEOUT
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or value <= 0:
        raise StoreError(f"{RCLONE_CALL_TIMEOUT_ENV} 必須是有限正數")
    return value


def _communicate(cmd: list[str], timeout: float | None) -> "subprocess.CompletedProcess[bytes]":
    """`subprocess.run` that, on timeout, stops the whole process tree it started (C-4).

    rclone runs in its own session, so its process group is ours alone to signal: TERM,
    a short grace, then KILL, then reap. Only the pid we just started is touched - never
    a name match, never the caller's own group. Raises `TimeoutExpired` after cleaning up.
    """
    # Defer SIGTERM until the newly created process has a handle guarded by cleanup.
    mask = None
    if hasattr(signal, "pthread_sigmask"):
        mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    try:
        # The block is inherited across fork/exec: the child gets the caller's mask back before
        # exec, or a rclone that ignores TERM would hold `_stop_group` for the whole grace (#777 M-2).
        restore = None if mask is None else (lambda: signal.pthread_sigmask(signal.SIG_SETMASK, mask))
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True, preexec_fn=restore)
    except BaseException:
        if mask is not None:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        raise
    try:
        if mask is not None:
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        out, err = proc.communicate(timeout=timeout)
    except BaseException:                  # a timeout, or the caller being interrupted
        _stop_group(proc)
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def _stop_group(proc: "subprocess.Popen[bytes]") -> None:
    pgid = proc.pid                       # start_new_session: the group id is the pid we started
    for sig, grace in ((signal.SIGTERM, TERM_GRACE_SECONDS), (signal.SIGKILL, TERM_GRACE_SECONDS)):
        try:
            os.killpg(pgid, sig)
        except (ProcessLookupError, PermissionError):
            break
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            continue
        # the leader is gone; a grandchild may still hold the group, so signal once more below
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        break
    try:
        proc.communicate(timeout=1)
    except Exception:
        pass
    proc.wait()


OFFLINE_WORDS = remote_words.OFFLINE_WORDS      # C-69: the tables live in `remote_words`; read here at call time
RATE_WORDS = remote_words.RATE_WORDS
NOT_RATE_WORDS = remote_words.NOT_RATE_WORDS


def backoff_for(paths: Paths) -> "backoff.Backoff":
    """The back-off record that guards `paths.state` (C-27); `AGORA_NOW` is its clock."""
    return backoff.Backoff(paths.state, lambda: backoff.scope_key(paths.config / "rclone.conf"),
                           wall=now)


def rate_hold(paths: Paths, kind: backoff.Kind = "write") -> "backoff.Hold | None":
    """The back-off window of this state directory for a call of `kind`, if one is open now (C-35, C-54, C-71)."""
    return backoff_for(paths).check(kind)


def classify(err: StoreError) -> str:
    """"deadline" | "rate-limited" | "offline" | "not-found" | "other" - what a failed run means.

    By type, not by words (C-23 v2): the words are read once, in `Drive._run`, which raises `RateLimited`."""
    if isinstance(err, DeadlineExceeded):
        return "deadline"
    if isinstance(err, RateLimited):
        return "rate-limited"
    text = str(err)
    if err.returncode == 3 or "directory not found" in text:
        return "not-found"
    if remote_words.offline(err.returncode, text, OFFLINE_WORDS):
        return "offline"
    return "other"


def _rate_limited(returncode: int, stderr_tail: str) -> bool:
    """C-61: Drive answered with a rate limit and nothing else (the rules are `remote_words.rate_limited`)."""
    return remote_words.rate_limited(returncode, stderr_tail, offline_words=OFFLINE_WORDS)


class _Files(dict):
    """`{file name: md5}`, and each file's Drive `ModTime` (#787 C-2(b)).

    Exactly the `{name: md5}` a plain `dict` is, so every existing reader and any test
    double that returns a plain dict still satisfies `Drive.list_one`'s interface; a
    reader that needs the times uses `getattr(files, "mtimes", {})` and keeps undated
    files, which is the safe direction (no time means no deletion).
    """

    def __init__(self):
        super().__init__()
        self.mtimes: dict[str, str] = {}        # {file name: ModTime}; undated names are absent
        self.file_ids: dict[str, str] = {}      # #1069: {file name: Drive file ID}; {} unless EVERY file had one


def _valid_file_ids(file_ids) -> bool:
    """#1069: a file-ID table is usable only when it is a non-empty `{name: ID}` of strings."""
    return (isinstance(file_ids, dict) and bool(file_ids)
            and all(isinstance(k, str) and k and isinstance(v, str) and v for k, v in file_ids.items()))


class Drive:
    """Thin wrapper over rclone. Never reads the token; rclone refreshes it."""

    def __init__(self, paths: Paths, *, deadline: Deadline | None = None, bypass_backoff: bool = False):
        self.paths = paths
        self.deadline = deadline
        self.bypass_backoff = bypass_backoff     # `agora lease` still calls Drive in a back-off window (C-58)
        self.created_at = now() if bypass_backoff else None     # C-66: a plain `Drive` never reads the clock here
        self.rclone = os.environ.get("AGORA_RCLONE", "rclone")
        self.conf = paths.config / "rclone.conf"
        self.settings_file = paths.config / "config.json"
        self.stage_now = None            # the push phase in force, see `stage` (#777 C-2)
        self.stage_totals: dict[str, float] | None = None   # #1060 C-4: seconds per outermost stage, detached only
        self._backoff: backoff.Backoff | None = None
        self.fetched = 0                  # downloads so far: pull tells a skip from a pull (P3)
        self.settings = json.loads(self.settings_file.read_text()) if self.settings_file.exists() else {}

    @contextlib.contextmanager
    def stage(self, name: str):
        """Name the phase the calls inside belong to, for `DeadlineExceeded.op` (#777 C-2).

        Scoped: on the way out the previous name is back, so no later call inherits a phase
        it never had. Commands that set none keep naming the rclone command they run.
        """
        before = self.stage_now
        self.stage_now = name
        origin = time.monotonic() if self.stage_totals is not None and before is None else None
        try:
            with stage_timing.span(None):   # #1067: rclone inside a stage counts for the stage only
                yield
        finally:
            self.stage_now = before
            if origin is not None:       # nested stages are inside their outer one: counted once
                self.stage_totals[name] = self.stage_totals.get(name, 0.0) + time.monotonic() - origin

    def check_deadline(self, stage: str | None = None) -> None:
        """Raise when the command's budget is gone. Only checks: `stage` names the phase in the
        error and nothing is changed."""
        if self.deadline is not None and self.deadline.expired():
            raise _deadline_error(self.deadline, stage or self.stage_now)

    @property
    def backoff(self) -> "backoff.Backoff":
        """The back-off record of this state directory; nothing is read until a call needs it (C-62)."""
        if self._backoff is None:
            self._backoff = backoff_for(self.paths)
        return self._backoff

    def known_root(self) -> str | None:
        """Return the configured root ID without changing settings or contacting Drive."""
        if not isinstance(self.settings, dict):
            return None
        folders = self.settings.get("folders")
        if not isinstance(folders, dict):
            return None
        root = folders.get(os.environ.get("AGORA_FOLDER_NAME", "agora"))
        return root if isinstance(root, str) and root else None

    def _run(self, *args: str, root: bool = True, timeout: float | None = None) -> str:
        deadline = self.deadline
        if deadline is not None and deadline.expired():     # C-3: before anything, rclone not started
            raise _deadline_error(deadline, self.stage_now or (args[0] if args else "rclone"))
        kind = remote_words.intent(args)     # C-29: what this call does decides which timer it waits for
        if not self.bypass_backoff:
            hold = self.backoff.check(kind)      # before folder_id(), whose mkdir/lsjson are calls too
            if hold is not None:
                raise RateLimited(hold)
        if kind == "read":
            self.backoff.touch_intent()          # C-36: a long read keeps its read-intent file fresh
        cmd = [self.rclone, "--config", str(self.conf), "--ask-password=false", *backoff.rclone_retry_flags()]
        if root:
            try:
                cmd += ["--drive-root-folder-id", self.folder_id()]
            except DeadlineExceeded as e:
                if self.stage_now:
                    e.op = self.stage_now
                raise
        call_limit = rclone_call_limit(args[0] if args else None)
        limit = min(timeout, call_limit) if timeout is not None else call_limit
        deadline_is_limit = False
        # C-58: a bypassing drive (`agora lease`) is one wave for its whole life
        started_at = self.created_at if self.bypass_backoff else now()
        if deadline is not None:
            remaining = deadline.remaining()
            deadline_is_limit = remaining <= limit
            limit = min(limit, remaining)
            if limit <= 0:
                raise _deadline_error(deadline, self.stage_now or (args[0] if args else "rclone"))
        try:
            # DEVNULL, and never a prompt: a periodic write-back runs while the agent
            # owns the terminal, and rclone waiting for a password to be typed would
            # fight the agent for the keyboard - or hang until the write-back's own
            # timeout, holding the session back (design「不弄亂 agent 的畫面」, P9/P15).
            with stage_timing.drive_call():      # #1067: the only rclone exit
                proc = _communicate(cmd + list(args), limit)
        except subprocess.TimeoutExpired as timed_out:   # a look that took too long says nothing either way (#600)
            # C-56: what rclone said before it was stopped can still be a rate limit. Priority: the
            # command's deadline first (the record is still written), then RateLimited, then the plain timeout.
            tail = (timed_out.stderr or b"").decode("utf-8", "replace").strip()[-remote_words.TAIL_CHARS:]
            hold = (self.backoff.failed(started_at=started_at, hint_seconds=backoff.parse_hint(tail), kind=kind)
                    if _rate_limited(-signal.SIGKILL, tail) else None)     # no rc of its own: any non-0/3
            if deadline is not None and deadline_is_limit:
                raise _deadline_error(deadline, self.stage_now or (args[0] if args else "rclone")) from None
            if hold is not None:
                raise RateLimited(hold) from None
            raise StoreError(f"rclone {args[0]} 超過 {limit:g} 秒沒有回應") from None
        except OSError as e:   # rclone missing or not executable: a Drive problem, not a bad file (R1)
            raise StoreError(f"叫不起 rclone（{self.rclone}）：{e}") from None
        try:
            # The answer, always read strictly: output we cannot read is no answer at all
            # (#634 C-1), whether rclone says it succeeded or not.
            out = proc.stdout.decode("utf-8")
        except UnicodeDecodeError:
            raise StoreError(_UNREADABLE_REPLY) from None
        if proc.returncode != 0:
            try:
                err = proc.stderr.decode("utf-8")   # a failed run must be readable too (#634 C-3)
            except UnicodeDecodeError:
                raise StoreError(_UNREADABLE_REPLY) from None
            tail = err.strip()[-remote_words.TAIL_CHARS:]       # C-67: classify and hint read the same text
            failure = StoreError(f"rclone {args[0]} 失敗（rc={proc.returncode}）：{tail}", returncode=proc.returncode)
            if _rate_limited(proc.returncode, tail):
                # C-30: remember it first, so the next call - ours or another process's - waits
                hold = self.backoff.failed(started_at=started_at, hint_seconds=backoff.parse_hint(tail), kind=kind)
                raise RateLimited(hold) from failure
            raise failure
        self.backoff.succeeded(started_at=started_at)
        self.check_deadline()
        # rc=0: stderr is not read at all - a bad byte there must not fail a working run
        # (#634 C-18). Show it one day with "replace", for diagnosis only.
        return out

    def folder_id(self) -> str:
        """The root folder's ID, created on first use and kept in config.json.

        IDs are kept per folder name, so a run with AGORA_FOLDER_NAME=agora-test
        never makes the next normal run write into the test folder.

        Concurrent first-time creation across multiple machines is not coordinated;
        if duplicate folders are created on Drive, manual resolution is required.
        """
        name = os.environ.get("AGORA_FOLDER_NAME", "agora")
        self.settings.pop("folder_id", None)       # old single-folder format (G1)
        self.settings.pop("folder_name", None)
        folders = self.settings.setdefault("folders", {})
        if folders.get(name):
            return folders[name]

        with _config_lock(self.paths, deadline=self.deadline):
            disk_settings: dict = (
                json.loads(self.settings_file.read_text())
                if self.settings_file.exists()
                else {}
            )
            disk_settings.pop("folder_id", None)
            disk_settings.pop("folder_name", None)
            disk_folders = disk_settings.setdefault("folders", {})
            if disk_folders.get(name):
                self.settings = disk_settings
                return disk_folders[name]

            self._run("mkdir", f"gdrive:{name}", root=False)
            entries = json.loads(self._run("lsjson", "gdrive:", "--dirs-only", root=False))
            matches = [e for e in entries if e["Name"] == name]
            if len(matches) != 1:
                raise StoreError(f"Drive 根目錄有 {len(matches)} 個 {name}/，請先處理同名資料夾")
            disk_folders[name] = matches[0]["ID"]
            self.settings = disk_settings
            write_atomic(self.settings_file, json.dumps(self.settings, indent=2))
            return disk_folders[name]

    def list_sessions(self) -> dict[str, dict[str, str]] | None:
        """{ulid: {file name: md5}} in one recursive listing; None if sessions/ is missing."""
        try:
            out = self._run("lsjson", "gdrive:sessions", "-R", "--fast-list", "--hash", "--files-only")
        except StoreError as e:
            if "directory not found" in str(e):
                return None
            raise
        found: dict[str, dict[str, str]] = {}
        with _reading_listing(out) as entries:
            for entry in entries:
                parts = entry["Path"].split("/")
                if len(parts) == 2:
                    found.setdefault(parts[0], {})[parts[1]] = _md5(entry)
        return found

    def list_sessions_with_ids(self) -> "_Listing | None":
        """`list_sessions` plus each session folder's Drive ID (#164, design B.5.7).

        The same one recursive listing without `--files-only`: the directory entries
        come back too, and (K.1, real Drive) they carry an `ID`. `.ids` has an entry
        for every top-level folder that did. None if sessions/ is missing. `.taken_at`
        is when the listing came back (#835 C-6: a lease read from it is as of then).
        """
        try:
            out = self._run("lsjson", "gdrive:sessions", "-R", "--fast-list", "--hash")
        except StoreError as e:
            if "directory not found" in str(e):
                return None
            raise
        found = _Listing()
        found.taken_at = now()
        no_id: set[str] = set()          # #1069: a session with one file lacking an ID has no file-ID table
        with _reading_listing(out) as entries:
            for entry in entries:
                parts = entry["Path"].split("/")
                if entry.get("IsDir"):
                    if len(parts) == 1 and entry.get("ID"):
                        found.ids[parts[0]] = entry["ID"]
                elif len(parts) == 2:
                    found.setdefault(parts[0], {})[parts[1]] = _md5(entry)
                    if entry.get("ModTime"):
                        found.mtimes.setdefault(parts[0], {})[parts[1]] = entry["ModTime"]
                    if isinstance(entry.get("ID"), str) and entry["ID"]:
                        found.file_ids.setdefault(parts[0], {})[parts[1]] = entry["ID"]
                    else:
                        no_id.add(parts[0])
        for ulid in no_id:
            found.file_ids.pop(ulid, None)
        return found

    def folder_ids(self) -> dict[str, str]:
        """{ULID: folder ID} from `lsjson gdrive:sessions --dirs-only` (the shape
        `folder_id()` uses): the fallback when a listing carried no directory IDs."""
        with stage_timing.span("id_list"):       # #1070 C-2: the seconds go to id_list_ms (outermost span wins)
            out = self._run("lsjson", "gdrive:sessions", "--dirs-only")
            with _reading_listing(out) as entries:
                return {e["Name"]: e["ID"] for e in entries if e.get("ID")}

    def list_one(self, ulid: str, *, timeout: float | None = None) -> dict[str, str]:
        """{file name: md5} of `sessions/<ulid>`, one session folder's file list, as read from rclone.

        The return value is `_Files`: still the `{name: md5}` mapping, and each file's
        Drive `ModTime` in `.mtimes` (#787 C-2(b); a file rclone did not date is simply
        not in there). The signature and the `{name: md5}` meaning are unchanged.

        rclone exited 0 but its output is not the file list this reads (not JSON, a
        non-list, an entry without a usable `Name`, a `Hashes` that is neither absent,
        null nor an object, a non-string md5, or JSON nested too deep): StoreError
        with returncode None. The message never quotes the output, so it cannot be
        mistaken for "directory not found" (#607 C-2). Only the reading is inside the
        try: `_run` keeps its own errors (a bad config file is not "unreadable").
        """
        out = self._run("lsjson", f"gdrive:sessions/{ulid}", "--hash", "--files-only", timeout=timeout)
        try:
            entries = json.loads(out or "[]")
            if not isinstance(entries, list):
                raise ValueError("not a list")
            files = _Files()
            for e in entries:
                if not isinstance(e, dict):
                    raise ValueError("entry is not an object")
                name = e["Name"]
                if not isinstance(name, str) or not name:
                    raise ValueError("Name is not a non-empty string")
                hashes = e.get("Hashes")          # absent or null: no hashes (C-2; not `_md5`'s `or {}`)
                if hashes is not None and not isinstance(hashes, dict):
                    raise ValueError("Hashes is neither absent, null nor an object")
                md5 = (hashes or {}).get("md5", "")
                if not isinstance(md5, str):
                    raise ValueError("md5 is not a string")
                files[name] = md5
                if isinstance(e.get("ModTime"), str) and e["ModTime"]:
                    files.mtimes[name] = e["ModTime"]
                fid = e.get("ID")                 # #1069: the file's own ID (kept by an overwrite)
                if isinstance(fid, str) and fid:
                    files.file_ids[name] = fid
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            raise StoreError("rclone lsjson 的回應讀不懂（不是檔案清單的 JSON）") from None
        if len(files.file_ids) != len(files):      # one file without an ID: no table at all (fail closed)
            files.file_ids = {}
        return files

    def upload(self, local: Path, ulid: str, name: str) -> None:
        # copyto, never copy: copy treats the target as a directory and
        # silently creates an empty folder named after the file.
        self._run("copyto", str(local), f"gdrive:sessions/{ulid}/{name}")

    def download(self, ulid: str, name: str, local: Path) -> None:
        """Fetch one file. It is written next to `local` and renamed in only once rclone
        has finished, so a run that is aborted (#744 C-6 (a)) never leaves half a file at
        the final path. md5 is not checked here; the caller reads and checks what it needs."""
        self.fetched += 1
        local.parent.mkdir(parents=True, exist_ok=True)
        part = local.with_name(f".{local.name}.part-{os.getpid()}")
        try:
            self._run("copyto", f"gdrive:sessions/{ulid}/{name}", str(part))
            os.replace(part, local)
        finally:
            part.unlink(missing_ok=True)

    def delete_file(self, path: str) -> None:
        """Delete one file on Drive (`rclone deletefile`), a `gdrive:` path as the other
        narrow methods name it. No caller has to reach for `_run` (#719)."""
        self._run("deletefile", path)

    def download_many(self, ulids: list[str], mirror: Path,
                      md5s: dict[str, str]) -> None:
        """Fetch several session.md files without one rclone call per file.

        A few (`need` under BULK_DOWNLOAD_MIN) go through one `--files-from` run, as
        before. Up to BULK_FILES_FROM_MAX go through one `--files-from` copy of just those
        names into `paths.staging` (#835 M-1); more through one list-style
        `copy --include "*/session.md"`. Then only the files whose md5 equals the listing
        are copied into the mirror (#364). The staging copy is kept: `--checksum` makes the next
        run fetch only what is missing or changed there.

        `md5s` is `{ulid: md5 of that session.md in this listing}` - the same value the
        caller checks after the batch. It is required: a "no md5, old path" branch would
        be a second way to do this (D-2).

        A failed list-style run still publishes the staging files that are already
        right, then raises: the caller says「批次下載失敗」and copies the rest one by
        one (C-5′).

        `mirror` is the destination of the few-files run only; the bulk path writes the
        same `paths.mirror` through `_publish` (the design's signature, kept so the
        caller's two ways stay one call).
        """
        if not ulids:
            return                       # the caller already removed what the mirror has
        if len(ulids) < BULK_DOWNLOAD_MIN:
            mirror.mkdir(parents=True, exist_ok=True)
            # #744 C-6 (b): into a private incoming dir first, then renamed into the mirror, so an
            # aborted run leaves no half-written session.md at a final path. No md5 is checked
            # here (the caller reads each header, as before).
            incoming = self.paths.cache / f".incoming-{os.getpid()}"
            shutil.rmtree(incoming, ignore_errors=True)
            incoming.mkdir(parents=True, exist_ok=True)
            failure: StoreError | None = None
            try:
                try:
                    _with_files_from(self, [f"{u}/session.md" for u in ulids], incoming,
                                     "copy", "gdrive:sessions", str(incoming), "--no-traverse")
                except RemoteStop:
                    raise                # killed mid-transfer: nothing in here can be trusted
                except StoreError as e:
                    failure = e          # rclone ended on its own: what it finished is whole
                for ulid in ulids:
                    got = incoming / ulid / "session.md"
                    if got.is_file():
                        (mirror / ulid).mkdir(parents=True, exist_ok=True)
                        os.replace(got, mirror / ulid / "session.md")
            finally:
                shutil.rmtree(incoming, ignore_errors=True)
            if failure is not None:
                raise failure
            return
        self.paths.staging.mkdir(parents=True, exist_ok=True)
        with _staging_lock(self.paths, deadline=self.deadline):
            try:
                if len(ulids) <= BULK_FILES_FROM_MAX:
                    # #835 M-1: only what this round needs. The shadow lags behind the mirror after
                    # small rounds, and a whole-tree copy would fetch every stale folder again.
                    _with_files_from(self, [f"{u}/session.md" for u in ulids], self.paths.cache,
                                     "copy", "gdrive:sessions", str(self.paths.staging),
                                     "--no-traverse", "--checksum", "--transfers", str(BULK_TRANSFERS),
                                     "--checkers", str(BULK_CHECKERS))
                else:
                    self._run("copy", "gdrive:sessions", str(self.paths.staging),
                              "--include", "*/session.md", "--fast-list",
                              "--checksum", "--transfers", str(BULK_TRANSFERS),
                              "--checkers", str(BULK_CHECKERS))
            except StoreError:
                try:
                    for ulid in ulids:       # C-5′: whatever the shadow already got right
                        _publish(self.paths, ulid, md5s[ulid])
                except StoreError:
                    pass        # the download failed, and that is the error to report;
                                # the per-file check will try each session again anyway
                raise
            for ulid in ulids:
                _publish(self.paths, ulid, md5s[ulid])

    def download_segments(self, ulid: str, names: list[str], dest: Path) -> None:
        """Fetch several files of one session folder in one rclone run (`--files-from`)."""
        self.fetched += 1                 # pull tells a skip from a pull by this (P3)
        dest.mkdir(parents=True, exist_ok=True)
        _with_files_from(self, names, dest, "copy", f"gdrive:sessions/{ulid}", str(dest),
                         "--no-traverse")
        # rclone 1.69 leaves a listed name the Drive no longer has out of the copy and still
        # exits 0 (#256): saying nothing would report "fetched" for a segment that never came,
        # and `_ensure_segmented` would never ask `_segments_gone` about a newer manifest.
        missing = [name for name in names if not (dest / name).is_file()]
        if missing:
            raise StoreError(f"{ulid} 的段不在 Drive 上：{', '.join(missing)}")


class _Chunker:
    """Cuts a stream of blocks into pieces and keeps each piece's md5 and size, plus the
    whole thing's: the manifest, taken on the same pass that stages the raw.

    With no `points` the pieces are `chunk` bytes each (the last one shorter). With `points`
    (strictly increasing byte offsets) a piece ends at each of them, and the rest is the
    last piece - how a plan says where the sealed range ends and the tail begins.
    `skip_first` leaves the md5 of the first piece uncomputed (it is the prefix a previous
    manifest already describes): its entry is `(None, size)`.
    """

    def __init__(self, chunk: int, points: list[int] | None = None, skip_first: bool = False):
        self.chunk = chunk
        self.points = list(points) if points is not None else None
        self._skipping = skip_first
        self._next = 0
        self.whole = hashlib.md5()
        self.size = 0
        self.parts: list[tuple[str | None, int]] = []
        self._cur = hashlib.md5()
        self._cur_size = 0

    def _remaining(self) -> int | None:
        """Bytes to the next boundary, or None when the rest is one last piece."""
        if self.points is None:
            return self.chunk - self._cur_size
        if self._next < len(self.points):
            return self.points[self._next] - self.size
        return None

    def feed(self, data: bytes) -> None:
        view = memoryview(data)
        while len(view):
            limit = self._remaining()
            take = len(view) if limit is None else min(len(view), limit)
            piece = view[:take]
            self.whole.update(piece)
            if not self._skipping:
                self._cur.update(piece)
            self._cur_size += take
            self.size += take
            view = view[take:]
            if limit is not None and take == limit:
                self._close()

    def _close(self) -> None:
        self.parts.append((None if self._skipping else self._cur.hexdigest(), self._cur_size))
        self._skipping = False
        self._cur = hashlib.md5()
        self._cur_size = 0
        if self.points is not None:
            self._next += 1

    def finish(self) -> tuple[str, int, list[tuple[str | None, int]]]:
        if self._cur_size or not self.parts:       # the last piece; an empty raw is one empty piece
            self._close()
        return self.whole.hexdigest(), self.size, self.parts


def segment_name(gen: int, seq: int, md5: str) -> str:
    """`seg-<gen>-<seq>-<md5[:12]>.part` (design A.1)."""
    return f"seg-{gen:04d}-{seq:04d}-{md5[:12]}.part"


_SEG_GEN = re.compile(r"^seg-([0-9]{4,})-[0-9]{4,}-[0-9a-f]{12}\.part$")


def _generation(raw: object) -> int:
    """The generation the manifest's first segment names (0 when there is none)."""
    segs = raw_segments(raw) if isinstance(raw, dict) else []
    if segs and isinstance(segs[0], dict):
        m = _SEG_GEN.match(str(segs[0].get("file")))
        if m:
            return int(m.group(1))
    return 0


def _stage_raw(tmp: Path, raw: bytes | Path, chunk: int, points: list[int] | None = None,
               skip_first: bool = False) -> tuple[str, int, str, list[tuple[str | None, int]]]:
    """Put the raw into `tmp`; return (md5, size, file name, [(segment md5, size)]).

    The manifest comes from the same pass that reads the raw. Bytes are written directly.
    A path is first tried as a hard link (the export's temp file and the outbox are
    usually on one volume - one whole-raw write fewer for an 800 MB first import) and
    read once for the md5s; only when linking fails is it copied in 1 MiB blocks, hashing
    as it goes. The staging name is unique inside `tmp` and renamed to the raw-md5 name
    when it is done, so a crash leaves no `raw-*.json` half-file.
    """
    chunker = _Chunker(chunk, points, skip_first)
    if isinstance(raw, Path):
        staging = tmp / f".staging-{os.getpid()}.tmp"
        try:
            try:
                os.link(raw, staging)
                with open(staging, "rb") as src:
                    for block in iter(lambda: src.read(1 << 20), b""):
                        chunker.feed(block)
            except OSError:
                staging.unlink(missing_ok=True)
                chunker = _Chunker(chunk, points, skip_first)
                with open(staging, "wb") as out, open(raw, "rb") as src:
                    for block in iter(lambda: src.read(1 << 20), b""):
                        chunker.feed(block)
                        out.write(block)
                    out.flush()
                    os.fsync(out.fileno())
            md5, size, parts = chunker.finish()
            fd = os.open(staging, os.O_RDONLY)     # a linked file is already on disk (the export
            try:                                   # synced it), so this is cheap - and every file in
                os.fsync(fd)                       # the staging folder is synced, as #116 asks
            finally:
                os.close(fd)
            name = f"raw-{md5[:12]}.json"
            os.replace(staging, tmp / name)
        except BaseException:
            staging.unlink(missing_ok=True)
            raise
        return md5, size, name, parts
    for start in range(0, len(raw), 1 << 20):
        chunker.feed(raw[start:start + (1 << 20)])
    md5, size, parts = chunker.finish()
    name = f"raw-{md5[:12]}.json"
    _write_file(tmp / name, raw)
    return md5, size, name, parts


EMPTY_MD5 = hashlib.md5(b"").hexdigest()


def _cursor_path(paths: Paths, ulid: str) -> Path:
    return paths.state / "cursors" / f"{ulid}.json"


def read_cursor(paths: Paths, ulid: str) -> dict | None:
    """The cursor `stage` last wrote for the session, or None: a missing, unreadable or
    malformed file is "no cursor", which means the next version is cut whole (fail-safe)."""
    try:
        data = json.loads(_cursor_path(paths, ulid).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def forget_cursor(paths: Paths, ulid: str) -> None:
    try:
        _cursor_path(paths, ulid).unlink(missing_ok=True)
    except OSError as e:
        warn(f"{ulid} 的 cursor 刪不掉（下一輪驗證不過就會整份重切，不影響正確性）：{e}")


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _plan_mode(plan: dict | None, previous_raw: object, stored: dict | None, ulid: str, size: int,
               chunk: int) -> dict:
    """How this version's raw is cut: `append`, `sealed` or `plain` (design B.2, C.1).

    append - a previous manifest of ours, whose sealed segments end exactly where the new bytes
        begin, and the cursor stored for it (`stored`, read from disk, not taken on the
        adapter's word) that says the same: reuse those segments, cut `[append_from,
        seal_upto)` by `chunk` (when it is at least one chunk), the rest is the tail.
    sealed - the whole raw is new but the adapter knows where its main content ends: cut
        `[0, seal_upto)` by `chunk` (nothing at all when it is not more than one chunk).
    plain  - no such notion (opencode, agy, merge): the whole raw cut by `chunk`.
    Anything that does not add up falls through to the next mode: a wrong increment is never sent.
    """
    seal_upto = plan.get("seal_upto") if plan else None
    if not _is_int(seal_upto) or not (0 < seal_upto < size):
        return {"mode": "plain"}
    append_from = plan.get("append_from")
    if (_is_int(append_from) and isinstance(stored, dict) and plan.get("cursor_ulid") == ulid
            and 0 <= append_from <= seal_upto and raw_kind(previous_raw) == "chunks"
            and previous_raw.get("md5") == stored.get("base_md5")
            and stored.get("raw_stable") == append_from
            and _is_int(stored.get("sealed_line_count")) and isinstance(stored.get("sealed_md5"), str)
            and sum(seg["size"] for seg in raw_segments(previous_raw)[:-1]) == append_from):
        sealed_now = seal_upto - append_from >= chunk
        points = [append_from] if append_from > 0 else []
        if sealed_now:
            points += [append_from + k * chunk for k in range(1, (seal_upto - append_from - 1) // chunk + 1)]
            points.append(seal_upto)
        return {"mode": "append", "points": points, "skip_first": append_from > 0,
                "append_from": append_from, "sealed_now": sealed_now, "seal_upto": seal_upto}
    sealed_now = seal_upto > chunk
    points = ([k * chunk for k in range(1, (seal_upto - 1) // chunk + 1)] + [seal_upto]) if sealed_now else []
    return {"mode": "sealed", "points": points, "skip_first": False, "append_from": 0,
            "sealed_now": sealed_now, "seal_upto": seal_upto}


def _final_cursor(plan: dict, decided: dict, md5: str, stored: dict | None) -> dict | None:
    """The cursor to write once the stage has landed: this version's `base_md5`, and the
    sealed values - moved up to this version's main content when it sealed something, kept when
    an append sealed nothing, back to "nothing sealed" for a version cut whole."""
    cursor = plan.get("cursor")
    if not isinstance(cursor, dict) or decided["mode"] == "plain":
        return None
    out = dict(cursor)
    out["base_md5"] = md5
    if decided["sealed_now"]:
        out.update(sealed_line_count=cursor.get("main_line_count"), sealed_md5=cursor.get("main_md5"),
                   raw_stable=decided["seal_upto"])
    elif decided["mode"] == "append":
        out.update(sealed_line_count=stored["sealed_line_count"], sealed_md5=stored["sealed_md5"],
                   raw_stable=stored["raw_stable"])
    else:
        out.update(sealed_line_count=0, sealed_md5=EMPTY_MD5, raw_stable=0)
    return out


def _previous_raw(paths: Paths, ulid: str, folder: Path) -> dict | None:
    """The `raw` block of the version this stage replaces: the outbox entry if there is
    one, else the mirror's session.md (`remember` keeps it after every stage)."""
    try:
        if folder.is_dir():
            return h.agora_of(read_entry(folder)).get("raw")
    except h.HeaderError:
        pass
    try:
        hdr, _ = h.split_document((paths.mirror / ulid / "session.md").read_text(encoding="utf-8"))
        return h.agora_of(hdr).get("raw")
    except (OSError, h.HeaderError, UnicodeDecodeError):
        return None


# ---------------------------------------------------------------------------
# Outbox: a session is written here first and only leaves once Drive has it.
# ---------------------------------------------------------------------------


#: `stage(base=)` default: read the base the way `publish.stage_base` does (None is a value: unknown).
BASE_UNSET: object = object()


def stage(paths: Paths, header: dict, body: str,
          raw: bytes | Path | None, *, update: bool = False, kind: str = "",
          plan: dict | None = None, base: "str | None | object" = BASE_UNSET) -> Path:
    """Write a complete session into the outbox and return its folder.

    `raw` may be the whole bytes, or a file path that holds them. When it is a path,
    the bytes are streamed into the staging folder and the md5/size are taken from
    the file without a second in-memory copy (impl-mem B1b-2).

    `plan` is an adapter's `Increment` as a dict - `append_from`, `seal_upto`, `cursor`,
    `cursor_ulid` (design B.1): where the new bytes start, where the main content ends, and the
    local state for the next round. It is checked here against the previous manifest and
    cursor and, if it does not add up, the version is cut whole instead. The cursor is
    written only after the swap, so a stage that fails leaves the old one in place.

    `base` (#826): the base md5 to write into `.update`, when the caller has already verified
    one (`--session` write-back); left out, it is read from `publish.stage_base` as before.

    `sent_md5` (#946) is not decided here: an update inherits the one the entry being replaced
    carries (`update_sent`, its `.done-` included), with the base, so an upload that has put
    the old version on Drive stays known while the new one waits.

    `update`／`kind` say what `mark_update` says, and are written into the folder that
    is about to go in, before the swap: the uploader reads the outbox whenever it likes,
    and a version that was in there for the moment between this call and a later
    `mark_update` looked like a new session Drive had never heard of (design
    「store 的小修」P13). Callers that decide whether this is an update at all have to ask
    `never_confirmed` *before* calling this: afterwards the answer is always "yes", the
    fresh folder having no marker.
    """
    ulid = header["id"].split(":", 1)[1]
    from agora import publish          # function-local: publish imports this module
    # The base is read before the mirror changes (#695 C-6), under the session's write lock.
    if base is BASE_UNSET:
        base = publish.stage_base(paths, ulid) if update else None
    # #946: the md5 an upload has sent over the version this one replaces, read with its base.
    sent = _inherited_sent(paths, ulid) if update else None
    paths.outbox.mkdir(parents=True, exist_ok=True)
    folder = paths.outbox / ulid
    tmp = paths.outbox / f".tmp-{ulid}"
    old = paths.outbox / f".old-{ulid}"
    # Before anything here is deleted: a stage that died between its two renames left the
    # previous complete entry in `.old-` and this round's version in `.tmp-`. Put the
    # newest complete one back as the entry, so the version replaced by this call is that
    # one and not the stale `.old-` (design #640 2.4 #1).
    _finish_crashed_swap(paths, ulid, folder, tmp, old)
    previous_entry = outbox_folders(paths).get(ulid)
    inherited_since = outbox_since(previous_entry) if previous_entry is not None else None
    entry_since = inherited_since if inherited_since is not None else now()
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    try:
        new_cursor = None
        if raw is not None:
            chunk = raw_chunk_size()
            previous_raw = _previous_raw(paths, ulid, folder)
            raw_size = raw.stat().st_size if isinstance(raw, Path) else len(raw)
            stored = read_cursor(paths, ulid) if plan else None
            decided = _plan_mode(plan, previous_raw, stored, ulid, raw_size, chunk)
            md5, size, name, parts = _stage_raw(
                tmp, raw, chunk, decided.get("points") if decided["mode"] != "plain" else None,
                bool(decided.get("skip_first")))
            if (raw_kind(previous_raw) == "chunks" and previous_raw.get("md5") == md5
                    and previous_raw.get("size") == size):
                # The same raw under a new header (an edit): the same manifest, or the
                # same bytes would be renamed and sent whole again (design B.4). Nothing
                # new is sealed, so the cursor on disk stays as it is.
                segments = copy.deepcopy(previous_raw["segments"])
            else:
                if decided["mode"] == "append":
                    kept = copy.deepcopy(raw_segments(previous_raw)[:-1])     # the sealed ones, as they are
                    gen = _generation(previous_raw)
                    pieces = parts[1:] if decided["skip_first"] else parts
                else:
                    kept, gen, pieces = [], _generation(previous_raw) + 1, parts
                segments = kept + [
                    {"file": segment_name(gen, len(kept) + n, piece_md5), "size": piece_size,
                     "md5": piece_md5} for n, (piece_md5, piece_size) in enumerate(pieces)]
                if plan:
                    new_cursor = _final_cursor(plan, decided, md5, stored)
            header.setdefault("agora", {})["raw"] = {
                "md5": md5, "size": size, "layout": RAW_LAYOUT, "segments": segments}
            _fault("after-manifest")      # crash with the raw staged, before anything is swapped in
        else:
            header.setdefault("agora", {}).pop("raw", None)
        if folder.is_dir():
            # The raw the entry being replaced names comes along, and only that one: an
            # uploader may have built its list from that entry a moment ago, and rclone
            # reading it after this swap would otherwise stop the whole batch on
            # `source not found` (review T2). Older raws stay behind - nobody's list names
            # them any more, and carrying every version made each round's entry one raw
            # bigger and each pass send them all again (review N1).
            previous = _named_raw(folder)
            if previous and not (tmp / previous).exists():
                try:
                    shutil.copyfile(folder / previous, tmp / previous)
                except OSError:
                    pass                    # claimed by an uploader meanwhile: nothing to keep
        _write_file(tmp / "session.md", h.dump_document(header, body).encode("utf-8"))
        if update:
            # The base goes with the kind, in one write (#695 C-7): the folder that is
            # about to go in, not the one that is there, and before the swap.
            mark_update(tmp, kind, base, sent_md5=sent)
        _write_file(tmp / OUTBOX_SINCE_FILE, f"{entry_since}\n".encode("ascii"))
        _fsync_dir(tmp)                    # the files and the names pointing at them
        # Swap in whole, so a crash never leaves an outbox entry without session.md
        # (C4): the old entry is renamed aside, the new one moved in, then the old removed (R6).
        shutil.rmtree(old, ignore_errors=True)
        if folder.exists():
            folder.rename(old)
        _fault("between-swap-renames")     # a crash here leaves `.old-` + `.tmp-` and no entry
        tmp.rename(folder)
        shutil.rmtree(old, ignore_errors=True)
        # `.done-<ULID>` is left alone (review R1): an uploader may be comparing it right
        # now, and what it holds is a version that was current a moment ago - deleting it
        # loses an edit. Whoever finds `outbox/<ULID>` already there drops it instead:
        # `_rename_back` while comparing, `restore_done` when the background takes the lock.
        _fsync_dir(paths.outbox)            # the rename itself, and the entry it removed
        if new_cursor is not None:
            # Only now: the version is in the outbox. A cursor written earlier would, after a
            # failed stage, claim a prefix that no manifest on disk describes.
            try:
                path = _cursor_path(paths, ulid)
                path.parent.mkdir(parents=True, exist_ok=True)
                write_atomic(path, json.dumps(new_cursor, ensure_ascii=False, sort_keys=True))
            except OSError as e:
                warn(f"{ulid} 的 cursor 寫不進去（下一輪整份重切，不影響正確性）：{e}")
        return folder
    except BaseException:
        # A failure before the swap left a staging folder; the old entry is untouched,
        # so the staging folder is only a half-written copy (impl-mem B1b-2). A
        # SIGTERM is a BaseException here (`round_child._exit_on_sigterm` turns it
        # into SystemExit) and can land between the two renames: the old entry is
        # then aside and `outbox/<ULID>` is gone. Put the old version back before
        # leaving - the round died, but it must not lose the write-back that was
        # already there (#117).
        try:
            if not folder.is_dir() and old.is_dir():
                old.rename(folder)
            elif folder.is_dir():
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            pass                            # the original failure is the one to report
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def _inherited_sent(paths: Paths, ulid: str) -> str | None:
    """`update_sent` of the newest entry of `ulid` (its `.done-` included), or None (#946)."""
    found = outbox_folders(paths).get(ulid)
    return None if found is None else update_sent(found)


def outbox_count(paths: Paths) -> int:
    return len(waiting_ulids(paths))


def queued_for_trash(paths: Paths) -> set[str]:
    """Sessions deleted here, still waiting for the background to move them.

    One place, because the answer is needed in several: the uploader's loop, the
    reminder at the start of a command, and pull/push refusing them (review N10).
    """
    if not paths.trash_queue.exists():
        return set()
    return {p.name for p in paths.trash_queue.iterdir() if p.is_file()}


class _UploadLock:
    """File-compatible lock with a separate, best-effort diagnostic snapshot."""
    def __init__(self, lock, diagnostic: Path):
        self._lock, self._diagnostic = lock, diagnostic

    def __getattr__(self, name):
        return getattr(self._lock, name)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if not self._lock.closed:
            try:
                try:
                    self._diagnostic.unlink(missing_ok=True)
                except OSError:
                    pass
            finally:
                self._lock.close()


def upload_holder_snapshot(paths: Paths) -> str:
    try:
        data = json.loads((paths.state / "upload.lock.info").read_text())
        pid, started = data["pid"], data["started"]
        if not isinstance(pid, int) or pid <= 0 or not isinstance(started, (int, float)) or not math.isfinite(started):
            raise ValueError
        try:
            os.kill(pid, 0)                # best effort: a pid that is gone left this snapshot behind (#777 arch 4)
        except ProcessLookupError:
            return "持有者未知（殘留快照）"
        except OSError:
            pass                           # it is there, we just may not signal it
        age = max(0, int(time.time() - started))
        return f"持鎖行程 PID {pid} 存活超過 {age} 秒，可能卡住（快照可能過期；見 docs/design-notes/777-push-deadline.md）"
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return "持有者未知（快照可能過期）"


@contextlib.contextmanager
def _sigterm_blocked():
    """SIGTERM held back for a few instructions (#777 C-5); a no-op where signals have no mask."""
    if not hasattr(signal, "pthread_sigmask"):
        yield
        return
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)


def acquire_upload_lock_nb(paths: Paths):
    """`hold_upload_lock(paths)` (non-blocking) with SIGTERM held back until the handle is
    the caller's: a signal between the flock and the return would otherwise leak the lock.
    A signal that lands in the block is raised on the way out, and the lock is closed first."""
    held = None
    try:
        with _sigterm_blocked():
            held = hold_upload_lock(paths)
    except BaseException:
        if held is not None:
            held.close()
        raise
    return held


def hold_upload_lock(paths: Paths, blocking: bool = False):
    """The upload lock, or None when somebody else has it.

    One lock for the background, a push and anything else that sends (review M1). The
    background and sync take it without waiting - if they cannot, somebody is already
    doing it. `push` waits, because its contract is "it is on Drive when this returns".
    """
    lock_path = paths.state / "upload.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock = open(lock_path, "a+")
    mode = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
    try:
        fcntl.flock(lock, mode)
    except OSError:
        lock.close()
        return None
    try:
        lock.truncate(0)      # #728 C-5: whatever the previous holder (a crash too) left is not ours
    except OSError:
        pass
    diagnostic = paths.state / "upload.lock.info"
    try:
        write_atomic(diagnostic, json.dumps({"pid": os.getpid(), "started": time.time()}))
    except OSError:
        pass
    return _UploadLock(lock, diagnostic)


def uploader_is_running(paths: Paths) -> bool:
    """Whether somebody holds the upload lock right now."""
    held = hold_upload_lock(paths)
    if held is None:
        return True
    held.close()
    return False


ALIVE_LOCK = "upload.alive.lock"     # #1065 C-1: fixed inode, never unlinked or replaced


def hold_alive(paths: Paths):
    """#1065 C-1: a shared lock on `upload.alive.lock`, held by a detached uploader for its whole run.

    Blocking: a probe holds the exclusive lock only for an instant. None when the file cannot be
    opened or locked; the caller then uploads as before, with nothing to show for it."""
    try:
        paths.state.mkdir(parents=True, exist_ok=True)
        fd = open(paths.state / ALIVE_LOCK, "a+")
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
    except OSError:
        release_alive(fd)
        return None
    return fd


def release_alive(fd) -> None:
    """#1065 r3: closing the shared alive lock is what releases it; an error from the close changes
    nothing for the caller (the upload goes on, or has already gone on)."""
    try:
        fd.close()
    except OSError:
        pass


def uploader_alive(paths: Paths) -> bool:
    """#1065 C-2: True when an uploader may be running - a shared holder of `upload.alive.lock`,
    the upload lock held (inline, `push`, or an older uploader), or a probe that could not tell.

    The probe is a non-blocking exclusive try on the fixed file, released at once. Any I/O error
    counts as "may be alive": callers then neither count a failure nor start another uploader."""
    try:
        paths.state.mkdir(parents=True, exist_ok=True)
        fd = open(paths.state / ALIVE_LOCK, "a+")
    except OSError:
        return True
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:              # BlockingIOError (a holder) or anything else: not provably idle
            release_alive(fd)
            return True
        fd.close()                   # closing releases the probe's lock; no separate unlock (#1065 r3)
    except OSError:
        return True                  # the release failed: the answer is unknown, so maybe alive
    return uploader_is_running(paths)


def _put_back_locked(paths: Paths, ulid: str, done: Path, folder: Path,
                     *, timeout: float | None = None) -> None:
    """Put `.done-<ulid>` back under `session_write_lock`; leave it on lock failure."""
    try:
        with session_write_lock(paths, ulid, timeout=timeout):
            _put_back(done, folder)
    except (StoreError, OSError):
        pass


def _outbox_pending(paths: Paths, ulid: str) -> bool:
    """Whether `ulid` is still waiting in outbox - either directly or claimed in `.done-<ulid>`."""
    return (paths.outbox / ulid).is_dir() or (paths.outbox / f".done-{ulid}").is_dir()


def restore_done(paths: Paths, selected: set[str] | None = None,
                 *, timeout: float | None = None) -> None:
    """Put back `.done-<ULID>` folders an uploader left behind, so they go again.

    Only by whoever has just taken the upload lock - the background, at the start of
    its run (review N6, T3-size E3): restoring one while another uploader is comparing
    it would have the two of them grabbing the same folder. It used to run from
    `outbox_ulids` after a quick try of the lock, and that try is what made a
    background starting at the same moment think somebody was running (T3-sec3 R6).
    """
    if not paths.outbox.exists():
        return
    if selected is not None:
        targets = [
            (ulid, paths.outbox / f".done-{ulid}")
            for ulid in selected
            if _ULID_NAME.fullmatch(ulid) and (paths.outbox / f".done-{ulid}").is_dir()
        ]
    else:
        targets = [
            (done.name[len(".done-"):], done)
            for done in paths.outbox.glob(".done-*")
        ]
    if not targets:
        return
    budget = lock_timeout() if timeout is None else max(0.0, timeout)
    end = time.monotonic() + budget
    for ulid, done in targets:
        if _ULID_NAME.fullmatch(ulid):
            _put_back_locked(paths, ulid, done, paths.outbox / ulid,
                             timeout=max(0.0, end - time.monotonic()))
        else:
            _put_back(done, paths.outbox / ulid)


def _restorable_old(paths: Paths) -> dict[str, Path]:
    """`.old-<ULID>` with no `outbox/<ULID>` and no stage in flight (`.tmp-<ULID>`): {ULID: folder}.

    What a `stage` that crashed between its two renames leaves - the previous complete entry.
    `outbox_ulids` puts these back; a read-only caller (`outbox_folders`) only names them.
    A `.old-` with a `.tmp-` beside it is not this shape: it is F1, reported by
    `_swap_remnants` and finished by the `stage` that follows (design #640)."""
    found = {}
    if paths.outbox.exists():
        for old in paths.outbox.glob(".old-*"):
            ulid = old.name[len(".old-"):]
            if not (paths.outbox / ulid).exists() and not (paths.outbox / f".tmp-{ulid}").exists():
                found[ulid] = old
    return found


def _swap_remnants(paths: Paths) -> dict[str, Path]:
    """F1: `outbox/<ULID>` gone, `.old-<ULID>` a folder and `.tmp-<ULID>/session.md` a file.

    What a `stage` killed between `folder.rename(old)` and `tmp.rename(folder)` leaves.
    The newest complete version is the staging folder (session.md is written and fsynced
    before the swap); `.old-` is the version it replaced. Read-only: the readers report
    this shape and the next `stage` finishes it (`_finish_crashed_swap`); a plain `.old-`
    (no `.tmp-`) stays `_restorable_old`'s and is still put back by `outbox_ulids`
    (design #640 C-1 / C-2)."""
    found: dict[str, Path] = {}
    if paths.outbox.exists():
        for tmp in paths.outbox.glob(".tmp-*"):
            ulid = tmp.name[len(".tmp-"):]
            if (not (paths.outbox / ulid).exists()
                    and (paths.outbox / f".old-{ulid}").is_dir()
                    and (tmp / "session.md").is_file()):
                found[ulid] = tmp
    return found


def _finish_crashed_swap(paths: Paths, ulid: str, folder: Path, tmp: Path, old: Path) -> None:
    """Finish F1 for this ULID before `stage` deletes anything: `.tmp-` becomes the entry.

    Only `stage` does this (design #640 2.1 (2)); the readers never rename. A rename that
    fails is complete only when it was another finisher that did it - `.tmp-` is gone and
    `folder` is a directory - and then `.old-` is cleared the same way. Anything else (the
    entry is somebody else's version, the staging folder is still there) raises StoreError
    and leaves `.old-` and `.tmp-` alone: a lost write is worse than a failed stage
    (design #640 C-6 / C-7; the protection is for this call only, see L-2)."""
    if ulid not in _swap_remnants(paths):
        return
    try:
        tmp.rename(folder)
    except OSError as e:
        if tmp.exists() or not folder.is_dir():
            raise StoreError(
                f"{ulid} 的 outbox 殘骸補不完（.tmp- 挪不進 outbox/<ULID>）：{e}") from None
    shutil.rmtree(old, ignore_errors=True)


def outbox_ulids(paths: Paths, selected: set[str] | None = None) -> set[str]:
    """The ULIDs waiting in the outbox. Never touches the upload lock (T3-sec3 R6).

    Only an entry named exactly after its ULID counts; a plain `.old-` is put back here,
    while the F1 shape (`.old-` plus `.tmp-`) is reported by `_swap_remnants` and finished
    by `stage` (design #640)."""
    if not paths.outbox.exists():
        return set()
    wanted = None if selected is None else {u for u in selected if _ULID_NAME.fullmatch(u)}
    for ulid, old in _restorable_old(paths).items():
        if wanted is None or ulid in wanted:
            old.rename(paths.outbox / ulid)   # a stage crashed mid-swap: keep the previous complete entry
    if wanted is not None:
        return {u for u in wanted if (paths.outbox / u).is_dir()}
    return {p.name for p in paths.outbox.iterdir() if p.is_dir() and not p.name.startswith(".")}


OUTBOX_SINCE_FILE = ".since"


def outbox_since(folder: Path) -> float | None:
    """Epoch seconds since this entry has continuously waited in the outbox.

    Reads `.since` if it holds a finite float; otherwise falls back to the folder's
    `st_mtime` (pre-upgrade entries or corrupt marker). Returns `None` if `stat` fails.
    """
    try:
        raw = (folder / OUTBOX_SINCE_FILE).read_text(encoding="ascii").strip()
        val = float(raw)
        if math.isfinite(val):
            return val
    except (OSError, ValueError, UnicodeError, TypeError):
        pass
    try:
        return folder.stat().st_mtime
    except OSError:
        return None


def outbox_folders(paths: Paths) -> dict[str, Path]:
    """`waiting_ulids` without any repair: {ULID: the folder that holds its entry}.

    A plain entry first, then a `.old-` that `outbox_ulids` would put back, then a
    `.done-` set aside, and last F1's `.tmp-` (the newest complete version; `_swap_remnants`).
    Nothing is renamed - for the commands that must not touch the outbox (`migrate
    inventory`) and for indexing the newest version the outbox holds (design #640 C-5)."""
    found: dict[str, Path] = {}
    if not paths.outbox.exists():
        return found
    for p in paths.outbox.iterdir():
        if p.is_dir() and not p.name.startswith("."):
            found[p.name] = p
    for ulid, old in _restorable_old(paths).items():
        found.setdefault(ulid, old)
    for ulid, done in _set_aside(paths).items():
        found.setdefault(ulid, done)
    for ulid, tmp in _swap_remnants(paths).items():
        found.setdefault(ulid, tmp)
    return found


def _set_aside(paths: Paths) -> dict[str, Path]:
    """`.done-<ULID>` with no `outbox/<ULID>` next to it: {ULID: folder}.

    Either an uploader comparing it right now, or one that died between the rename and
    the comparison (T3-final4 K1). Until an uploader has confirmed it, that version is
    not on Drive as far as anybody else knows - and only the lock holder may put it
    back (`restore_done`), so everybody else reads it where it is.
    """
    if not paths.outbox.exists():
        return {}
    return {d.name[len(".done-"):]: d for d in paths.outbox.glob(".done-*")
            if d.is_dir() and not (paths.outbox / d.name[len(".done-"):]).exists()}


def parked_ulids(paths: Paths) -> set[str]:
    """IDs parked after a `stale-base` refusal whose outbox entry is still unchanged (#880 §4.2).

    Read-only and lock-free. A missing, corrupt or invalid file reads as empty (fail-open).
    """
    from agora import outbox_parked
    status, parked = outbox_parked.read(paths.state)
    if status != "ok" or not parked:
        return set()
    found: set[str] = set()
    for ulid, row in parked.items():
        md5, base, remote = row.get("md5"), row.get("base"), row.get("remote")
        if not (outbox_parked.is_hex32(md5) and outbox_parked.is_hex32(base) and outbox_parked.is_hex32(remote)):
            continue
        folder = paths.outbox / ulid
        if not folder.is_dir():
            continue
        cur_md5 = _outbox_session_md5(folder)
        if cur_md5 is None or cur_md5 != md5:
            continue
        if update_base(folder) != base:
            continue
        found.add(ulid)
    return found


def waiting_ulids(paths: Paths) -> set[str]:
    """Everything not yet confirmed on Drive: the outbox, what was set aside, and F1 (K1).

    For the commands that do not send - starting the uploader, the reminders, sync
    keeping its hands off the mirror. The ones that send hold the lock, put the set-aside
    ones back first, and use `outbox_ulids`. F1 (a `.old-` and a complete `.tmp-`, no
    entry; `_swap_remnants`) counts: its newest version is in `.tmp-` and Drive has not
    confirmed it (design #640 C-1)."""
    return outbox_ulids(paths) | set(_set_aside(paths)) | set(_swap_remnants(paths))


def index_file(index: "Index", session_md: Path) -> None:
    """Index one session.md under its ULID. Raises on an unreadable one."""
    hdr, body = h.split_document(session_md.read_text(encoding="utf-8"))
    index.put(session_md.parent.name, md5_file(session_md), hdr, body)


def _stale_raw_files(mirror: Path, keep_name: str) -> list[Path]:
    """The mirror's `raw-*` files that a new raw replaces, keeping `keep_name`.

    Not another process's `copy_atomic` staging file (`raw-<md5>.json<random>.tmp`): it is
    that process's half-written copy, renamed in when it is done.
    """
    return [other for other in mirror.glob("raw-*")
            if other.name != keep_name and not other.name.endswith(".tmp")]


def remember(paths: Paths, folder: Path, index: "Index | None" = None, ulid: str | None = None) -> None:
    """Put a session we just wrote into the local mirror and index right away.

    The whole session, not just the reading version: the raw too, so a session written
    here can be rescued after another machine deletes it (change local-first-writes,
    「本機保留完整的一份」). A raw that is already there with the same name and size is
    left alone - sync calls this for every outbox entry on every run - and the ones the
    new header replaced are cleaned up, so a session does not keep both versions.

    `ulid` is for a folder not named after its session (a set-aside `.done-`, K1).
    """
    mirror = paths.mirror / (ulid or folder.name)
    mirror.mkdir(parents=True, exist_ok=True)
    # Atomic: a sync in another process indexes this same outbox entry into this same mirror
    # file, and a plain copy lets one of them read the other's half-written (#222).
    copy_atomic(folder / "session.md", mirror / "session.md")
    raw = (h.agora_of(read_entry(folder)).get("raw") or {})
    if raw and (name := raw_name(raw)) and (folder / name).is_file():
        wanted, target = folder / name, mirror / name
        if not (target.is_file() and target.stat().st_size == wanted.stat().st_size):
            copy_atomic(wanted, target, utf8=True)
        for other in _stale_raw_files(mirror, name):
            other.unlink(missing_ok=True)
    try:
        index_file(index or Index(paths), mirror / "session.md")
    except sqlite3.Error as e:
        # The session is already whole in the outbox and the mirror; the index is a cache, so a
        # lost index write must not turn a saved import into a failed one (#222). A marker is
        # left for `sync` to index it again - before its throttle and offline returns, since
        # the next import looks the source up in the index and must find this one.
        pending = paths.cache / PENDING_INDEX
        pending.mkdir(parents=True, exist_ok=True)
        (pending / mirror.name).touch()     # empty: no staging file for `index_pending` to trip on
        warn(f"索引更新失敗（{e}），Session 已存好，已留標記，下次 sync 會補進索引：{mirror.name}")


def index_pending(paths: Paths, index: "Index", warn=warn) -> None:
    """Index again the sessions `remember` could not (#222): one marker each, gone once it is in.

    Only the local mirror and index are touched, so this runs on every `sync`, throttled or
    offline. A failure leaves the marker for the next time.
    """
    pending = paths.cache / PENDING_INDEX
    if not pending.is_dir():
        return
    for marker in sorted(pending.iterdir()):
        if not _ULID_NAME.fullmatch(marker.name):
            continue
        md = paths.mirror / marker.name / "session.md"
        try:
            if md.is_file():
                index_file(index, md)
        except sqlite3.OperationalError as e:
            warn(f"索引還是寫不進去（{e}），下次再補：{marker.name}")
            break       # the lock is held by someone else; the next marker would wait just as long
        except sqlite3.Error as e:
            warn(f"索引還是寫不進去（{e}），下次再補：{marker.name}")
            continue    # this one's own trouble: the others may still go in, and its marker stays
        except (h.HeaderError, OSError, UnicodeDecodeError):
            # the mirror copy is unreadable; the marker would never clear
            warn(f"mirror 裡的 Session 讀不到，標記不留：{marker.name}")
        marker.unlink(missing_ok=True)


def pending_index_count(paths: Paths) -> int:
    """How many written sessions the index has not taken yet (#610): one ULID marker each.

    Read only: no directory is 0, and a file whose name is not a ULID is not a marker.
    """
    pending = paths.cache / PENDING_INDEX
    if not pending.is_dir():
        return 0
    return sum(1 for marker in pending.iterdir() if _ULID_NAME.fullmatch(marker.name))


def _index_outbox(paths: Paths, index: "Index") -> None:
    """Sessions still waiting in the outbox are searchable here, marked as not uploaded.

    The set-aside ones too (K1): Drive may still have an older version, and the sync
    that just mirrored it must not be the last word, or the next edit starts from it.
    `outbox_folders` also names F1's `.tmp-`, the newest complete version a crashed
    stage left - index that one, not the `.old-` it replaced (design #640 C-4).
    """
    for ulid, folder in outbox_folders(paths).items():
        try:
            remember(paths, folder, index, ulid)
        except (h.HeaderError, OSError, UnicodeDecodeError):
            continue   # e.g. the uploader just put it back or finished with it


def _entry_bytes(folder: Path) -> bytes:
    """One copy of the entry's session.md; HeaderError if it cannot be read.

    The uploader wants the bytes it hashed, the rest of the code wants the header;
    both read here and parse through `_entry_header`, so the two never disagree about
    what a readable entry is (review W1).
    """
    try:
        return (folder / "session.md").read_bytes()
    except OSError as e:
        raise h.HeaderError(str(e)) from None


def _entry_header(folder: Path, data: bytes) -> tuple[dict, str | None]:
    """The header and the raw it names, from these exact bytes.

    As strict as `read_entry` always was (review W1): a `raw` that is not a mapping, or
    that has no `file`, is a broken entry - HeaderError, never an AttributeError that
    escapes `upload_batch` and stops the whole round. The raw it names has to be there
    too, or the session would go up pointing at a file Drive does not have.
    """
    try:
        # `read_text()` used to turn CRLF/CR into LF before parsing; keep that for the header
        # (the bytes sent and hashed stay exactly what is in the file).
        text = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        hdr, _ = h.split_document(text)
        raw = h.agora_of(hdr).get("raw")
        name = None
        if raw:
            name = raw_name(raw)
            if not (folder / name).is_file():
                raise h.HeaderError(f"缺少 {name}")
    except (OSError, UnicodeDecodeError, AttributeError, KeyError, TypeError, StoreError) as e:
        raise h.HeaderError(str(e)) from None
    return hdr, name


def read_entry(folder: Path) -> dict:
    """The header of an outbox entry; HeaderError if it is unreadable or incomplete."""
    return _entry_header(folder, _entry_bytes(folder))[0]


def _push_session_md_only(drive: Drive, paths: Paths, ulid: str, listed: dict | None,
                          data: bytes, digest: str, *,
                          base: tuple | None = None, override: str | None = None) -> bool:
    """A session with no raw (a merge): session.md alone, then Drive's own md5 decides.

    `listed` is the listing the caller already made (C-7, J-695-35): an unmanaged session is
    decided from it, so this costs no directed look that main does not make.

    #810 C-8: that listing also says whether Drive already has this very session.md. The
    same bytes up there are the published version (session.md is the completion marker), so
    there is nothing to send - and no copy, which is the bytes this push used to spend. The
    directed check after it is still made, on the same rule as before. With no listing there
    is no md5 to compare with, and session.md goes as it always did.

    #800 C-800-14: `data` is the one read of the mirror's session.md and `digest` its md5.
    What goes up is a copy of those bytes in a batch dir (as `_push_chunked` does), not the
    mirror file read again, so a mirror replaced meanwhile cannot make Drive get bytes that
    the check below does not compare with.
    """
    from agora import publish          # function-local: publish imports this module
    with drive.stage("列表"):
        publish.refuse_mirror(drive, paths, ulid, digest, listed,
                              base=base, snapshot=data, override=override)
    need_upload = listed is None or listed.get("session.md") != digest        # #810 C-8
    if need_upload:
        where = paths.state / f"pushbatch-{os.getpid()}"     # not `batch-*`: the uploader sweeps those
        shutil.rmtree(where, ignore_errors=True)
        try:
            try:
                where.mkdir(parents=True)
                _write_file(where / "session.md", data)
            except OSError as e:
                raise StoreError(f"{ulid} 的 session.md 暫存寫不出去，不傳：{e}") from None
            with drive.stage("copy session.md"):
                drive.upload(where / "session.md", ulid, "session.md")
            _fault("after-session-upload")
        finally:
            shutil.rmtree(where, ignore_errors=True)
    with drive.stage("確認列表"):
        remote = drive.list_one(ulid)
    if remote.get("session.md") != digest:
        raise StoreError(f"{ulid} 的 session.md 在 Drive 上的 md5 不符")
    return need_upload


def _push_chunked(drive: Drive, paths: Paths, folder: Path, ulid: str, data: bytes, raw: dict,
                  *, on_drive: dict[str, str] | None = None,
                  base: tuple | None = None, override: str | None = None) -> bool:
    """Send one mirrored `chunks/1` session: the segments Drive lacks, then session.md.

    `data` is the one read of session.md this push works from: `raw` (the manifest) was
    parsed out of those very bytes, the batch dir gets those bytes, and the check at the end
    compares Drive with their md5 - the same rule as the uploader's `documents` snapshot
    (#130). A `stage` landing meanwhile cannot make a session.md go up with a manifest it
    does not belong to.

    Like the uploader (design B.5, 3.17): the missing segments are cut from the whole raw
    in the mirror into a batch dir, stamped with the current time, and go in **one**
    `copy --files-from` - not one call per segment, which for an 800 MB session would be
    ~195 calls - then session.md in another. Drive's own md5s decide afterwards: session.md
    and every segment. Nothing else goes (R7).

    #810 C-8: `on_drive` also says whether Drive already has this very session.md. The same
    bytes up there are the version being published, so session.md is not copied again -
    that copy is the 39.5 MB a "it is already on Drive" push used to spend. The segments
    Drive lacks still go (content-addressed, as before), and the directed check after them
    is still made.
    """
    whole = folder / raw_name(raw)
    manifest = raw_segments(raw)
    digest = hashlib.md5(data).hexdigest()
    from agora import publish          # #695 C-6/C-7: the same directed listing decides whether it is managed
    if on_drive is None:
        try:
            with drive.stage("列表"):
                on_drive = drive.list_one(ulid)
        except RemoteStop:
            raise
        except StoreError as e:
            if e.returncode == 3 or "directory not found" in str(e):
                on_drive = {}               # the session is not there (a revive): all of it goes
            else:
                publish.unverified_if_seen(paths, [ulid])   # C-7: Drive cannot be read; 8 if a lease was seen here
                raise
    publish.refuse_mirror(drive, paths, ulid, digest, on_drive,
                          base=base, snapshot=data, override=override)
    needed = {seg["file"] for seg in manifest if on_drive.get(seg["file"]) != seg["md5"]}
    same = on_drive.get("session.md") == digest          # #810 C-8
    if not whole.is_file():
        if needed:
            raise StoreError(f"標頭指到的 {whole.name} 本機沒有，Drive 上的段又不齊，不傳半套")
        if same:
            warn(f"{ulid} 標頭指到的 {whole.name} 本機沒有；Drive 上已經是同一份 session.md、段也在，不傳")
        else:
            warn(f"{ulid} 標頭指到的 {whole.name} 本機沒有；Drive 上的段都在，只傳 session.md")
    where = paths.state / f"pushbatch-{os.getpid()}"     # not `batch-*`: the uploader sweeps those
    shutil.rmtree(where, ignore_errors=True)
    try:
        target = where / ulid
        target.mkdir(parents=True)
        if not same:
            _write_file(target / "session.md", data)
        try:
            if needed:
                _cut_segments(whole, target, manifest, needed, drive=drive)
        except ValueError as e:
            raise StoreError(f"{ulid} 切段失敗（{e}），不傳") from None
        for path in where.rglob("*"):
            if path.is_file():
                os.utime(path, None)
        if needed:
            with drive.stage("copy raw"):
                _copy_batch(drive, paths, [f"{ulid}/{name}" for name in sorted(needed)], source=where)
        _fault("after-segment-upload")
        if not same:
            with drive.stage("copy session.md"):
                _copy_batch(drive, paths, [f"{ulid}/session.md"], source=where)
            _fault("after-session-upload")
    finally:
        shutil.rmtree(where, ignore_errors=True)
    with drive.stage("確認列表"):
        remote = drive.list_one(ulid)
        drive.check_deadline()
    if remote.get("session.md") != digest:
        raise StoreError(f"{ulid} 的 session.md 在 Drive 上的 md5 不符")
    if any(remote.get(seg["file"]) != seg["md5"] for seg in manifest):
        raise StoreError(f"{ulid} 的段在 Drive 上缺或 md5 不符")
    return not same


def push_mirror(drive: Drive, paths: Paths, ulid: str, header: dict,
                listed: dict | None = None, *, listed_is_directed: bool = False,
                override: str | None = None) -> None:
    """Send one mirrored session up: `session.md` and, for a raw, its segments.

    session.md is read once here; the raw block that decides what to send is parsed from
    those bytes, not from `header` (which the caller read earlier). `listed` is the caller's
    listing of this session, if it has one (see `_push_session_md_only`)."""
    base = _index_base(paths, ulid, drive)
    folder = paths.mirror / ulid
    try:
        data = (folder / "session.md").read_bytes()
        raw = _raw_block(data)
    except (OSError, h.HeaderError, UnicodeDecodeError) as e:
        raise StoreError(f"{ulid} 的 session.md 讀不了：{e}") from None
    digest = hashlib.md5(data).hexdigest()
    kind = raw_kind(raw)
    if kind == "chunks":
        uploaded = _push_chunked(
            drive, paths, folder, ulid, data, raw,
            on_drive=listed if listed_is_directed else None,
            base=base, override=override,
        )
    elif kind == "none":
        uploaded = _push_session_md_only(
            drive, paths, ulid, listed, data, digest,
            base=base, override=override,
        )
    else:
        raise StoreError(f"{ulid}：{LEGACY_RAW_MESSAGE}")      # never write the old layout back
    if uploaded and base[0] == "row":
        hdr, body = h.split_document(data.decode("utf-8"))
        record_pushed(paths, ulid, base[1], digest, hdr, body, drive)


def mirror_one(paths: Paths, drive: Drive, index: "Index", ulid: str,
               files: dict) -> dict | None:
    """Put one session Drive has into the mirror and the index (sync and pull, once).

    None means it is not whole yet: its header names a raw (or segments) that are
    missing or have another md5, so the half-written session.md leaves the mirror and
    the index (G3). The caller words that case its own way. A raw this version does
    not read is not "not whole yet": the session stays, with its raw unusable.
    """
    local = paths.mirror / ulid / "session.md"
    if not (local.exists() and md5_file(local) == files.get("session.md")):
        drive.download(ulid, "session.md", local)
    hdr, body = h.split_document(local.read_text(encoding="utf-8"))
    # False: the raw is not whole on Drive yet - out of the mirror and the index (G3).
    # None: a raw this version does not read (legacy / unknown layout) - kept and
    # indexed like any other session, only its raw is unusable (design C.3, E.1).
    if raw_state(h.agora_of(hdr).get("raw"), files) is False:
        local.unlink(missing_ok=True)
        index.drop(ulid)
        return None
    index.put(ulid, files.get("session.md"), hdr, body)
    return hdr


UPDATE_MARK = ".update"      # written when the session is an existing id (review N4)


#: The `.update` format from #695 C-6/C-7: UTF-8 JSON, so the base travels with the entry.
UPDATE_VERSION = 1
_MD5 = re.compile(r"[0-9a-f]{32}\Z")


def _parse_update(text: str) -> tuple[str, str | None]:
    """(kind, base_md5) of a `.update` text. Plain text is the old format: base unknown (None)."""
    if text.lstrip().startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            return "", None
        if not isinstance(data, dict) or data.get("version") != UPDATE_VERSION:
            return "", None
        kind, base = data.get("kind"), data.get("base_md5")
        if not isinstance(kind, str) or not (base is None or (isinstance(base, str) and _MD5.match(base))):
            return "", None
        return kind, base
    return text.strip(), None


#: The per-session write lock (#684 C-10 2), kept here since #946 so that the uploader takes the same
#: lock the writers take. `cas_edit` re-exports these names and adds its test hook on top.
LOCK_TIMEOUT_ENV = "AGORA_EDIT_LOCK_TIMEOUT"
DEFAULT_LOCK_TIMEOUT = 10.0
LOCK_POLL_S = 0.02


class EditLockTimeout(StoreError):
    """The per-session write lock stayed held by someone else for the whole wait (C-10 2)."""


def lock_timeout() -> float:
    """Seconds to wait for the write lock: `AGORA_EDIT_LOCK_TIMEOUT`, default 10 (0 = try once)."""
    raw = os.environ.get(LOCK_TIMEOUT_ENV, "").strip()
    if not raw:
        return DEFAULT_LOCK_TIMEOUT
    try:
        return max(float(raw), 0.0)
    except ValueError:
        raise InputError(f"{LOCK_TIMEOUT_ENV} 要是秒數（數字），現在是 {raw!r}") from None


@contextlib.contextmanager
def session_write_lock(paths: Paths, ulid: str, *, timeout: float | None = None) -> Iterator[None]:
    """Hold `edit-locks/<ulid>.lock` exclusively: one fixed inode, flock with a bounded wait."""
    budget = lock_timeout() if timeout is None else timeout
    lock_dir = paths.state / "edit-locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock = open(lock_dir / f"{ulid}.lock", "a+", encoding="utf-8")
    try:
        with stage_timing.stage("session_lock"), stage_timing.span("session_lock"):
            deadline = time.monotonic() + budget
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as e:
                    if e.errno not in (errno.EAGAIN, errno.EWOULDBLOCK):
                        raise StoreError(f"寫入鎖失敗（errno {e.errno}）：{e}") from e
                    if time.monotonic() >= deadline:
                        raise EditLockTimeout(
                            f"agora:{ulid} 的寫入鎖被別的寫入占住超過 {budget:g} 秒，這次沒有寫入") from None
                    time.sleep(LOCK_POLL_S)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
    finally:
        lock.close()


def session_has_pending(paths: Paths, ulid: str) -> bool:
    """Avoid locking for pending entries; recheck under lock before treating one as clear."""
    def exists() -> bool:
        for name in (f".old-{ulid}", f".tmp-{ulid}", f".done-{ulid}", ulid):
            try:
                (paths.outbox / name).lstat()
            except FileNotFoundError:
                continue
            return True
        return False

    try:
        if exists():
            return True
        with session_write_lock(paths, ulid, timeout=0):
            return exists()
    except (OSError, StoreError):
        return True


def mark_update(folder: Path, kind: str = "", base_md5: str | None = None, *,
                sent_md5: str | None = None) -> None:
    """Say that this entry overwrites a session Drive already has, and what kind of write
    it is (`continue` for one; an edit is not a relation and keeps X's own).

    Decided by the writer, in the foreground, because by the time an uploader sees the
    folder `remember` has already put every new session in the index - judging there
    would treat every fresh import as an update, and those are not on Drive yet, so
    they would never be sent (review N4). The kind matters only if that session is gone
    by the time we send: the edit is then saved as a session of its own, and what it is
    depends on which command wrote it (review G2).

    `stage(..., update=True, kind=...)` writes the same thing before the swap, so a
    caller that already knows does not have to come back for it (P13); this stays for
    the callers that decide afterwards.

    `base_md5` is the md5 of the Drive `session.md` this version was written over (#695
    C-6); None means unknown. Used for stale-base checking on both managed and unmanaged
    `.update` entries (publish.py, #880).

    `sent_md5` (#946) is the md5 of a `session.md` the uploader has put on Drive for this
    entry's base, before it is confirmed; None means none was sent.
    """
    folder.mkdir(parents=True, exist_ok=True)
    _write_marker(folder, kind, base_md5, sent_md5)


def marker_text(kind: str, base_md5: str | None, sent_md5: str | None = None) -> str:
    """The `.update` text. `sent_md5` is written only when there is one (#946), so an entry
    without it reads exactly as before."""
    body = {"version": UPDATE_VERSION, "kind": kind, "base_md5": base_md5}
    if sent_md5 is not None:
        body["sent_md5"] = sent_md5
    return json.dumps(body, ensure_ascii=False)


def _write_marker(folder: Path, kind: str, base_md5: str | None, sent_md5: str | None = None) -> None:
    _write_file(folder / UPDATE_MARK, marker_text(kind, base_md5, sent_md5).encode("utf-8"))


def _update_text(folder: Path) -> str | None:
    try:
        return (folder / UPDATE_MARK).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def update_kind(folder: Path) -> str:
    """What the writer said it was (`""` when it did not say)."""
    text = _update_text(folder)
    return "" if text is None else _parse_update(text)[0]


def update_base(folder: Path) -> str | None:
    """The base md5 the entry was written over, or None: unknown, old format, or no marker."""
    text = _update_text(folder)
    return None if text is None else _parse_update(text)[1]


def update_sent(folder: Path) -> str | None:
    """The md5 an uploader put on Drive for this entry's base and has not yet confirmed (#946),
    or None: none recorded, unreadable, or not a valid md5. Read with `_parse_update`'s rules."""
    text = _update_text(folder)
    if text is None or not text.lstrip().startswith("{"):
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("version") != UPDATE_VERSION:
        return None
    sent = data.get("sent_md5")
    return sent if isinstance(sent, str) and _MD5.match(sent) else None


def _is_update(folder: Path) -> bool:
    return (folder / UPDATE_MARK).exists()


def never_confirmed(paths: Paths, ulid: str) -> bool:
    """Whether Drive has never confirmed this id (change local-first-writes,
    「寫回還沒被 Drive 確認過的 Session 不算更新既有 id」).

    An outbox entry without `.update` is one nobody ever said Drive already had, and
    still being there is the rest of the answer: it never got there. Writing such a
    session back - a continue's `_finish`, an `edit`, an import that updates the same
    id - is still a *new* session, and marking it `.update` sent the uploader looking
    for an id Drive never heard of, which it then saved as a session of its own
    (design「還沒被 Drive 確認過的 Session，寫回時不算更新既有 id」).

    A `.done-<ULID>` next to it means an uploader is comparing that very id right now,
    and then we cannot tell what Drive has: no exemption. `.old-<ULID>` is the entry too:
    `stage` renames the old one aside for a moment before moving the new one in, so during
    a swap - or after a stage that died in that window - `outbox/<ULID>` alone is not the
    whole answer, and reading it that way brought the bug back (C11). This is read before
    `stage`, which swaps the entry for a fresh folder that never has the marker.
    """
    if (paths.outbox / f".done-{ulid}").exists():
        return False                     # somebody is comparing this id right now
    folder = paths.outbox / ulid
    if not folder.is_dir():
        folder = paths.outbox / f".old-{ulid}"
    if not folder.is_dir():
        return False
    return not _is_update(folder)


class _Listing(dict):
    """{ulid: {file name: md5}} that also knows each folder's Drive ID (`.ids`)."""

    def __init__(self):
        super().__init__()
        self.ids: dict[str, str] = {}
        self.mtimes: dict[str, dict[str, str]] = {}      # {ulid: {name: ModTime}}, for the cleanup grace
        self.taken_at: float | None = None               # #835 C-6: when the listing came back
        self.file_ids: dict[str, dict[str, str]] = {}    # #1069: {ulid: {file name: file ID}}; no entry = unknown


def _ids_of(drive: Drive, listing: "_Listing", ulids, say) -> dict[str, str]:
    """The folder IDs of `ulids`: from the listing, and for the ones it did not carry,
    from one `--dirs-only` call. Whoever has no ID after that is missing from the
    result - and whoever needs the ID then fails closed (#164, 2.1)."""
    have = getattr(listing, "ids", {})        # a plain dict (a test double) has none
    ids = {u: have[u] for u in ulids if u in have}
    missing = [u for u in ulids if u not in ids]
    if missing:
        try:
            extra = drive.folder_ids()
        except RemoteStop:
            raise
        except StoreError as e:
            say(f"補查資料夾 ID 失敗：{e}")
            extra = {}
        ids.update({u: extra[u] for u in missing if u in extra})
    return ids


def _listing_with_md5(drive: Drive):
    """Drive's file list with md5s (and the folder IDs, `.ids`), or the error that stopped us.

    A `None` inside it means Drive has no `sessions/` at all - not a failure, and not
    evidence of a deletion (N12). Whoever needs to tell「離線」from「空的」looks at the
    type, which is why the error comes back instead of being swallowed.
    """
    try:
        return drive.list_sessions_with_ids()
    except RemoteStop:
        raise                  # the budget is not "Drive cannot be listed": never hand it back as a value
    except StoreError as e:
        return e


@dataclass
class _Look:
    """What one directed look at a folder said (#152, #155).

    `there` is True when rclone listed the folder, False when it says the folder
    itself is not there (rc=3, or the words older rclone builds print), and None when
    the look failed and says nothing either way. `files` is empty unless `there` is
    True, and an empty `files` is not proof of anything (V6). `mtimes` is
    `{file name: ModTime}` for what rclone dated (#787 C-2(b)); a name it did not
    date is simply not in there, and an undated segment is kept, never deleted.
    """
    there: bool | None
    files: dict[str, str]
    error: StoreError | None = None
    mtimes: dict[str, str] = field(default_factory=dict)
    file_ids: dict[str, str] = field(default_factory=dict)   # #1069: {file name: file ID}, {} = unknown


#: #600: how much of one sync may go to asking Drive about sessions the listing left out.
MISSING_LOOKS_MAX = 30        # at most this many directed looks in one round
MISSING_LOOK_BUDGET_S = 20    # ... or this many seconds, whichever comes first
LOOK_TIMEOUT_S = 10           # one directed look gives up after this long (a failed look, not a deletion)
CONFIRM_LOOK_TIMEOUT_S = 60   # one confirmation look gives up after this long (#787 C-2(a)): its cost is a resend
#: #787 C-9 (D-68): a stage that has to ask Drive about at most this many entries asks one by
#: one; more than this and that stage keeps `main`'s single whole listing. Part of the promise,
#: not a setting: there is no environment variable for it (D-68).
DIRECTED_BATCH_MAX = 16
MISSING_CURSOR = "missing-look"       # <state>/: the last ULID asked, so the next round carries on after it
MISSING_LOCK = "missing-look.lock"    # <state>/: only one process asks at a time


def missing_looks_max() -> int:
    """`AGORA_MISSING_LOOKS`: directed looks per sync round (default 30)."""
    return _env_positive_int("AGORA_MISSING_LOOKS", MISSING_LOOKS_MAX)


def missing_look_budget() -> int:
    """`AGORA_MISSING_LOOK_SECONDS`: seconds a sync round may spend on those looks (default 20)."""
    return _env_positive_int("AGORA_MISSING_LOOK_SECONDS", MISSING_LOOK_BUDGET_S)


def look_timeout() -> int:
    """`AGORA_LOOK_TIMEOUT_SECONDS`: seconds one directed look may take (default 10)."""
    return _env_positive_int("AGORA_LOOK_TIMEOUT_SECONDS", LOOK_TIMEOUT_S)


def confirm_look_timeout() -> int:
    """`AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS`: seconds one confirmation look may take (default 60).

    Its own setting, not `AGORA_LOOK_TIMEOUT_SECONDS`: that budget guards a speculative
    look whose failure costs a round, while a failed confirmation look sends the whole
    version again (#787 C-2(a), design §6). Still bounded: the background uploader has
    no deadline of its own (design §1).
    """
    return _env_positive_int("AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS", CONFIRM_LOOK_TIMEOUT_S)


def directed_batch(count: int) -> bool:
    """`count <= DIRECTED_BATCH_MAX` (#787 C-9): may this stage ask Drive one entry at a time?

    `count` is how many things *this stage* has to ask Drive about - the confirmation's
    `len(entries)` (updates and new sessions together), the pre-copy stages' number of
    updates - never `selected`, and never the count the round started with. The constant
    is read here, at call time, so a test can lower it and walk the boundary; it is not a
    setting (D-68: the limit is part of the promise, so it has no environment variable).
    """
    return count <= DIRECTED_BATCH_MAX


def _tick() -> float:
    """The clock the look budget runs on; a test swaps it."""
    return time.monotonic()


def _look_at(drive: Drive, ulid: str, timeout: float | None) -> _Look:
    """One look at `sessions/<ulid>`: the one place that tells「不存在」from a failed look.

    `timeout` is the caller's: how much a failed look of this kind costs decides its
    budget (`_directed_look` for the speculative ones, `_confirmation_look` for #787's
    confirmation). rclone says a folder is not there with rc=3 (and, in builds that do
    not set the status, with "directory not found"). Everything else that goes wrong is
    a look that failed, never a deletion: not seeing is not seeing it gone (V6). That
    includes rclone exiting 0 with output `list_one` cannot read (#607 C-4), and output
    that is not decodable text: `Drive._run` answers a StoreError for it, so this is a
    failed look too (#634 C-1, C-8).
    """
    try:
        files = drive.list_one(ulid, timeout=timeout)
        return _Look(True, files, None, getattr(files, "mtimes", {}), getattr(files, "file_ids", {}))
    except RemoteStop:
        raise                       # #744 C-5: the command's budget is gone - not "failed", never "gone"
    except StoreError as e:
        # The fake says the same words with rc=1; a real rclone can answer either way.
        if e.returncode == 3 or "directory not found" in str(e):
            return _Look(False, {}, e)
        return _Look(None, {}, e)


def _directed_look(drive: Drive, ulid: str) -> _Look:
    """A speculative look (#600's missing check, #152/#155, leases, `cache.push`).

    Its failure only means "find out next round", so it may take `look_timeout()`.
    """
    return _look_at(drive, ulid, look_timeout())   # a bad value is a setting error: raise, never "not seen"


def _confirmation_look(drive: Drive, ulid: str) -> _Look:
    """The look that confirms a push (#787 C-2): one `list_one`, `confirm_look_timeout()`.

    Same reading as `_directed_look`; only the budget is its own, because a failed
    confirmation look costs the whole version again. PR-3's two pre-copy checks use it
    too (`_prepare_updates`, C-13): their failure costs the same whole version.
    """
    return _look_at(drive, ulid, confirm_look_timeout())   # a bad value is a setting error too


def folder_state(look: _Look) -> str:
    """What one directed look says about a session folder (design B.5.7, 2.1).

    gone     rclone said the folder is not there (rc=3 / directory not found) - the
             only answer that means "not there"
    alive    the folder answers and holds a `session.md`
    orphans  the folder answers, holds files, but no `session.md`: what a purge leaves
             when the first big copy after it broke - not a session, nothing to resume
    empty    the folder answers with nothing in it: not proof of anything (#152 B1)
    failed   the look itself failed (timeout, 5xx, permission, offline): says nothing
    """
    if look.there is None:
        return "failed"
    if not look.there:
        return "gone"
    if not look.files:
        return "empty"
    return "alive" if "session.md" in look.files else "orphans"



def local_write_pending(paths: Paths, ulid: str) -> bool:
    """This session has a write here that Drive has not confirmed yet: it sits in the outbox
    (`.done-` and the other leftovers too), in the trash queue, or has a pending-index marker."""
    return (ulid in queued_for_trash(paths) or ulid in outbox_folders(paths)
            or (paths.cache / PENDING_INDEX / ulid).exists())


def seen_current(paths: Paths, index: "Index", ulid: str, drive: Drive | None = None, *, warn=warn) -> dict | None:
    """Return the verified local header when one directed look confirms it.

    A look that gives no answer (failed, timed out, or output `list_one` cannot read,
    #607 C-13) warns once and returns None: the caller does the full sync. Output that
    is not decodable text is one of those too: `Drive._run` turns it into a StoreError,
    so `_directed_look` answers a failed look (#634 C-1, C-7).
    """
    def local():
        if local_write_pending(paths, ulid):
            return None
        row = index.row(ulid)
        if not row or not row[0] or not index.cloud_has(ulid):
            return None
        mirror = paths.mirror / ulid / "session.md"
        if not mirror.exists() or md5_file(mirror) != row[0]:
            return None
        return row

    try:
        before = local()
    except (OSError, sqlite3.Error, ValueError) as e:
        warn(f"本機狀態讀不到（{e}），改走完整同步")
        return None
    if before is None:
        return None
    if drive is None:
        try:
            drive = Drive(paths)
        except (OSError, ValueError) as e:
            warn(f"本機狀態讀不到（{e}），改走完整同步")
            return None
    if drive.known_root() is None:
        return None
    look = _directed_look(drive, ulid)
    reason = {"failed": "查詢失敗或逾時", "gone": "不存在", "empty": "空資料夾", "orphans": "只剩孤兒檔"}.get(folder_state(look))
    if reason is None and look.files.get("session.md") != before[0]:
        reason = "內容與本機不同"
    if reason is None:
        complete = raw_complete(h.agora_of(before[1]).get("raw"), look.files)
        if complete is None:
            reason = "raw 是這個版本不讀的格式"
        elif not complete:
            reason = "raw 與 header 不符"
    if reason is not None:
        warn(f"直接查 {ulid} 沒有定論（{reason}），改走完整同步")
        return None
    try:
        after = local()
    except (OSError, sqlite3.Error, ValueError) as e:
        warn(f"本機狀態讀不到（{e}），改走完整同步")
        return None
    return before[1] if after == before else None


RefreshState = Literal["local", "current", "updated", "unfinished", "gone", "orphans", "empty", "failed"]


def skipped_before(paths: Paths, index: "Index", ulid: str) -> bool:
    md5 = index.md5(ulid)
    if not md5 or not re.fullmatch(r"[0-9a-f]{32}", md5):
        return False
    try:
        return (paths.state / "skipped" / f"{ulid}.{md5}").is_file()
    except OSError:
        return False


def _mark_skipped(paths: Paths, index: "Index", ulid: str) -> None:
    md5 = index.md5(ulid)
    if not md5 or not re.fullmatch(r"[0-9a-f]{32}", md5):
        return
    try:
        directory = paths.state / "skipped"
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / f"{ulid}.{md5}").open("xb"):
            pass
    except OSError:
        pass


def sessions_root_exists(paths: Paths, *, deadline: Deadline | None = None) -> bool:
    """Return True iff `sessions/` exists under the configured Drive root (#1050).

    Only called when `refresh_one` returns `"gone"`. A missing root (rc=3 or directory not found)
    returns False. Any other failure (including `RemoteStop`, offline, unreadable) raises so the
    caller never misreports a failed probe as `gone` or `no_sessions`.
    """
    drive = Drive(paths, deadline=deadline)
    try:
        out = drive._run("lsjson", "gdrive:", "--dirs-only")
    except RemoteStop:
        raise
    except StoreError as e:
        if e.returncode == 3 or "directory not found" in str(e).lower():
            return False
        raise
    try:
        entries = json.loads(out or "[]")
    except ValueError as e:
        raise StoreError(f"rclone lsjson 回傳格式錯誤：{e}") from None
    if not isinstance(entries, list):
        raise StoreError("rclone lsjson 回傳格式不是陣列")
    return any(isinstance(x, dict) and x.get("Name") == "sessions" and x.get("IsDir", True) for x in entries)


def check_pending_for_show(paths: Paths, ulid: str, *, deadline: Deadline | None = None,
                           on_failed: Callable[[StoreError], None] | None = None) -> RefreshState:
    """Directed Drive look for `show` when `pending()` is True (#1050 §3.2b).

    Never downloads and never overwrites local mirror or index.
    """
    def fail(err: StoreError) -> RefreshState:
        if on_failed is not None:
            on_failed(err)
        return "failed"

    try:
        drive = Drive(paths, deadline=deadline)
    except (OSError, ValueError) as e:
        return fail(StoreError(str(e)))
    look = _directed_look(drive, ulid)
    state = folder_state(look)
    if state == "failed":
        return fail(look.error if isinstance(look.error, StoreError) else StoreError(str(look.error or "查看失敗")))
    if state == "gone":
        return "gone"
    return "local"


def refresh_one(paths: Paths, index: "Index", ulid: str, *, deadline: Deadline | None = None,
                on_failed: Callable[[StoreError], None] | None = None) -> RefreshState:
    """The pre-write refresh of one session (#824): one directed look, and Drive's session.md only
    when it differs. Says nothing; the caller words the result.

    local       a write of ours is still pending (outbox, trash queue, pending-index, a running
                continue), or the index or mirror changed during refresh: the local copy rules
    current     Drive's session.md is the one we have
    updated     Drive's was newer: mirror and index now hold it
    unfinished  Drive's newer version is not whole yet (its raw is missing): nothing local moved
    gone, orphans, empty  what the look found (`folder_state`); nothing local moved
    failed      no answer from the look, or the download was not the version the look saw

    A Drive failure is `failed`, never raised (and reported to `on_failed` when given). `RemoteStop`
    goes up as it is; a bad `AGORA_LOOK_TIMEOUT_SECONDS` raises `StoreError`; a local `OSError`
    raises (fail loud). `mirror_one` is not used: on an unfinished raw it deletes the local file and
    the index row, and the write's own target must not vanish.
    """
    def fail(err: StoreError) -> RefreshState:
        if on_failed is not None:
            on_failed(err)
        return "failed"

    def pending() -> bool:
        return local_write_pending(paths, ulid) or continuing(paths, ulid)

    if pending():
        return "local"
    mirror = paths.mirror / ulid / "session.md"

    def mirror_md5() -> str | None:
        try:
            return md5_file(mirror)
        except FileNotFoundError:
            return None

    before_row, before_mirror = index.md5(ulid), mirror_md5()
    try:
        drive = Drive(paths, deadline=deadline)
    except (OSError, ValueError) as e:
        return fail(StoreError(str(e)))
    look = _directed_look(drive, ulid)
    state = folder_state(look)
    if state != "alive":
        if state == "failed":
            return fail(look.error if isinstance(look.error, StoreError) else StoreError(str(look.error or "查看失敗")))
        return state
    md5 = look.files["session.md"]
    mirror = paths.mirror / ulid / "session.md"
    try:
        row = index.row(ulid)
    except (sqlite3.Error, ValueError):
        row = None
    if row and row[0] == md5 and index.cloud_has(ulid) and mirror.exists() and md5_file(mirror) == md5:
        return "current"
    # Down into a private directory beside the mirror (never in it), and only renamed in at the end
    # after a last look at the local side: nothing of Drive's lands over a pending write.
    tmp_dir = paths.cache / f".refresh-{os.getpid()}"
    try:
        try:
            drive.download(ulid, "session.md", tmp_dir / "session.md")
        except RemoteStop:
            raise
        except StoreError as e:
            return fail(e)
        if md5_file(tmp_dir / "session.md") != md5:
            return fail(StoreError(f"{ulid} 下載到的 session.md md5 與列表不符"))
        try:
            hdr, body = h.split_document((tmp_dir / "session.md").read_text(encoding="utf-8"))
        except (h.HeaderError, UnicodeDecodeError) as e:
            return fail(StoreError(f"{ulid} 的 session.md 無法解析：{e}"))
        if raw_state(h.agora_of(hdr).get("raw"), look.files) is False:
            return "unfinished"
        if pending() or index.md5(ulid) != before_row or mirror_md5() != before_mirror:
            return "local"
        mirror.parent.mkdir(parents=True, exist_ok=True)
        os.replace(tmp_dir / "session.md", mirror)
        index.put(ulid, md5, hdr, body)
        return "updated"
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def really_gone(drive: Drive, ulid: str, say) -> bool:
    """#152 / #164: is an id a listing left out (or showed without a session.md) gone?

    The one public rule for every "is it still there" decision: a listing can lose a
    folder when Drive has a bad day (10-12, 10-21 - two long-running continues were
    saved as new sessions that were still on Drive), so one directed look at that
    folder decides.

    `say` is a ``Callable[[str], None]``: it is handed one line for the failed, alive,
    orphan and empty answers.

    Answers:
      True   rclone says the folder is not there (rc=3 / "directory not found"), or the
             folder holds files but no `session.md` (orphans: nothing a reader could
             resume, and completing it would bring a purged session back).
      False  the folder holds a `session.md`, the folder is empty, or the look itself
             failed (timeout, 5xx, permission, offline, or rclone's output unreadable).
             Not seeing is not seeing it gone (V6): a look that fails leaves the entry
             for the next round, exactly like a listing that fails.

    Raises:
      StoreError        `AGORA_LOOK_TIMEOUT_SECONDS` is not a positive integer (read by
                        `look_timeout()` here). Other rclone failures - including output
                        that is not decodable text, which `Drive._run` turns into a
                        StoreError (#634 C-1) - are a failed look and answer `False`.
      ValueError, TypeError, KeyError, AttributeError
                        only when the root folder ID is not set yet (`folder_id()` then
                        reads the root listing itself: the bootstrap, #607 C-5, J-6).
                        Output that is not decodable text no longer gets here: `_run`
                        answers the StoreError above (#634 C-8).
    """
    look = _directed_look(drive, ulid)
    state = folder_state(look)
    if state == "failed":
        say(f"存在檢查 {ulid}：列表裡沒有，直接查也失敗（{look.error}），"
            f"當成看不到，留到下一輪")
        return False
    if state == "gone":
        return True
    if state == "orphans":
        say(f"存在檢查 {ulid}：資料夾裡只剩沒有 session.md 的檔（孤兒），當成不在了")
        return True
    if state == "alive":
        say(f"存在檢查 {ulid}：列表裡沒有，但直接查還在，"
            f"當成 Drive 列表出錯，留到下一輪")
        return False
    say(f"存在檢查 {ulid}：列表裡沒有，直接查是空的，不能確認被刪，留到下一輪")
    return False


def _read_look_cursor(path: Path) -> str:
    """The last ULID asked, or "" for a missing, unreadable or malformed cursor file."""
    try:
        value = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""
    return value if re.fullmatch(r"[0-9A-Za-z]{26}", value) else ""


def _confirm_missing(paths: Paths, drive: Drive, index: Index, pending: list[str], say) -> None:
    """#600: ask Drive about the sessions a complete listing left out, a bounded number a round.

    `pending` is sorted and holds only the newly missing (not yet marked). Each one is asked
    directly (`really_gone`, #159) and, when gone, marked at once in its own transaction, so a
    process that is killed keeps everything confirmed so far. A round asks at most
    `missing_looks_max()` of them and stops once `missing_look_budget()` seconds are used (the
    first is always asked); the rest wait for the next round. A cursor in `<state>/missing-look`
    makes the rounds take turns, so ones that never come out "gone" cannot hold the front of the
    line. Only one process asks at a time; the others skip the round. An unasked session is
    unmarked, the same as one whose look failed: unknown is not deleted (V6).
    """
    if not pending:
        return
    paths.state.mkdir(parents=True, exist_ok=True)
    cursor = paths.state / MISSING_CURSOR
    limit, budget = missing_looks_max(), missing_look_budget()
    with open(paths.state / MISSING_LOCK, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            say(f"存在檢查：另一個 agora 正在確認，這一輪不問（{len(pending)} 筆待確認）")
            return
        last = _read_look_cursor(cursor)
        order = [u for u in pending if u > last] + [u for u in pending if u <= last]
        started = _tick()
        asked = gone = 0
        for ulid in order:
            if asked >= limit or (asked and _tick() - started >= budget):
                break
            asked += 1
            try:
                is_gone = really_gone(drive, ulid, say)
            except RemoteStop as stop:
                # #744 C-5: a look that ran out of budget (or was refused by a rate limit) is a failed
                # look (`there` None), never "not there": unmarked, the cursor stays, the next round asks again.
                say(f"存在檢查 {ulid}：{'遠端限流中' if isinstance(stop, RateLimited) else '期限用完'}，當成看不到，留到下一輪")
                break
            if is_gone:
                index.add_missing([ulid])      # on disk before the next look; then the cursor
                gone += 1
            write_atomic(cursor, ulid)
    left = len(order) - asked
    if left:
        say(f"存在檢查：這次問了 {asked} 筆，確認不在 {gone} 筆，還有 {left} 筆留到下一輪")


def _id_word(identity) -> str:
    """#1078: the name of what an identity is made of, for the messages: a file-ID table
    (`dict`) is 「檔案 ID」, a folder ID (`str`) is 「資料夾 ID」."""
    return "檔案 ID" if isinstance(identity, dict) else "資料夾 ID"


def _recreated_by_us(drive: Drive, ulid: str, ours: set[str], say, blocked: list | None = None,
                     *, identity=None) -> bool:
    """#164: the folder's ID changed between the re-check and the confirmation - is
    what stands there really our copies landing on a folder that was purged?

    The ID change is the evidence of the purge (it does not move on another machine's
    ordinary cleanup, a `gen+1` or a rename of the files inside - #155's case, now
    covered by the comparison itself). It is still not enough to take a folder down on:
    a directed look must find a folder holding a `session.md` and *only* files this
    round sent (`ours`). A file outside `ours` means somebody else wrote there since -
    a live folder, not the leftovers of our own copy - and an empty, failed or
    not-found answer contradicts the listing that just showed it. All of those wait.

    `identity` is what the ID changed of (#1078: a file-ID table says 「檔案 ID」 in the messages;
    None or a folder ID says 「資料夾 ID」, as before).

    `blocked`, when given, is filled with the foreign file names for the one wait that does not
    go away by itself: the folder is alive and holds files this round did not send (#173).
    """
    look = _directed_look(drive, ulid)
    state = folder_state(look)
    if state == "alive":
        # #695 C-6: a lease.json is not somebody else's data; another machine's lease in the
        # folder must not keep our own purged copy alive (both callers of this exclude it).
        others = sorted(set(look.files) - ours - {"lease.json"})
        if not others:
            return True
        if blocked is not None:
            blocked.extend(others)
        say(f"確認檢查 {ulid}：{_id_word(identity)} 變了，但直接查還有這一輪沒送的檔"
            f"（{', '.join(others)}），資料夾是活的，不清資料夾，留到下一輪")
        return False
    why = {"failed": f"直接查也失敗（{look.error}）",
           "gone": "直接查說資料夾不在，和剛列出的結果矛盾",
           "empty": "直接查是空的",
           "orphans": "直接查沒有 session.md"}[state]
    say(f"確認檢查 {ulid}：{_id_word(identity)} 變了，{why}，不能確認，不清資料夾，留到下一輪")
    return False


def _batches_apply(need: int) -> bool:
    """#1044 C-6: whether a round with `need` names left is split into batches.

    Only the band between `BULK_DOWNLOAD_MIN` and `BULK_FILES_FROM_MAX` is: fewer than ten names
    take the per-file path (no staging, nothing to resume by batching, and making a batch just to
    reach ten would waste what is left of the budget), and more than `BULK_FILES_FROM_MAX` is a
    cold start whose one call copies the whole tree - splitting that would list the whole tree
    once per batch (39.8 s each) and be slower than not splitting at all.
    """
    return BULK_DOWNLOAD_MIN <= need <= BULK_FILES_FROM_MAX


def _bulk_batch_size(deadline: Deadline | None, left: int) -> int:
    """#1044 C-6: how many names one batch may carry so that it can *return* inside the budget.

    A batch publishes when it returns (`download_many`), so a batch that the deadline cuts lands
    nothing of itself; the size therefore follows what is left of the budget instead of the fixed
    ceiling. `BULK_BATCH_SIZE` is that ceiling, `BULK_DOWNLOAD_MIN` the floor (a smaller batch would
    take the per-file path anyway, and the floor keeps the rclone launches down; a batch that still
    does not finish is cut by the deadline exactly as before). Without a deadline the ceiling is
    the answer. Never more than what is left.
    """
    if deadline is None:
        return min(left, BULK_BATCH_SIZE)
    fits = int(deadline.remaining() / BULK_FILE_SECONDS)
    return min(left, max(BULK_DOWNLOAD_MIN, min(BULK_BATCH_SIZE, fits)))


def _need(paths: Paths, changed: list[str], remote: dict[str, dict[str, str]]) -> list[str]:
    """The ones of `changed` the mirror does not already hold at the listed md5 (#364, C-14).

    That is「`changed`」minus the round that died between copying into the mirror and
    writing the index: those session.md files are already right, and downloading them
    again is the work resuming is meant to save. Cheap: at most one read of the mirror.
    """
    out = []
    for ulid in changed:
        local = paths.mirror / ulid / "session.md"
        if local.is_file() and md5_file(local) == remote[ulid]["session.md"]:
            continue
        out.append(ulid)
    return out


def _publish(paths: Paths, ulid: str, md5: str) -> bool:
    """Copy staging/<ulid>/session.md into the mirror if it really is the listed file (#364).

    The bytes are checked against the listing, not the modtime (Drive's is unreliable),
    so a file the uploader changed mid-copy is not published; the per-file check in
    `sync` then fetches it again. Written through `copy_atomic`, the module's one
    atomic copy into the mirror - a reader sees the old file or the new one, never half
    of either. The staging file stays put: that is what makes the next run resumable
    (C-3′, C-7′).

    A local failure (a full disk, an unreadable staging file) becomes a StoreError:
    `sync` then takes its batch-failed path and fetches those sessions one by one,
    instead of the whole command dying. The message is the OSError's own text, under
    the wording `sync` already uses.
    """
    try:
        src = paths.staging / ulid / "session.md"
        if not src.is_file() or md5_file(src) != md5:
            return False
        dest = paths.mirror / ulid / "session.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        copy_atomic(src, dest)
    except OSError as e:
        raise StoreError(str(e)) from None
    return True


def _trim_staging(paths: Paths, remote: dict) -> None:
    """Drop staging folders for sessions Drive no longer lists (#364, C-4′, C-15).

    Only when the caller's listing came back whole (`sync`'s `if not missing:`, which
    in the code means `list_sessions()` answered), the same rule the cloud_missing
    marks follow. "Whole" is not a #152 check: a listing that silently dropped a live
    folder still counts as whole here, and that folder's staging copy goes; the staging
    copy is a cache, so the cost is one download next round and nothing else.

    Non-blocking: if another process holds the lock, it is writing there right now and
    may have a newer listing - leave this round alone rather than wait or report
    anything.
    """
    if not paths.staging.is_dir():
        return
    with _staging_lock(paths, wait=False) as got:
        if not got:
            return
        for child in paths.staging.iterdir():
            if child.name in remote:
                continue
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)     # gone on Drive, and leftovers
            else:
                child.unlink(missing_ok=True)


def _with_files_from(drive: Drive, names: list[str], where: Path, *args: str) -> None:
    """One rclone call driven by a `--files-from` list, written and cleaned up here."""
    if not names:
        return
    listing = where / f".files-from-{os.getpid()}-{len(names)}.txt"   # G1: two rounds cannot collide
    listing.write_text("\n".join(names) + "\n", encoding="utf-8")
    try:
        drive._run(*args, "--files-from", str(listing))
    finally:
        listing.unlink(missing_ok=True)


def _copy_batch(drive: Drive, paths: Paths, names: list[str],
                source: Path | None = None) -> None:
    """One rclone for a whole batch: `copy --files-from --no-traverse` (design M4).

    `source` is where the listed names are read from - `paths.outbox` unless this is
    the session.md step, which sends the snapshot its raws belonged to (#130).
    """
    where = source if source is not None else paths.outbox
    _with_files_from(drive, names, paths.state, "copy", str(where), "gdrive:sessions",
                     "--no-traverse", "--ignore-times")


def _delete_batch(drive: Drive, paths: Paths, names: list[str]) -> None:
    """The segments this upload made obsolete, gone in one call (design B.5.5).

    #1070 C-1: when every name is in one session, the root is that session's folder and the
    names are the bare segment names - rclone then never lists the whole `sessions/` level.
    Several sessions keep the one call on `sessions/` as it was.
    """
    with stage_timing.span("delete"):       # #1070 C-2: the seconds go to delete_ms
        try:
            heads = {name.partition("/")[0] for name in names}
            if names and len(heads) == 1 and all("/" in name for name in names):
                ulid = heads.pop()
                segs = [name.partition("/")[2] for name in names]
                _with_files_from(drive, segs, paths.state, "delete", f"gdrive:sessions/{ulid}")
            else:
                _with_files_from(drive, names, paths.state, "delete", "gdrive:sessions")
        except RemoteStop:
            raise
        except StoreError as e:
            warn(f"清掉舊的段失敗，下次再說：{e}")


def _build_batch(paths: Paths, documents: dict[str, bytes],
                 cuts: dict[str, tuple[Path, list[dict], set[str]]], *,
                 drive: Drive | None = None) -> tuple[Path, dict[str, str]]:
    """This round's batch dir: every entry's session.md (the bytes its md5s were taken
    from, #130) and the segments to send, each cut from the entry's whole raw by the
    sizes the manifest gives and checked against the manifest md5 as it is cut.

    Returns the dir and `{ulid: why}` for the entries whose cut did not match their
    manifest - those are not sent (a version that does not agree with itself is not
    published) and their half-cut files are removed. Every file is stamped with the
    current time before it is returned: rclone gives Drive the file's mtime as its
    `ModTime`, and the orphan grace period is counted from that (K.1, design B.5.2).
    """
    where = paths.state / f"batch-{os.getpid()}"
    paths.state.mkdir(parents=True, exist_ok=True)
    for stale in paths.state.glob("batch-*"):       # every run that died before its cleanup
        if stale.is_dir():
            shutil.rmtree(stale, ignore_errors=True)
    failed: dict[str, str] = {}
    try:
        for ulid, data in documents.items():
            if drive is not None:
                drive.check_deadline("本機處理")
            folder = where / ulid
            folder.mkdir(parents=True)
            _write_file(folder / "session.md", data)
        for ulid, (raw_path, manifest, needed) in cuts.items():
            if drive is not None:
                drive.check_deadline("本機處理")
            if ulid not in documents:
                continue
            try:
                _cut_segments(raw_path, where / ulid, manifest, needed, drive=drive)
            except (OSError, ValueError) as e:
                failed[ulid] = str(e)
                shutil.rmtree(where / ulid, ignore_errors=True)
        _fault("after-segment-cut")
        for path in where.rglob("*"):
            if path.is_file():
                os.utime(path, None)
    except BaseException:
        shutil.rmtree(where, ignore_errors=True)
        raise
    return where, failed


def _cut_segments(raw_path: Path, into: Path, manifest: list[dict], needed: set[str], *, drive: Drive | None = None) -> None:
    """Write the segments named in `needed` into `into`, cut from `raw_path`; ValueError
    on a mismatch.

    A segment is a byte range of the whole raw: its offset is the sum of the sizes
    before it in the manifest (design B.5.1), so the whole manifest is walked and only
    the needed ones are written.
    """
    offset = 0
    with open(raw_path, "rb") as src:
        for seg in manifest:
            if drive is not None:
                drive.check_deadline("本機處理")
            size = seg["size"]
            if seg["file"] in needed:
                if not _is_segment_name(seg["file"]):
                    raise ValueError(f"{seg['file']!r} 不是合法的段名，不寫")
                src.seek(offset)
                digest = hashlib.md5()
                left = size
                with open(into / seg["file"], "wb") as out:
                    while left:
                        if drive is not None:
                            drive.check_deadline("本機處理")
                        block = src.read(min(left, 1 << 20))
                        if not block:
                            raise ValueError(f"整份 raw 比清單短（缺 {seg['file']}）")
                        out.write(block)
                        digest.update(block)
                        left -= len(block)
                if digest.hexdigest() != seg["md5"]:
                    raise ValueError(f"切出來的 {seg['file']} md5 和清單不符")
            offset += size


def _iso_epoch(text: str) -> float | None:
    """An rclone `ModTime` (RFC 3339, any number of fractional digits) as epoch seconds."""
    if not isinstance(text, str) or not text:
        return None
    value = re.sub(r"(\.\d{6})\d+", r"\1", text.strip())
    if value[-1:] in ("Z", "z"):
        value = value[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp()


def _published_path(paths: Paths, ulid: str) -> Path:
    return paths.state / "published" / f"{ulid}.json"


def _folder_record_path(paths: Paths, ulid: str) -> Path:
    return paths.state / "folder-ids" / f"{ulid}.json"


def _read_folder_record(paths: Paths, ulid: str) -> dict | None:
    """`{sent, folder_id}` (the old format) or `{sent, files}` (#1069: `files` is `{name: file ID}`
    of session.md and the rest, taken before the copies) this machine wrote before it last
    started copying into the session's folder, or None. A missing, unreadable or malformed file is
    None - the same as "no earlier attempt": it can only cost the one comparison it would have
    made, never a wrong verdict. A record with a valid `files` table is a files record."""
    try:
        data = json.loads(_folder_record_path(paths, ulid).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not (isinstance(data, dict) and isinstance(data.get("sent"), list)
            and all(isinstance(n, str) for n in data["sent"])):
        return None
    if _valid_file_ids(data.get("files")):
        data.pop("folder_id", None)
        return data
    if isinstance(data.get("folder_id"), str) and data["folder_id"]:
        data.pop("files", None)
        return data
    return None


def _record_identity(record: dict):
    """What a record says the folder was: its file-ID table (`dict`) or its folder ID (`str`)."""
    return record["files"] if "files" in record else record["folder_id"]


def _identity_record(identity) -> dict:
    """The record fields for an identity: a file-ID table is kept as `files`, a folder ID as `folder_id`."""
    return {"files": identity} if isinstance(identity, dict) else {"folder_id": identity}


def folder_rebuilt(before, after) -> bool | None:
    """#1069 C-3..C-7: did the session folder come back new between two looks? (the one judgment)

    `before` and `after` are both file-ID tables (`{name: ID}`) or both folder IDs (`str`).
    A folder ID changed means rebuilt (#164). A file-ID table means rebuilt only when NO ID
    survives: an overwrite keeps the file's ID, so one surviving file (session.md, a segment)
    proves the folder is the same, and a purge that re-created everything leaves none. A
    table that is empty, a mix of the two kinds, or a missing ID is None: the caller cannot
    tell and waits (fail closed, #1069 C-6).
    """
    if isinstance(before, str) and isinstance(after, str):
        return None if not before or not after else before != after
    if isinstance(before, dict) and isinstance(after, dict):
        if not _valid_file_ids(before) or not _valid_file_ids(after):
            return None
        return set(before.values()).isdisjoint(after.values())
    return None


def _wait_key(identity) -> str | None:
    """The ID a blocked wait is counted against (#1069 C-10): the folder ID, or for a file-ID
    table session.md's ID - an overwrite keeps it, so another machine adding segments does not
    restart the count. None when there is nothing to count against."""
    if isinstance(identity, dict):
        return identity.get("session.md") or None
    return identity or None


def _identity_kind(paths: Paths, ulid: str, table: dict, *, prefer_files: bool) -> tuple[str, dict | None]:
    """How this entry's before-and-after is compared this round (#1069 C-6, C-7, C-9).

    ("files", table)  compare the file IDs (`table` is what the look carried, non-empty);
    ("folder", None)  the folder ID, which the caller reads once (old records, or no file IDs);
    ("wait", None)    the record holds file IDs but this round has none: say nothing, wait.
    A record of files always compares files. A record of the old format compares folder IDs.
    Without a record the directed round prefers the file IDs when it has them; the listed round
    keeps the folder IDs (free there, #1069 C-3's rule for >16 entries).
    """
    record = _read_folder_record(paths, ulid)
    if record is not None and "files" in record:
        return ("files", table) if _valid_file_ids(table) else ("wait", None)
    if record is None and prefer_files and _valid_file_ids(table):
        return ("files", table)
    return ("folder", None)


def _note_folder_record(paths: Paths, ulid: str, identity, names: list[str], say) -> None:
    """Remember, before the copies, the identity this entry is about to write into (a folder ID, or
    #1069 the file-ID table) and every name it has sent there since. An existing record keeps its
    identity - that old identity is the evidence a later round compares with - and only learns the
    new names. A write that fails only warns."""
    record = _read_folder_record(paths, ulid)
    if record is None:
        record = dict(_identity_record(identity), sent=[])
    record["sent"] = sorted(set(record["sent"]) | set(names))
    try:
        path = _folder_record_path(paths, ulid)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, json.dumps(record, ensure_ascii=False, sort_keys=True))
    except OSError as e:
        say(f"{ulid} 資料夾 ID 記錄寫不進去（只少了跨輪偵測被刪的那一道）：{e}")


FOLDER_WAIT_ROUNDS = 3


def folder_wait_rounds() -> int:
    """How many rounds in a row an entry may wait on the same folder-ID mismatch before the
    person is told once (`AGORA_FOLDER_ID_WAIT_ROUNDS`, default 3). A background round is minutes
    apart, so three is long enough that another machine's copy in flight has finished and short
    enough that a permanent stand-off is said within the hour. A bad value is the default."""
    try:
        value = int(os.environ.get("AGORA_FOLDER_ID_WAIT_ROUNDS", FOLDER_WAIT_ROUNDS))
    except ValueError:
        return FOLDER_WAIT_ROUNDS
    return value if value >= 1 else FOLDER_WAIT_ROUNDS


def _note_blocked_wait(paths: Paths, ulid: str, record: dict, current_id: str, others: list[str],
                       say, notices: bool) -> None:
    """The entry waited again because the folder's ID changed *and* it holds files that are not
    ours (#173). Count the rounds in the folder record itself - the record is exactly "this
    entry is mid-way into that folder", it is dropped the moment the entry is confirmed, rescued
    or deleted, and a record that cannot be read is no record, so the counter can only be lost
    toward "say it later", never toward a wrong verdict. After `folder_wait_rounds()` rounds
    against the same current ID the person is told once (`warned` is in the record, so the next
    rounds stay quiet); a different current ID starts the count again. Nothing is purged or
    rescued here. `current_id` may be a file-ID table: it is counted against session.md's ID (#1069
    C-10), so another machine adding segments does not restart the count."""
    key = _wait_key(current_id)
    if key is None:
        return
    waits = record.get("waits") if record.get("wait_id") == key else 0
    waits = (waits if isinstance(waits, int) and not isinstance(waits, bool) else 0) + 1
    already = record.get("warned") is True and record.get("wait_id") == key
    tell = waits >= folder_wait_rounds() and not already
    updated = dict(record, wait_id=key, waits=waits, warned=already or tell)
    try:
        path = _folder_record_path(paths, ulid)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, json.dumps(updated, ensure_ascii=False, sort_keys=True))
    except OSError as e:
        say(f"{ulid} 資料夾 ID 記錄寫不進去（等待輪數記不住）：{e}")
    if not tell:
        return
    line = (f"{ulid} 的更新已經連續 {waits} 輪沒送出：Drive 上這個 Session 的{_id_word(current_id)} 和這台上次送出前記的不同"
            f"（可能被別台刪掉又重建過），而且資料夾裡有不是這台送的檔（{', '.join(others)}），"
            f"所以這台不自動清它、也不另存，更新留在 outbox。可以：① 等那台機器用完，這筆會在下一輪自己再判斷；"
            f"② 確定那個資料夾就是現在要用的：刪掉 {_folder_record_path(paths, ulid)}，下一輪就當一般更新送進去"
            f"（後寫的贏，會蓋掉那邊的版本；那個資料夾裡別台的舊段，超過寬限期的也會在送出確認後被清掉）。這則只說一次")
    say(line)
    if notices:
        _notice(paths, line)


def _forget_folder_record(paths: Paths, ulid: str) -> None:
    """Drop the record. A file that cannot be removed only warns: by now the version may be
    out of the outbox, and a permissions problem must not turn that into an exception."""
    try:
        _folder_record_path(paths, ulid).unlink(missing_ok=True)
    except OSError as e:
        warn(f"{ulid} 資料夾 ID 記錄刪不掉（下一輪會再比對一次，不影響正確性）：{e}")


def _read_published(paths: Paths, ulid: str) -> dict | None:
    """What this machine last published for the session: `{session_md5, segments}`."""
    try:
        data = json.loads(_published_path(paths, ulid).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if (isinstance(data, dict) and isinstance(data.get("session_md5"), str)
            and isinstance(data.get("segments"), list)
            and all(isinstance(n, str) for n in data["segments"])):
        return data
    return None


def _clean_segments(drive: Drive, paths: Paths, confirmed: list, remote, again, say) -> None:
    """Design B.5.5, for every entry this round confirmed and took out of the outbox.

    Decided on the confirmation's own listing: keep the manifest just published, the
    previous one this machine recorded (only when it really was what Drive had before
    this round - another machine may have written since), and every `seg-*` whose
    `ModTime` is within `AGORA_RAW_ORPHAN_GRACE` (another machine's segments that are not
    named by a session.md yet). Everything else `seg-*` goes in one call. A failure only
    warns - the next confirmation tries again. Then the new record is written.
    """
    if not confirmed:
        return
    try:
        grace = raw_orphan_grace()
    except StoreError as e:
        say(f"清理跳過（設定有誤）：{e}")
        grace = None
    mtimes = getattr(remote, "mtimes", {})
    deletions: list[str] = []
    _fault("before-cleanup")
    if grace is not None:
        stamp = now()
        for ulid, manifest, files in confirmed:
            keep = {seg["file"] for seg in manifest}
            before = (again.get(ulid) or {}).get("session.md") if isinstance(again, dict) else None
            previous = _read_published(paths, ulid)
            if previous and before and previous["session_md5"] == before:
                keep |= set(previous["segments"])
            for name in files:
                if not name.startswith("seg-") or name in keep:
                    continue
                modified = _iso_epoch(mtimes.get(ulid, {}).get(name, ""))
                if modified is None or stamp - modified < grace:
                    continue                  # fresh, or no time to judge by: not ours to remove
                deletions.append(f"{ulid}/{name}")
        if deletions:
            _delete_batch(drive, paths, deletions)
    _fault("after-cleanup")
    for ulid, manifest, files in confirmed:
        record = {"session_md5": files.get("session.md"),
                  "segments": [seg["file"] for seg in manifest]}
        try:
            _published_path(paths, ulid).parent.mkdir(parents=True, exist_ok=True)
            write_atomic(_published_path(paths, ulid), json.dumps(record, ensure_ascii=False))
        except OSError as e:
            say(f"{ulid} 發布記錄寫不進去（只影響下次清理的保護範圍）：{e}")


def _raw_block(data: bytes) -> object:
    """The `agora.raw` block of a session.md, from its bytes (None when it has none)."""
    text = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    hdr, _ = h.split_document(text)
    return h.agora_of(hdr).get("raw")


def _warn_legacy_once(paths: Paths, ulid: str, say, notices: bool, corrupt: bool = False) -> None:
    """One warning per stuck entry, ever: the id goes in `state/legacy-warned` (ids only).
    A pre-upgrade entry (no `layout`) and a `chunks/1` entry whose manifest is broken are
    worded differently: the second is not "old", and nobody should be told to delete it.
    A record that cannot be written just means it is said again next round."""
    path = paths.state / "legacy-warned"
    try:
        if ulid in path.read_text(encoding="utf-8").split():
            return
    except OSError:
        pass
    if corrupt:
        line = (f"{ulid} 在 outbox 裡的 raw 清單不合法（段名、大小或 md5 有問題），這個版本不上傳它；"
                f"它留在 outbox，內容沒有動。請不要直接 delete——先看一下這個 header 是怎麼壞的")
    else:
        line = (f"{ulid} 在 outbox 裡是升級前的舊格式版本，這個版本不上傳它（會把舊格式寫回 Drive）；"
                f"它留在 outbox，要丟掉請 agora delete，或等遷移處理")
    if notices:
        _notice(paths, line)
    say(line)
    try:
        paths.state.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(ulid + "\n")
    except OSError:
        pass


def _sessions_verdict(drive: Drive) -> str:
    """A look at `sessions/` itself, after one update's look said its folder is not there.

    "gone"    rclone says `sessions/` is not there: a Drive with no `sessions/` at all
              (N12), not evidence that this one session was deleted - the copy re-creates
              it, as the `remote is None` round always did.
    "there"   it answers: the folder itself is the one that is gone (a deletion to rescue).
    "unknown" the look failed: not seeing is not seeing it gone (V6); the update waits.
    """
    state = folder_state(_directed_look(drive, ""))
    if state == "gone":
        return "gone"
    return "unknown" if state == "failed" else "there"


def _prepare_updates(drive: Drive, paths: Paths, entries: dict, documents: dict,
                     manifests: dict, updates: list[str], left: list[str],
                     say, notices, rec, unpaired: set[str],
                     *, snapshot: dict[str, tuple[str | None, str | None, str | None]] | None = None,
                     park: "_ParkCollector | None" = None,
                     ) -> tuple[list[str], "_Listing | None", dict[str, str]]:
    """The two checks an update goes through before its copies (#787 C-4, C-13).

    Stage one is L7 - the id must still be there, or we would put back what another machine
    deleted; stage two is the same question asked again right before the copies, plus the
    folder IDs #164 compares and any purge an earlier crashed round aimed us at.

    Which source answers them follows `directed_batch()` of **this round's updates** (C-13,
    C-9(c)). A round with at most `DIRECTED_BATCH_MAX` updates asks one directed look at a
    time - two of them per update, read through the five answers C-4 lists - and takes the
    folder IDs from the round's one `drive.folder_ids()`. Above it the round keeps `main`'s
    two whole listings. The confirmation counts `len(entries)` instead and decides its own
    branch later (C-2/C-11), so the two stages of one round may differ on purpose.

    Returns `(updates, again, ids_before)`. `entries`, `documents`, `manifests` and `left` are
    updated in place; `updates` comes back empty when a failed whole listing took them all
    out, and `again` is the listing (or `None` for a Drive without `sessions/`) the
    confirmation and the cleanup compare against.
    """
    again = None                 # the listing the confirmation compares against (resurrect)
    ids_before: dict[str, str] = {}   # {ulid: folder ID} from that listing, before the copies
    if not updates:
        return updates, again, ids_before
    from agora import publish          # function-local: publish imports this module
    directed = directed_batch(len(updates))
    verdict: dict[str, str] = {}     # one look at `sessions/` answers for the whole round

    def folder_is_gone(ulid: str, look: "_Look") -> bool:
        """A look said the folder is not there: is it the folder, or all of `sessions/`?

        Writes the wait down and answers False for a look that could not tell and for the
        N12 round (`sessions/` itself is not there: forget the record and let the copy
        create it).
        """
        if "sessions" not in verdict:
            verdict["sessions"] = _sessions_verdict(drive)
        answer = verdict["sessions"]
        if answer == "unknown":
            say(f"存在檢查 {ulid}：資料夾不在，直接查 sessions/ 也失敗（{look.error}），"
                f"當成看不到，留到下一輪")
            publish.unverified_if_seen(paths, [ulid])
            entries.pop(ulid, None)
            if (paths.outbox / ulid).is_dir():
                left.append(ulid)
            return False
        if answer == "gone":
            # N12: no `sessions/` on this Drive at all - not a deleted session. A record
            # from an earlier round would read the folder our copy re-creates as "purged
            # and re-created by us" and take a live session down (#166), so it goes.
            _forget_folder_record(paths, ulid)
            return False
        return True

    if directed:
        # Stage one (L7), one look per update: the three shapes a whole listing answered
        # here are the five `folder_state` answers, and none of them costs a second look.
        gone: list[str] = []
        for ulid in updates:
            with drive.stage("列表"):
                look = _confirmation_look(drive, ulid)
            state = folder_state(look)
            if state == "alive":
                continue
            if state == "failed":
                publish.note_offline([ulid], look.error)
                say(f"存在檢查 {ulid}：直接查失敗（{look.error}），當成看不到，留到下一輪")
                publish.unverified_if_seen(paths, [ulid])
                entries.pop(ulid, None)
                if (paths.outbox / ulid).is_dir():
                    left.append(ulid)
                continue
            if state == "empty":
                # An empty folder is not proof of anything (V6, #152 B1).
                say(f"存在檢查 {ulid}：直接查是空的，不能確認被刪，留到下一輪")
                publish.unverified_if_seen(paths, [ulid])
                entries.pop(ulid, None)
                if (paths.outbox / ulid).is_dir():
                    left.append(ulid)
                continue
            if state == "orphans" and "lease.json" in look.files:
                # #695 C-6: a lease in a folder with no session.md is not a deletion to
                # rescue from; it is unverified until a directed look says what it is.
                remotes = park.remotes if park is not None else None
                code = publish.refuse(drive, paths, [(ulid, look.files)], unpaired,
                                      snapshot=snapshot, remotes=remotes).get(ulid)
                if code is not None:
                    if park is not None:
                        park.refused_now[ulid] = code
                    say(publish.REFUSAL_WORDS[code].format(ulid))
                    entries.pop(ulid, None)
                    if (paths.outbox / ulid).is_dir():
                        left.append(ulid)
                    continue
            if state == "gone" and not folder_is_gone(ulid, look):
                continue
            if state == "orphans":
                say(f"存在檢查 {ulid}：資料夾裡只剩沒有 session.md 的檔（孤兒），當成不在了")
            gone.append(ulid)
        rescued = {}
        for ulid in gone:
            say(f"存在檢查 {ulid}：不在了")
            rescued[ulid] = _rescue_deleted(paths, paths.outbox / ulid, ulid, say, notices, timeout=_lock_budget(drive))
            rec.rescued(ulid, rescued[ulid])
            _forget_folder_record(paths, ulid)
            entries.pop(ulid, None)
        # Y went into the outbox while we were here: this round takes it too, so a
        # foreground `push` ends with the edit in Drive rather than still waiting.
        for ulid, new_id in rescued.items():
            if new_id and new_id not in entries and (paths.outbox / new_id).exists():
                _adopt_entry(paths, new_id, entries, documents, manifests, drive=drive)
        # X still in the outbox was not rescued: an edit landed while we were reading it,
        # or we could not read it. Either way it is still waiting - the next round meets
        #「.update 而 Drive 沒有」again - and Y goes up in this one (V1).
        left.extend(u for u in gone if _outbox_pending(paths, u))
    else:
        # L7: an update needs its id to still be there, or we would put back what
        # another machine deleted.
        with drive.stage("列表"):
            remote = _listing_with_md5(drive)
            drive.check_deadline()
        if isinstance(remote, StoreError):
            # V6 (PM): not being able to see is not seeing it there either. Sending now
            # could put back what another machine just deleted, so the updates wait for
            # a round whose listing works; the new ids go up as usual.
            say(f"列不出 Drive 的檔案，{len(updates)} 筆更新留在 outbox 等下一次：{remote}")
            publish.note_offline(updates, remote)
            publish.unverified_if_seen(paths, updates)
            for u in updates:
                entries.pop(u, None)
            left.extend(updates)
            updates = []
        # None: Drive has no sessions/ at all - not evidence of a deletion (N12)
        gone = []
        # A folder with files but no session.md is not a session either (#164, 2.3): it
        # is what a purge leaves when the first big copy after it broke, and completing
        # it would bring the purged session back. `really_gone` settles both the same way.
        for ulid in (u for u in updates
                     if remote is not None
                     and (u not in remote or "session.md" not in remote[u])):
            if "lease.json" in (remote.get(ulid) or {}):
                # #695 C-6: a lease in a folder with no session.md is not a deletion to rescue
                # from; it is unverified until a directed look says what it is.
                remotes = park.remotes if park is not None else None
                code = publish.refuse(drive, paths, [(ulid, remote.get(ulid))], unpaired,
                                      snapshot=snapshot, remotes=remotes).get(ulid)
                if code is not None:
                    if park is not None:
                        park.refused_now[ulid] = code
                    say(publish.REFUSAL_WORDS[code].format(ulid))
                    entries.pop(ulid, None)
                    if (paths.outbox / ulid).is_dir():
                        left.append(ulid)
                    continue
            if not really_gone(drive, ulid, say):
                # The listing missed it or the look failed. Do not send it from a list
                # we know is wrong, and do not rescue it: it waits for the next round.
                publish.unverified_if_seen(paths, [ulid])
                entries.pop(ulid, None)
                if (paths.outbox / ulid).is_dir():
                    left.append(ulid)
                continue
            gone.append(ulid)
        rescued = {}
        for ulid in gone:
            say(f"存在檢查 {ulid}：不在了")
            rescued[ulid] = _rescue_deleted(paths, paths.outbox / ulid, ulid, say, notices, timeout=_lock_budget(drive))
            rec.rescued(ulid, rescued[ulid])
            _forget_folder_record(paths, ulid)
            entries.pop(ulid, None)
        # Y went into the outbox while we were here: this round takes it too, so a
        # foreground `push` ends with the edit in Drive rather than still waiting.
        for ulid, new_id in rescued.items():
            if new_id and new_id not in entries and (paths.outbox / new_id).exists():
                _adopt_entry(paths, new_id, entries, documents, manifests, drive=drive)
        # X still in the outbox was not rescued: an edit landed while we were reading it,
        # or we could not read it. Either way it is still waiting - the next round meets
        #「.update 而 Drive 沒有」again - and Y goes up in this one (V1).
        left.extend(u for u in gone if _outbox_pending(paths, u))

    if not any(u in entries for u in updates):
        return updates, again, ids_before

    # Stage two: the copies below only land after a whole batch of them, and another
    # machine may delete one in between, which would put the session back (review
    # resurrect). So look once more, right here, and rescue on the spot whatever is
    # already gone; the window shrinks to this one look plus the copies, which are small
    # and fast now that a pass sends only what each entry names (review N1).
    if directed:
        staying = [u for u in updates if u in entries]
        with drive.stage("列表"):
            looks = {u: _confirmation_look(drive, u) for u in staying}
        drive.check_deadline()
        again = _Listing()
        # #695 C-6, #880: before any rescue, purge or copy, a managed update must have a valid
        # lease and matching base, and an unmanaged update with a known base and valid remote md5
        # must also pass version_verdict (publish.refuse).
        checked = [(u, looks[u].files) for u in staying
                   if folder_state(looks[u]) == "alive"]
        remotes = park.remotes if park is not None else None
        for u, code in publish.refuse(drive, paths, checked, unpaired,
                                      snapshot=snapshot, remotes=remotes).items():
            if park is not None:
                park.refused_now[u] = code
            say(publish.REFUSAL_WORDS[code].format(u))
            entries.pop(u, None)
            left.append(u)
        no_sessions = False
        for ulid in [u for u in staying if u in entries]:
            look = looks[ulid]
            state = folder_state(look)
            if state == "alive":
                again[ulid] = look.files
                if look.mtimes:
                    again.mtimes[ulid] = look.mtimes
                say(f"存在檢查 {ulid}：還在，這一輪送出")
                continue
            if state == "failed":
                publish.note_offline([ulid], look.error)
                # Same rule as the first check (#152): a failed look is not proof. It waits.
                say(f"存在檢查 {ulid}：直接查失敗（{look.error}），當成看不到，留到下一輪")
                publish.unverified_if_seen(paths, [ulid])
                entries.pop(ulid, None)
                if (paths.outbox / ulid).is_dir():
                    left.append(ulid)
                continue
            if state == "empty":
                say(f"存在檢查 {ulid}：直接查是空的，不能確認被刪，留到下一輪")
                publish.unverified_if_seen(paths, [ulid])
                entries.pop(ulid, None)
                if (paths.outbox / ulid).is_dir():
                    left.append(ulid)
                continue
            if state == "gone":
                if "sessions" not in verdict:
                    verdict["sessions"] = _sessions_verdict(drive)
                answer = verdict["sessions"]
                if answer == "unknown":
                    say(f"存在檢查 {ulid}：資料夾不在，直接查 sessions/ 也失敗（{look.error}），"
                        f"當成看不到，留到下一輪")
                    publish.unverified_if_seen(paths, [ulid])
                    entries.pop(ulid, None)
                    if (paths.outbox / ulid).is_dir():
                        left.append(ulid)
                    continue
                if answer == "gone":
                    # N12: the round writes into a `sessions/` that is not there yet; no
                    # earlier record may be compared with the folder this round creates.
                    _forget_folder_record(paths, ulid)
                    no_sessions = True
                    continue
            if state == "orphans":
                say(f"存在檢查 {ulid}：資料夾裡只剩沒有 session.md 的檔（孤兒），當成不在了")
            say(f"存在檢查 {ulid}：不在了")
            new_id = _rescue_deleted(paths, paths.outbox / ulid, ulid, say, notices, timeout=_lock_budget(drive))
            rec.rescued(ulid, new_id)
            _forget_folder_record(paths, ulid)
            entries.pop(ulid, None)
            if new_id and new_id not in entries and (paths.outbox / new_id).exists():
                _adopt_entry(paths, new_id, entries, documents, manifests, drive=drive)
            if _outbox_pending(paths, ulid):
                left.append(ulid)
        if no_sessions:
            # Nothing to compare against this round: the copy creates `sessions/` and no
            # folder ID is required (the `again is None` round of `main`).
            return updates, None, ids_before
        # The folder IDs the confirmation compares against (#164, 2.2). An update whose
        # folder has no ID we can read is not sent: without it the copy window has no
        # purge detection, so it waits for a round that can see (fail-closed). C-3/C-13:
        # this branch has no listing, so the round reads them once with `folder_ids()`.
        # #1069 C-3: the file IDs this round's own confirmation look already carried - no call.
        # Only an entry without them (or an old-format record) reads the folder IDs, once (C-7).
        staying = [u for u in updates if u in entries]
        want_folder = []
        for u in staying:
            kind, table = _identity_kind(paths, u, looks[u].file_ids, prefer_files=True)
            if kind == "files":
                ids_before[u] = table
            elif kind == "folder":
                want_folder.append(u)
        if want_folder:
            try:
                found = drive.folder_ids()
            except RemoteStop:
                raise
            except StoreError as e:
                say(f"讀資料夾 ID 失敗：{e}")
                found = {}
            ids_before.update({u: found[u] for u in want_folder if u in found})
    else:
        # The second whole listing the update round always made (U > K).
        with drive.stage("列表"):
            again = _listing_with_md5(drive)
            drive.check_deadline()
        if isinstance(again, dict):
            # #695 C-6, #880: before any rescue, purge or copy, a managed update must have a valid
            # lease and matching base, and an unmanaged update with a known base and valid remote md5
            # must also pass version_verdict (publish.refuse).
            checked = [(u, again.get(u)) for u in updates
                       if u in entries and "session.md" in (again.get(u) or {})]
            remotes = park.remotes if park is not None else None
            for u, code in publish.refuse(drive, paths, checked, unpaired,
                                          snapshot=snapshot, remotes=remotes).items():
                if park is not None:
                    park.refused_now[u] = code
                say(publish.REFUSAL_WORDS[code].format(u))
                entries.pop(u)
                left.append(u)
        if isinstance(again, StoreError):
            # Same rule as above (V6): a listing that fails is not seeing it there
            # either, so the updates wait for a round that can see.
            pending = [u for u in updates if u in entries]
            say(f"上傳前再列一次 Drive 失敗，{len(pending)} 筆更新留在 outbox 等下一次：{again}")
            publish.note_offline(pending, again)
            publish.unverified_if_seen(paths, pending)
            for u in pending:
                entries.pop(u)
                left.append(u)
        elif again is None:
            # Drive has no sessions/ at all: not evidence of a deletion (N12), and no folder ID to
            # work with this round. A record from an earlier round would then be compared with the
            # ID of a folder *we* are about to re-create, and read as "purged and re-created by
            # us" - taking a live session down. So the stale records go; this round writes none
            # (no ID), and a later round starts from the folder as it is then.
            for u in [u for u in updates if u in entries]:
                _forget_folder_record(paths, u)
        elif isinstance(again, dict):
            for ulid in [u for u in updates if u in entries]:
                if ulid not in again or "session.md" not in again[ulid]:
                    if not really_gone(drive, ulid, say):
                        # Same rule as the first check (#152): one listing missing an
                        # id is not proof, and a failed look is not either. It waits.
                        publish.unverified_if_seen(paths, [ulid])
                        entries.pop(ulid, None)
                        if (paths.outbox / ulid).is_dir():
                            left.append(ulid)
                        continue
                    say(f"存在檢查 {ulid}：不在了")
                    new_id = _rescue_deleted(paths, paths.outbox / ulid, ulid, say, notices, timeout=_lock_budget(drive))
                    rec.rescued(ulid, new_id)
                    _forget_folder_record(paths, ulid)
                    entries.pop(ulid, None)
                    if new_id and new_id not in entries and (paths.outbox / new_id).exists():
                        _adopt_entry(paths, new_id, entries, documents, manifests, drive=drive)
                    if _outbox_pending(paths, ulid):
                        left.append(ulid)
                else:
                    say(f"存在檢查 {ulid}：還在，這一輪送出")
            # The folder IDs the confirmation compares against (#164, 2.2). An update
            # whose folder has no ID we can read is not sent: without it the copy window
            # has no purge detection, so it waits for a round that can see (fail-closed).
            # #1069: the listing carried each file's ID for free, so a record of files compares
            # those (C-8: a round after a crash, >16 entries too); everything else keeps the
            # folder IDs `_ids_of` reads, as before.
            staying = [u for u in updates if u in entries]
            have_files = getattr(again, "file_ids", {})
            want_folder = []
            for u in staying:
                kind, table = _identity_kind(paths, u, have_files.get(u) or {}, prefer_files=False)
                if kind == "files":
                    ids_before[u] = table
                elif kind == "folder":
                    want_folder.append(u)
            ids_before.update(_ids_of(drive, again, want_folder, say))
        # None: Drive has no sessions/ at all - not evidence of a deletion (N12).

    # The folder-ID check and the purge decision, shared by both stage-two branches: the
    # source of `ids_before` is the only thing that differs (C-3, C-13). A round that saw
    # no `sessions/` has no ID to check and writes none (its copy creates the folder).
    for ulid in ([] if again is None else [u for u in updates if u in entries]):
        if ulid not in ids_before:
            # #1069: a record of files waits for the file IDs, not for the folder ID (no Drive call)
            record = _read_folder_record(paths, ulid)
            what = "檔案 ID" if record is not None and "files" in record else "資料夾 ID"
            say(f"{ulid} 拿不到{what}，沒辦法偵測 copy 期間被刪，"
                f"這筆更新留在 outbox 等下一次")
            entries.pop(ulid, None)
            if (paths.outbox / ulid).is_dir():
                left.append(ulid)
            continue
        # An earlier round of this entry died (or could not confirm) after it started
        # copying: the folder ID it was aimed at is on disk. A different ID now means the
        # folder was purged and re-created since - by our own copy landing on a deleted
        # session - and nothing else would tell, because what stands there looks alive
        # (#166, design B.5.7). Same rule as the confirmation: only our own files on it
        # and the directed look agree -> take it down and keep the work as a session of
        # its own; anything else waits.
        record = _read_folder_record(paths, ulid)
        rebuilt = False if record is None else folder_rebuilt(_record_identity(record), ids_before[ulid])
        # #1069 C-6: None cannot happen here in a normal round, so it stays silent: the record's kind
        # and `ids_before`'s kind are the same (`_identity_kind`), and a record's ID is validated
        # non-empty when it is read, so both sides are a valid table or a non-empty folder ID.
        if rebuilt is None:                      # wait, change nothing
            entries.pop(ulid, None)
            if (paths.outbox / ulid).is_dir():
                left.append(ulid)
            continue
        if rebuilt:
            ours = ({"session.md"} | {seg["file"] for seg in manifests.get(ulid, [])}
                    | set(record["sent"]))
            blocked: list[str] = []
            if not _recreated_by_us(drive, ulid, ours, say, blocked, identity=ids_before[ulid]):
                if blocked:
                    _note_blocked_wait(paths, ulid, record, ids_before[ulid], blocked, say, notices)
                entries.pop(ulid, None)
                if (paths.outbox / ulid).is_dir():
                    left.append(ulid)
                continue
            say(f"{ulid} 上一輪送到一半時資料夾被別台刪掉又被我們重建，剛寫回去的資料夾已清掉")
            try:
                drive._run("purge", f"gdrive:sessions/{ulid}")
            except RemoteStop:
                raise
            except StoreError as e:
                # The old folder may still be there: rescuing now would leave X alive
                # on Drive AND save the work as Y. Keep the record and the entry; the
                # next round judges again.
                say(f"{ulid} 清掉剛寫回去的資料夾失敗，不另存，留在 outbox 下一輪再判斷：{e}")
                entries.pop(ulid, None)
                if (paths.outbox / ulid).is_dir():
                    left.append(ulid)
                continue
            new_id = _rescue_deleted(paths, paths.outbox / ulid, ulid, say, notices, timeout=_lock_budget(drive))
            rec.rescued(ulid, new_id)
            entries.pop(ulid, None)
            _forget_folder_record(paths, ulid)
            if new_id and new_id not in entries and (paths.outbox / new_id).exists():
                _adopt_entry(paths, new_id, entries, documents, manifests, drive=drive)
            if _outbox_pending(paths, ulid):
                left.append(ulid)
    return updates, again, ids_before


_warned_parked = False      # one write-failure warning per process (#880 §4.2)


class _ParkCollector:
    """Explicit events of one `upload_batch` used to update `outbox-parked.json` in its `finally`."""

    def __init__(self) -> None:
        self.started_with: set[str] = set()
        self.snapshot: dict[str, tuple[str | None, str | None, str | None]] = {}
        self.remotes: dict[str, str | None] = {}
        self.refused_now: dict[str, str] = {}


def _flush_parked(paths: Paths, park: _ParkCollector, rec) -> None:
    """#880 §4.2: update `outbox-parked.json` from this batch's explicit events only.

    Never raises: a failure is one warning per process, and publishing stays as it is.
    """
    global _warned_parked
    from agora import outbox_parked
    try:
        status, old = outbox_parked.read(paths.state)
        terminal = rec.terminal()
        folders = outbox_folders(paths)
        remove = {
            u for u in old
            if u not in folders
            or (u in park.started_with and (
                u in terminal
                or (u in park.refused_now and park.refused_now[u] != "stale-base")
            ))
        }
        keep = {u: row for u, row in old.items() if u not in remove}
        at: int | None = None
        for u, code in park.refused_now.items():
            if code != "stale-base":
                continue
            snap = park.snapshot.get(u)
            if snap is None:
                continue
            md5, base = snap[0], snap[1]
            remote = park.remotes.get(u)
            if not (outbox_parked.is_hex32(md5) and outbox_parked.is_hex32(base) and outbox_parked.is_hex32(remote)):
                continue
            if at is None:
                at = int(now())
            keep[u] = {"md5": md5, "base": base, "remote": remote, "at": at}
        if keep != old or status == "invalid":
            outbox_parked.write(paths.state, keep)
    except (OSError, ValueError) as e:
        if not _warned_parked:
            _warned_parked = True
            warn(f"outbox 停放記錄寫不進 {outbox_parked.FILE}（不影響發佈）：{e}")


def upload_batch(drive: Drive, paths: Paths, warn=warn, notices: bool = False, *,
                 selected: set[str] | None = None,
                 exclude: set[str] | frozenset[str] | None = None) -> list[str]:
    """Send the whole outbox in a fixed number of rclone calls (spec「一批只連固定幾次 Drive」).

    raws first, then session.md: a reader tells a version is finished by its session.md,
    so that order is not negotiable. If the raws call is not clean, no session.md goes
    up in that round at all (M4). What may leave the outbox is only what this round sent
    *and* Drive confirms by md5 (H1) - a version staged while we were sending stays.

    Returns the ULIDs still waiting, so the caller can say what did not make it.

    `notices` is for the detached uploader, whose own words go to upload.log: it leaves
    the lines a person has to see in a file for the next command (review G3). In the
    foreground what it says reaches the terminal already, and a file would say it twice.

    Every ID in the outbox when the round started gets one line in `publish-results.jsonl`
    (#729), written in the `finally` so a return or an exception anywhere leaves it.
    """
    from agora import publish, publish_results   # function-local, like `publish`
    publish.OFFLINE.clear()
    rec = publish_results.ResultRecorder(paths, background=notices)
    park = _ParkCollector()
    try:
        return _upload_batch(drive, paths, warn, notices, rec, selected, park=park, exclude=exclude)
    except StoreError as e:
        rec.failed(e)          # #744 C-49: what stopped the round (a deadline or a rate limit comes out here)
        raise
    finally:
        rec.flush()
        _flush_parked(paths, park, rec)


def _upload_batch(drive: Drive, paths: Paths, warn, notices: bool, rec, selected: set[str] | None = None,
                  *, park: _ParkCollector | None = None,
                  exclude: set[str] | frozenset[str] | None = None) -> list[str]:
    from agora import publish          # function-local: publish imports this module
    say = warn
    left = []
    entries = {}
    documents = {}          # the session.md bytes each entry's md5s were taken from
    sent_bases = {}         # {ulid: the base the entry was read with} (#695 C-6, publish.rebase_waiting)
    sent_md5s = {}          # {ulid: the `sent_md5` the entry carried when it was read} (#946)
    unpaired = set()        # IDs whose marker changed while their documents were read (#695 C-6, J-31)
    manifests = {}          # {ulid: [segment dicts]} of every entry that has a raw
    started_with = sorted(outbox_ulids(paths, selected) - (exclude or set()))
    rec.begin(started_with)        # #729: the IDs this round owes a result line
    if park is not None:
        park.started_with = set(started_with)
    for ulid in started_with:
        drive.check_deadline("本機處理")
        folder = paths.outbox / ulid
        try:
            base_before, sent_before = update_base(folder), update_sent(folder)
            entries[ulid], documents[ulid] = _entry_for_batch(folder, drive=drive)
            raw_block = _raw_block(documents[ulid])
            sent_bases[ulid] = update_base(folder)     # read again after the documents (C-6 snapshot)
            sent_md5s[ulid] = update_sent(folder)
            if sent_bases[ulid] != base_before or sent_md5s[ulid] != sent_before:   # not one snapshot
                unpaired.add(ulid)                     # the base is not known for this entry
                sent_bases[ulid] = None
        except (OSError, h.HeaderError):
            quarantine(folder, paths.outbox / ".bad", f"outbox 的 {ulid} 壞了")
            rec.quarantined(ulid)
            continue
        if raw_kind(raw_block) == "legacy":
            # A version staged before the upgrade (no `layout`, one whole raw) or one we do
            # not read: never published from here - that would write the old layout back to
            # Drive. Only this entry waits; the rest of the batch goes (design C.3, B.6).
            entries.pop(ulid)
            documents.pop(ulid)
            left.append(ulid)
            _warn_legacy_once(paths, ulid, say, notices,
                              corrupt=isinstance(raw_block, dict) and raw_block.get("layout") == RAW_LAYOUT)
            continue
        if raw_block is not None:
            manifests[ulid] = copy.deepcopy(raw_segments(raw_block))

    updates = [u for u in entries if _is_update(paths.outbox / u)]
    # #787 C-13: the two checks before the copies follow this round's *updates* (C-9(c));
    # up to `DIRECTED_BATCH_MAX` of them are asked one directed look at a time, above it
    # the round keeps the two whole listings `main` made. The confirmation counts its own
    # entries and may take the other branch (C-2/C-11) - the two are counted separately.
    snapshot = {u: (entries[u][0], sent_bases[u], sent_md5s[u]) for u in updates}
    if park is not None:
        park.snapshot = snapshot
    updates, again, ids_before = _prepare_updates(drive, paths, entries, documents, manifests,
                                                 updates, left, say, notices, rec, unpaired,
                                                 snapshot=snapshot, park=park)

    # What Drive already has of each entry's segments (only an update was listed above): the
    # rest is cut from the entry's whole raw into this round's batch dir. Segments are
    # content-addressed, so a name that is there with the right md5 is not sent again.
    def on_drive(ulid: str) -> dict:
        if isinstance(again, dict) and ulid in updates:
            return again.get(ulid) or {}
        return {}

    sessions: list[str] = []
    cuts = {u: [seg for seg in manifests.get(u, []) if on_drive(u).get(seg["file"]) != seg["md5"]]
            for u in entries}
    for u in entries:
        if u in updates and u in ids_before:
            _note_folder_record(paths, u, ids_before[u],
                                ["session.md", *[seg["file"] for seg in cuts[u]]], say)
    batch_dir = None
    if entries:
        try:
            with stage_timing.span("local"):     # #1067: building the batch is local work
                batch_dir, cut_failed = _build_batch(
                    paths, documents,
                    {u: (paths.outbox / u / entries[u][1], manifests[u], {seg["file"] for seg in cuts[u]})
                     for u in entries if cuts[u]}, drive=drive)
        except OSError as e:
            # A full disk is not the round's end either (R1, review N2): every entry stays,
            # and the next round with room tries again.
            say(f"批次暫存寫不進 state：{e}，這一輪不傳")
            return sorted(set(entries) | set(left))
        for ulid, why in cut_failed.items():
            say(f"{ulid} 切段失敗（{why}），這一筆不送，留在 outbox")
            entries.pop(ulid, None)
            left.append(ulid)
    try:
        segment_files = [f"{u}/{seg['file']}" for u in entries for seg in cuts[u]]
        if segment_files:
            try:
                with drive.stage("copy raw"):
                    _copy_batch(drive, paths, segment_files, source=batch_dir)
                    drive.check_deadline()
            except RemoteStop:
                raise                  # #744 C-22: inline upload out of budget; entries stay in the outbox
            except StoreError as e:
                publish.note_offline(entries, e)
                rec.failed(e)
                say(f"段沒傳好，這一輪不傳 session.md：{e}")
                return sorted(set(entries) | set(left))
            say(f"本輪送出的段：{', '.join(sorted({r.split('/', 1)[0] for r in segment_files}))}")
            _fault("after-segment-upload")      # segments up, session.md not: the new ones are orphans
        # #946 C-946-1: each entry says what it is about to put on Drive before session.md goes up,
        # under the session's write lock. One that cannot say so (lock busy, marker not written)
        # is not sent this round and is not a refusal: it stays, and the next round can send it.
        for ulid in list(entries):
            try:
                sent_bases[ulid] = _mark_sending(paths, drive, ulid, entries[ulid][0],
                                                 sent_bases.get(ulid), park)
            except (StoreError, OSError) as e:
                say(f"{ulid} 寫入鎖拿不到或標記寫不進去，這一筆這一輪不送，留在 outbox：{e}")
                entries.pop(ulid)
                left.append(ulid)
        # #130: session.md comes from the bytes read above, written where rclone reads
        # exactly that version. The segments an entry's manifest names are all on Drive
        # now - already there, or sent a moment ago - so its session.md may go.
        sessions = list(entries)
        if sessions:
            try:
                with drive.stage("copy session.md"):
                    _copy_batch(drive, paths, [f"{u}/session.md" for u in sessions],
                                source=batch_dir)
            except RemoteStop:
                raise
            except StoreError as e:
                publish.note_offline(entries, e)
                rec.failed(e)
                say(f"session.md 沒傳好：{e}")
                return sorted(set(entries) | set(left))
            say(f"本輪送出的 session.md：{', '.join(sorted(sessions))}")
            _fault("after-session-upload")      # session.md up, nothing confirmed yet
    finally:
        if batch_dir is not None:
            shutil.rmtree(batch_dir, ignore_errors=True)

    if not entries:
        return sorted(left)
    # C-9 (#817): the shape of the confirmation follows the number of entries it has to ask
    # Drive about. Up to `DIRECTED_BATCH_MAX` it asks one directed question per entry - is the
    # session.md in that folder the bytes this round sent (H1) - and `list_one` answers exactly
    # that for one id; the recursive listing it replaces read every session folder to answer
    # the same question about a handful, and cost `RCLONE_LIST_TIMEOUT` once per round on a
    # slow Drive. Above it the round keeps `main`'s one whole listing (C-11), whose md5s,
    # ModTimes and folder IDs answer the same three questions in a fixed number of calls
    # (spec「一批只連固定幾次 Drive」).
    directed = directed_batch(len(entries))
    looked = {}                  # {ulid: _Look} from that folder's confirmation look
    unconfirmed = {}             # {ulid: the error} of a look that said nothing either way
    if directed:
        with drive.stage("確認列表"):
            for ulid in entries:
                drive.check_deadline("本機確認")
                look = _confirmation_look(drive, ulid)      # its own budget (#787 C-2(a))
                drive.check_deadline()          # out of budget in this phase, if it is gone now
                if look.there is None:
                    unconfirmed[ulid] = look.error
                else:
                    looked[ulid] = look
        # The cleanup below dates each segment by this round's confirmation look (#787 C-2(b)):
        # a segment it cannot date is kept, never deleted on a guess, and a name the look did
        # not carry is unknown to it for the same reason. `again` (an update round's listing)
        # is no longer the source; it still serves the previous-manifest comparison.
        remote = _Listing()
        remote.update({u: look.files for u, look in looked.items()})
        remote.mtimes = {u: look.mtimes for u, look in looked.items() if look.mtimes}
        remote.file_ids = {u: look.file_ids for u, look in looked.items() if look.file_ids}   # #1069 C-4
    else:
        with drive.stage("確認列表"):
            remote = _listing_with_md5(drive)
            drive.check_deadline()
        # C-11: the listing `main` confirms with. Its md5s are H1's answer, its `.mtimes` date
        # the cleanup exactly like a directed look does (so a >K round cleans too, C-2(b)), and
        # its `.ids` are #164's `ids_after`; only a listing with no directory entries at all
        # pays one `--dirs-only` (#164, `_ids_of`).
    # A >K round whose listing failed, or which found no `sessions/` at all, confirmed nothing:
    # the loop below says which of the two per entry (main's words) and nothing leaves the outbox.
    listed = directed or isinstance(remote, dict)
    listing_error = None if listed else remote        # the StoreError, or None for「沒有 sessions/」
    if not listed:
        remote = _Listing()           # nothing confirmed, so nothing leaves the outbox
    ids_after = None             # {ulid: folder ID} now; read once, only if an update needs it
    confirmed = []               # (ulid, manifest, the folder's listing) of what left the outbox
    for ulid, (sent_md5, sent_name, sent_raw) in entries.items():
        drive.check_deadline("本機確認")
        folder = paths.outbox / ulid
        if ulid in unconfirmed:
            # A failed look says nothing either way: nothing leaves the outbox on a guess
            # (V6, #633 C-14: an unreadable answer is not "Drive has no sessions/").
            left.append(ulid)
            publish.note_offline([ulid], unconfirmed[ulid])
            rec.failed(unconfirmed[ulid])
            say(f"列不出 Drive 的檔案，{ulid} 沒能確認，留在 outbox 下一輪再試：{unconfirmed[ulid]}")
            continue
        if ulid in looked and looked[ulid].there is False:
            # Not the md5 gate: rclone said the folder itself is not there (#787 C-2(d)).
            # Still fail closed; the words say what was actually seen.
            left.append(ulid)
            say(f"{ulid} 的資料夾不在 Drive 上，這一輪確認不了，留在 outbox 下一輪再試")
            continue
        files = remote.get(ulid) or {}
        if files.get("session.md") != sent_md5:
            left.append(ulid)     # not confirmed, or changed underneath us: it stays
            if not listed:
                # A >K round that could not read its one listing: main's two sentences, so a
                # failure and「Drive 上根本沒有 sessions/」are not said the same way (C-14).
                if listing_error is not None:
                    publish.note_offline([ulid], listing_error)
                    rec.failed(listing_error)
                    say(f"列不出 Drive 的檔案，{ulid} 沒能確認，留在 outbox 下一輪再試：{listing_error}")
                else:
                    say(f"Drive 上沒有 sessions/ 可以確認，{ulid} 留在 outbox")
                continue
            now_md5 = _outbox_session_md5(folder)
            if now_md5 is not None and now_md5 != sent_md5:
                say(f"{ulid} 上傳期間又有新版本，留在 outbox 下一輪再送")
            else:
                say(f"{ulid} Drive 的 md5 與本機不符（session.md 或 raw），留在 outbox")
            continue
        if ulid in updates and isinstance(again, dict) and ulid in ids_before:
            # Was the folder purged while the copies were in flight? Its ID says so:
            # a purge then our copy re-creating it gives a new one (K.1, real Drive),
            # while another machine's ordinary cleanup - a replaced raw, a `gen+1` -
            # leaves it alone. The file names in it prove nothing (#164 replaces #155's
            # name comparison with this).
            before_id = ids_before[ulid]
            if isinstance(before_id, dict):
                # #1069 C-4: a file-ID table is compared with the same files' IDs from this
                # round's confirmation look - no call. Missing IDs: no answer, so no purge (C-6).
                now_id = getattr(remote, "file_ids", {}).get(ulid)
            else:
                if ids_after is None:
                    if directed:
                        # C-3 (#817): the folder IDs for #164 come from the one flat listing this
                        # round makes - `lsjson gdrive:sessions --dirs-only`, the source the spec
                        # names - because a directed look cannot read a folder's own ID (w4's
                        # `--stat` probe proved it is not there either). Read once per round.
                        try:
                            ids_after = drive.folder_ids()
                        except RemoteStop:
                            raise
                        except StoreError as e:
                            say(f"讀資料夾 ID 失敗：{e}")
                            ids_after = {}
                    else:
                        # C-11(d): the whole listing carries the IDs, so they cost no call; only a
                        # listing without directory entries pays one `--dirs-only` (spec: a listing
                        # that already has them is not a new call), once for the whole stage.
                        ids_after = _ids_of(drive, remote, [u for u in ids_before
                                                            if u in entries and isinstance(ids_before[u], str)], say)
                now_id = ids_after.get(ulid)
            if not now_id:
                left.append(ulid)
                say(f"{ulid} 確認時拿不到{_id_word(before_id)}，不能確認 copy 期間沒被刪，留在 outbox 下一輪再送")
                continue
            rebuilt = folder_rebuilt(before_id, now_id)
            # #1069 C-6: None cannot happen here: `now_id` is truthy (the guard above) and of the same
            # kind as `before_id` (a file-ID table only from the look's own non-empty table, a folder ID
            # only from `folder_ids()`/`.ids`), so `folder_rebuilt` answers True or False. Kept as a
            # wait for any future caller that breaks that - silent, like the pre-copy branch.
            if rebuilt is None:
                left.append(ulid)
                continue
            # everything this round put there: session.md and the segments of the manifest
            ours = {"session.md"} | {seg["file"] for seg in manifests.get(ulid, [])}
            if rebuilt and not _recreated_by_us(drive, ulid, ours, say, identity=before_id):
                # The ID moved but the folder does not look like our own copy landing on
                # a purged one, or the look could not say: waiting costs a round, taking
                # a live folder down forks the session.
                if (paths.outbox / ulid).is_dir():
                    left.append(ulid)
                continue
            if rebuilt:
                # The folder is not the one we looked at before the copies: it was
                # purged meanwhile, and the copies just landed on the folder they
                # re-created (review resurrect). Another machine's delete stands - take
                # our copy down, and keep the work as a session of its own.
                say(f"{ulid} copy 期間被別台刪掉，剛寫回去的資料夾已清掉")
                try:
                    drive._run("purge", f"gdrive:sessions/{ulid}")
                except RemoteStop:
                    raise
                except StoreError as e:
                    # Same rule as the cross-round path: no purge, no rescue.
                    say(f"{ulid} 清掉剛寫回去的資料夾失敗，不另存，留在 outbox 下一輪再判斷：{e}")
                    left.append(ulid)
                    continue
                new_id = _rescue_deleted(paths, folder, ulid, say, notices, timeout=_lock_budget(drive))
                rec.rescued(ulid, new_id)
                _forget_folder_record(paths, ulid)
                if new_id and new_id not in entries and (paths.outbox / new_id).exists():
                    left.append(new_id)          # Y goes up on the next pass
                if _outbox_pending(paths, ulid):
                    left.append(ulid)
                continue
        if any(files.get(seg["file"]) != seg["md5"] for seg in manifests.get(ulid, [])):
            # session.md is up but a segment it names is not (or has another md5): the
            # version is not whole on Drive. It stays; the next round cuts the missing
            # ones from the whole raw again (design B.5.4, B.6).
            left.append(ulid)
            say(f"{ulid} 的段在 Drive 上缺或 md5 不符，留在 outbox 下一輪補回")
            continue
        with contextlib.ExitStack() as settling:
            # #946 C-946-2b: the rename, the comparison and the bookkeeping after it run under the
            # session's write lock, so a writer's stage cannot swap in between. Without the lock
            # nothing is confirmed: the entry stays, and the next round can confirm it (its marker
            # already says what Drive has).
            try:
                settling.enter_context(session_write_lock(paths, ulid, timeout=_lock_budget(drive)))
            except (StoreError, OSError) as e:
                left.append(ulid)
                say(f"{ulid} 寫入鎖拿不到，這一輪不能確認，留在 outbox 下一輪再試：{e}")
                continue
            # An update sent when the sessions listing was absent has no prior folder ID.
            # The existing uploader can confirm it, but it cannot establish this record's
            # stronger purge precondition without that ID.
            if ulid not in updates or (isinstance(again, dict) and ulid in ids_before):
                try:
                    write_own_publish(paths, ulid, sent_md5)
                except OSError as e:
                    say(f"{ulid} 發佈紀錄寫入失敗：{e}")
            done = paths.outbox / f".done-{ulid}"
            try:
                folder.rename(done)                      # H1: compare what is *now* in there
            except OSError:
                left.append(ulid)                       # it may be gone, or a stage took it
                say(f"{ulid} 這一輪沒能確認（可能是新版本取代了它），留在 outbox 下一輪再送")
                continue
            try:
                now_md5, now_raw_name, now_raw = _entry_md5s(done, drive=drive)
            except RemoteStop:                     # #777 M-1: out of budget while comparing - it goes back as it was
                _put_back(done, folder)
                raise
            except (OSError, h.HeaderError) as e:        # R1: one bad entry is not the round's end
                warn(f"{ulid} 驗證不了，留下一次再說：{e}")
                _put_back(done, folder)
                left.append(ulid)
                continue
            if now_md5 != sent_md5 or (sent_raw and now_raw != sent_raw):
                if now_md5 != sent_md5 and _is_update(done):
                    # The version that replaced ours was staged over ours, which Drive now has
                    # (the listing above confirmed its md5): it is built on sent_md5 now.
                    publish.rebase_waiting(done, sent_bases.get(ulid), sent_md5)
                _put_back(done, folder)              # a newer version: it stays for the next round
                left.append(ulid)
                if now_md5 != sent_md5:
                    say(f"{ulid} 上傳期間又有新版本，留在 outbox 下一輪再送")
                else:
                    say(f"{ulid} Drive 的 md5 與本機不符（session.md 或 raw），留在 outbox")
                continue
            if folder.exists():
                # R1: the edit landed after we renamed our copy aside. What we sent is on
                # Drive and confirmed, so the folder we compared can go; the outbox entry
                # is a newer version, so this ULID is still waiting either way.
                publish.rebase_waiting(folder, sent_bases.get(ulid), sent_md5)
                shutil.rmtree(done, ignore_errors=True)
                left.append(ulid)
                say(f"{ulid} 上傳期間又有新版本，留在 outbox 下一輪再送")
                continue
            rec.sent(ulid)                              # #729: confirmed - recorded before anything below can raise
            shutil.rmtree(done, ignore_errors=True)
            _forget_folder_record(paths, ulid)          # confirmed: the folder is the one we think
            publish.REFUSED.pop(ulid, None)
            if ulid in manifests:
                confirmed.append((ulid, manifests[ulid], files))
    _fault("after-confirm")        # confirmed and out of the outbox, nothing cleaned yet
    _clean_segments(drive, paths, confirmed, remote, again, say)
    drive.check_deadline("本機處理")
    return sorted(left)


def _lock_budget(drive: Drive) -> float:
    """How long the uploader waits for a session's write lock (#946): `lock_timeout()`, and never
    longer than what the round has left of its deadline."""
    budget = lock_timeout()
    if drive.deadline is not None:
        budget = min(budget, drive.deadline.remaining())
    return budget


def _mark_sending(paths: Paths, drive: Drive, ulid: str, sent_md5: str, read_base: str | None,
                  park: _ParkCollector | None) -> str | None:
    """#946: write what this round sends into the entry's marker, under the session's write lock.

    The lock is held only for the write; the copy that follows is outside it, as it always was.
    Raises StoreError or OSError when the lock is not got or the marker cannot be written: the
    caller keeps the entry for the next round.
    """
    from agora import publish          # function-local: publish imports this module
    remote = park.remotes.get(ulid) if park is not None else None
    with session_write_lock(paths, ulid, timeout=_lock_budget(drive)):
        return publish.mark_sending(paths.outbox / ulid, read_base, sent_md5, remote)


def _adopt_entry(paths: Paths, ulid: str, entries: dict, documents: dict, manifests: dict,
                 *, drive: Drive | None = None) -> None:
    """Take an outbox entry that appeared during the round (a rescued Y) into this round -
    its manifest too, or its session.md would go up without its segments."""
    entries[ulid], documents[ulid] = _entry_for_batch(paths.outbox / ulid, drive=drive)
    raw_block = _raw_block(documents[ulid])
    if raw_block is not None:
        manifests[ulid] = copy.deepcopy(raw_segments(raw_block))


def _holds(doc: Path, minted: dict, body: str) -> bool:
    """Whether the local child holds the exact version that would be rescued."""
    try:
        child, child_body = h.split_document(doc.read_text(encoding="utf-8"))
        if child_body != body:
            return False

        def comparable(header):
            result = copy.deepcopy(header)
            agora = result["agora"]
            if not isinstance(agora, dict):
                raise TypeError("agora is not a mapping")
            if "raw" in agora:
                raw = agora.pop("raw")
                if not isinstance(raw, dict):
                    raise TypeError("raw is not a mapping")
                md5 = raw["md5"]
                if not isinstance(md5, str) or not re.fullmatch(r"[0-9a-f]{32}", md5):
                    raise ValueError("invalid raw md5")
            else:
                md5 = None
            result.pop("id", None)
            agora.pop("relation", None)
            return md5, yaml.safe_dump(result, sort_keys=True, allow_unicode=True)

        return comparable(child) == comparable(minted)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False


def _rescue_deleted(paths: Paths, folder: Path, ulid: str, say, notices: bool = False,
                    *, timeout: float | None = None) -> str | None:
    """N5: the session Drive no longer has - keep this edit as a session of its own.

    Returning the old version to that id would undo the other machine's deletion, so
    the content becomes a *new* session (new ULID, parents pointing at X) and X's
    outbox entry goes away with it (spec「只有自己驗過的版本離開 outbox」). Returns the
    new ULID, or None when even that failed - then X stays, so nothing is lost.
    """
    try:
        index = Index(paths)
    except (OSError, sqlite3.Error) as e:
        say(f"{ulid} 開不了索引（{e}）；留在 outbox 下一輪再試")
        return None
    budget = lock_timeout() if timeout is None else max(0.0, timeout)
    end = time.monotonic() + budget
    done = paths.outbox / f".done-{ulid}"
    with contextlib.ExitStack() as holding:
        try:
            holding.enter_context(session_write_lock(paths, ulid, timeout=max(0.0, end - time.monotonic())))
            kind = update_kind(folder)   # read before the claim: the marker goes with the folder
            folder.rename(done)          # V1: claim it before reading, like H1 does - what we
        except (StoreError, OSError) as e:
            say(f"{ulid} 寫入鎖拿不到或改名失敗，留在 outbox 下一輪再試：{e}")
            return None             # rescue is whatever we took, never a version a `stage`
                                    # swaps in while we work (that one waits for the next round)
        try:
            text = (done / "session.md").read_text(encoding="utf-8")
            hdr, body = h.split_document(text)
            named = h.agora_of(hdr).get("raw")
            name = raw_name(named) if named else None
            raw = (done / name) if name else None      # the path: an 800 MB raw is not read into memory here
        except (OSError, UnicodeError, h.HeaderError, StoreError) as e:
            say(f"{ulid} 雲端沒有，而且讀不出這筆（{e}）；留在 outbox 等你處理")
            _put_back(done, folder)
            return None
        new_ulid = h.new_ulid()
        new_hdr = copy.deepcopy(hdr)
        # A continue is the one write that is a relation of its own; an edit is not, and
        # keeps X's (spec「continue 另存的用 continue，其他沿用」, review G2)
        if kind == "continue":
            new_hdr["agora"]["relation"] = "continue"
        new_hdr["id"] = f"agora:{new_ulid}"
        # Y continues the line: X's own parents, then X (spec「parents 指向 X」, review V3)
        new_hdr["agora"]["parents"] = [*(h.agora_of(hdr).get("parents") or []),
                                       {"id": f"agora:{ulid}"}]
        agora = h.agora_of(hdr)
        source = agora.get("source") or {}
        if source.get("session_id"):
            for child in index.children(ulid):
                chdr = index.header(child) or {}
                cagora = h.agora_of(chdr)
                csource = cagora.get("source") or {}
                if (cagora.get("relation") == "continue"
                        and csource.get("agent") == source.get("agent")
                        and csource.get("session_id") == source.get("session_id")
                        and _holds(paths.mirror / child / "session.md", new_hdr, body)
                        and (name is None or (paths.mirror / child / name).is_file())):
                    shutil.rmtree(done, ignore_errors=True)
                    line = f"{ulid} 已被別台刪除，這次的修改沿用已另存的 {child}"
                    if notices:
                        _notice(paths, line)
                    say(line)
                    return child
        new_hdr["agora"].pop("raw", None)           # stage names the raw and hashes it again
        try:
            y = stage(paths, new_hdr, body, raw)
        except OSError as e:
            say(f"{ulid} 另存新 Session 失敗（{e}）；留在 outbox 等你處理")
            _put_back(done, folder)
            return None
        remember(paths, y)     # V2: Y is a session of this machine now - mirror and index,
                               # or it would only exist on Drive (P1 all over again)
        shutil.rmtree(done, ignore_errors=True)   # only the version we claimed; if an edit
                                                  # landed in `folder` it stays for the next round
        line = f"{ulid} 已被別台刪除，這次的修改存成了 {new_ulid}"
        if notices:
            _notice(paths, line)
        say(line)
        return new_ulid


def _notice(paths: Paths, line: str) -> None:
    """Leave a line for the next command to say out loud.

    The background's own output goes to upload.log, which nobody reads: without this the
    user edits X, X is gone on Drive, and the new session is a name they never see
    (spec「下一個指令提醒」, review V4).
    """
    paths.state.mkdir(parents=True, exist_ok=True)
    with open(paths.state / "notices", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def take_notices(paths: Paths) -> list[str]:
    """The notices waiting to be said, once: saying them is the whole point, so they go."""
    path = paths.state / "notices"
    try:
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line]
    except OSError:
        return []
    path.unlink(missing_ok=True)
    return lines


def _entry_snapshot(folder: Path) -> tuple[str, str | None, bytes]:
    """session.md's md5, the raw it names, and its own bytes - all from one read.

    The uploader sends the bytes it hashed; reading session.md twice let a `stage` in
    between give the md5 of one version and the header of another (#130). The header
    is checked by `_entry_header`, the same one `read_entry` uses (review W1).
    """
    data = _entry_bytes(folder)
    _, name = _entry_header(folder, data)
    return hashlib.md5(data).hexdigest(), name, data


def _entry_for_batch(folder: Path, *, drive: Drive | None = None) -> tuple[tuple[str, str | None, str | None], bytes]:
    """The entry as this round reads it, and the session.md bytes those md5s describe."""
    session_md5, name, data = _entry_snapshot(folder)
    return (session_md5, name, _md5_deadlined(folder / name, drive) if name else None), data


def _outbox_session_md5(folder: Path) -> str | None:
    """session.md's md5 right now, or None when it cannot be read (it may be gone)."""
    try:
        return hashlib.md5((folder / "session.md").read_bytes()).hexdigest()
    except OSError:
        return None


def _entry_md5s(folder: Path, *, drive: Drive | None = None) -> tuple[str, str | None, str | None]:
    """(session.md md5, the raw's file name and md5 - both None when there is no raw)."""
    session_md5, name, _ = _entry_snapshot(folder)
    return session_md5, name, _md5_deadlined(folder / name, drive) if name else None



def _named_raw(folder: Path) -> str | None:
    """The raw this entry's session.md points at, or None (no entry, no raw, unreadable).

    An entry may also hold the raw of the version it replaced (`stage` keeps that one
    for an uploader that listed it a moment ago); this is the one that belongs to it.
    """
    try:
        named = h.agora_of(read_entry(folder)).get("raw")
        return raw_name(named) if named else None
    except (h.HeaderError, StoreError):
        return None


def _put_back(done: Path, folder: Path) -> None:
    """Undo a `.done-` rename: a version already in `folder` wins, otherwise the one we
    compared goes back where it was (N7). Used by the uploader comparing, by the
    rescue saving a session under a new id, and by the next command tidying up."""
    if folder.exists():
        shutil.rmtree(done, ignore_errors=True)
        return
    try:
        done.rename(folder)
    except OSError:
        # G6: only a newer version in its place makes ours safe to drop (a stage that
        # swapped in just now). Anything else - permissions and the like - keeps it
        # set aside, where it still counts as waiting (K1) and the next uploader tries.
        if folder.exists():
            shutil.rmtree(done, ignore_errors=True)


def push_outbox(drive: Drive, paths: Paths, warn=warn, notices: bool = False, *,
                selected: set[str] | None = None,
                exclude: set[str] | frozenset[str] | None = None) -> list[str]:
    """Send the outbox in one batch; return the ULIDs still waiting (they stay).

    `warn` is where the per-entry failures go when a caller wants its own sink -
    the interactive mode's waiting window, which does not see our stderr (review L5).
    """
    kw = {"exclude": exclude} if exclude else {}
    return upload_batch(drive, paths, warn=warn, notices=notices, selected=selected, **kw)


def bad_count(paths: Paths) -> int:
    """Broken entries set aside in outbox/.bad and pending/.bad (R2)."""
    return sum(len(list(d.iterdir())) for d in (paths.outbox / ".bad", paths.pending / ".bad") if d.exists())


def quarantine(path: Path, bad_dir: Path, message: str) -> None:
    """Move a broken local file aside instead of deleting it; it may hold the only copy."""
    bad_dir.mkdir(parents=True, exist_ok=True)
    target = bad_dir / path.name
    if target.exists():
        shutil.rmtree(target) if target.is_dir() else target.unlink()
    path.rename(target)
    warn(f"{message}（移到 {target}）")


# ---------------------------------------------------------------------------
# Mirror and index
# ---------------------------------------------------------------------------


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").lower()


#: How long ONE index write waits for another process's write (#222). A write is a few rows, so
#: the wait is almost always milliseconds; the bound is for a stuck writer, and past it the error
#: is raised for the caller to decide (see `remember`). A call with several writes can wait this
#: long for each.
INDEX_BUSY_MS = 30_000
#: Under `<cache>/`: one empty file per session `remember` could not index (see `index_pending`).
PENDING_INDEX = "pending-index"
_ULID_NAME = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")
_INDEX_TABLES = {"sessions", "fts", "cloud_missing"}


def _is_corrupt(e: sqlite3.DatabaseError) -> bool:
    """A damaged database file (CORRUPT, NOTADB) - and only that: busy, locked, read-only,
    I/O, full and schema errors are about the situation, not the file, so nothing is deleted (#872)."""
    return getattr(e, "sqlite_errorcode", None) in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def _is_ioerr(e: sqlite3.DatabaseError) -> bool:
    """An I/O error (SQLITE_IOERR and its extended codes): the state at that moment, not the file (#886)."""
    code = getattr(e, "sqlite_errorcode", None)
    return code is not None and code & 0xFF == sqlite3.SQLITE_IOERR


def _delete_fts(db: sqlite3.Connection, ulid: str, rowid: int) -> None:
    """Delete `ulid`'s fts row by `rowid` (read from sessions before deleting it), falling back to a scan."""
    hit = db.execute("SELECT ulid FROM fts WHERE rowid=?", (rowid,)).fetchone()
    if hit is not None and hit[0] == ulid:
        db.execute("DELETE FROM fts WHERE rowid=?", (rowid,))
    else:
        db.execute("DELETE FROM fts WHERE ulid=?", (ulid,))


def _write_row(db: sqlite3.Connection, ulid: str, md5: str, header: dict, body: str) -> None:
    """Delete any prior row for `ulid` and insert the new one inside an open transaction."""
    source = h.agora_of(header).get("source") or {}
    text = normalize("\n".join([
        str(header.get("title") or ""), str(header.get("description") or ""),
        " ".join(map(str, header.get("tags") or [])), " ".join(map(str, header.get("refs") or [])), body,
    ]))
    # fts.ulid is UNINDEXED: deleting there scans the whole table, so skip it for a new session (#866)
    # and delete by sessions' rowid when the two tables match (#1027).
    row = db.execute("SELECT rowid FROM sessions WHERE ulid=?", (ulid,)).fetchone()
    db.execute("DELETE FROM sessions WHERE ulid=?", (ulid,))
    if row is not None:
        with stage_timing.stage("fts_delete"):
            _delete_fts(db, ulid, row[0])
    db.execute("DELETE FROM cloud_missing WHERE ulid=?", (ulid,))
    rowid = db.execute(
        "INSERT INTO sessions VALUES (?,?,?,?,?,?,?)",
        (ulid, md5, json.dumps(header, ensure_ascii=False, default=str), text,
         source.get("agent"), source.get("session_id"), sort_date(header)),
    ).lastrowid
    db.execute(
        "INSERT INTO fts(rowid, ulid, text) "
        "SELECT CASE WHEN EXISTS(SELECT 1 FROM fts WHERE rowid=?) THEN NULL ELSE ? END, ?, ?",
        (rowid, rowid, ulid, text),
    )


def _sqlite_timeout(drive: Drive | None) -> float:
    if drive is not None and drive.deadline is not None:
        return max(0.0, min(2.0, drive.deadline.remaining()))
    return 2.0


def _index_base(paths: Paths, ulid: str, drive: Drive | None = None) -> tuple:
    """Read `ulid`'s md5 from `index.sqlite` read-only without flock or rebuild (#800)."""
    if drive is not None:
        drive.check_deadline("索引")
    db_path = paths.cache / "index.sqlite"
    if not db_path.exists():
        return ("norow",)
    db = None
    try:
        timeout = _sqlite_timeout(drive)
        db = sqlite3.connect(f"{db_path.absolute().as_uri()}?mode=ro", uri=True, timeout=timeout)
        if drive is not None:
            drive.check_deadline("索引")
        if db.execute("PRAGMA user_version").fetchone()[0] != INDEX_VERSION:
            return ("error", StoreError("index version mismatch"))
        have = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not (_INDEX_TABLES <= have):
            return ("error", StoreError("index schema incomplete"))
        row = db.execute("SELECT md5 FROM sessions WHERE ulid=?", (ulid,)).fetchone()
        if drive is not None:
            drive.check_deadline("索引")
        return ("row", row[0]) if row else ("norow",)
    except sqlite3.Error as e:
        if drive is not None:
            drive.check_deadline("索引")
        return ("error", e)
    finally:
        if db is not None:
            db.close()


def _file_id(path: Path) -> tuple[int, int] | None:
    """(st_dev, st_ino) for `path`, or None if missing (#999)."""
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def _record_once(paths: Paths, ulid: str, expect: str, md5: str, header: dict, body: str,
                 drive: Drive | None = None) -> bool | None:
    """One attempt to conditionally update `index.sqlite` without flock or rebuild (#800, #999).

    Returns None when the index file was replaced before COMMIT.
    """
    if drive is not None:
        drive.check_deadline("索引")
    db_path = paths.cache / "index.sqlite"
    fid = _file_id(db_path)
    if fid is None:
        return False
    db = None
    try:
        timeout = _sqlite_timeout(drive)
        db = sqlite3.connect(f"{db_path.absolute().as_uri()}?mode=rw", uri=True,
                             timeout=timeout, isolation_level=None)
        if drive is not None:
            drive.check_deadline("索引")
        if db.execute("PRAGMA user_version").fetchone()[0] != INDEX_VERSION:
            warn(f"{ulid} 推送後略過更新索引：版本不符")
            return False
        have = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not (_INDEX_TABLES <= have):
            warn(f"{ulid} 推送後略過更新索引：資料表不完整")
            return False
        if drive is not None and drive.deadline is not None:
            drive.check_deadline("索引")
            db.execute(f"PRAGMA busy_timeout = {int(_sqlite_timeout(drive) * 1000)}")
        db.execute("BEGIN IMMEDIATE")
        committed = False
        try:
            if drive is not None:
                drive.check_deadline("索引")
            row = db.execute("SELECT md5 FROM sessions WHERE ulid=?", (ulid,)).fetchone()
            if row is None or row[0] != expect:
                return False
            mirror_file = paths.mirror / ulid / "session.md"
            try:
                current = md5_file(mirror_file) if mirror_file.is_file() else None
            except OSError:
                current = None
            if drive is not None:
                drive.check_deadline("索引")
            if current != md5:
                return False
            _write_row(db, ulid, md5, header, body)
            if drive is not None:
                drive.check_deadline("索引")
            db.execute("COMMIT")
            committed = True
            return True if _file_id(db_path) == fid else None
        finally:
            if not committed and db.in_transaction:
                db.execute("ROLLBACK")
    except sqlite3.Error as e:
        if drive is not None:
            drive.check_deadline("索引")
        warn(f"{ulid} 推送後無法更新索引（{e}），略過")
        return False
    finally:
        if db is not None:
            db.close()


def record_pushed(paths: Paths, ulid: str, expect: str, md5: str, header: dict, body: str,
                  drive: Drive | None = None) -> bool:
    """Conditionally update `index.sqlite` after a verified push without flock or rebuild (#800, #999)."""
    for _ in range(2):
        res = _record_once(paths, ulid, expect, md5, header, body, drive=drive)
        if res is not None:
            return res
    warn(f"{ulid} 推送後無法更新索引：索引檔連續被替換，略過")
    return False


def _backup_rejected(paths: Paths, ulid: str, mirror_md5: str, snapshot: bytes) -> tuple[bool, Path | str]:
    """Atomically save the rejected mirror snapshot to `<state>/push-rejected/<ulid>-<md5>.md`."""
    dest = paths.state / "push-rejected" / f"{ulid}-{mirror_md5}.md"
    try:
        if dest.is_file() and dest.read_bytes() == snapshot:
            return True, dest
    except OSError:
        pass
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(snapshot)
            os.replace(tmp, dest)
        finally:
            Path(tmp).unlink(missing_ok=True)
        return True, dest
    except OSError as e:
        return False, str(e)


class Index:
    #: set by `sync` when the listing failed and it fell back to this local index (#744 C-7)
    offline_error: StoreError | None = None
    #: set by `sync(keep_listing=True)`: the round's own listing, for a strict search's leases (#835 M-2)
    listing: "_Listing | None" = None

    def __init__(self, paths: Paths):
        with stage_timing.stage("index_open"):
            paths.cache.mkdir(parents=True, exist_ok=True)
            self._paths = paths
            self._building = False
            self._file: tuple[int, int] | None = None
            path = paths.cache / "index.sqlite"
            if path.exists():
                with open(paths.cache / "index.lock", "a") as shared:
                    with stage_timing.stage("index_lock"):
                        fcntl.flock(shared, fcntl.LOCK_SH)
                    try:
                        self._connect(path)
                        if self._ready():
                            return
                    except sqlite3.DatabaseError as e:
                        if not (_is_corrupt(e) or _is_ioerr(e)):
                            raise
                    self._drop_connection()
            # Setting up - and filling a new index from the mirror - is one step under the lock, and
            # `user_version` is written last: a second process either waits here or sees an index
            # that is not ready yet, never a half-filled one that looks done.
            with open(paths.cache / "index.lock", "a") as lock:
                with stage_timing.stage("index_lock"):
                    fcntl.flock(lock, fcntl.LOCK_EX)
                existed = path.exists()
                try:
                    bumped = self._setup_again_on_ioerr(path)
                except sqlite3.DatabaseError as e:
                    # A confirmed-corrupt file (CORRUPT / NOTADB, nothing else) is a cache: delete it
                    # and take the version-bump road. Re-probed under the lock, so a process that lost
                    # the race finds the good index the winner built. One retry: a new file that
                    # fails again is raised as it is (#872).
                    if not (existed and _is_corrupt(e)):
                        raise
                    self._drop_connection()
                    path.unlink()
                    warn(f"索引檔損壞（{e.sqlite_errorname}），已刪除並從 mirror 重建")
                    bumped = self._setup_again_on_ioerr(path)
                if bumped is None:      # another process finished while we waited
                    return
                if bumped:
                    self._building = True
                    try:
                        with stage_timing.stage("index_rebuild"):
                            self.rebuild_from_mirror(paths)
                    finally:
                        self._building = False
                with self._tx():
                    self.db.execute(f"PRAGMA user_version = {INDEX_VERSION}")

    def _drop_connection(self) -> None:
        if hasattr(self, "db"):
            self.db.close()
            del self.db

    def _setup_again_on_ioerr(self, path: Path) -> bool | None:
        """`_setup`, once more on a new connection after an I/O error (#886): the one place that
        retries one; a second error is raised as it is. Never a reason to delete (see `_is_corrupt`)."""
        try:
            return self._setup(path)
        except sqlite3.DatabaseError as e:
            if not _is_ioerr(e):
                raise
            self._drop_connection()
            return self._setup(path)

    def _setup(self, path: Path) -> bool | None:
        """Everything under the lock before the rebuild; None: the index is ready, nothing to do."""
        if not path.exists():
            # A deleted index (the way to rebuild it) can leave its -wal / -shm behind, and a
            # new database must not inherit them.
            for stale in ("-wal", "-shm"):
                path.with_name(path.name + stale).unlink(missing_ok=True)
        if not hasattr(self, "db"):
            self._connect(path)
        self._to_wal()      # only here: switching needs the database to itself
        if self._ready():
            return None
        bumped = self.db.execute("PRAGMA user_version").fetchone()[0] != INDEX_VERSION
        with self._tx():
            if bumped:
                for table in sorted(_INDEX_TABLES):    # not executescript: it would COMMIT first
                    self.db.execute(f"DROP TABLE IF EXISTS {table}")
            self.db.execute("""CREATE TABLE IF NOT EXISTS sessions (
                ulid TEXT PRIMARY KEY, md5 TEXT, header TEXT, body TEXT,
                agent TEXT, source_id TEXT, created TEXT)""")
            self.db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
                ulid UNINDEXED, text, tokenize='trigram')""")
            self.db.execute("CREATE TABLE IF NOT EXISTS cloud_missing (ulid TEXT PRIMARY KEY)")
        return bumped

    def _connect(self, path: Path) -> None:
        # Autocommit: a transaction is only what `_tx` opens, so no statement holds a lock by accident.
        # `timeout` is SQLite's busy handler: the one bound on how long a write waits (INDEX_BUSY_MS).
        self.db = sqlite3.connect(path, timeout=INDEX_BUSY_MS / 1000, isolation_level=None)
        self._file = _file_id(path)
        self.db.execute("PRAGMA synchronous = NORMAL")

    def _to_wal(self) -> None:
        """WAL: readers and the one writer do not block each other, writers queue. Leaves
        index.sqlite-wal / -shm beside the file; they go with it (it is a cache: delete all three).

        The mode is kept in the file, so this is for a new index or one an older agora left in
        rollback-journal mode - and only under the build lock. A reader holding the index is
        waited out by SQLite's busy handler; a writer holding the write lock (an older agora
        mid-write) makes the switch fail at once, so that case is retried here. Every attempt
        gets only the time left, so the whole thing stays within INDEX_BUSY_MS.
        An I/O error is not absorbed by this loop: it goes to `_setup_again_on_ioerr` (#886).
        """
        deadline = time.monotonic() + INDEX_BUSY_MS / 1000
        while True:
            left = deadline - time.monotonic()
            self.db.execute(f"PRAGMA busy_timeout = {max(int(left * 1000), 1)}")
            try:
                self.db.execute("PRAGMA journal_mode = WAL")
                break
            except sqlite3.OperationalError as e:
                if _is_ioerr(e) or time.monotonic() >= deadline:     # an I/O error: `_setup_again_on_ioerr`
                    raise
                time.sleep(0.02)
        self.db.execute(f"PRAGMA busy_timeout = {INDEX_BUSY_MS}")

    def _ready(self) -> bool:
        """The right version with all its tables: nothing to create."""
        if self.db.execute("PRAGMA user_version").fetchone()[0] != INDEX_VERSION:
            return False
        if self.db.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
            return False        # left by an older agora: switched under the lock, data kept
        have = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return _INDEX_TABLES <= have

    @contextlib.contextmanager
    def _tx(self):
        """One short write transaction, taking the write lock first (`BEGIN IMMEDIATE`).

        Waits up to `INDEX_BUSY_MS` for the lock, then `sqlite3.OperationalError` is raised.
        Taking the lock before the first read is what makes delete-then-insert one step: two
        processes indexing the same ulid cannot interleave into a UNIQUE failure.
        """
        with stage_timing.stage("db_lock") if not self._building else contextlib.nullcontext():
            self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            if self.db.in_transaction:      # SQLite rolls some errors back by itself
                self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    def rebuild_from_mirror(self, paths: Paths) -> "Index":
        """Fill an index that has just been emptied (a version bump, a deleted db)
        from the mirror, which is the local truth and needs no Drive (review M3)."""
        for md in sorted(paths.mirror.glob("*/session.md")):
            try:
                index_file(self, md)
            except (h.HeaderError, OSError, UnicodeDecodeError):
                continue
        return self

    def known(self) -> dict[str, str]:
        return dict(self.db.execute("SELECT ulid, md5 FROM sessions"))

    def md5(self, ulid: str) -> str | None:
        """The session.md md5 this row holds; None without a row (#610).

        Only the md5 column is read: the header is not parsed (`row` raises on a broken one).
        """
        row = self.db.execute("SELECT md5 FROM sessions WHERE ulid=?", (ulid,)).fetchone()
        return row[0] if row else None

    def _write(self, apply: Callable[[], None]) -> None:
        path = self._paths.cache / "index.sqlite"
        for _ in range(2):
            with self._tx():
                apply()
            if self._building or _file_id(path) == self._file:
                return
            fresh = Index(self._paths)
            self.db.close()
            self.db, self._file = fresh.db, fresh._file
        raise sqlite3.OperationalError("index file replaced while writing")

    def put(self, ulid: str, md5: str, header: dict, body: str) -> None:
        self._write(lambda: _write_row(self.db, ulid, md5, header, body))

    def drop(self, ulid: str) -> None:
        self._write(lambda: self._delete(ulid))

    def _delete(self, ulid: str) -> None:
        row = self.db.execute("SELECT rowid FROM sessions WHERE ulid=?", (ulid,)).fetchone()
        self.db.execute("DELETE FROM sessions WHERE ulid=?", (ulid,))
        if row is not None:
            _delete_fts(self.db, ulid, row[0])
        self.db.execute("DELETE FROM cloud_missing WHERE ulid=?", (ulid,))

    def add_missing(self, ulids: Iterable[str]) -> None:
        """Mark sessions Drive does not have, one short transaction (#600).

        Only ever called for a session that a complete listing left out *and* a directed
        look said is not there (Q4, #159): a half-read drive must not move a single marker,
        or an offline machine would declare the whole library deleted on the next start.
        Incremental, so each confirmed session is on disk before the next look starts.
        """
        rows = [(ulid,) for ulid in sorted(ulids)]
        self._write(lambda: self.db.executemany("INSERT OR IGNORE INTO cloud_missing VALUES (?)", rows))

    def unmark_missing(self, ulids: Iterable[str]) -> None:
        """Drop markers for sessions a complete listing shows again (or no longer candidates)."""
        rows = [(ulid,) for ulid in sorted(ulids)]
        self._write(lambda: self.db.executemany("DELETE FROM cloud_missing WHERE ulid=?", rows))

    def cloud_has(self, ulid: str) -> bool:
        """Whether Drive still has this session (T1 R6). One we never indexed counts as local."""
        return self.db.execute("SELECT 1 FROM cloud_missing WHERE ulid=?", (ulid,)).fetchone() is None

    def missing_in_cloud(self) -> list[str]:
        """The sessions another machine deleted: kept here, searchable, marked."""
        return [r[0] for r in self.db.execute("SELECT ulid FROM cloud_missing ORDER BY ulid")]

    def row(self, ulid: str) -> tuple[str, dict] | None:
        row = self.db.execute("SELECT md5, header FROM sessions WHERE ulid=?", (ulid,)).fetchone()
        if not row:
            return None
        if not isinstance(row[1], str):   # NULL or a non-text cell: "unreadable", not a TypeError (v7 A)
            raise ValueError("index header is not text")
        header = json.loads(row[1])
        if not isinstance(header, dict):
            raise ValueError("index header is not a mapping")
        return row[0], h.upgrade(header)

    def header(self, ulid: str) -> dict | None:
        row = self.db.execute("SELECT header FROM sessions WHERE ulid=?", (ulid,)).fetchone()
        return h.upgrade(json.loads(row[0])) if row else None   # rows cached before v4 (V1)

    @staticmethod
    def _source_from_header(raw: bytes | None) -> tuple[str | None, str | None] | None:
        """Return `(agent, source_id)` from raw header bytes, or `None` if unreadable."""
        if raw is None:
            return None
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            return None
        if not isinstance(data, dict):
            return None
        hdr = h.upgrade(data)
        if "agora" not in hdr:
            return None, None
        agora = hdr["agora"]
        if not isinstance(agora, dict):
            return None
        if "source" not in agora:
            return None, None
        src = agora["source"]
        if not isinstance(src, dict):
            return None

        def _val(v) -> str | None:
            if isinstance(v, str):
                return v
            if isinstance(v, int) and not isinstance(v, bool):
                return str(v)
            return None

        return _val(src.get("agent")), _val(src.get("session_id"))

    def _iter_sources(self) -> Iterator[tuple[str, str | None, str | None]]:
        """Yield `(ulid, agent, source_id)` for live sessions, reading only `header`."""
        rows = self.db.execute(
            "SELECT ulid, CAST(header AS BLOB) FROM sessions "
            "WHERE ulid NOT IN (SELECT ulid FROM cloud_missing)"
        )
        for ulid, raw in rows:
            parsed = self._source_from_header(raw)
            if parsed is None:
                row = self.db.execute(
                    "SELECT agent, source_id FROM sessions WHERE ulid=?",
                    (ulid,),
                ).fetchone()
                if row is not None:
                    yield ulid, row[0], row[1]
            else:
                yield ulid, parsed[0], parsed[1]

    def by_source(self, agent: str, source_id: str) -> list[str]:
        """Sessions imported from this agent session, newest first.

        Reads `header` (`agora.source`) rather than the columns after `body`,
        falling back to those columns only for unreadable headers. Sessions
        Drive no longer has are excluded (T1 3.4).
        """
        with stage_timing.stage("by_source"):
            if agent is None or source_id is None:
                return []
            return sorted(
                (ulid for ulid, a, s in self._iter_sources() if a == agent and s == source_id),
                reverse=True,
            )

    def sources(self) -> dict[tuple[str, str], list[str]]:
        """Every (agent, source_id) group at once, newest first.

        What `by_source` answers, one pass over `header` instead of one per listed
        agent session (#486): the caller that wants them all (the import tab) must
        not scan the table once per session. Sessions Drive no longer has are left
        out here too (T1 3.4). A row whose agent or source id is missing or
        unsupported (not `str` or `int`, excluding `bool`) gets no key, because
        `by_source` cannot find it either; an empty string source id is a real value
        here exactly as it is for `by_source`.
        """
        grouped: dict[tuple[str, str], list[str]] = {}
        for ulid, agent, source_id in self._iter_sources():
            if agent is None or source_id is None:
                continue
            grouped.setdefault((agent, source_id), []).append(ulid)
        for ulids in grouped.values():
            ulids.sort(reverse=True)
        return grouped

    def children(self, ulid: str) -> list[str]:
        """Sessions that continue or merge from this one (refs alone do not count).

        A session Drive no longer has is not a child (T1 3.4): it must not hold up
        a delete here, and it must not make the import tab think this one already
        branched.
        """
        with stage_timing.stage("children"):
            target = f"agora:{ulid}"
            rows = self.db.execute("SELECT ulid, header FROM sessions")
            return [u for u, hdr in rows if self.cloud_has(u)
                    and any(isinstance(p, dict) and p.get("id") == target
                            for p in h.agora_of(h.upgrade(json.loads(hdr))).get("parents") or [])]

    def search(self, filters: list[tuple[tuple[str, ...], str, str]],
               *, sort: str = "date", snippets: bool = True,
               ulids: list[str] | set[str] | tuple[str, ...] | None = None) -> list[tuple[str, dict, str]]:
        """[(ulid, header, snippet)] matching every filter, newest first.

        `sort="date"` (the default) orders by the conversation date, with the
        header's `updated_at` and then the ULID as the quieter keys; `sort="updated"`
        (#302) orders by `agora.updated_at` alone and lets the ULID break ties - the
        header that was touched last comes first. That `updated_at` is "the header
        last moved" (`edit --add-tag` refreshes it, DRAFT-205 M2), not the last
        conversation activity.

        A ("text",) filter matches the reading version plus the header's text
        fields; the first one picks candidates through FTS5 (or a scan when
        it is shorter than three characters, which trigram cannot match).
        """
        texts = [normalize(value) for path, _op, value in filters if path == (h.TEXT_KEY,)]
        others = [f for f in filters if f[0] not in ((h.TEXT_KEY,), ("cloud",))]
        # `cloud=no|yes` asks about the marker, which is not in the header (T1 3.4)
        clouds = {value for path, _op, value in filters if path == ("cloud",)}
        kw = texts[0] if texts else ""
        if ulids is not None:
            if kw:
                raise ValueError("ulids cannot be combined with a text query")
            id_list = list(ulids)
            if not id_list:
                return []
            cols = "ulid, header, body" if snippets else "ulid, header, ''"
            rows = []
            for start in range(0, len(id_list), 500):
                chunk = id_list[start:start + 500]
                placeholders = ", ".join("?" for _ in chunk)
                rows.extend(self.db.execute(
                    f"SELECT {cols} FROM sessions WHERE ulid IN ({placeholders})", chunk
                ).fetchall())
        elif not kw:
            cols = "ulid, header, body" if snippets else "ulid, header, ''"
            rows = self.db.execute(f"SELECT {cols} FROM sessions")
        elif len(kw) < 3:
            rows = self.db.execute(
                "SELECT ulid, header, body FROM sessions WHERE instr(body, ?) > 0", (kw,))
        else:
            phrase = '"' + kw.replace('"', '""') + '"'
            rows = self.db.execute(
                "SELECT s.ulid, s.header, s.body FROM fts JOIN sessions s USING (ulid) "
                "WHERE fts MATCH ?", (phrase,))
        hits = []
        for ulid, hdr_json, body in rows:
            if clouds and (("no" in clouds) == self.cloud_has(ulid)):
                continue        # the marker says the other thing
            hdr = h.upgrade(json.loads(hdr_json))
            if all(t in body for t in texts[1:]) and all(_matches(hdr, *f) for f in others):
                hits.append((ulid, hdr, _snippet(body, kw) if (snippets or kw) else ""))
        if sort == "updated":
            # #302: what the header touched last comes first; the ULID breaks a tie.
            hits.sort(key=lambda hit: (str(h.agora_of(hit[1]).get("updated_at") or ""), hit[0]),
                      reverse=True)
        else:
            hits.sort(key=lambda hit: (sort_date(hit[1]), str(h.agora_of(hit[1]).get("updated_at")), hit[0]),
                      reverse=True)
        return hits


def sort_date(header: dict) -> str:
    """When the conversation happened: the source session, else generated.at, else the import."""
    agora = h.agora_of(header)
    generated = header.get("generated") if isinstance(header.get("generated"), dict) else {}
    return str((agora.get("source") or {}).get("created_at") or generated.get("at") or agora.get("created_at") or "")


def _matches(hdr: dict, path: tuple[str, ...], op: str, value: str) -> bool:
    node = hdr
    for key in path:
        node = node.get(key) if isinstance(node, dict) else None
    items = node if isinstance(node, list) else [node]
    for item in items:
        if item is None:
            continue
        if op == "=" and str(item) == value:
            return True
        if op == "~=" and normalize(value) in normalize(str(item)):
            return True
    return False


def _snippet(body: str, kw: str, width: int = 30) -> str:
    pos = body.find(kw) if kw else 0
    pos = max(pos, 0)
    start = max(0, pos - width)
    text = body[start:pos + len(kw) + width].replace("\n", " ")
    return ("…" if start else "") + text + ("…" if pos + len(kw) + width < len(body) else "")


def continuing(paths: Paths, ulid: str) -> bool:
    """A continue is running on this session right now (T1 3.1, review G1).

    The record's own lock, not its existence: a run whose agent is gone, or one
    whose `_finish` keeps failing, leaves the record behind for good, and a file
    that merely exists would keep that session from being marked, from being
    pulled away, and from being deleted - for ever.
    """
    path = paths.pending / f"{ulid}.json"
    if not path.exists():
        return False
    try:
        with open(path) as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True        # somebody holds it: a live continue (C1)
    return False           # nobody does: what is left of an interrupted one


def continuing_details(paths: Paths, ulid: str) -> dict | None:
    """Who is continuing this Session right now, from the winner's pending record (#90).

    `continuing` stays the authority on yes/no: a record nobody holds is a leftover,
    not a run, and must not be described as one. When somebody does hold it, this
    answers the record's own fields (`agent`, `dir`, `started_at`) so a refusal can
    say who is in there; a record that cannot be read answers `{}` - the same thing the
    old message said, "somebody is continuing", and nothing more.
    """
    if not continuing(paths, ulid):
        return None
    try:
        record = json.loads((paths.pending / f"{ulid}.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return record if isinstance(record, dict) else {}


def kick_uploader(paths: Paths) -> str | None:
    """Make sure something is looking after the outbox and the trash queue.

    The command that notices them does not send them itself: a sync in the foreground
    is the wait T3 is here to remove, and after a failed upload the first `search` would
    be slow again (review N3). Not being able to start one means one is already running,
    and it looks again before it lets the lock go.

    Returns what the starter said, so the caller can word its reminder by what is
    actually true: somebody uploading, or nothing running and entries still here
    (review P5). None when there was nothing to do.
    """
    from agora import background        # imported here: background imports this module
    if (waiting_ulids(paths) - parked_ulids(paths)) or queued_for_trash(paths):   # K1: set-aside ones too; #880: skip parked
        return background.start(paths)
    return None


def _unfinished(paths: Paths) -> dict[str, dict]:
    """What sync last saw for sessions whose raw was not whole, or not readable (#119).

    A record is `{session_md5, raw_manifest, raw_fingerprint, legacy}`. For a raw that
    is still being written: the same session.md and the same fingerprint (the manifest's
    (file, md5) with what Drive lists for each now) mean downloading again could only
    reach the same "not written yet" - so it does not. For a raw this version does not
    read (`legacy: true`, design E.1): the session is indexed and kept, and the record
    only says that nobody needs to look at it again until its session.md changes.
    A missing, broken or version-1 file is the same as no memory: the next sync
    downloads once and writes it again.
    """
    try:
        data = json.loads((paths.state / UNFINISHED_FILE).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    if not isinstance(data, dict) or data.get("version") != 2:
        return {}
    entries = data.get("sessions")
    if not isinstance(entries, dict):
        return {}
    found: dict[str, dict] = {}
    for ulid, record in entries.items():
        if not isinstance(ulid, str) or not isinstance(record, dict):
            continue
        manifest = record.get("raw_manifest")
        if (isinstance(record.get("session_md5"), str)
                and isinstance(record.get("raw_fingerprint"), str)
                and isinstance(manifest, list)
                and all(isinstance(row, list) and len(row) == 2
                        and all(isinstance(x, str) for x in row) for row in manifest)):
            found[ulid] = {"session_md5": record["session_md5"], "raw_manifest": manifest,
                           "raw_fingerprint": record["raw_fingerprint"],
                           "legacy": record.get("legacy") is True}
    return found


def _write_unfinished(paths: Paths, entries: dict[str, dict]) -> None:
    paths.state.mkdir(parents=True, exist_ok=True)
    write_atomic(paths.state / UNFINISHED_FILE,
                 json.dumps({"version": 2, "sessions": entries},
                            ensure_ascii=False, sort_keys=True))


def _folder_files(remote: dict, ulid: str) -> dict:
    """The listing of one session folder (`{}` when Drive lists none)."""
    return remote.get(ulid) or {}


def sync_due(paths: Paths) -> bool:
    """Whether a throttled sync would talk to Drive now (#491 C-1).

    True when <state>/last-sync is missing, unreadable, not a number, or at least
    SYNC_THROTTLE_S old; False otherwise. Reads one file, never Drive.
    """
    try:
        last = float((paths.state / "last-sync").read_text())
    except (OSError, ValueError):
        return True
    if not math.isfinite(last):         # "nan" and "inf" parse, but are no time
        return True
    return now() - last >= sync_throttle_seconds()


def sync_throttle_seconds() -> int:
    """`AGORA_SYNC_THROTTLE_SECONDS` (#863), default SYNC_THROTTLE_S.

    Unset or empty means the default (silently). A positive integer is used; anything
    else (0, negative, not a number) falls back to the default and prints one line to
    stderr, like `stale_sync_minutes`.
    """
    value = os.environ.get("AGORA_SYNC_THROTTLE_SECONDS")
    if value is None or value == "":
        return SYNC_THROTTLE_S
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number <= 0:
        print(f"[agora] AGORA_SYNC_THROTTLE_SECONDS={value!r} 不是正整數，"
              f"改用預設 {SYNC_THROTTLE_S}", file=sys.stderr)
        return SYNC_THROTTLE_S
    return number


#: #611 PR-3: how old the local index may get before `search --no-sync` says so.
STALE_SYNC_MINUTES_DEFAULT = 15


def sync_age(paths: Paths) -> float | None:
    """Seconds since <state>/last-sync, or None when that is no usable time (#611 C-2).

    Missing, unreadable, not a number, and nan/inf (including a number that overflows
    to inf) all have no age. A negative value is a stamp in the future and is returned
    as is: only the caller can tell that the clock is off. Reads one file, never Drive,
    never writes (C-6).
    """
    try:
        last = float((paths.state / "last-sync").read_text())
    except (OSError, ValueError):
        return None
    if not math.isfinite(last):
        return None
    return now() - last


#: #1044 C-7: what the last background round that did not finish left behind (one line,
#: `<kind> <UTC>` in the state directory). Written only by `sync_child --background`, deleted by
#: `_sync_round` when a round completes, read by the stale warnings of `search` and `show`.
BG_SYNC_ERROR_FILE = "bg-sync-error"
_BG_SYNC_KIND = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,60}")
_BG_SYNC_WHEN = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


def note_bg_sync_error(paths: Paths, kind: str) -> None:
    """Record why the background round that just ended did not finish (#1044 C-7).

    One atomic line, `<kind> <UTC>`: the category only (`offline`, `busy`, the exception's class
    name), never an id, a path or rclone's own words - the file may sit in a state directory a
    person reads. Best effort: a file that cannot be written must not change any exit code.
    """
    if not _BG_SYNC_KIND.fullmatch(kind):
        return                       # a class name this file could not be read back from: do not write it
    try:
        paths.state.mkdir(parents=True, exist_ok=True)
        write_atomic(paths.state / BG_SYNC_ERROR_FILE, f"{kind} {backoff.utc_stamp(now())}\n")
    except OSError:
        pass


def clear_bg_sync_error(paths: Paths) -> None:
    """A round completed: there is nothing left to report (#1044 C-7). Best effort."""
    try:
        (paths.state / BG_SYNC_ERROR_FILE).unlink(missing_ok=True)
    except OSError:
        pass


def bg_sync_error_note(paths: Paths) -> str:
    """The suffix a stale-sync warning ends with, when the last background round failed (C-7).

    Empty when the file is absent, unreadable, or not exactly one `<kind> <UTC>` line - the value
    is validated here and re-rendered by us, so what a person sees is never the file's own bytes.
    """
    try:
        lines = (paths.state / BG_SYNC_ERROR_FILE).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return ""
    if len(lines) != 1:
        return ""
    kind, _, when = lines[0].partition(" ")
    if not (_BG_SYNC_KIND.fullmatch(kind) and _BG_SYNC_WHEN.fullmatch(when)):
        return ""
    try:
        datetime.strptime(when, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return ""
    return f"；上次背景同步沒完成（{kind}，{when}）"


def stale_sync_minutes() -> tuple[int, str | None]:
    """`AGORA_STALE_SYNC_MINUTES`, and the raw value when it was rejected (#611 C-5).

    A positive integer is the threshold; anything else falls back to the default 15
    instead of failing the recall, and the raw value comes back so the caller can print
    the one-line explanation. An empty string is unset, like `_env_positive_int`.
    """
    value = os.environ.get("AGORA_STALE_SYNC_MINUTES")
    if value is None or value == "":
        return STALE_SYNC_MINUTES_DEFAULT, None
    try:
        number = int(value)
    except ValueError:
        return STALE_SYNC_MINUTES_DEFAULT, value
    if number <= 0:
        return STALE_SYNC_MINUTES_DEFAULT, value
    return number, None


def _local_ahead(paths: Paths, index: "Index", ulid: str, guard: set[str], before: dict[str, str]) -> bool:
    """#610: True when this round must not drop, overwrite or unlink the local row of `ulid`.

    The local version is newer than this round's listing when it was in flight at the start
    (`guard`), when its row changed since the start (another write-back, another sync), or
    when it is in flight now. Only reads: no row, no mirror file. The md5 is read from the
    row, not the header, so a broken header cannot raise here (`Index.md5`).
    """
    if ulid in guard or index.md5(ulid) != before.get(ulid):
        return True
    return ulid in waiting_ulids(paths)


def sync(paths: Paths, drive: Drive | None = None, *, throttle: bool = False,
         kick: bool = True, strict: bool = False, strict_missing: bool = False,
         warn=warn, deadline: Deadline | None = None, keep_listing: bool = False,
         on_round: Callable[[], None] | None = None) -> Index:
    """Start the uploader if anything is waiting, then pull the session.md files whose md5 changed.

    `kick=False` is for a command that is about to take an entry out of the outbox
    itself: `delete` must not have the background send the version it is deleting
    (spec「改完馬上刪」, review W1). It starts the uploader once it is done instead.

    Only session.md is mirrored; raws are fetched on demand. A session whose
    raw is missing or has another md5 than its header says is unfinished
    and is left out of the index until the next sync. What that looked like is
    remembered in the state directory, so the same unfinished session.md is not
    downloaded again until its md5 or its raw entry changes (#119).

    A session Drive no longer has is *not* removed here (T1 R6): the mirror, the
    index row and its search entry stay, and it is marked instead, so that
    `pull --not-exist-delete` or `push --not-exist-upload` is a decision rather
    than a side effect of running any command. Markers move only when the listing
    came back whole (Q4).

    `deadline` (#744 C-5/C-6) bounds every Drive call of this round: when it runs out the
    round raises `DeadlineExceeded` instead of falling back to the local index, carrying on
    file by file, or moving any marker; `last-sync` does not advance. What was fully
    downloaded and indexed before that stays. Without one nothing changes.

    `strict=True` raises when the listing fails instead of falling back to the local
    index. `strict_missing=True` (search --strict, #441) also raises when Drive has no
    `sessions/` at all; a session whose own files cannot be read is never an error.

    Every round holds `inflight.hold(<state>)` for its whole length (#744 C-57, widened by #873:
    a round that is not throttled makes the state directory first). While another process on
    this machine is listing, a throttled round that is due answers from the local index like a
    round that is not due; a round that is not throttled (strict, `show --remote`, warm) goes on
    and never waits. Nothing is written; the lock goes with the process.
    """
    say = warn      # the interactive mode passes its own sink, not the screen's (review K3)
    index = Index(paths)   # a bumped index is already back from the mirror
    index_pending(paths, index, say)    # local only: before the throttle and offline returns (#222)
    if throttle and not sync_due(paths):
        return index
    if not throttle:
        paths.state.mkdir(parents=True, exist_ok=True)   # #873: a non-throttled round holds too, so the directory must exist
    with inflight.hold(paths.state) as got:
        if throttle and got == "busy":    # #873: only a throttled round gives way; strict / warm go on
            say(f"{BUSY_NOTE}，這次用本機索引")
            return index
        if got == "held" and on_round is not None:
            on_round()
        try:
            return _sync_round(paths, drive, index, kick=kick, strict=strict,
                               strict_missing=strict_missing, say=say, deadline=deadline,
                               keep_listing=keep_listing)
        except RateLimited as e:
            if strict or strict_missing or deadline is not None or (drive is not None and drive.deadline is not None):
                raise                    # C-34 v2: the one place a rate limit becomes "use the local index"
            say(f"遠端限流中，改查本機索引（{backoff.utc_stamp(e.hold.until)} 之後再試）")
            index = Index(paths)         # what the round indexed before it was stopped is in
            index.offline_error = e
            return index


def _spawn_background_sync(paths: Paths) -> bool:
    """#870: start `python -m agora.sync_child --background`, detached; False when it cannot be started.

    Same shape as `background.start`: env=None so the caller's AGORA_* settings reach the child, the
    fds closed so a lock this process holds (a continue's) is not handed to a process that outlives it.
    """
    try:
        (paths.state / "bg-sync-attempt").touch()
        subprocess.Popen([sys.executable, "-m", "agora.sync_child", "--background"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True, env=None)
    except OSError:
        return False
    return True


def _stale_attempt(paths: Paths) -> bool | None:
    try:
        attempt = (paths.state / "stale-attempt").read_bytes()
    except FileNotFoundError:
        return False
    except OSError:
        return None
    try:
        if not math.isfinite(float(attempt.decode("utf-8"))):
            return None
        return attempt == (paths.state / "last-sync").read_bytes()
    except (OSError, UnicodeError, ValueError):
        return None


def _note_stale_attempt(paths: Paths, say) -> None:
    try:
        write_atomic(paths.state / "stale-attempt", (paths.state / "last-sync").read_bytes().decode("utf-8"))
    except (OSError, UnicodeError):
        say("寫不進同步紀錄")


def sync_or_defer(paths: Paths, say=warn, *, include_bg_error_note: bool = True) -> Index:
    index = _sync_or_defer(paths, say)
    age = sync_age(paths)
    if age is not None and age > BACKGROUND_MAX_AGE_S and _stale_attempt(paths) is True:
        note = bg_sync_error_note(paths) if include_bg_error_note else ""
        say(f"上次完整同步在 {int(age // 60)} 分鐘前，之後的同步還沒完成，結果可能落後；"
            f"要在前景跑完整輪：AGORA_SYNC=inline agora search session{note}")
    return index


def background_sync_interval_seconds() -> int:
    """Minimum gap between detached background sync launches (#1044 M-2)."""
    return max(BG_SYNC_RETRY_S, sync_throttle_seconds())


def offer_background_sync(paths: Paths) -> bool:
    """Offer a due whole-round sync to the detached background child (#1044).

    Returns True when a child was spawned. Never waits for it; does nothing when inline,
    not due, another process holds `inflight`, or within `background_sync_interval_seconds()`.
    """
    if os.environ.get("AGORA_SYNC") == "inline" or not sync_due(paths):
        return False
    paths.state.mkdir(parents=True, exist_ok=True)
    with inflight.hold(paths.state) as got:
        if got == "busy":
            return False
    try:
        recent = time.time() - (paths.state / "bg-sync-attempt").stat().st_mtime < background_sync_interval_seconds()
    except OSError:
        recent = False
    if recent:
        return False
    return _spawn_background_sync(paths)


def _sync_or_defer(paths: Paths, say=warn) -> Index:
    """`search`'s throttled sync (#870): a due round whose index is still fresh enough runs in the background.

    The foreground does it as before when `AGORA_SYNC=inline`, when nothing is due, when there is no
    index to answer from (never synced, or empty), and on the first attempt when the index is too old.
    After an incomplete attempt, or while the index is fresh enough, a detached child does the round (holding
    `inflight`, with its own deadline) and one line says how old the index is. Not for `--strict`,
    `--no-sync` or the write commands: they do not come here.
    """
    if os.environ.get("AGORA_SYNC") == "inline" or not sync_due(paths):
        return sync(paths, throttle=True)
    age = sync_age(paths)
    index = Index(paths)
    if age is None or index.db.execute("SELECT 1 FROM sessions").fetchone() is None:
        return sync(paths, throttle=True)
    if age > BACKGROUND_MAX_AGE_S:
        attempted = _stale_attempt(paths)
        if attempted is not True:
            if attempted is None:
                say("同步紀錄讀不到或壞了，看不出上一輪有沒有完成")
            return sync(paths, throttle=True, on_round=lambda: _note_stale_attempt(paths, say))
    index_pending(paths, index, say)    # local only, as `sync` does first (#222): not lost by answering early
    with inflight.hold(paths.state) as got:
        if got == "busy":
            say(f"{BUSY_NOTE}，這次用本機索引")     # #873's line, no child
            return index
    try:
        recent = time.time() - (paths.state / "bg-sync-attempt").stat().st_mtime < background_sync_interval_seconds()
    except OSError:
        recent = False
    if recent:
        return index
    if not _spawn_background_sync(paths):
        return sync(paths, throttle=True)
    if age > BACKGROUND_MAX_AGE_S:
        say(f"已嘗試在背景啟動同步，這次先用本機索引（上次同步在 {int(age // 60)} 分鐘前）")
    else:
        say(f"到期的同步改在背景進行，這次先用本機索引（上次同步在 {int(age // 60)} 分鐘前）")
    return index


def _sync_round(paths: Paths, drive: Drive | None, index: Index, *, kick: bool, strict: bool,
                strict_missing: bool, say, deadline: Deadline | None,
                keep_listing: bool = False) -> Index:
    stamp = paths.state / "last-sync"
    drive = drive or Drive(paths)
    if deadline is not None and drive.deadline is None:
        drive.deadline = deadline
    if kick:
        kick_uploader(paths)
    # #610: what this round is allowed to take from Drive. The index is read before the
    # outbox, and both before the listing: a write-back stages first and indexes after, so
    # a write-back missed by `guard` is already in `before` (design 2.2). Do not swap them.
    before = index.known()
    guard = waiting_ulids(paths)
    try:
        # #835 M-2: a caller that reads leases from this round wants the listing with the Drive IDs
        # (the same one `search --strict --json` made a second time); everyone else's call is unchanged
        remote = drive.list_sessions_with_ids() if keep_listing else drive.list_sessions()
    except RemoteStop:
        raise                          # #744 C-5 (1): not "offline", no fallback to the local index
    except StoreError as e:
        say(f"{OFFLINE_NOTE}，改查本機索引：{e}")
        if strict:
            raise
        index.offline_error = e        # C-7: the caller can tell "done" from "fell back"
        return index
    if keep_listing and remote is not None:
        index.listing = remote
    if kick and (waiting := waiting_ulids(paths)):
        # L5 / review P5: "someone is uploading" while the lock is held; if nothing holds
        # it and the entries are still here, then nothing is trying and it is a failure.
        # Not said when the caller is about to start the uploader itself (`delete`): the
        # entry may be on its way out, so nothing has failed yet (review X1).
        say(f"背景上傳中，{len(waiting)} 筆" if uploader_alive(paths)
            else f"outbox 還有 {len(waiting)} 筆沒上傳成功")
    missing = remote is None
    if missing and strict and strict_missing:
        raise StoreError("Drive 上找不到 sessions/，可能是 folder ID 或 token 有問題")
    remote = remote or {}
    # Sessions waiting to be moved to the Drive trash are on their way out: do not pull
    # them back into the list, and do not call them "deleted on another machine" - they
    # were deleted here (change local-first-writes 2.4).
    trashing = queued_for_trash(paths)
    unfinished = _unfinished(paths)
    still_unfinished: dict[str, dict] = {}
    changed = []
    for u, f in remote.items():
        if u in guard:
            # #610: in flight when this round started - not compared, not downloaded, not dropped.
            if u in unfinished:
                still_unfinished[u] = unfinished[u]
            continue
        if not f.get("session.md") or u in trashing:
            continue
        seen = unfinished.get(u)
        if before.get(u) == f["session.md"] and (paths.mirror / u / "session.md").exists():
            if seen and seen["legacy"] and seen["session_md5"] == f["session.md"]:
                still_unfinished[u] = seen       # still a raw we do not read: remember it
            continue
        if (seen and not seen["legacy"] and seen["session_md5"] == f["session.md"]
                and raw_fingerprint(seen["raw_manifest"], _folder_files(remote, u))
                == seen["raw_fingerprint"]):
            # Same half-written session.md and the same raw on Drive: downloading it
            # again would read the same header and reach the same "not written yet"
            # answer, once per command (#119). Keep it out of the index and out of an
            # offline rebuild (G3) without downloading it again; the message was said
            # when this state was first seen. Any change to either value - the raw
            # appearing, or a new session.md - falls through and is read again.
            if _local_ahead(paths, index, u, guard, before):
                still_unfinished[u] = seen      # #610: a local write-back is newer: keep the row
                continue
            index.drop(u)
            (paths.mirror / u / "session.md").unlink(missing_ok=True)
            still_unfinished[u] = seen
            continue
        changed.append(u)
    out_of_budget: RemoteStop | None = None
    if len(changed) > 1:
        # One rclone run for all of them: each call costs seconds (docs/perf.md). The
        # threshold is on `need`, not `changed`: what the mirror already holds is not
        # downloaded again (#364, C-14).
        need = _need(paths, changed, remote)
        md5s = {u: remote[u]["session.md"] for u in need}
        try:
            if _batches_apply(len(need)):
                # #1044 C-6: a batch publishes when it returns, so its size follows the budget
                # (`_bulk_batch_size`) and the newest come first: a 60 s round should land the
                # sessions made last. A batch the deadline cuts stops the loop; what earlier
                # batches published is in the mirror and the loop below indexes it, and the stop
                # goes up unchanged (C-5 (2)).
                left = sorted(need, reverse=True)         # ULID 反向：新的在前
                while left:
                    batch = _bulk_batch_size(drive.deadline, len(left))
                    drive.download_many(left[:batch], paths.mirror,
                                        {u: md5s[u] for u in left[:batch]})
                    left = left[batch:]
            else:
                drive.download_many(need, paths.mirror, md5s)
        except RemoteStop as e:
            # #744 C-5 (2): no per-file fallback after the budget is gone. What a bulk run's staging
            # copy already had right is in the mirror by now (C-6 (c)): the loop below indexes
            # exactly those - it fetches nothing - and the round raises once it has.
            out_of_budget = e
        except StoreError as e:
            say(f"批次下載失敗，改成逐一下載：{e}")
    unfetched = 0
    for ulid in changed:
        md5 = remote[ulid]["session.md"]
        local = paths.mirror / ulid / "session.md"
        try:
            if not (local.exists() and md5_file(local) == md5):
                if out_of_budget is not None:
                    unfetched += 1
                    continue            # not fetched, so nothing of it changes (C-6)
                drive.download(ulid, "session.md", local)
            hdr, body = h.split_document(local.read_text(encoding="utf-8"))
            for warning in h.validate(hdr, strict_refs=False):
                say(f"{ulid}：{warning}")
        except RemoteStop:
            raise                      # #744 C-5 (3): not "unreadable, skip it"
        except (StoreError, h.HeaderError, UnicodeDecodeError) as e:
            say(f"{ulid} 讀不到，先跳過：{e}")
            _mark_skipped(paths, index, ulid)
            continue
        if _local_ahead(paths, index, ulid, guard, before):
            # #610: the local version is newer than this listing: keep the row and the records.
            # The file just downloaded is not the indexed version either way: take it away, unless
            # the outbox is still holding the local one - `_index_outbox` writes that one back (2.3).
            if ulid not in waiting_ulids(paths) and md5_file(local) != index.md5(ulid):
                local.unlink(missing_ok=True)
            if ulid in unfinished:
                still_unfinished[ulid] = unfinished[ulid]
            continue
        raw = h.agora_of(hdr).get("raw")
        state = raw_state(raw, remote[ulid])
        if state is False:
            say(f"{ulid} 還沒寫完（raw 不在或 md5 不符），下次再試")
            index.drop(ulid)
            local.unlink(missing_ok=True)   # keep unfinished sessions out of an offline rebuild (G3)
            manifest = [list(row) for row in raw_manifest(raw)]
            still_unfinished[ulid] = {
                "session_md5": md5, "raw_manifest": manifest, "legacy": False,
                "raw_fingerprint": raw_fingerprint(manifest, remote[ulid])}
            continue
        if state is None:
            # A raw this version does not read: the reading version is as good as any
            # other, the session stays in the mirror and the index (C.3, E.1) - only
            # its raw is unusable, which `show --raw` / `continue` / `edit` say.
            say(f"{ulid} 的 raw 是舊格式或未知格式，這個版本不讀它（閱讀版照常可用）")
            still_unfinished[ulid] = {"session_md5": md5, "raw_manifest": [],
                                      "legacy": True, "raw_fingerprint": ""}
        index.put(ulid, md5, hdr, body)
    if out_of_budget is not None:
        if isinstance(out_of_budget, DeadlineExceeded) and out_of_budget.op != "lock" and unfetched:
            out_of_budget.unfetched = unfetched
        raise out_of_budget            # markers, the unfinished record and `last-sync` stay as they were
    if missing:
        say("Drive 上找不到 sessions/，可能是 folder ID 或 token 有問題，標記不動")
    else:
        # The listing is complete, so this is the one moment markers may move.
        # Not up yet and in flight are not "deleted on another machine".
        staged = waiting_ulids(paths)
        local = set(before) | set(index.known())     # #610: "known" is what this round started with
        _trim_staging(paths, remote)      # same rule for the staging copy (#364, C-4′)
        # The listing is what Drive said on one call, and a bad day can drop a live folder from it
        # (#152). A marker steers the person to `--not-exist-upload` / `--not-exist-delete`, so a
        # session that is newly missing is asked about once, directly (#159): only "not there" marks
        # it, a folder that answers or a look that fails leaves it unmarked (unknown is not deleted).
        # One that was already marked and is still absent is not asked again on every sync.
        marked = set(index.missing_in_cloud())
        drive = drive or Drive(paths)
        candidates = sorted(u for u in local - set(remote)
                            if u not in staged and u not in guard and u not in trashing
                            and not continuing(paths, u))
        index.unmark_missing(marked - set(candidates))     # a short transaction, before any look (#600)
        _confirm_missing(paths, drive, index, [u for u in candidates if u not in marked], say)
    _index_outbox(paths, index)
    paths.state.mkdir(parents=True, exist_ok=True)
    if not missing and still_unfinished != unfinished:
        # A complete listing is the only one that may change what we remember (#119);
        # a failed or missing one leaves the file alone, like the cloud_missing marks.
        _write_unfinished(paths, still_unfinished)
    write_atomic(stamp, str(now()))   # a throttled sync reads it while another one writes
    clear_bg_sync_error(paths)        # #1044 C-7: a round completed, nothing left to report
    return index


def cloud_lost(agora_id: str, header: dict | None = None) -> str:
    """The one place the two ways out of a deleted session are worded (review L2).

    With the marker itself, which is how the interactive mode asks: it shows this
    same message rather than a second wording that can drift from it (T2 3.3).
    A session whose raw this version does not read cannot be pushed back (it would
    write the old layout to Drive again): for those the way to keep it is a re-import.
    """
    if header is not None and raw_kind(h.agora_of(header).get("raw")) == "legacy":
        return (f"{agora_id} 雲端沒有（別台機器刪掉了），不再寫回去；它的 raw 是舊格式或未知格式，"
                f"不能傳回去。要保留內容請用 agora import … --as-new 從原始紀錄重匯，"
                f"要刪掉本機這份用 agora pull session {agora_id} --not-exist-delete")
    return (f"{agora_id} 雲端沒有（別台機器刪掉了），不再寫回去；"
            f"要傳回去用 agora push session {agora_id} --not-exist-upload，"
            f"要刪掉本機這份用 agora pull session {agora_id} --not-exist-delete")


def cloud_gone(index: "Index", agora_id: str) -> str | None:
    """Why this session cannot be written to, or None (T1 3.3 / T2 3.3)."""
    ulid = agora_id.split(":", 1)[-1]
    return None if index.cloud_has(ulid) else cloud_lost(agora_id, index.header(ulid))


def read_own_publish(paths: Paths, ulid: str) -> str | None:
    """Read a valid confirmed local publication, or fail closed."""
    try:
        value = (paths.state / "own-publish" / ulid).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    return value if re.fullmatch(r"[0-9a-f]{32}", value) else None


def write_own_publish(paths: Paths, ulid: str, md5: str) -> None:
    """Record the confirmed session version before its outbox entry moves."""
    directory = paths.state / "own-publish"
    directory.mkdir(parents=True, exist_ok=True)
    write_atomic(directory / ulid, md5)


def forget_local(paths: Paths, ulid: str) -> None:
    """Drop the local copy of a session: its index row, its search entry, its marker."""
    Index(paths).drop(ulid)
    shutil.rmtree(paths.mirror / ulid, ignore_errors=True)
    _forget_folder_record(paths, ulid)
    forget_cursor(paths, ulid)
    try:
        (paths.state / "own-publish" / ulid).unlink(missing_ok=True)
    except OSError:
        pass
    try:
        _published_path(paths, ulid).unlink(missing_ok=True)       # the previous-manifest record
    except OSError:
        pass


#: What `delete` writes into a trash-queue file when the session had never been confirmed by Drive
#: (an outbox entry without `.update`, read before the delete removed it): the background then knows a
#: purge that finds nothing is the whole story, and not a Drive that cannot be trusted (#159).
QUEUE_NEVER_CONFIRMED = "never-confirmed"


def queue_never_confirmed(paths: Paths, ulid: str) -> bool:
    try:
        return (paths.trash_queue / ulid).read_text(encoding="utf-8").strip() == QUEUE_NEVER_CONFIRMED
    except (OSError, UnicodeDecodeError):
        return False


def delete_session(paths: Paths, drive: Drive, ulid: str, *, never_confirmed: bool = False) -> None:
    """Move sessions/<ULID>/ to the Drive trash (restorable for 30 days) and forget it here.

    A folder Drive does not have counts as deleted (review S1-4). rclone refuses
    to purge it, and the caller turns that into a failure - so being interrupted
    between the purge and forgetting it locally left a session that could never
    be cleaned up: the rerun purged a folder that was already gone, failed, and
    said so. The same road is 3.4's "delete only the local copy" for a session
    another machine removed, so it is settled here, once.

    "Not found" alone is not enough to believe (S1-4b): the Drive API says the
    same thing when the folder id is wrong or the token cannot see anything, and
    a listing can lose a live folder on a bad day (#152). What this does next is
    irreversible - the mirror and, above all, the outbox (a version that never
    reached Drive) are thrown away - so it takes two answers that agree: a listing
    that did not show this ULID (it came back without it, or `sessions/` is not
    there at all, which is also what a session that never got uploaded to a fresh
    Drive looks like - but that case needs `never_confirmed`, see below) and one
    directed look at the folder that says rclone could not find it (#159). A listing that fails or still has the ULID, and a look that finds
    the folder, finds it empty, finds only orphans or fails, all leave the local copy
    and the outbox alone (the trash queue tries again). If the listing fails, the
    error reports both the purge and listing failures.

    With no `sessions/` in the listing the look alone is not enough (a wrong root id answers "not
    there" for every folder): `never_confirmed` - a session Drive never confirmed, taken from the
    queue file - is the only thing that lets that case through.
    """
    # rclone purge on Drive honours drive.use_trash, which defaults to true.
    try:
        drive._run("purge", f"gdrive:sessions/{ulid}")
    except RemoteStop:
        raise
    except StoreError as purge_error:
        try:
            remote = drive.list_sessions()
        except RemoteStop:
            raise
        except StoreError as list_error:
            raise StoreError(f"{ulid}：purge 失敗（{purge_error}）；列表也失敗（{list_error}），"
                             f"不能確定它是否還在，留在佇列之後再試",
                             returncode=list_error.returncode) from list_error
        if remote is not None and ulid in remote:
            raise          # it is still there, so the purge failed for another reason
        if remote is None and not never_confirmed:
            # No `sessions/` at all is what a wrong root folder id or a token that sees nothing
            # looks like (N12), and a directed look at a folder under that root says "not there"
            # too. A session Drive once had must not be taken for deleted on that: it stays in
            # the queue. Only one Drive never confirmed (nothing could be there) is settled by the
            # look alone - the same strictness as `pull --not-exist-delete`.
            raise StoreError(f"{ulid}：purge 失敗，而且 Drive 上找不到 sessions/，可能是 root／folder 設定錯；"
                             f"移到垃圾桶這一步先不做，留在佇列裡之後再試（本機若還有這個 Session 或 outbox 的版本，"
                             f"也不動）") from purge_error
        look = _directed_look(drive, ulid)
        if folder_state(look) != "gone":
            why = (f"直接查也失敗（{look.error}）" if look.there is None else "直接查還找得到它")
            raise StoreError(f"{ulid}：purge 失敗，列表裡沒有它，但{why}——列表可能漏了它，"
                             f"不能確定它已經沒有了；本機與 outbox 都先不動，之後再試") from purge_error
        warn(f"{ulid} 在 Drive 上已經沒有了，當成刪掉")
    forget_local(paths, ulid)
    shutil.rmtree(paths.outbox / ulid, ignore_errors=True)


def _read_header(path: Path) -> dict:
    hdr, _ = h.split_document(path.read_text(encoding="utf-8"))
    return hdr


def ensure_raw_file(paths: Paths, drive: Drive, ulid: str, header: dict, *,
                    retry: bool = True,
                    deadline_factory: Callable[[], Deadline] | None = None) -> Path:
    """The session's whole raw as a file in the mirror, fetched and verified on demand (E.2).

    1. A raw this version does not read (`legacy`: no or unknown layout, a corrupt
       manifest): StoreError - before looking at the mirror, so a legacy raw that happens
       to be there is not handed out either.
    2. The mirror already has `raw-<md5[:12]>.json` with the right md5: done, no network.
    3. `chunks/1`: the missing segments in **one** `copy --files-from` into
       `<cache>/segments/<ULID>/`, each checked against its manifest md5, joined in
       manifest order into a temp file next to the target, whole md5 and size checked,
       then `os.replace`d in - and the temp segments and any other `raw-*.json` go.
       A segment that is gone (another machine cleaned up after a new version) makes us
       fetch session.md once more and follow its manifest, keeping the segments that
       are still in it (same name, same md5); still short -> StoreError, nothing left.
    The segments live only for this call, success or not.
    """
    raw = h.agora_of(header).get("raw")
    if raw is None:
        raise StoreError(f"{ulid} 沒有 raw：merge 出來的 Session 沒有自己的 raw，請看 agora.parents 裡各個來源的 raw")
    kind = raw_kind(raw)
    if kind == "legacy":                 # before the mirror: a raw we do not read stays unread
        raise StoreError(f"{ulid}：{LEGACY_RAW_MESSAGE}")
    local = paths.mirror / ulid / raw_name(raw)
    if local.is_file() and md5_file(local) == raw.get("md5"):
        return local
    if drive.deadline is None and deadline_factory is not None:
        drive.deadline = deadline_factory()
    return _ensure_segmented(paths, drive, ulid, raw, retry=retry)


def _ensure_segmented(paths: Paths, drive: Drive, ulid: str, raw: dict, *,
                      retry: bool) -> Path:
    segdir = paths.cache / "segments" / ulid
    shutil.rmtree(segdir, ignore_errors=True)          # nothing from an earlier call is trusted
    segdir.mkdir(parents=True)
    try:
        have: dict[str, str] = {}                      # segment name -> md5, verified this call
        for attempt in range(2 if retry else 1):
            if not _manifest_ok(raw):
                raise StoreError(f"{ulid} 的 raw 清單不合法（檔名、大小或 md5 有問題），不讀")
            wanted = [(s["file"], s["md5"]) for s in raw_segments(raw)]
            missing = [name for name, md5 in wanted if have.get(name) != md5]
            for name in {n for n in have if n not in {w[0] for w in wanted}}:
                (segdir / name).unlink(missing_ok=True)   # not in this manifest any more
            failure: StoreError | None = None
            try:
                if missing:
                    drive.download_segments(ulid, missing, segdir)
            except RemoteStop:
                raise                   # #744 C-5: out of budget is not "the download failed, retry on a newer manifest"
            except StoreError as e:
                failure = e
            # What arrived is checked either way: after a failed call the segments that
            # did come are still good, and a retry on a newer manifest must not fetch them again.
            for name, md5 in wanted:
                if have.get(name) == md5:
                    continue
                path = segdir / name
                if not path.is_file():
                    continue
                if md5_file(path) != md5:
                    path.unlink(missing_ok=True)
                    raise StoreError(f"{ulid} 的段 {name} 下載後 md5 不符，不拼半份")
                have[name] = md5
            if failure is not None:
                if not _segments_gone(drive, ulid, missing) or attempt + 1 >= (2 if retry else 1):
                    raise StoreError(f"{ulid} 的 raw 段下載失敗：{failure}") from None
                raw = _fresh_raw(paths, drive, ulid)    # 404: follow the newer manifest
                keep = {seg.get("file") for seg in raw_segments(raw)}
                have = {n: m for n, m in have.items() if n in keep}
                continue
            if any(have.get(name) != md5 for name, md5 in wanted):
                raise StoreError(f"{ulid} 的 raw 段沒有下載齊")
            return _join_segments(paths, ulid, raw, segdir)
        raise StoreError(f"{ulid} 的 raw 段不齊")          # not reached
    finally:
        shutil.rmtree(segdir, ignore_errors=True)


def _segments_gone(drive: Drive, ulid: str, names: list[str]) -> bool:
    """Is a failed segment download because Drive no longer has them (404), not the network?

    A listing that works and lacks a wanted name says so; one that fails says nothing,
    and the download's own error stands.
    """
    try:
        files = drive.list_one(ulid)
    except RemoteStop:
        raise
    except StoreError:
        return False
    return any(name not in files for name in names)


def _fresh_raw(paths: Paths, drive: Drive, ulid: str) -> dict:
    """session.md again (once), and the `raw` it names now."""
    local = paths.mirror / ulid / "session.md"
    drive.download(ulid, "session.md", local)
    raw = h.agora_of(_read_header(local)).get("raw") or {}
    if raw_kind(raw) != "chunks":          # a newer header that is not `chunks/1` is not followed
        raise StoreError(LEGACY_RAW_MESSAGE)
    return raw


def _join_segments(paths: Paths, ulid: str, raw: dict, segdir: Path) -> Path:
    mirror = paths.mirror / ulid
    mirror.mkdir(parents=True, exist_ok=True)
    final = mirror / raw_name(raw)
    tmp = mirror / f".{final.name}.joining-{os.getpid()}"
    digest = hashlib.md5()
    size = 0
    try:
        with open(tmp, "wb") as out:
            for seg in raw_segments(raw):
                with open(segdir / seg["file"], "rb") as part:
                    for block in iter(lambda: part.read(1 << 20), b""):
                        out.write(block)
                        digest.update(block)
                        size += len(block)
            out.flush()
            os.fsync(out.fileno())
        if digest.hexdigest() != raw.get("md5") or size != raw.get("size"):
            raise StoreError(f"{ulid} 的 raw 接起來 md5／大小和 header 不符，不安裝")
        os.replace(tmp, final)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    for other in _stale_raw_files(mirror, final.name):
        other.unlink(missing_ok=True)
    return final


def fetch_raw(paths: Paths, drive: Drive, ulid: str, header: dict, *,
              retry: bool = True,
              deadline_factory: Callable[[], Deadline] | None = None) -> bytes:
    """Download a session's raw on demand and verify it against the header (bytes)."""
    return ensure_raw_file(
        paths, drive, ulid, header, retry=retry, deadline_factory=deadline_factory
    ).read_bytes()


#: Under `paths.state`: where `read_raw_readonly` puts the segments it is checking (#826).
READ_SEGMENTS_DIR = "read-segments"
_READ_SEGMENTS_STALE = 24 * 3600


def _sweep_read_segments(scratch: Path) -> None:
    """Remove what a killed `read_raw_readonly` left: its own old `tmp*` directories, nothing else.

    "Old" keeps this from taking the segments of another run that is reading right now."""
    cutoff = time.time() - _READ_SEGMENTS_STALE
    for old in scratch.glob("tmp*"):
        try:
            if old.is_dir() and not old.is_symlink() and old.stat().st_mtime < cutoff:
                shutil.rmtree(old, ignore_errors=True)
        except OSError:
            pass


def read_raw_readonly(paths: Paths, drive: Drive, ulid: str, header: dict) -> bytes:
    """The raw `header` names, verified, **without writing anything under the mirror** (#826).

    `fetch_raw` caches the joined raw in `mirror/<ULID>/` and, when a segment is gone from
    Drive, follows a newer manifest by overwriting `mirror/<ULID>/session.md` (`_fresh_raw`).
    A refused `import --session` must leave the mirror alone: its next try takes the mirror's
    session.md as the base it was written over. So: the mirror's own raw if it is there and
    whole; otherwise the segments go to a temporary directory, are checked against the manifest
    and joined to a temporary file, then read back once. A segment that is gone is a failure
    (StoreError, no newer manifest is followed); the caller refuses and the next try starts
    again from the top.
    `StoreError.rclone_returncode` carries the rclone status of a failed download (not
    `returncode`, which `classify` reads); `StoreError.segments_gone` says the download
    failed because Drive no longer has the segments - not an offline remote.
    """
    raw = h.agora_of(header).get("raw")
    if raw is None:
        raise StoreError(f"{ulid} 沒有 raw")
    if raw_kind(raw) == "legacy":
        raise StoreError(f"{ulid}：{LEGACY_RAW_MESSAGE}")
    local = paths.mirror / ulid / raw_name(raw)
    if local.is_file() and md5_file(local) == raw.get("md5"):
        return local.read_bytes()
    wanted = [(s["file"], s["md5"]) for s in raw_segments(raw)]
    # `raw_kind` above has run `_manifest_ok`. A name is checked again where it becomes a path:
    # nothing below may open a file that is not a segment of `segdir`, whatever that let through.
    if not all(_safe_basename(name) and _is_segment_name(name, md5) for name, md5 in wanted):
        raise StoreError(f"{ulid} 的 raw 清單有不合法的段名，不讀")
    # Not under the system TMPDIR: a segment is private conversation text, and a killed run
    # leaves its directory behind - here a later call sweeps what is old (`state/read-segments`).
    scratch = paths.state / READ_SEGMENTS_DIR
    scratch.mkdir(parents=True, exist_ok=True)
    _sweep_read_segments(scratch)
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        segdir = Path(tmp)
        try:
            drive.download_segments(ulid, [name for name, _ in wanted], segdir)
        except RemoteStop:
            raise
        except StoreError as e:
            if _segments_gone(drive, ulid, [name for name, _ in wanted]):
                failed = StoreError(f"{ulid} 的 raw 段已不在 Drive 上（被清掉了），不讀")
                failed.segments_gone = True     # Drive answered: this is not an offline remote
            else:
                failed = StoreError(f"{ulid} 的 raw 段下載失敗：{e}",
                                    rclone_returncode=e.returncode)
            raise failed from None
        joined = segdir / "joined"
        total_md5 = hashlib.md5()
        total_size = 0
        with joined.open("wb") as out:
            for name, md5 in wanted:
                seg_path = segdir / name
                seg_md5 = hashlib.md5()
                with seg_path.open("rb") as src:
                    while chunk := src.read(1 << 20):
                        seg_md5.update(chunk)
                        out.write(chunk)
                        total_md5.update(chunk)
                        total_size += len(chunk)
                if seg_md5.hexdigest() != md5:
                    raise StoreError(f"{ulid} 的段 {name} 下載後 md5 不符，不拼半份")
        if total_md5.hexdigest() != raw.get("md5") or total_size != raw.get("size"):
            raise StoreError(f"{ulid} 的 raw 接起來 md5／大小和 header 不符，不讀")
        return joined.read_bytes()


def continue_state_path(paths: Paths, record: dict, pending: Path | None) -> Path:
    """Stable, per-record state; old records use a hard link to pin their inode."""
    folder = paths.state / "continue-state"
    folder.mkdir(parents=True, exist_ok=True)
    identity = record.get("continue_id")
    if isinstance(identity, str) and identity:
        key = hashlib.sha256(identity.encode()).hexdigest()
    elif pending is not None:
        stat = pending.stat()
        identity = f"legacy:{stat.st_dev}:{stat.st_ino}"
        key = hashlib.sha256(identity.encode()).hexdigest()
        anchor = folder / (key + ".pending")
        try:
            os.link(pending, anchor)
        except FileExistsError:
            other = anchor.stat()
            if (other.st_dev, other.st_ino) != (stat.st_dev, stat.st_ino):
                raise StoreError("continue state identity collision")
        except OSError:
            pass
    else:
        raise StoreError("continue state needs its pending record")
    return folder / (key + ".json")


def read_continue_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"written": []}
    if not isinstance(data, dict) or not isinstance(data.get("written"), list):
        raise StoreError("continue state is invalid")
    if not all(isinstance(item, str) for item in data["written"]):
        raise StoreError("continue state is invalid")
    if "target" in data:
        target = data["target"]
        if not isinstance(target, str) or not target.startswith("agora:") or not _ULID_NAME.fullmatch(target[6:]):
            raise StoreError("continue state is invalid")
    return data


def write_continue_state(path: Path, data: dict) -> None:
    write_atomic(path, json.dumps(data, ensure_ascii=False))


def delete_continue_state(path: Path) -> None:
    path.unlink(missing_ok=True)
    path.with_suffix(".pending").unlink(missing_ok=True)


def raw_written_path(paths: Paths, ulid: str) -> Path:
    return paths.state / "raw-written" / f"{ulid}.json"


def _raw_written_key(agent: str, agent_session_id: str) -> str:
    return f"{agent}:{agent_session_id}"


def read_raw_written(paths: Paths, ulid: str, agent: str, agent_session_id: str) -> set[str]:
    """Raw md5 digests written or loaded for (ulid, agent, agent_session_id).

    Auxiliary state (#1014): unreadable or corrupt means empty (never raises).
    """
    if not ulid or not agent or not agent_session_id or not _ULID_NAME.fullmatch(ulid):
        return set()
    try:
        data = json.loads(raw_written_path(paths, ulid).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return set()
    if not isinstance(data, dict):
        return set()
    items = data.get(_raw_written_key(agent, agent_session_id))
    if not isinstance(items, list):
        return set()
    return {x for x in items if isinstance(x, str)}


def record_raw_written(paths: Paths, ulid: str, agent: str, agent_session_id: str, md5: str | None) -> None:
    """Record a raw md5 digest as written or loaded by this machine (#1014).

    Auxiliary state: write failure only warns and never blocks the caller.
    Caller should hold the session's write lock when updating an existing session.
    """
    if not md5 or not ulid or not agent or not agent_session_id or not _ULID_NAME.fullmatch(ulid):
        return
    path = raw_written_path(paths, ulid)
    key = _raw_written_key(agent, agent_session_id)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        data = raw if isinstance(raw, dict) else {}
    except (OSError, UnicodeError, ValueError):
        data = {}
    items = data.get(key)
    if not isinstance(items, list):
        items = []
    else:
        items = [x for x in items if isinstance(x, str)]
    if md5 not in items:
        items.append(md5)
    data[key] = items
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, json.dumps(data, ensure_ascii=False))
    except OSError as e:
        print(f"[agora] 警告：無法寫入本機 raw 紀錄（{path.name}）：{e}", file=sys.stderr)
