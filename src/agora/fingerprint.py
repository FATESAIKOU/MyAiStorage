"""Stable content fingerprint (#683) and read-only capability probing (C-0)."""

from __future__ import annotations

import hashlib

from agora import backoff
from agora import deadline
from agora import header as h
from agora import lease
from agora import outbox_errors
from agora import outbox_status
from agora import publish_results
from agora import store
from agora.errors import InputError

SUPPORTED_AGENTS = frozenset({"claude", "opencode", "agy", "codex"})

CAPABILITIES_PAYLOAD = {
    "schema_version": 1,
    "capabilities": {
        "version": 22,                      # #1050 show_read_source_line; #828 import flags; #918 silent-type set rev below (19: #874 push --all; 18: #744 PR-D outbox status; 17: C1d backoff_env gains the upload yield; 16: C1c rate_limited_exit_code; 15: PR-C0 backoff_*; 14: #826 import --session write-back; 13: #826 PR-H lease_host_env; 12: #792 push machine-readable stderr)
        "lease_v1": "best_effort",
        "pre_write_check": True,
        "min_ttl": 600,
        "max_ttl": 3600,
        "fingerprint_stable": True,
        "fingerprint_reading_rev": 3,        # #918: 1 = #779's `_SILENT_TYPES`; 2 = +6 bookkeeping types; 3 (#948) = +2 `api-request*`, and an unknown type without a message is silent. Absent = older. Which set *this* agora reads, not which wrote the body
        "live_fork_no_spawn": True,
        "set_tags_atomic_cas": True,
        "lease_owner_env": True,                    # #728
        "lease_owner_env_name": lease.OWNER_ENV,
        "lease_host_env": True,                      # #826 PR-H
        "lease_host_env_name": lease.HOST_ENV,
        "publish_results_jsonl": True,
        "publish_results_file": publish_results.RESULTS_FILE,
        "push_deadline_env": deadline.PUSH_ENV,
        "rclone_call_timeout_env": store.RCLONE_CALL_TIMEOUT_ENV,
        "remote_deadline_env": deadline.REMOTE_ENV,                       # #744 PR-B C-18
        "writeback_sync_deadline_env": deadline.WRITEBACK_SYNC_ENV,
        "push_machine_readable_failures": True,                         # #792
        "backoff_state_file": backoff.STATE_FILE,                       # #744 PR-C0 C-39, relative to the state directory
        "backoff_scope": "per-state-dir",                               # no promise about other processes' or machines' requests
        "backoff_env": [backoff.BASE_ENV, backoff.CAP_ENV, backoff.YIELD_ENV, backoff.RETRIES_ENV, backoff.LOW_LEVEL_RETRIES_ENV],
        "outbox_status_json_version": outbox_status.JSON_VERSION,       # #744 PR-D C-51: the `v` of `agora outbox status --json`
        "outbox_errors_file": outbox_errors.FILE,                       # relative to the state directory
    },
    "cli": {
        "fork_command": True,
        "show_fingerprint_flag": True,
        "search_fingerprint_flag": True,
        "edit_expect_flags": True,
        "cas_conflict_exit_code": 6,
        "show_local_only_flag": True,       # #744
        "show_fingerprint_local_only_flag": True,   # #744 PR-A2
        "show_remote_flag": True,           # #744 PR-B
        "import_require_own_publish_flag": True,
        "import_exclude_session_flag": True,
        "import_session_flag": True,        # #826 import --session
        "deadline_exit_code": 11,
        "rate_limited_exit_code": 12,       # #744 C1c: C-39, `exit_codes.EXIT_RATE_LIMITED`
        "remote_offline_exit_code": 13,
        "remote_miss_exit_code": 14,
        "outbox_status_command": True,      # #744 PR-D C-51: `agora outbox status [--json]`
        "push_all_flag": True,              # #874: `agora push session --all`
        "show_read_source_line": True,      # #1050: `agora show session` prints `agora-read-source` on stderr
    },
}


def capabilities_payload() -> dict:
    """Return a fresh copy of the declarative capabilities descriptor."""
    return {
        "schema_version": CAPABILITIES_PAYLOAD["schema_version"],
        "capabilities": {k: list(v) if isinstance(v, list) else v
                         for k, v in CAPABILITIES_PAYLOAD["capabilities"].items()},
        "cli": dict(CAPABILITIES_PAYLOAD["cli"]),
    }


def is_supported_header(header: dict) -> bool:
    """Return True iff the session header is v2 and from a supported agent or merge."""
    agora = h.agora_of(header)
    if agora.get("header") != h.HEADER_VERSION:
        return False
    if agora.get("relation") == "merge":
        return True
    source = agora.get("source")
    agent = source.get("agent") if isinstance(source, dict) else None
    return agent in SUPPORTED_AGENTS


def content_fingerprint(header: dict, body: str) -> str | None:
    """Return sha256:<hex> of UTF-8 body for supported headers, or None (fail-closed)."""
    if not is_supported_header(header):
        return None
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def read_session_document(paths: store.Paths, ulid: str) -> tuple[dict, str]:
    """Read (header, body) from outbox or mirror session.md preserving raw line endings."""
    last_err: FileNotFoundError | None = None
    for path in (paths.outbox / ulid / "session.md", paths.mirror / ulid / "session.md"):
        try:
            raw_bytes = path.read_bytes()
        except FileNotFoundError as e:
            last_err = e
            continue
        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as e:
            raise store.StoreError(f"agora:{ulid} 的 session.md 編碼損壞：{e}") from None
        return h.split_document(text)
    raise store.StoreError(f"找不到 agora:{ulid} 的 session.md") from last_err


def session_fingerprint(paths: store.Paths, ulid: str) -> str:
    """Compute fingerprint for `agora show session <id> --fingerprint`."""
    hdr, body = read_session_document(paths, ulid)
    fp = content_fingerprint(hdr, body)
    if fp is None:
        raise InputError(f"agora:{ulid} 的來源或標頭版本不支援計算指紋")
    return fp


def row_fingerprint(paths: store.Paths, ulid: str, hdr: dict) -> str | None:
    """Compute content_fingerprint for one `search --json --fingerprint` row (fail-closed)."""
    if not is_supported_header(hdr):
        return None
    try:
        doc_hdr, body = read_session_document(paths, ulid)
    except (store.StoreError, h.HeaderError):
        return None
    return content_fingerprint(doc_hdr, body)
