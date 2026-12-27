"""The agora command over a fake rclone and a fake agent (test-plan U-CLI)."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import json
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from agora import cli, store
from agora import header as h
from agora.agents.base import AgentError, Exported, Launch, format_reading
from _round_seam import in_process_start_child

FAKE_RCLONE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"
FAKE_OPENCODE = Path(__file__).resolve().parent.parent / "fakes" / "fake_opencode.py"
OC_FIX = Path(__file__).resolve().parent.parent / "fixtures" / "opencode"


class FakeAgent:
    """Stores sessions in memory; launching 'talks' by appending a message."""

    name = "opencode"

    def __init__(self):
        self.sessions: dict[str, list[str]] = {"ses_a": ["把 CSV 轉成 Markdown 表格", "好的，三個步驟"]}
        self.launched: list[Launch] = []
        self.speak = True
        self.prompts: list = []
        self.answers: list = []          # canned summarize answers, used first

    def _exported(self, sid):
        msgs = self.sessions[sid]
        return Exported(session_id=sid, raw=json.dumps({"id": sid, "m": msgs}, ensure_ascii=False).encode(),
                        dir="/tmp", title=msgs[0][:20], created_at="2026-10-01T00:00:00Z",
                        agent_version="9.9", message_count=len(msgs))

    def export(self, sid):
        return self._exported(sid)

    def turns(self, raw):
        msgs = json.loads(raw)["m"]
        return [("user" if i % 2 == 0 else "assistant", [m]) for i, m in enumerate(msgs)]

    def native(self, turns):
        return json.dumps({"id": "synth", "m": ["\n".join(lines) for _role, lines in turns]},
                          ensure_ascii=False).encode()

    def append_native(self, raw, turns):
        """The raw as it is, with `turns` hung on the end (Agent protocol, e080004).

        This fake files the user turn at the odd position, so an odd count is a question
        nobody answered: the stand-in reply goes in first, as an adapter does.
        """
        msgs = list(json.loads(raw)["m"])
        if len(msgs) % 2:
            msgs.append(cli.NO_REPLY)
        msgs += ["\n".join(lines) for _role, lines in turns]
        return json.dumps({"id": "appended", "m": msgs}, ensure_ascii=False).encode()

    def summarize(self, prompt, workdir):
        self.prompts.append((prompt, workdir))
        if self.answers:
            return self.answers.pop(0), "fake-model"
        first = prompt.split("以下是 Session 的內容：", 1)[1].strip().splitlines()
        return "```json\n" + json.dumps({"purpose": f"處理：{first[1] if len(first) > 1 else ''}",
                                         "decisions": [{"decision": "先列步驟", "reason": "使用者要求"}],
                                         "progress": "列完了", "open_questions": []},
                                        ensure_ascii=False) + "\n```", "fake-model"

    def start_native(self, raw, workdir):
        new = f"ses_n{len(self.sessions)}"
        self.sessions[new] = list(json.loads(raw)["m"])
        launch = Launch(argv=["true"], cwd=str(workdir), agent_session_id=new, before_count=len(self.sessions[new]))
        self.launched.append(launch)
        return launch

    def collect(self, launch):
        if self.speak:
            self.sessions[launch.agent_session_id].append("接著做完了")
        exported = self._exported(launch.agent_session_id)
        return exported if exported.message_count > launch.before_count else None


@pytest.fixture
def env(tmp_path, monkeypatch):
    remote = tmp_path / "remote"
    remote.mkdir()
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE_RCLONE} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    agent = FakeAgent()
    monkeypatch.setattr(cli, "load_agent", lambda name: agent)
    monkeypatch.setattr(cli, "_start_child", in_process_start_child)
    return agent


def _to_drive(agora_id):
    """#824: a write-back command asks Drive about its source first and takes Drive's version when it differs. A test
    that tampers with the session on this machine only has to put the same files on Drive too (what another machine's
    edit would do), or Drive's untouched version comes back over the tampering."""
    ulid = agora_id.split(":")[1]
    shutil.copytree(store.Paths.from_env().mirror / ulid, Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions" / ulid,
                    dirs_exist_ok=True)


def run(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out.strip(), out.err


def test_import_then_search(env, capsys):
    code, out, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode",
                       "--header", "title=CSV 規劃", "--header", "description=先做讀取")
    assert code == 0 and out.startswith("agora:")
    code, found, _ = run(capsys, "search", "session", "--filter", "text~=表格", "--no-sync")
    assert found.split()[0] == out
    hdr, _ = h.split_document((store.Paths.from_env().mirror / out.split(":")[1] / "session.md").read_text())
    assert hdr["title"] == "CSV 規劃" and hdr["description"] == "先做讀取"
    assert hdr["agora"]["source"]["session_id"] == "ses_a" and hdr["agora"]["relation"] == "import"


def test_reimport_unchanged_keeps_id(env, capsys):
    _, first, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    _, second, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert first == second


def test_reimport_changed_without_children_updates_same_id(env, capsys):
    _, first, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    env.sessions["ses_a"].append("新的一則")
    _, second, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert first == second


def test_reimporting_the_agent_session_a_continue_moved_past_is_a_session_of_its_own(env, capsys):
    _, first, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    run(capsys, "continue", "session", first, "--agent", "opencode", "--dir", "/tmp")
    env.sessions["ses_a"].append("來源端又改了")
    _, second, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert second != first


def test_reimport_with_fewer_content_turns_is_refused_with_next_steps(env, capsys):
    """2.7/N1: the new export has fewer turns with content - do not overwrite, and
    say what to do instead (cross-agent continue, or continue-then-reimport)."""
    _, first, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    env.sessions["ses_a"].pop()  # the source lost a turn with content
    code, out, err = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert code != 0
    assert "比原本少" in err and "跨 agent" in err and "分支" in err
    assert "--fork" not in err  # M-1: fork does not branch, so it must not be suggested
    # the stored version is untouched: reimporting the full transcript still lands there
    env.sessions["ses_a"].append("好的，三個步驟")
    _, second, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert second == first


def test_reimport_refusal_next_step_branches_without_fork(env, capsys):
    """M-1: following the refusal message works - a non-fork continue branches the
    Session, so reimporting the shorter source then saves as new instead of being
    refused again."""
    _, first, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    env.sessions["ses_a"].pop()  # the source lost a turn with content
    code, _, err = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert code != 0 and "--fork" not in err
    run(capsys, "continue", "session", first, "--agent", "opencode", "--dir", "/tmp")
    code, second, err = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert code == 0, err
    assert second != first


def test_reimport_after_contentless_continue_is_still_refused(env, capsys):
    """N-1: continuing without new conversation leaves no child version, so a
    further reimport is still refused - and the message says a continue needs
    new conversation to count as a branch."""
    _, first, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    env.sessions["ses_a"].pop()  # the source lost a turn with content
    code, _, err = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert code != 0
    env.speak = False  # the agent says nothing new
    _, _, err = run(capsys, "continue", "session", first, "--agent", "opencode", "--dir", "/tmp")
    assert "沒有新內容" in err
    code, _, err = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert code != 0
    assert "至少一則新對話" in err


def test_reimport_losing_only_empty_turns_still_updates(env, capsys):
    """2.7/N1: a legit undo drops empty turns - that is not "less conversation"."""
    _, first, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    env.sessions["ses_a"].insert(1, "")  # an empty turn in the middle of the stored version
    _, second, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert second == first  # updated in place (more total, same content)
    env.sessions["ses_a"].remove("")  # the undo takes the empty turn away again
    _, third, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert third == first  # only an empty turn vanished: still updates, not refused


def test_reimport_without_old_raw_comparison_says_so_loudly(env, capsys, monkeypatch):
    """N-2(a): the old raw cannot be read (StoreError) - the update proceeds but
    stderr says the shrink check was skipped."""
    _, first, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    env.sessions["ses_a"].append("新的一則")

    def missing(*args, **kwargs):
        raise store.StoreError("ZZSTORE 舊的不見了")

    monkeypatch.setattr(store, "fetch_raw", missing)
    code, second, err = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert code == 0 and second == first
    assert "沒做「變少不覆蓋」比對" in err


def test_reimport_with_unparsable_old_raw_still_updates_loudly(env, capsys, monkeypatch):
    """N-2(a): the old raw parses to something turns() rejects (AgentError) - same
    fail-open with the same loud note, not a refusal and not silence."""
    _, first, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    env.sessions["ses_a"].append("新的一則")
    monkeypatch.setattr(store, "fetch_raw", lambda *args, **kwargs: b'{"id": "ses_a"}')
    orig = env.turns

    def turns(raw):
        try:
            return orig(raw)
        except (KeyError, ValueError) as e:
            raise AgentError(f"ZZBAD 舊 raw 讀不了：{e}")

    monkeypatch.setattr(env, "turns", turns)
    code, second, err = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert code == 0 and second == first
    assert "沒做「變少不覆蓋」比對" in err


def test_reimport_unchanged_does_not_fetch_old_raw(env, capsys, monkeypatch):
    """N-2(b)/L-4: identical bytes need no comparison - the old raw is not even
    fetched, with or without header-only updates."""
    _, first, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    calls = []
    real = store.fetch_raw

    def counting(*args, **kwargs):
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(store, "fetch_raw", counting)
    code, second, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert code == 0 and second == first
    code, _, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode",
                     "--header", "title=ZZ")
    assert code == 0
    assert calls == []


def test_new_and_unexpected_errors_are_not_swallowed(env, capsys, monkeypatch):
    """N-2(c): a failure on the new side was never inside the guard's try, and an
    unexpected old-side error type is not mistaken for "old raw missing" - both
    surface instead of silently overwriting."""
    _, first, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    env.sessions["ses_a"].append("新的一則")
    new_bytes = json.dumps({"id": "ses_a", "m": list(env.sessions["ses_a"])},
                           ensure_ascii=False).encode()
    orig = env.turns

    def turns(raw):
        if raw == new_bytes:
            raise AgentError("ZZBAD 新的壞了")
        return orig(raw)

    monkeypatch.setattr(env, "turns", turns)
    code, _, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert code != 0

    def turns2(raw):
        if len(json.loads(raw)["m"]) == 2:  # the stored old raw: unexpected error type
            raise RuntimeError("ZZBUG 非預期")
        return orig(raw)

    monkeypatch.setattr(env, "turns", turns2)
    code, _, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert code != 0


def test_continue_writes_back_into_the_same_session(env, capsys):  # design 5.4, user's call
    _, parent, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    code, out, _ = run(capsys, "continue", "session", parent, "--agent", "opencode", "--dir", "/tmp",
                       "--header", "tags=next")
    assert code == 0 and out == parent                       # no new session
    paths = store.Paths.from_env()
    hdr = store.Index(paths).header(parent.split(":")[1])
    assert hdr["agora"]["relation"] == "import" and hdr["tags"] == ["next"]
    assert hdr["agora"]["source"]["session_id"] == env.launched[-1].agent_session_id
    assert hdr["agora"]["previous_sources"] == ["opencode:ses_a"]
    assert "接著做完了" in (paths.mirror / parent.split(":")[1] / "session.md").read_text()
    assert env.launched[-1].agent_session_id.startswith("ses_n")   # same agent → native
    assert not list(paths.pending.glob("*.json"))
    assert len(store.Index(paths).search([])) == 1


def test_continuing_a_merge_turns_it_into_that_conversation(env, capsys):
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    _, m, _ = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    code, out, _ = run(capsys, "continue", "session", m, "--agent", "opencode", "--dir", "/tmp")
    hdr = store.Index(store.Paths.from_env()).header(m.split(":")[1])
    assert code == 0 and out == m and hdr["agora"]["relation"] == "continue" and "merge" not in hdr["agora"]
    assert [p["id"] for p in hdr["agora"]["parents"]] == [a, b] and hdr["agora"]["raw"]


def test_continue_with_nothing_new_saves_nothing(env, capsys):
    _, parent, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    env.speak = False
    code, out, err = run(capsys, "continue", "session", parent, "--agent", "opencode", "--dir", "/tmp")
    assert code == 0 and out == "" and "沒有新內容" in err


def test_merge_lays_out_one_checked_section_per_source(env, capsys):  # design v7 5.3
    _, a, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    env.sessions["ses_b"] = ["讀取 CSV", "只在 B 內文的一句"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    code, merged, _ = run(capsys, "merge", "session", f"{a},{b}", "--agent", "opencode")
    assert code == 0
    assert len(env.prompts) == 2                           # one AI call per source
    (pa, workdir), (pb, _) = env.prompts
    assert "把 CSV 轉成 Markdown 表格" in pa and "只在 B 內文的一句" not in pa   # each sees only its own
    assert "只在 B 內文的一句" in pb and pa.startswith(cli.SUMMARY_PROMPT)
    assert (workdir / ".git").is_dir()                     # opencode files the run under its own project
    paths = store.Paths.from_env()
    hdr = store.Index(paths).header(merged.split(":")[1])
    assert hdr["agora"]["relation"] == "merge" and [p["id"] for p in hdr["agora"]["parents"]] == [a, b]
    assert hdr["generated"]["by"] == "opencode/fake-model" and hdr["description"].startswith("合併 2 個 Session")
    assert hdr["status"] == "draft" and hdr["agora"]["merge"] == {"kind": "sections", "by": "opencode/fake-model",
                                                                 "prompt": cli.SUMMARY_PROMPT_VERSION}
    _, raw, _ = run(capsys, "show", "session", merged, "--raw")
    assert [sec["id"] for sec in json.loads(raw)["sections"]] == [a, b]
    _, out, _ = run(capsys, "show", "session", merged)
    assert f"### 「把 CSV 轉成 Markdown 表格」（原本是 opencode）\n`{a}`（原版：`agora show session {a}`）" in out
    assert "**目的**：處理：把 CSV 轉成 Markdown 表格" in out and "- 先列步驟 —— 理由：使用者要求" in out
    assert "**未解決**：\n- （沒有）" in out and f"- {b}「讀取 CSV」" in out
    assert "整體" not in out                                 # nothing across sources
    run(capsys, "continue", "session", merged, "--agent", "opencode", "--dir", "/tmp")
    loaded = env.sessions[env.launched[-1].agent_session_id]
    assert loaded[0].startswith(cli.MERGE_NOTE.format(by="opencode/fake-model")) and f"`{b}`" in loaded[0]
    assert "只在 B 內文的一句" not in "\n".join(loaded)       # the sources' text is not loaded
    assert loaded[1] == cli.MERGE_READY


def test_a_bad_answer_is_regenerated_then_gives_up(env, capsys):  # design v7: schema or retry
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    good = json.dumps({"purpose": "p", "decisions": [], "progress": "q", "open_questions": []})
    env.answers = ["不是 JSON", json.dumps({"purpose": "p"}), good]          # a: two bad, then good
    code, merged, _ = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    assert code == 0 and len(env.prompts) == 4
    retried = env.prompts[1][0]
    assert retried.index("上一次的輸出不合格") < retried.index("以下是 Session 的內容")   # never inside the session
    assert "required" in env.prompts[2][0]
    # a different pair, so the sections cached above are not reused (T1 R4)
    env.sessions["ses_c"] = ["另一段對話", "好"]
    _, c, _ = run(capsys, "import", "session", "--external-session-id", "ses_c", "--agent", "opencode")
    env.answers = ["{}", "{}", "{}"]
    code, out, err = run(capsys, "merge", "session", a, c, "--agent", "opencode")
    assert code == 2 and out == "" and "連續 3 次" in err


# --- T1 batch actions: import several, progress, re-runs (spec batch-commands) ---

def test_import_several_ids_at_once(env, capsys):  # R2
    for sid, text in [("ses_b", "讀取 CSV"), ("ses_c", "第三段")]:
        env.sessions[sid] = [text, "好"]
    code, out, err = run(capsys, "import", "session",
                         "--external-session-id", "ses_a,ses_b",
                         "--external-session-id", "ses_c", "--agent", "opencode")
    assert code == 0
    ids = out.split()
    assert len(ids) == 3 and len(set(ids)) == 3
    for n in (1, 2, 3):
        assert f"匯入 {n}/3" in err


def test_import_keeps_going_after_one_fails(env, capsys):  # R2
    env.sessions["ses_c"] = ["第三段", "好"]
    code, out, err = run(capsys, "import", "session",
                         "--external-session-id", "ses_a,ses_nope,ses_c", "--agent", "opencode")
    assert code != 0 and len(out.split()) == 2      # the two that worked
    assert "ses_nope" in err and "匯入 3/3" in err   # and the failure is named


def test_import_rerun_skips_what_is_done(env, capsys):  # R4
    env.sessions["ses_b"] = ["讀取 CSV", "好"]
    _, first, _ = run(capsys, "import", "session", "--external-session-id", "ses_a,ses_b",
                      "--agent", "opencode")
    code, again, _ = run(capsys, "import", "session", "--external-session-id", "ses_a,ses_b",
                         "--agent", "opencode")
    assert code == 0
    assert set(again.split()) == set(first.split())  # same ids, nothing rewritten


def test_import_progress_stays_off_stdout(env, capsys):  # R3
    _, out, err = run(capsys, "import", "session", "--external-session-id", "ses_a",
                      "--agent", "opencode")
    assert out.startswith("agora:") and len(out.split()) == 1
    assert "匯入 1/1" in err


def test_delete_rerun_skips_what_it_deleted(env, capsys):  # R4
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "好"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    run(capsys, "delete", "session", a, "--yes")
    code, out, err = run(capsys, "delete", "session", a, b, "--yes")
    assert code == 0
    assert out.split() == [b] and "已經不在了" in err and a in err
    assert "刪除 1/1" in err                        # only the one left was counted


def test_delete_reports_an_id_it_never_had(env, capsys):  # R4: a typo is not a skip
    _, a, _ = _import(capsys)
    code, _, err = run(capsys, "delete", "session", a, "agora:01K6NOSUCH0000000000000", "--yes")
    assert code == 1 and "找不到" in err


def test_delete_progress_counts_down(env, capsys):  # R3
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "好"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    code, out, err = run(capsys, "delete", "session", f"{a},", b, "--yes")
    assert code == 0 and len(out.split()) == 2
    assert "刪除 1/2" in err and "刪除 2/2" in err


def test_merge_reuses_a_summary_it_already_paid_for(env, capsys):  # R4
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "好"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    _, _, err = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    assert "來源 1/2" in err and "來源 2/2" in err
    calls = len(env.prompts)
    code, _, err = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    assert code == 0 and len(env.prompts) == calls    # no AI called the second time
    assert err.count("沿用") == 2


def test_merge_warns_when_the_summary_session_cannot_be_deleted(env, capsys, tmp_path,
                                                                 monkeypatch):
    """4.3: the merge writes its summaries through the real opencode path. When
    the session a summarize run used cannot be deleted, the merge still finishes:
    it warns and leaves the record for the next run (Y6) - it does not fail."""
    from agora.agents import opencode as oc
    fh = tmp_path / "fh"
    (fh / "opencode-sessions").mkdir(parents=True)
    for stem, session_id, words in (("first", "ses_ZZV2MERGE00000000001", "第一顆"),
                                    ("second", "ses_ZZV2MERGE00000000002", "第二顆")):
        payload = json.loads((OC_FIX / "oc-v2-basic.json").read_text(encoding="utf-8"))
        payload["info"]["id"] = session_id
        payload["messages"][0]["text"] = json.dumps(f"ZZ {words}：把 CSV 轉成表格", ensure_ascii=False)
        (fh / "opencode-sessions" / f"{stem}.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    wrapper = tmp_path / "opencode"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE_OPENCODE} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_HOME", str(fh))
    monkeypatch.setenv("AGORA_OPENCODE_CMD", str(wrapper))
    monkeypatch.setenv("FAKE_OPENCODE_SUMMARIZE", "v2")
    monkeypatch.setenv("FAKE_OPENCODE_FAIL", "delete")
    monkeypatch.setenv("FAKE_OPENCODE_REPLY", json.dumps(
        {"purpose": "P", "decisions": [], "progress": "Q", "open_questions": []},
        ensure_ascii=False))
    monkeypatch.setattr(cli, "load_agent", lambda name: oc.ADAPTER)

    _, a, _ = run(capsys, "import", "session", "--external-session-id", "first",
                  "--agent", "opencode")
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "second",
                  "--agent", "opencode")
    code, merged, err = run(capsys, "merge", "session", a, b, "--agent", "opencode")

    assert code == 0 and merged.startswith("agora:")
    assert "沒刪掉" in err
    paths = store.Paths.from_env()
    assert (paths.state / "summarize" / "pending-ses_fake_summary00000").exists()
    # the summary still went in, with the model the v2 row named
    hdr = store.Index(paths).header(merged.split(":")[1])
    assert hdr["agora"]["merge"]["by"] == "opencode/space-bunny-free"


def test_merge_rewrites_when_the_source_changed(env, capsys):  # spec scenario
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "好"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    run(capsys, "merge", "session", a, b, "--agent", "opencode")
    calls = len(env.prompts)
    env.sessions["ses_b"].append("後來又聊了一句")     # the source grew
    _, b2, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    run(capsys, "merge", "session", a, b2, "--agent", "opencode")
    assert len(env.prompts) > calls                    # the changed source was written again


def test_merge_cache_notices_a_different_model(env, capsys, monkeypatch):  # review Q6
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "好"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    run(capsys, "merge", "session", a, b, "--agent", "opencode")
    calls = len(env.prompts)
    monkeypatch.setenv("AGORA_OPENCODE_MODEL", "some/other-model")
    run(capsys, "merge", "session", a, b, "--agent", "opencode")
    assert len(env.prompts) == calls + 2              # both sources rewritten


def test_merge_cache_notices_a_different_agent(env, capsys, monkeypatch):
    """Q6: the agent is part of a summary's identity - another agent's summary is not
    this one's to reuse. The model setting is pinned from the start, so the agent name
    is the only thing that differs between the two runs."""
    monkeypatch.setattr(cli, "_model_setting", lambda name: "some/model")
    monkeypatch.setattr(cli, "load_agent", lambda name: _named(env, name))
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "好"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    run(capsys, "merge", "session", a, b, "--agent", "opencode")
    calls = len(env.prompts)

    code, _, err = run(capsys, "merge", "session", a, b, "--agent", "claude")
    assert code == 0 and len(env.prompts) == calls + 2, "another agent writes its own"
    assert "沿用" not in err


def test_merge_cache_notices_a_different_prompt_version(env, capsys, monkeypatch):
    """Q6: the prompt version is part of it too - a new prompt must be re-sent."""
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "好"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    run(capsys, "merge", "session", a, b, "--agent", "opencode")
    calls = len(env.prompts)
    monkeypatch.setattr(cli, "SUMMARY_PROMPT_VERSION", cli.SUMMARY_PROMPT_VERSION + 1)

    code, _, err = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    assert code == 0 and len(env.prompts) == calls + 2
    assert "沿用" not in err


def _named(agent, name):
    """The same fake agent, answering to another name (merge asks it by name)."""
    agent.name = name
    return agent


def test_merge_cache_refuses_a_broken_summary(env, capsys):  # re-validate before reuse
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "好"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    run(capsys, "merge", "session", a, b, "--agent", "opencode")
    calls = len(env.prompts)
    for path in (store.Paths.from_env().state / "merge-sections").glob("*.json"):
        path.write_text(json.dumps({"summary": {"purpose": "p"}}), encoding="utf-8")
    code, _, err = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    assert len(env.prompts) == calls + 2              # invalid cache entries are not reused


def test_import_exit_code_is_the_first_non_zero(env, capsys, monkeypatch):  # review S1-1
    env.sessions["ses_b"] = ["讀取 CSV", "好"]
    env.sessions["ses_c"] = ["第三段", "好"]
    codes = {"ses_b": cli.EXIT_IN_OUTBOX, "ses_nope": cli.EXIT_ERROR}
    monkeypatch.setattr(cli, "_import_one",
                        lambda agent, ext, upd, paths, index, add_tags=None:
                        _fake_one(env, ext, codes))
    code, _, _ = run(capsys, "import", "session",
                     "--external-session-id", "ses_b,ses_nope,ses_c", "--agent", "opencode")
    assert code == cli.EXIT_IN_OUTBOX, "the first non-zero, not the last"


def _fake_one(env, external_id, codes):
    from agora.agents.base import AgentError
    if external_id in codes and codes[external_id] == cli.EXIT_ERROR:
        raise AgentError("boom")
    print(f"agora:01K6{abs(hash(external_id)) % 10 ** 20:020d}")
    return codes.get(external_id, 0)


def test_import_one_id_keeps_the_old_exit_code(env, capsys, monkeypatch):  # review S1-2
    from agora.agents.base import Exported
    empty = Exported(session_id="ses_empty", raw=b'{"id": "ses_empty", "m": []}', dir="/tmp",
                     title=None, created_at="2026-10-01T00:00:00Z", agent_version="9.9",
                     message_count=0)
    monkeypatch.setattr(env, "export", lambda sid: empty)
    code, out, err = run(capsys, "import", "session", "--external-session-id", "ses_empty",
                         "--agent", "opencode")
    assert code == cli.EXIT_INPUT and out == "" and "沒有任何訊息" in err


def test_import_batch_syncs_once(env, capsys, monkeypatch):  # review S1-3
    env.sessions["ses_b"] = ["讀取 CSV", "好"]
    calls = []
    real = store.sync
    monkeypatch.setattr(store, "sync", lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    monkeypatch.setattr(cli.store, "sync", lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    run(capsys, "import", "session", "--external-session-id", "ses_a,ses_b,ses_a",
        "--agent", "opencode")
    assert len(calls) == 0       # #824 (A-3): the import's pre-write step asks Drive nothing, so a batch syncs not at all


def test_merge_needs_an_agent(env, capsys):
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    code, _, err = run(capsys, "merge", "session", a, b)
    assert code == 1 and "--agent" in err


def test_a_failed_summary_saves_nothing(env, capsys, monkeypatch):
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    def fail(prompt, workdir):
        raise AgentError("逾時")
    monkeypatch.setattr(env, "summarize", fail)
    before = len(store.Index(store.Paths.from_env()).search([]))
    code, out, err = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    assert code == 2 and out == "" and "逾時" in err
    assert len(store.Index(store.Paths.from_env()).search([])) == before


def test_upload_failure_exits_3_and_stays_searchable(env, capsys, monkeypatch):  # N13
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copyto")
    code, out, err = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert code == cli.EXIT_IN_OUTBOX and "outbox" in err
    _, found, _ = run(capsys, "search", "session", "--filter", "text~=CSV", "--no-sync")
    assert found.split()[0] == out and found.endswith("(未上傳)")   # C11


def test_pending_from_dead_agora_is_finished_later(env, capsys):  # S3, N2
    _, parent, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    paths = store.Paths.from_env()
    env.sessions["ses_x"] = ["a", "b"]
    record = {"agora_id": parent, "agent": "opencode",
              "agent_session_id": "ses_x", "dir": "/tmp", "before_count": 2,
              "parent": {"id": parent, "raw_md5": h.agora_of(store.Index(paths).header(parent.split(":")[1]))["raw"]["md5"]}, "title": "t"}
    _, lock = cli._write_pending(paths, record)
    lock.close()                               # that agora died: nobody holds the lock
    _, _, err = run(capsys, "search", "session")
    assert "補存" in err
    assert store.Index(paths).header(parent.split(":")[1])["agora"]["source"]["session_id"] == "ses_x"


def test_pending_held_by_live_agora_is_left_alone(env, capsys):  # N2
    import fcntl
    paths = store.Paths.from_env()
    record = {"agora_id": "agora:01K6LIVE0000000000000000AA", "agent": "opencode",
              "agent_session_id": "ses_a", "dir": "/tmp", "before_count": 0,
              "parent": {"id": "agora:x", "raw_md5": None}}
    path, lock = cli._write_pending(paths, record)   # created already locked (C3)
    run(capsys, "search", "session")
    assert path.exists()
    lock.close()


def test_search_filter_needs_an_operator(env, capsys):
    code, _, err = run(capsys, "search", "session", "--filter", "表格", "--no-sync")
    assert code == 2 and "KEY=VALUE" in err


def test_search_by_header_path_and_contains(env, capsys):
    _, sid, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode",
                    "--header", "tags=[csv, 表格]", "--header", "generated.by=human:fatesaikou")
    for flt in ["tags=csv", "generated.by=human:fatesaikou", "generated.by~=fatesaikou", "agent=opencode",
                "type=Session", "title~=CSV"]:
        code, found, _ = run(capsys, "search", "session", "--filter", flt, "--no-sync")
        assert code == 0 and found.split()[0] == sid, flt
    code, found, _ = run(capsys, "search", "session", "--filter", "tags=nothing", "--no-sync")
    assert found == ""


def test_lock_survives_agora_death_while_agent_lives(env, capsys, tmp_path):  # C1
    import fcntl
    import os
    import subprocess
    import time
    paths = store.Paths.from_env()
    record = {"agora_id": "agora:01K6KILL0000000000000000AA", "agent": "opencode",
              "agent_session_id": "ses_a", "dir": "/tmp", "before_count": 0,
              "parent": {"id": "agora:x", "raw_md5": None}}
    path, lock = cli._write_pending(paths, record)
    agent = subprocess.Popen(["sleep", "30"], pass_fds=(lock.fileno(),))
    lock.close()                                # agora is gone, the agent is not
    try:
        with open(path) as f:
            with pytest.raises(BlockingIOError):
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(capsys, "search", "session")
        assert path.exists()                    # not finished early
    finally:
        agent.kill()
        agent.wait()
    run(capsys, "search", "session")
    assert not path.exists()                    # both gone: finished now


def test_broken_local_files_do_not_brick_commands(env, capsys):  # C2
    paths = store.Paths.from_env()
    paths.pending.mkdir(parents=True)
    (paths.pending / "01K6BROKEN000000000000000A.json").write_text("{not json")
    (paths.outbox / "01K6NOSESSION0000000000000").mkdir(parents=True)
    bad = paths.outbox / "01K6BADYAML000000000000000"
    bad.mkdir()
    (bad / "session.md").write_text("---\ntitle: [unclosed\n---\nbody\n")
    code, _, err = run(capsys, "search", "session")
    assert code == 0
    assert (paths.pending / ".bad" / "01K6BROKEN000000000000000A.json").exists()
    assert (paths.outbox / ".bad" / "01K6BADYAML000000000000000").exists()
    code, _, _ = run(capsys, "search", "session", "--filter", "text~=x", "--no-sync")
    assert code == 0


def test_relative_dir_and_header_title(env, capsys, tmp_path, monkeypatch):  # C5, C6
    _, parent, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    work = tmp_path / "proj"
    work.mkdir()
    monkeypatch.chdir(tmp_path)
    _, child, err = run(capsys, "continue", "session", parent, "--agent", "opencode", "--dir", "proj",
                        "--header", "title=接手後的標題")
    assert env.launched[-1].cwd == str(work.resolve())
    hdr = store.Index(store.Paths.from_env()).header(child.split(":")[1])
    assert hdr["title"] == "接手後的標題"


def test_failed_recovery_does_not_change_search_exit(env, capsys, monkeypatch):  # C12
    _, parent, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    paths = store.Paths.from_env()
    env.sessions["ses_y"] = ["a", "b", "c"]
    record = {"agora_id": "agora:01K6RECOVER00000000000000A", "agent": "opencode",
              "agent_session_id": "ses_y", "dir": "/tmp", "before_count": 2,
              "parent": {"id": parent, "raw_md5": None}}
    _, lock = cli._write_pending(paths, record)
    lock.close()
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copyto")
    code, _, _ = run(capsys, "search", "session")
    assert code == 0


def test_agent_gets_ctrl_c_and_agora_survives(env, capsys, tmp_path):  # N1
    import os
    import signal
    import subprocess
    import textwrap
    script = tmp_path / "agent.py"
    script.write_text(textwrap.dedent("""
        import signal, sys, os
        h = signal.getsignal(signal.SIGINT)
        open(sys.argv[1], "w").write("default" if h is signal.default_int_handler else str(h))
        os.kill(os.getppid(), signal.SIGINT)   # Ctrl-C reaches the whole group
    """))
    marker = tmp_path / "handler.txt"
    _, parent, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    orig = env.start_native
    def start_native(raw, workdir):
        launch = orig(raw, workdir)
        launch.argv = [sys.executable, str(script), str(marker)]
        return launch
    env.start_native = start_native
    code, child, _ = run(capsys, "continue", "session", parent, "--agent", "opencode", "--dir", str(tmp_path))
    assert marker.read_text() == "default"     # the agent can be stopped with Ctrl-C
    assert code == 0 and child.startswith("agora:")   # agora ignored it and finished


def test_missing_rclone_keeps_good_outbox_entry(env, capsys, monkeypatch):  # R1, R2
    monkeypatch.setenv("AGORA_RCLONE", "/nonexistent/rclone")
    code, out, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert code == cli.EXIT_IN_OUTBOX
    run(capsys, "search", "session")
    paths = store.Paths.from_env()
    assert store.outbox_count(paths) == 1 and store.bad_count(paths) == 0


def test_bad_entries_are_reported_every_command(env, capsys):  # R2
    paths = store.Paths.from_env()
    bad = paths.outbox / ".bad" / "x"
    bad.mkdir(parents=True)
    _, _, err = run(capsys, "search", "session", "--filter", "text~=x", "--no-sync")
    assert "壞檔" in err


def test_continue_hands_the_pending_lock_to_the_agent(env, capsys, monkeypatch):  # R3 (C1 through cmd_continue)
    import fcntl
    _, parent, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    seen = {}
    real_popen = cli.subprocess.Popen

    def spy(argv, **kwargs):
        if argv != ["true"]:                     # anything else goes through untouched
            return real_popen(argv, **kwargs)
        paths = store.Paths.from_env()
        [pending] = list(paths.pending.glob("*.json"))
        seen["fds"] = kwargs.get("pass_fds")
        with open(pending) as f:                 # locked while the agent runs
            with pytest.raises(BlockingIOError):
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return real_popen(argv, **kwargs)

    monkeypatch.setattr(cli.subprocess, "Popen", spy)
    code, _, _ = run(capsys, "continue", "session", parent, "--agent", "opencode", "--dir", "/tmp")
    assert code == 0 and seen["fds"] and len(seen["fds"]) == 1


def test_agent_runs_with_pwd_set_to_the_workdir(env, capsys, monkeypatch, tmp_path):  # opencode reads PWD
    _, parent, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    seen = {}
    real_popen = cli.subprocess.Popen

    def spy(argv, **kwargs):
        if argv == ["true"]:
            seen["pwd"] = kwargs["env"]["PWD"]
            seen["cwd"] = kwargs["cwd"]
        return real_popen(argv, **kwargs)

    monkeypatch.setattr(cli.subprocess, "Popen", spy)
    monkeypatch.chdir(tmp_path)
    work = tmp_path / "other"
    work.mkdir()
    run(capsys, "continue", "session", parent, "--agent", "opencode", "--dir", str(work))
    assert seen["pwd"] == seen["cwd"] == str(work.resolve())


def _import(capsys, *extra):
    return run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode", *extra)


def _a_live_continue(paths, agora_id, *, agent="opencode", started_at=None, sid="ses_x"):
    """The pending record of a continue that is running right now: written the way
    `_write_pending` writes it, with its lock still held (#90). Returns it with the
    record's path and its lock, so the caller can let the run end."""
    record = {"agora_id": agora_id, "agent": agent, "agent_session_id": sid,
              "dir": str(Path.home() / "proj"), "before_count": 1,
              "parent": {"id": agora_id, "raw_md5": None}}
    if started_at:
        record["started_at"] = started_at
    path, lock = cli._write_pending(paths, record)
    return record, path, lock


def test_import_fills_okf_fields(env, capsys):  # design 3.4
    _, sid, _ = _import(capsys)
    hdr = store.Index(store.Paths.from_env()).header(sid.split(":")[1])
    assert hdr["type"] == "Session"
    assert hdr["description"] == "把 CSV 轉成 Markdown 表格"
    assert hdr["generated"]["by"] == "opencode" and hdr["generated"]["at"] == "2026-10-01T00:00:00Z"
    assert hdr["sources"][0]["id"] == "opencode:ses_a"
    assert hdr["agora"]["header"] == 2 and hdr["agora"]["raw"]["md5"]
    assert "verified" not in hdr


def test_header_file_then_header_overlay(env, capsys, tmp_path):  # design 3.5
    f = tmp_path / "h.yaml"
    f.write_text("title: 從檔案\nstatus: draft\ngenerated: {by: human:fatesaikou}\n")
    _, sid, _ = _import(capsys, "--header-file", str(f), "--header", "title=從參數")
    hdr = store.Index(store.Paths.from_env()).header(sid.split(":")[1])
    assert hdr["title"] == "從參數" and hdr["status"] == "draft"
    assert hdr["generated"] == {"by": "human:fatesaikou", "at": "2026-10-01T00:00:00Z"}   # mapping merged


def test_header_cannot_touch_system_fields(env, capsys):
    code, _, err = _import(capsys, "--header", "agora.relation=merge")
    assert code == 2 and "系統欄位" in err


def test_delete_needs_yes_and_moves_to_trash(env, capsys, tmp_path):
    _, sid, _ = _import(capsys)
    code, _, err = run(capsys, "delete", "session", sid)
    assert code == 1 and "--yes" in err
    code, out, _ = run(capsys, "delete", "session", sid, "--yes")
    assert code == 0 and out == sid
    paths = store.Paths.from_env()
    assert store.Index(paths).header(sid.split(":")[1]) is None
    remote = Path(os.environ["FAKE_REMOTE"])
    assert not (remote / "agora" / "sessions" / sid.split(":")[1]).exists()


def test_delete_refuses_a_session_with_children(env, capsys):
    _, sid, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    run(capsys, "merge", "session", sid, b, "--agent", "opencode")      # a merge is a child of its sources
    code, _, err = run(capsys, "delete", "session", sid, "--yes")
    assert code == 1 and "子 Session" in err


def test_a_session_the_cloud_lost_is_not_a_child_that_blocks_its_parent(env, capsys):
    """Spec「其他指令遇到雲端沒有的 Session」: it does not count as somebody's child, so
    it must not hold up a delete here, and must not make import think this branched."""
    _, parent, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, child, _ = run(capsys, "import", "session", "--external-session-id", "ses_b",
                      "--agent", "opencode")
    _, merge, _ = run(capsys, "merge", "session", parent, child, "--agent", "opencode")
    ulid = _lose_it_on_drive(capsys, merge)          # the merge is a child of parent, and Drive lost it

    code, _, err = run(capsys, "delete", "session", parent, "--yes")
    assert code == 0, err                        # not blocked by a child Drive dropped
    index = store.Index(store.Paths.from_env())
    assert index.header(ulid) is not None         # the lost child is still here, marked
    assert index.missing_in_cloud() == [ulid]


def _lose_it_on_drive(capsys, agora_id) -> str:
    """Another machine deleted this one, and this machine synced that."""
    ulid = agora_id.split(":")[1]
    shutil.rmtree(Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions" / ulid)
    assert store.sync(store.Paths.from_env()).missing_in_cloud() == [ulid]
    return ulid


def test_edit_with_header_keeps_raw_and_system_fields(env, capsys):
    _, sid, _ = _import(capsys)
    paths = store.Paths.from_env()
    before = store.Index(paths).header(sid.split(":")[1])
    code, out, _ = run(capsys, "edit", "session", sid, "--header", "tags=[檢查]",
                       "--header", "verified=[{by: 'human:fatesaikou', at: 2026-10-02}]")
    assert code == 0 and out == sid
    after = store.Index(paths).header(sid.split(":")[1])
    assert after["tags"] == ["檢查"] and after["verified"][0]["by"] == "human:fatesaikou"
    assert after["agora"]["raw"] == before["agora"]["raw"] and after["id"] == before["id"]


def test_edit_in_editor(env, capsys, tmp_path, monkeypatch):
    _, sid, _ = _import(capsys)
    script = tmp_path / "ed.sh"
    # No `sed -i`: its in-place syntax differs between BSD and GNU sed ('' would be
    # parsed as the script/filename on GNU). Stream to a temp file and move back.
    script.write_text(
        "#!/bin/sh\n"
        "sed 's/^title: .*/title: 編輯器改的/' \"$1\" > \"$1.tmp\" && mv -f \"$1.tmp\" \"$1\"\n"
    )
    script.chmod(0o755)
    monkeypatch.setenv("EDITOR", str(script))
    code, out, _ = run(capsys, "edit", "session", sid)
    assert code == 0
    assert store.Index(store.Paths.from_env()).header(sid.split(":")[1])["title"] == "編輯器改的"


def test_positional_rules(env, capsys):
    code, _, err = run(capsys, "import", "session", "agora:x", "--external-session-id", "ses_a", "--agent", "opencode")
    assert code == 1 and "--external-session-id" in err
    code, _, err = run(capsys, "search", "session", "agora:x")
    assert code == 1 and "--filter" in err
    code, _, err = run(capsys, "continue", "session")
    assert code == 1


def test_old_format_sessions_still_work(env, capsys):  # V1
    """Version-1 headers (before OKF) on Drive are read as the current shape."""
    paths = store.Paths.from_env()
    remote = Path(os.environ["FAKE_REMOTE"])
    parent_ulid, child_ulid = h.new_ulid(), h.new_ulid()
    old_parent = {"header": 1, "entity": "agora", "type": "session", "id": f"agora:{parent_ulid}",
                  "title": "舊格式", "note": "舊的備註", "tags": [], "refs": [], "case": None,
                  "created_at": "2026-10-01T00:00:00Z", "updated_at": "2026-10-01T00:00:00Z",
                  "relation": "import", "parents": [],
                  "source": {"agent": "opencode", "session_id": "ses_a", "created_at": "2026-10-01T00:00:00Z"}}
    old_child = {**old_parent, "id": f"agora:{child_ulid}", "relation": "continue",
                 "parents": [{"id": f"agora:{parent_ulid}", "raw_md5": None}]}
    run(capsys, "search", "session")                      # creates the Drive folder
    for hdr in (old_parent, old_child):
        folder = remote / "agora" / "sessions" / hdr["id"].split(":")[1]
        folder.mkdir(parents=True)
        (folder / "session.md").write_text(h.dump_document(hdr, "## user\n表格\n"))
    (paths.state / "last-sync").unlink()                 # skip the 5-minute search throttle
    code, found, _ = run(capsys, "search", "session", "--filter", "agora.relation=import")
    assert code == 0 and f"agora:{parent_ulid}" in found
    code, _, err = run(capsys, "delete", "session", f"agora:{parent_ulid}", "--yes")
    assert code == 1 and "子 Session" in err             # the child check still works
    code, _, _ = run(capsys, "edit", "session", f"agora:{child_ulid}", "--header", "tags=[舊]")
    assert code == 0
    hdr = store.Index(paths).header(child_ulid)
    assert hdr["type"] == "Session" and hdr["agora"]["relation"] == "continue" and hdr["tags"] == ["舊"]
    assert hdr["description"] == "舊的備註"


def test_header_values_stay_text_unless_list_or_mapping(env, capsys):  # V2, V3
    _, sid, _ = _import(capsys, "--header", "description=把 CSV: 轉成表格", "--header", "title=no",
                        "--header", "stale_after=2027-01-01")
    hdr = store.Index(store.Paths.from_env()).header(sid.split(":")[1])
    assert hdr["description"] == "把 CSV: 轉成表格" and hdr["title"] == "no" and hdr["stale_after"] == "2027-01-01"
    code, found, _ = run(capsys, "search", "session", "--filter", "stale_after=2027-01-01", "--no-sync")
    assert found.split()[0] == sid


def test_a_merge_of_a_merge_reuses_its_sections(env, capsys):  # design v7 5.3
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "只在 B 內文的一句"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    env.sessions["ses_c"] = ["輸出表格", "好"]
    _, c, _ = run(capsys, "import", "session", "--external-session-id", "ses_c", "--agent", "opencode")
    _, ab, _ = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    calls = len(env.prompts)
    _, abc, _ = run(capsys, "merge", "session", ab, c, "--agent", "opencode")
    assert len(env.prompts) == calls + 1                  # only c is summarized; ab is reused as is
    _, out, _ = run(capsys, "show", "session", abc)
    assert f"`{ab}`" in out and "（原本是 merge）" in out
    assert f"#### 「把 CSV 轉成 Markdown 表格」（原本是 opencode）\n`{a}`" in out   # nested one level down
    assert f"- {ab}「" in out and f"- {a}「" not in out     # the list names direct sources only


def test_cross_agent_single_segment_gets_the_note(env, capsys, monkeypatch):  # review W2, W4
    _, a, _ = _import(capsys)
    monkeypatch.setattr(env, "name", "claude", raising=False)
    run(capsys, "continue", "session", a, "--agent", "claude", "--dir", "/tmp")
    loaded = env.sessions[env.launched[-1].agent_session_id]
    assert loaded[0].startswith(cli.CONVERTED_NOTE)


def test_an_id_not_known_here_skips_the_throttle(env, capsys):
    """A session another machine imported a minute ago, or a deleted cache, is still found."""
    _, a, _ = _import(capsys)
    paths = store.Paths.from_env()
    shutil.rmtree(paths.cache)                            # last-sync in state stays fresh
    code, out, _ = run(capsys, "show", "session", a)
    assert code == 0 and "把 CSV 轉成 Markdown 表格" in out


def test_merge_refuses_the_same_session_twice(env, capsys):  # review X4
    _, a, _ = _import(capsys)
    code, _, err = run(capsys, "merge", "session", a, a, "--agent", "opencode")
    assert code == 1 and "重複" in err


def test_converted_turns_close_an_unanswered_question(monkeypatch):  # review W1, W6, X1
    turns = {b"q": [("user", ["問題"]), ("user", ["[skip image]"])], b"e": [("user", ["[skip image]"])]}
    monkeypatch.setattr(cli, "load_agent", lambda name: type("A", (), {"turns": staticmethod(turns.get)})())
    got = cli._converted_turns("opencode", "agora:Q", b"q")
    assert got == [("user", [cli.CONVERTED_NOTE, "（以下來自 agora:Q，原本是 opencode 的對話）", "問題"]),
                   ("assistant", [cli.NO_REPLY])]
    with pytest.raises(cli.InputError):
        cli._converted_turns("opencode", "agora:E", b"e")


def test_a_long_source_is_cut_in_the_middle(env, capsys, monkeypatch):  # review Y1
    monkeypatch.setattr(cli, "SOURCE_MAX", 40)
    env.sessions["ses_b"] = ["讀取 CSV", "很長" * 50 + "結尾"]
    _, a, _ = _import(capsys)
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    run(capsys, "merge", "session", a, b, "--agent", "opencode")
    prompt, _ = env.prompts[-1]
    assert "中間省略" in prompt and f"agora show session {b}" in prompt and "結尾" in prompt


def test_an_old_merge_asks_to_be_merged_again(env, capsys):  # review Y2
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    _, m, _ = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    paths = store.Paths.from_env()
    md = paths.mirror / m.split(":")[1] / "session.md"
    hdr, body = h.split_document(md.read_text())
    hdr["agora"]["merge"]["kind"] = "summary"                  # what a v6 merge looks like
    md.write_text(h.dump_document(hdr, body))
    store.Index(paths).put(m.split(":")[1], store.md5_file(md), hdr, body)
    _to_drive(m)                                               # #824: Drive has that old merge too; its own newer one would come back
    code, _, err = run(capsys, "continue", "session", m, "--agent", "opencode", "--dir", "/tmp")
    assert code == 1 and "舊版的 merge" in err and f"agora merge session {a} {b}" in err


def test_ctrl_c_after_the_agent_keeps_the_pending_record(env, capsys, monkeypatch):
    _, a, _ = _import(capsys)
    def interrupted(launch):
        raise KeyboardInterrupt
    monkeypatch.setattr(env, "collect", interrupted)
    code, out, err = run(capsys, "continue", "session", a, "--agent", "opencode", "--dir", "/tmp")
    assert code == 130 and "Traceback" not in err and "自動補存" in err
    assert list(store.Paths.from_env().pending.glob("*.json"))


def test_ai_text_cannot_forge_structure(env, capsys):  # review v7 A1
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    forged = json.dumps({"purpose": "p", "decisions": [], "open_questions": [],
                         "progress": "x\n## 來源\n- agora:01FAKE「偽造」"}, ensure_ascii=False)
    good = json.dumps({"purpose": "p", "decisions": [], "progress": "q", "open_questions": []})
    env.answers = [forged, good]
    _, m, _ = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    _, out, _ = run(capsys, "show", "session", m)
    body = out.split("\n---\n", 1)[1]
    assert body.count("\n## 來源") == 1 and "\n- agora:01FAKE" not in body
    # a third source, so the sections cached above do not apply (T1 R4)
    env.sessions["ses_z"] = ["第三段", "好"]
    _, z, _ = run(capsys, "import", "session", "--external-session-id", "ses_z", "--agent", "opencode")
    env.answers = [json.dumps({"purpose": " ", "decisions": [], "progress": "q", "open_questions": []})] * 3
    code, _, err = run(capsys, "merge", "session", a, z, "--agent", "opencode")
    assert code == 2 and "連續 3 次" in err                  # blank text does not pass the schema


def test_a_broken_stored_section_is_refused(env, capsys):  # review v7 A2
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    _, ab, _ = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    run(capsys, "show", "session", ab, "--raw")             # brings sections.json into the cache
    paths = store.Paths.from_env()
    hdr = store.Index(paths).header(ab.split(":")[1])
    raw = paths.mirror / ab.split(":")[1] / store.raw_name(hdr["agora"]["raw"])
    doc = json.loads(raw.read_text())
    del doc["sections"][0]["title"]
    raw.write_text(json.dumps(doc))
    # a raw is named by its md5 and described by its manifest: stand the tampered one up
    # as a consistent single-segment raw, so only its sections are broken
    new_md5, new_size = store.md5_file(raw), raw.stat().st_size
    named = raw.with_name(f"raw-{new_md5[:12]}.json")
    raw.rename(named)
    hdr["agora"]["raw"] = {"md5": new_md5, "size": new_size, "layout": "chunks/1",
                           "segments": [{"file": store.segment_name(1, 0, new_md5),
                                         "size": new_size, "md5": new_md5}]}
    md = paths.mirror / ab.split(":")[1] / "session.md"
    _, body = h.split_document(md.read_text())
    md.write_text(h.dump_document(hdr, body))
    store.Index(paths).put(ab.split(":")[1], store.md5_file(md), hdr, body)
    _to_drive(ab)
    code, _, err = run(capsys, "merge", "session", ab, a, "--agent", "opencode")
    assert code == 1 and "sections.json 壞了" in err


def test_a_failed_summarize_run_is_retried(env, capsys, monkeypatch):  # review v7 A3
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    real, calls = env.summarize, []
    def flaky(prompt, workdir):
        calls.append(1)
        if len(calls) == 1:
            raise AgentError("逾時")
        return real(prompt, workdir)
    monkeypatch.setattr(env, "summarize", flaky)
    code, _, err = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    assert code == 0 and len(calls) == 3, err



def test_actions_need_their_type(env, capsys):  # design 5.10
    code, _, err = run(capsys, "search")
    assert code == 1 and "型態要寫 session" in err


def test_pull_brings_the_raw_down_and_push_writes_the_session_back(env, capsys):  # design 5.10, T1 R5
    _, a, _ = _import(capsys)
    paths = store.Paths.from_env()
    ulid = a.split(":")[1]
    hdr = store.Index(paths).header(ulid)
    raw = paths.mirror / ulid / store.raw_name(hdr["agora"]["raw"])
    if raw.exists():
        raw.unlink()
    code, out, _ = run(capsys, "pull", "session", ulid)
    assert code == 0 and raw.exists() and "拉下 1 個" in out
    md = paths.mirror / ulid / "session.md"
    md.write_text(md.read_text() + "\n本機改的一行\n")
    code, out, _ = run(capsys, "push", "session", a)
    remote = Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions" / ulid / "session.md"
    assert code == 0 and "寫回 1 個" in out and "本機改的一行" in remote.read_text()


def test_push_not_exist_upload_revives_a_session_on_a_new_or_emptied_drive(env, capsys):
    """#159 -> #162: #159 made a missing `sessions/` a plain refusal, because it could not tell a new
    Drive from a wrong root or a bad token. #162 asks the root: when the configured root folder is
    really there and holds no `sessions/` (an emptied Drive, a new account's folder), nothing was
    deleted by anybody, the mirror is all there is, and the flag puts the session back - exit 0."""
    _, a, _ = _import(capsys)
    ulid = a.split(":", 1)[1]
    sessions = Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions"
    shutil.rmtree(sessions)

    code, out, err = run(capsys, "push", "session", a, "--not-exist-upload")

    assert code == 0
    assert "Drive 上沒有 sessions/，將建立並上傳 1 個" in err
    assert "寫回 1 個" in out
    assert (sessions / ulid / "session.md").is_file(), "rebuilt on Drive"


def test_push_not_exist_upload_that_cannot_vouch_for_the_root_exits_nonzero(env, capsys):
    """#159 -> #162: what is still refused. Without `sessions/` AND without a root that can be vouched
    for (the configured folder id is not among My Drive's folders) there is no telling an emptied
    Drive from a wrong root or a bad token, so nothing is copied and the command exits non-zero."""
    _, a, _ = _import(capsys)
    remote = Path(os.environ["FAKE_REMOTE"])
    sessions = remote / "agora" / "sessions"
    shutil.rmtree(sessions)
    settings = Path(os.environ["AGORA_CONFIG"]) / "config.json"
    data = json.loads(settings.read_text())
    data["folders"] = {name: "BOGUS-ROOT-ID" for name in data["folders"]}
    settings.write_text(json.dumps(data))
    copies = remote.parent / "copies.log"
    before = copies.read_text() if copies.exists() else ""

    code, out, err = run(capsys, "push", "session", a, "--not-exist-upload")

    assert code == cli.EXIT_ERROR
    assert "找不到 sessions/" in err and "這是新的或清空的 Drive 嗎" in err and "所以不傳" in err
    assert "寫回 0 個，1 個失敗" in out
    assert (copies.read_text() if copies.exists() else "") == before, "nothing was copied"
    assert not sessions.exists() and not (remote / "BOGUS-ROOT-ID").exists()


def test_pull_and_push_need_ids(env, capsys):   # review S2-6
    """`cache agora` and `sync` acted on everything; pull and push do not, and
    saying nothing would look like it did."""
    code, _, err = run(capsys, "pull", "session")
    assert code == 1 and "要給 session id" in err
    code, _, err = run(capsys, "push", "session")
    assert code == 1 and "要給 session id" in err


def test_cache_and_sync_are_gone(env, capsys):
    """The old names filled or wrote everything on the machine; a session deleted
    elsewhere came back that way (K1). `pull`／`push` replace them (T1 R1)."""
    for argv in (["cache", "agora"], ["cache", "local"], ["sync"]):
        with pytest.raises(SystemExit):
            cli.main(argv)



def test_delete_several_at_once_children_first(env, capsys):  # user's call
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    env.sessions["ses_c"] = ["第三個", "好"]
    _, c, _ = run(capsys, "import", "session", "--external-session-id", "ses_c", "--agent", "opencode")
    _, m, _ = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    code, _, err = run(capsys, "delete", "session", f"{a},{m}", c)
    assert code == 1 and "這 3 個" in err                       # without --yes: the list, nothing deleted
    code, out, err = run(capsys, "delete", "session", a, m, c, "--yes")   # m goes first, then a can go
    assert code == 0 and set(out.split()) == {a, m, c} and "已從本機刪除 3 個" in err
    code, out, err = run(capsys, "delete", "session", b, "--yes")
    assert code == 0 and out == b


def test_delete_several_refuses_only_those_with_children_left(env, capsys):
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    env.sessions["ses_c"] = ["第三個", "好"]
    _, c, _ = run(capsys, "import", "session", "--external-session-id", "ses_c", "--agent", "opencode")
    _, m, _ = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    code, out, err = run(capsys, "delete", "session", a, c, "--yes")    # a still has m as a child
    assert code == 1 and out == c and f"{a} 有子 Session" in err


# --- T1 3.3 / 3.4 / 3.5: a session Drive no longer has -----------------------


def _lost_in_the_cloud(capsys):
    """Import one, then have it deleted on another machine and synced here.

    store.sync directly rather than through a command: the throttle would let the
    import's own sync stand in for the one that has to notice.
    """
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    shutil.rmtree(Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions" / ulid)
    assert store.sync(store.Paths.from_env()).missing_in_cloud() == [ulid]
    return a, ulid


def test_search_marks_a_session_being_continued_here_and_shows_when_it_was_written(env, capsys):
    """#90: the date cell carries the last write next to the conversation date, and a
    locked session is marked - that is what says「in use, not old」at a glance."""
    from datetime import datetime, timezone
    _, a, _ = _import(capsys)
    paths = store.Paths.from_env()
    _, _, lock = _a_live_continue(paths, a, started_at="2026-10-18T05:01:00Z")
    try:
        code, out, _ = run(capsys, "search", "session", "--filter", "text~=CSV", "--no-sync")
    finally:
        lock.close()
    line = next(line for line in out.splitlines() if line.startswith(a))
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    assert code == 0
    assert line.split()[1] == f"2026-10-01（更新：{today}）"
    assert line.endswith("(使用中)")

    # the leftover record nobody holds is not「in use」: it is a continue that died
    code, out, err = run(capsys, "search", "session", "--filter", "text~=CSV", "--no-sync")
    line = next(line for line in out.splitlines() if line.startswith(a))
    assert code == 0 and not line.endswith("(使用中)")
    assert "有中斷的接續待補存" in err


def test_search_marks_what_the_cloud_does_not_have(env, capsys):
    a, _ = _lost_in_the_cloud(capsys)
    code, out, _ = run(capsys, "search", "session", "--filter", "text~=CSV", "--no-sync")
    line = next(line for line in out.splitlines() if line.startswith(a))
    assert code == 0 and line.endswith("(雲端沒有)")


def test_search_can_ask_for_it(env, capsys):
    a, ulid = _lost_in_the_cloud(capsys)
    code, out, _ = run(capsys, "search", "session", "--filter", "cloud=no")
    assert code == 0 and any(line.startswith(a) for line in out.splitlines())
    code, out, _ = run(capsys, "search", "session", "--filter", "cloud=yes")
    assert code == 0 and not any(line.startswith(f"agora:{ulid}") for line in out.splitlines())


def test_show_says_it_is_not_in_the_cloud(env, capsys):
    a, _ = _lost_in_the_cloud(capsys)
    code, out, err = run(capsys, "show", "session", a)
    assert code == 0 and "雲端沒有" in err and "not-exist-upload" in err


def test_continue_refuses_a_session_the_cloud_lost(env, capsys):
    """Q1: the agent must not even be opened - writing would put the session back."""
    a, _ = _lost_in_the_cloud(capsys)
    code, _, err = run(capsys, "continue", "session", a, "--agent", "opencode")
    assert code == 1 and "雲端沒有" in err and "--not-exist-upload" in err
    assert not env.launched


def test_edit_refuses_a_session_the_cloud_lost(env, capsys):
    a, _ = _lost_in_the_cloud(capsys)
    code, _, err = run(capsys, "edit", "session", a, "--header", "title=改了")
    assert code == 1 and "雲端沒有" in err


def test_continue_and_edit_ask_drive_even_right_after_a_sync(env, capsys):
    """M1: the import synced a moment ago, so a throttled answer would be the one
    that still says "yes". The delete came after it, so only a fresh listing sees it."""
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    state = store.Paths.from_env().state
    state.mkdir(parents=True, exist_ok=True)
    (state / "last-sync").write_text(str(time.time()))             # the throttle is armed (#824: an import no longer syncs, so arm it)
    shutil.rmtree(Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions" / ulid)

    code, _, err = run(capsys, "continue", "session", a, "--agent", "opencode")
    assert code == 1 and "雲端沒有" in err and not env.launched
    code, _, err = run(capsys, "edit", "session", a, "--header", "title=改了")
    assert code == 1 and "雲端沒有" in err


def test_continue_of_a_marked_session_is_refused_even_offline(env, capsys, monkeypatch):
    """F1: the marker already said Drive lost it. Being offline must not turn that
    into a yes - otherwise the outbox brings the session back on the next push."""
    a, _ = _lost_in_the_cloud(capsys)               # marked: another machine deleted it
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")   # and now we cannot even ask
    code, _, err = run(capsys, "continue", "session", a, "--agent", "opencode")
    assert code == 1 and "雲端沒有" in err
    assert not env.launched, "the agent must not be opened"
    code, _, err = run(capsys, "edit", "session", a, "--header", "title=改了")
    assert code == 1 and "雲端沒有" in err


def test_a_session_in_the_outbox_is_not_taken_for_deleted(env, capsys, monkeypatch):
    """F3: ours, not up yet - and *not on Drive at all*, so only the outbox check can
    tell it apart from another machine's delete (G4: the earlier version of this test
    edited a session Drive still had, which passed either way)."""
    paths = store.Paths.from_env()
    run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert (Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions").is_dir()   # listing works
    env.sessions["ses_b"] = ["另一個", "對話"]
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copyto")     # from now on every upload fails
    code, a, err = run(capsys, "import", "session", "--external-session-id", "ses_b",
                       "--agent", "opencode")
    assert code == 3, (code, err)                          # 3 = kept in the outbox
    ulid = a.split(":")[1]
    assert ulid in store.outbox_ulids(paths)
    assert not (Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions" / ulid).exists()

    code, _, err = run(capsys, "edit", "session", a, "--header", "title=改了")
    assert code != 1 or "雲端沒有" not in err, "an unuploaded session is not a deleted one"


def test_delete_skips_a_session_that_is_being_continued_and_deletes_the_rest(env, capsys):
    """#90: one locked session must not stop the whole batch (F4 used to refuse it all).
    It is left alone, and the stderr line says who is continuing it."""
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "好"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    paths = store.Paths.from_env()
    _, _, lock = _a_live_continue(paths, a, agent="claude", started_at="2026-10-18T05:01:00Z")
    try:
        code, out, err = run(capsys, "delete", "session", a, b, "--yes")
    finally:
        lock.close()
    assert code == 1 and out.split() == [b]
    assert f"跳過 {a}：正在接續中" in err
    assert "agent claude" in err and "目錄 ~/proj" in err and "從 2026-10-18T05:01:00Z 開始" in err
    assert f"跳過 1 個正在接續的：{a}" in err
    index = store.Index(paths)
    assert index.header(a.split(":")[1]) is not None      # kept: somebody is working in it
    assert index.header(b.split(":")[1]) is None          # and the rest went anyway


def test_delete_when_every_session_is_being_continued_deletes_nothing(env, capsys):
    """#90: all locked - say so and exit 1. Not a silent 0, and not 4/5 (those belong to
    `continue` being locked and to an agent dying)."""
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "好"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    paths = store.Paths.from_env()
    _, _, lock_a = _a_live_continue(paths, a, started_at="2026-10-18T05:01:00Z")
    _, _, lock_b = _a_live_continue(paths, b, sid="ses_b")
    try:
        code, out, err = run(capsys, "delete", "session", a, b, "--yes")
    finally:
        lock_a.close()
        lock_b.close()
    assert code == 1 and out == ""
    assert "2 個都在接續中，沒有刪除任何東西" in err and a in err and b in err
    assert "--force --yes" in err
    index = store.Index(paths)
    assert index.header(a.split(":")[1]) is not None and index.header(b.split(":")[1]) is not None


def test_delete_of_a_session_being_continued_goes_through_after_the_lock_is_released(env, capsys):
    """#90: rerunning the same command once the run is over finishes the job."""
    _, a, _ = _import(capsys)
    paths = store.Paths.from_env()
    _, _, lock = _a_live_continue(paths, a, sid="ses_gone")
    code, out, err = run(capsys, "delete", "session", a, "--yes")
    assert code == 1 and out == "" and "正在接續中" in err
    assert f"{a} 正在接續中，沒有刪除任何東西" in err     # one session: the singular line (#90 review L3)
    lock.close()                     # the run is over: what is left is a stale record
    code, out, err = run(capsys, "delete", "session", a, "--yes")
    assert code == 0 and out == a
    assert store.Index(paths).header(a.split(":")[1]) is None


def test_delete_still_skips_when_the_pending_record_cannot_be_read(env, capsys):
    """#90 review M1: the lock is the authority. A damaged record changes nothing except
    the wording - there is no agent, directory or start time to quote, and none is invented."""
    import fcntl
    _, a, _ = _import(capsys)
    paths = store.Paths.from_env()
    paths.pending.mkdir(parents=True, exist_ok=True)
    pending = paths.pending / f"{a.split(':')[1]}.json"
    pending.write_text("{ 壞掉的 JSON", encoding="utf-8")
    holder = open(pending, "r+", encoding="utf-8")
    fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        code, out, err = run(capsys, "delete", "session", a, "--yes")
    finally:
        holder.close()
    assert code == 1 and out == ""
    assert f"跳過 {a}：正在接續中，" in err
    assert f"{a} 正在接續中，沒有刪除任何東西" in err
    assert "agent" not in err and "目錄" not in err, "no field was invented from the broken record"
    assert store.Index(paths).header(a.split(":")[1]) is not None


def test_delete_leftover_warning_shows_the_state_path_with_a_short_home(env, capsys, monkeypatch):
    """#90 review L4: the leftover record's path gets the same `~` as the directories in
    the other lines - it is local state, and the home in it should not stand out."""
    monkeypatch.setenv("AGORA_STATE_DIR", str(Path.home() / "agora-state"))
    _, a, _ = _import(capsys)
    paths = store.Paths.from_env()
    record = {"agora_id": a, "agent": "opencode", "agent_session_id": "ses_gone",
              "dir": "/tmp", "before_count": 1, "parent": {"id": a, "raw_md5": None}}
    _, lock = cli._write_pending(paths, record)
    lock.close()                      # a run that could not be finished leaves this
    code, out, err = run(capsys, "delete", "session", a, "--yes")
    assert code == 0 and out == a
    assert "中斷的接續沒補存成功（~/agora-state/pending/" in err


def test_delete_force_deletes_a_session_being_continued_after_saying_the_consequence(env, capsys):
    """#90: --force --yes does delete it, but the warning comes first - that agent's next
    write-back is saved as a session of its own - and the other run's record is not touched."""
    _, a, _ = _import(capsys)
    paths = store.Paths.from_env()
    _, pending, lock = _a_live_continue(paths, a, agent="claude", started_at="2026-10-18T05:01:00Z")
    try:
        code, out, err = run(capsys, "delete", "session", a, "--force", "--yes")
    finally:
        lock.close()
    assert code == 0 and out == a
    assert "另存成一個新的 Session" in err
    assert "agent claude" in err and "從 2026-10-18T05:01:00Z 開始" in err
    assert err.index("--force") < err.index("已從本機刪除")     # warned on the way out
    assert pending.exists(), "the other run's pending record is its own"
    assert store.Index(paths).header(a.split(":")[1]) is None
    # the Drive half is queued for the trash like any other delete (inline uploader here)
    assert not Path(os.environ["FAKE_REMOTE"]).joinpath("agora", "sessions", a.split(":")[1]).exists()


def test_delete_force_without_yes_deletes_nothing(env, capsys):
    """#90: --force is not a shortcut around --yes. The list names the in-use session and
    says both flags are needed."""
    _, a, _ = _import(capsys)
    paths = store.Paths.from_env()
    _, _, lock = _a_live_continue(paths, a, started_at="2026-10-18T05:01:00Z")
    try:
        code, out, err = run(capsys, "delete", "session", a, "--force")
    finally:
        lock.close()
    assert code == 1 and out == ""
    assert "（使用中，" in err and "（使用中）（" not in err
    assert "--force 也要 --yes" in err and "另存成一個新的 Session" in err
    assert store.Index(paths).header(a.split(":")[1]) is not None


def test_the_work_of_a_force_deleted_continue_is_rescued_by_the_next_command(env, capsys):
    """#90: the consequence the warning promises. The write-back cannot go into the
    deleted session, so the conversation is saved as a session of its own pointing at it."""
    _, a, _ = _import(capsys)
    paths = store.Paths.from_env()
    env.sessions["ses_x"] = ["繼續說", "好的"]
    _, pending, lock = _a_live_continue(paths, a, sid="ses_x")
    code, out, _ = run(capsys, "delete", "session", a, "--force", "--yes")
    assert code == 0 and out == a
    lock.close()                        # the run is over; the record is a leftover now
    cli.recover_pending(paths)          # what the next command does with it
    found = [hdr for _u, hdr, _s in store.Index(paths).search([]) if hdr["id"] != a]
    assert len(found) == 1, "the work is saved once, as its own session"
    assert [p["id"] for p in h.agora_of(found[0])["parents"]] == [a]
    assert h.agora_of(found[0])["relation"] == "continue"
    assert store.Index(paths).header(a.split(":")[1]) is None
    assert not pending.exists()


def test_delete_refuses_a_parent_whose_locked_child_in_the_batch_was_skipped(env, capsys):
    """#90 / R4: a child that was skipped as locked is still somebody's child, so its
    parent cannot go either (the rule for children outside the request), and the parent's
    line says why that child is still here."""
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "完成"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    _, m, _ = run(capsys, "merge", "session", a, b, "--agent", "opencode")   # m is a child of a
    paths = store.Paths.from_env()
    _, _, lock = _a_live_continue(paths, m, sid="ses_m")
    try:
        code, out, err = run(capsys, "delete", "session", a, m, "--yes")
    finally:
        lock.close()
    assert code == 1 and out == ""
    assert f"{a} 有子 Session" in err and m in err
    assert "（子 Session 這次被跳過：正在接續中）" in err
    index = store.Index(paths)
    assert index.header(a.split(":")[1]) is not None and index.header(m.split(":")[1]) is not None


def test_delete_of_an_unknown_id_still_refuses_the_whole_batch(env, capsys):
    """#90 keeps R4: a typo is not a skip - nothing goes, not even the ids that were fine."""
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "好"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    code, out, err = run(capsys, "delete", "session", a, "agora:01K6NOSUCH0000000000000", b, "--yes")
    assert code == 1 and out == "" and "找不到" in err
    index = store.Index(store.Paths.from_env())
    assert index.header(a.split(":")[1]) is not None and index.header(b.split(":")[1]) is not None


def test_an_unknown_id_refuses_even_a_batch_with_a_locked_one(env, capsys):
    """#90: the typo rule comes first - no skip line, no deletion, even when another id
    in the same batch is locked."""
    _, a, _ = _import(capsys)
    paths = store.Paths.from_env()
    _, _, lock = _a_live_continue(paths, a, started_at="2026-10-18T05:01:00Z")
    try:
        code, out, err = run(capsys, "delete", "session", a, "agora:01K6NOSUCH0000000000000", "--yes")
    finally:
        lock.close()
    assert code == 1 and out == "" and "找不到" in err and "跳過" not in err
    assert store.Index(paths).header(a.split(":")[1]) is not None


def test_delete_goes_through_when_the_pending_record_is_a_leftover(env, capsys):
    """G1: the file exists but nobody holds its lock - a continue that could not be
    finished. It must not keep this session from being deleted for ever."""
    _, a, _ = _import(capsys)
    paths = store.Paths.from_env()
    record = {"agora_id": a, "agent": "opencode", "agent_session_id": "ses_gone",
              "dir": "/tmp", "before_count": 1, "parent": {"id": a, "raw_md5": None}}
    _, lock = cli._write_pending(paths, record)
    lock.close()                      # a run that could not be finished leaves this

    code, out, err = run(capsys, "delete", "session", a, "--yes")
    assert code == 0 and out.strip() == a
    assert "中斷的接續沒補存成功" in err
    assert store.Index(paths).header(a.split(":")[1]) is None


def test_editing_one_the_editor_kept_open_while_it_vanished(env, capsys, monkeypatch):
    """F8: $EDITOR can be open for an hour. The session is still on Drive when edit
    starts, and gone by the time it is saved - only the second check sees that (H3)."""
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    import shutil
    from pathlib import Path as P
    remote = P(os.environ["FAKE_REMOTE"]) / "agora" / "sessions" / ulid
    assert remote.is_dir()

    def editor(old):                       # the delete happens while it is open
        shutil.rmtree(remote)
        return {**old, "title": "改好了"}

    monkeypatch.setattr(cli, "_edit_in_editor", editor)
    code, _, err = run(capsys, "edit", "session", a)
    assert code == 1 and "雲端沒有" in err
    assert not remote.exists()


def test_continue_and_edit_survive_a_drive_without_a_sessions_folder(env, capsys, monkeypatch):
    """F2: no sessions/ is "do not know", not a crash (and not a TypeError)."""
    _, a, _ = _import(capsys)
    from pathlib import Path as P
    shutil.rmtree(P(os.environ["FAKE_REMOTE"]) / "agora" / "sessions")
    # Either outcome is fine (the raw really is gone); what must not happen is the
    # TypeError that `ulid not in None` used to raise - and then every later
    # command would fail the same way in `recover_pending` (F2).
    for argv in (("continue", "session", a, "--agent", "opencode"),
                 ("edit", "session", a, "--header", "title=x")):
        code, _, err = run(capsys, *argv)
        assert code in (0, 1, 2), (argv, code, err)
        assert "TypeError" not in err and "非預期的錯誤" not in err, argv


def test_an_interrupted_continue_finished_offline_still_keeps_the_work(env, capsys, monkeypatch):
    """H1: the continue was interrupted, another machine deleted X, a full sync marked
    it - and now we are offline. `_lost_in_cloud` cannot answer, so the marker is the
    only thing stopping X from being written back (and revived)."""
    _, parent, _ = _import(capsys)
    paths = store.Paths.from_env()
    ulid = parent.split(":")[1]
    env.sessions["ses_x"] = ["繼續的問題", "接著做完了"]
    record = {"agora_id": parent, "agent": "opencode", "agent_session_id": "ses_x",
              "dir": "/tmp", "before_count": 1, "parent": {"id": parent, "raw_md5": None},
              "title": "接著做的"}
    _, lock = cli._write_pending(paths, record)      # agora and the agent both died
    lock.close()
    shutil.rmtree(Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions" / ulid)

    index = store.sync(paths)                        # a whole listing: X is marked now
    assert index.missing_in_cloud() == [ulid]         # G1: the leftover record does not block it
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")  # and now Drive cannot be asked

    _, _, err = run(capsys, "search", "session")
    assert "在你接續的時候被別台機器刪掉了" in err
    assert not (Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions" / ulid).exists(), \
        "X must not come back to Drive"
    made = [hdr for _, hdr, _ in store.sync(paths, throttle=False).search([]) if hdr["id"] != parent]
    assert len(made) == 1 and [p["id"] for p in made[0]["agora"]["parents"]] == [parent]


def test_a_continue_whose_session_vanished_keeps_the_work_as_its_own_session(env, capsys):
    """M1: another machine deleted it while the agent worked. The conversation is the
    user's work, so it becomes a session of its own; the deleted one stays deleted."""
    _, parent, _ = _import(capsys)
    paths = store.Paths.from_env()
    ulid = parent.split(":")[1]
    env.sessions["ses_x"] = ["繼續的問題", "接著做完了"]
    record = {"agora_id": parent, "agent": "opencode", "agent_session_id": "ses_x",
              "dir": "/tmp", "before_count": 1, "parent": {"id": parent, "raw_md5": None},
              "title": "接著做的"}
    _, lock = cli._write_pending(paths, record)     # the agent is working: pending exists
    lock.close()
    shutil.rmtree(Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions" / ulid)

    _, _, err = run(capsys, "search", "session")
    assert "在你接續的時候被別台機器刪掉了" in err
    index = store.sync(paths)                       # a full sync: it is gone from Drive now
    assert index.missing_in_cloud() == [ulid] and not index.cloud_has(ulid)
    assert index.header(ulid) is not None           # the deleted one stays put, marked
    kept = [hdr for _, hdr, _ in index.search([]) if hdr["id"] != parent]
    assert len(kept) == 1
    hdr = kept[0]
    assert hdr["agora"]["relation"] == "continue"
    assert [p["id"] for p in hdr["agora"]["parents"]] == [parent]
    assert [s["id"] for s in hdr["sources"]] == ["opencode:ses_x", parent]
    assert hdr["agora"]["source"]["session_id"] == "ses_x"
    body = (paths.mirror / hdr["id"].split(":")[1] / "session.md").read_text(encoding="utf-8")
    assert "接著做完了" in body                     # the work is not thrown away


def test_merge_refuses_a_source_the_cloud_lost(env, capsys):
    a, _ = _lost_in_the_cloud(capsys)
    env.sessions["ses_b"] = ["另一個", "好"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    code, _, err = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    assert code == 1 and "雲端沒有" in err
    assert not env.launched


def test_pull_reports_what_it_skipped(env, capsys):
    """P3: the summary line counts what it pulled, and says how many were already the
    newest instead of quietly counting them as pulled."""
    _, a, _ = _import(capsys)
    paths = store.Paths.from_env()
    # the import already left a copy here, so the "pulled one" case needs it gone
    (paths.mirror / a.split(":")[1] / "session.md").unlink()
    code, out, err = run(capsys, "pull", "session", a)
    assert code == 0 and "拉下 1 個" in out and "略過" not in err
    code, out, err = run(capsys, "pull", "session", a)
    assert code == 0 and "拉下 0 個" in out and "已經是新的，略過 1 個" in err


def test_merge_checks_every_source_before_it_pays_for_any_summary(env, capsys):
    """P2: the second source is the one Drive lost. The first one's summary costs an
    AI call, so all of them are checked first - nothing is paid for."""
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["另一個", "好"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    lost = _lose_it_on_drive(capsys, b)
    env.prompts.clear()

    code, _, err = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    assert code == 1 and lost in err
    assert env.prompts == [], "no AI call before the sources are all checked"


def test_an_interrupted_merge_says_its_own_re_run_hint(env, capsys, monkeypatch):
    """P4: a merge leaves the summaries it already wrote, not a pending continue."""
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["另一個", "好"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")

    def interrupted(prompt, workdir):
        raise KeyboardInterrupt

    monkeypatch.setattr(env, "summarize", interrupted)
    code, _, err = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    assert code == 130 and "沿用已寫好的要約" in err
    assert "自動補存" not in err


def test_delete_of_one_the_cloud_lost_removes_only_the_local_copy(env, capsys):
    a, ulid = _lost_in_the_cloud(capsys)
    code, out, err = run(capsys, "delete", "session", a, "--yes")
    assert code == 0 and out.strip() == a and "只刪本機這份" in err
    assert store.Index(store.Paths.from_env()).header(ulid) is None


def test_a_deleted_session_is_queued_for_the_trash_and_the_command_returns(env, capsys, monkeypatch):
    """3.1 / 4.2: the foreground makes it disappear here and hands the Drive half to the
    background. The command is done when the session is safe locally - it does not wait
    for the purge, because that is the whole point of the queue."""
    from agora import background
    _, sid, _ = _import(capsys)
    paths = store.Paths.from_env()
    ulid = sid.split(":")[1]
    started = []
    monkeypatch.setattr(background, "start", lambda paths=None, **kw: started.append(1) or background.STARTED)

    code, out, err = run(capsys, "delete", "session", sid, "--yes")

    assert code == 0 and out == sid and "背景移到 Drive 垃圾桶" in err
    assert store.queued_for_trash(paths) == {ulid}, "the Drive half is still to do"
    assert started, "and something has to go and do it"
    # still on Drive: this command did not wait for that part
    assert (Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions" / ulid).is_dir()


def test_a_cloud_lost_session_is_not_queued_and_starts_nothing(env, capsys, monkeypatch):
    """L6: there is nothing on Drive to purge, so the queue stays empty - and a uploader
    started for an empty queue is a process that has nothing to do."""
    from agora import background
    a, ulid = _lost_in_the_cloud(capsys)
    started = []
    monkeypatch.setattr(background, "start", lambda paths=None, **kw: started.append(1) or background.STARTED)

    code, _, err = run(capsys, "delete", "session", a, "--yes")

    assert code == 0 and "雲端沒有，只刪本機這份" in err
    assert store.queued_for_trash(store.Paths.from_env()) == set()
    assert not started


def test_delete_still_starts_the_uploader_for_another_session_waiting(env, capsys, monkeypatch):
    """review W1: the opening sync no longer starts anything, so `delete` has to start the
    uploader at the end - not only for the queue it just filled, but for whatever else
    was already waiting, or one command would strand another command's upload."""
    from agora import background
    _, sid, _ = _import(capsys)
    paths = store.Paths.from_env()
    shutil.rmtree(Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions" / sid.split(":")[1])
    started = []
    monkeypatch.setattr(background, "start", lambda p=None, **kw: started.append(p) or background.STARTED)
    monkeypatch.setattr(store, "outbox_count", lambda p: 1)     # something else is waiting
    run(capsys, "search", "session", "--filter", "text~=Markdown", "--no-sync")
    before = len(started)      # whatever a command starts on its own is not this one's doing

    code, _, err = run(capsys, "delete", "session", sid, "--yes")

    assert code == 0
    assert store.queued_for_trash(paths) == set()     # Drive lost it: nothing to purge
    assert len(started) > before, "the uploader starts for the outbox too, not only for the queue"
    assert "雲端沒有" in err


def test_delete_says_exit_3_when_the_uploader_could_not_start(env, capsys, monkeypatch):
    """W4: the Drive half is queued and safe, but with no uploader nobody would do it -
    so this is the old exit 3 with the old words, not a cheerful「背景移到」."""
    from agora import background
    _, sid, _ = _import(capsys)
    paths = store.Paths.from_env()
    ulid = sid.split(":")[1]
    started = []
    monkeypatch.setattr(background, "start", lambda p=None, **kw: started.append(p) or background.FAILED)

    code, _, err = run(capsys, "delete", "session", sid, "--yes")

    assert code == 3 and started
    assert "背景上傳啟動失敗" in err and "要等之後的指令" in err
    assert store.queued_for_trash(paths) == {ulid}, "the queue is what the next command picks up"
    assert store.Index(paths).header(ulid) is None


def test_a_continued_session_deleted_elsewhere_is_saved_as_a_continue(env, capsys, monkeypatch):
    """G2: a continue that finds its session gone is saved as a session of its own, and it
    is a `continue` - the conversation is the user's work. An edit is not a relation at
    all, so its rescue keeps X's."""
    _, sid, _ = _import(capsys)
    paths = store.Paths.from_env()
    ulid = sid.split(":")[1]
    env.sessions["ses_a"].append("接著做完了")
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copy")      # the write stays in the outbox
    code, _, err = run(capsys, "continue", "session", sid, "--agent", "opencode", "--dir", "/tmp")
    monkeypatch.delenv("FAKE_RCLONE_FAIL")
    assert code == 3, err                       # it is safe here, just not on Drive yet
    assert ulid in store.outbox_ulids(paths)
    shutil.rmtree(Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions" / ulid)
    assert store.upload_batch(store.Drive(paths), paths) == []

    kept = [p.name for p in (Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions").iterdir()
            if p.is_dir()]
    assert ulid not in kept
    (new_id,) = kept
    hdr, _ = h.split_document((Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions"
                               / new_id / "session.md").read_text(encoding="utf-8"))
    assert h.agora_of(hdr)["relation"] == "continue"


def test_the_next_command_says_how_many_are_waiting_for_the_drive_trash(env, capsys):
    """N10 / design L4: a purge that failed leaves the session on Drive, and the next
    command has to say so. With a real background process those lines only reach
    upload.log, so without this the user never finds out (review W2)."""
    paths = store.Paths.from_env()
    paths.trash_queue.mkdir(parents=True, exist_ok=True)
    (paths.trash_queue / h.new_ulid()).write_text("", encoding="utf-8")
    (paths.trash_queue / h.new_ulid()).write_text("", encoding="utf-8")

    _, _, err = run(capsys, "search", "session", "--filter", "text~=沒有這個", "--no-sync")
    assert "有 2 個等著移到 Drive 垃圾桶" in err

    # and not while the background is on it: that run says so itself
    with store.hold_upload_lock(paths):
        _, _, quiet = run(capsys, "search", "session", "--filter", "text~=沒有這個", "--no-sync")
    assert "等著移到 Drive 垃圾桶" not in quiet


def test_a_session_deleted_before_its_upload_never_goes_up(env, capsys, monkeypatch):
    """L3 / spec「改完馬上刪」: an edit that has not reached Drive yet is dropped on the
    way out, not sent first.

    Nothing is stubbed here on purpose (review W1): with `background.start` replaced, the
    opening sync could not have started an upload either, so the test passed whatever
    `delete` did. Inline instead, and the assertion is about rclone: while delete runs,
    nothing is copied."""
    calls_log = Path(os.environ["FAKE_REMOTE"]).parent / "calls.log"
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copy")        # the import cannot go up
    _, sid, _ = _import(capsys)
    paths = store.Paths.from_env()
    ulid = sid.split(":")[1]
    assert ulid in store.outbox_ulids(paths), "the setup has to leave it waiting"
    monkeypatch.delenv("FAKE_RCLONE_FAIL")
    calls_log.unlink(missing_ok=True)

    code, _, _ = run(capsys, "delete", "session", sid, "--yes")

    assert code == 0
    copied = [c for c in calls_log.read_text().splitlines() if '"copy' in c] \
        if calls_log.exists() else []
    assert copied == [], f"delete sent the version it is deleting: {copied}"
    assert ulid not in store.outbox_ulids(paths)
    assert not (Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions" / ulid).exists()


def test_pull_refuses_a_session_queued_for_deletion(env, capsys):
    """3.3 / review S3: refused has to be counted as refused. pull counts what it handled
    as done, so saying the line and returning would end with「拉下 1 個」and exit 0 - the
    same thing push would have reported as a failure."""
    from agora import cache
    _, sid, _ = _import(capsys)
    paths = store.Paths.from_env()
    ulid = sid.split(":")[1]
    store.forget_local(paths, ulid)
    paths.trash_queue.mkdir(parents=True, exist_ok=True)
    (paths.trash_queue / ulid).write_text("", encoding="utf-8")
    capsys.readouterr()

    done, failed = cache.pull(paths, [ulid], {})

    assert (done, failed) == (0, 1)
    assert "正在刪除，不能 pull" in capsys.readouterr().err
    assert store.Index(paths).header(ulid) is None, "and it did not come back"


def test_a_child_the_cloud_lost_does_not_make_import_branch(env, capsys):
    """The other half of「不算成別人的子 Session」: a session whose only child was
    deleted on another machine has not branched, so importing its source again
    updates it in place instead of forking a new Session off it."""
    _, a, _ = _import(capsys)
    env.sessions["ses_b"] = ["讀取 CSV", "好"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_b", "--agent", "opencode")
    _, merge, _ = run(capsys, "merge", "session", a, b, "--agent", "opencode")
    _lose_it_on_drive(capsys, merge)          # the child is gone from Drive, marked here

    env.sessions["ses_a"].append("又聊了一句")    # the source grew, so this is an update
    code, out, _ = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert code == 0 and out.strip() == a, "updated in place, no new branch"


def test_importing_the_same_source_again_makes_a_new_session(env, capsys):
    """The old one is a copy of something another machine deleted; overwriting it
    would write over the deletion."""
    a, ulid = _lost_in_the_cloud(capsys)
    code, out, _ = run(capsys, "import", "session", "--external-session-id", "ses_a",
                       "--agent", "opencode")
    assert code == 0 and out.strip() != a
    assert store.Index(store.Paths.from_env()).header(ulid) is not None   # the old one stays


def test_delete_drops_a_version_an_uploader_left_aside_too(env, capsys, monkeypatch):
    """K1 follow-on: a `.done-X` left by a crash counts as waiting now, and the next
    background puts it back and sends it. Deleting X must take it too, or the session
    the user just deleted comes back from the outbox."""
    from agora import background
    _, sid, _ = _import(capsys)
    paths = store.Paths.from_env()
    ulid = sid.split(":")[1]
    aside = paths.outbox / f".done-{ulid}"
    aside.mkdir(parents=True)
    (aside / "session.md").write_text("當掉時留在一旁的\n", encoding="utf-8")
    monkeypatch.setattr(background, "start", lambda p=None, **kw: background.STARTED)

    code, _, err = run(capsys, "delete", "session", sid, "--yes")

    assert code == 0, err
    assert not aside.exists()
    assert store.outbox_count(paths) == 0


def test_a_delete_with_nothing_queued_does_not_blame_the_trash_when_the_uploader_fails(env, capsys, monkeypatch):
    """G4: a cloud-lost session queues nothing; the uploader was started for what was
    already in the outbox, so that is what has to wait - not a「移到 Drive 垃圾桶」."""
    from agora import background
    a, ulid = _lost_in_the_cloud(capsys)
    paths = store.Paths.from_env()
    (paths.outbox / "01AAAAAAAAAAAAAAAAAAAAAAAA").mkdir(parents=True)   # something else waiting
    monkeypatch.setattr(background, "start", lambda p=None, **kw: background.FAILED)

    code, _, err = run(capsys, "delete", "session", a, "--yes")

    assert code == 3, err
    assert "背景上傳啟動失敗，outbox 的上傳要等之後的指令" in err
    assert "垃圾桶" not in err


# --- #462 C-1～C-6: one Session is a merge of it (design-notes/462 §10.3) -----------
#
# Direction B for 沉澱: the session a role was on last time is written into one
# summary with `merge session <S>`, then attached. The contract is design-notes/462
# §10.3; the names here say which C-row they hold, so a red one names the row.

def test_c1_one_session_makes_a_merge_with_one_section(env, capsys):
    """C-1: one id, one summarize call, a new merge whose only source is S."""
    _, a, _ = _import(capsys)
    paths = store.Paths.from_env()
    assert not list((paths.state / "merge-sections").glob("*.json"))  # nothing paid for yet

    code, c, err = run(capsys, "merge", "session", a, "--agent", "opencode")

    assert code == 0, err
    assert c.startswith("agora:") and c != a and len(env.prompts) == 1
    hdr = store.Index(paths).header(c.split(":")[1])
    assert hdr["agora"]["relation"] == "merge"
    assert [p["id"] for p in hdr["agora"]["parents"]] == [a]
    assert hdr["title"] == "merge: 把 CSV 轉成 Markdown 表格"
    _, raw, _ = run(capsys, "show", "session", c, "--raw")
    sections = json.loads(raw)["sections"]
    assert [sec["id"] for sec in sections] == [a] and len(sections) == 1
    _, out, _ = run(capsys, "show", "session", c)
    assert out.count("### 「") == 1
    assert f"### 「把 CSV 轉成 Markdown 表格」（原本是 opencode）\n`{a}`" in out


def test_c1a_a_paid_for_summary_is_reused_without_ai(env, capsys):
    """C-1 (a): the merge-sections cache already has S - no AI call the second time."""
    _, a, _ = _import(capsys)
    run(capsys, "merge", "session", a, "--agent", "opencode")

    code, c, err = run(capsys, "merge", "session", a, "--agent", "opencode")

    assert code == 0 and c.startswith("agora:") and len(env.prompts) == 1
    assert "沿用" in err


def test_c1b_two_bad_answers_then_a_good_one_merges(env, capsys):
    """C-1 (b): two unqualified answers, the third is fine - 3 calls, exit 0."""
    _, a, _ = _import(capsys)
    good = json.dumps({"purpose": "p", "decisions": [], "progress": "q", "open_questions": []})
    env.answers = ["不是 JSON", json.dumps({"purpose": "p"}), good]

    code, c, err = run(capsys, "merge", "session", a, "--agent", "opencode")

    assert code == 0, err
    assert len(env.prompts) == 3 and c.startswith("agora:")


def test_c1b_three_bad_answers_exit_2_and_save_nothing(env, capsys):
    """C-1 (b): three unqualified answers - exit 2, and no Session is written."""
    _, a, _ = _import(capsys)
    paths = store.Paths.from_env()
    rows, queued = len(store.Index(paths).search([])), store.outbox_ulids(paths)
    env.answers = ["{}", "{}", "{}"]

    code, out, err = run(capsys, "merge", "session", a, "--agent", "opencode")

    assert code == 2 and out == "" and "連續 3 次" in err
    assert len(env.prompts) == 3
    assert len(store.Index(paths).search([])) == rows and store.outbox_ulids(paths) == queued


def test_c1c_an_upload_that_did_not_finish_exits_3(env, capsys, monkeypatch):
    """C-1 (c): the summary is here but Drive did not take it - exit 3, C in the outbox."""
    _, a, _ = _import(capsys)
    paths = store.Paths.from_env()
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copyto")

    code, out, err = run(capsys, "merge", "session", a, "--agent", "opencode")

    assert code == cli.EXIT_IN_OUTBOX == 3 and "outbox" in err
    assert out.startswith("agora:") and out.split(":")[1] in store.outbox_ulids(paths)


def test_c1_one_source_that_is_already_a_summary_is_refused(env, capsys):
    """C-1: the new refusal - a single source that is itself a merge. No AI, nothing
    saved. Two sources may still include a summary (that behaviour is unchanged)."""
    _, a, _ = _import(capsys)
    _, c, _ = run(capsys, "merge", "session", a, "--agent", "opencode")
    paths = store.Paths.from_env()
    calls, rows, queued = len(env.prompts), len(store.Index(paths).search([])), store.outbox_ulids(paths)

    code, out, err = run(capsys, "merge", "session", c, "--agent", "opencode")

    assert code == 1 and out == "" and "已經是要約" in err and c in err
    assert len(env.prompts) == calls
    assert len(store.Index(paths).search([])) == rows and store.outbox_ulids(paths) == queued
    code, again, err = run(capsys, "merge", "session", c, a, "--agent", "opencode")
    assert code == 0 and again.startswith("agora:") and again != c, err


def test_c1_merge_without_a_session_is_refused(env, capsys):
    """C-1: no id at all is still a refusal (exit 1)."""
    code, out, err = run(capsys, "merge", "session", "--agent", "opencode")

    assert code == 1 and out == "" and "Session" in err and "要給" in err


def test_c2_tags_are_set_and_the_summary_sorts_first(env, capsys):
    """C-2: C carries exactly the tag that was asked for, and `--sort updated` puts C
    before S for the role the next start looks up."""
    _, a, _ = _import(capsys, "--header", "tags=[role:R]")
    code, c, err = run(capsys, "merge", "session", a, "--agent", "opencode",
                       "--header", "tags=[role:R]")
    assert code == 0, err
    assert store.Index(store.Paths.from_env()).header(c.split(":")[1])["tags"] == ["role:R"]

    code, out, err = run(capsys, "search", "session", "--filter", "tags=role:R",
                         "--sort", "updated", "--json", "--no-sync")

    assert code == 0, err
    assert [row["id"] for row in json.loads(out)] == [c, a]


def test_c2_the_same_second_is_ordered_by_the_ulid(env, capsys, monkeypatch):
    """C-2 (same second): `updated_at` only goes down to the second, so S and C share
    it; C's ULID millisecond is plainly later, so C comes first on the ULID tie.
    The clock moves 500 ms inside one second - the random tail never decides."""
    monkeypatch.setenv("AGORA_NOW", "1763164800.2")
    _, a, _ = _import(capsys, "--header", "tags=[role:R]")
    monkeypatch.setenv("AGORA_NOW", "1763164800.7")

    code, c, err = run(capsys, "merge", "session", a, "--agent", "opencode",
                       "--header", "tags=[role:R]")
    assert code == 0, err
    index = store.Index(store.Paths.from_env())
    ha, hc = index.header(a.split(":")[1]), index.header(c.split(":")[1])
    assert h.agora_of(ha)["updated_at"] == h.agora_of(hc)["updated_at"]   # the same second
    assert a.split(":")[1][:10] < c.split(":")[1][:10]                    # C's ms is later

    code, out, err = run(capsys, "search", "session", "--filter", "tags=role:R",
                         "--sort", "updated", "--json", "--no-sync")

    assert code == 0, err
    assert [row["id"] for row in json.loads(out)] == [c, a]


def test_c3_the_source_header_and_outbox_stay_as_they_were(env, capsys):
    """C-3: summarizing S does not touch S - same bytes, same header, no new version
    of S waiting in the outbox (the premise: S was not queued to begin with)."""
    _, a, _ = _import(capsys)
    paths = store.Paths.from_env()
    ulid = a.split(":")[1]
    md = paths.mirror / ulid / "session.md"
    before_bytes, before_header = md.read_bytes(), store.Index(paths).header(ulid)
    before_outbox = store.outbox_ulids(paths)
    assert ulid not in before_outbox

    code, c, err = run(capsys, "merge", "session", a, "--agent", "opencode")

    assert code == 0, err
    assert md.read_bytes() == before_bytes
    assert store.Index(paths).header(ulid) == before_header
    assert store.outbox_ulids(paths) == before_outbox


def test_c4_continuing_a_one_source_merge_writes_back_into_it(env, capsys):
    """C-4: C behaves like any other merge - continue writes into C itself, the
    summary is what is loaded, `parents` is still [S], and S is untouched."""
    _, a, _ = _import(capsys)
    paths = store.Paths.from_env()
    source_md = paths.mirror / a.split(":")[1] / "session.md"
    source_before = source_md.read_bytes()
    _, c, _ = run(capsys, "merge", "session", a, "--agent", "opencode")

    code, out, err = run(capsys, "continue", "session", c, "--agent", "opencode", "--dir", "/tmp",
                         "--add-tag", "role:R")

    assert code == 0 and out == c, err                       # the same Session, no new one
    hdr = store.Index(paths).header(c.split(":")[1])
    assert hdr["agora"]["relation"] == "continue"
    assert "merge" not in hdr["agora"] and hdr.get("status") != "draft"
    assert [p["id"] for p in hdr["agora"]["parents"]] == [a]
    assert hdr["tags"] == ["role:R"]
    loaded = env.sessions[env.launched[-1].agent_session_id]
    assert loaded[0].startswith(cli.MERGE_NOTE.format(by="opencode/fake-model"))
    assert loaded[1] == cli.MERGE_READY
    assert source_md.read_bytes() == source_before


def test_c5_a_source_of_a_one_source_merge_cannot_be_deleted(env, capsys):
    """C-5: S has a child now, so delete refuses and names C; S is still here."""
    _, a, _ = _import(capsys)
    _, c, _ = run(capsys, "merge", "session", a, "--agent", "opencode")

    code, out, err = run(capsys, "delete", "session", a, "--yes")

    assert code == 1 and out == "" and c in err
    assert (store.Paths.from_env().mirror / a.split(":")[1] / "session.md").exists()


def test_c6_a_long_source_keeps_its_head_and_tail_and_is_paid_for_once(env, capsys):
    """C-6: over 60,000 characters the summarizer gets the head, a note, and the
    tail - and a re-run of the same one-source merge reuses that summary."""
    env.sessions["ses_long"] = ["長" * 61000 + "結尾", "好"]
    _, b, _ = run(capsys, "import", "session", "--external-session-id", "ses_long",
                  "--agent", "opencode")
    # the fake agent's default answer quotes the source, which is longer than a section
    # may be; the cut is what this test is about, so answer with a short good one
    env.answers = [json.dumps({"purpose": "長的那段", "decisions": [], "progress": "好",
                              "open_questions": []}, ensure_ascii=False)]

    code, c, err = run(capsys, "merge", "session", b, "--agent", "opencode")
    assert code == 0, err
    paths = store.Paths.from_env()
    body = h.split_document((paths.mirror / b.split(":")[1] / "session.md").read_text())[1]
    assert len(body) > cli.SOURCE_MAX == 60_000
    half = cli.SOURCE_MAX // 2
    cut = (f"{body[:half]}\n\n（中間省略 {len(body) - cli.SOURCE_MAX} 字；"
           f"完整內容用 `agora show session {b}` 看）\n\n{body[-half:]}")
    assert cut in env.prompts[-1][0]

    code, c2, err = run(capsys, "merge", "session", b, "--agent", "opencode")

    assert code == 0 and c2.startswith("agora:") and len(env.prompts) == 1
    assert "沿用" in err


def test_c1_a_source_only_on_drive_is_read_after_the_sync(env, capsys):
    """C-1: the header is read *after* the sync. A session this machine has never
    seen is found (merge works), and a summary among them is still refused by its
    relation rather than reported as a missing id."""
    _, a, _ = _import(capsys)
    _, c, _ = run(capsys, "merge", "session", a, "--agent", "opencode")
    paths = store.Paths.from_env()
    shutil.rmtree(paths.cache)               # this machine forgot both: Drive still has them

    code, again, err = run(capsys, "merge", "session", a, "--agent", "opencode")
    assert code == 0 and again.startswith("agora:"), err

    shutil.rmtree(paths.cache)
    code, out, err = run(capsys, "merge", "session", c, "--agent", "opencode")
    assert code == 1 and out == "" and "已經是要約" in err and "找不到" not in err
