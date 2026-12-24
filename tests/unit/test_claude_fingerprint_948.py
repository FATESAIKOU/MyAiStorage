import _guard

import hashlib
import json

import pytest

from agora import cli, fingerprint
from agora.agents import claude
from agora.agents.base import reading, reading_of
from test_claude_fingerprint_918 import READING_REV
from test_fingerprint_683 import _make_header

SID = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
HDR = _make_header(agent='claude')

# #948: the eight type names that used to become `[skip X]`. Only the first two are
# proven bookkeeping by the 2.1.296 write sites (design §1); the rest are not found there
# and stay "unknown with no message" for this rule, which is all C-948-1 needs.
EIGHT_948 = ('api-request', 'api-request-shape', 'api-request-blob', 'data-flow-records',
             'api-request-route', 'call-started', 'tools-used', 'derived-from')
# The two that are bookkeeping by evidence (§1) and so are silent even with a message.
SILENT_948 = ('api-request', 'api-request-shape')
# A type nobody has taught us about.
UNKNOWN = 'zzwidget'
PREFIX = [{'type': 'user', 'message': {'role': 'user', 'content': 'hello'}},
          {'type': 'assistant', 'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'world'}]}}]


def msg(role, text):
    if role == 'assistant' and isinstance(text, str):
        text = [{'type': 'text', 'text': text}]
    return {'type': role, 'message': {'role': role, 'content': text}}


def export(tmp_path, objects):
    path = tmp_path / 'session.jsonl'
    path.write_text(''.join(json.dumps(o) + '\n' for o in objects), encoding='utf-8')
    return claude._exported(SID, path, tmp_path / 'sidecar', label=path.name)[0]


def body(tmp_path, objects):
    """The reading version of the streaming export (the turns `_take_turn` carried)."""
    return reading_of(claude.ADAPTER, export(tmp_path, objects))


def body_from_raw(tmp_path, objects):
    """The same through `_turns`, the non-stream path."""
    return reading(claude.ADAPTER, export(tmp_path, objects).raw)


def fp(text):
    return fingerprint.content_fingerprint(HDR, text)


# --- C-948-1: a bookkeeping-looking line with no message changes nothing -------

@pytest.mark.parametrize('otype', EIGHT_948 + (UNKNOWN,))
def test_c948_1_unknown_line_without_a_message_leaves_body_and_hash_alone(otype, tmp_path):
    before = body(tmp_path, PREFIX)
    extra = [{'type': otype, 'sessionId': 's', 'uuid': 'n1', 'payload': {'k': 'v'}}]
    streamed = body(tmp_path, PREFIX + extra)
    nonstream = body_from_raw(tmp_path, PREFIX + extra)
    assert streamed == before and nonstream == before
    assert fp(streamed) == fp(before)
    assert otype.encode() in export(tmp_path, PREFIX + extra).raw      # raw keeps the line


# --- C-948-2: a line that carries a conversation message is still loud ---------

SPEAKING = {
    'role-user-string': {'role': 'user', 'content': 'words'},
    'role-assistant-blocks': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'words'}]},
    'string-message-no-role': 'words',
    'content-no-role': {'content': 'words'},
    'role-without-text': {'role': 'assistant', 'content': [{'type': 'thinking'}]},
}


# Everything in EIGHT_948 except the two silent names, plus the unknown name.
LOUD_WITH_MESSAGE = tuple(n for n in EIGHT_948 if n not in SILENT_948) + (UNKNOWN,)


@pytest.mark.parametrize('shape', list(SPEAKING))
@pytest.mark.parametrize('otype', LOUD_WITH_MESSAGE)
def test_c948_2_unknown_line_with_a_message_is_skipped_and_changes_hash(otype, shape, tmp_path):
    base = body(tmp_path, PREFIX)
    extra = [{'type': otype, 'message': SPEAKING[shape]}]
    streamed = body(tmp_path, PREFIX + extra)
    assert f'[skip {otype}]' in streamed and streamed == body_from_raw(tmp_path, PREFIX + extra)
    assert fp(streamed) != fp(base)
    later = body(tmp_path, PREFIX + extra + [msg('user', 'later')])
    assert fp(later) != fp(streamed)


# --- C-948-3: no usable message and no type means silent, and no exception -----

QUIET = [
    {'type': UNKNOWN},                                            # no message at all
    {'type': UNKNOWN, 'message': ''},                             # blank string
    {'type': UNKNOWN, 'message': '   '},
    {'type': UNKNOWN, 'message': 5},                              # neither str nor dict
    {'type': UNKNOWN, 'message': ['text']},
    {'type': UNKNOWN, 'message': {'role': 'system', 'content': ''}},   # no text, other role
    {'type': UNKNOWN, 'message': {'role': 'system'}},
    {'uuid': 'no-type-no-message'},                               # no type field at all
    {},
]


@pytest.mark.parametrize('line', QUIET, ids=[str(i) for i in range(len(QUIET))])
def test_c948_3_quiet_lines_are_silent_and_do_not_raise(line, tmp_path):
    before = body(tmp_path, PREFIX)
    streamed = body(tmp_path, PREFIX + [line])
    assert streamed == before and streamed == body_from_raw(tmp_path, PREFIX + [line])
    assert fp(streamed) == fp(before)


# --- C-948-4: the two bookkeeping names stay silent even with a message --------

@pytest.mark.parametrize('otype', SILENT_948)
def test_c948_4_known_bookkeeping_with_a_message_is_still_silent(otype, tmp_path):
    before = body(tmp_path, PREFIX)
    line = {'type': otype, 'message': {'role': 'user', 'content': 'hi'}}
    assert body(tmp_path, PREFIX + [line]) == before
    assert body_from_raw(tmp_path, PREFIX + [line]) == before


# --- C-948-5: real turns still show and still move the hash --------------------

def test_c948_5_real_turns_still_show_and_change_hash(tmp_path):
    base = body(tmp_path, PREFIX)
    tool = msg('assistant', [{'type': 'tool_use', 'id': 't1', 'name': 'Bash', 'input': {'command': 'ls'}}])
    turns = claude.ADAPTER.turns(export(tmp_path, PREFIX + [tool]).raw)
    assert any(line.startswith('[tool] Bash') for _role, lines in turns for line in lines)
    for extra in ([msg('user', 'later')], [msg('assistant', 'later')], [tool]):
        changed = body(tmp_path, PREFIX + extra)
        assert changed != base and fp(changed) != fp(base)


# --- C-948-6: one stderr line per export, names and counts only -----------------

def test_c948_6_export_warns_once_with_names_and_counts(tmp_path, capsys):
    secret = 'SENTINEL-948-PAYLOAD'
    objects = PREFIX + [{'type': UNKNOWN, 'payload': secret}, {'type': UNKNOWN, 'payload': secret},
                        {'type': 'bad name!', 'payload': secret}, {'type': 'a' * 65, 'payload': secret}]
    capsys.readouterr()
    export(tmp_path, objects)
    err = [line for line in capsys.readouterr().err.splitlines() if line]
    assert len(err) == 1 and err[0].startswith('[agora]')
    assert f'{UNKNOWN}×2' in err[0] and '?×2' in err[0]
    assert 'bad name' not in err[0] and 'a' * 65 not in err[0]
    assert secret not in err[0]


def test_c948_6_no_unknown_line_means_no_warning(tmp_path, capsys):
    capsys.readouterr()
    export(tmp_path, PREFIX + [{'type': 'progress'}, {'type': 'api-request'},
                               {'type': UNKNOWN, 'message': {'role': 'user', 'content': 'x'}}])
    assert capsys.readouterr().err == ''
    export(tmp_path, PREFIX + [{'type': 'progress'}])
    assert capsys.readouterr().err == ''


def test_c948_6_turns_alone_never_warns(tmp_path, capsys):
    raw = export(tmp_path, PREFIX + [{'type': UNKNOWN}]).raw
    capsys.readouterr()
    claude.ADAPTER.turns(raw)
    assert capsys.readouterr().err == ''


# --- C-948-7: the rev and the table agree on the set -----------------------------

def test_c948_7_reading_rev_is_3_and_the_table_matches(capsys):
    assert cli.main(['capabilities', '--json']) == 0
    caps = json.loads(capsys.readouterr().out)['capabilities']
    assert caps['fingerprint_reading_rev'] == 3
    assert READING_REV[3] == claude._SILENT_TYPES
    assert set(SILENT_948) <= claude._SILENT_TYPES


# --- C-948-8: both export paths and `_asked_without_an_answer` agree -------------

EXTRAS = ([{'type': n} for n in EIGHT_948] + [{'type': UNKNOWN}]
          + [{'type': UNKNOWN, 'message': SPEAKING[s]} for s in SPEAKING]
          + [{'type': UNKNOWN, 'message': line['message']} for line in QUIET if 'message' in line]
          + [line for line in QUIET])


@pytest.mark.parametrize('extra', EXTRAS, ids=[str(i) for i in range(len(EXTRAS))])
def test_c948_8_stream_and_nonstream_agree(extra, tmp_path):
    assert body(tmp_path, PREFIX + [extra]) == body_from_raw(tmp_path, PREFIX + [extra])


def _asked_pair(extra):
    answered = [msg('user', 'q1'), msg('assistant', 'a1')]
    unanswered = answered + [msg('user', 'q2')]
    return (claude._asked_without_an_answer(answered + extra),
            claude._asked_without_an_answer(unanswered + extra))


@pytest.mark.parametrize('extra', EXTRAS, ids=[str(i) for i in range(len(EXTRAS))])
def test_c948_8_asked_without_an_answer_matches_the_no_unknown_case(extra):
    assert _asked_pair([extra]) == _asked_pair([])
