import _guard  # noqa: F401  (T8: these helpers need isolation)

"""The local spool contract: paths, permissions, ready, publish, read state, lock (#653)."""

import json
import os
import stat
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from _aicomm_fakes import make_message, put_local, put_ready
from aicomm import protocol, spool

IDENTITY = "demo-pm-t1"


def root_of(tmp_path) -> Path:
    return tmp_path / "spool"


def ready_root(tmp_path, identity: str = IDENTITY) -> Path:
    root = root_of(tmp_path)
    spool.ensure_identity(str(root), identity)
    return root


# --- where the spool lives -------------------------------------------------------------


def test_the_default_is_under_home_next_to_angareion_state(monkeypatch):
    monkeypatch.delenv("AICOMM_SPOOL_DIR", raising=False)
    monkeypatch.setenv("HOME", "/tmp/some-home")
    assert spool.spool_root() == "/tmp/some-home/.local/state/aicomm/spool"


def test_the_override_must_be_absolute_and_non_empty(monkeypatch):
    monkeypatch.setenv("AICOMM_SPOOL_DIR", "/tmp/elsewhere")
    assert spool.spool_root() == "/tmp/elsewhere"
    for bad in ("", "relative/spool"):
        monkeypatch.setenv("AICOMM_SPOOL_DIR", bad)
        assert spool.spool_root() is None


def test_no_home_means_no_local_path(monkeypatch):
    monkeypatch.delenv("AICOMM_SPOOL_DIR", raising=False)
    monkeypatch.setattr(spool.os.path, "expanduser", lambda _: "/")
    assert spool.spool_root() == "/.local/state/aicomm/spool"
    monkeypatch.setattr(spool.os.path, "expanduser", lambda _: (_ for _ in ()).throw(OSError("no home")))
    assert spool.spool_root() is None


def test_the_default_path_works_in_a_child_process_without_the_override(tmp_path):
    """Design §5 item 1: the default is usable under a sidecar-like child (no extra env)."""
    home = tmp_path / "child-home"
    home.mkdir()
    env = {key: value for key, value in os.environ.items() if key != "AICOMM_SPOOL_DIR"}
    env.update({"HOME": home, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")})
    script = (
        "import os\n"
        "from aicomm import spool\n"
        "print(spool.spool_root())\n"
        "print(spool.ensure_identity(spool.spool_root(), 'demo-pm-t1'))\n"
    )
    done = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True,
                          text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert lines[0] == str(home / ".local" / "state" / "aicomm" / "spool")
    assert lines[1] == str(home / ".local" / "state" / "aicomm" / "spool" / IDENTITY / "messages")


# --- making an identity's inbox --------------------------------------------------------


def test_ensure_identity_creates_0700_layers_and_the_marker_last(tmp_path, monkeypatch):
    root = root_of(tmp_path)
    seen = {}
    original = spool._write_ready

    def spy(base, identity):
        seen["messages_exist"] = os.path.isdir(os.path.join(base, "messages"))
        seen["ready_exists"] = os.path.exists(os.path.join(base, "ready.json"))
        return original(base, identity)

    monkeypatch.setattr(spool, "_write_ready", spy)
    spool.ensure_identity(str(root), IDENTITY)
    assert seen == {"messages_exist": True, "ready_exists": False}
    for path in (root, root / IDENTITY, root / IDENTITY / "messages"):
        info = os.lstat(path)
        assert stat.S_IMODE(info.st_mode) == 0o700
    ready = json.loads((root / IDENTITY / "ready.json").read_text(encoding="utf-8"))
    assert ready == {"version": 1, "identity": IDENTITY}
    assert stat.S_IMODE(os.lstat(root / IDENTITY / "ready.json").st_mode) == 0o600


def test_no_marker_when_messages_cannot_be_made(tmp_path, monkeypatch):
    root = root_of(tmp_path)
    real_mkdir = os.mkdir

    def deny(path, *args, **kwargs):
        # The layer is opened relative to its parent now, so it arrives as "messages"
        # (or as a full path from an older caller).
        if str(path) == "messages" or str(path).endswith(os.sep + "messages"):
            raise PermissionError(13, "denied", str(path))
        return real_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(spool.os, "mkdir", deny)
    with pytest.raises(spool.SpoolError):
        spool.ensure_identity(str(root), IDENTITY)
    assert not (root / IDENTITY / "ready.json").exists()


def test_creating_through_a_symlinked_root_never_touches_its_target(tmp_path):
    """High 1 (J-653-22): no makedirs-through-a-symlink and no chmod of the target."""
    target = tmp_path / "target"
    target.mkdir()
    os.chmod(target, 0o755)
    link = tmp_path / "spool"
    os.symlink(target, link)
    with pytest.raises(spool.SpoolError):
        spool.ensure_identity(str(link), IDENTITY)
    assert stat.S_IMODE(os.lstat(target).st_mode) == 0o755  # never chmodded into shape
    assert not (target / IDENTITY).exists()                 # nothing written through it


def test_an_ancestor_symlink_is_refused(tmp_path):
    """High 1: a symlink above the root is refused, not followed."""
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    os.symlink(real, link)
    root = link / "spool"
    with pytest.raises(spool.SpoolError):
        spool.ensure_identity(str(root), IDENTITY)
    assert not (real / "spool").exists()
    assert spool.ready_is_valid(str(root), IDENTITY) is False


def test_an_existing_ancestor_directory_is_left_alone(tmp_path):
    """Only the root and the layers below it are ours; an ancestor is never chmodded."""
    ancestor = tmp_path / "ancestor"
    ancestor.mkdir()
    os.chmod(ancestor, 0o755)
    spool.ensure_identity(str(ancestor / "spool"), IDENTITY)
    assert stat.S_IMODE(os.stat(ancestor).st_mode) == 0o755
    assert stat.S_IMODE(os.stat(ancestor / "spool").st_mode) == 0o700


def test_an_existing_loose_root_is_refused_not_chmodded(tmp_path):
    root = root_of(tmp_path)
    root.mkdir()
    os.chmod(root, 0o755)
    with pytest.raises(spool.SpoolError):
        spool.ensure_identity(str(root), IDENTITY)
    assert stat.S_IMODE(os.lstat(root).st_mode) == 0o755


@pytest.mark.parametrize("identity", [".", "..", "a/b", "a\\b", "", "Not-An-Address", "../escape"])
def test_a_non_address_identity_gets_no_directory(tmp_path, identity):
    with pytest.raises(spool.SpoolError):
        spool.ensure_identity(str(root_of(tmp_path)), identity)


# --- what a sender checks before publishing -------------------------------------------


def test_a_valid_ready_marker_is_accepted(tmp_path):
    root = ready_root(tmp_path)
    assert spool.ready_is_valid(str(root), IDENTITY) is True


def test_a_missing_marker_is_refused(tmp_path):
    root = root_of(tmp_path)
    spool.ensure_identity(str(root), "demo-pm-t2")
    assert spool.ready_is_valid(str(root), IDENTITY) is False


def test_a_marker_without_messages_is_refused(tmp_path):
    root = root_of(tmp_path)
    root.mkdir(mode=0o700)
    root.chmod(0o700)
    put_ready(root, IDENTITY)
    assert not (root / IDENTITY / "messages").exists()
    assert spool.ready_is_valid(str(root), IDENTITY) is False


def test_a_marker_with_another_identity_is_refused(tmp_path):
    root = root_of(tmp_path)
    spool.ensure_identity(str(root), IDENTITY)
    put_ready(root, IDENTITY, name="demo-pm-t2")
    assert spool.ready_is_valid(str(root), IDENTITY) is False


@pytest.mark.parametrize("version", [2, "1", True, None])
def test_an_unknown_version_is_refused(tmp_path, version):
    root = ready_root(tmp_path)
    put_ready(root, IDENTITY, version=version)
    assert spool.ready_is_valid(str(root), IDENTITY) is False


def test_a_marker_that_is_not_json_is_refused(tmp_path):
    root = ready_root(tmp_path)
    (root / IDENTITY / "ready.json").write_text("not json", encoding="utf-8")
    (root / IDENTITY / "ready.json").chmod(0o600)
    assert spool.ready_is_valid(str(root), IDENTITY) is False


def test_a_loose_mode_on_any_layer_is_refused(tmp_path):
    for layer in ((), (IDENTITY,), (IDENTITY, "messages")):
        root = ready_root(tmp_path / "_".join(layer or ("root",)))
        path = root.joinpath(*layer)
        path.chmod(0o755)
        assert spool.ready_is_valid(str(root), IDENTITY) is False, layer


def test_a_loose_marker_mode_is_refused(tmp_path):
    root = ready_root(tmp_path)
    (root / IDENTITY / "ready.json").chmod(0o644)
    assert spool.ready_is_valid(str(root), IDENTITY) is False


@pytest.mark.parametrize("layer", [(), (IDENTITY,), (IDENTITY, "messages"), (IDENTITY, "ready.json")])
def test_a_symlink_on_any_layer_is_refused(tmp_path, layer):
    root = ready_root(tmp_path)
    target = root.joinpath(*layer)
    if layer and layer[-1] == "ready.json":
        target.unlink()
    else:
        import shutil

        shutil.rmtree(target)
    real = tmp_path / "real"
    real.mkdir(exist_ok=True)
    os.symlink(real, target)
    assert spool.ready_is_valid(str(root), IDENTITY) is False


def test_another_uid_is_not_supported(tmp_path, monkeypatch):
    root = ready_root(tmp_path)
    monkeypatch.setattr(spool, "_euid", lambda: os.geteuid() + 1)
    assert spool.ready_is_valid(str(root), IDENTITY) is False


# --- publishing -----------------------------------------------------------------------


def test_publish_writes_an_immutable_envelope(tmp_path):
    root = ready_root(tmp_path)
    message = make_message(to=IDENTITY)
    result = spool.publish(str(root), IDENTITY, message)
    assert result.kind == spool.PUBLISHED
    path = root / IDENTITY / "messages" / (message["id"] + ".json")
    assert stat.S_IMODE(os.lstat(path).st_mode) == 0o600
    assert json.loads(path.read_text(encoding="utf-8")) == protocol.envelope(message)
    # no temporary file is left behind
    assert [name for name in os.listdir(path.parent) if name.startswith(".tmp-")] == []


def test_publish_never_overwrites(tmp_path):
    root = ready_root(tmp_path)
    first = make_message(to=IDENTITY, content="first")
    assert spool.publish(str(root), IDENTITY, first).kind == spool.PUBLISHED
    # the same bytes again: the link is refused and the target is judged identical
    assert spool.publish(str(root), IDENTITY, first).kind == spool.PUBLISHED
    different = dict(first, content="different")
    result = spool.publish(str(root), IDENTITY, different)
    assert result.kind == spool.PUBLISH_UNKNOWN
    path = root / IDENTITY / "messages" / (first["id"] + ".json")
    assert json.loads(path.read_text(encoding="utf-8"))["message"]["content"] == "first"


def test_a_failed_link_without_a_target_is_a_definite_failure(tmp_path, monkeypatch):
    root = ready_root(tmp_path)
    message = make_message(to=IDENTITY)

    def deny(source, target):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(spool.os, "link", deny)
    result = spool.publish(str(root), IDENTITY, message)
    assert result.kind == spool.PUBLISH_FAILED
    assert not (root / IDENTITY / "messages" / (message["id"] + ".json")).exists()


def test_a_fsync_failure_after_the_link_is_only_a_warning(tmp_path, monkeypatch):
    root = ready_root(tmp_path)
    message = make_message(to=IDENTITY)
    real = spool._fsync_dir

    def boom(directory):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(spool, "_fsync_dir", boom)
    result = spool.publish(str(root), IDENTITY, message)
    assert result.kind == spool.PUBLISHED
    assert any("持久性未確認" in warning for warning in result.warnings)
    assert (root / IDENTITY / "messages" / (message["id"] + ".json")).exists()
    monkeypatch.setattr(spool, "_fsync_dir", real)


def test_publish_refuses_an_unusable_messages_directory(tmp_path):
    root = ready_root(tmp_path)
    (root / IDENTITY / "messages").chmod(0o755)
    with pytest.raises(spool.SpoolError):
        spool.publish(str(root), IDENTITY, make_message(to=IDENTITY))


# --- the read state -------------------------------------------------------------------


def test_the_read_state_round_trips(tmp_path):
    reader = spool.Reader(str(ready_root(tmp_path)), IDENTITY)
    assert reader.load_state() == {}
    reader.save_state({"01FAKEMSG0000000000000000A": "2026-12-01T10:00:00+00:00"})
    assert reader.load_state() == {"01FAKEMSG0000000000000000A": "2026-12-01T10:00:00+00:00"}
    path = Path(reader.base) / "read.json"
    assert stat.S_IMODE(os.lstat(path).st_mode) == 0o600


@pytest.mark.parametrize("body", [
    "not json",
    '{"version": 2, "read": {}}',
    '{"version": 1, "read": []}',
    '{"version": 1, "read": {"a": 1}}',
    '[]',
])
def test_a_bad_read_state_stops_local_reading(tmp_path, body):
    reader = spool.Reader(str(ready_root(tmp_path)), IDENTITY)
    path = Path(reader.base) / "read.json"
    path.write_text(body, encoding="utf-8")
    path.chmod(0o600)
    with pytest.raises(spool.SpoolError):
        reader.load_state()


def test_a_loose_read_state_is_refused(tmp_path):
    reader = spool.Reader(str(ready_root(tmp_path)), IDENTITY)
    reader.save_state({})
    (Path(reader.base) / "read.json").chmod(0o644)
    with pytest.raises(spool.SpoolError):
        reader.load_state()


# --- scanning -------------------------------------------------------------------------


def test_scan_skips_delivered_and_orders_by_at_then_id(tmp_path):
    root = ready_root(tmp_path)
    first = make_message(to=IDENTITY, message_id="01AAAAAAAAAAAAAAAAAAAAAAAA",
                         at="2026-12-01T10:00:00.500000+00:00")
    second = make_message(to=IDENTITY, message_id="01BBBBBBBBBBBBBBBBBBBBBBBB",
                          at="2026-12-01T10:00:00.250000+00:00")
    third = make_message(to=IDENTITY, message_id="01CCCCCCCCCCCCCCCCCCCCCCCC",
                         at="2026-12-02T00:00:00+00:00")
    for message in (third, first, second):
        put_local(root, IDENTITY, message)
    reader = spool.Reader(str(root), IDENTITY)
    messages, bad = reader.scan({first["id"]: "2026-12-01T10:01:00+00:00"})
    assert bad == []
    assert [message["id"] for message in messages] == [second["id"], third["id"]]


def test_scan_reports_bad_files_and_keeps_them(tmp_path):
    root = ready_root(tmp_path)
    good = make_message(to=IDENTITY)
    put_local(root, IDENTITY, good)
    broken = root / IDENTITY / "messages" / "01ZZZZZZZZZZZZZZZZZZZZZZZZ.json"
    broken.write_text("{not json", encoding="utf-8")
    broken.chmod(0o600)
    wrong_to = make_message(to="demo-pm-t2")
    put_local(root, IDENTITY, wrong_to)
    loose = put_local(root, IDENTITY, make_message(to=IDENTITY))
    loose.chmod(0o644)
    (root / IDENTITY / "messages" / "note.txt").write_text("x", encoding="utf-8")
    reader = spool.Reader(str(root), IDENTITY)
    messages, bad = reader.scan({})
    assert [message["id"] for message in messages] == [good["id"]]
    assert sorted(bad) == sorted(["01ZZZZZZZZZZZZZZZZZZZZZZZZ.json", wrong_to["id"] + ".json",
                                  loose.name, "note.txt"])
    assert broken.exists() and loose.exists() and (root / IDENTITY / "messages" / "note.txt").exists()


def test_scan_ignores_a_temporary_file(tmp_path):
    root = ready_root(tmp_path)
    (root / IDENTITY / "messages" / ".tmp-abc").write_text("x", encoding="utf-8")
    messages, bad = spool.Reader(str(root), IDENTITY).scan({})
    assert messages == [] and bad == []


# --- marking and cleanup --------------------------------------------------------------


def test_mark_delivered_keeps_the_first_stamp(tmp_path):
    reader = spool.Reader(str(ready_root(tmp_path)), IDENTITY)
    state = reader.mark_delivered({}, ["01FAKEMSG0000000000000000A"], now="2026-12-01T10:00:00+00:00")
    state = reader.mark_delivered(state, ["01FAKEMSG0000000000000000A"], now="2026-12-02T10:00:00+00:00")
    assert state == {"01FAKEMSG0000000000000000A": "2026-12-01T10:00:00+00:00"}


def test_cleanup_deletes_delivered_bodies_after_seven_days_only(tmp_path):
    root = ready_root(tmp_path)
    old = make_message(to=IDENTITY)
    fresh = make_message(to=IDENTITY)
    unread = make_message(to=IDENTITY)
    put_local(root, IDENTITY, old)
    put_local(root, IDENTITY, fresh)
    put_local(root, IDENTITY, unread)
    reader = spool.Reader(str(root), IDENTITY)
    now = datetime(2026, 12, 10, tzinfo=timezone.utc)
    state = {
        old["id"]: (now - timedelta(days=7)).isoformat(),
        fresh["id"]: (now - timedelta(days=6, hours=23)).isoformat(),
        "01BADTIMESTAMP0000000000000": "not a time",
    }
    warnings = reader.cleanup(state, now=now)
    assert warnings == []
    messages_dir = root / IDENTITY / "messages"
    assert not (messages_dir / (old["id"] + ".json")).exists()
    assert (messages_dir / (fresh["id"] + ".json")).exists()
    assert (messages_dir / (unread["id"] + ".json")).exists()
    # the tombstone is still in the read state
    assert old["id"] in state


def test_cleanup_reports_a_failure_and_keeps_going(tmp_path):
    root = ready_root(tmp_path)
    blocked = make_message(to=IDENTITY)
    messages_dir = root / IDENTITY / "messages"
    (messages_dir / (blocked["id"] + ".json")).mkdir()  # a directory, so unlink fails
    reader = spool.Reader(str(root), IDENTITY)
    now = datetime(2026, 12, 10, tzinfo=timezone.utc)
    warnings = reader.cleanup({blocked["id"]: (now - timedelta(days=8)).isoformat()}, now=now)
    assert len(warnings) == 1 and "清理" in warnings[0]
    assert (messages_dir / (blocked["id"] + ".json")).exists()


# --- the lock -------------------------------------------------------------------------


def test_the_lock_is_exclusive_and_never_blocks_a_non_blocking_reader(tmp_path):
    root = ready_root(tmp_path)
    reader = spool.Reader(str(root), IDENTITY)
    first = reader.open_lock(blocking=True)
    first.__enter__()
    try:
        with pytest.raises(spool.LockBusy):
            reader.open_lock(blocking=False).__enter__()
        other = spool.Reader(str(root), IDENTITY)
        with pytest.raises(spool.LockBusy):
            other.open_lock(blocking=False).__enter__()
    finally:
        first.__exit__(None, None, None)
    with reader.open_lock(blocking=False):
        pass


def test_the_lock_file_keeps_its_inode(tmp_path):
    root = ready_root(tmp_path)
    reader = spool.Reader(str(root), IDENTITY)
    with reader.open_lock(blocking=True):
        pass
    inode = os.lstat(Path(reader.base) / "read.lock").st_ino
    with reader.open_lock(blocking=True):
        pass
    assert os.lstat(Path(reader.base) / "read.lock").st_ino == inode


def test_a_symlinked_lock_is_refused(tmp_path):
    root = ready_root(tmp_path)
    reader = spool.Reader(str(root), IDENTITY)
    target = Path(reader.base) / "read.lock"
    os.symlink(tmp_path / "elsewhere", target)
    with pytest.raises(spool.SpoolError):
        reader.open_lock(blocking=True).__enter__()


@pytest.mark.parametrize("mode", [0o644, 0o666])
def test_an_existing_lock_with_a_loose_mode_is_refused(tmp_path, mode):
    """Medium 2 (J-653-22): an existing read.lock must be 0600, like a fresh one."""
    root = ready_root(tmp_path)
    reader = spool.Reader(str(root), IDENTITY)
    lock = Path(reader.base) / "read.lock"
    lock.write_text("", encoding="utf-8")
    lock.chmod(mode)
    with pytest.raises(spool.SpoolError, match="0600"):
        reader.open_lock(blocking=True).__enter__()
