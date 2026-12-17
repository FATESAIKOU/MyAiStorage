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
import secrets
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, Literal, Mapping

Kind = Literal["read", "write"]

STATE_FILE = "rate-state.json"
LOCK_FILE = "rate-state.lock"
INTENT_DIR = "read-intent.d"

BASE_ENV = "AGORA_BACKOFF_BASE_SECONDS"
CAP_ENV = "AGORA_BACKOFF_MAX_SECONDS"
YIELD_ENV = "AGORA_UPLOAD_YIELD_SECONDS"
RETRIES_ENV = "AGORA_RCLONE_RETRIES"
LOW_LEVEL_RETRIES_ENV = "AGORA_RCLONE_LOW_LEVEL_RETRIES"
ENV_NAMES = (BASE_ENV, CAP_ENV, YIELD_ENV, RETRIES_ENV, LOW_LEVEL_RETRIES_ENV)

DEFAULT_BASE = 5.0
DEFAULT_CAP = 300.0
DEFAULT_YIELD = 5.0
MAX_BASE = 3600.0
MAX_CAP = 86400.0
MAX_YIELD = 60.0
HARD_MAX_WINDOW_S = 1.5 * MAX_CAP   # the longest window any legal cap can write; the reader's own cap plays no part (C-27)
MAX_RETRIES = 10
MAX_LOW_LEVEL_RETRIES = 20

STATE_MAX_BYTES = 64 * 1024
MAX_CONSECUTIVE = 10000       # a bigger count is a broken record, not a long streak (C-28)
LAST_AT_SLACK = 60.0          # a `last_at` further ahead than this is not from a clock we can trust (C-27)
LOCK_WAIT = 1.0               # the write is best effort: give up after this long (C-27)
LOCK_POLL = 0.2
INTENT_FRESH_S = 120.0        # a read-intent file older than this belongs to a process that is gone (C-36)
YIELD_STEP = 0.5              # the uploader looks again this often while it gives way (C-36)


@dataclass(frozen=True)
class BackoffConfig:
    base: float = DEFAULT_BASE
    cap: float = DEFAULT_CAP
    yield_seconds: float = DEFAULT_YIELD     # how long the detached uploader gives way to a read (C-36)


_own_intents: list[Path] = []     # this process's read-intent files, so a read call can keep them fresh (C-36)
_warned: set[str] = set()      # a bad setting is said once per process, not once per call
_BAD = object()                # "set, and not a legal value"; None is "not set"

_RANGES = {BASE_ENV: f"要是大於 0、不超過 {int(MAX_BASE)} 的數字（秒）",
           CAP_ENV: f"要是大於 0、不超過 {int(MAX_CAP)} 的數字（秒），而且不小於 {BASE_ENV}",
           YIELD_ENV: f"要是 0 到 {int(MAX_YIELD)} 的數字（秒）",
           RETRIES_ENV: f"要是 1 到 {MAX_RETRIES} 的整數",
           LOW_LEVEL_RETRIES_ENV: f"要是 1 到 {MAX_LOW_LEVEL_RETRIES} 的整數"}


def _warn_once(name: str, what: str, prefix: str = "的值不合法，") -> None:
    if name in _warned:
        return
    _warned.add(name)
    print(f"[agora] {name} {prefix}{what}", file=sys.stderr)


def _number(environ: Mapping[str, str], name: str, low: float, high: float, *, low_closed: bool = False):
    """The variable as a finite number in the range: a float, None (unset) or `_BAD`."""
    raw = environ.get(name)
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except ValueError:
        return _BAD
    ok = math.isfinite(value) and (low <= value if low_closed else low < value) and value <= high
    return value if ok else _BAD


def _count(environ: Mapping[str, str], name: str, high: int):
    """A retry count: an int in 1..high, None (unset) or `_BAD`."""
    raw = environ.get(name)
    if raw is None or raw == "":
        return None
    try:
        count = int(raw)
    except ValueError:
        return _BAD
    return count if 1 <= count <= high else _BAD


def _issues(environ: Mapping[str, str]) -> tuple[BackoffConfig, list[tuple[str, str]]]:
    """The one reading of the settings (C-38): the config a lenient reader uses, and what was wrong.

    Each issue is `(variable, why)`, `why` being "range", "over" (a cap above the limit, held at the
    limit) or "order" (a cap below the base). Pure: it prints nothing and raises nothing."""
    issues: list[tuple[str, str]] = []

    def pick(name: str, high: float, default: float, *, low_closed: bool = False) -> float:
        got = _number(environ, name, 0.0, high, low_closed=low_closed)
        if got is _BAD:
            issues.append((name, "range"))
        return default if got is None or got is _BAD else got

    base = pick(BASE_ENV, MAX_BASE, DEFAULT_BASE)
    raw_cap = environ.get(CAP_ENV)
    try:
        over = raw_cap not in (None, "") and math.isfinite(float(raw_cap)) and float(raw_cap) > MAX_CAP
    except ValueError:
        over = False
    if over:
        issues.append((CAP_ENV, "over"))
        cap = MAX_CAP
    else:
        cap = pick(CAP_ENV, MAX_CAP, DEFAULT_CAP)
    wait = pick(YIELD_ENV, MAX_YIELD, DEFAULT_YIELD, low_closed=True)
    if cap < base:
        issues.append((CAP_ENV, "order"))
        base, cap = DEFAULT_BASE, DEFAULT_CAP
    for name, high in ((RETRIES_ENV, MAX_RETRIES), (LOW_LEVEL_RETRIES_ENV, MAX_LOW_LEVEL_RETRIES)):
        if _count(environ, name, high) is _BAD:
            issues.append((name, "range"))
    return BackoffConfig(base=base, cap=cap, yield_seconds=wait), issues


def parse_config(environ: Mapping[str, str]) -> tuple[BackoffConfig, list[str]]:
    """The back-off settings in `environ` and the names of the variables that were not legal (C-38).

    A bad value is replaced by its default (a cap above the limit is held at the limit). Nothing is
    printed or raised, so a caller that only wants the numbers - `agora outbox status` - can use it."""
    cfg, issues = _issues(environ)
    return cfg, list(dict.fromkeys(name for name, _ in issues))


def config_from_env(*, strict: bool = False) -> BackoffConfig:
    """The settings of this process (C-38).

    Lenient (default): a bad value means the default, said once per process on stderr. `strict`: a bad
    value is a `ValueError` naming the variable - for a foreground command, before any IO (the cli
    turns it into exit 1)."""
    cfg, issues = _issues(os.environ)
    if strict:
        validate_env()
        return cfg
    for name, why in issues:
        if name in (BASE_ENV, CAP_ENV, YIELD_ENV):
            if why == "over":
                _warn_once(name, "改用上限", f"超過上限 {int(MAX_CAP)}，")
            else:
                _warn_once(name, "改用預設")
    return cfg


def validate_env(environ: Mapping[str, str] | None = None) -> None:
    """Strict check of every back-off and rclone-retry variable: `ValueError` naming each bad one."""
    _, issues = _issues(os.environ if environ is None else environ)
    if issues:
        raise ValueError("；".join(f"{name} 的值不合法：{_RANGES[name]}" for name in dict.fromkeys(n for n, _ in issues)))


def background_warning(environ: Mapping[str, str] | None = None) -> str | None:
    """The one line the detached uploader writes to upload.log when a setting is bad, else None (C-38).

    The names are marked as said, so the lenient readers that run later stay quiet."""
    _, bad = parse_config(os.environ if environ is None else environ)
    if not bad:
        return None
    _warned.update(bad)
    return f"[agora] 背景退避設定有誤，改用預設：{', '.join(bad)}"


def rclone_retry_flags() -> list[str]:
    """`--retries`/`--low-level-retries` only for the variables that are set to a good value (C-31).

    Neither set: an empty list, so rclone's argv is what it always was. A bad value counts as unset
    (one line per process); nothing here exits - a foreground command has already been refused by
    `validate_env`, and the detached uploader runs on."""
    flags: list[str] = []
    for name, flag, high in ((RETRIES_ENV, "--retries", MAX_RETRIES),
                             (LOW_LEVEL_RETRIES_ENV, "--low-level-retries", MAX_LOW_LEVEL_RETRIES)):
        count = _count(os.environ, name, high)
        if count is _BAD:
            _warn_once(name, "當作未設")
        elif count is not None:
            flags += [flag, str(count)]
    return flags


def utc_stamp(t: float) -> str:
    """The second a window ends, rounded up, as `YYYY-MM-DDTHH:MM:SSZ`: the one formatter of every printed time (C-68)."""
    return datetime.fromtimestamp(math.ceil(t), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class Hold:
    """The answer to「may we call now」when it is no."""
    next_retry_at: float                     # when a read may go again
    retry_after: int                         # seconds to the timer of the kind that was asked, rounded up
    consecutive: int
    scope: str
    write_not_before: float | None = None    # when a write may; None: the same moment as a read (C-71)
    kind: Kind = "read"                      # C-75: the kind of the call that was stopped

    def at(self, kind: Kind) -> float:
        """The moment a call of `kind` may go again - the one rule for which timer to show (C-75)."""
        return self.write_not_before if kind == "write" and self.write_not_before is not None else self.next_retry_at

    @property
    def until(self) -> float:
        """What the caller that was stopped is waiting for: the timer of its own kind (C-75)."""
        return self.at(self.kind)


@dataclass(frozen=True)
class StateView:
    """What `rate-state.json` says, once its shape is right. Validity against a clock is `Backoff`'s."""
    scope: str
    next_retry_at: float
    consecutive: int
    last_at: float
    last_hint_seconds: float | None
    cap: float | None = None           # the cap of the process that wrote it; None for a C0 record (C-63)
    write_not_before: float | None = None    # a write may go again at this time; None for a C0 record (C-71)

    @property
    def writes_at(self) -> float:
        return self.next_retry_at if self.write_not_before is None else self.write_not_before

    def at(self, kind: Kind) -> float:
        """The moment a call of `kind` may go again - the same rule as `Hold.at` (C-75)."""
        return self.next_retry_at if kind == "read" else self.writes_at


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


@dataclass(frozen=True)
class Lookup:
    """What `Backoff.view` found (C-76): `source` is `ok` (a record this client honours), `missing` (no file) or
    `invalid` (a file nobody can use: broken, another version, another OAuth client's, from the future).
    `record` is set exactly when `source` is `ok`."""
    source: Literal["ok", "missing", "invalid"]
    record: StateView | None = None


_MISSING, _INVALID = Lookup("missing"), Lookup("invalid")


def _load(state_dir: Path) -> Lookup:
    """The one place that reads and checks the shape of `rate-state.json`, without a lock (C-27, C-76).

    Never repairs, deletes or rewrites. Looks at the file only: scope and the clock are `Backoff`'s."""
    try:
        with open(state_dir / STATE_FILE, "rb") as f:
            raw = f.read(STATE_MAX_BYTES + 1)
    except FileNotFoundError:
        return _MISSING
    except OSError:
        return _INVALID
    if len(raw) > STATE_MAX_BYTES:
        return _INVALID
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return _INVALID
    if not isinstance(data, dict) or data.get("v") != 1 or isinstance(data.get("v"), bool):
        return _INVALID
    scope, nxt, count, last = (data.get(k) for k in ("scope", "next_retry_at", "consecutive", "last_at"))
    hint = data.get("last_hint_seconds")
    if not isinstance(scope, str) or not _is_number(nxt) or not _is_number(last):
        return _INVALID
    if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= MAX_CONSECUTIVE:
        return _INVALID
    if hint is not None and not _is_number(hint):
        return _INVALID
    cap = data.get("cap")
    if "cap" in data and (not _is_number(cap) or not 0 < cap <= MAX_CAP):       # C-63: present but wrong voids it all
        return _INVALID
    wnb = data.get("write_not_before")
    if "write_not_before" in data and (not _is_number(wnb) or not nxt <= wnb <= nxt + MAX_BASE):   # C-71, as C-63
        return _INVALID
    return Lookup("ok", StateView(scope=scope, next_retry_at=float(nxt), consecutive=count, last_at=float(last),
                                  last_hint_seconds=None if hint is None else float(hint),
                                  cap=None if cap is None else float(cap),
                                  write_not_before=None if wnb is None else float(wnb)))


def read_state(state_dir: Path) -> StateView | None:
    """The record, read without a lock, or None for anything that is not a well-formed one (C-27)."""
    return _load(state_dir).record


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

    def view(self, now: float | None = None) -> Lookup:
        """The record this client honours, as it is - expired or not - and why there is none (C-76). A pure read.

        `check` answers「may I call now」and says nothing once both timers are over; this is for a reader that
        wants to show the record (`agora outbox status`). `now` defaults to this gate's clock, which is only read
        when there is a well-formed record to judge. Wrong scope and a record from the future are `invalid`."""
        found = _load(self.state_dir)
        if found.record is None:
            return found
        record = self._valid(found.record, self.wall() if now is None else now)
        return Lookup("ok", record) if record is not None else _INVALID

    def check(self, kind: Kind = "write") -> Hold | None:
        """None: go ahead. A `Hold`: a call of this kind made now would only be limited again. A pure read.

        A read goes again when the window ends, a write one `base` later (C-71): what waits in the
        outbox gives way to what a person is reading."""
        view = read_state(self.state_dir)
        if view is None:                 # the common case reads nothing else, not even the config
            return None
        now = self.wall()
        view = self._valid(view, now)
        timer = None if view is None else view.next_retry_at if kind == "read" else view.writes_at
        if view is None or now >= timer:
            return None
        return Hold(next_retry_at=view.next_retry_at, retry_after=max(0, math.ceil(timer - now)),
                    consecutive=view.consecutive, scope=view.scope, write_not_before=view.writes_at, kind=kind)

    def failed(self, *, started_at: float, hint_seconds: float | None, kind: Kind = "read") -> Hold:
        """Record one rate limit and say when a call of `kind` may try again (by default a read: the window itself).
        Always returns; the write is best effort."""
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
            writes = nxt + cfg.base                        # C-71: a write waits one `base` longer than a read
            if current is not None:
                nxt = max(nxt, current.next_retry_at)      # only ever later
                writes = max(nxt + cfg.base, current.writes_at)
            record = {"v": 1, "scope": self.scope, "next_retry_at": nxt, "write_not_before": writes,
                      "consecutive": count, "last_at": now, "last_hint_seconds": hint, "cap": cfg.cap}
            if held:
                _write(self.state_dir, record)
        timer = nxt if kind == "read" else writes
        return Hold(next_retry_at=nxt, retry_after=max(0, math.ceil(timer - now)), consecutive=count,
                    scope=self.scope, write_not_before=writes, kind=kind)

    def succeeded(self, *, started_at: float) -> None:
        """A call that started after both timers ended and worked: forget the record (C-28, C-71, C-62).

        The usual case - no record - reads without a lock and creates nothing in the state directory.
        """
        view = self._valid(read_state(self.state_dir), self.wall())
        if view is None or started_at < view.writes_at or view.last_at >= started_at:
            return
        with _locked(self.state_dir, create=False) as held:
            if not held:
                return                                       # the record stays for the next call
            again = self._valid(read_state(self.state_dir), self.wall())
            if again is not None and started_at >= again.writes_at and again.last_at < started_at:
                try:
                    (self.state_dir / STATE_FILE).unlink()
                except OSError:
                    pass

    # ---- read priority (C-36) ----------------------------------------------------------------

    @contextmanager
    def read_intent(self) -> Iterator[None]:
        """While a read command runs, leave a file in `<state>/read-intent.d/` saying so.

        The detached uploader looks there before it takes the upload lock and gives way for a few seconds.
        Best effort: a directory that cannot be made or written means no file, never an error. The file
        goes on the way out, an exception included; one a killed process left is old after
        `INTENT_FRESH_S` and then ignored."""
        directory = self.state_dir / INTENT_DIR
        path = directory / f"{os.getpid()}-{secrets.token_hex(4)}"
        try:
            directory.mkdir(exist_ok=True)               # not the state directory itself: a cold machine has no uploader to tell
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except OSError:
            path = None
        if path is not None:
            _own_intents.append(path)
        try:
            yield
        finally:
            if path is not None:
                _own_intents.remove(path)
                try:
                    path.unlink()
                except OSError:
                    pass

    def touch_intent(self) -> None:
        """A long read keeps its file fresh: called before each read call to Drive (C-36)."""
        for path in _own_intents:
            if path.parent == self.state_dir / INTENT_DIR:
                try:
                    os.utime(path)
                except OSError:
                    pass

    def reads_pending(self) -> bool:
        """Is a read command running against this state directory? Any file in `read-intent.d` that is fresh."""
        now = self.wall()
        try:
            names = os.listdir(self.state_dir / INTENT_DIR)
        except OSError:
            return False
        for name in names:
            try:
                if now - (self.state_dir / INTENT_DIR / name).stat().st_mtime <= INTENT_FRESH_S:
                    return True
            except OSError:
                continue                   # it went while we looked
        return False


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
