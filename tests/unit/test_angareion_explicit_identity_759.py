import _guard  # noqa: F401  (T8: these helpers need isolation)

"""#759: reading commands refuse to run without an explicit ANGAREION_IDENTITY.

`angareion read`/`wait` and `aicomm inbox` move a cursor, so they never fall back to the
`identity` in config.json. The refusal is exit 8, touches no state file and uses no network.
"""

import pytest

from _aicomm_fakes import SENDER, run_aicomm
from _aicomm_fakes import aicomm_world as world  # noqa: F401  (the fixture)
from angareion.cli import EXIT_NO_IDENTITY, main
from angareion.config import Config, save_config
from aicomm import exit_codes

CONFIG_IDENTITY = "proj-pm-w1"
TOKEN = "gh" + "p_FAKE_759_TOKEN_ABC123"


class NoNetwork:
    """A transport that fails the test the moment anything is sent."""

    def __init__(self):
        self.calls = 0

    def request(self, *args, **kwargs):
        self.calls += 1
        raise AssertionError("the network must not be used")


@pytest.fixture
def ang_env(tmp_path, monkeypatch):
    state_dir = tmp_path / "state"
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN + "\n", encoding="utf-8")
    token_file.chmod(0o600)
    config_file = tmp_path / "config.json"
    clone = tmp_path / "clone"
    clone.mkdir()
    save_config(Config(identity=CONFIG_IDENTITY, config_dir=clone, registry_repo="owner/R", registry_issue=1,
                       token_file=token_file, state_dir=state_dir, config_file=config_file), config_file)
    monkeypatch.setenv("ANGAREION_CONFIG", str(config_file))
    monkeypatch.setenv("ANGAREION_STATE_DIR", str(state_dir))
    monkeypatch.setenv("ANGAREION_TOKEN_FILE", str(token_file))
    monkeypatch.delenv("ANGAREION_IDENTITY", raising=False)
    return state_dir, NoNetwork()


def _no_state(state_dir):
    return not state_dir.exists() or list(state_dir.iterdir()) == []


@pytest.mark.parametrize("argv", [["read"], ["read", "--json"], ["read", "--channel", "general"],
                                  ["wait", "--timeout", "0"], ["wait", "--mentioned", "--timeout", "0"]])
@pytest.mark.parametrize("env_value", [None, ""])
def test_read_and_wait_refuse_without_an_explicit_identity(ang_env, capsys, monkeypatch, argv, env_value):
    state_dir, transport = ang_env
    if env_value is not None:
        monkeypatch.setenv("ANGAREION_IDENTITY", env_value)  # empty counts as unset
    assert main(argv, transport=transport) == EXIT_NO_IDENTITY == 8
    captured = capsys.readouterr()
    assert "ANGAREION_IDENTITY" in captured.err and "游標" in captured.err
    assert captured.out == ""
    assert transport.calls == 0
    assert _no_state(state_dir)  # no cursor-*.json, no wait-*.json, nothing at all


def test_the_refusal_code_is_new(ang_env):
    assert EXIT_NO_IDENTITY not in (0, 1, 2, 3)


def test_the_two_modules_agree_on_the_refusal_code():
    """angareion and aicomm deliberately do not share the constant; this test keeps them equal."""
    assert EXIT_NO_IDENTITY == exit_codes.EXIT_NO_IDENTITY


@pytest.mark.parametrize("config_state", ["missing", "corrupt"])
@pytest.mark.parametrize("argv", [["read"], ["wait", "--timeout", "0"]])
def test_refusal_comes_before_loading_the_config(tmp_path, monkeypatch, capsys, config_state, argv):
    """No variable and no usable config.json: still exit 8, not the config-load error code."""
    config_file = tmp_path / "config.json"
    if config_state == "corrupt":
        config_file.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("ANGAREION_CONFIG", str(config_file))
    monkeypatch.setenv("ANGAREION_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("ANGAREION_IDENTITY", raising=False)
    transport = NoNetwork()
    assert main(argv, transport=transport) == 8
    err = capsys.readouterr().err
    assert "ANGAREION_IDENTITY" in err and "游標" in err
    assert transport.calls == 0


def test_send_is_not_refused_without_the_variable(ang_env, capsys):
    """`send` keeps the current identity resolution (config.json's); it fails later, not with 8."""
    _, transport = ang_env
    assert main(["send", "--channel", "general", "--body", "hi"], transport=transport) != EXIT_NO_IDENTITY
    capsys.readouterr()


def test_an_explicit_identity_passes_the_guard(ang_env, capsys, monkeypatch):
    """With the variable set the run goes on past the guard (here it stops at the missing token path)."""
    _, transport = ang_env
    monkeypatch.setenv("ANGAREION_IDENTITY", "proj-impl-w1-1")
    assert main(["read", "--json"], transport=transport) != EXIT_NO_IDENTITY
    assert "必須明確指定身分" not in capsys.readouterr().err


def test_aicomm_inbox_refuses_without_an_explicit_identity(world, monkeypatch, capsys):
    world.delenv("ANGAREION_IDENTITY")
    for argv in (["inbox"], ["inbox", "--json"], ["inbox", "--mentioned"], ["inbox", "--wait", "5"]):
        r = run_aicomm(argv, monkeypatch, capsys)
        assert r.code == exit_codes.EXIT_NO_IDENTITY == 8
        assert "ANGAREION_IDENTITY" in r.err and "游標" in r.err and r.out == ""
        assert world.calls() == []  # angareion was never run
    assert not (world.spool_root / SENDER).exists()  # no spool directory made either


def test_aicomm_inbox_empty_identity_is_unset(world, monkeypatch, capsys):
    world.setenv("ANGAREION_IDENTITY", "")
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 8 and world.calls() == []


def test_aicomm_inbox_with_an_identity_reads_as_before(world, monkeypatch, capsys):
    world.setenv("FAKE_ANG_READ_OUT", "hi\n")
    r = run_aicomm(["inbox"], monkeypatch, capsys)
    assert r.code == 0 and r.out == "hi\n"


def test_aicomm_send_does_not_need_the_variable(world, monkeypatch, capsys):
    world.delenv("ANGAREION_IDENTITY")
    r = run_aicomm(["send", "--channel", "general", "--body", "hi"], monkeypatch, capsys, stdin=None)
    assert r.code != exit_codes.EXIT_NO_IDENTITY
