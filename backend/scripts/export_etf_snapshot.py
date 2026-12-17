"""Export a privacy-safe, stateless daily ETF Market Temperature & Strategy snapshot JSON
for static GitHub Pages publishing (mobile & PC access without a backend server).

Usage (from repository root or backend/):
    python backend/scripts/export_etf_snapshot.py --out frontend/public/etf_snapshot.json
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.data_loader import MarketDataLoader
from app.core.etf_sleeve import (
    DEFENSIVE_ETFS,
    EQUITY_BROAD_ETFS,
    EtfSleeveManager,
    STRATEGY_MODES_META,
    compute_us_market_temperature,
    diagnose_market_regime,
)
from app.schemas.models import PortfolioAllocationConfig


def build_etf_snapshot() -> dict:
    loader = MarketDataLoader()

    def _safe_daily(sym: str, years: int = 15):
        try:
            df = loader.load_daily_ohlcv(sym, years=years, force_refresh=True)
            return df if df is not None and len(df) > 0 else None
        except Exception as exc:
            print(f"[warn] failed to fetch {sym}: {exc}", file=sys.stderr)
            return None

    spy_df = _safe_daily("SPY", years=15)
    if spy_df is None or len(spy_df) < 60:
        raise RuntimeError("Unable to load SPY 15-year daily OHLCV for ETF snapshot.")

    qqq_df = _safe_daily("QQQ", years=15)
    vix_df = _safe_daily("^VIX", years=15)
    tnx_df = _safe_daily("^TNX", years=15)
    tlt_df = _safe_daily("TLT", years=15)

    spy_meta = loader.load_metadata("SPY", "etf", spy_df)
    pe_is_live = bool(spy_meta.pe_ratio and 8.0 <= float(spy_meta.pe_ratio) <= 60.0)
    pe_src = "yfinance ETF口径" if pe_is_live else "默认估算 (24.5)"

    market_temperatures_by_years: dict[str, dict] = {}
    for yrs in (10, 15):
        market_temperatures_by_years[str(yrs)] = compute_us_market_temperature(
            spy_df=spy_df,
            qqq_df=qqq_df,
            vix_df=vix_df,
            tnx_df=tnx_df,
            tlt_df=tlt_df,
            spy_pe=spy_meta.pe_ratio,
            spy_pe_source=pe_src,
            window_years=yrs,
        )
    market_temp = market_temperatures_by_years["10"]
    market_diag = diagnose_market_regime(spy_df)

    # Fetch latest prices for all catalog ETFs (1Y lookback is fast and lightweight)
    all_syms = sorted(set(DEFENSIVE_ETFS.keys()) | set(EQUITY_BROAD_ETFS.keys()))
    prices: dict[str, float] = {"SPY": round(float(spy_df["close"].iloc[-1]), 2)}
    if qqq_df is not None:
        prices["QQQ"] = round(float(qqq_df["close"].iloc[-1]), 2)
    if tlt_df is not None:
        prices["TLT"] = round(float(tlt_df["close"].iloc[-1]), 2)

    for sym in all_syms:
        if sym in prices:
            continue
        df_1y = _safe_daily(sym, years=1)
        if df_1y is not None and len(df_1y) > 0:
            prices[sym] = round(float(df_1y["close"].iloc[-1]), 2)

    # Precompute exact Strategy A/B/C rules & live thermometer guidance for all regimes
    # (uses clean public default $300k = $100k stock + $200k ETF; zero personal DB data)
    suggested_regime = market_diag.get("suggested_regime", "bull")
    if suggested_regime not in ("bull", "neutral", "bear"):
        suggested_regime = "bull"

    strategy_matrix_by_years: dict[str, dict[str, dict[str, dict]]] = {}
    for yrs_key, mt_obj in market_temperatures_by_years.items():
        mat: dict[str, dict[str, dict]] = {}
        for mode_key in STRATEGY_MODES_META:
            mat[mode_key] = {}
            for reg_key in ("bull", "neutral", "bear"):
                alloc = PortfolioAllocationConfig(active_regime=reg_key)
                eff_rules, guidance = EtfSleeveManager.resolve_strategy_rules_and_guidance(
                    strategy_mode=mode_key,
                    alloc_cfg=alloc,
                    market_temp=mt_obj,
                )
                mat[mode_key][reg_key] = {
                    "regime_rules": eff_rules,
                    "strategy_guidance": guidance,
                }
        strategy_matrix_by_years[yrs_key] = mat
    strategy_matrix = strategy_matrix_by_years["10"]

    spy_10y_slice = spy_df.tail(2520)
    data_coverage_by_years = {
        "10": {"start_date": str(spy_10y_slice.index[0])[:10], "bars": int(len(spy_10y_slice))},
        "15": {"start_date": str(spy_df.index[0])[:10], "bars": int(len(spy_df))},
    }

    now_utc = datetime.now(timezone.utc)
    now_cn = now_utc + timedelta(hours=8)
    as_of_date = str(spy_df.index[-1])[:10]

    default_alloc = PortfolioAllocationConfig(active_regime=suggested_regime)
    default_plan = EtfSleeveManager._default_plan(spy_price=prices["SPY"])
    default_plan["strategy_mode"] = "strategy_b"

    return {
        "snapshot_version": 1,
        "generated_at_utc": now_utc.strftime("%Y-%m-%d %H:%M UTC"),
        "generated_at_cn": now_cn.strftime("%Y-%m-%d %H:%M 北京时间"),
        "as_of_date": as_of_date,
        "default_regime": suggested_regime,
        "default_strategy_mode": "strategy_b",
        "total_capital_usd": default_alloc.total_capital_usd,
        "stock_sleeve_cap_usd": default_alloc.stock_sleeve_cap_usd,
        "etf_sleeve_capital_usd": default_alloc.etf_sleeve_capital_usd,
        "all_regimes": {k: v.model_dump() for k, v in default_alloc.regimes.items()},
        "market_temperature": market_temp,
        "market_temperatures_by_years": market_temperatures_by_years,
        "market_diagnostic": market_diag,
        "strategy_matrix": strategy_matrix,
        "strategy_matrix_by_years": strategy_matrix_by_years,
        "data_coverage_by_years": data_coverage_by_years,
        "prices": prices,
        "default_plan": default_plan,
        "catalog": {
            "defensive": [{"symbol": k, "name": v} for k, v in DEFENSIVE_ETFS.items()],
            "equity_broad": [{"symbol": k, "name": v} for k, v in EQUITY_BROAD_ETFS.items()],
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Export static ETF dashboard snapshot JSON.")
    parser.add_argument(
        "--out",
        type=Path,
        default=BACKEND_DIR.parent / "frontend" / "public" / "etf_snapshot.json",
        help="Output JSON path (default: frontend/public/etf_snapshot.json)",
    )
    args = parser.parse_args()

    snapshot = build_etf_snapshot()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    mt = snapshot["market_temperature"]
    print(
        f"[ok] Exported ETF snapshot -> {args.out} "
        f"(as_of={snapshot['as_of_date']}, sent={mt['us_market_temp']}C, erp={mt['erp_temp']}C, "
        f"prices={len(snapshot['prices'])} ETFs)"
    )


if __name__ == "__main__":
    main()
