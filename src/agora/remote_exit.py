"""The marker line of a `RemoteStop` and the one place that turns it into an exit code (#744 C-25).

`agora-deadline <op> [<id> ]budget_seconds=<N> elapsed_seconds=<N>` and
`agora-rate-limited <op> [<id> ]next=<UTC> retry_after_seconds=<N>` are built here and nowhere else:
`cli`, `show_remote` and `lease_cli` call `emit`, so there is one format and one `RemoteStop` -> code
table. `op` is the command layer's own name for what ran out (C-12): show, show-remote, sync,
presync, presync-strict, search-strict, lease, upload, import-session or push - never the error's
diagnostic `op`. `agora-rate-limited` is printed once per process, the first one (C-73); the deadline's
line is not de-duplicated, as in PR-B. `reset()` starts a new process's worth: `cli._main` and
`lease_cli.main` call it first, so two `main()` calls in one test process are two commands.
"""

from __future__ import annotations

import sys

from agora import backoff, store
from agora.exit_codes import EXIT_DEADLINE, EXIT_RATE_LIMITED

OPS = ("show", "show-remote", "sync", "presync", "presync-strict", "search-strict", "lease", "upload",
       "import-session", "push")

_printed_rate_limited = False


def reset() -> None:
    """A new command: the next `agora-rate-limited` line is the first again (C-73)."""
    global _printed_rate_limited
    _printed_rate_limited = False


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
    `RemoteStop.tag`): that wins over `op` and `agora_id`. Only the first rate limit of a process
    prints its line (C-73); the code is answered either way."""
    global _printed_rate_limited
    code = exit_code(err)
    if isinstance(err, store.RateLimited):
        if _printed_rate_limited:
            return code
        _printed_rate_limited = True
    line = marker(getattr(err, "cli_op", None) or op, err, getattr(err, "cli_id", None) or agora_id)
    print(line, file=file if file is not None else sys.stderr)
    return code
