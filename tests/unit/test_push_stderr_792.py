import _guard  # noqa: F401
import re

import pytest

from agora import cache, cli, fingerprint, lease, store
from test_lease_exit_695 import _edit_here, _new, _run, machine, world  # noqa: F401


OFFLINE_LINE_RE = re.compile(r"^agora-remote-offline agora:([0-9A-Z]{26}) rc=-?\d+$")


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
    import shutil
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


def test_capabilities_reports_push_machine_readable_failures():
    caps = fingerprint.capabilities_payload()["capabilities"]
    assert caps["version"] == 12
    assert caps["push_machine_readable_failures"] is True
