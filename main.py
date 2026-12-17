import json
import os
import time
from pathlib import Path

import feedparser
import requests
import yaml
from bs4 import BeautifulSoup

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.yaml"
SEEN_PATH = BASE_DIR / "data" / "seen_items.json"

MAX_PUSH_PER_RUN = 5  # 單次最多分析與推播則數，避免被 Discord 限流

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
}


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_seen() -> set:
    if not SEEN_PATH.exists():
        return set()
    with open(SEEN_PATH, "r", encoding="utf-8") as f:
        return set(json.load(f))


def save_seen(seen: set) -> None:
    SEEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(SEEN_PATH, "w", encoding="utf-8") as f:
        json.dump(sorted(seen), f, ensure_ascii=False, indent=2)


def clean_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    return BeautifulSoup(raw_html, "html.parser").get_text(" ", strip=True)


def fetch_full_article(url: str, fallback_text: str) -> str:
    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        resp.encoding = resp.apparent_encoding or "utf-8"
        soup = BeautifulSoup(resp.text, "html.parser")
        for tag in soup(["script", "style", "nav", "header", "footer", "aside", "noscript"]):
            tag.decompose()
        main_block = (
            soup.find("div", class_="content_body")
            or soup.find("section", class_="cp")
            or soup.find("div", class_="cp")
            or soup.find("article")
            or soup.find("main")
            or soup.find("body")
            or soup
        )
        text = " ".join(main_block.get_text(" ", strip=True).split())
        if len(text) > len(fallback_text):
            return text
        return fallback_text
    except Exception as exc:
        print(f"[WARN] 無法擷取完整內文，改用 RSS 摘要 ({url}): {exc}")
        return fallback_text


def match_keywords(text: str, keywords: list) -> bool:
    if not keywords:
        return True
    return any(kw.lower() in text.lower() for kw in keywords)


def analyze_with_gemini(title: str, content: str, source: str) -> str:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("[WARN] 未設定 GEMINI_API_KEY，無法進行 AI 分析。")
        return (
            "⚠️ **尚未設定 GEMINI_API_KEY，目前僅顯示原文節錄：**\n"
            + content[:250]
            + ("..." if len(content) > 250 else "")
        )

    try:
        from google import genai

        client = genai.Client(api_key=api_key)
        prompt = (
            "你是一位熟悉台灣勞動法規、勞工保險與行政實務的專業分析師。\n"
            f"請閱讀以下來自「{source}」的公告，產出給實務工作者看的深度分析（使用繁體中文、不要開場白與結語，嚴格依下列格式輸出，總長度控制在 650 字內以適合 Discord 閱讀）：\n\n"
            "• **重要性評級**：（填 🔴 高 / 🟡 中 / 🟢 低，並用半句話說明理由）\n"
            "• **一句話結論**：（直接講這則公告最關鍵的變化或目的）\n"
            "• **內容重點拆解**：（用 2 到 3 點列出具體規定、數字、時程或措施）\n"
            "• **實務影響分析**：\n"
            "  - 對勞工／民眾的影響：\n"
            "  - 對雇主／單位的影響：\n"
            "• **關鍵法條與期限**：（列出法規名稱、條號、生效日或申請截止日；若原文未提及則寫「原文未明列」）\n"
            "• **建議動作／觀察點**：（用 1 句話說明後續該留意或準備什麼）\n\n"
            f"標題：{title}\n"
            f"完整內文：{content[:5000]}"
        )
        resp = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=prompt,
        )
        result = (resp.text or "").strip()
        if not result:
            raise ValueError("Gemini 回傳空白內容")
        print(f"[INFO] AI 分析完成：{title[:25]}...")
        return result
    except Exception as exc:
        print(f"[WARN] Gemini 分析失敗: {exc}")
        return (
            f"⚠️ **AI 分析暫時失敗（{type(exc).__name__}），改附原文節錄：**\n"
            + content[:250]
            + ("..." if len(content) > 250 else "")
        )


def send_discord(message: str) -> None:
    webhook = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook:
        return
    chunks = [message[i : i + 1850] for i in range(0, len(message), 1850)]
    for chunk in chunks:
        for attempt in range(3):
            resp = requests.post(webhook, json={"content": chunk}, timeout=15)
            if resp.status_code == 429:
                retry_after = float(resp.headers.get("Retry-After", "3"))
                print(f"[WARN] Discord 限流，等待 {retry_after:.1f} 秒後重試...")
                time.sleep(retry_after + 0.5)
                continue
            resp.raise_for_status()
            time.sleep(1.5)
            break


def send_telegram(message: str) -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not (token and chat_id):
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    resp = requests.post(
        url,
        json={"chat_id": chat_id, "text": message[:4000], "disable_web_page_preview": False},
        timeout=15,
    )
    resp.raise_for_status()


def main() -> None:
    config = load_config()
    seen = load_seen()
    keywords = config.get("keywords", [])
    collected = []

    for feed_cfg in config.get("rss_feeds", []):
        name = feed_cfg["name"]
        url = feed_cfg["url"]
        print(f"正在檢查: {name}")
        resp = requests.get(url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
        parsed = feedparser.parse(resp.text)

        for entry in parsed.entries:
            link = entry.get("link", "").strip()
            title = entry.get("title", "").strip()
            rss_summary = clean_html(entry.get("summary", ""))
            published = entry.get("published", "")

            if not link or link in seen:
                continue

            seen.add(link)
            if len(collected) >= MAX_PUSH_PER_RUN:
                continue

            full_text = fetch_full_article(link, rss_summary)
            print(f"[INFO] 抓取「{title[:20]}...」內文共 {len(full_text)} 字")

            if not match_keywords(f"{title} {full_text}", keywords):
                continue

            analysis = analyze_with_gemini(title, full_text, name)
            collected.append(
                f"📌 **【{name}】{title}**\n"
                f"🕒 {published or '未標示'}\n\n"
                f"{analysis}\n\n"
                f"🔗 原文：{link}"
            )
            print(f"[NEW] {title}")

    if not collected:
        no_news_msg = "📭 本次巡檢完成：勞動部目前無新消息。"
        send_discord(no_news_msg)
        send_telegram(no_news_msg)
    else:
        header = f"📊 **勞動部最新消息深度分析（本次共 {len(collected)} 則）**"
        send_discord(header)
        send_telegram(header)
        for item_msg in collected:
            send_discord(item_msg)
            send_telegram(item_msg)

    save_seen(seen)
    print(f"完成檢查，本次共推播 {len(collected)} 則新訊息。")


if __name__ == "__main__":
    main()
