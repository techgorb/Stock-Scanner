"""Pass 1 price layer: bulk daily OHLCV via yfinance with an incremental parquet cache."""
from __future__ import annotations

import logging
import time
import zlib
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from .config import CACHE_DIR, HISTORY_PERIOD

log = logging.getLogger(__name__)
PRICE_FILE = CACHE_DIR / "prices_v2.parquet"          # v2: rebuilt once, because v1 was never re-scaled after splits
OLD_PRICE_FILE = CACHE_DIR / "prices.parquet"
FIELDS = ["Open", "High", "Low", "Close", "Volume"]


NO_CLOSE: dict[str, tuple[pd.Timestamp, float]] = {}          # symbol -> (day, volume) that Yahoo lists without prices


def _note_missing_close(long: pd.DataFrame) -> None:
    gap = long[long["Close"].isna() & (pd.to_numeric(long["Volume"], errors="coerce") > 0)]
    for r in gap.sort_values("date").itertuples():
        day = pd.Timestamp(r.date).tz_localize(None).normalize()
        if day >= pd.Timestamp.utcnow().tz_localize(None) - pd.Timedelta(days=5):
            NO_CLOSE[r.symbol] = (day, float(r.Volume))


def complete_last_day(long: pd.DataFrame, chunk: int = 150) -> pd.DataFrame:
    """For some hours after 8 pm (New York) Yahoo lists the finished day of US stocks with its volume but without prices. A scan or check
    started at night would then quietly work with the day before, so that day is rebuilt from its half-hour prices."""
    import yfinance as yf
    if long.empty or not NO_CLOSE:
        return long
    last = long.groupby("symbol").date.max()
    todo = [s for s in last.index if s in NO_CLOSE and NO_CLOSE[s][0] > last[s]]
    if not todo:
        return long
    day = max(NO_CLOSE[s][0] for s in todo)
    todo = [s for s in todo if NO_CLOSE[s][0] == day] + [s for s in last.index if s.startswith("^") and last[s] < day]      # indices have no volume
    rows = []
    for i in range(0, len(todo), chunk):
        batch = todo[i:i + chunk]
        try:
            d = yf.download(batch, start=f"{day:%Y-%m-%d}", end=f"{day + pd.Timedelta(days=1):%Y-%m-%d}", interval="30m", prepost=False,
                            group_by="ticker", auto_adjust=False, threads=True, progress=False, timeout=30)
        except Exception as e:  # network / rate limit
            log.warning("half-hour prices failed: %s", e)
            continue
        if d is None or d.empty:
            continue
        if not isinstance(d.columns, pd.MultiIndex):
            d.columns = pd.MultiIndex.from_product([[batch[0]], d.columns])
        x = d.stack(level=0, future_stack=True).reset_index()
        x.columns = ["t", "symbol"] + list(x.columns[2:])
        g = x.dropna(subset=["Close"]).sort_values("t").groupby("symbol")
        rows.append(pd.DataFrame({"Open": g["Open"].first(), "High": g["High"].max(), "Low": g["Low"].min(), "Close": g["Close"].last()}))
        time.sleep(0.3)
    add = pd.concat(rows).reset_index() if rows else pd.DataFrame()
    log.info("Yahoo has no closing prices for %s yet: %d of %d stocks rebuilt from half-hour prices", day.date(), len(add), len(todo))
    if add.empty:
        return long
    add["date"] = day
    add["Volume"] = [NO_CLOSE[s][1] if s in NO_CLOSE else 0.0 for s in add["symbol"]]
    add["Adj Close"], add["Stock Splits"] = add["Close"], 0.0
    return pd.concat([long, add[list(long.columns)]], ignore_index=True)


def _download(symbols: list[str], period: str | None = None, start: str | None = None,
              chunk: int = 150, pause: float = 1.0, auto_adjust: bool = True, complete: bool = True) -> pd.DataFrame:
    """Return long frame: date, symbol, Open..Volume (plus "Adj Close" and "Stock Splits" when auto_adjust=False)."""
    import yfinance as yf

    frames = []
    for i in range(0, len(symbols), chunk):
        batch = symbols[i:i + chunk]
        for attempt in range(3):
            try:
                df = yf.download(batch, period=period, start=start, group_by="ticker", auto_adjust=auto_adjust, actions=not auto_adjust,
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
        _note_missing_close(long)
        long = long.dropna(subset=["Close"])
        frames.append(long[["date", "symbol"] + [c for c in FIELDS + ["Adj Close", "Stock Splits"] if c in long.columns]])
        if (i // chunk) % 10 == 9:
            log.info("  downloaded %d / %d symbols", min(i + chunk, len(symbols)), len(symbols))
        time.sleep(pause)
    if not frames:
        return pd.DataFrame(columns=["date", "symbol"] + FIELDS)
    out = pd.concat(frames, ignore_index=True)
    out["date"] = pd.to_datetime(out["date"]).dt.tz_localize(None).dt.normalize()
    return complete_last_day(out) if complete else out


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


def rescale_history(cache: pd.DataFrame, fresh: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    """Yahoo re-scales a stock's whole past after every split, dividend or special payout; the saved history must follow,
    or a 1-for-10 reverse split looks like a +900% jump (and a big payout like a crash).

    Compares the saved and the fresh close on the oldest day both have. Small changes (dividends) are applied to the
    saved prices; for big ones (splits) the symbol is returned so that its full history is downloaded again."""
    if cache.empty or fresh.empty:
        return cache, []
    m = cache[["symbol", "date", "Close"]].merge(fresh[["symbol", "date", "Close"]], on=["symbol", "date"], suffixes=("", "_new"))
    m = m[(m.Close > 0) & (m.Close_new > 0)]
    if m.empty:
        return cache, []
    # the last saved day may be a half-finished trading day: leave it out when there is another day to compare
    m = m[(m.date < m.symbol.map(cache.groupby("symbol").date.max())) | (m.groupby("symbol").date.transform("size") == 1)]
    first = m.sort_values("date").groupby("symbol").first()
    ratio = first.Close_new / first.Close
    redo = list(ratio.index[(ratio - 1).abs() > 0.10])
    small = ratio[((ratio - 1).abs() > 0.0005) & ((ratio - 1).abs() <= 0.10)]
    if len(small):
        cache = cache.copy()
        older = cache.date < cache.symbol.map(first.date)
        k = cache.symbol.map(small).where(older).fillna(1.0).astype("float64")
        for c in ("Open", "High", "Low", "Close"):
            cache[c] = cache[c].astype("float64") * k
    return cache, redo


def load_prices(symbols: list[str], refresh_days: int = 7) -> pd.DataFrame:
    """Load cached history; fetch full history for new symbols and recent days for known ones."""
    OLD_PRICE_FILE.unlink(missing_ok=True)
    cache = pd.read_parquet(PRICE_FILE) if PRICE_FILE.exists() else pd.DataFrame(columns=["date", "symbol"] + FIELDS)
    known = set(cache.symbol.unique()) if not cache.empty else set()
    missing = _load_missing()
    new = [s for s in symbols if s not in known and s not in missing]
    old = [s for s in symbols if s in known]
    # a rolling 1/25 of all symbols is downloaded from scratch every scan, so any damage repairs itself within weeks
    turn = datetime.utcnow().toordinal() % 25
    renew = {s for s in old if zlib.crc32(s.encode()) % 25 == turn} if len(old) > 500 else set()
    old = [s for s in old if s not in renew]
    fresh = pd.DataFrame()
    if old:
        # after a pause the saved prices can be older than a week: always overlap the last saved day
        gap = (pd.Timestamp.utcnow().tz_localize(None).normalize() - pd.Timestamp(cache.date.max())).days
        refresh_days = max(refresh_days, gap + 5)
        start = (datetime.utcnow() - timedelta(days=refresh_days)).strftime("%Y-%m-%d")
        log.info("Refreshing last %d days for %d cached symbols", refresh_days, len(old))
        fresh = _download(old, start=start, chunk=250, complete=False)          # the scan completes the last day for liquid stocks only
        cache, redo = rescale_history(cache, fresh)
        if redo:
            log.info("Splits / large payouts in %d symbols: downloading their full history again (%s)", len(redo), ", ".join(redo[:12]))
            renew |= set(redo)
            fresh = fresh[~fresh.symbol.isin(redo)]
    got = pd.DataFrame()
    want = new + sorted(renew)
    if want:
        log.info("Downloading full history for %d new symbols and %d renewed ones", len(new), len(renew))
        got = _download(want, period=HISTORY_PERIOD, complete=False)
        have = set(got.symbol.unique())
        now = time.time()
        for s_ in set(new) - have:
            missing[s_] = now
        _save_missing(missing)
        if not cache.empty:       # replace, not merge: old and new prices of these symbols are on different scales
            cache = cache[~cache.symbol.isin(have)]
    parts = [cache[cache.symbol.isin(symbols)]] if not cache.empty else []
    parts += [got, fresh]
    parts = [p for p in parts if not p.empty]
    df = pd.concat(parts, ignore_index=True) if parts else cache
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
    for f in FIELDS + [x for x in ("Adj Close", "Stock Splits") if x in long.columns]:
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
