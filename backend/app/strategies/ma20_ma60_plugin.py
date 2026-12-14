from __future__ import annotations

from typing import Any

import pandas as pd

from app.schemas.models import PositionState, TechnicalSnapshot
from app.strategies.base import BaseStrategyPlugin


class MA20MA60TrendPlugin(BaseStrategyPlugin):
    plugin_id = "ma20_ma60_trend_plugin"
    name = "MA20/MA60 多头趋势护航插件"
    description = "当个股或ETF保持日线 MA20 > MA60 且收盘站稳 MA20 上方时，输出趋势延续信号并标记多头斜率。"

    def evaluate(
        self,
        symbol: str,
        daily_df: pd.DataFrame,
        technical: TechnicalSnapshot,
        position: PositionState | None = None,
    ) -> dict[str, Any]:
        ma20_series = daily_df["close"].rolling(20, min_periods=1).mean()
        ma20_slope_5d = (
            float((ma20_series.iloc[-1] - ma20_series.iloc[-6]) / ma20_series.iloc[-6])
            if len(ma20_series) >= 6 and ma20_series.iloc[-6] > 0
            else 0.0
        )
        bullish_aligned = technical.ma20 > technical.ma60 and technical.close > technical.ma20
        return {
            "plugin_id": self.plugin_id,
            "symbol": symbol,
            "bullish_aligned": bullish_aligned,
            "ma20_slope_5d": round(ma20_slope_5d, 5),
            "suggest_extend_hold": bullish_aligned and ma20_slope_5d > 0,
        }
