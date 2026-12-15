"""Central settings. API keys are read from environment variables only (GitHub Secrets)."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"            # committed: results, history, learned weights
CACHE_DIR = Path(os.environ.get("SCANNER_CACHE_DIR", ROOT / ".cache"))  # not committed (Actions cache)
DOCS_DIR = ROOT / "docs"            # static dashboard
for _d in (DATA_DIR, CACHE_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def env(name: str) -> str | None:
    v = os.environ.get(name, "").strip()
    return v or None


FINNHUB_KEY = env("FINNHUB_API_KEY")
FMP_KEY = env("FMP_API_KEY")
ALPHAVANTAGE_KEY = env("ALPHAVANTAGE_API_KEY")
FRED_KEY = env("FRED_API_KEY")
# SEC requires a descriptive User-Agent with contact info. Never hardcode a personal email.
SEC_USER_AGENT = env("SEC_USER_AGENT")

# Optional limit for quick test runs (e.g. MAX_TICKERS=300)
MAX_TICKERS = int(os.environ.get("MAX_TICKERS", "0") or 0)

# ---- Universe / liquidity filters --------------------------------------------------------
PENNY_PRICE = 5.0            # below this (USD/CAD) a stock is "speculative"
MIN_PRICE_PENNY = 0.10
MIN_DOLLAR_VOL = 3_000_000   # 20d average dollar volume for normal picks
MIN_DOLLAR_VOL_CA = 1_000_000  # Canadian market is smaller
MIN_DOLLAR_VOL_PENNY = 750_000
MIN_DOLLAR_VOL_PENNY_CA = 300_000   # TSX Venture is a much smaller market
MIN_DOLLAR_VOL_ETF = 2_000_000
MIN_HISTORY_DAYS = 130

PASS2_CANDIDATES = 350       # names that get fundamentals/news/insider lookups
TOP_N = 15                   # picks per tab
MAX_PER_SECTOR = 3
MAX_PAIR_CORR = 0.85

HISTORY_PERIOD = "2y"        # price history window kept in cache

HORIZONS = {
    "short": {"label": "Short term (< 1 month)", "days": 20},
    "medium": {"label": "Medium term (1-6 months)", "days": 90},
    "long": {"label": "Long term (> 6 months)", "days": 250},
}

DISCLAIMER = (
    "For education and research only. This is NOT financial advice. Targets, stops and "
    "confidence scores are probabilistic estimates from historical data and can be wrong. "
    "Do your own research and never risk money you cannot afford to lose."
)
