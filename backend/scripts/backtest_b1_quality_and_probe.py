"""
B1 Breakout Quality & Probe-Sizing / Fast-Cut / Confirm-Add Backtest (Strictly Causal, T+1 Next-Open):
Tests:
  - Single-factor B1 quality filters (A: close_pos, B: green body, C: RVOL, D: BB q35, E: DMI/ADX, F: no overextension)
  - Delayed confirmation (T+1 / T+2 close above breakout level)
  - Probe-sizing (50% probe at T+1 open -> fast cut if failed within 2d -> add 50% if confirmed)
across FULL (2012-2026), IS (<= 2020-12-31), and OOS (>= 2021-01-01).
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

RESULTS_PATH = BACKEND_DIR / "data" / "b1_quality_and_probe_results.json"


def _build_b1_variants(
    spy_df: pd.DataFrame,
    aligned_list: list[dict[str, np.ndarray]],
    world: dict[str, Any],
) -> dict[str, Any]:
    T = len(spy_df.index)
    valid_bar = world["valid_bar"]
    open_m = world["open_m"]
    close_m = world["close_m"]
    ma20_m = world["ma20_m"]
    ma50_m = world["ma50_m"]
    is_m3_m = world["is_m3_m"]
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
    bb_width_m = _stack("bb_width")
    bb_q40_m = _stack("bb_q40")
    prev_high20_m = _stack("prev_high20")
    close_pos_m = _stack("close_pos", 0.5)
    adx14_m = _stack("adx14", 0.0)
    plus_di_m = _stack("plus_di", 0.0)
    minus_di_m = _stack("minus_di", 0.0)
    daily_ret_m = _stack("daily_ret", 0.0)

    # Compute bb_q35
    bb_q35_list = []
    for a in aligned_list:
        s = pd.Series(a["bb_width"]).rolling(120, min_periods=40).quantile(0.35).to_numpy(dtype=float)
        bb_q35_list.append(s)
    bb_q35_m = np.vstack(bb_q35_list)

    eligible = valid_bar & (bar_age >= 200) & (close_m >= 10.0) & (adv_m >= 50_000_000.0)
    rs_top_mask = np.zeros_like(eligible, dtype=bool)
    for di in range(200, T):
        mask_d = eligible[:, di]
        if mask_d.sum() >= 20:
            cutoff = float(np.quantile(rs6m_m[mask_d, di], 0.85))
            rs_top_mask[:, di] = mask_d & (rs6m_m[:, di] >= cutoff)
        else:
            rs_top_mask[:, di] = mask_d

    core_gate = (
        eligible
        & (~np.isnan(ma20_m))
        & (~np.isnan(ma50_m))
        & (~np.isnan(ma200_m))
        & (ma50_m > ma200_m)
        & (close_m > ma200_m)
        & rs_top_mask
    )
    dist20_m = close_m / np.maximum(ma20_m, 1e-6) - 1.0

    b1_common = (
        core_gate
        & is_m3_m
        & (close_m > ma50_m)
        & (~np.isnan(bb_width_m))
        & (~np.isnan(prev_high20_m))
        & (close_m > prev_high20_m)
    )
    b1_base = b1_common & (~np.isnan(bb_q40_m)) & (bb_width_m <= bb_q40_m) & (vol_ratio_m >= 1.2) & (dist20_m <= 0.07)

    def _to_daily(mask: np.ndarray) -> list[np.ndarray]:
        return [np.flatnonzero(mask[:, di]) for di in range(T)]

    # Delayed confirmation masks
    b1_delay_t1 = np.zeros_like(b1_base, dtype=bool)
    b1_delay_t2 = np.zeros_like(b1_base, dtype=bool)
    b1_delay_t1[:, 1:] = b1_base[:, :-1] & valid_bar[:, 1:] & (close_m[:, 1:] >= prev_high20_m[:, :-1]) & (dist20_m[:, 1:] <= 0.08)
    b1_delay_t2[:, 2:] = (
        b1_base[:, :-2]
        & valid_bar[:, 1:-1]
        & valid_bar[:, 2:]
        & (close_m[:, 1:-1] >= prev_high20_m[:, :-2])
        & (close_m[:, 2:] >= prev_high20_m[:, :-2])
        & (dist20_m[:, 2:] <= 0.08)
    )

    return {
        "prev_high20_m": prev_high20_m,
        "daily_b1": {
            "baseline": _to_daily(b1_base),
            "cpos60": _to_daily(b1_base & (close_pos_m >= 0.60)),
            "cpos70": _to_daily(b1_base & (close_pos_m >= 0.70)),
            "green_body": _to_daily(b1_base & (close_m > open_m)),
            "rvol135": _to_daily(b1_base & (vol_ratio_m >= 1.35)),
            "rvol150": _to_daily(b1_base & (vol_ratio_m >= 1.50)),
            "bb_q35": _to_daily(b1_common & (~np.isnan(bb_q35_m)) & (bb_width_m <= bb_q35_m) & (vol_ratio_m >= 1.2) & (dist20_m <= 0.07)),
            "dmi_adx": _to_daily(b1_base & (plus_di_m > minus_di_m) & (adx14_m >= 18.0)),
            "no_overext": _to_daily(b1_base & (daily_ret_m <= 0.08) & (dist20_m <= 0.06)),
            "delay_t1": _to_daily(b1_delay_t1),
            "delay_t2": _to_daily(b1_delay_t2),
        },
    }


def run_b1_scenario(
    spy_df: pd.DataFrame,
    vix_df: pd.DataFrame | None,
    world: dict[str, Any],
    b1_vars: dict[str, Any],
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    b1_variant: str = "baseline",
    b1_probe_scale: float = 1.0,
    b1_fast_cut_mode: str = "off",
    b1_add_on_confirm: bool = False,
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
    daily = world["daily"]
    prev_high20_m = b1_vars["prev_high20_m"]
    b1_daily = b1_vars["daily_b1"][b1_variant]

    start_ts = pd.Timestamp(start_date) if start_date else None
    end_ts = pd.Timestamp(end_date) if end_date else None

    cash = 100_000.0
    positions: dict[int, dict[str, Any]] = {}
    # pending_orders: (si, track, size_scale, atr_sig, reg_scale, breakout_lvl, sig_open)
    pending_orders: list[tuple[int, str, float, float, float, float, float]] = []
    pending_exp_cap: float = 0.70

    equity_curve: list[float] = []
    closed_trades: list[dict[str, Any]] = []
    b1_fast_cut_count = 0
    b1_added_count = 0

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

        # A. Execute pending fast-cut exits at today's open
        fast_cut_sis = [si for si, pos in positions.items() if pos.get("pending_fast_cut") and valid_bar[si, di]]
        for si in fast_cut_sis:
            pos = positions.pop(si)
            exit_p = float(open_m[si, di])
            net_exit = exit_p * (1.0 - cost_half)
            proceeds = pos["qty"] * net_exit
            cash += proceeds
            pnl_usd = proceeds - pos["cost_usd"]
            r_mult = (net_exit - pos["entry_fill"]) / max(pos["one_r"], 0.01)
            b1_fast_cut_count += 1
            closed_trades.append({"track": pos["track"], "pnl_usd": pnl_usd, "r_mult": r_mult, "reason": "fast_cut"})

        # B. Execute pending confirmation add-ons at today's open
        cur_inv = sum(p["qty"] * p["last_px"] for p in positions.values())
        eq_open = cash + cur_inv
        for si, pos in list(positions.items()):
            if not pos.get("pending_add") or not valid_bar[si, di]:
                continue
            pos["pending_add"] = False
            px_open = float(open_m[si, di])
            add_qty = pos["probe_target_add_qty"]
            rem_exp = max(0.0, eq_open * pending_exp_cap - cur_inv)
            add_qty = min(add_qty, int(rem_exp / max(px_open, 1e-6)), int(cash / max(px_open * (1.0 + cost_half), 1e-6)))
            if add_qty <= 0:
                continue
            sec = sym_sectors[si]
            if sec and sec.lower() not in ("other", "unknown"):
                sec_val = sum(p["qty"] * p["last_px"] for ps, p in positions.items() if sym_sectors[ps] == sec)
                if (sec_val + add_qty * px_open) / max(eq_open, 1.0) > max_sector_pct + 1e-6:
                    continue
            add_fill = px_open * (1.0 + cost_half)
            add_cost = add_qty * add_fill
            cash -= add_cost
            cur_inv += add_cost
            total_qty = pos["qty"] + add_qty
            pos["entry_fill"] = (pos["cost_usd"] + add_cost) / total_qty
            pos["cost_usd"] += add_cost
            pos["qty"] = total_qty
            pos["added"] = True
            b1_added_count += 1

        # C. Execute pending new entry orders at today's open
        if pending_orders:
            cur_inv = sum(p["qty"] * p["last_px"] for p in positions.values())
            eq_open = cash + cur_inv
            for si, track, size_scale, atr_sig, eff_reg_scale, brk_lvl, sig_open in pending_orders:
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
                full_qty = int(base_qty * size_scale * eff_reg_scale)
                eff_scale = b1_probe_scale if track == "B1" else 1.0
                qty = int(full_qty * eff_scale)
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
                    "probe_target_add_qty": max(0, full_qty - qty),
                    "entry_price": px_open,
                    "entry_fill": entry_fill,
                    "cost_usd": cost_usd,
                    "stop": stop_p,
                    "one_r": one_r,
                    "track": track,
                    "days_held": 0,
                    "breakout_level": brk_lvl,
                    "sig_open": sig_open,
                    "added": False,
                    "pending_add": False,
                    "pending_fast_cut": False,
                    "last_px": px_open,
                    "ever_ma20_gt_ma50": bool(ma20_m[si, di] > ma50_m[si, di]),
                }
            pending_orders = []

        # 1. Manage open positions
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
            elif pos["track"] == "B1" and pos["days_held"] <= 2:
                brk = pos["breakout_level"]
                if b1_fast_cut_mode == "strict" and c_v < brk:
                    pos["pending_fast_cut"] = True
                elif b1_fast_cut_mode == "buffer" and c_v < min(brk * 0.99, pos["sig_open"]):
                    pos["pending_fast_cut"] = True
                elif (
                    b1_add_on_confirm
                    and pos["days_held"] == 2
                    and not pos["added"]
                    and not pos["pending_fast_cut"]
                    and pos["probe_target_add_qty"] > 0
                    and c_v >= brk
                    and c_v >= pos["entry_price"]
                ):
                    pos["pending_add"] = True

        for si, exit_p, reason in to_close:
            pos = positions.pop(si)
            net_exit = exit_p * (1.0 - cost_half)
            proceeds = pos["qty"] * net_exit
            cash += proceeds
            pnl_usd = proceeds - pos["cost_usd"]
            r_mult = (net_exit - pos["entry_fill"]) / max(pos["one_r"], 0.01)
            closed_trades.append({"track": pos["track"], "pnl_usd": pnl_usd, "r_mult": r_mult, "reason": reason})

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
                float(prev_high20_m[si, di]) if not np.isnan(prev_high20_m[si, di]) else float(close_m[si, di]),
                float(open_m[si, di]),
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

    all_pnls = [t["pnl_usd"] for t in closed_trades]
    sorted_wins = sorted([t for t in closed_trades if t["pnl_usd"] > 0], key=lambda x: x["pnl_usd"], reverse=True)
    top3_ids = {id(t) for t in sorted_wins[:3]}
    ex3_pnls = [t["pnl_usd"] for t in closed_trades if id(t) not in top3_ids]

    b1_sub = [t for t in closed_trades if t["track"] == "B1"]
    b1_pnls = [t["pnl_usd"] for t in b1_sub]
    b1_wins = sorted([t for t in b1_sub if t["pnl_usd"] > 0], key=lambda x: x["pnl_usd"], reverse=True)
    b1_top3_ids = {id(t) for t in b1_wins[:3]}
    b1_ex3_pnls = [t["pnl_usd"] for t in b1_sub if id(t) not in b1_top3_ids]

    return {
        "cagr_pct": round(cagr * 100, 2),
        "max_dd_pct": round(max_dd * 100, 2),
        "sharpe": round(sharpe, 2),
        "calmar": round(calmar, 2),
        "trades": len(closed_trades),
        "win_rate_pct": round(sum(1 for p in all_pnls if p > 0) / len(closed_trades) * 100, 1) if closed_trades else 0.0,
        "pf": _compute_pf(all_pnls),
        "pf_ex_top3": _compute_pf(ex3_pnls),
        "avg_r": round(float(np.mean([t["r_mult"] for t in closed_trades])), 2) if closed_trades else 0.0,
        "b1": {
            "trades": len(b1_sub),
            "win_rate_pct": round(sum(1 for p in b1_pnls if p > 0) / len(b1_sub) * 100, 1) if b1_sub else 0.0,
            "pf": _compute_pf(b1_pnls),
            "pf_ex_top3": _compute_pf(b1_ex3_pnls),
            "avg_r": round(float(np.mean([t["r_mult"] for t in b1_sub])), 2) if b1_sub else 0.0,
            "net_pnl": round(sum(b1_pnls), 0),
            "fast_cuts": b1_fast_cut_count,
            "added": b1_added_count,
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

    world = _build_vectorized_world(spy_df, syms, aligned_list, sector_map)
    b1_vars = _build_b1_variants(spy_df, aligned_list, world)
    print(f"Prepared {len(syms)} stocks + B1 variants | {time.time()-t0:.1f}s")

    scenarios: list[tuple[str, dict[str, Any]]] = [
        ("0_Baseline_T1", dict(b1_variant="baseline")),
        ("1a_A_ClosePos60", dict(b1_variant="cpos60")),
        ("1b_A_ClosePos70", dict(b1_variant="cpos70")),
        ("2_B_GreenBody", dict(b1_variant="green_body")),
        ("3a_C_RVOL135", dict(b1_variant="rvol135")),
        ("3b_C_RVOL150", dict(b1_variant="rvol150")),
        ("4_D_BBQ35", dict(b1_variant="bb_q35")),
        ("5_E_DMI_ADX", dict(b1_variant="dmi_adx")),
        ("6_F_NoOverext", dict(b1_variant="no_overext")),
        ("7_Delay_T1", dict(b1_variant="delay_t1")),
        ("8_Delay_T2", dict(b1_variant="delay_t2")),
        ("9_Probe50_FastCut_Add50", dict(b1_variant="baseline", b1_probe_scale=0.5, b1_fast_cut_mode="strict", b1_add_on_confirm=True)),
        ("10_Probe50_BufferCut_Add50", dict(b1_variant="baseline", b1_probe_scale=0.5, b1_fast_cut_mode="buffer", b1_add_on_confirm=True)),
        ("11_Full_FastCut_Only", dict(b1_variant="baseline", b1_probe_scale=1.0, b1_fast_cut_mode="strict", b1_add_on_confirm=False)),
        ("12_Probe50_Add50_NoCut", dict(b1_variant="baseline", b1_probe_scale=0.5, b1_fast_cut_mode="off", b1_add_on_confirm=True)),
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
            w_res[s_name] = run_b1_scenario(
                spy_df, vix_df, world, b1_vars,
                start_date=sd, end_date=ed, **kwargs,
            )
        all_results[w_name] = w_res

    # Pick winner across IS + OOS Sharpe (min OOS B1 trades >= 45) for IdleSPY check
    best_name = "0_Baseline_T1"
    best_score = -1e9
    for s_name, _ in scenarios[1:]:
        is_r = all_results["IS_2012_2020"][s_name]
        oos_r = all_results["OOS_2021_2026"][s_name]
        if oos_r["b1"]["trades"] >= 45:
            sc = is_r["sharpe"] + oos_r["sharpe"]
            if sc > best_score:
                best_score = sc
                best_name = s_name

    best_kwargs = dict(scenarios[[s[0] for s in scenarios].index(best_name)][1])
    for w_name, sd, ed in windows:
        all_results[w_name]["13_Baseline_IdleSPY_T1"] = run_b1_scenario(
            spy_df, vix_df, world, b1_vars, start_date=sd, end_date=ed, idle_mode="spy_bull_only",
        )
        all_results[w_name][f"14_Best({best_name})_IdleSPY"] = run_b1_scenario(
            spy_df, vix_df, world, b1_vars, start_date=sd, end_date=ed, idle_mode="spy_bull_only", **best_kwargs,
        )

    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps(all_results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved results to {RESULTS_PATH} | total {time.time()-t0:.1f}s | Best IS+OOS Sharpe: {best_name}")

    for w_name in ("FULL", "IS_2012_2020", "OOS_2021_2026"):
        print(f"\n=== {w_name} ===")
        print(
            f"{'Scenario':<32} {'CAGR%':>6} {'MaxDD%':>7} {'Sharpe':>6} {'Calmar':>6} "
            f"{'WR%':>5} {'PF':>5} {'PFex3':>5} | {'B1(n/WR%/PF/ex3/R/cut/add)':<30}"
        )
        for s_name, r in all_results[w_name].items():
            b = r["b1"]
            b_s = f"{b['trades']}/{b['win_rate_pct']}/{b['pf']}/{b['pf_ex_top3']}/{b['avg_r']}/{b['fast_cuts']}/{b['added']}"
            print(
                f"{s_name:<32} {r['cagr_pct']:>6.2f} {r['max_dd_pct']:>7.2f} {r['sharpe']:>6.2f} {r['calmar']:>6.2f} "
                f"{r['win_rate_pct']:>5.1f} {r['pf']:>5.2f} {r['pf_ex_top3']:>5.2f} | {b_s:<30}"
            )


if __name__ == "__main__":
    main()
