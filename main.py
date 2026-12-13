import json
import os
from pathlib import Path

import feedparser
import requests
import yaml
from bs4 import BeautifulSoup

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.yaml"
SEEN_PATH = BASE_DIR / "data" / "seen_items.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; LawMonitorBot/1.0)"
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


def match_keywords(text: str, keywords: list) -> bool:
    if not keywords:
        return True
    return any(kw.lower() in text.lower() for kw in keywords)


def summarize_with_gemini(title: str, content: str, source: str) -> str:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return content[:200] + ("..." if len(content) > 200 else "")

    try:
        from google import genai

        client = genai.Client(api_key=api_key)
        prompt = (
            f"請用繁體中文將以下來自「{source}」的公告重點整理為 2 到 3 句話，保留關鍵法條、日期或金額：\n\n"
            f"標題：{title}\n內容：{content[:2000]}"
        )
        resp = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
        )
        return (resp.text or "").strip()
    except Exception as exc:
        print(f"[WARN] Gemini 摘要失敗，改用原文節錄: {exc}")
        return content[:200] + ("..." if len(content) > 200 else "")


def send_discord(message: str) -> None:
    webhook = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook:
        return
    resp = requests.post(webhook, json={"content": message[:1900]}, timeout=15)
    resp.raise_for_status()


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
    new_count = 0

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
            summary = clean_html(entry.get("summary", ""))
            published = entry.get("published", "")

            if not link or link in seen:
                continue

            seen.add(link)
            if not match_keywords(f"{title} {summary}", keywords):
                continue

            ai_summary = summarize_with_gemini(title, summary, name)
            msg = (
                f"📌 【{name}】{title}\n"
                f"🕒 發布時間：{published or '未標示'}\n"
                f"📝 重點整理：{ai_summary}\n"
                f"🔗 原文連結：{link}"
            )
            send_discord(msg)
            send_telegram(msg)
            print(f"[NEW] {title}")
            new_count += 1

    if new_count == 0:
        no_news_msg = "📭 本次巡檢完成：勞動部目前無新消息。"
        send_discord(no_news_msg)
        send_telegram(no_news_msg)

    save_seen(seen)
    print(f"完成檢查，本次共推播 {new_count} 則新訊息。")


if __name__ == "__main__":
    main()
