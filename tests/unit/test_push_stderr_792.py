import _guard  # noqa: F401
import re
import shutil

import pytest

from agora import cache, cli, fingerprint, header as h, lease, publish, store
from test_lease_exit_695 import (  # noqa: F401
    ME, NOW, OTHER, _edit_here, _header, _new, _run, _write_lease, machine, world,
)


OFFLINE_LINE_RE = re.compile(r"^agora-remote-offline agora:([0-9A-Z]{26}) rc=-?\d+$")


@pytest.fixture(autouse=True)
def _fake_rclone_is_offline(monkeypatch):
    monkeypatch.setattr(store, "OFFLINE_WORDS", store.OFFLINE_WORDS + ("injected failure",))


def test_push_offline_without_mark_prints_remote_offline_and_exits_2(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    capsys.readouterr()

    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == cli.EXIT_ERROR == 2, err
    offline_lines = [line for line in err.splitlines() if line.startswith("agora-remote-offline ")]
    assert len(offline_lines) == 1, err
    m = OFFLINE_LINE_RE.fullmatch(offline_lines[0])
    assert m and m.group(1) == ulid, err
    assert "hi" not in err


def test_push_offline_with_mark_prints_remote_offline_and_exits_8(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    lease.mark_seen(a, ulid)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    capsys.readouterr()

    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == cli.EXIT_LEASE_UNVERIFIED == 8, err
    offline_lines = [line for line in err.splitlines() if line.startswith("agora-remote-offline ")]
    assert len(offline_lines) == 1, err
    assert OFFLINE_LINE_RE.fullmatch(offline_lines[0])
    assert f"agora-lease-unverified agora:{ulid}" in err.splitlines()


def test_push_offline_multiple_ids_one_line_each(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    u1 = _new(a)
    u2 = _new(a)
    cache.pull(a, [u1, u2], {})
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    capsys.readouterr()

    code, _, err = _run(capsys, "push", "session", f"agora:{u1}", f"agora:{u2}")
    assert code == cli.EXIT_ERROR == 2, err
    offline_lines = [line for line in err.splitlines() if line.startswith("agora-remote-offline ")]
    assert len(offline_lines) == 2, err
    seen_ids = {OFFLINE_LINE_RE.fullmatch(line).group(1) for line in offline_lines}
    assert seen_ids == {u1, u2}


def test_push_directed_look_failure_prints_remote_offline(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    u1 = _new(a)
    u2 = _new(a)
    cache.pull(a, [u1, u2], {})
    # Remove u2 from Drive so listing does not have u2, then fail directed look for u2.
    for p in world.rglob(u2):
        if p.is_dir():
            shutil.rmtree(p)
            break
    monkeypatch.setenv("FAKE_RCLONE_FAIL", u2)
    capsys.readouterr()

    code, _, err = _run(capsys, "push", "session", "--not-exist-upload", f"agora:{u2}")
    assert code == cli.EXIT_ERROR == 2, err
    offline_lines = [line for line in err.splitlines() if line.startswith("agora-remote-offline ")]
    assert len(offline_lines) == 1, err
    m = OFFLINE_LINE_RE.fullmatch(offline_lines[0])
    assert m and m.group(1) == u2


def test_push_outbox_still_present_prints_upload_failed(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _edit_here(a, ulid)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copy")
    capsys.readouterr()

    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == cli.EXIT_ERROR == 2, err
    failed_lines = [line for line in err.splitlines() if line.startswith("agora-upload-failed ")]
    assert failed_lines == [f"agora-upload-failed agora:{ulid}"], err


def test_c797_3_batch_copy_offline(
    world, tmp_path, monkeypatch, capsys
):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _edit_here(a, ulid)                    # 這筆進 outbox，交給批次上傳
    calls = []
    def fail_copy(*args, **kwargs):
        calls.append(1)
        raise store.StoreError("injected failure", returncode=1)
    monkeypatch.setattr(store, "_copy_batch", fail_copy)
    capsys.readouterr()

    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert calls
    assert code == cli.EXIT_ERROR == 2, err
    lines = err.splitlines()
    assert lines.count(f"agora-upload-failed agora:{ulid}") == 1, err
    assert lines.count(f"agora-remote-offline agora:{ulid} rc=1") == 1, err


def test_capabilities_reports_push_machine_readable_failures():
    caps = fingerprint.capabilities_payload()["capabilities"]
    assert caps["version"] >= 12
    assert caps["push_machine_readable_failures"] is True


def test_push_chunked_list_one_failure_without_mark_prints_remote_offline_and_exits_2(
    world, tmp_path, monkeypatch, capsys
):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    # Directed list_one for `ulid` fails after whole-library listing succeeds.
    monkeypatch.setenv("FAKE_RCLONE_FAIL", f"sessions/{ulid}")
    capsys.readouterr()

    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == cli.EXIT_ERROR == 2, err
    offline_lines = [line for line in err.splitlines() if line.startswith("agora-remote-offline ")]
    assert len(offline_lines) == 1, err
    m = OFFLINE_LINE_RE.fullmatch(offline_lines[0])
    assert m and m.group(1) == ulid, err


def test_push_chunked_list_one_failure_with_mark_prints_remote_offline_and_exits_8(
    world, tmp_path, monkeypatch, capsys
):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    lease.mark_seen(a, ulid)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", f"sessions/{ulid}")
    capsys.readouterr()

    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == cli.EXIT_LEASE_UNVERIFIED == 8, err
    offline_lines = [line for line in err.splitlines() if line.startswith("agora-remote-offline ")]
    assert len(offline_lines) == 1, err
    m = OFFLINE_LINE_RE.fullmatch(offline_lines[0])
    assert m and m.group(1) == ulid, err
    assert f"agora-lease-unverified agora:{ulid}" in err.splitlines()


def test_push_md_only_managed_directed_look_failure_prints_remote_offline_and_exits_8(
    world, tmp_path, monkeypatch, capsys
):
    a = machine(tmp_path, "a", monkeypatch)
    # A merge has no raw at all: the push is session.md alone, through `lease._look`.
    ulid = h.new_ulid()
    folder = store.stage(a, _header(ulid, "只有 md"), "## user\n只有 md\n", None)
    store.remember(a, folder)
    assert store.upload_batch(store.Drive(a), a) == []
    cache.pull(a, [ulid], {})
    lease.mark_seen(a, ulid)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", f"sessions/{ulid}")
    capsys.readouterr()

    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == cli.EXIT_LEASE_UNVERIFIED == 8, err
    offline_lines = [line for line in err.splitlines() if line.startswith("agora-remote-offline ")]
    assert len(offline_lines) == 1, err
    m = OFFLINE_LINE_RE.fullmatch(offline_lines[0])
    assert m and m.group(1) == ulid, err
    assert f"agora-lease-unverified agora:{ulid}" in err.splitlines()


def test_push_mirror_copy_failure_prints_remote_offline_and_exits_2(
    world, tmp_path, monkeypatch, capsys
):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copy")
    capsys.readouterr()

    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == cli.EXIT_ERROR == 2, err
    offline_lines = [line for line in err.splitlines() if line.startswith("agora-remote-offline ")]
    assert len(offline_lines) == 1, err
    m = OFFLINE_LINE_RE.fullmatch(offline_lines[0])
    assert m and m.group(1) == ulid, err


def test_push_fresh_drive_refusal_prints_remote_offline_and_exits_2(
    world, tmp_path, monkeypatch, capsys
):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    # Remove sessions/ on Drive so listing is None and --not-exist-upload calls _fresh_drive.
    for p in world.rglob("sessions"):
        if p.is_dir():
            shutil.rmtree(p)
            break
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--dirs-only")
    capsys.readouterr()

    code, _, err = _run(capsys, "push", "session", "--not-exist-upload", f"agora:{ulid}")
    assert code == cli.EXIT_ERROR == 2, err
    offline_lines = [line for line in err.splitlines() if line.startswith("agora-remote-offline ")]
    assert len(offline_lines) == 1, err
    m = OFFLINE_LINE_RE.fullmatch(offline_lines[0])
    assert m and m.group(1) == ulid, err


def test_push_non_offline_store_error_does_not_print_remote_offline(
    world, tmp_path, monkeypatch, capsys
):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    # rc=0 undecodable reply -> classify() returns "other", not "offline"
    monkeypatch.setattr(
        store,
        "_listing_with_md5",
        lambda drive: store.StoreError("rclone 的輸出不是可解碼的 UTF-8 文字（讀不懂，沒有定論）"),
    )
    capsys.readouterr()

    # #789 之後 plain push 會略過整庫列表（定向 look），這裡要的是「整庫列表回非離線錯」那條路徑
    code, _, err = _run(capsys, "push", "session", "--not-exist-upload", f"agora:{ulid}")
    assert code == cli.EXIT_ERROR == 2, err
    assert not any(line.startswith("agora-remote-offline ") for line in err.splitlines()), err


def test_push_outbox_listing_failure_is_not_re_listed_and_prints_upload_failed(
    world, tmp_path, monkeypatch, capsys
):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _edit_here(a, ulid)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    capsys.readouterr()

    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == cli.EXIT_ERROR == 2, err
    lines = err.splitlines()
    assert lines.count(f"agora-upload-failed agora:{ulid}") == 1, err
    assert lines.count(f"agora-remote-offline agora:{ulid} rc=1") == 1, err
    assert (a.outbox / ulid).is_dir(), "the entry waits in the outbox"


def test_push_deadline_exceeded_does_not_print_remote_offline_and_exits_11(
    world, tmp_path, monkeypatch, capsys
):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    monkeypatch.setattr(
        store,
        "_push_chunked",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            store.DeadlineExceeded("逾時", op="列表", budget=1.0, elapsed=2.0)
        ),
    )
    capsys.readouterr()

    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == cli.EXIT_DEADLINE == 11, err
    assert not any(line.startswith("agora-remote-offline ") for line in err.splitlines()), err
    assert not any(line.startswith("agora-upload-failed ") for line in err.splitlines()), err


def test_push_occupied_refusal_prints_no_upload_failed(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _write_lease(world, ulid, OTHER, NOW + 300)
    _edit_here(a, ulid)
    capsys.readouterr()

    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == cli.EXIT_LEASE_CONFLICT == 7, err
    lines = err.splitlines()
    assert f"agora-lease-conflict agora:{ulid}" in lines, err
    assert not any(line.startswith("agora-upload-failed ") for line in lines), err


def test_push_lost_refusal_prints_no_upload_failed(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _write_lease(world, ulid, ME, NOW - 30)        # expired 30 s ago; still inside the slack
    _edit_here(a, ulid)
    capsys.readouterr()

    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == cli.EXIT_LEASE_CONFLICT == 7, err
    lines = err.splitlines()
    assert f"agora-lease-conflict agora:{ulid}" in lines, err
    assert not any(line.startswith("agora-upload-failed ") for line in lines), err


def test_push_stale_base_refusal_prints_no_upload_failed(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    lease.mark_seen(a, ulid)                       # managed, so the base check applies
    b = machine(tmp_path, "b", monkeypatch)
    cache.pull(b, [ulid], {})
    folder = store.stage(b, _header(ulid, "B 先"), "## user\nB 先\n", b'{"v": 2}',
                         update=True, kind="continue")
    store.remember(b, folder)
    assert store.upload_batch(store.Drive(b), b) == []
    a = machine(tmp_path, "a", monkeypatch)
    _edit_here(a, ulid)                            # built on the version Drive no longer has
    capsys.readouterr()

    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == cli.EXIT_LEASE_CONFLICT == 7, err
    lines = err.splitlines()
    assert f"agora-lease-conflict agora:{ulid}" in lines, err
    assert not any(line.startswith("agora-upload-failed ") for line in lines), err


def test_push_fresh_drive_directed_sessions_look_failure_prints_remote_offline_and_keeps_rc(
    world, tmp_path, monkeypatch, capsys
):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    # No sessions/ at all: the listing is None, so --not-exist-upload asks `_fresh_drive`.
    for p in world.rglob("sessions"):
        if p.is_dir():
            shutil.rmtree(p)
            break
    # The root and both --dirs-only listings still answer; only the look at sessions/ itself fails.
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "gdrive:sessions/")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_RC", "7")
    capsys.readouterr()

    code, _, err = _run(capsys, "push", "session", "--not-exist-upload", f"agora:{ulid}")
    assert code == cli.EXIT_ERROR == 2, err
    offline_lines = [line for line in err.splitlines() if line.startswith("agora-remote-offline ")]
    assert offline_lines == [f"agora-remote-offline agora:{ulid} rc=7"], err


def test_push_late_outbox_entry_prints_upload_failed_from_is_dir_only(
    world, tmp_path, monkeypatch, capsys
):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})

    def late_push_outbox(drive, paths, warn=store.warn, notices=False, *, selected=None):
        _edit_here(a, ulid)        # lands after push's staged/left snapshot
        return []

    monkeypatch.setattr(store, "push_outbox", late_push_outbox)
    monkeypatch.setattr(store, "upload_batch", lambda *args, **kwargs: [])
    # Exercise the locked outbox snapshot and late-arrival path.
    monkeypatch.setattr(store, "session_has_pending", lambda *args: True)
    capsys.readouterr()

    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == cli.EXIT_ERROR == 2, err
    lines = err.splitlines()
    assert lines.count(f"agora-upload-failed agora:{ulid}") == 1, err
    assert not any(line.startswith("agora-remote-offline ") for line in lines), err


@pytest.mark.parametrize("managed", [False, True])
def test_c797_1_2_batch_look_offline(world, tmp_path, monkeypatch, capsys, managed):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _edit_here(a, ulid)
    if managed:
        lease.mark_seen(a, ulid)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    capsys.readouterr()
    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    lines = err.splitlines()
    marker = f"agora-remote-offline agora:{ulid} rc=1"
    assert code == (8 if managed else 2), err
    assert lines.count(marker) == 1, err
    other = f"agora-lease-unverified agora:{ulid}" if managed else f"agora-upload-failed agora:{ulid}"
    assert lines.index(marker) < next(i for i, line in enumerate(lines) if line.startswith(other))
    assert (a.outbox / ulid).is_dir()
    if managed:
        assert not any(line.startswith("agora-upload-failed ") for line in lines)


@pytest.mark.parametrize("branch", ["9a", "9b", "9c", "9d", "9e", "9f", "9g"])
def test_c797_9_branches(world, tmp_path, monkeypatch, capsys, branch):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _edit_here(a, ulid)
    error = store.StoreError("injected failure", returncode=1)
    calls = []
    if branch in ("9a", "9c"):
        original = store._confirmation_look
        target = 2 if branch == "9a" else 3
        def look(*args, **kwargs):
            calls.append(1)
            return store._Look(None, {}, error) if len(calls) == target else original(*args, **kwargs)
        monkeypatch.setattr(store, "_confirmation_look", look)
    elif branch in ("9b", "9d", "9g"):
        monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)
        original = store._listing_with_md5
        target = {"9b": 2, "9d": 3, "9g": 1}[branch]
        def listing(*args, **kwargs):
            calls.append(1)
            return error if len(calls) == target else original(*args, **kwargs)
        monkeypatch.setattr(store, "_listing_with_md5", listing)
    else:
        original = store._copy_batch
        target = 1
        def copy(drive, paths, names, **kwargs):
            is_session = all(name.endswith('/session.md') for name in names)
            if is_session == (branch == "9f"):
                calls.append(1)
                raise error
            return original(drive, paths, names, **kwargs)
        monkeypatch.setattr(store, "_copy_batch", copy)
    capsys.readouterr()
    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    lines = err.splitlines()
    assert len(calls) >= target
    assert code == 2, err
    assert lines.count(f"agora-remote-offline agora:{ulid} rc=1") == 1, err
    assert lines.count(f"agora-upload-failed agora:{ulid}") == 1, err
    assert (a.outbox / ulid).is_dir()


def test_c797_4_gate_offline_cause_is_noted(world, tmp_path, monkeypatch):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    for cause, expected in [(store.StoreError("injected failure", returncode=7), 7),
                            (store.StoreError("other", returncode=1), None), (None, None)]:
        publish.OFFLINE.clear()
        refusal = publish._Refusal("unverified", "unverified")
        refusal.__cause__ = cause
        monkeypatch.setattr(lease, "gate", lambda *args: {ulid: (True, None, refusal)})
        publish.refuse(store.Drive(a), a, [(ulid, {})], set())
        assert publish.OFFLINE.get(ulid) == expected


@pytest.mark.parametrize("managed", [False, True])
def test_c797_5_other_failure_no_offline_line(world, tmp_path, monkeypatch, capsys, managed):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _edit_here(a, ulid)
    if managed:
        lease.mark_seen(a, ulid)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", "other failure")
    capsys.readouterr()
    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == (8 if managed else 2)
    assert "agora-remote-offline " not in err


def test_c797_6_listing_branch_one_line(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _edit_here(a, ulid)
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    capsys.readouterr()
    _, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert err.splitlines().count(f"agora-remote-offline agora:{ulid} rc=1") == 1


def test_c797_7_offline_note_does_not_leak(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _edit_here(a, ulid)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    _run(capsys, "push", "session", f"agora:{ulid}")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", "other failure")
    _, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert "agora-remote-offline " not in err


@pytest.mark.parametrize("managed", [False, True])
def test_c797_8_drain_unchanged(world, tmp_path, monkeypatch, capsys, managed):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _edit_here(a, ulid)
    if managed:
        lease.mark_seen(a, ulid)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    capsys.readouterr()
    code, _, err = _run(capsys, "push", "session", "--all")
    assert code == 13, err
    assert "agora-remote-offline " not in err


@pytest.mark.parametrize("success", [False, True])
def test_c797_10_11_second_round(world, tmp_path, monkeypatch, capsys, success):
    a = machine(tmp_path, "a", monkeypatch)
    u, v = _new(a), _new(a)
    cache.pull(a, [u, v], {})
    _edit_here(a, u)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    original = store.push_outbox
    def first(*args, **kwargs):
        result = original(*args, **kwargs)
        _edit_here(a, v)
        monkeypatch.delenv("FAKE_RCLONE_FAIL")
        if not success:
            def fail(*args, **kwargs):
                raise store.StoreError("other failure", returncode=1)
            monkeypatch.setattr(store, "_copy_batch", fail)
        return result
    monkeypatch.setattr(store, "push_outbox", first)
    capsys.readouterr()
    code, _, err = _run(capsys, "push", "session", f"agora:{u}", f"agora:{v}")
    assert code == (0 if success else 2), err
    assert "agora-remote-offline " not in err
    assert (a.outbox / u).is_dir() != success
    assert (a.outbox / v).is_dir() != success
    for ulid in (u, v):
        assert (f"agora-upload-failed agora:{ulid}" in err.splitlines()) != success


def test_c797_note_missing_rc_and_non_error(monkeypatch):
    publish.OFFLINE.clear()
    monkeypatch.setattr(store, "classify", lambda err: "offline")
    publish.note_offline(["item"], store.StoreError("offline"))
    assert publish.OFFLINE == {"item": -1}
    publish.note_offline(["ignored"], None)
    assert "ignored" not in publish.OFFLINE
