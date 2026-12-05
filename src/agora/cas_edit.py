"""Compare-and-set tags edit (#684): expectations, the per-session write lock, monotone updated_at.

The lock is what makes `agora edit` and `continue`'s write-back take turns on one session on
this machine (design C-10 2, C-12). Only local work happens while it is held: the network
checks and the raw download come before it, the upload after it (design §1.2 3).
"""

from __future__ import annotations

import errno
import fcntl
import hashlib
import os
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Iterator

import yaml

from agora import header as h
from agora import store
from agora.errors import InputError
from agora.fork_ops import hit_test_hook

LOCK_TIMEOUT_ENV = "AGORA_EDIT_LOCK_TIMEOUT"
DEFAULT_LOCK_TIMEOUT = 10.0
LOCK_POLL_S = 0.02
STAMP = "%Y-%m-%dT%H:%M:%SZ"


class EditLockTimeout(store.StoreError):
    """The per-session write lock stayed held by someone else for the whole wait (C-10 2)."""


class CasConflictError(Exception):
    """An expectation did not hold: nothing is written (C-10 4, exit 6)."""

    def __init__(self, agora_id: str, reason: str):
        super().__init__(reason)
        self.agora_id = agora_id
        self.reason = reason


def lock_timeout() -> float:
    """Seconds to wait for the write lock: `AGORA_EDIT_LOCK_TIMEOUT`, default 10 (0 = try once)."""
    raw = os.environ.get(LOCK_TIMEOUT_ENV, "").strip()
    if not raw:
        return DEFAULT_LOCK_TIMEOUT
    try:
        return max(float(raw), 0.0)
    except ValueError:
        raise InputError(f"{LOCK_TIMEOUT_ENV} 要是秒數（數字），現在是 {raw!r}") from None


@contextmanager
def session_write_lock(paths: store.Paths, ulid: str, *, timeout: float | None = None) -> Iterator[None]:
    """Hold `edit-locks/<ulid>.lock` exclusively: one fixed inode, flock with a bounded wait."""
    budget = lock_timeout() if timeout is None else timeout
    lock_dir = paths.state / "edit-locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock = open(lock_dir / f"{ulid}.lock", "a+", encoding="utf-8")
    try:
        deadline = time.monotonic() + budget
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as e:
                if e.errno not in (errno.EAGAIN, errno.EWOULDBLOCK):
                    raise store.StoreError(f"寫入鎖失敗（errno {e.errno}）：{e}") from e
                if time.monotonic() >= deadline:
                    raise EditLockTimeout(
                        f"agora:{ulid} 的寫入鎖被別的寫入占住超過 {budget:g} 秒，這次沒有寫入") from None
                time.sleep(LOCK_POLL_S)
        hit_test_hook("edit_lock_held")
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
    finally:
        lock.close()


def parse_expect_tags(text: str) -> list[str]:
    """`--expect-tags`: a YAML or JSON list of strings (C-9)."""
    try:
        value = yaml.safe_load(text)
    except yaml.YAMLError:
        value = None
    if not isinstance(value, list) or not all(isinstance(t, str) for t in value):
        raise InputError("--expect-tags 要是字串的列表（YAML 或 JSON，例如 '[\"role:coder\"]'）")
    return list(value)


def normalize_tags(value: object) -> list[str]:
    """The tags as `header.LIST_KEYS` reads them: none is [], one string is [it] (C-10 4)."""
    if value is None:
        return []
    if isinstance(value, list):
        return list(value)
    return [value]


def read_latest(paths: store.Paths, ulid: str) -> tuple[dict, str | None] | None:
    """The newest local header of the session: outbox first (not remembered yet), then mirror.

    With no session.md here it is the index's header and the body is None - enough for a
    write-back that brings its own body, not for an edit that has to keep the old one (C-10 3).
    None when nothing local knows the session at all.
    """
    for path in (paths.outbox / ulid / "session.md", paths.mirror / ulid / "session.md"):
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        return h.split_document(text)
    indexed = store.Index(paths).header(ulid)
    return None if indexed is None else (indexed, None)


def local_raw(paths: store.Paths, ulid: str, raw_meta: dict) -> bytes | None:
    """The raw a header names, from outbox or mirror, only if md5 and size agree (no download)."""
    name = store.raw_name(raw_meta)
    for folder in (paths.outbox / ulid, paths.mirror / ulid):
        try:
            data = (folder / name).read_bytes()
        except (FileNotFoundError, OSError):
            continue
        if hashlib.md5(data).hexdigest() == raw_meta.get("md5") and len(data) == raw_meta.get("size"):
            return data
    return None


def next_updated_at(old: object, now: str) -> str:
    """Monotone `updated_at` for a CAS edit (C-11): the clock if it is later, else old + 1 second."""
    try:
        previous = datetime.strptime(old, STAMP) if isinstance(old, str) else None
        current = datetime.strptime(now, STAMP)
    except ValueError:
        return now
    if previous is None or current > previous:
        return now
    return (previous + timedelta(seconds=1)).strftime(STAMP)


def check_expect(agora_id: str, hdr: dict, expect_tags: list[str] | None,
                 expect_updated_at: str | None) -> None:
    """Raise CasConflictError unless every given expectation holds on the current header (C-10 4)."""
    if expect_tags is not None:
        current = normalize_tags(hdr.get("tags"))
        if current != expect_tags:
            raise CasConflictError(agora_id, f"tags 不符：期望 {expect_tags}，目前 {current}")
    if expect_updated_at is not None:
        current_at = h.agora_of(hdr).get("updated_at")
        if current_at != expect_updated_at:
            raise CasConflictError(agora_id, f"updated_at 不符：期望 {expect_updated_at}，目前 {current_at}")


def raw_under_lock(paths: store.Paths, ulid: str, current: dict, old: dict,
                    prefetched: bytes | None) -> bytes | None:
    """The raw the locked write carries: the prefetched one while the header still names it."""
    meta = h.agora_of(current).get("raw")
    if not meta:
        return None
    if meta == h.agora_of(old).get("raw") and prefetched is not None:
        return prefetched
    raw = local_raw(paths, ulid, meta)
    if raw is None:
        raise store.StoreError(f"agora:{ulid} 的 raw 在這次寫入前換了，本機又讀不到，沒有寫入；請重跑")
    return raw
