import numpy as np

from app.core.data_loader import generate_synthetic_daily_ohlcv
from app.core.pattern_matcher import (
    compute_pattern_winrate_guidance,
    find_similar_patterns,
    run_walk_forward_backtest,
)
from app.schemas.models import (
    HistoricalMatchFragment,
    HorizonStats,
    PatternMatchingConfig,
    PatternMatchResult,
    StrategyConfigModel,
)


def test_pattern_matcher_has_zero_lookahead_bias():
    """Mutating future prices strictly after as_of_idx must produce byte-identical pattern results."""
    df_orig = generate_synthetic_daily_ohlcv("NVDA", bars=600)
    df_mut = df_orig.copy()
    as_of_idx = 450

    # Wildly corrupt all future bars after as_of_idx
    df_mut.iloc[as_of_idx + 1 :, df_mut.columns.get_loc("close")] *= 10.0
    df_mut.iloc[as_of_idx + 1 :, df_mut.columns.get_loc("high")] *= 10.0
    df_mut.iloc[as_of_idx + 1 :, df_mut.columns.get_loc("low")] *= 0.1

    cfg = PatternMatchingConfig(window_days=20, top_k=10, horizons=[5, 10, 15], use_dtw_rerank=True)
    res_orig = find_similar_patterns("NVDA", df_orig, cfg, as_of_idx=as_of_idx)
    res_mut = find_similar_patterns("NVDA", df_mut, cfg, as_of_idx=as_of_idx)

    assert res_orig.as_of == res_mut.as_of
    assert len(res_orig.matches) == len(res_mut.matches) == 10
    for m1, m2 in zip(res_orig.matches, res_mut.matches):
        assert m1.end_date == m2.end_date
        assert m1.end_date < res_orig.as_of
        assert m1.forward_returns == m2.forward_returns
        assert m1.max_drawdowns == m2.max_drawdowns


def test_pattern_matcher_applies_slippage_and_commission():
    df = generate_synthetic_daily_ohlcv("MSFT", bars=500)
    cfg_zero = PatternMatchingConfig(slippage_bps=0.0, commission_bps=0.0, use_dtw_rerank=False)
    cfg_cost = PatternMatchingConfig(slippage_bps=10.0, commission_bps=5.0, use_dtw_rerank=False)

    r0 = find_similar_patterns("MSFT", df, cfg_zero)
    rc = find_similar_patterns("MSFT", df, cfg_cost)
    expected_diff = 2.0 * (10.0 + 5.0) / 10_000.0
    diff = r0.horizon_stats[10].expected_return - rc.horizon_stats[10].expected_return
    assert np.isclose(diff, expected_diff, atol=1e-4)


def test_walk_forward_backtest_runs_and_computes_metrics():
    cfg = StrategyConfigModel()
    cfg.pattern_matching.min_win_rate = 0.45
    cfg.pattern_matching.min_expected_return = 0.0
    daily_map = {
        "AAPL": generate_synthetic_daily_ohlcv("AAPL", bars=520),
        "MSFT": generate_synthetic_daily_ohlcv("MSFT", bars=520),
        "SPY": generate_synthetic_daily_ohlcv("SPY", bars=520),
    }
    res = run_walk_forward_backtest(daily_map, daily_map["SPY"], cfg, test_bars=180, step_days=5)
    assert len(res.equity_curve) == 180
    assert res.max_drawdown <= 0.0
    assert 0.0 <= res.win_rate <= 1.0


def test_pattern_winrate_guidance_scoring_and_grades():
    def _frag(sim: float) -> HistoricalMatchFragment:
        return HistoricalMatchFragment(
            source_symbol="NVDA",
            start_date="2024-01-01",
            end_date="2024-01-20",
            similarity_score=sim,
            euclidean_dist=0.5,
            dtw_dist=0.4,
            normalized_pattern=[0.0] * 5,
            forward_returns={5: 0.03, 10: 0.06, 15: 0.08},
            forward_paths={10: [0.01, 0.06]},
            max_drawdowns={5: -0.01, 10: -0.02, 15: -0.025},
        )

    strong = PatternMatchResult(
        symbol="NVDA",
        as_of="2026-01-01",
        window_days=20,
        current_normalized=[0.0] * 5,
        current_dates=["2025-12-25"] * 5,
        matches=[_frag(0.88) for _ in range(10)],
        horizon_stats={
            5: HorizonStats(horizon_days=5, win_rate=0.75, expected_return=0.03, median_return=0.03, avg_max_drawdown=-0.015, profit_factor=3.0, sample_count=10),
            10: HorizonStats(horizon_days=10, win_rate=0.80, expected_return=0.055, median_return=0.05, avg_max_drawdown=-0.02, profit_factor=3.5, sample_count=10),
            15: HorizonStats(horizon_days=15, win_rate=0.75, expected_return=0.07, median_return=0.06, avg_max_drawdown=-0.025, profit_factor=3.2, sample_count=10),
        },
        primary_horizon=10,
        passed=True,
        reasons=[],
    )
    g_strong = compute_pattern_winrate_guidance(strong)
    assert g_strong["grade"] == "S"
    assert g_strong["score"] >= 75.0
    assert g_strong["position_scale"] == 1.0

    weak = PatternMatchResult(
        symbol="TEST",
        as_of="2026-01-01",
        window_days=20,
        current_normalized=[0.0] * 5,
        current_dates=["2025-12-25"] * 5,
        matches=[_frag(0.35) for _ in range(4)],
        horizon_stats={
            5: HorizonStats(horizon_days=5, win_rate=0.30, expected_return=-0.01, median_return=-0.01, avg_max_drawdown=-0.09, profit_factor=0.6, sample_count=4),
            10: HorizonStats(horizon_days=10, win_rate=0.35, expected_return=-0.02, median_return=-0.02, avg_max_drawdown=-0.11, profit_factor=0.5, sample_count=4),
            15: HorizonStats(horizon_days=15, win_rate=0.30, expected_return=-0.03, median_return=-0.03, avg_max_drawdown=-0.12, profit_factor=0.4, sample_count=4),
        },
        primary_horizon=10,
        passed=False,
        reasons=["win_rate low"],
    )
    g_weak = compute_pattern_winrate_guidance(weak)
    assert g_weak["grade"] == "C"
    assert g_weak["score"] < 45.0
    assert g_weak["position_scale"] <= 0.25

    empty = PatternMatchResult(
        symbol="EMPTY",
        as_of="2026-01-01",
        window_days=20,
        current_normalized=[],
        current_dates=[],
        matches=[],
        horizon_stats={},
        primary_horizon=10,
        passed=False,
        reasons=[],
    )
    g_empty = compute_pattern_winrate_guidance(empty)
    assert g_empty["score"] == 0.0
    assert g_empty["grade"] == "C"
    assert g_empty["position_scale"] == 0.0

    df = generate_synthetic_daily_ohlcv("AAPL", bars=400)
    real_res = find_similar_patterns("AAPL", df, PatternMatchingConfig(use_dtw_rerank=False))
    g_real = compute_pattern_winrate_guidance(real_res)
    assert 0.0 <= g_real["score"] <= 100.0
    assert g_real["grade"] in {"S", "A", "B", "C"}
