"""#600: sync's "ask about each newly missing session" is bounded and can be resumed.

A complete listing that lacks a session it once had is asked about directly (#159). With
thousands of such sessions that loop used to run for tens of minutes inside one write
transaction. Now each answer is committed as it comes (`Index.add_missing`), a round asks at
most M sessions or B seconds, the rounds take turns through a cursor, one look gives up after
a timeout, and only one process asks at a time. The contracts C-1 .. C-19 of the design are
named in each test; C-20 is in tests/unit/test_sync_missing_looks_acceptance.py.

The Drive is the fake rclone; the sessions the listing "lost" are planted as index rows
(a local copy Drive never had, which is exactly what `local - remote` is made of), and
`Drive.list_one` is replaced to count and to answer for each of them.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import fcntl
import json
import re
import sqlite3

import pytest

from agora import cli, header as h, store
from test_segment_write import _header, _stage, data_of, env  # noqa: F401

M = store.MISSING_LOOKS_MAX


def ghost(i: int) -> str:
    return f"01GXX{i:021d}"


class Looks:
    """Replaces `Drive.list_one`: counts every look and answers per ULID (default: gone)."""

    def __init__(self, monkeypatch, answers=None, on_look=None):
        self.asked: list[str] = []
        self.kw: list[dict] = []
        self.answers = answers or {}
        self.on_look = on_look
        monkeypatch.setattr(store.Drive, "list_one", self)

    def __get__(self, obj, cls):              # a bound method, so `self` of Drive is passed in
        return lambda ulid, **kw: self.look(obj, ulid, **kw)

    def look(self, drive, ulid, **kw):
        self.asked.append(ulid)
        self.kw.append(kw)
        if self.on_look:
            self.on_look(len(self.asked), ulid)
        answer = self.answers.get(ulid, "gone")
        if answer == "alive":
            return {"session.md": "m"}
        if answer == "empty":
            return {}
        if answer == "failed":
            raise store.StoreError("rclone lsjson 失敗（rc=1）：500 backend error")
        raise store.StoreError("rclone lsjson 失敗（rc=3）：directory not found", returncode=3)


@pytest.fixture
def world(env, monkeypatch):
    """`sessions/` exists on the fake Drive (one uploaded session) and nothing is in the outbox."""
    paths = store.Paths.from_env()
    y, _ = _stage(paths, data_of(1, tag=5))
    store.upload_batch(store.Drive(paths), paths)
    monkeypatch.setattr(store, "_tick", lambda: 0.0)        # the time limit is only tested where it is the point
    return paths, y


def plant(paths, count: int, start: int = 0) -> list[str]:
    """Sessions the machine has and Drive does not: what the listing is about to "lose"."""
    index = store.Index(paths)
    ulids = [ghost(i) for i in range(start, start + count)]
    for u in ulids:
        hdr = _header(f"ghost {u}", ulid=u)
        hdr["agora"]["source"]["session_id"] = f"ses_{u}"       # search shows one row per source
        index.put(u, "0" * 32, hdr, "## user\nx\n")
    return ulids


def sync(paths, say=None):
    return store.sync(paths, kick=False, warn=(say.append if say is not None else (lambda m: None)))


def missing(paths) -> list[str]:
    return store.Index(paths).missing_in_cloud()


# --- C-1, C-2, C-3: the Index ------------------------------------------------------------------


def test_c1_add_missing_adds_without_touching_the_others(world):
    paths, y = world
    index = store.Index(paths)
    index.add_missing(["A" * 26])
    index.add_missing(["B" * 26, "A" * 26])         # a repeat does not raise
    index.add_missing([])                           # nothing in, nothing changed
    assert store.Index(paths).missing_in_cloud() == ["A" * 26, "B" * 26]
    assert not store.Index(paths).cloud_has("A" * 26) and store.Index(paths).cloud_has("C" * 26)


def test_c2_unmark_missing_removes_only_what_is_listed(world):
    paths, y = world
    index = store.Index(paths)
    index.add_missing(["A" * 26, "B" * 26, "C" * 26])
    index.unmark_missing(["B" * 26, "Z" * 26])      # an unknown one does not raise
    assert index.missing_in_cloud() == ["A" * 26, "C" * 26]
    index.unmark_missing([])
    assert index.missing_in_cloud() == ["A" * 26, "C" * 26]


def test_c3_mark_missing_is_gone_and_nothing_empties_the_table(world):
    paths, y = world
    assert not hasattr(store.Index(paths), "mark_missing")
    source = _p.Path(store.__file__).read_text(encoding="utf-8")
    for statement in re.findall(r"DELETE FROM cloud_missing[^\n]*", source):
        assert "WHERE" in statement, f"an unconditional delete on cloud_missing: {statement}"


# --- C-4, C-7, C-8: a round is bounded, the rounds converge and take turns ---------------------


def test_c4_one_sync_asks_at_most_m(world, monkeypatch):
    paths, y = world
    plant(paths, M + 5)
    looks = Looks(monkeypatch)
    sync(paths)
    assert len(looks.asked) == M


def test_c7_rounds_converge_after_ceil_k_over_m_and_then_stop_asking(world, monkeypatch):
    paths, y = world
    monkeypatch.setenv("AGORA_MISSING_LOOKS", "7")
    ghosts = plant(paths, 20)
    looks = Looks(monkeypatch)
    for rounds in (1, 2, 3):
        sync(paths)
        assert missing(paths) == ghosts[:min(20, rounds * 7)]
    assert len(looks.asked) == 20
    sync(paths)
    assert len(looks.asked) == 20, "everything is marked: the fourth round asks nothing"
    assert missing(paths) == ghosts


def test_c8_sessions_that_never_come_out_gone_do_not_hold_the_front_of_the_line(world, monkeypatch):
    paths, y = world
    monkeypatch.setenv("AGORA_MISSING_LOOKS", "5")
    ghosts = plant(paths, 12)
    looks = Looks(monkeypatch, {u: "alive" for u in ghosts[:5]})
    sync(paths)
    assert looks.asked == ghosts[:5]
    looks.asked.clear()
    sync(paths)
    assert looks.asked == ghosts[5:10], "the second round moves on, it does not ask the same five"
    looks.asked.clear()
    sync(paths)
    assert set(looks.asked) >= set(ghosts[10:]), "the stragglers are reached within ceil(K/M) rounds"
    assert missing(paths) == ghosts[5:]


# --- C-5, C-6, C-11: what is on disk when a round is killed -------------------------------------


def _killed_at(k):
    def on_look(n, ulid):
        if n == k:
            raise KeyboardInterrupt
    return on_look


def test_c5_every_confirmed_session_is_on_disk_when_the_round_is_killed(world, monkeypatch):
    paths, y = world
    ghosts = plant(paths, 10)
    Looks(monkeypatch, {ghosts[1]: "alive"}, on_look=_killed_at(5))
    with pytest.raises(KeyboardInterrupt):
        sync(paths)
    assert missing(paths) == [ghosts[0], ghosts[2], ghosts[3]], "the four looks before the kill, alive one left out"
    assert not (paths.state / "last-sync").exists(), "a killed round writes no stamp: the next command asks again"


def test_c6_the_next_round_carries_on_after_the_last_one_done(world, monkeypatch):
    paths, y = world
    ghosts = plant(paths, 10)
    Looks(monkeypatch, on_look=_killed_at(4))
    with pytest.raises(KeyboardInterrupt):
        sync(paths)
    looks = Looks(monkeypatch)
    sync(paths)
    assert not set(looks.asked) & {ghosts[0], ghosts[1], ghosts[2]}, "already marked: not asked again"
    assert looks.asked[0] == ghosts[3], "the one that was being asked when the kill came"
    assert missing(paths) == ghosts


def test_c11_stale_markers_leave_before_the_first_look_and_still_absent_ones_stay_unasked(world, monkeypatch):
    paths, y = world
    ghosts = plant(paths, 3)
    index = store.Index(paths)
    index.add_missing([y, ghosts[0]])         # y is in the listing again; ghosts[0] is still absent
    looks = Looks(monkeypatch, on_look=_killed_at(1))
    with pytest.raises(KeyboardInterrupt):
        sync(paths)
    assert looks.asked == [ghosts[1]], "marked and still absent: not asked"
    assert store.Index(paths).missing_in_cloud() == [ghosts[0]], "y's marker was committed before the look"


# --- C-9, C-10: what is not confirmed is not marked ---------------------------------------------


def test_c9_unconfirmed_is_not_deleted(world, monkeypatch, capsys):
    paths, y = world
    monkeypatch.setenv("AGORA_MISSING_LOOKS", "3")
    ghosts = plant(paths, 6)
    Looks(monkeypatch, {ghosts[0]: "failed", ghosts[1]: "alive", ghosts[2]: "empty"})
    sync(paths)
    assert missing(paths) == []
    assert all(store.Index(paths).cloud_has(u) for u in ghosts), "failed / alive / empty / not asked: all still there"
    capsys.readouterr()
    assert cli.main(["search", "session", "--json", "--no-sync"]) == 0
    rows = json.loads(capsys.readouterr().out)
    rows = rows if isinstance(rows, list) else rows.get("sessions", rows.get("rows"))
    mine = [r for r in rows if r["id"].split(":", 1)[1] in ghosts]
    assert len(mine) == 6 and not any(r["missing_in_cloud"] for r in mine)


@pytest.mark.parametrize("how", ["error", "no-sessions-folder"])
def test_c10_a_listing_that_failed_moves_nothing(world, monkeypatch, how):
    paths, y = world
    monkeypatch.setenv("AGORA_MISSING_LOOKS", "4")
    ghosts = plant(paths, 6)
    Looks(monkeypatch)
    sync(paths)                                            # four marked, cursor on the fourth
    index = store.Index(paths)
    index.add_missing([y])                                 # a marker a good listing would remove
    before = (missing(paths), (paths.state / store.MISSING_CURSOR).read_bytes())
    looks = Looks(monkeypatch)

    def bad(self):
        if how == "error":
            raise store.StoreError("rclone lsjson 失敗（rc=1）：500")
        return None
    monkeypatch.setattr(store.Drive, "list_sessions", bad)
    sync(paths)

    assert (missing(paths), (paths.state / store.MISSING_CURSOR).read_bytes()) == before
    assert looks.asked == []


# --- C-12: the time limit ----------------------------------------------------------------------


def test_c12_a_round_stops_when_its_time_is_used_up(world, monkeypatch):
    paths, y = world
    ghosts = plant(paths, 6)
    clock = {"now": 0.0}
    monkeypatch.setattr(store, "_tick", lambda: clock["now"])
    looks = Looks(monkeypatch, on_look=lambda n, u: clock.__setitem__("now", clock["now"] + store.MISSING_LOOK_BUDGET_S / 2))
    sync(paths)
    assert looks.asked == ghosts[:2], "the third look would start at the limit"


def test_c12_a_round_asks_at_least_one_even_when_the_clock_is_already_past(world, monkeypatch):
    paths, y = world
    ghosts = plant(paths, 4)
    ticks = iter(range(0, 10_000, 1000))
    monkeypatch.setattr(store, "_tick", lambda: float(next(ticks)))
    looks = Looks(monkeypatch)
    sync(paths)
    assert looks.asked == ghosts[:1]


# --- C-13: one look gives up --------------------------------------------------------------------


def test_c13_a_slow_rclone_is_a_failed_look_not_a_deletion(world, monkeypatch):
    paths, y = world
    drive = store.Drive(paths)
    drive.folder_id()
    monkeypatch.setenv("FAKE_RCLONE_DELAY", "3")
    with pytest.raises(store.StoreError) as raised:
        drive.list_one(ghost(0), timeout=0.3)
    assert raised.value.returncode is None and "0.3" in str(raised.value)
    monkeypatch.setattr(store, "LOOK_TIMEOUT_S", 0.3)
    look = store._directed_look(drive, ghost(0))
    assert look.there is None and look.error.returncode is None


def test_c13_the_directed_look_passes_its_timeout_and_sync_carries_on(world, monkeypatch):
    paths, y = world
    ghosts = plant(paths, 3)
    looks = Looks(monkeypatch, {ghosts[0]: "failed"})
    sync(paths)
    assert all(kw == {"timeout": store.LOOK_TIMEOUT_S} for kw in looks.kw) and store.LOOK_TIMEOUT_S == 10
    assert missing(paths) == ghosts[1:]


# --- C-14: the one diagnostic line --------------------------------------------------------------


def test_c14_a_deferral_is_said_once_and_a_complete_round_says_nothing(world, monkeypatch):
    paths, y = world
    monkeypatch.setenv("AGORA_MISSING_LOOKS", "3")
    plant(paths, 7)
    Looks(monkeypatch)
    said: list[str] = []
    sync(paths, said)
    summary = [m for m in said if "這次問了" in m]
    assert summary == ["存在檢查：這次問了 3 筆，確認不在 3 筆，還有 4 筆留到下一輪"]
    said.clear()
    sync(paths, said)
    sync(paths, said)
    assert len([m for m in said if "這次問了" in m]) == 1, "the last round asks the last 1 and has nothing left"
    said.clear()
    sync(paths, said)
    assert not [m for m in said if "這次問了" in m]


# --- C-15: the cursor ----------------------------------------------------------------------------


@pytest.mark.parametrize("content", [None, "", "not a ulid", "01GXX" + "9" * 22])
def test_c15_a_cursor_that_is_missing_or_unusable_starts_from_the_first(world, monkeypatch, content):
    paths, y = world
    ghosts = plant(paths, 4)
    if content is not None:
        paths.state.mkdir(parents=True, exist_ok=True)
        (paths.state / store.MISSING_CURSOR).write_text(content)
    looks = Looks(monkeypatch)
    sync(paths)
    # the last case is a well-formed ULID after everything: nothing is larger, so the round wraps to the first
    assert looks.asked == ghosts


def test_c15_a_cursor_on_a_ulid_that_is_not_pending_starts_after_it(world, monkeypatch):
    paths, y = world
    ghosts = plant(paths, 6)
    paths.state.mkdir(parents=True, exist_ok=True)
    (paths.state / store.MISSING_CURSOR).write_text(ghost(2) + "")          # 2 is a ghost; drop it from the line
    store.Index(paths).add_missing([ghosts[2]])
    looks = Looks(monkeypatch)
    sync(paths)
    assert looks.asked == [ghosts[3], ghosts[4], ghosts[5], ghosts[0], ghosts[1]]


def test_c15_the_cursor_is_the_last_one_asked_whatever_the_answer(world, monkeypatch):
    paths, y = world
    ghosts = plant(paths, 4)
    cursor = paths.state / store.MISSING_CURSOR
    seen: list = []
    Looks(monkeypatch, {ghosts[0]: "failed", ghosts[1]: "alive", ghosts[2]: "empty"},
          on_look=lambda n, u: seen.append(cursor.read_text() if cursor.exists() else None))
    sync(paths)
    assert seen == [None, ghosts[0], ghosts[1], ghosts[2]]
    assert cursor.read_text() == ghosts[3]


# --- C-16: one asker at a time -----------------------------------------------------------------


def test_c16_when_someone_else_is_asking_this_round_asks_nothing(world, monkeypatch):
    paths, y = world
    ghosts = plant(paths, 3)
    store.Index(paths).add_missing([y])               # step A still runs: y is in the listing
    paths.state.mkdir(parents=True, exist_ok=True)
    looks = Looks(monkeypatch)
    said: list[str] = []
    with open(paths.state / store.MISSING_LOCK, "a") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        sync(paths, said)
    assert looks.asked == []
    assert [m for m in said if "另一個 agora 正在確認" in m] == ["存在檢查：另一個 agora 正在確認，這一輪不問（3 筆待確認）"]
    assert store.Index(paths).missing_in_cloud() == []
    assert (paths.state / "last-sync").exists()
    sync(paths)
    assert len(looks.asked) == 3, "the lock is released with the file: the next round asks"


# --- C-17: the two settings -----------------------------------------------------------------------


def test_c17_the_settings(world, monkeypatch):
    paths, y = world
    plant(paths, 8)
    monkeypatch.setenv("AGORA_MISSING_LOOKS", "5")
    looks = Looks(monkeypatch)
    sync(paths)
    assert len(looks.asked) == 5
    for name, getter in (("AGORA_MISSING_LOOKS", store.missing_looks_max),
                         ("AGORA_MISSING_LOOK_SECONDS", store.missing_look_budget)):
        for bad in ("0", "abc"):
            monkeypatch.setenv(name, bad)
            with pytest.raises(store.StoreError):
                getter()
            with pytest.raises(store.StoreError):
                sync(paths)
        monkeypatch.delenv(name)
    assert store.missing_looks_max() == 30 and store.missing_look_budget() == 20


# --- C-18: the order after the looks ------------------------------------------------------------------


def test_c18_the_rest_of_sync_runs_in_order_after_a_round_that_deferred(world, monkeypatch):
    paths, y = world
    monkeypatch.setenv("AGORA_MISSING_LOOKS", "2")
    plant(paths, 5)
    paths.state.mkdir(parents=True, exist_ok=True)
    store._write_unfinished(paths, {"01GYY" + "0" * 21: {"session_md5": "m", "raw_manifest": [], "legacy": False,
                                                          "raw_fingerprint": ""}})
    events: list[str] = []
    for name in ("_confirm_missing", "_index_outbox", "_write_unfinished"):
        real = getattr(store, name)
        monkeypatch.setattr(store, name, lambda *a, _n=name, _r=real, **k: events.append(_n) or _r(*a, **k))
    real_atomic = store.write_atomic
    monkeypatch.setattr(store, "write_atomic",
                        lambda path, text: (events.append("stamp") if path.name == "last-sync" else None,
                                            real_atomic(path, text))[1])
    Looks(monkeypatch)
    sync(paths)
    assert events == ["_confirm_missing", "_index_outbox", "_write_unfinished", "stamp"]


# --- C-19: the write lock is free while a look runs --------------------------------------------------------


def test_c19_the_index_can_be_written_while_a_look_is_in_flight(world, monkeypatch):
    paths, y = world
    plant(paths, 2)
    outcome: list = []

    def on_look(n, ulid):
        other = sqlite3.connect(paths.cache / "index.sqlite", timeout=0.2, isolation_level=None)
        try:
            other.execute("BEGIN IMMEDIATE")
            other.execute("ROLLBACK")
            outcome.append("free")
        except sqlite3.OperationalError as e:
            outcome.append(str(e))
        finally:
            other.close()
    Looks(monkeypatch, on_look=on_look)
    sync(paths)
    assert outcome == ["free", "free"]


# --- fix1: M-1 (look timeout from the environment), M-2 (add_missing before the cursor) ----------


def test_m1_look_timeout_default_override_and_bad_values(world, monkeypatch):
    paths, y = world
    monkeypatch.delenv("AGORA_LOOK_TIMEOUT_SECONDS", raising=False)
    assert store.look_timeout() == 10
    monkeypatch.setenv("AGORA_LOOK_TIMEOUT_SECONDS", "25")
    assert store.look_timeout() == 25
    ghosts = plant(paths, 2)
    looks = Looks(monkeypatch)
    sync(paths)
    assert looks.kw and all(kw == {"timeout": 25} for kw in looks.kw)
    for bad in ("0", "abc"):
        monkeypatch.setenv("AGORA_LOOK_TIMEOUT_SECONDS", bad)
        with pytest.raises(store.StoreError):
            store.look_timeout()
        calls = []

        class Drive:
            def list_one(self, ulid, timeout=None):
                calls.append(ulid)
                return {}

        with pytest.raises(store.StoreError):
            store._directed_look(Drive(), ghosts[0])
        assert calls == [], "a bad setting must not reach list_one"


def test_m2_killed_inside_add_missing_leaves_the_cursor_on_the_previous_one(world, monkeypatch):
    paths, y = world
    ghosts = plant(paths, 4)
    looks = Looks(monkeypatch)
    real = store.Index.add_missing
    calls = []

    def boom(self, ulids):
        calls.append(list(ulids))
        if len(calls) == 3:
            raise KeyboardInterrupt
        return real(self, ulids)

    monkeypatch.setattr(store.Index, "add_missing", boom)
    with pytest.raises(KeyboardInterrupt):
        sync(paths)
    cursor = paths.state / store.MISSING_CURSOR
    assert cursor.read_text().strip() == ghosts[1], "the cursor is still the previous (second) one"
    monkeypatch.setattr(store.Index, "add_missing", real)
    looks2 = Looks(monkeypatch)
    sync(paths)
    assert looks2.asked[0] == ghosts[2], "the one whose add_missing was cut off is asked first again"
