"""
Three-Track Champion Strategy Audit Backtest:
- Strictly causal (no lookahead) portfolio simulation using cached historical daily Parquets.
- Decomposes per-track attribution (Base / B1 / O1), max consecutive losses, and max underwater days.
- Compares 12 bps vs 30 bps (breakout slippage + gap stress) and Base vs Hardened (30% sector cap / max 2 per sector + O1 0.6x initial size).
"""
from __future__ import annotations

import json
import math
import sys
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

CACHE_DIR = BACKEND_DIR / "data_cache"


def _load_best_parquet(sym: str) -> pd.DataFrame | None:
    for suffix in ("_1d_20y.parquet", "_1d_15y.parquet", "_1d_10y.parquet", "_1d_5y.parquet", "_1d.parquet"):
        p = CACHE_DIR / f"{sym}{suffix}"
        if p.exists():
            try:
                df = pd.read_parquet(p)
                cols = {c: str(c).lower() for c in df.columns}
                df = df.rename(columns=cols)
                if not {"open", "high", "low", "close", "volume"}.issubset(df.columns):
                    continue
                df = df[["open", "high", "low", "close", "volume"]].dropna()
                if isinstance(df.index, pd.DatetimeIndex) and df.index.tz is not None:
                    df.index = df.index.tz_localize(None)
                df = df[~df.index.duplicated(keep="last")].sort_index()
                if len(df) >= 500:
                    return df
            except Exception:
                continue
    return None


def _load_sector_map() -> dict[str, str]:
    smap: dict[str, str] = {}
    cf = CACHE_DIR / "index_constituents.json"
    if cf.exists():
        try:
            items = json.loads(cf.read_text(encoding="utf-8")).get("items", {})
            for sym, info in items.items():
                sec = str((info or {}).get("sector") or "").strip()
                if sec:
                    smap[sym.upper()] = sec
        except Exception:
            pass
    for mf in CACHE_DIR.glob("*_meta.json"):
        sym = mf.name.replace("_meta.json", "").upper()
        if sym not in smap:
            try:
                sec = str(json.loads(mf.read_text(encoding="utf-8")).get("sector") or "").strip()
                if sec:
                    smap[sym] = sec
            except Exception:
                pass
    return smap


def _precompute_symbol(df: pd.DataFrame) -> dict[str, np.ndarray]:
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

    tr = pd.concat(
        [high - low, (high - close.shift(1)).abs(), (low - close.shift(1)).abs()],
        axis=1,
    ).max(axis=1)
    atr14 = tr.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()

    delta = close.diff()
    rs_g = delta.clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    rs_l = (-delta).clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean().replace(0.0, np.nan)
    rsi14 = (100.0 - 100.0 / (1.0 + rs_g / rs_l)).fillna(50.0)

    std20 = close.rolling(20, min_periods=20).std()
    bb_width = (4.0 * std20) / ma20.replace(0.0, np.nan)
    bb_q40 = bb_width.rolling(120, min_periods=40).quantile(0.40)
    prev_high20 = high.shift(1).rolling(20, min_periods=20).max()

    low55 = low.rolling(55, min_periods=1).min()
    high55 = high.rolling(55, min_periods=1).max()
    pos55 = (100.0 * (close - low55) / (high55 - low55).replace(0.0, np.nan)).fillna(50.0)
    obos_trend = pos55.ewm(alpha=1.0 / 3.0, adjust=False).mean()
    ret126 = close / close.shift(126) - 1.0

    # Strictly causal completed monthly MACD (applied starting day 1 of next month)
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
        is_m3 = ((m_dif_d > m_dea_d) | ((m_dif_d > 0.0) & (m_hist_d > m_prev_d))).fillna(False).to_numpy()
        is_m4 = ((m_dif_d > m_dea_d) | (m_hist_d > m_prev_d)).fillna(False).to_numpy()
    else:
        is_m3 = np.zeros(len(df), dtype=bool)
        is_m4 = np.zeros(len(df), dtype=bool)

    return {
        "dates": df.index,
        "open": open_s.to_numpy(dtype=float),
        "high": high.to_numpy(dtype=float),
        "low": low.to_numpy(dtype=float),
        "close": close.to_numpy(dtype=float),
        "ma10": ma10.to_numpy(dtype=float),
        "ma20": ma20.to_numpy(dtype=float),
        "ma50": ma50.to_numpy(dtype=float),
        "ma200": ma200.to_numpy(dtype=float),
        "vol_ratio": vol_ratio.to_numpy(dtype=float),
        "adv": adv.to_numpy(dtype=float),
        "atr14": atr14.to_numpy(dtype=float),
        "rsi14": rsi14.to_numpy(dtype=float),
        "bb_width": bb_width.to_numpy(dtype=float),
        "bb_q40": bb_q40.to_numpy(dtype=float),
        "prev_high20": prev_high20.to_numpy(dtype=float),
        "obos": obos_trend.to_numpy(dtype=float),
        "ret126": ret126.fillna(0.0).to_numpy(dtype=float),
        "is_m3": is_m3,
        "is_m4": is_m4,
    }


def run_scenario(
    spy_df: pd.DataFrame,
    vix_df: pd.DataFrame | None,
    stock_feats: dict[str, dict[str, Any]],
    sector_map: dict[str, str],
    *,
    cost_bps_rt: float = 12.0,
    enforce_sector_cap: bool = True,
    max_sector_pct: float = 0.30,
    max_per_sector: int = 2,
    o1_size_scale: float = 0.6,
    max_positions: int = 6,
    require_ma50_gt_ma200: bool = True,
    rs_top_pct: float | None = 0.15,
    stop_atr_mult: float = 3.0,
    enable_breakeven_stop: bool = False,
    idle_mode: str = "spy_bull_only",
) -> dict[str, Any]:
    dates = spy_df.index
    spy_c = spy_df["close"].astype(float)
    spy_ma50 = spy_c.rolling(50, min_periods=50).mean()
    spy_ma200 = spy_c.rolling(200, min_periods=200).mean()
    spy_ret126 = (spy_c / spy_c.shift(126) - 1.0).fillna(0.0)
    spy_daily_ret = spy_c.pct_change().fillna(0.0).to_numpy(dtype=float)
    vix_c = vix_df["close"].astype(float).reindex(dates, method="ffill") if vix_df is not None else None

    # Map each symbol's date -> local row index for O(1) lookup
    date_pos: dict[str, dict[pd.Timestamp, int]] = {
        sym: {dt: i for i, dt in enumerate(feat["dates"])} for sym, feat in stock_feats.items()
    }
    pending_oh_gc: dict[str, int] = {sym: -999 for sym in stock_feats}

    cash = 100_000.0
    positions: dict[str, dict[str, Any]] = {}
    equity_curve: list[float] = []
    closed_trades: list[dict[str, Any]] = []
    cost_half = (cost_bps_rt / 10_000.0) / 2.0
    idle_daily_rate = 0.025 / 252.0  # Conservative short-term Treasury park proxy (SHY/SGOV)
    spy_switch_cost = 0.0005  # 5 bps one-way ETF switch friction
    prev_idle_in_spy = False

    for di in range(210, len(dates)):
        dt = dates[di]
        sc = float(spy_c.iloc[di])
        sm50 = float(spy_ma50.iloc[di])
        sm200 = float(spy_ma200.iloc[di])
        s_r126 = float(spy_ret126.iloc[di])
        macro = classify_macro_regime(sc, sm50, sm200)
        regime = str(macro["regime"])
        allowed_tracks = set(macro["allowed_tracks"])
        regime_scale = float(macro["regime_scale"])
        allow_m4 = bool(macro["allow_m4"])

        vix_val = float(vix_c.iloc[di]) if (vix_c is not None and pd.notna(vix_c.iloc[di])) else 18.0
        mkt_lvl = "high" if vix_val >= 25.0 else ("elevated" if vix_val >= 20.0 else "low")
        exp_cap = resolve_dynamic_exposure_cap(regime, mkt_lvl, base_cap=0.70, bull_cap=0.90)

        # Idle cash accrual (strictly causal: previous close vs MA200 decides today's idle sleeve)
        prev_sc = float(spy_c.iloc[di - 1])
        prev_sm200 = float(spy_ma200.iloc[di - 1])
        idle_in_spy = (idle_mode == "spy_bull_only" and prev_sc > prev_sm200)
        if idle_in_spy != prev_idle_in_spy and cash > 0:
            cash *= 1.0 - spy_switch_cost
        prev_idle_in_spy = idle_in_spy
        cash *= (1.0 + spy_daily_ret[di]) if idle_in_spy else (1.0 + idle_daily_rate)

        # 1. Manage open positions (stop / +2R breakeven / MA20<MA50 exit)
        to_close: list[tuple[str, float, str]] = []
        for sym, pos in positions.items():
            idx = date_pos[sym].get(dt)
            if idx is None:
                continue
            f = stock_feats[sym]
            o_v, h_v, l_v, c_v = f["open"][idx], f["high"][idx], f["low"][idx], f["close"][idx]
            ma20_v, ma50_v = f["ma20"][idx], f["ma50"][idx]
            if ma20_v > ma50_v:
                pos["ever_ma20_gt_ma50"] = True
            cur_stop = pos["stop"]
            if l_v <= cur_stop:
                exit_p = min(o_v, cur_stop)
                to_close.append((sym, exit_p, "stop"))
            else:
                if enable_breakeven_stop and h_v >= pos["entry_price"] + 2.0 * pos["one_r"] and cur_stop < pos["entry_price"]:
                    pos["stop"] = pos["entry_price"]
                if pos["ever_ma20_gt_ma50"] and ma20_v < ma50_v:
                    to_close.append((sym, c_v, "ma_cross"))

        for sym, exit_p, reason in to_close:
            pos = positions.pop(sym)
            net_exit = exit_p * (1.0 - cost_half)
            proceeds = pos["qty"] * net_exit
            cash += proceeds
            pnl_usd = proceeds - pos["cost_usd"]
            ret_pct = (net_exit / pos["entry_fill"]) - 1.0
            r_mult = (net_exit - pos["entry_fill"]) / max(pos["one_r"], 0.01)
            closed_trades.append(
                {
                    "symbol": sym,
                    "track": pos["track"],
                    "pnl_usd": pnl_usd,
                    "ret_pct": ret_pct,
                    "r_mult": r_mult,
                    "reason": reason,
                }
            )

        # Mark-to-market equity
        invested = 0.0
        for sym, pos in positions.items():
            idx = date_pos[sym].get(dt)
            px = stock_feats[sym]["close"][idx] if idx is not None else pos["last_px"]
            pos["last_px"] = px
            invested += pos["qty"] * px
        equity = cash + invested
        equity_curve.append(equity)

        # 2. Scan for new entries
        if len(positions) >= max_positions:
            continue

        rs_cutoff = -1e9
        if rs_top_pct is not None and 0.0 < rs_top_pct < 1.0:
            valid_rs = []
            for sym, f in stock_feats.items():
                idx = date_pos[sym].get(dt)
                if idx is None or idx < 200:
                    continue
                if f["close"][idx] >= 10.0 and f["adv"][idx] >= 50_000_000.0:
                    valid_rs.append(float(f["ret126"][idx]) - s_r126)
            if len(valid_rs) >= 20:
                rs_cutoff = float(np.quantile(valid_rs, 1.0 - rs_top_pct))

        cands: list[dict[str, Any]] = []
        for sym, f in stock_feats.items():
            if sym in positions:
                continue
            idx = date_pos[sym].get(dt)
            if idx is None or idx < 200:
                continue
            c_v = f["close"][idx]
            if c_v < 10.0 or f["adv"][idx] < 50_000_000.0:
                continue

            ma10_v, ma20_v, ma50_v, ma200_v = f["ma10"][idx], f["ma20"][idx], f["ma50"][idx], f["ma200"][idx]
            if np.isnan(ma20_v) or np.isnan(ma50_v) or np.isnan(ma200_v):
                continue
            if ma20_v < ma50_v:
                pending_oh_gc[sym] = -999
            if require_ma50_gt_ma200 and not (ma50_v > ma200_v and c_v > ma200_v):
                continue

            rs6m = float(f["ret126"][idx]) - s_r126
            if rs_top_pct is not None and rs6m < rs_cutoff:
                continue

            is_m3 = bool(f["is_m3"][idx])
            is_m4 = bool(f["is_m4"][idx])
            if not (is_m3 or (allow_m4 and is_m4)):
                continue
            m_grade = "A_M3" if is_m3 else "B_M4"

            dist20 = c_v / max(ma20_v, 1e-6) - 1.0
            rsi_v = f["rsi14"][idx]
            vr_v = f["vol_ratio"][idx]
            is_gc = (f["ma20"][idx - 1] <= f["ma50"][idx - 1]) and (ma20_v > ma50_v) and (c_v > ma20_v)
            if is_gc and (dist20 > 0.08 or rsi_v >= 78.0):
                pending_oh_gc[sym] = idx

            track = None
            size_scale = 1.0
            prio = 9

            if "Base" in allowed_tracks and 0 < idx - pending_oh_gc[sym] <= 35:
                if ma20_v > ma50_v and f["low"][idx] <= ma20_v * 1.02 and c_v > ma20_v and dist20 <= 0.05 and rsi_v <= 68.0:
                    track, size_scale, prio = "Base", 1.0, 0
                    pending_oh_gc[sym] = -999
            if track is None and "B1" in allowed_tracks and m_grade == "A_M3" and c_v > ma50_v:
                bw, bq, ph20 = f["bb_width"][idx], f["bb_q40"][idx], f["prev_high20"][idx]
                if not (np.isnan(bw) or np.isnan(bq) or np.isnan(ph20)):
                    if bw <= bq and c_v > ph20 and vr_v >= 1.2 and dist20 <= 0.07:
                        track, size_scale, prio = "B1", 1.0, 1
            if track is None and "O1" in allowed_tracks and m_grade == "A_M3":
                if f["obos"][idx] > 20.0 and f["obos"][idx - 1] <= 20.0 and c_v > ma10_v:
                    track, size_scale, prio = "O1", o1_size_scale, 2
            if track is None and "Base" in allowed_tracks and is_gc and vr_v >= 0.8:
                if dist20 <= 0.05 and rsi_v < 72.0:
                    track, size_scale, prio = "Base", 1.0, 3
                elif dist20 <= 0.08 and rsi_v < 78.0:
                    track, size_scale, prio = "Base", 0.5, 3

            if track is not None:
                atr_v = max(float(f["atr14"][idx]), c_v * 0.005)
                stop_p = max(0.01, c_v - stop_atr_mult * atr_v)
                cands.append(
                    {
                        "symbol": sym,
                        "track": track,
                        "prio": prio,
                        "m_grade": m_grade,
                        "rs6m": float(f["ret126"][idx]) - s_r126,
                        "close": c_v,
                        "stop": stop_p,
                        "one_r": max(c_v - stop_p, 0.01),
                        "size_scale": size_scale,
                        "ma20_gt_ma50": bool(ma20_v > ma50_v),
                    }
                )

        cands.sort(key=lambda x: (x["prio"], 0 if x["m_grade"] == "A_M3" else 1, -x["rs6m"]))
        for c in cands:
            if len(positions) >= max_positions:
                break
            sym = c["symbol"]
            px = c["close"]
            one_r = c["one_r"]
            rem_exp = max(0.0, equity * exp_cap - invested)
            base_qty = min(
                (equity * 0.01) / one_r,
                (equity * 0.15) / px,
                rem_exp / px,
            )
            qty = int(base_qty * c["size_scale"] * regime_scale)
            entry_fill = px * (1.0 + cost_half)
            cost_usd = qty * entry_fill
            if qty <= 0 or cost_usd > cash:
                continue

            if enforce_sector_cap:
                sec = sector_map.get(sym, "")
                if sec and sec.lower() not in ("other", "unknown"):
                    sec_cnt = sum(1 for ps in positions if sector_map.get(ps, "") == sec)
                    sec_val = sum(
                        p["qty"] * p["last_px"] for ps, p in positions.items() if sector_map.get(ps, "") == sec
                    )
                    if sec_cnt + 1 > max_per_sector or (sec_val + cost_usd) / max(equity, 1.0) > max_sector_pct + 1e-6:
                        continue

            cash -= cost_usd
            invested += cost_usd
            positions[sym] = {
                "qty": qty,
                "entry_price": px,
                "entry_fill": entry_fill,
                "cost_usd": cost_usd,
                "stop": c["stop"],
                "one_r": one_r,
                "track": c["track"],
                "last_px": px,
                "ever_ma20_gt_ma50": c["ma20_gt_ma50"],
            }

    eq = np.array(equity_curve, dtype=float)
    years = len(eq) / 252.0
    total_ret = eq[-1] / eq[0] - 1.0
    cagr = (eq[-1] / eq[0]) ** (1.0 / max(years, 0.1)) - 1.0
    peak = np.maximum.accumulate(eq)
    dd = eq / peak - 1.0
    max_dd = float(dd.min())

    # Max underwater duration (trading days)
    max_uw = 0
    cur_uw = 0
    for v in dd:
        if v < 0:
            cur_uw += 1
            max_uw = max(max_uw, cur_uw)
        else:
            cur_uw = 0

    daily_rets = np.diff(eq) / eq[:-1]
    sharpe = float(np.mean(daily_rets) / max(np.std(daily_rets), 1e-9) * math.sqrt(252.0))

    # Consecutive losses
    max_consec_loss = 0
    cur_cl = 0
    for t in closed_trades:
        if t["pnl_usd"] < 0:
            cur_cl += 1
            max_consec_loss = max(max_consec_loss, cur_cl)
        else:
            cur_cl = 0

    # Per-track attribution
    by_track: dict[str, Any] = {}
    for tr in ("Base", "B1", "O1"):
        sub = [t for t in closed_trades if t["track"] == tr]
        wins = [t["pnl_usd"] for t in sub if t["pnl_usd"] > 0]
        losses = [abs(t["pnl_usd"]) for t in sub if t["pnl_usd"] < 0]
        pf = (sum(wins) / sum(losses)) if losses else (9.99 if wins else 0.0)
        by_track[tr] = {
            "trades": len(sub),
            "win_rate": round(len(wins) / len(sub), 4) if sub else 0.0,
            "profit_factor": round(pf, 2),
            "net_pnl_usd": round(sum(t["pnl_usd"] for t in sub), 1),
            "avg_r": round(float(np.mean([t["r_mult"] for t in sub])), 2) if sub else 0.0,
        }

    wins_all = [t["pnl_usd"] for t in closed_trades if t["pnl_usd"] > 0]
    loss_all = [abs(t["pnl_usd"]) for t in closed_trades if t["pnl_usd"] < 0]
    pf_all = (sum(wins_all) / sum(loss_all)) if loss_all else 0.0

    calmar = cagr / abs(max_dd) if max_dd < 0 else 0.0
    return {
        "years": round(years, 2),
        "total_return_pct": round(total_ret * 100, 2),
        "cagr_pct": round(cagr * 100, 2),
        "max_dd_pct": round(max_dd * 100, 2),
        "sharpe": round(sharpe, 2),
        "calmar": round(calmar, 2),
        "trades": len(closed_trades),
        "win_rate_pct": round((len(wins_all) / len(closed_trades) * 100) if closed_trades else 0.0, 1),
        "profit_factor": round(pf_all, 2),
        "max_consec_losses": max_consec_loss,
        "max_underwater_days": max_uw,
        "by_track": by_track,
    }


def main() -> None:
    spy_df = _load_best_parquet("SPY")
    if spy_df is None:
        raise SystemExit("SPY parquet not found in backend/data_cache")
    vix_df = _load_best_parquet("^VIX")
    sector_map = _load_sector_map()

    etf_exclude = {"SPY", "QQQ", "IWM", "DIA", "VOO", "QQQM", "SMH", "SOXX", "XLK", "XLF", "XLE", "XLV", "XLI", "XLY", "XLP", "XLU", "GLD", "SLV", "TLT", "IEF", "SHY", "SGOV"}
    syms: set[str] = set()
    for p in CACHE_DIR.glob("*_1d*.parquet"):
        sym = p.name.split("_1d")[0].upper()
        if sym.startswith("^") or sym in _EXCLUDE_NOISY or sym in etf_exclude:
            continue
        syms.add(sym)

    stock_feats: dict[str, dict[str, Any]] = {}
    for sym in sorted(syms):
        df = _load_best_parquet(sym)
        if df is not None and len(df) >= 500:
            stock_feats[sym] = _precompute_symbol(df)

    print(f"Loaded {len(stock_feats)} cached stocks | SPY bars={len(spy_df)} ({str(spy_df.index[210])[:10]} ~ {str(spy_df.index[-1])[:10]})")

    # Per-year active universe coverage audit
    yr_counts: dict[int, int] = {}
    for yr in range(int(spy_df.index[210].year), int(spy_df.index[-1].year) + 1):
        yr_counts[yr] = sum(
            1 for f in stock_feats.values()
            if len(f["dates"]) > 0 and f["dates"][0].year <= yr <= f["dates"][-1].year
        )
    print("Per-year stock coverage:", " ".join(f"{y}:{c}" for y, c in yr_counts.items()))

    # Compute SPY Buy & Hold benchmark over exact same window
    spy_c = spy_df["close"].astype(float).iloc[210:].to_numpy()
    spy_yrs = len(spy_c) / 252.0
    spy_tot = spy_c[-1] / spy_c[0] - 1.0
    spy_cagr = (spy_c[-1] / spy_c[0]) ** (1.0 / spy_yrs) - 1.0
    spy_dd = float((spy_c / np.maximum.accumulate(spy_c) - 1.0).min())
    spy_rets = np.diff(spy_c) / spy_c[:-1]
    spy_sharpe = float(np.mean(spy_rets) / max(np.std(spy_rets), 1e-9) * math.sqrt(252.0))
    spy_calmar = spy_cagr / abs(spy_dd) if spy_dd < 0 else 0.0

    scenarios = [
        ("1_Legacy_Hardened_2ATR_BE_Cash", dict(cost_bps_rt=12.0, enforce_sector_cap=True, o1_size_scale=0.6, require_ma50_gt_ma200=False, rs_top_pct=None, stop_atr_mult=2.0, enable_breakeven_stop=True, idle_mode="cash")),
        ("2_ChampionV2_Cash_12bps", dict(cost_bps_rt=12.0, enforce_sector_cap=True, o1_size_scale=0.6, require_ma50_gt_ma200=True, rs_top_pct=0.15, stop_atr_mult=3.0, enable_breakeven_stop=False, idle_mode="cash")),
        ("3_ChampionV2_IdleSPY_12bps", dict(cost_bps_rt=12.0, enforce_sector_cap=True, o1_size_scale=0.6, require_ma50_gt_ma200=True, rs_top_pct=0.15, stop_atr_mult=3.0, enable_breakeven_stop=False, idle_mode="spy_bull_only")),
        ("4_ChampionV2_IdleSPY_30bps", dict(cost_bps_rt=30.0, enforce_sector_cap=True, o1_size_scale=0.6, require_ma50_gt_ma200=True, rs_top_pct=0.15, stop_atr_mult=3.0, enable_breakeven_stop=False, idle_mode="spy_bull_only")),
    ]

    results: dict[str, Any] = {
        "0_SPY_Buy_and_Hold": {
            "years": round(spy_yrs, 2),
            "total_return_pct": round(spy_tot * 100, 2),
            "cagr_pct": round(spy_cagr * 100, 2),
            "max_dd_pct": round(spy_dd * 100, 2),
            "sharpe": round(spy_sharpe, 2),
            "calmar": round(spy_calmar, 2),
        }
    }
    for name, kwargs in scenarios:
        res = run_scenario(spy_df, vix_df, stock_feats, sector_map, **kwargs)
        results[name] = res

    print(json.dumps(results, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
