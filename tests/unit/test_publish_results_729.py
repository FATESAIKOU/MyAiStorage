"""#729: one JSON line per ID per publish batch in `<state>/publish-results.jsonl` (design C-1 .. C-7).

Every case runs in a world `tests/golden/publish_results_c5/generate.py` builds (isolated HOME and
AGORA_* directories, fake rclone, pinned clock, pinned ULIDs); nothing reaches a real Drive.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import json
import os
import secrets
import socket
import subprocess
import sys
from pathlib import Path

import pytest

GOLDEN = Path(__file__).resolve().parent.parent / "golden" / "publish_results_c5"
sys.path.insert(0, str(GOLDEN))
import generate as gen  # noqa: E402

from agora import background, cli, fingerprint, lease, publish, publish_results as pr, store  # noqa: E402


@pytest.fixture
def world(tmp_path):
    with gen.isolated(tmp_path / "w") as paths:
        publish.REFUSED.clear()
        yield paths


@pytest.fixture
def world_monkeypatch(world):
    # Undo test patches while the isolated world is still active.
    with pytest.MonkeyPatch.context() as patch:
        yield patch


_before_world = {}


@pytest.fixture
def capture_before_world():
    _before_world.update(hex=secrets.token_hex, ulid=gen.h.new_ulid, host=socket.gethostname,
                         now=os.environ.get("AGORA_NOW"))


def test_world_without_patches(capture_before_world, world_monkeypatch):
    pass


def _assert_world_restored():
    assert secrets.token_hex is _before_world["hex"]
    assert gen.h.new_ulid is _before_world["ulid"]
    assert socket.gethostname is _before_world["host"]
    assert os.environ.get("AGORA_NOW") == _before_world["now"]


def test_world_without_patches_restored():
    _assert_world_restored()


def test_world_with_patches(capture_before_world, world_monkeypatch):
    world_monkeypatch.setattr(secrets, "token_hex", lambda n=None: "patched")
    world_monkeypatch.setattr(gen.h, "new_ulid", lambda: "patched")
    world_monkeypatch.setattr(socket, "gethostname", lambda: "patched")
    world_monkeypatch.setenv("AGORA_NOW", "patched")


def test_world_with_patches_restored():
    _assert_world_restored()



def rows(paths, name=pr.RESULTS_FILE) -> list[dict]:
    f = paths.state / name
    return [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines()] if f.exists() else []


def run_case(name, paths):
    """Prepare one of the golden cases, publish once; (return value, exception, rows)."""
    mp = gen._Patches()
    try:
        gen.CASES[name](paths, mp)
        publish.REFUSED.clear()
        before = rows(paths)
        ret = exc = None
        try:
            ret = store.upload_batch(store.Drive(paths), paths)
        except Exception as e:                                                       # noqa: BLE001
            exc = e
        return ret, exc, rows(paths)[len(before):]
    finally:
        mp.restore()


# --- C-1: one batch, one line per ID --------------------------------------------------------------


def test_c1_a_batch_of_two_writes_exactly_two_lines_with_one_batch_value(world):
    a = gen.new_session(world, "甲", send=False)
    b = gen.new_session(world, "乙", send=False)
    assert store.upload_batch(store.Drive(world), world) == []
    got = rows(world)
    assert len(got) == 2
    assert {r["id"] for r in got} == {f"agora:{a}", f"agora:{b}"}
    assert len({r["batch"] for r in got}) == 1 and len(got[0]["batch"]) == 8
    assert all(r["v"] == 1 and r["mode"] == "foreground" and r["g"] == 1 for r in got)


def test_c1_an_empty_outbox_writes_and_creates_nothing(world):
    assert store.upload_batch(store.Drive(world), world) == []
    assert not (world.state / pr.RESULTS_FILE).exists()


def test_c1_an_early_return_still_leaves_a_line_per_id(world, world_monkeypatch):
    gen.new_session(world, "甲", send=False)
    gen.new_session(world, "乙", send=False)
    world_monkeypatch.setenv("FAKE_RCLONE_FAIL", "copy")             # the segments copy fails: `return` before session.md
    assert len(store.upload_batch(store.Drive(world), world)) == 2
    got = rows(world)
    assert [r["result"] for r in got] == ["waiting", "waiting"] and all(r["code"] is None for r in got)


def test_c1_two_batches_of_one_command_give_the_id_two_lines_and_the_last_one_counts(world, world_monkeypatch):
    ulid = gen.new_session(world, send=False)
    seq = iter(["aaaaaaaa", "bbbbbbbb"])
    world_monkeypatch.setattr(pr.secrets, "token_hex", lambda n=None: next(seq))
    world_monkeypatch.setenv("FAKE_RCLONE_FAIL", "copy")
    store.upload_batch(store.Drive(world), world)
    world_monkeypatch.delenv("FAKE_RCLONE_FAIL")
    assert store.upload_batch(store.Drive(world), world) == []
    got = rows(world)
    assert [(r["batch"], r["result"]) for r in got] == [("aaaaaaaa", "waiting"), ("bbbbbbbb", "sent")]
    assert pr.latest(got)[f"agora:{ulid}"]["result"] == "sent"


# --- C-2: events, not the return list --------------------------------------------------------------


def _only(got):
    assert len(got) == 1, got
    return got[0]


def test_c2_success_is_sent(world):
    ret, exc, got = run_case("sent", world)
    assert ret == [] and exc is None and _only(got)["result"] == "sent"


def test_c2_a_lease_refusal_is_refused_with_its_code(world):
    ret, exc, got = run_case("refused_occupied", world)
    row = _only(got)
    assert ret and row["result"] == "refused" and row["code"] == "occupied"


def test_c2_a_plain_failure_is_waiting_with_no_code(world):
    ret, exc, got = run_case("waiting_failure", world)
    row = _only(got)
    assert row["result"] == "waiting" and row["code"] is None


def test_c2_a_session_md_copy_failure_waits(world, world_monkeypatch):
    """The early return after the session.md copy (not the segments') still leaves a `waiting` line."""
    gen.new_session(world, send=False)
    world_monkeypatch.setenv("FAKE_RCLONE_FAIL", "session.md")
    before = len(rows(world))
    assert store.upload_batch(store.Drive(world), world)
    assert _only(rows(world)[before:])["result"] == "waiting"


def test_c2_a_damaged_entry_is_quarantined_never_sent(world):
    ret, exc, got = run_case("quarantined", world)
    assert ret == [] and _only(got)["result"] == "quarantined"


def test_c2_a_legacy_entry_waits(world):
    ret, exc, got = run_case("legacy_waiting", world)
    row = _only(got)
    assert ret and row["result"] == "waiting" and row["code"] is None


def test_c2_a_rescued_edit_is_rescued_with_the_new_id_never_sent(world):
    ret, exc, got = run_case("rescued", world)
    row = _only(got)                                    # the new ID was not in the outbox when the round began
    assert row["result"] == "rescued" and row["rescued_as"] == "01ARZ3NDEKTSV4RRFFQ69G0002"
    assert row["id"] == "agora:01ARZ3NDEKTSV4RRFFQ69G0001"


def test_c2_a_rescue_that_returns_none_is_not_rescued(world, world_monkeypatch):
    import shutil
    ulid = gen.new_session(world)
    shutil.rmtree(gen._remote(world) / ulid)
    gen.edit(world, ulid, "救不回")
    world_monkeypatch.setattr(store, "_rescue_deleted", lambda *a, **kw: None)
    before = len(rows(world))
    store.upload_batch(store.Drive(world), world)
    assert _only(rows(world)[before:])["result"] == "waiting"


def test_c2_the_rebase_branch_is_waiting_never_sent(world):
    ret, exc, got = run_case("rebase_newer_version", world)
    row = _only(got)
    assert ret and row["result"] == "waiting"


def test_c2_an_exception_after_the_confirm_keeps_the_confirmed_sent_and_the_rest_waiting(world, world_monkeypatch):
    ok = gen.new_session(world, "會成功", send=False)
    held = gen.new_session(world, "舊格式", send=False)
    doc = world.outbox / held / "session.md"
    hdr, body = gen.h.split_document(doc.read_text(encoding="utf-8"))
    raw = hdr["agora"]["raw"]
    hdr["agora"]["raw"] = {"file": f"raw-{raw['md5'][:12]}.json", "md5": raw["md5"], "size": raw["size"]}
    doc.write_text(gen.h.dump_document(hdr, body), encoding="utf-8")
    world_monkeypatch.setattr(store, "_clean_segments", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError, match="boom"):
        store.upload_batch(store.Drive(world), world)
    assert {r["id"]: r["result"] for r in rows(world)} == {f"agora:{ok}": "sent", f"agora:{held}": "waiting"}


def test_c2_sent_is_registered_before_the_folder_is_removed(world, world_monkeypatch):
    """A failure right after the confirm must not turn a delivered entry into `waiting`."""
    ulid = gen.new_session(world, send=False)
    world_monkeypatch.setattr(store, "_forget_folder_record", lambda *a, **kw: (_ for _ in ()).throw(OSError("late")))
    with pytest.raises(OSError):
        store.upload_batch(store.Drive(world), world)
    assert _only(rows(world))["result"] == "sent"


def test_c2_sent_is_registered_before_the_folder_is_removed_even_if_rmtree_raises(world, world_monkeypatch):
    """The `done` folder's removal comes after the registration, not before it."""
    ulid = gen.new_session(world, send=False)
    real = store.shutil.rmtree

    def boom(path, *a, **kw):
        if Path(path).parent == world.outbox:
            raise OSError("rmtree")
        return real(path, *a, **kw)
    world_monkeypatch.setattr(store.shutil, "rmtree", boom)
    with pytest.raises(OSError, match="rmtree"):
        store.upload_batch(store.Drive(world), world)
    assert _only(rows(world))["result"] == "sent"


# --- C-2: the other three `rescued` registration points -----------------------------------------------


def _rescue_setup(world, monkeypatch, ulid, after, delay=None):
    trigger = Path(os.environ["FAKE_REMOTE"]).parent / "purge-after.json"
    trigger.write_text(json.dumps({"after": after, "purge": f"sessions/{ulid}"}), encoding="utf-8")
    monkeypatch.setenv("FAKE_RCLONE_PURGE_AFTER", str(trigger))
    if delay:
        monkeypatch.setenv("FAKE_RCLONE_DELAY", delay)
    return trigger


def _assert_rescued(world, ulid, trigger, before):
    assert not trigger.exists(), "the purge hook never fired - the test proved nothing"
    row = _only(rows(world)[before:])
    assert row["id"] == f"agora:{ulid}" and row["result"] == "rescued" and row["rescued_as"], row
    assert row["rescued_as"] != f"agora:{ulid}" and row["rescued_as"] != ulid


def test_c2_rescue_after_the_recheck_lists_it_gone_is_rescued(world, world_monkeypatch):
    """store.py: the re-check listing right before the copies finds the folder gone."""
    ulid = gen.new_session(world)
    gen.edit(world, ulid, "再列一次時已被刪")
    gen.store.Drive(world)                                  # folder id cached
    trigger = _rescue_setup(world, world_monkeypatch, ulid, "lsjson", delay="0.2")
    before = len(rows(world))
    store.upload_batch(store.Drive(world), world)
    _assert_rescued(world, ulid, trigger, before)


def test_c2_rescue_when_the_folder_goes_during_the_copies_is_rescued(world, world_monkeypatch):
    """store.py: the confirmation sees the folder id moved (purged and re-created by our own copy)."""
    ulid = gen.new_session(world)
    gen.edit(world, ulid, "copy 期間被刪")
    trigger = _rescue_setup(world, world_monkeypatch, ulid, "seg-")
    before = len(rows(world))
    store.upload_batch(store.Drive(world), world)
    _assert_rescued(world, ulid, trigger, before)


def test_c2_rescue_from_a_previous_rounds_folder_record_is_rescued(world, world_monkeypatch):
    """store.py: an earlier round died after copying (its folder record names an id that is gone now)."""
    ulid = gen.new_session(world)
    gen.edit(world, ulid, "上一輪留下紀錄")
    on_drive = sorted(f.name for f in (gen._remote(world) / ulid).iterdir())      # all of it is "ours" from that round
    store._note_folder_record(world, ulid, "an-id-from-an-earlier-round", on_drive, lambda *_: None)
    before = len(rows(world))
    store.upload_batch(store.Drive(world), world)
    row = _only(rows(world)[before:])
    assert row["result"] == "rescued" and row["rescued_as"], row


# --- C-3: the same refusal as the markers and the exit code ----------------------------------------


def _lease_held_by_other(world, ulid):
    data = {"version": 1, "session_id": f"agora:{ulid}", "owner_id": gen.OTHER, "host": socket.gethostname(),
            "agent": None, "started_at": lease.timestamp(gen.NOW - 100), "expires_at": lease.timestamp(gen.NOW + 500),
            "ttl": 600, "lease_epoch": 1}
    (gen._remote(world) / ulid / "lease.json").write_text(json.dumps(data), encoding="utf-8")


def test_c3_a_foreground_refusal_matches_the_marker_line_and_exit_7(world, capsys):
    held = gen.new_session(world, "被占住")
    _lease_held_by_other(world, held)
    gen.edit(world, held, "被拒的修改")
    free = gen.new_session(world, "沒人占", send=False)
    capsys.readouterr()
    code = cli.main(["push", "session", f"agora:{held}", f"agora:{free}"])
    err = capsys.readouterr().err
    assert code == 7
    marker = [l for l in err.splitlines() if l.startswith("agora-lease-")]
    assert marker == [f"agora-lease-conflict agora:{held}"]
    latest = pr.latest(rows(world))
    assert latest[f"agora:{held}"]["result"] == "refused" and latest[f"agora:{held}"]["code"] == "occupied"
    assert latest[f"agora:{free}"]["result"] == "sent"


def test_c3_another_commands_refused_id_has_a_line_but_no_marker_and_no_exit_effect(world, capsys):
    other = gen.new_session(world, "別人的")
    mine = gen.new_session(world, "我的", send=False)
    _lease_held_by_other(world, other)
    gen.edit(world, other, "別的指令留下的修改")
    before = rows(world)
    capsys.readouterr()
    code = cli.main(["push", "session", f"agora:{mine}"])
    err = capsys.readouterr().err
    assert code == 0, err
    assert not [l for l in err.splitlines() if l.startswith("agora-lease-")]
    new_rows = rows(world)[len(before):]
    assert all(row["id"] != f"agora:{other}" for row in new_rows)
    assert (world.outbox / other).is_dir()


def test_c3_the_background_run_records_the_refusal_of_an_unselected_id(world):
    # review L-1 (#777): the foreground push above no longer touches this id, so its refusal line comes from the background
    other = gen.new_session(world, "別人的")
    _lease_held_by_other(world, other)
    gen.edit(world, other, "別的指令留下的修改")
    before = rows(world)
    assert background.run(world, notices=True) == 0
    got = pr.latest(rows(world)[len(before):])
    assert got[f"agora:{other}"]["result"] == "refused" and got[f"agora:{other}"]["code"] == "occupied"


# --- C-4: atomic append, never an effect on the publish -----------------------------------------


def test_c4_a_write_failure_changes_neither_result_nor_return_and_warns_once(world, world_monkeypatch, capsys):
    ulid = gen.new_session(world, send=False)
    world_monkeypatch.setattr(pr, "_warned", False)

    def refuse(path, line):
        raise OSError("read-only")
    world_monkeypatch.setattr(pr, "append_line", refuse)
    capsys.readouterr()
    assert store.upload_batch(store.Drive(world), world) == []
    assert (gen._remote(world) / ulid / "session.md").is_file()
    gen.new_session(world, "再一批", send=False)
    store.upload_batch(store.Drive(world), world)
    err = capsys.readouterr().err
    assert err.count("發佈結果寫不進") == 1
    assert rows(world) == []


def test_c4_an_owner_over_256_bytes_is_null_and_the_line_stays_short(world, world_monkeypatch):
    world_monkeypatch.setenv("ANGAREION_IDENTITY", "o" * 300)
    gen.new_session(world, send=False)
    store.upload_batch(store.Drive(world), world)
    row = _only(rows(world))
    assert row["owner"] is None
    assert len((world.state / pr.RESULTS_FILE).read_bytes()) < 4096


def test_c4_an_owner_is_the_angareion_identity(world):
    gen.new_session(world, send=False)
    store.upload_batch(store.Drive(world), world)
    assert _only(rows(world))["owner"] == gen.ME


def test_c4_lease_owner_env_wins_over_the_angareion_identity(world, world_monkeypatch):
    world_monkeypatch.setenv("AGORA_LEASE_OWNER", "x")
    gen.new_session(world, send=False)
    store.upload_batch(store.Drive(world), world)
    assert _only(rows(world))["owner"] == "x"


def test_c4_an_invalid_lease_owner_env_is_null_without_falling_back(world, world_monkeypatch):
    world_monkeypatch.setenv("AGORA_LEASE_OWNER", "bad owner!")
    gen.new_session(world, send=False)
    store.upload_batch(store.Drive(world), world)
    assert _only(rows(world))["owner"] is None


APPENDER = """
import sys, json
from agora import publish_results as pr
from pathlib import Path
path, who = Path(sys.argv[1]), int(sys.argv[2])
for n in range(200):
    pr.append_line(path, (json.dumps({"p": who, "n": n, "pad": "x" * 150}) + "\\n").encode())
"""


def test_c4_four_unlocked_writers_never_overwrite_or_interleave(tmp_path):
    target = tmp_path / "shared.jsonl"
    procs = [subprocess.Popen([sys.executable, "-c", APPENDER, str(target), str(i)], env=dict(os.environ))
             for i in range(4)]
    for p in procs:
        assert p.wait(timeout=120) == 0
    lines = target.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 800
    seen = sorted((d["p"], d["n"]) for d in map(json.loads, lines))
    assert seen == [(p, n) for p in range(4) for n in range(200)]


# --- C-5: nothing existing changes (golden) ---------------------------------------------------------


@pytest.mark.parametrize("name", list(gen.CASES))
def test_c5_stderr_outbox_state_and_return_equal_the_golden_made_before_the_recorder(name, tmp_path):
    golden = json.loads((GOLDEN / f"{name}.json").read_text(encoding="utf-8"))
    assert gen.run_case(name, tmp_path / name) == golden


def test_c5_the_golden_does_not_depend_on_the_machines_hostname(tmp_path, monkeypatch):
    monkeypatch.setattr(socket, "gethostname", lambda: "some-other-box")
    golden = json.loads((GOLDEN / "refused_occupied.json").read_text(encoding="utf-8"))
    assert gen.run_case("refused_occupied", tmp_path / "x") == golden


# --- C-6: roll-over and the reader ------------------------------------------------------------------


def put(path: Path, g: int, tags: list[str], *, mode="a") -> None:
    with open(path, mode, encoding="utf-8") as f:
        for t in tags:
            f.write(json.dumps({"v": 1, "g": g, "id": f"agora:{t}", "result": "waiting"}) + "\n")


def ids(got) -> list[str]:
    return [r["id"].split(":")[1] for r in got]


def test_c6_the_background_uploader_rolls_a_large_file_and_the_new_file_has_g_plus_one(world):
    main = world.state / pr.RESULTS_FILE
    put(main, 3, ["x"] * 20000)
    assert main.stat().st_size > pr.MAX_BYTES
    gen.new_session(world, send=False)
    background.run(world, notices=True)
    assert (world.state / pr.ROLLED_FILE).stat().st_size > pr.MAX_BYTES
    got = rows(world)
    assert len(got) == 1 and got[0]["g"] == 4 and got[0]["mode"] == "background" and got[0]["result"] == "sent"


def test_c6_a_foreground_run_does_not_roll(world):
    main = world.state / pr.RESULTS_FILE
    put(main, 3, ["x"] * 20000)
    gen.new_session(world, send=False)
    background.run(world)                 # inline / push: notices is False
    assert not (world.state / pr.ROLLED_FILE).exists()
    assert rows(world)[-1]["g"] == 3 and rows(world)[-1]["mode"] == "foreground"


def test_c6_g_comes_from_the_files_never_from_the_clock(tmp_path):
    state = tmp_path
    assert pr.current_generation(state) == 1                           # nothing readable: 0 + 1
    put(state / pr.ROLLED_FILE, 7, ["a"])
    assert pr.current_generation(state) == 8                           # just after a roll-over
    put(state / pr.RESULTS_FILE, 8, ["b"])
    assert pr.current_generation(state) == 8


def test_c6_reader_one_roll_reads_the_old_tail_then_the_new_file_without_loss(tmp_path):
    main, old = tmp_path / pr.RESULTS_FILE, tmp_path / pr.ROLLED_FILE
    put(main, 1, ["a", "b", "c"])
    got, cur, lost = pr.read_new(tmp_path, None)
    assert ids(got) == ["a", "b", "c"] and not lost and cur[0] == 1
    put(main, 1, ["d", "e"])
    os.replace(main, old)
    put(main, 2, ["f", "g", "h", "i"])
    got, cur2, lost = pr.read_new(tmp_path, cur)
    assert ids(got) == ["d", "e", "f", "g", "h", "i"] and not lost and cur2[0] == 2
    assert pr.read_new(tmp_path, cur2) == ([], cur2, False)


def test_c6_reader_a_half_written_last_line_waits(tmp_path):
    main = tmp_path / pr.RESULTS_FILE
    put(main, 1, ["a"])
    with open(main, "a") as f:
        f.write('{"v": 1, "g": 1, "id": "agora:b"')
    got, cur, lost = pr.read_new(tmp_path, None)
    assert ids(got) == ["a"] and not lost
    with open(main, "a") as f:
        f.write(', "result": "sent"}\n')
    assert ids(pr.read_new(tmp_path, cur)[0]) == ["b"]


def test_c6_reader_two_rolls_between_reads_report_lost(tmp_path):
    main, old = tmp_path / pr.RESULTS_FILE, tmp_path / pr.ROLLED_FILE
    put(main, 1, ["a", "b"])
    _, cur, _ = pr.read_new(tmp_path, None)
    put(main, 1, ["c"])
    os.replace(main, old)
    put(main, 2, ["d"])
    os.replace(main, old)                 # the tail `c` is gone
    put(main, 3, ["e"])
    got, cur2, lost = pr.read_new(tmp_path, cur)
    assert lost and ids(got) == ["d", "e"] and cur2[0] == 3


def test_c6_reader_a_roll_between_open_and_read_is_not_a_loss(tmp_path, monkeypatch):
    main, old = tmp_path / pr.RESULTS_FILE, tmp_path / pr.ROLLED_FILE
    put(main, 1, ["a", "b", "c"])
    first, cur, _ = pr.read_new(tmp_path, None)
    put(main, 1, ["d"])
    real_open, calls = pr._open, []

    def open_then_roll(path):
        fd = real_open(path)
        calls.append(path.name)
        if len(calls) == 1:               # the main file is open (it must be first); the roll lands before `.1` is looked at
            os.replace(main, old)
            put(main, 2, ["e", "f"])
        return fd
    monkeypatch.setattr(pr, "_open", open_then_roll)
    got, cur2, lost = pr.read_new(tmp_path, cur)
    monkeypatch.setattr(pr, "_open", real_open)
    assert ids(got) == ["d"] and not lost
    got, cur3, lost = pr.read_new(tmp_path, cur2)
    assert ids(got) == ["e", "f"] and not lost and cur3[0] == 2


def test_c6_reader_a_main_file_two_generations_ahead_of_the_rolled_one_is_lost(tmp_path):
    main, old = tmp_path / pr.RESULTS_FILE, tmp_path / pr.ROLLED_FILE
    put(old, 1, ["a"])
    _, cur, _ = pr.read_new(tmp_path, None)
    assert cur[0] == 1
    put(old, 1, ["b"])
    put(main, 3, ["c"])                   # a generation (2) went by between `.1` and the main file
    got, cur2, lost = pr.read_new(tmp_path, cur)
    assert lost and ids(got) == ["b", "c"] and cur2[0] == 3


def test_c6_reader_an_offset_past_the_end_reads_from_zero_and_is_lost(tmp_path):
    main = tmp_path / pr.RESULTS_FILE
    put(main, 1, ["a", "b"])
    got, cur, lost = pr.read_new(tmp_path, (1, 10_000))
    assert lost and ids(got) == ["a", "b"]


def test_c6_reader_a_g_that_went_backwards_is_lost_not_ignored(tmp_path):
    main = tmp_path / pr.RESULTS_FILE
    put(main, 1, ["a"])
    got, cur, lost = pr.read_new(tmp_path, (5, 0))
    assert lost and ids(got) == ["a"] and cur[0] == 1


def test_c6_reader_does_not_touch_the_files(tmp_path):
    main = tmp_path / pr.RESULTS_FILE
    put(main, 1, ["a"])
    before = (main.stat().st_mtime_ns, main.read_bytes(), sorted(p.name for p in tmp_path.iterdir()))
    pr.read_new(tmp_path, None)
    assert before == (main.stat().st_mtime_ns, main.read_bytes(), sorted(p.name for p in tmp_path.iterdir()))


# --- C-7: capabilities -------------------------------------------------------------------------------


def test_c7_capabilities_name_the_file_the_batch_really_writes(world, capsys):
    capsys.readouterr()
    assert cli.main(["capabilities", "--json"]) == 0
    caps = json.loads(capsys.readouterr().out)["capabilities"]
    assert caps["publish_results_jsonl"] is True
    assert isinstance(caps["publish_results_file"], str) and isinstance(caps["version"], int)
    gen.new_session(world, send=False)
    store.upload_batch(store.Drive(world), world)
    assert (world.state / caps["publish_results_file"]).is_file()
    assert caps["publish_results_file"] == pr.RESULTS_FILE == fingerprint.capabilities_payload()["capabilities"]["publish_results_file"]
