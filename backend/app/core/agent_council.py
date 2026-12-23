from __future__ import annotations

import asyncio
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Awaitable

import httpx

from app.schemas.models import (
    AgentCouncilConfig,
    AgentRole,
    AgentVerdict,
    AssetMetadata,
    CouncilDecision,
    NewsEvent,
    PatternMatchResult,
    TechnicalSnapshot,
)


@dataclass
class TickerAnalysisState:
    """Shared read-only state container (virattt/ai-hedge-fund style) fed to isolated analyst agents."""
    symbol: str
    metadata: AssetMetadata
    technical: TechnicalSnapshot
    pattern: PatternMatchResult
    news: list[NewsEvent]
    config: AgentCouncilConfig
    signal_track: str | None = None
    open_gap_pct: float | None = None
    close_pos: float | None = None
    low_vs_ma20_pct: float | None = None


_WEAK_B1_SECTOR_KEYWORDS = ("financial", "energy", "health", "金融", "能源", "医药", "医疗")


def _collect_b1_caution_risks(state: TickerAnalysisState) -> list[str]:
    """Deterministic B1 caution alerts for historically weak B1 sectors and >1.5% opening gaps."""
    if (state.signal_track or "").strip().upper() != "B1":
        return []
    alerts: list[str] = []
    sec = (state.metadata.sector or "").strip()
    sec_low = sec.lower()
    if sec_low and any(kw in sec_low for kw in _WEAK_B1_SECTOR_KEYWORDS):
        alerts.append(
            f"⚠️ B1行业警惕：{sec} 属历史 B1 弱势行业（金融/能源/医药样本内外 PF 0.33–0.61），易受事件与宏观反包，建议提高复核门槛"
        )
    if state.open_gap_pct is not None and state.open_gap_pct > 0.015:
        alerts.append(
            f"⚠️ B1跳空警惕：开盘高开 +{state.open_gap_pct:.1%}（> +1.5%），短线追高易回吐，建议确认量价承接再执行"
        )
    return alerts


def _collect_base_caution_risks(state: TickerAnalysisState) -> list[str]:
    """Deterministic Base caution alerts for deep MA20 breach, weak close position, and >1.5% opening gaps."""
    if (state.signal_track or "").strip().upper() != "BASE":
        return []
    alerts: list[str] = []
    if state.low_vs_ma20_pct is not None and state.low_vs_ma20_pct < -0.025:
        alerts.append(
            f"⚠️ Base深破警惕：盘中最低价跌破 MA20 达 {state.low_vs_ma20_pct:.1%}（< -2.5%），历史同组回踩胜率极低（0%），建议确认企稳承接再执行"
        )
    if state.close_pos is not None and state.close_pos < 0.60:
        alerts.append(
            f"⚠️ Base收弱警惕：日内收盘位置 {state.close_pos:.0%}（< 60%），历史样本内外 PF 明显弱于收强组（0.99 vs 1.90），建议防范假企稳"
        )
    if state.open_gap_pct is not None and state.open_gap_pct > 0.015:
        alerts.append(
            f"⚠️ Base跳空警惕：开盘高开 +{state.open_gap_pct:.1%}（> +1.5%），样本外高开追买 PF 仅 0.52，建议等待盘中回踩确认"
        )
    return alerts


def _collect_track_caution_risks(state: TickerAnalysisState) -> list[str]:
    """Collect all deterministic track-specific caution alerts without vetoing."""
    return [*_collect_b1_caution_risks(state), *_collect_base_caution_risks(state)]


def _stance_from_score(score: float) -> str:
    if score >= 1.0:
        return "bullish"
    if score <= -1.0:
        return "bearish"
    return "neutral"


def _clamp_score(val: float) -> float:
    return round(max(-5.0, min(5.0, float(val))), 2)


# ---------------------------------------------------------------------------
# Deterministic Rule-Based Fallback Scorers (Zero-Hallucination Safety Net)
# ---------------------------------------------------------------------------


def _fallback_trend_momentum(state: TickerAnalysisState) -> AgentVerdict:
    t = state.technical
    primary = state.pattern.horizon_stats.get(state.pattern.primary_horizon)
    score = 0.0
    signals: list[str] = []
    risks: list[str] = []

    if t.close > t.ema20 > t.ema50:
        score += 1.8
        signals.append("日线 EMA20 > EMA50 多头排列")
    elif t.close < t.ema50:
        score -= 1.8
        risks.append("价格位于 EMA50 下方，中期趋势偏弱")

    if t.macd_hist > 0:
        score += 0.6
        signals.append("MACD 柱状线为正，动量向上")
    else:
        score -= 0.5
        risks.append("MACD 动量转弱")

    if t.rs_vs_benchmark_20d > 0.01:
        score += 0.8
        signals.append(f"20日相对大盘超额收益 +{t.rs_vs_benchmark_20d:.1%}")
    elif t.rs_vs_benchmark_20d < -0.02:
        score -= 0.8
        risks.append(f"20日跑输基准 {t.rs_vs_benchmark_20d:.1%}")

    if primary and primary.sample_count >= 5:
        if primary.win_rate >= 0.62 and primary.expected_return >= 0.02:
            score += 1.4
            signals.append(f"相似K线未来{primary.horizon_days}日胜率 {primary.win_rate:.0%}，期望 +{primary.expected_return:.1%}")
        elif primary.win_rate < 0.45:
            score -= 1.2
            risks.append(f"历史相似形态胜率偏低 ({primary.win_rate:.0%})")

    if t.rsi14 > 74:
        score -= 0.8
        risks.append(f"RSI(14)={t.rsi14:.1f} 短线超买")

    final = _clamp_score(score)
    return AgentVerdict(
        agent_name="trend_momentum",
        score=final,
        stance=_stance_from_score(final),
        confidence=74,
        reasoning=f"基于确定性技术指标(EMA/MACD/RS={t.rs_vs_benchmark_20d:+.1%})与相似K线统计综合评估。",
        key_signals=signals or ["技术结构中性"],
        key_risks=risks or ["关注均线支撑有效性"],
        veto=False,
        fallback_used=True,
    )


def _fallback_value_fundamental(state: TickerAnalysisState) -> AgentVerdict:
    m = state.metadata
    score = 0.0
    signals: list[str] = []
    risks: list[str] = []

    if m.asset_type == "etf":
        # ETF-aware evaluation: AUM scale, low expense ratio, liquidity
        if (m.aum_usd or 0) >= 20e9:
            score += 1.6
            signals.append(f"ETF 规模雄厚 (AUM ${(m.aum_usd or 0)/1e9:.1f}B)，机构流动性极佳")
        elif (m.aum_usd or 0) >= 5e9:
            score += 0.9
            signals.append(f"ETF 规模稳健 (AUM ${(m.aum_usd or 0)/1e9:.1f}B)")
        if m.expense_ratio is not None and m.expense_ratio <= 0.0025:
            score += 0.9
            signals.append(f"低费率优势 ({m.expense_ratio:.2%})")
        if m.avg_dollar_volume_20d >= 200e6:
            score += 0.8
            signals.append(f"日均成交额 ${m.avg_dollar_volume_20d/1e6:.0f}M，滑点极低")
        reasoning = f"ETF 资产类型自动切换为规模/费率/流动性与板块结构评估视角（{m.sector}）。"
    else:
        # 1. Quality & Cash Flow (Gross/Operating Margin, ROE, FCF Yield)
        if m.gross_margins is not None:
            if m.gross_margins >= 0.55:
                score += 0.9
                signals.append(f"高毛利护城河 ({m.gross_margins:.0%})")
            elif m.gross_margins < 0.20:
                score -= 0.6
                risks.append(f"毛利率偏低 ({m.gross_margins:.0%})")

        if m.operating_margins is not None:
            if m.operating_margins >= 0.22:
                score += 0.8
                signals.append(f"强营业利润率 ({m.operating_margins:.0%})")
            elif m.operating_margins < 0.0:
                score -= 1.0
                risks.append(f"营业利润率转负 ({m.operating_margins:.1%})")

        fcf_y = m.fcf_yield
        if fcf_y is None and m.free_cashflow is not None and (m.market_cap_usd or 0) > 0:
            fcf_y = float(m.free_cashflow) / float(m.market_cap_usd)
        if fcf_y is not None:
            if fcf_y >= 0.03:
                score += 1.0
                signals.append(f"自由现金流充沛 (FCF Yield {fcf_y:.1%})")
            elif fcf_y < 0.0:
                score -= 1.2
                risks.append(f"自由现金流为负 (FCF Yield {fcf_y:.1%})，谨防纸面利润")
        elif m.free_cashflow is not None and m.free_cashflow < 0:
            score -= 1.0
            risks.append("自由现金流为负，现金造血偏弱")

        if m.roe is not None:
            if m.roe >= 0.20:
                score += 0.7
                signals.append(f"高盈利质量 ROE {m.roe:.0%}")
            elif m.roe < 0.0:
                score -= 0.8
                risks.append(f"ROE 为负 ({m.roe:.1%})")

        # 2. Growth & Forward EPS Expansion
        rev_g = m.revenue_growth
        earn_g = m.earnings_growth
        if rev_g is not None:
            if rev_g >= 0.25:
                score += 1.2
                signals.append(f"营收高增 +{rev_g:.1%}")
            elif rev_g >= 0.12:
                score += 0.7
                signals.append(f"营收稳健增长 +{rev_g:.1%}")
            elif rev_g < 0.0:
                score -= 1.2
                risks.append(f"营收负增长 ({rev_g:.1%})")

        if earn_g is not None:
            if earn_g >= 0.25:
                score += 0.8
                signals.append(f"盈利加速 +{earn_g:.1%}")
            elif earn_g < -0.10:
                score -= 0.9
                risks.append(f"盈利下滑 ({earn_g:.1%})")

        fpe = m.forward_pe or m.pe_ratio
        if m.pe_ratio is not None and m.forward_pe is not None and m.pe_ratio > 0 and m.forward_pe > 0:
            eps_exp = (m.pe_ratio / m.forward_pe) - 1.0
            if eps_exp >= 0.15:
                score += 0.6
                signals.append(f"未来12月一致预期盈利扩张 +{eps_exp:.0%}")

        # 3. GARP / PEG Valuation Match (exempt high-growth leaders from naive PE cap)
        best_g = max([g for g in (rev_g, earn_g) if g is not None], default=None)
        if fpe is not None and fpe > 0:
            g_pct = (best_g * 100.0) if best_g is not None else None
            if g_pct is not None and g_pct >= 25.0:
                peg = fpe / g_pct
                if peg <= 1.5:
                    score += 1.0
                    signals.append(f"高成长GARP匹配 (Forward PE {fpe:.1f}x, PEG {peg:.2f})")
                elif peg <= 2.5:
                    score += 0.3
                else:
                    score -= 0.6
                    risks.append(f"PEG 偏高 ({peg:.2f})，高估值透支成长")
            else:
                if fpe <= 20:
                    score += 1.2
                    signals.append(f"前瞻市盈率 {fpe:.1f}x 估值具备安全边际")
                elif fpe <= 32:
                    score += 0.5
                    signals.append(f"前瞻市盈率 {fpe:.1f}x 处于合理区间")
                elif fpe > 45 and (g_pct is None or g_pct < 12.0):
                    score -= 1.6
                    risks.append(f"低增速高估值泡沫 (Forward PE {fpe:.1f}x)，回撤风险大")
                elif fpe > 55:
                    score -= 1.0
                    risks.append(f"估值偏高 (Forward PE {fpe:.1f}x)")

        # 4. Balance Sheet Safety (exempt Financial Services / Utilities)
        sec_low = (m.sector or "").lower()
        is_fin_or_util = any(k in sec_low for k in ("financial", "bank", "insurance", "utilit", "real estate", "reit"))
        if not is_fin_or_util:
            if m.debt_to_equity is not None and m.current_ratio is not None:
                if m.debt_to_equity > 200 and m.current_ratio < 1.0:
                    score -= 1.2
                    risks.append(f"资产负债表偏脆 (负债率 {m.debt_to_equity:.0f}%, 流动比 {m.current_ratio:.2f})")
                elif m.debt_to_equity <= 80 and m.current_ratio >= 1.5:
                    score += 0.5
                    signals.append(f"资产负债表稳健 (流动比 {m.current_ratio:.2f})")
            elif m.current_ratio is not None and m.current_ratio < 0.9:
                score -= 0.7
                risks.append(f"短期流动比率偏低 ({m.current_ratio:.2f})")

        # 5. Street Consensus Target Upside (modest tie-breaker)
        if m.target_mean_price is not None and m.last_close > 0:
            upside = (m.target_mean_price / m.last_close) - 1.0
            if upside >= 0.15:
                score += 0.4
                signals.append(f"华尔街一致目标价空间 +{upside:.0%}")
            elif upside <= -0.10:
                score -= 0.5
                risks.append(f"现价高于华尔街一致目标价 {abs(upside):.0%}")

        reasoning = (
            f"基于5维基本面(市值 ${(m.market_cap_usd or 0)/1e9:.1f}B, Forward PE={fpe}, "
            f"毛利={m.gross_margins}, FCF率={fcf_y}, 营收增={rev_g})评估质量、成长匹配与偿债安全。"
        )

    final = _clamp_score(score)
    return AgentVerdict(
        agent_name="value_fundamental",
        score=final,
        stance=_stance_from_score(final),
        confidence=70,
        reasoning=reasoning,
        key_signals=signals or ["估值/结构处于中性区间"],
        key_risks=risks or ["需持续跟踪盈利指引与宏观利率变化"],
        veto=False,
        fallback_used=True,
    )


def _fallback_event_catalyst(state: TickerAnalysisState) -> AgentVerdict:
    pos = sum(1 for n in state.news if n.sentiment_hint == "positive")
    neg = sum(1 for n in state.news if n.sentiment_hint == "negative")
    score = (pos - neg) * 1.15
    signals: list[str] = []
    risks: list[str] = []

    if pos > 0:
        signals.append(f"近期捕捉到 {pos} 条正面催化/资金流入新闻")
    if neg > 0:
        risks.append(f"近期存在 {neg} 条负面舆情/下调风险")

    if state.metadata.asset_type == "stock" and state.metadata.days_to_earnings is not None:
        dte = state.metadata.days_to_earnings
        if dte <= state.config.earnings_blackout_days:
            score -= 2.2
            risks.append(f"距离财报仅 {dte} 天，处于财报静默风险窗口")
        else:
            signals.append(f"距下次财报 {dte} 天，短期无财报跳空干扰")
    elif state.metadata.asset_type == "etf":
        signals.append("ETF 标的自动豁免个股财报静默期")

    final = _clamp_score(score)
    return AgentVerdict(
        agent_name="event_catalyst",
        score=final,
        stance=_stance_from_score(final),
        confidence=66,
        reasoning=f"基于近14日 {len(state.news)} 条事件新闻与财报日历进行确定性催化评估。",
        key_signals=signals or ["事件面平稳，无明显利空"],
        key_risks=risks or ["关注宏观数据与行业突发消息"],
        veto=False,
        fallback_used=True,
    )


def _fallback_risk_contrarian(state: TickerAnalysisState) -> AgentVerdict:
    t = state.technical
    m = state.metadata
    primary = state.pattern.horizon_stats.get(state.pattern.primary_horizon)
    score = 1.2
    signals: list[str] = []
    risks: list[str] = []
    veto = False

    if m.asset_type == "stock" and m.days_to_earnings is not None:
        if m.days_to_earnings <= state.config.earnings_blackout_days:
            score -= 4.8
            veto = True
            risks.append(f"硬风控否决：个股距财报仅 {m.days_to_earnings} 天（<= {state.config.earnings_blackout_days} 天禁开新仓）")

    if t.atr_pct > 0.055:
        score -= 1.8
        risks.append(f"日均真实波幅 ATR%={t.atr_pct:.1%} 偏高，需防日内剧烈洗盘")
    else:
        signals.append(f"波动率可控 (ATR%={t.atr_pct:.1%})")

    if t.dist_to_ma20_pct > 0.12:
        score -= 1.5
        risks.append(f"偏离 20 日均线 +{t.dist_to_ma20_pct:.1%}，追高风险显著")
    else:
        signals.append(f"乖离率健康 (距 MA20 {t.dist_to_ma20_pct:+.1%})")

    if primary and primary.avg_max_drawdown < -0.075:
        score -= 1.6
        risks.append(f"历史相似形态平均最大回撤 {primary.avg_max_drawdown:.1%} 偏深")

    risks.extend(_collect_track_caution_risks(state))

    final = _clamp_score(score)
    if final <= state.config.risk_veto_threshold:
        veto = True
    return AgentVerdict(
        agent_name="risk_contrarian",
        score=final,
        stance=_stance_from_score(final),
        confidence=80,
        reasoning="首席风控与逆向视角：重点核查财报跳空窗口、ATR 波动率、乖离拥挤度与历史回撤尾部风险。",
        key_signals=signals or ["暂无极端尾部风控告警"],
        key_risks=risks or ["严格执行初始 Stop-Market 止损与分批止盈"],
        veto=veto,
        fallback_used=True,
    )


FALLBACK_HANDLERS: dict[AgentRole, Callable[[TickerAnalysisState], AgentVerdict]] = {
    "trend_momentum": _fallback_trend_momentum,
    "value_fundamental": _fallback_value_fundamental,
    "event_catalyst": _fallback_event_catalyst,
    "risk_contrarian": _fallback_risk_contrarian,
}


# ---------------------------------------------------------------------------
# Isolated Prompt Builders (Strict Role Separation - No Cross-Contamination)
# ---------------------------------------------------------------------------


def _build_agent_prompt(role: AgentRole, state: TickerAnalysisState) -> tuple[str, str]:
    schema_hint = (
        'Strictly return ONLY a valid JSON object matching this schema:\n'
        '{"agent_name": "' + role + '", "score": <float -5.0 to 5.0>, '
        '"stance": "bullish"|"neutral"|"bearish", "confidence": <int 0-100>, '
        '"reasoning": "<concise rationale in Chinese>", '
        '"key_signals": ["..."], "key_risks": ["..."], "veto": <bool>}'
    )
    if role == "trend_momentum":
        sys_p = (
            "You are an independent Trend & Momentum Quantitative Analyst. "
            "Evaluate ONLY technical structure, relative strength, and historical similar K-line statistics. "
            "Never invent numbers not present in the input."
        )
        payload = {
            "symbol": state.symbol,
            "technical": state.technical.model_dump(),
            "pattern_stats": {k: v.model_dump() for k, v in state.pattern.horizon_stats.items()},
        }
    elif role == "value_fundamental":
        if state.metadata.asset_type == "etf":
            sys_p = (
                "You are an independent ETF & Macro Allocation Analyst. "
                "This instrument is an ETF (exempt from stock P/E and earnings). "
                "Evaluate AUM scale, liquidity, expense ratio, and sector positioning."
            )
        else:
            sys_p = (
                "You are an independent Value & Fundamental Equity Analyst. "
                "Evaluate profitability & FCF quality (gross/operating margins, FCF yield, ROE), "
                "revenue & earnings growth, GARP/PEG valuation match, balance sheet safety (debt/equity, current ratio), and margin of safety."
            )
        payload = {"symbol": state.symbol, "metadata": state.metadata.model_dump()}
    elif role == "event_catalyst":
        sys_p = (
            "You are an independent Event & Catalyst Analyst for US equities/ETFs.\n"
            "Evaluate ONLY the provided pre-filtered 14-day authoritative news and 30-day research forum posts, "
            "together with recent price extension (dist_to_ma20_pct, rsi14, rs_vs_benchmark_20d) and earnings timing.\n"
            "Apply this strict 4-Tier Catalyst Rubric:\n"
            "- Tier 1 (+-3.0 to +-5.0): Earnings Beat & Raise / Miss & Cut, major M&A or landmark contract, FDA approval/failure, SEC probe/accounting fraud, sudden CEO exit.\n"
            "- Tier 2 (+-1.5 to +-2.5): Multiple top-tier analyst upgrades/downgrades, flagship product launch, large buyback, major sector policy shift.\n"
            "- Tier 3 (+-0.3 to +-1.0): Routine single-outlet commentary or minor product/industry updates.\n"
            "- Tier 0 (0.0): Pure price-recap noise ('stock rose 2% today'), vague opinion without new facts -> MUST score 0.0.\n"
            "Price-in Rule: If dist_to_ma20_pct > 0.08 or rsi14 > 74, discount positive catalysts by 30-50% (sell-the-news risk).\n"
            "Cite exact headline keywords from the input in reasoning/key_signals. Never invent facts not in the input."
        )
        payload = {
            "symbol": state.symbol,
            "asset_type": state.metadata.asset_type,
            "sector": state.metadata.sector,
            "signal_track": state.signal_track,
            "open_gap_pct": round(state.open_gap_pct, 4) if state.open_gap_pct is not None else None,
            "close_pos": round(state.close_pos, 4) if state.close_pos is not None else None,
            "low_vs_ma20_pct": round(state.low_vs_ma20_pct, 4) if state.low_vs_ma20_pct is not None else None,
            "b1_caution_alerts": _collect_b1_caution_risks(state),
            "base_caution_alerts": _collect_base_caution_risks(state),
            "days_to_earnings": state.metadata.days_to_earnings,
            "earnings_blackout_days": state.config.earnings_blackout_days,
            "price_context": {
                "dist_to_ma20_pct": state.technical.dist_to_ma20_pct,
                "rsi14": state.technical.rsi14,
                "rs_vs_benchmark_20d": state.technical.rs_vs_benchmark_20d,
            },
            "pre_filtered_news_and_forum": [
                {
                    "title": n.title,
                    "source": n.publisher,
                    "published_at": n.published_at,
                    "summary": n.summary,
                    "hint": n.sentiment_hint,
                }
                for n in state.news
            ],
        }
    else:
        sys_p = (
            "You are an independent Chief Risk Officer & Contrarian Analyst.\n"
            "Evaluate quantitative tail risk (earnings blackout, ATR volatility, distance from MA20, historical drawdown) "
            "AND scan pre_filtered_news_and_forum for textual black swans (accounting fraud, SEC/DOJ investigation, delisting risk, "
            "clinical trial failure, sudden CEO/CFO resignation, major customer cancellation).\n"
            "Set veto=true ONLY for severe risk (earnings blackout or confirmed black-swan headline). Never invent facts."
        )
        payload = {
            "symbol": state.symbol,
            "asset_type": state.metadata.asset_type,
            "sector": state.metadata.sector,
            "signal_track": state.signal_track,
            "open_gap_pct": round(state.open_gap_pct, 4) if state.open_gap_pct is not None else None,
            "close_pos": round(state.close_pos, 4) if state.close_pos is not None else None,
            "low_vs_ma20_pct": round(state.low_vs_ma20_pct, 4) if state.low_vs_ma20_pct is not None else None,
            "b1_caution_alerts": _collect_b1_caution_risks(state),
            "base_caution_alerts": _collect_base_caution_risks(state),
            "days_to_earnings": state.metadata.days_to_earnings,
            "earnings_blackout_days": state.config.earnings_blackout_days,
            "atr_pct": state.technical.atr_pct,
            "dist_to_ma20_pct": state.technical.dist_to_ma20_pct,
            "rsi14": state.technical.rsi14,
            "pattern_stats": {k: v.model_dump() for k, v in state.pattern.horizon_stats.items()},
            "pre_filtered_news_and_forum": [
                {"title": n.title, "source": n.publisher, "summary": n.summary}
                for n in state.news[:8]
            ],
        }

    user_p = f"Facts (deterministic Python calculations):\n{json.dumps(payload, ensure_ascii=False)}\n\n{schema_hint}"
    return sys_p, user_p


# ---------------------------------------------------------------------------
# Concurrent Multi-School Agent Council Orchestrator
# ---------------------------------------------------------------------------


LLMCaller = Callable[[str, str], Awaitable[str]]


class AgentCouncil:
    """
    Runs 4 isolated investment-school agents concurrently (Fan-out) per ticker,
    validates strict JSON outputs via Pydantic, falls back deterministically on error/no-key,
    and aggregates using a deterministic Python formula + Risk Veto rule.
    """

    def __init__(
        self,
        llm_caller: LLMCaller | None = None,
        timeout_sec: float = 20.0,
        db: Any | None = None,
        enable_daily_cache: bool = True,
        llm_roles: set[str] | None = None,
    ) -> None:
        self.llm_caller = llm_caller
        self.timeout_sec = timeout_sec
        self.db = db
        self.enable_daily_cache = enable_daily_cache

        llm_key = os.getenv("LLM_API_KEY", "").strip()
        gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
        if llm_key:
            self.api_key = llm_key
            self.base_url = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
            self.model = os.getenv("LLM_MODEL", "gpt-4o-mini").strip()
        elif gemini_key:
            self.api_key = gemini_key
            env_url = os.getenv("LLM_BASE_URL", "").strip().rstrip("/")
            env_model = os.getenv("LLM_MODEL", "").strip()
            self.base_url = (
                os.getenv("GEMINI_BASE_URL", "").strip().rstrip("/")
                or (env_url if (env_url and "api.openai.com" not in env_url) else "https://generativelanguage.googleapis.com/v1beta/openai")
            )
            self.model = (
                os.getenv("GEMINI_MODEL", "").strip()
                or (env_model if (env_model and not env_model.startswith("gpt-")) else "gemini-3.5-flash-lite")
            )
        else:
            self.api_key = ""
            self.base_url = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
            self.model = os.getenv("LLM_MODEL", "gpt-4o-mini").strip()

        if llm_roles is not None:
            self.llm_roles = set(llm_roles)
        elif llm_caller is not None:
            self.llm_roles = {"trend_momentum", "value_fundamental", "event_catalyst", "risk_contrarian"}
        else:
            raw_roles = os.getenv("LLM_ROLES", "event_catalyst,risk_contrarian").strip()
            self.llm_roles = {r.strip() for r in raw_roles.split(",") if r.strip()}

    def _daily_cache_key(self, state: TickerAnalysisState) -> str:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        w = state.config.weights
        llm_tag = f"llm:{'+'.join(sorted(self.llm_roles))}" if self._has_live_llm() else "fallback"
        cfg_fp = (
            f"{w.trend_momentum:.2f}_{w.value_fundamental:.2f}_{w.event_catalyst:.2f}_{w.risk_contrarian:.2f}_"
            f"{state.config.min_composite_score:.2f}_{state.config.risk_veto_threshold:.2f}_"
            f"{state.config.earnings_blackout_days}_{state.metadata.days_to_earnings}_{llm_tag}"
        )
        return f"{today}:{state.symbol.upper()}:{cfg_fp}"

    def _has_live_llm(self) -> bool:
        return self.llm_caller is not None or bool(self.api_key)

    async def _call_openai_compat(self, system_prompt: str, user_prompt: str) -> str:
        if self.llm_caller is not None:
            return await self.llm_caller(system_prompt, user_prompt)
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        body = {
            "model": self.model,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            resp = await client.post(f"{self.base_url}/chat/completions", headers=headers, json=body)
            resp.raise_for_status()
            data = resp.json()
            return str(data["choices"][0]["message"]["content"])

    @staticmethod
    def _parse_json_response(raw: str) -> dict[str, Any]:
        txt = (raw or "").strip()
        if txt.startswith("```"):
            lines = txt.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip().startswith("```"):
                lines = lines[:-1]
            txt = "\n".join(lines).strip()
        return json.loads(txt)

    async def _run_single_agent(self, role: AgentRole, state: TickerAnalysisState) -> AgentVerdict:
        if role not in self.llm_roles or not self._has_live_llm():
            return FALLBACK_HANDLERS[role](state)

        # Token saver: if there are no pre-filtered news/forum items and no imminent earnings, skip live API call
        if (
            self.llm_caller is None
            and role == "event_catalyst"
            and len(state.news) == 0
            and (
                state.metadata.days_to_earnings is None
                or state.metadata.days_to_earnings > state.config.earnings_blackout_days
            )
        ):
            return FALLBACK_HANDLERS[role](state)

        sys_p, user_p = _build_agent_prompt(role, state)
        for _attempt in range(2):
            try:
                raw = await asyncio.wait_for(
                    self._call_openai_compat(sys_p, user_p),
                    timeout=self.timeout_sec,
                )
                parsed = self._parse_json_response(raw)
                parsed["agent_name"] = role
                parsed["score"] = _clamp_score(parsed.get("score", 0.0))
                if role != "risk_contrarian":
                    parsed["veto"] = False
                parsed["fallback_used"] = False
                verdict = AgentVerdict.model_validate(parsed)

                # Hard Python safety floor for risk_contrarian: LLM can only tighten or add black-swan veto, never weaken
                if role == "risk_contrarian":
                    py_floor = _fallback_risk_contrarian(state)
                    verdict.score = min(verdict.score, py_floor.score)
                    verdict.stance = _stance_from_score(verdict.score)
                    track_alerts = _collect_track_caution_risks(state)
                    if track_alerts:
                        verdict.key_risks = list(dict.fromkeys([*track_alerts, *verdict.key_risks]))
                    if py_floor.veto and not verdict.veto:
                        verdict.veto = True
                        verdict.key_risks = list(dict.fromkeys([*py_floor.key_risks, *verdict.key_risks]))
                return verdict
            except Exception:
                continue

        return FALLBACK_HANDLERS[role](state)

    async def evaluate_ticker(
        self,
        state: TickerAnalysisState,
        force_refresh: bool = False,
    ) -> CouncilDecision:
        cache_key = self._daily_cache_key(state)
        if self.db is not None and self.enable_daily_cache and not force_refresh:
            cache_store = self.db.load_kv("agent_daily_cache") or {}
            cached_raw = cache_store.get(cache_key)
            if isinstance(cached_raw, dict):
                try:
                    return CouncilDecision.model_validate(cached_raw)
                except Exception:
                    pass

        roles: list[AgentRole] = [
            "trend_momentum",
            "value_fundamental",
            "event_catalyst",
            "risk_contrarian",
        ]
        # Fan-out: run all 4 independent agents concurrently without shared mutable conversation
        verdicts = list(
            await asyncio.gather(*(self._run_single_agent(role, state) for role in roles))
        )
        decision = self.aggregate_decision(state, verdicts)

        if self.db is not None and self.enable_daily_cache:
            today_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d") + ":"
            cache_store = self.db.load_kv("agent_daily_cache") or {}
            # Prune stale prior-day entries to keep SQLite KV compact
            pruned = {k: v for k, v in cache_store.items() if isinstance(k, str) and k.startswith(today_prefix)}
            pruned[cache_key] = decision.model_dump()
            self.db.save_kv("agent_daily_cache", pruned)

        return decision

    @staticmethod
    def aggregate_decision(
        state: TickerAnalysisState,
        verdicts: list[AgentVerdict],
    ) -> CouncilDecision:
        """Deterministic Python aggregator + Risk Manager Veto check."""
        cfg = state.config
        w = cfg.weights
        weight_map = {
            "trend_momentum": w.trend_momentum,
            "value_fundamental": w.value_fundamental,
            "event_catalyst": w.event_catalyst,
            "risk_contrarian": w.risk_contrarian,
        }

        composite = sum(weight_map[v.agent_name] * v.score for v in verdicts)
        composite = round(composite, 3)
        bullish_count = sum(1 for v in verdicts if v.stance == "bullish")
        bearish_count = sum(1 for v in verdicts if v.stance == "bearish")

        risk_v = next((v for v in verdicts if v.agent_name == "risk_contrarian"), None)
        veto_reason: str | None = None
        if risk_v and (risk_v.veto or risk_v.score <= cfg.risk_veto_threshold):
            veto_reason = "; ".join(risk_v.key_risks) or f"风控 Agent 触发一票否决 (score={risk_v.score})"

        # Hard deterministic earnings blackout check (stocks only, ETFs exempt)
        if (
            state.metadata.asset_type == "stock"
            and state.metadata.days_to_earnings is not None
            and state.metadata.days_to_earnings <= cfg.earnings_blackout_days
        ):
            veto_reason = (
                veto_reason
                or f"个股距财报仅 {state.metadata.days_to_earnings} 天（<= {cfg.earnings_blackout_days} 天静默期）"
            )

        if veto_reason:
            approved = False
            consensus = "vetoed"
        elif composite >= cfg.min_composite_score and bullish_count >= cfg.min_bullish_agents:
            approved = True
            consensus = "strong_buy" if composite >= 2.8 and bullish_count >= 3 else "buy"
        elif composite >= 0.0:
            approved = False
            consensus = "hold"
        else:
            approved = False
            consensus = "avoid"

        return CouncilDecision(
            symbol=state.symbol,
            asset_type=state.metadata.asset_type,
            as_of=state.technical.as_of,
            verdicts=verdicts,
            composite_score=composite,
            bullish_count=bullish_count,
            bearish_count=bearish_count,
            consensus_label=consensus,
            approved=approved,
            veto_reason=veto_reason,
            news_events=state.news,
        )
