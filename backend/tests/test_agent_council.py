import json
import pytest

from app.core.agent_council import AgentCouncil, TickerAnalysisState
from app.core.data_loader import generate_synthetic_daily_ohlcv
from app.core.indicators import build_technical_snapshot
from app.core.pattern_matcher import find_similar_patterns
from app.schemas.models import (
    AgentCouncilConfig,
    AssetMetadata,
    IndicatorFiltersConfig,
    NewsEvent,
    PatternMatchingConfig,
)


def _make_state(asset_type: str = "stock", days_to_earnings: int | None = 20) -> TickerAnalysisState:
    df = generate_synthetic_daily_ohlcv("NVDA", bars=400)
    snap = build_technical_snapshot("NVDA", df, IndicatorFiltersConfig())
    pm = find_similar_patterns("NVDA", df, PatternMatchingConfig(use_dtw_rerank=False))
    meta = AssetMetadata(
        symbol="SPY" if asset_type == "etf" else "NVDA",
        asset_type=asset_type,  # type: ignore[arg-type]
        market_cap_usd=None if asset_type == "etf" else 3_000_000_000_000,
        aum_usd=500_000_000_000 if asset_type == "etf" else None,
        expense_ratio=0.0009 if asset_type == "etf" else None,
        forward_pe=None if asset_type == "etf" else 28.0,
        revenue_growth=None if asset_type == "etf" else 0.35,
        roe=None if asset_type == "etf" else 0.60,
        days_to_earnings=None if asset_type == "etf" else days_to_earnings,
        avg_dollar_volume_20d=5_000_000_000,
        avg_daily_volume_20d=40_000_000,
        last_close=snap.close,
    )
    news = [
        NewsEvent(title="Strong demand beats estimates", sentiment_hint="positive"),
    ]
    return TickerAnalysisState(
        symbol=meta.symbol,
        metadata=meta,
        technical=snap,
        pattern=pm,
        news=news,
        config=AgentCouncilConfig(),
    )


@pytest.mark.asyncio
async def test_four_concurrent_agents_and_fallback_on_bad_json():
    calls = 0

    async def flaky_llm(sys_p: str, user_p: str) -> str:
        nonlocal calls
        calls += 1
        if "Event & Catalyst" in sys_p:
            return "NOT_VALID_JSON!!!"
        return json.dumps(
            {
                "agent_name": "trend_momentum",
                "score": 3.0,
                "stance": "bullish",
                "confidence": 82,
                "reasoning": "Strong aligned setup",
                "key_signals": ["Trend up"],
                "key_risks": ["Normal volatility"],
                "veto": False,
            }
        )

    council = AgentCouncil(llm_caller=flaky_llm)
    decision = await council.evaluate_ticker(_make_state("stock", days_to_earnings=20))
    assert len(decision.verdicts) == 4
    roles = {v.agent_name for v in decision.verdicts}
    assert roles == {"trend_momentum", "value_fundamental", "event_catalyst", "risk_contrarian"}

    ev = next(v for v in decision.verdicts if v.agent_name == "event_catalyst")
    assert ev.fallback_used is True  # Gracefully fell back instead of crashing
    assert decision.approved is True
    assert decision.composite_score >= 1.5


@pytest.mark.asyncio
async def test_risk_agent_veto_and_earnings_blackout_override():
    council = AgentCouncil()  # Deterministic fallback mode
    dec = await council.evaluate_ticker(_make_state("stock", days_to_earnings=2))
    assert dec.approved is False
    assert dec.consensus_label == "vetoed"
    assert dec.veto_reason is not None


@pytest.mark.asyncio
async def test_etf_value_agent_uses_etf_perspective():
    council = AgentCouncil()
    dec = await council.evaluate_ticker(_make_state("etf", days_to_earnings=None))
    val_v = next(v for v in dec.verdicts if v.agent_name == "value_fundamental")
    assert "ETF" in val_v.reasoning
    assert dec.veto_reason is None


@pytest.mark.asyncio
async def test_agent_council_same_day_cache_idempotency(tmp_path):
    from app.storage.database import StorageDB

    db = StorageDB(db_path=tmp_path / "agent_cache.db")
    call_count = 0

    async def counting_llm(sys_p: str, user_p: str) -> str:
        nonlocal call_count
        call_count += 1
        return json.dumps(
            {
                "agent_name": "trend_momentum",
                "score": 2.5,
                "stance": "bullish",
                "confidence": 80,
                "reasoning": "Cached test verdict",
                "key_signals": ["Aligned"],
                "key_risks": ["Low"],
                "veto": False,
            }
        )

    council = AgentCouncil(llm_caller=counting_llm, db=db, enable_daily_cache=True)
    state = _make_state("stock", days_to_earnings=20)

    dec1 = await council.evaluate_ticker(state)
    assert call_count == 4

    # Second call on the same day should hit SQLite cache with zero LLM calls
    dec2 = await council.evaluate_ticker(state)
    assert call_count == 4
    assert dec2.composite_score == dec1.composite_score
    assert dec2.consensus_label == dec1.consensus_label

    # force_refresh=True bypasses cache
    await council.evaluate_ticker(state, force_refresh=True)
    assert call_count == 8


@pytest.mark.asyncio
async def test_deep_five_dimension_value_fundamental_garp_and_balance_sheet():
    from app.schemas.models import AgentWeightsConfig

    w = AgentWeightsConfig()
    assert w.value_fundamental == 0.35
    assert w.risk_contrarian == 0.30
    assert w.event_catalyst == 0.20
    assert w.trend_momentum == 0.15

    df = generate_synthetic_daily_ohlcv("NVDA", bars=400)
    snap = build_technical_snapshot("NVDA", df, IndicatorFiltersConfig())
    pm = find_similar_patterns("NVDA", df, PatternMatchingConfig(use_dtw_rerank=False))
    council = AgentCouncil()

    # 1. High-growth GARP leader (Forward PE 58 should NOT be penalized when rev/earnings growth >= 35%)
    garp_meta = AssetMetadata(
        symbol="APP",
        asset_type="stock",
        sector="Technology",
        market_cap_usd=100_000_000_000,
        pe_ratio=72.0,
        forward_pe=58.0,
        revenue_growth=0.40,
        earnings_growth=0.45,
        roe=0.35,
        gross_margins=0.72,
        operating_margins=0.34,
        fcf_yield=0.035,
        debt_to_equity=50.0,
        current_ratio=2.1,
        target_mean_price=snap.close * 1.20,
        avg_dollar_volume_20d=2_000_000_000,
        avg_daily_volume_20d=10_000_000,
        last_close=snap.close,
    )
    dec_garp = await council.evaluate_ticker(
        TickerAnalysisState("APP", garp_meta, snap, pm, [], AgentCouncilConfig())
    )
    val_garp = next(v for v in dec_garp.verdicts if v.agent_name == "value_fundamental")
    assert val_garp.score >= 2.5

    # 2. Low-growth negative-FCF leveraged bubble -> strongly negative
    bubble_meta = AssetMetadata(
        symbol="TRAP",
        asset_type="stock",
        sector="Consumer Cyclical",
        market_cap_usd=10_000_000_000,
        forward_pe=50.0,
        revenue_growth=-0.05,
        earnings_growth=-0.15,
        roe=-0.05,
        gross_margins=0.18,
        operating_margins=-0.02,
        fcf_yield=-0.03,
        debt_to_equity=280.0,
        current_ratio=0.8,
        avg_dollar_volume_20d=200_000_000,
        avg_daily_volume_20d=5_000_000,
        last_close=snap.close,
    )
    dec_bubble = await council.evaluate_ticker(
        TickerAnalysisState("TRAP", bubble_meta, snap, pm, [], AgentCouncilConfig())
    )
    val_bubble = next(v for v in dec_bubble.verdicts if v.agent_name == "value_fundamental")
    assert val_bubble.score <= -2.5


@pytest.mark.asyncio
async def test_hybrid_gemini_role_routing_and_risk_hard_floor():
    called_prompts: list[str] = []

    async def hybrid_llm(sys_p: str, user_p: str) -> str:
        called_prompts.append(sys_p)
        if "Event & Catalyst" in sys_p:
            return '```json\n{"agent_name":"event_catalyst","score":3.2,"stance":"bullish","confidence":88,"reasoning":"一级强催化：上调全年指引","key_signals":["上调指引"],"key_risks":["关注估值"],"veto":false}\n```'
        return json.dumps(
            {
                "agent_name": "risk_contrarian",
                "score": 2.0,
                "stance": "bullish",
                "confidence": 80,
                "reasoning": "暂无文字黑天鹅",
                "key_signals": ["无SEC调查"],
                "key_risks": [],
                "veto": False,
            }
        )

    council = AgentCouncil(
        llm_caller=hybrid_llm,
        llm_roles={"event_catalyst", "risk_contrarian"},
    )
    # Stock in earnings blackout (2 days): LLM returns optimistic score +2.0 & veto=False,
    # but deterministic Python hard floor MUST enforce veto=True and negative score.
    dec = await council.evaluate_ticker(_make_state("stock", days_to_earnings=2))
    assert len(called_prompts) == 2
    by_role = {v.agent_name: v for v in dec.verdicts}
    assert by_role["trend_momentum"].fallback_used is True
    assert by_role["value_fundamental"].fallback_used is True
    assert by_role["event_catalyst"].fallback_used is False
    assert by_role["event_catalyst"].score == 3.2
    assert by_role["risk_contrarian"].fallback_used is False
    assert by_role["risk_contrarian"].veto is True
    assert by_role["risk_contrarian"].score < 0
    assert dec.approved is False
    assert dec.consensus_label == "vetoed"


@pytest.mark.asyncio
async def test_b1_sector_and_gap_caution_alerts():
    council = AgentCouncil()

    # 1. B1 + weak B1 sector (Financials) -> sector caution alert without hard veto
    s_fin = _make_state("stock", days_to_earnings=25)
    s_fin.metadata.sector = "Financials"
    s_fin.signal_track = "B1"
    s_fin.open_gap_pct = 0.008
    dec_fin = await council.evaluate_ticker(s_fin)
    rc_fin = next(v for v in dec_fin.verdicts if v.agent_name == "risk_contrarian")
    assert rc_fin.veto is False
    assert any("B1行业警惕" in r and "Financials" in r for r in rc_fin.key_risks)
    assert not any("B1跳空警惕" in r for r in rc_fin.key_risks)

    # 2. B1 + >1.5% opening gap -> gap caution alert
    s_gap = _make_state("stock", days_to_earnings=25)
    s_gap.metadata.sector = "Information Technology"
    s_gap.signal_track = "B1"
    s_gap.open_gap_pct = 0.021
    dec_gap = await council.evaluate_ticker(s_gap)
    rc_gap = next(v for v in dec_gap.verdicts if v.agent_name == "risk_contrarian")
    assert rc_gap.veto is False
    assert any("B1跳空警惕" in r for r in rc_gap.key_risks)
    assert not any("B1行业警惕" in r for r in rc_gap.key_risks)

    # 3. Non-B1 ("Base") or healthy IT + <=1.5% gap -> neither B1 alert
    s_base = _make_state("stock", days_to_earnings=25)
    s_base.metadata.sector = "Financials"
    s_base.signal_track = "Base"
    s_base.open_gap_pct = 0.025
    dec_base = await council.evaluate_ticker(s_base)
    rc_base = next(v for v in dec_base.verdicts if v.agent_name == "risk_contrarian")
    assert not any("B1行业警惕" in r or "B1跳空警惕" in r for r in rc_base.key_risks)


@pytest.mark.asyncio
async def test_base_pullback_caution_alerts():
    council = AgentCouncil()

    # 1. Base with deep MA20 breach, weak close_pos, and >1.5% gap -> 3 non-veto Base alerts
    s_warn = _make_state("stock", days_to_earnings=25)
    s_warn.signal_track = "Base"
    s_warn.low_vs_ma20_pct = -0.032
    s_warn.close_pos = 0.45
    s_warn.open_gap_pct = 0.022
    dec_warn = await council.evaluate_ticker(s_warn)
    rc_warn = next(v for v in dec_warn.verdicts if v.agent_name == "risk_contrarian")
    assert rc_warn.veto is False
    assert any("Base深破警惕" in r for r in rc_warn.key_risks)
    assert any("Base收弱警惕" in r for r in rc_warn.key_risks)
    assert any("Base跳空警惕" in r for r in rc_warn.key_risks)
    assert not any("B1" in r for r in rc_warn.key_risks)

    # 2. Base with healthy pullback metrics -> none of the 3 Base alerts
    s_ok = _make_state("stock", days_to_earnings=25)
    s_ok.signal_track = "Base"
    s_ok.low_vs_ma20_pct = -0.005
    s_ok.close_pos = 0.75
    s_ok.open_gap_pct = 0.005
    dec_ok = await council.evaluate_ticker(s_ok)
    rc_ok = next(v for v in dec_ok.verdicts if v.agent_name == "risk_contrarian")
    assert rc_ok.veto is False
    assert not any("Base深破警惕" in r or "Base收弱警惕" in r or "Base跳空警惕" in r for r in rc_ok.key_risks)

    # 3. B1 with same metrics -> none of the Base alerts
    s_b1 = _make_state("stock", days_to_earnings=25)
    s_b1.signal_track = "B1"
    s_b1.low_vs_ma20_pct = -0.032
    s_b1.close_pos = 0.45
    s_b1.open_gap_pct = 0.005
    dec_b1 = await council.evaluate_ticker(s_b1)
    rc_b1 = next(v for v in dec_b1.verdicts if v.agent_name == "risk_contrarian")
    assert not any("Base深破警惕" in r or "Base收弱警惕" in r or "Base跳空警惕" in r for r in rc_b1.key_risks)



