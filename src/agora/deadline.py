"""A single monotonic deadline for one command's remote work (#744 PR-B, C-1/C-2).

Leaf module: it only counts down. It does not know rclone or the store, and does not
decide what happens when the budget is gone.
"""

from __future__ import annotations

import math
import os
import time
from typing import Callable

from .errors import InputError

PUSH_ENV = "AGORA_PUSH_DEADLINE_SECONDS"
PUSH_DEFAULT = 240.0
REMOTE_ENV = "AGORA_REMOTE_DEADLINE_SECONDS"
WRITEBACK_SYNC_ENV = "AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS"
REMOTE_DEFAULT = 60.0
WRITEBACK_SYNC_DEFAULT = 15.0
MAX_SECONDS = 86400.0


class Deadline:
    def __init__(self, seconds: float, *, clock: Callable[[], float] = time.monotonic) -> None:
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) \
                or not math.isfinite(seconds) or seconds <= 0:
            raise ValueError(f"deadline seconds must be a finite positive number, got {seconds!r}")
        self._clock = clock
        self._budget = float(seconds)
        self._start = clock()

    def elapsed(self) -> float:
        return max(0.0, self._clock() - self._start)

    def remaining(self) -> float:
        return max(0.0, self._budget - self.elapsed())

    def expired(self) -> bool:
        return self.remaining() <= 0.0

    def budget(self) -> float:
        return self._budget


def from_env(name: str, default: float, *, clock: Callable[[], float] = time.monotonic) -> Deadline:
    """The deadline `name` asks for (`default` when unset); a bad value is an input error."""
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return Deadline(default, clock=clock)
    try:
        value = float(raw)
    except ValueError:
        raise InputError(f"{name}={raw!r} 不是數字") from None
    if not math.isfinite(value) or value <= 0 or value > MAX_SECONDS:
        raise InputError(f"{name}={raw!r} 要是大於 0、不超過 {int(MAX_SECONDS)} 的有限數字")
    return Deadline(value, clock=clock)


def remote_from_env(*, clock: Callable[[], float] = time.monotonic) -> Deadline:
    """A fresh read deadline (`AGORA_REMOTE_DEADLINE_SECONDS`, default 60), C-2."""
    return from_env(REMOTE_ENV, REMOTE_DEFAULT, clock=clock)
