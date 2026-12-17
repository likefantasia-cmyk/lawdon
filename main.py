import json
import os
import re
import time
from pathlib import Path

import feedparser
import requests
import yaml
from bs4 import BeautifulSoup

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.yaml"
SEEN_PATH = BASE_DIR / "data" / "seen_items.json"

MAX_PUSH_PER_RUN = 5  # 單次最多分析與推播則數

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
}

LEVEL_COLORS = {
    "高": 0xE74C3C,  # 紅
    "中": 0xF1C40F,  # 黃
    "低": 0x2ECC71,  # 綠
}

LEVEL_EMOJI = {
    "高": "🔴",
    "中": "🟡",
    "低": "🟢",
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
        return text if len(text) > len(fallback_text) else fallback_text
    except Exception as exc:
        print(f"[WARN] 無法擷取完整內文，改用 RSS 摘要 ({url}): {exc}")
        return fallback_text


def match_keywords(text: str, keywords: list) -> bool:
    if not keywords:
        return True
    return any(kw.lower() in text.lower() for kw in keywords)


def analyze_with_gemini(title: str, content: str, source: str) -> dict:
    fallback = {
        "level": "中",
        "level_reason": "未進行 AI 分級",
        "summary": content[:120] + ("..." if len(content) > 120 else ""),
        "key_points": [content[:200] + ("..." if len(content) > 200 else "")],
        "worker_impact": "原文未明列",
        "employer_impact": "原文未明列",
        "law_and_deadline": "原文未明列",
        "action": "建議點擊標題查看原文細節。",
    }

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("[WARN] 未設定 GEMINI_API_KEY，改用原文節錄。")
        return fallback

    try:
        from google import genai

        client = genai.Client(api_key=api_key)
        prompt = (
            "你是一位熟悉台灣勞動法規、勞工保險與行政實務的專業分析師。\n"
            f"請閱讀以下來自「{source}」的公告，用繁體中文嚴格輸出一個 JSON 物件（不要多餘文字，不要 markdown 符號）：\n"
            "{\n"
            '  "level": "高 或 中 或 低",\n'
            '  "level_reason": "10字以內說明原因",\n'
            '  "summary": "一句話結論（45字以內）",\n'
            '  "key_points": ["重點1（短句）", "重點2（短句）", "重點3（短句）"],\n'
            '  "worker_impact": "對勞工或民眾的具體影響（40字內）",\n'
            '  "employer_impact": "對雇主或單位的具體影響（40字內）",\n'
            '  "law_and_deadline": "法規名稱、條號、實施日或期限；無則填原文未明列",\n'
            '  "action": "後續建議動作或觀察點（30字內）"\n'
            "}\n\n"
            f"標題：{title}\n"
            f"內文：{content[:5000]}"
        )
        resp = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=prompt,
            config={"response_mime_type": "application/json"},
        )
        raw = (resp.text or "").strip()
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE | re.DOTALL)
        data = json.loads(raw)
        print(f"[INFO] AI 卡片分析完成：{title[:25]}...")
        return {**fallback, **data}
    except Exception as exc:
        print(f"[WARN] Gemini 分析失敗: {exc}")
        return fallback


def trim(text: str, limit: int = 1000) -> str:
    s = str(text or "原文未明列").strip()
    return s[:limit] + ("..." if len(s) > limit else "")


def post_discord(payload: dict) -> None:
    webhook = os.getenv("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook:
        return
    for _ in range(3):
        resp = requests.post(webhook, json=payload, timeout=15)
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
    items = []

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
            published = entry.get("published", "") or "未標示"

            if not link or link in seen:
                continue

            seen.add(link)
            if len(items) >= MAX_PUSH_PER_RUN:
                continue

            full_text = fetch_full_article(link, rss_summary)
            print(f"[INFO] 抓取「{title[:20]}...」內文共 {len(full_text)} 字")

            if not match_keywords(f"{title} {full_text}", keywords):
                continue

            analysis = analyze_with_gemini(title, full_text, name)
            items.append({
                "source": name,
                "title": title,
                "link": link,
                "published": published,
                "analysis": analysis,
            })
            print(f"[NEW] {title}")

    if not items:
        no_news = "📭 本次巡檢完成：勞動部目前無新消息。"
        post_discord({"content": no_news})
        send_telegram(no_news)
    else:
        # 1. 頂部總覽卡
        overview_lines = []
        for idx, it in enumerate(items, 1):
            a = it["analysis"]
            lv = a.get("level", "中")
            emoji = LEVEL_EMOJI.get(lv, "🟡")
            overview_lines.append(f"**{idx}. {emoji} [{trim(it['title'], 45)}]({it['link']})**\n └ {trim(a.get('summary', ''), 65)}")

        summary_embed = {
            "title": f"📊 勞動部最新消息總覽（共 {len(items)} 則）",
            "description": "\n\n".join(overview_lines),
            "color": 0x3498DB,
        }
        post_discord({"embeds": [summary_embed]})

        # 2. 逐則結構化卡片
        for it in items:
            a = it["analysis"]
            lv = a.get("level", "中")
            emoji = LEVEL_EMOJI.get(lv, "🟡")
            color = LEVEL_COLORS.get(lv, 0xF1C40F)
            points = a.get("key_points", [])
            points_text = "\n".join(f"• {p}" for p in points) if isinstance(points, list) else str(points)

            embed = {
                "title": trim(it["title"], 250),
                "url": it["link"],
                "color": color,
                "description": f"**💡 一句話結論**\n{trim(a.get('summary', ''), 300)}",
                "fields": [
                    {"name": "來源", "value": it["source"], "inline": True},
                    {"name": "重要性", "value": f"{emoji} {lv}（{trim(a.get('level_reason', ''), 40)}）", "inline": True},
                    {"name": "重點拆解", "value": trim(points_text, 900), "inline": False},
                    {"name": "勞工／民眾影響", "value": trim(a.get("worker_impact", ""), 300), "inline": True},
                    {"name": "雇主／單位影響", "value": trim(a.get("employer_impact", ""), 300), "inline": True},
                    {"name": "關鍵法條與期限", "value": trim(a.get("law_and_deadline", ""), 400), "inline": False},
                    {"name": "建議動作", "value": trim(a.get("action", ""), 300), "inline": False},
                ],
                "footer": {"text": f"發布時間：{it['published']}"},
            }
            post_discord({"embeds": [embed]})

            tg_msg = (
                f"{emoji} 【{it['source']}】{it['title']}\n"
                f"結論：{a.get('summary', '')}\n"
                f"重點：{points_text}\n"
                f"法條期限：{a.get('law_and_deadline', '')}\n"
                f"連結：{it['link']}"
            )
            send_telegram(tg_msg)

    save_seen(seen)
    print(f"完成檢查，本次共推播 {len(items)} 則新訊息。")


if __name__ == "__main__":
    main()
