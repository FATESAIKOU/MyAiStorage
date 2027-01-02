import _guard  # noqa: F401  (T8: these helpers need isolation)

"""aicomm inbox with two sources, and `--wait` with a local spool (#653 PR A)."""

import json
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from _aicomm_fakes import FAKE_ID, SENDER, make_message, make_ready, put_local, run_aicomm
from _aicomm_fakes import aicomm_world as world  # noqa: F401  (the fixture)
from aicomm import cli, inbox, protocol, spool

REPO = Path(__file__).resolve().parents[2]
OTHER_ID = "01BBBBBBBBBBBBBBBBBBBBBBBB"


def ready(world):
    return make_ready(world.spool_root, SENDER)


def local(world, *, content="本機信", message_id=None, at=None, **kwargs):
    message = make_message(identity="demo-pm-t1", to=SENDER, content=content,
                           message_id=message_id, at=at, **kwargs)
    put_local(world.spool_root, SENDER, message)
    return message


def remote_json(*messages: dict) -> str:
    """What `angareion read --json` prints: the frozen shape plus `received_at`."""
    return json.dumps([{**{key: message.get(key) for key in protocol.MESSAGE_KEYS},
                        "received_at": message.get("received_at")} for message in messages],
                      indent=2, ensure_ascii=False) + "\n"


def remote(*, content="遠端信", message_id=FAKE_ID, at="2026-12-01T10:00:00+00:00",
           received_at="2026-12-01T10:00:01+00:00") -> dict:
    return make_message(identity="demo-pm-t1", to=SENDER, content=content,
                        message_id=message_id, at=at, attachments=[]) | {
        "received_at": received_at}


# --- plain inbox: two sources ----------------------------------------------------------


def test_inbox_creates_messages_and_the_ready_marker_last(world, monkeypatch, capsys):
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 0
    base = Path(world.spool_root) / SENDER
    assert (base / "messages").is_dir()
    assert json.loads((base / "ready.json").read_text(encoding="utf-8")) == {
        "version": 1, "identity": SENDER}
    assert (base / "messages").stat().st_mode & 0o777 == 0o700


def test_an_empty_local_spool_keeps_todays_verbatim_remote_output(world, monkeypatch, capsys):
    world.setenv("FAKE_ANG_READ_OUT", "from: demo-pm-t1\nhello\n")
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 0
    assert r.out == "from: demo-pm-t1\nhello\n"
    assert world.calls() == [{"argv": ["read", "--json"], "stdin": ""}]
    # line 68 above: local spool available now always passes --json to angareion read


def test_local_and_remote_are_delivered_in_one_order(world, monkeypatch, capsys):
    early = local(world, content="早", message_id="01AAAAAAAAAAAAAAAAAAAAAAAA",
                  at="2026-12-01T10:00:00.100000+00:00")
    late = local(world, content="晚", message_id="01CCCCCCCCCCCCCCCCCCCCCCCC",
                 at="2026-12-01T10:00:00.900000+00:00")
    middle = remote(content="中", at="2026-12-01T10:00:00.500000+00:00")
    world.setenv("FAKE_ANG_READ_OUT", remote_json(middle))
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 0
    assert world.calls() == [{"argv": ["read", "--json"], "stdin": ""}]
    header_order = [line for line in r.out.splitlines() if line.startswith("[")]
    assert [early["content"] in r.out, middle["content"] in r.out, late["content"] in r.out] == [True] * 3
    positions = [r.out.index(text) for text in ("早", "中", "晚")]
    assert positions == sorted(positions)
    assert len(header_order) == 3


def test_json_is_one_array_with_the_frozen_fields_and_received_at(world, monkeypatch, capsys):
    mine = local(world, content="本機", message_id="01AAAAAAAAAAAAAAAAAAAAAAAA",
                 at="2026-12-01T10:00:00.100000+00:00")
    theirs = remote(content="遠端", at="2026-12-01T10:00:00.500000+00:00")
    world.setenv("FAKE_ANG_READ_OUT", remote_json(theirs))
    r = run_aicomm(["inbox", "--json"], monkeypatch, capsys)
    assert r.code == 0
    data = json.loads(r.out)
    assert [item["id"] for item in data] == [mine["id"], theirs["id"]]
    assert data[0]["received_at"] is None
    assert data[1]["received_at"] == theirs["received_at"]
    for item in data:
        assert set(item) == set(protocol.MESSAGE_KEYS) | {"received_at"}


def test_a_message_seen_in_both_sources_is_delivered_once(world, monkeypatch, capsys):
    message = local(world, content="同一則", message_id=FAKE_ID,
                    at="2026-12-01T10:00:00+00:00")
    world.setenv("FAKE_ANG_READ_OUT", remote_json(remote(content="同一則", message_id=FAKE_ID,
                                                        at="2026-12-01T10:00:00+00:00")))
    r = run_aicomm(["inbox", "--json"], monkeypatch, capsys)
    assert r.code == 0
    data = json.loads(r.out)
    assert len(data) == 1
    assert data[0]["id"] == message["id"]
    assert data[0]["received_at"] is not None  # the remote copy won


def test_a_successful_remote_read_still_relays_its_stderr(world, monkeypatch, capsys):
    """Medium 3 (J-653-22): a warning on a successful remote read is not dropped."""
    ready(world)
    local(world, content="本機")
    theirs = remote(content="遠端")

    def fake(command, input_text=None):
        assert command[0] == "read"
        return 0, remote_json(theirs), "angareion: 提醒：頻道快滿了\n"

    monkeypatch.setattr(cli, "_angareion", fake)
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 0
    assert "提醒：頻道快滿了" in r.err
    assert "本機" in r.out and "遠端" in r.out


def test_remote_and_local_messages_have_the_same_layout_for_the_same_message(world, monkeypatch, capsys):
    """One message by both routes prints the same text (design §5 item 3)."""
    from angareion.cli import _format_message
    from angareion.messages import Message

    message = local(world, content="多行\n第二行\n", message_id="01AAAAAAAAAAAAAAAAAAAAAAAA",
                    at="2026-12-01T10:00:00+00:00")
    world.setenv("FAKE_ANG_READ_OUT", "")
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    ours = r.out
    theirs = _format_message(Message(from_=message["from"], to=message["to"],
                                     channel=message["channel"], urgency=message["urgency"],
                                     content=message["content"], attachments=[],
                                     id=message["id"], at=message["at"]))
    assert ours == theirs


def test_measured_delivery_records_the_read_state(world, monkeypatch, capsys):
    message = local(world)
    world.setenv("FAKE_ANG_READ_OUT", "")
    run_aicomm(["inbox"], monkeypatch, capsys)
    state = json.loads((Path(world.spool_root) / SENDER / "read.json").read_text(encoding="utf-8"))
    assert state["version"] == 1
    assert message["id"] in state["read"]
    # and a second inbox does not print it again
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert "本機信" not in r.out


def test_json_with_only_a_local_message_is_still_one_array(world, monkeypatch, capsys):
    message = local(world)
    world.setenv("FAKE_ANG_READ_OUT", "")
    r = run_aicomm(["inbox", "--json"], monkeypatch, capsys)
    assert r.code == 0
    data = json.loads(r.out)
    assert [item["id"] for item in data] == [message["id"]]
    assert data[0]["received_at"] is None


def test_a_failed_read_record_only_warns_and_may_replay(world, monkeypatch, capsys):
    message = local(world)
    world.setenv("FAKE_ANG_READ_OUT", "")
    flag = {"fail": True}
    original = spool.Reader.mark_delivered

    def refuse(self, *args, **kwargs):
        if flag["fail"]:
            raise spool.SpoolError("disk full")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(spool.Reader, "mark_delivered", refuse)
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 0
    assert "本機信" in r.out and "重播" in r.err
    state_path = Path(world.spool_root) / SENDER / "read.json"
    if state_path.exists():
        assert message["id"] not in json.loads(state_path.read_text(encoding="utf-8"))["read"]
    # nothing was recorded: the next reader gets it again (the documented replay)
    flag["fail"] = False
    again = run_aicomm(["inbox"], monkeypatch, capsys)
    assert "本機信" in again.out


def test_the_plain_and_mentioned_modes_share_the_local_read_state(world, monkeypatch, capsys):
    local(world)
    world.setenv("FAKE_ANG_READ_OUT", "")
    run_aicomm(["inbox"], monkeypatch, capsys)
    r = run_aicomm(["inbox", "--mentioned"], monkeypatch, capsys)
    assert r.code == 0
    assert "本機信" not in r.out
    assert world.calls()[-1]["argv"] == ["read", "--mentioned", "--json"]


def test_mentioned_delivers_local_direct_mail_too(world, monkeypatch, capsys):
    local(world)
    world.setenv("FAKE_ANG_READ_OUT", "")
    r = run_aicomm(["inbox", "--mentioned"], monkeypatch, capsys)
    assert r.code == 0
    assert "本機信" in r.out
    assert world.calls() == [{"argv": ["read", "--mentioned", "--json"], "stdin": ""}]


def test_a_remote_error_still_delivers_the_local_mail_and_keeps_the_code(world, monkeypatch, capsys):
    message = local(world)
    world.setenv("FAKE_ANG_READ_EXIT", "2")
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 2
    assert "本機信" in r.out
    assert "下次會再出現" in r.err
    # C-1: exit != 0 means local mail is NOT marked read, and appears again next time.
    state_path = Path(world.spool_root) / SENDER / "read.json"
    if state_path.exists():
        assert message["id"] not in json.loads(state_path.read_text(encoding="utf-8"))["read"]
    world.setenv("FAKE_ANG_READ_EXIT", "0")
    world.setenv("FAKE_ANG_READ_OUT", "")
    again = run_aicomm(["inbox"], monkeypatch, capsys)
    assert again.code == 0
    assert "本機信" in again.out


def test_c2_remote_error_with_json_keeps_local_unread_and_one_json_array(world, monkeypatch, capsys):
    message = local(world)
    world.setenv("FAKE_ANG_READ_EXIT", "2")
    r = run_aicomm(["inbox", "--json"], monkeypatch, capsys)
    assert r.code == 2
    data = json.loads(r.out)
    assert [item["id"] for item in data] == [message["id"]]
    assert "下次會再出現" in r.err
    state_path = Path(world.spool_root) / SENDER / "read.json"
    if state_path.exists():
        assert message["id"] not in json.loads(state_path.read_text(encoding="utf-8"))["read"]
    world.setenv("FAKE_ANG_READ_EXIT", "0")
    world.setenv("FAKE_ANG_READ_OUT", "[]\n")
    again = run_aicomm(["inbox", "--json"], monkeypatch, capsys)
    assert again.code == 0
    assert [item["id"] for item in json.loads(again.out)] == [message["id"]]


def test_c3_local_failed_with_remote_mail_exits_0_and_warns(world, monkeypatch, capsys):
    local(world)
    path = Path(world.spool_root) / SENDER / "read.json"
    path.write_text("{oops", encoding="utf-8")
    path.chmod(0o600)
    world.setenv("FAKE_ANG_READ_OUT", "remote text\n")
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 0
    assert r.out == "remote text\n"
    assert "停止讀取" in r.err
    assert "同機收信區沒讀到" in r.err


def test_c3_local_failed_with_empty_remote_exits_2_without_empty_hint(world, monkeypatch, capsys):
    local(world)
    path = Path(world.spool_root) / SENDER / "read.json"
    path.write_text("{oops", encoding="utf-8")
    path.chmod(0o600)
    world.setenv("FAKE_ANG_READ_OUT", "")
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 2
    assert "沒有新信" not in r.err
    assert "這次沒讀完" in r.err


def test_c3_json_local_failed_with_empty_remote_exits_2_without_empty_hint(world, monkeypatch, capsys):
    local(world)
    path = Path(world.spool_root) / SENDER / "read.json"
    path.write_text("{oops", encoding="utf-8")
    path.chmod(0o600)
    world.setenv("FAKE_ANG_READ_OUT", "[]\n")
    r = run_aicomm(["inbox", "--json"], monkeypatch, capsys)
    assert r.code == 2
    assert "沒有新信" not in r.err
    assert "這次沒讀完" in r.err
    assert json.loads(r.out) == []


def test_c4_wait_remote_error_after_child_exit_0_keeps_local_unread(world, monkeypatch, capsys):
    ready(world)
    message = local(world, content="等完遠端失敗")
    world.setenv("FAKE_ANG_READ_EXIT", "2")
    monkeypatch.setattr(inbox, "_deliver_local_if_any", lambda *a, **k: False)
    short_poll(monkeypatch)
    r = run_aicomm(["inbox", "--wait", "5"], monkeypatch, capsys)
    assert r.code == 2
    assert "等完遠端失敗" in r.out
    assert "下次會再出現" in r.err
    state_path = Path(world.spool_root) / SENDER / "read.json"
    if state_path.exists():
        assert message["id"] not in json.loads(state_path.read_text(encoding="utf-8"))["read"]


def test_c5_broken_pipe_during_emit_does_not_mark_local_read(world, monkeypatch, capsys):
    message = local(world, content="破管信")
    world.setenv("FAKE_ANG_READ_OUT", "")

    def broken_emit(messages, as_json):
        raise BrokenPipeError(32, "Broken pipe")

    monkeypatch.setattr(inbox, "_emit", broken_emit)
    with pytest.raises(BrokenPipeError):
        run_aicomm(["inbox"], monkeypatch, capsys)
    state_path = Path(world.spool_root) / SENDER / "read.json"
    if state_path.exists():
        assert message["id"] not in json.loads(state_path.read_text(encoding="utf-8"))["read"]


def test_c6_local_message_arriving_during_remote_read_is_delivered(world, monkeypatch, capsys):
    """C-6: a local message written while `angareion read` runs is still delivered in the same run."""
    ready(world)
    theirs = remote(content="遠端信", at="2026-12-01T10:00:00.500000+00:00")
    arrived = {}

    def fake(command, input_text=None):
        assert command[0] == "read"
        arrived["msg"] = local(world, content="讀遠端時才到",
                               at="2026-12-01T10:00:00.100000+00:00")
        return 0, remote_json(theirs), ""

    monkeypatch.setattr(cli, "_angareion", fake)
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 0
    assert "讀遠端時才到" in r.out and "遠端信" in r.out
    assert r.out.index("讀遠端時才到") < r.out.index("遠端信")
    state = json.loads((Path(world.spool_root) / SENDER / "read.json").read_text(encoding="utf-8"))
    assert arrived["msg"]["id"] in state["read"]


def test_c6_json_local_message_arriving_during_remote_read_is_delivered(world, monkeypatch, capsys):
    ready(world)
    theirs = remote(content="遠端JSON", at="2026-12-01T10:00:00.500000+00:00")
    arrived = {}

    def fake(command, input_text=None):
        assert command == ["read", "--json"]
        arrived["msg"] = local(world, content="讀遠端時才到JSON",
                               at="2026-12-01T10:00:00.100000+00:00")
        return 0, remote_json(theirs), ""

    monkeypatch.setattr(cli, "_angareion", fake)
    r = run_aicomm(["inbox", "--json"], monkeypatch, capsys)
    assert r.code == 0
    data = json.loads(r.out)
    assert [item["id"] for item in data] == [arrived["msg"]["id"], theirs["id"]]
    state = json.loads((Path(world.spool_root) / SENDER / "read.json").read_text(encoding="utf-8"))
    assert arrived["msg"]["id"] in state["read"]


def test_c7_wait_local_message_arriving_during_remote_read_is_delivered(world, monkeypatch, capsys):
    ready(world)
    theirs = remote(content="等完遠端信", at="2026-12-01T10:00:00.500000+00:00")
    arrived = {}

    def fake(command, input_text=None):
        assert command[0] == "read"
        arrived["msg"] = local(world, content="wait讀遠端時才到",
                               at="2026-12-01T10:00:00.100000+00:00")
        return 0, remote_json(theirs), ""

    monkeypatch.setattr(cli, "_angareion", fake)
    monkeypatch.setattr(inbox, "_deliver_local_if_any", lambda *a, **k: False)
    short_poll(monkeypatch)
    r = run_aicomm(["inbox", "--wait", "5"], monkeypatch, capsys)
    assert r.code == 0
    assert "wait讀遠端時才到" in r.out and "等完遠端信" in r.out
    state = json.loads((Path(world.spool_root) / SENDER / "read.json").read_text(encoding="utf-8"))
    assert arrived["msg"]["id"] in state["read"]


def test_c8_empty_local_and_empty_remote_json_prints_empty_hint(world, monkeypatch, capsys):
    ready(world)
    world.setenv("FAKE_ANG_READ_OUT", "[]\n")
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 0
    assert "沒有新信" in r.err


def test_no_local_mail_keeps_json_output_verbatim(world, monkeypatch, capsys):
    ready(world)
    raw = '[ ]\n'
    world.setenv("FAKE_ANG_READ_OUT", raw)
    r = run_aicomm(["inbox", "--json"], monkeypatch, capsys)
    assert r.code == 0
    assert r.out == raw


def test_unreadable_remote_json_is_still_passed_through_after_the_local_mail(
        world, monkeypatch, capsys):
    """J-653-23: the cursor already moved, so the raw answer is the only copy left."""
    local(world, content="本機信")
    world.setenv("FAKE_ANG_READ_OUT", "not json: from demo-pm-t1\n")
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 0
    assert world.calls() == [{"argv": ["read", "--json"], "stdin": ""}]
    # The local mail comes first, then the remote answer verbatim: nothing is dropped.
    assert "本機信" in r.out
    assert r.out.index("本機信") < r.out.index("not json")
    assert r.out.endswith("not json: from demo-pm-t1\n")
    assert [line for line in r.err.splitlines() if "已原樣轉出" in line] == [
        inbox.SPOOL_REMOTE_UNREADABLE]


def test_a_truncated_remote_json_array_is_still_passed_through(world, monkeypatch, capsys):
    """Partial JSON is unreadable, not empty: its text still reaches the reader."""
    local(world, content="本機信")
    partial = '[{"id": "01FAKEMSG0000000000000000B", "content": "遠端信"\n'
    world.setenv("FAKE_ANG_READ_OUT", partial)
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 0
    assert "本機信" in r.out and "遠端信" in r.out
    assert r.out.index("本機信") < r.out.index("遠端信")
    assert r.out.endswith(partial)
    assert [line for line in r.err.splitlines() if "已原樣轉出" in line] == [
        inbox.SPOOL_REMOTE_UNREADABLE]


def test_a_remote_array_with_a_non_message_is_passed_through_not_filtered(
        world, monkeypatch, capsys):
    """A list that is not all message objects cannot be merged either (J-653-23)."""
    local(world, content="本機信")
    mixed = '[{"id": "01FAKEMSG0000000000000000B"}, "unexpected"]\n'
    world.setenv("FAKE_ANG_READ_OUT", mixed)
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 0
    assert r.out.endswith(mixed)
    assert [line for line in r.err.splitlines() if "已原樣轉出" in line] == [
        inbox.SPOOL_REMOTE_UNREADABLE]


def test_an_empty_remote_success_is_still_explained_and_the_local_mail_delivered(
        world, monkeypatch, capsys):
    """Empty output with exit 0: an explanation, exit 0, and the local mail delivered."""
    message = local(world, content="本機信")
    world.setenv("FAKE_ANG_READ_OUT", "")
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 0
    assert "本機信" in r.out
    assert [line for line in r.err.splitlines() if "已原樣轉出" in line] == [
        inbox.SPOOL_REMOTE_UNREADABLE]
    state = json.loads((Path(world.spool_root) / SENDER / "read.json").read_text(encoding="utf-8"))
    assert message["id"] in state["read"]


def test_a_non_utf8_remote_answer_is_replaced_not_dropped_or_a_crash(world, monkeypatch, capsys):
    """High 1 (J-653-24): a byte that is not UTF-8 must not raise, nor lose the remote mail."""
    message = local(world, content="本機信")
    raw = "not json: 壞".encode("utf-8") + b"\xff\n"
    world.setenv("FAKE_ANG_READ_RAW_HEX", raw.hex())
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 0
    assert "本機信" in r.out
    assert r.out.index("本機信") < r.out.index("not json")
    assert r.out.endswith("not json: 壞\ufffd\n")  # the bad byte came through as a replacement
    assert [line for line in r.err.splitlines() if "已原樣轉出" in line] == [
        inbox.SPOOL_REMOTE_UNREADABLE]
    state = json.loads((Path(world.spool_root) / SENDER / "read.json").read_text(encoding="utf-8"))
    assert message["id"] in state["read"]


def test_a_non_utf8_remote_answer_without_local_mail_is_relayed_too(world, monkeypatch, capsys):
    world.setenv("FAKE_ANG_READ_RAW_HEX", b"from: demo-pm-t1\n\xfe\n".hex())
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 0
    assert r.out == "from: demo-pm-t1\n\ufffd\n"


def test_json_keeps_one_document_and_sends_the_unreadable_remote_text_to_stderr(
        world, monkeypatch, capsys):
    """Medium 1 (J-653-24): `--json` stdout stays one array; the raw answer is not dropped."""
    message = local(world, content="本機信")
    world.setenv("FAKE_ANG_READ_OUT", "not json: from demo-pm-t1\n")
    r = run_aicomm(["inbox", "--json"], monkeypatch, capsys)
    assert r.code == 0
    assert [item["id"] for item in json.loads(r.out)] == [message["id"]]
    assert [line for line in r.err.splitlines() if "已原樣轉出" in line] == [
        inbox.SPOOL_REMOTE_UNREADABLE]
    assert inbox.SPOOL_REMOTE_RAW in r.err.splitlines()
    assert "not json: from demo-pm-t1" in r.err


def test_json_without_local_mail_passes_remote_through_verbatim(world, monkeypatch, capsys):
    # #1100: `--json` with no local mail passes remote output through verbatim, stderr empty.
    world.setenv("FAKE_ANG_READ_OUT", "not json\n")
    r = run_aicomm(["inbox", "--json"], monkeypatch, capsys)
    assert r.code == 0
    assert r.out == "not json\n"
    assert r.err == ""


def test_a_corrupt_local_file_is_reported_kept_and_not_delivered(world, monkeypatch, capsys):
    ready(world)
    good = local(world, content="好的")
    broken = Path(world.spool_root) / SENDER / "messages" / "01ZZZZZZZZZZZZZZZZZZZZZZZZ.json"
    broken.write_text("{not json", encoding="utf-8")
    broken.chmod(0o600)
    world.setenv("FAKE_ANG_READ_OUT", "")
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 0
    assert "好的" in r.out and "not json" not in r.out
    assert broken.exists() and "壞掉" in r.err
    assert good["id"] in json.loads(
        (Path(world.spool_root) / SENDER / "read.json").read_text(encoding="utf-8"))["read"]


def test_a_bad_read_state_stops_local_reading_and_says_so(world, monkeypatch, capsys):
    local(world)
    path = Path(world.spool_root) / SENDER / "read.json"
    path.write_text("{oops", encoding="utf-8")
    path.chmod(0o600)
    world.setenv("FAKE_ANG_READ_OUT", "remote text\n")
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 0
    assert r.out == "remote text\n"
    assert "停止讀取" in r.err


def test_cleanup_after_seven_days_runs_on_every_inbox(world, monkeypatch, capsys):
    old = local(world, content="七天前的")
    fresh = local(world, content="今天的")
    base = Path(world.spool_root) / SENDER
    state = {"version": 1, "read": {
        old["id"]: (datetime.now(timezone.utc) - timedelta(days=8)).isoformat(),
        fresh["id"]: datetime.now(timezone.utc).isoformat(),
    }}
    (base / "read.json").write_text(json.dumps(state), encoding="utf-8")
    (base / "read.json").chmod(0o600)
    world.setenv("FAKE_ANG_READ_OUT", "")
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 0
    assert not (base / "messages" / (old["id"] + ".json")).exists()
    assert (base / "messages" / (fresh["id"] + ".json")).exists()


def test_an_unread_body_is_never_cleaned_up(world, monkeypatch, capsys):
    message = local(world)
    base = Path(world.spool_root) / SENDER
    stale = (datetime.now(timezone.utc) - timedelta(days=400)).isoformat()
    (base / "read.json").write_text(
        json.dumps({"version": 1, "read": {"01ZZZZZZZZZZZZZZZZZZZZZZZZ": stale}}),
        encoding="utf-8")
    (base / "read.json").chmod(0o600)
    world.setenv("FAKE_ANG_READ_OUT", "")
    run_aicomm(["inbox"], monkeypatch, capsys)
    # the unread body is delivered now, so its stamp is today; the old tombstone stays
    assert (base / "messages" / (message["id"] + ".json")).exists()
    state = json.loads((base / "read.json").read_text(encoding="utf-8"))["read"]
    assert "01ZZZZZZZZZZZZZZZZZZZZZZZZ" in state


# --- wait ------------------------------------------------------------------------------


def short_poll(monkeypatch):
    monkeypatch.setattr(inbox, "WAIT_POLL_INTERVAL", 0.02)


def test_wait_returns_a_local_message_at_once_and_never_reads_remotely(world, monkeypatch, capsys):
    ready(world)
    local(world, content="等到的本機信")
    world.setenv("FAKE_ANG_WAIT_SLEEP", "30")
    world.setenv("FAKE_ANG_READ_OUT", "SHOULD-NOT-BE-READ\n")
    short_poll(monkeypatch)
    r = run_aicomm(["inbox", "--wait", "30"], monkeypatch, capsys)
    assert r.code == 0
    assert "等到的本機信" in r.out
    assert "SHOULD-NOT-BE-READ" not in r.out
    assert [call["argv"][0] for call in world.calls()] in ([], ["wait"])  # no remote read


def test_wait_picks_up_a_message_that_arrives_while_it_waits(world, monkeypatch, capsys, tmp_path):
    ready(world)
    pidfile = tmp_path / "wait.pid"
    world.setenv("FAKE_ANG_WAIT_SLEEP", "30")
    world.setenv("FAKE_ANG_WAIT_PIDFILE", str(pidfile))
    short_poll(monkeypatch)
    prepared = make_message(identity="demo-pm-t1", to=SENDER, content="後來才到")

    def drop_in():
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not (pidfile.exists() and pidfile.read_text().strip()):
            time.sleep(0.01)  # only once the child is really running
        path = Path(world.spool_root) / SENDER / "messages" / (prepared["id"] + ".json")
        path.write_text(json.dumps(protocol.envelope(prepared), ensure_ascii=False),
                        encoding="utf-8")
        path.chmod(0o600)

    thread = threading.Thread(target=drop_in, daemon=True)
    thread.start()
    r = run_aicomm(["inbox", "--wait", "30"], monkeypatch, capsys)
    thread.join(5)
    assert r.code == 0 and "後來才到" in r.out
    assert [call["argv"][0] for call in world.calls()] in ([], ["wait"])
    with pytest.raises(ProcessLookupError):
        os.kill(int(pidfile.read_text()), 0)


def test_a_broken_local_write_still_reaps_the_wait_child(world, monkeypatch, capsys, tmp_path):
    """High 2 (J-653-22): a failed local write must not leave our wait child behind."""
    ready(world)
    local(world, content="印到壞掉的管線")
    pidfile = tmp_path / "wait.pid"
    world.setenv("FAKE_ANG_WAIT_SLEEP", "30")
    world.setenv("FAKE_ANG_WAIT_PIDFILE", str(pidfile))
    short_poll(monkeypatch)

    def broken(*args, **kwargs):
        _wait_for_file(pidfile)  # the child is really running when the write fails
        raise BrokenPipeError(32, "Broken pipe")

    monkeypatch.setattr(inbox, "_emit_locals", broken)
    with pytest.raises(BrokenPipeError):
        run_aicomm(["inbox", "--wait", "30"], monkeypatch, capsys)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.kill(int(pidfile.read_text()), 0)
        except ProcessLookupError:
            break
        time.sleep(0.02)
    else:
        pytest.fail("the wait child was left running after a broken local write")
    assert [call["argv"][0] for call in world.calls()] == ["wait"]


def test_wait_remote_first_reads_with_todays_flags_when_nothing_is_local(world, monkeypatch, capsys):
    ready(world)
    world.setenv("FAKE_ANG_READ_OUT", "from: demo-pm-t1\nhello\n")
    short_poll(monkeypatch)
    r = run_aicomm(["inbox", "--wait", "5"], monkeypatch, capsys)
    assert r.code == 0 and r.out == "from: demo-pm-t1\nhello\n"
    assert [call["argv"] for call in world.calls()] == [
        ["wait", "--timeout", "5"], ["read", "--json"]]


def test_wait_then_reads_both_sources_when_the_child_finishes_first(world, monkeypatch, capsys):
    ready(world)
    mine = local(world, content="本機也有")
    world.setenv("FAKE_ANG_READ_OUT", remote_json(remote(content="遠端先到")))
    # the child ends first; the local spool could not be looked at during the wait
    monkeypatch.setattr(inbox, "_deliver_local_if_any", lambda *a, **k: False)
    short_poll(monkeypatch)
    r = run_aicomm(["inbox", "--wait", "5"], monkeypatch, capsys)
    assert r.code == 0
    assert r.out.index("遠端先到") < r.out.index("本機也有")
    assert [call["argv"] for call in world.calls()] == [
        ["wait", "--timeout", "5"], ["read", "--json"]]
    state = json.loads((Path(world.spool_root) / SENDER / "read.json").read_text(encoding="utf-8"))
    assert mine["id"] in state["read"]


def test_wait_timeout_relays_the_childs_stderr_and_never_reads(world, monkeypatch, capsys):
    ready(world)
    world.setenv("FAKE_ANG_WAIT_EXIT", "3")
    world.setenv("FAKE_ANG_WAIT_ERR", "angareion: 等不到\n")
    short_poll(monkeypatch)
    r = run_aicomm(["inbox", "--wait", "5"], monkeypatch, capsys)
    assert r.code == 3
    assert "等不到" in r.err
    assert [call["argv"][0] for call in world.calls()] == ["wait"]


def test_wait_backend_error_relays_and_never_reads(world, monkeypatch, capsys):
    ready(world)
    world.setenv("FAKE_ANG_WAIT_EXIT", "2")
    world.setenv("FAKE_ANG_WAIT_ERR", "angareion: 後端錯\n")
    short_poll(monkeypatch)
    r = run_aicomm(["inbox", "--wait", "5"], monkeypatch, capsys)
    assert r.code == 2
    assert "後端錯" in r.err
    assert [call["argv"][0] for call in world.calls()] == ["wait"]


def test_wait_zero_still_starts_the_child_and_looks_locally(world, monkeypatch, capsys):
    ready(world)
    local(world, content="零秒也先看本機")
    world.setenv("FAKE_ANG_WAIT_EXIT", "3")
    short_poll(monkeypatch)
    r = run_aicomm(["inbox", "--wait", "0"], monkeypatch, capsys)
    assert r.code == 0 and "零秒也先看本機" in r.out
    assert [call["argv"][0] for call in world.calls()] in ([], ["wait"])


def test_a_message_that_lands_just_after_the_child_ends_is_delivered(world, monkeypatch, capsys, tmp_path):
    """Brief ⑤-1: the last local look happens even when the child exited (here with 3)."""
    ready(world)
    prepared = make_message(identity="demo-pm-t1", to=SENDER, content="子行程結束才到")
    staged = tmp_path / "staged.json"
    staged.write_text(json.dumps(protocol.envelope(prepared), ensure_ascii=False), encoding="utf-8")
    staged.chmod(0o600)
    world.setenv("FAKE_ANG_WAIT_EXIT", "3")
    world.setenv("FAKE_ANG_WAIT_COPY",
                 f"{staged}::{Path(world.spool_root) / SENDER / 'messages' / (prepared['id'] + '.json')}")
    short_poll(monkeypatch)
    r = run_aicomm(["inbox", "--wait", "5"], monkeypatch, capsys)
    assert r.code == 0, r.err
    assert "子行程結束才到" in r.out
    assert [call["argv"][0] for call in world.calls()] == ["wait"]


def test_wait_keeps_polling_a_child_that_stays_running(world, monkeypatch, capsys):
    ready(world)
    world.setenv("FAKE_ANG_WAIT_EXIT", "3")
    calls = {"count": 0}
    original = inbox._deliver_local_if_any

    def counted(*args, **kwargs):
        calls["count"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(inbox, "_deliver_local_if_any", counted)
    world.setenv("FAKE_ANG_WAIT_SLEEP", "0.15")
    short_poll(monkeypatch)
    r = run_aicomm(["inbox", "--wait", "5"], monkeypatch, capsys)
    assert r.code == 3
    assert calls["count"] >= 2          # the spool is looked at more than once
    assert inbox.WAIT_POLL_INTERVAL <= 1.0  # and at most a second apart by default


def test_a_held_lock_never_blocks_the_wait(world, monkeypatch, capsys):
    """Brief ⑤-2: a busy read.lock skips this round's local look, not the wait."""
    ready(world)
    message = local(world)
    world.setenv("FAKE_ANG_WAIT_EXIT", "3")
    short_poll(monkeypatch)
    reader = spool.Reader(str(world.spool_root), SENDER)
    lock = reader.open_lock(blocking=True)
    lock.__enter__()
    try:
        started = time.monotonic()
        r = run_aicomm(["inbox", "--wait", "0"], monkeypatch, capsys)
        elapsed = time.monotonic() - started
    finally:
        lock.__exit__(None, None, None)
    assert r.code == 3                    # the child's answer, not "there is mail"
    assert "本機信" not in r.out
    assert elapsed < 5
    # the message is still there for the next reader
    world.setenv("FAKE_ANG_READ_OUT", "")
    again = run_aicomm(["inbox"], monkeypatch, capsys)
    assert "本機信" in again.out


def test_without_a_local_identity_wait_behaves_like_today(world, monkeypatch, capsys):
    world.setenv("ANGAREION_IDENTITY", "Not A Name")  # #759: unset is refused; an illegal name has no local path
    world.setenv("FAKE_ANG_READ_OUT", "hi\n")
    r = run_aicomm(["inbox", "--wait", "5"], monkeypatch, capsys)
    assert r.code == 0 and r.out == "hi\n"
    assert [call["argv"] for call in world.calls()] == [
        ["wait", "--timeout", "5"], ["read"]]


def test_wait_does_not_scan_the_spool_without_a_local_identity(world, monkeypatch, capsys):
    # A message sits in the spool, but this run has no usable identity: it is not read.
    local(world)
    world.setenv("ANGAREION_IDENTITY", "Not A Name")  # #759: unset is refused; an illegal name has no local path
    world.setenv("FAKE_ANG_WAIT_EXIT", "3")
    short_poll(monkeypatch)
    r = run_aicomm(["inbox", "--wait", "5"], monkeypatch, capsys)
    assert r.code == 3
    assert "本機信" not in r.out
    assert [call["argv"][0] for call in world.calls()] == ["wait"]


# --- signals (a real subprocess, so the parent can be signalled) -----------------------


def _child_env(world, tmp_path: Path) -> dict:
    world.setenv("FAKE_ANG_WAIT_SLEEP", "30")
    world.setenv("FAKE_ANG_WAIT_PIDFILE", str(tmp_path / "wait.pid"))
    env = {**os.environ}
    env["PYTHONPATH"] = str(REPO / "src")
    return env


def _wait_for_file(path: Path, timeout=10.0) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists() and path.read_text().strip():
            return int(path.read_text())
        time.sleep(0.02)
    raise AssertionError("the wait child never wrote its pid")


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_the_parent_cleans_up_its_child_and_dies_by_the_signal(world, tmp_path, signum):
    ready(world)
    env = _child_env(world, tmp_path)
    proc = subprocess.Popen([sys.executable, "-m", "aicomm", "inbox", "--wait", "30"],
                            env=env, cwd=str(REPO), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    try:
        child = _wait_for_file(tmp_path / "wait.pid")
        proc.send_signal(signum)
        stdout, stderr = proc.communicate(timeout=15)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    assert proc.returncode == -signum, (stdout, stderr)  # not 0: the signal stays the cause
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.02)
    else:
        raise AssertionError("the wait child was left behind")


def test_first_read_notice_survives_remote_and_merged_json(world, monkeypatch, capsys):
    notice = "First read window starts at 2026-10-10T12:00:00Z; older messages: angareion log --since 2026-10-10T12:00:00Z\n"
    theirs = remote(content="窗口內")
    monkeypatch.setattr(cli, "_angareion", lambda command, input_text=None: (0, remote_json(theirs), notice))
    result = run_aicomm(["inbox", "--json"], monkeypatch, capsys)
    assert result.code == 0 and json.loads(result.out)[0]["content"] == "窗口內"
    assert result.err == notice
    local(world, content="本機")
    result = run_aicomm(["inbox", "--json"], monkeypatch, capsys)
    assert result.code == 0 and {m["content"] for m in json.loads(result.out)} == {"窗口內", "本機"}
    assert result.err == notice


def test_first_read_notice_survives_wait_and_read(world, monkeypatch, capsys):
    notice = "First read window starts at 2026-10-10T12:00:00Z; older messages: angareion log --since 2026-10-10T12:00:00Z\n"
    world.setenv("FAKE_ANG_WAIT_ERR", notice)
    monkeypatch.setattr(cli, "_angareion", lambda command, input_text=None: (0, remote_json(remote()), notice))
    result = run_aicomm(["inbox", "--wait", "1", "--json"], monkeypatch, capsys)
    assert result.code == 0 and len(json.loads(result.out)) == 1
    assert result.err.count(notice) == 2
