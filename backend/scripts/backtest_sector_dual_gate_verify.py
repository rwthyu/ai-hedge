"""
Macro + Sector Dual-Gate Verification Backtest (Strictly Causal, IS vs OOS):
Audits the 5-condition Strong Sector Dual-Gate (blocking weak/unknown sectors from Base & B1)
across:
  - Monthly MACD vs Weekly MACD
  - Close execution vs Next-Day Open (T+1 Open) execution
  - FULL (2012-2026) vs IS (<= 2020-12-31) vs OOS (>= 2021-01-01)
  - Outlier removal (PF excluding Top-3 largest winning trades)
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
from scripts.backtest_v3_research_ablation import (
    CACHE_DIR,
    ETF_EXCLUDE,
    _build_vectorized_world,
    _compute_pf,
    _precompute_aligned_stock,
)

RESULTS_PATH = BACKEND_DIR / "data" / "sector_dual_gate_verify_results.json"


def _compute_weekly_macd_aligned(df: pd.DataFrame, spy_dates: pd.DatetimeIndex) -> tuple[np.ndarray, np.ndarray]:
    """Strictly causal completed W-FRI MACD, effective starting next Monday."""
    close = df["close"].astype(float)
    w_close = close.resample("W-FRI").last().dropna()
    if len(w_close) < 28:
        n = len(spy_dates)
        return np.zeros(n, dtype=bool), np.zeros(n, dtype=bool)
    ema12 = w_close.ewm(span=12, adjust=False).mean()
    ema26 = w_close.ewm(span=26, adjust=False).mean()
    w_dif = ema12 - ema26
    w_dea = w_dif.ewm(span=9, adjust=False).mean()
    w_hist = w_dif - w_dea
    next_mon = w_dif.index + pd.Timedelta(days=3)
    dif_d = pd.Series(w_dif.to_numpy(), index=next_mon).reindex(spy_dates, method="ffill")
    dea_d = pd.Series(w_dea.to_numpy(), index=next_mon).reindex(spy_dates, method="ffill")
    hist_d = pd.Series(w_hist.to_numpy(), index=next_mon).reindex(spy_dates, method="ffill")
    prev_d = pd.Series(w_hist.shift(1).to_numpy(), index=next_mon).reindex(spy_dates, method="ffill")
    is_w3 = ((dif_d > dea_d) | ((dif_d > 0.0) & (hist_d > prev_d))).fillna(False).to_numpy(dtype=bool)
    is_w4 = ((dif_d > dea_d) | (hist_d > prev_d)).fillna(False).to_numpy(dtype=bool)
    return is_w3, is_w4


def _build_5cond_strong_sector_matrix(
    spy_df: pd.DataFrame,
    syms: list[str],
    world: dict[str, Any],
    aligned_list: list[dict[str, np.ndarray]],
    sector_map: dict[str, str],
) -> np.ndarray:
    """
    Build (N, T) boolean matrix `stock_sector_strong[si, di]`:
    True iff stock's GICS sector has >= 5 valid members on date `di` AND meets all 5 conditions:
      1. sec_idx > sec_ma200
      2. sec_ma50 > sec_ma200
      3. (sec_idx / spy_close) > MA50(sec_idx / spy_close)
      4. sec_ret63 > spy_ret63
      5. sec_breadth_ma50 >= 0.60
    Unknown sectors -> False.
    """
    dates = spy_df.index
    T = len(dates)
    N = len(syms)
    valid_bar = world["valid_bar"]
    close_m = world["close_m"]
    ma50_m = world["ma50_m"]
    daily_ret_m = np.vstack([np.where(np.isnan(a["daily_ret"]), 0.0, a["daily_ret"]) for a in aligned_list])

    spy_c = spy_df["close"].astype(float)
    spy_r63 = (spy_c / spy_c.shift(63) - 1.0).fillna(0.0).to_numpy(dtype=float)
    spy_c_arr = spy_c.to_numpy(dtype=float)

    sym_sectors = [sector_map.get(s, "") for s in syms]
    sectors = sorted({sec for sec in sym_sectors if sec and sec.lower() not in ("other", "unknown")})
    sec_indices = {sec: [i for i, s in enumerate(sym_sectors) if s == sec] for sec in sectors}
    sectors = [s for s in sectors if len(sec_indices[s]) >= 5]

    stock_sector_strong = np.zeros((N, T), dtype=bool)
    for sec in sectors:
        idxs = sec_indices[sec]
        sub_valid = valid_bar[idxs, :]
        sub_ret = np.where(sub_valid, daily_ret_m[idxs, :], np.nan)
        cnt_ret = sub_valid.sum(axis=0)
        mean_ret = np.zeros(T, dtype=float)
        has_any = cnt_ret > 0
        mean_ret[has_any] = np.nanmean(sub_ret[:, has_any], axis=0)

        idx_s = pd.Series(np.cumprod(1.0 + mean_ret), index=dates)
        sec_px = idx_s.to_numpy(dtype=float)
        sec_ma50 = idx_s.rolling(50, min_periods=50).mean().to_numpy(dtype=float)
        sec_ma200 = idx_s.rolling(200, min_periods=200).mean().to_numpy(dtype=float)
        sec_r63 = (idx_s / idx_s.shift(63) - 1.0).fillna(0.0).to_numpy(dtype=float)

        ratio_s = idx_s / spy_c.replace(0.0, np.nan)
        ratio_ma50 = ratio_s.rolling(50, min_periods=50).mean().to_numpy(dtype=float)
        ratio_arr = ratio_s.to_numpy(dtype=float)

        # Sector breadth above MA50 (>= 5 valid members required on day di)
        sub_c = close_m[idxs, :]
        sub_m50 = ma50_m[idxs, :]
        sub_has_m50 = sub_valid & (~np.isnan(sub_m50))
        m50_cnt = sub_has_m50.sum(axis=0)
        above_m50 = (sub_has_m50 & (sub_c > sub_m50)).sum(axis=0)
        breadth_m50 = np.where(m50_cnt >= 5, above_m50 / np.maximum(m50_cnt, 1), 0.0)

        cond1 = (~np.isnan(sec_ma200)) & (sec_px > sec_ma200)
        cond2 = (~np.isnan(sec_ma50)) & (~np.isnan(sec_ma200)) & (sec_ma50 > sec_ma200)
        cond3 = (~np.isnan(ratio_ma50)) & (ratio_arr > ratio_ma50) & (spy_c_arr > 0)
        cond4 = sec_r63 > spy_r63
        cond5 = (m50_cnt >= 5) & (breadth_m50 >= 0.60)
        sec_strong = cond1 & cond2 & cond3 & cond4 & cond5

        for i in idxs:
            stock_sector_strong[i, :] = sec_strong

    return stock_sector_strong


def _build_raw_b1_o1_daily(
    spy_df: pd.DataFrame,
    aligned_list: list[dict[str, np.ndarray]],
    world: dict[str, Any],
) -> tuple[list[np.ndarray], list[np.ndarray]]:
    """Build B1 and O1 daily trigger lists WITHOUT baking in monthly MACD (so monthly/weekly can share)."""
    T = len(spy_df.index)
    valid_bar = world["valid_bar"]
    close_m = world["close_m"]
    ma10_m = world["ma10_m"]
    ma20_m = world["ma20_m"]
    ma50_m = world["ma50_m"]
    rs6m_m = world["rs6m_m"]

    def _stack(key: str, fill: float = np.nan) -> np.ndarray:
        arr = np.vstack([a[key] for a in aligned_list])
        if not np.isnan(fill):
            arr = np.where(np.isnan(arr), fill, arr)
        return arr

    ma200_m = _stack("ma200")

    bar_age = _stack("bar_age", -1.0)
    adv_m = _stack("adv", 0.0)
    vol_ratio_m = _stack("vol_ratio", 1.0)
    bb_width_m = _stack("bb_width")
    bb_q40_m = _stack("bb_q40")
    prev_high20_m = _stack("prev_high20")
    obos_m = _stack("obos", 50.0)
    obos_prev_m = _stack("obos_prev", 50.0)

    eligible = valid_bar & (bar_age >= 200) & (close_m >= 10.0) & (adv_m >= 50_000_000.0)
    rs_top_mask = np.zeros_like(eligible, dtype=bool)
    for di in range(200, T):
        mask_d = eligible[:, di]
        if mask_d.sum() >= 20:
            cutoff = float(np.quantile(rs6m_m[mask_d, di], 0.85))
            rs_top_mask[:, di] = mask_d & (rs6m_m[:, di] >= cutoff)
        else:
            rs_top_mask[:, di] = mask_d

    core_gate = eligible & (~np.isnan(ma20_m)) & (~np.isnan(ma50_m)) & (~np.isnan(ma200_m)) & (ma50_m > ma200_m) & (close_m > ma200_m) & rs_top_mask
    dist20_m = close_m / np.maximum(ma20_m, 1e-6) - 1.0

    b1_raw = (
        core_gate
        & (close_m > ma50_m)
        & (~np.isnan(bb_width_m))
        & (~np.isnan(bb_q40_m))
        & (~np.isnan(prev_high20_m))
        & (bb_width_m <= bb_q40_m)
        & (close_m > prev_high20_m)
        & (vol_ratio_m >= 1.2)
        & (dist20_m <= 0.07)
    )
    o1_raw = core_gate & (obos_m > 20.0) & (obos_prev_m <= 20.0) & (close_m > ma10_m)
    return [np.flatnonzero(b1_raw[:, di]) for di in range(T)], [np.flatnonzero(o1_raw[:, di]) for di in range(T)]


def run_verify_scenario(
    spy_df: pd.DataFrame,
    vix_df: pd.DataFrame | None,
    world: dict[str, Any],
    stock_sector_strong: np.ndarray,
    is_w3_m: np.ndarray,
    is_w4_m: np.ndarray,
    b1_raw_daily: list[np.ndarray],
    o1_raw_daily: list[np.ndarray],
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    macd_tf: str = "monthly",
    dual_gate: bool = False,
    exec_mode: str = "close",
    idle_mode: str = "cash",
    cost_bps_rt: float = 12.0,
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

    syms = world["syms"]
    sym_sectors = world["sym_sectors"]
    valid_bar = world["valid_bar"]
    open_m = world["open_m"]
    low_m = world["low_m"]
    close_m = world["close_m"]
    ma20_m = world["ma20_m"]
    ma50_m = world["ma50_m"]
    atr14_m = world["atr14_m"]
    rs6m_m = world["rs6m_m"]
    daily = world["daily"]

    grade3_m = world["is_m3_m"] if macd_tf == "monthly" else is_w3_m
    grade4_m = world["is_m4_m"] if macd_tf == "monthly" else is_w4_m

    start_ts = pd.Timestamp(start_date) if start_date else None
    end_ts = pd.Timestamp(end_date) if end_date else None

    cash = 100_000.0
    positions: dict[int, dict[str, Any]] = {}
    pending_orders: list[tuple[int, str, float, float, float, str]] = []  # (si, track, size_scale, atr_sig, reg_scale, sig_regime)
    pending_exp_cap: float = 0.70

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

        # Idle accrual on cash
        idle_in_spy = (idle_mode == "spy_bull_only" and spy_c[di - 1] > spy_ma200[di - 1])
        if idle_in_spy != prev_idle_in_spy and cash > 0:
            cash *= 1.0 - spy_switch_cost
        prev_idle_in_spy = idle_in_spy
        cash *= (1.0 + spy_daily_ret[di]) if idle_in_spy else (1.0 + idle_daily_rate)

        # If next_open mode: fill pending orders from di-1 at today's open
        if exec_mode == "next_open" and pending_orders:
            cur_inv = sum(p["qty"] * p["last_px"] for p in positions.values())
            eq_open = cash + cur_inv
            for si, track, size_scale, atr_sig, eff_reg_scale, sig_reg in pending_orders:
                if len(positions) >= max_positions or si in positions or not valid_bar[si, di]:
                    continue
                px_open = float(open_m[si, di])
                if px_open <= 0 or np.isnan(px_open):
                    continue
                stop_p = max(0.01, px_open - 3.0 * atr_sig)
                one_r = max(px_open - stop_p, 0.01)
                rem_exp = max(0.0, eq_open * pending_exp_cap - cur_inv)
                base_qty = min(
                    (eq_open * 0.01) / one_r,
                    (eq_open * 0.15) / px_open,
                    rem_exp / px_open,
                )
                qty = int(base_qty * size_scale * eff_reg_scale)
                entry_fill = px_open * (1.0 + cost_half)
                cost_usd = qty * entry_fill
                if qty <= 0 or cost_usd > cash:
                    continue
                sec = sym_sectors[si]
                if sec and sec.lower() not in ("other", "unknown"):
                    sec_cnt = sum(1 for ps in positions if sym_sectors[ps] == sec)
                    sec_val = sum(p["qty"] * p["last_px"] for ps, p in positions.items() if sym_sectors[ps] == sec)
                    if sec_cnt + 1 > max_per_sector or (sec_val + cost_usd) / max(eq_open, 1.0) > max_sector_pct + 1e-6:
                        continue
                cash -= cost_usd
                cur_inv += cost_usd
                positions[si] = {
                    "qty": qty,
                    "entry_price": px_open,
                    "entry_fill": entry_fill,
                    "cost_usd": cost_usd,
                    "stop": stop_p,
                    "one_r": one_r,
                    "track": track,
                    "entry_regime": sig_reg,
                    "entry_date": str(dt)[:10],
                    "last_px": px_open,
                    "ever_ma20_gt_ma50": bool(ma20_m[si, di] > ma50_m[si, di]),
                }
            pending_orders = []

        # 1. Manage open positions
        to_close: list[tuple[int, float, str]] = []
        for si, pos in positions.items():
            if not valid_bar[si, di]:
                continue
            o_v = open_m[si, di]
            l_v = low_m[si, di]
            c_v = close_m[si, di]
            ma20_v = ma20_m[si, di]
            ma50_v = ma50_m[si, di]
            if ma20_v > ma50_v:
                pos["ever_ma20_gt_ma50"] = True
            cur_stop = pos["stop"]
            if l_v <= cur_stop:
                to_close.append((si, min(o_v, cur_stop), "stop"))
            elif pos["ever_ma20_gt_ma50"] and ma20_v < ma50_v:
                to_close.append((si, c_v, "ma_cross"))

        for si, exit_p, reason in to_close:
            pos = positions.pop(si)
            net_exit = exit_p * (1.0 - cost_half)
            proceeds = pos["qty"] * net_exit
            cash += proceeds
            pnl_usd = proceeds - pos["cost_usd"]
            r_mult = (net_exit - pos["entry_fill"]) / max(pos["one_r"], 0.01)
            closed_trades.append(
                {
                    "symbol": syms[si],
                    "track": pos["track"],
                    "entry_date": pos["entry_date"],
                    "exit_date": str(dt)[:10],
                    "pnl_usd": pnl_usd,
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

        macro = classify_macro_regime(float(spy_c[di]), float(spy_ma50[di]), float(spy_ma200[di]))
        regime = str(macro["regime"])
        allowed_tracks = set(macro["allowed_tracks"])
        regime_scale = float(macro["regime_scale"])
        allow_m4 = bool(macro["allow_m4"])

        vix_val = float(vix_c[di]) if (vix_c is not None and not np.isnan(vix_c[di])) else 18.0
        mkt_lvl = "high" if vix_val >= 25.0 else ("elevated" if vix_val >= 20.0 else "low")
        exp_cap = resolve_dynamic_exposure_cap(regime, mkt_lvl, base_cap=0.70, bull_cap=0.90)

        # 2. Gather candidates at close of day di
        cand_map: dict[int, tuple[int, str, float]] = {}

        def _register(idxs: np.ndarray, prio: int, track: str, scale: float, *, allow_b4: bool, check_sector: bool) -> None:
            for si_np in idxs:
                si = int(si_np)
                if si in positions:
                    continue
                if check_sector and dual_gate and not stock_sector_strong[si, di]:
                    continue
                if allow_b4:
                    if not (grade3_m[si, di] or (allow_m4 and grade4_m[si, di])):
                        continue
                else:
                    if not grade3_m[si, di]:
                        continue
                prev = cand_map.get(si)
                if prev is None or prio < prev[0]:
                    cand_map[si] = (prio, track, scale)

        if "Base" in allowed_tracks:
            _register(daily["base_pb"][di], 0, "Base", 1.0, allow_b4=True, check_sector=True)
            _register(daily["base_gc_full"][di], 3, "Base", 1.0, allow_b4=True, check_sector=True)
            _register(daily["base_gc_half"][di], 3, "Base", 0.5, allow_b4=True, check_sector=True)
        if "B1" in allowed_tracks:
            _register(b1_raw_daily[di], 1, "B1", 1.0, allow_b4=False, check_sector=True)
        if "O1" in allowed_tracks:
            _register(o1_raw_daily[di], 2, "O1", 0.6, allow_b4=False, check_sector=False)

        if not cand_map:
            continue

        cands: list[tuple[int, int, float, int, str, float]] = []
        for si, (prio, track, size_scale) in cand_map.items():
            m_rank = 0 if grade3_m[si, di] else 1
            cands.append((prio, m_rank, -float(rs6m_m[si, di]), si, track, size_scale))
        cands.sort(key=lambda x: (x[0], x[1], x[2]))

        if exec_mode == "next_open":
            pending_exp_cap = exp_cap
            pending_orders = [
                (si, track, size_scale, max(float(atr14_m[si, di]), float(close_m[si, di]) * 0.005), regime_scale, regime)
                for _, _, _, si, track, size_scale in cands[:12]
            ]
        else:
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
                    "entry_fill": entry_fill,
                    "cost_usd": cost_usd,
                    "stop": stop_p,
                    "one_r": one_r,
                    "track": track,
                    "entry_regime": regime,
                    "entry_date": str(dt)[:10],
                    "last_px": px,
                    "ever_ma20_gt_ma50": bool(ma20_m[si, di] > ma50_m[si, di]),
                }

    eq = np.array(equity_curve, dtype=float)
    years = len(eq) / 252.0
    cagr = (eq[-1] / eq[0]) ** (1.0 / max(years, 0.1)) - 1.0
    peak = np.maximum.accumulate(eq)
    dd = eq / peak - 1.0
    max_dd = float(dd.min())
    daily_rets = np.diff(eq) / eq[:-1]
    sharpe = float(np.mean(daily_rets) / max(np.std(daily_rets), 1e-9) * math.sqrt(252.0))
    calmar = cagr / abs(max_dd) if max_dd < 0 else 0.0

    by_track: dict[str, Any] = {}
    for tr in ("Base", "B1", "O1"):
        sub = [t for t in closed_trades if t["track"] == tr]
        pnls = [t["pnl_usd"] for t in sub]
        by_track[tr] = {
            "trades": len(sub),
            "win_rate_pct": round(sum(1 for p in pnls if p > 0) / len(sub) * 100, 1) if sub else 0.0,
            "pf": _compute_pf(pnls),
            "avg_r": round(float(np.mean([t["r_mult"] for t in sub])), 2) if sub else 0.0,
            "net_pnl": round(sum(pnls), 0),
        }

    # Outlier audit (all trades & B1 trades)
    all_pnls = [t["pnl_usd"] for t in closed_trades]
    sorted_wins = sorted([t for t in closed_trades if t["pnl_usd"] > 0], key=lambda x: x["pnl_usd"], reverse=True)
    top3_ids = {id(t) for t in sorted_wins[:3]}
    ex3_pnls = [t["pnl_usd"] for t in closed_trades if id(t) not in top3_ids]

    b1_sub = [t for t in closed_trades if t["track"] == "B1"]
    b1_wins = sorted([t for t in b1_sub if t["pnl_usd"] > 0], key=lambda x: x["pnl_usd"], reverse=True)
    b1_top3_ids = {id(t) for t in b1_wins[:3]}
    b1_ex3_pnls = [t["pnl_usd"] for t in b1_sub if id(t) not in b1_top3_ids]
    b1_gross_profit = sum(t["pnl_usd"] for t in b1_sub if t["pnl_usd"] > 0)
    b1_top3_sum = sum(t["pnl_usd"] for t in b1_wins[:3])

    return {
        "years": round(years, 2),
        "cagr_pct": round(cagr * 100, 2),
        "max_dd_pct": round(max_dd * 100, 2),
        "sharpe": round(sharpe, 2),
        "calmar": round(calmar, 2),
        "trades": len(closed_trades),
        "win_rate_pct": round(sum(1 for p in all_pnls if p > 0) / len(closed_trades) * 100, 1) if closed_trades else 0.0,
        "pf": _compute_pf(all_pnls),
        "pf_ex_top3": _compute_pf(ex3_pnls),
        "avg_r": round(float(np.mean([t["r_mult"] for t in closed_trades])), 2) if closed_trades else 0.0,
        "by_track": by_track,
        "b1_audit": {
            "pf_all": _compute_pf([t["pnl_usd"] for t in b1_sub]),
            "pf_ex_top3": _compute_pf(b1_ex3_pnls),
            "top3_gross_share_pct": round(b1_top3_sum / b1_gross_profit * 100, 1) if b1_gross_profit > 0 else 0.0,
            "top3_trades": [
                {
                    "symbol": t["symbol"],
                    "entry_date": t["entry_date"],
                    "exit_date": t["exit_date"],
                    "pnl_usd": round(t["pnl_usd"], 0),
                    "r_mult": round(t["r_mult"], 2),
                }
                for t in b1_wins[:3]
            ],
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
    w3_list: list[np.ndarray] = []
    w4_list: list[np.ndarray] = []
    for sym in sorted(syms_raw):
        df = _load_best_parquet(sym)
        if df is not None and len(df) >= 500:
            syms.append(sym)
            aligned_list.append(_precompute_aligned_stock(df, spy_df.index))
            w3, w4 = _compute_weekly_macd_aligned(df, spy_df.index)
            w3_list.append(w3)
            w4_list.append(w4)

    world = _build_vectorized_world(spy_df, syms, aligned_list, sector_map)
    is_w3_m = np.vstack(w3_list)
    is_w4_m = np.vstack(w4_list)
    stock_sector_strong = _build_5cond_strong_sector_matrix(spy_df, syms, world, aligned_list, sector_map)
    b1_raw_daily, o1_raw_daily = _build_raw_b1_o1_daily(spy_df, aligned_list, world)
    print(f"Prepared {len(syms)} stocks + 5-cond strong sector matrix + weekly MACD | {time.time()-t0:.1f}s")

    scenarios: list[tuple[str, dict[str, Any]]] = [
        ("M1_Monthly_Base_Close", dict(macd_tf="monthly", dual_gate=False, exec_mode="close", idle_mode="cash")),
        ("M2_Monthly_DualGate_Close", dict(macd_tf="monthly", dual_gate=True, exec_mode="close", idle_mode="cash")),
        ("M3_Monthly_Base_NextOpen", dict(macd_tf="monthly", dual_gate=False, exec_mode="next_open", idle_mode="cash")),
        ("M4_Monthly_DualGate_NextOpen", dict(macd_tf="monthly", dual_gate=True, exec_mode="next_open", idle_mode="cash")),
        ("W1_Weekly_Base_Close", dict(macd_tf="weekly", dual_gate=False, exec_mode="close", idle_mode="cash")),
        ("W2_Weekly_DualGate_Close", dict(macd_tf="weekly", dual_gate=True, exec_mode="close", idle_mode="cash")),
        ("W3_Weekly_Base_NextOpen", dict(macd_tf="weekly", dual_gate=False, exec_mode="next_open", idle_mode="cash")),
        ("W4_Weekly_DualGate_NextOpen", dict(macd_tf="weekly", dual_gate=True, exec_mode="next_open", idle_mode="cash")),
        ("S1_Monthly_Base_IdleSPY_T1", dict(macd_tf="monthly", dual_gate=False, exec_mode="next_open", idle_mode="spy_bull_only")),
        ("S2_Monthly_DualGate_IdleSPY_T1", dict(macd_tf="monthly", dual_gate=True, exec_mode="next_open", idle_mode="spy_bull_only")),
    ]

    windows = [
        ("FULL", None, None),
        ("IS_2012_2020", None, "2020-12-31"),
        ("OOS_2021_2026", "2021-01-01", None),
    ]

    all_results: dict[str, Any] = {}
    for w_name, sd, ed in windows:
        w_res: dict[str, Any] = {}
        for s_name, kwargs in scenarios:
            w_res[s_name] = run_verify_scenario(
                spy_df, vix_df, world, stock_sector_strong, is_w3_m, is_w4_m, b1_raw_daily, o1_raw_daily,
                start_date=sd, end_date=ed, **kwargs,
            )
        all_results[w_name] = w_res

    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps(all_results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved results to {RESULTS_PATH} | total {time.time()-t0:.1f}s")

    for w_name in ("FULL", "IS_2012_2020", "OOS_2021_2026"):
        print(f"\n=== {w_name} ===")
        print(
            f"{'Scenario':<30} {'CAGR%':>6} {'MaxDD%':>7} {'Sharpe':>6} {'Calmar':>6} "
            f"{'Trades':>6} {'WR%':>5} {'PF':>5} {'PFex3':>5} {'AvgR':>5} | "
            f"{'Base(n/PF/R)':<14} {'B1(n/PF/ex3/top3%)':<22} {'O1(n/PF/R)':<14}"
        )
        for s_name, r in all_results[w_name].items():
            bt = r["by_track"]
            ba = r["b1_audit"]
            b_s = f"{bt['Base']['trades']}/{bt['Base']['pf']}/{bt['Base']['avg_r']}"
            b1_s = f"{bt['B1']['trades']}/{ba['pf_all']}/{ba['pf_ex_top3']}/{ba['top3_gross_share_pct']}%"
            o1_s = f"{bt['O1']['trades']}/{bt['O1']['pf']}/{bt['O1']['avg_r']}"
            print(
                f"{s_name:<30} {r['cagr_pct']:>6.2f} {r['max_dd_pct']:>7.2f} {r['sharpe']:>6.2f} {r['calmar']:>6.2f} "
                f"{r['trades']:>6} {r['win_rate_pct']:>5.1f} {r['pf']:>5.2f} {r['pf_ex_top3']:>5.2f} {r['avg_r']:>5.2f} | "
                f"{b_s:<14} {b1_s:<22} {o1_s:<14}"
            )


if __name__ == "__main__":
    main()
