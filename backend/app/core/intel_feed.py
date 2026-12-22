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

# Curated Chinese brand aliases for major US stocks & ETFs to ensure accurate Chinese community search
_ZH_COMPANY_NAMES: dict[str, list[str]] = {
    "DIS": ["迪士尼", "华特迪士尼"],
    "AAPL": ["苹果"],
    "MSFT": ["微软"],
    "NVDA": ["英伟达"],
    "AMZN": ["亚马逊"],
    "META": ["Meta", "脸书"],
    "GOOGL": ["谷歌", "Alphabet"],
    "GOOG": ["谷歌", "Alphabet"],
    "TSLA": ["特斯拉"],
    "AMD": ["超微", "AMD"],
    "AVGO": ["博通"],
    "NFLX": ["奈飞", "网飞"],
    "COST": ["开市客", "好市多"],
    "LLY": ["礼来"],
    "JPM": ["摩根大通", "小摩"],
    "TSM": ["台积电"],
    "ASML": ["阿斯麦"],
    "MU": ["美光"],
    "QCOM": ["高通"],
    "ARM": ["Arm"],
    "ORCL": ["甲骨文"],
    "CRM": ["赛富时"],
    "PLTR": ["Palantir", "帕兰蒂尔"],
    "ABNB": ["爱彼迎"],
    "UBER": ["优步"],
    "WMT": ["沃尔玛"],
    "KO": ["可口可乐"],
    "PG": ["宝洁"],
    "HD": ["家得宝"],
    "NKE": ["耐克"],
    "SBUX": ["星巴克"],
    "MCD": ["麦当劳"],
    "V": ["Visa", "维萨"],
    "MA": ["万事达"],
    "BAC": ["美国银行"],
    "GS": ["高盛"],
    "MS": ["摩根士丹利", "大摩"],
    "GE": ["通用电气", "GE航空"],
    "CAT": ["卡特彼勒"],
    "BA": ["波音"],
    "LMT": ["洛克希德"],
    "XOM": ["埃克森美孚"],
    "CVX": ["雪佛龙"],
    "UNH": ["联合健康"],
    "JNJ": ["强生"],
    "PFE": ["辉瑞"],
    "ABBV": ["艾伯维"],
    "MRK": ["默沙东"],
    "COIN": ["Coinbase"],
    "SHOP": ["Shopify"],
    "BABA": ["阿里巴巴"],
    "SPY": ["标普500", "SPY"],
    "QQQ": ["纳指100", "QQQ"],
    "IWM": ["罗素2000", "IWM"],
    "SMH": ["半导体ETF", "SMH"],
    "SOXX": ["半导体ETF", "SOXX"],
    "TLT": ["美债ETF", "TLT"],
    "GLD": ["黄金ETF", "GLD"],
}

_CORP_SUFFIX_RE = re.compile(
    r"\b(inc\.?|corp\.?|corporation|company|co\.?|holdings?|group|ltd\.?|limited|plc|n\.v\.|s\.a\.|trust|the|class\s+[a-z])\b",
    re.IGNORECASE,
)


def _extract_brand_aliases(symbol: str, company_name: str = "") -> tuple[list[str], list[str]]:
    """Return (english_brand_terms, chinese_brand_terms) for precise querying & relevance filtering."""
    sym = symbol.strip().upper()
    en_terms: list[str] = []
    if company_name:
        cleaned = re.sub(r"[(),]", " ", company_name)
        cleaned = _CORP_SUFFIX_RE.sub(" ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if cleaned and len(cleaned) >= 3:
            en_terms.append(cleaned)
            parts = cleaned.split()
            # e.g. "Walt Disney" -> also include "Disney"
            if len(parts) == 2 and len(parts[1]) >= 4:
                en_terms.append(parts[1])
            elif len(parts) >= 2 and len(parts[0]) >= 4:
                en_terms.append(parts[0])

    # Fallback well-known English brand if metadata wasn't supplied
    _en_fallback = {
        "DIS": ["Disney", "Walt Disney"],
        "AAPL": ["Apple"],
        "MSFT": ["Microsoft"],
        "NVDA": ["NVIDIA"],
        "AMZN": ["Amazon"],
        "META": ["Meta"],
        "GOOGL": ["Alphabet", "Google"],
        "TSLA": ["Tesla"],
        "COST": ["Costco"],
        "NFLX": ["Netflix"],
        "ABNB": ["Airbnb"],
        "LLY": ["Eli Lilly", "Lilly"],
        "MCD": ["McDonald's", "McDonald"],
        "SBUX": ["Starbucks"],
        "WMT": ["Walmart"],
        "KO": ["Coca-Cola"],
        "NKE": ["Nike"],
    }
    for term in _en_fallback.get(sym, []):
        if term.lower() not in {t.lower() for t in en_terms}:
            en_terms.append(term)

    zh_terms = list(_ZH_COMPANY_NAMES.get(sym, []))
    return en_terms, zh_terms


def _is_relevant_to_symbol(
    title: str,
    summary: str,
    symbol: str,
    en_names: list[str],
    zh_names: list[str],
) -> bool:
    """Strict relevance gate to eliminate substring/ETF-class/macro-roundup noise."""
    sym = symbol.strip().upper()
    text = f"{title} {summary}".strip()
    if not text:
        return False
    low = text.lower()

    # 1. Explicit English brand word-boundary match (e.g. "Disney", "Walt Disney")
    for en in en_names:
        if len(en) >= 3 and re.search(rf"\b{re.escape(en.lower())}\b", low):
            return True

    # 2. Explicit Chinese company name match (e.g. "迪士尼")
    for zh in zh_names:
        if zh and zh.lower() in low:
            return True

    # 3. Reject known false-positive ETF distributing share class notices for "DIS"
    if sym == "DIS" and any(
        bad in low for bad in ("ucits etf", "gbp dis", "usd dis", "eur dis", "ftse100", "magneto-electric")
    ):
        return False

    # 4. Explicit ticker formatting match: $DIS, (DIS), NYSE:DIS, NASDAQ:DIS, DIS:, 【DIS】
    # Never match bare substring inside words like "Disk" or "Distribution"
    sym_esc = re.escape(sym)
    explicit_ticker_re = re.compile(
        rf"(\${sym_esc}\b|\(\s*(?:NYSE|NASDAQ|US)?[:\s]*{sym_esc}\s*\)|\b(?:NYSE|NASDAQ)\s*:\s*{sym_esc}\b|【\s*{sym_esc}\s*】|\b{sym_esc}\s*:)",
        re.IGNORECASE,
    )
    if explicit_ticker_re.search(title):
        return True

    # For unambiguous 4+ letter tickers (like NVDA, AAPL, MSFT, TSLA, GOOGL), allow standalone uppercase word in title
    if len(sym) >= 4 and re.search(rf"(?<![A-Za-z]){sym_esc}(?![A-Za-z])", title):
        return True

    return False


# Pagination / quote / boilerplate / non-thesis pages that should never appear in forum feeds
_FORUM_NOISE_PATTERNS = re.compile(
    r"(^page\s+\d+\s*\||第\s*\d+\s*页\s*\||company\s+sentiment\s+and\s+research\s+comments|"
    r"stock\s+price,\s*trades\s*&\s*news|股票股价[_｜|]行情|行情[_｜|]走势图|"
    r"^login\s*[-–|]|^sign\s*in\b|nfl\s+draft|college\s+football|happy\s+meal\s+toy|naruto-themed|uno\s+flip)",
    re.IGNORECASE,
)

# Pure cheer / low-effort water phrases
_LOW_EFFORT_ZH_RE = re.compile(
    r"^(为啥呢|为什么呢?|加油啊?|冲啊?|牛逼|卧槽|完了|救命|怎么办|起飞了?|跌麻了|稳了|来了|打卡|签到|哈哈+|呵呵+|无语|真香|垃圾)[！!？?。.~…\s]*$"
)

# Strip ticker boilerplate like "$麦当劳(MCD)$", "(NYSE:MCD)", "(MCD.US)", "$MCD" before measuring real content
_TICKER_BOILERPLATE_RE = re.compile(
    r"(\$\s*[^$\n]{1,24}\([A-Za-z0-9._-]{1,10}\)\s*\$|"
    r"\(\s*(?:NYSE|NASDAQ|NYSEARCA|AMEX|US)?[:\s]*[A-Za-z]{1,6}(?:\.US|\.N|\.O)?\s*\)|"
    r"\$[A-Za-z]{1,6}\b|#[A-Za-z0-9_\u4e00-\u9fff]{1,16}\b|"
    r"【[^】]{1,16}】)",
    re.IGNORECASE,
)

# Substantive investment / thesis / valuation / technical / catalyst signals
_THESIS_KEYWORDS = (
    # English investment / thesis / valuation / technical signals
    "stock", "shares", "valuation", "earnings", "revenue", "margin", "guidance", "dividend",
    "buy", "sell", "hold", "rating", "target", "upgrade", "downgrade", "bull", "bear",
    "moat", "compounder", "undervalued", "overvalued", "fair value", "dcf", "pe ", "p/e",
    "eps", "fcf", "cash flow", "thesis", "conviction", "breakout", "support", "resistance",
    "pullback", "entry", "slump", "rebound", "rally", "outperform", "risk", "growth",
    "quarter", "q1", "q2", "q3", "q4", "franchise", "capex", "buyback",
    "10-k", "13f", "portfolio", "yield", "long-term", "value", "investment", "investor",
    # Chinese investment / thesis / valuation / technical signals
    "评级", "目标价", "估值", "财报", "业绩", "营收", "利润", "毛利", "分红", "股息",
    "买入", "卖出", "持有", "看多", "看空", "增持", "减持", "研报", "护城河", "基本面",
    "逻辑", "分析", "观点", "突破", "支撑", "压力", "回调", "反弹", "抄底", "止盈",
    "止损", "走势", "周期", "风险", "预期", "增长", "下滑", "竞争", "加盟", "扩张",
    "现金流", "回购", "市盈率", "性价比", "配置", "仓位", "波段", "长线", "投资",
)

_HIGH_SIGNAL_PLATFORMS = {
    "Seeking Alpha",
    "Reddit 投研",
    "Investing.com",
    "Motley Fool",
    "Substack 专栏",
}


def _strip_ticker_boilerplate(text: str) -> str:
    cleaned = _TICKER_BOILERPLATE_RE.sub(" ", text or "")
    cleaned = re.sub(r"[\s\-–—|:：,，.。!！?？]+", " ", cleaned).strip()
    return cleaned


def _is_substantive_forum_post(
    title: str,
    summary: str,
    platform: str,
    symbol: str,
) -> bool:
    """Reject empty/low-effort water posts, pagination pages, and non-investment chatter in BOTH new & hot feeds."""
    raw_title = (title or "").strip()
    raw_summary = (summary or "").strip()
    if not raw_title:
        return False

    combined = f"{raw_title} {raw_summary}".strip()
    if _FORUM_NOISE_PATTERNS.search(raw_title) or _FORUM_NOISE_PATTERNS.search(combined):
        return False

    core_title = _strip_ticker_boilerplate(raw_title)
    core_summary = _strip_ticker_boilerplate(raw_summary)
    if not core_title:
        return False

    # Reject pure low-effort Chinese cheer/complaint lines (e.g. "$麦当劳(MCD)$ 为啥呢，加油啊")
    if _LOW_EFFORT_ZH_RE.match(core_title) and len(core_summary) < 25:
        return False

    is_zh = _has_chinese(core_title)
    # Minimum substantive content length (after removing ticker tags)
    if is_zh:
        if len(core_title) < 10 and len(core_summary) < 25:
            return False
    else:
        if len(core_title) < 24 and len(core_summary) < 40:
            return False

    low = combined.lower()
    thesis_hits = sum(1 for kw in _THESIS_KEYWORDS if kw in low)

    # Social/community feeds (老虎社区 / 雪球 / X / Substack) must show real investment/opinion signal
    if platform in ("老虎社区", "X (Twitter)", "雪球", "Substack 专栏"):
        if thesis_hits == 0:
            return False
        # For noisy short-post platforms, require either decent summary OR a clear multi-clause title
        if platform in ("老虎社区", "X (Twitter)") and len(core_summary) < 20:
            if is_zh and len(core_title) < 16:
                return False
            if not is_zh and len(core_title) < 40:
                return False
    else:
        # Even for research platforms, require at least 1 thesis keyword OR substantial body/title
        if thesis_hits == 0 and len(core_title) < 32 and len(core_summary) < 40:
            return False

    return True


def _score_forum_post_quality(item: dict) -> float:
    """Deterministic quality score so '热帖' prioritizes substantive thesis & opinions over chatter."""
    title = item.get("title") or ""
    summary = item.get("summary") or ""
    platform = item.get("platform") or ""
    low = f"{title} {summary}".lower()

    core_title = _strip_ticker_boilerplate(title)
    core_summary = _strip_ticker_boilerplate(summary)

    score = 0.0
    # 1. Substantive summary presence is a strong quality signal
    if len(core_summary) >= 80:
        score += 35.0
    elif len(core_summary) >= 30:
        score += 20.0

    # 2. Title depth (capped so overly long clickbait doesn't dominate)
    score += min(len(core_title), 90) * 0.25

    # 3. Investment thesis keyword density
    thesis_hits = sum(1 for kw in _THESIS_KEYWORDS if kw in low)
    score += min(thesis_hits, 6) * 8.0

    # 4. High-signal research community bonus
    if platform in _HIGH_SIGNAL_PLATFORMS:
        score += 18.0
    elif platform in ("富途牛牛", "雪球"):
        score += 8.0

    # 5. Mild recency bonus (within 180 days)
    pub_ts = float(item.get("published_ts") or 0.0)
    if pub_ts > 0:
        age_days = max(0.0, (time.time() - pub_ts) / 86400.0)
        score += max(0.0, 15.0 - age_days * 0.08)

    return round(score, 2)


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


def _translate_google_gtx(text: str) -> str | None:
    """Fast, high-accuracy Google Translate GTX endpoint (no 5000-char daily quota cap)."""
    try:
        resp = httpx.get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "auto", "tl": "zh-CN", "dt": "t", "q": text},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=5.0,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        if isinstance(data, list) and data and isinstance(data[0], list):
            joined = "".join(str(seg[0]) for seg in data[0] if isinstance(seg, list) and seg and seg[0]).strip()
            if joined and _has_chinese(joined):
                return joined
    except Exception:
        pass
    return None


def _translate_mymemory(text: str) -> str | None:
    try:
        resp = httpx.get(
            "https://api.mymemory.translated.net/get",
            params={"q": text[:450], "langpair": "en|zh-CN"},
            timeout=4.5,
        )
        if resp.status_code != 200:
            return None
        tr = str(resp.json().get("responseData", {}).get("translatedText") or "").strip()
        if tr and "MYMEMORY WARNING" not in tr.upper() and _has_chinese(tr):
            return tr
    except Exception:
        pass
    return None


def translate_to_zh(text: str) -> tuple[str, bool]:
    """Translate English text to Simplified Chinese (Google GTX primary -> MyMemory fallback) with caching."""
    clean = (text or "").strip()
    if not clean or _has_chinese(clean):
        return clean, False
    cached = _TRANSLATE_CACHE.get(clean)
    if cached is not None:
        return cached, True

    snippet = clean[:900]
    translated = _translate_google_gtx(snippet)
    if not translated:
        translated = _translate_mymemory(snippet)

    if translated and translated != snippet:
        _TRANSLATE_CACHE[clean] = translated
        return translated, True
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


def get_symbol_news(
    symbol: str,
    mode: str = "auto",
    refresh: bool = False,
    company_name: str = "",
) -> dict:
    sym = symbol.strip().upper()
    en_names, zh_names = _extract_brand_aliases(sym, company_name)
    cache_key = (sym, "news_v3")
    now_ts = time.monotonic()
    if not refresh and cache_key in _FEED_CACHE:
        ts, payload = _FEED_CACHE[cache_key]
        if (now_ts - ts) < _CACHE_TTL_SEC:
            return payload

    primary_en = en_names[0] if en_names else sym
    en_query_term = f'("{primary_en}" OR "{sym} stock" OR "NYSE:{sym}" OR "NASDAQ:{sym}")'
    zh_query_term = f'("{zh_names[0]}" OR "{primary_en}")' if zh_names else f'("{primary_en}" OR "{sym}")'

    raw_items: list[dict] = []
    if mode in ("auto", "live"):
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_yf = pool.submit(_fetch_yahoo_news, sym, 14)
            f_bb = pool.submit(
                _fetch_google_news_rss,
                f"{en_query_term} (site:bloomberg.com OR site:reuters.com OR site:cnbc.com OR site:wsj.com) when:90d",
                "Bloomberg / 主流财经",
                "en-US",
                "US",
                "US:en",
                14,
                180,
            )
            f_ft = pool.submit(
                _fetch_google_news_rss,
                f"{zh_query_term} (site:news.futunn.com OR site:finance.yahoo.com) when:90d",
                "Yahoo / 富途财经",
                "en-US",
                "US",
                "US:en",
                10,
                180,
            )
            raw_items.extend(f_yf.result())
            raw_items.extend(f_bb.result())
            raw_items.extend(f_ft.result())

    # Deduplicate + strict relevance verification
    seen: set[str] = set()
    deduped: list[dict] = []
    for it in raw_items:
        if not _is_relevant_to_symbol(it["title"], it.get("summary", ""), sym, en_names, zh_names):
            continue
        key = re.sub(r"\W+", "", it["title"].lower())[:48]
        if key and key not in seen:
            seen.add(key)
            deduped.append(it)

    if not deduped:
        deduped = [
            {
                "title": f"{primary_en} ({sym}) — 暂无近 90 日高相关度主流财经新闻",
                "summary": "已自动过滤无关大盘综述或同名干扰项，可点击「前往原文」查看 Yahoo Finance 完整新闻页。",
                "publisher": "Yahoo Finance",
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


def build_local_filtered_event_bundle(
    symbol: str,
    company_name: str = "",
    mode: str = "auto",
    max_news: int = 6,
    max_forum: int = 4,
    news_days: int = 14,
    forum_days: int = 30,
) -> list[dict]:
    """
    Locally pre-filter 14-day authoritative news (Yahoo/Bloomberg/Reuters/CNBC/WSJ)
    and 30-day substantive Top-5 research forum posts (Seeking Alpha/Reddit/Investing/Motley Fool/Substack)
    before passing compact, deduplicated evidence to the LLM.
    """
    if mode == "synthetic":
        return []

    now_ts = time.time()
    news_cutoff = now_ts - max(1, news_days) * 86400.0
    forum_cutoff = now_ts - max(1, forum_days) * 86400.0

    bundle: list[dict] = []
    seen_titles: set[str] = set()

    def _add_item(it: dict, kind_label: str) -> None:
        raw_title = str(it.get("original_title") or it.get("title") or "").strip()
        raw_sum = str(it.get("original_summary") or it.get("summary") or "").strip()
        if not raw_title or "暂无" in raw_title or "已自动过滤" in raw_sum or "已严格过滤" in raw_sum:
            return
        key = re.sub(r"\W+", "", raw_title.lower())[:48]
        if not key or key in seen_titles:
            return
        seen_titles.add(key)
        pts = float(it.get("published_ts") or 0.0)
        days_ago = max(0, int((now_ts - pts) / 86400.0)) if pts > 0 else 0
        pub = str(it.get("platform") or it.get("publisher") or kind_label).strip()
        bundle.append(
            {
                "title": raw_title[:220],
                "publisher": f"[{kind_label}·{days_ago}天前·{pub}]",
                "published_at": str(it.get("published_at") or ""),
                "summary": raw_sum[:220],
                "sentiment_hint": str(it.get("sentiment_hint") or "neutral"),
            }
        )

    try:
        news_res = get_symbol_news(symbol, mode=mode, refresh=False, company_name=company_name)
        added_news = 0
        for it in news_res.get("items") or []:
            pts = float(it.get("published_ts") or 0.0)
            if pts > 0 and pts < news_cutoff:
                continue
            before = len(bundle)
            _add_item(it, "新闻")
            if len(bundle) > before:
                added_news += 1
            if added_news >= max_news:
                break
    except Exception:
        pass

    try:
        forum_res = get_symbol_forum(
            symbol,
            mode=mode,
            refresh=False,
            sort="hot",
            company_name=company_name,
            max_age_days=forum_days,
        )
        added_forum = 0
        for it in forum_res.get("items") or []:
            pts = float(it.get("published_ts") or 0.0)
            if pts > 0 and pts < forum_cutoff:
                continue
            before = len(bundle)
            _add_item(it, "投研论坛")
            if len(bundle) > before:
                added_forum += 1
            if added_forum >= max_forum:
                break
    except Exception:
        pass

    return bundle


def get_symbol_forum(
    symbol: str,
    mode: str = "auto",
    refresh: bool = False,
    sort: Literal["hot", "new"] = "hot",
    max_age_days: int = 180,
    company_name: str = "",
) -> dict:
    sym = symbol.strip().upper()
    en_names, zh_names = _extract_brand_aliases(sym, company_name)
    safe_days = min(max(1, max_age_days), 365)
    window_tag = "when:30d" if sort == "new" else "when:180d"
    cache_key = (sym, f"forum_v5_{sort}_{safe_days}")
    now_ts = time.monotonic()
    if not refresh and cache_key in _FEED_CACHE:
        ts, payload = _FEED_CACHE[cache_key]
        if (now_ts - ts) < _CACHE_TTL_SEC:
            return payload

    primary_en = en_names[0] if en_names else sym
    en_term = f'("{primary_en}" OR "{sym} stock" OR "NYSE:{sym}" OR "NASDAQ:{sym}" OR "${sym}")'
    en_finance_term = f'("{primary_en}" OR "{sym} stock" OR "${sym}") (stock OR valuation OR earnings OR thesis OR moat OR dividend OR target OR breakout OR buy OR sell)'
    zh_term = f'("{zh_names[0]}" OR "{primary_en}")' if zh_names else f'("{primary_en}" "{sym}")'
    zh_thesis_term = f"{zh_term} (估值 OR 财报 OR 业绩 OR 评级 OR 目标价 OR 护城河 OR 逻辑 OR 买入 OR 看多 OR 看空 OR 分红 OR 基本面 OR 分析)"

    buckets: list[list[dict]] = []
    if mode in ("auto", "live"):
        with ThreadPoolExecutor(max_workers=9) as pool:
            # Top 5 Global High-Signal Investment Research & Thesis Communities
            f_sa = pool.submit(
                _fetch_google_news_rss,
                f"{en_term} site:seekingalpha.com {window_tag}",
                "Seeking Alpha",
                "en-US",
                "US",
                "US:en",
                12,
                safe_days,
            )
            f_rd = pool.submit(
                _fetch_google_news_rss,
                f"{en_term} (site:reddit.com/r/ValueInvesting OR site:reddit.com/r/SecurityAnalysis OR site:reddit.com/r/stocks OR site:reddit.com/r/investing) {window_tag}",
                "Reddit 投研",
                "en-US",
                "US",
                "US:en",
                12,
                safe_days,
            )
            f_inv = pool.submit(
                _fetch_google_news_rss,
                f"{en_term} site:investing.com/analysis {window_tag}",
                "Investing.com",
                "en-US",
                "US",
                "US:en",
                10,
                safe_days,
            )
            f_fool = pool.submit(
                _fetch_google_news_rss,
                f"{en_term} site:fool.com {window_tag}",
                "Motley Fool",
                "en-US",
                "US",
                "US:en",
                10,
                safe_days,
            )
            f_sub = pool.submit(
                _fetch_google_news_rss,
                f"{en_finance_term} site:substack.com {window_tag}",
                "Substack 专栏",
                "en-US",
                "US",
                "US:en",
                10,
                safe_days,
            )
            # Chinese & Social Communities (strictly filtered for substantive opinions)
            f_xq = pool.submit(
                _fetch_google_news_rss,
                f"{zh_thesis_term} site:xueqiu.com {window_tag}",
                "雪球",
                "zh-CN",
                "CN",
                "CN:zh-Hans",
                10,
                safe_days,
            )
            f_ft = pool.submit(
                _fetch_google_news_rss,
                f"{zh_thesis_term} (site:news.futunn.com OR site:futunn.com/post OR site:futunn.com/community) {window_tag}",
                "富途牛牛",
                "zh-CN",
                "CN",
                "CN:zh-Hans",
                10,
                safe_days,
            )
            f_tg = pool.submit(
                _fetch_google_news_rss,
                f"{zh_thesis_term} site:laohu8.com {window_tag}",
                "老虎社区",
                "zh-CN",
                "CN",
                "CN:zh-Hans",
                10,
                safe_days,
            )
            f_x = pool.submit(
                _fetch_google_news_rss,
                f"{en_finance_term} (site:x.com OR site:twitter.com) {window_tag}",
                "X (Twitter)",
                "en-US",
                "US",
                "US:en",
                10,
                safe_days,
            )
            buckets = [
                f_sa.result(),
                f_rd.result(),
                f_inv.result(),
                f_fool.result(),
                f_sub.result(),
                f_ft.result(),
                f_xq.result(),
                f_tg.result(),
                f_x.result(),
            ]

    # Filter each bucket strictly for BOTH symbol relevance AND substantive content/opinion quality
    filtered_buckets: list[list[dict]] = []
    for b in buckets:
        kept: list[dict] = []
        for it in b:
            if not _is_relevant_to_symbol(it["title"], it.get("summary", ""), sym, en_names, zh_names):
                continue
            if not _is_substantive_forum_post(it["title"], it.get("summary", ""), it.get("platform", ""), sym):
                continue
            enriched = {**it, "quality_score": _score_forum_post_quality(it)}
            kept.append(enriched)
        if sort == "hot":
            kept.sort(key=lambda x: x.get("quality_score", 0.0), reverse=True)
        else:
            kept.sort(key=lambda x: x.get("published_ts", 0.0), reverse=True)
        filtered_buckets.append(kept)

    # Interleave platforms so hot/new results represent quality communities evenly
    raw_items: list[dict] = []
    max_len = max((len(b) for b in filtered_buckets), default=0)
    for i in range(max_len):
        for b in filtered_buckets:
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
    else:
        # For 'hot', keep high-signal quality items at the top while preserving multi-platform diversity
        top_diverse = deduped[:9]
        rest_sorted = sorted(deduped[9:], key=lambda x: x.get("quality_score", 0.0), reverse=True)
        deduped = sorted(top_diverse, key=lambda x: x.get("quality_score", 0.0), reverse=True) + rest_sorted

    if not deduped:
        deduped = [
            {
                "title": f"{primary_en} ({sym}) — 暂无近半年高相关度社区热帖",
                "summary": "已严格过滤同名/子串干扰帖，可点击「前往原帖」直达 Seeking Alpha 标的讨论区。",
                "publisher": "Seeking Alpha",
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


def build_local_filtered_event_bundle(
    symbol: str,
    company_name: str = "",
    mode: str = "auto",
    max_news: int = 6,
    max_forum: int = 4,
    news_days: int = 14,
    forum_days: int = 30,
) -> list[dict]:
    """
    Locally pre-filter 14-day authoritative news (Yahoo/Bloomberg/Reuters/CNBC/WSJ)
    and 30-day substantive Top-5 research forum posts (Seeking Alpha/Reddit/Investing/Motley Fool/Substack)
    before passing compact, deduplicated evidence to the LLM.
    """
    if mode == "synthetic":
        return []

    now_ts = time.time()
    news_cutoff = now_ts - max(1, news_days) * 86400.0
    forum_cutoff = now_ts - max(1, forum_days) * 86400.0

    bundle: list[dict] = []
    seen_titles: set[str] = set()

    def _add_item(it: dict, kind_label: str) -> None:
        raw_title = str(it.get("original_title") or it.get("title") or "").strip()
        raw_sum = str(it.get("original_summary") or it.get("summary") or "").strip()
        if not raw_title or "暂无" in raw_title or "已自动过滤" in raw_sum or "已严格过滤" in raw_sum:
            return
        key = re.sub(r"\W+", "", raw_title.lower())[:48]
        if not key or key in seen_titles:
            return
        seen_titles.add(key)
        pts = float(it.get("published_ts") or 0.0)
        days_ago = max(0, int((now_ts - pts) / 86400.0)) if pts > 0 else 0
        pub = str(it.get("platform") or it.get("publisher") or kind_label).strip()
        bundle.append(
            {
                "title": raw_title[:220],
                "publisher": f"[{kind_label}·{days_ago}天前·{pub}]",
                "published_at": str(it.get("published_at") or ""),
                "summary": raw_sum[:220],
                "sentiment_hint": str(it.get("sentiment_hint") or "neutral"),
            }
        )

    try:
        news_res = get_symbol_news(symbol, mode=mode, refresh=False, company_name=company_name)
        added_news = 0
        for it in news_res.get("items") or []:
            pts = float(it.get("published_ts") or 0.0)
            if pts > 0 and pts < news_cutoff:
                continue
            before = len(bundle)
            _add_item(it, "新闻")
            if len(bundle) > before:
                added_news += 1
            if added_news >= max_news:
                break
    except Exception:
        pass

    try:
        forum_res = get_symbol_forum(
            symbol,
            mode=mode,
            refresh=False,
            sort="hot",
            company_name=company_name,
            max_age_days=forum_days,
        )
        added_forum = 0
        for it in forum_res.get("items") or []:
            pts = float(it.get("published_ts") or 0.0)
            if pts > 0 and pts < forum_cutoff:
                continue
            before = len(bundle)
            _add_item(it, "投研论坛")
            if len(bundle) > before:
                added_forum += 1
            if added_forum >= max_forum:
                break
    except Exception:
        pass

    return bundle
