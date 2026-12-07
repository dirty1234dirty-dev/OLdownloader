# 貢獻指南 · Contributing

感謝你願意貢獻 **Multi-Function Downloader**。這個專案由 OLITHM 維護，社群的回報、範例與文件修正都會直接改善它。

## 這個倉庫是什麼

這個倉庫是 **Multi-Function Downloader 的完整原始碼**（MIT 授權），並附帶 Releases 上的免費版安裝檔。
過去它只是文件與下載鏡像；2026-12-08 起整個專案開源，引擎、桌面介面、指令列、瀏覽器擴充功能與
Android 版都在這裡。

## 可以貢獻什麼

- 回報安裝、啟動、下載或相容性問題。
- 修正引擎、解析器、介面或 Android 版的程式缺陷。
- 補測試（`tests/`，目前 268 個 unittest）。
- 修正文件錯字、失效連結、翻譯與排版。
- 提供使用範例、常見問題與疑難排解。

## 回報問題

請使用倉庫的 Issue 表單，並提供：

- 專案版本或 commit。
- 使用的 Agent／作業系統／瀏覽器與版本。
- 最小重現步驟、實際結果、預期結果。
- 相關日誌、截圖或 prompt 片段（請先移除敏感資訊）。

使用問題與開放式討論請走 [Discussions](https://github.com/dirty1234dirty-dev/OLdownloader/discussions)。帳號、付款、授權與企業合作請走 [官方支援](https://www.olithm.com/support)。

## 提交 Pull Request

1. Fork 倉庫，從 `main` 建立描述性分支，例如 `docs/fix-install-link`。
2. 只改與 PR 目標相關的內容；避免順手重排整個檔案。
3. 本地提交請使用 `git commit -s`，讓 commit 包含 `Signed-off-by`。
4. 在 PR 模板中說明變更、原因、驗證方式與風險。
5. 如果變更涉及行為或路由，請附上修改前後的範例。

```bash
git clone https://github.com/dirty1234dirty-dev/OLdownloader.git
cd OLdownloader
git switch -c docs/your-change
# edit files
git commit -s -m "docs: explain your change"
git push origin docs/your-change
```

## 提交前請確認

- 問題可以在最新 Release 重現，或清楚說明無法升級的原因。
- 已搜尋既有 Issue 與 Discussions，避免重複。
- 日誌與截圖已移除金鑰、帳號、IP、路徑中的個資。
- 文件修正只改必要段落，不混入無關重排。

## 不要提交

- API Key、token、密碼、私鑰、資料庫連線字串。
- 他人的個人資料、客戶資料、未公開的商業資訊。
- 從其他專案複製的程式碼、圖片或文件，除非授權相容且明確標註。
- 與 PR 無關的格式化、依賴升級或大規模搬檔。

## 審查與合併

維護者會盡量在 3 個工作天內回覆。PR 可能被要求縮小範圍、補測試或補說明。合併方式依倉庫設定，可能使用 squash、rebase 或 merge commit；請保留 commit sign-off。

## 授權

- 本專案的全部原始碼依 **MIT** 授權提交與發布（見 `LICENSE`）。
- 第三方元件與其授權見 `NOTICE`；提交前請確認新加入的依賴授權相容。
- 提交 PR 即表示你有權提供該內容，並同意依 MIT 授權發布。

## 英文摘要

Open an issue with version, environment, reproduction steps, expected result, and actual result. For code or docs changes, fork the repository, create a focused branch, commit with `git commit -s`, and fill in the pull request template. Never include secrets or personal data. Usage questions belong in Discussions; account, billing, licensing, and partnership requests belong in <https://www.olithm.com/support>.
