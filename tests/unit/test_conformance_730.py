"""#730: agora v5 conformance, the parts a synthetic Drive can settle (MLP#2244 PR-2).

Every case runs real `agora` processes against one isolated state and `tests/fakes/fake_rclone.py`:

1. two processes write the same session at once: nothing is lost or torn;
2. an old binary (a git checkout from before `capabilities`) and the current one share one Drive;
3. the detached background uploader really runs and empties the outbox;
4. `agora capabilities --json` equals the table below, field by field (current main only).

What needs a real Drive or machine (lease settle timing, cross-machine clocks) is not here.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import json
import os
import re
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

from agora import header as h, store
from test_agent_claude_increment import Session

REPO = Path(__file__).resolve().parent.parent.parent
FAKE = REPO / "tests" / "fakes" / "fake_rclone.py"
SID = "aaaaaaaa-bbbb-4ccc-8ddd-000000000730"
#: the commit before `capabilities --json` (#683) landed (`1ba16a5a~1`), by full name so it can be fetched
OLD_REV = "577cd01df4529a6becf877f381584a4d9d1cc600"
LIMIT = 90

#: Writes `<go>.ready-<pid>`, waits for the go-file (the parent writes it once every child is ready), then runs
#: `agora.cli.main`, so the writes overlap without any wall-clock wait.
CHILD = """
import os, sys, time
go = sys.argv[1]
open(f"{go}.ready-{os.getpid()}", "w").close()
while not os.path.exists(go):
    time.sleep(0.005)
from agora import cli
sys.exit(cli.main(sys.argv[2:]))
"""
PLAIN = "import sys\nfrom agora import cli\nsys.exit(cli.main(sys.argv[1:]))\n"


@pytest.fixture
def drive(tmp_path, monkeypatch):
    remote = tmp_path / "remote"
    remote.mkdir()
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    monkeypatch.setenv("TMPDIR", str(tmp_path))  # conftest leaves TMPDIR alone; pin it so an outer TMPDIR=/tmp can't trip the guard
    monkeypatch.setenv("AGORA_CLAUDE_HOME", str(tmp_path / "claude-home"))
    (tmp_path / "config").mkdir(exist_ok=True)
    proj = tmp_path / "claude-home" / ".claude" / "projects" / "-golden-conf"
    proj.mkdir(parents=True)
    Session(proj, SID).turns(10)
    # same rule as tests/perf/measure_continue_mem.py: never run outside the temporary state
    p = store.Paths.from_env()
    for d in (p.config, p.cache, p.state, Path(os.environ["HOME"]), Path(os.environ["TMPDIR"])):
        assert Path(d).resolve().is_relative_to(tmp_path.resolve()), f"NOT ISOLATED: {d}"
    return remote


def _py(script: Path, args: list[str], *, pythonpath: str | None = None, extra=None, **kw):
    env = {**os.environ, **(extra or {})}
    if pythonpath:
        env["PYTHONPATH"] = pythonpath
    return subprocess.Popen([sys.executable, str(script), *args], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env=env, **kw)


def _done(p: subprocess.Popen):
    try:
        out, err = p.communicate(timeout=LIMIT)
    except subprocess.TimeoutExpired:
        p.kill()
        out, err = p.communicate()
        pytest.fail(f"process hung for {LIMIT}s: {err[-300:]}")
    return p.returncode, out.strip(), err


def _scripts(tmp_path) -> tuple[Path, Path]:
    child, plain = tmp_path / "child.py", tmp_path / "plain.py"
    child.write_text(CHILD)
    plain.write_text(PLAIN)
    return child, plain


def _import(plain: Path, *, pythonpath=None, extra=None) -> str:
    code, out, err = _done(_py(plain, ["import", "session", "--external-session-id", SID, "--agent", "claude"],
                               pythonpath=pythonpath, extra=extra))
    assert code == 0, err
    assert out.startswith("agora:"), (out, err)
    return out


def _header_on_disk(ulid: str) -> dict:
    p = store.Paths.from_env()
    path = p.outbox / ulid / "session.md"
    if not path.is_file():
        path = p.mirror / ulid / "session.md"
    hdr, _ = h.split_document(path.read_text(encoding="utf-8"))
    return hdr


def _drive_header(remote: Path, ulid: str) -> dict:
    text = (remote / "agora" / "sessions" / ulid / "session.md").read_text(encoding="utf-8")
    hdr, _ = h.split_document(text)
    return hdr


def _release(go: Path, n: int) -> None:
    """Open the gate once `n` children have written their ready file: they really overlap, no clock."""
    end = time.monotonic() + LIMIT
    while len(list(go.parent.glob(f"{go.name}.ready-*"))) < n:
        if time.monotonic() > end:
            pytest.fail(f"only {len(list(go.parent.glob(f'{go.name}.ready-*')))} of {n} children got ready")
        time.sleep(0.005)
    go.write_text("go")


def _race(tmp_path, child: Path, jobs: list[list[str]], **kw) -> list[tuple]:
    go = tmp_path / "go"
    procs = [_py(child, [str(go), *j], **kw) for j in jobs]
    _release(go, len(procs))
    results = [_done(p) for p in procs]
    for code, _, err in results:
        if code in (0, 3, 6) or is_remember_race(code, err):
            continue
        pytest.fail(f"exit {code}:\n{err}", pytrace=False)   # not a known outcome: show the whole stderr
    return results


def is_remember_race(code: int, err: str) -> bool:
    """FINDING (#730): `edit` stages into the outbox, and the other process's inline uploader can send
    and clear that outbox folder before `store.remember` copies its session.md into the mirror, so the
    edit dies with FileNotFoundError (exit 2, one "非預期的錯誤" line without AGORA_DEBUG) after Drive already has it. Seen about 1 run in
    10 with two writers. It is recorded here, not fixed: #733 was closed as not planned (a fix needs per-write tmp names and
    mixed-version handling); reopen it if users see the mirror/Drive mismatch. Checked with a fake Drive only: a later sync
    restored the mirror and did not overwrite Drive (an index whose md5 already equals Drive's was not restored)."""
    return code in (1, 2) and "FileNotFoundError" in err and "/outbox/" in err


#: the two exit-2 messages the current binary prints when the old binary has cleared or replaced its
#: outbox entry (src/agora/store.py `_entry_bytes`: the OSError text; `_entry_header`: `缺少 raw-<md5[:12]>.json`)
_OUTBOX_CLOBBER = re.compile(
    r"\[agora\] (?:\[Errno 2\] No such file or directory: '[^'\n]*/outbox/[0-9A-HJKMNP-TV-Z]{26}/session\.md'"
    r"|缺少 raw-[0-9a-f]{12}\.json)")


def is_old_binary_clobber(code: int, err: str) -> bool:
    """#819: the old binary has no write lock, so it can clear or replace the outbox entry that the current
    binary is staging in. That is the known "old binary has no write lock" case: the current edit may then
    not have been uploaded, but it fails loudly (exit 2 with one of these messages as the last line), not silently.
    Only `test_old_and_current_binary_editing_at_once_stay_whole` uses this; `is_remember_race` is unchanged."""
    lines = [line for line in err.splitlines() if line.strip()]
    return code == 2 and bool(lines) and _OUTBOX_CLOBBER.fullmatch(lines[-1]) is not None


#: Exit 3 = "saved in the outbox, the upload goes later": an inline uploader that finds another one
#: holding the upload lock hands over to it. That is not a loss, so long as the drain below finds it.
SENT_OR_QUEUED = (0, 3)


def _drain(timeout=LIMIT) -> None:
    """What the next command's uploader does: send whatever the outbox still holds."""
    r = subprocess.run([sys.executable, "-m", "agora.background"], capture_output=True, text=True,
                       timeout=timeout, env=dict(os.environ))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert not store.waiting_ulids(store.Paths.from_env())


# ---- 1. two processes write the same state at once ---------------------------------------------

def test_two_processes_editing_one_session_lose_nothing(drive, tmp_path):
    child, plain = _scripts(tmp_path)
    sid = _import(plain)
    ulid = sid.split(":")[1]
    results = _race(tmp_path, child, [["edit", "session", sid, "--add-tag", "alpha"],
                                      ["edit", "session", sid, "--add-tag", "beta"]])
    raced = any(is_remember_race(r[0], r[2]) for r in results)
    assert raced or all(r[0] in SENT_OR_QUEUED for r in results), results
    _drain()
    hdr = _drive_header(drive, ulid)
    assert sorted(hdr["tags"]) == ["alpha", "beta"], hdr["tags"]          # neither edit lost, on Drive
    h.validate(hdr)                                                       # and the header is whole
    assert not store.waiting_ulids(store.Paths.from_env())                # nothing stuck in the outbox
    if not raced:                                                         # after the race the mirror may lag
        assert sorted(_header_on_disk(ulid)["tags"]) == ["alpha", "beta"]
        assert sorted(store.Index(store.Paths.from_env()).header(ulid)["tags"]) == ["alpha", "beta"]


def test_two_cas_edits_from_the_same_base_exactly_one_wins(drive, tmp_path):
    child, plain = _scripts(tmp_path)
    sid = _import(plain)
    ulid = sid.split(":")[1]
    base = ["--expect-tags", "[]"]
    results = _race(tmp_path, child, [["edit", "session", sid, "--add-tag", "alpha", *base],
                                      ["edit", "session", sid, "--add-tag", "beta", *base]])
    raced = any(is_remember_race(r[0], r[2]) for r in results)
    assert [r[0] for r in results].count(6) == 1, results                 # one is refused (exit 6) ...
    assert all(r[0] in (*SENT_OR_QUEUED, 6) or is_remember_race(r[0], r[2]) for r in results), results   # ... one writes
    winner = "alpha" if results[0][0] != 6 else "beta"
    _drain()
    assert _drive_header(drive, ulid)["tags"] == [winner]                 # the loser changed nothing
    if not raced:
        assert _header_on_disk(ulid)["tags"] == [winner]


@pytest.mark.parametrize("code, err, want", [
    # the two accepted outcomes: exit 2 and one of the two named messages, as the last line
    (2, "[agora] [Errno 2] No such file or directory: '/x/outbox/01ARZ3NDEKTSV4RRFFQ69G5FAV/session.md'\n", True),
    (2, "[agora] 缺少 raw-19ec8e391a1e.json\n", True),
    (2, "some earlier line\n[agora] 缺少 raw-19ec8e391a1e.json\n", True),
    # same message, other exit code: refused
    (1, "[agora] [Errno 2] No such file or directory: '/x/outbox/01ARZ3NDEKTSV4RRFFQ69G5FAV/session.md'\n", False),
    (1, "[agora] 缺少 raw-19ec8e391a1e.json\n", False),
    (8, "[agora] 缺少 raw-19ec8e391a1e.json\n", False),
    (0, "[agora] 缺少 raw-19ec8e391a1e.json\n", False),
    # exit 2, but another message: refused
    (2, "[agora] 缺少 raw-19ec8e391a1e.jsonx\n", False),
    (2, "[agora] 缺少 raw-19EC8E391A1E.json\n", False),                     # the md5 prefix is lowercase hex
    (2, "[agora] 缺少 session.md\n", False),
    (2, "[agora] [Errno 2] No such file or directory: '/x/mirror/01ARZ3NDEKTSV4RRFFQ69G5FAV/session.md'\n", False),
    (2, "[agora] [Errno 2] No such file or directory: '/x/outbox/short/session.md'\n", False),
    (2, "[agora] 'utf-8' codec can't decode byte 0xe5 in position 3\n", False),
    (2, "[agora] 缺少 raw-19ec8e391a1e.json\n[agora] 還有別的錯\n", False),  # the named message is not the last line
    (2, "", False),
])
def test_old_binary_clobber_accepts_only_the_two_outbox_messages(code, err, want):
    assert is_old_binary_clobber(code, err) is want


def test_two_processes_importing_different_sessions_into_one_state_keep_both(drive, tmp_path):
    child, plain = _scripts(tmp_path)
    other = "aaaaaaaa-bbbb-4ccc-8ddd-000000000731"
    proj = tmp_path / "claude-home" / ".claude" / "projects" / "-golden-conf"
    Session(proj, other).turns(10)
    results = _race(tmp_path, child, [["import", "session", "--external-session-id", SID, "--agent", "claude"],
                                      ["import", "session", "--external-session-id", other, "--agent", "claude"]])
    assert all(r[0] in SENT_OR_QUEUED for r in results), results
    ulids = {r[1].split(":")[1] for r in results}
    assert len(ulids) == 2
    _drain()
    p = store.Paths.from_env()
    assert ulids <= {d.name for d in p.mirror.iterdir() if (d / "session.md").is_file()}
    assert ulids <= {d.name for d in (drive / "agora" / "sessions").iterdir()}
    assert set(store.Index(p).known()) >= ulids


# ---- 2. an old binary and the current one on one Drive -----------------------------------------

@pytest.fixture
def old_tree(tmp_path):
    out = tmp_path / "old-binary"
    out.mkdir()
    tar = tmp_path / "old.tar"
    def archive():
        return subprocess.run(["git", "-C", str(REPO), "archive", "--format=tar", "-o", str(tar), OLD_REV, "src"],
                              capture_output=True, text=True)
    r = archive()
    if r.returncode:        # a shallow checkout (CI: fetch-depth 1): fetch just that one commit from origin
        f = subprocess.run(["git", "-C", str(REPO), "fetch", "--depth=1", "origin", OLD_REV],
                           capture_output=True, text=True, timeout=120)
        r = archive() if f.returncode == 0 else f
        if r.returncode:
            pytest.skip(f"old binary {OLD_REV} is not in this checkout and `git fetch --depth=1 origin {OLD_REV}` "
                        f"failed: {r.stderr.strip()}")
    with tarfile.open(tar) as t:
        t.extractall(out)              # a tar of our own repo, into a fresh directory
    return str(out / "src")


def _is_old(plain: Path, old_tree: str) -> None:
    code, out, err = _done(_py(plain, ["capabilities", "--json"], pythonpath=old_tree))
    assert code != 0, "the old tree must predate `capabilities`"
    code, out, _ = _done(subprocess.Popen(
        [sys.executable, "-c", "import agora; print(agora.__file__)"], stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": old_tree}))
    assert out.startswith(old_tree), out


def test_old_binary_writes_and_the_current_one_reads_and_edits(drive, tmp_path, old_tree):
    child, plain = _scripts(tmp_path)
    _is_old(plain, old_tree)
    sid = _import(plain, pythonpath=old_tree)                      # written by the old binary
    ulid = sid.split(":")[1]
    old_hdr = _drive_header(drive, ulid)
    code, out, err = _done(_py(plain, ["show", "session", sid, "--fingerprint"]))   # new reads old
    assert code == 0 and out.startswith("sha256:"), (code, out, err)
    code, out, err = _done(_py(plain, ["edit", "session", sid, "--add-tag", "from-new",
                                       "--expect-tags", json.dumps(old_hdr["tags"])]))
    assert code == 0, err
    assert _drive_header(drive, ulid)["tags"] == [*old_hdr["tags"], "from-new"]


def test_current_binary_writes_and_the_old_one_reads_and_edits(drive, tmp_path, old_tree):
    child, plain = _scripts(tmp_path)
    _is_old(plain, old_tree)
    sid = _import(plain)                                           # written by the current binary
    ulid = sid.split(":")[1]
    code, out, err = _done(_py(plain, ["show", "session", sid], pythonpath=old_tree))   # old reads new
    assert code == 0 and sid in out, (code, out, err)
    code, out, err = _done(_py(plain, ["edit", "session", sid, "--add-tag", "from-old"], pythonpath=old_tree))
    assert code == 0, err
    hdr = _drive_header(drive, ulid)
    assert "from-old" in hdr["tags"]
    h.validate(hdr)
    code, out, err = _done(_py(plain, ["show", "session", sid, "--fingerprint"]))   # and new still reads it
    assert code == 0 and out.startswith("sha256:"), (code, out, err)


def test_old_and_current_binary_editing_at_once_stay_whole(drive, tmp_path, old_tree, capsys):
    """An old binary has no write lock and no re-read under it, so it can overwrite a concurrent
    edit (a lost update), and it has no staging lock, so it can also die (exit 2, FileNotFoundError
    in the outbox) when the current binary's uploader clears a folder under it. Measured over repeated runs (#730), both edits are sometimes lost (the old binary
    uploads its stale copy, then fails): that is the old binary's flaw, so it is printed, not asserted.
    What must hold is that every exit is a known outcome and the header on Drive and on disk is whole
    and valid. The outcome is printed for the report."""
    child, plain = _scripts(tmp_path)
    _is_old(plain, old_tree)
    sid = _import(plain)
    ulid = sid.split(":")[1]
    go = tmp_path / "go"
    procs = [_py(child, [str(go), "edit", "session", sid, "--add-tag", "new-side"]),
             _py(child, [str(go), "edit", "session", sid, "--add-tag", "old-side"], pythonpath=old_tree)]
    _release(go, len(procs))
    results = [_done(p) for p in procs]
    _drain()
    tags = _drive_header(drive, ulid)["tags"]
    with capsys.disabled():
        print(f"\nold+new concurrent edit: exits={[r[0] for r in results]} tags_on_drive={tags}")
    new = results[0]                      # the old binary may die on the shared outbox (any exit, printed above)
    # #819: when the old binary clears the outbox entry under the current one (no lock on the old side), the
    # current edit may not have been uploaded, but it exits 2 with a named message; that is accepted, nothing else
    assert new[0] in SENT_OR_QUEUED or is_remember_race(new[0], new[2]) or is_old_binary_clobber(new[0], new[2]), results
    assert set(tags) <= {"new-side", "old-side"}, tags     # nothing foreign; one, both or (see below) neither
    for hdr in (_header_on_disk(ulid), _drive_header(drive, ulid)):
        h.validate(hdr)


# ---- 3. the detached background uploader, for real ---------------------------------------------

def test_detached_uploader_empties_the_outbox_and_ends(drive, tmp_path):
    _, plain = _scripts(tmp_path)
    # the one case that is not inline: the CLI starts `python -m agora.background` and returns
    sid = _import(plain, extra={"AGORA_UPLOAD": "detached"})
    ulid = sid.split(":")[1]
    p = store.Paths.from_env()
    log = p.state / "upload.log"
    # Only the detached process writes its progress to upload.log (inline prints it on the CLI's own
    # stderr), so the finish line landing there is what tells a `-m agora.background` child from inline.
    end = time.time() + 60
    while time.time() < end and "背景上傳結束" not in (log.read_text(errors="replace") if log.exists() else ""):
        time.sleep(0.2)
    text = log.read_text(errors="replace") if log.exists() else ""
    assert "背景上傳開始" in text and "背景上傳結束" in text, f"no detached uploader wrote upload.log: {text!r}"
    while time.time() < end and (store.waiting_ulids(p) or store.uploader_is_running(p)):
        time.sleep(0.2)
    assert not store.waiting_ulids(p), "the outbox is not empty"
    assert not store.uploader_is_running(p), "the uploader did not end"
    assert (drive / "agora" / "sessions" / ulid / "session.md").is_file()
    assert _drive_header(drive, ulid)["id"] == sid
    assert "Traceback" not in log.read_text(errors="replace")


def test_background_module_run_uploads_a_staged_session(drive, tmp_path):
    from test_upload_batch import _stage
    p = store.Paths.from_env()
    ulid = _stage(p)
    assert ulid in store.waiting_ulids(p)
    r = subprocess.run([sys.executable, "-m", "agora.background"], capture_output=True, text=True,
                       timeout=LIMIT, env=dict(os.environ))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert not store.waiting_ulids(p)
    assert (drive / "agora" / "sessions" / ulid / "session.md").is_file()


# ---- 4. `agora capabilities --json`, current main ----------------------------------------------

#: the 14 fields of the v5 conformance, field -> expected value; later versions may add fields,
#: and `capabilities.version` is checked separately (integer, >= 5)
EXPECTED_CAPABILITIES = {
    "schema_version": 1,
    "capabilities.lease_v1": "best_effort",
    "capabilities.pre_write_check": True,
    "capabilities.min_ttl": 600,
    "capabilities.max_ttl": 3600,
    "capabilities.fingerprint_stable": True,
    "capabilities.live_fork_no_spawn": True,
    "capabilities.set_tags_atomic_cas": True,
    "cli.fork_command": True,
    "cli.show_fingerprint_flag": True,
    "cli.search_fingerprint_flag": True,
    "cli.edit_expect_flags": True,
    "cli.cas_conflict_exit_code": 6,
}


def _flat(d: dict, prefix="") -> dict:
    out = {}
    for k, v in d.items():
        out.update(_flat(v, f"{prefix}{k}.") if isinstance(v, dict) else {f"{prefix}{k}": v})
    return out


def test_capabilities_json_matches_the_table_field_by_field(tmp_path, capsys):
    _, plain = _scripts(tmp_path)
    code, out, err = _done(_py(plain, ["capabilities", "--json"]))
    assert code == 0 and err == "", (code, err)
    actual = _flat(json.loads(out))
    ver = actual.get("capabilities.version")
    assert type(ver) is int and ver >= 5, ver
    rows = []
    for field, want in EXPECTED_CAPABILITIES.items():
        got = actual.get(field, "<missing>")
        rows.append((field, want, got, "ok" if got == want and type(got) is type(want) else "DIFF"))
    with capsys.disabled():
        print("\nfield | expected | actual | result")
        for r in rows:
            print(" | ".join(map(str, r)))
        print("extra fields (allowed):", sorted(set(actual) - set(EXPECTED_CAPABILITIES) - {"capabilities.version"}))
    assert [r for r in rows if r[3] != "ok"] == []


# ---- 5. the fake itself: its snapshot numbering when another process took the number -----------

def test_fake_rclone_snapshot_skips_a_number_another_process_took(tmp_path):
    remote = tmp_path / "remote"
    remote.mkdir()
    snaps = tmp_path / "snapshots"
    snaps.mkdir()
    (snaps / "0000").write_text("taken")      # not a directory, so the count is 0, yet 0000 is occupied
    env = {**os.environ, "FAKE_REMOTE": str(remote)}
    r = subprocess.run([sys.executable, str(FAKE), "mkdir", "gdrive:agora"], capture_output=True, text=True,
                       env=env, timeout=LIMIT)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert (snaps / "0001" / "agora").is_dir()
