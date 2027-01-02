import _guard

"""#744 PR-C1b/C1c, C-70 "逐點表" (the frame of C-24): every place that lets a remote stop through.

Design `744-backoff-status.md` (重新核對) C-70. C1b: 29 pure `except …: raise` sites became `except RemoteStop: raise`
and four sites with their own handling (②③④⑬) changed the caught type. C1c: `RateLimited` hangs under
`RemoteStop`, so the same table now has a `rate-limited` column; the sites that kept `DeadlineExceeded` (① ⑤ ⑥ ⑭
⑰) are the ones that must *not* treat a rate limit like a deadline, and the six new ones (C-70 "新增穿出") are rows too.
`ThirdStop` stays as the proof that a site catches the *base*: a `RemoteStop` that is neither kind.

Two parts:
- a scan of the source (every handler that names `DeadlineExceeded` or `RemoteStop`: which ones are the base, which
  ones stay), so a new site that is not in the table is red;
- a row per site: inject each stop one call below the site and check the stop leaves it (the own-handling sites: their
  own documented handling per kind), with nothing more asked of Drive and nothing written."""

import ast
import collections
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agora import background, backoff, cache, cli, fork_ops, lease, migrate, publish, remote_exit, session_writeback
from agora import show_remote, store
from _deadline_744_world import world, env, run  # noqa: F401
from test_segment_write import _stage as _seg_stage, data_of
from test_upload_batch import _purge_after_raws, _update_with_old_raw

SRC = Path(__file__).resolve().parents[2] / "src" / "agora"
ULID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
ID = f"agora:{ULID}"


class ThirdStop(store.RemoteStop):
    """A remote stop that is neither a deadline nor a rate limit: what a site that catches the base must also let out."""


def _deadline():
    return store.DeadlineExceeded("expired", op="x", budget=3, elapsed=3)


def _limited():
    return store.RateLimited(backoff.Hold(next_retry_at=1_000_000_030.0, retry_after=30, consecutive=1, scope="default"))


STOPS = {"deadline": _deadline, "third-stop": lambda: ThirdStop("stopped"), "rate-limited": _limited}
#: The command layer maps only the two kinds that have an exit code; a site that does mapping (not letting out) is
#: shown the same two kinds. (`remote_exit.exit_code` of anything else is a `TypeError` by design.)
MAPPED = ("deadline", "rate-limited")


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

#: (module, function) -> how many `except` clauses of that function are named, after C1c.
#: `remote` = `RemoteStop`, `deadline` = still `DeadlineExceeded`.
REMOTE_SITES = collections.Counter({
    # C1b: the 29 pure re-raises and ② ③ ④ ⑬
    ("store.py", "download_many"): 1, ("store.py", "_push_chunked"): 1, ("store.py", "_ids_of"): 1,
    ("store.py", "_listing_with_md5"): 1, ("store.py", "_look_at"): 1, ("store.py", "_confirm_missing"): 1,
    ("store.py", "_delete_batch"): 1, ("store.py", "_prepare_updates"): 2, ("store.py", "_upload_batch"): 5,
    ("store.py", "_sync_round"): 3, ("store.py", "delete_session"): 2, ("store.py", "_ensure_segmented"): 1,
    ("store.py", "_segments_gone"): 1, ("store.py", "read_raw_readonly"): 1,
    ("store.py", "refresh_one"): 1,                                            # #824 (C-824-5): the download's own re-raise
    ("store.py", "sessions_root_exists"): 1,                                   # #1050: gone probe re-raise
    ("cache.py", "pull"): 1, ("cache.py", "push"): 2, ("cache.py", "_fresh_drive"): 1,
    ("drain.py", "run"): 1,                                                    # #874: `push --all`'s pure re-raise in front of its error capture
    ("cli.py", "_lost_in_cloud"): 1, ("cli.py", "_strict_lease"): 1,
    ("cli.py", "_resolve"): 1, ("cli.py", "recover_pending"): 1,
    ("lease.py", "inspect"): 1, ("background.py", "process_trash_queue"): 1,
    # C1c: ⑦-⑫ and ⑮⑯⑱ become the base (they print or map the kind they got), and the new ones
    ("cli.py", "_presync"): 1, ("cli.py", "_import_into_session"): 1,          # ⑦ ⑧
    ("cli.py", "_delete_sync"): 1, ("cli.py", "cmd_edit"): 1,                  # ⑨ ⑩
    ("cli.py", "cmd_show"): 2, ("cli.py", "_main"): 1,                         # ⑪ ⑫; #1050: cmd_show 2 (refresh_one + gone probe)
    ("lease.py", "held"): 2,                                                   # ⑮ ⑯
    ("session_writeback.py", "check_lineage"): 1,                              # ⑱
    ("cli.py", "_import_once"): 1, ("cli.py", "cmd_import"): 1,                 # new: C-59
    ("cli.py", "cmd_migrate"): 1, ("migrate.py", "_listing"): 1,               # new: C-33 (D)
    ("fork_ops.py", "read_consistent_snapshot"): 1,                            # new
})
#: The 5 that stay `DeadlineExceeded` on purpose: they hold something only a deadline has, or C-40.
DEADLINE_SITES = collections.Counter({
    ("store.py", "_run"): 1,                                                   # ① (names the phase on the deadline's `op`)
    ("background.py", "start"): 1,                                             # ⑤ (inline run: a deadline is DEADLINE; a limit never gets here)
    ("cache.py", "wait_upload_lock"): 1,                                       # ⑥ (lock wait: only a deadline has a holder; #874 moved it out of `push`)
    ("lease.py", "_look"): 1,                                                  # ⑭ (C-40: a deadline is `unverified`, a limit goes on)
    ("lease_cli.py", "main"): 1,                                               # ⑰ (a deadline is 11; a limit is answered per id, C-74)
})
#: Handlers that name the stop *types* but are not an `except` of a function that calls Drive: none today.
#: `lease.acquire_all` names `RateLimited` (two clauses) and `lease_cli.main` too; the scan below pins those by name.
RATE_LIMITED_ONLY = {("lease.py", "acquire_all"): 2, ("lease_cli.py", "main"): 2}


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


def test_c70_the_table_covers_every_handler_and_none_is_missing():
    handlers = _handlers()
    assert len(handlers) == 55 == sum(REMOTE_SITES.values()) + sum(DEADLINE_SITES.values())  # #1050: cmd_show 1->2, sessions_root_exists +1


def test_c70_every_converted_site_catches_the_base_and_every_other_site_is_unchanged():
    handlers = _handlers()
    remote = collections.Counter((m, f) for m, f, caught, _ in handlers if caught == "RemoteStop")
    deadline = collections.Counter((m, f) for m, f, caught, _ in handlers if caught == "DeadlineExceeded")
    assert remote == REMOTE_SITES
    assert deadline == DEADLINE_SITES


def test_c70_the_counts_are_29_plus_the_new_pure_ones_and_the_own_handling_ones():
    handlers = _handlers()
    pure = [h for h in handlers if h[2] == "RemoteStop" and h[3]]
    own = [h for h in handlers if h[2] == "RemoteStop" and not h[3]]
    assert len(pure) == 33, pure                          # #1050: +sessions_root_exists; prior 32
    by_module = collections.Counter(m for m, *_ in pure)
    assert by_module == {"store.py": 21, "cache.py": 4, "cli.py": 3, "lease.py": 1, "background.py": 1,
                         "fork_ops.py": 1, "migrate.py": 1, "drain.py": 1}
    assert sorted((m, f) for m, f, *_ in own) == sorted([
        ("cli.py", "recover_pending"), ("store.py", "_confirm_missing"), ("store.py", "_sync_round"),
        ("store.py", "_upload_batch"), ("cli.py", "_presync"), ("cli.py", "cmd_import"), ("cli.py", "_import_into_session"),
        ("cli.py", "_import_once"), ("cli.py", "_delete_sync"), ("cli.py", "cmd_edit"), ("cli.py", "cmd_show"), ("cli.py", "cmd_show"),
        ("cli.py", "cmd_migrate"), ("cli.py", "_main"), ("lease.py", "held"), ("lease.py", "held"),
        ("session_writeback.py", "check_lineage")])
    assert sum(DEADLINE_SITES.values()) == 5
    assert not any(h[2] == "DeadlineExceeded" and h[3] for h in handlers)       # no pure re-raise is left on the old type


def test_c70_the_two_places_that_name_only_the_rate_limit_are_pinned_too():
    """`acquire_all` lets a limit out in front of its `(StoreError, OSError)` -> unverified (C-40); `lease_cli`
    answers one per id (C-74). Neither is an `except RemoteStop`, so the scan above cannot see them."""
    found = collections.Counter()
    for name, function in (("lease.py", "acquire_all"), ("lease_cli.py", "main")):
        tree = ast.parse((SRC / name).read_text(encoding="utf-8"))
        node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == function)
        for h in (h for t in ast.walk(node) if isinstance(t, ast.Try) for h in t.handlers if h.type is not None):
            if ast.unparse(h.type).split(".")[-1] == "RateLimited":
                found[(name, function)] += 1
    assert found == {("lease.py", "acquire_all"): 2, ("lease_cli.py", "main"): 2}


def test_c70_no_broad_handler_that_reaches_drive_is_left_without_a_stop_in_front_of_it():
    """The "新增的寬攔截沒有列進表就紅" half: every `except StoreError/Exception` in a function that is not on the
    reviewed list has a `RemoteStop` (or `RateLimited`) handler in front of it in the same `try`."""
    broad = {"StoreError", "Exception", "BaseException", "RuntimeError"}
    unguarded = collections.Counter()
    for path in sorted(SRC.glob("*.py")):
        if path.name in ("tui.py", "tui_sync.py") or path.parent.name == "agents":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}

        def function_of(node):
            while node in parents:
                node = parents[node]
                if isinstance(node, ast.FunctionDef):
                    return node.name
            return ""

        for t in (n for n in ast.walk(tree) if isinstance(n, ast.Try)):
            guarded = False
            for h in t.handlers:
                names = {ast.unparse(e).split(".")[-1] for e in (h.type.elts if isinstance(h.type, ast.Tuple) else [h.type])
                         if e is not None}
                if names & {"RemoteStop", "RateLimited"}:
                    guarded = True
                if (names & broad or h.type is None) and not guarded:
                    unguarded[(path.name, function_of(t))] += 1
    assert unguarded == REVIEWED_BROAD, sorted((unguarded - REVIEWED_BROAD).items())


#: The broad handlers without a stop in front, reviewed one by one (12-17, C1c): the local-only ones (no Drive call
#: in the `try`), the process boundaries (§2 刻意保留), and the ones that re-raise or are answered by the command.
REVIEWED_BROAD = collections.Counter({
    ("cli.py", "_refuse_unreadable_raw"): 1, ("cli.py", "_last_raw"): 1, ("cli.py", "_collect_new"): 1,
    ("cli.py", "_periodic_write"): 2, ("cli.py", "cmd_show_local_only"): 2, ("cli.py", "_prepare_deadlines"): 1,
    ("cli.py", "cmd_show"): 1,                                                # #1050: local-only output/read-source emit then re-raise
    ("cli.py", "_load_for_launch"): 1, ("cli.py", "cmd_continue"): 2, ("cli.py", "take_down"): 1,
    ("cli.py", "_claim_rescue_entry"): 2,                                                     # #959: local-only (session_write_lock + folder.rename; no Drive call)
    ("cli.py", "_write_one"): 1, ("cli.py", "_remember_continue_raw"): 1,   # #1011: continue-state file only; no Drive call
    ("cli.py", "_continue_snapshot"): 1,                      # #1011: local swap repair and read, `check_drive=False`
    ("continue_shell.py", "_start_child"): 1, ("fingerprint.py", "row_fingerprint"): 1,
    ("fork_ops.py", "read_consistent_snapshot"): 1,           # `require_usable_raw`: the local header check
    ("lease.py", "change"): 2,                                # C-74: `change` turns a limit after its write into `unverified`
    ("lease_cli.py", "main"): 1,                              # the outer one: nothing is left to reach it (per-id catch above)
    ("orphan_guard.py", "arm"): 1, ("private_tmp.py", "sweep"): 1, ("private_tmp.py", "__init__"): 1,
    ("publish_results.py", "flush"): 1, ("round_child.py", "run_round"): 1,
    ("publish_results.py", "_flush_errors"): 1,               # PR-D C-49: the side channel never breaks an upload (one warning)
    ("pending_observations.py", "apply"): 1, ("pending_observations.py", "clear"): 1,
    ("pending_observations.py", "failure"): 1,  # local best-effort observations; no Drive calls
    ("outbox_status.py", "main"): 1,                          # PR-D C-50: any unexpected error is exit 2, no Drive call in the `try`
    ("store.py", "upload_batch"): 1,                          # PR-D C-49: registers the kind (`rec.failed(e)`) and re-raises
    ("store.py", "session_has_pending"): 1,                   # #1059: local lock and stat only
    ("store.py", "_upload_batch"): 2,                         # #946: both `try`s are local-only (the marker, the lock, `publish.mark_sending`; no Drive call)
    ("show_remote.py", "cmd_show_remote"): 1, ("show_remote.py", "_show_remote"): 2,   # mapped by `classified`
    ("start_child.py", "run"): 1, ("sync_child.py", "main"): 1,
    ("store.py", "_communicate"): 2, ("store.py", "_stop_group"): 1, ("store.py", "stage"): 1,
    ("store.py", "acquire_upload_lock_nb"): 1, ("store.py", "_entry_header"): 1, ("store.py", "_build_batch"): 1,
    ("store.py", "_clean_segments"): 1, ("store.py", "_put_back_locked"): 1, ("store.py", "_rescue_deleted"): 2, ("store.py", "_named_raw"): 1,
    ("store.py", "_join_segments"): 1, ("store.py", "list_sessions"): 1, ("store.py", "list_sessions_with_ids"): 1,
    ("store.py", "_stage_raw"): 1, ("store.py", "_tx"): 1, ("store.py", "download_many"): 2,
})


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
ONLY = {}                  # row name -> the stop kinds the row is about (a row that maps or tells kinds apart)


def row(name, only=None):
    def register(fn):
        ROWS[name] = fn
        if only is not None:
            ONLY[name] = only
        return fn
    return register


@pytest.fixture
def ctx(monkeypatch, env, world, tmp_path, capsys):
    publish.REFUSED.clear()
    remote_exit.reset()
    yield SimpleNamespace(mp=monkeypatch, env=env, world=world, tmp=tmp_path, paths=store.Paths.from_env(), capsys=capsys)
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


@row("store.refresh_one (#824)")
def _(c, stop):
    (ulid,) = c.world(1, local=True)
    index = store.Index(c.paths)
    index.drop(ulid)                                                  # no local row: the refresh has to download
    c.mp.setattr(store.Drive, "download", boom(stop))
    with raises_that_very_stop(stop) as caught:
        store.refresh_one(c.paths, index, ulid)
    assert caught.value is stop                                       # not `failed`, and the private directory is gone
    assert not any(p.name.startswith(".refresh-") for p in c.paths.cache.iterdir())


@row("store._confirm_missing (②)")
def _(c, stop):
    paths = c.paths
    drive = store.Drive(paths)
    said = []
    c.mp.setattr(store, "really_gone", boom(stop))
    store._confirm_missing(paths, drive, store.Index(paths), ["A" * 26], said.append)    # does not raise
    word = "遠端限流中" if isinstance(stop, store.RateLimited) else "期限用完"
    assert any(f"{word}，當成看不到，留到下一輪" in line for line in said), said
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
        store.sync(c.paths, drive, kick=False, strict=True)       # strict: the C-34 retreat is the plain call's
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
        store.sync(c.paths, drive, kick=False, strict=True)       # strict: the C-34 retreat is the plain call's
    assert caught.value is stop
    assert singles == []                                             # no per-file fallback after the stop
    assert not (c.paths.state / "last-sync").exists()


@row("store._sync_round#3 (per-file download)")
def _(c, stop):
    c.world(1)
    drive = store.Drive(c.paths)
    c.mp.setattr(drive, "download", boom(stop))
    with raises_that_very_stop(stop) as caught:
        store.sync(c.paths, drive, kick=False, strict=True)       # strict: the C-34 retreat is the plain call's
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


@row("store._sync_round#1b (strict --json keeps the listing)")
def _(c, stop):
    # #835 M-2: cmd_search no longer lists; the round's own listing (`keep_listing`) raises here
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


# ---- C1c: the sites that map a stop (both kinds that have a code; `third-stop` has none by design) -----------------

def _marker_and_code(c, code):
    lines = [l for l in c.capsys.readouterr().err.splitlines() if l.startswith(("agora-deadline", "agora-rate-limited"))]
    return lines, code


def _args(*argv):
    args = cli.build_parser().parse_args(list(argv))
    args.deadline = None
    return args


@row("cli._presync (⑦)", only=MAPPED)
def _(c, stop):
    c.world(1, local=True)
    known = next(iter(store.Index(c.paths).known()))
    c.mp.setattr(store, "refresh_one", boom(stop))                     # #824: the pre-write step asks one session, not a sync
    index = cli._presync(c.paths, [f"agora:{known}"])                  # the id is here: the command goes on with the local index
    assert known in index.known()
    lines, _ = _marker_and_code(c, 0)
    assert len(lines) == 1 and lines[0].startswith("agora-rate-limited presync " if isinstance(stop, store.RateLimited)
                                                    else "agora-deadline presync ")
    with raises_that_very_stop(stop) as caught:
        cli._presync(c.paths, [f"agora:{ULID}"])                       # an id this machine lacks: the stop itself, labelled
    assert caught.value is stop and (stop.cli_op, stop.cli_id) == ("presync", f"agora:{ULID}")


@row("cli._import_into_session (⑧)", only=MAPPED)
def _(c, stop):
    c.mp.setattr(session_writeback, "check_target", boom(stop))
    args = SimpleNamespace(session=ULID, as_new=False)
    code = cli._import_into_session(args, c.paths, SimpleNamespace(name="codex"), ["ext"], {}, [])
    assert code == cli.EXIT_LEASE_UNVERIFIED == 8                        # a limit is 8 here, as a deadline is (C-33 (W))
    lines, _ = _marker_and_code(c, code)
    assert len(lines) == 1 and lines[0].startswith(f"agora-{'rate-limited' if isinstance(stop, store.RateLimited) else 'deadline'}"
                                                   f" import-session agora:{ULID} ")
    publish.REFUSED.clear()


@row("cli._delete_sync (⑨)", only=MAPPED)
def _(c, stop):
    c.mp.setattr(store, "sync", boom(stop))
    with raises_that_very_stop(stop) as caught:
        cli._delete_sync(c.paths, [ID])
    assert caught.value is stop and (stop.cli_op, stop.cli_id) == ("presync-strict", ID)


@row("cli.cmd_edit (⑩)", only=MAPPED)
def _(c, stop):
    c.mp.setattr(store, "sync", boom(stop))
    c.mp.setattr(cli, "_save", lambda *a, **k: pytest.fail("a write was attempted"))
    args = _args("edit", "session", ID, "--add-tag", "t", "--expect-tags", "[]")
    with raises_that_very_stop(stop) as caught:
        cli.cmd_edit(args, c.paths)
    assert caught.value is stop and (stop.cli_op, stop.cli_id) == ("presync-strict", ID)


@row("cli.cmd_show (⑪)", only=MAPPED)
def _(c, stop):
    (ulid,) = c.world(1, local=True)
    c.mp.setattr(store, "refresh_one", boom(stop))
    assert cli.cmd_show(_args("show", "session", f"agora:{ulid}"), c.paths) == 0       # the local copy is the answer
    lines, _ = _marker_and_code(c, 0)
    assert len(lines) == 1 and f" show agora:{ulid} " in lines[0]
    with raises_that_very_stop(stop) as caught:
        cli.cmd_show(_args("show", "session", ID), c.paths)                           # no copy: the stop, never "not found"
    assert caught.value is stop and (stop.cli_op, stop.cli_id) == ("show", ID)


@row("cli._main (⑫)", only=MAPPED)
def _(c, stop):
    c.mp.setitem(cli.ACTIONS, "show", boom(stop))
    code = cli.main(["show", "session", ID])
    assert code == remote_exit.exit_code(stop)
    lines, _ = _marker_and_code(c, code)
    assert len(lines) == 1 and f" show {ID} " in lines[0]


@row("cli.cmd_import (new: C-59)", only=MAPPED)
def _(c, stop):
    from test_cli import FakeAgent
    agent = FakeAgent()
    c.mp.setattr(cli, "load_agent", lambda name: agent)
    assert cli.main(["import", "session", "--agent", "opencode", "--external-session-id", "ses_a"]) == 0
    ulid = c.capsys.readouterr().out.strip().split(":")[1]
    agent.sessions["ses_a"] = [*agent.sessions["ses_a"], "再一個", "好"]
    for f in list((c.paths.mirror / ulid).iterdir()):
        if f.name != "session.md":
            f.unlink()                                                  # the old raw has to be fetched
    (c.paths.state / "last-sync").write_text(str(time.time()))
    c.mp.setattr(store, "fetch_raw", boom(stop))
    code = cli.main(["import", "session", "--agent", "opencode", "--external-session-id", "ses_a"])
    assert code == remote_exit.exit_code(stop)                          # and not "沒做變少不覆蓋比對就更新"
    err = c.capsys.readouterr().err
    assert "沒做「變少不覆蓋」比對" not in err and "ses_a 匯入失敗" in err
    assert len([l for l in err.splitlines() if l.startswith(("agora-deadline", "agora-rate-limited"))]) == 1


@row("cli._import_once (new: C-59)", only=MAPPED)
def _(c, stop):
    from test_cli import FakeAgent
    agent = FakeAgent()
    c.mp.setattr(cli, "load_agent", lambda name: agent)
    assert cli.main(["import", "session", "--agent", "opencode", "--external-session-id", "ses_a"]) == 0
    ulid = c.capsys.readouterr().out.strip().split(":")[1]
    agent.sessions["ses_a"] = [*agent.sessions["ses_a"], "再一個", "好"]
    c.mp.setattr(store, "fetch_raw", boom(stop))
    with raises_that_very_stop(stop) as caught:
        cli._import_one(agent, "ses_a", {}, c.paths, store.Index(c.paths))
    assert caught.value is stop and (stop.cli_op, stop.cli_id) == ("presync", f"agora:{ulid}")


@row("cli.cmd_migrate (new)", only=MAPPED)
def _(c, stop):
    c.mp.setattr(migrate, "inventory", boom(stop))
    code = cli.cmd_migrate(["inventory"])
    assert code == remote_exit.exit_code(stop)
    lines, _ = _marker_and_code(c, code)
    assert len(lines) == 1 and " sync" in lines[0]


@row("migrate._listing (new)", only=MAPPED)
def _(c, stop):
    c.paths.config.mkdir(parents=True, exist_ok=True)
    (c.paths.config / "config.json").write_text(json.dumps({"folders": {"agora": "agora"}}), encoding="utf-8")
    c.mp.setattr(store.Drive, "list_sessions", boom(stop))
    with raises_that_very_stop(stop) as caught:
        migrate._listing(c.paths)
    assert caught.value is stop                                          # not a `MigrateError`


@row("fork_ops.read_consistent_snapshot (new)")
def _(c, stop):
    (ulid,) = c.world(1, local=True)
    seen = []
    c.mp.setattr(fork_ops, "_read_matching_raw", boom(stop, seen))
    with raises_that_very_stop(stop) as caught:
        fork_ops.read_consistent_snapshot(c.paths, ulid, continuing=True)
    assert caught.value is stop and len(seen) == 1                       # not retried, not re-wrapped


@row("lease.held#1 (directed look) (⑮)")
def _(c, stop):
    c.mp.setattr(store, "_directed_look", boom(stop))
    out = lease.Leases(store.Drive(c.paths)).held(ULID)
    assert out["stop"] is stop and out["error"] is None and out["folder"] == "failed"


@row("lease.held#2 (lease.json download) (⑯)")
def _(c, stop):
    c.mp.setattr(store, "_directed_look", lambda drive, ulid: store._Look(True, {"lease.json": "x", "session.md": "y"}))
    c.mp.setattr(lease, "_read_holder", boom(stop))
    out = lease.Leases(store.Drive(c.paths)).held(ULID)
    assert out["stop"] is stop and out["lease"] == "unreadable" and out["error"] is None


@row("session_writeback.check_lineage (⑱)", only=MAPPED)
def _(c, stop):
    agent = SimpleNamespace(name="codex", turns=lambda raw: [])
    exported = SimpleNamespace(session_id="s", raw_digest=lambda: "new-md5")
    target = SimpleNamespace(ulid=ULID, header={"agora": {"raw": {"md5": "old-md5"}}})
    index = SimpleNamespace(by_source=lambda name, sid: [])
    c.mp.setattr(session_writeback, "turns_of", lambda a, e: [])
    c.mp.setattr(session_writeback, "content_turn_count", lambda turns: 3)
    c.mp.setattr(store, "read_raw_readonly", boom(stop))
    refusal = session_writeback.check_lineage(c.paths, index, target, agent, exported, store.Drive(c.paths))
    assert refusal.stop is stop and refusal.exit == 8 and refusal.code == "unverified"


@row("store._run#1 (folder_id) (①)")
def _(c, stop):
    c.mp.setattr(store.Drive, "folder_id", boom(stop))
    c.mp.setattr(store.Drive, "backoff", property(lambda self: SimpleNamespace(check=lambda kind="write": None, touch_intent=lambda: None)))
    drive = store.Drive(c.paths)
    drive.stage_now = "確認列表"
    with raises_that_very_stop(stop) as caught:
        drive._run("lsjson", "gdrive:sessions")
    assert caught.value is stop
    if isinstance(stop, store.DeadlineExceeded):
        assert stop.op == "確認列表"                                        # the one thing this clause is for
    else:
        assert not hasattr(stop, "op")                                    # a limit carries no phase name


@row("lease._look (⑭)", only=MAPPED)
def _(c, stop):
    c.mp.setattr(store, "_directed_look", boom(stop))
    drive = store.Drive(c.paths)
    if isinstance(stop, store.DeadlineExceeded):
        with pytest.raises(lease.LeaseError) as caught:
            lease._look(drive, c.paths, ULID, {"lease.json": "x"})
        assert caught.value.code == "unverified"                           # C-17: a deadline is "unverified" (8)
    else:
        with raises_that_very_stop(stop) as caught:
            lease._look(drive, c.paths, ULID, {"lease.json": "x"})
        assert caught.value is stop                                        # C-40: a limit is never `unverified`


@row("lease.acquire_all (new: C-40)", only=MAPPED)
def _(c, stop):
    c.mp.setenv("ANGAREION_IDENTITY", "alice")
    service = lease.Leases(store.Drive(c.paths), waiter=lambda s: None)
    c.mp.setattr(lease.Leases, "_plan_acquire", lambda self, ulid: {"ttl": 600})
    c.mp.setattr(lease.Leases, "_write", boom(stop))
    if isinstance(stop, store.DeadlineExceeded):
        assert service.acquire_all([ULID]) == {ULID: "unverified"}
    else:
        with raises_that_very_stop(stop):
            service.acquire_all([ULID])
    c.mp.setattr(lease.Leases, "_write", lambda self, ulid, data: None)
    c.mp.setattr(lease.Leases, "inspect", boom(stop))
    if isinstance(stop, store.DeadlineExceeded):
        assert service.acquire_all([ULID]) == {ULID: "unverified"}
    else:
        with raises_that_very_stop(stop):
            service.acquire_all([ULID])                                     # the read-back, the second clause


@row("lease_cli.main (⑰)", only=MAPPED)
def _(c, stop):
    c.paths.config.mkdir(parents=True, exist_ok=True)
    c.mp.setattr(lease.Leases, "inspect", boom(stop))
    code = cli.main(["lease", "inspect", "--session", ID])
    err = c.capsys.readouterr().err
    if isinstance(stop, store.DeadlineExceeded):
        assert code == 11 and err.startswith(f"agora-deadline lease {ID} ")
    else:
        assert code == 8 and f"agora-lease-unverified {ID}" in err and "agora-rate-limited" not in err    # C-74


@row("show_remote._show_remote (new)", only=MAPPED)
def _(c, stop):
    c.paths.config.mkdir(parents=True, exist_ok=True)
    (c.paths.config / "config.json").write_text(json.dumps({"folders": {"agora": "agora"}}), encoding="utf-8")
    c.mp.setattr(store.Drive, "list_one", boom(stop))
    code = show_remote.cmd_show_remote(_args("show", "session", ID, "--remote"))
    assert code == remote_exit.exit_code(stop)
    lines, _ = _marker_and_code(c, code)
    assert len(lines) == 1 and f" show-remote {ID} " in lines[0]


@row("background.start (⑤, through run)", only=MAPPED)
def _(c, stop):
    ulid, _ = _seg_stage(c.paths, data_of(1))
    c.mp.setattr(store, "push_outbox", boom(stop))
    if isinstance(stop, store.DeadlineExceeded):
        with raises_that_very_stop(stop):
            background.run(c.paths)                                          # the inline caller turns it into DEADLINE
        c.mp.setenv("AGORA_UPLOAD", "inline")
        assert background.start(c.paths) == background.DEADLINE
    else:
        assert background.run(c.paths) == 0                                  # ends cleanly with one line, no traceback
        err = c.capsys.readouterr().err
        assert err.count("遠端限流中，到") == 1 and "Traceback" not in err
    lock = store.hold_upload_lock(c.paths)
    assert lock is not None                                                  # the upload lock was let go
    lock.close()
    assert ulid in store.outbox_ulids(c.paths)


@row("store.sessions_root_exists")
def _(c, stop):
    c.mp.setattr(store.Drive, "_run", boom(stop))
    with raises_that_very_stop(stop):
        store.sessions_root_exists(c.paths)


@row("kept: cache.wait_upload_lock#0 (lock wait) (⑥)", only=("deadline",))
def _(c, stop):
    c.paths.state.mkdir(parents=True, exist_ok=True)
    held = store.hold_upload_lock(c.paths)
    try:
        clock = [0.0]
        from agora import deadline as dl
        budget = dl.Deadline(1, clock=lambda: clock[0])
        c.mp.setattr(cache.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + 2))
        with pytest.raises(store.DeadlineExceeded) as caught:
            cache.push(c.paths, [ULID], {}, deadline=budget)
        assert caught.value.holder is not None                              # only a deadline has a lock holder to name
    finally:
        held.close()


@row("drain.run#0 (re-raise before the error capture)")
def _(c, stop):
    """#874: `background.run` lets any stop out; `drain.run` must not turn it into a `Result` or an error line."""
    from agora import deadline as dl, drain
    ulid, _ = _seg_stage(c.paths, data_of(1))
    c.mp.setattr(background, "run", boom(stop))
    with raises_that_very_stop(stop) as caught:
        drain.run(c.paths, deadline=dl.Deadline(60))
    assert caught.value is stop
    lock = store.hold_upload_lock(c.paths)
    assert lock is not None                                                  # the upload lock was let go
    lock.close()
    assert ulid in store.outbox_ulids(c.paths)
    assert "[agora]" not in c.capsys.readouterr().err                        # not said as an ordinary failure


def _site_of(name: str) -> tuple[str, str]:
    module, _, rest = name.removeprefix("kept: ").partition(".")
    function = rest.split("#")[0].split(" ")[0]
    return f"{module}.py", function


def test_c70_there_is_a_row_for_every_converted_site_and_every_kept_one():
    per_site = collections.Counter(_site_of(n) for n in ROWS if not n.startswith("kept:"))
    for site, clauses in REMOTE_SITES.items():
        assert per_site[site] >= 1, f"no row for {site}"
    for site, rows in {("store.py", "_upload_batch"): 5, ("store.py", "_sync_round"): 4, ("store.py", "_prepare_updates"): 2,
                       ("store.py", "delete_session"): 2, ("lease.py", "held"): 2, ("cache.py", "push"): 2}.items():
        assert per_site[site] == rows, site
    every = {_site_of(n) for n in ROWS}
    for site in DEADLINE_SITES:
        assert site in every, f"no row for the kept {site}"


CASES = [(name, kind) for name in ROWS for kind in STOPS if kind in ONLY.get(name, tuple(STOPS))]


@pytest.mark.parametrize("name,kind", CASES, ids=[f"{n}|{k}" for n, k in CASES])
def test_c70_a_remote_stop_passes_the_site(name, kind, ctx, monkeypatch):
    monkeypatch.setenv("FAKE_RCLONE_NO_FILE_ID", "1")   # #1069: the rows were set on the folder-ID reads (fallback, C-7)
    ROWS[name](ctx, STOPS[kind]())
