import _guard  # noqa: F401

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agora import cli as agora_cli
from agora import fingerprint, header as h, store as agora_store
from memrecall import cli as mr_cli
from memrecall import indexer, status, store as mr_store
from memrecall.agora_cli import AgoraCli


def _ulid(n: int) -> str:
    return f"01K0000000000000000000{n:04d}"


def _write_session_md(base: Path, ulid: str, body: str, *, agent: str = "claude", title: str = "t") -> Path:
    doc = (
        "---\n"
        f"title: {title}\n"
        "agora:\n"
        f"  header: {h.HEADER_VERSION}\n"
        "  created_at: 2026-01-01T00:00:00Z\n"
        "  updated_at: 2026-01-01T00:00:00Z\n"
        "  source:\n"
        f"    agent: {agent}\n"
        f"    session_id: s-{ulid}\n"
        "---\n"
        f"{body}"
    )
    path = base / ulid / "session.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc, encoding="utf-8")
    return path


def _make_agora_env(tmp_path: Path) -> tuple[agora_store.Paths, dict]:
    paths = agora_store.Paths.from_env()
    paths.mirror.mkdir(parents=True, exist_ok=True)
    paths.outbox.mkdir(parents=True, exist_ok=True)
    paths.cache.mkdir(parents=True, exist_ok=True)
    hdr = {
        "title": "t",
        "agora": {
            "header": h.HEADER_VERSION,
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
            "source": {"agent": "claude", "session_id": "s-1"},
        },
    }
    return paths, hdr


def _index_session_in_agora(paths: agora_store.Paths, ulid: str, path: Path) -> None:
    idx = agora_store.Index(paths)
    agora_store.index_file(idx, path)


# --- C-1: cache hit skips reading the file when unchanged and past racy window ---

def test_c1_cache_hit_skips_read_and_matches_fingerprint(monkeypatch, tmp_path):
    paths, hdr = _make_agora_env(tmp_path)
    ulid = _ulid(1)
    p = _write_session_md(paths.mirror, ulid, "hello world\n")
    _index_session_in_agora(paths, ulid, p)
    monkeypatch.setattr(fingerprint, "FINGERPRINT_RACY_S", 0.0)
    reads = 0
    real_read_bytes = Path.read_bytes

    def counting_read(self):
        nonlocal reads
        if self.name == "session.md":
            reads += 1
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", counting_read)

    c1 = fingerprint.RowFingerprints(paths)
    fp1 = c1.get(ulid, hdr)
    c1.flush()
    assert fp1 is not None and fp1.startswith("sha256:")
    assert reads == 1

    c2 = fingerprint.RowFingerprints(paths)
    fp2 = c2.get(ulid, hdr)
    assert fp2 == fp1
    assert reads == 1


# --- C-2: any content/location change invalidates cache ---

def test_c2_atomic_replace_invalidates_cache(monkeypatch, tmp_path):
    paths, hdr = _make_agora_env(tmp_path)
    ulid = _ulid(2)
    p = _write_session_md(paths.mirror, ulid, "version 1\n")
    monkeypatch.setattr(fingerprint, "FINGERPRINT_RACY_S", 0.0)
    c = fingerprint.RowFingerprints(paths)
    fp1 = c.get(ulid, hdr)
    c.flush()

    tmp_p = p.with_suffix(".tmp")
    tmp_p.write_text(p.read_text(encoding="utf-8").replace("version 1", "version 2"), encoding="utf-8")
    os.replace(tmp_p, p)

    fp2 = fingerprint.RowFingerprints(paths).get(ulid, hdr)
    assert fp2 != fp1


def test_c2_inplace_same_size_same_mtime_invalidates_cache(monkeypatch, tmp_path):
    paths, hdr = _make_agora_env(tmp_path)
    ulid = _ulid(3)
    p = _write_session_md(paths.mirror, ulid, "aaaa\n")
    monkeypatch.setattr(fingerprint, "FINGERPRINT_RACY_S", 0.0)
    st_before = os.stat(p)
    c = fingerprint.RowFingerprints(paths)
    fp1 = c.get(ulid, hdr)
    c.flush()

    time.sleep(0.05)  # avoid filesystem ctime tick granularity
    text = p.read_text(encoding="utf-8").replace("aaaa", "bbbb")
    p.write_text(text, encoding="utf-8")
    os.utime(p, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))

    fp2 = fingerprint.RowFingerprints(paths).get(ulid, hdr)
    assert fp2 != fp1


def test_c2_outbox_appear_and_disappear_invalidates_cache(monkeypatch, tmp_path):
    paths, hdr = _make_agora_env(tmp_path)
    ulid = _ulid(4)
    _write_session_md(paths.mirror, ulid, "mirror body\n")
    monkeypatch.setattr(fingerprint, "FINGERPRINT_RACY_S", 0.0)
    c = fingerprint.RowFingerprints(paths)
    fp_mirror = c.get(ulid, hdr)
    c.flush()

    out_p = _write_session_md(paths.outbox, ulid, "outbox body\n")
    c2 = fingerprint.RowFingerprints(paths)
    fp_outbox = c2.get(ulid, hdr)
    c2.flush()
    assert fp_outbox != fp_mirror

    out_p.unlink()
    fp_back = fingerprint.RowFingerprints(paths).get(ulid, hdr)
    assert fp_back == fp_mirror


# --- C-3: racy ctime or stat change mid-read is not cached ---

def test_c3_racy_ctime_is_not_cached(tmp_path):
    paths, hdr = _make_agora_env(tmp_path)
    ulid = _ulid(5)
    _write_session_md(paths.mirror, ulid, "fresh body\n")
    now_t = time.time()
    c = fingerprint.RowFingerprints(paths, now=lambda: now_t)
    fp1 = c.get(ulid, hdr)
    c.flush()
    assert fp1 is not None
    assert not c.path.exists()


def test_c3_stat_changed_mid_read_is_not_cached(monkeypatch, tmp_path):
    paths, hdr = _make_agora_env(tmp_path)
    ulid = _ulid(6)
    p = _write_session_md(paths.mirror, ulid, "orig\n")
    monkeypatch.setattr(fingerprint, "FINGERPRINT_RACY_S", 0.0)
    real_read_bytes = Path.read_bytes

    def mutating_read(self):
        data = real_read_bytes(self)
        if self == p:
            tmp_p = p.with_suffix(".tmp")
            tmp_p.write_text(p.read_text(encoding="utf-8").replace("orig", "mod!"), encoding="utf-8")
            os.replace(tmp_p, p)
        return data

    monkeypatch.setattr(Path, "read_bytes", mutating_read)
    c = fingerprint.RowFingerprints(paths)
    c.get(ulid, hdr)
    c.flush()
    assert not c.path.exists()


# --- C-4: missing, corrupt JSON, unwritable cache fail open ---

def test_c4_missing_corrupt_unwritable_cache(monkeypatch, tmp_path):
    paths, hdr = _make_agora_env(tmp_path)
    ulid = _ulid(7)
    p = _write_session_md(paths.mirror, ulid, "body\n")
    monkeypatch.setattr(fingerprint, "FINGERPRINT_RACY_S", 0.0)
    expected = fingerprint.row_fingerprint(paths, ulid, hdr)

    # missing
    assert fingerprint.RowFingerprints(paths).get(ulid, hdr) == expected

    # corrupt JSON
    cache_file = paths.cache / fingerprint.FINGERPRINT_CACHE_FILE
    cache_file.write_text("{not valid json", encoding="utf-8")
    assert fingerprint.RowFingerprints(paths).get(ulid, hdr) == expected

    # unwritable
    def boom(*a, **k):
        raise OSError(13, "permission denied")
    monkeypatch.setattr(agora_store, "write_atomic", boom)
    c = fingerprint.RowFingerprints(paths)
    assert c.get(ulid, hdr) == expected
    c.flush()  # must not raise


# --- C-5: periodic flush preserves progress when interrupted ---

def test_c5_periodic_flush_keeps_progress_on_error(monkeypatch, tmp_path):
    paths, hdr = _make_agora_env(tmp_path)
    monkeypatch.setattr(fingerprint, "FINGERPRINT_RACY_S", 0.0)
    monkeypatch.setattr(fingerprint, "FINGERPRINT_FLUSH_EVERY", 1)
    for i in (1, 2, 3):
        _write_session_md(paths.mirror, _ulid(10 + i), f"body {i}\n")

    c = fingerprint.RowFingerprints(paths)
    assert c.get(_ulid(11), hdr) is not None
    assert c.get(_ulid(12), hdr) is not None

    real_content_fp = fingerprint.content_fingerprint

    def boom(h_doc, body):
        raise RuntimeError("boom on 3rd")
    monkeypatch.setattr(fingerprint, "content_fingerprint", boom)
    with pytest.raises(RuntimeError):
        c.get(_ulid(13), hdr)
    monkeypatch.setattr(fingerprint, "content_fingerprint", real_content_fp)

    saved = json.loads(c.path.read_text(encoding="utf-8"))
    assert len(saved["entries"]) == 2


# --- C-6: version mismatch discards entire cache ---

def test_c6_version_mismatch_recomputes(monkeypatch, tmp_path):
    paths, hdr = _make_agora_env(tmp_path)
    ulid = _ulid(20)
    _write_session_md(paths.mirror, ulid, "body\n")
    monkeypatch.setattr(fingerprint, "FINGERPRINT_RACY_S", 0.0)

    c1 = fingerprint.RowFingerprints(paths)
    c1.get(ulid, hdr)
    c1.flush()

    data = json.loads(c1.path.read_text(encoding="utf-8"))
    data["version"]["fingerprint_reading_rev"] = 999
    c1.path.write_text(json.dumps(data), encoding="utf-8")

    reads = 0
    real_read_bytes = Path.read_bytes

    def counting_read(self):
        nonlocal reads
        if self.name == "session.md":
            reads += 1
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", counting_read)
    fingerprint.RowFingerprints(paths).get(ulid, hdr)
    assert reads == 1


# --- C-7: Index.search omits body column when no text filter and snippets=False ---

def test_c7_search_without_snippets_omits_body(tmp_path):
    paths, _hdr = _make_agora_env(tmp_path)
    ulid = _ulid(30)
    p = _write_session_md(paths.mirror, ulid, "some long body\n")
    _index_session_in_agora(paths, ulid, p)
    idx = agora_store.Index(paths)
    sqls = []
    idx.db.set_trace_callback(sqls.append)
    hits = idx.search([], snippets=False)
    assert len(hits) == 1
    assert hits[0][2] == ""
    select_sqls = [s for s in sqls if "FROM sessions" in s]
    assert select_sqls and "body" not in select_sqls[0]


# --- C-8 & C-9: upsert_node / set_refs skip unchanged writes ---

def _make_mr_store(monkeypatch, tmp_path: Path) -> mr_store.Store:
    state = tmp_path / "mr-state"
    monkeypatch.setattr(mr_store, "FORBIDDEN_ROOTS", (str(tmp_path / "forbidden"),))
    return mr_store.Store(state, create=True)


def test_c8_zero_change_total_changes_independent_of_n(monkeypatch, tmp_path):
    def changes_for(n: int) -> int:
        st = _make_mr_store(monkeypatch, tmp_path / f"n{n}")
        for i in range(n):
            u = _ulid(100 + i)
            st.upsert_node(u, title=f"t{i}", tags="[]", roles=["r1"], state="active", list_fp="fp1")
            st.set_refs(u, "body", [("ticket", f"#{i}", "ev")])
        before = st.db.total_changes
        for i in range(n):
            u = _ulid(100 + i)
            st.upsert_node(u, title=f"t{i}", tags="[]", roles=["r1"], state="active", list_fp="fp1")
            st.set_refs(u, "body", [("ticket", f"#{i}", "ev")])
        delta = st.db.total_changes - before
        st.close()
        return delta

    assert changes_for(3) == changes_for(30) == 0


def test_c9_single_field_changes_still_write(monkeypatch, tmp_path):
    st = _make_mr_store(monkeypatch, tmp_path)
    u = _ulid(200)
    st.upsert_node(u, title="old", tags='["a"]', roles=["r1"], state="active", list_fp="fp1")
    st.set_refs(u, "body", [("ticket", "#1", "ev1")])

    st.upsert_node(u, title="new", tags='["a"]', roles=["r1"], state="active", list_fp="fp1")
    assert st.node(u)["title"] == "new"

    st.upsert_node(u, title="new", tags='["b"]', roles=["r1"], state="active", list_fp="fp1")
    assert st.node(u)["tags"] == '["b"]'

    st.upsert_node(u, title="new", tags='["b"]', roles=["r2"], state="active", list_fp="fp1")
    assert st.roles_of(u) == {"r2"}

    st.set_refs(u, "body", [("ticket", "#2", "ev2")])
    rows = st.db.execute("SELECT kind, target, evidence FROM refs WHERE src=?", (u,)).fetchall()
    assert [(r[0], r[1], r[2]) for r in rows] == [("ticket", "#2", "ev2")]
    st.close()


# --- C-10: IndexLock.acquire waits until released ---

def test_c10_second_lock_waits_for_release(monkeypatch, tmp_path):
    state = tmp_path / "lock-wait"
    state.mkdir()
    holder = subprocess.Popen(
        [
            sys.executable, "-c",
            "import sys, time; from pathlib import Path; from memrecall.store import IndexLock; "
            "lk = IndexLock(Path(sys.argv[1])); assert lk.acquire(); "
            "print('ready', flush=True); time.sleep(0.3); lk.release()",
            str(state),
        ],
        stdout=subprocess.PIPE, text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "ready"
        lk2 = mr_store.IndexLock(state)
        assert lk2.acquire(wait_s=5.0) is True
        lk2.release()
    finally:
        holder.wait(timeout=10)


# --- C-12, C-13, C-14: unfinished marker and status ---

def test_c12_c13_c14_open_marker_and_status(monkeypatch, tmp_path):
    state = tmp_path / "mr-open"
    monkeypatch.setattr(mr_store, "FORBIDDEN_ROOTS", (str(tmp_path / "forbidden"),))
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(state))

    lk = mr_store.IndexLock(state)
    assert lk.acquire(wait_s=0) is True
    lk.mark_open()
    assert mr_store.IndexLock.unfinished(state) is True

    # C-14: status is not blocked when lock is held and open marker is set
    st = mr_store.Store(state, create=True)
    st.set_meta("last_run_at", str(int(time.time())))
    st.set_meta("last_run_ok", "1")
    st.close()

    snap = status.IndexSnapshot(
        counts={"nodes": 0, "unindexed": 0, "blocked": 0, "deleted": 0},
        last_run_at=str(int(time.time())),
        last_run_ok="open",
        index_scope="all",
        index_scope_rule="-",
        nodes={},
        deleted_bridges={},
    )
    rep = status.evaluate(snap, status.StatusPlan(True, 0, ()), now=time.time())
    assert rep.headline != "索引完整"
    assert any("沒跑完或還在跑" in line for line in rep.time_lines)

    # C-13: mark_done clears the marker
    lk.mark_done()
    assert mr_store.IndexLock.unfinished(state) is False
    lk.release()


# --- C-15: real agora CLI + fake Drive ---

def test_c15_real_agora_cli_refetch_only_when_changed(monkeypatch, tmp_path):
    from memrecall import scope as mr_scope

    fake_rclone = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"
    remote = tmp_path / "remote"
    (remote / "root" / "sessions").mkdir(parents=True)
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f'#!/bin/sh\nexec {sys.executable} {fake_rclone} "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)

    paths = agora_store.Paths.from_env()
    paths.config.mkdir(parents=True, exist_ok=True)
    (paths.config / "config.json").write_text(json.dumps({"folders": {"agora": "root"}}), encoding="utf-8")
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    monkeypatch.setattr(mr_store, "FORBIDDEN_ROOTS", (str(tmp_path / "forbidden"),))

    ulid = h.new_ulid()
    hdr = {
        "type": "Session",
        "title": "c15",
        "description": "c15 test",
        "tags": ["role:impl"],
        "id": f"agora:{ulid}",
        "refs": [],
        "case": None,
        "agora": {
            "header": h.HEADER_VERSION,
            "created_at": "2026-10-01T09:00:00Z",
            "updated_at": "2026-10-20T09:00:00Z",
            "relation": "import",
            "parents": [],
            "source": {"agent": "opencode", "session_id": f"ses_{ulid}", "created_at": "2026-10-01T09:00:00Z"},
        },
    }
    folder = agora_store.stage(paths, hdr, "## user\nhello v1\n", b'{"x": 1}')
    agora_store.remember(paths, folder)
    assert agora_store.upload_batch(agora_store.Drive(paths), paths) == []

    st = mr_store.Store(tmp_path / "mr-c15", create=True)
    cli = AgoraCli([sys.executable, "-m", "agora.cli"], timeout=60)
    sc = mr_scope.from_args([], [], True)

    r1 = indexer.run_index(st, cli, scope=sc, max_show=10)
    assert r1.listed and r1.fetched == 1

    # unchanged -> fetched: 0
    r2 = indexer.run_index(st, cli, scope=sc, max_show=10)
    assert r2.listed and r2.fetched == 0

    # modified -> fetched: 1
    doc = paths.mirror / ulid / "session.md"
    tmp_doc = doc.with_suffix(".tmp")
    tmp_doc.write_text(doc.read_text(encoding="utf-8").replace("hello v1", "hello v2"), encoding="utf-8")
    os.replace(tmp_doc, doc)
    agora_store.remember(paths, paths.mirror / ulid)

    r3 = indexer.run_index(st, cli, scope=sc, max_show=10)
    assert r3.listed and r3.fetched == 1
    st.close()

