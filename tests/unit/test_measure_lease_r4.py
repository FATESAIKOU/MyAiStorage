import _guard

import json
import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "perf"))
import measure_lease_r4 as m   # noqa: E402

FOLDER = "agora-test-r4"


# ---------------------------------------------------------------------------
# Startup guards: only the isolated test folder, and authorization for real Drive
# ---------------------------------------------------------------------------

def test_start_guard_refuses_a_folder_outside_the_test_prefix():
    with pytest.raises(m.Refused):
        m.check_start("agora", dry_run=True, authorized=True)
    with pytest.raises(m.Refused):
        m.check_start("my-real-folder", dry_run=False, authorized=True)


def test_start_guard_needs_authorization_only_for_real_drive():
    m.check_start(FOLDER, dry_run=True, authorized=False)
    m.check_start(FOLDER + "-2", dry_run=True, authorized=False)
    with pytest.raises(m.Refused):
        m.check_start(FOLDER, dry_run=False, authorized=False)
    m.check_start(FOLDER, dry_run=False, authorized=True)


def test_main_refuses_bad_folder_before_creating_anything(monkeypatch):
    monkeypatch.setenv("AGORA_FOLDER_NAME", "agora")
    assert m.main(["--dry-run"]) == 2


def test_main_refuses_real_run_without_authorization(monkeypatch):
    monkeypatch.setenv("AGORA_FOLDER_NAME", FOLDER)
    assert m.main([]) == 2


def test_main_refuses_real_run_without_empty_cache_and_state(monkeypatch):
    monkeypatch.setenv("AGORA_FOLDER_NAME", FOLDER)
    assert m.main(["--i-have-authorization"]) == 2


def test_cold_round_dirs_must_be_empty(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "keep-me").write_text("x", encoding="utf-8")
    with pytest.raises(m.Refused):
        m.ensure_empty_dir(cache, "AGORA_CACHE_DIR")
    m.ensure_empty_dir(tmp_path / "missing", "AGORA_CACHE_DIR")


# ---------------------------------------------------------------------------
# Stop loss 1: rclone target outside the test folder (argv wrapper)
# ---------------------------------------------------------------------------

def test_path_guard_allows_the_bootstrap_and_rooted_targets():
    assert m.guard_violation(["mkdir", f"gdrive:{FOLDER}"], FOLDER) is None
    assert m.guard_violation(
        ["--config", "c", "--drive-root-folder-id", "ID", "lsjson", "gdrive:", "--dirs-only"],
        FOLDER) is None
    assert m.guard_violation(
        ["--drive-root-folder-id", "ID", "lsjson", "gdrive:sessions/X", "--files-only"],
        FOLDER) is None
    assert m.guard_violation(
        ["--drive-root-folder-id", "ID", "copyto", "/tmp/lease.json",
         "gdrive:sessions/X/lease.json"], FOLDER) is None


def test_path_guard_rejects_targets_outside_the_folder():
    assert "not under" in m.guard_violation(["lsjson", "gdrive:agora"], FOLDER)
    # A relative path under an explicit root id is under the folder by definition.
    assert m.guard_violation(
        ["--drive-root-folder-id", "ID", "purge", "gdrive:other-folder"], FOLDER) is None
    assert m.guard_violation(
        ["--drive-root-folder-id", "ID", "lsjson", "gdrive:/etc/passwd"], FOLDER)
    assert m.guard_violation(
        ["--drive-root-folder-id", "ID", "copyto", "/tmp/x", "gdrive:../outside"], FOLDER)
    assert m.guard_violation(["--drive-root-folder-id"], FOLDER)


def test_wrapper_refuses_off_target_without_running_the_real_rclone(tmp_path):
    real = tmp_path / "real-rclone"
    real.write_text("#!/bin/sh\necho ran\n", encoding="utf-8")
    real.chmod(0o755)
    marker, calls = tmp_path / "violation.log", tmp_path / "calls.log"
    wrapper = tmp_path / "wrapper"
    m.write_wrapper(wrapper, calls_log=calls, marker=marker)
    env = {**os.environ, "MEASURE_R4_FOLDER": FOLDER,
           "MEASURE_R4_CALLS": str(calls), "MEASURE_R4_MARKER": str(marker),
           "MEASURE_R4_REAL_RCLONE": str(real)}

    bad = subprocess.run([str(wrapper), "--drive-root-folder-id", "ID",
                          "purge", "gdrive:/elsewhere"],
                         env=env, capture_output=True, text=True)
    assert bad.returncode == m.GUARD_RC
    assert bad.stdout == ""
    record = json.loads(marker.read_text(encoding="utf-8").splitlines()[0])
    assert record["why"]
    assert record["argv"][-1] == "gdrive:/elsewhere"

    good = subprocess.run([str(wrapper), "--drive-root-folder-id", "ID",
                           "lsjson", "gdrive:sessions/X"],
                          env=env, capture_output=True, text=True)
    assert good.returncode == 0 and good.stdout.strip() == "ran"
    assert len(calls.read_text(encoding="utf-8").splitlines()) == 2


# ---------------------------------------------------------------------------
# Stop losses 2 and 3: unexpected results / 403 / 429 / total time
# ---------------------------------------------------------------------------

def test_three_consecutive_unexpected_results_stop():
    stop = m.Stopper(lambda: 0.0, budget_s=10_000)
    assert stop.observe(2, "boom") is None
    assert stop.observe(8, "boom") is None
    assert "unexpected results in a row" in stop.observe(7, "conflict")


def test_a_success_breaks_the_unexpected_streak():
    stop = m.Stopper(lambda: 0.0, budget_s=10_000)
    stop.observe(2, "boom")
    stop.observe(0, "")
    assert stop.observe(2, "boom") is None
    assert stop.observe(2, "boom") is None
    assert stop.observe(2, "boom")


@pytest.mark.parametrize("stderr", ["rclone copyto failed（rc=1）：403 Forbidden",
                                    "429 Too Many Requests"])
def test_403_and_429_stop_at_once(stderr):
    stop = m.Stopper(lambda: 0.0, budget_s=10_000)
    assert "403/429" in stop.observe(2, stderr)


def test_path_stop_loss_stops_at_once():
    assert "path stop loss" in m.Stopper(lambda: 0.0).observe(m.GUARD_RC, "")
    assert "path stop loss" in m.Stopper(lambda: 0.0).observe(0, "", guard=True)


def test_time_budget_stop():
    now = [0.0]
    stop = m.Stopper(lambda: now[0], budget_s=10)
    assert stop.time_reason() is None
    now[0] = 10.0
    assert "time budget" in stop.time_reason()


def test_call_budget_stop():
    counter = [0]

    def run(action, ulid):
        counter[0] += 5
        return 0, "", 0.01

    stop = m.Stopper(lambda: 0.0, budget_s=10_000, max_calls=10)
    samples, aborted = m.measure(rounds=3, sessions=["a"], run=run, clock=lambda: 0.0,
                                 stop=stop, cold_start=lambda: None,
                                 calls=lambda: counter[0])
    assert len(samples) == 3, "W=5, Q=10 (not over), D=15 > 10 stops"
    assert "call budget 10 exceeded" in aborted
    assert "--rounds 12" in aborted


def test_call_budget_default_is_350():
    assert m.build_parser().parse_args([]).max_calls == 350
    assert m.build_parser().parse_args(["--max-calls", "20"]).max_calls == 20


# ---------------------------------------------------------------------------
# Measurement: cold first round, one sample per action, partial results on a stop
# ---------------------------------------------------------------------------

def _successful_run():
    calls = []

    def run(action, ulid):
        calls.append((action, ulid))
        return 0, "", 0.01

    return run, calls


def test_measure_first_round_is_cold_and_wipes_cache_state_once():
    run, calls = _successful_run()
    wipes = []
    samples, aborted = m.measure(
        rounds=2, sessions=["a", "b"], run=run, clock=lambda: 0.0,
        stop=m.Stopper(lambda: 0.0, budget_s=10_000), cold_start=lambda: wipes.append(1))
    assert aborted is None
    assert wipes == [1], "cold_start runs once, before round 1 only"
    assert len(samples) == 8
    assert [s.action for s in samples] == ["W", "Q", "D", "release"] * 2
    assert [s.cold for s in samples] == [True] * 4 + [False] * 4
    assert [ulid for _, ulid in calls] == ["a"] * 4 + ["b"] * 4


def test_measure_stops_after_three_unexpected_results():
    samples, aborted = m.measure(
        rounds=5, sessions=["a"], run=lambda a, u: (2, "boom", 0.1),
        clock=lambda: 0.0, stop=m.Stopper(lambda: 0.0, budget_s=10_000),
        cold_start=lambda: None)
    assert len(samples) == 3
    assert "unexpected results in a row" in aborted


def test_measure_stops_when_the_time_budget_is_reached():
    now = [0.0]

    def run(action, ulid):
        now[0] += 4
        return 0, "", 0.1

    stop = m.Stopper(lambda: now[0], budget_s=10)
    samples, aborted = m.measure(rounds=5, sessions=["a"], run=run,
                                 clock=lambda: now[0], stop=stop, cold_start=lambda: None)
    assert 0 < len(samples) < 20
    assert "time budget" in aborted


def test_abort_cleanup_tries_release_for_every_session():
    seen = []

    def run(action, ulid):
        seen.append((action, ulid))
        return 2, "", 0.01

    out = m.best_effort_release(run, ["a", "b", "c"])
    assert [row["session"] for row in out] == ["a", "b", "c"]
    assert [action for action, _ in seen] == ["release"] * 3


def test_main_prints_partial_results_and_releases_on_abort(tmp_path):
    """End to end in a child process: three failures stop it, and cleanup still runs."""
    driver = tmp_path / "abort_driver.py"
    driver.write_text(f'''
import sys
sys.path.insert(0, {str(REPO / "tests" / "perf")!r})
import measure_lease_r4 as m
real = m.run_lease
state = {{"n": 0}}
def failing(env, action, ulid):
    state["n"] += 1
    if state["n"] <= 3:
        return 2, "injected failure", 0.001
    return real(env, action, ulid)
m.run_lease = failing
raise SystemExit(m.main(["--dry-run", "--rounds", "2"]))
''', encoding="utf-8")
    proc = subprocess.run([sys.executable, str(driver)], env={**os.environ},
                          capture_output=True, text=True, timeout=110)
    assert proc.returncode == 1, proc.stderr
    result = json.loads(proc.stdout)
    assert "unexpected results in a row" in result["aborted"]
    assert sum(len(rows) for rows in result["samples"].values()) == 3
    assert len(result["cleanup"]["released"]) == 4
    assert result["cleanup"]["delete"]["rc"] == 0
    assert result["residue"]["drive_sessions"] == []


def test_main_stops_at_the_fake_rclone_call_budget(tmp_path):
    """The wrapper's own call count stops a run: --max-calls 20 is over after round 1."""
    driver = tmp_path / "calls_driver.py"
    driver.write_text(f'''
import sys
sys.path.insert(0, {str(REPO / "tests" / "perf")!r})
import measure_lease_r4 as m
raise SystemExit(m.main(["--dry-run", "--rounds", "20", "--max-calls", "20"]))
''', encoding="utf-8")
    proc = subprocess.run([sys.executable, str(driver)], env={**os.environ},
                          capture_output=True, text=True, timeout=110)
    assert proc.returncode == 1, proc.stderr
    result = json.loads(proc.stdout)
    assert "call budget 20 exceeded" in result["aborted"]
    assert result["drive"]["rclone_calls"] > 20
    assert 0 < sum(len(rows) for rows in result["samples"].values()) < 80
    assert result["cleanup"]["delete"]["rc"] == 0
    assert result["residue"]["drive_sessions"] == []


# ---------------------------------------------------------------------------
# Output shape: p50/p95/max and no session content or credentials
# ---------------------------------------------------------------------------

def test_summary_uses_nearest_rank_percentiles():
    samples = [m.Sample("D", float(i), 0, i == 1) for i in range(1, 21)]
    summary = m.summarize(samples, "D")
    assert (summary["n"], summary["p50"], summary["p95"], summary["max"]) == (20, 10.0, 19.0, 20.0)
    assert summary["cold"] == {"seconds": 1.0, "rc": 0}
    assert summary["hot"]["n"] == 19
    assert summary["errors"] == 0


def test_sample_carries_only_action_time_exit_code_and_cold():
    fields = set(asdict(m.Sample("W", 1.0, 0, True)))
    assert fields == {"action", "seconds", "rc", "cold"}


def test_synthetic_document_is_minimal_and_valid():
    from agora import header as h
    ulid = h.new_ulid()
    document = m.synthetic_document(ulid, 0)
    header, body = h.split_document(document)
    assert header["id"] == f"agora:{ulid}"
    assert header["agora"]["source"]["agent"] == "synthetic"
    assert body == "synthetic lease-r4 session 0\n"


# ---------------------------------------------------------------------------
# Review fixes (#711): the folder name, every remote, the wrapper's own records,
# and the abort protocol for setup/residue failures
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("folder", ["agora-test-r4/../Work", "agora-test-r4/..",
                                    "agora-test-r4/Work", "agora-test-r4 x"])
def test_start_guard_rejects_traversal_and_whitespace_in_the_folder(folder):
    with pytest.raises(m.Refused):
        m.check_start(folder, dry_run=True, authorized=True)


def test_start_guard_still_accepts_safe_suffixes():
    for folder in ("agora-test-r4", "agora-test-r4-2", "agora-test-r4_ok", "agora-test-r4X"):
        m.check_start(folder, dry_run=True, authorized=True)


def test_mkdir_must_normalise_under_the_folder():
    assert m.guard_violation(["mkdir", "gdrive:agora-test-r4/../Work"], FOLDER)
    assert m.guard_violation(["mkdir", "gdrive:agora-test-r4/../../Work"], FOLDER)
    assert m.guard_violation(["mkdir", "gdrive:agora-test-r4-other"], FOLDER)
    assert m.guard_violation(["mkdir", "gdrive:agora-test-r4"], FOLDER) is None
    assert m.guard_violation(["mkdir", "gdrive:agora-test-r4/sessions"], FOLDER) is None


def test_path_guard_rejects_any_remote_but_gdrive():
    assert "not gdrive" in m.guard_violation(["purge", "work:/Real"], FOLDER)
    assert "not gdrive" in m.guard_violation(
        ["copyto", "/tmp/x", "gdrive2:agora-test-r4/../../Real/x"], FOLDER)
    # Superseded by review 3's fail-closed rule: a colon is no longer allowed in a
    # local path (`/tmp/a:b`), so the old "local, not a remote" allowance is gone.
    assert m.guard_violation(
        ["--drive-root-folder-id", "ID", "copyto", "/tmp/a:b", "gdrive:sessions/X"],
        FOLDER) is not None


def test_path_guard_rejects_on_the_fly_backends():
    # rclone's on-the-fly syntax names a backend instead of an rclone.conf remote,
    # so it must not slip past the gdrive check for lack of a remote name.
    assert "on-the-fly" in m.guard_violation(["purge", ":drive:/Real"], FOLDER)
    assert "on-the-fly" in m.guard_violation(
        ["purge", ":drive,root_folder_id=X:"], FOLDER)
    assert "on-the-fly" in m.guard_violation(
        ["lsjson", ":drive:", "--dirs-only"], FOLDER)


@pytest.mark.parametrize("argv,needle", [
    # `--flag=value`: the value after '=' is checked, not just the whole token.
    (["--drive-root-folder-id", "ID", "copy", "--backup-dir=gdrive:/Real",
      "gdrive:sessions/X"], "escapes the folder root"),
    (["--drive-root-folder-id", "ID", "copy", "--backup-dir=:drive:/Real",
      "gdrive:sessions/X"], "on-the-fly"),
    (["--drive-root-folder-id", "ID", "copy", "--files-from=/Real:x",
      "gdrive:sessions/X"], "本地路徑"),
    # Remote connection string whose option value contains '/'.
    (["--drive-root-folder-id", "ID", "purge", "gdrive,opt=a/b:/Real"], "本地路徑"),
    # On-the-fly backend.
    (["purge", ":drive:/Real"], "on-the-fly"),
    # Local path with a colon is now off-target too.
    (["--drive-root-folder-id", "ID", "copyto", "/tmp/a:b", "gdrive:sessions/X"],
     "本地路徑"),
    # A different remote, even the same name in another case.
    (["--drive-root-folder-id", "ID", "purge", "GDRIVE:x"], "not gdrive"),
    # Leading whitespace or quotes do not turn a target into a local path.
    (["--drive-root-folder-id", "ID", "purge", " :drive:/Real"], "not gdrive"),
    (["--drive-root-folder-id", "ID", "purge", '":drive:/Real"'], "not gdrive"),
])
def test_path_guard_fails_closed_on_every_colon_target(argv, needle):
    reason = m.guard_violation(argv, FOLDER)
    assert reason is not None, argv
    assert needle in reason, (argv, reason)


def test_path_guard_allows_gdrive_under_folder_and_colon_free_local_paths():
    assert m.guard_violation(["mkdir", f"gdrive:{FOLDER}/sessions"], FOLDER) is None
    assert m.guard_violation(
        ["--drive-root-folder-id", "ID", "copyto", "/tmp/lease-r4.json",
         "gdrive:sessions/X"], FOLDER) is None
    assert m.guard_violation(
        ["--drive-root-folder-id", "ID", "copyto", "./out-r4", "gdrive:sessions/X"],
        FOLDER) is None
    # A flag value that is a plain value (no colon) stays allowed.
    assert m.guard_violation(
        ["--drive-root-folder-id", "ID", "copy", "--timeout=10s",
         "gdrive:sessions/X"], FOLDER) is None
    # A flag whose value is a rooted gdrive path is allowed once split.
    assert m.guard_violation(
        ["--drive-root-folder-id", "ID", "copy", "--backup-dir=gdrive:sessions/bak",
         "gdrive:sessions/X"], FOLDER) is None


def test_wrapper_records_rc_and_stderr_of_the_real_rclone(tmp_path):
    """The lease layer swallows rclone's words, so the wrapper must keep them."""
    real = tmp_path / "real-rclone"
    real.write_text("#!/bin/sh\necho 'googleapi: Error 403: nope (403)' >&2\nexit 1\n",
                    encoding="utf-8")
    real.chmod(0o755)
    marker, calls, results = tmp_path / "violation.log", tmp_path / "calls.log", \
        tmp_path / "results.log"
    wrapper = tmp_path / "wrapper"
    m.write_wrapper(wrapper, calls_log=calls, marker=marker)
    env = {**os.environ, "MEASURE_R4_FOLDER": FOLDER,
           "MEASURE_R4_CALLS": str(calls), "MEASURE_R4_MARKER": str(marker),
           "MEASURE_R4_RESULTS": str(results), "MEASURE_R4_REAL_RCLONE": str(real)}
    proc = subprocess.run([str(wrapper), "--drive-root-folder-id", "ID",
                           "lsjson", "gdrive:sessions/X"],
                          env=env, capture_output=True, text=True)
    assert proc.returncode == 1
    assert "403" in proc.stderr
    record = json.loads(results.read_text(encoding="utf-8").splitlines()[0])
    assert record["rc"] == 1 and "403" in record["stderr"]


def test_drive_watch_names_each_stop_from_the_wrapper_records(tmp_path):
    marker, results = tmp_path / "marker.log", tmp_path / "results.log"
    results.write_text(json.dumps({"argv": [], "rc": 0, "stderr": ""}) + "\n",
                       encoding="utf-8")
    watch = m.DriveWatch(marker, results)
    assert watch.check() is None
    with results.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"argv": [], "rc": 1, "stderr": "Error 429"}) + "\n")
    assert "403/429" in watch.check()
    marker.write_text('{"argv": [], "why": "off target"}\n', encoding="utf-8")
    assert "path stop loss" in m.DriveWatch(marker, results).check()


def _drive_driver(tmp_path, name, body):
    driver = tmp_path / f"{name}.py"
    driver.write_text(
        f'import sys\nsys.path.insert(0, {str(REPO / "tests" / "perf")!r})\n'
        f'import measure_lease_r4 as m\n{body}\n', encoding="utf-8")
    return subprocess.run([sys.executable, str(driver)], env={**os.environ},
                          capture_output=True, text=True, timeout=110)


def test_end_to_end_path_stop_loss_stops_at_once(tmp_path):
    """An off-target argv through the wrapper stops after the first measured call."""
    proc = _drive_driver(tmp_path, "path_driver", f'''
import subprocess
from pathlib import Path
real = m.run_lease
state = {{"done": False, "calls": -1}}
def first_off_target(env, action, ulid):
    if not state["done"]:
        state["done"] = True
        subprocess.run([env["AGORA_RCLONE"], "--drive-root-folder-id", "ID",
                        "purge", "gdrive:/elsewhere"], env=env, capture_output=True)
        with open(env["MEASURE_R4_CALLS"], encoding="utf-8") as f:
            state["calls"] = sum(1 for _ in f)
        return 8, "agora-lease-unverified", 0.001
    return real(env, action, ulid)
m.run_lease = first_off_target
code = m.main(["--dry-run", "--rounds", "3"])
Path(__file__).with_name("calls.txt").write_text(str(state["calls"]), encoding="utf-8")
raise SystemExit(code)
''')
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    result = json.loads(proc.stdout)
    assert sum(len(rows) for rows in result["samples"].values()) == 1
    assert "path stop loss" in result["aborted"]
    assert result["cleanup"]["release"] == "skipped: path stop loss"
    assert result["cleanup"]["delete"] == "skipped: path stop loss"
    assert result["residue"]["drive_sessions"] == "skipped: path stop loss"
    # No rclone call after the off-target one: cleanup and residue touched nothing.
    assert int((tmp_path / "calls.txt").read_text(encoding="utf-8")) == \
        result["drive"]["rclone_calls"]


@pytest.mark.parametrize("message,needle", [
    ("googleapi: Error 403: The user rate limit exceeded (403)", "403/429"),
    ("429 Too Many Requests", "403/429"),
])
def test_end_to_end_403_429_stops_at_once(tmp_path, message, needle):
    """rclone's own words reach the stop loss through the wrapper's record, not agora."""
    proc = _drive_driver(tmp_path, "drive_error_driver", f'''
import os
real_make_env = m.make_env
def make_env(*args, **kwargs):
    config = real_make_env(*args, **kwargs)
    os.environ["FAKE_RCLONE_FAIL"] = "lease.json"
    os.environ["FAKE_RCLONE_FAIL_RC"] = "1"
    os.environ["FAKE_RCLONE_FAIL_MESSAGE"] = {message!r}
    return config
m.make_env = make_env
raise SystemExit(m.main(["--dry-run", "--rounds", "3"]))
''')
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    result = json.loads(proc.stdout)
    assert needle in result["aborted"]
    # The first measured action (acquire) hit it: no Q/D/release was measured.
    assert len(result["samples"]["W"]) == 1
    assert len(result["samples"]["Q"]) == 0
    assert len(result["samples"]["D"]) == 0
    assert result["cleanup"]["delete"]["rc"] == 0
    assert result["residue"]["drive_sessions"] == []


def test_setup_failure_still_prints_json_and_cleans_up(tmp_path):
    """A 403 on the second upload: release and delete what was created, still print."""
    proc = _drive_driver(tmp_path, "setup_driver", '''
from agora import store
real_upload = store.Drive.upload
state = {"n": 0}
def failing_upload(self, local, ulid, name):
    state["n"] += 1
    if state["n"] == 2:
        raise store.StoreError("rclone copyto 失敗（rc=1）：403 Forbidden", returncode=1)
    return real_upload(self, local, ulid, name)
store.Drive.upload = failing_upload
raise SystemExit(m.main(["--dry-run", "--rounds", "2"]))
''')
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    result = json.loads(proc.stdout)
    assert result["error"].startswith("setup failed")
    assert len(result["sessions"]) == 1, "the session that did upload is named"
    assert [row["session"] for row in result["cleanup"]["released"]] == result["sessions"]
    assert result["cleanup"]["delete"]["rc"] == 0
    assert result["residue"]["drive_sessions"] == []
    assert result["residue"]["drive_trash"]["checked"] is False
    assert "垃圾桶未清點" in result["residue"]["drive_trash"]["note"]


def test_residue_failure_is_a_field_not_an_exception(tmp_path):
    """A 429 on the residue listing: the measured JSON is still printed, exit is nonzero."""
    proc = _drive_driver(tmp_path, "residue_driver", '''
from agora import store
real_list = store.Drive.list_sessions
state = {"n": 0}
def failing_list(self):
    state["n"] += 1
    if state["n"] == 2:
        raise store.StoreError("rclone lsjson 失敗（rc=1）：429 Too Many Requests", returncode=1)
    return real_list(self)
store.Drive.list_sessions = failing_list
raise SystemExit(m.main(["--dry-run", "--rounds", "1"]))
''')
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    result = json.loads(proc.stdout)
    assert "429" in result["residue"]["drive_error"]
    assert result["aborted"] and "residue" in result["aborted"]
    assert sum(len(rows) for rows in result["samples"].values()) == 4
    assert result["cleanup"]["delete"]["rc"] == 0
    assert result["residue"]["drive_trash"]["checked"] is False
    assert result["residue"]["drive_trash"]["maybe_trashed"] == result["sessions"]

