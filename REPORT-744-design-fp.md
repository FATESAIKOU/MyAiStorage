Sonnet 5.5
# #744 設計補述報告：--fingerprint --local-only
- 改 `docs/design-notes/744-show-deterministic.md`：C-1 互斥集合移除 `--fingerprint`（指向 C-11）；新增「PR-A2 補述」段，C-11（輸出與非 local-only 位元組相同、不支援標頭 exit 1）、C-12（只讀 mirror、不用 `read_session_document`、miss／error 同 C-4／C-5）、C-13（口徑共用 `content_fingerprint`，CRLF／lone-CR 不正規化）、C-14（`cli.show_fingerprint_local_only_flag`，version 只 bump）；PR 切分加 PR-A2。
- 與 PM 裁定的差異／補充（推論，請確認）：不支援的 header 版本沿用現行 exit 1（BRIEF 未寫）；header id 不符檢查沿用 C-3（非 local-only 路徑無此檢查，屬已知差異）。
- 去私化 grep：新增行無命中（`grep rc=1`，輸出為空）。
- 未跑測試（docs only）；未 push。
