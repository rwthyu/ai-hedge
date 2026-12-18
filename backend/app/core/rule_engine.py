from __future__ import annotations

import importlib
import inspect
import math
import pkgutil
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from app.core.indicators import compute_indicators_df
from app.schemas.models import (
    DynamicRuleDefinition,
    DynamicRulesConfig,
    PositionState,
    PullbackProbabilityReport,
    RuleCondition,
    RuleEvaluationSummary,
    TechnicalSnapshot,
)
from app.strategies.base import BaseStrategyPlugin


def wilson_confidence_interval(successes: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """Deterministic 95% Wilson score confidence interval for binomial probability."""
    if total <= 0:
        return (0.0, 0.0)
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    return (round(max(0.0, center - half), 4), round(min(1.0, center + half), 4))


def evaluate_condition(cond: RuleCondition, metrics: dict[str, float]) -> bool:
    if cond.left not in metrics:
        return False
    lhs = float(metrics[cond.left])

    if cond.op == "between":
        if not isinstance(cond.right, list) or len(cond.right) != 2:
            return False
        return float(cond.right[0]) <= lhs <= float(cond.right[1])

    if cond.op in ("cross_above", "cross_below"):
        prev_left = metrics.get(f"prev_{cond.left}")
        if prev_left is None:
            return False
        if isinstance(cond.right, str):
            if cond.right not in metrics:
                return False
            rhs = float(metrics[cond.right])
            prev_right = metrics.get(f"prev_{cond.right}")
            if prev_right is None:
                return False
        elif isinstance(cond.right, (int, float)):
            rhs = float(cond.right)
            prev_right = rhs
        else:
            return False
        if cond.op == "cross_above":
            return float(prev_left) <= float(prev_right) and lhs > rhs
        return float(prev_left) >= float(prev_right) and lhs < rhs

    if isinstance(cond.right, str):
        if cond.right not in metrics:
            return False
        rhs = float(metrics[cond.right])
    elif isinstance(cond.right, (int, float)):
        rhs = float(cond.right)
    else:
        return False

    if cond.op == ">":
        return lhs > rhs
    if cond.op == "<":
        return lhs < rhs
    if cond.op == ">=":
        return lhs >= rhs
    if cond.op == "<=":
        return lhs <= rhs
    if cond.op == "==":
        return abs(lhs - rhs) < 1e-9
    return False


def evaluate_rule_list(
    rules: list[DynamicRuleDefinition],
    technical: TechnicalSnapshot,
    stage: str = "position_management",
) -> list[DynamicRuleDefinition]:
    metrics = technical.model_dump()
    matched: list[DynamicRuleDefinition] = []
    for rule in rules:
        if not rule.enabled or rule.stage != stage:
            continue
        if all(evaluate_condition(c, metrics) for c in rule.conditions):
            matched.append(rule)
    return matched


def evaluate_pullback_to_ma20_probability(
    symbol: str,
    daily_df: pd.DataFrame,
    technical: TechnicalSnapshot,
    agent_composite_score: float = 0.0,
    pullback_band: float = 0.015,
    horizon_days: int = 10,
    min_separation: int = 10,
    as_of_idx: int | None = None,
) -> PullbackProbabilityReport:
    """
    Deterministic historical conditional probability for pullback to MA20 in a bullish MA20>MA60 trend.
    Strictly causal: only inspects events whose full forward horizon ends <= as_of_idx.
    Applies bounded (+/-10%) volume & agent adjustment around the historical statistical anchor.
    """
    ind = compute_indicators_df(daily_df)
    end_idx = (len(ind) - 1) if as_of_idx is None else as_of_idx
    cutoff = end_idx - horizon_days

    closes = ind["close"].to_numpy(dtype=float)
    highs = ind["high"].to_numpy(dtype=float)
    ma20 = ind["ma20"].to_numpy(dtype=float)
    ma60 = ind["ma60"].to_numpy(dtype=float)
    dist = ind["dist_to_ma20_pct"].to_numpy(dtype=float)

    # Scan strictly historical pullback events with NMS deduplication
    add_wins = 0
    tp_wins = 0
    samples = 0
    last_event_i = -min_separation - 1

    for i in range(60, max(60, cutoff + 1)):
        if i - last_event_i < min_separation:
            continue
        if ma20[i] > ma60[i] and -pullback_band <= dist[i] <= pullback_band:
            last_event_i = i
            samples += 1
            prior_peak = float(np.max(highs[max(0, i - 15) : i + 1]))
            fwd_closes = closes[i + 1 : i + 1 + horizon_days]
            fwd_highs = highs[i + 1 : i + 1 + horizon_days]
            fwd_ma20 = ma20[i + 1 : i + 1 + horizon_days]

            # Add-position win: rebounds and breaks above prior 15d high or gains >= +3%
            hit_new_high = float(np.max(fwd_highs)) >= prior_peak or (float(fwd_closes[-1]) / closes[i] - 1.0) >= 0.03
            # Take-profit win: closes below MA20 for 2 consecutive days or drops <= -3%
            below_ma20 = fwd_closes < fwd_ma20
            two_day_break = any(bool(below_ma20[k] and below_ma20[k + 1]) for k in range(len(below_ma20) - 1))
            broken = two_day_break or (float(fwd_closes[-1]) / closes[i] - 1.0) <= -0.03

            if hit_new_high and not broken:
                add_wins += 1
            elif broken:
                tp_wins += 1
            else:
                # Neutral resolution splits softly based on terminal return
                if float(fwd_closes[-1]) >= closes[i]:
                    add_wins += 1
                else:
                    tp_wins += 1

    add_base = (add_wins / samples) if samples > 0 else 0.5
    tp_base = (tp_wins / samples) if samples > 0 else 0.5
    add_ci_l, add_ci_h = wilson_confidence_interval(add_wins, samples)
    tp_ci_l, tp_ci_h = wilson_confidence_interval(tp_wins, samples)

    # Bounded deterministic adjustment (+/-0.05 from volume behavior, +/-0.05 from 4-Agent score => max +/-0.10)
    vol_adj = 0.0
    if technical.volume_ratio_20d <= 0.90 and technical.close >= technical.ma20 * 0.995:
        vol_adj = 0.04  # Healthy low-volume pullback holding MA20
    elif technical.volume_ratio_20d >= 1.40 and technical.close < technical.ma20:
        vol_adj = -0.05  # Heavy-volume breakdown below MA20

    agent_adj = max(-0.05, min(0.05, (agent_composite_score / 5.0) * 0.05))
    total_adj = max(-0.10, min(0.10, vol_adj + agent_adj))

    add_adj = round(max(0.05, min(0.95, add_base + total_adj)), 4)
    tp_adj = round(max(0.05, min(0.95, tp_base - total_adj)), 4)
    # Normalize pair so they sum to 1.0 cleanly for intuitive UI display
    pair_sum = add_adj + tp_adj
    if pair_sum > 0:
        add_adj = round(add_adj / pair_sum, 4)
        tp_adj = round(1.0 - add_adj, 4)

    in_bull = technical.ma20 > technical.ma60
    if samples < 5:
        rec = "insufficient_samples"
        rationale = f"历史回踩 20 日线独立样本仅 {samples} 次，统计置信度不足，建议继续观察。"
    elif add_adj >= 0.60 and in_bull:
        rec = "add_position"
        rationale = (
            f"MA20>MA60 多头排列下历史 {samples} 次回踩样本加仓基础胜率 {add_base:.0%}"
            f"（95%CI: {add_ci_l:.0%}~{add_ci_h:.0%}），叠加量价与 Agent 校验后加仓概率 {add_adj:.0%}。"
        )
    elif tp_adj >= 0.58:
        rec = "take_profit"
        rationale = (
            f"历史 {samples} 次同型回踩破位/转弱概率较高（修正后止盈概率 {tp_adj:.0%}），建议锁定利润或收紧止损。"
        )
    else:
        rec = "hold_watch"
        rationale = f"加仓概率 {add_adj:.0%} vs 止盈概率 {tp_adj:.0%} 较为均衡（样本 N={samples}），维持既有止损观察。"

    return PullbackProbabilityReport(
        symbol=symbol,
        as_of=technical.as_of,
        in_bullish_alignment=in_bull,
        dist_to_ma20_pct=technical.dist_to_ma20_pct,
        sample_count=samples,
        add_probability_base=round(add_base, 4),
        take_profit_probability_base=round(tp_base, 4),
        add_probability_adjusted=add_adj,
        take_profit_probability_adjusted=tp_adj,
        add_ci_low=add_ci_l,
        add_ci_high=add_ci_h,
        tp_ci_low=tp_ci_l,
        tp_ci_high=tp_ci_h,
        volume_adjustment=round(vol_adj, 4),
        agent_adjustment=round(agent_adj, 4),
        recommendation=rec,
        rationale=rationale,
    )


def evaluate_position_rules(
    symbol: str,
    daily_df: pd.DataFrame,
    technical: TechnicalSnapshot,
    rules_cfg: DynamicRulesConfig,
    position: PositionState | None = None,
    account_equity: float = 100_000.0,
    max_position_pct: float = 0.15,
    agent_composite_score: float = 0.0,
) -> RuleEvaluationSummary:
    """Evaluate declarative rules + pyramiding guardrails (hard risk always takes top priority)."""
    matched = evaluate_rule_list(rules_cfg.rules, technical, stage="position_management")
    triggered_ids = [r.id for r in matched]
    extend_hold = any(r.action == "extend_hold" for r in matched)

    pullback_report: PullbackProbabilityReport | None = None
    if any(r.action == "evaluate_pullback_probability" for r in matched):
        pullback_report = evaluate_pullback_to_ma20_probability(
            symbol=symbol,
            daily_df=daily_df,
            technical=technical,
            agent_composite_score=agent_composite_score,
        )

    pyramiding_eligible = False
    suggested_add_shares = 0
    block_reason: str | None = None

    if pullback_report and pullback_report.recommendation == "add_position" and position is not None:
        pyr = rules_cfg.pyramiding
        if not pyr.enabled:
            block_reason = "金字塔加仓功能已关闭"
        elif position.unrealized_r < pyr.min_unrealized_r:
            block_reason = f"底仓浮盈 {position.unrealized_r:.2f}R < 要求 +{pyr.min_unrealized_r:.1f}R"
        elif position.adds_count >= pyr.max_adds_per_position:
            block_reason = f"已达最大加仓次数上限 ({pyr.max_adds_per_position} 次)"
        elif pullback_report.sample_count < pyr.min_historical_samples:
            block_reason = f"历史回踩样本数 {pullback_report.sample_count} < 门槛 {pyr.min_historical_samples}"
        elif pullback_report.add_probability_adjusted < pyr.min_add_probability:
            block_reason = f"加仓概率 {pullback_report.add_probability_adjusted:.0%} < 门槛 {pyr.min_add_probability:.0%}"
        else:
            max_by_base = int(math.floor(position.base_qty * pyr.max_add_fraction_of_base))
            max_total_value = account_equity * max_position_pct
            current_value = position.qty * technical.close
            remaining_value = max(0.0, max_total_value - current_value)
            max_by_cap = int(math.floor(remaining_value / max(technical.close, 0.01)))
            suggested_add_shares = max(0, min(max_by_base, max_by_cap))
            if suggested_add_shares > 0:
                pyramiding_eligible = True
            else:
                block_reason = f"已达单股最大仓位上限 ({max_position_pct:.0%})"

    return RuleEvaluationSummary(
        symbol=symbol,
        triggered_rules=triggered_ids,
        extend_hold_active=extend_hold,
        pullback_report=pullback_report,
        pyramiding_eligible=pyramiding_eligible,
        suggested_add_shares=suggested_add_shares,
        pyramiding_block_reason=block_reason,
    )


def discover_strategy_plugins() -> list[dict[str, Any]]:
    """Dynamically discover and instantiate Python plugins in backend/app/strategies/."""
    plugins: list[dict[str, Any]] = []
    pkg_dir = Path(__file__).resolve().parents[1] / "strategies"
    if not pkg_dir.exists():
        return plugins
    for mod_info in pkgutil.iter_modules([str(pkg_dir)]):
        if mod_info.name.startswith("_") or mod_info.name == "base":
            continue
        module = importlib.import_module(f"app.strategies.{mod_info.name}")
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if issubclass(obj, BaseStrategyPlugin) and obj is not BaseStrategyPlugin:
                inst = obj()
                plugins.append(
                    {
                        "plugin_id": inst.plugin_id,
                        "name": inst.name,
                        "description": inst.description,
                        "module": mod_info.name,
                        "instance": inst,
                    }
                )
    return plugins
