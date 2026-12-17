"""#744 PR-D (C-49): the kind of the last failure of each ID that is still waiting in the outbox.

A leaf module: the standard library and nothing else of ours. `<state>/outbox-errors.json` is a side
channel of the upload path (`publish_results.ResultRecorder` writes it, in the same `finally` that
writes `publish-results.jsonl`, while the writer holds `upload.lock`); `agora outbox status` reads it
without a lock, which is safe because the write is an atomic replace. It is advisory: a file that is
missing or broken is just "no known error", and `publish-results.jsonl` (#729) is not touched by it.

    {"v": 1, "entries": {"<ULID>": {"kind": "deadline|rate-limited|offline|other", "at": <epoch seconds>}}}
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path

FILE = "outbox-errors.json"                  # relative to the state directory (capabilities names it)
VERSION = 1
KINDS = ("deadline", "rate-limited", "offline", "other")
MAX_BYTES = 1 << 20                          # a bigger file is not ours
MAX_AT = 253_402_300_799                     # 9999-12-31T23:59:59Z: a later (or negative) "at" is not a time we could print


def read(state_dir) -> tuple[str, dict[str, dict]]:
    """`(status, entries)`: status is `ok`, `missing` or `invalid`; anything but `ok` has no entries.

    Opens the file for reading only. A wrong version, a wrong shape, a time out of range or an unreadable file is `invalid`
    (taken as no record), never repaired."""
    try:
        with open(Path(state_dir) / FILE, "rb") as f:
            raw = f.read(MAX_BYTES + 1)
    except (FileNotFoundError, NotADirectoryError):
        return "missing", {}
    except OSError:
        return "invalid", {}
    try:
        data = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_BYTES else None
    except (ValueError, UnicodeDecodeError):
        return "invalid", {}
    if not isinstance(data, dict) or data.get("v") != VERSION or isinstance(data.get("v"), bool):
        return "invalid", {}
    entries = data.get("entries")
    if not isinstance(entries, dict):
        return "invalid", {}
    for ulid, item in entries.items():
        if not isinstance(item, dict):
            return "invalid", {}
        at = item.get("at")
        if (not isinstance(ulid, str) or item.get("kind") not in KINDS or isinstance(at, bool)
                or not isinstance(at, (int, float)) or not math.isfinite(at) or not 0 <= at <= MAX_AT):
            return "invalid", {}
    return "ok", {ulid: {"kind": item["kind"], "at": item["at"]} for ulid, item in entries.items()}


def write(state_dir, entries: dict[str, dict]) -> None:
    """Replace the file with `entries` (temp file in the same directory, mode 0600, then `os.replace`).

    Raises `OSError` when it cannot; the caller (the upload path) turns that into one warning."""
    state = Path(state_dir)
    state.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=FILE + ".", dir=state)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"v": VERSION, "entries": entries}, f, ensure_ascii=False, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, state / FILE)
        tmp = None
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
