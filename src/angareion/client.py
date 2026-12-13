"""Library layer (D2/D4/v5): `wait` polls the backend's `check`; `read` moves the cursor.

"To me" spans every channel in the config file; each channel is a separate
backend entity with its own arrival positions, so each keeps its own cursor
entry (`to:<agent name>:<channel>`). "@ me" (`Target(mentioned=)`) spans them
too, with entries of its own (`mention:<agent name>:<channel>`). A channel
target uses one entry (`channel:<name>`).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import time
import threading
from datetime import datetime, timezone
from typing import Any, Callable, NamedTuple

from angareion.backend import BackendRef, ChannelBackend, Cursor, Entity, EntityResolver, ETagCache, MemoryETagCache, ReadValidator, Target
from angareion.config import first_read_window
from angareion.messages import Message, received_at_key
from angareion.rollover import PageWriter
from angareion.state import CursorStore, channel_cursor_key, mention_cursor_key, recipient_cursor_key

POLL_INTERVAL_SECONDS = 15.0
# wait bounds each check's network budget to [5s, 30s]: slow networks still get
# a fair try, and a half-open connection never hangs a poll much past its time.
CHECK_TIMEOUT_FLOOR_SECONDS = 5.0
CHECK_TIMEOUT_CAP_SECONDS = 30.0
# "To me" and "@ me" span every channel, so a read is one independent entity
# request per channel (#417). They run concurrently; the cap keeps a burst
# well under GitHub's secondary-rate-limit guidance ("no more than 100
# concurrent requests") while still collapsing 15 channels into a couple of
# round trips. The per-entity reads are read-only and the transport opens a
# fresh connection per request, so sharing them across threads is safe.
READ_CONCURRENCY = 8


def _conditional(enabled: bool) -> dict[str, Any]:
    """The `conditional` keyword, passed only when it is on: backends without it keep their signature (#701)."""
    return {"conditional": True} if enabled else {}


class ReadBatch(NamedTuple):
    """New messages plus `commit()`, which moves the local cursor.

    Reading and committing are two steps so the caller can print the messages
    first: if stdout breaks, the cursor stays where it was (L2) and the next
    read yields the messages again.
    """

    messages: list[Message]
    commit: Callable[[], None]
    # Skipped older pages (design 542 C-22), by channel name; the caller prints them.
    warnings: tuple[str, ...] = ()


class Angareion:
    """The five interfaces over a backend, with the local cursors for read/wait."""

    def __init__(
        self,
        backend: ChannelBackend,
        cursors: CursorStore,
        store: EntityResolver,
        identity: str,
        writer: PageWriter | None = None,
        read_validators: ETagCache | None = None,
        wall_clock: Callable[[], datetime] | None = None,
        window_notice: Callable[[str], None] | None = None,
    ):
        self.backend = backend
        self.cursors = cursors
        self.store = store
        self.identity = identity
        self.writer = writer
        # #701: where a committed read's validators are confirmed (the same cache the backend reads).
        self.read_validators = read_validators
        self.wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self.window_notice = window_notice

    def _commit(self, changes: dict[str, tuple[Cursor, Cursor]], validators: dict[str, tuple[ReadValidator, ...]]) -> None:
        """Move the cursors under the identity lock, then confirm the validators of the keys that moved (#701 C-R5, C-R13).

        Nothing is confirmed when the lock is not held or a cursor was moved by someone else.
        """
        if not changes:
            return
        accepted = self.cursors.commit_checked(changes)
        if self.read_validators is None:
            return
        for key in accepted:
            for validator in validators.get(key, ()):
                self.read_validators.put(validator.key, validator.record)

    def write(self, entity: Entity, message: Message) -> str:
        """Post one message to the page the channel's state calls for (design 542 §1.3); `send` and `decision` use it."""
        if self.writer is None:
            return self.backend.send(entity, message)
        return self.writer.write(entity, message)

    def send(self, channel: str, message: Message) -> str:
        return self.write(self.store.entity_for(channel), message)

    def create_channel(self, name: str, backend: BackendRef) -> int:
        """Step 1 of `channel create`: open the backend entity; returns its number."""
        return self.backend.create_channel(name, backend)

    def verify_channel(self, name: str, backend: BackendRef, entity: int) -> bool:
        """Step 2's check: the entity exists and its title is exactly the channel name."""
        return self.backend.verify_channel(name, backend, entity)

    def close_channel(self, entity: Entity) -> None:
        """`channel delete` step 2: close the entity without deleting it."""
        self.backend.close_channel(entity)

    def _scope(self, target: Target, entity: Entity) -> tuple[str, dict[str, Any]]:
        """For a "to me" or "@ me" target in one channel: its cursor key and the backend filter."""
        if target.mentioned is not None:
            return mention_cursor_key(target.mentioned, entity.channel), {"mentioned": target.mentioned}
        return recipient_cursor_key(self.identity, entity.channel), {"recipient": self.identity}

    def check(self, target: Target, *, timeout: float | None = None) -> bool:
        """Whether the backend has anything new for the target right now.

        Uses the local cursors but never writes them (the spec: waiting must
        not move the cursor). The backend keeps the conditional-request state
        (the CLI wires the file-backed cache, so it can outlive this process).
        `timeout` is an optional budget for the backend's own network requests.
        """
        if target.channel is not None:
            entity = self.store.entity_for(target.channel)
            cursor = self.cursors.cursor(channel_cursor_key(entity.channel))
            return self.backend.check(entity, cursor, timeout=timeout)

        for entity in self.store.entities():
            key, scope = self._scope(target, entity)
            if self.backend.check(entity, self.cursors.cursor(key), timeout=timeout, **scope):
                return True
        return False

    def wait(
        self,
        target: Target,
        timeout: float | None,
        *,
        poll_interval: float = POLL_INTERVAL_SECONDS,
        sleeper: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> bool:
        """Block until the target has a new message; True, or False on timeout.

        `timeout=0` checks once and returns (non-blocking), with the backend's
        own default request timeout. A positive timeout waits at most that
        many seconds, polling every `poll_interval` seconds; `None` waits
        forever. Each check's network budget is min(30s, max(5s, remaining)),
        so a hung request fails after at most 30 seconds and a short remaining
        time still gets a fair 5 seconds.
        """
        snapshot = self.cursors._load()
        if target.channel is not None:
            entity = self.store.entity_for(target.channel)
            jobs = [(channel_cursor_key(entity.channel), entity, {})]
        else:
            jobs = [(key, entity, scope) for entity in self.store.entities()
                    for key, scope in [self._scope(target, entity)]]
        window = first_read_window(self.wall_clock()) if any(key not in snapshot for key, _, _ in jobs) else None
        memory_cache = MemoryETagCache()
        scan: dict[str, str] = {}
        notified = False

        def poll(budget: float | None = None) -> bool:
            nonlocal notified
            if window is None:
                return self.check(target, timeout=budget)
            for key, entity, scope in jobs:
                cursor = self.cursors.cursor(key) if key in snapshot else Cursor()
                options = dict(scope)
                if key not in snapshot and window is not None:
                    if not notified and self.window_notice is not None:
                        self.window_notice(window)
                        notified = True
                    options.update(window=window, window_cache=memory_cache, window_scan=scan)
                if self.backend.check(entity, cursor, timeout=budget, **options):
                    return True
            return False

        if timeout is not None and timeout <= 0:
            return poll()
        deadline = None if timeout is None else clock() + timeout
        while True:
            budget = None
            if deadline is not None:
                budget = min(CHECK_TIMEOUT_CAP_SECONDS, max(CHECK_TIMEOUT_FLOOR_SECONDS, deadline - clock()))
            if poll(budget):
                return True
            if deadline is None:
                sleeper(poll_interval)
                continue
            remaining = deadline - clock()
            if remaining <= 0:
                return False
            sleeper(min(poll_interval, remaining))

    def read(self, target: Target, since: str | None = None) -> ReadBatch:
        """Read new messages (oldest first) and return them with a commit.

        Without `since`, starts after the local cursor; `commit()` advances it.
        With `since`, reads after that timestamp and `commit()` does nothing.

        A "to me" read with no "to me" cursor at all (a new identity that has
        never read its inbox) is marked `new_recipient` for every channel: the
        backend then reads messages addressed to me within the first-read window,
        but a plain broadcast only from the backend's current time (#224). The
        first read records an entry for every channel, so later broadcasts arrive
        as usual. `--channel` and "@ me" use the window without that restriction.

        The caller must call `commit()` — and only after the messages have
        actually been delivered (printed and flushed) — so a broken stdout
        does not lose them.
        """
        use_local_cursor = since is None
        snapshot = self.cursors._load() if use_local_cursor else {}
        if target.channel is not None:
            entity = self.store.entity_for(target.channel)
            targets = [(channel_cursor_key(entity.channel), entity, {})]
        else:
            targets = [(key, entity, scope) for entity in self.store.entities()
                       for key, scope in [self._scope(target, entity)]]
        first_to_me_read = (use_local_cursor and target.recipient is not None
                            and not any(key.startswith("to:") for key in snapshot))
        needs_window = use_local_cursor and any(key not in snapshot for key, _, _ in targets)
        window = first_read_window(self.wall_clock()) if needs_window else None
        jobs: list[tuple[str, Entity, Cursor, dict[str, Any]]] = []
        warned: list[tuple[str, tuple[str, ...]]] = []
        messages: list[Message] = []
        updates: dict[str, Cursor] = {}
        validators: dict[str, tuple[ReadValidator, ...]] = {}
        for key, entity, scope in targets:
            cursor = snapshot.get(key, Cursor()) if use_local_cursor else Cursor(at=since)
            scope = dict(scope)
            if first_to_me_read:
                scope["new_recipient"] = True
            first = use_local_cursor and key not in snapshot
            if first:
                scope["first_read"] = True
                if window is not None:
                    scope["window"] = window
            elif use_local_cursor and cursor.position is None and cursor.at is not None:
                scope["explicit_since"] = False
            scope.update(_conditional(use_local_cursor and not first_to_me_read and not (first and window is not None)))
            jobs.append((key, entity, cursor, scope))
        notice_lock = threading.Lock()
        notified = False
        starts: dict[str, Cursor] = {key: cursor for key, _, cursor, _ in jobs}

        # The entity reads do not depend on one another, so fetch them
        # concurrently (#417). Results are consumed in submission order, which
        # keeps the error picked out the same as a sequential read and the
        # final sort below independent of completion order.
        def read_job(job: tuple[str, Entity, Cursor, dict[str, Any]]) -> tuple[str, Entity, Any]:
            nonlocal notified
            key, entity, cursor, scope = job
            if "window" in scope and self.window_notice is not None:
                with notice_lock:
                    if not notified:
                        self.window_notice(scope["window"])
                        notified = True
            return key, entity, self.backend.read(entity, cursor, **scope)

        if len(jobs) <= 1:
            results = [read_job(job) for job in jobs]
        else:
            with ThreadPoolExecutor(
                max_workers=min(READ_CONCURRENCY, len(jobs)),
                thread_name_prefix="angareion-read",
            ) as pool:
                results = list(pool.map(read_job, jobs))

        for key, entity, result in results:
            messages.extend(result.messages)
            if use_local_cursor:
                updates[key] = result.cursor
                validators[key] = result.validators
            if result.warnings:
                warned.append((entity.channel, result.warnings))

        # Oldest first across channels: by the backend time (as an instant, #510), then channel/name.
        if target.channel is None:
            messages.sort(key=lambda m: (received_at_key(getattr(m, "received_at", None)), m.channel, m.id))

        def commit_recipient() -> None:
            self._commit({key: (starts[key], cursor) for key, cursor in updates.items()}, validators)

        warnings = tuple(text for _, texts in sorted(warned, key=lambda item: item[0]) for text in texts)
        return ReadBatch(messages, commit_recipient, warnings)
