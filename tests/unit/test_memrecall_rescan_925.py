"""#925 B2: a changed scanner rule set makes memrecall rescan its blocked nodes (design 8.4, 8.6).

C-925-B4 rescan outcome, B5 per-round budget and resume, B6 no rescan when unchanged or unknown,
B7 (memrecall side: no rev -> nothing happens). Fake data and a fake agora only; the scanner here
is a small script whose rule set and rev live in a JSON file the test edits between rounds.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import json
import sys

import pytest

from memrecall.indexer import CredScan
from _memrecall_world import ULID_A, ULID_B, ULID_C, raw_fp, world  # noqa: F401

SCANNER = r'''
import json, os, re, sys
cfg = json.load(open(os.environ["FAKE_RULES"]))
if sys.argv[1] == "--rules-rev":
    if cfg["rev"] is None:
        sys.exit(2)
    print(cfg["rev"]); sys.exit(0)
text = open(sys.argv[1], encoding="utf-8").read()
if cfg.get("role_down") and text.startswith("role:"):
    sys.exit(2)
hits = {n: len(re.findall(p, text)) for n, p in cfg["rules"].items()}
hits = {n: c for n, c in hits.items() if c}
if hits:
    print(sys.argv[1] + ": hits")
    for n, c in sorted(hits.items()):
        print(f"  {n}: {c}")
    sys.exit(1)
'''
BAD = "BADWORD"        # the fake rule that blocks
R1, R2 = "a" * 12, "b" * 12


class Rules:
    def __init__(self, world, tmp_path, monkeypatch):
        self.path = tmp_path / "rules.json"
        script = tmp_path / "fake_scanner.py"
        script.write_text(SCANNER, encoding="utf-8")
        monkeypatch.setenv("FAKE_RULES", str(self.path))
        self.world = world
        self.cs = CredScan(world.state / "scratch", cmd=[sys.executable, str(script)])
        self.set(R1, {"bad": BAD})

    def set(self, rev, rules, **extra):
        self.path.write_text(json.dumps({"rev": rev, "rules": rules, **extra}), encoding="utf-8")

    def run(self, **kw):
        return self.world.run(credscan=self.cs, **kw)


@pytest.fixture
def rules(world, tmp_path, monkeypatch):
    return Rules(world, tmp_path, monkeypatch)


def _blocked_world(world, rules, ulids=(ULID_A,)):
    for u in ulids:
        world.put(u, f"notes {BAD} here\nsecond line\n", title=f"title {u[-1]}", tags=["t:1"], relation="import")
    rules.run()
    for u in ulids:
        assert world.node(u)["block_reason"] == "bad=1" and world.store.chunk_texts(u) == []


def _pending(world):
    """Blocked nodes the rescan of the current rev has not handled yet (empty once the rev moved)."""
    s = world.store
    if s.get_meta("blocked_rescan_rev") in (None, s.get_meta("credscan_rules_rev")):
        return []
    done = set(json.loads(s.get_meta("blocked_rescan_done") or "[]"))
    return sorted(u for u in s.all_ulids() if s.node(u)["block_reason"] is not None and u not in done)


# --- C-925-B4 ---------------------------------------------------------------

def test_c925_b4_rule_change_restores_a_blocked_node_that_is_now_clean(world, rules):
    _blocked_world(world, rules)
    assert world.store.get_meta("credscan_rules_rev") == R1
    rules.set(R2, {})                                       # the rule that blocked it is gone
    r = rules.run()
    n = world.node(ULID_A)
    assert n["block_reason"] is None and n["state"] == "active"
    assert world.store.chunk_texts(ULID_A) and world.store.fts_hits("second") == [ULID_A]
    assert n["title"] == "title 1" and n["tags"] == '["t:1"]' and n["relation"] == "import"
    assert r.blocked == [] and world.shows(ULID_A) == 2        # first sight + the forced rescan
    assert world.store.get_meta("credscan_rules_rev") == R2 and _pending(world) == []


def test_c925_b4_still_hitting_node_stays_blocked_and_keeps_no_text(world, rules):
    _blocked_world(world, rules, (ULID_A, ULID_B))
    rules.set(R2, {"bad": BAD})                              # same rule under a new rev: both still hit
    rules.run()
    assert world.shows() == 4                                  # 2 first sights + 2 forced rescans
    assert world.node(ULID_A)["block_reason"] == "bad=1" and world.node(ULID_B)["block_reason"] == "bad=1"
    assert world.store.chunk_texts(ULID_A) == [] and world.node(ULID_A)["title"] is None
    assert world.store.get_meta("credscan_rules_rev") == R2


def test_c925_b4_rescan_uses_the_full_pattern_set_and_a_real_hit_stays_blocked(world, rules):
    """The rescan is a whole scan with the same scanner (not a title-only or partial check)."""
    _blocked_world(world, rules, (ULID_A, ULID_B))
    rules.set(R2, {"other": "second line"})                  # A, B no longer 'bad' but a new rule hits
    rules.run()
    for u in (ULID_A, ULID_B):
        assert world.node(u)["block_reason"] == "other=1" and world.store.chunk_texts(u) == []


def test_c925_b4_real_scanner_rescan_releases_clean_and_keeps_a_real_key_blocked(world, rules):
    _blocked_world(world, rules, (ULID_A, ULID_B))
    old_fp = raw_fp(f"notes {BAD} here\nsecond line\n")       # the listing still shows the old fingerprint,
    world.put(ULID_A, "clean text about deploys\n", fp=old_fp)  # so only the forced rescan can see the new body
    world.put(ULID_B, "key " + "sk" + "-ant-" + "Ab1" * 14 + " end\n", fp=old_fp)
    # run with the REAL scanner (its rev differs from the fake one)
    r = world.run()
    assert world.node(ULID_A)["block_reason"] is None and world.store.chunk_texts(ULID_A)
    assert "anthropic-key=1" in world.node(ULID_B)["block_reason"] and world.store.chunk_texts(ULID_B) == []
    assert r.blocked == [ULID_B]


# --- C-925-B5 ---------------------------------------------------------------

def test_c925_b5_rescans_at_most_max_show_per_round_and_the_rev_moves_when_the_list_is_empty(world, rules):
    ulids = (ULID_A, ULID_B, ULID_C)
    _blocked_world(world, rules, ulids)
    rules.set(R2, {})
    shows0 = world.shows()
    rules.run(max_show=2)
    assert world.shows() - shows0 == 2 and len(_pending(world)) == 1
    assert world.store.get_meta("credscan_rules_rev") == R1  # not yet
    rules.run(max_show=2)
    assert world.shows() - shows0 == 3 and _pending(world) == []
    assert world.store.get_meta("credscan_rules_rev") == R2
    assert all(world.node(u)["block_reason"] is None for u in ulids)


def test_c925_b5_an_interrupted_rescan_resumes_from_the_stored_list(world, rules):
    _blocked_world(world, rules, (ULID_A, ULID_B))
    rules.set(R2, {})
    rules.run(max_show=1)
    left = _pending(world)
    assert len(left) == 1
    world.store.close()                                        # process ends; a new store reads the same state
    from memrecall import store as store_mod
    world.store = store_mod.Store(world.state)
    rules.run(max_show=1)
    assert _pending(world) == [] and world.store.get_meta("credscan_rules_rev") == R2
    assert world.node(left[0])["block_reason"] is None


def test_c925_b5_a_failing_show_keeps_the_node_pending_and_the_rev_unchanged(world, rules):
    _blocked_world(world, rules)
    rules.set(R2, {})
    world.put(ULID_A, f"notes {BAD} here\nsecond line\n", show_exit=9)
    rules.run()
    assert _pending(world) == [ULID_A] and world.store.get_meta("credscan_rules_rev") == R1
    world.put(ULID_A, f"notes {BAD} here\nsecond line\n")
    rules.run()
    assert _pending(world) == [] and world.node(ULID_A)["block_reason"] is None
    assert world.store.get_meta("credscan_rules_rev") == R2


# --- C-925-B6 / B7 (memrecall side) -------------------------------------------

def test_c925_b6_unchanged_rev_never_rescans_a_blocked_node(world, rules):
    _blocked_world(world, rules)
    rules.set(R1, {})                                        # rules differ but the rev does not: no rescan
    rules.run()
    rules.run()
    assert world.shows() == 1 and world.node(ULID_A)["block_reason"] == "bad=1"
    assert _pending(world) == []


def test_c925_b6_a_missing_rev_is_treated_as_unchanged_and_index_does_not_fail(world, rules):
    _blocked_world(world, rules)
    rules.set(None, {})                                        # --rules-rev exits 2
    r = rules.run()
    assert r.listed and r.error is None and world.shows() == 1
    assert world.node(ULID_A)["block_reason"] == "bad=1"
    assert world.store.get_meta("credscan_rules_rev") == R1 and _pending(world) == []


def test_c925_b7_a_scanner_that_has_no_rules_rev_flag_changes_nothing(world):
    world.put(ULID_A, "plain\n")
    r = world.run(credscan=CredScan(world.state / "scratch", cmd=["false"]))    # exit 1 for every call
    assert r.listed and world.shows() == 1
    assert world.store.get_meta("credscan_rules_rev") is None


def test_c925_b6_first_round_records_the_rev_without_a_rescan(world, rules):
    world.put(ULID_A, "plain\n")
    rules.run()
    assert world.store.get_meta("credscan_rules_rev") == R1 and world.shows() == 1


# --- the rescan never starves the regular index (#925 B2 review, critical-1) -------

def _indexed(world, ulid):
    n = world.node(ulid)
    return n is not None and n["state"] == "active" and n["indexed_at"] is not None


def test_c925_b2_failing_rescan_does_not_starve_a_new_row_with_max_show_1(world, rules):
    _blocked_world(world, rules)
    rules.set(R2, {"bad": BAD})
    world.put(ULID_A, f"notes {BAD} here\nsecond line\n", show_exit=9)    # A's show now fails for good
    world.put(ULID_B, "fresh healthy text\n")
    for _ in range(2):
        rules.run(max_show=1)
    assert _indexed(world, ULID_B)


def test_c925_b2_failing_rescans_do_not_starve_a_new_row_with_max_show_20(world, rules):
    ulids = [f"01JB{i:022d}" for i in range(20)]
    _blocked_world(world, rules, ulids)
    rules.set(R2, {"bad": BAD})
    for u in ulids:
        world.put(u, f"notes {BAD} here\nsecond line\n", show_exit=9)
    world.put(ULID_B, "fresh healthy text\n")
    for _ in range(2):
        rules.run(max_show=20)
    assert _indexed(world, ULID_B)


def test_c925_b2_a_failing_blocked_node_does_not_starve_the_other_blocked_nodes(world, rules):
    _blocked_world(world, rules, (ULID_A, ULID_B))
    rules.set(R2, {})
    world.put(ULID_A, f"notes {BAD} here\nsecond line\n", show_exit=9)
    for _ in range(4):
        rules.run(max_show=1)
    assert world.node(ULID_B)["block_reason"] is None and world.store.chunk_texts(ULID_B)


def test_c925_b2_a_blocked_node_that_left_the_listing_is_not_marked_done(world, rules):
    _blocked_world(world, rules, (ULID_A, ULID_B))
    rules.set(R2, {})
    world.drop(ULID_A)                                         # briefly not in the listing
    rules.run(max_show=20)
    assert world.node(ULID_B)["block_reason"] is None
    assert world.store.get_meta("credscan_rules_rev") == R1 and _pending(world) == [ULID_A]
    world.put(ULID_A, f"notes {BAD} here\nsecond line\n", title="title 1", tags=["t:1"], relation="import")
    rules.run(max_show=20)
    assert world.node(ULID_A)["block_reason"] is None and world.store.chunk_texts(ULID_A)
    assert world.store.get_meta("credscan_rules_rev") == R2


def test_c925_b2_a_node_blocked_during_an_interrupted_rescan_is_rescanned_too(world, rules):
    ulids = (ULID_A, ULID_B, ULID_C, "01JB00000000000000000000EE")
    _blocked_world(world, rules, ulids)
    rules.set(R2, {"bad": BAD})
    rules.run(max_show=2)                                      # two of four handled: interrupted here
    assert world.store.get_meta("credscan_rules_rev") == R1
    d = "01JB00000000000000000000DD"
    world.put(d, f"new {BAD} text\n")                        # blocked after the rescan began
    for _ in range(4):
        rules.run(max_show=2)
    assert world.node(d)["block_reason"] == "bad=1" and world.shows(d) == 2
    assert world.store.get_meta("credscan_rules_rev") == R2 and _pending(world) == []


# --- second review round (#925 B2) ------------------------------------------------

R3 = "c" * 12


@pytest.mark.parametrize("max_show", [2, 3, 4])
def test_c925_b2_a_failed_blocked_node_is_shown_at_most_once_per_round(world, rules, max_show):
    _blocked_world(world, rules)
    rules.set(R2, {"bad": BAD})
    world.put(ULID_A, f"notes {BAD} here\nsecond line\n", show_exit=9)
    world.put(ULID_B, "fresh healthy text\n")
    for i in range(4):
        before = world.shows(ULID_A)
        r = rules.run(max_show=max_show)
        assert world.shows(ULID_A) - before <= 1
        assert r.unindexed.count(ULID_A) == 1
        if i >= 1:
            assert _indexed(world, ULID_B)


def test_c925_b2_a_rescanned_outbox_node_is_not_shown_again_or_deferred(world, rules):
    _blocked_world(world, rules)
    rules.set(R2, {})
    world.put(ULID_A, "clean text\n", in_outbox=True)         # no list_fp is stored: it still "needs show"
    r = rules.run(max_show=4)
    assert world.shows(ULID_A) == 2 and r.deferred == 0 and r.unindexed == []
    assert world.node(ULID_A)["state"] == "active" and world.store.chunk_texts(ULID_A)


def test_c925_b2_a_forced_rescan_without_created_at_stores_no_hitting_role(world, rules):
    _blocked_world(world, rules)
    rules.set(R2, {"bad": BAD})
    world.put(ULID_A, f"notes {BAD} here\nsecond line\n", tags=[f"role:{BAD}ROLE", "role:ok"],
              created_at=None, fp=raw_fp("moved"))
    rules.run()
    assert world.node(ULID_A)["note"] == "created_at_missing"
    assert world.store.roles_of(ULID_A) == {"ok"} and world.node(ULID_A)["role"] == "ok"


def test_c925_b2_a_first_sight_without_created_at_stores_no_hitting_role(world, rules):
    world.put(ULID_A, "plain\n", tags=[f"role:{BAD}ROLE", "role:ok"], created_at=None)
    rules.run()
    assert world.node(ULID_A)["note"] == "created_at_missing"
    assert world.store.roles_of(ULID_A) == {"ok"} and world.node(ULID_A)["role"] == "ok"


def test_c925_b2_another_rev_change_during_a_rescan_starts_it_over(world, rules):
    _blocked_world(world, rules, (ULID_A, ULID_B))
    rules.set(R2, {"bad": BAD})
    rules.run(max_show=1)                                      # only A is handled under R2, still hitting
    assert world.store.get_meta("blocked_rescan_done") == json.dumps([ULID_A]) and _pending(world) == [ULID_B]
    rules.set(R3, {})
    rules.run(max_show=20)
    assert world.node(ULID_A)["block_reason"] is None and world.node(ULID_B)["block_reason"] is None
    assert world.store.get_meta("credscan_rules_rev") == R3 and _pending(world) == []


# --- third review round (#925 B2): roles of blocked nodes --------------------------

BODY, ROLE = "BODYHIT", "BADROLE"


@pytest.mark.parametrize("created_at", ["2026-01-01T00:00:00Z", None])
def test_c925_b4_a_forced_rescan_drops_a_stored_role_that_the_new_rules_hit(world, rules, created_at):
    rules.set(R1, {"body": BODY})
    world.put(ULID_A, "plain\n", tags=[f"role:{ROLE}", "role:ok"])
    rules.run()
    world.put(ULID_A, f"{BODY}\n", tags=[f"role:{ROLE}", "role:ok"])
    rules.run()
    assert world.node(ULID_A)["block_reason"] == "body=1" and world.store.roles_of(ULID_A) == {ROLE, "ok"}
    rules.set(R2, {"body": BODY, "role": ROLE})
    world.put(ULID_A, f"{BODY}\n", tags=[f"role:{ROLE}", "role:ok"], created_at=created_at)
    rules.run()
    assert world.node(ULID_A)["block_reason"] is not None
    assert world.store.roles_of(ULID_A) == {"ok"} and world.node(ULID_A)["role"] == "ok"


def test_c925_b2_a_rule_rollback_forgets_the_done_list_of_the_abandoned_rescan(world, rules):
    _blocked_world(world, rules, (ULID_A, ULID_B))
    rules.set(R2, {"bad": BAD, "role": ROLE})
    rules.run(max_show=1)                                      # A is done under R2, B still waits
    assert _pending(world) == [ULID_B]
    rules.set(R1, {"bad": BAD})                                # rolled back; A gains a role R1 allows
    world.put(ULID_A, f"new {BAD} text\n", tags=[f"role:{ROLE}"])
    rules.run(max_show=20)
    assert world.store.roles_of(ULID_A) == {ROLE}
    rules.set(R2, {"bad": BAD, "role": ROLE})
    rules.run(max_show=20)
    assert world.store.roles_of(ULID_A) == set() and world.node(ULID_A)["role"] is None
    assert world.store.get_meta("credscan_rules_rev") == R2 and _pending(world) == []


def test_c925_b2_a_first_sight_body_hit_stores_no_hitting_role(world, rules):
    world.put(ULID_A, f"{BAD}\n", tags=[f"role:{BAD}ROLE", "role:ok"])
    rules.run()
    assert world.node(ULID_A)["block_reason"] == "bad=2"         # the body and the tag
    assert world.store.roles_of(ULID_A) == {"ok"} and world.node(ULID_A)["role"] == "ok"


@pytest.mark.parametrize("body", [f"{BAD}\n", "plain\n"], ids=["already-blocked", "blocked-by-the-tags"])
def test_c925_b2_a_tags_only_change_stores_no_hitting_role_on_a_blocked_node(world, rules, body):
    world.put(ULID_A, body, tags=["role:ok"])
    rules.run()
    world.put(ULID_A, body, tags=[f"role:{BAD}ROLE", "role:ok"])      # same content: no show
    rules.run()
    assert world.shows() == 1 and world.node(ULID_A)["block_reason"] is not None
    assert world.store.roles_of(ULID_A) == {"ok"} and world.node(ULID_A)["role"] == "ok"


def test_c925_b2_a_new_role_is_dropped_when_it_cannot_be_scanned(world, rules):
    rules.set(R1, {"bad": BAD}, role_down=True)                # the whole-text scan works, the role scan fails
    world.put(ULID_A, f"{BAD}\n", tags=["role:ok"])
    rules.run()
    assert world.node(ULID_A)["block_reason"] == "bad=1"
    assert world.store.roles_of(ULID_A) == set() and world.node(ULID_A)["role"] is None


def test_c925_b2_a_normal_round_keeps_a_stored_role_without_scanning_it_again(world, rules):
    world.put(ULID_A, f"{BAD}\n", tags=["role:ok"])
    rules.run()
    rules.set(R1, {"bad": BAD}, role_down=True)                # no rev change: not a rescan
    rules.run()
    assert world.store.roles_of(ULID_A) == {"ok"}
