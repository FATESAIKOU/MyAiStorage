import _guard  # noqa: F401

# #946: a local write that follows an unconfirmed upload of the same session is not refused as
# `stale-base`. Contracts C-946-1..10 (and 2b) of docs/design-notes/946-stale-base-local-race.md.
# Everything runs against the fake Drive (`tests/fakes/fake_rclone.py`) on one machine; the
# crashes are real `os._exit(137)` runs of the CLI in a child process (AGORA_TEST_FAULT), and
# the lock-held cases hold `edit-locks/<ULID>.lock` from the test itself with timeout 0.

import contextlib
import hashlib
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from agora import background, cas_edit, cli, header as h, lease, publish, session_writeback, store
from agora.exit_codes import EXIT_LEASE_CONFLICT, EXIT_LOCKED

FAKE_RCLONE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"
CLI_MAIN = "import sys; from agora import cli; sys.exit(cli.main(sys.argv[1:]))"
ME = "impl-owner-w1-1"
NOW = 1_800_000_000          # a pinned wall clock, as the lease tests pin theirs


@pytest.fixture
def world(tmp_path, monkeypatch):
    """One machine, a fake Drive, inline upload, and a zero lock wait: a held lock fails at once."""
    remote = tmp_path / "remote"
    remote.mkdir()
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f'#!/bin/sh\nexec {sys.executable} {FAKE_RCLONE} "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    root = tmp_path / "m"
    for sub in ("config", "cache", "state"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AGORA_CONFIG", str(root / "config"))
    monkeypatch.setenv("AGORA_CACHE_DIR", str(root / "cache"))
    monkeypatch.setenv("AGORA_STATE_DIR", str(root / "state"))
    monkeypatch.setenv("ANGAREION_IDENTITY", ME)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    monkeypatch.setenv("AGORA_LEASE_SETTLE", "0")
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    monkeypatch.setenv("AGORA_EDIT_LOCK_TIMEOUT", "0")
    monkeypatch.delenv("FAKE_RCLONE_FAIL", raising=False)
    monkeypatch.delenv("FAKE_RCLONE_OMIT", raising=False)
    monkeypatch.delenv("AGORA_TEST_FAULT", raising=False)
    publish.REFUSED.clear()
    return remote


def _header(ulid: str, title: str = "第一版", tags=None) -> dict:
    return {"type": "Session", "title": title, "tags": list(tags or []), "id": f"agora:{ulid}",
            "refs": [], "case": None,
            "agora": {"header": h.HEADER_VERSION, "created_at": "2026-10-02T00:00:00Z",
                      "updated_at": "2026-10-02T00:00:00Z", "relation": "import", "parents": [],
                      "source": {"agent": "opencode", "session_id": "ses_946",
                                 "created_at": "2026-10-01T00:00:00Z"}}}


def _session(paths: store.Paths, title: str = "第一版") -> tuple[str, str]:
    """A session that is on Drive (V0) and in the mirror, with nothing waiting in the outbox."""
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, title), f"## user\n{title}\n", b'{"v": 1}')
    store.remember(paths, folder)
    background.start(paths)
    assert ulid not in store.waiting_ulids(paths), "the fixture leaves nothing waiting"
    return f"agora:{ulid}", ulid


def _run(capsys, *argv):
    capsys.readouterr()
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def _crash_edit(sid: str, tag: str) -> None:
    """`edit --add-tag <tag>` that dies right after its session.md is on Drive (C-946-1's alpha)."""
    env = {**os.environ, "AGORA_TEST_FAULT": "after-session-upload"}
    proc = subprocess.run([sys.executable, "-c", CLI_MAIN, "edit", "session", sid, "--add-tag", tag],
                          env=env, capture_output=True, text=True, timeout=300)
    assert proc.returncode == 137, proc.stderr


def _cloud_bytes(remote: Path, ulid: str) -> bytes:
    return (remote / "agora" / "sessions" / ulid / "session.md").read_bytes()


def _cloud_tags(remote: Path, ulid: str) -> list[str]:
    hdr, _ = h.split_document(_cloud_bytes(remote, ulid).decode("utf-8"))
    return sorted(hdr.get("tags") or [])


def _md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def _tree(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _entry(paths: store.Paths, ulid: str) -> Path:
    return store.outbox_folders(paths)[ulid]


def _marker(folder: Path) -> dict:
    """The `.update` marker as the file holds it (base_md5, sent_md5, ...), read without the helpers."""
    return json.loads(folder.joinpath(store.UPDATE_MARK).read_text(encoding="utf-8"))


def _write_lease(remote: Path, ulid: str, owner: str) -> None:
    """A valid lease held by `owner` on Drive, so the session is managed (C-946-7)."""
    expires = NOW + 600
    data = {"version": 1, "session_id": f"agora:{ulid}", "owner_id": owner, "host": socket.gethostname(),
            "agent": None, "started_at": lease.timestamp(expires - 600), "expires_at": lease.timestamp(expires),
            "ttl": 600, "lease_epoch": 1}
    (remote / "agora" / "sessions" / ulid / "lease.json").write_text(json.dumps(data), encoding="utf-8")


# --- C-946-1: an upload that is not confirmed does not block the next edit ----------------

def test_c946_1_edit_after_an_unconfirmed_upload_goes_through(world, capsys):
    paths = store.Paths.from_env()
    sid, ulid = _session(paths)
    _crash_edit(sid, "alpha")                                    # session.md is on Drive, not confirmed
    assert _cloud_tags(world, ulid) == ["alpha"]
    code, _, err = _run(capsys, "edit", "session", sid, "--add-tag", "beta")
    assert code == 0, err
    assert _cloud_tags(world, ulid) == ["alpha", "beta"]
    assert not store.waiting_ulids(paths)
    assert "stale-base" not in err and publish.REFUSED == {}


# --- C-946-2: a writer that read its base before an upload ran is not refused --------------

def test_c946_2_upload_between_a_writers_base_read_and_swap_does_not_refuse_the_writer(world, monkeypatch):
    paths = store.Paths.from_env()
    sid, ulid = _session(paths)
    a = store.stage(paths, _header(ulid, "A"), "## user\nA\n", b'{"v": 2}', update=True, kind="continue")
    store.remember(paths, a)                                     # A waits, unsent, over V0
    real_stage_base = publish.stage_base
    seen = {}

    def read_then_upload(p, u):
        base = real_stage_base(p, u)                             # the writer has read its base (V0)
        seen["left"] = store.push_outbox(store.Drive(p), p)      # an upload runs before the swap
        return base
    monkeypatch.setattr(publish, "stage_base", read_then_upload)
    with cas_edit.session_write_lock(paths, ulid):
        store.stage(paths, _header(ulid, "B"), "## user\nB\n", b'{"v": 3}', update=True, kind="continue")
    monkeypatch.setattr(publish, "stage_base", real_stage_base)
    assert seen["left"] == [ulid]                                # that upload could not take the lock
    assert publish.REFUSED == {}
    assert store.push_outbox(store.Drive(paths), paths) == []
    assert publish.REFUSED == {}, "B must not be refused as stale-base"
    assert "\nB\n" in _cloud_bytes(world, ulid).decode("utf-8")


# --- C-946-2b: a confirmation that finds the session lock held does not confirm -----------

def test_c946_2b_writer_holding_the_lock_after_the_copy_is_sent_by_the_next_round(world, monkeypatch):
    paths = store.Paths.from_env()
    sid, ulid = _session(paths)
    a = store.stage(paths, _header(ulid, "A"), "## user\nA\n", b'{"v": 2}', update=True, kind="continue")
    store.remember(paths, a)
    v0 = store.update_base(_entry(paths, ulid))                   # V0 as the uploader reads it
    sent_a = _md5(a.joinpath("session.md").read_bytes())
    real_copy = store._copy_batch
    state = {}

    def copy_then_writer(drive, p, names, source=None):
        real_copy(drive, p, names, source=source)
        if "stack" in state or not any(n.endswith("/session.md") for n in names):
            return
        state["stack"] = stack = contextlib.ExitStack()
        stack.enter_context(cas_edit.session_write_lock(p, ulid))   # the writer, after A's copy
        store.stage(p, _header(ulid, "B"), "## user\nB\n", b'{"v": 3}', update=True, kind="continue")
        marker = _marker(store.outbox_folders(p)[ulid])
        state["marker"] = (marker.get("base_md5"), marker.get("sent_md5"))
    monkeypatch.setattr(store, "_copy_batch", copy_then_writer)
    try:
        left = store.push_outbox(store.Drive(paths), paths)      # this round sends A
    finally:
        state["stack"].close()
    assert ulid in left
    assert state["marker"] == (v0, sent_a), "B inherits the base and the sent md5 of what A put on Drive"
    monkeypatch.setattr(store, "_copy_batch", real_copy)
    assert store.push_outbox(store.Drive(paths), paths) == []
    assert publish.REFUSED == {}
    assert "B" in _cloud_bytes(world, ulid).decode("utf-8")


def test_c946_2b_confirmation_holds_the_session_lock(world, monkeypatch):
    """The confirmation of an entry (rename, compare, bookkeeping) holds the session lock: a writer
    cannot take it in the middle. The probe runs inside the comparison and fails if it gets it."""
    paths = store.Paths.from_env()
    sid, ulid = _session(paths)
    a = store.stage(paths, _header(ulid, "A"), "## user\nA\n", b'{"v": 2}', update=True, kind="continue")
    store.remember(paths, a)
    real_md5s = store._entry_md5s
    probe = {}

    def writer_probe(folder, **kw):
        try:
            with cas_edit.session_write_lock(paths, ulid):
                probe["got"] = True
        except store.StoreError:
            probe["got"] = False
        return real_md5s(folder, **kw)
    monkeypatch.setattr(store, "_entry_md5s", writer_probe)
    assert store.push_outbox(store.Drive(paths), paths) == []
    assert probe == {"got": False}


# --- C-946-3: a round that cannot take the lock or write the marker does not send ---------

def test_c946_3_a_held_session_lock_keeps_the_entry_and_sends_nothing(world):
    paths = store.Paths.from_env()
    sid, ulid = _session(paths)
    store.remember(paths, store.stage(paths, _header(ulid, "A"), "## user\nA\n", b'{"v": 2}',
                                      update=True, kind="continue"))
    before = _cloud_bytes(world, ulid)
    with cas_edit.session_write_lock(paths, ulid):
        left = store.push_outbox(store.Drive(paths), paths)
    assert left == [ulid]
    assert _cloud_bytes(world, ulid) == before
    assert ulid in store.waiting_ulids(paths)
    assert ulid not in publish.REFUSED


def test_c946_3_a_marker_that_cannot_be_written_sends_nothing(world, monkeypatch):
    paths = store.Paths.from_env()
    sid, ulid = _session(paths)
    store.remember(paths, store.stage(paths, _header(ulid, "A"), "## user\nA\n", b'{"v": 2}',
                                      update=True, kind="continue"))
    before = _cloud_bytes(world, ulid)
    real_write = store.write_atomic

    def no_marker(path, text):
        if path.name == store.UPDATE_MARK:
            raise OSError("disk full (test)")
        return real_write(path, text)
    monkeypatch.setattr(store, "write_atomic", no_marker)
    left = store.push_outbox(store.Drive(paths), paths)
    assert left == [ulid]
    assert _cloud_bytes(world, ulid) == before
    assert ulid in store.waiting_ulids(paths)
    assert ulid not in publish.REFUSED


# --- C-946-4: after the copy, the marker says what was sent, and a stage inherits it -------

def test_c946_4_the_marker_keeps_the_sent_md5_and_a_stage_inherits_it(world, capsys):
    paths = store.Paths.from_env()
    sid, ulid = _session(paths)
    v0 = _md5(_cloud_bytes(world, ulid))
    _crash_edit(sid, "alpha")
    sent = _md5(_cloud_bytes(world, ulid))
    assert sent != v0
    marker = _marker(_entry(paths, ulid))
    assert marker["sent_md5"] == sent and marker["base_md5"] == v0
    newer = store.stage(paths, _header(ulid, "C"), "## user\nC\n", b'{"v": 4}', update=True, kind="continue")
    assert _marker(newer)["base_md5"] == v0 and _marker(newer)["sent_md5"] == sent


# --- C-946-5: a round whose session.md copy fails does not strand the next version -----------

def test_c946_5_a_failed_session_copy_after_an_unconfirmed_upload_does_not_strand_the_next_edit(world, capsys, monkeypatch):
    paths = store.Paths.from_env()
    sid, ulid = _session(paths)
    _crash_edit(sid, "alpha")                                    # alpha: on Drive, unconfirmed
    real_copy = store._copy_batch
    failing = {"on": True}

    def copy_fails_for_session_md(drive, p, names, source=None):
        if failing["on"] and any(n.endswith("/session.md") for n in names):
            raise store.StoreError("替身：session.md 的 copy 丟錯")
        return real_copy(drive, p, names, source=source)
    monkeypatch.setattr(store, "_copy_batch", copy_fails_for_session_md)
    _run(capsys, "edit", "session", sid, "--add-tag", "beta")   # beta: its copy fails, nothing confirmed
    failing["on"] = False
    monkeypatch.setattr(store, "_copy_batch", real_copy)
    code, _, err = _run(capsys, "edit", "session", sid, "--add-tag", "gamma")
    assert code == 0, err
    assert _cloud_tags(world, ulid) == ["alpha", "beta", "gamma"]
    assert publish.REFUSED == {}


def test_c946_5_the_marker_base_follows_drive_when_the_copy_fails(world, capsys, monkeypatch):
    """Companion to C-946-5: a round that finds Drive at A records A as the base of what it was
    about to send, before its copy fails (the base update is what the next round relies on)."""
    paths = store.Paths.from_env()
    sid, ulid = _session(paths)
    _crash_edit(sid, "alpha")
    a_on_drive = _md5(_cloud_bytes(world, ulid))

    def copy_fails(*a, **k):
        raise store.StoreError("替身：copy 丟錯")
    monkeypatch.setattr(store, "_copy_batch", copy_fails)
    _run(capsys, "edit", "session", sid, "--add-tag", "beta")
    assert store.update_base(_entry(paths, ulid)) == a_on_drive


# --- C-946-6: a version another machine put on Drive is still refused --------------------

def test_c946_6_another_machines_version_after_an_unconfirmed_upload_is_still_stale_base(world, capsys):
    paths = store.Paths.from_env()
    sid, ulid = _session(paths)
    _crash_edit(sid, "alpha")
    other = _cloud_bytes(world, ulid) + "\n別台的補充\n".encode("utf-8")
    (world / "agora" / "sessions" / ulid / "session.md").write_bytes(other)
    code, _, err = _run(capsys, "edit", "session", sid, "--add-tag", "beta")
    assert code == EXIT_LEASE_CONFLICT, err
    assert publish.REFUSED == {ulid: "stale-base"}
    assert _cloud_bytes(world, ulid) == other


# --- C-946-7: the same for a managed session (this machine holds the lease) --------------

def test_c946_7_managed_session_unconfirmed_upload_does_not_block_the_next_edit(world, capsys):
    paths = store.Paths.from_env()
    sid, ulid = _session(paths)
    _write_lease(world, ulid, ME)
    _crash_edit(sid, "alpha")
    code, _, err = _run(capsys, "edit", "session", sid, "--add-tag", "beta")
    assert code == 0, err
    assert _cloud_tags(world, ulid) == ["alpha", "beta"]
    assert publish.REFUSED == {}


# --- C-946-8: an in-place re-import waits for the session lock and exits 4 ---------------

@pytest.fixture
def importer(world, tmp_path, monkeypatch):
    """The `import session` of test_cli.py over a fake opencode session (in-process)."""
    import test_cli
    agent = test_cli.FakeAgent()
    monkeypatch.setattr(cli, "load_agent", lambda name: agent)
    monkeypatch.setattr(cli, "_start_child", test_cli.in_process_start_child)
    return agent


def _import(capsys):
    return _run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")


def test_c946_8_reimport_with_the_session_lock_held_exits_4_and_writes_nothing(importer, capsys):
    paths = store.Paths.from_env()
    _, first, _ = _import(capsys)
    ulid = first.strip().split(":")[1]
    importer.sessions["ses_a"].append("新的一則")
    before = (_tree(paths.outbox), _tree(paths.mirror))
    with cas_edit.session_write_lock(paths, ulid):
        code, _, err = _import(capsys)
    assert code == EXIT_LOCKED, err
    assert (_tree(paths.outbox), _tree(paths.mirror)) == before


# --- C-946-9 and C-946-10: the re-import's comparison is made under the lock ----------------

def test_c946_9_reimport_keeps_an_edit_that_landed_while_it_fetched_the_old_raw(importer, capsys, monkeypatch):
    paths = store.Paths.from_env()
    _, first, _ = _import(capsys)
    ulid = first.strip().split(":")[1]
    sid = f"agora:{ulid}"
    importer.sessions["ses_a"].append("新的一則")
    real_fetch = store.fetch_raw
    done = {}

    def fetch_then_edit(*a, **k):
        out = real_fetch(*a, **k)
        if not done:
            done["x"] = True
            code, _, err = _run(capsys, "edit", "session", sid, "--add-tag", "beta")
            assert code == 0, err
        return out
    monkeypatch.setattr(store, "fetch_raw", fetch_then_edit)
    code, _, err = _import(capsys)
    assert code == 0, err
    hdr, body = h.split_document(store.Paths.from_env().mirror.joinpath(ulid, "session.md").read_text(encoding="utf-8"))
    assert "beta" in (hdr.get("tags") or [])
    assert "新的一則" in body


def test_c946_10_reimport_does_not_overwrite_a_raw_another_write_changed(importer, capsys, monkeypatch):
    paths = store.Paths.from_env()
    _, first, _ = _import(capsys)
    ulid = first.strip().split(":")[1]
    importer.sessions["ses_a"].append("新的一則")
    real_fetch = store.fetch_raw
    done = {}

    def fetch_then_other_raw(*a, **k):
        out = real_fetch(*a, **k)
        if not done:
            done["x"] = True
            hdr = store.Index(paths).header(ulid)
            hdr = {**hdr, "title": "別的寫入"}
            folder = store.stage(paths, hdr, "## user\n別的寫入\n", b'{"other": 1}', update=True, kind="continue")
            store.remember(paths, folder)
        return out
    monkeypatch.setattr(store, "fetch_raw", fetch_then_other_raw)
    code, _, err = _import(capsys)
    assert code == EXIT_LOCKED, err
    assert "別的寫入" in _entry(paths, ulid).joinpath("session.md").read_text(encoding="utf-8")


# --- C-946-11 and C-946-12: `import --session` judges the same way the uploader does ----------

def _staged_over_unconfirmed(paths: store.Paths, ulid: str, title: str) -> Path:
    """A local version staged over the unconfirmed upload (nothing has uploaded it yet)."""
    return store.stage(paths, _header(ulid, title, tags=["alpha"]), f"## user\n{title}\n", b'{"v": 2}', update=True)


def test_c946_11_import_after_an_unconfirmed_upload_is_not_stale_base(world):
    paths = store.Paths.from_env()
    sid, ulid = _session(paths)
    _write_lease(world, ulid, ME)
    _crash_edit(sid, "alpha")
    sent = _md5(_cloud_bytes(world, ulid))
    folder = _staged_over_unconfirmed(paths, ulid, "B")
    assert _marker(folder)["sent_md5"] == sent
    got = session_writeback.check_target(paths, store.Index(paths), ulid, store.Drive(paths))
    assert isinstance(got, session_writeback.Target), got
    assert got.base == sent and got.remote_md5 == sent


def test_c946_12_import_after_an_unconfirmed_upload_another_machines_version_is_still_stale_base(world):
    paths = store.Paths.from_env()
    sid, ulid = _session(paths)
    _write_lease(world, ulid, ME)
    _crash_edit(sid, "alpha")
    other = _cloud_bytes(world, ulid) + "\n別台的補充\n".encode("utf-8")
    (world / "agora" / "sessions" / ulid / "session.md").write_bytes(other)
    _staged_over_unconfirmed(paths, ulid, "B")
    got = session_writeback.check_target(paths, store.Index(paths), ulid, store.Drive(paths))
    assert isinstance(got, session_writeback.Refusal), got
    assert got.code == "stale-base"
    assert _cloud_bytes(world, ulid) == other


# --- mark_sending: an entry whose base has changed is left alone; its kind is kept -------------

def test_c946_13_mark_sending_leaves_an_entry_whose_base_changed_alone(world):
    paths = store.Paths.from_env()
    _, ulid = _session(paths)
    v0 = _md5(_cloud_bytes(world, ulid))
    folder = _staged_over_unconfirmed(paths, ulid, "B")
    before = folder.joinpath(store.UPDATE_MARK).read_bytes()
    assert _marker(folder)["base_md5"] == v0
    got = publish.mark_sending(folder, _md5(b"not the base"), _md5(b"sent"), _md5(b"drive"))
    assert got == v0
    assert folder.joinpath(store.UPDATE_MARK).read_bytes() == before


def test_c946_14_mark_sending_keeps_the_kind_of_a_continue_entry(world):
    paths = store.Paths.from_env()
    _, ulid = _session(paths)
    v0 = _md5(_cloud_bytes(world, ulid))
    folder = store.stage(paths, _header(ulid, "C"), "## user\nC\n", b'{"v": 3}', update=True, kind="continue")
    assert _marker(folder)["kind"] == "continue"
    sent, drive = _md5(b"sent"), _md5(b"drive")
    got = publish.mark_sending(folder, v0, sent, drive)
    assert got == drive
    marker = _marker(folder)
    assert marker["kind"] == "continue" and marker["base_md5"] == drive and marker["sent_md5"] == sent
