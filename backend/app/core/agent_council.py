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
        fpe = m.forward_pe or m.pe_ratio
        if fpe is not None:
            if 0 < fpe <= 22:
                score += 1.6
                signals.append(f"前瞻市盈率 {fpe:.1f}x 估值具备安全边际")
            elif fpe <= 35:
                score += 0.6
                signals.append(f"前瞻市盈率 {fpe:.1f}x 处于合理成长区间")
            elif fpe > 55:
                score -= 1.4
                risks.append(f"估值偏高 (Forward PE {fpe:.1f}x)，回撤弹性大")
        if m.revenue_growth is not None:
            if m.revenue_growth >= 0.15:
                score += 1.3
                signals.append(f"营收增速 +{m.revenue_growth:.1%} 表现强劲")
            elif m.revenue_growth < 0.0:
                score -= 1.3
                risks.append(f"营收负增长 ({m.revenue_growth:.1%})")
        if m.roe is not None and m.roe >= 0.20:
            score += 0.8
            signals.append(f"高盈利质量 ROE {m.roe:.0%}")
        reasoning = f"基于确定性基本面快照(市值 ${(m.market_cap_usd or 0)/1e9:.1f}B, Forward PE={fpe})评估估值与成长匹配度。"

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
                "Evaluate valuation multiples, revenue growth, ROE, and margin of safety."
            )
        payload = {"symbol": state.symbol, "metadata": state.metadata.model_dump()}
    elif role == "event_catalyst":
        sys_p = (
            "You are an independent Event & Catalyst Analyst. "
            "Evaluate recent news flow, sentiment shifts, and earnings timing risks."
        )
        payload = {
            "symbol": state.symbol,
            "asset_type": state.metadata.asset_type,
            "days_to_earnings": state.metadata.days_to_earnings,
            "news": [n.model_dump() for n in state.news],
        }
    else:
        sys_p = (
            "You are an independent Chief Risk Officer & Contrarian Analyst. "
            "Actively look for reasons a long swing trade could fail: earnings blackout, high ATR volatility, "
            "extended distance from MA20, or deep historical drawdown. Set veto=true ONLY for severe risk."
        )
        payload = {
            "symbol": state.symbol,
            "asset_type": state.metadata.asset_type,
            "days_to_earnings": state.metadata.days_to_earnings,
            "earnings_blackout_days": state.config.earnings_blackout_days,
            "atr_pct": state.technical.atr_pct,
            "dist_to_ma20_pct": state.technical.dist_to_ma20_pct,
            "rsi14": state.technical.rsi14,
            "pattern_stats": {k: v.model_dump() for k, v in state.pattern.horizon_stats.items()},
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
    ) -> None:
        self.llm_caller = llm_caller
        self.timeout_sec = timeout_sec
        self.db = db
        self.enable_daily_cache = enable_daily_cache
        self.api_key = os.getenv("LLM_API_KEY", "").strip()
        self.base_url = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        self.model = os.getenv("LLM_MODEL", "gpt-4o-mini").strip()

    @staticmethod
    def _daily_cache_key(state: TickerAnalysisState) -> str:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        w = state.config.weights
        cfg_fp = (
            f"{w.trend_momentum:.2f}_{w.value_fundamental:.2f}_{w.event_catalyst:.2f}_{w.risk_contrarian:.2f}_"
            f"{state.config.min_composite_score:.2f}_{state.config.risk_veto_threshold:.2f}_"
            f"{state.config.earnings_blackout_days}_{state.metadata.days_to_earnings}"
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

    async def _run_single_agent(self, role: AgentRole, state: TickerAnalysisState) -> AgentVerdict:
        if not self._has_live_llm():
            return FALLBACK_HANDLERS[role](state)

        sys_p, user_p = _build_agent_prompt(role, state)
        for _attempt in range(2):
            try:
                raw = await asyncio.wait_for(
                    self._call_openai_compat(sys_p, user_p),
                    timeout=self.timeout_sec,
                )
                parsed = json.loads(raw)
                parsed["agent_name"] = role
                if role != "risk_contrarian":
                    parsed["veto"] = False
                parsed["fallback_used"] = False
                return AgentVerdict.model_validate(parsed)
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
