import _guard

# MyPMO 側同步 PR 待 PMO 提（關鍵字表、完成標記表與向量）。
# 疑似派工的來源向量，字面保存（#662；來源 MyPMO PR #620／e23357a）。
#
# 這份資料寫成字面，**不從被測常數產生**：它要能抓到本 repo 與 MyPMO 的詞表、
# 正反例走樣（設計 C-5）。任何一邊改判定或向量，該 PR 作者要提另一 repo 的同步
# PR，兩邊 PM 協調審查與部署。
#
# 正例照來源測試逐一組 `f"這件事{keyword}給相關隊員處理"`；反例是來源列出的
# 八則（審查的七個反例＋另一個一般提問）。


import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

#: MyPMO `pmo/inbox.py` 的 `DISPATCH_INTENT_KEYWORDS`（PR #620 的原樣順序）。
KEYWORDS: tuple[str, ...] = (
    "請派給",
    "請幫我開單",
    "幫我開單",
    "幫我建單",
    "請幫我建單",
    "請分派",
    "幫我做",
    "請派",
    "留個構想單",
)

#: 來源測試組正例的句子；`{keyword}` 逐一換成 `KEYWORDS` 的九項。
POSITIVE_TEMPLATE = "這件事{keyword}給相關隊員處理"

#: 來源測試的八則及 #693 新增反例（一般提問、問句、已完成陳述）。
NEGATIVES: tuple[str, ...] = (
    "目前進度如何？",
    "為什麼還沒開單？",
    "這需要開單嗎？",
    "要建單嗎？",
    "這件事你覺得該派給誰？",
    "這件要怎麼分派比較好？",
    "目前進度如何，需要建單嗎？",
    "這張單我已經建單了",
    "幫我留個位置",
    "我已留個構想單",
    "這件事已經留個構想單了",
    "幫我留個單據",
    "請幫我把單子開個單位",
    "他在櫃台建個單位",
    "我想留個單獨的位置",
    "這個月要開個單獨的會",
    "留個單獨處理",
    "不要開個單了",
    "要不要開個單？",
)
