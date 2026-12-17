"""What a failed rclone run says, as words (#744 PR-C1a, C-69).

A leaf module: the standard library and nothing else of ours. It owns the three word tables and the
pure rules that read them; it does not know `StoreError`, decides no back-off and prints nothing.
`store` keeps the same three names as module attributes and hands its own `OFFLINE_WORDS` in on every
call, so a test that replaces `store.OFFLINE_WORDS` still changes what "offline" means.
"""

from __future__ import annotations

from typing import Iterable, Literal, Sequence

#: How much of rclone's stderr is read for a failed run: the end of it, where the last error is.
TAIL_CHARS = 300

#: C-11: stderr words that say the network itself is unreachable (U-4: unverified against a
#: real rclone; a word not here classifies as "other" rather than being guessed).
OFFLINE_WORDS = ("no such host", "network is unreachable", "connection refused", "dial tcp",
                 "i/o timeout", "tls handshake timeout")

#: C-61: stderr words that say Drive is limiting the rate (unverified against a real rclone: the
#: words come from the API's own error names).
RATE_WORDS = ("ratelimitexceeded", "rate_limit_exceeded", "rate limit exceeded", "too many requests",
              "error 429", "http 429", "status code 429", "quota exceeded for quota metric")
#: Quota words that mean waiting will not help: never a back-off.
NOT_RATE_WORDS = ("storagequotaexceeded", "downloadquotaexceeded", "dailylimitexceeded")


def offline(returncode: int | None, text: str, words: Iterable[str]) -> bool:
    """A failed run (`returncode` set and not 0) whose text holds one of `words`."""
    if returncode in (None, 0):
        return False
    low = text.lower()
    return any(word in low for word in words)


def rate_limited(returncode: int, tail: str, *, offline_words: Iterable[str]) -> bool:
    """C-61: a failed rclone run that Drive answered with a rate limit, and with nothing else.

    Not found (rc=3, "directory not found") wins; so do the offline words, so a message that says both
    stays "offline" as `classify` has it; so do the quota words that waiting cannot fix.
    """
    if returncode == 0 or returncode == 3:
        return False
    low = tail.lower()
    if "directory not found" in low or any(word in low for word in (*offline_words, *NOT_RATE_WORDS)):
        return False
    return any(word in low for word in RATE_WORDS)


#: rclone flags whose value is the next word (C-29): `intent` must not mistake that value for a path.
_VALUE_FLAGS = frozenset({"--files-from", "--include", "--exclude", "--filter", "--include-from", "--exclude-from",
                          "--filter-from", "--transfers", "--checkers", "--config", "--drive-root-folder-id",
                          "--max-age", "--min-age", "--max-depth", "--max-size", "--min-size", "--retries",
                          "--low-level-retries", "--timeout", "--contimeout", "--tpslimit"})
_READS = frozenset({"lsjson", "size", "cat", "md5sum"})


def intent(args: Sequence[str]) -> Literal["read", "write"]:
    """C-29: does this rclone call only read from Drive, or may it change something there?

    `copy`/`copyto` look at the destination - the second path - so a download is a read and an upload
    (or a remote-to-remote copy) a write. Listing and reading commands are reads; everything else,
    including a word nobody has met, is a write, the side that waits longer (C-71).
    """
    if not args:
        return "write"
    if args[0] in _READS:
        return "read"
    if args[0] not in ("copy", "copyto"):
        return "write"
    paths: list[str] = []
    skip = False
    for word in args[1:]:
        if skip:
            skip = False
        elif word in _VALUE_FLAGS:
            skip = True
        elif not word.startswith("-"):
            paths.append(word)
    return "read" if len(paths) >= 2 and not paths[1].startswith("gdrive:") else "write"
