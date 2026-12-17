"""The marker line of a `RemoteStop` and the one place that turns it into an exit code (#744 C-25).

`agora-deadline <op> [<id> ]budget_seconds=<N> elapsed_seconds=<N>` and
`agora-rate-limited <op> [<id> ]next=<UTC> retry_after_seconds=<N>` are built here and nowhere else:
`cli`, `show_remote` and `lease_cli` call `emit`, so there is one format and one `RemoteStop` -> code
table. `op` is the command layer's own name for what ran out (C-12): show, show-remote, sync,
presync, presync-strict, search-strict, lease, upload, import-session or push - never the error's
diagnostic `op`. This version only prints the deadline's line (no de-duplication, as in PR-B).
"""

from __future__ import annotations

import sys

from agora import backoff, store
from agora.exit_codes import EXIT_DEADLINE, EXIT_RATE_LIMITED


def marker(op: str, err: store.StoreError, agora_id: str | None = None) -> str:
    """The one marker line of `err` (stderr, no user text, no rclone words)."""
    who = f"{agora_id} " if agora_id else ""
    if isinstance(err, store.RateLimited):
        return (f"agora-rate-limited {op} {who}next={backoff.utc_stamp(err.hold.next_retry_at)} "
                f"retry_after_seconds={err.hold.retry_after}")
    return f"agora-deadline {op} {who}budget_seconds={int(err.budget)} elapsed_seconds={int(err.elapsed)}"


def exit_code(err: store.StoreError) -> int:
    """11 for an exhausted deadline, 12 for a rate limit: the only mapping."""
    if isinstance(err, store.RateLimited):
        return EXIT_RATE_LIMITED
    if isinstance(err, store.DeadlineExceeded):
        return EXIT_DEADLINE
    raise TypeError(f"not a remote stop: {type(err).__name__}")


def emit(err: store.StoreError, op: str, agora_id: str | None = None, *, file=None) -> int:
    """Print exactly one marker line and answer `exit_code(err)`.

    The command layer may have named the stop already (`err.cli_op`, `err.cli_id`, set with
    `RemoteStop.tag`): that wins over `op` and `agora_id`."""
    line = marker(getattr(err, "cli_op", None) or op, err, getattr(err, "cli_id", None) or agora_id)
    print(line, file=file if file is not None else sys.stderr)
    return exit_code(err)
