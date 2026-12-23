"""
Partial Take-Profit (分批止盈) Audit Backtest (Strictly Causal, T+1 Next-Open):
Evaluates +1.5R to +3.0R partial take-profit (selling 1/3 or 1/2, with/without breakeven stop move,
plus 2-stage TP) on the 3-track Baseline (Base / B1 / O1) across FULL (2012-2026),
IS (<= 2020-12-31), and OOS (>= 2021-01-01).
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

RESULTS_PATH = BACKEND_DIR / "data" / "partial_tp_audit_results.json"


def _summarize_group(trades: list[dict[str, Any]]) -> dict[str, Any]:
    if not trades:
        return {
            "trades": 0,
            "win_rate_pct": 0.0,
            "tp1_hit_pct": 0.0,
            "pf": 0.0,
            "pf_ex_top3": 0.0,
            "avg_r": 0.0,
            "net_pnl": 0.0,
        }
    pnls = [t["pnl_usd"] for t in trades]
    wins = sorted([t for t in trades if t["pnl_usd"] > 0], key=lambda x: x["pnl_usd"], reverse=True)
    top3_ids = {id(t) for t in wins[:3]}
    ex3_pnls = [t["pnl_usd"] for t in trades if id(t) not in top3_ids]
    tp1_hits = sum(1 for t in trades if t.get("tp1_hit"))
    return {
        "trades": len(trades),
        "win_rate_pct": round(len(wins) / len(trades) * 100, 1),
        "tp1_hit_pct": round(tp1_hits / len(trades) * 100, 1),
        "pf": _compute_pf(pnls),
        "pf_ex_top3": _compute_pf(ex3_pnls),
        "avg_r": round(float(np.mean([t["r_mult"] for t in trades])), 2),
        "net_pnl": round(sum(pnls), 0),
    }


def run_partial_tp_scenario(
    spy_df: pd.DataFrame,
    vix_df: pd.DataFrame | None,
    world: dict[str, Any],
    high_m: np.ndarray,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    tp1_r: float | None = None,
    tp1_frac: float = 1.0 / 3.0,
    tp2_r: float | None = None,
    tp2_frac: float = 1.0 / 3.0,
    move_be: bool = False,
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

    start_ts = pd.Timestamp(start_date) if start_date else None
    end_ts = pd.Timestamp(end_date) if end_date else None

    cash = 100_000.0
    positions: dict[int, dict[str, Any]] = {}
    pending_orders: list[tuple[int, str, float, float, float]] = []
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
            for si, track, size_scale, atr_sig, eff_reg_scale in pending_orders:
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
                    "init_qty": qty,
                    "entry_price": px_open,
                    "entry_fill": entry_fill,
                    "init_cost_usd": cost_usd,
                    "realized_pnl": 0.0,
                    "tp1_done": False,
                    "tp2_done": False,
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
            o_v = float(open_m[si, di])
            h_v = float(high_m[si, di])
            l_v = float(low_m[si, di])
            c_v = float(close_m[si, di])
            ma20_v = ma20_m[si, di]
            ma50_v = ma50_m[si, di]
            if ma20_v > ma50_v:
                pos["ever_ma20_gt_ma50"] = True

            cur_stop = pos["stop"]
            if l_v <= cur_stop:
                to_close.append((si, min(o_v, cur_stop), "stop"))
                continue

            if tp1_r is not None and not pos["tp1_done"] and pos["qty"] > 1:
                tp1_px = pos["entry_price"] + tp1_r * pos["one_r"]
                if h_v >= tp1_px:
                    sell_qty = min(pos["qty"] - 1, max(1, int(round(pos["init_qty"] * tp1_frac))))
                    if sell_qty > 0:
                        fill_tp = max(o_v, tp1_px)
                        net_tp = fill_tp * (1.0 - cost_half)
                        cash += sell_qty * net_tp
                        pos["realized_pnl"] += sell_qty * (net_tp - pos["entry_fill"])
                        pos["qty"] -= sell_qty
                        pos["tp1_done"] = True
                        if move_be:
                            pos["stop"] = max(pos["stop"], pos["entry_price"])

            if tp2_r is not None and pos["tp1_done"] and not pos["tp2_done"] and pos["qty"] > 1:
                tp2_px = pos["entry_price"] + tp2_r * pos["one_r"]
                if h_v >= tp2_px:
                    sell_qty = min(pos["qty"] - 1, max(1, int(round(pos["init_qty"] * tp2_frac))))
                    if sell_qty > 0:
                        fill_tp = max(o_v, tp2_px)
                        net_tp = fill_tp * (1.0 - cost_half)
                        cash += sell_qty * net_tp
                        pos["realized_pnl"] += sell_qty * (net_tp - pos["entry_fill"])
                        pos["qty"] -= sell_qty
                        pos["tp2_done"] = True

            if pos["ever_ma20_gt_ma50"] and ma20_v < ma50_v:
                to_close.append((si, c_v, "ma_cross"))

        for si, exit_p, reason in to_close:
            pos = positions.pop(si)
            net_exit = exit_p * (1.0 - cost_half)
            final_qty = pos["qty"]
            proceeds = final_qty * net_exit
            cash += proceeds
            total_pnl = pos["realized_pnl"] + final_qty * (net_exit - pos["entry_fill"])
            r_mult = total_pnl / max(pos["init_qty"] * pos["one_r"], 0.01)
            closed_trades.append(
                {
                    "track": pos["track"],
                    "pnl_usd": total_pnl,
                    "r_mult": r_mult,
                    "reason": reason,
                    "tp1_hit": bool(pos["tp1_done"]),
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
            _register(w_daily["base_pb"][di], 0.0, "Base", 1.0, True)
            _register(w_daily["base_gc_full"][di], 3.0, "Base", 1.0, True)
            _register(w_daily["base_gc_half"][di], 3.0, "Base", 0.5, True)
        if "B1" in allowed_tracks:
            _register(w_daily["b1_base"][di], 1.0, "B1", 1.0, False)
        if "O1" in allowed_tracks:
            _register(w_daily["o1_base"][di], 2.0, "O1", 0.6, False)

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

    max_cl = 0
    cur_cl = 0
    for t in closed_trades:
        if t["pnl_usd"] < 0:
            cur_cl += 1
            max_cl = max(max_cl, cur_cl)
        else:
            cur_cl = 0

    all_summary = _summarize_group(closed_trades)
    return {
        "cagr_pct": round(cagr * 100, 2),
        "max_dd_pct": round(max_dd * 100, 2),
        "sharpe": round(sharpe, 2),
        "calmar": round(calmar, 2),
        "max_consec_losses": max_cl,
        **all_summary,
        "Base": _summarize_group([t for t in closed_trades if t["track"] == "Base"]),
        "B1": _summarize_group([t for t in closed_trades if t["track"] == "B1"]),
        "O1": _summarize_group([t for t in closed_trades if t["track"] == "O1"]),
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
    high_m = np.vstack([a["high"] for a in aligned_list])
    print(f"Prepared {len(syms)} stocks for partial TP audit | {time.time()-t0:.1f}s")

    windows = [
        ("FULL", None, None),
        ("IS_2012_2020", None, "2020-12-31"),
        ("OOS_2021_2026", "2021-01-01", None),
    ]

    scenarios: list[tuple[str, dict[str, Any]]] = [
        ("0_Baseline_T1", dict()),
        ("TP1_1.5R_Sell33pct", dict(tp1_r=1.5, tp1_frac=1.0 / 3.0, move_be=False)),
        ("TP2_2.0R_Sell33pct", dict(tp1_r=2.0, tp1_frac=1.0 / 3.0, move_be=False)),
        ("TP3_2.0R_Sell50pct", dict(tp1_r=2.0, tp1_frac=0.50, move_be=False)),
        ("TP4_2.5R_Sell33pct", dict(tp1_r=2.5, tp1_frac=1.0 / 3.0, move_be=False)),
        ("TP5_2.5R_Sell50pct", dict(tp1_r=2.5, tp1_frac=0.50, move_be=False)),
        ("TP6_3.0R_Sell33pct", dict(tp1_r=3.0, tp1_frac=1.0 / 3.0, move_be=False)),
        ("TP7_3.0R_Sell50pct", dict(tp1_r=3.0, tp1_frac=0.50, move_be=False)),
        ("TP8_2.0R_Sell33_BE", dict(tp1_r=2.0, tp1_frac=1.0 / 3.0, move_be=True)),
        ("TP9_2.5R_Sell50_BE", dict(tp1_r=2.5, tp1_frac=0.50, move_be=True)),
        ("TP10_2R33_4R33", dict(tp1_r=2.0, tp1_frac=1.0 / 3.0, tp2_r=4.0, tp2_frac=1.0 / 3.0, move_be=False)),
    ]

    all_results: dict[str, Any] = {}
    for w_name, sd, ed in windows:
        w_res: dict[str, Any] = {}
        for s_name, kwargs in scenarios:
            w_res[s_name] = run_partial_tp_scenario(
                spy_df, vix_df, world, high_m, start_date=sd, end_date=ed, **kwargs
            )
        all_results[w_name] = w_res

    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps(all_results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved results to {RESULTS_PATH} | total {time.time()-t0:.1f}s")

    for w_name in ("FULL", "IS_2012_2020", "OOS_2021_2026"):
        print(f"\n=== {w_name} ===")
        print(
            f"{'Scenario':<21} {'CAGR%':>6} {'MaxDD%':>7} {'Sharpe':>6} {'Calmar':>6} "
            f"{'N':>4} {'WR%':>5} {'TP1%':>5} {'CL':>3} {'PF':>5} {'ex3':>5} {'AvgR':>5} | "
            f"{'Base(WR/PF)':<11} | {'B1(WR/PF)':<11} | {'O1(WR/PF)':<11}"
        )
        for s_name, r in all_results[w_name].items():
            bs, b1, o1 = r["Base"], r["B1"], r["O1"]
            print(
                f"{s_name:<21} {r['cagr_pct']:>6.2f} {r['max_dd_pct']:>7.2f} {r['sharpe']:>6.2f} {r['calmar']:>6.2f} "
                f"{r['trades']:>4} {r['win_rate_pct']:>5.1f} {r['tp1_hit_pct']:>5.1f} {r['max_consec_losses']:>3} "
                f"{r['pf']:>5.2f} {r['pf_ex_top3']:>5.2f} {r['avg_r']:>5.2f} | "
                f"{bs['win_rate_pct']}/{bs['pf']:<6} | {b1['win_rate_pct']}/{b1['pf']:<6} | {o1['win_rate_pct']}/{o1['pf']:<6}"
            )


if __name__ == "__main__":
    main()
