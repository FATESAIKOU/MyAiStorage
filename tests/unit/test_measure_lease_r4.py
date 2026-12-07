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
        FOLDER, config="c", expected_root="ID") is None
    assert m.guard_violation(
        ["--drive-root-folder-id", "ID", "lsjson", "gdrive:sessions/X", "--files-only"],
        FOLDER, expected_root="ID") is None
    assert m.guard_violation(
        ["--drive-root-folder-id", "ID", "copyto", "/tmp/lease.json",
         "gdrive:sessions/X/lease.json"], FOLDER, expected_root="ID") is None


def test_path_guard_rejects_targets_outside_the_folder():
    assert "not under" in m.guard_violation(["lsjson", "gdrive:agora"], FOLDER)
    # A rooted path is under the folder by definition, but review 5 narrowed it: the
    # path-mutating subcommands must name a folder agora really keeps (`sessions`),
    # not any relative name.
    assert "不是" in m.guard_violation(
        ["--drive-root-folder-id", "ID", "purge", "gdrive:other-folder"], FOLDER,
        expected_root="ID")
    assert m.guard_violation(
        ["--drive-root-folder-id", "ID", "lsjson", "gdrive:/etc/passwd"], FOLDER,
        expected_root="ID")
    assert m.guard_violation(
        ["--drive-root-folder-id", "ID", "copyto", "/tmp/x", "gdrive:../outside"], FOLDER,
        expected_root="ID")
    assert m.guard_violation(["--drive-root-folder-id"], FOLDER)


def test_wrapper_refuses_off_target_without_running_the_real_rclone(tmp_path):
    real = tmp_path / "real-rclone"
    real.write_text("#!/bin/sh\necho ran\n", encoding="utf-8")
    real.chmod(0o755)
    marker, calls = tmp_path / "violation.log", tmp_path / "calls.log"
    wrapper = tmp_path / "wrapper"
    m.write_wrapper(wrapper, calls_log=calls, marker=marker)
    root_file = tmp_path / "root-id"
    root_file.write_text("ID", encoding="utf-8")
    env = {**os.environ, "MEASURE_R4_FOLDER": FOLDER,
           "MEASURE_R4_CALLS": str(calls), "MEASURE_R4_MARKER": str(marker),
           "MEASURE_R4_ROOT": str(root_file),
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
    # A remote connection string whose option value contains '/'.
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
    reason = m.guard_violation(argv, FOLDER, expected_root="ID")
    assert reason is not None, argv
    assert needle in reason, (argv, reason)


def test_path_guard_allows_gdrive_under_folder_and_colon_free_local_paths():
    assert m.guard_violation(["mkdir", f"gdrive:{FOLDER}/sessions"], FOLDER) is None
    assert m.guard_violation(
        ["--drive-root-folder-id", "ID", "copyto", "/tmp/lease-r4.json",
         "gdrive:sessions/X"], FOLDER, expected_root="ID") is None
    assert m.guard_violation(
        ["--drive-root-folder-id", "ID", "copyto", "./out-r4", "gdrive:sessions/X"],
        FOLDER, expected_root="ID") is None
    # A whitelisted flag whose value is a plain integer stays allowed.
    assert m.guard_violation(
        ["--drive-root-folder-id", "ID", "copy", "--transfers=4",
         "gdrive:sessions/X"], FOLDER, expected_root="ID") is None


# ---------------------------------------------------------------------------
# Allowlist (review 4): only the rclone shapes agora sends get through at all
# ---------------------------------------------------------------------------

CONF = "/tmp/measure-r4/config/rclone.conf"
TMP = "/tmp/measure-r4"


def guarded(argv, *, config=CONF, tmp_roots=(TMP,), expected_root="ID"):
    return m.guard_violation(argv, FOLDER, config=config, tmp_roots=tmp_roots,
                             expected_root=expected_root)


def test_allowlist_accepts_every_shape_agora_sends():
    # The calls store.py / cache.py / lease.py actually make (grep, 2026-12-07).
    assert guarded(["--config", CONF, "--ask-password=false", "mkdir",
                    f"gdrive:{FOLDER}"]) is None
    assert guarded(["--config", CONF, "--ask-password=false", "lsjson", "gdrive:",
                    "--dirs-only"]) is None
    assert guarded(["--config", CONF, "--ask-password=false", "--drive-root-folder-id",
                    "ID", "lsjson", "gdrive:sessions", "-R", "--fast-list", "--hash",
                    "--files-only"]) is None
    assert guarded(["--config", CONF, "--ask-password=false", "--drive-root-folder-id",
                    "ID", "lsjson", "gdrive:sessions/X", "--hash", "--files-only"]) is None
    assert guarded(["--config", CONF, "--ask-password=false", "--drive-root-folder-id",
                    "ID", "copyto", "/tmp/lease.json",
                    "gdrive:sessions/X/lease.json"]) is None
    assert guarded(["--config", CONF, "--ask-password=false", "--drive-root-folder-id",
                    "ID", "copy", "gdrive:sessions", f"{TMP}/cache/sessions",
                    "--no-traverse", "--files-from",
                    f"{TMP}/cache/sessions/.files-from-1-4.txt"]) is None
    assert guarded(["--config", CONF, "--ask-password=false", "--drive-root-folder-id",
                    "ID", "copy", f"{TMP}/outbox", "gdrive:sessions",
                    "--no-traverse", "--ignore-times"]) is None
    assert guarded(["--config", CONF, "--ask-password=false", "--drive-root-folder-id",
                    "ID", "copy", "gdrive:sessions", f"{TMP}/staging",
                    "--include", "*/session.md", "--fast-list", "--checksum",
                    "--transfers", "4", "--checkers", "8"]) is None
    assert guarded(["--config", CONF, "--ask-password=false", "--drive-root-folder-id",
                    "ID", "delete", "gdrive:sessions", "--no-traverse",
                    "--ignore-times", "--files-from", f"{TMP}/plan.txt"]) is None
    assert guarded(["--config", CONF, "--ask-password=false", "--drive-root-folder-id",
                    "ID", "purge", "gdrive:sessions/X"]) is None
    assert guarded(["--config", CONF, "--ask-password=false", "--drive-root-folder-id",
                    "ID", "deletefile", "gdrive:sessions/X/lease.json"]) is None


def test_config_must_be_exactly_the_measured_file():
    assert guarded(["--config", CONF, "mkdir", f"gdrive:{FOLDER}"]) is None
    assert guarded([f"--config={CONF}", "mkdir", f"gdrive:{FOLDER}"]) is None
    other = "/tmp/measure-r4/config/other.conf"
    assert "不是 make_env" in guarded(["--config", other, "mkdir",
                                       f"gdrive:{FOLDER}"])
    assert "不是 make_env" in guarded([f"--config={other}", "mkdir",
                                       f"gdrive:{FOLDER}"])
    assert "不是 make_env" in guarded(["--config", other + "x", "--drive-root-folder-id",
                                       "ID", "purge", "gdrive:sessions/X"])
    # No expected config at all (MEASURE_R4_CONF unset) is fail-closed, not open.
    assert "MEASURE_R4_CONF" in m.guard_violation(
        ["--config", CONF, "mkdir", f"gdrive:{FOLDER}"], FOLDER)


def test_drive_root_folder_id_value_must_be_an_id():
    assert guarded(["--drive-root-folder-id", "ID-1_x", "lsjson",
                    "gdrive:sessions/X"], expected_root="ID-1_x") is None
    assert guarded(["--drive-root-folder-id=ID-1_x", "lsjson",
                    "gdrive:sessions/X"], expected_root="ID-1_x") is None
    for bad, sep in (("gdrive:x", ""), ("../x", ""), ("a/b", ""), ("", "="),
                     ("gdrive:x", "="), ("a b", "=")):
        argv = ["--drive-root-folder-id", bad, "lsjson", "gdrive:sessions/X"] if not sep \
            else [f"--drive-root-folder-id={bad}", "lsjson", "gdrive:sessions/X"]
        assert "不是 [A-Za-z0-9_-]+" in guarded(argv), argv


@pytest.mark.parametrize("argv", [
    # The four argv review 4 (中2) got past the old guard because their values had no ':'.
    ["mkdir", "--drive-team-drive=0AXX", f"gdrive:{FOLDER}/x"],
    ["mkdir", "--drive-team-drive", "0AXX", f"gdrive:{FOLDER}/x"],
    ["mkdir", "--drive-impersonate=a@b.c", f"gdrive:{FOLDER}/x"],
    ["mkdir", "--drive-shared-with-me", f"gdrive:{FOLDER}/x"],
    # Any other flag agora does not send is off-target too.
    ["--drive-root-folder-id", "ID", "copy", "--backup-dir=gdrive:sessions/bak",
     "gdrive:sessions/X"],
    ["--drive-root-folder-id", "ID", "copy", "--timeout=10s", "gdrive:sessions/X"],
    # A boolean flag may not smuggle a value.
    ["--drive-root-folder-id", "ID", "copy", "--hash=1", "gdrive:sessions/X"],
    ["--drive-root-folder-id", "ID", "copy", "--no-traverse=1", "gdrive:sessions/X"],
    # Unknown short flag and the '--' terminator.
    ["--drive-root-folder-id", "ID", "copy", "-v", "gdrive:sessions/X"],
    ["--drive-root-folder-id", "ID", "copy", "--", "gdrive:sessions/X"],
])
def test_flags_outside_the_allowlist_are_refused(argv):
    assert guarded(argv) is not None, argv


def test_subcommand_allowlist_only_agora_subcommands():
    allowed = [
        ("mkdir", [f"gdrive:{FOLDER}"]),
        ("lsjson", ["gdrive:", "--dirs-only"]),
        ("copy", ["gdrive:sessions/X"]),
        ("copyto", ["gdrive:sessions/X"]),
        ("delete", ["gdrive:sessions/X"]),
        ("purge", ["gdrive:sessions/X"]),
        ("deletefile", ["gdrive:sessions/X"]),
    ]
    for cmd, params in allowed:
        prefix = [] if cmd in ("mkdir", "lsjson") else ["--drive-root-folder-id", "ID"]
        assert guarded([*prefix, cmd, *params]) is None, cmd
    for cmd in ("sync", "move", "cat", "size", "touch", "rmdir"):
        assert "不在白名單" in guarded([cmd, "gdrive:sessions/X"]), cmd


def test_numeric_include_and_files_from_value_rules():
    assert guarded(["--drive-root-folder-id", "ID", "copy", "--transfers", "4",
                    "gdrive:sessions/X"]) is None
    assert guarded(["--drive-root-folder-id", "ID", "copy", "--checkers=8",
                    "gdrive:sessions/X"]) is None
    assert "不是整數" in guarded(["--drive-root-folder-id", "ID", "copy",
                                 "--transfers", "many", "gdrive:sessions/X"])
    assert "不是整數" in guarded(["--drive-root-folder-id", "ID", "copy",
                                 "--checkers=-1", "gdrive:sessions/X"])
    assert "不得含 ':'" in guarded(["--drive-root-folder-id", "ID", "copy",
                                    "--include", "a:b", "gdrive:sessions/X"])
    assert guarded(["--drive-root-folder-id", "ID", "copy", "--include", "*/session.md",
                    "gdrive:sessions/X"]) is None
    assert "不得含 ':'" in guarded(["--drive-root-folder-id", "ID", "copy",
                                    "--files-from=/Real:x", "gdrive:sessions/X"])
    assert "不是絕對路徑" in guarded(["--drive-root-folder-id", "ID", "copy",
                                     "--files-from", "list.txt", "gdrive:sessions/X"])
    assert "不在腳本暫存目錄下" in guarded(["--drive-root-folder-id", "ID", "copy",
                                          "--files-from", "/elsewhere/list.txt",
                                          "gdrive:sessions/X"])
    assert "MEASURE_R4_TMP" in m.guard_violation(
        ["--drive-root-folder-id", "ID", "copy", "--files-from", f"{TMP}/list.txt",
         "gdrive:sessions/X"], FOLDER, config=CONF, expected_root="ID")


def test_ask_password_is_only_ever_false():
    assert guarded(["--config", CONF, "--ask-password=false", "mkdir",
                    f"gdrive:{FOLDER}"]) is None
    assert guarded(["--config", CONF, "--ask-password", "false", "mkdir",
                    f"gdrive:{FOLDER}"]) is None
    assert "不是 false" in guarded(["--config", CONF, "--ask-password=true", "mkdir",
                                    f"gdrive:{FOLDER}"])
    assert "不是 false" in guarded(["--config", CONF, "--ask-password", "true", "mkdir",
                                    f"gdrive:{FOLDER}"])


def test_missing_flag_value_is_refused():
    assert "沒有值" in guarded(["--drive-root-folder-id"])
    assert "沒有值" in guarded(["--config"])
    assert "沒有值" in guarded(["--drive-root-folder-id", "ID", "copy",
                                "--files-from"])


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
    root_file = tmp_path / "root-id"
    root_file.write_text("ID", encoding="utf-8")
    env = {**os.environ, "MEASURE_R4_FOLDER": FOLDER,
           "MEASURE_R4_CALLS": str(calls), "MEASURE_R4_MARKER": str(marker),
           "MEASURE_R4_ROOT": str(root_file),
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


# ---------------------------------------------------------------------------
# Review 5 (#711): the exact non-root lsjson shape, the rooted path names, the
# root-id file the wrapper compares, and the --files-from symlink rule
# ---------------------------------------------------------------------------

def test_non_root_lsjson_gdrive_is_only_the_exact_dirs_only_shape():
    """review 5 中1: `lsjson gdrive: --dirs-only` (and nothing else) may list the root."""
    # The shape store.py:662 / cache.py:391 send, through _run's --config pair.
    assert guarded(["lsjson", "gdrive:", "--dirs-only"]) is None
    assert guarded(["--config", CONF, "--ask-password=false", "lsjson", "gdrive:",
                    "--dirs-only"]) is None
    for argv in (
        ["lsjson", "gdrive:"],
        ["lsjson", "gdrive:", "--dirs-only", "-R"],
        ["lsjson", "gdrive:", "--dirs-only", "--hash"],
        ["lsjson", "gdrive:", "--dirs-only", "--fast-list"],
        ["lsjson", "gdrive:", "--dirs-only", "--files-only"],
        ["--config", CONF, "--ask-password=false", "lsjson", "gdrive:",
         "--dirs-only", "--hash"],
        ["lsjson", "gdrive:", "--dirs-only", "gdrive:sessions"],
    ):
        assert guarded(argv), argv


def test_root_mode_refuses_the_root_and_names_agora_never_uses():
    """review 5 中2: the rooted path-mutating subcommands name a real agora path."""
    # No `rel == ""`: purging/deleting/copying to the folder root itself.
    for cmd in ("purge", "delete", "deletefile"):
        assert guarded(["--drive-root-folder-id", "ID", cmd, "gdrive:"]), cmd
    assert guarded(["--drive-root-folder-id", "ID", "copyto", "/tmp/lease.json",
                    "gdrive:"])
    # The first segment must be a name agora really keeps under its folder (only
    # `sessions` today: store.py / lease.py / cache.py).
    assert guarded(["--drive-root-folder-id", "ID", "purge", "gdrive:other-folder"])
    assert guarded(["--drive-root-folder-id", "ID", "delete", "gdrive:lease"])
    # `moveto` / `rmdir` are refused even earlier: not agora subcommands at all.
    for cmd in ("moveto", "rmdir"):
        assert "不在白名單" in guarded(["--drive-root-folder-id", "ID", cmd,
                                       "gdrive:sessions/X"]), cmd
    # What agora really sends is still allowed.
    assert guarded(["--drive-root-folder-id", "ID", "purge", "gdrive:sessions/X"]) is None
    assert guarded(["--drive-root-folder-id", "ID", "delete", "gdrive:sessions"]) is None
    assert guarded(["--drive-root-folder-id", "ID", "deletefile",
                    "gdrive:sessions/X/lease.json"]) is None
    assert guarded(["--drive-root-folder-id", "ID", "copyto", "/tmp/lease.json",
                    "gdrive:sessions/X/lease.json"]) is None
    # A root listing is a real agora call too (cache.py:395): not a path mutation.
    assert guarded(["--drive-root-folder-id", "ID", "lsjson", "gdrive:",
                    "--dirs-only"]) is None


DOTDOT_TARGETS = ["sessions/../x", "sessions/./../x", "sessions//..",
                  "sessions/../..", "sessions/../../x", "..", "../x"]


@pytest.mark.parametrize("path", DOTDOT_TARGETS)
def test_root_mode_purge_refuses_a_dotdot_segment(path):
    """review 6 中1: `purge gdrive:sessions/../x` names `x` at the folder root, not under `sessions`."""
    reason = guarded(["--drive-root-folder-id", "ID", "purge", f"gdrive:{path}"])
    assert reason is not None, path
    assert "escape" in reason, (path, reason)
    # The same name without `..` is what agora really sends, so the refusal is the climb.
    assert guarded(["--drive-root-folder-id", "ID", "purge", "gdrive:sessions/x"]) is None


@pytest.mark.parametrize("path", DOTDOT_TARGETS)
def test_root_mode_deletefile_refuses_a_dotdot_segment(path):
    """review 6 中1: `deletefile gdrive:sessions/../x` must not delete outside the folder."""
    reason = guarded(["--drive-root-folder-id", "ID", "deletefile", f"gdrive:{path}"])
    assert reason is not None, path
    assert "escape" in reason, (path, reason)
    assert guarded(["--drive-root-folder-id", "ID", "deletefile",
                    "gdrive:sessions/X/lease.json"]) is None


@pytest.mark.parametrize("cmd", ["delete", "copyto"])
def test_root_mode_other_path_mutators_refuse_a_dotdot_segment(cmd):
    """The same climb through `delete` / `copyto` is refused too (one rule, every subcommand)."""
    for path in DOTDOT_TARGETS:
        argv = ["--drive-root-folder-id", "ID", cmd, f"gdrive:{path}"]
        if cmd == "copyto":
            argv = ["--drive-root-folder-id", "ID", cmd, "/tmp/lease.json",
                    f"gdrive:{path}"]
        reason = guarded(argv)
        assert reason is not None, (cmd, path)
        assert "escape" in reason, (cmd, path, reason)


def test_drive_root_folder_id_must_be_the_measured_folder():
    """review 5 中2: the rooted id is the one the run resolved, never the caller's word."""
    # No MEASURE_R4_ROOT value (no root-id file) is fail-closed, not open.
    assert "MEASURE_R4_ROOT" in m.guard_violation(
        ["--drive-root-folder-id", "ID", "lsjson", "gdrive:sessions/X"], FOLDER)
    assert "不是量測資料夾" in m.guard_violation(
        ["--drive-root-folder-id", "ID", "lsjson", "gdrive:sessions/X"], FOLDER,
        expected_root="OTHER")
    assert m.guard_violation(
        ["--drive-root-folder-id", "ID", "lsjson", "gdrive:sessions/X"], FOLDER,
        expected_root="ID") is None


def test_wrapper_reads_the_root_id_file_and_fails_closed_without_it(tmp_path):
    """review 5 中2: the wrapper's expected root is the file the run wrote, every call."""
    real = tmp_path / "real-rclone"
    real.write_text("#!/bin/sh\necho ran\n", encoding="utf-8")
    real.chmod(0o755)
    marker, calls = tmp_path / "violation.log", tmp_path / "calls.log"
    wrapper = tmp_path / "wrapper"
    m.write_wrapper(wrapper, calls_log=calls, marker=marker)
    root_file = tmp_path / "root-id"
    argv = ["--drive-root-folder-id", "ID", "lsjson", "gdrive:sessions/X"]

    def run(root):
        env = {**os.environ, "MEASURE_R4_FOLDER": FOLDER,
               "MEASURE_R4_CALLS": str(calls), "MEASURE_R4_MARKER": str(marker),
               "MEASURE_R4_REAL_RCLONE": str(real)}
        env.pop("MEASURE_R4_ROOT", None)
        if root is not None:
            env["MEASURE_R4_ROOT"] = str(root)
        return subprocess.run([str(wrapper), *argv], env=env,
                              capture_output=True, text=True)

    missing = run(root_file)          # the file the run has not written yet
    assert missing.returncode == m.GUARD_RC and missing.stdout == ""
    assert run(None).returncode == m.GUARD_RC          # not even configured
    root_file.write_text("OTHER", encoding="utf-8")    # another folder's id
    assert run(root_file).returncode == m.GUARD_RC
    root_file.write_text("ID\n", encoding="utf-8")     # the resolved one
    good = run(root_file)
    assert good.returncode == 0 and good.stdout.strip() == "ran"
    assert len(marker.read_text(encoding="utf-8").splitlines()) == 3


def test_files_from_must_stay_under_the_temp_dirs_after_resolving_links(tmp_path):
    """review 5 中3: a listing reached through a symlink or `..` is outside the run."""
    inside = tmp_path / "tmp"
    inside.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("x", encoding="utf-8")
    link = inside / "list.txt"
    link.symlink_to(outside)
    own = inside / "own.txt"
    own.write_text("x", encoding="utf-8")

    def checked(path):
        return m.guard_violation(
            ["--drive-root-folder-id", "ID", "copy", "--files-from", str(path),
             "gdrive:sessions"], FOLDER, config=CONF, tmp_roots=(str(inside),),
            expected_root="ID")

    assert "不在腳本暫存目錄下" in checked(link)
    assert "不在腳本暫存目錄下" in checked(inside / ".." / "secret.txt")
    assert checked(own) is None


def test_dry_run_writes_the_folder_id_the_guard_compares(tmp_path):
    """review 5 中2: the dry-run flow still runs and the root-id is the fake's folder id."""
    proc = _drive_driver(tmp_path, "root_id_driver", '''
from pathlib import Path
real = m.create_sessions
seen = {}
def spy(paths, home_root, count, **kwargs):
    out = real(paths, home_root, count, **kwargs)
    seen["root"] = Path(kwargs["root_id_file"]).read_text(encoding="utf-8")
    return out
m.create_sessions = spy
code = m.main(["--dry-run", "--rounds", "1"])
Path(__file__).with_name("root-id.txt").write_text(seen["root"], encoding="utf-8")
raise SystemExit(code)
''')
    assert proc.returncode == 0, proc.stderr
    assert "Traceback" not in proc.stderr
    assert (tmp_path / "root-id.txt").read_text(encoding="utf-8") == FOLDER
