import _guard

# Shared data only: each implementation validates these independently.
MESSAGE = {
    'id': '01ARZ3NDEKTSV4RRFFQ69G5FAV', 'at': '2026-01-01T00:00:00+00:00',
    'from': 'demo-impl-t1-1', 'to': 'demo-pm-t1', 'channel': 'team-demo',
    'urgency': 5, 'content': 'hello', 'attachments': [], 'mentions': [],
    'in_reply_to': None, 'datatype': 'message',
}
ENVELOPE = {'version': 1, 'message': MESSAGE, 'received_at': None}
