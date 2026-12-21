"""#880 §4.2: outbox entries parked after a `stale-base` refusal so the uploader stops retrying them.

A leaf module: the standard library and nothing else of ours, shaped like `outbox_errors`.
`<state>/outbox-parked.json` is written only by `store.upload_batch` (in its `finally`, while the
caller holds `upload.lock`) and read lock-free by `store.parked_ulids` (safe because writes use
atomic replace). It is advisory: a missing, corrupt or invalid file reads as empty (fail-open).

    {"v": 1, "parked": {"<ULID>": {"md5": "<hex32>", "base": "<hex32>", "remote": "<hex32>", "at": <epoch seconds>}}}
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from pathlib import Path

FILE = "outbox-parked.json"                  # relative to the state directory
VERSION = 1
MAX_BYTES = 1 << 20                          # a bigger file is not ours
MAX_AT = 253_402_300_799                     # 9999-12-31T23:59:59Z
_HEX32 = re.compile(r"[0-9a-f]{32}")


def is_hex32(value: object) -> bool:
    """True when `value` is a 32-char lowercase hex md5 string."""
    return isinstance(value, str) and bool(_HEX32.fullmatch(value))


def _valid_at(at: object) -> bool:
    return (not isinstance(at, bool) and isinstance(at, (int, float))
            and math.isfinite(at) and 0 <= at <= MAX_AT)


def read(state_dir) -> tuple[str, dict[str, dict]]:
    """`(status, parked)`: status is `ok`, `missing` or `invalid`; anything but `ok` has no entries.

    Opens the file for reading only. A wrong version, wrong shape, bad hex, time out of range or
    unreadable file is `invalid` (treated as empty, never repaired by the reader)."""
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
    parked = data.get("parked")
    if not isinstance(parked, dict):
        return "invalid", {}
    out: dict[str, dict] = {}
    for ulid, item in parked.items():
        if not isinstance(ulid, str) or not isinstance(item, dict):
            return "invalid", {}
        md5, base, remote, at = item.get("md5"), item.get("base"), item.get("remote"), item.get("at")
        if not (is_hex32(md5) and is_hex32(base) and is_hex32(remote) and _valid_at(at)):
            return "invalid", {}
        out[ulid] = {"md5": md5, "base": base, "remote": remote, "at": at}
    return "ok", out


def write(state_dir, parked: dict[str, dict]) -> None:
    """Replace the file with `parked` (temp file in the same directory, mode 0600, then `os.replace`).

    Raises `OSError` when it cannot; the caller (the upload path) turns that into one warning."""
    state = Path(state_dir)
    state.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=FILE + ".", dir=state)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"v": VERSION, "parked": parked}, f, ensure_ascii=False, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, state / FILE)
        tmp = None
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
