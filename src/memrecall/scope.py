"""What an index covers (#833): the read-only scope of `memrecall index`.

Pure functions over plain data; this module reads no file, opens no store and does not touch a
listing row. The indexer assembles `nodes` and `e1` and asks `members` which of them are in scope.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

from memrecall import graph

# The one switch for J-2 (a role's scope): `full` = the whole role tree (#738 3.4),
# `ancestors` = the role's own sessions and their ancestors only.
ROLE_RULE = "full"
RULES = ("full", "ancestors")
ALL, NO_RULE = "all", "-"
_ROLE_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")


class ScopeArgError(ValueError):
    """A scope that cannot be used as given (the CLI turns this into exit 2)."""


class ScopeError(Exception):
    """The listing cannot answer the scope (e.g. no `parents`); the CLI turns this into exit 3."""


@dataclass(frozen=True)
class Scope:
    roles: frozenset[str] = frozenset()
    only: frozenset[str] = frozenset()
    whole: bool = False

    @classmethod
    def all(cls) -> "Scope":
        return cls(whole=True)

    def canonical(self) -> str:
        if self.whole:
            return ALL
        return ",".join(sorted([f"role:{r}" for r in self.roles] + [f"ulid:{u}" for u in self.only]))

    def rule(self) -> str:
        """What the index records as its rule: only a scope with `role:` items has one."""
        return ROLE_RULE if self.roles else NO_RULE


def _role_id(value: str) -> str:
    if not _ROLE_ID.fullmatch(value):
        raise ScopeArgError(f"not a role id (A-Z a-z 0-9 . _ -, 1..128 characters): {value!r}")
    return value


def _ulid(value: str) -> str:
    if value.startswith("agora:"):
        raise ScopeArgError(f"a bare ULID is needed here, not {value!r}")
    try:
        return graph.parse_ulid(value)
    except ValueError as exc:
        raise ScopeArgError(str(exc)) from None


def from_args(roles: Iterable[str], only: Iterable[str], whole: bool) -> Scope:
    """`--role`, `--only`, `--all` as given; `--all` stands alone. Nothing given is `Scope()`, which
    the caller must not accept (no scope, no index)."""
    roles, only = list(roles), list(only)
    if whole:
        if roles or only:
            raise ScopeArgError("--all cannot be combined with --role or --only")
        return Scope.all()
    return Scope(frozenset(_role_id(r) for r in roles),
                 frozenset(_ulid(u[len("agora:"):] if u.startswith("agora:") else u) for u in only))


def parse_canonical(text: str) -> Scope:
    """`MEMRECALL_INDEX_SCOPE` and the canonical string stored in the index share one grammar:
    comma-separated `role:<id>` / `ulid:<ULID>` items, or `all` alone. Case matters."""
    items = []
    for raw in text.split(","):
        item = raw.strip()
        if not item:
            raise ScopeArgError("empty item in the scope")
        if item not in items:
            items.append(item)
    if ALL in items:
        if len(items) > 1:
            raise ScopeArgError("`all` cannot be combined with other items")
        return Scope.all()
    roles, only = [], []
    for item in items:
        kind, _, value = item.partition(":")
        if kind == "role":
            roles.append(_role_id(value))
        elif kind == "ulid":
            only.append(_ulid(value))
        else:
            raise ScopeArgError(f"unknown scope item: {item!r}")
    return Scope(frozenset(roles), frozenset(only))


def from_env(value: str | None) -> Scope | None:
    """`MEMRECALL_INDEX_SCOPE`; unset or empty means there is none."""
    return parse_canonical(value) if value else None


def members(nodes: Mapping[str, graph.NodeInfo], e1: Sequence[graph.Edge], scope: Scope) -> set[str]:
    """The ULIDs of `nodes` that `scope` covers: the union over each role of its rule's set, plus
    the `--only` ULIDs that are nodes."""
    if scope.whole:
        return set(nodes)
    if ROLE_RULE not in RULES:
        raise ValueError(f"unknown ROLE_RULE: {ROLE_RULE!r}")
    rule = graph.role_tree if ROLE_RULE == "full" else graph.role_ancestors
    out = {u for u in scope.only if u in nodes}
    for role in sorted(scope.roles):
        out |= rule(role, nodes, e1)
    return out
