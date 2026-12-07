"""Local cursor state (D4/v5): per target key, the backend's position/at/seen.

Nothing else lives here — no message cache, no acks. Deleting the file means
reading from the start. ETag and scan_since are not part of the cursor: they
live in the backend instance for one process (D2).

The cursor file is named after the agent name (v5); v0's `{repo}__{role}`
files are naturally abandoned — a new identity starts from the beginning.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
import fcntl
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any, Callable, Iterator

from angareion.backend import Cursor, ETagRecord
from angareion.config import identity_slug

# A `pages` key in the cursor file: a decimal issue number, no leading zero (design 542 §2.1).
_PAGE_KEY = re.compile(r"[1-9][0-9]*")


def cursor_file_path(state_dir: Path | str, identity: str) -> Path:
    """Path of the cursor file for an agent name: cursor-<identity>.json."""
    return Path(state_dir) / f"cursor-{identity_slug(identity)}.json"


WAIT_STATE_VERSION = 2  # 2: "to me" also counts a mention (#209); a v1 ETag must not answer for it


def wait_state_file_path(state_dir: Path | str, identity: str) -> Path:
    """Path of the wait/ETag state file for an agent name: wait-<identity>.json."""
    return Path(state_dir) / f"wait-{identity_slug(identity)}.json"


def read_validator_file_path(state_dir: Path | str, identity: str) -> Path:
    """Path of the read-side validator file for an agent name: read-<identity>.json (#701).

    A file of its own, apart from the wait file: a read's validator never answers for `wait`.
    """
    return Path(state_dir) / f"read-{identity_slug(identity)}.json"


def _lock_path_for(path: Path) -> Path:
    """The fixed lock file next to a state file. It is never replaced, so every process locks the same inode.

    Hidden (leading dot), for cursor, wait and read state alike (#701 J-701-19): a directory listing of the
    state files never shows it next to the file it guards.
    """
    return path.with_name("." + path.name + ".lock")


@contextmanager
def _flock(path: Path, *, blocking: bool) -> Iterator[bool]:
    """Hold an exclusive flock on `path`; yields whether it is held (#701 C-R13).

    A non-blocking attempt that finds the lock taken, or a lock file that cannot
    be opened, yields False: the caller then writes nothing (a missed write is
    only a duplicate read later, never a lost message).
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        yield False
        return
    held = False
    try:
        flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
        try:
            fcntl.flock(fd, flags)
            held = True
        except OSError:
            held = False
        yield held
    finally:
        if held:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _warn_to_stderr(message: str) -> None:
    sys.stderr.write(f"Warning: {message}\n")


def _record_to_dict(record: ETagRecord) -> dict[str, Any]:
    return {
        "url": record.url,
        "cursor": {
            "position": record.cursor.position,
            "at": record.cursor.at,
            "seen": list(record.cursor.seen),
        },
        "etag": record.etag,
    }


def _record_from_dict(value: Any) -> ETagRecord | None:
    """A usable record, or None when the entry is malformed (it is just a cache)."""
    if not isinstance(value, dict):
        return None
    url = value.get("url")
    etag = value.get("etag")
    cursor = value.get("cursor")
    if not isinstance(url, str) or not url or not isinstance(etag, str) or not etag:
        return None
    if not isinstance(cursor, dict):
        return None
    position = cursor.get("position")
    at = cursor.get("at")
    seen = cursor.get("seen", [])
    if position is not None and not isinstance(position, str):
        return None
    if at is not None and not isinstance(at, str):
        return None
    if not isinstance(seen, list) or any(not isinstance(item, str) for item in seen):
        return None
    return ETagRecord(url=url, cursor=Cursor(position=position, at=at, seen=list(seen)), etag=etag)


class FileETagCache:
    """The wait/ETag state persisted across `wait` runs (D2/#96).

    The file is `wait-<agent name>.json` next to the cursor file. It only holds
    responses that were fully scanned and found clean (see `github.check`);
    `read` never touches it and deleting it only means full queries. A missing,
    corrupt, future-version or partly malformed file is treated as empty and is
    rewritten on the next put/drop. A failed write is reported once (or to the
    injected `warn`) and otherwise ignored: the cache must never fail a wait.
    """

    # Whether put/drop wait for the file lock. The read-side validators turn this off (#701 C-R13).
    blocking_writes: bool = True

    def __init__(
        self,
        state_dir: Path | str | None = None,
        identity: str | None = None,
        path: Path | str | None = None,
        warn: Callable[[str], None] | None = None,
    ):
        if path is None:
            if state_dir is None or identity is None:
                raise ValueError("FileETagCache needs either path, or state_dir and identity")
            path = wait_state_file_path(Path(state_dir), identity)
        self.path = Path(path)
        self._warn = warn or _warn_to_stderr
        self._warned_write_failure = False

    def _load(self) -> tuple[dict[str, ETagRecord], bool]:
        """The usable records, and whether the file needs rewriting (bad content)."""
        if not self.path.is_file():
            return {}, False
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {}, True
        if not isinstance(data, dict) or data.get("version") != WAIT_STATE_VERSION:
            return {}, True
        targets = data.get("targets")
        if not isinstance(targets, dict):
            return {}, True
        records: dict[str, ETagRecord] = {}
        needs_rewrite = False
        for key, value in targets.items():
            record = _record_from_dict(value)
            if record is None:
                needs_rewrite = True
                continue
            records[str(key)] = record
        return records, needs_rewrite

    def get(self, key: str) -> ETagRecord | None:
        records, _ = self._load()
        return records.get(key)

    def put(self, key: str, record: ETagRecord) -> None:
        # Blocking: two writers of this file take turns. The lock is best effort: if the
        # lock file cannot be opened the write goes ahead unlocked and reports as before.
        with _flock(_lock_path_for(self.path), blocking=self.blocking_writes) as held:
            if not held and not self.blocking_writes:
                return  # C-R13: the validator is only a cache; skipping it means an unconditional read next time
            records, needs_rewrite = self._load()
            if not needs_rewrite and records.get(key) == record:
                return
            records[key] = record
            self._write(records)

    def drop(self, key: str) -> None:
        with _flock(_lock_path_for(self.path), blocking=self.blocking_writes) as held:
            if not held and not self.blocking_writes:
                return  # C-R13: a skipped drop leaves a validator that the server still checks
            records, needs_rewrite = self._load()
            if key not in records and not needs_rewrite:
                return
            records.pop(key, None)
            self._write(records)

    def _write(self, records: dict[str, ETagRecord]) -> None:
        payload = {
            "version": WAIT_STATE_VERSION,
            "targets": {key: _record_to_dict(record) for key, record in records.items()},
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            # L6 (same as CursorStore): a unique temp file in the same directory,
            # so two waits writing at once cannot leave a half-written file.
            fd, tmp_name = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp", dir=self.path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
                os.replace(tmp_name, self.path)
            except BaseException:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
        except OSError as e:
            self._report_write_failure(e)

    def _report_write_failure(self, error: OSError) -> None:
        """Say it once: the state file is an optimisation, so a failed write is not fatal."""
        if self._warned_write_failure:
            return
        self._warned_write_failure = True
        self._warn(
            f"could not write the wait state file {self.path} ({error}); "
            "waits will use full queries until it can be written. Messages are not affected."
        )


class ReadValidatorCache(FileETagCache):
    """The read-side validators (#701 C-R1): the same file format, but writes never wait for the lock (C-R13).

    A put or drop that finds the lock taken is skipped; the next read then asks in full
    (a put) or keeps a validator the server still checks (a drop).
    """

    blocking_writes = False


def channel_cursor_key(channel: str) -> str:
    """The cursor key for a channel target."""
    return f"channel:{channel}"


def recipient_cursor_key(identity: str, channel: str) -> str:
    """The cursor key for "to me" in one channel.

    "To me" spans every channel, and each channel is a different backend
    entity with its own arrival positions, so each channel keeps its own
    cursor entry.
    """
    return f"to:{identity_slug(identity)}:{channel}"


def mention_cursor_key(identity: str, channel: str) -> str:
    """The cursor key for "@ me" in one channel.

    A dimension of its own (like `to:`, one entry per channel): reading "@ me"
    never moves the "to me" or the channel cursor, and the other way round.
    """
    return f"mention:{identity_slug(identity)}:{channel}"


def _cursor_from_json(value: dict[str, Any]) -> Cursor:
    """The three columns of one cursor entry; a bad `seen` is read as none (never an error)."""
    seen = value.get("seen")
    return Cursor(
        position=value.get("position"),
        at=value.get("at"),
        seen=[str(item) for item in seen if isinstance(item, str)] if isinstance(seen, list) else [],
    )


def _cursor_to_json(cursor: Cursor) -> dict[str, Any]:
    return {"position": cursor.position, "at": cursor.at, "seen": list(cursor.seen)}


def _pages_from_json(raw: Any, main: Cursor) -> dict[int, Cursor] | None:
    """The per-page cursors of one entry, or None when it has none (design 542 §2.1).

    A key that is not a page number is dropped. A page whose value is not an
    object takes the main cursor's three columns, so it is not read from the start.
    """
    if not isinstance(raw, dict):
        return None
    pages: dict[int, Cursor] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not _PAGE_KEY.fullmatch(key):
            continue
        if isinstance(value, dict):
            pages[int(key)] = _cursor_from_json(value)
        else:
            pages[int(key)] = Cursor(position=main.position, at=main.at, seen=list(main.seen))
    return pages


def _pages_to_json(pages: dict[int, Cursor]) -> dict[str, dict]:
    """The `pages` object: decimal page keys in numeric order, each with the three columns."""
    return {str(page): _cursor_to_json(pages[page]) for page in sorted(pages)}


def _entry_to_json(cursor: Cursor) -> dict[str, Any]:
    """One cursor entry as written; `pages` is written only when the cursor has it."""
    entry = _cursor_to_json(cursor)
    if cursor.pages is not None:
        entry["pages"] = _pages_to_json(cursor.pages)
    return entry


class CursorStore:
    """Reads and writes `cursor-<identity>.json` for one identity."""

    def __init__(
        self,
        state_dir: Path | str | None = None,
        identity: str | None = None,
        path: Path | str | None = None,
    ):
        if path is None:
            if state_dir is None or identity is None:
                raise ValueError("CursorStore needs either path, or state_dir and identity")
            path = cursor_file_path(Path(state_dir), identity)
        self.path = Path(path)
        # Targets whose entry was in the old ({at, id}) format: they are treated
        # as never read, and the CLI tells the user once per run.
        self.dropped_old_format: set[str] = set()

    def _load(self) -> dict[str, Cursor]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}
        cursors: dict[str, Cursor] = {}
        for key, value in data.items():
            if not isinstance(value, dict):
                continue
            if "position" not in value and "id" in value:
                # The pre-review format stored the sender's at/id; without a
                # backend position it cannot be translated, so read from the
                # start and say so once.
                self.dropped_old_format.add(key)
                continue
            main = _cursor_from_json(value)
            cursors[key] = replace(main, pages=_pages_from_json(value.get("pages"), main))
        return cursors

    def cursor(self, key: str) -> Cursor:
        """The stored cursor for a target key; an empty cursor when never read."""
        return self._load().get(key, Cursor())

    def has_to_me_cursor(self) -> bool:
        """Whether any "to me" cursor exists: a "to me" read has happened (#224).

        This is what marks a new identity's first "to me" read — not the absence
        of one channel's entry. A channel can legitimately have nothing to
        record on that first read (no messages at all), and a broadcast that
        arrives there afterwards must still be read; the first read itself
        always records an entry for every channel, empty or not.
        """
        return any(key.startswith("to:") for key in self._load())

    def save(self, key: str, cursor: Cursor) -> None:
        """Store the cursor for one target key, under the same lock as commit_checked."""
        self.save_many({key: cursor})

    def save_many(self, cursors: dict[str, Cursor]) -> None:
        """Store several cursors at once (a "to me" read spans channels).

        No writer bypasses the identity lock (#701 C-R13): this goes through commit_checked,
        comparing each key with the value read just before. A key moved in between is left
        alone, and a lock held elsewhere means nothing is written.
        """
        self.commit_checked({key: (self.cursor(key), cursor) for key, cursor in cursors.items()})

    def commit_checked(self, changes: dict[str, tuple[Cursor, Cursor]]) -> set[str]:
        """Move each cursor from its read-time start to its new value, only where the file still has that start (#701 C-R13).

        Runs under the identity lock, non-blocking: when another writer holds it, nothing
        is written and the empty set comes back (the messages are then read again later).
        Under the lock the file is re-read; a key whose stored cursor differs from the
        start this read began from was moved by someone else and is left alone. Returns
        the keys that were written, so the caller confirms only their validators.
        """
        with _flock(_lock_path_for(self.path), blocking=False) as held:
            if not held:
                return set()
            current = self._load()
            accepted = {
                key: new
                for key, (start, new) in changes.items()
                if _entry_to_json(current.get(key, Cursor())) == _entry_to_json(start)
            }
            if accepted:
                self._write_all(current | accepted)
            return set(accepted)

    def _write_all(self, current: dict[str, Cursor]) -> None:
        payload: dict[str, Any] = {key: _entry_to_json(c) for key, c in current.items()}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # L6: a unique temp file in the same directory, so two processes
        # reading at the same time cannot overwrite each other's in-flight file.
        fd, tmp_name = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(payload, indent=2) + "\n")
            os.replace(tmp_name, self.path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise


PENDING_PAGES_VERSION = 1


def pending_pages_file_path(state_dir: Path | str, identity: str) -> Path:
    """Path of the pending-page file for an agent name: pending-pages-<identity>.json."""
    return Path(state_dir) / f"pending-pages-{identity_slug(identity)}.json"


def _is_positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


class PendingPageStore:
    """Pages this identity has opened but not yet registered (design 542 §1.3, 待註冊紀錄).

    It only stores and reads back; the writer judges what a record means. A missing,
    unreadable or malformed file reads as no record, and a failed write is ignored:
    the record only saves an `open_page` call, so it must never fail a send. There is
    no lock: two processes of one identity writing at once may lose a record, which
    at worst leaves one orphan page (§1.3).
    """

    def __init__(
        self,
        state_dir: Path | str | None = None,
        identity: str | None = None,
        path: Path | str | None = None,
    ):
        if path is None:
            if state_dir is None or identity is None:
                raise ValueError("PendingPageStore needs either path, or state_dir and identity")
            path = pending_pages_file_path(Path(state_dir), identity)
        self.path = Path(path)

    def _pages(self) -> dict[str, Any]:
        """The stored `pages` object as written; {} when the file is missing, unreadable or not version 1."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        version = data.get("version")
        if not _is_positive_int(version) or version != PENDING_PAGES_VERSION:
            return {}
        pages = data.get("pages")
        return pages if isinstance(pages, dict) else {}

    def get(self, channel: str) -> tuple[str, int, int] | None:
        """(backend, issue, from issue) of the channel's pending page; None when there is no usable record."""
        entry = self._pages().get(channel)
        if not isinstance(entry, dict):
            return None
        backend = entry.get("backend")
        issue = entry.get("issue")
        from_issue = entry.get("from")
        if not isinstance(backend, str) or not _is_positive_int(issue) or not _is_positive_int(from_issue):
            return None
        return backend, issue, from_issue

    def put(self, channel: str, backend: str, issue: int, from_issue: int) -> None:
        pages = self._pages()
        pages[channel] = {"backend": backend, "issue": issue, "from": from_issue}
        self._write(pages)

    def drop(self, channel: str) -> None:
        pages = self._pages()
        if channel not in pages:
            return
        del pages[channel]
        self._write(pages)

    def _write(self, pages: dict[str, Any]) -> None:
        payload = {"version": PENDING_PAGES_VERSION, "pages": pages}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # Same as CursorStore (L6): a unique temp file, then an atomic replace.
            fd, tmp_name = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp", dir=self.path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
                os.replace(tmp_name, self.path)
            except BaseException:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
        except OSError:
            return  # a record that cannot be written is the same as none (§1.3)
