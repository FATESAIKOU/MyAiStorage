import _guard

"""#824: the pre-write refresh of a write-back command is one directed look per target id
(`store.refresh_one`), not a whole sync. Design: docs/design-notes/824-presync-targeted.md (C-824-1..12).

"The presync's rclone calls" below are the calls.log lines written while `cli._presync` runs (the
`probe` fixture): the command's own later steps (`_refuse_if_gone`, the inline upload) ask Drive too,
by their own rules, and are not what this change decides.
"""

import errno
import fcntl
import os
import shutil
from types import SimpleNamespace

import pytest

from agora import cli, store
from _deadline_744_world import budget, calls, machine_state, run, slow, tree, world, env  # noqa: F401
from test_segment_write import _header, _stage, data_of
from test_rate_limited_exit_744 import _import_argv, agent, drive_dirs  # noqa: F401

REAL_PRESYNC = cli._presync       # the probe replaces `cli._presync`; "another machine" runs the real one
WB = "AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS"
ULID_X = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
ULID_Y = "01ARZ3NDEKTSV4RRFFQ69G5FAW"
VERBS = {"lsjson", "copyto", "copy", "move", "moveto", "deletefile", "mkdir", "purge", "delete", "touch", "cat", "rmdirs"}
GONE_MD = "找不到 agora:"


def _id(ulid):
    return f"agora:{ulid}"


def verbs(cs):
    return [next(a for a in c if a in VERBS) for c in cs]


def cloud_dir(env, ulid):
    return env / "agora" / "sessions" / ulid


def raw_files(env, ulid):
    return sorted(p.name for p in cloud_dir(env, ulid).iterdir() if p.name != "session.md")


def mirror_md5(paths, ulid):
    return store.md5_file(paths.mirror / ulid / "session.md")


def refresh_dirs(paths):
    return sorted(p.name for p in paths.cache.iterdir() if p.name.startswith(".refresh-"))


def other_edit(monkeypatch, tmp_path, capsys, ulid, tag="fromother"):
    """"Another machine" adds a tag to the session and uploads it: Drive's session.md changes."""
    other = tmp_path / "other"
    with monkeypatch.context() as m:
        m.setenv("AGORA_CACHE_DIR", str(other / "cache"))
        m.setenv("AGORA_STATE_DIR", str(other / "state"))
        m.setattr(cli, "_presync", REAL_PRESYNC)
        store.sync(store.Paths.from_env(), kick=False)
        assert cli.main(["edit", "session", _id(ulid), "--add-tag", tag]) == 0
    capsys.readouterr()
    (tmp_path / "calls.log").unlink(missing_ok=True)


@pytest.fixture
def probe(env, monkeypatch):
    """Rows for every `cli._presync` call: its ids, the rclone calls made inside it, how many `Drive`s it
    built, whether `last-sync` existed after it, and the machine's state before and after."""
    rows, built = [], [0]

    class CountingDrive(store.Drive):
        def __init__(self, *a, **k):
            built[0] += 1
            super().__init__(*a, **k)

    monkeypatch.setattr(store, "Drive", CountingDrive)
    real = REAL_PRESYNC
    state = SimpleNamespace(rows=rows, built=built, stop=False)

    def wrapped(paths, ids):
        n0, b0, before = len(calls(env)), built[0], machine_state(paths)
        try:
            return real(paths, ids)
        finally:
            rows.append(SimpleNamespace(
                ids=list(ids), calls=calls(env)[n0:], drives=built[0] - b0,
                last_sync=(paths.state / "last-sync").exists(), same=machine_state(paths) == before,
                mirror={u.name: mirror_md5(paths, u.name) for u in paths.mirror.iterdir()
                        if (u / "session.md").exists()} if paths.mirror.exists() else {}))
            if state.stop:
                raise cli.InputError("stop after presync")

    monkeypatch.setattr(cli, "_presync", wrapped)
    return state


@pytest.fixture
def stages(monkeypatch):
    """What `store.stage` was given and what it wrote: the `.update` base of each new entry, in order."""
    seen = []
    real = store.stage

    def spy(paths, header, body, raw, **kw):
        folder = real(paths, header, body, raw, **kw)
        text = store._update_text(folder)
        seen.append(SimpleNamespace(ulid=folder.name, base=None if text is None else store._parse_update(text)[1],
                                    calls_before=None))
        return folder
    monkeypatch.setattr(store, "stage", spy)
    return seen


# ---- the ways a session has a write of ours that Drive has not confirmed ----------------------

def _outbox_plain(paths, ulid):
    _stage(paths, data_of(1, tag=7), title="mine", ulid=ulid, update=True)


def _outbox_done(paths, ulid):
    _outbox_plain(paths, ulid)
    (paths.outbox / ulid).rename(paths.outbox / f".done-{ulid}")


def _outbox_old(paths, ulid):
    _outbox_plain(paths, ulid)
    (paths.outbox / ulid).rename(paths.outbox / f".old-{ulid}")


def _outbox_tmp(paths, ulid):
    _outbox_plain(paths, ulid)
    shutil.copytree(paths.outbox / ulid, paths.outbox / f".tmp-{ulid}")
    (paths.outbox / ulid).rename(paths.outbox / f".old-{ulid}")


def _trash(paths, ulid):
    paths.trash_queue.mkdir(parents=True, exist_ok=True)
    (paths.trash_queue / ulid).write_text("x")


def _pending_index(paths, ulid):
    (paths.cache / store.PENDING_INDEX).mkdir(parents=True, exist_ok=True)
    (paths.cache / store.PENDING_INDEX / ulid).write_text("")


@pytest.fixture
def continuing_lock():
    held = []

    def hold(paths, ulid):
        paths.pending.mkdir(parents=True, exist_ok=True)
        f = open(paths.pending / f"{ulid}.json", "w")
        fcntl.flock(f, fcntl.LOCK_EX)
        held.append(f)
    yield hold
    for f in held:
        f.close()


SITS = {"outbox": _outbox_plain, "done": _outbox_done, "old": _outbox_old, "tmp": _outbox_tmp,
        "trash": _trash, "pending-index": _pending_index, "continuing": None}


def _sit(name, paths, ulid, continuing_lock):
    (continuing_lock if name == "continuing" else SITS[name])(paths, ulid)


# ---- C-824-1 -------------------------------------------------------------------------------------

@pytest.mark.parametrize("sit", list(SITS))
def test_c824_1_pending_write_rules_without_asking_drive(world, env, monkeypatch, tmp_path, capsys, probe, continuing_lock, sit):
    """The unit: the first step stops `refresh_one` before any Drive is built and any rclone is called, and
    nothing on this machine moves - even though Drive has a newer version."""
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    other_edit(monkeypatch, tmp_path, capsys, ulid)
    _sit(sit, paths, ulid, continuing_lock)
    before = machine_state(paths)
    drives = []
    monkeypatch.setattr(store, "Drive", lambda *a, **k: drives.append(1) or pytest.fail("a Drive was built"))
    assert store.refresh_one(paths, store.Index(paths), ulid) == "local"
    assert calls(env) == [] and drives == [] and machine_state(paths) == before


@pytest.mark.parametrize("sit", ["outbox", "done", "old", "tmp", "trash", "continuing"])
@pytest.mark.parametrize("cmd", ["fork", "edit", "merge"])
def test_c824_1_command_presync_makes_no_call(world, env, monkeypatch, tmp_path, capsys, run, probe, continuing_lock, sit, cmd):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    other_edit(monkeypatch, tmp_path, capsys, ulid)         # Drive moved on; still not asked
    _sit(sit, paths, ulid, continuing_lock)
    if cmd == "fork" and sit in ("outbox", "done", "old"):
        # #880: this test checks that presync makes no Drive call; keep the pending entry legally
        # uploadable when fork runs inline upload afterwards (base == current Drive session.md).
        folder = paths.outbox / (ulid if sit == "outbox" else f".{sit}-{ulid}")
        store.mark_update(folder, "", store.md5_file(cloud_dir(env, ulid) / "session.md"))
    argv = {"fork": ("fork", "session", _id(ulid)), "edit": ("edit", "session", _id(ulid), "--add-tag", "t"),
            "merge": ("merge", "session", _id(ulid), "--agent", "claude")}[cmd]
    probe.stop = cmd != "fork"
    code, out, err = run(*argv)
    (row,) = probe.rows
    assert row.calls == [] and row.drives == 0 and row.same, (row.calls, row.drives)
    if cmd == "fork" and sit in ("outbox", "done", "old", "continuing"):
        assert code == 0, err


def test_c824_1_a_merge_of_pending_sources_builds_no_drive(world, env, monkeypatch, tmp_path, capsys, probe):
    a, b = world(2, local=True)
    paths = store.Paths.from_env()
    _outbox_plain(paths, a)
    _trash(paths, b)
    cli._presync(paths, [_id(a), _id(b)])
    (row,) = probe.rows
    assert row.calls == [] and row.drives == 0


# ---- C-824-2 -------------------------------------------------------------------------------------

@pytest.mark.parametrize("cmd", ["fork", "edit"])
def test_c824_2_same_md5_one_look_and_nothing_else(world, env, run, probe, cmd):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    before = machine_state(paths)
    argv = ("fork", "session", _id(ulid)) if cmd == "fork" else ("edit", "session", _id(ulid), "--add-tag", "t")
    code, out, err = run(*argv)
    assert code == 0, err
    (row,) = probe.rows
    assert verbs(row.calls) == ["lsjson"] and "-R" not in row.calls[0], row.calls
    assert any(a == f"gdrive:sessions/{ulid}" for a in row.calls[0])
    assert row.same


# ---- C-824-3 -------------------------------------------------------------------------------------

def test_c824_3_different_md5_downloads_only_that_session(world, env, monkeypatch, tmp_path, capsys, run, probe, stages):
    a, b = world(2, local=True)
    paths = store.Paths.from_env()
    other_edit(monkeypatch, tmp_path, capsys, a)
    cloud_md5 = store.md5_file(cloud_dir(env, a) / "session.md")
    assert cloud_md5 != mirror_md5(paths, a)
    other_mirror = mirror_md5(paths, b)
    stages.clear()                                                 # what "the other machine" staged is not ours
    other_row = store.Index(paths).row(b)
    store.Index(paths).add_missing([a])            # a marker the refresh must clear
    code, out, err = run("edit", "session", _id(a), "--add-tag", "mine")
    assert code == 0, err
    (row,) = probe.rows
    assert verbs(row.calls) == ["lsjson", "copyto"], row.calls
    assert all(a in " ".join(c) for c in row.calls) and not any(b in " ".join(c) or "-R" in c for c in row.calls)
    assert row.mirror[a] == cloud_md5                              # the mirror held Drive's version after the presync
    assert row.mirror[b] == other_mirror and store.Index(paths).row(b) == other_row
    index = store.Index(paths)
    assert {"fromother", "mine"} <= set(index.header(a)["tags"]) and index.cloud_has(a)   # written on top of Drive's
    assert stages[0].ulid == a and stages[0].base == cloud_md5                            # the base is Drive's version
    assert calls(env) and all(b not in " ".join(c) for c in row.calls)


def test_c824_3_updated_result_and_a_local_cloud_missing_marker_gone(world, env, monkeypatch, tmp_path, capsys):
    (a,) = world(1, local=True)
    paths = store.Paths.from_env()
    other_edit(monkeypatch, tmp_path, capsys, a)
    index = store.Index(paths)
    index.add_missing([a])
    assert store.refresh_one(paths, index, a) == "updated"
    assert index.cloud_has(a) and "fromother" in index.header(a)["tags"]
    assert refresh_dirs(paths) == []


# ---- C-824-4 -------------------------------------------------------------------------------------

def test_c824_4_a_unsent_write_is_never_covered_by_drives_version(world, env, monkeypatch, tmp_path, capsys, run, probe, stages):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    b0 = mirror_md5(paths, ulid)
    other_edit(monkeypatch, tmp_path, capsys, ulid)                # Drive: B1
    _outbox_plain(paths, ulid)                                     # ours, over B0, not sent
    stages.clear()
    mirror_before = mirror_md5(paths, ulid)
    code, out, err = run("edit", "session", _id(ulid), "--add-tag", "t")
    (row,) = probe.rows
    assert row.calls == [] and row.mirror[ulid] == mirror_before and row.same
    assert stages[0].base == b0                                    # the new entry inherits the first base, not B1
    assert not any("copyto" in c for c in row.calls)


@pytest.mark.parametrize("at", ["download", "look"])
def test_c824_4_b_a_write_that_appears_during_the_refresh_wins(world, env, monkeypatch, tmp_path, capsys, at):
    """The last local check sits just before `os.replace`: a stage that lands after the look (or the download) wins."""
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    other_edit(monkeypatch, tmp_path, capsys, ulid)
    b0 = mirror_md5(paths, ulid)

    def hook():
        store.stage(paths, _header("hook", ulid), "## user\nhook\n", data_of(1, tag=3), update=True)   # no `remember`: the mirror stays
    if at == "download":
        real = store.Drive.download

        def download(self, u, name, local):
            real(self, u, name, local)
            hook()
        monkeypatch.setattr(store.Drive, "download", download)
    else:
        real_look = store._directed_look

        def look(drive, u):
            got = real_look(drive, u)
            hook()
            return got
        monkeypatch.setattr(store, "_directed_look", look)
    index = store.Index(paths)
    assert store.refresh_one(paths, index, ulid) == "local"
    assert mirror_md5(paths, ulid) == b0 and "fromother" not in index.header(ulid)["tags"]
    assert refresh_dirs(paths) == []
    entry = store._parse_update(store._update_text(paths.outbox / ulid))[1]
    assert entry == b0


# ---- C-824-5 -------------------------------------------------------------------------------------

def _unfinish(env, ulid):
    """Drive holds the new session.md but one of its raw files is not there (yet)."""
    (cloud_dir(env, ulid) / raw_files(env, ulid)[0]).unlink()


def test_c824_5_a_unfinished_cloud_version_leaves_the_local_one_alone(world, env, monkeypatch, tmp_path, capsys, probe):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    other_edit(monkeypatch, tmp_path, capsys, ulid)
    _unfinish(env, ulid)
    before = machine_state(paths)
    index = store.Index(paths)
    assert store.refresh_one(paths, index, ulid) == "unfinished"
    assert machine_state(paths) == before and index.cloud_has(ulid) and refresh_dirs(paths) == []
    capsys.readouterr()
    cli._presync(paths, [_id(ulid)])                                # the command's step: local has it too, said all the same
    err = capsys.readouterr().err
    assert err.splitlines() == [f"[agora] {ulid} 還沒寫完（raw 不在或 md5 不符），下次再試"], err
    assert GONE_MD not in err and probe.rows[0].same and refresh_dirs(paths) == []


def test_c824_5_b_a_raw_this_version_does_not_read_is_updated_like_mirror_one(world, env, monkeypatch, tmp_path, capsys):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    other_edit(monkeypatch, tmp_path, capsys, ulid)
    md = cloud_dir(env, ulid) / "session.md"
    md.write_text(md.read_text(encoding="utf-8").replace(store.RAW_LAYOUT, "chunks/9"), encoding="utf-8")
    index = store.Index(paths)
    assert store.raw_state(index.header(ulid)["agora"]["raw"], {}) is not None      # (before: a raw it reads)
    assert store.refresh_one(paths, index, ulid) == "updated"
    assert mirror_md5(paths, ulid) == store.md5_file(md) and index.row(ulid)[0] == store.md5_file(md)
    assert refresh_dirs(paths) == []


def test_c824_5_c_a_download_that_is_not_the_version_looked_at_is_failed(world, env, monkeypatch, tmp_path, capsys):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    other_edit(monkeypatch, tmp_path, capsys, ulid)
    real = store.Drive.download

    def download(self, u, name, local):
        real(self, u, name, local)
        local.write_text(local.read_text(encoding="utf-8") + "\nsomeone changed it\n", encoding="utf-8")
    monkeypatch.setattr(store.Drive, "download", download)
    before = machine_state(paths)
    assert store.refresh_one(paths, store.Index(paths), ulid) == "failed"
    assert machine_state(paths) == before and refresh_dirs(paths) == []


def test_c824_5_d_no_leftover_and_no_empty_mirror_folder_for_an_id_this_machine_lacks(world, env, monkeypatch, tmp_path, capsys):
    (ulid,) = world(1)
    paths = store.Paths.from_env()
    mirror_before = tree(paths.mirror)
    _unfinish(env, ulid)
    assert store.refresh_one(paths, store.Index(paths), ulid) == "unfinished"
    assert not (paths.mirror / ulid).exists() and refresh_dirs(paths) == [] and tree(paths.mirror) == mirror_before
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copyto")                # a download that fails: no mirror folder either
    assert store.refresh_one(paths, store.Index(paths), ulid) == "failed"
    assert not (paths.mirror / ulid).exists() and refresh_dirs(paths) == []


def test_c824_5_a_local_disk_error_is_raised_and_cleaned_up(world, env, monkeypatch, tmp_path, capsys):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    other_edit(monkeypatch, tmp_path, capsys, ulid)
    real = os.replace

    def replace(src, dst, *a, **k):
        if str(dst).endswith(f"{ulid}/session.md"):
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(src, dst, *a, **k)
    monkeypatch.setattr(os, "replace", replace)
    before = machine_state(paths)
    with pytest.raises(OSError):
        store.refresh_one(paths, store.Index(paths), ulid)
    assert machine_state(paths) == before and refresh_dirs(paths) == []


# ---- C-824-6 -------------------------------------------------------------------------------------

def test_c824_6_alive_an_id_this_machine_lacks_is_taken_in(world, env, run, probe):
    (ulid,) = world(1)
    paths = store.Paths.from_env()
    assert store.Index(paths).header(ulid) is None
    code, out, err = run("fork", "session", _id(ulid))
    assert code == 0, err
    (row,) = probe.rows
    assert verbs(row.calls) == ["lsjson", "copyto"] and "-R" not in row.calls[0], row.calls
    assert store.Index(paths).header(ulid) is not None and (paths.mirror / ulid / "session.md").exists()


def test_c824_6_gone_an_id_nobody_has_is_not_found_without_a_listing(world, env, run, probe):
    world(1)
    paths = store.Paths.from_env()
    before = machine_state(paths)
    code, out, err = run("fork", "session", _id(ULID_X))
    assert code == 1 and out == "" and err.splitlines()[-1] == f"[agora] {GONE_MD}{ULID_X}", err
    assert not any("-R" in c for c in calls(env)) and machine_state(paths) == before
    assert verbs(probe.rows[0].calls) == ["lsjson"]


def test_c824_6_orphans_are_treated_like_gone(world, env, run, probe):
    world(1)
    paths = store.Paths.from_env()
    cloud_dir(env, ULID_Y).mkdir(parents=True)
    (cloud_dir(env, ULID_Y) / "raw-000001.bin").write_bytes(b"x")
    before = machine_state(paths)
    code, out, err = run("fork", "session", _id(ULID_Y))
    assert code == 1 and err.splitlines()[-1] == f"[agora] {GONE_MD}{ULID_Y}", err
    assert not any("-R" in c for c in calls(env)) and machine_state(paths) == before


def test_c824_6_unfinished_an_id_this_machine_lacks_says_so_and_is_not_found(world, env, run, probe):
    (ulid,) = world(1)
    paths = store.Paths.from_env()
    _unfinish(env, ulid)
    before = machine_state(paths)
    code, out, err = run("fork", "session", _id(ulid))
    lines = err.splitlines()
    assert code == 1 and f"[agora] {ulid} 還沒寫完（raw 不在或 md5 不符），下次再試" in lines
    assert lines[-1] == f"[agora] {GONE_MD}{ulid}" and machine_state(paths) == before
    assert not any("-R" in c for c in calls(env))


# ---- C-824-7 -------------------------------------------------------------------------------------

def test_c824_7_a_session_deleted_elsewhere_is_refused_by_the_existing_path(world, env, run, probe):
    (ulid,) = world(1, local=True)
    shutil.rmtree(cloud_dir(env, ulid))
    code, out, err = run("fork", "session", _id(ulid))
    assert code == 1 and out == ""
    assert err.splitlines()[-1] == "[agora] " + cli._cloud_lost(_id(ulid), store.Index(store.Paths.from_env())).removeprefix("[agora] ")
    cs = calls(env)
    listings = [i for i, c in enumerate(cs) if "-R" in c]
    looks = [i for i, c in enumerate(cs) if "lsjson" in c and f"gdrive:sessions/{ulid}" in c]
    assert len(listings) == 1 and len([i for i in looks if i < listings[0]]) >= 2, cs
    assert verbs(probe.rows[0].calls) == ["lsjson"]                # the presync did not list


@pytest.mark.parametrize("how", ["gone", "orphans"])
def test_c824_7_the_refresh_names_what_the_look_found_and_moves_nothing(world, env, how):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    for p in cloud_dir(env, ulid).iterdir():
        if how == "gone" or p.name == "session.md":
            p.unlink()
    if how == "gone":
        cloud_dir(env, ulid).rmdir()
    before = machine_state(paths)
    assert store.refresh_one(paths, store.Index(paths), ulid) == how
    assert machine_state(paths) == before and store.Index(paths).cloud_has(ulid) and refresh_dirs(paths) == []


# ---- C-824-8 -------------------------------------------------------------------------------------

def _no_answer(env, monkeypatch, ulid, how):
    if how == "fail":
        monkeypatch.setenv("FAKE_RCLONE_FAIL", f"lsjson gdrive:sessions/{ulid} --hash")
    elif how == "timeout":
        slow(monkeypatch, f"sessions/{ulid}", 5, count=1)
        monkeypatch.setenv("AGORA_LOOK_TIMEOUT_SECONDS", "1")
    else:
        for p in cloud_dir(env, ulid).iterdir():
            p.unlink()


@pytest.mark.parametrize("how", ["fail", "timeout", "empty"])
def test_c824_8_no_answer_goes_on_with_the_local_one(world, env, monkeypatch, capsys, probe, how):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    _no_answer(env, monkeypatch, ulid, how)
    before = machine_state(paths)
    capsys.readouterr()
    cli._presync(paths, [_id(ulid)])
    err = capsys.readouterr().err
    lines = [l for l in err.splitlines() if l.startswith("[agora]")]
    assert len(lines) == 1 and lines[0].startswith(f"[agora] 看不到 {ulid} 在雲端的狀態") and lines[0].endswith("以本機版本繼續"), err
    assert not any(l.startswith("agora-") for l in err.splitlines())
    assert not any("-R" in c for c in probe.rows[0].calls) and machine_state(paths) == before


def test_c824_8_fork_goes_on_when_the_look_fails(world, env, monkeypatch, run, probe):
    (ulid,) = world(1, local=True)
    _no_answer(env, monkeypatch, ulid, "fail")
    code, out, err = run("fork", "session", _id(ulid))
    assert code == 0, err
    assert sum(1 for l in err.splitlines() if l.startswith("[agora] 看不到")) == 1
    assert not any(l.startswith("agora-") for l in err.splitlines()) and not any("-R" in c for c in probe.rows[0].calls)


def test_c824_8_nothing_local_and_no_answer_is_the_old_not_found(world, env, monkeypatch, run, probe):
    """Characterized on the old code first (design 3.3): offline, an id this machine lacks ends exit 1,
    stdout empty, last stderr line「找不到 agora:<id>」, local state untouched. (The old code also printed two
    「連不上 Drive，改查本機索引」lines before it; the refresh says its own one line instead.)"""
    (ulid,) = world(1)
    paths = store.Paths.from_env()
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "gdrive")
    before = machine_state(paths)
    code, out, err = run("fork", "session", _id(ulid))
    lines = err.splitlines()
    assert code == 1 and out == "" and lines[-1] == f"[agora] {GONE_MD}{ulid}", err
    assert sum(1 for l in lines if l.startswith("[agora] 看不到")) == 1
    assert not any(l.startswith("agora-") for l in lines) and machine_state(paths) == before


# ---- C-824-9 -------------------------------------------------------------------------------------

def test_c824_9_a_import_asks_drive_nothing_before_it_stages(world, env, monkeypatch, capsys, probe, stages):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    assert cli._presync(paths, []).known() is not None
    (row,) = probe.rows
    assert row.calls == [] and row.drives == 0 and not row.last_sync


def test_c824_9_a_the_import_command_itself(drive_dirs, agent, monkeypatch, capsys, probe, stages):
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    code = cli.main(_import_argv("ses_a"))
    out, err = capsys.readouterr()
    assert code == 0, err
    (row,) = probe.rows
    assert row.ids == [] and row.calls == [] and row.drives == 0 and stages


def test_c824_9_b_the_local_steps_stay_a_pending_index_marker_is_indexed(world, env):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    index = store.Index(paths)
    source = index.header(ulid)["agora"]["source"]
    index.drop(ulid)
    assert index.by_source(source["agent"], source["session_id"]) == [] if source else True
    _pending_index(paths, ulid)
    cli._presync(paths, [])
    index = store.Index(paths)
    assert index.header(ulid) is not None and not (paths.cache / store.PENDING_INDEX / ulid).exists()
    if source:
        assert index.by_source(source["agent"], source["session_id"]) == [ulid]


# ---- C-824-10 ------------------------------------------------------------------------------------

def test_c824_10_a_one_budget_for_all_the_ids(world, env, monkeypatch, capsys):
    a, b = world(2, local=True)
    paths = store.Paths.from_env()
    slow(monkeypatch, "sessions/", 0.7)                      # each look 0.7 s; the budget is 1 s for both
    budget(monkeypatch, 1, WB)
    cli._presync(paths, [_id(a), _id(b)])
    marks = [l for l in capsys.readouterr().err.splitlines() if l.startswith("agora-")]
    assert len(marks) == 1 and marks[0].startswith("agora-deadline presync budget_seconds=1 "), marks


def test_c824_10_c_a_merge_keeps_what_was_refreshed_and_stops_at_the_first_id_it_lacks(world, env, monkeypatch, tmp_path, capsys, run):
    (a,) = world(1, local=True)
    paths = store.Paths.from_env()
    other_edit(monkeypatch, tmp_path, capsys, a)
    cloud = store.md5_file(cloud_dir(env, a) / "session.md")
    slow(monkeypatch, f"sessions/{ULID_X}", 8)
    budget(monkeypatch, 2, WB)
    code, out, err = run("merge", "session", _id(a), _id(ULID_X), _id(ULID_Y), "--agent", "claude")
    marks = [l for l in err.splitlines() if l.startswith("agora-")]
    assert code == cli.EXIT_DEADLINE == 11 and out == ""
    assert len(marks) == 1 and f"presync {_id(ULID_X)} " in marks[0], marks
    assert mirror_md5(paths, a) == cloud and "fromother" in store.Index(paths).header(a)["tags"]


# ---- C-824-11 ------------------------------------------------------------------------------------

def test_c824_11_only_the_target_is_asked_and_the_throttle_clock_stays(world, env, run, probe):
    a, b, c = world(3, local=True)
    paths = store.Paths.from_env()
    assert not (paths.state / "last-sync").exists()
    code, out, err = run("fork", "session", _id(b))
    assert code == 0, err
    (row,) = probe.rows
    assert row.calls and all(b in " ".join(x) for x in row.calls) and not any("-R" in x for x in row.calls)
    assert not any(a in " ".join(x) or c in " ".join(x) for x in row.calls) and not row.last_sync


def test_c824_11_merge_sources_only(world, env, probe):
    a, b, c = world(3, local=True)
    paths = store.Paths.from_env()
    cli._presync(paths, [_id(a), _id(c)])
    (row,) = probe.rows
    joined = [" ".join(x) for x in row.calls]
    assert len(joined) == 2 and all(a in j or c in j for j in joined) and not any(b in j for j in joined)
    assert not any("-R" in x for x in row.calls) and not row.last_sync


def test_c824_11_the_uploader_is_not_started_before_the_write(world, env, monkeypatch, capsys, run, probe, stages):
    """`AGORA_UPLOAD=inline` and another session waiting in the outbox: nothing of it is sent before the command
    stages its own write (the presync does not kick the uploader)."""
    a, b = world(2, local=True)
    paths = store.Paths.from_env()
    _outbox_plain(paths, b)                                  # b has an unsent entry
    (paths.state / "last-sync").unlink(missing_ok=True)
    code, out, err = run("fork", "session", _id(a))
    assert code == 0, err
    (row,) = probe.rows
    assert not any(b in " ".join(x) for x in row.calls), row.calls
    assert not row.last_sync


# ---- C-824-12 ------------------------------------------------------------------------------------

def test_c824_12_a_bad_look_timeout_stops_a_merge_too_before_any_write(world, env, monkeypatch, run):
    (a,) = world(1, local=True)
    paths = store.Paths.from_env()
    monkeypatch.setenv("AGORA_LOOK_TIMEOUT_SECONDS", "abc")
    before = machine_state(paths)
    code, out, err = run("merge", "session", _id(a), "--agent", "claude")
    assert code != 0 and out == "" and machine_state(paths) == before, err
