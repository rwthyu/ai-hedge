from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, Union

from pydantic import BaseModel, Field, field_validator, model_validator


# ---------------------------------------------------------------------------
# Strategy Configuration Models (YAML <-> API <-> Web UI)
# ---------------------------------------------------------------------------


class UniverseConfig(BaseModel):
    stocks: list[str] = Field(default_factory=list)
    etfs: list[str] = Field(default_factory=list)
    benchmark: str = "SPY"

    @field_validator("stocks", "etfs", mode="before")
    @classmethod
    def normalize_symbols(cls, v: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for s in v or []:
            sym = str(s).strip().upper()
            if sym and sym not in seen:
                seen.add(sym)
                out.append(sym)
        return out


class LiquidityFiltersConfig(BaseModel):
    min_market_cap_usd: float = Field(5_000_000_000, ge=0)
    min_avg_dollar_volume_usd: float = Field(50_000_000, ge=0)
    min_avg_daily_volume: float = Field(1_000_000, ge=0)
    min_price_usd: float = Field(10.0, ge=0)
    include_etfs: bool = True


class PatternMatchingConfig(BaseModel):
    window_days: int = Field(20, ge=5, le=120)
    top_k: int = Field(15, ge=3, le=50)
    min_separation_days: int = Field(15, ge=1, le=60)
    cross_symbol_search: bool = False
    use_dtw_rerank: bool = True
    horizons: list[int] = Field(default_factory=lambda: [5, 10, 15])
    primary_horizon: int = Field(10, ge=1, le=60)
    min_win_rate: float = Field(0.55, ge=0.0, le=1.0)
    min_expected_return: float = Field(0.015, ge=-0.5, le=1.0)
    max_avg_drawdown: float = Field(-0.06, ge=-0.8, le=0.0)
    slippage_bps: float = Field(5.0, ge=0.0, le=100.0)
    commission_bps: float = Field(1.0, ge=0.0, le=50.0)


class IndicatorFiltersConfig(BaseModel):
    require_above_ema50: bool = True
    ema_fast: int = Field(20, ge=5, le=100)
    ema_slow: int = Field(50, ge=10, le=250)
    rsi_min: float = Field(35.0, ge=0.0, le=100.0)
    rsi_max: float = Field(72.0, ge=0.0, le=100.0)
    min_adx: float = Field(15.0, ge=0.0, le=100.0)
    min_volume_ratio: float = Field(0.8, ge=0.0, le=10.0)


class AgentWeightsConfig(BaseModel):
    trend_momentum: float = Field(0.15, ge=0.0, le=1.0)
    value_fundamental: float = Field(0.35, ge=0.0, le=1.0)
    event_catalyst: float = Field(0.20, ge=0.0, le=1.0)
    risk_contrarian: float = Field(0.30, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def validate_weight_sum(self) -> "AgentWeightsConfig":
        total = (
            self.trend_momentum
            + self.value_fundamental
            + self.event_catalyst
            + self.risk_contrarian
        )
        if abs(total - 1.0) > 0.02:
            raise ValueError(f"Agent weights must sum to 1.0 (got {total:.4f})")
        return self


class AgentCouncilConfig(BaseModel):
    weights: AgentWeightsConfig = Field(default_factory=AgentWeightsConfig)
    min_composite_score: float = Field(1.5, ge=-5.0, le=5.0)
    min_bullish_agents: int = Field(2, ge=1, le=4)
    risk_veto_threshold: float = Field(-3.5, ge=-5.0, le=0.0)
    earnings_blackout_days: int = Field(3, ge=0, le=30)


class IntradayTimingConfig(BaseModel):
    timeframe: Literal["15m", "30m", "1H"] = "15m"
    entry_modes: list[Literal["pullback_ema", "breakout_vwap"]] = Field(
        default_factory=lambda: ["pullback_ema", "breakout_vwap"]
    )
    atr_period: int = Field(14, ge=5, le=50)
    initial_stop_mode: Literal["hybrid_structure_atr", "pure_atr"] = "hybrid_structure_atr"
    min_stop_atr_mult: float = Field(1.0, ge=0.3, le=5.0)
    max_stop_atr_mult: float = Field(2.5, ge=0.5, le=6.0)
    breakeven_trigger_r: float = Field(1.0, ge=0.2, le=5.0)
    scale_out_trigger_r: float = Field(2.0, ge=0.5, le=10.0)
    scale_out_fraction: float = Field(0.50, ge=0.1, le=0.9)
    trailing_stop_atr_mult: float = Field(2.5, ge=0.5, le=6.0)
    dead_money_days: int = Field(10, ge=1, le=60)
    dead_money_min_r: float = Field(0.5, ge=-2.0, le=5.0)
    max_hold_days: int = Field(30, ge=5, le=120)
    earnings_exit_days_before: int = Field(1, ge=0, le=10)
    earnings_protect_min_r: float = Field(2.0, ge=0.5, le=10.0)
    trend_breakeven_trigger_r: float = Field(2.0, ge=0.5, le=5.0)
    trend_exit_on_ma20_cross_50: bool = True


class RiskExecutionConfig(BaseModel):
    execution_mode: Literal["semi_auto", "auto"] = "semi_auto"
    broker_mode: Literal["paper", "live"] = "paper"
    stop_order_type: Literal["stop_market", "stop_limit"] = "stop_market"
    risk_per_trade_pct: float = Field(0.01, ge=0.001, le=0.05)
    max_position_pct: float = Field(0.15, ge=0.02, le=0.50)
    max_total_exposure_pct: float = Field(0.70, ge=0.10, le=1.0)
    allow_exceed_exposure_override: bool = False
    max_open_positions: int = Field(6, ge=1, le=30)
    daily_loss_circuit_breaker: float = Field(-0.03, ge=-0.25, le=-0.005)
    portfolio_drawdown_breaker: float = Field(-0.10, ge=-0.50, le=-0.01)
    drawdown_tighten_atr_mult: float = Field(1.5, ge=0.5, le=4.0)
    symbol_reentry_cooldown_hours: float = Field(24.0, ge=0.0, le=168.0)
    max_entry_orders_per_10m: int = Field(5, ge=1, le=50)
    max_entry_orders_per_day: int = Field(10, ge=1, le=100)
    enforce_cash_only_no_margin: bool = True
    max_sector_exposure_pct: float = Field(0.30, ge=0.05, le=1.0)
    max_positions_per_sector: int = Field(2, ge=1, le=10)
    enforce_sector_cap: bool = True


class RuleCondition(BaseModel):
    left: str
    op: Literal[">", "<", ">=", "<=", "==", "between", "cross_above", "cross_below"]
    right: Union[str, float, int, list[float]]


class DynamicRuleDefinition(BaseModel):
    id: str
    name: str
    enabled: bool = True
    stage: Literal["screening", "position_management"] = "position_management"
    conditions: list[RuleCondition] = Field(default_factory=list)
    action: Literal["extend_hold", "evaluate_pullback_probability", "boost_score", "block_entry", "exit_position"]


class PyramidingConfig(BaseModel):
    enabled: bool = True
    min_unrealized_r: float = Field(1.0, ge=0.0, le=10.0)
    max_adds_per_position: int = Field(1, ge=0, le=3)
    max_add_fraction_of_base: float = Field(0.50, ge=0.1, le=1.0)
    min_add_probability: float = Field(0.60, ge=0.4, le=0.95)
    min_historical_samples: int = Field(10, ge=3, le=100)


class DynamicRulesConfig(BaseModel):
    pyramiding: PyramidingConfig = Field(default_factory=PyramidingConfig)
    rules: list[DynamicRuleDefinition] = Field(default_factory=list)


class EtfRegimeAllocation(BaseModel):
    defensive_target_pct: float = Field(0.50, ge=0.0, le=1.0)
    max_equity_pct: float = Field(0.40, ge=0.0, le=1.0)
    min_cash_pct: float = Field(0.10, ge=0.0, le=1.0)
    stock_sleeve_max_exposure_hint: float = Field(0.70, ge=0.1, le=1.0)


class PortfolioAllocationConfig(BaseModel):
    total_capital_usd: float = Field(300_000.0, ge=10_000.0)
    stock_sleeve_cap_usd: float = Field(100_000.0, ge=0.0)
    etf_sleeve_capital_usd: float = Field(200_000.0, ge=0.0)
    active_regime: Literal["bull", "neutral", "bear"] = "bull"
    market_temp_history_years: Literal[10, 15] = 10
    regimes: dict[Literal["bull", "neutral", "bear"], EtfRegimeAllocation] = Field(
        default_factory=lambda: {
            "bull": EtfRegimeAllocation(
                defensive_target_pct=0.50,
                max_equity_pct=0.40,
                min_cash_pct=0.10,
                stock_sleeve_max_exposure_hint=0.70,
            ),
            "neutral": EtfRegimeAllocation(
                defensive_target_pct=0.55,
                max_equity_pct=0.25,
                min_cash_pct=0.20,
                stock_sleeve_max_exposure_hint=0.50,
            ),
            "bear": EtfRegimeAllocation(
                defensive_target_pct=0.60,
                max_equity_pct=0.15,
                min_cash_pct=0.25,
                stock_sleeve_max_exposure_hint=0.35,
            ),
        }
    )


class ChampionTracksConfig(BaseModel):
    enabled_tracks: list[Literal["Base", "B1", "O1"]] = Field(
        default_factory=lambda: ["Base", "B1", "O1"]
    )
    enforce_macro_track_gating: bool = True
    macro_macd_timeframe: Literal["monthly", "weekly"] = "monthly"
    min_pattern_winrate_score: float = Field(default=0.0, ge=0.0, le=100.0)
    o1_initial_size_scale: float = Field(default=0.60, ge=0.1, le=1.0)
    require_ma50_gt_ma200: bool = True
    rs_top_pct: float = Field(default=0.15, ge=0.05, le=1.0)
    stop_atr_mult: float = Field(default=3.0, ge=1.0, le=5.0)
    enable_breakeven_stop: bool = False
    enable_partial_tp: bool = False
    partial_tp_trigger_r: float = Field(default=2.0, ge=0.5, le=5.0)
    partial_tp_fraction: float = Field(default=0.333, ge=0.1, le=0.75)
    partial_tp_move_be: bool = True
    idle_cash_mode: Literal["sgov", "spy_bull_only"] = "spy_bull_only"
    slot_cap_bull: int = Field(default=6, ge=1, le=30)
    slot_cap_neutral: int = Field(default=5, ge=1, le=30)
    slot_cap_bear: int = Field(default=4, ge=1, le=30)


class StrategyConfigModel(BaseModel):
    universe: UniverseConfig = Field(default_factory=UniverseConfig)
    liquidity_filters: LiquidityFiltersConfig = Field(default_factory=LiquidityFiltersConfig)
    pattern_matching: PatternMatchingConfig = Field(default_factory=PatternMatchingConfig)
    indicator_filters: IndicatorFiltersConfig = Field(default_factory=IndicatorFiltersConfig)
    agent_council: AgentCouncilConfig = Field(default_factory=AgentCouncilConfig)
    intraday_timing: IntradayTimingConfig = Field(default_factory=IntradayTimingConfig)
    risk_execution: RiskExecutionConfig = Field(default_factory=RiskExecutionConfig)
    dynamic_rules: DynamicRulesConfig = Field(default_factory=DynamicRulesConfig)
    portfolio_allocation: PortfolioAllocationConfig = Field(default_factory=PortfolioAllocationConfig)
    champion_tracks: ChampionTracksConfig = Field(default_factory=ChampionTracksConfig)


# ---------------------------------------------------------------------------
# Market Data, Fundamentals, Indicators & Universe Screening
# ---------------------------------------------------------------------------


class AssetMetadata(BaseModel):
    symbol: str
    asset_type: Literal["stock", "etf"]
    name: str = ""
    sector: str = ""
    market_cap_usd: float | None = None
    aum_usd: float | None = None
    expense_ratio: float | None = None
    pe_ratio: float | None = None
    forward_pe: float | None = None
    pb_ratio: float | None = None
    ps_ratio: float | None = None
    dividend_yield: float | None = None
    revenue_growth: float | None = None
    roe: float | None = None
    gross_margins: float | None = None
    operating_margins: float | None = None
    profit_margins: float | None = None
    earnings_growth: float | None = None
    free_cashflow: float | None = None
    fcf_yield: float | None = None
    debt_to_equity: float | None = None
    current_ratio: float | None = None
    target_mean_price: float | None = None
    recommendation_mean: float | None = None
    next_earnings_date: str | None = None
    days_to_earnings: int | None = None
    avg_daily_volume_20d: float = 0.0
    avg_dollar_volume_20d: float = 0.0
    last_close: float = 0.0
    week52_high: float | None = None
    week52_low: float | None = None
    turnover_rate: float | None = None
    latest_volume: float | None = None
    latest_dollar_volume: float | None = None


class NewsEvent(BaseModel):
    title: str
    publisher: str = ""
    published_at: str = ""
    url: str = ""
    summary: str = ""
    sentiment_hint: Literal["positive", "neutral", "negative"] = "neutral"


class LiquidityCheckResult(BaseModel):
    symbol: str
    asset_type: Literal["stock", "etf"]
    passed: bool
    reasons: list[str] = Field(default_factory=list)
    market_cap_usd: float | None = None
    avg_dollar_volume_20d: float = 0.0
    avg_daily_volume_20d: float = 0.0
    last_close: float = 0.0


class TechnicalSnapshot(BaseModel):
    symbol: str
    as_of: str
    close: float
    ma20: float
    ma50: float = 0.0
    ma60: float
    ma200: float = 0.0
    prev_close: float = 0.0
    prev_ma20: float = 0.0
    prev_ma50: float = 0.0
    prev_ma200: float = 0.0
    ema20: float
    ema50: float
    ema200: float
    rsi14: float
    macd: float
    macd_signal: float
    macd_hist: float
    adx14: float
    atr14: float
    atr_pct: float
    volume_ratio_20d: float
    obv_slope_10d: float
    rs_vs_benchmark_20d: float
    dist_to_ma20_pct: float
    passed_filters: bool
    filter_reasons: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Pattern Matching & Walk-Forward Backtest
# ---------------------------------------------------------------------------


class HistoricalMatchFragment(BaseModel):
    source_symbol: str
    start_date: str
    end_date: str
    similarity_score: float
    euclidean_dist: float
    dtw_dist: float | None = None
    normalized_pattern: list[float]
    forward_returns: dict[int, float]
    forward_paths: dict[int, list[float]]
    max_drawdowns: dict[int, float]


class HorizonStats(BaseModel):
    horizon_days: int
    win_rate: float
    expected_return: float
    median_return: float
    avg_max_drawdown: float
    profit_factor: float
    sample_count: int


class PatternMatchResult(BaseModel):
    symbol: str
    as_of: str
    window_days: int
    current_normalized: list[float]
    current_dates: list[str]
    matches: list[HistoricalMatchFragment]
    horizon_stats: dict[int, HorizonStats]
    primary_horizon: int
    passed: bool
    reasons: list[str] = Field(default_factory=list)


class BacktestEquityPoint(BaseModel):
    date: str
    strategy_equity: float
    benchmark_equity: float
    drawdown: float


class BacktestTradeRecord(BaseModel):
    symbol: str
    entry_date: str
    exit_date: str
    entry_price: float
    exit_price: float
    return_pct: float
    r_multiple: float
    exit_reason: str
    hold_days: int


class WalkForwardBacktestResult(BaseModel):
    run_at: str
    symbols_tested: list[str]
    total_trades: int
    win_rate: float
    total_return: float
    benchmark_return: float
    cagr: float
    sharpe_ratio: float
    max_drawdown: float
    profit_factor: float
    avg_hold_days: float
    equity_curve: list[BacktestEquityPoint]
    trades: list[BacktestTradeRecord]


# ---------------------------------------------------------------------------
# Multi-School Independent Agent Council (virattt/ai-hedge-fund pattern)
# ---------------------------------------------------------------------------


AgentRole = Literal["trend_momentum", "value_fundamental", "event_catalyst", "risk_contrarian"]


class AgentVerdict(BaseModel):
    agent_name: AgentRole
    score: float = Field(..., ge=-5.0, le=5.0)
    stance: Literal["bullish", "neutral", "bearish"]
    confidence: int = Field(..., ge=0, le=100)
    reasoning: str
    key_signals: list[str] = Field(default_factory=list)
    key_risks: list[str] = Field(default_factory=list)
    veto: bool = False
    fallback_used: bool = False


class CouncilDecision(BaseModel):
    symbol: str
    asset_type: Literal["stock", "etf"]
    as_of: str
    verdicts: list[AgentVerdict]
    composite_score: float
    bullish_count: int
    bearish_count: int
    consensus_label: Literal["strong_buy", "buy", "hold", "avoid", "vetoed"]
    approved: bool
    veto_reason: str | None = None
    news_events: list[NewsEvent] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Dynamic Rule Evaluation & Pullback-to-MA20 Probability
# ---------------------------------------------------------------------------


class PullbackProbabilityReport(BaseModel):
    symbol: str
    as_of: str
    in_bullish_alignment: bool
    dist_to_ma20_pct: float
    sample_count: int
    add_probability_base: float
    take_profit_probability_base: float
    add_probability_adjusted: float
    take_profit_probability_adjusted: float
    add_ci_low: float
    add_ci_high: float
    tp_ci_low: float
    tp_ci_high: float
    volume_adjustment: float
    agent_adjustment: float
    recommendation: Literal["add_position", "take_profit", "hold_watch", "insufficient_samples"]
    rationale: str


class RuleEvaluationSummary(BaseModel):
    symbol: str
    triggered_rules: list[str] = Field(default_factory=list)
    extend_hold_active: bool = False
    pullback_report: PullbackProbabilityReport | None = None
    pyramiding_eligible: bool = False
    suggested_add_shares: int = 0
    pyramiding_block_reason: str | None = None


# ---------------------------------------------------------------------------
# Intraday Timing, Positions, Orders & Risk Circuit Breaker
# ---------------------------------------------------------------------------


class IntradaySignal(BaseModel):
    id: str = ""
    run_id: str = ""
    symbol: str
    asset_type: Literal["stock", "etf"]
    timeframe: Literal["15m", "30m", "1H", "1D"]
    detected_at: str
    signal_type: Literal["pullback_ema", "breakout_vwap", "watch_only"]
    entry_price: float
    initial_stop_price: float
    one_r: float
    breakeven_trigger_price: float
    scale_out_price: float
    suggested_shares: int
    position_value: float
    risk_amount: float
    composite_score: float
    win_rate_10d: float
    status: Literal["pending_approval", "approved", "rejected", "executed", "expired"] = "pending_approval"
    notes: str = ""
    strategy_style: Literal["swing_3stage", "monthly_macd_trend"] = "swing_3stage"


class PositionState(BaseModel):
    symbol: str
    asset_type: Literal["stock", "etf"] = "stock"
    qty: int
    base_qty: int
    avg_entry_price: float
    current_price: float
    initial_stop_price: float
    current_stop_price: float
    one_r: float
    unrealized_pnl: float
    unrealized_r: float
    stage: Literal["initial", "breakeven", "scaled_trailing"] = "initial"
    adds_count: int = 0
    highest_price_since_entry: float
    entry_date: str
    hold_days: int = 0
    extend_hold_active: bool = False
    pullback_report: PullbackProbabilityReport | None = None
    broker_entry_order_id: str | None = None
    broker_stop_order_id: str | None = None
    order_status: str = "filled"
    strategy_style: Literal["swing_3stage", "monthly_macd_trend"] = "swing_3stage"


class OrderRecord(BaseModel):
    id: str
    symbol: str
    side: Literal["buy", "sell"]
    order_type: Literal["limit", "market", "stop_market", "stop_limit"]
    qty: int
    limit_price: float | None = None
    stop_price: float | None = None
    status: str
    broker: str
    created_at: str
    reason: str = ""
    broker_order_id: str | None = None


class AccountRiskStatus(BaseModel):
    broker: str
    broker_mode: Literal["paper", "live"]
    equity: float
    cash: float
    buying_power: float
    peak_equity: float
    daily_pnl_pct: float
    portfolio_drawdown_pct: float
    circuit_breaker_level: Literal["normal", "level1_daily_freeze", "level2_drawdown_tighten", "manual_halt"]
    manual_halt: bool
    open_positions_count: int
    total_exposure_pct: float = 0.0
    cash_reserve_pct: float = 1.0
    max_total_exposure_pct: float = 0.70
    allow_exceed_exposure_override: bool = False
    as_of: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class ScanFunnelSummary(BaseModel):
    run_id: str
    run_at: str
    universe_total: int
    liquidity_passed: int
    indicator_passed: int
    pattern_passed: int
    council_approved: int
    intraday_signals: int
    data_source: str
    details: dict[str, Any] = Field(default_factory=dict)
