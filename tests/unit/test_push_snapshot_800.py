import _guard

# #800 PR-1 / C-800-14 of `docs/design-notes/800-push-stale-mirror.md`: a mirror push of a
# session with no raw (`_push_session_md_only`) sends the one read of session.md that `push_mirror`
# made - a copy of those bytes in `<state>/pushbatch-<pid>/` - not the mirror file read again.
# This is a concurrency fix, not a stale-mirror guard (that is PR-2): a mirror replaced between
# the read and the upload no longer changes what goes up.
#
# Only the fake rclone is used, every machine is its own temp directory, and nothing here
# depends on the wall clock: the "other process" is a hook at a fixed point of the push.

import json
import os
import shutil
import sys
from collections import Counter
from pathlib import Path

import pytest

from agora import cache, header as h, lease, publish, store

FAKE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"
VERBS = ("lsjson", "copyto", "copy", "deletefile", "delete", "purge", "mkdir", "move", "about")
OTHER = "other-owner-w2-1"


@pytest.fixture
def world(tmp_path, monkeypatch):
    remote = tmp_path / "remote"
    remote.mkdir()
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_LEASE_SETTLE", "0")
    monkeypatch.delenv("FAKE_RCLONE_FAIL", raising=False)
    monkeypatch.delenv("FAKE_RCLONE_OMIT", raising=False)
    return remote


@pytest.fixture
def paths(tmp_path, monkeypatch, world):
    root = tmp_path / "a"
    for sub in ("config", "cache", "state"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AGORA_CONFIG", str(root / "config"))
    monkeypatch.setenv("AGORA_CACHE_DIR", str(root / "cache"))
    monkeypatch.setenv("AGORA_STATE_DIR", str(root / "state"))
    monkeypatch.setenv("ANGAREION_IDENTITY", "impl-owner-w1-1")
    return store.Paths.from_env()


def _header(ulid: str, title: str) -> dict:
    return {
        "type": "Session", "title": title, "tags": [], "id": f"agora:{ulid}", "refs": [],
        "case": None,
        "agora": {
            "header": 2, "created_at": "2026-10-02T00:00:00Z",
            "updated_at": "2026-10-02T00:00:00Z", "relation": "import", "parents": [],
            "source": {"agent": "opencode", "session_id": "ses_x",
                       "created_at": "2026-10-01T00:00:00Z"},
        },
    }


def _new_mirrored(paths: store.Paths, title: str, raw: bytes | None = None) -> str:
    """A session on Drive and in the mirror, nothing left in the outbox. `raw=None`: no raw."""
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, title), f"## user\n{title}\n", raw)
    store.remember(paths, folder)
    assert store.upload_batch(store.Drive(paths), paths) == []
    return ulid


def _mirror(paths: store.Paths, ulid: str) -> Path:
    return paths.mirror / ulid / "session.md"


def _cloud(world: Path, ulid: str) -> Path:
    return world / "agora" / "sessions" / ulid / "session.md"


def _replace_mirror(paths: store.Paths, ulid: str, data: bytes) -> None:
    """What another process does: the mirror's session.md becomes `data`, by rename."""
    tmp = _mirror(paths, ulid).with_name("session.md.other")
    tmp.write_bytes(data)
    os.replace(tmp, _mirror(paths, ulid))


def _edit(paths: store.Paths, ulid: str, text: str) -> tuple[bytes, bytes]:
    """The mirror gets a local edit (V1). Returns (V1, V2): V2 is what the "other process" writes."""
    v0 = _mirror(paths, ulid).read_bytes()
    v1 = v0 + f"\n{text}\n".encode()
    v2 = v0 + "\n別的行程換的\n".encode()
    _mirror(paths, ulid).write_bytes(v1)
    return v1, v2


def _calls(tmp_path: Path) -> list[list[str]]:
    log = tmp_path / "calls.log"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def _verbs(tmp_path: Path, since: int) -> dict[str, int]:
    out = Counter()
    for c in _calls(tmp_path)[since:]:
        out[next((v for v in VERBS if v in c), "?")] += 1
    return dict(out)


def _uploads_of(tmp_path: Path, since: int, ulid: str) -> list[list[str]]:
    return [c for c in _calls(tmp_path)[since:]
            if "copyto" in c and c[-1] == f"gdrive:sessions/{ulid}/session.md"]


def _writes(tmp_path: Path, since: int) -> list[list[str]]:
    """Every call that sends something to Drive (a `copy`/`copyto` whose target is `gdrive:`)."""
    return [c for c in _calls(tmp_path)[since:]
            if ("copy" in c or "copyto" in c) and c[-1].startswith("gdrive:")]


def _once(fn):
    """A hook that runs `fn` at the first call only."""
    done = []

    def run():
        if not done:
            done.append(1)
            fn()
    return run


def _push(paths: store.Paths, ulid: str) -> None:
    hdr, _ = h.split_document(_mirror(paths, ulid).read_text(encoding="utf-8"))
    store.push_mirror(store.Drive(paths), paths, ulid, hdr)


# ---------------------------------------------------------------------------
# C-800-14 (a)(b)(c): the bytes on Drive are the snapshot, wherever the mirror is replaced
# ---------------------------------------------------------------------------

def test_c800_14_a_mirror_replaced_after_the_read_uploads_the_snapshot(world, paths, tmp_path, monkeypatch):
    """(a) The swap lands right after `push_mirror` read `data` (its raw block is parsed from it)."""
    ulid = _new_mirrored(paths, "a")
    v1, v2 = _edit(paths, ulid, "本機改的 V1")
    swap = _once(lambda: _replace_mirror(paths, ulid, v2))
    real = store._raw_block
    monkeypatch.setattr(store, "_raw_block", lambda data: (lambda r: (swap(), r)[1])(real(data)))

    _push(paths, ulid)

    assert _cloud(world, ulid).read_bytes() == v1, "雲端上的是讀到的快照 V1，不是後來換進 mirror 的 V2"
    assert _mirror(paths, ulid).read_bytes() == v2, "mirror 是別人換的 V2，push 不動它"


def test_c800_14_b_mirror_replaced_after_the_gate_uploads_the_snapshot(world, paths, tmp_path, monkeypatch):
    """(b) The swap lands after `refuse_mirror` has been asked (after the md5 that decided what to send)."""
    ulid = _new_mirrored(paths, "b")
    v1, v2 = _edit(paths, ulid, "本機改的 V1")
    swap = _once(lambda: _replace_mirror(paths, ulid, v2))
    real = publish.refuse_mirror

    def gate(*a, **k):
        out = real(*a, **k)
        swap()
        return out
    monkeypatch.setattr(publish, "refuse_mirror", gate)

    _push(paths, ulid)

    assert _cloud(world, ulid).read_bytes() == v1
    assert _mirror(paths, ulid).read_bytes() == v2


def test_c800_14_c_mirror_replaced_as_the_upload_starts_uploads_the_snapshot(world, paths, tmp_path, monkeypatch):
    """(c) The swap lands at the upload call itself, and what rclone is given is not the mirror file."""
    ulid = _new_mirrored(paths, "c")
    v1, v2 = _edit(paths, ulid, "本機改的 V1")
    swap = _once(lambda: _replace_mirror(paths, ulid, v2))
    real = store.Drive.upload
    sources = []

    def upload(self, local, u, name):
        swap()
        sources.append(Path(local))
        return real(self, local, u, name)
    monkeypatch.setattr(store.Drive, "upload", upload)
    mark = len(_calls(tmp_path))

    _push(paths, ulid)

    assert _cloud(world, ulid).read_bytes() == v1
    assert _mirror(paths, ulid).read_bytes() == v2
    assert [s.parent.name for s in sources] == [f"pushbatch-{os.getpid()}"], sources
    assert len(_uploads_of(tmp_path, mark, ulid)) == 1


def test_c800_14_a_chunks_mirror_replaced_after_the_read_still_uploads_the_snapshot(world, paths, tmp_path, monkeypatch):
    """The chunks branch already works from one read; this keeps it so (no change expected there)."""
    ulid = _new_mirrored(paths, "chunks", raw=b'{"x": 1}')
    v1, v2 = _edit(paths, ulid, "本機改的 V1")
    swap = _once(lambda: _replace_mirror(paths, ulid, v2))
    real = store._raw_block
    monkeypatch.setattr(store, "_raw_block", lambda data: (lambda r: (swap(), r)[1])(real(data)))

    _push(paths, ulid)

    assert _cloud(world, ulid).read_bytes() == v1


# ---------------------------------------------------------------------------
# C-800-14 (d)(e): the batch dir is written, and it is gone however the push ends
# ---------------------------------------------------------------------------

def _batch(paths: store.Paths) -> Path:
    return paths.state / f"pushbatch-{os.getpid()}"


def test_c800_14_d_batch_write_failure_is_a_store_error_with_no_upload(world, paths, tmp_path, monkeypatch, capsys):
    """(d) The batch copy cannot be written: StoreError, not one upload call, nothing left behind."""
    ulid = _new_mirrored(paths, "d")
    v1, _ = _edit(paths, ulid, "本機改的 V1")
    before = _cloud(world, ulid).read_bytes()
    seen = []

    def broken(path, data):
        seen.append(Path(path))
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(store, "_write_file", broken)
    mark = len(_calls(tmp_path))

    with pytest.raises(store.StoreError) as info:
        _push(paths, ulid)
    assert "暫存" in str(info.value) and "不傳" in str(info.value), str(info.value)
    assert seen and seen[0].parent == _batch(paths), seen
    assert _writes(tmp_path, mark) == []
    assert _cloud(world, ulid).read_bytes() == before
    assert not _batch(paths).exists(), "寫失敗也要清乾淨"

    # the same failure through the command layer is one id's "傳不上去", and the run goes on
    assert cache.push(paths, [ulid], {}) == (0, 1)
    assert f"{ulid} 傳不上去：" in capsys.readouterr().err
    assert not _batch(paths).exists()


def test_c800_14_d_stale_batch_dir_of_an_earlier_run_is_replaced(world, paths, tmp_path):
    """A `pushbatch-<pid>` left by a crashed run (same pid, reused) does not leak into this push."""
    ulid = _new_mirrored(paths, "stale")
    v1, _ = _edit(paths, ulid, "本機改的 V1")
    (_batch(paths) / "junk").mkdir(parents=True)
    (_batch(paths) / "junk" / "x").write_text("old")

    _push(paths, ulid)

    assert _cloud(world, ulid).read_bytes() == v1
    assert not _batch(paths).exists()


def test_c800_14_e_interrupt_during_the_upload_cleans_the_batch_dir(world, paths, tmp_path, monkeypatch):
    """(e) Ctrl-C while rclone is running: the batch copy was there at the call, and is gone after."""
    ulid = _new_mirrored(paths, "e1")
    v1, _ = _edit(paths, ulid, "本機改的 V1")
    at_call = []

    def upload(self, local, u, name):
        at_call.append((Path(local).read_bytes(), _batch(paths).is_dir()))
        raise KeyboardInterrupt
    monkeypatch.setattr(store.Drive, "upload", upload)

    with pytest.raises(KeyboardInterrupt):
        _push(paths, ulid)

    assert at_call == [(v1, True)], "上傳當下 batch 目錄在、內容是快照"
    assert not _batch(paths).exists()


def test_c800_14_e_deadline_during_the_upload_cleans_the_batch_dir(world, paths, tmp_path, monkeypatch):
    """(e) The command's deadline runs out inside the upload: DeadlineExceeded goes up, batch dir gone."""
    ulid = _new_mirrored(paths, "e2")
    _edit(paths, ulid, "本機改的 V1")

    def upload(self, local, u, name):
        assert _batch(paths).is_dir()
        raise store.DeadlineExceeded("deadline", op="copy session.md")
    monkeypatch.setattr(store.Drive, "upload", upload)

    with pytest.raises(store.DeadlineExceeded):
        _push(paths, ulid)

    assert not _batch(paths).exists()


# ---------------------------------------------------------------------------
# C-800-14 (f): managed and the `--not-exist-upload` revive are as they were
# ---------------------------------------------------------------------------

def test_c800_14_f_managed_other_holder_is_still_refused_and_nothing_is_staged(world, paths, tmp_path):
    """(f) A lease held by another: refused (`occupied`) before any batch dir or upload."""
    ulid = _new_mirrored(paths, "managed")
    _edit(paths, ulid, "本機改的 V1")
    before = _cloud(world, ulid).read_bytes()
    started = 1_800_000_000
    (world / "agora" / "sessions" / ulid / "lease.json").write_text(json.dumps({
        "version": 1, "session_id": f"agora:{ulid}", "owner_id": OTHER, "host": "other-host",
        "agent": None, "started_at": lease.timestamp(started), "expires_at": lease.timestamp(started + 600),
        "ttl": 600, "lease_epoch": 1}), encoding="utf-8")
    publish.REFUSED.clear()
    mark = len(_calls(tmp_path))

    assert cache.push(paths, [ulid], {}) == (0, 1)

    assert publish.REFUSED == {ulid: "occupied"}
    assert _cloud(world, ulid).read_bytes() == before
    assert _writes(tmp_path, mark) == []
    assert not _batch(paths).exists()


def test_c800_14_f_not_exist_upload_revive_puts_the_mirror_back(world, paths, tmp_path):
    """(f) Drive lost the folder; `--not-exist-upload` revives it with the mirror's bytes."""
    _new_mirrored(paths, "stays")                      # keeps `sessions/` on Drive
    ulid = _new_mirrored(paths, "revive")
    shutil.rmtree(world / "agora" / "sessions" / ulid)
    mirror = _mirror(paths, ulid).read_bytes()
    mark = len(_calls(tmp_path))

    assert cache.push(paths, [ulid], {}, not_exist_upload=True) == (1, 0)

    assert _cloud(world, ulid).read_bytes() == mirror
    assert len(_uploads_of(tmp_path, mark, ulid)) == 1
    assert not _batch(paths).exists()


# ---------------------------------------------------------------------------
# C-800-14 (g): with no race, nothing but the source of the bytes changes
# ---------------------------------------------------------------------------

# Drive calls of the no-raw pushes, measured on this branch's base (dd6a6501, before PR-1) with
# this very file: an edited push is the one look (directed, or the whole listing), one copyto
# and the confirming look.
EDITED_DIRECTED = {"lsjson": 2, "copyto": 1}
EDITED_WHOLE = {"lsjson": 2, "copyto": 1}
SAME_DIRECTED = {"lsjson": 2}


def test_c800_14_g_no_race_edited_push_costs_what_it_cost(world, paths, tmp_path):
    ulid = _new_mirrored(paths, "g1")
    v1, _ = _edit(paths, ulid, "本機改的 V1")
    mark = len(_calls(tmp_path))

    assert cache.push(paths, [ulid], {}) == (1, 0)

    assert _cloud(world, ulid).read_bytes() == v1
    assert _verbs(tmp_path, mark) == EDITED_DIRECTED, _calls(tmp_path)[mark:]
    assert not _batch(paths).exists()


def test_c800_14_g_no_race_edited_push_whole_listing_costs_what_it_cost(world, paths, tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)
    ulid = _new_mirrored(paths, "g2")
    v1, _ = _edit(paths, ulid, "本機改的 V1")
    mark = len(_calls(tmp_path))

    assert cache.push(paths, [ulid], {}) == (1, 0)

    assert _cloud(world, ulid).read_bytes() == v1
    assert any("-R" in c for c in _calls(tmp_path)[mark:]), "走的是整庫列表"
    assert _verbs(tmp_path, mark) == EDITED_WHOLE, _calls(tmp_path)[mark:]


def test_c800_14_g_same_md5_push_still_sends_nothing_and_stages_nothing(world, paths, tmp_path):
    ulid = _new_mirrored(paths, "g3")
    mark = len(_calls(tmp_path))

    assert cache.push(paths, [ulid], {}) == (1, 0)

    assert _verbs(tmp_path, mark) == SAME_DIRECTED, _calls(tmp_path)[mark:]
    assert not _batch(paths).exists()
