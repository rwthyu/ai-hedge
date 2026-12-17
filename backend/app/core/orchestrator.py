from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pandas as pd

from app.core.agent_council import AgentCouncil, TickerAnalysisState
from app.core.alpaca_broker import BrokerError, TradingBroker
from app.core.config_manager import ConfigManager
from app.core.data_loader import MarketDataLoader, evaluate_liquidity_filter
from app.core.indicators import build_technical_snapshot
from app.core.intraday_timing import detect_intraday_entry_signal
from app.core.pattern_matcher import find_similar_patterns, run_walk_forward_backtest
from app.core.rule_engine import evaluate_position_rules
from app.schemas.models import (
    CouncilDecision,
    IntradaySignal,
    PatternMatchResult,
    ScanFunnelSummary,
    StrategyConfigModel,
    WalkForwardBacktestResult,
)
from app.storage.database import StorageDB


class QuantOrchestrator:
    """Coordinates full scan pipeline, walk-forward backtest, and dynamic rule evaluation."""

    def __init__(
        self,
        config_manager: ConfigManager,
        db: StorageDB,
        data_loader: MarketDataLoader,
        council: AgentCouncil,
        broker: TradingBroker,
    ) -> None:
        self.config_manager = config_manager
        self.db = db
        self.data_loader = data_loader
        self.council = council
        self.broker = broker

    async def run_full_scan(
        self,
        cfg: StrategyConfigModel | None = None,
        force_refresh: bool = True,
    ) -> ScanFunnelSummary:
        cfg = cfg or self.config_manager.load()
        run_id = f"run-{uuid.uuid4().hex[:10]}"
        run_at = datetime.now(timezone.utc).isoformat()

        universe = self.data_loader.get_active_universe(cfg)

        # 0. Pre-scan concurrent market data refresh (fallback to cache if single symbol fails)
        all_syms = [cfg.universe.benchmark] + [s for s, _ in universe if s != cfg.universe.benchmark]

        def _refresh_one(sym: str) -> tuple[str, pd.DataFrame | None]:
            try:
                return sym, self.data_loader.load_daily_ohlcv(sym, force_refresh=force_refresh)
            except Exception:
                return sym, None

        with ThreadPoolExecutor(max_workers=8) as pool:
            refreshed = dict(pool.map(_refresh_one, all_syms))

        data_updated_at = datetime.now(timezone.utc).isoformat()
        benchmark_df = refreshed.get(cfg.universe.benchmark)
        if benchmark_df is None:
            benchmark_df = self.data_loader.load_daily_ohlcv(cfg.universe.benchmark)
        latest_market_date = str(benchmark_df.index[-1])[:10] if len(benchmark_df) > 0 else ""

        daily_cache: dict[str, pd.DataFrame] = {}
        meta_cache = {}
        liquidity_results = []
        liquid_items = []

        # 1. Universe Admission: >= $5B market cap for stocks (ETF exempt) + High Liquidity
        for sym, asset_type in universe:
            df = refreshed.get(sym)
            if df is None:
                df = self.data_loader.load_daily_ohlcv(sym)
            daily_cache[sym] = df
            meta = self.data_loader.load_metadata(sym, asset_type, df)
            meta_cache[sym] = meta
            liq = evaluate_liquidity_filter(meta, cfg.liquidity_filters)
            liquidity_results.append(liq)
            if liq.passed:
                liquid_items.append((sym, asset_type))

        # 2. Deterministic Technical Indicators
        indicators_map = {}
        indicator_passed = []
        for sym, asset_type in liquid_items:
            snap = build_technical_snapshot(
                sym,
                daily_cache[sym],
                filters=cfg.indicator_filters,
                benchmark_df=benchmark_df,
                atr_period=cfg.intraday_timing.atr_period,
            )
            indicators_map[sym] = snap
            if snap.passed_filters:
                indicator_passed.append((sym, asset_type))

        # 3. Historical Similar K-line Matching (strictly causal)
        patterns_map: dict[str, PatternMatchResult] = {}
        pattern_passed = []
        for sym, asset_type in liquid_items:
            try:
                pm = find_similar_patterns(
                    sym,
                    daily_cache[sym],
                    cfg=cfg.pattern_matching,
                    peer_dfs=daily_cache if cfg.pattern_matching.cross_symbol_search else None,
                )
                patterns_map[sym] = pm
                if (sym, asset_type) in indicator_passed and pm.passed:
                    pattern_passed.append((sym, asset_type))
            except ValueError:
                continue

        # 4. Concurrent 4-School Agent Council (virattt/ai-hedge-fund Fan-out)
        # Run on all pattern_passed candidates (or top 5 by win_rate if strict thresholds filter all)
        council_targets = pattern_passed
        if not council_targets and indicator_passed:
            ranked = sorted(
                [item for item in indicator_passed if item[0] in patterns_map],
                key=lambda x: patterns_map[x[0]].horizon_stats[cfg.pattern_matching.primary_horizon].win_rate,
                reverse=True,
            )
            council_targets = ranked[:4]

        council_decisions: list[CouncilDecision] = []
        for sym, asset_type in council_targets:
            news = self.data_loader.load_news_events(sym, asset_type)
            state = TickerAnalysisState(
                symbol=sym,
                metadata=meta_cache[sym],
                technical=indicators_map[sym],
                pattern=patterns_map[sym],
                news=news,
                config=cfg.agent_council,
            )
            decision = await self.council.evaluate_ticker(state)
            council_decisions.append(decision)

        approved_decisions = [d for d in council_decisions if d.approved]

        # 5. Sub-hourly / 1H Timing & Semi-Auto / Auto Execution
        risk_status = self.broker.get_risk_status(cfg.risk_execution)
        current_invested_val = sum(p.qty * p.current_price for p in self.broker.list_positions())
        signals: list[IntradaySignal] = []
        for dec in approved_decisions:
            sym = dec.symbol
            intraday_df = self.data_loader.load_intraday_ohlcv(
                sym,
                timeframe=cfg.intraday_timing.timeframe,
                daily_df=daily_cache[sym],
            )
            sig = detect_intraday_entry_signal(
                run_id=run_id,
                symbol=sym,
                asset_type=dec.asset_type,
                intraday_df=intraday_df,
                technical=indicators_map[sym],
                pattern=patterns_map[sym],
                council=dec,
                timing_cfg=cfg.intraday_timing,
                risk_cfg=cfg.risk_execution,
                account_equity=risk_status.equity,
                current_invested_value=current_invested_val,
            )
            if (
                cfg.risk_execution.execution_mode == "auto"
                and sig.signal_type != "watch_only"
                and sig.suggested_shares > 0
            ):
                try:
                    self.broker.submit_entry_order(
                        symbol=sig.symbol,
                        asset_type=sig.asset_type,
                        qty=sig.suggested_shares,
                        limit_price=sig.entry_price,
                        stop_price=sig.initial_stop_price,
                        risk_cfg=cfg.risk_execution,
                        reason=f"Auto-execution: {sig.signal_type}",
                    )
                    sig.status = "executed"
                except BrokerError as exc:
                    sig.notes = f"{sig.notes} | 自动下单拦截: {exc}"
            self.db.save_signal(sig.model_dump())
            signals.append(sig)

        # Refresh dynamic rules & MA20 pullback probabilities for open positions
        for pos in self.broker.list_positions():
            df_p = daily_cache.get(pos.symbol)
            if df_p is None:
                df_p = self.data_loader.load_daily_ohlcv(pos.symbol)
            snap_p = indicators_map.get(pos.symbol)
            if snap_p is None:
                snap_p = build_technical_snapshot(
                    pos.symbol, df_p, cfg.indicator_filters, benchmark_df=benchmark_df
                )
            rule_eval = evaluate_position_rules(
                symbol=pos.symbol,
                daily_df=df_p,
                technical=snap_p,
                rules_cfg=cfg.dynamic_rules,
                position=pos,
                account_equity=risk_status.equity,
                max_position_pct=cfg.risk_execution.max_position_pct,
            )
            pos.extend_hold_active = rule_eval.extend_hold_active
            pos.pullback_report = rule_eval.pullback_report
            pos.current_price = round(snap_p.close, 2)
            pos.unrealized_pnl = round((pos.current_price - pos.avg_entry_price) * pos.qty, 2)
            pos.unrealized_r = round((pos.current_price - pos.avg_entry_price) / max(pos.one_r, 0.01), 3)
            self.db.save_position(pos.model_dump())

        summary = ScanFunnelSummary(
            run_id=run_id,
            run_at=run_at,
            universe_total=len(universe),
            liquidity_passed=len(liquid_items),
            indicator_passed=len(indicator_passed),
            pattern_passed=len(pattern_passed),
            council_approved=len(approved_decisions),
            intraday_signals=sum(1 for s in signals if s.signal_type != "watch_only"),
            data_source=self.data_loader.last_source,
            details={
                "timeframe": cfg.intraday_timing.timeframe,
                "execution_mode": cfg.risk_execution.execution_mode,
                "data_updated_at": data_updated_at,
                "latest_market_date": latest_market_date,
                "force_refreshed": force_refresh,
                "liquidity_symbols": [s for s, _ in liquid_items],
                "indicator_symbols": [s for s, _ in indicator_passed],
                "pattern_symbols": [s for s, _ in pattern_passed],
                "council_approved_symbols": [d.symbol for d in approved_decisions],
                "intraday_signal_symbols": [s.symbol for s in signals if s.signal_type != "watch_only"],
            },
        )

        self.db.save_scan_run(
            run_id=run_id,
            run_at=run_at,
            summary=summary.model_dump(),
            liquidity=[x.model_dump() for x in liquidity_results],
            indicators={k: v.model_dump() for k, v in indicators_map.items()},
            patterns={k: v.model_dump() for k, v in patterns_map.items()},
            council=[d.model_dump() for d in council_decisions],
        )
        return summary

    def run_strategy_backtest(
        self,
        cfg: StrategyConfigModel | None = None,
        test_bars: int = 252,
    ) -> WalkForwardBacktestResult:
        cfg = cfg or self.config_manager.load()
        universe = self.data_loader.get_active_universe(cfg)
        benchmark_df = self.data_loader.load_daily_ohlcv(cfg.universe.benchmark)

        daily_map: dict[str, pd.DataFrame] = {}
        for sym, asset_type in universe:
            df = self.data_loader.load_daily_ohlcv(sym)
            meta = self.data_loader.load_metadata(sym, asset_type, df)
            if evaluate_liquidity_filter(meta, cfg.liquidity_filters).passed:
                daily_map[sym] = df

        result = run_walk_forward_backtest(
            daily_map=daily_map,
            benchmark_df=benchmark_df,
            cfg=cfg,
            test_bars=test_bars,
        )
        self.db.save_backtest_result(result.run_at, result.model_dump())
        return result
