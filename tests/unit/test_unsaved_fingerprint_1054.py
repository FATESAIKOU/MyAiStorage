import _guard  # noqa: F401

import pytest

from agora import cas_edit, cli
from _round_seam import in_process_round_child
from test_continue_round_child import lab, _seed_import, _grow, _record, CL_SID, paths  # noqa: F401

TEXT = "ZZ1054 尚未保存的內容"


def setup_run(capsys, lab):
    a = _seed_import(capsys)
    _grow(lab["session"], str(lab["work"]), TEXT)
    record = _record(a, CL_SID, lab["work"])
    pending, lock = cli._write_pending(paths(), record)
    return a, cli._Run(paths(), record, pending=pending, lock=lock), cli.load_agent("claude")


def fail_save(failure):
    def fail(*args, **kwargs):
        if failure == "raises":
            raise OSError("disk")
        if failure == "kept":
            raise cli._VersionUnavailable()
        raise cas_edit.EditLockTimeout("busy")
    return fail


def failed_round(run, agent, monkeypatch, failure):
    with monkeypatch.context() as m:
        m.setattr(cli, "_round_child", in_process_round_child)
        m.setattr(cli, "_save_continue", fail_save(failure))
        cli._periodic_write(run, agent)


def assert_saved(a):
    assert TEXT in (paths().mirror / a.split(":")[1] / "session.md").read_text()


@pytest.mark.parametrize("failure", ["raises", "kept", "lock"])
def test_failed_periodic_then_next_real_child(capsys, lab, monkeypatch, failure):
    """An unsaved round must retry in the next real child."""
    a, run, agent = setup_run(capsys, lab)
    try:
        failed_round(run, agent, monkeypatch, failure)
        assert run.fingerprint is None
        cli._periodic_write(run, agent)
        assert_saved(a)
    finally:
        run.lock.close()


@pytest.mark.parametrize("failure", ["raises", "kept", "lock"])
def test_failed_periodic_then_final(capsys, lab, monkeypatch, failure):
    """The final write must retry a round that did not save."""
    a, run, agent = setup_run(capsys, lab)
    try:
        failed_round(run, agent, monkeypatch, failure)
        cli._final_write(run, agent)
        assert_saved(a)
    finally:
        run.lock.close()


@pytest.mark.parametrize("failure", ["raises", "kept", "lock"])
def test_failed_final_is_recovered_from_pending(capsys, lab, monkeypatch, failure):
    """Recovery saves pending work after a failed final write."""
    a, run, agent = setup_run(capsys, lab)
    try:
        failed_round(run, agent, monkeypatch, failure)
        with monkeypatch.context() as m:
            m.setattr(cli, "_save_continue", fail_save(failure))
            if failure == "raises":
                with pytest.raises(OSError):
                    cli._final_write(run, agent)
            else:
                cli._final_write(run, agent)
                assert run.pending_kept
        pending = run.pending
        assert pending.exists()
    finally:
        run.lock.close()
    cli.recover_pending(paths())
    assert_saved(a)
    assert not pending.exists()


def test_collision_retries_in_final(capsys, lab, monkeypatch):
    """A pending name collision must not mark the export as saved."""
    a, run, agent = setup_run(capsys, lab)
    try:
        with monkeypatch.context() as m:
            m.setattr(cli, "_round_child", in_process_round_child)
            def collide(*args, **kwargs):
                raise cli.PendingNameTaken("occupied")
            m.setattr(cli, "_follow", collide)
            cli._periodic_write(run, agent)
        assert run.fingerprint is None
        cli._final_write(run, agent)
        assert_saved(a)
    finally:
        run.lock.close()


def test_success_avoids_recollect(capsys, lab, monkeypatch):
    """A successful write skips collection until the session changes."""
    a, run, agent = setup_run(capsys, lab)
    calls = []
    original = cli.collect_increment
    def collect(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(cli, "collect_increment", collect)
    try:
        cli._final_write(run, agent)
        cli._final_write(run, agent)
        assert_saved(a)
        assert len(calls) == 1
    finally:
        run.lock.close()
