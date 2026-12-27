"""#684 PR 3 tests: `agora edit session <id> --expect-tags／--expect-updated-at` and the per-session write lock (C-9..C-12, C-14)."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import fcntl
import json
import os
import selectors
import subprocess
import sys
from pathlib import Path

import pytest

from agora import background, cas_edit, cli, store
from agora import header as h

FAKE_RCLONE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"
CLI_MAIN = "import sys; from agora import cli; sys.exit(cli.main(sys.argv[1:]))"
HOOK_WAIT_SECONDS = 20.0
OLD_AT = "2026-10-20T09:00:00Z"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated fake Drive, inline upload, a pinned clock, and no hook dir inherited from outside."""
    monkeypatch.delenv("AGORA_TEST_HOOK_DIR", raising=False)
    monkeypatch.delenv("AGORA_EDIT_LOCK_TIMEOUT", raising=False)
    for name in tuple(os.environ):
        if name.startswith("FAKE_RCLONE_"):
            monkeypatch.delenv(name, raising=False)
    remote = tmp_path / "remote"
    remote.mkdir()
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE_RCLONE} \"$@\"\n", encoding="utf-8")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    monkeypatch.setenv("AGORA_NOW", "1790000000")
    return remote


def _run(capsys, *argv):
    capsys.readouterr()          # what the fixture said while setting up is not this command's output
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def _make_header(*, ulid=None, title="原標題", tags=None, updated_at=OLD_AT):
    ulid = ulid or h.new_ulid()
    agora = {
        "header": h.HEADER_VERSION,
        "created_at": "2026-10-01T09:00:00Z",
        "updated_at": updated_at,
        "relation": "import",
        "parents": [],
        "source": {"agent": "claude", "session_id": "ses_cas_1", "dir": "/tmp/proj",
                   "host": "devbox", "created_at": "2026-10-01T09:00:00Z"},
    }
    return {
        "type": "Session",
        "title": title,
        "description": "原說明",
        "tags": tags if isinstance(tags, str) else list(tags if tags is not None else ["role:coder", "env:prod"]),
        "id": f"agora:{ulid}",
        "refs": [],
        "case": None,
        "agora": agora,
    }


def _session(**kw) -> tuple[str, str]:
    """Stage, remember and let the uploader send it, so no entry waits in the outbox."""
    hdr = _make_header(**kw)
    paths = store.Paths.from_env()
    folder = store.stage(paths, hdr, "## user\n你好\n\n## assistant\n哈囉\n", b'{"x": 1}')
    store.remember(paths, folder)
    background.start(paths)
    ulid = folder.name
    assert ulid not in store.waiting_ulids(paths), "the fixture leaves nothing waiting"
    return hdr["id"], ulid


def _header_of(ulid: str) -> dict:
    hdr, _ = h.split_document((store.Paths.from_env().mirror / ulid / "session.md").read_text(encoding="utf-8"))
    return hdr


def _text_of(ulid: str) -> str:
    return (store.Paths.from_env().mirror / ulid / "session.md").read_text(encoding="utf-8")


def _waiting(ulid: str) -> bool:
    return ulid in store.waiting_ulids(store.Paths.from_env())


def _mkfifo(path: Path) -> Path:
    os.mkfifo(path)
    return path


def _read_fifo_with_timeout(path: Path, timeout: float = HOOK_WAIT_SECONDS) -> None:
    """Block until the hook writes `path` (a FIFO), but fail instead of hanging forever."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(fd, selectors.EVENT_READ)
            ready = selector.select(timeout)
        if not ready or not os.read(fd, 4096):
            raise AssertionError(f"hook {path.name} was never reached within {timeout}s")
    finally:
        os.close(fd)


def _spawn_edit(argv: list[str], hook_dir: Path | None = None) -> subprocess.Popen:
    env = dict(os.environ)
    env.pop("AGORA_TEST_HOOK_DIR", None)
    if hook_dir is not None:
        env["AGORA_TEST_HOOK_DIR"] = str(hook_dir)
    return subprocess.Popen([sys.executable, "-c", CLI_MAIN, *argv], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


# ---------------------------------------------------------------------------
# C-9: flags, their pairing, and the list check
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("flag", [["--expect-tags", '["role:coder"]'],
                                  ["--expect-updated-at", OLD_AT]])
def test_c9_expect_flags_are_refused_outside_edit(env, capsys, flag):
    sid, _ = _session()
    code, out, err = _run(capsys, "show", "session", sid, *flag)
    assert code == cli.EXIT_INPUT
    assert out == ""
    assert "--expect" in err


@pytest.mark.parametrize("bad", ["role:coder", "[1, 2]", "{role: coder}", "[unclosed"])
def test_c9_expect_tags_must_be_a_list_of_strings(env, capsys, bad):
    sid, ulid = _session()
    before = _text_of(ulid)
    code, out, err = _run(capsys, "edit", "session", sid, "--expect-tags", bad, "--add-tag", "x:y")
    assert code == cli.EXIT_INPUT, err
    assert out == ""
    assert _text_of(ulid) == before


def test_c9_expect_flags_need_a_change_to_compare_against(env, capsys):
    sid, ulid = _session()
    before = _text_of(ulid)
    code, out, err = _run(capsys, "edit", "session", sid, "--expect-tags", '["role:coder"]')
    assert code == cli.EXIT_INPUT
    assert out == ""
    assert _text_of(ulid) == before


# ---------------------------------------------------------------------------
# C-10: the expectation, fail-closed pre-check, and the lock
# ---------------------------------------------------------------------------

def test_c10_matching_expectation_applies_the_edit(env, capsys):
    sid, ulid = _session()
    code, out, err = _run(capsys, "edit", "session", sid, "--expect-tags", '["role:coder","env:prod"]',
                          "--expect-updated-at", OLD_AT, "--header", 'tags=["role:twin","env:prod"]')
    assert code == 0, err
    assert out.strip() == sid
    assert _header_of(ulid)["tags"] == ["role:twin", "env:prod"]


def test_c10_tags_mismatch_writes_nothing_and_exits_6(env, capsys):
    sid, ulid = _session()
    before = _text_of(ulid)
    code, out, err = _run(capsys, "edit", "session", sid, "--expect-tags", '["role:other"]', "--add-tag", "x:y")
    assert code == cli.EXIT_CAS_CONFLICT
    assert err.splitlines()[0] == f"agora-cas-conflict {sid}"
    assert out == ""
    assert _text_of(ulid) == before
    assert not _waiting(ulid)


def test_c10_updated_at_mismatch_writes_nothing_and_exits_6(env, capsys):
    sid, ulid = _session()
    before = _text_of(ulid)
    code, out, err = _run(capsys, "edit", "session", sid, "--expect-updated-at", "2026-01-01T00:00:00Z",
                          "--add-tag", "x:y")
    assert code == cli.EXIT_CAS_CONFLICT
    assert err.splitlines()[0] == f"agora-cas-conflict {sid}"
    assert _text_of(ulid) == before


def test_c10_conflict_line_is_first_even_with_a_pending_upload(env, monkeypatch, tmp_path, capsys):
    """A pending upload makes the sync print `[agora]` lines first; the conflict line still leads (J-682-24)."""
    sid, ulid = _session()
    broken = tmp_path / "rclone-broken"
    broken.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    broken.chmod(0o755)
    monkeypatch.setenv("AGORA_RCLONE", str(broken))
    code, _, err = _run(capsys, "edit", "session", sid, "--add-tag", "x:y")
    assert code == cli.EXIT_IN_OUTBOX, err
    assert _waiting(ulid)
    before = _text_of(ulid)
    code, out, err = _run(capsys, "edit", "session", sid, "--expect-tags", '["nope"]', "--add-tag", "z:z")
    assert code == cli.EXIT_CAS_CONFLICT, err
    assert err.splitlines()[0] == f"agora-cas-conflict {sid}"
    assert any(line.startswith("[agora]") for line in err.splitlines()[1:]), "the held sync lines follow it"
    assert out == ""
    assert _text_of(ulid) == before
    assert _waiting(ulid)


def test_c10_single_string_tags_compare_as_one_item_list(env, capsys):
    """`old["tags"]` may be a bare string; the comparison reads it the way header.LIST_KEYS does."""
    sid, ulid = _session(tags="role:coder")
    code, _, err = _run(capsys, "edit", "session", sid, "--expect-tags", '["role:coder"]', "--add-tag", "env:prod")
    assert code == 0, err
    assert _header_of(ulid)["tags"] == ["role:coder", "env:prod"]


def test_c10_drive_unreachable_fails_closed_before_any_write(env, monkeypatch, tmp_path, capsys):
    sid, ulid = _session()
    broken = tmp_path / "rclone-broken"
    broken.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    broken.chmod(0o755)
    monkeypatch.setenv("AGORA_RCLONE", str(broken))
    before = _text_of(ulid)
    code, out, err = _run(capsys, "edit", "session", sid, "--expect-tags", '["role:coder","env:prod"]',
                          "--add-tag", "x:y")
    assert code == cli.EXIT_ERROR, err
    assert out == ""
    assert _text_of(ulid) == before
    assert not _waiting(ulid), "no background upload was started for a refused edit"


def test_c10_plain_edit_still_keeps_the_work_here_when_drive_is_down(env, monkeypatch, tmp_path, capsys):
    """Without --expect-* the edit is not refused by Drive: the work stays in the outbox (exit 3)."""
    sid, ulid = _session()
    broken = tmp_path / "rclone-broken"
    broken.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    broken.chmod(0o755)
    monkeypatch.setenv("AGORA_RCLONE", str(broken))
    code, out, err = _run(capsys, "edit", "session", sid, "--add-tag", "x:y")
    assert code == cli.EXIT_IN_OUTBOX, err
    assert _waiting(ulid)
    assert "x:y" in _text_of(ulid)


def test_c10_lock_held_by_someone_else_times_out_at_zero(env, monkeypatch, capsys):
    sid, ulid = _session()
    monkeypatch.setenv("AGORA_EDIT_LOCK_TIMEOUT", "0")
    before = _text_of(ulid)
    paths = store.Paths.from_env()
    with cas_edit.session_write_lock(paths, ulid):
        code, out, err = _run(capsys, "edit", "session", sid, "--expect-tags", '["role:coder","env:prod"]',
                              "--add-tag", "x:y")
    assert code == cli.EXIT_ERROR
    assert "寫入鎖" in err
    assert out == ""
    assert _text_of(ulid) == before


def test_c10_lock_file_is_one_fixed_inode(env, capsys):
    sid, ulid = _session()
    paths = store.Paths.from_env()
    with cas_edit.session_write_lock(paths, ulid):
        pass
    lock_path = paths.state / "edit-locks" / f"{ulid}.lock"
    first = os.stat(lock_path).st_ino
    code, _, err = _run(capsys, "edit", "session", sid, "--add-tag", "x:y")
    assert code == 0, err
    assert os.stat(lock_path).st_ino == first


def test_c10_concurrent_cas_edits_serialize_one_wins_one_exits_6(env, tmp_path):
    """Two processes send the same expectation; the lock makes the first win and the second see it."""
    sid, ulid = _session()
    hook = tmp_path / "hook"
    hook.mkdir()
    ready = _mkfifo(hook / "edit_lock_held.ready")
    go = _mkfifo(hook / "edit_lock_held.go")
    expect = ["--expect-tags", '["role:coder","env:prod"]']
    first = _spawn_edit(["edit", "session", sid, *expect, "--add-tag", "a:first"], hook_dir=hook)
    second = None
    try:
        _read_fifo_with_timeout(ready)      # the first edit holds the lock and waits at the barrier
        second = _spawn_edit(["edit", "session", sid, *expect, "--add-tag", "a:second"])
        with open(go, "w", encoding="utf-8") as f:
            f.write("go\n")
        _, err_first = first.communicate(timeout=HOOK_WAIT_SECONDS)
        _, err_second = second.communicate(timeout=HOOK_WAIT_SECONDS)
    finally:
        for proc in (first, second):
            if proc is not None and proc.poll() is None:
                proc.kill()
    assert first.returncode == 0, err_first
    assert second.returncode == cli.EXIT_CAS_CONFLICT, err_second
    tags = _header_of(ulid)["tags"]
    assert "a:first" in tags and "a:second" not in tags


# ---------------------------------------------------------------------------
# C-11: monotone updated_at, and no bump when nothing changed
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("old_at", [OLD_AT, "2026-09-01T00:00:00Z"])
def test_c11_repeated_cas_edits_strictly_increase_updated_at(env, capsys, old_at):
    """AGORA_NOW is pinned, so the second edit lands in the same second as the first."""
    sid, ulid = _session(updated_at=old_at)
    code, _, err = _run(capsys, "edit", "session", sid, "--expect-updated-at", old_at, "--add-tag", "a:1")
    assert code == 0, err
    first = h.agora_of(_header_of(ulid))["updated_at"]
    code, _, err = _run(capsys, "edit", "session", sid, "--expect-updated-at", first, "--add-tag", "a:2")
    assert code == 0, err
    second = h.agora_of(_header_of(ulid))["updated_at"]
    assert first > old_at and second > first


def test_c11_unchanged_cas_keeps_updated_at_and_writes_nothing(env, capsys):
    sid, ulid = _session()
    before = _text_of(ulid)
    code, out, err = _run(capsys, "edit", "session", sid, "--expect-tags", '["role:coder","env:prod"]',
                          "--add-tag", "role:coder")
    assert code == 0, err
    assert out.strip() == sid
    assert _text_of(ulid) == before
    assert not _waiting(ulid)


# ---------------------------------------------------------------------------
# C-10 2／3, C-12 (c)(d): `continue`'s write-back under the same lock, and its header rule
# ---------------------------------------------------------------------------

from test_cli_sync import SyncAgent  # noqa: E402  (a fake agent whose session grows per export)


@pytest.fixture
def wb(env, monkeypatch):
    agent = SyncAgent()
    monkeypatch.setattr(cli, "load_agent", lambda name: agent)
    return agent


def _import_a(capsys) -> str:
    code, out, err = _run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert code == 0, err
    return out.strip()


def _wb_run(a: str, **extra) -> cli._Run:
    # #1011: the record carries the raw the session was loaded at, as a real continue's does; a made-up
    # value now (rightly) takes the "changed elsewhere, save as new" branch.
    loaded = h.agora_of(_header_of(a.split(":", 1)[1]))["raw"]["md5"]
    record = {"agora_id": a, "agent": "opencode", "dir": "/tmp", "agent_session_id": "ses_a",
              "parent": {"id": a, "raw_md5": loaded}, **extra}
    return cli._Run(store.Paths.from_env(), record)


def _tags_now(ulid: str) -> list[str]:
    return _header_of(ulid)["tags"]


def _lock_is_held(paths: store.Paths, ulid: str) -> bool:
    """Whether someone else holds the session's lock right now (a probe that gives it back at once)."""
    lock_dir = paths.state / "edit-locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    with open(lock_dir / f"{ulid}.lock", "a+", encoding="utf-8") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(f, fcntl.LOCK_UN)
        return False


def _hook(tmp_path: Path, name: str, monkeypatch) -> tuple[Path, Path]:
    """A FIFO barrier for hook `name`: `.ready` is written when reached, `.go` releases it."""
    hook = tmp_path / f"hook-{name}"
    hook.mkdir(exist_ok=True)
    ready = _mkfifo(hook / f"{name}.ready")
    go = _mkfifo(hook / f"{name}.go")
    monkeypatch.setenv("AGORA_TEST_HOOK_DIR", str(hook))
    return ready, go


def _release(go: Path) -> None:
    """Let the barrier through. Only called once the hook was reached, so its reader is coming."""
    with open(go, "w", encoding="utf-8") as f:
        f.write("go\n")


def test_c12_a_cas_tag_change_is_not_undone_by_a_later_write_back(env, wb, capsys, monkeypatch):
    a = _import_a(capsys)
    ulid = a.split(":", 1)[1]
    paths = store.Paths.from_env()
    run = _wb_run(a, add_tags=["role:X"])
    real_uploaded = cli._uploaded

    def upload_outside_the_lock(paths_, ulid_):
        assert not _lock_is_held(paths_, ulid_), "the send happens after the lock is let go (#684)"
        return real_uploaded(paths_, ulid_)
    monkeypatch.setattr(cli, "_uploaded", upload_outside_the_lock)

    saved, _, _ = cli._write_one(paths, run, wb.export("ses_a"), wb, check_drive=False)
    assert saved is not None and saved[1] is True
    assert "role:X" in _tags_now(ulid), "the first write-back applies the record's add_tags"

    code, _, err = _run(capsys, "edit", "session", a, "--expect-tags", json.dumps(_tags_now(ulid)),
                        "--header", 'tags=["role:Y"]')
    assert code == 0, err
    title_after_cas = _header_of(ulid)["title"]

    wb.sessions["ses_a"].append("ZZ 第三句")
    saved, _, _ = cli._write_one(paths, run, wb.export("ses_a"), wb, check_drive=False)
    assert saved is not None
    assert _tags_now(ulid) == ["role:Y"], "a later write-back does not re-apply add_tags over the CAS value"
    assert _header_of(ulid)["title"] == title_after_cas


def test_c10_write_back_holds_the_lock_while_it_stages(env, wb, capsys, tmp_path, monkeypatch):
    import threading
    a = _import_a(capsys)
    ulid = a.split(":", 1)[1]
    paths = store.Paths.from_env()
    run = _wb_run(a)
    wb.sessions["ses_a"].append("ZZ 第三句")
    ready, go = _hook(tmp_path, "save_continue_locked", monkeypatch)
    result = {}
    worker = threading.Thread(target=lambda: result.update(
        out=cli._write_one(paths, run, wb.export("ses_a"), wb, check_drive=False)), daemon=True)
    worker.start()
    _read_fifo_with_timeout(ready)
    try:
        assert _lock_is_held(paths, ulid), "the header is read and staged while the session's lock is held"
    finally:
        _release(go)
        worker.join(HOOK_WAIT_SECONDS)
    assert not worker.is_alive()
    assert result["out"][0] is not None and result["out"][0][1] is True


def test_c10_write_back_reads_the_newest_header_under_the_lock(env, wb, capsys, tmp_path, monkeypatch):
    import threading
    a = _import_a(capsys)
    ulid = a.split(":", 1)[1]
    paths = store.Paths.from_env()
    run = _wb_run(a, add_tags=["role:X"])
    cli._write_one(paths, run, wb.export("ses_a"), wb, check_drive=False)
    wb.sessions["ses_a"].append("ZZ 第三句")
    ready, go = _hook(tmp_path, "save_continue_before_lock", monkeypatch)
    result = {}
    worker = threading.Thread(target=lambda: result.update(
        out=cli._write_one(paths, run, wb.export("ses_a"), wb, check_drive=False)), daemon=True)
    worker.start()
    _read_fifo_with_timeout(ready)          # resolved and has its outer header; no lock yet
    try:
        code, _, err = _run(capsys, "edit", "session", a, "--expect-tags", json.dumps(_tags_now(ulid)),
                            "--header", 'tags=["role:Y"]')
        assert code == 0, err
    finally:
        _release(go)
        worker.join(HOOK_WAIT_SECONDS)
    assert not worker.is_alive()
    assert _tags_now(ulid) == ["role:Y"], "the write-back wrote over the header the CAS had just changed"


@pytest.mark.parametrize("check_drive", [False, True], ids=["periodic", "final"])
def test_c10_busy_lock_skips_a_periodic_round_and_keeps_the_final_write_pending(
        env, wb, capsys, monkeypatch, check_drive):
    a = _import_a(capsys)
    ulid = a.split(":", 1)[1]
    paths = store.Paths.from_env()
    run = _wb_run(a, add_tags=["role:X"])
    wb.sessions["ses_a"].append("ZZ 第三句")
    monkeypatch.setenv("AGORA_EDIT_LOCK_TIMEOUT", "0")
    before = _text_of(ulid)
    with cas_edit.session_write_lock(paths, ulid):
        saved, _, _ = cli._write_one(paths, run, wb.export("ses_a"), wb, check_drive=check_drive)
    assert saved is None
    assert run.pending_kept is check_drive, "only the final write keeps its work pending"
    assert run.failures == 0, "a busy lock is not a failure of the round"
    assert _text_of(ulid) == before


def test_c10_final_write_keeps_pending_when_the_target_moves_twice(env, wb, capsys, monkeypatch):
    a = _import_a(capsys)
    ulid = a.split(":", 1)[1]
    paths = store.Paths.from_env()
    run = _wb_run(a)
    wb.sessions["ses_a"].append("ZZ 第三句")
    before = _text_of(ulid)
    # #1011: the lock-time version read no longer goes through cas_edit.read_latest; "the target moved under
    # the lock" is the lock-time look (check_drive=False) resolving elsewhere, on both attempts.
    real = cli._write_target

    def moved_under_the_lock(paths_, run_, *, check_drive):
        got = real(paths_, run_, check_drive=check_drive)
        return got if check_drive else (f"agora:{h.new_ulid()}", got[1], False)
    monkeypatch.setattr(cli, "_write_target", moved_under_the_lock)
    saved, _, _ = cli._write_one(paths, run, wb.export("ses_a"), wb, check_drive=True)
    assert saved is None
    assert run.pending_kept is True
    assert _text_of(ulid) == before


def test_c12_final_resolve_runs_before_the_lock_is_taken(env, wb, capsys, monkeypatch):
    a = _import_a(capsys)
    ulid = a.split(":", 1)[1]
    paths = store.Paths.from_env()
    run = _wb_run(a)
    wb.sessions["ses_a"].append("ZZ 第三句")
    real = cli._write_target
    seen = []

    def spy(paths_, run_, *, check_drive):
        if check_drive:
            seen.append(_lock_is_held(paths_, ulid))
        return real(paths_, run_, check_drive=check_drive)
    monkeypatch.setattr(cli, "_write_target", spy)
    saved, _, _ = cli._write_one(paths, run, wb.export("ses_a"), wb, check_drive=True)
    assert saved is not None
    assert seen == [False], "the Drive-facing resolve of the final write is outside the lock"


def test_c10_cas_expectation_is_checked_under_the_lock(env, tmp_path, capsys, monkeypatch):
    """A change that lands between the CAS's read and its lock must make the expectation fail."""
    sid, ulid = _session()
    paths = store.Paths.from_env()
    ready, go = _hook(tmp_path, "edit_before_lock", monkeypatch)
    monkeypatch.delenv("AGORA_TEST_HOOK_DIR")
    cas = _spawn_edit(["edit", "session", sid, "--expect-tags", '["role:coder","env:prod"]',
                       "--add-tag", "a:cas"], hook_dir=tmp_path / "hook-edit_before_lock")
    _read_fifo_with_timeout(ready)
    try:
        code, _, err = _run(capsys, "edit", "session", sid, "--header", 'tags=["role:other"]')
        assert code == 0, err
    finally:
        _release(go)
        try:
            _, err_cas = cas.communicate(timeout=HOOK_WAIT_SECONDS)
        finally:
            if cas.poll() is None:
                cas.kill()
    assert cas.returncode == cli.EXIT_CAS_CONFLICT, err_cas
    assert _tags_now(ulid) == ["role:other"]


def test_c10_a_target_that_moves_under_the_lock_is_resolved_once_more(env, wb, capsys, monkeypatch):
    """The lock-time look finds another session: the write goes to where it resolves after a retry."""
    a = _import_a(capsys)
    paths = store.Paths.from_env()
    run = _wb_run(a)
    wb.sessions["ses_a"].append("ZZ 第三句")
    real = cli._write_target
    looks = []

    def moving(paths_, run_, *, check_drive):
        looks.append(check_drive)
        if len(looks) == 2:      # the look under the lock: a rescue has appeared meanwhile
            _, hdr, _ = real(paths_, run_, check_drive=check_drive)
            return f"agora:{h.new_ulid()}", hdr, False
        return real(paths_, run_, check_drive=check_drive)
    monkeypatch.setattr(cli, "_write_target", moving)
    saved, target, _ = cli._write_one(paths, run, wb.export("ses_a"), wb, check_drive=False)
    assert len(looks) >= 3, "a target that moved under the lock is resolved once more before writing"
    assert saved is not None and target == a


def test_c12_another_machines_change_on_drive_is_a_conflict(env, capsys):
    """Another machine wrote new tags to Drive; this machine's copy is still fresh (no throttle wait)."""
    sid, ulid = _session()
    remote_md = Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions" / ulid / "session.md"
    hdr, body = h.split_document(remote_md.read_text(encoding="utf-8"))
    hdr["tags"] = ["role:elsewhere", "env:prod"]
    remote_md.write_text(h.dump_document(hdr, body), encoding="utf-8")
    code, out, err = _run(capsys, "edit", "session", sid, "--expect-tags", '["role:coder","env:prod"]',
                          "--add-tag", "x:y")
    assert code == cli.EXIT_CAS_CONFLICT, err
    assert err.splitlines()[0] == f"agora-cas-conflict {sid}"
    assert _header_of(ulid)["tags"] == ["role:elsewhere", "env:prod"]


def test_c12_plain_edit_takes_the_same_lock_as_cas(env, monkeypatch, capsys):
    sid, ulid = _session()
    monkeypatch.setenv("AGORA_EDIT_LOCK_TIMEOUT", "0")
    before = _text_of(ulid)
    with cas_edit.session_write_lock(store.Paths.from_env(), ulid):
        code, out, err = _run(capsys, "edit", "session", sid, "--add-tag", "x:y")
    assert code == cli.EXIT_ERROR
    assert "寫入鎖" in err and out == ""
    assert _text_of(ulid) == before


# ---------------------------------------------------------------------------
# #684 review W2: the raw is fetched outside the lock, and the locked check refuses a raw it cannot read
# ---------------------------------------------------------------------------

def test_w2_raw_is_fetched_before_the_lock_is_taken(env, monkeypatch, capsys):
    """The Drive download is not inside the write lock: the lock is free when the raw is fetched (C-10 1, C-12)."""
    sid, _ = _session()
    seen = []
    real_fetch = store.fetch_raw

    def probe(paths_, drive, ulid_, header, **kw):
        seen.append(_lock_is_held(paths_, ulid_))
        return real_fetch(paths_, drive, ulid_, header, **kw)
    monkeypatch.setattr(store, "fetch_raw", probe)
    code, _, err = _run(capsys, "edit", "session", sid, "--expect-tags", '["role:coder","env:prod"]',
                        "--add-tag", "x:y")
    assert code == 0, err
    assert seen == [False], "the raw was fetched once, and not while the lock was held"


def test_w2_raw_swapped_under_the_lock_with_no_local_copy_is_refused(env, monkeypatch, capsys):
    """The header's raw changes between the fetch and the lock, and this machine cannot read the new one: refuse."""
    sid, ulid = _session()
    real_fetch = store.fetch_raw

    def swap_after_fetch(paths_, drive, ulid_, header, **kw):
        raw = real_fetch(paths_, drive, ulid_, header, **kw)
        hdr, body = h.split_document(_text_of(ulid_))
        hdr["agora"] = {**hdr["agora"], "raw": {**hdr["agora"]["raw"], "md5": "0" * 32}}
        (paths_.mirror / ulid_ / "session.md").write_text(h.dump_document(hdr, body), encoding="utf-8")
        return raw
    monkeypatch.setattr(store, "fetch_raw", swap_after_fetch)
    code, out, err = _run(capsys, "edit", "session", sid, "--expect-tags", '["role:coder","env:prod"]',
                          "--add-tag", "x:y")
    assert code == cli.EXIT_ERROR, err
    assert "的 raw 在這次寫入前換了" in err
    assert out == ""
    assert _header_of(ulid)["agora"]["raw"]["md5"] == "0" * 32, "the swapped header is left as it was"
    assert "x:y" not in _text_of(ulid)
    assert not _waiting(ulid)

@pytest.mark.parametrize("outcome", ["success", "offline", "store", "locked", "interrupt", "exit", "conflict"])
def test_held_stderr_preserves_lines_for_each_cas_outcome(env, monkeypatch, capsys, outcome):
    sid, _ = _session()
    capsys.readouterr()
    def action(args, paths):
        print("first α", file=sys.stderr)
        print("second β", file=sys.stderr)
        if outcome == "offline":
            raise store.StoreError("CAS 預檢連不上 Drive")
        if outcome == "store":
            raise store.StoreError("failure")
        if outcome == "locked":
            raise cli.LockedError(sid, "locked")
        if outcome == "interrupt":
            raise KeyboardInterrupt
        if outcome == "exit":
            raise SystemExit(7)
        if outcome == "conflict":
            raise cas_edit.CasConflictError(sid, "changed")
        return 0
    monkeypatch.setitem(cli.ACTIONS, "edit", action)
    argv = ["edit", "session", sid, "--expect-tags", "[]", "--add-tag", "x:y"]
    if outcome == "exit":
        with pytest.raises(SystemExit, match="7"):
            cli.main(argv)
    else:
        assert cli.main(argv) == {"success": 0, "offline": cli.EXIT_ERROR, "store": cli.EXIT_ERROR,
                                  "locked": cli.EXIT_LOCKED, "interrupt": 130, "conflict": cli.EXIT_CAS_CONFLICT}[outcome]
    lines = capsys.readouterr().err.splitlines()
    assert [line for line in lines if line in ("first α", "second β")] == ["first α", "second β"]
    if outcome == "conflict":
        assert lines[0] == f"agora-cas-conflict {sid}"
    else:
        assert lines[:2] == ["first α", "second β"]

@pytest.mark.parametrize("extra", [[], ["--add-tag", "x:y"]])
def test_plain_edit_stderr_is_immediate(env, monkeypatch, capsys, extra):
    sid, _ = _session()
    capsys.readouterr()
    def action(args, paths):
        print("immediate", file=sys.stderr)
        assert capsys.readouterr().err == "immediate\n"
        return 0
    monkeypatch.setitem(cli.ACTIONS, "edit", action)
    assert cli.main(["edit", "session", sid, *extra]) == 0


def test_new_target_under_lock_retargets(env, monkeypatch):
    sid, ulid = _session()
    paths = store.Paths.from_env()
    monkeypatch.setattr(cli, "_write_target", lambda *a, **k: (sid, {}, True))
    with pytest.raises(cli._Retarget):
        cli._latest_under_lock(paths, object(), ulid, sid)


def test_edit_rechecks_cloud_marker_under_lock(env, monkeypatch, capsys):
    sid, ulid = _session()
    before = _text_of(ulid)
    real_hook = cli.fork_ops.hit_test_hook
    def mark_before_lock(name):
        if name == "edit_before_lock":
            store.Index(store.Paths.from_env()).add_missing([ulid])
        return real_hook(name)
    monkeypatch.setattr(cli.fork_ops, "hit_test_hook", mark_before_lock)
    code, out, err = _run(capsys, "edit", "session", sid, "--add-tag", "x:y")
    assert code == cli.EXIT_INPUT and err
    assert out == "" and _text_of(ulid) == before


def test_lock_enolck_fails_immediately(env, monkeypatch):
    import errno
    calls = []
    def fail(*args):
        calls.append(1)
        raise OSError(errno.ENOLCK, "no locks available")
    monkeypatch.setattr(store.fcntl, "flock", fail)          # the lock is store's since #946
    monkeypatch.setattr(store.time, "sleep", lambda _: pytest.fail("must not retry ENOLCK"))
    with pytest.raises(store.StoreError, match=f"errno {errno.ENOLCK}"):
        with cas_edit.session_write_lock(store.Paths.from_env(), h.new_ulid(), timeout=10):
            pytest.fail("lock acquired")
    assert len(calls) == 1


def test_cas_offline_preflight_flushes_real_notices(env, monkeypatch, capsys):
    sid, ulid = _session()
    before = _text_of(ulid)
    def offline(*args, **kwargs):
        print("sync first", file=sys.stderr)
        print("sync second", file=sys.stderr)
        raise store.StoreError("offline")
    monkeypatch.setattr(store, "sync", offline)
    code, out, err = _run(capsys, "edit", "session", sid, "--expect-tags", "[]", "--add-tag", "x:y")
    assert code == cli.EXIT_ERROR and out == ""
    assert err.splitlines()[:2] == ["sync first", "sync second"]
    assert "CAS 預檢連不上 Drive" in err and _text_of(ulid) == before


def test_deleted_target_during_both_locked_checks_keeps_pending(env, wb, capsys, monkeypatch):
    sid = _import_a(capsys)
    ulid = sid.split(":", 1)[1]
    paths = store.Paths.from_env()
    run = _wb_run(sid)
    wb.sessions["ses_a"].append("ZZ 第三句")
    before = _text_of(ulid)
    real = cli._write_target
    def vanished(paths_, run_, *, check_drive):
        target, hdr, is_new = real(paths_, run_, check_drive=check_drive)
        return target, hdr, True if not check_drive else is_new
    monkeypatch.setattr(cli, "_write_target", vanished)
    saved, _, _ = cli._write_one(paths, run, wb.export("ses_a"), wb, check_drive=True)
    assert saved is None and run.pending_kept
    assert _text_of(ulid) == before
