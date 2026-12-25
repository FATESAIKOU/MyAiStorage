import _guard

import json

import pytest

from agora.agents import claude

SID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"

BAD_TYPES = [
    pytest.param(["user"], id="list"),
    pytest.param({"a": 1}, id="dict"),
    pytest.param(123, id="int"),
    pytest.param(3.14, id="float"),
    pytest.param(True, id="bool"),
    pytest.param(None, id="none"),
]


def _export_turns(tmp_path, objects):
    path = tmp_path / "session.jsonl"
    path.write_text("".join(json.dumps(o) + "\n" for o in objects), encoding="utf-8")
    return claude._exported(SID, path, tmp_path / "sidecar", label=path.name)[0].turns


@pytest.mark.parametrize("bad_type", BAD_TYPES)
def test_non_str_top_level_type_silent_dropped(tmp_path, capsys, bad_type):
    obj = {"type": bad_type}

    assert claude._turns([obj]) == []
    assert _export_turns(tmp_path, [obj]) == []
    err = capsys.readouterr().err
    assert "有 1 行不認得的頂層型別且沒有對話內容，已略過（?×1）" in err


@pytest.mark.parametrize("bad_type", BAD_TYPES)
def test_non_str_top_level_type_speaks(tmp_path, capsys, bad_type):
    obj = {"type": bad_type, "message": {"role": "user", "content": "hello"}}
    is_container = isinstance(bad_type, (list, dict))
    expected = [("user", ["[skip ?]" if is_container else f"[skip {bad_type}]"])]

    assert claude._speaks(obj) is True
    got_turns = claude._turns([obj])
    got_export = _export_turns(tmp_path, [obj])
    assert got_turns == expected
    assert got_export == expected
    if is_container:
        assert str(bad_type) not in got_turns[0][1][0]
        assert str(bad_type) not in got_export[0][1][0]
    assert capsys.readouterr().err == ""
