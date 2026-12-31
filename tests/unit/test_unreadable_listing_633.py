import _guard  # noqa: F401  (T8: these helpers need isolation)

"""#633 (design v2, C-1..C-15): a whole `sessions/` listing that reads unreadable is a query
failure, never an empty listing.

T-1..T-17 from design §6.1. The three list methods answer `StoreError` (returncode None, one
fixed message) for a reply that is 0 bytes, not JSON, not a list, or not the entries they read;
a real `[]` is still an empty result. Every caller keeps its existing `except StoreError` branch.
"""

import json
import shutil
import sys
from pathlib import Path

import pytest

from agora import background, cache, cli, migrate, store
from test_segment_write import FAKE, _drive_folder, _stage, _update_session, data_of, env  # noqa: F401

MSG = store._UNREADABLE_LISTING


# --- helpers ------------------------------------------------------------------------------------


def _reply(tmp_path, monkeypatch, payload: str, *, match: str, nth: int | None = None,
           rc: int = 0, stderr: str = "", name: str = "rclone-listing") -> Path:
    """rclone wrapper: an argv containing `match` answers `payload` with `rc`; everything else
    is the fake. `nth` restricts it to the Nth such arg (1-based)."""
    body = tmp_path / f"{name}.reply"
    body.write_text(payload)
    counter = tmp_path / f"{name}.count"
    wrapper = tmp_path / f"{name}.sh"
    nth_test = f'[ "$n" -eq {nth} ]' if nth else "true"
    wrapper.write_text(
        "#!/bin/sh\n"
        f'case "$*" in\n'
        f'  *"{match}"*)\n'
        f'    n=$(cat "{counter}" 2>/dev/null || echo 0); n=$((n+1)); echo "$n" > "{counter}"\n'
        f'    if {nth_test}; then cat "{body}"; printf "%s" "{stderr}" >&2; exit {rc}; fi\n'
        f'    ;;\n'
        "esac\n"
        f'exec {sys.executable} {FAKE} "$@"\n'
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    return counter


#: The whole recursive listing: what `list_sessions` and `list_sessions_with_ids` run.
RECURSIVE = "gdrive:sessions -R "
#: `folder_ids`' one `--dirs-only` call.
DIRS_ONLY = "gdrive:sessions --dirs-only"
#: Whole recursive listings *with* folder IDs (without `--files-only`): upload_batch's reads.
RECURSIVE_IDS = "gdrive:sessions -R --fast-list --hash"


def _listed(paths) -> str:
    x, _ = _stage(paths, data_of(1, tag=3))
    store.upload_batch(store.Drive(paths), paths)
    return x


def _purges(remote: Path) -> int:
    log = remote.parent / "calls.log"
    if not log.exists():
        return 0
    return sum(1 for line in log.read_text().splitlines() if "purge" in json.loads(line))


# --- T-1 / T-1b / T-2 / T-3: the three list methods ---------------------------------------------


BAD_SESSIONS = ["", "not json", "{}", '{"Path":"x"}', "[1]", '[{"Name":"x"}]',
                '[{"Path":1}]', '[{"Path":"a/b","Hashes":"x"}]', "directory not found",
                "[" * 100000]


@pytest.mark.parametrize("payload", BAD_SESSIONS, ids=["0-bytes", "not-json", "object", "dict",
                                                       "number-list", "no-path", "path-int",
                                                       "hashes-string", "directory-not-found",
                                                       "deeply-nested"])
def test_t1_list_sessions_reply_it_cannot_read_is_a_store_error(env, monkeypatch, payload):
    monkeypatch.setattr(store.Drive, "_run", lambda self, *a, **k: payload)
    with pytest.raises(store.StoreError) as got:
        store.Drive(store.Paths.from_env()).list_sessions()
    assert got.value.returncode is None
    assert str(got.value) == MSG
    assert "directory not found" not in str(got.value)


def test_t1b_a_real_empty_list_is_an_empty_result(env, monkeypatch):
    monkeypatch.setattr(store.Drive, "_run", lambda self, *a, **k: "[]")
    drive = store.Drive(store.Paths.from_env())
    assert drive.list_sessions() == {}
    listing = drive.list_sessions_with_ids()
    assert isinstance(listing, store._Listing)
    assert dict(listing) == {} and listing.ids == {} and listing.mtimes == {}
    assert drive.folder_ids() == {}


@pytest.mark.parametrize("payload", BAD_SESSIONS, ids=["0-bytes", "not-json", "object", "dict",
                                                       "number-list", "no-path", "path-int",
                                                       "hashes-string", "directory-not-found",
                                                       "deeply-nested"])
def test_t2_list_sessions_with_ids_reply_it_cannot_read_is_a_store_error(env, monkeypatch, payload):
    monkeypatch.setattr(store.Drive, "_run", lambda self, *a, **k: payload)
    with pytest.raises(store.StoreError) as got:
        store.Drive(store.Paths.from_env()).list_sessions_with_ids()
    assert got.value.returncode is None and str(got.value) == MSG


@pytest.mark.parametrize("payload", ["", "not json", "{}", '[{"ID":"x"}]', "[1]"],
                         ids=["0-bytes", "not-json", "object", "no-name", "number-list"])
def test_t3_folder_ids_reply_it_cannot_read_is_a_store_error(env, monkeypatch, payload):
    monkeypatch.setattr(store.Drive, "_run", lambda self, *a, **k: payload)
    with pytest.raises(store.StoreError) as got:
        store.Drive(store.Paths.from_env()).folder_ids()
    assert got.value.returncode is None and str(got.value) == MSG


def test_t2_a_good_directory_entry_still_reaches_ids(env):
    paths = store.Paths.from_env()
    x = _listed(paths)
    listing = store.Drive(paths).list_sessions_with_ids()
    assert x in listing.ids


def test_t3_a_normal_dirs_only_reply_is_a_dict(env):
    paths = store.Paths.from_env()
    x = _listed(paths)
    assert store.Drive(paths).folder_ids() == {x: store.Drive(paths).list_sessions_with_ids().ids[x]}


# --- T-4 / T-4b: what stays as it was ------------------------------------------------------------


def test_t4_missing_sessions_folder_still_answers_none(env, tmp_path, monkeypatch):
    _reply(tmp_path, monkeypatch, "", match=RECURSIVE,
           rc=3, stderr="error listing: directory not found")
    drive = store.Drive(store.Paths.from_env())
    assert drive.list_sessions() is None
    assert drive.list_sessions_with_ids() is None


def test_t4b_a_run_that_cannot_be_decoded_is_not_this_tickets_error(env, tmp_path, monkeypatch):
    """#634 C-1 / C-4: output `_run` cannot decode is one StoreError from the boundary
    (`returncode=None`, the #634 message), not a `UnicodeDecodeError` that runs past every
    caller - and not this ticket's unreadable-listing error either (the reply never reaches
    the listing reader)."""
    body = tmp_path / "undecodable.reply"
    body.write_bytes(b"\xff")
    wrapper = tmp_path / "rclone-undecodable"
    wrapper.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f'  *"{RECURSIVE}"*) cat "{body}"; exit 0;;\n'
        "esac\n"
        f'exec {sys.executable} {FAKE} "$@"\n'
    )
    wrapper.chmod(0o755)
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    with pytest.raises(store.StoreError) as got:
        store.Drive(store.Paths.from_env()).list_sessions()
    assert got.value.returncode is None
    assert str(got.value) == "rclone 的輸出不是可解碼的 UTF-8 文字（讀不懂，沒有定論）"   # written out (#634 C-1)


# --- T-5 / T-6: sync -----------------------------------------------------------------------------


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


@pytest.mark.parametrize("payload", ["not json", ""], ids=["not-json", "0-bytes"])
def test_t5_sync_reads_unreadable_as_offline_and_moves_nothing(env, tmp_path, monkeypatch, capsys, payload):
    paths = store.Paths.from_env()
    _listed(paths)
    ghost = _planted_sync_state(paths)
    looks = []
    real = store.Drive.list_one

    def counted(self, *a, **k):
        looks.append(a[0])
        return real(self, *a, **k)
    monkeypatch.setattr(store.Drive, "list_one", counted)
    _reply(tmp_path, monkeypatch, payload, match=RECURSIVE)

    index = store.sync(paths, throttle=False, kick=False)

    assert isinstance(index, store.Index)
    err = capsys.readouterr().err
    assert store.OFFLINE_NOTE in err and MSG in err
    assert _same_state(paths, ghost)
    assert looks == [], "an unreadable listing is not turned into per-session looks"
    with pytest.raises(store.StoreError) as got:
        store.sync(paths, throttle=False, kick=False, strict=True)
    assert str(got.value) == MSG


def test_t6_a_json_object_is_not_an_empty_cloud(env, tmp_path, monkeypatch, capsys):
    paths = store.Paths.from_env()
    _listed(paths)
    ghost = _planted_sync_state(paths)
    looks = []
    monkeypatch.setattr(store.Drive, "list_one", lambda self, *a, **k: looks.append(a[0]))
    _reply(tmp_path, monkeypatch, "{}", match=RECURSIVE)

    store.sync(paths, throttle=False, kick=False)

    assert store.OFFLINE_NOTE in capsys.readouterr().err
    assert _same_state(paths, ghost)
    assert looks == []
    with pytest.raises(store.StoreError):
        store.sync(paths, throttle=False, kick=False, strict=True)


# --- T-7: `_lost_in_cloud` -----------------------------------------------------------------------


@pytest.mark.parametrize("payload", ["not json", "", "{}"], ids=["not-json", "0-bytes", "object"])
def test_t7_lost_in_cloud_says_no_not_deleted(env, tmp_path, monkeypatch, payload):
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
    _reply(tmp_path, monkeypatch, payload, match=RECURSIVE)

    assert cli._lost_in_cloud(paths, f"agora:{x}") is False
    assert calls == {"look": 1, "full": 1}


# --- T-8: the trash queue ------------------------------------------------------------------------


def test_t8_one_unreadable_listing_does_not_stop_the_queue(env, tmp_path, monkeypatch, capsys):
    paths = store.Paths.from_env()
    a = _listed(paths)
    b, _ = _stage(paths, data_of(1, tag=4))
    store.upload_batch(store.Drive(paths), paths)
    paths.trash_queue.mkdir(parents=True, exist_ok=True)
    for ulid in (a, b):
        (paths.trash_queue / ulid).write_text("")
    before = _purges(tmp_path / "remote")
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "purge")
    _reply(tmp_path, monkeypatch, "not json", match=RECURSIVE)

    background.process_trash_queue(paths, store.Drive(paths))

    err = capsys.readouterr().err
    assert _purges(tmp_path / "remote") - before == 2
    assert err.count("移到 Drive 垃圾桶失敗") == 2
    assert (paths.trash_queue / a).exists() and (paths.trash_queue / b).exists()


# --- T-9 / T-10 / T-11 / T-11b: upload_batch -----------------------------------------------------


def _update_waiting(env):
    paths = store.Paths.from_env()
    x = _listed(paths)
    _update_session(paths, env, x, "還沒上傳的新版", data=data_of(1, tag=9))
    return paths, x


def test_t9_first_listing_unreadable_keeps_the_update_and_sends_nothing(env, tmp_path, monkeypatch, capsys):
    """A whole listing the first check could not read is a query failure, never "not there".

    C-13 (#787): a ≤K update round asks directed looks instead of these two listings, so K
    is lowered to 0 here - this is the U > K branch, which keeps `main`'s two listings and
    must answer a failed one exactly as before. The ≤K branch's own answer to a failed look
    is `test_push_prepare_directed_818.py::test_c4_update_states_without_whole_listing`.
    """
    paths, x = _update_waiting(env)
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)
    before = _purges(tmp_path / "remote")
    _reply(tmp_path, monkeypatch, "not json", match=RECURSIVE_IDS)

    left = store.upload_batch(store.Drive(paths), paths)

    err = capsys.readouterr().err
    assert x in left and (paths.outbox / x).is_dir()
    assert "列不出 Drive 的檔案" in err
    assert "存在檢查" not in err
    assert _purges(tmp_path / "remote") == before


def test_t9_second_listing_unreadable_keeps_the_update(env, tmp_path, monkeypatch, capsys):
    """The same rule at the U > K branch's second whole listing (C-13 keeps that branch)."""
    paths, x = _update_waiting(env)
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)
    _reply(tmp_path, monkeypatch, "not json", match=RECURSIVE_IDS, nth=2)

    left = store.upload_batch(store.Drive(paths), paths)

    err = capsys.readouterr().err
    assert x in left and (paths.outbox / x).is_dir()
    assert "上傳前再列一次 Drive 失敗" in err
    assert "存在檢查" not in err


def test_t10_confirmation_look_unreadable_says_so_and_keeps_the_update(env, tmp_path, monkeypatch, capsys):
    paths, x = _update_waiting(env)
    # C-2 (#817): the confirmation is one directed look at the folder, not a whole listing.
    # C-13 (#787): a ≤K round asks two more looks of the same folder before the copies, so
    # the unreadable answer is pinned on the 3rd one - the confirmation's (nth=3).
    _reply(tmp_path, monkeypatch, "not json", match=f"lsjson gdrive:sessions/{x} ", nth=3)
    before = _purges(tmp_path / "remote")

    left = store.upload_batch(store.Drive(paths), paths)

    err = capsys.readouterr().err
    assert x in left and (paths.outbox / x).is_dir()
    assert "沒能確認" in err and "列不出 Drive 的檔案" in err
    assert "Drive 上沒有 sessions/ 可以確認" not in err
    assert _purges(tmp_path / "remote") == before, "an unreadable confirmation is not a deletion"


def test_t11_folder_ids_unreadable_before_the_copies_fails_closed(env, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_RCLONE_NO_FILE_ID", "1")   # #1069: this is about the folder-ID read (fallback, C-7)
    paths, x = _update_waiting(env)
    monkeypatch.setenv("FAKE_RCLONE_NO_DIR_ID", "1")
    _reply(tmp_path, monkeypatch, "not json", match=DIRS_ONLY, nth=1)
    drive_file = _drive_folder(tmp_path / "remote", x) / "session.md"
    before = drive_file.read_bytes()
    copies_before = _copies(tmp_path / "remote")

    left = store.upload_batch(store.Drive(paths), paths)

    err = capsys.readouterr().err
    assert x in left and (paths.outbox / x).is_dir()
    # C-13 (#787): the ≤K pre-copy stage has no listing, so `ids_before` is the round's one
    # `drive.folder_ids()` - no `_ids_of` and no「補查」in this branch.
    assert "讀資料夾 ID 失敗" in err and "拿不到資料夾 ID" in err
    assert _copies(tmp_path / "remote") == copies_before and drive_file.read_bytes() == before

    # The U > K branch still asks `_ids_of` to fill in what the listing did not carry, and
    # that is where the「補查」wording lives (C-13 keeps `_ids_of`).
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)
    _reply(tmp_path, monkeypatch, "not json", match=DIRS_ONLY, nth=1,
           name="rclone-listing-k")
    left = store.upload_batch(store.Drive(paths), paths)
    err = capsys.readouterr().err
    assert x in left and (paths.outbox / x).is_dir()
    assert "補查資料夾 ID 失敗" in err and "拿不到資料夾 ID" in err
    assert _copies(tmp_path / "remote") == copies_before and drive_file.read_bytes() == before


def test_t11b_folder_ids_unreadable_at_confirmation_keeps_the_update(env, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_RCLONE_NO_FILE_ID", "1")   # #1069: this is about the folder-ID read (fallback, C-7)
    paths, x = _update_waiting(env)
    monkeypatch.setenv("FAKE_RCLONE_NO_DIR_ID", "1")
    _reply(tmp_path, monkeypatch, "not json", match=DIRS_ONLY, nth=2)
    before = _purges(tmp_path / "remote")

    left = store.upload_batch(store.Drive(paths), paths)

    err = capsys.readouterr().err
    assert x in left and (paths.outbox / x).is_dir()
    # Not「補查」: in the ≤K branch this flat listing is the confirmation's only source of
    # the folder ID (`_ids_of`'s「補查」wording is the >K fallback, kept above).
    assert "讀資料夾 ID 失敗" in err and "確認時拿不到資料夾 ID" in err
    assert _copies(tmp_path / "remote") > 0, "the copy itself went up before the confirmation"
    assert _purges(tmp_path / "remote") == before


def _copies(remote: Path) -> int:
    log = remote.parent / "calls.log"
    if not log.exists():
        return 0
    return sum(1 for line in log.read_text().splitlines() if {"copy", "copyto"} & set(json.loads(line)))


# --- T-12 / T-13: pull ---------------------------------------------------------------------------

TWO = ("01GXX0000000000000000PQRSA", "01GXX0000000000000000PQRSB")   # valid Crockford ULIDs (no I L O U)


def test_t12_pull_reads_unreadable_as_cannot_reach_for_every_id(env, tmp_path, monkeypatch, capsys):
    paths = store.Paths.from_env()
    for ulid in TWO:
        (paths.mirror / ulid).mkdir(parents=True)
        (paths.mirror / ulid / "session.md").write_text("本機的副本")
    _reply(tmp_path, monkeypatch, "not json", match=RECURSIVE)

    assert cache.pull(paths, list(TWO), {}) == (0, 2)
    err = capsys.readouterr().err
    assert err.count("連不上 Drive") == 2 and "雲端沒有" not in err
    assert cache.pull(paths, list(TWO), {}, not_exist_delete=True) == (0, 2)
    err = capsys.readouterr().err
    assert "本機的副本已刪" not in err
    assert all((paths.mirror / u / "session.md").is_file() for u in TWO)


def test_t13_pull_not_exist_delete_does_not_read_an_object_as_an_empty_cloud(env, tmp_path, monkeypatch, capsys):
    paths = store.Paths.from_env()
    ulid = TWO[0]
    (paths.mirror / ulid).mkdir(parents=True)
    (paths.mirror / ulid / "session.md").write_text("本機的副本")
    store.Drive(paths).folder_id()                   # a config.json with a folder id to point wrong
    settings = paths.config / "config.json"
    data = json.loads(settings.read_text())
    data["folders"] = {name: "BOGUS-ROOT-ID" for name in data["folders"]}   # the wrong root
    settings.write_text(json.dumps(data))
    _reply(tmp_path, monkeypatch, "{}", match=RECURSIVE)

    cache.pull(paths, [ulid], {}, not_exist_delete=True)

    err = capsys.readouterr().err
    assert "本機的副本已刪" not in err and "雲端沒有" not in err
    assert "連不上 Drive" in err
    assert (paths.mirror / ulid / "session.md").is_file()


# --- T-14: push ----------------------------------------------------------------------------------


def test_t14_push_reads_unreadable_as_cannot_reach_and_writes_nothing(env, tmp_path, monkeypatch, capsys):
    paths = store.Paths.from_env()
    _listed(paths)                                   # Drive has a sessions/ folder to compare with
    before = _copies(tmp_path / "remote")
    _reply(tmp_path, monkeypatch, "not json", match=RECURSIVE)

    assert cache.push(paths, [f"agora:{u}" for u in TWO], {}) == (0, 2)
    err = capsys.readouterr().err
    assert err.count("連不上 Drive") == 2
    assert _copies(tmp_path / "remote") == before


# --- T-15: migrate -------------------------------------------------------------------------------


def test_t15_migrate_says_it_cannot_list_drive(env, tmp_path, monkeypatch):
    paths = store.Paths.from_env()
    store.Drive(paths).folder_id()                   # this machine has talked to Drive before
    _reply(tmp_path, monkeypatch, "not json", match=RECURSIVE)
    with pytest.raises(migrate.MigrateError, match="列不出 Drive 的檔案"):
        migrate._listing(paths)


# --- T-16 / T-17: the CLI ------------------------------------------------------------------------


def test_t16_delete_still_deletes_locally_and_queues_when_the_listing_is_unreadable(env, tmp_path, monkeypatch):
    paths = store.Paths.from_env()
    x = _listed(paths)
    _reply(tmp_path, monkeypatch, "not json", match=RECURSIVE)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "purge")            # the purge stays queued
    monkeypatch.setattr(background, "start", lambda paths=None: background.STARTED)

    assert cli.main(["delete", "session", f"agora:{x}", "--yes"]) == 0

    assert store.Index(paths).header(x) is None
    assert not (paths.mirror / x).exists()
    assert not (paths.outbox / x).exists()
    assert (paths.trash_queue / x).exists()


@pytest.mark.parametrize("payload", ["{}", "not json"], ids=["object", "not-json"])
def test_t17_search_strict_fails_explicitly_on_an_unreadable_listing(env, tmp_path, monkeypatch, capsys, payload):
    paths = store.Paths.from_env()
    _listed(paths)
    _reply(tmp_path, monkeypatch, payload, match=RECURSIVE)

    code = cli.main(["search", "session", "--strict", "--json"])

    out = capsys.readouterr()
    assert code == 2
    assert out.out.strip() == ""
    assert MSG in out.err
