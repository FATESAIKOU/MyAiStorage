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
import stat
import tempfile
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from aicomm import protocol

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
    _write_ready(base, identity)
    return os.path.join(base, MESSAGES)


def _write_ready(base: str, identity: str) -> None:
    body = json.dumps({"version": protocol.SPOOL_VERSION, "identity": identity},
                      ensure_ascii=False).encode("utf-8")
    _atomic_replace(os.path.join(base, READY), body)


def _atomic_replace(path: str, body: bytes) -> None:
    """Write a 0600 temporary file in the same directory, fsync, then replace atomically."""
    directory = os.path.dirname(path)
    handle, temp = tempfile.mkstemp(prefix=".tmp-", dir=directory)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    _fsync_dir(directory)


def _fsync_dir(directory: str) -> None:
    fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Publish(NamedTuple):
    """Whether the message reached the spool, and anything worth saying about it."""

    kind: str  # "published", "failed" (target absent) or "unknown"
    warnings: tuple[str, ...] = ()


PUBLISHED = "published"
PUBLISH_FAILED = "failed"
PUBLISH_UNKNOWN = "unknown"


def publish(root: str, identity: str, message: dict) -> Publish:
    """Publish one immutable message with `link(2)`; the successful link is the delivery.

    A definite failure with no target file means "nothing was delivered" and the caller
    falls back to Angareion. A link that failed while the target exists, or whose result
    cannot be judged, is `unknown`: the caller says so and exits 0, never resending
    (design §2; J-653-19). After a successful link the message is delivered whatever
    else happens - a directory-fsync failure only gets a durability warning.
    """
    warnings: list[str] = []
    base = identity_dir(root, identity)
    messages = os.path.join(base, MESSAGES)
    messages_fd = _open_messages(root, identity, create=False)
    os.close(messages_fd)
    body = json.dumps(protocol.envelope(message), ensure_ascii=False).encode("utf-8")
    target = os.path.join(messages, message["id"] + ".json")
    handle, temp = tempfile.mkstemp(prefix=".tmp-", dir=messages)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temp, target)
        except FileExistsError:
            return Publish(*_judge_existing(target, body))
        except OSError as e:
            if not os.path.lexists(target):
                return Publish(PUBLISH_FAILED, (f"{e.strerror or e}",))
            return Publish(*_judge_existing(target, body))
        try:
            _fsync_dir(messages)
        except OSError as e:
            warnings.append(f"已寫入但目錄 fsync 失敗（持久性未確認）：{e.strerror or e}")
        return Publish(PUBLISHED, tuple(warnings))
    except OSError as e:
        if not os.path.lexists(target):
            return Publish(PUBLISH_FAILED, (f"{e.strerror or e}",))
        return Publish(*_judge_existing(target, body))
    finally:
        try:
            os.unlink(temp)
        except OSError as e:
            if e.errno != errno.ENOENT:
                warnings.append(f"暫存檔沒刪掉：{e.strerror or e}")


def _judge_existing(target: str, body: bytes) -> tuple[str, tuple[str, ...]]:
    """The link did not go through and the target is there: ours (same bytes) or unknown."""
    try:
        with open(target, "rb") as handle:
            if handle.read() == body:
                return PUBLISHED, ("目標檔已存在且內容相同，視為已發布",)
    except OSError:
        pass
    return PUBLISH_UNKNOWN, ("link 結果不明（目標檔存在且內容不同），不重送",)


class Reader:
    """One identity's local inbox: its directory, its lock and its read state."""

    def __init__(self, root: str, identity: str) -> None:
        self.root = root
        self.identity = identity_dir_name(identity)
        self.base = identity_dir(root, self.identity)
        self.messages = os.path.join(self.base, MESSAGES)

    # -- the lock ----------------------------------------------------------------------

    def open_lock(self, *, blocking: bool) -> "_Lock":
        """Open `read.lock` and take the exclusive flock; `LockBusy` when not blocking."""
        return _Lock(os.path.join(self.base, READ_LOCK), blocking=blocking)

    # -- the read state ----------------------------------------------------------------

    def load_state(self) -> dict[str, str]:
        """The delivered ids (`<ULID>` -> RFC3339). Missing is empty; corrupt is an error."""
        path = os.path.join(self.base, READ_STATE)
        if not os.path.lexists(path):
            return {}
        _check_file(path)
        try:
            with open(path, "rb") as handle:
                data = json.loads(handle.read())
        except (OSError, ValueError, RecursionError) as e:
            raise SpoolError(f"{READ_STATE} 讀不懂：{e}") from None
        if not isinstance(data, dict):
            raise SpoolError(f"{READ_STATE} 不是物件")
        version = data.get("version")
        if not isinstance(version, int) or isinstance(version, bool) or version != READ_VERSION:
            raise SpoolError(f"{READ_STATE} 版本不支援")
        read = data.get("read")
        if not isinstance(read, dict) or not all(
                isinstance(key, str) and isinstance(value, str) for key, value in read.items()):
            raise SpoolError(f"{READ_STATE} 的 read 不是字串對字串")
        return dict(read)

    def save_state(self, read: dict[str, str]) -> None:
        body = json.dumps({"version": READ_VERSION, "read": read},
                          ensure_ascii=False, sort_keys=True).encode("utf-8")
        _atomic_replace(os.path.join(self.base, READ_STATE), body)

    # -- the messages ------------------------------------------------------------------

    def scan(self, read: dict[str, str]) -> tuple[list[dict], list[str]]:
        """Every undelivered, readable message, and the names of the files that are not.

        Unreadable files (bad JSON, wrong version or fields, wrong mode) are reported and
        kept: they are never delivered, marked read or deleted.
        """
        messages: list[dict] = []
        bad: list[str] = []
        try:
            names = sorted(os.listdir(self.messages))
        except OSError as e:
            raise SpoolError(f"{self.messages}: {e.strerror or e}") from None
        for name in names:
            if not _ULID_NAME_RE.fullmatch(name):
                if not name.startswith("."):
                    bad.append(name)
                continue
            message_id = name[:-len(".json")]
            if message_id in read:
                continue
            path = os.path.join(self.messages, name)
            try:
                _check_file(path)
                with open(path, "rb") as handle:
                    data = json.loads(handle.read())
                message = protocol.read_envelope(data)
                if message["id"] != message_id or message["to"] != self.identity:
                    raise protocol.MessageError("檔名、id 或收件者不符")
            except (SpoolError, OSError, ValueError, RecursionError):
                bad.append(name)
                continue
            message.setdefault("received_at", None)
            messages.append(message)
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
        for message_id, stamp in list(read.items()):
            try:
                when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                continue
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            if moment - when < READ_RETENTION:
                continue
            path = os.path.join(self.messages, message_id + ".json")
            try:
                os.unlink(path)
            except FileNotFoundError:
                continue
            except OSError as e:
                warnings.append(f"清理 {message_id} 失敗：{e.strerror or e}")
        return warnings


class _Lock:
    """`read.lock`: a fixed-inode 0600 file with an exclusive POSIX flock."""

    def __init__(self, path: str, *, blocking: bool) -> None:
        self.path = path
        self.blocking = blocking
        self.fd: int | None = None

    def __enter__(self) -> "_Lock":
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(self.path, flags, 0o600)
        except OSError as e:
            raise SpoolError(f"{self.path}: {e.strerror or e}") from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != _euid():
                raise SpoolError(f"{self.path}: 不是本人的一般檔")
            if stat.S_IMODE(info.st_mode) != 0o600:
                raise SpoolError(f"{self.path}: 權限不是 0600")
            operation = fcntl.LOCK_EX | (0 if self.blocking else fcntl.LOCK_NB)
            try:
                fcntl.flock(fd, operation)
            except OSError as e:
                if e.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                    raise LockBusy(f"{self.path}: 另一個讀者正持有") from None
                raise SpoolError(f"{self.path}: {e.strerror or e}") from None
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


def ensure_reader(root: str, identity: str) -> Reader:
    """Make (or verify) this identity's inbox and return its reader; raises SpoolError."""
    ensure_identity(root, identity)
    return Reader(root, identity)
