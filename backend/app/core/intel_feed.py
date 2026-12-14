from __future__ import annotations

import html
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Literal

import httpx

_FEED_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}
_TRANSLATE_CACHE: dict[str, str] = {}
_CACHE_TTL_SEC = 600.0

_POS_WORDS = ("beat", "surge", "upgrade", "growth", "record", "rally", "bull", "buy", "outperform", "strong", "gain", "利好", "大涨", "突破", "买入", "超预期")
_NEG_WORDS = ("miss", "downgrade", "lawsuit", "probe", "cut", "plunge", "bear", "sell", "risk", "drop", "fall", "利空", "大跌", "下调", "风险", "减持")


def _infer_sentiment(text: str) -> Literal["positive", "neutral", "negative"]:
    low = text.lower()
    pos_hits = sum(1 for w in _POS_WORDS if w in low)
    neg_hits = sum(1 for w in _NEG_WORDS if w in low)
    if pos_hits > neg_hits:
        return "positive"
    if neg_hits > pos_hits:
        return "negative"
    return "neutral"


def _has_chinese(text: str) -> bool:
    return len(re.findall(r"[\u4e00-\u9fff]", text)) >= 3


def _clean_html(raw: str) -> str:
    if not raw:
        return ""
    no_tags = re.sub(r"<[^>]+>", " ", html.unescape(raw))
    return re.sub(r"\s+", " ", no_tags).strip()


def _parse_pub_dt(raw: str) -> tuple[str, float]:
    if not raw:
        return "", 0.0
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt.strftime("%Y-%m-%d %H:%M"), dt.timestamp()
    except Exception:
        cleaned = raw[:16].replace("T", " ")
        try:
            dt = datetime.fromisoformat(raw[:19]).replace(tzinfo=timezone.utc)
            return cleaned, dt.timestamp()
        except Exception:
            return cleaned, 0.0


def _format_pub_date(raw: str) -> str:
    formatted, _ = _parse_pub_dt(raw)
    return formatted


def translate_to_zh(text: str) -> tuple[str, bool]:
    """Translate English text to Simplified Chinese using MyMemory with in-memory caching."""
    clean = (text or "").strip()
    if not clean or _has_chinese(clean):
        return clean, False
    cached = _TRANSLATE_CACHE.get(clean)
    if cached is not None:
        return cached, True

    snippet = clean[:900]
    chunks: list[str] = []
    if len(snippet) <= 450:
        chunks = [snippet]
    else:
        mid = snippet.rfind(" ", 200, 450)
        if mid == -1:
            mid = 450
        chunks = [snippet[:mid].strip(), snippet[mid:].strip()]

    try:
        out_parts: list[str] = []
        for ch in chunks:
            if not ch:
                continue
            resp = httpx.get(
                "https://api.mymemory.translated.net/get",
                params={"q": ch, "langpair": "en|zh-CN"},
                timeout=4.5,
            )
            if resp.status_code == 200:
                data = resp.json()
                tr = str(data.get("responseData", {}).get("translatedText") or "").strip()
                if tr and "MYMEMORY WARNING" not in tr.upper():
                    out_parts.append(tr)
                else:
                    out_parts.append(ch)
            else:
                out_parts.append(ch)
        translated = " ".join(out_parts).strip()
        if translated and translated != snippet:
            _TRANSLATE_CACHE[clean] = translated
            return translated, True
    except Exception:
        pass
    return clean, False


def _fetch_google_news_rss(
    query: str,
    platform: str,
    hl: str = "en-US",
    gl: str = "US",
    ceid: str = "US:en",
    limit: int = 5,
    max_age_days: int = 180,
) -> list[dict]:
    items: list[dict] = []
    cutoff_ts = time.time() - min(max_age_days, 365) * 86400.0
    try:
        resp = httpx.get(
            "https://news.google.com/rss/search",
            params={"q": query, "hl": hl, "gl": gl, "ceid": ceid},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=6.0,
            follow_redirects=True,
        )
        if resp.status_code != 200:
            return items
        root = ET.fromstring(resp.text)
        for node in root.findall("./channel/item"):
            if len(items) >= limit:
                break
            raw_title = (node.findtext("title") or "").strip()
            if not raw_title:
                continue
            pub_date, pub_ts = _parse_pub_dt((node.findtext("pubDate") or "").strip())
            if pub_ts > 0 and pub_ts < cutoff_ts:
                continue
            source_el = node.find("source")
            publisher = (source_el.text or "").strip() if source_el is not None else platform
            # Google News RSS often appends " - Publisher" to title
            if " - " in raw_title and publisher:
                parts = raw_title.rsplit(" - ", 1)
                if len(parts) == 2 and len(parts[0]) > 10:
                    raw_title = parts[0].strip()
            link = (node.findtext("link") or "").strip()
            desc = _clean_html(node.findtext("description") or "")
            if desc and raw_title and desc.lower().startswith(raw_title.lower()[:25]):
                desc = ""
            items.append(
                {
                    "title": raw_title,
                    "summary": desc[:550],
                    "publisher": publisher or platform,
                    "platform": platform,
                    "published_at": pub_date,
                    "published_ts": pub_ts,
                    "url": link,
                    "sentiment_hint": _infer_sentiment(f"{raw_title} {desc}"),
                }
            )
    except Exception:
        pass
    return items


def _fetch_yahoo_news(symbol: str, limit: int = 6) -> list[dict]:
    items: list[dict] = []
    try:
        import yfinance as yf

        raw = yf.Ticker(symbol).news or []
        for entry in raw[:limit]:
            content = entry.get("content", entry)
            title = str(content.get("title") or entry.get("title") or "").strip()
            if not title:
                continue
            summary = _clean_html(str(content.get("summary") or ""))[:550]
            publisher = str(content.get("provider", {}).get("displayName", entry.get("publisher", "Yahoo Finance")))
            pub_date, pub_ts = _parse_pub_dt(str(content.get("pubDate", "")))
            url = str(content.get("canonicalUrl", {}).get("url", entry.get("link", "")))
            items.append(
                {
                    "title": title,
                    "summary": summary,
                    "publisher": publisher or "Yahoo Finance",
                    "platform": "Yahoo Finance",
                    "published_at": pub_date,
                    "published_ts": pub_ts,
                    "url": url,
                    "sentiment_hint": _infer_sentiment(f"{title} {summary}"),
                }
            )
    except Exception:
        pass
    return items


def _translate_items(items: list[dict]) -> list[dict]:
    def _process(item: dict) -> dict:
        title_zh, t_ok = translate_to_zh(item["title"])
        summary = item.get("summary") or ""
        summary_zh, s_ok = translate_to_zh(summary) if summary else ("", False)
        return {
            **item,
            "title_zh": title_zh,
            "summary_zh": summary_zh,
            "translated": bool(t_ok or s_ok),
        }

    if not items:
        return []
    with ThreadPoolExecutor(max_workers=6) as pool:
        return list(pool.map(_process, items))


def get_symbol_news(symbol: str, mode: str = "auto", refresh: bool = False) -> dict:
    sym = symbol.strip().upper()
    cache_key = (sym, "news")
    now_ts = time.monotonic()
    if not refresh and cache_key in _FEED_CACHE:
        ts, payload = _FEED_CACHE[cache_key]
        if (now_ts - ts) < _CACHE_TTL_SEC:
            return payload

    raw_items: list[dict] = []
    if mode in ("auto", "live"):
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_yf = pool.submit(_fetch_yahoo_news, sym, 10)
            f_bb = pool.submit(
                _fetch_google_news_rss,
                f"{sym} stock (site:bloomberg.com OR site:reuters.com OR site:cnbc.com OR site:wsj.com) when:90d",
                "Bloomberg / 主流财经",
                "en-US",
                "US",
                "US:en",
                12,
                180,
            )
            f_ft = pool.submit(
                _fetch_google_news_rss,
                f"{sym} (site:news.futunn.com OR site:finance.yahoo.com) when:90d",
                "Yahoo / 富途财经",
                "en-US",
                "US",
                "US:en",
                8,
                180,
            )
            raw_items.extend(f_yf.result())
            raw_items.extend(f_bb.result())
            raw_items.extend(f_ft.result())

    # Deduplicate by normalized title
    seen: set[str] = set()
    deduped: list[dict] = []
    for it in raw_items:
        key = re.sub(r"\W+", "", it["title"].lower())[:48]
        if key and key not in seen:
            seen.add(key)
            deduped.append(it)

    if not deduped:
        deduped = [
            {
                "title": f"{sym} maintains steady institutional coverage ahead of upcoming earnings cycle",
                "summary": "Market desks highlight liquidity depth and sector rotation flows.",
                "publisher": "Yahoo Finance (Offline Fallback)",
                "platform": "Yahoo Finance",
                "published_at": time.strftime("%Y-%m-%d %H:%M"),
                "url": f"https://finance.yahoo.com/quote/{sym}/news",
                "sentiment_hint": "neutral",
            }
        ]

    translated = _translate_items(deduped[:24])
    payload = {"symbol": sym, "items": translated, "cached_at": time.strftime("%H:%M:%S")}
    _FEED_CACHE[cache_key] = (now_ts, payload)
    return payload


def get_symbol_forum(
    symbol: str,
    mode: str = "auto",
    refresh: bool = False,
    sort: Literal["hot", "new"] = "hot",
    max_age_days: int = 180,
) -> dict:
    sym = symbol.strip().upper()
    safe_days = min(max(1, max_age_days), 365)
    window_tag = "when:30d" if sort == "new" else "when:180d"
    cache_key = (sym, f"forum_v2_{sort}_{safe_days}")
    now_ts = time.monotonic()
    if not refresh and cache_key in _FEED_CACHE:
        ts, payload = _FEED_CACHE[cache_key]
        if (now_ts - ts) < _CACHE_TTL_SEC:
            return payload

    buckets: list[list[dict]] = []
    if mode in ("auto", "live"):
        with ThreadPoolExecutor(max_workers=5) as pool:
            f_sa = pool.submit(
                _fetch_google_news_rss,
                f"{sym} site:seekingalpha.com {window_tag}",
                "Seeking Alpha",
                "en-US",
                "US",
                "US:en",
                8,
                safe_days,
            )
            f_xq = pool.submit(
                _fetch_google_news_rss,
                f"{sym} site:xueqiu.com {window_tag}",
                "雪球",
                "zh-CN",
                "CN",
                "CN:zh-Hans",
                8,
                safe_days,
            )
            f_ft = pool.submit(
                _fetch_google_news_rss,
                f"{sym} (site:news.futunn.com OR site:futunn.com/post OR site:futunn.com/community) {window_tag}",
                "富途牛牛",
                "zh-CN",
                "CN",
                "CN:zh-Hans",
                8,
                safe_days,
            )
            f_tg = pool.submit(
                _fetch_google_news_rss,
                f"{sym} site:laohu8.com {window_tag}",
                "老虎社区",
                "zh-CN",
                "CN",
                "CN:zh-Hans",
                8,
                safe_days,
            )
            f_x = pool.submit(
                _fetch_google_news_rss,
                f"{sym} stock (site:x.com OR site:twitter.com OR \"Twitter\") {window_tag}",
                "X (Twitter)",
                "en-US",
                "US",
                "US:en",
                8,
                safe_days,
            )
            buckets = [f_sa.result(), f_xq.result(), f_ft.result(), f_tg.result(), f_x.result()]

    # Interleave platforms so hot/new results represent all 5 communities evenly
    raw_items: list[dict] = []
    max_len = max((len(b) for b in buckets), default=0)
    for i in range(max_len):
        for b in buckets:
            if i < len(b):
                raw_items.append(b[i])

    seen: set[str] = set()
    deduped: list[dict] = []
    for it in raw_items:
        key = re.sub(r"\W+", "", it["title"].lower())[:48]
        if key and key not in seen:
            seen.add(key)
            deduped.append(it)

    if sort == "new":
        deduped.sort(key=lambda x: x.get("published_ts", 0.0), reverse=True)

    if not deduped:
        deduped = [
            {
                "title": f"{sym}: Bullish vs Bearish technical setup discussion among swing traders",
                "summary": "Community threads focus on 20-day moving average support and upcoming catalyst risk.",
                "publisher": "Seeking Alpha (Offline Fallback)",
                "platform": "Seeking Alpha",
                "published_at": time.strftime("%Y-%m-%d %H:%M"),
                "published_ts": time.time(),
                "url": f"https://seekingalpha.com/symbol/{sym}",
                "sentiment_hint": "neutral",
            }
        ]

    translated = _translate_items(deduped[:30])
    payload = {
        "symbol": sym,
        "sort": sort,
        "max_age_days": safe_days,
        "items": translated,
        "cached_at": time.strftime("%H:%M:%S"),
    }
    _FEED_CACHE[cache_key] = (now_ts, payload)
    return payload
