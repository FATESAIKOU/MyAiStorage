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

    from types import SimpleNamespace
    real_stat = os.stat
    bumped = SimpleNamespace(
        st_dev=st_before.st_dev, st_ino=st_before.st_ino, st_size=st_before.st_size,
        st_mtime_ns=st_before.st_mtime_ns, st_ctime_ns=st_before.st_ctime_ns + 1_000_000_000,
    )
    text = p.read_text(encoding="utf-8").replace("aaaa", "bbbb")
    p.write_text(text, encoding="utf-8")
    os.utime(p, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))

    monkeypatch.setattr(os, "stat", lambda path, *a, **k: bumped if Path(path) == p else real_stat(path, *a, **k))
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
    now_t = (paths.mirror / ulid / "session.md").stat().st_ctime + fingerprint.FINGERPRINT_RACY_S / 2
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
            "import sys; from pathlib import Path; from memrecall.store import IndexLock; "
            "lk = IndexLock(Path(sys.argv[1])); assert lk.acquire(); "
            "print('ready', flush=True); sys.stdin.readline(); lk.release()",
            str(state),
        ],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "ready"
        released = False
        real_sleep = mr_store.time.sleep

        def signal_release(_dt):
            nonlocal released
            if not released:
                released = True
                holder.stdin.write("go\n")
                holder.stdin.flush()
                holder.wait(timeout=10)

        monkeypatch.setattr(mr_store.time, "sleep", signal_release)
        lk2 = mr_store.IndexLock(state)
        assert lk2.acquire(wait_s=5.0) is True
        assert released is True
        lk2.release()
    finally:
        if holder.poll() is None:
            holder.stdin.close()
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


# --- r1 review fixes ---

def test_r1_mark_open_does_not_truncate_existing_open(monkeypatch, tmp_path):
    state = tmp_path / "mr-r1-open"
    lk = mr_store.IndexLock(state)
    assert lk.acquire(wait_s=0) is True
    calls = []
    real_ftruncate = os.ftruncate

    def spy_ftruncate(fd, length):
        calls.append(length)
        return real_ftruncate(fd, length)

    monkeypatch.setattr(os, "ftruncate", spy_ftruncate)
    lk.mark_open()
    assert calls == []
    assert (state / mr_store.LOCK_NAME).read_bytes() == b"open\n"
    lk.mark_done()
    assert calls == [0]
    assert mr_store.IndexLock.unfinished(state) is False
    lk.release()


def test_r1_outbox_permission_error_propagates_and_missing_after_stat(monkeypatch, tmp_path):
    paths, hdr = _make_agora_env(tmp_path)
    ulid = _ulid(50)
    out_p = _write_session_md(paths.outbox, ulid, "outbox body\n")
    mirror_p = _write_session_md(paths.mirror, ulid, "mirror body\n")
    real_stat = os.stat

    def perm_stat(path, *a, **k):
        if Path(path) == out_p:
            raise PermissionError(13, "denied")
        return real_stat(path, *a, **k)

    monkeypatch.setattr(os, "stat", perm_stat)
    with pytest.raises(PermissionError):
        fingerprint.RowFingerprints(paths).get(ulid, hdr)

    monkeypatch.setattr(os, "stat", real_stat)
    real_read_bytes = Path.read_bytes

    def vanish_outbox(self):
        if self == out_p:
            raise FileNotFoundError("vanished")
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", vanish_outbox)
    # outbox vanishes after stat -> falls back to mirror fingerprint
    mirror_hdr, mirror_body = h.split_document(mirror_p.read_text(encoding="utf-8"))
    expected_mirror = fingerprint.content_fingerprint(mirror_hdr, mirror_body)
    assert fingerprint.RowFingerprints(paths).get(ulid, hdr) == expected_mirror

    def vanish_both(self):
        if self in (out_p, mirror_p):
            raise FileNotFoundError("vanished")
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", vanish_both)
    assert fingerprint.RowFingerprints(paths).get(ulid, hdr) is None


def test_r1_invalid_cached_fp_format_recomputes(monkeypatch, tmp_path):
    paths, hdr = _make_agora_env(tmp_path)
    ulid = _ulid(51)
    _write_session_md(paths.mirror, ulid, "valid body\n")
    monkeypatch.setattr(fingerprint, "FINGERPRINT_RACY_S", 0.0)
    expected = fingerprint.row_fingerprint(paths, ulid, hdr)

    c1 = fingerprint.RowFingerprints(paths)
    c1.get(ulid, hdr)
    c1.flush()

    data = json.loads(c1.path.read_text(encoding="utf-8"))
    data["entries"][ulid]["fp"] = "not-a-sha256"
    c1.path.write_text(json.dumps(data), encoding="utf-8")

    reads = 0
    real_read_bytes = Path.read_bytes

    def counting_read(self):
        nonlocal reads
        if self.name == "session.md":
            reads += 1
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", counting_read)
    got = fingerprint.RowFingerprints(paths).get(ulid, hdr)
    assert got == expected
    assert reads == 1


def test_r1_set_refs_evidence_only_change_updates_db(monkeypatch, tmp_path):
    st = _make_mr_store(monkeypatch, tmp_path / "r1-refs")
    u = _ulid(52)
    st.upsert_node(u, title="t", tags="[]", roles=["r1"], state="active", list_fp="fp1")
    st.set_refs(u, "body", [("ticket", "#99", "old-ev")])
    st.set_refs(u, "body", [("ticket", "#99", "new-ev")])
    rows = st.db.execute("SELECT kind, target, evidence FROM refs WHERE src=? AND part='body'", (u,)).fetchall()
    assert [(r[0], r[1], r[2]) for r in rows] == [("ticket", "#99", "new-ev")]
    st.close()


def test_r1_mark_done_failure_exits_3_and_keeps_open(monkeypatch, tmp_path, capsys):
    from memrecall import scope as mr_scope

    state = tmp_path / "mr-r1-done"
    monkeypatch.setattr(mr_store, "FORBIDDEN_ROOTS", (str(tmp_path / "forbidden"),))
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(state))

    class FakeAgora:
        def __init__(self):
            pass

    monkeypatch.setattr(mr_cli, "AgoraCli", FakeAgora)
    monkeypatch.setattr(
        indexer,
        "run_index",
        lambda st, agora, scope, max_show: indexer.IndexResult(
            listed=True, fetched=0, unindexed=[], deferred=0, blocked=[], deleted=[], in_scope=0, descoped=0
        ),
    )

    def boom(self):
        raise mr_store.StateDirError("cannot clear the index lock: OSError")

    monkeypatch.setattr(mr_store.IndexLock, "mark_done", boom)
    rc = mr_cli.main(["index", "--all"])
    err = capsys.readouterr().err
    assert rc == 3
    assert "cannot clear the index lock" in err
    assert "Traceback" not in err
    assert mr_store.IndexLock.unfinished(state) is True


def test_r2_c12_c13_c14_real_cli_sigkill_and_list_fail(tmp_path):
    state = tmp_path / "mr-r2-cli"
    ready_file = tmp_path / "listing-ready"
    mode_file = tmp_path / "agora-mode"
    mode_file.write_text("block", encoding="utf-8")

    fake_agora = tmp_path / "fake_agora.py"
    fake_agora.write_text(
        "import json, sys, time\n"
        "from pathlib import Path\n"
        f"ready = Path({str(ready_file)!r})\n"
        f"mode = Path({str(mode_file)!r}).read_text(encoding='utf-8').strip()\n"
        "if 'search' in sys.argv:\n"
        "    if mode == 'block':\n"
        "        ready.write_text('ready', encoding='utf-8')\n"
        "        sys.stdin.read()\n"
        "    elif mode == 'fail':\n"
        "        print('boom', file=sys.stderr)\n"
        "        sys.exit(1)\n"
        "    else:\n"
        "        print(json.dumps([]))\n"
        "        sys.exit(0)\n"
        "print('{}')\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["MEMRECALL_STATE_DIR"] = str(state)
    env["MEMRECALL_AGORA_CMD"] = f"{sys.executable} {fake_agora}"
    runner = (
        f"import sys; from memrecall import cli, store; "
        f"store.FORBIDDEN_ROOTS = ({str(tmp_path / 'forbidden')!r},); "
        f"sys.exit(cli.main(sys.argv[1:]))"
    )

    # C-12: SIGKILL during listing leaves open marker; status reports it
    proc = subprocess.Popen(
        [sys.executable, "-c", runner, "index", "--all"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
    )
    try:
        deadline = time.monotonic() + 10.0
        while not ready_file.exists():
            if proc.poll() is not None:
                pytest.fail(f"index exited early: {proc.stderr.read().decode()}")
            if time.monotonic() > deadline:
                pytest.fail("fake agora never signalled ready")
            time.sleep(0.01)
        os.kill(proc.pid, signal.SIGKILL)
    finally:
        proc.wait(timeout=10)

    assert mr_store.IndexLock.unfinished(state) is True
    mode_file.write_text("ok", encoding="utf-8")
    st1 = subprocess.run([sys.executable, "-c", runner, "status"], capture_output=True, text=True, env=env)
    assert st1.returncode == 0
    assert not st1.stdout.startswith("索引完整")
    assert "沒跑完或還在跑" in st1.stdout
    assert "last_run_ok: open" in st1.stdout

    # C-13a: successful round clears the marker
    idx_ok = subprocess.run([sys.executable, "-c", runner, "index", "--all"], capture_output=True, text=True, env=env)
    assert idx_ok.returncode == 0
    assert mr_store.IndexLock.unfinished(state) is False
    st2 = subprocess.run([sys.executable, "-c", runner, "status"], capture_output=True, text=True, env=env)
    assert st2.returncode == 0
    assert "沒跑完或還在跑" not in st2.stdout

    # C-13b: list failure returns exit 3, clears open marker, status reports failed
    mode_file.write_text("fail", encoding="utf-8")
    idx_fail = subprocess.run([sys.executable, "-c", runner, "index", "--all"], capture_output=True, text=True, env=env)
    assert idx_fail.returncode == 3
    assert mr_store.IndexLock.unfinished(state) is False
    mode_file.write_text("ok", encoding="utf-8")
    st3 = subprocess.run([sys.executable, "-c", runner, "status"], capture_output=True, text=True, env=env)
    assert st3.returncode == 0
    assert "最近一輪失敗" in st3.stdout


# --- C-16..C-21: #1045 4.1b scoped two-step listing ---

def test_c16_scoped_run_uses_plain_list_then_ids_file(monkeypatch, tmp_path):
    from memrecall import scope as mr_scope

    u_in, u_out, u_outbox, u_missing = _ulid(301), _ulid(302), _ulid(303), _ulid(304)
    calls = []

    class RecordingAgora:
        def list_sessions(self, *, fingerprint=True, timeout=None):
            calls.append(("list", fingerprint))
            return [
                {"id": f"agora:{u_in}", "tags": ["role:r1"], "parents": [], "updated_at": "2026-01-01T00:00:00Z", "in_outbox": False, "missing_in_cloud": False},
                {"id": f"agora:{u_out}", "tags": ["role:r2"], "parents": [], "updated_at": "2026-01-01T00:00:00Z", "in_outbox": False, "missing_in_cloud": False},
                {"id": f"agora:{u_outbox}", "tags": ["role:r1"], "parents": [], "updated_at": "2026-01-01T00:00:00Z", "in_outbox": True, "missing_in_cloud": False},
                {"id": f"agora:{u_missing}", "tags": ["role:r1"], "parents": [], "updated_at": "2026-01-01T00:00:00Z", "in_outbox": False, "missing_in_cloud": True},
            ]

        def list_fingerprints(self, ulids, *, timeout=None):
            calls.append(("fp", list(ulids)))
            return {u_in: "sha256:" + "a" * 64}

        def show_session(self, agora_id, *, timeout=None):
            return ({"title": "t", "tags": ["role:r1"], "agora": {"header": 2, "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z"}}, "body\n")

    class NoHitCredScan:
        def scan(self, text):
            return {}

    st = _make_mr_store(monkeypatch, tmp_path / "c16")
    res = indexer.run_index(st, RecordingAgora(), scope=mr_scope.from_args(["r1"], [], False), max_show=10, credscan=NoHitCredScan())
    assert res.listed is True
    assert calls == [("list", False), ("fp", [u_in])]
    st.close()


def test_c17_agora_search_ids_file_validation_and_subset(tmp_path):
    paths, _hdr = _make_agora_env(tmp_path)
    u1, u2, u_missing = _ulid(311), _ulid(312), _ulid(313)
    p1 = _write_session_md(paths.mirror, u1, "body 1\n")
    p2 = _write_session_md(paths.mirror, u2, "body 2\n")
    _index_session_in_agora(paths, u1, p1)
    _index_session_in_agora(paths, u2, p2)

    idx = agora_store.Index(paths)
    hits = idx.search([], snippets=False, ulids=[u1, u_missing])
    assert [u for u, _h, _s in hits] == [u1]

    # invalid ULID via CLI returns exit 1 (EXIT_INPUT)
    r_bad = subprocess.run(
        [sys.executable, "-m", "agora.cli", "search", "session", "--json", "--fingerprint", "--no-sync", "--ids-file", "-"],
        input="not-a-ulid\n", capture_output=True, text=True,
    )
    assert r_bad.returncode == 1

    # non-empty valid subset via CLI
    r_ok = subprocess.run(
        [sys.executable, "-m", "agora.cli", "search", "session", "--json", "--fingerprint", "--no-sync", "--ids-file", "-"],
        input=f"{u1}\n{u_missing}\n", capture_output=True, text=True,
    )
    assert r_ok.returncode == 0
    rows = json.loads(r_ok.stdout)
    assert [r["id"] for r in rows] == [f"agora:{u1}"]


def test_c18_is_allowed_only_exact_list_ids_args():
    from memrecall import agora_cli as mr_agora
    assert mr_agora._is_allowed(mr_agora.LIST_IDS_ARGS) is True
    assert mr_agora._is_allowed(("search", "session", "--json", "--fingerprint", "--no-sync", "--ids-file", "/tmp/x")) is False
    assert mr_agora._is_allowed(("search", "session", "--json", "--fingerprint", "--ids-file", "-")) is False
    assert mr_agora._is_allowed(("search", "session", "--json", "--fingerprint", "--no-sync", "--strict", "--ids-file", "-")) is False


def test_c19_two_step_race_does_not_delete_or_trust_updated_at(monkeypatch, tmp_path):
    from memrecall import scope as mr_scope

    u_keep, u_drop, u_extra = _ulid(321), _ulid(322), _ulid(323)

    class RaceAgora:
        def __init__(self, first=False):
            self.first = first

        def list_sessions(self, *, fingerprint=True, timeout=None):
            return [
                {"id": f"agora:{u_keep}", "tags": ["role:r1"], "parents": [], "updated_at": "2026-01-01T00:00:00Z", "in_outbox": False, "missing_in_cloud": False},
                {"id": f"agora:{u_drop}", "tags": ["role:r1"], "parents": [], "updated_at": "2026-01-01T00:00:00Z", "in_outbox": False, "missing_in_cloud": False},
            ]

        def list_fingerprints(self, ulids, *, timeout=None):
            if self.first:
                return {u_keep: "sha256:" + "1" * 64, u_drop: "sha256:" + "2" * 64}
            # Step 2 adds u_extra, drops u_drop
            return {u_keep: "sha256:" + "1" * 64, u_extra: "sha256:" + "3" * 64}

        def show_session(self, agora_id, *, timeout=None):
            return ({"title": "t", "tags": ["role:r1"], "agora": {"header": 2, "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-01T00:00:00Z"}}, "body\n")

    class NoHitCredScan:
        def scan(self, text):
            return {}

    st = _make_mr_store(monkeypatch, tmp_path / "c19")
    sc = mr_scope.from_args(["r1"], [], False)
    r1 = indexer.run_index(st, RaceAgora(first=True), scope=sc, max_show=10, credscan=NoHitCredScan())
    assert r1.fetched == 2

    r2 = indexer.run_index(st, RaceAgora(first=False), scope=sc, max_show=0, credscan=NoHitCredScan())
    assert st.node(u_extra) is None              # Step 2 extra ignored
    assert st.node(u_drop)["state"] != "deleted" # Step 2 missing must not delete
    assert st.node(u_drop)["state"] == "unindexed" # must not fall back to updated_at
    st.close()


def test_c20_all_uses_single_call_and_empty_scope_skips_step2(monkeypatch, tmp_path):
    from memrecall import scope as mr_scope

    calls = []

    class RecordingAgora:
        def list_sessions(self, *, fingerprint=True, timeout=None):
            calls.append(("list", fingerprint))
            return []

        def list_fingerprints(self, ulids, *, timeout=None):
            calls.append(("fp", list(ulids)))
            return {}

    class NoHitCredScan:
        def scan(self, text):
            return {}

    st = _make_mr_store(monkeypatch, tmp_path / "c20-all")
    indexer.run_index(st, RecordingAgora(), scope=mr_scope.from_args([], [], True), max_show=10, credscan=NoHitCredScan())
    assert calls == [("list", True)]
    st.close()

    calls.clear()
    st2 = _make_mr_store(monkeypatch, tmp_path / "c20-empty")
    indexer.run_index(st2, RecordingAgora(), scope=mr_scope.from_args(["r1"], [], False), max_show=10, credscan=NoHitCredScan())
    assert calls == [("list", False)]
    st2.close()


def test_c21_old_agora_without_ids_file_fails_closed(monkeypatch, tmp_path):
    from memrecall import scope as mr_scope
    from memrecall.agora_cli import Unavailable

    u1 = _ulid(331)

    class OldAgora:
        def list_sessions(self, *, fingerprint=True, timeout=None):
            return [{"id": f"agora:{u1}", "tags": ["role:r1"], "parents": [], "updated_at": "2026-01-01T00:00:00Z", "in_outbox": False, "missing_in_cloud": False}]

        def list_fingerprints(self, ulids, *, timeout=None):
            raise Unavailable("agora search exited 2")

    class NoHitCredScan:
        def scan(self, text):
            return {}

    st = _make_mr_store(monkeypatch, tmp_path / "c21")
    st.upsert_node(u1, title="keep-me", tags='["role:r1"]', roles=["r1"], state="active", list_fp="fp1")
    st.set_refs(u1, "body", [("ticket", "#1", "ev1")])
    res = indexer.run_index(st, OldAgora(), scope=mr_scope.from_args(["r1"], [], False), max_show=10, credscan=NoHitCredScan())
    assert res.listed is False
    assert st.get_meta("last_run_ok") == "0"
    assert st.node(u1)["title"] == "keep-me"
    assert st.node(u1)["state"] == "active"
    rows = st.db.execute("SELECT kind, target, evidence FROM refs WHERE src=?", (u1,)).fetchall()
    assert [(r[0], r[1], r[2]) for r in rows] == [("ticket", "#1", "ev1")]
    st.close()


# --- r4 tests ---

def test_r4_ids_file_rejects_missing_flags_and_text_query(tmp_path):
    _make_agora_env(tmp_path)
    r_no_fp = subprocess.run(
        [sys.executable, "-m", "agora.cli", "search", "session", "--json", "--no-sync", "--ids-file", "-"],
        input="", capture_output=True, text=True,
    )
    assert r_no_fp.returncode == 1
    assert "--ids-file" in r_no_fp.stderr

    r_text = subprocess.run(
        [sys.executable, "-m", "agora.cli", "search", "session", "--json", "--fingerprint", "--no-sync",
         "--filter", "text~=hello", "--ids-file", "-"],
        input="", capture_output=True, text=True,
    )
    assert r_text.returncode == 1
    assert "text" in r_text.stderr

    r_non_search = subprocess.run(
        [sys.executable, "-m", "agora.cli", "show", "session", _ulid(1), "--local-only", "--ids-file", "-"],
        input="", capture_output=True, text=True,
    )
    assert r_non_search.returncode == 1
    assert "--ids-file" in r_non_search.stderr


def test_r4_crockford_rejects_ilou(tmp_path):
    _make_agora_env(tmp_path)
    for bad_ch in ("I", "L", "O", "U"):
        bad_ulid = "01K0000000000000000000000" + bad_ch
        r = subprocess.run(
            [sys.executable, "-m", "agora.cli", "search", "session", "--json", "--fingerprint", "--no-sync", "--ids-file", "-"],
            input=f"{bad_ulid}\n", capture_output=True, text=True,
        )
        assert r.returncode == 1


def test_r4_step2_failure_keeps_index_intact_and_just_gone_bridges(monkeypatch, tmp_path):
    from memrecall import scope as mr_scope
    from memrecall.agora_cli import Unavailable

    u_parent, u_mid, u_child = _ulid(401), _ulid(402), _ulid(403)
    u_gone, u_purge, u_descope = _ulid(404), _ulid(405), _ulid(406)

    now_t = 1_700_000_000.0
    st = _make_mr_store(monkeypatch, tmp_path / "r4-6")
    # Seed index: parent (r1) <- mid (r1, will just leave listing) <- child (no role, bridged via mid)
    st.upsert_node(u_parent, title="p", tags='["role:r1"]', roles=["r1"], state="active", list_fp="fp-p", created_at="2026-01-01T00:00:00Z")
    st.upsert_node(u_mid, title="m", tags='["role:r1"]', roles=["r1"], state="active", list_fp="fp-m")
    st.set_derive_edges(u_mid, [(u_parent, "ev")], int(now_t))
    st.upsert_node(u_child, title="c", tags="[]", roles=[], state="active", list_fp="fp-c")
    st.set_derive_edges(u_child, [(u_mid, "ev")], int(now_t))
    st.upsert_node(u_gone, title="g", tags='["role:r1"]', roles=["r1"], state="active", list_fp="fp-g")
    st.upsert_node(u_purge, title="old", tags='["role:r1"]', roles=["r1"], state="deleted", deleted_at=int(now_t) - indexer.RETENTION_S - 10)
    st.upsert_node(u_descope, title="d", tags='["role:r1"]', roles=["r1"], state="active", list_fp="fp-d")
    st.set_refs(u_descope, "body", [("ticket", "#5", "ev5")])

    def snap():
        return (
            {u: (st.node(u)["state"], st.node(u)["title"], sorted(st.roles_of(u))) for u in sorted(st.all_ulids())},
            st.db.execute("SELECT src, part, kind, target, evidence FROM refs ORDER BY src, part, kind, target").fetchall(),
        )

    before = snap()
    listing = [
        {"id": f"agora:{u_parent}", "tags": ["role:r1"], "parents": [], "updated_at": "2026-01-01T00:00:00Z", "in_outbox": False, "missing_in_cloud": False},
        # u_mid is absent this round (just left listing) -> must still bridge u_child!
        {"id": f"agora:{u_child}", "tags": [], "parents": [{"id": f"agora:{u_mid}"}], "updated_at": "2026-01-01T00:00:00Z", "in_outbox": False, "missing_in_cloud": False},
        {"id": f"agora:{u_descope}", "tags": ["role:r2"], "parents": [], "updated_at": "2026-01-01T00:00:00Z", "in_outbox": False, "missing_in_cloud": False},
    ]

    class FailStep2:
        def list_sessions(self, *, fingerprint=True, timeout=None):
            return listing

        def list_fingerprints(self, ulids, *, timeout=None):
            raise Unavailable("step 2 boom")

    class NoHitCredScan:
        def scan(self, text):
            return {}

    # (a) Step 2 fails -> nothing in nodes, refs, roles changed
    res = indexer.run_index(st, FailStep2(), scope=mr_scope.from_args(["r1"], [], False), now=lambda: now_t, credscan=NoHitCredScan())
    assert res.listed is False
    assert snap() == before

    # (b) & (c) Step 2 succeeds -> u_child stays in scope (bridged via just-gone u_mid),
    # u_gone/u_mid marked deleted, u_purge hard-deleted, u_descope descoped
    class OkStep2:
        def list_sessions(self, *, fingerprint=True, timeout=None):
            return listing

        def list_fingerprints(self, ulids, *, timeout=None):
            assert u_child in ulids
            return {u_parent: "fp-p", u_child: "fp-c"}

    res2 = indexer.run_index(st, OkStep2(), scope=mr_scope.from_args(["r1"], [], False), now=lambda: now_t, credscan=NoHitCredScan())
    assert res2.listed is True
    assert st.node(u_child) is not None and st.node(u_child)["state"] == "active"
    assert st.node(u_mid)["state"] == "deleted"
    assert st.node(u_gone)["state"] == "deleted"
    assert st.node(u_purge) is None
    assert st.node(u_descope) is None
    st.close()


def test_r4_index_search_batches_ulids_over_500(tmp_path):
    paths, _hdr = _make_agora_env(tmp_path)
    ulids = [_ulid(1000 + i) for i in range(520)]
    for u in (ulids[0], ulids[250], ulids[519]):
        p = _write_session_md(paths.mirror, u, f"body {u}\n")
        _index_session_in_agora(paths, u, p)

    idx = agora_store.Index(paths)
    batched = [u for u, _h, _s in idx.search([], snippets=False, ulids=ulids)]
    unbatched = [u for u, _h, _s in idx.search([], snippets=False)]
    assert batched == unbatched
    assert set(batched) == {ulids[0], ulids[250], ulids[519]}


def test_r4_real_agora_role_scope_integration(monkeypatch, tmp_path):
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

    def stage_one(tag: str, body: str) -> str:
        u = h.new_ulid()
        hdr = {
            "type": "Session", "title": f"s-{tag}", "description": "r4",
            "tags": [f"role:{tag}"], "id": f"agora:{u}", "refs": [], "case": None,
            "agora": {
                "header": h.HEADER_VERSION, "created_at": "2026-10-01T09:00:00Z",
                "updated_at": "2026-10-20T09:00:00Z", "relation": "import", "parents": [],
                "source": {"agent": "opencode", "session_id": f"ses_{u}", "created_at": "2026-10-01T09:00:00Z"},
            },
        }
        folder = agora_store.stage(paths, hdr, body, b'{"x": 1}')
        agora_store.remember(paths, folder)
        return u

    u1 = stage_one("r1", "## user\nin scope 1\n")
    _u2 = stage_one("r1", "## user\nin scope 2\n")
    _u_out = stage_one("r2", "## user\nout of scope\n")
    assert agora_store.upload_batch(agora_store.Drive(paths), paths) == []

    st = mr_store.Store(tmp_path / "mr-r4", create=True)
    cli = AgoraCli([sys.executable, "-m", "agora.cli"], timeout=60)
    sc = mr_scope.from_args(["r1"], [], False)

    r1 = indexer.run_index(st, cli, scope=sc, max_show=10)
    assert r1.listed and r1.fetched == 2 and r1.deferred == 0

    r2 = indexer.run_index(st, cli, scope=sc, max_show=10)
    assert r2.listed and r2.fetched == 0

    doc = paths.mirror / u1 / "session.md"
    tmp_doc = doc.with_suffix(".tmp")
    tmp_doc.write_text(doc.read_text(encoding="utf-8").replace("in scope 1", "in scope 1 modified"), encoding="utf-8")
    os.replace(tmp_doc, doc)
    agora_store.remember(paths, paths.mirror / u1)

    r3 = indexer.run_index(st, cli, scope=sc, max_show=10)
    assert r3.listed and r3.fetched == 1
    st.close()





