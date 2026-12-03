#!/usr/bin/env python3
"""Offline subprocess wrapper around the actual Angareion CLI for #661 tests.

The fixture JSON is supplied in FAKE_ANGAREION_DATA inside pytest's temporary
HOME; each invocation reconstructs the same fake backend and uses the child's
ANGAREION_STATE_DIR for the real CursorStore.
"""
import json
import os
import sys
from pathlib import Path

from angareion.backend import Entity, RetiredPage
from angareion.cli import main
from angareion.fake_backend import FakeBackend
from angareion.messages import Message
from angareion.registry import FakeRegistryClient


class Store:
    def __init__(self, names, retired):
        self.values = {name: Entity(channel=name, backend='fake', repo='owner/repo', issue=i + 1,
                                    retired=tuple(RetiredPage(**page) for page in retired.get(name, [])))
                       for i, name in enumerate(names)}

    def entity_for(self, channel):
        return self.values[channel]

    def entities(self):
        return list(self.values.values())

    def ensure_fresh(self):
        pass


fixture = json.loads(Path(os.environ['FAKE_ANGAREION_DATA']).read_text())
store = Store(fixture['channels'], fixture.get('retired', {}))
backend = FakeBackend(store, clock=lambda: fixture['now'])
for entity in store.entities():
    backend.add_entity(entity.channel, number=entity.issue)
    for page in entity.retired:
        backend.add_entity(entity.channel, number=page.issue)
for item in fixture['messages']:
    entity = store.entity_for(item['channel'])
    message = Message(from_=item['from'], to=item.get('to'), channel=item['channel'],
                      content=item['content'], id=item['id'], at=item['at'])
    backend.deliver(entity, message, comment_id=item['number'], created_at=item['received_at'], page=item.get('page'))
sys.exit(main(sys.argv[1:], backend=backend, store=store, registry=FakeRegistryClient()))
