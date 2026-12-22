"""
Backfill 15-year daily adjusted OHLCV Parquets into backend/data_cache/:
1. All active S&P 500 + Nasdaq-100 constituents from index_constituents.json (~511 stocks).
2. All historical S&P 500 constituents removed/delisted over the past 15 years (2011-01-01 onward),
   sourced deterministically from hanshof/sp500_constituents historical snapshot CSV + OTC ticker aliases.
3. Resumable (skips existing >=250-bar _1d_15y.parquet unless --force) and writes a JSON audit report.
   Never synthesizes or fabricates data: tickers purged by Yahoo Finance after full delisting are logged honestly.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import yfinance as yf
from curl_cffi import requests as creq

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.monthly_trend_engine import _EXCLUDE_NOISY

CACHE_DIR = BACKEND_DIR / "data_cache"
HIST_SP500_URL = "https://raw.githubusercontent.com/hanshof/sp500_constituents/main/sp_500_historical_components.csv"
HIST_SP500_CACHE = CACHE_DIR / "sp500_historical_components.csv"

# Known OTC ticker aliases for bankrupt/removed S&P 500 companies where Yahoo Finance retains history under OTC ticker
OTC_ALIASES: dict[str, str] = {
    "FRC": "FRCB",
    "SIVB": "SIVBQ",
    "BBBY": "BBBYQ",
    "ENDP": "ENDPQ",
    "MNK": "MNKKQ",
    "WLL": "WLL",
    "CHK": "EXE",
}


def _norm_ticker(sym: str) -> str:
    return str(sym or "").strip().upper().replace(".", "-")


def _atomic_write_parquet(df: pd.DataFrame, target: Path) -> None:
    tmp = target.with_name(f"{target.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        df.to_parquet(tmp)
        os.replace(tmp, target)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        raise


def _normalize_ohlcv(df: pd.DataFrame) -> pd.DataFrame | None:
    if df is None or df.empty:
        return None
    out = df.copy()
    if isinstance(out.columns, pd.MultiIndex):
        out.columns = [str(c[0]).lower() for c in out.columns]
    else:
        out.columns = [str(c).lower() for c in out.columns]
    req = ["open", "high", "low", "close", "volume"]
    if not set(req).issubset(out.columns):
        return None
    out = out[req].dropna()
    if out.empty:
        return None
    if isinstance(out.index, pd.DatetimeIndex) and out.index.tz is not None:
        out.index = out.index.tz_localize(None)
    out = out[~out.index.duplicated(keep="last")].sort_index()
    out = out[(out["close"] > 0) & (out["volume"] >= 0)]
    return out


def load_active_universe() -> set[str]:
    cf = CACHE_DIR / "index_constituents.json"
    if not cf.exists():
        raise FileNotFoundError(f"Missing {cf}")
    items = json.loads(cf.read_text(encoding="utf-8")).get("items", {})
    return {_norm_ticker(k) for k in items.keys() if _norm_ticker(k) and _norm_ticker(k) not in _EXCLUDE_NOISY}


def load_historical_removed_sp500(since_date: str = "2011-01-01", active: set[str] | None = None) -> set[str]:
    if not HIST_SP500_CACHE.exists():
        print(f"Downloading historical S&P 500 constituents from {HIST_SP500_URL} ...")
        r = creq.get(HIST_SP500_URL, impersonate="chrome", timeout=25)
        r.raise_for_status()
        HIST_SP500_CACHE.write_text(r.text, encoding="utf-8")

    df = pd.read_csv(HIST_SP500_CACHE)
    df = df[df["date"] >= since_date]
    hist_syms: set[str] = set()
    for cell in df["tickers"].dropna():
        for raw_t in str(cell).split(","):
            t = _norm_ticker(raw_t)
            if t and t not in _EXCLUDE_NOISY:
                hist_syms.add(t)

    active_set = active or set()
    removed = hist_syms - active_set
    # Add OTC aliases for known bankrupt S&P 500 names
    for orig, otc in OTC_ALIASES.items():
        if orig in removed and otc not in active_set:
            removed.add(otc)
    return removed


def _has_valid_15y(sym: str, min_bars: int = 250) -> bool:
    p = CACHE_DIR / f"{sym}_1d_15y.parquet"
    if not p.exists():
        return False
    try:
        df = pd.read_parquet(p)
        return len(df) >= min_bars
    except Exception:
        return False


def download_batch_15y(
    symbols: list[str],
    *,
    batch_size: int = 40,
    min_bars: int = 250,
    force: bool = False,
    label: str = "stocks",
) -> dict[str, Any]:
    already_cached: list[str] = []
    todo: list[str] = []
    for sym in sorted(symbols):
        if not force and _has_valid_15y(sym, min_bars=min_bars):
            already_cached.append(sym)
        else:
            todo.append(sym)

    print(f"[{label}] total={len(symbols)}, already_cached={len(already_cached)}, to_download={len(todo)}")
    downloaded: list[str] = []
    unavailable: list[str] = []

    for i in range(0, len(todo), batch_size):
        batch = todo[i : i + batch_size]
        b_num = i // batch_size + 1
        b_tot = (len(todo) + batch_size - 1) // batch_size
        print(f"  [{label}] batch {b_num}/{b_tot} ({len(batch)} tickers)...", flush=True)
        try:
            raw = yf.download(
                batch,
                period="15y",
                interval="1d",
                auto_adjust=True,
                group_by="ticker",
                threads=True,
                progress=False,
            )
        except Exception as exc:
            print(f"    batch error: {exc}", flush=True)
            raw = None

        for sym in batch:
            sub = None
            if raw is not None and not raw.empty:
                try:
                    if isinstance(raw.columns, pd.MultiIndex):
                        if sym in raw.columns.get_level_values(0):
                            sub = raw[sym]
                    elif len(batch) == 1:
                        sub = raw
                except Exception:
                    sub = None

            norm = _normalize_ohlcv(sub) if sub is not None else None
            if norm is not None and len(norm) >= min_bars:
                _atomic_write_parquet(norm, CACHE_DIR / f"{sym}_1d_15y.parquet")
                downloaded.append(sym)
            else:
                unavailable.append(sym)

        time.sleep(0.4)

    return {
        "total": len(symbols),
        "already_cached": len(already_cached),
        "downloaded": len(downloaded),
        "unavailable_count": len(unavailable),
        "downloaded_symbols": downloaded,
        "unavailable_symbols": unavailable,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill 15y daily OHLCV cache for active + removed S&P 500 stocks.")
    parser.add_argument("--force", action="store_true", help="Re-download even if _1d_15y.parquet exists.")
    parser.add_argument("--batch-size", type=int, default=40, help="yfinance batch size.")
    args = parser.parse_args()

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    active = load_active_universe()
    removed = load_historical_removed_sp500(since_date="2011-01-01", active=active)

    print(f"Universe: active={len(active)}, historical_removed_since_2011={len(removed)}")

    active_res = download_batch_15y(
        sorted(active),
        batch_size=args.batch_size,
        min_bars=250,
        force=args.force,
        label="active_sp500_ndx100",
    )
    removed_res = download_batch_15y(
        sorted(removed),
        batch_size=args.batch_size,
        min_bars=250,
        force=args.force,
        label="historical_removed_sp500",
    )

    report = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "since_date": "2011-01-01",
        "active": {k: v for k, v in active_res.items() if k != "downloaded_symbols"},
        "historical_removed": {
            "total": removed_res["total"],
            "already_cached": removed_res["already_cached"],
            "downloaded": removed_res["downloaded"],
            "unavailable_count": removed_res["unavailable_count"],
            "downloaded_symbols": removed_res["downloaded_symbols"],
            "unavailable_symbols": removed_res["unavailable_symbols"],
        },
    }
    report_path = CACHE_DIR / "backfill_15y_report.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nDone! Report saved to {report_path}")
    print(
        f"Summary: active_ok={active_res['already_cached'] + active_res['downloaded']}/{active_res['total']} | "
        f"removed_ok={removed_res['already_cached'] + removed_res['downloaded']}/{removed_res['total']} "
        f"(unavailable/delisted_purged={removed_res['unavailable_count']})"
    )


if __name__ == "__main__":
    main()
