import _guard

import fcntl
import json
import os

import pytest
from test_cli_sync import env, _import, _continue  # noqa: F401

from agora import fingerprint, outbox_status, store

U = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
V = "01ARZ3NDEKTSV4RRFFQ69G5FAW"


def record(paths, **extra):
    paths.pending.mkdir(parents=True, exist_ok=True)
    data = {"agora_id": "agora:" + U, "agent": "fake", "dir": "private", "parent": {"id": "agora:" + U}, "continue_id": V, "started_at": "2026-01-01T00:00:00Z"}
    data.update(extra)
    path = paths.pending / (U + ".json")
    path.write_text(json.dumps(data))
    return path


def test_c_1053_1_failure_count():
    from agora import pending_observations as obs
    p = store.Paths.from_env()
    record(p)
    obs.failure(p, V, "export_failed", now=1767225600)
    obs.failure(p, V, "write_failed", now=1767225601)
    status, rows = obs.snapshot(p)
    assert status == "ok"
    assert (rows[0]["failing_since"], rows[0]["failures"], rows[0]["error_kind"]) == ("2026-01-01T00:00:00Z", 2, "write_failed")


def test_c_1053_2_child_failure_kind():
    from agora import pending_observations as obs
    p = store.Paths.from_env()
    record(p)
    obs.failure(p, V, "timeout", now=1767225600)
    assert obs.snapshot(p)[1][0]["error_kind"] == "timeout"


def test_c_1053_3_pending_exists_until_removed():
    from agora import pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    assert len(obs.snapshot(p)[1]) == 1
    path.unlink()
    assert obs.snapshot(p)[1] == []


def test_c_1053_4_json_preserves_existing_fields(capsys, monkeypatch):
    monkeypatch.setattr(store, "now", lambda: 1767225600)
    p = store.Paths.from_env()
    assert outbox_status.main(["status", "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got.pop("pending") == []
    assert got["sources"].pop("pending") == "ok"
    assert got == outbox_status.snapshot(p, wall=store.now, proc_locks=outbox_status.read_proc_locks)


def test_c_1053_5_no_private_data():
    from agora import pending_observations as obs
    p = store.Paths.from_env()
    record(p, private="private_marker")
    assert "private_marker" not in json.dumps(obs.snapshot(p))


def test_c_1053_6_failure_operations_are_best_effort(monkeypatch):
    from agora import pending_observations as obs
    p = store.Paths.from_env()
    monkeypatch.setattr(obs, "_write", lambda *a: (_ for _ in ()).throw(OSError("failure")))
    obs.failure(p, V, "other", now=1767225600)


def test_c_1053_7_live_lock():
    from agora import pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    with path.open() as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert obs.snapshot(p)[1][0]["live"] is True
    assert obs.snapshot(p)[1][0]["live"] is False


def test_c_1053_8_clear_success():
    from agora import pending_observations as obs
    p = store.Paths.from_env()
    record(p)
    obs.failure(p, V, "other", now=1767225600)
    obs.clear(p, V)
    assert obs.snapshot(p)[1][0]["failures"] == 0


def test_c_1053_9_bad_and_hardlinked_records():
    from agora import pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    os.link(path, p.pending / (V + ".json"))
    (p.pending / ("0" * 26 + ".json")).write_text("{")
    status, rows = obs.snapshot(p)
    assert status == "unreadable"
    assert [r["id"] for r in rows] == ["agora:" + U]


def test_c_1053_10_capability():
    c = fingerprint.capabilities_payload()
    assert c["capabilities"]["version"] >= 23
    assert c["cli"]["outbox_status_pending"] is True
    assert outbox_status.JSON_VERSION == 1


def test_c_1053_2_parent_records_child_failures(monkeypatch):
    from agora import cli, continue_shell, pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    data = json.loads(path.read_text())
    run = cli._Run(p, data, pending=path)
    monkeypatch.setattr(obs.time, "time", lambda: 1767225600)
    for exc, expected in [(continue_shell.RoundChildTimeout("timeout"), "timeout"),
                          (continue_shell.RoundChildDead("died"), "child_died"),
                          (ValueError("bad payload"), "child_died")]:
        def child(*args, **kwargs):
            raise exc
        monkeypatch.setattr(cli, "_round_child", child)
        cli._periodic_write(run, None)
        assert obs.snapshot(p)[1][0]["error_kind"] == expected
    assert obs.snapshot(p)[1][0]["failures"] == 3


def test_c_1053_8_write_kept_and_lock_skip(monkeypatch):
    from agora import cli, pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    run = cli._Run(p, json.loads(path.read_text()), pending=path)
    obs.failure(p, V, "export_failed", now=1767225600)
    run.fingerprint = (1,)
    cli._lock_busy(run, run.target, None, periodic=True)
    assert run.fingerprint is None
    obs.apply(run, obs.result(run))
    assert obs.snapshot(p)[1][0]["failures"] == 1
    cli._keep_pending(run, run.target, None, periodic=True)
    obs.apply(run, obs.result(run))
    assert obs.snapshot(p)[1][0]["failures"] == 2
    assert run.fingerprint is None


def test_c_1053_1_round_classifies_failures(monkeypatch):
    from agora import cli, round_child
    p = store.Paths.from_env()
    path = record(p)
    run = cli._Run(p, json.loads(path.read_text()), pending=path)
    def fail_collect(run, agent):
        run.observation_phase = "export_failed"
        raise OSError("private exception")
    monkeypatch.setattr(cli, "_collect_new", fail_collect)
    assert round_child.run_round(run, None)["observation"] == "export_failed"
    monkeypatch.setattr(cli, "_collect_new", lambda *a: None)
    def fail_write(*args, **kwargs):
        run.observation_phase = "write_failed"
        raise OSError("private exception")
    monkeypatch.setattr(cli, "_write_one", fail_write)
    assert round_child.run_round(run, None)["observation"] == "write_failed"


def test_c_1053_8_skip_reasons(monkeypatch):
    from agora import cli
    from agora.agents.base import Exported
    p = store.Paths.from_env()
    path = record(p)
    run = cli._Run(p, json.loads(path.read_text()), pending=path)
    monkeypatch.setattr(store, "continue_state_path", lambda *a: path)
    monkeypatch.setattr(store, "read_continue_state", lambda *a: {})
    monkeypatch.setattr(cli, "_write_target", lambda *a, **kw: (run.target, {}, False))
    monkeypatch.setattr(cli, "_follow", lambda *a, **kw: None)
    monkeypatch.setattr(cli, "_say_note", lambda *a, **kw: None)
    cli._write_one(p, run, None, None, check_drive=False)
    assert run.observation_result == "clear"
    cli._write_one(p, run, None, None, check_drive=False)
    assert run.observation_result == "clear"
    exported = Exported("fake", raw=b"content")
    run.last_md5 = exported.raw_digest()
    cli._write_one(p, run, exported, None, check_drive=False)
    assert run.observation_result == "clear"


def test_c_1053_9_corrupt_observation_and_legacy():
    from agora import pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    obs.failure(p, V, "other", now=1767225600)
    observation = p.state / "pending-observations" / (V + ".json")
    observation.write_text("{")
    status, rows = obs.snapshot(p)
    assert status == "unreadable" and rows[0]["failures"] == 0
    data = json.loads(path.read_text())
    del data["continue_id"]
    path.write_text(json.dumps(data))
    assert obs.snapshot(p)[0] == "ok"
    assert obs.snapshot(p)[1][0]["failures"] == 0


def test_c_1053_7_lock_error_is_unknown(monkeypatch):
    from agora import pending_observations as obs
    p = store.Paths.from_env()
    record(p)
    monkeypatch.setattr(obs.fcntl, "flock", lambda *a: (_ for _ in ()).throw(OSError(5, "private")))
    status, rows = obs.snapshot(p)
    assert status == "ok" and rows[0]["live"] is None


def test_c_1053_7_lock_survives_original_holder_exit():
    from agora import pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    ready_r, ready_w = os.pipe()
    release_r, release_w = os.pipe()
    done_r, done_w = os.pipe()
    parent = os.fork()
    if parent == 0:
        os.close(ready_r)
        os.close(release_w)
        os.close(done_r)
        fd = os.open(path, os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        child = os.fork()
        if child == 0:
            os.write(ready_w, b"1")
            os.read(release_r, 1)
            os.close(fd)
            os.write(done_w, b"1")
            os._exit(0)
        import signal
        os.kill(os.getpid(), signal.SIGKILL)
    os.close(ready_w)
    os.close(release_r)
    os.close(done_w)
    try:
        assert os.read(ready_r, 1) == b"1"
        os.waitpid(parent, 0)
        assert obs.snapshot(p)[1][0]["live"] is True
        os.write(release_w, b"1")
        assert os.read(done_r, 1) == b"1"
        assert obs.snapshot(p)[1][0]["live"] is False
    finally:
        os.close(ready_r)
        os.close(release_w)
        os.close(done_r)


def test_c_1053_2_invalid_outcome_is_rejected_before_any_diff(monkeypatch):
    from agora import cli, continue_shell, pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    run = cli._Run(p, json.loads(path.read_text()), pending=path, last_md5="original")
    run.fingerprint = (1,)
    payload = continue_shell.state_of(run)
    payload.update(err=None, saved=None, observation="invalid", last_md5="changed", target="agora:" + V)
    monkeypatch.setattr(cli, "_round_child", lambda *a, **kw: payload)
    monkeypatch.setattr(obs.time, "time", lambda: 1767225600)
    cli._periodic_write(run, None)
    assert run.last_md5 == "original"
    assert run.target == "agora:" + U
    assert run.fingerprint is None and run.collect_failed
    assert run.failures == 1
    assert obs.snapshot(p)[1][0]["error_kind"] == "child_died"
    assert "失敗（第 1 次）：invalid round observation" in (p.state / cli.CONTINUE_LOG).read_text()


def test_c_1053_3_periodic_save_and_recovery_lifecycle(monkeypatch):
    from agora import cli, continue_shell, pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    run = cli._Run(p, json.loads(path.read_text()), pending=path)
    outbox = p.outbox / U
    outbox.mkdir(parents=True)
    (outbox / "session.md").write_text("staged")
    obs.failure(p, V, "other", now=1767225600)
    payload = continue_shell.state_of(run)
    payload.update(err=None, saved=[run.target, True], observation="clear")
    monkeypatch.setattr(cli, "_round_child", lambda *a, **kw: payload)
    cli._periodic_write(run, None)
    assert path.exists() and obs.snapshot(p)[1][0]["failures"] == 0
    assert outbox_status.snapshot(p)["entries"][0]["id"] == obs.snapshot(p)[1][0]["id"]
    obs.failure(p, V, "other", now=1767225600)
    monkeypatch.setattr(cli, "load_agent", lambda name: None)
    monkeypatch.setattr(cli, "_final_write", lambda *a: (None, run.target, None))
    cli.recover_pending(p)
    assert obs.snapshot(p)[1] == []
    assert not (p.state / "pending-observations" / (V + ".json")).exists()


def test_c_1053_4_text_does_not_scan_and_json_bytes_preserve_old_keys(monkeypatch, capsys):
    from agora import pending_observations as obs
    p = store.Paths.from_env()
    monkeypatch.setattr(store, "now", lambda: 1767225600)
    original = outbox_status.snapshot(p, wall=store.now, proc_locks=outbox_status.read_proc_locks)
    expected_text = outbox_status.render_text(original)
    scan = obs.snapshot
    monkeypatch.setattr(obs, "snapshot", lambda *_: (_ for _ in ()).throw(AssertionError("text scanned")))
    assert outbox_status.main(["status"]) == 0
    text = capsys.readouterr()
    assert text.out == expected_text
    snapshot_at = original["snapshot_at"]
    assert text.err == f"agora-outbox-status 0 entries snapshot_at={snapshot_at}\n"
    monkeypatch.setattr(obs, "snapshot", scan)
    assert outbox_status.main(["status", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    data.pop("pending")
    data["sources"].pop("pending")
    assert outbox_status.render_json(data).encode() == outbox_status.render_json(original).encode()


def test_c_1053_5_exception_and_pending_path_do_not_leak(monkeypatch):
    from agora import cli, pending_observations as obs
    p = store.Paths.from_env()
    path = record(p, private="private_marker")
    run = cli._Run(p, json.loads(path.read_text()), pending=path)
    monkeypatch.setattr(obs.time, "time", lambda: 1767225600)
    def child(*args, **kwargs):
        raise OSError("private_marker")
    monkeypatch.setattr(cli, "_round_child", child)
    cli._periodic_write(run, None)
    rendered = json.dumps(obs.snapshot(p))
    assert "private_marker" not in rendered and str(p.state) not in rendered


def test_c_1053_6_exception_observation_is_best_effort(monkeypatch):
    from agora import cli, pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    run = cli._Run(p, json.loads(path.read_text()), pending=path)
    monkeypatch.setattr(obs, "failure", lambda *a, **kw: (_ for _ in ()).throw(OSError("private")))
    monkeypatch.setattr(obs, "clear", lambda *a, **kw: (_ for _ in ()).throw(OSError("private")))
    run.observation_phase = "write_failed"
    obs.apply_exception(run)
    run.observation_result = "clear"
    obs.apply_exception(run)
    assert path.exists()


def test_c_1053_9_mtime_fallback_and_filename_identity():
    from agora import pending_observations as obs
    p = store.Paths.from_env()
    path = record(p, agora_id="agora:" + V, started_at="invalid")
    os.utime(path, (1767225600, 1767225600))
    status, rows = obs.snapshot(p)
    assert status == "ok"
    assert rows[0]["id"] == "agora:" + U
    assert rows[0]["since"] == "2026-01-01T00:00:00Z"


def test_c_1053_10_many_locks_are_nonblocking_and_offline(monkeypatch):
    import socket
    from agora import pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    for i in range(1, 201):
        (p.pending / (f"{i:026d}" + ".json")).write_text(path.read_text())
    real_flock = fcntl.flock
    calls = []
    def flock(fd, operation):
        if operation != fcntl.LOCK_UN:
            assert operation & fcntl.LOCK_NB
            calls.append(operation)
        return real_flock(fd, operation)
    monkeypatch.setattr(obs.fcntl, "flock", flock)
    monkeypatch.setattr(socket, "socket", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("network")))
    with path.open() as held:
        real_flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        status, rows = obs.snapshot(p)
    assert status == "ok" and len(rows) == 201
    assert next(row for row in rows if row["id"] == "agora:" + U)["live"] is True
    assert len(calls) == 201


def test_c_1053_1_recovery_error_keeps_pending_and_records_phase(monkeypatch):
    from agora import cli, pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    monkeypatch.setattr(cli, "load_agent", lambda name: None)
    monkeypatch.setattr(obs.time, "time", lambda: 1767225600)
    def fail(run, agent):
        run.observation_phase = "export_failed"
        raise OSError("private detail")
    monkeypatch.setattr(cli, "_final_write", fail)
    cli.recover_pending(p)
    status, rows = obs.snapshot(p)
    assert path.exists() and status == "ok"
    assert rows[0]["error_kind"] == "export_failed" and rows[0]["failures"] == 1
    assert "private detail" not in json.dumps(rows)


def test_c_1053_6_diagnostic_failures_preserve_round_log_and_retry(monkeypatch):
    from agora import cli, continue_shell, pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    initial = json.loads(path.read_text())
    def rounds(broken):
        run = cli._Run(p, initial, pending=path)
        count = []
        def child(*args, **kwargs):
            count.append(1)
            payload = continue_shell.state_of(run)
            if len(count) == 1:
                payload.update(err="test error", saved=None, observation="write_failed")
            else:
                payload.update(err=None, saved=[run.target, True], observation="clear")
            return payload
        with monkeypatch.context() as m:
            m.setattr(cli, "_round_child", child)
            if broken:
                m.setattr(obs, "failure", lambda *a, **kw: (_ for _ in ()).throw(OSError("disk")))
                m.setattr(obs, "clear", lambda *a, **kw: (_ for _ in ()).throw(OSError("disk")))
            (p.state / cli.CONTINUE_LOG).unlink(missing_ok=True)
            cli._periodic_write(run, None)
            cli._periodic_write(run, None)
        text = (p.state / cli.CONTINUE_LOG).read_text()
        return len(count), run.failures, [line.split("[agora]", 1)[-1] for line in text.splitlines()]
    assert rounds(False) == rounds(True)


def test_c_1053_9_replaced_inode_is_not_reported(monkeypatch):
    from pathlib import Path
    from agora import pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    replacement = p.pending / "replacement.tmp"
    replacement.write_text(path.read_text())
    real_stat = Path.stat
    def stat(self, *args, **kwargs):
        if self == path:
            return real_stat(replacement, *args, **kwargs)
        return real_stat(self, *args, **kwargs)
    monkeypatch.setattr(Path, "stat", stat)
    assert obs.snapshot(p) == ("ok", [])


def test_c_1053_2_real_timeout_protocol_records_parent(monkeypatch):
    import subprocess
    from agora import cli, continue_shell, pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    run = cli._Run(p, json.loads(path.read_text()), pending=path)
    class TimedOut:
        def communicate(self, *args, **kwargs):
            raise subprocess.TimeoutExpired("round", 1)
    monkeypatch.setattr(continue_shell.subprocess, "Popen", lambda *a, **kw: TimedOut())
    monkeypatch.setattr(continue_shell, "_reap_group", lambda process: None)
    monkeypatch.setattr(obs.time, "time", lambda: 1767225600)
    cli._periodic_write(run, None)
    assert run.failures == 1
    assert obs.snapshot(p)[1][0]["error_kind"] == "timeout"


def test_c_1053_8_recollect_after_fingerprint_reset(monkeypatch):
    from agora import cli
    p = store.Paths.from_env()
    path = record(p)
    run = cli._Run(p, json.loads(path.read_text()), pending=path)
    run.fingerprint = (1,)
    monkeypatch.setattr(cli, "_fingerprint", lambda *args: (1,))
    calls = []
    monkeypatch.setattr(cli, "collect_increment", lambda *args: calls.append(1))
    monkeypatch.setattr(store, "read_cursor", lambda *args: None)
    assert cli._collect_new(run, None) is None
    assert calls == []
    run.fingerprint = None
    assert cli._collect_new(run, None) is None
    assert calls == [1]


def test_c_1053_8_skip_followed_by_target_error_records_failure(monkeypatch):
    from agora import cli, round_child, pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    run = cli._Run(p, json.loads(path.read_text()), pending=path)
    run.fingerprint = (1,)
    monkeypatch.setattr(cli, "_fingerprint", lambda *args: (1,))
    monkeypatch.setattr(store, "continue_state_path", lambda *args: path)
    monkeypatch.setattr(store, "read_continue_state", lambda *args: {})
    def bad_target(*args, **kwargs):
        raise OSError("target error")
    monkeypatch.setattr(cli, "_write_target", bad_target)
    payload = round_child.run_round(run, None)
    assert payload["observation"] == "write_failed"
    obs.apply(run, payload["observation"])
    assert obs.snapshot(p)[1][0]["failures"] == 1


def test_c_1053_9_invalid_continue_id_does_not_write():
    from agora import pending_observations as obs
    p = store.Paths.from_env()
    record(p, continue_id="../invalid")
    obs.failure(p, "../invalid", "other", now=1767225600)
    assert obs.snapshot(p)[0] == "ok"
    assert obs.snapshot(p)[1][0]["failures"] == 0
    assert not (p.state / "pending-observations").exists()


def test_c_1053_1_recovery_kept_records_failure_without_removal(monkeypatch):
    from agora import cli, pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    monkeypatch.setattr(cli, "load_agent", lambda name: None)
    monkeypatch.setattr(obs.time, "time", lambda: 1767225600)
    def kept(run, agent):
        run.pending_kept = True
        run.observation_result = "target_unavailable"
        return None, run.target, None
    monkeypatch.setattr(cli, "_final_write", kept)
    cli.recover_pending(p)
    assert path.exists()
    assert obs.snapshot(p)[1][0]["error_kind"] == "target_unavailable"


def test_c_1053_7_probe_can_temporarily_block_recovery(monkeypatch):
    from agora import cli, pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    real_flock = fcntl.flock
    observations = []
    def flock(fd, operation):
        if operation == fcntl.LOCK_UN and not observations:
            observations.append(store.continuing(p, U))
            cli.recover_pending(p)
            assert path.exists()
        return real_flock(fd, operation)
    monkeypatch.setattr(obs.fcntl, "flock", flock)
    assert obs.snapshot(p)[1][0]["live"] is False
    assert observations == [True]
    assert path.exists()


def test_c_1053_8_staging_success_with_upload_failure_clears(monkeypatch):
    from agora import cli, pending_observations as obs
    from agora.agents.base import Exported
    p = store.Paths.from_env()
    path = record(p)
    run = cli._Run(p, json.loads(path.read_text()), pending=path)
    monkeypatch.setattr(store, "continue_state_path", lambda *a: path)
    monkeypatch.setattr(store, "read_continue_state", lambda *a: {})
    monkeypatch.setattr(cli, "_write_target", lambda *a, **kw: (run.target, {"ready": True}, False))
    monkeypatch.setattr(cli, "_follow", lambda *a, **kw: None)
    monkeypatch.setattr(cli, "_say_note", lambda *a, **kw: None)
    monkeypatch.setattr(cli, "_save_continue", lambda *a, **kw: ((run.target, False), None, a[3].raw_digest()))
    obs.failure(p, V, "other", now=1767225600)
    saved, _, _ = cli._write_one(p, run, Exported("fake", raw=b"new content"), None, check_drive=False)
    assert saved == (run.target, False)
    obs.apply(run, obs.result(run))
    assert obs.snapshot(p)[1][0]["failures"] == 0
    assert path.exists()


def test_c_1053_9_orphan_observations_are_not_listed():
    from agora import pending_observations as obs
    p = store.Paths.from_env()
    obs.failure(p, V, "write_failed", now=1767225600)
    assert obs.snapshot(p) == ("ok", [])


@pytest.mark.parametrize("speak_rounds", [0, 1])
def test_c_1053_3_normal_final_removes_pending_and_observation(env, capsys, monkeypatch, speak_rounds):
    from agora import cli, pending_observations as obs
    code, target, err = _import(capsys)
    assert code == 0, err
    env.speak_rounds = speak_rounds
    start = env.start_native
    def start_immediately(*args, **kwargs):
        launch = start(*args, **kwargs)
        launch.argv = ["/bin/true"]
        return launch
    monkeypatch.setattr(env, "start_native", start_immediately)
    final = cli._final_write
    observed = []
    def with_recorded_failure(run, agent):
        obs.failure(run.paths, run.record["continue_id"], "other", now=1767225600)
        observed.append(obs.snapshot(run.paths)[1][0]["failures"])
        return final(run, agent)
    monkeypatch.setattr(cli, "_final_write", with_recorded_failure)
    code, _, err = _continue(capsys, target, "--sync-period", "0")
    assert code == 0, err
    assert observed == [1]
    p = store.Paths.from_env()
    assert obs.snapshot(p)[1] == []
    assert list((p.state / "pending-observations").glob("*.json")) == []


@pytest.mark.parametrize("exitcode,output", [(1, b""), (0, b"not-json")])
def test_c_1053_2_failed_child_protocol_is_recorded(monkeypatch, exitcode, output):
    from agora import cli, continue_shell, pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    run = cli._Run(p, json.loads(path.read_text()), pending=path)
    class FailedChild:
        returncode = exitcode
        def communicate(self, *args, **kwargs):
            return output, b""
    monkeypatch.setattr(continue_shell.subprocess, "Popen", lambda *a, **kw: FailedChild())
    monkeypatch.setattr(obs.time, "time", lambda: 1767225600)
    cli._periodic_write(run, None)
    assert run.failures == 1
    assert obs.snapshot(p)[1][0]["error_kind"] == "child_died"


@pytest.mark.parametrize("mode", ["nonzero", "bad_json", "timeout"])
def test_c_1053_2_real_child_dies_or_answers_badly(monkeypatch, mode):
    import subprocess
    import sys
    from agora import cli, continue_shell, pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    run = cli._Run(p, json.loads(path.read_text()), pending=path)
    real_popen = subprocess.Popen
    started = []
    programs = {
        "nonzero": "import sys; sys.stdin.buffer.read(); sys.exit(7)",
        "bad_json": "import sys; sys.stdin.buffer.read(); sys.stdout.write('bad')",
        "timeout": "import os; os.read(0, 1)",
    }
    class TimeoutOnce:
        def __init__(self, process):
            self.process = process
            self.first = True
        def __getattr__(self, name):
            return getattr(self.process, name)
        def communicate(self, *args, **kwargs):
            if self.first:
                self.first = False
                raise subprocess.TimeoutExpired("round", 1)
            return self.process.communicate(*args, **kwargs)
    def spawn(argv, **kwargs):
        process = real_popen([sys.executable, "-c", programs[mode]], **kwargs)
        started.append(process)
        return TimeoutOnce(process) if mode == "timeout" else process
    monkeypatch.setattr(continue_shell.subprocess, "Popen", spawn)
    monkeypatch.setattr(obs.time, "time", lambda: 1767225600)
    try:
        cli._periodic_write(run, None)
        assert obs.snapshot(p)[1][0]["error_kind"] == ("timeout" if mode == "timeout" else "child_died")
        assert run.failures == 1
        assert started[0].poll() is not None
    finally:
        for process in started:
            if process.poll() is None:
                process.kill()
                process.wait()


def test_c_1053_8_collect_none_then_fingerprint_skip(monkeypatch):
    from _round_seam import in_process_round_child
    from agora import cli, pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    run = cli._Run(p, json.loads(path.read_text()), pending=path)
    monkeypatch.setattr(obs.time, "time", lambda: 1767225600)
    def fail_round(*args, **kwargs):
        raise OSError("round failed")
    monkeypatch.setattr(cli, "_round_child", fail_round)
    cli._periodic_write(run, None)
    assert obs.snapshot(p)[1][0]["failures"] == 1
    monkeypatch.setattr(cli, "_round_child", in_process_round_child)
    monkeypatch.setattr(cli, "_fingerprint", lambda *args: (1,))
    collects = []
    monkeypatch.setattr(cli, "collect_increment", lambda *args: collects.append(1))
    monkeypatch.setattr(store, "read_cursor", lambda *args: None)
    monkeypatch.setattr(store, "continue_state_path", lambda *args: path)
    monkeypatch.setattr(store, "read_continue_state", lambda *args: {})
    monkeypatch.setattr(cli, "_write_target", lambda paths, current, **kw: (current.target, {}, False))
    monkeypatch.setattr(cli, "_follow", lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, "_say_note", lambda *args, **kwargs: None)
    cli._periodic_write(run, None)
    assert obs.snapshot(p)[1][0]["failures"] == 0
    assert collects == [1]
    cli._periodic_write(run, None)
    assert obs.snapshot(p)[1][0]["failures"] == 0
    assert collects == [1]


@pytest.mark.parametrize("kind", ["moved", "new"])
def test_c_1053_8_no_content_does_not_clear_for_changed_or_new_target(monkeypatch, kind):
    from agora import cli, pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    run = cli._Run(p, json.loads(path.read_text()), pending=path)
    obs.failure(p, V, "other", now=1767225600)
    monkeypatch.setattr(store, "continue_state_path", lambda *a: path)
    monkeypatch.setattr(store, "read_continue_state", lambda *a: {})
    target = "agora:" + V if kind == "moved" else run.target
    monkeypatch.setattr(cli, "_write_target", lambda *a, **kw: (target, {}, kind == "new"))
    monkeypatch.setattr(cli, "_follow", lambda current, target, **kw: setattr(current, "target", target))
    monkeypatch.setattr(cli, "_say_note", lambda *a, **kw: None)
    monkeypatch.setattr(cli, "_last_raw", lambda *a: None)
    collects = []
    monkeypatch.setattr(cli, "_collect_new", lambda *a: collects.append(1))
    cli._write_one(p, run, None, None, check_drive=False)
    assert collects == ([1] if kind == "new" else [])
    obs.apply(run, obs.result(run))
    assert obs.snapshot(p)[1][0]["failures"] == 1


def test_c_1053_8_no_content_kept_retains_existing_failure(monkeypatch):
    from agora import cli, pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    run = cli._Run(p, json.loads(path.read_text()), pending=path)
    obs.failure(p, V, "other", now=1767225600)
    monkeypatch.setattr(store, "continue_state_path", lambda *a: path)
    def unreadable(*args):
        raise OSError("unavailable")
    monkeypatch.setattr(store, "read_continue_state", unreadable)
    cli._write_one(p, run, None, None, check_drive=False)
    obs.apply(run, obs.result(run))
    assert run.pending_kept
    assert obs.snapshot(p)[1][0]["failures"] == 2


from test_continue_round_child import lab  # noqa: E402,F401
from test_unsaved_fingerprint_1054 import setup_run, fail_save  # noqa: E402


@pytest.mark.parametrize("failure", ["raises", "kept", "lock"])
def test_c_1053_8_failure_retries_through_real_child(capsys, lab, monkeypatch, failure):
    from _round_seam import in_process_round_child
    from agora import cli, pending_observations as obs
    target, run, agent = setup_run(capsys, lab)
    ident = run.record["continue_id"]
    obs.failure(run.paths, ident, "other", now=1767225600)
    try:
        with monkeypatch.context() as m:
            m.setattr(cli, "_round_child", in_process_round_child)
            m.setattr(cli, "_save_continue", fail_save(failure))
            cli._periodic_write(run, agent)
        assert run.fingerprint is None
        before = obs.snapshot(run.paths)[1][0]["failures"]
        assert before == (1 if failure == "lock" else 2)
        cli._periodic_write(run, agent)
        assert run.fingerprint is not None
        assert obs.snapshot(run.paths)[1][0]["failures"] == 0
        assert "ZZ1054 尚未保存的內容" in (run.paths.mirror / target.split(":")[1] / "session.md").read_text()
    finally:
        run.lock.close()


def test_c_1053_8_fingerprint_skip_clears_without_collect(monkeypatch):
    from _round_seam import in_process_round_child
    from agora import cli, pending_observations as obs
    p = store.Paths.from_env()
    path = record(p)
    run = cli._Run(p, json.loads(path.read_text()), pending=path)
    run.fingerprint = (1,)
    obs.failure(p, V, "other", now=1767225600)
    monkeypatch.setattr(cli, "_round_child", in_process_round_child)
    monkeypatch.setattr(cli, "_fingerprint", lambda *args: (1,))
    monkeypatch.setattr(cli, "collect_increment", lambda *args: (_ for _ in ()).throw(AssertionError("collected")))
    monkeypatch.setattr(store, "continue_state_path", lambda *args: path)
    monkeypatch.setattr(store, "read_continue_state", lambda *args: {})
    monkeypatch.setattr(cli, "_write_target", lambda paths, current, **kw: (current.target, {}, False))
    monkeypatch.setattr(cli, "_follow", lambda *args, **kwargs: None)
    monkeypatch.setattr(cli, "_say_note", lambda *args, **kwargs: None)
    cli._periodic_write(run, None)
    assert obs.snapshot(p)[1][0]["failures"] == 0
    assert run.failures == 0


@pytest.mark.parametrize("mode", ["write_failed", "export_failed", "success"])
def test_c_1053_1056_deleted_target_recollect_outcome(capsys, lab, monkeypatch, mode):
    from agora import cli, header as h, pending_observations as obs
    from agora.agents.claude import find_jsonl
    from test_continue_round_child import _seed_import, paths, run
    from test_lastraw_pending_1056 import TEXT

    target = _seed_import(capsys)
    collect = cli.collect_increment
    observed = {"collects": 0}

    def round_then_delete(proc, run_, agent, interval, stop):
        proc.wait()
        sid = run_.record["agent_session_id"]
        session = find_jsonl(sid, run_.record["dir"])
        message = {"type": "user", "sessionId": sid, "uuid": "10560000-0000-4000-8000-000000000001",
                   "parentUuid": None, "timestamp": "2026-10-19T00:00:00.000Z",
                   "cwd": run_.record["dir"], "message": {"role": "user", "content": TEXT}}
        with session.open("a", encoding="utf-8") as f:
            f.write(json.dumps(message, ensure_ascii=False) + "\n")
        cli._periodic_write(run_, agent)
        assert run_.wrote and run_.fingerprint is not None
        assert TEXT in (paths().mirror / target.split(":")[1] / "session.md").read_text()
        assert cli.main(["delete", "session", target, "--force", "--yes"]) == 0
        assert not (paths().mirror / target.split(":")[1]).exists()
        assert not (paths().outbox / target.split(":")[1]).exists()
        obs.failure(run_.paths, run_.record["continue_id"], "other", now=1767225600)
        observed["pending"] = run_.pending
        observed["continue_id"] = run_.record["continue_id"]

        def recollect(*args, **kwargs):
            observed["collects"] += 1
            if mode == "export_failed":
                raise RuntimeError("recollect failure")
            return collect(*args, **kwargs)
        monkeypatch.setattr(cli, "collect_increment", recollect)
        if mode == "write_failed":
            def fail_write(*args, **kwargs):
                raise OSError("write failure")
            monkeypatch.setattr(cli, "_save_continue", fail_write)
        return False

    monkeypatch.setattr(cli, "_wait_agent", round_then_delete)
    code, out, err = run(capsys, "continue", "session", target, "--agent", "claude",
                         "--dir", str(lab["work"]), "--sync-period", "0.005")
    assert observed["collects"] == 1
    if mode == "success":
        assert code == 0, err
        assert not observed["pending"].exists()
        assert not (paths().state / "pending-observations" / (observed["continue_id"] + ".json")).exists()
        [doc] = list(paths().mirror.glob("*/session.md"))
        hdr, body = h.split_document(doc.read_text())
        assert hdr["id"] != target and TEXT in body
    else:
        assert code != 0 and observed["pending"].exists()
        rows = obs.snapshot(paths())[1]
        assert len(rows) == 1 and rows[0]["failures"] == 2
        assert rows[0]["error_kind"] == mode
