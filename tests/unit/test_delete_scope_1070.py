import _guard  # noqa: F401  (T8: these helpers need isolation)

"""#1070 PR-1 (design docs/design-notes/1069-fewer-hold-calls.md, C-1 and C-2).

C-1 - the obsolete segments of ONE session go in one `delete gdrive:sessions/<ULID>` with bare
segment names; several sessions keep the one call on `gdrive:sessions` as it was. A failed delete
only warns (the entry still counts as uploaded and leaves the outbox); a RemoteStop goes up.
C-2 - `folder_ids` and the segment delete each get their own timing field (`id_list_ms`,
`delete_ms`); the nine-plus-two fields still add up to `hold_ms`.

Every test runs the real `store` code on the fake rclone (tests/fakes/fake_rclone.py). The clock
is fake; nothing waits on the real one.
"""

import json
import os
import time

import pytest

from agora import background, stage_timing, store
from test_segment_write import _drive_folder, _drive_names, _stage, data_of, env  # noqa: F401

OLD = 7200          # older than the default AGORA_RAW_ORPHAN_GRACE (3600): the round may remove it
FRESH = 1           # inside the grace period: another machine's, kept
OTHER = "01BRZ3NDEKTSV4RRFFQ69G5FAV"    # a second session that is not in this round


def _calls(env_dir):
    log = env_dir.parent / "calls.log"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _orphan(env_dir, ulid, name, age):
    folder = _drive_folder(env_dir, ulid)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(b"o")
    stamp = time.time() - age
    os.utime(path, (stamp, stamp))
    return name


@pytest.fixture
def spy(monkeypatch):
    """Records what each `--files-from` call was given, and still makes the real call."""
    seen = []
    real = store._with_files_from

    def wrapped(drive, names, where, *args):
        seen.append((args, list(names)))
        return real(drive, names, where, *args)
    monkeypatch.setattr(store, "_with_files_from", wrapped)
    return seen


def _deletes(seen):
    return [(args, names) for args, names in seen if args and args[0] == "delete"]


def _deleted_calls(env_dir):
    return [c for c in _calls(env_dir) if "delete" in c]


def test_one_session_is_one_delete_on_its_own_folder(env, spy):
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2), "甲")
    old_a = _orphan(env, ulid, "seg-0098-0000-aaaaaaaaaaaa.part", OLD)
    old_b = _orphan(env, ulid, "seg-0097-0000-bbbbbbbbbbbb.part", OLD)
    fresh = _orphan(env, ulid, "seg-0096-0000-cccccccccccc.part", FRESH)
    other_old = _orphan(env, OTHER, "seg-0098-0000-dddddddddddd.part", OLD)     # not in this round
    before = len(_deleted_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    deletes = _deletes(spy)
    assert [args for args, _ in deletes] == [("delete", f"gdrive:sessions/{ulid}")]     # the root is the session
    assert sorted(deletes[0][1]) == sorted([old_a, old_b])                             # bare names, the fresh one left out
    made = _deleted_calls(env)[before:]
    assert len(made) == 1, made
    assert made[0][made[0].index("delete") + 1] == f"gdrive:sessions/{ulid}"
    names = _drive_names(env, ulid)
    assert old_a not in names and old_b not in names
    assert fresh in names and "session.md" in names
    assert any(n.startswith("seg-") and n not in {old_a, old_b, fresh} for n in names)   # this upload's segments stay
    assert other_old in _drive_names(env, OTHER)                                         # the other session is untouched


def test_two_sessions_keep_the_one_call_on_sessions(env, spy):
    paths = store.Paths.from_env()
    a, _ = _stage(paths, data_of(2), "甲")
    b, _ = _stage(paths, data_of(2, tag=3), "乙")
    old_a = _orphan(env, a, "seg-0098-0000-aaaaaaaaaaaa.part", OLD)
    old_b = _orphan(env, b, "seg-0098-0000-bbbbbbbbbbbb.part", OLD)
    before = len(_deleted_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    deletes = _deletes(spy)
    assert [args for args, _ in deletes] == [("delete", "gdrive:sessions")]
    assert sorted(deletes[0][1]) == sorted([f"{a}/{old_a}", f"{b}/{old_b}"])          # full names, as before
    made = _deleted_calls(env)[before:]
    assert len(made) == 1, made
    assert made[0][made[0].index("delete"):made[0].index("delete") + 2] == ["delete", "gdrive:sessions"]
    assert old_a not in _drive_names(env, a) and old_b not in _drive_names(env, b)


def test_a_failed_delete_only_warns_and_the_session_still_leaves_the_outbox(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2), "甲")
    old = _orphan(env, ulid, "seg-0098-0000-aaaaaaaaaaaa.part", OLD)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", f"delete gdrive:sessions/{ulid}")

    assert store.upload_batch(store.Drive(paths), paths) == []           # still counted as uploaded
    assert not (paths.outbox / ulid).exists()                             # and it left the outbox
    assert old in _drive_names(env, ulid)                                 # the segment was not removed
    assert "清掉舊的段失敗" in capsys.readouterr().err


def test_a_remote_stop_during_the_delete_goes_up(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2), "甲")
    _orphan(env, ulid, "seg-0098-0000-aaaaaaaaaaaa.part", OLD)
    real = store._with_files_from

    def stop_on_delete(drive, names, where, *args):
        if args and args[0] == "delete":
            raise store.RemoteStop("遠端期限用完（測試）")
        return real(drive, names, where, *args)
    monkeypatch.setattr(store, "_with_files_from", stop_on_delete)

    with pytest.raises(store.RemoteStop):
        store.upload_batch(store.Drive(paths), paths)


def test_the_timing_fields_for_folder_ids_and_the_delete_are_separate_and_add_up(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    ulid = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    _drive_folder(env, ulid).mkdir(parents=True)                          # so `sessions/` has one folder to list
    name = _orphan(env, ulid, "seg-0098-0000-aaaaaaaaaaaa.part", OLD)
    drive = store.Drive(paths)
    drive.folder_ids()                    # the first call sets up the root (mkdir, lsjson gdrive:): not timed here
    now = {"t": 0.0}
    monkeypatch.setattr(stage_timing, "clock", lambda: now["t"])
    real = store._communicate
    cost = {"lsjson": 2.0, "delete": 3.0}

    def slow(cmd, timeout):               # each rclone call takes its own fake seconds, then does the real thing
        for word, seconds in cost.items():
            if word in cmd:
                now["t"] += seconds
                break
        return real(cmd, timeout)
    monkeypatch.setattr(store, "_communicate", slow)

    totals = {}
    with stage_timing.holding(totals):
        ids = drive.folder_ids()                                          # 2 s -> id_list
        store._delete_batch(drive, paths, [f"{ulid}/{name}"])             # 3 s -> delete
        with stage_timing.span(None):                                     # inside a stage: the stage wins
            drive.folder_ids()                                            # 2 s, not counted to id_list
    assert list(ids) == [ulid] and ids[ulid]
    assert totals["id_list"] == 2.0
    assert totals["delete"] == 3.0
    assert totals["drive_calls"] == 3                     # folder_ids, the delete, folder_ids: nothing else
    assert totals.get("other_drive", 0.0) == 0.0          # the rclone calls inside the spans are not "other"
    assert name not in _drive_names(env, ulid)

    capsys.readouterr()
    background._say_timing(7000, 1, 1, 0, totals)        # the clock moved 2 + 3 + 2 seconds in all
    fields = dict(part.split("=", 1) for part in capsys.readouterr().err.split()[1:])
    assert fields["id_list_ms"] == "2000" and fields["delete_ms"] == "3000"
    assert fields["unattributed_ms"] == "2000"            # the second folder_ids, inside the stage's own span
    nine = ["listing_ms", "copy_raw_ms", "copy_session_ms", "confirm_listing_ms", "other_drive_ms",
            "lease_wait_ms", "session_lock_ms", "local_ms", "id_list_ms", "delete_ms", "unattributed_ms"]
    assert sum(int(fields[k]) for k in nine) == int(fields["hold_ms"]) == 7000
