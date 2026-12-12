"""memrecall command line: `find`, `neighbors`, `index`, `status`, `--version`."""

from __future__ import annotations

import argparse
import sys
from typing import Sequence

from memrecall import __version__
from memrecall import indexer, retrieve, store
from memrecall.agora_cli import AgoraCli, Unavailable

EXIT_OK, EXIT_USAGE, EXIT_UNAVAILABLE = 0, 2, 3


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="memrecall")
    p.add_argument("--version", action="version", version=f"memrecall {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    idx = sub.add_parser("index", help="run one indexing round")
    idx.add_argument("--once", action="store_true", help="accepted; a round is always single")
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


def _query(args, st: store.Store) -> int:
    """`find` / `neighbors`: exit 0 with results (an empty list is an answer), 2 for a bad
    argument, 3 when the memory layer cannot answer. Only stdout of an answered query is data."""
    try:
        finder = retrieve.FtsGraph(st)
        if args.cmd == "find":
            found = finder.find(retrieve.Query(args.query, args.scope, args.role, args.from_ulid,
                                               args.hops, args.limit, args.max_tokens))
        else:
            found = finder.neighbors(args.ulid, [k for k in args.kinds.split(",") if k])
    except retrieve.QueryError as exc:
        print(f"memrecall: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except store.StateDirError as exc:
        print(f"memrecall: memory layer unavailable (this is not an empty result): {exc}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    if found.from_missing:
        print(f"memrecall: from-not-indexed {found.from_missing} (the index may lag)", file=sys.stderr)
    sys.stdout.write(retrieve.render_json(found) if args.json else retrieve.render_text(found, what="鄰居" if args.cmd == "neighbors" else "結果"))
    return EXIT_OK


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
        state_dir = store.resolve_state_dir()
        st = store.Store(state_dir, create=args.cmd == "index", readonly=args.cmd in ("find", "neighbors"))
    except store.StateDirError as exc:
        print(f"memrecall: {exc}", file=sys.stderr)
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
            res = indexer.run_index(st, agora, max_show=max_show)
            if not res.listed:
                print(f"memrecall: agora unavailable: {res.error}", file=sys.stderr)
                return EXIT_UNAVAILABLE
            print(f"fetched: {res.fetched}\nunindexed: {len(res.unindexed)}\n"
                  f"deferred: {res.deferred}\nblocked: {len(res.blocked)}\ndeleted: {len(res.deleted)}")
            return EXIT_OK
        c = st.counts()
        incomplete = c["unindexed"] > 0
        print(f"{store.INDEX_INCOMPLETE if incomplete else store.INDEX_COMPLETE}\n"
              f"nodes: {c['nodes']}\nunindexed_count: {c['unindexed']}\n"
              f"blocked_count: {c['blocked']}\ndeleted_count: {c['deleted']}\n"
              f"last_run_at: {st.get_meta('last_run_at') or 'never'}\n"
              f"last_run_ok: {st.get_meta('last_run_ok') or 'never'}")
        return EXIT_OK
    finally:
        st.close()
