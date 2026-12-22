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

