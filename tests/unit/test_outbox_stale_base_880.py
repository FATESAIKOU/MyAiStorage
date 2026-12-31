import _guard  # noqa: F401

# #880 PR-1 & PR-2: C-880-1..14, C-880-23 tests for unmanaged outbox stale-base guard.
# Only fake rclone is configured; every test runs in its own isolated temp directory.

import hashlib
import json
import sys
from pathlib import Path

import pytest

from agora import background, cache, cli, header as h, lease, publish, store

FAKE_RCLONE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"
ULID = "01J00000000000000000000880"
X = "a" * 32
R = "b" * 32
Y = "c" * 32


@pytest.fixture
def env(tmp_path, monkeypatch):
    remote = tmp_path / "remote"
    remote.mkdir()
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE_RCLONE} \"$@\"\n", encoding="utf-8")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_LEASE_SETTLE", "0")
    monkeypatch.delenv("FAKE_RCLONE_FAIL", raising=False)
    monkeypatch.delenv("FAKE_RCLONE_OMIT", raising=False)
    publish.REFUSED.clear()
    return store.Paths.from_env()


@pytest.mark.parametrize(
    "local_md5,remote_md5,recorded,expected",
    [
        # (x, x, *) -> None
        (X, X, None, None),
        (X, X, X, None),
        (X, X, Y, None),
        # (x, r, r) -> None
        (X, R, R, None),
        (None, R, R, None),
        # (x, r, y) -> stale-base
        (X, R, Y, "stale-base"),
        (None, R, Y, "stale-base"),
        # (x, r, None) -> stale-base
        (X, R, None, "stale-base"),
        (None, R, None, "stale-base"),
    ],
)
def test_version_verdict_table(local_md5, remote_md5, recorded, expected):
    assert publish.version_verdict(local_md5, remote_md5, recorded) == expected


def test_refuse_mirror_uses_version_verdict(env, monkeypatch):
    paths = env
    drive = store.Drive(paths)
    calls = []
    real = publish.version_verdict

    def spy(local_md5, remote_md5, recorded):
        result = real(local_md5, remote_md5, recorded)
        calls.append((local_md5, remote_md5, recorded, result))
        return result

    monkeypatch.setattr(publish, "version_verdict", spy)

    # 1. Stale base refusal: mirror_md5=X, remote_md5=R, base=("row", Y)
    publish.REFUSED.clear()
    with pytest.raises(lease.LeaseError) as exc:
        publish.refuse_mirror(drive, paths, ULID, X, {"session.md": R}, base=("row", Y))
    assert exc.value.code == "stale-base"
    assert publish.REFUSED[ULID] == "stale-base"
    assert calls == [(X, R, Y, "stale-base")]

    # 2. Matching recorded base passes
    calls.clear()
    publish.REFUSED.clear()
    assert publish.refuse_mirror(drive, paths, ULID, X, {"session.md": R}, base=("row", R)) is None
    assert ULID not in publish.REFUSED
    assert calls == [(X, R, R, None)]

    # 3. 1-tuple ("norow",) passes recorded=None without indexing base[1]
    calls.clear()
    publish.REFUSED.clear()
    with pytest.raises(lease.LeaseError) as exc:
        publish.refuse_mirror(drive, paths, ULID, X, {"session.md": R}, base=("norow",))
    assert exc.value.code == "stale-base"
    assert calls == [(X, R, None, "stale-base")]

    # 4. Same md5 passes even when index read failed (version_verdict runs before error check)
    calls.clear()
    publish.REFUSED.clear()
    err = OSError("corrupt index")
    assert publish.refuse_mirror(drive, paths, ULID, R, {"session.md": R}, base=("error", err)) is None
    assert ULID not in publish.REFUSED
    assert calls == [(R, R, None, None)]

    # 5. Different md5 with index read error still raises unverified
    calls.clear()
    publish.REFUSED.clear()
    with pytest.raises(lease.LeaseError) as exc:
        publish.refuse_mirror(drive, paths, ULID, X, {"session.md": R}, base=("error", err))
    assert exc.value.code == "unverified"
    assert publish.REFUSED[ULID] == "unverified"
    assert calls == [(X, R, None, "stale-base")]


# ---------------------------------------------------------------------------------------------
# #880 PR-2: C-880-1..3, 5, 7 (outbox side), 8, 9, 11..14, 23
# Fixtures follow tests/unit/test_unmanaged_same_as_main_695.py (world / machine / _new / _edit).
# ---------------------------------------------------------------------------------------------


def _tree(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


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
    monkeypatch.delenv("FAKE_RCLONE_FAIL", raising=False)
    monkeypatch.delenv("FAKE_RCLONE_OMIT", raising=False)
    publish.REFUSED.clear()
    return remote


def machine(tmp_path, name, monkeypatch, identity="impl-owner-w1-1") -> store.Paths:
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
    assert store.upload_batch(store.Drive(paths), paths) == []
    return ulid


def _edit(paths: store.Paths, ulid: str, title: str, *, kind: str = "continue") -> Path:
    folder = store.stage(
        paths, _header(ulid, title), f"## user\n{title}\n", b'{"v": 2}', update=True, kind=kind
    )
    store.remember(paths, folder)
    return folder


def _remote_bytes(remote: Path, ulid: str) -> bytes:
    return (remote / "agora" / "sessions" / ulid / "session.md").read_bytes()


def _setup_stale_a_vs_b(world: Path, tmp_path: Path, monkeypatch, *, kind: str = "continue"):
    """A pulls V1, B publishes V2', A stages update with base=V1."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    b = machine(tmp_path, "b", monkeypatch)
    cache.pull(b, [ulid], {})
    _edit(b, ulid, "B 先")
    assert store.upload_batch(store.Drive(b), b) == []
    v2prime = _remote_bytes(world, ulid)
    a = machine(tmp_path, "a", monkeypatch)
    folder = _edit(a, ulid, "A 後", kind=kind)
    return a, ulid, folder, v2prime


@pytest.mark.parametrize("directed", [True, False], ids=["directed", "whole_listing"])
def test_stale_base_unmanaged_is_refused_and_cloud_keeps_v2prime(world, tmp_path, monkeypatch, directed):
    """C-880-1: both store.py:3297 (directed) and store.py:3381 (whole listing) refuse stale base."""
    if not directed:
        monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)
    a, ulid, folder, v2prime = _setup_stale_a_vs_b(world, tmp_path, monkeypatch)
    entry_before = _tree(folder)
    publish.REFUSED.clear()
    left = store.upload_batch(store.Drive(a), a)
    assert left == [ulid]
    assert publish.REFUSED == {ulid: "stale-base"}
    assert _remote_bytes(world, ulid) == v2prime
    assert _tree(folder) == entry_before


def test_current_base_publishes(world, tmp_path, monkeypatch):
    """C-880-2: base == remote allows the unmanaged outbox update to upload."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _edit(a, ulid, "A 合法更新")
    publish.REFUSED.clear()
    assert store.upload_batch(store.Drive(a), a) == []
    assert publish.REFUSED == {}
    assert "A 合法更新" in _remote_bytes(world, ulid).decode("utf-8")


def test_remote_equals_entry_md5_passes(world, tmp_path, monkeypatch):
    """C-880-3: remote md5 == entry md5 passes even when base != remote (crash-resume copy)."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    folder = _edit(a, ulid, "上一輪已複製")
    entry_bytes = (folder / "session.md").read_bytes()
    (world / "agora" / "sessions" / ulid / "session.md").write_bytes(entry_bytes)
    store.mark_update(folder, "continue", "0" * 32)  # base != remote
    publish.REFUSED.clear()
    assert store.upload_batch(store.Drive(a), a) == []
    assert publish.REFUSED == {}
    assert _remote_bytes(world, ulid) == entry_bytes


@pytest.mark.parametrize(
    "remote_val",
    [None, "", "z" * 32, "A" * 32],
    ids=["none", "empty", "nonhex", "upper"],
)
def test_unusable_remote_md5_still_publishes(world, tmp_path, monkeypatch, remote_val):
    """C-880-5: non-hex32 remote md5 (None, empty, nonhex, uppercase) still passes."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    folder = _edit(a, ulid, "遠端 md5 不可用")
    store.mark_update(folder, "continue", "0" * 32)  # base != any usable or unusable value
    listed = {} if remote_val is None else {"session.md": remote_val}
    publish.REFUSED.clear()
    assert publish.refuse(store.Drive(a), a, [(ulid, listed)]) == {}
    assert publish.REFUSED == {}


def test_both_paths_use_version_verdict(world, tmp_path, monkeypatch):
    """C-880-7: both refuse_mirror and refuse (unmanaged outbox) call publish.version_verdict."""
    a, ulid, folder, v2prime = _setup_stale_a_vs_b(world, tmp_path, monkeypatch)
    entry_md5 = store._outbox_session_md5(folder)
    base_md5 = store.update_base(folder)
    remote_md5 = hashlib.md5(v2prime).hexdigest()

    calls = []
    real = publish.version_verdict

    def spy(local_md5, r_md5, recorded):
        result = real(local_md5, r_md5, recorded)
        calls.append((local_md5, r_md5, recorded, result))
        return result

    monkeypatch.setattr(publish, "version_verdict", spy)

    # 1. Mirror push refusal
    publish.REFUSED.clear()
    with pytest.raises(lease.LeaseError) as exc:
        publish.refuse_mirror(store.Drive(a), a, ulid, X, {"session.md": R}, base=("row", Y))
    assert exc.value.code == "stale-base"
    assert calls == [(X, R, Y, "stale-base")]

    # 2. Outbox unmanaged refusal via upload_batch
    calls.clear()
    publish.REFUSED.clear()
    left = store.upload_batch(store.Drive(a), a)
    assert left == [ulid]
    assert publish.REFUSED == {ulid: "stale-base"}
    assert calls == [(entry_md5, remote_md5, base_md5, "stale-base")]


def test_entrypoint_continue_is_refused(world, tmp_path, monkeypatch):
    """C-880-8(a): continue path (stage kind='continue' + upload_batch) is refused."""
    a, ulid, folder, v2prime = _setup_stale_a_vs_b(world, tmp_path, monkeypatch, kind="continue")
    publish.REFUSED.clear()
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert publish.REFUSED == {ulid: "stale-base"}
    assert _remote_bytes(world, ulid) == v2prime
    assert folder.is_dir()


def test_entrypoint_import_session_is_refused(world, tmp_path, monkeypatch):
    """C-880-8(b): update entry with kind='import' (re-import writeback) is refused by upload_batch."""
    a, ulid, folder, v2prime = _setup_stale_a_vs_b(world, tmp_path, monkeypatch, kind="import")
    assert store.update_kind(folder) == "import"
    publish.REFUSED.clear()
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert publish.REFUSED == {ulid: "stale-base"}
    assert _remote_bytes(world, ulid) == v2prime
    assert folder.is_dir()


def test_entrypoint_background_is_refused(world, tmp_path, monkeypatch):
    """C-880-8(c): background uploader round refuses stale unmanaged entry and keeps cloud V2'."""
    a, ulid, folder, v2prime = _setup_stale_a_vs_b(world, tmp_path, monkeypatch)
    publish.REFUSED.clear()
    assert background.run(a) == 0
    assert publish.REFUSED == {ulid: "stale-base"}
    assert _remote_bytes(world, ulid) == v2prime
    assert folder.is_dir()


def test_cli_exit7_marker_and_json_for_outbox_stale_base(world, tmp_path, monkeypatch, capsys):
    """C-880-9: foreground `agora push session` exits 7 with marker + JSON line."""
    a, ulid, folder, v2prime = _setup_stale_a_vs_b(world, tmp_path, monkeypatch)
    code = cli.main(["push", "session", f"agora:{ulid}"])
    captured = capsys.readouterr()
    assert code == 7, captured.err
    lines = captured.err.splitlines()
    marker = f"agora-lease-conflict agora:{ulid}"
    assert marker in lines, captured.err
    payload = json.loads(lines[lines.index(marker) + 1])
    assert payload == {"id": f"agora:{ulid}", "code": "stale-base"}
    assert _remote_bytes(world, ulid) == v2prime
    assert folder.is_dir()


@pytest.mark.parametrize("sync_mirror", [False, True], ids=["plain", "mirror_synced_to_v2prime"])
def test_restage_inherits_the_unpublished_base(world, tmp_path, monkeypatch, sync_mirror):
    """C-880-11: restaging over a refused entry inherits the unpublished base (V1), never washes it."""
    a, ulid, folder, v2prime = _setup_stale_a_vs_b(world, tmp_path, monkeypatch)
    base_v1 = store.update_base(folder)
    assert base_v1 is not None and base_v1 != hashlib.md5(v2prime).hexdigest()
    publish.REFUSED.clear()
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert publish.REFUSED == {ulid: "stale-base"}

    if sync_mirror:
        (a.mirror / ulid / "session.md").write_bytes(v2prime)

    new_folder = _edit(a, ulid, "A 再改一次")
    assert store.update_base(new_folder) == base_v1
    publish.REFUSED.clear()
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert publish.REFUSED == {ulid: "stale-base"}
    assert _remote_bytes(world, ulid) == v2prime


def test_no_extra_drive_calls_for_current_base(world, tmp_path, monkeypatch):
    """C-880-12: legal unmanaged update: 3 lsjson, 2 copy, 5 total; no `--dirs-only` (#1069 C-3).

    Before #1069 this was 7 calls: two `lsjson gdrive:sessions --dirs-only` (folder IDs, one before
    the copies and one at confirmation) were the only difference. #1069 takes the folder-ID rebuild
    check from the file-ID tables the listings already carry, so those two calls are gone.
    """
    log = tmp_path / "rclone.log"
    wrapper = tmp_path / "rclone-log"
    wrapper.write_text(
        f'#!/bin/sh\necho "$@" >> {log}\nexec {sys.executable} {FAKE_RCLONE} "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))

    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _edit(a, ulid, "A 合法更新")

    log.write_text("", encoding="utf-8")
    publish.REFUSED.clear()
    assert store.upload_batch(store.Drive(a), a) == []
    assert publish.REFUSED == {}

    lines = [line for line in log.read_text(encoding="utf-8").splitlines() if line]
    lsjson = [line for line in lines if " lsjson " in line]
    copies = [line for line in lines if " copy " in line]
    assert not [line for line in lines if "--dirs-only" in line], lines   # #1069 C-3: no folder-ID listing
    assert len(lines) == 5, lines
    assert len(lsjson) == 3, lsjson
    assert len(copies) == 2, copies


def test_refusal_touches_nothing_else(world, tmp_path, monkeypatch):
    """C-880-13: unmanaged stale-base refusal leaves mirror, index, push-rejected, lease-seen untouched."""
    a, ulid, folder, v2prime = _setup_stale_a_vs_b(world, tmp_path, monkeypatch)
    mirror_before = _tree(a.mirror)
    rejected_before = _tree(a.state / "push-rejected")
    seen_before = _tree(a.state / "lease-seen")
    index_before = {
        p.name: p.read_bytes()
        for p in sorted(a.cache.glob("index*"))
        if p.is_file() and not p.name.endswith("-shm")
    }
    publish.REFUSED.clear()
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert publish.REFUSED == {ulid: "stale-base"}
    assert _tree(a.mirror) == mirror_before
    assert _tree(a.state / "push-rejected") == rejected_before
    assert _tree(a.state / "lease-seen") == seen_before
    index_after = {
        p.name: p.read_bytes()
        for p in sorted(a.cache.glob("index*"))
        if p.is_file() and not p.name.endswith("-shm")
    }
    assert index_after == index_before
    assert _remote_bytes(world, ulid) == v2prime


def test_refuse_judges_the_snapshot_not_the_disk(world, tmp_path, monkeypatch):
    """C-880-14: a stage landing right before _prepare_updates does not fool publish.refuse."""
    a, ulid, folder, v2prime = _setup_stale_a_vs_b(world, tmp_path, monkeypatch)
    base_v2prime = hashlib.md5(v2prime).hexdigest()
    real_prepare = store._prepare_updates

    def swapping_prepare(*args, **kwargs):
        # Stage a replacement entry carrying base == remote V2' AFTER _upload_batch has built
        # its snapshot (and after sent_bases reread / unpaired check).
        store.stage(
            a,
            _header(ulid, "中途換成 base=R"),
            "## user\n中途換成 base=R\n",
            b'{"v": 3}',
            update=True,
            kind="continue",
            base=base_v2prime,
        )
        return real_prepare(*args, **kwargs)

    monkeypatch.setattr(store, "_prepare_updates", swapping_prepare)
    publish.REFUSED.clear()
    left = store.upload_batch(store.Drive(a), a)
    assert left == [ulid]
    # Must be stale-base (from snapshot V1), NOT unverified (unpaired) and NOT allowed (disk R).
    assert publish.REFUSED == {ulid: "stale-base"}
    assert _remote_bytes(world, ulid) == v2prime


def test_refuse_remotes_out_dict_is_the_value_used(world, tmp_path, monkeypatch):
    """C-880-23: remotes out-dict captures the remote md5 actually judged against."""
    a = machine(tmp_path, "a", monkeypatch)
    u_unmanaged = _new(a, "unmanaged")
    u_managed = _new(a, "managed")
    lease.mark_seen(a, u_managed)
    cache.pull(a, [u_unmanaged, u_managed], {})
    _edit(a, u_unmanaged, "unmanaged edit")
    _edit(a, u_managed, "managed edit")

    # For managed, put a DIFFERENT md5 in the passed `listed` vs what `_directed_look` returns.
    real_remote_u = hashlib.md5(_remote_bytes(world, u_unmanaged)).hexdigest()
    real_remote_m = hashlib.md5(_remote_bytes(world, u_managed)).hexdigest()
    stale_listed_m = "f" * 32
    assert real_remote_m != stale_listed_m

    items = [
        (u_unmanaged, {"session.md": real_remote_u}),
        (u_managed, {"session.md": stale_listed_m}),
    ]
    out: dict[str, str | None] = {}
    publish.REFUSED.clear()
    res_with = publish.refuse(store.Drive(a), a, items, remotes=out)
    assert out == {u_unmanaged: real_remote_u, u_managed: real_remote_m}

    # First call cleared the seen mark because Drive had no lease.json; restore it to compare fairly.
    lease.mark_seen(a, u_managed)
    publish.REFUSED.clear()
    res_without = publish.refuse(store.Drive(a), a, items)
    assert res_with == res_without
