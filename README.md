# HIN-quiz 🇮🇳

把 YouTube 上的**印地語(Hindi)影片**變成可以邊看邊練習的線上複習頁面。
由 GitHub Actions 呼叫 Gemini 出題,部署到 GitHub Pages,手機也能用。

## 特色

- **天城文 (देवनागरी) + Hinglish 同時呈現**:頁面上可切換「只看天城文 / 只看 Hinglish / 並列」,中文提示可開關
- **詞彙卡 + CEFR 三級題庫**:A1-A2 入門 / B1 中階 / B2+ 進階,各有選擇題與克漏字
- 🔊 **發音按鈕**:使用瀏覽器內建 hi-IN 語音(裝置需安裝印地語語音)
- 🎬 **時間戳跳轉**、0.75x 慢速播放,手機上影片吸頂並可縮小
- 支援單支影片與播放清單
- 🃏 **單字刷卡**(`online_study/flashcards.html`):自動收集所有影片的詞彙卡,左右滑動複習,依記憶曲線(1→3→7→14→30 天)排程,每天只出一點新字

## 第一次設定

1. 在 GitHub 建立新 repo(例如 `HIN-quiz`),把這個資料夾的內容推上去
2. **Settings → Secrets and variables → Actions → New repository secret**
   - `GEMINI_API_KEY`:必填
   - `YOUTUBE_API_KEY`:只有處理「播放清單」網址才需要
3. **Settings → Pages → Build and deployment → Source 選 `GitHub Actions`**
4. **Actions → 產生印地語複習頁面 → Run workflow**,貼上 YouTube 網址

網站網址:`https://<你的帳號>.github.io/<repo 名稱>/`

## 刪除頁面

清單頁每一筆右邊的「🗑 刪除」會複製影片 ID 並開啟 `刪除線上複習頁面` workflow,貼上 ID 按 Run workflow 即可。

## 本機測試

```bash
pip install google-genai
export GEMINI_API_KEY=你的key
python scripts/generate_from_url.py "https://www.youtube.com/watch?v=xxxxxxxxxxx"
python scripts/generate_from_url.py --rebuild-index   # 只重建清單頁(不需要 key)
```

## 調整

- 出題提示詞在 `scripts/generate_from_url.py` 的 `QUIZ_SYSTEM_PROMPT`
- 換模型:設定環境變數 `GEMINI_MODEL`(會依序嘗試 gemini-3.7-flash → 3.6 → 3.5 → 2.5)
