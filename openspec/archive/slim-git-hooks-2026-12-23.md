---
title: 精簡全域 git hook，新增提交前的金鑰掃描
type: refactor
status: completed
session: 161d67a4
date: 2026-12-23
---

# 精簡全域 git hook

## 目的

使用者 2026-12-22：「pre-commit pre-push 派 fable5.2 檢查，優化一下，該廢除就廢除」。

審查發現推送前檢查有四項不是誤擋就是沒作用，卻佔八成以上時間；emoji 那項讓一個設定備份 repo 37 天推不上去，排程推送沒有人看到。金鑰則要到推送才擋，那時已經寫進 commit。

## 變更內容

1. `scripts/pre-push`：只留金鑰掃描（`dash scan --ref`，掃這次要送出的分支）與型別檢查。拿掉檔案 emoji、commit 訊息、ruff、`dash validate`、Angular 建構。
2. `scripts/pre-commit`（新）：掃暫存區新增的內容，gitleaks 加本地規則。
3. 掃描工具不見時擋下。被擋時寫一筆到 `~/.claude/push-failures.log`。
4. Python 用 `-I` 執行、gitleaks 指定設定檔，被掃的 repo 不能藉此執行程式或關掉檢查。

## 影響範圍

安裝了全域 hook 的所有 repo。`dash` 指令本身不變。

## UI規格

無。

## 測試計畫

1. `pytest tests` 全過，新增 `tests/test_git_hooks.py`。
2. 真實 repo 量時間：trace-demo 1.6 秒、shukuyo-web 1.7 秒（原本約 14 與 18 秒以上）。
