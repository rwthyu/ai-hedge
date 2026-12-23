"""
Backfill historical earnings dates & EPS surprise from Yahoo Finance (yfinance)
for all cached US stocks into backend/data_cache/earnings_history.parquet.
Supports resume & periodic checkpointing.
"""
from __future__ import annotations

import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yfinance as yf

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.monthly_trend_engine import _EXCLUDE_NOISY
from scripts.backtest_v3_research_ablation import CACHE_DIR, ETF_EXCLUDE

OUT_PATH = CACHE_DIR / "earnings_history.parquet"


def _fetch_one(sym: str) -> tuple[str, list[dict[str, Any]], str | None]:
    last_err: str | None = None
    for attempt in range(3):
        try:
            ed = yf.Ticker(sym).get_earnings_dates(limit=100)
            if ed is None or ed.empty:
                return sym, [], None
            rows: list[dict[str, Any]] = []
            for idx, r in ed.iterrows():
                rep = r.get("Reported EPS")
                if pd.isna(rep):
                    continue
                est = r.get("EPS Estimate")
                surp = r.get("Surprise(%)")
                rep_f = float(rep)
                est_f = float(est) if pd.notna(est) else np.nan
                if pd.notna(surp):
                    surp_f = float(surp)
                elif not np.isnan(est_f) and abs(est_f) > 1e-6:
                    surp_f = ((rep_f - est_f) / abs(est_f)) * 100.0
                else:
                    surp_f = np.nan

                ts = pd.Timestamp(idx)
                if ts.tzinfo is None:
                    ts = ts.tz_localize("America/New_York")
                else:
                    ts = ts.tz_convert("America/New_York")
                rows.append(
                    {
                        "symbol": sym,
                        "earnings_ts": ts.isoformat(),
                        "earnings_date": ts.strftime("%Y-%m-%d"),
                        "is_after_close": bool(ts.hour >= 16),
                        "eps_estimate": est_f,
                        "reported_eps": rep_f,
                        "surprise_pct": surp_f,
                    }
                )
            return sym, rows, None
        except Exception as exc:
            last_err = str(exc)
            time.sleep(0.5 * (attempt + 1))
    return sym, [], last_err


def main() -> None:
    t0 = time.time()
    syms_raw: set[str] = set()
    for p in CACHE_DIR.glob("*_1d*.parquet"):
        sym = p.name.split("_1d")[0].upper()
        if sym.startswith("^") or sym in _EXCLUDE_NOISY or sym in ETF_EXCLUDE:
            continue
        syms_raw.add(sym)
    syms = sorted(syms_raw)

    existing_rows: list[dict[str, Any]] = []
    done_syms: set[str] = set()
    if OUT_PATH.exists():
        try:
            old_df = pd.read_parquet(OUT_PATH)
            if not old_df.empty and "symbol" in old_df.columns:
                existing_rows = old_df.to_dict("records")
                done_syms = set(old_df["symbol"].astype(str).unique())
        except Exception:
            pass

    todo = [s for s in syms if s not in done_syms]
    print(f"Total stocks={len(syms)}, already cached={len(done_syms)}, to fetch={len(todo)}")

    new_rows: list[dict[str, Any]] = []
    ok_cnt = 0
    err_cnt = 0
    if todo:
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = {pool.submit(_fetch_one, s): s for s in todo}
            for idx, fut in enumerate(as_completed(futs), 1):
                sym, rows, err = fut.result()
                if rows:
                    new_rows.extend(rows)
                    ok_cnt += 1
                elif err:
                    err_cnt += 1
                if idx % 60 == 0 or idx == len(todo):
                    merged = existing_rows + new_rows
                    if merged:
                        df_save = pd.DataFrame(merged).drop_duplicates(subset=["symbol", "earnings_date"], keep="last")
                        df_save.sort_values(["symbol", "earnings_date"], inplace=True)
                        df_save.to_parquet(OUT_PATH, index=False)
                    print(f"  [{idx}/{len(todo)}] ok={ok_cnt} err={err_cnt} total_rows={len(merged)} | {time.time()-t0:.1f}s")

    if not OUT_PATH.exists():
        raise SystemExit("No earnings rows collected.")

    final_df = pd.read_parquet(OUT_PATH)
    final_df = final_df.drop_duplicates(subset=["symbol", "earnings_date"], keep="last").sort_values(["symbol", "earnings_date"])
    final_df.to_parquet(OUT_PATH, index=False)

    n_syms = final_df["symbol"].nunique()
    is_cnt = int((final_df["earnings_date"] <= "2020-12-31").sum())
    oos_cnt = int((final_df["earnings_date"] >= "2021-01-01").sum())
    print(
        f"Saved {OUT_PATH} | symbols_with_data={n_syms}/{len(syms)} | "
        f"total_rows={len(final_df)} | range={final_df['earnings_date'].min()}..{final_df['earnings_date'].max()} | "
        f"IS_rows={is_cnt} | OOS_rows={oos_cnt} | {time.time()-t0:.1f}s"
    )


if __name__ == "__main__":
    main()
