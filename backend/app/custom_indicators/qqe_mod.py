# QQE MOD (TradingView Pine Script 移植版)
# 包含 Primary QQE (6, 5, 3.0)、Secondary QQE (6, 5, 1.61) 与 Bollinger Bands (50, 0.35) 过滤


def _calc_qqe(close_s, rsi_len, smoothing_factor, qqe_factor):
    wilders_len = rsi_len * 2 - 1
    delta = close_s.diff().fillna(0.0)
    up = delta.clip(lower=0.0)
    down = (-delta).clip(lower=0.0)
    rma_up = up.ewm(alpha=1.0 / rsi_len, adjust=False).mean()
    rma_down = down.ewm(alpha=1.0 / rsi_len, adjust=False).mean()
    rs = rma_up / rma_down.replace(0.0, np.nan)
    rsi = (100.0 - (100.0 / (1.0 + rs))).fillna(50.0)

    smoothed_rsi = rsi.ewm(span=smoothing_factor, adjust=False).mean()
    atr_rsi = (smoothed_rsi.shift(1).fillna(smoothed_rsi) - smoothed_rsi).abs()
    smoothed_atr_rsi = atr_rsi.ewm(span=wilders_len, adjust=False).mean()
    dynamic_atr_rsi = smoothed_atr_rsi * qqe_factor

    n = len(smoothed_rsi)
    srsi_arr = smoothed_rsi.to_numpy(dtype=float)
    datr_arr = dynamic_atr_rsi.to_numpy(dtype=float)

    long_band = np.zeros(n, dtype=float)
    short_band = np.zeros(n, dtype=float)
    trend_dir = np.zeros(n, dtype=int)
    qqe_line = np.zeros(n, dtype=float)

    for i in range(n):
        cur_srsi = srsi_arr[i]
        new_sb = cur_srsi + datr_arr[i]
        new_lb = cur_srsi - datr_arr[i]
        if i == 0:
            long_band[i] = new_lb
            short_band[i] = new_sb
            trend_dir[i] = 1
        else:
            prev_srsi = srsi_arr[i - 1]
            prev_lb = long_band[i - 1]
            prev_sb = short_band[i - 1]

            if prev_srsi > prev_lb and cur_srsi > prev_lb:
                long_band[i] = max(prev_lb, new_lb)
            else:
                long_band[i] = new_lb

            if prev_srsi < prev_sb and cur_srsi < prev_sb:
                short_band[i] = min(prev_sb, new_sb)
            else:
                short_band[i] = new_sb

            prev_lb_2 = long_band[i - 2] if i >= 2 else prev_lb
            prev_sb_2 = short_band[i - 2] if i >= 2 else prev_sb

            long_cross = (prev_lb > cur_srsi and prev_lb_2 <= prev_srsi) or (
                prev_lb < cur_srsi and prev_lb_2 >= prev_srsi
            )
            short_cross = (cur_srsi > prev_sb and prev_srsi <= prev_sb_2) or (
                cur_srsi < prev_sb and prev_srsi >= prev_sb_2
            )

            if short_cross:
                trend_dir[i] = 1
            elif long_cross:
                trend_dir[i] = -1
            else:
                trend_dir[i] = trend_dir[i - 1]

        qqe_line[i] = long_band[i] if trend_dir[i] == 1 else short_band[i]

    return pd.Series(qqe_line, index=close_s.index), smoothed_rsi


def compute(df):
    threshold_sec = 3.0
    boll_len = 50
    boll_mult = 0.35

    prim_line, prim_rsi = _calc_qqe(CLOSE, 6, 5, 3.0)
    sec_line, sec_rsi = _calc_qqe(CLOSE, 6, 5, 1.61)

    prim_shifted = prim_line - 50.0
    boll_basis = prim_shifted.rolling(boll_len, min_periods=1).mean()
    boll_dev = boll_mult * prim_shifted.rolling(boll_len, min_periods=1).std(ddof=0).fillna(0.0)
    boll_upper = boll_basis + boll_dev
    boll_lower = boll_basis - boll_dev

    prim_hist = prim_rsi - 50.0
    sec_hist = sec_rsi - 50.0
    sec_trend = sec_line - 50.0
    zero_line = pd.Series(0.0, index=df.index)

    hist_colors = []
    for i in range(len(df)):
        sh = float(sec_hist.iloc[i])
        ph = float(prim_hist.iloc[i])
        bu = float(boll_upper.iloc[i])
        bl = float(boll_lower.iloc[i])
        if sh > threshold_sec and ph > bu:
            hist_colors.append("#00c3ff")
        elif sh < -threshold_sec and ph < bl:
            hist_colors.append("#ff0062")
        elif abs(sh) > threshold_sec:
            hist_colors.append("rgba(112, 112, 112, 0.75)")
        else:
            hist_colors.append("rgba(112, 112, 112, 0.18)")

    last_sh = float(sec_hist.iloc[-1])
    last_ph = float(prim_hist.iloc[-1])
    last_bu = float(boll_upper.iloc[-1])
    last_bl = float(boll_lower.iloc[-1])

    if last_sh > threshold_sec and last_ph > last_bu:
        signal = "buy"
        reason = "QQE MOD 多头共振信号 (Secondary RSI > 3 且 Primary 突破布林上轨)"
    elif last_sh < -threshold_sec and last_ph < last_bl:
        signal = "sell"
        reason = "QQE MOD 空头共振信号 (Secondary RSI < -3 且 Primary 跌破布林下轨)"
    elif last_ph > 0:
        signal = "hold"
        reason = "Primary RSI 位于零轴上方偏多区间"
    else:
        signal = "hold"
        reason = "Primary RSI 位于零轴下方偏空区间"

    return {
        "signal": signal,
        "reason": reason,
        "metrics": {
            "primary_rsi_zero": round(last_ph, 4),
            "secondary_rsi_zero": round(last_sh, 4),
            "secondary_trend": round(float(sec_trend.iloc[-1]), 4),
        },
        "plots": [
            {
                "name": "Secondary RSI Histogram",
                "type": "histogram",
                "color": "#707070",
                "values": sec_hist,
                "colors": hist_colors,
            },
            {
                "name": "Secondary QQE Trend Line",
                "type": "line",
                "color": "#ffffff",
                "values": sec_trend,
            },
            {
                "name": "Zero Line",
                "type": "line",
                "color": "rgba(255,255,255,0.35)",
                "values": zero_line,
            },
        ],
    }
