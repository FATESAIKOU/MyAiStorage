import _guard  # noqa: F401
import json
import os
from pathlib import Path
from unittest import mock

import pytest

from agora import cli, outbox_status, store


def _mk_entry(paths: store.Paths, ulid: str, *, since: float | None = None, mtime: float | None = None, prefix: str = "") -> Path:
    folder = paths.outbox / f"{prefix}{ulid}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "session.md").write_text("---\nid: agora:" + ulid + "\n---\n", encoding="utf-8")
    if since is not None:
        (folder / store.OUTBOX_SINCE_FILE).write_text(f"{since}\n", encoding="ascii")
    if mtime is not None:
        os.utime(folder, (mtime, mtime))
    return folder


def _fake_paths(tmp_path: Path) -> store.Paths:
    paths = store.Paths.from_env()
    paths.outbox.mkdir(parents=True, exist_ok=True)
    paths.state.mkdir(parents=True, exist_ok=True)
    return paths


def test_c973_1_stale_alert_picks_oldest_and_counts_all(tmp_path):
    paths = _fake_paths(tmp_path)
    now = 1_800_000_000.0
    _mk_entry(paths, "01AAAAAAAAAAAAAAAAAAAAAAAA", since=now - 4000.0)
    _mk_entry(paths, "01BBBBBBBBBBBBBBBBBBBBBBBB", since=now - 100.0)

    alert = outbox_status.stale_alert(store.outbox_folders(paths), now=now, threshold=3600)
    assert alert == {
        "oldest_id": "agora:01AAAAAAAAAAAAAAAAAAAAAAAA",
        "age_seconds": 4000,
        "threshold_seconds": 3600,
        "count": 2,
    }


def test_c973_2_not_stale_at_or_below_threshold_and_negative_age(tmp_path, capsys, monkeypatch):
    paths = _fake_paths(tmp_path)
    now = 1_800_000_000.0
    _mk_entry(paths, "01AAAAAAAAAAAAAAAAAAAAAAAA", since=now - 3600.0)
    _mk_entry(paths, "01BBBBBBBBBBBBBBBBBBBBBBBB", since=now + 10.0)

    assert outbox_status.stale_alert(store.outbox_folders(paths), now=now, threshold=3600) is None

    monkeypatch.setattr(store, "now", lambda: now)
    rc = cli.main(["search", "session", "--no-sync"])
    err = capsys.readouterr().err
    assert rc == 0
    assert "agora-outbox-stale" not in err


@pytest.mark.parametrize("raw", ["", "0", "-1", "abc", "nan", "inf", "1.5", "9" * 5000])
def test_c973_3_invalid_threshold_falls_back_to_3600(tmp_path, raw, capsys, monkeypatch):
    assert outbox_status.stale_threshold({outbox_status.STALE_SECONDS_ENV: raw}) == 3600
    assert outbox_status.stale_threshold({outbox_status.STALE_SECONDS_ENV: "60"}) == 60

    paths = _fake_paths(tmp_path)
    now = 1_800_000_000.0
    _mk_entry(paths, "01AAAAAAAAAAAAAAAAAAAAAAAA", since=now - 100.0)
    monkeypatch.setenv(outbox_status.STALE_SECONDS_ENV, raw)
    monkeypatch.setattr(store, "now", lambda: now)
    rc = cli.main(["search", "session", "--no-sync"])
    err = capsys.readouterr().err
    assert rc == 0
    assert "agora-outbox-stale" not in err


def test_c973_4_outbox_status_json_stale_and_stderr_unchanged(tmp_path, capsys, monkeypatch):
    paths = _fake_paths(tmp_path)
    now = 1_800_000_000.0
    monkeypatch.setattr(store, "now", lambda: now)

    rc = outbox_status.main(["status", "--json"])
    out, err = capsys.readouterr()
    assert rc == 0
    data = json.loads(out)
    assert data["v"] == 1
    assert list(data.keys())[-2:] == ["stale", "pending"]
    assert data["stale"] is None
    err_lines = err.splitlines()
    assert len(err_lines) == 1
    assert err_lines[0].startswith("agora-outbox-status ")

    _mk_entry(paths, "01AAAAAAAAAAAAAAAAAAAAAAAA", since=now - 4000.0)
    rc2 = outbox_status.main(["status", "--json"])
    out2, err2 = capsys.readouterr()
    assert rc2 == 0
    data2 = json.loads(out2)
    assert data2["v"] == 1
    assert data2["stale"] == {
        "oldest_id": "agora:01AAAAAAAAAAAAAAAAAAAAAAAA",
        "age_seconds": 4000,
        "threshold_seconds": 3600,
        "count": 1,
    }
    err2_lines = err2.splitlines()
    assert len(err2_lines) == 1
    assert err2_lines[0].startswith("agora-outbox-status ")

    # Text mode: stale alert line appears before entry line, stderr stays 1 line
    rc_txt = outbox_status.main(["status"])
    out_txt, err_txt = capsys.readouterr()
    assert rc_txt == 0
    txt_lines = out_txt.splitlines()
    alert_line = "[agora] 告警：outbox 最舊一筆（agora:01AAAAAAAAAAAAAAAAAAAAAAAA）已積壓 4000 秒（門檻 3600 秒，共 1 筆）"
    alert_idx = txt_lines.index(alert_line)
    entry_idx = next(i for i, line in enumerate(txt_lines) if line.startswith("agora:01AAAAAAAAAAAAAAAAAAAAAAAA "))
    assert alert_idx < entry_idx
    err_txt_lines = err_txt.splitlines()
    assert len(err_txt_lines) == 1
    assert err_txt_lines[0].startswith("agora-outbox-status ")

    # Text mode: not stale has no alert line
    (paths.outbox / "01AAAAAAAAAAAAAAAAAAAAAAAA" / store.OUTBOX_SINCE_FILE).write_text(f"{now - 100.0}\n", encoding="ascii")
    rc_ok = outbox_status.main(["status"])
    out_ok, err_ok = capsys.readouterr()
    assert rc_ok == 0
    assert "[agora] 告警：outbox" not in out_ok
    assert len(err_ok.splitlines()) == 1


def test_c973_5_alive_lock_refused_and_oserror_tolerance(tmp_path, capsys, monkeypatch):
    paths = _fake_paths(tmp_path)
    now = 1_800_000_000.0
    ulid = "01AAAAAAAAAAAAAAAAAAAAAAAA"
    folder = _mk_entry(paths, ulid, since=now - 5000.0)
    lock_file = paths.state / outbox_status.LOCK_FILE
    lock_file.write_text("", encoding="utf-8")
    st = os.stat(lock_file)
    proc_line = f"1: FLOCK ADVISORY WRITE 1234 {os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino} 0 EOF\n"
    (paths.state / "publish-results.jsonl").write_text(
        json.dumps({"v": 1, "ts": "2027-01-15T00:00:00Z", "batch": "ab12cd34", "id": f"agora:{ulid}", "result": "refused", "code": "occupied", "g": 1, "owner": "someone", "mode": "background"}) + "\n",
        encoding="utf-8",
    )

    snap = outbox_status.snapshot(paths, wall=lambda: now, proc_locks=lambda: proc_line)
    assert snap["uploader"]["lock_holder"] == "alive"
    assert snap["stale"] is not None
    assert snap["stale"]["oldest_id"] == f"agora:{ulid}"

    # Refused (without alive lock) still alerts
    snap_refused = outbox_status.snapshot(paths, wall=lambda: now, proc_locks=lambda: "")
    assert snap_refused["entries"][0]["stage"] == "lease-refused"
    assert snap_refused["stale"] is not None

    # Disappeared entry (stat raises OSError) is skipped without raising
    vanished = paths.outbox / "01VANISHED0000000000000000"
    assert outbox_status.stale_alert({ulid: folder, "01VANISHED0000000000000000": vanished}, now=now, threshold=3600) is not None
    assert outbox_status.stale_alert({"01VANISHED0000000000000000": vanished}, now=now, threshold=3600) is None

    # outbox_folders raising OSError in a non-push command does not alert and keeps exit code 0
    monkeypatch.setattr(store, "now", lambda: now)
    monkeypatch.setattr(store, "outbox_count", lambda _p: 0)
    with mock.patch.object(store, "outbox_folders", side_effect=OSError("boom")):
        rc = cli.main(["search", "session", "--no-sync"])
    err = capsys.readouterr().err
    assert rc == 0
    assert "agora-outbox-stale" not in err


def test_c973_6_foreground_command_prints_stale_marker_and_chinese_alert(tmp_path, capsys, monkeypatch):
    paths = _fake_paths(tmp_path)
    now = 1_800_000_000.0
    ulid = "01AAAAAAAAAAAAAAAAAAAAAAAA"
    _mk_entry(paths, ulid, since=now - 7200.0)
    monkeypatch.setattr(store, "now", lambda: now)

    rc = cli.main(["search", "session", "--no-sync"])
    err = capsys.readouterr().err
    assert rc == 0
    assert f"agora-outbox-stale count=1 oldest_id=agora:{ulid} age_seconds=7200 threshold_seconds=3600" in err
    assert f"[agora] 告警：outbox 最舊一筆（agora:{ulid}）已積壓 7200 秒（門檻 3600 秒，共 1 筆）" in err


def test_c973_7_stage_inherits_since_across_re_stage_and_done_then_resets_when_cleared(tmp_path, monkeypatch):
    paths = _fake_paths(tmp_path)
    ulid = "01AAAAAAAAAAAAAAAAAAAAAAAA"
    header = {"id": f"agora:{ulid}"}
    t0 = 1_800_000_000.0

    monkeypatch.setattr(store, "now", lambda: t0)
    store.stage(paths, header, "body 1", None)
    assert store.outbox_since(paths.outbox / ulid) == t0

    # Re-stage at t0 + 4000 keeps t0
    monkeypatch.setattr(store, "now", lambda: t0 + 4000.0)
    store.stage(paths, header, "body 2", None)
    assert store.outbox_since(paths.outbox / ulid) == t0

    # Move to .done-<ULID> and re-stage keeps t0
    (paths.outbox / ulid).rename(paths.outbox / f".done-{ulid}")
    monkeypatch.setattr(store, "now", lambda: t0 + 5000.0)
    store.stage(paths, header, "body 3", None)
    assert store.outbox_since(paths.outbox / ulid) == t0

    # Clear outbox and stage again resets .since
    for p in list(paths.outbox.iterdir()):
        if p.is_dir():
            for c in p.iterdir():
                c.unlink()
            p.rmdir()
    monkeypatch.setattr(store, "now", lambda: t0 + 9000.0)
    store.stage(paths, header, "body 4", None)
    assert store.outbox_since(paths.outbox / ulid) == t0 + 9000.0


def test_c973_8_outbox_since_falls_back_to_folder_mtime(tmp_path):
    paths = _fake_paths(tmp_path)
    target_mtime = 1_700_000_000.0

    # No .since file
    no_since = _mk_entry(paths, "01AAAAAAAAAAAAAAAAAAAAAAAA", mtime=target_mtime)
    assert store.outbox_since(no_since) == target_mtime

    # Corrupt / non-finite .since
    for idx, bad in enumerate(["abc", "nan", "inf", "-inf"]):
        folder = _mk_entry(paths, f"01BBBBBBBBBBBBBBBBBBBBBBB{idx}")
        (folder / store.OUTBOX_SINCE_FILE).write_text(bad, encoding="ascii")
        os.utime(folder, (target_mtime, target_mtime))
        assert store.outbox_since(folder) == target_mtime


def test_c973_7_stage_uses_now_when_previous_outbox_since_is_none(tmp_path, monkeypatch):
    paths = _fake_paths(tmp_path)
    ulid = "01AAAAAAAAAAAAAAAAAAAAAAAA"
    header = {"id": f"agora:{ulid}"}
    t0 = 1_800_000_000.0
    t1 = t0 + 5000.0

    monkeypatch.setattr(store, "now", lambda: t0)
    store.stage(paths, header, "body 1", None)

    monkeypatch.setattr(store, "now", lambda: t1)
    real_outbox_since = store.outbox_since
    with mock.patch.object(store, "outbox_since", return_value=None):
        store.stage(paths, header, "body 2", None)
    assert real_outbox_since(paths.outbox / ulid) == t1
