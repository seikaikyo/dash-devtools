---
title: 推送前機密掃描改成 gitleaks 加本地規則
type: fix
status: completed
session: a21fe4f7
---

## 變更內容

- 移除 ggshield 那一層：用了不存在的參數（--ignore-path），每次都失敗又被當成沒安裝，實際上從沒掃過。
- 新增 gitleaks：只掃還沒推送的 commit。
- 本地規則補其他資料庫連線字串與簽章密鑰，副檔名補 Go、SQL、shell、Vue、Markdown 等。
- 範例值不算（範例網域、本機、文件範例），測試檔略過。

## 影響範圍

- `dash scan` 與全域 pre-push hook，所有 repo 推送時都會跑。

## UI規格

- 只有終端機輸出的引擎名稱改變。

## 測試計畫

- pytest 全過；植入隨機假的連線字串與 cookie 密鑰，`dash scan` 要擋下。
- 本機 35 個 repo 逐一跑，現有內容 0 筆誤擋。
