import _guard

import io

import pytest


class Stream(io.StringIO):
    def __init__(self, tty=False):
        super().__init__()
        self.tty = tty
        self.flushed = ""

    def isatty(self):
        return self.tty

    def flush(self):
        self.flushed = self.getvalue()
        super().flush()


def test_t1_reporting_conditions_and_restore(monkeypatch):
    from agora import stage_timing as timing

    stream = Stream()
    monkeypatch.setattr("sys.stderr", stream)
    monkeypatch.setattr(timing, "clock", lambda: 10.0)
    monkeypatch.delenv(timing.ENV, raising=False)
    with timing.reporting(True):
        with timing.stage("export"):
            pass
    assert "stage export begin" in stream.getvalue()
    stream.seek(0)
    stream.truncate()
    with timing.stage("export"):
        pass
    with timing.reporting(False):
        with timing.stage("export"):
            pass
    assert stream.getvalue() == ""
    monkeypatch.setenv(timing.ENV, "0")
    with timing.reporting(True), timing.stage("export"):
        pass
    assert stream.getvalue() == ""
    monkeypatch.delenv(timing.ENV)
    stream.tty = True
    with timing.reporting(True), timing.stage("export"):
        pass
    assert stream.getvalue() == ""


def test_t2_format_and_exception(monkeypatch):
    from agora import stage_timing as timing

    stream = Stream()
    monkeypatch.setattr("sys.stderr", stream)
    monkeypatch.delenv(timing.ENV, raising=False)
    ticks = iter([10.0, 10.125, 10.375])
    monkeypatch.setattr(timing, "clock", lambda: next(ticks))
    with pytest.raises(RuntimeError), timing.reporting(True):
        with timing.stage("by_source"):
            raise RuntimeError("failure")
    assert stream.getvalue().splitlines() == [
        "[agora] stage by_source begin t=125",
        "[agora] stage by_source end ms=250",
    ]


def test_t3_begin_flushed_before_body(monkeypatch):
    from agora import stage_timing as timing

    stream = Stream()
    monkeypatch.setattr("sys.stderr", stream)
    monkeypatch.delenv(timing.ENV, raising=False)
    monkeypatch.setattr(timing, "clock", lambda: 10.0)
    with timing.reporting(True), timing.stage("export"):
        assert stream.flushed == "[agora] stage export begin t=0\n"

import re
import runpy
import sys
from collections import Counter

from agora import background, cli, store, tui
from test_cli_sync import env  # noqa: F401
from test_import_session_826 import w  # noqa: F401

ARGS = ["import", "session", "--agent", "opencode", "--external-session-id", "ses_a"]


@pytest.fixture
def timing(monkeypatch):
    from agora import stage_timing
    monkeypatch.delenv(stage_timing.ENV, raising=False)
    monkeypatch.setenv("AGORA_NOW", "1800000000")
    monkeypatch.setattr(stage_timing, "clock", lambda: 100.0)
    return stage_timing


def names(err):
    return Counter(re.findall(r"^\[agora\] stage ([a-z_]+) begin t=\d+$", err, re.M))


def invoke(capsys, argv=ARGS):
    capsys.readouterr()
    rc = cli.main(list(argv))
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def test_t1_commands_and_inline_recovery(timing, env, monkeypatch, capsys):
    calls = []
    real_recover = cli.recover_pending
    real_run = background.run

    def recover(*args, **kwargs):
        with timing.stage("recover_probe"):
            calls.append("recover")
        return real_recover(*args, **kwargs)

    def inline(*args, **kwargs):
        with timing.stage("upload_probe"):
            calls.append("upload")
            return real_run(*args, **kwargs)

    monkeypatch.setattr(cli, "recover_pending", recover)
    monkeypatch.setattr(background, "run", inline)
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    rc, out, err = invoke(capsys)
    assert rc == 0 and out.startswith("agora:")
    assert {"recover_probe", "upload_probe"} <= names(err).keys()
    assert calls == ["recover", "upload"]
    monkeypatch.setattr(cli, "cmd_continue", lambda *a: 0)
    monkeypatch.setitem(cli.ACTIONS, "continue", cli.cmd_continue)
    _, _, err = invoke(capsys, ["continue", "session", out.strip(), "--agent", "opencode"])
    assert "stage " not in err
    with timing.stage("after"):
        pass
    assert "stage " not in capsys.readouterr().err
    observed = []
    restore = store.restore_done
    def restore_probe(*args, **kwargs):
        with timing.stage("background_probe"):
            observed.append(True)
            return restore(*args, **kwargs)
    monkeypatch.setattr(store, "restore_done", restore_probe)
    with pytest.raises(SystemExit):
        runpy.run_module("agora.background", run_name="__main__")
    assert observed and "stage " not in capsys.readouterr().err


def test_t4_reimport_queries_and_delete(timing, env, capsys, monkeypatch):
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    assert invoke(capsys)[0] == 0
    env.sessions["ses_a"].append("extra")
    rc, _, err = invoke(capsys)
    assert rc == 0
    assert {"by_source", "children", "fts_delete"} <= names(err).keys()


def test_t5_lock_boundaries(timing, monkeypatch, capsys):
    p = store.Paths.from_env()
    real_flock = store.fcntl.flock
    seen = []

    def flock(file, operation):
        if operation != store.fcntl.LOCK_UN:
            expected = "session_lock" if operation & store.fcntl.LOCK_NB else "index_lock"
            assert f"stage {expected} begin" in capsys.readouterr().err
            seen.append(expected)
        return real_flock(file, operation)

    monkeypatch.setattr(store.fcntl, "flock", flock)
    with timing.reporting(True):
        index = store.Index(p)
        assert "stage index_lock end" in capsys.readouterr().err
        again = store.Index(p)
        assert "stage index_lock end" in capsys.readouterr().err
        again.db.close()
        with store.session_write_lock(p, "01JABCDEFGHJKMNPQRSTVWXY01"):
            assert "stage session_lock end" in capsys.readouterr().err
    assert {"index_lock", "session_lock"} <= set(seen)
    with timing.reporting(True), pytest.raises(RuntimeError):
        with store.session_write_lock(p, "01JABCDEFGHJKMNPQRSTVWXY01"):
            assert "stage session_lock end" in capsys.readouterr().err
            raise RuntimeError
    index.db.close()


def test_t5_drive_boundaries(timing, w, monkeypatch):
    checks = []
    stream = Stream()
    monkeypatch.setattr(sys, "stderr", stream)
    for name in ("check_target", "check_lineage"):
        original = getattr(cli.session_writeback, name)
        def wrapper(*args, _name=name, _original=original, **kwargs):
            assert f"stage {_name} begin" in stream.flushed
            checks.append(_name)
            return _original(*args, **kwargs)
        monkeypatch.setattr(cli.session_writeback, name, wrapper)
    rc, _, _ = w.writeback()
    assert rc == 0
    assert checks == ["check_target", "check_lineage"]
    assert "stage check_target end" in stream.getvalue()
    assert "stage check_lineage end" in stream.getvalue()


def test_t6_paths(timing, env, capsys, monkeypatch):
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    rc, _, err = invoke(capsys)
    assert rc == 0
    n = names(err)
    for name in ("recover", "index_pending", "export", "digest", "outbox", "mirror", "upload"):
        assert n[name] == 1, (name, err)
    for name in ("index_open", "index_lock", "index_rebuild"):
        assert n[name] >= 1, (name, err)
    env.sessions["ses_a"].append("extra")
    rc, _, err = invoke(capsys)
    assert rc == 0
    n = names(err)
    for name, count in (("export", 1), ("digest", 2), ("compare", 1), ("drive_raw", 1)):
        assert n[name] == count, (name, err)
    assert {"children", "fts_delete", "session_lock"} <= n.keys()


def test_t6_session_path(timing, w):
    rc, _, err = w.writeback()
    assert rc == 0
    n = names(err)
    assert n["export"] == n["digest"] == 2
    for name in ("check_target", "check_lineage", "outbox", "mirror", "upload"):
        assert n[name] == 1, (name, err)
    assert n["session_lock"] >= 1


def test_t7_lines_and_failure_last(timing, env, capsys, monkeypatch):
    def fail(_):
        print("[agora] warning", file=sys.stderr)
        raise cli.InputError("specific failure")
    monkeypatch.setattr(env, "export", fail)
    rc, _, err = invoke(capsys)
    assert rc != 0
    lines = err.splitlines()
    stage_lines = [line for line in lines if line.startswith("[agora] stage ")]
    assert stage_lines
    pattern = re.compile(r"\[agora\] stage [a-z_]{1,20} (?:begin t=[0-9]+|end ms=[0-9]+)")
    assert all(pattern.fullmatch(line) for line in stage_lines)
    assert "specific failure" in lines[-1] and "specific failure" in err[-500:]


def test_t7_refusal_last(timing, w):
    rc, _, err = w.writeback(session="01JABCDEFGHJKMNPQRSTVWXY01")
    assert rc != 0
    assert "stage " not in err.splitlines()[-1]
    assert err.splitlines()[-1] in err[-500:]


@pytest.mark.parametrize("operation", ["write", "flush"])
@pytest.mark.parametrize("error", [OSError, ValueError])
def test_t8_diagnostic_errors_do_not_break_import(timing, env, capsys, monkeypatch, operation, error):
    class Broken(Stream):
        pending_stage = False
        def write(self, data):
            if data.startswith("[agora] stage "):
                self.pending_stage = True
                if operation == "write":
                    raise error("write")
            elif data != "\n":
                self.pending_stage = False
            return super().write(data)
        def flush(self):
            if operation == "flush" and self.pending_stage:
                self.pending_stage = False
                raise error("flush")
            return super().flush()
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    stream = Broken()
    monkeypatch.setattr(sys, "stderr", stream)
    assert cli.main(ARGS) == 0


def test_t9_rebuild_suppresses_db_lock(timing, env, capsys, monkeypatch):
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    for sid in ("ses_a", "ses_b", "ses_c"):
        env.sessions[sid] = ["hello", sid]
        assert invoke(capsys, ARGS[:-1] + [sid])[0] == 0
    p = store.Paths.from_env()
    (p.cache / "index.sqlite").unlink()
    with timing.reporting(True):
        i = store.Index(p)
    err = capsys.readouterr().err
    assert len(i.known()) == 3
    assert "stage index_rebuild begin" in err
    during = err.split("stage index_rebuild begin", 1)[1].split("stage index_rebuild end", 1)[0]
    assert "stage db_lock " not in during
    i.db.close()


def test_t10_spawn_environment(timing, monkeypatch):
    seen = {}
    monkeypatch.setattr(tui.subprocess, "Popen", lambda *args, **kwargs: seen.update(kwargs))
    monkeypatch.setenv("AGORA_STAGE_TIMING", "1")
    tui.AgoraApp.spawn(None, ["import"])
    assert seen["env"]["AGORA_STAGE_TIMING"] == "0"


def test_t11_enabled_and_disabled_same_result(timing, env, capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    monkeypatch.setenv("AGORA_NOW", "1800000000")
    monkeypatch.setattr(cli.h, "new_ulid", lambda *args: "01JABCDEFGHJKMNPQRSTVWXY01")
    outcomes = []
    for switch in ("1", "0"):
        root = tmp_path / switch
        for key, suffix in (("AGORA_CONFIG", "config"), ("AGORA_CACHE_DIR", "cache"),
                            ("AGORA_STATE_DIR", "state")):
            monkeypatch.setenv(key, str(root / suffix))
        monkeypatch.setenv("FAKE_REMOTE", str(root / "remote"))
        (root / "remote").mkdir(parents=True)
        monkeypatch.setenv("AGORA_STAGE_TIMING", switch)
        rc, out, err = invoke(capsys)
        paths = store.Paths.from_env()
        files = {}
        for name, directory in (("mirror", paths.mirror), ("outbox", paths.outbox), ("remote", root / "remote")):
            files[name] = {str(p.relative_to(directory)): p.read_bytes()
                           for p in directory.rglob("*") if p.is_file()}
        outcomes.append((rc, out, files))
        assert ("[agora] stage " in err) == (switch == "1")
    assert outcomes[0] == outcomes[1]


def test_t5_sql_begin_boundary(timing, capsys):
    class DB:
        in_transaction = False
        def execute(self, sql):
            if sql == "BEGIN IMMEDIATE":
                assert "stage db_lock begin" in capsys.readouterr().err
    i = object.__new__(store.Index)
    i.db = DB()
    i._building = False
    with timing.reporting(True), i._tx():
        assert "stage db_lock end" in capsys.readouterr().err


def test_t5_fetch_raw_boundary(timing, env, capsys, monkeypatch):
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    assert invoke(capsys)[0] == 0
    env.sessions["ses_a"].append("extra")
    real = store.fetch_raw
    seen = []
    def fetch(*a, **kw):
        captured = capsys.readouterr()
        assert "stage drive_raw begin" in captured.err
        seen.append(True)
        return real(*a, **kw)
    monkeypatch.setattr(store, "fetch_raw", fetch)
    rc, _, err = invoke(capsys)
    assert rc == 0 and seen and "stage drive_raw end" in err


def test_t5_locked_refusal_after_lock_stage(timing, w):
    w.hooks["import_session_before_lock"] = lambda: w.set_mirror(w.r2("newer"))
    rc, out, err = w.writeback()
    assert rc == 8 and not out
    assert "stage session_lock end" in err
    marker = err.index("agora-lease-unverified")
    assert "stage " not in err[marker:]


def test_t5_lock_failure_finishes_stage(timing, monkeypatch, capsys):
    import errno
    def refuse(*args):
        raise OSError(errno.EAGAIN, "busy")
    monkeypatch.setattr(store.fcntl, "flock", refuse)
    monkeypatch.setattr(store.time, "monotonic", lambda: 100.0)
    with timing.reporting(True), pytest.raises(store.EditLockTimeout):
        with store.session_write_lock(store.Paths.from_env(), "01JABCDEFGHJKMNPQRSTVWXY01", timeout=0):
            pytest.fail("lock unexpectedly acquired")
    err = capsys.readouterr().err
    assert "stage session_lock begin" in err and "stage session_lock end" in err


def test_t5_flush_in_lock_and_sql_operations(timing, monkeypatch):
    stream = Stream()
    monkeypatch.setattr(sys, "stderr", stream)
    flock = store.fcntl.flock
    observed = []
    def check_flock(file, operation):
        if operation != store.fcntl.LOCK_UN:
            name = "session_lock" if operation & store.fcntl.LOCK_NB else "index_lock"
            assert f"stage {name} begin" in stream.flushed.splitlines()[-1]
            observed.append(name)
        return flock(file, operation)
    monkeypatch.setattr(store.fcntl, "flock", check_flock)
    class DB:
        in_transaction = False
        def execute(self, sql):
            if sql == "BEGIN IMMEDIATE":
                assert "stage db_lock begin" in stream.flushed.splitlines()[-1]
                observed.append("db_lock")
    with timing.reporting(True):
        index = store.Index(store.Paths.from_env())
        again = store.Index(store.Paths.from_env())
        again.db.close()
        with store.session_write_lock(store.Paths.from_env(), "01JABCDEFGHJKMNPQRSTVWXY01"):
            assert "stage session_lock end" in stream.flushed
        dummy = object.__new__(store.Index)
        dummy.db = DB()
        dummy._building = False
        with dummy._tx():
            assert "stage db_lock end" in stream.flushed
    index.db.close()
    assert {"index_lock", "session_lock", "db_lock"} <= set(observed)


def test_t5_drive_raw_begin_is_flushed(timing, env, capsys, monkeypatch):
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    stream = Stream()
    monkeypatch.setattr(sys, "stderr", stream)
    assert cli.main(ARGS) == 0
    env.sessions["ses_a"].append("extra")
    fetch = store.fetch_raw
    observed = []
    def check(*args, **kwargs):
        assert "stage drive_raw begin" in stream.flushed.splitlines()[-1]
        observed.append(True)
        return fetch(*args, **kwargs)
    monkeypatch.setattr(store, "fetch_raw", check)
    assert cli.main(ARGS) == 0
    assert observed and "stage drive_raw end" in stream.flushed


def test_t6_compare_ends_before_refusal_decision(timing, env, capsys, monkeypatch):
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    stream = Stream()
    monkeypatch.setattr(sys, "stderr", stream)
    assert cli.main(ARGS) == 0
    env.sessions["ses_a"].append("extra")
    count = cli.content_turn_count
    observed = []
    class Count(int):
        def __lt__(self, other):
            assert "stage compare end" in stream.flushed.splitlines()[-1]
            observed.append(True)
            return super().__lt__(other)
    monkeypatch.setattr(cli, "content_turn_count", lambda turns: Count(count(turns)))
    assert cli.main(ARGS) == 0
    assert observed
