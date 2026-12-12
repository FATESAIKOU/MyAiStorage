import _guard

import json
import os
from pathlib import Path
import sys

import pytest

from agora import cli, lease, lease_cli, store
from agora.fingerprint import capabilities_payload

ID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
OTHER = "01ARZ3NDEKTSV4RRFFQ69G5FAW"
FAKE = Path(__file__).resolve().parents[1] / "fakes" / "fake_rclone.py"


def clean_fake_env(monkeypatch):
    for key in list(os.environ):
        if key.startswith("FAKE_RCLONE_") or key == "AGORA_TEST_HOOK_DIR":
            monkeypatch.delenv(key, raising=False)


def fake_drive(monkeypatch, tmp_path):
    """The repository's fake rclone behind the real CLI; returns the session folder."""
    paths = store.Paths.from_env()
    paths.config.mkdir(parents=True, exist_ok=True)
    (paths.config / "config.json").write_text(json.dumps({"folders": {"agora": "root"}}))
    remote = tmp_path / "remote"
    folder = remote / "root" / "sessions" / ID
    folder.mkdir(parents=True)
    (folder / "session.md").write_text("session", encoding="utf-8")
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f'#!/bin/sh\nexec {sys.executable} {FAKE} "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    clean_fake_env(monkeypatch)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    monkeypatch.setenv("AGORA_LEASE_SETTLE", "0")
    monkeypatch.setenv("AGORA_NOW", "1000000")
    monkeypatch.setenv("ANGAREION_IDENTITY", "alice")
    return folder


def test_capability_v5_matches_live_lease(monkeypatch, tmp_path, capsys):
    caps = capabilities_payload()["capabilities"]
    assert caps["version"] >= 5      # #695 PR 2 (C-9) was v5; later PRs bump it
    assert (caps["lease_v1"], caps["pre_write_check"],
            caps["min_ttl"], caps["max_ttl"]) == ("best_effort", True, 600, 3600)
    assert not {"strict_check", "atomic_publish", "new_session_lease_first"} & set(caps)

    folder = fake_drive(monkeypatch, tmp_path)
    assert cli.main(["lease", "inspect", "--session", ID, "--json"]) == 0
    row = json.loads(capsys.readouterr().out)
    assert row["state"] == "free" and row["strict"] is True and row["holder"] is None

    # The capability says lease_v1 works: the same dispatch really acquires one.
    assert cli.main(["lease", "acquire", "--session", ID, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["owner_id"] == "alice" and data["lease_epoch"] == 1
    assert json.loads((folder / "lease.json").read_text())["owner_id"] == "alice"


class Service:
    calls: list[str] = []
    outcome = "unknown"

    def __init__(self, drive):
        Service.calls = []

    def inspect(self, ulid):
        Service.calls.append(ulid)
        state = "unknown" if ulid == ID and Service.outcome == "unknown" else "free"
        return {"session_id": "agora:" + ulid, "state": state, "checked_at": "t",
                "strict": True, "holder": None}

    def change(self, action, ulid, ttl):
        Service.calls.append(ulid)
        if action == "release":
            return {"released": False}
        raise lease.LeaseError("occupied" if action == "acquire" else "lost")


def test_c8_inspect_batch_rows_dedupe_and_unknown(monkeypatch, capsys):
    Service.outcome = "unknown"
    monkeypatch.setattr(lease_cli.lease, "Leases", Service)
    assert cli.main(["lease", "inspect", "--sessions", ID, ID, OTHER, "--json"]) == 8
    out, err = capsys.readouterr()
    assert err.splitlines()[0] == f"agora-lease-unverified agora:{ID}"
    rows = json.loads(out)
    assert [row["session_id"] for row in rows] == ["agora:" + ID, "agora:" + OTHER]
    assert Service.calls == [ID, OTHER], "duplicates are looked at once"
    assert rows[0]["state"] == "unknown" and rows[0]["code"] == "unverified"
    assert rows[0]["checked_at"] == "t" and rows[0]["strict"] is True and rows[0]["holder"] is None
    assert rows[1]["state"] == "free" and "code" not in rows[1]


def test_c8_single_result_is_one_json_object(monkeypatch, capsys):
    Service.outcome = "free"
    monkeypatch.setattr(lease_cli.lease, "Leases", Service)
    assert cli.main(["lease", "inspect", "--session", ID, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "free"


def test_c8_output_is_valid_json_without_json_flag(monkeypatch, capsys):
    # PM ruling J-695-22: no dict repr on stdout, whether or not --json is given.
    Service.outcome = "free"
    monkeypatch.setattr(lease_cli.lease, "Leases", Service)
    assert cli.main(["lease", "inspect", "--session", ID]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "free"


@pytest.mark.parametrize("action, expected, prefix, code", [
    ("acquire", 7, "conflict", "occupied"),
    ("renew", 7, "conflict", "lost"),
])
def test_c8_conflict_codes(monkeypatch, capsys, action, expected, prefix, code):
    Service.outcome = "free"
    monkeypatch.setattr(lease_cli.lease, "Leases", Service)
    assert cli.main(["lease", action, "--session", ID, "--json"]) == expected
    out, err = capsys.readouterr()
    assert err.splitlines()[0] == f"agora-lease-{prefix} agora:{ID}"
    assert json.loads(out)["code"] == code


def test_c8_release_mismatch_is_success(monkeypatch, capsys):
    monkeypatch.setattr(lease_cli.lease, "Leases", Service)
    assert cli.main(["lease", "release", "--session", ID, "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"released": False}


def test_c8_input_errors_exit_2(monkeypatch, capsys):
    class Never:
        def __init__(self, drive):
            raise AssertionError("must not reach Drive for an input error")

    monkeypatch.setattr(lease_cli.lease, "Leases", Never)
    assert cli.main(["lease", "inspect", "--session", "not-a-ulid", "--json"]) == 2
    assert "invalid session ID" in capsys.readouterr().err
    assert cli.main(["lease", "acquire", "--session", ID, "--ttl", "599"]) == 2
    assert "invalid ttl" in capsys.readouterr().err
    with pytest.raises(SystemExit) as excinfo:
        cli.main(["lease", "inspect"])
    assert excinfo.value.code == 2


def test_c8_unknown_lease_read_is_unverified_over_the_cli(monkeypatch, tmp_path, capsys):
    folder = fake_drive(monkeypatch, tmp_path)
    (folder / "lease.json").write_text("{not json", encoding="utf-8")
    assert cli.main(["lease", "acquire", "--session", ID, "--json"]) == 8
    out, err = capsys.readouterr()
    assert err.splitlines()[0] == f"agora-lease-unverified agora:{ID}"
    assert json.loads(out)["code"] == "unverified"
    assert json.loads(out)["state"] == "unknown"


def test_inspect_of_a_missing_session_is_not_free_or_acquirable(monkeypatch, tmp_path, capsys):
    folder = fake_drive(monkeypatch, tmp_path)
    (folder / "session.md").unlink()
    assert cli.main(["lease", "inspect", "--session", ID, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "missing"
    assert cli.main(["lease", "acquire", "--session", ID, "--json"]) == 8
    assert "agora-lease-unverified" in capsys.readouterr().err
