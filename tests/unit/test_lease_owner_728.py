"""#728: `AGORA_LEASE_OWNER` (C-1..C-7). Fake Drive, no real uploader: the tests that need a running
uploader hold `upload.lock` themselves and write what the uploader would (`agora-uploader-owner/2 A <host>`, #826 C-H2)."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import json
import re
import socket
import subprocess
import types

import pytest

from agora import background, cache, cli, fingerprint, header as h, lease, publish, store
from test_cli import _import, env, run  # noqa: F401
from test_continue_headless import Headless, claude_lab, _import_claude  # noqa: F401
from test_lease_exit_695 import ME, NOW, OTHER, _new, _write_lease, machine, world  # noqa: F401

def _stub_popen(monkeypatch, fake):
    """`background.start` spawns `python -m agora.background`: replace only its Popen."""
    monkeypatch.setattr(background, "subprocess",
                        types.SimpleNamespace(Popen=fake, DEVNULL=subprocess.DEVNULL))


A, B = "owner-a-w1", "owner-b-w1"
MARK = f"agora:{'0' * 26}"


@pytest.fixture(autouse=True)
def _clean():
    publish.REFUSED.clear()
    publish.OWNER_MISMATCH.clear()
    yield
    publish.OWNER_MISMATCH.clear()


# ---- C-1 .. C-4: the owner -------------------------------------------------------------------


def test_c1_lease_owner_wins_over_identity(world, tmp_path, monkeypatch, capsys):
    paths = machine(tmp_path, "m1", monkeypatch, identity="ident-x")
    monkeypatch.setenv("AGORA_LEASE_OWNER", A)
    ulid = _new(paths)
    assert lease.owner_id() == A
    assert cli.main(["lease", "acquire", "--session", ulid, "--json"]) == 0
    capsys.readouterr()
    data = json.loads((world / "agora" / "sessions" / ulid / "lease.json").read_text())
    assert data["owner_id"] == A
    # only ANGAREION_IDENTITY set to something else: that is another owner -> occupied (7)
    monkeypatch.delenv("AGORA_LEASE_OWNER")
    monkeypatch.setenv("ANGAREION_IDENTITY", B)
    assert cli.main(["lease", "acquire", "--session", ulid, "--json"]) == 7


def test_c2_unset_and_empty_read_identity(world, tmp_path, monkeypatch):
    machine(tmp_path, "m1", monkeypatch, identity="ident-x")
    monkeypatch.delenv("AGORA_LEASE_OWNER", raising=False)
    assert lease.owner_id() == "ident-x"
    monkeypatch.setenv("AGORA_LEASE_OWNER", "")
    assert lease.owner_id() == "ident-x"
    monkeypatch.delenv("ANGAREION_IDENTITY")
    with pytest.raises(ValueError):
        lease.owner_id()


def test_c3_invalid_owner_does_not_fall_back(world, tmp_path, monkeypatch, capsys):
    paths = machine(tmp_path, "m1", monkeypatch, identity="ident-x")
    ulid = _new(paths)
    monkeypatch.setenv("AGORA_LEASE_OWNER", "a b")
    with pytest.raises(ValueError):
        lease.owner_id()
    code = cli.main(["lease", "acquire", "--session", ulid, "--json"])
    capsys.readouterr()
    assert code == 2 and not (world / "agora" / "sessions" / ulid / "lease.json").exists()
    monkeypatch.setenv("AGORA_LEASE_OWNER", "a\nb")
    with pytest.raises(ValueError):
        lease.owner_id()


def test_c3_publish_check_is_unverified_for_invalid_owner(world, tmp_path, monkeypatch):
    from test_lease_publish_695 import _edit, _publish
    a = machine(tmp_path, "a", monkeypatch, identity="ident-x")
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _write_lease(world, ulid, "ident-x", NOW + 300)
    _edit(a, ulid, "自己的租約")
    monkeypatch.setenv("AGORA_LEASE_OWNER", "a b")        # falling back to ident-x would go through
    left, refusals, _ = _publish(a)
    assert left == [ulid] and refusals == {ulid: "unverified"}
    monkeypatch.setenv("AGORA_LEASE_OWNER", "ident-x")
    left, refusals, _ = _publish(a)
    assert left == [] and refusals == {}


def test_c4_host_still_part_of_the_key(world, tmp_path, monkeypatch, capsys):
    paths = machine(tmp_path, "m1", monkeypatch, identity="ident-x")
    monkeypatch.setenv("AGORA_LEASE_OWNER", A)
    ulid = _new(paths)
    assert cli.main(["lease", "acquire", "--session", ulid, "--json"]) == 0
    capsys.readouterr()
    monkeypatch.setattr(socket, "gethostname", lambda: "another-host")
    assert cli.main(["lease", "acquire", "--session", ulid, "--json"]) == 7


# ---- C-5: the uploader's owner ---------------------------------------------------------------


@pytest.fixture
def bg(tmp_path, monkeypatch):
    """Non-inline, with Popen stubbed (a real uploader would run `agora.background`)."""
    monkeypatch.delenv("AGORA_UPLOAD", raising=False)
    spawned = []
    _stub_popen(monkeypatch, lambda *a, **kw: spawned.append(a))
    return spawned


def _rec(owner: str, host: str | None = None) -> bytes:
    """What an uploader of `owner` on `host` (default: this machine's) records in `upload.lock` (#826 C-H2)."""
    return f"{background.OWNER_PREFIX} {owner} {host or lease.host_id()}\n".encode()


def _hold(paths, content: bytes | None):
    lock = store.hold_upload_lock(paths)
    assert lock is not None
    if content is not None:
        import os
        os.write(lock.fileno(), content)
    return lock


def test_c5_mismatch_when_recorded_owner_differs(env, bg, monkeypatch):
    paths = store.Paths.from_env()
    monkeypatch.setenv("AGORA_LEASE_OWNER", B)
    lock = _hold(paths, _rec(A))
    try:
        assert background.start(paths) == background.OWNER_MISMATCH
        assert bg == []
    finally:
        lock.close()


@pytest.mark.parametrize("content", [None, b"", b"agora-uploader-owner/1 owner-a-w1", b"junk owner-a-w1\n",
                                     b"agora-uploader-owner/1 owner-a-w1\nmore\n"])
def test_c5_unreadable_content_is_not_a_mismatch(env, bg, monkeypatch, content):
    paths = store.Paths.from_env()
    monkeypatch.setenv("AGORA_LEASE_OWNER", B)
    lock = _hold(paths, content)
    try:
        assert background.start(paths) == background.STARTED
    finally:
        lock.close()


def test_c5_own_owner_invalid_is_not_a_mismatch(env, bg, monkeypatch):
    paths = store.Paths.from_env()
    monkeypatch.setenv("AGORA_LEASE_OWNER", "a b")
    lock = _hold(paths, _rec(A))
    try:
        assert background.start(paths) == background.STARTED
    finally:
        lock.close()


def test_c5_same_effective_owner_is_not_a_mismatch(env, bg, monkeypatch):
    paths = store.Paths.from_env()
    monkeypatch.setenv("AGORA_LEASE_OWNER", A)
    monkeypatch.setenv("ANGAREION_IDENTITY", "different-identity")
    lock = _hold(paths, _rec(A))
    try:
        assert background.start(paths) == background.STARTED
    finally:
        lock.close()


def test_c5_stale_content_is_cleared_by_the_next_holder(env, bg, monkeypatch):
    paths = store.Paths.from_env()
    monkeypatch.setenv("AGORA_LEASE_OWNER", B)
    _hold(paths, _rec(A)).close()     # "crashed": no truncate
    assert (paths.state / "upload.lock").read_text().strip() != ""
    lock = store.hold_upload_lock(paths)          # a foreground push takes it, writes nothing
    try:
        assert (paths.state / "upload.lock").read_text() == ""
        assert background.start(paths) == background.STARTED
    finally:
        lock.close()


def test_c5_run_writes_owner_while_holding_and_clears_after(env, monkeypatch):
    paths = store.Paths.from_env()
    monkeypatch.setenv("AGORA_LEASE_OWNER", A)
    seen = []
    monkeypatch.setattr(background, "_waiting", lambda p: set())
    monkeypatch.setattr(store, "restore_done",
                        lambda p: seen.append((paths.state / "upload.lock").read_text()))
    background.run(paths)
    assert seen == [f"{background.OWNER_PREFIX} {A} {lease.host_id()}\n"]
    assert (paths.state / "upload.lock").read_text() == ""


def test_c5_run_with_invalid_owner_writes_nothing(env, monkeypatch):
    paths = store.Paths.from_env()
    monkeypatch.setenv("AGORA_LEASE_OWNER", "a b")
    seen = []
    monkeypatch.setattr(background, "_waiting", lambda p: set())
    monkeypatch.setattr(store, "restore_done",
                        lambda p: seen.append((paths.state / "upload.lock").read_text()))
    background.run(paths)
    assert seen == [""]


# ---- C-5 call sites ---------------------------------------------------------------------------


@pytest.fixture
def mismatch(env, monkeypatch):
    """Hold the lock as uploader A while this process is B (non-inline, Popen stubbed)."""
    paths = store.Paths.from_env()
    monkeypatch.delenv("AGORA_UPLOAD", raising=False)
    spawned = []
    _stub_popen(monkeypatch, lambda *a, **kw: spawned.append(a))
    monkeypatch.setenv("AGORA_LEASE_OWNER", B)
    lock = _hold(paths, _rec(A))
    yield spawned
    lock.close()


def _pair(err: str, sid: str):
    lines = err.splitlines()
    i = lines.index(f"agora-uploader-owner {sid}")
    assert json.loads(lines[i + 1]) == {"id": sid, "code": "owner-mismatch"}
    assert any(x.startswith(f"[agora] 背景 uploader 以 owner {A} 運作，本行程是 {B}") for x in lines)


def test_c5a_save_path_exits_7_with_paired_marker(mismatch, capsys):
    code, out, err = _import(capsys)
    assert code == 7 and mismatch == []
    _pair(err, out)
    assert "上傳失敗" not in err + out
    assert store.outbox_ulids(store.Paths.from_env())      # stays in the outbox


def test_c5d_edit_exits_7(env, capsys, monkeypatch):
    _, sid, _ = _import(capsys)
    lock = None
    monkeypatch.delenv("AGORA_UPLOAD")
    _stub_popen(monkeypatch, lambda *a, **kw: None)
    monkeypatch.setenv("AGORA_LEASE_OWNER", B)
    lock = _hold(store.Paths.from_env(), _rec(A))
    try:
        code, out, err = run(capsys, "edit", "session", sid, "--add-tag", "t1")
    finally:
        lock.close()
    assert code == 7 and out == sid
    _pair(err, sid)
    assert "上傳失敗" not in err


def _unconfirmed_session(paths) -> str:
    hdr = {"type": "Session", "title": "t", "tags": [], "id": f"agora:{h.new_ulid()}", "refs": [], "case": None,
           "agora": {"header": 2, "created_at": "2026-10-02T00:00:00Z", "updated_at": "2026-10-02T00:00:00Z",
                     "relation": "import", "parents": [],
                     "source": {"agent": "opencode", "session_id": "ses_z", "created_at": "2026-10-01T00:00:00Z"}}}
    folder = store.stage(paths, hdr, "## user\nx\n", b"{}")
    store.remember(paths, folder)
    return hdr["id"]


def _delete_twice(capsys, monkeypatch, first: str, second: str):
    """Delete `first` with no uploader (baseline), then `second` while uploader A holds the lock and we are B."""
    paths = store.Paths.from_env()
    monkeypatch.delenv("AGORA_UPLOAD")
    _stub_popen(monkeypatch, lambda *a, **kw: None)
    base = run(capsys, "delete", "session", first, "--yes")
    monkeypatch.setenv("AGORA_LEASE_OWNER", B)
    lock = _hold(paths, _rec(A))
    try:
        mism = run(capsys, "delete", "session", second, "--yes")
    finally:
        lock.close()
    def norm(r, i):     # the outbox count in "outbox 有 N 筆" is the only thing the two runs differ in
        return (r[0], r[1].replace(i, "<id>"), re.sub(r"\d+ 筆", "N 筆", r[2].replace(i, "<id>")))
    return norm(base, first), norm(mism, second)


def test_c5e_delete_with_a_queue_does_not_report_a_mismatch(env, capsys, monkeypatch):
    """Frozen: the trash queue is not a publish, so a mismatch changes neither exit code nor output."""
    paths = store.Paths.from_env()
    s1, s2 = _unconfirmed_session(paths), _unconfirmed_session(paths)
    assert store.upload_batch(store.Drive(paths), paths) == []       # now Drive has both: delete queues
    capsys.readouterr()
    base, mism = _delete_twice(capsys, monkeypatch, s1, s2)
    assert base == mism and "owner-mismatch" not in mism[2] and mism[0] != 7


def test_c5e_delete_with_only_others_outbox_does_not_report_a_mismatch(env, capsys, monkeypatch):
    paths = store.Paths.from_env()
    u1, u2, _other = (_unconfirmed_session(paths) for _ in range(3))
    base, mism = _delete_twice(capsys, monkeypatch, u1, u2)
    assert base == mism and "owner-mismatch" not in mism[2] and mism[0] != 7


def test_c5f_sync_kick_is_unchanged(mismatch, capsys):
    """`sync` kicks the uploader and ignores the answer: same exit, no marker lines."""
    paths = store.Paths.from_env()
    store.sync(paths, throttle=False)
    code, out, err = run(capsys, "search", "session")
    assert code == 0 and "agora-uploader-owner" not in err


def test_c5g_priority_of_codes(mismatch, capsys, monkeypatch):
    # a clean 0 becomes 7; 3, 7 and 8 stay; the marker is printed in every case
    for rc, want in ((0, 7), (3, 3), (7, 7), (8, 8), (1, 1)):
        publish.OWNER_MISMATCH.update({"01ARZ3NDEKTSV4RRFFQ69G5FAV": A})
        assert cli._owner_mismatch_exit(rc) == want
        err = capsys.readouterr().err
        assert "agora-uploader-owner agora:01ARZ3NDEKTSV4RRFFQ69G5FAV" in err
    publish.OWNER_MISMATCH.clear()
    assert cli._owner_mismatch_exit(0) == 0 and capsys.readouterr().err == ""


def test_c5g_main_wrapper_clears_and_wraps(env, capsys, monkeypatch):
    publish.OWNER_MISMATCH.update({"01ARZ3NDEKTSV4RRFFQ69G5FAV": A})      # leftover from an earlier call
    monkeypatch.setattr(cli, "_main", lambda argv=None: 0)
    assert cli.main([]) == 0
    monkeypatch.setattr(cli, "_main", lambda argv=None: (publish.OWNER_MISMATCH.update({"01ARZ3NDEKTSV4RRFFQ69G5FAV": A}), 0)[1])
    assert cli.main([]) == 7


def test_c5g_occupied_and_mismatch_each_get_a_pair(mismatch, capsys, monkeypatch):
    ulid = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    publish.REFUSED[ulid] = "occupied"
    assert cli._lease_exit([ulid]) == 7
    publish.OWNER_MISMATCH.update({"01ARZ3NDEKTSV4RRFFQ69G5FAW": A})
    assert cli._owner_mismatch_exit(7) == 7
    err = capsys.readouterr().err
    assert f"agora-lease-conflict agora:{ulid}" in err
    assert "agora-uploader-owner agora:01ARZ3NDEKTSV4RRFFQ69G5FAW" in err
    publish.REFUSED[ulid] = "unverified"
    assert cli._owner_mismatch_exit(cli._lease_exit([ulid])) == 8


def test_c5h_push_is_unchanged(env, capsys, monkeypatch):
    """`push` holds the lock itself and never calls `start()`: the mismatch set stays empty."""
    _, sid, _ = _import(capsys)
    monkeypatch.setenv("AGORA_LEASE_OWNER", B)
    code, out, err = run(capsys, "push", "session", sid)
    assert code == 0 and "agora-uploader-owner" not in err and publish.OWNER_MISMATCH == {}


# ---- the continue paths (the write-back and the closing call) --------------------------------


def _headless_exit(claude_lab, capsys, tmp_path, monkeypatch, script):
    a = _import_claude(capsys)
    paths = store.Paths.from_env()
    for ulid in list(store.outbox_ulids(paths)):
        pass
    monkeypatch.delenv("AGORA_UPLOAD")
    monkeypatch.setenv("AGORA_LEASE_OWNER", B)
    lock = _hold(paths, _rec(A))
    monkeypatch.setenv("FAKE_AGENT_SCRIPT", script)
    try:
        headless = Headless(claude_lab, tmp_path, a, "claude")
        headless.wait_for_stderr("agora-agent-session ")
        headless.wait_for_stdout("FAKE-WAITING")
        code = headless.terminate()
    finally:
        lock.close()
    return a, code, headless.stderr()


def test_c5b_continue_write_back_exits_7(claude_lab, capsys, tmp_path, monkeypatch):
    a, code, err = _headless_exit(claude_lab, capsys, tmp_path, monkeypatch,
                                  f"append:ZZMM 一句,wait-file:{tmp_path / 'never'}")
    assert code == 7, err
    _pair(err, a)
    assert "上傳失敗" not in err


def test_c5c_continue_without_new_turns_exits_7(claude_lab, capsys, tmp_path, monkeypatch):
    a, code, err = _headless_exit(claude_lab, capsys, tmp_path, monkeypatch,
                                  f"wait-file:{tmp_path / 'never'}")
    assert code == 7, err
    _pair(err, a)


# ---- C-6, C-7 ---------------------------------------------------------------------------------


def test_c6_inspect_schema_is_unchanged(world, tmp_path, monkeypatch, capsys):
    paths = machine(tmp_path, "m1", monkeypatch)
    ulid = _new(paths)

    def keys():
        assert cli.main(["lease", "inspect", "--session", ulid, "--json"]) == 0
        return set(json.loads(capsys.readouterr().out))
    base = keys()
    monkeypatch.setenv("AGORA_LEASE_OWNER", A)
    assert keys() == base


def test_c7_capabilities_report_the_variable(capsys):
    code = cli.main(["capabilities", "--json"])
    caps = json.loads(capsys.readouterr().out)["capabilities"]
    assert code == 0 and caps["lease_owner_env"] is True
    name = caps["lease_owner_env_name"]
    assert name == "AGORA_LEASE_OWNER" and name.startswith("AGORA_") and name == lease.OWNER_ENV
    assert isinstance(caps["version"], int) and caps["version"] >= 5
    assert fingerprint.capabilities_payload()["capabilities"]["lease_owner_env"] is True


def test_c5_owner_is_recorded_once_per_id(mismatch, monkeypatch):
    """M-1: one dict ID -> owner; the owner is read when the ID is recorded, never re-read."""
    paths = store.Paths.from_env()
    ulid, other = "01ARZ3NDEKTSV4RRFFQ69G5FAV", "01ARZ3NDEKTSV4RRFFQ69G5FAW"
    assert cli._uploaded(paths, ulid) is True
    assert publish.OWNER_MISMATCH == {ulid: A}
    # the lock content turns unreadable between start() and any later read
    monkeypatch.setattr(background, "start", lambda p=None, **kw: background.OWNER_MISMATCH)
    monkeypatch.setattr(background, "uploader_owner", lambda p: None)
    assert cli._uploaded(paths, ulid) is True
    assert cli._uploaded(paths, other) is True
    assert publish.OWNER_MISMATCH == {ulid: A, other: "?"}
