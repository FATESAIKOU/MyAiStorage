import _guard

import shutil
from agora import header as h, store


def test_new_stage_survives_legacy_tmp_cleanup(monkeypatch):
    paths = store.Paths.from_env()
    ulid = h.new_ulid()
    hdr = {"type": "Session", "title": "test", "tags": [], "refs": [], "case": None,
           "id": f"agora:{ulid}", "agora": {"header": 2, "created_at": "2026-10-02T00:00:00Z",
           "updated_at": "2026-10-02T00:00:00Z", "relation": "import", "parents": [],
           "source": {"agent": "opencode", "session_id": "test"}}}
    def interleave(point):
        if point == 'remember-marked':
            tmp = paths.outbox / f'.tmp-{ulid}'
            assert (tmp / store._REMEMBER_MARKER).exists()
            # The old release's stage unconditionally performs this operation.
            shutil.rmtree(tmp, ignore_errors=True)
    monkeypatch.setattr(store, '_fault', interleave)
    store.stage(paths, hdr, 'new', b'{}')
    assert (paths.mirror / ulid / 'session.md').is_file()
