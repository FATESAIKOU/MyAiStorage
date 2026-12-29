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

from memrecall import graph, scope as scope_mod
from memrecall.agora_cli import AgoraCli, CredScan, ShowFailed, Unavailable, ulid_of
from memrecall.store import DEFERRED_NOTE, Store

RETENTION_S = 30 * 24 * 3600          # deleted nodes stay this long (Drive trash)
CHUNK_CHARS = 800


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
    in_scope: int = 0                                   # #833: rows the scope covers
    descoped: int = 0                                   # #833: nodes dropped because they left it
    roles_unlisted: list[str] = field(default_factory=list)
    only_unlisted: list[str] = field(default_factory=list)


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


def _blocked_note(hits: dict[str, int]) -> str:
    return ",".join(f"{n}={c}" for n, c in sorted(hits.items()))


def _listed_graph(by_ulid: dict, scope: scope_mod.Scope) -> tuple[dict[str, graph.NodeInfo], list[graph.Edge]]:
    """The listing as plain graph data (#833 3.1): every row that is not `missing_in_cloud`, with its
    roles and its E1 edges from the row's `parents`. A scope with `role:` items needs `parents` on
    every such row: this is checked before anything is written."""
    nodes: dict[str, graph.NodeInfo] = {}
    e1: list[graph.Edge] = []
    for ulid, row in by_ulid.items():
        if row.get("missing_in_cloud") is True:
            continue
        parents = row.get("parents")
        if scope.roles and not isinstance(parents, list):
            raise scope_mod.ScopeError("agora listing has no parents; a scoped index needs a newer agora")
        tags = row.get("tags") if isinstance(row.get("tags"), list) else []
        created = row.get("created_at")
        nodes[ulid] = graph.NodeInfo(frozenset(graph.roles_of(tags)), str(created) if created else None)
        e1 += graph.derive_e1(ulid, parents)
    return nodes, e1


def _unlisted(scope: scope_mod.Scope, nodes: dict[str, graph.NodeInfo]) -> tuple[list[str], list[str]]:
    """The `--role` ids no listed row carries, and the `--only` ULIDs that are not listed."""
    carried = {r for n in nodes.values() for r in n.roles}
    return sorted(scope.roles - carried), sorted(u for u in scope.only if u not in nodes)


def dry_run_scope(cli: AgoraCli, scope: scope_mod.Scope) -> tuple[list[str], list[str], list[str]]:
    """(the ULIDs the scope covers, unlisted roles, unlisted ULIDs) from one listing; nothing is
    shown, opened or written. Soft-deleted bridges are not known without the index (#833 2.5)."""
    by_ulid = {ulid_of(r["id"]): r for r in cli.list_sessions()}
    nodes, e1 = _listed_graph(by_ulid, scope)
    roles_unlisted, only_unlisted = _unlisted(scope, nodes)
    return sorted(scope_mod.members(nodes, e1, scope)), roles_unlisted, only_unlisted


def _members(store: Store, nodes: dict[str, graph.NodeInfo], e1: list[graph.Edge], t: int,
             scope: scope_mod.Scope) -> set[str]:
    """The scope over the listing plus nodes absent from `nodes` that still bridge: ones that
    just left the listing this round (not yet marked deleted) and soft-deleted ones inside their
    retention; callers keep the listed ones."""
    nodes, e1 = dict(nodes), list(e1)
    for ulid in sorted(store.all_ulids() - nodes.keys()):
        node = store.node(ulid)
        if node["state"] == "deleted" and t - (node["deleted_at"] or t) >= RETENTION_S:
            continue
        nodes[ulid] = graph.NodeInfo(frozenset(store.roles_of(ulid)), node["created_at"])
        e1 += [graph.Edge(ulid, dst, graph.DERIVE, ev) for dst, ev in store.derive_edges_of(ulid)]
    return scope_mod.members(nodes, e1, scope)


def run_index(store: Store, cli: AgoraCli, *, scope: scope_mod.Scope, now: Callable[[], float] = time.time,
              credscan: CredScan | None = None, max_show: int | None = None) -> IndexResult:
    max_show = show_limit() if max_show is None else max_show
    try:
        credscan = credscan or CredScan(store.state_dir / "scratch")
        rows = cli.list_sessions() if scope.whole else cli.list_sessions(fingerprint=False)
    except Unavailable as exc:
        store.set_meta("last_run_at", str(int(now())))
        store.set_meta("last_run_ok", "0")
        return IndexResult(listed=False, error=str(exc))

    result = IndexResult(listed=True)
    t = int(now())
    by_ulid = {ulid_of(r["id"]): r for r in rows}
    nodes, e1 = _listed_graph(by_ulid, scope)       # may raise ScopeError: nothing is written yet
    result.roles_unlisted, result.only_unlisted = _unlisted(scope, nodes)

    # What the scope covers (#833): computed before any writes so a Step 2 failure leaves the index intact.
    covered = _members(store, nodes, e1, t, scope)
    listed = covered & nodes.keys()
    result.in_scope = len(listed)

    # #1045 4.1b: scoped runs fetch fingerprints only for in-scope rows that are not in outbox/missing.
    fp_map: dict[str, str | None] | None = None
    need_fp: list[str] = []
    if not scope.whole:
        need_fp = [
            u for u in listed
            if by_ulid[u].get("missing_in_cloud") is not True and not by_ulid[u].get("in_outbox")
        ]
        if need_fp:
            try:
                fp_map = cli.list_fingerprints(need_fp)
            except Unavailable as exc:
                store.set_meta("last_run_at", str(int(now())))
                store.set_meta("last_run_ok", "0")
                return IndexResult(listed=False, error=str(exc))

    # Deletion marks (C-D3): only from a listing that was read whole (and after Step 2 succeeded).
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

    for ulid in sorted(store.all_ulids()):
        if ulid in nodes and ulid not in listed:        # in the listing, outside the scope: not kept
            store.descope(ulid)
            result.descoped += 1
    by_ulid = {u: r for u, r in by_ulid.items() if u in listed}
    if fp_map is not None:
        for u in need_fp:
            if u in fp_map:
                by_ulid[u] = {**by_ulid[u], "content_fingerprint": fp_map[u]}
            else:
                # Step 2 missed this ULID: mark unverified so _needs_show won't fall back to updated_at.
                by_ulid[u] = {**by_ulid[u], "_fp_missing": True}

    rnd = int(store.get_meta("round") or 0) + 1
    store.set_meta("round", str(rnd))
    want = sum(1 for u, r in by_ulid.items() if r.get("missing_in_cloud") is not True and _needs_show(
        store.node(u), r, graph.roles_of(r.get("tags") if isinstance(r.get("tags"), list) else [])))
    budget, fetch_rnd = _rescan_budget(max_show, want, rnd)
    shown = _rescan_blocked(store, cli, credscan, by_ulid, budget, rnd, t, result)
    left = max_show - len(shown)
    others = {u: r for u, r in by_ulid.items() if u not in shown}
    chosen = _choose_fetches(store, others, left, fetch_rnd) if left > 0 else set()
    for ulid, row in others.items():                # a rescanned row is done for this round
        if row.get("missing_in_cloud") is True:
            continue
        node = store.node(ulid)
        tags = row.get("tags") if isinstance(row.get("tags"), list) else []
        if _needs_show(node, row, graph.roles_of(tags)):
            if ulid not in chosen:
                if not _is_failed(node):      # a failed row keeps its own note and waits its turn
                    store.upsert_node(ulid, state="unindexed", note=DEFERRED_NOTE)
                    result.deferred += 1
                result.unindexed.append(ulid)
                continue
            store.upsert_node(ulid, last_try_round=rnd)
        _index_one(store, cli, credscan, ulid, row, t, result)
        _refresh_title_refs(store, ulid)

    if not scope.whole:
        store.forget_evidence_outside(covered)
    rebuild_edges(store, t)
    store.scrub_fts()                 # after this round's deletes: their FTS5 leftovers are merged away
    store.set_meta("last_run_at", str(t))
    store.set_meta("last_run_ok", "1")
    store.commit_rebuild()
    return result


def _rescan_budget(max_show: int, want: int, rnd: int) -> tuple[int, int]:
    """(shows for the blocked rescan, `rnd` to hand to `_choose_fetches`) this round.

    The budget is shared: the rescan never starves the regular index. With max_show >= 2 the rescan
    keeps at least max(1, max_show // 2) shows and the regular rows (`want` = those that need a show)
    at least the rest; a side that needs less hands its leftover over. With max_show == 1 the slot
    alternates: the rescan on odd rounds, regular rows on even ones (so `_choose_fetches` sees
    rnd // 2, which keeps its own healthy/failed alternation). A regular update is thus delayed by at
    most ceil(N / rescan budget) rounds, N = blocked nodes left to rescan.
    """
    if max_show <= 0:
        return 0, rnd
    if max_show == 1:
        return (1, rnd) if want == 0 else ((1 if rnd % 2 else 0), rnd // 2)
    floor = max(1, max_show // 2)
    return max_show - min(want, max_show - floor), rnd


def _rescan_blocked(store, cli, credscan, by_ulid: dict, budget: int, rnd: int, t: int, result) -> set[str]:
    """#925 B2: when the scanner's rule set changed, force-rescan the blocked nodes, at most
    `budget` per round; returns the ULIDs shown, which the regular index leaves alone
    this round. Only blocked nodes are handled: a rule set that got stricter does not sweep content
    already indexed (another ticket).

    State: `meta.blocked_rescan_rev` is the rev being worked on and `meta.blocked_rescan_done` the
    ULIDs already rescanned under it. Each round the todo is "all blocked nodes now - done", so a node
    that got blocked meanwhile is rescanned too, and one that is out of the listing for a while is not
    done (it waits). `meta.credscan_rules_rev` moves to the new value only when nothing is left.
    Nodes whose rescan failed go last next time (`last_try_round`): they rotate, not hog the budget.
    Back on the recorded rev (a rollback) the half-done rescan is forgotten.
    A deleted node that is still blocked is never done, so the rev does not move until it is purged
    (the only cost is one more `--rules-rev` call per round).
    """
    rev = getattr(credscan, "rules_rev", lambda: None)()      # a scanner double without it: unknown
    if rev is None:
        return set()                                # unknown: treated as unchanged
    if rev == store.get_meta("credscan_rules_rev"):
        if store.get_meta("blocked_rescan_rev") not in (None, rev):   # rolled back mid-rescan
            store.set_meta("blocked_rescan_rev", rev)
            store.set_meta("blocked_rescan_done", "[]")
        return set()
    if store.get_meta("blocked_rescan_rev") != rev:
        store.set_meta("blocked_rescan_rev", rev)
        store.set_meta("blocked_rescan_done", "[]")
    done = set(json.loads(store.get_meta("blocked_rescan_done") or "[]"))
    todo = [(store.node(u)["last_try_round"] or 0, u) for u in store.all_ulids()
            if u not in done and store.node(u)["block_reason"] is not None]
    shown: set[str] = set()
    for _, ulid in sorted(todo):
        row = by_ulid.get(ulid)
        if row is None or row.get("missing_in_cloud") is True:
            continue                                # gone or out of scope: not done, waits
        if len(shown) >= budget:
            break
        shown.add(ulid)
        store.upsert_node(ulid, last_try_round=rnd)
        _index_one(store, cli, credscan, ulid, row, t, result, force=True)
        _refresh_title_refs(store, ulid)
        if store.node(ulid)["state"] == "active":
            done.add(ulid)                          # a failed show or scan stays todo: again later
    store.set_meta("blocked_rescan_done", json.dumps(sorted(done)))
    if not any(u not in done and store.node(u)["block_reason"] is not None for u in store.all_ulids()):
        store.set_meta("credscan_rules_rev", rev)
        store.set_meta("blocked_rescan_done", "[]")
    return shown


def rebuild_edges(store: Store, now: int) -> None:
    """E2-E4 again from scratch over every live node (C-5, C-8): the one place the indexer
    calls into `graph`. Rows that did not change keep their `derived_at`."""
    nodes, e1, refs = store.graph_input()
    derived = graph.derive_all(graph.build_nodes(nodes), [graph.Edge(s, d, graph.DERIVE, e) for s, d, e in e1], refs)
    store.apply_derived([(e.src, e.dst, e.kind, e.evidence) for e in derived.edges],
                        [(d.role, d.src, d.dst, d.reason) for d in derived.dropped], now)


def _refresh_title_refs(store: Store, ulid: str) -> None:
    """E4 from the title as stored (a blocked node has none, so nothing is derived from it)."""
    node = store.node(ulid)
    title = node["title"] if node is not None and node["block_reason"] is None else None
    store.set_refs(ulid, "title", graph.extract_title_refs(title) if title else [])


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
        if not _needs_show(node, row, graph.roles_of(tags)):
            continue
        (failed if _is_failed(node) else healthy).append((ulid, node))
    healthy.sort(key=lambda p: not (p[1] and p[1]["indexed_at"] is not None))   # stable
    failed.sort(key=lambda p: p[1]["last_try_round"] or 0)                      # stable
    reserve = 1 if failed and (max_show >= 2 or rnd % 2 == 0) else 0
    h_take = min(len(healthy), max_show - reserve)
    f_take = min(len(failed), max_show - h_take)
    picked = healthy[:h_take] + failed[:f_take]
    return {u for u, _ in picked}


def _needs_show(node, row: dict, roles: Sequence[str]) -> bool:
    # a row in the outbox is stored with no list_fp and no updated_at (its fingerprint may be
    # newer than the mirror, C-20), so neither key matches and it is fetched until it leaves
    if node is None or node["state"] in ("deleted", "unindexed"):
        return True
    if row.get("_fp_missing"):
        return True
    fp = row.get("content_fingerprint")
    if fp is not None:
        if fp != node["list_fp"]:
            return True
    elif row.get("updated_at") != node["updated_at"]:
        return True
    return bool(roles) and not node["created_at"]     # C-21 (any role tag, C-25)


def _meta_text(tags: Sequence, relation) -> str:
    return "\n".join([t for t in tags if isinstance(t, str)] + ([relation] if isinstance(relation, str) else []))


def _blocked_meta(roles: list[str]) -> dict:
    """What a blocked node keeps of its attributes: no title, tags or relation; only `roles`."""
    return {"title": None, "tags": "[]", "relation": None, "roles": roles}


def _blocked_roles(store, credscan, ulid, roles, rescan: bool = False) -> list[str]:
    """A blocked (or not yet scanned) node keeps each role (the E2 key, C-24) only if that role
    value scans clean on its own; one already stored was scanned before it was stored, except
    on a forced `rescan`, where the rules may be newer than that scan. Scanner failure drops it."""
    kept, known = [], set() if rescan else store.roles_of(ulid)
    for role in roles:
        if role in known:
            kept.append(role)
            continue
        try:
            if not credscan.scan(f"role:{role}"):
                kept.append(role)
        except Unavailable:
            pass
    return kept


def _gate_meta(store, credscan, ulid, node, title, tags, relation, roles, result) -> dict:
    """Fields to merge into the write of a node whose body is already indexed (C-D5).

    Title, tags and relation reach `nodes` only after a scan: a blocked node never stores them
    (it is released by a body change only, not by a clean title or tags); the ones that changed
    are scanned together, unchanged ones were scanned when they were stored. A hit blocks the
    node (chunks dropped), a scanner failure fails closed (unindexed, nothing new stored).
    """
    if node["block_reason"] is not None:
        return _blocked_meta(_blocked_roles(store, credscan, ulid, roles))
    tags_json = json.dumps(tags)
    changed = []
    if title and title != node["title"]:
        changed.append(title)
    if tags_json != node["tags"] or relation != node["relation"]:
        changed.append(_meta_text(tags, relation))
    ok = dict(title=title, tags=tags_json, relation=relation, roles=roles)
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
    store.drop_refs(ulid)
    result.blocked.append(ulid)
    return {"state": "active", "note": None, "block_reason": _blocked_note(hits),
            **_blocked_meta(_blocked_roles(store, credscan, ulid, roles))}


def _index_one(store, cli, credscan, ulid, row, t, result, force: bool = False) -> None:
    tags = row.get("tags") if isinstance(row.get("tags"), list) else []
    roles = graph.roles_of(tags)
    relation = row.get("relation")
    node = store.node(ulid)
    title = row.get("title")
    # no title, tags or relation are written until they have passed the gate (C-D5)
    if not force and not _needs_show(node, row, roles):
        # tags or title moved without a content change: no re-chunk
        store.upsert_node(ulid, **_gate_meta(store, credscan, ulid, node, title, tags, relation,
                                             roles, result))
        return

    try:
        header, body = cli.show_session(row["id"])
    except ShowFailed:
        store.upsert_node(ulid, state="unindexed", note="show_failed")
        result.unindexed.append(ulid)
        return
    result.fetched += 1

    agora = header.get("agora") if isinstance(header.get("agora"), dict) else {}
    store.set_derive_edges(ulid, [(e.dst, e.evidence) for e in graph.derive_e1(ulid, agora.get("parents"))], t)
    created = agora.get("created_at")
    created = str(created) if created is not None else None
    if roles and not created:
        store.upsert_node(ulid, state="unindexed", note="created_at_missing", created_at=None,
                          roles=_blocked_roles(store, credscan, ulid, roles, force))   # body not scanned
        result.unindexed.append(ulid)
        return
    fields = dict(updated_at=None if row.get("in_outbox") else row.get("updated_at"),
                  list_fp=None if row.get("in_outbox") else row.get("content_fingerprint"),
                  indexed_at=t, deleted_at=None)
    if roles:
        fields["created_at"] = created

    sha = body_sha256(body)
    same = (not force and node is not None and node["body_sha256"] == sha
            and (node["state"] in ("active", "deleted")
                 or (node["state"] == "unindexed" and node["note"] == DEFERRED_NOTE)))
    if same:
        store.upsert_node(ulid, **{**fields, "state": "active", "note": None,
                                   **_gate_meta(store, credscan, ulid, node, title, tags,
                                                relation, roles, result)})
        return

    try:
        hits = credscan.scan(f"{title or ''}\n{_meta_text(tags, relation)}\n{body}")
    except Unavailable:
        store.upsert_node(ulid, state="unindexed", note="credscan_failed")
        result.unindexed.append(ulid)
        return
    if hits:
        store.drop_chunks(ulid)
        store.drop_refs(ulid)
        store.upsert_node(ulid, state="active", note=None, body_sha256=sha,
                          block_reason=_blocked_note(hits),
                          **_blocked_meta(_blocked_roles(store, credscan, ulid, roles, force)), **fields)
        result.blocked.append(ulid)
        return
    store.db.execute("BEGIN")
    try:
        store.replace_chunks(ulid, chunk_text(body))
        store.set_refs(ulid, "body", graph.extract_refs(body))
        store.upsert_node(ulid, state="active", note=None, body_sha256=sha, block_reason=None,
                          title=title, tags=json.dumps(tags), relation=relation, roles=roles, **fields)
        store.db.execute("COMMIT")
    except Exception:
        store.db.execute("ROLLBACK")
        store.upsert_node(ulid, state="unindexed", note="write_failed")
        result.unindexed.append(ulid)
