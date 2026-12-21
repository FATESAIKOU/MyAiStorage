import _guard  # noqa: F401

# #880 PR-1: C-880-7 truth table for `publish.version_verdict` and mirror-side spy test.
# Only fake rclone is configured; every test runs in its own isolated temp directory.

import sys
from pathlib import Path

import pytest

from agora import lease, publish, store

FAKE_RCLONE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"
ULID = "01J00000000000000000000880"
X = "a" * 32
R = "b" * 32
Y = "c" * 32


@pytest.fixture
def env(tmp_path, monkeypatch):
    remote = tmp_path / "remote"
    remote.mkdir()
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE_RCLONE} \"$@\"\n", encoding="utf-8")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_LEASE_SETTLE", "0")
    monkeypatch.delenv("FAKE_RCLONE_FAIL", raising=False)
    monkeypatch.delenv("FAKE_RCLONE_OMIT", raising=False)
    publish.REFUSED.clear()
    return store.Paths.from_env()


@pytest.mark.parametrize(
    "local_md5,remote_md5,recorded,expected",
    [
        # (x, x, *) -> None
        (X, X, None, None),
        (X, X, X, None),
        (X, X, Y, None),
        # (x, r, r) -> None
        (X, R, R, None),
        (None, R, R, None),
        # (x, r, y) -> stale-base
        (X, R, Y, "stale-base"),
        (None, R, Y, "stale-base"),
        # (x, r, None) -> stale-base
        (X, R, None, "stale-base"),
        (None, R, None, "stale-base"),
    ],
)
def test_version_verdict_table(local_md5, remote_md5, recorded, expected):
    assert publish.version_verdict(local_md5, remote_md5, recorded) == expected


def test_refuse_mirror_uses_version_verdict(env, monkeypatch):
    paths = env
    drive = store.Drive(paths)
    calls = []
    real = publish.version_verdict

    def spy(local_md5, remote_md5, recorded):
        result = real(local_md5, remote_md5, recorded)
        calls.append((local_md5, remote_md5, recorded, result))
        return result

    monkeypatch.setattr(publish, "version_verdict", spy)

    # 1. Stale base refusal: mirror_md5=X, remote_md5=R, base=("row", Y)
    publish.REFUSED.clear()
    with pytest.raises(lease.LeaseError) as exc:
        publish.refuse_mirror(drive, paths, ULID, X, {"session.md": R}, base=("row", Y))
    assert exc.value.code == "stale-base"
    assert publish.REFUSED[ULID] == "stale-base"
    assert calls == [(X, R, Y, "stale-base")]

    # 2. Matching recorded base passes
    calls.clear()
    publish.REFUSED.clear()
    assert publish.refuse_mirror(drive, paths, ULID, X, {"session.md": R}, base=("row", R)) is None
    assert ULID not in publish.REFUSED
    assert calls == [(X, R, R, None)]

    # 3. 1-tuple ("norow",) passes recorded=None without indexing base[1]
    calls.clear()
    publish.REFUSED.clear()
    with pytest.raises(lease.LeaseError) as exc:
        publish.refuse_mirror(drive, paths, ULID, X, {"session.md": R}, base=("norow",))
    assert exc.value.code == "stale-base"
    assert calls == [(X, R, None, "stale-base")]

    # 4. Same md5 passes even when index read failed (version_verdict runs before error check)
    calls.clear()
    publish.REFUSED.clear()
    err = OSError("corrupt index")
    assert publish.refuse_mirror(drive, paths, ULID, R, {"session.md": R}, base=("error", err)) is None
    assert ULID not in publish.REFUSED
    assert calls == [(R, R, None, None)]

    # 5. Different md5 with index read error still raises unverified
    calls.clear()
    publish.REFUSED.clear()
    with pytest.raises(lease.LeaseError) as exc:
        publish.refuse_mirror(drive, paths, ULID, X, {"session.md": R}, base=("error", err))
    assert exc.value.code == "unverified"
    assert publish.REFUSED[ULID] == "unverified"
    assert calls == [(X, R, None, "stale-base")]
