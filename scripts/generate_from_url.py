# -*- coding: utf-8 -*-
"""
印地語(Hindi)線上複習頁面產生器(給 GitHub Actions 用)
=====================================================
不下載影片,直接把 YouTube 網址丟給 Gemini,產生一個可以「邊看影片邊對照題目」的網頁。

跟舊版 ENG-quiz 的差別:
  - 題庫改成印地語學習:詞彙卡 + CEFR 三級(A1-A2 / B1 / B2+)的選擇題與克漏字
  - 所有印地語內容同時提供「天城文 (देवनागरी)」與「Hinglish(羅馬拼音)」兩種寫法,
    網頁上可以切換:只看天城文 / 只看 Hinglish / 並列
  - 每個印地語句子都有 🔊 按鈕(瀏覽器內建語音 hi-IN)可以聽發音
  - 播放器多了 0.75x / 1x 速度按鈕,方便聽力練習

用法:
  產生:python scripts/generate_from_url.py "https://www.youtube.com/watch?v=xxxxxxxxxxx"
  播放清單:python scripts/generate_from_url.py "https://www.youtube.com/playlist?list=xxxx"
  刪除:python scripts/generate_from_url.py --delete xxxxxxxxxxx
  只重建清單頁:python scripts/generate_from_url.py --rebuild-index

API key 一律從環境變數讀取:GEMINI_API_KEY(出題必要)、YOUTUBE_API_KEY(只有播放清單需要)。
刪除 / 重建清單頁不需要任何 key。
"""

import os
import re
import sys
import json
import glob
import time
import datetime
import html as html_lib
import urllib.request
import urllib.parse
import urllib.error

# ==========================================
# 基本設定
# ==========================================
YOUTUBE_API_KEY = os.environ.get("YOUTUBE_API_KEY", "").strip()
MAX_PLAYLIST_VIDEOS = 30  # 單次 workflow 最多處理幾支影片,避免清單太長跑到超時
# 依序嘗試這些模型,遇到 404(模型改名/下架)就自動換下一個。
# 想指定模型可設環境變數 GEMINI_MODEL,它會排在最前面。
MODEL_CANDIDATES = [m for m in [
    os.environ.get("GEMINI_MODEL", "").strip(),
    "gemini-3.7-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash",
    "gemini-2.5-flash",
] if m]
MAX_RETRIES_ON_TRANSIENT = 3  # 429 限流 / 503 過載共用的重試次數上限

ONLINE_STUDY_DIR = os.path.normpath("./online_study")
os.makedirs(ONLINE_STUDY_DIR, exist_ok=True)

# 避免 GitHub Pages 用 Jekyll 處理這個資料夾(Liquid 會把 {{ }} 誤判成樣板語法)
NOJEKYLL_PATH = os.path.join(ONLINE_STUDY_DIR, ".nojekyll")
if not os.path.exists(NOJEKYLL_PATH):
    open(NOJEKYLL_PATH, "a", encoding="utf-8").close()

_client = None
_types = None


def get_client():
    """延後到真的要呼叫 Gemini 時才初始化,這樣 --delete / --rebuild-index 不需要 key。"""
    global _client, _types
    if _client is None:
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            print("❌ 找不到環境變數 GEMINI_API_KEY,請確認 GitHub Secrets 有設定好。")
            sys.exit(1)
        from google import genai
        from google.genai import types
        _client = genai.Client(api_key=api_key)
        _types = types
    return _client, _types


# ==========================================
# 出題提示詞
# ==========================================
QUIZ_SYSTEM_PROMPT = r"""
你是一位專門教「說中文(繁體中文)的學習者」學印地語(Hindi)的語言教學設計師。
請仔細分析這支影片的音訊內容,只針對影片裡「實際出現過」的印地語單字、片語、句型出題,
不要憑空編造跟影片無關的內容。若影片是用中文或英文在教印地語,同樣只取其中教到的印地語內容。

【書寫規則——非常重要】
每一段印地語內容都要同時給兩種寫法:
  - dev:天城文(देवनागरी),使用標準拼寫
  - hing:Hinglish,也就是印度人平常傳訊息用的羅馬字母拼法
Hinglish 規則:
  - 只用 a-z 英文字母,不要加重音符號、不要用 IAST/ISO 學術轉寫(例如寫 "mujhe",不要寫 "mujhē")
  - 用最常見的日常拼法並保持前後一致,例如:hai, hain, main, mujhe, tumhara, kya, nahi, bahut, achha, kyunki, ghar, paani
  - dev 與 hing 必須「逐字對應、詞序一致」,學習者要能一個字一個字對照
  - 不要把印地語翻成英文塞進 hing 欄位;hing 只是同一句印地語的羅馬字寫法

【極重要】請「只」用下面的 JSON 格式輸出,不要有任何其他文字、不要用 ```json 或 ``` 包起來、
不要加任何說明或註解,你的回應必須能被 json.loads() 直接解析:

{
  "subject": "這支影片的主題,用繁體中文,例如:印地語日常問候與自我介紹",
  "vocab": [
    {
      "dev": "नमस्ते",
      "hing": "namaste",
      "zh": "繁體中文意思",
      "en": "English meaning",
      "pos": "詞性/類別,例如 名詞(陰性) / 動詞 / 後置詞 / 慣用語",
      "example_dev": "含這個字的短例句(最好取自影片)天城文",
      "example_hing": "同一句的 Hinglish",
      "example_zh": "例句的繁體中文翻譯",
      "timestamp": "02:15"
    }
  ],
  "levels": {
    "a1_a2": { "mc_questions": [ /* 結構見下 */ ], "cloze_items": [ /* 結構見下 */ ] },
    "b1":    { "mc_questions": [ /* 同上 */ ],      "cloze_items": [ /* 同上 */ ] },
    "b2_plus": { "mc_questions": [ /* 同上 */ ],    "cloze_items": [ /* 同上 */ ] }
  }
}

mc_questions 每一題的結構:
{
  "question_zh": "題目說明(繁體中文,永遠會顯示),例如「下列哪一個字的意思是『水』?」",
  "question_dev": "題幹中的印地語部分(天城文);若題幹沒有印地語就給空字串 \"\"",
  "question_hing": "同上的 Hinglish;沒有就給空字串 \"\"",
  "options": [
    { "dev": "天城文選項,若選項是中文意思就留空字串", "hing": "Hinglish 選項,同上", "zh": "中文選項或中文提示" },
    { "dev": "", "hing": "", "zh": "" },
    { "dev": "", "hing": "", "zh": "" },
    { "dev": "", "hing": "", "zh": "" }
  ],
  "answer": "C",
  "explanation": "繁體中文解析:說明為什麼選這個、相關文法或用法(可夾印地語,夾的印地語請用「天城文 (hinglish)」格式)",
  "timestamp": "14:25"
}
  - 選項一定是 4 個,對應 A、B、C、D
  - 選項若是「印地語詞/句」:填 dev 與 hing,zh 一律留空字串(放中文會洩漏答案)
  - 選項若是「中文意思」:只填 zh,dev 與 hing 留空字串
  - 答案選項的位置請隨機分散在 A~D

cloze_items 每一則的結構:
{
  "cloze_dev": "一句取自影片(或極接近影片)的印地語句子(天城文),把目標字詞用 {{c1::字詞}} 標記",
  "cloze_hing": "同一句的 Hinglish,挖空的是「同一個字詞」,也用 {{c1::romanized}} 標記",
  "zh_translation": "整句的繁體中文翻譯",
  "explanation": "簡短補充(1-2 句):為什麼是這個字、文法重點、陰陽性/格位/語氣等",
  "tags": "簡短分類,例如 動詞變位 / 後置詞 / 疑問詞 / 數字 / 慣用語",
  "timestamp": "05:12"
}

分級規則(三個等級都要出,每個等級各 3 題 mc_questions、4 個 cloze_items;vocab 出 8~12 個):
- a1_a2(入門):高頻基礎字詞、人稱代名詞(main/tum/aap)、hai/hoon/hain 的用法、
  簡單疑問詞(kya/kaun/kahan/kab)、基本後置詞(ko/se/mein/ka-ki-ke)、數字、家人、飲食、問候。
  題目與選項用字淺白。
- b1(中階):過去式與 ne 結構、未來式、進行式、常見複合動詞、連接詞(kyunki/isliye/lekin/agar...to)、
  陰陽性與單複數變化、禮貌層級(tu/tum/aap)。可加入一點上下文推論。
- b2_plus(進階):慣用語與諺語、假設語氣、被動語態、正式/書面詞彙與日常詞彙的差異
  (例如梵語源 vs 烏爾都語源詞彙)、語氣細微差異、Hinglish 夾雜英文時的自然用法。
- 三個等級不要重複挑同一個字當挖空重點,盡量分散取材自影片不同段落。
- 若影片內容不夠支撐某個等級,可以取材影片中最接近的句子往上/往下調整難度,但仍不可脫離影片內容。

共同規則:
- 挖空標記務必嚴格使用 {{c1::字詞}} 這個格式,前後不要加空格、不要用全形符號,只能有一組 c1
- explanation 要簡潔,不要跟 zh_translation 重複
- timestamp 一律用 MM:SS 或 HH:MM:SS 的純文字,不要加中括號或其他符號
- 除了上述 JSON 物件之外,不要輸出任何文字
"""


# ==========================================
# YouTube 網址 / 播放清單
# ==========================================
def extract_video_id_from_url(url):
    """支援常見的 YouTube 網址格式,取出 11 碼影片 ID"""
    m = re.search(r'(?:v=|/videos/|embed/|youtu\.be/|/v/|/e/|/shorts/)([a-zA-Z0-9_-]{11})', url)
    return m.group(1) if m else None


def extract_playlist_id_from_url(url):
    m = re.search(r'[?&]list=([a-zA-Z0-9_-]+)', url)
    return m.group(1) if m else None


def fetch_playlist_video_ids(playlist_id):
    """用 YouTube Data API v3 的 playlistItems.list 讀取播放清單。回傳 (video_ids, truncated)"""
    if not YOUTUBE_API_KEY:
        raise RuntimeError(
            "找不到環境變數 YOUTUBE_API_KEY(處理播放清單網址需要這把金鑰),"
            "請確認 GitHub Secrets 有設定好。"
        )

    video_ids = []
    page_token = None
    base_url = "https://www.googleapis.com/youtube/v3/playlistItems"

    while len(video_ids) < MAX_PLAYLIST_VIDEOS:
        params = {
            "part": "contentDetails",
            "playlistId": playlist_id,
            "maxResults": "50",
            "key": YOUTUBE_API_KEY,
        }
        if page_token:
            params["pageToken"] = page_token

        req = urllib.request.Request(f"{base_url}?{urllib.parse.urlencode(params)}")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="ignore")
            if e.code == 403:
                raise RuntimeError(
                    "YouTube Data API 回傳 403(可能是金鑰限制設錯、API 未啟用,"
                    f"或當日額度用完):{body[:300]}"
                )
            raise RuntimeError(f"YouTube Data API 回傳 HTTP {e.code}:{body[:300]}")

        for item in data.get("items", []):
            vid = item.get("contentDetails", {}).get("videoId")
            if vid:
                video_ids.append(vid)

        page_token = data.get("nextPageToken")
        if not page_token:
            break

    truncated = bool(page_token) and len(video_ids) >= MAX_PLAYLIST_VIDEOS
    return video_ids[:MAX_PLAYLIST_VIDEOS], truncated


# ==========================================
# Gemini 出題
# ==========================================
def strip_json_fences(text):
    text = text.strip()
    text = re.sub(r'^```json\s*', '', text, flags=re.IGNORECASE)
    text = re.sub(r'^```\s*', '', text)
    text = re.sub(r'```\s*$', '', text)
    return text.strip()


def generate_quiz_from_youtube_url(video_id):
    """把 YouTube 影片直接交給 Gemini 分析(不下載、不上傳檔案),附帶 429 / 503 重試。"""
    client, types = get_client()
    clean_url = f"https://www.youtube.com/watch?v={video_id}"
    prompt = f"{QUIZ_SYSTEM_PROMPT}\n影片網址:{clean_url}。請直接分析這支 YouTube 影片後出題。"
    video_part = types.Part(file_data=types.FileData(file_uri=clean_url))

    response = None
    last_err = None
    for model_name in MODEL_CANDIDATES:
        attempt = 0
        while True:
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=[video_part, prompt],
                    config=types.GenerateContentConfig(response_mime_type="application/json"),
                )
                print(f"🤖 使用模型:{model_name}")
                break
            except Exception as e:
                last_err = e
                err_str = str(e)
                if "404" in err_str or "NOT_FOUND" in err_str:
                    print(f"⚠️ 模型 {model_name} 不可用,改試下一個...")
                    break
                is_rate_limit = "429" in err_str or "RESOURCE_EXHAUSTED" in err_str
                is_overloaded = "503" in err_str or "UNAVAILABLE" in err_str
                if (is_rate_limit or is_overloaded) and attempt < MAX_RETRIES_ON_TRANSIENT:
                    wait_s = 20 * (attempt + 1)
                    reason = "429 限流" if is_rate_limit else "503 模型過載"
                    print(f"⚠️ 觸發 {reason},等待 {wait_s} 秒後重試(第 {attempt + 1} 次)...")
                    time.sleep(wait_s)
                    attempt += 1
                    continue
                raise
        if response is not None:
            break
    if response is None:
        raise RuntimeError(f"所有候選模型都不可用:{last_err}")

    if not response or not response.text:
        raise RuntimeError("無法取得 Gemini 回應。")
    return json.loads(strip_json_fences(response.text))


# ==========================================
# HTML 產生
# ==========================================
def timestamp_to_seconds(timestamp):
    if not timestamp:
        return None
    m = re.match(r'^\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{2})\s*$', str(timestamp))
    if not m:
        return None
    hh, mm, ss = m.groups()
    return int(hh or 0) * 3600 + int(mm) * 60 + int(ss)


def esc(text):
    return html_lib.escape(str(text or ""), quote=True)


def strip_cloze_markup(text):
    """去掉 {{c1::...}} 標記只留答案(拿來給語音朗讀)。"""
    return re.sub(r'\{\{c1::(.*?)\}\}', r'\1', text or "")


def kill_stray_braces(html_text):
    """安全網:確保輸出裡不殘留任何 {{ 或 }},避免 Jekyll 誤判樣板語法。"""
    return html_text.replace("{{", "{").replace("}}", "}")


def say_btn(dev_text):
    """🔊 發音按鈕;沒有天城文就不顯示。"""
    dev_text = (dev_text or "").strip()
    if not dev_text:
        return ""
    return f'<button class="say-btn" type="button" data-say="{esc(dev_text)}" title="播放發音" aria-label="播放發音">🔊</button>'


def pair_html(dev, hing, extra_cls=""):
    """同一段印地語的天城文 + Hinglish 兩種寫法;由 body 的 mode-* class 控制顯示哪個。"""
    parts = []
    if dev:
        parts.append(f'<div class="s-dev hi-dev {extra_cls}" lang="hi">{esc(dev)}</div>')
    if hing:
        parts.append(f'<div class="s-hing hi-hing {extra_cls}">{esc(hing)}</div>')
    return "".join(parts)


def mask_cloze(text):
    """把 {{c1::字}} 換成可點擊的空格;點任何一個空格會同時揭曉該題所有空格(天城文+Hinglish)。"""
    safe = esc(text)
    masked = re.sub(
        r'\{\{c1::(.*?)\}\}',
        r'<span class="blank" onclick="revealBlanks(this)"><span class="blank-inner">\1</span></span>',
        safe,
    )
    return kill_stray_braces(masked)


def q_block(title, body_html, seconds, extra_class=""):
    ts_badge = (
        f'<button class="ts-btn" type="button" onclick="seekTo({seconds})">🎬 跳轉</button>'
        if seconds is not None else ""
    )
    return f"""
    <div class="qcard {extra_class}">
      <div class="qcard-head"><span class="qnum">{title}</span>{ts_badge}</div>
      <div class="qcard-body">{body_html}</div>
    </div>"""


def build_vocab_html(vocab):
    parts = []
    for i, v in enumerate(vocab or [], 1):
        seconds = timestamp_to_seconds(v.get("timestamp"))
        example = ""
        if v.get("example_dev") or v.get("example_hing"):
            example = f"""
            <div class="example">
              <div class="example-label">例句 {say_btn(v.get('example_dev'))}</div>
              {pair_html(v.get('example_dev'), v.get('example_hing'))}
              <div class="q-zh">{esc(v.get('example_zh', ''))}</div>
            </div>"""
        pos = f'<span class="tag">{esc(v.get("pos", ""))}</span>' if v.get("pos") else ""
        body = f"""
          <div class="vocab-word">
            <div class="vocab-scripts">{pair_html(v.get('dev'), v.get('hing'), 'big')}</div>
            {say_btn(v.get('dev'))}
          </div>
          <details><summary>看意思與例句</summary>
            <div class="meaning">{esc(v.get('zh', ''))}<span class="meaning-en"> · {esc(v.get('en', ''))}</span></div>
            {pos}
            {example}
          </details>
        """
        parts.append(q_block(f"詞彙 {i}", body, seconds, extra_class="vocab-card"))
    return f"""
      <h3>📇 影片詞彙卡</h3>
      {''.join(parts) if parts else '<p>(無)</p>'}
    """


def build_mc_html(mc_questions):
    parts = []
    letters = "ABCD"
    for i, q in enumerate(mc_questions or [], 1):
        seconds = timestamp_to_seconds(q.get("timestamp"))
        opts_html = ""
        for oi, opt in enumerate(q.get("options", [])[:4]):
            if isinstance(opt, str):  # 容錯:Gemini 偶爾直接給字串
                opt = {"dev": "", "hing": "", "zh": opt}
            has_hindi = bool(opt.get("dev") or opt.get("hing"))
            zh_cls = "zh-hint" if has_hindi else "zh-main"
            zh_html = f'<div class="{zh_cls}">{esc(opt.get("zh", ""))}</div>' if opt.get("zh") else ""
            opts_html += f"""
              <div class="opt">
                <span class="opt-letter">({letters[oi]})</span>
                <div class="opt-body">{pair_html(opt.get('dev'), opt.get('hing'))}{zh_html}</div>
              </div>"""
        q_pair = pair_html(q.get("question_dev"), q.get("question_hing"))
        body = f"""
          <div class="q-text">{esc(q.get('question_zh', ''))}</div>
          <div class="q-hindi"><div class="q-hindi-text">{q_pair}</div>{say_btn(q.get('question_dev'))}</div>
          <div class="q-options">{opts_html}</div>
          <details><summary>看答案與解析</summary>
            <div class="answer">正解:({esc(q.get('answer', ''))})</div>
            <div class="explain">{esc(q.get('explanation', ''))}</div>
          </details>
        """
        parts.append(q_block(f"選擇題 {i}", body, seconds))
    return f"""
      <h3>📝 選擇題</h3>
      {''.join(parts) if parts else '<p>(無)</p>'}
    """


def build_cloze_html(cloze_items):
    parts = []
    for i, c in enumerate(cloze_items or [], 1):
        seconds = timestamp_to_seconds(c.get("timestamp"))
        dev_masked = mask_cloze(c.get("cloze_dev", ""))
        hing_masked = mask_cloze(c.get("cloze_hing", ""))
        dev_full = strip_cloze_markup(c.get("cloze_dev", ""))
        body = f"""
          <div class="cloze-body">
            <div class="s-dev hi-dev q-sentence" lang="hi">{dev_masked}</div>
            <div class="s-hing hi-hing q-sentence">{hing_masked}</div>
          </div>
          <details><summary>看中文對照與解析</summary>
            <div class="q-zh">{esc(c.get('zh_translation', ''))} {say_btn(dev_full)}</div>
            <div class="explain">{esc(c.get('explanation', ''))}</div>
          </details>
          <div class="tag">{esc(c.get('tags', ''))}</div>
        """
        parts.append(q_block(f"克漏字 {i}", body, seconds, extra_class="cloze-card"))
    return f"""
      <h3>🧠 克漏字(點空格看答案)</h3>
      {''.join(parts) if parts else '<p>(無)</p>'}
    """


PAGE_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__SUBJECT__ - 印地語複習</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+Devanagari:wght@400;600&display=swap" rel="stylesheet">
<style>
  * { box-sizing:border-box; }
  body { background:#0f172a; color:#e2e8f0; font-family:"Microsoft JhengHei","PingFang TC",Arial,sans-serif; margin:0; overflow-x:hidden; }
  .layout { display:flex; gap:20px; padding:20px; align-items:flex-start; flex-wrap:wrap; }

  /* 影片播放器:16:9 響應式滿版,手機上吸頂,可縮成小視窗 */
  .player-col { position:sticky; top:20px; flex:0 0 480px; max-width:480px; z-index:50; }
  .player-wrap { position:relative; width:100%; aspect-ratio:16/9; background:#000; border-radius:8px; overflow:hidden; }
  .player-wrap iframe { position:absolute; top:0; left:0; width:100%; height:100%; border:0; }
  .player-head { display:flex; align-items:center; justify-content:space-between; gap:8px; }
  .subject { font-size:18px; font-weight:bold; margin:12px 0; color:#72ef95; }
  .mini-toggle-btn { display:none; background:#2196F3; color:#fff; border:none; padding:5px 10px; border-radius:6px; font-size:12px; cursor:pointer; white-space:nowrap; }
  .speed-bar { display:flex; gap:6px; margin-top:8px; align-items:center; font-size:12px; color:#94a3b8; }
  .speed-btn { background:#1e293b; color:#cbd5e1; border:1px solid #334155; padding:3px 10px; border-radius:6px; cursor:pointer; font-size:12px; }
  .speed-btn.active { background:#2196F3; color:#fff; border-color:#2196F3; }

  .list-col { flex:1; min-width:320px; }
  .qcard { background:#1e293b; border-radius:8px; padding:14px 16px; margin-bottom:14px; }
  .cloze-card { border-left:4px solid #ff6b6b; }
  .vocab-card { border-left:4px solid #72ef95; }
  .qcard-head { display:flex; justify-content:space-between; align-items:center; margin-bottom:8px; }
  .qnum { color:#64B5F6; font-weight:bold; }
  .ts-btn { background:#2196F3; color:#fff; border:none; padding:4px 10px; border-radius:4px; cursor:pointer; font-size:12px; }
  .ts-btn:hover { background:#1769aa; }
  .q-text { font-size:16px; line-height:1.6; margin-bottom:6px; }
  .q-hindi-text { min-width:0; }
  .q-hindi { display:flex; align-items:flex-start; gap:8px; margin-bottom:6px; }
  .q-options { color:#cbd5e1; font-size:15px; line-height:1.6; margin-bottom:6px; }
  .q-zh { color:#94a3b8; font-size:13px; margin:6px 0; }
  .explain { color:#cbd5e1; font-size:13px; margin-top:6px; line-height:1.6; }
  .tag { display:inline-block; margin-top:8px; background:rgba(250,82,82,0.15); color:#ff6b6b; padding:2px 8px; border-radius:4px; font-size:12px; }
  details { margin-top:8px; }
  summary { cursor:pointer; color:#64B5F6; font-size:13px; }
  .answer { margin-top:8px; color:#72ef95; font-weight:bold; }
  .blank { background:rgba(255,236,153,0.3); border-radius:3px; padding:1px 4px; cursor:pointer; }
  .blank .blank-inner { visibility:hidden; }
  .blank.revealed { background:rgba(255,236,153,0.7); }
  .blank.revealed .blank-inner { visibility:visible; color:#d9480f; font-weight:bold; }
  .blank:not(.revealed) .blank-inner::before { content:"﹍﹍﹍"; visibility:visible; color:#facc15; }
  h2 { margin:16px 20px 0; }
  h3 { margin:4px 0 12px; font-size:16px; }

  /* ===== 印地語雙文字顯示 ===== */
  .hi-dev { font-family:"Noto Sans Devanagari","Nirmala UI","Kohinoor Devanagari","Mangal",sans-serif; font-size:18px; line-height:1.7; color:#f1f5f9; }
  .hi-hing { font-size:15px; line-height:1.6; color:#a5b4fc; }
  .hi-dev.big { font-size:26px; font-weight:600; }
  .hi-hing.big { font-size:17px; }
  body.mode-dev  .s-hing { display:none; }
  body.mode-hing .s-dev  { display:none; }
  body:not(.show-zh) .zh-hint { display:none; }
  .zh-hint { color:#94a3b8; font-size:12px; }
  .zh-main { color:#e2e8f0; }
  .opt { display:flex; gap:8px; margin-bottom:8px; }
  .opt-letter { color:#64B5F6; flex-shrink:0; }
  .opt-body { min-width:0; }
  .vocab-word { display:flex; align-items:center; justify-content:space-between; gap:12px; }
  .meaning { margin-top:6px; font-size:16px; }
  .meaning-en { color:#94a3b8; font-size:13px; }
  .example { margin-top:10px; padding-top:8px; border-top:1px dashed #334155; }
  .example-label { font-size:12px; color:#94a3b8; margin-bottom:4px; }
  .say-btn { background:#334155; color:#e2e8f0; border:none; border-radius:50%; width:30px; height:30px; cursor:pointer; flex-shrink:0; font-size:14px; }
  .say-btn:hover { background:#475569; }
  .q-sentence { margin-bottom:2px; }

  .controls { display:flex; align-items:center; gap:8px; margin:0 20px 10px; font-size:13px; color:#94a3b8; flex-wrap:wrap; }
  .ctl-btn { background:#1e293b; color:#cbd5e1; border:1px solid #334155; padding:5px 12px; border-radius:6px; cursor:pointer; font-size:13px; }
  .ctl-btn.active { background:#2196F3; color:#fff; border-color:#2196F3; }

  .tab-bar { display:flex; gap:8px; margin:0 20px 16px; overflow-x:auto; -webkit-overflow-scrolling:touch; padding-bottom:4px; }
  .tab-btn { flex:0 0 auto; background:#1e293b; color:#cbd5e1; border:1px solid #334155; padding:7px 14px; border-radius:20px; cursor:pointer; font-size:13px; white-space:nowrap; }
  .tab-btn.active { background:#72ef95; color:#0f172a; border-color:#72ef95; font-weight:bold; }
  a.back { display:inline-block; margin:16px 20px 10px; color:#64B5F6; font-size:13px; text-decoration:none; }

  @media (max-width: 820px) {
    .layout { flex-direction:column; padding:12px; gap:12px; }
    a.back, .controls, .tab-bar, h2 { margin-left:12px; margin-right:12px; }
    .player-col { position:sticky; top:0; z-index:200; flex-basis:auto; width:100%; max-width:100%;
      background:#0f172a; margin:0 -12px; padding:8px 12px 10px; box-shadow:0 6px 14px rgba(0,0,0,.55); }
    .subject { font-size:15px; margin:8px 0 0; }
    .mini-toggle-btn { display:inline-block; }
    .player-col.mini .player-wrap { width:130px; margin-left:auto; }
    .player-col.mini .subject, .player-col.mini .speed-bar { display:none; }
    .list-col { min-width:0; width:100%; }
  }
</style>
</head>
<body class="mode-both show-zh">
<a class="back" href="./index.html">← 回複習清單</a>
<div class="controls">
  顯示文字:
  <button class="ctl-btn" data-mode="dev" onclick="setMode('dev')">देवनागरी 天城文</button>
  <button class="ctl-btn" data-mode="hing" onclick="setMode('hing')">Hinglish</button>
  <button class="ctl-btn active" data-mode="both" onclick="setMode('both')">並列</button>
  <span style="margin-left:8px;">中文提示:</span>
  <button class="ctl-btn active" id="zh-btn" onclick="toggleZh()">顯示</button>
</div>
<div class="tab-bar">__TAB_BUTTONS__</div>
<div class="layout">
  <div class="player-col" id="player-col">
    <div class="player-head">
      <div class="subject">__SUBJECT__</div>
      <button class="mini-toggle-btn" id="mini-toggle-btn" onclick="toggleMini()">🔽 縮小影片</button>
    </div>
    <div class="player-wrap"><div id="player"></div></div>
    <div class="speed-bar">速度:
      <button class="speed-btn" data-rate="0.75" onclick="setRate(0.75)">0.75x</button>
      <button class="speed-btn active" data-rate="1" onclick="setRate(1)">1x</button>
    </div>
  </div>
  <div class="list-col">
    __TAB_SECTIONS__
  </div>
</div>

<script src="https://www.youtube.com/iframe_api"></script>
<script>
  var player;
  var embedBlocked = false;
  var VIDEO_ID = '__VIDEO_ID__';

  function onYouTubeIframeAPIReady() {
    player = new YT.Player('player', {
      height: '360', width: '640', videoId: VIDEO_ID,
      playerVars: { 'playsinline': 1, 'origin': window.location.origin },
      events: { 'onError': onPlayerError }
    });
  }
  function onPlayerError(event) {
    // 101 / 150 = 禁止嵌入,100 = 影片不存在或私人,5 = HTML5 播放器錯誤
    if ([101, 150, 100, 5].indexOf(event.data) !== -1) { embedBlocked = true; }
  }
  function seekTo(seconds) {
    if (embedBlocked || !player || !player.seekTo) {
      window.open('https://www.youtube.com/watch?v=' + VIDEO_ID + '&t=' + seconds + 's', '_blank');
      return;
    }
    player.seekTo(seconds, true);
    player.playVideo();
    var col = document.getElementById('player-col');
    if (col.classList.contains('mini')) { toggleMini(); }
  }
  function setRate(r) {
    if (player && player.setPlaybackRate) { player.setPlaybackRate(r); }
    document.querySelectorAll('.speed-btn').forEach(function(b) {
      b.classList.toggle('active', parseFloat(b.dataset.rate) === r);
    });
  }
  function toggleMini() {
    var col = document.getElementById('player-col');
    var btn = document.getElementById('mini-toggle-btn');
    var isMini = col.classList.toggle('mini');
    btn.textContent = isMini ? '🔼 展開影片' : '🔽 縮小影片';
  }
  function switchTab(tab) {
    document.querySelectorAll('.quiz-set').forEach(function(el) {
      el.style.display = (el.dataset.tab === tab) ? 'block' : 'none';
    });
    document.querySelectorAll('.tab-btn').forEach(function(btn) {
      btn.classList.toggle('active', btn.dataset.tab === tab);
    });
  }

  /* ---- 顯示設定(天城文 / Hinglish / 並列、中文提示),記在瀏覽器裡 ---- */
  function store(k, v) { try { localStorage.setItem(k, v); } catch (e) {} }
  function load(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }

  function setMode(mode) {
    document.body.classList.remove('mode-dev', 'mode-hing', 'mode-both');
    document.body.classList.add('mode-' + mode);
    document.querySelectorAll('.ctl-btn[data-mode]').forEach(function(b) {
      b.classList.toggle('active', b.dataset.mode === mode);
    });
    store('hin_mode', mode);
  }
  function toggleZh() {
    var on = document.body.classList.toggle('show-zh');
    var btn = document.getElementById('zh-btn');
    btn.textContent = on ? '顯示' : '隱藏';
    btn.classList.toggle('active', on);
    store('hin_zh', on ? '1' : '0');
  }
  function revealBlanks(el) {
    var scope = el.closest('.cloze-body') || el.parentNode;
    scope.querySelectorAll('.blank').forEach(function(b) { b.classList.add('revealed'); });
  }

  /* ---- 發音:瀏覽器內建語音合成(hi-IN) ---- */
  var warnedNoVoice = false;
  function speak(text) {
    if (!('speechSynthesis' in window)) { alert('這個瀏覽器不支援語音播放。'); return; }
    window.speechSynthesis.cancel();
    var u = new SpeechSynthesisUtterance(text);
    u.lang = 'hi-IN';
    u.rate = 0.85;
    var voices = window.speechSynthesis.getVoices();
    var hi = voices.filter(function(v) { return (v.lang || '').toLowerCase().indexOf('hi') === 0; })[0];
    if (hi) { u.voice = hi; }
    else if (voices.length && !warnedNoVoice) {
      warnedNoVoice = true;
      alert('這台裝置似乎沒有安裝印地語(hi-IN)語音,發音可能不準或沒有聲音。\n可以到系統設定新增印地語語音。');
    }
    window.speechSynthesis.speak(u);
  }
  document.addEventListener('click', function(e) {
    var b = e.target.closest ? e.target.closest('.say-btn') : null;
    if (b) { speak(b.dataset.say || ''); }
  });

  document.addEventListener('DOMContentLoaded', function() {
    var m = load('hin_mode');
    if (m === 'dev' || m === 'hing' || m === 'both') { setMode(m); }
    if (load('hin_zh') === '0') { toggleZh(); }
    if ('speechSynthesis' in window) { window.speechSynthesis.getVoices(); }
  });
</script>
</body>
</html>"""


def build_online_study_html(video_id, url, quiz_data):
    """單頁 HTML:嵌入 YouTube 播放器 + 分頁切換「詞彙卡 / A1-A2 / B1 / B2+」。"""
    subject = quiz_data.get("subject", "") or video_id
    levels = quiz_data.get("levels", {}) or {}

    def lvl(key):
        return levels.get(key, {}) or {}

    tabs = [
        ("vocab", "📇 詞彙卡", lambda: build_vocab_html(quiz_data.get("vocab", []))),
        ("a1", "🌱 A1-A2 入門",
         lambda: build_mc_html(lvl("a1_a2").get("mc_questions")) + build_cloze_html(lvl("a1_a2").get("cloze_items"))),
        ("b1", "🌿 B1 中階",
         lambda: build_mc_html(lvl("b1").get("mc_questions")) + build_cloze_html(lvl("b1").get("cloze_items"))),
        ("b2", "🌳 B2+ 進階",
         lambda: build_mc_html(lvl("b2_plus").get("mc_questions")) + build_cloze_html(lvl("b2_plus").get("cloze_items"))),
    ]

    buttons, sections = "", ""
    for i, (tab_id, label, builder) in enumerate(tabs):
        active = "active" if i == 0 else ""
        display = "block" if i == 0 else "none"
        buttons += (f'<button class="tab-btn {active}" data-tab="{tab_id}" '
                    f'onclick="switchTab(\'{tab_id}\')">{label}</button>')
        sections += f'<div class="quiz-set" data-tab="{tab_id}" style="display:{display}">{builder()}</div>'

    page = (PAGE_TEMPLATE
            .replace("__SUBJECT__", esc(subject))
            .replace("__VIDEO_ID__", esc(video_id))
            .replace("__TAB_BUTTONS__", buttons)
            .replace("__TAB_SECTIONS__", sections))
    return kill_stray_braces_outside_script(page)


def kill_stray_braces_outside_script(page):
    """JS 本身有大量 { },所以只清理 <script> 以外的區塊(內容區)。"""
    chunks = re.split(r'(<script\b.*?</script>|<style\b.*?</style>)', page, flags=re.DOTALL | re.IGNORECASE)
    out = []
    for c in chunks:
        if c.lower().startswith("<script") or c.lower().startswith("<style"):
            out.append(c)
        else:
            out.append(kill_stray_braces(c))
    return "".join(out)


# ==========================================
# manifest / 清單頁
# ==========================================
MANIFEST_PATH = os.path.join(ONLINE_STUDY_DIR, "manifest.json")


def load_manifest():
    if os.path.exists(MANIFEST_PATH):
        with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
            try:
                return json.load(f)
            except json.JSONDecodeError:
                return {}
    return {}


def save_manifest(manifest):
    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)


def record_manifest(video_id, subject, url):
    manifest = load_manifest()
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    manifest[video_id] = {
        "subject": subject or video_id,
        "url": url or f"https://www.youtube.com/watch?v={video_id}",
        "created": now.isoformat(timespec="seconds"),
    }
    save_manifest(manifest)


INDEX_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>印地語複習清單</title>
<style>
  * { box-sizing:border-box; }
  body { background:#0f172a; color:#e2e8f0; font-family:"Microsoft JhengHei","PingFang TC",Arial,sans-serif; margin:0; padding:20px; }
  h1 { font-size:20px; margin-bottom:16px; }
  .item { display:flex; justify-content:space-between; align-items:center; gap:12px; background:#1e293b;
          border-radius:8px; padding:10px; margin-bottom:10px; }
  .item-link { display:flex; gap:12px; align-items:center; text-decoration:none; color:#e2e8f0; flex:1; min-width:0; }
  .item-link img { width:120px; border-radius:6px; flex-shrink:0; }
  .meta { min-width:0; }
  .meta .subject { font-size:15px; font-weight:bold; color:#e2e8f0; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .meta .date { font-size:13px; color:#94a3b8; margin-top:2px; }
  .meta .vid { font-size:12px; color:#72ef95; margin-top:4px; }
  .item-actions { display:flex; flex-direction:column; gap:6px; flex-shrink:0; }
  a { color:#64B5F6; }
  .yt-link { font-size:12px; text-decoration:none; white-space:nowrap; }
  .yt-link:hover { text-decoration:underline; }
  .del-btn { background:#3f1d1d; color:#ff6b6b; border:1px solid #ff6b6b; border-radius:6px; padding:4px 10px; font-size:12px; cursor:pointer; }
  .del-btn:hover { background:#ff6b6b; color:#fff; }
  .empty, .hint { color:#94a3b8; }
  .hint { font-size:13px; margin:-8px 0 16px; }
  .add { margin-bottom:20px; }
  .row { display:flex; gap:8px; flex-wrap:wrap; }
  .row input { flex:1; min-width:200px; background:#1e293b; color:#e2e8f0; border:1px solid #334155; border-radius:6px; padding:10px; font-size:16px; }
  .row button { background:#2196F3; color:#fff; border:0; border-radius:6px; padding:10px 16px; font-size:14px; cursor:pointer; }
  .row button:disabled { opacity:.5; cursor:wait; }
  .row button.plain { background:#334155; }
  #status { font-size:14px; line-height:1.6; margin:8px 0; min-height:1.6em; }
  details { font-size:13px; color:#94a3b8; line-height:1.8; }
  details .row { margin-top:8px; }
  summary { cursor:pointer; color:#64B5F6; }
  .fc-link { display:block; text-align:center; background:linear-gradient(135deg,#2196F3,#7c3aed); color:#fff; text-decoration:none;
             font-weight:bold; font-size:17px; padding:14px; border-radius:12px; margin-bottom:18px; }
  .fc-link small { display:block; font-weight:normal; font-size:12px; opacity:.85; margin-top:2px; }
</style>
</head>
<body>
<h1>🇮🇳 印地語複習清單(__COUNT__)</h1>
<div class="hint">天城文 देवनागरी ＋ Hinglish 並列學習</div>

<a class="fc-link" href="./flashcards.html">🃏 單字刷卡<small>把所有影片的單字集中起來,每天幾分鐘快速複習</small></a>

<section class="add">
  <form class="row" id="add-form">
    <input id="yt-url" type="url" required placeholder="貼上 YouTube 影片或播放清單網址" aria-label="YouTube 網址">
    <button id="go">產生複習頁面</button>
  </form>
  <div id="status" role="status"></div>
  <details id="setup">
    <summary>GitHub 權杖設定(每個瀏覽器只需一次)</summary>
    <ol>
      <li>開啟 <a href="https://github.com/settings/personal-access-tokens/new" target="_blank" rel="noopener">建立 fine-grained token</a></li>
      <li>Repository access 選 <b>Only select repositories</b>,只勾這個 repo</li>
      <li>Permissions 加入 <b>Actions</b>,設為 <b>Read and write</b></li>
      <li>設定到期日,產生後貼到下面。權杖只存在這個瀏覽器,請勿在公用電腦儲存</li>
    </ol>
    <div class="row">
      <input id="token" type="password" autocomplete="off" placeholder="github_pat_..." aria-label="GitHub 權杖">
      <button type="button" id="save">儲存權杖</button>
      <button type="button" id="clear" class="plain">清除</button>
    </div>
  </details>
</section>

__ITEMS__

<script>
var WORKFLOW_NAME = '產生印地語複習頁面';
var TOKEN_KEY = 'hin_gh_token';
var memoryToken = '';

function repoInfo() {
  var host = window.location.hostname;
  var first = window.location.pathname.split('/').filter(Boolean)[0] || '';
  var repo = (!first || /\.html$/.test(first)) ? host : first;
  return { owner: host.split('.')[0], repo: repo };
}
function getToken() {
  try { return localStorage.getItem(TOKEN_KEY) || memoryToken; } catch (e) { return memoryToken; }
}
function say(text, link) {
  var box = document.getElementById('status');
  box.textContent = text + ' ';
  if (link) {
    var a = document.createElement('a');
    a.href = link.href; a.textContent = link.label;
    box.appendChild(a);
  }
}
async function gh(path, options) {
  var r = repoInfo();
  var opts = options || {};
  opts.cache = 'no-store';
  opts.headers = { 'Accept': 'application/vnd.github+json', 'Authorization': 'Bearer ' + getToken() };
  var res = await fetch('https://api.github.com/repos/' + r.owner + '/' + r.repo + path, opts);
  if (!res.ok) {
    var hints = { 401: '權杖無效或已過期', 403: '權限不足,或 API 次數超過限制',
                  404: '找不到 repo,請確認權杖有勾選它', 422: 'GitHub 拒絕這次觸發,請檢查 workflow 設定' };
    throw new Error((hints[res.status] || 'GitHub API 錯誤') + '(' + res.status + ')');
  }
  if (res.status === 204) return null;
  return res.json();
}
function sleep(ms) { return new Promise(function (ok) { setTimeout(ok, ms); }); }

async function generate(url) {
  say('送出中…');
  var list = await gh('/actions/workflows?per_page=100');
  var wf = list.workflows.filter(function (w) { return w.name === WORKFLOW_NAME; })[0];
  if (!wf) throw new Error('找不到名為「' + WORKFLOW_NAME + '」的 workflow');
  var info = await gh('');
  var runsPath = '/actions/workflows/' + wf.id + '/runs?event=workflow_dispatch&per_page=10';
  var before = (await gh(runsPath)).workflow_runs;
  var lastId = before.reduce(function (m, x) { return Math.max(m, x.id); }, 0);
  await gh('/actions/workflows/' + wf.id + '/dispatches', {
    method: 'POST',
    body: JSON.stringify({ ref: info.default_branch, inputs: { youtube_url: url } })
  });
  say('已送出,等待 GitHub 開始執行…');

  var run = null, errors = 0;
  for (var i = 0; i < 180; i++) {          // 最多追蹤約 30 分鐘
    await sleep(10000);
    try {
      if (!run) {
        var fresh = (await gh(runsPath)).workflow_runs.filter(function (x) { return x.id > lastId; });
        run = fresh[fresh.length - 1] || null;
      } else {
        run = await gh('/actions/runs/' + run.id);
      }
      errors = 0;
    } catch (e) {
      if (++errors >= 5) throw new Error('已送出,但無法查詢進度:' + e.message);
      continue;
    }
    if (!run) continue;
    var log = { href: run.html_url, label: '查看執行紀錄' };
    if (run.status !== 'completed') {
      say(run.status === 'in_progress' ? '產生中,通常需要幾分鐘…' : '排隊中…', log);
    } else if (run.conclusion === 'success') {
      say('完成了。如果清單還沒更新,稍等一分鐘再重整。',
          { href: '?t=' + Date.now(), label: '重新整理清單' });
      return;
    } else {
      say(run.conclusion === 'cancelled' ? '這次執行被取消了。' : '產生失敗。', log);
      return;
    }
  }
  say('等待超過 30 分鐘,請到 GitHub Actions 頁面確認。');
}

document.getElementById('add-form').addEventListener('submit', async function (e) {
  e.preventDefault();
  var url = document.getElementById('yt-url').value.trim();
  if (!/^https:\/\/((www\.|m\.)?youtube\.com|youtu\.be)\//.test(url)) {
    say('請貼 https:// 開頭的 YouTube 網址。'); return;
  }
  if (window.location.hostname.indexOf('.github.io') === -1) {
    say('請從 GitHub Pages 網址開啟這個頁面。'); return;
  }
  if (!getToken()) {
    document.getElementById('setup').open = true;
    say('請先在下方儲存 GitHub 權杖。'); return;
  }
  var go = document.getElementById('go');
  go.disabled = true;
  try { await generate(url); }
  catch (err) { say(err.message); }
  go.disabled = false;
});
document.getElementById('save').addEventListener('click', function () {
  var input = document.getElementById('token');
  if (!input.value.trim()) return;
  memoryToken = input.value.trim();
  try { localStorage.setItem(TOKEN_KEY, memoryToken); say('權杖已儲存。'); }
  catch (e) { say('瀏覽器不允許儲存,權杖只在本次開啟期間有效。'); }
  input.value = '';
});
document.getElementById('clear').addEventListener('click', function () {
  memoryToken = '';
  try { localStorage.removeItem(TOKEN_KEY); } catch (e) {}
  say('權杖已清除。');
});

function deleteVideo(id) {
  var r = repoInfo();
  var actionsUrl = 'https://github.com/' + r.owner + '/' + r.repo + '/actions/workflows/delete_video.yml';

  var doOpen = function() {
    alert('已複製影片 ID:' + id + '\n\n即將開啟「刪除線上複習頁面」的 Action 頁面,\n貼上這個 ID 到 video_id 欄位,按 Run workflow 即可刪除。');
    window.open(actionsUrl, '_blank');
  };

  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(id).then(doOpen).catch(doOpen);
  } else {
    doOpen();
  }
}
</script>
</body>
</html>"""


def build_index_html():
    """重建複習清單首頁。刪除按鈕會複製影片 ID 並開啟「刪除」workflow 頁面(靜態網站沒有後端)。"""
    manifest = load_manifest()
    files = [
        f for f in glob.glob(os.path.join(ONLINE_STUDY_DIR, "*.html"))
        if os.path.basename(f) not in ("index.html", "flashcards.html")
    ]

    entries = []
    for f in files:
        vid = os.path.splitext(os.path.basename(f))[0]
        meta = manifest.get(vid, {})
        if isinstance(meta, str):
            meta = {"subject": vid, "url": f"https://www.youtube.com/watch?v={vid}", "created": meta}
        entries.append({
            "video_id": vid,
            "subject": meta.get("subject") or vid,
            "url": meta.get("url") or f"https://www.youtube.com/watch?v={vid}",
            "created": meta.get("created") or "",
        })
    entries.sort(key=lambda e: e["created"], reverse=True)

    items_html = ""
    for e in entries:
        display_time = e["created"].replace("T", " ")[:16] if e["created"] else "(時間未知)"
        vid = html_lib.escape(e["video_id"])
        items_html += f"""
        <div class="item">
          <a class="item-link" href="./{vid}.html">
            <img src="https://i.ytimg.com/vi/{vid}/mqdefault.jpg" loading="lazy" alt="">
            <div class="meta">
              <div class="subject">{html_lib.escape(e['subject'])}</div>
              <div class="date">{html_lib.escape(display_time)}</div>
              <div class="vid">ID: {vid}</div>
            </div>
          </a>
          <div class="item-actions">
            <a class="yt-link" href="{html_lib.escape(e['url'])}" target="_blank" rel="noopener">▶ 原始影片</a>
            <button class="del-btn" onclick="deleteVideo('{vid}')">🗑 刪除</button>
          </div>
        </div>"""

    index_html = (INDEX_TEMPLATE
                  .replace("__COUNT__", str(len(entries)))
                  .replace("__ITEMS__", items_html if items_html
                           else '<p class="empty">目前還沒有產生任何複習頁面。</p>'))
    with open(os.path.join(ONLINE_STUDY_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(index_html)


def delete_video(video_id):
    """刪除指定影片的複習頁面(html + manifest 紀錄),並重建 index.html。"""
    manifest = load_manifest()
    existed_in_manifest = video_id in manifest
    manifest.pop(video_id, None)
    save_manifest(manifest)

    html_path = os.path.join(ONLINE_STUDY_DIR, f"{video_id}.html")
    existed_file = os.path.exists(html_path)
    if existed_file:
        os.remove(html_path)

    if not existed_in_manifest and not existed_file:
        print(f"⚠️ 找不到 video_id「{video_id}」的複習頁面或 manifest 紀錄,可能已經被刪除過了。")
    else:
        print(f"🗑️ 已刪除:{video_id}(html: {'有' if existed_file else '無'}, manifest: {'有' if existed_in_manifest else '無'})")

    build_index_html()
    print("✅ 已更新 index.html 清單頁")


def process_one_video(video_id, source_url):
    """處理單一影片:分析出題、寫入 html、記錄 manifest。回傳是否成功。"""
    clean_url = f"https://www.youtube.com/watch?v={video_id}"
    print(f"🌐 分析中:{clean_url}")
    try:
        quiz_data = generate_quiz_from_youtube_url(video_id)
    except Exception as e:
        print(f"❌ 這支影片處理失敗,略過繼續下一支:{type(e).__name__}: {e}")
        return False

    html_out = build_online_study_html(video_id, source_url, quiz_data)
    out_path = os.path.join(ONLINE_STUDY_DIR, f"{video_id}.html")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html_out)
    print(f"✅ 已產生:{out_path}")

    record_manifest(video_id, quiz_data.get("subject", ""), clean_url)
    return True


def main():
    if len(sys.argv) < 2 or not sys.argv[1].strip():
        print("❌ 沒有收到參數。用法:\n"
              "  產生(單支影片):python generate_from_url.py \"https://www.youtube.com/watch?v=xxxxxxxxxxx\"\n"
              "  產生(播放清單):python generate_from_url.py \"https://www.youtube.com/playlist?list=xxxxxxxxxxx\"\n"
              "  刪除頁面:python generate_from_url.py --delete xxxxxxxxxxx\n"
              "  重建清單頁:python generate_from_url.py --rebuild-index")
        sys.exit(1)

    if sys.argv[1] == "--rebuild-index":
        build_index_html()
        print("✅ 已重建 index.html 清單頁")
        return

    if sys.argv[1] == "--delete":
        if len(sys.argv) < 3 or not sys.argv[2].strip():
            print("❌ 沒有收到要刪除的 video_id 參數。")
            sys.exit(1)
        delete_video(sys.argv[2].strip())
        return

    url = sys.argv[1].strip()
    video_id = extract_video_id_from_url(url)

    # 單支影片模式
    if video_id:
        ok = process_one_video(video_id, url)
        build_index_html()
        print("✅ 已更新 index.html 清單頁")
        if not ok:
            sys.exit(1)
        return

    # 播放清單模式
    playlist_id = extract_playlist_id_from_url(url)
    if playlist_id:
        print("📋 偵測到播放清單網址,正在讀取清單內容(YouTube Data API v3)...")
        try:
            video_ids, truncated = fetch_playlist_video_ids(playlist_id)
        except Exception as e:
            print(f"❌ 無法讀取播放清單內容:{type(e).__name__}: {e}")
            sys.exit(1)

        if not video_ids:
            print("⚠️ 讀不到任何影片,可能是清單為空、設為私人,或播放清單 ID 不正確。")
            sys.exit(1)

        print(f"📋 共讀到 {len(video_ids)} 支影片。")
        if truncated:
            print(f"   ⚠️ 清單影片數量超過單次上限({MAX_PLAYLIST_VIDEOS} 支),只處理前 {MAX_PLAYLIST_VIDEOS} 支。")

        success_count = 0
        for idx, vid in enumerate(video_ids, 1):
            print(f"---- [{idx}/{len(video_ids)}] ----")
            if process_one_video(vid, f"https://www.youtube.com/watch?v={vid}"):
                success_count += 1
            time.sleep(5)  # 稍微錯開,避免瞬間對 Gemini API 打太多請求

        build_index_html()
        print(f"✅ 播放清單處理完成:{success_count}/{len(video_ids)} 支成功,已更新 index.html 清單頁")
        if success_count == 0:
            sys.exit(1)
        return

    print("❌ 無法從網址判斷出 YouTube 影片 ID 或播放清單 ID,請確認網址格式。")
    sys.exit(1)


if __name__ == "__main__":
    main()
