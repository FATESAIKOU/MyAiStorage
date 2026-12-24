import _guard

import hashlib
import json

import pytest

from agora import cli, fingerprint, header, store
from agora.agents import claude
from agora.agents.base import reading, reading_of
from test_fingerprint_683 import _make_header

SID = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
HDR = _make_header(agent='claude')

# #918: the six bookkeeping types Claude writes that used to become `[skip X]`.
NEW_SILENT_918 = ('file-history-snapshot', 'file-history-delta', 'custom-title',
                  'agent-name', 'permission-mode', 'progress')
# The set as #779 left it, kept here because the rev table below is a closed list.
OLD_SILENT = frozenset({
    'attachment', 'queue-operation', 'atis-latch', 'last-prompt',
    'cost-state', 'mode', 'summary', 'meta', 'file-history', 'system', 'pr-link',
})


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


PREFIX = [msg('user', 'hello'), msg('assistant', 'world')]


# --- C-918-1 / C-918-2: the six new types are silent on both export paths -------

@pytest.mark.parametrize('otype', NEW_SILENT_918)
def test_c918_1_each_new_type_leaves_body_and_fingerprint_alone(otype, tmp_path):
    before = body(tmp_path, PREFIX)
    extra = [{'type': otype, 'sessionId': 's', 'uuid': 'n1', 'payload': {'k': 'v'}}]
    streamed = body(tmp_path, PREFIX + extra)
    nonstream = body_from_raw(tmp_path, PREFIX + extra)
    assert streamed == before and nonstream == before
    assert fp(streamed) == fp(before)


@pytest.mark.parametrize('otype', NEW_SILENT_918)
def test_c918_2_raw_keeps_the_silent_line(otype, tmp_path):
    before = export(tmp_path, PREFIX)
    after = export(tmp_path, PREFIX + [{'type': otype, 'sessionId': 's'}])
    assert otype.encode() in after.raw                 # the raw keeps the line
    assert otype.encode() not in before.raw
    assert before.raw != after.raw


# --- C-918-3: real turns still count; merging is unchanged ----------------------

def test_c918_3_real_messages_change_body_and_hash(tmp_path):
    base = body(tmp_path, PREFIX)
    for role in ('user', 'assistant'):
        changed = body(tmp_path, PREFIX + [msg(role, 'later')])
        assert changed != base and fp(changed) != fp(base)


def test_c918_3_tool_use_summary_line_survives(tmp_path):
    turns = claude.ADAPTER.turns(export(tmp_path, PREFIX + [msg('assistant', [
        {'type': 'tool_use', 'id': 't1', 'name': 'Bash', 'input': {'command': 'ls'}}])]).raw)
    assert any(line.startswith('[tool] Bash') for _role, lines in turns for line in lines)


def test_c918_3_silent_line_between_two_user_turns_merges_like_none(tmp_path):
    two_users = [msg('user', 'hello'), msg('user', 'again')]
    assert body(tmp_path, [msg('user', 'hello'), {'type': 'progress'},
                           msg('user', 'again')]) == body(tmp_path, two_users)


# --- C-918-4 / C-918-5: unknown stays loud, near misses are unknown ------------

def test_c918_4_unknown_type_is_still_skipped_and_changes_hash(tmp_path):
    base = body(tmp_path, PREFIX)
    # #948: a bare unknown line is silent now; the `[skip]` case needs a message.
    for objects in (PREFIX + [{'type': 'widget', 'message': {'role': 'user', 'content': 'x'}}],):
        streamed = body(tmp_path, objects)
        nonstream = body_from_raw(tmp_path, objects)
        assert '[skip widget]' in streamed and streamed == nonstream
        assert fp(streamed) != fp(base)


@pytest.mark.parametrize('otype', ['file-history-snapshots', 'progress2',
                                   'custom-titles', 'Progress'])
def test_c918_5_near_miss_names_are_unknown(otype, tmp_path):
    base = body(tmp_path, PREFIX)
    line = {'type': otype, 'message': {'role': 'user', 'content': 'x'}}   # #948: needs a message
    streamed = body(tmp_path, PREFIX + [line])
    assert f'[skip {otype}]' in streamed and streamed == body_from_raw(tmp_path, PREFIX + [line])
    assert fp(streamed) != fp(base)


# --- C-918-6 / C-918-7: user text that looks like a marker; the old name -------

@pytest.mark.parametrize('text', ['[skip progress]'] + [f'[skip {n}]' for n in NEW_SILENT_918])
def test_c918_6_literal_skip_text_is_real_content(text, tmp_path):
    base = body(tmp_path, [msg('user', 'hello')])
    result = body(tmp_path, [msg('user', 'hello'), msg('user', text)])
    assert text in result and fp(result) != fp(base)


def test_c918_7_old_file_history_name_is_still_silent(tmp_path):
    base = body(tmp_path, PREFIX)
    assert body(tmp_path, PREFIX + [{'type': 'file-history'}]) == base


# --- C-918-8: the two export paths agree on one messy raw ----------------------

def test_c918_8_stream_and_nonstream_agree(tmp_path):
    objects = ([msg('user', 'one')]
               + [{'type': n} for n in NEW_SILENT_918]
               + [msg('user', 'two'), {'type': 'widget'},
                  msg('assistant', [{'type': 'text', 'text': 'answer'},
                                    {'type': 'strange'}]),
                  {'type': 'progress'}])
    assert body(tmp_path, objects) == body_from_raw(tmp_path, objects)


# --- C-918-9: stored bytes do not move; a re-export moves once -----------------

def test_c918_9_stored_body_is_untouched_and_reexport_is_stable(tmp_path, monkeypatch):
    objs = [msg('user', 'one')] + [{'type': 'progress'}, {'type': 'custom-title'}] \
        + [msg('user', 'two'), msg('assistant', 'three')]
    with monkeypatch.context() as m:                     # the pre-#918 reader
        m.setattr(claude, '_SILENT_TYPES', OLD_SILENT)
        m.setattr(claude, '_speaks', lambda o: True)   # #948: the old rule skipped every unknown line
        old = body(tmp_path, objs)
    assert old.count('[skip progress]') == 1 and old.count('[skip custom-title]') == 1

    old_crlf = old.replace('\n', '\r\n')
    paths = store.Paths.from_env()
    ulid = HDR['id'].split(':')[1]
    path = paths.mirror / ulid / 'session.md'
    path.parent.mkdir(parents=True)
    original = header.dump_document(HDR, old_crlf).encode()
    path.write_bytes(original)
    assert fingerprint.session_fingerprint(paths, ulid) == \
        'sha256:' + hashlib.sha256(old_crlf.encode()).hexdigest()
    assert path.read_bytes() == original                 # no migration, no rewrite

    new = body(tmp_path, objs)
    assert '[skip progress]' not in new and '[skip custom-title]' not in new
    assert all(t in new for t in ('one', 'two', 'three')) and fp(old) != fp(new)
    assert body(tmp_path, objs) == new                   # a second export moves nothing


# --- C-918-10: `_asked_without_an_answer` on silent tails and unknown tails ----

def _asked(last_tail):
    answered = [msg('user', 'q1'), msg('assistant', 'a1')]
    unanswered = [msg('user', 'q1'), msg('assistant', 'a1'), msg('user', 'q2')]
    return (claude._asked_without_an_answer(answered + last_tail),
            claude._asked_without_an_answer(unanswered + last_tail))


def test_c918_10_silent_tail_is_not_the_user_speaking():
    assert _asked([{'type': n} for n in NEW_SILENT_918]) == (False, True)


def test_c918_10_unknown_tail_is_not_the_user_speaking_either():
    assert _asked([{'type': 'zzwidget'}]) == (False, True)


# --- C-918-11: the gate ---------------------------------------------------------

def test_c918_11_capabilities_carry_the_reading_rev(capsys):
    assert cli.main(['capabilities', '--json']) == 0
    data = json.loads(capsys.readouterr().out)
    caps = data['capabilities']
    assert caps['fingerprint_reading_rev'] == 3          # the field itself is pinned
    assert caps['version'] >= 20                          # the version number never is
    assert caps['fingerprint_stable'] is True
    assert data['schema_version'] == 1


# --- C-918-12: the shipped set and the rev it names ----------------------------

# rev 2 has shipped, so it may not be rewritten in place: a new type means a new
# rev 3 (and `fingerprint_reading_rev` must follow). Editing both this row and
# `_SILENT_TYPES` without a bump cannot be caught by a test - only by review.
READING_REV = {
    1: OLD_SILENT,
    2: OLD_SILENT | frozenset(NEW_SILENT_918),
    3: OLD_SILENT | frozenset(NEW_SILENT_918) | frozenset(('api-request', 'api-request-shape')),
}


def test_c918_12_the_silent_set_and_its_rev_agree(capsys):
    assert cli.main(['capabilities', '--json']) == 0
    caps = json.loads(capsys.readouterr().out)['capabilities']
    rev = caps['fingerprint_reading_rev']
    assert rev == max(READING_REV)
    assert claude._SILENT_TYPES == READING_REV[rev]
