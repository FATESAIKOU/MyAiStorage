"""#826 PR-1: `agora import session --session <S>` writes a conversation back into an existing session.

Contracts C-1..C-15 of `docs/design-notes/826-import-session-writeback.md` (§6); every test name
starts with the contract it holds. Fake Drive (`tests/fakes/fake_rclone.py`), codex's rollout as the
agent, a pinned clock, no settle wait. Nothing here reaches a real Drive or a real agent.
"""

import _guard  # noqa: F401

import copy
import dataclasses
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import types
from pathlib import Path

import pytest

from agora import background, cli, fingerprint, fork_ops, lease, publish, session_writeback, store
from agora import header as h
from agora.agents import codex
from _version_guard import pinned_in_tests, version_pins

FAKES = Path(__file__).resolve().parents[1] / "fakes"
FIX = Path(__file__).resolve().parents[1] / "fixtures" / "codex" / "rollout-sample.jsonl"
SAMPLE_SID = b"00000000-0000-0000-0000-000000000001"
NOW = 1_800_000_000
ME = "impl-owner-w1-1"
OTHER = "other-owner-w2-1"
HOST = socket.gethostname()
E0 = "00000000-0000-0000-0000-0000000000a0"      # what S was first imported from
E1 = "00000000-0000-0000-0000-0000000000a1"      # the conversation that is written back
E2 = "00000000-0000-0000-0000-0000000000a2"
SHORT, MEDIUM, LONG = 30, 40, 66                 # rollout rows: 6, 7 and 13 turns with content
WRITES = {"deletefile", "delete", "purge", "mkdir", "move", "copyto", "copy"}


def tree(root: Path) -> dict:
    return {} if not root.exists() else {
        str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


class World:
    """One machine, one fake Drive, and a session S (imported from E0, lease held by us)."""

    def __init__(self, tmp_path, monkeypatch, capsys):
        self.tmp, self.mp, self.capsys = tmp_path, monkeypatch, capsys
        self.remote = tmp_path / "remote"
        self.remote.mkdir()
        wrapper = tmp_path / "rclone"
        wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKES / "fake_rclone.py"}" "$@"\n')
        wrapper.chmod(0o755)
        for key, value in {"FAKE_REMOTE": self.remote, "AGORA_RCLONE": wrapper, "AGORA_NOW": NOW,
                           "AGORA_LEASE_SETTLE": 0, "AGORA_UPLOAD": "inline",
                           "ANGAREION_IDENTITY": ME}.items():
            monkeypatch.setenv(key, str(value))
        for key in ("FAKE_RCLONE_FAIL", "AGORA_LEASE_OWNER", "AGORA_REMOTE_DEADLINE_SECONDS",
                    "AGORA_TEST_HOOK_DIR", "AGORA_EDIT_LOCK_TIMEOUT", "FAKE_RCLONE_DELAY_MATCH"):
            monkeypatch.delenv(key, raising=False)
        publish.REFUSED.clear()
        publish.OWNER_MISMATCH.clear()
        self.paths = store.Paths.from_env()
        self.hooks: dict = {}
        self.held: list = []
        self.cleanups: list = []
        real = fork_ops.hit_test_hook

        def hook(name, attempt=None):
            if name in self.hooks:
                self.hooks[name]()
            return real(name, attempt)

        monkeypatch.setattr(fork_ops, "hit_test_hook", hook)
        self.rollout(E0, MEDIUM)
        code, out, err = self.run("import", "session", "--agent", "codex", "--external-session-id", E0)
        assert code == 0, err
        self.S = out.splitlines()[-1].split(":", 1)[1]
        self.lease()
        self.calls_mark = self.calls_len()

    # -- the agent and the commands
    def rollout(self, sid: str, rows: int) -> Path:
        path = Path(os.environ["AGORA_CODEX_HOME"]) / "sessions" / "2026/11/08" / f"rollout-{sid}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = FIX.read_bytes().replace(SAMPLE_SID, sid.encode()).splitlines(keepends=True)
        path.write_bytes(b"".join(lines[:rows]))
        return path

    def run(self, *args):
        code = cli.main(list(args))
        captured = self.capsys.readouterr()
        return code, captured.out.strip(), captured.err

    def writeback(self, ext=E1, session=None, *extra):
        return self.run("import", "session", "--agent", "codex", "--external-session-id", ext,
                        "--session", session or self.S, *extra)

    # -- Drive and local files
    @property
    def sdir(self) -> Path:
        return self.remote / "agora" / "sessions" / self.S

    def lease(self, owner=ME, host=HOST, expires=NOW + 600) -> None:
        data = {"version": 1, "session_id": f"agora:{self.S}", "owner_id": owner, "host": host, "agent": None,
                "started_at": lease.timestamp(expires - 600), "expires_at": lease.timestamp(expires),
                "ttl": 600, "lease_epoch": 1}
        (self.sdir / "lease.json").write_text(json.dumps(data), encoding="utf-8")

    def document(self, where: str = "mirror") -> tuple[dict, str]:
        root = self.paths.mirror if where == "mirror" else self.paths.outbox
        return h.split_document((root / self.S / "session.md").read_text(encoding="utf-8"))

    def r2(self, title="他機的新版") -> bytes:
        """A newer version of S as another machine would have published it."""
        hdr, body = self.document()
        hdr["title"] = title
        return h.dump_document(hdr, body).encode("utf-8")

    def set_mirror(self, data: bytes) -> None:
        (self.paths.mirror / self.S / "session.md").write_bytes(data)
        store.index_file(store.Index(self.paths), self.paths.mirror / self.S / "session.md")

    def restage(self, title="本機待送的版本") -> Path:
        """An unpublished update of S in the outbox (same raw), as a crashed round leaves it."""
        hdr, body = self.document()
        hdr["title"] = title
        raw = (self.paths.mirror / self.S / store.raw_name(hdr["agora"]["raw"])).read_bytes()
        folder = store.stage(self.paths, hdr, body, raw, update=True, kind="continue")
        store.remember(self.paths, folder)
        return folder

    def put_on_drive(self, folder: Path) -> None:
        shutil.copy(folder / "session.md", self.sdir / "session.md")

    def state(self) -> dict:
        return {"mirror": tree(self.paths.mirror), "outbox": tree(self.paths.outbox), "remote": tree(self.remote),
                "ulids": sorted(store.Index(self.paths).known())}

    # -- what was called
    def calls_len(self) -> int:
        log = self.tmp / "calls.log"
        return len(log.read_text().splitlines()) if log.exists() else 0

    def writes(self) -> list[list[str]]:
        lines = (self.tmp / "calls.log").read_text().splitlines()[self.calls_mark:]
        out = []
        for line in lines:
            args = json.loads(line)
            args = [a for i, a in enumerate(args) if not (a in ("--config", "--drive-root-folder-id") or
                                                          (i and args[i - 1] in ("--config", "--drive-root-folder-id")))]
            args = [a for a in args if a != "--ask-password=false"]
            if args[0] in ("copy", "copyto") and args[1].startswith("gdrive:"):
                continue                                        # a download
            if args[0] in WRITES:
                out.append(args)
        return out

    def hold_pending(self, locked: bool, ulid=None) -> None:
        import fcntl
        self.paths.pending.mkdir(parents=True, exist_ok=True)
        f = open(self.paths.pending / f"{ulid or self.S}.json", "w")
        f.write("{}")
        f.flush()
        if locked:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.held.append(f)

    def close(self) -> None:
        for f in self.held:
            f.close()
        for fn in self.cleanups:
            fn()


@pytest.fixture
def w(tmp_path, monkeypatch, capsys):
    world = World(tmp_path, monkeypatch, capsys)
    world.rollout(E1, LONG)
    yield world
    world.close()


def refused(w, before, code, exit_code, *, out_empty=True):
    """A refusal that wrote nothing (C-2)."""
    got, out, err = code
    assert got == exit_code, err
    if out_empty:
        assert out == "", out
    assert w.state() == before, "a refused write-back changed local or Drive state"
    assert w.writes() == [], f"a refused write-back wrote to Drive: {w.writes()}"
    return err


def lines_of(err: str) -> list[str]:
    return err.splitlines()


# ---------------------------------------------------------------------------------------------
# C-1: arguments
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("case", ["two-ids", "as-new", "not-a-ulid", "other-command", "bad-deadline"])
def test_c1_arguments_refuse_before_anything_is_written(w, monkeypatch, case):
    before = w.state()
    S = w.S
    if case == "two-ids":
        got = w.writeback(f"{E1},{E2}")
    elif case == "as-new":
        got = w.writeback(E1, S, "--as-new")
    elif case == "not-a-ulid":
        got = w.writeback(E1, "agora:not-a-ulid")
    elif case == "other-command":
        got = w.run("show", "session", S, "--session", S)
    else:
        monkeypatch.setenv("AGORA_REMOTE_DEADLINE_SECONDS", "abc")
        # C-2 of the deadline design: a bad value is refused before any IO, the recovery included
        monkeypatch.setattr(cli, "recover_pending", lambda *a, **kw: pytest.fail("IO before the setting was read"))
        got = w.writeback()
    refused(w, before, got, 1)


# ---------------------------------------------------------------------------------------------
# C-2 .. C-8: every refusal before the write creates nothing and writes nothing
# ---------------------------------------------------------------------------------------------

def sc_not_local(w, mp):
    return dict(session=h.new_ulid(), exit=1, code="not-local")


def sc_deleted(w, mp):
    w.paths.trash_queue.mkdir(parents=True, exist_ok=True)
    (w.paths.trash_queue / w.S).write_text("x")
    return dict(exit=1, code="deleted")


def sc_old_format(w, mp):
    hdr, body = w.document()
    hdr["agora"]["raw"]["layout"] = "legacy/0"
    w.set_mirror(h.dump_document(hdr, body).encode("utf-8"))
    return dict(exit=1, code="old-format")


def sc_pending(w, mp):
    w.hold_pending(False)
    return dict(exit=8, code="pending")


def sc_continuing(w, mp):
    w.hold_pending(True)
    return dict(exit=4, code=None)


def sc_source_elsewhere(w, mp):
    code, out, err = w.run("import", "session", "--agent", "codex", "--external-session-id", E1)
    assert code == 0, err
    w.mark = out
    return dict(exit=1, code="source-elsewhere", rebase=True)


def sc_previous_source(w, mp):
    code, out, err = w.writeback(E1)
    assert code == 0, err
    return dict(ext=E0, exit=7, code="stale-base", rebase=True)


def sc_less_content(w, mp):
    w.rollout(E2, SHORT)
    return dict(ext=E2, exit=1, code="less-content")


def sc_agent_error(w, mp):
    def boom(raw):
        raise codex.AgentError("unreadable old raw")
    mp.setattr(codex.ADAPTER, "turns", boom)
    return dict(exit=1, code="old-format")


def sc_old_raw_downloaded_then_less(w, mp):
    """The mirror has no raw, so the old one is downloaded to compare: nothing of it may stay (#826 L-1)."""
    hdr, _ = w.document()
    (w.paths.mirror / w.S / store.raw_name(hdr["agora"]["raw"])).unlink()
    w.rollout(E2, SHORT)
    return dict(ext=E2, exit=1, code="less-content")


def sc_gone(w, mp):
    shutil.rmtree(w.sdir)
    return dict(exit=14, code=None)


def sc_orphans(w, mp):
    (w.sdir / "session.md").unlink()
    (w.sdir / "lease.json").unlink()
    return dict(exit=14, code=None)


def sc_empty(w, mp):
    for p in w.sdir.iterdir():
        p.unlink()
    return dict(exit=8, code="unverified")


def sc_lease_only(w, mp):
    (w.sdir / "session.md").unlink()
    return dict(exit=8, code="unverified")


def sc_no_lease(w, mp):
    (w.sdir / "lease.json").unlink()
    return dict(exit=7, code="lost")


def sc_other_owner(w, mp):
    w.lease(owner=OTHER)
    return dict(exit=7, code="occupied")


def sc_other_host(w, mp):
    w.lease(host="another-host")
    return dict(exit=7, code="occupied")


def sc_other_expired(w, mp):
    w.lease(owner=OTHER, expires=NOW - 10_000)
    return dict(exit=7, code="occupied")


def sc_mine_expired(w, mp):
    w.lease(expires=NOW - 1)
    return dict(exit=7, code="lost")


def sc_broken_lease(w, mp):
    (w.sdir / "lease.json").write_text("{not json")
    return dict(exit=8, code="unverified")


def sc_no_identity(w, mp):
    mp.delenv("ANGAREION_IDENTITY")
    return dict(exit=8, code="unverified")


def sc_stale(w, mp):
    (w.sdir / "session.md").write_bytes(w.r2())
    return dict(exit=7, code="stale-base")


def sc_md5_unknown(w, mp):
    real = store.Drive.list_one

    def blank(self, ulid, *a, **kw):
        files = real(self, ulid, *a, **kw)
        if ulid == w.S and "session.md" in files:
            files["session.md"] = None
        return files

    mp.setattr(store.Drive, "list_one", blank)
    return dict(exit=8, code="unverified")


def sc_offline(w, mp):
    mp.setenv("FAKE_RCLONE_FAIL", w.S)
    return dict(exit=8, code="unverified")


def sc_deadline(w, mp):
    mp.setenv("AGORA_REMOTE_DEADLINE_SECONDS", "0.5")
    mp.setenv("FAKE_RCLONE_DELAY_MATCH", f"sessions/{w.S}")
    mp.setenv("FAKE_RCLONE_DELAY_SECONDS", "3")
    return dict(exit=8, code="unverified")


def sc_raw_download_fails(w, mp):
    hdr, _ = w.document()
    (w.paths.mirror / w.S / store.raw_name(hdr["agora"]["raw"])).unlink()
    mp.setenv("FAKE_RCLONE_FAIL", "seg-")
    return dict(exit=8, code="unverified")


SCENARIOS = {f[3:]: f for f in list(globals()) if f.startswith("sc_")}


def run_scenario(w, monkeypatch, name):
    spec = globals()["sc_" + name](w, monkeypatch)
    before = w.state()
    w.calls_mark = w.calls_len()
    got = w.writeback(spec.get("ext", E1), spec.get("session"))
    return spec, before, got


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_c2_a_refusal_before_the_write_creates_and_writes_nothing(w, monkeypatch, name):
    spec = globals()["sc_" + name](w, monkeypatch)
    if spec.get("rebase"):
        w.calls_mark = w.calls_len()
    before = w.state()
    w.calls_mark = w.calls_len()
    code, out, err = w.writeback(spec.get("ext", E1), spec.get("session"))
    assert code == spec["exit"], err
    assert out == "", f"a pre-write refusal must leave stdout empty: {out!r}"
    assert w.state() == before, f"{name}: local or Drive state changed"
    assert w.writes() == [], f"{name}: wrote to Drive: {w.writes()}"
    if spec["code"] in ("not-local", "deleted", "old-format", "source-elsewhere", "less-content", "pending"):
        assert f"agora-writeback-refused agora:{spec.get('session') or w.S}" in err
        assert json.loads(lines_of(err)[lines_of(err).index(
            f"agora-writeback-refused agora:{spec.get('session') or w.S}") + 1])["code"] == spec["code"]


def test_c3_pending_records_are_not_finished_and_a_stale_uploader_line_is_not_a_refusal(w):
    other = h.new_ulid()
    w.hold_pending(False, other)
    junk = (w.paths.pending / f"{other}.json").read_bytes()
    w.hold_pending(False)                                           # S's own unlocked record
    before = w.state()
    code, out, err = w.writeback()
    assert (code, out) == (8, "") and f"agora-writeback-refused agora:{w.S}" in err
    assert (w.paths.pending / f"{other}.json").read_bytes() == junk, "another session's record was finished"
    assert "有中斷的接續待補存" in err                               # said, not done
    assert w.state() == before
    # a stale owner line in `upload.lock`, nobody holding it, is not a reason to refuse
    (w.paths.pending / f"{w.S}.json").unlink()
    (w.paths.pending / f"{other}.json").unlink()
    lock = w.paths.state / "upload.lock"
    lock.write_text(f"{background.OWNER_PREFIX} {OTHER}\n")
    stale = lock.read_bytes()
    code, out, err = w.writeback()
    assert code == 0 and out == f"agora:{w.S}", err
    assert lock.read_bytes() == stale or lock.read_text() == "", "the foreground read or changed upload.lock"


def test_c3_a_queued_trash_entry_is_what_makes_it_deleted_not_a_missing_index(w):
    w.paths.trash_queue.mkdir(parents=True, exist_ok=True)
    (w.paths.trash_queue / w.S).write_text("x")
    code, out, err = w.writeback()
    assert code == 1 and f"agora-writeback-refused agora:{w.S}" in err and '"deleted"' in err


def test_c4_the_export_of_e_happens_once(w, monkeypatch):
    calls: list[str] = []
    real = codex.ADAPTER.export
    monkeypatch.setattr(codex.ADAPTER, "export", lambda sid: calls.append(sid) or real(sid))
    code, out, err = w.writeback(E1)
    assert code == 0, err
    assert calls == [E1]
    calls.clear()
    w.rollout(E2, SHORT)
    code, out, err = w.writeback(E2)                                # less content: still one export
    assert code == 1 and calls == [E2]


def test_c5_a_missing_folder_is_14_and_an_empty_one_is_8(w):
    shutil.rmtree(w.sdir)
    code, out, err = w.writeback()
    assert (code, out) == (14, "") and f"agora-remote-miss agora:{w.S}" in err


def test_c5_only_a_segment_left_is_14(w):
    (w.sdir / "session.md").unlink()
    (w.sdir / "lease.json").unlink()
    assert any(p.name.startswith("seg-") for p in w.sdir.iterdir())
    code, out, err = w.writeback()
    assert (code, out) == (14, "") and f"agora-remote-miss agora:{w.S}" in err


def test_c5_an_empty_folder_is_8_not_14(w):
    for p in w.sdir.iterdir():
        p.unlink()
    code, out, err = w.writeback()
    assert (code, out) == (8, "") and f"agora-lease-unverified agora:{w.S}" in err
    assert "agora-remote-miss" not in err


def test_c5_only_a_lease_left_is_8(w):
    (w.sdir / "session.md").unlink()
    code, out, err = w.writeback()
    assert (code, out) == (8, "") and "agora-remote-miss" not in err


def test_c6_a_valid_own_lease_passes_and_the_lease_is_neither_written_nor_deleted(w):
    state = (w.sdir / "lease.json").read_bytes()
    (w.paths.state / "lease-seen" / w.S).unlink(missing_ok=True)
    w.calls_mark = w.calls_len()
    code, out, err = w.writeback()
    assert code == 0 and out == f"agora:{w.S}", err
    assert (w.sdir / "lease.json").read_bytes() == state
    assert (w.paths.state / "lease-seen" / w.S).exists(), "a lease was seen: the mark is made"
    for args in w.writes():
        assert "lease.json" not in " ".join(args) or "--files-from" in args, args
    assert not [a for a in w.writes() if a[0] in ("deletefile", "delete", "purge")]


@pytest.mark.parametrize("name,code,marker", [
    ("no_lease", "lost", "agora-lease-conflict"), ("other_owner", "occupied", "agora-lease-conflict"),
    ("other_host", "occupied", "agora-lease-conflict"), ("other_expired", "occupied", "agora-lease-conflict"),
    ("mine_expired", "lost", "agora-lease-conflict"), ("broken_lease", "unverified", "agora-lease-unverified"),
    ("no_identity", "unverified", "agora-lease-unverified")])
def test_c6_the_lease_answers(w, monkeypatch, name, code, marker):
    spec, before, got = run_scenario(w, monkeypatch, name)
    exit_code, out, err = got
    assert exit_code == spec["exit"] and out == ""
    ls = lines_of(err)
    assert f"{marker} agora:{w.S}" in ls
    assert json.loads(ls[ls.index(f"{marker} agora:{w.S}") + 1]) == {"id": f"agora:{w.S}", "code": code}
    assert w.state() == before and w.writes() == []
    assert (w.sdir / "lease.json").exists() == (name != "no_lease")


# ---------------------------------------------------------------------------------------------
# C-7: another machine's newer version is never overwritten
# ---------------------------------------------------------------------------------------------

def test_c7a_a_newer_drive_version_is_stale_base_and_drive_is_unchanged(w):
    (w.sdir / "session.md").write_bytes(w.r2())
    drive = (w.sdir / "session.md").read_bytes()
    before = w.state()
    code, out, err = w.writeback()
    assert (code, out) == (7, "")
    assert f'"code": "stale-base"' in err
    assert w.state() == before and (w.sdir / "session.md").read_bytes() == drive


def test_c7b_the_command_does_not_sync(w, monkeypatch):
    def boom(*a, **kw):
        raise AssertionError("import --session must not sync")
    monkeypatch.setattr(store, "sync", boom)
    monkeypatch.setattr(cli, "_presync", boom)
    code, out, err = w.writeback()
    assert code == 0, err


def captured_base(monkeypatch, w):
    seen: list = []
    real = cli._uploaded

    def spy(paths, ulid, **kw):
        seen.append(store.update_base(paths.outbox / ulid))
        return real(paths, ulid, **kw)

    monkeypatch.setattr(cli, "_uploaded", spy)
    return seen


def test_c7c_an_entry_that_is_already_on_drive_passes_with_that_version_as_the_base(w, monkeypatch):
    folder = w.restage()
    w.put_on_drive(folder)
    remote_md5 = store.md5_file(w.sdir / "session.md")
    assert store.update_base(folder) != remote_md5
    seen = captured_base(monkeypatch, w)
    code, out, err = w.writeback()
    assert code == 0 and out == f"agora:{w.S}", err
    assert seen == [remote_md5]
    assert (w.sdir / "session.md").read_bytes() == (w.paths.mirror / w.S / "session.md").read_bytes()


def test_c7c2_an_entry_with_no_base_that_is_on_drive_also_passes_and_is_an_update(w, monkeypatch):
    hdr, body = w.document()
    hdr["title"] = "崩在確認之前"
    raw = (w.paths.mirror / w.S / store.raw_name(hdr["agora"]["raw"])).read_bytes()
    folder = store.stage(w.paths, hdr, body, raw)                    # a new-style entry: no `.update`
    store.remember(w.paths, folder)
    assert store.update_base(folder) is None
    w.put_on_drive(folder)
    remote_md5 = store.md5_file(w.sdir / "session.md")
    seen = captured_base(monkeypatch, w)
    code, out, err = w.writeback()
    assert code == 0, err
    assert seen == [remote_md5], "the entry must be an update over the version Drive has"


def test_c7c3_an_entry_set_aside_as_done_while_the_uploader_copies_still_counts(w, monkeypatch):
    folder = w.restage()
    w.put_on_drive(folder)
    folder.rename(w.paths.outbox / f".done-{w.S}")
    remote_md5 = store.md5_file(w.sdir / "session.md")
    assert publish.base_snapshot(w.paths, w.S)[1] == remote_md5
    code, out, err = w.writeback()
    assert code == 0, err


def test_c7d_a_listing_without_the_md5_is_8(w, monkeypatch):
    spec, before, got = run_scenario(w, monkeypatch, "md5_unknown")
    code, out, err = got
    assert (code, out) == (8, "") and w.state() == before


def test_c7e_the_mirror_changing_before_the_lock_is_8_and_writes_nothing(w):
    def swap():
        w.set_mirror(w.r2("同機同步進來的版本"))

    w.hooks["import_session_before_lock"] = swap
    code, out, err = w.writeback()
    assert (code, out) == (8, ""), err
    assert not (w.paths.outbox / w.S).exists()
    assert (w.sdir / "session.md").read_bytes() != (w.paths.mirror / w.S / "session.md").read_bytes()
    assert f"agora-lease-unverified agora:{w.S}" in err
    assert h.agora_of(w.document()[0])["source"]["session_id"] == E0


def test_c7f_even_without_the_recheck_the_entry_keeps_the_verified_base_and_drive_wins(w, monkeypatch):
    newer = w.r2("他機發佈、同機同步")

    def swap():
        (w.sdir / "session.md").write_bytes(newer)
        w.set_mirror(newer)

    w.hooks["import_session_before_lock"] = swap
    monkeypatch.setattr(session_writeback, "recheck", lambda paths, target: target)
    seen = captured_base(monkeypatch, w)
    base = store.md5_file(w.paths.mirror / w.S / "session.md")
    code, out, err = w.writeback()
    assert code == 7 and out == f"agora:{w.S}", err
    assert seen == [base], "the entry's base must stay the one verified, not the mirror at stage time"
    assert (w.sdir / "session.md").read_bytes() == newer, "Drive's newer version was overwritten"
    assert '"code": "stale-base"' in err and (w.paths.outbox / w.S).is_dir()


def test_c7g_an_entry_the_uploader_finishes_inside_the_gap_is_not_a_refusal(w, monkeypatch):
    folder = w.restage()
    state: dict = {}

    def upload():
        assert store.upload_batch(store.Drive(w.paths), w.paths) == []
        state["sent"] = store.md5_file(w.sdir / "session.md")

    w.hooks["import_session_before_lock"] = upload
    seen = captured_base(monkeypatch, w)
    code, out, err = w.writeback()
    assert code == 0 and out == f"agora:{w.S}", err
    assert seen == [state["sent"]]
    assert (w.sdir / "session.md").read_bytes() == (w.paths.mirror / w.S / "session.md").read_bytes()


def test_c7h_another_write_in_the_gap_is_8_and_e_is_not_written(w):
    def edit():
        code = cli.main(["edit", "session", w.S, "--add-tag", "別人加的"])
        assert code == 0
        w.capsys.readouterr()

    w.hooks["import_session_before_lock"] = edit
    code, out, err = w.writeback()
    assert (code, out) == (8, ""), err
    assert h.agora_of(w.document()[0])["source"]["session_id"] == E0
    assert "別人加的" in w.document()[0]["tags"]


# ---------------------------------------------------------------------------------------------
# C-8: offline and deadline
# ---------------------------------------------------------------------------------------------

def test_c8_offline_is_8_with_the_offline_line_before_the_lease_line(w, monkeypatch):
    spec, before, got = run_scenario(w, monkeypatch, "offline")
    code, out, err = got
    ls = lines_of(err)
    assert (code, out) == (8, "") and w.state() == before
    assert f"agora-remote-offline agora:{w.S} rc=1" in ls
    assert ls.index(f"agora-remote-offline agora:{w.S} rc=1") < ls.index(f"agora-lease-unverified agora:{w.S}")


def test_c8_a_deadline_is_8_with_the_deadline_line_and_nothing_written(w, monkeypatch):
    spec, before, got = run_scenario(w, monkeypatch, "deadline")
    code, out, err = got
    ls = lines_of(err)
    assert (code, out) == (8, "") and w.state() == before and w.writes() == []
    line = next(x for x in ls if x.startswith(f"agora-deadline import-session agora:{w.S} budget_seconds="))
    assert "elapsed_seconds=" in line
    assert ls.index(line) < ls.index(f"agora-lease-unverified agora:{w.S}")


def test_c8_a_raw_that_cannot_be_downloaded_is_8_not_2(w, monkeypatch):
    spec, before, got = run_scenario(w, monkeypatch, "raw_download_fails")
    code, out, err = got
    assert (code, out) == (8, ""), err
    assert f"agora-remote-offline agora:{w.S} rc=1" in lines_of(err)
    assert w.state() == before


def _segments_cleared(w) -> list:
    """Drop S's raw from the mirror and its segments from Drive (another machine cleaned up)."""
    hdr, _ = w.document()
    (w.paths.mirror / w.S / store.raw_name(hdr["agora"]["raw"])).unlink()
    moved = []
    keep = w.tmp / "segments-away"
    keep.mkdir()
    for p in sorted(w.sdir.glob("seg-*")):
        moved.append((p.name, keep / p.name))
        shutil.move(str(p), str(keep / p.name))
    assert moved
    return moved


def _race_r2_before_the_raw_read(w, monkeypatch):
    """Another machine publishes R2 between the Drive checks and the read of the old raw."""
    newer = w.r2("他機在檢查與讀 raw 之間發佈")
    real = session_writeback.check_lineage

    def raced(*a, **kw):
        (w.sdir / "session.md").write_bytes(newer)
        return real(*a, **kw)

    monkeypatch.setattr(session_writeback, "check_lineage", raced)
    return newer, real


def test_c8_h1_a_segment_gone_from_drive_refuses_and_leaves_the_mirror_session_md_alone(w, monkeypatch):
    _segments_cleared(w)
    newer, _ = _race_r2_before_the_raw_read(w, monkeypatch)
    mirror_md = (w.paths.mirror / w.S / "session.md").read_bytes()
    before = w.state()
    code, out, err = w.writeback()
    assert (code, out) == (8, ""), err
    assert (w.paths.mirror / w.S / "session.md").read_bytes() == mirror_md, "a refused write-back rewrote the mirror"
    assert (w.sdir / "session.md").read_bytes() == newer
    assert w.state()["mirror"] == before["mirror"] and w.state()["outbox"] == before["outbox"]
    assert not (w.paths.cache / "segments").exists() or not list((w.paths.cache / "segments").iterdir())


def test_c8_h1_the_retry_after_that_refusal_does_not_overwrite_the_newer_drive_version(w, monkeypatch):
    moved = _segments_cleared(w)
    newer, real = _race_r2_before_the_raw_read(w, monkeypatch)
    assert w.writeback()[0] == 8
    monkeypatch.setattr(session_writeback, "check_lineage", real)
    for name, away in moved:                       # the segments are back; the race is over
        shutil.move(str(away), str(w.sdir / name))
    code, out, err = w.writeback()
    assert (code, out) == (7, ""), err
    assert '"code": "stale-base"' in err
    assert (w.sdir / "session.md").read_bytes() == newer, "Drive's newer version was overwritten by the retry"


def test_c8_h1_the_read_only_reader_never_follows_a_newer_manifest_or_writes_the_mirror(w):
    _segments_cleared(w)
    hdr, _ = w.document()
    before = tree(w.paths.mirror)
    drive = store.Drive(w.paths)
    with pytest.raises(store.StoreError):
        store.read_raw_readonly(w.paths, drive, w.S, hdr)
    assert tree(w.paths.mirror) == before


def test_c8_l1_a_downloaded_old_raw_is_read_without_being_cached_in_the_mirror(w):
    hdr, _ = w.document()
    name = store.raw_name(hdr["agora"]["raw"])
    expected = (w.paths.mirror / w.S / name).read_bytes()
    (w.paths.mirror / w.S / name).unlink()
    before = tree(w.paths.mirror)
    assert store.read_raw_readonly(w.paths, store.Drive(w.paths), w.S, hdr) == expected
    assert tree(w.paths.mirror) == before


# -- review 2 (T-1..T-3, L-1, L-3): what `read_raw_readonly` checks, and what it leaves behind

def _no_mirror_raw(w) -> dict:
    """S's header, with its raw gone from the mirror: the next read has to download the segments."""
    hdr, _ = w.document()
    (w.paths.mirror / w.S / store.raw_name(hdr["agora"]["raw"])).unlink()
    return hdr


def _scratch_is_empty(w) -> None:
    scratch = w.paths.state / store.READ_SEGMENTS_DIR
    assert not scratch.exists() or list(scratch.iterdir()) == [], list(scratch.iterdir())


def _tampered(hdr: dict, edit) -> dict:
    out = copy.deepcopy(hdr)
    edit(h.agora_of(out)["raw"])
    return out


def _index_says(w, monkeypatch, edit) -> None:
    """The header the checks hand on (`Target.header`) names a raw that is not what Drive has."""
    real = session_writeback.check_target

    def check_target(*args, **kw):
        got = real(*args, **kw)
        if isinstance(got, session_writeback.Target):
            got = dataclasses.replace(got, header=_tampered(got.header, edit))
        return got

    monkeypatch.setattr(session_writeback, "check_target", check_target)


def _flip_a_byte(path: Path) -> None:
    data = path.read_bytes()
    path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))      # the same size, other bytes


def _first_segment(raw: dict, name: str) -> None:
    raw["segments"][0]["file"] = name


def test_t1_a_segment_whose_content_changed_on_drive_is_8_and_the_mirror_does_not_move(w):
    _no_mirror_raw(w)
    _flip_a_byte(sorted(w.sdir.glob("seg-*"))[0])
    before = w.state()
    code, out, err = w.writeback()
    assert (code, out) == (8, ""), err
    assert "agora-lease-unverified" in err
    assert w.state() == before and w.writes() == []
    _scratch_is_empty(w)


def test_t1_the_reader_names_a_segment_whose_md5_is_off_and_joins_nothing(w):
    hdr = _no_mirror_raw(w)
    _flip_a_byte(sorted(w.sdir.glob("seg-*"))[0])
    before = tree(w.paths.mirror)
    with pytest.raises(store.StoreError, match="下載後 md5 不符"):
        store.read_raw_readonly(w.paths, store.Drive(w.paths), w.S, hdr)
    assert tree(w.paths.mirror) == before
    _scratch_is_empty(w)


def test_t1_a_whole_raw_md5_that_does_not_match_the_header_is_8(w, monkeypatch):
    hdr = _no_mirror_raw(w)
    wrong = lambda raw: raw.update(md5="0" * 32)                       # noqa: E731 - the segments are all fine
    with pytest.raises(store.StoreError, match="接起來 md5"):
        store.read_raw_readonly(w.paths, store.Drive(w.paths), w.S, _tampered(hdr, wrong))
    _index_says(w, monkeypatch, wrong)
    before = w.state()
    code, out, err = w.writeback()
    assert (code, out) == (8, ""), err
    assert w.state() == before and w.writes() == []
    _scratch_is_empty(w)


def test_t1_a_whole_raw_whose_joined_size_does_not_match_the_header_is_refused(w):
    hdr = _no_mirror_raw(w)                 # the header's md5 is the joined content's md5: only the size is off

    def sizes_off(raw):                     # the manifest sums to `raw["size"]`, so `_manifest_ok` still holds
        raw["segments"][0]["size"] += 1
        raw["size"] += 1

    before = tree(w.paths.mirror)
    with pytest.raises(store.StoreError, match="接起來 md5／大小"):
        store.read_raw_readonly(w.paths, store.Drive(w.paths), w.S, _tampered(hdr, sizes_off))
    assert tree(w.paths.mirror) == before
    _scratch_is_empty(w)


@pytest.mark.parametrize("bad", ["../x", "ABS", "sub/seg-0001-0001-aaaaaaaaaaaa.part", "session.md", ".hidden"])
@pytest.mark.parametrize("layer", ["raw-kind-gate", "name-check-at-the-read"])
def test_t2_an_illegal_segment_name_is_refused_before_any_file_is_read(w, monkeypatch, bad, layer):
    canary = w.tmp / "canary.txt"
    canary.write_bytes(b"not a segment")
    bad = str(canary) if bad == "ABS" else bad
    hdr = _tampered(_no_mirror_raw(w), lambda raw: _first_segment(raw, bad))
    if layer == "name-check-at-the-read":
        monkeypatch.setattr(store, "_manifest_ok", lambda raw: True)    # the read-site check has to hold alone
    # whatever the download did, nothing may be opened from the name - and no illegal name goes to the download
    downloads = []

    def fake_download(self, ulid, names, dest):
        downloads.append(list(names))
        dest.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(store.Drive, "download_segments", fake_download)
    reads = []
    real_read = Path.read_bytes

    def spy(self):
        reads.append(str(self))
        return real_read(self)

    before = tree(w.paths.mirror)
    monkeypatch.setattr(Path, "read_bytes", spy)
    with pytest.raises(store.StoreError):
        store.read_raw_readonly(w.paths, store.Drive(w.paths), w.S, hdr)
    assert reads == [], f"a file was read for an illegal segment name: {reads}"
    assert downloads == [], f"an illegal segment name was sent to the download: {downloads}"
    monkeypatch.setattr(Path, "read_bytes", real_read)
    assert tree(w.paths.mirror) == before
    _scratch_is_empty(w)


def test_t2_a_manifest_whose_sizes_do_not_add_up_is_refused_by_the_raw_kind_gate_before_any_download(w, monkeypatch):
    hdr = _tampered(_no_mirror_raw(w), lambda raw: raw.update(size=raw["size"] + 1))
    monkeypatch.setattr(store.Drive, "download_segments",
                        lambda *a, **kw: pytest.fail("a segment was downloaded for a manifest that is not whole"))
    with pytest.raises(store.StoreError, match="舊格式或未知格式"):
        store.read_raw_readonly(w.paths, store.Drive(w.paths), w.S, hdr)
    _scratch_is_empty(w)


@pytest.mark.parametrize("bad", ["../x", "ABS"])
def test_t2_a_header_with_an_illegal_segment_name_is_8_and_nothing_moves(w, monkeypatch, bad):
    canary = w.tmp / "canary.txt"
    canary.write_bytes(b"not a segment")
    bad = str(canary) if bad == "ABS" else bad
    _no_mirror_raw(w)
    _index_says(w, monkeypatch, lambda raw: _first_segment(raw, bad))
    before = w.state()
    code, out, err = w.writeback()
    assert (code, out) == (8, ""), err
    assert w.state() == before and w.writes() == []
    assert canary.read_bytes() == b"not a segment"
    _scratch_is_empty(w)


def test_t3_a_deadline_that_runs_out_during_the_old_raw_download_is_8_with_the_deadline_line(w, monkeypatch):
    _no_mirror_raw(w)
    monkeypatch.setenv("AGORA_REMOTE_DEADLINE_SECONDS", "0.5")
    monkeypatch.setenv("FAKE_RCLONE_DELAY_MATCH", store.READ_SEGMENTS_DIR)     # only the download: its target dir
    monkeypatch.setenv("FAKE_RCLONE_DELAY_SECONDS", "3")
    monkeypatch.setattr(store, "_segments_gone",         # a spent deadline is the answer; Drive is not asked again
                        lambda *a, **kw: pytest.fail("Drive was asked again after the deadline ran out"))
    before = w.state()
    code, out, err = w.writeback()
    ls = lines_of(err)
    assert (code, out) == (8, ""), err
    line = next((x for x in ls if x.startswith(f"agora-deadline import-session agora:{w.S} budget_seconds=")), None)
    assert line is not None and "elapsed_seconds=" in line, err
    assert ls.index(line) < ls.index(f"agora-lease-unverified agora:{w.S}")
    assert w.state() == before and w.writes() == []
    _scratch_is_empty(w)


@pytest.mark.parametrize("silent", [False, True])
def test_l1_segments_that_drive_no_longer_has_are_not_reported_as_an_offline_remote(w, monkeypatch, silent):
    _segments_cleared(w)
    if silent:                           # rclone 1.69: exits 0 and leaves the missing name out (#256)
        monkeypatch.setenv("FAKE_RCLONE_FILES_FROM_SILENT", "1")
    before = w.state()
    code, out, err = w.writeback()
    ls = lines_of(err)
    assert (code, out) == (8, ""), err
    assert not any(x.startswith("agora-remote-offline") for x in ls), err
    assert f"agora-lease-unverified agora:{w.S}" in ls
    assert any("段已不在 Drive 上" in x for x in ls), err
    assert w.state() == before and w.writes() == []


def test_l1_a_download_that_fails_while_the_segments_are_there_is_still_offline(w, monkeypatch):
    _no_mirror_raw(w)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "seg-")
    code, out, err = w.writeback()
    assert (code, out) == (8, ""), err
    assert f"agora-remote-offline agora:{w.S} rc=1" in lines_of(err)
    assert "段已不在 Drive 上" not in err


def test_l3_the_segments_are_checked_under_the_state_directory_not_the_system_tmpdir(w, monkeypatch):
    hdr = _no_mirror_raw(w)
    seen = []
    real = store.Drive.download_segments

    def spy(self, ulid, names, dest):
        seen.append(dest)
        return real(self, ulid, names, dest)

    monkeypatch.setattr(store.Drive, "download_segments", spy)
    store.read_raw_readonly(w.paths, store.Drive(w.paths), w.S, hdr)
    assert [d.parent for d in seen] == [w.paths.state / store.READ_SEGMENTS_DIR]
    _scratch_is_empty(w)


def test_l3_a_directory_a_killed_read_left_behind_is_swept_later_and_only_when_old(w):
    hdr = _no_mirror_raw(w)
    scratch = w.paths.state / store.READ_SEGMENTS_DIR
    old, fresh, other = scratch / "tmpold", scratch / "tmpfresh", scratch / "keep-me"
    for d in (old, fresh, other):
        d.mkdir(parents=True)
        (d / "seg-x.part").write_bytes(b"x")
    two_days = 2 * 24 * 3600
    os.utime(old, (store.time.time() - two_days,) * 2)
    os.utime(other, (store.time.time() - two_days,) * 2)
    store.read_raw_readonly(w.paths, store.Drive(w.paths), w.S, hdr)
    assert not old.exists() and fresh.exists() and other.exists()


def test_c2_l2_an_old_pending_tmp_is_not_deleted_by_a_refused_session_write_back(w):
    w.paths.pending.mkdir(parents=True, exist_ok=True)
    tmp = w.paths.pending / f"{h.new_ulid()}.json.tmp"
    tmp.write_text("{}")
    os.utime(tmp, (NOW - 200_000, NOW - 200_000))
    w.lease(owner=OTHER)
    assert w.writeback()[0] == 7
    assert tmp.exists(), "--session wrote (deleted) something before its write"
    w.lease()
    w.rollout(E0, LONG)
    assert w.run("import", "session", "--agent", "codex", "--external-session-id", E0)[0] == 0
    assert not tmp.exists(), "a plain import keeps cleaning old tmp files as before"


# ---------------------------------------------------------------------------------------------
# C-9: what is written
# ---------------------------------------------------------------------------------------------

def test_c9_the_session_is_replaced_in_place_with_continue_writebacks_header(w):
    ulid_before = sorted(store.Index(w.paths).known())
    code, out, err = w.writeback(E1, None, "--add-tag", "加的")
    assert code == 0 and out == f"agora:{w.S}", err
    assert sorted(store.Index(w.paths).known()) == ulid_before
    hdr, body = w.document()
    agora = h.agora_of(hdr)
    assert agora["source"]["agent"] == "codex" and agora["source"]["session_id"] == E1
    assert agora["previous_sources"] == [f"codex:{E0}"]
    assert hdr["generated"]["by"].startswith("codex")
    assert hdr["sources"][0]["id"] == f"codex:{E1}"
    assert "加的" in hdr["tags"]
    assert agora["raw"]["md5"] == codex.ADAPTER.export(E1).raw_digest()
    assert (w.sdir / "session.md").read_bytes() == (w.paths.mirror / w.S / "session.md").read_bytes()
    assert (w.sdir / "lease.json").exists() and not (w.paths.outbox / w.S).exists()


def test_c9_a_merge_becomes_a_continue_and_a_child_does_not_branch_it(w):
    hdr, body = w.document()
    hdr["agora"]["relation"] = "merge"
    hdr["agora"]["merge"] = {"x": 1}
    hdr["status"] = "draft"
    data = h.dump_document(hdr, body).encode("utf-8")
    (w.sdir / "session.md").write_bytes(data)
    w.set_mirror(data)
    child_id = h.new_ulid()
    child = dict(hdr)
    child["id"] = f"agora:{child_id}"
    child["agora"] = {**hdr["agora"], "relation": "continue", "parents": [{"id": f"agora:{w.S}", "raw_md5": None}]}
    (w.paths.mirror / child_id).mkdir()
    (w.paths.mirror / child_id / "session.md").write_text(h.dump_document(child, body), encoding="utf-8")
    store.index_file(store.Index(w.paths), w.paths.mirror / child_id / "session.md")
    known = sorted(store.Index(w.paths).known())
    code, out, err = w.writeback()
    assert code == 0 and out == f"agora:{w.S}", err
    hdr2, _ = w.document()
    assert h.agora_of(hdr2)["relation"] == "continue" and "merge" not in h.agora_of(hdr2) and "status" not in hdr2
    assert sorted(store.Index(w.paths).known()) == known, "an in-place write-back must not branch"


def test_c9_the_continue_write_back_still_builds_its_header_the_same_way(w):
    hdr = {"agora": {"source": {"agent": "codex", "session_id": E0}, "relation": "merge", "merge": {}},
           "sources": [{"id": "codex:old"}, {"id": "other:x"}], "status": "draft"}
    exported = codex.ADAPTER.export(E1)
    cli._apply_writeback_fields(hdr, codex.ADAPTER, exported, "## user\n第一句\n")
    assert hdr["agora"]["previous_sources"] == [f"codex:{E0}"]
    assert hdr["agora"]["relation"] == "continue" and "status" not in hdr
    assert [s["id"] for s in hdr["sources"]] == [f"codex:{E1}", "other:x"]
    assert hdr["description"] == "第一句"


# ---------------------------------------------------------------------------------------------
# C-10: no-op
# ---------------------------------------------------------------------------------------------

def test_c10_the_same_conversation_again_writes_nothing_and_answers_0(w):
    code, out, err = w.writeback(E0)
    assert (code, out) == (0, f"agora:{w.S}"), err
    before = w.state()
    w.calls_mark = w.calls_len()
    code, out, err = w.writeback(E0)
    assert (code, out) == (0, f"agora:{w.S}"), err
    assert w.state() == before and w.writes() == []


def test_c10_a_noop_without_an_entry_starts_no_uploader(w, monkeypatch):
    monkeypatch.delenv("AGORA_UPLOAD")
    spawned: list = []
    monkeypatch.setattr(background, "subprocess",
                        types.SimpleNamespace(Popen=lambda *a, **kw: spawned.append(a), DEVNULL=subprocess.DEVNULL))
    code, out, err = w.writeback(E0)
    assert (code, out) == (0, f"agora:{w.S}"), err
    assert spawned == []


def test_c10_the_same_raw_with_another_source_is_still_written(w):
    hdr, body = w.document()
    hdr["agora"]["source"]["session_id"] = "someone-else"
    data = h.dump_document(hdr, body).encode("utf-8")
    (w.sdir / "session.md").write_bytes(data)
    w.set_mirror(data)
    code, out, err = w.writeback(E0)
    assert code == 0, err
    assert h.agora_of(w.document()[0])["source"]["session_id"] == E0
    assert (w.sdir / "session.md").read_bytes() == (w.paths.mirror / w.S / "session.md").read_bytes()


def test_c10_l3_the_same_raw_does_not_read_the_old_raw_at_all(w, monkeypatch):
    hdr, body = w.document()
    hdr["agora"]["source"]["session_id"] = "someone-else"
    data = h.dump_document(hdr, body).encode("utf-8")
    (w.sdir / "session.md").write_bytes(data)
    w.set_mirror(data)
    (w.paths.mirror / w.S / store.raw_name(hdr["agora"]["raw"])).unlink()
    seen: list = []
    monkeypatch.setattr(store, "fetch_raw", lambda *a, **kw: seen.append(a) or pytest.fail("old raw was read"))
    code, out, err = w.writeback(E0)
    assert code == 0 and seen == [], err


def test_c10_a_noop_with_an_entry_waiting_hands_it_to_the_uploader(w):
    w.restage()
    assert (w.paths.outbox / w.S).is_dir()
    code, out, err = w.writeback(E0)
    assert (code, out) == (0, f"agora:{w.S}"), err
    assert not (w.paths.outbox / w.S).exists()
    assert (w.sdir / "session.md").read_bytes() == (w.paths.mirror / w.S / "session.md").read_bytes()


# ---------------------------------------------------------------------------------------------
# C-11: after the write
# ---------------------------------------------------------------------------------------------

def test_c11_inline_a_lease_taken_after_the_checks_is_7_with_the_entry_kept(w):
    w.hooks["save_continue_after_stage"] = lambda: w.lease(owner=OTHER)
    drive = (w.sdir / "session.md").read_bytes()
    code, out, err = w.writeback()
    assert code == 7 and out == f"agora:{w.S}", err
    assert f"agora-lease-conflict agora:{w.S}" in lines_of(err) and (w.paths.outbox / w.S).is_dir()
    assert (w.sdir / "session.md").read_bytes() == drive


def test_c11_an_uploader_of_another_owner_is_7_with_one_marker_and_the_entry_waiting(w, monkeypatch):
    monkeypatch.delenv("AGORA_UPLOAD")
    monkeypatch.setattr(background, "subprocess",
                        types.SimpleNamespace(Popen=lambda *a, **kw: None, DEVNULL=subprocess.DEVNULL))
    lock = store.hold_upload_lock(w.paths)
    assert lock is not None
    w.cleanups.append(lock.close)
    os.write(lock.fileno(), f"{background.OWNER_PREFIX} {OTHER} other-host\n".encode())
    code, out, err = w.writeback()
    assert code == 7 and out == f"agora:{w.S}", err
    assert lines_of(err).count(f"agora-uploader-owner agora:{w.S}") == 1
    assert '"code": "owner-mismatch"' in err and (w.paths.outbox / w.S).is_dir()


def test_c11_detached_is_0_and_the_refusal_comes_later_in_publish_results(w, monkeypatch):
    monkeypatch.delenv("AGORA_UPLOAD")
    monkeypatch.setattr(background, "subprocess",
                        types.SimpleNamespace(Popen=lambda *a, **kw: None, DEVNULL=subprocess.DEVNULL))
    code, out, err = w.writeback()
    assert code == 0 and out == f"agora:{w.S}", err
    w.lease(owner=OTHER)
    src = Path(__file__).resolve().parent.parent.parent / "src"
    proc = subprocess.run([sys.executable, "-m", "agora.background"], stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120,
                          env={**os.environ, "PYTHONPATH": str(src)})
    assert proc.returncode == 0
    rows = [json.loads(x) for x in (w.paths.state / publish_results_file()).read_text().splitlines()]
    mine = [r for r in rows if r.get("id") == f"agora:{w.S}" and r.get("result") == "refused"]
    assert mine and mine[-1]["code"] == "occupied"
    assert (w.paths.outbox / w.S).is_dir()


def publish_results_file() -> str:
    from agora import publish_results
    return publish_results.RESULTS_FILE


# ---------------------------------------------------------------------------------------------
# C-12: without --session nothing changes
# ---------------------------------------------------------------------------------------------

def test_c12_reimport_of_the_same_external_id_updates_in_place_and_a_new_one_is_a_new_ulid(w):
    w.rollout(E0, LONG)
    code, out, err = w.run("import", "session", "--agent", "codex", "--external-session-id", E0)
    assert code == 0 and out == f"agora:{w.S}", err                    # P2
    code, out, err = w.run("import", "session", "--agent", "codex", "--external-session-id", E1)
    assert code == 0 and out != f"agora:{w.S}" and out.startswith("agora:"), err   # P4


def test_c12_another_owners_lease_still_makes_a_plain_import_7_inline(w):
    w.rollout(E0, LONG)
    w.lease(owner=OTHER)
    code, out, err = w.run("import", "session", "--agent", "codex", "--external-session-id", E0)
    assert code == 7 and out == f"agora:{w.S}", err                    # P5


def test_c12_a_plain_import_still_finishes_every_unlocked_pending_record(w, monkeypatch):
    seen: list = []
    real = cli.recover_pending
    monkeypatch.setattr(cli, "recover_pending", lambda paths, **kw: seen.append(kw) or real(paths, **kw))
    w.run("import", "session", "--agent", "codex", "--external-session-id", E0)
    w.writeback(E0)
    assert seen[0]["notice_only"] is False and seen[0]["only"] is None
    assert seen[1]["notice_only"] is True


# ---------------------------------------------------------------------------------------------
# C-13: capabilities
# ---------------------------------------------------------------------------------------------

CAPS = {"lease_v1": "best_effort", "pre_write_check": True, "min_ttl": 600, "max_ttl": 3600,
        "fingerprint_stable": True, "live_fork_no_spawn": True, "set_tags_atomic_cas": True,
        "lease_owner_env": True, "lease_owner_env_name": "AGORA_LEASE_OWNER",
        "lease_host_env": True, "lease_host_env_name": "AGORA_LEASE_HOST", "publish_results_jsonl": True,
        "publish_results_file": "publish-results.jsonl", "push_deadline_env": "AGORA_PUSH_DEADLINE_SECONDS",
        "rclone_call_timeout_env": "AGORA_RCLONE_CALL_TIMEOUT_SECONDS",
        "remote_deadline_env": "AGORA_REMOTE_DEADLINE_SECONDS",
        "writeback_sync_deadline_env": "AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS",
        "push_machine_readable_failures": True,
        "backoff_state_file": "rate-state.json", "backoff_scope": "per-state-dir",    # #744 PR-C0 C-39
        "backoff_env": ["AGORA_BACKOFF_BASE_SECONDS", "AGORA_BACKOFF_MAX_SECONDS", "AGORA_UPLOAD_YIELD_SECONDS",
                        "AGORA_RCLONE_RETRIES", "AGORA_RCLONE_LOW_LEVEL_RETRIES"],
        "outbox_status_json_version": 1, "outbox_errors_file": "outbox-errors.json",  # #744 PR-D C-51
        "fingerprint_reading_rev": 3}       # #948 silent-type set reader revision (#918: 2)
CLI_CAPS = {"import_require_own_publish_flag": True, "import_exclude_session_flag": True,
            "fork_command": True, "show_fingerprint_flag": True, "search_fingerprint_flag": True,
            "edit_expect_flags": True, "cas_conflict_exit_code": 6, "show_local_only_flag": True,
            "show_fingerprint_local_only_flag": True, "show_remote_flag": True, "deadline_exit_code": 11,
            "rate_limited_exit_code": 12,       # #744 C1c, C-39
            "remote_offline_exit_code": 13, "remote_miss_exit_code": 14,
            "outbox_status_pending": True,      # #1053
            "outbox_status_command": True,      # #744 PR-D C-51
            "push_all_flag": True,              # #874: `push session --all`
            "show_read_source_line": True}      # #1050: `agora show session` prints `agora-read-source`


def test_c13_capabilities_say_import_session_and_nothing_else_changed(capsys):
    assert cli.main(["capabilities", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["cli"]["import_session_flag"] is True
    assert data["capabilities"]["version"] >= 13
    assert {k: v for k, v in data["capabilities"].items() if k != "version"} == CAPS
    assert {k: v for k, v in data["cli"].items() if k != "import_session_flag"} == CLI_CAPS


@pytest.mark.parametrize("line", [
    'assert caps["version"] == 12',  # guard-sample
    "assert caps['version']==12",  # guard-sample
    'assert payload["capabilities"]["version"] == 13',  # guard-sample
    'assert caps.get("version") == 12',  # guard-sample
    'assert caps.get("version", 0) == 12',  # guard-sample
    'v = caps.get("version")\n    assert v == 12',  # guard-sample
    'version = data["capabilities"]["version"]\nassert version == 13',  # guard-sample
    # L-4 (review 2): the four shapes the guard used to miss
    'assert 12 == caps["version"]',  # guard-sample
    'assert caps["version"] in (12,)',  # guard-sample
    'assert caps == {"version": 12, "lease_v1": "best_effort"}',  # guard-sample
    'assert {"lease_v1": "best_effort", "version": 12} == caps',  # guard-sample
    'assert caps["version"] is 12',  # guard-sample
    'assert caps.get("version") is 12',  # guard-sample
    'v = caps.get("version")\nassert v in (12, 13)',  # guard-sample
    'v = caps.get("version")\nassert 12 == v',  # guard-sample
])
def test_c13_the_guard_catches_every_way_to_pin_the_version(line):
    assert version_pins(line) != []


@pytest.mark.parametrize("line", [
    'assert caps["version"] >= 12',
    'assert caps.get("version") >= 12',
    'v = caps.get("version")\nassert v >= 12',
    'assert data["schema_version"] == 1',
    'assert json.loads(x)["version"] != 3 or True',
    'assert payload["lease_v1"] == "best_effort"',
    'assert caps["version"] is not None',
    'assert caps["version"] in range(12, 20)',
    'assert caps == {"lease_v1": "best_effort"}',
    'assert {"version": 12}["lease_v1"] == caps',
    'assert 12 <= caps["version"]'])
def test_c13_the_guard_leaves_the_other_comparisons_alone(line):
    assert version_pins(line) == []


def test_c13_no_test_pins_the_capabilities_version_to_an_exact_number():
    offenders = pinned_in_tests(Path(__file__).resolve().parent.parent)
    assert offenders == [], f"pin the version with >=, not ==: {offenders}"


def _tree_with_826_file(tmp_path, *extra_lines):
    """A tests dir whose `test_import_session_826.py` is the real marked samples plus `extra_lines`."""
    src = Path(__file__).read_text(encoding="utf-8").splitlines()
    samples = [line for line in src if line.rstrip().endswith("# guard-sample")]
    (tmp_path / "test_import_session_826.py").write_text(
        "\n".join(["# capabilities", *samples, *extra_lines]) + "\n", encoding="utf-8")
    return tmp_path


def test_c13_826_s_own_sample_lines_alone_are_not_offenders(tmp_path):
    root = _tree_with_826_file(tmp_path)
    assert (root / "test_import_session_826.py").read_text().count("# guard-sample") >= 15
    assert pinned_in_tests(root) == []


@pytest.mark.parametrize("extra", [
    (
        '    assert caps["version"] == 12',  # guard-sample
    ),
    (
        '    v = caps.get("version")',  # guard-sample
        "    assert v == 12",  # guard-sample
    ),
    (
        '    assert caps == {"version": 12, "lease_v1": "best_effort"}',  # guard-sample
    ),
])
def test_c13_a_real_pin_in_this_file_is_caught_next_to_the_samples(tmp_path, extra):
    root = _tree_with_826_file(tmp_path, *extra)
    found = pinned_in_tests(root)
    assert found and all(f.startswith("test_import_session_826.py:") for f in found)
    first = int(found[0].rsplit(":", 1)[1])
    assert first > len([ln for ln in (root / "test_import_session_826.py").read_text().splitlines()
                        if ln.endswith("# guard-sample")]), "a sample line was reported, not the real pin"


@pytest.mark.parametrize("line", [
    'assert caps["version"] == 12  # guard-sample',  # guard-sample
    'assert caps.get("version") == 12  # guard-sample',  # guard-sample
    'assert caps["version"] is 12  # guard-sample',  # guard-sample
    'assert 12 == caps["version"]  # guard-sample',  # guard-sample
    'assert caps == {"version": 12, "lease_v1": "best_effort"}  # guard-sample',  # guard-sample
    'assert {"lease_v1": "best_effort", "version": 12} == caps  # guard-sample',  # guard-sample
    'assert "x" and caps["version"] == 12, "y"  # guard-sample',  # guard-sample
    '"a" if caps["version"] == 12 else "b",  # guard-sample',  # guard-sample
    'x = ("pin", caps["version"] == 12)  # guard-sample',  # guard-sample
    'v = caps.get("version")  # guard-sample\nassert v == 12',  # guard-sample
    'v = caps.get("version")\nassert v == 12  # guard-sample',  # guard-sample
    'v = caps.get("version")  # guard-sample\nassert v == 12  # guard-sample',  # guard-sample
])
def test_c13_the_mark_after_real_code_exempts_nothing(line):
    assert version_pins(line) != []


def test_c13_a_string_literal_sample_line_is_exempt():
    pin = (
        'assert caps["version"] == 12'  # guard-sample
    )
    for literal in (repr(pin), '"' + pin.replace('"', "'") + '"', repr(pin) + ","):
        assert version_pins(f"    {literal}  # guard-sample\n") == []
        assert version_pins(f"    {literal}\n") == [1]  # no mark: scanned like any line
    assert version_pins(f"{pin}\n") == [1]
    assert version_pins(f"{pin}  # guard-sample\n") == [1]


def test_c13_the_real_826_file_has_no_unmarked_pin_line():
    text = Path(__file__).read_text(encoding="utf-8")
    assert version_pins(text) == []


def test_c13_the_exit_codes_session_writeback_names_are_the_cli_ones():
    assert (session_writeback.EXIT_INPUT, session_writeback.EXIT_LOCKED, session_writeback.EXIT_LEASE_CONFLICT,
            session_writeback.EXIT_LEASE_UNVERIFIED, session_writeback.EXIT_REMOTE_MISS) == (
        cli.EXIT_INPUT, cli.EXIT_LOCKED, cli.EXIT_LEASE_CONFLICT, cli.EXIT_LEASE_UNVERIFIED, cli.EXIT_REMOTE_MISS)


# ---------------------------------------------------------------------------------------------
# C-14: the machine lines
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name,code", [("not_local", "not-local"), ("deleted", "deleted"),
                                       ("old_format", "old-format"), ("source_elsewhere", "source-elsewhere"),
                                       ("less_content", "less-content"), ("pending", "pending")])
def test_c14_writeback_refused_is_its_own_line_followed_by_the_json_line(w, monkeypatch, name, code):
    spec, before, got = run_scenario(w, monkeypatch, name)
    _, out, err = got
    ls = lines_of(err)
    ulid = spec.get("session") or w.S
    i = ls.index(f"agora-writeback-refused agora:{ulid}")
    assert json.loads(ls[i + 1]) == {"id": f"agora:{ulid}", "code": code}


def test_c14_a_remote_miss_and_a_lock_use_the_existing_markers(w, monkeypatch):
    spec, before, got = run_scenario(w, monkeypatch, "gone")
    assert lines_of(got[2])[lines_of(got[2]).index(f"agora-remote-miss agora:{w.S}")] == f"agora-remote-miss agora:{w.S}"


# ---------------------------------------------------------------------------------------------
# C-15: the write lock
# ---------------------------------------------------------------------------------------------

def test_c15_a_write_lock_held_too_long_is_4_with_nothing_written(w, monkeypatch):
    from agora import cas_edit
    monkeypatch.setenv("AGORA_EDIT_LOCK_TIMEOUT", "0.1")
    before = w.state()
    with cas_edit.session_write_lock(w.paths, w.S):
        code, out, err = w.writeback()
    assert (code, out) == (4, "") and f"agora-locked agora:{w.S}" in lines_of(err)
    assert "寫鎖逾時" in err and "正在接續" not in err
    assert w.state() == before


def test_c15_a_continue_starting_between_the_checks_and_the_lock_is_4(w):
    w.hooks["import_session_before_lock"] = lambda: w.hold_pending(True)
    code, out, err = w.writeback()
    assert (code, out) == (4, "") and f"agora-locked agora:{w.S}" in lines_of(err)
    assert "正在接續" in err and "寫鎖逾時" not in err
    assert not (w.paths.outbox / w.S).exists()
    assert h.agora_of(w.document()[0])["source"]["session_id"] == E0
