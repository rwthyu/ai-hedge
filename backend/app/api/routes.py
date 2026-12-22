from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Literal

import numpy as np
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.core.agent_council import TickerAnalysisState
from app.core.alpaca_broker import BrokerError
from app.core.custom_indicators import CustomIndicatorError
from app.core.data_loader import BUILTIN_METADATA, evaluate_liquidity_filter
from app.core.etf_sleeve import DEFENSIVE_ETFS, EQUITY_BROAD_ETFS, EtfSleeveError, EtfSleeveManager, compute_us_market_temperature
from app.core.indicators import build_technical_snapshot, compute_indicators_df
from app.core.pattern_matcher import compute_pattern_winrate_guidance, find_similar_patterns
from app.core.rule_engine import (
    discover_strategy_plugins,
    evaluate_position_rules,
    evaluate_pullback_to_ma20_probability,
    evaluate_rule_list,
)
from app.schemas.models import LiquidityFiltersConfig, StrategyConfigModel

router = APIRouter(prefix="/api")

_CHART_CACHE_LOCK = threading.Lock()
_CHART_CACHE_TTL_SEC = 60.0
_CHART_CANDLES_CACHE: dict[tuple[str, str, int], tuple[float, dict]] = {}
_CHART_INDICES_CACHE: dict[tuple[str, int], tuple[float, dict]] = {}
_SIGNAL_QUEUE_LOCK = threading.Lock()


class CircuitBreakerRequest(BaseModel):
    halted: bool


class ClosePositionRequest(BaseModel):
    qty: int | None = None
    reason: str = "Web manual close"


class PyramidAddRequest(BaseModel):
    qty: int | None = None


@router.get("/health")
def health() -> dict:
    return {"status": "ok"}


@router.get("/config")
def get_config(request: Request) -> StrategyConfigModel:
    return request.app.state.config_manager.load()


@router.put("/config")
def update_config(payload: StrategyConfigModel, request: Request) -> StrategyConfigModel:
    return request.app.state.config_manager.save(payload)


@router.post("/runs/scan")
async def trigger_scan(request: Request, force_refresh: bool = Query(True)):
    orch = request.app.state.orchestrator
    return await orch.run_full_scan(force_refresh=force_refresh)


@router.get("/runs/latest")
def get_latest_run(request: Request):
    run = request.app.state.db.get_latest_scan_run()
    if not run:
        return {"run": None}
    return {"run": run}


@router.get("/runs")
def list_runs(request: Request):
    return {"runs": request.app.state.db.list_scan_runs(limit=20)}


@router.post("/runs/backtest")
def trigger_backtest(request: Request, test_bars: int = 252):
    orch = request.app.state.orchestrator
    try:
        return orch.run_strategy_backtest(test_bars=test_bars)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/runs/backtest/latest")
def get_latest_backtest(request: Request):
    return {"backtest": request.app.state.db.get_latest_backtest()}


@router.get("/similarity/{symbol}")
def get_symbol_similarity(symbol: str, request: Request):
    sym = symbol.upper()
    cfg = request.app.state.config_manager.load()
    loader = request.app.state.data_loader
    df = loader.load_daily_ohlcv(sym)
    try:
        res = find_similar_patterns(sym, df, cfg.pattern_matching)
        return {**res.model_dump(), "winrate_guidance": compute_pattern_winrate_guidance(res)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/agents/latest")
def get_latest_agents(request: Request):
    run = request.app.state.db.get_latest_scan_run()
    if not run:
        return {"run_id": None, "council": []}
    return {"run_id": run["run_id"], "council": run["council"]}


@router.get("/agents/cached/{symbol}")
def get_cached_agent_score(symbol: str, request: Request):
    """Zero-cost lookup for today's cached 4-school CouncilDecision (daily KV cache -> latest scan run)."""
    sym = symbol.strip().upper()
    if not sym:
        raise HTTPException(status_code=400, detail="股票代码不能为空")

    cache_store = request.app.state.db.load_kv("agent_daily_cache") or {}
    today_prefix = f"{datetime.now(timezone.utc).strftime('%Y-%m-%d')}:{sym}:"
    matching = [
        (k, v)
        for k, v in cache_store.items()
        if isinstance(k, str) and k.startswith(today_prefix) and isinstance(v, dict)
    ]
    if matching:
        llm_matches = [item for item in matching if "llm:" in item[0]]
        chosen = llm_matches[-1][1] if llm_matches else matching[-1][1]
        return {"cached": True, "source": "daily_cache", "decision": chosen}

    latest_run = request.app.state.db.get_latest_scan_run()
    if latest_run:
        for item in latest_run.get("council") or []:
            if isinstance(item, dict) and str(item.get("symbol", "")).upper() == sym:
                return {"cached": True, "source": "latest_scan", "decision": item}

    return {"cached": False, "source": None, "decision": None}


@router.post("/agents/evaluate/{symbol}")
async def evaluate_single_stock_agents(symbol: str, request: Request, force_refresh: bool = False):
    """On-demand 4-School Independent Agent Council evaluation for any US stock or ETF."""
    sym = symbol.strip().upper()
    if not sym:
        raise HTTPException(status_code=400, detail="股票代码不能为空")

    cfg = request.app.state.config_manager.load()
    loader = request.app.state.data_loader
    council = request.app.state.council

    df = loader.load_daily_ohlcv(sym)
    benchmark_df = loader.load_daily_ohlcv(cfg.universe.benchmark)

    ref = BUILTIN_METADATA.get(sym, {})
    inferred_type: Literal["stock", "etf"] = (
        "etf" if (sym in cfg.universe.etfs or ref.get("type") == "etf") else "stock"
    )
    meta = loader.load_metadata(sym, inferred_type, df)
    liq = evaluate_liquidity_filter(meta, cfg.liquidity_filters)
    snap = build_technical_snapshot(
        sym,
        df,
        filters=cfg.indicator_filters,
        benchmark_df=benchmark_df,
        atr_period=cfg.intraday_timing.atr_period,
    )
    try:
        pm = find_similar_patterns(sym, df, cfg.pattern_matching)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    news = loader.load_news_events(sym, meta.asset_type)
    state = TickerAnalysisState(
        symbol=sym,
        metadata=meta,
        technical=snap,
        pattern=pm,
        news=news,
        config=cfg.agent_council,
    )
    decision = await council.evaluate_ticker(state, force_refresh=force_refresh)
    primary_stats = pm.horizon_stats.get(pm.primary_horizon)

    return {
        "decision": decision,
        "metadata": meta,
        "technical": snap,
        "liquidity": liq,
        "pattern_win_rate_10d": primary_stats.win_rate if primary_stats else 0.0,
        "pattern_passed": pm.passed,
    }


@router.get("/rules/plugins")
def get_plugins():
    plugins = discover_strategy_plugins()
    return {
        "plugins": [
            {
                "plugin_id": p["plugin_id"],
                "name": p["name"],
                "description": p["description"],
                "module": p["module"],
            }
            for p in plugins
        ]
    }


@router.post("/rules/evaluate-pullback/{symbol}")
def evaluate_symbol_pullback(symbol: str, request: Request):
    sym = symbol.upper()
    cfg = request.app.state.config_manager.load()
    loader = request.app.state.data_loader
    db = request.app.state.db
    broker = request.app.state.broker

    df = loader.load_daily_ohlcv(sym)
    bench_df = loader.load_daily_ohlcv(cfg.universe.benchmark)
    snap = build_technical_snapshot(sym, df, cfg.indicator_filters, benchmark_df=bench_df)

    # Pull latest council composite score if available
    latest = db.get_latest_scan_run()
    agent_score = 0.0
    if latest:
        for c in latest.get("council", []):
            if c.get("symbol") == sym:
                agent_score = float(c.get("composite_score", 0.0))
                break

    pos_raw = db.get_position(sym)
    pos = None
    if pos_raw:
        from app.schemas.models import PositionState
        pos = PositionState.model_validate(pos_raw)

    report = evaluate_pullback_to_ma20_probability(
        symbol=sym,
        daily_df=df,
        technical=snap,
        agent_composite_score=agent_score,
    )
    risk = broker.get_risk_status(cfg.risk_execution)
    summary = evaluate_position_rules(
        symbol=sym,
        daily_df=df,
        technical=snap,
        rules_cfg=cfg.dynamic_rules,
        position=pos,
        account_equity=risk.equity,
        max_position_pct=cfg.risk_execution.max_position_pct,
        agent_composite_score=agent_score,
    )
    return {
        "symbol": sym,
        "technical": snap,
        "pullback_report": report,
        "rule_summary": summary,
    }


@router.get("/execution/watchlist")
def get_watchlist(request: Request):
    db = request.app.state.db
    broker = request.app.state.broker
    cfg = request.app.state.config_manager.load()
    positions = broker.list_positions()
    risk = broker.get_risk_status(cfg.risk_execution)
    total_holdings_value = sum(p.qty * p.current_price for p in positions)
    equity = float(risk.equity or 0.0)

    enriched_positions = []
    etf_positions = []
    stock_value = 0.0
    stock_cost_basis = 0.0
    stock_unrealized_pnl = 0.0
    stock_count = 0
    etf_value = 0.0
    etf_cost_basis = 0.0
    etf_unrealized_pnl = 0.0
    etf_equity_value = 0.0
    etf_defensive_value = 0.0
    etf_count = 0
    etf_set = {s.upper() for s in (cfg.universe.etfs or [])}
    seen_syms: set[str] = set()
    loader = getattr(request.app.state, "data_loader", None)
    constituent_names: dict[str, str] = {}
    if loader is not None:
        try:
            import json as _json
            from pathlib import Path as _Path

            c_file = _Path(loader.cache_dir) / "index_constituents.json"
            if c_file.exists():
                c_items = (_json.loads(c_file.read_text(encoding="utf-8")) or {}).get("items") or {}
                constituent_names = {str(k).upper(): str(v.get("name") or "") for k, v in c_items.items() if isinstance(v, dict)}
        except Exception:
            constituent_names = {}

    def _resolve_symbol_name(sym_raw: str) -> str:
        su = str(sym_raw or "").strip().upper()
        if not su:
            return ""
        if su in DEFENSIVE_ETFS:
            return DEFENSIVE_ETFS[su]
        if su in EQUITY_BROAD_ETFS:
            return EQUITY_BROAD_ETFS[su]
        if constituent_names.get(su):
            return constituent_names[su]
        if loader is not None:
            try:
                import json as _json
                from pathlib import Path as _Path

                m_file = _Path(loader.cache_dir) / f"{su}_meta.json"
                if m_file.exists():
                    nm = str((_json.loads(m_file.read_text(encoding="utf-8")) or {}).get("name") or "")
                    if nm:
                        constituent_names[su] = nm
                        return nm
            except Exception:
                pass
        return su

    for p in positions:
        d = p.model_dump()
        sym_u = p.symbol.upper()
        seen_syms.add(sym_u)
        market_value = p.qty * p.current_price
        cost_basis = p.qty * p.avg_entry_price
        upl = float(p.unrealized_pnl or (market_value - cost_basis))
        is_etf = (sym_u in etf_set) or (sym_u in DEFENSIVE_ETFS) or (sym_u in EQUITY_BROAD_ETFS)
        if is_etf:
            asset_class = "etf"
            etf_bucket = "defensive" if sym_u in DEFENSIVE_ETFS else "equity_broad"
            etf_value += market_value
            etf_cost_basis += cost_basis
            etf_unrealized_pnl += upl
            etf_count += 1
            if etf_bucket == "defensive":
                etf_defensive_value += market_value
            else:
                etf_equity_value += market_value
            d["name"] = _resolve_symbol_name(sym_u)
        else:
            asset_class = "stock"
            etf_bucket = None
            stock_value += market_value
            stock_cost_basis += cost_basis
            stock_unrealized_pnl += upl
            stock_count += 1
            d["name"] = _resolve_symbol_name(sym_u)

        d["asset_class"] = asset_class
        d["etf_bucket"] = etf_bucket
        d["market_value"] = round(market_value, 2)
        d["unrealized_pnl_pct"] = round(upl / cost_basis, 4) if cost_basis > 0 else 0.0
        d["portfolio_weight_pct"] = round(market_value / equity, 4) if equity > 0 else 0.0
        enriched_positions.append(d)

    # Also include ETF sleeve positions (stored in etf_sleeve_state) so Overview & Dual-Sleeve summary reflect live ETF holdings
    etf_state = db.load_kv("etf_sleeve_state") or {}
    for esym, epos in (etf_state.get("positions") or {}).items():
        sym_u = str(epos.get("symbol") or esym).upper()
        qty_e = int(float(epos.get("qty", 0)))
        if qty_e <= 0 or sym_u in seen_syms:
            continue
        avg_e = float(epos.get("avg_price", 0.0))
        cur_e = float(epos.get("current_price", avg_e))
        mv_e = qty_e * cur_e
        cb_e = qty_e * avg_e
        upl_e = round(mv_e - cb_e, 2)
        bucket_e = epos.get("bucket") or ("defensive" if sym_u in DEFENSIVE_ETFS else "equity_broad")
        etf_value += mv_e
        etf_cost_basis += cb_e
        etf_unrealized_pnl += upl_e
        etf_count += 1
        if bucket_e == "defensive":
            etf_defensive_value += mv_e
        else:
            etf_equity_value += mv_e
        etf_positions.append(
            {
                "symbol": sym_u,
                "name": epos.get("name") or DEFENSIVE_ETFS.get(sym_u) or EQUITY_BROAD_ETFS.get(sym_u) or sym_u,
                "asset_class": "etf",
                "etf_bucket": bucket_e,
                "qty": qty_e,
                "avg_entry_price": round(avg_e, 4),
                "current_price": round(cur_e, 2),
                "market_value": round(mv_e, 2),
                "unrealized_pnl": upl_e,
                "unrealized_pnl_pct": round(upl_e / cb_e, 4) if cb_e > 0 else 0.0,
                "portfolio_weight_pct": round(mv_e / equity, 4) if equity > 0 else 0.0,
            }
        )

    total_holdings_value = stock_value + etf_value
    for d in enriched_positions:
        d["holdings_weight_pct"] = (
            round(d["market_value"] / total_holdings_value, 4) if total_holdings_value > 0 else 0.0
        )
    for d in etf_positions:
        d["holdings_weight_pct"] = (
            round(d["market_value"] / total_holdings_value, 4) if total_holdings_value > 0 else 0.0
        )

    latest_scan = db.load_kv("latest_monthly_trend_scan") or {}
    macro_regime = str(latest_scan.get("macro_regime") or cfg.portfolio_allocation.active_regime or "bull")
    mkt_risk = latest_scan.get("market_risk") or {}
    mkt_risk_level = str(mkt_risk.get("level") or "low")
    max_exp = float(latest_scan.get("effective_max_exposure_pct") or cfg.risk_execution.max_total_exposure_pct or 0.70)

    stock_cap = float(cfg.portfolio_allocation.stock_sleeve_cap_usd or (equity * 0.5))
    etf_cap = float(cfg.portfolio_allocation.etf_sleeve_capital_usd or (equity * 0.5))
    stock_pct_eq = round(stock_value / equity, 4) if equity > 0 else 0.0
    etf_pct_eq = round(etf_value / equity, 4) if equity > 0 else 0.0
    net_eq_exp = round((stock_value + etf_equity_value) / equity, 4) if equity > 0 else 0.0
    total_exp_pct = round(total_holdings_value / equity, 4) if equity > 0 else 0.0

    if stock_value > stock_cap * 1.05 or stock_pct_eq > max_exp:
        stock_status, stock_label = "overweight", "偏高超配"
        stock_hint = f"个股市值 ${stock_value:,.0f} 超出配额上限 (${stock_cap:,.0f})，注意控制回撤。"
    elif macro_regime == "bear" and stock_pct_eq > 0.35:
        stock_status, stock_label = "caution", "熊市偏重"
        stock_hint = f"当前宏观偏弱({macro_regime.upper()})，个股占比 {stock_pct_eq:.1%} 偏高，建议收敛。"
    elif stock_count == 0 and macro_regime == "bull" and mkt_risk_level == "low":
        stock_status, stock_label = "underweight", "空仓偏轻"
        stock_hint = "牛市低风险且个股仓位为 0，可从候选池优中选优建仓。"
    elif stock_count == 0:
        stock_status, stock_label = "appropriate", "轻仓观望"
        stock_hint = "当前无个股持仓，资金保持灵活防守。"
    else:
        stock_status, stock_label = "appropriate", "仓位合适"
        stock_hint = f"个股占总资金 {stock_pct_eq:.1%}（配额使用率 {(stock_value / max(stock_cap, 1.0)):.0%}），节奏稳健。"

    if etf_value > etf_cap * 1.05:
        etf_status, etf_label = "overweight", "偏高超配"
        etf_hint = f"ETF 市值 ${etf_value:,.0f} 超出配额 (${etf_cap:,.0f})，可适当再平衡。"
    elif etf_count == 0:
        etf_status, etf_label = "underweight", "未配置底仓"
        etf_hint = "ETF 仓位为 0，建议闲置资金配置 SGOV / 防守债减少现金拖累。"
    elif macro_regime == "bear" and etf_equity_value > etf_value * 0.70:
        etf_status, etf_label = "caution", "熊市权益ETF偏高"
        etf_hint = "熊市期权益 ETF 占比过高，建议向防守债/SGOV 倾斜。"
    else:
        etf_status, etf_label = "appropriate", "配置合适"
        etf_hint = (
            f"权益 ETF ${etf_equity_value:,.0f} · 防守债/现金ETF ${etf_defensive_value:,.0f}，"
            f"占总资金 {etf_pct_eq:.1%}，结构合理。"
        )

    cb_level = str(risk.circuit_breaker_level or "normal")
    dd_abs = abs(float(risk.portfolio_drawdown_pct or 0.0))
    if cb_level != "normal" or net_eq_exp > max_exp or (mkt_risk_level == "high" and net_eq_exp > 0.35):
        ov_level, ov_label = "high", "高危警戒"
    elif mkt_risk_level == "high" and net_eq_exp <= 0.35:
        ov_level, ov_label = "moderate", "大盘高波·轻仓可控"
    elif mkt_risk_level == "elevated" or net_eq_exp >= max_exp * 0.90 or dd_abs >= 0.05:
        ov_level, ov_label = "elevated", "警戒升温"
    elif net_eq_exp <= 0.35 and mkt_risk_level == "low":
        ov_level, ov_label = "low", "低风险"
    else:
        ov_level, ov_label = "moderate", "稳健可控"

    ov_summary = (
        f"名义总仓位 {total_exp_pct:.1%}，剔除防守债/超短债后的真实权益风险暴露仅 {net_eq_exp:.1%}（上限 {max_exp:.0%}），"
        f"可用现金 ${float(risk.cash or 0.0):,.0f}（{float(risk.cash_reserve_pct or 0.0):.1%}），"
        f"外部大盘风险：{mkt_risk_level.upper()}，账户整体{ov_label}。"
    )

    cached_temp = db.load_kv("latest_etf_market_temp")
    if not cached_temp:
        loader = getattr(request.app.state, "data_loader", None)
        if loader is not None:
            try:
                hist_yrs = 2 if loader.mode == "synthetic" else int(
                    getattr(cfg.portfolio_allocation, "market_temp_history_years", 10) or 10
                )
                cached_temp = _compute_live_etf_market_temp(loader, history_years=hist_yrs)
                db.save_kv("latest_etf_market_temp", cached_temp)
            except Exception:
                cached_temp = latest_scan.get("market_temperature")
        else:
            cached_temp = latest_scan.get("market_temperature")

    acct_kv = db.load_kv("paper_account") or {}
    if broker.use_alpaca:
        initial_cap = float(cfg.portfolio_allocation.total_capital_usd or 300_000.0)
    else:
        initial_cap = float(acct_kv.get("initial_capital") or 100_000.0)
    total_pnl_usd = round(equity - initial_cap, 2)
    total_pnl_pct = round(total_pnl_usd / initial_cap, 4) if initial_cap > 0 else 0.0
    daily_pct = float(risk.daily_pnl_pct or 0.0)
    daily_pnl_usd = round(equity * daily_pct / (1.0 + daily_pct), 2) if (1.0 + daily_pct) > 1e-6 else 0.0
    unrealized_pnl_usd = round(stock_unrealized_pnl + etf_unrealized_pnl, 2)
    stock_pnl_pct = round(stock_unrealized_pnl / stock_cost_basis, 4) if stock_cost_basis > 0 else 0.0
    etf_pnl_pct = round(etf_unrealized_pnl / etf_cost_basis, 4) if etf_cost_basis > 0 else 0.0

    dual_sleeve_summary = {
        "total_equity": round(equity, 2),
        "initial_capital": round(initial_cap, 2),
        "total_pnl_usd": total_pnl_usd,
        "total_pnl_pct": total_pnl_pct,
        "daily_pnl_usd": daily_pnl_usd,
        "daily_pnl_pct": round(daily_pct, 5),
        "unrealized_pnl_usd": unrealized_pnl_usd,
        "total_positions_count": stock_count + etf_count,
        "total_invested": round(total_holdings_value, 2),
        "available_cash": round(float(risk.cash or 0.0), 2),
        "cash_reserve_pct": round(float(risk.cash_reserve_pct or 0.0), 4),
        "total_exposure_pct": total_exp_pct,
        "net_equity_exposure_pct": net_eq_exp,
        "effective_max_exposure_pct": max_exp,
        "macro_regime": macro_regime,
        "market_temperature": cached_temp,
        "stock_sleeve": {
            "market_value": round(stock_value, 2),
            "cost_basis": round(stock_cost_basis, 2),
            "unrealized_pnl": round(stock_unrealized_pnl, 2),
            "unrealized_pnl_pct": stock_pnl_pct,
            "cap_usd": round(stock_cap, 2),
            "pct_of_equity": stock_pct_eq,
            "cap_usage_pct": round(stock_value / max(stock_cap, 1.0), 4),
            "count": stock_count,
            "status": stock_status,
            "status_label": stock_label,
            "hint": stock_hint,
        },
        "etf_sleeve": {
            "market_value": round(etf_value, 2),
            "cost_basis": round(etf_cost_basis, 2),
            "unrealized_pnl": round(etf_unrealized_pnl, 2),
            "unrealized_pnl_pct": etf_pnl_pct,
            "equity_etf_value": round(etf_equity_value, 2),
            "defensive_etf_value": round(etf_defensive_value, 2),
            "cap_usd": round(etf_cap, 2),
            "pct_of_equity": etf_pct_eq,
            "cap_usage_pct": round(etf_value / max(etf_cap, 1.0), 4),
            "count": etf_count,
            "status": etf_status,
            "status_label": etf_label,
            "hint": etf_hint,
        },
        "overall_risk": {
            "level": ov_level,
            "label": ov_label,
            "market_risk_level": mkt_risk_level,
            "circuit_breaker_level": cb_level,
            "summary": ov_summary,
        },
    }

    enriched_signals = []
    for sig_d in db.list_signals(limit=50):
        sig_copy = dict(sig_d)
        sig_copy["name"] = _resolve_symbol_name(sig_copy.get("symbol", ""))
        enriched_signals.append(sig_copy)

    enriched_orders = []
    for o in broker.list_orders(limit=50):
        od = o.model_dump()
        od["name"] = _resolve_symbol_name(od.get("symbol", ""))
        enriched_orders.append(od)

    return {
        "signals": enriched_signals,
        "positions": enriched_positions,
        "etf_positions": etf_positions,
        "orders": enriched_orders,
        "risk": risk.model_dump(),
        "dual_sleeve_summary": dual_sleeve_summary,
        "last_lifecycle_check": db.load_kv("last_lifecycle_check"),
    }


@router.post("/execution/sync-alpaca")
def sync_alpaca(request: Request):
    cfg = request.app.state.config_manager.load()
    try:
        sync = request.app.state.broker.reconcile_with_alpaca(
            etf_capital_base=cfg.portfolio_allocation.etf_sleeve_capital_usd
        )
    except BrokerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"sync": sync, "watchlist": get_watchlist(request)}


@router.get("/execution/portfolio-curve")
def get_portfolio_curve(request: Request, period: str = "auto"):
    """Return actual portfolio cumulative return (%) curve benchmarked against S&P 500 (SPY)."""
    import pandas as pd

    broker = request.app.state.broker
    loader = request.app.state.data_loader
    cfg = request.app.state.config_manager.load()
    risk = broker.get_risk_status(cfg.risk_execution)

    req_period = period.strip().upper()
    if req_period not in ("AUTO", "1D", "1W", "1M", "3M", "1A"):
        req_period = "AUTO"

    hist_pts: list[dict] = []
    used_period = "1M"
    used_tf = "1D"
    base_eq = float(cfg.portfolio_allocation.total_capital_usd or 300_000.0)

    if broker.use_alpaca:
        try:
            if req_period == "AUTO":
                h1m = broker.get_portfolio_history("1M", "1D")
                if len(h1m.get("points", [])) >= 3:
                    hist_pts = h1m["points"]
                    used_period, used_tf = "1M", "1D"
                    base_eq = float(h1m.get("base_value") or base_eq)
                else:
                    h1d = broker.get_portfolio_history("1D", "15Min")
                    hist_pts = h1d.get("points", [])
                    used_period, used_tf = "1D", "15Min"
                    base_eq = float(h1d.get("base_value") or base_eq)
            else:
                h = broker.get_portfolio_history(req_period)
                hist_pts = h.get("points", [])
                used_period = h.get("period", req_period)
                used_tf = h.get("timeframe", "1D")
                base_eq = float(h.get("base_value") or base_eq)
        except Exception:
            hist_pts = []

        # Append live mark-to-market point if latest point is older or daily history hasn't closed today
        live_eq = round(float(risk.equity or 0.0), 2)
        now_ts = int(datetime.now(timezone.utc).timestamp())
        if live_eq > 0:
            if not hist_pts:
                hist_pts = [
                    {"timestamp": now_ts - 3600, "equity": round(base_eq, 2)},
                    {"timestamp": now_ts, "equity": live_eq},
                ]
            elif used_tf == "1D" and (now_ts - int(hist_pts[-1]["timestamp"]) > 3600 or abs(hist_pts[-1]["equity"] - live_eq) > 1.0):
                hist_pts.append({"timestamp": now_ts, "equity": live_eq})
    else:
        # Local paper fallback: synthesize from latest backtest or current equity
        used_period = "1M" if req_period == "AUTO" else req_period
        used_tf = "1D"
        now_ts = int(datetime.now(timezone.utc).timestamp())
        acct = request.app.state.db.load_kv("paper_account") or {}
        base_eq = float(acct.get("initial_capital") or 100_000.0)
        live_eq = round(float(risk.equity or base_eq), 2)
        hist_pts = [
            {"timestamp": now_ts - 86400, "equity": round(base_eq, 2)},
            {"timestamp": now_ts, "equity": live_eq},
        ]

    if not hist_pts:
        return {
            "broker": "alpaca" if broker.use_alpaca else "local_paper",
            "period": used_period,
            "timeframe": used_tf,
            "base_equity": round(base_eq, 2),
            "current_equity": round(float(risk.equity or base_eq), 2),
            "portfolio_return_pct": 0.0,
            "spy_return_pct": 0.0,
            "alpha_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "pnl_usd": 0.0,
            "points": [],
        }

    # Load SPY benchmark series at matching resolution
    spy_series = pd.Series(dtype=float)
    try:
        if used_tf in ("15Min", "1H"):
            itv = "15m" if used_tf == "15Min" else "1H"
            spy_df = loader.load_intraday_ohlcv("SPY", timeframe=itv)
        else:
            spy_df = loader.load_daily_ohlcv("SPY", years=2)
        if spy_df is not None and len(spy_df) > 0:
            s_idx = spy_df.index
            if getattr(s_idx, "tz", None) is None:
                s_idx = s_idx.tz_localize("UTC")
            else:
                s_idx = s_idx.tz_convert("UTC")
            spy_series = pd.Series(spy_df["close"].astype(float).to_numpy(), index=s_idx).sort_index()
            spy_series = spy_series[~spy_series.index.duplicated(keep="last")]
    except Exception:
        spy_series = pd.Series(dtype=float)

    first_eq = float(hist_pts[0]["equity"]) if hist_pts[0]["equity"] > 0 else max(base_eq, 1.0)
    # Use base_eq if it's close to first_eq (same starting capital)
    ref_eq = base_eq if (base_eq > 0 and used_period == "1D") else first_eq

    spy_vals: list[float | None] = []
    for pt in hist_pts:
        dt_utc = pd.Timestamp(int(pt["timestamp"]), unit="s", tz="UTC")
        if len(spy_series) > 0:
            pos = spy_series.index.searchsorted(dt_utc, side="right") - 1
            pos = max(0, min(pos, len(spy_series) - 1))
            spy_vals.append(float(spy_series.iloc[pos]))
        else:
            spy_vals.append(None)

    base_spy = next((v for v in spy_vals if v is not None and v > 0), None)

    curve: list[dict] = []
    peak_eq = ref_eq
    max_dd = 0.0
    for pt, sv in zip(hist_pts, spy_vals):
        eq_v = float(pt["equity"])
        if eq_v > peak_eq:
            peak_eq = eq_v
        dd = (eq_v - peak_eq) / max(peak_eq, 1e-6)
        if dd < max_dd:
            max_dd = dd

        dt_utc = datetime.fromtimestamp(int(pt["timestamp"]), tz=timezone.utc)
        lbl = dt_utc.strftime("%H:%M") if used_period == "1D" else (dt_utc.strftime("%m-%d %H:%M") if used_period == "1W" else dt_utc.strftime("%Y-%m-%d"))
        p_ret = round((eq_v / max(ref_eq, 1e-6) - 1.0) * 100.0, 3)
        s_ret = round(((sv / base_spy) - 1.0) * 100.0, 3) if (sv is not None and base_spy) else 0.0
        curve.append(
            {
                "timestamp": int(pt["timestamp"]),
                "date": lbl,
                "equity": round(eq_v, 2),
                "portfolio_return_pct": p_ret,
                "spy_return_pct": s_ret,
                "alpha_pct": round(p_ret - s_ret, 3),
            }
        )

    last_pt = curve[-1]
    return {
        "broker": "alpaca" if broker.use_alpaca else "local_paper",
        "period": used_period,
        "timeframe": used_tf,
        "base_equity": round(ref_eq, 2),
        "current_equity": last_pt["equity"],
        "portfolio_return_pct": last_pt["portfolio_return_pct"],
        "spy_return_pct": last_pt["spy_return_pct"],
        "alpha_pct": last_pt["alpha_pct"],
        "max_drawdown_pct": round(max_dd * 100.0, 2),
        "pnl_usd": round(last_pt["equity"] - ref_eq, 2),
        "points": curve,
    }


@router.post("/execution/run-lifecycle")
def run_lifecycle_check(request: Request):
    result = request.app.state.orchestrator.run_position_lifecycle_check()
    return {"lifecycle": result, "watchlist": get_watchlist(request)}


def _build_sector_lookup(request: Request, extra_symbols: list[str] | None = None) -> dict[str, str]:
    """Build symbol -> sector map from local constituents cache and metadata cache without network I/O."""
    loader = request.app.state.data_loader
    broker = request.app.state.broker
    sector_map: dict[str, str] = {}
    const_file = loader.cache_dir / "index_constituents.json"
    if const_file.exists():
        try:
            import json

            raw = json.loads(const_file.read_text(encoding="utf-8"))
            items = raw.get("items") if isinstance(raw, dict) else None
            if isinstance(items, dict):
                for sym, info in items.items():
                    sec = str((info or {}).get("sector") or "").strip()
                    if sec:
                        sector_map[sym.upper()] = sec
        except Exception:
            pass
    check_syms = {p.symbol.upper() for p in broker.list_positions()}
    for s in extra_symbols or []:
        if s:
            check_syms.add(str(s).upper())
    for sym in check_syms:
        if sym not in sector_map:
            meta = loader.get_cached_metadata_fast(sym)
            if meta and getattr(meta, "sector", None):
                sector_map[sym] = str(meta.sector).strip()
    return sector_map


@router.post("/execution/approve/{signal_id}")
def approve_signal(signal_id: str, request: Request):
    db = request.app.state.db
    broker = request.app.state.broker
    cfg = request.app.state.config_manager.load()
    with _SIGNAL_QUEUE_LOCK:
        sig = db.get_signal(signal_id)
        if not sig:
            raise HTTPException(status_code=404, detail="未找到该入场信号")
        if sig["status"] == "executed":
            raise HTTPException(status_code=400, detail="该信号已执行，禁止重复下单")
        if sig["status"] != "pending_approval":
            raise HTTPException(
                status_code=400, detail=f"该信号状态为 {sig['status']}，不可审批下单"
            )
        sector_map = _build_sector_lookup(request, [sig["symbol"]])
        try:
            order, pos = broker.submit_entry_order(
                symbol=sig["symbol"],
                asset_type=sig.get("asset_type", "stock"),
                qty=int(sig["suggested_shares"]),
                limit_price=float(sig["entry_price"]),
                stop_price=float(sig["initial_stop_price"]),
                risk_cfg=cfg.risk_execution,
                reason=f"Semi-Auto Web 人工审批下单 ({sig['signal_type']})",
                strategy_style=sig.get("strategy_style", "swing_3stage"),
                sector=sector_map.get(sig["symbol"].upper()),
                sector_map=sector_map,
            )
        except BrokerError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        db.update_signal_status(signal_id, "executed")
        db.expire_other_pending_signals(sig["symbol"], exclude_signal_id=signal_id)
    return {"order": order, "position": pos}


@router.post("/execution/reject/{signal_id}")
def reject_signal(signal_id: str, request: Request):
    sig = request.app.state.db.update_signal_status(signal_id, "rejected")
    if not sig:
        raise HTTPException(status_code=404, detail="未找到该入场信号")
    return {"signal": sig}


@router.post("/execution/positions/{symbol}/close")
def close_position(symbol: str, payload: ClosePositionRequest, request: Request):
    try:
        order = request.app.state.broker.close_position(
            symbol.upper(), qty=payload.qty, reason=payload.reason
        )
        return {"order": order}
    except BrokerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/execution/positions/{symbol}/pyramid-add")
def pyramid_add_position(symbol: str, payload: PyramidAddRequest, request: Request):
    sym = symbol.upper()
    cfg = request.app.state.config_manager.load()
    db = request.app.state.db
    broker = request.app.state.broker
    loader = request.app.state.data_loader

    pos_raw = db.get_position(sym)
    if not pos_raw:
        raise HTTPException(status_code=404, detail=f"未持有 {sym}，无法执行金字塔加仓")
    from app.schemas.models import PositionState

    pos = PositionState.model_validate(pos_raw)
    df = loader.load_daily_ohlcv(sym)
    bench_df = loader.load_daily_ohlcv(cfg.universe.benchmark)
    snap = build_technical_snapshot(sym, df, cfg.indicator_filters, benchmark_df=bench_df)
    risk = broker.get_risk_status(cfg.risk_execution)

    eval_sum = evaluate_position_rules(
        symbol=sym,
        daily_df=df,
        technical=snap,
        rules_cfg=cfg.dynamic_rules,
        position=pos,
        account_equity=risk.equity,
        max_position_pct=cfg.risk_execution.max_position_pct,
    )
    add_qty = payload.qty or eval_sum.suggested_add_shares
    if not eval_sum.pyramiding_eligible or add_qty <= 0:
        raise HTTPException(
            status_code=400,
            detail=eval_sum.pyramiding_block_reason or "不满足金字塔加仓风控条件",
        )
    sector_map = _build_sector_lookup(request, [sym])
    try:
        order, updated_pos = broker.submit_entry_order(
            symbol=sym,
            asset_type=pos.asset_type,
            qty=add_qty,
            limit_price=snap.close,
            stop_price=max(pos.current_stop_price, pos.avg_entry_price),
            risk_cfg=cfg.risk_execution,
            allow_pyramid_add=True,
            reason="回踩 20 日线高概率金字塔加仓",
            sector=sector_map.get(sym),
            sector_map=sector_map,
        )
        return {"order": order, "position": updated_pos}
    except BrokerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/risk/status")
def get_risk_status(request: Request):
    cfg = request.app.state.config_manager.load()
    return request.app.state.broker.get_risk_status(cfg.risk_execution)


@router.post("/risk/circuit-breaker")
def toggle_circuit_breaker(payload: CircuitBreakerRequest, request: Request):
    request.app.state.broker.set_manual_halt(payload.halted)
    cfg = request.app.state.config_manager.load()
    return request.app.state.broker.get_risk_status(cfg.risk_execution)


@router.post("/risk/flatten-all")
def flatten_all(request: Request):
    orders = request.app.state.broker.flatten_all_positions(reason="Web 一键紧急平仓")
    return {"closed_orders": orders}


# ---------------------------------------------------------------------------
# Core-Satellite Dual-Sleeve ETF Portfolio (Bull / Neutral / Bear Allocation)
# ---------------------------------------------------------------------------


class EtfAllocationUpdateRequest(BaseModel):
    total_capital_usd: float | None = None
    stock_sleeve_cap_usd: float | None = None
    etf_sleeve_capital_usd: float | None = None
    active_regime: Literal["bull", "neutral", "bear"] | None = None
    market_temp_history_years: Literal[10, 15] | None = None
    defensive_target_pct: float | None = None
    max_equity_pct: float | None = None
    min_cash_pct: float | None = None


class EtfOrderRequest(BaseModel):
    symbol: str
    side: Literal["buy", "sell"]
    amount_usd: float | None = None
    qty: int | None = None
    bucket_override: Literal["defensive", "equity_broad"] | None = None
    sync_to_alpaca: bool = True
    reason: str = ""


class EtfPlanUpdateRequest(BaseModel):
    strategy_mode: Literal["strategy_a", "strategy_b", "strategy_c"] | None = None
    pyramid: dict | None = None
    dca: dict | None = None
    reset_anchor_to_live: bool = False


class EtfExecuteSuggestionRequest(BaseModel):
    symbol: str
    side: Literal["buy", "sell"]
    amount_usd: float
    bucket: Literal["defensive", "equity_broad"]
    source: Literal["pyramid", "dca", "rebalance"] = "rebalance"
    tier: int | None = None
    inject_cashflow: bool = False
    sync_to_alpaca: bool = True
    reason: str = ""
    source_label: str = ""


class EtfAutoExecuteRequest(BaseModel):
    sync_to_alpaca: bool = True
    sides: list[Literal["buy", "sell"]] = Field(default_factory=lambda: ["buy", "sell"])
    reset_ledger_first: bool = False


def _compute_live_etf_market_temp(
    loader,
    spy_df=None,
    force_refresh: bool = False,
    history_years: int = 10,
) -> dict:
    if spy_df is None:
        spy_df = loader.load_daily_ohlcv("SPY", years=history_years, force_refresh=force_refresh)

    def _safe_daily(s: str):
        try:
            return s, loader.load_daily_ohlcv(s, years=history_years, force_refresh=force_refresh)
        except Exception:
            return s, None

    with ThreadPoolExecutor(max_workers=4) as pool:
        fetched = dict(pool.map(_safe_daily, ["QQQ", "^VIX", "^TNX", "TLT"]))

    spy_meta = loader.load_metadata("SPY", "etf", spy_df)
    pe_is_live = bool(spy_meta.pe_ratio and 8.0 <= float(spy_meta.pe_ratio) <= 60.0)
    return compute_us_market_temperature(
        spy_df=spy_df,
        qqq_df=fetched.get("QQQ"),
        vix_df=fetched.get("^VIX"),
        tnx_df=fetched.get("^TNX"),
        tlt_df=fetched.get("TLT"),
        spy_pe=spy_meta.pe_ratio,
        spy_pe_source="yfinance ETF口径" if pe_is_live else "默认估算 (24.5)",
        window_years=history_years,
    )


@router.get("/etf-sleeve/status")
def get_etf_sleeve_status(request: Request, force_refresh: bool = Query(False)):
    cfg = request.app.state.config_manager.load()
    loader = request.app.state.data_loader
    broker = request.app.state.broker
    mgr = EtfSleeveManager(request.app.state.db)

    history_years = int(getattr(cfg.portfolio_allocation, "market_temp_history_years", 10) or 10)
    spy_df = loader.load_daily_ohlcv("SPY", years=history_years, force_refresh=force_refresh)
    market_temp = _compute_live_etf_market_temp(
        loader,
        spy_df=spy_df,
        force_refresh=force_refresh,
        history_years=history_years,
    )
    request.app.state.db.save_kv("latest_etf_market_temp", market_temp)
    stock_risk = broker.get_risk_status(cfg.risk_execution)
    stock_invested = sum(p.qty * p.current_price for p in broker.list_positions())

    # Refresh live prices for held ETFs + core plan symbols
    state_raw = request.app.state.db.load_kv(EtfSleeveManager.KV_KEY) or {}
    held_syms = set((state_raw.get("positions") or {}).keys())
    plan_raw = mgr.load_plan(spy_price=float(spy_df["close"].iloc[-1]))
    plan_syms = {
        "SPY",
        "SGOV",
        str(plan_raw["pyramid"].get("voo_symbol", "VOO")).upper(),
        str(plan_raw["pyramid"].get("qqq_symbol", "QQQ")).upper(),
        str(plan_raw["dca"].get("defensive_symbol", "IEF")).upper(),
        str(plan_raw["dca"].get("equity_symbol", "VOO")).upper(),
        str(plan_raw["dca"].get("cash_etf_symbol", "SGOV")).upper(),
    }
    price_lookup: dict[str, float] = {"SPY": float(spy_df["close"].iloc[-1])}

    def _fetch_price(sym: str) -> tuple[str, float | None]:
        try:
            df = loader.load_daily_ohlcv(sym, years=1, force_refresh=force_refresh)
            return sym, float(df["close"].iloc[-1])
        except Exception:
            return sym, None

    target_syms = sorted((held_syms | plan_syms) - {"SPY"})
    with ThreadPoolExecutor(max_workers=6) as pool:
        for sym, px in pool.map(_fetch_price, target_syms):
            if px is not None:
                price_lookup[sym] = px

    status = mgr.get_status(
        alloc_cfg=cfg.portfolio_allocation,
        price_lookup=price_lookup,
        spy_df=spy_df,
        stock_sleeve_equity=stock_risk.equity,
        stock_sleeve_invested=stock_invested,
        market_temperature=market_temp,
    )
    status["market_temperature"] = market_temp
    status["history_years"] = history_years
    status["data_start_date"] = str(spy_df.index[0])[:10] if len(spy_df) > 0 else ""
    status["data_bars"] = int(len(spy_df))
    status["data_updated_at"] = datetime.now(timezone.utc).isoformat()
    status["latest_market_date"] = str(spy_df.index[-1])[:10] if len(spy_df) > 0 else ""
    status["force_refreshed"] = force_refresh
    status["broker_connected"] = bool(broker.use_alpaca)
    plan_view, daily_review = mgr.build_plan_and_daily_review(status, price_lookup)
    status["plan"] = plan_view
    status["daily_review"] = daily_review
    return status


@router.put("/etf-sleeve/plan")
def update_etf_sleeve_plan(payload: EtfPlanUpdateRequest, request: Request):
    loader = request.app.state.data_loader
    mgr = EtfSleeveManager(request.app.state.db)
    spy_df = loader.load_daily_ohlcv("SPY", years=1)
    spy_live = float(spy_df["close"].iloc[-1])
    cur = mgr.load_plan(spy_price=spy_live)

    if payload.strategy_mode is not None:
        cur["strategy_mode"] = payload.strategy_mode
    if payload.pyramid is not None:
        cur["pyramid"] = {**cur["pyramid"], **payload.pyramid}
    if payload.dca is not None:
        cur["dca"] = {**cur["dca"], **payload.dca}
    if payload.reset_anchor_to_live:
        cur["pyramid"]["anchor_price"] = round(spy_live, 2)
        for t in cur["pyramid"].get("tiers", []):
            t["executed"] = False

    mgr.save_plan(cur)
    return get_etf_sleeve_status(request)


@router.post("/etf-sleeve/execute-suggestion")
def execute_etf_suggestion(payload: EtfExecuteSuggestionRequest, request: Request):
    cfg = request.app.state.config_manager.load()
    loader = request.app.state.data_loader
    mgr = EtfSleeveManager(request.app.state.db)

    sym = payload.symbol.strip().upper()
    df = loader.load_daily_ohlcv(sym, years=1)
    last_price = float(df["close"].iloc[-1])
    market_temp = _compute_live_etf_market_temp(loader)

    # If this is a monthly DCA cashflow suggestion, inject the new monthly cashflow first
    if payload.source == "dca" and payload.inject_cashflow and payload.side == "buy":
        mgr.deposit_cash(payload.amount_usd, cfg.portfolio_allocation, note=f"月度定投现金流注入 ({sym})")

    try:
        order = mgr.submit_order(
            symbol=sym,
            side=payload.side,
            amount_usd=payload.amount_usd,
            qty=None,
            price=last_price,
            alloc_cfg=cfg.portfolio_allocation,
            bucket_override=payload.bucket,
            market_temperature=market_temp,
            broker=request.app.state.broker,
            sync_to_alpaca=payload.sync_to_alpaca,
            reason=payload.reason,
            source=payload.source,
            source_label=payload.source_label or payload.source,
        )
    except EtfSleeveError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if payload.source == "pyramid" and payload.tier is not None:
        mgr.mark_pyramid_tier_executed(payload.tier)
    elif payload.source == "dca":
        plan = mgr.load_plan()
        plan["dca"]["last_dca_month"] = datetime.now(timezone.utc).strftime("%Y-%m")
        mgr.save_plan(plan)

    return {"order": order, "status": get_etf_sleeve_status(request)}


@router.put("/etf-sleeve/config")
def update_etf_sleeve_config(payload: EtfAllocationUpdateRequest, request: Request):
    cfg = request.app.state.config_manager.load()
    alloc = cfg.portfolio_allocation
    if payload.total_capital_usd is not None:
        alloc.total_capital_usd = payload.total_capital_usd
    if payload.stock_sleeve_cap_usd is not None:
        alloc.stock_sleeve_cap_usd = payload.stock_sleeve_cap_usd
    if payload.etf_sleeve_capital_usd is not None:
        alloc.etf_sleeve_capital_usd = payload.etf_sleeve_capital_usd
    if alloc.stock_sleeve_cap_usd + alloc.etf_sleeve_capital_usd > alloc.total_capital_usd + 1.0:
        raise HTTPException(
            status_code=400,
            detail=f"股票仓 (${alloc.stock_sleeve_cap_usd:,.0f}) + ETF 仓 (${alloc.etf_sleeve_capital_usd:,.0f}) 不能超过总资金 (${alloc.total_capital_usd:,.0f})",
        )
    if payload.active_regime is not None:
        alloc.active_regime = payload.active_regime
    if payload.market_temp_history_years is not None:
        alloc.market_temp_history_years = payload.market_temp_history_years

    cur_reg = alloc.regimes[alloc.active_regime]
    if payload.defensive_target_pct is not None:
        cur_reg.defensive_target_pct = payload.defensive_target_pct
    if payload.max_equity_pct is not None:
        cur_reg.max_equity_pct = payload.max_equity_pct
    if payload.min_cash_pct is not None:
        cur_reg.min_cash_pct = payload.min_cash_pct

    request.app.state.config_manager.save(cfg)
    return get_etf_sleeve_status(request)


@router.post("/etf-sleeve/order")
def submit_etf_sleeve_order(payload: EtfOrderRequest, request: Request):
    cfg = request.app.state.config_manager.load()
    loader = request.app.state.data_loader
    mgr = EtfSleeveManager(request.app.state.db)

    sym = payload.symbol.strip().upper()
    df = loader.load_daily_ohlcv(sym, years=1)
    last_price = float(df["close"].iloc[-1])
    market_temp = _compute_live_etf_market_temp(loader)

    try:
        order = mgr.submit_order(
            symbol=sym,
            side=payload.side,
            amount_usd=payload.amount_usd,
            qty=payload.qty,
            price=last_price,
            alloc_cfg=cfg.portfolio_allocation,
            bucket_override=payload.bucket_override,
            market_temperature=market_temp,
            broker=request.app.state.broker,
            sync_to_alpaca=payload.sync_to_alpaca,
            reason=payload.reason,
            source="manual",
            source_label="手动下单",
        )
    except EtfSleeveError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {"order": order, "status": get_etf_sleeve_status(request)}


@router.post("/etf-sleeve/reset-ledger")
def reset_etf_sleeve_ledger(request: Request):
    cfg = request.app.state.config_manager.load()
    mgr = EtfSleeveManager(request.app.state.db)
    mgr.reset_ledger_to_cash(cfg.portfolio_allocation)
    return {"reset": True, "status": get_etf_sleeve_status(request)}


@router.post("/etf-sleeve/auto-execute")
def auto_execute_etf_sleeve(payload: EtfAutoExecuteRequest, request: Request):
    cfg = request.app.state.config_manager.load()
    broker = request.app.state.broker
    mgr = EtfSleeveManager(request.app.state.db)

    if payload.reset_ledger_first:
        mgr.reset_ledger_to_cash(cfg.portfolio_allocation)

    status = get_etf_sleeve_status(request, force_refresh=False)
    market_temp = status.get("market_temperature")
    executed_orders: list[dict] = []
    skipped: list[dict] = []

    for sug in status.get("daily_review") or []:
        if sug.get("side") not in payload.sides:
            continue
        sym = str(sug.get("symbol", "")).strip().upper()
        if not sym:
            continue
        try:
            if sug.get("source") == "dca" and sug.get("inject_cashflow") and sug.get("side") == "buy":
                mgr.deposit_cash(
                    float(sug["amount_usd"]),
                    cfg.portfolio_allocation,
                    note=f"月度定投现金流注入 ({sym})",
                )
            order = mgr.submit_order(
                symbol=sym,
                side=sug["side"],
                amount_usd=float(sug["amount_usd"]),
                qty=None,
                price=float(sug["price"]),
                alloc_cfg=cfg.portfolio_allocation,
                bucket_override=sug.get("bucket"),
                market_temperature=market_temp,
                broker=broker,
                sync_to_alpaca=payload.sync_to_alpaca,
                reason=str(sug.get("reason") or ""),
                source=str(sug.get("source") or "rebalance"),
                source_label=str(sug.get("source_label") or "策略自动执行"),
            )
            if sug.get("source") == "pyramid" and sug.get("tier") is not None:
                mgr.mark_pyramid_tier_executed(int(sug["tier"]))
            elif sug.get("source") == "dca":
                plan = mgr.load_plan()
                plan["dca"]["last_dca_month"] = datetime.now(timezone.utc).strftime("%Y-%m")
                mgr.save_plan(plan)
            executed_orders.append(order)
        except EtfSleeveError as exc:
            skipped.append(
                {
                    "symbol": sym,
                    "source_label": sug.get("source_label", ""),
                    "reason": str(exc),
                }
            )

    return {
        "executed": executed_orders,
        "skipped": skipped,
        "journal_path": str(request.app.state.db.db_path.parent / "etf_trade_journal.md"),
        "status": get_etf_sleeve_status(request),
    }


# ---------------------------------------------------------------------------
# TradingView-Style Market Candles, Major US Indices & Autocomplete Search
# ---------------------------------------------------------------------------


def _df_to_chart_payload(df, is_intraday: bool) -> list[dict]:
    ind = compute_indicators_df(df)
    n = len(ind)
    if n == 0:
        return []

    times = [int(ts.timestamp()) for ts in ind.index] if is_intraday else [str(ts)[:10] for ts in ind.index]

    def _num(col: str, digits: int) -> list[float]:
        return np.round(ind[col].to_numpy(dtype=float), digits).tolist()

    def _flag(col: str) -> list[bool]:
        if col in ind.columns:
            return ind[col].fillna(False).astype(bool).tolist()
        return [False] * n

    return [
        {
            "time": t,
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": v,
            "ma5": m5,
            "ma10": m10,
            "ma20": m20,
            "ma50": m50,
            "ma60": m60,
            "ma120": m120,
            "ema20": e20,
            "ema50": e50,
            "ema200": e200,
            "boll_upper": bu,
            "boll_mid": bm,
            "boll_lower": bl,
            "vwap": vw,
            "macd": mc,
            "macd_signal": mcs,
            "macd_hist": mch,
            "macd2": mc2,
            "macd_second_gold_cross": msgc,
            "macd_kdj_gold_cross": mkgc,
            "rsi14": r14,
            "adx14": a14,
            "atr14": at14,
            "kdj_k": kk,
            "kdj_d": kd,
            "kdj_j": kj,
            "obv": ob,
            "cci20": cc,
            "obos_trend": ot,
            "obos_rsi21": or21,
            "obos_oversold_sig": oos,
            "obos_risk_sig": ors,
        }
        for (
            t,
            o,
            h,
            l,
            c,
            v,
            m5,
            m10,
            m20,
            m50,
            m60,
            m120,
            e20,
            e50,
            e200,
            bu,
            bm,
            bl,
            vw,
            mc,
            mcs,
            mch,
            mc2,
            msgc,
            mkgc,
            r14,
            a14,
            at14,
            kk,
            kd,
            kj,
            ob,
            cc,
            ot,
            or21,
            oos,
            ors,
        ) in zip(
            times,
            _num("open", 4),
            _num("high", 4),
            _num("low", 4),
            _num("close", 4),
            _num("volume", 2),
            _num("ma5", 4),
            _num("ma10", 4),
            _num("ma20", 4),
            _num("ma50", 4),
            _num("ma60", 4),
            _num("ma120", 4),
            _num("ema20", 4),
            _num("ema50", 4),
            _num("ema200", 4),
            _num("boll_upper", 4),
            _num("boll_mid", 4),
            _num("boll_lower", 4),
            _num("vwap", 4),
            _num("macd", 4),
            _num("macd_signal", 4),
            _num("macd_hist", 4),
            _num("macd2", 4),
            _flag("macd_second_gold_cross"),
            _flag("macd_kdj_gold_cross"),
            _num("rsi14", 2),
            _num("adx14", 2),
            _num("atr14", 4),
            _num("kdj_k", 2),
            _num("kdj_d", 2),
            _num("kdj_j", 2),
            _num("obv", 2),
            _num("cci20", 2),
            _num("obos_trend", 2),
            _num("obos_rsi21", 2),
            _flag("obos_oversold_sig"),
            _flag("obos_risk_sig"),
        )
    ]


@router.get("/market/indices")
def get_major_indices(
    request: Request,
    interval: Literal["15m", "30m", "1H", "1D", "1W", "1M"] = Query("1D"),
    refresh: bool = Query(False),
):
    """Synced timeframe candlesticks for S&P 500 (^GSPC), NASDAQ (^IXIC), and PHLX Semiconductor (^SOX)."""
    loader = request.app.state.data_loader
    cache_key = (interval, id(loader))
    now_ts = time.monotonic()
    if not refresh:
        with _CHART_CACHE_LOCK:
            cached = _CHART_INDICES_CACHE.get(cache_key)
            if cached and (now_ts - cached[0]) < _CHART_CACHE_TTL_SEC:
                return cached[1]

    is_intraday = interval in ("15m", "30m", "1H")
    specs = [
        {"symbol": "^GSPC", "label": "标普 500 (S&P 500)"},
        {"symbol": "^IXIC", "label": "纳斯达克 (NASDAQ)"},
        {"symbol": "^SOX", "label": "费城半导体 (PHLX SOX)"},
    ]
    out = []
    for sp in specs:
        df = loader.load_candles_for_interval(
            sp["symbol"], interval=interval, force_refresh=refresh, allow_stale=not refresh
        )
        candles = _df_to_chart_payload(df, is_intraday=is_intraday)
        last = candles[-1] if candles else None
        prev = candles[-2] if len(candles) >= 2 else last
        change_pct = (
            round((last["close"] / prev["close"] - 1.0) * 100.0, 2)
            if last and prev and prev["close"] > 0
            else 0.0
        )
        out.append(
            {
                "symbol": sp["symbol"],
                "label": sp["label"],
                "interval": interval,
                "is_intraday": is_intraday,
                "last_close": last["close"] if last else 0.0,
                "change_pct": change_pct,
                "candles": candles,
            }
        )
    payload = {"indices": out}
    with _CHART_CACHE_LOCK:
        _CHART_INDICES_CACHE[cache_key] = (time.monotonic(), payload)
    return payload


@router.get("/market/candles/{symbol}")
def get_market_candles(
    symbol: str,
    request: Request,
    interval: Literal["15m", "30m", "1H", "1D", "1W", "1M"] = Query("1D"),
    refresh: bool = Query(False),
):
    sym = symbol.strip().upper()
    loader = request.app.state.data_loader
    cache_key = (sym, interval, id(loader))
    now_ts = time.monotonic()
    if not refresh:
        with _CHART_CACHE_LOCK:
            cached = _CHART_CANDLES_CACHE.get(cache_key)
            if cached and (now_ts - cached[0]) < _CHART_CACHE_TTL_SEC:
                return cached[1]

    cfg = request.app.state.config_manager.load()
    allow_stale = not refresh

    df = loader.load_candles_for_interval(
        sym, interval=interval, force_refresh=refresh, allow_stale=allow_stale
    )
    is_intraday = interval in ("15m", "30m", "1H")
    candles = _df_to_chart_payload(df, is_intraday=is_intraday)

    # Resolve full company name, asset type & fundamentals
    asset_type: Literal["stock", "etf"] = "etf" if sym in cfg.universe.etfs else "stock"
    ref = BUILTIN_METADATA.get(sym)
    fundamentals: dict | None = None
    if sym.startswith("^") and ref:
        name = str(ref.get("name", sym))
        asset_type = ref.get("type", asset_type)
        sector = str(ref.get("sector", ""))
    else:
        daily_df = (
            df
            if interval == "1D"
            else loader.load_daily_ohlcv(sym, years=1, allow_stale=allow_stale)
        )
        meta = loader.load_metadata(sym, asset_type, daily_df, allow_stale=allow_stale)
        name = (ref.get("name") if ref else None) or meta.name or sym
        asset_type = (ref.get("type") if ref else None) or meta.asset_type
        sector = meta.sector or (str(ref.get("sector", "")) if ref else "")
        fundamentals = {
            "market_cap_usd": meta.market_cap_usd,
            "aum_usd": meta.aum_usd,
            "pe_ratio": meta.pe_ratio,
            "forward_pe": meta.forward_pe,
            "pb_ratio": meta.pb_ratio,
            "ps_ratio": meta.ps_ratio,
            "dividend_yield": meta.dividend_yield,
            "roe": meta.roe,
            "revenue_growth": meta.revenue_growth,
            "expense_ratio": meta.expense_ratio,
            "week52_high": meta.week52_high,
            "week52_low": meta.week52_low,
            "turnover_rate": meta.turnover_rate,
            "latest_volume": meta.latest_volume,
            "latest_dollar_volume": meta.latest_dollar_volume,
        }

    last = candles[-1] if candles else None
    prev = candles[-2] if len(candles) >= 2 else last
    change_pct = (
        round((last["close"] / prev["close"] - 1.0) * 100.0, 2)
        if last and prev and prev["close"] > 0
        else 0.0
    )

    monthly_trend_overlay = None
    if interval == "1D":
        try:
            from app.core.monthly_trend_engine import build_monthly_trend_chart_overlay

            monthly_trend_overlay = build_monthly_trend_chart_overlay(df, allow_m4=True, enable_b1_o1=True)
        except Exception:
            monthly_trend_overlay = None

    payload = {
        "symbol": sym,
        "name": name,
        "asset_type": asset_type,
        "sector": sector,
        "interval": interval,
        "is_intraday": is_intraday,
        "last_close": last["close"] if last else 0.0,
        "change_pct": change_pct,
        "fundamentals": fundamentals,
        "candles": candles,
        "monthly_trend_overlay": monthly_trend_overlay,
    }
    with _CHART_CACHE_LOCK:
        if len(_CHART_CANDLES_CACHE) >= 64:
            oldest_key = min(_CHART_CANDLES_CACHE, key=lambda k: _CHART_CANDLES_CACHE[k][0])
            _CHART_CANDLES_CACHE.pop(oldest_key, None)
        _CHART_CANDLES_CACHE[cache_key] = (time.monotonic(), payload)
    return payload


@router.get("/market/search")
def search_market_tickers(request: Request, q: str = Query("")):
    loader = request.app.state.data_loader
    return {"results": loader.search_tickers(q, limit=12)}


_CAT_CHINA = {"BABA", "PDD", "JD", "BIDU", "NIO", "XPEV", "LI", "BILI", "TME", "NTES", "FUTU", "TCOM", "ZTO", "YUMC", "TCEHY", "KWEB", "FXI", "MCHI"}
_CAT_SEMI = {"NVDA", "AMD", "AVGO", "TSM", "ASML", "MU", "QCOM", "ARM", "AMAT", "LRCX", "KLAC", "INTC", "TXN", "ADI", "MRVL", "ON", "NXPI", "SMH", "SOXX"}
_CAT_SOFTWARE = {"MSFT", "ORCL", "CRM", "ADBE", "NOW", "INTU", "PLTR", "PANW", "CRWD", "FTNT", "SNOW", "DDOG", "NET", "SNPS", "CDNS", "APP", "SHOP", "SAP", "WDAY", "TEAM", "ZS"}
_CAT_FINANCE = {"JPM", "V", "MA", "BAC", "WFC", "GS", "MS", "BLK", "SPGI", "AXP", "C", "SCHW", "CB", "PGR", "MMC", "ICE", "CME", "KKR", "BX", "APO", "PYPL", "COIN", "BRK-B"}
_CAT_HEALTH = {"LLY", "UNH", "JNJ", "ABBV", "MRK", "TMO", "ABT", "DHR", "AMGN", "ISRG", "PFE", "BMY", "GILD", "VRTX", "REGN", "SYK", "BSX", "ELV", "CI", "HCA", "NVO"}
_CAT_TECH = {"AAPL", "AMZN", "META", "GOOGL", "GOOG", "TSLA", "NFLX", "CSCO", "IBM", "ACN", "ANET", "DELL", "SMCI", "UBER", "ABNB", "BKNG", "SPOT", "MELI"}
_CAT_TRADITIONAL = {
    "WMT", "COST", "HD", "PG", "KO", "PEP", "MCD", "DIS", "NKE", "SBUX",
    "LOW", "TJX", "CMG", "TGT", "PM", "MO", "CL", "MDLZ", "MAR", "HLT",
    "GE", "CAT", "RTX", "HON", "UNP", "DE", "LMT", "BA", "ETN", "PH",
    "XOM", "CVX", "COP", "SLB", "EOG", "OXY", "MPC", "PSX", "LIN", "FCX",
}


def classify_stock_category(symbol: str, sector: str = "", name: str = "", asset_type: str = "stock") -> str:
    """Auto-classify US stocks into: 软件 / 半导体 / 金融 / 医药 / 科技 / 传统行业 / 中概股 (default 美股)."""
    sym = symbol.strip().upper()
    if asset_type == "etf":
        return "ETF"
    if sym in _CAT_CHINA:
        return "中概股"
    if sym in _CAT_SEMI:
        return "半导体"
    if sym in _CAT_SOFTWARE:
        return "软件"
    if sym in _CAT_FINANCE:
        return "金融"
    if sym in _CAT_HEALTH:
        return "医药"
    if sym in _CAT_TECH:
        return "科技"
    if sym in _CAT_TRADITIONAL:
        return "传统行业"

    low = f"{sector} {name}".lower()
    if any(k in low for k in ("china", "chinese", "hong kong", "alibaba", "baidu", "jd.com", "pdd")):
        return "中概股"
    if any(k in low for k in ("semiconductor", "chip", "foundry", "wafer")):
        return "半导体"
    if any(k in low for k in ("software", "saas", "cybersecurity", "cloud")):
        return "软件"
    if any(k in low for k in ("financial", "bank", "insurance", "capital", "credit", "broker")):
        return "金融"
    if any(k in low for k in ("health", "pharma", "biotech", "medical", "therapeutics")):
        return "医药"
    if any(k in low for k in ("technology", "communication", "internet", "media", "electronic", "ai")):
        return "科技"
    if any(k in low for k in ("consumer", "industrial", "energy", "material", "defense", "aerospace", "retail", "utility", "oil", "gas", "food", "beverage")):
        return "传统行业"
    return "美股"


@router.get("/market/pool-meta")
def get_pool_metadata(request: Request):
    """Return full company names & auto-classified Chinese industry categories for all pool symbols."""
    cfg = request.app.state.config_manager.load()
    loader = request.app.state.data_loader
    overrides: dict[str, str] = request.app.state.db.load_kv("pool_category_overrides") or {}
    items: dict[str, dict] = {}

    all_pairs: list[tuple[str, str]] = [(s, "stock") for s in cfg.universe.stocks] + [
        (e, "etf") for e in cfg.universe.etfs
    ]

    for sym, atype in all_pairs:
        ref = BUILTIN_METADATA.get(sym)
        if ref:
            name = str(ref.get("name", sym))
            sector = str(ref.get("sector", ""))
            real_type = str(ref.get("type", atype))
        else:
            meta = loader.get_cached_metadata_fast(sym)
            name = meta.name if meta and meta.name else sym
            sector = meta.sector if meta else ""
            real_type = meta.asset_type if meta else atype

        auto_cat = classify_stock_category(sym, sector=sector, name=name, asset_type=real_type)
        items[sym] = {
            "symbol": sym,
            "name": name,
            "sector": sector,
            "asset_type": real_type,
            "category": overrides.get(sym, auto_cat),
        }

    return {"items": items}


class CategoryOverrideRequest(BaseModel):
    symbol: str
    category: str


@router.put("/market/pool-category")
def set_pool_category(payload: CategoryOverrideRequest, request: Request):
    """Persist user's manual industry category override for a stock in the watchlist."""
    sym = payload.symbol.strip().upper()
    cat = payload.category.strip()
    if not sym or not cat:
        raise HTTPException(status_code=400, detail="symbol 和 category 不能为空")
    db = request.app.state.db
    overrides: dict[str, str] = db.load_kv("pool_category_overrides") or {}
    overrides[sym] = cat
    db.save_kv("pool_category_overrides", overrides)
    return {"symbol": sym, "category": cat}


def _resolve_company_name(symbol: str, request: Request) -> str:
    sym = symbol.strip().upper()
    ref = BUILTIN_METADATA.get(sym)
    if ref and ref.get("name"):
        return str(ref["name"])
    loader = request.app.state.data_loader
    cached = loader._metadata_cache.get(sym)
    if cached and cached[1].name:
        return cached[1].name
    try:
        df = loader.load_daily_ohlcv(sym, years=1)
        meta = loader.load_metadata(sym, "stock", df)
        return meta.name or sym
    except Exception:
        return sym


@router.get("/market/news/{symbol}")
def get_market_news(symbol: str, request: Request, refresh: bool = Query(False)):
    from app.core.intel_feed import get_symbol_news

    loader = request.app.state.data_loader
    cname = _resolve_company_name(symbol, request)
    return get_symbol_news(symbol, mode=loader.mode, refresh=refresh, company_name=cname)


@router.get("/market/forum/{symbol}")
def get_market_forum(
    symbol: str,
    request: Request,
    refresh: bool = Query(False),
    sort: Literal["hot", "new"] = Query("hot"),
):
    from app.core.intel_feed import get_symbol_forum

    loader = request.app.state.data_loader
    cname = _resolve_company_name(symbol, request)
    return get_symbol_forum(symbol, mode=loader.mode, refresh=refresh, sort=sort, company_name=cname)


# ---------------------------------------------------------------------------
# Custom Imported Indicators (Formula Code -> Screening + Sub-Chart Plotting)
# ---------------------------------------------------------------------------


class CustomIndicatorPayload(BaseModel):
    id: str
    name: str
    description: str = ""
    code: str
    enabled: bool = True


class CustomIndicatorPreviewRequest(BaseModel):
    symbol: str = "AAPL"
    interval: Literal["15m", "30m", "1H", "1D", "1W", "1M"] = "1D"
    indicator_id: str | None = None
    code: str | None = None


@router.get("/indicators/custom")
def list_custom_indicators(request: Request):
    return {"indicators": request.app.state.custom_indicators.list_indicators()}


@router.post("/indicators/custom")
def save_custom_indicator(payload: CustomIndicatorPayload, request: Request):
    try:
        saved = request.app.state.custom_indicators.save_indicator(
            indicator_id=payload.id,
            name=payload.name,
            description=payload.description,
            code=payload.code,
            enabled=payload.enabled,
        )
        return {"indicator": saved}
    except CustomIndicatorError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/indicators/custom/{indicator_id}")
def delete_custom_indicator(indicator_id: str, request: Request):
    ok = request.app.state.custom_indicators.delete_indicator(indicator_id)
    if not ok:
        raise HTTPException(status_code=404, detail="未找到该自定义指标")
    return {"deleted": indicator_id}


@router.post("/indicators/custom/preview")
def preview_custom_indicator(payload: CustomIndicatorPreviewRequest, request: Request):
    loader = request.app.state.data_loader
    mgr = request.app.state.custom_indicators
    sym = payload.symbol.strip().upper()
    df = loader.load_candles_for_interval(sym, interval=payload.interval)
    ind_df = compute_indicators_df(df)
    is_intraday = payload.interval in ("15m", "30m", "1H")
    times = [int(ts.timestamp()) if is_intraday else str(ts)[:10] for ts in ind_df.index]

    try:
        if payload.code is not None:
            res = mgr.execute_code(payload.code, ind_df)
        elif payload.indicator_id:
            res = mgr.execute_by_id(payload.indicator_id, ind_df)
        else:
            raise CustomIndicatorError("请提供 code 或 indicator_id")
    except CustomIndicatorError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "symbol": sym,
        "interval": payload.interval,
        "is_intraday": is_intraday,
        "times": times,
        **res,
    }


# ---------------------------------------------------------------------------
# Candidate Stock Pool Combinatorial Screener (>= $5B + Dynamic Rules + 4 Agents + Custom Indicators)
# ---------------------------------------------------------------------------


class CandidateScreenRequest(BaseModel):
    scope: Literal["nasdaq100_sp500_core", "broad_market", "current_universe"] = "nasdaq100_sp500_core"
    min_market_cap_b: float = Field(5.0, ge=0.0)
    min_avg_dollar_volume_m: float = Field(50.0, ge=0.0)
    include_etfs: bool = True
    require_above_ema50: bool = True
    require_ma20_gt_ma60: bool = False
    required_rule_ids: list[str] = Field(default_factory=lambda: ["ma20_ma60_bullish_hold"])
    require_pattern_pass: bool = False
    min_trend_score: float = Field(0.5, ge=-5.0, le=5.0)
    min_value_score: float = Field(0.0, ge=-5.0, le=5.0)
    min_event_score: float = Field(-0.5, ge=-5.0, le=5.0)
    min_risk_score: float = Field(0.0, ge=-5.0, le=5.0)
    min_composite_score: float = Field(1.5, ge=-5.0, le=5.0)
    exclude_vetoed: bool = True
    required_custom_indicator_ids: list[str] = Field(default_factory=list)
    max_candidates: int = Field(30, ge=1, le=100)


@router.get("/candidates/latest")
def get_latest_candidates(request: Request):
    return {"result": request.app.state.db.load_kv("latest_candidates")}


@router.post("/candidates/screen")
async def screen_candidate_pool(payload: CandidateScreenRequest, request: Request):
    cfg = request.app.state.config_manager.load()
    loader = request.app.state.data_loader
    council = request.app.state.council
    custom_mgr = request.app.state.custom_indicators
    db = request.app.state.db

    if payload.scope == "nasdaq100_sp500_core":
        universe = loader.get_nasdaq100_sp500_universe(cfg, include_etfs=payload.include_etfs)
    elif payload.scope == "broad_market":
        universe = loader.get_broad_us_universe(cfg, include_etfs=payload.include_etfs)
    else:
        universe = loader.get_active_universe(cfg)
    benchmark_df = loader.load_daily_ohlcv(cfg.universe.benchmark)
    liq_filters = LiquidityFiltersConfig(
        min_market_cap_usd=payload.min_market_cap_b * 1e9,
        min_avg_dollar_volume_usd=payload.min_avg_dollar_volume_m * 1e6,
        min_avg_daily_volume=cfg.liquidity_filters.min_avg_daily_volume,
        min_price_usd=cfg.liquidity_filters.min_price_usd,
        include_etfs=payload.include_etfs,
    )
    fast_pattern_cfg = cfg.pattern_matching.model_copy(update={"use_dtw_rerank": False})
    all_custom_inds = [c for c in custom_mgr.list_indicators() if c.get("enabled")]

    # Concurrent 8-thread prefetch of daily OHLCV + metadata (leverages Parquet & JSON cache)
    def _prefetch_one(item):
        s, atype = item
        try:
            d = loader.load_daily_ohlcv(s)
            m = loader.load_metadata(s, atype, d)
            return s, atype, d, m
        except Exception:
            return s, atype, None, None

    with ThreadPoolExecutor(max_workers=8) as pool:
        prefetched = list(pool.map(_prefetch_one, universe))

    candidates: list[dict] = []
    scanned_count = 0
    liquidity_passed_count = 0

    for sym, asset_type, df, meta in prefetched:
        scanned_count += 1
        if df is None or meta is None or len(df) < 60:
            continue
        if not evaluate_liquidity_filter(meta, liq_filters).passed:
            continue
        liquidity_passed_count += 1

        snap = build_technical_snapshot(
            sym,
            df,
            filters=cfg.indicator_filters,
            benchmark_df=benchmark_df,
            atr_period=cfg.intraday_timing.atr_period,
        )
        if payload.require_above_ema50 and snap.close < snap.ema50:
            continue
        if payload.require_ma20_gt_ma60 and not (snap.ma20 > snap.ma60):
            continue

        matched_rules = evaluate_rule_list(cfg.dynamic_rules.rules, snap, stage="position_management")
        matched_rule_ids = [r.id for r in matched_rules]
        matched_rule_names = [r.name for r in matched_rules]
        if any(req_id not in matched_rule_ids for req_id in payload.required_rule_ids):
            continue

        # Run custom imported indicators
        ind_df = compute_indicators_df(df, benchmark_df=benchmark_df)
        custom_signals: list[dict] = []
        custom_signal_map: dict[str, str] = {}
        for c_ind in all_custom_inds:
            try:
                c_res = custom_mgr.execute_code(c_ind["code"], ind_df)
                custom_signal_map[c_ind["id"]] = c_res["signal"]
                custom_signals.append(
                    {
                        "id": c_ind["id"],
                        "name": c_ind["name"],
                        "signal": c_res["signal"],
                        "reason": c_res["reason"],
                        "metrics": c_res["metrics"],
                    }
                )
            except Exception:
                continue

        if any(custom_signal_map.get(cid) != "buy" for cid in payload.required_custom_indicator_ids):
            continue

        try:
            pm = find_similar_patterns(sym, df, fast_pattern_cfg)
        except ValueError:
            continue
        if payload.require_pattern_pass and not pm.passed:
            continue

        news = loader.load_news_events(sym, asset_type)
        state = TickerAnalysisState(
            symbol=sym,
            metadata=meta,
            technical=snap,
            pattern=pm,
            news=news,
            config=cfg.agent_council,
        )
        decision = await council.evaluate_ticker(state)
        if payload.exclude_vetoed and decision.veto_reason:
            continue

        v_map = {v.agent_name: v.score for v in decision.verdicts}
        if v_map.get("trend_momentum", -5.0) < payload.min_trend_score:
            continue
        if v_map.get("value_fundamental", -5.0) < payload.min_value_score:
            continue
        if v_map.get("event_catalyst", -5.0) < payload.min_event_score:
            continue
        if v_map.get("risk_contrarian", -5.0) < payload.min_risk_score:
            continue
        if decision.composite_score < payload.min_composite_score:
            continue

        primary_stats = pm.horizon_stats.get(pm.primary_horizon)
        candidates.append(
            {
                "symbol": sym,
                "name": meta.name or sym,
                "asset_type": meta.asset_type,
                "sector": meta.sector,
                "market_cap_b": round((meta.market_cap_usd or 0.0) / 1e9, 1) if meta.asset_type == "stock" else None,
                "avg_dollar_volume_m": round(meta.avg_dollar_volume_20d / 1e6, 1),
                "close": round(snap.close, 2),
                "ma20_gt_ma60": snap.ma20 > snap.ma60,
                "dist_to_ma20_pct": snap.dist_to_ma20_pct,
                "rsi14": snap.rsi14,
                "pattern_win_rate_10d": primary_stats.win_rate if primary_stats else 0.0,
                "pattern_passed": pm.passed,
                "triggered_rules": matched_rule_names,
                "agent_scores": {
                    "trend_momentum": v_map.get("trend_momentum", 0.0),
                    "value_fundamental": v_map.get("value_fundamental", 0.0),
                    "event_catalyst": v_map.get("event_catalyst", 0.0),
                    "risk_contrarian": v_map.get("risk_contrarian", 0.0),
                },
                "composite_score": decision.composite_score,
                "consensus_label": decision.consensus_label,
                "custom_signals": custom_signals,
                "in_user_pool": sym in cfg.universe.stocks or sym in cfg.universe.etfs,
            }
        )

    candidates.sort(key=lambda x: (x["composite_score"], x["pattern_win_rate_10d"]), reverse=True)
    candidates = candidates[: payload.max_candidates]

    result = {
        "screened_at": datetime.now(timezone.utc).isoformat(),
        "scanned_total": scanned_count,
        "liquidity_passed": liquidity_passed_count,
        "matched_count": len(candidates),
        "criteria": payload.model_dump(),
        "candidates": candidates,
    }
    db.save_kv("latest_candidates", result)
    return result


# ---------------------------------------------------------------------------
# S&P 500 + Nasdaq-100 Monthly MACD (M3/M4) + Daily MA20/50 Trend Engine
# ---------------------------------------------------------------------------


class MonthlyTrendScanRequest(BaseModel):
    lookback_days: int = Field(5, ge=1, le=20)
    allow_m4: bool = True
    min_market_cap_b: float = Field(5.0, ge=0.0)
    min_adv_m: float = Field(50.0, ge=0.0)
    min_composite_score: float = Field(1.0, ge=-5.0, le=5.0)
    auto_sync_pool: bool = False


@router.get("/monthly-trend/latest")
def get_latest_monthly_trend(request: Request):
    db = request.app.state.db
    return {
        "scan": db.load_kv("latest_monthly_trend_scan"),
        "universe_sync": db.load_kv("last_universe_sync"),
    }


@router.post("/monthly-trend/scan")
async def run_monthly_trend_scan(payload: MonthlyTrendScanRequest, request: Request):
    from app.core.monthly_trend_engine import (
        scan_sp500_ndx100_monthly_trend,
        sync_auto_universe,
    )

    cfg_mgr = request.app.state.config_manager
    cfg = cfg_mgr.load()
    loader = request.app.state.data_loader
    council = request.app.state.council
    broker = request.app.state.broker
    db = request.app.state.db

    scan = await scan_sp500_ndx100_monthly_trend(
        loader=loader,
        council=council,
        broker=broker,
        cfg=cfg,
        db=db,
        lookback_days=payload.lookback_days,
        allow_m4=payload.allow_m4,
        min_market_cap_b=payload.min_market_cap_b,
        min_adv_m=payload.min_adv_m,
        min_composite_score=payload.min_composite_score,
    )
    sync_report = None
    if payload.auto_sync_pool:
        sync_report = sync_auto_universe(
            cfg=cfg,
            config_manager=cfg_mgr,
            loader=loader,
            db=db,
            matches=scan.get("matches"),
            good_stocks=scan.get("good_stocks"),
        )
    return {"scan": scan, "universe_sync": sync_report}


@router.post("/monthly-trend/sync-universe")
def sync_monthly_trend_universe(request: Request):
    from app.core.monthly_trend_engine import sync_auto_universe

    cfg_mgr = request.app.state.config_manager
    cfg = cfg_mgr.load()
    loader = request.app.state.data_loader
    db = request.app.state.db
    latest_scan = db.load_kv("latest_monthly_trend_scan") or {}
    report = sync_auto_universe(
        cfg=cfg,
        config_manager=cfg_mgr,
        loader=loader,
        db=db,
        matches=latest_scan.get("matches"),
        good_stocks=latest_scan.get("good_stocks"),
    )
    return {"sync": report, "stocks": cfg.universe.stocks}


@router.post("/monthly-trend/enqueue-signal/{symbol}")
def enqueue_monthly_trend_signal(symbol: str, request: Request):
    import uuid
    from app.core.intraday_timing import calculate_position_size
    from app.schemas.models import IntradaySignal

    sym = symbol.strip().upper()
    db = request.app.state.db
    cfg = request.app.state.config_manager.load()
    broker = request.app.state.broker

    with _SIGNAL_QUEUE_LOCK:
        if db.get_position(sym) is not None:
            raise HTTPException(
                status_code=409,
                detail=f"已持有 {sym} 仓位，无需重复送入开仓审批队列",
            )
        if db.find_pending_signal(sym) is not None:
            raise HTTPException(
                status_code=409,
                detail=f"{sym} 已在「择时执行」审批队列中（待审批），请勿重复送入",
            )

        latest_scan = db.load_kv("latest_monthly_trend_scan") or {}
        match = next((m for m in latest_scan.get("matches") or [] if m.get("symbol") == sym), None)
        if not match:
            raise HTTPException(status_code=404, detail=f"未在最新月线趋势扫描结果中找到 {sym}")

        risk_status = broker.get_risk_status(cfg.risk_execution)
        current_invested = sum(p.qty * p.current_price for p in broker.list_positions())
        effective_max_exp = float(
            latest_scan.get("effective_max_exposure_pct") or cfg.risk_execution.max_total_exposure_pct
        )
        effective_risk_cfg = cfg.risk_execution.model_copy(
            update={"max_total_exposure_pct": effective_max_exp}
        )
        base_shares, _, _ = calculate_position_size(
            equity=risk_status.equity,
            entry_price=float(match["close"]),
            initial_stop_price=float(match["initial_stop_price"]),
            risk_cfg=effective_risk_cfg,
            current_invested_value=current_invested,
        )
        scale = float(match.get("size_scale") or 0.5)
        regime_scale = float(
            match.get("regime_scale")
            or latest_scan.get("regime_scale")
            or (1.0 if latest_scan.get("spy_above_ma200", True) else 0.5)
        )
        effective_scale = max(0.25, (scale if scale > 0 else 0.5) * regime_scale)
        shares = max(1, int(base_shares * effective_scale)) if base_shares > 0 else 0
        if shares <= 0:
            raise HTTPException(status_code=400, detail=f"当前可用仓位空间不足，无法为 {sym} 分配股数")

        one_r = float(match["one_r"])
        entry_p = float(match["close"])
        sg = match.get("signal_group")
        if sg == "buy_delayed_pullback":
            signal_desc = f"🏆 过热金叉后回踩MA20 (金叉日 {match.get('cross_date')})"
        elif sg == "buy_bb_breakout":
            signal_desc = "🚀 布林收口放量突破20日新高 (B1)"
        elif sg == "buy_obos_oversold":
            signal_desc = "💎 OBOS上穿20超卖黄金坑 (O1)"
        else:
            signal_desc = f"日线MA20/50金叉 ({match.get('cross_date')})"
        if regime_scale <= 0.5:
            regime_note = " · 熊市A级半仓(0.5x)"
        elif regime_scale < 1.0:
            regime_note = " · 中性震荡缩仓(0.75x)"
        else:
            regime_note = ""
        stock_alerts = (match.get("stock_risk") or {}).get("alerts") or []
        risk_note = f" · 风险提示: {'/'.join(stock_alerts[:2])}" if stock_alerts else ""
        sig = IntradaySignal(
            id=f"mt-{uuid.uuid4().hex[:10]}",
            run_id="monthly_trend",
            symbol=sym,
            asset_type="stock",
            timeframe="1D",
            detected_at=datetime.now(timezone.utc).isoformat(),
            signal_type="pullback_ema",
            entry_price=entry_p,
            initial_stop_price=float(match["initial_stop_price"]),
            one_r=one_r,
            breakeven_trigger_price=float(match["breakeven_trigger_price"]),
            scale_out_price=round(entry_p + 3.0 * one_r, 2),
            suggested_shares=shares,
            position_value=round(shares * entry_p, 2),
            risk_amount=round(shares * one_r, 2),
            composite_score=float(match.get("agent_composite_score") or 0.0),
            win_rate_10d=0.0,
            status="pending_approval",
            notes=f"{match.get('monthly_label')} + {signal_desc} · {match.get('tier_label')}{regime_note}{risk_note}",
            strategy_style="monthly_macd_trend",
        )
        db.save_signal(sig.model_dump())
    return {"signal": sig.model_dump()}
