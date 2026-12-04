"""Declare the current identity ready for local inbox delivery."""
import os
import sys
from aicomm import exit_codes, protocol, spool

def run() -> int:
    identity = os.environ.get("ANGAREION_IDENTITY", "")
    if not protocol.is_valid_address(identity):
        sys.stderr.write("aicomm ready: ANGAREION_IDENTITY 缺少或不合法\n")
        return exit_codes.EXIT_USAGE
    root = spool.spool_root()
    if root is None:
        sys.stderr.write("aicomm ready: spool 路徑不可用\n")
        return exit_codes.EXIT_BACKEND
    try:
        spool.ensure_reader(root, identity)
    except (spool.SpoolError, OSError) as exc:
        sys.stderr.write(f"aicomm ready: {exc}\n")
        return exit_codes.EXIT_BACKEND
    return exit_codes.EXIT_OK
