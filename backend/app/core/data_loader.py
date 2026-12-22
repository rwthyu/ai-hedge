from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd

from app.schemas.models import (
    AssetMetadata,
    LiquidityCheckResult,
    LiquidityFiltersConfig,
    NewsEvent,
    StrategyConfigModel,
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CACHE_DIR = PROJECT_ROOT / "backend" / "data_cache"

# Curated fallback metadata for major liquid US stocks & ETFs when offline/synthetic
BUILTIN_METADATA: dict[str, dict] = {
    "AAPL": {"type": "stock", "name": "Apple Inc.", "sector": "Technology", "cap": 3.4e12, "pe": 31.2, "fpe": 28.1, "pb": 45.0, "ps": 8.8, "rev_g": 0.08, "roe": 1.45, "price": 228.0, "vol": 48e6},
    "MSFT": {"type": "stock", "name": "Microsoft Corp.", "sector": "Technology", "cap": 3.1e12, "pe": 34.5, "fpe": 29.8, "pb": 11.4, "ps": 12.6, "rev_g": 0.15, "roe": 0.36, "price": 430.0, "vol": 21e6},
    "NVDA": {"type": "stock", "name": "NVIDIA Corp.", "sector": "Semiconductors", "cap": 3.3e12, "pe": 48.0, "fpe": 33.5, "pb": 42.0, "ps": 24.0, "rev_g": 0.62, "roe": 0.91, "price": 138.0, "vol": 240e6},
    "AMZN": {"type": "stock", "name": "Amazon.com Inc.", "sector": "Consumer Cyclical", "cap": 2.2e12, "pe": 41.0, "fpe": 33.0, "pb": 8.2, "ps": 3.6, "rev_g": 0.12, "roe": 0.22, "price": 212.0, "vol": 39e6},
    "META": {"type": "stock", "name": "Meta Platforms", "sector": "Communication", "cap": 1.5e12, "pe": 27.4, "fpe": 23.8, "pb": 9.0, "ps": 9.6, "rev_g": 0.19, "roe": 0.34, "price": 595.0, "vol": 14e6},
    "GOOGL": {"type": "stock", "name": "Alphabet Inc.", "sector": "Communication", "cap": 2.1e12, "pe": 23.1, "fpe": 20.5, "pb": 6.8, "ps": 6.3, "rev_g": 0.14, "roe": 0.30, "price": 178.0, "vol": 24e6},
    "AMD": {"type": "stock", "name": "Advanced Micro Devices", "sector": "Semiconductors", "cap": 2.3e11, "pe": 39.0, "fpe": 28.0, "pb": 4.1, "ps": 9.2, "rev_g": 0.21, "roe": 0.11, "price": 145.0, "vol": 42e6},
    "AVGO": {"type": "stock", "name": "Broadcom Inc.", "sector": "Semiconductors", "cap": 8.4e11, "pe": 36.5, "fpe": 27.4, "pb": 12.1, "ps": 15.2, "rev_g": 0.31, "roe": 0.33, "price": 182.0, "vol": 26e6},
    "NFLX": {"type": "stock", "name": "Netflix Inc.", "sector": "Communication", "cap": 3.7e11, "pe": 42.0, "fpe": 34.0, "pb": 14.5, "ps": 9.5, "rev_g": 0.15, "roe": 0.35, "price": 860.0, "vol": 3.8e6},
    "TSLA": {"type": "stock", "name": "Tesla Inc.", "sector": "Consumer Cyclical", "cap": 1.1e12, "pe": 78.0, "fpe": 64.0, "pb": 14.0, "ps": 10.4, "rev_g": 0.09, "roe": 0.18, "price": 340.0, "vol": 78e6},
    "JPM": {"type": "stock", "name": "JPMorgan Chase", "sector": "Financials", "cap": 6.8e11, "pe": 13.2, "fpe": 13.5, "pb": 2.1, "ps": 4.0, "rev_g": 0.08, "roe": 0.17, "price": 242.0, "vol": 9.5e6},
    "LLY": {"type": "stock", "name": "Eli Lilly & Co.", "sector": "Healthcare", "cap": 7.6e11, "pe": 58.0, "fpe": 36.0, "pb": 45.0, "ps": 18.0, "rev_g": 0.32, "roe": 0.65, "price": 815.0, "vol": 3.4e6},
    "COST": {"type": "stock", "name": "Costco Wholesale", "sector": "Consumer Defensive", "cap": 4.2e11, "pe": 52.0, "fpe": 47.0, "pb": 17.0, "ps": 1.6, "rev_g": 0.07, "roe": 0.31, "price": 945.0, "vol": 2.1e6},
    "XOM": {"type": "stock", "name": "Exxon Mobil Corp.", "sector": "Energy", "cap": 5.1e11, "pe": 14.0, "fpe": 13.8, "pb": 1.9, "ps": 1.4, "rev_g": 0.04, "roe": 0.14, "price": 118.0, "vol": 15e6},
    "UNH": {"type": "stock", "name": "UnitedHealth Group", "sector": "Healthcare", "cap": 5.2e11, "pe": 21.0, "fpe": 18.5, "pb": 5.2, "ps": 1.3, "rev_g": 0.09, "roe": 0.25, "price": 565.0, "vol": 3.5e6},
    "SPY": {"type": "etf", "name": "SPDR S&P 500 ETF Trust", "sector": "Broad Market ETF", "aum": 5.9e11, "exp": 0.0009, "price": 595.0, "vol": 55e6},
    "QQQ": {"type": "etf", "name": "Invesco QQQ Trust", "sector": "Nasdaq-100 ETF", "aum": 3.1e11, "exp": 0.0020, "price": 512.0, "vol": 38e6},
    "IWM": {"type": "etf", "name": "iShares Russell 2000 ETF", "sector": "Small Cap ETF", "aum": 7.2e10, "exp": 0.0019, "price": 232.0, "vol": 28e6},
    "SMH": {"type": "etf", "name": "VanEck Semiconductor ETF", "sector": "Semiconductors ETF", "aum": 2.5e10, "exp": 0.0035, "price": 252.0, "vol": 7.5e6},
    "XLK": {"type": "etf", "name": "Technology Select Sector SPDR", "sector": "Tech ETF", "aum": 7.0e10, "exp": 0.0009, "price": 236.0, "vol": 6.2e6},
    "XLF": {"type": "etf", "name": "Financial Select Sector SPDR", "sector": "Financials ETF", "aum": 4.8e10, "exp": 0.0009, "price": 49.0, "vol": 42e6},
    "XLE": {"type": "etf", "name": "Energy Select Sector SPDR", "sector": "Energy ETF", "aum": 3.7e10, "exp": 0.0009, "price": 94.0, "vol": 14e6},
    "XLV": {"type": "etf", "name": "Health Care Select Sector SPDR", "sector": "Healthcare ETF", "aum": 4.0e10, "exp": 0.0009, "price": 148.0, "vol": 8.5e6},
    "GLD": {"type": "etf", "name": "SPDR Gold Shares", "sector": "Commodities ETF", "aum": 7.5e10, "exp": 0.0040, "price": 248.0, "vol": 7.8e6},
    "TLT": {"type": "etf", "name": "iShares 20+ Year Treasury Bond ETF", "sector": "Fixed Income ETF", "aum": 5.8e10, "exp": 0.0015, "price": 93.0, "vol": 34e6},
    "ORCL": {"type": "stock", "name": "Oracle Corporation", "sector": "Technology", "cap": 4.9e11, "pe": 44.0, "fpe": 27.0, "price": 176.0, "vol": 9.5e6},
    "CRM": {"type": "stock", "name": "Salesforce, Inc.", "sector": "Technology", "cap": 3.2e11, "pe": 55.0, "fpe": 31.0, "price": 335.0, "vol": 6.2e6},
    "PLTR": {"type": "stock", "name": "Palantir Technologies Inc.", "sector": "Technology", "cap": 1.6e11, "pe": 180.0, "fpe": 120.0, "price": 72.0, "vol": 68e6},
    "TSM": {"type": "stock", "name": "Taiwan Semiconductor Manufacturing Co.", "sector": "Semiconductors", "cap": 1.0e12, "pe": 30.0, "fpe": 22.0, "price": 198.0, "vol": 14e6},
    "ASML": {"type": "stock", "name": "ASML Holding N.V.", "sector": "Semiconductors", "cap": 2.9e11, "pe": 36.0, "fpe": 29.0, "price": 720.0, "vol": 1.6e6},
    "MU": {"type": "stock", "name": "Micron Technology, Inc.", "sector": "Semiconductors", "cap": 1.1e11, "pe": 25.0, "fpe": 12.0, "price": 102.0, "vol": 22e6},
    "QCOM": {"type": "stock", "name": "QUALCOMM Incorporated", "sector": "Semiconductors", "cap": 1.8e11, "pe": 19.0, "fpe": 14.5, "price": 162.0, "vol": 8.5e6},
    "ARM": {"type": "stock", "name": "Arm Holdings plc", "sector": "Semiconductors", "cap": 1.5e11, "pe": 120.0, "fpe": 70.0, "price": 142.0, "vol": 7.0e6},
    "V": {"type": "stock", "name": "Visa Inc.", "sector": "Financials", "cap": 6.1e11, "pe": 31.0, "fpe": 26.5, "price": 312.0, "vol": 6.8e6},
    "MA": {"type": "stock", "name": "Mastercard Incorporated", "sector": "Financials", "cap": 4.8e11, "pe": 38.0, "fpe": 32.0, "price": 525.0, "vol": 2.9e6},
    "WMT": {"type": "stock", "name": "Walmart Inc.", "sector": "Consumer Defensive", "cap": 7.5e11, "pe": 38.0, "fpe": 34.0, "price": 93.0, "vol": 16e6},
    "PANW": {"type": "stock", "name": "Palo Alto Networks, Inc.", "sector": "Cybersecurity", "cap": 1.3e11, "pe": 52.0, "fpe": 44.0, "price": 392.0, "vol": 2.5e6},
    "CRWD": {"type": "stock", "name": "CrowdStrike Holdings, Inc.", "sector": "Cybersecurity", "cap": 8.8e10, "pe": 95.0, "fpe": 76.0, "price": 360.0, "vol": 3.8e6},
    "HD": {"type": "stock", "name": "The Home Depot, Inc.", "sector": "Consumer Cyclical", "cap": 4.1e11, "pe": 27.5, "fpe": 25.2, "price": 412.0, "vol": 3.2e6},
    "PG": {"type": "stock", "name": "Procter & Gamble Co.", "sector": "Consumer Defensive", "cap": 4.0e11, "pe": 26.8, "fpe": 24.5, "price": 170.0, "vol": 6.0e6},
    "KO": {"type": "stock", "name": "The Coca-Cola Company", "sector": "Consumer Defensive", "cap": 2.7e11, "pe": 25.0, "fpe": 21.8, "price": 63.0, "vol": 14e6},
    "UBER": {"type": "stock", "name": "Uber Technologies, Inc.", "sector": "Technology", "cap": 1.5e11, "pe": 32.0, "fpe": 26.0, "price": 72.0, "vol": 22e6},
    "NOW": {"type": "stock", "name": "ServiceNow, Inc.", "sector": "Technology", "cap": 2.2e11, "pe": 78.0, "fpe": 62.0, "price": 1060.0, "vol": 1.2e6},
    "AMAT": {"type": "stock", "name": "Applied Materials, Inc.", "sector": "Semiconductors", "cap": 1.4e11, "pe": 20.5, "fpe": 18.2, "price": 176.0, "vol": 6.5e6},
    "LRCX": {"type": "stock", "name": "Lam Research Corporation", "sector": "Semiconductors", "cap": 1.0e11, "pe": 23.0, "fpe": 20.5, "price": 78.0, "vol": 11e6},
    "KLAC": {"type": "stock", "name": "KLA Corporation", "sector": "Semiconductors", "cap": 9.2e10, "pe": 27.0, "fpe": 22.8, "price": 685.0, "vol": 1.1e6},
    "BAC": {"type": "stock", "name": "Bank of America Corp.", "sector": "Financials", "cap": 3.5e11, "pe": 16.0, "fpe": 12.8, "price": 45.5, "vol": 36e6},
    "GS": {"type": "stock", "name": "The Goldman Sachs Group", "sector": "Financials", "cap": 1.9e11, "pe": 16.8, "fpe": 14.5, "price": 595.0, "vol": 2.2e6},
    "CAT": {"type": "stock", "name": "Caterpillar Inc.", "sector": "Industrials", "cap": 1.9e11, "pe": 18.5, "fpe": 17.8, "price": 395.0, "vol": 2.4e6},
    "GE": {"type": "stock", "name": "GE Aerospace", "sector": "Industrials", "cap": 1.9e11, "pe": 34.0, "fpe": 31.0, "price": 178.0, "vol": 5.5e6},
    "LMT": {"type": "stock", "name": "Lockheed Martin Corp.", "sector": "Defense", "cap": 1.2e11, "pe": 18.2, "fpe": 17.5, "price": 515.0, "vol": 1.3e6},
    "CVX": {"type": "stock", "name": "Chevron Corporation", "sector": "Energy", "cap": 2.8e11, "pe": 16.5, "fpe": 14.2, "price": 156.0, "vol": 7.5e6},
    "ABBV": {"type": "stock", "name": "AbbVie Inc.", "sector": "Healthcare", "cap": 3.1e11, "pe": 20.0, "fpe": 15.2, "price": 176.0, "vol": 5.8e6},
    "MRK": {"type": "stock", "name": "Merck & Co., Inc.", "sector": "Healthcare", "cap": 2.5e11, "pe": 15.0, "fpe": 11.2, "price": 100.0, "vol": 10e6},
    "SOXX": {"type": "etf", "name": "iShares Semiconductor ETF", "sector": "Semiconductors ETF", "aum": 1.5e10, "exp": 0.0035, "price": 225.0, "vol": 4.5e6},
    "VOO": {"type": "etf", "name": "Vanguard S&P 500 ETF", "sector": "Broad Market ETF", "aum": 5.5e11, "exp": 0.0003, "price": 546.0, "vol": 5.2e6},
    "QQQM": {"type": "etf", "name": "Invesco NASDAQ 100 ETF", "sector": "Nasdaq-100 ETF", "aum": 3.8e10, "exp": 0.0015, "price": 212.0, "vol": 2.8e6},
    "CSCO": {"type": "stock", "name": "Cisco Systems, Inc.", "sector": "Technology", "cap": 2.3e11, "pe": 24.0, "fpe": 15.5, "price": 58.0, "vol": 18e6},
    "FTNT": {"type": "stock", "name": "Fortinet, Inc.", "sector": "Cybersecurity", "cap": 7.4e10, "pe": 44.0, "fpe": 38.0, "price": 96.0, "vol": 5.2e6},
    "ANET": {"type": "stock", "name": "Arista Networks, Inc.", "sector": "Technology", "cap": 1.4e11, "pe": 48.0, "fpe": 40.0, "price": 112.0, "vol": 12e6},
    "BLK": {"type": "stock", "name": "BlackRock, Inc.", "sector": "Financials", "cap": 1.5e11, "pe": 24.5, "fpe": 21.0, "price": 1020.0, "vol": 0.6e6},
    "ISRG": {"type": "stock", "name": "Intuitive Surgical, Inc.", "sector": "Healthcare", "cap": 1.9e11, "pe": 82.0, "fpe": 68.0, "price": 535.0, "vol": 1.6e6},
    "ABNB": {"type": "stock", "name": "Airbnb, Inc.", "sector": "Consumer Cyclical", "cap": 8.6e10, "pe": 34.0, "fpe": 28.0, "price": 135.0, "vol": 4.2e6},
    "ETN": {"type": "stock", "name": "Eaton Corporation, PLC", "sector": "Industrials", "cap": 1.4e11, "pe": 37.0, "fpe": 30.0, "price": 355.0, "vol": 2.2e6},
    "DIS": {"type": "stock", "name": "The Walt Disney Company", "sector": "Communication Services", "cap": 2.0e11, "pe": 38.0, "fpe": 20.0, "price": 112.0, "vol": 9.5e6},
    "ICE": {"type": "stock", "name": "Intercontinental Exchange Inc.", "sector": "Financials", "cap": 9.0e10, "pe": 35.0, "fpe": 24.0, "price": 158.0, "vol": 2.8e6},
    "INTU": {"type": "stock", "name": "Intuit Inc.", "sector": "Technology", "cap": 1.8e11, "pe": 62.0, "fpe": 32.0, "price": 640.0, "vol": 1.5e6},
    "MCD": {"type": "stock", "name": "McDonald's Corporation", "sector": "Consumer Cyclical", "cap": 2.1e11, "pe": 25.5, "fpe": 23.0, "price": 292.0, "vol": 3.1e6},
    "REGN": {"type": "stock", "name": "Regeneron Pharmaceuticals, Inc.", "sector": "Healthcare", "cap": 8.2e10, "pe": 20.0, "fpe": 16.5, "price": 760.0, "vol": 0.9e6},
    "GNRC": {"type": "stock", "name": "Generac Holdings Inc.", "sector": "Industrials", "cap": 9.5e9, "pe": 32.0, "fpe": 20.0, "price": 160.0, "vol": 0.9e6},
    "DLTR": {"type": "stock", "name": "Dollar Tree, Inc.", "sector": "Consumer Defensive", "cap": 1.5e10, "pe": 16.0, "fpe": 13.0, "price": 72.0, "vol": 3.5e6},
    "LH": {"type": "stock", "name": "Labcorp Holdings Inc.", "sector": "Healthcare", "cap": 2.0e10, "pe": 26.0, "fpe": 15.0, "price": 235.0, "vol": 0.7e6},
    "APP": {"type": "stock", "name": "AppLovin Corporation", "sector": "Technology", "cap": 1.1e11, "pe": 90.0, "fpe": 55.0, "price": 325.0, "vol": 6.5e6},
    "CDW": {"type": "stock", "name": "CDW Corporation", "sector": "Technology", "cap": 2.4e10, "pe": 22.0, "fpe": 18.0, "price": 180.0, "vol": 1.1e6},
    "MRNA": {"type": "stock", "name": "Moderna, Inc.", "sector": "Healthcare", "cap": 1.6e10, "pe": 30.0, "fpe": 25.0, "price": 42.0, "vol": 9.0e6},
    "CBOE": {"type": "stock", "name": "Cboe Global Markets, Inc.", "sector": "Financials", "cap": 2.1e10, "pe": 27.0, "fpe": 22.0, "price": 200.0, "vol": 0.8e6},
    "SN": {"type": "stock", "name": "SharkNinja, Inc.", "sector": "Consumer Cyclical", "cap": 1.4e10, "pe": 32.0, "fpe": 21.0, "price": 100.0, "vol": 1.5e6},
    "MSI": {"type": "stock", "name": "Motorola Solutions, Inc.", "sector": "Technology", "cap": 7.8e10, "pe": 48.0, "fpe": 33.0, "price": 465.0, "vol": 0.7e6},
    "AMGN": {"type": "stock", "name": "Amgen Inc.", "sector": "Healthcare", "cap": 1.5e11, "pe": 35.0, "fpe": 14.0, "price": 280.0, "vol": 2.8e6},
    "TMO": {"type": "stock", "name": "Thermo Fisher Scientific Inc.", "sector": "Healthcare", "cap": 2.0e11, "pe": 32.0, "fpe": 23.0, "price": 530.0, "vol": 1.6e6},
    "A": {"type": "stock", "name": "Agilent Technologies, Inc.", "sector": "Healthcare", "cap": 3.9e10, "pe": 30.0, "fpe": 24.0, "price": 136.0, "vol": 1.7e6},
    "OKTA": {"type": "stock", "name": "Okta, Inc.", "sector": "Cybersecurity", "cap": 1.4e10, "pe": 55.0, "fpe": 28.0, "price": 82.0, "vol": 2.6e6},
    "DGX": {"type": "stock", "name": "Quest Diagnostics Incorporated", "sector": "Healthcare", "cap": 1.8e10, "pe": 21.0, "fpe": 16.5, "price": 160.0, "vol": 0.9e6},
    "IEF": {"type": "etf", "name": "iShares 7-10 Year Treasury Bond ETF", "sector": "Fixed Income ETF", "aum": 3.2e10, "exp": 0.0015, "price": 95.0, "vol": 8.0e6},
    "^GSPC": {"type": "etf", "name": "S&P 500 Index (标普500)", "sector": "US Index", "price": 6050.0, "vol": 3.5e9},
    "^IXIC": {"type": "etf", "name": "NASDAQ Composite (纳斯达克综合指数)", "sector": "US Index", "price": 19600.0, "vol": 5.2e9},
    "^SOX": {"type": "etf", "name": "PHLX Semiconductor Index (费城半导体指数)", "sector": "Semiconductor Index", "price": 5120.0, "vol": 4.0e8},
}

# Curated Nasdaq-100 + S&P 500 high-liquidity >= $5B leaders & core sector ETFs (~150 symbols)
NASDAQ100_SP500_STOCKS: list[str] = [
    # Mega-cap Tech & AI
    "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "TSLA", "AVGO", "ORCL", "CRM",
    "NFLX", "AMD", "ADBE", "CSCO", "ACN", "IBM", "INTU", "NOW", "TXN", "QCOM",
    "AMAT", "LRCX", "KLAC", "MU", "ADI", "MRVL", "SNPS", "CDNS", "PANW", "CRWD",
    "FTNT", "PLTR", "APP", "SNOW", "DDOG", "NET", "ANET", "DELL", "SMCI", "ARM",
    "TSM", "ASML", "SHOP", "UBER", "ABNB", "BKNG", "SPOT", "MELI", "PYPL", "COIN",
    # Healthcare & Pharma
    "LLY", "UNH", "JNJ", "ABBV", "MRK", "TMO", "ABT", "DHR", "AMGN", "ISRG",
    "PFE", "BMY", "GILD", "VRTX", "REGN", "SYK", "BSX", "ELV", "CI", "HCA",
    # Financials
    "JPM", "V", "MA", "BAC", "WFC", "GS", "MS", "BLK", "SPGI", "AXP",
    "C", "SCHW", "CB", "PGR", "MMC", "ICE", "CME", "KKR", "BX", "APO",
    # Consumer & Retail
    "WMT", "COST", "HD", "PG", "KO", "PEP", "MCD", "DIS", "NKE", "SBUX",
    "LOW", "TJX", "CMG", "TGT", "PM", "MO", "CL", "MDLZ", "MAR", "HLT",
    # Industrials, Defense & Energy
    "GE", "CAT", "RTX", "HON", "UNP", "DE", "LMT", "BA", "ETN", "PH",
    "XOM", "CVX", "COP", "SLB", "EOG", "OXY", "MPC", "PSX", "LIN", "FCX",
]

CORE_LIQUID_ETFS: list[str] = [
    "SPY", "QQQ", "IWM", "DIA", "VOO", "QQQM", "SMH", "SOXX",
    "XLK", "XLF", "XLE", "XLV", "XLI", "XLY", "XLP", "XLU",
    "GLD", "SLV", "TLT", "IEF",
]


def _symbol_seed(symbol: str) -> int:
    return int(hashlib.sha256(symbol.encode("utf-8")).hexdigest()[:8], 16)


def generate_synthetic_daily_ohlcv(
    symbol: str,
    bars: int = 1260,
    end_date: datetime | None = None,
) -> pd.DataFrame:
    """Generate realistic, deterministic US equity/ETF daily OHLCV with trend regimes & pullbacks."""
    rng = np.random.default_rng(_symbol_seed(symbol))
    meta = BUILTIN_METADATA.get(symbol, {})
    base_price = float(meta.get("price", 120.0))
    base_vol = float(meta.get("vol", 12_000_000))
    is_etf = meta.get("type") == "etf"

    end_dt = end_date or datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    dates = pd.bdate_range(end=end_dt, periods=bars)

    # Regime-switching drift + cyclical wave so historical pattern matching finds genuine recurring setups
    t = np.arange(bars, dtype=float)
    annual_drift = rng.uniform(0.08, 0.24) if not is_etf else rng.uniform(0.06, 0.14)
    daily_vol = rng.uniform(0.014, 0.026) if not is_etf else rng.uniform(0.008, 0.015)
    cycle = 0.0022 * np.sin(2 * np.pi * t / rng.uniform(45.0, 75.0))
    shocks = rng.normal(annual_drift / 252.0, daily_vol, size=bars) + cycle

    # Embed a recurring bullish pullback-and-rebound motif every ~110 bars + at the end
    motif = np.array(
        [0.008, 0.009, 0.006, 0.010, 0.007, 0.004, 0.006, 0.005, 0.002, -0.006,
         -0.009, -0.007, -0.005, -0.003, 0.001, 0.004, 0.007, 0.008, 0.006, 0.009]
    )
    post_rally = np.array([0.009, 0.007, 0.005, 0.008, 0.006, 0.004, 0.005, 0.003, 0.004, 0.003])
    if _symbol_seed(symbol) % 3 != 0:  # ~2/3 symbols exhibit strong recurring setups
        for anchor in range(120, bars - 45, 115):
            shocks[anchor : anchor + 20] = motif + rng.normal(0, 0.002, size=20)
            shocks[anchor + 20 : anchor + 30] = post_rally + rng.normal(0, 0.004, size=10)
        shocks[-20:] = motif + rng.normal(0, 0.0015, size=20)

    log_prices = np.cumsum(shocks)
    close = base_price * np.exp(log_prices - log_prices[-1])
    open_p = close * np.exp(rng.normal(0, daily_vol * 0.35, size=bars))
    spread = np.abs(rng.normal(daily_vol * 0.7, daily_vol * 0.3, size=bars))
    high = np.maximum(open_p, close) * (1.0 + spread)
    low = np.minimum(open_p, close) * (1.0 - spread)
    vol_mult = np.exp(rng.normal(0, 0.28, size=bars))
    volume = np.maximum(100_000, base_vol * vol_mult).astype(float)

    df = pd.DataFrame(
        {
            "open": open_p,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        },
        index=dates,
    )
    df.index.name = "date"
    return df


def generate_synthetic_intraday_ohlcv(
    symbol: str,
    daily_df: pd.DataFrame,
    timeframe: Literal["15m", "30m", "1H"] = "15m",
    bars: int = 120,
) -> pd.DataFrame:
    """Generate deterministic sub-hourly/hourly bars anchored to the latest daily close."""
    rng = np.random.default_rng(_symbol_seed(symbol) + 99)
    last_close = float(daily_df["close"].iloc[-1])
    daily_vol = float(daily_df["close"].pct_change().tail(20).std() or 0.015)
    freq_map = {"15m": "15min", "30m": "30min", "1H": "60min"}
    scale_map = {"15m": 0.20, "30m": 0.28, "1H": 0.40}
    bar_vol = daily_vol * scale_map[timeframe]

    end_dt = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    idx = pd.date_range(end=end_dt, periods=bars, freq=freq_map[timeframe])

    rets = rng.normal(0.0003, bar_vol, size=bars)
    # Create a clean pullback-and-rebound or breakout structure near the end
    rets[-6:] = np.array([-0.0035, -0.0025, -0.001, 0.0025, 0.0045, 0.0055])
    log_p = np.cumsum(rets)
    close = last_close * np.exp(log_p - log_p[-1])
    open_p = np.roll(close, 1)
    open_p[0] = close[0] * 0.999
    high = np.maximum(open_p, close) * (1.0 + np.abs(rng.normal(bar_vol * 0.4, bar_vol * 0.2, size=bars)))
    low = np.minimum(open_p, close) * (1.0 - np.abs(rng.normal(bar_vol * 0.4, bar_vol * 0.2, size=bars)))
    base_v = float(daily_df["volume"].tail(20).mean()) / (26.0 if timeframe == "15m" else 13.0 if timeframe == "30m" else 6.5)
    volume = np.maximum(1000.0, base_v * np.exp(rng.normal(0, 0.35, size=bars)))
    volume[-1] = base_v * 1.85  # Confirmation volume spike

    df = pd.DataFrame(
        {"open": open_p, "high": high, "low": low, "close": close, "volume": volume},
        index=idx,
    )
    df.index.name = "timestamp"
    return df


def evaluate_liquidity_filter(
    meta: AssetMetadata,
    filters: LiquidityFiltersConfig,
) -> LiquidityCheckResult:
    """Deterministic universe admission check: >= $5B market cap for stocks (ETF exempt) + high liquidity."""
    reasons: list[str] = []
    if meta.asset_type == "etf" and not filters.include_etfs:
        reasons.append("ETF 已在当前配置中被排除 (include_etfs=false)")

    if meta.asset_type == "stock":
        if meta.market_cap_usd is None or meta.market_cap_usd < filters.min_market_cap_usd:
            cap_b = (meta.market_cap_usd or 0.0) / 1e9
            req_b = filters.min_market_cap_usd / 1e9
            reasons.append(f"个股市值 ${cap_b:.2f}B < 门槛 ${req_b:.2f}B")

    if meta.avg_dollar_volume_20d < filters.min_avg_dollar_volume_usd:
        reasons.append(
            f"20日日均成交额 ${meta.avg_dollar_volume_20d / 1e6:.1f}M < 门槛 ${filters.min_avg_dollar_volume_usd / 1e6:.1f}M"
        )

    if meta.avg_daily_volume_20d < filters.min_avg_daily_volume:
        reasons.append(
            f"20日日均成交量 {meta.avg_daily_volume_20d / 1e6:.2f}M 股 < 门槛 {filters.min_avg_daily_volume / 1e6:.2f}M 股"
        )

    if meta.last_close < filters.min_price_usd:
        reasons.append(f"最新股价 ${meta.last_close:.2f} < 最低股价门槛 ${filters.min_price_usd:.2f}")

    return LiquidityCheckResult(
        symbol=meta.symbol,
        asset_type=meta.asset_type,
        passed=len(reasons) == 0,
        reasons=reasons,
        market_cap_usd=meta.market_cap_usd,
        avg_dollar_volume_20d=meta.avg_dollar_volume_20d,
        avg_daily_volume_20d=meta.avg_daily_volume_20d,
        last_close=meta.last_close,
    )


class MarketDataLoader:
    """Loads US stock/ETF daily & intraday data with Parquet caching and safe synthetic fallback."""

    def __init__(
        self,
        cache_dir: Path | None = None,
        mode: str | None = None,
    ) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir else DEFAULT_CACHE_DIR
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.mode = (mode or os.getenv("MARKET_DATA_MODE", "auto")).lower()
        self.last_source: str = "synthetic"
        self._metadata_cache: dict[str, tuple[float, AssetMetadata]] = {}
        self._bg_lock = threading.Lock()
        self._bg_refresh_inflight: set[str] = set()
        self._bg_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mkt-bg")

    def _schedule_bg_refresh(self, key: str, fn) -> None:
        with self._bg_lock:
            if key in self._bg_refresh_inflight:
                return
            self._bg_refresh_inflight.add(key)

        def _runner() -> None:
            try:
                fn()
            except Exception:
                pass
            finally:
                with self._bg_lock:
                    self._bg_refresh_inflight.discard(key)

        try:
            self._bg_executor.submit(_runner)
        except Exception:
            with self._bg_lock:
                self._bg_refresh_inflight.discard(key)

    def get_cached_metadata_fast(self, symbol: str) -> AssetMetadata | None:
        """Return cached metadata from memory or disk without network I/O."""
        cached = self._metadata_cache.get(symbol)
        if cached:
            return cached[1]
        meta_cache_file = self.cache_dir / f"{symbol}_meta.json"
        if meta_cache_file.exists():
            try:
                disk_meta = AssetMetadata.model_validate(
                    json.loads(meta_cache_file.read_text(encoding="utf-8"))
                )
                self._metadata_cache[symbol] = (time.monotonic(), disk_meta)
                return disk_meta
            except Exception:
                return None
        return None

    def get_active_universe(self, cfg: StrategyConfigModel) -> list[tuple[str, Literal["stock", "etf"]]]:
        items: list[tuple[str, Literal["stock", "etf"]]] = [(s, "stock") for s in cfg.universe.stocks]
        if cfg.liquidity_filters.include_etfs:
            existing = {s for s, _ in items}
            for e in cfg.universe.etfs:
                if e not in existing:
                    items.append((e, "etf"))
        return items

    def get_broad_us_universe(
        self,
        cfg: StrategyConfigModel,
        include_etfs: bool = True,
    ) -> list[tuple[str, Literal["stock", "etf"]]]:
        """Fast broad liquid >= $5B US stock & ETF universe (~60 leaders)."""
        items = self.get_active_universe(cfg)
        seen = {s for s, _ in items}
        for sym, info in BUILTIN_METADATA.items():
            if sym.startswith("^") or sym in seen:
                continue
            atype: Literal["stock", "etf"] = "etf" if info.get("type") == "etf" else "stock"
            if atype == "etf" and not include_etfs:
                continue
            items.append((sym, atype))
            seen.add(sym)
        return items

    def get_nasdaq100_sp500_universe(
        self,
        cfg: StrategyConfigModel,
        include_etfs: bool = True,
    ) -> list[tuple[str, Literal["stock", "etf"]]]:
        """Expanded Nasdaq-100 + S&P 500 core liquid large-cap universe (~150 symbols)."""
        items = self.get_active_universe(cfg)
        seen = {s for s, _ in items}
        for sym in NASDAQ100_SP500_STOCKS:
            if sym not in seen:
                items.append((sym, "stock"))
                seen.add(sym)
        if include_etfs:
            for sym in CORE_LIQUID_ETFS:
                if sym not in seen:
                    items.append((sym, "etf"))
                    seen.add(sym)
        return items

    @staticmethod
    def _safe_read_parquet(cache_file: Path) -> pd.DataFrame | None:
        try:
            return pd.read_parquet(cache_file)
        except Exception:
            try:
                cache_file.unlink(missing_ok=True)
            except Exception:
                pass
            return None

    @staticmethod
    def _atomic_write_parquet(df: pd.DataFrame, cache_file: Path) -> None:
        tmp_file = cache_file.with_name(f"{cache_file.name}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            df.to_parquet(tmp_file)
            os.replace(tmp_file, cache_file)
        except Exception:
            try:
                tmp_file.unlink(missing_ok=True)
            except Exception:
                pass

    @staticmethod
    def _fetch_yfinance_daily_since(symbol: str, start_date: str) -> pd.DataFrame | None:
        try:
            import yfinance as yf

            df = yf.download(symbol, start=start_date, interval="1d", progress=False, auto_adjust=True)
            if df is None or df.empty:
                return None
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = [c[0].lower() for c in df.columns]
            else:
                df.columns = [str(c).lower() for c in df.columns]
            df = df[["open", "high", "low", "close", "volume"]].dropna()
            return df
        except Exception:
            return None

    @staticmethod
    def _merge_incremental_daily(
        existing_df: pd.DataFrame,
        delta_df: pd.DataFrame,
        max_rel_diff: float = 0.005,
    ) -> pd.DataFrame | None:
        if existing_df is None or existing_df.empty or delta_df is None or delta_df.empty:
            return None
        ex = existing_df.copy()
        dl = delta_df.copy()
        if getattr(ex.index, "tz", None) is not None:
            ex.index = ex.index.tz_localize(None)
        if getattr(dl.index, "tz", None) is not None:
            dl.index = dl.index.tz_localize(None)

        common = ex.index.intersection(dl.index)
        if len(common) > 0:
            # Check settled overlapping bars (exclude the very last bar if >1 common bar to allow intraday updates)
            check_idx = common[:-1] if len(common) > 1 else common
            for ts in check_idx:
                old_c = float(ex.loc[ts, "close"])
                new_c = float(dl.loc[ts, "close"])
                if old_c > 0 and abs(new_c - old_c) / old_c >= max_rel_diff:
                    return None  # Split or dividend adjustment detected -> trigger full re-fetch

        merged = pd.concat([ex, dl])
        merged = merged[~merged.index.duplicated(keep="last")].sort_index()
        return merged

    def load_daily_ohlcv(
        self,
        symbol: str,
        years: int = 5,
        force_refresh: bool = False,
        allow_stale: bool = False,
    ) -> pd.DataFrame:
        cache_file = self.cache_dir / f"{symbol}_1d_{years}y.parquet"
        existing: pd.DataFrame | None = None
        if cache_file.exists():
            existing = self._safe_read_parquet(cache_file)
            if not force_refresh and existing is not None and len(existing) >= 1:
                mtime = datetime.fromtimestamp(cache_file.stat().st_mtime, tz=timezone.utc)
                if datetime.now(timezone.utc) - mtime < timedelta(hours=12):
                    return existing
                if allow_stale:
                    if self.mode in ("auto", "live"):
                        self._schedule_bg_refresh(
                            f"daily:{symbol}:{years}",
                            lambda: self.load_daily_ohlcv(
                                symbol, years=years, force_refresh=True, allow_stale=False
                            ),
                        )
                    return existing

        if self.mode in ("auto", "live"):
            # Fast incremental append only if local Parquet already covers the requested multi-year span
            min_full_bars = max(60, int(years * 252 * 0.7)) if years >= 5 else 60
            if existing is not None and len(existing) >= min_full_bars:
                last_dt = pd.Timestamp(existing.index[-1])
                if getattr(last_dt, "tzinfo", None) is not None:
                    last_dt = last_dt.tz_localize(None)
                if (pd.Timestamp.utcnow().tz_localize(None) - last_dt).days <= 45:
                    start_str = (last_dt - timedelta(days=7)).strftime("%Y-%m-%d")
                    delta = self._fetch_yfinance_daily_since(symbol, start_str)
                    if delta is not None and len(delta) >= 1:
                        merged = self._merge_incremental_daily(existing, delta)
                        if merged is not None:
                            self.last_source = "yfinance"
                            self._atomic_write_parquet(merged, cache_file)
                            return merged

            df = self._fetch_yfinance_daily(symbol, years=years)
            if df is not None and len(df) >= 1:
                self.last_source = "yfinance"
                self._atomic_write_parquet(df, cache_file)
                return df
            if existing is not None and len(existing) >= 200:
                return existing

        self.last_source = "synthetic"
        df = generate_synthetic_daily_ohlcv(symbol, bars=min(years, 20) * 252)
        self._atomic_write_parquet(df, cache_file)
        return df

    def load_intraday_ohlcv(
        self,
        symbol: str,
        timeframe: Literal["15m", "30m", "1H"] = "15m",
        daily_df: pd.DataFrame | None = None,
        extended_history: bool = False,
    ) -> pd.DataFrame:
        if self.mode in ("auto", "live"):
            df = self._fetch_yfinance_intraday(symbol, timeframe=timeframe, extended=extended_history)
            if df is not None and len(df) >= 1:
                self.last_source = "yfinance"
                return df

        if daily_df is None:
            daily_df = self.load_daily_ohlcv(symbol)
        bars = 600 if extended_history else 120
        return generate_synthetic_intraday_ohlcv(symbol, daily_df=daily_df, timeframe=timeframe, bars=bars)

    def load_candles_for_interval(
        self,
        symbol: str,
        interval: Literal["15m", "30m", "1H", "1D", "1W", "1M"] = "1D",
        force_refresh: bool = False,
        allow_stale: bool = False,
    ) -> pd.DataFrame:
        """Load deep OHLCV history for any chart timeframe (15m, 30m, 1H, 1D, 1W, 1M)."""
        if interval in ("15m", "30m", "1H"):
            return self.load_intraday_ohlcv(symbol, timeframe=interval, extended_history=True)

        years = 10 if interval == "1D" else 20
        daily = self.load_daily_ohlcv(
            symbol, years=years, force_refresh=force_refresh, allow_stale=allow_stale
        )
        if interval == "1D":
            return daily

        rule = "W-FRI" if interval == "1W" else "ME"
        resampled = (
            daily.resample(rule)
            .agg(
                {
                    "open": "first",
                    "high": "max",
                    "low": "min",
                    "close": "last",
                    "volume": "sum",
                }
            )
            .dropna()
        )
        return resampled

    def search_tickers(self, query: str, limit: int = 12) -> list[dict]:
        """Autocomplete ticker symbol & full company name (instant local dict + optional Yahoo Finance search)."""
        q = query.strip().upper()
        results: list[dict] = []
        seen: set[str] = set()

        for sym, info in BUILTIN_METADATA.items():
            if sym.startswith("^"):
                continue
            name = str(info.get("name", sym))
            if not q or q in sym.upper() or q in name.upper():
                results.append(
                    {
                        "symbol": sym,
                        "name": name,
                        "asset_type": info.get("type", "stock"),
                        "sector": info.get("sector", ""),
                    }
                )
                seen.add(sym)

        # Sort exact prefix matches first
        results.sort(key=lambda r: (0 if r["symbol"].startswith(q) else 1, r["symbol"]))

        if q and len(q) >= 2 and self.mode in ("auto", "live") and len(results) < limit:
            try:
                import httpx

                resp = httpx.get(
                    "https://query2.finance.yahoo.com/v1/finance/search",
                    params={"q": query.strip(), "quotesCount": limit, "newsCount": 0},
                    headers={"User-Agent": "Mozilla/5.0"},
                    timeout=2.5,
                )
                if resp.status_code == 200:
                    for item in resp.json().get("quotes", []):
                        sym = str(item.get("symbol", "")).upper()
                        qtype = str(item.get("quoteType", "")).upper()
                        if not sym or sym in seen or qtype not in ("EQUITY", "ETF"):
                            continue
                        if "." in sym or "^" in sym:
                            continue  # keep clean US tickers
                        seen.add(sym)
                        results.append(
                            {
                                "symbol": sym,
                                "name": str(item.get("longname") or item.get("shortname") or sym),
                                "asset_type": "etf" if qtype == "ETF" else "stock",
                                "sector": str(item.get("sectorDisp") or item.get("exchDisp") or ""),
                            }
                        )
            except Exception:
                pass

        return results[:limit]

    def load_metadata(
        self,
        symbol: str,
        asset_type: Literal["stock", "etf"],
        daily_df: pd.DataFrame,
        allow_stale: bool = False,
    ) -> AssetMetadata:
        recent = daily_df.tail(20)
        avg_vol = float(recent["volume"].mean()) if len(recent) else 0.0
        avg_dollar_vol = float((recent["close"] * recent["volume"]).mean()) if len(recent) else 0.0
        last_close = float(daily_df["close"].iloc[-1]) if len(daily_df) else 0.0
        latest_vol = float(daily_df["volume"].iloc[-1]) if len(daily_df) else 0.0
        latest_dollar_vol = latest_vol * last_close
        w52_df = daily_df.tail(252)
        w52_high = float(w52_df["high"].max()) if len(w52_df) else None
        w52_low = float(w52_df["low"].min()) if len(w52_df) else None

        if self.mode in ("auto", "live"):
            cached = self._metadata_cache.get(symbol)
            now_ts = time.monotonic()
            if cached and (now_ts - cached[0]) < 600.0:
                meta_cached = cached[1]
                return meta_cached.model_copy(
                    update={
                        "avg_daily_volume_20d": avg_vol,
                        "avg_dollar_volume_20d": avg_dollar_vol,
                        "last_close": last_close,
                        "latest_volume": meta_cached.latest_volume or latest_vol,
                        "latest_dollar_volume": meta_cached.latest_dollar_volume or latest_dollar_vol,
                    }
                )
            meta_cache_file = self.cache_dir / f"{symbol}_meta.json"
            if meta_cache_file.exists():
                mtime = datetime.fromtimestamp(meta_cache_file.stat().st_mtime, tz=timezone.utc)
                is_fresh = datetime.now(timezone.utc) - mtime < timedelta(hours=24)
                if is_fresh or allow_stale:
                    try:
                        disk_meta = AssetMetadata.model_validate(
                            json.loads(meta_cache_file.read_text(encoding="utf-8"))
                        )
                        self._metadata_cache[symbol] = (now_ts, disk_meta)
                        if not is_fresh and allow_stale:
                            def _bg_meta() -> None:
                                fresh = self._fetch_yfinance_metadata(
                                    symbol,
                                    asset_type,
                                    avg_vol,
                                    avg_dollar_vol,
                                    last_close,
                                    latest_vol=latest_vol,
                                    latest_dollar_vol=latest_dollar_vol,
                                    w52_high=w52_high,
                                    w52_low=w52_low,
                                )
                                if fresh is not None:
                                    self._metadata_cache[symbol] = (time.monotonic(), fresh)
                                    try:
                                        meta_cache_file.write_text(
                                            json.dumps(fresh.model_dump(), ensure_ascii=False),
                                            encoding="utf-8",
                                        )
                                    except Exception:
                                        pass

                            self._schedule_bg_refresh(f"meta:{symbol}", _bg_meta)
                        return disk_meta.model_copy(
                            update={
                                "avg_daily_volume_20d": avg_vol,
                                "avg_dollar_volume_20d": avg_dollar_vol,
                                "last_close": last_close,
                                "latest_volume": disk_meta.latest_volume or latest_vol,
                                "latest_dollar_volume": disk_meta.latest_dollar_volume or latest_dollar_vol,
                            }
                        )
                    except Exception:
                        pass
            live_meta = self._fetch_yfinance_metadata(
                symbol,
                asset_type,
                avg_vol,
                avg_dollar_vol,
                last_close,
                latest_vol=latest_vol,
                latest_dollar_vol=latest_dollar_vol,
                w52_high=w52_high,
                w52_low=w52_low,
            )
            if live_meta is not None:
                self._metadata_cache[symbol] = (now_ts, live_meta)
                try:
                    meta_cache_file.write_text(
                        json.dumps(live_meta.model_dump(), ensure_ascii=False), encoding="utf-8"
                    )
                except Exception:
                    pass
                return live_meta

        ref = BUILTIN_METADATA.get(symbol, {})
        seed = _symbol_seed(symbol)
        days_to_earnings = None if asset_type == "etf" else int((seed % 40) + 5)
        next_earn = (
            (datetime.now(timezone.utc) + timedelta(days=days_to_earnings)).strftime("%Y-%m-%d")
            if days_to_earnings is not None
            else None
        )
        return AssetMetadata(
            symbol=symbol,
            asset_type=asset_type,
            name=ref.get("name", f"{symbol} {'ETF' if asset_type == 'etf' else 'Corp.'}"),
            sector=ref.get("sector", "Broad Market ETF" if asset_type == "etf" else "Technology"),
            market_cap_usd=None if asset_type == "etf" else float(ref.get("cap", 85_000_000_000)),
            aum_usd=float(ref.get("aum", 45_000_000_000)) if asset_type == "etf" else None,
            expense_ratio=float(ref.get("exp", 0.0015)) if asset_type == "etf" else None,
            pe_ratio=None if asset_type == "etf" else float(ref.get("pe", 24.5)),
            forward_pe=None if asset_type == "etf" else float(ref.get("fpe", 21.0)),
            pb_ratio=None if asset_type == "etf" else float(ref.get("pb", 6.5)),
            ps_ratio=None if asset_type == "etf" else float(ref.get("ps", 5.2)),
            dividend_yield=float(ref["div_y"]) if ref.get("div_y") is not None else None,
            revenue_growth=None if asset_type == "etf" else float(ref.get("rev_g", 0.14)),
            roe=None if asset_type == "etf" else float(ref.get("roe", 0.24)),
            next_earnings_date=next_earn,
            days_to_earnings=days_to_earnings,
            avg_daily_volume_20d=avg_vol,
            avg_dollar_volume_20d=avg_dollar_vol,
            last_close=last_close,
            week52_high=w52_high,
            week52_low=w52_low,
            turnover_rate=None,
            latest_volume=latest_vol,
            latest_dollar_volume=latest_dollar_vol,
        )

    def load_news_events(self, symbol: str, asset_type: Literal["stock", "etf"]) -> list[NewsEvent]:
        if self.mode in ("auto", "live"):
            news_cache_file = self.cache_dir / f"{symbol}_news.json"
            if news_cache_file.exists():
                mtime = datetime.fromtimestamp(news_cache_file.stat().st_mtime, tz=timezone.utc)
                if datetime.now(timezone.utc) - mtime < timedelta(hours=4):
                    try:
                        raw_list = json.loads(news_cache_file.read_text(encoding="utf-8"))
                        if raw_list:
                            return [NewsEvent.model_validate(x) for x in raw_list]
                    except Exception:
                        pass
            yf_news = self._fetch_yfinance_news(symbol)
            bundle_items: list[NewsEvent] = []
            try:
                from app.core.intel_feed import build_local_filtered_event_bundle

                raw_bundle = build_local_filtered_event_bundle(symbol, mode=self.mode)
                bundle_items = [NewsEvent.model_validate(x) for x in raw_bundle]
            except Exception:
                bundle_items = []

            merged: list[NewsEvent] = []
            seen_t: set[str] = set()
            for item in [*bundle_items, *yf_news]:
                t_key = item.title.strip().lower()[:60]
                if t_key and t_key not in seen_t:
                    seen_t.add(t_key)
                    merged.append(item)
                if len(merged) >= 10:
                    break

            if merged:
                try:
                    news_cache_file.write_text(
                        json.dumps([n.model_dump() for n in merged], ensure_ascii=False),
                        encoding="utf-8",
                    )
                except Exception:
                    pass
                return merged

        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if asset_type == "etf":
            return [
                NewsEvent(
                    title=f"{symbol} records steady institutional ETF inflows amid sector rotation",
                    publisher="MarketWire (Simulated)",
                    published_at=now_str,
                    summary="Fund flow trackers highlight resilient liquidity and tight bid-ask spreads.",
                    sentiment_hint="positive",
                )
            ]
        return [
            NewsEvent(
                title=f"{symbol} maintains constructive analyst revisions ahead of next quarterly update",
                publisher="MarketWire (Simulated)",
                published_at=now_str,
                summary="Institutional desks note improving operating margin trends and healthy cash flow.",
                sentiment_hint="positive",
            )
        ]

    @staticmethod
    def _fetch_yfinance_daily(symbol: str, years: int = 5) -> pd.DataFrame | None:
        try:
            import yfinance as yf

            df = yf.download(symbol, period=f"{years}y", interval="1d", progress=False, auto_adjust=True)
            if df is None or df.empty:
                return None
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = [c[0].lower() for c in df.columns]
            else:
                df.columns = [str(c).lower() for c in df.columns]
            df = df[["open", "high", "low", "close", "volume"]].dropna()
            return df
        except Exception:
            return None

    @staticmethod
    def _fetch_yfinance_intraday(
        symbol: str,
        timeframe: Literal["15m", "30m", "1H"] = "15m",
        extended: bool = False,
    ) -> pd.DataFrame | None:
        try:
            import yfinance as yf

            iv = {"15m": "15m", "30m": "30m", "1H": "60m"}[timeframe]
            if extended:
                period = "60d" if timeframe in ("15m", "30m") else "730d"
            else:
                period = "15d" if timeframe in ("15m", "30m") else "30d"
            df = yf.download(symbol, period=period, interval=iv, progress=False, auto_adjust=True)
            if df is None or df.empty:
                return None
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = [c[0].lower() for c in df.columns]
            else:
                df.columns = [str(c).lower() for c in df.columns]
            return df[["open", "high", "low", "close", "volume"]].dropna()
        except Exception:
            return None

    @staticmethod
    def _fetch_yfinance_metadata(
        symbol: str,
        asset_type: Literal["stock", "etf"],
        avg_vol: float,
        avg_dollar_vol: float,
        last_close: float,
        latest_vol: float = 0.0,
        latest_dollar_vol: float = 0.0,
        w52_high: float | None = None,
        w52_low: float | None = None,
    ) -> AssetMetadata | None:
        try:
            import yfinance as yf

            info = yf.Ticker(symbol).info or {}
            if not info:
                return None
            detected_type: Literal["stock", "etf"] = (
                "etf" if str(info.get("quoteType", "")).upper() == "ETF" else asset_type
            )
            raw_dy = info.get("dividendYield")
            if raw_dy is not None:
                dividend_yield: float | None = float(raw_dy) / 100.0
            elif info.get("yield") is not None:
                dividend_yield = float(info["yield"])
            elif info.get("trailingAnnualDividendYield") is not None:
                dividend_yield = float(info["trailingAnnualDividendYield"])
            else:
                dividend_yield = None
            shares_out = info.get("sharesOutstanding")
            vol_val = info.get("regularMarketVolume") or info.get("volume") or latest_vol
            vol_float = float(vol_val) if vol_val is not None else latest_vol
            dollar_vol_val = vol_float * last_close if last_close > 0 else latest_dollar_vol
            turnover_rate = (
                (vol_float / float(shares_out))
                if (detected_type != "etf" and shares_out and float(shares_out) > 0 and vol_float > 0)
                else None
            )
            mcap_raw = None if detected_type == "etf" else info.get("marketCap")
            fcf_val = info.get("freeCashflow") if detected_type == "stock" else None
            fcf_yield = (
                round(float(fcf_val) / float(mcap_raw), 4)
                if (fcf_val is not None and mcap_raw is not None and float(mcap_raw) > 0)
                else None
            )
            return AssetMetadata(
                symbol=symbol,
                asset_type=detected_type,
                name=info.get("shortName", symbol),
                sector=info.get("sector") or info.get("category") or "",
                market_cap_usd=mcap_raw,
                aum_usd=info.get("totalAssets") if detected_type == "etf" else None,
                expense_ratio=info.get("annualReportExpenseRatio") if detected_type == "etf" else None,
                pe_ratio=info.get("trailingPE"),
                forward_pe=None if detected_type == "etf" else info.get("forwardPE"),
                pb_ratio=None if detected_type == "etf" else info.get("priceToBook"),
                ps_ratio=None if detected_type == "etf" else info.get("priceToSalesTrailing12Months"),
                dividend_yield=dividend_yield,
                revenue_growth=None if detected_type == "etf" else info.get("revenueGrowth"),
                roe=None if detected_type == "etf" else info.get("returnOnEquity"),
                gross_margins=None if detected_type == "etf" else info.get("grossMargins"),
                operating_margins=None if detected_type == "etf" else info.get("operatingMargins"),
                profit_margins=None if detected_type == "etf" else info.get("profitMargins"),
                earnings_growth=None if detected_type == "etf" else info.get("earningsGrowth"),
                free_cashflow=None if detected_type == "etf" else fcf_val,
                fcf_yield=fcf_yield,
                debt_to_equity=None if detected_type == "etf" else info.get("debtToEquity"),
                current_ratio=None if detected_type == "etf" else info.get("currentRatio"),
                target_mean_price=None if detected_type == "etf" else info.get("targetMeanPrice"),
                recommendation_mean=None if detected_type == "etf" else info.get("recommendationMean"),
                avg_daily_volume_20d=avg_vol,
                avg_dollar_volume_20d=avg_dollar_vol,
                last_close=last_close,
                week52_high=info.get("fiftyTwoWeekHigh") or w52_high,
                week52_low=info.get("fiftyTwoWeekLow") or w52_low,
                turnover_rate=turnover_rate,
                latest_volume=vol_float,
                latest_dollar_volume=dollar_vol_val,
            )
        except Exception:
            return None

    @staticmethod
    def _fetch_yfinance_news(symbol: str) -> list[NewsEvent]:
        try:
            import yfinance as yf

            raw = yf.Ticker(symbol).news or []
            events: list[NewsEvent] = []
            for item in raw[:6]:
                content = item.get("content", item)
                title = content.get("title") or item.get("title") or ""
                if not title:
                    continue
                low_t = title.lower()
                hint: Literal["positive", "neutral", "negative"] = "neutral"
                if any(k in low_t for k in ("beat", "surge", "upgrade", "growth", "record", "rally")):
                    hint = "positive"
                elif any(k in low_t for k in ("miss", "downgrade", "lawsuit", "probe", "cut", "plunge")):
                    hint = "negative"
                events.append(
                    NewsEvent(
                        title=title,
                        publisher=str(content.get("provider", {}).get("displayName", item.get("publisher", ""))),
                        published_at=str(content.get("pubDate", "")),
                        url=str(content.get("canonicalUrl", {}).get("url", item.get("link", ""))),
                        summary=str(content.get("summary", ""))[:240],
                        sentiment_hint=hint,
                    )
                )
            return events
        except Exception:
            return []
