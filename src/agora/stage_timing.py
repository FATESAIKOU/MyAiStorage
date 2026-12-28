"""Best-effort stage diagnostics for a captured import."""

import contextlib
import contextvars
import os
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
