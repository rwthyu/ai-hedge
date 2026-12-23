"""
Base Track Pullback Deep Audit & Quality Improvement Backtest (Strictly Causal, T+1 Next-Open):
  Part 1: Baseline Base Track Attribution across FULL / IS / OOS:
    - By sub_track (base_pb, base_gc_full, base_gc_half)
    - By volume shrink (vol_shrink_3d), green body (close > open), close_pos, pullback depth (low vs MA20),
      MA20 slope (ma20_rising), ADX/DI (adx14 >= 20 & +DI > -DI), T+1 open gap, exit reason, and GICS sector.
  Part 2: Base Pullback Quality Filters & Expansion Variants (A1-A8, B1-B4) vs Baseline across FULL / IS / OOS.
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

RESULTS_PATH = BACKEND_DIR / "data" / "base_pullback_audit_results.json"


def _build_base_variants(
    spy_df: pd.DataFrame,
    syms: list[str],
    world: dict[str, Any],
    aligned_list: list[dict[str, np.ndarray]],
    sector_map: dict[str, str],
) -> dict[str, Any]:
    dates = spy_df.index
    T = len(dates)
    N = len(syms)

    valid_bar = world["valid_bar"]
    open_m = world["open_m"]
    low_m = world["low_m"]
    close_m = world["close_m"]
    ma20_m = world["ma20_m"]
    ma50_m = world["ma50_m"]
    rs6m_m = world["rs6m_m"]

    def _stack(key: str, fill: float = np.nan) -> np.ndarray:
        arr = np.vstack([a[key] for a in aligned_list])
        if not np.isnan(fill):
            arr = np.where(np.isnan(arr), fill, arr)
        return arr

    bar_age = _stack("bar_age", -1.0)
    adv_m = _stack("adv", 0.0)
    ma200_m = _stack("ma200")
    vol_ratio_m = _stack("vol_ratio", 1.0)
    vol_shrink_m = _stack("vol_shrink_3d", 0.0) > 0.5
    close_pos_m = _stack("close_pos", 0.5)
    adx14_m = _stack("adx14", 0.0)
    plus_di_m = _stack("plus_di", 0.0)
    minus_di_m = _stack("minus_di", 0.0)
    rsi14_m = _stack("rsi14", 50.0)
    is_gc_m = _stack("is_gc", 0.0) > 0.5
    daily_ret_m = _stack("daily_ret", 0.0)

    dist20_m = close_m / np.maximum(ma20_m, 1e-6) - 1.0
    ma20_5d_ago = np.full_like(ma20_m, np.nan)
    ma20_5d_ago[:, 5:] = ma20_m[:, :-5]
    ma20_rising_m = (~np.isnan(ma20_5d_ago)) & (ma20_m > ma20_5d_ago)

    eligible = valid_bar & (bar_age >= 200) & (close_m >= 10.0) & (adv_m >= 50_000_000.0)
    rs_top_mask = np.zeros((N, T), dtype=bool)
    for di in range(200, T):
        mask_d = eligible[:, di]
        if mask_d.sum() >= 20:
            cutoff = float(np.quantile(rs6m_m[mask_d, di], 0.85))
            rs_top_mask[:, di] = mask_d & (rs6m_m[:, di] >= cutoff)
        else:
            rs_top_mask[:, di] = mask_d

    gate_3t = (
        eligible
        & (~np.isnan(ma20_m))
        & (~np.isnan(ma50_m))
        & (~np.isnan(ma200_m))
        & (ma50_m > ma200_m)
        & (close_m > ma200_m)
        & rs_top_mask
    )

    # Stock vs Sector 63d RS
    close_df = pd.DataFrame(close_m.T, index=dates)
    stock_ret63_m = close_df.pct_change(63, fill_method=None).fillna(0.0).to_numpy(dtype=float).T
    sym_sectors = [sector_map.get(s, "") for s in syms]
    sectors = sorted({sec for sec in sym_sectors if sec and sec.lower() not in ("other", "unknown")})
    sec_indices = {sec: [i for i, s in enumerate(sym_sectors) if s == sec] for sec in sectors}
    sectors = [s for s in sectors if len(sec_indices[s]) >= 5]

    sec_ret63_m = np.full((N, T), np.nan, dtype=float)
    for sec in sectors:
        idxs = sec_indices[sec]
        sub_valid = valid_bar[idxs, :]
        sub_ret = np.where(sub_valid, daily_ret_m[idxs, :], np.nan)
        cnt = sub_valid.sum(axis=0)
        mean_ret = np.zeros(T, dtype=float)
        has_any = cnt > 0
        mean_ret[has_any] = np.nanmean(sub_ret[:, has_any], axis=0)
        idx_s = pd.Series(np.cumprod(1.0 + mean_ret), index=dates)
        sr63 = (idx_s / idx_s.shift(63) - 1.0).fillna(0.0).to_numpy(dtype=float)
        for i in idxs:
            sec_ret63_m[i, :] = sr63
    gt_sec63_m = np.where(np.isnan(sec_ret63_m), True, stock_ret63_m > sec_ret63_m)

    # Any-GC delayed pullback (5..35 bars after any MA20/50 golden cross) & quality-filtered variant
    any_gc_pb_m = np.zeros((N, T), dtype=bool)
    any_gc_pb_qual_m = np.zeros((N, T), dtype=bool)
    for si in range(N):
        pending_idx = -999
        pending_q_idx = -999
        for i in range(1, T):
            if not valid_bar[si, i] or np.isnan(ma20_m[si, i]) or np.isnan(ma50_m[si, i]):
                continue
            if ma20_m[si, i] < ma50_m[si, i]:
                pending_idx = -999
                pending_q_idx = -999
            if is_gc_m[si, i]:
                pending_idx = i
                pending_q_idx = i
            base_pb_cond = (
                ma20_m[si, i] > ma50_m[si, i]
                and low_m[si, i] <= ma20_m[si, i] * 1.02
                and close_m[si, i] > ma20_m[si, i]
                and dist20_m[si, i] <= 0.05
                and rsi14_m[si, i] <= 68.0
            )
            if 5 <= i - pending_idx <= 35 and base_pb_cond:
                any_gc_pb_m[si, i] = True
                pending_idx = -999
            if (
                5 <= i - pending_q_idx <= 35
                and base_pb_cond
                and vol_shrink_m[si, i]
                and close_m[si, i] > open_m[si, i]
                and close_pos_m[si, i] >= 0.55
                and ma20_rising_m[si, i]
            ):
                any_gc_pb_qual_m[si, i] = True
                pending_q_idx = -999

    any_gc_pb_m &= gate_3t
    any_gc_pb_qual_m &= gate_3t

    # Trend-precision pullback with 20-bar cooldown
    raw_prec = (
        gate_3t
        & (ma20_m > ma50_m)
        & ma20_rising_m
        & (adx14_m >= 20.0)
        & (plus_di_m > minus_di_m)
        & vol_shrink_m
        & (close_m > open_m)
        & (close_pos_m >= 0.60)
        & (low_m <= ma20_m * 1.01)
        & (low_m >= ma20_m * 0.975)
        & (close_m > ma20_m)
        & (dist20_m <= 0.035)
        & (rsi14_m <= 65.0)
    )
    trend_prec_pb_m = np.zeros((N, T), dtype=bool)
    for si in range(N):
        last_trig = -999
        for i in range(T):
            if raw_prec[si, i] and (i - last_trig >= 20):
                trend_prec_pb_m[si, i] = True
                last_trig = i

    def _to_daily(mask: np.ndarray) -> list[np.ndarray]:
        return [np.flatnonzero(mask[:, di]) for di in range(T)]

    # Reconstruct base_pb mask from world daily lists
    base_pb_mask = np.zeros((N, T), dtype=bool)
    for di, idxs in enumerate(world["daily"]["base_pb"]):
        if len(idxs) > 0:
            base_pb_mask[idxs, di] = True

    base_gc_full_mask = np.zeros((N, T), dtype=bool)
    for di, idxs in enumerate(world["daily"]["base_gc_full"]):
        if len(idxs) > 0:
            base_gc_full_mask[idxs, di] = True

    base_gc_half_mask = np.zeros((N, T), dtype=bool)
    for di, idxs in enumerate(world["daily"]["base_gc_half"]):
        if len(idxs) > 0:
            base_gc_half_mask[idxs, di] = True

    return {
        "vol_ratio_m": vol_ratio_m,
        "vol_shrink_m": vol_shrink_m,
        "close_pos_m": close_pos_m,
        "adx14_m": adx14_m,
        "plus_di_m": plus_di_m,
        "minus_di_m": minus_di_m,
        "dist20_m": dist20_m,
        "ma20_rising_m": ma20_rising_m,
        "gt_sec63_m": gt_sec63_m,
        "daily": {
            "base_pb": world["daily"]["base_pb"],
            "base_pb_vol_shrink": _to_daily(base_pb_mask & vol_shrink_m),
            "base_pb_green": _to_daily(base_pb_mask & (close_m > open_m)),
            "base_pb_cpos60": _to_daily(base_pb_mask & (close_pos_m >= 0.60)),
            "base_pb_tight": _to_daily(base_pb_mask & (low_m >= ma20_m * 0.975) & (dist20_m <= 0.035)),
            "base_pb_ma20_rising": _to_daily(base_pb_mask & ma20_rising_m),
            "base_pb_qual_combo": _to_daily(base_pb_mask & vol_shrink_m & (close_m > open_m) & ma20_rising_m),
            "base_pb_sec63": _to_daily(base_pb_mask & gt_sec63_m),
            "base_gc_full_sec63": _to_daily(base_gc_full_mask & gt_sec63_m),
            "base_gc_half_sec63": _to_daily(base_gc_half_mask & gt_sec63_m),
            "any_gc_pb": _to_daily(any_gc_pb_m),
            "any_gc_pb_qual": _to_daily(any_gc_pb_qual_m),
            "trend_prec_pb": _to_daily(trend_prec_pb_m),
        },
    }


def _summarize_group(trades: list[dict[str, Any]]) -> dict[str, Any]:
    if not trades:
        return {"trades": 0, "win_rate_pct": 0.0, "pf": 0.0, "pf_ex_top3": 0.0, "avg_r": 0.0, "net_pnl": 0.0}
    pnls = [t["pnl_usd"] for t in trades]
    wins = sorted([t for t in trades if t["pnl_usd"] > 0], key=lambda x: x["pnl_usd"], reverse=True)
    top3_ids = {id(t) for t in wins[:3]}
    ex3_pnls = [t["pnl_usd"] for t in trades if id(t) not in top3_ids]
    return {
        "trades": len(trades),
        "win_rate_pct": round(len(wins) / len(trades) * 100, 1),
        "pf": _compute_pf(pnls),
        "pf_ex_top3": _compute_pf(ex3_pnls),
        "avg_r": round(float(np.mean([t["r_mult"] for t in trades])), 2),
        "net_pnl": round(sum(pnls), 0),
    }


def run_base_audit_scenario(
    spy_df: pd.DataFrame,
    vix_df: pd.DataFrame | None,
    world: dict[str, Any],
    base_vars: dict[str, Any],
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    pb_key: str = "base_pb",
    extra_pb_key: str | None = None,
    base_sec63_only: bool = False,
    max_base_gap_pct: float | None = None,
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
    is_m3_m = world["is_m3_m"]
    is_m4_m = world["is_m4_m"]
    daily = world["daily"]
    b_daily = base_vars["daily"]

    vol_ratio_m = base_vars["vol_ratio_m"]
    vol_shrink_m = base_vars["vol_shrink_m"]
    close_pos_m = base_vars["close_pos_m"]
    adx14_m = base_vars["adx14_m"]
    plus_di_m = base_vars["plus_di_m"]
    minus_di_m = base_vars["minus_di_m"]
    dist20_m = base_vars["dist20_m"]
    ma20_rising_m = base_vars["ma20_rising_m"]

    start_ts = pd.Timestamp(start_date) if start_date else None
    end_ts = pd.Timestamp(end_date) if end_date else None

    cash = 100_000.0
    positions: dict[int, dict[str, Any]] = {}
    # pending_orders: (si, track, sub_track, size_scale, atr_sig, eff_reg_scale, sig_reg, sig_vix, sig_close, diag)
    pending_orders: list[tuple[int, str, str, float, float, float, str, float, float, dict[str, Any]]] = []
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

        idle_in_spy = (idle_mode == "spy_bull_only" and spy_c[di - 1] > spy_ma200[di - 1])
        if idle_in_spy != prev_idle_in_spy and cash > 0:
            cash *= 1.0 - spy_switch_cost
        prev_idle_in_spy = idle_in_spy
        cash *= (1.0 + spy_daily_ret[di]) if idle_in_spy else (1.0 + idle_daily_rate)

        if pending_orders:
            cur_inv = sum(p["qty"] * p["last_px"] for p in positions.values())
            eq_open = cash + cur_inv
            for si, track, sub_track, size_scale, atr_sig, eff_reg_scale, sig_reg, sig_vix, sig_close, diag in pending_orders:
                if len(positions) >= max_positions or si in positions or not valid_bar[si, di]:
                    continue
                px_open = float(open_m[si, di])
                if px_open <= 0 or np.isnan(px_open):
                    continue
                gap_pct = (px_open / max(sig_close, 1e-6) - 1.0) * 100.0
                if max_base_gap_pct is not None and track == "Base" and gap_pct > max_base_gap_pct:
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
                    "sub_track": sub_track,
                    "sector": sec or "Unknown",
                    "entry_regime": sig_reg,
                    "entry_vix": sig_vix,
                    "entry_gap_pct": gap_pct,
                    "diag": diag,
                    "days_held": 0,
                    "last_px": px_open,
                    "ever_ma20_gt_ma50": bool(ma20_m[si, di] > ma50_m[si, di]),
                }
            pending_orders = []

        to_close: list[tuple[int, float, str]] = []
        for si, pos in positions.items():
            if not valid_bar[si, di]:
                continue
            pos["days_held"] += 1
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
                    "sub_track": pos["sub_track"],
                    "sector": pos["sector"],
                    "entry_regime": pos["entry_regime"],
                    "entry_vix": pos["entry_vix"],
                    "entry_gap_pct": round(pos["entry_gap_pct"], 3),
                    "pnl_usd": pnl_usd,
                    "r_mult": r_mult,
                    "reason": reason,
                    **pos["diag"],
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

        cand_map: dict[int, tuple[float, str, str, float]] = {}

        def _register(idxs: np.ndarray, prio: float, track: str, sub_track: str, scale: float, check_m_grade: bool) -> None:
            for si_np in idxs:
                si = int(si_np)
                if si in positions:
                    continue
                if check_m_grade and not (is_m3_m[si, di] or (allow_m4 and is_m4_m[si, di])):
                    continue
                prev = cand_map.get(si)
                if prev is None or prio < prev[0]:
                    cand_map[si] = (prio, track, sub_track, scale)

        if "Base" in allowed_tracks:
            _register(b_daily[pb_key][di], 0.0, "Base", "base_pb", 1.0, True)
            if extra_pb_key is not None:
                _register(b_daily[extra_pb_key][di], 1.5, "Base", "base_extra_pb", 1.0, True)
            gc_full_k = "base_gc_full_sec63" if base_sec63_only else "base_gc_full"
            gc_half_k = "base_gc_half_sec63" if base_sec63_only else "base_gc_half"
            src_full = b_daily[gc_full_k][di] if base_sec63_only else daily["base_gc_full"][di]
            src_half = b_daily[gc_half_k][di] if base_sec63_only else daily["base_gc_half"][di]
            _register(src_full, 3.0, "Base", "base_gc_full", 1.0, True)
            _register(src_half, 3.0, "Base", "base_gc_half", 0.5, True)
        if "B1" in allowed_tracks:
            _register(daily["b1_base"][di], 1.0, "B1", "b1", 1.0, False)
        if "O1" in allowed_tracks:
            _register(daily["o1_base"][di], 2.0, "O1", "o1", 0.6, False)

        if not cand_map:
            continue

        cands: list[tuple[float, int, float, int, str, str, float]] = []
        for si, (prio, track, sub_track, size_scale) in cand_map.items():
            m_rank = 0 if is_m3_m[si, di] else 1
            cands.append((prio, m_rank, -float(rs6m_m[si, di]), si, track, sub_track, size_scale))
        cands.sort(key=lambda x: (x[0], x[1], x[2]))

        pending_exp_cap = exp_cap
        pending_orders = []
        for _, _, _, si, track, sub_track, size_scale in cands[:12]:
            diag = {
                "vol_shrink_3d": bool(vol_shrink_m[si, di]),
                "vol_ratio": round(float(vol_ratio_m[si, di]), 2),
                "green_body": bool(close_m[si, di] > open_m[si, di]),
                "close_pos": round(float(close_pos_m[si, di]), 2),
                "low_vs_ma20_pct": round((float(low_m[si, di]) / max(float(ma20_m[si, di]), 1e-6) - 1.0) * 100.0, 2),
                "dist20_pct": round(float(dist20_m[si, di]) * 100.0, 2),
                "ma20_rising": bool(ma20_rising_m[si, di]),
                "adx_ok": bool(adx14_m[si, di] >= 20.0 and plus_di_m[si, di] > minus_di_m[si, di]),
            }
            pending_orders.append(
                (
                    si,
                    track,
                    sub_track,
                    size_scale,
                    max(float(atr14_m[si, di]), float(close_m[si, di]) * 0.005),
                    regime_scale,
                    regime,
                    vix_val,
                    float(close_m[si, di]),
                    diag,
                )
            )

    eq = np.array(equity_curve, dtype=float)
    years = len(eq) / 252.0
    cagr = (eq[-1] / eq[0]) ** (1.0 / max(years, 0.1)) - 1.0
    peak = np.maximum.accumulate(eq)
    dd = eq / peak - 1.0
    max_dd = float(dd.min())
    daily_rets = np.diff(eq) / eq[:-1]
    sharpe = float(np.mean(daily_rets) / max(np.std(daily_rets), 1e-9) * math.sqrt(252.0))
    calmar = cagr / abs(max_dd) if max_dd < 0 else 0.0

    all_summary = _summarize_group(closed_trades)
    base_trades = [t for t in closed_trades if t["track"] == "Base"]
    base_pb_trades = [t for t in base_trades if t["sub_track"] in ("base_pb", "base_extra_pb")]
    b1_trades = [t for t in closed_trades if t["track"] == "B1"]

    return {
        "cagr_pct": round(cagr * 100, 2),
        "max_dd_pct": round(max_dd * 100, 2),
        "sharpe": round(sharpe, 2),
        "calmar": round(calmar, 2),
        **all_summary,
        "base": _summarize_group(base_trades),
        "base_pb": _summarize_group(base_pb_trades),
        "b1": _summarize_group(b1_trades),
        "base_trades_raw": base_trades,
    }


def _compute_base_attribution(base_trades: list[dict[str, Any]]) -> dict[str, Any]:
    secs = sorted({t["sector"] for t in base_trades})
    return {
        "by_sub_track": {
            st: _summarize_group([t for t in base_trades if t["sub_track"] == st])
            for st in ("base_pb", "base_gc_full", "base_gc_half")
        },
        "by_vol_shrink": {
            "vol_shrink_yes": _summarize_group([t for t in base_trades if t["vol_shrink_3d"]]),
            "vol_shrink_no": _summarize_group([t for t in base_trades if not t["vol_shrink_3d"]]),
        },
        "by_green_body": {
            "green_body_yes": _summarize_group([t for t in base_trades if t["green_body"]]),
            "green_body_no": _summarize_group([t for t in base_trades if not t["green_body"]]),
        },
        "by_close_pos": {
            "cpos>=0.60": _summarize_group([t for t in base_trades if t["close_pos"] >= 0.60]),
            "cpos<0.60": _summarize_group([t for t in base_trades if t["close_pos"] < 0.60]),
        },
        "by_low_vs_ma20": {
            "low_vs_ma20>=-2.5%": _summarize_group([t for t in base_trades if t["low_vs_ma20_pct"] >= -2.5]),
            "low_vs_ma20<-2.5%": _summarize_group([t for t in base_trades if t["low_vs_ma20_pct"] < -2.5]),
        },
        "by_ma20_rising": {
            "ma20_rising_yes": _summarize_group([t for t in base_trades if t["ma20_rising"]]),
            "ma20_rising_no": _summarize_group([t for t in base_trades if not t["ma20_rising"]]),
        },
        "by_adx_ok": {
            "adx>=20_+DI>-DI": _summarize_group([t for t in base_trades if t["adx_ok"]]),
            "adx_weak": _summarize_group([t for t in base_trades if not t["adx_ok"]]),
        },
        "by_gap": {
            "gap<=1.5%": _summarize_group([t for t in base_trades if t["entry_gap_pct"] <= 1.5]),
            "gap>1.5%": _summarize_group([t for t in base_trades if t["entry_gap_pct"] > 1.5]),
        },
        "by_reason": {
            r: _summarize_group([t for t in base_trades if t["reason"] == r])
            for r in ("stop", "ma_cross")
        },
        "by_sector": {sec: _summarize_group([t for t in base_trades if t["sector"] == sec]) for sec in secs},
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

    world = _build_vectorized_world(spy_df, syms, aligned_list, sector_map)
    base_vars = _build_base_variants(spy_df, syms, world, aligned_list, sector_map)
    print(f"Prepared {len(syms)} stocks + Base pullback variants | {time.time()-t0:.1f}s")

    windows = [
        ("FULL", None, None),
        ("IS_2012_2020", None, "2020-12-31"),
        ("OOS_2021_2026", "2021-01-01", None),
    ]

    scenarios: list[tuple[str, dict[str, Any]]] = [
        ("0_Baseline_T1", dict(pb_key="base_pb")),
        ("A1_PB_VolShrink", dict(pb_key="base_pb_vol_shrink")),
        ("A2_PB_GreenBody", dict(pb_key="base_pb_green")),
        ("A3_PB_ClosePos60", dict(pb_key="base_pb_cpos60")),
        ("A4_PB_TightDepth", dict(pb_key="base_pb_tight")),
        ("A5_PB_MA20Rising", dict(pb_key="base_pb_ma20_rising")),
        ("A6_Base_Gap<=1.5%", dict(pb_key="base_pb", max_base_gap_pct=1.5)),
        ("A7_Base_StockGtSec63", dict(pb_key="base_pb_sec63", base_sec63_only=True)),
        ("A8_PB_QualityCombo", dict(pb_key="base_pb_qual_combo")),
        ("B1_AnyGC_PB_Raw", dict(pb_key="any_gc_pb")),
        ("B2_AnyGC_PB_Qual", dict(pb_key="any_gc_pb_qual")),
        ("B3_AnyGC_PB_Qual_SubB1", dict(pb_key="base_pb", extra_pb_key="any_gc_pb_qual")),
        ("B4_TrendPrecPB_SubB1", dict(pb_key="base_pb", extra_pb_key="trend_prec_pb")),
    ]

    all_results: dict[str, Any] = {"attribution": {}, "scenarios": {}}
    for w_name, sd, ed in windows:
        w_res: dict[str, Any] = {}
        for s_name, kwargs in scenarios:
            res = run_base_audit_scenario(
                spy_df, vix_df, world, base_vars, start_date=sd, end_date=ed, **kwargs,
            )
            if s_name == "0_Baseline_T1":
                all_results["attribution"][w_name] = _compute_base_attribution(res["base_trades_raw"])
            res.pop("base_trades_raw", None)
            w_res[s_name] = res
        all_results["scenarios"][w_name] = w_res

    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps(all_results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved results to {RESULTS_PATH} | total {time.time()-t0:.1f}s")

    print("\n=== PART 1: BASELINE BASE TRACK DEEP ATTRIBUTION (T+1 NEXT OPEN) ===")
    for w_name in ("FULL", "IS_2012_2020", "OOS_2021_2026"):
        att = all_results["attribution"][w_name]
        print(f"\n--- {w_name} ---")
        for dim in (
            "by_sub_track",
            "by_vol_shrink",
            "by_green_body",
            "by_close_pos",
            "by_low_vs_ma20",
            "by_ma20_rising",
            "by_adx_ok",
            "by_gap",
            "by_reason",
            "by_sector",
        ):
            print(f"  [{dim}]")
            rows = sorted(att[dim].items(), key=lambda x: x[1]["net_pnl"], reverse=True)
            for k, v in rows:
                if v["trades"] == 0:
                    continue
                print(
                    f"    {k:<22} n={v['trades']:>3} WR={v['win_rate_pct']:>5.1f}% "
                    f"PF={v['pf']:>5.2f} PFex3={v['pf_ex_top3']:>5.2f} AvgR={v['avg_r']:>5.2f} PnL=${v['net_pnl']:>9.0f}"
                )

    print("\n=== PART 2: BASE PULLBACK QUALITY & EXPANSION VARIANTS (T+1 NEXT OPEN) ===")
    for w_name in ("FULL", "IS_2012_2020", "OOS_2021_2026"):
        print(f"\n--- {w_name} ---")
        print(
            f"{'Scenario':<24} {'CAGR%':>6} {'MaxDD%':>7} {'Sharpe':>6} {'Calmar':>6} "
            f"{'PF':>5} {'PFex3':>5} | {'Base(n/WR%/PF/ex3/R)':<24} | {'PB(n/WR%/PF/R)':<18} | {'B1(n/PF)':<9}"
        )
        for s_name, r in all_results["scenarios"][w_name].items():
            b = r["base"]
            pb = r["base_pb"]
            b1 = r["b1"]
            b_s = f"{b['trades']}/{b['win_rate_pct']}/{b['pf']}/{b['pf_ex_top3']}/{b['avg_r']}"
            pb_s = f"{pb['trades']}/{pb['win_rate_pct']}/{pb['pf']}/{pb['avg_r']}"
            b1_s = f"{b1['trades']}/{b1['pf']}"
            print(
                f"{s_name:<24} {r['cagr_pct']:>6.2f} {r['max_dd_pct']:>7.2f} {r['sharpe']:>6.2f} {r['calmar']:>6.2f} "
                f"{r['pf']:>5.2f} {r['pf_ex_top3']:>5.2f} | {b_s:<24} | {pb_s:<18} | {b1_s:<9}"
            )


if __name__ == "__main__":
    main()
