"""CLI for the independent lease protocol (C-8): JSON on stdout, 7/8 on stderr."""
from __future__ import annotations

import argparse
import contextlib
import json
import sys

from agora import deadline as dl
from agora import lease, remote_exit, store
from agora.errors import InputError


def _row(ulid: str, code: str) -> dict:
    """The JSON row for a failed change; inspect already has a complete row."""
    return {"session_id": "agora:" + ulid, "state": "unknown", "code": code}


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="agora lease")
    subs = parser.add_subparsers(dest="action", required=True)
    for action in ("inspect", "acquire", "renew", "release"):
        sub = subs.add_parser(action)
        group = sub.add_mutually_exclusive_group(required=True)
        group.add_argument("--session")
        if action == "inspect":
            group.add_argument("--sessions", nargs="+")
        if action in ("acquire", "renew"):
            sub.add_argument("--ttl", type=int, default=lease.TTL_MIN)
        sub.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    remote_exit.reset()                          # C-73: one command per call, whatever ran before it in this process
    values = [args.session] if args.session else args.sessions
    ttl = getattr(args, "ttl", lease.TTL_MIN)
    reading = contextlib.ExitStack()           # C-36: an inspect is a read, and says so for as long as it runs
    try:
        ids = list(dict.fromkeys(lease.session_id(value) for value in values))
        if not lease.TTL_MIN <= ttl <= lease.TTL_MAX:
            raise ValueError("invalid ttl")
        paths = store.Paths.from_env()
        # #744 C-17: only the read-only look is bounded; the lease changes keep their own protocol timing.
        budget = dl.from_env(dl.REMOTE_ENV, dl.REMOTE_DEFAULT) if args.action == "inspect" else None
        service = lease.Leases(store.Drive(paths, deadline=budget, bypass_backoff=True))   # #744 C-58: leases outlive a window
        if args.action == "inspect":
            reading.enter_context(store.backoff_for(paths).read_intent())
        rows = []
        code = 0
        for ulid in ids:
            if args.action == "inspect":
                try:
                    row = service.inspect(ulid)
                except store.RateLimited:                # C-74: `agora lease` still says 8, never 12
                    row = lease.unknown_row(ulid, store.now())
                failure = "unverified" if row["state"] == "unknown" else None
            else:
                try:
                    row = service.change(args.action, ulid, ttl)
                    if args.action == "acquire":
                        lease.mark_seen(paths, ulid)     # C-7: this machine has seen the lease
                    failure = None
                except lease.LeaseError as e:
                    row, failure = _row(ulid, e.code), e.code
                except store.RateLimited:                # C-74: `change`'s first `inspect` is outside its own try
                    row, failure = _row(ulid, "unverified"), "unverified"
                except OSError:                          # the mark would not persist: 8 (C-7)
                    row, failure = _row(ulid, "unverified"), "unverified"
            if failure:
                rows.append({**row, "code": failure} if args.action == "inspect" else row)
                code = 8 if failure == "unverified" else max(code, 7)
                prefix = "unverified" if failure == "unverified" else "conflict"
                print(f"agora-lease-{prefix} agora:{ulid}", file=sys.stderr)
            else:
                rows.append(row)
        result = rows if args.action == "inspect" and len(ids) > 1 else rows[0]
        # JSON either way (C-8 asks for it under --json; without it a dict repr is neither
        # human- nor machine-readable). `--json` stays accepted so existing callers still parse.
        print(json.dumps(result, ensure_ascii=False))
        return code
    except InputError as e:                    # a bad deadline setting: before any Drive call
        print(f"[agora] {e}", file=sys.stderr)
        return 1
    except store.DeadlineExceeded as e:
        code = remote_exit.emit(e, "lease", f"agora:{ids[0]}" if len(ids) == 1 else None)
        print("[agora] 租約的遠端查看超過期限，沒有結果", file=sys.stderr)
        return code
    except (ValueError, store.StoreError, OSError) as e:
        print(str(e), file=sys.stderr)
        return 2
    finally:
        reading.close()
