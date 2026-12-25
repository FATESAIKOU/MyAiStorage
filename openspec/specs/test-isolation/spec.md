# test-isolation Specification

## Purpose
測試只能碰暫存目錄，碰不到使用者真實的 agora 設定、快取、狀態與 agent 的 Session（issue #25；來自 T8 與 10-04 的事故）。
## Requirements
### Requirement: 測試 helper 只在隔離的環境執行
import 任何測試模組或測試 helper 時，如果使用者真實的目錄可能被碰到，MUST 在 import 當下就擋下（SystemExit），而且 MUST NOT 讀寫任何真實目錄。

- 不在 pytest 裡：`AGORA_CACHE_DIR`、`AGORA_STATE_DIR`、`AGORA_CONFIG`、`HOME` 都要指到暫存目錄，否則擋下（T8，照舊）。
- 在 pytest 裡：repo 的 `tests/conftest.py` MUST 已經載入（它負責每個測試的隔離）；或者這個程序帶著 conftest 留下的 token，而且 `AGORA_CACHE_DIR`、`AGORA_STATE_DIR`、`AGORA_CONFIG`、`HOME` 四個變數都指到暫存目錄；否則擋下。
- 擋下時的訊息 MUST 只有變數名稱或原因，不印出任何路徑、標題或 Session 的內容。

#### Scenario: 在 repo 的 tests 底下用 pytest
- **WHEN** 用 `uv run pytest` 跑 `tests/` 底下的測試
- **THEN** 照常執行

#### Scenario: repo 外的測試檔
- **WHEN** 在暫存目錄放一個 import 測試 helper 的測試檔，用 `uv run pytest <那個檔>` 跑，HOME 等變數沒有指到暫存目錄
- **THEN** 被擋下，訊息說明原因；真實的 HOME、agora 的 config／cache／state 都沒有被讀寫

#### Scenario: pytest 以外沒隔離
- **WHEN** 在 pytest 以外 import 測試 helper，HOME 沒指到暫存目錄
- **THEN** 被擋下（照舊）

#### Scenario: pytest 以外有隔離
- **WHEN** 在 pytest 以外 import 測試 helper，四個變數都指到 /tmp 底下
- **THEN** 照常 import


### Requirement: Codex 根目錄統一隔離

`isolated_home` MUST 無條件把 `AGORA_CODEX_HOME` 指到測試的暫存目錄，並清掉外部 `CODEX_HOME`。測試 MUST NOT 讀寫真的 `~/.codex`。

#### Scenario: 外部環境已有 CODEX_HOME
- **WHEN** unit 或 integration 測試開始
- **THEN** `AGORA_CODEX_HOME` 位於該測試的暫存目錄，且 `CODEX_HOME` 不在環境裡

### Requirement: 單元測試不沿用外層的外部指令與目錄設定

單元測試（`request.keywords` 不含 `integration` 的測試）MUST 自己決定外部指令與目錄，不沿用外層 shell 的值：`AGORA_OPENCODE_CMD`、`AGORA_CLAUDE_CMD`、`AGORA_AGY_CMD`、`AGORA_RCLONE`、`MEMRECALL_AGORA_CMD` MUST 被設成不存在的 `/nonexistent/...`，`MEMRECALL_CREDSCAN_CMD` MUST 被清掉（回到預設的 repo 內 `agora.credscan`），`MEMRECALL_MAX_SHOW_PER_RUN`、`MEMRECALL_STATE_DIR`、`MEMRECALL_INDEX_SCOPE` MUST 被清掉，`AGORA_CLAUDE_PROJECTS` MUST 指到該測試的暫存目錄。整合測試（`request.keywords` 含 `integration`：有 `integration` 標記，或位在 `tests/integration/` 目錄下）不受此限，照外層設定。（#954、#956、#961、#963）

#### Scenario: 外層 shell 有設這些變數
- **WHEN** 外層 shell 匯出 `AGORA_RCLONE` 指到真的 rclone，且 unit 測試開始
- **THEN** `AGORA_RCLONE` 是 `/nonexistent/rclone`；另外五個指令、`MEMRECALL_MAX_SHOW_PER_RUN`、`MEMRECALL_STATE_DIR`、`MEMRECALL_INDEX_SCOPE` 與 `AGORA_CLAUDE_PROJECTS` 同樣不沿用外層值

#### Scenario: CI 乾淨環境
- **WHEN** 外層沒有這些變數，unit 測試開始
- **THEN** 同上：六個指令與 `AGORA_CLAUDE_PROJECTS` 都由 `isolated_home` 設好（`MEMRECALL_CREDSCAN_CMD`、`MEMRECALL_MAX_SHOW_PER_RUN`、`MEMRECALL_STATE_DIR`、`MEMRECALL_INDEX_SCOPE` 清掉），不會退回 PATH 上的 `rclone` 或 `~/.claude/projects`
