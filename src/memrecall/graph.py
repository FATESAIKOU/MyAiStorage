"""The session graph: E1-E4 edges, the E2 cycle check, role-tree membership (design 3.1-3.4).

Pure functions over plain data; this module reads neither agora nor the store. The backbone
(E1 + E2) is a DAG by construction, never by trusting clocks (C-4). E2 is a pure function of
all nodes and all E1 edges, so an incremental history and a from-scratch run agree (C-5).
`nodes.role` (display) is not an input anywhere: roles arrive as a set per node (C-25).
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

DERIVE, SUCCEEDS, CITES, TICKET = "derive", "succeeds", "cites", "ticket"
DROP_CYCLE, DROP_REDUNDANT = "dropped:cycle", "dropped:redundant"

_ULID = re.compile(r"[0-9A-Za-z]{26}")
_ULID_REF = re.compile(r"(?<![0-9A-Za-z])agora:([0-9A-Za-z]{26})(?![0-9A-Za-z])")
# only the form with a repo prefix; a bare `#12` names nothing
_TICKET_REF = re.compile(r"(?<![\w./-])([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9._-]*[A-Za-z0-9_-])#(\d+)(?!\w)")


@dataclass(frozen=True, order=True)
class Edge:
    src: str
    dst: str
    kind: str
    evidence: str | None = None


@dataclass(frozen=True, order=True)
class Drop:
    role: str
    src: str
    dst: str
    reason: str


@dataclass(frozen=True)
class NodeInfo:
    roles: frozenset[str] = frozenset()
    created_at: str | None = None


@dataclass(frozen=True)
class Derived:
    edges: tuple[Edge, ...]        # succeeds, cites, ticket (E2-E4), sorted
    dropped: tuple[Drop, ...]      # E2 candidates that were refused, sorted


def _ulid(agora_id: str) -> str:
    return agora_id[len("agora:"):] if agora_id.startswith("agora:") else agora_id


def parse_ulid(text: str) -> str:
    """A session ULID, with or without the `agora:` prefix; anything else is a `ValueError`."""
    ulid = _ulid(text)
    if not _ULID.fullmatch(ulid):
        raise ValueError(f"not a session ULID: {text!r}")
    return ulid


def roles_of(tags: Sequence[str]) -> list[str]:
    """Every `role:` tag value, sorted (C-25: a session may carry several)."""
    return sorted({t[len("role:"):] for t in tags if isinstance(t, str) and t.startswith("role:")})


def derive_e1(ulid: str, parents: object) -> list[Edge]:
    """E1: child -> parent for every entry of the header's `parents` (C-1).

    An entry is `{id: 'agora:<ULID>', raw_md5: ...}` or a bare id string; anything else is skipped.
    """
    out: dict[str, Edge] = {}
    for p in parents if isinstance(parents, list) else []:
        pid = p.get("id") if isinstance(p, dict) else p
        if not isinstance(pid, str) or not pid:
            continue
        md5 = p.get("raw_md5") if isinstance(p, dict) else None
        dst = _ulid(pid)
        if dst != ulid and dst not in out:
            out[dst] = Edge(ulid, dst, DERIVE, md5 if isinstance(md5, str) else None)
    return list(out.values())


def extract_refs(text: str) -> list[tuple[str, str, str]]:
    """E3/E4 candidates in a reading text: (kind, target, evidence), first occurrence each (C-6).

    `cites` targets are bare ULIDs (the caller keeps those that are in the listing);
    `ticket` targets are `ticket:<owner>/<repo>#<N>`.
    """
    found: dict[tuple[str, str], str] = {}
    for m in _ULID_REF.finditer(text):
        found.setdefault((CITES, m.group(1)), m.group(0))
    for m in _TICKET_REF.finditer(text):
        found.setdefault((TICKET, f"ticket:{m.group(0)}"), m.group(0))
    return [(k, t, e) for (k, t), e in found.items()]


def extract_title_refs(title: str) -> list[tuple[str, str, str]]:
    """E4 candidates in a title. Only tickets count there: a title is not a citation site, so
    an `agora:<ULID>` in it makes no E3 (design 3.3; the kind rule is the graph's, not the indexer's)."""
    return [r for r in extract_refs(title) if r[0] == TICKET]


def compliant(info: NodeInfo, role: str) -> bool:
    """May a node sit on an E1 path of role-tree `role`? No role tag at all, or one for it (3.4)."""
    return not info.roles or role in info.roles


def _undirected_e1(nodes: Mapping[str, NodeInfo], e1: Iterable[Edge]) -> dict[str, set[str]]:
    adj: dict[str, set[str]] = {}
    for e in e1:
        if e.src in nodes and e.dst in nodes:
            adj.setdefault(e.src, set()).add(e.dst)
            adj.setdefault(e.dst, set()).add(e.src)
    return adj


def _component_labels(adj: Mapping[str, set[str]], allowed: set[str]) -> dict[str, int]:
    """Connected components of the undirected E1 graph restricted to `allowed` nodes."""
    label: dict[str, int] = {}
    for start_id, start in enumerate(sorted(allowed)):
        if start in label:
            continue
        label[start] = start_id
        queue = deque([start])
        while queue:
            cur = queue.popleft()
            for nxt in adj.get(cur, ()):
                if nxt in allowed and nxt not in label:
                    label[nxt] = start_id
                    queue.append(nxt)
    return label


def _reaches(out_edges: Mapping[str, set[str]], start: str, goal: str) -> bool:
    seen, stack = {start}, [start]
    while stack:
        cur = stack.pop()
        if cur == goal:
            return True
        for nxt in out_edges.get(cur, ()):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return False


def derive_succeeds(nodes: Mapping[str, NodeInfo], e1: Sequence[Edge]) -> tuple[list[Edge], list[Drop]]:
    """E2 over the whole node set (3.2). Roles go in id order; inside one role the nodes are
    sorted by (created_at, ULID) and only neighbours are paired, later -> earlier. A candidate
    x -> y is refused when y already reaches x (cycle) or when x and y are joined by an E1 path
    whose nodes are all compliant for the role (redundant). Nodes without `created_at` are not
    candidates (C-21)."""
    out_edges: dict[str, set[str]] = {}
    for e in e1:
        if e.src in nodes and e.dst in nodes:
            out_edges.setdefault(e.src, set()).add(e.dst)
    adj = _undirected_e1(nodes, e1)
    accepted: dict[tuple[str, str], set[str]] = {}
    dropped: list[Drop] = []
    for role in sorted({r for n in nodes.values() for r in n.roles}):
        members = sorted((n.created_at, u) for u, n in nodes.items() if role in n.roles and n.created_at)
        label = _component_labels(adj, {u for u, n in nodes.items() if compliant(n, role)})
        for (_, y), (_, x) in zip(members, members[1:]):          # y earlier, x later
            if _reaches(out_edges, y, x):
                dropped.append(Drop(role, x, y, DROP_CYCLE))
            elif label.get(x) is not None and label.get(x) == label.get(y):
                dropped.append(Drop(role, x, y, DROP_REDUNDANT))
            else:
                accepted.setdefault((x, y), set()).add(role)
                out_edges.setdefault(x, set()).add(y)
    edges = [Edge(x, y, SUCCEEDS, ",".join(sorted(roles))) for (x, y), roles in accepted.items()]
    return sorted(edges), sorted(dropped)


def derive_all(nodes: Mapping[str, NodeInfo], e1: Iterable[Edge],
               refs: Iterable[tuple[str, str, str, str | None]]) -> Derived:
    """Every derived edge (E2-E4) from scratch. `nodes` holds the live nodes only; `refs` are
    (src, kind, target, evidence) as `extract_refs` found them. Same input, same output, whatever
    order it was assembled in (C-5)."""
    e1 = sorted(e1)
    succeeds, dropped = derive_succeeds(nodes, e1)
    text_edges: dict[tuple[str, str, str], Edge] = {}
    for src, kind, target, evidence in sorted(refs, key=lambda r: (r[0], r[1], r[2], r[3] or "")):
        if src not in nodes or (kind == CITES and (target not in nodes or target == src)):
            continue
        text_edges.setdefault((src, target, kind), Edge(src, target, kind, evidence))
    return Derived(tuple(sorted([*succeeds, *text_edges.values()])), tuple(dropped))


def role_tree(role: str, nodes: Mapping[str, NodeInfo], e1: Iterable[Edge]) -> set[str]:
    """Members of role tree `role` (view, not stored; 3.4): every node carrying the role, plus
    whatever an E1 path (either direction) reaches through compliant nodes only. A node with no
    tag reached from two roles' seats is in both trees."""
    adj = _undirected_e1(nodes, e1)
    members = {u for u, n in nodes.items() if role in n.roles}
    queue = deque(sorted(members))
    while queue:
        cur = queue.popleft()
        for nxt in adj.get(cur, ()):
            if nxt not in members and compliant(nodes[nxt], role):
                members.add(nxt)
                queue.append(nxt)
    return members


def role_ancestors(role: str, nodes: Mapping[str, NodeInfo], e1: Iterable[Edge]) -> set[str]:
    """The narrower reading of a role tree (#833 `ancestors`): every node carrying the role, plus
    what an E1 path reaches going only towards parents (child -> parent), through compliant nodes."""
    up: dict[str, set[str]] = {}
    for e in e1:
        if e.src in nodes and e.dst in nodes:
            up.setdefault(e.src, set()).add(e.dst)
    members = {u for u, n in nodes.items() if role in n.roles}
    queue = deque(sorted(members))
    while queue:
        cur = queue.popleft()
        for nxt in up.get(cur, ()):
            if nxt not in members and compliant(nodes[nxt], role):
                members.add(nxt)
                queue.append(nxt)
    return members


def build_nodes(raw: Mapping[str, tuple[Sequence[str], str | None]]) -> dict[str, NodeInfo]:
    """{ulid: (roles, created_at)} (the store's plain form) -> NodeInfo."""
    return {u: NodeInfo(frozenset(roles), created_at or None) for u, (roles, created_at) in raw.items()}
