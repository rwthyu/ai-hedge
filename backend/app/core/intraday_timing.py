from __future__ import annotations

import math
import uuid
from datetime import datetime, timezone
from typing import Literal

import numpy as np
import pandas as pd

from app.schemas.models import (
    AssetMetadata,
    CouncilDecision,
    IntradaySignal,
    IntradayTimingConfig,
    PatternMatchResult,
    PositionState,
    RiskExecutionConfig,
    TechnicalSnapshot,
)


def compute_hybrid_initial_stop(
    entry_price: float,
    daily_atr: float,
    intraday_df: pd.DataFrame,
    timing_cfg: IntradayTimingConfig,
) -> float:
    """
    Hybrid Structure + Daily ATR initial stop-loss:
    Anchors to recent intraday swing low with small buffer, strictly clamped within
    [min_stop_atr_mult * daily_atr, max_stop_atr_mult * daily_atr].
    """
    atr = max(daily_atr, entry_price * 0.005)
    min_dist = timing_cfg.min_stop_atr_mult * atr
    max_dist = timing_cfg.max_stop_atr_mult * atr

    if timing_cfg.initial_stop_mode == "pure_atr" or len(intraday_df) < 6:
        stop_dist = min(max(2.0 * atr, min_dist), max_dist)
        return round(max(0.01, entry_price - stop_dist), 4)

    swing_low = float(intraday_df["low"].tail(12).min())
    structural_stop = swing_low - 0.15 * atr
    raw_dist = entry_price - structural_stop
    clamped_dist = min(max(raw_dist, min_dist), max_dist)
    return round(max(0.01, entry_price - clamped_dist), 4)


def calculate_position_size(
    equity: float,
    entry_price: float,
    initial_stop_price: float,
    risk_cfg: RiskExecutionConfig,
    current_invested_value: float = 0.0,
) -> tuple[int, float, float]:
    """
    Deterministic triple-constrained position sizing:
    1. Single-trade risk cap (default 1% of equity / 1R)
    2. Single-stock max allocation cap (default 15% of equity)
    3. Total portfolio exposure cap (default 70%, reserving 30% rolling cash unless special override is ON)
    """
    one_r = max(entry_price - initial_stop_price, 0.01)
    max_risk_dollars = equity * risk_cfg.risk_per_trade_pct
    max_pos_dollars = equity * risk_cfg.max_position_pct

    shares_by_risk = int(math.floor(max_risk_dollars / one_r))
    shares_by_cap = int(math.floor(max_pos_dollars / max(entry_price, 0.01)))
    shares = max(0, min(shares_by_risk, shares_by_cap))

    if not risk_cfg.allow_exceed_exposure_override:
        max_total_dollars = equity * risk_cfg.max_total_exposure_pct
        remaining_exposure = max(0.0, max_total_dollars - current_invested_value)
        shares_by_total = int(math.floor(remaining_exposure / max(entry_price, 0.01)))
        shares = max(0, min(shares, shares_by_total))

    return shares, round(shares * entry_price, 2), round(shares * one_r, 2)


def detect_intraday_entry_signal(
    run_id: str,
    symbol: str,
    asset_type: Literal["stock", "etf"],
    intraday_df: pd.DataFrame,
    technical: TechnicalSnapshot,
    pattern: PatternMatchResult,
    council: CouncilDecision,
    timing_cfg: IntradayTimingConfig,
    risk_cfg: RiskExecutionConfig,
    account_equity: float,
    current_invested_value: float = 0.0,
) -> IntradaySignal:
    """Detect sub-hourly / 1H pullback-to-EMA or VWAP breakout entry signals."""
    df = intraday_df.copy()
    close = df["close"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    volume = df["volume"].astype(float)

    ema9 = close.ewm(span=9, adjust=False).mean()
    ema21 = close.ewm(span=21, adjust=False).mean()
    typical = (high + low + close) / 3.0
    # Rolling intraday session VWAP approximation (last 26 bars)
    vwap = (typical * volume).rolling(26, min_periods=1).sum() / volume.rolling(26, min_periods=1).sum().replace(0.0, np.nan)
    vwap = vwap.bfill()
    vol_ma = volume.rolling(20, min_periods=1).mean().replace(0.0, np.nan)

    c_now = float(close.iloc[-1])
    c_prev = float(close.iloc[-2]) if len(close) >= 2 else c_now
    o_now = float(df["open"].iloc[-1])
    l_recent = float(low.tail(3).min())
    ema21_now = float(ema21.iloc[-1])
    vwap_now = float(vwap.iloc[-1])
    vol_ratio = float(volume.iloc[-1] / vol_ma.iloc[-1]) if float(vol_ma.iloc[-1]) > 0 else 1.0
    box_high = float(high.iloc[-13:-1].max()) if len(high) >= 13 else float(high.max())

    signal_type: Literal["pullback_ema", "breakout_vwap", "watch_only"] = "watch_only"
    notes = "处于观察队列，等待小时以下周期买点确认。"

    # Entry A: Pullback to EMA21 / VWAP with bullish rebound candle
    touched_support = l_recent <= max(ema21_now, vwap_now) * 1.005
    rebounded = c_now > o_now and c_now >= ema21_now and c_now > c_prev
    if "pullback_ema" in timing_cfg.entry_modes and touched_support and rebounded:
        signal_type = "pullback_ema"
        notes = f"{timing_cfg.timeframe} 回踩 EMA21/VWAP 企稳收阳反包（量比 {vol_ratio:.2f}x）。"

    # Entry B: Volume-confirmed breakout above recent intraday range & VWAP
    if (
        "breakout_vwap" in timing_cfg.entry_modes
        and c_now >= box_high * 0.998
        and c_now > vwap_now
        and vol_ratio >= 1.3
    ):
        signal_type = "breakout_vwap"
        notes = f"{timing_cfg.timeframe} 放量突破近 12 根 K 线箱体上沿且站稳 VWAP（量比 {vol_ratio:.2f}x）。"

    init_stop = compute_hybrid_initial_stop(c_now, technical.atr14, df, timing_cfg)
    one_r = round(max(c_now - init_stop, 0.01), 4)
    shares, pos_val, risk_amt = calculate_position_size(
        account_equity, c_now, init_stop, risk_cfg, current_invested_value=current_invested_value
    )
    primary_stats = pattern.horizon_stats.get(pattern.primary_horizon)

    return IntradaySignal(
        id=f"sig-{uuid.uuid4().hex[:10]}",
        run_id=run_id,
        symbol=symbol,
        asset_type=asset_type,
        timeframe=timing_cfg.timeframe,
        detected_at=datetime.now(timezone.utc).isoformat(),
        signal_type=signal_type,
        entry_price=round(c_now, 2),
        initial_stop_price=round(init_stop, 2),
        one_r=round(one_r, 2),
        breakeven_trigger_price=round(c_now + timing_cfg.breakeven_trigger_r * one_r, 2),
        scale_out_price=round(c_now + timing_cfg.scale_out_trigger_r * one_r, 2),
        suggested_shares=shares,
        position_value=pos_val,
        risk_amount=risk_amt,
        composite_score=council.composite_score,
        win_rate_10d=primary_stats.win_rate if primary_stats else 0.0,
        status="pending_approval" if signal_type != "watch_only" else "expired",
        notes=notes,
    )


def evaluate_position_lifecycle(
    pos: PositionState,
    current_price: float,
    daily_atr: float,
    metadata: AssetMetadata,
    timing_cfg: IntradayTimingConfig,
    extend_hold_active: bool = False,
    ma20: float | None = None,
    ma50: float | None = None,
    enable_trend_breakeven: bool = False,
    enable_trend_partial_tp: bool = False,
    trend_partial_tp_trigger_r: float = 2.0,
    trend_partial_tp_fraction: float = 1.0 / 3.0,
    trend_partial_tp_move_be: bool = True,
) -> dict:
    """
    Deterministic 3-stage Stop-Loss / Take-Profit & Risk Lifecycle Evaluator.
    Hard stops & earnings protection ALWAYS override dynamic extend_hold rules.
    Returns updated PositionState + list of recommended broker actions.
    """
    updated = pos.model_copy(deep=True)
    updated.current_price = round(current_price, 4)
    updated.highest_price_since_entry = max(updated.highest_price_since_entry, current_price)
    updated.unrealized_pnl = round((current_price - updated.avg_entry_price) * updated.qty, 2)
    updated.unrealized_r = round((current_price - updated.avg_entry_price) / max(updated.one_r, 0.01), 3)
    updated.extend_hold_active = extend_hold_active

    actions: list[dict] = []

    # 1. Hard Stop-Market check (top priority, NEVER overridden)
    if current_price <= updated.current_stop_price:
        actions.append(
            {
                "action": "close_all",
                "qty": updated.qty,
                "reason": f"触发硬止损/追踪止损 (${updated.current_stop_price:.2f})",
            }
        )
        return {"position": updated, "actions": actions}

    # 2. Pre-earnings tiered protection (stocks only; ETFs automatically exempt)
    if (
        metadata.asset_type == "stock"
        and metadata.days_to_earnings is not None
        and metadata.days_to_earnings <= timing_cfg.earnings_exit_days_before
    ):
        if updated.unrealized_r < timing_cfg.earnings_protect_min_r:
            actions.append(
                {
                    "action": "close_all",
                    "qty": updated.qty,
                    "reason": f"个股距财报仅 {metadata.days_to_earnings} 天且浮盈 {updated.unrealized_r:.2f}R < +{timing_cfg.earnings_protect_min_r}R，自动平仓避险",
                }
            )
            return {"position": updated, "actions": actions}
        else:
            # Profit >= +2R: ensure reduced to <= 50% of base_qty and tighten stop to 1.5x ATR
            target_max_qty = max(1, int(math.floor(updated.base_qty * 0.5)))
            if updated.qty > target_max_qty:
                sell_qty = updated.qty - target_max_qty
                actions.append(
                    {
                        "action": "scale_out",
                        "qty": sell_qty,
                        "reason": f"财报前 1 日盈利单减仓至半仓以内锁定利润",
                    }
                )
            tight_stop = round(max(updated.current_stop_price, current_price - 1.5 * daily_atr), 2)
            if tight_stop > updated.current_stop_price:
                updated.current_stop_price = tight_stop
                actions.append(
                    {
                        "action": "update_stop",
                        "stop_price": tight_stop,
                        "reason": "财报前收紧追踪止损至 1.5×ATR",
                    }
                )
            return {"position": updated, "actions": actions}

    # Monthly MACD + MA20/50 Trend Style: optional TP8 partial TP (+2R sell 1/3 + BE) or legacy +2.0R BE (both default off in Champion v2), hold until MA20 < MA50 death cross
    if getattr(updated, "strategy_style", "swing_3stage") == "monthly_macd_trend":
        if enable_trend_partial_tp and updated.stage == "initial" and updated.unrealized_r >= trend_partial_tp_trigger_r:
            if updated.qty > 1:
                sell_qty = min(updated.qty - 1, max(1, int(round(updated.base_qty * trend_partial_tp_fraction))))
                actions.append(
                    {
                        "action": "scale_out",
                        "qty": sell_qty,
                        "reason": (
                            f"月线趋势单浮盈达 +{trend_partial_tp_trigger_r:.1f}R，"
                            f"分批止盈卖出 {sell_qty} 股（约 {trend_partial_tp_fraction:.0%}）锁利"
                        ),
                    }
                )
            updated.stage = "scaled_trailing"
            if trend_partial_tp_move_be:
                be_stop = round(max(updated.current_stop_price, updated.avg_entry_price), 2)
                updated.current_stop_price = be_stop
                actions.append(
                    {
                        "action": "update_stop",
                        "stop_price": be_stop,
                        "reason": f"分批止盈后，剩余仓位止损自动上移至保本线 (${be_stop:.2f})",
                    }
                )
        elif enable_trend_breakeven and updated.stage == "initial" and updated.unrealized_r >= timing_cfg.trend_breakeven_trigger_r:
            be_stop = round(max(updated.current_stop_price, updated.avg_entry_price), 2)
            updated.stage = "breakeven"
            updated.current_stop_price = be_stop
            actions.append(
                {
                    "action": "update_stop",
                    "stop_price": be_stop,
                    "reason": f"月线趋势单浮盈达 +{timing_cfg.trend_breakeven_trigger_r}R，止损自动上移至保本线 (${be_stop:.2f})",
                }
            )
        if (
            timing_cfg.trend_exit_on_ma20_cross_50
            and ma20 is not None
            and ma50 is not None
            and ma20 < ma50
        ):
            actions.append(
                {
                    "action": "close_all",
                    "qty": updated.qty,
                    "reason": "日线 MA20 下穿 MA50 死叉，趋势卖出信号触发平仓落袋",
                }
            )
        return {"position": updated, "actions": actions}

    # 3. Stage 1: +1.0R -> move stop to breakeven
    if updated.stage == "initial" and updated.unrealized_r >= timing_cfg.breakeven_trigger_r:
        be_stop = round(max(updated.current_stop_price, updated.avg_entry_price), 2)
        updated.stage = "breakeven"
        updated.current_stop_price = be_stop
        actions.append(
            {
                "action": "update_stop",
                "stop_price": be_stop,
                "reason": f"浮盈达 +{timing_cfg.breakeven_trigger_r}R，止损自动上移至保本线 (${be_stop:.2f})",
            }
        )

    # 4. Stage 2: +2.0R -> scale out 50% + Chandelier 2.5x ATR trailing stop
    if updated.stage != "scaled_trailing" and updated.unrealized_r >= timing_cfg.scale_out_trigger_r:
        sell_qty = max(1, int(math.floor(updated.qty * timing_cfg.scale_out_fraction)))
        updated.stage = "scaled_trailing"
        chandelier = round(
            max(
                updated.current_stop_price,
                updated.avg_entry_price,
                updated.highest_price_since_entry - timing_cfg.trailing_stop_atr_mult * daily_atr,
            ),
            2,
        )
        updated.current_stop_price = chandelier
        actions.append(
            {
                "action": "scale_out",
                "qty": sell_qty,
                "reason": f"浮盈达 +{timing_cfg.scale_out_trigger_r}R，平仓 50% 锁定利润",
            }
        )
        actions.append(
            {
                "action": "update_stop",
                "stop_price": chandelier,
                "reason": f"剩余仓位切换至 Chandelier ({timing_cfg.trailing_stop_atr_mult}×ATR) 追踪止损 (${chandelier:.2f})",
            }
        )
    elif updated.stage == "scaled_trailing":
        chandelier = round(
            max(
                updated.current_stop_price,
                updated.highest_price_since_entry - timing_cfg.trailing_stop_atr_mult * daily_atr,
            ),
            2,
        )
        if chandelier > updated.current_stop_price:
            updated.current_stop_price = chandelier
            actions.append(
                {
                    "action": "update_stop",
                    "stop_price": chandelier,
                    "reason": f"吊灯追踪止损上移至 ${chandelier:.2f}",
                }
            )

    # 5. Smart Dead-Money Time Stop (10d without reaching +0.5R)
    if updated.hold_days >= timing_cfg.dead_money_days and updated.unrealized_r < timing_cfg.dead_money_min_r:
        actions.append(
            {
                "action": "close_all",
                "qty": updated.qty,
                "reason": f"智能时间止损：持仓满 {updated.hold_days} 日未达 +{timing_cfg.dead_money_min_r}R，释放资金",
            }
        )
        return {"position": updated, "actions": actions}

    # 6. Max Hold Days (can be exempted ONLY when dynamic MA20>MA60 extend_hold rule is active)
    if updated.hold_days >= timing_cfg.max_hold_days and not extend_hold_active:
        actions.append(
            {
                "action": "close_all",
                "qty": updated.qty,
                "reason": f"达到最长持仓上限 {timing_cfg.max_hold_days} 交易日",
            }
        )

    return {"position": updated, "actions": actions}
