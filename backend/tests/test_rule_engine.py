from app.core.data_loader import generate_synthetic_daily_ohlcv
from app.core.indicators import build_technical_snapshot
from app.core.intraday_timing import evaluate_position_lifecycle
from app.core.rule_engine import (
    discover_strategy_plugins,
    evaluate_position_rules,
    evaluate_pullback_to_ma20_probability,
)
from app.schemas.models import (
    AssetMetadata,
    DynamicRuleDefinition,
    DynamicRulesConfig,
    IndicatorFiltersConfig,
    IntradayTimingConfig,
    PositionState,
    PyramidingConfig,
    RuleCondition,
)


def test_declarative_ma20_ma60_extend_hold_exempts_max_hold_but_never_hard_stop():
    df = generate_synthetic_daily_ohlcv("AAPL", bars=300)
    snap = build_technical_snapshot("AAPL", df, IndicatorFiltersConfig())
    # Force bullish MA20 > MA60 & close > MA20
    snap = snap.model_copy(update={"ma20": 210.0, "ma60": 195.0, "close": 215.0, "dist_to_ma20_pct": 0.0238})

    rules_cfg = DynamicRulesConfig(
        rules=[
            DynamicRuleDefinition(
                id="ma20_ma60_bullish_hold",
                name="MA20/MA60 多头续持",
                enabled=True,
                stage="position_management",
                conditions=[
                    RuleCondition(left="ma20", op=">", right="ma60"),
                    RuleCondition(left="close", op=">", right="ma20"),
                ],
                action="extend_hold",
            )
        ]
    )
    summary = evaluate_position_rules("AAPL", df, snap, rules_cfg)
    assert summary.extend_hold_active is True

    # Max hold day (35 >= 30) is exempted when extend_hold_active=True
    timing = IntradayTimingConfig(max_hold_days=30)
    meta = AssetMetadata(symbol="AAPL", asset_type="stock", days_to_earnings=25)
    pos = PositionState(
        symbol="AAPL",
        qty=100,
        base_qty=100,
        avg_entry_price=190.0,
        current_price=215.0,
        initial_stop_price=180.0,
        current_stop_price=200.0,
        one_r=10.0,
        unrealized_pnl=2500.0,
        unrealized_r=2.5,
        stage="scaled_trailing",
        highest_price_since_entry=218.0,
        entry_date="2026-10-01",
        hold_days=35,
    )
    r_hold = evaluate_position_lifecycle(
        pos, current_price=215.0, daily_atr=4.0, metadata=meta, timing_cfg=timing, extend_hold_active=True
    )
    assert not any(a["action"] == "close_all" for a in r_hold["actions"])

    # Hard stop STILL triggers even when extend_hold_active=True!
    r_stop = evaluate_position_lifecycle(
        pos, current_price=199.0, daily_atr=4.0, metadata=meta, timing_cfg=timing, extend_hold_active=True
    )
    assert any(a["action"] == "close_all" and "止损" in a["reason"] for a in r_stop["actions"])


def test_pullback_to_ma20_probability_is_causal_and_bounded():
    df_orig = generate_synthetic_daily_ohlcv("MSFT", bars=600)
    df_mut = df_orig.copy()
    as_of_idx = 480
    df_mut.iloc[as_of_idx + 1 :, df_mut.columns.get_loc("close")] *= 0.2

    snap = build_technical_snapshot("MSFT", df_orig.iloc[: as_of_idx + 1], IndicatorFiltersConfig())
    rep1 = evaluate_pullback_to_ma20_probability("MSFT", df_orig, snap, agent_composite_score=4.5, as_of_idx=as_of_idx)
    rep2 = evaluate_pullback_to_ma20_probability("MSFT", df_mut, snap, agent_composite_score=4.5, as_of_idx=as_of_idx)

    assert rep1.sample_count == rep2.sample_count
    assert rep1.add_probability_base == rep2.add_probability_base
    assert abs(rep1.agent_adjustment) <= 0.05
    assert abs(rep1.volume_adjustment) <= 0.05
    assert abs((rep1.add_probability_adjusted + rep1.take_profit_probability_adjusted) - 1.0) < 1e-4


def test_pyramiding_guardrails_and_plugin_discovery():
    plugins = discover_strategy_plugins()
    assert any(p["plugin_id"] == "ma20_ma60_trend_plugin" for p in plugins)

    df = generate_synthetic_daily_ohlcv("NVDA", bars=500)
    snap = build_technical_snapshot("NVDA", df, IndicatorFiltersConfig()).model_copy(
        update={"ma20": 135.0, "ma60": 120.0, "close": 135.5, "dist_to_ma20_pct": 0.0037}
    )
    rules_cfg = DynamicRulesConfig(
        pyramiding=PyramidingConfig(min_unrealized_r=1.0, max_adds_per_position=1, max_add_fraction_of_base=0.5),
        rules=[
            DynamicRuleDefinition(
                id="pullback_ma20_decision",
                name="回踩20日线评估",
                enabled=True,
                stage="position_management",
                conditions=[
                    RuleCondition(left="ma20", op=">", right="ma60"),
                    RuleCondition(left="dist_to_ma20_pct", op="between", right=[-0.015, 0.015]),
                ],
                action="evaluate_pullback_probability",
            )
        ],
    )
    # Position with < +1R profit must be blocked from pyramiding
    low_r_pos = PositionState(
        symbol="NVDA",
        qty=50,
        base_qty=50,
        avg_entry_price=133.0,
        current_price=135.5,
        initial_stop_price=125.0,
        current_stop_price=125.0,
        one_r=8.0,
        unrealized_pnl=125.0,
        unrealized_r=0.31,
        highest_price_since_entry=138.0,
        entry_date="2026-11-01",
    )
    res = evaluate_position_rules("NVDA", df, snap, rules_cfg, position=low_r_pos)
    assert res.pullback_report is not None
    assert res.pyramiding_eligible is False


def test_ma20_cross_above_and_cross_below_ma50_rules():
    from app.core.rule_engine import evaluate_rule_list

    df = generate_synthetic_daily_ohlcv("AAPL", bars=250)
    base_snap = build_technical_snapshot("AAPL", df, IndicatorFiltersConfig())
    assert base_snap.ma50 > 0 and base_snap.ma200 > 0

    rule_up = DynamicRuleDefinition(
        id="ma20_up_ma50",
        name="MA20 上穿 MA50",
        enabled=True,
        stage="position_management",
        conditions=[RuleCondition(left="ma20", op="cross_above", right="ma50")],
        action="extend_hold",
    )
    rule_dn = DynamicRuleDefinition(
        id="ma20_dn_ma50",
        name="MA20 下穿 MA50",
        enabled=True,
        stage="position_management",
        conditions=[RuleCondition(left="ma20", op="cross_below", right="ma50")],
        action="exit_position",
    )

    cross_up_snap = base_snap.model_copy(
        update={"prev_ma20": 99.0, "prev_ma50": 100.0, "ma20": 101.0, "ma50": 100.0}
    )
    matched_up = evaluate_rule_list([rule_up, rule_dn], cross_up_snap)
    assert [r.id for r in matched_up] == ["ma20_up_ma50"]

    cross_dn_snap = base_snap.model_copy(
        update={"prev_ma20": 101.0, "prev_ma50": 100.0, "ma20": 99.0, "ma50": 100.0}
    )
    matched_dn = evaluate_rule_list([rule_up, rule_dn], cross_dn_snap)
    assert [r.id for r in matched_dn] == ["ma20_dn_ma50"]

