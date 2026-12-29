import _guard

"""#744 PR-C1b "結構" (design `744-backoff-status.md`, 重新核對 §2 / §3 C-25 (a)-(e), C-26 fields, C-70 frame).

Nothing here changes an exit code or a printed line: it pins the structure that C1c builds on - one
`RemoteStop` base, one marker-line exit (`remote_exit`), one exit-code table (`exit_codes`), the
`show_remote` module, `deadline.remote_from_env` and the removal of the `_UPLOAD_BUDGET` flag."""

import ast
import re
import typing
from pathlib import Path
from types import SimpleNamespace

import pytest

from agora import background, backoff, cache, cli, deadline as dl, exit_codes, lease, remote_exit
from agora import publish, session_writeback, show_remote, store
from agora.errors import InputError
from _deadline_744_world import DEADLINE_RE, run, world, env  # noqa: F401

SRC = Path(__file__).resolve().parents[2] / "src" / "agora"
ULID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
ID = f"agora:{ULID}"
RATE_RE = re.compile(r"^agora-rate-limited (show|show-remote|sync|presync|presync-strict|search-strict|lease|upload|"
                     r"import-session|push) (agora:[0-9A-Z]{26} )?next=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ "
                     r"retry_after_seconds=\d+$")


def _source(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def _expired(budget: float = 3):
    return store.DeadlineExceeded("expired", op="x", budget=budget, elapsed=budget)


def _hold(next_retry_at: float = 1_000_000_000.25, retry_after: int = 7) -> backoff.Hold:
    return backoff.Hold(next_retry_at=next_retry_at, retry_after=retry_after, consecutive=2, scope="default")


@pytest.fixture
def emits(monkeypatch):
    """Every call of `remote_exit.emit`, real behaviour kept: (op as given, id as given, error type)."""
    seen = []
    real = remote_exit.emit

    def spy(err, op, agora_id=None, **kw):
        seen.append((op, agora_id, type(err)))
        return real(err, op, agora_id, **kw)

    monkeypatch.setattr(remote_exit, "emit", spy)
    return seen


def _machine_lines(err: str) -> list[str]:
    return [line for line in err.splitlines() if line.startswith("agora-")]


# ---- C-25 (a): the stop carries its own naming, as declared fields --------------------------------

def test_c25a_remote_stop_declares_cli_op_and_cli_id():
    hints = typing.get_type_hints(store.RemoteStop)
    assert "cli_op" in hints and "cli_id" in hints
    assert store.RemoteStop.cli_op is None and store.RemoteStop.cli_id is None      # declared with a default
    e = _expired()
    assert e.cli_op is None and e.cli_id is None
    assert e.tag("presync-strict", ID) is e                                        # `tag` answers the error itself
    assert (e.cli_op, e.cli_id) == ("presync-strict", ID)
    assert e.tag("show").cli_id is None                                             # an id is optional


def test_c25a_cli_does_not_set_the_two_names_as_ad_hoc_attributes():
    tree = ast.parse(_source("cli.py"))
    assigned = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Attribute)
                and n.attr in ("cli_op", "cli_id") and isinstance(n.ctx, ast.Store)]
    assert assigned == [], f"cli.py still assigns e.cli_op / e.cli_id by hand at {assigned}: use RemoteStop.tag"


def test_c25a_deadline_and_rate_limited_are_both_remote_stops():
    """C1c re-hangs `RateLimited` under `RemoteStop` (C1b left it a direct `StoreError` child: this is the second
    half of the test that said so on purpose)."""
    assert issubclass(store.RemoteStop, store.StoreError)
    assert issubclass(store.DeadlineExceeded, store.RemoteStop)
    assert store.RateLimited.__bases__ == (store.RemoteStop,)
    assert not issubclass(store.RateLimited, store.DeadlineExceeded)


# ---- C-25 (b): no global upload flag; the factory rides on args ------------------------------------

def test_c25b_the_upload_budget_flag_is_gone():
    assert "_UPLOAD_BUDGET" not in _source("cli.py")
    assert not hasattr(cli, "_UPLOAD_BUDGET")


@pytest.mark.parametrize("action", ["import", "merge", "continue", "fork", "edit"])
def test_c25b_prepare_deadlines_puts_a_fresh_deadline_factory_on_args_for_write_back_actions(monkeypatch, action):
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    args = SimpleNamespace(action=action, no_sync=False, strict=False, session=None)
    cli._prepare_deadlines(args, False)
    assert callable(args.upload_deadline)
    first, second = args.upload_deadline(), args.upload_deadline()
    assert first is not second                                   # fresh each time: its budget starts where it is used
    assert first.budget() == dl.WRITEBACK_SYNC_DEFAULT


@pytest.mark.parametrize("action", ["search", "show", "delete", "push", "pull"])
def test_c25b_other_actions_get_no_upload_deadline(monkeypatch, action):
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    args = SimpleNamespace(action=action, no_sync=False, strict=False, session=None)
    cli._prepare_deadlines(args, False)
    assert args.upload_deadline is None


def _spy_upload_deadline(monkeypatch, action_name: str, seen: list):
    def action(args, paths):
        seen.append(cli._upload_deadline())
        return 0
    monkeypatch.setitem(cli.ACTIONS, action_name, action)


def test_c25b_the_deadline_reaches_an_inline_upload_of_a_write_back_command_only_while_it_runs(monkeypatch):
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    seen: list = []
    _spy_upload_deadline(monkeypatch, "edit", seen)
    _spy_upload_deadline(monkeypatch, "search", seen)
    monkeypatch.setattr(cli, "recover_pending", lambda *a, **kw: None)
    assert cli.main(["edit", "session", ULID, "--header", "title=t"]) == 0
    assert cli.main(["search", "session"]) == 0
    assert seen[0] is not None and seen[0].budget() == dl.WRITEBACK_SYNC_DEFAULT
    assert seen[1] is None                                       # the next command in the same process: nothing left over
    assert cli._upload_deadline() is None                        # and nothing outside a command at all


def test_c25b_not_inline_means_no_upload_deadline_even_for_write_back(monkeypatch):
    monkeypatch.delenv("AGORA_UPLOAD", raising=False)
    seen: list = []
    _spy_upload_deadline(monkeypatch, "edit", seen)
    monkeypatch.setattr(cli, "recover_pending", lambda *a, **kw: None)
    assert cli.main(["edit", "session", ULID, "--header", "title=t"]) == 0
    assert seen == [None]


def test_c25b_the_carry_is_released_when_the_command_raises(monkeypatch):
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    monkeypatch.setattr(cli, "recover_pending", lambda *a, **kw: None)

    def boom(args, paths):
        assert cli._upload_deadline() is not None
        raise RuntimeError("boom")

    monkeypatch.setitem(cli.ACTIONS, "edit", boom)
    assert cli.main(["edit", "session", ULID, "--header", "title=t"]) == cli.EXIT_ERROR
    assert cli._upload_deadline() is None


# ---- C-25 (c): `show_remote` ------------------------------------------------------------------------

def test_c25c_show_remote_module_owns_the_command_and_the_outbox_state():
    assert callable(show_remote.cmd_show_remote) and callable(show_remote.local_outbox_state)
    tree = ast.parse(_source("cli.py"))
    names = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    assert "_show_remote" not in names and "_local_outbox_state" not in names and "local_outbox_state" not in names
    imports = [n for n in ast.walk(ast.parse(_source("show_remote.py"))) if isinstance(n, (ast.Import, ast.ImportFrom))]
    flat = {a.name for n in imports for a in n.names} | {getattr(n, "module", "") or "" for n in imports}
    assert "cli" not in flat and "agora.cli" not in flat         # the dependency points one way


def test_c25c_cli_keeps_the_name_and_main_dispatches_to_the_module(monkeypatch):
    monkeypatch.setattr(show_remote, "cmd_show_remote", lambda args: 77)
    assert cli.cmd_show_remote(SimpleNamespace()) == 77
    assert cli.main(["show", "session", ULID, "--remote"]) == 77


def test_c25c_local_outbox_state_answers_yes_no_unknown(env):
    paths = store.Paths.from_env()
    assert show_remote.local_outbox_state(paths, ULID) == "no"
    (paths.outbox / f".done-{ULID}").mkdir(parents=True)
    assert show_remote.local_outbox_state(paths, ULID) == "yes"
    other = "01BX5ZZKBKACTAV9WEVGEMMVRZ"
    assert show_remote.local_outbox_state(paths, other) == "no"


def test_c25c_local_status_line_uses_the_moved_function(monkeypatch, env):
    monkeypatch.setattr(show_remote, "local_outbox_state", lambda paths, ulid: "unknown")
    line = cli._local_status_line(store.Paths.from_env(), ID, ULID)
    assert line.endswith("in_outbox=unknown")


# ---- deadline.remote_from_env -------------------------------------------------------------------------

def test_remote_from_env_is_the_read_deadline(monkeypatch):
    monkeypatch.delenv(dl.REMOTE_ENV, raising=False)
    assert dl.remote_from_env().budget() == dl.REMOTE_DEFAULT
    monkeypatch.setenv(dl.REMOTE_ENV, "12")
    assert dl.remote_from_env().budget() == 12
    monkeypatch.setenv(dl.REMOTE_ENV, "nope")
    with pytest.raises(InputError):
        dl.remote_from_env()


def test_cli_remote_deadline_is_one_line_over_it(monkeypatch):
    sentinel = dl.Deadline(9)
    monkeypatch.setattr(dl, "remote_from_env", lambda: sentinel)
    assert cli._remote_deadline() is sentinel
    assert "from_env(dl.REMOTE_ENV" not in _source("cli.py")


def test_show_remote_takes_its_deadline_from_it(monkeypatch, capsys):
    def bad():
        raise InputError("remote-deadline-sentinel")

    monkeypatch.setattr(dl, "remote_from_env", bad)
    assert cli.main(["show", "session", ULID, "--remote"]) == cli.EXIT_INPUT
    assert "remote-deadline-sentinel" in capsys.readouterr().err


# ---- exit_codes -----------------------------------------------------------------------------------------

NAMES = ["EXIT_INPUT", "EXIT_ERROR", "EXIT_IN_OUTBOX", "EXIT_LOCKED", "EXIT_AGENT_FAILED", "EXIT_CAS_CONFLICT",
         "EXIT_LEASE_CONFLICT", "EXIT_LEASE_UNVERIFIED", "EXIT_LOCAL_MISS", "EXIT_LOCAL_ERROR", "EXIT_DEADLINE",
         "EXIT_RATE_LIMITED", "EXIT_REMOTE_OFFLINE", "EXIT_REMOTE_MISS"]


def test_exit_codes_hold_all_fourteen_distinct_values():
    values = [getattr(exit_codes, name) for name in NAMES]
    assert values == list(range(1, 15))
    assert len(set(values)) == 14


@pytest.mark.parametrize("name", NAMES)
def test_cli_re_exports_the_same_values(name):
    assert getattr(cli, name) == getattr(exit_codes, name)


def test_session_writeback_has_no_copy_of_its_own():
    for name in ("EXIT_INPUT", "EXIT_LOCKED", "EXIT_LEASE_CONFLICT", "EXIT_LEASE_UNVERIFIED", "EXIT_REMOTE_MISS"):
        assert getattr(session_writeback, name) == getattr(exit_codes, name)
    for module in ("cli.py", "session_writeback.py", "remote_exit.py", "show_remote.py", "lease_cli.py"):
        assert not re.search(r"^EXIT_\w+\s*=\s*\d", _source(module), re.M), f"{module} defines an exit code"


# ---- C-25 (d)/(e): one marker line, one exit-code table ------------------------------------------------

def test_marker_lines_are_built_in_remote_exit_only():
    for module in ("cli.py", "show_remote.py", "lease_cli.py"):
        text = _source(module)
        assert "agora-deadline" not in text and "agora-rate-limited" not in text, module
    assert "agora-deadline" in _source("remote_exit.py") and "agora-rate-limited" in _source("remote_exit.py")


def test_marker_of_a_deadline_is_the_pr_b_line():
    assert remote_exit.marker("show", _expired(30), ID) == f"agora-deadline show {ID} budget_seconds=30 elapsed_seconds=30"
    assert remote_exit.marker("lease", _expired(3)) == "agora-deadline lease budget_seconds=3 elapsed_seconds=3"
    err = store.DeadlineExceeded("x", budget=60.9, elapsed=59.2)
    assert remote_exit.marker("push", err) == "agora-deadline push budget_seconds=60 elapsed_seconds=59"     # whole seconds
    assert DEADLINE_RE.match(remote_exit.marker("presync-strict", _expired(), ID))


def test_marker_of_a_rate_limit_rounds_next_up_with_the_one_formatter():
    """C-68 (a), third place: `next=` is `backoff.utc_stamp` (rounded up), the same text `str(err)` shows."""
    err = store.RateLimited(_hold(1_000_000_000.25))
    line = remote_exit.marker("sync", err, ID)
    assert RATE_RE.match(line), line
    assert f"next={backoff.utc_stamp(1_000_000_000.25)} " in line
    assert backoff.utc_stamp(1_000_000_000.25) == "2001-09-09T01:46:41Z"                 # 1_000_000_000 is :40; .25 goes up
    assert backoff.utc_stamp(1_000_000_000.25) in str(err)
    assert line.endswith(" retry_after_seconds=7")
    assert "rclone" not in line.lower()


def test_exit_code_is_the_only_table():
    assert remote_exit.exit_code(_expired()) == exit_codes.EXIT_DEADLINE == 11
    assert remote_exit.exit_code(store.RateLimited(_hold())) == exit_codes.EXIT_RATE_LIMITED == 12
    with pytest.raises(TypeError):
        remote_exit.exit_code(store.StoreError("plain"))


def test_emit_prints_exactly_one_line_and_answers_the_code(capsys):
    assert remote_exit.emit(_expired(5), "upload", ID) == 11
    out = capsys.readouterr()
    assert out.out == "" and out.err == f"agora-deadline upload {ID} budget_seconds=5 elapsed_seconds=5\n"


def test_emit_prefers_what_the_command_layer_tagged(capsys):
    e = _expired().tag("presync-strict", ID)
    remote_exit.emit(e, "presync", None)
    assert capsys.readouterr().err.startswith(f"agora-deadline presync-strict {ID} ")


def test_emit_does_not_de_duplicate_deadlines_in_this_version(capsys):
    remote_exit.emit(_expired(), "presync")
    remote_exit.emit(_expired(), "upload", ID)
    assert capsys.readouterr().err.count("agora-deadline") == 2          # PR-B: two budgets, two lines (C-73 keeps this)


def test_emit_writes_to_the_stream_it_is_given(capsys):
    import io
    sink = io.StringIO()
    remote_exit.emit(_expired(), "show", ID, file=sink)
    assert sink.getvalue().startswith("agora-deadline show ") and capsys.readouterr().err == ""


def test_c26_a_rate_limit_message_is_one_line_without_rclone_words_or_agora_prefix():
    cause = store.StoreError("rclone said: googleapi: Error 429: Rate Limit Exceeded", returncode=1)
    err = store.RateLimited(_hold())
    err.__cause__ = cause
    text = str(err)
    assert "\n" not in text and not text.startswith("[agora]")
    assert "rclone" not in text.lower() and "429" not in text and "googleapi" not in text.lower()
    assert err.hold.consecutive == 2 and err.returncode is None


# ---- C-25 (d): every command path emits exactly once ---------------------------------------------------

def test_d_show_remote_deadline_emits_once(monkeypatch, run, emits):
    monkeypatch.setattr(store.Drive, "known_root", lambda self: "root")
    monkeypatch.setattr(store.Drive, "list_one", lambda self, ulid, **kw: (_ for _ in ()).throw(_expired()))
    code, out, err = run("show", "session", ULID, "--remote")
    assert code == 11 and out == ""
    assert _machine_lines(err) == [f"agora-deadline show-remote {ID} budget_seconds=3 elapsed_seconds=3"]
    assert emits == [("show-remote", ID, store.DeadlineExceeded)]


def test_d_show_without_a_local_copy_emits_once_through_main(monkeypatch, run, emits):
    # #1044: plain `show` asks Drive through `refresh_one` (one directed look), not `store.sync`.
    monkeypatch.setattr(store, "refresh_one", lambda *a, **kw: (_ for _ in ()).throw(_expired()))
    monkeypatch.setattr(store, "sync", lambda *a, **kw: pytest.fail("show does not run a whole round (#1044)"))
    code, out, err = run("show", "session", ULID)
    assert code == 11 and out == ""
    assert _machine_lines(err) == [
        f"agora-deadline show {ID} budget_seconds=3 elapsed_seconds=3",
        f"agora-read-source {ID} source=none reason=deadline",
    ]
    assert emits == [("show", ID, store.DeadlineExceeded)]


def test_d_presync_that_goes_on_with_the_local_index_emits_once(world, monkeypatch, capsys, emits):
    (ulid,) = world(1, local=True)
    monkeypatch.setattr(store, "refresh_one", lambda *a, **kw: (_ for _ in ()).throw(_expired()))   # #824
    index = cli._presync(store.Paths.from_env(), [f"agora:{ulid}"])
    assert index.header(ulid) is not None
    err = capsys.readouterr().err
    assert _machine_lines(err) == ["agora-deadline presync budget_seconds=3 elapsed_seconds=3"]
    assert emits == [("presync", None, store.DeadlineExceeded)]


def test_d_presync_without_the_local_session_hands_the_stop_to_main_tagged(monkeypatch, emits):
    monkeypatch.setattr(store, "refresh_one", lambda *a, **kw: (_ for _ in ()).throw(_expired()))   # #824
    with pytest.raises(store.DeadlineExceeded) as caught:
        cli._presync(store.Paths.from_env(), [ID])
    assert (caught.value.cli_op, caught.value.cli_id) == ("presync", ID)
    assert emits == []                                           # not printed here: `main` prints it once


def test_d_inline_upload_out_of_budget_emits_once(monkeypatch, capsys, emits):
    clock = [0.0]
    budget = dl.Deadline(5, clock=lambda: clock[0])
    clock[0] = 5.0
    monkeypatch.setattr(background, "start", lambda paths, *, deadline: background.DEADLINE)
    assert cli._uploaded(store.Paths.from_env(), ULID, deadline=budget) is False
    err = capsys.readouterr().err
    assert _machine_lines(err) == [f"agora-deadline upload {ID} budget_seconds=5 elapsed_seconds=5"]
    assert emits == [("upload", ID, store.DeadlineExceeded)]


def test_d_import_session_refusal_emits_once(monkeypatch, capsys, emits):
    refusal = session_writeback.Refusal(cli.EXIT_LEASE_UNVERIFIED, "lease", "unverified", "m", stop=_expired())
    try:
        assert cli._report_refusal(store.Paths.from_env(), refusal, ID) == cli.EXIT_LEASE_UNVERIFIED
    finally:
        publish.REFUSED.clear()
    err = capsys.readouterr().err
    assert _machine_lines(err)[0] == f"agora-deadline import-session {ID} budget_seconds=3 elapsed_seconds=3"
    assert emits == [("import-session", ID, store.DeadlineExceeded)]


def test_d_push_out_of_budget_emits_once_and_keeps_its_extra_line(monkeypatch, run, emits):
    monkeypatch.setattr(cache, "push", lambda *a, **kw: (_ for _ in ()).throw(
        store.DeadlineExceeded("expired", op="確認列表", budget=240, elapsed=240)))
    code, out, err = run("push", "session", ULID)
    assert code == 11
    assert _machine_lines(err) == [f"agora-deadline push {ID} budget_seconds=240 elapsed_seconds=240"]
    assert "push 期限用完：階段 確認列表" in err
    assert len(emits) == 1 and emits[0][0] == "push"


def test_d_lease_inspect_out_of_budget_emits_once(monkeypatch, run, emits):
    monkeypatch.setattr(lease.Leases, "inspect", lambda self, value: (_ for _ in ()).throw(_expired()))
    code, out, err = run("lease", "inspect", "--session", ID)
    assert code == 11 and out == ""
    assert _machine_lines(err) == [f"agora-deadline lease {ID} budget_seconds=3 elapsed_seconds=3"]
    assert "租約的遠端查看超過期限" in err
    assert emits == [("lease", ID, store.DeadlineExceeded)]


def test_d_lease_inspect_of_many_names_no_id(monkeypatch, run, emits):
    monkeypatch.setattr(lease.Leases, "inspect", lambda self, value: (_ for _ in ()).throw(_expired()))
    other = "01BX5ZZKBKACTAV9WEVGEMMVRZ"
    code, out, err = run("lease", "inspect", "--sessions", ULID, other)
    assert code == 11
    assert _machine_lines(err) == ["agora-deadline lease budget_seconds=3 elapsed_seconds=3"]
    assert emits == [("lease", None, store.DeadlineExceeded)]


# ---- C-25 (e): the exit code only comes from `remote_exit.exit_code` ----------------------------------

def test_e_main_show_remote_and_lease_take_the_code_from_the_one_table(monkeypatch, run):
    monkeypatch.setattr(remote_exit, "exit_code", lambda err: 99)
    monkeypatch.setattr(cache, "push", lambda *a, **kw: (_ for _ in ()).throw(_expired()))
    assert run("push", "session", ULID)[0] == 99
    monkeypatch.setattr(store.Drive, "known_root", lambda self: "root")
    monkeypatch.setattr(store.Drive, "list_one", lambda self, ulid, **kw: (_ for _ in ()).throw(_expired()))
    assert run("show", "session", ULID, "--remote")[0] == 99
    monkeypatch.setattr(lease.Leases, "inspect", lambda self, value: (_ for _ in ()).throw(_expired()))
    assert run("lease", "inspect", "--session", ID)[0] == 99


def test_e_no_module_but_the_table_decides_eleven_or_twelve():
    for module in ("cli.py", "show_remote.py", "lease_cli.py"):
        tree = ast.parse(_source(module))
        used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
        assert not used & {"EXIT_DEADLINE", "EXIT_RATE_LIMITED"}, f"{module} picks 11/12 itself"
        literal_returns = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Return)
                           and isinstance(n.value, ast.Constant) and n.value.value in (11, 12)]
        assert literal_returns == [], f"{module} returns a literal 11/12 at {literal_returns}"
