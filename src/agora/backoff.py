"""Rate-limit back-off state for one state directory (#744 PR-C0).

A leaf module: the standard library and nothing else of ours. It answers「may we call Drive now,
and when is the next time」and records what happened. It does not know rclone or `StoreError`,
decides no exit code and prints nothing - `store.Drive._run` asks it before a call and tells it
after one, and turns a `Hold` into `store.RateLimited`.

The record is one file, `<state>/rate-state.json`, written under `<state>/rate-state.lock` and
read without a lock (the write is an atomic replace). It is advisory: a record that is missing,
broken, from another OAuth client or too far in the future blocks nothing, and deleting the file
resets it. It only covers this state directory; it makes no claim about other machines.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import random
import re
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

STATE_FILE = "rate-state.json"
LOCK_FILE = "rate-state.lock"

BASE_ENV = "AGORA_BACKOFF_BASE_SECONDS"
CAP_ENV = "AGORA_BACKOFF_MAX_SECONDS"
RETRIES_ENV = "AGORA_RCLONE_RETRIES"
LOW_LEVEL_RETRIES_ENV = "AGORA_RCLONE_LOW_LEVEL_RETRIES"
ENV_NAMES = (BASE_ENV, CAP_ENV, RETRIES_ENV, LOW_LEVEL_RETRIES_ENV)

DEFAULT_BASE = 5.0
DEFAULT_CAP = 300.0
MAX_BASE = 3600.0
MAX_CAP = 86400.0
HARD_MAX_WINDOW_S = 1.5 * MAX_CAP   # the longest window any legal cap can write; the reader's own cap plays no part (C-27)
MAX_RETRIES = 10
MAX_LOW_LEVEL_RETRIES = 20

STATE_MAX_BYTES = 64 * 1024
MAX_CONSECUTIVE = 10000       # a bigger count is a broken record, not a long streak (C-28)
LAST_AT_SLACK = 60.0          # a `last_at` further ahead than this is not from a clock we can trust (C-27)
LOCK_WAIT = 1.0               # the write is best effort: give up after this long (C-27)
LOCK_POLL = 0.2


@dataclass(frozen=True)
class BackoffConfig:
    base: float = DEFAULT_BASE
    cap: float = DEFAULT_CAP


_warned: set[str] = set()      # a bad setting is said once per process, not once per call


def _warn_once(name: str, what: str, prefix: str = "的值不合法，") -> None:
    if name in _warned:
        return
    _warned.add(name)
    print(f"[agora] {name} {prefix}{what}", file=sys.stderr)


def _number(name: str, low_open: float, high: float) -> float | None:
    """The variable as a finite number in (low_open, high], or None (unset, or bad and said so)."""
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or not low_open < value <= high:
        _warn_once(name, "改用預設")
        return None
    return value


def _cap_from_env() -> float:
    """The cap variable; a value above `MAX_CAP` is said once and held at `MAX_CAP`, not thrown away."""
    raw = os.environ.get(CAP_ENV)
    try:
        value = float(raw) if raw else math.nan
    except ValueError:
        value = math.nan
    if math.isfinite(value) and value > MAX_CAP:
        _warn_once(CAP_ENV, "改用上限", f"超過上限 {int(MAX_CAP)}，")
        return MAX_CAP
    return _number(CAP_ENV, 0.0, MAX_CAP) or DEFAULT_CAP


def config_from_env() -> BackoffConfig:
    """C0 is lenient everywhere: a bad value means the default, plus one line per process."""
    base = _number(BASE_ENV, 0.0, MAX_BASE) or DEFAULT_BASE
    cap = _cap_from_env()
    if cap < base:
        _warn_once(CAP_ENV, "改用預設")
        base, cap = DEFAULT_BASE, DEFAULT_CAP
    return BackoffConfig(base=base, cap=cap)


def rclone_retry_flags() -> list[str]:
    """`--retries`/`--low-level-retries` only for the variables that are set to a good value (C-31).

    Neither set: an empty list, so rclone's argv is what it always was. A bad value counts as unset
    (one line per process); nothing here exits.
    """
    flags: list[str] = []
    for name, flag, high in ((RETRIES_ENV, "--retries", MAX_RETRIES),
                             (LOW_LEVEL_RETRIES_ENV, "--low-level-retries", MAX_LOW_LEVEL_RETRIES)):
        raw = os.environ.get(name)
        if raw is None or raw == "":
            continue
        try:
            count = int(raw)
        except ValueError:
            count = 0
        if not 1 <= count <= high:
            _warn_once(name, "當作未設")
            continue
        flags += [flag, str(count)]
    return flags


def utc_stamp(t: float) -> str:
    """The second a window ends, rounded up, as `YYYY-MM-DDTHH:MM:SSZ`: the one formatter of every printed time (C-68)."""
    return datetime.fromtimestamp(math.ceil(t), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class Hold:
    """The answer to「may we call now」when it is no."""
    next_retry_at: float
    retry_after: int
    consecutive: int
    scope: str


@dataclass(frozen=True)
class StateView:
    """What `rate-state.json` says, once its shape is right. Validity against a clock is `Backoff`'s."""
    scope: str
    next_retry_at: float
    consecutive: int
    last_at: float
    last_hint_seconds: float | None
    cap: float | None = None           # the cap of the process that wrote it; None for a C0 record (C-63)


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def read_state(state_dir: Path) -> StateView | None:
    """The record, read without a lock, or None for anything that is not a well-formed one.

    Never repairs, deletes or rewrites: a record that cannot be used is just no record (C-27).
    """
    try:
        with open(state_dir / STATE_FILE, "rb") as f:
            raw = f.read(STATE_MAX_BYTES + 1)
    except OSError:
        return None
    if len(raw) > STATE_MAX_BYTES:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or data.get("v") != 1 or isinstance(data.get("v"), bool):
        return None
    scope, nxt, count, last = (data.get(k) for k in ("scope", "next_retry_at", "consecutive", "last_at"))
    hint = data.get("last_hint_seconds")
    if not isinstance(scope, str) or not _is_number(nxt) or not _is_number(last):
        return None
    if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= MAX_CONSECUTIVE:
        return None
    if hint is not None and not _is_number(hint):
        return None
    cap = data.get("cap")
    if "cap" in data and (not _is_number(cap) or not 0 < cap <= MAX_CAP):       # C-63: present but wrong voids it all
        return None
    return StateView(scope=scope, next_retry_at=float(nxt), consecutive=count, last_at=float(last),
                     last_hint_seconds=None if hint is None else float(hint), cap=None if cap is None else float(cap))


def scope_key(conf_path: Path) -> str:
    """Eight hex digits naming the OAuth client in `rclone.conf`, or "default" (C-27).

    Reads only the `client_id` line of the `[gdrive]` section and hashes it; the secret, the token
    and the id itself are never kept or printed.
    """
    try:
        with open(conf_path, encoding="utf-8", errors="replace") as conf:      # line by line, stopping at the id (C-68)
            in_section = False
            for line in conf:
                stripped = line.strip()
                if stripped.startswith("[") and stripped.endswith("]"):
                    in_section = stripped == "[gdrive]"
                elif in_section:
                    key, sep, value = stripped.partition("=")
                    if sep and key.strip() == "client_id" and value.strip():
                        return hashlib.sha256(value.strip().encode("utf-8")).hexdigest()[:8]
    except OSError:
        pass
    return "default"


_HINT = (re.compile(r"retry-after:\s*(\d+(?:\.\d+)?)", re.IGNORECASE),
         re.compile(r"sleeping for\s*(\d+(?:\.\d+)?)\s*s", re.IGNORECASE),
         re.compile(r"retrying in\s*(\d+(?:\.\d+)?)\s*s", re.IGNORECASE))


def parse_hint(stderr_tail: str) -> float | None:
    """Seconds rclone or Drive asked us to wait, from the first hint line found; None if there is none.

    Unverified against a real rclone: the shapes are `Retry-After: <s>` and rclone's own
    `Sleeping for <s>s` / `retrying in <s>s`. A line that does not match is no hint, and the
    failure is recorded all the same.
    """
    found = [(m.start(), float(m.group(1))) for pattern in _HINT for m in [pattern.search(stderr_tail)] if m]
    return min(found)[1] if found else None


class Backoff:
    """The gate and the record for one state directory. Every method is safe to call at any time:
    none of them raises because the state directory is missing, unwritable or full of junk."""

    def __init__(self, state_dir: Path, scope: str | Callable[[], str], config: BackoffConfig | Callable[[], BackoffConfig]
                 | None = None, *, wall: Callable[[], float] = time.time,
                 rng: Callable[[], float] = random.random) -> None:
        self.state_dir = state_dir
        # C-68: both are kept as callables of one fixed type and called the first time they are needed
        self._scope_of: Callable[[], str] = scope if callable(scope) else (lambda: scope)
        self._config_of: Callable[[], BackoffConfig] = (config_from_env if config is None else
                                                        config if callable(config) else (lambda: config))
        self._scope_value: str | None = None
        self._config_value: BackoffConfig | None = None
        self.wall = wall
        self.rng = rng

    @property
    def scope(self) -> str:
        if self._scope_value is None:
            self._scope_value = self._scope_of()
        return self._scope_value

    @property
    def config(self) -> BackoffConfig:
        if self._config_value is None:
            self._config_value = self._config_of()
        return self._config_value

    def _valid(self, view: StateView | None, now: float) -> StateView | None:
        """The record if it may block now: right client, and not from the future (C-27).

        "The future" is a fixed bound, not this process's cap: a writer with a bigger cap than ours
        still blocks us.
        """
        if view is None or view.scope != self.scope:
            return None
        if view.next_retry_at > now + HARD_MAX_WINDOW_S or view.last_at > now + LAST_AT_SLACK:
            return None
        return view

    def check(self) -> Hold | None:
        """None: go ahead. A `Hold`: a call made now would only be limited again. A pure read."""
        view = read_state(self.state_dir)
        if view is None:                 # the common case reads nothing else, not even the config
            return None
        now = self.wall()
        view = self._valid(view, now)
        if view is None or now >= view.next_retry_at:
            return None
        return Hold(next_retry_at=view.next_retry_at, retry_after=max(0, math.ceil(view.next_retry_at - now)),
                    consecutive=view.consecutive, scope=view.scope)

    def failed(self, *, started_at: float, hint_seconds: float | None) -> Hold:
        """Record one rate limit and say when to try again. Always returns; the write is best effort."""
        now = self.wall()
        cfg = self.config
        hint = hint_seconds if hint_seconds is not None and math.isfinite(hint_seconds) and hint_seconds >= 0 else None
        with _locked(self.state_dir, create=True) as held:
            current = self._valid(read_state(self.state_dir), now)
            if current is None or current.last_at < now - 2 * (cfg.cap if current.cap is None else current.cap):
                count = 1                                   # no record, or an old wave: start again
            elif current.last_at >= started_at:
                count = current.consecutive                  # someone recorded it after we started: same wave
            else:
                count = current.consecutive + 1
            count = min(count, MAX_CONSECUTIVE)
            delay = min(cfg.cap, max(hint or 0.0, cfg.base * 2 ** min(count - 1, 20)))
            nxt = now + delay * (1 + 0.5 * self.rng())
            if current is not None:
                nxt = max(nxt, current.next_retry_at)      # only ever later
            record = {"v": 1, "scope": self.scope, "next_retry_at": nxt, "consecutive": count,
                      "last_at": now, "last_hint_seconds": hint, "cap": cfg.cap}
            if held:
                _write(self.state_dir, record)
        return Hold(next_retry_at=nxt, retry_after=max(0, math.ceil(nxt - now)), consecutive=count, scope=self.scope)

    def succeeded(self, *, started_at: float) -> None:
        """A call that started after the window ended and worked: forget the record (C-28, C-62).

        The usual case - no record - reads without a lock and creates nothing in the state directory.
        """
        view = self._valid(read_state(self.state_dir), self.wall())
        if view is None or started_at < view.next_retry_at or view.last_at >= started_at:
            return
        with _locked(self.state_dir, create=False) as held:
            if not held:
                return                                       # the record stays for the next call
            again = self._valid(read_state(self.state_dir), self.wall())
            if again is not None and started_at >= again.next_retry_at and again.last_at < started_at:
                try:
                    (self.state_dir / STATE_FILE).unlink()
                except OSError:
                    pass


class _locked:
    """`rate-state.lock` for at most a second. `held` says whether we got it; without it the caller
    carries on without writing."""

    def __init__(self, state_dir: Path, *, create: bool) -> None:
        self.state_dir = state_dir
        self.create = create
        self.file = None

    def __enter__(self) -> bool:
        try:
            if self.create:
                self.state_dir.mkdir(parents=True, exist_ok=True)
            self.file = open(self.state_dir / LOCK_FILE, "a+b")
        except OSError:
            self.file = None
            return False
        give_up = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except OSError:
                if time.monotonic() >= give_up:
                    self.file.close()
                    self.file = None
                    return False
                time.sleep(LOCK_POLL)

    def __exit__(self, *exc) -> None:
        if self.file is not None:
            self.file.close()            # closing is what lets the flock go


def _write(state_dir: Path, record: dict) -> None:
    """Temp file in the same directory, then `os.replace`: a reader sees the old file or the new one."""
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=STATE_FILE + ".", dir=state_dir)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(record, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, state_dir / STATE_FILE)
        tmp = None
    except OSError:
        pass
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
