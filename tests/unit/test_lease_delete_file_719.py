"""#719: `Drive.delete_file` is the narrow way to the lease file's `rclone deletefile`.

The lease code used to reach into `Drive._run` directly. These tests pin the argv the
new method runs through the repository's fake rclone (`calls.log`) to the one the lease
release has always run, and check the release really goes through it.
"""

import _guard

import json
import socket
import sys
from pathlib import Path

import pytest

from agora import lease, store

ID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
FAKE = Path(__file__).resolve().parents[1] / "fakes" / "fake_rclone.py"


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A fake Drive with one session folder, behind the real `store.Drive`."""
    paths = store.Paths.from_env()
    paths.config.mkdir(parents=True, exist_ok=True)
    (paths.config / "config.json").write_text(json.dumps({"folders": {"agora": "root"}}),
                                              encoding="utf-8")
    remote = tmp_path / "remote"
    folder = remote / "root" / "sessions" / ID
    folder.mkdir(parents=True)
    (folder / "session.md").write_text("session", encoding="utf-8")
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f'#!/bin/sh\nexec {sys.executable} {FAKE} "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_LEASE_SETTLE", "0")
    return paths, folder, remote


def _calls(remote: Path) -> list[list[str]]:
    log = remote.parent / "calls.log"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _delete_argv(paths: store.Paths) -> list[str]:
    """The whole rclone argv, global flags included: what `lease.py:310` used to run."""
    return ["--config", str(paths.config / "rclone.conf"), "--ask-password=false",
            "--drive-root-folder-id", "root", "deletefile",
            f"gdrive:sessions/{ID}/lease.json"]


def _lease() -> dict:
    return {
        "version": 1,
        "session_id": "agora:" + ID,
        "owner_id": "alice",
        "host": socket.gethostname(),
        "agent": None,
        "started_at": "1970-01-12T13:46:40Z",
        "expires_at": "1970-01-12T13:56:40Z",
        "ttl": 600,
        "lease_epoch": 1,
    }


def test_delete_file_runs_the_exact_rclone_deletefile(world):
    paths, folder, remote = world
    (folder / "lease.json").write_text(json.dumps(_lease()), encoding="utf-8")

    store.Drive(paths).delete_file(f"gdrive:sessions/{ID}/lease.json")

    assert not (folder / "lease.json").exists()
    assert _calls(remote) == [_delete_argv(paths)], "delete_file 的 argv 要與原本逐位元相同"


def test_release_deletes_the_lease_through_delete_file(world, monkeypatch):
    paths, folder, remote = world
    (folder / "lease.json").write_text(json.dumps(_lease()), encoding="utf-8")
    monkeypatch.setenv("ANGAREION_IDENTITY", "alice")
    monkeypatch.setenv("AGORA_NOW", "1000000")

    result = lease.Leases(store.Drive(paths), waiter=lambda _: None).change("release", ID)

    assert result == {"released": True}
    assert not (folder / "lease.json").exists()
    deletes = [c for c in _calls(remote) if "deletefile" in c]
    assert deletes == [_delete_argv(paths)], "release 要經 delete_file，且 argv 不變"
