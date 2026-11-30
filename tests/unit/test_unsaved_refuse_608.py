import _guard  # noqa: F401  (T8: these helpers need isolation)

"""#608 PR-1: `continue` refuses to open an agent while its own interrupted record is unsaved.

Contract numbers are the design note's (docs/design-notes/608-recover-pending-open-path.md §9.9):
C-4 and C-8b/C-8c (refuse), C-5 (`_write_pending` never overwrites), C-15 (`--fork`),
C-16 (`--no-sync`), C-18 (the refused record is left alone). T-3 is the test kept from 1.4.
"""

import json
from pathlib import Path

import pytest

from agora import cli, store
from test_cli_sync import env, paths, run, _import, _record, _continue  # noqa: F401


def _unsaved(sid: str, source_id: str = "ses_a") -> Path:
    """An interrupted continue of `sid` as a crash leaves it: an unlocked pending record."""
    paths().pending.mkdir(parents=True, exist_ok=True)
    path = paths().pending / f"{sid.split(':')[1]}.json"
    path.write_text(json.dumps(_record(sid, source_id), ensure_ascii=False), encoding="utf-8")
    return path


def _fail_once(monkeypatch, name: str, message: str) -> None:
    """`cli.<name>` raises once, then behaves as before - the first step of a finish that fails."""
    real = getattr(cli, name)
    state = {"failed": False}

    def flaky(*args, **kwargs):
        if not state["failed"]:
            state["failed"] = True
            raise RuntimeError(message)
        return real(*args, **kwargs)

    monkeypatch.setattr(cli, name, flaky)


def _c8b(ulid: str, reason: str, path) -> str:
    return (f"[agora] session agora:{ulid} 有中斷的接續還沒補存，先不開啟（原因：{reason}）。"
            f"排除原因後重跑 continue，或開新對話（不接續這個 session）。記錄在 {path}，不要刪")


def _c8c(ulid: str, path) -> str:
    return (f"[agora] session agora:{ulid} 有中斷的接續還沒補存，先不開啟（原因：帶了 --no-sync，這次沒有補存）。"
            f"請不帶 --no-sync 重跑 continue，或開新對話（不接續這個 session）。記錄在 {path}，不要刪")


def _pending_names() -> set[str]:
    return {p.name for p in paths().pending.iterdir()} if paths().pending.exists() else set()


# ---- T-3 (C-4, C-8b, C-10): the target's own finish fails → no agent, record as it was ------

def test_t3_own_unsaved_record_refuses_the_open(env, capsys, monkeypatch):
    """1.4 reproduced: the finish of the target's own record fails once. Before #608 the open
    went on, launched an agent and overwrote the record. Now it refuses."""
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    path = _unsaved(a)
    before = path.read_bytes()
    _fail_once(monkeypatch, "_final_write", "模擬補存失敗")

    code, out, err = _continue(capsys, a)

    assert env.launched == [], err
    assert code == cli.EXIT_ERROR == 2, err
    assert path.read_bytes() == before
    assert err.splitlines()[-1] == _c8b(ulid, "模擬補存失敗", path), err


# ---- T-3f (C-15): --fork is refused for an unlocked source record, goes on for a held one ---

def test_t3f_fork_refuses_an_unlocked_source_record(env, capsys, monkeypatch):
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    path = _unsaved(a)
    before = path.read_bytes()
    _fail_once(monkeypatch, "_final_write", "模擬補存失敗")

    code, out, err = _continue(capsys, a, "--fork")

    assert env.launched == [], err
    assert code == cli.EXIT_ERROR == 2, err
    assert path.read_bytes() == before
    assert err.splitlines()[-1] == _c8b(ulid, "模擬補存失敗", path), err


def test_t3f_fork_goes_on_when_the_source_record_is_held(env, capsys):
    """C-15 other half: a source record that another run holds is a run in progress - fork as before."""
    import fcntl
    _, a, _ = _import(capsys)
    path = _unsaved(a)
    holder = open(path)
    fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        code, out, err = _continue(capsys, a, "--fork")
    finally:
        holder.close()
    assert code == 0, err
    assert len(env.launched) == 1, err


# ---- T-3n (C-16): --no-sync refuses with the C-8c text, with and without --fork -------------

@pytest.mark.parametrize("extra", [(), ("--fork",)], ids=["plain", "fork"])
def test_t3n_no_sync_refuses_with_c8c(env, capsys, extra):
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    path = _unsaved(a)
    before = path.read_bytes()

    code, out, err = _continue(capsys, a, "--no-sync", *extra)

    assert env.launched == [], err
    assert code == cli.EXIT_ERROR == 2, err
    assert path.read_bytes() == before
    assert err.splitlines()[-1] == _c8c(ulid, path), err
    assert "排除原因後重跑" not in err, err


# ---- T-4 (C-4): pending_kept (target unknown, sync fails) refuses too ----------------------

def test_t4_pending_kept_refuses_the_open(env, capsys, monkeypatch):
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    path = _unsaved(a)
    before = path.read_bytes()
    monkeypatch.setattr(cli, "_lost_in_cloud", lambda *args, **kwargs: True)

    def broken_sync(*args, **kwargs):
        raise store.StoreError("network down")

    monkeypatch.setattr(store, "sync", broken_sync)

    code, out, err = _continue(capsys, a)

    assert env.launched == [], err
    assert code == cli.EXIT_ERROR == 2, err
    assert path.read_bytes() == before
    assert err.splitlines()[-1] == _c8b(ulid, "目標的狀態這次確認不了", path), err


# ---- T-5 (C-5): _write_pending never overwrites an unlocked record ------------------------

def test_t5_write_pending_never_overwrites(env, capsys):
    _, a, _ = _import(capsys)
    path = _unsaved(a)
    before = path.read_bytes()

    with pytest.raises(store.StoreError) as exc:
        cli._write_pending(paths(), _record(a))

    assert str(exc.value) == f"session {a} 已有一筆還沒補存的接續記錄，不覆寫：{path}"
    assert path.read_bytes() == before
    assert not list(paths().pending.glob("*.json.tmp")), "the tmp this call made must be cleaned up"


# ---- T-12 (C-18): a refused record is not touched, for the three refusals -----------------

@pytest.mark.parametrize("extra,failing", [
    ((), "_collect_new"),
    (("--fork",), "_collect_new"),
    (("--no-sync",), None),          # no finish runs under --no-sync, so nothing can fail here
], ids=["plain", "fork", "no-sync"])
def test_t12_refused_record_is_not_touched(env, capsys, monkeypatch, extra, failing):
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    path = _unsaved(a)
    before = path.read_bytes()
    names_before = _pending_names()
    if failing:
        _fail_once(monkeypatch, failing, "模擬收集失敗")

    code, out, err = _continue(capsys, a, *extra)

    assert env.launched == [], err
    assert code == cli.EXIT_ERROR == 2, err
    assert path.read_bytes() == before
    assert _pending_names() == names_before, "nothing renamed, deleted or created in pending/"
    expected = _c8c(ulid, path) if "--no-sync" in extra else _c8b(ulid, "模擬收集失敗", path)
    assert err.splitlines()[-1] == expected, err


# ---- T-13 (C-19): recover_pending(report=…) returns the reason and changes nothing else ----

def _other(env, capsys, i: int = 0) -> str:
    ext = f"ses_o{i}"
    env.sessions[ext] = [f"其他問題 {i}", f"其他回答 {i}"]
    code, sid, err = run(capsys, "import", "session", "--external-session-id", ext, "--agent", "opencode")
    assert code == 0, err
    return sid


@pytest.mark.parametrize("report_to_target", [True, False], ids=["report", "no-report"])
def test_t13_report_names_only_the_reason(env, capsys, monkeypatch, report_to_target):
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    b = _other(env, capsys)
    path_a = _unsaved(a)
    before_a = path_a.read_bytes()
    path_b = _unsaved(b, "ses_o0")
    real = cli._final_write

    def fail_for_a(run_obj, agent):
        if run_obj.target == a:
            raise RuntimeError("模擬補存失敗")
        return real(run_obj, agent)

    monkeypatch.setattr(cli, "_final_write", fail_for_a)
    capsys.readouterr()

    reason = cli.recover_pending(paths(), report=ulid if report_to_target else None)
    err = capsys.readouterr().err

    assert reason == ("模擬補存失敗" if report_to_target else None)
    assert path_a.read_bytes() == before_a, "the failed record stays as it was"
    assert not path_b.exists(), "the other record is finished whether or not it is reported"
    assert err.splitlines()[0] == f"[agora] 補存 {ulid} 失敗，下次再試：模擬補存失敗", err


def test_t13_success_returns_none(env, capsys):
    _, a, _ = _import(capsys)
    path = _unsaved(a)
    assert cli.recover_pending(paths(), report=a.split(":")[1]) is None
    assert not path.exists()


def test_t13_notice_only_returns_none(env, capsys):
    _, a, _ = _import(capsys)
    path = _unsaved(a)
    assert cli.recover_pending(paths(), notice_only=True, report=a.split(":")[1]) is None
    assert path.exists()
