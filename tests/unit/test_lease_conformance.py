import _guard

import json
import socket

import _lease_gate as g
from agora import lease

ID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
HOST = socket.gethostname()


def world(tmp_path):
    folder = g.world(tmp_path, ID) / ID
    gate = g.Gate(tmp_path / "gate")
    return folder, gate


def env(tmp_path, name, identity, now, gate):
    return g.child_env(tmp_path, identity=identity, now=now, gate=gate,
                       view=tmp_path / f"view-{name}")


def expired_lease(owner="alice"):
    return {
        "version": 1,
        "session_id": "agora:" + ID,
        "owner_id": owner,
        "host": HOST,
        "agent": None,
        "started_at": lease.timestamp(1998000),
        "expires_at": lease.timestamp(1998600),
        "ttl": 600,
        "lease_epoch": 1,
    }


def stop(*procs):
    for proc in procs:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()


def test_two_process_acquire_both_succeed_and_last_write_wins(tmp_path):
    """C-4/T-4: both clients verify their own write; the last writer owns the folder.

    Each client reads the shared remote through its own view. A refreshes after its
    write and sees itself; only then does B write and refresh; both exit 0 while the
    remote ends with B's lease - the TOCTOU the design calls out, not a bug here.
    """
    folder, gate = world(tmp_path)
    alice = env(tmp_path, "a", "alice", 1000, gate)
    bob = env(tmp_path, "b", "bob", 2000, gate)
    a = g.spawn(alice, "lease", "acquire", "--session", ID, "--json")
    b = None
    try:
        ready, _ = gate.wait(pid=a.pid, cmd="lsjson")
        gate.release(ready, "refresh")                  # A sees a folder with no lease

        b = g.spawn(bob, "lease", "acquire", "--session", ID, "--json")
        ready, _ = gate.wait(pid=b.pid, cmd="lsjson")
        gate.release(ready, "refresh")                  # B still sees no lease

        ready, info = gate.wait(pid=a.pid, cmd="copyto")
        assert g.is_upload(info)
        gate.release(ready)                             # A writes
        ready, _ = gate.wait(pid=a.pid, cmd="lsjson")
        gate.release(ready, "refresh")                  # A reads A
        ready, info = gate.wait(pid=a.pid, cmd="copyto")
        assert not g.is_upload(info)
        gate.release(ready)                             # A downloads A: verified

        rc, out_a, err_a = g.finish(a)
        assert rc == 0, err_a
        assert json.loads(out_a)["owner_id"] == "alice"

        ready, info = gate.wait(pid=b.pid, cmd="copyto")
        assert g.is_upload(info)
        gate.release(ready)                             # B writes over A
        ready, _ = gate.wait(pid=b.pid, cmd="lsjson")
        gate.release(ready, "refresh")                  # B reads B
        ready, info = gate.wait(pid=b.pid, cmd="copyto")
        assert not g.is_upload(info)
        gate.release(ready)

        rc, out_b, err_b = g.finish(b)
        assert rc == 0, err_b
        assert json.loads(out_b)["owner_id"] == "bob"
        final = json.loads((folder / "lease.json").read_text(encoding="utf-8"))
        assert final["owner_id"] == "bob" and final["lease_epoch"] == 1
    finally:
        stop(a)
        if b is not None:
            stop(b)


def test_release_check_delete_deletes_the_lease_another_holder_just_wrote(tmp_path):
    """C-4/T-4: release's identity check and its delete are not one operation.

    A (owner of an expired lease) checks and finds itself; B then takes the lease
    over; A's already-decided delete removes B's lease. A reports released: true and
    B reported success - the check-delete window, reproduced with the gate.
    """
    folder, gate = world(tmp_path)
    (folder / "lease.json").write_text(json.dumps(expired_lease()), encoding="utf-8")
    alice = env(tmp_path, "a", "alice", 2000000, gate)
    bob = env(tmp_path, "b", "bob", 2000000, gate)
    a = g.spawn(alice, "lease", "release", "--session", ID, "--json")
    b = None
    try:
        ready, _ = gate.wait(pid=a.pid, cmd="lsjson")
        gate.release(ready, "refresh")                  # A sees its own expired lease
        ready, info = gate.wait(pid=a.pid, cmd="copyto")
        assert not g.is_upload(info)
        gate.release(ready)                             # A reads the lease
        ready, _ = gate.wait(pid=a.pid, cmd="deletefile")   # A has decided to delete

        b = g.spawn(bob, "lease", "acquire", "--session", ID, "--json")
        ready_b, _ = gate.wait(pid=b.pid, cmd="lsjson")
        gate.release(ready_b, "refresh")                # B sees A expired, past slack
        ready_b, info = gate.wait(pid=b.pid, cmd="copyto")
        assert not g.is_upload(info)                    # B reads A's expired lease
        gate.release(ready_b)
        ready_b, info = gate.wait(pid=b.pid, cmd="copyto")
        assert g.is_upload(info)
        gate.release(ready_b)                           # B writes its lease
        ready_b, _ = gate.wait(pid=b.pid, cmd="lsjson")
        gate.release(ready_b, "refresh")                # B reads B
        ready_b, info = gate.wait(pid=b.pid, cmd="copyto")
        assert not g.is_upload(info)
        gate.release(ready_b)
        rc, out_b, err_b = g.finish(b)
        assert rc == 0, err_b
        assert json.loads(out_b)["owner_id"] == "bob"

        gate.release(ready)                             # A deletes B's lease
        ready, _ = gate.wait(pid=a.pid, cmd="lsjson")
        gate.release(ready, "refresh")                  # A sees no lease: "released"
        rc, out_a, err_a = g.finish(a)
        assert rc == 0, err_a
        assert json.loads(out_a) == {"released": True}
        assert not (folder / "lease.json").exists(), "B's fresh lease was deleted"
    finally:
        stop(a)
        if b is not None:
            stop(b)
