import _guard

# Shared data only: each implementation validates these independently (D-16/C-2;
# docs/design-notes/661-pmo-local-inbox.md §1 C-2: "兩份實作以 tests/unit/_spool_vectors.py
# 的純資料向量驗協定，兩側測試各自載入並呼叫各自實作").  No helpers live here: the two
# sides must share data, never code.
#
# Frozen format: docs/design-notes/653-local-delivery.md §2 ("信件").  `read_envelope` is
# what both sides implement; the tables below are fed to `aicomm.protocol.read_envelope`
# and `pmo._spool_protocol.read_envelope` alike.
#
# Entry shape: ``{'name': str, 'expect': str, 'note': str, 'envelope': object}``
#   expect == 'accept'       both sides accept it and return envelope['message']
#   expect == 'reject'       both sides raise ValueError
#   expect == 'pmo-rejects'  intentional divergence: pmo raises ValueError, aicomm accepts
#
# The three 'pmo-rejects' rules, all deliberately pmo-only (see docs/design-notes/
# 661-pmo-local-inbox.md §1 C-2 and the architect gate REPORT-661-arch-gate.md §①):
#   * `at` must parse as an ISO 8601 instant with zero UTC offset
#     (pmo `_spool_protocol.py:194-199`; design 653 §2 "UTC ISO 8601 ... `+00:00`").
#   * the envelope is exactly {version, message, received_at}, and received_at is null
#     (pmo `_spool_protocol.py:237-238`; design 653 §2 says the envelope is exactly that
#     object and "`received_at` 本機固定 null").
#   * the message is exactly MESSAGE_KEYS (pmo `_spool_protocol.py:242-243`; design 653 §2
#     "`message` 精確包含 ...").
# aicomm is the sender and reads only files it wrote itself, so it validates the values it
# must produce rather than a foreign writer's file (aicomm `protocol.py:191-193` checks
# only "non-empty string" for `at`; `read_envelope` at `protocol.py:226-238` has no key-set
# or received_at check).  There is no divergence in the other direction: aicomm never
# refuses an envelope pmo accepts.

MESSAGE = {
    'id': '01ARZ3NDEKTSV4RRFFQ69G5FAV', 'at': '2026-01-01T00:00:00+00:00',
    'from': 'demo-impl-t1-1', 'to': 'demo-pm-t1', 'channel': 'team-demo',
    'urgency': 5, 'content': 'hello', 'attachments': [], 'mentions': [],
    'in_reply_to': None, 'datatype': 'message',
}
ENVELOPE = {'version': 1, 'message': MESSAGE, 'received_at': None}

#: message at the content limit (`len(content) + FRONT_MATTER_MARGIN == MAX_MESSAGE_LENGTH`).
CONTENT_AT_LIMIT = 'x' * (65536 - 2048)

VECTORS = (
    # --- both sides accept ------------------------------------------------------------
    {
        'name': 'canonical',
        'expect': 'accept',
        'note': '最小合法信封：11 個 message 鍵齊全、envelope 三鍵齊全（design 653 §2）',
        'envelope': ENVELOPE,
    },
    {
        'name': 'at-microseconds',
        'expect': 'accept',
        'note': 'design 653 §2 的實際形狀：六位微秒、+00:00',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'at': '2026-12-01T10:00:00.500000+00:00'}},
    },
    {
        'name': 'at-zulu',
        'expect': 'accept',
        'note': '兩側都把 Z 當 UTC 偏移 0（pmo 在解析前把 Z 換成 +00:00）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'at': '2026-01-01T00:00:00Z'}},
    },
    {
        'name': 'urgency-lowest',
        'expect': 'accept',
        'note': 'urgency 下限 0（validate_message：0 <= urgency <= 9）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'urgency': 0}},
    },
    {
        'name': 'urgency-highest',
        'expect': 'accept',
        'note': 'urgency 上限 9',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'urgency': 9}},
    },
    {
        'name': 'in-reply-to-ulid',
        'expect': 'accept',
        'note': 'in_reply_to 是合法 ULID',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'in_reply_to': '01ARZ3NDEKTSV4RRFFQ69G5FAW'}},
    },
    {
        'name': 'content-empty',
        'expect': 'accept',
        'note': '空內文是字串，兩側都收',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'content': ''}},
    },
    {
        'name': 'content-at-limit',
        'expect': 'accept',
        'note': 'len(content)+FRONT_MATTER_MARGIN == MAX_MESSAGE_LENGTH，剛好不超限',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'content': CONTENT_AT_LIMIT}},
    },
    {
        'name': 'channel-underscore-digit',
        'expect': 'accept',
        'note': 'channel 允許英數、底線、減號',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'channel': 'team-demo_1'}},
    },
    {
        'name': 'address-single-pm',
        'expect': 'accept',
        'note': 'pm 不帶序號、team 只有一個字元',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'from': 'a-pm-t'}},
    },
    {
        'name': 'address-seq-99',
        'expect': 'accept',
        'note': '非單一角色可帶 1-99 的序號',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'from': 'demo-arch-t1-99'}},
    },
    {
        'name': 'attachments-ref-and-inline',
        'expect': 'accept',
        'note': 'ticket 用 ref、另一個 attachment 用 inline',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'attachments': [
            {'name': 'ticket', 'ref': '#677'},
            {'name': 'note', 'inline': 'payload'},
        ]}},
    },
    {
        'name': 'attachment-ref-wins-over-inline',
        'expect': 'accept',
        'note': '同時有 ref 與 inline 時兩側都走 ref 分支，不拒絕',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'attachments': [
            {'name': 'x', 'ref': 'y', 'inline': 'z'},
        ]}},
    },

    # --- both sides reject: envelope shape --------------------------------------------
    {
        'name': 'envelope-not-object',
        'expect': 'reject',
        'note': '信封不是物件',
        'envelope': [ENVELOPE],
    },
    {
        'name': 'version-2',
        'expect': 'reject',
        'note': 'envelope version 錯',
        'envelope': {**ENVELOPE, 'version': 2},
    },
    {
        'name': 'version-bool',
        'expect': 'reject',
        'note': 'bool 是 int 的子類，兩側都特別排除',
        'envelope': {**ENVELOPE, 'version': True},
    },
    {
        'name': 'version-string',
        'expect': 'reject',
        'note': 'version 型別錯（字串）',
        'envelope': {**ENVELOPE, 'version': '1'},
    },
    {
        'name': 'version-missing',
        'expect': 'reject',
        'note': '缺 version',
        'envelope': {'message': MESSAGE, 'received_at': None},
    },
    {
        'name': 'message-null',
        'expect': 'reject',
        'note': 'message 不是物件',
        'envelope': {**ENVELOPE, 'message': None},
    },
    {
        'name': 'message-list',
        'expect': 'reject',
        'note': 'message 不是物件（陣列）',
        'envelope': {**ENVELOPE, 'message': [MESSAGE]},
    },
    {
        'name': 'message-missing-id',
        'expect': 'reject',
        'note': 'message 缺必填鍵（id）',
        'envelope': {**ENVELOPE, 'message': {k: v for k, v in MESSAGE.items() if k != 'id'}},
    },
    {
        'name': 'message-missing-datatype',
        'expect': 'reject',
        'note': 'message 缺必填鍵（datatype）',
        'envelope': {**ENVELOPE, 'message': {k: v for k, v in MESSAGE.items() if k != 'datatype'}},
    },
    {
        'name': 'message-missing-in-reply-to',
        'expect': 'reject',
        'note': 'message 缺必填鍵（in_reply_to）',
        'envelope': {**ENVELOPE, 'message': {
            k: v for k, v in MESSAGE.items() if k != 'in_reply_to'}},
    },

    # --- both sides reject: address grammar ------------------------------------------
    {
        'name': 'from-not-address',
        'expect': 'reject',
        'note': 'from 有非法字元（斜線）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'from': 'bad/name'}},
    },
    {
        'name': 'from-uppercase',
        'expect': 'reject',
        'note': '地址只收小寫',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'from': 'Demo-pm-t1'}},
    },
    {
        'name': 'from-pm-with-sequence',
        'expect': 'reject',
        'note': 'pm／secretary 不可帶序號',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'from': 'demo-pm-t1-1'}},
    },
    {
        'name': 'from-sequence-zero',
        'expect': 'reject',
        'note': '序號從 1 起',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'from': 'demo-impl-t1-0'}},
    },
    {
        'name': 'from-sequence-three-digits',
        'expect': 'reject',
        'note': '序號最多兩位數',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'from': 'demo-impl-t1-100'}},
    },
    {
        'name': 'from-no-role',
        'expect': 'reject',
        'note': '沒有任何角色段',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'from': 'demo-team-t1'}},
    },
    {
        'name': 'from-team-too-long',
        'expect': 'reject',
        'note': 'team 段超過 8 字元',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'from': 'demo-impl-toolongteam'}},
    },
    {
        'name': 'from-trailing-dash',
        'expect': 'reject',
        'note': '地址以減號結尾',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'from': 'demo-impl-t1-'}},
    },
    {
        'name': 'to-not-address',
        'expect': 'reject',
        'note': 'to 有非法字元（斜線）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'to': 'bad/name'}},
    },
    {
        'name': 'to-empty',
        'expect': 'reject',
        'note': 'to 是空字串',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'to': ''}},
    },

    # --- both sides reject: channel ---------------------------------------------------
    {
        'name': 'channel-slash',
        'expect': 'reject',
        'note': 'channel 有非法字元（斜線）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'channel': 'bad/channel'}},
    },
    {
        'name': 'channel-empty',
        'expect': 'reject',
        'note': 'channel 是空字串',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'channel': ''}},
    },
    {
        'name': 'channel-space',
        'expect': 'reject',
        'note': 'channel 有空白',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'channel': 'a b'}},
    },
    {
        'name': 'channel-null',
        'expect': 'reject',
        'note': 'channel 型別錯（null）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'channel': None}},
    },

    # --- both sides reject: urgency / content ----------------------------------------
    {
        'name': 'urgency-bool',
        'expect': 'reject',
        'note': 'urgency 型別錯（bool 不算 int）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'urgency': True}},
    },
    {
        'name': 'urgency-negative',
        'expect': 'reject',
        'note': 'urgency 低於 0',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'urgency': -1}},
    },
    {
        'name': 'urgency-ten',
        'expect': 'reject',
        'note': 'urgency 高於 9',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'urgency': 10}},
    },
    {
        'name': 'urgency-string',
        'expect': 'reject',
        'note': 'urgency 型別錯（字串）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'urgency': '5'}},
    },
    {
        'name': 'urgency-float',
        'expect': 'reject',
        'note': 'urgency 型別錯（浮點數）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'urgency': 5.0}},
    },
    {
        'name': 'content-null',
        'expect': 'reject',
        'note': '內文型別錯（null）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'content': None}},
    },
    {
        'name': 'content-number',
        'expect': 'reject',
        'note': '內文型別錯（數字）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'content': 1}},
    },
    {
        'name': 'content-over-limit',
        'expect': 'reject',
        'note': 'len(content)+FRONT_MATTER_MARGIN 超過 MAX_MESSAGE_LENGTH 一個字元',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'content': CONTENT_AT_LIMIT + 'x'}},
    },

    # --- both sides reject: ULIDs ----------------------------------------------------
    {
        'name': 'id-not-ulid',
        'expect': 'reject',
        'note': 'id 格式錯（太短）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'id': 'bad'}},
    },
    {
        'name': 'id-lowercase',
        'expect': 'reject',
        'note': 'ULID 只用大寫 Crockford base32',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'id': '01arz3ndektsv4rrffq69g5fav'}},
    },
    {
        'name': 'id-ambiguous-letter',
        'expect': 'reject',
        'note': 'ULID 不含 I／L／O／U',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'id': '01ARZ3NDEKTSV4RRFFQ69G5FAI'}},
    },
    {
        'name': 'in-reply-to-not-ulid',
        'expect': 'reject',
        'note': 'in_reply_to 非 null 時要是 ULID',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'in_reply_to': 'bad'}},
    },
    {
        'name': 'in-reply-to-lowercase',
        'expect': 'reject',
        'note': 'in_reply_to 的 ULID 大小寫錯',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'in_reply_to': '01arz3ndektsv4rrffq69g5fav'}},
    },

    # --- both sides reject: attachments / mentions / datatype ------------------------
    {
        'name': 'attachments-null',
        'expect': 'reject',
        'note': 'attachments 型別錯（null）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'attachments': None}},
    },
    {
        'name': 'attachments-object',
        'expect': 'reject',
        'note': 'attachments 型別錯（物件不是清單）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'attachments': {}}},
    },
    {
        'name': 'attachment-not-object',
        'expect': 'reject',
        'note': 'attachment 不是物件',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'attachments': ['x']}},
    },
    {
        'name': 'attachment-extra-key',
        'expect': 'reject',
        'note': 'attachment 有不認得的鍵',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'attachments': [
            {'name': 'x', 'ref': 'y', 'unexpected': 1},
        ]}},
    },
    {
        'name': 'attachment-empty-name',
        'expect': 'reject',
        'note': 'attachment 的 name 不能是空的',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'attachments': [
            {'name': '', 'ref': 'y'},
        ]}},
    },
    {
        'name': 'attachment-blank-name',
        'expect': 'reject',
        'note': 'attachment 的 name 只有空白',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'attachments': [
            {'name': '   ', 'ref': 'y'},
        ]}},
    },
    {
        'name': 'attachment-empty-ref',
        'expect': 'reject',
        'note': 'attachment 的 ref 不能是空字串',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'attachments': [
            {'name': 'x', 'ref': ''},
        ]}},
    },
    {
        'name': 'attachment-blank-ref',
        'expect': 'reject',
        'note': 'attachment 的 ref 只有空白',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'attachments': [
            {'name': 'x', 'ref': '  '},
        ]}},
    },
    {
        'name': 'attachment-inline-not-string',
        'expect': 'reject',
        'note': 'attachment 的 inline 要是字串',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'attachments': [
            {'name': 'x', 'inline': 1},
        ]}},
    },
    {
        'name': 'attachment-no-ref-or-inline',
        'expect': 'reject',
        'note': 'attachment 少了 ref 或 inline',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'attachments': [
            {'name': 'x'},
        ]}},
    },
    {
        'name': 'mentions-non-empty',
        'expect': 'reject',
        'note': '本機直送不帶 mention',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'mentions': ['demo-pm-t1']}},
    },
    {
        'name': 'mentions-null',
        'expect': 'reject',
        'note': 'mentions 型別錯（null）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'mentions': None}},
    },
    {
        'name': 'datatype-unknown',
        'expect': 'reject',
        'note': 'datatype 只收 message',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'datatype': 'unknown'}},
    },
    {
        'name': 'datatype-null',
        'expect': 'reject',
        'note': 'datatype 型別錯（null）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'datatype': None}},
    },

    # --- intentional divergence: pmo rejects, aicomm accepts -------------------------
    {
        'name': 'at-not-datetime',
        'expect': 'pmo-rejects',
        'note': 'pmo 要 fromisoformat 解析得動；aicomm 只要求非空字串（pmo:194-199）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'at': 'bad'}},
    },
    {
        'name': 'at-naive',
        'expect': 'pmo-rejects',
        'note': 'pmo 要求帶時區；設計 653 §2 的 at 一律是 UTC 時刻（pmo:198-199）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'at': '2026-01-01T00:00:00'}},
    },
    {
        'name': 'at-non-zero-offset',
        'expect': 'pmo-rejects',
        'note': 'pmo 要求偏移為 0；設計 653 §2 寫的是 +00:00（pmo:198-199）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'at': '2026-01-01T00:00:00+01:00'}},
    },
    {
        'name': 'envelope-extra-key',
        'expect': 'pmo-rejects',
        'note': 'pmo 要求信封恰好三鍵；設計 653 §2 的信封就是這個物件（pmo:237）',
        'envelope': {**ENVELOPE, 'extra': 'unsupported'},
    },
    {
        'name': 'envelope-missing-received-at',
        'expect': 'pmo-rejects',
        'note': 'pmo 要求 received_at 這個鍵存在；設計 653 §2 的信封含它（pmo:237）',
        'envelope': {'version': 1, 'message': MESSAGE},
    },
    {
        'name': 'received-at-non-null',
        'expect': 'pmo-rejects',
        'note': 'pmo 要求 received_at 為 null；設計 653 §2「received_at 本機固定 null」（pmo:237）',
        'envelope': {**ENVELOPE, 'received_at': '2026-01-01T00:00:00+00:00'},
    },
    {
        'name': 'message-extra-key',
        'expect': 'pmo-rejects',
        'note': 'pmo 要求 message 恰好 MESSAGE_KEYS；設計 653 §2「message 精確包含」（pmo:242-243）',
        'envelope': {**ENVELOPE, 'message': {**MESSAGE, 'unexpected': 'value'}},
    },
)
