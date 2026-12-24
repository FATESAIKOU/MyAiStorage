import _guard

import hashlib
import json

from agora import cache, cli, fingerprint, header, lease, publish, store
from agora.agents import claude
from agora.agents.base import reading, reading_of
from test_fingerprint_683 import env, _make_header, _run, _stage_session
from test_lease_publish_695 import world, machine, _publish, _remote_session

SID = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
LINK = {'type': 'pr-link', 'url': 'https://example.test/pull/1'}
HDR = _make_header(agent='claude')


def msg(role, text):
    if role == 'assistant' and isinstance(text, str):
        text = [{'type': 'text', 'text': text}]
    return {'type': role, 'message': {'role': role, 'content': text}}


def export(tmp_path, objects):
    path = tmp_path / 'session.jsonl'
    path.write_text(''.join(json.dumps(o) + '\n' for o in objects), encoding='utf-8')
    return claude._exported(SID, path, tmp_path / 'sidecar', label=path.name)[0]


def body(tmp_path, objects):
    e = export(tmp_path, objects)
    return reading_of(claude.ADAPTER, e)


def fp(text):
    return fingerprint.content_fingerprint(HDR, text)


def test_c1_pr_link_preserves_stream_body_hash_and_raw(tmp_path):
    prefix = [msg('user', 'hello'), msg('assistant', 'world')]
    before = export(tmp_path, prefix)
    after = export(tmp_path, prefix + [LINK])
    assert reading_of(claude.ADAPTER, before) == reading_of(claude.ADAPTER, after)
    assert fp(reading_of(claude.ADAPTER, before)) == fp(reading_of(claude.ADAPTER, after))
    assert b'pr-link' in after.raw and before.raw != after.raw


def test_c2_real_messages_change_hash_and_link_keeps_merge(tmp_path):
    prefix = [msg('user', 'first')]
    base = body(tmp_path, prefix)
    for role in ('user', 'assistant'):
        changed = body(tmp_path, prefix + [msg(role, 'second')])
        assert changed != base and fp(changed) != fp(base)
    assert body(tmp_path, prefix + [LINK, msg('user', 'second')]) == body(tmp_path, prefix + [msg('user', 'second')])


def test_c3_literal_skip_is_real_content(tmp_path):
    base = body(tmp_path, [msg('user', 'hello')])
    for role, text in [('user', '[skip pr-link]'), ('user', 'a\n[skip pr-link]\nb'), ('assistant', '[skip pr-link]')]:
        result = body(tmp_path, [msg('user', 'hello'), msg(role, text)])
        assert text in result and fp(result) != fp(base)


def test_c4_existing_bytes_and_reexport_migration(tmp_path, monkeypatch):
    objs = [msg('user', 'one'), LINK, msg('user', 'two'), LINK, msg('assistant', 'three')]
    with monkeypatch.context() as m:
        m.setattr(claude, '_SILENT_TYPES', claude._SILENT_TYPES - {'pr-link'})
        m.setattr(claude, '_speaks', lambda o: True)   # #948: the old rule skipped every unknown line
        old = body(tmp_path, objs)
    old_crlf = old.replace('\n', '\r\n')
    paths = store.Paths.from_env()
    ulid = HDR['id'].split(':')[1]
    path = paths.mirror / ulid / 'session.md'
    path.parent.mkdir(parents=True)
    original = header.dump_document(HDR, old_crlf).encode()
    path.write_bytes(original)
    assert fingerprint.session_fingerprint(paths, ulid) == 'sha256:' + hashlib.sha256(old_crlf.encode()).hexdigest()
    assert path.read_bytes() == original
    new = body(tmp_path, objs)
    assert old.count('[skip pr-link]') == 2 and '[skip pr-link]' not in new
    assert all(t in new for t in ('one', 'two', 'three')) and fp(old) != fp(new)
    assert body(tmp_path, objs + [LINK]) == new


def test_c5_stream_and_nonstream_unknowns(tmp_path):
    objs = [msg('user', 'one'), LINK, msg('user', 'two'), {'type': 'mystery', 'message': {'role': 'user', 'content': 'x'}},
            msg('assistant', [{'type': 'text', 'text': 'answer'}, {'type': 'strange'}])]
    e = export(tmp_path, objs)
    result = reading_of(claude.ADAPTER, e)
    assert result == reading(claude.ADAPTER, e.raw)
    assert '[skip mystery]' in result and '[skip strange]' in result
    assert fp(result) != fp(body(tmp_path, objs[:3] + [msg('assistant', 'answer')]))


def test_c6_reexport_before_preparing_fingerprint(tmp_path, monkeypatch):
    objs = [msg('user', 'hello'), LINK]
    with monkeypatch.context() as m:
        m.setattr(claude, '_SILENT_TYPES', claude._SILENT_TYPES - {'pr-link'})
        m.setattr(claude, '_speaks', lambda o: True)   # #948: the old rule skipped every unknown line
        old = body(tmp_path, objs)
    prepared = body(tmp_path, objs)
    closed = body(tmp_path, objs + [LINK])
    assert fp(old) != fp(prepared) and fp(prepared) == fp(closed)


def test_c7_show_search_and_direct_preserve_crlf(env, capsys):
    text = '## user\r\nhello\rworld\r\n'
    sid = _stage_session(body=text, agent='claude')
    expected = 'sha256:' + hashlib.sha256(text.encode()).hexdigest()
    code, out, _ = _run(capsys, 'show', 'session', sid, '--fingerprint', '--local-only')
    assert code == 0 and out.strip() == expected == fp(text)
    code, out, _ = _run(capsys, 'search', 'session', '--json', '--fingerprint', '--no-sync')
    assert code == 0 and json.loads(out)[0]['content_fingerprint'] == expected
    assert fingerprint.content_fingerprint(_make_header(agent='unknown'), text) is None
    assert fingerprint.content_fingerprint(_make_header(agent='claude', header_version=99), text) is None
    assert header.HEADER_VERSION == 2
    assert fingerprint.capabilities_payload()['schema_version'] == 1
    assert fingerprint.capabilities_payload()['capabilities']['version'] >= 12


def test_c8_tool_result_changes_raw_not_reading(tmp_path):
    def result(text):
        return msg('user', [{'type': 'tool_result', 'tool_use_id': 't', 'content': text}])
    a = export(tmp_path, [msg('user', 'hello'), result('first')])
    b = export(tmp_path, [msg('user', 'hello'), result('second')])
    assert a.raw != b.raw
    assert reading_of(claude.ADAPTER, a) == reading_of(claude.ADAPTER, b)
    assert fp(reading_of(claude.ADAPTER, a)) == fp(reading_of(claude.ADAPTER, b))


def test_c9_reexport_stale_base_rejected(world, tmp_path, monkeypatch):
    objs = [msg('user', 'hello'), LINK]
    with monkeypatch.context() as m:
        m.setattr(claude, '_SILENT_TYPES', claude._SILENT_TYPES - {'pr-link'})
        m.setattr(claude, '_speaks', lambda o: True)   # #948: the old rule skipped every unknown line
        old = body(tmp_path, objs)
    new = body(tmp_path, objs)
    a = machine(tmp_path, 'a', monkeypatch)
    ulid = header.new_ulid()
    hdr = _make_header(ulid=ulid, agent='claude')
    store.remember(a, store.stage(a, hdr, old, b'old'))
    assert _publish(a)[0] == []
    cache.pull(a, [ulid], {})
    lease.mark_seen(a, ulid)
    b = machine(tmp_path, 'b', monkeypatch)
    cache.pull(b, [ulid], {})
    store.remember(b, store.stage(b, hdr, new, b'new', update=True, kind='continue'))
    assert _publish(b)[0] == []
    remote = _remote_session(world, ulid)
    a = machine(tmp_path, 'a', monkeypatch)
    folder = store.stage(a, hdr, new + 'local change\n', b'new', update=True, kind='continue')
    assert store.update_base(folder) != hashlib.md5(remote).hexdigest()
    left, refused, _ = _publish(a)
    assert left == [ulid] and refused == {ulid: 'stale-base'}
    assert _remote_session(world, ulid) == remote
