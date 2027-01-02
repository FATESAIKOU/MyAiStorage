import _guard  # noqa: F401

import pytest

from agora.session_writeback import version_accepted


def raw(digest):
    return {"layout": "chunks/1", "md5": digest, "size": 1,
            "segments": [{"file": "seg-0001-0001-" + digest[:12] + ".part",
                          "md5": digest, "size": 1}]}


@pytest.mark.parametrize("header,accepted,expected", [
    (None, {None}, False),
    ({}, {None}, False),
    ({"agora": {"raw": None}}, {None}, False),
    ({"agora": {"raw": "bad"}}, {"a" * 32}, False),
    ({"agora": {"raw": {"md5": "bad"}}}, {"bad"}, False),
    ({"agora": {"raw": raw("a" * 32)}}, {None, "a" * 32}, True),
    ({"agora": {"raw": raw("a" * 32)}}, {"b" * 32}, False),
])
def test_version_accepted(header, accepted, expected):
    assert version_accepted(header, accepted) is expected


def test_legacy_state_identity_survives_rename_and_isolated(tmp_path):
    from agora import store
    p = store.Paths(tmp_path / "config", tmp_path / "cache", tmp_path / "state")
    pending1 = tmp_path / "first.json"
    pending2 = tmp_path / "second.json"
    pending1.write_text("{}")
    pending2.write_text("{}")
    rec = {"agora_id": "same", "agent_session_id": "same", "started_at": "same"}
    state1 = store.continue_state_path(p, rec, pending1)
    state2 = store.continue_state_path(p, rec, pending2)
    assert state1 != state2
    store.write_continue_state(state1, {"written": ["a" * 32], "target": "agora:01K6BADBADBADBADBADBADBADD"})
    moved = tmp_path / "moved.json"
    pending1.rename(moved)
    assert store.continue_state_path(p, rec, moved) == state1
    assert store.read_continue_state(state1)["target"] == "agora:01K6BADBADBADBADBADBADBADD"
    assert store.read_continue_state(state2) == {"written": []}
    store.delete_continue_state(state1)
    assert store.read_continue_state(state2) == {"written": []}


def test_new_state_identity_is_independent_of_record_fields(tmp_path):
    from agora import store
    p = store.Paths(tmp_path / "config", tmp_path / "cache", tmp_path / "state")
    base = {"agora_id": "same", "agent_session_id": "same", "started_at": "same"}
    one = store.continue_state_path(p, {**base, "continue_id": "first"}, None)
    two = store.continue_state_path(p, {**base, "continue_id": "second"}, None)
    assert one != two
    store.write_continue_state(one, {"written": ["a" * 32]})
    store.write_continue_state(two, {"written": ["b" * 32]})
    store.delete_continue_state(one)
    assert store.read_continue_state(two)["written"] == ["b" * 32]


def test_state_corruption_is_not_empty(tmp_path):
    from agora import store
    path = tmp_path / "broken.json"
    path.write_text('{"written": null}')
    with pytest.raises(store.StoreError):
        store.read_continue_state(path)


def test_conflict_exclusion_uses_actual_parent():
    from agora import cli
    rec = {"agent": "opencode", "agent_session_id": "same"}
    hdr = {"agora": {"relation": "continue", "source": {"agent": "opencode", "session_id": "same"},
                      "parents": [{"id": "agora:parent"}], "conflict_from": "agora:parent"}}
    assert not cli._this_runs_rescue(hdr, rec, "parent")
    hdr["agora"]["conflict_from"] = "agora:ancestor"
    assert cli._this_runs_rescue(hdr, rec, "parent")


from test_cli_sync import env, claude_lab, paths, _import, header_of, document_of  # noqa: E402,F401


def _run_for(capsys):
    from agora import cli, header as h
    _, aid, _ = _import(capsys)
    p = paths()
    hdr = header_of(aid)
    rec = {"agora_id": aid, "agent": "opencode", "dir": "/tmp", "agent_session_id": "ses_a",
           "parent": {"id": aid, "raw_md5": h.agora_of(hdr)["raw"]["md5"]}}
    return aid, cli._Run(p, rec)


def test_c2_own_confirmed_versions_continue_without_fork(env, capsys):
    from agora import cli
    aid, run = _run_for(capsys)
    for msg in ("first new", "second new"):
        env.sessions["ses_a"].append(msg)
        saved, target, _ = cli._write_one(paths(), run, env.export("ses_a"), env, check_drive=True)
        assert saved and target == aid
    assert "second new" in document_of(aid)


def test_c5_unchanged_export_is_not_staged(env, capsys, monkeypatch):
    from agora import cli
    aid, run = _run_for(capsys)
    exported = env.export("ses_a")
    run.last_md5 = exported.raw_digest()
    monkeypatch.setattr(cli, "_save", lambda *a, **k: pytest.fail("unexpected stage"))
    saved, target, _ = cli._write_one(paths(), run, exported, env, check_drive=True)
    assert saved is None and target == aid


def test_c8_no_raw_requires_loaded_session_digest(env, capsys):
    from agora import cli, header as h, store
    aid, run = _run_for(capsys)
    ulid = aid.split(":")[1]
    path = paths().mirror / ulid / "session.md"
    header, body = h.split_document(path.read_text())
    h.agora_of(header).pop("raw")
    path.write_text(h.dump_document(header, body))
    loaded_digest = store.md5_file(path)
    run.record["parent"]["session_md5"] = loaded_digest
    env.sessions["ses_a"].append("new content")
    saved, target, _ = cli._write_one(paths(), run, env.export("ses_a"), env, check_drive=False)
    assert saved and target == aid


def test_c8_no_raw_changed_forks(env, capsys):
    from agora import cli, header as h, store
    aid, run = _run_for(capsys)
    path = paths().mirror / aid.split(":")[1] / "session.md"
    header, body = h.split_document(path.read_text())
    h.agora_of(header).pop("raw")
    path.write_text(h.dump_document(header, body))
    run.record["parent"]["session_md5"] = store.md5_file(path)
    header["description"] = "changed"
    path.write_text(h.dump_document(header, body))
    env.sessions["ses_a"].append("new content")
    saved, target, _ = cli._write_one(paths(), run, env.export("ses_a"), env, check_drive=False)
    assert saved and target != aid
    assert h.agora_of(header_of(target))["conflict_from"] == aid


def test_c10_corrupt_state_keeps_pending(env, capsys):
    from agora import cli, store
    aid, run = _run_for(capsys)
    path = store.continue_state_path(paths(), run.record, None)
    path.write_text('{"written":null}')
    env.sessions["ses_a"].append("new content")
    saved, target, _ = cli._write_one(paths(), run, env.export("ses_a"), env, check_drive=True)
    assert saved is None and target == aid and run.pending_kept


def test_c3_header_change_before_snapshot_is_preserved(env, capsys, monkeypatch):
    from agora import cli, header as h
    from test_cli_sync import on_drive
    aid, run = _run_for(capsys)
    path = paths().mirror / aid.split(":")[1] / "session.md"
    real_hook = cli.fork_ops.hit_test_hook
    def hook(name, *args):
        if name == "save_continue_before_lock":
            hdr, body = h.split_document(path.read_text())
            hdr["description"] = "updated elsewhere"
            changed = h.dump_document(hdr, body)
            path.write_text(changed)
            (on_drive(aid) / "session.md").write_text(changed)
        return real_hook(name, *args)
    monkeypatch.setattr(cli.fork_ops, "hit_test_hook", hook)
    env.sessions["ses_a"].append("new content")
    saved, target, _ = cli._write_one(paths(), run, env.export("ses_a"), env, check_drive=True)
    assert saved and target == aid
    assert header_of(aid)["description"] == "updated elsewhere"


def test_c4_remote_change_after_snapshot_stays_in_outbox(env, capsys, monkeypatch):
    from agora import cli, header as h
    from test_cli_sync import on_drive
    aid, run = _run_for(capsys)
    ulid = aid.split(":")[1]
    path = paths().mirror / ulid / "session.md"
    remote = on_drive(aid) / "session.md"
    changed = []
    real_hook = cli.fork_ops.hit_test_hook
    def hook(name, *args):
        if name == "save_continue_locked" and not changed:
            hdr, body = h.split_document(path.read_text())
            hdr["description"] = "changed after comparison"
            data = h.dump_document(hdr, body)
            path.write_text(data)
            remote.write_text(data)
            changed.append(data)
        return real_hook(name, *args)
    monkeypatch.setattr(cli.fork_ops, "hit_test_hook", hook)
    env.sessions["ses_a"].append("new content")
    cli._write_one(paths(), run, env.export("ses_a"), env, check_drive=True)
    assert remote.read_text() == changed[0]
    assert (paths().outbox / ulid).is_dir()


def test_c6_indexed_and_staged_conflicts_are_not_adopted(env, capsys):
    from agora import cli, header as h, store
    from test_cli_sync import _stage_rescue, _record
    _, aid, _ = _import(capsys)
    ulid = aid.split(":")[1]
    child = _stage_rescue(aid)
    folder = paths().outbox / child
    path = folder / "session.md"
    hdr, body = h.split_document(path.read_text())
    h.agora_of(hdr)["conflict_from"] = aid
    path.write_text(h.dump_document(hdr, body))
    assert cli._staged_as(paths(), _record(aid), ulid) is None
    store.remember(paths(), folder)
    assert cli._saved_as(store.Index(paths()), _record(aid), ulid) is None
    h.agora_of(hdr)["conflict_from"] = "agora:older"
    path.write_text(h.dump_document(hdr, body))
    store.remember(paths(), folder)
    assert cli._saved_as(store.Index(paths()), _record(aid), ulid) == child


def test_c7_stage_before_remember_is_recovered(env, capsys, monkeypatch):
    from agora import cli, header as h, store
    aid, run = _run_for(capsys)
    p = paths()
    ulid = aid.split(":")[1]
    path = p.mirror / ulid / "session.md"
    hdr, body = h.split_document(path.read_text())
    h.agora_of(hdr)["raw"]["md5"] = "b" * 32
    # An invalid manifest is also rejected as a version.
    path.write_text(h.dump_document(hdr, body))
    env.sessions["ses_a"].append("new content")
    real_remember = store.remember
    failed = []
    def fail_once(paths_, folder, *args, **kwargs):
        if folder.name != ulid and not failed:
            failed.append(folder.name)
            raise FileNotFoundError("crash after stage")
        return real_remember(paths_, folder, *args, **kwargs)
    monkeypatch.setattr(store, "remember", fail_once)
    with pytest.raises(FileNotFoundError):
        cli._write_one(p, run, env.export("ses_a"), env, check_drive=False)
    assert (p.outbox / failed[0] / "session.md").is_file()
    recovered = cli._Run(p, run.record)
    saved, target, note = cli._write_one(p, recovered, env.export("ses_a"), env, check_drive=False)
    assert saved and target == f"agora:{failed[0]}"
    assert "agora-forked" in capsys.readouterr().err


def test_c10_missing_mirror_keeps_pending(env, capsys):
    import shutil
    from agora import cli
    aid, run = _run_for(capsys)
    shutil.rmtree(paths().mirror / aid.split(":")[1])
    env.sessions["ses_a"].append("new content")
    saved, target, _ = cli._write_one(paths(), run, env.export("ses_a"), env, check_drive=True)
    assert saved is None and target == aid and run.pending_kept


def test_c9_swap_crash_recovery_finishes_and_uploads(env, capsys, tmp_path):
    import json
    import os
    import subprocess
    import sys
    from agora import cli, header as h, store
    from test_cli_sync import on_drive
    aid, run = _run_for(capsys)
    p = paths()
    ulid = aid.split(":")[1]
    hdr = header_of(aid)
    raw = (p.mirror / ulid / store.raw_name(h.agora_of(hdr)["raw"])).read_bytes()
    store.stage(p, hdr, "previous", raw, update=True, kind="continue")
    hf, rf = tmp_path / "header.json", tmp_path / "raw"
    hf.write_text(json.dumps(hdr))
    rf.write_bytes(raw)
    child = ('import json,sys; from pathlib import Path; from agora import store; '
             'p=store.Paths.from_env(); h=json.loads(Path(sys.argv[1]).read_text()); '
             'store.stage(p,h,"crashed stage",Path(sys.argv[2]).read_bytes(),update=True,kind="continue")')
    proc = subprocess.run([sys.executable, "-c", child, str(hf), str(rf)],
                          env={**os.environ, "AGORA_TEST_FAULT": "between-swap-renames"},
                          capture_output=True, timeout=30)
    assert proc.returncode == 137
    assert (p.outbox / f".old-{ulid}").is_dir()
    assert (p.outbox / f".tmp-{ulid}").is_dir()
    record = run.record
    pending, lock = cli._write_pending(p, record)
    lock.close()
    env.sessions["ses_a"].append("recovered content")
    cli.recover_pending(p)
    assert not pending.exists()
    assert not (p.outbox / f".old-{ulid}").exists()
    assert not (p.outbox / f".tmp-{ulid}").exists()
    assert "recovered content" in (on_drive(aid) / "session.md").read_text()


def test_c9_snapshot_restores_only_locked_id(env, capsys):
    import shutil
    from agora import cli, store
    aid, run = _run_for(capsys)
    p = paths()
    ulid = aid.split(":")[1]
    hdr = header_of(aid)
    from agora import header as h
    raw = (p.mirror / ulid / store.raw_name(h.agora_of(hdr)["raw"])).read_bytes()
    folder = store.stage(p, hdr, "old", raw, update=True, kind="continue")
    folder.rename(p.outbox / f".old-{ulid}")
    unrelated = "01K6BADBADBADBADBADBADBADD"
    other = p.outbox / f".old-{unrelated}"
    shutil.copytree(p.outbox / f".old-{ulid}", other)
    run.state_path = store.continue_state_path(p, run.record, None)
    run.continue_state = store.read_continue_state(run.state_path)
    with cli.cas_edit.session_write_lock(p, ulid):
        cli._continue_snapshot(p, run, ulid, aid)
    assert folder.is_dir() and not (p.outbox / f".old-{ulid}").exists()
    assert other.is_dir() and not (p.outbox / unrelated).exists()


def test_c2_unconfirmed_new_session_is_still_new(env, capsys, monkeypatch):
    from agora import cli, store
    aid, run = _run_for(capsys)
    monkeypatch.setattr(cli, "_uploaded", lambda *a, **k: True)
    # Force a conflict so the first write creates a new, unconfirmed session.
    run.record["parent"]["raw_md5"] = "b" * 32
    env.sessions["ses_a"].append("first")
    _, target, _ = cli._write_one(paths(), run, env.export("ses_a"), env, check_drive=False)
    assert target != aid
    ulid = target.split(":")[1]
    assert store.never_confirmed(paths(), ulid)
    env.sessions["ses_a"].append("second")
    _, again, _ = cli._write_one(paths(), run, env.export("ses_a"), env, check_drive=False)
    assert again == target and store.never_confirmed(paths(), ulid)
    assert store.upload_batch(store.Drive(paths()), paths()) == []
    from test_cli_sync import on_drive
    assert "second" in (on_drive(target) / "session.md").read_text()


@pytest.mark.parametrize("crash_point", ["before_stage", "after_remember"])
def test_c7_interrupted_conflict_stays_owned(env, capsys, monkeypatch, crash_point):
    from agora import cli
    aid, run = _run_for(capsys)
    run.record["parent"]["raw_md5"] = "b" * 32
    env.sessions["ses_a"].append("latest")
    real_save, real_uploaded = cli._save, cli._uploaded
    if crash_point == "before_stage":
        def crash(*args, **kwargs):
            raise RuntimeError("before stage")
        monkeypatch.setattr(cli, "_save", crash)
    else:
        def crash(*args, **kwargs):
            raise RuntimeError("after remember")
        monkeypatch.setattr(cli, "_uploaded", crash)
    with pytest.raises(RuntimeError):
        cli._write_one(paths(), run, env.export("ses_a"), env, check_drive=False)
    first_target = run.continue_state["target"]
    monkeypatch.setattr(cli, "_save", real_save)
    monkeypatch.setattr(cli, "_uploaded", real_uploaded)
    fresh = cli._Run(paths(), run.record)
    saved, target, _ = cli._write_one(paths(), fresh, env.export("ses_a"), env, check_drive=False)
    assert saved and target != aid
    assert (target != first_target) if crash_point == "before_stage" else (target == first_target)
    assert "latest" in document_of(target)


@pytest.mark.parametrize("baseline", [None, "different"])
def test_c8_no_raw_unknown_baseline_forks(env, capsys, baseline):
    from agora import cli, header as h
    aid, run = _run_for(capsys)
    path = paths().mirror / aid.split(":")[1] / "session.md"
    hdr, body = h.split_document(path.read_text())
    h.agora_of(hdr).pop("raw")
    path.write_text(h.dump_document(hdr, body))
    if baseline is not None:
        run.record["parent"]["session_md5"] = baseline
    env.sessions["ses_a"].append("latest")
    saved, target, _ = cli._write_one(paths(), run, env.export("ses_a"), env, check_drive=False)
    assert saved and target != aid


def test_c10_done_only_is_kept_then_recovered(env, capsys, monkeypatch):
    from agora import cli, header as h, store
    aid, run = _run_for(capsys)
    p = paths()
    ulid = aid.split(":")[1]
    hdr = header_of(aid)
    raw = (p.mirror / ulid / store.raw_name(h.agora_of(hdr)["raw"])).read_bytes()
    folder = store.stage(p, hdr, "previous", raw, update=True, kind="continue")
    done = p.outbox / f".done-{ulid}"
    folder.rename(done)
    kicked = []
    monkeypatch.setattr(store, "kick_uploader", lambda p: kicked.append(True))
    env.sessions["ses_a"].append("latest")
    saved, target, _ = cli._write_one(p, run, env.export("ses_a"), env, check_drive=False)
    assert saved is None and target == aid and kicked
    done.rename(folder)
    saved, target, _ = cli._write_one(p, run, env.export("ses_a"), env, check_drive=False)
    assert saved and target == aid and "latest" in document_of(aid)


def test_merge_summary_raw_does_not_track_loaded_body(env, capsys, monkeypatch):
    import json
    from agora import header as h, store
    from test_cli_sync import run
    monkeypatch.setattr(env, "summarize", lambda prompt, workdir: (
        json.dumps({"purpose": "summary", "decisions": [], "progress": "ongoing", "open_questions": []}),
        "fake-model"), raising=False)
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["other", "answer"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    code, merged, err = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    assert code == 0, err
    md = paths().mirror / merged.split(":")[1] / "session.md"
    hdr, body = h.split_document(md.read_text())
    raw = h.agora_of(hdr)["raw"]
    assert h.agora_of(hdr)["relation"] == "merge" and store.raw_kind(raw) == "chunks"
    changed = h.dump_document(hdr, body + "\nchanged reading\n")
    other_hdr, other_body = h.split_document(changed)
    assert other_body != body
    assert h.agora_of(other_hdr)["raw"]["md5"] == raw["md5"]


def test_merge_external_reading_change_is_not_overwritten(env, capsys, monkeypatch):
    import json
    from agora import cli, header as h
    from test_cli_sync import on_drive, run
    monkeypatch.setattr(env, "summarize", lambda prompt, workdir: (
        json.dumps({"purpose": "summary", "decisions": [], "progress": "ongoing", "open_questions": []}),
        "fake-model"), raising=False)
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["other", "answer"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    code, merged, err = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    assert code == 0, err
    path = paths().mirror / merged.split(":")[1] / "session.md"
    hdr, body = h.split_document(path.read_text())
    from agora import store
    loaded_md5 = store.md5_file(path)
    changed = h.dump_document(hdr, body + "\nexternal reading change\n")
    path.write_text(changed)
    remote = on_drive(merged) / "session.md"
    remote.write_text(changed)
    record = {"agora_id": merged, "agent": "opencode", "dir": "/tmp", "agent_session_id": "ses_a",
              "parent": {"id": merged, "raw_md5": None, "session_md5": loaded_md5}}
    env.sessions["ses_a"].append("continued content")
    cli._write_one(paths(), cli._Run(paths(), record), env.export("ses_a"), env, check_drive=True)
    assert remote.read_text() == changed, "the merge reading change was overwritten"


def test_c1_periodic_conflict_warns_after_no_further_content(env, capsys, monkeypatch, tmp_path):
    import shutil
    from agora import cli, store
    from test_cli_sync import _continue
    _, aid, _ = _import(capsys)
    p = paths()
    ulid = aid.split(":")[1]
    other = store.Paths(tmp_path / "other-config", tmp_path / "other-cache", tmp_path / "other-state")
    store.sync(other, kick=False, strict=True)
    env.sessions["ses_remote"] = ["remote content", "remote answer"]
    published = []
    old_hook = cli.fork_ops.hit_test_hook
    def hook(name, *args):
        if name == "save_continue_before_lock" and not published:
            published.append(True)
            hdr = store.Index(other).header(ulid)
            export = env.export("ses_remote")
            body = cli.reading_of(env, export)
            cli._apply_writeback_fields(hdr, env, export, body)
            cli._save(other, hdr, body, export.raw_source(), update=True)
            shutil.copytree(other.mirror / ulid, p.mirror / ulid, dirs_exist_ok=True)
        return old_hook(name, *args)
    monkeypatch.setattr(cli.fork_ops, "hit_test_hook", hook)
    env.speak_rounds = 1
    code, target, err = _continue(capsys, aid)
    assert published and code == 0 and target != aid
    assert err.count(f"agora-forked {aid} {target}") == 1
    assert err.count(f"[agora] 在你接續的時候被別處改過，另存成 {target}；原來那個不動") == 1
    assert env.collects >= 2


def test_c2_confirmed_write_then_crash_recovery(env, capsys):
    from agora import cli
    aid, run = _run_for(capsys)
    pending, lock = cli._write_pending(paths(), run.record)
    run.pending, run.lock = pending, lock
    env.sessions["ses_a"].append("first")
    saved, target, _ = cli._write_one(paths(), run, env.export("ses_a"), env, check_drive=True)
    assert saved and target == aid
    lock.close()
    env.sessions["ses_a"].append("after crash")
    cli.recover_pending(paths())
    assert not pending.exists()
    assert "after crash" in document_of(aid)
    assert len([hdr for _, hdr, _ in __import__('agora').store.Index(paths()).search([]) if hdr['id'] != aid]) == 0


@pytest.mark.parametrize("remote_variant", ["loaded", "earlier", "different"])
def test_c6_two_runs_follow_their_own_conflict_branches(env, capsys, monkeypatch, remote_variant):
    import json
    from agora import cli, header as h, store
    aid, first = _run_for(capsys)
    p = paths()
    ulid = aid.split(":")[1]
    second = cli._Run(p, dict(first.record, continue_id=h.new_ulid()))
    original = header_of(aid)
    loaded = env.export("ses_a")
    monkeypatch.setattr(cli, "_uploaded", lambda *a, **kw: True)
    if remote_variant == "loaded":
        env.sessions["ses_a"] = json.loads(loaded.raw)["m"]
    elif remote_variant == "earlier":
        env.sessions["ses_a"].append("earlier")
        previous = env.export("ses_a")
        saved, target, _ = cli._write_one(p, first, previous, env, check_drive=False)
        assert saved and target == aid
    else:
        env.sessions["ses_a"].append("different")
    exported = env.export("ses_a")
    env.sessions["ses_remote"] = ["remote", "answer"]
    other = env.export("ses_remote")
    hdr = dict(original)
    store.stage(p, hdr, "remote body", other.raw_source(), update=True, kind="continue")
    original_entry = (p.outbox / ulid / "session.md").read_bytes()
    if remote_variant == "earlier":
        first.last_md5 = None
    _, target1, _ = cli._write_one(p, first, exported, env, check_drive=False)
    _, target2, _ = cli._write_one(p, second, exported, env, check_drive=False)
    assert target1 != aid and target2 not in (aid, target1)
    assert (p.outbox / ulid / "session.md").read_bytes() == original_entry
    for run_obj, own_target in ((first, target1), (second, target2), (first, target1), (second, target2)):
        env.sessions["ses_a"].append("next")
        saved, target, _ = cli._write_one(p, run_obj, env.export("ses_a"), env, check_drive=False)
        assert saved and target == own_target
    headers = [hdr for _, hdr, _ in store.Index(p).search([]) if hdr["id"] != aid]
    assert {hdr["id"] for hdr in headers} == {target1, target2}


def _merge_run(env, capsys, monkeypatch, with_raw):
    import json
    from agora import cli, header as h, store
    from test_cli_sync import run, on_drive
    monkeypatch.setattr(env, "summarize", lambda prompt, workdir: (
        json.dumps({"purpose": "summary", "decisions": [], "progress": "ongoing", "open_questions": []}),
        "fake-model"), raising=False)
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["other", "answer"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    code, merged, err = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    assert code == 0, err
    path = paths().mirror / merged.split(":")[1] / "session.md"
    hdr, body = h.split_document(path.read_text())
    if not with_raw:
        h.agora_of(hdr).pop("raw", None)
        content = h.dump_document(hdr, body)
        path.write_text(content)
        (on_drive(merged) / "session.md").write_text(content)
    digest = store.md5_file(path)
    record = {"agora_id": merged, "agent": "opencode", "dir": "/tmp", "agent_session_id": "ses_a",
              "parent": {"id": merged, "raw_md5": None, "session_md5": digest}}
    return merged, cli._Run(paths(), record), path


@pytest.mark.parametrize("with_raw", [False, True])
@pytest.mark.parametrize("change", ["none", "reading", "tags", "old_record", "after_write_tags"])
def test_c8_merge_baseline_and_later_own_version(env, capsys, monkeypatch, with_raw, change):
    from agora import cli, header as h
    from test_cli_sync import on_drive
    aid, run, path = _merge_run(env, capsys, monkeypatch, with_raw)
    env.sessions["ses_a"].append("first")
    if change == "after_write_tags":
        saved, target, _ = cli._write_one(paths(), run, env.export("ses_a"), env, check_drive=True)
        assert saved and target == aid
        env.sessions["ses_a"].append("second")
    hdr, body = h.split_document(path.read_text())
    if change == "reading":
        body += "\nexternal reading\n"
    elif change in ("tags", "after_write_tags"):
        hdr["tags"] = ["external"]
    elif change == "old_record":
        run.record["parent"].pop("session_md5")
    if change in ("reading", "tags", "after_write_tags"):
        doc = h.dump_document(hdr, body)
        path.write_text(doc)
        (on_drive(aid) / "session.md").write_text(doc)
    saved, target, _ = cli._write_one(paths(), run, env.export("ses_a"), env, check_drive=True)
    assert saved
    if change in ("none", "after_write_tags"):
        assert target == aid
    else:
        assert target != aid


def test_c8_failed_merge_write_can_retry(env, capsys, monkeypatch):
    from agora import cli
    aid, run, _ = _merge_run(env, capsys, monkeypatch, True)
    env.sessions["ses_a"].append("first")
    real_save = cli._save
    def fail(*args, **kwargs):
        raise OSError("simulated stage failure")
    monkeypatch.setattr(cli, "_save", fail)
    with pytest.raises(OSError):
        cli._write_one(paths(), run, env.export("ses_a"), env, check_drive=False)
    monkeypatch.setattr(cli, "_save", real_save)
    saved, target, _ = cli._write_one(paths(), run, env.export("ses_a"), env, check_drive=False)
    assert saved and target == aid


@pytest.mark.parametrize("crash", ["before_stage", "before_remember", "after_remember"])
def test_c7_pending_recovery_at_each_conflict_step(env, capsys, monkeypatch, crash):
    from agora import cli, store
    aid, run = _run_for(capsys)
    p = paths()
    pending, lock = cli._write_pending(p, run.record)
    run.pending, run.lock = pending, lock
    run.record["parent"]["raw_md5"] = "b" * 32
    # Persist the simulated old loaded version before recovery reconstructs the record.
    import json
    lock.seek(0)
    lock.truncate()
    lock.write(json.dumps(run.record))
    lock.flush()
    env.sessions["ses_a"].append("work before crash")
    real_save, real_remember, real_uploaded = cli._save, store.remember, cli._uploaded
    def fail(*args, **kwargs):
        raise RuntimeError("simulated interruption")
    if crash == "before_stage":
        monkeypatch.setattr(cli, "_save", fail)
    elif crash == "before_remember":
        monkeypatch.setattr(store, "remember", fail)
    else:
        monkeypatch.setattr(cli, "_uploaded", fail)
    with pytest.raises(RuntimeError):
        cli._write_one(p, run, env.export("ses_a"), env, check_drive=False)
    first = run.continue_state["target"]
    lock.close()
    monkeypatch.setattr(cli, "_save", real_save)
    monkeypatch.setattr(store, "remember", real_remember)
    monkeypatch.setattr(cli, "_uploaded", real_uploaded)
    capsys.readouterr()
    cli.recover_pending(p)
    err = capsys.readouterr().err
    assert not pending.exists()
    extras = [hdr["id"] for _, hdr, _ in store.Index(p).search([]) if hdr["id"] != aid]
    assert len(extras) == 1
    assert (extras[0] != first) if crash == "before_stage" else (extras[0] == first)
    assert f"agora-forked {aid} {extras[0]}" in err
    assert "work before crash" in document_of(extras[0])


def test_c9_finish_failure_preserves_pending(env, capsys, monkeypatch):
    from agora import cli, store
    aid, run = _run_for(capsys)
    env.sessions["ses_a"].append("latest")
    def broken(*args, **kwargs):
        raise store.StoreError("simulated failure")
    monkeypatch.setattr(store, "_finish_crashed_swap", broken)
    saved, target, _ = cli._write_one(paths(), run, env.export("ses_a"), env, check_drive=True)
    assert saved is None and target == aid and run.pending_kept


def test_c10_state_write_failure_preserves_pending(env, capsys, monkeypatch):
    from agora import cli, store
    aid, run = _run_for(capsys)
    env.sessions["ses_a"].append("latest")
    def broken(*args, **kwargs):
        raise OSError("simulated failure")
    monkeypatch.setattr(store, "write_continue_state", broken)
    saved, target, _ = cli._write_one(paths(), run, env.export("ses_a"), env, check_drive=True)
    assert saved is None and target == aid and run.pending_kept


def test_c10_missing_mirror_stale_index_remote_changed(env, capsys):
    import shutil
    from agora import cli, header as h, store
    from test_cli_sync import on_drive
    aid, run = _run_for(capsys)
    p = paths()
    ulid = aid.split(":")[1]
    before = store.Index(p).header(ulid)
    remote = on_drive(aid) / "session.md"
    hdr, body = h.split_document(remote.read_text())
    hdr["description"] = "different remote"
    changed = h.dump_document(hdr, body)
    remote.write_text(changed)
    shutil.rmtree(p.mirror / ulid)
    assert store.Index(p).header(ulid) == before
    env.sessions["ses_a"].append("latest")
    saved, target, _ = cli._write_one(p, run, env.export("ses_a"), env, check_drive=True)
    assert saved is None and target == aid and run.pending_kept
    assert remote.read_text() == changed


def test_loaded_merge_digest_is_from_document_used_for_launch(env, capsys, monkeypatch):
    import json
    from agora import store
    from test_cli_sync import run, _continue, _pending_record_when_the_agent_starts
    monkeypatch.setattr(env, "summarize", lambda prompt, workdir: (
        json.dumps({"purpose": "summary", "decisions": [], "progress": "ongoing", "open_questions": []}),
        "fake-model"), raising=False)
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["other", "answer"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    _, merged, _ = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    path = paths().mirror / merged.split(":")[1] / "session.md"
    expected = store.md5_file(path)
    records = []
    _pending_record_when_the_agent_starts(monkeypatch, records)
    env.speak_rounds = 0
    code, target, _ = _continue(capsys, merged)
    assert code == 0 and target in ("", merged)
    assert records[0]["parent"]["raw_md5"] is None
    assert records[0]["parent"]["session_md5"] == expected


def test_pending_identity_two_same_fields_after_move(env, capsys):
    from agora import cli, header as h, store
    aid, first = _run_for(capsys)
    p = paths()
    first.record["started_at"] = "2026-10-11T00:00:00Z"
    path1, lock1 = cli._write_pending(p, first.record)
    first.pending, first.lock = path1, lock1
    key1 = store.continue_state_path(p, first.record, path1)
    store.write_continue_state(key1, {"written": ["a" * 32]})
    cli._follow(first, f"agora:{h.new_ulid()}", note=False)
    second_record = {k: v for k, v in first.record.items() if k != "continue_id"}
    path2, lock2 = cli._write_pending(p, second_record)
    try:
        key2 = store.continue_state_path(p, second_record, path2)
        assert key1 != key2
        store.write_continue_state(key2, {"written": ["b" * 32]})
        first.pending.unlink()
        store.delete_continue_state(key1)
        assert store.read_continue_state(key2)["written"] == ["b" * 32]
    finally:
        lock1.close()
        lock2.close()


def test_c9_recovery_waits_for_current_id_lock(env, capsys):
    import threading
    from agora import cli, header as h, store
    aid, run = _run_for(capsys)
    p = paths()
    ulid = aid.split(":")[1]
    hdr = header_of(aid)
    raw = (p.mirror / ulid / store.raw_name(h.agora_of(hdr)["raw"])).read_bytes()
    folder = store.stage(p, hdr, "previous", raw, update=True, kind="continue")
    folder.rename(p.outbox / f".old-{ulid}")
    pending, lock = cli._write_pending(p, run.record)
    lock.close()
    env.sessions["ses_a"].append("latest")
    done = threading.Event()
    with store.session_write_lock(p, ulid):
        worker = threading.Thread(target=lambda: (cli.recover_pending(p), done.set()))
        worker.start()
        assert not done.wait(timeout=0.3)
        assert (p.outbox / f".old-{ulid}").is_dir()
    worker.join(timeout=30)
    assert done.is_set() and not pending.exists()
    assert "latest" in document_of(aid)


def test_changed_merge_header_loads_raw_without_session_digest(env, capsys, tmp_path):
    import copy
    from agora import cli, header as h
    aid, _ = _run_for(capsys)
    stale = copy.deepcopy(header_of(aid))
    h.agora_of(stale)["relation"] = "merge"
    state = {"agent": "opencode", "source_id": aid, "parent": stale, "fork": False,
             "updates": {}, "add_tags": [], "workdir": str(tmp_path), "headless": False}
    result = cli._load_for_launch(paths(), state)
    assert result["parent_session_md5"] is None
    assert result["parent_md5"] == h.agora_of(header_of(aid))["raw"]["md5"]


def test_c1_periodic_conflict_followed_by_another_round(env, capsys, monkeypatch):
    from agora import cli, store
    aid, run = _run_for(capsys)
    p = paths()
    ulid = aid.split(":")[1]
    env.sessions["ses_remote"] = ["remote", "reply"]
    other = env.export("ses_remote")
    hdr = header_of(aid)
    store.stage(p, hdr, "remote version", other.raw_source(), update=True, kind="continue")
    before = (p.outbox / ulid / "session.md").read_bytes()
    monkeypatch.setattr(cli, "_uploaded", lambda *a, **kw: True)
    cli._periodic_write(run, env)
    target = run.target
    assert target != aid and run.failures == 0
    cli._periodic_write(run, env)
    assert run.target == target and run.failures == 0
    assert "ZZ 第 2 次發言" in document_of(target)
    assert (p.outbox / ulid / "session.md").read_bytes() == before
    assert {hdr["id"] for _, hdr, _ in store.Index(p).search([]) if hdr["id"] != aid} == {target}


def test_c10_state_read_failure_preserves_pending(env, capsys, monkeypatch):
    from agora import cli, store
    aid, run = _run_for(capsys)
    env.sessions["ses_a"].append("latest")
    def broken(*args, **kwargs):
        raise PermissionError("simulated read failure")
    monkeypatch.setattr(store, "read_continue_state", broken)
    saved, target, _ = cli._write_one(paths(), run, env.export("ses_a"), env, check_drive=True)
    assert saved is None and target == aid and run.pending_kept


def test_c4_new_remote_raw_after_snapshot_stays_in_outbox(env, capsys, monkeypatch, tmp_path):
    import shutil
    from agora import cli, store
    from test_cli_sync import on_drive
    aid, run = _run_for(capsys)
    p = paths()
    ulid = aid.split(":")[1]
    other = store.Paths(tmp_path / "remote-config", tmp_path / "remote-cache", tmp_path / "remote-state")
    store.sync(other, kick=False, strict=True)
    env.sessions["ses_remote"] = ["different remote conversation", "remote reply"]
    changed = []
    real_hook = cli.fork_ops.hit_test_hook
    def hook(name, *args):
        if name == "save_continue_locked" and not changed:
            changed.append(None)
            hdr = store.Index(other).header(ulid)
            exported = env.export("ses_remote")
            body = cli.reading_of(env, exported)
            cli._apply_writeback_fields(hdr, env, exported, body)
            cli._save(other, hdr, body, exported.raw_source(), update=True)
            shutil.copytree(other.mirror / ulid, p.mirror / ulid, dirs_exist_ok=True)
            changed[0] = (on_drive(aid) / "session.md").read_bytes()
        return real_hook(name, *args)
    monkeypatch.setattr(cli.fork_ops, "hit_test_hook", hook)
    env.sessions["ses_a"].append("local continuation")
    cli._write_one(p, run, env.export("ses_a"), env, check_drive=True)
    assert (on_drive(aid) / "session.md").read_bytes() == changed[0]
    assert (p.outbox / ulid / "session.md").is_file()


def test_fix_state_without_hardlinks(tmp_path, monkeypatch):
    from agora import store
    p = store.Paths(tmp_path / 'config', tmp_path / 'cache', tmp_path / 'state')
    pending = tmp_path / 'pending'
    pending.write_text('{}')
    def unsupported(*args):
        raise OSError('hard links unsupported')
    monkeypatch.setattr(store.os, 'link', unsupported)
    rec = {'continue_id': 'unique'}
    assert store.continue_state_path(p, rec, pending) == store.continue_state_path(p, rec, None)
    assert store.continue_state_path(p, {}, pending).suffix == '.json'


def test_fix_conflict_state_failure_keeps_pending(env, capsys, monkeypatch):
    from agora import cli, store
    aid, run = _run_for(capsys)
    run.record['parent']['raw_md5'] = 'b' * 32
    monkeypatch.setattr(store, 'write_continue_state', lambda *a, **k: (_ for _ in ()).throw(OSError('failed')))
    env.sessions['ses_a'].append('latest')
    saved, target, _ = cli._write_one(paths(), run, env.export('ses_a'), env, check_drive=True)
    assert saved is None and target == aid and run.pending_kept


def test_fix_adopted_rescue_conflict_names_child(env, capsys, monkeypatch):
    from agora import cli, header as h
    from test_cli_sync import _stage_rescue
    aid, run = _run_for(capsys)
    child = 'agora:' + _stage_rescue(aid)
    child_hdr, _ = h.split_document((paths().outbox / child.split(':')[1] / 'session.md').read_text())
    calls = iter([(aid, header_of(aid), True), (child, child_hdr, False)])
    monkeypatch.setattr(cli, '_write_target', lambda *a, **k: next(calls))
    monkeypatch.setattr(cli, '_find_rescue', lambda *a, **k: (child, child_hdr))
    run.record['parent']['raw_md5'] = 'b' * 32
    env.sessions['ses_a'].append('latest')
    saved, target, note = cli._write_one(paths(), run, env.export('ses_a'), env, check_drive=False)
    assert saved and h.agora_of(header_of(target))['conflict_from'] == child
    assert f'agora-forked {child} {target}' in note


def test_fix_deleted_merge_parent_excludes_session_digest(env, capsys, monkeypatch):
    from agora import cli, header as h
    aid, run = _run_for(capsys)
    run.record['parent']['session_md5'] = 'a' * 32
    monkeypatch.setattr(cli, '_write_target', lambda *a, **k: (aid, header_of(aid), True))
    env.sessions['ses_a'].append('latest')
    saved, target, _ = cli._write_one(paths(), run, env.export('ses_a'), env, check_drive=False)
    assert saved and 'session_md5' not in h.agora_of(header_of(target))['parents'][0]


def test_fix_saved_target_moves_pending_before_skipped_write(env, capsys, monkeypatch):
    from agora import cli, store
    aid, run = _run_for(capsys)
    run.record['parent']['raw_md5'] = 'b' * 32
    run.record['continue_id'] = 'stable-test-id'
    env.sessions['ses_a'].append('latest')
    _, target, _ = cli._write_one(paths(), run, env.export('ses_a'), env, check_drive=False)
    pending, lock = cli._write_pending(paths(), run.record)
    fresh = cli._Run(paths(), run.record)
    fresh.pending, fresh.lock = pending, lock
    fresh.last_md5 = env.export('ses_a').raw_digest()
    try:
        cli._write_one(paths(), fresh, None, env, check_drive=False)
        assert fresh.target == target and fresh.pending != pending and fresh.pending.exists()
    finally:
        lock.close()


def test_1096_continue_reexports_after_live_import(claude_lab, capsys):
    from agora import cli, header as h, store
    from agora.agents import claude
    from test_cli_sync import CL_SID, _import_claude

    aid = _import_claude(capsys)
    p = paths()
    record = {'agora_id': aid, 'agent': 'claude', 'dir': str(claude_lab['work']),
              'agent_session_id': CL_SID, 'before_count': 0,
              'parent': {'id': aid, 'raw_md5': h.agora_of(header_of(aid))['raw']['md5']}}
    pending, lock = cli._write_pending(p, record)
    run = cli._Run(p, record, pending=pending, lock=lock)
    path = claude.find_jsonl(CL_SID, claude_lab['work'])
    try:
        with path.open('a') as f:
            f.write('{"type":"user","message":{"role":"user","content":"earlier"}}\n')
        earlier = cli._collect_new(run, claude.ADAPTER)
        with path.open('a') as f:
            f.write('{"type":"user","message":{"role":"user","content":"latest"}}\n')
        cli._import_one(claude.ADAPTER, CL_SID, {}, p, store.Index(p))
        saved, target, _ = cli._write_one(p, run, earlier, claude.ADAPTER, check_drive=False)
        assert saved and target == aid
        assert 'latest' in document_of(aid)
    finally:
        lock.close()
        pending.unlink(missing_ok=True)


def test_1096_continue_two_races_forks_without_overwriting(claude_lab, capsys, monkeypatch):
    from agora import cli, header as h, store
    from agora.agents import claude
    from test_cli_sync import CL_SID, _import_claude

    aid = _import_claude(capsys)
    p = paths()
    record = {'agora_id': aid, 'agent': 'claude', 'dir': str(claude_lab['work']),
              'agent_session_id': CL_SID, 'before_count': 0,
              'parent': {'id': aid, 'raw_md5': h.agora_of(header_of(aid))['raw']['md5']}}
    pending, lock = cli._write_pending(p, record)
    run = cli._Run(p, record, pending=pending, lock=lock)
    path = claude.find_jsonl(CL_SID, claude_lab['work'])
    with path.open('a') as f:
        f.write('{"type":"user","message":{"role":"user","content":"starting"}}\n')
    earlier = cli._collect_new(run, claude.ADAPTER)
    writes = []
    original_hook = cli.fork_ops.hit_test_hook

    def hook(name, *args):
        if name == 'save_continue_before_lock' and len(writes) < 3:
            with path.open('a') as f:
                f.write('{"type":"user","message":{"role":"user","content":"race %s"}}\n' % len(writes))
            cli._import_one(claude.ADAPTER, CL_SID, {}, p, store.Index(p))
            writes.append(h.agora_of(header_of(aid))['raw']['md5'])
        return original_hook(name, *args)

    monkeypatch.setattr(cli.fork_ops, 'hit_test_hook', hook)
    try:
        saved, target, _ = cli._write_one(p, run, earlier, claude.ADAPTER, check_drive=False)
        assert len(writes) == 3
        assert saved and target != aid
        assert h.agora_of(header_of(aid))['raw']['md5'] == writes[-1]
        assert h.agora_of(header_of(target))['conflict_from'] == aid
        assert 'race 2' in document_of(aid)
    finally:
        lock.close()
        if run.pending:
            run.pending.unlink(missing_ok=True)


def test_1096_changed_target_bypasses_fingerprint_skip(claude_lab, capsys):
    from agora import cli, header as h, store
    from agora.agents import claude
    from test_cli_sync import CL_SID, _import_claude

    aid = _import_claude(capsys)
    p = paths()
    record = {'agora_id': aid, 'agent': 'claude', 'dir': str(claude_lab['work']),
              'agent_session_id': CL_SID, 'before_count': 0,
              'parent': {'id': aid, 'raw_md5': h.agora_of(header_of(aid))['raw']['md5']}}
    pending, lock = cli._write_pending(p, record)
    run = cli._Run(p, record, pending=pending, lock=lock)
    path = claude.find_jsonl(CL_SID, claude_lab['work'])
    try:
        with path.open('a') as f:
            f.write('{"type":"user","message":{"role":"user","content":"first"}}\n')
        first = cli._collect_new(run, claude.ADAPTER)
        assert cli._write_one(p, run, first, claude.ADAPTER, check_drive=False)[0]
        with path.open('a') as f:
            f.write('{"type":"user","message":{"role":"user","content":"after import"}}\n')
        cli._import_one(claude.ADAPTER, CL_SID, {}, p, store.Index(p))
        run.fingerprint = cli._fingerprint(record, claude.ADAPTER)
        assert cli._collect_new(run, claude.ADAPTER) is None
        saved, target, _ = cli._write_one(p, run, None, claude.ADAPTER, check_drive=False)
        assert saved and target == aid
        assert 'after import' in document_of(aid)
        assert run.last_md5 == h.agora_of(header_of(aid))['raw']['md5']
    finally:
        lock.close()
        pending.unlink(missing_ok=True)


def test_1096_unknown_claude_version_still_forks(claude_lab, capsys):
    from agora import cli, header as h, store
    from agora.agents import claude
    from test_cli_sync import CL_SID, _import_claude

    aid = _import_claude(capsys)
    p = paths()
    record = {'agora_id': aid, 'agent': 'claude', 'dir': str(claude_lab['work']),
              'agent_session_id': CL_SID, 'before_count': 0,
              'parent': {'id': aid, 'raw_md5': h.agora_of(header_of(aid))['raw']['md5']}}
    run = cli._Run(p, record)
    path = claude.find_jsonl(CL_SID, claude_lab['work'])
    with path.open('a') as f:
        f.write('{"type":"user","message":{"role":"user","content":"our snapshot"}}\n')
    earlier = cli._collect_new(run, claude.ADAPTER)
    with path.open('a') as f:
        f.write('{"type":"user","message":{"role":"user","content":"unknown version"}}\n')
    foreign = claude.ADAPTER.export(CL_SID, claude_lab['work'])
    cli._save(p, header_of(aid), cli.reading_of(claude.ADAPTER, foreign), foreign.raw_source(), update=True)
    assert foreign.raw_digest() not in store.read_raw_written(p, aid.split(':')[1], 'claude', CL_SID)
    saved, target, _ = cli._write_one(p, run, earlier, claude.ADAPTER, check_drive=False)
    assert saved and target != aid
    assert h.agora_of(header_of(aid))['raw']['md5'] == foreign.raw_digest()
    assert h.agora_of(header_of(target))['conflict_from'] == aid


def test_1096_periodic_child_reports_reexported_digest(claude_lab, capsys, monkeypatch):
    from agora import cli, header as h, store
    from agora.agents import claude
    from test_cli_sync import CL_SID, _import_claude
    from _round_seam import in_process_round_child

    aid = _import_claude(capsys)
    p = paths()
    record = {'agora_id': aid, 'agent': 'claude', 'dir': str(claude_lab['work']),
              'agent_session_id': CL_SID, 'before_count': 0,
              'parent': {'id': aid, 'raw_md5': h.agora_of(header_of(aid))['raw']['md5']}}
    pending, lock = cli._write_pending(p, record)
    run = cli._Run(p, record, pending=pending, lock=lock)
    path = claude.find_jsonl(CL_SID, claude_lab['work'])
    with path.open('a') as f:
        f.write('{"type":"user","message":{"role":"user","content":"child earlier"}}\n')
    collect = cli._collect_new
    seen = []

    def interleaved(child, agent):
        result = collect(child, agent)
        if not seen:
            seen.append(True)
            with path.open('a') as f:
                f.write('{"type":"user","message":{"role":"user","content":"child latest"}}\n')
            cli._import_one(agent, CL_SID, {}, p, store.Index(p))
        return result

    monkeypatch.setattr(cli, '_collect_new', interleaved)
    try:
        payload = in_process_round_child(p, run, claude.ADAPTER)
        assert payload['err'] is None and payload['saved'][0] == aid
        assert payload['last_md5'] == h.agora_of(header_of(aid))['raw']['md5']
        assert 'child latest' in document_of(aid)
    finally:
        lock.close()
        pending.unlink(missing_ok=True)


def test_1096_raw_history_does_not_claim_rescue(env, capsys):
    from agora import cli, store

    aid, run = _run_for(capsys)
    p = paths()
    ulid = aid.split(':')[1]
    env.sessions['ses_a'].append('different rescue version')
    exported = env.export('ses_a')
    cli._save(p, header_of(aid), cli.reading_of(env, exported), exported.raw_source(), update=True, upload=False)
    store.record_raw_written(p, ulid, 'opencode', 'ses_a', exported.raw_digest())
    run.continue_state = {'written': []}
    done = p.outbox / ulid
    assert not cli._claim_is_known(run, done, header_of(aid))


def test_1096_real_periodic_child_interleaves_import(claude_lab, capsys, monkeypatch, tmp_path):
    import os
    import queue
    import select
    import threading
    from agora import cli, continue_shell, header as h, store
    from agora.agents import claude
    from test_cli_sync import CL_SID, _import_claude

    monkeypatch.setattr(continue_shell, '_round_timeout', lambda: 30)
    aid = _import_claude(capsys)
    p = paths()
    record = {'agora_id': aid, 'agent': 'claude', 'dir': str(claude_lab['work']),
              'agent_session_id': CL_SID, 'before_count': 0,
              'parent': {'id': aid, 'raw_md5': h.agora_of(header_of(aid))['raw']['md5']}}
    pending, lock = cli._write_pending(p, record)
    run = cli._Run(p, record, pending=pending, lock=lock)
    path = claude.find_jsonl(CL_SID, claude_lab['work'])
    with path.open('a') as f:
        f.write('{"type":"user","message":{"role":"user","content":"child snapshot"}}\n')
    hooks = tmp_path / 'hooks'
    hooks.mkdir()
    ready, go = hooks / 'save_continue_before_lock.ready', hooks / 'save_continue_before_lock.go'
    os.mkfifo(ready)
    os.mkfifo(go)
    monkeypatch.setenv('AGORA_TEST_HOOK_DIR', str(hooks))
    answers = queue.Queue()

    def child():
        try:
            answers.put(cli._round_child(p, run, claude.ADAPTER, lock.fileno()))
        except Exception as exc:
            answers.put(exc)

    ready_fd = os.open(ready, os.O_RDONLY | os.O_NONBLOCK)
    worker = threading.Thread(target=child, daemon=True)
    worker.start()
    try:
        assert select.select([ready_fd], [], [], 30)[0], 'child did not reach the write lock hook'
        assert os.read(ready_fd, 32)
        ready.unlink()
        with path.open('a') as f:
            f.write('{"type":"user","message":{"role":"user","content":"imported while child paused"}}\n')
        cli._import_one(claude.ADAPTER, CL_SID, {}, p, store.Index(p))
        with go.open('w') as release:
            go.unlink()
            release.write('go')
        payload = answers.get(timeout=30)
        assert isinstance(payload, dict), payload
        assert payload['err'] is None and payload['saved'][0] == aid
        assert payload['last_md5'] == h.agora_of(header_of(aid))['raw']['md5']
        assert 'imported while child paused' in document_of(aid)
    finally:
        os.close(ready_fd)
        if go.exists():
            try:
                release_fd = os.open(go, os.O_WRONLY | os.O_NONBLOCK)
            except OSError:
                go.unlink(missing_ok=True)
            else:
                go.unlink(missing_ok=True)
                os.write(release_fd, b"go")
                os.close(release_fd)
        worker.join(timeout=30)
        lock.close()
        pending.unlink(missing_ok=True)


def test_1096_legacy_raw_skips_unchanged_export_and_idle(claude_lab, capsys, monkeypatch):
    from agora import cli, header as h
    from agora.agents import claude
    from test_cli_sync import CL_SID, _import_claude

    aid = _import_claude(capsys)
    record = {'agora_id': aid, 'agent': 'claude', 'dir': str(claude_lab['work']),
              'agent_session_id': CL_SID}
    run = cli._Run(paths(), record)
    exported = claude.ADAPTER.export(CL_SID, claude_lab['work'])
    run.last_md5 = exported.raw_digest()
    old = header_of(aid)
    h.agora_of(old)['raw'] = {'format': 'legacy'}
    assert cli._raw_md5(old) is None
    monkeypatch.setattr(cli, '_write_target', lambda *a, **k: (aid, old, False))
    def unexpected(*args, **kwargs):
        pytest.fail('unchanged legacy raw must not trigger a collect or write')
    monkeypatch.setattr(cli, '_collect_new', unexpected)
    monkeypatch.setattr(cli, '_save_continue', unexpected)
    assert cli._write_one(paths(), run, None, claude.ADAPTER, check_drive=False)[0] is None
    assert cli._write_one(paths(), run, exported, claude.ADAPTER, check_drive=False)[0] is None


def test_1096_same_last_digest_does_not_skip_changed_target(claude_lab, capsys):
    from agora import cli, header as h, store
    from agora.agents import claude
    from test_cli_sync import CL_SID, _import_claude

    aid = _import_claude(capsys)
    p = paths()
    record = {'agora_id': aid, 'agent': 'claude', 'dir': str(claude_lab['work']),
              'agent_session_id': CL_SID, 'before_count': 0,
              'parent': {'id': aid, 'raw_md5': h.agora_of(header_of(aid))['raw']['md5']}}
    pending, lock = cli._write_pending(p, record)
    run = cli._Run(p, record, pending=pending, lock=lock)
    path = claude.find_jsonl(CL_SID, claude_lab['work'])
    try:
        with path.open('a') as f:
            f.write('{"type":"user","message":{"role":"user","content":"first"}}\n')
        earlier = cli._collect_new(run, claude.ADAPTER)
        assert cli._write_one(p, run, earlier, claude.ADAPTER, check_drive=False)[0]
        assert run.last_md5 == earlier.raw_digest()
        with path.open('a') as f:
            f.write('{"type":"user","message":{"role":"user","content":"imported later"}}\n')
        cli._import_one(claude.ADAPTER, CL_SID, {}, p, store.Index(p))
        saved, target, _ = cli._write_one(p, run, earlier, claude.ADAPTER, check_drive=False)
        assert saved and target == aid
        assert 'imported later' in document_of(aid)
        assert run.last_md5 == h.agora_of(header_of(aid))['raw']['md5'] != earlier.raw_digest()
    finally:
        lock.close()
        pending.unlink(missing_ok=True)


def test_1096_recollects_when_target_changes_to_known_version(claude_lab, capsys, monkeypatch):
    from agora import cli, header as h, store
    from agora.agents import claude
    from test_cli_sync import CL_SID, _import_claude

    aid = _import_claude(capsys)
    p = paths()
    record = {'agora_id': aid, 'agent': 'claude', 'dir': str(claude_lab['work']),
              'agent_session_id': CL_SID, 'before_count': 0,
              'parent': {'id': aid, 'raw_md5': h.agora_of(header_of(aid))['raw']['md5']}}
    pending, lock = cli._write_pending(p, record)
    run = cli._Run(p, record, pending=pending, lock=lock)
    path = claude.find_jsonl(CL_SID, claude_lab['work'])
    with path.open('a') as f:
        f.write('{"type":"user","message":{"role":"user","content":"initial"}}\n')
    earlier = cli._collect_new(run, claude.ADAPTER)
    rounds = []
    original = cli.fork_ops.hit_test_hook
    def hook(name, *args):
        if name == 'save_continue_before_lock' and len(rounds) < 2:
            with path.open('a') as f:
                f.write('{"type":"user","message":{"role":"user","content":"race %s"}}\n' % len(rounds))
            cli._import_one(claude.ADAPTER, CL_SID, {}, p, store.Index(p))
            digest = h.agora_of(header_of(aid))['raw']['md5']
            rounds.append(digest)
            if len(rounds) == 2:
                run.continue_state['written'].append(digest)
        return original(name, *args)
    monkeypatch.setattr(cli.fork_ops, 'hit_test_hook', hook)
    try:
        saved, target, _ = cli._write_one(p, run, earlier, claude.ADAPTER, check_drive=False)
        assert saved and target == aid and len(rounds) == 2
        assert 'race 1' in document_of(aid)
        assert run.last_md5 == rounds[-1]
    finally:
        lock.close()
        pending.unlink(missing_ok=True)

@pytest.mark.parametrize('idle,retry', [(True, False), (False, False), (False, True)])
def test_1096_foreign_version_does_not_write_unchanged_conversation(claude_lab, capsys, monkeypatch, idle, retry):
    from agora import cli, header as h, store
    from agora.agents import claude
    from test_cli_sync import CL_SID, _import_claude

    aid = _import_claude(capsys)
    p = paths()
    record = {'agora_id': aid, 'agent': 'claude', 'dir': str(claude_lab['work']),
              'agent_session_id': CL_SID, 'before_count': 0,
              'parent': {'id': aid, 'raw_md5': h.agora_of(header_of(aid))['raw']['md5']}}
    run = cli._Run(p, record)
    path = claude.find_jsonl(CL_SID, claude_lab['work'])
    with path.open('a') as f:
        f.write('{"type":"user","message":{"role":"user","content":"local"}}\n')
    original = path.read_bytes()
    exported = cli._collect_new(run, claude.ADAPTER)
    assert cli._write_one(p, run, exported, claude.ADAPTER, check_drive=False)[0]
    with path.open('a') as f:
        f.write('{"type":"user","message":{"role":"user","content":"foreign"}}\n')
    foreign = claude.ADAPTER.export(CL_SID, claude_lab['work'])
    path.write_bytes(original)
    cli._save(p, header_of(aid), cli.reading_of(claude.ADAPTER, foreign), foreign.raw_source(), update=True)
    before = set(store.Drive(p).list_sessions())
    collect = cli._collect_new
    collected = []
    def track_collect(*args, **kwargs):
        collected.append(True)
        return collect(*args, **kwargs)
    monkeypatch.setattr(cli, '_collect_new', track_collect)
    if retry:
        resolve = cli._write_target
        save = cli._save_continue
        count = [0]
        def target_once(*args, **kwargs):
            target, hdr, is_new = resolve(*args, **kwargs)
            count[0] += 1
            return target, hdr, count[0] == 1 or is_new
        def retarget_once(*args, **kwargs):
            if count[0] == 1:
                raise cli._Retarget()
            return save(*args, **kwargs)
        monkeypatch.setattr(cli, '_write_target', target_once)
        monkeypatch.setattr(cli, '_save_continue', retarget_once)
    saved, target, _ = cli._write_one(p, run, None if idle else exported, claude.ADAPTER, check_drive=False)
    assert saved is None and target == aid
    assert set(store.Drive(p).list_sessions()) == before
    assert not collected

@pytest.mark.parametrize('retry', [False, True])
def test_1096_moved_target_is_written_even_if_digest_unchanged(env, capsys, monkeypatch, retry):
    from agora import cli, header as h
    from test_cli_sync import _stage_rescue

    aid, run = _run_for(capsys)
    env.sessions['ses_a'].append('latest')
    exported = env.export('ses_a')
    assert cli._write_one(paths(), run, exported, env, check_drive=False)[0]
    child = 'agora:' + _stage_rescue(aid)
    child_hdr, _ = h.split_document((paths().outbox / child.split(':')[1] / 'session.md').read_text())
    targets = iter([(aid, header_of(aid), True), (child, child_hdr, False)] if retry
                   else [(child, child_hdr, False)])
    monkeypatch.setattr(cli, '_write_target', lambda *a, **k: next(targets))
    calls = []
    def save(*args, **kwargs):
        calls.append(kwargs['target_id'])
        if retry and len(calls) == 1:
            raise cli._Retarget()
        return (child, True), None, exported.raw_digest()
    monkeypatch.setattr(cli, '_save_continue', save)
    saved, target, _ = cli._write_one(paths(), run, exported, env, check_drive=False)
    assert saved and target == child and calls[-1] == child


def test_1098_recollect_keeps_previous_note(env, capsys, monkeypatch):
    from agora import cli

    aid, run = _run_for(capsys)
    hdr = header_of(aid)
    exported = env.export('ses_a')
    digest = exported.raw_digest()
    calls = []

    def fake_once(*args, **kwargs):
        calls.append(kwargs['retries'])
        if len(calls) == 1:
            raise cli._Recollect(digest, aid, hdr, 'first-round-note')
        if len(calls) == 2:
            raise cli._Recollect(digest, aid, hdr, None)
        return (aid, True), None, digest

    monkeypatch.setattr(cli, '_save_continue_once', fake_once)
    monkeypatch.setattr(cli, '_recollect_continue', lambda *a, **k: exported)
    saved, note, out_digest = cli._save_continue(
        paths(), run, env, exported, target_id=aid, hdr=hdr, is_new=False
    )
    assert saved == (aid, True)
    assert note == 'first-round-note'
    assert out_digest == digest
    assert calls == [0, 1, 2]
