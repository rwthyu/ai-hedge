from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.core.alpaca_broker import BrokerError
from app.core.indicators import build_technical_snapshot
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
