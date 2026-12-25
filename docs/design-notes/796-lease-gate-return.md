# #796 `lease.gate` 的 `errors` 出參收斂成回傳值（v2）

## 現況

- `src/agora/lease.py:249-250`：
  ```python
  def gate(drive: store.Drive, paths: store.Paths, items: list[tuple[str, dict | None]],
           *, errors: dict[str, "LeaseError"] | None = None) -> dict:
  ```
  目前回 `{ulid: (managed, remote, code)}`；若 `_look` 拋 `LeaseError`，只在 `errors is not None` 時寫入 `errors[ulid] = e`。
- 呼叫端：
  1. `src/agora/publish.py:114`：`decided = lease.gate(drive, paths, items)`（沒傳 `errors`）；`:117` 解包為 `(managed, remote, code)`。
  2. `src/agora/publish.py:185`：`managed, remote, code = lease.gate(drive, paths, [(ulid, listed)], errors=errors)[ulid]`；`:194` `raise lease.LeaseError(code) from errors.get(ulid)`。
- 測試與替身：
  1. `tests/unit/test_lease_publish_695.py:458`：`def gate(drive, paths_, items):`（轉呼叫 `real_gate`，不接 `errors`）。
  2. `tests/unit/test_push_stale_mirror_800.py:634`：`_spy_gate`（`**kw` 透傳，不用改，但列入盤點）。
  3. `tests/unit/test_lease_search_deadline_744.py:95-97`：斷言 `out[ulid][2] == "unverified"` 與 `json.dumps(out)`。
  4. 註：`tests/unit/test_push_snapshot_800.py:165` 的 `def gate(*a, **k):` 包的是 `publish.refuse_mirror`；`src/agora/tui.py:1438` 是 `async def gate(self, keys: list[str])`，皆無關。

## 新簽名與 `gate` 行為

移除 keyword-only `errors` 出參，改回 3-tuple，並同步更新 docstring：

```python
def gate(drive: store.Drive, paths: store.Paths, items: list[tuple[str, dict | None]],
         ) -> dict[str, tuple[bool, str | None, LeaseError | None]]:
```

- `_look` 失敗：回 `(True, None, e)`（原 `LeaseError`，保留 `__cause__`）。
- 通過：回 `(managed, remote, None)`。
- `acquire_all` 的拒絕碼非 `None`：回 `(managed, remote, LeaseError(codes[ulid]))`。
- 拒絕碼只存在 `refusal.code` 一處，不再有「傳／不傳 `errors`」的分支。

## 各呼叫端改法

- `src/agora/publish.py:117`（`refuse`）：
  `for ulid, (managed, remote, refusal) in decided.items():`，再取 `code = None if refusal is None else refusal.code`，以下不動。
- `src/agora/publish.py:183-194`（`refuse_mirror`）：刪除 `errors` 區域 dict，改成
  ```python
  managed, remote, refusal = lease.gate(drive, paths, [(ulid, listed)])[ulid]
  ...
  if refusal is not None:
      REFUSED[ulid] = refusal.code
      raise refusal
  if managed and remote is not None and mirror_md5 != remote:
      REFUSED[ulid] = "unverified"
      raise lease.LeaseError("unverified")
  ```
  訊息不變（`LeaseError` 的訊息即 `code`）。cause 鏈少一層，不影響：`cache._offline_error` 會走完整條 `__cause__`。
- `tests/unit/test_lease_publish_695.py:458`、`tests/unit/test_push_stale_mirror_800.py:634`：不需改。
- `tests/unit/test_lease_search_deadline_744.py:95-97`：改成 `out[ulid][2].code == "unverified"`；`json.dumps` 那行改序列化 `[out[ulid][0], out[ulid][1], out[ulid][2].code]`。

## 契約

- **C-796-1**：`lease.gate` 不再接受 `errors` keyword 參數。
  - 會轉紅測試：`pytest.raises(TypeError)` 呼叫 `lease.gate(drive, paths, [], errors={})`。
- **C-796-2**：每筆必為 3-tuple `(managed, remote, refusal)`；通過時 `refusal is None`；不通過時為 `LeaseError` 且 `.code` 為拒絕碼；`_look` 失敗時 `__cause__` 保留。
  - 會轉紅測試：單元測試涵蓋通過、`_look` 拋帶 `__cause__` 的 `LeaseError`，以及 `acquire_all` 拒絕（`occupied` 或 `lost`）。
- **C-796-3**：`publish.refuse_mirror` 遇到離線 `_look` 失敗時，拋出的例外仍能還原離線錯誤。
  - 會轉紅測試：斷言 `cache._offline_error(拋出的例外)` 找得到原離線錯誤，不斷言 `__cause__` 鏈的層數。
- **C-796-4**：`publish.refuse` 與 deadline 測試行為不變。
  - 會轉紅測試：`test_lease_publish_695.py` 全數通過；`test_lease_search_deadline_744.py` 改用 `out[ulid][2].code == "unverified"` 與 `[out[ulid][0], out[ulid][1], out[ulid][2].code]` 後通過。

## 依賴方向與被捨棄方案

- **依賴方向**：無新增依賴邊（仍為 `publish` → `lease`）。
- **被捨棄方案**：
  - 4-tuple `(managed, remote, code, error)`：拒絕碼存兩份（`code` 與 `error.code`），新呼叫端仍可能寫 `raise LeaseError(code)` 漏接 `from err` 而靜默掉 `agora-remote-offline`。
  - 結果物件（NamedTuple）：若保留 `code` 欄位仍有同樣的雙份與漏接問題，且多出一個公開型別。
- **估計改動行數**：約 20–30 行（`lease.py`、`publish.py`、`test_lease_search_deadline_744.py` 與 C-796-1/2/3 測試）。

## SOLID 逐項

- **S**：`gate` 只負責查詢與回傳判定結果，不再兼管寫入呼叫端的外部 dict。
- **O**：無新增擴充點（改回傳形狀本身會影響既有解包處，已在呼叫端盤點中一併更新）。
- **L**：無繼承層級變更。
- **I**：移除選填出參 `errors`，呼叫介面單一。
- **D**：`publish.refuse_mirror` 直接消費 `gate` 回傳的 `LeaseError`，不透過可變 dict 隱性耦合。

## 不做什麼

- 不改 `lease.gate` 的查詢順序、`_look`、`acquire_all`、`base_check` 邏輯。
- 不改任何退出碼、`agora-remote-offline` marker、`REFUSED` 行為或 `publish.refuse` 回傳型別。
- 不碰 `src/agora/tui.py` 的 `tui.gate`。
