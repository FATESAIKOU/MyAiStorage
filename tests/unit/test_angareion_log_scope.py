"""#1090: `angareion log` reads from a lower bound, and the mirror remembers how far back it reaches.

The real `GitHubIssuesBackend` talks to a fake GitHub (`SimGitHub`) that behaves the
parts `log` relies on: `since` filters on the last edit, 100 comments per page with a
Link to the next page, ETag and 304, and a refusal (403) for chosen pages. Every
request is recorded, so each test counts them. No sleeping, no network; the clock is
fixed by patching the client's `datetime`.

Contracts C-1..C-15 are listed in the issue's design (#1090 §4).
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import hashlib
import json
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import pytest

from _angareion_fakes import FakeGit, backends_json
from _aicomm_fakes import aicomm_world as world  # noqa: F401  (the fixture the imported backfill tests use)
from test_aicomm_backfill import IDS, outbox, put, run as backfill_run, calls as backfill_calls  # noqa: F401
from angareion import client as client_module
from angareion.backend import parse_backend_time
from angareion.channel_config import BACKENDS_PATH, CHANNELS_PATH, ChannelStore
from angareion.cli import main
from angareion.config import Config, save_config
from angareion.github import GitHubIssuesBackend
from angareion.log_cache import LogCache, log_cache_path
from angareion.messages import Message, serialize_message
from angareion.registry import FakeRegistryClient
from angareion.state import FileETagCache
from angareion.transport import HttpResponse
from pmo import adapters as pmo_adapters

TOKEN = "gh" + "p_FAKE_LOG_SCOPE_TOKEN_1090"
IDENTITY = "myaistorage-impl-w1-13"
PM = "myaistorage-pm-w1"
OWNER_REPO = "owner/repo"
API = "https://api.github.com/repos/owner/repo/issues/{}/comments"

NOW = datetime(2027, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
WINDOW_START = "2026-12-29T12:00:00Z"  # NOW - 72 hours
WINDOW_REQUEST = "2026-12-29T11:59:00Z"  # the listing asks from one minute earlier
CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


class FixedDatetime(datetime):
    """Stands in for `datetime` in the client: `now()` is always NOW."""

    @classmethod
    def now(cls, tz=None):
        return NOW if tz is None else NOW.astimezone(tz)


def stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def at(text: str) -> datetime:
    return parse_backend_time(text)


def ulid_at(moment: datetime, seq: int) -> str:
    """A ULID whose time prefix is `moment` (as a sender's clock would write it) and whose tail is `seq`."""
    ms = int((moment - EPOCH).total_seconds() * 1000)
    head = "".join(CROCKFORD[(ms >> (5 * i)) & 31] for i in range(9, -1, -1))
    return head + f"{seq:016d}"


class SimGitHub:
    """The comment listing of GitHub, as `log` uses it (see the module docstring)."""

    def __init__(self) -> None:
        self.comments: dict[int, dict[int, dict]] = {}
        self.requests: list[dict] = []
        self.refuse: set[tuple[int, int]] = set()

    def add(self, issue: int, seq: int, created: str, content: str, *, updated: str | None = None) -> str:
        message_id = ulid_at(at(created), seq)
        message = Message(from_=PM, to=IDENTITY, channel="x", content=content, id=message_id, at=created)
        self.comments.setdefault(issue, {})[seq] = {
            "id": seq,
            "body": serialize_message(message),
            "created_at": created,
            "updated_at": updated or created,
            "html_url": f"https://github.com/owner/repo/issues/{issue}#issuecomment-{seq}",
        }
        return message_id

    def edit(self, issue: int, seq: int, content: str, updated: str) -> None:
        row = self.comments[issue][seq]
        message = Message(from_=PM, to=IDENTITY, channel="x", content=content, id=ulid_at(at(row["created_at"]), seq), at=row["created_at"])
        row["body"] = serialize_message(message)
        row["updated_at"] = updated

    def since_of(self, issue: int | None = None) -> list[str | None]:
        return [r["since"] for r in self.requests if issue is None or r["issue"] == issue]

    def request(self, method, url, headers=None, body=None, timeout=None):
        parts = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qs(parts.query)
        issue = int(parts.path.split("/issues/")[1].split("/")[0])
        page = int(query.get("page", ["1"])[0])
        since = query.get("since", [None])[0]
        record = {"issue": issue, "page": page, "since": since, "status": None}
        self.requests.append(record)
        if (issue, page) in self.refuse:
            record["status"] = 403
            return HttpResponse(403, {}, b'{"message": "Resource not accessible by integration"}')
        rows = [row for _, row in sorted(self.comments.get(issue, {}).items())]
        if since is not None:
            floor = at(since)
            rows = [row for row in rows if at(row["updated_at"]) >= floor]
        chunk = rows[(page - 1) * 100: page * 100]
        payload = json.dumps(chunk).encode("utf-8")
        etag = '"' + hashlib.sha1(url.encode() + payload).hexdigest()[:16] + '"'
        response_headers = {"etag": etag}
        if page * 100 < len(rows):
            next_query = dict(query, page=[str(page + 1)])
            next_url = f"{parts.scheme}://{parts.netloc}{parts.path}?" + urllib.parse.urlencode(
                {k: v[0] for k, v in next_query.items()})
            response_headers["link"] = f'<{next_url}>; rel="next"'
        if (headers or {}).get("If-None-Match") == etag:
            record["status"] = 304
            return HttpResponse(304, {"etag": etag}, b"")
        record["status"] = 200
        return HttpResponse(200, response_headers, payload)


@dataclass
class Env:
    backend: GitHubIssuesBackend
    store: ChannelStore
    registry: FakeRegistryClient
    sim: SimGitHub
    state_dir: object
    config_file: object
    token_file: object
    monkeypatch: object
    channels: dict = field(default_factory=dict)


def channels_text(channels: dict) -> str:
    """channels.json for {name: (issue, retired-pages)}; a retired page is (issue, until)."""
    entries = {}
    for name, (issue, retired) in channels.items():
        entry = {"backend": "github-main", "issue": issue}
        if retired:
            entry["retired"] = [{"issue": number, "until": until} for number, until in retired]
        entries[name] = entry
    return json.dumps({"channels": entries, "version": 1}, indent=2, sort_keys=True) + "\n"


@pytest.fixture
def fixed_now(monkeypatch):
    monkeypatch.setattr(client_module, "datetime", FixedDatetime)
    return NOW


@pytest.fixture
def sim():
    return SimGitHub()


def make_env(tmp_path, name, sim, channels, monkeypatch):
    root = tmp_path / name
    clone = root / "clone"
    clone.mkdir(parents=True)
    state_dir = root / "state"
    token_file = root / "token"
    token_file.write_text(TOKEN + "\n", encoding="utf-8")
    token_file.chmod(0o600)
    config_file = root / "config.json"
    config = Config(
        identity=IDENTITY,
        config_dir=clone,
        registry_repo="owner/MyAiStorage",
        registry_issue=77,
        token_file=token_file,
        state_dir=state_dir,
        config_file=config_file,
    )
    save_config(config, config_file)
    git = FakeGit(
        {
            f"origin/main:{CHANNELS_PATH}": channels_text(channels),
            f"origin/main:{BACKENDS_PATH}": backends_json({"github-main": ("github", OWNER_REPO)}),
        },
        fetch_head_mtime=1000.0,
    )
    store = ChannelStore(clone, git=git, interval=0)
    backend = GitHubIssuesBackend(store, token=TOKEN, transport=sim, etag_cache=FileETagCache(state_dir, IDENTITY))
    return Env(backend=backend, store=store, registry=FakeRegistryClient(), sim=sim, state_dir=state_dir,
               config_file=config_file, token_file=token_file, monkeypatch=monkeypatch, channels=channels)


def seed_base(sim: SimGitHub) -> None:
    """A (alpha, issue 10): 250 old messages and 2 new ones. B (beta, 11): 1 new. C (gamma, 12): 1 old."""
    for i in range(250):
        sim.add(10, i + 1, stamp(at("2026-12-01T00:00:00Z") + timedelta(minutes=i)), f"old {i}")
    sim.add(10, 1001, "2026-12-31T23:00:00Z", "new a1")
    sim.add(10, 1002, "2026-12-31T23:30:00Z", "new a2")
    sim.add(11, 2001, "2026-12-31T22:00:00Z", "new b1")
    sim.add(12, 3001, "2026-11-20T08:00:00Z", "old c1")


BASE_CHANNELS = {"alpha": (10, []), "beta": (11, []), "gamma": (12, [])}
ALL_BASE_MESSAGES = 254  # A: 252, B: 1, C: 1


def run_log(env: Env, capsys, *args):
    env.monkeypatch.setenv("ANGAREION_CONFIG", str(env.config_file))
    env.monkeypatch.setenv("ANGAREION_STATE_DIR", str(env.state_dir))
    env.monkeypatch.setenv("ANGAREION_TOKEN_FILE", str(env.token_file))
    env.sim.requests.clear()
    rc = main(["log", *args], backend=env.backend, store=env.store, registry=env.registry, transport=env.sim)
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def ids_of(out: str) -> list[str]:
    return [m["id"] for m in json.loads(out)]


def all_ids(env: Env, capsys) -> list[str]:
    rc, out, _ = run_log(env, capsys, "--all", "--json")
    assert rc == 0
    return ids_of(out)


@pytest.fixture
def base_env(tmp_path, sim, fixed_now, monkeypatch):
    seed_base(sim)
    return lambda name="a", channels=BASE_CHANNELS: make_env(tmp_path, name, sim, channels, monkeypatch)


# ---------------------------------------------------------------- C-1: a cold cache asks for the window


def test_c1_cold_since_asks_with_since_three_times_and_all_five(base_env, sim, capsys):
    env = base_env("cold-since")
    rc, out, _ = run_log(env, capsys, "--since", WINDOW_START, "--json")
    assert rc == 0
    assert len(sim.requests) == 3
    assert all(since is not None for since in sim.since_of())

    env_all = base_env("cold-all")
    rc, _, _ = run_log(env_all, capsys, "--all", "--json")
    assert rc == 0
    assert len(sim.requests) == 5  # A: 252 messages = 3 pages; B and C: 1 page each
    assert all(since is None for since in sim.since_of())


# ---------------------------------------------------------------- C-2: no range reads the last 72 hours and says so


def test_c2_no_range_reads_72_hours_prints_the_start_and_keeps_the_format(base_env, sim, capsys):
    env = base_env()
    rc, out, err = run_log(env, capsys, "--json")
    assert rc == 0
    assert set(sim.since_of()) == {WINDOW_REQUEST}
    assert sorted(ids_of(out)) == sorted([ulid_at(at("2026-12-31T23:00:00Z"), 1001),
                                          ulid_at(at("2026-12-31T23:30:00Z"), 1002),
                                          ulid_at(at("2026-12-31T22:00:00Z"), 2001)])
    assert err == ("Notice: only messages since " + WINDOW_START
                   + " were searched; older: --since <time> or --all\n")
    rc, text, _ = run_log(env, capsys, "--channel", "beta")
    assert rc == 0
    assert "new b1" in text and "old" not in text


# ---------------------------------------------------------------- C-3: --all is everything, and excludes --since


def test_c3_all_has_no_since_and_no_notice_and_all_with_since_is_refused(base_env, sim, capsys):
    env = base_env()
    rc, out, err = run_log(env, capsys, "--all", "--json")
    assert rc == 0
    assert set(sim.since_of()) == {None}
    assert err == ""
    assert len(ids_of(out)) == ALL_BASE_MESSAGES

    rc, out, err = run_log(env, capsys, "--all", "--since", WINDOW_START, "--json")
    assert rc == 1
    assert sim.requests == []
    assert "mutually exclusive" in err


# ---------------------------------------------------------------- C-4: a narrow read then --all gives what --all gives alone


def test_c4_narrow_then_wide_prints_the_same_as_wide_alone(base_env, capsys):
    narrow_then_wide = base_env("narrow-first")
    run_log(narrow_then_wide, capsys, "--since", "2026-12-30T00:00:00Z", "--json")
    _, wide_after_narrow, _ = run_log(narrow_then_wide, capsys, "--all", "--json")

    wide_alone = base_env("wide-alone")
    _, wide_only, _ = run_log(wide_alone, capsys, "--all", "--json")
    assert wide_after_narrow == wide_only


# ---------------------------------------------------------------- C-5: a wide read then a narrow one only asks for increments


def test_c5_wide_then_narrow_only_sends_incremental_requests(base_env, sim, capsys):
    env = base_env()
    run_log(env, capsys, "--all", "--json")
    rc, out, _ = run_log(env, capsys, "--since", "2026-12-30T00:00:00Z", "--json")
    assert rc == 0
    assert len(sim.requests) == 3  # one per channel, no full relisting
    assert sim.since_of(10) == ["2026-12-31T23:29:00Z"]  # alpha's last comment (23:30) less a minute
    assert sorted(ids_of(out)) == sorted([ulid_at(at("2026-12-31T23:00:00Z"), 1001),
                                          ulid_at(at("2026-12-31T23:30:00Z"), 1002),
                                          ulid_at(at("2026-12-31T22:00:00Z"), 2001)])


# ---------------------------------------------------------------- C-6: a version 3 mirror is complete; it is read as such


def test_c6_a_version_3_mirror_is_read_as_complete_and_rewritten_as_4(base_env, sim, capsys):
    env = base_env()
    run_log(env, capsys, "--all", "--json")
    for channel in ("alpha", "beta", "gamma"):
        path = log_cache_path(env.state_dir, IDENTITY, channel)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["version"] = 3
        for state in data["pages"].values():
            state.pop("covered_since", None)
        path.write_text(json.dumps(data), encoding="utf-8")

    rc, out, _ = run_log(env, capsys, "--all", "--json")
    assert rc == 0
    assert len(sim.requests) == 3  # incremental: nothing relisted
    assert all(since is not None for since in sim.since_of())
    assert len(ids_of(out)) == ALL_BASE_MESSAGES
    for channel in ("alpha", "beta", "gamma"):
        assert json.loads(log_cache_path(env.state_dir, IDENTITY, channel).read_text(encoding="utf-8"))["version"] == 4


# ---------------------------------------------------------------- C-7: an empty page remembers how far it reaches


def test_c7_a_page_with_nothing_in_range_asks_from_its_covered_time_again(base_env, sim, capsys):
    env = base_env()
    run_log(env, capsys, "--since", "2026-12-30T00:00:00Z", "--channel", "gamma", "--json")
    first = sim.since_of()
    assert first == ["2026-12-29T23:59:00Z"]
    run_log(env, capsys, "--since", "2026-12-30T00:00:00Z", "--channel", "gamma", "--json")
    assert sim.since_of() == ["2026-12-29T23:59:00Z"]  # covered_since minus a minute, not a full relisting


# ---------------------------------------------------------------- C-8: an old comment edited lately stays out of the window


def test_c8_an_edited_old_comment_is_left_out_of_the_window_and_does_not_move_coverage(base_env, sim, capsys):
    env = base_env()
    run_log(env, capsys, "--json")
    sim.edit(10, 1, "EDITED", "2026-12-31T23:45:00Z")  # old comment (created 2026-12-01), edited just now

    rc, out, _ = run_log(env, capsys, "--json")
    assert rc == 0
    assert "EDITED" not in out
    state = json.loads(log_cache_path(env.state_dir, IDENTITY, "alpha").read_text(encoding="utf-8"))["pages"]["10"]
    assert state["covered_since"] == WINDOW_START  # coverage comes from the request, not from the mirror

    rc, out, _ = run_log(env, capsys, "--all", "--json")
    listed = json.loads(out)
    assert len(listed) == ALL_BASE_MESSAGES
    assert any(m["content"] == "EDITED" for m in listed)


# ---------------------------------------------------------------- C-9: a window around an anchor prints what --all prints


def test_c9_around_from_a_cold_cache_equals_around_from_a_warm_full_cache(base_env, sim, capsys):
    anchor = ulid_at(at("2026-12-31T23:30:00Z"), 1002)
    cold = base_env("around-cold")
    rc, cold_out, _ = run_log(cold, capsys, "--around", anchor, "--before", "300", "--json")

    warm = base_env("around-warm")  # this mirror already holds the whole channel
    run_log(warm, capsys, "--all", "--json")
    rc_warm, warm_out, _ = run_log(warm, capsys, "--around", anchor, "--before", "300", "--json")
    assert rc == 0 and rc_warm == 0
    assert cold_out == warm_out
    assert ids_of(cold_out) == [ulid_at(at("2026-12-31T23:00:00Z"), 1001), anchor]


# ---------------------------------------------------------------- C-10: the anchor sets the start


def test_c10_an_anchor_older_than_72_hours_is_found_without_since(base_env, capsys):
    env = base_env()
    old_anchor = ulid_at(at("2026-12-01T00:00:00Z"), 1)
    rc, out, err = run_log(env, capsys, "--around", old_anchor, "--json")
    assert rc == 0, err
    assert ids_of(out) == [old_anchor]


def test_c10_an_anchor_before_since_is_still_located(base_env, capsys):
    env = base_env()
    old_anchor = ulid_at(at("2026-12-01T00:00:00Z"), 1)
    rc, out, err = run_log(env, capsys, "--around", old_anchor, "--since", "2026-12-30T00:00:00Z", "--json")
    assert rc == 0, err  # located (then --since keeps nothing of it)
    assert ids_of(out) == []


def test_c10_a_missing_anchor_says_since_when_a_start_was_chosen_and_not_with_all(base_env, capsys):
    env = base_env()
    missing = ulid_at(at("2026-12-01T00:00:00Z"), 999999)
    rc, _, err = run_log(env, capsys, "--around", missing, "--json")
    assert rc == 1
    assert "not found since 2026-11-28T00:00:00Z" in err  # the anchor's own time (2026-12-01) less 72 hours
    assert "try --all" in err

    rc, _, err = run_log(env, capsys, "--around", missing, "--all", "--json")
    assert rc == 1
    assert "not found" in err
    assert "since" not in err


# ---------------------------------------------------------------- C-11: a refused page keeps the pages before it


def test_c11_a_refusal_on_the_second_page_keeps_the_first_and_the_rerun_is_incremental(tmp_path, sim, fixed_now, capsys, monkeypatch):
    sim.add(9, 901, "2026-10-01T00:00:00Z", "retired page")
    sim.add(13, 1301, "2026-12-31T10:00:00Z", "current page")
    env = make_env(tmp_path, "refused", sim, {"delta": (13, [(9, "2026-11-01T00:00:00Z")])}, monkeypatch)

    sim.refuse.add((13, 1))
    rc, out, err = run_log(env, capsys, "--all", "--json")
    assert rc == 2
    assert out == ""
    assert 9 in [r["issue"] for r in sim.requests]

    sim.refuse.clear()
    rc, out, _ = run_log(env, capsys, "--all", "--json")
    assert rc == 0
    assert sim.since_of(9) != [] and sim.since_of(9)[0] is not None  # the retired page is asked from its saved time
    assert sorted(ids_of(out)) == sorted([ulid_at(at("2026-12-31T10:00:00Z"), 1301), ulid_at(at("2026-10-01T00:00:00Z"), 901)])


# ---------------------------------------------------------------- C-12: retired pages past their grace are not asked for by default


def test_c12_a_retired_page_past_its_grace_is_not_read_by_default_and_is_read_by_all(tmp_path, sim, fixed_now, capsys, monkeypatch):
    sim.add(9, 901, "2026-10-01T00:00:00Z", "very old page")
    sim.add(13, 1301, "2026-12-31T10:00:00Z", "current")
    sim.add(15, 1501, "2026-12-29T18:00:00Z", "inside grace")
    sim.add(14, 1401, "2026-12-31T09:00:00Z", "echo current")
    channels = {"delta": (13, [(9, "2026-11-01T00:00:00Z")]), "echo": (14, [(15, "2026-12-30T00:00:00Z")])}
    env = make_env(tmp_path, "grace", sim, channels, monkeypatch)

    rc, out, _ = run_log(env, capsys, "--json")
    assert rc == 0
    assert 9 not in [r["issue"] for r in sim.requests]  # until + 48h is before the window start
    assert 15 in [r["issue"] for r in sim.requests]  # until + 48h is after it: still read
    assert ulid_at(at("2026-10-01T00:00:00Z"), 901) not in ids_of(out)

    rc, out, _ = run_log(env, capsys, "--all", "--json")
    assert rc == 0
    assert 9 in [r["issue"] for r in sim.requests]
    assert ulid_at(at("2026-10-01T00:00:00Z"), 901) in ids_of(out)

    run_log(env, capsys, "--json")
    assert 9 not in [r["issue"] for r in sim.requests]


# ---------------------------------------------------------------- C-13: the PMO adapter asks for everything when it gives no since


def test_c13_the_pmo_log_adds_all_without_since_and_not_with_it(monkeypatch):
    seen: list[list[str]] = []

    def fake_run(args, *rest, **kwargs):
        seen.append(list(args))
        return "[]"

    monkeypatch.setattr(pmo_adapters, "_run", fake_run)
    adapter = pmo_adapters.Angareion()
    adapter.log(channel="alpha")
    adapter.log(channel="alpha", since="2026-12-28T00:00:00Z")
    assert "--all" in seen[0] and "--since" not in seen[0]
    assert "--since" in seen[1] and "--all" not in seen[1]


# ---------------------------------------------------------------- C-14: the backfill hint reads from before the named id


def test_c14_the_backfill_hint_asks_for_all_messages(world, outbox, monkeypatch, capsys):  # noqa: F811
    message_id = IDS[0]
    put(outbox, message_id, status="claimed")
    monkeypatch.setenv("FAKE_ANG_LOG_OUT", json.dumps([{"attachments": [{"name": "direct", "ref": message_id}]}]))
    backfill_run(world, monkeypatch, capsys, (message_id,))
    (log,) = backfill_calls(world, "log")
    assert "--all" in log["argv"]
    assert not any(arg.startswith("--since") for arg in log["argv"])


# ---------------------------------------------------------------- C-15: a partial log does not shrink what decision reads


def test_c15_a_partial_read_does_not_shrink_what_the_decision_path_reads(base_env, capsys):
    env = base_env()
    cache = LogCache(env.state_dir, IDENTITY)
    entity = env.store.entity_for("alpha")
    narrow = cache.sync(env.backend, entity, since=NOW - timedelta(hours=72))
    assert len(narrow) == 2
    full = cache.sync(env.backend, entity)  # the decision path passes no lower bound
    assert len(full) == 252


# ---------------------------------------------------------------- review 中1: a narrow read, then a further-back one


def test_mid1_narrow_then_further_back_returns_every_message_in_the_further_range(base_env, capsys):
    env = base_env("narrow-then-back")
    run_log(env, capsys, "--since", "2026-12-30T00:00:00Z", "--json")
    rc, out, _ = run_log(env, capsys, "--since", "2026-12-01T00:00:00Z", "--json")
    assert rc == 0
    fresh = base_env("fresh-back")
    _, fresh_out, _ = run_log(fresh, capsys, "--since", "2026-12-01T00:00:00Z", "--json")
    assert sorted(ids_of(out)) == sorted(ids_of(fresh_out))
    assert len(ids_of(out)) == 253  # A: 250 old (from 12-01) + 2 new; B: 1 new; C (11-20) is out of range


# ---------------------------------------------------------------- review 中2: a retired page inside its grace period


def test_mid2_a_retired_page_inside_its_grace_is_read_from_the_window_start(tmp_path, sim, fixed_now, capsys, monkeypatch):
    sim.add(13, 1301, "2026-12-31T10:00:00Z", "current")
    late = sim.add(9, 901, "2026-12-29T18:00:00Z", "written late to the old page")
    # until (12-28) is before the window start (12-29 12:00), but until + 48h (12-30) is after it.
    env = make_env(tmp_path, "mid2", sim, {"delta": (13, [(9, "2026-12-28T00:00:00Z")])}, monkeypatch)
    rc, out, err = run_log(env, capsys, "--since", "2026-12-29T12:00:00Z", "--json")
    assert rc == 0, err
    assert 9 in [r["issue"] for r in sim.requests]
    assert late in ids_of(out)


# ---------------------------------------------------------------- review 中3: --until alone


def test_mid3_until_alone_reads_the_72_hours_before_it(base_env, sim, capsys):
    env = base_env("until-alone")
    early = sim.add(10, 5001, "2026-10-30T12:00:00Z", "three days before the bound")
    rc, out, err = run_log(env, capsys, "--until", "2026-11-01T00:00:00Z", "--channel", "alpha", "--json")
    assert rc == 0, err
    assert early in ids_of(out)
    assert set(sim.since_of()) == {"2026-10-28T23:59:00Z"}  # until (11-01) minus 72 hours, less the minute


# ---------------------------------------------------------------- review 中4: --around with a further-back --since


def test_mid4_an_anchor_with_an_earlier_since_reaches_more_than_an_hour_before_it(base_env, sim, capsys):
    env = base_env("anchor-since")
    mid = sim.add(10, 1000, "2026-12-31T20:00:00Z", "three and a half hours before the anchor")
    anchor = ulid_at(at("2026-12-31T23:30:00Z"), 1002)
    rc, out, err = run_log(env, capsys, "--around", anchor, "--before", "300", "--since", "2026-12-30T00:00:00Z",
                           "--channel", "alpha", "--json")
    assert rc == 0, err
    assert mid in ids_of(out)


# ---------------------------------------------------------------- review 低8: the anchor query prints the Notice


def test_low8_an_around_query_prints_the_notice_with_its_start(base_env, capsys):
    env = base_env("around-notice")
    anchor = ulid_at(at("2026-12-31T23:30:00Z"), 1002)
    rc, out, err = run_log(env, capsys, "--around", anchor, "--json")
    assert rc == 0, err
    assert err == ("Notice: only messages since 2026-12-28T23:30:00Z were searched; "
                   "older: --since <time> or --all\n")


# ---------------------------------------------------------------- review 低7: starts before 1970 mean no lower bound


def test_low7_since_before_1970_reads_everything_and_exits_0(base_env, sim, capsys):
    env = base_env("since-ancient")
    rc, out, err = run_log(env, capsys, "--since", "0001-01-01T00:00:00Z", "--json")
    assert rc == 0, err
    assert "Traceback" not in err
    assert set(sim.since_of()) == {None}
    assert len(ids_of(out)) == ALL_BASE_MESSAGES


def test_low7_until_before_1970_does_not_overflow_and_exits_0(base_env, capsys):
    env = base_env("until-ancient")
    rc, out, err = run_log(env, capsys, "--until", "0001-01-02T00:00:00Z", "--json")
    assert rc == 0, err
    assert "Traceback" not in err
    assert ids_of(out) == []
