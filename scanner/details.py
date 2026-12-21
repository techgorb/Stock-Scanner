"""Per-stock detail files for the in-app stock page: ~11 months of daily closes (for the chart and the
50-day average), the current technical picture, and a beta to the market. Benchmarks (SPY, XIU and
sector ETFs) go into _bench.json so the page can split a move into market / sector / stock-specific.

These files are rewritten every day, so they are published from a separate branch ("details") that is
replaced on each update instead of growing the main history."""
from __future__ import annotations

import json
import logging
import shutil

import numpy as np
import pandas as pd

from .breadth import CA_SECTORS, US_SECTORS
from .config import DATA_DIR
from .indicators import compute_frames

log = logging.getLogger(__name__)
DETAIL_DIR = DATA_DIR / "details"
BENCHES = ["SPY", "XIU.TO"] + list(US_SECTORS) + list(CA_SECTORS)
KEEP_DAYS = 230


def _r(x, d=4):
    try:
        x = float(x)
        return None if np.isnan(x) or np.isinf(x) else round(x, d)
    except (TypeError, ValueError):
        return None


def build(symbols: list[str], panel: dict[str, pd.DataFrame]) -> int:
    """Write one JSON per symbol found in the panel, plus _bench.json."""
    close = panel["Close"]
    syms = [s for s in dict.fromkeys(symbols) if s in close.columns]
    if not syms:
        return 0
    if DETAIL_DIR.exists():
        shutil.rmtree(DETAIL_DIR)
    DETAIL_DIR.mkdir(parents=True)
    cols = list(dict.fromkeys(syms + [b for b in BENCHES if b in close.columns]))
    sub = {k: v[cols] for k, v in panel.items()}
    us_b = sub["Close"]["SPY"] if "SPY" in sub["Close"] else None
    fr = compute_frames(sub, us_b)
    rets = sub["Close"].pct_change(fill_method=None).tail(120)
    n = 0
    for s in syms:
        c = sub["Close"][s].dropna().tail(KEEP_DAYS)
        if len(c) < 30:
            continue
        bench = "XIU.TO" if s.endswith((".TO", ".V")) else "SPY"
        beta = None
        if bench in rets:
            x, y = rets[bench], rets[s]
            ok = x.notna() & y.notna()
            if ok.sum() > 40 and x[ok].var() > 0:
                beta = float(np.cov(y[ok], x[ok])[0, 1] / x[ok].var())
        g = lambda k: _r(fr[k][s].iloc[-1]) if k in fr and s in fr[k] else None  # noqa: E731
        tech = {k: g(k) for k in ("rsi14", "dist_sma20", "dist_sma50", "dist_sma200", "ret5", "ret21", "ret63", "ret252", "rs21", "rs63",
                                  "vol_surge", "dist_52w_high", "dist_52w_low", "atr_pct", "adx", "di_diff", "macd_hist", "obv_slope",
                                  "sma50", "sma200", "support20", "resist60")}
        tech["beta_mkt"] = _r(beta, 2)
        out = {"symbol": s, "bench": bench, "updated": str(c.index[-1].date()),
               "dates": [str(d.date()) for d in c.index], "close": [_r(v) for v in c.values], "tech": tech}
        (DETAIL_DIR / f"{s}.json").write_text(json.dumps(out, separators=(",", ":")))
        n += 1
    bench = {}
    for b in BENCHES:
        if b in sub["Close"]:
            c = sub["Close"][b].dropna().tail(KEEP_DAYS)
            bench[b] = {"dates": [str(d.date()) for d in c.index], "close": [_r(v) for v in c.values]}
    (DETAIL_DIR / "_bench.json").write_text(json.dumps({"sectors": {**US_SECTORS, **CA_SECTORS}, "series": bench}, separators=(",", ":")))
    log.info("Detail files written for %d symbols", n)
    return n
