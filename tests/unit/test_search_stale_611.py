"""#611 PR-3：`agora search --no-sync` 的陳舊告警.

設計 docs/design-notes/611-recall-search-cost.md §3.2（v10）的契約 C-1…C-7 對應到
T-1…T-8：

  T-1 C-1  太久（無條件進位）       T-2 C-2  從未同步
  T-3 C-3  邊界與未來時戳           T-4 C-4  只有 `search --no-sync` 印
  T-5 C-5  壞門檻值退回預設         T-6 C-6  只讀、只寫 stderr
  T-7 C-7  與待補記錄提示並存       T-8      門檻設定真的生效

狀態檔由測試直接寫；時間用 `AGORA_NOW` 釘住，所以「剛好 15 分鐘」不會因浮點誤差變成紅燈。
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import json
import sys
from pathlib import Path

import pytest

from agora import cli, store
from agora import header as h

FAKE_RCLONE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"

#: 所有測試共用的「現在」；寫進 `last-sync` 的時戳都以它為基準。
PIN = 1790000000.0

PREFIX = "[agora] 本機索引"
LONG = PREFIX + "上次同步在 {n} 分鐘前（超過 {m} 分鐘），結果可能落後；請確認有定期同步的更新者"
NEVER = PREFIX + "從未同步，結果可能不是最新；請確認有定期同步的更新者"
FUTURE = PREFIX + "的同步時戳在未來（時鐘不對？），結果可能不是最新；請確認有定期同步的更新者"

ROW_KEYS = {"id", "agent", "relation", "tags", "updated_at", "conversation_date",
            "title", "description", "locked", "locked_by", "in_outbox", "missing_in_cloud",
            "lock_authority", "checked_at",      # #695 C-9: the lock authority fields
            "parents", "created_at"}                 # #738 PR-0: lineage and creation time


@pytest.fixture
def remote(tmp_path, monkeypatch):
    """A fake Drive whose every call is logged, so「沒有叫 rclone」可以驗證。"""
    remote = tmp_path / "remote"
    remote.mkdir()
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE_RCLONE} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    return remote


@pytest.fixture
def paths(monkeypatch):
    monkeypatch.setenv("AGORA_NOW", str(PIN))
    return store.Paths.from_env()


def _stamp(paths, seconds_ago):
    stamp = paths.state / "last-sync"
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_text(str(PIN - seconds_ago))
    return stamp


def _staged(paths, title="CSV 規劃"):
    """One session in the local index, still in the outbox (no upload needed)."""
    ulid = h.new_ulid()
    hdr = {"type": "Session", "title": title, "description": "d", "tags": ["role:R"],
           "id": f"agora:{ulid}", "refs": [], "case": None,
           "agora": {"header": 2, "created_at": "2026-10-01T09:00:00Z",
                     "updated_at": "2026-10-20T09:00:00Z", "relation": "import",
                     "parents": [],
                     "source": {"agent": "opencode", "session_id": f"ses_{ulid}",
                                "created_at": "2026-10-01T09:00:00Z"}}}
    folder = store.stage(paths, hdr, "## user\nhello\n", b'{"x": 1}')
    store.remember(paths, folder)
    return hdr["id"]


def run(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def _lines(err):
    return err.splitlines()


def test_T1_C1_too_long_prints_the_ceiling_minutes_and_keeps_stdout(remote, paths, capsys):
    """C-1: age > M → one line; `<N>` is the age in minutes rounded up; stdout is untouched."""
    _staged(paths)
    _stamp(paths, 30)                              # 對照組：30 秒前
    code0, text0, err0 = run(capsys, "search", "session", "--no-sync")
    code0j, json0, err0j = run(capsys, "search", "session", "--json", "--no-sync")
    assert code0 == code0j == 0
    assert PREFIX not in err0 and PREFIX not in err0j

    _stamp(paths, 16 * 60)                         # 16 分鐘前
    code, text, err = run(capsys, "search", "session", "--no-sync")
    codej, doc, errj = run(capsys, "search", "session", "--json", "--no-sync")
    assert code == codej == 0
    assert LONG.format(n=16, m=15) in _lines(err)
    assert LONG.format(n=16, m=15) in errj
    assert text == text0, "stdout 與沒有這一行時完全相同"
    assert doc == json0, "--json 的 stdout 也完全相同"

    _stamp(paths, 15.4 * 60)                       # 15.4 分鐘 → 印 16（無條件進位）
    code2, _, err2 = run(capsys, "search", "session", "--json", "--no-sync")
    assert code2 == 0 and LONG.format(n=16, m=15) in err2


@pytest.mark.parametrize("content", [None, "", "abc", "nan", "inf", "1e400"])
def test_T2_C2_never_synced_says_so(remote, paths, capsys, content):
    """C-2: missing, empty, not a number, nan/inf (including the 1e400 overflow) → never synced."""
    stamp = _stamp(paths, 0)
    if content is None:
        stamp.unlink()
    else:
        stamp.write_text(content)

    code, out, err = run(capsys, "search", "session", "--json", "--no-sync")
    assert code == 0
    assert NEVER in _lines(err)
    assert out.strip() == "[]"
    assert any(line.startswith(PREFIX) for line in _lines(err))


def test_T3_C3_boundary_is_silent_and_a_future_stamp_is_not(remote, paths, capsys):
    """C-3: 0 ≤ age ≤ M (M included) is silent; a future stamp is not."""
    _stamp(paths, 15 * 60)                        # 剛好 15 分鐘：不印
    code, out, err = run(capsys, "search", "session", "--json", "--no-sync")
    assert code == 0 and PREFIX not in err and out.strip() == "[]"

    _stamp(paths, 5 * 60)                         # 5 分鐘：不印
    code, out, err = run(capsys, "search", "session", "--json", "--no-sync")
    assert code == 0 and PREFIX not in err and out.strip() == "[]"

    _stamp(paths, -120)                           # 時戳在未來：印第三個字串，exit 0、stdout 不變
    code, out, err = run(capsys, "search", "session", "--json", "--no-sync")
    assert code == 0
    assert FUTURE in _lines(err)
    assert out.strip() == "[]"


def test_T4_C4_plain_search_does_not_print_even_when_the_stamp_stays_stale(
        remote, paths, capsys, monkeypatch):
    """C-4: with no readable Drive the stamp stays stale - and plain search still says nothing."""
    monkeypatch.setenv("AGORA_RCLONE", "/nonexistent/rclone")
    _stamp(paths, 60 * 60)
    monkeypatch.setenv("AGORA_STALE_SYNC_MINUTES", "abc")   # and it is not even read
    code, out, err = run(capsys, "search", "session")
    assert code == 0 and "連不上 Drive" in err
    assert PREFIX not in err
    assert "不是正整數" not in err
    assert store.sync_age(paths) >= 60 * 60, "離線降級不寫 last-sync，時戳確實還是舊的"


def test_T4_C4_strict_does_not_print_it(remote, paths, capsys, monkeypatch):
    """C-4: `--strict` is not this path either, and does not read the threshold."""
    (remote / "agora" / "sessions").mkdir(parents=True, exist_ok=True)
    _stamp(paths, 60 * 60)
    monkeypatch.setenv("AGORA_STALE_SYNC_MINUTES", "abc")
    code, out, err = run(capsys, "search", "session", "--strict")
    assert code == 0
    assert PREFIX not in err
    assert "不是正整數" not in err


def test_T4_C4_other_actions_do_not_print_it(remote, paths, capsys, monkeypatch):
    """C-4: `show` (and any other action) neither prints the line nor reads the setting."""
    agora_id = _staged(paths)
    _stamp(paths, 60 * 60)
    monkeypatch.setenv("AGORA_STALE_SYNC_MINUTES", "abc")
    code, out, err = run(capsys, "show", "session", agora_id, "--no-sync")
    assert code == 0
    assert PREFIX not in err
    assert "不是正整數" not in err


@pytest.mark.parametrize("bad", ["abc", "0", "-1", "1.5"])
def test_T5_C5_bad_threshold_falls_back_to_15_and_keeps_exit_0(remote, paths, capsys,
                                                               monkeypatch, bad):
    """C-5: a bad AGORA_STALE_SYNC_MINUTES prints one line, then the default 15 applies."""
    _stamp(paths, 20 * 60)
    monkeypatch.setenv("AGORA_STALE_SYNC_MINUTES", "15")
    code0, out0, err0 = run(capsys, "search", "session", "--json", "--no-sync")
    assert code0 == 0 and LONG.format(n=20, m=15) in err0
    assert "不是正整數" not in err0

    monkeypatch.setenv("AGORA_STALE_SYNC_MINUTES", bad)
    code, out, err = run(capsys, "search", "session", "--json", "--no-sync")
    assert code == 0, err
    assert out == out0, "召回照常，stdout 不變"
    setting = f"[agora] AGORA_STALE_SYNC_MINUTES={bad!r} 不是正整數，改用預設 15"
    assert setting in err
    assert LONG.format(n=20, m=15) in err, "退回預設 15 之後的判斷真的生效"
    assert err.index(setting) < err.index(PREFIX + "上次同步"), "設定行先印"


def test_T5_C5_empty_string_is_unset_and_prints_nothing(remote, paths, capsys, monkeypatch):
    """C-5: `''` is unset, like `_env_positive_int` - no setting line, default 15."""
    _stamp(paths, 20 * 60)
    monkeypatch.setenv("AGORA_STALE_SYNC_MINUTES", "")
    code, out, err = run(capsys, "search", "session", "--json", "--no-sync")
    assert code == 0 and "不是正整數" not in err
    assert LONG.format(n=20, m=15) in err


def test_T6_C6_it_only_reads(remote, paths, capsys):
    """C-6: no rclone call, last-sync untouched, and the two functions leave state alone."""
    _staged(paths)
    stamp = _stamp(paths, 16 * 60)
    before_bytes = stamp.read_bytes()
    before_mtime = stamp.stat().st_mtime_ns

    code, out, err = run(capsys, "search", "session", "--json", "--no-sync")
    assert code == 0 and LONG.format(n=16, m=15) in err
    assert stamp.read_bytes() == before_bytes
    assert stamp.stat().st_mtime_ns == before_mtime
    assert not (remote.parent / "calls.log").exists(), "告警路徑不叫 rclone"

    def state_snapshot():
        return {p.name: p.stat().st_mtime_ns for p in sorted(paths.state.iterdir())}

    before_state = state_snapshot()
    assert isinstance(store.sync_age(paths), float)
    minutes, rejected = store.stale_sync_minutes()
    assert (minutes, rejected) == (15, None)
    assert state_snapshot() == before_state, "兩個函式只讀、不寫任何檔"


def _tree(root):
    """Every entry under `root`: relative path → (is_dir, mtime_ns, size); `.` is the root."""
    out = {}
    for p in [root, *sorted(root.rglob("*"))]:
        st = p.stat()
        out[p.relative_to(root).as_posix()] = (p.is_dir(), st.st_mtime_ns, st.st_size)
    return out


def test_T6_C6_the_warning_writes_no_state_file(remote, paths, capsys):
    """C-6: printing the line writes nothing under <state> - no new file, no rewrite, no mtime change."""
    _stamp(paths, 16 * 60)
    before = _tree(paths.state)

    cli._warn_stale_sync(paths)
    assert LONG.format(n=16, m=15) in _lines(capsys.readouterr().err)
    assert _tree(paths.state) == before, "告警只讀 <state>，不新增、不改寫任何狀態檔"
    assert not (remote.parent / "calls.log").exists(), "告警路徑不叫 rclone"


def test_T7_C7_the_pending_notice_and_the_warning_coexist(remote, paths, capsys):
    """C-7: both lines are there, in a fixed order; the --json shape does not change."""
    agora_id = _staged(paths)
    record = {"agora_id": agora_id, "agent": "opencode", "agent_session_id": "ses_x",
              "dir": str(Path.home() / "proj"), "before_count": 1,
              "started_at": "2026-10-18T05:01:00Z",
              "parent": {"id": agora_id, "raw_md5": None}}
    _path, lock = cli._write_pending(paths, record)
    lock.close()                     # unlocked: the --no-sync notice is printed for it
    _stamp(paths, 16 * 60)

    code, out, err = run(capsys, "search", "session", "--json", "--no-sync")
    assert code == 0
    pending = f"[agora] 有中斷的接續待補存：{agora_id.split(':', 1)[1]}（下一個不帶 --no-sync 的指令會補存）"
    assert pending in err and LONG.format(n=16, m=15) in err
    assert err.index("有中斷的接續待補存：") < err.index(PREFIX + "上次同步")

    row = json.loads(out)[0]
    assert set(row) == ROW_KEYS, "--json 形狀不變"


def test_T8_the_threshold_setting_really_applies(remote, paths, capsys, monkeypatch):
    """T-8: AGORA_STALE_SYNC_MINUTES=1 warns at 2 minutes; 5 does not."""
    _stamp(paths, 2 * 60)
    monkeypatch.setenv("AGORA_STALE_SYNC_MINUTES", "1")
    code, _, err = run(capsys, "search", "session", "--json", "--no-sync")
    assert code == 0 and LONG.format(n=2, m=1) in err
    assert "不是正整數" not in err

    monkeypatch.setenv("AGORA_STALE_SYNC_MINUTES", "5")
    code, _, err = run(capsys, "search", "session", "--json", "--no-sync")
    assert code == 0 and PREFIX not in err
