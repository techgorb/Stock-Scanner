"""Pass 1 price layer: bulk daily OHLCV via yfinance with an incremental parquet cache."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from .config import CACHE_DIR, HISTORY_PERIOD

log = logging.getLogger(__name__)
PRICE_FILE = CACHE_DIR / "prices.parquet"
FIELDS = ["Open", "High", "Low", "Close", "Volume"]


def _download(symbols: list[str], period: str | None = None, start: str | None = None,
              chunk: int = 150, pause: float = 1.0, auto_adjust: bool = True) -> pd.DataFrame:
    """Return long frame: date, symbol, Open..Volume (plus "Adj Close" when auto_adjust=False)."""
    import yfinance as yf

    frames = []
    for i in range(0, len(symbols), chunk):
        batch = symbols[i:i + chunk]
        for attempt in range(3):
            try:
                df = yf.download(batch, period=period, start=start, group_by="ticker", auto_adjust=auto_adjust,
                                 threads=True, progress=False, timeout=30)
                break
            except Exception as e:  # network / rate limit
                log.warning("yfinance batch %d failed (%s), retry %d", i, e, attempt + 1)
                time.sleep(10 * (attempt + 1))
                df = pd.DataFrame()
        if df is None or df.empty:
            continue
        if not isinstance(df.columns, pd.MultiIndex):
            df.columns = pd.MultiIndex.from_product([[batch[0]], df.columns])
        long = df.stack(level=0, future_stack=True).reset_index()
        long.columns = ["date", "symbol"] + list(long.columns[2:])
        long = long.dropna(subset=["Close"])
        frames.append(long[["date", "symbol"] + [c for c in FIELDS + ["Adj Close"] if c in long.columns]])
        if (i // chunk) % 10 == 9:
            log.info("  downloaded %d / %d symbols", min(i + chunk, len(symbols)), len(symbols))
        time.sleep(pause)
    if not frames:
        return pd.DataFrame(columns=["date", "symbol"] + FIELDS)
    out = pd.concat(frames, ignore_index=True)
    out["date"] = pd.to_datetime(out["date"]).dt.tz_localize(None).dt.normalize()
    return out


MISSING_FILE = CACHE_DIR / "no_data_symbols.json"


def _load_missing() -> dict:
    import json
    try:
        d = json.loads(MISSING_FILE.read_text())
    except Exception:
        return {}
    return {k: v for k, v in d.items() if time.time() - v < 7 * 86400}   # retry after a week


def _save_missing(d: dict) -> None:
    import json
    MISSING_FILE.write_text(json.dumps(d))


def load_prices(symbols: list[str], refresh_days: int = 7) -> pd.DataFrame:
    """Load cached history; fetch full history for new symbols and recent days for known ones."""
    cache = pd.read_parquet(PRICE_FILE) if PRICE_FILE.exists() else pd.DataFrame(columns=["date", "symbol"] + FIELDS)
    known = set(cache.symbol.unique()) if not cache.empty else set()
    missing = _load_missing()
    new = [s for s in symbols if s not in known and s not in missing]
    old = [s for s in symbols if s in known]
    parts = [cache[cache.symbol.isin(symbols)]] if not cache.empty else []
    if new:
        log.info("Downloading full history for %d new symbols", len(new))
        got = _download(new, period=HISTORY_PERIOD)
        parts.append(got)
        now = time.time()
        for s_ in set(new) - set(got.symbol.unique()):
            missing[s_] = now
        _save_missing(missing)
    if old:
        start = (datetime.utcnow() - timedelta(days=refresh_days)).strftime("%Y-%m-%d")
        log.info("Refreshing last %d days for %d cached symbols", refresh_days, len(old))
        parts.append(_download(old, start=start, chunk=250))
    df = pd.concat([p for p in parts if not p.empty], ignore_index=True) if parts else cache
    df = df.drop_duplicates(["symbol", "date"], keep="last")
    cutoff = pd.Timestamp.utcnow().tz_localize(None) - pd.Timedelta(days=760)
    df = df[df.date >= cutoff]
    # persist union with symbols not requested this run (keeps cache useful for test runs)
    if not cache.empty:
        keep = cache[~cache.symbol.isin(symbols)]
        allp = pd.concat([keep, df], ignore_index=True)
    else:
        allp = df
    for c in FIELDS:
        allp[c] = pd.to_numeric(allp[c], errors="coerce").astype("float32")
    allp.sort_values(["symbol", "date"]).to_parquet(PRICE_FILE, index=False)
    return df.sort_values(["symbol", "date"]).reset_index(drop=True)


def market_is_open_now() -> bool:
    """True while the North American session for 'today' is not finished yet (ET)."""
    from zoneinfo import ZoneInfo
    now = datetime.now(ZoneInfo("America/New_York"))
    return now.weekday() < 5 and (now.hour, now.minute) < (16, 20)


def to_panel(long: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Wide panels: field -> DataFrame(index=date, columns=symbol).

    Drops today's partial bar while the market is open, and fills single-symbol gaps so that
    rolling windows do not turn into NaN (volume=0, O/H/L = last close)."""
    panel = {}
    for f in FIELDS + (["Adj Close"] if "Adj Close" in long.columns else []):
        panel[f] = long.pivot(index="date", columns="symbol", values=f).sort_index().astype("float64")
    counts = panel["Close"].notna().sum(axis=1)
    good = counts >= max(1, 0.2 * counts.max())
    panel = {k: v.loc[good] for k, v in panel.items()}
    from zoneinfo import ZoneInfo
    today = pd.Timestamp(datetime.now(ZoneInfo("America/New_York")).date())
    if len(panel["Close"]) and panel["Close"].index[-1] >= today and market_is_open_now():
        panel = {k: v.iloc[:-1] for k, v in panel.items()}
    c = panel["Close"]
    started = c.notna().cummax()
    c = c.ffill(limit=5).where(started)
    panel["Close"] = c
    for f in ("Open", "High", "Low"):
        panel[f] = panel[f].fillna(c)
    panel["Volume"] = panel["Volume"].fillna(0).where(started)
    if "Adj Close" in panel:
        panel["Adj Close"] = panel["Adj Close"].ffill(limit=5).where(started)
    return panel


def fetch_series(symbols: list[str], period: str = "2y") -> pd.DataFrame:
    """Close prices for a handful of macro symbols (index/futures/FX)."""
    long = _download(symbols, period=period, chunk=50, pause=0.5)
    if long.empty:
        return pd.DataFrame()
    return long.pivot(index="date", columns="symbol", values="Close").sort_index().ffill()


def last_valid(series: pd.Series) -> float:
    s = series.dropna()
    return float(s.iloc[-1]) if len(s) else np.nan
