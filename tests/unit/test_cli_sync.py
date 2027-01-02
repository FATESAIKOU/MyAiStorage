"""Periodic write-back while `agora continue` runs (change continue-periodic-sync).

Two harnesses:

* an in-process fake (`SyncAgent`) whose "agent" is a plain `sleep`, with `collect`
  growing the conversation by itself - what lets a test decide exactly how many rounds
  happen and what each one sees;
* the real claude adapter over `fake_claude.py` in a subprocess, for the two things a
  fake cannot show: that nothing of agora's reaches the terminal the agent owns
  (fd 1/2), and that a hard kill leaves a recovery that lands in the same session.

The scripted fake's `wait-sync` watches `<state>/continue.log` for a complete line;
every round ends with exactly one such line, so the agent can be held open across a
write-back without any test-side timing.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import copy
import fcntl
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

from agora import cli, store
from agora import header as h
from agora.agents import claude as C
from agora.agents.base import Exported, Launch
from _round_seam import in_process_round_child, in_process_start_child

FAKE_RCLONE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"
FAKE_CLAUDE = Path(__file__).resolve().parent.parent / "fakes" / "fake_claude.py"
CL_FIX = Path(__file__).resolve().parent.parent / "fixtures" / "claude"
CL_SID = "11111111-2222-4333-8444-555555555555"
SECONDS = "0.005"          # 0.3 s, right at the top of the floor for tests


class SyncAgent:
    """A fake agent whose session grows once per `collect`, and whose process is a
    `sleep` of the test's choosing - so rounds are decided, not raced."""

    name = "opencode"

    def __init__(self):
        self.sessions: dict[str, list[str]] = {"ses_a": ["問題", "回答"]}
        self.launched: list[Launch] = []
        self.headless_calls: list[tuple[bool, int | None]] = []
        self.collects = 0
        self.speak_rounds = 99      # how many collects answer with new content
        self.sleep = 0.7            # how long the "agent" holds the terminal
        self.gate = None            # a path: the "agent" holds the terminal until it exists

    def _exported(self, sid):
        msgs = self.sessions[sid]
        return Exported(session_id=sid, raw=json.dumps({"id": sid, "m": msgs}, ensure_ascii=False).encode(),
                        dir="/tmp", title=msgs[0][:20], created_at="2026-10-01T00:00:00Z",
                        agent_version="9.9", message_count=len(msgs))

    def export(self, sid):
        return self._exported(sid)

    def turns(self, raw):
        msgs = json.loads(raw)["m"]
        return [("user" if i % 2 == 0 else "assistant", [m]) for i, m in enumerate(msgs)]

    def native(self, turns):
        return json.dumps({"id": "synth", "m": ["\n".join(lines) for _role, lines in turns]},
                          ensure_ascii=False).encode()

    def append_native(self, raw, turns):
        msgs = list(json.loads(raw)["m"])
        if len(msgs) % 2:
            msgs.append(cli.NO_REPLY)
        msgs += ["\n".join(lines) for _role, lines in turns]
        return json.dumps({"id": "appended", "m": msgs}, ensure_ascii=False).encode()

    def start_native(self, raw, workdir, *, headless=False, headless_port=None):
        # The headless shape (`continue --headless`, #66) is recorded, not started:
        # the CLI's own `Popen` is what would run it, after the pending is locked.
        self.headless_calls.append((headless, headless_port))
        new = f"ses_n{len(self.sessions)}"
        self.sessions[new] = list(json.loads(raw)["m"])
        argv = ["sleep", str(self.sleep)]
        if self.gate is not None:   # held by an event, not the clock; 120 s only bounds a lost gate
            argv = ["sh", "-c", 'i=0; while [ ! -e "$1" ] && [ $i -lt 2400 ]; do sleep 0.05; i=$((i+1)); done',
                    "agent", str(self.gate)]
        launch = Launch(argv=argv, cwd=str(workdir),
                        agent_session_id=new, before_count=len(self.sessions[new]))
        self.launched.append(launch)
        return launch

    def collect(self, launch):
        self.collects += 1
        if self.speak_rounds <= 0:
            return None
        self.speak_rounds -= 1
        msgs = self.sessions[launch.agent_session_id]
        msgs.append(f"ZZ 第 {self.collects} 次發言")
        return self._exported(launch.agent_session_id)


def _round_child_in_process(paths_, run_, agent_, lock_fd_=None):
    """The round child's boundary, run in-process: see _round_seam.py."""
    return in_process_round_child(paths_, run_, agent_)


@pytest.fixture
def env(tmp_path, monkeypatch):
    remote = tmp_path / "remote"
    remote.mkdir()
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE_RCLONE} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    agent = SyncAgent()
    monkeypatch.setattr(cli, "load_agent", lambda name: agent)
    monkeypatch.setattr(cli, "_round_child", _round_child_in_process)
    monkeypatch.setattr(cli, "_start_child", in_process_start_child)
    return agent


def run(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out.strip(), out.err


def paths():
    return store.Paths.from_env()


def header_of(agora_id):
    return store.Index(paths()).header(agora_id.split(":")[1])


def document_of(agora_id):
    return (paths().mirror / agora_id.split(":")[1] / "session.md").read_text(encoding="utf-8")


def on_drive(agora_id):
    return Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions" / agora_id.split(":")[1]


def log_text():
    try:
        return (paths().state / cli.CONTINUE_LOG).read_text(encoding="utf-8")
    except OSError:
        return ""


def _import(capsys, *extra):
    return run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode", *extra)


def _continue(capsys, agora_id, *extra):
    return run(capsys, "continue", "session", agora_id, "--agent", "opencode", "--dir", "/tmp",
               "--sync-period", SECONDS, *extra)


def _continue_claude(capsys, lab, agora_id, *extra):
    return run(capsys, "continue", "session", agora_id, "--agent", "claude",
               "--dir", str(lab["work"]), "--sync-period", SECONDS, *extra)


def _stage_spy(monkeypatch):
    """Record the (id, body) of every version actually staged, in order."""
    staged = []
    real = cli._save

    def spy(paths_, hdr, body, raw, **kwargs):
        staged.append((hdr["id"], body))
        return real(paths_, hdr, body, raw, **kwargs)
    monkeypatch.setattr(cli, "_save", spy)
    return staged


def _pending_record_when_the_agent_starts(monkeypatch, seen):
    """Read the locked pending JSON at the moment the fake agent's process starts."""
    real = cli.subprocess.Popen

    def spy(argv, **kwargs):
        if isinstance(argv, (list, tuple)) and list(argv[:1]) == ["sleep"]:
            [path] = list(paths().pending.glob("*.json"))
            seen.append(json.loads(path.read_text(encoding="utf-8")))
        return real(argv, **kwargs)

    monkeypatch.setattr(cli.subprocess, "Popen", spy)


def _capture_loaded_raw(monkeypatch, agent, sink):
    """Record the exact bytes handed to `start_native` (what `saved_md5` covers)."""
    real = agent.start_native

    def start(raw, workdir, **kwargs):
        sink.append(raw)
        return real(raw, workdir, **kwargs)

    monkeypatch.setattr(agent, "start_native", start)


def _extra_sessions(agora_id):
    return [hdr for _u, hdr, _s in store.Index(paths()).search([]) if hdr["id"] != agora_id]


def _wait_for(condition, timeout=30.0, what="condition"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return
        time.sleep(0.05)
    pytest.fail(f"waited {timeout:g}s for {what}")


def _wait_spawned(procs, what, timeout=30.0):
    """Every process spawned so far has really exited - not merely let the lock go.

    `store.uploader_is_running` answers with the upload lock, and a just-spawned
    uploader has not taken it yet: under load the check passes while its process is
    only starting (issue #60). These tests spawn their uploaders in-process, so the
    `clean_subprocesses` spy already holds every `Popen` - and the process ending is
    the fact to wait for, with a bound so a stuck one fails instead of hanging.
    """
    for p in list(procs):
        try:
            p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            pytest.fail(f"{what}: a spawned process was still running after {timeout:g}s")


def _deleted_mid_run(capsys, text):
    """A session imported and uploaded, then deleted on another machine while it ran.

    One staged update is waiting in the outbox and `exported` holds the newest words:
    the state every rescue test of issues #59 and #65 starts from (issue #65 F-5).
    """
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    agent = cli.load_agent("opencode")
    drive = store.Drive(paths())
    assert store.upload_batch(drive, paths()) == []
    assert on_drive(a).is_dir(), "A confirmed on Drive first"
    mirror = paths().mirror / ulid
    hdr, body = h.split_document((mirror / "session.md").read_text(encoding="utf-8"))
    raw = (mirror / store.raw_name(h.agora_of(hdr)["raw"])).read_bytes()
    store.stage(paths(), hdr, body, raw, update=True, kind="continue")
    agent.sessions["ses_a"].append(text)
    exported = agent.export("ses_a")
    shutil.rmtree(on_drive(a))                     # another machine deleted A
    return a, ulid, agent, drive, hdr, body, raw, exported


@pytest.fixture
def clean_subprocesses(monkeypatch):
    """Ensure any subprocess.Popen spawned during detached uploader tests is reaped.

    The list is handed back too: waiting on a process the test has in hand, rather
    than on the upload lock, is how a test can know an uploader has really gone.
    """
    procs: list[subprocess.Popen] = []
    real_popen = subprocess.Popen

    def spy_popen(*args, **kwargs):
        p = real_popen(*args, **kwargs)
        procs.append(p)
        return p

    monkeypatch.setattr(subprocess, "Popen", spy_popen)
    yield procs
    for p in procs:
        try:
            p.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


# --- the pending record's md5 semantics (impl-mem-start review) -------------------

def test_cross_agent_pending_keeps_the_two_md5s_apart(env, capsys, monkeypatch):
    """`parent.raw_md5` is what was continued FROM (A's own raw); `saved_md5` is
    what was loaded INTO the next agent (the converted raw). When B is another
    agent's format the two differ, so swapping them in the loader cannot hide."""
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    hdr = store.Index(paths()).header(ulid)
    source_raw = (paths().mirror / ulid / store.raw_name(hdr["agora"]["raw"])).read_bytes()
    parent_md5 = store.hashlib.md5(source_raw).hexdigest()
    loaded: list[bytes] = []
    _capture_loaded_raw(monkeypatch, env, loaded)
    env.name = "claude"                 # A was opencode's: this continue converts it
    env.sleep = 0.01
    seen: list[dict] = []
    _pending_record_when_the_agent_starts(monkeypatch, seen)

    code, _, err = run(capsys, "continue", "session", a, "--agent", "claude",
                       "--dir", "/tmp", "--sync-period", "0")

    assert code == 0, err
    [record] = seen
    assert record["parent"]["raw_md5"] == parent_md5
    assert record["saved_md5"] == store.hashlib.md5(loaded[0]).hexdigest()
    assert record["parent"]["raw_md5"] != record["saved_md5"], \
        "the converted raw is not the raw we continued from"


def test_merge_pending_has_no_parent_raw_and_the_exact_saved_md5(env, capsys, monkeypatch):
    """A merge has no raw of its own (`parent.raw_md5` is None) but it does load a
    synthesized raw, and `saved_md5` is the md5 of exactly that."""
    monkeypatch.setattr(env, "summarize",
                        lambda prompt, workdir: (json.dumps(
                            {"purpose": "合併要約", "decisions": [], "progress": "進行中",
                             "open_questions": []}, ensure_ascii=False), "fake-model"),
                        raising=False)
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b",
                  "--agent", "opencode")
    _, m, _ = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    loaded: list[bytes] = []
    _capture_loaded_raw(monkeypatch, env, loaded)
    env.sleep = 0.01
    seen: list[dict] = []
    _pending_record_when_the_agent_starts(monkeypatch, seen)

    code, _, err = run(capsys, "continue", "session", m, "--agent", "opencode",
                       "--dir", "/tmp", "--sync-period", "0")

    assert code == 0, err
    [record] = seen
    assert record["parent"]["raw_md5"] is None, "a merge has no raw of its own"
    assert record["saved_md5"] == store.hashlib.md5(loaded[0]).hexdigest()


# --- the spec's scenarios ---------------------------------------------------------

def test_a_round_writes_while_the_agent_is_still_running(env, capsys, monkeypatch, tmp_path):
    """Scenario「執行中看得到進度」: the agent is held by a gate the rounds open after
    the second round, so the first stage is a version the agent was still writing after."""
    env.gate = tmp_path / "agent-may-end"
    _, a, _ = _import(capsys)
    staged = _stage_spy(monkeypatch)
    real_round = cli._periodic_write
    rounds = {"n": 0}
    round_bodies = []          # per round: what it staged
    alive_when_written = []    # per round: the agent had not been let go yet (the gate is what ends it)

    def open_after_two_rounds(run_, agent):
        before = len(staged)
        real_round(run_, agent)
        round_bodies.append([body for _hdr_id, body in staged[before:]])
        alive_when_written.append(not env.gate.exists())
        rounds["n"] += 1
        if rounds["n"] == 2:                   # the agent has lived through two rounds
            env.gate.touch()
    monkeypatch.setattr(cli, "_periodic_write", open_after_two_rounds)

    code, out, _ = _continue(capsys, a)

    assert env.gate.exists(), "the gate opens only after two rounds; the agent must not end on its own cap"
    assert code == 0 and out == a
    assert len(round_bodies) >= 2 and alive_when_written[1], "round two wrote while the agent was still running"
    assert any("ZZ 第 2 次發言" in body for body in round_bodies[1]), (
        f"round two's own stage, not the final write's: {round_bodies}")
    assert len(staged) >= 2, f"a round before the final: {len(staged)}"
    assert "ZZ 第 1 次發言" in staged[0][1], "the first stage is the round's version"
    assert staged[0] != staged[-1], "the final stage is newer than the round"
    assert f"ZZ 第 {env.collects} 次發言" in staged[-1][1]
    assert "定期寫回：已寫回" in log_text()
    assert "定期寫回" not in capsys.readouterr().err   # the log, not the terminal


def test_nothing_new_is_not_written(env, capsys, monkeypatch):
    """Scenario「沒有新內容不寫」: one round answers, the rest have nothing, so exactly
    one version is staged and the later rounds say so in the log.

    The rounds are driven directly, not slept through: under load a fixed sleep can
    end before the second round ever runs, and then "more than one round ran" is a
    wish about the scheduler rather than an assertion about the code."""
    env.speak_rounds = 1
    _, a, _ = _import(capsys)
    staged = _stage_spy(monkeypatch)
    record = {"agora_id": a, "agent": "opencode", "dir": "/tmp",
              "agent_session_id": "ses_a", "parent": {"id": a, "raw_md5": h.agora_of(header_of(a))["raw"]["md5"]}}
    run_obj = cli._Run(paths(), record)
    agent = cli.load_agent("opencode")

    for _ in range(3):
        cli._periodic_write(run_obj, agent)

    assert len(staged) == 1, [s[1][:40] for s in staged]
    assert "ZZ 第 1 次發言" in staged[0][1], "the one stage is the answering round"
    rounds = [line for line in log_text().splitlines() if "定期寫回" in line]
    assert len(rounds) == 3, f"three rounds ran: {rounds}"
    assert "已寫回" in rounds[0] and all("沒有新內容" in line for line in rounds[1:]), rounds
    assert (paths().outbox / a.split(":")[1]).exists() is False, "nothing left waiting"


def test_the_final_round_rescues_even_with_nothing_new(env, capsys, monkeypatch, tmp_path):
    """Scenario「最後一次沒有新內容但已被刪」: after the last write the session goes away;
    the quiet agent still has to leave its work somewhere alive."""
    env.speak_rounds = 1
    env.gate = tmp_path / "agent-may-end"
    _, a, _ = _import(capsys)
    _stage_spy(monkeypatch)
    real_round = cli._periodic_write
    deleted = {"done": False}

    def round_then_delete(run_, agent):
        real_round(run_, agent)
        if not deleted["done"]:
            deleted["done"] = True
            shutil.rmtree(on_drive(a))
            # make this machine see it gone too, the way a sync would
            store.sync(paths())
            env.gate.touch()                   # the deletion is in place: the agent may end
    monkeypatch.setattr(cli, "_periodic_write", round_then_delete)

    code, out, err = _continue(capsys, a)

    assert env.gate.exists(), "the gate opens only once the round has deleted; the agent must not end on its own cap"
    assert deleted["done"], "the round has to have happened"
    assert code == 0 and out != a, err
    kept = _extra_sessions(a)
    assert len(kept) == 1 and kept[0]["id"] == out
    assert [p["id"] for p in h.agora_of(kept[0])["parents"]] == [a]
    assert "ZZ 第 1 次發言" in document_of(out), "the same conversation, still alive"


def test_a_rescue_mid_flight_is_adopted_not_minted_again(env, capsys, monkeypatch):
    """issue #59: the uploader claimed X for rescue (.done-X) but has not staged its
    rescue yet; the foreground write-back must adopt the rescue once it lands
    instead of saving a second one. Exactly one new session either way.

    Deterministic without timing luck: the test holds the uploader inside its
    rescue (gated `stage`) while the foreground resolves, then lets it finish -
    the interleave a slow Drive produces on its own in
    tests/integration/test_e2e_sync.py::test_a_session_deleted_mid_run_is_rescued_exactly_once.
    """
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    agent = cli.load_agent("opencode")
    drive = store.Drive(paths())
    assert store.upload_batch(drive, paths()) == []
    assert on_drive(a).is_dir(), "A confirmed on Drive first"
    # a periodic round's staged update, like the run's own writes
    mirror = paths().mirror / ulid
    hdr, body = h.split_document((mirror / "session.md").read_text(encoding="utf-8"))
    raw = (mirror / store.raw_name(h.agora_of(hdr)["raw"])).read_bytes()
    store.stage(paths(), hdr, body, raw, update=True, kind="continue")
    agent.sessions["ses_a"].append("ZZ autopsy 第三句")
    exported = agent.export("ses_a")
    shutil.rmtree(on_drive(a))                     # another machine deleted A

    gate, release = threading.Event(), threading.Event()
    real_stage = store.stage
    state = {"uploader": None, "errors": []}

    def gated_stage(p, header, body_, raw_bytes, **kwargs):
        if (header["id"].split(":", 1)[1] != ulid
                and threading.current_thread() is state["uploader"]
                and not release.is_set()):
            gate.set()
            assert release.wait(timeout=30), "foreground never started while rescue held"
        return real_stage(p, header, body_, raw_bytes, **kwargs)

    monkeypatch.setattr(store, "stage", gated_stage)

    def uploader():
        try:
            lock = store.hold_upload_lock(paths(), blocking=True)
            try:
                store.upload_batch(store.Drive(paths()), paths())
            finally:
                lock.close()
        except Exception as e:  # noqa: BLE001 - surfaced below
            state["errors"].append(e)

    state["uploader"] = threading.Thread(target=uploader, daemon=True)
    state["uploader"].start()
    assert gate.wait(timeout=30), "uploader never reached its rescue"
    assert (paths().outbox / f".done-{ulid}").is_dir(), "X claimed, rescue in flight"

    entered = threading.Event()
    real_wait = cli._wait_inflight_rescue

    def gated_wait(*args, **kwargs):
        entered.set()      # the foreground parked in the wait; safe to let go now
        return real_wait(*args, **kwargs)

    monkeypatch.setattr(cli, "_wait_inflight_rescue", gated_wait)

    record = {"agora_id": a, "agent": "opencode", "dir": "/tmp",
              "agent_session_id": "ses_a", "parent": {"id": a, "raw_md5": h.agora_of(hdr)["raw"]["md5"]}}
    run = cli._Run(paths(), record)
    result = {}

    def foreground():
        try:
            result["saved"] = cli._write_one(paths(), run, exported, agent, check_drive=True)
        except Exception as e:  # noqa: BLE001 - surfaced below
            result["error"] = e

    review = threading.Thread(target=foreground, daemon=True)
    review.start()
    entered.wait(timeout=30)  # no sleep: release only after the wait really started
    release.set()            # the uploader lands its rescue; the foreground must adopt it
    review.join(timeout=60)
    state["uploader"].join(timeout=60)
    assert not state["errors"], state["errors"]
    assert "error" not in result, result.get("error")
    assert not review.is_alive() and not state["uploader"].is_alive()

    assert store.upload_batch(drive, paths()) == []
    remote = {e["Name"] for e in
              json.loads(drive._run("lsjson", "gdrive:sessions", "--dirs-only"))}
    new = remote - {ulid}
    assert len(new) == 1, f"exactly one rescue, not {sorted(new)}"
    bid = f"agora:{next(iter(new))}"
    assert [p["id"] for p in h.agora_of(header_of(bid))["parents"]] == [a]
    assert "ZZ autopsy 第三句" in document_of(bid)


def test_a_rescue_completed_before_claim_is_adopted_not_minted(env, capsys, monkeypatch):
    """M-1: the uploader finished between resolve and claim (staged and indexed,
    claim released); the post-claim recheck finds it - no second session.

    Deterministic: `_saved_as` misses once, like a resolve that ran just before
    the rescue landed; the recheck after claim sees it for real.
    """
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    agent = cli.load_agent("opencode")
    drive = store.Drive(paths())
    assert store.upload_batch(drive, paths()) == []
    assert on_drive(a).is_dir(), "A confirmed on Drive first"
    mirror = paths().mirror / ulid
    hdr, body = h.split_document((mirror / "session.md").read_text(encoding="utf-8"))
    raw = (mirror / store.raw_name(h.agora_of(hdr)["raw"])).read_bytes()
    store.stage(paths(), hdr, body, raw, update=True, kind="continue")
    agent.sessions["ses_a"].append("ZZ m1 第四句")
    exported = agent.export("ses_a")
    shutil.rmtree(on_drive(a))                     # another machine deleted A
    # the uploader's rescue, completed before the foreground resolves
    assert store.upload_batch(store.Drive(paths()), paths()) == []
    bid = store.Index(paths()).children(ulid)
    assert len(bid) == 1, f"setup rescued exactly once: {bid}"

    calls = {"n": 0}
    real_saved_as = cli._saved_as

    def miss_once(index, record, target):
        calls["n"] += 1
        if calls["n"] == 1:
            return None            # the resolve ran just before the rescue landed
        return real_saved_as(index, record, target)

    monkeypatch.setattr(cli, "_saved_as", miss_once)
    record = {"agora_id": a, "agent": "opencode", "dir": "/tmp",
              "agent_session_id": "ses_a", "parent": {"id": a, "raw_md5": h.agora_of(hdr)["raw"]["md5"]}}
    run = cli._Run(paths(), record)
    saved, target, _note = cli._write_one(paths(), run, exported, agent, check_drive=True)
    assert target == f"agora:{bid[0]}", f"adopted the rescue, not a new session: {target}"

    assert store.upload_batch(drive, paths()) == []
    remote = {e["Name"] for e in
              json.loads(drive._run("lsjson", "gdrive:sessions", "--dirs-only"))}
    assert remote - {ulid} == {bid[0]}, f"exactly one rescue: {sorted(remote)}"
    assert "ZZ m1 第四句" in document_of(f"agora:{bid[0]}")


def test_adopt_write_survives_confirmation_rename(env, capsys, monkeypatch):
    """M-2: adopting a rescue while the holder confirms it - the holder renames
    outbox/Y mid-read, so the first save raises FileNotFoundError; the retry
    re-resolves and saves into the same rescue instead of failing the round.

    Deterministic: a renamer thread moves outbox/Y aside exactly inside the
    adopt write's `remember` (threading.Events, no sleeps), then puts it back
    once the retry is through.
    """
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    agent = cli.load_agent("opencode")
    drive = store.Drive(paths())
    assert store.upload_batch(drive, paths()) == []
    assert on_drive(a).is_dir(), "A confirmed on Drive first"
    mirror = paths().mirror / ulid
    hdr, body = h.split_document((mirror / "session.md").read_text(encoding="utf-8"))
    raw = (mirror / store.raw_name(h.agora_of(hdr)["raw"])).read_bytes()
    store.stage(paths(), hdr, body, raw, update=True, kind="continue")
    agent.sessions["ses_a"].append("ZZ m2 第五句")
    exported = agent.export("ses_a")
    shutil.rmtree(on_drive(a))                     # another machine deleted A
    # the holder's rescue, completed up front (staged, indexed, uploaded)
    assert store.upload_batch(store.Drive(paths()), paths()) == []
    bid = store.Index(paths()).children(ulid)
    assert len(bid) == 1, f"setup rescued exactly once: {bid}"
    target = paths().outbox / bid[0]

    entered, attempted, finished = threading.Event(), threading.Event(), threading.Event()
    errors = {}
    real_remember = store.remember

    def gated_remember(p, folder, index=None, ulid_=None):
        if folder == target:
            entered.set()
            assert attempted.wait(timeout=30), "renamer did not attempt the lock"
            assert not finished.is_set(), "rename passed the held session lock"
        return real_remember(p, folder, index, ulid_)

    monkeypatch.setattr(store, "remember", gated_remember)
    monkeypatch.setattr(cli, "_uploaded", lambda *args, **kwargs: True)

    def renamer():
        try:
            assert entered.wait(timeout=30), "adopt write never reached remember"
            attempted.set()
            with store.session_write_lock(paths(), bid[0]):
                target.rename(paths().outbox / f".done-{bid[0]}")
                store._put_back(paths().outbox / f".done-{bid[0]}", target)
            finished.set()
        except Exception as e:
            errors["renamer"] = e

    worker = threading.Thread(target=renamer, daemon=True)
    worker.start()
    record = {"agora_id": a, "agent": "opencode", "dir": "/tmp",
              "agent_session_id": "ses_a", "parent": {"id": a, "raw_md5": h.agora_of(hdr)["raw"]["md5"]}}
    run = cli._Run(paths(), record)
    saved, where, _note = cli._write_one(paths(), run, exported, agent, check_drive=True)
    worker.join(timeout=30)
    assert finished.is_set() and not errors, errors
    assert where == f"agora:{bid[0]}", f"adopted the rescue, not a new session: {where}"

    assert store.upload_batch(drive, paths()) == []
    remote = {e["Name"] for e in
              json.loads(drive._run("lsjson", "gdrive:sessions", "--dirs-only"))}
    assert remote - {ulid} == {bid[0]}, f"exactly one rescue: {sorted(remote)}"
    assert "ZZ m2 第五句" in document_of(f"agora:{bid[0]}")


def test_an_adopted_claim_goes_back_to_the_outbox(env, capsys, monkeypatch):
    """Issue #65: the claim was taken for a mint, but the post-claim recheck adopted
    somebody else's rescue, so no mint happened and `outbox/X` was never consumed.
    `.done-X` must not be left set aside: put back, not cleared - X's staged version is
    still waiting, and the uploader's continue-child rule adopts the rescue when the next
    lock taker takes it (the way `restore_done` would have done, one command later).

    Deterministic, event gates, no sleeps: the rescue of A completes and a round stages A
    again while the foreground is parked between the resolve and the claim - the M-1
    window, with `outbox/X` there for the claim to take.
    """
    a, ulid, agent, drive, hdr, body, raw, exported = _deleted_mid_run(capsys, "ZZ 65 第八句")

    # No uploader around: an inline one would restore and drain the claim inside `_save`,
    # and the residue this test is about is what waits for the next lock taker.
    monkeypatch.setattr(cli, "_uploaded", lambda paths_, ulid_: True)

    entered, gate = threading.Event(), threading.Event()
    real_claim = cli._claim_rescue_entry

    def gated_claim(p, ulid_, holding):
        entered.set()
        assert gate.wait(timeout=30), "the rescue never landed while the claim waited"
        return real_claim(p, ulid_, holding)

    monkeypatch.setattr(cli, "_claim_rescue_entry", gated_claim)
    # The claim goes back after this write, not before it (issue #65 F-4): the entry may
    # not become visible to an uploader before the adopted session is remembered, or its
    # rescue of X could land a second one first - so at the write, both must still hold.
    real_save = cli._save

    def watched_save(paths_, hdr_, body_, raw_, **kwargs):
        assert (paths_.outbox / f".done-{ulid}").is_dir(), "the claim is still ours at the write"
        assert not (paths_.outbox / ulid).exists(), "X is not back before the write is done"
        return real_save(paths_, hdr_, body_, raw_, **kwargs)

    monkeypatch.setattr(cli, "_save", watched_save)
    record = {"agora_id": a, "agent": "opencode", "dir": "/tmp",
              "agent_session_id": "ses_a", "parent": {"id": a, "raw_md5": h.agora_of(hdr)["raw"]["md5"]}}
    run = cli._Run(paths(), record)
    result = {}

    def foreground():
        try:
            result["saved"] = cli._write_one(paths(), run, exported, agent, check_drive=True)
        except Exception as e:  # noqa: BLE001 - surfaced below
            result["error"] = e

    review = threading.Thread(target=foreground, daemon=True)
    review.start()
    assert entered.wait(timeout=30), "the foreground never reached its claim"
    # the uploader rescues A while the foreground is about to claim it ...
    assert store.upload_batch(store.Drive(paths()), paths()) == []
    bid = store.Index(paths()).children(ulid)
    assert len(bid) == 1, f"setup rescued exactly once: {bid}"
    # ... and a round that resolved before the rescue stages A again
    store.stage(paths(), hdr, body, raw, update=True, kind="continue")
    gate.set()
    review.join(timeout=60)
    assert not review.is_alive()
    assert "error" not in result, result.get("error")
    saved, target, _note = result["saved"]
    assert target == f"agora:{bid[0]}", f"adopted the rescue, not minted over: {target}"

    assert not (paths().outbox / f".done-{ulid}").exists(), "the claim is not left set aside"
    assert (paths().outbox / ulid).is_dir(), "X waits for the next lock taker again"

    # the next pass takes the waiting entry through the continue-child rule: one rescue
    assert store.upload_batch(drive, paths()) == []
    remote = {e["Name"] for e in
              json.loads(drive._run("lsjson", "gdrive:sessions", "--dirs-only"))}
    kept = remote - {ulid}
    assert len(kept) == 2 and bid[0] in kept
    older, = kept - {bid[0]}
    assert "ZZ 65 第八句" in document_of(f"agora:{bid[0]}")
    assert "ZZ 65 第八句" not in document_of(f"agora:{older}")
    older_hdr, _ = h.split_document(document_of(f"agora:{older}"))
    assert {"id": f"agora:{ulid}"} in h.agora_of(older_hdr)["parents"]


def test_a_failure_after_the_recheck_adopt_still_gives_the_claim_back(env, capsys, monkeypatch):
    """F-2 (issue #65 review, N-3): the claim is given back even when what fails is not
    a collision at all - here `_source` raises after the recheck already adopted the
    uploader's rescue. The guard opens at the claim, so nothing between it and the write
    can skip the `finally`; had the failure fallen outside it (7512ef5's scope), `.done-X`
    would stay set aside until the next lock taker's `restore_done`.
    """
    a, ulid, agent, drive, hdr, body, raw, exported = _deleted_mid_run(capsys, "ZZ f2 第十三句")

    monkeypatch.setattr(cli, "_uploaded", lambda paths_, ulid_: True)
    entered, gate = threading.Event(), threading.Event()
    real_claim = cli._claim_rescue_entry

    def gated_claim(p, ulid_, holding):
        entered.set()
        assert gate.wait(timeout=30), "the rescue never landed while the claim waited"
        return real_claim(p, ulid_, holding)

    monkeypatch.setattr(cli, "_claim_rescue_entry", gated_claim)

    def boom(*args, **kwargs):
        raise RuntimeError("boom between the claim and the write")

    monkeypatch.setattr(cli, "_source", boom)
    record = {"agora_id": a, "agent": "opencode", "dir": "/tmp",
              "agent_session_id": "ses_a", "parent": {"id": a, "raw_md5": h.agora_of(hdr)["raw"]["md5"]}}
    run = cli._Run(paths(), record)
    result = {}

    def foreground():
        try:
            result["saved"] = cli._write_one(paths(), run, exported, agent, check_drive=True)
        except Exception as e:  # noqa: BLE001 - surfaced below
            result["error"] = e

    review = threading.Thread(target=foreground, daemon=True)
    review.start()
    assert entered.wait(timeout=30), "the foreground never reached its claim"
    # the uploader rescues A while the claim waits, so the recheck adopts it ...
    assert store.upload_batch(store.Drive(paths()), paths()) == []
    bid = store.Index(paths()).children(ulid)
    assert len(bid) == 1, f"setup rescued exactly once: {bid}"
    # ... and a round that resolved before the rescue stages A again
    store.stage(paths(), hdr, body, raw, update=True, kind="continue")
    gate.set()
    review.join(timeout=60)
    assert not review.is_alive()
    assert isinstance(result.get("error"), RuntimeError), result

    assert not (paths().outbox / f".done-{ulid}").exists(), "the claim is not left set aside"
    assert (paths().outbox / ulid).is_dir(), "it goes back though the write never came"


def test_a_collision_while_minting_is_not_retried(env, capsys, monkeypatch):
    """Issue #65: the retry is there for the adopt write (M-2), which re-resolves to the
    very session the uploader is confirming. A mint has no such session: the id it just
    composed is not in the index or the outbox, and a second attempt would mint beside
    the first one - so the collision comes out of the mint instead."""
    a, ulid, agent, drive, hdr, body, raw, exported = _deleted_mid_run(capsys, "ZZ 65 第九句")

    saves = []
    real_save = cli._save

    def collide_once(paths_, hdr_, body_, raw_, **kwargs):
        saves.append(hdr_["id"])
        if len(saves) == 1:
            raise FileNotFoundError("outbox renamed under the mint")
        return real_save(paths_, hdr_, body_, raw_, **kwargs)

    monkeypatch.setattr(cli, "_save", collide_once)
    record = {"agora_id": a, "agent": "opencode", "dir": "/tmp",
              "agent_session_id": "ses_a", "parent": {"id": a, "raw_md5": h.agora_of(hdr)["raw"]["md5"]}}
    run = cli._Run(paths(), record)
    with pytest.raises(FileNotFoundError):
        cli._write_one(paths(), run, exported, agent, check_drive=True)

    assert len(saves) == 1, f"the mint is not retried: {saves}"
    assert saves[0] != a, "the one attempt is the mint's own new id"
    assert _extra_sessions(a) == [], "nothing was minted - the retry never ran"


def test_an_adopt_collision_is_retried_once(env, capsys, monkeypatch):
    """M-2, locked in by issue #65: the adopt write retries - twice at most, not a
    loop - and the second attempt lands in the same rescue, so the round is saved."""
    a, ulid, agent, drive, hdr, body, raw, exported = _deleted_mid_run(capsys, "ZZ 65 第十句")
    # the rescue of A, completed and uploaded before the write starts: the resolver
    # adopts it, and the collision hits right after (`_save` reads the entry the
    # uploader is naming) - one more resolve finds it where it already is
    assert store.upload_batch(store.Drive(paths()), paths()) == []
    bid = store.Index(paths()).children(ulid)
    assert len(bid) == 1, f"setup rescued exactly once: {bid}"

    saves = []
    real_save = cli._save

    def collide_once(paths_, hdr_, body_, raw_, **kwargs):
        saves.append(hdr_["id"])
        if len(saves) == 1:
            raise FileNotFoundError("outbox renamed under the adopt write")
        return real_save(paths_, hdr_, body_, raw_, **kwargs)

    monkeypatch.setattr(cli, "_save", collide_once)
    record = {"agora_id": a, "agent": "opencode", "dir": "/tmp",
              "agent_session_id": "ses_a", "parent": {"id": a, "raw_md5": h.agora_of(hdr)["raw"]["md5"]}}
    run = cli._Run(paths(), record)
    saved, target, _note = cli._write_one(paths(), run, exported, agent, check_drive=True)
    assert target == f"agora:{bid[0]}", f"the retry lands in the rescue: {target}"
    assert len(saves) == 2, f"one retry, not a loop: {saves}"
    assert saved is not None

    assert store.upload_batch(drive, paths()) == []
    remote = {e["Name"] for e in
              json.loads(drive._run("lsjson", "gdrive:sessions", "--dirs-only"))}
    assert remote - {ulid} == {bid[0]}, f"exactly one rescue: {sorted(remote)}"
    assert "ZZ 65 第十句" in document_of(f"agora:{bid[0]}")


def test_the_recheck_adopt_write_survives_a_collision(env, capsys, monkeypatch):
    """F-1 (issue #65 review): the resolver called it a mint, the claim succeeded, and
    only the post-claim recheck found the uploader's just-finished rescue - an adopt
    reached through `_save_continue`, not through `_write_target`. Its write is the same
    M-2 adopt write, so it gets the same retry: resolve once more, land in the rescue.
    The outer `is_new` is still True here, which is exactly what the retry condition may
    no longer look at (issue #65 review, `test_probe_recheck_adopt_collision_is_retried`).
    """
    a, ulid, agent, drive, hdr, body, raw, exported = _deleted_mid_run(capsys, "ZZ f1 第十一句")

    monkeypatch.setattr(cli, "_uploaded", lambda paths_, ulid_: True)
    entered, gate = threading.Event(), threading.Event()
    real_claim = cli._claim_rescue_entry

    def gated_claim(p, ulid_, holding):
        entered.set()
        assert gate.wait(timeout=30), "the rescue never landed while the claim waited"
        return real_claim(p, ulid_, holding)

    monkeypatch.setattr(cli, "_claim_rescue_entry", gated_claim)
    saves = []
    real_save = cli._save

    def collide_once(paths_, hdr_, body_, raw_, **kwargs):
        saves.append(hdr_["id"])
        if len(saves) == 1:
            raise FileNotFoundError("outbox renamed under the adopt write")
        return real_save(paths_, hdr_, body_, raw_, **kwargs)

    monkeypatch.setattr(cli, "_save", collide_once)
    record = {"agora_id": a, "agent": "opencode", "dir": "/tmp",
              "agent_session_id": "ses_a", "parent": {"id": a, "raw_md5": h.agora_of(hdr)["raw"]["md5"]}}
    run = cli._Run(paths(), record)
    result = {}

    def foreground():
        try:
            result["saved"] = cli._write_one(paths(), run, exported, agent, check_drive=True)
        except Exception as e:  # noqa: BLE001 - surfaced below
            result["error"] = e

    review = threading.Thread(target=foreground, daemon=True)
    review.start()
    assert entered.wait(timeout=30), "the foreground never reached its claim"
    # the uploader finishes its rescue while the claim waits, and a round stages A again
    assert store.upload_batch(store.Drive(paths()), paths()) == []
    bid = store.Index(paths()).children(ulid)
    assert len(bid) == 1, f"setup rescued exactly once: {bid}"
    store.stage(paths(), hdr, body, raw, update=True, kind="continue")
    gate.set()
    review.join(timeout=60)
    assert not review.is_alive()
    assert "error" not in result, f"the recheck adopt was not retried: {result.get('error')!r}"
    saved, target, _note = result["saved"]
    assert len(saves) == 2, f"collision, then one retry: {saves}"
    assert target == f"agora:{bid[0]}", f"the retry lands in the rescue: {target}"

    assert store.upload_batch(drive, paths()) == []
    remote = {e["Name"] for e in
              json.loads(drive._run("lsjson", "gdrive:sessions", "--dirs-only"))}
    kept = remote - {ulid}
    assert len(kept) == 2 and bid[0] in kept
    older, = kept - {bid[0]}
    assert "ZZ f1 第十一句" in document_of(f"agora:{bid[0]}")
    assert "ZZ f1 第十一句" not in document_of(f"agora:{older}")
    older_hdr, _ = h.split_document(document_of(f"agora:{older}"))
    assert {"id": f"agora:{ulid}"} in h.agora_of(older_hdr)["parents"]


def test_a_mint_that_fails_after_staging_is_adopted_next_round(env, capsys, monkeypatch):
    """F-3 (issue #65 review): a mint whose `remember` collides already staged its new
    session, so the work is on disk - the next round's resolver adopts that staged Y2
    (`_staged_as`) instead of minting a Y3 beside it. The collision itself still comes
    out of the round: this is a mint, not the adopt write M-2 retries. A `stage` that
    dies mid-swap (only `.tmp-Y2` left) is the known, unhandled sliver.
    """
    a, ulid, agent, drive, hdr, body, raw, exported = _deleted_mid_run(capsys, "ZZ f3 第十二句")

    monkeypatch.setattr(cli, "_uploaded", lambda paths_, ulid_: True)
    existing_outbox = set(p.name for p in paths().outbox.iterdir()) if paths().outbox.exists() else set()
    collided = []
    real_remember = store.remember

    def collide_once(p, folder, *args, **kwargs):
        if folder.name not in existing_outbox and not collided:
            collided.append(folder.name)
            raise FileNotFoundError("collision after the mint's stage")
        return real_remember(p, folder, *args, **kwargs)

    monkeypatch.setattr(store, "remember", collide_once)
    record = {"agora_id": a, "agent": "opencode", "dir": "/tmp",
              "agent_session_id": "ses_a", "parent": {"id": a, "raw_md5": h.agora_of(hdr)["raw"]["md5"]}}
    with pytest.raises(FileNotFoundError):
        cli._write_one(paths(), cli._Run(paths(), record), exported, agent, check_drive=True)
    minted = collided[0]
    assert minted != ulid
    assert (paths().outbox / minted).is_dir(), "the minted session stays staged, not lost"

    saved, target, _note = cli._write_one(paths(), cli._Run(paths(), record), exported, agent,
                                          check_drive=True)
    assert target == f"agora:{minted}", f"the next round adopts the staged mint: {target}"
    assert len(_extra_sessions(a)) == 1, "one rescue - no Y3 beside the orphan"
    assert "ZZ f3 第十二句" in document_of(target)


def test_a_crashed_holder_times_out_and_still_lands_once(env, capsys, monkeypatch):
    """L-2: `.done-X` residual, nobody behind it - the wait times out, one session
    is minted, and the restored entry is adopted (not minted over) afterwards.

    Shortening `RESCUE_CLAIM_WAIT` is only how the test reaches the timeout without
    sitting the real ten seconds out: what is locked in is the timeout mechanism (a
    holder that never lands anything), not the constant's value.
    """
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    agent = cli.load_agent("opencode")
    drive = store.Drive(paths())
    assert store.upload_batch(drive, paths()) == []
    assert on_drive(a).is_dir(), "A confirmed on Drive first"
    mirror = paths().mirror / ulid
    hdr, body = h.split_document((mirror / "session.md").read_text(encoding="utf-8"))
    raw = (mirror / store.raw_name(h.agora_of(hdr)["raw"])).read_bytes()
    store.stage(paths(), hdr, body, raw, update=True, kind="continue")
    agent.sessions["ses_a"].append("ZZ l2 第六句")
    exported = agent.export("ses_a")
    shutil.rmtree(on_drive(a))                     # another machine deleted A
    # crash residue: claimed, no worker behind it
    (paths().outbox / ulid).rename(paths().outbox / f".done-{ulid}")
    monkeypatch.setattr(cli, "RESCUE_CLAIM_WAIT", 0.3)   # exercise the timeout, not the value
    from agora import background
    monkeypatch.setattr(background, "start", lambda paths, **kw: background.STARTED)
    record = {"agora_id": a, "agent": "opencode", "dir": "/tmp",
              "agent_session_id": "ses_a", "parent": {"id": a, "raw_md5": h.agora_of(hdr)["raw"]["md5"]}}
    run = cli._Run(paths(), record)
    _saved, target, _note = cli._write_one(paths(), run, exported, agent, check_drive=True)
    assert target != a
    assert "ZZ l2 第六句" in document_of(target)


def test_timeout_mint_clears_only_its_own_claim(env, capsys, monkeypatch):
    """L-4: the timeout fallback mints, but a foreign live claim is not ours to
    clear - wiping `.done-X` would orphan the holder's work mid-rescue."""
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    agent = cli.load_agent("opencode")
    drive = store.Drive(paths())
    assert store.upload_batch(drive, paths()) == []
    assert on_drive(a).is_dir(), "A confirmed on Drive first"
    mirror = paths().mirror / ulid
    hdr, body = h.split_document((mirror / "session.md").read_text(encoding="utf-8"))
    raw = (mirror / store.raw_name(h.agora_of(hdr)["raw"])).read_bytes()
    store.stage(paths(), hdr, body, raw, update=True, kind="continue")
    agent.sessions["ses_a"].append("ZZ l4 第七句")
    exported = agent.export("ses_a")
    shutil.rmtree(on_drive(a))                     # another machine deleted A
    # someone else's live claim, not ours
    (paths().outbox / ulid).rename(paths().outbox / f".done-{ulid}")
    monkeypatch.setattr(cli, "RESCUE_CLAIM_WAIT", 0.3)
    from agora import background
    monkeypatch.setattr(background, "start", lambda paths, **kw: background.STARTED)
    record = {"agora_id": a, "agent": "opencode", "dir": "/tmp",
              "agent_session_id": "ses_a", "parent": {"id": a, "raw_md5": h.agora_of(hdr)["raw"]["md5"]}}
    run = cli._Run(paths(), record)
    _saved, target, _note = cli._write_one(paths(), run, exported, agent, check_drive=True)
    assert target != a
    assert "ZZ l4 第七句" in document_of(target)
    assert (paths().outbox / f".done-{ulid}").is_dir(), \
        "a foreign claim survives someone else's timeout mint"
    # the next lock-taker restores the residue; the uploader adopts, not mints
    lock = store.hold_upload_lock(paths(), blocking=True)
    try:
        store.restore_done(paths())
    finally:
        lock.close()
    assert (paths().outbox / ulid).is_dir(), "residue restored for the next round"
    assert store.upload_batch(drive, paths()) == []
    remote = {e["Name"] for e in
              json.loads(drive._run("lsjson", "gdrive:sessions", "--dirs-only"))}
    kept = remote - {ulid}
    current = target.split(":")[1]
    assert len(kept) == 2 and current in kept
    older, = kept - {current}
    assert "ZZ l4 第七句" in document_of(target)
    assert "ZZ l4 第七句" not in document_of(f"agora:{older}")
    older_hdr, _ = h.split_document(document_of(f"agora:{older}"))
    assert {"id": f"agora:{ulid}"} in h.agora_of(older_hdr)["parents"]


def test_a_deletion_mid_run_moves_later_writes_to_the_rescue(env, capsys, monkeypatch, tmp_path):
    """Scenario「途中被刪」: the uploader's rescue notices, the next round adopts it -
    exactly one new session, and every write after the deletion goes there."""
    # The "agent" is held by a gate the rounds open, not by a clock: under load a
    # fixed sleep ends before round three ever runs (#496).
    env.gate = tmp_path / "agent-may-end"
    _, a, _ = _import(capsys)
    _stage_spy(monkeypatch)
    real_round = cli._periodic_write
    rounds = {"n": 0}

    def delete_on_second(run_, agent):
        rounds["n"] += 1
        if rounds["n"] == 2:
            shutil.rmtree(on_drive(a))         # another machine deletes it, online
        real_round(run_, agent)
        if rounds["n"] >= 4:                   # two rounds after the deletion have run
            rounds.setdefault("opened_at", rounds["n"])
            env.gate.touch()
    monkeypatch.setattr(cli, "_periodic_write", delete_on_second)

    code, out, err = _continue(capsys, a)

    assert env.gate.exists(), "the gate opens only after round four; the agent must not end on its own cap"
    assert rounds["n"] >= 4, "the deletion has to land between two rounds, with two more rounds after it"
    assert rounds["opened_at"] >= 4, "the gate may open only once round four has completed"
    kept = _extra_sessions(a)
    assert len(kept) == 1, f"one rescue, not one per round: {[k['id'] for k in kept]}"
    assert kept[0]["id"] == out, "the final state lives in the rescue"
    assert [p["id"] for p in h.agora_of(kept[0])["parents"]] == [a]
    assert f"ZZ 第 {env.collects} 次發言" in document_of(out), "the newest words are in the rescue"
    assert "另存" in err or "另存" in log_text(), err
    assert not on_drive(a).exists(), "the deleted one is not pushed back"


def test_the_final_write_adopts_an_indexed_rescue_with_nothing_new(claude_lab, capsys, monkeypatch, tmp_path):
    """The uploader rescued A's last version into B and the agent then said nothing
    more: no periodic round adopts it first, the final write-back has to.

    This is the e2e's shape (tests/integration/test_e2e_sync.py, 途中被刪): what A
    held at the end is the version the uploader saved as B, and stdout has to name B.
    The agent is the scripted fake, held at `wait-file` until the round below really
    rescued: a fixed sleep only guesses that the round wins the race.
    """
    a = _import_claude(capsys)
    ulid = a.split(":")[1]
    release = tmp_path / "rescue-done"
    _script(claude_lab, monkeypatch, f"append:ZZ 第 1 次發言,wait-file:{release},exit")
    real_round = cli._periodic_write
    done = {"rescued": False}

    def round_then_rescue(run_, agent):
        real_round(run_, agent)
        if done["rescued"] or not run_.wrote:
            # Nothing of this run has reached A yet: a rescue staged now would carry
            # the *import's* source, not this run's, and is not the one being tested.
            return
        done["rescued"] = True
        hdr = store.Index(paths()).header(ulid)
        raw = (paths().mirror / ulid / store.raw_name(h.agora_of(hdr)["raw"])).read_bytes()
        body = (paths().mirror / ulid / "session.md").read_text(encoding="utf-8")
        store.stage(paths(), hdr, body, raw, update=True, kind="continue")
        shutil.rmtree(on_drive(a))                     # another machine deleted A
        store.upload_batch(store.Drive(paths()), paths())   # the uploader's L7 rescue, in place
        release.touch()                                # rescued for real: the agent may leave

    monkeypatch.setattr(cli, "_periodic_write", round_then_rescue)
    code, out, err = _continue_claude(capsys, claude_lab, a)

    assert done["rescued"]
    kept = _extra_sessions(a)
    assert len(kept) == 1, f"exactly one rescue: {[k['id'] for k in kept]}"
    b = kept[0]["id"]
    assert code == 0, err
    assert out == b, f"the final write named {out}, the rescue is {b}"
    assert "另存" in err, err
    assert not on_drive(a).exists(), "the deleted one is not pushed back"


def test_the_final_write_adopts_a_rescue_that_is_only_staged(claude_lab, capsys, monkeypatch, tmp_path):
    """The uploader staged the rescue B but has not indexed it yet (or died between the
    two): the final write-back, with nothing new, still has to find it in the outbox.

    A crash between `stage` and `remember` leaves the new session only in the outbox -
    `store.remember` runs right after the stage, but that window is real. The last write
    resolves its target with `check_drive=True` and, before it can call A dead, has to
    see the work that is already saved as B sitting right there. The scripted fake is
    held at `wait-file` until the round below really staged the rescue.
    """
    a = _import_claude(capsys)
    ulid = a.split(":")[1]
    release = tmp_path / "rescue-done"
    _script(claude_lab, monkeypatch, f"append:ZZ 第 1 次發言,wait-file:{release},exit")
    real_round = cli._periodic_write
    done = {"rescued": False, "b": None}

    def round_then_rescue_before_indexing(run_, agent):
        real_round(run_, agent)
        if done["rescued"] or not run_.wrote:
            # Same as above: the rescued entry has to be one this run wrote, or its
            # source is the import's and the three marks cannot match.
            return
        done["rescued"] = True
        hdr = store.Index(paths()).header(ulid)
        raw = (paths().mirror / ulid / store.raw_name(h.agora_of(hdr)["raw"])).read_bytes()
        body = (paths().mirror / ulid / "session.md").read_text(encoding="utf-8")
        store.stage(paths(), hdr, body, raw, update=True, kind="continue")   # the entry being rescued
        shutil.rmtree(on_drive(a))                     # another machine deleted A
        remember = store.remember                     # staged, then the uploader stops
        monkeypatch.setattr(store, "remember", lambda *args, **kwargs: None)
        try:
            done["b"] = store._rescue_deleted(paths(), paths().outbox / ulid, ulid,
                                              lambda _m: None)
        finally:
            monkeypatch.setattr(store, "remember", remember)
        b = done["b"]
        assert b and (paths().outbox / b).is_dir(), "the rescue has to be waiting in the outbox"
        assert done["rescued"] and store.Index(paths()).header(done["b"]) is None, \
            "nothing indexed it before the final write"
        release.touch()                                # staged for real: the agent may leave

    monkeypatch.setattr(cli, "_periodic_write", round_then_rescue_before_indexing)
    code, out, err = _continue_claude(capsys, claude_lab, a)

    b = f"agora:{done['b']}"
    assert done["rescued"] and out == b, f"the final write adopted B: {out}"
    kept = sorted(p.name for p in on_drive(a).parent.iterdir())
    assert kept == [done["b"]], f"exactly one rescue exists: {kept}"
    assert code == 0, err
    assert out == b, f"the final write named {out}, the staged rescue is {b}"
    assert "另存" in err, err
    assert not on_drive(a).exists(), "the deleted one is not pushed back"
    assert on_drive(b).joinpath("session.md").is_file(), "the adopted rescue went up"


def test_a_rescue_the_uploader_remembered_carries_the_rest_of_the_run(claude_lab, capsys, monkeypatch):
    """The e2e's interleaving (sync-8c5d87a-rescue): mid-run the uploader rescues the
    version A has into B - on Drive, remembered, out of the outbox - and the agent then
    says nothing more. The rounds after it and the last write-back still have to move
    to B, not keep resolving to A until the end.

    The rescue runs in a process of its own, the way the detached uploader does: its
    `remember` reaches the index from outside this process. The scripted fake waits
    for four rounds, so several empty rounds and the final write follow the rescue.
    """
    a = _import_claude(capsys)
    ulid = a.split(":")[1]
    _script(claude_lab, monkeypatch, "append:ZZ 第 1 次發言" + ",wait-sync" * 4 + ",exit")
    real_round = cli._periodic_write
    done = {"rescued": False, "tags": [], "pending": []}

    def round_then_rescue(run_, agent):
        real_round(run_, agent)
        done["tags"].append(run_.target)
        done["pending"].append(run_.pending.name if run_.pending else None)
        if done["rescued"] or not run_.wrote:
            return
        done["rescued"] = True
        hdr = store.Index(paths()).header(ulid)
        raw = (paths().mirror / ulid / store.raw_name(h.agora_of(hdr)["raw"])).read_bytes()
        body = (paths().mirror / ulid / "session.md").read_text(encoding="utf-8")
        store.stage(paths(), hdr, body, raw, update=True, kind="continue")   # the third round's entry
        shutil.rmtree(on_drive(a))                     # another machine deleted A
        subprocess.run([sys.executable, "-m", "agora.background"],             # the uploader, its own process
                       env=dict(os.environ), check=True)

    monkeypatch.setattr(cli, "_periodic_write", round_then_rescue)
    code, out, err = _continue_claude(capsys, claude_lab, a)

    assert done["rescued"]
    kept = _extra_sessions(a)
    assert len(kept) == 1, f"exactly one rescue: {[k['id'] for k in kept]}"
    b = kept[0]["id"]
    assert code == 0, err
    assert out == b, f"the final write named {out}, the rescue is {b}"
    assert done["tags"][-1] == b, f"the quiet rounds stay on {done['tags']}, the rescue is {b}"
    assert done["pending"][-1] == f"{b.split(':')[1]}.json", \
        f"the pending record followed the rescue: {done['pending']}"
    log_lines = (paths().state / "continue.log").read_text(encoding="utf-8").splitlines()
    move_idx = next((i for i, l in enumerate(log_lines) if f"之前已另存成 {b}" in l), None)
    assert move_idx is not None, f"move note was logged in continue.log: {log_lines}"
    quiet_after = [l for l in log_lines[move_idx:] if "定期寫回：沒有新內容" in l]
    assert quiet_after, f"there are quiet rounds after rescue in continue.log: {log_lines}"
    assert all(b in l for l in quiet_after), f"quiet round prefixes followed rescue to {b}: {quiet_after}"


def test_final_write_waits_for_inflight_uploader_to_adopt_rescue(claude_lab, capsys, monkeypatch, tmp_path, clean_subprocesses):
    """If the agent exits while the outbox entry for run.target is in flight and the uploader
    is rescuing it into B, the final write must wait for it to settle and adopt B,
    instead of prematurely minting a duplicate rescue or returning A.

    The result alone does not say who made the rescue (issue #538): the final write's
    own mint (`cli.py:1550`, 「這次的對話另存成 B」) leaves exactly one rescue too, so the
    check below asks for `store.py:2486`'s 「X 已被別台刪除，這次的修改存成了 B」 - a line
    only an uploader prints, in its stderr or in upload.log."""
    monkeypatch.delenv("AGORA_UPLOAD", raising=False)
    a = _import_claude(capsys)
    ulid = a.split(":")[1]
    release = tmp_path / "uploader-started"
    # `wait-file`, not `wait-sync`: under load the first round can land before the fake
    # has appended (it imports the claude adapter first), and then the only round before
    # the agent leaves is a quiet one - the round this test stages from never happens.
    # The hook touches the file once it has staged and started the uploader, so the
    # agent leaves only after the in-flight uploader the final write must wait for exists.
    _script(claude_lab, monkeypatch, f"append:ZZ 第 1 次發言,wait-file:{release},exit")
    monkeypatch.setenv("FAKE_SYNC_TIMEOUT", "60")
    real_round = cli._periodic_write
    done = {"staged": False}

    def round_then_delay_uploader(run_, agent):
        real_round(run_, agent)
        if done["staged"] or not run_.wrote:
            return
        done["staged"] = True
        hdr = store.Index(paths()).header(ulid)
        raw = (paths().mirror / ulid / store.raw_name(h.agora_of(hdr)["raw"])).read_bytes()
        body = (paths().mirror / ulid / "session.md").read_text(encoding="utf-8")
        # Nothing may be uploading A while it is staged and deleted on Drive. `_wait_spawned`
        # covers the uploaders this process started (the import's, and the one
        # `_periodic_write` starts after a quiet round); the round child's own uploader lives
        # in that child, so only the upload lock `_wait_for` looks at is visible for it. One
        # that slips that check finds A gone after the delete below and rescues it anyway -
        # still the uploader's rescue this test asks for (issue #538).
        _wait_spawned([p for p in clean_subprocesses if "agora.background" in p.args],
                      "uploaders before staging")
        _wait_for(lambda: not store.uploader_is_running(paths()), what="no uploader before staging")
        store.stage(paths(), hdr, body, raw, update=True, kind="continue")
        shutil.rmtree(on_drive(a), ignore_errors=True)   # another machine deleted A, before any uploader

        def delayed_uploader():
            # Started only after the deletion, so every uploader from here on finds A gone
            # and rescues it - there is no order in which one uploads A first.
            done["uploader"] = subprocess.run(
                [sys.executable, "-m", "agora.background"], env=dict(os.environ),
                capture_output=True, text=True)

        t = threading.Thread(target=delayed_uploader, daemon=True)
        done["thread"] = t
        t.start()
        release.touch()      # staged, deleted, uploader in flight: the agent may leave

    monkeypatch.setattr(cli, "_periodic_write", round_then_delay_uploader)
    code, out, err = _continue_claude(capsys, claude_lab, a)
    assert done["staged"]
    done["thread"].join(timeout=30.0)
    assert not done["thread"].is_alive(), "the uploader thread did not finish"
    _wait_for(lambda: not store.uploader_is_running(paths()), timeout=10.0, what="uploader finished")
    kept = _extra_sessions(a)
    assert len(kept) == 1, f"exactly one rescue: {[k['id'] for k in kept]}"
    b = kept[0]["id"]
    assert code == 0, err
    assert out == b, f"out was {out}, expected {b}"
    assert "另存" in err, err
    uploader = done["uploader"]
    assert uploader.returncode == 0, uploader.stderr
    try:
        upload_log = (paths().state / "upload.log").read_text(encoding="utf-8")
    except OSError:
        upload_log = ""
    # Only an uploader says this (`store._rescue_deleted`, store.py:2486); a mint of the
    # final write says 「這次的對話另存成」 (cli.py:1550) and leaves the uploader quiet.
    rescue_notice = f"{ulid} 已被別台刪除，這次的修改存成了 {b.split(':')[1]}"
    uploader_output = f"{uploader.stdout}{uploader.stderr}{upload_log}"
    assert rescue_notice in uploader_output, \
        f"the uploader must have made the rescue, not the final write: {rescue_notice}\n{uploader_output}"


def test_final_write_does_not_block_full_timeout_on_normal_upload_or_offline(claude_lab, capsys, monkeypatch, clean_subprocesses):
    """Review M1 / item 6: _wait_target_settled does not block for the 15s timeout:
    1. when A's upload is normal, it returns as soon as A leaves waiting_ulids;
    2. when offline (copy fails), the uploader stops and it returns quickly leaving entry in outbox.

    What is measured is the seconds the settle itself sleeps, not the whole
    run's wall clock: under load agent startup and rounds alone can exceed any
    whole-run bound, and the test was reading the scheduler instead of the
    behaviour. A full-timeout block sleeps ~15 s; a legitimate settle sleeps
    ~0 s (normal) or ~2 s (the offline fallback).

    Each part waits for the uploaders it started to really have exited (the
    `clean_subprocesses` Popens), not for the upload lock to be free: a check
    of the lock passes while a just-spawned uploader is still starting, and an
    uploader spawned before the failure exists uploads the very entry part 2
    is about (issue #60).
    """
    monkeypatch.delenv("AGORA_UPLOAD", raising=False)
    settled_sleeps: list[float] = []
    real_wait = cli._wait_target_settled

    def counting_wait(paths_, run_):
        seen: list[float] = []
        real_sleep = time.sleep

        def spy(seconds):
            seen.append(seconds)
            return real_sleep(seconds)

        with mock.patch.object(time, "sleep", spy):
            real_wait(paths_, run_)
        settled_sleeps.append(sum(seen))
    monkeypatch.setattr(cli, "_wait_target_settled", counting_wait)

    # 1. Normal upload: detached uploader finishes and A leaves outbox well under 15s
    a = _import_claude(capsys)
    _script(claude_lab, monkeypatch, "append:ZZ 正常上傳,wait-sync,exit")
    code, out, err = _continue_claude(capsys, claude_lab, a)
    assert code == 0, err
    assert out == a
    assert settled_sleeps[-1] < 10.0, f"the settle slept {settled_sleeps[-1]}s on a normal upload"
    _wait_spawned(clean_subprocesses, "part 1 uploader")

    # 2. Offline / copy failure: uploader fails and stops, returns quickly without hanging for 15s
    a2 = _import_claude(capsys)
    # The import's uploader was spawned before the failure exists: wait for its process
    # to end, or it can still be starting when the round below stages the update and,
    # without the injected failure, upload exactly the entry this part is about.
    _wait_spawned(clean_subprocesses, "the import's uploader")
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copy")
    _script(claude_lab, monkeypatch, "append:ZZ 離線失敗,wait-sync,exit")
    code, out, err = _continue_claude(capsys, claude_lab, a2)
    assert out == a2
    assert settled_sleeps[-1] < 10.0, f"the settle slept {settled_sleeps[-1]}s while offline"
    assert a2.split(":")[1] in store.outbox_ulids(paths()), "unsent entry remains in outbox"
    _wait_spawned(clean_subprocesses, "part 2 uploaders")
    assert len(settled_sleeps) == 2, f"each part settles once: {settled_sleeps}"


def test_subprocess_mid_run_rescue_interleaving(claude_lab, capsys, monkeypatch, tmp_path, clean_subprocesses):
    """The e2e's interleaving in a subprocess: mid-run the uploader rescues A into B,
    followed by quiet rounds and the final write. Terminal output must name B.

    The run is held at `wait-file` until the deletion is in, so "mid-run" is by
    construction: waiting for sentence 2 on Drive alone raced the run - the sentence
    reaches Drive only via the detached uploader, and under load the run could finish
    (and name A) before the test got to delete anything, leaving nothing to rescue
    (issue #60).
    """
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    a = _import_claude(capsys)
    monkeypatch.delenv("AGORA_UPLOAD", raising=False)

    release = tmp_path / "deletion-done"
    _script(claude_lab, monkeypatch,
            f"append:ZZ 第 1 句,wait-sync,append:ZZ 第 2 句,wait-sync,"
            f"wait-file:{release},append:ZZ 第 3 句,wait-sync,exit")
    terminal = tmp_path / "terminal.txt"
    fd = os.open(terminal, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    env = dict(os.environ)
    env["FAKE_RCLONE_DELAY"] = "0.2"
    proc = subprocess.Popen(
        [sys.executable, "-m", "agora.cli", "continue", "session", a, "--agent", "claude",
         "--dir", str(claude_lab["work"]), "--sync-period", "0.01"],
        stdout=fd, stderr=fd, stdin=subprocess.DEVNULL, env=env,
        cwd=str(tmp_path))
    # Wait for the second sentence to reach Drive
    _wait_for(lambda: on_drive(a).joinpath("session.md").is_file() and
                      "ZZ 第 2 句" in (on_drive(a) / "session.md").read_text(encoding="utf-8"),
              timeout=20.0, what="sentence 2 on drive")
    # Delete A on Drive, then let the run go on: from here on it works on a session
    # that is already gone, and it is still running.
    shutil.rmtree(on_drive(a), ignore_errors=True)
    release.touch()
    assert proc.wait(timeout=60) == 0
    os.close(fd)
    # The rescue may be the uploader's (a process of the child's, not ours to wait on):
    # wait for it to be indexed, and only then read the run's own answer.
    _wait_for(lambda: len(_extra_sessions(a)) >= 1, timeout=30.0, what="the rescue of A")
    _wait_for(lambda: not store.uploader_is_running(paths()), timeout=10.0, what="subprocess uploader finished")
    text = terminal.read_text(encoding="utf-8")
    last_line = [l.strip() for l in text.splitlines() if l.strip().startswith("agora:")][-1]
    kept = _extra_sessions(a)
    assert len(kept) == 1, f"extra sessions: {[k['id'] for k in kept]}, text={text}"
    b = kept[0]["id"]
    assert last_line == b, f"printed {last_line}, rescue is {b}, text={text}"


# --- the staged rescue's own rules (review L1, L2) ----------------------------------

def _record(a: str, source_id: str = "ses_a") -> dict:
    """The pending record a continue of A would hold."""
    return {"agora_id": a, "agent": "opencode", "dir": "/tmp",
            "agent_session_id": source_id, "parent": {"id": a, "raw_md5": (h.agora_of(header_of(a) or {}).get("raw") or {}).get("md5")}}


def _stage_rescue(a: str, *, new_id: str | None = None, parents: list | None = None,
                  source_id: str = "ses_a") -> str:
    """An uploader's rescue of A as it is between `stage` and `remember`: in the outbox."""
    ulid = a.split(":")[1]
    hdr = copy.deepcopy(store.Index(paths()).header(ulid))
    new = new_id or h.new_ulid()
    hdr["id"] = f"agora:{new}"
    agora = h.agora_of(hdr)
    agora["relation"] = "continue"
    agora["parents"] = [{"id": a}] if parents is None else parents
    agora["source"] = {"agent": "opencode", "session_id": source_id}
    raw = (paths().mirror / ulid / store.raw_name(agora["raw"])).read_bytes()
    store.stage(paths(), hdr, "ZZ 另存的話", raw)
    return new


def test_the_newest_staged_rescue_wins(env, capsys):
    """design P3: rescues of the same conversation are a chain, and the newest one is
    where the work is - the same rule the index path already applies."""
    _, a, _ = _import(capsys)
    older, newer = sorted([h.new_ulid(), h.new_ulid()])
    _stage_rescue(a, new_id=newer)      # newest first: "first found wins" has to be red too
    _stage_rescue(a, new_id=older)

    found = cli._staged_as(paths(), _record(a), a.split(":")[1])

    assert found is not None and found[0] == newer, \
        f"the newer staged rescue wins: {found and found[0]}"


def test_a_staged_rescue_of_another_target_is_not_adopted(env, capsys):
    """The three marks hold together: the same relation and source out of a *different*
    branch of that agent session is not this target's rescue."""
    _, a, _ = _import(capsys)
    _stage_rescue(a, parents=[{"id": f"agora:{h.new_ulid()}"}])

    found = cli._staged_as(paths(), _record(a), a.split(":")[1])

    assert found is None, "parents have to name the target this run is resolving"


def test_a_staged_rescue_set_aside_as_done_is_adopted(env, capsys):
    """An uploader comparing the rescue has it as `.done-<ULID>` right then - or died
    between the rename and the compare: the resolver reads it where it lies."""
    _, a, _ = _import(capsys)
    b = _stage_rescue(a)
    shutil.move(str(paths().outbox / b), str(paths().outbox / f".done-{b}"))

    found = cli._staged_as(paths(), _record(a), a.split(":")[1])

    assert found is not None and found[0] == b


def test_an_unreadable_outbox_entry_does_not_stop_the_staged_rescue(env, capsys):
    """One broken entry is not the round's end (the uploader's own rule): the resolver
    reads past it and still finds the rescue that is readable."""
    _, a, _ = _import(capsys)
    broken = paths().outbox / "01K6BADBADBADBADBADBADBADD"
    broken.mkdir(parents=True)
    (broken / "session.md").write_text("這不是一份文件", encoding="utf-8")
    b = _stage_rescue(a)

    found = cli._staged_as(paths(), _record(a), a.split(":")[1])

    assert found is not None and found[0] == b, "the readable rescue is still found"


def test_a_periodic_write_adopts_a_staged_rescue(env, capsys):
    """`check_drive=False` must not make the staged rescue invisible: the periodic
    round resolves the target the same way, so it does not read the work as A's."""
    _, a, _ = _import(capsys)
    b = _stage_rescue(a)
    run_obj = cli._Run(paths(), _record(a))

    saved, target, _note = cli._write_one(paths(), run_obj, None,
                                          cli.load_agent("opencode"), check_drive=False)

    assert saved is None, "nothing new: the adopted rescue is not written twice"
    assert target == f"agora:{b}"


def test_a_rescue_with_broken_parents_does_not_break_the_final_write(env, capsys):
    """`h.validate` does not look inside `parents`, so a header can carry a non-dict
    there: it has to read as "not this run's rescue", not as an AttributeError out of
    the final write (review L1). A is gone, so the work still gets a rescue of its own."""
    _, a, _ = _import(capsys)
    broken = _stage_rescue(a, parents=[f"agora:{h.new_ulid()}"])
    shutil.rmtree(on_drive(a))                     # A is gone from Drive
    run_obj = cli._Run(paths(), _record(a))

    saved, target, _note = cli._write_one(paths(), run_obj, None,
                                          cli.load_agent("opencode"), check_drive=True)

    assert target != f"agora:{broken}", "a malformed parents list is not adopted"
    assert saved is not None and saved[0] == target, "the work is still rescued"
    assert [p["id"] for p in h.agora_of(header_of(target))["parents"]] == [a]


def test_an_offline_deletion_is_adopted_once_the_uploader_frees_it(env, capsys, monkeypatch, tmp_path):
    """Scenario「離線期間被刪」: while Drive cannot be listed the rounds stage updates; when
    the line is back the uploader rescues once, and the following round adopts it."""
    env.gate = tmp_path / "agent-may-end"
    _, a, _ = _import(capsys)
    staged = _stage_spy(monkeypatch)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")     # offline: no listing, no rescue
    real_round = cli._periodic_write
    rounds = {"n": 0}
    round_targets = []         # per round: the ids that round staged, i.e. the target it wrote to
    shell_targets = []         # per round: the target the outer shell follows after the round
    alive_when_written = []    # per round: the agent had not been let go yet (the gate is what ends it)

    def online_and_delete_on_second(run_, agent):
        rounds["n"] += 1
        if rounds["n"] == 2:
            monkeypatch.delenv("FAKE_RCLONE_FAIL")
            shutil.rmtree(on_drive(a))
        before = len(staged)
        real_round(run_, agent)
        round_targets.append({hdr_id for hdr_id, _body in staged[before:]})
        shell_targets.append(run_.target)
        alive_when_written.append(not env.gate.exists())
        if rounds["n"] == 3:                   # one round after the deletion has adopted it
            env.gate.touch()
    monkeypatch.setattr(cli, "_periodic_write", online_and_delete_on_second)

    code, out, err = _continue(capsys, a)

    assert env.gate.exists(), "the gate opens only after round three; the agent must not end on its own cap"
    assert rounds["n"] >= 3
    assert len(alive_when_written) >= 3, f"round three never ran: {alive_when_written}"
    assert alive_when_written[2], "round three wrote after the agent had been let go"
    kept = _extra_sessions(a)
    assert len(kept) == 1, f"the uploader and the foreground must agree on one: {[k['id'] for k in kept]}"
    assert kept[0]["id"] == out and [p["id"] for p in h.agora_of(kept[0])["parents"]] == [a]
    # the rescue is adopted by a round, not only by the final write: round three
    # (the one after the deletion) stages into the rescued session, not the gone one
    assert round_targets[2] == {out}, f"round three must write the rescued session: {round_targets}"
    # and the shell follows the rescue: after round three its target is the rescued session
    # (the round child's own copy is not enough - `_apply_diff` has to bring it back)
    assert shell_targets[0] == a and shell_targets[2] == out, f"shell targets: {shell_targets}"
    assert f"ZZ 第 {env.collects} 次發言" in document_of(out)
    assert not on_drive(a).exists()


def test_a_failed_round_is_counted_and_named(env, capsys, monkeypatch, tmp_path):
    """Scenario「不弄亂畫面」 (the count half): a round whose upload does not get through is
    counted, the agent is not disturbed, and the end says where the log is."""
    env.gate = tmp_path / "agent-may-end"
    _, a, _ = _import(capsys)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copyto")
    real_round = cli._periodic_write
    rounds = []

    def open_after_one_round(run_, agent):
        if rounds:
            return                             # the count is exact: later rounds do nothing
        rounds.append(1)
        real_round(run_, agent)
        env.gate.touch()                       # the agent may end: "failed 1 times" counts this round only
    monkeypatch.setattr(cli, "_periodic_write", open_after_one_round)

    # The count no longer depends on the period: only the first round does anything. The
    # longer period is a margin so the agent is still there when that round is due.
    code, out, err = _continue(capsys, a, "--sync-period", "0.02")

    assert env.gate.exists(), "the gate opens only after the round; the agent must not end on its own cap"
    assert code == cli.EXIT_IN_OUTBOX
    assert "定期寫回失敗 1 次" in err and str(paths().state / cli.CONTINUE_LOG) in err
    assert "定期寫回：已寫回" in log_text() and "上傳失敗" in log_text()
    assert "接著" not in err, "the round's own words do not reach the terminal"


def test_sync_period_zero_turns_the_loop_off(env, capsys):
    """Scenario「不自動同步」: only the final write-back runs - no log at all."""
    env.sleep = 0.4
    _, a, _ = _import(capsys)

    code, out, _ = run(capsys, "continue", "session", a, "--agent", "opencode",
                       "--dir", "/tmp", "--sync-period", "0")

    assert code == 0 and out == a
    assert "ZZ 第 1 次發言" in document_of(a)
    assert "沒有新內容" not in log_text() and not (paths().state / cli.CONTINUE_LOG).exists()


@pytest.mark.parametrize("given", ["-1", "-0.5", "abc", "", "nan", "inf"])
def test_a_bad_period_is_refused_before_the_agent(env, capsys, given):
    """Scenario「不合法的間隔」: exit 1, no agent, and nothing staged."""
    _, a, _ = _import(capsys)
    before = document_of(a)

    code, out, err = _continue(capsys, a, "--sync-period", given)

    assert code == cli.EXIT_INPUT and out == "" and "--sync-period" in err
    assert not env.launched, "the agent was never opened"
    assert document_of(a) == before


def test_the_interval_has_a_floor():
    """A period so small it rounds to zero still waits a tenth of a second, so the loop
    cannot spin."""
    assert cli._sync_interval_seconds(type("A", (), {"sync_period": "0.0001"})()) == cli.SYNC_MINIMUM_SECONDS
    assert cli._sync_interval_seconds(type("A", (), {"sync_period": None})()) == 300.0
    assert cli._sync_interval_seconds(type("A", (), {"sync_period": "0.5"})()) == 30.0


def test_an_exception_waits_for_the_agent_before_it_leaves(env, capsys, monkeypatch, tmp_path):
    """P9a: `subprocess.run` used to kill the child and take the terminal; with Popen we
    decide. An exception in the loop never leaves while the agent is alive: it waits for
    it to finish first, then goes."""
    marker = tmp_path / "agent-finished"
    env.gate = tmp_path / "agent-may-end"
    _, a, _ = _import(capsys)
    # the agent's whole life: held by the gate, then it finishes (touches the marker)
    launch_argv = ["/bin/sh", "-c", 'i=0; while [ ! -e "$1" ] && [ $i -lt 2400 ]; do sleep 0.05; i=$((i+1)); done; touch "$2"',
                   "agent", str(env.gate), str(marker)]

    def start_native(raw, workdir):
        launch = SyncAgent.start_native(env, raw, workdir)
        launch.argv = launch_argv
        return launch

    monkeypatch.setattr(env, "start_native", start_native)

    def boom(run_, agent):
        env.gate.touch()                       # the agent may finish now; this round still breaks
        raise RuntimeError("the round itself broke")

    monkeypatch.setattr(cli, "_periodic_write", boom)
    code, out, err = _continue(capsys, a)

    assert env.gate.exists(), "the round has to have run while the agent was alive"
    assert code == cli.EXIT_ERROR and "非預期" in err
    assert marker.exists(), "agora left before the agent it started had finished"


def test_the_redirect_is_put_back_when_the_agent_is_done(env, capsys, monkeypatch):
    """The interactive mode calls cli.main in its own process (`tui.outside`), so the
    redirect covers the whole process while it lasts. It has to be gone afterwards, or
    the TUI's own painting would land in continue.log (design「不弄亂 agent 的畫面」)."""
    import sys as _sys
    env.sleep = 0.5
    _, a, _ = _import(capsys)
    stdout_before, stderr_before = _sys.stdout, _sys.stderr

    code, out, _ = _continue(capsys, a)

    assert code == 0 and out == a
    assert _sys.stdout is stdout_before and _sys.stderr is stderr_before


# --- a fork's own session, offline -------------------------------------------------

def test_an_offline_fork_keeps_writing_to_itself(claude_lab, capsys, monkeypatch, tmp_path):
    """The fork's session is unconfirmed from the start; rounds write to it and the
    uploader's "Drive never had it" rule keeps every version new (continue-fork F1).

    The agent is scripted, not slept: every wait-sync releases on a round's log line,
    so the run holds the terminal across write-backs however slow the machine is -
    a fixed sleep can end before a round ever runs under load."""
    a = _import_claude(capsys)
    _script(claude_lab, monkeypatch, "append:ZZ 第 1 次發言,wait-sync,wait-sync,exit")
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copy")
    terminal = tmp_path / "terminal.txt"
    fd = os.open(terminal, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "agora.cli", "continue", "session", a, "--agent", "claude",
             "--dir", str(claude_lab["work"]), "--sync-period", SECONDS, "--fork"],
            stdout=fd, stderr=fd, stdin=subprocess.DEVNULL, env=dict(os.environ),
            cwd=str(tmp_path))
        assert proc.wait(timeout=120) == cli.EXIT_IN_OUTBOX
    finally:
        os.close(fd)

    text = terminal.read_text(encoding="utf-8")
    ids = [t for t in text.split() if t.startswith("agora:") and len(t) == len("agora:") + 26]
    assert ids, "the fork printed no agora id"
    b = ids[0]
    assert b != a
    assert "FAKE-AGENT-ERROR" not in text, text[-500:]
    assert "ZZ 第 1 次發言" in document_of(b), "a round wrote the fork while offline"
    # N2: stdout's id is the fork itself, not a session rescued later - and no second
    # new session exists anywhere, not even one that never reached Drive. Drive alone
    # cannot say this: while the copies fail, neither B nor a rescue of it is up there.
    hdr_b = header_of(b)
    assert h.agora_of(hdr_b)["relation"] == "fork", "stdout 印的就該是 fork 出來的 B"
    assert [p["id"] for p in h.agora_of(hdr_b)["parents"]] == [a]
    others = _extra_sessions(a)
    assert [hdr["id"] for hdr in others] == [b], "index 裡只有 A 和 B，沒有第二個新 Session"
    assert not [hdr for hdr in others if h.agora_of(hdr).get("relation") == "continue"], \
        "B 沒有被另存成 continue"
    monkeypatch.delenv("FAKE_RCLONE_FAIL")
    assert store.upload_batch(store.Drive(paths()), paths()) == []
    kept = sorted(p.name for p in (Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions").iterdir())
    assert kept == sorted({a.split(":")[1], b.split(":")[1]}), "the fork itself, nothing rescued"
    assert "ZZ 第 1 次發言" in on_drive(b).joinpath("session.md").read_text(encoding="utf-8")


def test_a_periodic_round_uploads_while_the_agent_is_still_running(env, capsys, monkeypatch, clean_subprocesses):
    """The e2e progress shape, detached: one periodic round over a confirmed session,
    and the new sentence is on Drive without the agent having left. No agent process
    runs here at all - that is the point: the round stages, the background sends,
    and Drive has it on its own."""
    monkeypatch.delenv("AGORA_UPLOAD", raising=False)   # detached, like the e2e
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    # The import spawned its own detached uploader, and waiting on the upload lock is
    # not enough: a just-spawned one has not taken it yet. Wait for that process to end
    # (the `clean_subprocesses` spy has it), or it and the in-process batch below race
    # over the same outbox (issue #69, the same shape #60 fixed in final-write).
    _wait_spawned(clean_subprocesses, "the import's uploader")
    assert store.upload_batch(store.Drive(paths()), paths()) == []
    record = {"agora_id": a, "agent": "opencode", "dir": "/tmp",
              "agent_session_id": "ses_a", "parent": {"id": a, "raw_md5": h.agora_of(header_of(a))["raw"]["md5"]}}
    run_obj = cli._Run(paths(), record)

    cli._periodic_write(run_obj, cli.load_agent("opencode"))

    doc = Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions" / ulid / "session.md"
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        try:
            if "ZZ 第 1 次發言" in doc.read_text(encoding="utf-8"):
                _wait_for(lambda: not store.uploader_is_running(paths()), timeout=10.0, what="uploader finished")
                return
        except OSError:
            pass
        time.sleep(0.2)
    raise AssertionError("定期寫回一次之後，Drive 上還沒有第一句")


# --- the second continue on the same session --------------------------------------

def test_a_foreground_rescue_clears_the_old_target_out_of_the_outbox(env, capsys, monkeypatch):
    """T1b / R6: the round that rescues X into Y takes X's outbox entry with it -
    otherwise the next upload meets「.update 而 Drive 沒有」again and saves a second
    session Y2 out of the same work.

    The run speaks with a session of its own (ses_b), not X's source (ses_a), so the
    uploader cannot adopt Y as X's rescue the way it does when the two match - this
    is the common first-rescue shape, and without the cleanup it mints Y2."""
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    hdr = header_of(a)
    raw = (paths().mirror / ulid / store.raw_name(h.agora_of(hdr)["raw"])).read_bytes()
    body = document_of(a).split("\n---\n", 1)[1]
    store.stage(paths(), hdr, body, raw, update=True, kind="continue")   # queued .update
    import shutil
    shutil.rmtree(on_drive(a))              # another machine deletes it
    env.sessions["ses_b"] = ["另一段對話", "好"]
    record = {"agora_id": a, "agent": "opencode", "dir": "/tmp",
              "agent_session_id": "ses_b", "parent": {"id": a, "raw_md5": h.agora_of(hdr)["raw"]["md5"]}}
    run_obj = cli._Run(paths(), record)
    exported = cli.load_agent("opencode").export("ses_b")

    saved, target, _note = cli._write_one(paths(), run_obj, exported,
                                          cli.load_agent("opencode"), check_drive=True)

    assert saved is not None and target != a, "the work moved to a session of its own"
    assert [p["id"] for p in h.agora_of(header_of(target))["parents"]] == [a]
    assert h.agora_of(header_of(target))["source"]["session_id"] == "ses_b"
    assert not (paths().outbox / ulid).exists(), "the rescued entry goes with the rescue"
    for prefix in (".done-", ".old-", ".tmp-"):
        assert not (paths().outbox / f"{prefix}{ulid}").exists(), \
            f"the rescue takes {prefix}{ulid} too"
    left = store.upload_batch(store.Drive(paths()), paths())
    names = sorted(p.name for p in (Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions").iterdir())
    assert left == [] and names == [target.split(":")[1]], f"one rescue, not two: {names}"


def _locked(err: str, agora_id: str) -> None:
    """The #54 shape, as a caller reads it: the fixed line, then the explanation."""
    lines = err.splitlines()
    assert f"agora-locked {agora_id}" in lines, err
    i = lines.index(f"agora-locked {agora_id}")
    assert lines[i + 1].startswith("[agora] ") and "正在接續中" in lines[i + 1], err
    assert "要分岔請用 --fork" in lines[i + 1], err


HOLDER = ("import fcntl, sys, time; f = open(sys.argv[1]);"
          " fcntl.flock(f, fcntl.LOCK_EX); time.sleep(30)")


def _hold_lock(pending_file):
    """A process of its own holding a pending record's flock, like test_tui.py's."""
    return subprocess.Popen([sys.executable, "-c", HOLDER, str(pending_file)])


def _release(holder):
    if holder is not None:
        holder.terminate()
        holder.wait(timeout=10)


def test_the_locked_refusal_says_who_is_continuing(env, capsys):
    """#90: the explanation after the fixed line names the agent, the directory and when
    it started - from the winner's own pending record, and nothing else from it."""
    _, a, _ = _import(capsys)
    record = {"agora_id": a, "agent": "claude", "agent_session_id": "ses_secret",
              "dir": str(Path.home() / "proj"), "before_count": 0,
              "parent": {"id": a, "raw_md5": None}, "started_at": "2026-10-18T05:01:00Z",
              "header_updates": {"title": "私人標題"}}
    _, lock = cli._write_pending(paths(), record)
    try:
        code, out, err = _continue(capsys, a)
    finally:
        lock.close()
    assert code == cli.EXIT_LOCKED and out == ""
    _locked(err, a)                       # the fixed line and exit 4 are untouched
    line = err.splitlines()[err.splitlines().index(f"agora-locked {a}") + 1]
    assert "agent claude" in line and "目錄 ~/proj" in line and "從 2026-10-18T05:01:00Z 開始" in line
    assert "ses_secret" not in err and "私人標題" not in err, "only agent, dir and start time go out"


def test_a_second_continue_is_refused_while_the_first_still_holds_the_lock(env, capsys):
    """Scenario「同一台機器再接續一次」: the pending lock is the answer, not the file.

    #54: the refusal is its own signal - `EXIT_LOCKED` with `agora-locked <id>` first -
    and not the exit 1 of an input error.
    """
    _, a, _ = _import(capsys)
    record = {"agora_id": a, "agent": "opencode", "agent_session_id": "ses_x", "dir": "/tmp",
              "before_count": 0, "parent": {"id": a, "raw_md5": None}}
    path, lock = cli._write_pending(paths(), record)
    before = path.read_bytes()
    try:
        code, out, err = _continue(capsys, a)
        assert code == cli.EXIT_LOCKED == 4 and out == ""    # 4 is the number the caller sees
        _locked(err, a)
        assert not env.launched
    finally:
        lock.close()

    # Nobody holds it any more: the record is stale, and its finish cannot save it here (its
    # agent session is not in this fake agent). #608 C-4: refused with exit 2, not continued
    # over it - the record is left as it was. (Before #608 this continued and overwrote it.)
    code, out, err = _continue(capsys, a)
    assert code == cli.EXIT_ERROR == 2 and out == "", err
    assert err.splitlines()[-1].startswith(f"[agora] session {a} 有中斷的接續還沒補存，先不開啟（原因："), err
    assert not env.launched
    assert path.read_bytes() == before


def test_a_lock_held_by_another_process_is_seen_without_any_mocking(env, capsys):
    """#54 scenario with a real lock: `store.continuing` asks the record's own flock, so
    a second continue in another process is refused even though the record is only a file
    to everyone else."""
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    paths().pending.mkdir(parents=True, exist_ok=True)
    pending_file = paths().pending / f"{ulid}.json"
    pending_file.write_text("{}", encoding="utf-8")
    holder = _hold_lock(pending_file)
    try:
        _wait_for(lambda: store.continuing(paths(), ulid), what="the other process to lock it")
        code, out, err = _continue(capsys, a)
        assert code == cli.EXIT_LOCKED == 4 and out == ""    # 4 is the number the caller sees
        _locked(err, a)
        assert not env.launched, "the agent must not be opened"
    finally:
        _release(holder)


def _lock_appears_mid_preparation(env, monkeypatch, target: Path, content, holder: dict):
    """Make another run take `target`'s lock after the early check, mid-preparation.

    The window between the early check and `_write_pending` is real: the agent session
    is prepared there, and the pending record has not been written yet. The first check
    cannot see a lock that arrives in between; the one that counts is inside
    `_write_pending`. The fake agent is the seam - its `start_native` runs exactly there.
    """
    start_native = type(env).start_native

    def hook(self, raw, workdir, **kwargs):
        target.parent.mkdir(parents=True, exist_ok=True)
        if content is not None:
            target.write_text(content, encoding="utf-8")
        holder["proc"] = _hold_lock(target)       # a process of its own takes the lock
        _wait_for(lambda: _held_by_somebody(target), what=f"the lock on {target.name}")
        return start_native(self, raw, workdir, **kwargs)

    monkeypatch.setattr(type(env), "start_native", hook)


def _held_by_somebody(path: Path) -> bool:
    """Whether another process holds `path`'s flock (ours would fail)."""
    if not path.exists():
        return False
    with open(path) as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
    return False


def test_a_continue_that_loses_the_lock_race_exits_locked(env, capsys, monkeypatch):
    """#54: the other run got its pending record in place while this one prepared.

    The loser writes nothing: the winner's record stays as it was, and no tmp is left
    behind for the winner to trip over.
    """
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    pending_file = paths().pending / f"{ulid}.json"
    holder = {}
    _lock_appears_mid_preparation(env, monkeypatch, pending_file, "{}", holder)
    try:
        code, out, err = _continue(capsys, a)
        assert code == cli.EXIT_LOCKED == 4 and out == ""    # 4 is the number the caller sees
        _locked(err, a)
        assert pending_file.read_text(encoding="utf-8") == "{}", "the winner's record was renamed over"
        assert not list(paths().pending.glob("*.json.tmp")), "the loser leaves no tmp behind"
    finally:
        _release(holder.get("proc"))


def test_two_runs_inside_write_pending_at_once_leave_the_record_alone(env, capsys, monkeypatch):
    """#54: the narrowest window - the other run is inside `_write_pending` itself.

    Its record is under `<ULID>.json.tmp`, about to be renamed into place; the lock on
    that name is the only thing saying so, and opening it must not truncate the record
    that is on its way.
    """
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    tmp_file = paths().pending / f"{ulid}.json.tmp"
    other = json.dumps({"agora_id": "agora:01THEOTHER0000000000000000"}, ensure_ascii=False)
    holder = {}
    _lock_appears_mid_preparation(env, monkeypatch, tmp_file, other, holder)
    try:
        code, out, err = _continue(capsys, a)
        assert code == cli.EXIT_LOCKED == 4 and out == ""    # 4 is the number the caller sees
        _locked(err, a)
        assert tmp_file.read_text(encoding="utf-8") == other, "the record being written was truncated"
    finally:
        _release(holder.get("proc"))


def test_a_plain_input_error_is_still_exit_1(env, capsys):
    """#54 changes one refusal only: "cannot be done" keeps the exit code it had."""
    code, out, err = _continue(capsys, "agora:01ZZZZZZZZZZZZZZZZZZZZZZZZ")
    assert code == cli.EXIT_INPUT and out == ""
    assert "agora-locked" not in err


def test_a_fork_is_not_refused_by_a_live_continue(env, capsys):
    """The same-machine rule is about writing one session; a fork writes another."""
    _, a, _ = _import(capsys)
    record = {"agora_id": a, "agent": "opencode", "agent_session_id": "ses_x", "dir": "/tmp",
              "before_count": 0, "parent": {"id": a, "raw_md5": None}}
    path, lock = cli._write_pending(paths(), record)
    try:
        code, out, _ = _continue(capsys, a, "--fork")
        assert code == 0 and out != a
    finally:
        lock.close()


# --- the locked headless continue (#66): no agora-session, no agora-port -----------

HEADLESS_PORT = 51999
HEADLESS_LINES = ("agora-session ", "agora-port ", "agora-agent-session ")


def _continue_headless(capsys, agora_id, *extra):
    return run(capsys, "continue", "session", agora_id, "--agent", "opencode", "--dir", "/tmp",
               "--sync-period", SECONDS, "--headless", "--headless-port", str(HEADLESS_PORT), *extra)


def _no_headless_lines(err: str) -> None:
    """#66: a refused run must not look like a started one to the sidecar - any of
    these lines reads as「它起來了」, so a locked Session must print none of them."""
    for line in err.splitlines():
        assert not line.startswith(HEADLESS_LINES), err


def test_a_headless_continue_refused_early_prints_no_session_or_port(env, capsys):
    """#66: `continue --headless` on a Session another run holds is still #54's refusal.

    The early check in `cmd_continue` runs before `start_native` and before the three
    headless lines, so a locked Session reads exactly like the non-headless case: exit 4,
    the fixed `agora-locked <id>` line, none of `agora-session`/`agora-port`/
    `agora-agent-session`, and no agent opened.
    """
    _, a, _ = _import(capsys)
    record = {"agora_id": a, "agent": "opencode", "agent_session_id": "ses_x", "dir": "/tmp",
              "before_count": 0, "parent": {"id": a, "raw_md5": None}}
    path, lock = cli._write_pending(paths(), record)     # the other run holds it
    try:
        code, out, err = _continue_headless(capsys, a)
        assert code == cli.EXIT_LOCKED == 4 and out == ""
        _locked(err, a)
        _no_headless_lines(err)
        assert env.launched == [] and env.headless_calls == [], "no agent may be opened"
    finally:
        lock.close()


def test_a_headless_continue_that_loses_the_lock_race_prints_no_session_or_port(
    env, capsys, monkeypatch
):
    """#66: the `_write_pending` loser is refused the same way, after the preparation.

    The early check cannot see a lock that arrives while the agent session is being
    prepared; `_write_pending` is what catches it. That is after `start_native` (so the
    fake agent is asked once for a headless launch) but before the three lines and
    before the CLI runs the agent (`subprocess.Popen`), so losing here still means
    exit 4, the fixed line, no headless lines, and no agent process.
    """
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    pending_file = paths().pending / f"{ulid}.json"
    holder = {}
    _lock_appears_mid_preparation(env, monkeypatch, pending_file, "{}", holder)
    started = []
    real_popen = subprocess.Popen

    def recording_popen(argv, *args, **kwargs):
        started.append(list(argv))
        return real_popen(argv, *args, **kwargs)

    monkeypatch.setattr(cli.subprocess, "Popen", recording_popen)
    try:
        code, out, err = _continue_headless(capsys, a)
        assert code == cli.EXIT_LOCKED == 4 and out == ""
        _locked(err, a)
        _no_headless_lines(err)
        assert env.headless_calls == [(True, HEADLESS_PORT)], \
            "the headless agent session was prepared before _write_pending"
        assert not [cmd for cmd in started if cmd and cmd[0] == "sleep"], \
            "the prepared agent must not start once the lock is lost"
    finally:
        _release(holder.get("proc"))


# --- the update decision and the pending file --------------------------------------

def test_a_write_back_while_a_uploader_compares_it_is_an_update(env, capsys, monkeypatch):
    """`never_confirmed` has no exemption while `.done-X` exists: an uploader comparing
    that very id may have found Drive's copy, and the write cannot tell (design P1)."""
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copyto")     # entries stay in the outbox
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    hdr = header_of(a)
    body = document_of(a).split("\n---\n", 1)[1]
    raw = (paths().mirror / ulid / store.raw_name(hdr["agora"]["raw"])).read_bytes()
    cli._save(paths(), hdr, body, raw, update=False)     # a fresh entry, unmarked
    assert not store._is_update(paths().outbox / ulid)

    cli._save(paths(), hdr, body, raw, update=True)      # unmarked, no .done: still new
    assert not store._is_update(paths().outbox / ulid)

    shutil.move(str(paths().outbox / ulid), str(paths().outbox / f".done-{ulid}"))
    cli._save(paths(), hdr, body, raw, update=True)      # compared right now: an update

    assert store._is_update(paths().outbox / ulid)


def test_the_pending_file_follows_the_rescue_and_the_lock_goes_with_it(env, capsys):
    """design「pending」P4: the name moves to the rescued session so `continuing()` and
    `delete` guard the right one; the flock is on the inode, which a rename keeps."""
    import fcntl
    _, a, _ = _import(capsys)
    record = {"agora_id": a, "agent": "opencode", "agent_session_id": "ses_x", "dir": "/tmp",
              "before_count": 0, "parent": {"id": a, "raw_md5": None}}
    path, lock = cli._write_pending(paths(), record)
    run_ = cli._Run(paths(), record, pending=path, lock=lock)
    try:
        note = cli._follow(run_, "agora:01K6RESCUED0000000000000AA")
        assert note and "另存" in note
        moved = paths().pending / "01K6RESCUED0000000000000AA.json"
        assert moved.exists() and not path.exists()
        assert store.continuing(paths(), "01K6RESCUED0000000000000AA"), "the lock followed"
        assert not store.continuing(paths(), a.split(":")[1]), "and the old id is free"
        with open(moved) as f:                    # the same inode is still locked
            with pytest.raises(BlockingIOError):
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        lock.close()


def test_previous_sources_do_not_accumulate_across_rounds(env, capsys, monkeypatch, tmp_path):
    """design P5: one entry per old source, however many rounds write."""
    env.gate = tmp_path / "agent-may-end"
    _, a, _ = _import(capsys)
    env.sessions["ses_launch_old"] = ["舊的", "好"]     # give it something to list once
    real_round = cli._periodic_write
    rounds = {"n": 0}

    def open_after_three_rounds(run_, agent):
        real_round(run_, agent)
        rounds["n"] += 1
        if rounds["n"] == 3:                   # several rounds have each written the source
            env.gate.touch()
    monkeypatch.setattr(cli, "_periodic_write", open_after_three_rounds)

    code, out, _ = _continue(capsys, a)

    assert env.gate.exists(), "the gate opens only after three rounds; the agent must not end on its own cap"
    assert rounds["n"] >= 3, f"the count below means nothing without several rounds: {rounds['n']}"
    assert code == 0
    hdr = header_of(out)
    assert hdr["agora"].get("previous_sources", []).count("opencode:ses_a") <= 1


# --- the terminal belongs to the agent (subprocess, real claude adapter) -----------

def _wrapper(tmp_path, name, target):
    w = tmp_path / name
    w.write_text(f"#!/bin/sh\nexec {sys.executable} {target} \"$@\"\n")
    w.chmod(0o755)
    return w


@pytest.fixture
def claude_lab(tmp_path, monkeypatch):
    """The real claude adapter over a fake CLI, with the fixture session laid out."""
    remote = tmp_path / "remote"
    remote.mkdir()
    rclone = _wrapper(tmp_path, "rclone", FAKE_RCLONE)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(rclone))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    home = Path(os.environ["AGORA_CLAUDE_HOME"])
    work = tmp_path / "proj"
    work.mkdir()
    proj = home / ".claude" / "projects" / C.encode_project_dir(work)
    proj.mkdir(parents=True)
    shutil.copy(CL_FIX / "cl-basic.jsonl", proj / f"{CL_SID}.jsonl")
    monkeypatch.setenv("AGORA_CLAUDE_CMD", str(_wrapper(tmp_path, "claude", FAKE_CLAUDE)))
    monkeypatch.setenv("FAKE_HOME", str(tmp_path / "fh"))
    monkeypatch.setattr(cli, "load_agent", lambda name: C.ADAPTER)
    return {"home": home, "work": work, "remote": remote}


def _script(lab, monkeypatch, steps):
    monkeypatch.setenv("FAKE_AGENT_SCRIPT", steps)
    monkeypatch.setenv("FAKE_SYNC_SIGNAL", str(paths().state / cli.CONTINUE_LOG))


def _import_claude(capsys):
    code, a, err = run(capsys, "import", "session", "--external-session-id", CL_SID,
                       "--agent", "claude")
    assert code == 0, err
    return a


def test_nothing_of_agoras_reaches_the_agents_terminal(claude_lab, capsys, monkeypatch, tmp_path):
    """Scenario「不弄亂畫面」: stdout and stderr share one O_APPEND file, the fake brackets
    its run with markers, and between them there is no agora line - even though a round
    reads a half-written line and another one cannot upload."""
    a = _import_claude(capsys)
    _script(claude_lab, monkeypatch, "append:ZZFD 第一句,wait-sync,partial,wait-sync,wait-sync,exit")
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copyto")     # rounds stage, uploads fail
    terminal = tmp_path / "terminal.txt"
    fd = os.open(terminal, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "agora.cli", "continue", "session", a, "--agent", "claude",
             "--dir", str(claude_lab["work"]), "--sync-period", SECONDS],
            stdout=fd, stderr=fd, stdin=subprocess.DEVNULL, env=dict(os.environ),
            cwd=str(tmp_path))
        assert proc.wait(timeout=120) == cli.EXIT_IN_OUTBOX
    finally:
        os.close(fd)

    text = terminal.read_text(encoding="utf-8")
    start = text.index("FAKE-AGENT-START")
    end = text.index("FAKE-AGENT-END")
    between = text[start + len("FAKE-AGENT-START"):end]
    assert "[agora]" not in between, f"agora wrote to the agent's terminal: {between!r}"
    assert "FAKE-AGENT-ERROR" not in text, text
    assert "最後一行不完整" in log_text(), "the half-written line was read and logged"
    assert text[end:].strip(), "the final words did come back after the agent ended"


def test_a_hard_kill_leaves_the_work_and_the_recovery_writes_it_back(claude_lab, capsys, monkeypatch, tmp_path):
    """Scenario「agora 被強制結束」: the first round kills agora; the agent finishes on its
    own, and the next command's recovery lands in the same session. (That the round's
    version is on Drive is the other test's job; here the timing races the fake on
    purpose, and the recovery is what has to be right.)"""
    a = _import_claude(capsys)
    ulid = a.split(":")[1]
    _script(claude_lab, monkeypatch, "append:ZZKILL 第一句,wait-sync,append:ZZKILL 第二句,exit")
    monkeypatch.setenv("FAKE_SYNC_TIMEOUT", "2")   # agora is gone after round 1: do not hang
    terminal = tmp_path / "terminal.txt"
    child_env = {**os.environ, "AGORA_TEST_FAULT": "after-periodic-write"}
    fd = os.open(terminal, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "agora.cli", "continue", "session", a, "--agent", "claude",
             "--dir", str(claude_lab["work"]), "--sync-period", SECONDS],
            stdout=fd, stderr=fd, stdin=subprocess.DEVNULL, env=child_env, cwd=str(tmp_path))
        assert proc.wait(timeout=120) == 137, "the fault point kills agora itself"
    finally:
        os.close(fd)
    assert "定期寫回" in log_text(), "the round had to happen before the crash point"
    assert (paths().pending / f"{ulid}.json").exists(), "the record is the thing left behind"
    # The fake keeps playing its script; the pending lock frees only once it has gone.
    _wait_for(lambda: not store.continuing(paths(), ulid), what="the agent to exit")

    code, out, err = run(capsys, "search", "session")

    assert code == 0
    assert "補存" in err
    assert not (paths().pending / f"{ulid}.json").exists()
    # Whichever it got to, the work is in the session it was continued as - not saved
    # under a new id because "nobody wrote the pending one back".
    assert "ZZKILL 第一句" in document_of(a)
    assert len(_extra_sessions(a)) == 0, "the recovery did not invent a second session"


def test_final_write_rescues_when_target_queued_in_outbox_and_deleted_on_drive(env, capsys, monkeypatch, tmp_path):
    """T1 / T4: target has a queued .update in outbox, and Drive lost it.
    The final write-back must check Drive (not short-circuit), rescue into a new ID,
    print the new ID, and not duplicate rescues."""
    env.speak_rounds = 1
    env.gate = tmp_path / "agent-may-end"
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]

    real_round = cli._periodic_write
    deleted = {"done": False}

    def round_then_queue_and_delete(run_, agent):
        real_round(run_, agent)
        if not deleted["done"]:
            deleted["done"] = True
            hdr = store.Index(paths()).header(ulid)
            raw = (paths().mirror / ulid / store.raw_name(h.agora_of(hdr)["raw"])).read_bytes()
            body = (paths().mirror / ulid / "session.md").read_text(encoding="utf-8")
            store.stage(paths(), hdr, body, raw, update=True, kind="continue")
            assert ulid in store.outbox_ulids(paths())
            shutil.rmtree(on_drive(a))
            # store.sync(paths()) is NOT called
            env.gate.touch()                   # queued and deleted: the agent may end

    monkeypatch.setattr(cli, "_periodic_write", round_then_queue_and_delete)
    code, out, err = _continue(capsys, a)

    assert env.gate.exists(), "the gate opens only once the round has queued and deleted"
    assert deleted["done"]
    assert code == 0
    assert out != a, f"expected rescued id, got {out}"
    kept = _extra_sessions(a)
    assert len(kept) == 1, f"expected exactly 1 rescue session, got {[k['id'] for k in kept]}"
    assert kept[0]["id"] == out
    assert [p["id"] for p in h.agora_of(kept[0])["parents"]] == [a]
    assert "另存" in err


def test_write_one_writes_when_moved_here_even_if_md5_unchanged(env, capsys):
    """T6: when target moved, write must not be skipped even if raw md5 matches last_md5."""
    _, a, _ = _import(capsys)
    record = {"agora_id": a, "agent": "opencode", "dir": "/tmp",
              "agent_session_id": "ses_a", "parent": {"id": a, "raw_md5": h.agora_of(header_of(a))["raw"]["md5"]}}
    run_obj = cli._Run(paths(), record)
    agent = cli.load_agent("opencode")
    exported = agent.export("ses_a")
    md5 = store.hashlib.md5(exported.raw).hexdigest()
    run_obj.last_md5 = md5

    saved, target, _ = cli._write_one(paths(), run_obj, exported, agent, check_drive=False)
    assert saved is None

    child_id = f"agora:{h.new_ulid()}"
    child_hdr = {
        "id": child_id, "type": "session", "title": "child",
        "agora": {"header": h.HEADER_VERSION, "created_at": "2026-10-10T00:00:00Z",
                  "updated_at": "2026-10-10T00:00:00Z", "relation": "continue",
                  "parents": [{"id": a, "raw_md5": "x"}],
                  "source": {"agent": "opencode", "session_id": "ses_a"}},
    }
    staged_id = _stage_rescue(a, new_id=child_id.split(":")[1])
    store.remember(paths(), paths().outbox / staged_id)
    saved2, target2, _ = cli._write_one(paths(), run_obj, exported, agent, check_drive=False)
    assert saved2 is not None, "write must not be skipped when target moved"
    assert target2 == child_id


def test_periodic_write_counts_exception_failure(env, capsys, monkeypatch):
    """T7: when an exception happens in _periodic_write, run.failures is incremented."""
    _, a, _ = _import(capsys)
    record = {"agora_id": a, "agent": "opencode", "dir": "/tmp",
              "agent_session_id": "ses_a", "parent": {"id": a, "raw_md5": h.agora_of(header_of(a))["raw"]["md5"]}}
    run_obj = cli._Run(paths(), record)
    agent = cli.load_agent("opencode")

    def broken_collect(launch):
        raise RuntimeError("collect failed")

    monkeypatch.setattr(agent, "collect", broken_collect)
    assert run_obj.failures == 0
    cli._periodic_write(run_obj, agent)
    assert run_obj.failures == 1
    assert "失敗（第 1 次）" in log_text()


def test_follow_updates_run_target():
    """T8: _follow updates run.target to the new target ID."""
    record = {"agora_id": "agora:01M4AAA", "agent": "opencode", "dir": "/tmp"}
    run_obj = cli._Run(paths(), record)
    assert run_obj.target == "agora:01M4AAA"
    cli._follow(run_obj, "agora:01M4BBB")
    assert run_obj.target == "agora:01M4BBB"


def test_periodic_write_detects_unuploaded_items_when_uploader_idle(env, capsys, monkeypatch):
    """T5: when outbox has unuploaded items and uploader is idle, foreground notices and counts failure."""
    _, a, _ = _import(capsys)
    record = {"agora_id": a, "agent": "opencode", "dir": "/tmp",
              "agent_session_id": "ses_a", "parent": {"id": a, "raw_md5": h.agora_of(header_of(a))["raw"]["md5"]}}
    run_obj = cli._Run(paths(), record)
    agent = cli.load_agent("opencode")
    (paths().outbox / a.split(":")[1]).mkdir(parents=True, exist_ok=True)
    env.speak_rounds = 0
    cli._periodic_write(run_obj, agent)
    assert run_obj.failures >= 1
    assert "上傳未完成" in log_text()


def test_sync_fails_when_hdr_present_and_cloud_has_false_rescues_under_f4(env, capsys, monkeypatch):
    """hdr is present, cloud_has is False (local marker already confirmed
    A is deleted). When sync fails (offline), local marker is a strong signal:
    _write_target returns is_new=True, does not write back to A, and rescues into a new session."""
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]

    real_sync = store.sync

    def broken_sync(*args, **kwargs):
        raise store.StoreError("Drive network error")

    # 1. Unit level check
    store.Index(paths()).add_missing([ulid])
    assert store.Index(paths()).header(ulid) is not None
    assert store.Index(paths()).cloud_has(ulid) is False

    monkeypatch.setattr(store, "sync", broken_sync)

    run_obj = cli._Run(paths(), _record(a))
    target, hdr, is_new = cli._write_target(paths(), run_obj, check_drive=True)
    assert target == a
    assert hdr == store.Index(paths()).header(ulid)
    assert is_new is True, "must rescue because local marker already confirmed deletion"

    agent = cli.load_agent("opencode")
    agent.sessions["ses_a"].append("ZZ 發言")
    exported = agent.export("ses_a")
    saved, target_out, note = cli._write_one(paths(), run_obj, exported, agent, check_drive=True)
    assert saved is not None and saved[0] != a, "must rescue to new session, not write back to deleted A"
    assert run_obj.pending_kept is False
    assert run_obj.wrote is True

    # 2. Continue e2e level check: simulate deletion / cloud_has False arriving mid-run before final write
    monkeypatch.setattr(store, "sync", real_sync)
    # Clear cloud_missing so continue can start normally before the deletion is discovered mid-run
    store.Index(paths()).unmark_missing([ulid])
    assert store.Index(paths()).cloud_has(ulid) is True, "A must start alive before mid-run deletion"
    env.sleep = 0.01
    env.speak_rounds = 1
    env.sessions["ses_a"].append("ZZ 更多新發言")

    real_final_write = cli._final_write

    def fake_final_write(run, ag):
        store.Index(paths()).add_missing([ulid])
        monkeypatch.setattr(store, "sync", broken_sync)
        return real_final_write(run, ag)

    monkeypatch.setattr(cli, "_final_write", fake_final_write)

    capsys.readouterr()
    code, out, err = _continue(capsys, a, "--sync-period", "0")
    # Rescued into new session: exit code 0
    assert code == 0
    assert "另存" in err
    assert out != a
    assert _extra_sessions(a) != []


def test_sync_fails_when_hdr_present_and_cloud_has_true_does_not_mint_or_write_back(env, capsys, monkeypatch):
    """hdr is present, cloud_has is True (no local marker that A is deleted),
    Drive check finds A gone, but strict sync fails (StoreError).
    Must not write back to A, must not mint B/C, keeps work in pending, exits 2."""
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]

    # Unit level check:
    assert store.Index(paths()).header(ulid) is not None
    assert store.Index(paths()).cloud_has(ulid) is True

    real_lost = cli._lost_in_cloud
    real_sync = store.sync

    monkeypatch.setattr(cli, "_lost_in_cloud", lambda paths_, target_, **kw: True)

    def broken_sync(*args, **kwargs):
        raise store.StoreError("Drive network error")

    monkeypatch.setattr(store, "sync", broken_sync)

    run_obj = cli._Run(paths(), _record(a))
    target, hdr, is_new = cli._write_target(paths(), run_obj, check_drive=True)
    assert target == a
    assert hdr == {}
    assert is_new is False

    agent = cli.load_agent("opencode")
    agent.sessions["ses_a"].append("ZZ 發言")
    exported = agent.export("ses_a")
    saved, target_out, note = cli._write_one(paths(), run_obj, exported, agent, check_drive=True)
    assert saved is None, "must not write back to unverified A"
    assert run_obj.pending_kept is True, "must keep work in pending"

    # Continue level check:
    monkeypatch.setattr(store, "sync", real_sync)
    monkeypatch.setattr(cli, "_lost_in_cloud", real_lost)
    env.sleep = 0.01
    env.speak_rounds = 1
    env.sessions["ses_a"].append("ZZ 更多新發言")

    real_final_write = cli._final_write

    def fake_final_write(run, ag):
        monkeypatch.setattr(cli, "_lost_in_cloud", lambda paths_, target_, **kw: True)
        monkeypatch.setattr(store, "sync", broken_sync)
        return real_final_write(run, ag)

    monkeypatch.setattr(cli, "_final_write", fake_final_write)

    capsys.readouterr()
    code, out, err = _continue(capsys, a, "--sync-period", "0")
    assert code == cli.EXIT_ERROR == 2, f"code={code}, err={err}"
    assert "寫回失敗：目標 Session 未入索引且無法確認" in err
    assert _extra_sessions(a) == []
    [pending_file] = list(paths().pending.glob("*.json"))
    assert pending_file.exists()


def test_write_target_reads_marked_gone_before_sync(env, capsys, monkeypatch):
    """_write_target reads marked_gone before calling store.sync.
    If A was not marked gone before sync, even if a failing sync moves markers,
    _write_target treats it as unknown (returns empty hdr, is_new=False: keep pending)."""
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]

    # Target A is locally present and cloud_has is True
    assert store.Index(paths()).header(ulid) is not None
    assert store.Index(paths()).cloud_has(ulid) is True

    # Simulate Drive check finds A gone (_lost_in_cloud is True)
    monkeypatch.setattr(cli, "_lost_in_cloud", lambda paths_, target_, **kw: True)

    def buggy_sync(*args, **kwargs):
        # Suppose a sync marks A as missing, but fails with StoreError
        store.Index(paths()).add_missing([ulid])
        raise store.StoreError("Drive network error mid-sync")

    monkeypatch.setattr(store, "sync", buggy_sync)

    run_obj = cli._Run(paths(), _record(a))
    target, hdr, is_new = cli._write_target(paths(), run_obj, check_drive=True)

    # Because marked_gone was read before sync (when cloud_has was True),
    # it must NOT treat A as already confirmed deleted, and must return empty hdr (keep pending)
    assert is_new is False
    assert hdr == {}
    assert target == a


def test_continue_fork_pending_kept_message(env, capsys, monkeypatch):
    """cmd_continue with --fork when pending is kept.
    Must not say '沒有新內容；fork 已存成 ...', but explain that fork was saved
    and new content is kept in pending; exits EXIT_ERROR (2)."""
    _, a, _ = _import(capsys)
    env.sleep = 0.01
    env.speak_rounds = 1
    # Add new turns so the agent has new content
    env.sessions["ses_a"].append("ZZ fork 後的新發言")

    real_final_write = cli._final_write

    def failing_final_write(run, agent):
        # Simulate target fork session is lost/unindexed and sync fails (pending is kept)
        monkeypatch.setattr(cli, "_lost_in_cloud", lambda *args, **kwargs: True)
        def broken_sync(*args, **kwargs):
            raise store.StoreError("network down")
        monkeypatch.setattr(store, "sync", broken_sync)
        return real_final_write(run, agent)

    monkeypatch.setattr(cli, "_final_write", failing_final_write)

    capsys.readouterr()
    code, out, err = _continue(capsys, a, "--fork", "--sync-period", "0")

    assert code == cli.EXIT_ERROR == 2, f"code={code}, err={err}"
    assert "沒有新內容" not in err, "must not claim no new content when pending is kept"
    assert "；這次的新內容保留在 pending，下次補存會再試" in err
    [pending_file] = list(paths().pending.glob("*.json"))
    assert pending_file.exists()


def test_write_one_resets_pending_kept_signal_not_sticky(env, capsys, monkeypatch, tmp_path):
    """Signal not sticky: periodic write-back sets pending_kept,
    but final write-back succeeds -> pending is unlinked and continue exits 0."""
    env.gate = tmp_path / "agent-may-end"
    _, a, _ = _import(capsys)
    env.speak_rounds = 1
    env.sessions["ses_a"].append("ZZ 定期與最終發言")

    round_called = False

    def mock_periodic(run, agent):
        nonlocal round_called
        round_called = True
        run.pending_kept = True
        env.gate.touch()                       # the round has run: the agent may end

    monkeypatch.setattr(cli, "_periodic_write", mock_periodic)

    capsys.readouterr()
    code, out, err = _continue(capsys, a)

    assert env.gate.exists(), "the gate opens only once the round has run"
    assert round_called is True, "periodic write must have been called"
    assert code == 0, f"code={code}, err={err}"
    assert not list(paths().pending.glob("*.json")), "pending file must be deleted when final write succeeds"


def test_recover_pending_keeps_pending_when_sync_fails_and_target_is_unindexed(env, capsys, monkeypatch):
    """When the target is unknown (rescue on Drive, unindexed, sync fails), recover_pending
    does not delete the pending file."""
    _, a, _ = _import(capsys)
    b = _stage_rescue(a)
    store.upload_batch(store.Drive(paths()), paths())
    assert store.Index(paths()).header(b) is None

    # Write a pending record pointing to agora:b
    paths().pending.mkdir(parents=True, exist_ok=True)
    record = _record(f"agora:{b}")
    pending_path = paths().pending / f"pending-{b}.json"
    pending_path.write_text(json.dumps(record), encoding="utf-8")

    def broken_sync(*args, **kwargs):
        raise store.StoreError("Drive network error")

    monkeypatch.setattr(store, "sync", broken_sync)

    cli.recover_pending(paths())

    assert pending_path.exists(), "recover_pending must keep the pending file when the target is unknown"


def test_continue_pending_kept_prints_first_note_and_failures(env, capsys, monkeypatch):
    """When pending is kept, first_note and failures messages are still printed."""
    _, a, _ = _import(capsys)
    env.sleep = 0.01
    env.speak_rounds = 1

    real_final_write = cli._final_write

    def broken_sync(*args, **kwargs):
        raise store.StoreError("Drive network error")

    def fake_final_write(run, agent):
        b = _stage_rescue(a)
        store.upload_batch(store.Drive(paths()), paths())
        cli._follow(run, f"agora:{b}")
        run.first_note = "[agora] 目標搬家通知測試"
        run.failures = 3
        monkeypatch.setattr(store, "sync", broken_sync)
        return real_final_write(run, agent)

    monkeypatch.setattr(cli, "_final_write", fake_final_write)

    code, out, err = _continue(capsys, a, "--sync-period", "0")

    assert code == cli.EXIT_ERROR == 2, f"code={code}, err={err}"
    assert "[agora] 目標搬家通知測試" in err
    assert "定期寫回失敗 3 次" in err
    assert "寫回失敗" in err


def test_final_write_sync_fails_via_fake_rclone_keeps_pending_and_exits_error(env, capsys, monkeypatch):
    """The final write with a real failing fake rclone:
    Drive sync fails with FAKE_RCLONE_FAIL=lsjson when resolving a target deleted on Drive
    while local marker cloud_has is still True.
    _write_target catches StoreError out of strict=True sync, does not write back to A,
    does not mint a new session, keeps the work in pending, and continue exits 2."""
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]

    env.sleep = 0.01
    env.speak_rounds = 1
    env.sessions["ses_a"].append("ZZ 發言在離線時")

    real_final_write = cli._final_write
    real_lost = cli._lost_in_cloud

    def failing_final_write(run, ag):
        shutil.rmtree(on_drive(a))
        def lost_and_fail(paths_, target_, **kw):
            res = real_lost(paths_, target_, **kw)
            monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
            return res
        monkeypatch.setattr(cli, "_lost_in_cloud", lost_and_fail)
        return real_final_write(run, ag)

    monkeypatch.setattr(cli, "_final_write", failing_final_write)

    capsys.readouterr()
    code, out, err = _continue(capsys, a, "--sync-period", "0")

    assert code == cli.EXIT_ERROR == 2, f"code={code}, err={err}"
    assert "寫回失敗：目標 Session 未入索引且無法確認" in err
    assert _extra_sessions(a) == []
    [pending_file] = list(paths().pending.glob("*.json"))
    assert pending_file.exists()


def test_a_periodic_round_skips_when_the_target_is_not_indexed_here(env, capsys):
    """The periodic round never lists Drive (P7), so a target with no header on this
    machine may be the uploader's rescue: pushed to Drive, out of the outbox, but only
    awaiting the next sync to be indexed here. Minting a session of its own would file
    the work beside a rescue the round cannot see - the round skips instead, and the
    last write (which syncs first) moves the work into the rescue."""
    _, a, _ = _import(capsys)
    b = _stage_rescue(a)
    drive = store.Drive(paths())
    assert store.upload_batch(drive, paths()) == [], "the rescue went up in one batch"
    assert on_drive(f"agora:{b}").is_dir(), "B confirmed on Drive first"
    assert store.Index(paths()).header(b) is None, "B is not indexed on this machine"
    assert b not in store.outbox_ulids(paths()), "B is not waiting in the outbox either"

    run_obj = cli._Run(paths(), _record(a), last_md5="not-the-exported-md5")
    run_obj.target = f"agora:{b}"
    cli._periodic_write(run_obj, cli.load_agent("opencode"))

    assert _extra_sessions(a) == [], "the round minted a session beside the rescue"
    assert run_obj.last_md5 == "not-the-exported-md5", "the round's state did not stay put"
    assert run_obj.wrote is False, "the round claims a write happened"
    assert run_obj.failures == 0, "the round counted as a failure"
    assert "沒有新內容" in log_text(), "the round did not even happen"

    agent = cli.load_agent("opencode")
    exported = agent.export("ses_a")
    saved, target, _note = cli._write_one(paths(), run_obj, exported, agent, check_drive=True)
    assert run_obj.target == f"agora:{b}", "the last write did not land on the rescue"
    assert saved is not None and target == f"agora:{b}", "the last write did not write"
    assert "ZZ 第 1 次發言" in document_of(f"agora:{b}"), "the new words are not in B"


def test_a_periodic_round_still_rescues_a_marked_deletion(env, capsys):
    """The target's header is here and the marker already says Drive has no such
    session (this machine itself confirmed the deletion): the round decides on its own
    marks - minting a session of its own stays (F4), nothing new to wait for."""
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    assert store.Index(paths()).header(ulid) is not None
    store.Index(paths()).add_missing([ulid])
    assert store.Index(paths()).cloud_has(ulid) is False
    run_obj = cli._Run(paths(), _record(a))

    cli._periodic_write(run_obj, cli.load_agent("opencode"))

    kept = _extra_sessions(a)
    assert len(kept) == 1, f"the marked deletion still rescues: {[k['id'] for k in kept]}"
    assert [p["id"] for p in h.agora_of(kept[0])["parents"]] == [a]
    assert run_obj.wrote is True


def test_periodic_round_skip_logs_target_not_indexed_without_failure(env, capsys):
    """When a periodic round skips because the target is not indexed locally,
    continue.log records the skip message and does not log write failure."""
    _, a, _ = _import(capsys)
    b = _stage_rescue(a)
    drive = store.Drive(paths())
    assert store.upload_batch(drive, paths()) == [], "the rescue went up in one batch"
    assert on_drive(f"agora:{b}").is_dir(), "B confirmed on Drive first"
    assert store.Index(paths()).header(b) is None, "B is not indexed on this machine"
    assert b not in store.outbox_ulids(paths()), "B is not waiting in the outbox either"

    run_obj = cli._Run(paths(), _record(a), last_md5="not-the-exported-md5")
    run_obj.target = f"agora:{b}"
    cli._periodic_write(run_obj, cli.load_agent("opencode"))

    log = log_text()
    assert "[agora] 目標 Session 還沒進本機索引，這一輪先不寫，交給最後一次寫回" in log
    assert "寫回失敗" not in log



@pytest.mark.parametrize("recovery", [True, False], ids=["recover", "final-after-round"])
def test_1011_remote_version_survives_continue_writeback(env, capsys, tmp_path, recovery):
    """A loaded V1, B published V2, A synced V2, then A writes new work."""
    _, a, _ = _import(capsys)
    p = paths()
    ulid = a.split(":")[1]
    loaded = header_of(a)
    parent_md5 = h.agora_of(loaded)["raw"]["md5"]
    record = {"agora_id": a, "agent": "opencode", "dir": str(tmp_path),
              "agent_session_id": "ses_a", "before_count": 2,
              "parent": {"id": a, "raw_md5": parent_md5}, "started_at": h.now_iso()}
    pending, lock = cli._write_pending(p, record)
    run_obj = cli._Run(p, record, pending=pending, lock=lock)
    if not recovery:
        env.sessions["ses_a"].append("A first round")
        cli._write_one(p, run_obj, env.export("ses_a"), env, check_drive=False)
        assert not (p.outbox / ulid).exists()
    else:
        lock.close()
    # A separate local store publishes B's changed conversation to the shared fake Drive.
    other = store.Paths(tmp_path / "b-config", tmp_path / "b-cache", tmp_path / "b-state")
    store.sync(other, kick=False, strict=True)
    bhdr = store.Index(other).header(ulid)
    env.sessions["ses_b"] = ["B different content", "B answer"]
    bexport = env.export("ses_b")
    body = cli.reading_of(env, bexport)
    cli._apply_writeback_fields(bhdr, env, bexport, body)
    cli._save(other, bhdr, body, bexport.raw_source(), update=True, kind="continue")
    v2 = (on_drive(a) / "session.md").read_bytes()
    assert b"B different content" in v2
    assert not (p.outbox / ulid).exists()
    from agora import lease
    assert lease.Leases(store.Drive(p)).inspect(a)["state"] == "free"
    store.sync(p, kick=False, strict=True)
    assert (p.mirror / ulid / "session.md").read_bytes() == v2
    env.sessions["ses_a"].append("A new content after B")
    assert env.export("ses_a").raw_digest() != parent_md5
    if recovery:
        cli.recover_pending(p)
    else:
        try:
            cli._final_write(run_obj, env)
        finally:
            lock.close()
    assert (on_drive(a) / "session.md").read_bytes() == v2, "V2 was overwritten"
    assert len(_extra_sessions(a)) == 1


def test_1020_save_failure_keeps_claimed_entry(env, capsys, monkeypatch):
    """T-2: a failed mint must return the known claimed version to the outbox."""
    a, ulid, agent, _drive, _hdr, _body, _raw, exported = _deleted_mid_run(capsys, "new words")
    run_obj = cli._Run(paths(), _record(a))

    def fail_save(*args, **kwargs):
        raise OSError("simulated save failure")

    monkeypatch.setattr(cli, "_save", fail_save)
    with pytest.raises(OSError, match="simulated save failure"):
        cli._write_one(paths(), run_obj, exported, agent, check_drive=True)
    assert (paths().outbox / ulid).is_dir()


def _1020_run(record):
    run_obj = cli._Run(paths(), record)
    run_obj.state_path = store.continue_state_path(paths(), record, None)
    run_obj.continue_state = store.read_continue_state(run_obj.state_path)
    return run_obj


def _1020_other(agent, hdr):
    other = copy.deepcopy(hdr)
    agent.sessions['ses_other'] = ['other conversation', 'other answer']
    exported = agent.export('ses_other')
    body = cli.reading_of(agent, exported)
    h.agora_of(other).pop('raw', None)
    cli._apply_writeback_fields(other, agent, exported, body)
    return other, body, exported.raw


def _1020_stage_other(agent, hdr):
    other, body, raw = _1020_other(agent, hdr)
    store.stage(paths(), other, body, raw, update=True, kind='continue')


def _1020_docs():
    root = Path(os.environ['FAKE_REMOTE']) / 'agora' / 'sessions'
    return [p.read_text(encoding='utf-8') for p in root.glob('*/session.md')]


def _1020_write(a, agent, exported):
    run_obj = cli._Run(paths(), _record(a))
    saved, target, _ = cli._write_one(paths(), run_obj, exported, agent, check_drive=True)
    return run_obj, saved, target


def test_1020_t1_unknown_claim_is_uploaded(env, capsys):
    a, ulid, agent, drive, hdr, _, _, exported = _deleted_mid_run(capsys, 'new words')
    record = _record(a)
    _1020_stage_other(agent, hdr)
    run_obj = _1020_run(record)
    saved, target, _ = cli._write_one(paths(), run_obj, exported, agent, check_drive=True)
    assert saved and target != a
    assert store.upload_batch(drive, paths()) == []
    docs = _1020_docs()
    assert len(docs) == 2
    other = next(doc for doc in docs if 'other conversation' in doc)
    assert a in [p['id'] for p in h.agora_of(h.split_document(other)[0])['parents']]


def test_1020_t3_next_write_stays_on_minted_session(env, capsys):
    a, ulid, agent, drive, hdr, _, _, exported = _deleted_mid_run(capsys, 'new words')
    record = _record(a)
    _1020_stage_other(agent, hdr)
    run_obj = _1020_run(record)
    _, target, _ = cli._write_one(paths(), run_obj, exported, agent, check_drive=True)
    assert store.upload_batch(drive, paths()) == []
    agent.sessions['ses_a'].append('another round')
    _, again, _ = cli._write_one(paths(), run_obj, agent.export('ses_a'), agent, check_drive=True)
    assert again == target
    assert store.upload_batch(drive, paths()) == []
    assert len(_1020_docs()) == 2
    assert any('other conversation' in doc for doc in _1020_docs())


def test_1020_t4_known_claim_is_consumed(env, capsys):
    a, ulid, agent, drive, hdr, _, _, exported = _deleted_mid_run(capsys, 'new words')
    _, saved, target = _1020_write(a, agent, exported)
    assert saved and target != a
    assert not (paths().outbox / ulid).exists()
    assert not (paths().outbox / f'.done-{ulid}').exists()
    assert store.upload_batch(drive, paths()) == []
    assert len(_1020_docs()) == 1


def test_1020_t5_unreadable_claim_is_kept(env, capsys):
    a, ulid, agent, drive, hdr, _, _, exported = _deleted_mid_run(capsys, 'new words')
    record = _record(a)
    (paths().outbox / ulid / 'session.md').write_bytes(b'\xff')
    run_obj = _1020_run(record)
    saved, _, _ = cli._save_continue(paths(), run_obj, agent, exported, target_id=a, hdr=hdr, is_new=True)
    assert saved
    assert (paths().outbox / ulid / 'session.md').read_bytes() == b'\xff'


def test_1020_t6_new_entry_after_empty_claim_is_kept(env, capsys, monkeypatch):
    a, ulid, agent, drive, hdr, body, raw, exported = _deleted_mid_run(capsys, 'new words')
    record = _record(a)
    shutil.rmtree(paths().outbox / ulid)
    original = cli._claim_rescue_entry
    def claim_then_stage(p, u, holding):
        result = original(p, u, holding)
        assert result == 'empty'
        store.stage(p, hdr, body, raw, update=True, kind='continue')
        return result
    monkeypatch.setattr(cli, '_claim_rescue_entry', claim_then_stage)
    cli._save_continue(paths(), _1020_run(record), agent, exported, target_id=a, hdr=hdr, is_new=True)
    assert (paths().outbox / ulid).is_dir()


def _1020_crash(ulid, agent, hdr):
    folder = paths().outbox / ulid
    folder.rename(paths().outbox / f'.old-{ulid}')
    other, body, raw = _1020_other(agent, hdr)
    # Stage in isolation first, then move its complete entry into the interrupted swap.
    old = paths().outbox / f'.old-{ulid}'
    hold = paths().outbox / 'hold-old'
    old.rename(hold)
    store.stage(paths(), other, body, raw, update=True, kind='continue')
    (paths().outbox / ulid).rename(paths().outbox / f'.tmp-{ulid}')
    hold.rename(old)


def test_1020_t7_crashed_swap_is_uploaded(env, capsys):
    a, ulid, agent, drive, hdr, _, _, exported = _deleted_mid_run(capsys, 'new words')
    record = _record(a)
    _1020_crash(ulid, agent, hdr)
    run_obj = _1020_run(record)
    saved, _, _ = cli._write_one(paths(), run_obj, exported, agent, check_drive=True)
    assert saved and run_obj.wrote
    assert store.upload_batch(drive, paths()) == []
    assert not store.waiting_ulids(paths())
    assert any('other conversation' in doc for doc in _1020_docs())


def test_1020_t8_new_field_after_resolution_survives(env, capsys, monkeypatch):
    a, ulid, agent, drive, hdr, body, raw, exported = _deleted_mid_run(capsys, 'new words')
    record = _record(a)
    original = cli._claim_rescue_entry
    def stage_then_claim(p, u, holding):
        updated = copy.deepcopy(hdr)
        updated['custom_1020'] = 'new field'
        store.stage(p, updated, body, raw, update=True, kind='continue')
        return original(p, u, holding)
    monkeypatch.setattr(cli, '_claim_rescue_entry', stage_then_claim)
    cli._write_one(paths(), _1020_run(record), exported, agent, check_drive=True)
    assert store.upload_batch(drive, paths()) == []
    assert any('new field' in doc for doc in _1020_docs())


def test_1020_t9_replaced_claim_is_rechecked(env, capsys, monkeypatch):
    a, ulid, agent, drive, hdr, _, _, exported = _deleted_mid_run(capsys, 'new words')
    record = _record(a)
    original = cli._save
    def replace_after_save(*args, **kwargs):
        result = original(*args, **kwargs)
        done = paths().outbox / f'.done-{ulid}'
        shutil.rmtree(done, ignore_errors=True)
        _1020_stage_other(agent, hdr)
        (paths().outbox / ulid).rename(done)
        return result
    monkeypatch.setattr(cli, '_save', replace_after_save)
    cli._write_one(paths(), _1020_run(record), exported, agent, check_drive=True)
    assert store.upload_batch(drive, paths()) == []
    assert any('other conversation' in doc for doc in _1020_docs())


def test_1020_t10_lock_held_until_done_removed(env, capsys, monkeypatch):
    a, ulid, agent, drive, hdr, _, _, exported = _deleted_mid_run(capsys, 'new words')
    record = _record(a)
    original = cli._save
    held = []
    monkeypatch.setenv('AGORA_EDIT_LOCK_TIMEOUT', '0')
    def lock_after_save(*args, **kwargs):
        result = original(*args, **kwargs)
        done = paths().outbox / f'.done-{ulid}'
        if not done.exists():
            store.stage(paths(), hdr, cli.reading_of(agent, exported), exported.raw, update=True, kind='continue')
            (paths().outbox / ulid).rename(done)
        with pytest.raises(store.EditLockTimeout):
            with store.session_write_lock(paths(), ulid, timeout=0):
                pass
        held.append(True)
        return result
    monkeypatch.setattr(cli, '_save', lock_after_save)
    saved, _, _ = cli._save_continue(paths(), _1020_run(record), agent, exported, target_id=a, hdr=hdr, is_new=True)
    assert saved
    assert held
    assert not (paths().outbox / f'.done-{ulid}').exists()


@pytest.mark.parametrize('with_done', [False, True])
def test_1020_t11_locked_crashed_swap_keeps_pending(env, capsys, monkeypatch, with_done):
    a, ulid, agent, drive, hdr, _, _, exported = _deleted_mid_run(capsys, 'new words')
    record = _record(a)
    _1020_crash(ulid, agent, hdr)
    if with_done:
        shutil.copytree(paths().outbox / f'.old-{ulid}', paths().outbox / f'.done-{ulid}')
    remnants = {p.name: (p / 'session.md').read_bytes() for p in paths().outbox.iterdir()
                if p.name in {f'.old-{ulid}', f'.tmp-{ulid}', f'.done-{ulid}'}}
    monkeypatch.setenv('AGORA_EDIT_LOCK_TIMEOUT', '0')
    monkeypatch.setattr(cli, 'RESCUE_CLAIM_WAIT', 0)
    with store.session_write_lock(paths(), ulid):
        run_obj = _1020_run(record)
        saved, _, _ = cli._write_one(paths(), run_obj, exported, agent, check_drive=True)
    assert saved is None and run_obj.pending_kept and not run_obj.wrote
    assert (paths().outbox / f'.old-{ulid}').is_dir()
    assert (paths().outbox / f'.tmp-{ulid}').is_dir()
    assert bool((paths().outbox / f'.done-{ulid}').exists()) == with_done
    assert all((paths().outbox / name / 'session.md').read_bytes() == data
               for name, data in remnants.items())
    assert _extra_sessions(a) == []


@pytest.mark.parametrize('with_done', [False, True])
def test_1020_t11_lock_error_crashed_swap_keeps_pending(env, capsys, monkeypatch, with_done):
    a, ulid, agent, drive, hdr, _, _, exported = _deleted_mid_run(capsys, 'new words')
    record = _record(a)
    _1020_crash(ulid, agent, hdr)
    if with_done:
        shutil.copytree(paths().outbox / f'.old-{ulid}', paths().outbox / f'.done-{ulid}')
    remnants = {p.name: (p / 'session.md').read_bytes() for p in paths().outbox.iterdir()
                if p.name in {f'.old-{ulid}', f'.tmp-{ulid}', f'.done-{ulid}'}}
    original = store.session_write_lock

    def fail_lock(p, u, **kwargs):
        if u == ulid:
            raise store.StoreError('simulated lock failure')
        return original(p, u, **kwargs)

    monkeypatch.setattr(store, 'session_write_lock', fail_lock)
    monkeypatch.setattr(cli, 'RESCUE_CLAIM_WAIT', 0)
    run_obj = _1020_run(record)
    saved, _, _ = cli._write_one(paths(), run_obj, exported, agent, check_drive=True)
    assert saved is None and run_obj.pending_kept and not run_obj.wrote
    assert (paths().outbox / f'.old-{ulid}').is_dir()
    assert (paths().outbox / f'.tmp-{ulid}').is_dir()
    assert bool((paths().outbox / f'.done-{ulid}').exists()) == with_done
    assert all((paths().outbox / name / 'session.md').read_bytes() == data
               for name, data in remnants.items())
    assert _extra_sessions(a) == []


def test_1020_t12_failed_swap_repair_keeps_pending(env, capsys, monkeypatch):
    a, ulid, agent, drive, hdr, _, _, exported = _deleted_mid_run(capsys, 'new words')
    record = _record(a)
    _1020_crash(ulid, agent, hdr)
    original = store._finish_crashed_swap
    def fail(p, u, *args):
        if u == ulid:
            raise store.StoreError('repair failed')
        return original(p, u, *args)
    monkeypatch.setattr(store, '_finish_crashed_swap', fail)
    run_obj = _1020_run(record)
    saved, _, _ = cli._write_one(paths(), run_obj, exported, agent, check_drive=True)
    assert saved is None and run_obj.pending_kept and not run_obj.wrote
    assert (paths().outbox / f'.old-{ulid}').is_dir()
    assert (paths().outbox / f'.tmp-{ulid}').is_dir()
    assert _extra_sessions(a) == []


def test_1020_t13_retry_recognizes_written_digest(env, capsys, monkeypatch):
    a, ulid, agent, drive, hdr, body, raw, exported = _deleted_mid_run(capsys, 'new words')
    record = _record(a)
    run_obj = _1020_run(record)
    original = cli._save
    def fail(*args, **kwargs):
        raise OSError('save failed')
    monkeypatch.setattr(cli, '_save', fail)
    with pytest.raises(OSError):
        cli._write_one(paths(), run_obj, exported, agent, check_drive=True)
    assert (paths().outbox / ulid).is_dir()
    assert exported.raw_digest() in store.read_continue_state(run_obj.state_path)['written']
    # A later staged version is known only through the failed attempt's digest.
    later = copy.deepcopy(hdr)
    later_body = cli.reading_of(agent, exported)
    h.agora_of(later).pop('raw', None)
    cli._apply_writeback_fields(later, agent, exported, later_body)
    store.stage(paths(), later, later_body, exported.raw, update=True, kind='continue')
    monkeypatch.setattr(cli, '_save', original)
    saved, _, _ = cli._write_one(paths(), run_obj, exported, agent, check_drive=True)
    assert saved
    assert store.upload_batch(drive, paths()) == []
    assert not (paths().outbox / ulid).exists()
    assert len(_1020_docs()) == 1


@pytest.mark.parametrize('changed', [False, True])
def test_1020_t14_date_field_comparison(env, capsys, monkeypatch, changed):
    import datetime
    a, ulid, agent, drive, hdr, body, raw, exported = _deleted_mid_run(capsys, 'new words')
    record = _record(a)
    hdr['custom_1020'] = datetime.date(2026, 1, 2)
    folder = store.stage(paths(), hdr, body, raw, update=True, kind='continue')
    store.remember(paths(), folder)
    assert header_of(a)['custom_1020'] == '2026-01-02'
    original = cli._claim_rescue_entry
    if changed:
        def change_then_claim(p, u, holding):
            updated = copy.deepcopy(hdr)
            updated['custom_1020'] = 'different text'
            store.stage(p, updated, body, raw, update=True, kind='continue')
            return original(p, u, holding)
        monkeypatch.setattr(cli, '_claim_rescue_entry', change_then_claim)
    cli._write_one(paths(), _1020_run(record), exported, agent, check_drive=True)
    assert store.upload_batch(drive, paths()) == []
    docs = _1020_docs()
    if changed:
        assert any('different text' in doc for doc in docs)
    else:
        assert len(docs) == 1
        assert not (paths().outbox / ulid).exists()


def test_1020_t15_incomparable_field_keys_keep_claim(env, capsys):
    a, ulid, agent, drive, hdr, body, raw, exported = _deleted_mid_run(capsys, 'new words')
    record = _record(a)
    hdr['custom_1020'] = {1: 'number', 'two': 'string'}
    folder = store.stage(paths(), hdr, body, raw, update=True, kind='continue')
    store.remember(paths(), folder)
    indexed = header_of(a)
    assert indexed['custom_1020'] == {'1': 'number', 'two': 'string'}
    run_obj = _1020_run(record)
    saved, _, _ = cli._save_continue(paths(), run_obj, agent, exported, target_id=a, hdr=indexed, is_new=True)
    assert saved
    assert (paths().outbox / ulid).is_dir()
