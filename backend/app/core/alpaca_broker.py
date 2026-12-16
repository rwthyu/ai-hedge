from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone
from typing import Literal

import httpx

from app.schemas.models import (
    AccountRiskStatus,
    OrderRecord,
    PositionState,
    RiskExecutionConfig,
)
from app.storage.database import StorageDB


class BrokerError(RuntimeError):
    pass


class TradingBroker:
    """
    Unified Paper/Live Broker wrapper:
    - Uses Alpaca REST API when ALPACA_API_KEY + ALPACA_SECRET_KEY are set.
    - Falls back cleanly to LocalPaperBroker backed by SQLite when no keys are configured.
    - Enforces startup reconciliation, duplicate-order protection, Stop-Market stops,
      and two-tier drawdown circuit breakers.
    """

    def __init__(self, db: StorageDB, initial_cash: float = 100_000.0) -> None:
        self.db = db
        self.api_key = os.getenv("ALPACA_API_KEY", "").strip()
        self.secret_key = os.getenv("ALPACA_SECRET_KEY", "").strip()
        self.paper = os.getenv("ALPACA_PAPER", "true").lower() != "false"
        self.use_alpaca = bool(self.api_key and self.secret_key)
        self.base_url = (
            "https://paper-api.alpaca.markets" if self.paper else "https://api.alpaca.markets"
        )

        # Initialize local paper account state if absent
        if self.db.load_kv("paper_account") is None:
            self.db.save_kv(
                "paper_account",
                {
                    "cash": initial_cash,
                    "peak_equity": initial_cash,
                    "start_of_day_equity": initial_cash,
                    "manual_halt": False,
                },
            )

    def _alpaca_headers(self) -> dict[str, str]:
        return {
            "APCA-API-KEY-ID": self.api_key,
            "APCA-API-SECRET-KEY": self.secret_key,
            "Content-Type": "application/json",
        }

    def set_manual_halt(self, halted: bool) -> dict:
        acct = self.db.load_kv("paper_account") or {}
        acct["manual_halt"] = bool(halted)
        self.db.save_kv("paper_account", acct)
        return acct

    def update_account_metrics(
        self,
        daily_pnl_pct_override: float | None = None,
        equity_override: float | None = None,
    ) -> dict:
        """Helper for simulation & testing drawdown circuit breakers."""
        acct = self.db.load_kv("paper_account") or {}
        if equity_override is not None:
            acct["equity_override"] = equity_override
        if daily_pnl_pct_override is not None:
            acct["daily_pnl_pct_override"] = daily_pnl_pct_override
        self.db.save_kv("paper_account", acct)
        return acct

    def list_positions(self) -> list[PositionState]:
        return [PositionState.model_validate(p) for p in self.db.list_positions()]

    def list_orders(self, limit: int = 100) -> list[OrderRecord]:
        return [OrderRecord.model_validate(o) for o in self.db.list_orders(limit=limit)]

    def get_risk_status(self, risk_cfg: RiskExecutionConfig) -> AccountRiskStatus:
        positions = self.list_positions()
        acct = self.db.load_kv("paper_account") or {
            "cash": 100_000.0,
            "peak_equity": 100_000.0,
            "start_of_day_equity": 100_000.0,
            "manual_halt": False,
        }

        if self.use_alpaca:
            try:
                resp = httpx.get(f"{self.base_url}/v2/account", headers=self._alpaca_headers(), timeout=8.0)
                if resp.status_code == 200:
                    data = resp.json()
                    equity = float(data["equity"])
                    cash = float(data["cash"])
                    buying_power = float(data["buying_power"])
                    last_eq = float(data.get("last_equity", equity))
                    daily_pnl_pct = (equity / last_eq - 1.0) if last_eq > 0 else 0.0
                    peak = max(float(acct.get("peak_equity", equity)), equity)
                    acct["peak_equity"] = peak
                    self.db.save_kv("paper_account", acct)
                    dd_pct = (equity / peak - 1.0) if peak > 0 else 0.0
                    level = self._compute_breaker_level(
                        bool(acct.get("manual_halt", False)), daily_pnl_pct, dd_pct, risk_cfg
                    )
                    mkt_val_live = max(0.0, equity - cash)
                    exp_pct_live = (mkt_val_live / equity) if equity > 0 else 0.0
                    return AccountRiskStatus(
                        broker="alpaca",
                        broker_mode="paper" if self.paper else "live",
                        equity=round(equity, 2),
                        cash=round(cash, 2),
                        buying_power=round(buying_power, 2),
                        peak_equity=round(peak, 2),
                        daily_pnl_pct=round(daily_pnl_pct, 5),
                        portfolio_drawdown_pct=round(dd_pct, 5),
                        circuit_breaker_level=level,
                        manual_halt=bool(acct.get("manual_halt", False)),
                        open_positions_count=len(positions),
                        total_exposure_pct=round(exp_pct_live, 4),
                        cash_reserve_pct=round(max(0.0, 1.0 - exp_pct_live), 4),
                        max_total_exposure_pct=risk_cfg.max_total_exposure_pct,
                        allow_exceed_exposure_override=risk_cfg.allow_exceed_exposure_override,
                    )
            except Exception:
                pass

        cash = float(acct.get("cash", 100_000.0))
        mkt_val = sum(p.qty * p.current_price for p in positions)
        equity = float(acct["equity_override"]) if "equity_override" in acct else (cash + mkt_val)
        peak = max(float(acct.get("peak_equity", equity)), equity)
        acct["peak_equity"] = peak
        self.db.save_kv("paper_account", acct)

        sod = float(acct.get("start_of_day_equity", equity))
        daily_pnl_pct = (
            float(acct["daily_pnl_pct_override"])
            if "daily_pnl_pct_override" in acct
            else ((equity / sod - 1.0) if sod > 0 else 0.0)
        )
        dd_pct = (equity / peak - 1.0) if peak > 0 else 0.0
        level = self._compute_breaker_level(
            bool(acct.get("manual_halt", False)), daily_pnl_pct, dd_pct, risk_cfg
        )

        exp_pct = (mkt_val / equity) if equity > 0 else 0.0
        return AccountRiskStatus(
            broker="local_paper",
            broker_mode="paper",
            equity=round(equity, 2),
            cash=round(cash, 2),
            buying_power=round(cash, 2),
            peak_equity=round(peak, 2),
            daily_pnl_pct=round(daily_pnl_pct, 5),
            portfolio_drawdown_pct=round(dd_pct, 5),
            circuit_breaker_level=level,
            manual_halt=bool(acct.get("manual_halt", False)),
            open_positions_count=len(positions),
            total_exposure_pct=round(exp_pct, 4),
            cash_reserve_pct=round(max(0.0, 1.0 - exp_pct), 4),
            max_total_exposure_pct=risk_cfg.max_total_exposure_pct,
            allow_exceed_exposure_override=risk_cfg.allow_exceed_exposure_override,
        )

    @staticmethod
    def _compute_breaker_level(
        manual_halt: bool,
        daily_pnl_pct: float,
        dd_pct: float,
        risk_cfg: RiskExecutionConfig,
    ) -> Literal["normal", "level1_daily_freeze", "level2_drawdown_tighten", "manual_halt"]:
        if manual_halt:
            return "manual_halt"
        if dd_pct <= risk_cfg.portfolio_drawdown_breaker:
            return "level2_drawdown_tighten"
        if daily_pnl_pct <= risk_cfg.daily_loss_circuit_breaker:
            return "level1_daily_freeze"
        return "normal"

    def enforce_level2_stop_tightening(
        self,
        risk_cfg: RiskExecutionConfig,
        atr_by_symbol: dict[str, float],
    ) -> list[OrderRecord]:
        """When Level-2 drawdown breaker triggers, tighten all open stops to drawdown_tighten_atr_mult * ATR."""
        status = self.get_risk_status(risk_cfg)
        if status.circuit_breaker_level != "level2_drawdown_tighten":
            return []

        updated_orders: list[OrderRecord] = []
        for pos in self.list_positions():
            atr = atr_by_symbol.get(pos.symbol, pos.one_r)
            tightened = round(max(pos.current_stop_price, pos.current_price - risk_cfg.drawdown_tighten_atr_mult * atr), 2)
            if tightened > pos.current_stop_price:
                pos.current_stop_price = tightened
                self.db.save_position(pos.model_dump())
                ord_rec = OrderRecord(
                    id=f"ord-{uuid.uuid4().hex[:10]}",
                    symbol=pos.symbol,
                    side="sell",
                    order_type=risk_cfg.stop_order_type,
                    qty=pos.qty,
                    stop_price=tightened,
                    status="accepted_stop_tightened",
                    broker=status.broker,
                    created_at=datetime.now(timezone.utc).isoformat(),
                    reason=f"二级回撤熔断触发，止损收紧至 {risk_cfg.drawdown_tighten_atr_mult}×ATR (${tightened:.2f})",
                )
                self.db.save_order(ord_rec.model_dump())
                updated_orders.append(ord_rec)
        return updated_orders

    def submit_entry_order(
        self,
        symbol: str,
        asset_type: Literal["stock", "etf"],
        qty: int,
        limit_price: float,
        stop_price: float,
        risk_cfg: RiskExecutionConfig,
        allow_pyramid_add: bool = False,
        reason: str = "Intraday entry signal",
    ) -> tuple[OrderRecord, PositionState]:
        """Submit limit entry + protective Stop-Market order with reconciliation & circuit breaker checks."""
        if qty <= 0:
            raise BrokerError("下单股数必须大于 0")

        status = self.get_risk_status(risk_cfg)
        if status.circuit_breaker_level != "normal":
            raise BrokerError(f"熔断保护生效 ({status.circuit_breaker_level})，已拦截新开仓请求")

        existing = self.db.get_position(symbol)
        if existing and not allow_pyramid_add:
            raise BrokerError(f"对账拦截：已持有 {symbol} 仓位，禁止重复开新仓")

        if not existing and status.open_positions_count >= risk_cfg.max_open_positions:
            raise BrokerError(f"已达最大同时持仓数上限 ({risk_cfg.max_open_positions})")

        cost = qty * limit_price

        # Constraint 3: Total portfolio exposure cap (default 70%, reserving 30% rolling cash unless override ON)
        current_invested = sum(p.qty * p.current_price for p in self.list_positions())
        projected_exposure_pct = (current_invested + cost) / max(status.equity, 1.0)
        if (
            not risk_cfg.allow_exceed_exposure_override
            and projected_exposure_pct > risk_cfg.max_total_exposure_pct + 1e-6
        ):
            reserve_pct = max(0.0, 1.0 - risk_cfg.max_total_exposure_pct)
            raise BrokerError(
                f"总仓位风控拦截：下单后总仓位将达 {projected_exposure_pct:.1%}，"
                f"超过 {risk_cfg.max_total_exposure_pct:.0%} 上限（须保留 {reserve_pct:.0%} 现金滚动）。"
                "如需特殊情况突破，请先在「选股条件与动态规则」手动开启特殊突破开关。"
            )

        acct = self.db.load_kv("paper_account") or {"cash": 100_000.0}
        if not self.use_alpaca and cost > float(acct.get("cash", 0.0)):
            raise BrokerError(f"可用现金不足：需 ${cost:,.2f}，可用 ${float(acct.get('cash', 0.0)):,.2f}")

        now = datetime.now(timezone.utc).isoformat()
        order = OrderRecord(
            id=f"ord-{uuid.uuid4().hex[:10]}",
            symbol=symbol,
            side="buy",
            order_type="limit",
            qty=qty,
            limit_price=round(limit_price, 2),
            stop_price=round(stop_price, 2),
            status="filled_paper",
            broker="alpaca" if self.use_alpaca else "local_paper",
            created_at=now,
            reason=reason,
        )

        # Also record protective Stop-Market order
        stop_order = OrderRecord(
            id=f"stp-{uuid.uuid4().hex[:10]}",
            symbol=symbol,
            side="sell",
            order_type=risk_cfg.stop_order_type,
            qty=(existing["qty"] + qty) if existing else qty,
            stop_price=round(stop_price, 2),
            status="active_stop",
            broker=order.broker,
            created_at=now,
            reason=f"保护性 {risk_cfg.stop_order_type} 止损单",
        )

        if self.use_alpaca:
            try:
                httpx.post(
                    f"{self.base_url}/v2/orders",
                    headers=self._alpaca_headers(),
                    json={
                        "symbol": symbol,
                        "qty": str(qty),
                        "side": "buy",
                        "type": "limit",
                        "limit_price": str(round(limit_price, 2)),
                        "time_in_force": "day",
                        "order_class": "oto",
                        "stop_loss": {"stop_price": str(round(stop_price, 2))},
                    },
                    timeout=10.0,
                ).raise_for_status()
            except Exception as exc:
                raise BrokerError(f"Alpaca 下单失败: {exc}") from exc
        else:
            acct["cash"] = round(float(acct.get("cash", 100_000.0)) - cost, 2)
            self.db.save_kv("paper_account", acct)

        if existing:
            prev = PositionState.model_validate(existing)
            new_qty = prev.qty + qty
            new_avg = round((prev.avg_entry_price * prev.qty + limit_price * qty) / new_qty, 4)
            pos = prev.model_copy(
                update={
                    "qty": new_qty,
                    "avg_entry_price": new_avg,
                    "current_price": limit_price,
                    "current_stop_price": max(prev.current_stop_price, stop_price),
                    "adds_count": prev.adds_count + 1,
                }
            )
        else:
            one_r = round(max(limit_price - stop_price, 0.01), 4)
            pos = PositionState(
                symbol=symbol,
                asset_type=asset_type,
                qty=qty,
                base_qty=qty,
                avg_entry_price=round(limit_price, 4),
                current_price=round(limit_price, 4),
                initial_stop_price=round(stop_price, 4),
                current_stop_price=round(stop_price, 4),
                one_r=one_r,
                unrealized_pnl=0.0,
                unrealized_r=0.0,
                stage="initial",
                adds_count=0,
                highest_price_since_entry=round(limit_price, 4),
                entry_date=now[:10],
                hold_days=0,
            )

        self.db.save_position(pos.model_dump())
        self.db.save_order(order.model_dump())
        self.db.save_order(stop_order.model_dump())
        return order, pos

    def close_position(self, symbol: str, qty: int | None = None, reason: str = "Manual/Rule exit") -> OrderRecord:
        existing = self.db.get_position(symbol)
        if not existing:
            raise BrokerError(f"未找到持仓 {symbol}")
        pos = PositionState.model_validate(existing)
        sell_qty = pos.qty if (qty is None or qty >= pos.qty) else qty
        if sell_qty <= 0:
            raise BrokerError("平仓股数必须大于 0")

        proceeds = sell_qty * pos.current_price
        if not self.use_alpaca:
            acct = self.db.load_kv("paper_account") or {"cash": 100_000.0}
            acct["cash"] = round(float(acct.get("cash", 0.0)) + proceeds, 2)
            self.db.save_kv("paper_account", acct)

        if sell_qty >= pos.qty:
            self.db.delete_position(symbol)
        else:
            pos.qty -= sell_qty
            self.db.save_position(pos.model_dump())

        order = OrderRecord(
            id=f"ord-{uuid.uuid4().hex[:10]}",
            symbol=symbol,
            side="sell",
            order_type="market",
            qty=sell_qty,
            limit_price=round(pos.current_price, 2),
            status="filled_paper",
            broker="alpaca" if self.use_alpaca else "local_paper",
            created_at=datetime.now(timezone.utc).isoformat(),
            reason=reason,
        )
        self.db.save_order(order.model_dump())
        return order

    def flatten_all_positions(self, reason: str = "Manual emergency flatten") -> list[OrderRecord]:
        orders: list[OrderRecord] = []
        for pos in self.list_positions():
            orders.append(self.close_position(pos.symbol, qty=pos.qty, reason=reason))
        return orders
