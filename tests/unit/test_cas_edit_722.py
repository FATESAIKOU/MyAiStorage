"""#722: a CAS `agora edit` is not idempotent - resending the same expectation conflicts.

The two guarantees MLP#2198's coordinator depends on:
  (a) after a successful `--expect-tags` edit the tags changed, so sending the same
      expectation again is exit 6 (`agora-cas-conflict <id>`), writes nothing and
      leaves nothing pending - the caller must re-read before deciding to resend;
  (b) re-reading the current tags and resending the same target tags is an unchanged
      edit: exit 0, `updated_at` stays, the file is byte-identical
      (the `unchanged` rule of test_cas_edit_684.py:321 test_c11_unchanged_cas_keeps_updated_at_and_writes_nothing).
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import json

from agora import cli
from agora import header as h

# The fake Drive, pinned clock and helpers are the ones #684 already uses.
from test_cas_edit_684 import (  # noqa: E402,F401
    OLD_AT,
    _header_of,
    _run,
    _session,
    _text_of,
    _waiting,
    env,
)


def _first_edit(capsys, sid: str, ulid: str) -> str:
    """Apply the tagged change once; return the session file right after it."""
    code, out, err = _run(capsys, "edit", "session", sid,
                          "--expect-tags", '["role:coder","env:prod"]',
                          "--header", 'tags=["role:resend","env:prod"]')
    assert code == 0, err
    assert out.strip() == sid
    return _text_of(ulid)


def test_a_resending_the_same_expectation_after_success_conflicts_and_writes_nothing(env, capsys):
    sid, ulid = _session(updated_at=OLD_AT)
    after = _first_edit(capsys, sid, ulid)
    assert _header_of(ulid)["tags"] == ["role:resend", "env:prod"]

    code, out, err = _run(capsys, "edit", "session", sid,
                          "--expect-tags", '["role:coder","env:prod"]',
                          "--header", 'tags=["role:resend","env:prod"]')

    assert code == cli.EXIT_CAS_CONFLICT, err
    assert out == ""
    assert err.splitlines()[0] == f"agora-cas-conflict {sid}"
    assert _text_of(ulid) == after, "the refused resend wrote nothing"
    assert not _waiting(ulid), "the refused resend did not stage an upload"


def test_b_rereading_the_tags_then_resending_the_same_target_is_unchanged(env, capsys):
    sid, ulid = _session(updated_at=OLD_AT)
    after = _first_edit(capsys, sid, ulid)
    updated_at = _header_of(ulid)["agora"]["updated_at"]

    # What a caller does before resending: read the current tags instead of the old expectation.
    code, show, err = _run(capsys, "show", "session", sid)
    assert code == 0, err
    current, _body = h.split_document(show)
    assert current["tags"] == ["role:resend", "env:prod"]

    code, out, err = _run(capsys, "edit", "session", sid,
                          "--expect-tags", json.dumps(current["tags"]),
                          "--header", 'tags=["role:resend","env:prod"]')

    assert code == 0, err
    assert out.strip() == sid
    assert _text_of(ulid) == after, "an unchanged CAS edit writes nothing"
    assert _header_of(ulid)["agora"]["updated_at"] == updated_at, "an unchanged CAS edit does not bump updated_at"
    assert not _waiting(ulid)
