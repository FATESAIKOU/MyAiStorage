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

from agora import stage_timing, store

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


#: #728 C-1/C-7: the variable that names the lease owner; `capabilities` reports this same constant.
OWNER_ENV = "AGORA_LEASE_OWNER"


def owner_id() -> str:
    """The lease owner of this process (#728 C-1): the only place that reads the environment.

    A non-empty `AGORA_LEASE_OWNER` wins and does not fall back (C-3: a typo must not silently
    change who we are); unset or empty reads `ANGAREION_IDENTITY` as before. ValueError if invalid.
    """
    return identity(os.environ.get(OWNER_ENV) or os.environ.get("ANGAREION_IDENTITY"))


#: #826 PR-H (C-H1): the variable that names the lease host; `capabilities` reports this same constant.
HOST_ENV = "AGORA_LEASE_HOST"


def host_id() -> str:
    """The lease host of this process (#826 C-H1): the only place that reads `AGORA_LEASE_HOST`.

    Same rule as `owner_id`: a non-empty value wins and does not fall back (a typo must not silently
    change which host we are); unset or empty is `socket.gethostname()`. ValueError if invalid.
    """
    return identity(os.environ.get(HOST_ENV) or socket.gethostname())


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


class LeaseError(store.StoreError):
    """A lease answer that is not success; `code` is C-8's occupied/lost/stale-base/unverified.

    A `StoreError`, so every caller that already treats a failed Drive write as "not sent"
    keeps doing so; the exit code is `lease_cli`'s and `cli`'s to map.
    """

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


#: The lease file's name inside `sessions/<ULID>/`, and the directory of the local marks (C-7).
LEASE_FILE = "lease.json"
SEEN_DIR = "lease-seen"


def seen_path(paths: store.Paths, ulid: str) -> Path:
    """`state/lease-seen/<ULID>`: this machine has seen a lease on the session (C-7)."""
    return paths.state / SEEN_DIR / ulid


def mark_seen(paths: store.Paths, ulid: str) -> None:
    """Durably create the seen mark. OSError propagates: the caller answers 8 (C-7)."""
    path = seen_path(paths, ulid)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o644)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    store._fsync_dir(path.parent)


def _forget_seen(paths: store.Paths, ulid: str) -> None:
    """Remove the mark once a directed look shows a session and no lease. A failure keeps it (C-7)."""
    try:
        seen_path(paths, ulid).unlink(missing_ok=True)
    except OSError:
        pass


def read_holder(drive: store.Drive, ulid: str) -> dict | None:
    """The lease on `sessions/<ULID>`, read as bytes (one download, no directed look), or None.

    For `search --strict` (C-9), which has the recursive listing already. Raises ValueError or
    StoreError when the lease is unreadable: the caller answers unknown, never free.
    """
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "lease.json"
        drive.download(ulid, LEASE_FILE, path)
        return validate(json.loads(path.read_text(encoding="utf-8")), ulid)


def unknown_row(ulid: str, checked_at: float) -> dict:
    """The row `inspect` answers when it could not see the session (C-74: `lease_cli` answers it for a rate limit)."""
    return {"session_id": "agora:" + ulid, "state": "unknown",
            "checked_at": timestamp(checked_at), "strict": True, "holder": None}


def _read_holder(drive: store.Drive, ulid: str, look: "store._Look") -> dict | None:
    """The validated lease of one directed look: one download when the look listed `lease.json`,
    None when it did not. Raises what `read_holder` raises (shared by `inspect` and `Leases.held`)."""
    if LEASE_FILE not in look.files:
        return None
    return read_holder(drive, ulid)


def _look(drive: store.Drive, paths: store.Paths, ulid: str,
          listed: dict | None) -> tuple[bool, str | None, bool]:
    """C-6/C-7 for one session, without taking anything: (managed, session.md md5 now, take).

    A session is managed when a lease is on Drive or this machine has seen one (the mark).
    An unmanaged session with neither is answered from the listing with no look at all, so an
    ordinary batch costs nothing extra and the existing rules decide it (J-695-24). `take`
    says a lease on Drive is not ours to keep and must be taken (C-4). Raises LeaseError when a
    managed session cannot be confirmed.
    """
    try:
        seen = seen_path(paths, ulid).exists()
    except OSError:
        raise LeaseError("unverified") from None
    if listed is not None and not seen and LEASE_FILE not in listed:
        return False, listed.get("session.md"), False
    try:
        look = store._directed_look(drive, ulid)
    except store.DeadlineExceeded:
        # #744 C-17: out of budget -> unverified (write-path lease gate; never answers free)
        raise LeaseError("unverified") from None
    if look.there is None:
        # A failed look: unknown if the session is managed, otherwise the existing path answers.
        if seen or (listed is not None and LEASE_FILE in listed):
            raise LeaseError("unverified") from look.error
        return False, None, False
    if look.there is False:
        return seen, None, False                 # the folder is not there: the existing rules, if unmanaged
    if LEASE_FILE not in look.files:
        if seen and "session.md" in look.files:
            _forget_seen(paths, ulid)            # managed until this look; a session and no lease now
        return seen, look.files.get("session.md"), False
    # A lease is there: keep the mark first (C-7), then C-4 and C-6 decide.
    if not seen:
        try:
            mark_seen(paths, ulid)
        except OSError:
            raise LeaseError("unverified") from None
    if "session.md" not in look.files:
        raise LeaseError("unverified")           # a lease in a folder with no session is not one
    return True, look.files.get("session.md"), True


def gate(drive: store.Drive, paths: store.Paths, items: list[tuple[str, dict | None]],
         ) -> dict[str, tuple[bool, str | None, LeaseError | None]]:
    """C-6/C-7 for several sessions at once: {ULID: (managed, session.md md5 now, refusal)}.

    `refusal` is None on pass or a `LeaseError` whose `.code` is C-8's occupied/lost/unverified.
    Every lease that must be taken is taken together: one settle for the whole batch, then each
    read back (J-695-26, C-6). When `_look` fails, the original `LeaseError` is returned with its
    `__cause__` intact (#792, #796), so a caller can still tell an offline refusal from the others.
    """
    out: dict[str, tuple[bool, str | None, LeaseError | None]] = {}
    pending: list[str] = []
    for ulid, listed in items:
        try:
            managed, remote, take = _look(drive, paths, ulid, listed)
        except LeaseError as e:
            out[ulid] = (True, None, e)
            continue
        out[ulid] = (managed, remote, None)
        if take:
            pending.append(ulid)
    if pending:
        codes = Leases(drive).acquire_all(pending)
        for ulid in pending:
            managed, remote, _ = out[ulid]
            code = codes[ulid]
            out[ulid] = (managed, remote, None if code is None else LeaseError(code))
    return out


def base_check(base: str | None, remote: str | None) -> None:
    """C-6 for a managed update: the base must be the version Drive has (`stale-base` 7 if not,
    `unverified` 8 if either is unknown). Called only for managed sessions."""
    if base is None or remote is None:
        raise LeaseError("unverified")
    if base != remote:
        raise LeaseError("stale-base")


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
        return owner_id(), host_id()

    def inspect(self, value: str) -> dict:
        """One directed look only (C-2); no global sync, lease read only when listed."""
        ulid = session_id(value)
        checked = store.now()
        row = unknown_row(ulid, checked)
        look = store._directed_look(self.drive, ulid)
        if look.there is not True:
            # rc=3/"directory not found" is a definite「不在」; anything else is a
            # failed look that says nothing either way (C-2).
            row["state"] = "missing" if look.there is False else "unknown"
            return row
        holder = None
        if "lease.json" in look.files:
            try:
                holder = _read_holder(self.drive, ulid, look)
            except store.RemoteStop:
                raise                           # #744 C-17: the caller maps it to exit 11, never "unknown row"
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

    def held(self, value: str) -> dict:
        """What `--session` write-back needs to know about one session's Drive side (#826), read-only.

        One directed look, plus one download when it lists `lease.json`; nothing is written, taken
        or deleted except the local seen mark (C-7), which is made when a lease is seen (a mark that
        cannot be made answers `lease: "unreadable"`). Never raises for a failed look or a bad
        lease: the answer says so.

        folder     `store.folder_state`: alive / gone / orphans / empty / failed
        remote_md5 the listing's md5 of session.md, or None
        lease      none / mine / mine-expired / other / unreadable (no identity is unreadable too)
        holder     the validated lease.json, or None
        error      the StoreError of a failed look or download (`returncode` set for rclone)
        stop       the RemoteStop (a deadline, or a rate limit) that ended the check, else None
        """
        ulid = session_id(value)
        out: dict = {"folder": "failed", "remote_md5": None, "lease": "none", "holder": None,
                     "error": None, "stop": None}
        try:
            look = store._directed_look(self.drive, ulid)
        except store.RemoteStop as e:
            out["stop"] = e
            return out
        out["folder"] = store.folder_state(look)
        if out["folder"] == "failed":
            out["error"] = look.error
            return out
        out["remote_md5"] = look.files.get("session.md")
        if LEASE_FILE not in look.files:
            return out
        out["lease"] = "unreadable"
        try:
            mark_seen(self.drive.paths, ulid)
            holder = _read_holder(self.drive, ulid, look)
        except store.RemoteStop as e:
            out["stop"] = e
            return out
        except store.StoreError as e:
            out["error"] = e
            return out
        except (OSError, ValueError, TypeError, OverflowError, RecursionError):
            return out
        out["holder"] = holder
        try:
            who = self._who()
        except ValueError:
            return out                              # no identity: cannot say whose it is
        if (holder["owner_id"], holder["host"]) != who:
            out["lease"] = "other"
        elif store.now() >= parse_time(holder["expires_at"]):
            out["lease"] = "mine-expired"
        else:
            out["lease"] = "mine"
        return out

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
                self.drive.delete_file(f"gdrive:sessions/{ulid}/lease.json")
                self.waiter(self.settle)
                after = self.inspect(ulid)
            # #744 F4: the CLI gives no budget today; a Drive with one would mean the same as C-17 here.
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
        # #744 F4: the CLI gives no budget today; a Drive with one would mean the same as C-17 here.
        except (store.StoreError, OSError):
            raise LeaseError("unverified") from None
        if (self.monotonic() - start_tick >= ttl or check["state"] != "held"
                or not check["holder"]
                or (check["holder"]["owner_id"], check["holder"]["host"]) != (owner, host)):
            raise LeaseError("unverified")
        return check["holder"]

    def _plan_acquire(self, ulid: str) -> dict | None:
        """C-4 for a lease that is on Drive, decided without writing: None keeps the current
        valid one (mine, not extended); otherwise the lease to write. Raises LeaseError."""
        owner, host = self._who()
        row = self.inspect(ulid)
        if row["state"] in ("unknown", "missing") or row["holder"] is None:
            raise LeaseError("unverified")
        old = row["holder"]
        same = (old["owner_id"], old["host"]) == (owner, host)
        current = store.now()
        if same and current < parse_time(old["expires_at"]):
            return None
        if current <= parse_time(old["expires_at"]) + self.slack:
            raise LeaseError("lost" if same else "occupied")
        return {
            "version": 1, "session_id": "agora:" + ulid, "owner_id": owner, "host": host,
            "agent": old["agent"], "started_at": timestamp(current),
            "expires_at": timestamp(current + TTL_MIN), "ttl": TTL_MIN,
            "lease_epoch": old["lease_epoch"] + 1,
        }

    def acquire_all(self, ulids: list[str]) -> dict[str, str | None]:
        """Take several leases with one settle (C-4 × N, J-695-26): decide each, write all that
        need writing, wait the settle once, then read each back. {ULID: None or code}."""
        result: dict[str, str | None] = {}
        writes: dict[str, dict] = {}
        for ulid in ulids:
            try:
                data = self._plan_acquire(ulid)
            except LeaseError as e:
                result[ulid] = e.code
                continue
            except ValueError:                       # no identity (C-7)
                result[ulid] = "unverified"
                continue
            if data is None:
                result[ulid] = None
            else:
                writes[ulid] = data
        if not writes:
            return result
        started = self.monotonic()
        for ulid, data in writes.items():
            try:
                self._write(ulid, data)
            except store.RateLimited:
                raise                                # C-40: the batch stops, the entries wait (never `unverified`)
            # #744 C-17: out of budget -> unverified (write-path lease gate; never answers free)
            except (store.StoreError, OSError):
                result[ulid] = "unverified"
        if any(u not in result for u in writes):
            with stage_timing.span("lease_wait"):      # #1067: the settle is what the hold waits for
                self.waiter(self.settle)
        owner, host = self._who()
        for ulid, data in writes.items():
            if ulid in result:
                continue
            try:
                check = self.inspect(ulid)
            except store.RateLimited:
                raise                                # C-40
            # #744 C-17: out of budget -> unverified (write-path lease gate; never answers free)
            except (store.StoreError, OSError):
                result[ulid] = "unverified"
                continue
            held = check["state"] == "held" and check["holder"] is not None and \
                (check["holder"]["owner_id"], check["holder"]["host"]) == (owner, host)
            result[ulid] = None if held and self.monotonic() - started < data["ttl"] else "unverified"
        return result

