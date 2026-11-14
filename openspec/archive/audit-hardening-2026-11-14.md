---
title: pre-push 與 dash validate 不執行跟著 repo 進版控的 node_modules 工具
type: fix
status: completed
created: 2026-11-14
completed: 2026-11-14
---

# pre-push 與 dash validate 不執行跟著 repo 進版控的 node_modules 工具

## 背景

全域 pre-push hook 與 `dash validate` 會用 `npx` 執行型別檢查（`vue-tsc`、`ng build`、`tsc`）。
`npx` 優先執行專案目錄內的 `node_modules/.bin`。

## 變更內容

原本的行為：

- `scripts/pre-push` 看到 `node_modules/.bin/vue-tsc` 就判定是 Vue 專案，直接以 `npx` 執行專案內的工具，
  不管這些檔案是本機安裝的，還是跟著 repo 一起進版控、clone 下來的。
- `npx` 沒有 `--no-install`，本機找不到工具時會去 npm 下載最新版執行。
- `dash validate` 的 Vite 驗證器（`validators/frontend/vite.py`）同樣以 `npx vue-tsc` 執行。

現在的行為：

- `scripts/pre-push` 先查 `git ls-files`，版控內有任何 `node_modules` 路徑時，建構檢查步驟不執行任何專案內的工具，
  記為錯誤並擋下 push，訊息提示從版控移除。
- 三個 `npx` 呼叫都加 `--no-install`，本機沒有安裝就失敗，不從網路下載。
- Vite 驗證器同樣先查版控，版控內有 `node_modules` 就跳過 `vue-tsc` 並列一筆警告；正常情況改用 `npx --no-install`。
- `node_modules` 只是本機安裝、沒進版控的專案，行為不變。

## 影響範圍

- `scripts/pre-push`
- `dash_devtools/validators/frontend/vite.py`
- `tests/test_scripts_hardening.py`（新增 3 個測試）

已安裝到使用者機器上的 hook 是安裝當時複製出去的檔案，要重新複製才會套用（安裝方式見 `scripts/pre-push` 檔頭）。

## UI 規格

無 UI 變更。終端輸出多一行錯誤訊息：`[x] node_modules 在版控內，不執行專案自帶的建構工具；請從版控移除後再 push`。

## 測試計畫

- `test_pre_push_skips_tools_tracked_in_repo`：測試 repo 把會寫標記檔的 `node_modules/.bin/vue-tsc` 加進版控，
  執行 hook 後標記檔不存在、exit code 非 0。
- `test_pre_push_still_runs_locally_installed_tools`（對照組）：同樣的工具只放在工作目錄、不進版控，
  hook 照常執行型別檢查，exit code 0。
- `test_vite_validator_skips_vue_tsc_tracked_in_repo`：驗證器在版控內含 `node_modules` 時回報 skipped，標記檔不存在。
- 既有 `tests/` 全數通過。
