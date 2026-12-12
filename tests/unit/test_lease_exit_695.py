"""#695 PR 2 stage 3: exit 7/8 (C-8), `search --json` lock authority and the strict cap (C-9),
and capability version 5. Each refusal is produced by the real gate on a fake Drive; the
two machines and the clock are as in test_lease_publish_695.py. Nothing reaches real Drive.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import json
import socket
import sys
from pathlib import Path

import pytest

from agora import cache, cli, fingerprint, header as h, lease, publish, store

FAKE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"
NOW = 1_800_000_000
ME = "impl-owner-w1-1"
OTHER = "other-owner-w2-1"


@pytest.fixture
def world(tmp_path, monkeypatch):
    remote = tmp_path / "remote"
    remote.mkdir()
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    monkeypatch.setenv("AGORA_LEASE_SETTLE", "0")
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    publish.REFUSED.clear()
    return remote


def machine(tmp_path, name, monkeypatch, identity=ME) -> store.Paths:
    root = tmp_path / name
    for sub in ("config", "cache", "state"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AGORA_CONFIG", str(root / "config"))
    monkeypatch.setenv("AGORA_CACHE_DIR", str(root / "cache"))
    monkeypatch.setenv("AGORA_STATE_DIR", str(root / "state"))
    if identity is None:
        monkeypatch.delenv("ANGAREION_IDENTITY", raising=False)
    else:
        monkeypatch.setenv("ANGAREION_IDENTITY", identity)
    return store.Paths.from_env()


def _header(ulid: str, title: str, tags=None) -> dict:
    return {"type": "Session", "title": title, "tags": tags or [], "id": f"agora:{ulid}", "refs": [],
            "case": None,
            "agora": {"header": 2, "created_at": "2026-10-02T00:00:00Z",
                      "updated_at": "2026-10-02T00:00:00Z", "relation": "import", "parents": [],
                      "source": {"agent": "opencode", "session_id": f"ses_{ulid}",
                                 "created_at": "2026-10-01T00:00:00Z"}}}


def _new(paths, title="第一版") -> str:
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, title), f"## user\n{title}\n", b'{"v": 1}')
    store.remember(paths, folder)
    assert store.upload_batch(store.Drive(paths), paths) == []
    return ulid


def _write_lease(remote: Path, ulid: str, owner: str, expires: float) -> None:
    data = {"version": 1, "session_id": f"agora:{ulid}", "owner_id": owner, "host": socket.gethostname(),
            "agent": None, "started_at": lease.timestamp(expires - 600), "expires_at": lease.timestamp(expires),
            "ttl": 600, "lease_epoch": 1}
    (remote / "agora" / "sessions" / ulid / "lease.json").write_text(json.dumps(data), encoding="utf-8")


def _ulid_of_first(paths) -> str:
    return next(p.name for p in (paths.mirror).iterdir() if p.is_dir())


def _run(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


# --- T-8: exit codes and the C-8 lines --------------------------------------------------


def test_a_push_refused_by_another_holder_exits_7_with_the_marker_first(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _write_lease(world, ulid, OTHER, NOW + 300)
    capsys.readouterr()
    code, out, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == cli.EXIT_LEASE_CONFLICT == 7, err
    lines = err.splitlines()
    at = lines.index(f"agora-lease-conflict agora:{ulid}")
    assert json.loads(lines[at + 1]) == {"id": f"agora:{ulid}", "code": "occupied"}


def test_a_lease_with_no_identity_exits_8_with_the_unverified_marker(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _write_lease(world, ulid, OTHER, NOW + 300)
    a = machine(tmp_path, "a", monkeypatch, identity=None)
    capsys.readouterr()
    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == cli.EXIT_LEASE_UNVERIFIED == 8, err
    lines = err.splitlines()
    at = lines.index(f"agora-lease-unverified agora:{ulid}")
    assert json.loads(lines[at + 1])["code"] == "unverified"


def test_a_mixed_push_names_only_the_refused_id_and_exits_with_its_code(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    held = _new(a, "被占住")
    free = _new(a, "沒人占")
    cache.pull(a, [held, free], {})
    _write_lease(world, held, OTHER, NOW + 300)
    capsys.readouterr()
    code, out, err = _run(capsys, "push", "session", f"agora:{held}", f"agora:{free}")
    assert code == 7, err
    lines = [line for line in err.splitlines() if line.startswith("agora-lease-")]
    assert lines == [f"agora-lease-conflict agora:{held}"], err


def test_when_both_codes_occur_8_wins(world, tmp_path, monkeypatch, capsys):
    """C-8 aggregation: an unknown answer is the one to look at first, so it wins over 7."""
    a = machine(tmp_path, "a", monkeypatch)
    publish.REFUSED.update({"01HZ0000000000000000000001": "occupied", "01HZ0000000000000000000002": "unverified"})
    assert cli._lease_exit(["agora:01HZ0000000000000000000001", "agora:01HZ0000000000000000000002"]) == 8
    capsys.readouterr()
    publish.REFUSED.clear()
    assert cli._lease_exit(["agora:01HZ0000000000000000000001"]) is None, "nothing refused, nothing to say"


def test_a_stale_base_refusal_on_save_exits_7(world, tmp_path, monkeypatch, capsys):
    """The save path (`_emit`): an update refused as stale-base is exit 7, not the old exit 3."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    lease.mark_seen(a, ulid)
    b = machine(tmp_path, "b", monkeypatch)
    cache.pull(b, [ulid], {})
    folder = store.stage(b, _header(ulid, "B 先"), "## user\nB 先\n", b'{"v": 2}', update=True, kind="continue")
    store.remember(b, folder)
    assert store.upload_batch(store.Drive(b), b) == []

    a = machine(tmp_path, "a", monkeypatch)
    folder = store.stage(a, _header(ulid, "A 後"), "## user\nA 後\n", b'{"v": 2}', update=True, kind="continue")
    store.remember(a, folder)
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert publish.REFUSED.get(ulid) == "stale-base"
    code = cli._emit((f"agora:{ulid}", False))
    assert code == 7
    assert f"agora-lease-conflict agora:{ulid}" in capsys.readouterr().err.splitlines()


def test_the_refusals_of_one_command_do_not_leak_into_the_next(world, tmp_path, monkeypatch, capsys):
    publish.REFUSED["01HZ0000000000000000000009"] = "occupied"
    code, out, _ = _run(capsys, "capabilities", "--json")
    assert code == 0
    assert publish.REFUSED == {}


# --- C-9: search --json lock authority and the strict cap -------------------------------


def _staged_on_drive(paths, title: str) -> str:
    return _new(paths, title)


def test_plain_search_json_says_its_lock_is_a_hint(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    _staged_on_drive(a, "提示")
    code, out, _ = _run(capsys, "search", "session", "--json", "--no-sync")
    rows = json.loads(out)
    assert code == 0 and rows
    assert {r["lock_authority"] for r in rows} == {"hint"}
    assert {r["checked_at"] for r in rows} == {None}


def test_strict_search_reads_a_held_lease_into_locked_by(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _staged_on_drive(a, "被占住的")
    _write_lease(world, ulid, OTHER, NOW + 300)
    code, out, err = _run(capsys, "search", "session", "--strict", "--json")
    row = next(r for r in json.loads(out) if r["id"] == f"agora:{ulid}")
    assert code == 0, err
    assert row["lock_authority"] == "strict" and row["checked_at"] is not None
    assert row["locked"] is True
    assert row["locked_by"]["owner_id"] == OTHER
    assert row["locked_by"]["host"] == socket.gethostname()
    assert row["locked_by"]["epoch"] == 1
    assert row["locked_by"]["expires_at"] == lease.timestamp(NOW + 300)


def test_strict_search_with_a_lease_it_cannot_read_says_null_not_free(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    _staged_on_drive(a, "讀不到的")
    _write_lease(world, _ulid_of_first(a), OTHER, NOW + 300)
    monkeypatch.setattr(lease, "read_holder", lambda drive, ulid: (_ for _ in ()).throw(store.StoreError("unreadable")))
    code, out, _ = _run(capsys, "search", "session", "--strict", "--json")
    rows = json.loads(out)
    assert code == 0
    assert {r["lock_authority"] for r in rows} == {None}
    assert {r["checked_at"] for r in rows} == {None}


def test_strict_search_checks_only_the_first_rows_and_says_how_many_it_left(world, tmp_path, monkeypatch, capsys):
    """C-9 cap. The limit is patched down to 2 so four sessions show it; the real value is 100."""
    a = machine(tmp_path, "a", monkeypatch)
    for title in ("一", "二", "三", "四"):
        _staged_on_drive(a, title)
    monkeypatch.setattr(cli, "SEARCH_LEASE_LIMIT", 2)
    code, out, err = _run(capsys, "search", "session", "--strict", "--json")
    rows = json.loads(out)
    assert code == 0 and len(rows) == 4
    assert [r["lock_authority"] for r in rows] == ["strict", "strict", None, None]
    assert [r["checked_at"] is None for r in rows] == [False, False, True, True]
    assert "--strict 只查前 2 筆租約，另 2 筆沒查" in err


def test_the_real_strict_cap_is_one_hundred():
    assert cli.SEARCH_LEASE_LIMIT == 100


# --- T-9: capability version 5 ------------------------------------------------------------


def test_capabilities_version_5_with_the_publish_check_on(world, capsys):
    code, out, _ = _run(capsys, "capabilities", "--json")
    caps = json.loads(out)["capabilities"]
    assert code == 0
    assert isinstance(caps["version"], int) and caps["version"] >= 5
    assert caps["pre_write_check"] is True
    assert caps["lease_v1"] == "best_effort" and caps["min_ttl"] == 600 and caps["max_ttl"] == 3600
    assert fingerprint.capabilities_payload()["capabilities"]["version"] >= 5


# --- C-7 through `cli.main`: offline with a mark is 8; offline with none is the existing path -----


def _offline_publish(paths, ulid) -> None:
    """A round that cannot list Drive (`lsjson` fails), with the update staged here first."""
    _edit_here(paths, ulid)
    assert store.upload_batch(store.Drive(paths), paths) == [ulid]


def _edit_here(paths, ulid) -> None:
    folder = store.stage(paths, _header(ulid, "離線改"), "## user\n離線改\n", b'{"v": 2}', update=True, kind="continue")
    store.remember(paths, folder)


def test_an_offline_save_with_a_mark_exits_8_and_says_so(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    lease.mark_seen(a, ulid)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    _offline_publish(a, ulid)
    capsys.readouterr()
    code = cli._emit((f"agora:{ulid}", False))
    err = capsys.readouterr().err
    assert code == cli.EXIT_LEASE_UNVERIFIED == 8, err
    lines = err.splitlines()
    at = lines.index(f"agora-lease-unverified agora:{ulid}")
    assert json.loads(lines[at + 1]) == {"id": f"agora:{ulid}", "code": "unverified"}


def test_an_offline_save_without_a_mark_is_the_existing_wait_exit_3(world, tmp_path, monkeypatch, capsys):
    """Without the mark nothing new is said: the update waits in the outbox, exit 3 as on main."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    _offline_publish(a, ulid)
    capsys.readouterr()
    code = cli._emit((f"agora:{ulid}", False))
    err = capsys.readouterr().err
    assert code == cli.EXIT_IN_OUTBOX == 3, err
    assert "agora-lease-" not in err


def test_an_offline_push_with_a_mark_exits_8_through_main(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    lease.mark_seen(a, ulid)
    (a.mirror / ulid / "session.md").write_text(
        (a.mirror / ulid / "session.md").read_text(encoding="utf-8") + "\n離線編輯\n", encoding="utf-8")
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    capsys.readouterr()
    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == cli.EXIT_LEASE_UNVERIFIED == 8, err
    lines = err.splitlines()
    at = lines.index(f"agora-lease-unverified agora:{ulid}")
    assert json.loads(lines[at + 1])["code"] == "unverified"


def test_an_offline_push_without_a_mark_exits_as_on_main(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    (a.mirror / ulid / "session.md").write_text(
        (a.mirror / ulid / "session.md").read_text(encoding="utf-8") + "\n離線編輯\n", encoding="utf-8")
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    capsys.readouterr()
    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == 2, err
    assert "agora-lease-" not in err


def test_an_offline_push_of_a_staged_update_with_a_mark_exits_8_through_main(world, tmp_path, monkeypatch, capsys):
    """The staged update (what `edit` leaves in the outbox) pushed through `cli.main`: 8 and the marker."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    lease.mark_seen(a, ulid)
    _edit_here(a, ulid)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    capsys.readouterr()
    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == cli.EXIT_LEASE_UNVERIFIED == 8, err
    lines = err.splitlines()
    at = lines.index(f"agora-lease-unverified agora:{ulid}")
    assert json.loads(lines[at + 1])["code"] == "unverified"
    assert (a.outbox / ulid).is_dir(), "the entry waits in the outbox"


def test_a_chunked_push_whose_directed_look_fails_with_a_mark_is_8_and_without_one_is_as_on_main(
        world, tmp_path, monkeypatch, capsys):
    """C-7 at the mirror push (`_push_chunked`): the listing works, the session's own look does not.
    With a mark it is 8 and the marker says so; without one the push fails as on main (exit 2)."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    (a.mirror / ulid / "session.md").write_text(
        (a.mirror / ulid / "session.md").read_text(encoding="utf-8") + "\n離線編輯\n", encoding="utf-8")
    monkeypatch.setenv("FAKE_RCLONE_FAIL", ulid)     # only this session's own look fails
    lease.mark_seen(a, ulid)
    capsys.readouterr()
    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == cli.EXIT_LEASE_UNVERIFIED == 8, err
    lines = err.splitlines()
    at = lines.index(f"agora-lease-unverified agora:{ulid}")
    assert json.loads(lines[at + 1])["code"] == "unverified"
    lease.seen_path(a, ulid).unlink()
    publish.REFUSED.clear()
    code, _, err = _run(capsys, "push", "session", f"agora:{ulid}")
    assert code == 2, err
    assert "agora-lease-" not in err
