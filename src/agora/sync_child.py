"""The interactive mode's background sync, as a child process (#491).

Started as `[sys.executable, "-m", "agora.sync_child"]` by `tui_sync`, never through
`cli.main()`: it runs one throttled `store.sync` and says how it went on the last line.
With `--background` (#870, started by `store.sync_or_defer`) the same round runs under a deadline,
and when it ends without moving `last-sync` the reason is recorded (#1044 C-7):
`<state>/bg-sync-error`, one line `<kind> <UTC>`, the category only - never an id, a path or
rclone's own words.
"""

from __future__ import annotations

import json
import sys

from agora import store
from agora.deadline import Deadline

RESULT = "AGORA-SYNC "          # last stdout line of a sync that returned: RESULT + JSON
ERROR = "AGORA-SYNC-ERROR "     # last stdout line of a sync that raised: ERROR + one line
BACKGROUND_SYNC_DEADLINE_S = 900     # #870 `--background`: what a plain `search` handed over may take (read at call time)


def _line(msg: str) -> None:
    store.say_out(f"[agora] {msg}", flush=True)


def _stamp(paths: store.Paths) -> bytes | None:
    """`<state>/last-sync` as it is now: the one file a finished round moves (#1044 C-7)."""
    try:
        return (paths.state / "last-sync").read_bytes()
    except OSError:
        return None


def main(argv: list[str] | None = None) -> int:
    background = "--background" in (argv or [])    # #870: a due plain `search` started this one; same round, with a deadline
    paths = store.Paths.from_env()
    offline = False
    busy = False

    def warn(msg: str) -> None:
        nonlocal offline, busy
        offline = offline or msg.startswith(store.OFFLINE_NOTE)
        busy = busy or msg.startswith(store.BUSY_NOTE)
        _line(msg)

    stamp = _stamp(paths)
    due = store.sync_due(paths)     # #1044 C-7: a round that is not due was skipped, not failed
    category: str | None = None

    def record() -> None:
        """#1044 C-7: say why this round did not finish - only when it really did not."""
        if background and due and category is not None and _stamp(paths) == stamp:
            store.note_bg_sync_error(paths, category)

    try:
        with store.terminal_may_be_gone():
            index = store.sync(paths, throttle=True, warn=warn,
                               deadline=Deadline(BACKGROUND_SYNC_DEADLINE_S) if background else None)
            err = index.offline_error
            if isinstance(err, store.RateLimited):      # C-34 v2: a rate limit falls back too
                offline, category = True, "RateLimited"
            elif err is not None or offline:            # a listing that failed, or the note it said
                offline, category = True, "offline"
            elif busy:                                  # somebody else was listing: nothing ran
                category = "busy"
    except KeyboardInterrupt:
        return 130
    except Exception as e:
        category = type(e).__name__                     # the class only: never the message
        record()
        text = f"{type(e).__name__}: {e}".replace("\n", " ").replace("\r", " ")
        store.say_out(ERROR + text[:300], flush=True)
        return 2
    record()
    store.say_out(RESULT + json.dumps({"offline": offline}, ensure_ascii=False, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
