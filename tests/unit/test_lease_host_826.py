"""#826 PR-H: `AGORA_LEASE_HOST` (C-H1), the uploader lock's `owner/2 <owner> <host>` (C-H2) and the
capabilities fields (C-H3). Fake Drive, no real uploader: the lock tests hold `upload.lock` themselves."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import ast
import json
import os
import re
import socket

import pytest

from agora import background, cache, cli, fingerprint, lease, publish, store
from test_lease_exit_695 import NOW, OTHER, ME, _new, _write_lease, machine, world  # noqa: F401
from test_lease_owner_728 import A, B, _hold, _rec, bg  # noqa: F401
from test_cli import env  # noqa: F401
from test_lease_publish_695 import _edit, _lease_on, _publish

NODE = "pool-node-x"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("AGORA_LEASE_HOST", raising=False)
    publish.REFUSED.clear()
    publish.OWNER_MISMATCH.clear()
    yield
    publish.OWNER_MISMATCH.clear()


# ---- C-H1: the host --------------------------------------------------------------------------


def test_c_h1_host_id_rules(monkeypatch):
    assert lease.host_id() == socket.gethostname()                      # unset
    monkeypatch.setenv("AGORA_LEASE_HOST", "")
    assert lease.host_id() == socket.gethostname()                      # empty is unset
    monkeypatch.setenv("AGORA_LEASE_HOST", NODE)
    assert lease.host_id() == NODE
    for bad in ("a b", "a\tb", "a\nb", "a\x7fb"):
        monkeypatch.setenv("AGORA_LEASE_HOST", bad)
        with pytest.raises(ValueError):                                 # no silent fallback to hostname
            lease.host_id()


def test_c_h1_acquire_writes_the_env_host(world, tmp_path, monkeypatch, capsys):
    paths = machine(tmp_path, "m1", monkeypatch)
    ulid = _new(paths)
    monkeypatch.setenv("AGORA_LEASE_HOST", NODE)
    assert cli.main(["lease", "acquire", "--session", ulid, "--json"]) == 0
    capsys.readouterr()
    assert _lease_on(world, ulid)["host"] == NODE
    # the same (owner, host) acquires again; hostname alone is another host (P6b) -> occupied
    assert cli.main(["lease", "acquire", "--session", ulid, "--json"]) == 0
    monkeypatch.delenv("AGORA_LEASE_HOST")
    assert cli.main(["lease", "acquire", "--session", ulid, "--json"]) == 7


def test_c_h1_publish_recognises_a_lease_written_with_the_env_host(world, tmp_path, monkeypatch):
    """P6b turned round: owner ME, host NODE is ours once `AGORA_LEASE_HOST` says so, and only then."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _write_lease(world, ulid, ME, NOW + 300)
    lease_file = world / "agora" / "sessions" / ulid / "lease.json"
    data = json.loads(lease_file.read_text())
    data["host"] = NODE
    lease_file.write_text(json.dumps(data))
    _edit(a, ulid, "沒設 host")
    left, refusals, _ = _publish(a)
    assert left == [ulid] and refusals == {ulid: "occupied"}
    monkeypatch.setenv("AGORA_LEASE_HOST", NODE)
    left, refusals, said = _publish(a)
    assert left == [] and refusals == {}, said


def test_c_h1_invalid_host_is_exit_2_for_acquire_and_unverified_for_publish(world, tmp_path, monkeypatch, capsys):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    _write_lease(world, ulid, OTHER, NOW + 300)
    monkeypatch.setenv("AGORA_LEASE_HOST", "has space")
    capsys.readouterr()
    assert cli.main(["lease", "acquire", "--session", ulid, "--json"]) == 2
    capsys.readouterr()
    _edit(a, ulid, "壞的 host")
    left, refusals, _ = _publish(a)
    assert left == [ulid] and refusals == {ulid: "unverified"}          # exit 8, never a fallback pass
    assert cli._lease_exit([f"agora:{ulid}"]) == 8
    capsys.readouterr()


def test_c_h1_host_id_is_the_only_reader(monkeypatch):
    """`lease.host_id()` is the one place that reads `AGORA_LEASE_HOST` and `socket.gethostname()` for leases."""
    root = _p.Path(__file__).resolve().parents[2] / "src" / "agora"
    readers = {p.name for p in root.glob("*.py") if lease.HOST_ENV in p.read_text(encoding="utf-8")
               and "os.environ" in p.read_text(encoding="utf-8")}
    text = (root / "lease.py").read_text(encoding="utf-8")
    assert readers == {"lease.py"}
    assert len(re.findall(r"os\.environ\.get\(HOST_ENV\)", text)) == 1
    tree = ast.parse(text)
    callers = {fn.name for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef)
               for c in ast.walk(fn) if isinstance(c, ast.Call) and ast.unparse(c.func) == "socket.gethostname"}
    assert callers == {"host_id"}
    who = next(fn for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef) and fn.name == "_who")
    assert "host_id()" in ast.unparse(who)


# ---- C-H2: the uploader's lock line ----------------------------------------------------------


def test_c_h2_uploader_records_owner_and_host(env, monkeypatch):
    paths = store.Paths.from_env()
    monkeypatch.setenv("AGORA_LEASE_OWNER", A)
    monkeypatch.setenv("AGORA_LEASE_HOST", NODE)
    seen = []
    monkeypatch.setattr(background, "_waiting", lambda p: set())
    monkeypatch.setattr(store, "restore_done", lambda p: seen.append((paths.state / "upload.lock").read_text()))
    background.run(paths)
    assert seen == [f"agora-uploader-owner/2 {A} {NODE}\n"]
    assert (paths.state / "upload.lock").read_text() == ""


@pytest.mark.parametrize("theirs,mine,expect", [
    ((A, "host-1"), (A, "host-1"), background.STARTED),            # same owner and host
    ((A, "host-1"), (B, "host-1"), background.OWNER_MISMATCH),     # owner differs
    ((A, "host-1"), (A, "host-2"), background.OWNER_MISMATCH),     # host differs
])
def test_c_h2_owner_or_host_difference_is_a_mismatch(env, bg, monkeypatch, theirs, mine, expect):
    paths = store.Paths.from_env()
    monkeypatch.setenv("AGORA_LEASE_OWNER", mine[0])
    monkeypatch.setenv("AGORA_LEASE_HOST", mine[1])
    lock = _hold(paths, _rec(*theirs))
    try:
        assert background.start(paths) == expect
    finally:
        lock.close()


@pytest.mark.parametrize("content,mine_owner,expect", [
    (f"agora-uploader-owner/1 {A}\n", A, background.STARTED),              # /1: owner only, host not compared
    (f"agora-uploader-owner/1 {A}\n", B, background.OWNER_MISMATCH),       # /1: owner still compared
    (f"agora-uploader-owner/2 {A}\n", B, background.STARTED),              # /2 without a host: unreadable
    (f"agora-uploader-owner/2 {A} h extra\n", B, background.STARTED),
])
def test_c_h2_old_and_malformed_lines(env, bg, monkeypatch, content, mine_owner, expect):
    paths = store.Paths.from_env()
    monkeypatch.setenv("AGORA_LEASE_OWNER", mine_owner)
    monkeypatch.setenv("AGORA_LEASE_HOST", "host-not-in-the-old-line")
    lock = _hold(paths, content.encode())
    try:
        assert background.start(paths) == expect
    finally:
        lock.close()


def test_c_h2_uploader_identity_reads_both_formats(env, monkeypatch):
    paths = store.Paths.from_env()
    lock = _hold(paths, _rec(A, "h1"))
    try:
        assert background.uploader_identity(paths) == (A, "h1") and background.uploader_owner(paths) == A
        os.ftruncate(lock.fileno(), 0)
        os.lseek(lock.fileno(), 0, 0)
        os.write(lock.fileno(), f"agora-uploader-owner/1 {A}\n".encode())
        assert background.uploader_identity(paths) == (A, None) and background.uploader_owner(paths) == A
    finally:
        lock.close()


# ---- C-H3: capabilities ----------------------------------------------------------------------


def test_c_h3_capabilities_fields(capsys):
    assert cli.main(["capabilities", "--json"]) == 0
    caps = json.loads(capsys.readouterr().out)["capabilities"]
    assert caps["lease_host_env"] is True
    assert caps["lease_host_env_name"] == "AGORA_LEASE_HOST" == lease.HOST_ENV
    assert caps["lease_owner_env"] is True and caps["lease_owner_env_name"] == "AGORA_LEASE_OWNER"
    assert type(caps["version"]) is int and caps["version"] >= 13
    assert fingerprint.capabilities_payload()["capabilities"]["lease_host_env"] is True


_PIN = re.compile(r"""(?:\[['"]version['"]\]|\.get\(\s*['"]version['"]\s*(?:,[^)]*)?\))\s*==\s*\d""")
_TAKE = re.compile(r"""(\w+)\s*=\s*[^=\n]*(?:\[['"]version['"]\]|\.get\(\s*['"]version['"])""")


def _pinned_version_lines(text: str) -> list[tuple[int, str]]:
    """Lines that assert the capabilities version `== <n>`: directly (`["version"] == 12`,
    `.get("version") == 12`), or through a variable the version was first read into (`v = …["version"]`)."""
    lines = text.splitlines()
    names = {m.group(1) for line in lines for m in [_TAKE.search(line)] if m}
    by_name = [re.compile(rf"\b{re.escape(n)}\s*==\s*\d") for n in names]
    return [(n, line) for n, line in enumerate(lines, 1)
            if _PIN.search(line) or any(r.search(line) for r in by_name)]


def test_c_h3_no_test_pins_the_capabilities_version():
    """C-13 / N-4: two PRs bump the version in either order, so no test may assert `["version"] == <n>`."""
    tests = _p.Path(__file__).resolve().parents[1]
    bad = [f"{p.relative_to(tests)}:{n}: {line.strip()}"
           for p in sorted(tests.rglob("*.py")) if p.name != "test_lease_host_826.py"
           for text in [p.read_text(encoding="utf-8")] if "capabilities" in text
           for n, line in _pinned_version_lines(text)]
    assert bad == []


@pytest.mark.parametrize("source", [
    'assert caps["version"] == 12',
    "assert fingerprint.capabilities_payload()['capabilities']['version'] == 12",
    'assert caps.get("version") == 12',
    'assert caps.get("version", 0) == 12',
    'v = caps["version"]\nassert v == 12',
    'v = payload.get("version")\nassert v == 13',
])
def test_c_h3_guard_catches_the_pinned_shapes(source):
    assert _pinned_version_lines(source)


@pytest.mark.parametrize("source", [
    'assert caps["version"] >= 12',
    'assert caps.get("version") >= 12',
    'v = caps["version"]\nassert v >= 12',
    'assert data["version"] == data2["version"]',
])
def test_c_h3_guard_lets_the_loose_shapes_through(source):
    assert not _pinned_version_lines(source)


# ---- #826 review low-1: the owner-equal, host-different mismatch says the hosts ---------------


def test_c_h2_same_owner_other_host_line_names_both_hosts(env, monkeypatch, capsys):
    from test_cli import _import
    from test_lease_owner_728 import _stub_popen
    paths = store.Paths.from_env()
    monkeypatch.delenv("AGORA_UPLOAD", raising=False)
    _stub_popen(monkeypatch, lambda *a, **kw: None)
    monkeypatch.setenv("AGORA_LEASE_OWNER", A)
    monkeypatch.setenv("AGORA_LEASE_HOST", "host-me")
    lock = _hold(paths, _rec(A, "host-up"))
    try:
        code, out, err = _import(capsys)
    finally:
        lock.close()
    lines = err.splitlines()
    i = lines.index(f"agora-uploader-owner {out}")                      # marker and JSON as before
    assert json.loads(lines[i + 1]) == {"id": out, "code": "owner-mismatch"}
    assert code == 7
    assert f"[agora] 背景 uploader 以 owner {A} 運作，本行程是 {A}（host 不同：uploader 是 host-up，本行程是 host-me）" in lines


def test_c_h2_different_owner_line_has_no_host_note(env, monkeypatch, capsys):
    from test_cli import _import
    from test_lease_owner_728 import _stub_popen
    paths = store.Paths.from_env()
    monkeypatch.delenv("AGORA_UPLOAD", raising=False)
    _stub_popen(monkeypatch, lambda *a, **kw: None)
    monkeypatch.setenv("AGORA_LEASE_OWNER", B)
    monkeypatch.setenv("AGORA_LEASE_HOST", "host-me")
    lock = _hold(paths, _rec(A, "host-up"))
    try:
        code, out, err = _import(capsys)
    finally:
        lock.close()
    assert code == 7
    assert f"[agora] 背景 uploader 以 owner {A} 運作，本行程是 {B}" in err.splitlines()
