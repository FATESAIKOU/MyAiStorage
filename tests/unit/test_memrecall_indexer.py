"""memrecall indexer: version keys, deletion, unindexed, credscan gate (#738 PR-1).

Each test names the contract it guards (C-n of docs/design-notes/738-memrecall.md).
"""

from __future__ import annotations
import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import hashlib
import socket
import subprocess
import sys

import pytest

from memrecall import indexer
from memrecall.agora_cli import LIST_ARGS, ShowFailed
from memrecall.indexer import CredScan, body_sha256
from _memrecall_world import FAKE, ULID_A, ULID_B, ULID_C, raw_fp, world  # noqa: F401


# --- C-12 / C-13 -----------------------------------------------------------

def test_c12_list_argv_is_fixed_and_only_read_subcommands_are_used(world):
    world.put(ULID_A)
    world.run()
    world.run()
    calls = world.calls()
    searches = [c for c in calls if c[0] == "search"]
    assert searches and all(c == ["search", "session", "--json", "--fingerprint", "--no-sync"]
                            for c in searches)
    assert all(c[0] in ("search", "show") for c in calls)
    shows = [c for c in calls if c[0] == "show"]
    assert shows and all(c == ["show", "session", c[2], "--local-only"] for c in shows)   # C-859-1


def test_c859_1_every_show_of_several_rounds_carries_local_only(world):
    """First sight, an update and a failed-then-retried row: no `show` without `--local-only`, and
    nothing but the listing and those shows reaches agora (C-859-9: no warm-up call)."""
    world.put(ULID_A)
    world.put(ULID_B, show_exit=9)
    world.run()
    world.put(ULID_A, "changed text\n")
    world.put(ULID_B)
    world.run()
    world.run()
    calls = world.calls()
    shows = [c for c in calls if c[0] == "show"]
    assert len(shows) >= 4
    assert all(c == ["show", "session", c[2], "--local-only"] for c in shows)
    assert all(c == list(LIST_ARGS) for c in calls if c[0] != "show")
    assert sum(c == list(LIST_ARGS) for c in calls) == 3          # one listing per round, nothing more
    assert {c[2] for c in shows} == {f"agora:{ULID_A}", f"agora:{ULID_B}"}


@pytest.mark.parametrize("bad", ["", "-x"])
def test_c859_5_malformed_listing_id_is_show_failed_and_does_not_stop_the_round(world, bad):
    """A listing row whose id the guard would refuse: ShowFailed, no child, the round goes on."""
    world.put(ULID_A)
    world.sc["rows"].append({"id": bad, "relation": "import", "tags": [], "title": "bad",
                             "in_outbox": False, "missing_in_cloud": False,
                             "content_fingerprint": raw_fp("x"), "updated_at": "2026-01-02T00:00:00Z"})
    world.save()
    with pytest.raises(ShowFailed, match=repr(bad)):
        world.cli.show_session(bad)
    r = world.run()
    assert world.node(ULID_A)["state"] == "active"
    assert r.unindexed == [bad]
    assert world.node(bad)["state"] == "unindexed" and world.node(bad)["note"] == "show_failed"
    assert not [c for c in world.calls() if c[:2] == ["show", "session"] and c[2] == bad]


def test_c13_no_write_subcommand_ever_reaches_agora(world):
    world.put(ULID_A, tags=["role:x"])
    world.put(ULID_B, relation="fork")
    world.run()
    world.drop(ULID_B)
    world.run()
    written = {"fork", "merge", "import", "edit", "tag", "continue", "pull", "push"}
    assert not {c[0] for c in world.calls()} & written


def test_c12_agora_cli_refuses_a_write_subcommand_itself(world):
    with pytest.raises(ValueError):
        world.cli._run(("edit", "session", "agora:x"))


BAD_ARGV = [
    ("show", "session", "agora:x"),                                  # plain show would sync
    ("show", "session", "agora:x", "--remote"),
    ("show", "session", "agora:x", "--raw"),
    ("show", "session", "agora:x", "--local-only", "--remote"),
    ("show", "session", "agora:x", "--remote", "--local-only"),
    ("show", "session", "--remote", "--local-only"),                 # an option where the id belongs
    ("show", "session", "--local-only"),
    ("show", "session", "agora:x", "--local-only", "--json"),
    ("show", "--local-only"),
    ("search", "session", "--json", "--fingerprint"),               # no --no-sync
    ("search", "session", "--json", "--fingerprint", "--no-sync", "--strict"),
    ("search", "session", "--json", "--no-sync"),
    ("capabilities", "--json"),
    ("edit", "session", "agora:x"),
    ("show", "session", "agora:x", "--local-only", ""),
]


@pytest.mark.parametrize("argv", BAD_ARGV, ids=[" ".join(a) or "empty" for a in BAD_ARGV])
def test_c859_3_agora_cli_accepts_only_the_two_shapes(world, argv):
    """Anything but LIST_ARGS or `show session <id> --local-only` is refused before a child starts."""
    with pytest.raises(ValueError):
        world.cli._run(argv)
    assert world.calls() == []


def test_c859_3_agora_cli_still_accepts_the_two_shapes(world):
    world.put(ULID_A)
    world.cli._run(LIST_ARGS)
    world.cli._run(("show", "session", f"agora:{ULID_A}", "--local-only"))
    assert world.calls() == [list(LIST_ARGS), ["show", "session", f"agora:{ULID_A}", "--local-only"]]


# --- C-859-5: exit 9 / 10 are an ordinary show failure ---------------------

@pytest.mark.parametrize("rc", [1, 9, 10])
def test_c859_5_show_exit_9_and_10_are_show_failed_not_deleted_and_retry(world, rc):
    world.put(ULID_A, "alpha beta gamma\n")
    world.run()
    assert world.node(ULID_A)["state"] == "active"
    chunks = world.store.chunk_texts(ULID_A)
    sha = world.node(ULID_A)["body_sha256"]
    world.put(ULID_A, "delta epsilon zeta\n", show_exit=rc)        # fingerprint moved, show fails
    r = world.run()
    n = world.node(ULID_A)
    assert r.unindexed == [ULID_A]
    assert n["state"] == "unindexed" and n["note"] == "show_failed" and n["state"] != "deleted"
    assert n["last_try_round"] is not None
    assert world.store.chunk_texts(ULID_A) == chunks and n["body_sha256"] == sha
    assert world.store.fts_hits("beta gam") == [ULID_A]
    before = world.shows(ULID_A)
    world.run()
    assert world.shows(ULID_A) == before + 1 and world.node(ULID_A)["state"] == "unindexed"   # retried
    world.put(ULID_A, "delta epsilon zeta\n")                       # mirror caught up
    world.run()
    assert world.node(ULID_A)["state"] == "active"
    assert world.store.fts_hits("epsilon") == [ULID_A]


def test_c859_5_unknown_id_in_local_only_is_exit_9_from_the_fake_too(world):
    with pytest.raises(ShowFailed, match="exited 9"):
        world.cli.show_session(f"agora:{ULID_C}")


# --- C-15 / C-15a / C-20 ---------------------------------------------------

def test_c15_same_body_again_is_a_noop_and_changed_body_replaces_chunks(world, monkeypatch):
    chunked = []
    real = indexer.chunk_text
    monkeypatch.setattr(indexer, "chunk_text", lambda b, *a: chunked.append(b) or real(b, *a))
    world.put(ULID_A, "alpha beta gamma\n")
    world.run()
    assert len(chunked) == 1 and world.store.fts_hits("beta gam") == [ULID_A]
    # fingerprint moves but the body (here: only the updated_at and fp) is the same text
    world.put(ULID_A, "alpha beta gamma\n", fp="sha256:" + "0" * 64)
    world.run()
    assert len(chunked) == 1                    # body_sha256 equal -> no re-chunk
    world.put(ULID_A, "delta epsilon zeta\n")
    world.run()
    assert len(chunked) == 2
    assert world.store.fts_hits("beta gam") == [] and world.store.fts_hits("epsilon") == [ULID_A]
    assert world.store.chunk_texts(ULID_A) == ["delta epsilon zeta"]


def test_c15_null_fingerprint_compares_updated_at(world):
    world.put(ULID_A, fp=None, updated_at="2026-01-02T00:00:00Z")
    world.run()
    assert world.shows() == 1
    world.run()
    assert world.shows() == 1                   # same updated_at: skipped
    world.put(ULID_A, "changed text here\n", fp=None, updated_at="2026-01-03T00:00:00Z")
    world.run()
    assert world.shows() == 2 and world.store.fts_hits("changed text") == [ULID_A]


BODIES = {"lf": "a\nb\n", "crlf": "a\r\nb\r\n", "cr": "a\rb\r"}


@pytest.mark.parametrize("kind", sorted(BODIES))
def test_c15a_body_hash_vs_content_fingerprint_and_second_round_has_zero_shows(world, kind, monkeypatch):
    raw = BODIES[kind]
    world.put(ULID_A, raw)
    world.run()
    n = world.node(ULID_A)
    fp = raw_fp(raw)
    shown_body = "a\nb\n"
    assert n["body_sha256"] == body_sha256(shown_body)
    if kind == "lf":
        assert n["body_sha256"] == fp
    else:
        assert n["body_sha256"] != fp           # the known gap between the two hashes
    whole = subprocess.run([sys.executable, str(FAKE), "show", "session", f"agora:{ULID_A}"],
                           capture_output=True, text=True, check=True).stdout
    assert "sha256:" + hashlib.sha256(whole.encode()).hexdigest() != fp   # negative: not the whole output
    assert n["list_fp"] == fp
    before = world.shows(ULID_A)
    world.run()
    assert world.shows(ULID_A) == before        # prefilter on list_fp: no show in round two


def test_c20_in_outbox_does_not_record_list_fp_until_it_leaves_the_outbox(world):
    world.put(ULID_A, in_outbox=True)
    world.run()
    assert world.node(ULID_A)["list_fp"] is None and world.shows() == 1
    world.run()
    assert world.shows() == 2                   # still asked while in the outbox
    world.put(ULID_A, in_outbox=False)
    world.run()
    assert world.node(ULID_A)["list_fp"] == raw_fp("hello world\n") and world.shows() == 3
    world.run()
    assert world.shows() == 3                   # now skipped


def test_c20_show_failure_marks_unindexed_and_retries_next_round(world):
    world.put(ULID_A, show_exit=1)              # mirror file missing
    r = world.run()
    assert r.unindexed == [ULID_A] and world.node(ULID_A)["state"] == "unindexed"
    world.put(ULID_A)
    world.run()
    assert world.node(ULID_A)["state"] == "active" and world.shows() == 2


def test_c20_changed_fingerprint_but_same_body_skips_rechunk_and_updates_list_fp(world):
    world.put(ULID_A, "same\n", fp="sha256:" + "1" * 64)
    world.run()
    world.put(ULID_A, "same\n", fp="sha256:" + "2" * 64)
    world.run()
    assert world.shows() == 2 and world.node(ULID_A)["list_fp"] == "sha256:" + "2" * 64


# --- C-21 ------------------------------------------------------------------

def test_c21_created_at_is_fetched_once_when_a_role_first_appears(world):
    world.put(ULID_A, "same body\n")
    world.run()
    assert world.node(ULID_A)["created_at"] is None   # no role: nothing needs it yet
    assert world.shows(ULID_A) == 1                   # the body fetch of the first index
    world.put(ULID_A, "same body\n", tags=["role:proj-pm-w1"])
    world.run()
    assert world.shows(ULID_A) == 2
    n = world.node(ULID_A)
    assert n["created_at"] == "2026-01-01T00:00:00Z" and n["role"] == "proj-pm-w1"
    world.run()
    assert world.shows(ULID_A) == 2                   # again: no more show


def test_c21_first_seen_with_role_stores_created_at_from_the_same_show(world):
    world.put(ULID_A, tags=["role:r1"])
    world.run()
    world.run()
    assert world.shows(ULID_A) == 1 and world.node(ULID_A)["created_at"] == "2026-01-01T00:00:00Z"


def test_c21_header_without_created_at_marks_that_node_unindexed_and_not_the_others(world):
    world.put(ULID_A, tags=["role:r1"], created_at=None)
    world.put(ULID_B, tags=["role:r1"])
    r = world.run()
    assert r.unindexed == [ULID_A]
    assert world.node(ULID_A)["state"] == "unindexed" and world.node(ULID_A)["note"] == "created_at_missing"
    assert world.node(ULID_B)["state"] == "active"
    world.put(ULID_A, tags=["role:r1"], created_at="2026-01-05T00:00:00Z")
    world.run()
    assert world.node(ULID_A)["state"] == "active" and world.node(ULID_A)["created_at"] == "2026-01-05T00:00:00Z"


def test_c21_role_removed_keeps_created_at_and_clears_role_without_show(world):
    world.put(ULID_A, tags=["role:r1"])
    world.run()
    world.put(ULID_A, tags=[])
    world.run()
    assert world.shows() == 1 and world.node(ULID_A)["role"] is None


# --- C-16 (data side) / C-D1 ----------------------------------------------

def test_c16_same_body_gives_same_body_sha256_and_deleting_one_keeps_the_other(world):
    world.put(ULID_A, "twin text\n", relation="fork")
    world.put(ULID_B, "twin text\n")
    world.run()
    assert world.node(ULID_A)["body_sha256"] == world.node(ULID_B)["body_sha256"]
    world.drop(ULID_A)
    world.run()
    assert world.node(ULID_A)["state"] == "deleted" and world.node(ULID_B)["state"] == "active"
    assert world.store.fts_hits("twin text") == [ULID_A, ULID_B] or set(world.store.fts_hits("twin text")) == {ULID_A, ULID_B}


# --- C-D2 ------------------------------------------------------------------

def test_cd2_show_failure_on_an_active_node_marks_it_unindexed_only_that_one_and_retries(world, monkeypatch, capsys):
    from memrecall import cli
    world.put(ULID_A, "first text\n")
    world.put(ULID_B, "other text\n")
    world.run()
    assert world.node(ULID_A)["state"] == "active"
    world.put(ULID_A, "second text\n", show_exit=1)         # moved, but the mirror file is gone
    r = world.run()
    assert r.unindexed == [ULID_A]
    a = world.node(ULID_A)
    assert a["state"] == "unindexed" and a["note"] == "show_failed"
    assert world.node(ULID_B)["state"] == "active" and world.store.fts_hits("other text") == [ULID_B]
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(world.state))
    assert cli.main(["status"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "索引不完整"
    world.put(ULID_A, "second text\n")                      # the file is back: retried although fp is as listed
    r = world.run()
    assert r.unindexed == [] and world.node(ULID_A)["state"] == "active"
    assert world.store.fts_hits("second text") == [ULID_A]

def test_cd2_failure_counts_as_unindexed_and_status_first_line_says_incomplete(world, monkeypatch, capsys):
    from memrecall import cli
    world.put(ULID_A, show_exit=1)
    world.put(ULID_B)
    world.run()
    assert world.store.counts()["unindexed"] == 1
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(world.state))
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "索引不完整" and "unindexed_count: 1" in out


def test_cd2_write_failure_rolls_back_and_marks_unindexed(world, monkeypatch):
    world.put(ULID_A, "first\n")
    world.run()
    def boom(self, ulid, texts):
        self.db.execute("DELETE FROM chunks WHERE ulid=?", (ulid,))
        raise RuntimeError("disk")
    monkeypatch.setattr(type(world.store), "replace_chunks", boom)
    world.put(ULID_A, "second\n")
    r = world.run()
    assert r.unindexed == [ULID_A]
    monkeypatch.undo()
    assert world.store.chunk_texts(ULID_A) == ["first"]      # old chunks survived the rollback


# --- C-D3 ------------------------------------------------------------------

@pytest.mark.parametrize("how", ["exit", "notjson", "notarray"])
def test_cd3_failed_listing_never_marks_or_purges(world, how):
    world.put(ULID_A)
    world.run()
    world.now += 10 * 24 * 3600 * 100
    world.set(**({"search_exit": 1} if how == "exit" else
                 {"search_raw": "oops"} if how == "notjson" else {"search_raw": "{}"}))
    r = world.run()
    assert not r.listed and world.node(ULID_A)["state"] == "active"
    assert world.store.get_meta("last_run_ok") == "0"


def test_cd3_missing_in_cloud_marks_deleted_keeps_30_days_then_purges(world):
    world.put(ULID_A, "keep me\n")
    world.run()
    world.put(ULID_A, "keep me\n", missing=True)
    r = world.run()
    assert r.deleted == [ULID_A] and world.node(ULID_A)["state"] == "deleted"
    assert world.node(ULID_A)["deleted_at"] == world.now
    assert world.store.chunk_texts(ULID_A) == ["keep me"]     # kept, only excluded from recall
    world.now += 30 * 24 * 3600 - 1
    world.run()
    assert world.node(ULID_A) is not None
    world.now += 1
    r = world.run()
    assert r.purged == [ULID_A] and world.node(ULID_A) is None
    assert world.store.fts_hits("keep me") == []


def test_cd3_ulid_returning_within_retention_is_restored_without_rechunk(world, monkeypatch):
    world.put(ULID_A, "come back\n")
    world.run()
    world.drop(ULID_A)
    world.run()
    assert world.node(ULID_A)["state"] == "deleted"
    chunked = []
    real = indexer.chunk_text
    monkeypatch.setattr(indexer, "chunk_text", lambda b, *a: chunked.append(b) or real(b, *a))
    world.put(ULID_A, "come back\n")
    world.run()
    assert world.node(ULID_A)["state"] == "active" and world.node(ULID_A)["deleted_at"] is None
    assert chunked == []


def test_cd3_restored_with_changed_body_is_reindexed(world):
    world.put(ULID_A, "old words\n")
    world.run()
    world.drop(ULID_A)
    world.run()
    world.put(ULID_A, "new words\n")
    world.run()
    assert world.store.chunk_texts(ULID_A) == ["new words"]


# --- C-D5 ------------------------------------------------------------------

def _secret() -> str:
    return "sk" + "-ant-" + "Ab1" * 14          # never a complete pattern in this file


def test_cd5_credential_pattern_blocks_the_whole_document_and_records_only_names(world):
    secret = _secret()
    world.put(ULID_A, f"deploy notes\nkey is {secret}\nmore text here\n")
    world.put(ULID_B, "clean doc about deploys\n")
    r = world.run()
    assert r.blocked == [ULID_A]
    n = world.node(ULID_A)
    assert "anthropic-key=1" in n["block_reason"] and secret not in n["block_reason"]
    assert world.store.chunk_texts(ULID_A) == [] and world.store.fts_hits("deploy notes") == []
    assert world.store.fts_hits("clean doc") == [ULID_B]
    world.store.db.execute("PRAGMA wal_checkpoint")
    for p in world.state.rglob("*"):
        if p.is_file():
            assert secret.encode() not in p.read_bytes(), p


def test_cd5_blocked_document_is_not_rescanned_until_it_changes(world):
    world.put(ULID_A, f"x {_secret()} y\n")
    world.run()
    world.run()
    assert world.shows() == 1


def test_cd5_scanner_failure_fails_closed_as_unindexed(world):
    world.put(ULID_A, "plain\n")
    r = world.run(credscan=CredScan(world.state / "scratch", cmd=["false"]))
    assert r.unindexed == [ULID_A] and world.store.chunk_texts(ULID_A) == []
    assert world.node(ULID_A)["note"] == "credscan_failed"


def test_cd5_scan_text_goes_through_a_file_under_the_state_dir_that_is_removed(world, tmp_path):
    seen = tmp_path / "seen.txt"
    probe = [sys.executable, "-c",
             "import sys\nif sys.argv[1] == '--rules-rev': sys.exit(2)\n"
             "open(sys.argv[1] + '.x', 'w'); open(%r, 'a').write(sys.argv[1] + '\\n')" % str(seen)]
    world.put(ULID_A, "plain text\n")
    world.run(credscan=CredScan(world.state / "scratch", cmd=probe))
    path = seen.read_text().strip()
    assert path.startswith(str(world.state / "scratch") + "/")
    assert not __import__("os").path.exists(path)


# --- C-D5: the title goes through the same gate and is never stored for a blocked node -------

def _stored_titles(world):
    return [r[0] for r in world.store.db.execute("SELECT title FROM nodes WHERE title IS NOT NULL")]


@pytest.mark.parametrize("why", ["secret_in_body", "secret_in_title"])
def test_cd5_blocked_node_keeps_title_null_in_every_later_round(world, why):
    secret = _secret()
    body, title = ("key " + secret + "\n", "Deploy notes") if why == "secret_in_body" \
        else ("clean body\n", "t " + secret)
    world.put(ULID_A, body, title=title)
    world.run()
    assert world.node(ULID_A)["title"] is None
    world.run()                                              # no-op round: the listing title is plaintext
    assert world.node(ULID_A)["title"] is None
    world.put(ULID_A, body, title=title + " v2")             # title moved, body and fp did not
    world.run()
    assert world.node(ULID_A)["title"] is None and world.node(ULID_A)["block_reason"]
    assert world.shows() == 1


def test_cd5_title_with_credential_pattern_blocks_a_new_node(world):
    world.put(ULID_A, "clean body about deploys\n", title="t " + _secret())
    r = world.run()
    assert r.blocked == [ULID_A] and "anthropic-key=1" in world.node(ULID_A)["block_reason"]
    assert world.store.chunk_texts(ULID_A) == [] and _stored_titles(world) == []


def test_cd5_title_only_change_is_rescanned_and_blocks_the_node(world):
    world.put(ULID_A, "clean body about deploys\n", title="plain title")
    world.run()
    assert world.store.fts_hits("about deploys") == [ULID_A]
    world.put(ULID_A, "clean body about deploys\n", title="now " + _secret())
    r = world.run()
    assert r.blocked == [ULID_A] and r.fetched == 0           # no show: the body did not move
    n = world.node(ULID_A)
    assert n["title"] is None and "anthropic-key=1" in n["block_reason"] and n["state"] == "active"
    assert world.store.fts_hits("about deploys") == [] and world.store.chunk_texts(ULID_A) == []


def test_cd5_clean_title_only_change_is_stored_without_show_or_rechunk(world):
    world.put(ULID_A, "clean body\n", title="old")
    world.run()
    world.put(ULID_A, "clean body\n", title="new")
    r = world.run()
    assert world.node(ULID_A)["title"] == "new" and r.fetched == 0 and not r.blocked
    assert world.store.chunk_texts(ULID_A) == ["clean body"]


def test_cd5_title_only_change_with_scanner_down_fails_closed_and_keeps_old_title(world):
    world.put(ULID_A, "clean body\n", title="old")
    world.run()
    world.put(ULID_A, "clean body\n", title="new")
    r = world.run(credscan=CredScan(world.state / "scratch", cmd=["false"]))
    n = world.node(ULID_A)
    assert r.unindexed == [ULID_A] and n["note"] == "credscan_failed" and n["title"] == "old"


def test_cd5_blocked_node_title_stays_null_when_the_fingerprint_moves_but_the_body_does_not(world):
    world.put(ULID_A, f"key {_secret()}\n", title="Deploy notes")
    world.run()
    world.put(ULID_A, f"key {_secret()}\n", title="Deploy notes 2", fp="sha256:" + "1" * 64)
    world.run()
    assert world.shows() == 2                                # the same-body path was taken
    assert world.node(ULID_A)["title"] is None and world.node(ULID_A)["block_reason"]


def test_cd5_blocked_node_restored_after_deletion_keeps_title_null(world):
    body = f"key {_secret()}\n"
    world.put(ULID_A, body, title="Deploy notes")
    world.run()
    world.drop(ULID_A)
    world.run()
    assert world.node(ULID_A)["state"] == "deleted"
    world.put(ULID_A, body, title="Deploy notes")
    world.run()
    n = world.node(ULID_A)
    assert n["state"] == "active" and n["title"] is None and n["block_reason"]


def test_cd5_failure_paths_never_write_an_unscanned_title(world):
    secret = _secret()
    world.put(ULID_A, "plain\n", title="t " + secret)
    world.run(credscan=CredScan(world.state / "scratch", cmd=["false"]))      # scanner down
    world.put(ULID_B, f"key {secret}\n", title="Deploy notes")
    world.run()                                                                # B blocked
    world.put(ULID_B, f"key {secret}\n", title="Deploy notes 2", fp="sha256:" + "2" * 64,
              show_exit=1)                                                     # show fails on B
    world.run()
    assert world.node(ULID_A)["title"] is None and world.node(ULID_B)["title"] is None
    assert _stored_titles(world) == []


# --- C-18 ------------------------------------------------------------------

def test_c18_indexing_needs_no_network(world, monkeypatch):
    def deny(*a, **k):
        raise AssertionError("network used")
    monkeypatch.setattr(socket.socket, "connect", deny)
    monkeypatch.setattr(socket, "create_connection", deny)
    monkeypatch.setattr(socket, "getaddrinfo", deny)
    world.put(ULID_A, "offline text\n")
    r = world.run()
    assert r.listed and world.store.fts_hits("offline") == [ULID_A]


def test_chunking_splits_long_text_and_keeps_every_line():
    text = "\n".join(f"line {i} " + "x" * 50 for i in range(60))
    chunks = indexer.chunk_text(text, 200)
    assert len(chunks) > 5 and all(len(c) <= 200 for c in chunks)
    assert "\n".join(chunks) == text


def test_c20_in_outbox_row_with_null_fingerprint_is_fetched_every_round(world):
    world.put(ULID_A, fp=None, in_outbox=True)
    world.run()
    world.run()
    assert world.shows() == 2                   # same updated_at, yet asked again while in the outbox
    world.put(ULID_A, fp=None, in_outbox=False)
    world.run()
    world.run()
    assert world.shows() == 3                   # out of the outbox: the updated_at rule skips it


# --- C-D5: tags and relation go through the same gate as title and body ----------------------

def _stored_meta(world):
    return [(r["tags"], r["relation"]) for r in world.store.db.execute("SELECT tags, relation FROM nodes")]


def _no_plaintext_on_disk(world, secret):
    world.store.db.execute("PRAGMA wal_checkpoint")
    for p in world.state.rglob("*"):
        if p.is_file():
            assert secret.encode() not in p.read_bytes(), p


@pytest.mark.parametrize("where", ["tag", "relation", "role_tag"])
def test_cd5_secret_in_tags_or_relation_blocks_a_new_node_and_not_the_others(world, where):
    secret = _secret()
    kw = {"tag": dict(tags=["kind:x", "note:" + secret]), "relation": dict(relation="r-" + secret),
          "role_tag": dict(tags=["role:" + secret])}[where]
    world.put(ULID_A, "clean body about deploys\n", **kw)
    world.put(ULID_B, "other clean doc\n", tags=["role:ok-1"])
    r = world.run()
    assert r.blocked == [ULID_A]
    n = world.node(ULID_A)
    assert n["block_reason"] and "anthropic-key=1" in n["block_reason"] and secret not in n["block_reason"]
    assert n["tags"] == "[]" and n["relation"] is None and n["role"] is None and n["title"] is None
    assert world.store.chunk_texts(ULID_A) == [] and world.store.fts_hits("about deploys") == []
    b = world.node(ULID_B)
    assert b["state"] == "active" and b["block_reason"] is None and b["role"] == "ok-1"
    assert world.store.fts_hits("other clean") == [ULID_B]
    _no_plaintext_on_disk(world, secret)


def test_cd5_tags_change_alone_is_rescanned_and_blocks_the_node(world):
    secret = _secret()
    world.put(ULID_A, "clean body about deploys\n", tags=["role:r1", "a:b"])
    world.run()
    assert world.node(ULID_A)["tags"] != "[]"
    world.put(ULID_A, "clean body about deploys\n", tags=["role:r1", "a:b", "k:" + secret])
    r = world.run()
    assert r.blocked == [ULID_A] and r.fetched == 0           # same body and fp: no show
    n = world.node(ULID_A)
    assert n["tags"] == "[]" and "anthropic-key=1" in n["block_reason"] and n["state"] == "active"
    assert n["role"] == "r1"                                  # the role value itself is clean: kept (C-21/E2)
    assert world.store.chunk_texts(ULID_A) == []
    _no_plaintext_on_disk(world, secret)


def test_cd5_relation_change_alone_is_rescanned_and_blocks_the_node(world):
    secret = _secret()
    world.put(ULID_A, "clean body\n", relation="fork")
    world.run()
    world.put(ULID_A, "clean body\n", relation="fork-" + secret)
    r = world.run()
    assert r.blocked == [ULID_A] and world.node(ULID_A)["relation"] is None
    _no_plaintext_on_disk(world, secret)


def test_cd5_clean_tags_change_is_stored_without_show(world):
    world.put(ULID_A, "clean body\n", tags=["a:1"])
    world.run()
    world.put(ULID_A, "clean body\n", tags=["a:1", "b:2"])
    r = world.run()
    assert r.fetched == 0 and not r.blocked and world.node(ULID_A)["tags"] == '["a:1", "b:2"]'


def test_cd5_blocked_node_never_stores_tags_relation_or_title_in_later_rounds(world):
    secret = _secret()
    world.put(ULID_A, f"key {secret}\n", tags=["role:r1", "x:y"], relation="fork", title="Deploy")
    world.run()
    n = world.node(ULID_A)
    assert n["tags"] == "[]" and n["relation"] is None and n["title"] is None and n["role"] == "r1"
    world.run()                                               # no-op round
    world.put(ULID_A, f"key {secret}\n", tags=["role:r1", "x:z"], relation="merge", title="Deploy 2")
    world.run()                                               # tags moved; body and fp did not
    world.put(ULID_A, f"key {secret}\n", tags=["role:r2", "x:z"], relation="merge", title="Deploy 2",
              fp="sha256:" + "3" * 64)                        # fp moved; same-body path
    world.run()
    n = world.node(ULID_A)
    assert n["tags"] == "[]" and n["relation"] is None and n["title"] is None
    assert n["role"] == "r2" and n["block_reason"]
    assert _stored_meta(world) == [("[]", None)]


def test_cd5_blocked_node_with_a_secret_role_loses_the_role_in_a_no_show_round(world):
    secret = _secret()
    world.put(ULID_A, f"key {secret}\n", tags=["role:r1"])
    world.run()
    world.put(ULID_A, f"key {secret}\n", tags=["role:" + secret])
    world.run()
    assert world.node(ULID_A)["role"] is None
    _no_plaintext_on_disk(world, secret)


def test_cd5_blocked_title_is_released_only_by_a_body_change(world):
    # the block is not lifted by a title (or tags) change alone, even a clean one; a changed body
    # that scans clean lifts it, and the title and tags are stored again
    world.put(ULID_A, f"key {_secret()}\n", title="Deploy", tags=["a:1"])
    world.run()
    world.put(ULID_A, f"key {_secret()}\n", title="Clean new title", tags=["a:2"])
    world.run()
    n = world.node(ULID_A)
    assert n["block_reason"] and n["title"] is None and n["tags"] == "[]"
    world.put(ULID_A, "now clean\n", title="Clean new title", tags=["a:2"])
    world.run()
    n = world.node(ULID_A)
    assert n["block_reason"] is None and n["title"] == "Clean new title" and n["tags"] == '["a:2"]'


def test_cd5_failure_paths_never_write_unscanned_tags_or_relation(world):
    secret = _secret()
    world.put(ULID_A, "plain\n", tags=["k:" + secret], relation="r-" + secret)
    world.put(ULID_B, "plain\n", tags=["role:r1", "k:" + secret], relation="r-" + secret, show_exit=1)
    world.put(ULID_C, "plain\n", tags=["role:r1", "k:" + secret], created_at=None)
    # A: scanner down; B: show fails; C: created_at missing
    world.run(credscan=CredScan(world.state / "scratch", cmd=["false"]))
    for u in (ULID_A, ULID_B, ULID_C):
        assert world.node(u)["state"] == "unindexed"
    assert _stored_meta(world) == [("[]", None)] * 3
    _no_plaintext_on_disk(world, secret)
