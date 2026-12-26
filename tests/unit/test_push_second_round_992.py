import _guard  # noqa: F401

import pytest

from agora import cli, store
from test_lease_exit_695 import _edit_here, _new, _run, machine, world  # noqa: F401


@pytest.mark.parametrize("second_fails", [False, True])
def test_late_id_second_round_reports_current_outcome(world, tmp_path, monkeypatch, capsys, second_fails):
    paths = machine(tmp_path, "a", monkeypatch)
    first = _new(paths, "first")
    late = _new(paths, "late")
    _edit_here(paths, first)
    real_push = store.push_outbox
    real_copy = store._copy_batch
    rounds = []

    def stage_late(drive, paths, **kwargs):
        _edit_here(paths, late)  # after push's snapshot, before the first batch snapshot
        return real_push(drive, paths, **kwargs)

    def copy(drive, *args, **kwargs):
        rounds.append(1)
        if len(rounds) == 1 or second_fails:
            raise store.StoreError("batch failed", returncode=1)
        return real_copy(drive, *args, **kwargs)

    monkeypatch.setattr(store, "push_outbox", stage_late)
    monkeypatch.setattr(store, "_copy_batch", copy)
    capsys.readouterr()
    code, _, err = _run(capsys, "push", "session", f"agora:{first}", f"agora:{late}")

    assert len(rounds) >= 2
    failures = {line for line in err.splitlines() if line.startswith("agora-upload-failed ")}
    if second_fails:
        assert code == cli.EXIT_ERROR == 2
        assert failures == {f"agora-upload-failed agora:{first}", f"agora-upload-failed agora:{late}"}
        assert store.outbox_ulids(paths) == {first, late}
    else:
        assert store.outbox_ulids(paths) == set()
        assert code == 0, err
        assert failures == set(), err
