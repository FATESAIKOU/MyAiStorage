import _guard  # noqa: F401  (must be first: tests must run under isolated_home)

import pytest

from agora import cache, lease, publish, store


def test_c796_1_gate_rejects_errors_kwarg():
    paths = store.Paths.from_env()
    drive = store.Drive(paths)
    with pytest.raises(TypeError):
        lease.gate(drive, paths, [], errors={})


def test_c796_2_gate_pass_returns_none_refusal(monkeypatch):
    paths = store.Paths.from_env()
    drive = store.Drive(paths)
    monkeypatch.setattr(lease, "_look", lambda d, p, u, l: (False, "a" * 32, False))
    out = lease.gate(drive, paths, [("01" + "0" * 24, None)])
    assert out == {"01" + "0" * 24: (False, "a" * 32, None)}


def test_c796_2_gate_look_error_preserves_instance_and_cause(monkeypatch):
    paths = store.Paths.from_env()
    drive = store.Drive(paths)
    cause = RuntimeError("boom")
    err = lease.LeaseError("unverified")
    err.__cause__ = cause

    def _fail(d, p, u, l):
        raise err

    monkeypatch.setattr(lease, "_look", _fail)
    ulid = "01" + "0" * 24
    out = lease.gate(drive, paths, [(ulid, None)])
    managed, remote, refusal = out[ulid]
    assert managed is True
    assert remote is None
    assert refusal is err
    assert isinstance(refusal, lease.LeaseError)
    assert refusal.code == "unverified"
    assert refusal.__cause__ is cause


def test_c796_2_gate_acquire_all_refusal_returns_lease_error(monkeypatch):
    paths = store.Paths.from_env()
    drive = store.Drive(paths)
    ulid = "01" + "0" * 24
    monkeypatch.setattr(lease, "_look", lambda d, p, u, l: (True, "b" * 32, True))
    monkeypatch.setattr(lease.Leases, "acquire_all", lambda self, ulids: {u: "occupied" for u in ulids})
    out = lease.gate(drive, paths, [(ulid, None)])
    managed, remote, refusal = out[ulid]
    assert managed is True
    assert remote == "b" * 32
    assert isinstance(refusal, lease.LeaseError)
    assert refusal.code == "occupied"


def test_c796_3_refuse_mirror_preserves_offline_error(monkeypatch):
    paths = store.Paths.from_env()
    drive = store.Drive(paths)
    ulid = "01" + "0" * 24
    offline = store.StoreError("network down")
    monkeypatch.setattr(store, "classify", lambda e: "offline" if e is offline else None)
    err = lease.LeaseError("unverified")
    err.__cause__ = offline

    def _fail(d, p, u, l):
        raise err

    monkeypatch.setattr(lease, "_look", _fail)
    with pytest.raises(lease.LeaseError) as info:
        publish.refuse_mirror(drive, paths, ulid, "c" * 32, None)
    assert info.value.code == "unverified"
    assert cache._offline_error(info.value) is offline
