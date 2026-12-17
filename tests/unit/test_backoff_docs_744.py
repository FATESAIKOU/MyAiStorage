"""#744 PR-C0: what agora says about the back-off - capabilities (C-39) and the honest text (C-41)."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import json
import re
from pathlib import Path

from agora import backoff, cli

ROOT = Path(cli.__file__).resolve().parents[2]
README = (ROOT / "README.md").read_text(encoding="utf-8")


def test_c39_capabilities_declare_the_back_off(capsys):
    assert cli.main(["capabilities", "--json"]) == 0
    caps = json.loads(capsys.readouterr().out)["capabilities"]
    assert caps["version"] > 16                                   # one more than before; never pinned to a number
    assert caps["backoff_state_file"] == "rate-state.json" == backoff.STATE_FILE
    assert caps["backoff_scope"] == "per-state-dir"
    assert caps["backoff_env"] == ["AGORA_BACKOFF_BASE_SECONDS", "AGORA_BACKOFF_MAX_SECONDS",
                                   "AGORA_UPLOAD_YIELD_SECONDS",     # C1d, C-39: the uploader's give-way to reads
                                   "AGORA_RCLONE_RETRIES", "AGORA_RCLONE_LOW_LEVEL_RETRIES"]


def test_c39_the_payload_is_a_fresh_copy_each_time():
    from agora import fingerprint
    first = fingerprint.capabilities_payload()
    first["capabilities"]["backoff_env"].append("X")
    assert "X" not in fingerprint.capabilities_payload()["capabilities"]["backoff_env"]


def test_c39_c1c_announces_the_exit_code_it_now_prints(capsys):
    """C0 left the tripwire `rate_limited_exit_code not in cli`; C1c prints 12, so it is announced (C-39)."""
    assert cli.main(["capabilities", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["cli"]["rate_limited_exit_code"] == 12 == cli.EXIT_RATE_LIMITED


def _section() -> str:
    start = README.index("## Drive 限流時的退避")
    return README[start:README.index("\n## ", start + 3)]


def test_c41_the_readme_says_what_it_can_and_cannot_do():
    text = _section()
    assert "rate-state.json" in text
    assert "共用同一個 OAuth client 時，Drive 的配額是所有使用者" in text
    assert "刪掉這個檔就是重設" in text
    assert "專用的 OAuth client" in text
    for word in backoff.ENV_NAMES:
        assert word in text


def test_c41_no_claim_of_fairness_or_of_never_being_limited():
    source = (ROOT / "src" / "agora" / "backoff.py").read_text(encoding="utf-8")
    for name, text in (("README section", _section()), ("backoff.py", source)):
        for banned in ("全域公平", "保證不被限流", "全域", "公平", "協調"):
            assert banned not in text, f"{name} says {banned!r}"
    assert not re.search(r"guarantee[sd]? .*rate", source, re.IGNORECASE)
