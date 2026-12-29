"""Pure status evaluation over an index snapshot and a local Agora listing."""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Mapping, Sequence

from memrecall import graph, scope

STALE_AFTER_S = 24 * 60 * 60
STATUS_BUDGET_S = 10.0
INDEX_STALE = "索引過期"
INDEX_UNKNOWN = "索引新鮮度未知"


@dataclass(frozen=True)
class NodeState:
    state: str
    body_sha256: str | None
    updated_at: str | None


@dataclass(frozen=True)
class DeletedBridge:
    deleted_at: int | None
    created_at: str | None
    roles: frozenset[str]
    derive_edges: tuple[tuple[str, str | None], ...]


@dataclass(frozen=True)
class IndexSnapshot:
    counts: Mapping[str, int]
    last_run_at: str | None
    last_run_ok: str | None
    index_scope: str
    index_scope_rule: str
    nodes: Mapping[str, NodeState]
    deleted_bridges: Mapping[str, DeletedBridge]


@dataclass(frozen=True)
class StatusPlan:
    list_ok: bool
    direct_lagging: int
    to_verify: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class StatusReport:
    headline: str
    time_lines: tuple[str, ...]
    freshness_line: str
    lagging: int | None
    unconfirmed: int
    time_stale: bool
    time_unknown: bool
    list_unavailable: bool


def _members(rows: Sequence[Mapping], spec: scope.Scope, bridges: Mapping[str, DeletedBridge],
             now: int, retention_s: int) -> tuple[dict, set[str]]:
    by_id = {}
    for row in rows:
        if not isinstance(row, Mapping) or not isinstance(row.get("id"), str) or not row["id"]:
            raise ValueError("invalid session listing")
        ulid = row["id"].removeprefix("agora:")
        if not ulid or ulid in by_id:
            raise ValueError("duplicate or empty session id")
        by_id[ulid] = row
    nodes, edges = {}, []
    for ulid, row in by_id.items():
        if row.get("missing_in_cloud") is True:
            continue
        parents = row.get("parents")
        if spec.roles and not isinstance(parents, list):
            raise ValueError("listing has no parents")
        tags = row.get("tags") if isinstance(row.get("tags"), list) else []
        created = row.get("created_at")
        nodes[ulid] = graph.NodeInfo(frozenset(graph.roles_of(tags)), str(created) if created else None)
        edges.extend(graph.derive_e1(ulid, parents))
    listed = set(nodes)
    for ulid, bridge in bridges.items():
        if ulid in nodes or now - (bridge.deleted_at or now) >= retention_s:
            continue
        nodes[ulid] = graph.NodeInfo(bridge.roles, bridge.created_at)
        edges.extend(graph.Edge(ulid, dst, graph.DERIVE, evidence) for dst, evidence in bridge.derive_edges)
    return by_id, scope.members(nodes, edges, spec) & listed


def _opt_str(value):
    return value if isinstance(value, str) and value else None


def plan(snapshot: IndexSnapshot, rows: Sequence[Mapping] | None, *, now: float,
         retention_s: int = 30 * 24 * 3600) -> StatusPlan:
    try:
        spec = scope.parse_canonical(snapshot.index_scope)
        if rows is None or (spec.roles and snapshot.index_scope_rule != scope.ROLE_RULE):
            return StatusPlan(False, 0, ())
        by_id, covered = _members(rows, spec, snapshot.deleted_bridges, int(now), retention_s)
    except (ValueError, TypeError):
        return StatusPlan(False, 0, ())
    direct = 0
    verify = []
    for ulid in sorted(covered):
        node, row = snapshot.nodes.get(ulid), by_id[ulid]
        if node is None or node.state == "deleted":
            direct += 1
        elif node.state == "active" and _opt_str(row.get("updated_at")) != _opt_str(node.updated_at):
            verify.append((ulid, row["id"]))
    return StatusPlan(True, direct, tuple(verify))


@dataclass(frozen=True)
class TimeFreshness:
    when: datetime | None
    stale: bool
    unknown: bool


def time_freshness(last_run_at: str | None, last_run_ok: str | None, *, now: float) -> TimeFreshness:
    stamp = last_run_at
    when = None
    if last_run_ok == "1" and isinstance(stamp, str) and stamp.isascii() and stamp.isdecimal():
        try:
            ts = int(stamp)
            if ts <= int(now):
                when = datetime.fromtimestamp(ts, tz=timezone.utc)
        except (ValueError, OverflowError, OSError):
            pass
    time_unknown = when is None
    time_stale = when is not None and now - int(stamp) > STALE_AFTER_S
    return TimeFreshness(when, time_stale, time_unknown)


def evaluate(snapshot: IndexSnapshot, plan: StatusPlan, *,
             verified: Mapping[str, str | None] | None = None, now: float) -> StatusReport:
    try:
        spec = scope.parse_canonical(snapshot.index_scope)
    except (scope.ScopeArgError, TypeError):
        spec = None
    freshness = time_freshness(snapshot.last_run_at, snapshot.last_run_ok, now=now)
    when, time_stale, time_unknown = freshness.when, freshness.stale, freshness.unknown
    shown = when.strftime("%Y-%m-%dT%H:%M:%SZ") if when else (
        "未知（最近一輪失敗）" if snapshot.last_run_ok == "0" else
        "未知（最近一輪沒跑完或還在跑）" if snapshot.last_run_ok == "open" else "未知")
    if spec is None:
        labels = ["scope"]
    elif spec.whole:
        labels = ["all"]
    else:
        labels = [f"role:{r}" for r in sorted(spec.roles)] + (["scope"] if spec.only else [])
    time_lines = tuple(f"last_success {label}: {shown}" for label in labels)
    verified = verified or {}
    unconfirmed = sum(ulid not in verified or verified[ulid] is None for ulid, _ in plan.to_verify)
    lagging = (plan.direct_lagging + sum(
        verified[ulid] != snapshot.nodes[ulid].body_sha256
        for ulid, _ in plan.to_verify if ulid in verified and verified[ulid] is not None
    )) if plan.list_ok else None
    unavailable = not plan.list_ok
    stale = bool(lagging) or time_stale
    if snapshot.counts["unindexed"]:
        headline = "索引不完整"
    elif stale:
        headline = f"索引過期（落後 {lagging if lagging is not None else '未知'} 個 session）"
    elif unavailable or time_unknown or unconfirmed:
        headline = "索引新鮮度未知"
    else:
        headline = "索引完整"
    details = []
    if stale and snapshot.counts["unindexed"]:
        details.append("索引過期")
    if unavailable:
        details.append("沒查到有沒有更新的 session")
    count = lagging if lagging is not None else "未知"
    details.append(f"落後 {count}" + ("（已確認下限）" if unconfirmed and lagging else ""))
    if unconfirmed:
        details.append(f"{unconfirmed} 個未確認")
    if time_stale:
        details.append("最後成功超過 24 小時")
    if time_unknown:
        details.append("最後成功時間未知")
    if not unavailable:
        details.append("只看本機，看不到還沒同步到本機的 session")
    return StatusReport(headline, time_lines, "freshness: " + "；".join(details),
                        lagging, unconfirmed, time_stale, time_unknown, unavailable)


def render(report: StatusReport, snapshot: IndexSnapshot, *, blocked_line: str | None = None) -> str:
    c = snapshot.counts
    lines = [report.headline]
    if blocked_line:
        lines.append(blocked_line)
    lines.extend([f"nodes: {c['nodes']}", f"unindexed_count: {c['unindexed']}",
                  f"blocked_count: {c['blocked']}", f"deleted_count: {c['deleted']}",
                  f"last_run_at: {snapshot.last_run_at or 'never'}",
                  f"last_run_ok: {snapshot.last_run_ok or 'never'}",
                  f"index_scope: {snapshot.index_scope}", f"index_scope_rule: {snapshot.index_scope_rule}",
                  *report.time_lines, report.freshness_line])
    return "\n".join(lines) + "\n"
