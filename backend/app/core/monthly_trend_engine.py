from __future__ import annotations

import io
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pandas as pd

from app.core.agent_council import AgentCouncil, TickerAnalysisState
from app.core.alpaca_broker import TradingBroker
from app.core.config_manager import ConfigManager
from app.core.data_loader import NASDAQ100_SP500_STOCKS, MarketDataLoader
from app.core.etf_sleeve import compute_us_market_temperature
from app.core.indicators import build_technical_snapshot
from app.core.intraday_timing import calculate_position_size
from app.core.pattern_matcher import compute_pattern_winrate_guidance, find_similar_patterns
from app.schemas.models import StrategyConfigModel
from app.storage.database import StorageDB

_CONSTITUENT_TTL_SEC = 7 * 86400.0
_EXCLUDE_NOISY = {"SPCX", "BILI", "U", "JD", "PDD", "BABA", "TCEHY", "ARM"}
_CORE_LEADERS = [
    "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "AMD", "AVGO", "NFLX", "TSLA",
    "TSM", "ASML", "ORCL", "CRM", "NOW", "INTU", "PANW", "CSCO", "FTNT", "ANET",
    "JPM", "GS", "V", "MA", "BLK", "ICE", "LLY", "UNH", "ISRG", "COST",
    "WMT", "HD", "MCD", "PG", "DIS", "UBER", "GE", "CAT", "ETN", "LMT", "XOM",
]


def _normalize_ticker(sym: str) -> str:
    return str(sym or "").strip().upper().replace(".", "-")


def fetch_sp500_ndx100_constituents(
    cache_dir: Path,
    mode: str = "auto",
    force_refresh: bool = False,
) -> dict[str, dict[str, Any]]:
    """
    Fetch and cache merged S&P 500 + Nasdaq-100 constituent universe (7-day TTL).
    Returns dict keyed by normalized ticker symbol.
    """
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / "index_constituents.json"

    if mode == "synthetic":
        return {
            sym: {"symbol": sym, "name": sym, "sector": "", "indices": ["SP500"]}
            for sym in NASDAQ100_SP500_STOCKS[:40]
            if sym not in _EXCLUDE_NOISY
        }

    if not force_refresh and cache_file.exists():
        try:
            age = time.time() - cache_file.stat().st_mtime
            if age < _CONSTITUENT_TTL_SEC:
                data = json.loads(cache_file.read_text(encoding="utf-8"))
                items = data.get("items")
                if isinstance(items, dict) and len(items) >= 400:
                    return items
        except Exception:
            pass

    merged: dict[str, dict[str, Any]] = {}
    sp500_count = 0
    ndx100_count = 0

    # 1. S&P 500 constituents
    sp_df = None
    for url in (
        "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv",
        "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
    ):
        try:
            resp = httpx.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=12.0, follow_redirects=True)
            if resp.status_code == 200:
                if url.endswith(".csv"):
                    sp_df = pd.read_csv(io.StringIO(resp.text))
                else:
                    tables = pd.read_html(io.StringIO(resp.text))
                    if tables:
                        sp_df = tables[0]
                if sp_df is not None and len(sp_df) >= 400:
                    break
        except Exception:
            continue

    if sp_df is not None and len(sp_df) > 0:
        sym_col = "Symbol" if "Symbol" in sp_df.columns else sp_df.columns[0]
        name_col = "Security" if "Security" in sp_df.columns else (sp_df.columns[1] if len(sp_df.columns) > 1 else sym_col)
        sec_col = "GICS Sector" if "GICS Sector" in sp_df.columns else (sp_df.columns[2] if len(sp_df.columns) > 2 else None)
        for _, row in sp_df.iterrows():
            sym = _normalize_ticker(row[sym_col])
            if not sym or sym == "NAN":
                continue
            sp500_count += 1
            merged[sym] = {
                "symbol": sym,
                "name": str(row[name_col]) if name_col in row else sym,
                "sector": str(row[sec_col]) if (sec_col and sec_col in row) else "",
                "indices": ["SP500"],
            }

    # 2. Nasdaq-100 constituents
    ndx_syms: list[tuple[str, str, str]] = []
    try:
        resp = httpx.get(
            "https://en.wikipedia.org/wiki/Nasdaq-100",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=12.0,
            follow_redirects=True,
        )
        if resp.status_code == 200:
            tables = pd.read_html(io.StringIO(resp.text))
            for tbl in tables:
                cols = [str(c) for c in tbl.columns]
                t_col = next((c for c in cols if c.lower() in ("ticker", "symbol")), None)
                if t_col and len(tbl) >= 80:
                    c_col = next((c for c in cols if "company" in c.lower() or "security" in c.lower()), None)
                    s_col = next((c for c in cols if "sector" in c.lower() or "industry" in c.lower()), None)
                    for _, row in tbl.iterrows():
                        sym = _normalize_ticker(row[t_col])
                        if sym and sym != "NAN":
                            ndx_syms.append(
                                (
                                    sym,
                                    str(row[c_col]) if c_col else sym,
                                    str(row[s_col]) if s_col else "",
                                )
                            )
                    break
    except Exception:
        pass

    if not ndx_syms:
        ndx_syms = [(s, s, "") for s in NASDAQ100_SP500_STOCKS[:50]]

    for sym, cname, sec in ndx_syms:
        ndx100_count += 1
        if sym in merged:
            if "NDX100" not in merged[sym]["indices"]:
                merged[sym]["indices"].append("NDX100")
        else:
            merged[sym] = {
                "symbol": sym,
                "name": cname,
                "sector": sec,
                "indices": ["NDX100"],
            }

    if not merged:
        for sym in _CORE_LEADERS:
            merged[sym] = {"symbol": sym, "name": sym, "sector": "", "indices": ["SP500"]}

    try:
        cache_file.write_text(
            json.dumps(
                {
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "sp500_count": sp500_count,
                    "ndx100_count": ndx100_count,
                    "total_count": len(merged),
                    "items": merged,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    except Exception:
        pass

    return merged


def compute_completed_monthly_macd(daily_df: pd.DataFrame) -> dict[str, Any]:
    """
    Strictly causal Monthly MACD(12, 26, 9) using completed month-end closes only.
    - A_M3: DIF > DEA OR (DIF > 0 AND hist > prev_hist)
    - B_M4: (DIF > DEA) OR (hist > prev_hist)  [early inflection when green bar shrinks]
    """
    if daily_df is None or len(daily_df) < 100:
        return {"valid": False, "grade": "INSUFFICIENT_HISTORY", "label": "上市不足3年"}

    close = daily_df["close"].astype(float).dropna()
    if len(close) == 0:
        return {"valid": False, "grade": "INSUFFICIENT_HISTORY", "label": "数据为空"}

    m_close = close.resample("ME").last().dropna()
    last_dt = close.index[-1]
    if len(m_close) > 0:
        m_last = m_close.index[-1]
        if m_last.year == last_dt.year and m_last.month == last_dt.month and last_dt.day < 28:
            m_completed = m_close.iloc[:-1]
        else:
            m_completed = m_close
    else:
        m_completed = m_close

    if len(m_completed) < 28:
        return {"valid": False, "grade": "INSUFFICIENT_HISTORY", "label": "上市不足3年"}

    ema12 = m_completed.ewm(span=12, adjust=False).mean()
    ema26 = m_completed.ewm(span=26, adjust=False).mean()
    m_dif = ema12 - ema26
    m_dea = m_dif.ewm(span=9, adjust=False).mean()
    m_hist = m_dif - m_dea

    dif_v = float(m_dif.iloc[-1])
    dea_v = float(m_dea.iloc[-1])
    hist_v = float(m_hist.iloc[-1])
    prev_hist = float(m_hist.iloc[-2])

    is_m3 = (dif_v > dea_v) or (dif_v > 0.0 and hist_v > prev_hist)
    is_m4 = (dif_v > dea_v) or (hist_v > prev_hist)

    if is_m3:
        grade = "A_M3"
        label = "A级(M3标准多头)"
    elif is_m4:
        grade = "B_M4"
        label = "B级(M4绿柱缩短拐点)"
    else:
        grade = "BEAR"
        label = "月线偏空"

    return {
        "valid": True,
        "grade": grade,
        "label": label,
        "dif": round(dif_v, 3),
        "dea": round(dea_v, 3),
        "hist": round(hist_v, 3),
        "prev_hist": round(prev_hist, 3),
        "completed_month": str(m_completed.index[-1])[:7],
    }


def compute_completed_weekly_macd(daily_df: pd.DataFrame) -> dict[str, Any]:
    """
    Strictly causal Weekly MACD(12, 26, 9) using completed week-end (Friday) closes only.
    - A_M3 (W3): DIF > DEA OR (DIF > 0 AND hist > prev_hist)
    - B_M4 (W4): (DIF > DEA) OR (hist > prev_hist)
    """
    if daily_df is None or len(daily_df) < 120:
        return {"valid": False, "grade": "INSUFFICIENT_HISTORY", "label": "上市不足1年"}

    close = daily_df["close"].astype(float).dropna()
    if len(close) == 0:
        return {"valid": False, "grade": "INSUFFICIENT_HISTORY", "label": "数据为空"}

    w_close = close.resample("W-FRI").last().dropna()
    last_dt = close.index[-1]
    if len(w_close) > 0 and last_dt.weekday() < 4:
        w_completed = w_close.iloc[:-1]
    else:
        w_completed = w_close

    if len(w_completed) < 35:
        return {"valid": False, "grade": "INSUFFICIENT_HISTORY", "label": "周线样本不足"}

    ema12 = w_completed.ewm(span=12, adjust=False).mean()
    ema26 = w_completed.ewm(span=26, adjust=False).mean()
    w_dif = ema12 - ema26
    w_dea = w_dif.ewm(span=9, adjust=False).mean()
    w_hist = w_dif - w_dea

    dif_v = float(w_dif.iloc[-1])
    dea_v = float(w_dea.iloc[-1])
    hist_v = float(w_hist.iloc[-1])
    prev_hist = float(w_hist.iloc[-2])

    is_w3 = (dif_v > dea_v) or (dif_v > 0.0 and hist_v > prev_hist)
    is_w4 = (dif_v > dea_v) or (hist_v > prev_hist)

    if is_w3:
        grade = "A_M3"
        label = "A级(W3周线多头)"
    elif is_w4:
        grade = "B_M4"
        label = "B级(W4周线拐点)"
    else:
        grade = "BEAR"
        label = "周线偏空"

    return {
        "valid": True,
        "grade": grade,
        "label": label,
        "dif": round(dif_v, 3),
        "dea": round(dea_v, 3),
        "hist": round(hist_v, 3),
        "prev_hist": round(prev_hist, 3),
        "completed_month": str(w_completed.index[-1])[:10],
    }


def evaluate_daily_ma20_50_entry(
    daily_df: pd.DataFrame,
    spy_ret_126: float,
    monthly_info: dict[str, Any],
    lookback_days: int = 5,
    pullback_window_days: int = 35,
    stop_atr_mult: float = 3.0,
    enable_breakeven_stop: bool = False,
) -> dict[str, Any] | None:
    """
    Evaluate Champion two-mode daily entry after Monthly MACD filter:
    1) Fresh MA20/50 golden cross within `lookback_days` (`comfort_full` / `momentum_half`), or
       `watch_overheated` if extended (`dist20 > 8%` or `RSI14 >= 78`).
    2) Delayed pullback (`delayed_pullback_full`, Champion signal): an overheated golden cross
       occurred `lookback_days..pullback_window_days` ago, MA20 stayed > MA50 since, and today
       pulls back to MA20 (`low <= MA20*1.02`, `close > MA20`, `dist20 <= 5%`, `RSI14 <= 68`).
    """
    if daily_df is None or len(daily_df) < 60:
        return None

    close = daily_df["close"].astype(float)
    high = daily_df["high"].astype(float)
    low = daily_df["low"].astype(float)
    vol = daily_df["volume"].astype(float)

    last_c = float(close.iloc[-1])
    low_now = float(low.iloc[-1])
    ma20 = close.rolling(20).mean()
    ma50 = close.rolling(50).mean()
    ma200 = close.rolling(200, min_periods=50).mean()

    if not (pd.notna(ma20.iloc[-1]) and pd.notna(ma50.iloc[-1])):
        return None

    ma20_now = float(ma20.iloc[-1])
    ma50_now = float(ma50.iloc[-1])
    ma200_now = float(ma200.iloc[-1]) if pd.notna(ma200.iloc[-1]) else ma50_now

    # Must currently hold MA20 > MA50 and close > MA20
    if not (ma20_now > ma50_now and last_c > ma20_now):
        return None

    # ATR(14) & RSI(14) across series so we can inspect historical cross bar too
    tr = pd.concat(
        [
            high - low,
            (high - close.shift(1)).abs(),
            (low - close.shift(1)).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr14 = float(tr.ewm(alpha=1.0 / 14.0, min_periods=1, adjust=False).mean().iloc[-1])

    delta = close.diff()
    rs_g = delta.clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    rs_l = (-delta).clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean().replace(0.0, np.nan)
    rsi_series = (100.0 - 100.0 / (1.0 + rs_g / rs_l)).fillna(50.0)
    rsi14 = float(rsi_series.iloc[-1])

    # Find latest golden cross within pullback_window_days
    cross_idx = None
    search_window = max(lookback_days, pullback_window_days)
    start_k = max(51, len(close) - max(1, search_window) - 1)
    for k in range(start_k, len(close)):
        if ma20.iloc[k - 1] <= ma50.iloc[k - 1] and ma20.iloc[k] > ma50.iloc[k]:
            cross_idx = k
    if cross_idx is None:
        return None

    days_since_cross = (len(close) - 1) - cross_idx
    # MA20 must have stayed above MA50 continuously since the golden cross
    if not bool((ma20.iloc[cross_idx:] > ma50.iloc[cross_idx:]).all()):
        return None

    cross_ma20 = float(ma20.iloc[cross_idx])
    cross_dist20 = float(close.iloc[cross_idx]) / max(cross_ma20, 1e-6) - 1.0
    cross_rsi = float(rsi_series.iloc[cross_idx])
    cross_was_overheated = (cross_dist20 > 0.08) or (cross_rsi >= 78.0)

    vol_ma20 = float(vol.tail(20).mean())
    vol_ratio = float(vol.iloc[-1] / max(vol_ma20, 1.0))
    adv_usd = float((close * vol).tail(20).mean())
    dist20 = (last_c / max(ma20_now, 1e-6)) - 1.0

    if days_since_cross < max(1, lookback_days):
        if vol_ratio < 0.8:
            return None
        if dist20 <= 0.05 and rsi14 < 72.0:
            entry_tier = "comfort_full"
            tier_label = "舒适区(标准满仓)"
            signal_group = "buy_golden_cross"
            size_scale = 1.0
        elif dist20 <= 0.08 and rsi14 < 78.0:
            entry_tier = "momentum_half"
            tier_label = "强动量区(先半仓)"
            signal_group = "buy_golden_cross"
            size_scale = 0.5
        else:
            entry_tier = "overheated_wait"
            tier_label = "过热待回踩(盯盘)"
            signal_group = "watch_overheated"
            size_scale = 0.0
    elif days_since_cross <= pullback_window_days and cross_was_overheated:
        # Champion delayed pullback trigger: low touches within +2% of MA20, close > MA20, dist20 <= 5%, RSI <= 68
        if low_now <= ma20_now * 1.02 and last_c > ma20_now and dist20 <= 0.05 and rsi14 <= 68.0:
            entry_tier = "delayed_pullback_full"
            tier_label = "过热后回踩企稳(🏆冠军买点)"
            signal_group = "buy_delayed_pullback"
            size_scale = 1.0
        elif dist20 > 0.05 or rsi14 > 68.0:
            entry_tier = "overheated_wait"
            tier_label = "过热待回踩(盯盘中)"
            signal_group = "watch_overheated"
            size_scale = 0.0
        else:
            return None
    else:
        return None

    init_stop = round(max(0.01, last_c - stop_atr_mult * atr14), 2)
    stop_pct = round(init_stop / max(last_c, 1e-6) - 1.0, 4)
    one_r = round(max(last_c - init_stop, 0.01), 2)
    be_price = round(last_c + 2.0 * one_r, 2)
    ret_126 = float(last_c / float(close.iloc[-127]) - 1.0) if len(close) > 127 else 0.0
    rs_6m = round(ret_126 - spy_ret_126, 4)

    return {
        "cross_date": str(close.index[cross_idx])[:10],
        "days_since_cross": int(days_since_cross),
        "cross_was_overheated": bool(cross_was_overheated),
        "signal_group": signal_group,
        "close": round(last_c, 2),
        "ma20": round(ma20_now, 2),
        "ma50": round(ma50_now, 2),
        "ma200": round(ma200_now, 2),
        "above_ma200": bool(last_c > ma200_now),
        "dist_to_ma20_pct": round(dist20, 4),
        "rsi14": round(rsi14, 1),
        "atr14": round(atr14, 2),
        "vol_ratio_20d": round(vol_ratio, 2),
        "adv_usd_m": round(adv_usd / 1e6, 1),
        "ret_6m_pct": round(ret_126, 4),
        "rs_6m_pct": rs_6m,
        "entry_tier": entry_tier,
        "tier_label": tier_label,
        "size_scale": size_scale,
        "initial_stop_price": init_stop,
        "stop_atr_mult": round(float(stop_atr_mult), 2),
        "stop_pct": stop_pct,
        "one_r": one_r,
        "breakeven_enabled": bool(enable_breakeven_stop),
        "breakeven_trigger_price": be_price,
        "high_volatility_warning": abs(stop_pct) > 0.08,
        "pullback_buy_zone": f"${round(ma20_now * 1.00, 2):.2f} ~ ${round(ma20_now * 1.04, 2):.2f}",
        "monthly_grade": monthly_info.get("grade"),
        "monthly_label": monthly_info.get("label"),
        "monthly_macd": {
            "dif": monthly_info.get("dif"),
            "dea": monthly_info.get("dea"),
            "hist": monthly_info.get("hist"),
            "prev_hist": monthly_info.get("prev_hist"),
            "completed_month": monthly_info.get("completed_month"),
        },
    }


def _build_track_entry_payload(
    daily_df: pd.DataFrame,
    spy_ret_126: float,
    monthly_info: dict[str, Any],
    signal_group: str,
    entry_tier: str,
    tier_label: str,
    size_scale: float = 1.0,
    stop_atr_mult: float = 3.0,
    enable_breakeven_stop: bool = False,
) -> dict[str, Any]:
    """Build standardized match dict for B1/O1 entry tracks with configurable ATR stop."""
    close = daily_df["close"].astype(float)
    high = daily_df["high"].astype(float)
    low = daily_df["low"].astype(float)
    vol = daily_df["volume"].astype(float)

    last_c = float(close.iloc[-1])
    ma20_now = float(close.rolling(20, min_periods=1).mean().iloc[-1])
    ma50_now = float(close.rolling(50, min_periods=1).mean().iloc[-1])
    ma200_now = float(close.rolling(200, min_periods=50).mean().iloc[-1])

    tr = pd.concat(
        [high - low, (high - close.shift(1)).abs(), (low - close.shift(1)).abs()],
        axis=1,
    ).max(axis=1)
    atr14 = max(float(tr.ewm(alpha=1.0 / 14.0, min_periods=1, adjust=False).mean().iloc[-1]), last_c * 0.005)

    delta = close.diff()
    rs_g = delta.clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    rs_l = (-delta).clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean().replace(0.0, np.nan)
    rsi14 = float((100.0 - 100.0 / (1.0 + rs_g / rs_l)).fillna(50.0).iloc[-1])

    vol_ma20 = float(vol.tail(20).mean())
    vol_ratio = float(vol.iloc[-1] / max(vol_ma20, 1.0))
    adv_usd = float((close * vol).tail(20).mean())
    dist20 = (last_c / max(ma20_now, 1e-6)) - 1.0

    init_stop = round(max(0.01, last_c - stop_atr_mult * atr14), 2)
    stop_pct = round(init_stop / max(last_c, 1e-6) - 1.0, 4)
    one_r = round(max(last_c - init_stop, 0.01), 2)
    be_price = round(last_c + 2.0 * one_r, 2)
    ret_126 = float(last_c / float(close.iloc[-127]) - 1.0) if len(close) > 127 else 0.0
    rs_6m = round(ret_126 - spy_ret_126, 4)

    return {
        "cross_date": str(close.index[-1])[:10],
        "days_since_cross": 0,
        "cross_was_overheated": False,
        "signal_group": signal_group,
        "close": round(last_c, 2),
        "ma20": round(ma20_now, 2),
        "ma50": round(ma50_now, 2),
        "ma200": round(ma200_now, 2),
        "above_ma200": bool(last_c > ma200_now),
        "dist_to_ma20_pct": round(dist20, 4),
        "rsi14": round(rsi14, 1),
        "atr14": round(atr14, 2),
        "vol_ratio_20d": round(vol_ratio, 2),
        "adv_usd_m": round(adv_usd / 1e6, 1),
        "ret_6m_pct": round(ret_126, 4),
        "rs_6m_pct": rs_6m,
        "entry_tier": entry_tier,
        "tier_label": tier_label,
        "size_scale": size_scale,
        "initial_stop_price": init_stop,
        "stop_atr_mult": round(float(stop_atr_mult), 2),
        "stop_pct": stop_pct,
        "one_r": one_r,
        "breakeven_enabled": bool(enable_breakeven_stop),
        "breakeven_trigger_price": be_price,
        "high_volatility_warning": abs(stop_pct) > 0.08,
        "pullback_buy_zone": f"${round(last_c * 0.99, 2):.2f} ~ ${round(last_c * 1.02, 2):.2f}",
        "monthly_grade": monthly_info.get("grade"),
        "monthly_label": monthly_info.get("label"),
        "monthly_macd": {
            "dif": monthly_info.get("dif"),
            "dea": monthly_info.get("dea"),
            "hist": monthly_info.get("hist"),
            "prev_hist": monthly_info.get("prev_hist"),
            "completed_month": monthly_info.get("completed_month"),
        },
    }


def evaluate_bb_squeeze_breakout_entry(
    daily_df: pd.DataFrame,
    spy_ret_126: float,
    monthly_info: dict[str, Any],
    stop_atr_mult: float = 3.0,
    enable_breakeven_stop: bool = False,
) -> dict[str, Any] | None:
    """
    Track B1: Bollinger Squeeze (width <= 120d 40th pct) + High-Volume 20-Day High Breakout.
    Requires A_M3 monthly grade, Close > MA50, vol_ratio >= 1.2, dist_to_ma20 <= 7%.
    """
    if monthly_info.get("grade") != "A_M3" or daily_df is None or len(daily_df) < 130:
        return None
    close = daily_df["close"].astype(float)
    high = daily_df["high"].astype(float)
    vol = daily_df["volume"].astype(float)

    last_c = float(close.iloc[-1])
    ma20 = close.rolling(20, min_periods=20).mean()
    ma50 = close.rolling(50, min_periods=50).mean()
    ma20_now = float(ma20.iloc[-1])
    ma50_now = float(ma50.iloc[-1])
    if not (pd.notna(ma20_now) and pd.notna(ma50_now) and last_c > ma50_now):
        return None

    std20 = close.rolling(20, min_periods=20).std()
    bb_width = (4.0 * std20) / ma20.replace(0.0, np.nan)
    bb_q40 = bb_width.rolling(120, min_periods=40).quantile(0.40)
    prev_high20 = high.shift(1).rolling(20, min_periods=20).max()

    bw_now = float(bb_width.iloc[-1]) if pd.notna(bb_width.iloc[-1]) else np.nan
    bq_now = float(bb_q40.iloc[-1]) if pd.notna(bb_q40.iloc[-1]) else np.nan
    ph20_now = float(prev_high20.iloc[-1]) if pd.notna(prev_high20.iloc[-1]) else np.nan
    if np.isnan(bw_now) or np.isnan(bq_now) or np.isnan(ph20_now):
        return None

    vol_ma20 = float(vol.tail(20).mean())
    vol_ratio = float(vol.iloc[-1] / max(vol_ma20, 1.0))
    dist20 = (last_c / max(ma20_now, 1e-6)) - 1.0

    if not (bw_now <= bq_now and last_c > ph20_now and vol_ratio >= 1.2 and dist20 <= 0.07):
        return None

    return _build_track_entry_payload(
        daily_df,
        spy_ret_126=spy_ret_126,
        monthly_info=monthly_info,
        signal_group="buy_bb_breakout",
        entry_tier="bb_squeeze_breakout",
        tier_label="布林收口突破20新高(B1)",
        size_scale=1.0,
        stop_atr_mult=stop_atr_mult,
        enable_breakeven_stop=enable_breakeven_stop,
    )


def evaluate_obos_oversold_entry(
    daily_df: pd.DataFrame,
    spy_ret_126: float,
    monthly_info: dict[str, Any],
    o1_size_scale: float = 0.60,
    stop_atr_mult: float = 3.0,
    enable_breakeven_stop: bool = False,
) -> dict[str, Any] | None:
    """
    Track O1: OBOS 55d oversold rebound (obos_trend crosses above 20 and Close > MA10) under A_M3.
    Uses conservative initial sizing (default 0.6x) for counter-trend bounce entries; scale up via pyramiding once above MA20.
    """
    if monthly_info.get("grade") != "A_M3" or daily_df is None or len(daily_df) < 60:
        return None
    close = daily_df["close"].astype(float)
    high = daily_df["high"].astype(float)
    low = daily_df["low"].astype(float)

    low55 = low.rolling(55, min_periods=1).min()
    high55 = high.rolling(55, min_periods=1).max()
    pos55 = (100.0 * (close - low55) / (high55 - low55).replace(0.0, np.nan)).fillna(50.0)
    obos_trend = pos55.ewm(alpha=1.0 / 3.0, adjust=False).mean()
    ma10 = close.rolling(10, min_periods=1).mean()

    if not (float(obos_trend.iloc[-1]) > 20.0 and float(obos_trend.iloc[-2]) <= 20.0 and float(close.iloc[-1]) > float(ma10.iloc[-1])):
        return None

    return _build_track_entry_payload(
        daily_df,
        spy_ret_126=spy_ret_126,
        monthly_info=monthly_info,
        signal_group="buy_obos_oversold",
        entry_tier="obos_oversold_bounce",
        tier_label=f"OBOS超卖黄金坑(O1·{o1_size_scale:.1f}x首仓)",
        size_scale=round(float(o1_size_scale), 2),
        stop_atr_mult=stop_atr_mult,
        enable_breakeven_stop=enable_breakeven_stop,
    )


def _normalize_yf_df(raw_df: pd.DataFrame) -> pd.DataFrame:
    df = raw_df.copy()
    rename_map = {c: str(c).strip().lower() for c in df.columns}
    df = df.rename(columns=rename_map)
    for col in ("open", "high", "low", "close", "volume"):
        if col not in df.columns:
            return pd.DataFrame()
    df = df[["open", "high", "low", "close", "volume"]].dropna(subset=["close", "high", "low", "volume"])
    if isinstance(df.index, pd.DatetimeIndex) and df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df


def classify_macro_regime(
    spy_close: float,
    spy_ma50: float,
    spy_ma200: float,
) -> dict[str, Any]:
    """
    Strict 3-tier macro regime classification aligned with etf_sleeve.diagnose_market_regime:
    - bull: SPY > MA50 and MA50 >= MA200 -> 1.0x sizing, B_M4 allowed
    - bear: SPY <= MA200 -> 0.5x sizing, B_M4 blocked
    - neutral: SPY > MA200 but not strict bull -> 0.75x sizing, B_M4 blocked
    """
    if spy_close > spy_ma50 and spy_ma50 >= spy_ma200:
        return {
            "regime": "bull",
            "regime_scale": 1.0,
            "allow_m4": True,
            "allowed_tracks": ["Base", "B1", "O1"],
            "macro_warning": "",
        }
    if spy_close <= spy_ma200:
        return {
            "regime": "bear",
            "regime_scale": 0.5,
            "allow_m4": False,
            "allowed_tracks": ["O1"],
            "macro_warning": (
                f"熊市防御：SPY (${spy_close:.2f}) ≤ MA200 (${spy_ma200:.2f})，"
                "已自动屏蔽 B 级(M4) 与负期望 Base/B1 轨，仅放行 O1 超卖反弹半仓(0.5x，最多4仓)，其余闲置资金停泊 SGOV。"
            ),
        }
    return {
        "regime": "neutral",
        "regime_scale": 0.75,
        "allow_m4": False,
        "allowed_tracks": ["B1", "O1"],
        "macro_warning": (
            f"中性震荡：SPY (${spy_close:.2f}) 高于 MA200 (${spy_ma200:.2f}) 但未形成严格多头排列 (MA50 ${spy_ma50:.2f})，"
            "已自动屏蔽 B 级(M4) 与震荡负期望 Base 轨，仅放行 B1 布林突破 + O1 超卖反弹(缩仓 0.75x)，闲置资金停泊 SGOV。"
        ),
    }


def compute_sensitive_market_risk(
    spy_df: pd.DataFrame,
    vix_df: pd.DataFrame | None,
    df_map: dict[str, pd.DataFrame],
) -> dict[str, Any]:
    """Compute sensitive market-level early warning indicators (VIX, EMA20, 20d DD, distribution days, breadth)."""
    close = spy_df["close"].astype(float)
    vol = spy_df["volume"].astype(float) if "volume" in spy_df.columns else pd.Series(0.0, index=spy_df.index)
    spy_last = float(close.iloc[-1])
    ema20 = float(close.ewm(span=20, adjust=False).mean().iloc[-1])
    spy_below_ema20 = bool(spy_last < ema20)
    spy_ret_5d = float(spy_last / float(close.iloc[-6]) - 1.0) if len(close) >= 6 else 0.0
    high20 = float(close.tail(20).max()) if len(close) > 0 else spy_last
    spy_dd_20d = float(spy_last / max(high20, 1e-6) - 1.0)

    # Distribution days in last 10 sessions: daily_ret <= -0.5% on higher volume
    dist_days = 0
    if len(close) >= 11 and len(vol) >= 11:
        rets = close.pct_change()
        prev_v = vol.shift(1)
        tail_ret = rets.iloc[-10:]
        tail_vol = vol.iloc[-10:]
        tail_prev_vol = prev_v.iloc[-10:]
        dist_days = int(((tail_ret <= -0.005) & (tail_vol > tail_prev_vol)).sum())

    vix_close: float | None = None
    vix_5d_chg: float | None = None
    if vix_df is not None and len(vix_df) >= 2:
        vc = vix_df["close"].astype(float).dropna()
        if len(vc) >= 1:
            vix_close = round(float(vc.iloc[-1]), 2)
        if len(vc) >= 6 and float(vc.iloc[-6]) > 0:
            vix_5d_chg = round(float(vc.iloc[-1]) / float(vc.iloc[-6]) - 1.0, 4)

    above_20 = 0
    above_50 = 0
    sample_n = 0
    for df in df_map.values():
        if df is None or len(df) < 50:
            continue
        c = df["close"].astype(float)
        lc = float(c.iloc[-1])
        m20 = float(c.rolling(20).mean().iloc[-1])
        m50 = float(c.rolling(50).mean().iloc[-1])
        sample_n += 1
        if lc > m20:
            above_20 += 1
        if lc > m50:
            above_50 += 1

    breadth_20 = round(above_20 / sample_n, 4) if sample_n > 0 else 1.0
    breadth_50 = round(above_50 / sample_n, 4) if sample_n > 0 else 1.0

    alerts: list[str] = []
    high_cnt = 0
    warn_cnt = 0

    if vix_close is not None:
        if vix_close >= 25.0:
            alerts.append(f"VIX恐慌高位({vix_close:.1f})")
            high_cnt += 1
        elif vix_close >= 20.0:
            alerts.append(f"VIX升温({vix_close:.1f})")
            warn_cnt += 1
    if vix_5d_chg is not None and vix_5d_chg >= 0.25:
        alerts.append(f"VIX 5日飙升 +{vix_5d_chg * 100:.0f}%")
        high_cnt += 1

    if spy_dd_20d <= -0.07:
        alerts.append(f"SPY 20日回撤 {spy_dd_20d * 100:.1f}%")
        high_cnt += 1
    elif spy_dd_20d <= -0.04:
        alerts.append(f"SPY 20日回撤 {spy_dd_20d * 100:.1f}%")
        warn_cnt += 1

    if spy_below_ema20 and spy_ret_5d <= -0.03:
        alerts.append(f"SPY破EMA20且5日急跌 {spy_ret_5d * 100:.1f}%")
        warn_cnt += 1

    if dist_days >= 4:
        alerts.append(f"10日内出现{dist_days}个放量派发日")
        high_cnt += 1
    elif dist_days >= 3:
        alerts.append(f"10日内出现{dist_days}个放量派发日")
        warn_cnt += 1

    if sample_n >= 10:
        if breadth_20 < 0.40:
            alerts.append(f"市场MA20宽度偏弱({breadth_20:.0%})")
            warn_cnt += 1
        if breadth_50 < 0.45:
            alerts.append(f"市场MA50宽度偏弱({breadth_50:.0%})")
            warn_cnt += 1

    level = "high" if (high_cnt >= 1 or warn_cnt >= 3) else ("elevated" if warn_cnt >= 1 else "low")
    return {
        "level": level,
        "alerts": alerts,
        "vix_close": vix_close,
        "vix_5d_chg_pct": vix_5d_chg,
        "spy_below_ema20": spy_below_ema20,
        "spy_ret_5d": round(spy_ret_5d, 4),
        "spy_dd_20d": round(spy_dd_20d, 4),
        "distribution_days_10d": dist_days,
        "breadth_above_ma20_pct": breadth_20,
        "breadth_above_ma50_pct": breadth_50,
        "breadth_sample_size": sample_n,
    }


def resolve_dynamic_exposure_cap(
    macro_regime: str,
    market_risk_level: str,
    base_cap: float = 0.70,
    bull_cap: float = 0.90,
) -> float:
    """Relax exposure up to 90% in strict bull + low risk; throttle back to 70% or 50% on sensitive risk."""
    if macro_regime == "bull":
        if market_risk_level == "low":
            return round(max(base_cap, bull_cap), 2)
        if market_risk_level == "elevated":
            return round(base_cap, 2)
        return round(min(base_cap, 0.50), 2)
    if macro_regime == "neutral":
        return round(min(base_cap, 0.50) if market_risk_level == "high" else base_cap, 2)
    return round(min(base_cap, 0.50), 2)


def summarize_thermometer_context(temp_data: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize ETF market thermometer output into a compact context for stock ranking & rotation."""
    if not temp_data:
        return {
            "available": False,
            "sentiment_temp": 50.0,
            "erp_temp": 50.0,
            "rate_hike": False,
            "temp_zone": "neutral",
            "temp_label": "温度计中性 (50°C)",
            "replacement_spread_threshold": 15.0,
        }
    sent = float(temp_data.get("us_market_temp", temp_data.get("sentiment_temp", 50.0)))
    erp_t = float(temp_data.get("erp_temp", 50.0))
    rate_hike = bool(temp_data.get("rate_hike_trend", temp_data.get("rate_hike", False)))

    if sent >= 72.0 and erp_t >= 65.0:
        zone, label, spread = "overheated_expensive", f"过热偏贵 ({sent:.0f}°C / ERP {erp_t:.0f}°C)", 20.0
    elif sent >= 72.0:
        zone, label, spread = "overheated", f"情绪偏热 ({sent:.0f}°C)", 20.0
    elif sent < 35.0 and erp_t < 40.0:
        zone, label, spread = "golden_fear", f"黄金恐慌区 ({sent:.0f}°C / ERP {erp_t:.0f}°C)", 12.0
    elif sent < 35.0:
        zone, label, spread = "fear", f"情绪恐慌 ({sent:.0f}°C)", 12.0
    elif erp_t >= 65.0:
        zone, label, spread = "expensive", f"估值偏贵 (ERP {erp_t:.0f}°C)", 17.0
    else:
        zone, label, spread = "neutral", f"舒适中性 ({sent:.0f}°C / ERP {erp_t:.0f}°C)", 15.0

    return {
        "available": True,
        "sentiment_temp": round(sent, 1),
        "erp_temp": round(erp_t, 1),
        "rate_hike": rate_hike,
        "temp_zone": zone,
        "temp_label": label,
        "replacement_spread_threshold": spread,
    }


def compute_volume_price_health(
    df: pd.DataFrame | None,
    signal_group: str = "buy_delayed_pullback",
) -> dict[str, Any]:
    """
    Deterministic 0-10 volume-price health score verified in 15y A/B backtest (+0.15 PF, +1.32% CAGR):
    - Base pullback: rewards low-volume dry-up pullback, penalizes heavy down-bar distribution.
    - B1 breakout: rewards strong volume expansion (>=1.5x) closing in upper bar range.
    - O1 oversold bounce: rewards volume-backed up-bar reversal, penalizes low-volume dead-cat bounce.
    - Common chip health: 20d up-day/down-day volume ratio & 10d OBV slope.
    """
    if df is None or len(df) < 25:
        return {
            "score": 5.0,
            "vol_ratio_20d": 1.0,
            "up_down_vol_ratio": 1.0,
            "obv_slope_10d": 0.0,
            "label": "量价中性",
        }

    c = df["close"].astype(float)
    o = df["open"].astype(float)
    h = df["high"].astype(float)
    l = df["low"].astype(float)
    v = df["volume"].astype(float)

    vol_ma20 = float(v.tail(20).mean())
    vr = float(v.iloc[-1]) / max(vol_ma20, 1.0)
    is_up_bar = float(c.iloc[-1]) >= float(o.iloc[-1])
    bar_rng = max(float(h.iloc[-1]) - float(l.iloc[-1]), 1e-6)
    bar_pos = (float(c.iloc[-1]) - float(l.iloc[-1])) / bar_rng

    up_v = float(v.tail(20).where(c.tail(20) >= o.tail(20), 0.0).mean())
    dn_v = float(v.tail(20).where(c.tail(20) < o.tail(20), 0.0).mean())
    ud_ratio = min(5.0, max(0.2, up_v / max(dn_v, 1.0))) if dn_v > 0 else 1.5

    direction = np.sign(c.diff().fillna(0.0))
    obv = (direction * v).cumsum()
    obv_base = abs(float(obv.iloc[-11])) if len(obv) >= 11 else 0.0
    obv_slope = ((float(obv.iloc[-1]) - float(obv.iloc[-11])) / obv_base) if obv_base > 1e-6 else 0.0

    score = 5.0
    if signal_group in ("buy_delayed_pullback", "buy_golden_cross"):
        if vr <= 0.95:
            score += 2.5
        elif vr >= 1.6 and not is_up_bar:
            score -= 3.0
    elif signal_group == "buy_bb_breakout":
        if vr >= 1.5 and bar_pos >= 0.55:
            score += 3.0
        elif vr >= 1.2:
            score += 1.5
    elif signal_group == "buy_obos_oversold":
        if vr >= 1.2 and is_up_bar:
            score += 3.0
        elif vr < 0.75:
            score -= 2.5

    if ud_ratio >= 1.15:
        score += 1.5
    elif ud_ratio < 0.85:
        score -= 1.5
    if obv_slope > 0.0:
        score += 1.0
    elif obv_slope < -0.05:
        score -= 1.0

    final_score = round(min(10.0, max(0.0, score)), 1)
    if final_score >= 7.5:
        label = "量价健康"
    elif final_score <= 3.5:
        label = "量价偏弱"
    else:
        label = "量价中性"

    return {
        "score": final_score,
        "vol_ratio_20d": round(vr, 2),
        "up_down_vol_ratio": round(ud_ratio, 2),
        "obv_slope_10d": round(obv_slope, 4),
        "label": label,
    }


def compute_candidate_opportunity_score(
    cand: dict[str, Any],
    winrate_guidance: dict[str, Any] | None,
    sector_info: dict[str, Any] | None,
    temp_ctx: dict[str, Any] | None,
    volume_price: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute a deterministic 0-100 'best-of-the-best' opportunity score (Agent 30 + Pattern 25 + RS 20 + VolPrice 10 + Risk/Temp 15)."""
    agent_comp = float(cand.get("agent_composite_score") or 0.0)
    agent_pts = min(30.0, max(0.0, (agent_comp + 1.0) / 4.0 * 30.0))

    pat_score = float((winrate_guidance or {}).get("score") or 50.0)
    pattern_pts = min(25.0, max(0.0, pat_score / 100.0 * 25.0))

    rs_6m = float(cand.get("rs_6m_pct") or 0.0)
    rs_pts = min(20.0, max(0.0, (rs_6m + 0.10) / 0.60 * 20.0))

    vp_pts = min(10.0, max(0.0, float((volume_price or {}).get("score") if volume_price is not None else 5.0)))

    risk_sector_pts = 15.0
    stop_pct = float(cand.get("stop_pct") or 0.0)
    if stop_pct > 0.08:
        risk_sector_pts -= 4.0
    elif stop_pct > 0.06:
        risk_sector_pts -= 2.0

    stock_lvl = str((cand.get("stock_risk") or {}).get("level") or "low")
    if stock_lvl == "high":
        risk_sector_pts -= 6.0
    elif stock_lvl == "elevated":
        risk_sector_pts -= 3.0

    is_weak_sec = bool((sector_info or {}).get("is_weak"))
    if is_weak_sec:
        risk_sector_pts -= 4.0

    t_ctx = temp_ctx or {}
    sent = float(t_ctx.get("sentiment_temp", 50.0))
    rate_hike = bool(t_ctx.get("rate_hike", False))
    dist20 = float(cand.get("dist_to_ma20_pct") or 0.0)
    if sent >= 72.0 and dist20 > 0.05:
        risk_sector_pts -= 4.0
    elif sent < 35.0 and cand.get("signal_group") == "buy_obos_oversold":
        risk_sector_pts += 3.0
    if rate_hike and is_weak_sec:
        risk_sector_pts -= 2.0

    risk_sector_pts = min(15.0, max(0.0, risk_sector_pts))
    total = round(min(100.0, max(0.0, agent_pts + pattern_pts + rs_pts + vp_pts + risk_sector_pts)), 1)
    return {
        "score": total,
        "breakdown": {
            "agent_pts": round(agent_pts, 1),
            "pattern_pts": round(pattern_pts, 1),
            "rs_pts": round(rs_pts, 1),
            "volume_price_pts": round(vp_pts, 1),
            "risk_sector_pts": round(risk_sector_pts, 1),
        },
    }


def evaluate_holdings_and_replacements(
    open_positions: list[Any],
    df_map: dict[str, pd.DataFrame],
    constituents: dict[str, dict[str, Any]],
    sector_risk: dict[str, Any],
    spy_ret_20d: float,
    candidates: list[dict[str, Any]],
    macro_regime: str,
    temp_ctx: dict[str, Any],
    slot_caps: dict[str, int] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Evaluate open holdings health (0-100) and propose manual-confirm replacement pairs
    when position slots are constrained and a candidate has a significantly higher score.
    """
    caps = slot_caps or {"bull": 6, "neutral": 5, "bear": 4}
    max_positions = int(caps.get(macro_regime, 6 if macro_regime == "bull" else (5 if macro_regime == "neutral" else 4)))
    open_count = len(open_positions)
    remaining_slots = max(0, max_positions - open_count)

    held_syms = {str(getattr(p, "symbol", "")).upper() for p in open_positions}
    buy_groups = {"buy_delayed_pullback", "buy_bb_breakout", "buy_obos_oversold", "buy_golden_cross"}
    ranked_buyables = sorted(
        [
            c
            for c in candidates
            if c.get("signal_group") in buy_groups and c.get("agent_gate_passed") and c.get("symbol") not in held_syms
        ],
        key=lambda x: (-(x.get("opportunity_score") or 0.0), -(x.get("rs_6m_pct") or 0.0)),
    )
    for rank_idx, c in enumerate(ranked_buyables, start=1):
        c["selection_rank"] = rank_idx
        c["is_top_pick"] = rank_idx <= remaining_slots if remaining_slots > 0 else False

    holdings_health: list[dict[str, Any]] = []
    sent = float(temp_ctx.get("sentiment_temp", 50.0))
    rate_hike = bool(temp_ctx.get("rate_hike", False))

    for p in open_positions:
        sym = str(getattr(p, "symbol", "")).upper()
        df = df_map.get(sym)
        entry_p = float(getattr(p, "avg_entry_price", 0.0) or 0.0)
        cur_p = float(getattr(p, "current_price", 0.0) or 0.0)
        pnl_pct = (cur_p / entry_p - 1.0) if entry_p > 0 and cur_p > 0 else 0.0

        sec = str((constituents.get(sym) or {}).get("sector") or "Other").strip() or "Other"
        sec_info = (sector_risk.get("sectors") or {}).get(sec)
        is_weak_sec = bool((sec_info or {}).get("is_weak"))

        weak_reasons: list[str] = []
        trend_pts = 17.5
        rs_20d = 0.0
        stock_lvl = "low"
        ma20_val = cur_p

        if df is not None and len(df) >= 50:
            c_s = df["close"].astype(float)
            lc = float(c_s.iloc[-1])
            ma20_val = float(c_s.rolling(20).mean().iloc[-1])
            ma50_val = float(c_s.rolling(50).mean().iloc[-1])
            trend_pts = (20.0 if lc > ma20_val else 0.0) + (15.0 if ma20_val > ma50_val else 0.0)
            if lc <= ma20_val:
                weak_reasons.append(f"跌破 MA20 (${ma20_val:.2f})")
            if ma20_val <= ma50_val:
                weak_reasons.append("MA20 弱于 MA50")

            ret_20d = float(lc / float(c_s.iloc[-21]) - 1.0) if len(c_s) >= 21 else 0.0
            rs_20d = ret_20d - spy_ret_20d
            if rs_20d < -0.02:
                weak_reasons.append(f"20日跑输 SPY {rs_20d * 100:+.1f}%")

            s_risk = compute_stock_risk_alerts(df, spy_ret_20d=spy_ret_20d, sector_info=sec_info)
            stock_lvl = str(s_risk.get("level") or "low")
            if stock_lvl != "low" and s_risk.get("alerts"):
                weak_reasons.extend(s_risk["alerts"][:2])

        rs_pts = min(25.0, max(0.0, (rs_20d + 0.08) / 0.16 * 25.0))
        pnl_pts = min(25.0, max(0.0, (pnl_pct + 0.08) / 0.23 * 25.0))

        risk_sector_pts = 15.0
        if stock_lvl == "high":
            risk_sector_pts -= 7.0
        elif stock_lvl == "elevated":
            risk_sector_pts -= 3.0
        if is_weak_sec:
            risk_sector_pts -= 4.0
            weak_reasons.append(f"所属行业转弱 ({sec})")
        if sent >= 72.0 and stock_lvl != "low":
            risk_sector_pts -= 3.0
        if rate_hike and is_weak_sec:
            risk_sector_pts -= 2.0
        risk_sector_pts = max(0.0, risk_sector_pts)

        health_score = round(min(100.0, max(0.0, trend_pts + rs_pts + pnl_pts + risk_sector_pts)), 1)
        is_weak = health_score < 55.0 or (cur_p > 0 and cur_p <= ma20_val and rs_20d < -0.02)

        holdings_health.append(
            {
                "symbol": sym,
                "sector": sec,
                "qty": int(getattr(p, "qty", 0)),
                "current_price": round(cur_p, 2),
                "pnl_pct": round(pnl_pct, 4),
                "rs_20d_vs_spy": round(rs_20d, 4),
                "health_score": health_score,
                "is_weak": is_weak,
                "weak_reasons": weak_reasons[:4],
                "stock_risk_level": stock_lvl,
            }
        )

    holdings_health.sort(key=lambda h: h["health_score"])

    spread_thresh = float(temp_ctx.get("replacement_spread_threshold", 15.0))
    replacements: list[dict[str, Any]] = []
    if open_count >= max_positions or remaining_slots <= 1:
        weak_holdings = [h for h in holdings_health if h["is_weak"]]
        used_cands: set[str] = set()
        for h in weak_holdings:
            for c in ranked_buyables:
                csym = c["symbol"]
                if csym in used_cands:
                    continue
                c_score = float(c.get("opportunity_score") or 0.0)
                spread = round(c_score - h["health_score"], 1)
                if spread >= spread_thresh:
                    used_cands.add(csym)
                    wg = c.get("winrate_guidance") or {}
                    replacements.append(
                        {
                            "sell_symbol": h["symbol"],
                            "sell_health_score": h["health_score"],
                            "sell_pnl_pct": h["pnl_pct"],
                            "sell_reasons": h["weak_reasons"],
                            "buy_symbol": csym,
                            "buy_opportunity_score": c_score,
                            "buy_winrate_score": wg.get("score"),
                            "buy_position_label": wg.get("position_label", "标准仓"),
                            "buy_signal_label": c.get("tier_label", c.get("signal_group")),
                            "score_spread": spread,
                            "spread_threshold": spread_thresh,
                            "thermometer_note": f"ETF 温度计: {temp_ctx.get('temp_label', '中性')}（置换分差门槛 {spread_thresh:.0f} 分）",
                            "requires_manual_confirm": True,
                        }
                    )
                    break

    slot_budget = {
        "max_positions": max_positions,
        "open_positions_count": open_count,
        "remaining_slots": remaining_slots,
        "buyable_candidates_count": len(ranked_buyables),
    }
    return slot_budget, holdings_health, replacements


def compute_sector_risk_map(
    df_map: dict[str, pd.DataFrame],
    constituents: dict[str, dict[str, Any]],
    spy_ret_5d: float,
    open_positions: list[Any] | None = None,
    max_sector_weight: float = 0.30,
    max_positions_per_sector: int = 2,
) -> dict[str, Any]:
    """Aggregate 5d relative strength, MA20 breadth, and portfolio concentration by GICS sector."""
    buckets: dict[str, list[tuple[float, bool]]] = {}
    for sym, df in df_map.items():
        if df is None or len(df) < 20:
            continue
        sec = str((constituents.get(sym) or {}).get("sector") or "Other").strip() or "Other"
        c = df["close"].astype(float)
        lc = float(c.iloc[-1])
        ret5 = float(lc / float(c.iloc[-6]) - 1.0) if len(c) >= 6 and float(c.iloc[-6]) > 0 else 0.0
        ma20 = float(c.rolling(20).mean().iloc[-1])
        buckets.setdefault(sec, []).append((ret5, lc > ma20))

    sectors: dict[str, dict[str, Any]] = {}
    weak_sectors: list[str] = []
    alerts: list[str] = []

    for sec, rows in sorted(buckets.items()):
        if len(rows) < 2:
            continue
        avg_ret5 = float(np.mean([r[0] for r in rows]))
        rs5 = avg_ret5 - spy_ret_5d
        breadth20 = float(np.mean([1.0 if r[1] else 0.0 for r in rows]))
        is_weak = (rs5 < -0.025) or (breadth20 < 0.40)
        sectors[sec] = {
            "count": len(rows),
            "avg_ret_5d": round(avg_ret5, 4),
            "rs_5d_vs_spy": round(rs5, 4),
            "breadth_ma20_pct": round(breadth20, 4),
            "is_weak": is_weak,
        }
        if is_weak:
            weak_sectors.append(sec)
            alerts.append(f"行业转弱: {sec} (5日超额 {rs5 * 100:+.1f}% · MA20宽度 {breadth20:.0%})")

    concentrated_sectors: list[str] = []
    if open_positions:
        total_val = sum(float(getattr(p, "qty", 0) * getattr(p, "current_price", 0)) for p in open_positions)
        sec_counts: dict[str, int] = {}
        sec_vals: dict[str, float] = {}
        for p in open_positions:
            psym = str(getattr(p, "symbol", "")).upper()
            psec = str((constituents.get(psym) or {}).get("sector") or "Other").strip() or "Other"
            sec_counts[psec] = sec_counts.get(psec, 0) + 1
            sec_vals[psec] = sec_vals.get(psec, 0.0) + float(getattr(p, "qty", 0) * getattr(p, "current_price", 0))
        for sec, cnt in sec_counts.items():
            wt = sec_vals[sec] / total_val if total_val > 0 else 0.0
            if cnt >= max_positions_per_sector or wt >= max_sector_weight:
                concentrated_sectors.append(sec)
                alerts.append(f"持仓行业集中: {sec} ({cnt}只 · 占比 {wt:.0%} · 上限 {max_sector_weight:.0%})")

    return {
        "sectors": sectors,
        "weak_sectors": weak_sectors,
        "concentrated_sectors": concentrated_sectors,
        "alerts": alerts,
    }


def compute_stock_risk_alerts(
    df: pd.DataFrame,
    spy_ret_20d: float,
    days_to_earnings: int | None = None,
    sector_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute sensitive stock-level risk alerts (distribution bar, ATR spike, overheat, RS fade, earnings)."""
    if df is None or len(df) < 25:
        return {"level": "low", "alerts": [], "atr_pct": 0.0, "ret_5d_pct": 0.0, "rs_20d_pct": 0.0}

    close = df["close"].astype(float)
    open_s = df["open"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    vol = df["volume"].astype(float)

    lc = float(close.iloc[-1])
    lo = float(open_s.iloc[-1])
    lh = float(high.iloc[-1])
    ll = float(low.iloc[-1])

    ma20 = float(close.rolling(20).mean().iloc[-1])
    dist20 = lc / max(ma20, 1e-6) - 1.0
    vol_ma20 = float(vol.tail(20).mean())
    vol_ratio = float(vol.iloc[-1]) / max(vol_ma20, 1.0)

    tr = pd.concat(
        [high - low, (high - close.shift(1)).abs(), (low - close.shift(1)).abs()],
        axis=1,
    ).max(axis=1)
    atr14 = float(tr.ewm(alpha=1.0 / 14.0, min_periods=1, adjust=False).mean().iloc[-1])
    atr5 = float(tr.tail(5).mean())
    atr20 = float(tr.tail(20).mean())
    atr_pct = atr14 / max(lc, 1e-6)

    delta = close.diff()
    rs_g = delta.clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    rs_l = (-delta).clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean().replace(0.0, np.nan)
    rsi14 = float((100.0 - 100.0 / (1.0 + rs_g / rs_l)).fillna(50.0).iloc[-1])

    ret_5d = float(lc / float(close.iloc[-6]) - 1.0) if len(close) >= 6 else 0.0
    ret_20d = float(lc / float(close.iloc[-21]) - 1.0) if len(close) >= 21 else 0.0
    rs_20d = ret_20d - spy_ret_20d

    alerts: list[str] = []
    high_cnt = 0
    warn_cnt = 0

    bar_pos = (lc - ll) / max(lh - ll, 1e-6)
    if vol_ratio >= 1.8 and (lc < lo or bar_pos < 0.5):
        alerts.append("放量滞涨/派发")
        warn_cnt += 1
    if atr_pct > 0.04:
        alerts.append(f"高波动(ATR {atr_pct * 100:.1f}%)")
        warn_cnt += 1
    if atr20 > 0 and (atr5 / atr20) >= 1.30:
        alerts.append("短期波动骤增")
        warn_cnt += 1
    if dist20 > 0.08 or rsi14 >= 75.0 or ret_5d >= 0.12:
        alerts.append("短线过热")
        warn_cnt += 1
    if rs_20d < -0.05:
        alerts.append("20日相对大盘失速")
        warn_cnt += 1
    if days_to_earnings is not None:
        if days_to_earnings <= 3:
            alerts.append("财报≤3天禁开仓")
            high_cnt += 1
        elif days_to_earnings <= 7:
            alerts.append(f"临近财报({days_to_earnings}天)")
            warn_cnt += 1
    if sector_info and sector_info.get("is_weak"):
        alerts.append("所属行业转弱")
        warn_cnt += 1

    level = "high" if (high_cnt >= 1 or warn_cnt >= 3) else ("elevated" if warn_cnt >= 1 else "low")
    return {
        "level": level,
        "alerts": alerts,
        "atr_pct": round(atr_pct, 4),
        "ret_5d_pct": round(ret_5d, 4),
        "rs_20d_pct": round(rs_20d, 4),
    }


async def scan_sp500_ndx100_monthly_trend(
    loader: MarketDataLoader,
    council: AgentCouncil,
    broker: TradingBroker,
    cfg: StrategyConfigModel,
    db: StorageDB,
    lookback_days: int = 5,
    allow_m4: bool = True,
    min_market_cap_b: float = 5.0,
    min_adv_m: float = 50.0,
    max_agent_evals: int = 15,
    min_composite_score: float = 1.0,
    pullback_window_days: int = 35,
    max_pool_agent_evals: int = 25,
) -> dict[str, Any]:
    """
    Champion Two-Stage Unified Screener (S&P 500 + Nasdaq-100):
    - Regime Switch: When SPY <= MA200, auto-blocks B_M4 (negative expectancy PF 0.73)
      and applies 0.5x regime sizing to A_M3 leaders.
    - Step 1 (Good-Stock Pool): Monthly MACD + Daily uptrend (Close>MA50, MA20>MA50) + 4-School Agent gate.
    - Step 2 (Actionable Timing): Fresh Golden Cross (<= lookback_days) + Champion Delayed Pullback
      (overheated GC within 35d pulling back to MA20) + Overheated Watchlist.
    """
    spy_df = loader.load_daily_ohlcv(cfg.universe.benchmark, years=5)
    spy_close = spy_df["close"].astype(float)
    spy_last = float(spy_close.iloc[-1])
    spy_ma50 = float(spy_close.rolling(50, min_periods=1).mean().iloc[-1])
    spy_ma200 = float(spy_close.rolling(200, min_periods=1).mean().iloc[-1])
    spy_above_ma200 = bool(spy_last > spy_ma200)
    spy_ret_5d = float(spy_last / float(spy_close.iloc[-6]) - 1.0) if len(spy_close) >= 6 else 0.0
    spy_ret_20d = float(spy_last / float(spy_close.iloc[-21]) - 1.0) if len(spy_close) >= 21 else 0.0
    spy_ret_126 = float(spy_last / float(spy_close.iloc[-127]) - 1.0) if len(spy_close) > 127 else 0.0

    macro = classify_macro_regime(spy_last, spy_ma50, spy_ma200)
    macro_regime = str(macro["regime"])
    tracks_cfg = getattr(cfg, "champion_tracks", None)
    user_tracks = list(tracks_cfg.enabled_tracks) if tracks_cfg else ["Base", "B1", "O1"]
    enforce_gating = bool(tracks_cfg.enforce_macro_track_gating) if tracks_cfg else True
    macro_macd_tf = str(getattr(tracks_cfg, "macro_macd_timeframe", "monthly") or "monthly")
    min_pat_score = float(getattr(tracks_cfg, "min_pattern_winrate_score", 0.0) or 0.0)
    o1_size_scale = float(getattr(tracks_cfg, "o1_initial_size_scale", 0.60) or 0.60)
    require_ma50_gt_ma200 = bool(getattr(tracks_cfg, "require_ma50_gt_ma200", True))
    rs_top_pct = float(getattr(tracks_cfg, "rs_top_pct", 0.15) or 0.15)
    stop_atr_mult = float(getattr(tracks_cfg, "stop_atr_mult", 3.0) or 3.0)
    enable_breakeven_stop = bool(getattr(tracks_cfg, "enable_breakeven_stop", False))
    idle_cash_mode = str(getattr(tracks_cfg, "idle_cash_mode", "spy_bull_only") or "spy_bull_only")
    slot_caps = {
        "bull": min(int(getattr(tracks_cfg, "slot_cap_bull", 6) or 6), cfg.risk_execution.max_open_positions),
        "neutral": min(int(getattr(tracks_cfg, "slot_cap_neutral", 5) or 5), cfg.risk_execution.max_open_positions),
        "bear": min(int(getattr(tracks_cfg, "slot_cap_bear", 4) or 4), cfg.risk_execution.max_open_positions),
    }
    allowed_tracks = [t for t in user_tracks if t in macro["allowed_tracks"]] if enforce_gating else user_tracks
    m4_blocked_by_bear_market = bool((not macro["allow_m4"]) and allow_m4)
    effective_allow_m4 = bool(allow_m4 and macro["allow_m4"])
    regime_scale = float(macro["regime_scale"])

    constituents = fetch_sp500_ndx100_constituents(loader.cache_dir, mode=loader.mode)
    tickers = sorted(t for t in constituents.keys() if t not in _EXCLUDE_NOISY)

    df_map: dict[str, pd.DataFrame] = {}
    if loader.mode == "synthetic":
        for sym in cfg.universe.stocks:
            if sym in _EXCLUDE_NOISY:
                continue
            try:
                df_map[sym] = loader.load_daily_ohlcv(sym, years=5)
            except Exception:
                continue
        tickers = list(df_map.keys())
    else:
        import yfinance as yf

        batch_size = 100
        for b_idx in range(0, len(tickers), batch_size):
            batch = tickers[b_idx : b_idx + batch_size]
            try:
                raw = yf.download(
                    batch,
                    period="5y",
                    interval="1d",
                    auto_adjust=True,
                    group_by="ticker",
                    threads=True,
                    progress=False,
                )
            except Exception:
                continue
            for sym in batch:
                try:
                    sub = raw[sym] if isinstance(raw.columns, pd.MultiIndex) else raw
                    norm = _normalize_yf_df(sub)
                    if len(norm) >= 400:
                        df_map[sym] = norm
                except Exception:
                    continue

    vix_df: pd.DataFrame | None = None
    if loader.mode != "synthetic":
        try:
            vix_df = loader.load_daily_ohlcv("^VIX", years=1, allow_stale=True)
        except Exception:
            vix_df = None

    market_risk = compute_sensitive_market_risk(spy_df, vix_df, df_map)
    qqq_df = tnx_df = tlt_df = None
    if loader.mode != "synthetic":
        try:
            qqq_df = loader.load_daily_ohlcv("QQQ", years=10, allow_stale=True)
        except Exception:
            qqq_df = None
        try:
            tnx_df = loader.load_daily_ohlcv("^TNX", years=10, allow_stale=True)
        except Exception:
            tnx_df = None
        try:
            tlt_df = loader.load_daily_ohlcv("TLT", years=10, allow_stale=True)
        except Exception:
            tlt_df = None
    try:
        raw_temp = compute_us_market_temperature(
            spy_df,
            qqq_df=qqq_df,
            vix_df=vix_df,
            tnx_df=tnx_df,
            tlt_df=tlt_df,
            window_years=10 if loader.mode != "synthetic" else 2,
        )
    except Exception:
        raw_temp = None
    temp_ctx = summarize_thermometer_context(raw_temp)
    open_positions = broker.list_positions()
    sector_risk = compute_sector_risk_map(
        df_map,
        constituents,
        spy_ret_5d,
        open_positions,
        max_sector_weight=float(getattr(cfg.risk_execution, "max_sector_exposure_pct", 0.30) or 0.30),
        max_positions_per_sector=int(getattr(cfg.risk_execution, "max_positions_per_sector", 2) or 2),
    )
    effective_max_exposure_pct = resolve_dynamic_exposure_cap(
        macro_regime=macro_regime,
        market_risk_level=market_risk["level"],
        base_cap=cfg.risk_execution.max_total_exposure_pct,
        bull_cap=0.90,
    )
    effective_risk_cfg = cfg.risk_execution.model_copy(
        update={"max_total_exposure_pct": effective_max_exposure_pct}
    )

    raw_pool: dict[str, tuple[dict[str, Any], pd.DataFrame]] = {}
    raw_matches: list[tuple[dict[str, Any], pd.DataFrame]] = []

    # Precompute cross-sectional 6M RS cutoff across L0-liquid universe (strictly causal)
    rs_cutoff: float | None = None
    if 0.0 < rs_top_pct < 1.0:
        valid_rs_vals: list[float] = []
        for _sym, _df in df_map.items():
            if len(_df) < 200:
                continue
            _c = _df["close"].astype(float)
            _v = _df["volume"].astype(float)
            _lc = float(_c.iloc[-1])
            _adv = float((_c * _v).tail(20).mean())
            if _adv >= min_adv_m * 1e6 and _lc >= cfg.liquidity_filters.min_price_usd:
                _r126 = float(_lc / float(_c.iloc[-127]) - 1.0)
                valid_rs_vals.append(_r126 - spy_ret_126)
        if len(valid_rs_vals) >= 20:
            rs_cutoff = float(np.quantile(valid_rs_vals, 1.0 - rs_top_pct))

    for sym, df in df_map.items():
        if len(df) < 400:
            continue
        close_s = df["close"].astype(float)
        vol_s = df["volume"].astype(float)
        last_c = float(close_s.iloc[-1])
        adv_usd = float((close_s * vol_s).tail(20).mean())
        if adv_usd < min_adv_m * 1e6 or last_c < cfg.liquidity_filters.min_price_usd:
            continue

        ma20_now = float(close_s.rolling(20).mean().iloc[-1])
        ma50_now = float(close_s.rolling(50).mean().iloc[-1])
        ma200_now = float(close_s.rolling(200, min_periods=200).mean().iloc[-1])
        if require_ma50_gt_ma200 and (np.isnan(ma200_now) or not (ma50_now > ma200_now and last_c > ma200_now)):
            continue

        ret_126 = float(last_c / float(close_s.iloc[-127]) - 1.0) if len(close_s) > 127 else 0.0
        rs_6m = round(ret_126 - spy_ret_126, 4)
        if rs_cutoff is not None and rs_6m < rs_cutoff:
            continue

        m_info = (
            compute_completed_weekly_macd(df)
            if macro_macd_tf == "weekly"
            else compute_completed_monthly_macd(df)
        )
        if not m_info.get("valid"):
            continue
        grade = m_info["grade"]
        if grade == "BEAR":
            continue
        if grade == "B_M4" and not effective_allow_m4:
            continue

        dist20 = (last_c / max(ma20_now, 1e-6)) - 1.0
        c_meta = constituents.get(sym, {"name": sym, "sector": "", "indices": ["SP500"]})

        # Step 1 Pool candidate: Monthly MACD passed + daily bullish structure (Close > MA50 and MA20 > MA50)
        if last_c > ma50_now and ma20_now > ma50_now:
            pool_item = {
                "symbol": sym,
                "name": c_meta.get("name", sym),
                "sector": c_meta.get("sector", ""),
                "indices": c_meta.get("indices", ["SP500"]),
                "close": round(last_c, 2),
                "ma20": round(ma20_now, 2),
                "ma50": round(ma50_now, 2),
                "dist_to_ma20_pct": round(dist20, 4),
                "adv_usd_m": round(adv_usd / 1e6, 1),
                "rs_6m_pct": rs_6m,
                "monthly_grade": grade,
                "monthly_label": m_info.get("label"),
                "in_user_pool": sym in cfg.universe.stocks,
            }
            raw_pool[sym] = (pool_item, df)

        # Step 2 Timing match: Regime-Gated Three-Track Fusion (bull: Base+B1+O1, neutral: B1+O1, bear: O1)
        cand = None
        if "Base" in allowed_tracks:
            cand = evaluate_daily_ma20_50_entry(
                df,
                spy_ret_126=spy_ret_126,
                monthly_info=m_info,
                lookback_days=lookback_days,
                pullback_window_days=pullback_window_days,
                stop_atr_mult=stop_atr_mult,
                enable_breakeven_stop=enable_breakeven_stop,
            )
        if cand is None and "B1" in allowed_tracks:
            cand = evaluate_bb_squeeze_breakout_entry(
                df,
                spy_ret_126=spy_ret_126,
                monthly_info=m_info,
                stop_atr_mult=stop_atr_mult,
                enable_breakeven_stop=enable_breakeven_stop,
            )
        if cand is None and "O1" in allowed_tracks:
            cand = evaluate_obos_oversold_entry(
                df,
                spy_ret_126=spy_ret_126,
                monthly_info=m_info,
                o1_size_scale=o1_size_scale,
                stop_atr_mult=stop_atr_mult,
                enable_breakeven_stop=enable_breakeven_stop,
            )
        if cand is not None:
            cand["symbol"] = sym
            cand["name"] = c_meta.get("name", sym)
            cand["sector"] = c_meta.get("sector", "")
            cand["indices"] = c_meta.get("indices", ["SP500"])
            cand["in_user_pool"] = sym in cfg.universe.stocks
            raw_matches.append((cand, df))

    # Helper: market cap enrichment (>= $5B filter)
    mcap_cache: dict[str, float | None] = {}

    def _get_mcap_b(sym: str, df: pd.DataFrame) -> float | None:
        if sym in mcap_cache:
            return mcap_cache[sym]
        meta = loader.load_metadata(sym, "stock", df)
        mcap_usd = meta.market_cap_usd
        if (mcap_usd is None or mcap_usd <= 0) and loader.mode != "synthetic":
            try:
                import yfinance as yf

                fi = yf.Ticker(sym).fast_info
                mcap_usd = float(getattr(fi, "market_cap", 0) or 0) or None
            except Exception:
                pass
        if mcap_usd is not None and mcap_usd > 0 and mcap_usd < min_market_cap_b * 1e9:
            mcap_cache[sym] = -1.0  # rejected
            return -1.0
        val = round((mcap_usd or 0.0) / 1e9, 1)
        mcap_cache[sym] = val
        return val

    # Shared 4-School Agent Council evaluation cache (each symbol evaluated at most once)
    eval_cache: dict[str, dict[str, Any]] = {}

    async def _eval_symbol(
        sym: str,
        df: pd.DataFrame,
        m_grade: str,
        signal_track: str | None = None,
    ) -> dict[str, Any]:
        cache_key = f"{sym}:{signal_track or ''}"
        if cache_key in eval_cache:
            return eval_cache[cache_key]
        meta = loader.load_metadata(sym, "stock", df)
        snap = build_technical_snapshot(sym, df, cfg.indicator_filters, benchmark_df=spy_df)
        try:
            pm = find_similar_patterns(sym, df, cfg.pattern_matching.model_copy(update={"use_dtw_rerank": False}))
        except Exception:
            pm = find_similar_patterns(
                sym, df, cfg.pattern_matching.model_copy(update={"use_dtw_rerank": False, "window_days": 15})
            )
        news = loader.load_news_events(sym, "stock")
        open_gap_pct: float | None = None
        if len(df) >= 2 and float(df["close"].iloc[-2]) > 0:
            open_gap_pct = (float(df["open"].iloc[-1]) / float(df["close"].iloc[-2])) - 1.0
        close_pos: float | None = None
        low_vs_ma20_pct: float | None = None
        if len(df) >= 1:
            bar_h = float(df["high"].iloc[-1])
            bar_l = float(df["low"].iloc[-1])
            bar_c = float(df["close"].iloc[-1])
            close_pos = max(0.0, min(1.0, (bar_c - bar_l) / (bar_h - bar_l))) if bar_h > bar_l else 0.5
            if len(df) >= 20:
                ma20_v = float(df["close"].astype(float).tail(20).mean())
                if ma20_v > 0:
                    low_vs_ma20_pct = (bar_l / ma20_v) - 1.0
        state = TickerAnalysisState(
            sym,
            meta,
            snap,
            pm,
            news,
            cfg.agent_council,
            signal_track=signal_track,
            open_gap_pct=open_gap_pct,
            close_pos=close_pos,
            low_vs_ma20_pct=low_vs_ma20_pct,
        )
        dec = await council.evaluate_ticker(state)
        min_score = min_composite_score if m_grade == "A_M3" else max(2.0, min_composite_score)
        gate_passed = (not dec.veto_reason) and (dec.composite_score >= min_score)
        v_map = {v.agent_name: v.score for v in dec.verdicts}
        res = {
            "composite_score": dec.composite_score,
            "consensus_label": dec.consensus_label,
            "veto_reason": dec.veto_reason,
            "gate_passed": gate_passed,
            "agent_scores": {
                "trend_momentum": v_map.get("trend_momentum", 0.0),
                "value_fundamental": v_map.get("value_fundamental", 0.0),
                "event_catalyst": v_map.get("event_catalyst", 0.0),
                "risk_contrarian": v_map.get("risk_contrarian", 0.0),
            },
            "verdicts": [
                {"agent_name": v.agent_name, "score": v.score, "stance": v.stance, "risks": v.key_risks[:4]}
                for v in dec.verdicts
            ],
        }
        eval_cache[cache_key] = res
        return res

    # Shortlist Step 1 pool (always include Step 2 match symbols + top RS6M A_M3/B_M4 pool leaders)
    match_syms = {cand["symbol"] for cand, _ in raw_matches}
    pool_sorted = sorted(
        raw_pool.values(),
        key=lambda pair: (
            0 if pair[0]["symbol"] in match_syms else 1,
            0 if pair[0]["monthly_grade"] == "A_M3" else 1,
            -pair[0]["rs_6m_pct"],
        ),
    )
    pool_shortlist = pool_sorted[: max(max_pool_agent_evals, len(match_syms))]

    match_by_sym = {cand["symbol"]: cand for cand, _ in raw_matches}
    good_stocks: list[dict[str, Any]] = []
    synthetic_fallback_pool: list[dict[str, Any]] = []

    for p_item, df in pool_shortlist:
        sym = p_item["symbol"]
        mcap_b = _get_mcap_b(sym, df)
        if mcap_b is not None and mcap_b < 0:
            continue
        p_item["market_cap_b"] = mcap_b or 0.0
        m_cand_pool = match_by_sym.get(sym)
        pool_sg = (m_cand_pool or {}).get("signal_group")
        pool_track = (
            "B1"
            if pool_sg == "buy_bb_breakout"
            else (
                "O1"
                if pool_sg == "buy_obos_oversold"
                else ("Base" if pool_sg in ("buy_delayed_pullback", "buy_golden_cross") else None)
            )
        )
        ev = await _eval_symbol(sym, df, p_item["monthly_grade"], signal_track=pool_track)
        p_item["agent_composite_score"] = ev["composite_score"]
        p_item["agent_consensus"] = ev["consensus_label"]
        p_item["agent_veto_reason"] = ev["veto_reason"]
        p_item["agent_gate_passed"] = ev["gate_passed"]
        p_item["agent_scores"] = ev["agent_scores"]
        p_sec = str(p_item.get("sector") or "Other")
        p_meta = loader.get_cached_metadata_fast(sym)
        p_item["stock_risk"] = compute_stock_risk_alerts(
            df,
            spy_ret_20d=spy_ret_20d,
            days_to_earnings=p_meta.days_to_earnings if p_meta else None,
            sector_info=sector_risk["sectors"].get(p_sec),
        )
        m_cand = match_by_sym.get(sym)
        if m_cand is not None:
            p_item["timing_status"] = m_cand["signal_group"]
            p_item["timing_label"] = m_cand["tier_label"]
        else:
            p_item["timing_status"] = "in_uptrend_hold"
            p_item["timing_label"] = "多头趋势盯盘中"
        if ev["gate_passed"]:
            good_stocks.append(p_item)
        else:
            synthetic_fallback_pool.append(p_item)

    if not good_stocks and loader.mode == "synthetic" and synthetic_fallback_pool:
        good_stocks = synthetic_fallback_pool[:10]

    good_stocks.sort(
        key=lambda x: (
            0 if str(x.get("timing_status", "")).startswith("buy_") else (1 if x.get("timing_status") == "watch_overheated" else 2),
            -(x.get("agent_composite_score") or 0.0),
            -(x.get("rs_6m_pct") or 0.0),
        )
    )

    # Filter and enrich Step 2 matches
    filtered_matches: list[tuple[dict[str, Any], pd.DataFrame]] = []
    for cand, df in raw_matches:
        sym = cand["symbol"]
        mcap_b = _get_mcap_b(sym, df)
        if mcap_b is not None and mcap_b < 0:
            continue
        cand["market_cap_b"] = mcap_b or 0.0
        filtered_matches.append((cand, df))

    # Prioritize Delayed Pullback > B1 BB Breakout > O1 OBOS Oversold > Fresh Golden Cross > Overheated Watchlist
    group_prio = {
        "buy_delayed_pullback": 0,
        "buy_bb_breakout": 1,
        "buy_obos_oversold": 2,
        "buy_golden_cross": 3,
        "watch_overheated": 4,
    }
    filtered_matches.sort(
        key=lambda pair: (
            group_prio.get(pair[0]["signal_group"], 3),
            0 if pair[0]["monthly_grade"] == "A_M3" else 1,
            -pair[0]["rs_6m_pct"],
        )
    )

    risk_status = broker.get_risk_status(effective_risk_cfg)
    current_invested = sum(p.qty * p.current_price for p in open_positions)

    final_items: list[dict[str, Any]] = []
    for idx, (cand, df) in enumerate(filtered_matches):
        sym = cand["symbol"]
        sig_group = cand.get("signal_group")
        sig_track = "B1" if sig_group == "buy_bb_breakout" else ("O1" if sig_group == "buy_obos_oversold" else "Base")
        if idx < max_agent_evals or f"{sym}:{sig_track}" in eval_cache:
            ev = await _eval_symbol(sym, df, cand["monthly_grade"], signal_track=sig_track)
            cand["agent_composite_score"] = ev["composite_score"]
            cand["agent_consensus"] = ev["consensus_label"]
            cand["agent_veto_reason"] = ev["veto_reason"]
            cand["agent_gate_passed"] = ev["gate_passed"]
            cand["agent_scores"] = ev["agent_scores"]
            cand["agent_verdicts"] = ev["verdicts"]
        else:
            cand["agent_composite_score"] = None
            cand["agent_consensus"] = "not_evaluated"
            cand["agent_veto_reason"] = None
            cand["agent_gate_passed"] = False
            cand["agent_scores"] = {}
            cand["agent_verdicts"] = []

        c_sec = str(cand.get("sector") or "Other")
        c_meta = loader.get_cached_metadata_fast(sym)
        cand["stock_risk"] = compute_stock_risk_alerts(
            df,
            spy_ret_20d=spy_ret_20d,
            days_to_earnings=c_meta.days_to_earnings if c_meta else None,
            sector_info=sector_risk["sectors"].get(c_sec),
        )

        base_shares, _, _ = calculate_position_size(
            equity=risk_status.equity,
            entry_price=cand["close"],
            initial_stop_price=cand["initial_stop_price"],
            risk_cfg=effective_risk_cfg,
            current_invested_value=current_invested,
        )
        wg: dict[str, Any] | None = None
        try:
            pat_res = find_similar_patterns(sym, df, cfg.pattern_matching)
            wg = compute_pattern_winrate_guidance(pat_res)
        except Exception:
            wg = None

        vp_health = compute_volume_price_health(df, signal_group=str(cand.get("signal_group") or "buy_delayed_pullback"))
        opp = compute_candidate_opportunity_score(
            cand=cand,
            winrate_guidance=wg,
            sector_info=sector_risk["sectors"].get(c_sec),
            temp_ctx=temp_ctx,
            volume_price=vp_health,
        )
        cand["volume_price_health"] = vp_health
        cand["winrate_guidance"] = wg
        cand["opportunity_score"] = opp["score"]
        cand["opportunity_breakdown"] = opp["breakdown"]

        pat_score_val = float((wg or {}).get("score") or 0.0)
        pat_filtered = bool(min_pat_score > 0.0 and pat_score_val < min_pat_score)
        cand["pattern_score_filtered"] = pat_filtered
        if pat_filtered:
            cand["agent_gate_passed"] = False
            cand["agent_veto_reason"] = f"相似K线胜率评分 {pat_score_val:.1f} < 门槛 {min_pat_score:.0f}"

        pat_scale = float((wg or {}).get("position_scale") if wg is not None else 1.0)
        effective_scale = float(cand["size_scale"]) * regime_scale * pat_scale
        scaled_shares = (
            int(base_shares * effective_scale)
            if (cand["agent_gate_passed"] and effective_scale > 0 and not pat_filtered)
            else 0
        )
        cand["macro_regime"] = macro_regime
        cand["regime_scale"] = regime_scale
        cand["pattern_position_scale"] = pat_scale
        cand["suggested_shares"] = scaled_shares
        cand["suggested_position_usd"] = round(scaled_shares * cand["close"], 2)
        final_items.append(cand)

    slot_budget, holdings_health, replacement_suggestions = evaluate_holdings_and_replacements(
        open_positions=open_positions,
        df_map=df_map,
        constituents=constituents,
        sector_risk=sector_risk,
        spy_ret_20d=spy_ret_20d,
        candidates=final_items,
        macro_regime=macro_regime,
        temp_ctx=temp_ctx,
        slot_caps=slot_caps,
    )

    buy_delayed_pullback = sorted(
        [x for x in final_items if x.get("signal_group") == "buy_delayed_pullback"],
        key=lambda x: -(x.get("opportunity_score") or 0.0),
    )
    buy_bb_breakout = sorted(
        [x for x in final_items if x.get("signal_group") == "buy_bb_breakout"],
        key=lambda x: -(x.get("opportunity_score") or 0.0),
    )
    buy_obos_oversold = sorted(
        [x for x in final_items if x.get("signal_group") == "buy_obos_oversold"],
        key=lambda x: -(x.get("opportunity_score") or 0.0),
    )
    buy_golden_cross = sorted(
        [x for x in final_items if x.get("signal_group") == "buy_golden_cross"],
        key=lambda x: -(x.get("opportunity_score") or 0.0),
    )
    watch_overheated = sorted(
        [x for x in final_items if x.get("signal_group") == "watch_overheated"],
        key=lambda x: -(x.get("opportunity_score") or 0.0),
    )

    cur_exp_pct = round(current_invested / max(risk_status.equity, 1.0), 4)
    deployable_usd = round(max(0.0, risk_status.equity * effective_max_exposure_pct - current_invested), 2)
    idle_cash_usd = round(max(0.0, risk_status.equity - current_invested), 2)
    t_avail = bool(temp_ctx.get("available"))
    t_sent = float(temp_ctx.get("sentiment_temp", 50.0))
    t_erp = float(temp_ctx.get("erp_temp", 50.0))
    t_label = str(temp_ctx.get("temp_label") or "温度计中性")
    t_overheated = t_avail and (t_sent >= 72.0 or t_erp >= 75.0)
    t_fear = t_avail and t_sent < 35.0

    if idle_cash_mode == "spy_bull_only" and spy_above_ma200:
        if t_overheated:
            idle_target_sym = "SPY/SGOV分批"
            temp_note = f"美股双温度计偏热（{t_label}，情绪 {t_sent:.0f}°C / ERP {t_erp:.0f}°C），闲置资金建议 SPY 与 SGOV 分批/半仓停泊，避免高位追满（仅提醒，不自动下单）。"
        elif t_fear:
            idle_target_sym = "SPY"
            temp_note = f"美股双温度计偏低（{t_label}，情绪 {t_sent:.0f}°C），大盘仍在 MA200 上方，闲置资金建议优先停泊 SPY 吃贝塔（仅提醒，不自动下单）。"
        else:
            idle_target_sym = "SPY"
            temp_note = f"大盘高于 MA200 且温度计{t_label}（{t_sent:.0f}°C），闲置资金建议停泊 SPY 消除现金拖累（仅提醒，不自动下单）。"
    else:
        idle_target_sym = "SGOV"
        temp_note = f"当前温度计{t_label}（{t_sent:.0f}°C），大盘未站稳 MA200 或处于防御模式，闲置现金建议停泊 SGOV 防御（仅提醒，不自动下单）。"

    if macro_regime == "bull" and market_risk["level"] == "low":
        idle_guidance = (
            f"严格牛市且大盘低风险：总仓位上限放宽至 {effective_max_exposure_pct:.0%}（剩余个股可配额度 ${deployable_usd:,.0f}）。{temp_note}"
        )
    elif market_risk["level"] in ("elevated", "high"):
        idle_guidance = (
            f"敏感风险预警({market_risk['level'].upper()})：动态仓位上限已收紧至 {effective_max_exposure_pct:.0%}，闲置现金 ${idle_cash_usd:,.0f}。{temp_note}"
        )
    else:
        idle_guidance = (
            f"当前宏观({macro_regime})仓位上限 {effective_max_exposure_pct:.0%}，闲置现金 ${idle_cash_usd:,.0f}。{temp_note}"
        )
    idle_cash_summary = {
        "equity": round(risk_status.equity, 2),
        "invested_usd": round(current_invested, 2),
        "current_exposure_pct": cur_exp_pct,
        "effective_max_exposure_pct": effective_max_exposure_pct,
        "deployable_stock_usd": deployable_usd,
        "idle_cash_usd": idle_cash_usd,
        "idle_cash_mode": idle_cash_mode,
        "idle_target_symbol": idle_target_sym,
        "thermometer_label": t_label,
        "sentiment_temp": round(t_sent, 1),
        "erp_temp": round(t_erp, 1),
        "guidance": idle_guidance,
    }

    payload = {
        "scanned_at": datetime.now(timezone.utc).isoformat(),
        "as_of_date": str(spy_df.index[-1])[:10] if len(spy_df) > 0 else "",
        "universe_scanned": len(df_map),
        "constituents_total": len(constituents),
        "lookback_days": lookback_days,
        "pullback_window_days": pullback_window_days,
        "allow_m4": allow_m4,
        "effective_allow_m4": effective_allow_m4,
        "m4_blocked_by_bear_market": m4_blocked_by_bear_market,
        "macro_regime": macro_regime,
        "macro_macd_timeframe": macro_macd_tf,
        "min_pattern_winrate_score": min_pat_score,
        "allowed_tracks": allowed_tracks,
        "configured_tracks": user_tracks,
        "enforce_macro_track_gating": enforce_gating,
        "regime_scale": regime_scale,
        "effective_max_exposure_pct": effective_max_exposure_pct,
        "market_risk": market_risk,
        "sector_risk": sector_risk,
        "market_temperature": temp_ctx,
        "slot_budget": slot_budget,
        "holdings_health": holdings_health,
        "replacement_suggestions": replacement_suggestions,
        "idle_cash_summary": idle_cash_summary,
        "min_composite_score": min_composite_score,
        "spy_close": round(spy_last, 2),
        "spy_ma50": round(spy_ma50, 2),
        "spy_ma200": round(spy_ma200, 2),
        "spy_above_ma200": spy_above_ma200,
        "macro_warning": macro["macro_warning"],
        "strategy_rules_summary": "三轨冠军引擎（15年实测 CAGR +15.39% · MaxDD -19.50% · Sharpe 1.08）：严格3档牛熊 + 三层敏感风控(90/70/50%) → Base(金叉/回踩) + B1(布林收口突破) + O1(OBOS超卖反弹)",
        "good_stocks_count": len(good_stocks),
        "good_stocks": good_stocks,
        "buy_delayed_pullback": buy_delayed_pullback,
        "buy_bb_breakout": buy_bb_breakout,
        "buy_obos_oversold": buy_obos_oversold,
        "buy_golden_cross": buy_golden_cross,
        "watch_overheated": watch_overheated,
        "matches_count": len(final_items),
        "matches": final_items,
    }
    db.save_kv("latest_monthly_trend_scan", payload)
    return payload


def sync_auto_universe(
    cfg: StrategyConfigModel,
    config_manager: ConfigManager,
    loader: MarketDataLoader,
    db: StorageDB,
    matches: list[dict[str, Any]] | None = None,
    good_stocks: list[dict[str, Any]] | None = None,
    target_size: int = 40,
) -> dict[str, Any]:
    """
    Maintain a clean, auto-updated S&P 500 + Nasdaq-100 core watchlist:
    - Removes non-stock/low-liquidity/short-history junk unless currently held.
    - Promotes Step 2 actionable matches first, then Step 1 good_stocks, then core leaders.
    """
    open_syms = {str(p.get("symbol", "")).upper() for p in db.list_positions()}
    old_stocks = [s.upper() for s in cfg.universe.stocks]

    removed: list[str] = []
    kept: list[str] = []
    for sym in old_stocks:
        if sym in _EXCLUDE_NOISY and sym not in open_syms:
            removed.append(sym)
            continue
        if sym not in kept:
            kept.append(sym)

    added: list[str] = []
    # 1. Promote Step 2 actionable matches (prioritize buy signals that passed agent gate)
    sorted_matches = sorted(
        matches or [],
        key=lambda m: (
            0 if m.get("agent_gate_passed") else 1,
            0 if str(m.get("signal_group", "")).startswith("buy_") else 1,
        ),
    )
    for m in sorted_matches:
        sym = str(m.get("symbol", "")).upper()
        if sym and sym not in _EXCLUDE_NOISY and sym not in kept and len(kept) < target_size:
            kept.append(sym)
            added.append(sym)

    # 2. Promote Step 1 Monthly MACD + 4-School good stocks
    for g in good_stocks or []:
        sym = str(g.get("symbol", "")).upper()
        if sym and sym not in _EXCLUDE_NOISY and sym not in kept and len(kept) < target_size:
            kept.append(sym)
            added.append(sym)

    # 3. Backfill with curated cross-sector S&P 500 + Nasdaq-100 core leaders
    for sym in _CORE_LEADERS:
        if sym not in kept and len(kept) < target_size:
            kept.append(sym)
            added.append(sym)

    cfg.universe.stocks = kept
    config_manager.save(cfg)

    report = {
        "synced_at": datetime.now(timezone.utc).isoformat(),
        "total_stocks": len(kept),
        "added": added,
        "removed": removed,
        "stocks": kept,
    }
    db.save_kv("last_universe_sync", report)
    return report


def build_monthly_trend_chart_overlay(
    daily_df: pd.DataFrame,
    allow_m4: bool = True,
    enable_b1_o1: bool = False,
    stop_atr_mult: float = 3.0,
    enable_breakeven_stop: bool = False,
) -> dict[str, Any]:
    """
    Build strictly causal Monthly MACD (M3/M4) + Daily MA20/50 Buy/Sell markers,
    stepped Stop-Loss lines (3xATR initial -> optional +2.0R breakeven -> MA20<MA50 exit),
    and click-to-inspect historical win rate & profit factor statistics for the main chart.
    """
    if daily_df is None or len(daily_df) < 60:
        return {"enabled": False, "summary": {}, "trades": [], "signals": [], "stop_line": [], "stop_segments": []}

    df = daily_df.copy()
    if isinstance(df.index, pd.DatetimeIndex) and df.index.tz is not None:
        df.index = df.index.tz_localize(None)

    close = df["close"].astype(float)
    open_s = df["open"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    dates = df.index
    date_strs = [str(d)[:10] for d in dates]

    ma10 = close.rolling(10, min_periods=1).mean().to_numpy(dtype=float)
    ma20_s = close.rolling(20, min_periods=1).mean()
    ma20 = ma20_s.to_numpy(dtype=float)
    ma50 = close.rolling(50, min_periods=1).mean().to_numpy(dtype=float)
    vol_s = df["volume"].astype(float) if "volume" in df.columns else pd.Series(1.0, index=df.index)
    vol_ratio = (vol_s / vol_s.rolling(20, min_periods=1).mean().replace(0.0, np.nan)).fillna(1.0).to_numpy(dtype=float)

    std20 = close.rolling(20, min_periods=20).std()
    bb_width_s = (4.0 * std20) / ma20_s.replace(0.0, np.nan)
    bb_q40_s = bb_width_s.rolling(120, min_periods=40).quantile(0.40)
    prev_high20_s = high.shift(1).rolling(20, min_periods=20).max()
    bb_width = bb_width_s.to_numpy(dtype=float)
    bb_q40 = bb_q40_s.to_numpy(dtype=float)
    prev_high20 = prev_high20_s.to_numpy(dtype=float)

    low55 = low.rolling(55, min_periods=1).min()
    high55 = high.rolling(55, min_periods=1).max()
    pos55 = (100.0 * (close - low55) / (high55 - low55).replace(0.0, np.nan)).fillna(50.0)
    obos_trend = pos55.ewm(alpha=1.0 / 3.0, adjust=False).mean().to_numpy(dtype=float)
    tr = pd.concat(
        [
            high - low,
            (high - close.shift(1)).abs(),
            (low - close.shift(1)).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr14 = tr.ewm(alpha=1.0 / 14.0, min_periods=1, adjust=False).mean().bfill().fillna(0.0).to_numpy(dtype=float)

    delta = close.diff()
    rs_g = delta.clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    rs_l = (-delta).clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean().replace(0.0, np.nan)
    rsi14 = (100.0 - 100.0 / (1.0 + rs_g / rs_l)).fillna(50.0).to_numpy(dtype=float)

    # Strictly causal Monthly MACD(12, 26, 9): shift by 1 completed month
    m_close = close.resample("ME").last().dropna()
    if len(m_close) >= 28:
        ema12 = m_close.ewm(span=12, adjust=False).mean()
        ema26 = m_close.ewm(span=26, adjust=False).mean()
        m_dif_raw = ema12 - ema26
        m_dea_raw = m_dif_raw.ewm(span=9, adjust=False).mean()
        m_hist_raw = m_dif_raw - m_dea_raw

        # Completed month M applies starting day 1 of month M+1 (strictly causal, matches compute_completed_monthly_macd)
        next_month_start = m_dif_raw.index + pd.offsets.MonthBegin(1)
        m_dif = pd.Series(m_dif_raw.to_numpy(), index=next_month_start).reindex(dates, method="ffill").to_numpy(dtype=float)
        m_dea = pd.Series(m_dea_raw.to_numpy(), index=next_month_start).reindex(dates, method="ffill").to_numpy(dtype=float)
        m_hist = pd.Series(m_hist_raw.to_numpy(), index=next_month_start).reindex(dates, method="ffill").to_numpy(dtype=float)
        m_hist_prev = pd.Series(m_hist_raw.shift(1).to_numpy(), index=next_month_start).reindex(dates, method="ffill").to_numpy(dtype=float)
        has_monthly = True
    else:
        m_dif = np.full(len(df), np.nan)
        m_dea = np.full(len(df), np.nan)
        m_hist = np.full(len(df), np.nan)
        m_hist_prev = np.full(len(df), np.nan)
        has_monthly = False

    # Current completed month status for header display
    cur_m_info = compute_completed_monthly_macd(df)

    cost_rt = 0.0012  # 12 bps roundtrip
    c_arr = close.to_numpy(dtype=float)
    o_arr = open_s.to_numpy(dtype=float)
    h_arr = high.to_numpy(dtype=float)
    l_arr = low.to_numpy(dtype=float)

    trades: list[dict[str, Any]] = []
    signals: list[dict[str, Any]] = []
    stop_by_time: dict[str, float | None] = {}
    stop_segments: list[dict[str, Any]] = []
    active_stop_points: list[dict[str, Any]] = []
    closed_rets: list[float] = []

    active_trade: dict[str, Any] | None = None
    pending_overheated_gc_i = -100
    start_i = 55

    for i in range(start_i, len(df)):
        d_str = date_strs[i]
        c_val = float(c_arr[i])
        o_val = float(o_arr[i])
        h_val = float(h_arr[i])
        l_val = float(l_arr[i])

        if active_trade is not None:
            active_trade["hold_days"] += 1
            if ma20[i] > ma50[i]:
                active_trade["ever_ma20_gt_ma50"] = True
            cur_stop = float(active_trade["current_stop"])
            entry_p = float(active_trade["entry_price"])
            one_r = float(active_trade["one_r"])

            exit_price: float | None = None
            exit_reason = ""
            is_stop = False

            if l_val <= cur_stop:
                exit_price = round(min(o_val, cur_stop), 2)
                exit_reason = "保本止损" if cur_stop >= entry_p - 1e-6 else f"{stop_atr_mult:.1f}×ATR 初始止损"
                is_stop = True
            else:
                if enable_breakeven_stop and h_val >= entry_p + 2.0 * one_r and cur_stop < entry_p:
                    cur_stop = round(entry_p, 2)
                    active_trade["current_stop"] = cur_stop
                    active_trade["breakeven_reached"] = True
                if active_trade.get("ever_ma20_gt_ma50", True) and ma20[i] < ma50[i]:
                    exit_price = round(c_val, 2)
                    exit_reason = "MA20/50 死叉离场"

            stop_val = round(cur_stop, 2)
            stop_by_time[d_str] = stop_val
            if not active_stop_points or active_stop_points[-1]["time"] != d_str:
                active_stop_points.append({"time": d_str, "value": stop_val})

            if exit_price is not None:
                ret_pct = round((exit_price / max(entry_p, 1e-6) - 1.0) - cost_rt, 4)
                r_mult = round(((exit_price - entry_p) / max(one_r, 0.01)), 2)
                closed_rets.append(ret_pct)
                active_trade["status"] = "closed"
                active_trade["exit_time"] = d_str
                active_trade["exit_price"] = exit_price
                active_trade["exit_reason"] = exit_reason
                active_trade["return_pct"] = ret_pct
                active_trade["r_multiple"] = r_mult
                trades.append(active_trade)

                signals.append(
                    {
                        "time": d_str,
                        "kind": "sell",
                        "price": exit_price,
                        "is_stop": is_stop,
                        "text": "止损 S" if is_stop else "死叉 S",
                        "trade_id": active_trade["id"],
                    }
                )
                stop_segments.append(
                    {
                        "trade_id": active_trade["id"],
                        "is_open": False,
                        "points": active_stop_points,
                    }
                )
                active_stop_points = []
                if i + 1 < len(df):
                    stop_by_time.setdefault(date_strs[i + 1], None)
                active_trade = None
            continue

        # Flat: track overheated golden cross state even if monthly MACD turns M3/M4 shortly after
        if ma20[i] < ma50[i]:
            pending_overheated_gc_i = -100

        dist20 = (c_val / max(ma20[i], 1e-6)) - 1.0
        r14 = float(rsi14[i])
        is_gc = (ma20[i - 1] <= ma50[i - 1]) and (ma20[i] > ma50[i]) and (c_val > ma20[i])
        if is_gc and (dist20 > 0.08 or r14 >= 78.0):
            pending_overheated_gc_i = i

        if has_monthly:
            if np.isnan(m_dif[i]) or np.isnan(m_dea[i]):
                continue
            is_m3 = (m_dif[i] > m_dea[i]) or (m_dif[i] > 0.0 and m_hist[i] > m_hist_prev[i])
            is_m4 = (m_dif[i] > m_dea[i]) or (m_hist[i] > m_hist_prev[i])
            if not (is_m3 or (allow_m4 and is_m4)):
                continue
            m_grade = "A_M3" if is_m3 else "B_M4"
            m_label = "A级(M3标准多头)" if is_m3 else "B级(M4拐点)"
        else:
            # Fallback if < 28 months history: still show MA20/50 crosses clearly marked
            m_grade = "MA_ONLY"
            m_label = "历史不足3年(仅MA20/50)"

        trigger_tier: str | None = None
        trigger_tier_label = ""
        signal_text = "买 B"

        if is_gc:
            if dist20 <= 0.05 and r14 < 72.0:
                trigger_tier = "comfort_full"
                trigger_tier_label = "舒适区(满仓)"
            elif dist20 <= 0.08 and r14 < 78.0:
                trigger_tier = "momentum_half"
                trigger_tier_label = "强动量(半仓)"
            else:
                pending_overheated_gc_i = i
        elif (
            0 < i - pending_overheated_gc_i <= 35
            and ma20[i] > ma50[i]
            and l_arr[i] <= ma20[i] * 1.02
            and c_val > ma20[i]
            and dist20 <= 0.05
            and r14 <= 68.0
        ):
            trigger_tier = "delayed_pullback_full"
            trigger_tier_label = "过热后回踩(🏆冠军买点)"
            signal_text = "回踩 B"
            pending_overheated_gc_i = -100
        elif (
            enable_b1_o1
            and m_grade in ("A_M3", "MA_ONLY")
            and i >= 130
            and c_val > ma50[i]
            and not np.isnan(bb_width[i])
            and not np.isnan(bb_q40[i])
            and not np.isnan(prev_high20[i])
            and bb_width[i] <= bb_q40[i]
            and c_val > prev_high20[i]
            and vol_ratio[i] >= 1.2
            and dist20 <= 0.07
        ):
            trigger_tier = "bb_squeeze_breakout"
            trigger_tier_label = "布林收口突破20新高(B1)"
            signal_text = "突破 B"
        elif (
            enable_b1_o1
            and m_grade in ("A_M3", "MA_ONLY")
            and obos_trend[i] > 20.0
            and obos_trend[i - 1] <= 20.0
            and c_val > ma10[i]
        ):
            trigger_tier = "obos_oversold_bounce"
            trigger_tier_label = "OBOS超卖黄金坑(O1)"
            signal_text = "超卖 B"

        if trigger_tier is not None:
            entry_p = round(c_val, 2)
            a_val = max(float(atr14[i]), entry_p * 0.005)
            init_stop = round(max(0.01, entry_p - stop_atr_mult * a_val), 2)
            one_r = round(max(entry_p - init_stop, 0.01), 2)
            be_price = round(entry_p + 2.0 * one_r, 2)

            # Strictly causal prior stats before this buy point
            prior_n = len(closed_rets)
            if prior_n > 0:
                p_arr = np.array(closed_rets, dtype=float)
                p_wr = round(float((p_arr > 0).mean()), 4)
                p_wins = float(p_arr[p_arr > 0].sum())
                p_losses = float(abs(p_arr[p_arr < 0].sum()))
                p_pf = round(min(9.99, p_wins / p_losses) if p_losses > 0 else (9.99 if p_wins > 0 else 0.0), 2)
            else:
                p_wr = None
                p_pf = None

            tid = f"tr-{len(trades) + 1}"
            active_trade = {
                "id": tid,
                "entry_time": d_str,
                "entry_price": entry_p,
                "initial_stop": init_stop,
                "current_stop": init_stop,
                "ever_ma20_gt_ma50": bool(ma20[i] > ma50[i]),
                "stop_pct": round(init_stop / max(entry_p, 1e-6) - 1.0, 4),
                "one_r": one_r,
                "breakeven_trigger_price": be_price,
                "breakeven_reached": False,
                "monthly_grade": m_grade,
                "monthly_label": m_label,
                "dist_to_ma20_pct": round(dist20, 4),
                "rsi14": round(r14, 1),
                "entry_tier": trigger_tier,
                "tier_label": trigger_tier_label,
                "prior_trades_count": prior_n,
                "prior_win_rate": p_wr,
                "prior_profit_factor": p_pf,
                "hold_days": 0,
                "status": "open",
                "exit_time": None,
                "exit_price": None,
                "exit_reason": None,
                "return_pct": None,
                "r_multiple": None,
            }
            stop_by_time[d_str] = init_stop
            active_stop_points = [{"time": d_str, "value": init_stop}]
            signals.append(
                {
                    "time": d_str,
                    "kind": "buy",
                    "price": entry_p,
                    "entry_tier": trigger_tier,
                    "text": signal_text,
                    "trade_id": tid,
                }
            )

    active_stop_price: float | None = None
    if active_trade is not None:
        last_c = round(float(c_arr[-1]), 2)
        ep = float(active_trade["entry_price"])
        active_trade["unrealized_pct"] = round((last_c / max(ep, 1e-6) - 1.0), 4)
        active_trade["unrealized_r"] = round((last_c - ep) / max(float(active_trade["one_r"]), 0.01), 2)
        active_stop_price = float(active_trade["current_stop"])
        trades.append(active_trade)
        if active_stop_points:
            stop_segments.append(
                {
                    "trade_id": active_trade["id"],
                    "is_open": True,
                    "points": active_stop_points,
                }
            )

    closed_trades = [t for t in trades if t["status"] == "closed"]
    c_arr_rets = np.array([t["return_pct"] for t in closed_trades], dtype=float) if closed_trades else np.array([], dtype=float)
    wins_arr = c_arr_rets[c_arr_rets > 0]
    loss_arr = c_arr_rets[c_arr_rets < 0]
    win_rate = round(float((c_arr_rets > 0).mean()), 4) if len(c_arr_rets) > 0 else 0.0
    wins_sum = float(wins_arr.sum()) if len(wins_arr) > 0 else 0.0
    loss_sum = float(abs(loss_arr.sum())) if len(loss_arr) > 0 else 0.0
    pf = round(min(9.99, wins_sum / loss_sum) if loss_sum > 0 else (9.99 if wins_sum > 0 else 0.0), 2)
    avg_win = round(float(wins_arr.mean()), 4) if len(wins_arr) > 0 else 0.0
    avg_loss = round(float(loss_arr.mean()), 4) if len(loss_arr) > 0 else 0.0
    avg_ret = round(float(c_arr_rets.mean()), 4) if len(c_arr_rets) > 0 else 0.0
    avg_r = round(float(np.mean([t["r_multiple"] for t in closed_trades])), 2) if closed_trades else 0.0
    avg_hold = round(float(np.mean([t["hold_days"] for t in closed_trades])), 1) if closed_trades else 0.0

    summary = {
        "total_trades": len(trades),
        "closed_trades": len(closed_trades),
        "open_trades": 1 if active_trade is not None else 0,
        "win_rate": win_rate,
        "profit_factor": pf,
        "avg_win_pct": avg_win,
        "avg_loss_pct": avg_loss,
        "avg_return_pct": avg_ret,
        "avg_r": avg_r,
        "avg_hold_days": avg_hold,
        "current_monthly_grade": cur_m_info.get("grade"),
        "current_monthly_label": cur_m_info.get("label"),
        "completed_month": cur_m_info.get("completed_month"),
        "active_stop_price": active_stop_price,
    }

    stop_line = [
        {"time": t, "value": v} if v is not None else {"time": t}
        for t, v in sorted(stop_by_time.items(), key=lambda kv: kv[0])
    ]

    return {
        "enabled": True,
        "summary": summary,
        "trades": trades,
        "signals": signals,
        "stop_line": stop_line,
        "stop_segments": stop_segments,
    }
