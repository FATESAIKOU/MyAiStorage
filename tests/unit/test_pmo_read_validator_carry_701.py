import _guard

# #803 / #701 C-R19: the PMO receive round must carry the read validator
# (`read-<identity>.json`) with the cursor into its private work directory and
# take it back, and a failed write-back of that cache must never fail the round.
# Fake transport and the real read pipeline only: no network, no real GitHub,
# no credentials (the token is a fake string).
#
# Contract map (design docs/design-notes/701-github-api-usage.md §8.5.4, §8.5.8 R19):
#   C-R19a  a round that carries only the cursor reads unconditionally every tick
#   C-R19b  the validator travels with the cursor: a quiet channel reaches 304
#   C-R19c  the validator is a cache: a write-back failure still commits the round
#           and only costs one more 200

import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from _angareion_fakes import StaticResolver, entity
from angareion.backend import Target
from angareion.client import Angareion
from angareion.github import GitHubIssuesBackend, HttpResponse
from angareion.messages import Message, message_to_dict, serialize_message
from angareion.state import CursorStore, FileETagCache, read_validator_file_path
from pmo.receive_queue import ReceiveQueue
from pmo.receive_round import receive_remote_batch

IDENTITY = 'demo-pm-t1'
CHANNEL = entity(channel='general', issue=10)


@pytest.fixture(autouse=True)
def _from_start(monkeypatch):
    # Fixed 2026-01 fixture dates; the default 72-hour first-read window is
    # anchored to the wall clock and would filter them out (as in #661 tests).
    monkeypatch.setenv('ANGAREION_FIRST_READ_WINDOW_HOURS', '0')


class QuietGitHub:
    """One `.../issues/10/comments` endpoint: same content -> same ETag -> 304."""

    def __init__(self, comments):
        self.comments = list(comments)  # each: id/body/created_at/updated_at
        self.statuses = []
        self.urls = []

    def request(self, method, url, headers=None, body=None, timeout=None):
        self.urls.append(url)
        payload = json.dumps(self._visible(url)).encode('utf-8')
        etag = 'W/"' + hashlib.sha1(payload).hexdigest()[:12] + '"'
        if (headers or {}).get('If-None-Match') == etag:
            self.statuses.append(304)
            return HttpResponse(304, {'etag': etag}, b'')
        self.statuses.append(200)
        return HttpResponse(200, {'etag': etag}, payload)

    def _visible(self, url):
        since = parse_qs(urlsplit(url).query).get('since', [None])[0]
        if since is None:
            return self.comments
        return [item for item in self.comments if item['updated_at'] > since]


def _comment(comment_id, *, created_at='2026-01-01T00:00:00Z', to=IDENTITY, content=None):
    message = Message(from_='demo-impl-t1-1', to=to, channel='general',
                      content=content or f'message {comment_id}',
                      id=f'01J{comment_id:023d}', at='2026-01-01T00:00:00+00:00')
    return {'id': comment_id, 'body': serialize_message(message),
            'created_at': created_at, 'updated_at': created_at}


class RealReadPort:
    """`read_snapshot` over the real read pipeline, using the state dir the round hands it.

    It is the same shape as `pmo.adapters.Angareion.read_snapshot` (`angareion read
    --json` with `ANGAREION_STATE_DIR` set to that directory), minus the subprocess:
    the real `GitHubIssuesBackend` and `Angareion` read and commit against that
    directory, over a fake transport.
    """

    def __init__(self, transport, *, generation='gen-1'):
        self.transport = transport
        self.generation = generation
        self.validator_present = []  # did the work directory hold read-<id>.json at entry?

    def read_snapshot(self, directory):
        state = Path(directory)
        self.validator_present.append(read_validator_file_path(state, IDENTITY).is_file())
        resolver = StaticResolver([CHANNEL])
        cache = FileETagCache(path=read_validator_file_path(state, IDENTITY))
        backend = GitHubIssuesBackend(resolver, token='fake_token', transport=self.transport,
                                      read_validators=cache, read_generation=self.generation)
        app = Angareion(backend, CursorStore(state, IDENTITY), resolver, IDENTITY,
                        read_validators=cache)
        batch = app.read(Target(recipient=IDENTITY))
        batch.commit()
        return [message_to_dict(message) for message in batch.messages]


def _queue(tmp_path):
    queue = ReceiveQueue(tmp_path / 'queue.db', IDENTITY)
    queue.initialize_cursor(None)
    return queue


def test_r19a_a_round_that_carries_only_the_cursor_never_reaches_304(tmp_path, monkeypatch):
    """The shape before C-R19: the cursor is copied, the validator is thrown away."""
    transport = QuietGitHub([_comment(100)])
    port = RealReadPort(transport)
    queue = _queue(tmp_path)
    # Emulate "only the cursor is carried": nothing is read back or saved.
    monkeypatch.setattr(queue, 'read_validator', lambda: None)
    monkeypatch.setattr(queue, 'save_read_validator', lambda value: None)

    for tick in range(4):
        expected = 1 if tick == 0 else 0  # the first to-me read delivers comment 100
        assert receive_remote_batch(queue, port, IDENTITY, f'tick{tick}', work_parent=tmp_path) == expected
        assert len(transport.urls) == tick + 1  # one channel, one GET per read

    assert transport.statuses == [200, 200, 200, 200]
    assert port.validator_present == [False, False, False, False]
    queue.close()


def test_r19b_the_read_validator_travels_with_the_cursor_and_reaches_304(tmp_path):
    transport = QuietGitHub([_comment(100)])
    port = RealReadPort(transport)
    queue = _queue(tmp_path)

    delivered = [receive_remote_batch(queue, port, IDENTITY, f'tick{tick}', work_parent=tmp_path)
                 for tick in range(4)]

    assert delivered == [1, 0, 0, 0]
    # tick 1: first read, unconditional, seeds nothing; tick 2: seeds; tick 3: 304.
    assert transport.statuses == [200, 200, 304, 304]
    # The work directory gets the validator only once the round before it saved one.
    assert port.validator_present == [False, False, True, True]
    stored = queue.read_validator()
    assert stored is not None and 'targets' in json.loads(stored)
    assert not list(tmp_path.glob('receive-' + IDENTITY + '-*'))
    queue.close()


def test_r19c_a_validator_writeback_failure_commits_the_round_and_costs_one_more_200(tmp_path):
    transport = QuietGitHub([_comment(100)])
    port = RealReadPort(transport)
    queue = _queue(tmp_path)
    logs = []

    assert receive_remote_batch(queue, port, IDENTITY, 'tick1', work_parent=tmp_path, log=logs.append) == 1
    # A new message arrives: tick 2 delivers it and seeds the validator...
    transport.comments.append(_comment(101, created_at='2026-01-01T00:01:00Z'))
    real_save = queue.save_read_validator
    calls = []

    def fail_save(value):
        calls.append(value)
        raise OSError('injected validator write failure')

    queue.save_read_validator = fail_save
    # ...but storing the validator fails. The round must still succeed.
    assert receive_remote_batch(queue, port, IDENTITY, 'tick2', work_parent=tmp_path, log=logs.append) == 1
    assert len(calls) == 1 and queue.read_validator() is None
    assert queue.db.execute('SELECT count(*) FROM messages').fetchone() == (2,)
    assert any('[warn]' in line and '寫回失敗' in line for line in logs)
    queue.save_read_validator = real_save

    # Without the validator the next quiet read is one more 200; after that 304.
    assert receive_remote_batch(queue, port, IDENTITY, 'tick3', work_parent=tmp_path, log=logs.append) == 0
    assert receive_remote_batch(queue, port, IDENTITY, 'tick4', work_parent=tmp_path, log=logs.append) == 0

    assert transport.statuses == [200, 200, 200, 304]
    assert queue.read_validator() is not None
    queue.close()
