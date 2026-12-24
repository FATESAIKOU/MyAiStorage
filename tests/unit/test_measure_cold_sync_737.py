"""Tests for tests/perf/measure_cold_sync_737.py: argument parsing, the isolation assert, the stop
losses, the JSON shape. The long measurement itself is not run here (one tiny grid cell only)."""
import _guard  # noqa: F401

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "perf" / "measure_cold_sync_737.py"
spec = importlib.util.spec_from_file_location("measure_cold_sync_737", SCRIPT)
m = importlib.util.module_from_spec(spec)
sys.modules["measure_cold_sync_737"] = m
spec.loader.exec_module(m)


@pytest.fixture
def own_environ():
    """The script writes os.environ directly (children inherit it for real): put it back afterwards."""
    saved = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(saved)


def test_defaults():
    a = m.parse_args([])
    assert a.size_list == [50, 200, 400] and a.delay_list == [0.0, 0.05, 0.2]
    assert a.reps == 3 and a.kill_n == 200 and a.fake_ok is False
    assert a.max_seconds == 7200 and a.run_timeout == 300


@pytest.mark.parametrize("argv", [["--sizes", "x"], ["--sizes", "0"], ["--delays", "-1"], ["--delays", "nan"],
                                  ["--reps", "0"], ["--kill-n", "3"], ["--deadline", "0"], ["--max-seconds", "0"]])
def test_bad_args_exit_2(argv):
    with pytest.raises(SystemExit) as e:
        m.parse_args(argv)
    assert e.value.code == 2


def test_refuses_without_the_flag(capsys):
    assert m.main(["--sizes", "3", "--kill-n", "0", "--reps", "1"]) == 2
    assert "--i-know-this-is-fake-drive" in capsys.readouterr().err


def test_make_env_isolates_and_drops_knobs(tmp_path, own_environ, monkeypatch):
    for k in ("XDG_CACHE_HOME", "CODEX_HOME", "FAKE_RCLONE_FAIL", "CLAUDE_CONFIG_DIR"):
        monkeypatch.setenv(k, "/real/place")
    m.make_env(tmp_path)
    for k in ("XDG_CACHE_HOME", "CODEX_HOME", "FAKE_RCLONE_FAIL", "CLAUDE_CONFIG_DIR"):
        assert k not in os.environ
    for k in ("HOME", "AGORA_CONFIG", "AGORA_CACHE_DIR", "AGORA_STATE_DIR", "AGORA_CODEX_HOME", "TMPDIR"):
        assert Path(os.environ[k]).is_relative_to(tmp_path), k


def _wrapper(root: Path) -> None:
    w = root / "rclone"
    w.write_text(f"#!/bin/sh\nexec {sys.executable} {m.FAKE_RCLONE} \"$@\"\n")
    w.chmod(0o755)
    os.environ["AGORA_RCLONE"] = str(w)


def test_assert_isolated_ok_then_refuses_each_leak(tmp_path, own_environ):
    m.make_env(tmp_path)
    _wrapper(tmp_path)
    m.assert_isolated(tmp_path)
    for var, text in (("HOME", "HOME"), ("AGORA_CACHE_DIR", "cache"), ("AGORA_STATE_DIR", "state"),
                      ("AGORA_CONFIG", "config"), ("TMPDIR", "TMPDIR")):
        saved = os.environ[var]
        os.environ[var] = "/somewhere/else"
        with pytest.raises(AssertionError, match=f"NOT ISOLATED: {text}"):
            m.assert_isolated(tmp_path)
        os.environ[var] = saved
    os.environ["XDG_DATA_HOME"] = str(tmp_path)
    with pytest.raises(AssertionError, match="NOT ISOLATED"):
        m.assert_isolated(tmp_path)


def test_assert_isolated_refuses_a_real_rclone(tmp_path, own_environ):
    m.make_env(tmp_path)
    os.environ["AGORA_RCLONE"] = "/usr/bin/rclone"
    with pytest.raises(AssertionError, match="AGORA_RCLONE"):
        m.assert_isolated(tmp_path)
    other = tmp_path / "not-ours"
    other.write_text("#!/bin/sh\nexec rclone \"$@\"\n")
    os.environ["AGORA_RCLONE"] = str(other)
    with pytest.raises(AssertionError, match="fake rclone"):
        m.assert_isolated(tmp_path)


def test_stop_loss_total_time(tmp_path, own_environ):
    m.make_env(tmp_path)
    args = m.parse_args(["--sizes", "3", "--kill-n", "0", "--reps", "1", "--max-seconds", "1e-9"])
    report = m.run(args, tmp_path)
    assert "max-seconds" in report["stopped"] and report["grid"] == []
    assert report["real_drive_latency_and_quota"] == "NOT MEASURED"


def test_clock():
    c = m.Clock(1e-9)
    with pytest.raises(m.Stopped):
        c.check()
    m.Clock(100).check()


def test_fit_pctl_classify():
    fit = m.fit_line([(10, 1.0), (20, 2.0), (40, 4.0)])
    assert fit["slope_ms_per_session"] == 100.0 and fit["r2"] == 1.0 and fit["intercept_s"] == 0.0
    assert m.fit_line([(10, 1.0), (10, 2.0)]) is None
    assert m.pctl([1, 2, 3], 0.5) == 2 and m.pctl([1, 9], 0.5) == 5
    assert m.classify("lsjson -R --fast-list gdrive:sessions") == "list"
    assert m.classify("copy gdrive:sessions /x --include */session.md --checksum") == "bulk"
    assert m.classify("copy gdrive:sessions /x --files-from /f") == "bulk"          # #835: the names-only batch
    assert m.classify("copy gdrive:sessions/a /x --files-from /f") == "files"       # one session's segments
    assert m.classify("copyto gdrive:sessions/a/b /x") == "files"
    assert m.classify("purge gdrive:sessions/a") == "other"


def test_tiny_grid_json_shape(tmp_path, own_environ, capsys):
    out = tmp_path / "out.json"
    code = m.main(["--i-know-this-is-fake-drive", "--sizes", "12", "--delays", "0", "--reps", "1",
                   "--kill-n", "0", "--work-dir", str(tmp_path), "--out", str(out)])
    assert code == 0
    report = json.loads(out.read_text())
    assert report["fake_drive"] is True and report["stopped"] is None
    (cell,) = report["grid"]
    assert cell["n"] == 12 and cell["delay_s"] == 0.0
    st = cell["stats"]
    assert st["rc"] == [0] and st["index_rows"] == [12]
    for key in ("wall", "t_list", "t_bulk", "t_files", "local"):
        assert set(st[key]) == {"p50", "max"}
    assert cell["runs"][0]["last_sync"] is True and cell["runs"][0]["t_bulk"] > 0
    assert "linear_fit" in report and report["leftover_fake_rclone_killed"] == 0
    text = capsys.readouterr().out
    assert "# grid\tN\tdelay_s" in text and "cell\t12\t0.0" in text
    assert not any(p.name.startswith("cold-sync-737-") for p in tmp_path.iterdir())    # temp root removed


def test_tsv_has_kill_lines():
    row = {"rc": 11, "index_rows": 5, "staging_files": 5, "last_sync": False, "files_copied": 5, "wall": 1.0}
    report = {"grid": [], "linear_fit": {}, "kill": {"scenarios": {"deadline-partial": {
        "first": row, "rerun": {**row, "rc": 0, "last_sync": True}, "rerun_from_scratch": False}}}}
    line = [l for l in m.tsv(report).splitlines() if l.startswith("kill")][0]
    assert "first_rc=11" in line and "from_scratch=False" in line


def test_build_stops_midway(tmp_path, monkeypatch):
    from agora import store
    now = [0.0]
    monkeypatch.setattr(m.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(store, "stage", lambda *a, **k: now.__setitem__(0, 2.0))
    monkeypatch.setattr(store, "remember", lambda *a: None)
    clock = m.Clock(1)
    with pytest.raises(m.Stopped, match="max-seconds"):
        m.World(tmp_path, 2).build(clock, 10)


def test_last_work_checked_before_success(tmp_path, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(m.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(m.World, "build", lambda *a: None)
    monkeypatch.setattr(m.World, "activate", lambda *a: None)
    def cell(*args):
        now[0] = 2.0
        return []
    monkeypatch.setattr(m, "run_cell", cell)
    monkeypatch.setattr(m, "cell_stats", lambda rows: {"wall": {"p50": 0}})
    args = m.parse_args(["--sizes", "1", "--delays", "0", "--kill-n", "0", "--max-seconds", "1"])
    assert "max-seconds" in m.run(args, tmp_path)["stopped"]


def test_sigterm_wait_respects_remaining_budget_and_cleans_world(tmp_path, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(m.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(m.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    monkeypatch.setattr(m.World, "build", lambda self, *a: self.remote.mkdir(parents=True))
    monkeypatch.setattr(m.World, "activate", lambda self: None)
    monkeypatch.setattr(m, "wipe_local", lambda: None)
    monkeypatch.setattr(m, "run_cell", lambda *a: [])
    monkeypatch.setattr(m, "cell_stats", lambda rows: {"wall": {"p50": 0}})
    monkeypatch.setattr(m, "run_child", lambda *a, **k: {"files_copied": 0})
    monkeypatch.setattr(m, "local_state", lambda: {})
    killed = []
    class FakeProc:
        pid = 987654
        returncode = None
        def poll(self): return self.returncode
        def communicate(self, timeout):
            assert timeout <= 0.5
            now[0] += timeout
            raise m.subprocess.TimeoutExpired("child", timeout)
        def wait(self): self.returncode = -9
    proc = FakeProc()
    monkeypatch.setattr(m.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(m.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    reaped = []
    monkeypatch.setattr(m, "reap", lambda world: reaped.append(world.n) or [])
    # Make the halfway condition immediately true, so the budget expires in communicate.
    from agora.store import Paths
    staging = Paths.from_env().staging
    staging.mkdir(parents=True, exist_ok=True)
    for i in range(2):
        (staging / str(i)).mkdir()
        (staging / str(i) / "session.md").touch()
    args = m.parse_args(["--sizes", "1", "--kill-n", "4", "--max-seconds", "1", "--run-timeout", "10"])
    report = m.run(args, tmp_path)
    assert report["stopped"] and "max-seconds" in report["stopped"]
    assert (proc.pid, m.signal.SIGKILL) in killed
    assert 4 in reaped


def test_kill_world_reaped_on_build_exception(tmp_path, monkeypatch):
    killed = []
    def build(world, *args):
        if world.n == 4:
            raise m.Stopped("controlled failure")
    monkeypatch.setattr(m.World, "build", build)
    monkeypatch.setattr(m.World, "activate", lambda self: None)
    monkeypatch.setattr(m.World, "leftover_pids", lambda self: [43210] if self.n == 4 else [])
    monkeypatch.setattr(m.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    monkeypatch.setattr(m, "run_cell", lambda *a: [])
    monkeypatch.setattr(m, "cell_stats", lambda rows: {"wall": {"p50": 0}})
    args = m.parse_args(["--sizes", "1", "--kill-n", "4"])
    report = m.run(args, tmp_path)
    assert report["stopped"] == "controlled failure"
    assert killed == [(43210, m.signal.SIGKILL)]
    assert report["leftover_fake_rclone_killed"] == 1
