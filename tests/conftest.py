"""Shared test guard: no test may read the user's real sessions.

Every test gets a fresh HOME and agora state directories, so code that
reaches for ~/.claude or ~/.local/share/opencode finds an empty folder
instead of the user's real sessions (design.md section 7).
"""

from __future__ import annotations

import _guard  # noqa: F401  (T8: refuse to run at all outside an isolated pytest)
import contextlib
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys

import pytest

REPO = Path(__file__).resolve().parent.parent

# The probe and the integration tests share one definition of "is this opencode
# 2.x?", so the guard and the skips cannot disagree (tasks 1.10/1.11).
sys.path.insert(0, str(Path(__file__).resolve().parent / "fakes"))
import opencode_noninteractive as _agent  # noqa: E402

# The token `_guard` reads to tell "a pytest run that has this conftest" from "a pytest run
# of a test file kept outside the repository", where pytest loads no conftest and nothing is
# isolated (T8). A test's own subprocess inherits this together with the temporary HOME that
# `isolated_home` sets, so it is under the same isolation; a pytest run of a file somewhere
# else has neither. Set at import time, never in the user's shell. It is a marker of origin,
# not a pass: on its own `_guard` still requires the four directories to point at temporary
# ones, because this token can be exported by hand or ride along in a copied environment.
os.environ["AGORA_TESTS_ISOLATED"] = "1"


def _real_env() -> dict:
    """The environment the user's own opencode store lives in."""
    home = pwd.getpwuid(os.getuid()).pw_dir
    env = {**os.environ, "HOME": home, "PWD": str(REPO)}
    for var in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        env.pop(var, None)
    return env


def _opencode_guard_style() -> list[str]:
    """The server context the installed opencode's session commands need."""
    return (_agent.session_export_supported() and ["--standalone"]) or []


def _session_list() -> subprocess.CompletedProcess:
    """The one call the repo-clean guard makes, kept whole so a test can fake it:
    `opencode session list [--standalone] --format json` in this repository."""
    return subprocess.run(["opencode", "session", "list", *_opencode_guard_style(),
                           "--format", "json"],
                          cwd=str(REPO), env=_real_env(), capture_output=True, text=True)


def _session_ids_from(proc: subprocess.CompletedProcess, command: str) -> set[str]:
    """The ids that call reported - or a failure, never an empty set.

    A call that failed says so out loud: returning an empty set here is exactly
    the silent blindness review M5 found (on 2.x the 1.x flags differ, the exit
    code is non-zero, and a guard that shrugs is no guard).
    """
    if proc.returncode != 0:
        pytest.fail(f"{command} 失敗，護欄沒辦法確認 repo 目錄是乾淨的："
                    f"{(proc.stderr or '').strip()[-200:]}")
    try:
        rows = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError as e:
        pytest.fail(f"{command} 的輸出不是 JSON：{e}")
    return {row["id"] for row in rows if isinstance(row, dict) and row.get("id")}


def _repo_session_ids() -> set[str]:
    """Ids of the opencode sessions that belong to this repository, and nothing
    else: `session list` is scoped to the project directory. Only ids are kept -
    no titles, no transcripts.

    A 2.x opencode needs a server context of its own for every call, and a private
    one (`--standalone`) is the point of that - without it the command looks for
    the user's managed service. The 1.x spelling of both commands has no such flag.
    """
    return _session_ids_from(_session_list(), "opencode session list")


@pytest.fixture(autouse=True)
def repo_project_stays_clean(request):
    """An integration test must not add a session to this repository.

    opencode files a session under the project of `$PWD`, and `agora continue`
    without `--dir` runs wherever the user is - for a checkout that is the repo,
    i.e. the user's real opencode database. That is not hypothetical: the
    acceptance checklist's `agora continue-session <merge id> --agent opencode`
    had no `--dir`, and it left an injected session titled 「Agora 接續（閱讀版）」
    here. So count before and after, and on a mismatch say which ids appeared,
    delete them one at a time, and fail.
    """
    if "integration" not in request.keywords or shutil.which("opencode") is None:
        yield
        return
    before = _repo_session_ids()
    yield
    added = _repo_session_ids() - before
    if not added:
        return
    style = _opencode_guard_style()
    undeleted: list[str] = []
    for session_id in sorted(added):
        proc = subprocess.run(["opencode", "session", "delete", session_id, *style],
                              cwd=str(REPO), env=_real_env(), capture_output=True)
        if proc.returncode != 0:
            undeleted.append(f"{session_id}（{(proc.stderr or b'').decode('utf-8', 'replace').strip()[-120:]}）")
    leftover = f"；這些沒刪掉：{'、'.join(undeleted)}" if undeleted else ""
    pytest.fail("整合測試在 repo 目錄留下 opencode session（已刪掉，請找出是哪條指令"
                f"忘了 --dir）：{', '.join(sorted(added))}{leftover}")


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch, request):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AGORA_CLAUDE_HOME", str(home))
    monkeypatch.setenv("AGORA_CODEX_HOME", str(tmp_path / "codex-home"))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setenv("AGORA_CONFIG", str(tmp_path / "config"))
    monkeypatch.setenv("AGORA_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("AGORA_STATE_DIR", str(tmp_path / "state"))
    # Angareion reads nothing but these three (change angareion-v0, tasks 1.2):
    # point them at the temporary directory so no test can reach the real
    # ~/.config/angareion or the real token.
    monkeypatch.setenv("ANGAREION_CONFIG", str(tmp_path / "angareion" / "config.json"))
    monkeypatch.setenv("ANGAREION_STATE_DIR", str(tmp_path / "angareion-state"))
    monkeypatch.setenv("ANGAREION_TOKEN_FILE", str(tmp_path / "angareion" / "token"))
    # The environment's seat wins over config.json's identity (#210): an outer shell
    # that exports ANGAREION_IDENTITY would otherwise be the identity every test
    # reads, so drop it here along with the other inherited knobs. A test that needs
    # a seat sets it again with monkeypatch.setenv.
    monkeypatch.delenv("ANGAREION_IDENTITY", raising=False)
    # The pmo settings and state live wherever PMO_SKILL_CONFIG / PMO_SKILL_STATE_DIR
    # say (design §3.4); an outer shell that exports them would otherwise point a
    # test at the person's real files. A test that needs them sets them again.
    monkeypatch.delenv("PMO_SKILL_CONFIG", raising=False)
    monkeypatch.delenv("PMO_SKILL_STATE_DIR", raising=False)
    # #653: aicomm's local spool. Its default is under HOME (already temporary), but an
    # outer AICOMM_SPOOL_DIR would point every test at the person's real spool; drop it
    # and name this test's own directory instead. A test that wants another path sets it.
    monkeypatch.setenv("AICOMM_SPOOL_DIR", str(tmp_path / "aicomm-spool"))
    # #242: the child process inherits os.environ (and --harness-file merges into
    # the inherited value), so an outer OPENCODE_CONFIG_CONTENT would leak into
    # every test; drop it here the same way. A test that needs it sets it again with monkeypatch.setenv.
    monkeypatch.delenv("OPENCODE_CONFIG_CONTENT", raising=False)
    # opencode finds its database through XDG_* too; never let a unit test reach it (OC11).
    for var in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(var, raising=False)
    # #952: timing and tuning knobs that change what a unit test sees when the outer shell sets
    # them (test_sync_throttle fails with AGORA_SYNC_THROTTLE_SECONDS=600, and the review's table
    # showed the others flip tests too): the sync throttle (#863), the stale-index warning (#611),
    # the rclone retry and timeout budgets, the look timeouts, the raw chunk size and orphan grace,
    # the write-back and push deadlines, the edit-lock and lease settle waits, the upload yield,
    # the round, summarize and opencode timeouts, the folder name, the pinned clock (AGORA_NOW)
    # and the opencode model. A test that wants one sets it again with monkeypatch.setenv.
    # The list is mirrored in tests/unit/test_isolation_952.py; change both together.
    for var in (
        "AGORA_SYNC_THROTTLE_SECONDS", "AGORA_STALE_SYNC_MINUTES",
        "AGORA_BACKOFF_BASE_SECONDS", "AGORA_BACKOFF_MAX_SECONDS",
        "AGORA_RCLONE_RETRIES", "AGORA_RCLONE_LOW_LEVEL_RETRIES", "AGORA_RCLONE_CALL_TIMEOUT_SECONDS",
        "AGORA_LOOK_TIMEOUT_SECONDS", "AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS",
        "AGORA_MISSING_LOOKS", "AGORA_MISSING_LOOK_SECONDS", "AGORA_REMOTE_DEADLINE_SECONDS",
        "AGORA_RAW_CHUNK", "AGORA_RAW_ORPHAN_GRACE",
        "AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS", "AGORA_PUSH_DEADLINE_SECONDS",
        "AGORA_EDIT_LOCK_TIMEOUT", "AGORA_LEASE_SETTLE",
        "AGORA_ORPHAN_GRACE", "AGORA_UPLOAD_YIELD_SECONDS",
        "AGORA_ROUND_TIMEOUT", "AGORA_SUMMARIZE_TIMEOUT", "AGORA_OPENCODE_TIMEOUT",
        "AGORA_FOLDER_NAME", "AGORA_NOW", "AGORA_OPENCODE_MODEL",
    ):
        monkeypatch.delenv(var, raising=False)
    # #826 PR-H: who a lease says we are (owner and host) comes from these two; an outer shell
    # (a sidecar-managed agent has them set) must not decide what a test sees. A test that
    # needs them sets them again with monkeypatch.setenv.
    for var in ("AGORA_LEASE_HOST", "AGORA_LEASE_OWNER"):
        monkeypatch.delenv(var, raising=False)
    # #366: fixtures build throwaway repos and push to refs/heads/main in them. A
    # worker's /etc/gitconfig sets core.hooksPath to hooks that refuse that push, so
    # keep every git a test starts off the machine's system and user config. The
    # variables ride along in the inherited environment to every subprocess, and on a
    # developer machine without such hooks they change nothing (the temporary HOME
    # already hides ~/.gitconfig). Tests that need identity pass it per command.
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    if "integration" not in request.keywords:
        # Unit tests want Drive to have the session by the time the command returns,
        # so uploads run in the foreground instead of in a background process
        # (change local-first-writes, design「測試開關」). Integration tests want the
        # real detached uploader, so they keep the default.
        monkeypatch.setenv("AGORA_UPLOAD", "inline")
        # #870: a due plain `search` syncs in the foreground, so a unit test sees what Drive has when it returns.
        monkeypatch.setenv("AGORA_SYNC", "inline")
        # A unit test that forgets its fake agent fails loudly instead of running the real one.
        # #954: always set, never inherited - an outer shell's AGORA_*_CMD would otherwise be the
        # real agent a unit test runs (the same rule as AGORA_AGY_HOME below). A test that wants
        # its fake sets it again with monkeypatch.setenv.
        monkeypatch.setenv("AGORA_OPENCODE_CMD", "/nonexistent/opencode")
        monkeypatch.setenv("AGORA_CLAUDE_CMD", "/nonexistent/claude")
        monkeypatch.setenv("AGORA_AGY_CMD", "/nonexistent/agy")
        # #956: memrecall's external commands. Always set/cleared, never inherited; a test that
        # wants a fake sets it again with monkeypatch.
        monkeypatch.setenv("MEMRECALL_AGORA_CMD", "/nonexistent/agora")
        monkeypatch.delenv("MEMRECALL_CREDSCAN_CMD", raising=False)
        # #961: memrecall's other environment knobs (per-run budget, state directory, index scope).
        # Always cleared in unit tests so an outer shell cannot override them; a test that wants
        # one sets it again with monkeypatch.setenv.
        for var in ("MEMRECALL_MAX_SHOW_PER_RUN", "MEMRECALL_STATE_DIR", "MEMRECALL_INDEX_SCOPE"):
            monkeypatch.delenv(var, raising=False)
        # #954: the rclone that Drive calls run, and the Claude projects folder the credscan reads.
        # Unset, rclone falls back to whatever `rclone` is on PATH (the real Drive), and an outer
        # AGORA_CLAUDE_PROJECTS would point the credscan at the real sessions, so a unit test that
        # forgets its fake would reach them. Always set here, never inherited.
        monkeypatch.setenv("AGORA_RCLONE", "/nonexistent/rclone")
        monkeypatch.setenv("AGORA_CLAUDE_PROJECTS", str(tmp_path / "claude-projects"))
        # Belt and braces for agy (#26 PR2b review N8): a test that forgets the
        # agy_home fixture still writes under tmp_path, never the real
        # ~/.gemini/antigravity-cli. Always set, not inherited from the outer
        # shell (review N6): this is a directory tests write to; a test that
        # wants its own path sets it on top.
        monkeypatch.setenv("AGORA_AGY_HOME", str(tmp_path / "agy-home"))
    return home


@pytest.fixture(autouse=True)
def index_connections_are_closed():
    """#823: a `store.Index` this test opened is closed when the test ends.

    A sqlite connection to `cache/index.sqlite` is cyclic garbage: dropping the
    `Index` leaves its descriptors (the file, -wal, -shm) open until a full
    `gc.collect()`, not until the last reference goes. One `tests/unit` run is one
    process with twelve thousand tests and two or three `Index` each, so the count
    climbs for the whole run; at 1024 descriptors `select()` refuses the number at
    all (that is how the C-28 helper in test_memrecall_pr3b.py failed, #818/#823).
    Closing what this test opened keeps it flat, and the object is finished with
    by then: fixtures set up after this one tear down before it.

    Not covered: an `Index()` whose constructor raises is not recorded (it is only
    recorded once the constructor returns), so its descriptors are left to the gc.
    Recording it before the call was tried and breaks tests that make the
    constructor fail on purpose (test_index_ioerr_886), so it stays as it is (#823).
    """
    from agora import store as agora_store

    original = agora_store.Index.__init__
    opened: list[agora_store.Index] = []

    def tracking_init(self, *args, **kwargs):
        original(self, *args, **kwargs)
        opened.append(self)     # held so it cannot be collected before teardown: `db` is what is closed

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(agora_store.Index, "__init__", tracking_init)
        try:
            yield
        finally:
            for index in opened:
                with contextlib.suppress(Exception):
                    index._drop_connection()
