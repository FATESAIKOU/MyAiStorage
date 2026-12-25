import _guard

import json

import pytest

from agora.agents import claude

SID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"

BAD_TYPES = [
    pytest.param(123, id="int"),
    pytest.param(3.14, id="float"),
    pytest.param(True, id="bool"),
    pytest.param(["text"], id="list"),
    pytest.param({"a": 1}, id="dict"),
]


def _export_turns(tmp_path, objects):
    path = tmp_path / "session.jsonl"
    path.write_text("".join(json.dumps(o) + "\n" for o in objects), encoding="utf-8")
    return claude._exported(SID, path, tmp_path / "sidecar", label=path.name)[0].turns


@pytest.mark.parametrize("bad_type", BAD_TYPES)
@pytest.mark.parametrize("top_type", ["user", "assistant"])
def test_non_str_block_type_user_and_assistant(tmp_path, top_type, bad_type):
    obj = {"type": top_type, "message": {"role": top_type, "content": [{"type": bad_type}]}}
    expected = [(top_type, ["[skip ]"])]

    assert claude._turns([obj]) == expected
    assert _export_turns(tmp_path, [obj]) == expected


@pytest.mark.parametrize("bad_type", BAD_TYPES)
def test_non_str_block_type_unknown_top_level_speaks(tmp_path, bad_type):
    obj = {"type": "zz-unknown", "message": {"role": "user", "content": [{"type": bad_type}]}}
    expected = [("user", ["[skip zz-unknown]"])]

    assert claude._speaks(obj) is True
    assert claude._turns([obj]) == expected
    assert _export_turns(tmp_path, [obj]) == expected
