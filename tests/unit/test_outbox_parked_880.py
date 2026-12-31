import _guard  # noqa: F401

# #880 PR-3: C-880-15..22, C-880-24, C-880-25 tests for parking stale-base outbox entries.
# Uses fake rclone and isolated temp directories; pins time via AGORA_NOW (no wall-clock waits).

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from agora import background, cache, cli, header as h, lease, outbox_parked, publish, publish_results, store

FAKE_RCLONE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"
BASE_NOW = 1_790_000_000
HEX_A = "a" * 32
HEX_B = "b" * 32
HEX_C = "c" * 32


def _header(ulid: str, title: str) -> dict:
    return {
        "type": "Session",
        "title": title,
        "tags": [],
        "id": f"agora:{ulid}",
        "refs": [],
        "case": None,
        "agora": {
            "header": 2,
            "created_at": "2026-10-02T00:00:00Z",
            "updated_at": "2026-10-02T00:00:00Z",
            "relation": "import",
            "parents": [],
            "source": {
                "agent": "opencode",
                "session_id": "ses_x",
                "created_at": "2026-10-01T00:00:00Z",
            },
        },
    }


@pytest.fixture
def world(tmp_path, monkeypatch):
    remote = tmp_path / "remote"
    remote.mkdir()
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f'#!/bin/sh\nexec {sys.executable} {FAKE_RCLONE} "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_LEASE_SETTLE", "0")
    monkeypatch.setenv("AGORA_NOW", str(BASE_NOW))
    monkeypatch.delenv("FAKE_RCLONE_FAIL", raising=False)
    monkeypatch.delenv("FAKE_RCLONE_OMIT", raising=False)
    publish.REFUSED.clear()
    monkeypatch.setattr(store, "_warned_parked", False)
    return remote


def _logging_rclone(tmp_path: Path, monkeypatch) -> Path:
    log = tmp_path / "rclone.log"
    wrapper = tmp_path / "rclone-log"
    wrapper.write_text(
        f'#!/bin/sh\necho "$@" >> {log}\nexec {sys.executable} {FAKE_RCLONE} "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    log.write_text("", encoding="utf-8")
    return log


def machine(tmp_path: Path, name: str, monkeypatch, identity: str = "impl-owner-w1-1") -> store.Paths:
    root = tmp_path / name
    for sub in ("config", "cache", "state"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AGORA_CONFIG", str(root / "config"))
    monkeypatch.setenv("AGORA_CACHE_DIR", str(root / "cache"))
    monkeypatch.setenv("AGORA_STATE_DIR", str(root / "state"))
    monkeypatch.setenv("ANGAREION_IDENTITY", identity)
    return store.Paths.from_env()


def _new(paths: store.Paths, title: str = "第一版") -> str:
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, title), f"## user\n{title}\n", b'{"v": 1}')
    store.remember(paths, folder)
    assert store.upload_batch(store.Drive(paths), paths, selected={ulid}) == []
    return ulid


def _edit(paths: store.Paths, ulid: str, title: str, *, kind: str = "continue", base: object = store.BASE_UNSET) -> Path:
    folder = store.stage(
        paths, _header(ulid, title), f"## user\n{title}\n", b'{"v": 2}',
        update=True, kind=kind, base=base,
    )
    store.remember(paths, folder)
    return folder


def _remote_bytes(remote: Path, ulid: str) -> bytes:
    return (remote / "agora" / "sessions" / ulid / "session.md").read_bytes()


def _setup_stale(world: Path, tmp_path: Path, monkeypatch, *, label: str = "a", title_b: str = "B 先", title_a: str = "A 後"):
    a = machine(tmp_path, label, monkeypatch)
    ulid = _new(a)
    v1 = _remote_bytes(world, ulid)
    cache.pull(a, [ulid], {})
    b = machine(tmp_path, f"{label}_b", monkeypatch, identity="other-owner-w1-2")
    cache.pull(b, [ulid], {})
    _edit(b, ulid, title_b)
    assert store.upload_batch(store.Drive(b), b) == []
    v2prime = _remote_bytes(world, ulid)
    a = machine(tmp_path, label, monkeypatch)
    folder = _edit(a, ulid, title_a)
    return a, ulid, folder, v1, v2prime


def _parked_file(paths: store.Paths) -> Path:
    return paths.state / outbox_parked.FILE


def _read_parked_raw(paths: store.Paths) -> dict:
    return json.loads(_parked_file(paths).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# C-880-15: parking writes snapshot md5/base, only stale-base, mode 0600, mkdir
# ---------------------------------------------------------------------------


def test_stale_base_parks_with_snapshot_md5_and_base(world, tmp_path, monkeypatch):
    """C-880-15: swapping the entry after refuse returns leaves the parked row with the snapshot md5/base."""
    a, ulid, folder, _v1, v2prime = _setup_stale(world, tmp_path, monkeypatch)
    snap_md5 = store._outbox_session_md5(folder)
    snap_base = store.update_base(folder)
    remote_md5 = hashlib.md5(v2prime).hexdigest()

    real_refuse = publish.refuse

    def swap_after_refuse(*args, **kwargs):
        res = real_refuse(*args, **kwargs)
        # Swap entry on disk AFTER refuse has judged it and BEFORE finally flushes outbox-parked.json
        store.stage(
            a, _header(ulid, "中途改寫"), "## user\n中途改寫\n", b'{"v": 9}',
            update=True, kind="continue",
        )
        return res

    monkeypatch.setattr(publish, "refuse", swap_after_refuse)
    publish.REFUSED.clear()
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert publish.REFUSED == {ulid: "stale-base"}

    data = _read_parked_raw(a)
    assert data == {
        "v": 1,
        "parked": {
            ulid: {
                "md5": snap_md5,
                "base": snap_base,
                "remote": remote_md5,
                "at": BASE_NOW,
            }
        },
    }
    # Disk now has the swapped entry (different md5), so parked_ulids does not include ulid.
    assert store._outbox_session_md5(a.outbox / ulid) != snap_md5
    assert store.parked_ulids(a) == set()


def test_managed_stale_base_is_parked(world, tmp_path, monkeypatch):
    """C-880-15: managed stale-base refusal also parks the entry."""
    a, ulid, folder, _v1, v2prime = _setup_stale(world, tmp_path, monkeypatch)
    snap_md5 = store._outbox_session_md5(folder)
    snap_base = store.update_base(folder)
    remote_md5 = hashlib.md5(v2prime).hexdigest()

    # Force managed=True with no lease error so lease.base_check refuses stale-base
    monkeypatch.setattr(lease, "_look", lambda drive, paths, u, listed: (True, remote_md5, False))
    publish.REFUSED.clear()
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert publish.REFUSED == {ulid: "stale-base"}
    assert store.parked_ulids(a) == {ulid}
    assert _read_parked_raw(a)["parked"][ulid] == {
        "md5": snap_md5, "base": snap_base, "remote": remote_md5, "at": BASE_NOW,
    }


@pytest.mark.parametrize("code", ["occupied", "lost", "unverified"])
def test_only_stale_base_is_parked(world, tmp_path, monkeypatch, code):
    """C-880-15: occupied, lost and unverified refusals never write a parked row."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _edit(a, ulid, "非 stale 拒絕")

    monkeypatch.setattr(
        lease, "gate",
        lambda drive, paths, items: {u: (True, HEX_A, lease.LeaseError(code)) for u, _ in items},
    )
    publish.REFUSED.clear()
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert publish.REFUSED == {ulid: code}
    assert not _parked_file(a).exists()
    assert store.parked_ulids(a) == set()


def test_parked_file_is_0600(world, tmp_path, monkeypatch):
    """C-880-15: outbox-parked.json created by upload_batch has mode 0600."""
    a, ulid, _folder, _v1, _v2prime = _setup_stale(world, tmp_path, monkeypatch)
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert (_parked_file(a).stat().st_mode & 0o777) == 0o600


def test_parked_write_creates_state_dir(tmp_path):
    """C-880-15: direct outbox_parked.write creates missing parent directories with mode 0600."""
    missing = tmp_path / "does" / "not" / "exist"
    rows = {h.new_ulid(): {"md5": HEX_A, "base": HEX_B, "remote": HEX_C, "at": BASE_NOW}}
    outbox_parked.write(missing, rows)
    target = missing / outbox_parked.FILE
    assert target.is_file()
    assert (target.stat().st_mode & 0o777) == 0o600
    assert outbox_parked.read(missing) == ("ok", rows)


# ---------------------------------------------------------------------------
# C-880-16: only parked left -> no kick, no Drive calls
# ---------------------------------------------------------------------------


def test_kick_uploader_skips_parked_only(world, tmp_path, monkeypatch):
    """C-880-16: kick_uploader returns None and does not call background.start when only parked remain."""
    a, ulid, _folder, _v1, _v2prime = _setup_stale(world, tmp_path, monkeypatch)
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert store.parked_ulids(a) == {ulid}

    starts = []
    monkeypatch.setattr(background, "start", lambda paths, **kw: starts.append(paths) or background.STARTED)
    assert store.kick_uploader(a) is None
    assert starts == []


def test_run_with_only_parked_makes_no_drive_calls(world, tmp_path, monkeypatch):
    """C-880-16: background.run makes zero rclone calls and does not call push_outbox when only parked remain."""
    a, ulid, _folder, _v1, _v2prime = _setup_stale(world, tmp_path, monkeypatch)
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert store.parked_ulids(a) == {ulid}
    assert background._waiting(a) == set()

    pushes = []
    monkeypatch.setattr(store, "push_outbox", lambda *args, **kw: pushes.append(kw))
    log = _logging_rclone(tmp_path, monkeypatch)
    assert background.run(a) == 0
    calls = [line for line in log.read_text(encoding="utf-8").splitlines() if line]
    assert calls == [], calls
    assert pushes == [], pushes


# ---------------------------------------------------------------------------
# C-880-17: mixed batch — parked A skipped, B sent, A remains parked
# ---------------------------------------------------------------------------


def test_run_does_not_look_at_parked_when_sending_others(world, tmp_path, monkeypatch):
    """C-880-17: background.run sends B without listing or selecting parked A."""
    a, ulid_a, _folder_a, _v1, v2prime = _setup_stale(world, tmp_path, monkeypatch)
    assert store.upload_batch(store.Drive(a), a) == [ulid_a]
    assert store.parked_ulids(a) == {ulid_a}

    ulid_b = h.new_ulid()
    folder_b = store.stage(a, _header(ulid_b, "合法新條目 B"), "## user\nB\n", b'{"v": 1}')
    store.remember(a, folder_b)

    seen_calls = []
    real_push_outbox = store.push_outbox

    def spy_push(drive, paths, warn=store.warn, notices=False, *, selected=None, exclude=None):
        seen_calls.append((selected, set(exclude) if exclude is not None else None))
        return real_push_outbox(drive, paths, warn=warn, notices=notices, selected=selected, exclude=exclude)

    monkeypatch.setattr(store, "push_outbox", spy_push)
    log = _logging_rclone(tmp_path, monkeypatch)
    assert background.run(a) == 0

    assert seen_calls == [(None, {ulid_a})]
    lsjson_lines = [line for line in log.read_text(encoding="utf-8").splitlines() if " lsjson " in line]
    assert all(ulid_a not in line for line in lsjson_lines), lsjson_lines
    assert "合法新條目 B" in _remote_bytes(world, ulid_b).decode("utf-8")
    assert _remote_bytes(world, ulid_a) == v2prime
    assert store.parked_ulids(a) == {ulid_a}


def test_parked_entry_and_broken_dir_coexist_still_quarantined(world, tmp_path, monkeypatch):
    """C-880-17 / arch ruling B: parked A + non-ULID broken dir in outbox still quarantines the broken dir."""
    a, ulid_a, _folder_a, _v1, v2prime = _setup_stale(world, tmp_path, monkeypatch)
    assert store.upload_batch(store.Drive(a), a) == [ulid_a]
    assert store.parked_ulids(a) == {ulid_a}

    bad_name = "01K6BADYAML000000000000000"
    bad = a.outbox / bad_name
    bad.mkdir(parents=True)
    (bad / "session.md").write_text("---\ntitle: [unclosed\n---\nbody\n", encoding="utf-8")

    log = _logging_rclone(tmp_path, monkeypatch)
    assert background.run(a) == 0

    assert (a.outbox / ".bad" / bad_name).exists()
    assert not bad.exists()
    assert store.parked_ulids(a) == {ulid_a}
    assert _remote_bytes(world, ulid_a) == v2prime
    lsjson_lines = [line for line in log.read_text(encoding="utf-8").splitlines() if " lsjson " in line]
    assert all(ulid_a not in line for line in lsjson_lines), lsjson_lines


def test_sending_b_keeps_a_parked(world, tmp_path, monkeypatch):
    """C-880-17: sending B via both background.run and cache.push([B]) preserves parked A."""
    a, ulid_a, _folder_a, _v1, _v2prime = _setup_stale(world, tmp_path, monkeypatch)
    assert store.upload_batch(store.Drive(a), a) == [ulid_a]
    row_before = _read_parked_raw(a)["parked"][ulid_a]

    # 1. background.run with a new entry B1
    ulid_b1 = h.new_ulid()
    store.remember(a, store.stage(a, _header(ulid_b1, "B1"), "## user\nB1\n", b'{"v": 1}'))
    assert background.run(a) == 0
    assert store.parked_ulids(a) == {ulid_a}
    assert _read_parked_raw(a)["parked"][ulid_a] == row_before

    # 2. foreground cache.push([B2])
    ulid_b2 = _new(a, "B2")
    cache.pull(a, [ulid_b2], {})
    _edit(a, ulid_b2, "B2 updated")
    assert cache.push(a, [ulid_b2], {}) == (1, 0)
    assert store.parked_ulids(a) == {ulid_a}
    assert _read_parked_raw(a)["parked"][ulid_a] == row_before


# ---------------------------------------------------------------------------
# C-880-18: changing md5 or base unparks, kicks, and re-parks with new value
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("change", ["md5", "base"])
def test_restaged_entry_is_retried_and_reparked(world, tmp_path, monkeypatch, change):
    """C-880-18: changing either md5 or base unparks the entry, kicks uploader, and re-parks on refusal."""
    a, ulid, folder, _v1, _v2prime = _setup_stale(world, tmp_path, monkeypatch)
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    old_row = _read_parked_raw(a)["parked"][ulid]
    assert store.parked_ulids(a) == {ulid}

    if change == "md5":
        new_folder = _edit(a, ulid, "A 換新內容")
        new_md5 = store._outbox_session_md5(new_folder)
        assert new_md5 != old_row["md5"]
        new_base = store.update_base(new_folder)
        assert new_base == old_row["base"]
    else:
        new_base = "0" * 32
        assert new_base != old_row["base"]
        store.mark_update(folder, "continue", new_base)
        new_md5 = store._outbox_session_md5(folder)
        assert new_md5 == old_row["md5"]

    assert store.parked_ulids(a) == set()
    starts = []
    monkeypatch.setattr(background, "start", lambda paths, **kw: starts.append(paths) or background.STARTED)
    assert store.kick_uploader(a) == background.STARTED
    assert starts == [a]

    monkeypatch.setenv("AGORA_NOW", str(BASE_NOW + 10))
    publish.REFUSED.clear()
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert publish.REFUSED == {ulid: "stale-base"}
    new_row = _read_parked_raw(a)["parked"][ulid]
    assert new_row["md5"] == new_md5
    assert new_row["base"] == new_base
    assert new_row["at"] == BASE_NOW + 10
    assert store.parked_ulids(a) == {ulid}


# ---------------------------------------------------------------------------
# C-880-19: explicit foreground push / push --all re-evaluate parked entries
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["single", "all"])
def test_push_reevaluates_parked_entry(world, tmp_path, monkeypatch, capsys, mode):
    """C-880-19(a)(b): push session <id> and push session --all re-evaluate parked entries."""
    a, ulid, _folder, v1, _v2prime = _setup_stale(world, tmp_path, monkeypatch)
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert store.parked_ulids(a) == {ulid}
    assert _read_parked_raw(a)["parked"][ulid]["at"] == BASE_NOW

    argv = ["push", "session", f"agora:{ulid}"] if mode == "single" else ["push", "session", "--all"]

    # 1. Still stale -> exit 7 + marker + JSON, `at` updated
    monkeypatch.setenv("AGORA_NOW", str(BASE_NOW + 5))
    publish.REFUSED.clear()
    rc = cli.main(argv)
    err = capsys.readouterr().err
    assert rc == 7, err
    lines = err.splitlines()
    marker = f"agora-lease-conflict agora:{ulid}"
    assert marker in lines, err
    assert json.loads(lines[lines.index(marker) + 1]) == {"id": f"agora:{ulid}", "code": "stale-base"}
    assert _read_parked_raw(a)["parked"][ulid]["at"] == BASE_NOW + 5
    assert store.parked_ulids(a) == {ulid}

    # 2. Remote restored to base -> sends and clears parked row
    (world / "agora" / "sessions" / ulid / "session.md").write_bytes(v1)
    monkeypatch.setenv("AGORA_NOW", str(BASE_NOW + 10))
    publish.REFUSED.clear()
    rc = cli.main(argv)
    err = capsys.readouterr().err
    assert rc == 0, err
    assert "A 後" in _remote_bytes(world, ulid).decode("utf-8")
    assert store.parked_ulids(a) == set()
    assert _read_parked_raw(a)["parked"] == {}


def test_push_all_reevaluates_parked_entry(world, tmp_path, monkeypatch, capsys):
    """C-880-19(b): alias verifying push session --all exits 7 (not 3) for a parked entry."""
    a, ulid, _folder, _v1, _v2prime = _setup_stale(world, tmp_path, monkeypatch)
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    monkeypatch.setenv("AGORA_NOW", str(BASE_NOW + 3))
    publish.REFUSED.clear()
    rc = cli.main(["push", "session", "--all"])
    err = capsys.readouterr().err
    assert rc == 7, err
    assert f"agora-lease-conflict agora:{ulid}" in err
    assert _read_parked_raw(a)["parked"][ulid]["at"] == BASE_NOW + 3


def test_push_other_session_leaves_parked_entry_alone(world, tmp_path, monkeypatch, capsys):
    """C-880-19(c): push session <B> does not touch parked A."""
    a, ulid_a, _folder_a, _v1, _v2prime = _setup_stale(world, tmp_path, monkeypatch)
    assert store.upload_batch(store.Drive(a), a) == [ulid_a]
    row_before = _read_parked_raw(a)["parked"][ulid_a]

    ulid_b = _new(a, "B")
    cache.pull(a, [ulid_b], {})
    _edit(a, ulid_b, "B edited")
    monkeypatch.setenv("AGORA_NOW", str(BASE_NOW + 20))
    publish.REFUSED.clear()
    rc = cli.main(["push", "session", f"agora:{ulid_b}"])
    assert rc == 0, capsys.readouterr().err
    assert _read_parked_raw(a)["parked"][ulid_a] == row_before
    assert store.parked_ulids(a) == {ulid_a}


# ---------------------------------------------------------------------------
# C-880-20: fail-open on bad files/types, None row never parked, write failure = 1 warning
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "case",
    [
        "missing", "empty", "bad_json", "wrong_v", "bool_v", "too_big",
        "bad_parked_type", "bad_hex", "null_md5", "null_base", "null_remote",
        "bool_at", "nan_at", "neg_at", "huge_at",
    ],
)
def test_parked_read_fail_open(world, tmp_path, monkeypatch, case):
    """C-880-20: invalid/corrupt/oversized outbox-parked.json reads as empty without raising."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    _edit(a, ulid, "local")
    target = _parked_file(a)

    if case == "missing":
        target.unlink(missing_ok=True)
    elif case == "empty":
        target.write_text("", encoding="utf-8")
    elif case == "bad_json":
        target.write_text("{not json", encoding="utf-8")
    elif case == "wrong_v":
        target.write_text(json.dumps({"v": 2, "parked": {}}), encoding="utf-8")
    elif case == "bool_v":
        target.write_text(json.dumps({"v": True, "parked": {}}), encoding="utf-8")
    elif case == "too_big":
        target.write_bytes(b" " * (outbox_parked.MAX_BYTES + 1))
    elif case == "bad_parked_type":
        target.write_text(json.dumps({"v": 1, "parked": []}), encoding="utf-8")
    elif case == "bad_hex":
        target.write_text(json.dumps({"v": 1, "parked": {ulid: {"md5": "Z" * 32, "base": HEX_B, "remote": HEX_C, "at": 1}}}), encoding="utf-8")
    elif case == "null_md5":
        target.write_text(json.dumps({"v": 1, "parked": {ulid: {"md5": None, "base": HEX_B, "remote": HEX_C, "at": 1}}}), encoding="utf-8")
    elif case == "null_base":
        target.write_text(json.dumps({"v": 1, "parked": {ulid: {"md5": HEX_A, "base": None, "remote": HEX_C, "at": 1}}}), encoding="utf-8")
    elif case == "null_remote":
        target.write_text(json.dumps({"v": 1, "parked": {ulid: {"md5": HEX_A, "base": HEX_B, "remote": None, "at": 1}}}), encoding="utf-8")
    elif case == "bool_at":
        target.write_text(json.dumps({"v": 1, "parked": {ulid: {"md5": HEX_A, "base": HEX_B, "remote": HEX_C, "at": True}}}), encoding="utf-8")
    elif case == "nan_at":
        target.write_text('{"v": 1, "parked": {"' + ulid + '": {"md5": "' + HEX_A + '", "base": "' + HEX_B + '", "remote": "' + HEX_C + '", "at": NaN}}}', encoding="utf-8")
    elif case == "neg_at":
        target.write_text(json.dumps({"v": 1, "parked": {ulid: {"md5": HEX_A, "base": HEX_B, "remote": HEX_C, "at": -1}}}), encoding="utf-8")
    elif case == "huge_at":
        target.write_text(json.dumps({"v": 1, "parked": {ulid: {"md5": HEX_A, "base": HEX_B, "remote": HEX_C, "at": outbox_parked.MAX_AT + 1}}}), encoding="utf-8")

    expected_status = "missing" if case == "missing" else "invalid"
    assert outbox_parked.read(a.state) == (expected_status, {})
    assert store.parked_ulids(a) == set()


def test_none_row_is_never_parked(world, tmp_path, monkeypatch):
    """C-880-20: {md5: null, base: null} with unreadable session.md must never match None == None."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = h.new_ulid()
    (a.outbox / ulid).mkdir(parents=True)
    # session.md missing -> _outbox_session_md5 returns None
    assert store._outbox_session_md5(a.outbox / ulid) is None
    _parked_file(a).write_text(
        json.dumps({"v": 1, "parked": {ulid: {"md5": None, "base": None, "remote": HEX_C, "at": BASE_NOW}}}),
        encoding="utf-8",
    )
    assert store.parked_ulids(a) == set()


def test_parked_write_failure_is_one_warning(world, tmp_path, monkeypatch):
    """C-880-20: OSError while writing outbox-parked.json never aborts publish and warns only once."""
    a, ulid, _folder, _v1, _v2prime = _setup_stale(world, tmp_path, monkeypatch)
    warnings = []
    monkeypatch.setattr(store, "warn", lambda msg: warnings.append(msg))
    monkeypatch.setattr(store, "_warned_parked", False)

    def boom(state_dir, parked):
        raise OSError("disk full")

    monkeypatch.setattr(outbox_parked, "write", boom)
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    parked_warns = [w for w in warnings if outbox_parked.FILE in w]
    assert len(parked_warns) == 1, warnings


# ---------------------------------------------------------------------------
# C-880-21: waiting_ulids, sync guard, sync reminder, outbox status --json golden
# ---------------------------------------------------------------------------


def test_waiting_ulids_still_counts_parked(world, tmp_path, monkeypatch):
    """C-880-21: waiting_ulids and sync guard still protect parked entries."""
    a, ulid, _folder, _v1, v2prime = _setup_stale(world, tmp_path, monkeypatch)
    mirror_before = (a.mirror / ulid / "session.md").read_bytes()
    assert mirror_before != v2prime

    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert store.parked_ulids(a) == {ulid}
    assert ulid in store.waiting_ulids(a)

    # Sync must skip the parked entry (not overwrite mirror with cloud V2')
    msgs = []
    monkeypatch.setattr(store, "warn", lambda m: msgs.append(m))
    store.sync(a, kick=True)
    assert (a.mirror / ulid / "session.md").read_bytes() == mirror_before


def test_outbox_status_json_golden_unchanged_when_parked(world, tmp_path, monkeypatch, capsys):
    """C-880-21: agora outbox status --json is byte-for-byte identical with or without outbox-parked.json."""
    a, ulid, _folder, _v1, _v2prime = _setup_stale(world, tmp_path, monkeypatch)
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert store.parked_ulids(a) == {ulid}

    # With outbox-parked.json present
    assert cli.main(["outbox", "status", "--json"]) == 0
    with_parked = json.loads(capsys.readouterr().out)

    # Without outbox-parked.json (simulating before parking)
    _parked_file(a).unlink()
    assert cli.main(["outbox", "status", "--json"]) == 0
    without_parked = json.loads(capsys.readouterr().out)

    assert with_parked == without_parked
    entries = [e for e in with_parked["entries"] if e["id"] == f"agora:{ulid}"]
    assert len(entries) == 1
    assert entries[0]["stage"] == "lease-refused"
    assert entries[0]["last_error"]["kind"] == "lease-conflict"


# ---------------------------------------------------------------------------
# C-880-22: narrow GC on explicit events, orphan GC, transient/RemoteStop, all-refused
# ---------------------------------------------------------------------------


def test_parked_gc_on_terminal_and_other_refusal(world, tmp_path, monkeypatch):
    """C-880-22(1): parked entries in started_with reaching sent/quarantined/rescued or non-stale refusal are removed."""
    # 1. sent (remote restored to base)
    a1, u1, _f1, v1_1, _v2_1 = _setup_stale(world, tmp_path, monkeypatch, label="gc_sent")
    assert store.upload_batch(store.Drive(a1), a1) == [u1]
    assert store.parked_ulids(a1) == {u1}
    (world / "agora" / "sessions" / u1 / "session.md").write_bytes(v1_1)
    assert store.upload_batch(store.Drive(a1), a1) == []
    assert _read_parked_raw(a1)["parked"] == {}

    # 2. quarantined (corrupt session.md)
    a2, u2, f2, _v1_2, _v2_2 = _setup_stale(world, tmp_path, monkeypatch, label="gc_quar")
    assert store.upload_batch(store.Drive(a2), a2) == [u2]
    assert u2 in _read_parked_raw(a2)["parked"]
    (f2 / "session.md").write_bytes(b"not a valid header")
    assert store.upload_batch(store.Drive(a2), a2) == []
    assert _read_parked_raw(a2)["parked"] == {}

    # 3. rescued (cloud folder deleted)
    import shutil
    a3, u3, _f3, _v1_3, _v2_3 = _setup_stale(world, tmp_path, monkeypatch, label="gc_resc")
    assert store.upload_batch(store.Drive(a3), a3) == [u3]
    assert u3 in _read_parked_raw(a3)["parked"]
    shutil.rmtree(world / "agora" / "sessions" / u3)
    store.upload_batch(store.Drive(a3), a3)
    assert _read_parked_raw(a3)["parked"] == {}

    # 4. non-stale refusal (occupied)
    a4, u4, _f4, _v1_4, _v2_4 = _setup_stale(world, tmp_path, monkeypatch, label="gc_occ")
    assert store.upload_batch(store.Drive(a4), a4) == [u4]
    assert u4 in _read_parked_raw(a4)["parked"]
    monkeypatch.setattr(
        lease, "gate",
        lambda drive, paths, items: {u: (True, HEX_A, lease.LeaseError("occupied")) for u, _ in items},
    )
    assert store.upload_batch(store.Drive(a4), a4) == [u4]
    assert _read_parked_raw(a4)["parked"] == {}


def test_parked_gc_removes_orphan_row(world, tmp_path, monkeypatch):
    """C-880-22(2): rows missing from outbox_folders are removed."""
    a, ulid, _folder, _v1, _v2prime = _setup_stale(world, tmp_path, monkeypatch)
    orphan = h.new_ulid()
    outbox_parked.write(a.state, {
        orphan: {"md5": HEX_A, "base": HEX_B, "remote": HEX_C, "at": BASE_NOW},
    })
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    parked = _read_parked_raw(a)["parked"]
    assert orphan not in parked
    assert ulid in parked


def test_parked_rows_survive_skipped_transient_and_remotestop(world, tmp_path, monkeypatch):
    """C-880-22(3)(4): skipped by selected, transient listing failure, and RemoteStop keep parked rows."""
    monkeypatch.setenv("FAKE_RCLONE_NO_FILE_ID", "1")   # #1069: (4b) needs the folder-ID read to run out of budget (fallback, C-7)
    a, ulid_a, _folder_a, _v1, _v2prime = _setup_stale(world, tmp_path, monkeypatch)
    assert store.upload_batch(store.Drive(a), a) == [ulid_a]
    row_a = _read_parked_raw(a)["parked"][ulid_a]

    # (3a) Skipped by selected (empty selection with another entry B)
    ulid_b = _new(a, "B")
    cache.pull(a, [ulid_b], {})
    _edit(a, ulid_b, "B edit")
    assert store.upload_batch(store.Drive(a), a, selected={ulid_b}) == []
    assert _read_parked_raw(a)["parked"][ulid_a] == row_a

    # (3b) Transient failure (fake rclone fails listing)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "1")
    assert ulid_a in store.upload_batch(store.Drive(a), a)
    assert _read_parked_raw(a)["parked"][ulid_a] == row_a
    monkeypatch.delenv("FAKE_RCLONE_FAIL")

    # (4) RemoteStop mid-batch:
    # (4a) A is in started_with, RemoteStop raised before refuse runs -> A has no event and is KEPT
    real_look = store._confirmation_look

    def stop_on_look(drive, ulid):
        raise store.DeadlineExceeded("budget exhausted on look")

    monkeypatch.setattr(store, "_confirmation_look", stop_on_look)
    with pytest.raises(store.DeadlineExceeded):
        store.upload_batch(store.Drive(a), a)
    assert _read_parked_raw(a)["parked"][ulid_a] == row_a
    monkeypatch.setattr(store, "_confirmation_look", real_look)

    # (4b) B is refused as stale-base and C triggers folder_ids -> DeadlineExceeded:
    #      A (not in refused_now/terminal) is KEPT AND B (stale-base recorded before stop) IS written.
    b_machine = machine(tmp_path, "label_b2", monkeypatch, identity="other-owner-w1-3")
    cache.pull(b_machine, [ulid_b], {})
    _edit(b_machine, ulid_b, "B2 先")
    assert store.upload_batch(store.Drive(b_machine), b_machine) == []
    v2_b = _remote_bytes(world, ulid_b)
    a = machine(tmp_path, "a", monkeypatch)
    folder_b = _edit(a, ulid_b, "A 後 B")
    md5_b = store._outbox_session_md5(folder_b)
    base_b = store.update_base(folder_b)
    remote_b = hashlib.md5(v2_b).hexdigest()

    ulid_c = _new(a, "C")
    cache.pull(a, [ulid_c], {})
    _edit(a, ulid_c, "C edit")

    def stop_on_folder_ids(self):
        raise store.DeadlineExceeded("budget exhausted after refuse")

    monkeypatch.setattr(store.Drive, "folder_ids", stop_on_folder_ids)
    with pytest.raises(store.DeadlineExceeded):
        store.upload_batch(store.Drive(a), a, selected={ulid_b, ulid_c})

    parked = _read_parked_raw(a)["parked"]
    assert parked[ulid_a] == row_a
    assert parked[ulid_b] == {"md5": md5_b, "base": base_b, "remote": remote_b, "at": BASE_NOW}


def test_all_refused_round_still_parks(world, tmp_path, monkeypatch):
    """C-880-22(5): single-entry stale-base refusal hits the `if not entries` early return and still parks."""
    a, ulid, _folder, _v1, _v2prime = _setup_stale(world, tmp_path, monkeypatch)
    assert not _parked_file(a).exists()
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert _parked_file(a).is_file()
    assert store.parked_ulids(a) == {ulid}


# ---------------------------------------------------------------------------
# C-880-24: illegal rows are never written and never poison valid rows
# ---------------------------------------------------------------------------


def test_illegal_row_is_not_written_and_does_not_poison(world, tmp_path, monkeypatch):
    """C-880-24: managed remote=='' and non-hex/None snapshot values are never written or poison row A."""
    a, ulid_a, _folder_a, _v1, _v2prime = _setup_stale(world, tmp_path, monkeypatch)
    assert store.upload_batch(store.Drive(a), a) == [ulid_a]
    row_a = _read_parked_raw(a)["parked"][ulid_a]
    assert store.parked_ulids(a) == {ulid_a}

    # (a)+(b) Managed entry B where remote == "" -> lease.base_check returns stale-base
    ulid_b = _new(a, "managed_empty_hash")
    cache.pull(a, [ulid_b], {})
    _edit(a, ulid_b, "B edit")
    monkeypatch.setattr(lease, "_look", lambda drive, paths, u, listed: (True, "", False))
    publish.REFUSED.clear()
    assert store.upload_batch(store.Drive(a), a, selected={ulid_b}) == [ulid_b]
    assert publish.REFUSED == {ulid_b: "stale-base"}
    parked = _read_parked_raw(a)["parked"]
    assert ulid_b not in parked
    assert parked[ulid_a] == row_a
    assert store.parked_ulids(a) == {ulid_a}

    # (c) Snapshot md5 or base is None / non-hex -> _flush_parked skips writing
    park = store._ParkCollector()
    park.started_with = {ulid_b}
    park.snapshot = {ulid_b: ("NOT-HEX", HEX_B)}
    park.remotes = {ulid_b: HEX_C}
    park.refused_now = {ulid_b: "stale-base"}
    rec = publish_results.ResultRecorder(a, background=False)
    store._flush_parked(a, park, rec)
    assert ulid_b not in _read_parked_raw(a)["parked"]

    park.snapshot = {ulid_b: (HEX_A, None)}
    store._flush_parked(a, park, rec)
    assert ulid_b not in _read_parked_raw(a)["parked"]
    assert store.parked_ulids(a) == {ulid_a}


# ---------------------------------------------------------------------------
# C-880-25: no empty parked file, unchanged file not rewritten, honest end message
# ---------------------------------------------------------------------------


def test_no_empty_parked_file(world, tmp_path, monkeypatch):
    """C-880-25: missing file stays missing when nothing parks; unchanged file keeps its mtime."""
    a = machine(tmp_path, "a", monkeypatch)
    _new(a, "normal")
    assert not _parked_file(a).exists()

    # Now park one entry
    a, ulid_a, _folder_a, _v1, _v2prime = _setup_stale(world, tmp_path, monkeypatch, label="mtime")
    assert store.upload_batch(store.Drive(a), a) == [ulid_a]
    target = _parked_file(a)
    assert target.is_file()
    fixed_ns = 1_700_000_000_123_456_789
    os.utime(target, ns=(fixed_ns, fixed_ns))
    assert target.stat().st_mtime_ns == fixed_ns

    # Another batch that does not change parked set (selected skips A) must not rewrite the file
    ulid_b = _new(a, "B")
    assert store.upload_batch(store.Drive(a), a, selected={ulid_b}) == []
    assert target.stat().st_mtime_ns == fixed_ns


def test_end_message_counts_parked(world, tmp_path, monkeypatch, capsys):
    """C-880-25: background.run prints `剩下 1 筆` (not 0) when only 1 parked entry remains."""
    a, ulid, _folder, _v1, _v2prime = _setup_stale(world, tmp_path, monkeypatch)
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert store.parked_ulids(a) == {ulid}
    capsys.readouterr()

    assert background.run(a) == 0
    err = capsys.readouterr().err
    assert "剩下 1 筆" in err, err
    assert "剩下 0 筆" not in err, err


def test_periodic_write_ignores_parked_only_outbox(world, tmp_path, monkeypatch):
    """#880 H-3: when only parked entries remain and uploader is idle, _periodic_write does not fail or restart."""
    a, ulid, _folder, _v1, _v2prime = _setup_stale(world, tmp_path, monkeypatch)
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert store.outbox_ulids(a) == {ulid}
    assert store.parked_ulids(a) == {ulid}
    assert not store.uploader_is_running(a)

    target = f"agora:{ulid}"
    record = {"agora_id": target, "agent": "opencode", "dir": str(tmp_path),
              "agent_session_id": "ses_x", "parent": {"id": target, "raw_md5": "x"}}
    run_obj = cli._Run(a, record)
    payload = {
        "err": None, "saved": None, "observation": "unchanged", "last_md5": None, "fingerprint": None,
        "collect_failed": False, "wrote": False, "target": target,
        "pending": None, "first_note": None,
    }
    monkeypatch.setattr(cli, "_round_child", lambda *_args, **_kw: payload)
    started = []
    monkeypatch.setattr(background, "start", lambda paths_, **_kw: started.append(paths_))

    cli._periodic_write(run_obj, None)

    assert run_obj.failures == 0
    assert started == []
    log = (a.state / cli.CONTINUE_LOG).read_text(encoding="utf-8")
    assert "定期寫回：沒有新內容" in log, log
    assert "上傳未完成" not in log, log
