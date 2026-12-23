"""
V3 Research Ablation Backtest (Vectorized, Strictly Causal, IS vs OOS):
Evaluates the combined hypotheses from both strategy review studies across:
  - Full sample (~2011-2026)
  - In-Sample (IS: through 2020-12-31)
  - Out-of-Sample (OOS: 2021-01-01 onward)

Covers:
  1. Base track upgrades (MA50>MA200, ADX>=20 & +DI>-DI, shrinking-volume MA20 pullback reclaim, + ER20)
  2. B1 track upgrades (BB width <= 120d q30, RVOL >= 1.5, close in top 25% of daily range, dist20 <= 7%)
  3. O1 deep audit (ex-Top3 PF, Bull/Neutral/Bear split, Sector RS confirmation, failed-bounce early exit)
  4. Portfolio P0 filters (MA200 Market Breadth L1 throttle, ATR% volatility sizing/cap)
  5. Strategy 4 (Sector Rotation + Leader Pullback) standalone and fused with 3-track engine
"""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.monthly_trend_engine import (
    _EXCLUDE_NOISY,
    classify_macro_regime,
    resolve_dynamic_exposure_cap,
)
from scripts.backtest_three_track_audit import _load_best_parquet, _load_sector_map

CACHE_DIR = BACKEND_DIR / "data_cache"
RESULTS_PATH = BACKEND_DIR / "data" / "v3_research_ablation_results.json"

ETF_EXCLUDE = {
    "SPY", "QQQ", "IWM", "DIA", "VOO", "QQQM", "SMH", "SOXX",
    "XLK", "XLF", "XLE", "XLV", "XLI", "XLY", "XLP", "XLU",
    "XLB", "XLRE", "XLC", "GLD", "SLV", "TLT", "IEF", "SHY", "SGOV",
}


def _precompute_aligned_stock(df: pd.DataFrame, spy_dates: pd.DatetimeIndex) -> dict[str, np.ndarray]:
    close = df["close"].astype(float)
    open_s = df["open"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    vol = df["volume"].astype(float)

    ma10 = close.rolling(10, min_periods=10).mean()
    ma20 = close.rolling(20, min_periods=20).mean()
    ma50 = close.rolling(50, min_periods=50).mean()
    ma200 = close.rolling(200, min_periods=200).mean()
    vol_ma20 = vol.rolling(20, min_periods=20).mean()
    vol_ratio = (vol / vol_ma20.replace(0.0, np.nan)).fillna(1.0)
    adv = (close * vol).rolling(20, min_periods=20).mean().fillna(0.0)
    vol_shrink_3d = (vol_ratio.rolling(3, min_periods=1).min() <= 0.90) | (
        vol_ratio.rolling(3, min_periods=1).mean() <= 0.95
    )

    prev_close = close.shift(1)
    tr = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    atr14 = tr.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
    atr_pct = (atr14 / close.replace(0.0, np.nan)).fillna(0.0)

    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=df.index)
    atr_safe = atr14.replace(0.0, np.nan)
    plus_di = (100.0 * plus_dm.ewm(alpha=1.0 / 14.0, adjust=False).mean() / atr_safe).fillna(0.0)
    minus_di = (100.0 * minus_dm.ewm(alpha=1.0 / 14.0, adjust=False).mean() / atr_safe).fillna(0.0)
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, np.nan)
    adx14 = dx.ewm(alpha=1.0 / 14.0, adjust=False).mean().fillna(20.0)

    net_disp = (close - close.shift(20)).abs()
    path_len = close.diff().abs().rolling(20, min_periods=20).sum().replace(0.0, np.nan)
    er20 = (net_disp / path_len).fillna(0.0).clip(0.0, 1.0)

    delta = close.diff()
    rs_g = delta.clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    rs_l = (-delta).clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean().replace(0.0, np.nan)
    rsi14 = (100.0 - 100.0 / (1.0 + rs_g / rs_l)).fillna(50.0)

    std20 = close.rolling(20, min_periods=20).std()
    bb_width = (4.0 * std20) / ma20.replace(0.0, np.nan)
    bb_q40 = bb_width.rolling(120, min_periods=40).quantile(0.40)
    bb_q30 = bb_width.rolling(120, min_periods=40).quantile(0.30)
    prev_high20 = high.shift(1).rolling(20, min_periods=20).max()

    bar_range = (high - low).replace(0.0, np.nan)
    close_pos = ((close - low) / bar_range).fillna(0.5).clip(0.0, 1.0)

    low55 = low.rolling(55, min_periods=1).min()
    high55 = high.rolling(55, min_periods=1).max()
    pos55 = (100.0 * (close - low55) / (high55 - low55).replace(0.0, np.nan)).fillna(50.0)
    obos_trend = pos55.ewm(alpha=1.0 / 3.0, adjust=False).mean()
    obos_prev = obos_trend.shift(1).fillna(50.0)

    ret126 = (close / close.shift(126) - 1.0).fillna(0.0)
    daily_ret = close.pct_change().fillna(0.0)

    # Strictly causal completed monthly MACD
    m_close = close.resample("ME").last().dropna()
    if len(m_close) >= 28:
        ema12 = m_close.ewm(span=12, adjust=False).mean()
        ema26 = m_close.ewm(span=26, adjust=False).mean()
        m_dif = ema12 - ema26
        m_dea = m_dif.ewm(span=9, adjust=False).mean()
        m_hist = m_dif - m_dea
        next_m = m_dif.index + pd.offsets.MonthBegin(1)
        m_dif_d = pd.Series(m_dif.to_numpy(), index=next_m).reindex(df.index, method="ffill")
        m_dea_d = pd.Series(m_dea.to_numpy(), index=next_m).reindex(df.index, method="ffill")
        m_hist_d = pd.Series(m_hist.to_numpy(), index=next_m).reindex(df.index, method="ffill")
        m_prev_d = pd.Series(m_hist.shift(1).to_numpy(), index=next_m).reindex(df.index, method="ffill")
        is_m3 = ((m_dif_d > m_dea_d) | ((m_dif_d > 0.0) & (m_hist_d > m_prev_d))).fillna(False)
        is_m4 = ((m_dif_d > m_dea_d) | (m_hist_d > m_prev_d)).fillna(False)
    else:
        is_m3 = pd.Series(False, index=df.index)
        is_m4 = pd.Series(False, index=df.index)

    # Legacy Base pending overheat golden-cross pullback (computed once per stock on own bars)
    c_arr = close.to_numpy(dtype=float)
    l_arr = low.to_numpy(dtype=float)
    m20_arr = ma20.to_numpy(dtype=float)
    m50_arr = ma50.to_numpy(dtype=float)
    r_arr = rsi14.to_numpy(dtype=float)
    legacy_pb = np.zeros(len(df), dtype=bool)
    is_gc_arr = np.zeros(len(df), dtype=bool)
    pending_idx = -999
    for i in range(1, len(df)):
        if np.isnan(m20_arr[i]) or np.isnan(m50_arr[i]) or np.isnan(m20_arr[i - 1]) or np.isnan(m50_arr[i - 1]):
            continue
        if m20_arr[i] < m50_arr[i]:
            pending_idx = -999
        gc = (m20_arr[i - 1] <= m50_arr[i - 1]) and (m20_arr[i] > m50_arr[i]) and (c_arr[i] > m20_arr[i])
        is_gc_arr[i] = gc
        d20 = c_arr[i] / max(m20_arr[i], 1e-6) - 1.0
        if gc and (d20 > 0.08 or r_arr[i] >= 78.0):
            pending_idx = i
        if 0 < i - pending_idx <= 35:
            if m20_arr[i] > m50_arr[i] and l_arr[i] <= m20_arr[i] * 1.02 and c_arr[i] > m20_arr[i] and d20 <= 0.05 and r_arr[i] <= 68.0:
                legacy_pb[i] = True
                pending_idx = -999

    feat_df = pd.DataFrame(
        {
            "open": open_s,
            "high": high,
            "low": low,
            "close": close,
            "daily_ret": daily_ret,
            "ma10": ma10,
            "ma20": ma20,
            "ma50": ma50,
            "ma200": ma200,
            "prev_close": prev_close,
            "prev_ma20": ma20.shift(1),
            "vol_ratio": vol_ratio,
            "vol_shrink_3d": vol_shrink_3d.astype(float),
            "adv": adv,
            "atr14": atr14,
            "atr_pct": atr_pct,
            "adx14": adx14,
            "plus_di": plus_di,
            "minus_di": minus_di,
            "er20": er20,
            "rsi14": rsi14,
            "bb_width": bb_width,
            "bb_q40": bb_q40,
            "bb_q30": bb_q30,
            "prev_high20": prev_high20,
            "close_pos": close_pos,
            "obos": obos_trend,
            "obos_prev": obos_prev,
            "ret126": ret126,
            "is_m3": is_m3.astype(float),
            "is_m4": is_m4.astype(float),
            "is_gc": pd.Series(is_gc_arr, index=df.index, dtype=float),
            "legacy_pb": pd.Series(legacy_pb, index=df.index, dtype=float),
            "bar_age": pd.Series(np.arange(len(df), dtype=float), index=df.index),
        },
        index=df.index,
    )
    aligned = feat_df.reindex(spy_dates)
    out = {col: aligned[col].to_numpy(dtype=float) for col in aligned.columns}
    out["valid_bar"] = ~np.isnan(out["close"])
    return out


def _build_vectorized_world(
    spy_df: pd.DataFrame,
    syms: list[str],
    aligned_list: list[dict[str, np.ndarray]],
    sector_map: dict[str, str],
) -> dict[str, Any]:
    dates = spy_df.index
    T = len(dates)
    N = len(syms)

    def _stack(key: str, fill: float = np.nan) -> np.ndarray:
        arr = np.vstack([a[key] for a in aligned_list])
        if not np.isnan(fill):
            arr = np.where(np.isnan(arr), fill, arr)
        return arr

    valid_bar = np.vstack([a["valid_bar"] for a in aligned_list])
    bar_age = _stack("bar_age", -1.0)
    open_m = _stack("open")
    low_m = _stack("low")
    close_m = _stack("close")
    daily_ret_m = _stack("daily_ret", 0.0)
    ma10_m = _stack("ma10")
    ma20_m = _stack("ma20")
    ma50_m = _stack("ma50")
    ma200_m = _stack("ma200")
    prev_close_m = _stack("prev_close")
    prev_ma20_m = _stack("prev_ma20")
    vol_ratio_m = _stack("vol_ratio", 1.0)
    vol_shrink_m = _stack("vol_shrink_3d", 0.0) > 0.5
    adv_m = _stack("adv", 0.0)
    atr14_m = _stack("atr14", 0.0)
    atr_pct_m = _stack("atr_pct", 0.0)
    adx14_m = _stack("adx14", 0.0)
    plus_di_m = _stack("plus_di", 0.0)
    minus_di_m = _stack("minus_di", 0.0)
    er20_m = _stack("er20", 0.0)
    rsi14_m = _stack("rsi14", 50.0)
    bb_width_m = _stack("bb_width")
    bb_q40_m = _stack("bb_q40")
    bb_q30_m = _stack("bb_q30")
    prev_high20_m = _stack("prev_high20")
    close_pos_m = _stack("close_pos", 0.5)
    obos_m = _stack("obos", 50.0)
    obos_prev_m = _stack("obos_prev", 50.0)
    ret126_m = _stack("ret126", 0.0)
    is_m3_m = _stack("is_m3", 0.0) > 0.5
    is_m4_m = _stack("is_m4", 0.0) > 0.5
    is_gc_m = _stack("is_gc", 0.0) > 0.5
    legacy_pb_m = _stack("legacy_pb", 0.0) > 0.5

    spy_c = spy_df["close"].astype(float)
    spy_r63 = (spy_c / spy_c.shift(63) - 1.0).fillna(0.0).to_numpy(dtype=float)
    spy_r126 = (spy_c / spy_c.shift(126) - 1.0).fillna(0.0).to_numpy(dtype=float)
    rs6m_m = ret126_m - spy_r126[None, :]

    eligible = valid_bar & (bar_age >= 200) & (close_m >= 10.0) & (adv_m >= 50_000_000.0)

    # Market breadth MA200
    valid_200 = eligible & (~np.isnan(ma200_m))
    cnt_200 = valid_200.sum(axis=0)
    above_200 = (valid_200 & (close_m > ma200_m)).sum(axis=0)
    breadth_ma200 = np.where(cnt_200 >= 20, above_200 / np.maximum(cnt_200, 1), 1.0)

    # Global top 15% RS mask
    rs_top_mask = np.zeros((N, T), dtype=bool)
    for di in range(200, T):
        mask_d = eligible[:, di]
        if mask_d.sum() >= 20:
            cutoff = float(np.quantile(rs6m_m[mask_d, di], 0.85))
            rs_top_mask[:, di] = mask_d & (rs6m_m[:, di] >= cutoff)
        else:
            rs_top_mask[:, di] = mask_d

    # Sector mapping & equal-weighted synthetic sector indices
    sym_sectors = [sector_map.get(s, "") for s in syms]
    sectors = sorted({sec for sec in sym_sectors if sec and sec.lower() not in ("other", "unknown")})
    sec_indices: dict[str, list[int]] = {sec: [i for i, s in enumerate(sym_sectors) if s == sec] for sec in sectors}
    sectors = [s for s in sectors if len(sec_indices[s]) >= 5]

    sec_ret63: dict[str, np.ndarray] = {}
    sec_ret126: dict[str, np.ndarray] = {}
    for sec in sectors:
        idxs = sec_indices[sec]
        sub_valid = valid_bar[idxs, :]
        sub_ret = np.where(sub_valid, daily_ret_m[idxs, :], np.nan)
        mean_ret = np.nanmean(sub_ret, axis=0)
        mean_ret = np.where(np.isnan(mean_ret), 0.0, mean_ret)
        idx_s = pd.Series(np.cumprod(1.0 + mean_ret), index=dates)
        sec_ret63[sec] = (idx_s / idx_s.shift(63) - 1.0).fillna(0.0).to_numpy(dtype=float)
        sec_ret126[sec] = (idx_s / idx_s.shift(126) - 1.0).fillna(0.0).to_numpy(dtype=float)

    stock_sec_ret126 = np.full((N, T), np.nan, dtype=float)
    for sec in sectors:
        for i in sec_indices[sec]:
            stock_sec_ret126[i, :] = sec_ret126[sec]

    in_top_sector = np.zeros((N, T), dtype=bool)
    sec_leader_mask = np.zeros((N, T), dtype=bool)
    for di in range(200, T):
        scores = sorted(
            [(0.5 * (sec_ret63[sec][di] - spy_r63[di]) + 0.5 * (sec_ret126[sec][di] - spy_r126[di]), sec) for sec in sectors],
            reverse=True,
        )
        top3 = {sec for _, sec in scores[:3]}
        for sec in sectors:
            idxs = sec_indices[sec]
            elig_sec = [i for i in idxs if eligible[i, di]]
            if len(elig_sec) >= 3:
                scut = float(np.quantile(rs6m_m[elig_sec, di], 0.85))
                for i in elig_sec:
                    if rs6m_m[i, di] >= scut:
                        sec_leader_mask[i, di] = True
            if sec in top3:
                for i in idxs:
                    in_top_sector[i, di] = True

    # Core trend universe gate
    core_gate = eligible & (~np.isnan(ma20_m)) & (~np.isnan(ma50_m)) & (~np.isnan(ma200_m)) & (ma50_m > ma200_m) & (close_m > ma200_m)
    dist20_m = close_m / np.maximum(ma20_m, 1e-6) - 1.0

    # Precompute track trigger masks (N, T)
    gate_3t = core_gate & rs_top_mask
    trig_base_pb = gate_3t & legacy_pb_m
    trig_base_gc_full = gate_3t & is_gc_m & (vol_ratio_m >= 0.8) & (dist20_m <= 0.05) & (rsi14_m < 72.0)
    trig_base_gc_half = gate_3t & is_gc_m & (vol_ratio_m >= 0.8) & (~trig_base_gc_full) & (dist20_m <= 0.08) & (rsi14_m < 78.0)

    reclaim_ma20 = ((low_m <= ma20_m * 1.015) | (prev_close_m <= prev_ma20_m)) & (close_m > ma20_m)
    trig_base_v3_adx = (
        gate_3t
        & (ma20_m > ma50_m)
        & (adx14_m >= 20.0)
        & (plus_di_m > minus_di_m)
        & vol_shrink_m
        & reclaim_ma20
        & (dist20_m <= 0.05)
        & (rsi14_m <= 70.0)
    )
    trig_base_v3_er = trig_base_v3_adx & (er20_m >= 0.30)

    b1_common = gate_3t & is_m3_m & (close_m > ma50_m) & (~np.isnan(bb_width_m)) & (~np.isnan(prev_high20_m)) & (close_m > prev_high20_m) & (dist20_m <= 0.07)
    trig_b1_base = b1_common & (~np.isnan(bb_q40_m)) & (bb_width_m <= bb_q40_m) & (vol_ratio_m >= 1.2)
    trig_b1_strict = b1_common & (~np.isnan(bb_q30_m)) & (bb_width_m <= bb_q30_m) & (vol_ratio_m >= 1.5) & (close_pos_m >= 0.75)

    trig_o1_base = gate_3t & is_m3_m & (obos_m > 20.0) & (obos_prev_m <= 20.0) & (close_m > ma10_m)
    sec_rs_ok = np.where(np.isnan(stock_sec_ret126), True, ret126_m >= stock_sec_ret126)
    trig_o1_sec_rs = trig_o1_base & sec_rs_ok

    trig_s4 = (
        core_gate
        & in_top_sector
        & sec_leader_mask
        & (ma20_m > ma50_m)
        & (low_m <= ma20_m * 1.015)
        & (close_m > ma20_m)
        & (prev_close_m <= prev_ma20_m * 1.02)
    )

    def _to_daily_idx_lists(mask: np.ndarray) -> list[np.ndarray]:
        return [np.flatnonzero(mask[:, di]) for di in range(T)]

    return {
        "syms": syms,
        "sym_sectors": sym_sectors,
        "valid_bar": valid_bar,
        "open_m": open_m,
        "low_m": low_m,
        "close_m": close_m,
        "ma10_m": ma10_m,
        "ma20_m": ma20_m,
        "ma50_m": ma50_m,
        "atr14_m": atr14_m,
        "atr_pct_m": atr_pct_m,
        "rs6m_m": rs6m_m,
        "is_m3_m": is_m3_m,
        "is_m4_m": is_m4_m,
        "breadth_ma200": breadth_ma200,
        "daily": {
            "base_pb": _to_daily_idx_lists(trig_base_pb),
            "base_gc_full": _to_daily_idx_lists(trig_base_gc_full),
            "base_gc_half": _to_daily_idx_lists(trig_base_gc_half),
            "base_v3_adx": _to_daily_idx_lists(trig_base_v3_adx),
            "base_v3_er": _to_daily_idx_lists(trig_base_v3_er),
            "b1_base": _to_daily_idx_lists(trig_b1_base),
            "b1_strict": _to_daily_idx_lists(trig_b1_strict),
            "o1_base": _to_daily_idx_lists(trig_o1_base),
            "o1_sec_rs": _to_daily_idx_lists(trig_o1_sec_rs),
            "s4": _to_daily_idx_lists(trig_s4),
        },
    }


def _compute_pf(pnls: list[float]) -> float:
    wins = sum(p for p in pnls if p > 0)
    losses = sum(abs(p) for p in pnls if p < 0)
    if losses > 0:
        return round(wins / losses, 2)
    return 9.99 if wins > 0 else 0.0


def run_ablation_scenario(
    spy_df: pd.DataFrame,
    vix_df: pd.DataFrame | None,
    world: dict[str, Any],
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    cost_bps_rt: float = 12.0,
    idle_mode: str = "cash",
    base_mode: str = "baseline",
    b1_mode: str = "baseline",
    o1_sector_rs: bool = False,
    o1_fail_exit: str = "baseline",
    breadth_ma200_gate: bool = False,
    atr_pct_cap: bool = False,
    s4_mode: str = "off",
) -> dict[str, Any]:
    dates = spy_df.index
    spy_c = spy_df["close"].astype(float).to_numpy(dtype=float)
    spy_ma50 = spy_df["close"].astype(float).rolling(50, min_periods=50).mean().to_numpy(dtype=float)
    spy_ma200 = spy_df["close"].astype(float).rolling(200, min_periods=200).mean().to_numpy(dtype=float)
    spy_daily_ret = spy_df["close"].astype(float).pct_change().fillna(0.0).to_numpy(dtype=float)
    vix_c = (
        vix_df["close"].astype(float).reindex(dates, method="ffill").to_numpy(dtype=float)
        if vix_df is not None
        else None
    )

    sym_sectors = world["sym_sectors"]
    valid_bar = world["valid_bar"]
    open_m = world["open_m"]
    low_m = world["low_m"]
    close_m = world["close_m"]
    ma10_m = world["ma10_m"]
    ma20_m = world["ma20_m"]
    ma50_m = world["ma50_m"]
    atr14_m = world["atr14_m"]
    atr_pct_m = world["atr_pct_m"]
    rs6m_m = world["rs6m_m"]
    is_m3_m = world["is_m3_m"]
    is_m4_m = world["is_m4_m"]
    breadth_ma200 = world["breadth_ma200"]
    daily = world["daily"]

    start_ts = pd.Timestamp(start_date) if start_date else None
    end_ts = pd.Timestamp(end_date) if end_date else None

    cash = 100_000.0
    positions: dict[int, dict[str, Any]] = {}
    equity_curve: list[float] = []
    closed_trades: list[dict[str, Any]] = []

    cost_half = (cost_bps_rt / 10_000.0) / 2.0
    idle_daily_rate = 0.025 / 252.0
    spy_switch_cost = 0.0005
    prev_idle_in_spy = False
    max_positions = 6
    max_per_sector = 2
    max_sector_pct = 0.30

    for di in range(210, len(dates)):
        dt = dates[di]
        if start_ts is not None and dt < start_ts:
            continue
        if end_ts is not None and dt > end_ts:
            break

        macro = classify_macro_regime(float(spy_c[di]), float(spy_ma50[di]), float(spy_ma200[di]))
        regime = str(macro["regime"])
        allowed_tracks = set(macro["allowed_tracks"])
        regime_scale = float(macro["regime_scale"])
        allow_m4 = bool(macro["allow_m4"])

        vix_val = float(vix_c[di]) if (vix_c is not None and not np.isnan(vix_c[di])) else 18.0
        mkt_lvl = "high" if vix_val >= 25.0 else ("elevated" if vix_val >= 20.0 else "low")
        exp_cap = resolve_dynamic_exposure_cap(regime, mkt_lvl, base_cap=0.70, bull_cap=0.90)

        if breadth_ma200_gate:
            br = float(breadth_ma200[di - 1])
            if br < 0.25:
                exp_cap = min(exp_cap, 0.35)
            elif br < 0.40:
                exp_cap = min(exp_cap, 0.50)

        idle_in_spy = (idle_mode == "spy_bull_only" and spy_c[di - 1] > spy_ma200[di - 1])
        if idle_in_spy != prev_idle_in_spy and cash > 0:
            cash *= 1.0 - spy_switch_cost
        prev_idle_in_spy = idle_in_spy
        cash *= (1.0 + spy_daily_ret[di]) if idle_in_spy else (1.0 + idle_daily_rate)

        # 1. Manage open positions
        to_close: list[tuple[int, float, str]] = []
        for si, pos in positions.items():
            if not valid_bar[si, di]:
                continue
            pos["days_held"] += 1
            o_v = open_m[si, di]
            l_v = low_m[si, di]
            c_v = close_m[si, di]
            ma10_v = ma10_m[si, di]
            ma20_v = ma20_m[si, di]
            ma50_v = ma50_m[si, di]
            if ma20_v > ma50_v:
                pos["ever_ma20_gt_ma50"] = True
            cur_stop = pos["stop"]
            if l_v <= cur_stop:
                to_close.append((si, min(o_v, cur_stop), "stop"))
            elif (
                o1_fail_exit == "ma10_or_swing_low"
                and pos["track"] == "O1"
                and pos["days_held"] <= 5
                and c_v < pos["entry_price"]
                and (c_v < pos["entry_low"] or c_v < ma10_v)
            ):
                to_close.append((si, c_v, "o1_fail_bounce"))
            elif pos["ever_ma20_gt_ma50"] and ma20_v < ma50_v:
                to_close.append((si, c_v, "ma_cross"))

        for si, exit_p, reason in to_close:
            pos = positions.pop(si)
            net_exit = exit_p * (1.0 - cost_half)
            proceeds = pos["qty"] * net_exit
            cash += proceeds
            pnl_usd = proceeds - pos["cost_usd"]
            ret_pct = (net_exit / pos["entry_fill"]) - 1.0
            r_mult = (net_exit - pos["entry_fill"]) / max(pos["one_r"], 0.01)
            closed_trades.append(
                {
                    "track": pos["track"],
                    "regime": pos["entry_regime"],
                    "pnl_usd": pnl_usd,
                    "ret_pct": ret_pct,
                    "r_mult": r_mult,
                    "reason": reason,
                }
            )

        invested = 0.0
        for si, pos in positions.items():
            px = close_m[si, di] if valid_bar[si, di] else pos["last_px"]
            pos["last_px"] = px
            invested += pos["qty"] * px
        equity = cash + invested
        equity_curve.append(equity)

        if len(positions) >= max_positions:
            continue

        # 2. Gather candidates from precomputed daily index lists
        cand_map: dict[int, tuple[int, str, float]] = {}  # si -> (prio, track, size_scale)

        def _register(idxs: np.ndarray, prio: int, track: str, scale: float, check_m_grade: bool) -> None:
            for si_np in idxs:
                si = int(si_np)
                if si in positions:
                    continue
                if check_m_grade and not (is_m3_m[si, di] or (allow_m4 and is_m4_m[si, di])):
                    continue
                prev = cand_map.get(si)
                if prev is None or prio < prev[0]:
                    cand_map[si] = (prio, track, scale)

        if s4_mode != "only":
            if "Base" in allowed_tracks:
                if base_mode == "baseline":
                    _register(daily["base_pb"][di], 0, "Base", 1.0, True)
                    _register(daily["base_gc_full"][di], 3, "Base", 1.0, True)
                    _register(daily["base_gc_half"][di], 3, "Base", 0.5, True)
                elif base_mode == "v3_adx_pullback":
                    _register(daily["base_v3_adx"][di], 0, "Base", 1.0, True)
                elif base_mode == "v3_adx_er":
                    _register(daily["base_v3_er"][di], 0, "Base", 1.0, True)
            if "B1" in allowed_tracks:
                b1_key = "b1_base" if b1_mode == "baseline" else "b1_strict"
                _register(daily[b1_key][di], 1, "B1", 1.0, False)
            if "O1" in allowed_tracks:
                o1_key = "o1_sec_rs" if o1_sector_rs else "o1_base"
                _register(daily[o1_key][di], 2, "O1", 0.6, False)
            if s4_mode == "fusion" and regime != "bear":
                _register(daily["s4"][di], 4, "S4", 1.0, True)
        else:
            if regime != "bear":
                _register(daily["s4"][di], 0, "S4", 1.0, False)

        if not cand_map:
            continue

        cands: list[tuple[int, int, float, int, str, float]] = []
        for si, (prio, track, size_scale) in cand_map.items():
            if atr_pct_cap:
                ap = float(atr_pct_m[si, di])
                if ap > 0.065:
                    continue
                if ap > 0.045:
                    size_scale *= 0.5
            m_rank = 0 if is_m3_m[si, di] else 1
            cands.append((prio, m_rank, -float(rs6m_m[si, di]), si, track, size_scale))

        cands.sort(key=lambda x: (x[0], x[1], x[2]))
        for _, _, _, si, track, size_scale in cands:
            if len(positions) >= max_positions:
                break
            px = float(close_m[si, di])
            atr_v = max(float(atr14_m[si, di]), px * 0.005)
            stop_p = max(0.01, px - 3.0 * atr_v)
            one_r = max(px - stop_p, 0.01)
            rem_exp = max(0.0, equity * exp_cap - invested)
            base_qty = min(
                (equity * 0.01) / one_r,
                (equity * 0.15) / px,
                rem_exp / px,
            )
            qty = int(base_qty * size_scale * regime_scale)
            entry_fill = px * (1.0 + cost_half)
            cost_usd = qty * entry_fill
            if qty <= 0 or cost_usd > cash:
                continue

            sec = sym_sectors[si]
            if sec and sec.lower() not in ("other", "unknown"):
                sec_cnt = sum(1 for ps in positions if sym_sectors[ps] == sec)
                sec_val = sum(p["qty"] * p["last_px"] for ps, p in positions.items() if sym_sectors[ps] == sec)
                if sec_cnt + 1 > max_per_sector or (sec_val + cost_usd) / max(equity, 1.0) > max_sector_pct + 1e-6:
                    continue

            cash -= cost_usd
            invested += cost_usd
            positions[si] = {
                "qty": qty,
                "entry_price": px,
                "entry_low": float(low_m[si, di]),
                "entry_fill": entry_fill,
                "cost_usd": cost_usd,
                "stop": stop_p,
                "one_r": one_r,
                "track": track,
                "entry_regime": regime,
                "days_held": 0,
                "last_px": px,
                "ever_ma20_gt_ma50": bool(ma20_m[si, di] > ma50_m[si, di]),
            }

    eq = np.array(equity_curve, dtype=float)
    years = len(eq) / 252.0
    total_ret = eq[-1] / eq[0] - 1.0
    cagr = (eq[-1] / eq[0]) ** (1.0 / max(years, 0.1)) - 1.0
    peak = np.maximum.accumulate(eq)
    dd = eq / peak - 1.0
    max_dd = float(dd.min())
    daily_rets = np.diff(eq) / eq[:-1]
    sharpe = float(np.mean(daily_rets) / max(np.std(daily_rets), 1e-9) * math.sqrt(252.0))
    calmar = cagr / abs(max_dd) if max_dd < 0 else 0.0

    max_cl = 0
    cur_cl = 0
    for t in closed_trades:
        if t["pnl_usd"] < 0:
            cur_cl += 1
            max_cl = max(max_cl, cur_cl)
        else:
            cur_cl = 0

    by_track: dict[str, Any] = {}
    for tr in ("Base", "B1", "O1", "S4"):
        sub = [t for t in closed_trades if t["track"] == tr]
        pnls = [t["pnl_usd"] for t in sub]
        wins = [p for p in pnls if p > 0]
        by_track[tr] = {
            "trades": len(sub),
            "win_rate_pct": round(len(wins) / len(sub) * 100, 1) if sub else 0.0,
            "pf": _compute_pf(pnls),
            "avg_r": round(float(np.mean([t["r_mult"] for t in sub])), 2) if sub else 0.0,
            "net_pnl": round(sum(pnls), 0),
        }

    o1_sub = [t for t in closed_trades if t["track"] == "O1"]
    o1_sorted_wins = sorted([t for t in o1_sub if t["pnl_usd"] > 0], key=lambda x: x["pnl_usd"], reverse=True)
    top3_ids = {id(t) for t in o1_sorted_wins[:3]}
    o1_ex3 = [t for t in o1_sub if id(t) not in top3_ids]
    o1_by_regime: dict[str, Any] = {}
    for reg in ("bull", "neutral", "bear"):
        rsub = [t for t in o1_sub if t["regime"] == reg]
        rpnls = [t["pnl_usd"] for t in rsub]
        o1_by_regime[reg] = {
            "trades": len(rsub),
            "win_rate_pct": round(sum(1 for p in rpnls if p > 0) / len(rsub) * 100, 1) if rsub else 0.0,
            "pf": _compute_pf(rpnls),
            "avg_r": round(float(np.mean([t["r_mult"] for t in rsub])), 2) if rsub else 0.0,
        }

    all_pnls = [t["pnl_usd"] for t in closed_trades]
    return {
        "years": round(years, 2),
        "cagr_pct": round(cagr * 100, 2),
        "total_ret_pct": round(total_ret * 100, 1),
        "max_dd_pct": round(max_dd * 100, 2),
        "sharpe": round(sharpe, 2),
        "calmar": round(calmar, 2),
        "trades": len(closed_trades),
        "win_rate_pct": round(sum(1 for p in all_pnls if p > 0) / len(closed_trades) * 100, 1) if closed_trades else 0.0,
        "pf": _compute_pf(all_pnls),
        "avg_r": round(float(np.mean([t["r_mult"] for t in closed_trades])), 2) if closed_trades else 0.0,
        "max_consec_losses": max_cl,
        "by_track": by_track,
        "o1_audit": {
            "pf_all": _compute_pf([t["pnl_usd"] for t in o1_sub]),
            "pf_ex_top3": _compute_pf([t["pnl_usd"] for t in o1_ex3]),
            "avg_r_ex_top3": round(float(np.mean([t["r_mult"] for t in o1_ex3])), 2) if o1_ex3 else 0.0,
            "by_regime": o1_by_regime,
        },
    }


def main() -> None:
    t0 = time.time()
    spy_df = _load_best_parquet("SPY")
    if spy_df is None:
        raise SystemExit("SPY parquet not found")
    vix_df = _load_best_parquet("^VIX")
    sector_map = _load_sector_map()

    syms_raw: set[str] = set()
    for p in CACHE_DIR.glob("*_1d*.parquet"):
        sym = p.name.split("_1d")[0].upper()
        if sym.startswith("^") or sym in _EXCLUDE_NOISY or sym in ETF_EXCLUDE:
            continue
        syms_raw.add(sym)

    syms: list[str] = []
    aligned_list: list[dict[str, np.ndarray]] = []
    for sym in sorted(syms_raw):
        df = _load_best_parquet(sym)
        if df is not None and len(df) >= 500:
            syms.append(sym)
            aligned_list.append(_precompute_aligned_stock(df, spy_df.index))

    sec_covered = sum(1 for s in syms if sector_map.get(s, ""))
    print(
        f"Loaded {len(syms)} stocks (sector coverage: {sec_covered}/{len(syms)} = {sec_covered/max(len(syms),1):.1%}) "
        f"| SPY {str(spy_df.index[210])[:10]}..{str(spy_df.index[-1])[:10]} | prep {time.time()-t0:.1f}s"
    )

    world = _build_vectorized_world(spy_df, syms, aligned_list, sector_map)
    print(f"Vectorized world ready | elapsed {time.time()-t0:.1f}s")

    scenarios: list[tuple[str, dict[str, Any]]] = [
        ("0_Baseline_Cash", dict(idle_mode="cash")),
        ("1_Base_V3_ADX_Pullback", dict(idle_mode="cash", base_mode="v3_adx_pullback")),
        ("2_Base_V3_ADX_ER", dict(idle_mode="cash", base_mode="v3_adx_er")),
        ("3_B1_V3_Strict", dict(idle_mode="cash", b1_mode="v3_strict")),
        ("4_O1_SectorRS", dict(idle_mode="cash", o1_sector_rs=True)),
        ("5_O1_FailExit", dict(idle_mode="cash", o1_fail_exit="ma10_or_swing_low")),
        ("6_P0_BreadthMA200", dict(idle_mode="cash", breadth_ma200_gate=True)),
        ("7_P0_ATRPct_Sizing", dict(idle_mode="cash", atr_pct_cap=True)),
        ("8_S4_SectorLeader_Only", dict(idle_mode="cash", s4_mode="only")),
        ("9_S4_Fusion_With_3Track", dict(idle_mode="cash", s4_mode="fusion")),
        (
            "10_Combined_All_V3_Cash",
            dict(
                idle_mode="cash",
                base_mode="v3_adx_pullback",
                b1_mode="v3_strict",
                o1_sector_rs=True,
                breadth_ma200_gate=True,
                atr_pct_cap=True,
            ),
        ),
        ("11_Baseline_IdleSPY", dict(idle_mode="spy_bull_only")),
        (
            "12_Combined_All_V3_IdleSPY",
            dict(
                idle_mode="spy_bull_only",
                base_mode="v3_adx_pullback",
                b1_mode="v3_strict",
                o1_sector_rs=True,
                breadth_ma200_gate=True,
                atr_pct_cap=True,
            ),
        ),
    ]

    windows = [
        ("FULL", None, None),
        ("IS_2011_2020", None, "2020-12-31"),
        ("OOS_2021_2026", "2021-01-01", None),
    ]

    all_results: dict[str, Any] = {}
    for w_name, sd, ed in windows:
        w_res: dict[str, Any] = {}
        for s_name, kwargs in scenarios:
            w_res[s_name] = run_ablation_scenario(
                spy_df, vix_df, world,
                start_date=sd, end_date=ed, **kwargs,
            )
        all_results[w_name] = w_res
        print(f"Completed window {w_name} | total elapsed {time.time()-t0:.1f}s")

    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps(all_results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved results to {RESULTS_PATH}")

    for w_name in ("FULL", "IS_2011_2020", "OOS_2021_2026"):
        print(f"\n=== {w_name} ===")
        print(
            f"{'Scenario':<26} {'CAGR%':>6} {'MaxDD%':>7} {'Sharpe':>6} {'Calmar':>6} "
            f"{'Trades':>6} {'WR%':>5} {'PF':>5} {'AvgR':>5} | "
            f"{'Base(n/PF/R)':<16} {'B1(n/PF/R)':<16} {'O1(n/PF/R/ex3)':<18} {'S4(n/PF/R)':<14}"
        )
        for s_name, r in all_results[w_name].items():
            bt = r["by_track"]
            b_s = f"{bt['Base']['trades']}/{bt['Base']['pf']}/{bt['Base']['avg_r']}"
            b1_s = f"{bt['B1']['trades']}/{bt['B1']['pf']}/{bt['B1']['avg_r']}"
            o1_s = f"{bt['O1']['trades']}/{bt['O1']['pf']}/{bt['O1']['avg_r']}/{r['o1_audit']['pf_ex_top3']}"
            s4_s = f"{bt['S4']['trades']}/{bt['S4']['pf']}/{bt['S4']['avg_r']}"
            print(
                f"{s_name:<26} {r['cagr_pct']:>6.2f} {r['max_dd_pct']:>7.2f} {r['sharpe']:>6.2f} {r['calmar']:>6.2f} "
                f"{r['trades']:>6} {r['win_rate_pct']:>5.1f} {r['pf']:>5.2f} {r['avg_r']:>5.2f} | "
                f"{b_s:<16} {b1_s:<16} {o1_s:<18} {s4_s:<14}"
            )


if __name__ == "__main__":
    main()
