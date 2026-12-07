"""aicomm backfill, the low findings of the #701 B2 review (#707 L1–L3).

L1: quarantining a corrupt record must not overwrite an older `.bad` of the same id.
L2: a read error (EIO, permissions) is not corruption: keep the file, report manual.
L3: the two meanings of `unknown` are written down (B1 poke vs backfill POST), and a
failure to restore `delivered` after `angareion` never started is reported as `unknown`
(exit 6), because the record stays `claimed` and the next run reads it as unknown.

In-process against the fake `angareion` and a temporary outbox, like the B2 tests.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import errno
from pathlib import Path

import pytest

from aicomm import cli, direct, exit_codes
from test_aicomm_backfill import (DOCS, IDS, SKILL, _backfill_section, outbox, put,  # noqa: F401
                                  run, sends, stored)
from _aicomm_fakes import aicomm_world as world  # noqa: F401  (the fixture)


def bad_files(outbox: Path, message_id: str) -> list[Path]:
    """Every quarantined copy of one id, oldest name first (`.bad`, `.bad.1`, …)."""
    return sorted(outbox.glob(f"{message_id}.json.bad*"))


# ---------------------------------------------------------------- L1: never overwrite .bad


def test_l1_an_older_bad_is_kept_and_each_quarantine_takes_a_new_name(world, outbox, monkeypatch, capsys):
    message_id = IDS[0]
    record = outbox / f"{message_id}.json"
    older = outbox / f"{message_id}.json.bad"
    older.write_text("older evidence", encoding="utf-8")
    record.write_text("{not json", encoding="utf-8")

    first = run(world, monkeypatch, capsys, (message_id,))
    assert first.code == exit_codes.EXIT_BACKFILL_MANUAL, first.err
    assert older.read_text(encoding="utf-8") == "older evidence"
    assert (outbox / f"{message_id}.json.bad.1").read_text(encoding="utf-8") == "{not json"
    assert not record.exists()

    # A second corrupt record of the same id must not touch either earlier copy.
    record.write_text("{still not json", encoding="utf-8")
    second = run(world, monkeypatch, capsys, (message_id,))
    assert second.code == exit_codes.EXIT_BACKFILL_MANUAL, second.err
    assert older.read_text(encoding="utf-8") == "older evidence"
    assert (outbox / f"{message_id}.json.bad.1").read_text(encoding="utf-8") == "{not json"
    assert (outbox / f"{message_id}.json.bad.2").read_text(encoding="utf-8") == "{still not json"
    assert not record.exists()
    assert [path.name for path in bad_files(outbox, message_id)] == [
        f"{message_id}.json.bad", f"{message_id}.json.bad.1", f"{message_id}.json.bad.2"]
    assert sends(world) == []


# ---------------------------------------------------------------- L2: read errors are manual


def test_l2_a_read_error_is_manual_and_the_record_is_kept(world, outbox, monkeypatch, capsys):
    message_id = IDS[0]
    put(outbox, message_id)
    record = outbox / f"{message_id}.json"
    original = record.read_bytes()
    real = Path.read_bytes

    def failing(self):
        if self == record:
            raise OSError(errno.EIO, "Input/output error")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", failing)
    result = run(world, monkeypatch, capsys, (message_id,))

    assert result.code == exit_codes.EXIT_BACKFILL_MANUAL, result.err
    assert result.out == ""
    assert sends(world) == []
    assert record.is_file()
    assert real(record) == original
    assert bad_files(outbox, message_id) == []
    assert "讀不到" in result.err and "原檔保留" in result.err


# ---------------------------------------------------------------- L3: the two unknowns


@pytest.mark.parametrize("path", [DOCS, SKILL], ids=["docs", "skill"])
def test_l3_the_docs_distinguish_the_two_unknowns_by_backfill_reason(path):
    section = _backfill_section(path).replace("*", "")
    assert "backfill_reason" in section
    assert "sidecar 戳可能已被受理" in section
    assert "補登 POST 結果不明" in section


def test_l3_a_restore_that_cannot_be_written_is_unknown_not_manual(world, outbox, monkeypatch, capsys):
    def not_started(args):
        return None, "", "angareion: not found"

    monkeypatch.setattr(cli, "_run_angareion", not_started)
    real = direct._rename
    seen = {"count": 0}

    def fail_second(source, target):
        seen["count"] += 1
        if seen["count"] == 2:  # the claim is the first publish; the restore is the second
            raise OSError(errno.EIO, "restore failed")
        real(source, target)

    monkeypatch.setattr(direct, "_rename", fail_second)
    message_id = IDS[0]
    put(outbox, message_id)

    result = run(world, monkeypatch, capsys, (message_id,))
    assert result.code == exit_codes.EXIT_UNKNOWN, result.err
    assert result.out == ""
    assert sends(world) == []
    record = stored(outbox, message_id)
    assert record["status"] == "claimed"
    assert "backfilled" not in record
    assert "確定沒送出" in result.err and "留在 claimed" in result.err

    # The next run, with writes working again, reads the leftover claim exactly as unknown.
    monkeypatch.setattr(direct, "_rename", real)
    again = run(world, monkeypatch, capsys, (message_id,))
    assert again.code == exit_codes.EXIT_UNKNOWN, again.err
    assert "claimed" in again.err
    assert sends(world) == []
    assert stored(outbox, message_id)["status"] == "claimed"
