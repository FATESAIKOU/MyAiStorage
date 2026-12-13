"""The user-facing docs carry the private-info reminder (#52)."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
DOCS = REPO / "docs" / "angareion.md"


def test_docs_carry_the_private_info_reminder():
    """The reminder section is in docs/angareion.md; deleting it fails this test."""
    text = DOCS.read_text(encoding="utf-8")
    assert "私人資訊" in text
    assert "不要在訊息裡放私人資訊" in text
    assert "參照 MyBrain" in text  # point the other side at MyBrain, not paste the content


def test_docs_state_the_ai_name_grammar_and_the_read_wide_rule():
    text = DOCS.read_text(encoding="utf-8")
    assert "<專案>-<角色>-<team>[-<序號>]" in text
    assert "src/ainame" in text  # where the grammar and the vectors live
    assert "讀信用寬的" in text
    assert "mylinuxpool-impl-w1-1" in text
    # The old grammar is documented as read-only, not as something to send.
    assert "MyLinuxPool-impl-2" in text
    assert "群組位址（`@…`）期 3 才有" in text


def test_docs_explain_the_environment_identity_switches_the_cursor_too():
    text = DOCS.read_text(encoding="utf-8")
    assert "ANGAREION_IDENTITY" in text
    assert "cursor-<AI 名>.json" in text
    assert "wait-<AI 名>.json" in text


def test_docs_state_that_only_half_width_spaces_are_forgiven():
    """R3/R4: the docs must not promise a trim the tool does not do."""
    text = DOCS.read_text(encoding="utf-8")
    assert "`--to` 只原諒半形空格" in text
    assert "換行、tab、CR 不會被去掉" in text
    assert "不修剪空白" in text


def test_docs_explain_mentions_in_reply_to_and_the_upgrade_order():
    text = (REPO / "docs" / "angareion.md").read_text(encoding="utf-8")
    for needle in ("--mention", "--in-reply-to", "--mentioned", "mentions: [", "mention:<AI 名>:<channel>"):
        assert needle in text
    assert "廣播不算" in text
    assert "`--mention` 可以用了" in text and "讀得懂 `mentions`" in text
    assert "先升級" not in text
    assert "送嚴讀寬" in text


def test_docs_say_the_first_mentioned_read_starts_from_the_beginning():
    text = DOCS.read_text(encoding="utf-8")
    assert "第一次用 `--mentioned` 沒有游標，會從頭讀" in text
    assert "先用 `--since`" in text


def test_docs_explain_a_new_identitys_first_read():
    """#224: own messages from the start; older broadcasts only from the backend's now."""
    text = DOCS.read_text(encoding="utf-8")
    assert "新身分的第一次 `read`" in text
    assert "寄給自己的照舊從頭讀" in text
    assert "只讀「現在」之後的" in text
    assert "`--channel` 與 `--mentioned` 的第一次讀不受影響" in text
    assert "`Date`" in text  # the backend's own time, not this machine's clock
    assert "後端自己的時刻" in text


def test_docs_say_wait_uses_a_fixed_window_without_committing():
    text = DOCS.read_text(encoding="utf-8")
    line = next(line for line in text.splitlines() if "`wait` 不提交游標" in line)
    assert "固定使用該次窗口" in line and "較晚下限" in line


def test_docs_limit_idle_wait_to_agents_nobody_pokes():
    text = DOCS.read_text(encoding="utf-8")
    line = next(l for l in text.splitlines() if "閒著時誰來 `wait`" in l)
    assert "只有沒有人會 poke 的 agent，才用 `angareion wait` → `angareion read` 當唯一的讀者" in line
    assert "閒著就結束這一輪、等 poke" in line
    assert "不跑背景 `wait → read` 迴圈" in line
    assert "同一個身分只留一個讀者" in line


def test_docs_say_a_corrupt_cursor_file_also_makes_a_new_identity():
    """A cursor file that is not JSON is no cursor: unread old broadcasts get skipped."""
    text = DOCS.read_text(encoding="utf-8")
    line = next(l for l in text.splitlines() if "刪掉游標檔就等於從頭讀" in l)
    assert "游標檔壞掉（不是合法 JSON）時也當成沒有游標" in line
    assert "新身分" in line
    assert "尚未讀的舊廣播會被略過" in line
    assert "`--since` 補讀" in line
