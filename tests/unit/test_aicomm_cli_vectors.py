import _guard  # noqa: F401  (T8: these helpers need isolation)

"""C-1: the same fixed command vectors against the pre-split CLI and this one (#663).

How to rerun: `uv run pytest tests/unit/test_aicomm_cli_vectors.py -q`.

The baseline is the pre-split `src/aicomm/cli.py` read from git (`origin/main`, or the
design baseline commit when that ref is not in this clone) and restored into a throwaway
directory under pytest's tmp dir - it is never written into the repo. Each vector runs
`python -m aicomm ...` twice, once against the restored baseline package and once against
`src/`, with the same fake `angareion`, the same fixed local spool contents and the same
environment. stdout bytes, stderr bytes, the exit code and the `angareion` argv sequence
must be identical. The `angareion` argv sequence is compared too, except for the two
vectors whose local mail is delivered in the first `--wait` round: there the parent may
stop the child before it has started, so whether its log line exists is scheduling, not
behaviour. The only normalisation is the isolation path itself: each run's HOME, spool
root and run directory are replaced by `<HOME>`, `<SPOOL>` and `<RUN>` before comparing,
so a difference that is only a temporary path is not a difference.

A vector may also carry `stdin`, which both runs then receive as their standard input (the
fake `angareion` logs the bytes it reads, so the comparison covers them). The other vectors
get `/dev/null`, so nothing can block on a terminal. `send_stdin` is the "read stdin once
and reuse it" case: the body is `-`, and the text the CLI read must arrive at `angareion`
exactly as given - a second read would hand it an empty string. `send_require_wake_not_woken`
is the remote route with `--require-wake` and nobody to wake: the message is delivered, the
`wake:` line says `not-woken`, and the exit code is 4.
"""

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from _aicomm_fakes import FAKE_ID, SENDER, install_fake_angareion, make_message, put_local
from aicomm import protocol

REPO = Path(__file__).resolve().parents[2]
#: The design's stated baseline; used when `origin/main` is not in this clone (shallow CI).
DESIGN_BASELINE = "5d67273546c1cf2d50d22b711e01f5842b65ccd3"

LOCAL_EARLY = make_message(identity="demo-pm-t1", to=SENDER, content="本機早",
                           message_id="01AAAAAAAAAAAAAAAAAAAAAAAA",
                           at="2026-12-01T10:00:00.100000+00:00")
LOCAL_LATE = make_message(identity="demo-pm-t1", to=SENDER, content="本機晚",
                          message_id="01CCCCCCCCCCCCCCCCCCCCCCCC",
                          at="2026-12-01T10:00:00.900000+00:00")
REMOTE_MIDDLE = make_message(identity="demo-pm-t1", to=SENDER, content="遠端中",
                             message_id=FAKE_ID, at="2026-12-01T10:00:00.500000+00:00")
#: The standard input a `--body -` vector gets: several lines, so a truncation would show.
STDIN_BODY = "第一行\n第二行\n"


def remote_json(*messages) -> str:
    """What `angareion read --json` prints: the frozen shape plus `received_at`."""
    return json.dumps([{**{key: message.get(key) for key in protocol.MESSAGE_KEYS},
                        "received_at": None} for message in messages],
                      indent=2, ensure_ascii=False) + "\n"


@dataclass(frozen=True)
class Vector:
    name: str
    argv: tuple[str, ...]
    env: tuple[tuple[str, str], ...] = ()
    local: tuple[dict, ...] = ()
    stdin: str | None = None
    compare_calls: bool = True


VECTORS = (
    Vector("no_command", ()),
    Vector("empty_read", ("inbox",)),
    Vector("merged_text", ("inbox",),
           (("FAKE_ANG_READ_OUT", remote_json(REMOTE_MIDDLE)),), (LOCAL_EARLY, LOCAL_LATE)),
    Vector("merged_json", ("inbox", "--json"),
           (("FAKE_ANG_READ_OUT", remote_json(REMOTE_MIDDLE)),), (LOCAL_EARLY,)),
    Vector("unreadable_remote", ("inbox",),
           (("FAKE_ANG_READ_OUT", "not json: from demo-pm-t1\n"),), (LOCAL_EARLY,)),
    Vector("bad_wait", ("inbox", "--wait", "nan")),
    Vector("backend_failure", ("inbox",),
           (("FAKE_ANG_READ_EXIT", "2"), ("FAKE_ANG_READ_OUT", "backend down\n"))),
    Vector("wait_timeout", ("inbox", "--wait", "5"),
           (("FAKE_ANG_WAIT_EXIT", "3"), ("FAKE_ANG_WAIT_ERR", "angareion: 等不到\n"))),
    Vector("wait_backend_error", ("inbox", "--wait", "5"),
           (("FAKE_ANG_WAIT_EXIT", "2"), ("FAKE_ANG_WAIT_ERR", "angareion: 後端錯\n"))),
    Vector("wait_then_read", ("inbox", "--wait", "5"),
           (("FAKE_ANG_READ_OUT", "from: demo-pm-t1\nhello\n"),)),
    Vector("wait_local_first", ("inbox", "--wait", "5"),
           (("FAKE_ANG_WAIT_EXIT", "3"),), (LOCAL_EARLY,), compare_calls=False),
    Vector("wait_json_local", ("inbox", "--wait", "5", "--json"),
           (("FAKE_ANG_WAIT_EXIT", "3"),), (LOCAL_EARLY,), compare_calls=False),
    Vector("send_conflicting_flags", ("send", "--channel", "team-demo", "--to", "demo-pm-t1",
                                      "--body", "x", "--require-wake", "--no-wake")),
    Vector("send_bad_ticket", ("send", "--channel", "team-demo", "--to", "demo-pm-t1",
                               "--body", "x", "--ticket", "nope")),
    Vector("send_ref_without_equals", ("send", "--channel", "team-demo", "--to", "demo-pm-t1",
                                       "--body", "x", "--ref", "nope")),
    # A normal send with the body on stdin: read once, then reused as `angareion`'s stdin.
    Vector("send_stdin", ("send", "--channel", "team-demo", "--to", "demo-pm-t1", "--body", "-"),
           stdin=STDIN_BODY),
    # The remote route with `--require-wake` and nobody who can be woken (no sidecar, no
    # link): delivered, `not-woken` on stderr, exit 4.
    Vector("send_require_wake_not_woken", ("send", "--channel", "team-demo", "--to", "demo-pm-t1",
                                           "--body", "x", "--require-wake")),
)


def _git_show(rev: str) -> bytes | None:
    proc = subprocess.run(["git", "-C", str(REPO), "show", f"{rev}:src/aicomm/cli.py"],
                          capture_output=True)
    return proc.stdout if proc.returncode == 0 else None


@pytest.fixture(scope="module")
def baseline_src(tmp_path_factory) -> Path:
    """The pre-split package, restored outside the repo; skips when git has no baseline."""
    source = None
    for ref in ("origin/main", DESIGN_BASELINE):
        found = _git_show(ref)
        if found and b"def _inbox_wait(" in found:  # the pre-split CLI keeps the wait here
            source = found
            break
    if source is None:
        pytest.skip("合併後無基底可比，僅合併前有意義：no pre-split cli.py reachable from "
                    "origin/main or the design baseline (#663)")
    root = tmp_path_factory.mktemp("baseline-663") / "src"
    shutil.copytree(REPO / "src" / "aicomm", root / "aicomm",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (root / "aicomm" / "cli.py").write_bytes(source)
    return root


def _normalise(stream: bytes, run_dir: Path) -> bytes:
    """Replace this run's isolation paths, longest first, so only they are normalised."""
    for path, replacement in ((run_dir / "home", b"<HOME>"), (run_dir / "spool", b"<SPOOL>"),
                              (run_dir, b"<RUN>")):
        stream = stream.replace(str(path).encode(), replacement)
    return stream


def _run(vector: Vector, package_root: Path, run_dir: Path):
    run_dir.mkdir(parents=True)
    home = run_dir / "home"
    home.mkdir()
    bin_dir = run_dir / "bin"
    install_fake_angareion(bin_dir)
    for message in vector.local:
        put_local(run_dir / "spool", SENDER, message)
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("FAKE_ANG_", "AICOMM_"))}
    env.update({
        "HOME": str(home),
        "AICOMM_SPOOL_DIR": str(run_dir / "spool"),
        "AICOMM_SIDECAR": "http://127.0.0.1:1",
        "AICOMM_SIDECAR_LINK": str(run_dir / "link"),
        "ANGAREION_IDENTITY": SENDER,
        "FAKE_ANG_LOG": str(run_dir / "calls.jsonl"),
        "PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}",
        "PYTHONPATH": str(package_root),
    })
    env.update(dict(vector.env))
    if vector.stdin is None:  # no vector may block on a terminal
        proc = subprocess.run([sys.executable, "-m", "aicomm", *vector.argv], cwd=str(run_dir),
                              env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    else:
        proc = subprocess.run([sys.executable, "-m", "aicomm", *vector.argv], cwd=str(run_dir),
                              env=env, input=vector.stdin.encode("utf-8"),
                              capture_output=True, timeout=120)
    log = run_dir / "calls.jsonl"
    calls = ([json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
             if log.exists() else [])
    return (proc.returncode, _normalise(proc.stdout, run_dir),
            _normalise(proc.stderr, run_dir), calls)


def _imported_package(package_root: Path, run_dir: Path) -> str:
    env = {**os.environ, "PYTHONPATH": str(package_root)}
    proc = subprocess.run([sys.executable, "-c", "import aicomm; print(aicomm.__file__)"],
                          cwd=str(run_dir), env=env, capture_output=True, text=True, timeout=60)
    return proc.stdout.strip()


def test_c1_each_run_imports_the_package_it_was_pointed_at(baseline_src, tmp_path):
    for root in (baseline_src, REPO / "src"):
        assert Path(_imported_package(root, tmp_path)) == root / "aicomm" / "__init__.py"


def test_c1_the_vectors_are_not_vacuous(baseline_src, tmp_path):
    """Both sides answering nothing would compare equal for the wrong reason."""
    results = {vector.name: _run(vector, baseline_src, tmp_path / vector.name)
               for vector in VECTORS}
    assert results["empty_read"][2]          # the empty-inbox hint is on stderr
    assert results["merged_text"][1]         # the delivered messages are on stdout
    assert results["merged_text"][3]         # and the fake angareion was really called
    assert results["bad_wait"][0] == 1
    assert results["backend_failure"][0] == 2
    assert results["wait_timeout"][0] == 3
    assert results["wait_local_first"][1]    # the local message, never a remote read
    # The stdin vector really read stdin once and handed that text to `angareion` as its
    # stdin (the fake logs what it read); an empty second read would fail here.
    send_stdin_calls = results["send_stdin"][3]
    assert [call["argv"][0] for call in send_stdin_calls] == ["send"]
    assert [call["stdin"] for call in send_stdin_calls] == [STDIN_BODY]
    assert results["send_stdin"][1] == (FAKE_ID + "\n").encode()

    # The remote `--require-wake` vector was delivered and knowingly not woken: exit 4.
    assert results["send_require_wake_not_woken"][0] == 4
    assert b"wake: demo-pm-t1 not-woken " in results["send_require_wake_not_woken"][2]


@pytest.mark.parametrize("vector", VECTORS, ids=[vector.name for vector in VECTORS])
def test_c1_the_pre_split_and_split_cli_answer_the_same_vector(vector, baseline_src, tmp_path):
    baseline = _run(vector, baseline_src, tmp_path / "baseline")
    candidate = _run(vector, REPO / "src", tmp_path / "candidate")
    assert candidate[:3] == baseline[:3], (f"vector {vector.name} differs\n"
                                           f"  baseline : {baseline[:3]!r}\n"
                                           f"  candidate: {candidate[:3]!r}")
    if vector.compare_calls:
        assert candidate[3] == baseline[3], (f"vector {vector.name} argv/stdin differs\n"
                                             f"  baseline : {baseline[3]!r}\n"
                                             f"  candidate: {candidate[3]!r}")
