---
title: 推送前機密掃描改成 gitleaks 加本地規則
type: fix
status: completed
session: a21fe4f7
---

## 變更內容

- 移除 ggshield 那一層：用了不存在的參數（--ignore-path），每次都失敗又被當成沒安裝，實際上從沒掃過。
- gitleaks 掃還沒推送的 commit；本地規則也掃這些 commit 新增的行，後面的 commit 刪掉了照樣抓得到。
- 專案現況除了二進位、鎖檔與測試，其餘檔案類型全部掃（.env、Dockerfile、.tf、沒有副檔名的檔案）；強制加進版控的忽略檔也掃。
- 任何一部分沒跑成功（gitleaks 設定壞掉、git 出錯、範圍算不出來、檔案讀不到）都算不通過。
- 規則補其他資料庫連線字串、網址內帳密、Bearer 權杖、簽章密鑰；範例值只看密值那一段。
- `dash scan --ref <本地 SHA>:<遠端名稱>` 給 pre-push hook 指定要推的分支。

## 影響範圍

- `dash scan` 與全域 pre-push hook，所有 repo 推送時都會跑。

## UI規格

- 只有終端機輸出的引擎名稱改變。

## 測試計畫

- pytest 全過，涵蓋中途 commit、merge commit、別的分支、gitleaks 壞掉、超長內容的耗時。
- 本機 35 個 repo 逐一跑，現有內容 0 筆誤擋。
