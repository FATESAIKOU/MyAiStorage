"""#695 C-6 stage side: the `.update` entry carries the base md5 it was written over.

The base is the md5 of the mirror's session.md before the stage changes the mirror; a
stage that builds on an unpublished entry inherits that entry's base instead. Plain
text `.update` files (the old format) parse with an unknown base, which is None.
Nothing here reaches Drive.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import hashlib
import json

import pytest

from agora import header as h, store

V1 = "## user\n第一版\n"
V2 = "## user\n第二版\n"
V3 = "## user\n第三版\n"
RAW = b'{"x": 1}'


def _header(ulid: str) -> dict:
    return {"type": "Session", "title": "CSV 規劃", "tags": [], "refs": [], "case": None,
            "id": f"agora:{ulid}",
            "agora": {"header": 2, "created_at": "2026-10-02T00:00:00Z",
                      "updated_at": "2026-10-02T00:00:00Z", "relation": "import", "parents": [],
                      "source": {"agent": "opencode", "session_id": "ses_source",
                                 "created_at": "2026-10-01T00:00:00Z"}}}


def _md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def _mirror(paths: store.Paths, ulid: str, text: str) -> bytes:
    folder = paths.mirror / ulid
    folder.mkdir(parents=True, exist_ok=True)
    data = h.dump_document(_header(ulid), text).encode("utf-8")
    (folder / "session.md").write_bytes(data)
    return data


def _marker(folder) -> dict:
    return json.loads((folder / store.UPDATE_MARK).read_text(encoding="utf-8"))


@pytest.fixture
def paths():
    return store.Paths.from_env()


ULID = "01HZX0000000000000000000AA"


def test_update_marker_is_json_with_the_mirror_base(paths):
    """First stage of an existing id: the base is the mirror's md5 before the stage."""
    data = _mirror(paths, ULID, V1)
    folder = store.stage(paths, _header(ULID), V2, RAW, update=True, kind="continue")
    assert _marker(folder) == {"version": 1, "kind": "continue", "base_md5": _md5(data)}
    assert store.update_kind(folder) == "continue"
    assert store.update_base(folder) == _md5(data)


def test_base_is_read_before_the_mirror_changes(paths):
    """The mirror written after the stage (what `remember` does) is not the base."""
    before = _mirror(paths, ULID, V1)
    folder = store.stage(paths, _header(ULID), V2, RAW, update=True, kind="continue")
    _mirror(paths, ULID, V2)                       # what remember does after the stage
    assert store.update_base(folder) == _md5(before)
    assert store.update_base(folder) != _md5(paths.mirror.joinpath(ULID, "session.md").read_bytes())


def test_continued_stage_inherits_the_unpublished_base(paths):
    """A second stage over an unpublished entry keeps the first base, not the local edit."""
    base = _mirror(paths, ULID, V1)
    store.stage(paths, _header(ULID), V2, RAW, update=True, kind="continue")
    _mirror(paths, ULID, V2)                       # the mirror now holds the local edit
    folder = store.stage(paths, _header(ULID), V3, RAW, update=True, kind="continue")
    assert store.update_base(folder) == _md5(base)


def test_stage_over_a_claimed_done_entry_inherits_the_base(paths):
    """`.done-` (an uploader comparing it) is still the unpublished version: inherit from it."""
    base = _mirror(paths, ULID, V1)
    folder = store.stage(paths, _header(ULID), V2, RAW, update=True, kind="continue")
    folder.rename(paths.outbox / f".done-{ULID}")
    _mirror(paths, ULID, V2)
    again = store.stage(paths, _header(ULID), V3, RAW, update=True, kind="continue")
    assert store.update_base(again) == _md5(base)


def test_old_plain_marker_has_unknown_base(paths):
    """The old format is the kind text alone: kind kept, base unknown (None)."""
    _mirror(paths, ULID, V1)
    folder = store.stage(paths, _header(ULID), V2, RAW, update=True, kind="continue")
    (folder / store.UPDATE_MARK).write_text("continue", encoding="utf-8")
    assert store.update_kind(folder) == "continue"
    assert store.update_base(folder) is None


def test_stage_over_an_unknown_base_keeps_it_unknown(paths):
    """Inheriting from an old-format entry gives an unknown base, never the local mirror."""
    _mirror(paths, ULID, V1)
    folder = store.stage(paths, _header(ULID), V2, RAW, update=True, kind="continue")
    (folder / store.UPDATE_MARK).write_text("continue", encoding="utf-8")
    _mirror(paths, ULID, V2)
    again = store.stage(paths, _header(ULID), V3, RAW, update=True, kind="continue")
    assert store.update_base(again) is None


def test_no_mirror_gives_unknown_base(paths):
    """No mirror session.md at all: the base cannot be taken, so it is unknown."""
    folder = store.stage(paths, _header(ULID), V2, RAW, update=True, kind="continue")
    assert store.update_base(folder) is None
    assert store.update_kind(folder) == "continue"


@pytest.mark.parametrize("text, expected", [
    ("continue", ("continue", None)),
    ("", ("", None)),
    ('{"version": 1, "kind": "fork", "base_md5": "%s"}' % ("a" * 32), ("fork", "a" * 32)),
    ('{"version": 1, "kind": "fork", "base_md5": null}', ("fork", None)),
    ('{"version": 2, "kind": "fork", "base_md5": null}', ("", None)),
    ('{"version": 1, "kind": "fork", "base_md5": "ABCD"}', ("", None)),
    ('{"version": 1, "kind": 3, "base_md5": null}', ("", None)),
    ('{"version": 1, "kind": "fork"', ("", None)),
])
def test_parse_update(text, expected):
    assert store._parse_update(text) == expected


def test_stage_over_an_f1_tmp_entry_inherits_its_base(paths):
    """J-695-29: a crash between the two renames leaves `.old-` and a complete `.tmp-` (F1).
    The next stage finishes that shape and must inherit the base the `.tmp-` carries."""
    import shutil
    _mirror(paths, ULID, V1)
    folder = store.stage(paths, _header(ULID), V2, RAW, update=True, kind="continue")
    base = store.update_base(folder)
    folder.rename(paths.outbox / f".old-{ULID}")
    shutil.copytree(paths.outbox / f".old-{ULID}", paths.outbox / f".tmp-{ULID}")
    _mirror(paths, ULID, V2)                      # the local edit the F1 stage was building on
    again = store.stage(paths, _header(ULID), V3, RAW, update=True, kind="continue")
    assert store.update_base(again) == base
