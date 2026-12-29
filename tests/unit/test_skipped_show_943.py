import _guard

import pytest

from agora import backoff, cli, header, store
from test_bulk_files_from_835 import drive, session_on_drive, change_on_drive, sessions_on, calls  # noqa: F401


def test_retry_after_failed_download(drive, monkeypatch, capsys):
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    paths = store.Paths.from_env()
    ulid = session_on_drive(paths)
    store.sync(paths, kick=False)
    change_on_drive(drive, ulid)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copyto")
    store.sync(paths, kick=False)
    assert store.skipped_before(paths, store.Index(paths), ulid)
    last_sync = (paths.state / "last-sync").read_bytes()
    capsys.readouterr()
    for _ in range(2):
        mark = len(calls(drive))
        assert cli.main(["show", "session", "agora:" + ulid]) == 0
        captured = capsys.readouterr()
        assert "讀不到，先跳過" in captured.err
        assert "又改了一次" not in captured.out
        recent = calls(drive)[mark:]
        assert sum("lsjson" in c for c in recent) <= 1
        assert sum("copyto" in c for c in recent) <= 1
    assert (paths.state / "last-sync").read_bytes() == last_sync
    monkeypatch.delenv("FAKE_RCLONE_FAIL")
    assert cli.main(["show", "session", "agora:" + ulid]) == 0
    assert "又改了一次" in capsys.readouterr().out
    assert store.Index(paths).md5(ulid) == store.md5_file(sessions_on(drive) / ulid / "session.md")
    assert not store.skipped_before(paths, store.Index(paths), ulid)
    mark = len(calls(drive))
    assert cli.main(["show", "session", "agora:" + ulid]) == 0
    assert len(calls(drive)) == mark


def skipped_world(drive, monkeypatch):
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    paths = store.Paths.from_env()
    ulid = session_on_drive(paths)
    store.sync(paths, kick=False)
    change_on_drive(drive, ulid)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copyto")
    store.sync(paths, kick=False)
    return paths, ulid


def test_marker_retained_and_missing_row(drive, monkeypatch):
    paths, ulid = skipped_world(drive, monkeypatch)
    index = store.Index(paths)
    marker = next((paths.state / "skipped").iterdir())
    mtime = marker.stat().st_mtime_ns
    store._mark_skipped(paths, index, ulid)
    store._mark_skipped(paths, index, "0" * 26)
    assert marker.stat().st_mtime_ns == mtime
    assert len(list(marker.parent.iterdir())) == 1
    monkeypatch.delenv("FAKE_RCLONE_FAIL")
    store.sync(paths, kick=False)
    assert marker.exists()
    assert not store.skipped_before(paths, store.Index(paths), ulid)


def test_fingerprint_refreshes(drive, monkeypatch, capsys):
    paths, ulid = skipped_world(drive, monkeypatch)
    monkeypatch.delenv("FAKE_RCLONE_FAIL")
    assert cli.main(["show", "session", "agora:" + ulid, "--fingerprint"]) == 0
    assert store.Index(paths).md5(ulid) == store.md5_file(sessions_on(drive) / ulid / "session.md")
    store.Index(paths).drop(ulid)
    assert not store.skipped_before(paths, store.Index(paths), ulid)


def test_marker_path_is_file(drive, monkeypatch):
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    paths = store.Paths.from_env()
    ulid = session_on_drive(paths)
    store.sync(paths, kick=False)
    (paths.state / "skipped").write_text("blocked")
    change_on_drive(drive, ulid)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copyto")
    store.sync(paths, kick=False)
    assert not store.skipped_before(paths, store.Index(paths), ulid)
    assert (paths.state / "last-sync").exists()
    assert cli.main(["show", "session", "agora:" + ulid]) == 0


def test_local_only(drive, monkeypatch):
    paths, ulid = skipped_world(drive, monkeypatch)
    mark = len(calls(drive))
    assert cli.main(["show", "session", "agora:" + ulid, "--local-only"]) == 0
    assert len(calls(drive)) == mark


def test_other_commands_do_not_refresh(drive, monkeypatch):
    paths, ulid = skipped_world(drive, monkeypatch)
    monkeypatch.delenv("FAKE_RCLONE_FAIL")
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected refresh_one")
    monkeypatch.setattr(store, "refresh_one", unexpected)
    assert cli.main(["show", "session", "agora:" + ulid, "--remote"]) == 0
    assert cli.main(["search", "session", "--no-sync"]) == 0


def test_deadline_returns_local(drive, monkeypatch, capsys):
    paths, ulid = skipped_world(drive, monkeypatch)
    def stop(*args, **kwargs):
        raise store.DeadlineExceeded("expired", op="show", budget=1, elapsed=1)
    monkeypatch.setattr(store, "refresh_one", stop)
    capsys.readouterr()
    assert cli.main(["show", "session", "agora:" + ulid]) == 0
    captured = capsys.readouterr()
    assert "顯示的是本機的版本" in captured.err
    assert "agora-deadline" in captured.err


def test_rate_limit_returns_local(drive, monkeypatch, capsys):
    paths, ulid = skipped_world(drive, monkeypatch)
    def stop(*args, **kwargs):
        raise store.RateLimited(backoff.Hold(next_retry_at=2000000000, retry_after=10,
                                              consecutive=1, scope="read"))
    monkeypatch.setattr(store, "refresh_one", stop)
    capsys.readouterr()
    assert cli.main(["show", "session", "agora:" + ulid]) == 0
    assert "顯示的是本機的版本" in capsys.readouterr().err


@pytest.mark.parametrize("result", ["updated", "current", "local", "failed", "unfinished", "gone", "orphans", "empty"])
def test_refresh_results(drive, monkeypatch, capsys, result):
    paths, ulid = skipped_world(drive, monkeypatch)
    monkeypatch.setattr(store, "refresh_one", lambda *a, **kw: result)
    capsys.readouterr()
    assert cli.main(["show", "session", "agora:" + ulid]) == 0
    err = capsys.readouterr().err
    if result == "unfinished":
        assert "還沒寫完" in err
    else:
        assert ("讀不到，先跳過" in err) == (result in ("failed", "empty"))


def test_parse_failure_and_repair(drive, monkeypatch, capsys):
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    paths = store.Paths.from_env()
    ulid = session_on_drive(paths)
    store.sync(paths, kick=False)
    remote = sessions_on(drive) / ulid / "session.md"
    good = remote.read_text()
    remote.write_text("bad document")
    store.sync(paths, kick=False)
    assert store.skipped_before(paths, store.Index(paths), ulid)
    assert cli.main(["show", "session", "agora:" + ulid]) == 2
    assert "讀不到，先跳過" in capsys.readouterr().err
    remote.write_text(good + "\nfixed\n")
    assert cli.main(["show", "session", "agora:" + ulid]) == 0
    assert "fixed" in capsys.readouterr().out


@pytest.mark.parametrize("side", ["row", "mirror"])
def test_concurrent_change(drive, monkeypatch, side):
    paths, ulid = skipped_world(drive, monkeypatch)
    monkeypatch.delenv("FAKE_RCLONE_FAIL")
    index = store.Index(paths)
    real = store.Drive.download
    mirror = paths.mirror / ulid / "session.md"

    def download(self, *args, **kwargs):
        real(self, *args, **kwargs)
        if side == "mirror":
            mirror.write_text("changed elsewhere")
        else:
            index.drop(ulid)

    monkeypatch.setattr(store.Drive, "download", download)
    assert store.refresh_one(paths, index, ulid) == "local"
    if side == "mirror":
        assert mirror.read_text() == "changed elsewhere"
    else:
        assert index.md5(ulid) is None


def test_presync_write_after_concurrent_mirror_change(drive, monkeypatch):
    paths, ulid = skipped_world(drive, monkeypatch)
    monkeypatch.delenv("FAKE_RCLONE_FAIL")
    real = store.Drive.download
    mirror = paths.mirror / ulid / "session.md"
    changed = []

    def download(self, *args, **kwargs):
        real(self, *args, **kwargs)
        if not changed:
            mirror.write_bytes((sessions_on(drive) / ulid / "session.md").read_bytes())
            hdr, body = header.split_document(mirror.read_text())
            store.Index(paths).put(ulid, store.md5_file(mirror), hdr, body)
            changed.append(True)

    monkeypatch.setattr(store.Drive, "download", download)
    assert cli.main(["edit", "session", "agora:" + ulid, "--add-tag", "example"]) == 0
    assert changed
