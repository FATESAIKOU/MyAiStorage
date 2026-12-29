"""aicomm send --direct (#701 B1): the contracts D1–D9, D9a and D14 of design §7.2 and §7.4.

Every test runs against the fake sidecars of `_aicomm_fakes` (a loopback FakeSidecar, a
RawSidecar for answers http.server cannot produce, a sidecar-link dir) and the fake
`angareion`, which must never be called on this route. The outbox is a tmp dir set by
`AICOMM_DIRECT_OUTBOX`. Nothing sleeps and nothing measures wall-clock time: the one timeout
case is produced by a connection that raises, not by waiting.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import errno
import http.client
import json
import os
import re
import socket
import stat
from pathlib import Path

import pytest

from aicomm import direct, exit_codes, protocol
from _aicomm_fakes import SENDER, RawSidecar, run_aicomm
from _aicomm_fakes import aicomm_world as world  # noqa: F401  (the fixture)

RECIPIENT = "demo-pm-t1"
CHANNEL = "team-demo"
BODY = "請看這份草稿 DIRECT-BODY-TEXT"
FIXED_ID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
REPO = Path(__file__).resolve().parents[2]
DOCS = REPO / "docs" / "aicomm.md"
SKILL = REPO / "skills" / "aicomm" / "SKILL.md"


@pytest.fixture
def outbox(world, tmp_path, monkeypatch):  # noqa: F811  (the world fixture is the one above)
    path = tmp_path / "outbox"
    monkeypatch.setenv("AICOMM_DIRECT_OUTBOX", str(path))
    return path


def argv_for(*extra, to=RECIPIENT, body=BODY, channel=CHANNEL):
    argv = ["send", "--direct", "--channel", channel]
    if to is not None:
        argv += ["--to", to]
    argv += ["--body", body]
    return argv + list(extra)


def run(world, monkeypatch, capsys, argv, stdin=None):
    return run_aicomm(argv, monkeypatch, capsys, stdin=stdin)


def local_agent(world, state="idle", name=RECIPIENT):
    world.sidecar.agents[name] = {"id": name, "state": state}


def records(outbox: Path) -> list[dict]:
    if not outbox.is_dir():
        return []
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(outbox.glob("*.json"))]


def posts(world) -> list[dict]:
    return [r for r in world.sidecar.requests if r["method"] == "POST"]


def assert_nothing_sent(world, outbox):
    assert posts(world) == []
    assert world.calls() == []
    assert records(outbox) == []


def fixed_id(monkeypatch):
    monkeypatch.setattr(protocol, "new_ulid", lambda now_ms=None: FIXED_ID)
    return FIXED_ID


def base_len(channel=CHANNEL, identity=SENDER) -> int:
    """UTF-8 bytes of the poke text around an empty body (the id is always 26 characters)."""
    return len(direct.poke_text("0" * 26, identity, channel, "").encode("utf-8"))


# ---------------------------------------------------------------- D1: one id everywhere


def test_d1_one_id_in_stdout_outbox_name_content_poke_text_and_ref(world, outbox, monkeypatch, capsys):
    fixed_id(monkeypatch)
    local_agent(world)
    result = run(world, monkeypatch, capsys, argv_for())
    assert result.code == exit_codes.EXIT_OK, result.err
    assert result.out == FIXED_ID + "\n"
    assert [p.name for p in outbox.iterdir() if p.suffix == ".json"] == [f"{FIXED_ID}.json"]
    (record,) = records(outbox)
    assert record["id"] == FIXED_ID and record["message"]["id"] == FIXED_ID
    (poke,) = posts(world)
    body = json.loads(poke["body"])
    assert body["ref"] == FIXED_ID
    assert body["text"].startswith(f"[aicomm-direct v1 id={FIXED_ID} from={SENDER} ch={CHANNEL}] ")


def test_d1_build_message_runs_exactly_once(world, outbox, monkeypatch, capsys):
    calls = []
    original = protocol.build_message

    def counting(**kwargs):
        calls.append(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(protocol, "build_message", counting)
    local_agent(world)
    assert run(world, monkeypatch, capsys, argv_for()).code == exit_codes.EXIT_OK
    assert len(calls) == 1


# ---------------------------------------------------------------- D2: body and size rules


@pytest.mark.parametrize("bad", ["a\nb", "a\rb", "a\tb", "a\x7fb", "a\x00b", "a\x1bb",
                                 "a\u2028b", "a\u2029b", "trailing\n"])
def test_d2_control_characters_and_line_breaks_are_refused_before_anything(world, outbox, monkeypatch, capsys, bad):
    local_agent(world)
    result = run(world, monkeypatch, capsys, argv_for(body=bad))
    assert result.code == exit_codes.EXIT_USAGE
    assert_nothing_sent(world, outbox)


def test_d2_a_body_with_the_direct_prefix_is_refused(world, outbox, monkeypatch, capsys):
    local_agent(world)
    result = run(world, monkeypatch, capsys, argv_for(body="x [aicomm-direct v1 id=FORGED from=x] y"))
    assert result.code == exit_codes.EXIT_USAGE
    assert_nothing_sent(world, outbox)


def test_d2_a_body_that_is_not_utf8_encodable_is_refused(world, outbox, monkeypatch, capsys):
    local_agent(world)
    result = run(world, monkeypatch, capsys, argv_for(body="-"), stdin="bad \ud800 text")
    assert result.code == exit_codes.EXIT_USAGE
    assert_nothing_sent(world, outbox)


def test_d2_an_empty_body_is_refused(world, outbox, monkeypatch, capsys):
    local_agent(world)
    result = run(world, monkeypatch, capsys, argv_for(body=""))
    assert result.code == exit_codes.EXIT_USAGE
    assert_nothing_sent(world, outbox)


@pytest.mark.parametrize("total", [1000, 1001])
def test_d2_text_limit_is_1000_utf8_bytes_counting_multibyte_characters(world, outbox, monkeypatch, capsys, total):
    local_agent(world)
    room = total - base_len()
    body = "字" * (room // 3) + "a" * (room % 3)  # exactly `total` bytes of poke text
    text = direct.poke_text("0" * 26, SENDER, CHANNEL, body)
    assert len(text.encode("utf-8")) == total
    result = run(world, monkeypatch, capsys, argv_for(body=body))
    if total == 1000:
        assert result.code == exit_codes.EXIT_OK, result.err
        assert len(posts(world)) == 1
    else:
        assert result.code == exit_codes.EXIT_USAGE
        assert_nothing_sent(world, outbox)


@pytest.mark.parametrize("size", [4096, 4097])
def test_d2_json_request_limit_is_4096_bytes_as_sent(size):
    # The payload is padded to exactly `size` bytes as sent; json_fits is the check the send uses.
    empty = len(json.dumps(direct.poke_payload("", FIXED_ID, direct.VIA_PEER)).encode("utf-8"))
    payload = direct.poke_payload("x" * (size - empty), FIXED_ID, direct.VIA_PEER)
    assert len(json.dumps(payload).encode("utf-8")) == size
    assert direct.json_fits(payload) is (size == 4096)


def test_d2_the_json_limit_refuses_on_its_own_when_the_text_limit_is_lifted(world, outbox, monkeypatch, capsys):
    # With the text cap lifted, only the JSON cap is left: 3000 quotes escape to ~6000 bytes of JSON.
    monkeypatch.setattr(direct, "POKE_TEXT_MAX_BYTES", 10 ** 6)
    local_agent(world)
    result = run(world, monkeypatch, capsys, argv_for(body='"' * 3000))
    assert result.code == exit_codes.EXIT_USAGE
    assert_nothing_sent(world, outbox)


def test_d2_every_text_within_the_text_limit_fits_the_json_limit_anyway():
    # The JSON encoding of the longest text the limit allows: quotes escape to two bytes each.
    worst = '"' * (direct.POKE_TEXT_MAX_BYTES - base_len())
    text = direct.poke_text(FIXED_ID, SENDER, CHANNEL, worst)
    assert direct.fits_limits(text, FIXED_ID, (direct.VIA_LOCAL, direct.VIA_PEER))
    payload = direct.poke_payload(text, FIXED_ID, direct.VIA_PEER)
    assert len(json.dumps(payload).encode("utf-8")) < direct.POKE_JSON_MAX_BYTES


# ---------------------------------------------------------------- D3: outbox before poke


def test_d3_outbox_is_0700_directory_with_0600_file_holding_the_whole_record(world, outbox, monkeypatch, capsys):
    local_agent(world)
    assert run(world, monkeypatch, capsys, argv_for()).code == exit_codes.EXIT_OK
    assert stat.S_IMODE(os.stat(outbox).st_mode) == 0o700
    (path,) = [p for p in outbox.iterdir() if p.suffix == ".json"]
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    (record,) = records(outbox)
    assert record["status"] == "delivered"
    assert record["to"] == RECIPIENT and record["channel"] == CHANNEL
    assert record["message"]["content"] == BODY
    assert record["route"] == "local"


def test_d3_outbox_that_cannot_be_written_sends_nothing(world, tmp_path, monkeypatch, capsys):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("in the way", encoding="utf-8")  # makedirs cannot make a directory here
    monkeypatch.setenv("AICOMM_DIRECT_OUTBOX", str(blocker))
    local_agent(world)
    result = run(world, monkeypatch, capsys, argv_for())
    assert result.code == exit_codes.EXIT_REFUSED
    assert result.out == ""
    assert posts(world) == [] and world.calls() == []


def test_d3_a_failed_publish_sends_nothing_and_leaves_no_temp_file(world, outbox, monkeypatch, capsys):
    def failing(source, target):
        raise OSError(errno.EIO, "publish failed")

    monkeypatch.setattr(direct, "_rename", failing)
    local_agent(world)
    result = run(world, monkeypatch, capsys, argv_for())
    assert result.code == exit_codes.EXIT_REFUSED
    assert posts(world) == []
    assert not any(p.name.endswith(".tmp") for p in outbox.iterdir())
    assert records(outbox) == []


# ---------------------------------------------------------------- D4: routes


def test_d4_local_route_pokes_the_local_sidecar_and_never_touches_the_spool(world, outbox, monkeypatch, capsys):
    local_agent(world)
    assert run(world, monkeypatch, capsys, argv_for()).code == exit_codes.EXIT_OK
    assert len(posts(world)) == 1
    assert json.loads(posts(world)[0]["body"])["via"] == "aicomm"
    assert not world.spool_root.exists()
    assert records(outbox)[0]["route"] == "local"


def test_d4_peer_route_pokes_the_peer_with_the_same_text_and_never_the_spool(world, outbox, monkeypatch, capsys):
    peer = world.add_peer(state="idle")
    assert run(world, monkeypatch, capsys, argv_for()).code == exit_codes.EXIT_OK
    assert [r for r in world.sidecar.requests if r["method"] == "POST"] == []
    (peer_post,) = [r for r in peer.requests if r["method"] == "POST"]
    peer_body = json.loads(peer_post["body"])
    assert peer_body["via"] == "aicomm-peer"
    assert peer_body["text"].startswith(f"[aicomm-direct v1 id="), peer_body
    assert not world.spool_root.exists()
    assert records(outbox)[0]["route"] == f"peer:{peer.port}"
    assert world.calls() == []


# ---------------------------------------------------------------- D5: exit 0 / 5


def test_d5_a_queued_answer_is_exit_0_and_says_queued(world, outbox, monkeypatch, capsys):
    local_agent(world)
    world.sidecar.poke_body = b'{"poke_outcome": "queued", "poke_id": "p1"}'
    result = run(world, monkeypatch, capsys, argv_for())
    assert result.code == exit_codes.EXIT_OK
    assert "queued" in result.err
    assert records(outbox)[0]["status"] == "delivered"


@pytest.mark.parametrize("answer", [b"{}", b'{"unexpected": [1, 2]}', b"not json at all", b"[]"])
def test_d5_a_200_with_missing_or_unexpected_fields_is_still_accepted_exit_0(world, outbox, monkeypatch, capsys, answer):
    local_agent(world)
    world.sidecar.poke_body = answer
    assert run(world, monkeypatch, capsys, argv_for()).code == exit_codes.EXIT_OK


@pytest.mark.parametrize("status, payload", [
    (409, b'{"error": {"code": "agent_not_running"}}'),
    (409, b'{"error": {"code": "agent_awaiting_answer"}}'),
    # The flat shapes (`code`, a string `error`) are the same refusal (#704 §7.6).
    (409, b'{"code": "agent_not_running"}'),
    (409, b'{"error": "agent_awaiting_answer"}'),
    (400, b'{"error": {"code": "bad_request"}}'),
    (403, b'{"error": "forbidden"}'),
    (404, b'{"error": "agent_not_found"}'),
])
def test_d5_an_explicit_refusal_is_exit_5_refused_and_one_poke(world, outbox, monkeypatch, capsys, status, payload):
    local_agent(world)
    world.sidecar.poke_bodies[RECIPIENT] = (status, payload)
    result = run(world, monkeypatch, capsys, argv_for())
    assert result.code == exit_codes.EXIT_REFUSED, result.err
    assert len(posts(world)) == 1
    assert records(outbox)[0]["status"] == "refused"
    assert "可重送" in result.err


def test_d5_a_refused_connection_is_refused_and_not_sent(monkeypatch):
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()  # nothing listens here any more
    result = direct._poke("127.0.0.1", port, f"/agents/{RECIPIENT}/poke", b"{}", 1.0)
    assert result.outcome == direct.REFUSED and result.reason == direct.REASON_CONNECT


def test_d5_no_sidecar_and_no_link_is_exit_5_and_says_peer_unavailable(world, outbox, monkeypatch, capsys):
    assert run(world, monkeypatch, capsys, argv_for()).code == exit_codes.EXIT_REFUSED
    assert posts(world) == []
    # The link has no ports at all: that is "cannot look", which is never "not found".
    assert records(outbox)[0]["reason"] == direct.REASON_PEER_UNAVAILABLE


# ---------------------------------------------------------------- D6: unknown, never resent


# A 409 whose body is nested too deeply to decode is still an unknown answer, not a crash:
# `json.loads` gives up with RecursionError, which `sidecar_api.answer_fields` catches.
DEEP_JSON_409 = b'{"poke_id":' + b"[" * 200000 + b"]" * 200000 + b"}"


@pytest.mark.parametrize("status, payload", [
    (409, b'{"error": {"code": "poke_timeout"}}'),
    (409, b'{"error": {"code": "something_new"}}'),
    (500, b'{"error": "boom"}'),
    (503, b""),
    pytest.param(409, DEEP_JSON_409, id="deep-json"),
])
def test_d6_an_unknown_answer_is_exit_6_unknown_and_never_resent(world, outbox, monkeypatch, capsys, status, payload):
    local_agent(world)
    world.sidecar.poke_bodies[RECIPIENT] = (status, payload)
    result = run(world, monkeypatch, capsys, argv_for())
    assert result.code == exit_codes.EXIT_UNKNOWN, result.err
    assert len(posts(world)) == 1
    assert records(outbox)[0]["status"] == "unknown"
    assert "勿重送" in result.err
    assert re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{26}\n", result.out)  # the id is on stdout for every outcome


def _sidecar_answering(get_body: bytes, post_answer: bytes) -> RawSidecar:
    get = (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
           + str(len(get_body)).encode() + b"\r\nConnection: close\r\n\r\n" + get_body)
    return RawSidecar([get, post_answer])


def test_d6_an_unreadable_status_line_after_the_request_is_exit_6(world, outbox, monkeypatch, capsys):
    raw = _sidecar_answering(b'{"state": "idle"}', b"THIS IS NOT HTTP\r\n\r\n")
    try:
        monkeypatch.setenv("AICOMM_SIDECAR", raw.url)
        result = run(world, monkeypatch, capsys, argv_for())
    finally:
        raw.close()
    assert result.code == exit_codes.EXIT_UNKNOWN, result.err
    assert records(outbox)[0]["status"] == "unknown"


def test_d6_a_disconnect_after_the_request_is_exit_6(world, outbox, monkeypatch, capsys):
    raw = _sidecar_answering(b'{"state": "idle"}', b"")  # the sidecar reads the poke and hangs up
    try:
        monkeypatch.setenv("AICOMM_SIDECAR", raw.url)
        result = run(world, monkeypatch, capsys, argv_for())
    finally:
        raw.close()
    assert result.code == exit_codes.EXIT_UNKNOWN, result.err
    assert records(outbox)[0]["status"] == "unknown"


def test_d6_a_timeout_after_the_request_is_exit_6(world, outbox, monkeypatch, capsys):
    class TimesOutOnPost(http.client.HTTPConnection):
        def request(self, method, *args, **kwargs):
            self._sent_method = method
            return super().request(method, *args, **kwargs)

        def getresponse(self):
            if getattr(self, "_sent_method", None) == "POST":
                raise socket.timeout("timed out after the request was sent")
            return super().getresponse()

    monkeypatch.setattr(http.client, "HTTPConnection", TimesOutOnPost)
    local_agent(world)
    result = run(world, monkeypatch, capsys, argv_for())
    assert result.code == exit_codes.EXIT_UNKNOWN, result.err
    # The client hung up on its own thread before this side parsed the request (that is what the
    # timeout manufactures), so wait for the fake sidecar to have recorded it - an event, not a
    # sleep - and fail here, not on the count, if it never comes (#1047).
    assert world.sidecar.wait_for_poke(), "the fake sidecar never received the POST"
    assert len(posts(world)) == 1
    assert records(outbox)[0]["status"] == "unknown"


def test_d6_a_failed_result_write_after_an_accept_is_exit_6(world, outbox, monkeypatch, capsys):
    real = direct._rename
    calls = {"n": 0}

    def fail_second(source, target):
        calls["n"] += 1
        if calls["n"] == 2:  # the first publish is the pending record; the second is the result
            raise OSError(errno.EIO, "result write failed")
        return real(source, target)

    monkeypatch.setattr(direct, "_rename", fail_second)
    local_agent(world)
    result = run(world, monkeypatch, capsys, argv_for())
    assert result.code == exit_codes.EXIT_UNKNOWN, result.err
    assert len(posts(world)) == 1
    assert "勿重送" in result.err
    assert records(outbox)[0]["status"] == "pending"


# ---------------------------------------------------------------- D7: no automatic action


def test_d7_a_pending_record_from_a_crash_is_kept_and_never_sent_again(world, outbox, monkeypatch, capsys):
    crashed_id = fixed_id(monkeypatch)
    real_deliver = direct.deliver

    def crash(*args, **kwargs):
        raise KeyboardInterrupt  # the process dies after the outbox is written, before the poke

    monkeypatch.setattr(direct, "deliver", crash)
    local_agent(world)
    with pytest.raises(KeyboardInterrupt):
        run(world, monkeypatch, capsys, argv_for())
    (pending,) = records(outbox)
    assert pending["id"] == crashed_id and pending["status"] == "pending"
    assert posts(world) == []

    # The next run is an ordinary one: it must not pick up or re-send the pending record.
    monkeypatch.setattr(direct, "deliver", real_deliver)
    monkeypatch.setattr(protocol, "new_ulid", lambda now_ms=None: "01BX5ZZKBKACTAV9WEVGEMMVRY")
    other = run(world, monkeypatch, capsys, argv_for(body="second"))
    assert other.code == exit_codes.EXIT_OK
    assert [json.loads(p["body"])["ref"] for p in posts(world)] == ["01BX5ZZKBKACTAV9WEVGEMMVRY"]
    still = [r for r in records(outbox) if r["id"] == crashed_id]
    assert still and still[0]["status"] == "pending"


# ---------------------------------------------------------------- D8: the notice is unverified


def test_d8_the_notice_names_the_sender_once_and_is_one_line(world, outbox, monkeypatch, capsys):
    local_agent(world)
    assert run(world, monkeypatch, capsys, argv_for()).code == exit_codes.EXIT_OK
    text = json.loads(posts(world)[0]["body"])["text"]
    assert "\n" not in text and "\r" not in text
    assert text.count(direct.PREFIX_TAG) == 1
    assert f"from={SENDER}" in text
    assert text.endswith(direct.TAIL)


def test_d8_there_is_no_from_or_id_flag_to_forge_the_sender(world, outbox, monkeypatch, capsys):
    local_agent(world)
    for extra in (["--from", "someone-else-pm-t1"], ["--id", FIXED_ID]):
        result = run(world, monkeypatch, capsys, argv_for(*extra))
        assert result.code == exit_codes.EXIT_USAGE
    assert_nothing_sent(world, outbox)


# ---------------------------------------------------------------- D9: flag matrix, stdin, no interrupt


@pytest.mark.parametrize("extra", [
    ["--mention", "demo-pm-t2"],
    ["--in-reply-to", "01ABCDEFGHJKMNPQRSTVWXYZ01"],
    ["--urgency", "0"],
    ["--urgency", "5"],
    ["--ticket", "repo#1"],
    ["--ref", "a=b"],
    ["--no-wake"],
    ["--interrupt"],
    ["--require-wake"],
])
def test_d9_every_refused_flag_is_exit_1_and_writes_nothing(world, outbox, monkeypatch, capsys, extra):
    local_agent(world)
    result = run(world, monkeypatch, capsys, argv_for(*extra))
    assert result.code == exit_codes.EXIT_USAGE, result.err
    assert_nothing_sent(world, outbox)


def test_d9_a_missing_to_is_exit_1_and_writes_nothing(world, outbox, monkeypatch, capsys):
    local_agent(world)
    result = run(world, monkeypatch, capsys, argv_for(to=None))
    assert result.code == exit_codes.EXIT_USAGE
    assert_nothing_sent(world, outbox)


def test_d9_body_dash_reads_stdin_drops_one_trailing_newline_and_never_interrupts(world, outbox, monkeypatch, capsys):
    local_agent(world)
    result = run(world, monkeypatch, capsys, argv_for(body="-"), stdin="hello from stdin\n")
    assert result.code == exit_codes.EXIT_OK, result.err
    (record,) = records(outbox)
    assert record["message"]["content"] == "hello from stdin"
    payload = json.loads(posts(world)[0]["body"])
    assert payload["interrupt"] is False


def test_d9_a_stdin_that_is_not_utf8_is_exit_1(world, outbox, monkeypatch, capsys):
    class NotUtf8:
        def read(self):
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    local_agent(world)
    monkeypatch.setattr("sys.stdin", NotUtf8())
    result = run_aicomm(argv_for(body="-"), monkeypatch, capsys)
    assert result.code == exit_codes.EXIT_USAGE
    assert_nothing_sent(world, outbox)


def test_d9_the_ordinary_send_still_exits_4_for_require_wake(world, outbox, monkeypatch, capsys):
    # The route is separate: a non-direct send keeps the exit 4 contract (#653 wording).
    world.sidecar.agents[RECIPIENT] = {"id": RECIPIENT, "state": "exited"}
    result = run_aicomm(["send", "--channel", CHANNEL, "--to", RECIPIENT, "--body", "x", "--require-wake"],
                        monkeypatch, capsys)
    assert result.code == exit_codes.EXIT_NOT_WOKEN


# ---------------------------------------------------------------- D14: nothing is removed


def test_d14_a_full_disk_sends_nothing_and_existing_outbox_files_are_kept(world, outbox, monkeypatch, capsys):
    outbox.mkdir(mode=0o700)
    old = outbox / "01ARZ3NDEKTSV4RRFFQ69G5FAW.json"
    old.write_text('{"status": "unknown"}', encoding="utf-8")

    def no_space(fd):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "fsync", no_space)
    local_agent(world)
    result = run(world, monkeypatch, capsys, argv_for())
    assert result.code == exit_codes.EXIT_REFUSED
    assert posts(world) == []
    assert old.read_text(encoding="utf-8") == '{"status": "unknown"}'
    assert [p.name for p in outbox.iterdir()] == [old.name]


def test_d14_a_successful_send_removes_no_old_record(world, outbox, monkeypatch, capsys):
    outbox.mkdir(mode=0o700)
    old = outbox / "01ARZ3NDEKTSV4RRFFQ69G5FAW.json"
    old.write_text('{"status": "delivered"}', encoding="utf-8")
    local_agent(world)
    assert run(world, monkeypatch, capsys, argv_for()).code == exit_codes.EXIT_OK
    assert old.exists()


# ---------------------------------------------------------------- D9a: the wording lock


def _direct_section(path: Path) -> str:
    """The text of the section whose heading names `--direct`, up to the next `## ` heading."""
    text = path.read_text(encoding="utf-8")
    match = re.search(r"^## [^\n]*--direct[^\n]*\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    assert match, f"{path.name} has no `--direct` section"
    return match.group(1)


@pytest.mark.parametrize("path", [DOCS, SKILL])
def test_d9a_direct_section_says_outbox_and_sidecar_accepted(path):
    section = _direct_section(path)
    assert "outbox 已落盤且 sidecar 受理" in section


@pytest.mark.parametrize("path", [DOCS, SKILL])
def test_d9a_direct_section_never_calls_exit_0_delivered(path):
    section = _direct_section(path)
    for match in re.finditer("已送達", section):
        before = section[max(0, match.start() - 4):match.start()]
        assert "不" in before or "非" in before, f"{path.name}: 「已送達」 used without a negation near it"
