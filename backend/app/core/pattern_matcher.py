from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
import pandas as pd

from app.core.indicators import compute_indicators_df
from app.schemas.models import (
    BacktestEquityPoint,
    BacktestTradeRecord,
    HistoricalMatchFragment,
    HorizonStats,
    PatternMatchResult,
    PatternMatchingConfig,
    StrategyConfigModel,
    WalkForwardBacktestResult,
)


def z_normalize(series: np.ndarray) -> np.ndarray:
    arr = np.asarray(series, dtype=float)
    std = float(np.std(arr))
    if std < 1e-10:
        return np.zeros_like(arr)
    return (arr - float(np.mean(arr))) / std


def banded_dtw_distance(a: np.ndarray, b: np.ndarray, band: int = 3) -> float:
    """Sakoe-Chiba banded DTW distance in pure numpy (no numba/C++ dependency)."""
    n = len(a)
    m = len(b)
    inf = 1e18
    dp = np.full((n + 1, m + 1), inf, dtype=float)
    dp[0, 0] = 0.0
    for i in range(1, n + 1):
        j_start = max(1, i - band)
        j_end = min(m, i + band)
        ai = a[i - 1]
        for j in range(j_start, j_end + 1):
            cost = (ai - b[j - 1]) ** 2
            dp[i, j] = cost + min(dp[i - 1, j], dp[i, j - 1], dp[i - 1, j - 1])
    return float(np.sqrt(dp[n, m] / max(n, 1)))


def _roundtrip_cost(cfg: PatternMatchingConfig) -> float:
    return 2.0 * (cfg.slippage_bps + cfg.commission_bps) / 10_000.0


def find_similar_patterns(
    symbol: str,
    daily_df: pd.DataFrame,
    cfg: PatternMatchingConfig,
    as_of_idx: int | None = None,
    peer_dfs: dict[str, pd.DataFrame] | None = None,
) -> PatternMatchResult:
    """
    Strictly causal (no look-ahead) historical K-line pattern matcher.
    Only searches windows whose ENTIRE forward horizon ends <= as_of_idx.
    """
    w = cfg.window_days
    max_h = max(cfg.horizons) if cfg.horizons else cfg.primary_horizon
    end_idx = (len(daily_df) - 1) if as_of_idx is None else as_of_idx
    if end_idx < w + max_h + 5:
        raise ValueError(f"Insufficient history for {symbol}: need > {w + max_h + 5} bars, got {end_idx + 1}")

    close_arr = daily_df["close"].to_numpy(dtype=float)
    vol_arr = daily_df["volume"].to_numpy(dtype=float)
    dates_arr = [str(d)[:10] for d in daily_df.index]

    curr_close = close_arr[end_idx - w + 1 : end_idx + 1]
    curr_vol = vol_arr[end_idx - w + 1 : end_idx + 1]
    curr_norm_p = z_normalize(np.log(curr_close / curr_close[0]))
    curr_norm_v = z_normalize(curr_vol)
    curr_dates = dates_arr[end_idx - w + 1 : end_idx + 1]

    # Build search pools: own history (strictly <= end_idx) + optional cross-symbol peers
    pools: list[tuple[str, pd.DataFrame, int]] = [(symbol, daily_df, end_idx)]
    if cfg.cross_symbol_search and peer_dfs:
        as_of_dt = daily_df.index[end_idx]
        for peer_sym, peer_df in peer_dfs.items():
            if peer_sym == symbol or len(peer_df) < w + max_h + 5:
                continue
            valid_peer = peer_df.loc[peer_df.index <= as_of_dt]
            if len(valid_peer) >= w + max_h + 5:
                pools.append((peer_sym, valid_peer, len(valid_peer) - 1))

    candidates: list[dict] = []
    for src_sym, src_df, src_end in pools:
        s_close = src_df["close"].to_numpy(dtype=float)
        s_vol = src_df["volume"].to_numpy(dtype=float)
        s_low = src_df["low"].to_numpy(dtype=float)
        s_dates = [str(d)[:10] for d in src_df.index]

        # Strict causal cutoff: pattern ends at j, forward horizon ends at j + max_h <= src_end
        last_valid_end = src_end - max_h
        if src_sym == symbol:
            last_valid_end = min(last_valid_end, src_end - cfg.min_separation_days)
        if last_valid_end < w - 1:
            continue

        # Vectorized sliding window coarse search
        raw_matches: list[tuple[float, int, np.ndarray]] = []
        for j in range(w - 1, last_valid_end + 1):
            seg_c = s_close[j - w + 1 : j + 1]
            seg_v = s_vol[j - w + 1 : j + 1]
            norm_p = z_normalize(np.log(seg_c / seg_c[0]))
            norm_v = z_normalize(seg_v)
            p_dist = float(np.sqrt(np.mean((curr_norm_p - norm_p) ** 2)))
            v_dist = float(np.sqrt(np.mean((curr_norm_v - norm_v) ** 2)))
            combined_dist = 0.80 * p_dist + 0.20 * v_dist
            raw_matches.append((combined_dist, j, norm_p))

        raw_matches.sort(key=lambda x: x[0])

        # Non-maximum suppression (minimum separation between matched windows)
        selected_indices: list[int] = []
        for dist, j, norm_p in raw_matches:
            if any(abs(j - prev_j) < cfg.min_separation_days for prev_j in selected_indices):
                continue
            selected_indices.append(j)
            candidates.append(
                {
                    "src_sym": src_sym,
                    "j": j,
                    "euc_dist": dist,
                    "norm_p": norm_p,
                    "close": s_close,
                    "low": s_low,
                    "dates": s_dates,
                }
            )
            if len(selected_indices) >= cfg.top_k * 3:
                break

    # Optional DTW reranking on coarse top-3K
    candidates.sort(key=lambda c: c["euc_dist"])
    shortlist = candidates[: cfg.top_k * 3]
    for item in shortlist:
        if cfg.use_dtw_rerank:
            dtw_d = banded_dtw_distance(curr_norm_p, item["norm_p"], band=3)
            item["dtw_dist"] = dtw_d
            item["final_dist"] = 0.5 * item["euc_dist"] + 0.5 * dtw_d
        else:
            item["dtw_dist"] = None
            item["final_dist"] = item["euc_dist"]

    shortlist.sort(key=lambda c: c["final_dist"])
    top_items = shortlist[: cfg.top_k]

    rt_cost = _roundtrip_cost(cfg)
    fragments: list[HistoricalMatchFragment] = []
    for item in top_items:
        j = item["j"]
        s_close = item["close"]
        s_low = item["low"]
        s_dates = item["dates"]
        entry_p = float(s_close[j])

        fwd_rets: dict[int, float] = {}
        fwd_paths: dict[int, list[float]] = {}
        fwd_mdds: dict[int, float] = {}
        for h in cfg.horizons:
            future_c = s_close[j + 1 : j + 1 + h]
            future_l = s_low[j + 1 : j + 1 + h]
            net_ret = (float(future_c[-1]) / entry_p - 1.0) - rt_cost
            fwd_rets[h] = round(net_ret, 5)
            fwd_paths[h] = [round(float(p / entry_p - 1.0), 5) for p in future_c]
            # Max adverse excursion / peak-to-trough drawdown from entry
            running_peak = np.maximum.accumulate(np.concatenate(([entry_p], future_c)))
            troughs = np.concatenate(([entry_p], future_l))
            dd = float(np.min(troughs / running_peak - 1.0))
            fwd_mdds[h] = round(dd, 5)

        sim_score = float(np.exp(-item["final_dist"]))
        fragments.append(
            HistoricalMatchFragment(
                source_symbol=item["src_sym"],
                start_date=s_dates[j - w + 1],
                end_date=s_dates[j],
                similarity_score=round(sim_score, 4),
                euclidean_dist=round(float(item["euc_dist"]), 4),
                dtw_dist=round(float(item["dtw_dist"]), 4) if item["dtw_dist"] is not None else None,
                normalized_pattern=[round(float(x), 4) for x in item["norm_p"]],
                forward_returns=fwd_rets,
                forward_paths=fwd_paths,
                max_drawdowns=fwd_mdds,
            )
        )

    horizon_stats: dict[int, HorizonStats] = {}
    for h in cfg.horizons:
        rets = np.array([f.forward_returns[h] for f in fragments], dtype=float)
        mdds = np.array([f.max_drawdowns[h] for f in fragments], dtype=float)
        if len(rets) == 0:
            horizon_stats[h] = HorizonStats(
                horizon_days=h,
                win_rate=0.0,
                expected_return=0.0,
                median_return=0.0,
                avg_max_drawdown=0.0,
                profit_factor=0.0,
                sample_count=0,
            )
            continue
        wins = rets[rets > 0]
        losses = rets[rets < 0]
        pf = float(wins.sum() / abs(losses.sum())) if len(losses) > 0 else (9.99 if len(wins) > 0 else 0.0)
        horizon_stats[h] = HorizonStats(
            horizon_days=h,
            win_rate=round(float(np.mean(rets > 0)), 4),
            expected_return=round(float(np.mean(rets)), 5),
            median_return=round(float(np.median(rets)), 5),
            avg_max_drawdown=round(float(np.mean(mdds)), 5),
            profit_factor=round(min(pf, 9.99), 3),
            sample_count=len(rets),
        )

    primary = horizon_stats.get(cfg.primary_horizon) or next(iter(horizon_stats.values()))
    reasons: list[str] = []
    if primary.sample_count < 3:
        reasons.append(f"有效相似样本数 {primary.sample_count} < 3")
    if primary.win_rate < cfg.min_win_rate:
        reasons.append(f"未来{primary.horizon_days}日胜率 {primary.win_rate:.1%} < 门槛 {cfg.min_win_rate:.1%}")
    if primary.expected_return < cfg.min_expected_return:
        reasons.append(f"期望收益 {primary.expected_return:.2%} < 门槛 {cfg.min_expected_return:.2%}")
    if primary.avg_max_drawdown < cfg.max_avg_drawdown:
        reasons.append(f"平均最大回撤 {primary.avg_max_drawdown:.2%} 劣于门槛 {cfg.max_avg_drawdown:.2%}")

    return PatternMatchResult(
        symbol=symbol,
        as_of=dates_arr[end_idx],
        window_days=w,
        current_normalized=[round(float(x), 4) for x in curr_norm_p],
        current_dates=curr_dates,
        matches=fragments,
        horizon_stats=horizon_stats,
        primary_horizon=primary.horizon_days,
        passed=len(reasons) == 0,
        reasons=reasons,
    )


def compute_pattern_winrate_guidance(result: PatternMatchResult) -> dict:
    """Compute a deterministic 0-100 win-rate quality score and position sizing guidance."""
    primary = result.horizon_stats.get(result.primary_horizon) or next(iter(result.horizon_stats.values()), None)
    if primary is None or primary.sample_count == 0 or not result.matches:
        return {
            "score": 0.0,
            "grade": "C",
            "weighted_win_rate": 0.0,
            "avg_similarity": 0.0,
            "sample_count": 0,
            "position_scale": 0.0,
            "position_label": "观望 (0x)",
            "winrate_hint": "暂无足够历史相似形态样本，建议观望",
            "breakdown": {
                "winrate_score": 0.0,
                "return_score": 0.0,
                "drawdown_score": 0.0,
                "confidence_score": 0.0,
            },
        }

    weights = {5: 0.25, 10: 0.45, 15: 0.30}
    w_sum = 0.0
    wr_sum = 0.0
    for h, w_val in weights.items():
        st = result.horizon_stats.get(h)
        if st is not None and st.sample_count > 0:
            w_sum += w_val
            wr_sum += w_val * st.win_rate
    weighted_wr = (wr_sum / w_sum) if w_sum > 0 else primary.win_rate

    winrate_score = min(40.0, max(0.0, (weighted_wr - 0.30) / 0.45 * 40.0))

    ret_part = min(15.0, max(0.0, primary.expected_return / 0.05 * 15.0))
    abs_dd = max(0.005, abs(primary.avg_max_drawdown))
    rr_ratio = primary.expected_return / abs_dd
    rr_part = min(10.0, max(0.0, rr_ratio / 1.5 * 10.0))
    return_score = ret_part + rr_part

    h10 = result.horizon_stats.get(10) or primary
    drawdown_score = min(20.0, max(0.0, (0.10 - abs(h10.avg_max_drawdown)) / 0.08 * 20.0))

    sample_cnt = len(result.matches)
    avg_sim = float(np.mean([m.similarity_score for m in result.matches]))
    sample_pts = min(7.0, sample_cnt / 10.0 * 7.0)
    sim_pts = min(8.0, max(0.0, (avg_sim - 0.35) / 0.50 * 8.0))
    confidence_score = sample_pts + sim_pts

    total_score = round(min(100.0, max(0.0, winrate_score + return_score + drawdown_score + confidence_score)), 1)

    if total_score >= 75.0:
        grade = "S"
        position_scale = 1.0
        position_label = "满配标准仓 (1.0x)"
        winrate_hint = "历史相似形态多周期胜率与盈亏比俱佳，支持按信号正常建仓"
    elif total_score >= 60.0:
        grade = "A"
        position_scale = 0.85
        position_label = "常规偏强仓 (0.75x~1.0x)"
        winrate_hint = "相似形态胜率占优、回撤可控，建议正常偏稳仓位参与"
    elif total_score >= 45.0:
        grade = "B"
        position_scale = 0.5
        position_label = "半仓试探 (0.5x)"
        winrate_hint = "相似形态胜率一般或存在一定回撤压力，建议半仓试探并严守止损"
    else:
        grade = "C"
        position_scale = 0.0 if total_score < 30.0 else 0.25
        position_label = "观望 (0x)" if total_score < 30.0 else "极轻仓观察 (0.25x)"
        winrate_hint = "历史相似形态胜率/盈亏比偏弱，建议观望或仅极轻仓观察"

    return {
        "score": total_score,
        "grade": grade,
        "weighted_win_rate": round(float(weighted_wr), 4),
        "avg_similarity": round(avg_sim, 4),
        "sample_count": sample_cnt,
        "position_scale": position_scale,
        "position_label": position_label,
        "winrate_hint": winrate_hint,
        "breakdown": {
            "winrate_score": round(winrate_score, 1),
            "return_score": round(return_score, 1),
            "drawdown_score": round(drawdown_score, 1),
            "confidence_score": round(confidence_score, 1),
        },
    }


def run_walk_forward_backtest(
    daily_map: dict[str, pd.DataFrame],
    benchmark_df: pd.DataFrame,
    cfg: StrategyConfigModel,
    test_bars: int = 252,
    step_days: int = 5,
) -> WalkForwardBacktestResult:
    """
    Out-of-sample Walk-Forward backtest of the combined strategy:
    Indicators + Historical Similar K-line + 3-stage Stop-Loss/Take-Profit + Dynamic MA20>MA60 Hold.
    """
    rt_cost = _roundtrip_cost(cfg.pattern_matching)
    symbols = [s for s in daily_map.keys() if len(daily_map[s]) >= 320]
    if not symbols:
        raise ValueError("No symbols with sufficient daily history (>= 320 bars) for walk-forward backtest")

    ind_map = {
        sym: compute_indicators_df(
            daily_map[sym],
            benchmark_df=benchmark_df,
            ema_fast=cfg.indicator_filters.ema_fast,
            ema_slow=cfg.indicator_filters.ema_slow,
            atr_period=cfg.intraday_timing.atr_period,
        )
        for sym in symbols
    }

    # Check if dynamic MA20>MA60 extend_hold rule is enabled
    extend_hold_enabled = any(
        r.enabled and r.action == "extend_hold" for r in cfg.dynamic_rules.rules
    )

    trades: list[BacktestTradeRecord] = []
    # Fast DTW-off inside walk-forward loop for snappy web latency (Euclidean + NMS already very accurate)
    wf_pattern_cfg = cfg.pattern_matching.model_copy(update={"use_dtw_rerank": False})
    timing = cfg.intraday_timing
    ind_f = cfg.indicator_filters

    for sym in symbols:
        df = ind_map[sym]
        n = len(df)
        start_i = max(260, n - test_bars)
        i = start_i
        while i < n - 12:
            row = df.iloc[i]
            # 1. Deterministic indicator filter
            if ind_f.require_above_ema50 and float(row["close"]) < float(row["ema50"]):
                i += step_days
                continue
            if not (ind_f.rsi_min <= float(row["rsi14"]) <= ind_f.rsi_max):
                i += step_days
                continue
            if float(row["adx14"]) < ind_f.min_adx or float(row["volume_ratio_20d"]) < ind_f.min_volume_ratio:
                i += step_days
                continue

            # 2. Strictly causal pattern match at index i
            try:
                pm = find_similar_patterns(sym, df, wf_pattern_cfg, as_of_idx=i)
            except ValueError:
                i += step_days
                continue
            if not pm.passed:
                i += step_days
                continue

            # 3. Simulate trade entry at close[i] with 3-stage stop/TP lifecycle
            entry_p = float(row["close"])
            atr = max(float(row["atr14"]), entry_p * 0.005)
            init_stop_dist = min(
                max(1.8 * atr, timing.min_stop_atr_mult * atr),
                timing.max_stop_atr_mult * atr,
            )
            stop_p = entry_p - init_stop_dist
            one_r = init_stop_dist
            highest = entry_p
            scaled_out = False
            realized_half_ret = 0.0
            exit_idx = min(i + timing.max_hold_days, n - 1)
            exit_p = float(df["close"].iloc[exit_idx])
            exit_reason = "max_hold_days"

            for day_offset in range(1, min(timing.max_hold_days + 25, n - 1 - i) + 1):
                cur_idx = i + day_offset
                cur_row = df.iloc[cur_idx]
                c_low = float(cur_row["low"])
                c_high = float(cur_row["high"])
                c_close = float(cur_row["close"])
                c_atr = max(float(cur_row["atr14"]), c_close * 0.005)

                # Hard stop check (Stop-Market)
                if c_low <= stop_p:
                    exit_idx = cur_idx
                    exit_p = min(stop_p, float(cur_row["open"]))
                    exit_reason = "trailing_stop" if scaled_out else ("breakeven_stop" if stop_p >= entry_p else "initial_stop")
                    break

                highest = max(highest, c_high)
                cur_r = (c_high - entry_p) / one_r

                # Stage 1: +1.0R move stop to breakeven
                if cur_r >= timing.breakeven_trigger_r and stop_p < entry_p:
                    stop_p = entry_p

                # Stage 2: +2.0R scale out 50% & trail remaining with Chandelier 2.5x ATR
                if not scaled_out and cur_r >= timing.scale_out_trigger_r:
                    scaled_out = True
                    realized_half_ret = (timing.scale_out_trigger_r * one_r / entry_p) - rt_cost
                    stop_p = max(stop_p, entry_p, highest - timing.trailing_stop_atr_mult * c_atr)

                if scaled_out:
                    stop_p = max(stop_p, highest - timing.trailing_stop_atr_mult * c_atr)

                # Dead-money time stop
                if day_offset >= timing.dead_money_days and (c_close - entry_p) / one_r < timing.dead_money_min_r:
                    exit_idx = cur_idx
                    exit_p = c_close
                    exit_reason = "dead_money_time_stop"
                    break

                # Max hold days (can be extended by dynamic MA20>MA60 bullish rule)
                if day_offset >= timing.max_hold_days:
                    ma20_bull = float(cur_row["ma20"]) > float(cur_row["ma60"]) and c_close > float(cur_row["ma20"])
                    if not (extend_hold_enabled and ma20_bull):
                        exit_idx = cur_idx
                        exit_p = c_close
                        exit_reason = "max_hold_days"
                        break

            rem_ret = (exit_p / entry_p - 1.0) - rt_cost
            total_trade_ret = (
                timing.scale_out_fraction * realized_half_ret + (1.0 - timing.scale_out_fraction) * rem_ret
                if scaled_out
                else rem_ret
            )
            r_mult = (total_trade_ret * entry_p) / one_r
            trades.append(
                BacktestTradeRecord(
                    symbol=sym,
                    entry_date=str(df.index[i])[:10],
                    exit_date=str(df.index[exit_idx])[:10],
                    entry_price=round(entry_p, 2),
                    exit_price=round(exit_p, 2),
                    return_pct=round(total_trade_ret, 5),
                    r_multiple=round(r_mult, 2),
                    exit_reason=exit_reason,
                    hold_days=exit_idx - i,
                )
            )
            i = exit_idx + 2

    # Build portfolio equity curve aligned with benchmark tail(test_bars)
    bench_slice = benchmark_df.tail(test_bars).copy()
    bench_dates = [str(d)[:10] for d in bench_slice.index]
    bench_closes = bench_slice["close"].to_numpy(dtype=float)
    bench_norm = bench_closes / bench_closes[0]

    # Map realized trade PnL on exit date using fixed position weight (max_position_pct)
    pos_weight = cfg.risk_execution.max_position_pct
    daily_pnl: dict[str, float] = {}
    for tr in trades:
        daily_pnl[tr.exit_date] = daily_pnl.get(tr.exit_date, 0.0) + tr.return_pct * pos_weight

    equity = 1.0
    peak = 1.0
    eq_curve: list[BacktestEquityPoint] = []
    eq_series: list[float] = []
    for idx_d, d_str in enumerate(bench_dates):
        equity *= 1.0 + daily_pnl.get(d_str, 0.0)
        peak = max(peak, equity)
        dd = equity / peak - 1.0
        eq_series.append(equity)
        eq_curve.append(
            BacktestEquityPoint(
                date=d_str,
                strategy_equity=round(equity, 4),
                benchmark_equity=round(float(bench_norm[idx_d]), 4),
                drawdown=round(dd, 5),
            )
        )

    eq_arr = np.array(eq_series, dtype=float)
    daily_rets = np.diff(eq_arr) / eq_arr[:-1] if len(eq_arr) > 1 else np.array([0.0])
    std_r = float(np.std(daily_rets))
    sharpe = float((np.mean(daily_rets) / std_r) * np.sqrt(252)) if std_r > 1e-9 else 0.0
    total_ret = float(eq_arr[-1] - 1.0) if len(eq_arr) else 0.0
    bench_ret = float(bench_norm[-1] - 1.0) if len(bench_norm) else 0.0
    years_span = max(len(bench_dates) / 252.0, 0.25)
    cagr = float((1.0 + total_ret) ** (1.0 / years_span) - 1.0) if total_ret > -0.99 else -0.99
    max_dd = float(min((p.drawdown for p in eq_curve), default=0.0))

    rets_t = np.array([t.return_pct for t in trades], dtype=float)
    win_rate = float(np.mean(rets_t > 0)) if len(rets_t) else 0.0
    wins_sum = float(rets_t[rets_t > 0].sum()) if len(rets_t) else 0.0
    loss_sum = float(abs(rets_t[rets_t < 0].sum())) if len(rets_t) else 0.0
    pf = wins_sum / loss_sum if loss_sum > 0 else (9.99 if wins_sum > 0 else 0.0)
    avg_hold = float(np.mean([t.hold_days for t in trades])) if trades else 0.0

    return WalkForwardBacktestResult(
        run_at=datetime.now(timezone.utc).isoformat(),
        symbols_tested=symbols,
        total_trades=len(trades),
        win_rate=round(win_rate, 4),
        total_return=round(total_ret, 5),
        benchmark_return=round(bench_ret, 5),
        cagr=round(cagr, 5),
        sharpe_ratio=round(sharpe, 3),
        max_drawdown=round(max_dd, 5),
        profit_factor=round(min(pf, 9.99), 3),
        avg_hold_days=round(avg_hold, 2),
        equity_curve=eq_curve,
        trades=sorted(trades, key=lambda x: x.entry_date, reverse=True)[:100],
    )
