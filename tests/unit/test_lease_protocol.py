import _guard

import json
import socket

import pytest

from agora import lease, store

ID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
OTHER = "01ARZ3NDEKTSV4RRFFQ69G5FAW"


class Drive:
    """A minimal `store.Drive` stand-in: one session folder's files in memory."""

    def __init__(self):
        self.files = {"session.md": b"session"}
        self.look_error = None
        self.look_there = True
        self.looks = 0
        self.uploads = 0
        self.drop_session_on_upload = False
        self.delete_error = None

    def list_one(self, ulid, timeout=None):
        self.looks += 1
        if self.look_error is not None:
            raise self.look_error
        if not self.look_there:
            raise store.StoreError("error listing: object not found", returncode=3)
        return dict.fromkeys(self.files, "")

    def download(self, ulid, name, path):
        path.write_bytes(self.files[name])

    def upload(self, path, ulid, name):
        self.uploads += 1
        if self.drop_session_on_upload:
            self.files.pop("session.md", None)
        self.files[name] = path.read_bytes()

    def _run(self, cmd, target):
        if self.delete_error is not None:
            raise self.delete_error
        self.files.pop("lease.json", None)

    def delete_file(self, target):
        self._run("deletefile", target)


def pin(monkeypatch, now=1000000, who="alice"):
    monkeypatch.setenv("ANGAREION_IDENTITY", who)
    monkeypatch.setenv("AGORA_NOW", str(now))


def service(drive, **kw):
    kw.setdefault("waiter", lambda _: None)
    return lease.Leases(drive, **kw)


def sample(**over):
    data = {
        "version": 1,
        "session_id": "agora:" + ID,
        "owner_id": "alice",
        "host": "box",
        "agent": None,
        "started_at": "1970-01-12T13:46:40Z",
        "expires_at": "1970-01-12T13:56:40Z",
        "ttl": 600,
        "lease_epoch": 1,
    }
    data.update(over)
    return data


def put_lease(drive, **over):
    drive.files["lease.json"] = json.dumps(sample(**over)).encode("utf-8")


# --- C-1: identity and format ------------------------------------------------------------------


def test_c1_acquire_roundtrip_and_fields(monkeypatch):
    pin(monkeypatch, now=1000000)
    drive = Drive()
    row = service(drive).inspect(ID)
    assert (row["state"], row["holder"], row["strict"]) == ("free", None, True)
    assert lease.parse_time(row["checked_at"]) == 1000000

    data = service(drive).change("acquire", ID, ttl=600, agent="opencode")
    assert lease.validate(data, ID) == data
    assert set(data) == lease._FIELDS
    assert data["session_id"] == "agora:" + ID
    assert data["owner_id"] == "alice" and data["host"] == socket.gethostname()
    assert data["agent"] == "opencode" and data["ttl"] == 600 and data["lease_epoch"] == 1
    assert data["started_at"] == lease.timestamp(1000000)
    assert data["expires_at"] == lease.timestamp(1000600)

    assert service(drive).inspect(ID)["state"] == "held"


def test_c1_session_id_and_identity_forms():
    assert lease.session_id(ID) == ID
    assert lease.session_id("agora:" + ID) == ID
    for bad in ("", "agora:", ID.lower(), ID[:-1], ID + "X", ID[:-1] + "U"):
        with pytest.raises(ValueError):
            lease.session_id(bad)
    assert lease.identity("alice") == "alice"
    for bad in ("", "a b", "a\tb", "a\nb", "a\x7f", None, 7):
        with pytest.raises(ValueError):
            lease.identity(bad)


@pytest.mark.parametrize("change", [
    lambda d: d.update(version=2),
    lambda d: d.update(version=True),
    lambda d: d.update(version=1.0),
    lambda d: d.update(session_id="agora:" + OTHER),
    lambda d: d.update(session_id=ID),
    lambda d: d.update(owner_id=""),
    lambda d: d.update(owner_id="a b"),
    lambda d: d.update(host=""),
    lambda d: d.update(host="a\tb"),
    lambda d: d.update(host="a\x01b"),
    lambda d: d.update(agent=7),
    lambda d: d.update(ttl=599),
    lambda d: d.update(ttl=3601),
    lambda d: d.update(ttl=True),
    lambda d: d.update(ttl=600.0),
    lambda d: d.update(lease_epoch=0),
    lambda d: d.update(lease_epoch=True),
    lambda d: d.update(started_at=d["expires_at"]),
    lambda d: d.update(expires_at="not-a-time"),
    lambda d: d.pop("agent"),
    lambda d: d.update(extra=1),
    lambda d: d.pop("host"),
])
def test_c1_bad_objects_are_rejected(change):
    data = sample()
    change(data)
    with pytest.raises(ValueError):
        lease.validate(data, ID)


@pytest.mark.parametrize("bad", [
    "2026-01-01 00:00:00Z",      # space instead of T
    "2026-01-01T00:00:00z",      # lower-case Z
    "2026-01-01Z",               # a bare date with Z
    "2026-01-01T00:00:00",       # no Z
    "2026-01-01T00:00:00+00:00", # an offset instead of Z
])
def test_c1_timestamp_format_alone_is_rejected(bad):
    # The order is legal (started before expires), so only the RFC3339 format can refuse it.
    data = sample(started_at=bad, expires_at="2027-01-01T00:00:00Z")
    with pytest.raises(ValueError, match="invalid timestamp"):
        lease.validate(data, ID)


def test_c1_wrong_ulid_is_rejected():
    with pytest.raises(ValueError):
        lease.validate(sample(), OTHER)


# --- C-2: one directed look --------------------------------------------------------------------


def test_c2_free_held_expired_missing_and_unknown(monkeypatch):
    pin(monkeypatch, now=1000000)
    drive = Drive()
    leases = service(drive)

    assert leases.inspect(ID)["state"] == "free"
    assert drive.looks == 1, "one directed look per ID, no global sync"

    leases.change("acquire", ID, ttl=600)
    row = leases.inspect(ID)
    assert row["state"] == "held" and row["holder"]["owner_id"] == "alice"
    monkeypatch.setenv("AGORA_NOW", "1000600")
    assert leases.inspect(ID)["state"] == "expired"

    # session.md missing: not a session, so never `free` and never acquirable.
    drive.files.pop("session.md")
    row = leases.inspect(ID)
    assert row["state"] == "missing" and row["holder"]["owner_id"] == "alice"
    with pytest.raises(lease.LeaseError, match="unverified"):
        leases.change("acquire", ID)

    # rc=3 / "directory not found" is a definite absence; any other look failure is unknown.
    gone = Drive()
    gone.look_there = False
    assert service(gone).inspect(ID)["state"] == "missing"
    failed = Drive()
    failed.look_error = store.StoreError("rclone lsjson 失敗（rc=1）：500 backend error")
    assert service(failed).inspect(ID)["state"] == "unknown"
    unreadable = Drive()
    unreadable.look_error = store.StoreError("rclone lsjson 的回應讀不懂（不是檔案清單的 JSON）")
    assert service(unreadable).inspect(ID)["state"] == "unknown"
    permission = Drive()
    permission.look_error = store.StoreError("rclone lsjson 失敗（rc=403）：forbidden", returncode=403)
    assert service(permission).inspect(ID)["state"] == "unknown"


def test_c2_bad_lease_bytes_are_unknown(monkeypatch):
    pin(monkeypatch)
    drive = Drive()
    for raw in (b"{", b'{"version": 2}', json.dumps(sample(version=2)).encode()):
        drive.files["lease.json"] = raw
        assert service(drive).inspect(ID)["state"] == "unknown"


def test_c2_bad_id_is_an_input_error():
    with pytest.raises(ValueError):
        service(Drive()).inspect("not-a-ulid")
    with pytest.raises(ValueError):
        service(Drive()).change("acquire", "not-a-ulid")


# --- C-3: time ---------------------------------------------------------------------------------


@pytest.mark.parametrize("ttl", [599, 3601, True, 600.0])
def test_c3_ttl_outside_range_is_an_input_error(monkeypatch, ttl):
    pin(monkeypatch)
    with pytest.raises(ValueError):
        service(Drive()).change("acquire", ID, ttl=ttl)


def test_c3_default_ttl_is_600(monkeypatch):
    pin(monkeypatch, now=0)
    data = service(Drive()).change("acquire", ID)
    assert data["ttl"] == 600
    assert lease.parse_time(data["expires_at"]) - lease.parse_time(data["started_at"]) == 600


def test_c3_slack_boundary_and_takeover_epoch(monkeypatch):
    pin(monkeypatch, now=1000000)
    drive = Drive()
    leases = service(drive)
    first = leases.change("acquire", ID, ttl=600)
    expires = int(lease.parse_time(first["expires_at"]))
    assert expires + 90 == 1000690

    pin(monkeypatch, now=expires + 90, who="bob")        # exactly slack: still occupied
    with pytest.raises(lease.LeaseError, match="occupied"):
        leases.change("acquire", ID)
    pin(monkeypatch, now=expires + 91, who="bob")        # past slack: takeover
    second = leases.change("acquire", ID, ttl=600)
    assert second["owner_id"] == "bob" and second["lease_epoch"] == 2

    # The holder has to renew before its own expiry; at the boundary it is lost.
    pin(monkeypatch, now=expires - 1, who="bob")
    renewed = leases.change("renew", ID, ttl=600)
    assert lease.parse_time(renewed["expires_at"]) == expires - 1 + 600
    pin(monkeypatch, now=expires - 1 + 600, who="bob")
    with pytest.raises(lease.LeaseError, match="lost"):
        leases.change("renew", ID)


def test_c4_session_gone_renew_is_lost_and_acquire_is_unverified(monkeypatch):
    # A lease left behind with session.md deleted: renew is definitely lost (7), acquire
    # has nothing to take (8). PM ruling J-695-19.
    pin(monkeypatch, now=1000000)
    drive = Drive()
    leases = service(drive)
    leases.change("acquire", ID, ttl=600)
    drive.files.pop("session.md")
    with pytest.raises(lease.LeaseError) as renew:
        leases.change("renew", ID)
    assert renew.value.code == "lost"
    with pytest.raises(lease.LeaseError) as acquire:
        leases.change("acquire", ID)
    assert acquire.value.code == "unverified"


def test_c3_deadline_is_measured_from_before_the_write(monkeypatch):
    pin(monkeypatch)
    clock = iter([0, 600])
    leases = service(Drive(), monotonic=lambda: next(clock))
    with pytest.raises(lease.LeaseError, match="unverified"):
        leases.change("acquire", ID, ttl=600)


def test_c3_injection_defaults_and_bad_settings(monkeypatch):
    for name in ("AGORA_LEASE_SETTLE", "AGORA_LEASE_SLACK"):
        monkeypatch.delenv(name, raising=False)
    leases = lease.Leases(Drive())
    assert (leases.settle, leases.slack) == (30, 90)
    monkeypatch.setenv("AGORA_LEASE_SETTLE", "0")
    monkeypatch.setenv("AGORA_LEASE_SLACK", "5")     # not read any more: slack is an argument only
    leases = lease.Leases(Drive())
    assert (leases.settle, leases.slack) == (0, 90)
    assert lease.Leases(Drive(), slack=5).slack == 5
    monkeypatch.setenv("AGORA_LEASE_SETTLE", "-1")
    with pytest.raises(ValueError):
        lease.Leases(Drive())
    monkeypatch.setenv("AGORA_LEASE_SETTLE", "soon")
    with pytest.raises(ValueError):
        lease.Leases(Drive())


# --- C-4: acquire / renew / release ------------------------------------------------------------


def test_c4_lifecycle_and_same_owner_does_not_extend(monkeypatch):
    pin(monkeypatch, now=1000000)
    drive = Drive()
    leases = service(drive)
    first = leases.change("acquire", ID, ttl=600)
    uploads = drive.uploads
    assert leases.change("acquire", ID, ttl=3600) == first, "still mine: same lease back"
    assert drive.uploads == uploads and drive.files["lease.json"] == json.dumps(first).encode()

    pin(monkeypatch, now=1000010, who="bob")
    with pytest.raises(lease.LeaseError, match="occupied"):
        leases.change("acquire", ID)
    with pytest.raises(lease.LeaseError, match="lost"):
        leases.change("renew", ID)
    assert leases.change("release", ID) == {"released": False}
    assert "lease.json" in drive.files, "someone else's lease is not deleted"

    pin(monkeypatch, now=1000300, who="alice")
    renewed = leases.change("renew", ID, ttl=600)
    assert renewed["started_at"] == first["started_at"] and renewed["lease_epoch"] == 1
    assert renewed["expires_at"] == lease.timestamp(1000900)

    pin(monkeypatch, now=1000900)
    before = drive.files["lease.json"]
    with pytest.raises(lease.LeaseError, match="lost"):
        leases.change("renew", ID)
    assert drive.files["lease.json"] == before, "a failed renew does not extend anything"

    assert leases.change("release", ID) == {"released": True}
    assert "lease.json" not in drive.files
    assert leases.inspect(ID)["state"] == "free"


def test_c4_own_expired_within_slack_is_lost(monkeypatch):
    pin(monkeypatch, now=1000000)
    leases = service(Drive())
    leases.change("acquire", ID, ttl=600)
    pin(monkeypatch, now=1000650)                     # expired, still inside 90 s
    with pytest.raises(lease.LeaseError, match="lost"):
        leases.change("acquire", ID)


def test_c4_renew_requires_a_session_and_a_visible_write(monkeypatch):
    pin(monkeypatch)
    drive = Drive()
    leases = service(drive)
    leases.change("acquire", ID)

    drive.drop_session_on_upload = True               # the session goes between check and write
    with pytest.raises(lease.LeaseError, match="unverified"):
        leases.change("renew", ID)
    assert "lease.json" in drive.files                # the write happened, the answer did not

    race = Drive()
    hidden = service(race, waiter=lambda _: race.files.pop("lease.json"))
    with pytest.raises(lease.LeaseError, match="unverified"):
        hidden.change("acquire", ID)                  # write not visible on readback


def test_c4_release_unknown_is_unverified(monkeypatch):
    pin(monkeypatch)
    drive = Drive()
    leases = service(drive)
    leases.change("acquire", ID)
    drive.look_error = store.StoreError("offline")
    with pytest.raises(lease.LeaseError, match="unverified"):
        leases.change("release", ID)
    drive.look_error = None
    drive.delete_error = store.StoreError("rclone deletefile 失敗（rc=1）：500")
    with pytest.raises(lease.LeaseError, match="unverified"):
        leases.change("release", ID)


def test_c4_missing_identity_is_refused(monkeypatch):
    pin(monkeypatch)
    monkeypatch.setenv("ANGAREION_IDENTITY", "bad identity")
    with pytest.raises(ValueError):
        service(Drive()).change("acquire", ID)
    monkeypatch.delenv("ANGAREION_IDENTITY")
    with pytest.raises(ValueError):
        service(Drive()).change("acquire", ID)
