from fastapi.testclient import TestClient

from app.main import create_app


def test_api_config_hot_update_scan_backtest_and_execution(tmp_path):
    app = create_app(
        config_path=tmp_path / "strategy_config.yaml",
        db_path=tmp_path / "test.db",
        cache_dir=tmp_path / "cache",
        data_mode="synthetic",
        custom_indicators_dir=tmp_path / "custom_inds",
    )
    client = TestClient(app)

    assert client.get("/api/health").status_code == 200

    # 1. GET & PUT /api/config dynamically updating stock/ETF universe and thresholds
    cfg = client.get("/api/config").json()
    cfg["universe"]["stocks"] = ["AAPL", "MSFT", "NVDA"]
    cfg["universe"]["etfs"] = ["SPY", "QQQ"]
    cfg["pattern_matching"]["min_win_rate"] = 0.45
    cfg["pattern_matching"]["min_expected_return"] = 0.0
    cfg["indicator_filters"]["min_adx"] = 5.0
    cfg["indicator_filters"]["min_volume_ratio"] = 0.2
    cfg["intraday_timing"]["timeframe"] = "15m"
    put_resp = client.put("/api/config", json=cfg)
    assert put_resp.status_code == 200
    assert put_resp.json()["universe"]["stocks"] == ["AAPL", "MSFT", "NVDA"]

    # 2. Trigger full scan
    scan_resp = client.post("/api/runs/scan")
    assert scan_resp.status_code == 200
    summary = scan_resp.json()
    assert summary["universe_total"] == 5
    assert summary["liquidity_passed"] == 5
    assert summary["details"]["data_updated_at"]
    assert len(summary["details"]["latest_market_date"]) == 10
    assert summary["details"]["force_refreshed"] is True

    # 3. Similarity & pullback endpoints
    sim_resp = client.get("/api/similarity/AAPL")
    assert sim_resp.status_code == 200
    assert len(sim_resp.json()["matches"]) > 0

    pb_resp = client.post("/api/rules/evaluate-pullback/AAPL")
    assert pb_resp.status_code == 200
    assert "pullback_report" in pb_resp.json()

    # 4. Walk-forward strategy backtest
    bt_resp = client.post("/api/runs/backtest?test_bars=150")
    assert bt_resp.status_code == 200
    assert len(bt_resp.json()["equity_curve"]) == 150

    # 5. Circuit breaker toggle
    cb_resp = client.post("/api/risk/circuit-breaker", json={"halted": True})
    assert cb_resp.status_code == 200
    assert cb_resp.json()["circuit_breaker_level"] == "manual_halt"

    # 6. Major US indices, multi-timeframe candles & ticker autocomplete search
    idx_resp = client.get("/api/market/indices")
    assert idx_resp.status_code == 200
    assert len(idx_resp.json()["indices"]) == 3

    for iv in ("15m", "1H", "1D", "1W", "1M"):
        c_resp = client.get(f"/api/market/candles/NVDA?interval={iv}")
        assert c_resp.status_code == 200
        body = c_resp.json()
        assert body["name"] == "NVIDIA Corp."
        assert len(body["candles"]) > 10
        if iv == "1D":
            assert "ma50" in body["candles"][-1]
            assert body.get("monthly_trend_overlay") is not None
            assert body["monthly_trend_overlay"]["enabled"] is True

    s_resp = client.get("/api/market/search?q=Nvid")
    assert s_resp.status_code == 200
    assert any(item["symbol"] == "NVDA" for item in s_resp.json()["results"])

    # 7. Custom indicator AST security guard, save & plot preview
    bad_ind = client.post(
        "/api/indicators/custom",
        json={"id": "evil", "name": "Evil", "code": "import os\ndef compute(df): return {'signal':'buy'}"},
    )
    assert bad_ind.status_code == 400

    good_code = (
        "def compute(df):\n"
        "    dif = EMA(CLOSE, 5) - EMA(CLOSE, 20)\n"
        "    return {'signal': 'buy', 'reason': 'ok', 'metrics': {'dif': float(dif.iloc[-1])}, "
        "'plots': [{'name': 'DIF', 'type': 'line', 'color': '#38bdf8', 'values': dif}]}\n"
    )
    save_ind = client.post(
        "/api/indicators/custom",
        json={"id": "my_fast_dif", "name": "My Fast DIF", "code": good_code},
    )
    assert save_ind.status_code == 200

    prev_resp = client.post(
        "/api/indicators/custom/preview",
        json={"symbol": "NVDA", "interval": "1D", "indicator_id": "my_fast_dif"},
    )
    assert prev_resp.status_code == 200
    assert prev_resp.json()["signal"] == "buy"
    assert len(prev_resp.json()["plots"][0]["values"]) == len(prev_resp.json()["times"])

    # 8. Candidate pool combinatorial screener (>= $5B + dynamic rules + 4 agents + custom indicator)
    cand_resp = client.post(
        "/api/candidates/screen",
        json={
            "scope": "current_universe",
            "min_market_cap_b": 5.0,
            "require_above_ema50": False,
            "required_rule_ids": [],
            "min_trend_score": -5.0,
            "min_value_score": -5.0,
            "min_event_score": -5.0,
            "min_risk_score": -5.0,
            "min_composite_score": -5.0,
            "exclude_vetoed": False,
            "required_custom_indicator_ids": ["my_fast_dif"],
        },
    )
    assert cand_resp.status_code == 200
    assert cand_resp.json()["matched_count"] >= 1
    assert client.get("/api/candidates/latest").json()["result"]["matched_count"] >= 1

    # 9. On-demand manual single-stock 4-Agent evaluation
    eval_resp = client.post("/api/agents/evaluate/AAPL")
    assert eval_resp.status_code == 200
    eval_body = eval_resp.json()
    assert eval_body["decision"]["symbol"] == "AAPL"
    assert len(eval_body["decision"]["verdicts"]) == 4


def test_intel_feed_strict_relevance_filter_for_ambiguous_ticker_dis():
    from app.core.intel_feed import _extract_brand_aliases, _is_relevant_to_symbol

    en_names, zh_names = _extract_brand_aliases("DIS", "Walt Disney Company (The)")
    assert _is_relevant_to_symbol("Disney and WWE team up for box-office warm-up (DIS)", "", "DIS", en_names, zh_names)
    assert _is_relevant_to_symbol("迪士尼最新财报流媒体扭亏为盈", "", "DIS", en_names, zh_names)

    # All exact false positives from screenshot must be strictly rejected
    assert not _is_relevant_to_symbol(
        "回复@A9星人：华为磁电盘（MED）核心工作原理深度解析(MED, Magneto-Electric Dis...",
        "",
        "DIS",
        en_names,
        zh_names,
    )
    assert not _is_relevant_to_symbol(
        "ISHARES PLC CORE FTSE100 UCITS ETF GBP DIS将于2026年12月17日除权除息",
        "",
        "DIS",
        en_names,
        zh_names,
    )
    assert not _is_relevant_to_symbol(
        "大摩：SpaceX与特斯拉未来或更统一，维持SpaceX目标价300美元",
        "",
        "DIS",
        en_names,
        zh_names,
    )
    assert not _is_relevant_to_symbol(
        "Why did #stock #market fall today? #Sensex crashes 1,484 points",
        "",
        "DIS",
        en_names,
        zh_names,
    )
    assert not _is_relevant_to_symbol(
        "Catalyst watch: Anthropic, G-20 deals, quadruple witching day, and 'Dunesday'",
        "",
        "DIS",
        en_names,
        zh_names,
    )


def test_scan_with_open_position_and_corrupt_parquet_recovery(tmp_path):
    app = create_app(
        config_path=tmp_path / "strategy_config.yaml",
        db_path=tmp_path / "test.db",
        cache_dir=tmp_path / "cache",
        data_mode="synthetic",
        custom_indicators_dir=tmp_path / "custom_inds",
    )
    client = TestClient(app)

    cfg = client.get("/api/config").json()
    cfg["universe"]["stocks"] = ["AAPL", "MSFT"]
    cfg["universe"]["etfs"] = ["SPY"]
    client.put("/api/config", json=cfg)

    # Create an open position in broker (previously triggered DataFrame truth-value error during scan)
    risk_cfg = app.state.config_manager.load().risk_execution
    app.state.broker.submit_entry_order("AAPL", "stock", 10, 150.0, 140.0, risk_cfg)

    # Write a corrupted parquet file to verify self-healing recovery
    corrupt_path = (tmp_path / "cache") / "SPY_1d_5y.parquet"
    corrupt_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_path.write_bytes(b"corrupted-parquet-header")

    scan_resp = client.post("/api/runs/scan")
    assert scan_resp.status_code == 200
    assert scan_resp.json()["universe_total"] == 3
    assert len(app.state.data_loader.load_daily_ohlcv("SPY", years=5)) >= 200


def test_incremental_daily_merge_and_split_guard():
    import pandas as pd
    from app.core.data_loader import MarketDataLoader

    idx1 = pd.date_range("2026-12-01", periods=5, freq="B")
    ex = pd.DataFrame(
        {"open": 100.0, "high": 101.0, "low": 99.0, "close": [100.0, 101.0, 102.0, 103.0, 104.0], "volume": 1e6},
        index=idx1,
    )
    idx2 = pd.date_range("2026-12-04", periods=4, freq="B")
    dl = pd.DataFrame(
        {"open": 103.0, "high": 106.0, "low": 102.0, "close": [103.0, 104.0, 105.0, 106.0], "volume": 1e6},
        index=idx2,
    )
    merged = MarketDataLoader._merge_incremental_daily(ex, dl)
    assert merged is not None
    assert len(merged) == 7
    assert float(merged["close"].iloc[-1]) == 106.0

    # 2:1 stock split on overlapping bar must return None to trigger full re-fetch
    split_dl = dl.copy()
    split_dl["close"] = split_dl["close"] * 0.5
    assert MarketDataLoader._merge_incremental_daily(ex, split_dl) is None


def test_watchlist_positions_include_pnl_pct_and_weights(tmp_path):
    app = create_app(
        config_path=tmp_path / "strategy_config.yaml",
        db_path=tmp_path / "test.db",
        cache_dir=tmp_path / "cache",
        data_mode="synthetic",
        custom_indicators_dir=tmp_path / "custom_inds",
    )
    client = TestClient(app)
    risk_cfg = app.state.config_manager.load().risk_execution

    # Open two positions: AAPL (100 shares @ $100) and MSFT (50 shares @ $200)
    app.state.broker.submit_entry_order("AAPL", "stock", 100, 100.0, 95.0, risk_cfg)
    app.state.broker.submit_entry_order("MSFT", "stock", 50, 200.0, 190.0, risk_cfg)

    # Mark AAPL +10% ($110) and MSFT -5% ($190)
    aapl = app.state.db.get_position("AAPL")
    aapl["current_price"] = 110.0
    aapl["unrealized_pnl"] = 1000.0
    app.state.db.save_position(aapl)

    msft = app.state.db.get_position("MSFT")
    msft["current_price"] = 190.0
    msft["unrealized_pnl"] = -500.0
    app.state.db.save_position(msft)

    resp = client.get("/api/execution/watchlist")
    assert resp.status_code == 200
    data = resp.json()
    equity = data["risk"]["equity"]
    # Initial cash 100_000 - 10_000 - 10_000 = 80_000; holdings = 11_000 + 9_500 = 20_500; equity = 100_500
    assert equity == 100500.0

    by_sym = {p["symbol"]: p for p in data["positions"]}
    assert by_sym["AAPL"]["market_value"] == 11000.0
    assert by_sym["AAPL"]["unrealized_pnl_pct"] == 0.1
    assert by_sym["AAPL"]["portfolio_weight_pct"] == round(11000.0 / 100500.0, 4)
    assert by_sym["AAPL"]["holdings_weight_pct"] == round(11000.0 / 20500.0, 4)

    assert by_sym["MSFT"]["market_value"] == 9500.0
    assert by_sym["MSFT"]["unrealized_pnl_pct"] == -0.05
    assert by_sym["MSFT"]["portfolio_weight_pct"] == round(9500.0 / 100500.0, 4)
    assert by_sym["MSFT"]["holdings_weight_pct"] == round(9500.0 / 20500.0, 4)


def test_etf_auto_execute_writes_reasons_and_journal(tmp_path):
    app = create_app(
        config_path=tmp_path / "strategy_config.yaml",
        db_path=tmp_path / "test_etf_auto.db",
        cache_dir=tmp_path / "cache",
        data_mode="synthetic",
        custom_indicators_dir=tmp_path / "custom_inds",
    )
    client = TestClient(app)

    resp = client.post(
        "/api/etf-sleeve/auto-execute",
        json={"sync_to_alpaca": False, "sides": ["buy", "sell"], "reset_ledger_first": True},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["executed"]) > 0
    for ord_rec in body["executed"]:
        assert ord_rec.get("reason")
        assert ord_rec.get("market_temp_snapshot") is not None

    journal_path = tmp_path / "etf_trade_journal.md"
    assert journal_path.exists()
    assert "买入/卖出理由" in journal_path.read_text(encoding="utf-8")


def test_monthly_trend_scan_and_sync_universe_e2e(tmp_path):
    app = create_app(
        config_path=tmp_path / "strategy_config.yaml",
        db_path=tmp_path / "test_mt.db",
        cache_dir=tmp_path / "cache",
        data_mode="synthetic",
        custom_indicators_dir=tmp_path / "custom_inds",
    )
    client = TestClient(app)

    scan_resp = client.post(
        "/api/monthly-trend/scan",
        json={"lookback_days": 10, "allow_m4": True, "auto_sync_pool": True},
    )
    assert scan_resp.status_code == 200
    data = scan_resp.json()
    assert "scan" in data and "spy_above_ma200" in data["scan"]
    sc = data["scan"]
    for key in (
        "good_stocks",
        "good_stocks_count",
        "buy_delayed_pullback",
        "buy_bb_breakout",
        "buy_obos_oversold",
        "buy_golden_cross",
        "watch_overheated",
        "m4_blocked_by_bear_market",
        "macro_regime",
        "allowed_tracks",
        "regime_scale",
        "effective_max_exposure_pct",
        "market_risk",
        "sector_risk",
        "idle_cash_summary",
    ):
        assert key in sc
    assert sc["macro_regime"] in ("bull", "neutral", "bear")
    assert sc["market_risk"]["level"] in ("low", "elevated", "high")
    assert data["universe_sync"] is not None
    assert data["universe_sync"]["total_stocks"] > 0

    latest_resp = client.get("/api/monthly-trend/latest")
    assert latest_resp.status_code == 200
    assert latest_resp.json()["scan"] is not None

    # Verify enqueuing a 1D monthly-trend signal works end-to-end and appears in watchlist
    seeded_scan = dict(sc)
    seeded_scan["matches"] = [
        {
            "symbol": "LH",
            "close": 380.0,
            "initial_stop_price": 365.0,
            "one_r": 15.0,
            "breakeven_trigger_price": 410.0,
            "size_scale": 1.0,
            "regime_scale": 0.5,
            "monthly_label": "A级(M3标准多头)",
            "cross_date": "2026-10-29",
            "tier_label": "过热后回踩企稳(🏆冠军买点)",
            "signal_group": "buy_delayed_pullback",
            "agent_composite_score": 1.5,
        }
    ]
    app.state.db.save_kv("latest_monthly_trend_scan", seeded_scan)

    enq_resp = client.post("/api/monthly-trend/enqueue-signal/LH")
    assert enq_resp.status_code == 200
    sig = enq_resp.json()["signal"]
    assert sig["timeframe"] == "1D"
    assert sig["strategy_style"] == "monthly_macd_trend"
    assert sig["status"] == "pending_approval"

    wl_resp = client.get("/api/execution/watchlist")
    assert wl_resp.status_code == 200
    wl_data = wl_resp.json()
    assert any(s["id"] == sig["id"] and s["symbol"] == "LH" for s in wl_data["signals"])
    assert "dual_sleeve_summary" in wl_data
    ds = wl_data["dual_sleeve_summary"]
    assert "stock_sleeve" in ds and "etf_sleeve" in ds and "overall_risk" in ds


def test_watchlist_dual_sleeve_summary_separates_stock_and_defensive_etf(tmp_path):
    app = create_app(
        config_path=tmp_path / "strategy_config.yaml",
        db_path=tmp_path / "test.db",
        cache_dir=tmp_path / "cache",
        data_mode="synthetic",
        custom_indicators_dir=tmp_path / "custom_inds",
    )
    client = TestClient(app)

    risk_cfg = app.state.config_manager.load().risk_execution
    app.state.broker.submit_entry_order("META", "stock", 20, 520.0, 480.0, risk_cfg)
    app.state.broker.submit_entry_order("IEF", "etf", 100, 92.0, 88.0, risk_cfg)

    wl_resp = client.get("/api/execution/watchlist")
    assert wl_resp.status_code == 200
    data = wl_resp.json()
    ds = data["dual_sleeve_summary"]
    assert ds["stock_sleeve"]["count"] == 1
    assert ds["stock_sleeve"]["market_value"] == 10400.0
    assert ds["etf_sleeve"]["count"] == 1
    assert ds["etf_sleeve"]["defensive_etf_value"] == 9200.0
    assert ds["etf_sleeve"]["equity_etf_value"] == 0.0
    assert ds["net_equity_exposure_pct"] < ds["total_exposure_pct"]
    assert ds["overall_risk"]["level"] in {"low", "moderate", "elevated", "high"}


def test_enqueue_signal_prevents_duplicates_and_deduplicates_legacy_rows(tmp_path):
    app = create_app(
        config_path=tmp_path / "strategy_config.yaml",
        db_path=tmp_path / "test.db",
        cache_dir=tmp_path / "cache",
        data_mode="synthetic",
        custom_indicators_dir=tmp_path / "custom_inds",
    )
    client = TestClient(app)

    # Seed a monthly-trend scan match for LH and VLO
    seeded_scan = {
        "effective_max_exposure_pct": 0.70,
        "regime_scale": 1.0,
        "spy_above_ma200": True,
        "matches": [
            {
                "symbol": "LH",
                "close": 380.0,
                "initial_stop_price": 365.0,
                "one_r": 15.0,
                "breakeven_trigger_price": 410.0,
                "size_scale": 1.0,
                "regime_scale": 1.0,
                "monthly_label": "A级(M3标准多头)",
                "cross_date": "2026-10-29",
                "tier_label": "过热后回踩企稳(🏆冠军买点)",
                "signal_group": "buy_delayed_pullback",
                "agent_composite_score": 1.5,
            },
            {
                "symbol": "VLO",
                "close": 140.0,
                "initial_stop_price": 130.0,
                "one_r": 10.0,
                "breakeven_trigger_price": 160.0,
                "size_scale": 1.0,
                "regime_scale": 1.0,
                "monthly_label": "A级(M3标准多头)",
                "cross_date": "2026-10-29",
                "tier_label": "过热后回踩企稳(🏆冠军买点)",
                "signal_group": "buy_delayed_pullback",
                "agent_composite_score": 1.4,
            },
        ],
    }
    app.state.db.save_kv("latest_monthly_trend_scan", seeded_scan)

    # 1. First enqueue succeeds; second enqueue returns 409 and watchlist stays at 1 pending LH
    enq1 = client.post("/api/monthly-trend/enqueue-signal/LH")
    assert enq1.status_code == 200
    lh_sig_id = enq1.json()["signal"]["id"]

    enq2 = client.post("/api/monthly-trend/enqueue-signal/LH")
    assert enq2.status_code == 409

    wl1 = client.get("/api/execution/watchlist").json()
    lh_pending = [s for s in wl1["signals"] if s["symbol"] == "LH" and s["status"] == "pending_approval"]
    assert len(lh_pending) == 1

    # 2. Approve LH -> 200; re-approving -> 400; enqueueing LH while holding LH -> 409
    app1 = client.post(f"/api/execution/approve/{lh_sig_id}")
    assert app1.status_code == 200

    app2 = client.post(f"/api/execution/approve/{lh_sig_id}")
    assert app2.status_code == 400

    enq_held = client.post("/api/monthly-trend/enqueue-signal/LH")
    assert enq_held.status_code == 409

    # 3. Rejecting VLO and attempting to approve it -> 400
    vlo_enq = client.post("/api/monthly-trend/enqueue-signal/VLO")
    assert vlo_enq.status_code == 200
    vlo_sig_id = vlo_enq.json()["signal"]["id"]

    rej_resp = client.post(f"/api/execution/reject/{vlo_sig_id}")
    assert rej_resp.status_code == 200
    app_rej = client.post(f"/api/execution/approve/{vlo_sig_id}")
    assert app_rej.status_code == 400

    # 4. Legacy duplicate pending_approval rows in DB are deduplicated while executed rows remain untouched
    base_sig = {
        "run_id": "monthly_trend",
        "symbol": "ZBRA",
        "asset_type": "stock",
        "timeframe": "1D",
        "signal_type": "pullback_ema",
        "entry_price": 328.36,
        "initial_stop_price": 304.85,
        "one_r": 23.51,
        "breakeven_trigger_price": 375.38,
        "scale_out_price": 398.89,
        "suggested_shares": 64,
        "position_value": 21015.04,
        "risk_amount": 1504.64,
        "composite_score": 1.5,
        "win_rate_10d": 0.0,
        "status": "pending_approval",
        "notes": "dup test",
        "strategy_style": "monthly_macd_trend",
    }
    app.state.db.save_signal({**base_sig, "id": "mt-zbra-old", "detected_at": "2026-12-18T19:42:12+00:00"})
    app.state.db.save_signal({**base_sig, "id": "mt-zbra-new", "detected_at": "2026-12-18T19:47:02+00:00"})
    removed = app.state.db.deduplicate_pending_signals()
    assert removed == 1

    all_sigs = app.state.db.list_signals(limit=50)
    zbra_pending = [s for s in all_sigs if s["symbol"] == "ZBRA" and s["status"] == "pending_approval"]
    assert len(zbra_pending) == 1
    assert zbra_pending[0]["id"] == "mt-zbra-new"
    assert any(s["id"] == lh_sig_id and s["status"] == "executed" for s in all_sigs)

    # 5. Running full scan twice in a row produces at most 1 pending_approval signal per symbol
    cfg = client.get("/api/config").json()
    cfg["universe"]["stocks"] = ["AAPL", "MSFT"]
    cfg["universe"]["etfs"] = ["SPY"]
    cfg["pattern_matching"]["min_win_rate"] = 0.45
    cfg["pattern_matching"]["min_expected_return"] = 0.0
    cfg["indicator_filters"]["min_adx"] = 5.0
    cfg["indicator_filters"]["min_volume_ratio"] = 0.2
    cfg["agent_council"]["min_composite_score"] = 0.0
    cfg["agent_council"]["min_bullish_agents"] = 1
    assert client.put("/api/config", json=cfg).status_code == 200

    assert client.post("/api/runs/scan").status_code == 200
    assert client.post("/api/runs/scan").status_code == 200
    wl_after_scans = client.get("/api/execution/watchlist").json()
    pending_syms = [s["symbol"] for s in wl_after_scans["signals"] if s["status"] == "pending_approval"]
    assert len(pending_syms) == len(set(pending_syms))
