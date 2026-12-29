import _guard

from dataclasses import replace
import hashlib
import subprocess
import sys
from types import SimpleNamespace

import pytest

from memrecall import cli, indexer, scope, status, store
from memrecall.agora_cli import AgoraCli, LIST_ARGS, LIST_PLAIN_ARGS, Unavailable
from _memrecall_world import world, ULID_A, ULID_B, ULID_C  # noqa: F401

NOW = 1_000_000
COUNTS = {"nodes": 1, "unindexed": 0, "blocked": 0, "deleted": 0}
NODE = status.NodeState("active", indexer.body_sha256("body"), "old-time")


def snapshot(**kw):
    return replace(status.IndexSnapshot(COUNTS, str(NOW), "1", "all", "-", {ULID_A: NODE}, {}), **kw)


def row(ulid=ULID_A, updated_at="old-time", **kw):
    return {"id": "agora:" + ulid, "updated_at": updated_at, "parents": [], "tags": [], **kw}


def ev(s=None, rows=None, *, now=NOW, verified=None):
    s = s or snapshot()
    p = status.plan(s, [row()] if rows is None else rows, now=now)
    return status.evaluate(s, p, now=now, verified=verified)


def test_c1_new_and_changed_via_show():
    s = snapshot()
    p = status.plan(s, [row(updated_at="new"), row(ULID_B)], now=NOW)
    assert p.direct_lagging == 1 and p.to_verify == ((ULID_A, "agora:" + ULID_A),)
    result = status.evaluate(s, p, now=NOW, verified={ULID_A: indexer.body_sha256("changed")})
    assert result.lagging == 2 and result.headline.startswith("索引過期")
    assert "索引完整" not in status.render(result, s)
    assert ev().headline == "索引完整"


def test_c1_deleted_session_reappears_as_direct_lag():
    s = snapshot(nodes={ULID_A: replace(NODE, state="deleted")})
    plan = status.plan(s, [row(updated_at="new")], now=NOW)
    assert plan.direct_lagging == 1
    assert plan.to_verify == ()
    result = status.evaluate(s, plan, now=NOW)
    assert result.lagging == 1
    assert result.headline.startswith("索引過期")


def test_c2_age_boundary():
    assert not ev(now=NOW + 86400).time_stale
    result = ev(now=NOW + 86401)
    assert result.time_stale and result.lagging == 0 and "超過 24 小時" in result.freshness_line


def test_c3_incomplete_and_lag():
    s = snapshot(counts={**COUNTS, "unindexed": 1}, nodes={ULID_A: replace(NODE, state="unindexed")})
    result = ev(s, [row(updated_at="changed"), row(ULID_B)])
    assert result.headline == "索引不完整" and result.lagging == 1 and result.unconfirmed == 0 and "過期" in result.freshness_line


def test_c4_scope_matches_indexer_and_rule(world):
    world.put(ULID_A, tags=("role:r",))
    world.put(ULID_B, parents=(ULID_A,))
    world.put(ULID_C, tags=("role:other",))
    rows = world.sc["rows"]
    by_id = {r["id"].removeprefix("agora:"): r for r in rows}
    spec = scope.from_args(["r"], [], False)
    nodes, edges = indexer._listed_graph(by_id, spec)
    expected = indexer._members(world.store, nodes, edges, NOW, spec) & nodes.keys()
    _, actual = status._members(rows, spec, {}, NOW, indexer.RETENTION_S)
    assert actual == expected == {ULID_A, ULID_B}
    s = snapshot(index_scope="role:r", index_scope_rule="different", nodes={})
    assert not status.plan(s, rows, now=NOW).list_ok
    assert status.plan(snapshot(nodes={}), rows, now=NOW).list_ok
    assert status.plan(snapshot(index_scope=f"ulid:{ULID_A}", nodes={}), rows, now=NOW).list_ok
    rows[1]["missing_in_cloud"] = True
    assert ev(replace(s, index_scope_rule=scope.ROLE_RULE), rows).lagging == 1


def test_c4_deleted_bridge_matches_indexer(world):
    world.put(ULID_A, tags=("role:r",), parents=(ULID_B,))
    world.put(ULID_C, parents=(ULID_B,))
    world.store.upsert_node(ULID_B, state="deleted", deleted_at=NOW-1, created_at="2026-01-01", roles=[])
    spec = scope.from_args(["r"], [], False)
    by_id = {r["id"].removeprefix("agora:"): r for r in world.sc["rows"]}
    nodes, edges = indexer._listed_graph(by_id, spec)
    expected = indexer._members(world.store, nodes, edges, NOW, spec) & nodes.keys()
    bridges = {ULID_B: status.DeletedBridge(NOW-1, "2026-01-01", frozenset(), ())}
    _, covered = status._members(world.sc["rows"], spec, bridges, NOW, indexer.RETENTION_S)
    assert covered == expected == {ULID_A, ULID_C}


def test_c5_updated_at_body_and_outbox():
    assert status.plan(snapshot(), [row()], now=NOW).to_verify == ()
    s = snapshot(nodes={ULID_A: replace(NODE, updated_at=None)})
    assert status.plan(s, [row(updated_at=None)], now=NOW).to_verify == ()
    p = status.plan(s, [row(updated_at="changed", in_outbox=True)], now=NOW)
    assert p.to_verify == ((ULID_A, "agora:" + ULID_A),)
    assert status.evaluate(s, p, now=NOW, verified={ULID_A: NODE.body_sha256}).lagging == 0
    assert status.evaluate(s, p, now=NOW, verified={ULID_A: indexer.body_sha256("new")}).lagging == 1
    assert ev(s, [row(ULID_B, in_outbox=True)]).lagging == 1
    p = status.plan(snapshot(), [row(updated_at="title-only")], now=NOW)
    assert status.evaluate(snapshot(), p, now=NOW, verified={ULID_A: NODE.body_sha256}).lagging == 0


@pytest.mark.parametrize("stamp,ok", [("-1", "1"), ("1.1", "1"), ("abc", "1"), (str(NOW+1), "1"), (None, "1"), (str(NOW), "0")])
def test_c6_unknown_success_time(stamp, ok):
    s = snapshot(last_run_at=stamp, last_run_ok=ok, index_scope="role:z,role:a", index_scope_rule=scope.ROLE_RULE)
    result = ev(s, [row(tags=["role:a"])])
    assert result.time_unknown and not result.time_stale and result.headline == "索引新鮮度未知"
    shown = "未知（最近一輪失敗）" if ok == "0" else "未知"
    assert result.time_lines == (f"last_success role:a: {shown}", f"last_success role:z: {shown}")
    assert ev(s, [row(ULID_B, tags=["role:a"])]).headline.startswith("索引過期")


def test_c7_budget_and_unconfirmed(monkeypatch):
    s = snapshot(nodes={ULID_A: NODE, ULID_B: NODE, ULID_C: NODE})
    class Clock:
        t = 0.0
        def time(self): return NOW
        def monotonic(self): return self.t
    clock = Clock()
    calls = []
    class Fake:
        def list_sessions(self, *, fingerprint, timeout):
            calls.append(("list", fingerprint, timeout))
            clock.t = 3
            return [row(ULID_C, updated_at="new"), row(ULID_A, updated_at="new"), row(ULID_B, updated_at="new")]
        def show_session(self, agora_id, *, timeout):
            calls.append(("show", agora_id, timeout))
            clock.t += 4
            if agora_id.endswith(ULID_B):
                raise Unavailable("failed")
            return {}, "changed"
    monkeypatch.setattr(cli, "time", clock)
    monkeypatch.setattr(cli, "AgoraCli", Fake)
    result = cli._collect_status(s)
    assert calls == [("list", False, 10), ("show", "agora:" + ULID_A, 7), ("show", "agora:" + ULID_B, 3)]
    assert result.lagging == 1 and result.unconfirmed == 2 and result.headline.startswith("索引過期")
    assert "2 個未確認" in result.freshness_line and "已確認下限" in result.freshness_line
    p = status.plan(s, [row(updated_at="new")], now=NOW)
    r = status.evaluate(s, p, now=NOW)
    assert r.unconfirmed == 1 and r.lagging == 0 and r.headline == "索引新鮮度未知"


def test_c7_listing_failures(monkeypatch, world, capsys):
    world.put(ULID_A)
    world.run()
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(world.state))
    monkeypatch.setattr(cli, "time", SimpleNamespace(time=lambda: NOW, monotonic=lambda: 0))
    class Broken:
        def __init__(self): raise Unavailable("missing")
    monkeypatch.setattr(cli, "AgoraCli", Broken)
    assert cli.main(["status"]) == 0
    output = capsys.readouterr().out
    assert "索引新鮮度未知" in output and "沒查到有沒有更新的 session" in output and "索引完整" not in output
    p = status.plan(snapshot(), None, now=NOW)
    assert status.evaluate(snapshot(), p, now=NOW+86401).headline.startswith("索引過期")
    s = snapshot(index_scope="role:r", index_scope_rule=scope.ROLE_RULE)
    assert not status.plan(s, [{"id": ULID_A}], now=NOW).list_ok
    assert not status.plan(snapshot(), [row(), row()], now=NOW).list_ok


@pytest.mark.parametrize("reply", ["not-json", "{}", '[{"id": 42}]'])
def test_c7_bad_agora_output(world, monkeypatch, capsys, reply):
    world.put(ULID_A)
    world.run()
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(world.state))
    monkeypatch.setattr(cli, "time", SimpleNamespace(time=lambda: NOW, monotonic=lambda: 0))
    monkeypatch.setattr(cli.AgoraCli, "_run", lambda self, args, **kwargs: reply)
    assert cli.main(["status"]) == 0
    output = capsys.readouterr().out
    assert "索引新鮮度未知" in output and "索引完整" not in output


def test_c7_timeout(world, monkeypatch, capsys):
    world.put(ULID_A)
    world.run()
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(world.state))
    monkeypatch.setattr(cli, "time", SimpleNamespace(time=lambda: NOW, monotonic=lambda: 0))
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("fake", 10)
    monkeypatch.setattr(subprocess, "run", timeout)
    assert cli.main(["status"]) == 0
    assert "沒查到有沒有更新的 session" in capsys.readouterr().out


def test_c8_no_index(world, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(tmp_path / "missing"))
    assert cli.main(["status"]) == 3
    err = capsys.readouterr().err
    assert "沒有索引" in err and "no index yet" in err
    assert cli.main(["find", "word"]) == 3
    assert "沒有索引" not in capsys.readouterr().err


def test_c9_original_lines_and_order():
    s = snapshot()
    text = status.render(ev(s), s, blocked_line="blocked-not-indexed 1（notice）").splitlines()
    assert text[:10] == ["索引完整", "blocked-not-indexed 1（notice）", "nodes: 1", "unindexed_count: 0", "blocked_count: 0", "deleted_count: 0", f"last_run_at: {NOW}", "last_run_ok: 1", "index_scope: all", "index_scope_rule: -"]
    assert text[10].startswith("last_success all:")
    assert "只看本機，看不到還沒同步到本機的 session" in text[-1]


def test_c10_status_is_read_only_and_calls_allowed(world, monkeypatch, capsys):
    world.put(ULID_A, "original")
    world.put(ULID_B, "same")
    world.run()
    world.put(ULID_A, "updated", updated_at="new")
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(world.state))
    monkeypatch.setenv("MEMRECALL_AGORA_CMD", f"{sys.executable} {world.cli.cmd[1]}")
    monkeypatch.setattr(cli, "time", SimpleNamespace(time=lambda: NOW, monotonic=lambda: 0))
    before = hashlib.sha256(world.store.path.read_bytes()).digest()
    calls = len(world.calls())
    assert cli.main(["status"]) == 0
    assert hashlib.sha256(world.store.path.read_bytes()).digest() == before
    assert not (world.state / store.LOCK_NAME).exists()
    assert not (world.state / store.NEW_NAME).exists()
    assert world.calls()[calls:] == [list(LIST_PLAIN_ARGS), ["show", "session", "agora:" + ULID_A, "--local-only"]]
    assert "索引過期" in capsys.readouterr().out
    assert LIST_ARGS == ("search", "session", "--json", "--fingerprint", "--no-sync")


def test_c7_nonpositive_timeout_never_runs_subprocess(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("must not run a subprocess")
    monkeypatch.setattr(subprocess, "run", forbidden)
    with pytest.raises(Unavailable, match="budget exhausted"):
        AgoraCli().list_sessions(fingerprint=False, timeout=0)
