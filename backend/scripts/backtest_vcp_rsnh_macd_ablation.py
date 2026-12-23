"""
VCP + RS-Line New High + Price-Action PEAD (EP Flag) + Monthly MACD Ablation (Strictly Causal, T+1 Next-Open):
Evaluates across FULL (2012-2026), IS (<= 2020-12-31), and OOS (>= 2021-01-01):
  Part A: Removing or relaxing Monthly MACD (M1-M5)
  Part B: VCP Volatility Contraction + RS-Line New High (V1-V6)
  Part C: Price-Action PEAD / Episodic Pivot (EP) Gap-Up Flag Proxy (E1-E2)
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

RESULTS_PATH = BACKEND_DIR / "data" / "vcp_rsnh_macd_ablation_results.json"


def _build_research_features(
    spy_df: pd.DataFrame,
    syms: list[str],
    world: dict[str, Any],
    aligned_list: list[dict[str, np.ndarray]],
) -> dict[str, Any]:
    dates = spy_df.index
    T = len(dates)
    N = len(syms)

    valid_bar = world["valid_bar"]
    open_m = world["open_m"]
    low_m = world["low_m"]
    close_m = world["close_m"]
    ma10_m = world["ma10_m"]
    ma20_m = world["ma20_m"]
    ma50_m = world["ma50_m"]
    is_m3_m = world["is_m3_m"]
    is_m4_m = world["is_m4_m"]
    rs6m_m = world["rs6m_m"]

    def _stack(key: str, fill: float = np.nan) -> np.ndarray:
        arr = np.vstack([a[key] for a in aligned_list])
        if not np.isnan(fill):
            arr = np.where(np.isnan(arr), fill, arr)
        return arr

    bar_age = _stack("bar_age", -1.0)
    adv_m = _stack("adv", 0.0)
    ma200_m = _stack("ma200")
    high_m = _stack("high")
    prev_close_m = _stack("prev_close")
    vol_ratio_m = _stack("vol_ratio", 1.0)
    bb_width_m = _stack("bb_width")
    bb_q40_m = _stack("bb_q40")
    prev_high20_m = _stack("prev_high20")
    obos_m = _stack("obos", 50.0)
    obos_prev_m = _stack("obos_prev", 50.0)

    dist20_m = close_m / np.maximum(ma20_m, 1e-6) - 1.0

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

    # 1. RS-Line New High (60d / 120d)
    spy_c = spy_df["close"].astype(float).to_numpy(dtype=float)
    rs_line = close_m / np.maximum(spy_c[None, :], 1e-6)
    rs_df = pd.DataFrame(rs_line.T, index=dates)
    rs_max60 = rs_df.rolling(60, min_periods=40).max().to_numpy(dtype=float).T
    rs_max120 = rs_df.rolling(120, min_periods=40).max().to_numpy(dtype=float).T
    rs_nh60_m = (~np.isnan(rs_max60)) & (rs_line >= rs_max60 * 0.995)
    rs_nh120_m = (~np.isnan(rs_max120)) & (rs_line >= rs_max120 * 0.995)

    # 2. VCP Contraction + Breakout
    high_df = pd.DataFrame(high_m.T, index=dates)
    low_df = pd.DataFrame(low_m.T, index=dates)
    close_df = pd.DataFrame(close_m.T, index=dates)
    vr_df = pd.DataFrame(vol_ratio_m.T, index=dates)

    range_10d = ((high_df.rolling(10, min_periods=10).max() - low_df.rolling(10, min_periods=10).min()) / close_df.replace(0.0, np.nan)).to_numpy(dtype=float).T
    range_40d = ((high_df.rolling(40, min_periods=40).max() - low_df.rolling(40, min_periods=40).min()) / close_df.replace(0.0, np.nan)).to_numpy(dtype=float).T

    tr_m = np.maximum(
        high_m - low_m,
        np.maximum(np.abs(high_m - prev_close_m), np.abs(low_m - prev_close_m)),
    )
    tr_df = pd.DataFrame(tr_m.T, index=dates)
    atr5_m = tr_df.ewm(alpha=1.0 / 5.0, min_periods=5, adjust=False).mean().to_numpy(dtype=float).T
    atr20_m = tr_df.ewm(alpha=1.0 / 20.0, min_periods=20, adjust=False).mean().to_numpy(dtype=float).T
    vol_dry_prev_m = (vr_df.shift(1).rolling(5, min_periods=5).mean() <= 0.90).fillna(False).to_numpy(dtype=bool).T

    vcp_no_macd_m = (
        gate_3t
        & (close_m > ma50_m)
        & (~np.isnan(range_10d))
        & (~np.isnan(range_40d))
        & (range_10d <= 0.55 * range_40d)
        & (range_10d <= 0.12)
        & (~np.isnan(atr5_m))
        & (~np.isnan(atr20_m))
        & (atr5_m <= 0.85 * atr20_m)
        & vol_dry_prev_m
        & (~np.isnan(prev_high20_m))
        & (close_m > prev_high20_m)
        & (vol_ratio_m >= 1.2)
        & (dist20_m <= 0.07)
    )
    vcp_m = vcp_no_macd_m & is_m3_m
    vcp_rsnh60_m = vcp_m & rs_nh60_m
    vcp_no_macd_rsnh60_m = vcp_no_macd_m & rs_nh60_m

    # 3. Price-Action PEAD / Episodic Pivot (EP) Gap-Up Flag Proxy
    ep_flag_no_macd_m = np.zeros((N, T), dtype=bool)
    for si in range(N):
        ep_idx = -999
        ep_low = 0.0
        ep_high = 0.0
        for i in range(1, T):
            if not valid_bar[si, i] or np.isnan(prev_close_m[si, i]) or prev_close_m[si, i] <= 0:
                continue
            gap = open_m[si, i] / prev_close_m[si, i] - 1.0
            if gap >= 0.05 and close_m[si, i] > open_m[si, i] and vol_ratio_m[si, i] >= 2.0:
                ep_idx = i
                ep_low = low_m[si, i]
                ep_high = high_m[si, i]
                continue
            if 3 <= i - ep_idx <= 12:
                if close_m[si, i] < ep_low:
                    ep_idx = -999
                elif close_m[si, i] > ep_high and vol_ratio_m[si, i] >= 1.1 and dist20_m[si, i] <= 0.10:
                    ep_flag_no_macd_m[si, i] = True
                    ep_idx = -999
    ep_flag_no_macd_m &= gate_3t
    ep_flag_m = ep_flag_no_macd_m & is_m3_m

    # 4. B1 / O1 Monthly MACD variants
    b1_common = (
        gate_3t
        & (close_m > ma50_m)
        & (~np.isnan(bb_width_m))
        & (~np.isnan(bb_q40_m))
        & (~np.isnan(prev_high20_m))
        & (bb_width_m <= bb_q40_m)
        & (close_m > prev_high20_m)
        & (vol_ratio_m >= 1.2)
        & (dist20_m <= 0.07)
    )
    b1_base_m = b1_common & is_m3_m
    b1_no_macd_m = b1_common
    b1_m4_m = b1_common & is_m4_m

    o1_common = gate_3t & (obos_m > 20.0) & (obos_prev_m <= 20.0) & (close_m > ma10_m)
    o1_base_m = o1_common & is_m3_m
    o1_no_macd_m = o1_common
    o1_m4_m = o1_common & is_m4_m

    def _to_daily(mask: np.ndarray) -> list[np.ndarray]:
        return [np.flatnonzero(mask[:, di]) for di in range(T)]

    return {
        "daily": {
            "b1_base": _to_daily(b1_base_m),
            "b1_no_macd": _to_daily(b1_no_macd_m),
            "b1_m4": _to_daily(b1_m4_m),
            "b1_rsnh60": _to_daily(b1_base_m & rs_nh60_m),
            "b1_rsnh120": _to_daily(b1_base_m & rs_nh120_m),
            "o1_base": _to_daily(o1_base_m),
            "o1_no_macd": _to_daily(o1_no_macd_m),
            "o1_m4": _to_daily(o1_m4_m),
            "vcp": _to_daily(vcp_m),
            "vcp_rsnh60": _to_daily(vcp_rsnh60_m),
            "vcp_no_macd_rsnh60": _to_daily(vcp_no_macd_rsnh60_m),
            "ep_flag": _to_daily(ep_flag_m),
            "ep_flag_no_macd": _to_daily(ep_flag_no_macd_m),
        }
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


def run_research_scenario(
    spy_df: pd.DataFrame,
    vix_df: pd.DataFrame | None,
    world: dict[str, Any],
    res_vars: dict[str, Any],
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    base_check_m_grade: bool = True,
    b1_key: str = "b1_base",
    o1_key: str = "o1_base",
    track4_key: str | None = None,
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
    w_daily = world["daily"]
    r_daily = res_vars["daily"]

    start_ts = pd.Timestamp(start_date) if start_date else None
    end_ts = pd.Timestamp(end_date) if end_date else None

    cash = 100_000.0
    positions: dict[int, dict[str, Any]] = {}
    pending_orders: list[tuple[int, str, float, float, float, str]] = []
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
                    "entry_fill": entry_fill,
                    "cost_usd": cost_usd,
                    "stop": stop_p,
                    "one_r": one_r,
                    "track": track,
                    "last_px": px_open,
                    "ever_ma20_gt_ma50": bool(ma20_m[si, di] > ma50_m[si, di]),
                }
            pending_orders = []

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
                    "track": pos["track"],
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

        cand_map: dict[int, tuple[float, str, float]] = {}

        def _register(idxs: np.ndarray, prio: float, track: str, scale: float, check_m_grade: bool) -> None:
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
            _register(w_daily["base_pb"][di], 0.0, "Base", 1.0, base_check_m_grade)
            _register(w_daily["base_gc_full"][di], 3.0, "Base", 1.0, base_check_m_grade)
            _register(w_daily["base_gc_half"][di], 3.0, "Base", 0.5, base_check_m_grade)
        if "B1" in allowed_tracks:
            _register(r_daily[b1_key][di], 1.0, "B1", 1.0, False)
        if "O1" in allowed_tracks:
            _register(r_daily[o1_key][di], 2.0, "O1", 0.6, False)
        if track4_key is not None and regime in ("bull", "neutral"):
            _register(r_daily[track4_key][di], 2.5, "T4", 1.0, False)

        if not cand_map:
            continue

        cands: list[tuple[float, int, float, int, str, float]] = []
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
    return {
        "cagr_pct": round(cagr * 100, 2),
        "max_dd_pct": round(max_dd * 100, 2),
        "sharpe": round(sharpe, 2),
        "calmar": round(calmar, 2),
        **all_summary,
        "Base": _summarize_group([t for t in closed_trades if t["track"] == "Base"]),
        "B1": _summarize_group([t for t in closed_trades if t["track"] == "B1"]),
        "O1": _summarize_group([t for t in closed_trades if t["track"] == "O1"]),
        "T4": _summarize_group([t for t in closed_trades if t["track"] == "T4"]),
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
    res_vars = _build_research_features(spy_df, syms, world, aligned_list)
    print(f"Prepared {len(syms)} stocks + VCP/RSNH/EP/MACD features | {time.time()-t0:.1f}s")

    windows = [
        ("FULL", None, None),
        ("IS_2012_2020", None, "2020-12-31"),
        ("OOS_2021_2026", "2021-01-01", None),
    ]

    scenarios: list[tuple[str, dict[str, Any]]] = [
        ("0_Baseline_T1", dict()),
        ("M1_NoMACD_All", dict(base_check_m_grade=False, b1_key="b1_no_macd", o1_key="o1_no_macd")),
        ("M2_NoMACD_B1Only", dict(b1_key="b1_no_macd")),
        ("M3_NoMACD_BaseOnly", dict(base_check_m_grade=False)),
        ("M4_NoMACD_O1Only", dict(o1_key="o1_no_macd")),
        ("M5_RelaxToM4_All", dict(b1_key="b1_m4", o1_key="o1_m4")),
        ("V1_B1_Plus_RSNH60", dict(b1_key="b1_rsnh60")),
        ("V2_B1_Plus_RSNH120", dict(b1_key="b1_rsnh120")),
        ("V3_VCP_Replace_B1", dict(b1_key="vcp")),
        ("V4_VCP_Track4_SubB1O1", dict(track4_key="vcp")),
        ("V5_VCP_RSNH60_SubB1O1", dict(track4_key="vcp_rsnh60")),
        ("V6_VCP_NoMACD_SubB1O1", dict(track4_key="vcp_no_macd_rsnh60")),
        ("E1_EP_Flag_SubB1O1", dict(track4_key="ep_flag")),
        ("E2_EP_Flag_NoMACD_SubB1O1", dict(track4_key="ep_flag_no_macd")),
    ]

    all_results: dict[str, Any] = {}
    for w_name, sd, ed in windows:
        w_res: dict[str, Any] = {}
        for s_name, kwargs in scenarios:
            w_res[s_name] = run_research_scenario(
                spy_df, vix_df, world, res_vars, start_date=sd, end_date=ed, **kwargs
            )
        all_results[w_name] = w_res

    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps(all_results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved results to {RESULTS_PATH} | total {time.time()-t0:.1f}s")

    for w_name in ("FULL", "IS_2012_2020", "OOS_2021_2026"):
        print(f"\n=== {w_name} ===")
        print(
            f"{'Scenario':<26} {'CAGR%':>6} {'MaxDD%':>7} {'Sharpe':>6} {'Calmar':>6} "
            f"{'N':>4} {'WR%':>5} {'PF':>5} {'ex3':>5} | {'Base(n/WR/PF)':<14} | {'B1(n/WR/PF)':<14} | {'O1(n/WR/PF)':<14} | {'T4(n/WR/PF/R)':<16}"
        )
        for s_name, r in all_results[w_name].items():
            bs = r["Base"]
            b1 = r["B1"]
            o1 = r["O1"]
            t4 = r["T4"]
            bs_s = f"{bs['trades']}/{bs['win_rate_pct']}/{bs['pf']}"
            b1_s = f"{b1['trades']}/{b1['win_rate_pct']}/{b1['pf']}"
            o1_s = f"{o1['trades']}/{o1['win_rate_pct']}/{o1['pf']}"
            t4_s = f"{t4['trades']}/{t4['win_rate_pct']}/{t4['pf']}/{t4['avg_r']}" if t4["trades"] else "-"
            print(
                f"{s_name:<26} {r['cagr_pct']:>6.2f} {r['max_dd_pct']:>7.2f} {r['sharpe']:>6.2f} {r['calmar']:>6.2f} "
                f"{r['trades']:>4} {r['win_rate_pct']:>5.1f} {r['pf']:>5.2f} {r['pf_ex_top3']:>5.2f} | "
                f"{bs_s:<14} | {b1_s:<14} | {o1_s:<14} | {t4_s:<16}"
            )


if __name__ == "__main__":
    main()
