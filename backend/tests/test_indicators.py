from app.core.data_loader import evaluate_liquidity_filter, generate_synthetic_daily_ohlcv
from app.core.indicators import build_technical_snapshot
from app.schemas.models import AssetMetadata, IndicatorFiltersConfig, LiquidityFiltersConfig


def test_stock_under_5b_market_cap_is_rejected():
    filters = LiquidityFiltersConfig(
        min_market_cap_usd=5_000_000_000,
        min_avg_dollar_volume_usd=50_000_000,
        min_avg_daily_volume=1_000_000,
        min_price_usd=10.0,
    )
    small_cap = AssetMetadata(
        symbol="SMLL",
        asset_type="stock",
        market_cap_usd=3_200_000_000,
        avg_dollar_volume_20d=80_000_000,
        avg_daily_volume_20d=2_000_000,
        last_close=40.0,
    )
    res = evaluate_liquidity_filter(small_cap, filters)
    assert not res.passed
    assert any("市值" in r for r in res.reasons)


def test_liquid_etf_is_exempt_from_market_cap_but_checked_for_liquidity():
    filters = LiquidityFiltersConfig(
        min_market_cap_usd=5_000_000_000,
        min_avg_dollar_volume_usd=50_000_000,
        min_avg_daily_volume=1_000_000,
        min_price_usd=10.0,
        include_etfs=True,
    )
    spy = AssetMetadata(
        symbol="SPY",
        asset_type="etf",
        market_cap_usd=None,
        aum_usd=590_000_000_000,
        avg_dollar_volume_20d=30_000_000_000,
        avg_daily_volume_20d=50_000_000,
        last_close=595.0,
    )
    assert evaluate_liquidity_filter(spy, filters).passed

    illiquid_etf = AssetMetadata(
        symbol="TINY",
        asset_type="etf",
        market_cap_usd=None,
        avg_dollar_volume_20d=5_000_000,
        avg_daily_volume_20d=200_000,
        last_close=25.0,
    )
    res = evaluate_liquidity_filter(illiquid_etf, filters)
    assert not res.passed
    assert len(res.reasons) >= 2


def test_deterministic_technical_snapshot_computation():
    df = generate_synthetic_daily_ohlcv("AAPL", bars=300)
    bench = generate_synthetic_daily_ohlcv("SPY", bars=300)
    snap = build_technical_snapshot(
        "AAPL",
        df,
        filters=IndicatorFiltersConfig(),
        benchmark_df=bench,
    )
    assert snap.symbol == "AAPL"
    assert snap.close > 0
    assert snap.atr14 > 0
    assert 0.0 <= snap.rsi14 <= 100.0
    assert snap.ma20 > 0 and snap.ma60 > 0
