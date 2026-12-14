# 支持直接使用富途/TradingView风格快捷函数：
# CLOSE, OPEN, HIGH, LOW, VOL, MA(s,n), EMA(s,n), REF(s,n), HHV(s,n), LLV(s,n), CROSS(a,b), STD(s,n)

def compute(df):
    fast = EMA(CLOSE, 8)
    slow = EMA(CLOSE, 21)
    dif = fast - slow
    sig = EMA(dif, 5)
    hist = dif - sig

    gold_cross = bool(CROSS(dif, sig).iloc[-1])
    dead_cross = bool(CROSS(sig, dif).iloc[-1])
    bullish_now = bool(dif.iloc[-1] > sig.iloc[-1] and hist.iloc[-1] > 0)

    if gold_cross or bullish_now:
        signal = "buy"
        reason = "EMA(8)/EMA(21) 动量处于多头强势区间"
    elif dead_cross:
        signal = "sell"
        reason = "EMA(8)/EMA(21) 动量死叉转弱"
    else:
        signal = "hold"
        reason = "动量中性观望"

    return {
        "signal": signal,
        "reason": reason,
        "metrics": {
            "ema_dif": round(float(dif.iloc[-1]), 4),
            "ema_hist": round(float(hist.iloc[-1]), 4),
        },
        "plots": [
            {"name": "动量差(DIF)", "type": "line", "color": "#38bdf8", "values": dif},
            {"name": "信号线(SIG)", "type": "line", "color": "#f59e0b", "values": sig},
            {"name": "动量柱", "type": "histogram", "color": "#10b981", "values": hist},
        ],
    }
