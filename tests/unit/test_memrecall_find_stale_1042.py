import _guard

import hashlib
import json
from pathlib import Path
import socket
import subprocess

import pytest

from memrecall import cli, retrieve, status, store
from _memrecall_world import world, ULID_A, ULID_B  # noqa: F401

NOW = 1_000_000


@pytest.fixture
def indexed(world):
    world.put(ULID_A, "needle " + "word " * 100 + "\n")
    world.run()
    world.store.set_meta("last_run_at", str(NOW))
    world.store.set_meta("last_run_ok", "1")
    return world


def finder(world, now=NOW):
    return retrieve.FtsGraph(world.store, clock=lambda: now)


def outputs(world, now=NOW):
    f = finder(world, now)
    return (f.find(retrieve.Query("needle")), f.neighbors(ULID_A))


def test_c1_boundaries_for_both_commands(indexed):
    for age, label in [(3600, "索引完整"), (86400, "索引完整"), (86401, "索引過期")]:
        for found in outputs(indexed, NOW + age):
            assert json.loads(retrieve.render_json(found))["index"] == label
            assert ("索引過期" in retrieve.render_text(found)) == (age > 86400)


def test_c2_invalid_metadata_and_unavailable(indexed):
    for stamp, ok in [(str(NOW), "0"), (str(NOW), "bad"), ("bad", "1"),
                      ("-1", "1"), ("１２３", "1"), (str(NOW + 1), "1"), ("9" * 100, "1")]:
        indexed.store.set_meta("last_run_at", stamp)
        indexed.store.set_meta("last_run_ok", ok)
        assert all(json.loads(retrieve.render_json(f))["index"] == "索引新鮮度未知" for f in outputs(indexed))
    indexed.store.db.execute("DELETE FROM meta WHERE key='last_run_ok'")
    assert outputs(indexed)[0].freshness == retrieve.FRESH_UNKNOWN
    indexed.store.db.execute("DELETE FROM meta WHERE key='last_run_at'")
    with pytest.raises(store.StateDirError):
        finder(indexed)
    indexed.store.set_meta("last_run_at", str(NOW))
    indexed.store.set_meta("last_run_ok", "0")
    indexed.store.db.execute("DELETE FROM nodes")
    with pytest.raises(store.StateDirError):
        finder(indexed)


def test_c3_labels_and_json_contract():
    for incomplete, freshness, expected in [
        (False, "ok", "索引完整"), (False, "stale", "索引過期"),
        (False, "unknown", "索引新鮮度未知"), (True, "ok", "索引不完整"),
        (True, "stale", "索引不完整；索引過期"), (True, "unknown", "索引不完整；索引新鮮度未知")]:
        doc = json.loads(retrieve.render_json(retrieve.Found((), incomplete, freshness=freshness)))
        assert doc["index"] == expected and doc["incomplete"] is incomplete
        assert set(doc) == {"index", "incomplete", "notice", "index_scope", "scoped", "cut", "results"}


def test_c4_header_order_and_empty_warnings(indexed, capsys):
    empty = retrieve.Found((), False, freshness=retrieve.FRESH_STALE)
    assert retrieve.render_text(empty) == (f"{status.INDEX_STALE}\n{retrieve.NOTICE}\n"
        "查詢沒有命中；索引可能缺漏，不能據此認定沒有相關結果（這不是記憶層故障）\n")
    for freshness in (retrieve.FRESH_STALE, retrieve.FRESH_UNKNOWN):
        for incomplete in (False, True):
            f = retrieve.Found((), incomplete, from_missing=ULID_B, index_scope="role:r", blocked_count=1, freshness=freshness)
            text = retrieve.render_text(f)
            lines = text.splitlines()
            warning = status.INDEX_STALE if freshness == retrieve.FRESH_STALE else status.INDEX_UNKNOWN
            assert lines[:2] == (["索引不完整", warning] if incomplete else [warning, retrieve.from_missing_line(ULID_B)])
            assert text.index(warning) < text.index("from-not-indexed") < text.index("blocked-not-indexed") < text.index("索引範圍") < text.index(retrieve.NOTICE)
            assert "不能據此認定沒有相關" in text
    for found in outputs(indexed, NOW + 86401):
        assert status.INDEX_STALE in retrieve.render_text(found)
    for args in (["find", "needle", "--from", ULID_B], ["neighbors", ULID_B]):
        assert cli._query(cli._parser().parse_args(args), indexed.store, clock=lambda: NOW + 86401) == 0
        out, err = capsys.readouterr()
        assert out.startswith(status.INDEX_STALE + "\nfrom-not-indexed")
        assert "不能據此認定沒有相關" in out and "from-not-indexed" in err


def test_c5_budget_counts_freshness(indexed):
    f = finder(indexed, NOW + 86401)
    found = f.find(retrieve.Query("needle", max_tokens=200))
    text = retrieve.render_text(found)
    assert status.INDEX_STALE in text and retrieve.tokens_of(text) <= 200
    assert json.loads(retrieve.render_json(found))["results"] == json.loads(retrieve.render_json(f.find(retrieve.Query("needle", max_tokens=200))))["results"]
    assert retrieve.tokens_of("\n".join(retrieve.header_lines(False, freshness=retrieve.FRESH_STALE))) > retrieve.tokens_of("\n".join(retrieve.header_lines(False)))
    hit = finder(indexed).find(retrieve.Query("needle")).hits[0]
    assert any(f._truncate([hit], retrieve.Query("needle", max_tokens=budget), 0, retrieve.FRESH_STALE).hits !=
               f._truncate([hit], retrieve.Query("needle", max_tokens=budget), 0, retrieve.FRESH_OK).hits
               for budget in range(200, 301))
    huge = retrieve.Found((), True, from_missing=ULID_B, index_scope="role:r", blocked_count=1,
                          freshness=retrieve.FRESH_STALE)
    assert status.INDEX_STALE in retrieve.render_text(huge)



def test_c6_read_only_no_external_calls_and_one_clock(indexed, monkeypatch, capsys):
    indexed.store.close()
    path = indexed.state / store.DB_NAME
    before = hashlib.sha256(path.read_bytes()).digest()
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("subprocess"))
    monkeypatch.setattr(socket.socket, "connect", lambda *a, **k: pytest.fail("network"))
    st = store.Store(indexed.state, readonly=True)
    for args in (["find", "needle", "--json"], ["neighbors", ULID_A, "--json"]):
        calls = []
        def clock():
            calls.append(1)
            return NOW
        assert cli._query(cli._parser().parse_args(args), st, clock=clock) == 0
        assert len(calls) == 1
        capsys.readouterr()
    st.close()
    assert hashlib.sha256(path.read_bytes()).digest() == before


def test_c7_skill_explains_warning_and_next_steps():
    text = (Path(__file__).resolve().parents[2] / "skills/session-recall/SKILL.md").read_text()
    section = text.split("10. ", 1)[1]
    for item in ("索引過期", "索引新鮮度未知", "查原文", "空結果不能回報成「沒有相關」", "memrecall status", "不自行重建索引"):
        assert item in section
    assert "才可能表示" in text
    assert "回報 `blocked-not-indexed N`" in text and "有 session 未索引全文" in text


def test_c8_dependency_and_shared_helper():
    from test_memrecall_deps import ALLOWED, _imports, SRC
    assert "status" in ALLOWED["retrieve"]
    assert any(name == "memrecall.status" for name, _ in _imports(SRC / "memrecall/retrieve.py"))
    assert not status.time_freshness(str(NOW), "1", now=NOW + 86400).stale
    assert status.time_freshness(str(NOW), "1", now=NOW + 86401).stale
