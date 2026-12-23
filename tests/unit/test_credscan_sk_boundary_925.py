"""#925 B1: the `sk-key` rule skips long `task-…` style slugs, and nothing else.

Contracts C-925-B1, B2 (matrix), B2b, B3, B9 (old vs new), B10 (timing); design:
docs/design-notes/925-memrecall-find-cjk.md section 8. Every fake key is assembled at
run time (split prefix, random body), so this file holds no complete key pattern.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import random
import re
import subprocess
import time
from collections import Counter
from pathlib import Path

import pytest

from agora import credscan

SK = "s" + "k-"
_RNG = random.Random(925)
_NO_S = "abcdefghijklmnopqrtuvwxyz"  # no "s": a body can never spell a second `sk-`
_B62 = _NO_S + _NO_S.upper() + "0123456789"
_HEX = "0123456789abcdef"
_OLD = re.compile(rf"{SK}[A-Za-z0-9_-]{{20,}}")


def _rnd(alphabet: str, n: int) -> str:
    return "".join(_RNG.choice(alphabet) for _ in range(n))


def _fakes() -> dict[str, str]:
    """Eight key shapes, each starting at `sk-` (design 8.6 B2)."""
    b62 = list(_rnd(_B62, 48))
    b62[0], b62[1] = "A", "1"  # force upper+digit so (a) always holds
    low = _rnd(_NO_S, 48)
    h = _rnd(_HEX, 32)
    uuid = "-".join(_rnd(_HEX, n) for n in (8, 4, 4, 4, 12))
    return {
        "base62": SK + "".join(b62),
        "hex32": SK + h,
        "proj": SK + "proj-" + _rnd(_B62, 60) + "T3BlbkFJ" + _rnd(_B62, 60),
        "or-v1": SK + "or-v1-" + _rnd(_HEX, 64),
        "short-mixed": SK + "Ab1-Cd2-Ef3-Gh4-Ij5-Kl6-Mn7",
        "lower48": SK + low,
        "uuid": SK + uuid,
        "seg4-lower48": SK + "-".join(_rnd(_NO_S, 4) for _ in range(12)),
    }


FAKES = _fakes()
FIRST_SIX = ["base62", "hex32", "proj", "or-v1", "short-mixed", "lower48"]


def names(text: str) -> list[str]:
    return [h[0] for h in credscan.scan_text(text)]


# Looks like a task-ish slug the old rule wrongly blocked (design 8.2).
FALSE_POSITIVES = [
    "task-implement-credscan-fix-now",
    "desk-reservation-system-calendar-view",
    "disk-usage-report-generator-tool",
    "risk-assessment-framework-doc-update",
    "mask-all-sensitive-fields-before-save",
    "branch: fix/task-918-silent-types-fingerprint",
]


# --- C-925-B1 ---------------------------------------------------------------

@pytest.mark.parametrize("text", FALSE_POSITIVES)
def test_b1_false_positive_slugs_not_flagged(text):
    assert _OLD.search(text), "sample must be one the old rule blocked"
    assert credscan.scan_text(text) == []


# --- C-925-B2 ---------------------------------------------------------------

# Glue before `ta`: ASCII, non-ASCII letters, combining marks (NFC/NFD), zero-width, format (Cf) chars.
GLUE = [
    "Bearer", "tokenx", "ABC", "\\n", "subta", "Ta", "Task", "中ta", "éta", "中ma",
    "e\u0301ta", "\u200bta", "\u200dta", "\u200cta", "\u2060ta", "\ufeffta",
    "\u00adta", "\u200eta", "\u202ata", "\u2061ta", "\u2066ta", "\u0600ta",
    "\u0438\u0306ta", "\u0915\u093fta", "\U000e0041ta",
]


@pytest.mark.parametrize("fmt", FAKES)
@pytest.mark.parametrize("glue", GLUE)
def test_b2_other_glued_prefixes_still_block(glue, fmt):
    assert names(glue + FAKES[fmt]) == ["sk-key"]


@pytest.mark.parametrize("fmt", FAKES)
def test_b2_bare_key_blocks(fmt):
    assert names(FAKES[fmt]) == ["sk-key"]


@pytest.mark.parametrize("fmt", FAKES)
@pytest.mark.parametrize("before", ["_", "-", "/", '"', "\n", " ", "=", ":", "x-"])
def test_b2_non_alnum_before_blocks(before, fmt):
    assert names("k" + before + FAKES[fmt]) == ["sk-key"]


@pytest.mark.parametrize("fmt", FIRST_SIX)
@pytest.mark.parametrize("word", ["ta", "de", "di", "ri", "ma"])
@pytest.mark.parametrize("lead", ["", " ", "= ", "/"])
def test_b2_task_family_with_signal_blocks(lead, word, fmt):
    assert names(lead + word + FAKES[fmt]) == ["sk-key"]


def test_b2_anthropic_key_counted_once_as_anthropic():
    assert names("sk-" + "ant-" + _rnd(_B62, 40)) == ["anthropic-key"]


# --- C-925-B2b --------------------------------------------------------------

@pytest.mark.parametrize(
    "text",
    FALSE_POSITIVES
    + ["(task-implement-credscan-fix-now)", "_task-implement-credscan-fix-now", "-desk-reservation-system-calendar-view"],
)
def test_b2b_released_slugs(text):
    assert credscan.scan_text(text) == []


# Known false positives: fail-closed on purpose, not a bug. Changing any of these
# (widening the word list, tightening (b)) needs PMO's decision (J-925-6).
@pytest.mark.parametrize(
    "text",
    [
        "task-internationalization-plan",
        "desk-internationalization",
        "subtask-implement-credscan-fix-now",
        "Task-implement-credscan-fix-now",
        "xtask-implement-credscan-fix-now",
        "multitask-implement-credscan-fix-now",
    ],
)
def test_b2b_known_false_positives_stay_blocked(text):
    assert names(text) == ["sk-key"]


def _gap_bodies() -> list[str]:
    uuid = "-".join(_rnd(_HEX, n) for n in (8, 4, 4, 4, 12))
    seg4 = "-".join(_rnd(_NO_S, 4) for _ in range(12))
    digit_seg = "-".join(_rnd(_NO_S, 18) + "7" for _ in range(5))
    return [uuid, seg4, digit_seg]


GAP_BODIES = _gap_bodies()


# Known gap, accepted by PMO (J-925-6): whole task/desk/disk/risk/mask followed by a body
# with no upper+digit mix and no 20-char alphanumeric run. Changing this needs PMO.
@pytest.mark.parametrize("body", GAP_BODIES)
@pytest.mark.parametrize("word", ["ta", "de", "di", "ri", "ma"])
def test_b2b_known_gap_accepted(word, body):
    assert credscan.scan_text(word + SK + body) == []
    assert credscan.scan_text("x " + word + SK + body) == []


@pytest.mark.parametrize("glue", ["中ta", "éta", "中ma"])
def test_b2b_non_ascii_letter_before_word_still_blocks(glue):
    assert names(glue + SK + GAP_BODIES[0]) == ["sk-key"]


# uuid and seg4 bodies are already covered by the B2 matrix; keep only the digit_seg body here.
@pytest.mark.parametrize("glue", ["tokenx", "Bearer", ""])
def test_b2b_gap_bodies_block_elsewhere(glue):
    assert names(glue + SK + GAP_BODIES[2]) == ["sk-key"]


def test_b2b_signal_beyond_256_window_is_not_seen():
    assert credscan.scan_text("ta" + SK + "ab-" * 100 + "Ab1Cd2Ef3Gh4") == []


def test_b2b_signal_inside_window_blocks():
    assert names("ta" + SK + "ab-" * 20 + "Ab1Cd2Ef3Gh4") == ["sk-key"]


# --- C-925-B2c: fourth branch, Langfuse `sk-lf-` + UUID -------------------------

def _uuid(case: str = "lower") -> str:
    u = "-".join(_rnd(_HEX, n) for n in (8, 4, 4, 4, 12))
    return u.upper() if case == "upper" else u


_LF = SK + "lf-"
# The fourth branch alone; if the rule has no such branch, a never-matching stand-in (tests go red).
_TAIL = credscan._SK_KEY.rsplit("|sk-lf-", 1)
_FOURTH = re.compile("sk-lf-" + _TAIL[1][:-1] if len(_TAIL) == 2 else "(?!)")
_WORDS = ["task", "desk", "disk", "risk", "mask"]


@pytest.mark.parametrize("word", _WORDS)
def test_b2c_langfuse_key_after_each_word_blocks(word):
    assert names(word[:2] + SK + "lf-" + _uuid()) == ["sk-key"]


@pytest.mark.parametrize("word", _WORDS)
@pytest.mark.parametrize("case", ["upper", "mixed"])
def test_b2c_langfuse_upper_and_mixed_hex_block(word, case):
    u = _uuid("upper")
    if case == "mixed":
        u = "".join(c.lower() if i % 2 else c for i, c in enumerate(u))
    assert names(word[:2] + SK + "lf-" + u) == ["sk-key"]
    assert _FOURTH.search(SK + "lf-" + u)


@pytest.mark.parametrize("pre", ["xta", "Ta", "中ta", "tokenx", "", " ", "= ", '"'])
def test_b2c_langfuse_key_other_contexts_block(pre):
    assert names(pre + _LF + _uuid()) == ["sk-key"]


@pytest.mark.parametrize(
    "tail",
    [
        "-".join(_rnd(_HEX, n) for n in (8, 4, 4, 4, 11)),  # one hex short
        "-".join(_rnd(_HEX, n) for n in (8, 4, 4, 3, 13)),  # dash misplaced
        "-".join(_rnd(_HEX, n) for n in (7, 4, 4, 4, 12)),  # first group short
        "-".join(_rnd(_HEX, n) for n in (8, 4, 4, 4, 12))[:-1] + "g",  # non-hex
        "".join(_rnd(_HEX, 32)),  # no dashes
    ],
)
def test_b2c_fourth_branch_alone_rejects_malformed_uuid(tail):
    assert _FOURTH.search(_LF + tail) is None


def test_b2c_fourth_branch_has_no_end_boundary():
    # an extra char after the UUID still counts (deliberate: an end anchor would let a glued key leak)
    assert _FOURTH.search(_LF + _uuid() + "a")
    assert names("ta" + _LF + _uuid() + "a") == ["sk-key"]


@pytest.mark.parametrize("word", _WORDS)
def test_b2c_word_glued_uuid_without_lf_is_released(word):
    assert credscan.scan_text(word[:2] + SK + _uuid()) == []


@pytest.mark.parametrize("word", _WORDS)
def test_b2c_word_glued_uppercase_uuid_is_blocked_by_rule_a(word):
    # known behaviour (fail-closed): upper + digit satisfies (a)
    u = _uuid("upper")
    assert re.search("[A-F]", u) and re.search("[0-9]", u)
    assert names(word[:2] + SK + u) == ["sk-key"]


# --- C-925-B3 ---------------------------------------------------------------

def test_b3_rule_count_unchanged():
    assert len(credscan.PATTERNS) == 12
    assert [n for n, _ in credscan.PATTERNS].count("sk-key") == 1


# --- C-925-B9: old vs new over the repo's own test corpus --------------------

_TESTS = Path(__file__).resolve().parent.parent
_NEW = dict(credscan.PATTERNS)["sk-key"]
_WORD = re.compile(r"(?<![^\W_])(?:ta|de|di|ri|ma)\Z")


def _corpus() -> list[tuple[str, str]]:
    root = _TESTS.parent
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files", "tests"], capture_output=True, text=True, check=True
        ).stdout.split()
    except (OSError, subprocess.CalledProcessError):
        out = [str(p.relative_to(root)) for p in _TESTS.rglob("*") if p.is_file()]
    docs: list[tuple[str, str]] = []
    for rel in out:
        data = (root / rel).read_bytes()
        if b"\0" in data:
            continue
        docs.append((rel, data.decode("utf-8", errors="replace")))
    docs.append(("<samples>", "\n".join(FALSE_POSITIVES + [w + SK + b for w in ("ta", "ma") for b in GAP_BODIES])))
    return docs


def _dropped(docs, new_rx):
    """Fragments the old rule blocks and `new_rx` lets through, split into allowed class / outside."""
    allowed: Counter[str] = Counter()
    outside: list[str] = []
    for rel, text in docs:
        for m in _OLD.finditer(text):
            if new_rx.match(text, m.start()):
                continue
            body = m.group(0)[3:]
            word = _WORD.search(text, max(0, m.start() - 2), m.start())
            no_signal = not (re.search("[A-Z]", body) and re.search("[0-9]", body)) and not re.search("[A-Za-z0-9]{20}", body)
            if word and no_signal:
                allowed[f"{rel} :: {word.group(0)}sk-<no upper+digit, no 20-run>"] += 1
            else:
                outside.append(f"{rel} @{m.start()}")
    return allowed, outside


def test_b9_old_blocks_new_passes_only_in_the_allowed_class(capsys):
    allowed, outside = _dropped(_corpus(), _NEW)
    with capsys.disabled():
        print("\n[B9] old-blocks/new-passes (count, file :: class); all are whole ta/de/di/ri/ma + sk- with no signal:")
        for k, v in sorted(allowed.items()):
            print(f"[B9]   {v:3d}  {k}")
        print(f"[B9] total {sum(allowed.values())}, outside the allowed class: {len(outside)}")
    assert outside == []


def test_b9_comparison_catches_a_wider_release():
    """A rule that also frees `Bearer`/`Ta` glue lands outside the class, so B9 would go red."""
    wide = re.compile(rf"(?<![A-Za-z0-9]){SK}[A-Za-z0-9_-]{{20,}}|(?<=[A-Za-z0-9]){SK}(?=x)x")
    docs = [("<wide>", "Bearer" + FAKES["base62"] + "\nTa" + FAKES["hex32"])]
    allowed, outside = _dropped(docs, wide)
    assert len(outside) == 2 and not allowed


# --- C-925-B10: pathological single-line inputs --------------------------------

BIG = 100_000
PATHOLOGICAL = [
    ("task-x20000", "task-" * 20000, 0),
    ("desk-x20000", "desk-" * 20000, 0),
    ("mask-x20000", "mask-" * 20000, 0),
    ("sk-x33334", SK * 33334, 1),
    ("sk-a99997", SK + "a" * 99997, 1),
    ("sk-a-x49999", SK + "a-" * 49999, 1),
    ("ask-Ab1 repeat", ("a" + SK + "Ab1") * (BIG // 7), 1),
    ("tsk-x25000", ("t" + SK) * 25000, 1),
    ("sk-lf-x20000", (SK + "lf-") * 20000, 1),  # one token run; no full UUID, so branch 4 adds nothing
]


@pytest.mark.parametrize("label,text,hits", PATHOLOGICAL, ids=[p[0] for p in PATHOLOGICAL])
def test_b10_pathological_inputs_are_fast(label, text, hits):
    t0 = time.perf_counter()
    found = credscan.scan_text(text)
    elapsed = time.perf_counter() - t0
    assert len(found) == hits
    assert elapsed < 2.0, f"{label}: {elapsed:.2f}s"


def test_b10_one_megabyte_line_is_linear_and_slow_but_finite(capsys):
    """Measurement note only, no 2 s gate (design B10): about 5-6 s per 1 MB of `task-` on the
    author's copy, linear in the length (100 KB ~0.6 s). The 2 s gate above stays at 100 KB."""
    text = "task-" * 200_000
    t0 = time.perf_counter()
    found = credscan.scan_text(text)
    elapsed = time.perf_counter() - t0
    with capsys.disabled():
        print(f"\n[B10] 1 MB task- line: {elapsed:.2f}s (note: linear, not gated)")
    assert found == []
