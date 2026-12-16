import _guard  # noqa: F401  (T8: these helpers need isolation)

"""#634 (design v3, C-1..C-18): rclone's reply that is not decodable text is no answer.

`Drive._run` is the one boundary: stdout is always decoded strictly, a failure (rc != 0) also
decodes stderr strictly, and a success (rc == 0) does not read stderr at all. Undecodable bytes
become `StoreError(returncode=None, one fixed message)` - never a `UnicodeDecodeError` running
past every caller, and never "not there". Every caller keeps its existing `except StoreError`
branch.

T-1..T-17 from design §6.1. The bytes really go through `_run`'s decode: a wrapper script `cat`s
a file of them, so no test replaces `_run` with one that raises the exception for us (#607's
lesson). No locale is involved.
"""

import json
import shutil
import sys
from pathlib import Path

import pytest

from agora import background, cache, cli, migrate, store
from test_continue_directed_look import ready  # noqa: F401  (T-7: the one directed look)
from test_segment_write import (FAKE, _drive_folder, _header, _stage, _update_session,
                                data_of, env)  # noqa: F401
from test_store import remote  # noqa: F401  (T-7: `ready` asks for it)

#: The fixed message, written out here on purpose (design C-1): a test that reads it back
#: from the implementation could not notice the text being changed.
MSG = "rclone 的輸出不是可解碼的 UTF-8 文字（讀不懂，沒有定論）"

#: The whole recursive listing: what `list_sessions` and `list_sessions_with_ids` run.
RECURSIVE = "gdrive:sessions -R "


# --- helpers ------------------------------------------------------------------------------------


def _reply_bytes(tmp_path, monkeypatch, body: bytes | None, *, match: str,
                 err: bytes = b"", rc: int = 0, nth: int | None = None,
                 name: str = "rclone-bytes") -> Path:
    """rclone wrapper: an argv containing `match` answers the bytes in `body` on stdout and
    `err` on stderr, then exits `rc`; everything else is the fake. `nth` restricts it to the
    Nth such call (1-based). `body=None` runs the real fake (so its work really happens) and
    only adds `err` to stderr - for a run that succeeds with a bad byte on stderr (T-16/T-17).

    Returns the counter file, so a test can say how many times the call was made.
    """
    out_path = tmp_path / f"{name}.out"
    if body is not None:
        out_path.write_bytes(body)
    err_path = tmp_path / f"{name}.err"
    err_path.write_bytes(err)
    counter = tmp_path / f"{name}.count"
    wrapper = tmp_path / f"{name}.sh"
    nth_test = f'[ "$n" -eq {nth} ]' if nth else "true"
    if body is None:
        answer = (f'      {sys.executable} {FAKE} "$@" 2>/dev/null\n'
                  "      rc=$?\n"
                  f'      cat "{err_path}" >&2\n'
                  "      exit $rc\n")
    else:
        answer = (f'      cat "{out_path}"\n'
                  f'      cat "{err_path}" >&2\n'
                  f"      exit {rc}\n")
    wrapper.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f'  *"{match}"*)\n'
        f'    n=$(cat "{counter}" 2>/dev/null || echo 0); n=$((n+1)); echo "$n" > "{counter}"\n'
        f"    if {nth_test}; then\n"
        f"{answer}"
        "    fi\n"
        "    ;;\n"
        "esac\n"
        f'exec {sys.executable} {FAKE} "$@"\n'
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    return counter


def _listed(paths) -> str:
    x, _ = _stage(paths, data_of(1, tag=3))
    store.upload_batch(store.Drive(paths), paths)
    return x


def _purges(remote: Path) -> int:
    log = remote.parent / "calls.log"
    if not log.exists():
        return 0
    return sum(1 for line in log.read_text().splitlines() if "purge" in json.loads(line))


def _copies(remote: Path) -> int:
    log = remote.parent / "calls.log"
    if not log.exists():
        return 0
    return sum(1 for line in log.read_text().splitlines() if {"copy", "copyto"} & set(json.loads(line)))


def _planted_sync_state(paths):
    """Index markers, a cursor, an unfinished record and a stamp, all as a good round left them."""
    index = store.Index(paths)
    ghost = "A" * 26
    index.add_missing([ghost])
    (paths.state / store.MISSING_CURSOR).write_text(ghost)
    (paths.state / store.UNFINISHED_FILE).write_text(json.dumps({}))
    (paths.state / "last-sync").write_text("123.0")
    return ghost


def _same_state(paths, ghost):
    index = store.Index(paths)
    return (index.missing_in_cloud() == [ghost]
            and (paths.state / store.MISSING_CURSOR).read_text() == ghost
            and (paths.state / store.UNFINISHED_FILE).read_text() == json.dumps({})
            and (paths.state / "last-sync").read_text() == "123.0")


# --- T-1: C-1, the stdout answer is always decoded strictly -------------------------------------


@pytest.mark.parametrize("body", [b"\xff", b'[{"Name": "\xff"}]'],
                         ids=["bad-byte", "bad-inside-json-string"])
def test_t1_c1_undecodable_stdout_is_one_store_error(env, tmp_path, monkeypatch, body):
    """rc=0 and stdout is not UTF-8 (also when it looks like JSON and is bad inside a string):
    one StoreError, returncode None, the fixed message, no output quoted, no cause."""
    _reply_bytes(tmp_path, monkeypatch, body, match="lsjson gdrive:sessions")
    drive = store.Drive(store.Paths.from_env())
    with pytest.raises(store.StoreError) as got:
        drive._run("lsjson", "gdrive:sessions", root=False)
    assert got.value.returncode is None
    assert str(got.value) == MSG
    assert str(got.value) == store._UNREADABLE_REPLY   # and the implementation says the same
    assert "directory not found" not in str(got.value)
    assert got.value.__cause__ is None


# --- T-2: C-18, rc=0 means stderr is not read --------------------------------------------------


def test_t2_c18_undecodable_stderr_with_rc0_is_still_a_success(env, tmp_path, monkeypatch, capsys):
    """rc=0 with an undecodable byte on stderr: the answer stands. A read that worked is not a
    failure, and nothing warns."""
    _reply_bytes(tmp_path, monkeypatch, b"[]", match="gdrive:sessions", err=b"\xff")
    paths = store.Paths.from_env()
    drive = store.Drive(paths)
    assert drive._run("lsjson", "gdrive:sessions", root=False) == "[]"
    assert drive.list_one("01GXX0000000000000000C18A") == {}
    assert drive.list_sessions() == {}
    assert capsys.readouterr().err == ""


# --- T-3 / T-4: C-3 vs C-2, what a failure's stderr decides ------------------------------------


def test_t3_c3_rc3_with_undecodable_stderr_is_a_failed_look_not_gone(env, tmp_path, monkeypatch):
    """rc=3 but the stderr cannot be read: no answer. It must not carry rc=3 into
    `_directed_look` (that would read as `gone`), and the message must not contain the words."""
    ulid = "01GXX0000000000000000RC3BAD"
    _reply_bytes(tmp_path, monkeypatch, b"", match=f"lsjson gdrive:sessions/{ulid}", err=b"\xff", rc=3)
    drive = store.Drive(store.Paths.from_env())
    look = store._directed_look(drive, ulid)
    assert look.there is None and store._folder_state(look) == "failed"
    assert look.error is not None and look.error.returncode is None
    assert str(look.error) == MSG and "directory not found" not in str(look.error)
    with pytest.raises(store.StoreError) as got:
        drive.list_one(ulid)
    assert got.value.returncode is None and str(got.value) == MSG


def test_t4_c2_a_readable_failure_is_still_gone_and_keeps_its_rc(env, tmp_path, monkeypatch):
    """C-2 unchanged: rc=3 with readable stderr is still `gone`/`returncode == 3`, and any other
    rc keeps its own number."""
    gone = "01GXX0000000000000000RC3OK"
    _reply_bytes(tmp_path, monkeypatch, b"", match=f"lsjson gdrive:sessions/{gone}",
                 err=b"error listing: directory not found", rc=3)
    look = store._directed_look(store.Drive(store.Paths.from_env()), gone)
    assert store._folder_state(look) == "gone"
    assert look.error is not None and look.error.returncode == 3

    other = "01GXX0000000000000000RC1OK"
    _reply_bytes(tmp_path, monkeypatch, b"", match=f"lsjson gdrive:sessions/{other}",
                 err=b"boom", rc=1, name="rclone-bytes-rc1")
    look = store._directed_look(store.Drive(store.Paths.from_env()), other)
    assert store._folder_state(look) == "failed"
    assert look.error is not None and look.error.returncode == 1


# --- T-5: C-4, the bootstrap listing ------------------------------------------------------------


def test_t5_c4_an_undecodable_bootstrap_reply_is_a_store_error(env, tmp_path, monkeypatch):
    """No root ID yet: the bootstrap listing in `folder_id()` cannot be decoded. It is a
    StoreError (not a UnicodeDecodeError), returncode None - the JSON misread half is still
    `test_lost_in_cloud_608.py::test_lost_in_cloud_bootstrap_unreadable_is_false`."""
    _reply_bytes(tmp_path, monkeypatch, b"\xff", match="lsjson gdrive: --dirs-only")
    with pytest.raises(store.StoreError) as got:
        store.Drive(store.Paths.from_env()).list_sessions()
    assert got.value.returncode is None
    assert str(got.value) == MSG


# --- T-6: C-6, sync ----------------------------------------------------------------------------


def test_t6_c6_sync_reads_an_undecodable_listing_as_offline_and_moves_nothing(
        env, tmp_path, monkeypatch, capsys):
    paths = store.Paths.from_env()
    _listed(paths)
    ghost = _planted_sync_state(paths)
    looks = []
    real = store.Drive.list_one

    def counted(self, *a, **k):
        looks.append(a[0])
        return real(self, *a, **k)
    monkeypatch.setattr(store.Drive, "list_one", counted)
    _reply_bytes(tmp_path, monkeypatch, b"\xff", match=RECURSIVE)

    index = store.sync(paths, throttle=False, kick=False)

    assert isinstance(index, store.Index)
    err = capsys.readouterr().err
    assert store.OFFLINE_NOTE in err and MSG in err
    assert _same_state(paths, ghost)
    assert looks == [], "an undecodable listing is not turned into per-session looks"
    with pytest.raises(store.StoreError) as got:
        store.sync(paths, throttle=False, kick=False, strict=True)
    assert str(got.value) == MSG


# --- T-7: C-7, seen_current --------------------------------------------------------------------


def test_t7_c7_seen_current_reads_an_undecodable_look_as_failed(ready, tmp_path, monkeypatch):
    """The one look's bytes are not UTF-8 on the real Drive: None, exactly one warning (the
    failed-look one, not the deleted `except`'s "回應讀不懂"), exactly one look."""
    p, index, ulid, _ = ready
    counter = _reply_bytes(tmp_path, monkeypatch, b"\xff", match=f"lsjson gdrive:sessions/{ulid}", nth=1)
    warnings = []
    assert store.seen_current(p, index, ulid, store.Drive(p), warn=warnings.append) is None
    assert len(warnings) == 1, warnings
    assert f"直接查 {ulid} 沒有定論（查詢失敗或逾時），改走完整同步" == warnings[0]
    assert "回應讀不懂" not in warnings[0]
    assert counter.read_text().strip() == "1"


# --- T-8: C-8, really_gone ---------------------------------------------------------------------


def test_t8_c8_really_gone_reads_an_undecodable_look_as_false(env, tmp_path, monkeypatch):
    paths = store.Paths.from_env()
    ulid = _listed(paths)
    _reply_bytes(tmp_path, monkeypatch, b"\xff", match=f"lsjson gdrive:sessions/{ulid}")
    said = []
    assert store.really_gone(store.Drive(paths), ulid, said.append) is False
    assert len(said) == 1, said
    assert "直接查也失敗" in said[0] and MSG in said[0]


# --- T-9 / T-17: C-9 / C-18, the trash queue ---------------------------------------------------


def _queued(paths):
    a = _listed(paths)
    b, _ = _stage(paths, data_of(1, tag=4))
    store.upload_batch(store.Drive(paths), paths)
    paths.trash_queue.mkdir(parents=True, exist_ok=True)
    for ulid in (a, b):
        (paths.trash_queue / ulid).write_text("")
    return a, b


def test_t9_c9_an_undecodable_purge_failure_does_not_stop_the_queue(
        env, tmp_path, monkeypatch, capsys):
    """A purge that fails (rc=3) with an undecodable stderr is no answer: the queue tries the
    next ULID, both stay queued, and both folders are still on Drive."""
    paths = store.Paths.from_env()
    a, b = _queued(paths)
    counter = _reply_bytes(tmp_path, monkeypatch, b"", match="purge ", err=b"\xff", rc=3)

    background.process_trash_queue(paths, store.Drive(paths))

    err = capsys.readouterr().err
    assert counter.read_text().strip() == "2", "both ULIDs were tried"
    assert err.count("移到 Drive 垃圾桶失敗") == 2
    assert (paths.trash_queue / a).exists() and (paths.trash_queue / b).exists()
    assert _drive_folder(tmp_path / "remote", a).is_dir()
    assert _drive_folder(tmp_path / "remote", b).is_dir()


def test_t17_c9_c18_an_undecodable_stderr_on_a_successful_purge_still_deletes(
        env, tmp_path, monkeypatch, capsys):
    """rc=0 with a bad byte on stderr is a successful purge (C-18): the folder really goes, the
    queue file goes, and nothing is said about a failure."""
    paths = store.Paths.from_env()
    a, b = _queued(paths)
    before = _purges(tmp_path / "remote")
    _reply_bytes(tmp_path, monkeypatch, None, match="purge ", err=b"\xff")

    background.process_trash_queue(paths, store.Drive(paths))

    assert _purges(tmp_path / "remote") - before == 2
    assert not (paths.trash_queue / a).exists() and not (paths.trash_queue / b).exists()
    assert not _drive_folder(tmp_path / "remote", a).exists()
    assert not _drive_folder(tmp_path / "remote", b).exists()
    err = capsys.readouterr().err
    assert "移到 Drive 垃圾桶失敗" not in err
    # C-18 and not the failure-then-confirm road: a purge reported as failed would be settled
    # by a listing and a look and say this - the purge itself never failed here.
    assert "當成刪掉" not in err


# --- T-16: C-18, a successful copy with a bad byte on stderr -----------------------------------


def test_t16_c18_an_undecodable_stderr_on_a_successful_copyto_still_uploads(
        env, tmp_path, monkeypatch):
    """rc=0 with an undecodable byte on stderr: the `copyto` really happened and is a success.
    `Drive.upload` returns, the file is on the fake Drive, and a push does not fail on it."""
    paths = store.Paths.from_env()
    ulid = _listed(paths)
    store.sync(paths, throttle=False, kick=False)
    local = paths.mirror / ulid / "session.md"
    assert local.is_file()
    _reply_bytes(tmp_path, monkeypatch, None, match="copyto ", err=b"\xff")
    drive = store.Drive(paths)

    drive.upload(local, ulid, "session.md")          # not one exception for a byte on stderr

    on_drive = _drive_folder(tmp_path / "remote", ulid) / "session.md"
    assert on_drive.read_bytes() == local.read_bytes()
    store.push_mirror(drive, paths, ulid, {})        # and a push is not failed by it either


# --- T-10: C-10, `_lost_in_cloud` ---------------------------------------------------------------


def test_t10_c10_lost_in_cloud_answers_false_and_asks_twice(env, tmp_path, monkeypatch):
    paths = store.Paths.from_env()
    x = _listed(paths)
    shutil.rmtree(_drive_folder(tmp_path / "remote", x))          # the look says "not there"
    calls = {"look": 0, "full": 0}
    real_one, real_full = store.Drive.list_one, store.Drive.list_sessions

    def one(self, *a, **k):
        calls["look"] += 1
        return real_one(self, *a, **k)

    def full(self, *a, **k):
        calls["full"] += 1
        return real_full(self, *a, **k)
    monkeypatch.setattr(store.Drive, "list_one", one)
    monkeypatch.setattr(store.Drive, "list_sessions", full)
    _reply_bytes(tmp_path, monkeypatch, b"\xff", match=RECURSIVE)

    assert cli._lost_in_cloud(paths, f"agora:{x}") is False
    assert calls == {"look": 1, "full": 1}


# --- T-11: C-11, upload_batch ------------------------------------------------------------------


def test_t11_c11_upload_batch_keeps_the_update_and_confirms_nothing(
        env, tmp_path, monkeypatch, capsys):
    """Every listing is undecodable: the update waits (not sent), the new id goes up but cannot
    be confirmed, both stay in the outbox, and nothing is purged."""
    paths = store.Paths.from_env()
    x = _listed(paths)
    _update_session(paths, env, x, "還沒上傳的新版", data=data_of(1, tag=9))
    y, _ = _stage(paths, data_of(1, tag=7))
    before = _purges(tmp_path / "remote")
    # The update's own looks (C-13: existence, re-check, confirmation - PR-3 dropped the
    # whole listing they used to be) and the new id's confirmation look are undecodable;
    # C-2 (#817) made that confirmation a directed look too. Every one of them is the same
    # failure at the same boundary: a reply that cannot be read is not an answer.
    body = tmp_path / "undecodable.reply"
    body.write_bytes(b"\xff")
    wrapper = tmp_path / "rclone-bytes"
    wrapper.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f'  *"lsjson gdrive:sessions/{x} "*|*"lsjson gdrive:sessions/{y}"*)\n'
        f'    cat "{body}"\n'
        "    exit 0;;\n"
        "esac\n"
        f'exec {sys.executable} {FAKE} "$@"\n'
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))

    left = store.upload_batch(store.Drive(paths), paths)

    err = capsys.readouterr().err
    assert x in left and y in left
    assert (paths.outbox / x).is_dir() and (paths.outbox / y).is_dir()
    assert _drive_folder(tmp_path / "remote", y).is_dir(), "the new id's files did go up"
    assert _purges(tmp_path / "remote") == before
    # x could not be asked at all (its look was unreadable); y went up but its
    # confirmation could not read the answer.
    assert "直接查失敗" in err and f"存在檢查 {x}" in err
    assert "列不出 Drive 的檔案" in err and "沒能確認" in err


# --- T-12 / T-12b: C-12, push and fetch_raw ----------------------------------------------------


def test_t12a_c12_push_chunked_undecodable_pre_check_sends_nothing(env, tmp_path, monkeypatch):
    """The pre-send look cannot be decoded: a StoreError, and not one copy - it must not read
    as "the folder is not there, send all of it"."""
    paths = store.Paths.from_env()
    ulid = _listed(paths)
    _reply_bytes(tmp_path, monkeypatch, b"\xff", match=f"lsjson gdrive:sessions/{ulid}")
    before = _copies(tmp_path / "remote")

    with pytest.raises(store.StoreError) as got:
        store.push_mirror(store.Drive(paths), paths, ulid, {})
    assert str(got.value) == MSG
    assert _copies(tmp_path / "remote") == before


def test_t12a2_c12_session_md_only_undecodable_post_check_is_not_success(
        env, tmp_path, monkeypatch):
    """A merge (no raw): session.md goes up, then the one check cannot be decoded. A StoreError
    - not an md5 mismatch and not a success."""
    paths = store.Paths.from_env()
    hdr = _header("只有 session.md")
    ulid = hdr["id"].split(":", 1)[1]
    folder = store.stage(paths, hdr, "## user\n只有 session.md\n", None)     # no raw: a merge
    store.remember(paths, folder)
    store.upload_batch(store.Drive(paths), paths)
    _reply_bytes(tmp_path, monkeypatch, b"\xff", match=f"lsjson gdrive:sessions/{ulid}")
    before = _copies(tmp_path / "remote")

    with pytest.raises(store.StoreError) as got:
        store.push_mirror(store.Drive(paths), paths, ulid, {})
    assert str(got.value) == MSG and "md5 不符" not in str(got.value)
    assert _copies(tmp_path / "remote") > before, "session.md went up before the check"


def test_t12b_c12_fetch_raw_undecodable_segment_download_is_a_store_error(
        env, tmp_path, monkeypatch):
    """The segments are on Drive but the `copy --files-from` answer is not decodable: the raw is
    not assembled, a StoreError names the segment download, and no half raw is left behind."""
    paths = store.Paths.from_env()
    ulid = _listed(paths)
    index = store.sync(paths, throttle=False, kick=False)
    header = index.header(ulid)
    for stale in (paths.mirror / ulid).glob("raw-*.json"):
        stale.unlink()                       # the mirror no longer has it: fetch_raw asks Drive
    _reply_bytes(tmp_path, monkeypatch, b"\xff", match=f"copy gdrive:sessions/{ulid} ")

    with pytest.raises(store.StoreError) as got:
        store.fetch_raw(paths, store.Drive(paths), ulid, header)
    assert "raw 段下載失敗" in str(got.value) and MSG in str(got.value)
    assert not list((paths.mirror / ulid).glob("raw-*.json"))


# --- T-13: C-13, pull and push -----------------------------------------------------------------


TWO = ("01GXX0000000000000000PQRSA", "01GXX0000000000000000PQRSB")   # valid Crockford ULIDs (no I L O U)


def test_t13_c13_pull_undecodable_listing_cannot_reach_for_every_id(
        env, tmp_path, monkeypatch, capsys):
    paths = store.Paths.from_env()
    for ulid in TWO:
        (paths.mirror / ulid).mkdir(parents=True)
        (paths.mirror / ulid / "session.md").write_text("本機的副本")
    _reply_bytes(tmp_path, monkeypatch, b"\xff", match=RECURSIVE)

    assert cache.pull(paths, list(TWO), {}) == (0, 2)
    err = capsys.readouterr().err
    assert err.count("連不上 Drive") == 2 and "雲端沒有" not in err

    assert cache.pull(paths, list(TWO), {}, not_exist_delete=True) == (0, 2)
    err = capsys.readouterr().err
    assert "本機的副本已刪" not in err
    assert all((paths.mirror / u / "session.md").is_file() for u in TWO)


def test_t13b_c13_push_undecodable_listing_writes_nothing(env, tmp_path, monkeypatch, capsys):
    paths = store.Paths.from_env()
    _listed(paths)
    before = _copies(tmp_path / "remote")
    _reply_bytes(tmp_path, monkeypatch, b"\xff", match=RECURSIVE)

    assert cache.push(paths, [f"agora:{u}" for u in TWO], {}) == (0, 2)
    err = capsys.readouterr().err
    assert err.count("連不上 Drive") == 2
    assert _copies(tmp_path / "remote") == before


# --- T-14: C-14, migrate -----------------------------------------------------------------------


def test_t14_c14_migrate_says_it_cannot_list_drive(env, tmp_path, monkeypatch):
    paths = store.Paths.from_env()
    store.Drive(paths).folder_id()                   # this machine has talked to Drive before
    _reply_bytes(tmp_path, monkeypatch, b"\xff", match=RECURSIVE)
    with pytest.raises(migrate.MigrateError, match="列不出 Drive 的檔案"):
        migrate._listing(paths)


# --- T-15: C-15, `--not-exist-upload` on a root listing it cannot read -------------------------


def test_t15_c15_not_exist_upload_undecodable_root_listing_refuses_and_writes_nothing(
        env, tmp_path, monkeypatch, capsys):
    """Drive has no sessions/ and the root listing cannot be decoded: `_fresh_drive` refuses
    with the C-1 wording (not "Drive 的回應讀不懂"), nothing is created on Drive."""
    paths = store.Paths.from_env()
    ulid = "01GXX0000000000000000FRESH"
    (paths.mirror / ulid).mkdir(parents=True)
    (paths.mirror / ulid / "session.md").write_text("本機的副本")
    store.Drive(paths).folder_id()          # the root ID is configured: push does not bootstrap
    _reply_bytes(tmp_path, monkeypatch, b"\xff", match="lsjson gdrive: --dirs-only")

    done, failed = cache.push(paths, [f"agora:{ulid}"], {}, not_exist_upload=True)

    err = capsys.readouterr().err
    assert done == 0 and failed == 1
    assert MSG in err
    assert "Drive 的回應讀不懂" not in err
    assert "Drive 上沒有 sessions/，將建立" not in err
    assert not (tmp_path / "remote" / "agora" / "sessions").exists(), "nothing was written to Drive"
