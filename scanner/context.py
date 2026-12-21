"""Context used to rank picks: sector strength (stocks in leading sectors tend to keep leading),
"what's working now" (traits that led the whole market over the last 3 months), and market-level
features for the success model (breadth, S&P 500 trend, VIX)."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .breadth import CA_SECTORS, SECTOR_TO_ETF, US_SECTORS

CA_NAME_TO_ETF = {v: k for k, v in CA_SECTORS.items()}
# traits the fit score may use, and how to turn the column into "more of the trait"
FIT_KEYS = ["mom_12_1", "ret21", "rs63", "dist_52w_high", "vol60", "dist_sma200", "rsi14", "vol_surge", "obv_slope",
            "drawdown20", "adx", "atr_pct"]


def sector_etf_for(sym: str, sector: str | None) -> str | None:
    if not sector or sector in ("Unknown", "ETF"):
        return None
    if sym.endswith((".TO", ".V")) and sector in CA_NAME_TO_ETF:
        return CA_NAME_TO_ETF[sector]
    return SECTOR_TO_ETF.get(sector)


def sector_strength(df: pd.DataFrame, snap: pd.DataFrame, favored: list[str] | None = None) -> pd.DataFrame:
    """Per stock: its sector ETF's 1- and 3-month return vs the market, and the sector's rank (1 = best, 0 = worst)."""
    favored = set(favored or [])
    def rel(etf, n):
        bench = "XIU.TO" if etf.endswith(".TO") else "SPY"
        if etf not in snap.index or bench not in snap.index:
            return np.nan
        return float(snap.at[etf, f"ret{n}"] - snap.at[bench, f"ret{n}"])
    score = {}
    for etf in list(US_SECTORS) + list(CA_SECTORS):
        a, b = rel(etf, 63), rel(etf, 21)
        if not np.isnan(a):
            score[etf] = 0.7 * a + 0.3 * (0 if np.isnan(b) else b)
    us = pd.Series({e: v for e, v in score.items() if not e.endswith(".TO")}).rank(pct=True)
    ca = pd.Series({e: v for e, v in score.items() if e.endswith(".TO")}).rank(pct=True)
    rank = pd.concat([us, ca])
    rows = {}
    for sym, sec in zip(df.index, df.get("sector", pd.Series(index=df.index, dtype=object))):
        etf = sector_etf_for(sym, sec if isinstance(sec, str) else None)
        if etf is None and isinstance(df.at[sym, "sector_guess"] if "sector_guess" in df else None, str):
            etf = SECTOR_TO_ETF.get(df.at[sym, "sector_guess"])
        rows[sym] = {"sector_etf": etf, "sector_rs63": rel(etf, 63) if etf else np.nan,
                     "sector_rs21": rel(etf, 21) if etf else np.nan,
                     "sector_rank": float(rank.get(etf, np.nan)) if etf else np.nan,
                     "sector_favored": float(isinstance(sec, str) and sec in favored)}
    return pd.DataFrame.from_dict(rows, orient="index")


def fit_score(df: pd.DataFrame, traits: list[dict], min_ic: float = 0.02) -> tuple[pd.Series, dict]:
    """How well each stock matches the traits that led the market over the last 3 months.
    Weighted sum of cross-sectional z-scores (weights = 3-month rank correlation); returned as a 0..1 percentile."""
    w = {t["key"]: t["ic_3m"] for t in traits or [] if t.get("key") in df and t.get("ic_3m") is not None and abs(t["ic_3m"]) >= min_ic}
    if not w or len(df) < 3:
        return pd.Series(0.5, index=df.index), {}
    total = pd.Series(0.0, index=df.index)
    for k, ic in w.items():
        x = pd.to_numeric(df[k], errors="coerce")
        z = ((x - x.mean()) / x.std()).clip(-3, 3).fillna(0) if x.std() > 0 else pd.Series(0.0, index=df.index)
        total += ic * z
    return total.rank(pct=True).fillna(0.5), w


def fit_reasons(row: pd.Series, weights: dict, labels: dict, top: int = 2) -> list[str]:
    """Which 'working now' traits this stock has most of."""
    out = []
    for k, ic in sorted(weights.items(), key=lambda kv: -abs(kv[1])):
        v = row.get(f"_z_{k}")
        if v is not None and not pd.isna(v) and np.sign(ic) * float(v) > 0.5:     # clearly more of a trait that is working
            out.append(labels.get(k, k))
        if len(out) >= top:
            break
    return out


def market_features(br: dict | None, snap: pd.DataFrame, vix) -> dict:
    return {"mkt_breadth50": (br or {}).get("pct_above_50dma", np.nan),
            "mkt_spy200": float(snap.at["SPY", "dist_sma200"]) if "SPY" in snap.index else np.nan,
            "vix_level": float(vix) if vix is not None else np.nan}


def trailing_stop(entry: float, stop0: float, high: float, price: float | None = None) -> tuple[float, str | None]:
    """Trailing-stop rule (R = entry - original stop):
       * once the price has been 1R above entry -> stop moves to the entry price (break-even)
       * once it has been 2R above entry -> stop trails 1.5R below the highest price since entry
    Returns (new stop, note). The stop never moves down."""
    if not entry or not stop0 or entry <= stop0 or not high:
        return stop0, None
    r = entry - stop0
    new, note = stop0, None
    if high >= entry + r:
        new, note = max(new, entry), "break-even stop (price reached +1R)"
    if high >= entry + 2 * r:
        trail = high - 1.5 * r
        if trail > new:
            new, note = trail, "trailing stop 1.5R below the high"
    return round(new, 4), note
