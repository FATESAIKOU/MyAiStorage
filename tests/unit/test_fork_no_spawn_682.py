"""#682 PR 2 tests: `agora fork session <id>` without spawning an agent (C-1..C-5, C-13, C-14)."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import ast
import fcntl
import hashlib
import json
import multiprocessing
import os
import subprocess
import sys
import selectors
from pathlib import Path

import pytest

from agora import cli, fork_ops, store
from agora import header as h
from agora.agents.base import Exported

FAKE_RCLONE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"
SRC_FORK_OPS = Path(__file__).resolve().parents[2] / "src" / "agora" / "fork_ops.py"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated fake Drive + inline upload + controllable clock."""
    monkeypatch.delenv("AGORA_TEST_HOOK_DIR", raising=False)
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
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def _make_header(*, ulid=None, title="原標題", description="原說明", tags=None,
                 relation="import", agent="claude", session_id="ses_orig_1",
                 updated_at="2026-10-20T09:00:00Z", created_at="2026-10-01T09:00:00Z",
                 extra=None):
    ulid = ulid or h.new_ulid()
    agora: dict = {
        "header": h.HEADER_VERSION,
        "created_at": created_at,
        "updated_at": updated_at,
        "relation": relation,
        "parents": [],
    }
    if agent is not None:
        agora["source"] = {
            "agent": agent,
            "session_id": session_id,
            "dir": "/tmp/proj",
            "host": "devbox",
            "created_at": created_at,
        }
    hdr = {
        "type": "Session",
        "title": title,
        "description": description,
        "tags": list(tags or ["orig:tag"]),
        "id": f"agora:{ulid}",
        "refs": [],
        "case": None,
        "agora": agora,
    }
    if extra:
        hdr.update(extra)
    return hdr


def _stage_session(body="## user\n你好\n\n## assistant\n哈囉\n", raw: bytes | None = b'{"x": 1}', **kw) -> str:
    hdr = _make_header(**kw)
    paths = store.Paths.from_env()
    folder = store.stage(paths, hdr, body, raw)
    store.remember(paths, folder)
    return hdr["id"]


def _mkfifo(path: Path) -> Path:
    os.mkfifo(path)
    return path


HOOK_WAIT_SECONDS = 20.0


def _read_fifo_with_timeout(path: Path, timeout: float = HOOK_WAIT_SECONDS) -> None:
    """Block until the hook writes `path` (a FIFO), but fail instead of hanging forever.

    A bare `open()` on a FIFO waits for a writer with no limit: when the code under test
    finishes early (no hook reached), the test used to hang there for ever (#682 PR 2).
    """
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(fd, selectors.EVENT_READ)
            ready = selector.select(timeout)
        if not ready or not os.read(fd, 4096):
            raise AssertionError(f"hook {path.name} was never reached within {timeout}s")
    finally:
        os.close(fd)


def test_fifo_wait_accepts_high_numbered_fd(tmp_path, monkeypatch):
    fifo = _mkfifo(tmp_path / "ready")
    original_open = os.open
    writer = original_open(fifo, os.O_RDWR | os.O_NONBLOCK)
    try:
        os.write(writer, b"ready\n")

        def open_high_fd(path, flags):
            fd = original_open(path, flags)
            try:
                return fcntl.fcntl(fd, fcntl.F_DUPFD, 1024)
            finally:
                os.close(fd)

        monkeypatch.setattr(os, "open", open_high_fd)
        _read_fifo_with_timeout(fifo, timeout=1)
    finally:
        os.close(writer)


def _signal_ready_and_release(hook_dir: Path, name: str, action=None) -> None:
    """Wait for hook `<name>.ready`, run optional `action()`, then release `<name>.go`."""
    ready = hook_dir / f"{name}.ready"
    go = hook_dir / f"{name}.go"
    _read_fifo_with_timeout(ready)
    if action is not None:
        action()
    with open(go, "w", encoding="utf-8") as f:
        f.write("go\n")


def _fork_worker(argv: list[str], env_vars: dict[str, str], result_q: multiprocessing.Queue) -> None:
    os.environ.update(env_vars)
    code = cli.main(argv)
    result_q.put(code)


def _writeback_worker(ulid: str, new_body: str, new_raw: bytes, env_vars: dict[str, str],
                      result_q: multiprocessing.Queue) -> None:
    os.environ.update(env_vars)
    paths = store.Paths.from_env()
    hdr = store.Index(paths).header(ulid)
    assert hdr is not None
    cli._save(paths, hdr, new_body, new_raw, update=True, kind="continue")
    result_q.put("done")


# ---------------------------------------------------------------------------
# C-1 / C-13: Module dependency boundary
# ---------------------------------------------------------------------------

def test_c13_fork_ops_does_not_import_cli():
    tree = ast.parse(SRC_FORK_OPS.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            imported.append(mod)
            if mod == "agora":
                imported.extend(f"agora.{alias.name}" for alias in node.names)
    assert not any(name == "agora.cli" or name.startswith("agora.cli.") for name in imported)


# ---------------------------------------------------------------------------
# C-2: No agent spawn, source session untouched, exit 0 / 3
# ---------------------------------------------------------------------------

def test_c2_fork_no_spawn_and_source_untouched(env, capsys, monkeypatch):
    body = "## user\n第一輪\n\n## assistant\n回覆\n"
    raw = b'{"messages": [1, 2, 3]}'
    sid_a = _stage_session(body=body, raw=raw, agent="claude", updated_at="2026-10-20T09:00:00Z")
    ulid_a = sid_a.split(":", 1)[1]
    assert _run(capsys, "push", "session", sid_a)[0] == 0

    paths = store.Paths.from_env()
    a_md_before = (paths.mirror / ulid_a / "session.md").read_bytes()
    a_raw_name = store.raw_name(h.agora_of(store.Index(paths).header(ulid_a))["raw"])
    a_raw_before = (paths.mirror / ulid_a / a_raw_name).read_bytes()
    a_outbox_exists_before = (paths.outbox / ulid_a).exists()

    rclone_bin = os.environ["AGORA_RCLONE"]
    real_popen = subprocess.Popen
    real_spawn = {name: getattr(os, name) for name in ("posix_spawn", "posix_spawnp")
                  if hasattr(os, name)}
    rclone_popen_active = False

    class _OnlyRclonePopen(real_popen):
        """Drive's rclone calls are subprocesses too; any other child (an agent) is refused."""

        def __init__(self, args, *a, **kw):
            nonlocal rclone_popen_active
            argv0 = str(args[0]) if isinstance(args, (list, tuple)) else str(args)
            if argv0 != rclone_bin:
                raise AssertionError(f"subprocess.Popen must not start anything but rclone during fork: {args}")
            # CPython may use posix_spawn internally for this allowed rclone.
            # Keep direct os calls forbidden outside this verified Popen invocation.
            rclone_popen_active = True
            try:
                super().__init__(args, *a, **kw)
            finally:
                rclone_popen_active = False

    monkeypatch.setattr(subprocess, "Popen", _OnlyRclonePopen)
    def forbidden(*args, **kwargs):
        raise AssertionError("process creation forbidden")
    def spawn_guard(name):
        def guarded(path, *args, **kwargs):
            if not rclone_popen_active or str(path) != rclone_bin:
                return forbidden(path, *args, **kwargs)
            return real_spawn[name](path, *args, **kwargs)
        return guarded
    for name in ("fork", "forkpty", "posix_spawn", "posix_spawnp", "execl", "execle", "execlp", "execlpe", "execv", "execve", "execvp", "execvpe"):
        if hasattr(os, name):
            monkeypatch.setattr(os, name, spawn_guard(name) if name in real_spawn else forbidden)
    for name in real_spawn:
        with pytest.raises(AssertionError, match="process creation forbidden"):
            getattr(os, name)(rclone_bin, [rclone_bin], {})
    monkeypatch.setattr(cli, "_start_child", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("_start_child forbidden")))

    monkeypatch.setenv("AGORA_NOW", "1790000100")
    code, out, err = _run(capsys, "fork", "session", sid_a)

    assert code == 0, err
    sid_b = out.strip()
    assert sid_b.startswith("agora:") and sid_b != sid_a
    ulid_b = sid_b.split(":", 1)[1]

    # B has identical body and raw
    b_hdr, b_body = h.split_document((paths.mirror / ulid_b / "session.md").read_text(encoding="utf-8"))
    assert b_body == body
    b_raw_name = store.raw_name(h.agora_of(b_hdr)["raw"])
    assert (paths.mirror / ulid_b / b_raw_name).read_bytes() == raw

    # A is completely untouched
    assert (paths.mirror / ulid_a / "session.md").read_bytes() == a_md_before
    assert (paths.mirror / ulid_a / a_raw_name).read_bytes() == a_raw_before
    assert (paths.outbox / ulid_a).exists() == a_outbox_exists_before
    assert h.agora_of(store.Index(paths).header(ulid_a))["updated_at"] == "2026-10-20T09:00:00Z"


def test_c2_fork_returns_exit_3_when_upload_fails(env, capsys, monkeypatch):
    sid_a = _stage_session(agent="opencode")
    assert _run(capsys, "push", "session", sid_a)[0] == 0

    # Make upload fail on fork while keeping local outbox/mirror intact
    monkeypatch.setattr("agora.background.start", lambda paths, **kw: "failed")
    code, out, err = _run(capsys, "fork", "session", sid_a)

    assert code == cli.EXIT_IN_OUTBOX
    sid_b = out.strip()
    assert sid_b.startswith("agora:") and sid_b != sid_a
    ulid_b = sid_b.split(":", 1)[1]
    paths = store.Paths.from_env()
    assert (paths.outbox / ulid_b / "session.md").is_file()
    assert (paths.mirror / ulid_b / "session.md").is_file()


# ---------------------------------------------------------------------------
# C-3: Active continuing source, bounded retry on raw rotation, unlocked pending refusal
# ---------------------------------------------------------------------------

def test_c3_a_fork_succeeds_while_source_is_continuing(env, capsys):
    sid_a = _stage_session(agent="claude")
    ulid_a = sid_a.split(":", 1)[1]
    assert _run(capsys, "push", "session", sid_a)[0] == 0

    paths = store.Paths.from_env()
    paths.pending.mkdir(parents=True, exist_ok=True)
    pending_file = paths.pending / f"{ulid_a}.json"
    pending_file.write_text(json.dumps({"agora_id": sid_a}), encoding="utf-8")
    pending_before = pending_file.read_bytes()

    # Hold exclusive flock on pending/<A>.json to mark A as `continuing`
    with open(pending_file, "r+", encoding="utf-8") as lock_f:
        fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            assert store.continuing(paths, ulid_a) is True
            code, out, err = _run(capsys, "fork", "session", sid_a)
            assert code == 0, err
            assert out.strip().startswith("agora:")
            assert out.strip() != sid_a
            assert pending_file.read_bytes() == pending_before
        finally:
            fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)


def test_c3_c_fork_refuses_unlocked_pending_record(env, capsys):
    sid_a = _stage_session(agent="claude")
    ulid_a = sid_a.split(":", 1)[1]
    assert _run(capsys, "push", "session", sid_a)[0] == 0

    paths = store.Paths.from_env()
    paths.pending.mkdir(parents=True, exist_ok=True)
    # A complete record (so recover_pending does not quarantine it) that cannot be finished:
    # its agent is unknown, so the one try fails and the record stays unsaved.
    record = {"agora_id": sid_a, "agent": "no-such-agent", "dir": "/tmp", "parent": None}
    (paths.pending / f"{ulid_a}.json").write_text(json.dumps(record), encoding="utf-8")
    assert store.continuing(paths, ulid_a) is False
    pending_before = (paths.pending / f"{ulid_a}.json").read_bytes()

    code, out, err = _run(capsys, "fork", "session", sid_a)
    assert code == cli.EXIT_ERROR
    assert out == ""
    assert "還沒補存" in err
    assert (paths.pending / f"{ulid_a}.json").read_bytes() == pending_before


def test_c3_b_bounded_retry_succeeds_across_writeback_raw_rotation(env, tmp_path, monkeypatch):
    body_v1 = "## user\n第一版\n"
    raw_v1 = b'{"v": 1}'
    body_v2 = "## user\n第二版\n"
    raw_v2 = b'{"v": 2, "more": true}'

    sid_a = _stage_session(body=body_v1, raw=raw_v1, agent="claude")
    ulid_a = sid_a.split(":", 1)[1]
    paths = store.Paths.from_env()
    assert cli.main(["push", "session", sid_a]) == 0

    # Hold continuing lock on pending/<A>.json
    paths.pending.mkdir(parents=True, exist_ok=True)
    pending_file = paths.pending / f"{ulid_a}.json"
    pending_file.write_text(json.dumps({"agora_id": sid_a}), encoding="utf-8")
    lock_f = open(pending_file, "r+", encoding="utf-8")
    fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    try:
        hook_dir = tmp_path / "hooks"
        hook_dir.mkdir()
        _mkfifo(hook_dir / "fork_after_session_md_0.ready")
        _mkfifo(hook_dir / "fork_after_session_md_0.go")
        _mkfifo(hook_dir / "save_continue_after_stage.ready")
        _mkfifo(hook_dir / "save_continue_after_stage.go")

        child_env = {
            **os.environ,
            "AGORA_TEST_HOOK_DIR": str(hook_dir),
            "AGORA_UPLOAD": "inline",
        }
        ctx = multiprocessing.get_context("spawn")
        q_fork = ctx.Queue()
        q_wb = ctx.Queue()

        p_fork = ctx.Process(target=_fork_worker, args=(["fork", "session", sid_a], child_env, q_fork))
        p_wb = ctx.Process(target=_writeback_worker, args=(ulid_a, body_v2, raw_v2, child_env, q_wb))

        p_fork.start()
        # Wait until fork has read v1 session.md and paused before reading raw_v1
        _read_fifo_with_timeout(hook_dir / "fork_after_session_md_0.ready")

        # Run write-back: stage v2 + remember (which unlinks stale raw_v1)
        p_wb.start()
        _signal_ready_and_release(hook_dir, "save_continue_after_stage")
        assert q_wb.get(timeout=10) == "done"
        p_wb.join(timeout=10)

        # The other end also dropped v1's segments from Drive (the stale raw is gone everywhere),
        # so attempt 0 has no copy to fall back on; a v1 pair from Drive would be a consistent
        # answer and would not exercise the retry this test is for.
        keep = {seg["file"] for seg in h.agora_of(store.Index(paths).header(ulid_a))["raw"]["segments"]}
        remote_dir = Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions" / ulid_a
        for stale in remote_dir.glob("seg-*"):
            if stale.name not in keep:
                stale.unlink()

        # Release fork: raw_v1 is gone, so attempt 0 retries and attempt 1 reads v2 + raw_v2
        with open(hook_dir / "fork_after_session_md_0.go", "w", encoding="utf-8") as f:
            f.write("go\n")

        exit_code = q_fork.get(timeout=10)
        p_fork.join(timeout=10)
        assert exit_code == 0

        # Verify the newly forked session B has v2 body & raw_v2
        idx = store.Index(paths)
        all_ids = [hdr["id"] for _u, hdr, _s in idx.search([])]
        b_ids = [i for i in all_ids if i != sid_a]
        assert len(b_ids) == 1
        ulid_b = b_ids[0].split(":", 1)[1]
        b_hdr, b_body = h.split_document((paths.mirror / ulid_b / "session.md").read_text(encoding="utf-8"))
        assert b_body == body_v2
        b_raw_name = store.raw_name(h.agora_of(b_hdr)["raw"])
        assert (paths.mirror / ulid_b / b_raw_name).read_bytes() == raw_v2
    finally:
        for process in (locals().get("p_fork"), locals().get("p_wb")):
            if process is not None and process.pid is not None:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=10)
        fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)
        lock_f.close()


def test_c3_b_exceeding_max_retries_fails_with_exit_2_and_leaves_no_fork(env, tmp_path):
    raw_v0 = b'{"v": 0}'
    sid_a = _stage_session(body="## user\nv0\n", raw=raw_v0, agent="claude")
    ulid_a = sid_a.split(":", 1)[1]
    assert cli.main(["push", "session", sid_a]) == 0

    paths = store.Paths.from_env()
    paths.pending.mkdir(parents=True, exist_ok=True)
    pending_file = paths.pending / f"{ulid_a}.json"
    pending_file.write_text(json.dumps({"agora_id": sid_a}), encoding="utf-8")
    lock_f = open(pending_file, "r+", encoding="utf-8")
    fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    try:
        hook_dir = tmp_path / "hooks_fail"
        hook_dir.mkdir()
        for attempt in range(fork_ops.MAX_SNAPSHOT_RETRIES + 1):
            _mkfifo(hook_dir / f"fork_after_session_md_{attempt}.ready")
            _mkfifo(hook_dir / f"fork_after_session_md_{attempt}.go")

        # Drive cannot serve A's raw either (every rclone call that names A fails), so each
        # attempt's fallback fails too; otherwise a Drive copy of the old raw matched its
        # header and the fork succeeded at attempt 0, leaving the test waiting for a hook.
        child_env = {**os.environ, "AGORA_TEST_HOOK_DIR": str(hook_dir),
                     "FAKE_RCLONE_FAIL": ulid_a, "AGORA_UPLOAD": "inline"}
        ctx = multiprocessing.get_context("spawn")
        q_fork = ctx.Queue()
        p_fork = ctx.Process(target=_fork_worker, args=(["fork", "session", sid_a], child_env, q_fork))
        p_fork.start()

        # Rotate session.md + delete previous raw on every single attempt (0..3)
        for attempt in range(fork_ops.MAX_SNAPSHOT_RETRIES + 1):
            def _corrupt_or_rotate(att=attempt):
                cur_hdr = store.Index(paths).header(ulid_a)
                cur_raw = store.raw_name(h.agora_of(cur_hdr)["raw"])
                (paths.mirror / ulid_a / cur_raw).unlink(missing_ok=True)
                (paths.outbox / ulid_a / cur_raw).unlink(missing_ok=True)
                next_raw = f'{{"v": {att + 1}}}'.encode("utf-8")
                folder = store.stage(paths, cur_hdr, f"## user\nv{att + 1}\n", next_raw, update=True, kind="continue")
                store.remember(paths, folder)

            _signal_ready_and_release(hook_dir, f"fork_after_session_md_{attempt}", action=_corrupt_or_rotate)

        exit_code = q_fork.get(timeout=10)
        p_fork.join(timeout=10)
        assert exit_code == cli.EXIT_ERROR

        # No half-baked B left behind
        idx = store.Index(paths)
        assert [hdr["id"] for _u, hdr, _s in idx.search([])] == [sid_a]
        assert [p.name for p in paths.outbox.iterdir() if not p.name.startswith(".")] in ([], [ulid_a])
    finally:
        for process in (locals().get("p_fork"), locals().get("p_wb")):
            if process is not None and process.pid is not None:
                if process.is_alive():
                    process.terminate()
                process.join(timeout=10)
        fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)
        lock_f.close()


# ---------------------------------------------------------------------------
# C-4: Cloud missing, unsupported flags, legacy raw, corrupt raw
# ---------------------------------------------------------------------------

def test_c4_refuses_unknown_and_cloud_missing(env, capsys):
    # Unknown id: #706 - the same whole line `show` gives, not "deleted elsewhere"
    code, out, err = _run(capsys, "fork", "session", "agora:01ARZ3NDEKTSV4RRFFQ69G5FAV")
    assert code == cli.EXIT_INPUT and out == ""
    assert "[agora] 找不到 agora:01ARZ3NDEKTSV4RRFFQ69G5FAV" in err.splitlines()
    assert "雲端沒有" not in err

    # Deleted on Drive (cloud_missing)
    sid_a = _stage_session(agent="claude")
    assert _run(capsys, "push", "session", sid_a)[0] == 0
    assert _run(capsys, "delete", "session", sid_a, "--yes")[0] == 0

    code, out, err = _run(capsys, "fork", "session", sid_a)
    assert code == cli.EXIT_INPUT and out == ""
    assert "刪" in err or "沒有" in err
    paths = store.Paths.from_env()
    assert len(store.Index(paths).search([])) == 0


@pytest.mark.parametrize("extra_args", [
    ["--agent", "claude"],
    ["--headless"],
    ["--dir", "/tmp"],
    ["--headless-port", "8080"],
    ["--sync-period", "5"],
    ["--harness-file", "/tmp/h.md"],
    ["--fork"],
    ["--agent-arg=--effort"],
    ["--", "--effort"],
])
def test_c4_refuses_continue_only_flags_before_sync(env, capsys, monkeypatch, extra_args):
    monkeypatch.setattr(store, "sync", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not sync")))
    code, out, _ = _run(capsys, "fork", "session", "agora:01ARZ3NDEKTSV4RRFFQ69G5FAV", *extra_args)
    assert code == cli.EXIT_INPUT and out == ""


def test_c4_refuses_multiple_ids_before_sync(env, capsys, monkeypatch):
    monkeypatch.setattr(store, "sync", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not sync")))
    code, out, _ = _run(capsys, "fork", "session", "agora:A", "agora:B")
    assert code == cli.EXIT_INPUT and out == ""


def test_c4_refuses_legacy_unreadable_raw_with_exit_1(env, capsys):
    # A session whose header carries a raw this version does not read, written and pushed
    # through the normal path (a local-only edit of the mirror would be re-synced from Drive).
    hdr = _make_header(agent="claude")
    paths = store.Paths.from_env()
    folder = store.stage(paths, hdr, "## user\n舊格式\n", b'{"x": 1}')
    # stage names the raw itself; drop the layout key from its meta so it reads as a legacy raw
    md = folder / "session.md"
    staged_hdr, staged_body = h.split_document(md.read_text(encoding="utf-8"))
    staged_hdr["agora"]["raw"] = {k: v for k, v in staged_hdr["agora"]["raw"].items() if k != "layout"}
    md.write_text(h.dump_document(staged_hdr, staged_body), encoding="utf-8")
    store.remember(paths, folder)
    sid_a = hdr["id"]

    code, out, err = _run(capsys, "fork", "session", sid_a)
    assert code == cli.EXIT_INPUT and out == "", err
    assert store.LEGACY_RAW_MESSAGE in err
    assert len(store.Index(paths).search([])) == 1


def test_c4_corrupt_raw_fails_with_exit_2(env, capsys, monkeypatch):
    sid_a = _stage_session(raw=b'{"ok": true}', agent="claude")
    ulid_a = sid_a.split(":", 1)[1]
    assert _run(capsys, "push", "session", sid_a)[0] == 0

    paths = store.Paths.from_env()
    hdr = store.Index(paths).header(ulid_a)
    raw_path = paths.mirror / ulid_a / store.raw_name(h.agora_of(hdr)["raw"])
    raw_path.write_bytes(b"corrupted-bytes-mismatch")
    monkeypatch.setenv("AGORA_RCLONE", "/nonexistent/rclone")

    code, out, _ = _run(capsys, "fork", "session", sid_a)
    assert code == cli.EXIT_ERROR and out == ""


# ---------------------------------------------------------------------------
# C-5: B header, tags, role->title, merge source, shared build_fork_header
# ---------------------------------------------------------------------------

def test_c5_fork_header_fields_source_and_role_tag(env, capsys, tmp_path):
    raw = b'{"hello": "world"}'
    expected_md5 = hashlib.md5(raw).hexdigest()
    sid_a = _stage_session(
        title="原本標題",
        tags=["env:prod"],
        raw=raw,
        agent="claude",
        session_id="ses_secret_id",
        extra={"case": "my-case"},
    )
    assert _run(capsys, "push", "session", sid_a)[0] == 0

    hfile = tmp_path / "overlay.yaml"
    hfile.write_text("description: 來自檔案\n", encoding="utf-8")

    code, out, err = _run(
        capsys,
        "fork", "session", sid_a,
        "--header-file", str(hfile),
        "--header", "case=agora:fork-case",
        "--add-tag", "role:twin-worker",
    )
    assert code == 0, err
    ulid_b = out.strip().split(":", 1)[1]
    b_hdr = store.Index(store.Paths.from_env()).header(ulid_b)
    b_agora = h.agora_of(b_hdr)

    assert b_agora["relation"] == "fork"
    assert b_agora["parents"] == [{"id": sid_a, "raw_md5": expected_md5}]
    assert b_agora["created_at"] == b_agora["updated_at"]
    assert b_agora["source"] == {"agent": "claude"}
    assert "session_id" not in b_agora["source"]
    assert b_hdr["title"] == "twin-worker"
    assert b_hdr["tags"] == ["env:prod", "role:twin-worker"]
    assert b_hdr["description"] == "來自檔案"
    assert b_hdr["case"] == "agora:fork-case"


def test_c5_merge_source_drops_status_and_has_no_raw_or_source(env, capsys):
    sid_m = _stage_session(
        title="合併摘要",
        relation="merge",
        agent=None,
        raw=None,
        extra={"status": "draft"},
    )
    assert _run(capsys, "push", "session", sid_m)[0] == 0

    code, out, err = _run(capsys, "fork", "session", sid_m)
    assert code == 0, err
    ulid_b = out.strip().split(":", 1)[1]
    b_hdr = store.Index(store.Paths.from_env()).header(ulid_b)
    b_agora = h.agora_of(b_hdr)

    assert "status" not in b_hdr
    assert b_agora["relation"] == "fork"
    assert b_agora["parents"] == [{"id": sid_m, "raw_md5": None}]
    assert "source" not in b_agora
    assert "raw" not in b_agora


def test_c5_continue_builds_fork_header_directly():
    import inspect
    tree = ast.parse(inspect.getsource(cli._load_for_launch))
    assert any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
               and isinstance(node.func.value, ast.Name)
               and node.func.value.id == "fork_ops" and node.func.attr == "build_fork_header"
               for node in ast.walk(tree))


def test_c5_fork_command_builds_header_through_build_fork_header(env, capsys, monkeypatch):
    sid_a = _stage_session(agent="claude")
    assert _run(capsys, "push", "session", sid_a)[0] == 0

    real_build = fork_ops.build_fork_header
    calls: list = []

    def _spy(*args, **kwargs):
        calls.append(args[1])
        return real_build(*args, **kwargs)

    monkeypatch.setattr(fork_ops, "build_fork_header", _spy)
    code, out, err = _run(capsys, "fork", "session", sid_a)
    assert code == 0, err
    assert calls == [sid_a]


def test_c3_b_retry_limit_is_exactly_three(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(fork_ops, "_read_session_md", lambda *a: ({"agora": {"raw": {"layout": "segments-v1"}}}, "body"))
    monkeypatch.setattr(store, "require_usable_raw", lambda hdr: None)
    def fail(*args):
        calls.append(1)
        raise store.StoreError("rotated")
    monkeypatch.setattr(fork_ops, "_read_matching_raw", fail)
    with pytest.raises(store.StoreError, match="rotated"):
        fork_ops.read_consistent_snapshot(store.Paths.from_env(), "A", continuing=True, drive=object())
    assert len(calls) == 4
