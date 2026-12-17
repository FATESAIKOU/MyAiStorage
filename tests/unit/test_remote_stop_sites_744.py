import _guard

"""#744 PR-C1b, C-70 "逐點表" (the frame of C-24): every place that lets a remote stop through.

Design `744-backoff-status.md` (重新核對) C-70, C1b half: 29 pure `except …: raise` sites become
`except RemoteStop: raise`, and four sites with their own handling (②③④⑬) change the caught type
and keep their handling. `RateLimited` is *not yet* a `RemoteStop`, so this PR cannot show the new
behaviour with it; what proves a site really catches the base is a stop that is a `RemoteStop` but
not a `DeadlineExceeded`. `ThirdStop` below is that: the kind C1c hangs `RateLimited` as.

Two parts:
- a scan of the source (all 47 `except DeadlineExceeded` sites of the PR-B/C0 code: which ones are
  now `RemoteStop`, which ones stay), so a new site that is not in the table is red;
- a row per site (33): inject `DeadlineExceeded` and `ThirdStop` one call below the site and check
  the stop leaves it (the four own-handling sites: their own documented handling), with nothing
  more asked of Drive and nothing written. C1c adds the `RateLimited` column to this same table."""

import ast
import collections
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agora import background, cache, cli, lease, publish, store
from _deadline_744_world import world, env, run  # noqa: F401
from test_segment_write import _stage as _seg_stage, data_of
from test_upload_batch import _purge_after_raws, _update_with_old_raw

SRC = Path(__file__).resolve().parents[2] / "src" / "agora"
ULID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
ID = f"agora:{ULID}"


class ThirdStop(store.RemoteStop):
    """A remote stop that is neither a deadline nor (yet) a rate limit: the shape C1c gives `RateLimited`."""


def _deadline():
    return store.DeadlineExceeded("expired", op="x", budget=3, elapsed=3)


STOPS = {"deadline": _deadline, "third-stop": lambda: ThirdStop("stopped")}


@pytest.fixture(params=list(STOPS))
def stop(request):
    return STOPS[request.param]()


def boom(stop, calls=None):
    def raiser(*args, **kwargs):
        if calls is not None:
            calls.append(args)
        raise stop
    return raiser


def raises_that_very_stop(stop):
    return pytest.raises(type(stop))


# ================================================================================================
# part 1: the scan
# ================================================================================================

#: (module, function) -> how many `except` clauses of that function are named, after C1b.
#: `remote` = `RemoteStop`, `deadline` = still `DeadlineExceeded` (own handling that C1c decides).
REMOTE_SITES = collections.Counter({
    ("store.py", "download_many"): 1, ("store.py", "_push_chunked"): 1, ("store.py", "_ids_of"): 1,
    ("store.py", "_listing_with_md5"): 1, ("store.py", "_look_at"): 1, ("store.py", "_confirm_missing"): 1,
    ("store.py", "_delete_batch"): 1, ("store.py", "_prepare_updates"): 2, ("store.py", "_upload_batch"): 5,
    ("store.py", "_sync_round"): 3, ("store.py", "delete_session"): 2, ("store.py", "_ensure_segmented"): 1,
    ("store.py", "_segments_gone"): 1, ("store.py", "read_raw_readonly"): 1,
    ("cache.py", "pull"): 1, ("cache.py", "push"): 2, ("cache.py", "_fresh_drive"): 1,
    ("cli.py", "_lost_in_cloud"): 1, ("cli.py", "cmd_search"): 1, ("cli.py", "_strict_lease"): 1,
    ("cli.py", "_resolve"): 1, ("cli.py", "recover_pending"): 1,
    ("lease.py", "inspect"): 1, ("background.py", "process_trash_queue"): 1,
})
#: The 14 that stay `DeadlineExceeded`: C-70 ① ⑤ ⑥ ⑦-⑫ ⑭-⑱ (C1c, or "not changed").
DEADLINE_SITES = collections.Counter({
    ("store.py", "_run"): 1,                                                   # ①
    ("background.py", "start"): 1,                                             # ⑤
    ("cache.py", "push"): 1,                                                   # ⑥ (lock wait: only a deadline has a holder)
    ("cli.py", "_presync"): 1, ("cli.py", "_import_into_session"): 1,          # ⑦ ⑧
    ("cli.py", "_delete_sync"): 1, ("cli.py", "cmd_edit"): 1,                  # ⑨ ⑩
    ("cli.py", "cmd_show"): 1, ("cli.py", "_main"): 1,                         # ⑪ ⑫
    ("lease.py", "_look"): 1,                                                  # ⑭ (never: C-40)
    ("lease.py", "held"): 2,                                                   # ⑮ ⑯
    ("lease_cli.py", "main"): 1,                                               # ⑰
    ("session_writeback.py", "check_lineage"): 1,                              # ⑱
})


def _handlers() -> list[tuple[str, str, str, bool]]:
    """(module, function, caught type as written, pure `raise`) for every handler naming a stop."""
    found = []
    for path in sorted(SRC.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))

        class Visit(ast.NodeVisitor):
            def __init__(self):
                self.stack = []

            def visit_FunctionDef(self, node):
                self.stack.append(node.name)
                self.generic_visit(node)
                self.stack.pop()

            def visit_ExceptHandler(self, node):
                caught = ast.unparse(node.type) if node.type is not None else ""
                if caught.split(".")[-1] in ("DeadlineExceeded", "RemoteStop"):
                    pure = (len(node.body) == 1 and isinstance(node.body[0], ast.Raise)
                            and node.body[0].exc is None and node.name is None)
                    found.append((path.name, self.stack[-1] if self.stack else "", caught.split(".")[-1], pure))
                self.generic_visit(node)

        Visit().visit(tree)
    return found


def test_c70_the_table_covers_all_47_sites_and_none_is_missing():
    handlers = _handlers()
    assert len(handlers) == 47 == sum(REMOTE_SITES.values()) + sum(DEADLINE_SITES.values())


def test_c70_every_converted_site_catches_the_base_and_every_other_site_is_unchanged():
    handlers = _handlers()
    remote = collections.Counter((m, f) for m, f, caught, _ in handlers if caught == "RemoteStop")
    deadline = collections.Counter((m, f) for m, f, caught, _ in handlers if caught == "DeadlineExceeded")
    assert remote == REMOTE_SITES
    assert deadline == DEADLINE_SITES


def test_c70_the_counts_are_the_designs_29_plus_4_and_14():
    handlers = _handlers()
    pure = [h for h in handlers if h[2] == "RemoteStop" and h[3]]
    own = [h for h in handlers if h[2] == "RemoteStop" and not h[3]]
    assert len(pure) == 29, pure
    by_module = collections.Counter(m for m, *_ in pure)
    assert by_module == {"store.py": 19, "cache.py": 4, "cli.py": 4, "lease.py": 1, "background.py": 1}
    assert sorted((m, f) for m, f, *_ in own) == [("cli.py", "recover_pending"), ("store.py", "_confirm_missing"),
                                                  ("store.py", "_sync_round"), ("store.py", "_upload_batch")]
    assert sum(DEADLINE_SITES.values()) == 14
    assert not any(h[2] == "DeadlineExceeded" and h[3] for h in handlers)       # no pure re-raise is left on the old type


def test_c70_lease_look_keeps_catching_the_deadline_only():
    """C-40: `lease._look` turns a deadline into `unverified` and must never be widened to the base."""
    text = (SRC / "lease.py").read_text(encoding="utf-8")
    tree = ast.parse(text)
    look = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_look")
    caught = [ast.unparse(h.type) for n in ast.walk(look) if isinstance(n, ast.Try) for h in n.handlers if h.type]
    assert "store.DeadlineExceeded" in caught and "store.RemoteStop" not in caught


# ================================================================================================
# part 2: one row per site
# ================================================================================================

ROWS = {}


def row(name):
    def register(fn):
        ROWS[name] = fn
        return fn
    return register


@pytest.fixture
def ctx(monkeypatch, env, world, tmp_path):
    publish.REFUSED.clear()
    yield SimpleNamespace(mp=monkeypatch, env=env, world=world, tmp=tmp_path, paths=store.Paths.from_env())
    publish.REFUSED.clear()


@row("store.download_many")
def _(c, stop):
    drive = store.Drive(c.paths)

    def killed_mid_transfer(drv, names, incoming, *rest):
        (incoming / ULID).mkdir(parents=True)
        (incoming / ULID / "session.md").write_text("half", encoding="utf-8")
        raise stop

    c.mp.setattr(store, "_with_files_from", killed_mid_transfer)
    with raises_that_very_stop(stop) as caught:
        drive.download_many([ULID], c.paths.mirror, {ULID: "0" * 32})
    assert caught.value is stop
    assert not (c.paths.mirror / ULID / "session.md").exists()      # "nothing in here can be trusted"


@row("store._push_chunked")
def _(c, stop):
    ulid, raw = _seg_stage(c.paths, data_of(2))
    lease.mark_seen(c.paths, ulid)                                  # a lease seen here: an ordinary failure would say 8
    drive = store.Drive(c.paths)
    c.mp.setattr(drive, "list_one", boom(stop))
    with raises_that_very_stop(stop) as caught:
        store._push_chunked(drive, c.paths, c.tmp, ulid, b"x", raw)
    assert caught.value is stop
    assert ulid not in publish.REFUSED                              # a stop says nothing about the lease


@row("store._ids_of")
def _(c, stop):
    drive = store.Drive(c.paths)
    said = []
    c.mp.setattr(drive, "folder_ids", boom(stop))
    with raises_that_very_stop(stop) as caught:
        store._ids_of(drive, {}, ["A" * 26], said.append)
    assert caught.value is stop and said == []


@row("store._listing_with_md5")
def _(c, stop):
    drive = store.Drive(c.paths)
    c.mp.setattr(drive, "list_sessions_with_ids", boom(stop))
    with raises_that_very_stop(stop) as caught:
        store._listing_with_md5(drive)
    assert caught.value is stop                                     # never handed back as a value


@row("store._look_at")
def _(c, stop):
    drive = store.Drive(c.paths)
    c.mp.setattr(drive, "list_one", boom(stop))
    with raises_that_very_stop(stop) as caught:
        store._look_at(drive, "A" * 26, None)
    assert caught.value is stop


@row("store._confirm_missing (②)")
def _(c, stop):
    paths = c.paths
    drive = store.Drive(paths)
    said = []
    c.mp.setattr(store, "really_gone", boom(stop))
    store._confirm_missing(paths, drive, store.Index(paths), ["A" * 26], said.append)    # does not raise
    assert any("期限用完，當成看不到，留到下一輪" in line for line in said), said
    assert not (paths.state / store.MISSING_CURSOR).exists()         # the cursor stays: the next round asks again
    assert not store.Index(paths).missing_in_cloud()                          # and nothing is marked gone


@row("store._delete_batch")
def _(c, stop):
    drive = store.Drive(c.paths)
    warned = []
    c.mp.setattr(store, "_with_files_from", boom(stop))
    c.mp.setattr(store, "warn", warned.append)
    with raises_that_very_stop(stop) as caught:
        store._delete_batch(drive, c.paths, ["x/seg-1"])
    assert caught.value is stop and warned == []


def _entry_on_drive(c):
    ulid, _ = _seg_stage(c.paths, data_of(2))
    return ulid


@row("store._prepare_updates#1 (folder_ids)")
def _(c, stop):
    ulid, _old_raw = _update_with_old_raw(c.env, c.paths)
    drive = store.Drive(c.paths)
    c.mp.setattr(drive, "folder_ids", boom(stop))
    said = []
    with raises_that_very_stop(stop) as caught:
        store.upload_batch(drive, c.paths, warn=said.append)
    assert caught.value is stop
    assert not any("讀資料夾 ID 失敗" in line for line in said)
    assert ulid in store.outbox_ulids(c.paths)                       # the update stays where it was


@row("store._prepare_updates#2 (purge of a re-created folder)")
def _(c, stop):
    ulid, old_raw = _update_with_old_raw(c.env, c.paths)
    record = store._folder_record_path(c.paths, ulid)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"folder_id": "an-older-folder-id", "sent": [old_raw]}), encoding="utf-8")
    real = store.Drive._run
    purges = []

    def run(self, *args, **kw):
        if args and args[0] == "purge":
            purges.append(args)
            raise stop
        return real(self, *args, **kw)

    c.mp.setattr(store.Drive, "_run", run)
    said = []
    with raises_that_very_stop(stop) as caught:
        store.upload_batch(store.Drive(c.paths), c.paths, warn=said.append)
    assert caught.value is stop and len(purges) == 1
    assert not any("清掉剛寫回去的資料夾失敗" in line for line in said)
    assert ulid in store.outbox_ulids(c.paths)


@row("store._upload_batch#1 (copy raw)")
def _(c, stop):
    ulid = _entry_on_drive(c)
    calls = []
    c.mp.setattr(store, "_copy_batch", boom(stop, calls))
    with raises_that_very_stop(stop) as caught:
        store.upload_batch(store.Drive(c.paths), c.paths)
    assert caught.value is stop and len(calls) == 1                  # session.md never goes after a raw that did not
    assert (c.paths.outbox / ulid).is_dir()


@row("store._upload_batch#2 (copy session.md)")
def _(c, stop):
    ulid = _entry_on_drive(c)
    real, calls = store._copy_batch, []

    def second_fails(*args, **kw):
        calls.append(args)
        if len(calls) == 2:
            raise stop
        return real(*args, **kw)

    c.mp.setattr(store, "_copy_batch", second_fails)
    with raises_that_very_stop(stop) as caught:
        store.upload_batch(store.Drive(c.paths), c.paths)
    assert caught.value is stop and len(calls) == 2
    assert (c.paths.outbox / ulid).is_dir()


@row("store._upload_batch#3 (folder ids after the copies)")
def _(c, stop):
    ulid, _old_raw = _update_with_old_raw(c.env, c.paths)
    real, calls = store.Drive.folder_ids, []

    def second_fails(self):
        calls.append(1)
        if len(calls) == 2:                         # the first is `_prepare_updates`'; the second is the confirmation's
            raise stop
        return real(self)

    c.mp.setattr(store.Drive, "folder_ids", second_fails)
    said = []
    with raises_that_very_stop(stop) as caught:
        store.upload_batch(store.Drive(c.paths), c.paths, warn=said.append)
    assert caught.value is stop and len(calls) == 2
    assert not any("讀資料夾 ID 失敗" in line for line in said)


@row("store._upload_batch#4 (purge of a folder our copy re-created)")
def _(c, stop):
    ulid, _old_raw = _update_with_old_raw(c.env, c.paths)
    trigger = _purge_after_raws(c.env, ulid)
    c.mp.setenv("FAKE_RCLONE_PURGE_AFTER", str(trigger))
    real = store.Drive._run
    purges = []

    def run(self, *args, **kw):
        if args and args[0] == "purge":
            purges.append(args)
            raise stop
        return real(self, *args, **kw)

    c.mp.setattr(store.Drive, "_run", run)
    said = []
    with raises_that_very_stop(stop) as caught:
        store.upload_batch(store.Drive(c.paths), c.paths, warn=said.append)
    assert caught.value is stop and len(purges) == 1
    assert not trigger.exists(), "the purge hook never fired - the row proved nothing"
    assert not any("清掉剛寫回去的資料夾失敗" in line for line in said)


@row("store._upload_batch#5 (③ entry compare)")
def _(c, stop):
    ulid = _entry_on_drive(c)
    c.mp.setattr(store, "_entry_md5s", boom(stop))
    with raises_that_very_stop(stop) as caught:
        store.upload_batch(store.Drive(c.paths), c.paths)
    assert caught.value is stop
    assert (c.paths.outbox / ulid).is_dir()                          # put back as it was ...
    assert not list(c.paths.outbox.glob(".done-*"))                  # ... not left set aside


@row("store._sync_round#1 (listing)")
def _(c, stop):
    c.world(1)
    drive = store.Drive(c.paths)
    c.mp.setattr(drive, "list_sessions", boom(stop))
    with raises_that_very_stop(stop) as caught:
        store.sync(c.paths, drive, kick=False)
    assert caught.value is stop
    assert not (c.paths.state / "last-sync").exists()                # no fall back to the local index, nothing moved


@row("store._sync_round#2 (④ bulk download)")
def _(c, stop):
    c.world(2)
    drive = store.Drive(c.paths)
    singles = []
    c.mp.setattr(drive, "download_many", boom(stop))
    c.mp.setattr(drive, "download", boom(stop, singles))
    with raises_that_very_stop(stop) as caught:
        store.sync(c.paths, drive, kick=False)
    assert caught.value is stop
    assert singles == []                                             # no per-file fallback after the stop
    assert not (c.paths.state / "last-sync").exists()


@row("store._sync_round#3 (per-file download)")
def _(c, stop):
    c.world(1)
    drive = store.Drive(c.paths)
    c.mp.setattr(drive, "download", boom(stop))
    with raises_that_very_stop(stop) as caught:
        store.sync(c.paths, drive, kick=False)
    assert caught.value is stop
    assert not (c.paths.state / "last-sync").exists()                # not "unreadable, skip it"


@row("store.delete_session#1 (purge)")
def _(c, stop):
    drive = store.Drive(c.paths)
    listed = []
    c.mp.setattr(drive, "_run", boom(stop))
    c.mp.setattr(drive, "list_sessions", lambda: listed.append(1) or {})
    with raises_that_very_stop(stop) as caught:
        store.delete_session(c.paths, drive, "01" + "0" * 24)
    assert caught.value is stop and listed == []                     # the listing that settles a failed purge is not asked


@row("store.delete_session#2 (listing after a failed purge)")
def _(c, stop):
    drive = store.Drive(c.paths)
    c.mp.setattr(drive, "_run", boom(store.StoreError("purge failed")))
    c.mp.setattr(drive, "list_sessions", boom(stop))
    with raises_that_very_stop(stop) as caught:
        store.delete_session(c.paths, drive, "01" + "0" * 24)
    assert caught.value is stop                                      # not re-wrapped into "purge 失敗…列表也失敗"


@row("store._ensure_segmented")
def _(c, stop):
    ulid, raw = _seg_stage(c.paths, data_of(2))
    drive = store.Drive(c.paths)
    c.mp.setattr(drive, "download_segments", boom(stop))
    with raises_that_very_stop(stop) as caught:
        store._ensure_segmented(c.paths, drive, ulid, raw, retry=True)
    assert caught.value is stop                                      # not "the download failed, retry on a newer manifest"


@row("store._segments_gone")
def _(c, stop):
    drive = store.Drive(c.paths)
    c.mp.setattr(drive, "list_one", boom(stop))
    with raises_that_very_stop(stop) as caught:
        store._segments_gone(drive, "A" * 26, ["seg-1"])
    assert caught.value is stop                                      # not False ("the download's own error stands")


@row("store.read_raw_readonly")
def _(c, stop):
    ulid, raw = _seg_stage(c.paths, data_of(2))
    (c.paths.mirror / ulid / store.raw_name(raw)).unlink()           # `remember` mirrored the raw: this reads it from Drive
    drive = store.Drive(c.paths)
    c.mp.setattr(drive, "download_segments", boom(stop))
    header = {"agora": {"raw": raw}}
    with raises_that_very_stop(stop) as caught:
        store.read_raw_readonly(c.paths, drive, ulid, header)
    assert caught.value is stop                                      # not re-wrapped with `rclone_returncode`


@row("cache.pull")
def _(c, stop):
    c.mp.setattr(store, "_listing_with_md5", boom(stop))
    with raises_that_very_stop(stop) as caught:
        cache.pull(c.paths, [ID], {})
    assert caught.value is stop                                      # not "one session failed, carry on"


@row("cache.push#2 (per item)")
def _(c, stop):
    ulid, _ = _seg_stage(c.paths, data_of(1))
    assert store.upload_batch(store.Drive(c.paths), c.paths) == []
    c.mp.setattr(cache, "_push_mirrored", boom(stop))
    with raises_that_very_stop(stop) as caught:
        cache.push(c.paths, [ulid], {})
    assert caught.value is stop


@row("cache.push#1 (revive check)")
def _(c, stop):
    # Behaviourally the same as #2 (the re-raise of `fresh` lands in #2's clause either way), so this row is
    # a smoke check of the path; what pins the clause itself is the scan above.
    c.mp.setattr(cache, "_fresh_drive", boom(stop))
    with raises_that_very_stop(stop) as caught:
        cache.push(c.paths, [ULID], {}, not_exist_upload=True)
    assert caught.value is stop


@row("cache._fresh_drive")
def _(c, stop):
    drive = store.Drive(c.paths)
    c.mp.setattr(drive, "_run", boom(stop))
    with raises_that_very_stop(stop) as caught:
        cache._fresh_drive(drive, 0)
    assert caught.value is stop                                      # not the "refuse" StoreError that wraps a failure


@row("cli._lost_in_cloud")
def _(c, stop):
    c.mp.setattr(store, "really_gone", lambda drive, ulid, say: True)
    c.mp.setattr(store.Drive, "list_sessions", boom(stop))
    with raises_that_very_stop(stop) as caught:
        cli._lost_in_cloud(c.paths, ID)
    assert caught.value is stop                                      # out of budget is not "it is not gone" (False)


@row("cli.cmd_search")
def _(c, stop):
    c.mp.setattr(store, "sync", lambda paths, **kw: store.Index(paths))
    c.mp.setattr(store.Drive, "list_sessions_with_ids", boom(stop))
    args = cli.build_parser().parse_args(["search", "session", "--strict", "--json"])
    args.deadline = None
    with raises_that_very_stop(stop) as caught:
        cli.cmd_search(args, c.paths)
    assert caught.value is stop                                      # not "lock_authority null"


@row("cli._strict_lease")
def _(c, stop):
    c.mp.setattr(lease, "read_holder", boom(stop))
    row_ = {"locked_by": None}
    with raises_that_very_stop(stop) as caught:
        cli._strict_lease(row_, ULID, store.Drive(c.paths), {ULID: {"lease.json": "x"}})
    assert caught.value is stop and "lock_authority" not in row_


@row("cli._resolve (via _write_target)")
def _(c, stop):
    run_ = cli._Run(c.paths, {"agora_id": ID, "agent": "opencode", "dir": "/tmp", "agent_session_id": "s",
                              "parent": {"id": ID, "raw_md5": None}})
    c.mp.setattr(cli, "_save", lambda *a, **k: pytest.fail("a write was attempted"))
    c.mp.setattr(store, "sync", boom(stop))
    with raises_that_very_stop(stop) as caught:
        cli._write_target(c.paths, run_, check_drive=True)
    assert caught.value is stop                                      # out of budget never means "gone": write nothing
    assert store.outbox_count(c.paths) == 0


@row("cli.recover_pending (⑬)")
def _(c, stop):
    c.paths.pending.mkdir(parents=True, exist_ok=True)
    pending = c.paths.pending / f"{ULID}.json"
    pending.write_text(json.dumps({"agora_id": ID, "agent": "opencode", "dir": "/tmp", "agent_session_id": "ses_x",
                                   "parent": {"id": ID, "raw_md5": None}}), encoding="utf-8")
    c.mp.setattr(cli, "_collect_new", lambda run_, agent: None)
    c.mp.setattr(cli, "load_agent", lambda name: object())
    c.mp.setattr(cli, "_final_write", boom(stop))
    result = cli.recover_pending(c.paths)                            # deferred, not raised
    assert result is None or isinstance(result, str)
    assert pending.exists()                                          # the record stays, under its own name
    with raises_that_very_stop(stop) as caught:
        cli.recover_pending(c.paths, strict_deadline=True)           # `push`: the stop goes on, labelled
    assert caught.value is stop and stop.op == "復原"
    assert pending.exists()


@row("lease.inspect")
def _(c, stop):
    c.mp.setattr(store, "_directed_look", lambda drive, ulid: store._Look(True, {"lease.json": "x", "session.md": "y"}))
    c.mp.setattr(lease, "_read_holder", boom(stop))
    with raises_that_very_stop(stop) as caught:
        lease.Leases(store.Drive(c.paths)).inspect(ULID)
    assert caught.value is stop                                      # not an "unknown" row


@row("background.process_trash_queue")
def _(c, stop):
    c.paths.trash_queue.mkdir(parents=True, exist_ok=True)
    (c.paths.trash_queue / ULID).write_text("", encoding="utf-8")
    warned = []
    c.mp.setattr(store, "delete_session", boom(stop))
    c.mp.setattr(store, "warn", warned.append)
    with raises_that_very_stop(stop) as caught:
        background.process_trash_queue(c.paths, store.Drive(c.paths))
    assert caught.value is stop and warned == []
    assert (c.paths.trash_queue / ULID).exists()                     # still queued


def test_c70_there_is_a_row_for_every_converted_site():
    assert sum(REMOTE_SITES.values()) == 33 == len(ROWS)
    labelled = collections.Counter()
    for name in ROWS:
        module, _, rest = name.partition(".")
        function = rest.split("#")[0].split(" ")[0]
        labelled[(module, function)] += 1
    for (module, function), count in REMOTE_SITES.items():
        stem = module.removesuffix(".py")
        key = (stem, function.lstrip("_")) if (stem, function.lstrip("_")) in labelled else None
        if key is None:
            key = next((k for k in labelled if k[0] == stem and k[1] in (function, function.lstrip("_"))
                        or (k[0] == stem and function.startswith(k[1].replace("_resolve", "_write_target")))), None)
        assert key is not None, f"no row for {module}:{function}"
    assert labelled[("store", "_upload_batch")] == 5 and labelled[("store", "_sync_round")] == 3
    assert labelled[("cache", "push")] == 2 and labelled[("store", "_prepare_updates")] == 2


@pytest.mark.parametrize("name", list(ROWS))
def test_c70_a_remote_stop_passes_the_site(name, ctx, stop):
    ROWS[name](ctx, stop)
