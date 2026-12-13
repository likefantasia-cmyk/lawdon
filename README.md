# 勞動部與法規動態自動追蹤系統

這是一套免主機費用的雲端自動追蹤腳本，使用 GitHub Actions 定時執行，並可搭配 Gemini API 自動摘要與 Discord / Telegram 推播。

## 使用步驟

1. **解壓縮本檔案**，將裡面的所有檔案上傳到你在 GitHub 新建的 Private Repository。
2. 確認 `.github/workflows/monitor.yml` 已存在於儲存庫中（若拖曳上傳時遺漏隱藏資料夾，可在 GitHub 網頁點 `Add file` -> `Create new file`，直接輸入 `.github/workflows/monitor.yml` 貼上內容）。
3. 前往儲存庫的 **Settings -> Secrets and variables -> Actions**，依需求新增：
   - `GEMINI_API_KEY`（選填：填入後會自動產生重點摘要）
   - `DISCORD_WEBHOOK_URL` 或 `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`（推播通知用）
4. 到儲存庫的 **Actions** 分頁，點選 `Daily Law & MOL Monitor` -> `Run workflow` 測試執行。
