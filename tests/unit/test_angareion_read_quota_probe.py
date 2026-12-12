# #767 查因：假後端計請求數的量測腳本（唯讀探針；表格用 `pytest -s` 印出）。
# 不連真 GitHub；狀態都在 isolated_home 的暫存目錄。

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

from datetime import datetime, timedelta, timezone

import pytest

from _angareion_fakes import StaticResolver
from angareion.backend import Entity, RetiredPage, Target
from angareion.client import Angareion
from angareion.github import GitHubIssuesBackend
from angareion.messages import Message
from angareion.state import CursorStore, FileETagCache, ReadValidatorCache, read_validator_file_path
from angareion.transport import HttpResponse
from test_angareion_paged_read import GitHubListing, PM, REPO

ME = "mylinuxpool-impl-w1-1"
BASE = datetime(2026, 11, 25, 10, tzinfo=timezone.utc)


def at(minutes: float) -> str:
    return (BASE + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Counting(GitHubListing):
    def __init__(self) -> None:
        super().__init__()
        self.statuses: list[int] = []

    def request(self, method, url, headers=None, body=None, timeout=None) -> HttpResponse:
        resp = super().request(method, url, headers=headers, body=body, timeout=timeout)
        self.statuses.append(resp.status)
        return resp

    def mark(self) -> int:
        return len(self.statuses)

    def since(self, mark: int) -> tuple[int, int]:
        got = self.statuses[mark:]
        return len(got), sum(1 for s in got if s == 304)


class World:
    def __init__(self, tmp_path, entities: list[Entity], identity: str = ME) -> None:
        self.state = tmp_path / "state"
        self.identity = identity
        self.net = Counting()
        resolver = StaticResolver(entities)
        self.etags = FileETagCache(self.state, identity)
        self.validators = ReadValidatorCache(path=read_validator_file_path(self.state, identity))
        backend = GitHubIssuesBackend(
            resolver, token="fake_token", transport=self.net, etag_cache=self.etags,
            read_validators=self.validators, read_generation="gen-1",
        )
        self.backend = backend
        self.app = Angareion(backend, CursorStore(self.state, identity), resolver, identity, read_validators=self.validators)
        self.next_id = 1

    def post(self, issue: int, minute: float, text: str = "m", to: str | None = ME, channel: str = "general") -> None:
        cid = self.next_id
        self.next_id += 1
        message = Message(from_=PM, to=to, channel=channel, content=f"{text}{cid}", id=f"01MSG{cid:021d}", at=at(minute))
        self.net.add(issue, cid, at(minute), message)

    def read(self, target: Target):
        batch = self.app.read(target)
        batch.commit()
        return batch

    def count(self, fn) -> tuple[int, int, object]:
        mark = self.net.mark()
        out = fn()
        n, n304 = self.net.since(mark)
        return n, n304, out


def ent(issue: int, channel: str = "general", *retired: RetiredPage) -> Entity:
    return Entity(channel=channel, backend="github-main", repo=REPO, issue=issue, retired=tuple(retired))


def row(label: str, n: int, n304: int) -> None:
    print(f"RESULT | {label} | requests={n} | 304={n304} | 200={n - n304}")


def test_probe_1_new_identity_first_read(tmp_path):
    w = World(tmp_path, [ent(1)])
    for i in range(250):
        w.post(1, i * 0.1)
    n, n304, b = w.count(lambda: w.read(Target(channel="general")))
    row("1a new identity, channel read, 250 comments on one issue", n, n304)
    n, n304, b = w.count(lambda: w.read(Target(channel="general")))
    row("1b same identity second read (cursor present)", n, n304)


def test_probe_2_repeated_reads(tmp_path):
    w = World(tmp_path, [ent(1)])
    for i in range(250):
        w.post(1, i * 0.1)
    w.read(Target(channel="general"))
    tot = tot304 = 0
    for _ in range(10):
        n, n304, _b = w.count(lambda: w.read(Target(channel="general")))
        tot += n; tot304 += n304
    row("2a existing cursor, 10x channel read, nothing new", tot, tot304)
    w2 = World(tmp_path / "b", [ent(1)])
    for i in range(250):
        w2.post(1, 0.0)  # a burst of 250 comments in one minute: the since window itself is multi-page
    w2.read(Target(channel="general"))
    tot = tot304 = 0
    for _ in range(10):
        n, n304, _b = w2.count(lambda: w2.read(Target(channel="general")))
        tot += n; tot304 += n304
    row("2b cursor, window holds 250 comments (>2 listing pages), 10x read", tot, tot304)


def test_probe_3_new_message(tmp_path):
    w = World(tmp_path, [ent(1)])
    for i in range(30):
        w.post(1, i)
    w.read(Target(channel="general"))
    w.read(Target(channel="general"))
    w.post(1, 40)
    n, n304, b = w.count(lambda: w.read(Target(channel="general")))
    row("3a one new message, channel read", n, n304)
    n, n304, b = w.count(lambda: w.read(Target(channel="general")))
    row("3b read right after (nothing new)", n, n304)


def test_probe_4_wait_vs_read(tmp_path):
    w = World(tmp_path, [ent(1)])
    for i in range(30):
        w.post(1, i)
    w.read(Target(channel="general"))
    tot = tot304 = 0
    for _ in range(10):
        n, n304, _b = w.count(lambda: w.app.check(Target(channel="general")))
        tot += n; tot304 += n304
    row("4a wait/check 10 polls, nothing new, cursor present", tot, tot304)
    tot = tot304 = 0
    for _ in range(10):
        n, n304, _b = w.count(lambda: w.read(Target(channel="general")))
        tot += n; tot304 += n304
    row("4b read 10x, nothing new", tot, tot304)


def test_probe_5_to_me_many_channels_and_retired(tmp_path):
    chans = [ent(100 + i, f"c{i}") for i in range(6)]
    # c0 has been rolled over 1h before the cursor time: its retired page is inside the 48h grace.
    chans[0] = ent(200, "c0", RetiredPage(issue=100, until=at(-30), side=False))
    w = World(tmp_path, chans)
    for i, e in enumerate(chans):
        for m in range(5):
            w.post(e.issue, m, channel=e.channel)
    w.post(100, 1, channel="c0")
    n, n304, _b = w.count(lambda: w.read(Target(recipient=ME)))
    row("5a to-me first read, 6 channels (c0 rolled over)", n, n304)
    tot = tot304 = 0
    for _ in range(10):
        n, n304, _b = w.count(lambda: w.read(Target(recipient=ME)))
        tot += n; tot304 += n304
    row("5b to-me 10 reads nothing new, 6 channels, c0 within retired grace", tot, tot304)
    tot = tot304 = 0
    for _ in range(10):
        n, n304, _b = w.count(lambda: w.app.check(Target(recipient=ME)))
        tot += n; tot304 += n304
    row("5c to-me wait/check 10 polls, same world", tot, tot304)


def test_probe_6_empty_channel(tmp_path):
    w = World(tmp_path, [ent(1), ent(2, "empty")])
    for i in range(5):
        w.post(1, i)
    w.read(Target(recipient=ME))
    tot = tot304 = 0
    for _ in range(10):
        n, n304, _b = w.count(lambda: w.read(Target(recipient=ME)))
        tot += n; tot304 += n304
    row("6a to-me, one empty channel + one with msgs, 10 reads", tot, tot304)


def test_probe_7_cost_of_one_message_wait_then_read(tmp_path):
    w = World(tmp_path, [ent(1)])
    for i in range(5):
        w.post(1, i)
    w.read(Target(recipient=ME))
    for _ in range(3):
        w.app.check(Target(recipient=ME))
        w.read(Target(recipient=ME))
    w.post(1, 30)
    log = []
    for step, fn in [("check(finds it)", lambda: w.app.check(Target(recipient=ME))),
                     ("read(delivers)", lambda: w.read(Target(recipient=ME))),
                     ("check", lambda: w.app.check(Target(recipient=ME))),
                     ("check", lambda: w.app.check(Target(recipient=ME))),
                     ("read", lambda: w.read(Target(recipient=ME)))]:
        n, n304, _b = w.count(fn)
        log.append(f"{step}:{n}/{n304}")
    row("7 one new message, wait→read→wait… (requests/304 per step) " + " ".join(log), 0, 0)
