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
behaviour. The only normalisation is the isolation path itself - each run's HOME, spool
root and run directory are replaced by `<HOME>`, `<SPOOL>` and `<RUN>` before comparing -
plus, only for a vector that publishes locally and therefore mints its own id, that id's
26-character ULID replaced by `<ULID>`; a difference that is only a temporary path or a
freshly minted id is not a difference.

A vector may also carry `stdin`, which both runs then receive as their standard input (the
fake `angareion` logs the bytes it reads, so the comparison covers them). The other vectors
get `/dev/null`, so nothing can block on a terminal. `send_stdin` is the "read stdin once
and reuse it" case: the body is `-`, and the text the CLI read must arrive at `angareion`
exactly as given - a second read would hand it an empty string. `send_require_wake_not_woken`
is the remote route with `--require-wake` and nobody to wake: the message is delivered, the
`wake:` line says `not-woken`, and the exit code is 4.

The send route has more than one shape, so the vectors cover each one `send` can take: a
local publish (with a ready marker and a fake sidecar), one that must not poke (`--no-wake`,
a self send), one whose poke is refused (409 carries a reason), the `--require-wake` local
case (still 0, J-653-13), a ready recipient whose sidecar cannot be reached (falls back),
and an invalid sidecar hook (the message goes through Angareion and nobody is woken, or 4
with `--require-wake`). The local vectors' `<ULID>` is checked by
`test_c1_the_vectors_are_not_vacuous`, so the replacement cannot hide a missing id.

A vector that publishes locally also compares the message files the run left in the
spool, not just the two streams: the bodies are read after both runs and compared with
the same limited normalisation (each id becomes `<ULID>`, each `at` becomes `<AT>`). The
`send_local_stdin` vector is the local route with the body on stdin (`--body -` plus a
fixed standard input): its spool file must carry the text read from stdin, never the
literal `-`, and a second read would publish an empty content. That comparison is what
catches a local path that stops passing stdin through while every stream stays identical.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from _aicomm_fakes import (FAKE_ID, SENDER, FakeSidecar, install_fake_angareion,
                           make_message, make_ready, put_local)
from aicomm import protocol

REPO = Path(__file__).resolve().parents[2]
#: The design's stated baseline; used when `origin/main` is not in this clone (shallow CI).
DESIGN_BASELINE = "5d67273546c1cf2d50d22b711e01f5842b65ccd3"
#: Each split left one of these behind: the pre-split CLI kept the wait and the local send.
SPLIT_MARKERS = (b"def _inbox_wait(", b"def _try_local_send(")
TARGET = "demo-pm-t1"
ULID_RE = re.compile(rb"[0-9A-HJKMNP-TV-Z]{26}")
#: The one non-deterministic field in a spool file besides the id: `now_iso()`'s stamp.
AT_RE = re.compile(rb'"at": "[^"]*"')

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
    #: A local publish mints its own id; only then is a ULID replaced before comparing.
    mints_id: bool = False
    #: Compare the message files this run published into the local spool as well.
    compare_published: bool = False
    #: Identities whose inbox is made ready (the local route's capability marker).
    ready: tuple[str, ...] = ()
    #: `(name, state)` agents on one fake sidecar; empty means no sidecar is started.
    sidecar: tuple[tuple[str, str], ...] = ()
    #: `(name, status, body)` — a poke answer that overrides the sidecar's default.
    poke_answer: tuple[str, int, bytes] | None = None


VECTORS = (
    Vector("no_command", ()),
    # #1100: candidate always passes --json to `angareion read` when a local reader exists.
    Vector("empty_read", ("inbox",), compare_calls=False),
    Vector("merged_text", ("inbox",),
           (("FAKE_ANG_READ_OUT", remote_json(REMOTE_MIDDLE)),), (LOCAL_EARLY, LOCAL_LATE)),
    Vector("merged_json", ("inbox", "--json"),
           (("FAKE_ANG_READ_OUT", remote_json(REMOTE_MIDDLE)),), (LOCAL_EARLY,)),
    Vector("unreadable_remote", ("inbox",),
           (("FAKE_ANG_READ_OUT", "not json: from demo-pm-t1\n"),), (LOCAL_EARLY,)),
    Vector("bad_wait", ("inbox", "--wait", "nan")),
    # #1100: candidate always passes --json to `angareion read` when a local reader exists.
    Vector("backend_failure", ("inbox",),
           (("FAKE_ANG_READ_EXIT", "2"), ("FAKE_ANG_READ_OUT", "backend down\n")),
           compare_calls=False),
    Vector("wait_timeout", ("inbox", "--wait", "5"),
           (("FAKE_ANG_WAIT_EXIT", "3"), ("FAKE_ANG_WAIT_ERR", "angareion: 等不到\n"))),
    Vector("wait_backend_error", ("inbox", "--wait", "5"),
           (("FAKE_ANG_WAIT_EXIT", "2"), ("FAKE_ANG_WAIT_ERR", "angareion: 後端錯\n"))),
    # #1100: fake returns text or JSON per --json; candidate passes --json when local reader exists.
    Vector("wait_then_read", ("inbox", "--wait", "5"),
           (("FAKE_ANG_READ_OUT", protocol.format_message(REMOTE_MIDDLE)),
            ("FAKE_ANG_READ_JSON", remote_json(REMOTE_MIDDLE))),
           compare_calls=False),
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
    # The local route: a ready recipient the local sidecar can take, so the message is
    # published and poked without Angareion. The id is the only output it mints.
    Vector("send_local", ("send", "--channel", "team-demo", "--to", TARGET, "--body", "x"),
           ready=(TARGET,), sidecar=((TARGET, "idle"),), mints_id=True),
    # The local route with the body on stdin: the text is read once and must be what the
    # spool file carries (the streams alone cannot see this - `-` stays in argv either way).
    Vector("send_local_stdin", ("send", "--channel", "team-demo", "--to", TARGET,
                                "--body", "-"), stdin=STDIN_BODY, ready=(TARGET,),
           sidecar=((TARGET, "idle"),), mints_id=True, compare_published=True),
    Vector("send_local_no_wake", ("send", "--channel", "team-demo", "--to", TARGET,
                                  "--body", "x", "--no-wake"),
           ready=(TARGET,), sidecar=((TARGET, "idle"),), mints_id=True),
    Vector("send_local_self", ("send", "--channel", "team-demo", "--to", SENDER, "--body", "x"),
           ready=(SENDER,), sidecar=((SENDER, "idle"),), mints_id=True),
    Vector("send_local_require_wake", ("send", "--channel", "team-demo", "--to", TARGET,
                                       "--body", "x", "--require-wake"),
           ready=(TARGET,), sidecar=((TARGET, "idle"),), mints_id=True),
    # A refused poke: delivered, one `not-woken` line, exit 0 — never resent.
    Vector("send_local_poke_awaiting", ("send", "--channel", "team-demo", "--to", TARGET,
                                        "--body", "x"),
           ready=(TARGET,), sidecar=((TARGET, "running"),), mints_id=True,
           poke_answer=(TARGET, 409, b'{"error": {"code": "agent_awaiting_answer"}}')),
    # A ready recipient whose sidecar cannot be reached: the local route falls back to
    # Angareion, and the wake lookup fails the same way it always did.
    Vector("send_ready_but_no_sidecar", ("send", "--channel", "team-demo", "--to", TARGET,
                                         "--body", "x"), ready=(TARGET,)),
    # The local route is available and the hook is invalid: Angareion delivers, nobody is
    # woken, and `--require-wake` is exit 4 (J-653-22).
    Vector("send_skip_wake", ("send", "--channel", "team-demo", "--to", TARGET, "--body", "x"),
           (("AICOMM_SIDECAR", "http://192.0.2.1:8471"),), ready=(TARGET,)),
    Vector("send_skip_wake_require_wake", ("send", "--channel", "team-demo", "--to", TARGET,
                                           "--body", "x", "--require-wake"),
           (("AICOMM_SIDECAR", "http://192.0.2.1:8471"),), ready=(TARGET,)),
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
        if found and any(marker in found for marker in SPLIT_MARKERS):
            source = found
            break
    if source is None:
        pytest.skip("合併後無基底可比，僅合併前有意義：no pre-split cli.py (the inbox split "
                    "or the local-send split) is reachable from origin/main or the design "
                    "baseline (#663)")
    root = tmp_path_factory.mktemp("baseline-663") / "src"
    shutil.copytree(REPO / "src" / "aicomm", root / "aicomm",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (root / "aicomm" / "cli.py").write_bytes(source)
    return root


def _normalise(stream: bytes, run_dir: Path, *, mints_id: bool) -> bytes:
    """Replace this run's isolation paths, longest first, so only they are normalised."""
    for path, replacement in ((run_dir / "home", b"<HOME>"), (run_dir / "spool", b"<SPOOL>"),
                              (run_dir, b"<RUN>")):
        stream = stream.replace(str(path).encode(), replacement)
    return ULID_RE.sub(b"<ULID>", stream) if mints_id else stream


def _published_bodies(run_dir: Path) -> list[bytes]:
    """The message files this run published into its spool, in name order (none: empty)."""
    return [path.read_bytes()
            for path in sorted((run_dir / "spool").glob("*/messages/*.json"))]


def _normalise_published(bodies: list[bytes], *, mints_id: bool) -> list[bytes]:
    """The same limited normalisation as the streams: the minted id and the `at` stamp."""
    if not mints_id:
        return list(bodies)
    return [AT_RE.sub(b'"at": "<AT>"', ULID_RE.sub(b"<ULID>", body)) for body in bodies]


def _run(vector: Vector, package_root: Path, run_dir: Path):
    run_dir.mkdir(parents=True)
    home = run_dir / "home"
    home.mkdir()
    bin_dir = run_dir / "bin"
    install_fake_angareion(bin_dir)
    for identity in vector.ready:
        make_ready(run_dir / "spool", identity)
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
    sidecar = None
    if vector.sidecar:
        sidecar = FakeSidecar()
        for name, state in vector.sidecar:
            sidecar.agents[name] = {"id": name, "state": state}
        if vector.poke_answer is not None:
            name, status, body = vector.poke_answer
            sidecar.poke_bodies[name] = (status, body)
        env["AICOMM_SIDECAR"] = sidecar.url
    env.update(dict(vector.env))
    try:
        if vector.stdin is None:  # no vector may block on a terminal
            proc = subprocess.run([sys.executable, "-m", "aicomm", *vector.argv], cwd=str(run_dir),
                                  env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                  timeout=120)
        else:
            proc = subprocess.run([sys.executable, "-m", "aicomm", *vector.argv], cwd=str(run_dir),
                                  env=env, input=vector.stdin.encode("utf-8"),
                                  capture_output=True, timeout=120)
    finally:
        if sidecar is not None:
            sidecar.close()
    log = run_dir / "calls.jsonl"
    calls = ([json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
             if log.exists() else [])
    pokes = len(sidecar.pokes()) if sidecar is not None else 0
    published = _published_bodies(run_dir) if vector.compare_published else []
    return (proc.returncode, _normalise(proc.stdout, run_dir, mints_id=vector.mints_id),
            _normalise(proc.stderr, run_dir, mints_id=vector.mints_id), calls, pokes,
            published)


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

    # The local route really published and poked without Angareion, and printed an id
    # (which the comparison replaces with `<ULID>`, so a missing id cannot pass).
    assert results["send_local"][3] == []                       # never `angareion send`
    assert results["send_local"][4] == 1                        # one poke
    assert results["send_local"][1] == b"<ULID>\n"
    assert results["send_local"][2] == b"wake: demo-pm-t1 woken local\n"
    # The local route with the body on stdin publishes the text it read: no Angareion (so
    # never a remote resend), one poke, and the spool file's content is the stdin text -
    # `-` here would mean the local path stopped passing stdin through.
    local_stdin = results["send_local_stdin"]
    assert local_stdin[3] == []                                # no `angareion` call at all
    assert local_stdin[4] == 1                                 # exactly one local poke
    assert local_stdin[1] == b"<ULID>\n"
    assert local_stdin[2] == b"wake: demo-pm-t1 woken local\n"
    assert len(local_stdin[5]) == 1                            # one published message file
    stored = json.loads(local_stdin[5][0])
    assert stored["version"] == protocol.SPOOL_VERSION
    assert stored["message"]["content"] == STDIN_BODY          # the stdin text, not "-"
    assert stored["message"]["to"] == TARGET
    assert results["send_local_no_wake"][4] == 0                # `--no-wake`: no poke
    assert results["send_local_self"][3] == []                  # to self: no Angareion
    assert results["send_local_self"][4] == 0                   # ... and no poke
    # A refused poke is delivered, exit 0, one `not-woken` line (never resent).
    assert results["send_local_poke_awaiting"][0] == 0
    assert results["send_local_poke_awaiting"][3] == []
    assert results["send_local_poke_awaiting"][1] == b"<ULID>\n"
    assert results["send_local_poke_awaiting"][2] == (
        b"wake: demo-pm-t1 not-woken awaiting-answer\n")
    # The local route never turns a delivered message into 4 (J-653-13).
    assert results["send_local_require_wake"][0] == 0
    # A ready recipient whose sidecar cannot be reached goes through Angareion once.
    assert results["send_ready_but_no_sidecar"][0] == 0
    assert [call["argv"][0] for call in results["send_ready_but_no_sidecar"][3]] == ["send"]
    # The invalid hook: Angareion delivers, nobody is woken, and `--require-wake` is 4.
    for name, expected_code in (("send_skip_wake", 0), ("send_skip_wake_require_wake", 4)):
        assert results[name][0] == expected_code
        assert [call["argv"][0] for call in results[name][3]] == ["send"]
        assert b"wake: demo-pm-t1 not-woken " in results[name][2]
        assert "不叫醒".encode() in results[name][2]


@pytest.mark.parametrize("vector", VECTORS, ids=[vector.name for vector in VECTORS])
def test_c1_the_pre_split_and_split_cli_answer_the_same_vector(vector, baseline_src, tmp_path):
    baseline = _run(vector, baseline_src, tmp_path / "baseline")
    candidate = _run(vector, REPO / "src", tmp_path / "candidate")
    if vector.name == "no_command":
        old = "aicomm 只有 send、inbox 與 log 三個指令".encode()
        new = "aicomm 只有 send、inbox、log 與 ready 四個指令".encode()
        assert old in baseline[2]
        assert new in candidate[2]
        baseline = (*baseline[:2], baseline[2].replace(old, new), *baseline[3:])
    assert candidate[:3] == baseline[:3], (f"vector {vector.name} differs\n"
                                           f"  baseline : {baseline[:3]!r}\n"
                                           f"  candidate: {candidate[:3]!r}")
    if vector.compare_calls:
        assert candidate[3] == baseline[3], (f"vector {vector.name} argv/stdin differs\n"
                                             f"  baseline : {baseline[3]!r}\n"
                                             f"  candidate: {candidate[3]!r}")
    if vector.compare_published:
        assert (_normalise_published(candidate[5], mints_id=vector.mints_id)
                == _normalise_published(baseline[5], mints_id=vector.mints_id)), (
            f"vector {vector.name} published message differs\n"
            f"  baseline : {baseline[5]!r}\n"
            f"  candidate: {candidate[5]!r}")
