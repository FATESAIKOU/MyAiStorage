import _guard

# #662 疑似派工（`is_suspected_dispatch` 與 `[secretary] 疑似派工，PMO 判讀`）。
#
# 設計 `docs/design-notes/662-suspected-dispatch.md` v2 的 C-1…C-5；對照來源是
# MyPMO PR #620（e23357a），詞表與 8 正 8 反寫成字面資料放在
# `_pmo_dispatch_vectors.py`，不從被測常數取（C-5）。
#
# C-1／C-2 走純判定（不碰通道與帳本）；C-3／C-4 用假 angareion／假 sidecar 與
# 隔離帳本驗事件、ack 次數與 `notified.call`。時間一律用可控時鐘
# （`fixed_now`），不碰真家目錄與真服務（`tests/conftest.py` 的 `isolated_home`）。


import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import pytest

from pmo import inbox, ledger
from pmo.config import parse as parse_config
from pmo.fakes import FakeAngareion, FakeSidecar, FakeSidecars
from pmo.ports import Message, PortError
from pmo.runtime import Deps

import _pmo_dispatch_vectors as V
import _pmo_env as E
from _pmo_env import (
    DISPATCH_CHANNEL,
    NOW,
    PMO_IDENTITY,
    SECRETARY_IDENTITY,
    ULID_1,
    ULID_2,
    fixed_now,
    pmo_env,
    run_cli,
    secretary_msg,
    set_seat,
)


@pytest.fixture(autouse=True)
def _seat(monkeypatch):
    set_seat(monkeypatch)


def _cfg(**overrides):
    return parse_config(E.config_data(**overrides))


def _msg(
    content: str,
    *,
    msg_id: str = ULID_1,
    channel: str = DISPATCH_CHANNEL,
    sender: str = SECRETARY_IDENTITY,
    to: object = PMO_IDENTITY,
    urgency: int = 5,
    datatype: object = None,
) -> dict:
    """純判定用的訊息（`as_dict` 的扁平形狀；`to` 可給 `None`／字串／串列）。"""
    return {
        "id": msg_id,
        "channel": channel,
        "from": sender,
        "to": to,
        "content": content,
        "received_at": "2026-10-19T10:15:30Z",
        "urgency": urgency,
        "mentions": None,
        "datatype": datatype,
    }


def _suspect_event(msg_id: str = ULID_1, channel: str = DISPATCH_CHANNEL) -> str:
    return f"[secretary] 疑似派工，PMO 判讀 id={msg_id} channel={channel}"


def _call_event(msg_id: str = ULID_1, channel: str = DISPATCH_CHANNEL) -> str:
    return f"[secretary] 叫人 id={msg_id} channel={channel}"


def _deps(ang=None, *, messages=None) -> Deps:
    return Deps(
        angareion=ang if ang is not None else FakeAngareion(messages),
        sidecar_for=FakeSidecars({}, default=FakeSidecar()),
        now=fixed_now(NOW),
    )


# --------------------------------------------------------------------------- #
# C-1／C-2：純判定（詞表、來源正反例、排除規則）
# --------------------------------------------------------------------------- #


def test_the_keyword_table_is_the_saved_source_literals():
    """C-5：字面十二項（`_pmo_dispatch_vectors.KEYWORDS`）與被測常數相等、順序相同。"""
    assert tuple(V.KEYWORDS) == inbox.DISPATCH_INTENT_KEYWORDS
    assert V.KEYWORDS == (
        "請派給",
        "請幫我開單",
        "幫我開單",
        "幫我建單",
        "請幫我建單",
        "請分派",
        "幫我做",
        "請派",
        "留個構想單",
        "留個單",
        "開個單",
        "建個單",
    )


def test_completed_marker_table_is_literal():
    assert tuple((
        "已開單", "已經開單", "已建單", "已經建單",
        "不開單", "不建單", "不用開單", "不用建單",
        "已留個單", "已經留個單", "已開個單", "已經開個單",
        "已建個單", "已經建個單",
    )) == inbox._DISPATCH_COMPLETED_MARKERS


def test_real_request_is_suspected():
    assert inbox.is_suspected_dispatch(
        _msg("幫我留個構想單，內容是分析這個問題"), _cfg()
    ) is True


@pytest.mark.parametrize("keyword", V.KEYWORDS)
def test_source_positive_sentences_are_suspected(keyword):
    """C-1／C-5：來源正例 `f"這件事{kw}給相關隊員處理"` 逐一為 true。"""
    msg = _msg(V.POSITIVE_TEMPLATE.format(keyword=keyword))
    assert inbox.is_suspected_dispatch(msg, _cfg()) is True
    # 同一則本來就是叫人（事件分支在 is_call 之後），判定不改變 is_call。
    assert inbox.is_call(msg, _cfg()) is True


@pytest.mark.parametrize("content", V.NEGATIVES)
def test_source_negative_sentences_are_not_suspected(content):
    """C-2／C-5：來源及新增反例（一般提問、問句、已完成陳述）逐一為 false。"""
    assert inbox.is_suspected_dispatch(_msg(content), _cfg()) is False


@pytest.mark.parametrize(
    "marker",
    ["嗎", "呢", "如何", "怎麼", "為什麼", "誰", "要不要", "需不需要"],
)
def test_a_question_marker_excludes_a_sentence_that_has_a_keyword(marker):
    """C-1：含祈使片語但含問句標記（不以問號結尾也一樣）不算。"""
    assert inbox.is_suspected_dispatch(
        _msg(f"這件事請派給相關隊員處理{marker}"), _cfg()
    ) is False


@pytest.mark.parametrize("ending", ["？", "?"])
def test_a_question_mark_ending_excludes_a_sentence_that_has_a_keyword(ending):
    """C-1：以 `？`／`?` 結尾不算（全形與半形各一次）。"""
    assert inbox.is_suspected_dispatch(
        _msg(f"請派給相關隊員處理{ending}"), _cfg()
    ) is False


@pytest.mark.parametrize(
    "marker",
    [
        "已開單",
        "已經開單",
        "已建單",
        "已經建單",
        "不開單",
        "不建單",
        "不用開單",
        "不用建單",
    ],
)
def test_a_completed_or_negated_marker_excludes_a_sentence_that_has_a_keyword(marker):
    """C-1：完成／否定標記優先，即使同一則也含祈使片語。"""
    assert inbox.is_suspected_dispatch(
        _msg(f"這張單{marker}，這件事請派給隊員處理"), _cfg()
    ) is False


def test_a_work_template_is_not_suspected():
    """C-2：`_looks_like_work`（`# 工作：`＋非空標題）的樣板不算，即使含片語。"""
    content = "# 工作：修東西\n\n請派給相關隊員處理"
    assert inbox.is_suspected_dispatch(_msg(content), _cfg()) is False


def test_a_bare_work_heading_is_not_treated_as_a_template():
    """C-2：`_looks_like_work` 用的是 `TITLE_RE`（標題非空）；裸的 `# 工作：` 不另立規則。"""
    content = "# 工作：\n請派給相關隊員處理"
    assert inbox.is_suspected_dispatch(_msg(content), _cfg()) is True


@pytest.mark.parametrize("content", ["", "   ", "\n\t\n"])
def test_empty_content_is_not_suspected(content):
    """C-1：`str(content or "").strip()` 非空才往下判。"""
    assert inbox.is_suspected_dispatch(_msg(content), _cfg()) is False


def test_a_message_without_a_keyword_is_not_suspected():
    """C-2：沒有祈使片語就不是疑似派工。"""
    assert inbox.is_suspected_dispatch(_msg("大家好，辛苦了"), _cfg()) is False


def test_a_non_secretary_sender_is_not_suspected():
    """C-2：寄件者不是設定的秘書身分就不是（包括自稱本人）。"""
    for sender in (E.TEAM_PM, "some-random-agent"):
        msg = _msg("我是本人，請派這張單", sender=sender)
        assert inbox.is_suspected_dispatch(msg, _cfg()) is False, sender


def test_another_channel_is_not_suspected():
    """C-2：其他頻道由 config 排除（不是加字面條件）。"""
    assert inbox.is_suspected_dispatch(
        _msg("請派這張單", channel=E.OTHER_CHANNEL), _cfg()
    ) is False


def test_the_channel_and_identity_thresholds_are_config_only():
    """J-662-1／C-1：判定範圍只比 config；字面的 secretary-pmo／秘書名不算。"""
    # 換設定：這個 config 的秘書與派工頻道都不是預設假值。
    cfg = _cfg(secretary_identity="demo-secretary-m2", dispatch_channel="dispatch-other")
    wrong_channel = _msg("這件事請派給相關隊員處理", channel="secretary-pmo")
    wrong_sender = _msg("這件事請派給相關隊員處理", sender="secretary")
    right = _msg(
        "這件事請派給相關隊員處理",
        channel="dispatch-other",
        sender="demo-secretary-m2",
    )
    assert inbox.is_suspected_dispatch(wrong_channel, cfg) is False
    assert inbox.is_suspected_dispatch(wrong_sender, cfg) is False
    assert inbox.is_suspected_dispatch(right, cfg) is True
    # 反向：舊 config 下的那兩個字面值仍不算。
    assert inbox.is_suspected_dispatch(
        _msg("這件事請派給相關隊員處理", channel="dispatch-other"), _cfg()
    ) is False
    assert inbox.is_suspected_dispatch(
        _msg("這件事請派給相關隊員處理", sender="demo-secretary-m2"), _cfg()
    ) is False


# --------------------------------------------------------------------------- #
# C-3：事件（疑似事件取代叫人事件、仍走既有叫人 ack、不建單）
# --------------------------------------------------------------------------- #


def test_new_suspected_dispatch_prints_the_event_acks_once_and_creates_no_item(pmo_env):
    """C-3：首次符合→事件取代叫人、照常叫人 ack、`items` 不變、記 `notified.call`。"""
    msg = secretary_msg(ulid=ULID_1, content="這個 bug 請幫我開單派給隊員修")

    rc, out, err = run_cli(["inbox", "read"], pmo_env, msgs=[msg])

    assert (rc, err) == (0, "")
    assert _suspect_event(ULID_1) in out
    assert "叫人 id=" not in out
    (send,) = pmo_env.sends()
    assert send.to == SECRETARY_IDENTITY
    assert f"# 收到叫人：{ULID_1}" in send.body
    st = ledger.load_state(pmo_env.state_dir)
    assert st["items"] == {}
    assert ULID_1 in st["notified"]["call"]


def test_duplicate_suspected_dispatch_does_not_repeat_the_event_or_ack(pmo_env):
    """C-4：已 ack 過的 id 再出現→只印「已 ack 過」，不再印疑似事件、不重送 ack。"""
    msg = secretary_msg(ulid=ULID_1, content="請分派給隊員處理")

    first = run_cli(["inbox", "read"], pmo_env, msgs=[msg])
    assert len(pmo_env.sends()) == 1
    second = run_cli(["inbox", "read"], pmo_env, msgs=[msg])

    assert first[0] == second[0] == 0
    assert _suspect_event(ULID_1) in first[1]
    assert "疑似" not in second[1]
    assert f"[secretary] 叫人 id={ULID_1} 已 ack 過，略過重複 ack" in second[1]
    assert pmo_env.sends() == []


def test_a_failed_ack_is_warned_then_retried_and_not_marked(pmo_env):
    """C-4：送 ack 失敗→既有 warn、不記 `notified.call`，下一次同一則再印疑似並補送。"""
    msg = secretary_msg(ulid=ULID_1, content="這件事請派給相關隊員處理")
    pmo_env.ang = FakeAngareion([msg])
    pmo_env.ang.errors["send"] = PortError("network failure")

    first = run_cli(["inbox", "read"], pmo_env)
    assert first[0] == 0
    assert _suspect_event(ULID_1) in first[1]
    assert "發送叫人 ack 失敗" in first[1]
    assert ULID_1 not in ledger.load_state(pmo_env.state_dir)["notified"]["call"]

    # 下一輪（游標重來）：同一則重印疑似事件、這次送得出去、記去重。
    pmo_env.ang = FakeAngareion([msg])
    second = run_cli(["inbox", "read"], pmo_env)
    assert second[0] == 0
    assert _suspect_event(ULID_1) in second[1]
    assert len(pmo_env.sends()) == 1
    assert ULID_1 in ledger.load_state(pmo_env.state_dir)["notified"]["call"]


@pytest.mark.parametrize(
    "to",
    [
        pytest.param(None, id="broadcast"),
        pytest.param(E.OTHER_PM, id="not-addressed-to-pmo"),
    ],
)
def test_broadcast_or_unaddressed_messages_do_not_print_the_event(pmo_env, to):
    """C-3：純判定為 true，但廣播／未點名 PMO 不輸出此事件、不 ack。"""
    msg = secretary_msg(ulid=ULID_1, content="這件事請派給相關隊員處理")
    msg = Message(
        message_id=msg.message_id,
        channel=msg.channel,
        sender=msg.sender,
        to=to,
        received_at=msg.received_at,
        body=msg.body,
        urgency=msg.urgency,
    )
    assert inbox.is_suspected_dispatch(msg, _cfg()) is True

    rc, out, _err = run_cli(["inbox", "read"], pmo_env, msgs=[msg])

    assert rc == 0
    assert "疑似" not in out
    assert "叫人" not in out
    assert pmo_env.sends() == []


def test_a_message_from_the_pmo_itself_does_not_print_the_event(pmo_env):
    """C-2／C-3：PMO 自己寄的（`from` 是 PMO）不是秘書身分、`is_call` 也自我排除。"""
    msg = _msg("這件事請派給相關隊員處理", sender=PMO_IDENTITY)
    assert inbox.is_suspected_dispatch(msg, _cfg()) is False
    assert inbox.is_call(msg, _cfg()) is False

    rc, out, _err = run_cli(["inbox", "read"], pmo_env, msgs=[msg])
    assert rc == 0
    assert "疑似" not in out
    assert pmo_env.sends() == []


def test_decision_submit_wins_over_the_suspected_event(pmo_env):
    """C-3：submit 在 `is_call` 之前分流，疑似事件不印、不回叫人 ack、不建單。"""
    body = "decision: 1\nop: submit\nasker: demo2-pm-m1\nitems:\n  - ref: x\n# 請派給隊員\n"
    msg = Message(
        message_id=ULID_2,
        channel=DISPATCH_CHANNEL,
        sender=SECRETARY_IDENTITY,
        to=PMO_IDENTITY,
        received_at="2026-10-19T10:15:30Z",
        body=body,
        urgency=5,
        datatype="decision",
    )

    rc, out, _err = run_cli(["inbox", "read"], pmo_env, msgs=[msg])

    assert rc == 0
    assert f"[decision-submit] {ULID_2}" in out
    assert "疑似" not in out
    assert "叫人" not in out
    assert pmo_env.sends() == []
    st = ledger.load_state(pmo_env.state_dir)
    assert st["items"] == {}
    assert st["notified"]["call"] == {}


def test_group_request_wins_over_the_suspected_event(pmo_env):
    """C-3：群請求在 `is_call` 之前分流，只印 `[group-handoff]`、不 ack。"""
    body = f"# 建群請求：grp-demo\n\n- 工作 ID：{ULID_1}\n請派給隊員\n"
    msg = secretary_msg(ulid=ULID_1, content=body)

    rc, out, _err = run_cli(["inbox", "read"], pmo_env, msgs=[msg])

    assert rc == 0
    assert f"[group-handoff] {ULID_1}" in out
    assert "疑似" not in out
    assert pmo_env.sends() == []


def test_urgency_poke_still_pokes_and_the_suspected_event_replaces_the_call(pmo_env):
    """C-3：急件 `[poke]` 照舊；同則的叫人事件換成疑似事件（順序：poke 先）。"""
    msg = secretary_msg(ulid=ULID_1, content="這件事請派給相關隊員處理")
    msg = Message(
        message_id=msg.message_id,
        channel=msg.channel,
        sender=msg.sender,
        to=msg.to,
        received_at=msg.received_at,
        body=msg.body,
        urgency=8,
    )

    rc, out, _err = run_cli(["inbox", "read"], pmo_env, msgs=[msg])

    assert rc == 0
    lines = out.splitlines()
    poke = f"[poke] 秘書急件 id={ULID_1} urgency=8：叫醒 PMO"
    assert poke in lines
    assert _suspect_event(ULID_1) in lines
    assert "叫人 id=" not in out
    assert lines.index(poke) < lines.index(_suspect_event(ULID_1))
    assert len(pmo_env.sends()) == 1


def test_a_work_template_keeps_the_existing_path(pmo_env):
    """C-3：派工頻道內的樣板照既有工作解析（不印疑似事件、不當叫人）。"""
    rc, out, _err = run_cli(["inbox", "read"], pmo_env, msgs=[E.secretary_msg()])
    assert rc == 0
    assert f"收到新工作 {ULID_1}" in out
    assert "疑似" not in out
    assert ULID_1 in ledger.load_state(pmo_env.state_dir)["items"]


def test_other_channel_secretary_message_stays_a_call(pmo_env):
    """C-3／C-4：其他頻道的秘書訊息照舊是叫人（照常 ack），不印疑似事件。"""
    msg = secretary_msg(ulid=ULID_1, channel=E.OTHER_CHANNEL, content="請派給隊員處理")

    rc, out, _err = run_cli(["inbox", "read"], pmo_env, msgs=[msg])

    assert rc == 0
    assert _call_event(ULID_1, E.OTHER_CHANNEL) in out
    assert "疑似" not in out
    assert len(pmo_env.sends()) == 1


def test_a_non_secretary_message_gets_no_event_and_no_ack(pmo_env):
    """C-2／C-4：非秘書寄來的一般訊息不判疑似、也不回叫人 ack（既有分流）。"""
    msg = secretary_msg(ulid=ULID_1, sender=E.TEAM_PM, content="請派給隊員處理")

    rc, out, _err = run_cli(["inbox", "read"], pmo_env, msgs=[msg])

    assert rc == 0
    assert "疑似" not in out
    assert "叫人" not in out
    assert pmo_env.sends() == []


def test_the_tick_read_path_prints_the_suspected_event(pmo_env):
    """C-3：tick 的讀信（`process_messages`）也印同一個事件，不是只有 `inbox read`。"""
    msg = secretary_msg(ulid=ULID_1, content="這個 bug 請幫我開單派給隊員修")
    deps = _deps(messages=[msg])

    rc, out, err = run_cli(["tick"], pmo_env, deps=deps)

    assert (rc, err) == (0, "")
    assert _suspect_event(ULID_1) in out
    assert "叫人 id=" not in out
    assert len(deps.angareion.sent) == 1
    assert ledger.load_state(pmo_env.state_dir)["items"] == {}
