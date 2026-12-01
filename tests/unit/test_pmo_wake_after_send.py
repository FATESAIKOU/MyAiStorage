import _guard

# `pmo send` 送出後叫醒收件 PM（#660；設計 docs/design-notes/660-pmo-local-delivery.md v3）。
#
# 驗收對照設計 §2 的 C-1…C-6：
#
# - C-1／C-2：既有驗證失敗時不送信也不叫醒；成功路徑只送一次信、讀一次
#   後端時刻、寫一次 team 狀態，**狀態記成、鎖放掉之後**才叫醒（一次 poke）。
# - C-3：2xx 不多印；明確 404 與 409 `agent_not_running` 是 `[info]`（PM 還沒開／
#   已結束）；409 `agent_awaiting_answer` 另給一句「PM 正在等回答」的 `[info]`
#   （J-660-7，不叫人去 open）；其他 409 與其他非 2xx 是 `[warn] 叫醒遭側車拒絕
#   （HTTP …）`；連線失敗／逾時／沒有 HTTP 狀態是 `[warn] … 叫醒結果未知`；
#   叫醒時的實作例外印 `[warn] … 叫醒結果未知（‹例外型別›）`。這些情況 stdout
#   照報 id、exit 0，不重送也不重試。
# - C-4：worker team 不叫醒，印一行「由 MyPMO dispatch.py 負責」，不碰 sidecar。
# - C-5：`--no-ack` 不取消叫醒；未知旗標依 argparse 拒絕且不送信。
# - C-6：叫醒失敗不把已送出的信變成失敗、不重送。
#
# 全部用假 Angareion／GitHub／sidecar 與固定時鐘；不連真服務
# （`tests/conftest.py` 的 `isolated_home` 負責隔離）。

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent))  # noqa: E402

import json

import pytest

from pmo import teamstate
from pmo.fakes import FakeGithub, FakeSidecar, FakeSidecars
from pmo.ports import Message, PortError, SidecarError
from pmo.runtime import Deps

import _pmo_env as E
from _pmo_env import (
    PMO_IDENTITY,
    TEAM_KEY,
    TEAM_PM,
    PmoEnv,
    config_data,
    pmo_env,
    run_cli,
)

REPO = "demo/repo"
NUMBER = 7
TICKET = f"{REPO}#{NUMBER}"
ISSUE_TITLE = "叫醒要跟送信分開記"
ISSUE_BODY = "送出且狀態記成之後才叫醒；叫醒結果不改變結束碼。"
INSTRUCTIONS = f"請先回「收到 {TICKET}」，再照工單做。"
BACKEND_TIME = "2026-10-19T10:16:00Z"
NOW = E.NOW

#: 假 secret：前綴在執行時才組起來（檔案裡不留完整樣式）。
FAKE_SECRET = "sk" + "-ant-" + "x" * 40

#: 叫醒的固定句（設計 C-3；與 aicomm 的可執行動作提示相同）。
WAKE_TEXT = "有新訊息：請執行 aicomm inbox。"


class WakeAngareion(E.FakeAngareion):
    """`send` 把剛送出的信放回 `logged`，讓 `log --channel` 撈得到它（#355 高-1）。"""

    def send(self, **kwargs):  # type: ignore[override]
        message_id = super().send(**kwargs)
        self.logged.append(
            Message(
                message_id=message_id,
                channel=kwargs["channel"],
                sender=PMO_IDENTITY,
                to=kwargs["to"],
                received_at=BACKEND_TIME,
                body=kwargs["body"],
                urgency=kwargs.get("urgency"),
            )
        )
        return message_id


class NoReadBackAngareion(WakeAngareion):
    """`log --channel --since` 找不到剛送出的信：SentButNotRecorded 的路徑。"""

    def send(self, **kwargs):  # type: ignore[override]
        return E.FakeAngareion.send(self, **kwargs)  # 不把信放進 logged


def write_tick(env: PmoEnv) -> None:
    env.state_dir.mkdir(parents=True, exist_ok=True)
    (env.state_dir / "tick.json").write_text(
        json.dumps({"version": 1, "wake": {"every": "10m"}}, ensure_ascii=False),
        encoding="utf-8",
    )


def wake_deps(env: PmoEnv, *, ang=None, sidecar: FakeSidecar | None = None):
    """假三個埠＋固定時鐘；sidecar 上預設有 team PM（叫醒才走得通）。"""
    ang = ang if ang is not None else WakeAngareion()
    github = FakeGithub()
    github.add_issue(REPO, NUMBER, title=ISSUE_TITLE, body=ISSUE_BODY)
    write_tick(env)
    sidecar = sidecar if sidecar is not None else FakeSidecar()
    sidecar.add_agent(TEAM_PM)
    factory = FakeSidecars(default=sidecar)
    deps = Deps(angareion=ang, github=github, sidecar_for=factory, now=lambda: NOW)
    return ang, deps, factory


def run_send(
    env: PmoEnv,
    deps,
    *,
    body: str = "-",
    stdin_text: str = INSTRUCTIONS,
    identity: str = PMO_IDENTITY,
    extra: list[str] | None = None,
):
    argv = ["send", TEAM_KEY, TICKET, "--body", body, *(extra or [])]
    return run_cli(argv, env, deps=deps, stdin_text=stdin_text, identity=identity)


def team_state(env: PmoEnv) -> dict:
    return json.loads(env.team_file().read_text(encoding="utf-8"))


def lines_starting(err: str, prefix: str) -> list[str]:
    """stderr 裡以 `prefix` 開頭的行（設計：按前綴篩選，不要求整個 stderr 只有一行）。"""
    return [line for line in err.splitlines() if line.startswith(prefix)]


def one_line(err: str, prefix: str) -> str:
    """恰一行以 `prefix` 開頭（設計 C-3：每種結果恰一行符合其指定格式）。"""
    found = lines_starting(err, prefix)
    assert len(found) == 1, (prefix, err)
    return found[0]


def record_pokes(port: FakeSidecar) -> list[tuple[str, str, bool]]:
    """每一次 `poke` 的（目標、文字、interrupt）；失敗的那一次也算（C-3）。

    包住 fake 的方法而不是用 `on_call`：`on_call` 只帶方法名，而設計要求每一種
    叫醒結果都驗一次目標、文字與 `interrupt`。
    """
    seen: list[tuple[str, str, bool]] = []
    original = port.poke

    def spy(agent_id, *, text, interrupt=False):
        seen.append((agent_id, text, interrupt))
        return original(agent_id, text=text, interrupt=interrupt)

    port.poke = spy  # type: ignore[method-assign]
    return seen


def rewrite_sidecar_config(env: PmoEnv, sidecar: str) -> None:
    data = config_data()
    data["teams"][0]["sidecar"] = sidecar
    env.config_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


# --------------------------------------------------------------------------- #
# C-1：既有驗證失敗時不送信，也不叫醒
# --------------------------------------------------------------------------- #


def test_an_unknown_team_sends_nothing_and_does_not_wake(pmo_env):
    port = FakeSidecar()
    port.add_agent(TEAM_PM)
    attempts = record_pokes(port)
    _ang, deps, _factory = wake_deps(pmo_env, sidecar=port)

    rc, out, err = run_cli(
        ["send", "no-such-team", TICKET, "--body", "-"],
        pmo_env,
        deps=deps,
        stdin_text=INSTRUCTIONS,
    )

    assert rc == 1
    assert out == ""
    assert "未知的 team" in err
    assert attempts == []


def test_a_retired_team_sends_nothing_and_does_not_wake(pmo_env):
    port = FakeSidecar()
    port.add_agent(TEAM_PM)
    attempts = record_pokes(port)
    ang, deps, _factory = wake_deps(pmo_env, sidecar=port)
    data = json.loads(pmo_env.config_path.read_text(encoding="utf-8"))
    data["teams"][0]["retired"] = True
    pmo_env.config_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    rc, out, err = run_send(pmo_env, deps)

    assert rc == 1
    assert out == ""
    assert "已退役" in err
    assert ang.sent == []
    assert attempts == []
    assert not pmo_env.team_file().exists()


def test_another_identity_sends_nothing_and_does_not_wake(pmo_env):
    port = FakeSidecar()
    port.add_agent(TEAM_PM)
    attempts = record_pokes(port)
    ang, deps, _factory = wake_deps(pmo_env, sidecar=port)

    rc, out, err = run_send(pmo_env, deps, identity=E.OTHER_IDENTITY_WRONG)

    assert rc == 2
    assert out == ""
    assert "身分不符拒送" in err
    assert ang.sent == []
    assert attempts == []


def test_a_credential_shaped_body_sends_nothing_and_does_not_wake(pmo_env):
    port = FakeSidecar()
    port.add_agent(TEAM_PM)
    attempts = record_pokes(port)
    ang, deps, _factory = wake_deps(pmo_env, sidecar=port)

    rc, out, err = run_send(pmo_env, deps, stdin_text=f"順便附上金鑰：{FAKE_SECRET}")

    assert rc == 1
    assert out == ""
    assert "正文含憑證樣式" in err
    assert FAKE_SECRET not in out + err
    assert ang.sent == []
    assert attempts == []


# --------------------------------------------------------------------------- #
# C-2：一次送信、一次讀回、一次寫狀態，鎖放掉之後才叫醒
# --------------------------------------------------------------------------- #


def test_the_wake_is_one_poke_after_the_send_and_the_state(pmo_env):
    port = FakeSidecar()
    # 中-3：poke 當下就讀 team 狀態，斷言 message_id 已經記成（不是等結束後才讀）。
    state_at_poke: list[object] = []

    def snapshot(method: str) -> None:
        if method != "poke":
            return
        try:
            state_at_poke.append(team_state(pmo_env).get("message_id"))
        except OSError as error:  # 狀態檔不存在：留下原因，讓下面的斷言紅
            state_at_poke.append(error)

    port.on_call = snapshot
    ang, deps, factory = wake_deps(pmo_env, sidecar=port)

    rc, out, err = run_send(pmo_env, deps)

    assert (rc, err) == (0, "")
    (sent,) = ang.sent  # 只送一次
    assert len(ang.log_calls) == 1  # 讀回後端時刻一次
    assert state_at_poke == [sent.message_id]  # 狀態記成才叫醒（poke 當下已記）
    state = team_state(pmo_env)
    assert state["message_id"] == sent.message_id
    assert state["received_at"] == BACKEND_TIME
    assert f"[send] 指示信已送出 id={sent.message_id} 後端時刻={BACKEND_TIME}" in out
    # 一次 poke：那個 team 的 PM、固定句、不中斷（C-3）
    assert port.pokes == [(TEAM_PM, WAKE_TEXT, False)]
    # 打的是 team 自己的 sidecar 位址（設定裡的那一個）
    assert factory.addresses == ["http://127.0.0.1:8472"]


def test_the_wake_happens_after_the_team_lock_is_released(pmo_env):
    """`_record_dispatch` 的讀改寫在鎖內；poke 在它之後，鎖已經放掉。"""
    import fcntl
    import os

    def lock_held(env: PmoEnv) -> bool:
        lock_file = teamstate.lock_file(env.state_dir, TEAM_KEY)
        if not lock_file.exists():
            # 低-3：探針明確失敗，不要讓 FileNotFoundError 被 cli 的 broad except
            # 收成 warn 之後才在別處誤導。
            raise AssertionError(f"poke 時 team 鎖檔不存在：{lock_file}")
        fd = os.open(str(lock_file), os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            return True
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        finally:
            os.close(fd)

    port = FakeSidecar()
    at_poke: list[object] = []

    def probe(method: str) -> None:
        if method != "poke":
            return
        try:
            at_poke.append(lock_held(pmo_env))
        except AssertionError as error:  # 帶回測試，不被 cli 的叫醒例外處理吃掉
            at_poke.append(error)

    port.on_call = probe
    _ang, deps, _factory = wake_deps(pmo_env, sidecar=port)

    rc, _out, err = run_send(pmo_env, deps)

    assert (rc, err) == (0, "")
    assert at_poke == [False]  # 叫醒那一次，team 鎖沒被拿著


def test_a_state_write_failure_exits_2_and_does_not_wake(pmo_env, monkeypatch):
    """已送出但 team 狀態寫不進去：exit 2、說明本次未叫醒、不 poke（J-660-6）。"""
    port = FakeSidecar()
    attempts = record_pokes(port)
    ang, deps, _factory = wake_deps(pmo_env, sidecar=port)

    def broken_save(_state_dir, _key, _data):
        raise OSError("disk full")

    monkeypatch.setattr(teamstate, "save_state", broken_save)

    rc, out, err = run_send(pmo_env, deps)

    assert rc == 2
    assert out == ""
    assert "已送出" in err and "不要直接重送" in err
    assert ang.sent[0].message_id in err
    (not_woken,) = lines_starting(err, "[info]")
    assert "本次未叫醒" in not_woken
    assert ang.sent[0].message_id in not_woken
    assert attempts == []  # 沒有 poke（連嘗試都沒有）


def test_a_missing_backend_time_exits_2_and_does_not_wake(pmo_env):
    """讀不回後端時刻也是「已送出但沒記成」：不叫醒。"""
    port = FakeSidecar()
    attempts = record_pokes(port)
    ang = NoReadBackAngareion()
    _ang, deps, _factory = wake_deps(pmo_env, ang=ang, sidecar=port)

    rc, out, err = run_send(pmo_env, deps)

    assert rc == 2
    assert out == ""
    assert "已送出" in err and "不要直接重送" in err
    (not_woken,) = lines_starting(err, "[info]")
    assert "本次未叫醒" in not_woken
    assert attempts == []
    assert not pmo_env.team_file().exists()


# --------------------------------------------------------------------------- #
# C-3：叫醒的每一種結果恰一行，stdout 與結束碼不變
# --------------------------------------------------------------------------- #


def test_a_2xx_wake_adds_no_line(pmo_env):
    """2xx 只代表側車接受了（不證明已讀）；成功不多印一行。"""

    class _NoContent(FakeSidecar):
        def poke(self, agent_id, *, text, interrupt=False):
            super().poke(agent_id, text=text, interrupt=interrupt)
            return 204

    port = _NoContent()
    ang, deps, _factory = wake_deps(pmo_env, sidecar=port)

    rc, out, err = run_send(pmo_env, deps)

    assert (rc, err) == (0, "")
    assert port.pokes == [(TEAM_PM, WAKE_TEXT, False)]
    assert f"[send] 指示信已送出 id={ang.sent[0].message_id}" in out


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (404, "agent_not_found"),
        (404, "agent_not_running"),
        (409, "agent_not_running"),
    ],
    ids=["404-not-found", "404-not-running", "409-not-running"],
)
def test_a_404_or_409_agent_not_running_is_an_info_line_not_a_warning(pmo_env, status, code):
    """PM 還沒開或已結束是 send 在 open 前的預期情境：資訊、不是 warn（J-660-7）。"""
    port = FakeSidecar()
    port.add_agent(TEAM_PM)
    attempts = record_pokes(port)
    port.errors["poke"] = SidecarError(status=status, code=code, detail="x")
    ang, deps, _factory = wake_deps(pmo_env, sidecar=port)

    rc, out, err = run_send(pmo_env, deps)

    assert rc == 0
    assert f"[send] 指示信已送出 id={ang.sent[0].message_id}" in out
    info = one_line(err, "[info]")
    assert info == (
        f"[info] 訊息已送出 id={ang.sent[0].message_id}，"
        f"PM 尚未開啟或已結束；請依派工流程 open"
    )
    assert lines_starting(err, "[warn]") == []
    assert "重送" not in err and "勿重送" not in err
    assert attempts == [(TEAM_PM, WAKE_TEXT, False)]  # 一次 POST，不重試
    assert ang.sent  # 沒有因此再送一次信


def test_a_409_agent_awaiting_answer_says_the_pm_is_waiting_for_an_answer(pmo_env):
    """409 `agent_awaiting_answer`：PM 還活著、正在等回答；不叫人去 open（J-660-7）。"""
    port = FakeSidecar()
    port.add_agent(TEAM_PM)
    attempts = record_pokes(port)
    port.errors["poke"] = SidecarError(
        status=409, code="agent_awaiting_answer", detail="x"
    )
    ang, deps, _factory = wake_deps(pmo_env, sidecar=port)

    rc, out, err = run_send(pmo_env, deps)

    assert rc == 0
    (sent,) = ang.sent
    assert f"[send] 指示信已送出 id={sent.message_id}" in out
    info = one_line(err, "[info]")
    assert info == (
        f"[info] 訊息已送出 id={sent.message_id}，"
        f"PM 正在等回答，這次沒有叫醒；訊息已在信箱"
    )
    # 錯的指示（叫它在 PM 活著時 open）不能出現
    assert "open" not in err and "已結束" not in err
    assert lines_starting(err, "[warn]") == []
    assert attempts == [(TEAM_PM, WAKE_TEXT, False)]  # 一次 POST，不重試


def test_another_409_code_is_a_refusal_warning(pmo_env):
    """其他 409（例如 `agent_error`）是側車明確拒絕：`[warn]`，不是資訊（J-660-7）。"""
    port = FakeSidecar()
    port.add_agent(TEAM_PM)
    attempts = record_pokes(port)
    port.errors["poke"] = SidecarError(status=409, code="agent_error", detail="x")
    ang, deps, _factory = wake_deps(pmo_env, sidecar=port)

    rc, out, err = run_send(pmo_env, deps)

    assert rc == 0
    (sent,) = ang.sent
    assert f"[send] 指示信已送出 id={sent.message_id}" in out
    warn = one_line(err, "[warn]")
    assert warn == (
        f"[warn] 訊息已送出 id={sent.message_id}，叫醒遭側車拒絕（HTTP 409）"
    )
    assert lines_starting(err, "[info]") == []
    assert "agent_error" not in err  # 側車原文不外流（D-12）
    assert attempts == [(TEAM_PM, WAKE_TEXT, False)]


def test_a_500_is_reported_as_a_sidecar_refusal(pmo_env):
    port = FakeSidecar()
    port.add_agent(TEAM_PM)
    attempts = record_pokes(port)
    port.errors["poke"] = SidecarError(status=500, code="sidecar_busy", detail="x")
    ang, deps, _factory = wake_deps(pmo_env, sidecar=port)

    rc, out, err = run_send(pmo_env, deps)

    assert rc == 0
    assert f"[send] 指示信已送出 id={ang.sent[0].message_id}" in out
    warn = one_line(err, "[warn]")
    assert warn == (
        f"[warn] 訊息已送出 id={ang.sent[0].message_id}，叫醒遭側車拒絕（HTTP 500）"
    )
    assert lines_starting(err, "[info]") == []
    assert "sidecar_busy" not in err  # 側車原文不外流（D-12）
    assert attempts == [(TEAM_PM, WAKE_TEXT, False)]


@pytest.mark.parametrize(
    ("error", "suffix"),
    [
        (SidecarError(detail="sidecar 連不上（ConnectionRefusedError）"), ""),
        (SidecarError(detail="sidecar 連不上（TimeoutError）"), ""),
        (PortError("叫醒的回應讀不懂"), "（PortError）"),
    ],
    ids=["connection-refused", "timeout", "bad-port-answer"],
)
def test_an_unknown_wake_is_a_warning_and_the_letter_stays_sent(pmo_env, error, suffix):
    """連線失敗／逾時／沒有可用 HTTP 狀態：結果未知，不重送、不改結束碼（C-6）。

    埠契約以外的例外（這裡的 `PortError`）在括號裡帶例外型別名（J-660-7 低-1），
    但不印訊息內容（D-12）。連不上／逾時的 `SidecarError` 沒有可用的 HTTP 狀態，
    既有的「叫醒結果未知」維持原樣。
    """
    port = FakeSidecar()
    port.add_agent(TEAM_PM)
    attempts = record_pokes(port)
    port.errors["poke"] = error
    ang, deps, _factory = wake_deps(pmo_env, sidecar=port)

    rc, out, err = run_send(pmo_env, deps)

    assert rc == 0
    (sent,) = ang.sent  # 只送了一次信
    assert f"[send] 指示信已送出 id={sent.message_id}" in out
    warn = one_line(err, "[warn]")
    assert warn == f"[warn] 訊息已送出 id={sent.message_id}，叫醒結果未知{suffix}"
    assert lines_starting(err, "[info]") == []
    assert attempts == [(TEAM_PM, WAKE_TEXT, False)]  # 一次 POST，沒有重試
    assert team_state(pmo_env)["message_id"] == sent.message_id  # 狀態照記


# --------------------------------------------------------------------------- #
# C-4：worker team 不叫醒，只印一行交給 MyPMO
# --------------------------------------------------------------------------- #


def test_a_worker_team_prints_the_my_pmo_line_and_wakes_nothing(pmo_env):
    rewrite_sidecar_config(pmo_env, "worker")
    port = FakeSidecar()
    port.add_agent(TEAM_PM)
    attempts = record_pokes(port)
    ang, deps, factory = wake_deps(pmo_env, sidecar=port)

    rc, out, err = run_send(pmo_env, deps)

    assert rc == 0
    (sent,) = ang.sent
    assert f"[send] 指示信已送出 id={sent.message_id}" in out
    info = one_line(err, "[info]")
    assert info == (
        f"[info] 訊息已送出 id={sent.message_id}；"
        f"worker team 的叫醒由 MyPMO dispatch.py 負責"
    )
    assert lines_starting(err, "[warn]") == []
    assert attempts == []  # 沒有 poke
    assert factory.addresses == []  # 也沒有去查那個 sidecar
    assert team_state(pmo_env)["message_id"] == sent.message_id


# --------------------------------------------------------------------------- #
# C-5：`--no-ack` 不取消叫醒；未知旗標不送信
# --------------------------------------------------------------------------- #


def test_no_ack_still_wakes_a_local_team(pmo_env):
    port = FakeSidecar()
    ang, deps, _factory = wake_deps(pmo_env, sidecar=port)

    rc, out, err = run_send(pmo_env, deps, extra=["--no-ack"])

    assert (rc, err) == (0, "")
    assert "[send] 這是通知，不要求回覆收到。" in out
    assert port.pokes == [(TEAM_PM, WAKE_TEXT, False)]


def test_no_ack_still_prints_the_worker_line(pmo_env):
    rewrite_sidecar_config(pmo_env, "worker")
    port = FakeSidecar()
    ang, deps, _factory = wake_deps(pmo_env, sidecar=port)

    rc, out, err = run_send(pmo_env, deps, extra=["--no-ack"])

    assert rc == 0
    assert "[send] 這是通知，不要求回覆收到。" in out
    info = one_line(err, "[info]")
    assert "MyPMO dispatch.py" in info
    assert port.pokes == []


@pytest.mark.parametrize("flag", ["--no-wake", "--require-wake"])
def test_an_unknown_wake_flag_is_exit_1_and_sends_nothing(pmo_env, flag):
    port = FakeSidecar()
    port.add_agent(TEAM_PM)
    attempts = record_pokes(port)
    ang, deps, _factory = wake_deps(pmo_env, sidecar=port)

    rc, out, err = run_send(pmo_env, deps, extra=[flag])

    assert rc == 1
    assert out == ""
    assert flag in err
    assert ang.sent == []
    assert attempts == []


# --------------------------------------------------------------------------- #
# C-6：叫醒的異常不使送信重送、也不把它變成失敗
# --------------------------------------------------------------------------- #


def test_a_wake_that_crashes_neither_resends_nor_fails(pmo_env):
    """側車的實作爆在 poke 裡時，信已經送出：exit 0、一次送信、一次嘗試。"""

    class _Exploding(FakeSidecar):
        def poke(self, agent_id, *, text, interrupt=False):
            if self.on_call is not None:
                self.on_call("poke")
            raise RuntimeError("adapter bug")

    port = _Exploding()
    port.add_agent(TEAM_PM)
    attempts = record_pokes(port)
    ang, deps, _factory = wake_deps(pmo_env, ang=WakeAngareion(), sidecar=port)

    rc, out, err = run_send(pmo_env, deps)

    assert rc == 0  # 不是 traceback、也不是「送不出去」
    (sent,) = ang.sent  # 沒有重送
    assert f"[send] 指示信已送出 id={sent.message_id}" in out
    warn = one_line(err, "[warn]")
    # 低-1：括號裡帶例外型別名，不印訊息內容（D-12）
    assert warn == (
        f"[warn] 訊息已送出 id={sent.message_id}，叫醒結果未知（RuntimeError）"
    )
    assert "adapter bug" not in err
    assert attempts == [(TEAM_PM, WAKE_TEXT, False)]
    assert team_state(pmo_env)["message_id"] == sent.message_id
