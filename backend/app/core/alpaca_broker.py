from __future__ import annotations

import hashlib
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal

import httpx

from app.core.etf_sleeve import DEFENSIVE_ETFS, EQUITY_BROAD_ETFS
from app.schemas.models import (
    AccountRiskStatus,
    OrderRecord,
    PositionState,
    RiskExecutionConfig,
)
from app.storage.database import StorageDB

_KNOWN_ETF_SYMBOLS = set(DEFENSIVE_ETFS.keys()) | set(EQUITY_BROAD_ETFS.keys())


class BrokerError(RuntimeError):
    pass


class TradingBroker:
    """
    Unified Paper/Live Broker wrapper:
    - Uses Alpaca REST API when ALPACA_API_KEY + ALPACA_SECRET_KEY are set (unless use_alpaca=False).
    - Falls back cleanly to LocalPaperBroker backed by SQLite when no keys are configured.
    - Enforces startup & periodic reconciliation, duplicate-order protection, Stop-Market/Limit stops,
      real close/scale-out order routing, and two-tier drawdown circuit breakers.
    """

    def __init__(
        self,
        db: StorageDB,
        initial_cash: float = 100_000.0,
        use_alpaca: bool | None = None,
    ) -> None:
        self.db = db
        self._order_lock = threading.RLock()
        self.api_key = os.getenv("ALPACA_API_KEY", "").strip()
        self.secret_key = os.getenv("ALPACA_SECRET_KEY", "").strip()
        self.paper = os.getenv("ALPACA_PAPER", "true").lower() != "false"
        if use_alpaca is False:
            self.use_alpaca = False
        elif use_alpaca is True:
            self.use_alpaca = True
        else:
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

    def _alpaca_request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict | None = None,
        params: dict | None = None,
        timeout: float = 10.0,
    ) -> httpx.Response:
        return httpx.request(
            method,
            f"{self.base_url}{path}",
            headers=self._alpaca_headers(),
            json=json_body,
            params=params,
            timeout=timeout,
        )

    def get_market_clock(self) -> dict | None:
        if not self.use_alpaca:
            return None
        try:
            resp = self._alpaca_request("GET", "/v2/clock", timeout=5.0)
            if resp.status_code == 200:
                return resp.json()
        except Exception:
            pass
        return None

    @staticmethod
    def _extract_alpaca_error(resp: httpx.Response) -> str:
        try:
            data = resp.json()
            if isinstance(data, dict) and data.get("message"):
                return str(data["message"])
        except Exception:
            pass
        return f"HTTP {resp.status_code}: {resp.text[:200]}"

    def _cancel_open_orders_for_symbol(self, symbol: str, side: str | None = None) -> list[str]:
        if not self.use_alpaca:
            return []
        sym = symbol.strip().upper()
        canceled: list[str] = []
        resp = self._alpaca_request(
            "GET",
            "/v2/orders",
            params={"status": "open", "symbols": sym},
            timeout=8.0,
        )
        if resp.status_code != 200:
            return canceled
        for o in resp.json() or []:
            if str(o.get("symbol", "")).upper() != sym:
                continue
            if side and str(o.get("side", "")).lower() != side.lower():
                continue
            oid = o.get("id")
            if not oid:
                continue
            try:
                del_resp = self._alpaca_request("DELETE", f"/v2/orders/{oid}", timeout=8.0)
                if del_resp.status_code in (200, 204, 404, 422):
                    canceled.append(str(oid))
            except Exception:
                pass
        return canceled

    def _place_or_replace_stop_order(
        self,
        symbol: str,
        qty: int,
        stop_price: float,
        stop_order_type: str = "stop_market",
        existing_stop_id: str | None = None,
    ) -> str | None:
        if not self.use_alpaca or qty <= 0:
            return existing_stop_id

        sym = symbol.strip().upper()
        rounded_stop = round(stop_price, 2)
        is_stop_limit = stop_order_type == "stop_limit"
        limit_stop = round(rounded_stop * 0.995, 2)

        if existing_stop_id:
            patch_body: dict[str, str] = {
                "qty": str(qty),
                "stop_price": str(rounded_stop),
            }
            if is_stop_limit:
                patch_body["limit_price"] = str(limit_stop)
            try:
                patch_resp = self._alpaca_request(
                    "PATCH",
                    f"/v2/orders/{existing_stop_id}",
                    json_body=patch_body,
                    timeout=10.0,
                )
                if patch_resp.status_code == 200:
                    return str(patch_resp.json().get("id") or existing_stop_id)
            except Exception:
                pass

        # Fallback: cancel existing open sell orders so shares are unlocked, then submit fresh GTC stop
        self._cancel_open_orders_for_symbol(sym, side="sell")
        post_body: dict[str, str] = {
            "symbol": sym,
            "qty": str(qty),
            "side": "sell",
            "time_in_force": "gtc",
            "type": "stop_limit" if is_stop_limit else "stop",
            "stop_price": str(rounded_stop),
        }
        if is_stop_limit:
            post_body["limit_price"] = str(limit_stop)

        resp = self._alpaca_request("POST", "/v2/orders", json_body=post_body, timeout=10.0)
        if resp.status_code >= 400:
            raise BrokerError(f"Alpaca 止损单更新失败: {self._extract_alpaca_error(resp)}")
        return resp.json().get("id")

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
                resp = self._alpaca_request("GET", "/v2/account", timeout=8.0)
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

    def update_position_stop(
        self,
        symbol: str,
        new_stop_price: float,
        risk_cfg: RiskExecutionConfig,
        reason: str = "Stop update",
    ) -> OrderRecord | None:
        """Ratchet a position's protective stop upward in both local DB and Alpaca."""
        sym = symbol.strip().upper()
        existing = self.db.get_position(sym)
        if not existing:
            return None
        pos = PositionState.model_validate(existing)
        tightened = round(new_stop_price, 2)
        if tightened <= pos.current_stop_price + 1e-6:
            return None

        broker_stop_id = pos.broker_stop_order_id
        if self.use_alpaca and pos.order_status == "filled":
            broker_stop_id = self._place_or_replace_stop_order(
                symbol=sym,
                qty=pos.qty,
                stop_price=tightened,
                stop_order_type=risk_cfg.stop_order_type,
                existing_stop_id=pos.broker_stop_order_id,
            )

        pos.current_stop_price = tightened
        pos.broker_stop_order_id = broker_stop_id
        self.db.save_position(pos.model_dump())

        order_status = "accepted_stop_tightened" if "熔断" in reason else "accepted_stop_updated"
        ord_rec = OrderRecord(
            id=f"stp-{uuid.uuid4().hex[:10]}",
            symbol=sym,
            side="sell",
            order_type=risk_cfg.stop_order_type,
            qty=pos.qty,
            stop_price=tightened,
            status=order_status,
            broker="alpaca" if self.use_alpaca else "local_paper",
            created_at=datetime.now(timezone.utc).isoformat(),
            reason=reason,
            broker_order_id=broker_stop_id,
        )
        self.db.save_order(ord_rec.model_dump())
        return ord_rec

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
                ord_rec = self.update_position_stop(
                    symbol=pos.symbol,
                    new_stop_price=tightened,
                    risk_cfg=risk_cfg,
                    reason=f"二级回撤熔断触发，止损收紧至 {risk_cfg.drawdown_tighten_atr_mult}×ATR (${tightened:.2f})",
                )
                if ord_rec is not None:
                    updated_orders.append(ord_rec)
        return updated_orders

    def _enforce_anti_runaway_guards(
        self,
        symbol: str,
        qty: int,
        limit_price: float,
        allow_pyramid_add: bool,
        risk_cfg: RiskExecutionConfig,
        idempotency_key: str | None,
    ) -> tuple[str, str]:
        """
        Hard anti-runaway safety gates:
        1) Same-symbol post-close cooldown (blocks chop whipsaw re-entry)
        2) 10-minute & daily entry-order rate limit (auto-triggers manual halt kill switch)
        3) Deterministic idempotency key & Alpaca client_order_id (blocks retries / double-clicks)
        """
        now_dt = datetime.now(timezone.utc)
        sym = symbol.upper()

        # Gate 1: Post-close re-entry cooldown
        cooldown_hrs = float(getattr(risk_cfg, "symbol_reentry_cooldown_hours", 24.0) or 0.0)
        if not allow_pyramid_add and cooldown_hrs > 0.0:
            cooldowns = self.db.load_kv("symbol_close_cooldowns") or {}
            last_closed_iso = cooldowns.get(sym)
            if last_closed_iso:
                try:
                    closed_dt = datetime.fromisoformat(last_closed_iso)
                    if closed_dt.tzinfo is None:
                        closed_dt = closed_dt.replace(tzinfo=timezone.utc)
                    elapsed_hrs = (now_dt - closed_dt).total_seconds() / 3600.0
                    if elapsed_hrs < cooldown_hrs:
                        rem = max(0.1, cooldown_hrs - elapsed_hrs)
                        raise BrokerError(
                            f"冷却期拦截：{sym} 平仓距今仅 {elapsed_hrs:.1f} 小时（需冷却 {cooldown_hrs:.0f} 小时，剩余 {rem:.1f} 小时），禁止震荡市反复开平"
                        )
                except ValueError:
                    pass

        # Gate 2: Entry-order rate limit -> auto kill switch
        raw_ts = self.db.load_kv("entry_order_timestamps") or []
        cutoff_24h = now_dt - timedelta(hours=24)
        cutoff_10m = now_dt - timedelta(minutes=10)
        valid_ts: list[datetime] = []
        for ts_str in raw_ts:
            try:
                dt = datetime.fromisoformat(ts_str)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if dt >= cutoff_24h:
                    valid_ts.append(dt)
            except Exception:
                continue

        cnt_10m = sum(1 for dt in valid_ts if dt >= cutoff_10m)
        cnt_day = sum(1 for dt in valid_ts if dt.date() == now_dt.date())
        max_10m = int(getattr(risk_cfg, "max_entry_orders_per_10m", 5) or 5)
        max_day = int(getattr(risk_cfg, "max_entry_orders_per_day", 10) or 10)
        if cnt_10m >= max_10m or cnt_day >= max_day:
            self.set_manual_halt(True)
            raise BrokerError(
                f"防发疯熔断触发：10分钟内开仓 {cnt_10m}/{max_10m} 笔，当日开仓 {cnt_day}/{max_day} 笔，已自动开启手动交易熔断！"
            )

        # Gate 3: Deterministic idempotency key + Alpaca client_order_id (<= 48 chars)
        raw_key = idempotency_key or (
            f"{sym}:{'add' if allow_pyramid_add else 'buy'}:{now_dt.strftime('%Y%m%d')}:{qty}:{round(limit_price, 2)}"
        )
        seen = self.db.load_kv("order_idempotency_keys") or {}
        if raw_key in seen:
            try:
                seen_dt = datetime.fromisoformat(seen[raw_key])
                if seen_dt.tzinfo is None:
                    seen_dt = seen_dt.replace(tzinfo=timezone.utc)
                if (now_dt - seen_dt).total_seconds() < 86400.0:
                    raise BrokerError(f"幂等拦截：检测到重复下单请求 ({raw_key})，已拒绝发单")
            except ValueError:
                raise BrokerError(f"幂等拦截：检测到重复下单请求 ({raw_key})，已拒绝发单")

        digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:20]
        client_order_id = f"swg-{sym[:6].lower()}-{digest}"
        return raw_key, client_order_id

    def _record_entry_order_guards(self, raw_key: str) -> None:
        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat()
        cutoff_24h = now_dt - timedelta(hours=24)

        raw_ts = self.db.load_kv("entry_order_timestamps") or []
        kept_ts = []
        for ts_str in raw_ts:
            try:
                dt = datetime.fromisoformat(ts_str)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if dt >= cutoff_24h:
                    kept_ts.append(ts_str)
            except Exception:
                continue
        kept_ts.append(now_iso)
        self.db.save_kv("entry_order_timestamps", kept_ts[-200:])

        seen = self.db.load_kv("order_idempotency_keys") or {}
        pruned_seen = {}
        for k, v in seen.items():
            try:
                dt = datetime.fromisoformat(v)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if dt >= cutoff_24h:
                    pruned_seen[k] = v
            except Exception:
                continue
        pruned_seen[raw_key] = now_iso
        self.db.save_kv("order_idempotency_keys", pruned_seen)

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
        strategy_style: Literal["swing_3stage", "monthly_macd_trend"] = "swing_3stage",
        idempotency_key: str | None = None,
        sector: str | None = None,
        sector_map: dict[str, str] | None = None,
    ) -> tuple[OrderRecord, PositionState]:
        """Submit limit entry + protective Stop-Market order with reconciliation, anti-runaway & circuit breaker checks."""
        with self._order_lock:
            return self._submit_entry_order_locked(
                symbol=symbol,
                asset_type=asset_type,
                qty=qty,
                limit_price=limit_price,
                stop_price=stop_price,
                risk_cfg=risk_cfg,
                allow_pyramid_add=allow_pyramid_add,
                reason=reason,
                strategy_style=strategy_style,
                idempotency_key=idempotency_key,
                sector=sector,
                sector_map=sector_map,
            )

    def _submit_entry_order_locked(
        self,
        symbol: str,
        asset_type: Literal["stock", "etf"],
        qty: int,
        limit_price: float,
        stop_price: float,
        risk_cfg: RiskExecutionConfig,
        allow_pyramid_add: bool = False,
        reason: str = "Intraday entry signal",
        strategy_style: Literal["swing_3stage", "monthly_macd_trend"] = "swing_3stage",
        idempotency_key: str | None = None,
        sector: str | None = None,
        sector_map: dict[str, str] | None = None,
    ) -> tuple[OrderRecord, PositionState]:
        if qty <= 0:
            raise BrokerError("下单股数必须大于 0")

        status = self.get_risk_status(risk_cfg)
        if status.circuit_breaker_level != "normal":
            raise BrokerError(f"熔断保护生效 ({status.circuit_breaker_level})，已拦截新开仓请求")

        raw_idem_key, client_order_id = self._enforce_anti_runaway_guards(
            symbol=symbol,
            qty=qty,
            limit_price=limit_price,
            allow_pyramid_add=allow_pyramid_add,
            risk_cfg=risk_cfg,
            idempotency_key=idempotency_key,
        )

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
                "如需特殊情况突破，请先在「风控门禁与持仓规则」手动开启特殊突破开关。"
            )

        # Gate 4: Strict cash-only no-margin check for BOTH local_paper AND Alpaca
        if getattr(risk_cfg, "enforce_cash_only_no_margin", True) and cost > float(status.cash) + 1e-6:
            raise BrokerError(
                f"禁用融资拦截：下单金额 ${cost:,.2f} 超过账户可用现金 ${float(status.cash):,.2f}（严禁动用保证金杠杆）"
            )

        # Gate 5: Hard sector concentration cap (stocks only, when sector is known)
        target_sector = (sector or (sector_map or {}).get(symbol.upper()) or "").strip()
        if (
            asset_type == "stock"
            and getattr(risk_cfg, "enforce_sector_cap", True)
            and target_sector
            and target_sector.lower() not in ("other", "unknown")
        ):
            s_map = {k.upper(): str(v).strip() for k, v in (sector_map or {}).items() if v}
            same_sec_syms: set[str] = set()
            same_sec_val = 0.0
            for p in self.list_positions():
                psym = p.symbol.upper()
                psec = s_map.get(psym, "")
                if psec == target_sector:
                    same_sec_syms.add(psym)
                    same_sec_val += float(p.qty * p.current_price)

            max_sec_cnt = int(getattr(risk_cfg, "max_positions_per_sector", 2) or 2)
            projected_sec_cnt = len(same_sec_syms | {symbol.upper()})
            if not allow_pyramid_add and projected_sec_cnt > max_sec_cnt:
                raise BrokerError(
                    f"行业集中度拦截：{target_sector} 行业持仓数将达 {projected_sec_cnt} 只，超过单行业上限 {max_sec_cnt} 只"
                )

            max_sec_pct = float(getattr(risk_cfg, "max_sector_exposure_pct", 0.30) or 0.30)
            projected_sec_pct = (same_sec_val + cost) / max(status.equity, 1.0)
            if projected_sec_pct > max_sec_pct + 1e-6:
                raise BrokerError(
                    f"行业集中度拦截：{target_sector} 行业下单后占比将达 {projected_sec_pct:.1%}，超过单行业上限 {max_sec_pct:.0%}"
                )

        acct = self.db.load_kv("paper_account") or {"cash": 100_000.0}
        if not self.use_alpaca and cost > float(acct.get("cash", 0.0)):
            raise BrokerError(f"可用现金不足：需 ${cost:,.2f}，可用 ${float(acct.get('cash', 0.0)):,.2f}")

        now = datetime.now(timezone.utc).isoformat()
        safe_stop = round(min(stop_price, limit_price - 0.01), 2)
        entry_order_id: str | None = None
        stop_leg_id: str | None = None
        entry_status = "filled_paper"
        stop_status = "active_stop"
        pos_order_status = "filled"

        if self.use_alpaca:
            try:
                if allow_pyramid_add and existing:
                    resp = self._alpaca_request(
                        "POST",
                        "/v2/orders",
                        json_body={
                            "symbol": symbol,
                            "qty": str(qty),
                            "side": "buy",
                            "type": "limit",
                            "limit_price": str(round(limit_price, 2)),
                            "time_in_force": "day",
                            "client_order_id": client_order_id,
                        },
                        timeout=10.0,
                    )
                    if resp.status_code >= 400:
                        raise BrokerError(self._extract_alpaca_error(resp))
                    data = resp.json()
                    entry_order_id = data.get("id")
                    entry_status = str(data.get("status") or "accepted")
                    pos_order_status = "filled" if entry_status == "filled" else "pending_entry"
                    prev_pos = PositionState.model_validate(existing)
                    stop_leg_id = prev_pos.broker_stop_order_id
                    if prev_pos.order_status == "filled":
                        try:
                            stop_leg_id = self._place_or_replace_stop_order(
                                symbol=symbol,
                                qty=prev_pos.qty + qty,
                                stop_price=max(prev_pos.current_stop_price, safe_stop),
                                stop_order_type=risk_cfg.stop_order_type,
                                existing_stop_id=prev_pos.broker_stop_order_id,
                            )
                        except Exception:
                            pass
                else:
                    stop_loss_payload: dict[str, str] = {"stop_price": str(safe_stop)}
                    if risk_cfg.stop_order_type == "stop_limit":
                        stop_loss_payload["limit_price"] = str(round(safe_stop * 0.995, 2))
                    resp = self._alpaca_request(
                        "POST",
                        "/v2/orders",
                        json_body={
                            "symbol": symbol,
                            "qty": str(qty),
                            "side": "buy",
                            "type": "limit",
                            "limit_price": str(round(limit_price, 2)),
                            "time_in_force": "day",
                            "order_class": "oto",
                            "stop_loss": stop_loss_payload,
                            "client_order_id": client_order_id,
                        },
                        timeout=10.0,
                    )
                    if resp.status_code >= 400:
                        raise BrokerError(self._extract_alpaca_error(resp))
                    data = resp.json()
                    entry_order_id = data.get("id")
                    entry_status = str(data.get("status") or "accepted")
                    pos_order_status = "filled" if entry_status == "filled" else "pending_entry"
                    for leg in data.get("legs") or []:
                        if str(leg.get("side", "")).lower() == "sell":
                            stop_leg_id = leg.get("id")
                            break
                    stop_status = "active_stop" if entry_status == "filled" else "held_oto_stop"
            except BrokerError:
                raise
            except Exception as exc:
                raise BrokerError(f"Alpaca 下单失败: {exc}") from exc
        else:
            acct["cash"] = round(float(acct.get("cash", 100_000.0)) - cost, 2)
            self.db.save_kv("paper_account", acct)

        order = OrderRecord(
            id=f"ord-{uuid.uuid4().hex[:10]}",
            symbol=symbol,
            side="buy",
            order_type="limit",
            qty=qty,
            limit_price=round(limit_price, 2),
            stop_price=safe_stop,
            status=entry_status,
            broker="alpaca" if self.use_alpaca else "local_paper",
            created_at=now,
            reason=reason,
            broker_order_id=entry_order_id,
        )

        # Also record protective Stop-Market/Limit order
        stop_order = OrderRecord(
            id=f"stp-{uuid.uuid4().hex[:10]}",
            symbol=symbol,
            side="sell",
            order_type=risk_cfg.stop_order_type,
            qty=(existing["qty"] + qty) if existing else qty,
            stop_price=safe_stop,
            status=stop_status,
            broker=order.broker,
            created_at=now,
            reason=f"保护性 {risk_cfg.stop_order_type} 止损单",
            broker_order_id=stop_leg_id,
        )

        if existing:
            prev = PositionState.model_validate(existing)
            new_qty = prev.qty + qty
            new_avg = round((prev.avg_entry_price * prev.qty + limit_price * qty) / new_qty, 4)
            pos = prev.model_copy(
                update={
                    "qty": new_qty,
                    "avg_entry_price": new_avg,
                    "current_price": limit_price,
                    "current_stop_price": max(prev.current_stop_price, safe_stop),
                    "adds_count": prev.adds_count + 1,
                    "broker_entry_order_id": entry_order_id or prev.broker_entry_order_id,
                    "broker_stop_order_id": stop_leg_id or prev.broker_stop_order_id,
                    "order_status": pos_order_status,
                }
            )
        else:
            one_r = round(max(limit_price - safe_stop, 0.01), 4)
            pos = PositionState(
                symbol=symbol,
                asset_type=asset_type,
                qty=qty,
                base_qty=qty,
                avg_entry_price=round(limit_price, 4),
                current_price=round(limit_price, 4),
                initial_stop_price=round(safe_stop, 4),
                current_stop_price=round(safe_stop, 4),
                one_r=one_r,
                unrealized_pnl=0.0,
                unrealized_r=0.0,
                stage="initial",
                adds_count=0,
                highest_price_since_entry=round(limit_price, 4),
                entry_date=now[:10],
                hold_days=0,
                broker_entry_order_id=entry_order_id,
                broker_stop_order_id=stop_leg_id,
                order_status=pos_order_status,
                strategy_style=strategy_style,
            )

        self.db.save_position(pos.model_dump())
        self.db.save_order(order.model_dump())
        self.db.save_order(stop_order.model_dump())
        self._record_entry_order_guards(raw_idem_key)
        return order, pos

    def close_position(
        self,
        symbol: str,
        qty: int | None = None,
        reason: str = "Manual/Rule exit",
        stop_order_type: str = "stop_market",
    ) -> OrderRecord:
        with self._order_lock:
            return self._close_position_locked(
                symbol=symbol,
                qty=qty,
                reason=reason,
                stop_order_type=stop_order_type,
            )

    def _close_position_locked(
        self,
        symbol: str,
        qty: int | None = None,
        reason: str = "Manual/Rule exit",
        stop_order_type: str = "stop_market",
    ) -> OrderRecord:
        sym = symbol.strip().upper()
        existing = self.db.get_position(sym)
        if not existing:
            raise BrokerError(f"未找到持仓 {sym}")
        pos = PositionState.model_validate(existing)
        sell_qty = pos.qty if (qty is None or qty >= pos.qty) else qty
        if sell_qty <= 0:
            raise BrokerError("平仓股数必须大于 0")

        broker_order_id: str | None = None
        order_status = "filled_paper"

        if self.use_alpaca:
            try:
                # 1. Cancel resting sell/stop orders so shares are unlocked before closing
                self._cancel_open_orders_for_symbol(sym, side="sell")

                if sell_qty >= pos.qty:
                    if pos.order_status == "pending_entry":
                        self._cancel_open_orders_for_symbol(sym, side="buy")
                    resp = self._alpaca_request("DELETE", f"/v2/positions/{sym}", timeout=10.0)
                    if resp.status_code == 404:
                        order_status = "already_closed_on_broker"
                    elif resp.status_code >= 400:
                        raise BrokerError(self._extract_alpaca_error(resp))
                    else:
                        data = resp.json() if resp.text else {}
                        broker_order_id = data.get("id")
                        order_status = str(data.get("status") or "accepted")
                else:
                    resp = self._alpaca_request(
                        "POST",
                        "/v2/orders",
                        json_body={
                            "symbol": sym,
                            "qty": str(sell_qty),
                            "side": "sell",
                            "type": "market",
                            "time_in_force": "day",
                        },
                        timeout=10.0,
                    )
                    if resp.status_code >= 400:
                        raise BrokerError(self._extract_alpaca_error(resp))
                    data = resp.json()
                    broker_order_id = data.get("id")
                    order_status = str(data.get("status") or "accepted")
                    rem_qty = pos.qty - sell_qty
                    try:
                        new_stop_id = self._place_or_replace_stop_order(
                            symbol=sym,
                            qty=rem_qty,
                            stop_price=pos.current_stop_price,
                            stop_order_type=stop_order_type,
                            existing_stop_id=None,
                        )
                        pos.broker_stop_order_id = new_stop_id
                    except Exception:
                        pos.broker_stop_order_id = None
            except BrokerError:
                raise
            except Exception as exc:
                raise BrokerError(f"Alpaca 平仓失败: {exc}") from exc
        else:
            proceeds = sell_qty * pos.current_price
            acct = self.db.load_kv("paper_account") or {"cash": 100_000.0}
            acct["cash"] = round(float(acct.get("cash", 0.0)) + proceeds, 2)
            self.db.save_kv("paper_account", acct)

        if sell_qty >= pos.qty:
            self.db.delete_position(sym)
            cooldowns = self.db.load_kv("symbol_close_cooldowns") or {}
            cooldowns[sym] = datetime.now(timezone.utc).isoformat()
            self.db.save_kv("symbol_close_cooldowns", cooldowns)
        else:
            pos.qty -= sell_qty
            self.db.save_position(pos.model_dump())

        order = OrderRecord(
            id=f"ord-{uuid.uuid4().hex[:10]}",
            symbol=sym,
            side="sell",
            order_type="market",
            qty=sell_qty,
            limit_price=round(pos.current_price, 2),
            status=order_status,
            broker="alpaca" if self.use_alpaca else "local_paper",
            created_at=datetime.now(timezone.utc).isoformat(),
            reason=reason,
            broker_order_id=broker_order_id,
        )
        self.db.save_order(order.model_dump())
        return order

    def flatten_all_positions(self, reason: str = "Manual emergency flatten") -> list[OrderRecord]:
        orders: list[OrderRecord] = []
        for pos in self.list_positions():
            orders.append(self.close_position(pos.symbol, qty=pos.qty, reason=reason))
        return orders

    def reconcile_with_alpaca(self, etf_capital_base: float | None = None) -> dict:
        """Synchronize local SQLite stock positions, orders, and ETF sleeve (positions + cash) strictly against live Alpaca Paper state."""
        if not self.use_alpaca:
            return {"synced": False, "broker": "local_paper", "reason": "当前为本地模拟盘模式"}

        try:
            pos_resp = self._alpaca_request("GET", "/v2/positions", timeout=10.0)
            if pos_resp.status_code >= 400:
                raise BrokerError(self._extract_alpaca_error(pos_resp))
            alpaca_positions = pos_resp.json() or []

            open_resp = self._alpaca_request(
                "GET", "/v2/orders", params={"status": "open", "nested": "true"}, timeout=10.0
            )
            open_orders = (open_resp.json() or []) if open_resp.status_code == 200 else []

            all_resp = self._alpaca_request(
                "GET", "/v2/orders", params={"status": "all", "limit": 50}, timeout=10.0
            )
            recent_orders = (all_resp.json() or []) if all_resp.status_code == 200 else []
        except BrokerError:
            raise
        except Exception as exc:
            raise BrokerError(f"Alpaca 对账请求失败: {exc}") from exc

        alpaca_pos_map = {str(p.get("symbol", "")).upper(): p for p in alpaca_positions}
        open_sell_stops: dict[str, dict] = {}
        open_buys: dict[str, dict] = {}

        def _collect_open_order(o: dict) -> None:
            sym_o = str(o.get("symbol", "")).upper()
            side_o = str(o.get("side", "")).lower()
            otype = str(o.get("type", "")).lower()
            if side_o == "sell" and "stop" in otype:
                open_sell_stops[sym_o] = o
            elif side_o == "buy":
                open_buys[sym_o] = o
            for leg in o.get("legs") or []:
                _collect_open_order(leg)

        for o in open_orders:
            _collect_open_order(o)

        recent_orders_by_id = {str(o["id"]): o for o in recent_orders if o.get("id")}

        # Update local order statuses from Alpaca's authoritative order log
        updated_orders = 0
        for local_ord in self.db.list_orders(limit=50):
            bid = local_ord.get("broker_order_id")
            if bid and bid in recent_orders_by_id:
                remote_status = str(recent_orders_by_id[bid].get("status") or local_ord["status"])
                if remote_status != local_ord["status"]:
                    local_ord["status"] = remote_status
                    self.db.save_order(local_ord)
                    updated_orders += 1

        from app.core.etf_sleeve import DEFENSIVE_ETFS, EQUITY_BROAD_ETFS, classify_etf_bucket

        all_etf_sleeve_syms = set(DEFENSIVE_ETFS.keys()) | set(EQUITY_BROAD_ETFS.keys())
        etf_state = self.db.load_kv("etf_sleeve_state") or {}
        old_etf_positions = etf_state.get("positions") or {}

        added: list[str] = []
        updated: list[str] = []
        closed: list[str] = []
        today_dt = datetime.now(timezone.utc).date()

        # Reconcile existing local stock swing positions strictly against filled Alpaca positions
        for pos in self.list_positions():
            sym = pos.symbol.upper()
            if sym in alpaca_pos_map and sym not in all_etf_sleeve_syms:
                ap = alpaca_pos_map[sym]
                qty_val = int(float(ap.get("qty", pos.qty)))
                avg_p = round(float(ap.get("avg_entry_price", pos.avg_entry_price)), 4)
                cur_p = round(float(ap.get("current_price", pos.current_price)), 4)
                upl = round(float(ap.get("unrealized_pl", (cur_p - avg_p) * qty_val)), 2)
                pos.qty = qty_val
                pos.avg_entry_price = avg_p
                pos.current_price = cur_p
                pos.unrealized_pnl = upl
                pos.unrealized_r = round((cur_p - avg_p) / max(pos.one_r, 0.01), 3)
                pos.highest_price_since_entry = round(max(pos.highest_price_since_entry, cur_p), 4)
                pos.order_status = "filled"
                try:
                    ed = datetime.strptime(pos.entry_date[:10], "%Y-%m-%d").date()
                    pos.hold_days = max(0, (today_dt - ed).days)
                except Exception:
                    pass
                if sym in open_sell_stops:
                    st = open_sell_stops[sym]
                    pos.broker_stop_order_id = st.get("id")
                    if st.get("stop_price") is not None:
                        pos.current_stop_price = round(float(st["stop_price"]), 4)
                self.db.save_position(pos.model_dump())
                updated.append(sym)
            else:
                # Not held in Alpaca filled stock positions (closed, local-only, or still unfilled pending limit order)
                self.db.delete_position(sym)
                if sym not in open_buys:
                    rec = OrderRecord(
                        id=f"rec-{uuid.uuid4().hex[:10]}",
                        symbol=sym,
                        side="sell",
                        order_type="market",
                        qty=pos.qty,
                        limit_price=round(pos.current_price, 2),
                        status="reconciled_closed",
                        broker="alpaca",
                        created_at=datetime.now(timezone.utc).isoformat(),
                        reason="Alpaca 对账同步：仓位已在券商端平仓或未在模拟盘持有",
                    )
                    self.db.save_order(rec.model_dump())
                closed.append(sym)

        # Import Alpaca stock positions that are not tracked in local stock DB or ETF sleeve
        local_syms = {p.symbol.upper() for p in self.list_positions()}
        for sym, ap in alpaca_pos_map.items():
            if sym in local_syms or sym in all_etf_sleeve_syms:
                continue
            qty_val = int(float(ap.get("qty", 0)))
            if qty_val <= 0:
                continue
            avg_p = round(float(ap.get("avg_entry_price", 0.0)), 4)
            cur_p = round(float(ap.get("current_price", avg_p)), 4)
            upl = round(float(ap.get("unrealized_pl", (cur_p - avg_p) * qty_val)), 2)
            st = open_sell_stops.get(sym)
            stop_p = round(float(st["stop_price"]), 4) if (st and st.get("stop_price") is not None) else round(avg_p * 0.95, 2)
            one_r = round(max(avg_p - stop_p, 0.01), 4)
            asset_type: Literal["stock", "etf"] = "etf" if sym in _KNOWN_ETF_SYMBOLS else "stock"
            new_pos = PositionState(
                symbol=sym,
                asset_type=asset_type,
                qty=qty_val,
                base_qty=qty_val,
                avg_entry_price=avg_p,
                current_price=cur_p,
                initial_stop_price=stop_p,
                current_stop_price=stop_p,
                one_r=one_r,
                unrealized_pnl=upl,
                unrealized_r=round((cur_p - avg_p) / max(one_r, 0.01), 3),
                stage="initial",
                adds_count=0,
                highest_price_since_entry=round(max(avg_p, cur_p), 4),
                entry_date=today_dt.isoformat(),
                hold_days=0,
                broker_stop_order_id=st.get("id") if st else None,
                order_status="filled",
            )
            self.db.save_position(new_pos.model_dump())
            added.append(sym)

        # Strictly synchronize ETF sleeve positions & cash against live Alpaca ETF holdings
        new_etf_positions: dict[str, dict] = {}
        etf_synced: list[dict] = []
        for sym, ap in alpaca_pos_map.items():
            if sym not in all_etf_sleeve_syms:
                continue
            qty_val = int(float(ap.get("qty", 0)))
            if qty_val <= 0:
                continue
            avg_p = round(float(ap.get("avg_entry_price", 0.0)), 4)
            cur_p = round(float(ap.get("current_price", avg_p)), 2)
            old_qty = int(float((old_etf_positions.get(sym) or {}).get("qty", 0)))
            new_etf_positions[sym] = {
                "symbol": sym,
                "bucket": classify_etf_bucket(sym),
                "name": DEFENSIVE_ETFS.get(sym) or EQUITY_BROAD_ETFS.get(sym) or sym,
                "qty": qty_val,
                "avg_price": avg_p,
                "current_price": cur_p,
            }
            etf_synced.append({"symbol": sym, "old_qty": old_qty, "new_qty": qty_val, "avg_price": avg_p, "current_price": cur_p})

        etf_removed = [str(k).upper() for k in old_etf_positions.keys() if str(k).upper() not in new_etf_positions]
        if etf_capital_base is not None and etf_capital_base > 0:
            cap_base = float(etf_capital_base)
        elif etf_state.get("capital_base"):
            cap_base = float(etf_state["capital_base"])
        else:
            old_cost = sum(
                float(p.get("qty", 0)) * float(p.get("avg_price", 0.0))
                for p in old_etf_positions.values()
            )
            cap_base = round(float(etf_state.get("cash", 0.0)) + old_cost, 2) or 200_000.0

        etf_cost_basis = sum(p["qty"] * p["avg_price"] for p in new_etf_positions.values())
        etf_cash = round(max(0.0, cap_base - etf_cost_basis), 2)
        etf_state["capital_base"] = round(cap_base, 2)
        etf_state["cash"] = etf_cash
        etf_state["positions"] = new_etf_positions
        if "orders" not in etf_state:
            etf_state["orders"] = []
        self.db.save_kv("etf_sleeve_state", etf_state)

        return {
            "synced": True,
            "broker": "alpaca",
            "alpaca_positions_count": len(alpaca_pos_map),
            "open_orders_count": len(open_orders),
            "added": added,
            "updated": updated,
            "closed": closed,
            "etf_synced": etf_synced,
            "etf_removed": etf_removed,
            "etf_cash": etf_cash,
            "updated_orders": updated_orders,
            "synced_at": datetime.now(timezone.utc).isoformat(),
        }

    def submit_etf_order(
        self,
        symbol: str,
        side: Literal["buy", "sell"],
        qty: int,
        reason: str = "ETF Sleeve Order",
    ) -> dict:
        """Route an ETF sleeve order to Alpaca Paper Trading."""
        if not self.use_alpaca:
            return {"broker": "local_paper", "broker_order_id": None, "status": "filled_paper", "filled_avg_price": None}
        if qty <= 0:
            raise BrokerError("ETF 下单股数必须大于 0")
        sym = symbol.strip().upper()
        try:
            resp = self._alpaca_request(
                "POST",
                "/v2/orders",
                json_body={
                    "symbol": sym,
                    "qty": str(qty),
                    "side": side,
                    "type": "market",
                    "time_in_force": "day",
                    "client_order_id": f"etf-{uuid.uuid4().hex[:10]}",
                },
                timeout=10.0,
            )
            if resp.status_code >= 400:
                raise BrokerError(f"Alpaca ETF 模拟盘下单失败: {self._extract_alpaca_error(resp)}")
            data = resp.json()
            return {
                "broker": "alpaca",
                "broker_order_id": data.get("id"),
                "status": str(data.get("status") or "accepted"),
                "filled_avg_price": data.get("filled_avg_price"),
            }
        except BrokerError:
            raise
        except Exception as exc:
            raise BrokerError(f"Alpaca ETF 模拟盘下单失败: {exc}") from exc

    def get_portfolio_history(self, period: str = "1M", timeframe: str | None = None) -> dict:
        """Fetch real account equity curve from Alpaca /v2/account/portfolio/history."""
        if not self.use_alpaca:
            return {"broker": "local_paper", "points": [], "base_value": 100_000.0}

        tf_map = {"1D": "15Min", "1W": "1H", "1M": "1D", "3M": "1D", "1A": "1D"}
        p_norm = period.upper() if period.upper() in tf_map else "1M"
        tf = timeframe or tf_map[p_norm]

        resp = self._alpaca_request(
            "GET",
            "/v2/account/portfolio/history",
            params={"period": p_norm, "timeframe": tf},
            timeout=10.0,
        )
        if resp.status_code >= 400:
            raise BrokerError(self._extract_alpaca_error(resp))
        data = resp.json() or {}
        timestamps = data.get("timestamp") or []
        equities = data.get("equity") or []
        base_val = float(data.get("base_value") or 0.0)

        points: list[dict] = []
        for ts, eq in zip(timestamps, equities):
            if eq is None:
                continue
            eq_f = float(eq)
            if eq_f <= 0:
                continue
            points.append({"timestamp": int(ts), "equity": round(eq_f, 2)})

        return {
            "broker": "alpaca",
            "period": p_norm,
            "timeframe": tf,
            "base_value": round(base_val, 2) if base_val > 0 else (points[0]["equity"] if points else 0.0),
            "points": points,
        }
