from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from app.core.alpaca_broker import BrokerError
from app.core.data_loader import BUILTIN_METADATA
from app.core.indicators import build_technical_snapshot, compute_indicators_df
from app.core.pattern_matcher import find_similar_patterns
from app.core.rule_engine import (
    discover_strategy_plugins,
    evaluate_position_rules,
    evaluate_pullback_to_ma20_probability,
)
from app.schemas.models import StrategyConfigModel

router = APIRouter(prefix="/api")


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
async def trigger_scan(request: Request):
    orch = request.app.state.orchestrator
    return await orch.run_full_scan()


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
        return find_similar_patterns(sym, df, cfg.pattern_matching)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/agents/latest")
def get_latest_agents(request: Request):
    run = request.app.state.db.get_latest_scan_run()
    if not run:
        return {"run_id": None, "council": []}
    return {"run_id": run["run_id"], "council": run["council"]}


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
    return {
        "signals": db.list_signals(limit=50),
        "positions": [p.model_dump() for p in broker.list_positions()],
        "orders": [o.model_dump() for o in broker.list_orders(limit=50)],
        "risk": broker.get_risk_status(cfg.risk_execution).model_dump(),
    }


@router.post("/execution/approve/{signal_id}")
def approve_signal(signal_id: str, request: Request):
    db = request.app.state.db
    broker = request.app.state.broker
    cfg = request.app.state.config_manager.load()
    sig = db.get_signal(signal_id)
    if not sig:
        raise HTTPException(status_code=404, detail="未找到该入场信号")
    if sig["status"] == "executed":
        raise HTTPException(status_code=400, detail="该信号已执行，禁止重复下单")
    try:
        order, pos = broker.submit_entry_order(
            symbol=sig["symbol"],
            asset_type=sig.get("asset_type", "stock"),
            qty=int(sig["suggested_shares"]),
            limit_price=float(sig["entry_price"]),
            stop_price=float(sig["initial_stop_price"]),
            risk_cfg=cfg.risk_execution,
            reason=f"Semi-Auto Web 人工审批下单 ({sig['signal_type']})",
        )
    except BrokerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    db.update_signal_status(signal_id, "executed")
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
# TradingView-Style Market Candles, Major US Indices & Autocomplete Search
# ---------------------------------------------------------------------------


def _df_to_chart_payload(df, is_intraday: bool) -> list[dict]:
    ind = compute_indicators_df(df)
    rows: list[dict] = []
    for ts, r in ind.iterrows():
        t_val = int(ts.timestamp()) if is_intraday else str(ts)[:10]
        rows.append(
            {
                "time": t_val,
                "open": round(float(r["open"]), 4),
                "high": round(float(r["high"]), 4),
                "low": round(float(r["low"]), 4),
                "close": round(float(r["close"]), 4),
                "volume": round(float(r["volume"]), 2),
                "ma5": round(float(r["ma5"]), 4),
                "ma10": round(float(r["ma10"]), 4),
                "ma20": round(float(r["ma20"]), 4),
                "ma60": round(float(r["ma60"]), 4),
                "ma120": round(float(r["ma120"]), 4),
                "ema20": round(float(r["ema20"]), 4),
                "ema50": round(float(r["ema50"]), 4),
                "ema200": round(float(r["ema200"]), 4),
                "boll_upper": round(float(r["boll_upper"]), 4),
                "boll_mid": round(float(r["boll_mid"]), 4),
                "boll_lower": round(float(r["boll_lower"]), 4),
                "vwap": round(float(r["vwap"]), 4),
                "macd": round(float(r["macd"]), 4),
                "macd_signal": round(float(r["macd_signal"]), 4),
                "macd_hist": round(float(r["macd_hist"]), 4),
                "rsi14": round(float(r["rsi14"]), 2),
                "adx14": round(float(r["adx14"]), 2),
                "atr14": round(float(r["atr14"]), 4),
                "kdj_k": round(float(r["kdj_k"]), 2),
                "kdj_d": round(float(r["kdj_d"]), 2),
                "kdj_j": round(float(r["kdj_j"]), 2),
                "obv": round(float(r["obv"]), 2),
                "cci20": round(float(r["cci20"]), 2),
            }
        )
    return rows


@router.get("/market/indices")
def get_major_indices(
    request: Request,
    interval: Literal["15m", "30m", "1H", "1D", "1W", "1M"] = Query("1D"),
    refresh: bool = Query(False),
):
    """Synced timeframe candlesticks for S&P 500 (^GSPC), NASDAQ (^IXIC), and PHLX Semiconductor (^SOX)."""
    loader = request.app.state.data_loader
    is_intraday = interval in ("15m", "30m", "1H")
    specs = [
        {"symbol": "^GSPC", "label": "标普 500 (S&P 500)"},
        {"symbol": "^IXIC", "label": "纳斯达克 (NASDAQ)"},
        {"symbol": "^SOX", "label": "费城半导体 (PHLX SOX)"},
    ]
    out = []
    for sp in specs:
        df = loader.load_candles_for_interval(sp["symbol"], interval=interval, force_refresh=refresh)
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
    return {"indices": out}


@router.get("/market/candles/{symbol}")
def get_market_candles(
    symbol: str,
    request: Request,
    interval: Literal["15m", "30m", "1H", "1D", "1W", "1M"] = Query("1D"),
    refresh: bool = Query(False),
):
    sym = symbol.strip().upper()
    loader = request.app.state.data_loader
    cfg = request.app.state.config_manager.load()

    df = loader.load_candles_for_interval(sym, interval=interval, force_refresh=refresh)
    is_intraday = interval in ("15m", "30m", "1H")
    candles = _df_to_chart_payload(df, is_intraday=is_intraday)

    # Resolve full company name & asset type
    asset_type: Literal["stock", "etf"] = "etf" if sym in cfg.universe.etfs else "stock"
    ref = BUILTIN_METADATA.get(sym)
    if ref:
        name = str(ref.get("name", sym))
        asset_type = ref.get("type", asset_type)
        sector = str(ref.get("sector", ""))
    else:
        meta = loader.load_metadata(sym, asset_type, loader.load_daily_ohlcv(sym, years=1))
        name = meta.name or sym
        asset_type = meta.asset_type
        sector = meta.sector

    last = candles[-1] if candles else None
    prev = candles[-2] if len(candles) >= 2 else last
    change_pct = (
        round((last["close"] / prev["close"] - 1.0) * 100.0, 2)
        if last and prev and prev["close"] > 0
        else 0.0
    )

    return {
        "symbol": sym,
        "name": name,
        "asset_type": asset_type,
        "sector": sector,
        "interval": interval,
        "is_intraday": is_intraday,
        "last_close": last["close"] if last else 0.0,
        "change_pct": change_pct,
        "candles": candles,
    }


@router.get("/market/search")
def search_market_tickers(request: Request, q: str = Query("")):
    loader = request.app.state.data_loader
    return {"results": loader.search_tickers(q, limit=12)}
