import numpy as np

from app.core.data_loader import generate_synthetic_daily_ohlcv
from app.core.pattern_matcher import find_similar_patterns, run_walk_forward_backtest
from app.schemas.models import PatternMatchingConfig, StrategyConfigModel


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
