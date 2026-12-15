"""The label one read request carries into the usage record (design 701 §8.5.5, C-R20).

`read_mode` says why a read request went out as it did and what its answer
showed; `run` groups the requests of one read (one channel of a "to me" read
is one read), so an operator can ask "how many pages did that read fetch".
Nothing here does IO, and nothing here knows an identity, a URL or a message:
`usage` stays the only writer, and a label only says which of the nine
enumerated modes applies.

The reason a request is unconditional (`first`, `window`, `time`,
`no-validator`, `validator`), the read itself (`since`), and the answer
(`validator`, `delivery`, `seed`, `multipage`) are not all known when the
request goes out, so a label may be settled by its owner before the block ends:

    with reqmeta.mark(reqmeta.NO_VALIDATOR, run) as label:
        listing = fetch(...)
        if listing.not_modified:
            label.set(reqmeta.VALIDATOR)

`usage` hands the record it built to `Label.settle`, and the record is written
when the block ends, carrying the mode the answer showed.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import secrets
from typing import Callable

# The nine enumerated values of design 701 §8.5.5 (C-R20); never a URL, a
# channel, an issue or a message body.
FIRST = "first"
WINDOW = "window"
TIME = "time"  # historical: a time cursor's page was unconditional until C-R16 (#804)
NO_VALIDATOR = "no-validator"
SEED = "seed"
VALIDATOR = "validator"
SINCE = "since"
MULTIPAGE = "multipage"
DELIVERY = "delivery"
MODES = frozenset((FIRST, WINDOW, TIME, NO_VALIDATOR, SEED, VALIDATOR, SINCE, MULTIPAGE, DELIVERY))

RUN_PATTERN = r"[0-9a-f]{8}"

_label: ContextVar["Label | None"] = ContextVar("angareion request label", default=None)


def new_run() -> str:
    """A read id: 8 hex characters, derived from nothing (no identity, host or time)."""
    return secrets.token_hex(4)


class Label:
    """The mode and the read (`run`) of the requests made inside one block.

    `mode` is the reason the request went out, or what the answer showed once
    that is known; an unknown value is dropped rather than written.
    """

    __slots__ = ("mode", "run", "_writes")

    def __init__(self, mode: str | None = None, run: str | None = None):
        self.mode = mode if mode in MODES else None
        self.run = run
        self._writes: list[Callable[[], None]] = []

    def set(self, mode: str | None) -> None:
        """The mode the answer showed (a 304, a delivery, a seed, an extra page)."""
        if mode in MODES:
            self.mode = mode

    def settle(self, write: Callable[[], None]) -> None:
        """Run `write()` when the block ends, so the record can carry the final mode."""
        self._writes.append(write)

    def _settle(self) -> None:
        writes, self._writes = self._writes, []
        for write in writes:
            try:
                write()
            except Exception:
                pass  # accounting never changes the request's result


def current() -> Label | None:
    """The label in force, or None outside a marked block."""
    return _label.get()


@contextmanager
def mark(mode: str | None = None, run: str | None = None):
    """Label the requests in this block; it ends once their answers are known.

    `run` is the read the requests belong to (`new_run()`); without it the label
    gets one of its own, so a stray mark is still grouped.
    """
    label = Label(mode, run if isinstance(run, str) else new_run())
    token = _label.set(label)
    try:
        yield label
    finally:
        _label.reset(token)
        label._settle()
