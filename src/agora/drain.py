"""`agora push session --all` (#874): send everything this machine has not put on Drive yet.

The one caller is `cli.cmd_push`; stdout, signals, the lease markers and the exit code are the command
layer's (design D-69a). This module waits for the upload lock, hands it to the background uploader's own
loop (`background.run`: the only copy of "send the outbox and the trash queue until done"), and then
says what is left: `unsent` is what the final `{"remaining": n}` counts, `run` classifies why anything is.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field

from agora import background, cache, outbox_errors, publish, store


@dataclass
class Result:
    left: set[str] = field(default_factory=set)    # ids (or names) still unsent after the run
    offline: bool = False                          # this run's batch was recorded as `offline`
    error: str | None = None                       # a `StoreError` that stopped the run, already printed


def unsent(paths: store.Paths) -> set[str]:
    """Every name that would be lost if the state directory were thrown away. Read-only; raises OSError.

    The union of: the outbox (remnants included, whatever the name), the trash queue (ULID-shaped names
    only: it is the one source that does not filter, so stray files would inflate it), interrupted
    continues (`pending/*.json`) and the two `.bad` folders (they may hold the only copy)."""
    if not paths.state.is_dir():
        raise NotADirectoryError(str(paths.state))
    names = set(store.outbox_folders(paths))
    names |= {u for u in store.queued_for_trash(paths) if store._ULID_NAME.fullmatch(u)}
    if paths.pending.is_dir():
        names |= {p.stem for p in paths.pending.glob("*.json")}
    bad = paths.outbox / ".bad"
    if bad.is_dir():
        names |= {p.name for p in bad.iterdir()}
    bad = paths.pending / ".bad"
    if bad.is_dir():
        names |= {p.name.removesuffix(".json") for p in bad.iterdir()}
    return names


def remaining(paths: store.Paths) -> int | None:
    """`len(unsent(paths))`, or None when it cannot be counted."""
    try:
        return len(unsent(paths))
    except OSError:
        return None


def exit_after(rc: int, n: int | None) -> int:
    """0 if and only if nothing remains (an input error, 1, stays 1)."""
    if n == 0:
        return rc if rc == 1 else 0
    if rc == 0:
        return 2 if n is None else 3
    return rc


def run(paths: store.Paths, *, deadline) -> Result:
    """Wait for the upload lock inside `deadline`, send under it, and classify what is left.

    `DeadlineExceeded` (11) and `RateLimited` (12) leave as exceptions, for the command layer's one
    handler; everything else is in the `Result`."""
    since = int(store.now())
    drive = store.Drive(paths, deadline=deadline)
    held, error = None, None
    try:
        held = cache.wait_upload_lock(paths, drive, deadline)
        background.run(paths, deadline=deadline, lock=held, include_parked=True)
    except store.RemoteStop:
        raise
    except store.StoreError as e:
        print(f"[agora] {e}", file=sys.stderr)
        error = str(e)
    finally:
        if held is not None:
            held.close()
    left = unsent(paths)
    if not left:
        return Result()
    if deadline.expired():      # a per-call timeout that was swallowed: the budget is gone all the same
        raise store._deadline_error(deadline, "上傳")
    hold = store.rate_hold(paths, "write")
    if hold is not None:
        raise store.RateLimited(hold)
    _, entries = outbox_errors.read(paths.state)
    offline = any(u in publish.OFFLINE or
                  (entries.get(u, {}).get("kind") == "offline" and entries[u]["at"] >= since) for u in left)
    return Result(left, offline, error)
