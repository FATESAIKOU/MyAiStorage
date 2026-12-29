"""A fake agora for memrecall's tests: a scenario file, an argv log, and a Store off /tmp."""

from __future__ import annotations
import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import hashlib
import json
import sys
from pathlib import Path

import pytest

from memrecall import indexer, store
from memrecall.scope import Scope
from memrecall.agora_cli import AgoraCli

FAKE = Path(__file__).resolve().parents[1] / "fakes" / "fake_agora_cli.py"
ULID_A, ULID_B, ULID_C = "01JA0000000000000000000001", "01JA0000000000000000000002", "01JA0000000000000000000003"


def raw_fp(body_raw: str) -> str:
    """content_fingerprint as agora computes it: sha256 of the body's raw characters."""
    return "sha256:" + hashlib.sha256(body_raw.encode("utf-8")).hexdigest()


class World:
    def __init__(self, tmp_path: Path):
        self.scenario = tmp_path / "scenario.json"
        self.log = tmp_path / "agora-argv.log"
        self.state = tmp_path / "mr-state"
        self.now = 1_000_000
        self.sc = {"rows": [], "sessions": {}}
        self.save()
        self.cli = AgoraCli([sys.executable, str(FAKE)])
        self.store = store.Store(self.state)

    def save(self):
        self.scenario.write_text(json.dumps(self.sc), encoding="utf-8")

    def put(self, ulid, body_raw="hello world\n", *, title="T", tags=(), relation="import",
            created_at="2026-01-01T00:00:00Z", updated_at="2026-01-02T00:00:00Z",
            fp="auto", in_outbox=False, missing=False, show_exit=0, parents=(), row_parents=True):
        """Add or replace one session in the listing and in the show answers. The listing row carries
        `parents` and `created_at` like a real agora; `row_parents=False` is an agora without them."""
        fingerprint = raw_fp(body_raw) if fp == "auto" else fp
        row = {"id": f"agora:{ulid}", "relation": relation, "tags": list(tags),
               "updated_at": updated_at, "title": title, "in_outbox": in_outbox,
               "missing_in_cloud": missing, "content_fingerprint": fingerprint, "created_at": created_at}
        if row_parents:
            row["parents"] = [{"id": f"agora:{p}", "raw_md5": f"md5-{p[-2:]}"} for p in parents]
        self.sc["rows"] = [r for r in self.sc["rows"] if r["id"] != row["id"]] + [row]
        header = {"id": f"agora:{ulid}", "title": title, "tags": list(tags),
                  "agora": {"header": 2, "relation": relation, "updated_at": updated_at}}
        if parents:
            header["agora"]["parents"] = [{"id": f"agora:{p}", "raw_md5": f"md5-{p[-2:]}"} for p in parents]
        if created_at is not None:
            header["agora"]["created_at"] = created_at
        self.sc["sessions"][ulid] = {"header": header, "body_raw": body_raw, "show_exit": show_exit}
        self.save()

    def drop(self, ulid):
        self.sc["rows"] = [r for r in self.sc["rows"] if r["id"] != f"agora:{ulid}"]
        self.save()

    def set(self, **kw):
        self.sc.update(kw)
        self.save()

    def run(self, **kw):
        kw.setdefault("scope", Scope.all())
        return indexer.run_index(self.store, self.cli, now=lambda: self.now, **kw)

    def calls(self) -> list[list[str]]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def shows(self, ulid=None) -> int:
        return sum(1 for c in self.calls() if c[:2] == ["show", "session"]
                   and (ulid is None or c[2] == f"agora:{ulid}"))

    def node(self, ulid):
        return self.store.node(ulid)


@pytest.fixture
def world(tmp_path, monkeypatch):
    # pytest's own directories are under /tmp, which the real rule refuses (C-14)
    monkeypatch.setattr(store, "FORBIDDEN_ROOTS", (str(tmp_path / "forbidden"),))
    monkeypatch.setenv("FAKE_AGORA_SCENARIO", str(tmp_path / "scenario.json"))
    monkeypatch.setenv("FAKE_AGORA_LOG", str(tmp_path / "agora-argv.log"))
    w = World(tmp_path)
    from memrecall import cli
    query = cli._query
    def query_with_fixture_clock(args, st, **kwargs):
        kwargs.setdefault("clock", lambda: int(st.get_meta("last_run_at") or w.now))
        return query(args, st, **kwargs)
    monkeypatch.setattr(cli, "_query", query_with_fixture_clock)
    yield w
    w.store.close()
