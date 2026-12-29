"""memrecall command line: `find`, `neighbors`, `index`, `status`, `--version`."""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from typing import Callable, Sequence

from memrecall import __version__
from memrecall import indexer, retrieve, scope as scope_mod, status, store
from memrecall.agora_cli import AgoraCli, Unavailable

EXIT_OK, EXIT_USAGE, EXIT_UNAVAILABLE = 0, 2, 3
LOCK_WAIT_S = 60


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="memrecall")
    p.add_argument("--version", action="version", version=f"memrecall {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    idx = sub.add_parser("index", help="run one indexing round")
    idx.add_argument("--once", action="store_true", help="accepted; a round is always single")
    idx.add_argument("--role", action="append", default=[], metavar="ID",
                     help="index this role's sessions (repeatable; the scope is the union)")
    idx.add_argument("--only", action="append", default=[], metavar="ULID",
                     help="index just this session (repeatable)")
    idx.add_argument("--all", action="store_true", help="index the whole library")
    idx.add_argument("--dry-run", action="store_true", help="list what the scope covers; show and write nothing")
    sub.add_parser("status", help="show index health")
    find = sub.add_parser("find", help="search the index, then walk the graph")
    find.add_argument("query")
    find.add_argument("--scope", choices=("role", "all"), default="all")
    find.add_argument("--role", help="full role id (with --scope role)")
    find.add_argument("--from", dest="from_ulid", metavar="ULID", help="walk from this session too")
    find.add_argument("--hops", type=int, default=retrieve.DEFAULT_HOPS)
    find.add_argument("--limit", type=int, default=retrieve.DEFAULT_LIMIT)
    find.add_argument("--max-tokens", type=int, default=retrieve.DEFAULT_MAX_TOKENS)
    find.add_argument("--json", action="store_true")
    nb = sub.add_parser("neighbors", help="the sessions one edge away from a session")
    nb.add_argument("ulid")
    nb.add_argument("--kinds", default=",".join(retrieve.EDGE_KINDS), help="comma-separated edge kinds")
    nb.add_argument("--json", action="store_true")
    return p


def _query(args, st: store.Store, *, clock: Callable[[], float] = time.time) -> int:
    """`find` / `neighbors`: exit 0 with results (an empty list is an answer), 2 for a bad
    argument, 3 when the memory layer cannot answer. Only stdout of an answered query is data."""
    try:
        now = clock()
        finder = retrieve.FtsGraph(st, clock=lambda: now)
        if args.cmd == "find":
            found = finder.find(retrieve.Query(args.query, args.scope, args.role, args.from_ulid,
                                               args.hops, args.limit, args.max_tokens))
        else:
            found = finder.neighbors(args.ulid, [k for k in args.kinds.split(",") if k])
    except retrieve.QueryError as exc:
        print(f"memrecall: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except retrieve.ScopeExcluded as exc:
        print(f"memrecall: {exc}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    except store.StateDirError as exc:
        print(f"memrecall: memory layer unavailable (this is not an empty result): {exc}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    if found.from_missing:
        print(f"memrecall: from-not-indexed {found.from_missing} (the index may lag)", file=sys.stderr)
    sys.stdout.write(retrieve.render_json(found) if args.json else retrieve.render_text(found, what="鄰居" if args.cmd == "neighbors" else "結果"))
    return EXIT_OK


def _index_scope(args) -> scope_mod.Scope | None:
    """The scope of an `index` run: the command line, or else MEMRECALL_INDEX_SCOPE (not read at
    all once a flag is given); None when neither names one."""
    if args.role or args.only or args.all:
        return scope_mod.from_args(args.role, args.only, args.all)
    return scope_mod.from_env(os.environ.get("MEMRECALL_INDEX_SCOPE"))


def _print_unlisted(roles: Sequence[str], only: Sequence[str]) -> None:
    for role in roles:
        print(f"memrecall: role-not-in-listing {role}", file=sys.stderr)
    for ulid in only:
        print(f"memrecall: only-not-listed {ulid}", file=sys.stderr)


def _dry_run(scope: scope_mod.Scope) -> int:
    """List what the scope covers from one listing (#833 2.5): no lock, no index file, no `show`."""
    try:
        agora = AgoraCli()
        covered, roles, only = indexer.dry_run_scope(agora, scope)
    except Unavailable as exc:
        print(f"memrecall: agora unavailable: {exc}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    except scope_mod.ScopeError as exc:
        print(f"memrecall: {exc}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    _print_unlisted(roles, only)
    print("\n".join([f"in_scope: {len(covered)}", *covered]))
    return EXIT_OK


def _collect_status(snapshot: status.IndexSnapshot, *, budget_s: float = status.STATUS_BUDGET_S) -> status.StatusReport:
    now = time.time()
    deadline = time.monotonic() + budget_s
    rows = None
    agora = None
    try:
        agora = AgoraCli()
        remaining = deadline - time.monotonic()
        if remaining > 0:
            rows = agora.list_sessions(fingerprint=False, timeout=remaining)
    except Unavailable:
        pass
    plan = status.plan(snapshot, rows, now=now, retention_s=indexer.RETENTION_S)
    verified = {}
    for ulid, agora_id in plan.to_verify:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            _, body = agora.show_session(agora_id, timeout=remaining)
            verified[ulid] = indexer.body_sha256(body)
        except Unavailable:
            verified[ulid] = None
    return status.evaluate(snapshot, plan, verified=verified, now=now)


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0) if exc.code in (0, None) else EXIT_USAGE
    if args.cmd == "index":
        try:
            max_show = indexer.show_limit()
        except ValueError as exc:
            print(f"memrecall: {exc}", file=sys.stderr)
            return EXIT_USAGE
        try:
            scope = _index_scope(args)
        except scope_mod.ScopeArgError as exc:
            print(f"memrecall: {exc}", file=sys.stderr)
            return EXIT_USAGE
        if scope is None:
            print("memrecall: index needs a scope: --role <id> / --only <ULID> "
                  "(or --all for the whole library)", file=sys.stderr)
            return EXIT_USAGE
        if args.dry_run:
            return _dry_run(scope)
    lock = None
    try:
        state_dir = store.resolve_state_dir()
        if args.cmd == "index":
            lock = store.IndexLock(state_dir)
            if not lock.acquire(wait_s=LOCK_WAIT_S):      # nothing is opened, listed or written (C-28)
                print("memrecall: another index run is in progress; this one does nothing", file=sys.stderr)
                return EXIT_OK
            lock.mark_open()
        st = store.Store(state_dir, create=args.cmd == "index", readonly=args.cmd != "index",
                         scope=(scope.canonical(), scope.rule()) if args.cmd == "index" else None)
    except store.StateDirError as exc:
        if lock:
            lock.release()
        message = str(exc)
        if args.cmd == "status" and message.startswith("no index yet"):
            message = "沒有索引: " + message
        print(f"memrecall: {message}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    try:
        if args.cmd in ("find", "neighbors"):
            return _query(args, st)
        if args.cmd == "index":
            try:
                agora = AgoraCli()
            except Unavailable as exc:
                print(f"memrecall: agora unavailable: {exc}", file=sys.stderr)
                return EXIT_UNAVAILABLE
            try:
                res = indexer.run_index(st, agora, scope=scope, max_show=max_show)
            except scope_mod.ScopeError as exc:
                print(f"memrecall: {exc}", file=sys.stderr)
                return EXIT_UNAVAILABLE
            except store.StateDirError as exc:   # e.g. the rebuilt file could not be swapped in (C-26)
                print(f"memrecall: memory layer unavailable (old index left as it was): {exc}", file=sys.stderr)
                return EXIT_UNAVAILABLE
            try:
                lock.mark_done()
            except store.StateDirError as exc:
                print(f"memrecall: memory layer unavailable: {exc}", file=sys.stderr)
                return EXIT_UNAVAILABLE
            if not res.listed:
                print(f"memrecall: agora unavailable: {res.error}", file=sys.stderr)
                return EXIT_UNAVAILABLE
            _print_unlisted(res.roles_unlisted, res.only_unlisted)
            print(f"fetched: {res.fetched}\nunindexed: {len(res.unindexed)}\n"
                  f"deferred: {res.deferred}\nblocked: {len(res.blocked)}\ndeleted: {len(res.deleted)}")
            if not scope.whole:
                print(f"in_scope: {res.in_scope}\ndescoped: {res.descoped}")
            return EXIT_OK
        try:
            open_before = store.IndexLock.unfinished(state_dir)
            with st.read_txn():
                counts = st.counts()
                last_at, last_ok = st.get_meta("last_run_at"), st.get_meta("last_run_ok")
                index_scope, index_rule = st.index_scope()
                nodes, bridges = {}, {}
                for ulid in st.all_ulids():
                    node = st.node(ulid)
                    nodes[ulid] = status.NodeState(node["state"], node["body_sha256"], node["updated_at"])
                    if node["state"] == "deleted":
                        bridges[ulid] = status.DeletedBridge(node["deleted_at"], node["created_at"],
                            frozenset(st.roles_of(ulid)), tuple(st.derive_edges_of(ulid)))
            open_after = store.IndexLock.unfinished(state_dir)
            if open_before or open_after:
                last_ok = "open"
            snapshot = status.IndexSnapshot(counts, last_at, last_ok, index_scope, index_rule,
                                            nodes, bridges)
        except sqlite3.Error as exc:
            print(f"memrecall: index unusable: {type(exc).__name__}: rerun memrecall index", file=sys.stderr)
            return EXIT_UNAVAILABLE
        report = _collect_status(snapshot)
        blocked = retrieve.blocked_line(counts["blocked"], index_scope != "all") if counts["blocked"] else None
        sys.stdout.write(status.render(report, snapshot, blocked_line=blocked))
        return EXIT_OK
    finally:
        st.close()
        if lock:
            lock.release()
