"""memrecall command line: `index`, `status`, `--version` (find/neighbors come later)."""

from __future__ import annotations

import argparse
import sys
from typing import Sequence

from memrecall import __version__
from memrecall import indexer, store
from memrecall.agora_cli import AgoraCli, Unavailable

EXIT_OK, EXIT_USAGE, EXIT_UNAVAILABLE = 0, 2, 3


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="memrecall")
    p.add_argument("--version", action="version", version=f"memrecall {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    idx = sub.add_parser("index", help="run one indexing round")
    idx.add_argument("--once", action="store_true", help="accepted; a round is always single")
    sub.add_parser("status", help="show index health")
    return p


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
        st = store.Store(state_dir, create=args.cmd == "index")
    except store.StateDirError as exc:
        print(f"memrecall: {exc}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    try:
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
