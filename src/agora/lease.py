"""Best-effort cross-machine session leases; not a fencing mechanism.

C-1..C-4 of `docs/design-notes/695-cross-machine-lease.md`. The wall clock is
`store.now()` (so `AGORA_NOW` pins it), and the settle wait, the monotonic clock
and the takeover slack are injectable. `AGORA_LEASE_SETTLE` is the subprocess form
of the settle injection (the conformance test runs real child processes, which have
no argument to pass it); it is test-only injection and not a public option. Unset it
is 30 seconds; the slack is 90 seconds and is set only by `Leases(slack=)`.

A lease lives at `sessions/<ULID>/lease.json` and says who may publish the
session. `free`/`held`/`expired`/`missing`/`unknown` are answers to one directed
look; `unknown` is never `free`.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import socket
import tempfile
import time
from pathlib import Path

from agora import store

#: TTL bounds (C-3): integer seconds, 600..3600, 600 by default.
TTL_MIN = 600
TTL_MAX = 3600
DEFAULT_SETTLE = 30
DEFAULT_SLACK = 90

#: Crockford base32 ULID, first character 0-7. `agora:` is accepted as a prefix.
_ID = re.compile(r"(?:agora:)?([0-7][0-9A-HJKMNP-TV-Z]{25})\Z")
#: RFC3339 UTC, seconds, optional fraction. A bare date is not a timestamp.
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z\Z")
_FIELDS = {"version", "session_id", "owner_id", "host", "agent", "started_at", "expires_at", "ttl", "lease_epoch"}


def session_id(value: str) -> str:
    """The bare ULID of `value`; ValueError for anything else (C-1, C-2 exit 2)."""
    match = _ID.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ValueError("invalid session ID")
    return match.group(1)


def identity(value: str | None) -> str:
    """An owner or host: non-empty, no whitespace and no control characters (C-1)."""
    if not isinstance(value, str) or not value or any(
            c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("invalid identity or host")
    return value


def timestamp(value: float) -> str:
    """RFC3339 UTC, as the lease stores it."""
    return dt.datetime.fromtimestamp(value, dt.timezone.utc).isoformat().replace("+00:00", "Z")


def parse_time(value: str) -> float:
    """Seconds since the epoch; ValueError for anything that is not RFC3339 UTC."""
    if not isinstance(value, str) or not _TIME.fullmatch(value):
        raise ValueError("invalid timestamp")
    try:
        return dt.datetime.fromisoformat(value[:-1] + "+00:00").timestamp()
    except (ValueError, OverflowError):
        raise ValueError("invalid timestamp") from None


def _env_seconds(name: str, default: int) -> int:
    """`AGORA_LEASE_SETTLE` (test-only injection); a bad value is an error, never a default."""
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    try:
        number = int(value)
    except ValueError:
        raise ValueError(f"{name}={value!r} is not an integer") from None
    if number < 0:
        raise ValueError(f"{name}={value!r} must not be negative")
    return number


def validate(data: object, ulid: str) -> dict:
    """The lease object, or ValueError (C-1).

    Every field is required, `session_id` must name this session, owner and host
    must be usable identities, `agent` is null or text, `ttl` an integer inside
    C-3's range, `lease_epoch` a positive integer, and both timestamps RFC3339 UTC
    in the right order. Anything else is `unknown`, never a lease.
    """
    if not isinstance(data, dict) or set(data) != _FIELDS:
        raise ValueError("invalid lease fields")
    if type(data["version"]) is not int or data["version"] != 1:
        raise ValueError("invalid version")
    if data["session_id"] != "agora:" + session_id(ulid):
        raise ValueError("wrong session")
    identity(data["owner_id"])
    identity(data["host"])
    if data["agent"] is not None and not isinstance(data["agent"], str):
        raise ValueError("invalid agent")
    if type(data["ttl"]) is not int or not TTL_MIN <= data["ttl"] <= TTL_MAX:
        raise ValueError("invalid ttl")
    if type(data["lease_epoch"]) is not int or data["lease_epoch"] < 1:
        raise ValueError("invalid epoch")
    if parse_time(data["started_at"]) >= parse_time(data["expires_at"]):
        raise ValueError("invalid interval")
    return data


class LeaseError(Exception):
    """A lease answer that is not success; `code` is C-8's occupied/lost/unverified."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class Leases:
    """The protocol against one `Drive`; `cli`/`lease_cli` add only parsing (C-2..C-4)."""

    def __init__(self, drive: store.Drive, *, waiter=time.sleep, monotonic=time.monotonic,
                 slack: int | None = None, settle: int | None = None):
        self.drive = drive
        self.waiter = waiter
        self.monotonic = monotonic
        self.slack = DEFAULT_SLACK if slack is None else slack
        self.settle = _env_seconds("AGORA_LEASE_SETTLE", DEFAULT_SETTLE) if settle is None else settle

    def _who(self) -> tuple[str, str]:
        return identity(os.environ.get("ANGAREION_IDENTITY")), identity(socket.gethostname())

    def inspect(self, value: str) -> dict:
        """One directed look only (C-2); no global sync, lease read only when listed."""
        ulid = session_id(value)
        checked = store.now()
        row = {"session_id": "agora:" + ulid, "state": "unknown",
               "checked_at": timestamp(checked), "strict": True, "holder": None}
        look = store._directed_look(self.drive, ulid)
        if look.there is not True:
            # rc=3/"directory not found" is a definite「不在」; anything else is a
            # failed look that says nothing either way (C-2).
            row["state"] = "missing" if look.there is False else "unknown"
            return row
        holder = None
        if "lease.json" in look.files:
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / "lease.json"
                    self.drive.download(ulid, "lease.json", path)
                    holder = validate(json.loads(path.read_text(encoding="utf-8")), ulid)
            except (store.StoreError, OSError, ValueError, TypeError,
                    OverflowError, RecursionError):
                return row                      # unreadable/ill-formed lease: unknown
        row["holder"] = holder
        if "session.md" not in look.files:
            # A lease without a session, or an empty folder, is not a session that
            # may be acquired (C-2) - but a holder is still shown for release.
            row["state"] = "missing"
        elif holder is None:
            row["state"] = "free"
        else:
            row["state"] = "held" if checked < parse_time(holder["expires_at"]) else "expired"
        return row

    def _write(self, ulid: str, data: dict) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lease.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            self.drive.upload(path, ulid, "lease.json")

    def change(self, action: str, value: str, ttl: int = TTL_MIN,
               agent: str | None = None) -> dict:
        """acquire/renew/release, C-4: settle, then read the answer back."""
        ulid = session_id(value)
        if type(ttl) is not int or not TTL_MIN <= ttl <= TTL_MAX:
            raise ValueError("invalid ttl")
        owner, host = self._who()
        row = self.inspect(ulid)
        if row["state"] == "unknown":
            raise LeaseError("unverified")
        old = row["holder"]
        same = bool(old and (old["owner_id"], old["host"]) == (owner, host))
        current = store.now()

        if action == "release":
            if not same:
                return {"released": False}
            try:
                self.drive._run("deletefile", f"gdrive:sessions/{ulid}/lease.json")
                self.waiter(self.settle)
                after = self.inspect(ulid)
            except (store.StoreError, OSError):
                raise LeaseError("unverified") from None
            # `missing` means the lease is not there either, which is what release wants.
            if after["state"] not in ("free", "missing"):
                raise LeaseError("unverified")
            return {"released": True}

        if row["state"] == "missing":
            # Not a valid session. renew: the session is definitely gone, so lost (C-4);
            # acquire: nothing to take, and the code is unverified (C-4, PM ruling).
            raise LeaseError("lost" if action == "renew" else "unverified")

        if action == "renew":
            if not same or current >= parse_time(old["expires_at"]):
                raise LeaseError("lost")
        elif action == "acquire":
            if same and current < parse_time(old["expires_at"]):
                return old                      # still mine: hand it back, do not extend
            if old is not None and current <= parse_time(old["expires_at"]) + self.slack:
                raise LeaseError("lost" if same else "occupied")
        else:
            raise ValueError("invalid action")

        start_tick = self.monotonic()           # C-4: TTL is measured from before the write
        data = {
            "version": 1,
            "session_id": "agora:" + ulid,
            "owner_id": owner,
            "host": host,
            "agent": agent if action == "acquire" else old["agent"],
            "started_at": timestamp(current) if action == "acquire" else old["started_at"],
            "expires_at": timestamp(current + ttl),
            "ttl": ttl,
            "lease_epoch": old["lease_epoch"] + 1 if action == "acquire" and old else (
                old["lease_epoch"] if old else 1),
        }
        try:
            self._write(ulid, data)
            self.waiter(self.settle)
            check = self.inspect(ulid)
        except (store.StoreError, OSError):
            raise LeaseError("unverified") from None
        if (self.monotonic() - start_tick >= ttl or check["state"] != "held"
                or not check["holder"]
                or (check["holder"]["owner_id"], check["holder"]["host"]) != (owner, host)):
            raise LeaseError("unverified")
        return check["holder"]
