"""One indexing round: agora listing -> nodes, chunks and FTS rows (design 3.3, 3.5).

Read-only towards agora and one-way: nothing is ever written back. A failure on
one session marks it unindexed (C-D2) and the round goes on; a failed listing
changes nothing (C-D3).
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from typing import Callable, Sequence

from memrecall.agora_cli import AgoraCli, CredScan, ShowFailed, Unavailable, ulid_of
from memrecall.store import DEFERRED_NOTE, Store

RETENTION_S = 30 * 24 * 3600          # deleted nodes stay this long (Drive trash)
CHUNK_CHARS = 800
_NO_NODE = {"role": None}     # stand-in for a node never stored (its role was never scanned)


@dataclass
class IndexResult:
    listed: bool
    error: str | None = None
    fetched: int = 0
    deferred: int = 0
    unindexed: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    purged: list[str] = field(default_factory=list)


def show_limit() -> int:
    value = os.environ.get("MEMRECALL_MAX_SHOW_PER_RUN", "20")
    if not value.isascii() or not value.isdecimal() or int(value) <= 0:
        raise ValueError("MEMRECALL_MAX_SHOW_PER_RUN must be a positive integer")
    return int(value)


def body_sha256(body: str) -> str:
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def chunk_text(body: str, limit: int = CHUNK_CHARS) -> list[str]:
    """Greedy line packing; a line longer than `limit` is cut."""
    chunks: list[str] = []
    cur = ""
    for line in body.splitlines():
        while len(line) > limit:
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if cur and len(cur) + 1 + len(line) > limit:
            chunks.append(cur)
            cur = ""
        cur = f"{cur}\n{line}" if cur else line
    if cur:
        chunks.append(cur)
    return [c for c in chunks if c.strip()]


def role_of(tags: Sequence[str]) -> str | None:
    roles = sorted(t[len("role:"):] for t in tags if isinstance(t, str) and t.startswith("role:"))
    return roles[0] if roles else None


def _blocked_note(hits: dict[str, int]) -> str:
    return ",".join(f"{n}={c}" for n, c in sorted(hits.items()))


def run_index(store: Store, cli: AgoraCli, *, now: Callable[[], float] = time.time,
              credscan: CredScan | None = None, max_show: int | None = None) -> IndexResult:
    max_show = show_limit() if max_show is None else max_show
    try:
        credscan = credscan or CredScan(store.state_dir / "scratch")
        rows = cli.list_sessions()
    except Unavailable as exc:
        store.set_meta("last_run_at", str(int(now())))
        store.set_meta("last_run_ok", "0")
        return IndexResult(listed=False, error=str(exc))

    result = IndexResult(listed=True)
    t = int(now())
    by_ulid = {ulid_of(r["id"]): r for r in rows}

    # Deletion marks (C-D3): only from a listing that was read whole.
    for ulid in sorted(store.all_ulids()):
        node = store.node(ulid)
        row = by_ulid.get(ulid)
        gone = row is None or row.get("missing_in_cloud") is True
        if gone and node["state"] != "deleted":
            store.upsert_node(ulid, state="deleted", deleted_at=t)
            result.deleted.append(ulid)
        if gone and node["state"] == "deleted" and t - (node["deleted_at"] or t) >= RETENTION_S:
            store.hard_delete(ulid)
            result.purged.append(ulid)

    rnd = int(store.get_meta("round") or 0) + 1
    store.set_meta("round", str(rnd))
    chosen = _choose_fetches(store, by_ulid, max_show, rnd)
    for ulid, row in by_ulid.items():
        if row.get("missing_in_cloud") is True:
            continue
        node = store.node(ulid)
        tags = row.get("tags") if isinstance(row.get("tags"), list) else []
        if _needs_show(node, row, role_of(tags)):
            if ulid not in chosen:
                if not _is_failed(node):      # a failed row keeps its own note and waits its turn
                    store.upsert_node(ulid, state="unindexed", note=DEFERRED_NOTE)
                    result.deferred += 1
                result.unindexed.append(ulid)
                continue
            store.upsert_node(ulid, last_try_round=rnd)
        _index_one(store, cli, credscan, ulid, row, t, result)

    store.set_meta("last_run_at", str(t))
    store.set_meta("last_run_ok", "1")
    return result


def _is_failed(node) -> bool:
    """Unindexed for a reason of its own (show failed, created_at missing, credscan down, ...),
    as opposed to merely deferred by the budget."""
    return node is not None and node["state"] == "unindexed" and node["note"] != DEFERRED_NOTE


def _choose_fetches(store: Store, by_ulid: dict, max_show: int, rnd: int) -> set[str]:
    """Which rows may call `show` this round: at most `max_show` of them (C-22).

    Healthy candidates come first: rows already indexed (updates) before the rest (first sight),
    in listing order. Rows that failed before are tried last, least-recently-tried first
    (`last_try_round`), so a pile of permanently failing rows can neither starve the healthy
    ones nor stay untried: with max_show >= 2 one slot per round is kept for the failed rotation;
    with max_show == 1 the slot goes to it on every other round. Leftover slots flow to either side.
    """
    healthy, failed = [], []
    for ulid, row in by_ulid.items():
        if row.get("missing_in_cloud") is True:
            continue
        node = store.node(ulid)
        tags = row.get("tags") if isinstance(row.get("tags"), list) else []
        if not _needs_show(node, row, role_of(tags)):
            continue
        (failed if _is_failed(node) else healthy).append((ulid, node))
    healthy.sort(key=lambda p: not (p[1] and p[1]["indexed_at"] is not None))   # stable
    failed.sort(key=lambda p: p[1]["last_try_round"] or 0)                      # stable
    reserve = 1 if failed and (max_show >= 2 or rnd % 2 == 0) else 0
    h_take = min(len(healthy), max_show - reserve)
    f_take = min(len(failed), max_show - h_take)
    picked = healthy[:h_take] + failed[:f_take]
    return {u for u, _ in picked}


def _needs_show(node, row: dict, role: str | None) -> bool:
    # a row in the outbox is stored with no list_fp and no updated_at (its fingerprint may be
    # newer than the mirror, C-20), so neither key matches and it is fetched until it leaves
    if node is None or node["state"] in ("deleted", "unindexed"):
        return True
    fp = row.get("content_fingerprint")
    if fp is not None:
        if fp != node["list_fp"]:
            return True
    elif row.get("updated_at") != node["updated_at"]:
        return True
    return role is not None and not node["created_at"]     # C-21


def _meta_text(tags: Sequence, relation) -> str:
    return "\n".join([t for t in tags if isinstance(t, str)] + ([relation] if isinstance(relation, str) else []))


def _blocked_meta(role: str | None) -> dict:
    """What a blocked node keeps of its attributes: no title, tags or relation; only `role`."""
    return {"title": None, "tags": "[]", "relation": None, "role": role}


def _blocked_role(credscan, node, role) -> str | None:
    """A blocked node keeps `role` (the E2 key, C-24) only if the role value scans clean on its
    own; an unchanged one was scanned before it was stored. Scanner failure drops it."""
    if role is None or role == node["role"]:
        return role
    try:
        return None if credscan.scan(f"role:{role}") else role
    except Unavailable:
        return None


def _gate_meta(store, credscan, ulid, node, title, tags, relation, role, result) -> dict:
    """Fields to merge into the write of a node whose body is already indexed (C-D5).

    Title, tags and relation reach `nodes` only after a scan: a blocked node never stores them
    (it is released by a body change only, not by a clean title or tags); the ones that changed
    are scanned together, unchanged ones were scanned when they were stored. A hit blocks the
    node (chunks dropped), a scanner failure fails closed (unindexed, nothing new stored).
    """
    if node["block_reason"] is not None:
        return _blocked_meta(_blocked_role(credscan, node, role))
    tags_json = json.dumps(tags)
    changed = []
    if title and title != node["title"]:
        changed.append(title)
    if tags_json != node["tags"] or relation != node["relation"]:
        changed.append(_meta_text(tags, relation))
    ok = dict(title=title, tags=tags_json, relation=relation, role=role)
    if not changed:
        return ok
    try:
        hits = credscan.scan("\n".join(changed))
    except Unavailable:
        result.unindexed.append(ulid)
        return {"state": "unindexed", "note": "credscan_failed"}
    if not hits:
        return ok
    store.drop_chunks(ulid)
    result.blocked.append(ulid)
    return {"state": "active", "note": None, "block_reason": _blocked_note(hits),
            **_blocked_meta(_blocked_role(credscan, node, role))}


def _index_one(store, cli, credscan, ulid, row, t, result) -> None:
    tags = row.get("tags") if isinstance(row.get("tags"), list) else []
    role = role_of(tags)
    relation = row.get("relation")
    node = store.node(ulid)
    title = row.get("title")
    # no title, tags or relation are written until they have passed the gate (C-D5)
    if not _needs_show(node, row, role):
        # tags or title moved without a content change: no re-chunk
        store.upsert_node(ulid, **_gate_meta(store, credscan, ulid, node, title, tags, relation,
                                             role, result))
        return

    try:
        header, body = cli.show_session(row["id"])
    except ShowFailed:
        store.upsert_node(ulid, state="unindexed", note="show_failed")
        result.unindexed.append(ulid)
        return
    result.fetched += 1

    agora = header.get("agora") if isinstance(header.get("agora"), dict) else {}
    created = agora.get("created_at")
    created = str(created) if created is not None else None
    if role is not None and not created:
        store.upsert_node(ulid, state="unindexed", note="created_at_missing")
        result.unindexed.append(ulid)
        return
    fields = dict(updated_at=None if row.get("in_outbox") else row.get("updated_at"),
                  list_fp=None if row.get("in_outbox") else row.get("content_fingerprint"),
                  indexed_at=t, deleted_at=None)
    if role is not None:
        fields["created_at"] = created

    sha = body_sha256(body)
    same = (node is not None and node["body_sha256"] == sha
            and (node["state"] in ("active", "deleted")
                 or (node["state"] == "unindexed" and node["note"] == DEFERRED_NOTE)))
    if same:
        store.upsert_node(ulid, **{**fields, "state": "active", "note": None,
                                   **_gate_meta(store, credscan, ulid, node, title, tags,
                                                relation, role, result)})
        return

    try:
        hits = credscan.scan(f"{title or ''}\n{_meta_text(tags, relation)}\n{body}")
    except Unavailable:
        store.upsert_node(ulid, state="unindexed", note="credscan_failed")
        result.unindexed.append(ulid)
        return
    if hits:
        store.drop_chunks(ulid)
        store.upsert_node(ulid, state="active", note=None, body_sha256=sha,
                          block_reason=_blocked_note(hits),
                          **_blocked_meta(_blocked_role(credscan, node or _NO_NODE, role)), **fields)
        result.blocked.append(ulid)
        return
    store.db.execute("BEGIN")
    try:
        store.replace_chunks(ulid, chunk_text(body))
        store.upsert_node(ulid, state="active", note=None, body_sha256=sha, block_reason=None,
                          title=title, tags=json.dumps(tags), relation=relation, role=role, **fields)
        store.db.execute("COMMIT")
    except Exception:
        store.db.execute("ROLLBACK")
        store.upsert_node(ulid, state="unindexed", note="write_failed")
        result.unindexed.append(ulid)
