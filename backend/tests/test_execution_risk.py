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
    broker = TradingBroker(db=db, initial_cash=100_000.0, use_alpaca=False)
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
    broker = TradingBroker(db=db, initial_cash=100_000.0, use_alpaca=False)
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


class _DummyResp:
    def __init__(self, status_code: int = 200, payload=None):
        self.status_code = status_code
        self._payload = payload
        self.text = "" if payload is None else str(payload)

    def json(self):
        return self._payload


def test_alpaca_full_execution_loop_entry_stop_close_and_reconcile(tmp_path, monkeypatch):
    db = StorageDB(db_path=tmp_path / "alpaca_loop.db")
    monkeypatch.setenv("ALPACA_API_KEY", "PK_TEST")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "SK_TEST")
    broker = TradingBroker(db=db, use_alpaca=True)
    risk_cfg = RiskExecutionConfig()

    calls: list[tuple[str, str, dict | None, dict | None]] = []

    def fake_request(method: str, url: str, headers=None, json=None, params=None, timeout=10.0):
        path = url.replace(broker.base_url, "")
        calls.append((method, path, json, params))
        if method == "GET" and path == "/v2/account":
            return _DummyResp(200, {"equity": "100000", "cash": "100000", "buying_power": "200000", "last_equity": "100000"})
        if method == "POST" and path == "/v2/orders" and (json or {}).get("order_class") == "oto":
            return _DummyResp(
                200,
                {
                    "id": "entry-oto-1",
                    "status": "filled",
                    "legs": [{"id": "stop-leg-1", "side": "sell", "type": "stop"}],
                },
            )
        if method == "PATCH" and path == "/v2/orders/stop-leg-1":
            # Force PATCH failure to verify cancel + recreate fallback
            return _DummyResp(422, {"message": "cannot patch"})
        if method == "GET" and path == "/v2/orders":
            if params and params.get("status") == "open":
                return _DummyResp(200, [{"id": "stop-leg-1", "symbol": "AAPL", "side": "sell", "type": "stop", "stop_price": "195.0"}])
            return _DummyResp(200, [{"id": "entry-oto-1", "status": "filled"}, {"id": "stop-leg-2", "status": "new"}])
        if method == "DELETE" and path.startswith("/v2/orders/"):
            return _DummyResp(204, None)
        if method == "POST" and path == "/v2/orders" and (json or {}).get("type") == "stop":
            return _DummyResp(200, {"id": "stop-leg-2", "status": "new"})
        if method == "POST" and path == "/v2/orders" and (json or {}).get("type") == "market":
            return _DummyResp(200, {"id": "sell-mkt-1", "status": "accepted"})
        if method == "DELETE" and path == "/v2/positions/AAPL":
            return _DummyResp(200, {"id": "close-aapl-1", "status": "accepted"})
        if method == "GET" and path == "/v2/positions":
            return _DummyResp(
                200,
                [
                    {
                        "symbol": "AAPL",
                        "qty": "50",
                        "avg_entry_price": "200.0",
                        "current_price": "210.0",
                        "unrealized_pl": "500.0",
                    },
                    {
                        "symbol": "SGOV",
                        "qty": "100",
                        "avg_entry_price": "100.0",
                        "current_price": "100.2",
                        "unrealized_pl": "20.0",
                    },
                ],
            )
        return _DummyResp(200, {})

    monkeypatch.setattr("app.core.alpaca_broker.httpx.request", fake_request)

    # 1. Entry OTO order captures entry & stop IDs
    order, pos = broker.submit_entry_order("AAPL", "stock", 100, 200.0, 195.0, risk_cfg)
    assert order.broker == "alpaca"
    assert order.broker_order_id == "entry-oto-1"
    assert pos.broker_entry_order_id == "entry-oto-1"
    assert pos.broker_stop_order_id == "stop-leg-1"
    assert pos.order_status == "filled"

    # 2. Stop update (with PATCH fallback -> cancel + POST new stop)
    stp_ord = broker.update_position_stop("AAPL", 200.0, risk_cfg, reason="保本上移")
    assert stp_ord is not None
    assert stp_ord.broker_order_id == "stop-leg-2"
    assert db.get_position("AAPL")["current_stop_price"] == 200.0
    assert db.get_position("AAPL")["broker_stop_order_id"] == "stop-leg-2"

    # 3. Partial close (50 shares) cancels resting stop, sends market sell, places new stop for remaining 50
    part_ord = broker.close_position("AAPL", qty=50, reason="+2R 半仓止盈")
    assert part_ord.broker_order_id == "sell-mkt-1"
    assert db.get_position("AAPL")["qty"] == 50

    # 4. Reconcile updates live price, strips local-only ETF positions, and excludes ETF-sleeve symbols (SGOV) from stock positions
    db.save_kv(
        "etf_sleeve_state",
        {
            "capital_base": 200000.0,
            "cash": 50000.0,
            "positions": {
                "SGOV": {"symbol": "SGOV", "bucket": "defensive", "qty": 999, "avg_price": 100.0, "current_price": 100.0},
                "TLT": {"symbol": "TLT", "bucket": "defensive", "qty": 500, "avg_price": 90.0, "current_price": 90.0},
            },
            "orders": [],
        },
    )
    sync = broker.reconcile_with_alpaca(etf_capital_base=200000.0)
    assert sync["synced"] is True
    assert "AAPL" in sync["updated"]
    assert db.get_position("SGOV") is None
    synced_etf = db.load_kv("etf_sleeve_state")
    assert synced_etf["positions"]["SGOV"]["qty"] == 100
    assert synced_etf["positions"]["SGOV"]["current_price"] == 100.2
    assert "TLT" not in synced_etf["positions"]
    assert "TLT" in sync["etf_removed"]
    assert synced_etf["cash"] == 190000.0

    # 5. Full close cancels open sell orders first, then calls DELETE /v2/positions/AAPL
    calls.clear()
    full_ord = broker.close_position("AAPL", reason="全平")
    assert full_ord.broker_order_id == "close-aapl-1"
    assert db.get_position("AAPL") is None
    del_order_idx = next(i for i, c in enumerate(calls) if c[0] == "DELETE" and c[1].startswith("/v2/orders/"))
    del_pos_idx = next(i for i, c in enumerate(calls) if c[0] == "DELETE" and c[1] == "/v2/positions/AAPL")
    assert del_order_idx < del_pos_idx


def test_orchestrator_lifecycle_check_and_etf_alpaca_bridge(tmp_path, monkeypatch):
    from app.core.agent_council import AgentCouncil
    from app.core.config_manager import ConfigManager
    from app.core.data_loader import MarketDataLoader
    from app.core.etf_sleeve import EtfSleeveManager
    from app.core.orchestrator import QuantOrchestrator
    from app.schemas.models import PortfolioAllocationConfig

    db = StorageDB(db_path=tmp_path / "orch_lc.db")
    cfg_mgr = ConfigManager(config_path=tmp_path / "cfg.yaml")
    loader = MarketDataLoader(cache_dir=tmp_path / "cache", mode="synthetic")
    monkeypatch.setenv("ALPACA_API_KEY", "PK_TEST")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "SK_TEST")
    broker = TradingBroker(db=db, use_alpaca=True)
    orch = QuantOrchestrator(cfg_mgr, db, loader, AgentCouncil(), broker)

    # Seed a filled position at +1.2R so lifecycle check triggers +1R breakeven stop update
    pos = PositionState(
        symbol="AAPL",
        asset_type="stock",
        qty=50,
        base_qty=50,
        avg_entry_price=200.0,
        current_price=206.0,
        initial_stop_price=195.0,
        current_stop_price=195.0,
        one_r=5.0,
        unrealized_pnl=300.0,
        unrealized_r=1.2,
        stage="initial",
        highest_price_since_entry=206.0,
        entry_date="2026-12-10",
        hold_days=5,
        broker_stop_order_id="stop-1",
        order_status="filled",
    )
    db.save_position(pos.model_dump())

    def fake_request(method: str, url: str, headers=None, json=None, params=None, timeout=10.0):
        path = url.replace(broker.base_url, "")
        if method == "GET" and path == "/v2/account":
            return _DummyResp(200, {"equity": "100000", "cash": "90000", "buying_power": "180000", "last_equity": "100000"})
        if method == "GET" and path == "/v2/positions":
            return _DummyResp(200, [{"symbol": "AAPL", "qty": "50", "avg_entry_price": "200.0", "current_price": "206.0", "unrealized_pl": "300.0"}])
        if method == "GET" and path == "/v2/orders":
            return _DummyResp(200, [{"id": "stop-1", "symbol": "AAPL", "side": "sell", "type": "stop", "stop_price": "195.0"}])
        if method == "PATCH" and path == "/v2/orders/stop-1":
            return _DummyResp(200, {"id": "stop-1", "status": "replaced"})
        if method == "POST" and path == "/v2/orders":
            return _DummyResp(200, {"id": "etf-alpaca-1", "status": "accepted"})
        return _DummyResp(200, {})

    monkeypatch.setattr("app.core.alpaca_broker.httpx.request", fake_request)

    lc_summary = orch.run_position_lifecycle_check()
    assert lc_summary["errors"] == []
    assert any(a["action"] == "update_stop" and a["stop_price"] == 200.0 for a in lc_summary["executed_actions"])
    assert db.get_position("AAPL")["current_stop_price"] == 200.0
    assert db.get_position("AAPL")["stage"] == "breakeven"

    # ETF Sleeve order routed through Alpaca bridge
    etf_mgr = EtfSleeveManager(db)
    alloc = PortfolioAllocationConfig(active_regime="bull")
    etf_ord = etf_mgr.submit_order(
        symbol="SGOV",
        side="buy",
        amount_usd=10_000.0,
        qty=None,
        price=100.0,
        alloc_cfg=alloc,
        broker=broker,
        sync_to_alpaca=True,
    )
    assert etf_ord["broker"] == "alpaca"
    assert etf_ord["broker_order_id"] == "etf-alpaca-1"


def test_etf_trade_journal_rationale_and_ledger_reset(tmp_path):
    from app.core.etf_sleeve import EtfSleeveManager
    from app.schemas.models import PortfolioAllocationConfig

    db = StorageDB(db_path=tmp_path / "etf_journal.db")
    mgr = EtfSleeveManager(db)
    alloc = PortfolioAllocationConfig(etf_sleeve_capital_usd=200_000.0, active_regime="bear")
    mt = {
        "us_market_temp": 27.3,
        "erp_temp": 82.8,
        "erp_pct": -0.22,
        "tnx_val": 4.98,
        "status_label": "恐慌但估值偏贵",
    }

    ord_rec = mgr.submit_order(
        symbol="IEF",
        side="buy",
        amount_usd=20_000.0,
        qty=None,
        price=91.25,
        alloc_cfg=alloc,
        market_temperature=mt,
        reason="防守类 ETF 占比低于目标 50%，按策略 B 补齐防守债",
        source="rebalance",
        source_label="防守仓位补齐",
    )
    assert ord_rec["reason"] == "防守类 ETF 占比低于目标 50%，按策略 B 补齐防守债"
    assert ord_rec["source"] == "rebalance"
    assert ord_rec["strategy_mode"] == "strategy_a"
    assert ord_rec["market_temp_snapshot"]["us_market_temp"] == 27.3

    journal_file = tmp_path / "etf_trade_journal.md"
    assert journal_file.exists()
    content = journal_file.read_text(encoding="utf-8")
    assert "防守类 ETF 占比低于目标 50%" in content
    assert "IEF" in content

    mgr.mark_pyramid_tier_executed(1)
    reset_state = mgr.reset_ledger_to_cash(alloc)
    assert reset_state["positions"] == {}
    assert reset_state["cash"] == 200_000.0
    plan = mgr.load_plan()
    assert all(not t.get("executed") for t in plan["pyramid"]["tiers"])


def test_monthly_macd_trend_lifecycle_and_entry_grading():
    import numpy as np
    import numpy as np
    import pandas as pd
    from app.core.monthly_trend_engine import (
        compute_completed_monthly_macd,
        evaluate_daily_ma20_50_entry,
    )

    # 1. Lifecycle test for monthly_macd_trend (+2R breakeven without 50% scale-out, MA20<MA50 exit, no dead-money exit)
    timing = IntradayTimingConfig()
    meta = AssetMetadata(symbol="CSCO", asset_type="stock", days_to_earnings=20)
    pos = PositionState(
        symbol="CSCO",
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
        entry_date="2026-10-01",
        hold_days=15,  # > dead_money_days=10, must NOT trigger dead-money exit
        strategy_style="monthly_macd_trend",
    )

    # At +1.0R ($105), stays initial (breakeven is +2.0R for monthly_macd_trend)
    r1 = evaluate_position_lifecycle(pos, current_price=105.0, daily_atr=2.5, metadata=meta, timing_cfg=timing, ma20=104.0, ma50=101.0)
    assert r1["position"].stage == "initial"
    assert r1["actions"] == []

    # At +2.0R ($110), when legacy enable_trend_breakeven=True, moves stop to breakeven ($100) without 50% scale-out
    r2 = evaluate_position_lifecycle(
        r1["position"],
        current_price=110.0,
        daily_atr=2.5,
        metadata=meta,
        timing_cfg=timing,
        ma20=107.0,
        ma50=102.0,
        enable_trend_breakeven=True,
    )
    assert r2["position"].stage == "breakeven"
    assert r2["position"].current_stop_price == 100.0
    assert not any(a["action"] == "scale_out" for a in r2["actions"])
    assert any(a["action"] == "update_stop" and a["stop_price"] == 100.0 for a in r2["actions"])

    # MA20 < MA50 death-cross triggers close_all
    r3 = evaluate_position_lifecycle(r2["position"], current_price=106.0, daily_atr=2.5, metadata=meta, timing_cfg=timing, ma20=103.0, ma50=104.0)
    assert any(a["action"] == "close_all" and "死叉" in a["reason"] for a in r3["actions"])

    # 2. Monthly MACD causal classification (uptrend -> A_M3)
    idx = pd.date_range("2022-01-01", periods=950, freq="B")
    close = 100.0 * np.exp(np.linspace(0.0, 0.8, 950))
    df_up = pd.DataFrame(
        {"open": close * 0.995, "high": close * 1.01, "low": close * 0.99, "close": close, "volume": np.full(950, 2_000_000.0)},
        index=idx,
    )
    m_res = compute_completed_monthly_macd(df_up)
    assert m_res["valid"] is True
    assert m_res["grade"] == "A_M3"

    # 3. Daily MA20/50 golden cross grading (crosses at bar 275 of 280 -> within last 5 days)
    c_gc = np.full(280, 100.0)
    c_gc[210:275] = 80.0
    c_gc[275:] = 105.0
    idx_gc = pd.date_range("2025-01-01", periods=280, freq="B")
    df_gc = pd.DataFrame(
        {"open": c_gc * 0.995, "high": c_gc * 1.01, "low": c_gc * 0.99, "close": c_gc, "volume": np.full(280, 2_000_000.0)},
        index=idx_gc,
    )
    entry = evaluate_daily_ma20_50_entry(df_gc, spy_ret_126=0.05, monthly_info=m_res, lookback_days=10)
    assert entry is not None
    assert entry["entry_tier"] in ("comfort_full", "momentum_half", "overheated_wait")
    assert entry["initial_stop_price"] < entry["close"]
    assert entry["breakeven_trigger_price"] > entry["close"]


def test_build_monthly_trend_chart_overlay_signals_and_stop_line():
    import numpy as np
    import numpy as np
    import pandas as pd
    from app.core.monthly_trend_engine import build_monthly_trend_chart_overlay

    # Construct 950 bars with a strong uptrend (Monthly MACD A_M3) + shallow dip + rally + death cross
    n = 950
    idx = pd.date_range("2022-01-01", periods=n, freq="B")
    c = 100.0 * np.exp(np.linspace(0.0, 1.0, n))
    # Inject a 25-bar dip + steady rally with realistic oscillation (RSI < 72 at cross) + death cross around bar 920
    c[795:820] = c[795] * np.linspace(1.0, 0.93, 25)
    c[820:890] = c[819] * np.linspace(1.0, 1.25, 70) * (1.0 + 0.025 * np.sin(np.arange(70)))
    c[890:] = c[889] * np.linspace(1.0, 0.88, n - 890)
    df = pd.DataFrame(
        {"open": c * 0.998, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": np.full(n, 3_000_000.0)},
        index=idx,
    )
    ov = build_monthly_trend_chart_overlay(df, allow_m4=True)
    assert ov["enabled"] is True
    assert len(ov["signals"]) >= 2
    assert any(s["kind"] == "buy" for s in ov["signals"])
    assert len(ov["stop_line"]) > 0
    stop_times = [p["time"] for p in ov["stop_line"]]
    assert all(stop_times[i] > stop_times[i - 1] for i in range(1, len(stop_times)))
    assert len(ov["stop_segments"]) == len(ov["trades"])
    for seg, tr in zip(ov["stop_segments"], ov["trades"]):
        pts = seg["points"]
        assert len(pts) > 0
        assert seg["is_open"] is (tr["status"] == "open")
        assert all(pts[i]["time"] > pts[i - 1]["time"] for i in range(1, len(pts)))
        assert all(isinstance(p["value"], (int, float)) and np.isfinite(p["value"]) for p in pts)
    assert "win_rate" in ov["summary"]
    assert "profit_factor" in ov["summary"]


def test_champion_overheated_delayed_pullback_and_bear_m4_block():
    import numpy as np
    import numpy as np
    import pandas as pd
    from app.core.monthly_trend_engine import (
        build_monthly_trend_chart_overlay,
        compute_completed_monthly_macd,
        evaluate_daily_ma20_50_entry,
    )

    # 950 bars strong uptrend (Monthly MACD A_M3) -> sharp surge causing an overheated MA20/50 golden cross -> pullback to MA20
    n = 950
    idx = pd.date_range("2022-01-01", periods=n, freq="B")
    c = 100.0 * np.exp(np.linspace(0.0, 1.0, n))
    # Create a dip in early July so MA20 < MA50 while July close recovers above June, keeping Monthly MACD A_M3
    c[900:932] = c[900] * 0.95
    c[932:942] = c[900] * np.array([0.97, 1.00, 1.05, 1.11, 1.16, 1.19, 1.21, 1.22, 1.22, 1.21])
    c[942:949] = c[900] * np.linspace(1.18, 1.12, 7)
    c[949] = c[900] * 1.10

    high = c * 1.012
    low = c * 0.985
    # Ensure final bar touches below MA20 * 1.02 while closing > MA20 (and <= +5% above MA20)
    ma20_last = float(pd.Series(c).rolling(20).mean().iloc[-1])
    c[949] = ma20_last * 1.015
    low[949] = ma20_last * 0.995
    high[949] = c[949] * 1.01

    df = pd.DataFrame(
        {"open": c * 0.998, "high": high, "low": low, "close": c, "volume": np.full(n, 3_000_000.0)},
        index=idx,
    )
    m_info = compute_completed_monthly_macd(df)
    assert m_info["valid"] is True
    assert m_info["grade"] in ("A_M3", "B_M4")

    entry = evaluate_daily_ma20_50_entry(df, spy_ret_126=0.05, monthly_info=m_info, lookback_days=5, pullback_window_days=35)
    assert entry is not None
    assert entry["signal_group"] == "buy_delayed_pullback"
    assert entry["entry_tier"] == "delayed_pullback_full"
    assert entry["size_scale"] == 1.0

    ov = build_monthly_trend_chart_overlay(df, allow_m4=True)
    assert ov["enabled"] is True
    assert any(t.get("entry_tier") == "delayed_pullback_full" for t in ov["trades"])
    assert any(s.get("text") == "回踩 B" for s in ov["signals"])


def test_strict_three_tier_macro_regime_classification():
    from app.core.monthly_trend_engine import classify_macro_regime

    bull = classify_macro_regime(spy_close=600.0, spy_ma50=580.0, spy_ma200=540.0)
    assert bull["regime"] == "bull"
    assert bull["regime_scale"] == 1.0
    assert bull["allow_m4"] is True
    assert bull["allowed_tracks"] == ["Base", "B1", "O1"]
    assert bull["macro_warning"] == ""

    neutral_below_ma50 = classify_macro_regime(spy_close=560.0, spy_ma50=580.0, spy_ma200=540.0)
    assert neutral_below_ma50["regime"] == "neutral"
    assert neutral_below_ma50["regime_scale"] == 0.75
    assert neutral_below_ma50["allow_m4"] is False
    assert neutral_below_ma50["allowed_tracks"] == ["B1", "O1"]
    assert "0.75x" in neutral_below_ma50["macro_warning"]

    neutral_golden_pending = classify_macro_regime(spy_close=560.0, spy_ma50=530.0, spy_ma200=540.0)
    assert neutral_golden_pending["regime"] == "neutral"
    assert neutral_golden_pending["regime_scale"] == 0.75
    assert neutral_golden_pending["allow_m4"] is False
    assert neutral_golden_pending["allowed_tracks"] == ["B1", "O1"]

    bear = classify_macro_regime(spy_close=520.0, spy_ma50=530.0, spy_ma200=540.0)
    assert bear["regime"] == "bear"
    assert bear["regime_scale"] == 0.5
    assert bear["allow_m4"] is False
    assert bear["allowed_tracks"] == ["O1"]
    assert "0.5x" in bear["macro_warning"]


def test_three_layer_sensitive_risk_and_dynamic_exposure_cap():
    import numpy as np
    import numpy as np
    import pandas as pd
    from app.core.monthly_trend_engine import (
        compute_sensitive_market_risk,
        compute_stock_risk_alerts,
        resolve_dynamic_exposure_cap,
    )

    assert resolve_dynamic_exposure_cap("bull", "low", base_cap=0.70, bull_cap=0.90) == 0.90
    assert resolve_dynamic_exposure_cap("bull", "elevated", base_cap=0.70, bull_cap=0.90) == 0.70
    assert resolve_dynamic_exposure_cap("bull", "high", base_cap=0.70, bull_cap=0.90) == 0.50
    assert resolve_dynamic_exposure_cap("neutral", "low", base_cap=0.70, bull_cap=0.90) == 0.70
    assert resolve_dynamic_exposure_cap("bear", "low", base_cap=0.70, bull_cap=0.90) == 0.50

    idx = pd.date_range("2026-01-01", periods=60, freq="B")
    spy_c = np.linspace(600.0, 595.0, 60)
    spy_c[-10:] = np.linspace(595.0, 540.0, 10)  # >8% 20d drawdown
    spy_v = np.full(60, 50_000_000.0)
    spy_v[-10:] = np.linspace(55_000_000.0, 90_000_000.0, 10)  # rising volume on down days
    spy_df = pd.DataFrame(
        {"open": spy_c * 1.005, "high": spy_c * 1.01, "low": spy_c * 0.99, "close": spy_c, "volume": spy_v},
        index=idx,
    )
    vix_c = np.full(60, 15.0)
    vix_c[-5:] = [18.0, 20.0, 23.0, 26.0, 28.0]
    vix_df = pd.DataFrame({"close": vix_c}, index=idx)

    mkt_risk = compute_sensitive_market_risk(spy_df, vix_df, {})
    assert mkt_risk["level"] == "high"
    assert any("VIX" in a for a in mkt_risk["alerts"])
    assert any("回撤" in a for a in mkt_risk["alerts"])

    # Stock-level heavy-volume down day + imminent earnings
    stk_c = np.full(30, 100.0)
    stk_c[-1] = 98.0
    stk_v = np.full(30, 1_000_000.0)
    stk_v[-1] = 2_500_000.0
    stk_df = pd.DataFrame(
        {
            "open": np.append(np.full(29, 100.0), 101.0),
            "high": np.append(np.full(29, 101.0), 101.5),
            "low": np.append(np.full(29, 99.0), 97.5),
            "close": stk_c,
            "volume": stk_v,
        },
        index=idx[-30:],
    )
    stk_risk = compute_stock_risk_alerts(stk_df, spy_ret_20d=0.0, days_to_earnings=2)
    assert stk_risk["level"] == "high"
    assert "放量滞涨/派发" in stk_risk["alerts"]
    assert "财报≤3天禁开仓" in stk_risk["alerts"]


def test_three_track_b1_bb_breakout_and_o1_obos_oversold_entries():
    import numpy as np
    import numpy as np
    import pandas as pd
    from app.core.monthly_trend_engine import (
        evaluate_bb_squeeze_breakout_entry,
        evaluate_obos_oversold_entry,
    )

    # 1) B1: Wide volatile swing earlier (bars 0..100), then tight consolidation (bars 100..159), then high-vol 20d breakout
    n = 160
    idx = pd.date_range("2025-01-01", periods=n, freq="B")
    rng = np.random.default_rng(7)
    c = np.full(n, 100.0)
    c[:100] = 100.0 + 10.0 * np.sin(np.linspace(0, 8 * np.pi, 100))
    c[100:159] = 102.0 + rng.normal(0.0, 0.15, size=59)
    c[159] = 105.5  # Breakout above 20d high while still within +7% of MA20 (~102.2)
    high = c + 0.4
    low = c - 0.4
    vol = np.full(n, 2_000_000.0)
    vol[159] = 3_600_000.0  # vol_ratio >= 1.2
    df_b1 = pd.DataFrame({"open": c - 0.2, "high": high, "low": low, "close": c, "volume": vol}, index=idx)

    assert evaluate_bb_squeeze_breakout_entry(df_b1, 0.02, {"grade": "B_M4"}) is None
    b1 = evaluate_bb_squeeze_breakout_entry(df_b1, 0.02, {"grade": "A_M3", "label": "A级(M3标准多头)"})
    assert b1 is not None
    assert b1["signal_group"] == "buy_bb_breakout"
    assert b1["entry_tier"] == "bb_squeeze_breakout"

    # 2) O1: Deep 55d drop then sharp rebound crossing obos_trend > 20 and Close > MA10
    n2 = 75
    idx2 = pd.date_range("2025-06-01", periods=n2, freq="B")
    c2 = np.linspace(150.0, 100.0, n2)
    c2[-5:] = [100.0, 100.5, 101.0, 102.0, 128.0]
    df_o1 = pd.DataFrame(
        {
            "open": c2 - 0.5,
            "high": c2 + 0.8,
            "low": c2 - 0.8,
            "close": c2,
            "volume": np.full(n2, 2_000_000.0),
        },
        index=idx2,
    )
    assert evaluate_obos_oversold_entry(df_o1, 0.02, {"grade": "BEAR"}) is None
    o1 = evaluate_obos_oversold_entry(df_o1, 0.02, {"grade": "A_M3", "label": "A级(M3标准多头)"})
    assert o1 is not None
    assert o1["signal_group"] == "buy_obos_oversold"
    assert o1["entry_tier"] == "obos_oversold_bounce"

    from app.schemas.models import ChampionTracksConfig, StrategyConfigModel

    custom_cfg = StrategyConfigModel(
        champion_tracks=ChampionTracksConfig(enabled_tracks=["B1"], enforce_macro_track_gating=False)
    )
    assert custom_cfg.champion_tracks.enabled_tracks == ["B1"]
    assert custom_cfg.champion_tracks.enforce_macro_track_gating is False


def test_candidate_ranking_thermometer_and_manual_replacement():
    from types import SimpleNamespace
    import numpy as np
    import pandas as pd
    from app.core.monthly_trend_engine import (
        compute_candidate_opportunity_score,
        evaluate_holdings_and_replacements,
        summarize_thermometer_context,
    )

    hot_ctx = summarize_thermometer_context({"sentiment_temp": 78.0, "erp_temp": 70.0, "rate_hike": True})
    fear_ctx = summarize_thermometer_context({"sentiment_temp": 28.0, "erp_temp": 35.0, "rate_hike": False})
    norm_ctx = summarize_thermometer_context({"sentiment_temp": 52.0, "erp_temp": 48.0, "rate_hike": False})
    assert hot_ctx["replacement_spread_threshold"] == 20.0
    assert fear_ctx["replacement_spread_threshold"] == 12.0
    assert norm_ctx["replacement_spread_threshold"] == 15.0

    strong_cand = {
        "symbol": "NVDA",
        "signal_group": "buy_delayed_pullback",
        "tier_label": "冠军买点",
        "agent_gate_passed": True,
        "agent_composite_score": 2.4,
        "rs_6m_pct": 0.35,
        "stop_pct": 0.04,
        "dist_to_ma20_pct": 0.01,
        "stock_risk": {"level": "low"},
    }
    weak_cand = {
        "symbol": "WEAKC",
        "signal_group": "buy_golden_cross",
        "tier_label": "新金叉",
        "agent_gate_passed": True,
        "agent_composite_score": 0.5,
        "rs_6m_pct": -0.05,
        "stop_pct": 0.09,
        "dist_to_ma20_pct": 0.06,
        "stock_risk": {"level": "high"},
    }
    s_score = compute_candidate_opportunity_score(
        strong_cand, {"score": 82.0}, {"is_weak": False}, norm_ctx
    )
    w_score = compute_candidate_opportunity_score(
        weak_cand, {"score": 40.0}, {"is_weak": True}, hot_ctx
    )
    assert s_score["score"] > w_score["score"]
    strong_cand["opportunity_score"] = s_score["score"]
    strong_cand["winrate_guidance"] = {"score": 82.0, "position_label": "满配标准仓 (1.0x)"}
    weak_cand["opportunity_score"] = w_score["score"]

    # Build synthetic weak holding (downtrend below MA20) in bear regime (max_positions=4)
    idx = pd.date_range("2025-01-01", periods=80, freq="B")
    c_weak = np.linspace(120.0, 90.0, 80)
    df_weak = pd.DataFrame(
        {"open": c_weak + 0.5, "high": c_weak + 1.0, "low": c_weak - 1.0, "close": c_weak, "volume": np.full(80, 1e6)},
        index=idx,
    )
    open_pos = [
        SimpleNamespace(symbol="HOLD1", qty=10, avg_entry_price=110.0, current_price=90.0),
        SimpleNamespace(symbol="HOLD2", qty=10, avg_entry_price=100.0, current_price=102.0),
        SimpleNamespace(symbol="HOLD3", qty=10, avg_entry_price=100.0, current_price=101.0),
        SimpleNamespace(symbol="HOLD4", qty=10, avg_entry_price=100.0, current_price=100.0),
    ]
    slot_budget, health, reps = evaluate_holdings_and_replacements(
        open_positions=open_pos,
        df_map={"HOLD1": df_weak},
        constituents={"HOLD1": {"sector": "Tech"}},
        sector_risk={"sectors": {"Tech": {"is_weak": True}}},
        spy_ret_20d=0.04,
        candidates=[strong_cand, weak_cand],
        macro_regime="bear",
        temp_ctx=norm_ctx,
    )
    assert slot_budget["max_positions"] == 4
    assert slot_budget["remaining_slots"] == 0
    assert health[0]["symbol"] == "HOLD1"
    assert health[0]["is_weak"] is True
    assert len(reps) == 1
    assert reps[0]["sell_symbol"] == "HOLD1"
    assert reps[0]["buy_symbol"] == "NVDA"
    assert reps[0]["requires_manual_confirm"] is True


def test_weekly_macd_timeframe_and_pattern_score_filter():
    import numpy as np
    import pandas as pd
    from app.core.monthly_trend_engine import compute_completed_weekly_macd
    from app.schemas.models import ChampionTracksConfig

    # 300 business days (~60 weeks) steady uptrend -> A_M3 weekly bull
    idx = pd.date_range("2025-01-06", periods=300, freq="B")
    close = np.linspace(100.0, 165.0, 300)
    df_up = pd.DataFrame(
        {"open": close - 0.3, "high": close + 0.5, "low": close - 0.5, "close": close, "volume": np.full(300, 1e6)},
        index=idx,
    )
    w_up = compute_completed_weekly_macd(df_up)
    assert w_up["valid"] is True
    assert w_up["grade"] == "A_M3"

    # Mutate only the incomplete current week (last Monday/Tuesday) wildly -> causal output must not change
    if df_up.index[-1].weekday() < 4:
        df_mut = df_up.copy()
        cur_week_mask = df_mut.index.to_period("W") == df_mut.index[-1].to_period("W")
        df_mut.loc[cur_week_mask, "close"] = 10.0
        w_mut = compute_completed_weekly_macd(df_mut)
        assert w_mut["dif"] == w_up["dif"]
        assert w_mut["grade"] == w_up["grade"]

    cfg = ChampionTracksConfig(macro_macd_timeframe="weekly", min_pattern_winrate_score=45.0)
    assert cfg.macro_macd_timeframe == "weekly"
    assert cfg.min_pattern_winrate_score == 45.0


def test_anti_runaway_four_hard_gates(tmp_path):
    db = StorageDB(tmp_path / "runaway.db")
    broker = TradingBroker(db=db, initial_cash=100_000.0, use_alpaca=False)
    risk_cfg = RiskExecutionConfig(
        symbol_reentry_cooldown_hours=24.0,
        max_entry_orders_per_10m=2,
        max_entry_orders_per_day=5,
        enforce_cash_only_no_margin=True,
    )

    # 1) Open AAPL with explicit idempotency key -> duplicate key must be rejected
    broker.submit_entry_order(
        "AAPL", "stock", 10, 100.0, 95.0, risk_cfg, idempotency_key="sig-aapl-001"
    )
    with pytest.raises(BrokerError, match="幂等拦截"):
        broker.submit_entry_order(
            "MSFT", "stock", 10, 100.0, 95.0, risk_cfg, idempotency_key="sig-aapl-001"
        )

    # 2) Close AAPL -> immediate re-entry must be blocked by 24h cooldown
    broker.close_position("AAPL")
    with pytest.raises(BrokerError, match="冷却期拦截"):
        broker.submit_entry_order(
            "AAPL", "stock", 10, 101.0, 96.0, risk_cfg, idempotency_key="sig-aapl-002"
        )

    # 3) Cash-only no-margin check blocks order > available cash even if exposure override is True
    override_cfg = risk_cfg.model_copy(update={"allow_exceed_exposure_override": True})
    with pytest.raises(BrokerError, match="禁用融资拦截"):
        broker.submit_entry_order(
            "NVDA", "stock", 2000, 100.0, 95.0, override_cfg, idempotency_key="sig-nvda-big"
        )

    # 4) Rate limit (max 2 entries per 10m): 2nd succeeds, 3rd triggers auto manual_halt kill switch
    broker.submit_entry_order(
        "MSFT", "stock", 10, 100.0, 95.0, risk_cfg, idempotency_key="sig-msft-001"
    )
    with pytest.raises(BrokerError, match="防发疯熔断触发"):
        broker.submit_entry_order(
            "GOOGL", "stock", 10, 100.0, 95.0, risk_cfg, idempotency_key="sig-googl-001"
        )
    assert broker.get_risk_status(risk_cfg).manual_halt is True


def test_volume_price_health_scoring():
    import numpy as np
    import pandas as pd
    from app.core.monthly_trend_engine import compute_candidate_opportunity_score, compute_volume_price_health

    idx = pd.date_range("2025-01-01", periods=40, freq="B")
    # Healthy: steady uptrend with high volume on up days, low-volume pullback on last bar
    c = np.linspace(100.0, 120.0, 40)
    o = c - 0.6
    v = np.full(40, 2_000_000.0)
    v[-1] = 1_200_000.0  # low-volume dry-up pullback
    df_healthy = pd.DataFrame({"open": o, "high": c + 0.5, "low": o - 0.5, "close": c, "volume": v}, index=idx)
    vp_h = compute_volume_price_health(df_healthy, signal_group="buy_delayed_pullback")
    assert vp_h["score"] >= 7.5
    assert vp_h["label"] == "量价健康"

    # Weak: O1 bounce on tiny volume + down-bar heavy volume
    c_w = np.linspace(120.0, 100.0, 40)
    o_w = c_w + 0.6
    v_w = np.full(40, 2_000_000.0)
    v_w[-1] = 1_000_000.0  # weak low-volume bounce (<0.75x)
    df_weak = pd.DataFrame({"open": o_w, "high": o_w + 0.5, "low": c_w - 0.5, "close": c_w, "volume": v_w}, index=idx)
    vp_w = compute_volume_price_health(df_weak, signal_group="buy_obos_oversold")
    assert vp_w["score"] < vp_h["score"]

    cand = {"agent_composite_score": 1.8, "rs_6m_pct": 0.2, "stop_pct": 0.04, "stock_risk": {"level": "low"}}
    s_h = compute_candidate_opportunity_score(cand, {"score": 70.0}, None, None, volume_price=vp_h)
    s_w = compute_candidate_opportunity_score(cand, {"score": 70.0}, None, None, volume_price=vp_w)
    assert s_h["score"] > s_w["score"]
    assert s_h["breakdown"]["volume_price_pts"] == vp_h["score"]


def test_broker_sector_concentration_hard_gate(tmp_path):
    db = StorageDB(db_path=tmp_path / "sector_gate.db")
    broker = TradingBroker(db=db, initial_cash=100_000.0, use_alpaca=False)
    risk_cfg = RiskExecutionConfig(
        max_total_exposure_pct=0.90,
        max_open_positions=6,
        max_sector_exposure_pct=0.30,
        max_positions_per_sector=2,
        enforce_sector_cap=True,
    )
    sector_map = {
        "AAPL": "Information Technology",
        "MSFT": "Information Technology",
        "NVDA": "Information Technology",
        "AVGO": "Information Technology",
        "JPM": "Financials",
    }

    # 1st tech stock: $18,000 (18%) -> allowed
    broker.submit_entry_order(
        "AAPL", "stock", 180, 100.0, 95.0, risk_cfg, sector="Information Technology", sector_map=sector_map
    )
    # 2nd tech stock pushing tech to 33% (>30%) -> blocked by sector weight cap
    with pytest.raises(BrokerError, match="行业集中度拦截"):
        broker.submit_entry_order(
            "MSFT", "stock", 150, 100.0, 95.0, risk_cfg, sector="Information Technology", sector_map=sector_map
        )
    # 2nd tech stock at $10,000 (total tech 28% <= 30%, 2 stocks <= 2) -> allowed
    broker.submit_entry_order(
        "MSFT", "stock", 100, 100.0, 95.0, risk_cfg, sector="Information Technology", sector_map=sector_map
    )
    # 3rd tech stock even if tiny ($1,000) -> blocked by max_positions_per_sector=2
    with pytest.raises(BrokerError, match="行业集中度拦截"):
        broker.submit_entry_order(
            "NVDA", "stock", 10, 100.0, 95.0, risk_cfg, sector="Information Technology", sector_map=sector_map
        )
    # Different sector (Financials) -> allowed
    _, pos_jpm = broker.submit_entry_order(
        "JPM", "stock", 100, 100.0, 95.0, risk_cfg, sector="Financials", sector_map=sector_map
    )
    assert pos_jpm.symbol == "JPM"


def test_o1_conservative_initial_sizing_and_ssot_slot_caps():
    import numpy as np
    import pandas as pd
    from app.core.monthly_trend_engine import evaluate_holdings_and_replacements, evaluate_obos_oversold_entry

    idx = pd.date_range("2025-01-01", periods=80, freq="B")
    # Build a sharp drop into deep oversold (obos_trend <= 20) followed by a bounce above MA10
    prices = np.concatenate([
        np.linspace(150.0, 160.0, 35),
        np.linspace(158.0, 100.0, 42),
        np.array([100.0, 100.0, 136.0]),
    ])
    df = pd.DataFrame(
        {
            "open": prices * 0.995,
            "high": prices * 1.01,
            "low": prices * 0.99,
            "close": prices,
            "volume": np.full(80, 3_000_000.0),
        },
        index=idx,
    )
    res = evaluate_obos_oversold_entry(
        df, spy_ret_126=0.05, monthly_info={"grade": "A_M3", "label": "A级"}, o1_size_scale=0.60
    )
    assert res is not None
    assert res["signal_group"] == "buy_obos_oversold"
    assert res["size_scale"] == 0.6

    slot_budget, _, _ = evaluate_holdings_and_replacements(
        open_positions=[],
        df_map={},
        constituents={},
        sector_risk={"sectors": {}},
        spy_ret_20d=0.0,
        candidates=[],
        macro_regime="bull",
        temp_ctx={"sentiment_temp": 50.0, "replacement_spread_threshold": 15.0},
        slot_caps={"bull": 6, "neutral": 5, "bear": 4},
    )
    assert slot_budget["max_positions"] == 6


def test_champion_v2_config_stop_and_idle_routing():
    import numpy as np
    import pandas as pd
    from app.core.monthly_trend_engine import (
        build_monthly_trend_chart_overlay,
        evaluate_obos_oversold_entry,
    )
    from app.schemas.models import ChampionTracksConfig

    cfg = ChampionTracksConfig()
    assert cfg.require_ma50_gt_ma200 is True
    assert cfg.rs_top_pct == 0.15
    assert cfg.stop_atr_mult == 3.0
    assert cfg.enable_breakeven_stop is False
    assert cfg.idle_cash_mode == "spy_bull_only"

    idx = pd.date_range("2025-01-01", periods=80, freq="B")
    prices = np.concatenate([
        np.linspace(150.0, 160.0, 35),
        np.linspace(158.0, 100.0, 42),
        np.array([100.0, 100.0, 136.0]),
    ])
    df = pd.DataFrame(
        {
            "open": prices * 0.995,
            "high": prices * 1.01,
            "low": prices * 0.99,
            "close": prices,
            "volume": np.full(80, 3_000_000.0),
        },
        index=idx,
    )
    res_3atr = evaluate_obos_oversold_entry(
        df,
        spy_ret_126=0.05,
        monthly_info={"grade": "A_M3", "label": "A级"},
        o1_size_scale=0.60,
        stop_atr_mult=3.0,
        enable_breakeven_stop=False,
    )
    res_2atr = evaluate_obos_oversold_entry(
        df,
        spy_ret_126=0.05,
        monthly_info={"grade": "A_M3", "label": "A级"},
        o1_size_scale=0.60,
        stop_atr_mult=2.0,
        enable_breakeven_stop=True,
    )
    assert res_3atr is not None and res_2atr is not None
    assert res_3atr["stop_atr_mult"] == 3.0
    assert res_3atr["breakeven_enabled"] is False
    assert res_3atr["initial_stop_price"] < res_2atr["initial_stop_price"]

    # Overlay respects stop_atr_mult and enable_breakeven_stop=False without error
    overlay = build_monthly_trend_chart_overlay(
        df, allow_m4=True, enable_b1_o1=True, stop_atr_mult=3.0, enable_breakeven_stop=False
    )
    assert isinstance(overlay, dict)


def test_lifecycle_trend_position_skips_breakeven_when_disabled():
    from app.core.intraday_timing import evaluate_position_lifecycle
    from app.schemas.models import AssetMetadata, IntradayTimingConfig, PositionState

    pos = PositionState(
        symbol="NVDA",
        asset_type="stock",
        qty=100,
        base_qty=100,
        avg_entry_price=100.0,
        current_price=125.0,
        initial_stop_price=90.0,
        current_stop_price=90.0,
        one_r=10.0,
        unrealized_pnl=2500.0,
        unrealized_r=2.5,
        highest_price_since_entry=125.0,
        entry_date="2026-10-01",
        stage="initial",
        strategy_style="monthly_macd_trend",
    )
    meta = AssetMetadata(
        symbol="NVDA",
        asset_type="stock",
        name="NVIDIA",
        sector="Technology",
        market_cap_usd=3e12,
        avg_daily_volume_20d=40_000_000.0,
        avg_dollar_volume_20d=4e9,
        last_close=125.0,
    )
    timing_cfg = IntradayTimingConfig(trend_breakeven_trigger_r=2.0, trend_exit_on_ma20_cross_50=True)

    # 1. Default Champion v2 (enable_trend_breakeven=False): +2.5R must NOT move stop to breakeven
    res_no_be = evaluate_position_lifecycle(
        pos=pos,
        current_price=125.0,
        daily_atr=3.0,
        metadata=meta,
        timing_cfg=timing_cfg,
        ma20=120.0,
        ma50=110.0,
        enable_trend_breakeven=False,
    )
    assert res_no_be["actions"] == []
    assert res_no_be["position"].current_stop_price == 90.0
    assert res_no_be["position"].stage == "initial"

    # 2. Death cross MA20 < MA50 still triggers close_all
    res_dc = evaluate_position_lifecycle(
        pos=pos,
        current_price=125.0,
        daily_atr=3.0,
        metadata=meta,
        timing_cfg=timing_cfg,
        ma20=108.0,
        ma50=110.0,
        enable_trend_breakeven=False,
    )
    assert len(res_dc["actions"]) == 1
    assert res_dc["actions"][0]["action"] == "close_all"

    # 3. Legacy mode (enable_trend_breakeven=True): +2.5R moves stop up to entry price
    res_be = evaluate_position_lifecycle(
        pos=pos,
        current_price=125.0,
        daily_atr=3.0,
        metadata=meta,
        timing_cfg=timing_cfg,
        ma20=120.0,
        ma50=110.0,
        enable_trend_breakeven=True,
    )
    assert len(res_be["actions"]) == 1
    assert res_be["actions"][0]["action"] == "update_stop"
    assert res_be["actions"][0]["stop_price"] == 100.0


def test_monthly_macd_trend_partial_tp8_switch():
    """Verify configurable TP8 partial take-profit switch (+2R sell 1/3 + move stop to BE)."""
    from app.core.intraday_timing import evaluate_position_lifecycle

    pos = PositionState(
        symbol="MSFT",
        asset_type="stock",
        qty=30,
        base_qty=30,
        avg_entry_price=100.0,
        current_price=122.0,
        highest_price_since_entry=122.0,
        initial_stop_price=90.0,
        current_stop_price=90.0,
        one_r=10.0,
        unrealized_pnl=660.0,
        unrealized_r=2.2,
        stage="initial",
        strategy_style="monthly_macd_trend",
        entry_date="2026-10-01",
    )
    meta = AssetMetadata(
        symbol="MSFT",
        name="Microsoft Corp",
        asset_type="stock",
        market_cap_usd=3e12,
        avg_daily_volume_20d=30_000_000.0,
        avg_dollar_volume_20d=3e9,
        last_close=122.0,
    )
    timing_cfg = IntradayTimingConfig(trend_breakeven_trigger_r=2.0, trend_exit_on_ma20_cross_50=True)

    # 1. Switch OFF -> no scale_out and no breakeven move
    res_off = evaluate_position_lifecycle(
        pos=pos,
        current_price=122.0,
        daily_atr=3.0,
        metadata=meta,
        timing_cfg=timing_cfg,
        ma20=118.0,
        ma50=110.0,
        enable_trend_partial_tp=False,
    )
    assert res_off["actions"] == []
    assert res_off["position"].stage == "initial"
    assert res_off["position"].current_stop_price == 90.0

    # 2. Switch ON (TP8: +2R sell 1/3 + move BE) -> scale_out(10) + update_stop(100.0), stage -> scaled_trailing
    res_on = evaluate_position_lifecycle(
        pos=pos,
        current_price=122.0,
        daily_atr=3.0,
        metadata=meta,
        timing_cfg=timing_cfg,
        ma20=118.0,
        ma50=110.0,
        enable_trend_partial_tp=True,
        trend_partial_tp_trigger_r=2.0,
        trend_partial_tp_fraction=0.333,
        trend_partial_tp_move_be=True,
    )
    actions = res_on["actions"]
    assert len(actions) == 2
    assert actions[0]["action"] == "scale_out"
    assert actions[0]["qty"] == 10
    assert actions[1]["action"] == "update_stop"
    assert actions[1]["stop_price"] == 100.0
    assert res_on["position"].stage == "scaled_trailing"
    assert res_on["position"].current_stop_price == 100.0

    # 3. Idempotent once stage == scaled_trailing: calling again at +2.5R does NOT re-trigger scale_out
    pos_after = res_on["position"].model_copy(update={"qty": 20})
    res_again = evaluate_position_lifecycle(
        pos=pos_after,
        current_price=125.0,
        daily_atr=3.0,
        metadata=meta,
        timing_cfg=timing_cfg,
        ma20=119.0,
        ma50=110.0,
        enable_trend_partial_tp=True,
        trend_partial_tp_trigger_r=2.0,
        trend_partial_tp_fraction=0.333,
        trend_partial_tp_move_be=True,
    )
    assert res_again["actions"] == []

    # 4. With move_be=False -> only scale_out(10), stop stays at 90.0
    res_no_be = evaluate_position_lifecycle(
        pos=pos,
        current_price=122.0,
        daily_atr=3.0,
        metadata=meta,
        timing_cfg=timing_cfg,
        ma20=118.0,
        ma50=110.0,
        enable_trend_partial_tp=True,
        trend_partial_tp_trigger_r=2.0,
        trend_partial_tp_fraction=0.333,
        trend_partial_tp_move_be=False,
    )
    assert len(res_no_be["actions"]) == 1
    assert res_no_be["actions"][0]["action"] == "scale_out"
    assert res_no_be["actions"][0]["qty"] == 10
    assert res_no_be["position"].current_stop_price == 90.0









