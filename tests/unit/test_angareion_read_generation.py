# #701 C-R18 (P4, option 1): the credential generation that keys the read validators is
# the first 16 hex of the token file *content's* sha256 - not a stamp of its stat. A
# re-issued/redeployed token with the same content keeps the validators (the next quiet
# read stays 304); a genuinely different token drops them and the read reseeds. Fake
# transport and a fake token file only: no network, no real credential, nothing printed.
#
# 設計：docs/design-notes/701-github-api-usage.md §8.5.3（C-R18 選項 1）與 §8.5.8 的 R18。

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (isolation: these tests write state files)

import hashlib
import json
import os
from pathlib import Path

import pytest

# These pre-window contracts exercise the documented from-start mode.
@pytest.fixture(autouse=True)
def _from_start(monkeypatch):
    monkeypatch.setenv("ANGAREION_FIRST_READ_WINDOW_HOURS", "0")


from _angareion_fakes import StaticResolver, entity
from angareion.backend import Cursor, Target
from angareion.cli import main
from angareion.config import Config
from angareion.state import CursorStore, channel_cursor_key, read_validator_file_path

ME = "mylinuxpool-impl-w1-1"
GENERAL = entity(channel="general", issue=10)
COMMENTS_SINCE = "https://api.github.com/repos/owner/repo/issues/10/comments?per_page=100&since=2026-10-10T11%3A59%3A00Z"
CURSOR = Cursor(position="100", at="2026-10-10T12:00:00Z", seen=["100"])


def _fake_token(tag: str) -> str:
    """A fake credential that matches no scanner pattern: assembled at run time, never a literal."""
    return "-".join(("fake", "token", tag, "0123456789abcdef"))


OLD_TOKEN = _fake_token("old")
NEW_TOKEN = _fake_token("new")


def _write_token(path: Path, text: str, *, mtime_ns: int) -> None:
    """Replace the token file with `text` at an explicit mtime (0600, as `load_token` demands)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    os.utime(path, ns=(mtime_ns, mtime_ns))


def _config(tmp_path, token_file: Path) -> Config:
    return Config(
        identity=ME,
        config_dir=tmp_path / "checkout",
        registry_repo="owner/repo",
        registry_issue=1,
        token_file=token_file,
        state_dir=tmp_path / "angareion-state",
    )


# -- C-R18: the generation value ---------------------------------------------------


def test_r18_the_generation_is_the_first_16_hex_of_the_token_contents_sha256(tmp_path):
    from angareion.cli import _token_generation

    token_file = tmp_path / "token"
    _write_token(token_file, OLD_TOKEN, mtime_ns=1_700_000_000_000_000_000)
    generation = _token_generation(_config(tmp_path, token_file))

    assert generation == hashlib.sha256(OLD_TOKEN.encode("utf-8")).hexdigest()[:16]
    assert len(generation) == 16
    assert all(character in "0123456789abcdef" for character in generation)
    # The token itself never leaves the function: only its digest is returned.
    assert OLD_TOKEN not in generation


def test_r18_rewriting_the_same_token_keeps_the_generation(tmp_path):
    from angareion.cli import _token_generation

    token_file = tmp_path / "token"
    _write_token(token_file, OLD_TOKEN, mtime_ns=1_700_000_000_000_000_000)
    config = _config(tmp_path, token_file)
    before = _token_generation(config)
    before_stat = token_file.stat()

    # A re-issue that did not change the credential, a redeploy, or a `touch`: every
    # stat field the old key used moves, the content does not.
    os.unlink(token_file)
    _write_token(token_file, OLD_TOKEN, mtime_ns=1_700_000_600_000_000_000)
    after_stat = token_file.stat()
    assert (after_stat.st_mtime_ns, after_stat.st_ino) != (before_stat.st_mtime_ns, before_stat.st_ino)

    assert _token_generation(config) == before


def test_r18_a_different_token_changes_the_generation(tmp_path):
    from angareion.cli import _token_generation

    token_file = tmp_path / "token"
    _write_token(token_file, OLD_TOKEN, mtime_ns=1_700_000_000_000_000_000)
    config = _config(tmp_path, token_file)
    before = _token_generation(config)

    _write_token(token_file, NEW_TOKEN, mtime_ns=1_700_000_000_000_000_000)  # same stat, new content

    assert _token_generation(config) != before


def test_r18_an_unreadable_token_file_uses_no_validators(tmp_path):
    from angareion.cli import _token_generation

    missing = tmp_path / "never-written"
    assert _token_generation(_config(tmp_path, missing)) is None

    # A directory is not readable as a token either: still None, never a guess (C-R1).
    directory = tmp_path / "token-dir"
    directory.mkdir()
    assert _token_generation(_config(tmp_path, directory)) is None

    # And a read with that generation sends no validator and seeds none (C-R1).
    state = tmp_path / "state"
    transport = Transport()
    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)
    _run_read(_app_builder(transport, state, None))
    assert transport.statuses == [200]
    assert transport.sent_inm() is None
    assert _stored_keys(state) == []


# -- C-R18: what the generation does to a read -------------------------------------


class Transport:
    """A URL -> response fake: an `If-None-Match` equal to the served ETag gets 304, as GitHub does."""

    def __init__(self) -> None:
        self.served_etag = 'W/"v1"'
        self.requests: list[dict] = []
        self.statuses: list[int] = []

    def request(self, method, url, headers=None, body=None, timeout=None):
        from angareion.github import HttpResponse

        self.requests.append({"method": method, "url": url, "headers": dict(headers or {})})
        if (headers or {}).get("If-None-Match") == self.served_etag:
            self.statuses.append(304)
            return HttpResponse(304, {"etag": self.served_etag}, b"")
        self.statuses.append(200)
        return HttpResponse(200, {"etag": self.served_etag}, json.dumps([]).encode("utf-8"))

    def sent_inm(self, index: int = -1) -> str | None:
        return self.requests[index]["headers"].get("If-None-Match")


def _run_read(app_builder):
    """One read of `#general` through a freshly built backend (what a new process does)."""
    app = app_builder()
    batch = app.read(Target(channel="general"))
    batch.commit()
    return batch


def _stored_keys(state, identity: str = ME) -> list[str]:
    path = read_validator_file_path(state, identity)
    if not path.is_file():
        return []
    return list(json.loads(path.read_text(encoding="utf-8")).get("targets", {}))


def _assert_token_absent(raw: str, token: str) -> None:
    """No part of the token reaches a state file: only its digest may (C-R18: 不存 token)."""
    assert token not in raw
    for start in range(len(token) - 7):
        assert token[start:start + 8] not in raw, "a fragment of the token reached the validator file"


def _app_builder(transport: Transport, state, generation: str | None):
    from angareion.client import Angareion
    from angareion.github import GitHubIssuesBackend
    from angareion.state import ReadValidatorCache

    def build():
        resolver = StaticResolver([GENERAL])
        cache = ReadValidatorCache(path=read_validator_file_path(state, ME))
        backend = GitHubIssuesBackend(
            resolver,
            token="fake_token",
            transport=transport,
            read_validators=cache,
            read_generation=generation,
        )
        return Angareion(backend, CursorStore(state, ME), resolver, ME, read_validators=cache)

    return build


def test_r18_a_quiet_read_is_still_304_when_the_same_token_is_written_again(tmp_path):
    from angareion.cli import _token_generation

    token_file = tmp_path / "token"
    config = _config(tmp_path, token_file)
    state = config.state_dir
    transport = Transport()
    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)

    _write_token(token_file, OLD_TOKEN, mtime_ns=1_700_000_000_000_000_000)
    _run_read(_app_builder(transport, state, _token_generation(config)))
    assert transport.statuses == [200]
    assert _stored_keys(state), "the first quiet read must confirm a validator"

    # The same token, written again with a different mtime and inode.
    os.unlink(token_file)
    _write_token(token_file, OLD_TOKEN, mtime_ns=1_700_000_600_000_000_000)
    _run_read(_app_builder(transport, state, _token_generation(config)))

    assert transport.statuses == [200, 304]
    assert transport.sent_inm() == 'W/"v1"'
    # The token never reaches the validator file: only its digest (inside the key) does.
    _assert_token_absent(read_validator_file_path(state, ME).read_text(encoding="utf-8"), OLD_TOKEN)


def test_r18_a_new_token_drops_the_validators_and_the_read_reseeds(tmp_path):
    from angareion.cli import _token_generation

    token_file = tmp_path / "token"
    config = _config(tmp_path, token_file)
    state = config.state_dir
    transport = Transport()
    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)

    _write_token(token_file, OLD_TOKEN, mtime_ns=1_700_000_000_000_000_000)
    before = _token_generation(config)
    _run_read(_app_builder(transport, state, before))
    keys_before = _stored_keys(state)

    # A genuinely new token with the very same stat (size, inode, mtime).
    _write_token(token_file, NEW_TOKEN, mtime_ns=1_700_000_000_000_000_000)
    after = _token_generation(config)
    assert after != before
    _run_read(_app_builder(transport, state, after))

    # Unconditional (no If-None-Match), because the old key's validator no longer matches.
    assert transport.statuses == [200, 200]
    assert transport.sent_inm() is None
    keys_after = _stored_keys(state)
    assert keys_after and keys_after != keys_before
    assert after in keys_after[0] and before not in keys_after[0]

    # The new key's seed answers the following quiet read with a 304.
    _run_read(_app_builder(transport, state, after))
    assert transport.statuses == [200, 200, 304]


# -- C-R18: the CLI wires that generation into the read path ----------------------


class _CliStore(StaticResolver):
    """The fixed resolver the CLI accepts as a test seam, with the periodic pull disabled."""

    def ensure_fresh(self) -> None:
        return None


def _write_cli_config(tmp_path) -> Path:
    config_path = tmp_path / "angareion" / "config.json"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        json.dumps(
            {
                "identity": ME,
                "config_dir": str(tmp_path / "checkout"),
                "registry_repo": "owner/repo",
                "registry_issue": 1,
            }
        ),
        encoding="utf-8",
    )
    return config_path


def _cli_read(tmp_path, transport: Transport) -> int:
    return main(
        ["read", "--channel", "general", "--json"],
        store=_CliStore([GENERAL]),
        transport=transport,
    )


def test_r18_the_cli_keeps_a_304_across_processes_when_the_token_content_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv("ANGAREION_IDENTITY", ME)
    _write_cli_config(tmp_path)
    token_file = Path(os.environ["ANGAREION_TOKEN_FILE"])
    state = Path(os.environ["ANGAREION_STATE_DIR"])
    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)
    transport = Transport()

    _write_token(token_file, OLD_TOKEN, mtime_ns=1_700_000_000_000_000_000)
    assert _cli_read(tmp_path, transport) == 0
    assert transport.statuses == [200]

    os.unlink(token_file)
    _write_token(token_file, OLD_TOKEN, mtime_ns=1_700_000_600_000_000_000)
    assert _cli_read(tmp_path, transport) == 0

    assert transport.statuses == [200, 304]
    assert transport.sent_inm() == 'W/"v1"'
    _assert_token_absent(read_validator_file_path(state, ME).read_text(encoding="utf-8"), OLD_TOKEN)


def test_r18_the_cli_reads_in_full_again_after_the_token_content_changes(tmp_path, monkeypatch):
    monkeypatch.setenv("ANGAREION_IDENTITY", ME)
    _write_cli_config(tmp_path)
    token_file = Path(os.environ["ANGAREION_TOKEN_FILE"])
    state = Path(os.environ["ANGAREION_STATE_DIR"])
    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)
    transport = Transport()

    _write_token(token_file, OLD_TOKEN, mtime_ns=1_700_000_000_000_000_000)
    assert _cli_read(tmp_path, transport) == 0
    _write_token(token_file, NEW_TOKEN, mtime_ns=1_700_000_000_000_000_000)
    assert _cli_read(tmp_path, transport) == 0

    assert transport.statuses == [200, 200]
    assert transport.sent_inm() is None
    _assert_token_absent(read_validator_file_path(state, ME).read_text(encoding="utf-8"), NEW_TOKEN)
