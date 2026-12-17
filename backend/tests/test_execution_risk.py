import pytest

from app.core.alpaca_broker import BrokerError, TradingBroker
from app.core.data_loader import generate_synthetic_daily_ohlcv, generate_synthetic_intraday_ohlcv
from app.core.intraday_timing import (
    calculate_position_size,
    compute_hybrid_initial_stop,
    evaluate_position_lifecycle,
)
from app.schemas.models import (
    AssetMetadata,
    IntradayTimingConfig,
    PositionState,
    RiskExecutionConfig,
)
from app.storage.database import StorageDB


def test_hybrid_initial_stop_is_strictly_clamped_within_atr_bounds():
    daily = generate_synthetic_daily_ohlcv("AAPL", bars=250)
    intraday = generate_synthetic_intraday_ohlcv("AAPL", daily, timeframe="15m")
    timing = IntradayTimingConfig(min_stop_atr_mult=1.0, max_stop_atr_mult=2.5)
    entry = 200.0
    atr = 4.0

    # Force a super tight swing low -> must clamp to >= 1.0 * ATR
    intraday["low"] = 199.5
    stop_tight = compute_hybrid_initial_stop(entry, atr, intraday, timing)
    assert abs((entry - stop_tight) - 4.0) < 0.05

    # Force a super wide swing low -> must clamp to <= 2.5 * ATR
    intraday["low"] = 160.0
    stop_wide = compute_hybrid_initial_stop(entry, atr, intraday, timing)
    assert abs((entry - stop_wide) - 10.0) < 0.05


def test_three_stage_lifecycle_breakeven_scaleout_and_earnings_exit():
    timing = IntradayTimingConfig()
    stock_meta = AssetMetadata(symbol="NVDA", asset_type="stock", days_to_earnings=15)
    pos = PositionState(
        symbol="NVDA",
        asset_type="stock",
        qty=100,
        base_qty=100,
        avg_entry_price=100.0,
        current_price=100.0,
        initial_stop_price=95.0,
        current_stop_price=95.0,
        one_r=5.0,
        unrealized_pnl=0.0,
        unrealized_r=0.0,
        stage="initial",
        highest_price_since_entry=100.0,
        entry_date="2026-11-01",
        hold_days=3,
    )

    # Stage 1: +1.0R ($105) -> moves stop to breakeven ($100)
    r1 = evaluate_position_lifecycle(pos, current_price=105.0, daily_atr=3.0, metadata=stock_meta, timing_cfg=timing)
    assert r1["position"].stage == "breakeven"
    assert r1["position"].current_stop_price == 100.0

    # Stage 2: +2.0R ($110) -> scale out 50% + Chandelier 2.5*ATR trailing stop
    r2 = evaluate_position_lifecycle(
        r1["position"], current_price=110.0, daily_atr=3.0, metadata=stock_meta, timing_cfg=timing
    )
    assert r2["position"].stage == "scaled_trailing"
    assert any(a["action"] == "scale_out" and a["qty"] == 50 for a in r2["actions"])
    assert r2["position"].current_stop_price >= 102.5  # 110 - 2.5*3 = 102.5

    # Dead-money 10d time stop (< +0.5R)
    dead_pos = pos.model_copy(update={"hold_days": 10})
    r_dead = evaluate_position_lifecycle(
        dead_pos, current_price=101.0, daily_atr=3.0, metadata=stock_meta, timing_cfg=timing
    )
    assert any(a["action"] == "close_all" and "时间止损" in a["reason"] for a in r_dead["actions"])

    # Pre-earnings exit for stock (< +2R) vs exemption for ETF
    earn_stock = AssetMetadata(symbol="NVDA", asset_type="stock", days_to_earnings=1)
    r_earn = evaluate_position_lifecycle(
        pos, current_price=104.0, daily_atr=3.0, metadata=earn_stock, timing_cfg=timing
    )
    assert any(a["action"] == "close_all" and "财报" in a["reason"] for a in r_earn["actions"])

    etf_meta = AssetMetadata(symbol="SPY", asset_type="etf", days_to_earnings=None)
    r_etf = evaluate_position_lifecycle(
        pos, current_price=104.0, daily_atr=3.0, metadata=etf_meta, timing_cfg=timing
    )
    assert not any(a["action"] == "close_all" for a in r_etf["actions"])


def test_tiered_circuit_breaker_and_duplicate_order_protection(tmp_path):
    db = StorageDB(db_path=tmp_path / "test.db")
    broker = TradingBroker(db=db, initial_cash=100_000.0)
    risk_cfg = RiskExecutionConfig()

    # Valid entry + duplicate prevention
    shares, _, _ = calculate_position_size(100_000.0, 100.0, 95.0, risk_cfg)
    assert shares == 150  # capped by 15% ($15,000 / $100 = 150) < risk cap (200)

    order, pos = broker.submit_entry_order("AAPL", "stock", 100, 100.0, 95.0, risk_cfg)
    assert order.status == "filled_paper"
    with pytest.raises(BrokerError, match="重复"):
        broker.submit_entry_order("AAPL", "stock", 50, 100.0, 95.0, risk_cfg)

    # Level 1 daily loss (-3.5%) freezes new entries
    broker.update_account_metrics(daily_pnl_pct_override=-0.035)
    assert broker.get_risk_status(risk_cfg).circuit_breaker_level == "level1_daily_freeze"
    with pytest.raises(BrokerError, match="熔断"):
        broker.submit_entry_order("MSFT", "stock", 50, 200.0, 190.0, risk_cfg)

    # Level 2 portfolio drawdown (-11%) tightens open stops to 1.5x ATR
    broker.update_account_metrics(daily_pnl_pct_override=0.0, equity_override=89_000.0)
    assert broker.get_risk_status(risk_cfg).circuit_breaker_level == "level2_drawdown_tighten"
    tight_orders = broker.enforce_level2_stop_tightening(risk_cfg, atr_by_symbol={"AAPL": 2.0})
    assert len(tight_orders) == 1
    assert tight_orders[0].stop_price == 97.0  # 100 - 1.5*2.0


def test_total_exposure_70_percent_cap_and_special_override(tmp_path):
    db = StorageDB(db_path=tmp_path / "exp_test.db")
    broker = TradingBroker(db=db, initial_cash=100_000.0)
    risk_cfg = RiskExecutionConfig(
        max_open_positions=6,
        max_position_pct=0.15,
        max_total_exposure_pct=0.70,
        allow_exceed_exposure_override=False,
    )

    # Buy 4 positions of $15,000 each = $60,000 (60% exposure) -> all succeed
    for sym in ("AAPL", "MSFT", "NVDA", "META"):
        broker.submit_entry_order(sym, "stock", 150, 100.0, 95.0, risk_cfg)

    # 5th position of $15,000 would push exposure to 75% > 70% cap -> MUST be blocked!
    with pytest.raises(BrokerError, match="总仓位风控拦截"):
        broker.submit_entry_order("GOOGL", "stock", 150, 100.0, 95.0, risk_cfg)

    # Position sizing automatically caps suggested shares to remaining 10% ($10,000 = 100 shares)
    shares, pos_val, _ = calculate_position_size(
        100_000.0, 100.0, 95.0, risk_cfg, current_invested_value=60_000.0
    )
    assert shares == 100 and pos_val == 10_000.0

    # Enabling manual special override allows exceeding 70%
    override_cfg = risk_cfg.model_copy(update={"allow_exceed_exposure_override": True})
    order, _ = broker.submit_entry_order("GOOGL", "stock", 150, 100.0, 95.0, override_cfg)
    assert order.status == "filled_paper"


def test_etf_sleeve_bull_and_bear_regime_hard_limits(tmp_path):
    from app.core.etf_sleeve import EtfSleeveError, EtfSleeveManager
    from app.schemas.models import PortfolioAllocationConfig

    db = StorageDB(db_path=tmp_path / "etf_test.db")
    mgr = EtfSleeveManager(db)
    alloc = PortfolioAllocationConfig(
        total_capital_usd=300_000.0,
        stock_sleeve_cap_usd=100_000.0,
        etf_sleeve_capital_usd=200_000.0,
        active_regime="bull",
    )

    # Bull regime: defensive 50% ($100k), equity <= 40% ($80k), min cash >= 10% ($20k)
    mgr.submit_order("TLT", "buy", amount_usd=100_000.0, qty=None, price=100.0, alloc_cfg=alloc)
    mgr.submit_order("SPY", "buy", amount_usd=80_000.0, qty=None, price=500.0, alloc_cfg=alloc)

    # Buying more SPY would exceed 40% equity cap AND breach 10% cash floor -> MUST block
    with pytest.raises(EtfSleeveError):
        mgr.submit_order("QQQ", "buy", amount_usd=5_000.0, qty=None, price=500.0, alloc_cfg=alloc)

    # Bear regime: equity <= 15% ($30k), cash >= 25% ($50k)
    db2 = StorageDB(db_path=tmp_path / "etf_bear.db")
    mgr2 = EtfSleeveManager(db2)
    bear_alloc = alloc.model_copy(update={"active_regime": "bear"})
    with pytest.raises(EtfSleeveError, match="权益大盘 ETF 上限拦截"):
        mgr2.submit_order("SPY", "buy", amount_usd=40_000.0, qty=None, price=500.0, alloc_cfg=bear_alloc)
    mgr2.submit_order("SPY", "buy", amount_usd=25_000.0, qty=None, price=500.0, alloc_cfg=bear_alloc)
    mgr2.submit_order("TLT", "buy", amount_usd=120_000.0, qty=None, price=100.0, alloc_cfg=bear_alloc)
    # Remaining cash is $55k (27.5% >= 25%); buying $10k more would breach 25% cash floor -> MUST block
    with pytest.raises(EtfSleeveError, match="现金留存风控拦截"):
        mgr2.submit_order("GLD", "buy", amount_usd=10_000.0, qty=None, price=250.0, alloc_cfg=bear_alloc)

    # Verify daily review generates pyramid, rebalance, and monthly DCA suggestions
    st = mgr2.get_status(bear_alloc, price_lookup={"SPY": 500.0, "TLT": 100.0})
    plan_view, suggestions = mgr2.build_plan_and_daily_review(
        st, {"SPY": 650.0, "VOO": 600.0, "QQQ": 590.0, "IEF": 92.0}
    )
    assert len(plan_view["pyramid"]["tiers"]) == 4
    assert any(s["source"] == "pyramid" for s in suggestions)
    assert any(s["source"] == "dca" for s in suggestions)


def test_us_market_temperature_10y_detrended():
    import numpy as np
    import pandas as pd
    from app.core.etf_sleeve import compute_us_market_temperature

    n = 2520
    idx = pd.date_range("2017-01-01", periods=n, freq="B")
    # Secular uptrend with bull/bear oscillations
    t = np.linspace(0, 10 * np.pi, n)
    base_spy = 250.0 * np.exp(np.linspace(0.0, 0.9, n)) * (1.0 + 0.12 * np.sin(t))
    base_qqq = 150.0 * np.exp(np.linspace(0.0, 1.1, n)) * (1.0 + 0.15 * np.sin(t))

    bull_spy = pd.DataFrame({"close": base_spy}, index=idx)
    bull_qqq = pd.DataFrame({"close": base_qqq}, index=idx)
    low_vix = pd.DataFrame({"close": np.full(n, 14.0)}, index=idx)
    tnx = pd.DataFrame({"close": np.linspace(2.0, 4.5, n)}, index=idx)
    tlt = pd.DataFrame({"close": np.linspace(120.0, 90.0, n)}, index=idx)

    bull_res = compute_us_market_temperature(bull_spy, bull_qqq, low_vix, tnx, tlt, spy_pe=26.0)
    assert bull_res["window_years"] == 10
    assert len(bull_res["bars"]) == 6
    assert any("10年分位" in b["value_text"] for b in bull_res["bars"])

    # Simulate a -25% bear crash + VIX spike at the end of the 10-year series
    crash_spy = bull_spy.copy()
    crash_spy.iloc[-25:, 0] = crash_spy.iloc[-26, 0] * np.linspace(0.98, 0.75, 25)
    crash_qqq = bull_qqq.copy()
    crash_qqq.iloc[-25:, 0] = crash_qqq.iloc[-26, 0] * np.linspace(0.98, 0.72, 25)
    high_vix = low_vix.copy()
    high_vix.iloc[-10:, 0] = 35.0

    bear_res = compute_us_market_temperature(crash_spy, crash_qqq, high_vix, tnx, tlt, spy_pe=26.0)
    assert bear_res["us_market_temp"] < bull_res["us_market_temp"] - 20.0
    assert bear_res["us_market_temp"] < 35.0
    assert bear_res["erp_temp"] >= 70.0  # ERP <= 0 must be in expensive zone
    assert "恐慌但估值偏贵" in bear_res["status_label"]
    assert bear_res["spy_pe_source"] == "yfinance ETF口径"
    assert bear_res["backtest_note"]
    tnx_bar = [b for b in bear_res["bars"] if b["label"] == "美10年期国债"][0]
    assert tnx_bar["tone"] == "yield_info"

    # Cheap + Fear scenario (PE=12 -> EY 8.33%, TNX=4.5% -> ERP=+3.83% -> erp_temp < 40)
    cheap_fear = compute_us_market_temperature(crash_spy, crash_qqq, high_vix, tnx, tlt, spy_pe=12.0)
    assert cheap_fear["erp_temp"] < 40.0
    assert "便宜 + 恐慌" in cheap_fear["status_label"]

    # 15-year window support
    res_15y = compute_us_market_temperature(bull_spy, bull_qqq, low_vix, tnx, tlt, spy_pe=24.0, window_years=15)
    assert res_15y["window_years"] == 15
    assert any("15年" in b["value_text"] for b in res_15y["bars"])


def test_etf_strategy_modes_abc_and_thermometer_guidance(tmp_path):
    from app.core.etf_sleeve import EtfSleeveManager
    from app.schemas.models import PortfolioAllocationConfig
    from app.storage.database import StorageDB

    db = StorageDB(tmp_path / "abc_test.db")
    mgr = EtfSleeveManager(db)
    alloc = PortfolioAllocationConfig(active_regime="bear")

    # 1. Cheap + Fear golden zone: Strategy A locks at bear 15%, Strategy B lifts to 60%, Strategy C lifts to 95%
    mt_golden = {
        "us_market_temp": 18.0,
        "erp_temp": 25.0,
        "erp_pct": 2.5,
        "tnx_val": 2.8,
        "tnx_ma200": 3.2,
        "rate_hike_trend": False,
    }
    rules_a, guid_a = mgr.resolve_strategy_rules_and_guidance("strategy_a", alloc, mt_golden)
    rules_b, guid_b = mgr.resolve_strategy_rules_and_guidance("strategy_b", alloc, mt_golden)
    rules_c, guid_c = mgr.resolve_strategy_rules_and_guidance("strategy_c", alloc, mt_golden)

    assert rules_a["max_equity_pct"] == 0.15
    assert rules_b["max_equity_pct"] == 0.60
    assert rules_c["max_equity_pct"] == 0.95
    assert guid_b["recommended_mode"] == "strategy_b"
    assert "黄金击球区" in guid_b["mode_specific_tip"]

    # 2. Expensive + Hot + Rate-Hike trend: Strategy C trims to 45% and activates SGOV short-bond switch
    mt_hot_hike = {
        "us_market_temp": 78.0,
        "erp_temp": 76.0,
        "erp_pct": -0.05,
        "tnx_val": 4.85,
        "tnx_ma200": 4.50,
        "rate_hike_trend": True,
    }
    plan = mgr.load_plan(spy_price=695.0)
    plan["strategy_mode"] = "strategy_c"
    mgr.save_plan(plan)

    status_c = mgr.get_status(alloc, price_lookup={"SPY": 695.0, "SGOV": 100.0}, market_temperature=mt_hot_hike)
    assert status_c["regime_rules"]["max_equity_pct"] == 0.45
    assert status_c["strategy_guidance"]["rate_hike_short_bond_active"] is True

    _, suggestions = mgr.build_plan_and_daily_review(status_c, {"SPY": 695.0, "SGOV": 100.0, "IEF": 92.0, "VOO": 640.0})
    def_sugs = [s for s in suggestions if s["bucket"] == "defensive"]
    assert len(def_sugs) > 0
    assert all(s["symbol"] == "SGOV" for s in def_sugs)

