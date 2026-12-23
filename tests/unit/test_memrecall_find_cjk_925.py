"""memrecall find with CJK queries (#925 A, design 925-design C-925-1..14). Fake data only."""

from __future__ import annotations
import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import json
import random

import pytest

from memrecall import cli, retrieve, store
from _memrecall_world import world  # noqa: F401


def U(n: int) -> str:
    return f"01JA{n:022d}"


@pytest.fixture
def q(world, monkeypatch, capsys):
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(world.state))

    def run(*args):
        capsys.readouterr()
        code = cli.main(list(args))
        out, err = capsys.readouterr()
        return code, out, err
    return run


def found(q, text):
    code, out, err = q("find", text, "--json")
    assert code == 0, err
    return [r["ulid"] for r in json.loads(out)["results"]]


def index(world, **bodies):
    for ulid, body in bodies.items():
        world.put(ulid, body + "\n")
    world.run()


# --- C-925-1 long sentence ------------------------------------------------------------------

def test_c1_long_unspaced_sentence_hits_the_chunk_with_most_of_it(world, q):
    index(world, **{U(1): "我們討論了上傳器的重試改成停放的做法，結論如下。", U(2): "完全無關的英文 notes about tea"})
    assert found(q, "上傳器的重試改成停放為什麼") == [U(1)]


# --- C-925-2 mixed words --------------------------------------------------------------------

def test_c2_mixed_query_needs_half_the_units_not_all(world, q):
    index(world, **{U(1): "the capabilities fingerprint 欄位已經改了"})
    assert found(q, "capabilities fingerprint 欄位版本") == [U(1)]


# --- C-925-3 two-character terms ------------------------------------------------------------

def test_c3_two_char_terms_use_like_and_need_both(world, q):
    index(world, **{U(1): "只有停放的紀錄", U(2): "只有重試的紀錄", U(3): "停放之後又重試了"})
    assert found(q, "停放 重試") == [U(3)]


# --- C-925-4 unrelated stays empty ----------------------------------------------------------

@pytest.mark.parametrize("text", ["我們今天去公園吃飯", "明天的會議在哪裡舉行", "鯨魚遷徙路線調查報告"])
def test_c4_unrelated_chinese_queries_get_nothing(world, q, text):
    index(world, **{U(1): "今天天氣很好，我們去公園散步", U(2): "記憶層的索引做了很多事"})
    assert found(q, text) == []


# --- C-925-5 threshold table ----------------------------------------------------------------

def test_c5_need_table():
    assert [retrieve.need(n) for n in (1, 2, 3, 4, 5, 11, 24)] == [1, 2, 2, 2, 3, 6, 12]


def test_c5_four_units_two_hits_appear_one_hit_does_not(world, q):
    index(world, **{U(1): "xx甲乙丙丁xx", U(2): "xx甲乙丙xx戊己"})   # 2 windows / 1 window of 甲乙丙丁戊己
    assert retrieve.query_units("甲乙丙丁戊己").fts == ("甲乙丙", "乙丙丁", "丙丁戊", "丁戊己")
    assert found(q, "甲乙丙丁戊己") == [U(1)]


# --- C-925-6 English unchanged --------------------------------------------------------------

ENGLISH = [("needle", '"needle"'), ("a b", '"a b"'), ("foo bar", '"foo" AND "bar"'),
           ("skill-effect", '"skill-effect"'), ('say "hi"', '"say" AND """hi"""'), ("ab cd", '"ab cd"')]


@pytest.mark.parametrize("text,expr", ENGLISH)
def test_c6_english_keeps_the_old_expression_and_path(world, q, monkeypatch, text, expr):
    assert retrieve.match_expr(text) == expr
    assert retrieve.query_units(text) == retrieve.Units((), (), False)

    def boom(*a, **k):
        raise AssertionError("new path used")
    monkeypatch.setattr(store.Store, "fts_candidates", boom)
    monkeypatch.setattr(store.Store, "like_candidates", boom)
    index(world, **{U(1): "needle foo bar skill-effect say \"hi\" a b ab cd"})
    assert found(q, text) == [U(1)]


# --- C-925-7 unit cap -----------------------------------------------------------------------

def test_c7_units_capped_with_first_and_last_window(world, q):
    run = "".join(chr(0x4E00 + i) for i in range(200))
    units = retrieve.query_units(run)
    assert len(units.fts) <= retrieve.MAX_UNITS
    assert units.fts[0] == run[:3] and units.fts[-1] == run[-3:]
    index(world, **{U(1): run})
    assert found(q, run) == [U(1)]


# --- C-925-8 punctuation --------------------------------------------------------------------

def test_c8_punctuation_splits_runs():
    units = retrieve.query_units("上傳器，重試改成停放？")
    assert not any("，" in u or "？" in u for u in units.fts)
    assert "上傳器" in units.fts and {"重試改", "試改成", "改成停", "成停放"} <= set(units.fts)


# --- C-925-9 quotes and keywords ------------------------------------------------------------

def test_c9_quotes_and_fts_keywords_do_not_break_the_query(world, q):
    index(world, **{U(1): '上傳器 say"hi" ab"c AND NEAR 重試'})
    assert found(q, '上傳器 say"hi" ab"c AND NEAR* 重試') == [U(1)]
    assert found(q, '"上傳器" OR NEAR(重試) *') in ([], [U(1)])


# --- C-925-10 ranking -----------------------------------------------------------------------

def test_c10_higher_coverage_ranks_first_even_when_bm25_disagrees(world, q, monkeypatch):
    monkeypatch.setenv("MEMRECALL_MAX_SHOW_PER_RUN", "1000")
    rnd = random.Random(7)
    chars = [chr(c) for c in range(0x4E00, 0x4E00 + 3000)]
    run = "甲乙丙丁戊己庚辛壬癸子丑寅"                       # 11 windows
    fill = {U(100 + i): "".join(rnd.choice(chars) for _ in range(300)) for i in range(12)}
    long8 = run[:10] + "".join(rnd.choice(chars) for _ in range(1500))     # 8/11 windows, long: worse bm25
    short6 = run[:8] * 6                                                  # 6/11 windows, short: better bm25
    index(world, **fill, **{U(1): short6, U(2): long8})
    assert found(q, run)[:2] == [U(2), U(1)]


def test_c10b_same_coverage_better_bm25_first(world, q, monkeypatch):
    monkeypatch.setenv("MEMRECALL_MAX_SHOW_PER_RUN", "1000")
    rnd = random.Random(11)
    chars = [chr(c) for c in range(0x4E00, 0x4E00 + 3000)]
    run = "甲乙丙丁戊己庚辛壬癸子丑寅"                       # 11 windows
    fill = {U(100 + i): "".join(rnd.choice(chars) for _ in range(300)) for i in range(12)}
    long6 = run[:8] + "".join(rnd.choice(chars) for _ in range(300))      # 6/11 windows, long: worse bm25
    short6 = run[:8] * 6                                                  # 6/11 windows, short: better bm25
    index(world, **fill, **{U(1): long6, U(2): short6})
    assert found(q, run)[:2] == [U(2), U(1)]


# --- C-925-11 two-char terms are a bonus ----------------------------------------------------

def test_c11_two_char_terms_never_required_but_rank_up(world, q):
    index(world, **{U(1): "twin only here", U(2): "twin 切換 here"})
    assert found(q, "twin 切換 退回") == [U(2), U(1)]


# --- C-925-12 candidate cap -----------------------------------------------------------------

def test_c12_cap_is_passed_to_the_store(world, q, monkeypatch):
    monkeypatch.setattr(retrieve, "CANDIDATE_CAP", 2)
    caps = []
    real = store.Store.fts_candidates
    monkeypatch.setattr(store.Store, "fts_candidates", lambda self, m, cap: caps.append(cap) or real(self, m, cap))
    index(world, **{U(i): f"重試改成停放 {i}" for i in range(1, 6)})
    assert len(found(q, "重試改成停放")) <= 2 and caps == [2]


def test_c12_like_fallback_newest_first_and_capped(world, q, monkeypatch):
    monkeypatch.setattr(retrieve, "CANDIDATE_CAP", 2)
    index(world, **{U(i): f"停放 重試 {i}" for i in range(1, 6)})
    assert sorted(found(q, "停放 重試")) == [U(4), U(5)]      # the two newest


# --- C-925-13 no units ----------------------------------------------------------------------

@pytest.mark.parametrize("text", ["的 了 是", "ab cd"])
def test_c13_no_units_falls_back_to_the_whole_phrase(world, q, text):
    assert not (retrieve.query_units(text).fts or retrieve.query_units(text).short)
    index(world, **{U(1): f"前 {text} 後"})
    assert found(q, text) == [U(1)]


# --- C-925-14 interface ---------------------------------------------------------------------

def test_c14_interface_unchanged(world, q):
    assert retrieve.MIN_QUERY_CHARS == 3
    index(world, **{U(1): "上傳器的重試改成停放"})
    code, _out, err = q("find", "重試")
    assert code == 2 and retrieve.SHORT_QUERY_HINT in err
    code, out, _ = q("find", "上傳器的重試", "--json")
    assert code == 0 and set(json.loads(out)) == {"index", "incomplete", "notice", "index_scope", "scoped", "cut", "results"}
    assert set(json.loads(out)["results"][0]) == {"ulid", "ulids", "title", "kind", "why", "snippet", "body_sha256", "blocked", "hint"}


# --- extra: unit splitting details ----------------------------------------------------------

def test_non_cjk_words_stay_whole_and_short_ascii_dropped():
    u = retrieve.query_units("skill-effect ab 重試改")
    assert u.fts == ("skill-effect", "重試改") and u.short == ()


# --- punctuation stuck to non-CJK words -----------------------------------------------------

def test_trailing_ascii_punctuation_does_not_break_a_word(world, q):
    index(world, **{U(1): "the fingerprint 欄位已經改了"})
    assert retrieve.query_units("fingerprint. 欄位").fts == ("fingerprint",)
    assert found(q, "fingerprint. 欄位") == found(q, "fingerprint 欄位") == [U(1)]


def test_meaningful_symbols_are_not_stripped():
    assert retrieve.query_units("C++ 欄位").fts == ("C++",)
    assert retrieve.query_units("[1] 欄位").fts == ("[1]",)
    assert retrieve.query_units("(v2) 欄位").fts == ("(v2)",)
    assert retrieve.query_units("node.js 欄位").fts == ("node.js",)      # inner dots stay
    assert retrieve.query_units("e.g. 欄位").fts == ("e.g",)             # edge dot goes; 3 chars is enough
    assert retrieve.query_units("“fingerprint”， 欄位").fts == ("fingerprint",)


def test_pure_punctuation_word_is_not_a_unit():
    assert retrieve.query_units("??? 欄位版本").fts == ("欄位版", "位版本")
    assert retrieve.query_units("skill-effect, 重試改").fts == ("skill-effect", "重試改")


@pytest.mark.parametrize("query", [
    "(fingerprint) 欄位", "[fingerprint] 欄位", "(fingerprint). 欄位", "fingerprint… 欄位",
    "「fingerprint」 欄位", "fingerprint） 欄位",
])
def test_wrapped_english_word_finds_the_same_chunk_as_the_bare_word(world, q, query):
    index(world, **{U(1): "see fingerprint 欄位已經改了", U(2): "C++ 欄位與 [1] 項目"})
    assert found(q, query) == found(q, "fingerprint 欄位") == [U(1)]


def test_short_wrapped_term_keeps_its_brackets_in_find(world, q):
    index(world, **{U(1): "see fingerprint 欄位已經改了", U(2): "C++ 欄位與 [1] 項目", U(3): "v2 欄位 notes", U(4): "(v2) 欄位"})
    assert found(q, "(v2) 欄位") == [U(4)]
    assert found(q, "C++ 欄位") == [U(2)]
    assert found(q, "[1] 欄位") == [U(2)]


def test_bracket_rule_units():
    assert retrieve.query_units("(fingerprint) 欄位").fts == ("fingerprint",)
    assert retrieve.query_units("fingerprint… 欄位").fts == ("fingerprint",)
    assert retrieve.query_units("「fingerprint」 欄位").fts == ("fingerprint",)
    assert retrieve.query_units("??? 欄位").fts == ()
