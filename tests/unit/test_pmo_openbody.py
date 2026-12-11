import _guard

import pytest
from pmo.openbody import build_open_body
from pmo.config import parse
from pmo.errors import SchemaError
from _pmo_env import config_data

ISSUE = "demo/repo#7"
ROLE = {"role": "impl", "data": "public", "task_length": "long", "issue": ISSUE}


def test_role_impl_review_and_reassignment():
    for fields in (ROLE, {**ROLE, "role": "rev", "exclude_family": ["claude-haiku"]},
                   {**ROLE, "supersedes": "old", "supersede_reason": "quota"}):
        assert build_open_body("n13a", **fields) == fields


@pytest.mark.parametrize("mode", ["legacy", "n13a"])
@pytest.mark.parametrize("agent", ["agy", "codex"])
def test_manual_preserves_caller_fields(mode, agent):
    body = {"agent": agent, "provider": "example", "model": "model", "issue": ISSUE,
            "harness": False, "agent_options": {"effort": "high"}, "agent_args": ["--x"]}
    assert build_open_body(mode, **body) == body


@pytest.mark.parametrize("key", ["agent", "provider", "subscription", "model"])
def test_role_rejects_manual_fields(key):
    with pytest.raises(ValueError, match=key):
        build_open_body("n13a", **{**ROLE, key: "x"})


@pytest.mark.parametrize("key", ["data", "task_length", "issue"])
def test_role_requires_fields(key):
    with pytest.raises(ValueError, match=key):
        build_open_body("n13a", **{k: v for k, v in ROLE.items() if k != key})


@pytest.mark.parametrize("key,value", [("role", "PM"), ("role", "PMO"), ("data", "bad"),
                                       ("task_length", "bad"), ("exclude_family", ["Bad!"]),
                                       ("exclude_family", "openai"), ("supersede_reason", "quota")])
def test_role_rejects_invalid_fields(key, value):
    with pytest.raises(ValueError, match=key):
        build_open_body("n13a", **{**ROLE, key: value})


def test_legacy_rejects_role():
    with pytest.raises(ValueError, match="role"):
        build_open_body("legacy", **ROLE)


@pytest.mark.parametrize("key", ["agent"])
def test_manual_requires_fields(key):
    body = {"agent": "codex", "provider": "p", "model": "m", "issue": ISSUE}
    del body[key]
    with pytest.raises(ValueError, match=key):
        build_open_body("legacy", **body)


def test_config_mode_default_roundtrip_and_validation():
    data = config_data()
    assert parse(data).role_resolve_mode == "legacy"
    data["role_resolve_mode"] = "n13a"
    config = parse(data)
    assert config.role_resolve_mode == "n13a"
    assert config.to_dict()["role_resolve_mode"] == "n13a"
    data["role_resolve_mode"] = "invalid"
    with pytest.raises(SchemaError, match="role_resolve_mode"):
        parse(data)


@pytest.mark.parametrize("mode", ["", "invalid", "N13A"])
def test_invalid_mode_rejected(mode):
    with pytest.raises(ValueError, match="role_resolve_mode"):
        build_open_body(mode, agent="codex")


@pytest.mark.parametrize("mode", ["legacy", "n13a"])
def test_manual_optional_fields(mode):
    assert build_open_body(mode, agent="codex") == {"agent": "codex"}
    assert build_open_body(mode, agent="codex", provider="p") == {"agent": "codex", "provider": "p"}
    with pytest.raises(ValueError, match="issue"):
        build_open_body(mode, agent="codex", issue="bad")
