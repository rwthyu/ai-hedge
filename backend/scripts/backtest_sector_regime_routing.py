"""
Dynamic Macro + Sector Regime Three-Track Routing Backtest (Strictly Causal, IS vs OOS):
Tests whether unlocking Base (and disabling counter-trend O1) when a stock's GICS sector
is in an independent bull trend during a neutral/sideways macro market improves IS & OOS performance.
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

RESULTS_PATH = BACKEND_DIR / "data" / "sector_regime_routing_results.json"


def _build_sector_bull_matrix(
    spy_df: pd.DataFrame,
    syms: list[str],
    world: dict[str, Any],
    aligned_list: list[dict[str, np.ndarray]],
    sector_map: dict[str, str],
) -> np.ndarray:
    """
    Build (N, T) boolean matrix `stock_sector_bull[si, di]`:
    True when the stock's equal-weighted GICS sector index satisfies:
      idx > sec_ma50 > sec_ma200 AND 0.5*(sec_ret63 - spy_ret63) + 0.5*(sec_ret126 - spy_ret126) > 0
    """
    dates = spy_df.index
    T = len(dates)
    N = len(syms)
    valid_bar = world["valid_bar"]
    daily_ret_m = np.vstack([np.where(np.isnan(a["daily_ret"]), 0.0, a["daily_ret"]) for a in aligned_list])

    spy_c = spy_df["close"].astype(float)
    spy_r63 = (spy_c / spy_c.shift(63) - 1.0).fillna(0.0).to_numpy(dtype=float)
    spy_r126 = (spy_c / spy_c.shift(126) - 1.0).fillna(0.0).to_numpy(dtype=float)

    sym_sectors = [sector_map.get(s, "") for s in syms]
    sectors = sorted({sec for sec in sym_sectors if sec and sec.lower() not in ("other", "unknown")})
    sec_indices = {sec: [i for i, s in enumerate(sym_sectors) if s == sec] for sec in sectors}
    sectors = [s for s in sectors if len(sec_indices[s]) >= 5]

    stock_sector_bull = np.zeros((N, T), dtype=bool)
    for sec in sectors:
        idxs = sec_indices[sec]
        sub_valid = valid_bar[idxs, :]
        sub_ret = np.where(sub_valid, daily_ret_m[idxs, :], np.nan)
        cnt = sub_valid.sum(axis=0)
        mean_ret = np.zeros(T, dtype=float)
        has_any = cnt > 0
        mean_ret[has_any] = np.nanmean(sub_ret[:, has_any], axis=0)

        idx_s = pd.Series(np.cumprod(1.0 + mean_ret), index=dates)
        sec_ma50 = idx_s.rolling(50, min_periods=50).mean().to_numpy(dtype=float)
        sec_ma200 = idx_s.rolling(200, min_periods=200).mean().to_numpy(dtype=float)
        sec_r63 = (idx_s / idx_s.shift(63) - 1.0).fillna(0.0).to_numpy(dtype=float)
        sec_r126 = (idx_s / idx_s.shift(126) - 1.0).fillna(0.0).to_numpy(dtype=float)
        sec_px = idx_s.to_numpy(dtype=float)

        sec_rs = 0.5 * (sec_r63 - spy_r63) + 0.5 * (sec_r126 - spy_r126)
        sec_bull = (
            (~np.isnan(sec_ma50))
            & (~np.isnan(sec_ma200))
            & (sec_px > sec_ma50)
            & (sec_ma50 > sec_ma200)
            & (sec_rs > 0.0)
        )
        for i in idxs:
            stock_sector_bull[i, :] = sec_bull

    return stock_sector_bull


def run_routing_scenario(
    spy_df: pd.DataFrame,
    vix_df: pd.DataFrame | None,
    world: dict[str, Any],
    stock_sector_bull: np.ndarray,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    cost_bps_rt: float = 12.0,
    idle_mode: str = "cash",
    bull_disable_o1: bool = False,
    neutral_sector_bull_unlock_base: bool = False,
    neutral_sector_bull_disable_o1: bool = False,
    bear_sector_bull_unlock_b1: bool = False,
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
                    "regime": pos["entry_regime"],
                    "unlocked_tag": pos["unlocked_tag"],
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

        # 2. Gather candidates with dynamic macro + sector routing
        # cand_map[si] = (prio, track, size_scale, eff_regime_scale, unlocked_tag)
        cand_map: dict[int, tuple[int, str, float, float, str]] = {}

        def _register(
            idxs: np.ndarray,
            prio: int,
            track: str,
            scale: float,
            check_m_grade: bool,
            *,
            require_sec_bull: bool = False,
            forbid_sec_bull: bool = False,
            override_reg_scale: float | None = None,
            tag: str = "",
        ) -> None:
            for si_np in idxs:
                si = int(si_np)
                if si in positions:
                    continue
                sec_bull = bool(stock_sector_bull[si, di])
                if require_sec_bull and not sec_bull:
                    continue
                if forbid_sec_bull and sec_bull:
                    continue
                if check_m_grade and not (is_m3_m[si, di] or (allow_m4 and is_m4_m[si, di])):
                    continue
                eff_reg_scale = override_reg_scale if (override_reg_scale is not None and sec_bull) else regime_scale
                prev = cand_map.get(si)
                if prev is None or prio < prev[0]:
                    cand_map[si] = (prio, track, scale, eff_reg_scale, tag)

        # Base Track
        if "Base" in allowed_tracks:
            _register(daily["base_pb"][di], 0, "Base", 1.0, True)
            _register(daily["base_gc_full"][di], 3, "Base", 1.0, True)
            _register(daily["base_gc_half"][di], 3, "Base", 0.5, True)
        elif regime == "neutral" and neutral_sector_bull_unlock_base:
            _register(
                daily["base_pb"][di], 0, "Base", 1.0, True,
                require_sec_bull=True, override_reg_scale=1.0, tag="neutral_sec_bull_base",
            )
            _register(
                daily["base_gc_full"][di], 3, "Base", 1.0, True,
                require_sec_bull=True, override_reg_scale=1.0, tag="neutral_sec_bull_base",
            )
            _register(
                daily["base_gc_half"][di], 3, "Base", 0.5, True,
                require_sec_bull=True, override_reg_scale=1.0, tag="neutral_sec_bull_base",
            )

        # B1 Track
        if "B1" in allowed_tracks:
            if regime == "neutral" and neutral_sector_bull_unlock_base:
                _register(
                    daily["b1_base"][di], 1, "B1", 1.0, False,
                    require_sec_bull=True, override_reg_scale=1.0, tag="neutral_sec_bull_b1",
                )
                _register(daily["b1_base"][di], 1, "B1", 1.0, False, forbid_sec_bull=True)
            else:
                _register(daily["b1_base"][di], 1, "B1", 1.0, False)
        elif regime == "bear" and bear_sector_bull_unlock_b1:
            _register(
                daily["b1_base"][di], 1, "B1", 0.5, False,
                require_sec_bull=True, override_reg_scale=1.0, tag="bear_sec_bull_b1",
            )

        # O1 Track
        if "O1" in allowed_tracks:
            if regime == "bull" and bull_disable_o1:
                pass
            elif regime == "neutral" and neutral_sector_bull_disable_o1:
                _register(daily["o1_base"][di], 2, "O1", 0.6, False, forbid_sec_bull=True)
            else:
                _register(daily["o1_base"][di], 2, "O1", 0.6, False)

        if not cand_map:
            continue

        cands: list[tuple[int, int, float, int, str, float, float, str]] = []
        for si, (prio, track, size_scale, eff_reg_scale, tag) in cand_map.items():
            m_rank = 0 if is_m3_m[si, di] else 1
            cands.append((prio, m_rank, -float(rs6m_m[si, di]), si, track, size_scale, eff_reg_scale, tag))

        cands.sort(key=lambda x: (x[0], x[1], x[2]))
        for _, _, _, si, track, size_scale, eff_reg_scale, tag in cands:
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
            qty = int(base_qty * size_scale * eff_reg_scale)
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
                "unlocked_tag": tag,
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

    unlocked_stats: dict[str, Any] = {}
    for utag in ("neutral_sec_bull_base", "neutral_sec_bull_b1", "bear_sec_bull_b1"):
        sub = [t for t in closed_trades if t["unlocked_tag"] == utag]
        if sub:
            pnls = [t["pnl_usd"] for t in sub]
            unlocked_stats[utag] = {
                "trades": len(sub),
                "win_rate_pct": round(sum(1 for p in pnls if p > 0) / len(sub) * 100, 1),
                "pf": _compute_pf(pnls),
                "avg_r": round(float(np.mean([t["r_mult"] for t in sub])), 2),
                "net_pnl": round(sum(pnls), 0),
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
        "by_track": by_track,
        "unlocked": unlocked_stats,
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
    stock_sector_bull = _build_sector_bull_matrix(spy_df, syms, world, aligned_list, sector_map)
    print(f"Prepared {len(syms)} stocks + sector bull matrix | {time.time()-t0:.1f}s")

    scenarios: list[tuple[str, dict[str, Any]]] = [
        ("0_Baseline_Cash", dict(idle_mode="cash")),
        ("1_Bull_NoO1_Cash", dict(idle_mode="cash", bull_disable_o1=True)),
        ("2_Neutral_SecBull_UnlockBase", dict(idle_mode="cash", neutral_sector_bull_unlock_base=True)),
        (
            "3_FullDynamic_MacroSector_Cash",
            dict(
                idle_mode="cash",
                bull_disable_o1=True,
                neutral_sector_bull_unlock_base=True,
                neutral_sector_bull_disable_o1=True,
            ),
        ),
        (
            "4_Bear_SecBull_UnlockB1",
            dict(
                idle_mode="cash",
                bull_disable_o1=True,
                neutral_sector_bull_unlock_base=True,
                neutral_sector_bull_disable_o1=True,
                bear_sector_bull_unlock_b1=True,
            ),
        ),
        ("5_Baseline_IdleSPY", dict(idle_mode="spy_bull_only")),
        (
            "6_FullDynamic_IdleSPY",
            dict(
                idle_mode="spy_bull_only",
                bull_disable_o1=True,
                neutral_sector_bull_unlock_base=True,
                neutral_sector_bull_disable_o1=True,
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
            w_res[s_name] = run_routing_scenario(
                spy_df, vix_df, world, stock_sector_bull,
                start_date=sd, end_date=ed, **kwargs,
            )
        all_results[w_name] = w_res

    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps(all_results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved results to {RESULTS_PATH} | total {time.time()-t0:.1f}s")

    for w_name in ("FULL", "IS_2011_2020", "OOS_2021_2026"):
        print(f"\n=== {w_name} ===")
        print(
            f"{'Scenario':<30} {'CAGR%':>6} {'MaxDD%':>7} {'Sharpe':>6} {'Calmar':>6} "
            f"{'Trades':>6} {'WR%':>5} {'PF':>5} {'AvgR':>5} | "
            f"{'Base(n/PF/R)':<16} {'B1(n/PF/R)':<16} {'O1(n/PF/R)':<16}"
        )
        for s_name, r in all_results[w_name].items():
            bt = r["by_track"]
            b_s = f"{bt['Base']['trades']}/{bt['Base']['pf']}/{bt['Base']['avg_r']}"
            b1_s = f"{bt['B1']['trades']}/{bt['B1']['pf']}/{bt['B1']['avg_r']}"
            o1_s = f"{bt['O1']['trades']}/{bt['O1']['pf']}/{bt['O1']['avg_r']}"
            print(
                f"{s_name:<30} {r['cagr_pct']:>6.2f} {r['max_dd_pct']:>7.2f} {r['sharpe']:>6.2f} {r['calmar']:>6.2f} "
                f"{r['trades']:>6} {r['win_rate_pct']:>5.1f} {r['pf']:>5.2f} {r['avg_r']:>5.2f} | "
                f"{b_s:<16} {b1_s:<16} {o1_s:<16}"
            )
            if r["unlocked"]:
                print(f"   unlocked: {json.dumps(r['unlocked'], ensure_ascii=False)}")


if __name__ == "__main__":
    main()
