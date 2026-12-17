"""Who is listing the whole of Drive right now, on this machine (#744 PR-C1e, C-57 v3).

A leaf module: the standard library and nothing else of ours. `hold(state_dir)` takes an exclusive,
non-blocking `flock` on the state directory itself (an fd opened on the directory), so the answer
lives and dies with the holder: no file is created, nothing is left behind after a crash, and a
state directory that does not exist is never made just to ask the question.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
from pathlib import Path
from typing import Iterator, Literal

State = Literal["held", "busy", "absent"]


@contextlib.contextmanager
def hold(state_dir: Path) -> Iterator[State]:
    """"held": the lock is ours until the block ends; "busy": another open file description holds it
    (another process, or another `hold` in this one); "absent": the directory cannot be opened (or the
    filesystem has no `flock`), so there is nothing to wait on and the caller goes on as before."""
    fd = None
    state: State = "absent"
    try:
        fd = os.open(state_dir, os.O_RDONLY | os.O_DIRECTORY)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = "held"
    except BlockingIOError:
        state = "busy"
    except OSError:
        pass
    try:
        yield state
    finally:
        if fd is not None:
            os.close(fd)           # closing the only descriptor releases the lock
