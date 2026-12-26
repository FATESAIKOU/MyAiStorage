"""Unit tests for the Claude Code adapter (test-plan: U-RV-02, U-IMP-04,
U-IMP-05, U-CON-04/05, encode rule, collect-None; review CL1-CL14).

Fixtures are hand-written and self-made (test-plan 0.3); fake_claude covers
--version / --resume, launched through a sh wrapper so the invocation does
not depend on the user's python3 shim (CL3). AGORA_CLAUDE_HOME comes from
tests/conftest.py (isolated per test) and CLAUDE_CONFIG_DIR is always
removed, so the real ~/.claude is never touched (CL4).
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import base64
import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from agora.agents import claude as C
from agora.agents import base
from agora.agents.base import AgentError, Launch

FIX = Path(__file__).parent.parent / "fixtures" / "claude"
FAKE = Path(__file__).parent.parent / "fakes" / "fake_claude.py"
SID = "11111111-2222-4333-8444-555555555555"


@pytest.fixture(autouse=True)
def no_config_dir(monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)


@pytest.fixture()
def claude_env(tmp_path, monkeypatch):
    home = Path(os.environ["AGORA_CLAUDE_HOME"])
    proj = home / ".claude" / "projects" / "-tmp-my-proj-v2"
    proj.mkdir(parents=True)
    shutil.copy(FIX / "cl-basic.jsonl", proj / f"{SID}.jsonl")
    aux_src = FIX / "cl-aux" / SID
    if aux_src.is_dir():
        shutil.copytree(aux_src, proj / SID)
    fake_home = tmp_path / "fake-home"
    fake_home.mkdir()
    wrapper = tmp_path / "claude"  # CL3: sh wrapper, no shebang roulette
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_HOME", str(fake_home))
    monkeypatch.setenv("AGORA_CLAUDE_CMD", str(wrapper))
    return {"home": home, "proj": proj, "fake_home": fake_home,
            "wrapper": wrapper}


def read_main(exported) -> tuple[list[str], dict]:
    doc = json.loads(exported.raw.decode("utf-8"))
    return doc["main"], doc["aux"]


# --- encode rule (CL1) -------------------------------------------------------

@pytest.mark.parametrize(("path", "want"), [
    ("/tmp/my-proj.v2", "-tmp-my-proj-v2"),
    ("/private/tmp/agora-spike-impl2/proj", "-private-tmp-agora-spike-impl2-proj"),
    ("/a.b/c.d.e/f", "-a-b-c-d-e-f"),
    ("/tmp/a_b 專案.v2", "-tmp-a-b----v2"),  # _, space, CJK, . each -> one -
])
def test_encode_project_dir(path, want):
    assert C.encode_project_dir(path) == want


# --- home priority (CL4) -----------------------------------------------------

def test_home_priority_agora_first(tmp_path, monkeypatch):
    assert C.projects_dir().name == "projects"
    assert C.projects_dir().parent == Path(os.environ["AGORA_CLAUDE_HOME"]) / ".claude"


def test_home_priority_config_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("AGORA_CLAUDE_HOME")
    cfg = tmp_path / "cfg"
    proj = cfg / "projects" / "-tmp-my-proj-v2"
    proj.mkdir(parents=True)
    shutil.copy(FIX / "cl-basic.jsonl", proj / f"{SID}.jsonl")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("AGORA_CLAUDE_CMD", "/nonexistent/zz-claude")
    e = C.ADAPTER.export(SID)
    assert e.session_id == SID
    assert e.dir == "/tmp/my-proj.v2"


# --- export ------------------------------------------------------------------

def test_export_model_is_the_last_assistant_one(claude_env):  # design v4 source.model
    assert C.ADAPTER.export(SID).model == "zz-model"
    proj = claude_env["proj"]
    lines = [json.loads(line) for line in (proj / f"{SID}.jsonl").read_text().splitlines()]
    assistants = [o for o in lines if o.get("type") == "assistant"]
    last = assistants[-1]
    last["message"]["model"] = "zz-model-newer"
    (proj / f"{SID}.jsonl").write_text(
        "\n".join(json.dumps(o, ensure_ascii=False) for o in lines) + "\n")
    assert C.ADAPTER.export(SID).model == "zz-model-newer"


def test_export_model_none_when_no_model_field(claude_env):
    proj = claude_env["proj"]
    lines = []
    for line in (proj / f"{SID}.jsonl").read_text().splitlines():
        o = json.loads(line)
        if o.get("type") == "assistant":
            o["message"].pop("model", None)
        lines.append(json.dumps(o, ensure_ascii=False))
    (proj / f"{SID}.jsonl").write_text("\n".join(lines) + "\n")
    assert C.ADAPTER.export(SID).model is None


def test_export_basic(claude_env):
    e = C.ADAPTER.export(SID)
    assert e.session_id == SID
    assert e.dir == "/tmp/my-proj.v2"  # from jsonl cwd, not the dir name (N9)
    assert e.title == "CSV 轉 Markdown 的規劃"  # summary line wins
    assert e.created_at == "2026-10-02T01:00:00.000Z"  # first present timestamp
    assert e.agent_version == "2.1.286"  # last present version field, no CLI call
    assert e.message_count == 6  # 3 user + 3 assistant; local/meta noise excluded
    main, aux = read_main(e)
    assert len(main) == 16
    assert sorted(aux) == ["subagents/agent-0123456789abcdef.jsonl",
                           "subagents/agent-0123456789abcdef.meta.json"]
    assert all(json.loads(line)["sessionId"] == SID for line in main)


def test_export_hint_dir(claude_env):
    e = C.ADAPTER.export(SID, hint_dir="/tmp/my-proj.v2")
    assert e.session_id == SID and e.message_count == 6
    # A wrong hint falls back to the glob and still finds it.
    assert C.ADAPTER.export(SID, hint_dir="/tmp/nowhere").session_id == SID
    with pytest.raises(AgentError):
        C.ADAPTER.export("00000000-0000-4000-8000-000000000000",
                         hint_dir="/tmp/nowhere")


def test_export_title_falls_back_to_first_user_text(claude_env):
    proj = claude_env["proj"]
    lines = (proj / f"{SID}.jsonl").read_text().splitlines()
    lines = [line for line in lines if json.loads(line).get("type") != "summary"]
    (proj / f"{SID}.jsonl").write_text("\n".join(lines) + "\n")
    e = C.ADAPTER.export(SID)
    assert e.title == "把 CSV 轉成 Markdown 表格，先列三個步驟"
    long_title = "字" * 100
    lines[0] = json.dumps({**json.loads(lines[0]),
                           "message": {"role": "user", "content": long_title}})
    (proj / f"{SID}.jsonl").write_text("\n".join(lines) + "\n")
    assert C.ADAPTER.export(SID).title == "字" * 60


def test_export_created_at_skips_lines_without_timestamp(claude_env):
    proj = claude_env["proj"]
    lines = (proj / f"{SID}.jsonl").read_text().splitlines()
    first = json.loads(lines[0])
    del first["timestamp"]
    lines.insert(0, json.dumps({"type": "summary", "sessionId": SID}))
    lines[1] = json.dumps(first)
    (proj / f"{SID}.jsonl").write_text("\n".join(lines) + "\n")
    # First line (summary) and second (user) have no timestamp: the
    # attachment's timestamp wins.
    assert C.ADAPTER.export(SID).created_at == "2026-10-02T01:00:01.000Z"


def test_export_version_from_last_line_no_cli(claude_env, monkeypatch):
    # P3: agent_version comes from the jsonl; the CLI is never called.
    monkeypatch.setenv("AGORA_CLAUDE_CMD", "/nonexistent/zz-claude")
    assert C.ADAPTER.export(SID).agent_version == "2.1.286"


def test_export_partial_last_line_dropped(claude_env, capsys):
    proj = claude_env["proj"]
    shutil.copy(FIX / "cl-partial.jsonl", proj / f"{SID}.jsonl")
    e = C.ADAPTER.export(SID)
    main, _aux = read_main(e)
    assert len(main) == 16  # the half-written 17th line is gone (S10)
    assert e.message_count == 6
    assert "最後一行" in capsys.readouterr().err


def test_export_blank_lines_skipped_and_binary_rejected(claude_env, tmp_path):
    proj = claude_env["proj"]
    text = (proj / f"{SID}.jsonl").read_text()
    (proj / f"{SID}.jsonl").write_text(text + "\n   \n", encoding="utf-8")
    assert C.ADAPTER.export(SID).message_count == 6  # CL8: blanks skipped
    (proj / f"{SID}.jsonl").write_bytes(b"\xff\xfe not utf-8")
    with pytest.raises(AgentError):
        C.ADAPTER.export(SID)


def test_export_missing_raises(claude_env):
    with pytest.raises(AgentError):
        C.ADAPTER.export("00000000-0000-4000-8000-000000000000")


def test_export_no_version_anywhere_gives_none(claude_env):
    proj = claude_env["proj"]
    lines = [json.dumps({k: v for k, v in json.loads(line).items() if k != "version"})
             for line in (proj / f"{SID}.jsonl").read_text().splitlines()]
    (proj / f"{SID}.jsonl").write_text("\n".join(lines) + "\n")
    assert C.ADAPTER.export(SID).agent_version is None


# --- turns (U-RV-02, CL2, CL10) ------------------------------------------------

def body_of(claude_env, raw=None):
    from agora.agents.base import format_reading
    return format_reading(C.ADAPTER.turns(raw if raw is not None
                                          else C.ADAPTER.export(SID).raw))


def test_turns_basic(claude_env):
    body = body_of(claude_env)
    assert "把 CSV 轉成 Markdown 表格" in body
    assert "三個步驟" in body
    assert "[tool] Bash" in body
    assert "[tool] WebSearch" in body  # server_tool_use is still a tool call
    assert "ZZTOOLOUT" not in body  # tool results are skipped
    assert "ZZWEBOUT" not in body
    assert "ZZTHINK" not in body  # thinking is skipped
    assert "command-name" not in body  # CL2: local commands are noise
    assert "Caveat" not in body  # CL2: isMeta lines are noise
    assert "[skip" not in body  # summary/system/meta/bookkeeping are silent
    assert "之前在做表格轉換的規劃" in body  # isCompactSummary is kept


def test_turns_truncates_long_tool_input(claude_env):
    body = body_of(claude_env)
    long_line = next(line for line in body.splitlines()
                     if line.startswith("[tool] Bash") and "xxx" in line)
    assert long_line.endswith("…")
    assert len(long_line.split(" ", 2)[2]) <= 201


def test_turns_unknown_type_is_skipped_explicitly():
    raw = json.dumps({
        "format": C.FORMAT,
        "main": ['{"type": "user", "sessionId": "s", "message": "hi"}',
                 '{"type": "zzwidget", "sessionId": "s", "message": {"role": "user", "content": "x"}}',  # #948: needs a message
                 '{"type": "assistant", "sessionId": "s", "message": {"content": [{"text": "x"}]}}'],
        "aux": {},
    }).encode()
    turns = C.ADAPTER.turns(raw)
    assert ("user", ["[skip zzwidget]"]) in turns
    assert any("[skip ]" in line for _role, lines in turns for line in lines)  # CL10


# --- native() round-trip (design v5 5.4) ---------------------------------------

def test_native_round_trip_keeps_the_text(claude_env):
    """turns -> native -> turns: identical turns come back.

    native() writes one line per turn in order, so even the grouping survives.
    """
    raw = C.ADAPTER.export(SID).raw
    turns = C.ADAPTER.turns(raw)
    assert turns, "the fixture has turns"
    again = C.ADAPTER.turns(C.ADAPTER.native(turns))
    assert again == turns
    assert base.format_reading(again) == base.format_reading(turns)


def test_native_builds_a_loadable_jsonl(claude_env, tmp_path):
    turns = [("user", ["把 CSV 轉成 Markdown 表格，先列三個步驟"]),
             ("assistant", ["1. 讀檔", "2. 組表頭", "3. 輸出資料列"])]
    raw = C.ADAPTER.native(turns)
    doc = json.loads(raw.decode("utf-8"))
    assert doc["format"] == C.FORMAT and doc["aux"] == {}
    lines = [json.loads(line) for line in doc["main"]]
    assert [o["type"] for o in lines] == ["user", "assistant"]  # alternating
    assert lines[0]["parentUuid"] is None
    assert lines[1]["parentUuid"] == lines[0]["uuid"]           # chained
    assert all(o["sessionId"] == C.PLACEHOLDER_ID for o in lines)
    assert all(o["cwd"] == C.PLACEHOLDER_CWD for o in lines)
    stamps = [o["timestamp"] for o in lines]
    assert stamps == sorted(stamps) and len(set(stamps)) == 2
    # Text survives as-is (no tool lines invented, nothing trimmed).
    assert C.ADAPTER.turns(raw) == turns
    assert base.format_reading(C.ADAPTER.turns(raw)) == base.format_reading(turns)

    # And start_native loads it: no sessionId/cwd placeholder survives.
    workdir = (tmp_path / "proj").resolve()
    workdir.mkdir()
    launch = C.ADAPTER.start_native(raw, workdir)
    written = [json.loads(line) for line in
               (claude_env["home"] / ".claude" / "projects"
                / C.encode_project_dir(workdir) / f"{launch.agent_session_id}.jsonl"
                ).read_text(encoding="utf-8").splitlines()]
    assert [o["sessionId"] for o in written] == [launch.agent_session_id] * 2
    assert [o["cwd"] for o in written] == [str(workdir)] * 2
    assert launch.before_count == 2


def test_native_writes_the_given_turns_in_order(claude_env):
    """cli guarantees user-first and strictly alternating turns; we keep the order."""
    turns = [("user", ["一句話", "同一則的第二句"]),
             ("assistant", ["回應一"]), ("user", ["追問"]), ("assistant", ["回應二"])]
    lines = [json.loads(line) for line
             in json.loads(C.ADAPTER.native(turns).decode("utf-8"))["main"]]
    assert [o["type"] for o in lines] == ["user", "assistant", "user", "assistant"]
    assert [b["text"] for b in lines[0]["message"]["content"]] == ["一句話", "同一則的第二句"]
    assert C.ADAPTER.turns(C.ADAPTER.native(turns)) == turns


def test_native_of_empty_turns_is_still_valid(claude_env):
    doc = json.loads(C.ADAPTER.native([]).decode("utf-8"))
    assert doc["main"] == [] and C.ADAPTER.turns(C.ADAPTER.native([])) == []


# --- append_native (F4: the fork goes on A's own conversation) --------------

FORK = [("user", ["ZZFORK 從 agora:01ABC（title: 表格排版）fork"]),
        ("assistant", ["ZZFORK 知道了，等你的指示。"])]

#: what a session file really ends with: bookkeeping, and not one of these lines
#: has a uuid (design「接在原生 raw 後面」).
BOOKKEEPING = ['{"type": "summary", "sessionId": "s", "summary": "尾部的簿記"}',
               '{"type": "last-prompt", "sessionId": "s", "lastPrompt": "x", "leafUuid": "u7"}',
               '{"type": "cost-state", "sessionId": "s", "totalCostUSD": 0.02}',
               '{"type": "mode", "sessionId": "s", "mode": "default"}']


def unpack(raw: bytes) -> dict:
    return json.loads(raw.decode("utf-8"))


def main_lines(raw: bytes) -> list[str]:
    return unpack(raw)["main"]


def objects(raw: bytes) -> list[dict]:
    return [json.loads(line) for line in main_lines(raw)]


def walked_back(line: dict, by_uuid: dict) -> list[str]:
    """The uuids `claude --resume` follows, newest first, as far back as it goes."""
    seen, current = [], line.get("uuid")
    while current and current not in seen:
        seen.append(current)
        parent = by_uuid.get(current)
        current = parent.get("parentUuid") if isinstance(parent, dict) else None
    return seen


def repacked(raw: bytes, extra_lines: list[str], drop: str | None = None) -> bytes:
    lines = [line for line in main_lines(raw)
             if drop is None or json.loads(line).get("uuid") != drop]
    return C._pack_raw(lines + extra_lines, unpack(raw)["aux"])


def added(out: bytes, original: bytes) -> list[dict]:
    """The lines `append_native` added, in order (the stand-in reply is one of them)."""
    return objects(out)[len(main_lines(original)):]


def test_append_native_hangs_the_new_turns_off_the_last_uuid_line(claude_env):
    """F4, the part that fails silently: the anchor is the last line that has a
    uuid, not the last line. A real file ends with summary / last-prompt /
    cost-state / mode, and `--resume` walks parentUuid back from the newest leaf -
    hang the fork off the tail and the agent opens a conversation with none of A in
    it, and nothing says so."""
    raw = repacked(C.ADAPTER.export(SID).raw, BOOKKEEPING)
    last_line_of_a = objects(raw)[-len(BOOKKEEPING) - 1]
    assert last_line_of_a["type"] == "user"        # A ends on a question
    added_lines = added(C.ADAPTER.append_native(raw, FORK), raw)
    assert added_lines[0]["parentUuid"] == last_line_of_a["uuid"]
    assert added_lines[0]["message"]["content"][0]["text"] == base.NO_REPLY


def test_append_native_chains_back_to_the_first_line_of_a(claude_env):
    """The walk itself: from the newest leaf, every parentUuid back to A's first
    line resolves, so the fork's turns sit on the whole conversation and not on a
    fragment of it."""
    raw = repacked(C.ADAPTER.export(SID).raw, BOOKKEEPING)
    out = C.ADAPTER.append_native(raw, FORK)
    lines, added_lines = objects(out), added(out, raw)
    by_uuid = {o["uuid"]: o for o in lines if "uuid" in o}
    walked = walked_back(lines[-1], by_uuid)
    assert walked[-1] == objects(raw)[0]["uuid"]
    assert len(walked) == len({o["uuid"] for o in lines if "uuid" in o})
    assert walked[:len(added_lines)] == [o["uuid"] for o in reversed(added_lines)]
    assert walked[len(added_lines)] == objects(raw)[-len(BOOKKEEPING) - 1]["uuid"]


def test_append_native_chains_the_turns_to_each_other(claude_env):
    raw = repacked(C.ADAPTER.export(SID).raw, BOOKKEEPING, drop="b4444444-2222-4333-8444-555555555555")
    added_lines = added(C.ADAPTER.append_native(raw, FORK), raw)
    assert len(added_lines) == len(FORK)          # no stand-in reply this time
    assert [o["type"] for o in added_lines] == ["user", "assistant"]
    assert added_lines[1]["parentUuid"] == added_lines[0]["uuid"]
    assert added_lines[0]["isSidechain"] is False


def test_append_native_stands_in_for_a_question_nobody_answered(claude_env):
    """W1: the fixture ends on the compact-summary user turn, so A's last question
    is still open. Without a stand-in reply the fork's own first line would land on
    it and read as its answer."""
    raw = C.ADAPTER.export(SID).raw
    assert C.ADAPTER.turns(raw)[-1][0] == "user"
    assert C.ADAPTER.turns(C.ADAPTER.append_native(raw, FORK)) == \
        C.ADAPTER.turns(raw) + [("assistant", [base.NO_REPLY])] + FORK


def test_append_native_adds_no_stand_in_reply_when_a_ends_with_an_answer(claude_env):
    raw = repacked(C.ADAPTER.export(SID).raw, [], drop="b4444444-2222-4333-8444-555555555555")
    assert C.ADAPTER.turns(raw)[-1][0] == "assistant"
    assert C.ADAPTER.turns(C.ADAPTER.append_native(raw, FORK)) == C.ADAPTER.turns(raw) + FORK


def tool_raw(*, answered: bool) -> bytes:
    """A session that stopped on a tool call, and whether the result ever came."""
    asked = {"type": "assistant", "sessionId": "s", "uuid": "u3", "parentUuid": "u2",
             "isSidechain": False, "message": {"role": "assistant", "content": [
                 {"type": "text", "text": "ZZ 我查一下"},
                 {"type": "tool_use", "id": "toolu_9", "name": "Bash",
                  "input": {"command": "ls"}}]}}
    answered_line = {"type": "user", "sessionId": "s", "uuid": "u4", "parentUuid": "u3",
                     "isSidechain": False, "message": {"role": "user", "content": [
                         {"type": "tool_result", "tool_use_id": "toolu_9", "content": "a.csv"}]}}
    main = ['{"type": "user", "sessionId": "s", "uuid": "u2", "parentUuid": null,'
            ' "isSidechain": false, "message": {"role": "user", "content": "ZZ 看一下檔案"}}',
            json.dumps(asked, ensure_ascii=False)]
    if answered:
        main.append(json.dumps(answered_line, ensure_ascii=False))
    return C._pack_raw(main, {})


def test_append_native_stands_in_for_a_tool_use_that_never_came_back(claude_env):
    """A run killed mid-tool leaves a tool_use with no tool_result: the same trap as
    an unanswered question, and the same stand-in reply in front of the fork."""
    raw = tool_raw(answered=False)
    assert C.ADAPTER.turns(C.ADAPTER.append_native(raw, FORK)) == \
        C.ADAPTER.turns(raw) + [("assistant", [base.NO_REPLY])] + FORK


def test_append_native_leaves_a_answered_tool_use_alone(claude_env):
    raw = tool_raw(answered=True)
    assert C.ADAPTER.turns(C.ADAPTER.append_native(raw, FORK)) == C.ADAPTER.turns(raw) + FORK


def test_append_native_stands_in_when_only_the_first_of_two_tools_came_back(claude_env):
    """Two calls in one turn, the first one's result home and the second one's not:
    the unfinished one is still a question."""
    raw = C._pack_raw([
        '{"type": "user", "sessionId": "s", "uuid": "u2", "parentUuid": null,'
        ' "isSidechain": false, "message": {"role": "user", "content": "ZZ 兩件事"}}',
        '{"type": "assistant", "sessionId": "s", "uuid": "u3", "parentUuid": "u2",'
        ' "isSidechain": false, "message": {"role": "assistant", "content": ['
        '{"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "ls"}},'
        '{"type": "tool_use", "id": "toolu_2", "name": "Bash", "input": {"command": "cat"}}]}}',
        '{"type": "user", "sessionId": "s", "uuid": "u4", "parentUuid": "u3",'
        ' "isSidechain": false, "message": {"role": "user", "content": ['
        '{"type": "tool_result", "tool_use_id": "toolu_1", "content": "a.csv"}]}}',
    ], {})
    assert C.ADAPTER.turns(C.ADAPTER.append_native(raw, FORK)) == \
        C.ADAPTER.turns(raw) + [("assistant", [base.NO_REPLY])] + FORK


def test_two_tool_lines_with_the_second_answered_and_the_first_not(claude_env):
    """The same shape the first of the pair, in the order a real run writes them: two
    lines of tool_use, and the result that came back is the second one's.

    Starting the collection at the last line that said something would begin at the
    second tool_use, see its result, and call the turn finished - while the first call
    is still unanswered (review M1).
    """
    raw = C._pack_raw([
        '{"type": "user", "sessionId": "s", "uuid": "u2", "parentUuid": null,'
        ' "isSidechain": false, "message": {"role": "user", "content": "ZZ 兩件事"}}',
        '{"type": "assistant", "sessionId": "s", "uuid": "u3", "parentUuid": "u2",'
        ' "isSidechain": false, "message": {"role": "assistant", "content": ['
        '{"type": "tool_use", "id": "toolu_1", "name": "Read", "input": {"path": "a"}}]}}',
        '{"type": "assistant", "sessionId": "s", "uuid": "u4", "parentUuid": "u3",'
        ' "isSidechain": false, "message": {"role": "assistant", "content": ['
        '{"type": "tool_use", "id": "toolu_2", "name": "Grep", "input": {"q": "b"}}]}}',
        '{"type": "user", "sessionId": "s", "uuid": "u5", "parentUuid": "u4",'
        ' "isSidechain": false, "message": {"role": "user", "content": ['
        '{"type": "tool_result", "tool_use_id": "toolu_2", "content": "b.txt"}]}}',
    ], {})
    # the tool_use calls really are two lines, and the result names the second one
    assert [lines for role, lines in C.ADAPTER.turns(raw) if role == "assistant"] == \
        [["[tool] Read {'path': 'a'}"], ["[tool] Grep {'q': 'b'}"]]
    added = objects(C.ADAPTER.append_native(raw, FORK))[len(objects(raw)):]
    assert added[0]["message"]["content"][0]["text"] == base.NO_REPLY
    assert added[0]["parentUuid"] == "u5"          # hangs off the line that came last


def test_both_tools_answered_in_two_lines_needs_no_stand_in(claude_env):
    """The other half of that pair: both results are home, so nothing is outstanding."""
    raw = C._pack_raw([
        '{"type": "user", "sessionId": "s", "uuid": "u2", "parentUuid": null,'
        ' "isSidechain": false, "message": {"role": "user", "content": "ZZ 兩件事"}}',
        '{"type": "assistant", "sessionId": "s", "uuid": "u3", "parentUuid": "u2",'
        ' "isSidechain": false, "message": {"role": "assistant", "content": ['
        '{"type": "tool_use", "id": "toolu_1", "name": "Read", "input": {"path": "a"}}]}}',
        '{"type": "assistant", "sessionId": "s", "uuid": "u4", "parentUuid": "u3",'
        ' "isSidechain": false, "message": {"role": "assistant", "content": ['
        '{"type": "tool_use", "id": "toolu_2", "name": "Grep", "input": {"q": "b"}}]}}',
        '{"type": "user", "sessionId": "s", "uuid": "u5", "parentUuid": "u4",'
        ' "isSidechain": false, "message": {"role": "user", "content": ['
        '{"type": "tool_result", "tool_use_id": "toolu_2", "content": "b.txt"},'
        '{"type": "tool_result", "tool_use_id": "toolu_1", "content": "a.txt"}]}}',
    ], {})
    assert C.ADAPTER.turns(C.ADAPTER.append_native(raw, FORK)) == C.ADAPTER.turns(raw) + FORK


def test_append_native_leaves_both_tools_answered(claude_env):
    """The other half of the pair: two calls, two results, nothing outstanding."""
    raw = C._pack_raw([
        '{"type": "user", "sessionId": "s", "uuid": "u2", "parentUuid": null,'
        ' "isSidechain": false, "message": {"role": "user", "content": "ZZ 兩件事"}}',
        '{"type": "assistant", "sessionId": "s", "uuid": "u3", "parentUuid": "u2",'
        ' "isSidechain": false, "message": {"role": "assistant", "content": ['
        '{"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "ls"}},'
        '{"type": "tool_use", "id": "toolu_2", "name": "Bash", "input": {"command": "cat"}}]}}',
        '{"type": "user", "sessionId": "s", "uuid": "u4", "parentUuid": "u3",'
        ' "isSidechain": false, "message": {"role": "user", "content": ['
        '{"type": "tool_result", "tool_use_id": "toolu_1", "content": "a.csv"},'
        '{"type": "tool_result", "tool_use_id": "toolu_2", "content": "x"}]}}',
    ], {})
    assert C.ADAPTER.turns(C.ADAPTER.append_native(raw, FORK)) == C.ADAPTER.turns(raw) + FORK


def test_an_old_unanswered_tool_call_is_not_this_session_s_business(claude_env):
    """The collection starts at the last turn that said something: a tool_use from
    three exchanges ago has not been answered, but the conversation moved on since,
    and the fork is not standing in for it."""
    raw = tool_raw(answered=False)
    raw = C._pack_raw(main_lines(raw) + [
        json.dumps({"type": "user", "sessionId": "s", "uuid": "u5", "parentUuid": "u4",
                    "isSidechain": False, "message": {"role": "user", "content": "ZZ 換個話題"}},
                   ensure_ascii=False),
        json.dumps({"type": "assistant", "sessionId": "s", "uuid": "u6", "parentUuid": "u5",
                    "isSidechain": False, "message": {"role": "assistant", "content": [
                        {"type": "text", "text": "ZZ 好啊"}]}}, ensure_ascii=False),
    ], {})
    assert C.ADAPTER.turns(C.ADAPTER.append_native(raw, FORK)) == C.ADAPTER.turns(raw) + FORK


def test_append_native_ignores_a_line_type_it_does_not_know(claude_env):
    """A real session file ends with bookkeeping (`progress`, `custom-title`; since #918
    the reader knows those and they produce no turn at all). A type it has never heard
    of (`zzwidget`) still becomes `[skip …]`, and the cross-agent path drops those
    before deciding - so a fork must not read either kind as the user asking something
    again after the agent already answered."""
    raw = repacked(C.ADAPTER.export(SID).raw, [], drop="b4444444-2222-4333-8444-555555555555")
    raw = C._pack_raw(main_lines(raw) + [
        '{"type": "progress", "sessionId": "s", "uuid": "p1", "parentUuid": "u9"}',
        '{"type": "custom-title", "sessionId": "s", "title": "ZZ"}',
        '{"type": "zzwidget", "sessionId": "s", "uuid": "w1", "parentUuid": "u9", "message": {"role": "user", "content": "x"}}',
    ], {})
    turns = C.ADAPTER.turns(raw)
    assert ("user", ["[skip progress]"]) not in turns          # #918: bookkeeping, silent
    assert ("user", ["[skip custom-title]"]) not in turns
    assert ("user", ["[skip zzwidget]"]) in turns              # unknown, still marked
    assert C.ADAPTER.turns(C.ADAPTER.append_native(raw, FORK)) == turns + FORK


def test_append_native_stands_in_when_the_last_turn_only_thought_about_it(claude_env):
    """A run cut short mid-thought leaves an assistant line with a thinking block and
    nothing else. The reading version has no such turn, so the user's question is the
    last one - and the fork's first line must not be read as its answer."""
    raw = C._pack_raw([
        '{"type": "user", "sessionId": "s", "uuid": "u2", "parentUuid": null,'
        ' "isSidechain": false, "message": {"role": "user", "content": "ZZ 繼續"}}',
        '{"type": "assistant", "sessionId": "s", "uuid": "u3", "parentUuid": "u2",'
        ' "isSidechain": false, "message": {"role": "assistant", "content": ['
        '{"type": "thinking", "thinking": "ZZ 想到一半"}]}}',
    ], {})
    assert C.ADAPTER.turns(C.ADAPTER.append_native(raw, FORK)) == \
        C.ADAPTER.turns(raw) + [("assistant", [base.NO_REPLY])] + FORK


def test_append_native_changes_nothing_a_wrote(claude_env):
    """Not one byte of A's lines: they are carried over as the strings they are,
    not re-encoded, and the sidecar is handed on untouched (the new session gets its
    own copy of it in start_native)."""
    raw = C.ADAPTER.export(SID).raw
    before = unpack(raw)
    after = unpack(C.ADAPTER.append_native(raw, FORK))
    assert before["aux"] and after["aux"] == before["aux"]
    assert after["format"] == before["format"]
    assert after["main"][:len(before["main"])] == before["main"]
    assert len(after["main"]) == len(before["main"]) + len(FORK) + 1


def test_append_native_keeps_a_line_that_is_not_in_our_own_json_shape(claude_env):
    """The fixture happens to be written the way `json.dumps` writes, so re-encoding
    it would change nothing and the test above would pass either way. A line in any
    other shape - compact separators, its own key order - is the one that tells."""
    original = ('{"type":"user","sessionId":"s","uuid":"u1","parentUuid":null,'
                '"cwd":"/tmp/x","isSidechain":false,"message":{"role":"user",'
                '"content":"ZZ 原本的樣子"}}')
    raw = C._pack_raw([original], {})
    out = unpack(C.ADAPTER.append_native(raw, FORK))["main"]
    assert out[0] == original
    assert json.loads(out[1])["parentUuid"] == "u1"


def test_append_native_skips_a_sidechain_line_as_the_anchor(claude_env):
    """A subagent's branch (`isSidechain: true`) is its own conversation: the main
    thread never continues it, so it is not where the fork hangs off."""
    raw = repacked(C.ADAPTER.export(SID).raw, [json.dumps(
        {"type": "assistant", "sessionId": "s", "uuid": "sub-1", "parentUuid": "u9",
         "isSidechain": True, "message": {"role": "assistant", "content": [
             {"type": "text", "text": "ZZ 子代理的話"}]}}, ensure_ascii=False)])
    anchor = objects(raw)[-2]["uuid"]
    assert anchor != "sub-1"
    added_lines = added(C.ADAPTER.append_native(raw, FORK), raw)
    assert added_lines[0]["parentUuid"] == anchor


def test_append_native_of_a_session_with_no_uuid_starts_the_chain(claude_env):
    raw = C._pack_raw(BOOKKEEPING, {})
    added_lines = added(C.ADAPTER.append_native(raw, FORK), raw)
    assert added_lines[0]["parentUuid"] is None
    assert added_lines[1]["parentUuid"] == added_lines[0]["uuid"]


def test_start_native_counts_the_turns_the_fork_added(claude_env, tmp_path):
    """before_count is what tells `collect` whether the user said anything, so the
    fork's turns have to be in it already - otherwise opening and leaving would look
    like a new conversation."""
    workdir = (tmp_path / "proj").resolve()
    workdir.mkdir()
    raw = C.ADAPTER.export(SID).raw
    before = C.ADAPTER.start_native(raw, workdir).before_count
    launch = C.ADAPTER.start_native(C.ADAPTER.append_native(raw, FORK), workdir)
    assert launch.before_count == before + len(FORK) + 1
    lines = [json.loads(line) for line in
             (claude_env["home"] / ".claude" / "projects" / C.encode_project_dir(workdir)
              / f"{launch.agent_session_id}.jsonl").read_text(encoding="utf-8").splitlines()]
    # the placeholders native() writes are rewritten by the same rule as everywhere else
    assert all(o["sessionId"] == launch.agent_session_id for o in lines)
    assert all(o["cwd"] == str(workdir) for o in lines if "cwd" in o)
    assert len(lines) == len(objects(C.ADAPTER.append_native(raw, FORK)))


def test_collect_of_a_fork_says_nothing_when_the_user_says_nothing(claude_env, tmp_path):
    workdir = (tmp_path / "proj").resolve()
    workdir.mkdir()
    launch = C.ADAPTER.start_native(
        C.ADAPTER.append_native(C.ADAPTER.export(SID).raw, FORK), workdir)
    assert C.ADAPTER.collect(launch) is None


def test_collect_of_a_fork_returns_what_the_user_added(claude_env, tmp_path):
    workdir = (tmp_path / "proj").resolve()
    workdir.mkdir()
    launch = C.ADAPTER.start_native(
        C.ADAPTER.append_native(C.ADAPTER.export(SID).raw, FORK), workdir)
    env = {**os.environ, "FAKE_AGENT_MODE": "append"}
    subprocess.run([str(claude_env["wrapper"]), "--resume", launch.agent_session_id,
                    "-p", "ZZSAY 再補一句"], cwd=str(workdir), env=env, check=True,
                   capture_output=True, text=True)
    got = C.ADAPTER.collect(launch)
    assert got is not None and got.message_count == launch.before_count + 2
    assert "ZZSAY" in base.format_reading(C.ADAPTER.turns(got.raw))


# --- start_native / collect (U-CON-04, U-CON-05) -------------------------------

def test_start_native_rewrites_ids_and_cwd(claude_env, tmp_path):
    workdir = (tmp_path / "proj").resolve()
    workdir.mkdir()
    raw = C.ADAPTER.export(SID).raw
    launch = C.ADAPTER.start_native(raw, workdir)
    assert launch.argv[0] == str(claude_env["wrapper"])
    assert launch.argv[1] == "--resume"
    new_id = launch.agent_session_id
    assert new_id and new_id != SID
    uuid.UUID(new_id)
    assert launch.cwd == str(workdir)
    assert launch.before_count == 6
    new_file = (claude_env["home"] / ".claude" / "projects"
                / C.encode_project_dir(workdir) / f"{new_id}.jsonl")
    assert new_file.is_file()
    lines = new_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 16
    assert all(json.loads(line)["sessionId"] == new_id for line in lines)
    with_cwd = [json.loads(line) for line in lines if "cwd" in json.loads(line)]
    assert with_cwd and all(o["cwd"] == str(workdir) for o in with_cwd)
    # CL7: lines that had no cwd gain none; Chinese stays literal (CL7).
    assert all("cwd" in json.loads(line) for line in lines
               if json.loads(line).get("type") in ("user", "assistant"))
    text = new_file.read_text(encoding="utf-8")
    assert "表格" in text and "\\u" not in text
    aux_file = (claude_env["home"] / ".claude" / "projects"
                / C.encode_project_dir(workdir) / new_id
                / "subagents" / "agent-0123456789abcdef.jsonl")
    assert aux_file.is_file()
    assert all(json.loads(line)["sessionId"] == new_id
               for line in aux_file.read_text(encoding="utf-8").splitlines())


def test_start_native_without_extra_args_keeps_the_argv_it_always_had(claude_env, tmp_path):
    """#204 PR1 regression: a continue that hands claude nothing gets exactly the argv
    it got before `--agent-arg` existed - interactive and headless, byte for byte.

    (The two shapes are pinned whole rather than by `in`, so a moved or added flag is
    a failure here and not a surprise in a sidecar's argv.)"""
    workdir = (tmp_path / "proj").resolve()
    workdir.mkdir()
    raw = C.ADAPTER.export(SID).raw
    wrapper = str(claude_env["wrapper"])

    plain = C.ADAPTER.start_native(raw, workdir)
    assert plain.argv == [wrapper, "--resume", plain.agent_session_id]

    headless = C.ADAPTER.start_native(raw, workdir, headless=True)
    assert headless.argv == [
        wrapper, "-p", "--input-format", "stream-json", "--output-format", "stream-json",
        "--verbose", "--resume", headless.agent_session_id,
        "--settings", '{"autoContinueAtUsageLimit": false}']


@pytest.mark.parametrize("headless", [False, True])
def test_start_native_appends_extra_args_after_all_of_its_own_flags(
        claude_env, tmp_path, headless):
    """#204 PR1: the caller's arguments are the tail of the argv, after every flag
    agora decided itself (headless's `-p`/formats, the fixed `--settings`, the
    harness pair), unchanged and in the order given."""
    workdir = (tmp_path / "proj").resolve()
    workdir.mkdir()
    raw = C.ADAPTER.export(SID).raw
    harness = tmp_path / "harness.md"
    harness.write_text("# harness\n", encoding="utf-8")
    extra = ["--permission-mode", "bypassPermissions", "--effort", "medium"]

    plain = C.ADAPTER.start_native(raw, workdir, headless=headless, harness_file=harness)
    launch = C.ADAPTER.start_native(raw, workdir, headless=headless,
                                    harness_file=harness, extra_args=extra)

    assert launch.argv[-len(extra):] == extra
    # Everything before the tail is the old argv with this run's own new id.
    assert launch.argv[:-len(extra)] == [
        launch.agent_session_id if a == plain.agent_session_id else a for a in plain.argv]
    assert "--append-system-prompt-file" in launch.argv[:-len(extra)]


def test_start_native_aux_partial_last_line(claude_env, tmp_path, capsys):
    sub = "subagents/agent-0123456789abcdef.jsonl"
    main = ['{"type": "user", "sessionId": "s", "message": "hi", "cwd": "/tmp/x"}']
    aux = {sub: '{"type": "user", "sessionId": "s"}\n{"type": "assi'}
    raw = json.dumps({"format": C.FORMAT, "main": main, "aux": aux}).encode()
    workdir = (tmp_path / "proj").resolve()
    workdir.mkdir()
    launch = C.ADAPTER.start_native(raw, workdir)
    got = (claude_env["home"] / ".claude" / "projects"
           / C.encode_project_dir(workdir) / launch.agent_session_id
           / sub).read_text(encoding="utf-8")
    assert json.loads(got)["sessionId"] == launch.agent_session_id
    assert "最後一行" in capsys.readouterr().err


def test_start_native_rejects_aux_escape(claude_env, tmp_path):
    raw = json.dumps({"format": C.FORMAT, "main": [], "aux": {"../x": "y"}}).encode()
    with pytest.raises(AgentError):
        C.ADAPTER.start_native(raw, tmp_path)


def test_aux_binary_round_trip(claude_env, tmp_path):
    blob = bytes(range(256))
    raw = json.dumps({"format": C.FORMAT, "main": [],
                      "aux": {"bin/data": {"$base64": base64.b64encode(blob).decode()}}})
    workdir = (tmp_path / "proj").resolve()
    workdir.mkdir()
    launch = C.ADAPTER.start_native(raw.encode(), workdir)
    got = (claude_env["home"] / ".claude" / "projects"
           / C.encode_project_dir(workdir) / launch.agent_session_id
           / "bin" / "data").read_bytes()
    assert got == blob


def test_collect_no_new_content_returns_none(claude_env, tmp_path):
    workdir = (tmp_path / "proj").resolve()
    workdir.mkdir()
    launch = C.ADAPTER.start_native(C.ADAPTER.export(SID).raw, workdir)
    assert C.ADAPTER.collect(launch) is None


def test_collect_after_fake_resume(claude_env, tmp_path):
    workdir = (tmp_path / "proj").resolve()
    workdir.mkdir()
    launch = C.ADAPTER.start_native(C.ADAPTER.export(SID).raw, workdir)
    env = {**os.environ, "FAKE_AGENT_MODE": "append"}
    proc = subprocess.run([str(claude_env["wrapper"]), "--resume",
                           launch.agent_session_id, "-p", "ZZSAY 再補一句"],
                          cwd=str(workdir), env=env, capture_output=True, text=True)
    assert proc.returncode == 0
    got = C.ADAPTER.collect(launch)
    assert got is not None
    assert got.session_id == launch.agent_session_id
    assert got.message_count == 8
    assert got.model == "zz-fake-model"  # the turn the agent just made
    main, _aux = read_main(got)
    assert len(main) == 18
    assert "ZZSAY" in got.raw.decode("utf-8")


def test_collect_missing_session_raises(claude_env, tmp_path):
    with pytest.raises(AgentError):
        C.ADAPTER.collect(Launch(argv=[], cwd=str(tmp_path),
                                 agent_session_id=str(uuid.uuid4()), before_count=0))


# --- summarize (design 5.3, review Y3) ------------------------------------------

def test_summarize_returns_text_and_model(claude_env, tmp_path):
    workdir = (tmp_path / "sum").resolve()
    workdir.mkdir()
    prompt = "請把下面兩段對話寫成三句話的摘要：\n\nA：規劃表格\nB：開始實作"
    text, model = C.ADAPTER.summarize(prompt, workdir)
    assert text == "ZZSUM 這是自編的要約"
    assert model == "zz-model"


def test_summarize_passes_the_prompt_on_stdin_and_blocks_tools(claude_env, tmp_path, monkeypatch):
    workdir = (tmp_path / "sum").resolve()
    workdir.mkdir()
    monkeypatch.setenv("FAKE_SUMMARIZE_MODE", "ok")
    C.ADAPTER.summarize("很長的材料" * 100, workdir)
    assert (claude_env["fake_home"] / "claude-stdin.log").read_text().strip() == "很長的材料" * 100
    argv = json.loads((claude_env["fake_home"] / "claude-args.log").read_text().splitlines()[-1])
    for flag, value in [("-p", None), ("--tools", ""), ("--strict-mcp-config", None),
                        ("--setting-sources", ""), ("--no-session-persistence", None)]:
        assert flag in argv, flag
        if value is not None:
            assert argv[argv.index(flag) + 1] == value
    # the prompt is never a command-line argument
    assert not any("很長的材料" in a for a in argv)


def test_summarize_runs_in_the_given_workdir(claude_env, tmp_path):
    workdir = (tmp_path / "sum").resolve()
    workdir.mkdir()
    C.ADAPTER.summarize("材料", workdir)
    assert (claude_env["fake_home"] / "claude-cwd.log").read_text().splitlines()[-1] == str(workdir)


def test_summarize_timeout_is_configurable(claude_env, tmp_path, monkeypatch):
    monkeypatch.setenv("AGORA_SUMMARIZE_TIMEOUT", "12")
    assert base.summarize_timeout() == 12
    monkeypatch.delenv("AGORA_SUMMARIZE_TIMEOUT")
    assert base.summarize_timeout() == 600
    monkeypatch.setenv("AGORA_SUMMARIZE_TIMEOUT", "abc")   # B1: unreadable, not a crash
    assert base.summarize_timeout() == 600


def test_summarize_failures_raise_agent_error(claude_env, tmp_path, monkeypatch):
    workdir = (tmp_path / "sum").resolve()
    workdir.mkdir()
    for mode in ("fail", "empty"):
        monkeypatch.setenv("FAKE_SUMMARIZE_MODE", mode)
        with pytest.raises(AgentError):
            C.ADAPTER.summarize("材料", workdir)
    monkeypatch.setenv("FAKE_CLAUDE_CMD", "/nonexistent/zz-claude")
    with pytest.raises(AgentError):
        C.ADAPTER.summarize("材料", workdir)


def test_summarize_asks_for_no_session_file(claude_env, tmp_path):
    """--no-session-persistence is what keeps projects/ clean (Y3); the real
    check that nothing is written lives in tests/integration/test_claude_summarize.py."""
    workdir = (tmp_path / "sum").resolve()
    workdir.mkdir()
    C.ADAPTER.summarize("材料", workdir)
    argv = json.loads((claude_env["fake_home"] / "claude-args.log").read_text().splitlines()[-1])
    assert "--no-session-persistence" in argv


def test_summarize_falls_back_to_plain_stdout(claude_env, tmp_path, monkeypatch):
    """A CLI that prints text instead of JSON still gives us the summary."""
    workdir = (tmp_path / "sum").resolve()
    workdir.mkdir()
    monkeypatch.setenv("FAKE_SUMMARIZE_MODE", "garbage")
    text, model = C.ADAPTER.summarize("材料", workdir)
    assert text == "not json at all"
    assert model is None


# --- list_sessions / last_message (design 5.9, interactive mode) ----------------

def test_list_sessions_reads_dir_title_and_stamp(claude_env):
    listed = C.ADAPTER.list_sessions()
    assert [item.session_id for item in listed] == [SID]
    item = listed[0]
    assert item.dir == "/tmp/my-proj.v2"          # from the jsonl's cwd
    assert item.title == "把 CSV 轉成 Markdown 表格，先列三個步驟"
    # updated_at is the file's mtime (T15: no full scan for the last stamp)
    assert item.updated_at and item.updated_at.endswith("Z") and "T" in item.updated_at


def test_list_sessions_skips_files_without_messages(claude_env, tmp_path):
    """What /clear leaves behind: attachment lines only, no conversation."""
    proj = claude_env["proj"]
    empty = "22222222-2222-4333-8444-555555555555"
    (proj / f"{empty}.jsonl").write_text(
        '{"type": "attachment", "sessionId": "%s", "cwd": "/tmp/x"}\n' % empty)
    meta_only = "33333333-2222-4333-8444-555555555555"
    (proj / f"{meta_only}.jsonl").write_text(
        '{"type": "user", "sessionId": "%s", "isMeta": true, "message": "Caveat"}\n' % meta_only)
    assert [i.session_id for i in C.ADAPTER.list_sessions()] == [SID]


def test_list_sessions_covers_every_project_and_sorts_newest_first(claude_env, tmp_path):
    proj = claude_env["proj"]
    other = proj.parent / "-tmp-other-proj"
    other.mkdir()
    lines = (proj / f"{SID}.jsonl").read_text().splitlines()
    older = [json.dumps({**json.loads(l), "timestamp": "2026-09-01T00:00:00.000Z"})
             for l in lines]
    older_path = other / "44444444-2222-4333-8444-555555555555.jsonl"
    older_path.write_text("\n".join(older) + "\n", encoding="utf-8")
    os.utime(older_path, (1_000_000_000, 1_000_000_000))
    os.utime(proj / f"{SID}.jsonl", (1_000_000_100, 1_000_000_100))
    listed = C.ADAPTER.list_sessions()
    assert {i.session_id for i in listed} == {SID, "44444444-2222-4333-8444-555555555555"}
    stamps = [i.updated_at for i in listed]
    assert stamps == sorted(stamps, reverse=True)      # newest first
    assert listed[0].session_id == SID                  # this one has the newer mtime


def test_list_sessions_falls_back_to_the_file_time(claude_env):
    (claude_env["proj"] / f"{SID}.jsonl").write_text(
        '{"type": "user", "sessionId": "%s", "cwd": "/tmp/x", "message": "只有一句"}\n' % SID,
        encoding="utf-8")
    item = C.ADAPTER.list_sessions()[0]
    assert item.updated_at and item.updated_at.endswith("Z") and "T" in item.updated_at
    assert item.title == "只有一句"


def test_list_sessions_tolerates_a_half_written_last_line(claude_env):
    proj = claude_env["proj"]
    text = (proj / f"{SID}.jsonl").read_text()
    (proj / f"{SID}.jsonl").write_text(text + '{"type": "user", "mess', encoding="utf-8")
    assert [i.session_id for i in C.ADAPTER.list_sessions()] == [SID]


def test_list_sessions_when_there_are_none(claude_env):
    shutil.rmtree(claude_env["home"] / ".claude")
    assert C.ADAPTER.list_sessions() == []


def test_last_message_returns_the_last_real_one(claude_env):
    role, text = C.ADAPTER.last_message(SID)
    # the fixture ends with local-command, isMeta, system and a compact summary
    assert (role, text) == ("user", "之前在做表格轉換的規劃")


def test_last_message_skips_noise_tail(claude_env):
    proj = claude_env["proj"]
    tail = [
        {"type": "user", "sessionId": SID, "message": "<command-name>/exit</command-name>"},
        {"type": "assistant", "sessionId": SID, "message": {"content": [{"type": "text", "text": "最後一句回覆"}]}},
        {"type": "user", "sessionId": SID, "isMeta": True, "message": "Caveat: 系統"},
    ]
    with (proj / f"{SID}.jsonl").open("a", encoding="utf-8") as f:
        for o in tail:
            f.write(json.dumps(o, ensure_ascii=False) + "\n")
    assert C.ADAPTER.last_message(SID) == ("assistant", "最後一句回覆")


def test_last_message_none_when_no_real_message(claude_env):
    only_meta = "55555555-2222-4333-8444-555555555555"
    (claude_env["proj"] / f"{only_meta}.jsonl").write_text(
        '{"type": "user", "sessionId": "%s", "isMeta": true, "message": "Caveat"}\n' % only_meta,
        encoding="utf-8")
    assert C.ADAPTER.last_message(only_meta) is None
    assert C.ADAPTER.last_message("66666666-2222-4333-8444-555555555555") is None  # T15: no raise


def test_last_message_caps_the_text(claude_env):
    long_text = "字" * 5000
    sid = "77777777-2222-4333-8444-555555555555"
    (claude_env["proj"] / f"{sid}.jsonl").write_text(
        json.dumps({"type": "user", "sessionId": sid, "cwd": "/tmp/x",
                    "message": {"role": "user", "content": [{"type": "text", "text": long_text}]}},
                   ensure_ascii=False) + "\n", encoding="utf-8")
    role, text = C.ADAPTER.last_message(sid)
    assert role == "user"
    assert len(text) == C.PREVIEW_MAX <= 2000
    assert text == long_text[-C.PREVIEW_MAX:]


def test_last_message_reads_only_the_tail(claude_env, monkeypatch):
    """A huge file must not be read whole (review T15)."""
    sid = "88888888-2222-4333-8444-555555555555"
    path = claude_env["proj"] / f"{sid}.jsonl"
    with path.open("w", encoding="utf-8") as f:
        f.write(json.dumps({"type": "user", "sessionId": sid, "cwd": "/tmp/x",
                            "message": {"role": "user", "content": "開頭那句"}},
                           ensure_ascii=False) + "\n")
        for _ in range(4000):
            f.write(json.dumps({"type": "user", "sessionId": sid,
                                "message": {"role": "user", "content": "填充" * 200}},
                               ensure_ascii=False) + "\n")
        f.write(json.dumps({"type": "user", "sessionId": sid, "cwd": "/tmp/x",
                            "message": {"role": "user", "content": "結尾那句"}},
                           ensure_ascii=False) + "\n")
    assert path.stat().st_size > C.TAIL_BYTES
    seen = []
    real_open = Path.open

    def spy(self, *args, **kwargs):
        if self == path:
            seen.append(kwargs.get("mode", args[0] if args else "r"))
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", spy)
    assert C.ADAPTER.last_message(sid) == ("user", "結尾那句")
    assert seen == ["rb"], seen          # only the binary tail read


def test_last_message_ignores_a_half_written_tail(claude_env):
    sid = "99999999-2222-4333-8444-555555555555"
    good = json.dumps({"type": "user", "sessionId": sid, "cwd": "/tmp/x",
                       "message": {"role": "user", "content": "完整那句"}}, ensure_ascii=False)
    (claude_env["proj"] / f"{sid}.jsonl").write_text(
        good + "\n" + '{"type": "user", "message": "半句', encoding="utf-8")
    assert C.ADAPTER.last_message(sid) == ("user", "完整那句")


def test_list_sessions_does_not_reread_an_unchanged_file(claude_env):
    C._LIST_CACHE.clear()
    calls = []
    real = C._peek_session

    def counted(path):
        calls.append(path)
        return real(path)

    import unittest.mock
    with unittest.mock.patch.object(C, "_peek_session", counted):
        first = C.ADAPTER.list_sessions()
        assert len(calls) == 1
        second = C.ADAPTER.list_sessions()
        assert len(calls) == 1, "an unchanged file should come from the cache"
        assert [i.session_id for i in first] == [i.session_id for i in second]
    path = claude_env["proj"] / f"{SID}.jsonl"
    path.write_text(path.read_text() + "\n", encoding="utf-8")   # size changed
    with unittest.mock.patch.object(C, "_peek_session", counted):
        C.ADAPTER.list_sessions()
    assert len(calls) == 2


def test_list_sessions_only_reads_the_head(claude_env):
    sid = "aaaaaaaa-2222-4333-8444-555555555555"
    path = claude_env["proj"] / f"{sid}.jsonl"
    with path.open("w", encoding="utf-8") as f:
        for i in range(300):        # the title lives in line 1
            f.write(json.dumps({"type": "user", "sessionId": sid, "cwd": "/tmp/deep",
                                "message": {"role": "user", "content": f"第{i}句"}},
                               ensure_ascii=False) + "\n")
    listed = {i.session_id: i for i in C.ADAPTER.list_sessions()}
    assert listed[sid].title == "第0句"          # read from the head, not the tail
    assert listed[sid].dir == "/tmp/deep"


def test_config_dir_ignores_xdg_like_claude_does(monkeypatch):
    monkeypatch.delenv("AGORA_CLAUDE_HOME", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", "/tmp/zz-xdg")      # Claude Code does not read it
    assert C.config_dir() == Path(os.path.expanduser("~")) / ".claude"


def test_last_message_reads_past_a_long_tool_result(claude_env):
    proj = claude_env["proj"]
    with (proj / f"{SID}.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "assistant", "sessionId": SID,
                            "message": {"content": [{"type": "text", "text": "工具前的回答"}]}},
                           ensure_ascii=False) + "\n")
        f.write(json.dumps({"type": "user", "sessionId": SID, "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t", "content": "x" * 50_000}]}}) + "\n")
    assert C.ADAPTER.last_message(SID) == ("assistant", "工具前的回答")


def test_list_cache_keeps_every_file_seen(claude_env):
    C.ADAPTER.list_sessions()
    first = dict(C._LIST_CACHE)
    assert len(first) >= 1
    C.ADAPTER.list_sessions()
    assert C._LIST_CACHE == first                            # nothing read again, nothing dropped


def test_list_and_last_message_survive_unreadable_files(claude_env):
    broken = claude_env["proj"] / "bbbbbbbb-2222-4333-8444-555555555555.jsonl"
    broken.write_bytes(b"\xff\xfe not utf-8 but text-replaceable")
    assert C.ADAPTER.list_sessions()                        # no raise, still lists
    assert C.ADAPTER.last_message("cccccccc-2222-4333-8444-555555555555") is None


# --- search_text (interactive import tab) ---------------------------------------

@pytest.fixture()
def search_env(claude_env):
    """An empty store: search tests care only about the sessions they write."""
    import shutil as _sh
    projects = claude_env["home"] / ".claude" / "projects"
    for child in projects.iterdir():
        _sh.rmtree(child) if child.is_dir() else child.unlink()
    claude_env["proj"] = projects / "-tmp-search-proj"
    claude_env["proj"].mkdir(parents=True)
    return claude_env


def write_session(proj: Path, sid: str, messages: list[tuple[str, str]], **extra) -> Path:
    """Claude stores user text as a string and assistant text as blocks."""
    def content(role: str, text: str):
        return text if role == "user" else [{"type": "text", "text": text}]
    lines = [{"type": role, "sessionId": sid, "message": {"role": role, "content": content(role, text)}, **extra}
             for role, text in messages]
    path = proj / f"{sid}.jsonl"
    path.write_text("\n".join(json.dumps(o, ensure_ascii=False) for o in lines) + "\n",
                    encoding="utf-8")
    return path


def test_search_text_finds_across_projects(search_env, tmp_path):
    proj = search_env["proj"]
    other = proj.parent / "-tmp-other"
    other.mkdir()
    write_session(proj, "11111111-1111-4111-8111-111111111111",
                  [("user", "把 CSV 轉成 Markdown 表格")])
    write_session(other, "22222222-2222-4222-8222-222222222222",
                  [("user", "先讀檔"), ("assistant", "規劃表格轉換的流程")])
    write_session(proj, "33333333-3333-4333-8333-333333333333",
                  [("user", "完全無關的內容")])
    found = list(C.ADAPTER.search_text("表格"))
    # every project, each session once (the walk is per project folder)
    assert sorted(found) == ["11111111-1111-4111-8111-111111111111",
                             "22222222-2222-4222-8222-222222222222"]
    assert len(found) == len(set(found))


def test_search_text_is_normalized_and_case_insensitive(search_env):
    proj = search_env["proj"]
    write_session(proj, "44444444-4444-4444-8444-444444444444",
                  [("user", "把 ＣＳＶ 轉成表格")])
    assert list(C.ADAPTER.search_text("csv")) == ["44444444-4444-4444-8444-444444444444"]
    assert list(C.ADAPTER.search_text("表格")) == ["44444444-4444-4444-8444-444444444444"]
    assert list(C.ADAPTER.search_text("cs v")) == []      # not a substring match


def test_search_text_ignores_tool_results_and_noise(search_env):
    proj = search_env["proj"]
    sid = "55555555-5555-4555-8555-555555555555"
    lines = [
        {"type": "user", "sessionId": sid, "message": {"role": "user", "content": "<command-name>/clear</command-name>"}},
        {"type": "user", "sessionId": sid, "isMeta": True, "message": {"role": "user", "content": "Caveat 表格"}},
        {"type": "user", "sessionId": sid, "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "ZZTOOLOUT 表格"}]}},
        {"type": "user", "sessionId": sid, "message": {"role": "user", "content": "真的找不到的字"}},
    ]
    (proj / f"{sid}.jsonl").write_text(
        "\n".join(json.dumps(o, ensure_ascii=False) for o in lines) + "\n", encoding="utf-8")
    assert list(C.ADAPTER.search_text("表格")) == []


def test_search_text_matches_assistant_text(search_env):
    proj = search_env["proj"]
    write_session(proj, "66666666-6666-4666-8666-666666666666",
                  [("user", "問題"), ("assistant", "答案是三個步驟")])
    assert list(C.ADAPTER.search_text("三個步驟")) == ["66666666-6666-4666-8666-666666666666"]


def test_search_text_yields_one_id_per_file_and_early(search_env, tmp_path):
    proj = search_env["proj"]
    sid = "77777777-7777-4777-8777-777777777777"
    hits = [("user", "第一段有表格")] + \
           [("user", "填充" * 300) for _ in range(50)] + \
           [("assistant", "第二段也有表格")]
    write_session(proj, sid, hits)
    results = C.ADAPTER.search_text("表格")
    assert next(results) == sid          # yielded on the first hit, file not read further
    with pytest.raises(StopIteration):
        next(results)


def test_search_text_handles_empty_keyword_and_no_projects(search_env):
    assert list(C.ADAPTER.search_text("")) == []
    assert list(C.ADAPTER.search_text("   ")) == []
    shutil.rmtree(search_env["home"] / ".claude")
    assert list(C.ADAPTER.search_text("表格")) == []


def test_search_text_skips_unreadable_files(search_env):
    proj = search_env["proj"]
    (proj / "88888888-8888-4888-8888-888888888888.jsonl").write_bytes(b"\x00\x01\x02 not json")
    write_session(proj, "99999999-9999-4999-8999-999999999999", [("user", "有表格")])
    assert list(C.ADAPTER.search_text("表格")) == ["99999999-9999-4999-8999-999999999999"]


def test_search_text_does_not_load_a_whole_file(search_env, monkeypatch):
    proj = search_env["proj"]
    write_session(proj, "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", [("user", "開頭有表格")])
    path = proj / "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa.jsonl"
    with path.open("a", encoding="utf-8") as f:
        for _ in range(3000):
            f.write(json.dumps({"type": "user", "sessionId": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
                                "message": {"role": "user", "content": "填充" * 200}},
                               ensure_ascii=False) + "\n")
    assert path.stat().st_size > 1_000_000
    seen = []
    real_open = Path.open

    def spy(self, *args, **kwargs):
        if self == path:
            seen.append(kwargs.get("mode", args[0] if args else "r"))
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", spy)
    assert list(C.ADAPTER.search_text("表格")) == ["aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"]
    assert seen == ["r"], seen        # streamed as text, never read_bytes()


# --- adapter surface -------------------------------------------------------------

def test_adapter_surface():
    assert C.ADAPTER.name == "claude"
    assert hasattr(C.ADAPTER, "export")
    assert hasattr(C.ADAPTER, "summarize")
    assert hasattr(C.ADAPTER, "list_sessions")
    assert hasattr(C.ADAPTER, "last_message")
    assert hasattr(C.ADAPTER, "search_text")
    assert hasattr(C.ADAPTER, "turns")
    assert hasattr(C.ADAPTER, "native")
    assert hasattr(C.ADAPTER, "append_native")
    assert hasattr(C.ADAPTER, "start_native")
    assert hasattr(C.ADAPTER, "collect")
    assert not hasattr(C.ADAPTER, "reading")          # gone in design v5
    assert not hasattr(C.ADAPTER, "start_injected")   # gone in design v5


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))


def test_odd_lines_do_not_break_listing_or_preview(claude_env):  # review U1
    odd = "cccccccc-3333-4333-8333-333333333333"
    (claude_env["proj"] / f"{odd}.jsonl").write_text(
        '{"type":"user","cwd":"bad\\x escape","message":{"content":"hi"}}\n["type","user"]\n', encoding="utf-8")
    listed = C.ADAPTER.list_sessions()                       # no exception; the odd file is just left out
    assert all(s.session_id != odd for s in listed)
    assert C.ADAPTER.last_message(odd) is None


def test_search_text_goes_on_past_an_odd_line(claude_env):
    odd = "dddddddd-4444-4444-8444-444444444444"
    (claude_env["proj"] / f"{odd}.jsonl").write_text(
        '["type","user"]\n{"type":"user","message":{"content":"找得到的字"}}\n', encoding="utf-8")
    assert odd in list(C.ADAPTER.search_text("找得到"))


# --- what T4 changed and had to change back (review T4 K1, K2) ----------------


def _write_session(claude_env, lines: list[dict], name: str = SID) -> Path:
    proj = claude_env["proj"]
    (proj / f"{name}.jsonl").write_text(
        "\n".join(json.dumps(line, ensure_ascii=False) for line in lines) + "\n",
        encoding="utf-8")
    return proj / f"{name}.jsonl"


def _local_command(text: str) -> dict:
    return {"type": "user", "cwd": "/tmp/my-proj.v2",
            "message": {"role": "user", "content": f"<command-name>/model</command-name>\n{text}"}}


def test_a_local_command_is_not_the_sessions_title(claude_env):
    """K1: the first line is a local command. The listing skipped it, so the export
    has to skip it too - otherwise the session imports as `<command-name>…` while the
    row the user clicked said what they were doing."""
    _write_session(claude_env, [
        _local_command("/model"),
        {"type": "user", "cwd": "/tmp/my-proj.v2",
         "message": {"role": "user", "content": "把 CSV 轉成表格"}},
        {"type": "assistant", "cwd": "/tmp/my-proj.v2",
         "message": {"role": "assistant", "content": [{"type": "text", "text": "好的，三個步驟"}]}},
    ])
    assert C.ADAPTER.export(SID).title == "把 CSV 轉成表格"
    assert [item.title for item in C.ADAPTER.list_sessions()] == ["把 CSV 轉成表格"]


def test_a_nested_type_before_its_own_still_counts_as_that_kind(claude_env):
    """K2: the assistant line says `"type":"message"` (nested, and first) before its
    own `"type":"assistant"`.

    Reading the first `"type"` in the raw text skipped the line, so the preview showed
    the older user message instead of the answer - and search never found anything
    the assistant said at all.
    """
    (claude_env["proj"] / "nested.jsonl").write_text(
        '{"type": "user", "cwd": "/tmp/my-proj.v2",'
        ' "message": {"role": "user", "content": "把 CSV 轉成表格"}}\n'
        '{"type": "message", "message": {"role": "assistant", "model": "opus",'
        ' "content": [{"type": "tool_use", "name": "Bash", "input": {}}]},'
        ' "cwd": "/tmp/my-proj.v2", "type": "assistant"}\n'
        '{"type": "text", "text": "好的，三個步驟 4567", "type": "assistant",'
        ' "cwd": "/tmp/my-proj.v2", "message": {"role": "assistant",'
        ' "content": [{"type": "text", "text": "好的，三個步驟 4567"}]}}\n',
        encoding="utf-8")
    assert C.ADAPTER.last_message("nested") == ("assistant", "好的，三個步驟 4567")
    assert list(C.ADAPTER.search_text("4567")) == ["nested"]


def test_summarize_timeout_still_reads_a_fraction(claude_env, monkeypatch):
    """K3: claude's float() understood "1.5"; the shared reader must as well."""
    monkeypatch.setenv("AGORA_SUMMARIZE_TIMEOUT", "1.5")
    assert base.summarize_timeout() == 1.5


def test_warn_is_marked_the_way_every_agora_line_is(capsys):
    """B5: four stderr lines went through their own print; the prefix is the part a
    user greps for, so it is worth one test (review T4)."""
    base.warn("測試訊息")
    assert capsys.readouterr().err == "[agora] 測試訊息\n"
