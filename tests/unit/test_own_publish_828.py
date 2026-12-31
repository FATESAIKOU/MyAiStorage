import _guard  # noqa: F401

import hashlib
import json
import shutil

import pytest

from agora import cli, fingerprint, publish, session_writeback, store
from test_import_session_826 import E0, E1, LONG, OTHER, tree, w  # noqa: F401
from test_segment_write import _drive_folder, _stage, _update_session, data_of, env  # noqa: F401


def digest(path):
    return hashlib.md5(path.read_bytes()).hexdigest()


def record(w):
    return w.paths.state / "own-publish" / w.S


def changed_drive_and_mirror(w):
    data = w.r2()
    (w.sdir / "session.md").write_bytes(data)
    w.set_mirror(data)


def test_c828_1_and_4_confirmed_publish_and_write_failure(w, monkeypatch):
    assert record(w).read_text() == digest(w.sdir / "session.md")
    old = record(w).read_text()
    def fail(*args):
        raise OSError("record failure")
    monkeypatch.setattr(store, "write_own_publish", fail)
    code, out, err = w.writeback()
    assert (code, out) == (0, f"agora:{w.S}")
    assert err.count("發佈紀錄寫入失敗") == 1
    assert record(w).read_text() == old
    assert digest(w.sdir / "session.md") != old


def test_c828_2_invalid_requires_session_before_recovery(w, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("validation must precede recovery and agent loading")
    monkeypatch.setattr(cli, "recover_pending", forbidden)
    monkeypatch.setattr(cli, "load_agent", forbidden)
    before = tree(w.paths.state), tree(w.paths.mirror), tree(w.remote)
    calls = w.calls_len()
    code, out, _ = w.run("import", "session", "--agent", "codex", "--external-session-id", E1,
                         "--require-own-publish")
    assert (code, out) == (1, "")
    assert (tree(w.paths.state), tree(w.paths.mirror), tree(w.remote)) == before
    assert w.calls_len() == calls


def test_c828_3_capability_fields():
    payload = fingerprint.capabilities_payload()
    assert payload["capabilities"]["version"] >= 21
    assert payload["cli"]["import_require_own_publish_flag"] is True
    assert payload["cli"]["import_exclude_session_flag"] is True


@pytest.mark.parametrize("basis", ["record", "sent", "entry"])
def test_c828_5_independent_allowed_versions(w, basis):
    if basis != "record":
        record(w).unlink()
        folder = w.restage()
        if basis == "entry":
            w.put_on_drive(folder)
        else:
            sent = digest(w.sdir / "session.md")
            store.mark_update(folder, "continue", store.update_base(folder), sent_md5=sent)
    code, out, err = w.writeback(E1, None, "--require-own-publish")
    assert (code, out) == (0, f"agora:{w.S}"), err


def test_c828_6_remote_synced_from_other_machine_refused(w):
    changed_drive_and_mirror(w)
    before = w.state()
    code, out, err = w.writeback(E1, None, "--require-own-publish")
    assert (code, out) == (7, "") and '"code": "stale-base"' in err
    assert w.state() == before
    # Without the flag the same target remains writable.
    code, out, err = w.writeback()
    assert (code, out) == (0, f"agora:{w.S}"), err


@pytest.mark.parametrize("contents", [None, "invalid", "A" * 32])
def test_c828_7_missing_and_invalid_records_refuse(w, contents):
    if contents is None:
        record(w).unlink()
    else:
        record(w).write_text(contents)
    before = w.state()
    code, out, err = w.writeback(E1, None, "--require-own-publish")
    assert (code, out) == (8, "") and '"code": "no-publish-record"' in err
    assert w.state() == before


def test_c828_8_existing_refusal_precedes_own_and_own_precedes_lineage(w):
    record(w).unlink()
    w.lease(owner=OTHER)
    code, out, err = w.writeback(E1, None, "--require-own-publish")
    assert (code, out) == (7, "") and '"code": "occupied"' in err
    w.lease()
    # E0 is a noop, but the own-publish check is still first.
    code, out, err = w.writeback(E0, None, "--require-own-publish")
    assert (code, out) == (8, "") and '"code": "no-publish-record"' in err


def test_c828_9_and_10_excluded_source_creates_and_reuses_other(w):
    original = (w.sdir / "session.md").read_bytes()
    w.rollout(E0, LONG)
    args = ("import", "session", "--agent", "codex", "--external-session-id", E0,
            "--exclude-session", f"agora:{w.S}")
    code, out, err = w.run(*args)
    assert code == 0 and out.startswith("agora:") and out != f"agora:{w.S}", err
    fork = out
    assert (w.sdir / "session.md").read_bytes() == original
    code, out, err = w.run(*args)
    assert (code, out) == (0, fork), err
    assert (w.sdir / "session.md").read_bytes() == original


@pytest.mark.parametrize("extra", [
    ("--exclude-session", "invalid"),
    ("--exclude-session", "invalid,invalid"),
    ("--exclude-session", "invalid", "--as-new"),
    ("--exclude-session", "invalid", "--exclude-session", "invalid"),
])
def test_c828_11_invalid_exclusions_before_recovery(w, monkeypatch, extra):
    def forbidden(*args, **kwargs):
        pytest.fail("validation must precede recovery")
    monkeypatch.setattr(cli, "recover_pending", forbidden)
    before = tree(w.paths.state), tree(w.paths.mirror), tree(w.remote)
    code, out, _ = w.run("import", "session", "--agent", "codex", "--external-session-id", E0, *extra)
    assert (code, out) == (1, "")
    assert (tree(w.paths.state), tree(w.paths.mirror), tree(w.remote)) == before


def test_c828_11_exclusion_and_session_are_mutually_exclusive(w, monkeypatch):
    monkeypatch.setattr(cli, "recover_pending", lambda *a, **k: pytest.fail("recovered"))
    before = tree(w.paths.state), tree(w.paths.mirror), tree(w.remote)
    code, out, _ = w.writeback(E1, None, "--exclude-session", w.S)
    assert (code, out) == (1, "")
    assert (tree(w.paths.state), tree(w.paths.mirror), tree(w.remote)) == before


@pytest.mark.parametrize("whole", [False, True])
def test_c828_4_directed_and_whole_confirmations(env, monkeypatch, whole):
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2))
    if whole:
        monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)
    assert store.upload_batch(store.Drive(paths), paths) == []
    assert store.read_own_publish(paths, ulid) == digest(_drive_folder(env, ulid) / "session.md")


def test_c828_4_no_folder_id_keeps_record(env, monkeypatch):
    monkeypatch.setenv("FAKE_RCLONE_NO_FILE_ID", "1")   # #1069: exercise the folder-ID fallback (C-7)
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2))
    assert store.upload_batch(store.Drive(paths), paths) == []
    old = store.read_own_publish(paths, ulid)
    _update_session(paths, env, ulid, "更新")
    real = store.Drive.folder_ids
    seen = 0
    def ids(drive):
        nonlocal seen
        seen += 1
        return real(drive) if seen == 1 else {}
    monkeypatch.setattr(store.Drive, "folder_ids", ids)
    assert store.upload_batch(store.Drive(paths), paths) == [ulid]
    assert store.read_own_publish(paths, ulid) == old


def test_c828_4_delete_forgets_record(env):
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(1))
    assert store.upload_batch(store.Drive(paths), paths) == []
    assert store.read_own_publish(paths, ulid)
    store.forget_local(paths, ulid)
    assert store.read_own_publish(paths, ulid) is None


def test_c828_9_excluded_claude_cursor_is_not_used(env, tmp_path, monkeypatch, capsys):
    from agora.agents import claude
    from test_agent_claude_increment import SID, Session
    from test_segment_write import _joined

    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    monkeypatch.setenv("AGORA_CLAUDE_HOME", str(tmp_path / "claude-home"))
    project = tmp_path / "claude-home" / ".claude" / "projects" / "fixture"
    project.mkdir(parents=True)
    source = Session(project)
    source.turns(40)
    args = ["import", "session", "--agent", "claude", "--external-session-id", SID]
    assert cli.main(args) == 0
    first = capsys.readouterr().out.strip().split(":")[-1]
    assert store.read_cursor(store.Paths.from_env(), first) is not None
    source.turns(5)
    seen = []
    real = claude.ADAPTER.export_increment
    def export(sid, initial, cursor):
        seen.append(cursor)
        return real(sid, initial, cursor)
    monkeypatch.setattr(claude.ADAPTER, "export_increment", export)
    assert cli.main([*args, "--exclude-session", first]) == 0
    out = capsys.readouterr().out.strip()
    second = out.split(":")[-1]
    assert second != first and seen == [None]
    assert _joined(env, second) == claude.ADAPTER.export(SID).raw


def test_c828_4_confirmed_older_version_recorded_while_new_entry_waits(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2))
    assert store.upload_batch(store.Drive(paths), paths) == []
    _update_session(paths, env, ulid, "version one")
    sent = digest(paths.outbox / ulid / "session.md")
    real = store._copy_batch
    staged = []
    def copy_then_stage(drive, p, names, **kw):
        result = real(drive, p, names, **kw)
        if not staged and any(n.endswith("/session.md") for n in names):
            staged.append(True)
            _update_session(paths, env, ulid, "version two")
        return result
    monkeypatch.setattr(store, "_copy_batch", copy_then_stage)
    assert store.upload_batch(store.Drive(paths), paths) == [ulid]
    assert store.read_own_publish(paths, ulid) == sent
    assert digest(paths.outbox / ulid / "session.md") != sent


def test_c828_4_missing_segment_does_not_replace_record(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2))
    assert store.upload_batch(store.Drive(paths), paths) == []
    old = store.read_own_publish(paths, ulid)
    _update_session(paths, env, ulid, "version one", data=data_of(2, tag=1))
    real = store._copy_batch
    def copy_then_remove(drive, p, names, **kw):
        result = real(drive, p, names, **kw)
        if any(n.endswith("/session.md") for n in names):
            for segment in _drive_folder(env, ulid).glob("seg-*.part"):
                segment.unlink()
        return result
    monkeypatch.setattr(store, "_copy_batch", copy_then_remove)
    assert store.upload_batch(store.Drive(paths), paths) == [ulid]
    assert store.read_own_publish(paths, ulid) == old


def test_c828_4_confirm_lock_failure_does_not_replace_record(env, monkeypatch):
    import contextlib
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2))
    assert store.upload_batch(store.Drive(paths), paths) == []
    old = store.read_own_publish(paths, ulid)
    _update_session(paths, env, ulid, "version one")
    real_copy, real_lock = store._copy_batch, store.session_write_lock
    copied = []
    def copy(drive, p, names, **kw):
        result = real_copy(drive, p, names, **kw)
        if any(n.endswith("/session.md") for n in names):
            copied.append(True)
        return result
    @contextlib.contextmanager
    def lock(*args, **kwargs):
        if copied:
            raise store.StoreError("lock unavailable")
        with real_lock(*args, **kwargs):
            yield
    monkeypatch.setattr(store, "_copy_batch", copy)
    monkeypatch.setattr(store, "session_write_lock", lock)
    assert store.upload_batch(store.Drive(paths), paths) == [ulid]
    assert store.read_own_publish(paths, ulid) == old


def test_c828_4_first_record_write_failure_is_only_warning(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(1))
    monkeypatch.setattr(store, "write_own_publish", lambda *args: (_ for _ in ()).throw(OSError("failure")))
    warnings = []
    assert store.upload_batch(store.Drive(paths), paths, warn=warnings.append) == []
    assert store.read_own_publish(paths, ulid) is None
    assert len([message for message in warnings if "發佈紀錄寫入失敗" in message]) == 1
    assert (_drive_folder(env, ulid) / "session.md").exists()


def test_c828_4_changed_folder_id_does_not_replace_record(env, monkeypatch):
    monkeypatch.setenv("FAKE_RCLONE_NO_FILE_ID", "1")   # #1069: exercise the folder-ID fallback (C-7)
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2))
    assert store.upload_batch(store.Drive(paths), paths) == []
    old = store.read_own_publish(paths, ulid)
    _update_session(paths, env, ulid, "version one")
    real = store.Drive.folder_ids
    seen = 0
    def ids(drive):
        nonlocal seen
        seen += 1
        found = real(drive)
        if seen >= 2:
            found[ulid] = "different-folder-id"
        return found
    monkeypatch.setattr(store.Drive, "folder_ids", ids)
    monkeypatch.setattr(store, "_recreated_by_us", lambda *a, **k: False)
    assert store.upload_batch(store.Drive(paths), paths) == [ulid]
    assert store.read_own_publish(paths, ulid) == old


def test_c828_8_own_check_precedes_less_content_and_source_elsewhere(w):
    from test_import_session_826 import SHORT
    w.rollout(E1, SHORT)
    record(w).unlink()
    before = w.state()
    code, out, err = w.writeback(E1, None, "--require-own-publish")
    assert (code, out) == (8, "") and '"code": "no-publish-record"' in err
    assert w.state() == before
    code, out, err = w.run("import", "session", "--agent", "codex", "--external-session-id", E1)
    assert code == 0 and out != f"agora:{w.S}", err
    code, out, err = w.writeback(E1, None, "--require-own-publish")
    assert (code, out) == (8, "") and '"code": "no-publish-record"' in err


def test_c828_10_changed_branched_candidate_is_not_overwritten(w, monkeypatch):
    args = ("import", "session", "--agent", "codex", "--external-session-id", E0,
            "--exclude-session", w.S)
    code, fork, err = w.run(*args)
    assert code == 0 and fork != f"agora:{w.S}", err
    w.rollout(E0, LONG)
    monkeypatch.setattr(cli, "_branched", lambda index, ulid: True)
    code, newer, err = w.run(*args)
    assert code == 0 and newer not in (fork, f"agora:{w.S}"), err


def test_c828_10_less_content_refuses_unbranched_candidate(w):
    from test_import_session_826 import SHORT
    w.rollout(E0, LONG)
    args = ("import", "session", "--agent", "codex", "--external-session-id", E0,
            "--exclude-session", w.S)
    code, fork, err = w.run(*args)
    assert code == 0, err
    w.rollout(E0, SHORT)
    before = w.state()
    code, out, err = w.run(*args)
    assert (code, out) == (1, "") and "比原本少" in err
    assert w.state() == before


def test_c828_10_legacy_candidate_is_skipped(w, monkeypatch):
    from agora import header as h
    real = store.Index.header
    def legacy(index, ulid):
        hdr = real(index, ulid)
        if hdr and ulid == w.S:
            hdr = dict(hdr)
            hdr["agora"] = dict(h.agora_of(hdr), raw={"file": "old.json"})
        return hdr
    monkeypatch.setattr(store.Index, "header", legacy)
    # Exclude an unrelated ULID, leaving S as the only, old-format candidate.
    other = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    code, out, err = w.run("import", "session", "--agent", "codex", "--external-session-id", E0,
                           "--exclude-session", other)
    assert code == 0 and out != f"agora:{w.S}", err


def test_c828_10_unreadable_raw_warns_then_updates(w, monkeypatch):
    args = ("import", "session", "--agent", "codex", "--external-session-id", E0,
            "--exclude-session", w.S)
    code, fork, err = w.run(*args)
    assert code == 0, err
    w.rollout(E0, LONG)
    monkeypatch.setattr(store, "fetch_raw", lambda *a, **k: (_ for _ in ()).throw(store.StoreError("missing")))
    code, out, err = w.run(*args)
    assert (code, out) == (0, fork) and "舊 raw 讀不到" in err


def test_c828_5_confirmation_between_outbox_read_and_record_read(w, monkeypatch):
    folder = w.restage()
    w.put_on_drive(folder)
    sent = digest(folder / "session.md")
    record(w).unlink()
    real_sent = store.update_sent
    seen = []
    def confirm(entry):
        answer = real_sent(entry)
        store.write_own_publish(w.paths, w.S, sent)
        shutil.rmtree(folder)
        seen.append("confirmed")
        return answer
    monkeypatch.setattr(store, "update_sent", confirm)
    target = session_writeback.check_target(w.paths, store.Index(w.paths), w.S, store.Drive(w.paths),
                                            require_own_publish=True)
    assert isinstance(target, session_writeback.Target) and seen == ["confirmed"]
    assert target.remote_md5 == sent


def test_c828_6_marker_update_between_reads_does_not_authorize_other_version(w, monkeypatch):
    changed_drive_and_mirror(w)
    folder = w.restage()
    foreign = digest(w.sdir / "session.md")
    original = store.update_sent
    def update_after_read(entry):
        value = original(entry)
        store.mark_update(entry, "continue", store.update_base(entry), sent_md5=foreign)
        return value
    monkeypatch.setattr(store, "update_sent", update_after_read)
    target = session_writeback.check_target(w.paths, store.Index(w.paths), w.S, store.Drive(w.paths),
                                            require_own_publish=True)
    assert isinstance(target, session_writeback.Refusal) and target.code == "stale-base"


def test_c828_7_delete_before_record_read_does_not_authorize(w, monkeypatch):
    real = store.read_own_publish
    def delete_then_read(paths, ulid):
        store.forget_local(paths, ulid)
        return real(paths, ulid)
    monkeypatch.setattr(store, "read_own_publish", delete_then_read)
    target = session_writeback.check_target(w.paths, store.Index(w.paths), w.S, store.Drive(w.paths),
                                            require_own_publish=True)
    assert isinstance(target, session_writeback.Refusal) and target.code == "no-publish-record"


def test_c828_8_upload_refusal_after_successful_check_prints_session(w):
    def other_write():
        (w.sdir / "session.md").write_bytes(w.r2())
    w.hooks["save_continue_after_stage"] = other_write
    code, out, err = w.writeback(E1, None, "--require-own-publish")
    assert (code, out) == (7, f"agora:{w.S}"), err
    assert (w.paths.outbox / w.S).exists()


def test_c828_9_pending_original_is_not_staged_by_fork(w, monkeypatch):
    folder = w.restage()
    pending = digest(folder / "session.md")
    seen = []
    real = store.stage
    def stage(paths, hdr, *args, **kwargs):
        seen.append(hdr["id"].split(":")[-1])
        return real(paths, hdr, *args, **kwargs)
    monkeypatch.setattr(store, "stage", stage)
    code, out, err = w.run("import", "session", "--agent", "codex", "--external-session-id", E0,
                           "--exclude-session", w.S)
    assert code == 0 and out != f"agora:{w.S}", err
    assert seen == [out.split(":")[-1]]
    assert digest(w.sdir / "session.md") == pending


def test_c828_11_exclude_as_new_with_valid_id_before_recovery(w, monkeypatch):
    monkeypatch.setattr(cli, "recover_pending", lambda *a, **k: pytest.fail("recovered"))
    before = tree(w.paths.state), tree(w.paths.mirror), tree(w.remote)
    code, out, _ = w.run("import", "session", "--agent", "codex", "--external-session-id", E0,
                         "--exclude-session", w.S, "--as-new")
    assert (code, out) == (1, "")
    assert (tree(w.paths.state), tree(w.paths.mirror), tree(w.remote)) == before


def test_c828_9_multiple_sources_exclude_same_target(w):
    code, out, err = w.run("import", "session", "--agent", "codex", "--external-session-id", E0,
                           "--external-session-id", E1, "--exclude-session", f"agora:{w.S}")
    ids = out.splitlines()
    assert code == 0 and len(ids) == 2 and f"agora:{w.S}" not in ids, err
    assert ids[0] != ids[1]


def test_c828_8_inline_unverified_after_write_prints_session(w):
    def unreadable_lease():
        (w.sdir / "lease.json").write_text("invalid")
    w.hooks["save_continue_after_stage"] = unreadable_lease
    code, out, err = w.writeback(E1, None, "--require-own-publish")
    assert (code, out) == (8, f"agora:{w.S}"), err
    assert (w.paths.outbox / w.S).exists()


def test_c828_10_newest_eligible_branched_candidate_controls_retry(w, monkeypatch):
    from test_import_session_826 import MEDIUM
    args = ("import", "session", "--agent", "codex", "--external-session-id", E0,
            "--exclude-session", w.S)
    code, first, err = w.run(*args)
    assert code == 0, err
    w.rollout(E0, LONG)
    monkeypatch.setattr(cli, "_branched", lambda index, ulid: True)
    code, second, err = w.run(*args)
    assert code == 0 and second != first, err
    candidates = [u for u in store.Index(w.paths).by_source("codex", E0) if u != w.S]
    assert len(candidates) == 2
    chosen = candidates[0]
    # The fixture clock is fixed, so ULID ordering is random within one millisecond.
    w.rollout(E0, LONG if chosen == first.split(":")[-1] else MEDIUM)
    seen = []
    def branched(index, ulid):
        seen.append(ulid)
        return ulid == chosen
    monkeypatch.setattr(cli, "_branched", branched)
    code, third, err = w.run(*args)
    assert code == 0 and third not in (first, second), err
    assert seen == [chosen]


def test_c828_4_update_without_prior_folder_id_leaves_record(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2))
    assert store.upload_batch(store.Drive(paths), paths) == []
    old = store.read_own_publish(paths, ulid)
    _update_session(paths, env, ulid, "version one")
    real = store._prepare_updates
    def without_listing(*args, **kwargs):
        updates, _, _ = real(*args, **kwargs)
        return updates, None, {}
    monkeypatch.setattr(store, "_prepare_updates", without_listing)
    assert store.upload_batch(store.Drive(paths), paths) == []
    assert store.read_own_publish(paths, ulid) == old
    assert digest(_drive_folder(env, ulid) / "session.md") != old
