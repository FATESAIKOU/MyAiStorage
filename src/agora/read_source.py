"""Machine-readable source marker for `agora show session` (#1050).

Format (printed to stderr, exactly one line per `show session` without `--local-only`/`--remote`):
    agora-read-source agora:<ULID> source=<cloud|local|none> reason=<reason>

All tokens are fixed lowercase ASCII words; never includes session content, paths, or error text.
"""

from __future__ import annotations

import sys

MARKER_PREFIX = "agora-read-source"

VALID_PAIRS: frozenset[tuple[str, str]] = frozenset({
    ("cloud", "current"),
    ("cloud", "updated"),
    ("local", "throttled"),
    ("local", "local_write"),
    ("local", "offline"),
    ("local", "unreadable"),
    ("local", "empty"),
    ("local", "unfinished"),
    ("local", "gone"),
    ("local", "no_sessions"),
    ("local", "orphans"),
    ("local", "deadline"),
    ("local", "rate_limited"),
    ("none", "offline"),
    ("none", "unreadable"),
    ("none", "empty"),
    ("none", "unfinished"),
    ("none", "gone"),
    ("none", "no_sessions"),
    ("none", "orphans"),
    ("none", "deadline"),
    ("none", "rate_limited"),
})


def format_line(agora_id: str, source: str, reason: str) -> str:
    """Format one `agora-read-source` marker line."""
    if (source, reason) not in VALID_PAIRS:
        raise ValueError(f"invalid (source, reason) pair: ({source!r}, {reason!r})")
    return f"{MARKER_PREFIX} {agora_id} source={source} reason={reason}"


def emit(agora_id: str, source: str, reason: str, *, file=None) -> str:
    """Print one `agora-read-source` marker line to stderr (or `file`) and return it."""
    line = format_line(agora_id, source, reason)
    print(line, file=file if file is not None else sys.stderr)
    return line
