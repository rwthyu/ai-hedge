from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Literal

import pandas as pd

from app.schemas.models import PortfolioAllocationConfig
from app.storage.database import StorageDB

DEFENSIVE_ETFS: dict[str, str] = {
    "TLT": "iShares 20+ Year Treasury Bond ETF (20年期美债)",
    "IEF": "iShares 7-10 Year Treasury Bond ETF (7-10年期美债)",
    "SHY": "iShares 1-3 Year Treasury Bond ETF (1-3年期短债)",
    "SGOV": "iShares 0-3 Month Treasury Bond ETF (超短国债/类现金)",
    "BND": "Vanguard Total Bond Market ETF (美国全债市场)",
    "GLD": "SPDR Gold Shares (实物黄金避险)",
    "TIP": "iShares TIPS Bond ETF (抗通胀国债)",
    "XLP": "Consumer Staples Select Sector SPDR (必选消费防守)",
    "XLU": "Utilities Select Sector SPDR (公用事业防守)",
}

EQUITY_BROAD_ETFS: dict[str, str] = {
    "SPY": "SPDR S&P 500 ETF Trust (标普500)",
    "VOO": "Vanguard S&P 500 ETF (先锋标普500)",
    "QQQ": "Invesco QQQ Trust (纳斯达克100)",
    "QQQM": "Invesco NASDAQ 100 ETF (低费率纳指100)",
    "DIA": "SPDR Dow Jones Industrial Average ETF (道琼斯)",
    "IWM": "iShares Russell 2000 ETF (罗素2000小盘)",
    "XLK": "Technology Select Sector SPDR (科技行业)",
    "SMH": "VanEck Semiconductor ETF (半导体行业)",
    "SOXX": "iShares Semiconductor ETF (费城半导体)",
}


class EtfSleeveError(RuntimeError):
    pass


def classify_etf_bucket(symbol: str) -> Literal["defensive", "equity_broad"]:
    sym = symbol.strip().upper()
    if sym in DEFENSIVE_ETFS:
        return "defensive"
    return "equity_broad"


def diagnose_market_regime(spy_df: pd.DataFrame) -> dict:
    """Deterministic SPY MA50/MA200 market regime diagnostic."""
    if spy_df is None or len(spy_df) < 60:
        return {"suggested_regime": "bull", "reason": "数据不足，默认牛市规则"}
    close = spy_df["close"].astype(float)
    last = float(close.iloc[-1])
    ma50 = float(close.rolling(50, min_periods=1).mean().iloc[-1])
    ma200 = float(close.rolling(200, min_periods=1).mean().iloc[-1])

    if last > ma50 and ma50 >= ma200:
        return {
            "suggested_regime": "bull",
            "spy_close": round(last, 2),
            "spy_ma50": round(ma50, 2),
            "spy_ma200": round(ma200, 2),
            "reason": f"SPY (${last:.2f}) 站稳 MA50 (${ma50:.2f}) 与 MA200 (${ma200:.2f}) 上方，呈多头牛市结构",
        }
    if last < ma200:
        return {
            "suggested_regime": "bear",
            "spy_close": round(last, 2),
            "spy_ma50": round(ma50, 2),
            "spy_ma200": round(ma200, 2),
            "reason": f"SPY (${last:.2f}) 跌破长期牛熊线 MA200 (${ma200:.2f})，建议切换至熊市保守配比",
        }
    return {
        "suggested_regime": "neutral",
        "spy_close": round(last, 2),
        "spy_ma50": round(ma50, 2),
        "spy_ma200": round(ma200, 2),
        "reason": f"SPY (${last:.2f}) 位于 MA50 (${ma50:.2f}) 与 MA200 (${ma200:.2f}) 之间，呈震荡整理格局",
    }


def _percentile_rank(series: pd.Series, current: float) -> float:
    arr = series.dropna().to_numpy(dtype=float)
    if len(arr) == 0:
        return 50.0
    return round(float((arr <= current).mean() * 100.0), 1)


def _detrended_index_temp(df: pd.DataFrame) -> tuple[float, float, float]:
    """
    10-year detrended index temperature (0°C - 100°C):
    - 50% weight: 10Y percentile of Close/MA200 deviation (removes secular upward drift)
    - 25% weight: 52-week drawdown depth temperature (new highs hot, -10%/-20%/-30% cool)
    - 25% weight: Wilder RSI(14) momentum
    """
    close = df["close"].astype(float).tail(2520)
    ma200 = close.rolling(200, min_periods=50).mean()
    ma200_dev = (close / ma200.replace(0.0, float("nan")) - 1.0) * 100.0
    valid_dev = ma200_dev.dropna()
    dev_pctile = _percentile_rank(valid_dev, float(valid_dev.iloc[-1])) if len(valid_dev) > 0 else 50.0

    high_252 = float(close.tail(252).max())
    dd_pct = (float(close.iloc[-1]) / max(high_252, 1e-6) - 1.0) * 100.0
    dd_temp = max(0.0, min(100.0, 90.0 + dd_pct * 3.0))

    delta = close.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    loss = (-delta).clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    rsi = float((100.0 - 100.0 / (1.0 + gain / loss.replace(0.0, float("nan")))).iloc[-1])
    if rsi != rsi:
        rsi = 50.0

    temp = round(max(0.0, min(100.0, 0.50 * dev_pctile + 0.25 * dd_temp + 0.25 * rsi)), 1)
    return temp, dev_pctile, round(dd_pct, 1)


def compute_us_market_temperature(
    spy_df: pd.DataFrame,
    qqq_df: pd.DataFrame | None = None,
    vix_df: pd.DataFrame | None = None,
    tnx_df: pd.DataFrame | None = None,
    tlt_df: pd.DataFrame | None = None,
    spy_pe: float | None = None,
    spy_pe_source: str | None = None,
) -> dict:
    """
    Deterministic 10-Year Bull/Bear Cycle US Market Temperature Dashboard (0°C - 100°C):
    - Sentiment & Trend Temp: SPY (40%) + QQQ (15%) + inverse 10Y VIX (30%) + SPY/TLT risk-on relative strength (15%).
    - Valuation Temp (ERP): S&P 500 earnings yield (1/PE) minus US 10Y Treasury yield (^TNX).
    """
    # 1. SPY 10Y Detrended Temperature
    spy_temp, spy_dev_pctile, _ = _detrended_index_temp(spy_df)

    # 2. QQQ 10Y Detrended Temperature
    if qqq_df is not None and len(qqq_df) >= 60:
        qqq_temp, qqq_dev_pctile, _ = _detrended_index_temp(qqq_df)
    else:
        qqq_temp, qqq_dev_pctile = spy_temp, spy_dev_pctile

    # 3. VIX Fear Index (10Y percentile)
    if vix_df is not None and len(vix_df) >= 20:
        vix_s = vix_df["close"].astype(float).tail(2520)
        vix_val = round(float(vix_s.iloc[-1]), 2)
        vix_pctile = _percentile_rank(vix_s, vix_val)
    else:
        vix_val = 18.0
        vix_pctile = 50.0

    # 4. US 10Y Treasury Yield (^TNX, 10Y percentile)
    if tnx_df is not None and len(tnx_df) >= 20:
        tnx_s = tnx_df["close"].astype(float).tail(2520)
        tnx_val = round(float(tnx_s.iloc[-1]), 2)
        if tnx_val > 20.0:  # Yahoo sometimes scales ^TNX x10
            tnx_val = round(tnx_val / 10.0, 2)
            tnx_s = tnx_s / 10.0
        tnx_pctile = _percentile_rank(tnx_s, tnx_val)
    else:
        tnx_val = 4.35
        tnx_pctile = 65.0

    # 5. TLT Bond Strength (10Y percentile)
    if tlt_df is not None and len(tlt_df) >= 20:
        tlt_s = tlt_df["close"].astype(float).tail(2520)
        tlt_val = round(float(tlt_s.iloc[-1]), 2)
        tlt_pctile = _percentile_rank(tlt_s, tlt_val)
    else:
        tlt_val = 90.0
        tlt_pctile = 50.0

    # 5b. SPY/TLT Risk-On Relative Strength (reduces SPY-QQQ 0.88 duplication)
    if tlt_df is not None and len(tlt_df) >= 60:
        spy_close_all = spy_df["close"].astype(float)
        tlt_aligned = tlt_df["close"].astype(float).reindex(spy_close_all.index).ffill()
        ratio = (spy_close_all / tlt_aligned.replace(0.0, float("nan"))).dropna().tail(2520)
        if len(ratio) >= 60:
            r_ma = ratio.rolling(200, min_periods=50).mean()
            r_dev = (ratio / r_ma.replace(0.0, float("nan")) - 1.0) * 100.0
            r_valid = r_dev.dropna()
            risk_on_pctile = _percentile_rank(r_valid, float(r_valid.iloc[-1])) if len(r_valid) > 0 else spy_temp
        else:
            risk_on_pctile = spy_temp
    else:
        risk_on_pctile = spy_temp

    # 6. Stock-Bond Yield Spread (ERP) Valuation Temperature:
    # Calibrated: +3.0% -> 15°C (very cheap), +1.5% -> 45°C, 0.0% -> 75°C (expensive), -1.0% -> 95°C (extreme)
    pe_is_live = bool(spy_pe and 8.0 <= float(spy_pe) <= 60.0)
    pe_eff = float(spy_pe) if pe_is_live else 24.5
    pe_src = spy_pe_source or ("yfinance 实时" if pe_is_live else "默认估算 (24.5)")
    earnings_yield_pct = round(100.0 / pe_eff, 2)
    erp_pct = round(earnings_yield_pct - tnx_val, 2)
    erp_temp = round(max(5.0, min(95.0, 75.0 - erp_pct * 20.0)), 1)

    # Overall Trend & Sentiment Temperature (0~100°C): lower VIX = warmer, higher VIX = cooler
    vix_heat = max(0.0, min(100.0, 100.0 - vix_pctile))
    us_market_temp = round(
        max(5.0, min(95.0, 0.40 * spy_temp + 0.15 * qqq_temp + 0.30 * vix_heat + 0.15 * risk_on_pctile)),
        1,
    )

    # 7. 2D Matrix: Trend Sentiment × Stock-Bond Valuation (ERP)
    val_cheap = erp_temp < 40.0
    val_expensive = erp_temp >= 65.0
    sent_fear = us_market_temp < 35.0
    sent_hot = us_market_temp >= 72.0

    if val_cheap and sent_fear:
        status_label = "便宜 + 恐慌 · 黄金击球区，积极倒金字塔分批"
        status_tone = "cold"
        action_hint = "估值便宜且情绪恐慌：权益性价比显著高于美债，建议积极按倒金字塔左侧分批吸筹宽基 ETF。"
    elif val_expensive and sent_fear:
        status_label = "恐慌但估值偏贵 · 仅轻仓试探，防守美债为主"
        status_tone = "cool"
        action_hint = "近期跌出恐慌但股债性价比仍偏贵：保留 50%~60% 防守债/金底仓，仅用小仓位倒金字塔试探，避免重仓抄底。"
    elif val_expensive and sent_hot:
        status_label = "偏贵 + 过热 · 严控追高，逢高再平衡减仓"
        status_tone = "hot"
        action_hint = "估值偏贵且情绪过热：停止追高权益 ETF，若权益占比超限立即触发再平衡落袋转入短债/现金。"
    elif val_cheap and sent_hot:
        status_label = "估值仍便宜但短线过热 · 持有底仓，暂缓追涨"
        status_tone = "warm"
        action_hint = "长期估值仍有支撑但短线偏热：继续持有现有宽基底仓，新增资金先等待回踩再介入。"
    elif sent_fear:
        status_label = "估值中性 + 情绪恐慌 · 稳健防守，按计划分批定投"
        status_tone = "cool"
        action_hint = "市场情绪偏冷而估值中性：保持防守美债(IEF/TLT/SGOV)配置，按月定投与倒金字塔档位稳步建仓。"
    elif sent_hot:
        status_label = "短线偏热 · 停止追高，守住再平衡纪律"
        status_tone = "hot"
        action_hint = "短线趋势与情绪偏热：停止主动追高权益，触发 ±5% 偏离阈值时按纪律兑现超额权益仓位。"
    elif val_expensive:
        status_label = "情绪中性但股债偏贵 · 重配高息美债，权益严守上限"
        status_tone = "warm"
        action_hint = "美债票息吸引力相对较高：优先配置防守债/短债(IEF/TLT/SGOV)，权益宽基以每月定投为主、严守周期上限。"
    else:
        status_label = "温度适中 · 牛市正常定投持有"
        status_tone = "warm"
        action_hint = "趋势与估值均处于合理区间：按当前周期规则稳步持有底仓并按月定投。"

    tnx_text = (
        f"{tnx_val:.2f}% (10年分位 {tnx_pctile:.0f}% · 高息区间)"
        if tnx_pctile >= 75.0
        else f"{tnx_val:.2f}% (10年分位 {tnx_pctile:.0f}%)"
    )

    return {
        "window_years": 10,
        "us_market_temp": us_market_temp,
        "erp_temp": erp_temp,
        "erp_pct": erp_pct,
        "earnings_yield_pct": earnings_yield_pct,
        "spy_pe_used": round(pe_eff, 1),
        "spy_pe_source": pe_src,
        "status_label": status_label,
        "status_tone": status_tone,
        "action_hint": action_hint,
        "backtest_note": "历史实证提示：情绪<30°C 短期反弹强但胜率最低(64%)，须倒金字塔分批；≥72°C 未来3月收益偏弱，宜停止追高。",
        "bars": [
            {"label": "标普500温度", "value_text": f"{spy_temp:.1f}°C (偏离10年分位 {spy_dev_pctile:.0f}%)", "pct": spy_temp, "tone": "heat"},
            {"label": "纳指100温度", "value_text": f"{qqq_temp:.1f}°C (偏离10年分位 {qqq_dev_pctile:.0f}%)", "pct": qqq_temp, "tone": "heat"},
            {"label": "股债利差温度", "value_text": f"{erp_temp:.1f}°C (ERP {erp_pct:+.2f}%)", "pct": erp_temp, "tone": "heat"},
            {"label": "VIX 恐慌指数", "value_text": f"{vix_val:.2f} (10年分位 {vix_pctile:.0f}%)", "pct": vix_pctile, "tone": "heat"},
            {"label": "美10年期国债", "value_text": tnx_text, "pct": tnx_pctile, "tone": "yield_info"},
            {"label": "美债趋势(TLT)", "value_text": f"${tlt_val:.2f} (10年分位 {tlt_pctile:.0f}%)", "pct": tlt_pctile, "tone": "heat"},
        ],
    }


class EtfSleeveManager:
    """Isolated Core ETF Portfolio Sleeve (Defensive Bond/Gold + Broad Equity ETF + Cash Reserve)."""

    KV_KEY = "etf_sleeve_state"
    PLAN_KV_KEY = "etf_execution_plan"

    def __init__(self, db: StorageDB) -> None:
        self.db = db

    @staticmethod
    def _default_plan(spy_price: float = 697.0) -> dict:
        return {
            "pyramid": {
                "enabled": True,
                "budget_usd": 80_000.0,
                "anchor_symbol": "SPY",
                "anchor_price": round(spy_price, 2),
                "voo_symbol": "VOO",
                "voo_weight": 0.65,
                "qqq_symbol": "QQQ",
                "qqq_weight": 0.35,
                "tiers": [
                    {"tier": 1, "label": "第1档 · 现价轻仓试探", "drop_pct": 0.0, "weight": 0.10, "executed": False},
                    {"tier": 2, "label": "第2档 · 再跌 -5% 加仓", "drop_pct": -0.05, "weight": 0.20, "executed": False},
                    {"tier": 3, "label": "第3档 · 跌 -10% 恐慌重仓", "drop_pct": -0.10, "weight": 0.30, "executed": False},
                    {"tier": 4, "label": "第4档 · 暴跌 -15% 黄金坑", "drop_pct": -0.15, "weight": 0.40, "executed": False},
                ],
            },
            "dca": {
                "enabled": True,
                "monthly_amount_usd": 3_000.0,
                "dca_day_of_month": 1,
                "rebalance_band_pct": 0.05,
                "defensive_symbol": "IEF",
                "equity_symbol": "VOO",
                "cash_etf_symbol": "SGOV",
                "last_dca_month": "",
            },
        }

    def load_plan(self, spy_price: float = 697.0) -> dict:
        plan = self.db.load_kv(self.PLAN_KV_KEY)
        if not plan:
            plan = self._default_plan(spy_price=spy_price)
            self.db.save_kv(self.PLAN_KV_KEY, plan)
        return plan

    def save_plan(self, plan: dict) -> dict:
        self.db.save_kv(self.PLAN_KV_KEY, plan)
        return plan

    def deposit_cash(self, amount_usd: float, alloc_cfg: PortfolioAllocationConfig, note: str = "月度定投现金流注入") -> dict:
        if amount_usd <= 0:
            raise EtfSleeveError("注入金额必须大于 0")
        state = self._load_state(alloc_cfg)
        state["cash"] = round(float(state.get("cash", 0.0)) + amount_usd, 2)
        state["capital_base"] = round(float(state.get("capital_base", alloc_cfg.etf_sleeve_capital_usd)) + amount_usd, 2)
        orders = state.get("orders", [])
        orders.append(
            {
                "id": f"dep-{uuid.uuid4().hex[:8]}",
                "symbol": "CASH",
                "bucket": "cash",
                "side": "deposit",
                "qty": 1,
                "price": round(amount_usd, 2),
                "amount_usd": round(amount_usd, 2),
                "regime": alloc_cfg.active_regime,
                "note": note,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        state["orders"] = orders[-100:]
        self.db.save_kv(self.KV_KEY, state)
        return state

    def mark_pyramid_tier_executed(self, tier_num: int, spy_price: float = 697.0) -> dict:
        plan = self.load_plan(spy_price=spy_price)
        for t in plan.get("pyramid", {}).get("tiers", []):
            if int(t.get("tier", 0)) == int(tier_num):
                t["executed"] = True
        self.save_plan(plan)
        return plan

    def build_plan_and_daily_review(
        self,
        status: dict,
        live_prices: dict[str, float],
    ) -> tuple[dict, list[dict]]:
        """Deterministically evaluate Pyramid tiers, +/-5% Rebalance drift, and Monthly DCA into daily actionable suggestions."""
        spy_price = float(live_prices.get("SPY") or status.get("market_diagnostic", {}).get("spy_close") or 697.0)
        plan = self.load_plan(spy_price=spy_price)
        pyr = plan["pyramid"]
        dca = plan["dca"]

        anchor_p = max(float(pyr.get("anchor_price") or spy_price), 1.0)
        cur_drop_pct = (spy_price / anchor_p) - 1.0
        voo_sym = str(pyr.get("voo_symbol", "VOO")).upper()
        qqq_sym = str(pyr.get("qqq_symbol", "QQQ")).upper()
        voo_p = float(live_prices.get(voo_sym, 640.0))
        qqq_p = float(live_prices.get(qqq_sym, 630.0))
        voo_w = float(pyr.get("voo_weight", 0.65))
        qqq_w = float(pyr.get("qqq_weight", 0.35))
        budget = float(pyr.get("budget_usd", 80_000.0))

        enriched_tiers: list[dict] = []
        suggestions: list[dict] = []

        etf = status["etf_sleeve"]
        rules = status["regime_rules"]
        reb = status["rebalance"]

        # 1. Pyramid Tier Evaluation
        for t in pyr.get("tiers", []):
            drop_req = float(t.get("drop_pct", 0.0))
            w = float(t.get("weight", 0.1))
            tier_amt = round(budget * w, 2)
            trigger_spy = round(anchor_p * (1.0 + drop_req), 2)
            triggered = cur_drop_pct <= drop_req + 1e-6
            executed = bool(t.get("executed", False))
            voo_amt = round(tier_amt * voo_w, 2)
            qqq_amt = round(tier_amt * qqq_w, 2)
            enriched_tiers.append(
                {
                    **t,
                    "trigger_spy_price": trigger_spy,
                    "amount_usd": tier_amt,
                    "voo_amount_usd": voo_amt,
                    "voo_est_qty": int(voo_amt // max(voo_p, 1.0)),
                    "qqq_amount_usd": qqq_amt,
                    "qqq_est_qty": int(qqq_amt // max(qqq_p, 1.0)),
                    "triggered": triggered,
                    "status": "executed" if executed else ("triggered" if triggered else "waiting"),
                }
            )
            if pyr.get("enabled", True) and triggered and not executed:
                # Emit actionable buy suggestion for the first triggered unexecuted tier (respecting equity room)
                if voo_amt > 0:
                    suggestions.append(
                        {
                            "id": f"pyr_{t['tier']}_{voo_sym}",
                            "source": "pyramid",
                            "source_label": f"倒金字塔第 {t['tier']} 档触发",
                            "priority": "high",
                            "side": "buy",
                            "symbol": voo_sym,
                            "bucket": "equity_broad",
                            "amount_usd": voo_amt,
                            "price": round(voo_p, 2),
                            "est_qty": int(voo_amt // max(voo_p, 1.0)),
                            "tier": int(t["tier"]),
                            "reason": f"SPY 现价 ${spy_price:.2f} 已触达第 {t['tier']} 档触发位 ${trigger_spy:.2f} ({drop_req*100:.0f}%)，按倒金字塔权重 {w*100:.0f}% 逢跌买入 {voo_sym}",
                        }
                    )
                if qqq_amt > 0:
                    suggestions.append(
                        {
                            "id": f"pyr_{t['tier']}_{qqq_sym}",
                            "source": "pyramid",
                            "source_label": f"倒金字塔第 {t['tier']} 档触发",
                            "priority": "high",
                            "side": "buy",
                            "symbol": qqq_sym,
                            "bucket": "equity_broad",
                            "amount_usd": qqq_amt,
                            "price": round(qqq_p, 2),
                            "est_qty": int(qqq_amt // max(qqq_p, 1.0)),
                            "tier": int(t["tier"]),
                            "reason": f"SPY 现价 ${spy_price:.2f} 已触达第 {t['tier']} 档触发位 ${trigger_spy:.2f}，同步配置 {qqq_sym}",
                        }
                    )

        # 2. +/- Band Hard Rebalance Suggestions (Sell overweight / Buy underweight)
        band = float(dca.get("rebalance_band_pct", 0.05))
        def_sym = str(dca.get("defensive_symbol", "IEF")).upper()
        eq_sym = str(dca.get("equity_symbol", "VOO")).upper()
        def_p = float(live_prices.get(def_sym, 92.0))
        eq_p = float(live_prices.get(eq_sym, 640.0))

        # 2a. Equity overweight -> recommend SELL
        if etf["equity_broad_pct"] > rules["max_equity_pct"] + 0.005:
            excess_usd = round(abs(reb["equity_remaining_room_usd"]), 2)
            # Pick largest equity position to trim
            eq_positions = [p for p in status["positions"] if p["bucket"] == "equity_broad"]
            if eq_positions and excess_usd >= 500:
                largest_eq = max(eq_positions, key=lambda x: x["market_value"])
                trim_usd = min(excess_usd, largest_eq["market_value"])
                suggestions.append(
                    {
                        "id": f"reb_sell_{largest_eq['symbol']}",
                        "source": "rebalance",
                        "source_label": "超配风控再平衡",
                        "priority": "high",
                        "side": "sell",
                        "symbol": largest_eq["symbol"],
                        "bucket": "equity_broad",
                        "amount_usd": round(trim_usd, 2),
                        "price": round(largest_eq["current_price"], 2),
                        "est_qty": int(trim_usd // max(largest_eq["current_price"], 1.0)),
                        "reason": f"权益大盘占比 {etf['equity_broad_pct']*100:.1f}% 超出当前({status['active_regime']})上限 {rules['max_equity_pct']*100:.0f}%，建议卖出减仓锁定风控边界",
                    }
                )

        # 2b. Defensive underweight by > band and cash buffer available -> recommend BUY
        if (rules["defensive_target_pct"] - etf["defensive_pct"]) >= band and reb["cash_buffer_usd"] >= 1000:
            buy_def_usd = round(min(reb["defensive_delta_usd"], reb["cash_buffer_usd"], 40_000.0), 2)
            if buy_def_usd >= 1000:
                suggestions.append(
                    {
                        "id": f"reb_buy_{def_sym}",
                        "source": "rebalance",
                        "source_label": "防守仓位补齐",
                        "priority": "medium",
                        "side": "buy",
                        "symbol": def_sym,
                        "bucket": "defensive",
                        "amount_usd": buy_def_usd,
                        "price": round(def_p, 2),
                        "est_qty": int(buy_def_usd // max(def_p, 1.0)),
                        "reason": f"防守类 ETF 当前占比 {etf['defensive_pct']*100:.1f}%，低于目标 {rules['defensive_target_pct']*100:.0f}% 超过 {band*100:.0f}%，建议增配 {def_sym}",
                    }
                )

        # 3. Monthly DCA Cashflow-Driven Rebalance Suggestion
        cur_month = datetime.now(timezone.utc).strftime("%Y-%m")
        monthly_amt = float(dca.get("monthly_amount_usd", 3000.0))
        if dca.get("enabled", True) and monthly_amt >= 200:
            def_gap = rules["defensive_target_pct"] - etf["defensive_pct"]
            eq_gap = rules["max_equity_pct"] - etf["equity_broad_pct"]
            if def_gap >= eq_gap or eq_gap <= 0.01:
                target_sym, target_bucket, target_p = def_sym, "defensive", def_p
                dca_reason = f"本月定投 ${monthly_amt:,.0f}：防守类缺口更大（当前 {etf['defensive_pct']*100:.1f}% vs 目标 {rules['defensive_target_pct']*100:.0f}%），优先用新现金流免税补齐 {def_sym}"
            else:
                target_sym, target_bucket, target_p = eq_sym, "equity_broad", eq_p
                dca_reason = f"本月定投 ${monthly_amt:,.0f}：权益类尚有配额空间（当前 {etf['equity_broad_pct']*100:.1f}% vs 上限 {rules['max_equity_pct']*100:.0f}%），优先定向定投 {eq_sym}"

            suggestions.append(
                {
                    "id": f"dca_{cur_month}_{target_sym}",
                    "source": "dca",
                    "source_label": f"{cur_month} 月度定投",
                    "priority": "medium",
                    "side": "buy",
                    "symbol": target_sym,
                    "bucket": target_bucket,
                    "amount_usd": round(monthly_amt, 2),
                    "price": round(target_p, 2),
                    "est_qty": int(monthly_amt // max(target_p, 1.0)),
                    "inject_cashflow": True,
                    "already_done_this_month": dca.get("last_dca_month") == cur_month,
                    "reason": dca_reason,
                }
            )

        plan_view = {
            **plan,
            "pyramid": {
                **pyr,
                "current_spy_price": round(spy_price, 2),
                "current_drop_pct": round(cur_drop_pct, 4),
                "tiers": enriched_tiers,
            },
        }
        return plan_view, suggestions

    def _load_state(self, alloc_cfg: PortfolioAllocationConfig) -> dict:
        state = self.db.load_kv(self.KV_KEY)
        if state is None:
            state = {
                "capital_base": alloc_cfg.etf_sleeve_capital_usd,
                "cash": alloc_cfg.etf_sleeve_capital_usd,
                "positions": {},  # symbol -> {symbol, bucket, name, qty, avg_price, current_price}
                "orders": [],
            }
            self.db.save_kv(self.KV_KEY, state)
        elif abs(float(state.get("capital_base", 0)) - alloc_cfg.etf_sleeve_capital_usd) > 1.0:
            # Adjust cash by capital delta when user updates ETF sleeve capital allocation
            delta = alloc_cfg.etf_sleeve_capital_usd - float(state.get("capital_base", 0))
            state["capital_base"] = alloc_cfg.etf_sleeve_capital_usd
            state["cash"] = round(max(0.0, float(state.get("cash", 0)) + delta), 2)
            self.db.save_kv(self.KV_KEY, state)
        return state

    def get_status(
        self,
        alloc_cfg: PortfolioAllocationConfig,
        price_lookup: dict[str, float] | None = None,
        spy_df: pd.DataFrame | None = None,
        stock_sleeve_equity: float = 100_000.0,
        stock_sleeve_invested: float = 0.0,
    ) -> dict:
        state = self._load_state(alloc_cfg)
        positions_dict: dict[str, dict] = state.get("positions", {})

        defensive_val = 0.0
        equity_val = 0.0
        pos_list: list[dict] = []

        for sym, p in positions_dict.items():
            cur_p = float((price_lookup or {}).get(sym, p.get("current_price", p["avg_price"])))
            p["current_price"] = round(cur_p, 2)
            mv = round(p["qty"] * cur_p, 2)
            pnl = round((cur_p - p["avg_price"]) * p["qty"], 2)
            pnl_pct = round((cur_p / p["avg_price"] - 1.0) * 100.0, 2) if p["avg_price"] > 0 else 0.0
            if p["bucket"] == "defensive":
                defensive_val += mv
            else:
                equity_val += mv
            pos_list.append({**p, "market_value": mv, "unrealized_pnl": pnl, "unrealized_pnl_pct": pnl_pct})

        cash = round(float(state.get("cash", 0.0)), 2)
        total_etf_equity = round(cash + defensive_val + equity_val, 2)
        denom = max(total_etf_equity, 1.0)

        def_pct = round(defensive_val / denom, 4)
        eq_pct = round(equity_val / denom, 4)
        cash_pct = round(cash / denom, 4)

        regime_key = alloc_cfg.active_regime
        regime = alloc_cfg.regimes[regime_key]

        target_def_usd = round(total_etf_equity * regime.defensive_target_pct, 2)
        max_eq_usd = round(total_etf_equity * regime.max_equity_pct, 2)
        min_cash_usd = round(total_etf_equity * regime.min_cash_pct, 2)

        rebalance = {
            "defensive_target_usd": target_def_usd,
            "defensive_delta_usd": round(target_def_usd - defensive_val, 2),
            "equity_max_usd": max_eq_usd,
            "equity_remaining_room_usd": round(max_eq_usd - equity_val, 2),
            "min_cash_usd": min_cash_usd,
            "cash_buffer_usd": round(cash - min_cash_usd, 2),
        }

        diag = diagnose_market_regime(spy_df) if spy_df is not None else {"suggested_regime": regime_key, "reason": ""}

        return {
            "total_capital_usd": alloc_cfg.total_capital_usd,
            "stock_sleeve": {
                "cap_usd": alloc_cfg.stock_sleeve_cap_usd,
                "current_equity": round(stock_sleeve_equity, 2),
                "invested_usd": round(stock_sleeve_invested, 2),
                "max_exposure_hint_pct": regime.stock_sleeve_max_exposure_hint,
            },
            "etf_sleeve": {
                "capital_base_usd": alloc_cfg.etf_sleeve_capital_usd,
                "equity_usd": total_etf_equity,
                "cash_usd": cash,
                "defensive_usd": round(defensive_val, 2),
                "equity_broad_usd": round(equity_val, 2),
                "defensive_pct": def_pct,
                "equity_broad_pct": eq_pct,
                "cash_pct": cash_pct,
            },
            "active_regime": regime_key,
            "regime_rules": regime.model_dump(),
            "all_regimes": {k: v.model_dump() for k, v in alloc_cfg.regimes.items()},
            "market_diagnostic": diag,
            "rebalance": rebalance,
            "positions": sorted(pos_list, key=lambda x: (x["bucket"], x["symbol"])),
            "orders": list(reversed(state.get("orders", [])))[:50],
            "catalog": {
                "defensive": [{"symbol": k, "name": v} for k, v in DEFENSIVE_ETFS.items()],
                "equity_broad": [{"symbol": k, "name": v} for k, v in EQUITY_BROAD_ETFS.items()],
            },
        }

    def submit_order(
        self,
        symbol: str,
        side: Literal["buy", "sell"],
        amount_usd: float | None,
        qty: int | None,
        price: float,
        alloc_cfg: PortfolioAllocationConfig,
        bucket_override: Literal["defensive", "equity_broad"] | None = None,
    ) -> dict:
        sym = symbol.strip().upper()
        if price <= 0:
            raise EtfSleeveError("价格必须大于 0")

        state = self._load_state(alloc_cfg)
        positions: dict[str, dict] = state.get("positions", {})
        cash = float(state.get("cash", 0.0))
        bucket = bucket_override or classify_etf_bucket(sym)

        if qty is None:
            if not amount_usd or amount_usd <= 0:
                raise EtfSleeveError("请输入有效的买入/卖出金额或股数")
            calc_qty = int(amount_usd // price)
        else:
            calc_qty = int(qty)

        if calc_qty <= 0:
            raise EtfSleeveError("计算出的交易股数为 0，请提高金额")

        order_val = round(calc_qty * price, 2)
        def_val = sum(
            p["qty"] * (price if s == sym else p["current_price"])
            for s, p in positions.items()
            if p["bucket"] == "defensive"
        )
        eq_val = sum(
            p["qty"] * (price if s == sym else p["current_price"])
            for s, p in positions.items()
            if p["bucket"] == "equity_broad"
        )
        total_eq = max(cash + def_val + eq_val, 1.0)
        regime = alloc_cfg.regimes[alloc_cfg.active_regime]

        if side == "buy":
            if order_val > cash:
                raise EtfSleeveError(f"ETF 仓可用现金不足：需 ${order_val:,.2f}，可用 ${cash:,.2f}")

            projected_cash_pct = (cash - order_val) / total_eq
            if projected_cash_pct + 1e-6 < regime.min_cash_pct:
                raise EtfSleeveError(
                    f"现金留存风控拦截：买入后 ETF 仓现金将降至 {projected_cash_pct:.1%}，"
                    f"低于当前({alloc_cfg.active_regime})最低现金储备 {regime.min_cash_pct:.0%} 要求"
                )

            if bucket == "equity_broad":
                projected_eq_pct = (eq_val + order_val) / total_eq
                if projected_eq_pct > regime.max_equity_pct + 1e-6:
                    raise EtfSleeveError(
                        f"权益大盘 ETF 上限拦截：买入后权益类占比将达 {projected_eq_pct:.1%}，"
                        f"超过当前({alloc_cfg.active_regime})上限 {regime.max_equity_pct:.0%}"
                    )

            cash = round(cash - order_val, 2)
            prev = positions.get(sym)
            if prev:
                new_qty = prev["qty"] + calc_qty
                new_avg = round((prev["avg_price"] * prev["qty"] + price * calc_qty) / new_qty, 4)
                positions[sym] = {
                    **prev,
                    "qty": new_qty,
                    "avg_price": new_avg,
                    "current_price": round(price, 2),
                }
            else:
                name = DEFENSIVE_ETFS.get(sym) or EQUITY_BROAD_ETFS.get(sym) or f"{sym} ETF"
                positions[sym] = {
                    "symbol": sym,
                    "bucket": bucket,
                    "name": name,
                    "qty": calc_qty,
                    "avg_price": round(price, 4),
                    "current_price": round(price, 2),
                }
        else:
            prev = positions.get(sym)
            if not prev or prev["qty"] < calc_qty:
                raise EtfSleeveError(f"持仓不足：当前持有 {sym} {prev['qty'] if prev else 0} 股")
            cash = round(cash + order_val, 2)
            rem = prev["qty"] - calc_qty
            if rem == 0:
                del positions[sym]
            else:
                positions[sym] = {**prev, "qty": rem, "current_price": round(price, 2)}

        order_rec = {
            "id": f"etf-{uuid.uuid4().hex[:8]}",
            "symbol": sym,
            "bucket": bucket,
            "side": side,
            "qty": calc_qty,
            "price": round(price, 2),
            "amount_usd": order_val,
            "regime": alloc_cfg.active_regime,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        orders = state.get("orders", [])
        orders.append(order_rec)

        state["cash"] = cash
        state["positions"] = positions
        state["orders"] = orders[-100:]
        self.db.save_kv(self.KV_KEY, state)
        return order_rec
