# #796 `lease.gate` 的 `errors` 出參收斂成回傳值

## 現況

- `src/agora/lease.py:249-250`：
  ```python
  def gate(drive: store.Drive, paths: store.Paths, items: list[tuple[str, dict | None]],
           *, errors: dict[str, "LeaseError"] | None = None) -> dict:
  ```
  目前回 `{ulid: (managed, remote, code)}`；若 `_look` 拋 `LeaseError`，只在 `errors is not None` 時寫入 `errors[ulid] = e`。
- 呼叫端：
  1. `src/agora/publish.py:114`：`decided = lease.gate(drive, paths, items)`（沒傳 `errors`）
     - `:117`：`for ulid, (managed, remote, code) in decided.items():`
  2. `src/agora/publish.py:185`：`managed, remote, code = lease.gate(drive, paths, [(ulid, listed)], errors=errors)[ulid]`
     - `:194`：`raise lease.LeaseError(code) from errors.get(ulid)`
- 測試與替身：
  1. `tests/unit/test_lease_publish_695.py:458`：`def gate(drive, paths_, items):`（轉呼叫 `real_gate`，不接 `errors`）
  2. `tests/unit/test_lease_search_deadline_744.py:95-97`：
     - `out = lease.gate(drive, paths, [(ulid, None)])`
     - `assert out[ulid][2] == "unverified" and out[ulid][0] is True`
     - `assert "free" not in json.dumps(out)`（注意：`LeaseError` 不可直接 `json.dumps`）
  3. 註：`tests/unit/test_push_snapshot_800.py:165` 的 `def gate(*a, **k):` 包的是 `publish.refuse_mirror`，不是 `lease.gate`；`src/agora/tui.py:1438` 是 `async def gate(self, keys: list[str])`，無關。

## 新簽名

移除 keyword-only `errors` 出參，改回 4-tuple：

```python
def gate(drive: store.Drive, paths: store.Paths, items: list[tuple[str, dict | None]],
         ) -> dict[str, tuple[bool, str | None, str | None, LeaseError | None]]:
```

- 第 4 欄 `error`：`_look` 拋 `LeaseError` 時放該例外（保留 `__cause__`）；其餘（含 `acquire_all` 回傳的拒絕碼與通過）放 `None`。
- `gate` 內部只留一種可觀察行為，不再有「傳／不傳 `errors`」的分支。

## 各呼叫端改法

- `src/agora/publish.py:117` (`refuse`)：`for ulid, (managed, remote, code, _err) in decided.items():`（行為不變；`refuse` 本來就只回 `{ulid: code}`）。
- `src/agora/publish.py:183-194` (`refuse_mirror`)：刪除 `errors` 區域 dict；改成
  ```python
  managed, remote, code, err = lease.gate(drive, paths, [(ulid, listed)])[ulid]
  ...
  raise lease.LeaseError(code) from err
  ```
- `tests/unit/test_lease_publish_695.py:458`：不需改（原本就轉傳 3 個參數並原樣回傳 dict）。
- `tests/unit/test_lease_search_deadline_744.py:95-97`：`out[ulid][0]`、`out[ulid][2]` 相容；`:97` 改成檢查非例外欄位（例如 `assert "free" not in json.dumps(out[ulid][:3])`），避免 `json.dumps` 因 `LeaseError` 失敗。

## 契約

- **C-796-1**：`lease.gate` 不再接受 `errors` keyword 參數。
  - 會轉紅測試：`pytest.raises(TypeError)` 呼叫 `lease.gate(drive, paths, [], errors={})`。
- **C-796-2**：每筆結果必為 4-tuple `(managed, remote, code, error)`；`_look` 失敗時 `error` 為該 `LeaseError` 且 `__cause__` 保留；通過或 `acquire_all` 失敗時 `error` 為 `None`。
  - 會轉紅測試：單元測試讓 `_look` 拋帶 `__cause__` 的 `LeaseError("unverified")`，斷言回傳 tuple 長度為 4、`res[3]` 即該例外且 `res[3].__cause__` 相符；通過時 `res[3] is None`。
- **C-796-3**：`publish.refuse_mirror` 遇到離線 `_look` 失敗時，仍以原 `LeaseError` 為 `__cause__` 拋出（`agora-remote-offline` marker 與退出碼不變）。
  - 會轉紅測試：既有 #792 離線拒絕測試（或新增 mock `_look` 拋帶離線 cause 的 `LeaseError`），斷言 `refuse_mirror` 拋出的例外 `__cause__` 為該 `LeaseError`。
- **C-796-4**：`publish.refuse` 行為、退出碼與 marker 不變。
  - 會轉紅測試：既有 `test_lease_publish_695.py` 與 `test_lease_search_deadline_744.py` 全數通過。

## SOLID 逐項

- **S**：`gate` 只負責查詢與回傳判定結果，不再兼管寫入呼叫端的外部 dict。
- **O**：新增欄位或未來改結果型別不影響既有「不傳出參」的呼叫約定。
- **L**：無繼承層級變更。
- **I**：移除多餘的選填出參 `errors`，呼叫介面更小且單一。
- **D**：`publish.refuse_mirror` 直接消費 `gate` 回傳的資料，不透過可變 dict 與 `gate` 隱性耦合。

## 不做什麼

- 不改 `lease.gate` 的查詢順序、`_look`、`acquire_all`、`base_check` 邏輯。
- 不改任何退出碼、`agora-remote-offline` 等 marker 或 `REFUSED` 字典行為。
- 不改 `publish.refuse` 的回傳型別（仍只回 `dict[str, str]`）。
- 不導入新 `dataclass`（4-tuple 最小改動，且不破壞 `out[ulid][0]`／`out[ulid][2]` 索引）。
- 不碰 `src/agora/tui.py` 的 `tui.gate`。
