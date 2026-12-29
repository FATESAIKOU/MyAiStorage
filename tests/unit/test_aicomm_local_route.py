import _guard  # noqa: F401  (T8: these helpers need isolation)

"""aicomm send on the local path: the route conditions, the spool, and the local poke (#653)."""

import json
import os
import re
import socket
from pathlib import Path

import pytest

from _aicomm_fakes import (FAKE_ID, SENDER, WAKE_TEXT, make_message, make_ready,
                           put_local, put_ready, run_aicomm)
from _aicomm_fakes import aicomm_world as world  # noqa: F401  (the fixture)
from aicomm import cli, protocol, spool

TARGET = "demo-pm-t1"
BODY = "本機直送 SECRET-BODY-TEXT"
ULID_RE = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")


def send(world, monkeypatch, capsys, *extra, to=TARGET, stdin=None, body=BODY):
    argv = ["send", "--channel", "team-demo"]
    if to is not None:
        argv += ["--to", to]
    argv += list(extra)
    if body is not None:
        argv += ["--body", body]
    return run_aicomm(argv, monkeypatch, capsys, stdin=stdin)


def messages_of(world) -> list[dict]:
    base = Path(world.spool_root) / TARGET / "messages"
    if not base.is_dir():
        return []
    return [json.loads(path.read_text(encoding="utf-8"))["message"]
            for path in sorted(base.glob("*.json"))]


def make_target_ready(world, identity=TARGET):
    return make_ready(world.spool_root, identity)


def agent(world, name=TARGET, state="idle", **extra):
    world.sidecar.agents[name] = {"id": name, "state": state, **extra}


# --- the happy path --------------------------------------------------------------------


def test_a_single_local_recipient_is_published_and_poked_without_angareion(world, monkeypatch, capsys):
    agent(world)
    make_target_ready(world)
    r = send(world, monkeypatch, capsys)
    assert r.code == 0
    assert world.calls() == []                       # no `angareion send`, no `read`
    assert [q["method"] for q in world.sidecar.requests] == ["GET", "POST"]
    stored = messages_of(world)
    assert len(stored) == 1
    message = stored[0]
    assert r.out.splitlines()[0] == message["id"]
    assert ULID_RE.fullmatch(message["id"])
    assert message["to"] == TARGET and message["from"] == SENDER
    assert message["channel"] == "team-demo"
    assert message["urgency"] == 5
    assert message["content"] == BODY
    assert message["mentions"] == [] and message["in_reply_to"] is None
    assert message["datatype"] == "message"
    assert world.sidecar.pokes() == [
        {"text": WAKE_TEXT, "interrupt": False, "via": "aicomm", "ref": message["id"]}]
    assert r.err == f"wake: {TARGET} woken local\n"


def test_the_message_file_holds_the_frozen_envelope(world, monkeypatch, capsys):
    agent(world)
    make_target_ready(world)
    send(world, monkeypatch, capsys, "--ticket", "MyAiStorage#653",
         "--ref", "pr=https://github.com/x/y/pull/1", "--urgency", "9", "--in-reply-to", FAKE_ID)
    base = Path(world.spool_root) / TARGET / "messages"
    (path,) = list(base.glob("*.json"))
    envelope = json.loads(path.read_text(encoding="utf-8"))
    assert set(envelope) == {"version", "message", "received_at"}
    assert envelope["version"] == 1 and envelope["received_at"] is None
    message = envelope["message"]
    assert set(message) == set(protocol.MESSAGE_KEYS)
    assert message["attachments"] == [
        {"name": "ticket", "ref": "MyAiStorage#653"},
        {"name": "pr", "ref": "https://github.com/x/y/pull/1"}]
    assert message["urgency"] == 9
    assert message["in_reply_to"] == FAKE_ID
    assert message["at"].endswith("+00:00")


def test_a_long_idle_recipient_still_takes_the_local_route(world, monkeypatch, capsys):
    # Nothing has a time-to-live: the marker is a capability declaration (J-653-11).
    agent(world, state="running")
    make_target_ready(world)
    (Path(world.spool_root) / TARGET / "ready.json").touch()
    r = send(world, monkeypatch, capsys)
    assert r.code == 0 and world.calls() == []


def test_the_route_does_not_depend_on_the_roles_of_either_side(world, monkeypatch, capsys):
    for recipient in ("demo-pm-t1", "demo-impl-t1-1", "demo-arch-t1-2", "demo-rev-t1-3",
                      "demo-secretary-t1", "demo-test-t1-4"):
        agent(world, recipient)
        make_target_ready(world, recipient)
        r = send(world, monkeypatch, capsys, to=recipient)
        assert r.code == 0, recipient
        assert world.calls() == [], recipient
        assert len(messages_of_named(world, recipient)) == 1, recipient


def messages_of_named(world, identity: str) -> list[dict]:
    base = Path(world.spool_root) / identity / "messages"
    return sorted(base.glob("*.json")) if base.is_dir() else []


# --- stdin / flags ---------------------------------------------------------------------


def test_a_body_on_stdin_is_read_once_and_published_locally(world, monkeypatch, capsys):
    agent(world)
    make_target_ready(world)
    r = run_aicomm(["send", "--channel", "team-demo", "--to", TARGET, "--body", "-"],
                   monkeypatch, capsys, stdin="第一行\n第二行\n")
    assert r.code == 0
    assert messages_of(world)[0]["content"] == "第一行\n第二行\n"
    assert world.calls() == []


def test_a_body_on_stdin_is_reused_when_the_local_route_is_unavailable(world, monkeypatch, capsys):
    r = run_aicomm(["send", "--channel", "team-demo", "--to", TARGET, "--body", "-"],
                   monkeypatch, capsys, stdin="stdin text")
    assert r.code == 0
    calls = world.calls()
    assert calls[0]["argv"][0] == "send"
    assert calls[0]["stdin"] == "stdin text"


def test_no_wake_does_one_lookup_and_never_pokes(world, monkeypatch, capsys):
    agent(world)
    make_target_ready(world)
    r = send(world, monkeypatch, capsys, "--no-wake")
    assert r.code == 0
    assert [q["method"] for q in world.sidecar.requests] == ["GET"]
    assert world.sidecar.pokes() == []
    assert r.err == ""
    assert len(messages_of(world)) == 1
    assert world.calls() == []


def test_interrupt_is_true_only_for_a_running_recipient(world, monkeypatch, capsys):
    agent(world, state="running")
    make_target_ready(world)
    send(world, monkeypatch, capsys, "--interrupt")
    assert world.sidecar.pokes()[0]["interrupt"] is True

    other = "demo-arch-t1-1"
    agent(world, other, state="idle")
    make_target_ready(world, other)
    send(world, monkeypatch, capsys, "--interrupt", to=other)
    assert world.sidecar.pokes()[-1]["interrupt"] is False


def test_require_wake_never_turns_a_local_delivery_into_exit_4(world, monkeypatch, capsys):
    agent(world)
    make_target_ready(world)
    world.sidecar.poke_bodies[TARGET] = (409, b'{"error": {"code": "agent_awaiting_answer"}}')
    r = send(world, monkeypatch, capsys, "--require-wake")
    assert r.code == 0                       # delivered locally: never resent, never 4 (J-653-13)
    assert r.err == f"wake: {TARGET} not-woken awaiting-answer\n"
    assert len(messages_of(world)) == 1


def test_a_poke_409_is_not_a_delivery_failure(world, monkeypatch, capsys):
    agent(world)
    make_target_ready(world)
    world.sidecar.poke_bodies[TARGET] = (409, b'{"code": "agent_not_running"}')
    r = send(world, monkeypatch, capsys)
    assert r.code == 0 and "not-woken agent-not-running" in r.err
    assert len(messages_of(world)) == 1


def test_a_poke_timeout_is_unknown_and_never_resent(world, monkeypatch, capsys):
    agent(world)
    make_target_ready(world)
    real = cli.POKE_TIMEOUT
    monkeypatch.setattr(cli, "POKE_TIMEOUT", 0.05)
    world.sidecar.poke_delay = 0.5
    r = send(world, monkeypatch, capsys)
    monkeypatch.setattr(cli, "POKE_TIMEOUT", real)
    assert r.code == 0
    assert r.err == f"wake: {TARGET} unknown poke-timeout\n"
    # The client gave up on its own thread (the timeout is the one this test sets), so wait
    # for this side to have recorded the POST - an event, not a sleep (#1047).
    assert world.sidecar.wait_for_poke(), "the fake sidecar never received the POST"
    assert len(world.sidecar.pokes()) == 1
    assert world.calls() == []


def test_the_target_vanishing_after_publish_never_reaches_a_peer(world, monkeypatch, capsys):
    peer = world.add_peer(name=TARGET)  # the same id on another machine
    agent(world)
    make_target_ready(world)
    world.sidecar.poke_bodies[TARGET] = (404, b'{"error": "agent_not_found"}')
    r = send(world, monkeypatch, capsys)
    assert r.code == 0
    assert r.err == f"wake: {TARGET} not-woken http-404\n"
    assert peer.requests == [] and len(messages_of(world)) == 1


def test_no_peer_is_ever_asked_on_the_local_route(world, monkeypatch, capsys):
    peer = world.add_peer(name=TARGET)
    agent(world)
    make_target_ready(world)
    r = send(world, monkeypatch, capsys)
    assert r.code == 0
    assert peer.requests == []


def test_the_local_route_only_connects_to_loopback_and_calls_no_angareion(world, monkeypatch, capsys):
    """Design §5: socket interception shows the local send touches nothing but loopback."""
    agent(world)
    make_target_ready(world)
    seen: list = []
    original = socket.socket.connect

    def recording(self, address):
        seen.append(address)
        return original(self, address)

    monkeypatch.setattr(socket.socket, "connect", recording)
    r = send(world, monkeypatch, capsys)
    assert r.code == 0
    assert world.calls() == []                 # never `angareion send`/`read`
    hosts = {address[0] for address in seen if isinstance(address, tuple) and address}
    assert hosts <= {"127.0.0.1", "::1", "localhost"}, hosts
    assert len(messages_of(world)) == 1


# --- when the local route must not be used --------------------------------------------


@pytest.mark.parametrize("case", [
    "no-identity", "bad-identity", "no-ready", "ready-only", "wrong-version",
    "wrong-identity", "loose-dir", "loose-ready", "symlink-ready", "relative-override",
    "empty-override", "broadcast", "mention", "bad-to", "bad-urgency",
])
def test_a_short_condition_falls_back_to_angareion(world, monkeypatch, capsys, case):
    agent(world)
    root = Path(world.spool_root)
    if case != "no-ready":
        make_target_ready(world)
    if case == "no-identity":
        world.delenv("ANGAREION_IDENTITY")
    elif case == "bad-identity":
        world.setenv("ANGAREION_IDENTITY", "Not-An-Address")
    elif case == "ready-only":
        import shutil

        shutil.rmtree(root / TARGET / "messages")
    elif case == "wrong-version":
        put_ready(root, TARGET, version=2)
    elif case == "wrong-identity":
        put_ready(root, TARGET, name="demo-pm-t2")
    elif case == "loose-dir":
        (root / TARGET / "messages").chmod(0o755)
    elif case == "loose-ready":
        (root / TARGET / "ready.json").chmod(0o644)
    elif case == "symlink-ready":
        marker = root / TARGET / "ready.json"
        marker.unlink()
        marker.symlink_to(root / TARGET / "elsewhere.json")
    elif case == "relative-override":
        world.setenv("AICOMM_SPOOL_DIR", "relative/spool")
    elif case == "empty-override":
        world.setenv("AICOMM_SPOOL_DIR", "")

    extra = {"broadcast": (), "mention": ("--mention", "demo-arch-t1-1"),
             "bad-to": (), "bad-urgency": ("--urgency", "10")}.get(case, ())
    to = None if case == "broadcast" else ("demo-pm" if case == "bad-to" else TARGET)
    r = send(world, monkeypatch, capsys, *extra, to=to)
    assert r.code == 0, case
    assert [call["argv"][0] for call in world.calls()] == ["send"], case
    assert messages_of(world) == [], case


def test_a_relative_override_warns_when_inbox_cannot_use_it(world, monkeypatch, capsys):
    world.setenv("AICOMM_SPOOL_DIR", "relative/spool")
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 0
    assert "AICOMM_SPOOL_DIR" in r.err


@pytest.mark.parametrize("state", ["starting", "waiting-quota", "exited"])
def test_a_recipient_that_cannot_take_a_message_goes_to_angareion(world, monkeypatch, capsys, state):
    agent(world, state=state)
    make_target_ready(world)
    r = send(world, monkeypatch, capsys)
    assert r.code == 0
    assert [call["argv"][0] for call in world.calls()] == ["send"]
    assert messages_of(world) == []
    assert world.sidecar.pokes() == []


@pytest.mark.parametrize("answer", [b"not json", b"[]", b'{"state": 3}', b'{"state": "gone"}'])
def test_an_unreadable_or_unknown_local_answer_goes_to_angareion(world, monkeypatch, capsys, answer):
    make_target_ready(world)
    world.sidecar.raw[TARGET] = (200, answer)
    r = send(world, monkeypatch, capsys)
    assert r.code == 0
    assert [call["argv"][0] for call in world.calls()] == ["send"]
    assert messages_of(world) == []


def test_a_404_from_the_local_sidecar_goes_to_angareion(world, monkeypatch, capsys):
    make_target_ready(world)
    r = send(world, monkeypatch, capsys)
    assert r.code == 0
    assert [call["argv"][0] for call in world.calls()] == ["send"]
    assert messages_of(world) == []


def test_an_invalid_sidecar_hook_delivers_through_angareion_without_waking(world, monkeypatch, capsys):
    agent(world)
    make_target_ready(world)
    world.setenv("AICOMM_SIDECAR", "http://192.0.2.1:8471")
    r = send(world, monkeypatch, capsys)
    assert r.code == 0
    assert [call["argv"][0] for call in world.calls()] == ["send"]
    assert world.sidecar.requests == []
    assert "不叫醒" in r.err


def test_an_invalid_sidecar_hook_with_require_wake_is_exit_4(world, monkeypatch, capsys):
    """Medium 1 (J-653-22): knowingly not woken + a recipient + --require-wake is 4."""
    agent(world)
    make_target_ready(world)
    world.setenv("AICOMM_SIDECAR", "http://192.0.2.1:8471")
    r = send(world, monkeypatch, capsys, "--require-wake")
    assert r.code == 4
    assert [call["argv"][0] for call in world.calls()] == ["send"]  # delivered once
    assert world.sidecar.requests == []
    assert f"wake: {TARGET} not-woken " in r.err
    assert "不叫醒" in r.err


def test_a_publish_failure_falls_back_and_the_message_is_still_sent(world, monkeypatch, capsys):
    agent(world)
    make_target_ready(world)
    monkeypatch.setattr(spool, "publish",
                        lambda *a, **k: spool.Publish(spool.PUBLISH_FAILED, ("disk full",)))
    r = send(world, monkeypatch, capsys)
    assert r.code == 0
    assert [call["argv"][0] for call in world.calls()] == ["send"]
    assert messages_of(world) == []
    # and the ordinary remote wake still happens
    assert world.sidecar.pokes()[0]["ref"] == FAKE_ID


def test_an_unknown_publish_says_do_not_resend_and_exits_0(world, monkeypatch, capsys):
    agent(world)
    make_target_ready(world)
    monkeypatch.setattr(spool, "publish",
                        lambda *a, **k: spool.Publish(spool.PUBLISH_UNKNOWN, ()))
    r = send(world, monkeypatch, capsys, "--require-wake")
    assert r.code == 0
    assert world.calls() == []
    assert world.sidecar.pokes() == []
    assert "勿重送" in r.err and "未知" in r.err


def test_a_published_message_with_a_durability_warning_still_exits_0(world, monkeypatch, capsys):
    agent(world)
    make_target_ready(world)
    monkeypatch.setattr(spool, "publish",
                        lambda *a, **k: spool.Publish(spool.PUBLISHED, ("持久性未確認",)))
    r = send(world, monkeypatch, capsys)
    assert r.code == 0
    assert "持久性未確認" in r.err
    assert world.sidecar.pokes()  # it still pokes


# --- the message body in a fallback is the one stdin had ------------------------------


def test_the_same_id_is_used_for_the_poke_and_stdout(world, monkeypatch, capsys):
    agent(world)
    make_target_ready(world)
    r = send(world, monkeypatch, capsys)
    message = messages_of(world)[0]
    assert r.out.splitlines()[0] == message["id"]
    assert world.sidecar.pokes()[0]["ref"] == message["id"]


def test_sending_to_myself_stores_it_and_pokes_nobody(world, monkeypatch, capsys):
    world.setenv("ANGAREION_IDENTITY", SENDER)
    agent(world, SENDER)
    make_target_ready(world, SENDER)
    r = send(world, monkeypatch, capsys, to=SENDER)
    assert r.code == 0
    assert world.calls() == []
    assert world.sidecar.pokes() == []
    assert messages_of_named(world, SENDER)
