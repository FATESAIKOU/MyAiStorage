import _guard  # noqa: F401  (T8: pytest-only, isolated)
import contextlib
import os
from pathlib import Path

import conftest  # the autouse fixture under test


def _index_fds() -> list[str]:
    found = []
    for fd in os.listdir("/proc/self/fd"):
        try:
            target = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            continue
        if "index.sqlite" in Path(target).name:
            found.append(target)
    return found


def test_index_opened_under_the_fixture_is_closed_when_it_ends():
    from agora import store

    fixture = conftest.index_connections_are_closed.__wrapped__()
    before = len(_index_fds())
    next(fixture)                       # the fixture's setup, as pytest would run it
    index = store.Index(store.Paths.from_env())
    assert len(_index_fds()) > before, "probe: Index should hold index.sqlite open"
    with contextlib.suppress(StopIteration):
        next(fixture)                   # the fixture's teardown, as pytest would run it
    del index
    assert len(_index_fds()) == before, _index_fds()
