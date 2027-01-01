"""aicomm backfill (#701 B2): the contracts D10–D13 and D15 of design §7.3 and §7.4.

Every test runs in-process against the fake `angareion` of `_aicomm_fakes` and a temporary
outbox (`AICOMM_DIRECT_OUTBOX`). Records are written with B1's own `direct._record`, so the
format under test is the one `send --direct` writes. Nothing sleeps, nothing compares
wall-clock time, and no test reaches the real sidecar, channel or outbox.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import ast
import errno
import json
import re
import stat
from pathlib import Path

import pytest

from aicomm import backfill, cli, direct, exit_codes
from _aicomm_fakes import SENDER, make_message, run_aicomm
from _aicomm_fakes import aicomm_world as world  # noqa: F401  (the fixture)

RECIPIENT = "demo-pm-t1"
CHANNEL = "team-demo"
BODY = "補登的公開摘要 BACKFILL-BODY"
REPO = Path(__file__).resolve().parents[2]
DOCS = REPO / "docs" / "aicomm.md"
SKILL = REPO / "skills" / "aicomm" / "SKILL.md"

# 26-character Crockford ULIDs: the base plus one more character.
IDS = tuple("01ARZ3NDEKTSV4RRFFQ69G5FA" + char for char in "0123456789")


@pytest.fixture
def outbox(world, tmp_path, monkeypatch):  # noqa: F811  (the world fixture is the one above)
    path = tmp_path / "outbox"
    path.mkdir(mode=0o700)
    monkeypatch.setenv("AICOMM_DIRECT_OUTBOX", str(path))
    return path


def put(outbox: Path, message_id: str, status: str = "delivered", *, channel: str = CHANNEL,
        to: str = RECIPIENT, body: str = BODY, **extra) -> dict:
    """One outbox record in B1's format, with the status and extra fields a test needs."""
    message = make_message(identity=SENDER, to=to, channel=channel, content=body,
                           message_id=message_id)
    record = direct._record(message, to, channel, status, "local", "")
    record.update(extra)
    path = outbox / f"{message_id}.json"
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)
    return record


def stored(outbox: Path, message_id: str) -> dict:
    return json.loads((outbox / f"{message_id}.json").read_text(encoding="utf-8"))


def argv_for(*ids: str, outbox_dir: Path | None = None) -> list[str]:
    argv = ["backfill"]
    for message_id in ids:
        argv += ["--id", message_id]
    if outbox_dir is not None:
        argv += ["--outbox", str(outbox_dir)]
    return argv


def run(world, monkeypatch, capsys, ids=(IDS[0],), outbox_dir=None):
    return run_aicomm(argv_for(*ids, outbox_dir=outbox_dir), monkeypatch, capsys)


def calls(world, command: str) -> list[dict]:
    return [call for call in world.calls() if call["argv"][:1] == [command]]


def sends(world) -> list[dict]:
    return calls(world, "send")


# ---------------------------------------------------------------- D10: only delivered, ref


def test_d10_a_delivered_record_is_posted_once_with_the_direct_ref_and_original_route(world, outbox, monkeypatch, capsys):
    message_id = IDS[0]
    put(outbox, message_id)
    result = run(world, monkeypatch, capsys, (message_id,))
    assert result.code == exit_codes.EXIT_OK, result.err
    assert result.out == message_id + "\n"
    (send,) = sends(world)
    assert send["argv"] == [
        "send", f"--channel={CHANNEL}", f"--to={RECIPIENT}",
        f"--body={BODY}", f"--ref=direct={message_id}",
    ]
    record = stored(outbox, message_id)
    assert record["status"] == "delivered"
    assert record["backfilled"]
    assert record["message"]["content"] == BODY


@pytest.mark.parametrize("status", ["pending", "refused", "unknown", "something-else"])
def test_d10_every_other_status_is_manual_and_never_posted(world, outbox, monkeypatch, capsys, status):
    message_id = IDS[0]
    put(outbox, message_id, status=status)
    result = run(world, monkeypatch, capsys, (message_id,))
    assert result.code == exit_codes.EXIT_BACKFILL_MANUAL, result.err
    assert result.out == ""
    assert sends(world) == []
    assert stored(outbox, message_id)["status"] == status
    assert "未補登" in result.err


def test_d10_an_already_backfilled_record_is_skipped_and_kept(world, outbox, monkeypatch, capsys):
    message_id = IDS[0]
    put(outbox, message_id, backfilled="2026-12-07T00:00:00+00:00")
    result = run(world, monkeypatch, capsys, (message_id,))
    assert result.code == exit_codes.EXIT_OK, result.err
    assert result.out == message_id + "\n"
    assert sends(world) == []
    assert stored(outbox, message_id)["backfilled"] == "2026-12-07T00:00:00+00:00"


# ---------------------------------------------------------------- D11: the fixed-inode lock


def test_d11_the_lock_file_keeps_its_inode_when_the_record_is_replaced(world, outbox, monkeypatch, capsys):
    message_id = IDS[0]
    put(outbox, message_id)
    # First run fails after the claim: the record is rewritten and the lock file is made.
    monkeypatch.setenv("FAKE_ANG_SEND_EXIT", "2")
    assert run(world, monkeypatch, capsys, (message_id,)).code == exit_codes.EXIT_UNKNOWN
    lock_path = outbox / f".{message_id}.lock"
    assert lock_path.is_file()
    assert stat.S_IMODE(lock_path.stat().st_mode) == 0o600
    lock_inode = lock_path.stat().st_ino
    # Put the record back to delivered and replace it again with a successful run: the lock
    # must stay the same file, because the record is published by atomic replace.
    put(outbox, message_id)
    monkeypatch.setenv("FAKE_ANG_SEND_EXIT", "0")
    assert run(world, monkeypatch, capsys, (message_id,)).code == exit_codes.EXIT_OK
    assert lock_path.stat().st_ino == lock_inode
    assert stored(outbox, message_id)["backfilled"]
    # And a second run still skips it without a new POST.
    assert run(world, monkeypatch, capsys, (message_id,)).code == exit_codes.EXIT_OK
    assert lock_path.stat().st_ino == lock_inode
    assert len(sends(world)) == 2  # the failed POST and the successful one; the last run sends none


def test_d11_a_leftover_claim_is_unknown_and_never_posted(world, outbox, monkeypatch, capsys):
    message_id = IDS[0]
    put(outbox, message_id, status="claimed")
    result = run(world, monkeypatch, capsys, (message_id,))
    assert result.code == exit_codes.EXIT_UNKNOWN, result.err
    assert result.out == ""
    assert sends(world) == []
    assert stored(outbox, message_id)["status"] == "claimed"
    assert "claimed" in result.err and "勿盲目重送" in result.err


# ---------------------------------------------------------------- D12: corrupt, unknown, hints


def test_d12_a_corrupt_record_is_quarantined_and_the_good_one_continues(world, outbox, monkeypatch, capsys):
    bad, good = IDS[0], IDS[1]
    (outbox / f"{bad}.json").write_text("{not json", encoding="utf-8")
    put(outbox, good)
    result = run(world, monkeypatch, capsys, (bad, good))
    assert result.code == exit_codes.EXIT_BACKFILL_MANUAL, result.err
    assert (outbox / f"{bad}.json.bad").is_file()
    assert not (outbox / f"{bad}.json").exists()
    (send,) = sends(world)
    assert f"--ref=direct={good}" in send["argv"]
    assert stored(outbox, good)["backfilled"]
    assert result.out == good + "\n"
    assert "已隔離" in result.err


def test_d12_a_failed_quarantine_keeps_the_original_and_skips_it(world, outbox, monkeypatch, capsys):
    bad, good = IDS[0], IDS[1]

    def no_move(source, target):
        raise OSError(errno.EIO, "rename failed")

    monkeypatch.setattr(backfill, "_move_bad", no_move)
    (outbox / f"{bad}.json").write_text("{not json", encoding="utf-8")
    put(outbox, good)
    result = run(world, monkeypatch, capsys, (bad, good))
    assert result.code == exit_codes.EXIT_BACKFILL_MANUAL, result.err
    assert (outbox / f"{bad}.json").is_file()
    assert not (outbox / f"{bad}.json.bad").exists()
    (send,) = sends(world)
    assert f"--ref=direct={good}" in send["argv"]
    assert "原檔保留" in result.err


@pytest.mark.parametrize("out, code", [("", "2"), (IDS[0], "2")])
def test_d12_a_failed_or_lost_post_answer_is_unknown_and_kept(world, outbox, monkeypatch, capsys, out, code):
    monkeypatch.setenv("FAKE_ANG_SEND_OUT", out)
    monkeypatch.setenv("FAKE_ANG_SEND_EXIT", code)
    message_id = IDS[0]
    put(outbox, message_id)
    result = run(world, monkeypatch, capsys, (message_id,))
    assert result.code == exit_codes.EXIT_UNKNOWN, result.err
    assert result.out == ""
    assert len(sends(world)) == 1
    record = stored(outbox, message_id)
    assert record["status"] == "unknown"
    assert "backfilled" not in record
    assert record["backfill_reason"] == "angareion exit 2"
    assert "勿盲目重送" in result.err


def test_d12_a_failed_mark_after_a_successful_post_is_unknown_and_may_duplicate(world, outbox, monkeypatch, capsys):
    real = direct._rename
    seen = {"count": 0}

    def fail_second(source, target):
        seen["count"] += 1
        if seen["count"] == 2:  # the claim is the first publish; the result is the second
            raise OSError(errno.EIO, "mark failed")
        return real(source, target)

    monkeypatch.setattr(direct, "_rename", fail_second)
    message_id = IDS[0]
    put(outbox, message_id)
    result = run(world, monkeypatch, capsys, (message_id,))
    assert result.code == exit_codes.EXIT_UNKNOWN, result.err
    assert len(sends(world)) == 1
    assert stored(outbox, message_id)["status"] == "claimed"
    assert "勿盲目重送" in result.err


def test_d12_a_backfill_call_that_raises_is_unknown(world, outbox, monkeypatch, capsys):
    def explode(args):
        raise RuntimeError("the POST may have landed")

    monkeypatch.setattr(cli, "_run_angareion", explode)
    message_id = IDS[0]
    put(outbox, message_id)
    result = run(world, monkeypatch, capsys, (message_id,))
    assert result.code == exit_codes.EXIT_UNKNOWN, result.err
    assert stored(outbox, message_id)["status"] == "unknown"
    assert "補登呼叫失敗" in result.err


def test_d12_an_angareion_that_cannot_start_is_provably_unsent_and_restored(world, outbox, monkeypatch, capsys):
    def not_started(args):
        return None, "", "angareion: not found"

    monkeypatch.setattr(cli, "_run_angareion", not_started)
    message_id = IDS[0]
    put(outbox, message_id)
    result = run(world, monkeypatch, capsys, (message_id,))
    assert result.code == exit_codes.EXIT_BACKFILL_MANUAL, result.err
    assert sends(world) == []
    record = stored(outbox, message_id)
    assert record["status"] == "delivered"
    assert "backfilled" not in record
    assert "確定沒送出" in result.err


def test_d12_the_best_effort_query_reports_the_ref_and_never_changes_the_status(world, outbox, monkeypatch, capsys):
    message_id = IDS[0]
    put(outbox, message_id, status="claimed")
    monkeypatch.setenv("FAKE_ANG_LOG_OUT", json.dumps(
        [{"attachments": [{"name": "direct", "ref": message_id}]}], ensure_ascii=False))
    result = run(world, monkeypatch, capsys, (message_id,))
    assert result.code == exit_codes.EXIT_UNKNOWN, result.err
    assert stored(outbox, message_id)["status"] == "claimed"
    assert "近期訊息有同一個 direct ref" in result.err
    (log,) = calls(world, "log")
    # #1090: the hint reads from one hour before the named id's own time (this id: 2016-07-30 23:54:10 UTC).
    assert log["argv"] == ["log", f"--channel={CHANNEL}", "--limit=100", "--since=2016-07-30T22:54:10Z", "--json"]


def test_d12_the_best_effort_query_runs_at_most_once_per_channel(world, outbox, monkeypatch, capsys):
    first, second = IDS[0], IDS[1]
    put(outbox, first, status="claimed")
    put(outbox, second, status="claimed")
    result = run(world, monkeypatch, capsys, (first, second))
    assert result.code == exit_codes.EXIT_UNKNOWN, result.err
    assert len(calls(world, "log")) == 1
    assert sends(world) == []


# ---------------------------------------------------------------- D13: the receiver's clue


def _backfill_section(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.search(r"^## [^\n]*補登[^\n]*\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    assert match, f"{path.name} has no 補登 section"
    return match.group(1)


@pytest.mark.parametrize("path", [DOCS, SKILL])
def test_d13_the_backfill_section_names_the_ref_and_refuses_dedup_and_trust(path):
    section = _backfill_section(path)
    assert "direct=<id>" in section
    assert "at-least-once" in section and "可能重複" in section
    assert "不自動去重" in section or "不保證自動去重" in section
    assert "授權" in section and "人工核對" in section


# ---------------------------------------------------------------- D15: explicit only


def test_d15_backfill_without_ids_is_usage_and_touches_nothing(world, outbox, monkeypatch, capsys):
    message_id = IDS[0]
    put(outbox, message_id)
    result = run_aicomm(["backfill"], monkeypatch, capsys)
    assert result.code == exit_codes.EXIT_USAGE
    assert world.calls() == []
    assert stored(outbox, message_id)["status"] == "delivered"
    assert [p.name for p in outbox.iterdir()] == [f"{message_id}.json"]


def test_d15_only_the_named_record_is_touched(world, outbox, monkeypatch, capsys):
    named, other = IDS[0], IDS[1]
    put(outbox, named)
    put(outbox, other)
    result = run(world, monkeypatch, capsys, (named,))
    assert result.code == exit_codes.EXIT_OK, result.err
    assert stored(outbox, named)["backfilled"]
    assert "backfilled" not in stored(outbox, other)
    (send,) = sends(world)
    assert f"--ref=direct={named}" in send["argv"]


def test_d15_an_ordinary_send_never_leaves_a_record_for_backfill(world, outbox, monkeypatch, capsys):
    world.sidecar.agents[RECIPIENT] = {"id": RECIPIENT, "state": "idle"}
    sent = run_aicomm(["send", "--channel", CHANNEL, "--to", RECIPIENT, "--body", "x"],
                      monkeypatch, capsys)
    assert sent.code == exit_codes.EXIT_OK, sent.err
    assert list(outbox.glob("*.json")) == []
    before = len(sends(world))
    # The id an ordinary send printed is not a direct record: backfill refuses it.
    result = run_aicomm(["backfill", "--id", sent.out.strip()], monkeypatch, capsys)
    assert result.code == exit_codes.EXIT_BACKFILL_MANUAL
    assert len(sends(world)) == before


def test_d15_an_unknown_result_is_never_reported_done(world, outbox, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_ANG_SEND_EXIT", "2")
    message_id = IDS[0]
    put(outbox, message_id)
    result = run(world, monkeypatch, capsys, (message_id,))
    assert result.code == exit_codes.EXIT_UNKNOWN
    assert result.out == ""
    assert "backfilled" not in stored(outbox, message_id)


def test_an_unknown_outcome_wins_over_a_manual_one(world, outbox, monkeypatch, capsys):
    unknown_id, manual_id = IDS[0], IDS[1]
    put(outbox, unknown_id, status="claimed")
    put(outbox, manual_id, status="pending")
    result = run(world, monkeypatch, capsys, (unknown_id, manual_id))
    assert result.code == exit_codes.EXIT_UNKNOWN, result.err
    assert sends(world) == []


# ---------------------------------------------------------------- usage and exit codes


@pytest.mark.parametrize("bad", ["not-a-ulid", "01arz3ndektsv4rrffq69g5fav", "", "0" * 27])
def test_a_bad_id_is_usage_and_touches_nothing(world, outbox, monkeypatch, capsys, bad):
    result = run_aicomm(["backfill", "--id", bad], monkeypatch, capsys)
    assert result.code == exit_codes.EXIT_USAGE
    assert world.calls() == []
    assert list(outbox.iterdir()) == []


def test_a_relative_outbox_is_usage_and_touches_nothing(world, outbox, monkeypatch, capsys):
    put(outbox, IDS[0])
    result = run_aicomm(argv_for(IDS[0], outbox_dir=Path("relative")), monkeypatch, capsys)
    assert result.code == exit_codes.EXIT_USAGE
    assert world.calls() == []


def test_a_missing_outbox_directory_is_usage_and_touches_nothing(world, outbox, tmp_path, monkeypatch, capsys):
    put(outbox, IDS[0])
    result = run_aicomm(argv_for(IDS[0], outbox_dir=tmp_path / "no-such-outbox"),
                        monkeypatch, capsys)
    assert result.code == exit_codes.EXIT_USAGE
    assert world.calls() == []
    assert not (tmp_path / "no-such-outbox").exists()


def test_an_id_that_is_not_in_the_outbox_is_manual(world, outbox, monkeypatch, capsys):
    result = run(world, monkeypatch, capsys, (IDS[0],))
    assert result.code == exit_codes.EXIT_BACKFILL_MANUAL, result.err
    assert sends(world) == []
    assert "查無此 id" in result.err


def test_the_outbox_flag_overrides_the_environment(world, outbox, tmp_path, monkeypatch, capsys):
    other = tmp_path / "other-outbox"
    other.mkdir(mode=0o700)
    put(other, IDS[0])
    result = run(world, monkeypatch, capsys, (IDS[0],), outbox_dir=other)
    assert result.code == exit_codes.EXIT_OK, result.err
    assert stored(other, IDS[0])["backfilled"]
    assert not (outbox / f"{IDS[0]}.json").exists()


def test_exit_codes_backfill_manual_is_7_and_comes_from_the_shared_module():
    assert exit_codes.EXIT_BACKFILL_MANUAL == 7
    tree = ast.parse(Path(backfill.__file__).read_text(encoding="utf-8"))
    imported = {alias.name for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom) and node.module == "aicomm"
                for alias in node.names}
    assert "exit_codes" in imported and "cli" not in imported
    used = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name) and node.value.id == "exit_codes"}
    assert "EXIT_BACKFILL_MANUAL" in used
