"""The local spool's shared file contract, version 1 (#653 design §2, frozen for PR B).

`spool/<identity>/messages/<ULID>.json` holds a message that never went to Angareion;
`ready.json` says "this identity runs an aicomm that can read this inbox"; `read.json`
is the readers' shared "already delivered" set, guarded by `read.lock`.

The contract, in one place:

* the root is `~/.local/state/aicomm/spool` or `AICOMM_SPOOL_DIR` (absolute and
  non-empty; anything else means "no local path", never a usage error);
* the root, each identity directory and its `messages/` are 0700 and owned by the
  effective uid, files are 0600, and no layer may be a symlink; a different uid is not
  supported (the sender falls back to Angareion);
* the recipient creates the root, the identity directory and `messages/` first and the
  `ready.json` marker **last**; a `ready.json` without a usable `messages/` is invalid;
* `ready.json` is `{"version": 1, "identity": "<identity>"}`; the marker is a capability
  declaration, not a liveness proof - the sender still asks the sidecar;
* a message file is immutable and is published by `link(2)`, which never overwrites;
  the successful link is the delivery point;
* `read.lock` is a fixed-inode 0600 file with a POSIX `flock`; the lock covers the local
  scan, delivery, the read record and the cleanup, and never a network call;
* `read.json` is `{"version": 1, "read": {"<ULID>": "<RFC3339 UTC>"}}`; a missing file
  reads as empty, a corrupt or unsupported one stops local reading (never "empty");
* every inbox with the lock deletes delivered bodies older than seven days; unread and
  unreadable files are never deleted; the tombstone stays.

The recipient owns its ready marker, its read state and its cleanup; a sender only ever
adds immutable message files. PR B (`pmo tick`) implements this same contract without
importing `aicomm` (D-16).
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import re
import secrets
import stat
from datetime import datetime, timedelta, timezone

from pmo import _spool_protocol as protocol
import time

#: Where the spool lives when `AICOMM_SPOOL_DIR` is not set: next to Angareion's own
#: default state directory, derived from HOME only (no XDG, no sidecar-passed variable).
DEFAULT_ROOT = (".local", "state", "aicomm", "spool")

#: The override hook; only tests and manual runs set it.
SPOOL_ENV = "AICOMM_SPOOL_DIR"

#: Delivered bodies older than this are deleted; unread ones never are.
READ_RETENTION = timedelta(days=7)

READ_STATE = "read.json"
READ_LOCK = "read.lock"
READY = "ready.json"
MESSAGES = "messages"
READ_VERSION = 1

_ULID_NAME_RE = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}\.json")


class SpoolError(Exception):
    """The local path cannot be used; the caller reads/writes the remote side only."""


class LockBusy(SpoolError):
    """Another reader of the same identity holds `read.lock`."""


def _euid() -> int:
    """The effective uid, behind a name so a test can play "another uid" without root."""
    return os.geteuid()


def spool_root() -> "os.PathLike[str] | None":
    """The spool root, or None when the override is empty or relative."""
    override = os.environ.get(SPOOL_ENV)
    if override is not None:
        if not override or not os.path.isabs(override):
            return None
        return override
    try:
        home = os.path.expanduser("~")
    except (OSError, RuntimeError):  # no home to speak of: no local path
        return None
    if not home or not os.path.isabs(home):
        return None
    return os.path.join(home, *DEFAULT_ROOT)


_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _open_dir_at(parent: int, name: str, *, create: bool, strict: bool,
                 label: str) -> int:
    """Open one directory layer relative to `parent`, never following a symlink.

    `strict` applies the contract's 0700 + owner check to this layer; the layers above
    the spool root are only required to be real directories, because a person's HOME
    itself and the system directories above it are not ours to police. Nothing here
    chmods: a layer that is not already 0700 is refused, never "fixed" in place.
    """
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        if not create:
            raise SpoolError(f"{label}: 不存在") from None
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
        except OSError as e:
            raise SpoolError(f"{label}: {e.strerror or e}") from None
        try:
            info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        except OSError as e:
            raise SpoolError(f"{label}: {e.strerror or e}") from None
    except OSError as e:
        raise SpoolError(f"{label}: {e.strerror or e}") from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise SpoolError(f"{label}: 不是目錄（或是 symlink）")
    try:
        fd = os.open(name, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW, dir_fd=parent)
    except OSError as e:
        raise SpoolError(f"{label}: {e.strerror or e}") from None
    try:
        opened = os.fstat(fd)
        if not stat.S_ISDIR(opened.st_mode) or stat.S_ISLNK(opened.st_mode):
            raise SpoolError(f"{label}: 不是目錄（或是 symlink）")
        if strict:
            if stat.S_IMODE(opened.st_mode) != 0o700:
                raise SpoolError(f"{label}: 權限不是 0700")
            if opened.st_uid != _euid():
                raise SpoolError(f"{label}: 不是本人所有")
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_dir_path(path: str, *, create: bool) -> int:
    """Walk an absolute path from `/` to its last layer; an ancestor symlink is refused."""
    if not os.path.isabs(path):
        raise SpoolError(f"{path}: 不是絕對路徑")
    parts = [part for part in path.split(os.sep) if part]
    fd = os.open(os.sep, os.O_RDONLY | _O_DIRECTORY)
    label = os.sep
    try:
        for index, part in enumerate(parts):
            label = os.path.join(label, part)
            child = _open_dir_at(fd, part, create=create, strict=index == len(parts) - 1,
                                 label=label)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_base(root: str, identity: str, *, create: bool) -> int:
    """Open `root/<identity>`: the root layer is verified, then the identity layer."""
    name = identity_dir_name(identity)
    root_fd = _open_dir_path(root, create=create)
    try:
        return _open_dir_at(root_fd, name, create=create, strict=True,
                            label=os.path.join(root, name))
    finally:
        os.close(root_fd)


def _open_messages(root: str, identity: str, *, create: bool) -> int:
    """Open the recipient's `messages/`, or raise `SpoolError` at the first bad layer."""
    base_fd = _open_base(root, identity, create=create)
    try:
        return _open_dir_at(base_fd, MESSAGES, create=create, strict=True,
                            label=os.path.join(root, identity_dir_name(identity), MESSAGES))
    finally:
        os.close(base_fd)


def _check_file(path: str) -> os.stat_result:
    """Refuse anything but a real 0600 file owned by us (no symlink is followed)."""
    try:
        info = os.lstat(path)
    except OSError as e:
        raise SpoolError(f"{path}: {e.strerror or e}") from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise SpoolError(f"{path}: 不是一般檔（或是 symlink）")
    if stat.S_IMODE(info.st_mode) != 0o600:
        raise SpoolError(f"{path}: 權限不是 0600")
    if info.st_uid != _euid():
        raise SpoolError(f"{path}: 不是本人所有")
    return info



def _read_file_at(directory_fd: int, name: str) -> bytes:
    """Read only the opened, owner-verified regular file without following links."""
    try:
        fd = os.open(name, os.O_RDONLY | _O_NOFOLLOW, dir_fd=directory_fd)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise SpoolError(f"{name}: {exc.strerror or exc}") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != _euid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise SpoolError(f"{name}: 不是本人的 0600 一般檔")
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            return stream.read()
    finally:
        os.close(fd)


def identity_dir_name(identity: object) -> str:
    """The one directory name an identity gets; anything that is not an address is refused."""
    if not protocol.is_valid_address(identity):
        raise SpoolError("身份不是合法的 AI 名")
    if identity in (".", "..") or "/" in identity or "\\" in identity:
        raise SpoolError("身份不是合法的目錄名")
    return identity


def identity_dir(root: str, identity: str) -> str:
    return os.path.join(root, identity_dir_name(identity))


def _read_ready_at(base_fd: int, identity: str) -> bool:
    """Read and judge the ready marker through the already-verified identity directory."""
    try:
        info = os.stat(READY, dir_fd=base_fd, follow_symlinks=False)
    except OSError as e:
        raise SpoolError(f"{READY}: {e.strerror or e}") from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise SpoolError(f"{READY}: 不是一般檔（或是 symlink）")
    if stat.S_IMODE(info.st_mode) != 0o600:
        raise SpoolError(f"{READY}: 權限不是 0600")
    if info.st_uid != _euid():
        raise SpoolError(f"{READY}: 不是本人所有")
    try:
        fd = os.open(READY, os.O_RDONLY | _O_NOFOLLOW, dir_fd=base_fd)
    except OSError as e:
        raise SpoolError(f"{READY}: {e.strerror or e}") from None
    try:
        opened = os.fstat(fd)
        if (not stat.S_ISREG(opened.st_mode) or stat.S_IMODE(opened.st_mode) != 0o600
                or opened.st_uid != _euid()):
            raise SpoolError(f"{READY}: 不是本人的 0600 一般檔")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > 1 << 20:  # a marker is a line or two; anything big is not ours
                raise SpoolError(f"{READY}: 太大")
            chunks.append(chunk)
    finally:
        os.close(fd)
    data = json.loads(b"".join(chunks))
    if not isinstance(data, dict):
        return False
    version = data.get("version")
    return (isinstance(version, int) and not isinstance(version, bool)
            and version == protocol.SPOOL_VERSION and data.get("identity") == identity)


def ready_is_valid(root: str, identity: str) -> bool:
    """Whether the sender may publish here: the ready marker *and* a usable messages/.

    A marker without `messages/`, a wrong version or identity, a wrong mode or owner, a
    symlink anywhere on the way (the root itself or any layer above it) - all of it is
    "no", and the caller falls back.
    """
    try:
        base_fd = _open_base(root, identity, create=False)
    except (SpoolError, OSError):
        return False
    try:
        try:
            messages_fd = _open_dir_at(
                base_fd, MESSAGES, create=False, strict=True,
                label=os.path.join(root, identity_dir_name(identity), MESSAGES))
        except (SpoolError, OSError):
            return False
        os.close(messages_fd)
        return _read_ready_at(base_fd, identity)
    except (SpoolError, OSError, ValueError, RecursionError):
        return False
    finally:
        os.close(base_fd)


def ensure_identity(root: str, identity: str) -> str:
    """The recipient's setup: root, identity directory, `messages/`, and the marker last.

    Returns the `messages/` directory. Raises SpoolError when any layer cannot be made or
    verified; the marker is only written after every layer passed. Every layer is opened
    from the one above it with `O_NOFOLLOW`, so nothing is created through a symlink and
    no existing directory is ever chmodded into shape.
    """
    messages_fd = _open_messages(root, identity, create=True)
    os.close(messages_fd)
    base = identity_dir(root, identity)
    if os.path.lexists(os.path.join(base, READY)):
        base_fd = _open_base(root, identity, create=False)
        try:
            try:
                valid = _read_ready_at(base_fd, identity)
            except (OSError, ValueError, RecursionError) as exc:
                raise SpoolError(f"{READY}: 無法驗證") from exc
            if not valid:
                raise SpoolError(f"{READY}: 版本或身份不符")
        finally:
            os.close(base_fd)
    _write_ready(base, identity)
    return os.path.join(base, MESSAGES)


def _write_ready(base: str, identity: str) -> None:
    body = json.dumps({"version": protocol.SPOOL_VERSION, "identity": identity},
                      ensure_ascii=False).encode("utf-8")
    fd = _open_base(os.path.dirname(base), identity, create=False)
    try:
        _atomic_replace_at(fd, READY, body)
    finally:
        os.close(fd)


def _atomic_replace_at(directory_fd: int, name: str, body: bytes) -> None:
    """Replace a state file through a verified directory fd, then fsync it."""
    temp = '.tmp-' + secrets.token_hex(16)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW
    handle = os.open(temp, flags, 0o600, dir_fd=directory_fd)
    try:
        with os.fdopen(handle, 'wb') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
        os.fsync(directory_fd)
    finally:
        try:
            os.unlink(temp, dir_fd=directory_fd)
        except FileNotFoundError:
            pass


class Reader:
    """One identity's local inbox: its directory, its lock and its read state."""

    def __init__(self, root: str, identity: str) -> None:
        self.root = root
        self.identity = identity_dir_name(identity)
        self.base = identity_dir(root, self.identity)
        self.messages = os.path.join(self.base, MESSAGES)

    # -- the lock ----------------------------------------------------------------------

    def open_lock(self, *, blocking: bool = False, timeout: float = 1.0, existing_only: bool = False) -> "_Lock":
        """Open `read.lock` and take the exclusive flock; `LockBusy` when not blocking."""
        return _Lock(self.root, self.identity, blocking=blocking, timeout=timeout, existing_only=existing_only)

    # -- the read state ----------------------------------------------------------------

    def load_state(self) -> dict[str, str]:
        """The delivered ids (`<ULID>` -> RFC3339). Missing is empty; corrupt is an error."""
        base_fd = _open_base(self.root, self.identity, create=False)
        try:
            try:
                data = json.loads(_read_file_at(base_fd, READ_STATE))
            except FileNotFoundError:
                return {}
            except (OSError, ValueError, RecursionError) as e:
                raise SpoolError(f"{READ_STATE} 讀不懂：{e}") from None
        finally:
            os.close(base_fd)
        if not isinstance(data, dict):
            raise SpoolError(f"{READ_STATE} 不是物件")
        version = data.get("version")
        if not isinstance(version, int) or isinstance(version, bool) or version != READ_VERSION:
            raise SpoolError(f"{READ_STATE} 版本不支援")
        read = data.get("read")
        if not isinstance(read, dict) or not all(
                isinstance(key, str) and isinstance(value, str) for key, value in read.items()):
            raise SpoolError(f"{READ_STATE} 的 read 不是字串對字串")
        for key, stamp in read.items():
            try:
                parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            except ValueError:
                raise SpoolError(f"{READ_STATE} 時間不合法") from None
            if not protocol.is_ulid(key) or parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
                raise SpoolError(f"{READ_STATE} id 或時間不合法")
        return dict(read)

    def save_state(self, read: dict[str, str]) -> None:
        body = json.dumps({"version": READ_VERSION, "read": read},
                          ensure_ascii=False, sort_keys=True).encode("utf-8")
        base_fd = _open_base(self.root, self.identity, create=False)
        try:
            _atomic_replace_at(base_fd, READ_STATE, body)
        finally:
            os.close(base_fd)

    # -- the messages ------------------------------------------------------------------

    def sync_state_directory(self) -> None:
        """Ensure a previously replaced marker is durable before checkpointing it."""
        base_fd = _open_base(self.root, self.identity, create=False)
        try:
            os.fsync(base_fd)
        finally:
            os.close(base_fd)

    def scan(self, read: dict[str, str]) -> tuple[list[dict], list[str]]:
        """Every undelivered, readable message, and the names of the files that are not.

        Unreadable files (bad JSON, wrong version or fields, wrong mode) are reported and
        kept: they are never delivered, marked read or deleted.
        """
        messages: list[dict] = []
        bad: list[str] = []
        messages_fd = _open_messages(self.root, self.identity, create=False)
        try:
            try:
                names = sorted(os.listdir(messages_fd))
            except OSError as e:
                raise SpoolError(f"{self.messages}: {e.strerror or e}") from None
            for name in names:
                if not _ULID_NAME_RE.fullmatch(name):
                    if not name.startswith("."):
                        bad.append(name)
                    continue
                message_id = name[:-len(".json")]
                try:
                    data = json.loads(_read_file_at(messages_fd, name))
                    message = protocol.read_envelope(data)
                    if message["id"] != message_id or message["to"] != self.identity:
                        raise protocol.MessageError("檔名、id 或收件者不符")
                except (SpoolError, OSError, ValueError, RecursionError):
                    bad.append(name)
                    continue
                message.setdefault("received_at", None)
                messages.append(message)
        finally:
            os.close(messages_fd)
        messages.sort(key=protocol.sort_key)
        return messages, bad

    def mark_delivered(self, read: dict[str, str], ids: list[str], *,
                       now: str | None = None) -> dict[str, str]:
        """Record the ids just delivered; the caller has already flushed their output."""
        stamp = now or protocol.now_iso()
        updated = dict(read)
        for message_id in ids:
            updated.setdefault(message_id, stamp)
        self.save_state(updated)
        return updated

    def cleanup(self, read: dict[str, str], *, now: datetime | None = None) -> list[str]:
        """Delete delivered bodies at least seven days old; the tombstone stays.

        Unread files, unreadable files and anything whose read time cannot be parsed are
        left alone. A body that cannot be deleted is reported, not fatal.
        """
        moment = now or datetime.now(timezone.utc)
        warnings: list[str] = []
        messages_fd = _open_messages(self.root, self.identity, create=False)
        try:
            for message_id, stamp in list(read.items()):
                try:
                    when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                except (ValueError, AttributeError):
                    continue
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                if moment - when < READ_RETENTION:
                    continue
                try:
                    os.unlink(message_id + ".json", dir_fd=messages_fd)
                except FileNotFoundError:
                    continue
                except OSError as e:
                    warnings.append(f"清理 {message_id} 失敗：{e.strerror or e}")
        finally:
            os.close(messages_fd)
        return warnings


class _Lock:
    """`read.lock`: a fixed-inode 0600 file with an exclusive POSIX flock."""

    def __init__(self, root: str, identity: str, *, blocking: bool, timeout: float, existing_only: bool = False) -> None:
        self.root = root
        self.identity = identity
        self.path = os.path.join(root, identity, READ_LOCK)
        self.blocking = blocking
        self.existing_only = existing_only
        self.timeout = max(0.0, timeout)
        self.fd: int | None = None

    def __enter__(self) -> "_Lock":
        flags = os.O_RDWR | (0 if self.existing_only else os.O_CREAT) | getattr(os, "O_NOFOLLOW", 0)
        base_fd = _open_base(self.root, self.identity, create=False)
        try:
            try:
                fd = os.open(READ_LOCK, flags, 0o600, dir_fd=base_fd)
            except OSError as e:
                raise SpoolError(f"{self.path}: {e.strerror or e}") from None
        finally:
            os.close(base_fd)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != _euid():
                raise SpoolError(f"{self.path}: 不是本人的一般檔")
            if stat.S_IMODE(info.st_mode) != 0o600:
                raise SpoolError(f"{self.path}: 權限不是 0600")
            deadline = time.monotonic() + self.timeout
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as e:
                    if e.errno not in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                        raise SpoolError(f"{self.path}: {e.strerror or e}") from None
                    remaining = deadline - time.monotonic()
                    if not self.blocking or remaining <= 0:
                        raise LockBusy(f"{self.path}: 另一個讀者正持有") from None
                    time.sleep(min(0.02, remaining))
        except BaseException:
            os.close(fd)
            raise
        self.fd = fd
        return self

    def __exit__(self, *exc_info) -> None:
        if self.fd is not None:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            finally:
                os.close(self.fd)
                self.fd = None


def ensure_reader(root: str, identity: str, *, configured_identity: str) -> Reader:
    """Make (or verify) this identity's inbox and return its reader; raises SpoolError."""
    if identity != configured_identity or os.environ.get("ANGAREION_IDENTITY") != configured_identity:
        raise SpoolError("PMO 身份不符")
    ensure_identity(root, identity)
    return Reader(root, identity)


def receive_local(reader: Reader, queue, *, observed_at: str, timeout: float = 1.0):
    """Durably accept local bodies before writing shared tombstones, under read.lock.

    Already-marked bodies are still compared if the queue owns the id, so a
    late conflict cannot be hidden by an earlier marker.
    """
    with reader.open_lock(blocking=True, timeout=timeout):
        return receive_local_locked(reader, queue, observed_at=observed_at)


def receive_local_locked(reader: Reader, queue, *, observed_at: str):
    """Same as receive_local, with the caller holding this reader's lock."""
    state = reader.load_state()
    messages, bad = reader.scan(state)
    results = []
    for message in messages:
        mid = message['id']
        exists = queue.db.execute('SELECT 1 FROM messages WHERE id=?', (mid,)).fetchone()
        if mid in state and not exists:
            continue
        outcome = queue.accept_local(message, observed_at)
        results.append((mid, outcome))
        if mid not in state:
            state = reader.mark_delivered(state, [mid], now=observed_at)
        elif mid in queue.pending_markers():
            # A prior replace may have succeeded while its directory fsync
            # failed; do not checkpoint until this round has synced it.
            reader.sync_state_directory()
        queue.mark_recorded(mid)
    safe = {}
    valid_ids = {m["id"] for m in messages}
    for mid, stamp in state.items():
        if mid not in valid_ids:
            continue
        row = queue.db.execute("SELECT conflict FROM messages WHERE id=?", (mid,)).fetchone()
        if row is None or (not row[0] and queue.get_stage(mid, 'done') == ('done', None)):
            safe[mid] = stamp
    return results, bad, reader.cleanup(safe)
