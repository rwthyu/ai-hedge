"""
B1 Deep Audit Backtest (Strictly Causal, T+1 Next-Open):
  Part 1: Loss Attribution on Baseline B1 trades across FULL / IS / OOS:
    - By GICS Sector
    - By Macro Regime (bull vs neutral) & VIX buckets
    - By Post-Breakout Day 1-5 Path (D1 return, D1 close vs breakout level, D1-D5 min return)
    - By T+1 Open Gap (observable before placing T+1 open order)
  Part 2: Isolated Stock-vs-Sector Relative Strength Verification on B1:
    - stock_ret63 > sec_ret63
    - stock_ret126 > sec_ret126
    - Both 63d & 126d > sector
    - Within-sector top 30% / top 20% 126d return
    - Plus causal gap sanity check (gap <= 1.5%)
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

RESULTS_PATH = BACKEND_DIR / "data" / "b1_deep_audit_results.json"


def _build_stock_vs_sector_masks(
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
    close_m = world["close_m"]
    daily_ret_m = np.vstack([np.where(np.isnan(a["daily_ret"]), 0.0, a["daily_ret"]) for a in aligned_list])

    # Stock 63d & 126d returns aligned to spy_dates
    close_df = pd.DataFrame(close_m.T, index=dates)
    stock_ret63_m = close_df.pct_change(63, fill_method=None).fillna(0.0).to_numpy(dtype=float).T
    stock_ret126_m = np.vstack([np.where(np.isnan(a["ret126"]), 0.0, a["ret126"]) for a in aligned_list])

    def _stack(key: str, fill: float = np.nan) -> np.ndarray:
        arr = np.vstack([a[key] for a in aligned_list])
        if not np.isnan(fill):
            arr = np.where(np.isnan(arr), fill, arr)
        return arr

    bar_age = _stack("bar_age", -1.0)
    adv_m = _stack("adv", 0.0)
    eligible = valid_bar & (bar_age >= 200) & (close_m >= 10.0) & (adv_m >= 50_000_000.0)

    sym_sectors = [sector_map.get(s, "") for s in syms]
    sectors = sorted({sec for sec in sym_sectors if sec and sec.lower() not in ("other", "unknown")})
    sec_indices = {sec: [i for i, s in enumerate(sym_sectors) if s == sec] for sec in sectors}
    sectors = [s for s in sectors if len(sec_indices[s]) >= 5]

    sec_ret63_m = np.full((N, T), np.nan, dtype=float)
    sec_ret126_m = np.full((N, T), np.nan, dtype=float)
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
        sr126 = (idx_s / idx_s.shift(126) - 1.0).fillna(0.0).to_numpy(dtype=float)
        for i in idxs:
            sec_ret63_m[i, :] = sr63
            sec_ret126_m[i, :] = sr126

    gt_sec63 = np.where(np.isnan(sec_ret63_m), True, stock_ret63_m > sec_ret63_m)
    gt_sec126 = np.where(np.isnan(sec_ret126_m), True, stock_ret126_m > sec_ret126_m)
    gt_both = gt_sec63 & gt_sec126

    sec_top30 = np.ones((N, T), dtype=bool)
    sec_top20 = np.ones((N, T), dtype=bool)
    for di in range(200, T):
        for sec in sectors:
            idxs = [i for i in sec_indices[sec] if eligible[i, di]]
            if len(idxs) >= 4:
                vals = stock_ret126_m[idxs, di]
                q70 = float(np.quantile(vals, 0.70))
                q80 = float(np.quantile(vals, 0.80))
                for i in idxs:
                    sec_top30[i, di] = stock_ret126_m[i, di] >= q70
                    sec_top20[i, di] = stock_ret126_m[i, di] >= q80

    # Precompute daily B1 index lists intersected with each sector RS mask
    b1_base_daily = world["daily"]["b1_base"]
    b1_masks = {
        "baseline": b1_base_daily,
        "gt_sec63": [np.array([i for i in idxs if gt_sec63[int(i), di]], dtype=int) for di, idxs in enumerate(b1_base_daily)],
        "gt_sec126": [np.array([i for i in idxs if gt_sec126[int(i), di]], dtype=int) for di, idxs in enumerate(b1_base_daily)],
        "gt_both": [np.array([i for i in idxs if gt_both[int(i), di]], dtype=int) for di, idxs in enumerate(b1_base_daily)],
        "sec_top30": [np.array([i for i in idxs if sec_top30[int(i), di]], dtype=int) for di, idxs in enumerate(b1_base_daily)],
        "sec_top20": [np.array([i for i in idxs if sec_top20[int(i), di]], dtype=int) for di, idxs in enumerate(b1_base_daily)],
    }

    # Prev 20-day high matrix for post-breakout D1 path check
    high_m = _stack("prev_high20")
    return {"b1_masks": b1_masks, "prev_high20_m": high_m}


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


def run_b1_audit_scenario(
    spy_df: pd.DataFrame,
    vix_df: pd.DataFrame | None,
    world: dict[str, Any],
    sec_vars: dict[str, Any],
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    b1_key: str = "baseline",
    max_open_gap_pct: float | None = None,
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
    b1_daily = sec_vars["b1_masks"][b1_key]
    prev_high20_m = sec_vars["prev_high20_m"]

    start_ts = pd.Timestamp(start_date) if start_date else None
    end_ts = pd.Timestamp(end_date) if end_date else None

    cash = 100_000.0
    positions: dict[int, dict[str, Any]] = {}
    # pending_orders: (si, track, size_scale, atr_sig, reg_scale, sig_regime, sig_vix, sig_close, brk_lvl)
    pending_orders: list[tuple[int, str, float, float, float, str, float, float, float]] = []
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
            for si, track, size_scale, atr_sig, eff_reg_scale, sig_reg, sig_vix, sig_close, brk_lvl in pending_orders:
                if len(positions) >= max_positions or si in positions or not valid_bar[si, di]:
                    continue
                px_open = float(open_m[si, di])
                if px_open <= 0 or np.isnan(px_open):
                    continue
                gap_pct = (px_open / max(sig_close, 1e-6) - 1.0) * 100.0
                if max_open_gap_pct is not None and track == "B1" and gap_pct > max_open_gap_pct:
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
                    "sector": sec or "Unknown",
                    "entry_regime": sig_reg,
                    "entry_vix": sig_vix,
                    "entry_gap_pct": gap_pct,
                    "breakout_level": brk_lvl,
                    "days_held": 0,
                    "d1_ret_pct": None,
                    "d1_below_brk": None,
                    "d1_5_rets": [],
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

            # Record Day 1-5 path diagnostics
            if pos["days_held"] <= 5:
                ret_from_entry = (c_v / pos["entry_price"] - 1.0) * 100.0
                pos["d1_5_rets"].append(ret_from_entry)
                if pos["days_held"] == 1:
                    pos["d1_ret_pct"] = ret_from_entry
                    pos["d1_below_brk"] = bool(c_v < pos["breakout_level"])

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
            d15 = pos["d1_5_rets"]
            closed_trades.append(
                {
                    "symbol": syms[si],
                    "track": pos["track"],
                    "sector": pos["sector"],
                    "entry_regime": pos["entry_regime"],
                    "entry_vix": pos["entry_vix"],
                    "entry_gap_pct": round(pos["entry_gap_pct"], 3),
                    "d1_ret_pct": round(pos["d1_ret_pct"], 3) if pos["d1_ret_pct"] is not None else 0.0,
                    "d1_below_brk": bool(pos["d1_below_brk"]),
                    "d1_5_min_ret_pct": round(min(d15), 3) if d15 else 0.0,
                    "d1_5_max_ret_pct": round(max(d15), 3) if d15 else 0.0,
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

        cand_map: dict[int, tuple[int, str, float]] = {}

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

        if "Base" in allowed_tracks:
            _register(daily["base_pb"][di], 0, "Base", 1.0, True)
            _register(daily["base_gc_full"][di], 3, "Base", 1.0, True)
            _register(daily["base_gc_half"][di], 3, "Base", 0.5, True)
        if "B1" in allowed_tracks:
            _register(b1_daily[di], 1, "B1", 1.0, False)
        if "O1" in allowed_tracks:
            _register(daily["o1_base"][di], 2, "O1", 0.6, False)

        if not cand_map:
            continue

        cands: list[tuple[int, int, float, int, str, float]] = []
        for si, (prio, track, size_scale) in cand_map.items():
            m_rank = 0 if is_m3_m[si, di] else 1
            cands.append((prio, m_rank, -float(rs6m_m[si, di]), si, track, size_scale))
        cands.sort(key=lambda x: (x[0], x[1], x[2]))

        pending_exp_cap = exp_cap
        pending_orders = [
            (
                si,
                track,
                size_scale,
                max(float(atr14_m[si, di]), float(close_m[si, di]) * 0.005),
                regime_scale,
                regime,
                vix_val,
                float(close_m[si, di]),
                float(prev_high20_m[si, di]) if not np.isnan(prev_high20_m[si, di]) else float(close_m[si, di]),
            )
            for _, _, _, si, track, size_scale in cands[:12]
        ]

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
    b1_trades = [t for t in closed_trades if t["track"] == "B1"]
    b1_summary = _summarize_group(b1_trades)

    return {
        "cagr_pct": round(cagr * 100, 2),
        "max_dd_pct": round(max_dd * 100, 2),
        "sharpe": round(sharpe, 2),
        "calmar": round(calmar, 2),
        **all_summary,
        "b1": b1_summary,
        "b1_trades_raw": b1_trades,
    }


def _compute_b1_attribution(b1_trades: list[dict[str, Any]]) -> dict[str, Any]:
    # 1. By Sector
    secs = sorted({t["sector"] for t in b1_trades})
    by_sector = {sec: _summarize_group([t for t in b1_trades if t["sector"] == sec]) for sec in secs}

    # 2. By Macro Regime & VIX
    by_regime = {
        reg: _summarize_group([t for t in b1_trades if t["entry_regime"] == reg])
        for reg in ("bull", "neutral")
    }
    by_vix = {
        "VIX<16": _summarize_group([t for t in b1_trades if t["entry_vix"] < 16.0]),
        "VIX_16_20": _summarize_group([t for t in b1_trades if 16.0 <= t["entry_vix"] < 20.0]),
        "VIX>=20": _summarize_group([t for t in b1_trades if t["entry_vix"] >= 20.0]),
    }

    # 3. By T+1 Open Gap
    by_gap = {
        "gap<-0.5%": _summarize_group([t for t in b1_trades if t["entry_gap_pct"] < -0.5]),
        "gap_-0.5_to_+0.5%": _summarize_group([t for t in b1_trades if -0.5 <= t["entry_gap_pct"] <= 0.5]),
        "gap_+0.5_to_+1.5%": _summarize_group([t for t in b1_trades if 0.5 < t["entry_gap_pct"] <= 1.5]),
        "gap>+1.5%": _summarize_group([t for t in b1_trades if t["entry_gap_pct"] > 1.5]),
    }

    # 4. By Post-Breakout D1-D5 Path
    by_d1_path = {
        "D1_ret>=0%": _summarize_group([t for t in b1_trades if t["d1_ret_pct"] >= 0.0]),
        "D1_ret<0%": _summarize_group([t for t in b1_trades if t["d1_ret_pct"] < 0.0]),
        "D1_hold_brk": _summarize_group([t for t in b1_trades if not t["d1_below_brk"]]),
        "D1_lose_brk": _summarize_group([t for t in b1_trades if t["d1_below_brk"]]),
        "D1_5_min>=-2%": _summarize_group([t for t in b1_trades if t["d1_5_min_ret_pct"] >= -2.0]),
        "D1_5_min<-2%": _summarize_group([t for t in b1_trades if t["d1_5_min_ret_pct"] < -2.0]),
    }

    return {
        "by_sector": by_sector,
        "by_regime": by_regime,
        "by_vix": by_vix,
        "by_gap": by_gap,
        "by_d1_path": by_d1_path,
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
    sec_vars = _build_stock_vs_sector_masks(spy_df, syms, world, aligned_list, sector_map)
    print(f"Prepared {len(syms)} stocks + sector RS masks | {time.time()-t0:.1f}s")

    windows = [
        ("FULL", None, None),
        ("IS_2012_2020", None, "2020-12-31"),
        ("OOS_2021_2026", "2021-01-01", None),
    ]

    scenarios: list[tuple[str, dict[str, Any]]] = [
        ("0_Baseline_T1", dict(b1_key="baseline")),
        ("1_B1_StockGtSec_63d", dict(b1_key="gt_sec63")),
        ("2_B1_StockGtSec_126d", dict(b1_key="gt_sec126")),
        ("3_B1_StockGtSec_Both", dict(b1_key="gt_both")),
        ("4_B1_StockSecTop30pct", dict(b1_key="sec_top30")),
        ("5_B1_StockSecTop20pct", dict(b1_key="sec_top20")),
        ("6_B1_Gap<=1.5%_Only", dict(b1_key="baseline", max_open_gap_pct=1.5)),
        ("7_B1_GtSec63_Gap<=1.5%", dict(b1_key="gt_sec63", max_open_gap_pct=1.5)),
    ]

    all_results: dict[str, Any] = {"attribution": {}, "scenarios": {}}
    for w_name, sd, ed in windows:
        w_res: dict[str, Any] = {}
        for s_name, kwargs in scenarios:
            res = run_b1_audit_scenario(
                spy_df, vix_df, world, sec_vars, start_date=sd, end_date=ed, **kwargs,
            )
            if s_name == "0_Baseline_T1":
                all_results["attribution"][w_name] = _compute_b1_attribution(res["b1_trades_raw"])
            res.pop("b1_trades_raw", None)
            w_res[s_name] = res
        all_results["scenarios"][w_name] = w_res

    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps(all_results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved results to {RESULTS_PATH} | total {time.time()-t0:.1f}s")

    print("\n=== PART 1: BASELINE B1 LOSS ATTRIBUTION (T+1 NEXT OPEN) ===")
    for w_name in ("FULL", "IS_2012_2020", "OOS_2021_2026"):
        att = all_results["attribution"][w_name]
        print(f"\n--- {w_name} ---")
        for dim in ("by_regime", "by_vix", "by_gap", "by_d1_path", "by_sector"):
            print(f"  [{dim}]")
            rows = sorted(att[dim].items(), key=lambda x: x[1]["net_pnl"], reverse=True)
            for k, v in rows:
                if v["trades"] == 0:
                    continue
                print(
                    f"    {k:<22} n={v['trades']:>3} WR={v['win_rate_pct']:>5.1f}% "
                    f"PF={v['pf']:>5.2f} PFex3={v['pf_ex_top3']:>5.2f} AvgR={v['avg_r']:>5.2f} PnL=${v['net_pnl']:>9.0f}"
                )

    print("\n=== PART 2: STOCK-VS-SECTOR RS & GAP FILTER VERIFICATION ===")
    for w_name in ("FULL", "IS_2012_2020", "OOS_2021_2026"):
        print(f"\n--- {w_name} ---")
        print(
            f"{'Scenario':<26} {'CAGR%':>6} {'MaxDD%':>7} {'Sharpe':>6} {'Calmar':>6} "
            f"{'PF':>5} {'PFex3':>5} | {'B1(n/WR%/PF/ex3/R)':<24}"
        )
        for s_name, r in all_results["scenarios"][w_name].items():
            b = r["b1"]
            b_s = f"{b['trades']}/{b['win_rate_pct']}/{b['pf']}/{b['pf_ex_top3']}/{b['avg_r']}"
            print(
                f"{s_name:<26} {r['cagr_pct']:>6.2f} {r['max_dd_pct']:>7.2f} {r['sharpe']:>6.2f} {r['calmar']:>6.2f} "
                f"{r['pf']:>5.2f} {r['pf_ex_top3']:>5.2f} | {b_s:<24}"
            )


if __name__ == "__main__":
    main()
