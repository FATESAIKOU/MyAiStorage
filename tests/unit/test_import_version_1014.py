import _guard  # noqa: F401

import pytest

from agora import cli, header as h, store
from test_cli_sync import env, claude_lab, paths, _import, header_of, document_of  # noqa: F401


def _other_machine(tmp_path):
    other_cfg = tmp_path / "other_config"
    other_cache = tmp_path / "other_cache"
    other_state = tmp_path / "other_state"
    for d in (other_cfg, other_cache, other_state):
        d.mkdir(parents=True, exist_ok=True)
    return store.Paths(other_cfg, other_cache, other_state)


def _save_from_other(p_b, env, aid, session_id="ses_a"):
    store.sync(p_b, kick=False, strict=True)
    b_hdr = header_of(aid)
    b_exported = env.export(session_id)
    b_body = cli.reading_of(env, b_exported)
    b_new_hdr = dict(b_hdr)
    b_new_hdr["agora"] = dict(b_hdr["agora"])
    b_new_hdr["agora"]["source"] = cli._source(env, b_exported)
    b_new_hdr["agora"]["updated_at"] = h.now_iso()
    cli._save(p_b, b_new_hdr, b_body, b_exported.raw_source(), update=True)
    return b_exported.raw_digest()


def _run_import(capsys, *extra):
    capsys.readouterr()
    rc = cli.main(["import", "session", "--agent", "opencode", "--external-session-id", "ses_a", *extra])
    captured = capsys.readouterr()
    return rc, captured.out.strip(), captured.err


def test_c1_other_machine_version_is_not_overwritten_by_import(env, capsys, tmp_path):
    """C-1014-1: A imports S (V1) -> B writes V2 into S -> A syncs -> A imports -> V2 survives."""
    rc, aid, _ = _import(capsys)
    assert rc == 0
    p_a = paths()
    v1_md5 = h.agora_of(header_of(aid))["raw"]["md5"]

    p_b = _other_machine(tmp_path)
    env.sessions["ses_a"].append("from-B-v2")
    v2_md5 = _save_from_other(p_b, env, aid)
    assert v2_md5 != v1_md5

    store.sync(p_a, kick=False, strict=True)
    assert h.agora_of(header_of(aid))["raw"]["md5"] == v2_md5

    env.sessions["ses_a"].pop()
    env.sessions["ses_a"].extend(["from-A-v3", "from-A-v4"])
    rc2, out_id, err = _run_import(capsys)
    assert rc2 in (0, 3)
    assert out_id != aid, f"V2 was overwritten in place: out={out_id}, aid={aid}"
    assert h.agora_of(header_of(aid))["raw"]["md5"] == v2_md5
    assert f"agora-forked {aid} {out_id}" in err.splitlines()   # MLP#3399: a whole line, parsed by the sidecar
    assert f"[agora] 無法確認這個 session 的現在版本是本機寫的，另存成 {out_id}；原來那個不動" in err
    new_hdr = header_of(out_id)
    assert h.agora_of(new_hdr)["conflict_from"] == aid
    assert h.agora_of(new_hdr)["parents"][0] == {"id": aid, "raw_md5": None}


def test_c2_own_writes_update_in_place(env, capsys, monkeypatch):
    """C-1014-2: import->import, import->continue writeback->import, --session->import update in place."""
    rc, aid, _ = _import(capsys)
    assert rc == 0
    p = paths()

    # import -> import
    env.sessions["ses_a"].append("turn-2")
    rc2, out2, err2 = _run_import(capsys)
    assert rc2 == 0 and out2 == aid and "agora-forked" not in err2

    # continue writeback -> import (clear record before _write_one to prove _save_continue records)
    ulid = aid.split(":")[1]
    hdr = header_of(aid)
    rec = {"agora_id": aid, "agent": "opencode", "dir": "/tmp", "agent_session_id": "ses_a",
           "parent": {"id": aid, "raw_md5": h.agora_of(hdr)["raw"]["md5"]}}
    run = cli._Run(p, rec)
    store.raw_written_path(p, ulid).unlink(missing_ok=True)
    env.sessions["ses_a"].append("turn-3-continue")
    saved, target, _ = cli._write_one(p, run, env.export("ses_a"), env, check_drive=True)
    assert saved and target == aid
    cli._uploaded(p, ulid)
    env.sessions["ses_a"].append("turn-4-after-continue")
    rc3, out3, err3 = _run_import(capsys)
    assert rc3 == 0 and out3 == aid and "agora-forked" not in err3

    # import --session -> import (stub lease check for --session, clear record before to prove --session records)
    ulid = aid.split(":")[1]
    store.raw_written_path(p, ulid).unlink(missing_ok=True)
    latest_hdr = header_of(aid)
    target_obj = cli.session_writeback.Target(
        ulid=ulid, header=latest_hdr, base=store.BASE_UNSET, snapshot=None, remote_md5=None)
    monkeypatch.setattr(cli.session_writeback, "check_target", lambda *a, **k: target_obj)
    monkeypatch.setattr(cli.session_writeback, "recheck", lambda *a, **k: target_obj)
    monkeypatch.setattr(cli.session_writeback, "check_lineage", lambda *a, **k: None)
    env.sessions["ses_a"].append("turn-5-session-flag")
    rc4, out4, err4 = _run_import(capsys, "--session", aid)
    assert rc4 in (0, 3) and out4 == aid, f"rc4={rc4} out4={out4!r} err4={err4!r}"
    env.sessions["ses_a"].append("turn-6-after-session-flag")
    rc5, out5, err5 = _run_import(capsys)
    assert rc5 in (0, 3) and out5 == aid and "agora-forked" not in err5


def test_c3_other_machine_header_only_edit_updates_in_place(env, capsys, tmp_path):
    """C-1014-3: Header-only change by other machine keeps raw md5, so import updates in place & preserves header."""
    rc, aid, _ = _import(capsys)
    assert rc == 0
    p_a = paths()

    p_b = _other_machine(tmp_path)
    store.sync(p_b, kick=False, strict=True)
    b_hdr = header_of(aid)
    b_hdr["tags"] = sorted(set(b_hdr.get("tags") or []) | {"from-b"})
    same_exported = env.export("ses_a")
    cli._save(p_b, b_hdr, cli.reading_of(env, same_exported), same_exported.raw_source(), update=True)
    store.sync(p_a, kick=False, strict=True)

    env.sessions["ses_a"].append("turn-2-from-a")
    rc2, out2, err2 = _run_import(capsys)
    assert rc2 == 0 and out2 == aid and "agora-forked" not in err2
    assert "from-b" in (header_of(aid).get("tags") or [])


def test_c4_same_raw_is_noop(env, capsys):
    """C-1014-4: Same raw as current version (even without local record) is a noop."""
    rc, aid, _ = _import(capsys)
    assert rc == 0
    p = paths()
    # Delete local record to prove same raw still matches
    store.raw_written_path(p, aid.split(":")[1]).unlink(missing_ok=True)
    rc2, out2, err2 = _run_import(capsys)
    assert rc2 == 0 and out2 == aid and "agora-forked" not in err2


def test_c5_two_machines_alternating_stay_at_two_sessions(env, capsys, tmp_path):
    """C-1014-5: Two machines alternating imports stay at 2 sessions total."""
    p_a = paths()
    p_b = _other_machine(tmp_path)
    rc, aid, _ = _import(capsys)
    assert rc == 0

    # B syncs, adds a turn, imports into A's S? Since B has no record for S, B conflict-forks into S2.
    env.sessions["ses_a"].append("b-turn-1")
    b_exported = env.export("ses_a")
    store.sync(p_b, kick=False, strict=True)
    idx_b = store.Index(p_b)
    b_hdr = idx_b.header(aid)
    # B uses _import_one via Paths(p_b)
    capsys.readouterr()
    cli._import_one(env, "ses_a", {}, p_b, idx_b)
    b_out = capsys.readouterr().out.strip()
    assert b_out != aid
    store.sync(p_a, kick=False, strict=True)

    # Round 2: A adds a turn -> picks S (A's own ok candidate), NOT S2
    env.sessions["ses_a"].append("a-turn-2")
    rc2, a_out2, _ = _run_import(capsys)
    assert rc2 == 0 and a_out2 == aid
    store.sync(p_b, kick=False, strict=True)

    # Round 2: B adds a turn -> picks S2 (B's own ok candidate), NOT S
    env.sessions["ses_a"].append("b-turn-2")
    idx_b = store.Index(p_b)
    capsys.readouterr()
    cli._import_one(env, "ses_a", {}, p_b, idx_b)
    b_out2 = capsys.readouterr().out.strip()
    assert b_out2 == b_out

    store.sync(p_a, kick=False, strict=True)
    assert len(store.Index(p_a).by_source("opencode", "ses_a")) == 2


def test_c6_conflict_fork_does_not_branch_original(env, capsys, tmp_path):
    """C-1014-6: A child with conflict_from == S does not make _branched(S) True."""
    rc, aid, _ = _import(capsys)
    assert rc == 0
    p_a = paths()
    ulid = aid.split(":")[1]

    p_b = _other_machine(tmp_path)
    env.sessions["ses_a"].append("from-B")
    _save_from_other(p_b, env, aid)
    store.sync(p_a, kick=False, strict=True)

    env.sessions["ses_a"].extend(["from-A-1", "from-A-2"])
    rc2, out2, _ = _run_import(capsys)
    assert rc2 in (0, 3) and out2 != aid
    assert not cli._branched(store.Index(p_a), ulid)


def test_c7_edit_of_other_machine_version_does_not_mark_own(env, capsys, tmp_path):
    """C-1014-7: Local edit (header/tags) of another machine's version does not record it as own."""
    rc, aid, _ = _import(capsys)
    assert rc == 0
    p_a = paths()

    p_b = _other_machine(tmp_path)
    env.sessions["ses_a"].append("from-B-v2")
    v2_md5 = _save_from_other(p_b, env, aid)
    store.sync(p_a, kick=False, strict=True)

    # Local edit adds a tag to B's version
    rc_e = cli.main(["edit", "session", aid, "--add-tag", "local-tag"])
    assert rc_e == 0
    capsys.readouterr()

    # Now A imports new content -> must still conflict-fork
    env.sessions["ses_a"].pop()
    env.sessions["ses_a"].extend(["from-A-v3", "from-A-v4"])
    rc2, out2, _ = _run_import(capsys)
    assert rc2 in (0, 3) and out2 != aid
    assert h.agora_of(header_of(aid))["raw"]["md5"] == v2_md5


def test_c8_unreadable_corrupt_or_unwritable_record_does_not_fail(env, capsys, tmp_path, monkeypatch):
    """C-1014-8: Corrupt/unwritable raw-written record does not fail the command."""
    rc, aid, _ = _import(capsys)
    assert rc == 0
    p = paths()
    ulid = aid.split(":")[1]
    rec_path = store.raw_written_path(p, ulid)
    rec_path.parent.mkdir(parents=True, exist_ok=True)
    rec_path.write_text("{not valid json")
    assert store.read_raw_written(p, ulid, "opencode", "ses_a") == set()

    # Corrupt read treats as no record -> conflict-forks safely without crashing
    env.sessions["ses_a"].append("turn-2")
    rc2, out2, _ = _run_import(capsys)
    assert rc2 in (0, 3) and out2 != aid

    # Unwritable record warns and does not raise
    def fail_write(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(store, "write_atomic", fail_write)
    store.record_raw_written(p, ulid, "opencode", "ses_a", "a" * 32)
    err = capsys.readouterr().err
    assert "警告" in err


def test_c9_less_content_still_rejected(env, capsys):
    """C-1014-9: Importing fewer content turns than current version is still rejected."""
    env.sessions["ses_a"].extend(["turn-2", "turn-3"])
    rc, aid, _ = _import(capsys)
    assert rc == 0
    env.sessions["ses_a"].pop()
    with pytest.raises(cli.InputError):
        cli._import_one(env, "ses_a", {}, paths(), store.Index(paths()))


def test_c10_continue_load_records_parent_md5(env, capsys, tmp_path, monkeypatch):
    """C-1014-10: After record is cleared, running real `agora continue` records parent_md5
    so a subsequent ordinary import updates S; if another machine writes after load, import conflict-forks."""
    import sys
    rc, aid, _ = _import(capsys)
    assert rc == 0
    p = paths()
    ulid = aid.split(":")[1]
    parent_md5 = h.agora_of(header_of(aid))["raw"]["md5"]

    # Simulate container rebuild: clear raw-written record
    store.raw_written_path(p, ulid).unlink(missing_ok=True)
    assert store.read_raw_written(p, ulid, "opencode", "ses_a") == set()

    # Run real `agora continue` (stub only the child launch payload so the fake agent exits cleanly)
    fake_payload = {
        "launch": {
            "argv": [sys.executable, "-c", "pass"],
            "cwd": str(tmp_path),
            "agent_session_id": "ses_a",
            "before_count": len(env.sessions["ses_a"]),
            "env": {},
        },
        "parent_md5": parent_md5,
        "saved_md5": env.export("ses_a").raw_digest(),
    }
    monkeypatch.setattr(cli, "_start_child", lambda *_a, **_k: fake_payload)
    rc_c = cli.main(["continue", "session", aid, "--agent", "opencode", "--dir", str(tmp_path)])
    assert rc_c == 0
    assert parent_md5 in store.read_raw_written(p, ulid, "opencode", "ses_a")

    env.sessions["ses_a"].append("after-rebuild-turn")
    rc2, out2, err2 = _run_import(capsys)
    assert rc2 == 0 and out2 == aid and "agora-forked" not in err2

    # If another machine writes after load -> conflict fork
    p_b = _other_machine(tmp_path)
    env.sessions["ses_a"].append("from-B-after-load")
    v_b = _save_from_other(p_b, env, aid)
    store.sync(p, kick=False, strict=True)
    env.sessions["ses_a"].pop()
    env.sessions["ses_a"].extend(["from-A-1", "from-A-2"])
    rc3, out3, _ = _run_import(capsys)
    assert rc3 in (0, 3) and out3 != aid
    assert h.agora_of(header_of(aid))["raw"]["md5"] == v_b


def test_save_version_conflict_records_raw_written(env, capsys):
    """_save_version_conflict records the newly minted conflict session's raw md5."""
    rc, aid, _ = _import(capsys)
    assert rc == 0
    p = paths()
    old_hdr = header_of(aid)
    rec = {"agora_id": aid, "agent": "opencode", "dir": "/tmp", "agent_session_id": "ses_a",
           "parent": {"id": aid, "raw_md5": h.agora_of(old_hdr)["raw"]["md5"]}}
    run = cli._Run(p, rec)
    run.continue_state = {"written": []}
    run.state_path = store.continue_state_path(p, rec, None)
    env.sessions["ses_a"].append("conflict-turn")
    exported = env.export("ses_a")
    (new_id, _), _note = cli._save_version_conflict(p, run, env, exported, old_hdr, aid)
    new_ulid = new_id.split(":")[1]
    assert exported.raw_digest() in store.read_raw_written(p, new_ulid, "opencode", "ses_a")


def test_fork_continue_first_save_records_raw_written(env, capsys, tmp_path):
    """Fork continuation first save records the forked session's raw md5."""
    rc, aid, _ = _import(capsys)
    assert rc == 0
    p = paths()
    parent_hdr = header_of(aid)
    state = {
        "agent": "opencode",
        "source_id": aid,
        "parent": parent_hdr,
        "fork": True,
        "updates": {},
        "add_tags": [],
        "workdir": str(tmp_path),
        "headless": False,
        "headless_port": None,
        "harness_file": None,
        "agent_arg": [],
    }
    res = cli._load_for_launch(p, state)
    fork_id = res["fork_id"]
    fork_md5 = res["fork_md5"]
    fork_ulid = fork_id.split(":")[1]
    assert fork_md5 in store.read_raw_written(p, fork_ulid, "opencode", res["launch"]["agent_session_id"])


def test_c11_after_conflict_fork_reimport_reuses_new_session_and_keeps_tags(env, capsys, tmp_path):
    """C-1014-11: Re-importing after conflict fork reuses the new session and carries S's tags."""
    rc, aid, _ = _import(capsys, "--add-tag", "keep-me")
    assert rc == 0
    p_a = paths()

    p_b = _other_machine(tmp_path)
    env.sessions["ses_a"].append("from-B")
    _save_from_other(p_b, env, aid)
    store.sync(p_a, kick=False, strict=True)

    env.sessions["ses_a"].extend(["from-A-1", "from-A-2"])
    rc2, out2, _ = _run_import(capsys)
    assert rc2 in (0, 3) and out2 != aid
    assert "keep-me" in (header_of(out2).get("tags") or [])
    count_after_fork = len(store.Index(p_a).by_source("opencode", "ses_a"))

    for i in range(2):
        env.sessions["ses_a"].append(f"follow-up-{i}")
        rc_i, out_i, _ = _run_import(capsys)
        assert rc_i in (0, 3) and out_i == out2
    assert len(store.Index(p_a).by_source("opencode", "ses_a")) == count_after_fork


def test_f1_newest_ok_candidate_wins(env, capsys, tmp_path):
    """F1 / C-1014-5: When two candidates are both ok, import writes to the newest one."""
    rc, aid, _ = _import(capsys)
    assert rc == 0
    p_a = paths()
    ulid_s = aid.split(":")[1]

    p_b = _other_machine(tmp_path)
    env.sessions["ses_a"].append("from-B-v2")
    v2_md5 = _save_from_other(p_b, env, aid)
    store.sync(p_a, kick=False, strict=True)

    # A conflict-forks into S2
    env.sessions["ses_a"].extend(["from-A-1", "from-A-2"])
    rc2, s2_id, _ = _run_import(capsys)
    assert rc2 in (0, 3) and s2_id != aid

    # Mark V2 as written for S so both S2 (newer) and S (older) are ok
    store.record_raw_written(p_a, ulid_s, "opencode", "ses_a", v2_md5)

    env.sessions["ses_a"].append("from-A-3")
    rc3, out3, err3 = _run_import(capsys)
    assert rc3 in (0, 3) and out3 == s2_id and "agora-forked" not in err3


def test_f2_same_raw_without_record_header_change_updates_in_place(env, capsys):
    """F2 / C-1014-4: Same raw with no record and --add-tag updates in place, does not fork."""
    rc, aid, _ = _import(capsys)
    assert rc == 0
    p = paths()
    store.raw_written_path(p, aid.split(":")[1]).unlink(missing_ok=True)
    rc2, out2, err2 = _run_import(capsys, "--add-tag", "probe-tag")
    assert rc2 in (0, 3) and out2 == aid and "agora-forked" not in err2
    assert "probe-tag" in (header_of(aid).get("tags") or [])


def test_f4_conflict_fork_does_not_print_before_save_succeeds(env, capsys, tmp_path, monkeypatch):
    """F4: If _save fails during conflict fork, agora-forked must not be printed to stderr."""
    rc, aid, _ = _import(capsys)
    assert rc == 0
    p_a = paths()

    p_b = _other_machine(tmp_path)
    env.sessions["ses_a"].append("from-B-v2")
    _save_from_other(p_b, env, aid)
    store.sync(p_a, kick=False, strict=True)

    def boom(*a, **k):
        raise RuntimeError("save failed")

    monkeypatch.setattr(cli, "_save", boom)
    env.sessions["ses_a"].extend(["from-A-1", "from-A-2"])
    capsys.readouterr()
    rc2 = cli.main(["import", "session", "--agent", "opencode", "--external-session-id", "ses_a"])
    captured = capsys.readouterr()
    assert rc2 != 0
    assert "save failed" in captured.err
    assert "agora-forked" not in captured.err
    assert "無法確認這個 session" not in captured.err


@pytest.mark.parametrize("excluded", [None, "01ARZ3NDEKTSV4RRFFQ69G5FAV"])
def test_1096_live_claude_import_keeps_branched_target(claude_lab, capsys, excluded):
    from test_cli_sync import CL_SID, _import_claude
    from agora.agents import claude

    aid = _import_claude(capsys)
    p = paths()
    original = header_of(aid)
    exported = claude.ADAPTER.export(CL_SID, claude_lab['work'])
    body = cli.reading_of(claude.ADAPTER, exported)
    original['tags'] = ['role:worker', 'keep']
    original['title'] = 'Kept title'
    h.agora_of(original)['source']['session_id'] = 'previous-session'
    cli._save(p, original, body, exported.raw_source(), update=True)
    child = cli._auto_header('continue', [{'id': aid, 'raw_md5': h.agora_of(original)['raw']['md5']}],
                             body, title=exported.title, exported=exported, agent=claude.ADAPTER, parent_headers=[original])
    cli._save(p, child, body, exported.raw_source())
    record = {'agora_id': aid, 'agent': 'claude', 'dir': str(claude_lab['work']),
              'agent_session_id': CL_SID}
    pending, lock = cli._write_pending(p, record)
    try:
        path = claude.find_jsonl(CL_SID, claude_lab['work'])
        with path.open('a') as f:
            f.write('{"type":"user","message":{"role":"user","content":"new line"}}\n')
        capsys.readouterr()
        cli._import_one(claude.ADAPTER, CL_SID, {}, p, store.Index(p), exclude_session=excluded)
        assert capsys.readouterr().out.strip() == aid
        current = header_of(aid)
        assert current['title'] == 'Kept title'
        assert {'role:worker', 'keep'} <= set(current['tags'])
        assert h.agora_of(current)['parents'] == h.agora_of(original)['parents']
        assert h.agora_of(current)['previous_sources'] == ['claude:previous-session']
        cli._import_one(claude.ADAPTER, CL_SID, {}, p, store.Index(p), exclude_session=excluded)
        assert h.agora_of(header_of(aid))['previous_sources'] == ['claude:previous-session']
    finally:
        lock.close()
        pending.unlink(missing_ok=True)


def test_1096_import_reexports_when_target_changes_after_export(claude_lab, capsys, monkeypatch):
    from test_cli_sync import CL_SID, _import_claude
    from agora.agents import claude

    aid = _import_claude(capsys)
    p = paths()
    pending, lock = cli._write_pending(p, {'agora_id': aid, 'agent': 'claude',
                                           'dir': str(claude_lab['work']), 'agent_session_id': CL_SID})
    path = claude.find_jsonl(CL_SID, claude_lab['work'])
    with path.open('a') as f:
        f.write('{"type":"user","message":{"role":"user","content":"first added"}}\n')
    original = claude.ADAPTER.export_increment
    calls = []

    def interleaved(*args, **kwargs):
        result = original(*args, **kwargs)
        calls.append(result)
        if len(calls) == 1:
            with path.open('a') as f:
                f.write('{"type":"user","message":{"role":"user","content":"last added"}}\n')
            newer = original(CL_SID, claude_lab['work'], None).exported
            hdr = header_of(aid)
            store.record_raw_written(p, aid.split(':')[1], 'claude', CL_SID, newer.raw_digest())
            cli._save(p, hdr, cli.reading_of(claude.ADAPTER, newer), newer.raw_source(), update=True)
        return result

    monkeypatch.setattr(claude.ADAPTER, 'export_increment', interleaved)
    try:
        capsys.readouterr()
        assert cli._import_one(claude.ADAPTER, CL_SID, {}, p, store.Index(p)) == 0
        assert capsys.readouterr().out.strip() == aid
        assert len(calls) == 2
        assert 'last added' in document_of(aid)
    finally:
        lock.close()
        pending.unlink(missing_ok=True)


def test_1096_pending_discovery_and_inode_revalidation(env, tmp_path):
    import json
    from agora import active_import

    p = paths()
    one, two = h.new_ulid(), h.new_ulid()
    rec = {'agora_id': f'agora:{one}', 'agent': 'claude', 'agent_session_id': 'session', 'dir': str(tmp_path)}
    pending, lock = cli._write_pending(p, rec)
    try:
        found = active_import.find(p, 'claude', 'session')
        assert found and found.ulid == one and active_import.valid(found)
        assert active_import.find(p, 'opencode', 'session') is None
        assert active_import.find(p, 'claude', 'other') is None
        other, other_lock = cli._write_pending(p, dict(rec, agora_id=f'agora:{two}'))
        try:
            assert active_import.find(p, 'claude', 'session') is None
        finally:
            other_lock.close()
            other.unlink()
        moved = pending.with_name(f'{h.new_ulid()}.json')
        pending.rename(moved)
        assert not active_import.valid(found)
        assert active_import.find(p, 'claude', 'session').path == moved
        moved.unlink()
    finally:
        lock.close()
        pending.unlink(missing_ok=True)
    unlocked = p.pending / f'{one}.json'
    unlocked.write_text(json.dumps(rec))
    assert active_import.find(p, 'claude', 'session') is None


def test_1096_import_two_races_refuses_stale_write(claude_lab, capsys, monkeypatch):
    from test_cli_sync import CL_SID, _import_claude
    from agora.agents import claude

    aid = _import_claude(capsys)
    p = paths()
    pending, lock = cli._write_pending(p, {'agora_id': aid, 'agent': 'claude',
                                           'dir': str(claude_lab['work']), 'agent_session_id': CL_SID})
    path = claude.find_jsonl(CL_SID, claude_lab['work'])
    original = claude.ADAPTER.export_increment
    writes = []

    def interleaved(*args, **kwargs):
        result = original(*args, **kwargs)
        with path.open('a') as f:
            f.write('{"type":"user","message":{"role":"user","content":"racing %s"}}\n' % len(writes))
        newer = original(CL_SID, claude_lab['work'], None).exported
        store.record_raw_written(p, aid.split(':')[1], 'claude', CL_SID, newer.raw_digest())
        cli._save(p, header_of(aid), cli.reading_of(claude.ADAPTER, newer), newer.raw_source(), update=True)
        writes.append(newer.raw_digest())
        return result

    monkeypatch.setattr(claude.ADAPTER, 'export_increment', interleaved)
    try:
        with pytest.raises(cli.LockedError):
            cli._import_one(claude.ADAPTER, CL_SID, {}, p, store.Index(p))
        assert len(writes) == 2
        assert h.agora_of(header_of(aid))['raw']['md5'] == writes[-1]
        assert 'racing 1' in document_of(aid)
    finally:
        lock.close()
        pending.unlink(missing_ok=True)


def test_1096_overlay_uses_header_changed_after_export(claude_lab, capsys, monkeypatch):
    from agora.agents import claude
    from test_cli_sync import CL_SID, _import_claude

    aid = _import_claude(capsys)
    p = paths()
    title = header_of(aid)['title']
    pending, lock = cli._write_pending(p, {'agora_id': aid, 'agent': 'claude',
                                           'dir': str(claude_lab['work']), 'agent_session_id': CL_SID})
    original = claude.ADAPTER.export_increment

    def interleaved(*args, **kwargs):
        result = original(*args, **kwargs)
        hdr = header_of(aid)
        hdr['title'] = 'changed concurrently'
        hdr['tags'] = ['role:other']
        cli._save(p, hdr, cli.reading_of(claude.ADAPTER, result.exported), result.exported.raw_source(), update=True)
        return result

    monkeypatch.setattr(claude.ADAPTER, 'export_increment', interleaved)
    try:
        capsys.readouterr()
        cli._import_one(claude.ADAPTER, CL_SID, {'title': title}, p, store.Index(p))
        current = header_of(aid)
        assert current['title'] == title
        assert 'role:other' in current['tags']
    finally:
        lock.close()
        pending.unlink(missing_ok=True)


def test_1096_two_files_import_and_continue_use_same_hint(claude_lab, capsys):
    import os
    import shutil
    from agora.agents import claude
    from test_cli_sync import CL_SID, _import_claude

    aid = _import_claude(capsys)
    p = paths()
    before_ids = set(store.Drive(p).list_sessions())
    pending, lock = cli._write_pending(p, {'agora_id': aid, 'agent': 'claude',
                                           'dir': str(claude_lab['work']), 'agent_session_id': CL_SID})
    direct = claude.find_jsonl(CL_SID, claude_lab['work'])
    other = direct.parent.parent / 'another-project' / direct.name
    third = direct.parent.parent / 'third-project' / direct.name
    other.parent.mkdir()
    third.parent.mkdir()
    shutil.copy(direct, other)
    shutil.copy(direct, third)
    direct.unlink()
    with third.open('a') as f:
        f.write('{"type":"user","message":{"role":"user","content":"selected hint"}}\n')
    os.utime(other, (100, 100))
    os.utime(third, (200, 200))
    try:
        imported = claude.ADAPTER.export_increment(CL_SID, str(claude_lab['work']), None)
        continued = claude.ADAPTER.collect_increment(cli._launch_of({'dir': str(claude_lab['work']),
                                                                      'agent_session_id': CL_SID}), None)
        assert imported.cursor['path'] == continued.cursor['path'] == str(third)
        assert imported.exported.raw_digest() == continued.exported.raw_digest()
        capsys.readouterr()
        assert cli._import_one(claude.ADAPTER, CL_SID, {}, p, store.Index(p)) == 0
        assert capsys.readouterr().out.strip() == aid
        assert set(store.Drive(p).list_sessions()) == before_ids
        assert 'selected hint' in document_of(aid)
    finally:
        lock.close()
        pending.unlink(missing_ok=True)


def test_1096_symlink_workdir_uses_sole_real_project_file(claude_lab, capsys, tmp_path):
    from agora.agents import claude
    from test_cli_sync import CL_SID, _import_claude

    aid = _import_claude(capsys)
    p = paths()
    before_ids = set(store.Drive(p).list_sessions())
    symlink_dir = tmp_path / 'proj-link'
    symlink_dir.symlink_to(claude_lab['work'])
    pending, lock = cli._write_pending(p, {'agora_id': aid, 'agent': 'claude',
                                           'dir': str(symlink_dir), 'agent_session_id': CL_SID})
    try:
        path = claude.find_jsonl(CL_SID, claude_lab['work'])
        with path.open('a') as f:
            f.write('{"type":"user","message":{"role":"user","content":"via symlink"}}\n')
        capsys.readouterr()
        cli._import_one(claude.ADAPTER, CL_SID, {}, p, store.Index(p))
        assert capsys.readouterr().out.strip() == aid
        assert set(store.Drive(p).list_sessions()) == before_ids
    finally:
        lock.close()
        pending.unlink(missing_ok=True)


def test_1096_import_does_not_write_after_pending_moves(claude_lab, capsys, monkeypatch):
    from agora.agents import claude
    from test_cli_sync import CL_SID, _import_claude

    aid = _import_claude(capsys)
    p = paths()
    before = h.agora_of(header_of(aid))['raw']['md5']
    pending, lock = cli._write_pending(p, {'agora_id': aid, 'agent': 'claude',
                                           'dir': str(claude_lab['work']), 'agent_session_id': CL_SID})
    moved = pending.with_name(f'{h.new_ulid()}.json')
    original = claude.ADAPTER.export_increment

    def move_during_export(*args, **kwargs):
        exported = original(*args, **kwargs)
        pending.rename(moved)
        return exported

    monkeypatch.setattr(claude.ADAPTER, 'export_increment', move_during_export)
    try:
        with pytest.raises(cli.LockedError):
            cli._import_one(claude.ADAPTER, CL_SID, {}, p, store.Index(p))
        assert h.agora_of(header_of(aid))['raw']['md5'] == before
        assert moved.exists()
    finally:
        lock.close()
        moved.unlink(missing_ok=True)


def test_1096_import_reselects_when_locked_target_disappears(claude_lab, capsys, monkeypatch):
    from agora.agents import claude
    from test_cli_sync import CL_SID, _import_claude

    aid = _import_claude(capsys)
    p = paths()
    pending, lock = cli._write_pending(p, {'agora_id': aid, 'agent': 'claude',
                                           'dir': str(claude_lab['work']), 'agent_session_id': CL_SID})
    export = claude.ADAPTER.export_increment
    read = cli.cas_edit.read_latest
    seen = {'exports': 0, 'reads': 0}

    def exporting(*args, **kwargs):
        seen['exports'] += 1
        return export(*args, **kwargs)

    def reading(*args, **kwargs):
        if seen['exports'] == 1:
            seen['reads'] += 1
            if seen['reads'] == 2:
                return None
        return read(*args, **kwargs)

    monkeypatch.setattr(claude.ADAPTER, 'export_increment', exporting)
    monkeypatch.setattr(cli.cas_edit, 'read_latest', reading)
    try:
        capsys.readouterr()
        assert cli._import_one(claude.ADAPTER, CL_SID, {}, p, store.Index(p)) == 0
        assert capsys.readouterr().out.strip() == aid
        assert seen['exports'] == 2
    finally:
        lock.close()
        pending.unlink(missing_ok=True)


def test_1096_unreadable_locked_pending_is_not_a_match(env):
    import fcntl
    from agora import active_import

    p = paths()
    p.pending.mkdir(parents=True, exist_ok=True)
    pending = p.pending / f'{h.new_ulid()}.json'
    with pending.open('w+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock.write('[' * 2000 + ']' * 2000)
        lock.flush()
        assert active_import.find(p, 'claude', 'session') is None


def test_1096_excluded_active_session_is_not_import_target(claude_lab, capsys):
    from agora.agents import claude
    from test_cli_sync import CL_SID, _import_claude

    aid = _import_claude(capsys)
    p = paths()
    pending, lock = cli._write_pending(p, {'agora_id': aid, 'agent': 'claude',
                                           'dir': str(claude_lab['work']), 'agent_session_id': CL_SID})
    try:
        capsys.readouterr()
        assert cli._import_one(claude.ADAPTER, CL_SID, {}, p, store.Index(p),
                               exclude_session=aid.split(':')[1]) == 0
        assert capsys.readouterr().out.strip() != aid
    finally:
        lock.close()
        pending.unlink(missing_ok=True)


def test_1098_find_jsonl_skips_vanished_copy(claude_lab, monkeypatch):
    from pathlib import Path
    from agora.agents import claude
    from agora.agents.base import AgentError

    sid = 'vanished-copy-1098'
    first = claude.projects_dir() / '-aaa' / f'{sid}.jsonl'
    second = claude.projects_dir() / '-bbb' / f'{sid}.jsonl'
    first.parent.mkdir(parents=True, exist_ok=True)
    second.parent.mkdir(parents=True, exist_ok=True)
    first.write_text('{"type":"user"}\n')
    second.write_text('{"type":"user"}\n')

    real_stat = Path.stat
    missing = {first}

    def fake_stat(self, *args, **kwargs):
        if self in missing:
            raise FileNotFoundError(self)
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'stat', fake_stat)
    assert claude.find_jsonl(sid) == second

    missing.add(second)
    with pytest.raises(AgentError):
        claude.find_jsonl(sid)
