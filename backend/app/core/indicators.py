from __future__ import annotations

import numpy as np
import pandas as pd

from app.schemas.models import IndicatorFiltersConfig, TechnicalSnapshot


def compute_indicators_df(
    df: pd.DataFrame,
    benchmark_df: pd.DataFrame | None = None,
    ema_fast: int = 20,
    ema_slow: int = 50,
    atr_period: int = 14,
) -> pd.DataFrame:
    """Deterministic pure pandas/numpy technical indicator computation."""
    out = df.copy()
    close = out["close"].astype(float)
    high = out["high"].astype(float)
    low = out["low"].astype(float)
    volume = out["volume"].astype(float)

    out["ma5"] = close.rolling(5, min_periods=1).mean()
    out["ma10"] = close.rolling(10, min_periods=1).mean()
    out["ma20"] = close.rolling(20, min_periods=1).mean()
    out["ma50"] = close.rolling(50, min_periods=1).mean()
    out["ma60"] = close.rolling(60, min_periods=1).mean()
    out["ma120"] = close.rolling(120, min_periods=1).mean()
    out["ma200"] = close.rolling(200, min_periods=1).mean()
    out["ema20"] = close.ewm(span=ema_fast, adjust=False).mean()
    out["ema50"] = close.ewm(span=ema_slow, adjust=False).mean()
    out["ema200"] = close.ewm(span=200, adjust=False).mean()

    # Bollinger Bands (20, 2)
    bb_std = close.rolling(20, min_periods=1).std().fillna(0.0)
    out["boll_mid"] = out["ma20"]
    out["boll_upper"] = out["ma20"] + 2.0 * bb_std
    out["boll_lower"] = out["ma20"] - 2.0 * bb_std

    # Rolling 20-bar VWAP
    typical = (high + low + close) / 3.0
    vol_sum20 = volume.rolling(20, min_periods=1).sum().replace(0.0, np.nan)
    out["vwap"] = ((typical * volume).rolling(20, min_periods=1).sum() / vol_sum20).bfill().fillna(close)

    # KDJ (9, 3, 3)
    low9 = low.rolling(9, min_periods=1).min()
    high9 = high.rolling(9, min_periods=1).max()
    rsv = (100.0 * (close - low9) / (high9 - low9).replace(0.0, np.nan)).fillna(50.0)
    out["kdj_k"] = rsv.ewm(alpha=1.0 / 3.0, adjust=False).mean()
    out["kdj_d"] = out["kdj_k"].ewm(alpha=1.0 / 3.0, adjust=False).mean()
    out["kdj_j"] = 3.0 * out["kdj_k"] - 2.0 * out["kdj_d"]

    # CCI (20)
    tp_ma20 = typical.rolling(20, min_periods=1).mean()
    mad20 = (typical - tp_ma20).abs().rolling(20, min_periods=1).mean().replace(0.0, np.nan)
    out["cci20"] = ((typical - tp_ma20) / (0.015 * mad20)).fillna(0.0).clip(-400.0, 400.0)

    # RSI(14) Wilder smoothing
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / 14.0, min_periods=14, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    out["rsi14"] = (100.0 - (100.0 / (1.0 + rs))).fillna(50.0)

    # MACD(12, 26, 9) + MACD2双叉 (4-color hist, 零下二金, MACD+KDJ共振金叉)
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    out["macd"] = ema12 - ema26
    out["macd_signal"] = out["macd"].ewm(span=9, adjust=False).mean()
    out["macd_hist"] = out["macd"] - out["macd_signal"]
    out["macd2"] = 2.0 * out["macd_hist"]

    dif = out["macd"]
    dea = out["macd_signal"]
    cross_dif_dea = (dif > dea) & (dif.shift(1) <= dea.shift(1))

    # JCCOUNT := COUNT(CROSS(DIF,DEA), BARSLAST(DEA>=0))
    jccount_arr = np.zeros(len(out), dtype=int)
    dea_arr = dea.to_numpy(dtype=float)
    cross_arr = cross_dif_dea.fillna(False).to_numpy(dtype=bool)
    cnt = 0
    for i in range(len(out)):
        if dea_arr[i] >= 0.0:
            cnt = 0
        else:
            if cross_arr[i]:
                cnt += 1
        jccount_arr[i] = cnt
    jccount_s = pd.Series(jccount_arr, index=out.index)
    out["macd_second_gold_cross"] = (
        cross_dif_dea
        & (dea < 0.0)
        & ((jccount_s == 2).rolling(21, min_periods=1).sum() == 1)
    ).fillna(False)

    cross_k_d = (out["kdj_k"] > out["kdj_d"]) & (out["kdj_k"].shift(1) <= out["kdj_d"].shift(1))
    cross_j_d = (out["kdj_j"] > out["kdj_d"]) & (out["kdj_j"].shift(1) <= out["kdj_d"].shift(1))
    out["macd_kdj_gold_cross"] = (cross_dif_dea & cross_k_d & cross_j_d).fillna(False)

    # 超卖超买 (N2=55 趋势1 + N3=21 RSI3 + 超卖/风险信号)
    low55 = low.rolling(55, min_periods=1).min()
    high55 = high.rolling(55, min_periods=1).max()
    pos55 = (100.0 * (close - low55) / (high55 - low55).replace(0.0, np.nan)).fillna(50.0)
    out["obos_trend"] = pos55.ewm(alpha=1.0 / 3.0, adjust=False).mean()

    avg_gain21 = gain.ewm(alpha=1.0 / 21.0, adjust=False).mean()
    avg_abs21 = delta.abs().ewm(alpha=1.0 / 21.0, adjust=False).mean()
    out["obos_rsi21"] = (100.0 * avg_gain21 / avg_abs21.replace(0.0, np.nan)).fillna(50.0)

    cross_up_20 = (out["obos_trend"] > 20.0) & (out["obos_trend"].shift(1) <= 20.0)
    cross_dn_80 = (out["obos_trend"] < 80.0) & (out["obos_trend"].shift(1) >= 80.0)
    out["obos_oversold_sig"] = (cross_up_20 & (close > out["ma10"])).fillna(False)
    out["obos_risk_sig"] = cross_dn_80.fillna(False)

    # ATR(14) & ADX(14)
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    out["atr14"] = tr.ewm(alpha=1.0 / atr_period, min_periods=1, adjust=False).mean().bfill().fillna(0.0)

    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)
    plus_di = 100.0 * pd.Series(plus_dm, index=out.index).ewm(alpha=1.0 / 14.0, adjust=False).mean() / out["atr14"].replace(0.0, np.nan)
    minus_di = 100.0 * pd.Series(minus_dm, index=out.index).ewm(alpha=1.0 / 14.0, adjust=False).mean() / out["atr14"].replace(0.0, np.nan)
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, np.nan)
    out["adx14"] = dx.ewm(alpha=1.0 / 14.0, adjust=False).mean().fillna(20.0)

    # Volume ratio & OBV slope
    vol_ma20 = volume.rolling(20, min_periods=1).mean().replace(0.0, np.nan)
    out["volume_ratio_20d"] = (volume / vol_ma20).fillna(1.0)
    direction = np.sign(close.diff().fillna(0.0))
    obv = (direction * volume).cumsum()
    out["obv"] = obv
    obv_base = obv.shift(10).abs().replace(0.0, np.nan)
    out["obv_slope_10d"] = ((obv - obv.shift(10)) / obv_base).fillna(0.0).clip(-5.0, 5.0)

    # Distance to MA20
    out["dist_to_ma20_pct"] = ((close - out["ma20"]) / out["ma20"].replace(0.0, np.nan)).fillna(0.0)

    # Relative strength vs benchmark over 20 trading days
    sym_ret_20 = close.pct_change(20).fillna(0.0)
    if benchmark_df is not None and len(benchmark_df) >= 21:
        bench_close = benchmark_df["close"].reindex(out.index, method="ffill").bfill()
        bench_ret_20 = bench_close.pct_change(20).fillna(0.0)
        out["rs_vs_benchmark_20d"] = sym_ret_20 - bench_ret_20
    else:
        out["rs_vs_benchmark_20d"] = sym_ret_20

    return out


def build_technical_snapshot(
    symbol: str,
    df: pd.DataFrame,
    filters: IndicatorFiltersConfig,
    benchmark_df: pd.DataFrame | None = None,
    atr_period: int = 14,
) -> TechnicalSnapshot:
    ind = compute_indicators_df(
        df,
        benchmark_df=benchmark_df,
        ema_fast=filters.ema_fast,
        ema_slow=filters.ema_slow,
        atr_period=atr_period,
    )
    row = ind.iloc[-1]
    prev_row = ind.iloc[-2] if len(ind) >= 2 else row
    as_of = str(ind.index[-1])[:10]

    close = float(row["close"])
    ema50 = float(row["ema50"])
    rsi14 = float(row["rsi14"])
    adx14 = float(row["adx14"])
    vol_ratio = float(row["volume_ratio_20d"])
    atr14 = float(row["atr14"])

    reasons: list[str] = []
    if filters.require_above_ema50 and close < ema50:
        reasons.append(f"收盘价 ${close:.2f} 低于 EMA{filters.ema_slow} (${ema50:.2f})")
    if not (filters.rsi_min <= rsi14 <= filters.rsi_max):
        reasons.append(f"RSI(14)={rsi14:.1f} 不在 [{filters.rsi_min}, {filters.rsi_max}] 区间")
    if adx14 < filters.min_adx:
        reasons.append(f"ADX(14)={adx14:.1f} < 最小趋势强度 {filters.min_adx}")
    if vol_ratio < filters.min_volume_ratio:
        reasons.append(f"20日量比 {vol_ratio:.2f} < 门槛 {filters.min_volume_ratio}")

    return TechnicalSnapshot(
        symbol=symbol,
        as_of=as_of,
        close=round(close, 4),
        ma20=round(float(row["ma20"]), 4),
        ma50=round(float(row["ma50"]), 4),
        ma60=round(float(row["ma60"]), 4),
        ma200=round(float(row["ma200"]), 4),
        prev_close=round(float(prev_row["close"]), 4),
        prev_ma20=round(float(prev_row["ma20"]), 4),
        prev_ma50=round(float(prev_row["ma50"]), 4),
        prev_ma200=round(float(prev_row["ma200"]), 4),
        ema20=round(float(row["ema20"]), 4),
        ema50=round(ema50, 4),
        ema200=round(float(row["ema200"]), 4),
        rsi14=round(rsi14, 2),
        macd=round(float(row["macd"]), 4),
        macd_signal=round(float(row["macd_signal"]), 4),
        macd_hist=round(float(row["macd_hist"]), 4),
        adx14=round(adx14, 2),
        atr14=round(atr14, 4),
        atr_pct=round(atr14 / close if close > 0 else 0.0, 4),
        volume_ratio_20d=round(vol_ratio, 3),
        obv_slope_10d=round(float(row["obv_slope_10d"]), 4),
        rs_vs_benchmark_20d=round(float(row["rs_vs_benchmark_20d"]), 4),
        dist_to_ma20_pct=round(float(row["dist_to_ma20_pct"]), 4),
        passed_filters=len(reasons) == 0,
        filter_reasons=reasons,
    )
