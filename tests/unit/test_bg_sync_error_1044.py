import _guard  # noqa: F401  (must stay the first line: the isolation guard)

"""#1044 PR-2 C-7: the background child records why its round did not finish.

`sync_child --background` writes `<state>/bg-sync-error` (one line, `<kind> <UTC>`) when it
ends and `last-sync` did not advance; a complete round deletes it (foreground and background).
`store.bg_sync_error_note()` turns a valid record into the suffix of the stale warning, and says
nothing for a missing or unreadable one. Nothing here reaches Drive: the fake rclone.
"""

import os
import re
import time

import pytest

from agora import backoff, store, sync_child
from test_slow_remote_search_870 import (  # noqa: F401  (fixtures: the #870 world of a local index)
    background, env, paths_, run, search, stamp, world,
)
from test_sync_child import other_machine, publish, remote  # noqa: F401  (fixtures)

LINE = re.compile(r"^(offline|busy|DeadlineExceeded|RateLimited|[A-Za-z][A-Za-z0-9_]{0,60}) "
                  r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)$")


def record_file(paths) -> "os.PathLike":
    return paths.state / "bg-sync-error"


def note_shape(kind: str = "offline") -> str:
    return f"；上次背景同步沒完成（{kind}，2026-12-29T05:00:00Z）"


# ---- one cell per category -------------------------------------------------------------------

def test_c7_an_offline_round_records_offline(remote, tmp_path, monkeypatch):
    publish(other_machine(tmp_path), 2)                  # due, and the listing fails
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", "dial tcp: lookup x: no such host")
    paths = store.Paths.from_env()
    assert sync_child.main(["--background"]) == 0
    text = record_file(paths).read_text(encoding="utf-8").strip()
    assert LINE.match(text) and text.startswith("offline "), text
    assert not (paths.state / "last-sync").exists(), "a round that fell back did not sync"


def test_c7_a_busy_round_records_busy(remote, monkeypatch):
    from agora import inflight
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    with inflight.hold(paths.state) as got:
        assert got == "held"
        assert sync_child.main(["--background"]) == 0
    text = record_file(paths).read_text(encoding="utf-8").strip()
    assert LINE.match(text) and text.startswith("busy "), text


@pytest.mark.parametrize("make,kind", [
    (lambda: store.DeadlineExceeded("遠端期限用完", op="sync", budget=1.0, elapsed=2.0), "DeadlineExceeded"),
    (lambda: store.RateLimited(backoff.Hold(next_retry_at=store.now() + 60, retry_after=60,
                                            consecutive=1, scope="ab12cd34")), "RateLimited"),
    (lambda: ValueError("壞了"), "ValueError"),
])
def test_c7_a_round_that_raised_records_its_class(remote, monkeypatch, make, kind):
    def boom(paths, **kw):
        raise make()
    monkeypatch.setattr(store, "sync", boom)
    paths = store.Paths.from_env()
    assert sync_child.main(["--background"]) == 2
    text = record_file(paths).read_text(encoding="utf-8").strip()
    assert LINE.match(text) and text.startswith(f"{kind} "), text


def test_c7_a_rate_limited_listing_reaches_the_child_as_RateLimited(remote, tmp_path, monkeypatch):
    """A5 (rev2 L-A): the real path, not a patched `store.sync`. The child carries a deadline, so
    `store.sync` lets the rate limit through instead of folding it into `offline_error`; the class
    name is what the record says."""
    publish(other_machine(tmp_path), 2)                  # due: the listing really is asked for
    hold = backoff.Hold(next_retry_at=store.now() + 60, retry_after=60, consecutive=1, scope="ab12cd34")

    def limited(self, *a, **kw):
        raise store.RateLimited(hold)
    monkeypatch.setattr(store.Drive, "list_sessions", limited)      # the Drive listing itself, not store.sync
    paths = store.Paths.from_env()
    assert sync_child.main(["--background"]) == 2
    text = record_file(paths).read_text(encoding="utf-8").strip()
    assert LINE.match(text) and text.startswith("RateLimited "), text
    assert not (paths.state / "last-sync").exists(), "a round stopped by a rate limit did not sync"


def test_c7_a_round_that_is_not_due_records_nothing(remote, tmp_path, capsys):
    """A fresh `last-sync` means the child skipped its round: that is not a failure."""
    publish(other_machine(tmp_path), 2)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    (paths.state / "last-sync").write_text(str(store.now() - 10))
    assert sync_child.main(["--background"]) == 0
    assert not record_file(paths).exists()


def test_c7_a_round_that_finished_records_nothing_even_if_it_said_offline(remote, monkeypatch):
    """The criterion is the stamp, not the category: a round that moved `last-sync` finished."""
    def finished_after_a_warning(paths, **kw):
        kw["warn"](store.OFFLINE_NOTE + "：某一筆讀不到，先跳過")      # an ordinary line that starts like it
        paths.state.mkdir(parents=True, exist_ok=True)
        (paths.state / "last-sync").write_text(str(store.now()))
        return store.Index(paths)
    monkeypatch.setattr(store, "sync", finished_after_a_warning)
    paths = store.Paths.from_env()
    assert sync_child.main(["--background"]) == 0
    assert not record_file(paths).exists()


def test_c7_a_foreground_child_never_writes(remote, monkeypatch):
    """Only `--background` writes: the tui's own child is not a failed background round."""
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", "dial tcp: lookup x: no such host")
    paths = store.Paths.from_env()
    assert sync_child.main([]) == 0
    assert not record_file(paths).exists()


# ---- a finished round clears it (either process) ----------------------------------------------

def test_c7_a_complete_foreground_round_removes_the_record(remote, tmp_path):
    publish(other_machine(tmp_path), 2)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    record_file(paths).write_text("offline 2026-12-29T05:00:00Z\n", encoding="utf-8")
    store.sync(paths, kick=False)
    assert not record_file(paths).exists()
    assert (paths.state / "last-sync").exists()


def test_c7_a_complete_background_round_removes_the_record(remote, tmp_path):
    publish(other_machine(tmp_path), 2)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    record_file(paths).write_text("busy 2026-12-29T05:00:00Z\n", encoding="utf-8")
    assert sync_child.main(["--background"]) == 0
    assert not record_file(paths).exists()


# ---- reading it back: only the exact shape is ever printed -----------------------------------

def test_c7_the_note_is_empty_without_a_record():
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    assert store.bg_sync_error_note(paths) == ""


@pytest.mark.parametrize("bad", [
    b"",                                                   # empty
    b"offline\n",                                          # no stamp
    b"offline 2026-12-29T05:00:00Z extra\n",                # trailing words
    b"two words 2026-12-29T05:00:00Z\n",                    # a kind with a space
    b"\xff\xfe\n",                                          # not text
    b"offline 2026-13-45T99:99:99Z\n",                      # a stamp that is not a moment
    b"offline 2026-12-29T05:00:00Z\nx\n",                   # two lines
])
def test_c7_a_broken_record_is_never_printed(bad):
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    record_file(paths).write_bytes(bad)
    assert store.bg_sync_error_note(paths) == ""


def test_c7_a_valid_record_keeps_only_the_kind_and_the_moment():
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    record_file(paths).write_text("offline 2026-12-29T05:00:00Z\n", encoding="utf-8")
    assert store.bg_sync_error_note(paths) == note_shape("offline")


# ---- C-4: the stale warning of `search` and `show` ends with the note -------------------------

def _write_record(paths, kind: str = "offline") -> None:
    paths.state.mkdir(parents=True, exist_ok=True)
    record_file(paths).write_text(f"{kind} 2026-12-29T05:00:00Z\n", encoding="utf-8")


SEARCH_STALE = ("[agora] 上次完整同步在 120 分鐘前，之後的同步還沒完成，結果可能落後；"
                "要在前景跑完整輪：AGORA_SYNC=inline agora search session")


def test_c4_search_stale_warning_ends_with_the_note_when_there_is_a_record(world, monkeypatch, run, background):
    world(1, local=True)
    stamp(7200)
    paths = paths_()
    (paths.state / "stale-attempt").write_bytes((paths.state / "last-sync").read_bytes())
    monkeypatch.setattr(store, "_spawn_background_sync", lambda p: True)     # a child "runs": no foreground round
    _write_record(paths)
    # #1050 C-1050-7: `search --json` omits bg_sync_error_note; non-json `search` keeps it.
    code, out, err = search(run)
    assert code == 0
    assert SEARCH_STALE in err.splitlines()
    assert note_shape("offline") not in err
    code_txt, out_txt, err_txt = run("search", "session")
    assert code_txt == 0
    assert SEARCH_STALE + note_shape("offline") in err_txt.splitlines()


def test_c4_search_stale_warning_is_unchanged_without_a_record(world, monkeypatch, run, background):
    world(1, local=True)
    stamp(7200)
    paths = paths_()
    (paths.state / "stale-attempt").write_bytes((paths.state / "last-sync").read_bytes())
    monkeypatch.setattr(store, "_spawn_background_sync", lambda p: True)
    code, out, err = search(run)
    assert code == 0
    assert SEARCH_STALE in err.splitlines(), "byte for byte what it printed before PR-2"


def _show_stale(world, monkeypatch, run, ulid):
    monkeypatch.setattr(store, "refresh_one", lambda p, idx, u, **kw: "current")
    monkeypatch.setattr(store, "_spawn_background_sync", lambda p: True)
    stamp(7200)
    return run("show", "session", f"agora:{ulid}")


SHOW_STALE = "[agora] 上次完整同步在 120 分鐘前，結果可能落後；"


def test_c4_show_stale_warning_ends_with_the_note_when_there_is_a_record(world, monkeypatch, run, background):
    (ulid,) = world(1, local=True)
    _write_record(paths_())
    code, out, err = _show_stale(world, monkeypatch, run, ulid)
    assert code == 0
    lines = [l for l in err.splitlines() if l.startswith(SHOW_STALE)]
    assert len(lines) == 1 and lines[0].endswith(note_shape("offline")), lines


def test_c4_show_stale_warning_is_unchanged_without_a_record(world, monkeypatch, run, background):
    (ulid,) = world(1, local=True)
    code, out, err = _show_stale(world, monkeypatch, run, ulid)
    assert code == 0
    lines = [l for l in err.splitlines() if l.startswith(SHOW_STALE)]
    assert lines == [SHOW_STALE + "已在背景啟動同步"], lines


def test_c4_search_stays_silent_where_its_condition_does_not_hold(world, run):
    """A1: `search` keeps #985's condition (older than 3600 s **and** the last attempt did not
    finish), so it says nothing on an age alone or on a machine that never finished a round - and
    `bg-sync-error` never leaks into a line `search` did not say. This pins the output; it cannot
    tell which of the two conditions is written first (see the report: the marker needs a
    `last-sync`, and without it the round runs in the foreground and the age resets)."""
    world(1, local=True)
    paths = paths_()
    _write_record(paths)                       # a background round left a reason behind

    store.write_atomic(paths.state / "last-sync", str(store.now() - 7200))
    code, out, err = search(run)              # no `stale-attempt`: the last attempt is not unfinished
    assert code == 0
    assert not [l for l in err.splitlines() if "之後的同步還沒完成" in l], "not search's line to say"
    assert "上次背景同步沒完成" not in err

    (paths.state / "last-sync").unlink()      # never synced: search stays silent too
    code, out, err = search(run)
    assert code == 0
    assert not [l for l in err.splitlines() if "之後的同步還沒完成" in l]
    assert "上次背景同步沒完成" not in err
