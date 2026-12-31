"""Best-effort stage diagnostics for a captured import."""

import contextlib
import contextvars
import os
import subprocess
import sys
import time

ENV = "AGORA_STAGE_TIMING"
clock = time.monotonic
_started = contextvars.ContextVar("stage_timing_started", default=None)


@contextlib.contextmanager
def reporting(wanted: bool):
    enabled = wanted and os.environ.get(ENV) != "0" and not sys.stderr.isatty()
    token = _started.set(clock() if enabled else None)
    try:
        yield
    finally:
        _started.reset(token)


def _emit(line: str) -> None:
    try:
        print(line, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


@contextlib.contextmanager
def stage(name: str):
    origin = _started.get()
    if origin is None:
        yield
        return
    start = clock()
    _emit(f"[agora] stage {name} begin t={int((start - origin) * 1000)}")
    try:
        yield
    finally:
        _emit(f"[agora] stage {name} end ms={int((clock() - start) * 1000)}")


class _Acc:
    """One upload-lock hold: where its seconds go (`totals`), and whether a span is open already."""

    def __init__(self, totals: dict):
        self.totals = totals
        self.depth = 0


_acc = contextvars.ContextVar("stage_timing_acc", default=None)


@contextlib.contextmanager
def holding(totals: dict | None):
    """#1067: collect this upload-lock hold into `totals`; None collects nothing (inline, `push`)."""
    token = _acc.set(None if totals is None else _Acc(totals))
    try:
        yield
    finally:
        _acc.reset(token)


def _add(totals: dict, key: str, value: float) -> None:
    totals[key] = totals.get(key, 0.0) + value


@contextlib.contextmanager
def span(key: str | None):
    """Count the time inside to `totals[key]`. Only the outermost span counts: one inside another
    is already inside its seconds. `key=None` only holds the place (a `Drive.stage` uses it)."""
    acc = _acc.get()
    if acc is None or acc.depth:
        yield
        return
    acc.depth += 1
    start = clock()
    try:
        yield
    finally:
        acc.depth -= 1
        if key is not None:
            _add(acc.totals, key, clock() - start)


@contextlib.contextmanager
def drive_call():
    """One rclone call: counted always (`drive_calls`, the longest as `drive_max`, the ones we
    stopped as `drive_timeouts`); its wall time goes to `other_drive` unless a span holds it."""
    acc = _acc.get()
    if acc is None:
        yield
        return
    start = clock()
    try:
        with span("other_drive"):
            yield
    except subprocess.TimeoutExpired:
        _add(acc.totals, "drive_timeouts", 1)
        raise
    finally:
        _add(acc.totals, "drive_calls", 1)
        acc.totals["drive_max"] = max(acc.totals.get("drive_max", 0.0), clock() - start)
