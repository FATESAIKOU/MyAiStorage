import _guard  # noqa: F401

import json

import pytest

from agora import cli, header as h, store
from agora.agents.claude import find_jsonl
from test_continue_round_child import lab, _seed_import, _record, CL_SID, paths, run  # noqa: F401

TEXT = "ZZ1056 新增內容"


def test_deleted_target_quiet_recovery_removes_pending(capsys, lab):
    a = _seed_import(capsys)
    agent = cli.load_agent("claude")
    record = _record(a, CL_SID, lab["work"])
    record["before_count"] = agent.export(CL_SID, lab["work"]).message_count
    pending, lock = cli._write_pending(paths(), record)
    try:
        code, _, err = run(capsys, "delete", "session", a, "--force", "--yes")
        assert code == 0, err
    finally:
        lock.close()
    cli.recover_pending(paths())
    assert not pending.exists()
    assert not list(paths().mirror.glob("*/session.md"))


@pytest.mark.parametrize("recollect_fails", [False, True])
def test_force_delete_after_periodic_write(capsys, lab, monkeypatch, recollect_fails):
    a = _seed_import(capsys)
    original_collect = cli.collect_increment
    observed = {}

    def do_round_then_delete(proc, run_, agent, interval, stop):
        proc.wait()
        sid = run_.record["agent_session_id"]
        session = find_jsonl(sid, run_.record["dir"])
        message = {"type": "user", "sessionId": sid, "uuid": "10560000-0000-4000-8000-000000000001",
                   "parentUuid": None, "timestamp": "2026-10-19T00:00:00.000Z",
                   "cwd": run_.record["dir"], "message": {"role": "user", "content": TEXT}}
        with session.open("a", encoding="utf-8") as f:
            f.write(json.dumps(message, ensure_ascii=False) + "\n")
        before_count = run_.record["before_count"]
        cli._periodic_write(run_, agent)
        assert run_.wrote and run_.fingerprint is not None
        assert run_.record["before_count"] == before_count
        assert TEXT in (paths().mirror / a.split(":")[1] / "session.md").read_text()
        assert cli.main(["delete", "session", a, "--force", "--yes"]) == 0
        ulid = a.split(":")[1]
        assert not (paths().mirror / ulid).exists()
        assert not (paths().outbox / ulid).exists()
        assert not (lab["remote"] / "agora" / "sessions" / ulid).exists()
        observed["pending"] = run_.pending
        if recollect_fails:
            def fail(*args, **kwargs):
                raise RuntimeError("recollect failure")
            monkeypatch.setattr(cli, "collect_increment", fail)
        else:
            monkeypatch.setattr(cli, "collect_increment", original_collect)
        return False

    monkeypatch.setattr(cli, "_wait_agent", do_round_then_delete)
    code, out, err = run(capsys, "continue", "session", a, "--agent", "claude",
                         "--dir", str(lab["work"]), "--sync-period", "0.005")
    assert "pending" in observed
    if recollect_fails:
        assert code != 0 and "recollect failure" in err
        assert observed["pending"].exists()
        return
    assert code == 0, err
    assert not observed["pending"].exists()
    assert not list(paths().pending.glob("*.json"))
    [doc] = list(paths().mirror.glob("*/session.md"))
    hdr, body = h.split_document(doc.read_text())
    assert hdr["id"] != a
    assert out.splitlines()[-1] == hdr["id"]
    assert [p["id"] for p in h.agora_of(hdr)["parents"]] == [a]
    assert TEXT in body
    assert store.Index(paths()).header(a.split(":")[1]) is None
    assert not (lab["remote"] / "agora" / "sessions" / a.split(":")[1]).exists()
