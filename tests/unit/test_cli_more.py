"""Command-layer gaps from code-pm section 2.

Two harnesses: an in-process FakeAgent (argv ["true"]) for logic, and the
real claude adapter plus a script agent in real subprocesses for anything
involving signals, death or races (U-CON-08/10/11/11b/16/17).
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import json
import os
import errno
import pty
import shutil
import shutil
import signal
import stat
import subprocess
import sys
import textwrap
import time
import uuid
from pathlib import Path

import pytest

from agora import cli, header as h, store
from agora.agents import claude as C
from agora.agents.base import Exported, Launch, format_reading
from _round_seam import in_process_start_child

FAKE_RCLONE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"
FAKE_CLAUDE = Path(__file__).resolve().parent.parent / "fakes" / "fake_claude.py"
CL_FIX = Path(__file__).resolve().parent.parent / "fixtures" / "claude"
CL_SID = "11111111-2222-4333-8444-555555555555"


class FakeAgent:
    """Stores sessions in memory; launching 'talks' by appending a message."""

    name = "opencode"

    def __init__(self):
        self.dir = "/tmp"
        self.sessions: dict[str, list[str]] = {"ses_a": ["把 CSV 轉成 Markdown 表格", "好的，三個步驟"]}
        self.launched: list[Launch] = []
        self.speak = True

    def _exported(self, sid):
        msgs = self.sessions[sid]
        return Exported(session_id=sid, raw=json.dumps({"id": sid, "m": msgs}, ensure_ascii=False).encode(),
                        dir=self.dir, title=msgs[0][:20], created_at="2026-10-01T00:00:00Z",
                        agent_version="9.9", message_count=len(msgs))

    def export(self, sid):
        if sid not in self.sessions:
            from agora.agents.base import AgentError
            raise AgentError(f"沒有這個 session：{sid}")
        return self._exported(sid)

    def turns(self, raw):
        msgs = json.loads(raw)["m"]
        return [("user" if i % 2 == 0 else "assistant", [m]) for i, m in enumerate(msgs)]

    def native(self, turns):
        msgs = [lines[0] for _role, lines in turns if lines]
        return json.dumps({"id": "native", "m": msgs}, ensure_ascii=False).encode()

    def append_native(self, raw, turns):
        """The raw as it is, with `turns` hung on the end (Agent protocol, e080004)."""
        msgs = list(json.loads(raw)["m"])
        if len(msgs) % 2:          # the user turn sits at the odd position: unanswered
            msgs.append(cli.NO_REPLY)
        msgs += [lines[0] for _role, lines in turns if lines]
        return json.dumps({"id": "appended", "m": msgs}, ensure_ascii=False).encode()

    def summarize(self, prompt, workdir):
        return json.dumps({"purpose": "合併要約", "decisions": [], "progress": "進行中",
                           "open_questions": []}, ensure_ascii=False), "fake-model"

    def start_native(self, raw, workdir):
        new = f"ses_n{len(self.sessions)}"
        self.sessions[new] = list(json.loads(raw)["m"])
        launch = Launch(argv=["true"], cwd=str(workdir), agent_session_id=new, before_count=len(self.sessions[new]))
        self.launched.append(launch)
        return launch

    def collect(self, launch):
        if self.speak:
            self.sessions[launch.agent_session_id].append("接著做完了")
        exported = self._exported(launch.agent_session_id)
        return exported if exported.message_count > launch.before_count else None


@pytest.fixture
def env(tmp_path, monkeypatch):
    remote = tmp_path / "remote"
    remote.mkdir()
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE_RCLONE} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    agent = FakeAgent()
    monkeypatch.setattr(cli, "load_agent", lambda name: agent)
    monkeypatch.setattr(cli, "_start_child", in_process_start_child)
    return agent


def run(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out.strip(), out.err


def paths():
    return store.Paths.from_env()


def remote_sessions(tmp_path):
    base = tmp_path / "remote" / "agora" / "sessions"
    return sorted(p.name for p in base.iterdir()) if base.exists() else []


# --- claude-backed harness for subprocess tests --------------------------------

AGENT_SCRIPT = textwrap.dedent("""
    import datetime, json, os, sys, time, uuid
    from agora.agents.claude import encode_project_dir
    sid = sys.argv[sys.argv.index("--resume") + 1]
    mode = os.environ.get("SCRIPT_MODE", "append")
    marker = os.environ.get("SCRIPT_MARKER", "")
    home = os.environ["AGORA_CLAUDE_HOME"]
    def path():
        return os.path.join(home, ".claude", "projects",
                            encode_project_dir(os.getcwd()), sid + ".jsonl")
    def note(text):
        if marker:
            with open(marker, "a") as f:
                f.write(text + "\\n")
    def append(text):
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        user = {"type": "user", "sessionId": sid, "uuid": str(uuid.uuid4()),
                "parentUuid": None, "timestamp": now, "cwd": os.getcwd(),
                "message": {"role": "user", "content": text}}
        assistant = {"type": "assistant", "sessionId": sid, "uuid": str(uuid.uuid4()),
                     "parentUuid": user["uuid"], "timestamp": now, "cwd": os.getcwd(),
                     "message": {"role": "assistant",
                                 "content": [{"type": "text", "text": "ZZAGENT 收到"}]}}
        with open(path(), "a") as f:
            f.write(json.dumps(user, ensure_ascii=False) + "\\n")
            f.write(json.dumps(assistant, ensure_ascii=False) + "\\n")
    if mode == "record-cwd":
        note(os.getcwd())
    elif mode == "check-pending":
        import fcntl
        state = os.environ["AGORA_STATE_DIR"]
        found = locked = None
        for p in sorted(os.listdir(os.path.join(state, "pending"))):
            if not p.endswith(".json") or p.startswith("."):
                continue
            try:
                rec = json.load(open(os.path.join(state, "pending", p)))
            except (OSError, ValueError):
                continue
            if rec.get("agent_session_id") == sid:
                found = sorted(rec)
                try:
                    with open(os.path.join(state, "pending", p)) as f:
                        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = False
                except BlockingIOError:
                    locked = True
        note(f"found={found} locked={locked}")
        append("ZZAGENT 續寫一句")
    elif mode == "append-on-term":
        import signal
        seen = []
        signal.signal(signal.SIGTERM, lambda *a: seen.append(1))
        note(f"pid={os.getpid()}")         # #372: the trap is in place before saying so
        while not seen:                    # a turn that only ends when it is asked to
            time.sleep(0.05)
        time.sleep(0.5)                    # finishing that turn is not instant
        append("ZZAGENT 收尾一句")
    else:
        append("ZZAGENT 續寫一句")
        if mode in ("append-sleep-ignore", "append-sleep", "append-sleep-ignore-term"):
            import signal
            if mode == "append-sleep-ignore":
                signal.signal(signal.SIGINT, signal.SIG_IGN)
            elif mode == "append-sleep-ignore-term":
                signal.signal(signal.SIGTERM, signal.SIG_IGN)   # an agent that will not leave
        note(f"pid={os.getpid()}")         # #372: the pid means "ready to be signalled"
        if mode in ("append-sleep-ignore", "append-sleep", "append-sleep-ignore-term"):
            time.sleep(float(os.environ.get("SCRIPT_SLEEP", "120")))
""")


@pytest.fixture
def claude_env(tmp_path, monkeypatch):
    """Real claude adapter over an isolated AGORA_CLAUDE_HOME + fixture jsonl."""
    home = tmp_path / "chome"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("AGORA_CLAUDE_HOME", str(home))
    monkeypatch.setattr(cli, "load_agent", lambda name: C.ADAPTER)
    script = tmp_path / "agent_entry.sh"
    agent = tmp_path / "agent.py"
    agent.write_text(AGENT_SCRIPT)
    script.write_text(f"#!/bin/sh\nexec {sys.executable} {agent} \"$@\"\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("AGORA_CLAUDE_CMD", str(script))
    fake_home = tmp_path / "fake-home"
    fake_home.mkdir()
    monkeypatch.setenv("FAKE_HOME", str(fake_home))
    return {"home": home, "marker": fake_home / "marker.log"}


def lay_fixture(home: Path, workdir: Path, sid: str = CL_SID) -> Path:
    subdir = home / ".claude" / "projects" / C.encode_project_dir(workdir)
    subdir.mkdir(parents=True, exist_ok=True)
    shutil.copy(CL_FIX / "cl-basic.jsonl", subdir / f"{sid}.jsonl")
    return subdir / f"{sid}.jsonl"


# #372: a subprocess agent on a loaded machine may take a while to come up. This is a
# failure cap for a wedged run, not a timing window: the wait below is a condition poll,
# so a busy machine just polls a little longer instead of failing at a fixed 60s.
AGENT_START_LIMIT = 180.0


def wait_marker(marker: Path, timeout: float = AGENT_START_LIMIT) -> str:
    """Wait until the agent has said `pid=...`, i.e. until it is ready to be signalled.

    AGENT_SCRIPT writes that line only after its signal traps are installed, so the
    caller may signal the moment this returns (#372: no window between "started" and
    "ignores SIGTERM").
    """
    end = time.monotonic() + timeout
    while True:
        if marker.exists():
            text = marker.read_text()
            if "pid=" in text:
                return text
        if time.monotonic() >= end:
            break
        time.sleep(0.05)
    raise TimeoutError(f"agent did not start within {timeout:.0f}s: {marker}")


def wait_gone(pid: int, timeout: float = 30.0) -> None:
    """Wait until the pid is really dead (it may still hold the pending lock)."""
    end = time.time() + timeout
    while time.time() < end:
        try:
            os.kill(pid, 0)
        except OSError:
            return
        time.sleep(0.2)
    pytest.fail(f"agent {pid} did not exit")


def cli_child(*argv: str, extra_env: dict | None = None):
    env = {**os.environ, **(extra_env or {})}
    return subprocess.Popen([sys.executable, "-m", "agora.cli", *argv],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, env=env, start_new_session=True)


# --- U-HDR-08 -------------------------------------------------------------------

def test_import_source_fields(env, capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "load_agent", lambda name: C.ADAPTER)
    home = tmp_path / "chome"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("AGORA_CLAUDE_HOME", str(home))
    subdir = home / ".claude" / "projects" / "-tmp-my-proj-v2"
    subdir.mkdir(parents=True)
    shutil.copy(CL_FIX / "cl-basic.jsonl", subdir / f"{CL_SID}.jsonl")
    code, out, _ = run(capsys, "import", "session", "--external-session-id", CL_SID, "--agent", "claude")
    assert code == 0
    hdr = store.Index(paths()).header(out.split(":")[1])
    assert h.agora_of(hdr)["header"] == 2
    assert h.agora_of(hdr)["source"]["dir"] == "/tmp/my-proj.v2"
    assert h.agora_of(hdr)["source"]["host"]
    assert h.agora_of(hdr)["source"]["agent_version"] == "2.1.286"
    assert h.agora_of(hdr)["source"]["created_at"] == "2026-10-02T01:00:00.000Z"
    assert h.agora_of(hdr)["created_at"] != h.agora_of(hdr)["source"]["created_at"]


# --- U-IMP -----------------------------------------------------------------------

def test_reimport_only_merged_child_branches(env, capsys):  # U-IMP-08b
    _, a, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    _, m, _ = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    env.sessions["ses_a"].append("來源端又改了")
    _, c, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert c != a
    from agora import header as h
    assert h.agora_of(store.Index(paths()).header(c.split(":")[1]))["parents"][0]["id"] == a


def test_reimport_with_ref_only_updates_in_place(env, capsys):  # C8
    _, a, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    env.sessions["ses_c"] = ["參照別人的內容"]
    _, c, _ = run(capsys, "import", "session", "--external-session-id", "ses_c",
                   "--agent", "opencode", "--header", f"refs={a}")
    env.sessions["ses_a"].append("來源端又改了")
    _, a2, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert a2 == a


def test_import_same_source_from_cold_cache(env, capsys, tmp_path, monkeypatch):  # U-IMP-09
    _, first, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    other = tmp_path / "m2"
    monkeypatch.setenv("AGORA_CONFIG", str(other / "config"))
    monkeypatch.setenv("AGORA_CACHE_DIR", str(other / "cache"))
    monkeypatch.setenv("AGORA_STATE_DIR", str(other / "state"))
    # #824: an import asks Drive nothing before it writes (A-3), so a cold cache is filled by a sync first
    # (any read command does one); without it the second import cannot see the first (README, design Q-8).
    store.sync(paths(), kick=False)
    _, second, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert second == first


def test_search_same_source_shows_newest_with_warning(env, capsys):  # U-IMP-10, C10
    from agora import header as h
    base = {"type": "Session", "title": "重複來源", "refs": [], "case": None, "tags": [],
            "agora": {"header": 2, "created_at": "2026-10-01T00:00:00Z", "relation": "import",
                      "parents": [],
                      "source": {"agent": "opencode", "session_id": "ses_dup",
                                 "created_at": "2026-10-01T00:00:00Z"}}}
    old = dict(base, id=f"agora:{h.new_ulid()}")
    old["agora"] = dict(base["agora"], updated_at="2026-10-02T00:00:00Z")
    new = dict(base, id=f"agora:{h.new_ulid()}")
    new["agora"] = dict(base["agora"], updated_at="2026-10-03T00:00:00Z")
    body = "## user\n重複來源表格\n"
    for hdr in (old, new):
        store.stage(paths(), hdr, body, b'{"x": 1}')
        store.upload_batch(store.Drive(paths()), paths())
    store.sync(paths())
    code, found, err = run(capsys, "search", "session", "--filter", "text~=重複來源", "--no-sync")
    assert code == 0
    assert found.split()[0] == new["id"]
    assert "同一個來源" in err


def test_the_same_source_warning_is_said_once_and_never_over_a_rescue(env, capsys):  # T7 F2
    """Two machines importing one session is worth a line - once, not once per pair.
    A session rescued out of another is not (they are the same work, parents point
    back), and a pair whose other half is cloud-missing only repeats「雲端沒有」."""
    from agora import header as h
    from agora import store as st

    def make(sid: str, title: str, when: str, parents: list | None = None) -> dict:
        return {"type": "Session", "title": title, "refs": [], "case": None, "tags": [],
                "id": f"agora:{h.new_ulid()}",
                "agora": {"header": 2, "created_at": "2026-10-01T00:00:00Z",
                          "updated_at": when, "relation": "import", "parents": parents or [],
                          "source": {"agent": "opencode", "session_id": sid,
                                     "created_at": "2026-10-01T00:00:00Z"}}}

    def put(hdr: dict) -> dict:
        st.stage(paths(), hdr, f"## user\n{hdr['title']}的內容\n", b'{"x": 1}')
        st.upload_batch(st.Drive(paths()), paths())
        return hdr

    def lines(title: str) -> str:
        st.sync(paths())
        _, _, err = run(capsys, "search", "session", "--filter", f"text~={title}的內容", "--no-sync")
        return err

    # one source imported three times: one line, not a line per pair
    for n in (2, 3, 4):
        put(make("ses_dup", "三重複", f"2026-10-0{n}T00:00:00Z"))
    assert lines("三重複").count("同一個來源") == 1

    # Y rescued out of X: same source, parents point back, and nothing new to say
    x = put(make("ses_rescue", "四救援", "2026-10-02T00:00:00Z"))
    put(make("ses_rescue", "四救援", "2026-10-03T00:00:00Z", parents=[{"id": x["id"]}]))
    assert "同一個來源" not in lines("四救援")

    # the older half is cloud-missing: that is already said by its own row, not news
    import os
    from pathlib import Path
    lost = put(make("ses_lost", "五雲端沒有", "2026-10-02T00:00:00Z"))
    put(make("ses_lost", "五雲端沒有", "2026-10-03T00:00:00Z"))
    shutil.rmtree(Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions"
                  / lost["id"].split(":", 1)[1])
    assert "同一個來源" not in lines("五雲端沒有")

# --- U-MRG ------------------------------------------------------------------------

def test_merge_of_merge(env, capsys):  # U-MRG-02b, N5
    from agora import header as h
    _, a, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    env.sessions["ses_c"] = ["第三份", "好"]
    _, c, _ = run(capsys, "import", "session", "--external-session-id", "ses_c", "--agent", "opencode")
    _, m, _ = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    _, n, _ = run(capsys, "merge", "session", m, c, "--agent", "opencode")
    parents = h.agora_of(store.Index(paths()).header(n.split(":")[1]))["parents"]
    assert [p["id"] for p in parents] == [m, c]
    assert all(p["raw_md5"] for p in parents)            # a merge's raw is its sections.json (design v7)


def test_merge_missing_id_fails_clean(env, capsys, tmp_path):  # U-MRG-03
    _, a, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    before = remote_sessions(tmp_path)
    code, _, err = run(capsys, "merge", "session", a, "agora:01K6NADA0000000000000000", "--agent", "opencode")
    assert code != 0 and "找不到" in err
    assert remote_sessions(tmp_path) == before
    assert store.outbox_count(paths()) == 0


# --- U-CON (in-process) -------------------------------------------------------------

def test_dir_defaults_and_relative_resolution(env, capsys, tmp_path, monkeypatch):  # U-CON-06, H1
    work = tmp_path / "proj"
    work.mkdir()
    env.dir = str(work)
    _, parent, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    run(capsys, "continue", "session", parent, "--agent", "opencode")
    assert env.launched[-1].cwd == str(work)  # source.dir exists: use it
    env.dir = "/nonexistent-agora-xyz"
    _, parent2, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    monkeypatch.chdir(tmp_path)
    run(capsys, "continue", "session", parent2, "--agent", "opencode", "--dir", "proj")
    assert env.launched[-1].cwd == str(work.resolve())  # C5: relative -> absolute


def test_continue_from_merge_has_null_parent_md5(env, capsys):  # U-CON-18, N5
    _, a, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    _, m, _ = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    _, child, _ = run(capsys, "continue", "session", m, "--agent", "opencode", "--dir", "/tmp")
    assert child == m                                         # written back in place (design 5.4)
    hdr = store.Index(paths()).header(m.split(":")[1])
    from agora import header as h
    assert [p["id"] for p in h.agora_of(hdr)["parents"]] == [a, b]


def test_continue_source_is_the_new_session(env, capsys, tmp_path):  # U-CON-19, N6
    work = tmp_path / "proj"
    work.mkdir()
    env.dir = str(work)  # a truthful adapter reports its own directory
    _, parent, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    _, child, _ = run(capsys, "continue", "session", parent, "--agent", "opencode", "--dir", str(work))
    hdr = store.Index(paths()).header(child.split(":")[1])
    from agora import header as h
    assert h.agora_of(hdr)["source"]["session_id"] == env.launched[-1].agent_session_id
    assert h.agora_of(hdr)["source"]["dir"] == str(work)


def test_continue_uses_the_local_raw_and_puts_drive_s_right(env, capsys, tmp_path):
    """Since the local mirror keeps the whole session (local-first-writes 2.1), a
    continue no longer has to fetch it - and a damaged copy on Drive is repaired by the
    upload instead of stopping the work."""
    _, parent, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    ulid = parent.split(":")[1]
    segments = list((tmp_path / "remote" / "agora" / "sessions" / ulid).glob("seg-*.part"))
    assert len(segments) == 1
    segments[0].write_bytes(b"tampered")

    code, _, _ = run(capsys, "continue", "session", parent, "--agent", "opencode", "--dir", "/tmp")
    assert code == 0
    hdr = store.Index(paths()).header(ulid)
    on_drive = tmp_path / "remote" / "agora" / "sessions" / ulid
    # Drive ends up with every segment this session's header names, each with the md5 the
    # manifest gives. The damaged one belonged to the version it replaced: under the new
    # cleanup rule (design B.5.5) it is not deleted until its grace period is over.
    for seg in hdr["agora"]["raw"]["segments"]:
        assert store.md5_file(on_drive / seg["file"]) == seg["md5"]


def test_continue_fetches_a_raw_it_does_not_have_and_refuses_a_mismatch(env, capsys, tmp_path):
    """U-CON-14, L2/S1: still true when the raw really is missing here - then it has to
    come off Drive, and a copy that does not match the header stops the command."""
    _, parent, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    ulid = parent.split(":")[1]
    hdr = store.Index(paths()).header(ulid)
    (paths().mirror / ulid / store.raw_name(hdr["agora"]["raw"])).unlink()      # not here any more
    segments = list((tmp_path / "remote" / "agora" / "sessions" / ulid).glob("seg-*.part"))
    segments[0].write_bytes(b"tampered")

    code, _, _ = run(capsys, "continue", "session", parent, "--agent", "opencode", "--dir", "/tmp")
    assert code != 0


def test_finalize_upload_failure_keeps_outbox_clears_pending(env, capsys, monkeypatch):  # U-CON-13
    _, a, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    _, m, _ = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    run(capsys, "search", "session", "--filter", "text~=CSV")   # sync first, so only the finalize upload fails
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copyto")
    code, out, _ = run(capsys, "continue", "session", m, "--agent", "opencode", "--dir", "/tmp")
    assert code == cli.EXIT_IN_OUTBOX
    assert out.startswith("agora:")
    assert store.outbox_count(paths()) == 1
    assert not list(paths().pending.glob("*.json"))


# --- U-CON (real subprocesses) -------------------------------------------------------

def test_pending_visible_and_locked_at_agent_start(env, capsys, tmp_path, claude_env, monkeypatch):  # U-CON-08
    work = tmp_path / "proj"
    work.mkdir()
    lay_fixture(claude_env["home"], work)
    monkeypatch.setenv("SCRIPT_MODE", "check-pending")
    monkeypatch.setenv("SCRIPT_MARKER", str(claude_env["marker"]))
    _, parent, _ = run(capsys, "import", "session", "--external-session-id", CL_SID, "--agent", "claude")
    code, child, _ = run(capsys, "continue", "session", parent, "--agent", "claude", "--dir", str(work))
    assert code == 0 and child.startswith("agora:")
    marker = claude_env["marker"].read_text()
    assert "locked=True" in marker
    for key in ("agora_id", "agent", "agent_session_id", "dir", "parent"):
        assert key in marker


def test_fault_before_finalize_recovers(env, capsys, tmp_path, claude_env, monkeypatch):  # U-CON-10
    work = tmp_path / "proj"
    work.mkdir()
    lay_fixture(claude_env["home"], work)
    _, parent, _ = run(capsys, "import", "session", "--external-session-id", CL_SID, "--agent", "claude")
    monkeypatch.setenv("SCRIPT_MODE", "append")
    proc = cli_child("continue", "session", parent, "--agent", "claude", "--dir", str(work),
                     extra_env={"AGORA_TEST_FAULT": "before-finalize"})
    assert proc.wait(timeout=120) == 137
    assert len(list(paths().pending.glob("*.json"))) == 1
    code, _, err = run(capsys, "show", "session", parent)
    assert code == 0 and "補存" in err
    assert not list(paths().pending.glob("*.json"))
    hdr = store.Index(paths()).header(parent.split(":")[1])
    assert hdr["agora"]["source"]["session_id"] != CL_SID       # recovered into the same session
    assert hdr["agora"]["previous_sources"] == [f"claude:{CL_SID}"]


def test_sigint_kills_agent_not_agora(env, capsys, tmp_path, claude_env, monkeypatch):  # U-CON-11
    work = tmp_path / "proj"
    work.mkdir()
    lay_fixture(claude_env["home"], work)
    _, parent, _ = run(capsys, "import", "session", "--external-session-id", CL_SID, "--agent", "claude")
    monkeypatch.setenv("SCRIPT_MODE", "append-sleep-ignore")
    monkeypatch.setenv("SCRIPT_MARKER", str(claude_env["marker"]))
    proc = cli_child("continue", "session", parent, "--agent", "claude", "--dir", str(work))
    pid = int(wait_marker(claude_env["marker"]).split("pid=")[1].split()[0])
    time.sleep(1)
    os.killpg(proc.pid, signal.SIGINT)
    time.sleep(2)
    assert proc.poll() is None  # agora ignored it
    os.kill(pid, signal.SIGTERM)  # let the agent finish
    out, _ = proc.communicate(timeout=120)
    assert proc.returncode == 0 and out.strip().split()[0].startswith("agora:")


def test_agent_dies_fast_on_sigint(env, capsys, tmp_path, claude_env, monkeypatch):  # U-CON-11b, N1
    work = tmp_path / "proj"
    work.mkdir()
    lay_fixture(claude_env["home"], work)
    _, parent, _ = run(capsys, "import", "session", "--external-session-id", CL_SID, "--agent", "claude")
    monkeypatch.setenv("SCRIPT_MODE", "append-sleep")
    monkeypatch.setenv("SCRIPT_MARKER", str(claude_env["marker"]))
    proc = cli_child("continue", "session", parent, "--agent", "claude", "--dir", str(work))
    pid = int(wait_marker(claude_env["marker"]).split("pid=")[1].split()[0])
    time.sleep(1)
    os.killpg(proc.pid, signal.SIGINT)
    end = time.time() + 15
    while time.time() < end:
        try:
            os.kill(pid, 0)
        except OSError:
            break
        time.sleep(0.5)
    else:
        pytest.fail("agent did not die on SIGINT")
    out, _ = proc.communicate(timeout=120)
    assert proc.returncode == 0 and out.strip().split()[0].startswith("agora:")


def test_killed_agora_does_not_finish_early(env, capsys, tmp_path, claude_env, monkeypatch):  # U-CON-16, C1
    work = tmp_path / "proj"
    work.mkdir()
    lay_fixture(claude_env["home"], work)
    _, parent, _ = run(capsys, "import", "session", "--external-session-id", CL_SID, "--agent", "claude")
    monkeypatch.setenv("SCRIPT_MODE", "append-sleep-ignore-term")   # the orphan reaper (#229) TERMs it when agora is killed
    monkeypatch.setenv("AGORA_ORPHAN_GRACE", "120")                  # ... and may not KILL it before the test does
    monkeypatch.setenv("SCRIPT_MARKER", str(claude_env["marker"]))
    proc = cli_child("continue", "session", parent, "--agent", "claude", "--dir", str(work))
    pid = int(wait_marker(claude_env["marker"]).split("pid=")[1].split()[0])
    proc.kill()  # agora dies, the agent lives on
    assert proc.wait(timeout=60) == -9
    code, _, _ = run(capsys, "show", "session", parent)
    assert code == 0
    assert len(list(paths().pending.glob("*.json"))) == 1  # still protected
    source = lambda: store.Index(paths()).header(parent.split(":")[1])["agora"]["source"]["session_id"]
    assert source() == CL_SID                               # not finished yet
    os.kill(pid, signal.SIGKILL)
    wait_gone(pid)          # the lock frees only once the agent is really gone
    run(capsys, "show", "session", parent)
    assert source() != CL_SID
    assert not list(paths().pending.glob("*.json"))


def test_concurrent_recovery_makes_one_session(env, capsys, tmp_path, claude_env):  # U-CON-17, C3
    work = tmp_path / "proj"
    work.mkdir()
    lay_fixture(claude_env["home"], work)
    _, parent, _ = run(capsys, "import", "session", "--external-session-id", CL_SID, "--agent", "claude")
    record = {"agora_id": f"agora:{h.new_ulid()}", "agent": "claude",
              "agent_session_id": CL_SID, "dir": str(work), "before_count": 0,
              "parent": {"id": parent, "raw_md5": None}, "started_at": "2026-10-02T00:00:00Z"}
    _, lock = cli._write_pending(paths(), record)
    lock.close()  # expired: nobody holds it
    procs = [cli_child("show", "session", parent), cli_child("show", "session", parent)]
    for proc in procs:
        assert proc.wait(timeout=120) == 0
    # One session, not two (C3), and *not* under the id in the record: that session
    # was never here, so the work becomes a session of its own pointing at the parent
    # (F4) instead of inventing agora:<a random ULID> on Drive.
    made = [u for u in remote_sessions(tmp_path) if u != parent.split(":")[1]]
    assert len(made) == 1
    hdr = store.Index(paths()).header(made[0])
    assert [p["id"] for p in hdr["agora"]["parents"]] == [parent]
    assert not list(paths().pending.glob("*.json"))


# --- #107 the interactive gentle stop -------------------------------------------------

def _ready(capsys, tmp_path, claude_env):
    """A claude session imported, with its fixture laid out; (agora id, workdir)."""
    work = tmp_path / "proj"
    work.mkdir()
    lay_fixture(claude_env["home"], work)
    _, parent, err = run(capsys, "import", "session", "--external-session-id", CL_SID,
                         "--agent", "claude")
    assert parent.startswith("agora:"), err
    return parent, work


def _running(capsys, tmp_path, claude_env, monkeypatch, mode="append-sleep",
             args=(), **extra):
    """An interactive continue in a subprocess, its fake agent up and holding a turn."""
    parent, work = _ready(capsys, tmp_path, claude_env)
    monkeypatch.setenv("SCRIPT_MODE", mode)
    monkeypatch.setenv("SCRIPT_MARKER", str(claude_env["marker"]))
    proc = cli_child("continue", "session", parent, "--agent", "claude", "--dir", str(work),
                     *args, extra_env=extra or None)
    pid = int(wait_marker(claude_env["marker"]).split("pid=")[1].split()[0])
    return parent, work, proc, pid


def test_interactive_sigterm_writes_back_and_exits_0(env, capsys, tmp_path, claude_env,
                                                      monkeypatch):
    """#107 A: a plain (not --headless) continue is stopped gently, like the headless one.

    SIGTERM forwards to the agent, the last conversation is written back, the lock is
    released and agora leaves 0 - instead of dying on the default action with the
    agent left to the reaper and the turn not on Drive.
    """
    parent, _, proc, pid = _running(capsys, tmp_path, claude_env, monkeypatch)
    started = time.monotonic()
    proc.send_signal(signal.SIGTERM)
    out, err = proc.communicate(timeout=120)
    assert proc.returncode == 0, err
    # The agent sleeps 120s here: ending now (not when its sleep runs out) is the
    # signal having reached it.
    assert time.monotonic() - started < 60
    wait_gone(pid)
    assert not list(paths().pending.glob("*.json"))
    code, shown, err = run(capsys, "show", "session", parent)
    assert code == 0, err
    assert "ZZAGENT 續寫一句" in shown          # what the agent said before the signal
    assert out.strip().startswith("agora:")     # the interactive id still goes to stdout


def test_interactive_sigterm_before_the_agent_starts_is_forwarded(env, capsys, tmp_path,
                                                                  claude_env, monkeypatch):
    """#107 L3: the handler is installed before Popen returns, for the interactive one too.

    The probe fires SIGTERM in exactly that window (as the headless L3 test does): the
    signal has no child yet, so it is remembered and sent to the fresh agent, and the
    run still ends 0 with nothing left pending.
    """
    parent, work = _ready(capsys, tmp_path, claude_env)
    monkeypatch.setenv("SCRIPT_MODE", "append-sleep")
    monkeypatch.setenv("SCRIPT_SLEEP", "5")     # a missed forward ends the test in 5s, not 120
    real_popen = subprocess.Popen
    sent = {"done": False}

    class EarlyTermPopen:
        def __init__(self, *args, **kwargs):
            handler = signal.getsignal(signal.SIGTERM)
            if not sent["done"] and getattr(handler, "__name__", "") == "_forward_term":
                sent["done"] = True
                os.kill(os.getpid(), signal.SIGTERM)  # the race window: proc is None
            self._proc = real_popen(*args, **kwargs)

        def __enter__(self):
            self._proc.__enter__()
            return self._proc

        def __exit__(self, *exc):
            return self._proc.__exit__(*exc)

        def __getattr__(self, name):
            return getattr(self._proc, name)

    monkeypatch.setattr(cli.subprocess, "Popen", EarlyTermPopen)
    code = cli.main(["continue", "session", parent, "--agent", "claude",
                     "--dir", str(work), "--sync-period", "0.005"])

    assert sent["done"], "the probe never hit the window; it proved nothing"
    assert code == 0, capsys.readouterr().err
    assert not list(paths().pending.glob("*.json"))


@pytest.mark.parametrize("sync", [None, "0"], ids=["sync-period-default", "sync-period-0"])
def test_an_interactive_agent_that_ignores_term_is_killed_at_the_limit(
    env, capsys, tmp_path, claude_env, monkeypatch, sync
):
    """#107 A, the limit: the wait cannot be forever - after `AGORA_ORPHAN_GRACE` it goes.

    The agent ignores SIGTERM; agora waits the grace (the reaper's own number, shortened
    here), takes the agent down, still writes the turn back and leaves 0. Without a limit
    this hangs, and the test is red by `communicate(timeout=...)` - never a hang. Both
    waits are covered: the periodic one and the `--sync-period 0` plain one.
    """
    extra = ("--sync-period", sync) if sync else ()
    parent, _, proc, pid = _running(capsys, tmp_path, claude_env, monkeypatch,
                                     mode="append-sleep-ignore-term", args=extra,
                                     AGORA_ORPHAN_GRACE="0.3")
    started = time.monotonic()
    proc.send_signal(signal.SIGTERM)
    try:
        out, err = proc.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            out, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            # The agent outlived agora and still holds the pipes: that is the whole
            # point of this test failing.
            err = "<the agent outlived agora and still holds the pipes>"
        pytest.fail("agora kept waiting for an agent that ignores SIGTERM: "
                    f"rc={proc.returncode} stderr={err!r}")
    elapsed = time.monotonic() - started
    assert proc.returncode == 0, err
    assert elapsed < 60, f"the limit did not fire: {elapsed:.1f}s"
    wait_gone(pid)
    assert not list(paths().pending.glob("*.json"))
    code, shown, err = run(capsys, "show", "session", parent)
    assert code == 0, err
    assert "ZZAGENT 續寫一句" in shown


def test_an_interactive_close_lets_the_agent_finish_its_answer(env, capsys, tmp_path,
                                                               claude_env, monkeypatch):
    """#107: the grace is the agent's to use - it may finish the turn it was in.

    The agent only writes its last turn when it is asked to stop; a limit of 0 (kill
    at once) would lose exactly that, and is what this pins.
    """
    parent, _, proc, pid = _running(capsys, tmp_path, claude_env, monkeypatch,
                                     mode="append-on-term", AGORA_ORPHAN_GRACE="2")
    proc.send_signal(signal.SIGTERM)
    out, err = proc.communicate(timeout=120)
    assert proc.returncode == 0, err
    wait_gone(pid)
    code, shown, err = run(capsys, "show", "session", parent)
    assert code == 0, err
    assert "ZZAGENT 收尾一句" in shown


def test_the_pending_lock_is_still_held_while_the_last_write_back_runs(
    env, capsys, tmp_path, claude_env, monkeypatch
):
    """#107 (C1 unchanged): the record and its lock are released after the write-back.

    Release them before it and a second continue may start writing the same jsonl -
    the one thing the inherited lock is there to prevent.
    """
    parent, work = _ready(capsys, tmp_path, claude_env)
    monkeypatch.setenv("SCRIPT_MODE", "append")
    ulid = parent.split(":")[1]
    real_final = cli._final_write
    seen = {}

    def probe(run, agent):
        seen["pending"] = run.pending.exists()
        seen["locked"] = store.continuing(paths(), ulid)
        return real_final(run, agent)

    monkeypatch.setattr(cli, "_final_write", probe)
    code = cli.main(["continue", "session", parent, "--agent", "claude",
                     "--dir", str(work)])
    assert code == 0
    assert seen == {"pending": True, "locked": True}
    assert not list(paths().pending.glob("*.json"))


def test_a_clean_interactive_close_reopens_with_the_same_claude_id(
    env, capsys, tmp_path, claude_env, monkeypatch
):
    """#107: the gentle stop leaves a file the next continue can keep using.

    A clean close writes the whole jsonl back, so the very next continue re-plans the
    same Claude session id and stays quiet about it (the 「無法原樣沿用」 line is the
    sign of a file that stopped half a line in).
    """
    parent, work, proc, pid = _running(capsys, tmp_path, claude_env, monkeypatch)
    started = time.monotonic()
    proc.send_signal(signal.SIGTERM)
    out, err = proc.communicate(timeout=120)
    assert proc.returncode == 0, err
    assert time.monotonic() - started < 60
    wait_gone(pid)

    monkeypatch.setenv("SCRIPT_MODE", "append")   # this reopen ends by itself
    code, reopened, err = run(capsys, "continue", "session", parent, "--agent", "claude",
                              "--dir", str(work))
    assert code == 0, err
    assert reopened == parent
    assert "無法原樣沿用" not in err


def test_the_lock_is_free_as_soon_as_agora_exits(env, capsys, tmp_path, claude_env,
                                                 monkeypatch):
    """#107: the lock is released with the write-back, not at the reaper's grace.

    `store.continuing()` right after agora left is False: the reopen that follows does
    not hit exit 4 while it waits for an agent to die.
    """
    parent, _, proc, pid = _running(capsys, tmp_path, claude_env, monkeypatch)
    assert store.continuing(paths(), parent.split(":")[1]) is True   # while it runs
    started = time.monotonic()
    proc.send_signal(signal.SIGTERM)
    out, err = proc.communicate(timeout=120)
    assert proc.returncode == 0, err
    assert time.monotonic() - started < 60
    wait_gone(pid)
    assert store.continuing(paths(), parent.split(":")[1]) is False


def test_a_hangup_with_a_dead_terminal_still_writes_back(env, capsys, tmp_path, claude_env,
                                                          monkeypatch):
    """#107 §5 + M1: a SIGHUP with the pty already closed is still a gentle stop.

    Both streams are the same terminal, as in a real interactive run: the pty's master
    is closed before the signal, so every further write to stdout *and* stderr is EIO -
    which must not be what stops the write-back, and must not turn the exit code into
    the interpreter's 120 either (the id on stdout is the answer of this run).
    """
    parent, work = _ready(capsys, tmp_path, claude_env)
    monkeypatch.setenv("SCRIPT_MODE", "append-sleep")
    monkeypatch.setenv("SCRIPT_MARKER", str(claude_env["marker"]))
    master, slave = pty.openpty()
    proc = subprocess.Popen(
        [sys.executable, "-m", "agora.cli", "continue", "session", parent,
         "--agent", "claude", "--dir", str(work)],
        stdout=slave, stderr=slave, text=True,
        env=dict(os.environ), start_new_session=True)
    os.close(slave)                       # the child has its own copy
    closed = False
    try:
        pid = int(wait_marker(claude_env["marker"]).split("pid=")[1].split()[0])
        os.close(master)                 # the terminal is gone: stdout/stderr writes raise EIO
        closed = True
        proc.send_signal(signal.SIGHUP)
        proc.communicate(timeout=120)
        assert proc.returncode == 0, proc.returncode
        wait_gone(pid)
        assert not list(paths().pending.glob("*.json"))
        code, shown, err = run(capsys, "show", "session", parent)
        assert code == 0, err
        assert "ZZAGENT 續寫一句" in shown
    finally:
        if not closed:
            os.close(master)
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=60)


class _DeadTerminal:
    """A stderr whose terminal was hung up: the next write raises EIO, as a pty does."""

    def __init__(self) -> None:
        self.dead = False
        self.kept: list[str] = []

    def write(self, text: str) -> None:
        if self.dead:
            raise OSError(5, "Input/output error")
        self.kept.append(text)

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False


def test_a_dead_terminal_does_not_stop_the_write_back(env, capsys, tmp_path, claude_env,
                                                      monkeypatch):
    """#107 §5: the line said just before the last write-back may not be the last thing.

    The agent ends while a round is still writing, so agora says 「正在寫回…」 first -
    the one stderr write that used to sit between the signal and the write-back. With
    the terminal hung up that write raises EIO; the write-back and the unlock still
    have to happen.
    """
    parent, work = _ready(capsys, tmp_path, claude_env)
    monkeypatch.setenv("SCRIPT_MODE", "append")
    dead = _DeadTerminal()
    real_err = sys.stderr
    monkeypatch.setattr(sys, "stderr", dead)

    def ends_during_the_round(proc, run, agent, interval, stop=None):
        assert proc.wait(timeout=120) == 0
        dead.dead = True        # the pty goes away right as the round ends
        return True

    monkeypatch.setattr(cli, "_wait_agent", ends_during_the_round)
    code = cli.main(["continue", "session", parent, "--agent", "claude",
                     "--dir", str(work)])
    monkeypatch.setattr(sys, "stderr", real_err)

    assert code == 0
    assert not list(paths().pending.glob("*.json"))
    code, shown, err = run(capsys, "show", "session", parent)
    assert code == 0, err
    assert "ZZAGENT 續寫一句" in shown


def test_a_dead_terminal_does_not_take_the_id_with_it(env, capsys, tmp_path, claude_env,
                                                       monkeypatch):
    """#107 M1: the other closing-path print - `print(target)` - on a dead stdout too.

    A fork whose final round found nothing new prints the id it lives under; that line
    is on the same path as `_emit()` and may not raise EIO out of the run (it would leave
    the interpreter's 120 as the exit code after the write-back and the unlock).
    """
    parent, work = _ready(capsys, tmp_path, claude_env)
    monkeypatch.setenv("SCRIPT_MODE", "append")
    dead = _DeadTerminal()
    dead.dead = True                        # the terminal is gone before the id is printed
    monkeypatch.setattr(sys, "stdout", dead)
    # The final round found nothing new, which is the branch that prints `target` itself.
    monkeypatch.setattr(cli, "_final_write", lambda run, agent: (None, parent, None))

    code = cli.main(["continue", "session", parent, "--agent", "claude", "--dir", str(work),
                     "--fork"])

    assert code == 0
    assert not list(paths().pending.glob("*.json"))


def test_a_zero_grace_is_a_stop_deadline_not_a_zero_second_poll(env, monkeypatch):
    """#107 H1: `AGORA_ORPHAN_GRACE=0` means "KILL at once", not "spin for the run".

    The no-signal period and the stop deadline are two numbers: 0 is allowed for the
    deadline (the agent already got its TERM) but a 0-second period is not a period -
    every wait was `wait(timeout=0)` and returned `TimeoutExpired` at once, so the whole
    run spun (1.4M calls / CPU 2.0 s in 2 s, measured in the review).
    """
    monkeypatch.setenv("AGORA_ORPHAN_GRACE", "0")
    stop = cli._GentleStop()
    assert stop.remaining() is None                   # nothing was forwarded yet
    assert cli._wait_limit(None, stop) >= cli.NO_SIGNAL_POLL_FLOOR
    assert cli._wait_limit(None, None) >= cli.NO_SIGNAL_POLL_FLOOR
    assert cli._wait_limit(0.25, stop) == 0.25        # a shorter period is still honoured

    calls = []
    ends = time.monotonic() + 0.3

    class SlowAgent:
        returncode = None

        def wait(self, timeout=None):
            calls.append(timeout)
            time.sleep(min(timeout or 0.0, 0.05))      # a real wait sleeps its timeout
            if time.monotonic() >= ends:
                self.returncode = 0
                return 0
            raise subprocess.TimeoutExpired("agent", timeout)

        def poll(self):
            return None

    cli._wait_until_gone(SlowAgent(), stop)

    assert all(c >= cli.NO_SIGNAL_POLL_FLOOR for c in calls), calls
    assert len(calls) < 30, f"{len(calls)} waits in 0.3 s: the wait is spinning (grace=0)"


def test_a_signal_that_finds_the_agent_gone_starts_no_stop_clock(env):
    """#107 M3: only a signal that really reached the agent starts the limit.

    The agent already ended (`poll()` not None): forwarding is a no-op, nothing was
    asked to stop, so no deadline may start - a deadline there would take down or wait
    on an agent that never got the signal, and the agent's own exit code is the truth.
    """
    stop = cli._GentleStop()

    class Gone:
        returncode = 0

        def poll(self):
            return 0

        def send_signal(self, sig):
            pytest.fail("a SIGTERM went to an agent that had already ended")

    assert cli._forward_stop(Gone(), stop) is False
    assert stop.deadline is None

    sent = []

    class Live:
        returncode = None

        def poll(self):
            return None

        def send_signal(self, sig):
            sent.append(sig)

    assert cli._forward_stop(Live(), stop) is True
    assert sent == [signal.SIGTERM]
    assert stop.deadline is not None


def test_only_a_hung_up_terminal_is_swallowed(env, monkeypatch):
    """#107 M2: `say`/`say_out` take EIO/EPIPE, and nothing else - a real error still shows.

    A temporary ENOSPC (or a non-blocking stream's BlockingIOError) is a failure the
    caller has to see; swallowing it would also silence the rest of the run for good.
    """
    class Full:
        def write(self, text):
            raise OSError(errno.ENOSPC, "No space left on device")

        def flush(self):
            pass

    full = Full()
    monkeypatch.setattr(sys, "stderr", full)
    with pytest.raises(OSError) as e:
        store.say("[agora] 一句")
    assert e.value.errno == errno.ENOSPC
    assert sys.stderr is full                  # not swapped for /dev/null

    dead = _DeadTerminal()
    dead.dead = True
    monkeypatch.setattr(sys, "stderr", dead)
    assert store.say("[agora] 一句") is False
    assert sys.stderr is not dead              # this one is gone: the rest stays quiet

    monkeypatch.setattr(sys, "stdout", dead)
    assert store.say_out("agora:01K6TEST0000000000000000") is False


def test_the_failure_line_is_not_lost_with_the_terminal(env, monkeypatch):
    """#107 M2: `agora-agent-failed` is a protocol line - a dead stderr may move it,
    never drop it without a trace (the exit code alone does not say which code it was).
    """
    p = paths()
    p.state.mkdir(parents=True, exist_ok=True)
    dead = _DeadTerminal()
    dead.dead = True
    monkeypatch.setattr(sys, "stderr", dead)

    cli._say_protocol(p, "agora-agent-failed rc=9")

    logged = (p.state / cli.CONTINUE_LOG).read_text(encoding="utf-8")
    assert "agora-agent-failed rc=9" in logged
    assert "stderr-lost" in logged


# --- U-SHW -----------------------------------------------------------------------------

def test_show_format_and_missing(env, capsys):  # U-SHW-01, U-SHW-02
    _, a, _ = run(capsys, "import", "session", "--external-session-id", "ses_a",
                   "--agent", "opencode", "--header", "title=規劃表格")
    code, out, _ = run(capsys, "show", "session", a)
    assert code == 0 and "規劃表格" in out and "type: Session" in out
    assert "把 CSV 轉成 Markdown 表格" in out
    code, _, err = run(capsys, "show", "session", "agora:01K6NADA0000000000000000")
    assert code != 0 and "找不到" in err


def test_show_raw_lazy_and_merge_message(env, capsys):  # U-SHW-03
    _, a, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    code, out, _ = run(capsys, "show", "session", a, "--raw")
    assert code == 0 and '"m": ["把 CSV 轉成 Markdown 表格"' in out
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    _, m, _ = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    code, out, _ = run(capsys, "show", "session", m, "--raw")
    assert code == 0 and len(json.loads(out)["sections"]) == 2   # a merge's raw is its sections.json


# --- U-SRC -------------------------------------------------------------------------------

def test_search_output_format(env, capsys):  # U-SRC-01, #90
    from datetime import datetime, timezone
    _, a, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    code, found, _ = run(capsys, "search", "session", "--filter", "text~=CSV", "--no-sync")
    assert code == 0
    parts = found.split()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    # the conversation date stays first (the list is sorted by it), then the last write
    assert parts[0] == a and parts[1] == f"2026-10-01（更新：{today}）" and parts[2] == "opencode"


def test_search_date_cell_without_an_update_stamp_or_on_the_same_day():
    """#90: an old header with no `agora.updated_at` keeps the old cell, and so does a
    session whose last write was on the conversation's own day."""
    same_day = {"agora": {"created_at": "2026-10-01T00:00:00Z", "updated_at": "2026-10-01T09:00:00Z"}}
    assert cli._updated_cell(same_day) == "2026-10-01"
    old = {"agora": {"created_at": "2026-10-01T00:00:00Z"}}
    assert cli._updated_cell(old) == "2026-10-01"


def test_search_special_keywords_no_crash(env, capsys):  # U-SRC-07
    _, _, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    for kw in ["C++", 'a"b', "AND", "NEAR", "*", "表格 OR"]:
        code, _, _ = run(capsys, "search", "session", "--filter", f"text~={kw}", "--no-sync")
        assert code == 0, kw


def test_search_keyword_starting_with_dash(env, capsys):
    _, _, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    code, _, _ = run(capsys, "search", "session", "--filter", "text~=-x", "--no-sync")
    assert code == 0


def test_search_all_aliases(env, capsys, tmp_path, monkeypatch):  # U-SRC-09
    monkeypatch.setattr(cli, "load_agent", lambda name: C.ADAPTER if name == "claude" else env)
    home = tmp_path / "chome"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setenv("AGORA_CLAUDE_HOME", str(home))
    subdir = home / ".claude" / "projects" / "-tmp-my-proj-v2"
    subdir.mkdir(parents=True)
    shutil.copy(CL_FIX / "cl-basic.jsonl", subdir / f"{CL_SID}.jsonl")
    _, op_id, _ = run(capsys, "import", "session", "--external-session-id", "ses_a",
                       "--agent", "opencode",
                       "--header", "title=規劃", "--header", "case=mybrain:aistorage",
                       "--header", "tags=[csv]", "--header", "refs=mybrain:pmo")
    _, claude_id, _ = run(capsys, "import", "session", "--external-session-id", CL_SID,
                          "--agent", "claude")
    for filt, want in [("agent=claude", {claude_id}),
                       ("agora.relation=import", {op_id, claude_id}),
                       ("case=mybrain:aistorage", {op_id}),
                       ("tags=csv", {op_id}),
                       ("refs=mybrain:pmo", {op_id}),
                       ("title=規劃", {op_id}),
                       ("agora.relation=merge", set())]:
        code, found, _ = run(capsys, "search", "session", "--filter", filt, "--no-sync")
        assert code == 0, filt
        assert {line.split()[0] for line in found.splitlines() if line.split()} == want, filt


def test_index_rebuild_after_delete(env, capsys, monkeypatch):  # U-SRC-10
    _, a, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    _, before, _ = run(capsys, "search", "session", "--filter", "text~=CSV", "--no-sync")
    (paths().cache / "index.sqlite").unlink()
    monkeypatch.setenv("AGORA_NOW", str(2000000000))  # past the sync throttle
    _, after, _ = run(capsys, "search", "session", "--filter", "text~=CSV")
    assert after == before and after.split()[0] == a


def test_search_ascii_matches_fullwidth(env, capsys):  # U-SRC-12, T2
    env.sessions["ses_u"] = ["ＵＩ介面表格測試"]
    _, _, _ = run(capsys, "import", "session", "--external-session-id", "ses_u", "--agent", "opencode")
    _, found, _ = run(capsys, "search", "session", "--filter", "text~=ui", "--no-sync")
    assert found


def test_merge_row_display(env, capsys):  # U-SRC-13, N6
    from datetime import datetime, timezone
    _, a, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    _, m, _ = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    _, found, _ = run(capsys, "search", "session", "--filter", "text~=CSV", "--no-sync")
    line = next(line for line in found.splitlines() if line.split()[0] == m)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    assert line.split()[1] == today and line.split()[2] == "merge"


if __name__ == "__main__":
    import sys as _sys
    _sys.exit(__import__("pytest").main([__file__, "-q"]))

