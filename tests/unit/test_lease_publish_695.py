"""#695 C-6/C-7 publish side: the lease gate and the base check in front of every write.

Two machines share one fake Drive (`tests/fakes/fake_rclone.py`); each has its own state,
mirror and outbox, switched by environment. Clocks are pinned with `AGORA_NOW`, the settle
is 0 (`AGORA_LEASE_SETTLE`), and nothing sleeps. Nothing here reaches real Drive.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import json
import shutil
import socket
import sys
from pathlib import Path

import pytest

from agora import cache, header as h, lease, publish, store

FAKE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"
NOW = 1_800_000_000                    # a pinned wall clock (2027-01-15T08:00:00Z)
ME = "impl-owner-w1-1"
OTHER = "other-owner-w2-1"
HOST = socket.gethostname()
WRITES = {"copy", "copyto", "deletefile", "delete", "purge", "mkdir", "move"}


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
    monkeypatch.delenv("FAKE_RCLONE_FAIL", raising=False)
    return remote


def machine(tmp_path, name: str, monkeypatch, identity: str | None = ME) -> store.Paths:
    """Switch to one machine's local state (config, cache, state) and identity."""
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


def _header(ulid: str, title: str) -> dict:
    return {"type": "Session", "title": title, "tags": [], "id": f"agora:{ulid}", "refs": [],
            "case": None,
            "agora": {"header": 2, "created_at": "2026-10-02T00:00:00Z",
                      "updated_at": "2026-10-02T00:00:00Z", "relation": "import", "parents": [],
                      "source": {"agent": "opencode", "session_id": "ses_x",
                                 "created_at": "2026-10-01T00:00:00Z"}}}


def _new(paths, title="第一版") -> str:
    """A new session on this machine, staged, remembered and sent (its first version on Drive)."""
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, title), f"## user\n{title}\n", b'{"v": 1}')
    store.remember(paths, folder)
    assert store.upload_batch(store.Drive(paths), paths) == []
    return ulid


def _edit(paths, ulid, title, tags=None) -> Path:
    """An update staged here (`continue`'s kind), not yet sent."""
    hdr = _header(ulid, title)
    if tags is not None:
        hdr["tags"] = tags
    folder = store.stage(paths, hdr, f"## user\n{title}\n", b'{"v": 2}', update=True, kind="continue")
    store.remember(paths, folder)
    return folder


def _publish(paths) -> tuple[list[str], dict, list[str]]:
    """One round. What it refused is `publish.REFUSED` (C-8's one channel, cleared per round)."""
    said: list[str] = []
    publish.REFUSED.clear()
    left = store.upload_batch(store.Drive(paths), paths, warn=said.append)
    return left, dict(publish.REFUSED), said


def _remote_session(remote: Path, ulid: str) -> bytes:
    return (remote / "agora" / "sessions" / ulid / "session.md").read_bytes()


def _write_lease(remote: Path, ulid: str, owner: str, expires: float, *, epoch: int = 1,
                 host: str = HOST) -> None:
    started = expires - 600                      # a 600 s lease that ends at `expires`
    data = {"version": 1, "session_id": f"agora:{ulid}", "owner_id": owner, "host": host,
            "agent": None, "started_at": lease.timestamp(started), "expires_at": lease.timestamp(expires),
            "ttl": 600, "lease_epoch": epoch}
    (remote / "agora" / "sessions" / ulid / "lease.json").write_text(json.dumps(data), encoding="utf-8")


def _lease_on(remote: Path, ulid: str) -> dict:
    return json.loads((remote / "agora" / "sessions" / ulid / "lease.json").read_text(encoding="utf-8"))


# --- T-6: the base check, across two machines -------------------------------------


def test_first_publish_after_pull_on_a_machine_that_never_published_goes_through(world, tmp_path, monkeypatch):
    """T-6 ①: B has never published X; it pulls it, then edits and publishes over it."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    b = machine(tmp_path, "b", monkeypatch)
    cache.pull(b, [ulid], {})
    _edit(b, ulid, "B 改的")
    left, refusals, said = _publish(b)
    assert left == [] and refusals == {}, said
    assert "B 改的" in _remote_session(world, ulid).decode("utf-8")


def test_another_machines_publish_keeps_the_old_outbox_and_a_pull_redo_goes_through(world, tmp_path, monkeypatch):
    """T-6 ②: A stages over its mirror; B publishes first; A's entry is refused and kept.
    A moves the entry aside, pulls, stages again over the pulled version, and it goes."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})                       # A's mirror: v1, as Drive has it
    lease.mark_seen(a, ulid)                       # managed: this machine has seen a lease here (C-7)
    b = machine(tmp_path, "b", monkeypatch)
    cache.pull(b, [ulid], {})
    _edit(b, ulid, "B 先發佈")
    assert _publish(b)[0] == []

    a = machine(tmp_path, "a", monkeypatch)
    _edit(a, ulid, "A 的舊 outbox")
    left, refusals, said = _publish(a)
    assert left == [ulid] and refusals == {ulid: "stale-base"}, said
    assert "B 先發佈" in _remote_session(world, ulid).decode("utf-8"), "Drive keeps B's version"
    assert (a.outbox / ulid).is_dir(), "the outbox entry is kept, not cleaned"

    saved = tmp_path / "saved"
    shutil.move(str(a.outbox / ulid), str(saved))  # 人工保全（C-6 手動步驟）
    cache.pull(a, [ulid], {})
    _edit(a, ulid, "A 重做")
    left, refusals, said = _publish(a)
    assert left == [] and refusals == {}, said
    assert "A 重做" in _remote_session(world, ulid).decode("utf-8")


def test_another_machines_tags_only_change_refuses_the_old_outbox_too(world, tmp_path, monkeypatch):
    """T-6 ③: B changes only the header's tags. The bytes differ, so A's base no longer holds."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    lease.mark_seen(a, ulid)                       # managed: this machine has seen a lease here (C-7)
    b = machine(tmp_path, "b", monkeypatch)
    cache.pull(b, [ulid], {})
    _edit(b, ulid, "第一版", tags=["只改標籤"])
    assert _publish(b)[0] == []

    a = machine(tmp_path, "a", monkeypatch)
    _edit(a, ulid, "A 的舊 outbox")
    left, refusals, _ = _publish(a)
    assert refusals == {ulid: "stale-base"}

    shutil.move(str(a.outbox / ulid), str(tmp_path / "saved-tags"))
    cache.pull(a, [ulid], {})
    _edit(a, ulid, "A 重做")
    left, refusals, _ = _publish(a)
    assert left == [] and refusals == {}


def test_a_stage_over_a_claimed_done_entry_inherits_the_base_and_still_publishes(world, tmp_path, monkeypatch):
    """T-6: an uploader has `.done-X` (the version it is comparing); a new stage goes on top of
    it and inherits its base. The base is what Drive has, so the newer version still publishes."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    lease.mark_seen(a, ulid)                       # managed: this machine has seen a lease here (C-7)
    first = _edit(a, ulid, "第二版")
    done = a.outbox / f".done-{ulid}"
    first.rename(done)                              # the uploader claimed it
    _edit(a, ulid, "第三版（認領中再寫）")          # built over the claimed one, which is not on Drive yet
    store._put_back(done, a.outbox / ulid)          # ...and its send then failed: the newer one stays
    left, refusals, said = _publish(a)
    assert left == [] and refusals == {}, said
    assert "第三版" in _remote_session(world, ulid).decode("utf-8")


def test_an_update_whose_base_is_unknown_is_refused_with_8(world, tmp_path, monkeypatch):
    """T-6: an old-format `.update` (plain kind text, base unknown) is never published: 8."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    lease.mark_seen(a, ulid)                       # managed: this machine has seen a lease here (C-7)
    folder = _edit(a, ulid, "舊格式")
    (folder / store.UPDATE_MARK).write_text("continue", encoding="utf-8")
    left, refusals, _ = _publish(a)
    assert left == [ulid] and refusals == {ulid: "unverified"}
    assert "舊格式" not in _remote_session(world, ulid).decode("utf-8")


def test_a_refused_update_writes_no_content_and_no_clean_up(world, tmp_path, monkeypatch):
    """T-6: a refusal happens before any write: no segment, no session.md, no purge, no
    `lease.json` - the Drive bytes stay exactly as they were."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    lease.mark_seen(a, ulid)                       # managed: this machine has seen a lease here (C-7)
    before = _remote_session(world, ulid)
    b = machine(tmp_path, "b", monkeypatch)
    cache.pull(b, [ulid], {})
    _edit(b, ulid, "B 先")
    _publish(b)
    after_b = _remote_session(world, ulid)

    a = machine(tmp_path, "a", monkeypatch)
    _edit(a, ulid, "A 後")
    writes: list[list[str]] = []
    real = store.Drive._run

    def spy(self, *args, **kw):
        if args and args[0] in WRITES:
            writes.append(list(args))
        return real(self, *args, **kw)

    monkeypatch.setattr(store.Drive, "_run", spy)
    left, refusals, _ = _publish(a)
    assert refusals == {ulid: "stale-base"}
    assert writes == [], f"a refused update wrote to Drive: {writes}"
    assert _remote_session(world, ulid) == after_b != before


# --- C-6/C-7: leases in front of a publish -----------------------------------------


def test_a_lease_held_by_another_machine_refuses_with_occupied(world, tmp_path, monkeypatch):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _write_lease(world, ulid, OTHER, NOW + 300)
    _edit(a, ulid, "A 想寫")
    left, refusals, _ = _publish(a)
    assert left == [ulid] and refusals == {ulid: "occupied"}
    assert _lease_on(world, ulid)["owner_id"] == OTHER, "the other holder's lease is untouched"


def test_my_own_valid_lease_goes_through_and_is_not_extended(world, tmp_path, monkeypatch):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _write_lease(world, ulid, ME, NOW + 300)
    before = (world / "agora" / "sessions" / ulid / "lease.json").read_bytes()
    _edit(a, ulid, "自己的租約")
    left, refusals, said = _publish(a)
    assert left == [] and refusals == {}, said
    assert (world / "agora" / "sessions" / ulid / "lease.json").read_bytes() == before, "no renew here"


def test_my_expired_lease_inside_the_slack_is_lost(world, tmp_path, monkeypatch):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _write_lease(world, ulid, ME, NOW - 30)           # expired 30 s ago; slack is 90 s
    _edit(a, ulid, "過期但未過 slack")
    left, refusals, _ = _publish(a)
    assert refusals == {ulid: "lost"}


def test_another_expired_lease_past_the_slack_is_taken_over(world, tmp_path, monkeypatch):
    """C-4 takeover: past `expires_at + 90 s` the publish takes the lease over and goes."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _write_lease(world, ulid, OTHER, NOW - 300)       # 300 s past: beyond the 90 s slack
    _edit(a, ulid, "接手後發佈")
    left, refusals, said = _publish(a)
    assert left == [] and refusals == {}, said
    assert _lease_on(world, ulid)["owner_id"] == ME
    assert _lease_on(world, ulid)["lease_epoch"] == 2


def test_a_lease_with_no_identity_is_unverified(world, tmp_path, monkeypatch):
    """C-7: no identity and a lease on Drive: 8, never a pretend pass."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _write_lease(world, ulid, OTHER, NOW + 300)
    a = machine(tmp_path, "a", monkeypatch, identity=None)
    _edit(a, ulid, "沒有身分")
    left, refusals, _ = _publish(a)
    assert refusals == {ulid: "unverified"}


def test_a_lease_in_a_folder_with_no_session_is_unverified(world, tmp_path, monkeypatch):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    (world / "agora" / "sessions" / ulid / "session.md").unlink()
    _write_lease(world, ulid, OTHER, NOW + 300)
    _edit(a, ulid, "只剩租約")
    left, refusals, _ = _publish(a)
    assert left == [ulid] and refusals == {ulid: "unverified"}, "a lease with no session is not one"
    assert not (world / "agora" / "sessions" / ulid / "session.md").exists(), "nothing was written"


def test_a_lease_seen_mark_is_created_when_a_lease_is_seen_and_dropped_when_it_is_gone(world, tmp_path, monkeypatch):
    """C-7: the mark is kept while a lease is seen and removed by a look that shows none."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _write_lease(world, ulid, ME, NOW + 300)
    _edit(a, ulid, "記號")
    assert _publish(a)[0] == []
    assert lease.seen_path(a, ulid).exists()
    (world / "agora" / "sessions" / ulid / "lease.json").unlink()
    _edit(a, ulid, "記號又沒了")
    assert _publish(a)[0] == []
    assert not lease.seen_path(a, ulid).exists(), "a look with a session and no lease drops the mark"


def test_an_offline_round_with_a_mark_is_refused_and_without_one_only_waits(world, tmp_path, monkeypatch):
    """C-7: offline with a mark on the session is 8; offline with no mark is the existing wait.

    PR-3 (C-13): a ≤K update round asks one directed look per update and no whole listing,
    so "offline" is a look that fails (`Drive.list_one`); the round's answer is unchanged."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    lease.mark_seen(a, ulid)

    def offline(self, *args, **kwargs):
        raise store.StoreError("離線")
    monkeypatch.setattr(store.Drive, "list_one", offline)
    _edit(a, ulid, "離線有記號")
    left, refusals, _ = _publish(a)
    assert left == [ulid] and refusals == {ulid: "unverified"}


def test_a_mirror_push_over_a_lease_held_by_another_is_refused(world, tmp_path, monkeypatch):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _write_lease(world, ulid, OTHER, NOW + 300)
    hdr = h.split_document((a.mirror / ulid / "session.md").read_text(encoding="utf-8"))[0]
    with pytest.raises(lease.LeaseError) as caught:
        store.push_mirror(store.Drive(a), a, ulid, hdr)
    assert caught.value.code == "occupied"


def _new_without_raw(paths, title="無 raw") -> str:
    """A merge: a session with no raw (`_push_session_md_only`), sent once."""
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, title), f"## user\n{title}\n", None)
    store.remember(paths, folder)
    assert store.upload_batch(store.Drive(paths), paths) == []
    return ulid


def test_a_raw_less_mirror_push_over_a_lease_held_by_another_is_refused(world, tmp_path, monkeypatch):
    """J-695-36: the md-only path checks too (M15): another holder's lease is 7, and nothing is sent."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new_without_raw(a)
    cache.pull(a, [ulid], {})
    (a.mirror / ulid / "session.md").write_text(
        (a.mirror / ulid / "session.md").read_text(encoding="utf-8") + "\n本機改的\n", encoding="utf-8")
    _write_lease(world, ulid, OTHER, NOW + 300)
    publish.REFUSED.clear()
    assert cache.push(a, [ulid], {}) == (0, 1)
    assert publish.REFUSED == {ulid: "occupied"}
    assert "本機改的" not in _remote_session(world, ulid).decode("utf-8"), "the refused edit is not sent"


def test_a_raw_less_mirror_push_with_a_mark_and_no_way_to_look_is_8(world, tmp_path, monkeypatch):
    """J-695-36: the md-only path checks too: a lease seen here and a look that fails is 8, not sent."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new_without_raw(a)
    cache.pull(a, [ulid], {})
    lease.mark_seen(a, ulid)
    (a.mirror / ulid / "session.md").write_text(
        (a.mirror / ulid / "session.md").read_text(encoding="utf-8") + "\n離線改的\n", encoding="utf-8")
    monkeypatch.setenv("FAKE_RCLONE_FAIL", ulid)     # only the directed look of this session fails
    publish.REFUSED.clear()
    assert cache.push(a, [ulid], {}) == (0, 1)
    assert publish.REFUSED == {ulid: "unverified"}
    monkeypatch.delenv("FAKE_RCLONE_FAIL")
    assert "離線改的" not in _remote_session(world, ulid).decode("utf-8")


# --- T-7: the ordinary batch adds no look ------------------------------------------


def test_an_ordinary_update_round_looks_only_to_confirm(world, tmp_path, monkeypatch):
    """T-7 -> C-2 (#817) -> C-13 (#787): no lease and no mark, so the lease gate adds no look.

    The three looks of a ≤K update round are the existence check, the state right before
    the copies, and the confirmation - all of them the same folder, and none of them a
    lease look."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _edit(a, ulid, "正常更新")
    looks: list[str] = []
    real = store._directed_look
    real_confirmation = store._confirmation_look
    monkeypatch.setattr(store, "_directed_look", lambda drive, u: looks.append(u) or real(drive, u))
    monkeypatch.setattr(store, "_confirmation_look",
                        lambda drive, u: looks.append(u) or real_confirmation(drive, u))
    assert _publish(a)[0] == []
    assert looks == [ulid] * 3, f"送出前 2 次、確認 1 次，租約檢查沒有加：{looks}"


# --- T-6 mechanical: every write to a session is behind a check of that ID ----------


def _ids_of_write(args: list[str], files_from: dict[str, list[str]]) -> set[str]:
    """The session IDs one rclone write names: from its arguments or its `--files-from` list.

    A write is one with a `gdrive:` argument. The destination is not always the last argument
    (`copy <src> gdrive:sessions --files-from <list>` ends with the list path), so any of them
    counts. A download (`copyto gdrive:… <local>`) matches too: that only makes the spy stricter.
    """
    ids: set[str] = set()
    if not any(a.startswith("gdrive:") for a in args):
        return ids
    for a in args:
        if a.startswith("gdrive:sessions/"):
            ids.add(a[len("gdrive:sessions/"):].split("/", 1)[0])
    if "--files-from" in args:
        path = args[args.index("--files-from") + 1]
        for line in files_from.get(path, []):
            ids.add(line.split("/", 1)[0])
    return ids


def test_every_session_write_is_behind_a_check_of_its_id(world, tmp_path, monkeypatch):
    """T-6 mechanical: rclone is spied; each write naming a session ID must come after the
    lease gate (or the base check) of that ID. `lease.json`'s own writes are the only exemption."""
    a = machine(tmp_path, "a", monkeypatch)
    one = _new(a, "一")
    two = _new(a, "二")
    cache.pull(a, [one, two], {})
    _write_lease(world, two, OTHER, NOW - 300)        # a takeover in the same round
    _edit(a, one, "一改")
    _edit(a, two, "二改")
    checked: set[str] = set()
    written: set[str] = set()                  # every ID a write named, from its arguments or list
    trail: list[tuple[str, set[str]]] = []
    real_run = store.Drive._run
    real_gate = lease.gate

    def gate(drive, paths_, items):
        for ulid, _ in items:
            checked.add(ulid)
        return real_gate(drive, paths_, items)

    def spy(self, *args, **kw):
        if args and args[0] in WRITES:
            files_from = {}
            if "--files-from" in args:
                path = args[args.index("--files-from") + 1]
                try:
                    files_from[path] = Path(path).read_text(encoding="utf-8").split()
                except OSError:
                    pass
            ids = _ids_of_write(list(args), files_from)
            written.update(ids)
            is_lease_file = any(a.endswith("lease.json") for a in args)
            trail.append((args[0], ids - checked if not is_lease_file else set()))
        return real_run(self, *args, **kw)

    monkeypatch.setattr(lease, "gate", gate)
    monkeypatch.setattr(store.Drive, "_run", spy)
    left, refusals, said = _publish(a)
    assert left == [] and refusals == {}, said
    unchecked = [t for t in trail if t[1]]
    assert unchecked == [], f"writes not behind a check of their ID: {unchecked}"
    assert trail, "the round wrote something, so the guard had something to check"
    assert {one, two} <= written, f"the spy must see the IDs the batch copy names, got {written}"


# --- T-10: the residual the design admits, reproduced as it is ---------------------


def test_t10_a_checked_publish_is_overwritten_by_a_release_in_its_window(world, tmp_path, monkeypatch):
    """T-10: A passes the check, then B publishes and releases in the window before A's copy.
    A's copy lands over B's version. The protocol does not refuse this (C-10, §3: the window
    and the same-identity release are residual risks); the test shows the overwrite happens."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    lease.mark_seen(a, ulid)                       # managed: this machine has seen a lease here (C-7)
    _edit(a, ulid, "A 的版本")
    fired: list[int] = []
    real = store._copy_batch

    def window(drive, paths_, names, **kw):
        if not fired:
            fired.append(1)
            b = machine(tmp_path, "b", monkeypatch, identity=OTHER)
            cache.pull(b, [ulid], {})
            _edit(b, ulid, "B 在窗口內發佈")
            assert store.upload_batch(store.Drive(b), b) == []
            machine(tmp_path, "a", monkeypatch)          # back to A's state for the rest of the round
        return real(drive, paths_, names, **kw)

    monkeypatch.setattr(store, "_copy_batch", window)
    left, refusals, said = _publish(a)
    assert fired, "the window ran"
    assert left == [] and refusals == {}, said
    assert "A 的版本" in _remote_session(world, ulid).decode("utf-8")
    assert "B 在窗口內發佈" not in _remote_session(world, ulid).decode("utf-8"), "B's version is gone: the residual"


# --- C-6: lease.json is not a foreign file for the recreated check -----------------


def test_recreated_check_does_not_count_a_lease_as_a_foreign_file(monkeypatch):
    say = lambda line: None
    monkeypatch.setattr(store, "_directed_look",
                        lambda drive, u: store._Look(True, {"session.md": "a", "lease.json": "b"}))
    assert store._recreated_by_us(None, "X", {"session.md"}, say) is True

    monkeypatch.setattr(store, "_directed_look",
                        lambda drive, u: store._Look(True, {"session.md": "a", "lease.json": "b",
                                                            "foreign.txt": "c"}))
    blocked: list[str] = []
    assert store._recreated_by_us(None, "X", {"session.md"}, say, blocked) is False
    assert blocked == ["foreign.txt"], "the other files still block"


# --- C-7: the detached uploader refuses the same way --------------------------------


def test_a_detached_round_refuses_with_the_same_codes_and_keeps_the_entry(world, tmp_path, monkeypatch):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _edit(a, ulid, "A 的版本")
    _write_lease(world, ulid, OTHER, NOW + 300)
    said: list[str] = []
    publish.REFUSED.clear()
    left = store.upload_batch(store.Drive(a), a, warn=said.append, notices=True)
    assert left == [ulid] and publish.REFUSED == {ulid: "occupied"}
    assert any(line.startswith(f"agora-lease-conflict agora:{ulid} occupied") for line in said), said
    assert (a.outbox / ulid).is_dir()


def test_an_edit_landing_just_after_our_claim_is_rebased_on_the_version_we_sent(world, tmp_path, monkeypatch):
    """The newer version lands in `outbox/<ULID>` after our `.done-` claim and before the
    confirmation reads it: the sent version is confirmed, the newer one is built on it, so
    its base becomes the md5 we just sent and the next round publishes it."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    lease.mark_seen(a, ulid)                       # managed: this machine has seen a lease here (C-7)
    _edit(a, ulid, "第二版")
    fired: list[int] = []
    real = store._entry_md5s

    def edit_during_confirm(folder, **kw):
        if not fired and folder.name == f".done-{ulid}":
            fired.append(1)
            _edit(a, ulid, "第三版（確認期間寫的）")   # outbox/<ULID> is plain again: a new stage
        return real(folder, **kw)

    monkeypatch.setattr(store, "_entry_md5s", edit_during_confirm)
    left, refusals, said = _publish(a)
    assert fired, "the edit landed during the confirmation"
    assert left == [ulid] and refusals == {}, said        # the newer one waits for the next round
    assert store.update_base(a.outbox / ulid) == store.md5_file(world / "agora" / "sessions" / ulid / "session.md"), \
        "rebased on the version Drive has now"
    monkeypatch.setattr(store, "_entry_md5s", real)
    assert _publish(a)[0] == []
    assert "第三版" in _remote_session(world, ulid).decode("utf-8")


# --- J-695-26: several takeovers in one round share one settle ----------------------


def test_two_takeovers_in_one_round_wait_one_settle_and_both_read_back(world, tmp_path, monkeypatch):
    a = machine(tmp_path, "a", monkeypatch)
    one = _new(a, "一")
    two = _new(a, "二")
    cache.pull(a, [one, two], {})
    _write_lease(world, one, OTHER, NOW - 300)            # both past the slack: both are taken over
    _write_lease(world, two, OTHER, NOW - 300)
    for u in (one, two):
        lease.mark_seen(a, u)
    _edit(a, one, "一改")
    _edit(a, two, "二改")
    waits: list[float] = []
    real_init = lease.Leases.__init__

    def counting_init(self, drive, **kw):
        kw.setdefault("waiter", lambda seconds: waits.append(seconds))
        real_init(self, drive, **kw)

    monkeypatch.setattr(lease.Leases, "__init__", counting_init)
    left, refusals, said = _publish(a)
    assert left == [] and refusals == {}, said
    assert len(waits) == 1, f"one settle for the whole round, got {len(waits)}"
    assert _lease_on(world, one)["owner_id"] == ME and _lease_on(world, two)["owner_id"] == ME


# --- J-695-27: the real detached uploader, as a child process -----------------------


def test_the_detached_uploader_as_a_child_process_refuses_and_says_so_in_upload_log(world, tmp_path, monkeypatch):
    """The real `python -m agora.background`, with its stderr on `state/upload.log` as
    `background.start` puts it (that call returns before the child ends, so this waits instead).
    The refused entry stays, the log has the C-8 marker with the foreground's `agora:<ULID>`, and
    the child exits 0: a detached run is not given the refusal's exit code (J-695-37)."""
    import os
    import subprocess
    src = Path(__file__).resolve().parent.parent.parent / "src"
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _write_lease(world, ulid, OTHER, NOW + 300)
    _edit(a, ulid, "子行程發佈")
    monkeypatch.delenv("AGORA_UPLOAD", raising=False)
    with open(a.state / "upload.log", "ab") as log:
        proc = subprocess.run([sys.executable, "-m", "agora.background"], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=log, timeout=120,
                              env={**os.environ, "PYTHONPATH": str(src)})
    assert proc.returncode == 0
    assert (a.outbox / ulid).is_dir(), "the refused entry stays in the outbox"
    lines = (a.state / "upload.log").read_text(encoding="utf-8").splitlines()
    assert any(f"agora-lease-conflict agora:{ulid} occupied" in line for line in lines), lines   # after "[agora] "
    assert not any(f"agora-lease-conflict {ulid}" in line for line in lines), "the ID is agora:<ULID>, as in the foreground"
    assert "子行程發佈" not in _remote_session(world, ulid).decode("utf-8")


def test_a_managed_round_whose_copy_already_landed_passes_on_our_own_version(world, tmp_path, monkeypatch):
    """A crashed round left our session.md on Drive (the base no longer matches), and the
    session is managed: the remote version is exactly ours, so nothing is overwritten and it passes."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    lease.mark_seen(a, ulid)
    folder = _edit(a, ulid, "崩潰前已寫上去")
    shutil.copy(folder / "session.md", world / "agora" / "sessions" / ulid / "session.md")
    left, refusals, said = _publish(a)
    assert left == [] and refusals == {}, said
    assert "崩潰前已寫上去" in _remote_session(world, ulid).decode("utf-8")


# --- J-695-31: the entry changes between the reads that make one snapshot -------------


def _swap_marker_during_read(monkeypatch, folder_name: str, new_base: str) -> None:
    """The stage swap the design means: right after the documents are read, the entry's marker is
    replaced (another base), as a stage landing in that moment would do."""
    real = store._entry_for_batch

    def swapping(folder, **kw):
        out = real(folder, **kw)
        if folder.name == folder_name:
            (folder / store.UPDATE_MARK).write_text(
                json.dumps({"version": 1, "kind": "continue", "base_md5": new_base}), encoding="utf-8")
        return out

    monkeypatch.setattr(store, "_entry_for_batch", swapping)


def test_a_managed_entry_that_changes_while_it_is_read_is_refused_with_8_and_kept(world, tmp_path, monkeypatch):
    """J-31: the base was read before and after the documents, and the two differ: no guess, 8, the
    outbox entry stays and Drive is not written."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    lease.mark_seen(a, ulid)
    _edit(a, ulid, "讀取途中換掉")
    before = _remote_session(world, ulid)
    _swap_marker_during_read(monkeypatch, ulid, "0" * 32)
    left, refusals, said = _publish(a)
    assert left == [ulid] and refusals == {ulid: "unverified"}, said
    assert _remote_session(world, ulid) == before, "nothing was written"
    assert (a.outbox / ulid).is_dir(), "the entry is kept"


def test_an_unmanaged_entry_that_changes_while_it_is_read_is_unverified_then_publishes(world, tmp_path, monkeypatch):
    """Revised J-24 (#880 C-880-6): an unpaired unmanaged entry is unverified (8) and kept,
    then publishes on the next round once no longer unpaired (with base == remote)."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _edit(a, ulid, "不受管也照舊")
    orig_base = store.update_base(a.outbox / ulid)
    orig_entry_for_batch = store._entry_for_batch
    before = _remote_session(world, ulid)
    _swap_marker_during_read(monkeypatch, ulid, "0" * 32)
    left, refusals, said = _publish(a)
    assert left == [ulid] and refusals == {ulid: "unverified"}, said
    assert _remote_session(world, ulid) == before, "nothing was written"
    assert (a.outbox / ulid).is_dir(), "the entry is kept"
    monkeypatch.setattr(store, "_entry_for_batch", orig_entry_for_batch)
    store.mark_update(a.outbox / ulid, store.update_kind(a.outbox / ulid), orig_base)
    left, refusals, said = _publish(a)
    assert left == [] and refusals == {}, said
    assert "不受管也照舊" in _remote_session(world, ulid).decode("utf-8")
