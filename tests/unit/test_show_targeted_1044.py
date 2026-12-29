import _guard  # noqa: F401
import os
import time

import pytest

from _deadline_744_world import calls, env, run, slow, world  # noqa: F401
from agora import backoff, cli, store


def _id(ulid: str) -> str:
    return f"agora:{ulid}"


def _rate_limited() -> store.RateLimited:
    """One open read window, as `Drive._run` raises it when Drive answers 429."""
    return store.RateLimited(backoff.Hold(next_retry_at=store.now() + 60, retry_after=60,
                                          consecutive=1, scope="ab12cd34"))


def test_c1_show_within_throttle_makes_zero_drive_calls(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    store.write_atomic(paths.state / "last-sync", str(store.now()))
    monkeypatch.setattr(store, "refresh_one", lambda *a, **kw: pytest.fail("refresh_one called"))
    code, out, err = run("show", "session", _id(ulid))
    assert code == 0


def test_c1_show_when_due_targets_single_ulid_without_recursive_list(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    old_ts = str(store.now() - 400)
    store.write_atomic(paths.state / "last-sync", old_ts)
    slow(monkeypatch, "sessions -R", 8)
    monkeypatch.setattr(store, "_spawn_background_sync", lambda p: True)
    (env / "calls.log").unlink(missing_ok=True)
    code, out, err = run("show", "session", _id(ulid))
    assert code == 0
    log = "\n".join(str(x) for x in calls(env))
    assert "-R" not in log
    assert f"sessions/{ulid}" in log
    assert (paths.state / "last-sync").read_text(encoding="utf-8") == old_ts


def test_c2_show_missing_local_id_fetches_only_that_ulid(world, env, monkeypatch, run):
    (ulid,) = world(1)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    store.write_atomic(paths.state / "last-sync", str(store.now()))
    monkeypatch.setattr(store, "_spawn_background_sync", lambda p: True)
    (env / "calls.log").unlink(missing_ok=True)
    code, out, err = run("show", "session", _id(ulid))
    assert code == 0
    assert _id(ulid) in out
    log = "\n".join(str(x) for x in calls(env))
    assert "-R" not in log
    assert f"sessions/{ulid}" in log


def test_c3_show_local_with_gone_returns_0_without_cloud_lost(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    store.write_atomic(paths.state / "last-sync", str(store.now() - 400))
    monkeypatch.setattr(store, "refresh_one", lambda p, idx, u, **kw: "gone")
    monkeypatch.setattr(store, "_spawn_background_sync", lambda p: True)
    code, out, err = run("show", "session", _id(ulid))
    assert code == 0
    assert "雲端已經沒有" not in err


def test_c3_show_absent_with_gone_or_unfinished_returns_1(world, env, monkeypatch, run):
    (ulid,) = world(1)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    store.write_atomic(paths.state / "last-sync", str(store.now()))
    monkeypatch.setattr(store, "refresh_one", lambda p, idx, u, **kw: "gone")
    code, out, err = run("show", "session", _id(ulid))
    assert code == 1 and "找不到" in err
    monkeypatch.setattr(store, "refresh_one", lambda p, idx, u, **kw: "unfinished")
    code, out, err = run("show", "session", _id(ulid))
    assert code == 1 and "還沒寫完" in err


def test_c3_show_absent_with_offline_returns_13(world, env, monkeypatch, run):
    (ulid,) = world(1)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    store.write_atomic(paths.state / "last-sync", str(store.now()))

    def fake_refresh(p, idx, u, **kw):
        cb = kw.get("on_failed")
        if cb:
            cb(store.StoreError("dial tcp: no such host", returncode=1))
        return "failed"

    monkeypatch.setattr(store, "refresh_one", fake_refresh)
    code, out, err = run("show", "session", _id(ulid))
    assert code == cli.EXIT_REMOTE_OFFLINE
    assert f"agora-remote-offline {_id(ulid)} rc=1" in err


def test_c3_show_absent_with_other_failure_returns_2(world, env, monkeypatch, run):
    (ulid,) = world(1)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    store.write_atomic(paths.state / "last-sync", str(store.now()))

    def fake_refresh(p, idx, u, **kw):
        cb = kw.get("on_failed")
        if cb:
            cb(store.StoreError("internal boom", returncode=1))
        return "failed"

    monkeypatch.setattr(store, "refresh_one", fake_refresh)
    code, out, err = run("show", "session", _id(ulid))
    assert code == 2 and out == ""


def test_c4_show_stale_and_never_synced_warnings(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(store, "refresh_one", lambda p, idx, u, **kw: "current")
    monkeypatch.setattr(store, "_spawn_background_sync", lambda p: True)

    # Never synced
    (paths.state / "last-sync").unlink(missing_ok=True)
    code, out, err = run("show", "session", _id(ulid))
    assert code == 0 and "從未完成過一輪完整同步" in err

    # Stale (> 3600 s)
    store.write_atomic(paths.state / "last-sync", str(store.now() - 7200))
    code, out, err = run("show", "session", _id(ulid))
    assert code == 0 and "上次完整同步在" in err

    # Fresh (<= 3600 s)
    store.write_atomic(paths.state / "last-sync", str(store.now() - 3000))
    code, out, err = run("show", "session", _id(ulid))
    assert code == 0 and "上次完整同步在" not in err and "從未完成過" not in err


def test_c5_offer_background_sync_throttle_and_inline(world, env, monkeypatch):
    world(1, local=True)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    store.write_atomic(paths.state / "last-sync", str(store.now() - 4000))
    spawned = []

    def fake_spawn(p):
        spawned.append(p)
        (p.state / "bg-sync-attempt").touch()
        return True

    monkeypatch.setattr(store, "_spawn_background_sync", fake_spawn)
    monkeypatch.setenv("AGORA_SYNC", "inline")
    assert store.offer_background_sync(paths) is False
    monkeypatch.delenv("AGORA_SYNC", raising=False)

    monkeypatch.setenv("AGORA_SYNC_THROTTLE_SECONDS", "600")
    assert store.background_sync_interval_seconds() == 600
    assert store.offer_background_sync(paths) is True
    assert store.offer_background_sync(paths) is False
    assert len(spawned) == 1

    # Move mtime back 500s (< 600s throttle): still blocked
    old = time.time() - 500
    os.utime(paths.state / "bg-sync-attempt", (old, old))
    assert store.offer_background_sync(paths) is False
    assert len(spawned) == 1


def test_c5_show_offline_does_not_offer_background_sync(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    store.write_atomic(paths.state / "last-sync", str(store.now() - 4000))
    spawned = []
    monkeypatch.setattr(store, "_spawn_background_sync", lambda p: (spawned.append(p), True)[1])

    def fake_refresh(p, idx, u, **kw):
        cb = kw.get("on_failed")
        if cb:
            cb(store.StoreError("dial tcp: no such host", returncode=1))
        return "failed"

    monkeypatch.setattr(store, "refresh_one", fake_refresh)
    code, out, err = run("show", "session", _id(ulid))
    assert code == 0
    assert spawned == []


def test_c5_search_strict_offers_background_sync_on_stop(world, env, monkeypatch, run):
    world(1, local=True)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    store.write_atomic(paths.state / "last-sync", str(store.now() - 4000))
    offered = []
    monkeypatch.setattr(store, "offer_background_sync", lambda p: (offered.append(p), True)[1])

    def boom(p, *a, **kw):
        raise store.DeadlineExceeded("timeout", op="sync", budget=60, elapsed=60)

    monkeypatch.setattr(store, "sync", boom)
    code, out, err = run("search", "session", "--strict")
    assert code == cli.EXIT_DEADLINE
    assert len(offered) == 1


def test_c5_search_strict_rate_limited_and_offline_do_not_offer_bg(world, env, monkeypatch, run):
    world(1, local=True)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    store.write_atomic(paths.state / "last-sync", str(store.now() - 4000))
    offered = []
    monkeypatch.setattr(store, "offer_background_sync", lambda p: (offered.append(p), True)[1])

    # Offline StoreError: does not offer background sync
    def offline(p, *a, **kw):
        raise store.StoreError("dial tcp: no such host", returncode=1)

    monkeypatch.setattr(store, "sync", offline)
    code, out, err = run("search", "session", "--strict")
    assert code == 2
    assert offered == []

    # Non-offline StoreError: offers background sync
    def other(p, *a, **kw):
        raise store.StoreError("internal boom", returncode=1)

    monkeypatch.setattr(store, "sync", other)
    code, out, err = run("search", "session", "--strict")
    assert code == 2
    assert len(offered) == 1


def test_c3_show_empty_absent_returns_2_and_offline_local_returns_0(world, env, monkeypatch, run):
    (ulid,) = world(1)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    store.write_atomic(paths.state / "last-sync", str(store.now()))
    monkeypatch.setattr(store, "refresh_one", lambda p, idx, u, **kw: "empty")
    code, out, err = run("show", "session", _id(ulid))
    assert code == 2

    (ulid2,) = world(1, local=True)
    def offline_refresh(p, idx, u, **kw):
        cb = kw.get("on_failed")
        if cb:
            cb(store.StoreError("dial tcp: no such host", returncode=1))
        return "failed"

    monkeypatch.setattr(store, "refresh_one", offline_refresh)
    code, out, err = run("show", "session", _id(ulid2))
    assert code == 0 and "連不上 Drive" in err


def test_c3_show_real_fake_rclone_offline_absent_returns_13(world, env, monkeypatch, run):
    (ulid,) = world(1)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", "dial tcp: lookup www.googleapis.com: no such host")
    code, out, err = run("show", "session", _id(ulid))
    assert code == cli.EXIT_REMOTE_OFFLINE
    assert f"agora-remote-offline {_id(ulid)}" in err


def test_c5_offer_background_sync_respects_inflight_busy(world, env, monkeypatch):
    world(1, local=True)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    store.write_atomic(paths.state / "last-sync", str(store.now() - 4000))
    from contextlib import contextmanager

    @contextmanager
    def busy(_state):
        yield "busy"

    monkeypatch.setattr(store.inflight, "hold", busy)
    monkeypatch.setattr(store, "_spawn_background_sync", lambda p: pytest.fail("should not spawn"))
    assert store.offer_background_sync(paths) is False


# ---- C-5: the four `show` shapes that must not start a round, and the one that must -------------

def _due(paths, seconds_ago: int = 4000) -> None:
    """`last-sync` old enough to be due (and past `BACKGROUND_MAX_AGE_S`, so the warning says so)."""
    paths.state.mkdir(parents=True, exist_ok=True)
    store.write_atomic(paths.state / "last-sync", str(store.now() - seconds_ago))


@pytest.fixture
def background(monkeypatch):
    """The child is allowed at all: the unit-test default (`AGORA_SYNC=inline`) is taken away."""
    monkeypatch.delenv("AGORA_SYNC", raising=False)


def _a_spawn(spawned: list):
    def fake(p):
        spawned.append(p)
        (p.state / "bg-sync-attempt").touch()
        return True
    return fake


def test_c5_a_due_show_that_answers_starts_exactly_one_background_round(world, env, monkeypatch, run, background):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    _due(paths)
    spawned = []
    monkeypatch.setattr(store, "_spawn_background_sync", _a_spawn(spawned))
    code, out, err = run("show", "session", _id(ulid))
    assert code == 0 and ulid in out
    assert len(spawned) == 1 and spawned[0] == paths, "one whole round, handed this machine's paths"
    assert (paths.state / "bg-sync-attempt").exists()
    assert "已在背景啟動同步" in err


def test_c5_a_due_show_inside_the_retry_window_starts_nothing(world, env, monkeypatch, run, background):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    _due(paths)
    spawned = []
    monkeypatch.setattr(store, "_spawn_background_sync", _a_spawn(spawned))
    monkeypatch.setenv("AGORA_SYNC_THROTTLE_SECONDS", "600")
    (paths.state / "bg-sync-attempt").touch()          # an attempt just now: inside max(60, 600)
    code, out, err = run("show", "session", _id(ulid))
    assert code == 0 and ulid in out
    assert spawned == []
    assert "可在前景跑完整輪" in err, "no round was handed over, so the warning names the foreground way"


def test_c5_a_due_show_with_inline_starts_nothing(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    _due(paths)
    monkeypatch.setenv("AGORA_SYNC", "inline")
    monkeypatch.setattr(store, "_spawn_background_sync", lambda p: pytest.fail("inline must not start a child"))
    code, out, err = run("show", "session", _id(ulid))
    assert code == 0 and ulid in out
    assert not (paths.state / "bg-sync-attempt").exists()


def test_c5_a_due_show_with_no_sync_starts_nothing(world, env, monkeypatch, run, background):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    _due(paths)
    monkeypatch.setattr(store, "_spawn_background_sync", lambda p: pytest.fail("--no-sync must not start a child"))
    code, out, err = run("show", "session", _id(ulid), "--no-sync")
    assert code == 0 and ulid in out
    assert not (paths.state / "bg-sync-attempt").exists()


def test_c5_a_due_show_under_a_rate_limit_starts_nothing(world, env, monkeypatch, run, background):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    _due(paths)
    monkeypatch.setattr(store, "_spawn_background_sync", lambda p: pytest.fail("a rate limit must not start a child"))

    def limited(p, idx, u, **kw):
        raise _rate_limited()

    monkeypatch.setattr(store, "refresh_one", limited)
    code, out, err = run("show", "session", _id(ulid))
    assert code == 0 and ulid in out, "the local copy is the answer"
    assert "遠端限流中，顯示的是本機的版本" in err
    assert not (paths.state / "bg-sync-attempt").exists()


def test_c5_a_due_show_that_runs_out_of_budget_starts_nothing(world, env, monkeypatch, run, background):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    _due(paths)
    monkeypatch.setattr(store, "_spawn_background_sync", lambda p: pytest.fail("a deadline must not start a child"))

    def expired(p, idx, u, **kw):
        raise store.DeadlineExceeded("timeout", op="look", budget=1, elapsed=1)

    monkeypatch.setattr(store, "refresh_one", expired)
    code, out, err = run("show", "session", _id(ulid))
    assert code == 0 and ulid in out
    assert "同步超過期限，顯示的是本機的版本" in err
    assert not (paths.state / "bg-sync-attempt").exists()


def test_c3_show_rate_limited_without_a_local_copy_is_12_with_the_line(world, env, monkeypatch, run, background):
    (ulid,) = world(1)                                 # on Drive, never pulled here
    paths = store.Paths.from_env()
    _due(paths)
    monkeypatch.setattr(store, "_spawn_background_sync", lambda p: pytest.fail("a rate limit must not start a child"))

    def limited(p, idx, u, **kw):
        raise _rate_limited()

    monkeypatch.setattr(store, "refresh_one", limited)
    code, out, err = run("show", "session", _id(ulid))
    assert code == cli.EXIT_RATE_LIMITED == 12 and out == ""
    assert "遠端限流中，本機也沒有" in err
    assert [l for l in err.splitlines() if l.startswith("agora-rate-limited show ")], err


def test_c5_sync_or_defer_uses_the_throttle_as_its_retry_window(world, env, monkeypatch, background):
    """`_sync_or_defer` and `offer_background_sync` share one interval (#1044 C-5)."""
    world(1, local=True)
    paths = store.Paths.from_env()
    _due(paths, 600)                       # due for the 600 s throttle, and inside BACKGROUND_MAX_AGE_S
    spawned = []
    monkeypatch.setattr(store, "_spawn_background_sync", _a_spawn(spawned))
    monkeypatch.setenv("AGORA_SYNC_THROTTLE_SECONDS", "600")
    assert store.background_sync_interval_seconds() == 600
    attempt = paths.state / "bg-sync-attempt"
    attempt.touch()
    old = time.time() - 500
    os.utime(attempt, (old, old))
    store._sync_or_defer(paths, lambda s: None)
    assert spawned == [], "500 s after the last attempt is inside the 600 s window"
    old = time.time() - 601
    os.utime(attempt, (old, old))
    store._sync_or_defer(paths, lambda s: None)
    assert len(spawned) == 1, "601 s is past it"


def test_c5_sync_or_defer_stops_at_the_interval_and_spawns_after_it(world, env, monkeypatch, background):
    """The default interval is the 300 s throttle, not the bare 60 s retry constant."""
    world(1, local=True)
    paths = store.Paths.from_env()
    _due(paths, 300)                       # due for the default 300 s throttle, inside BACKGROUND_MAX_AGE_S
    spawned = []
    monkeypatch.setattr(store, "_spawn_background_sync", _a_spawn(spawned))
    attempt = paths.state / "bg-sync-attempt"
    attempt.touch()
    old = time.time() - store.BG_SYNC_RETRY_S - 5
    os.utime(attempt, (old, old))
    store._sync_or_defer(paths, lambda s: None)
    assert spawned == [], "65 s is inside the 300 s throttle"
    old = time.time() - store.SYNC_THROTTLE_S - 5
    os.utime(attempt, (old, old))
    store._sync_or_defer(paths, lambda s: None)
    assert len(spawned) == 1
