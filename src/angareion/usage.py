"""Best-effort, local accounting of HTTP attempts; no request data is retained."""
from dataclasses import dataclass, asdict, replace
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import stat
from typing import Protocol
from urllib.parse import urlsplit

from ainame import is_valid
from angareion import reqmeta
from angareion.transport import HttpTransport

COMMANDS = frozenset(('read', 'wait', 'send', 'log', 'decision', 'channel'))
METHODS = frozenset(('GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'))
CLASSES = frozenset(('issues', 'issue', 'issue_comments', 'issue_comment', 'repository_contents', 'other'))
MAX_LINE = 1024


def _identity(value):
    return value if is_valid(value) else None


def path_class(url):
    try:
        path = urlsplit(url).path
        p = path.removeprefix('/').split('/')
        if len(p) < 4 or p[0] != 'repos' or not p[1] or not p[2]:
            return 'other'
        rest = p[3:]
        if rest == ['issues']:
            return 'issues'
        if len(rest) == 2 and rest[0] == 'issues' and re.fullmatch(r'[0-9]+', rest[1]):
            return 'issue'
        if len(rest) == 3 and rest[0] == 'issues':
            if re.fullmatch(r'[0-9]+', rest[1]) and rest[2] == 'comments':
                return 'issue_comments'
            if rest[1] == 'comments' and re.fullmatch(r'[0-9]+', rest[2]):
                return 'issue_comment'
        if len(rest) >= 2 and rest[0] == 'contents' and all(rest[1:]):
            return 'repository_contents'
    except Exception:
        pass
    return 'other'


@dataclass(frozen=True)
class UsageRecord:
    version: int
    at: str
    identity: str | None
    command: str
    method: str
    path_class: str
    status: int | None
    conditional: bool
    ratelimit_used: int | None = None
    # #701 C-R20: why a read request went out and what its answer showed, and
    # the read it belongs to; both are absent outside a marked read.
    read_mode: str | None = None
    run: str | None = None

    def fields(self):
        result = asdict(self)
        for optional in ('ratelimit_used', 'read_mode', 'run'):
            if result[optional] is None:
                del result[optional]
        return result


def _labelled(record: UsageRecord, label: reqmeta.Label) -> UsageRecord:
    """The same record with the read label's mode and run (C-R20), each only when it is a known value."""
    mode = label.mode if label.mode in reqmeta.MODES else None
    run = label.run if mode is not None and isinstance(label.run, str) and re.fullmatch(reqmeta.RUN_PATTERN, label.run) else None
    return replace(record, read_mode=mode, run=run)


class UsageLog(Protocol):
    def append(self, record: UsageRecord) -> None: ...


class NullUsageLog:
    def append(self, record):
        pass


class UsageTransport:
    def __init__(self, inner: HttpTransport, *, log: UsageLog, identity=None, command='unknown', clock=None):
        self.inner, self.log, self.identity, self.command = inner, log, identity, command
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def request(self, method, url, headers=None, body=None, timeout=None):
        response = None
        try:
            response = self.inner.request(method, url, headers=headers, body=body, timeout=timeout)
            return response
        finally:
            try:
                at = self.clock().astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')
                status = response.status if response is not None and type(response.status) is int and 100 <= response.status <= 599 else None
                used = None
                if response is not None:
                    raw = next((v for k, v in response.headers.items() if k.lower() == 'x-ratelimit-used'), None)
                    if isinstance(raw, str) and re.fullmatch(r'[0-9]+', raw) and len(raw.lstrip('0')) <= 19:
                        number = int(raw.lstrip('0') or '0')
                        if number <= 2**63 - 1:
                            used = number
                record = UsageRecord(1, at, _identity(self.identity), self.command if self.command in COMMANDS else 'unknown',
                                     method if method in METHODS else 'OTHER', path_class(url), status,
                                     any(k.lower() == 'if-none-match' for k in (headers or {})), used)
                label = reqmeta.current()
                if label is None:
                    self.log.append(record)
                else:
                    # C-R20: a delivery or a seed is only known from the answer, so the
                    # record is written when the read's block ends, with its final mode.
                    label.settle(lambda: self.log.append(_labelled(record, label)))
            except Exception:
                pass


class FileUsageLog:
    def __init__(self, state_dir, *, max_bytes=4 * 1024 * 1024, max_line=MAX_LINE):
        self.directory = Path(state_dir) / 'usage'
        self.max_bytes, self.max_line = max_bytes, max_line

    @staticmethod
    def _open(path, flags):
        fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid():
                raise OSError('unsafe file')
            os.fchmod(fd, 0o600)
            return fd
        except BaseException:
            os.close(fd)
            raise

    def append(self, record):
        try:
            line = (json.dumps(record.fields(), ensure_ascii=True, separators=(',', ':')) + '\n').encode()
            if len(line) > self.max_line or len(line) > self.max_bytes:
                return
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            if self.directory.is_symlink() or not self.directory.is_dir() or self.directory.stat().st_uid != os.geteuid():
                return
            os.chmod(self.directory, 0o700)
            lock = self._open(self.directory / 'requests.lock', os.O_CREAT | os.O_RDWR)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._append_locked(line)
            finally:
                os.close(lock)
        except Exception:
            pass

    def _append_locked(self, line):
        current, previous = self.directory / 'requests.jsonl', self.directory / 'requests.jsonl.1'
        # Validate the previous generation even when no rotation is needed.
        if os.path.lexists(previous):
            old = self._open(previous, os.O_RDWR)
            try:
                if os.fstat(old).st_size > self.max_bytes:
                    os.ftruncate(old, 0)
            finally:
                os.close(old)
        fd = self._open(current, os.O_CREAT | os.O_RDWR | os.O_APPEND)
        try:
            size = os.fstat(fd).st_size
            if size > self.max_bytes:
                os.ftruncate(fd, 0)
                size = 0
            if size:
                os.lseek(fd, max(0, size - self.max_line), os.SEEK_SET)
                tail = os.read(fd, min(size, self.max_line))
                if not tail.endswith(b'\n'):
                    boundary = tail.rfind(b'\n')
                    size = max(0, size - len(tail) + boundary + 1) if boundary >= 0 else 0
                    os.ftruncate(fd, size)
            if size + len(line) > self.max_bytes:
                os.close(fd)
                fd = -1
                os.replace(current, previous)
                fd = self._open(current, os.O_CREAT | os.O_RDWR | os.O_APPEND)
                size = 0
            try:
                if os.write(fd, line) != len(line):
                    os.ftruncate(fd, size)
            except Exception:
                try:
                    os.ftruncate(fd, size)
                except Exception:
                    pass
                raise
        finally:
            if fd >= 0:
                os.close(fd)
