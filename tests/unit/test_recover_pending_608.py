import _guard  # noqa: F401  (T8: these helpers need isolation)

"""#608 investigation: what opening a session costs on Drive, per situation (record only).

Every number here is the CURRENT behaviour. Where a case says "#608 wants 0", the assert
pins today's count so a later change shows up as a diff, and the comment says what the
design should bring it down to. Nothing under src/ is changed by this file.

Counting is done on the fake rclone's calls.log (one JSON argv list per call):
  full          `lsjson gdrive:sessions -R …`   the whole recursive listing
  directed      `lsjson gdrive:sessions/<ulid>` one folder look
  lsjson_other  any other lsjson
  other         copy/copyto/… (uploads, downloads, mkdir)

Setup order matters: every `agora …` command runs `recover_pending` first (cli.main), so
all other sessions are imported BEFORE any pending record is left behind - otherwise the
next import would finish the record during setup and the measured open would see none.
"""

import json
from collections import Counter

import pytest

from agora import cli
from test_cli_sync import env, claude_lab, run, paths, _import, _record, _stage_rescue  # noqa: F401


@pytest.fixture(autouse=True)
def inline_upload(monkeypatch):
    # Uploads finish in the foreground, so a call count is not split between this process and
    # a background uploader that may or may not have run yet.
    monkeypatch.setenv("AGORA_UPLOAD", "inline")


@pytest.fixture
def calls_log(tmp_path):
    return tmp_path / "calls.log"       # fake_rclone writes $FAKE_REMOTE/../calls.log; FAKE_REMOTE = tmp_path/remote


def _kind(argv: list) -> str:
    if "lsjson" not in argv:
        return "other"
    i = argv.index("lsjson")
    target = argv[i + 1] if i + 1 < len(argv) else ""
    if target == "gdrive:sessions":
        return "full" if "-R" in argv else "flat"
    if target.startswith("gdrive:sessions/"):
        return "directed"
    return "lsjson_other"


def _measure(calls_log, action) -> Counter:
    calls_log.write_text("")
    action()
    lines = [json.loads(x) for x in calls_log.read_text().splitlines() if x.strip()]
    return Counter(_kind(argv) if "lsjson" in argv else "other" for argv in lines)


def _open_target(capsys, monkeypatch, sid):
    """Open the session the way a user would, and stop where the agent would start.

    Everything `agora continue` does before the launch boundary is measured: the
    recover_pending call in `main`, the seen_current fast path, and any sync that follows.
    """
    def stop_at_launch(paths_, state):
        raise KeyboardInterrupt("launch boundary")
    monkeypatch.setattr(cli, "_start_child", stop_at_launch)
    code, _, err = run(capsys, "continue", "session", sid, "--agent", "opencode", "--dir", "/tmp",
                       "--sync-period", "0.005")
    assert code == 130, err


def _other_session(env, capsys, i: int) -> str:
    ext = f"ses_o{i}"
    env.sessions[ext] = [f"其他問題 {i}", f"其他回答 {i}"]
    code, sid, err = run(capsys, "import", "session", "--external-session-id", ext, "--agent", "opencode")
    assert code == 0, err
    return sid


def _leave_pending(sid: str, source_id: str = "ses_a") -> None:
    paths().pending.mkdir(parents=True, exist_ok=True)
    (paths().pending / f"{sid.split(':')[1]}.json").write_text(
        json.dumps(_record(sid, source_id), ensure_ascii=False), encoding="utf-8")


# ---- (a)–(e): the situations, each measured on the FIRST open after the setup -----------

def test_a_no_pending_first_open(env, capsys, monkeypatch, calls_log):
    """(a) nothing pending anywhere; first open of the target."""
    _, target, _ = _import(capsys)
    counts = _measure(calls_log, lambda: _open_target(capsys, monkeypatch, target))
    print("\n(a)", dict(counts))
    # Import already leaves the target verified locally, so the first open takes the fast path:
    # one directed look, no whole listing. #608 wants full == 0 here too.
    assert counts == Counter({"directed": 1}), counts


def test_b_target_has_its_own_pending_first_open(env, capsys, monkeypatch, calls_log):
    """(b) the target itself has a leftover pending record (its own interrupted continue)."""
    _, target, _ = _import(capsys)
    _leave_pending(target)
    counts = _measure(calls_log, lambda: _open_target(capsys, monkeypatch, target))
    print("\n(b)", dict(counts))
    # #608 wants full == 0 here - and PR-3 (C-13) gets it there. recover_pending finishes the
    # target's own record. Since PR-2 (C-3) _lost_in_cloud settles "is it there" with one
    # directed look, so one listing became a look (4→3 full, 1→2 directed). PR-2 (C-2) then
    # confirms the finished record with one directed look instead of a whole listing, and
    # (C-3) the update's `ids_after` becomes one `lsjson … --dirs-only` (the ids used to ride
    # on that listing): 3→2 full, 2→3 directed, one flat. PR-3 (C-13) drops the two pre-copy
    # listings of that finished update too: two more looks at the same folder and a second
    # flat listing (`ids_before`). So the round is 0 full, 5 directed (existence, the two
    # pre-copy checks, that confirmation, and the open's own look), 2 flat and 2 copies -
    # pinned whole, not only the two keys the earlier round looked at.
    assert counts == Counter({"directed": 5, "other": 2}), counts   # #1069 C-3: no --dirs-only, the file IDs come with the looks
    assert counts.get("full", 0) == 0, counts


@pytest.mark.parametrize("n_other", [1, 5])
def test_c_other_sessions_pending_first_open(env, capsys, monkeypatch, calls_log, n_other):
    """(c) other sessions each have a leftover pending record: 1 or 5 of them."""
    _, target, _ = _import(capsys)
    others = [_other_session(env, capsys, i) for i in range(n_other)]
    for i, sid in enumerate(others):
        _leave_pending(sid, f"ses_o{i}")
    counts = _measure(calls_log, lambda: _open_target(capsys, monkeypatch, target))
    print(f"\n(c{n_other})", dict(counts))
    # #608 already gives full == 0 here (C-1): an opening continue leaves the other sessions'
    # records alone (only counted by the lock probe), so nothing is finished and nothing listed.
    assert counts == Counter({"directed": 1}), counts


def test_d_other_session_in_outbox_first_open(env, capsys, monkeypatch, calls_log):
    """(d) another session has a staged rescue still in the outbox (not yet uploaded)."""
    _, target, _ = _import(capsys)
    other = _other_session(env, capsys, 0)
    _stage_rescue(other)
    counts = _measure(calls_log, lambda: _open_target(capsys, monkeypatch, target))
    print("\n(d)", dict(counts))
    # #608 wants full == 0 here. Nothing pending, so recover_pending should not list; the outbox
    # entry belongs to another session and the target's fast path does not look at it.
    assert counts["full"] == 0, counts


def test_e_trash_queue_other_session_first_open(env, capsys, monkeypatch, calls_log):
    """(e) another session is queued for the Drive trash (deleted here, not moved yet)."""
    _, target, _ = _import(capsys)
    other = _other_session(env, capsys, 0)
    paths().trash_queue.mkdir(parents=True, exist_ok=True)
    (paths().trash_queue / other.split(":")[1]).write_text("", encoding="utf-8")
    counts = _measure(calls_log, lambda: _open_target(capsys, monkeypatch, target))
    print("\n(e)", dict(counts))
    # #608 wants full == 0 here. The trash queue is read locally; nothing in recover_pending
    # reads it, so this should match (a).
    assert counts["full"] == 0, counts


# ---- (f): the fast path (#602 seen_current) hit and miss, each once ---------------------

def test_f_fast_path_hit(env, capsys, monkeypatch, calls_log):
    """(f) hit: the target was already verified by an earlier open; nothing else is pending."""
    _, target, _ = _import(capsys)
    _open_target(capsys, monkeypatch, target)       # warm, not measured
    counts = _measure(calls_log, lambda: _open_target(capsys, monkeypatch, target))
    print("\n(f-hit)", dict(counts))
    # #608 wants full == 0 here. The directed look is the only Drive read the fast path should need.
    assert counts["full"] == 0, counts
    assert counts["directed"] == 1, counts


def test_f_fast_path_miss(env, capsys, monkeypatch, calls_log):
    """(f) miss: the local mirror of the target is gone, so seen_current gives up at once."""
    _, target, _ = _import(capsys)
    _open_target(capsys, monkeypatch, target)       # warm, not measured
    (paths().mirror / target.split(":")[1] / "session.md").unlink()
    counts = _measure(calls_log, lambda: _open_target(capsys, monkeypatch, target))
    print("\n(f-miss)", dict(counts))
    # Miss goes to the pre-write refresh (#824: `refresh_one`; before that it was a throttled whole round): one directed
    # look and one download of that session.md (the mirror comes back), then the final write's
    # _lost_in_cloud (_write_target) answers with one directed look (PR-2, C-3).
    assert counts == Counter({"directed": 2, "other": 1}), counts


@pytest.mark.parametrize("fail_reexport", [False, True])
def test_1096_recovery_reexports_after_import(claude_lab, capsys, monkeypatch, fail_reexport):
    from agora import header as h, store
    from agora.agents import claude
    from test_cli_sync import CL_SID, _import_claude, header_of, document_of

    aid = _import_claude(capsys)
    p = paths()
    record = {'agora_id': aid, 'agent': 'claude', 'dir': str(claude_lab['work']),
              'agent_session_id': CL_SID, 'before_count': 0,
              'parent': {'id': aid, 'raw_md5': h.agora_of(header_of(aid))['raw']['md5']}}
    pending, lock = cli._write_pending(p, record)
    lock.close()
    path = claude.find_jsonl(CL_SID, claude_lab['work'])
    with path.open('a') as f:
        f.write('{"type":"user","message":{"role":"user","content":"before recovery"}}\n')
    collect = cli._collect_new
    seen = []

    def interleaved(run, agent):
        if seen and fail_reexport:
            raise claude.AgentError("re-export failed")
        result = collect(run, agent)
        if not seen:
            seen.append(True)
            with path.open('a') as f:
                f.write('{"type":"user","message":{"role":"user","content":"recovery latest"}}\n')
            cli._import_one(agent, CL_SID, {}, p, store.Index(p))
        return result

    monkeypatch.setattr(cli, '_collect_new', interleaved)
    cli.recover_pending(p)
    assert seen and pending.exists() == fail_reexport
    assert 'recovery latest' in document_of(aid)
