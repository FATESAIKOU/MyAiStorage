import _guard  # noqa: F401  (must stay the first line: the isolation guard)

"""#1044 PR-2 C-6: a round downloads in batches that can *return* inside the budget.

`download_many` publishes when it returns, so the size of one batch follows what is left of
the deadline (200 is the ceiling, `BULK_DOWNLOAD_MIN` the floor), newest ULID first. Between
9 and 2,000 still-needed names are split; outside that band the round keeps its one call.
Nothing here reaches Drive: the fake rclone over a temporary folder, as in test_bulk_files_from_835.
"""

import pytest

from agora import deadline as dl, store
from test_bulk_files_from_835 import (  # noqa: F401  (fixtures)
    calls, change_on_drive, copies, copy_calls, drive, mirror_file, names_sent, session_on_drive,
    sessions_on, staged,
)

MASK = "0" * 32


def _budget(seconds: float):
    """A deadline and the clock behind it, which this test moves by hand (never wall time)."""
    now = [0.0]
    return dl.Deadline(seconds, clock=lambda: now[0]), now


# ---- the boundary of the batch size ---------------------------------------------------------

@pytest.mark.parametrize("left,remaining,expected", [
    (1000, None, 200),        # no deadline: the ceiling only
    (5, None, 5),             # never more than what is left
    (1000, 860.0, 200),       # plenty: the ceiling
    (1000, 20.0, 20),         # the budget decides
    (1000, 2.0, 10),          # the floor: a smaller batch would take the per-file path anyway
    (5, 2.0, 5),              # the floor never exceeds what is left
    (1000, 0.0, 10),          # already gone: still the floor (the deadline cuts it, as before)
])
def test_c6_a_batch_is_sized_by_the_budget_with_a_floor_of_ten(left, remaining, expected):
    budget = None
    if remaining is not None:
        budget, now = _budget(1000.0)
        now[0] = 1000.0 - remaining
    assert store.BULK_BATCH_SIZE == 200
    assert store.BULK_FILE_SECONDS == 1.0
    assert store._bulk_batch_size(budget, left) == expected


@pytest.mark.parametrize("need,split", [
    (0, False), (1, False), (9, False),          # too few: one call, no batching (do not make a batch)
    (10, True), (2000, True),                    # the band that is split
    (2001, False), (10_000, False),              # a cold start: one whole-tree copy, never per batch
])
def test_c6_only_the_band_between_ten_and_two_thousand_is_split(need, split):
    assert store._batches_apply(need) is split


# ---- one round, two batches: the first returns, the second is cut -----------------------------

def test_c6_the_first_batch_lands_and_the_cut_keeps_last_sync_then_the_next_round_takes_the_rest(
        drive, monkeypatch):
    """C-6 (red first): 25 changed, 20 s of budget -> a batch of 20 returns (mirror + index), the
    second is cut by the deadline exactly as before: the stop goes up, `last-sync` stays. The next
    round sends only the 5 that are left and moves `last-sync`."""
    paths = store.Paths.from_env()
    ulids = [session_on_drive(paths, f"批次 {i}") for i in range(25)]
    budget, clock = _budget(20.0)
    real = store.Drive.download_many
    batches = []

    def spy(self, need, mirror, md5s):
        batches.append(list(need))
        real(self, need, mirror, md5s)
        clock[0] += 20.0              # this batch used the whole budget: the next one is cut
    monkeypatch.setattr(store.Drive, "download_many", spy)

    mark = len(copies(drive))
    with pytest.raises(store.DeadlineExceeded):
        store.sync(paths, kick=False, deadline=budget)

    newest_first = sorted(ulids)[-20:]                 # ascending, as `sorted` gives it
    assert sorted(ulids)[-1] == max(ulids)
    assert batches[0] == newest_first[::-1], "a new ULID is the newer session: the 60 s round lands it first"
    assert len(batches) == 2 and batches[1] == sorted(ulids)[:5][::-1], "the cut batch is the oldest rest"
    assert all(mirror_file(paths, u).is_file() for u in newest_first)
    assert set(store.Index(paths).known()) == set(newest_first), "what returned is in the index"
    assert len(names_sent(drive, mark)) == 20, "one name per session, not the 25"
    assert not (paths.state / "last-sync").exists(), "a cut round does not claim it synced"

    mark = len(copies(drive))
    store.sync(paths, kick=False)                        # no deadline: the rest, no re-download
    assert sorted(names_sent(drive, mark)) == sorted(f"{u}/session.md" for u in sorted(ulids)[:5]), \
        "only the five that are left"
    assert set(store.Index(paths).known()) == set(ulids)
    assert (paths.state / "last-sync").exists()


def test_c6_a_killed_round_leaves_the_mirror_and_the_next_one_indexes_it_without_a_copy(drive):
    """C-6: a SIGKILL after the files reached the mirror leaves staging/mirror but no index row.
    The next round lists, needs nothing (`_need` is empty), and pays no copy at all."""
    paths = store.Paths.from_env()
    ulids = [session_on_drive(paths, f"被砍 {i}") for i in range(12)]
    for u in ulids:                                    # what `_publish` already did before the kill
        (paths.mirror / u).mkdir(parents=True, exist_ok=True)
        mirror_file(paths, u).write_bytes((sessions_on(drive) / u / "session.md").read_bytes())
        staged(paths, u).parent.mkdir(parents=True, exist_ok=True)
    assert not (paths.state / "last-sync").exists()

    mark = len(calls(drive))
    index = store.sync(paths, kick=False)

    assert not [c for c in calls(drive)[mark:] if "copy" in c or "copyto" in c], "no download at all"
    assert set(index.known()) == set(ulids), "the index caught up from the mirror"
    assert (paths.state / "last-sync").exists()


# ---- the band is the only thing that changes: nine names stay one call ------------------------

def test_c6_nine_changes_still_go_in_one_call(drive, monkeypatch):
    paths = store.Paths.from_env()
    ulids = [session_on_drive(paths, f"九 {i}") for i in range(9)]
    mark, sent = len(calls(drive)), len(copies(drive))
    store.sync(paths, kick=False)
    assert len(copy_calls(drive, mark)) == 1, "nine names are one call, never a batch per name"
    assert sorted(names_sent(drive, sent)) == sorted(f"{u}/session.md" for u in ulids)


# ---- R1 (PM ruling): a general error in a later batch hands the rest to the per-file path --------

def test_c6_a_general_error_in_a_later_batch_keeps_the_first_and_fetches_the_rest_one_by_one(drive, monkeypatch):
    """A non-RemoteStop failure stops the batching; the round then fetches what is left one file at a
    time - every session reaches the index and `last-sync` advances (the same end as the old single
    call failing, so a cut round still resumes)."""
    paths = store.Paths.from_env()
    ulids = [session_on_drive(paths, f"一般錯誤 {i}") for i in range(12)]
    monkeypatch.setattr(store, "BULK_BATCH_SIZE", 10)        # two batches: 10 + 2
    real = store.Drive.download_many
    batches = []

    def spy(self, need, mirror, md5s):
        batches.append(list(need))
        if len(batches) == 2:
            raise store.StoreError("backend error", returncode=1)
        real(self, need, mirror, md5s)
    monkeypatch.setattr(store.Drive, "download_many", spy)

    said = []
    mark = len(calls(drive))
    store.sync(paths, kick=False, warn=said.append)

    assert len(batches) == 2, "the third batch is never tried: the batching stops here"
    assert batches[0] == sorted(ulids)[-10:][::-1] and batches[1] == sorted(ulids)[:2][::-1]
    assert [s for s in said if "批次下載失敗，改成逐一下載" in s], said
    assert all(mirror_file(paths, u).is_file() for u in ulids), "the rest came one by one"
    singles = [c for c in calls(drive)[mark:] if "copyto" in c]
    assert sorted(c[c.index("copyto") + 1] for c in singles) == \
        sorted(f"gdrive:sessions/{u}/session.md" for u in sorted(ulids)[:2]), singles
    assert set(store.Index(paths).known()) == set(ulids), "every one of them is in the index"
    assert (paths.state / "last-sync").exists(), "the round finished"
