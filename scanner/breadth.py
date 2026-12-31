"""Layer 2: market breadth, sector rotation, business-cycle tilt, and per-stock factor betas."""
from __future__ import annotations

import logging

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

US_SECTORS = {"XLK": "Technology", "XLF": "Financial Services", "XLE": "Energy", "XLV": "Healthcare",
              "XLI": "Industrials", "XLY": "Consumer Cyclical", "XLP": "Consumer Defensive", "XLU": "Utilities",
              "XLB": "Basic Materials", "XLRE": "Real Estate", "XLC": "Communication Services"}
CA_SECTORS = {"XEG.TO": "Energy", "XFN.TO": "Financial Services", "XMA.TO": "Basic Materials", "XIT.TO": "Technology",
              "XRE.TO": "Real Estate", "XUT.TO": "Utilities", "XGD.TO": "Gold miners", "XST.TO": "Consumer Defensive"}
SECTOR_TO_ETF = {v: k for k, v in US_SECTORS.items()}
# map other naming schemes (Finnhub/FMP industries) to Yahoo-style sectors
SECTOR_ALIASES = {
    "Information Technology": "Technology", "Financials": "Financial Services", "Financial": "Financial Services",
    "Banking": "Financial Services", "Insurance": "Financial Services", "Health Care": "Healthcare",
    "Pharmaceuticals": "Healthcare", "Biotechnology": "Healthcare", "Consumer Discretionary": "Consumer Cyclical",
    "Consumer Staples": "Consumer Defensive", "Materials": "Basic Materials", "Metals & Mining": "Basic Materials",
    "Communication": "Communication Services", "Media": "Communication Services", "Telecommunication": "Communication Services",
    "Semiconductors": "Technology", "Software": "Technology", "Oil & Gas": "Energy", "Real Estate Investment Trusts": "Real Estate",
    "Technology": "Technology", "Electrical Equipment": "Industrials", "Machinery": "Industrials", "Aerospace": "Industrials",
    "Airlines": "Industrials", "Logistics": "Industrials", "Construction": "Industrials", "Building": "Industrials",
    "Commercial Services": "Industrials", "Professional Services": "Industrials", "Marine": "Industrials", "Road & Rail": "Industrials",
    "Trading Companies": "Industrials", "Industrial Conglomerates": "Industrials", "Transportation": "Industrials",
    "Life Sciences": "Healthcare", "Health Care": "Healthcare", "Medical": "Healthcare",
    "Retail": "Consumer Cyclical", "Hotels": "Consumer Cyclical", "Restaurants": "Consumer Cyclical", "Leisure": "Consumer Cyclical",
    "Automobiles": "Consumer Cyclical", "Auto Components": "Consumer Cyclical", "Textiles": "Consumer Cyclical",
    "Household Durables": "Consumer Cyclical", "Diversified Consumer": "Consumer Cyclical", "Distributors": "Consumer Cyclical",
    "Food": "Consumer Defensive", "Beverages": "Consumer Defensive", "Tobacco": "Consumer Defensive", "Personal Products": "Consumer Defensive",
    "Household Products": "Consumer Defensive", "Chemicals": "Basic Materials", "Metals": "Basic Materials", "Mining": "Basic Materials",
    "Paper": "Basic Materials", "Packaging": "Basic Materials", "Energy": "Energy", "Utilities": "Utilities",
    "Real Estate": "Real Estate", "REIT": "Real Estate", "Capital Markets": "Financial Services", "Diversified Financial": "Financial Services",
    "Banks": "Financial Services", "Consumer Finance": "Financial Services", "Thrifts": "Financial Services",
    "Entertainment": "Communication Services", "Interactive Media": "Communication Services", "Communications": "Communication Services",
    "Wireless": "Communication Services", "Telecom": "Communication Services", "Internet": "Communication Services",
    "Electronic": "Technology", "IT Services": "Technology", "Computers": "Technology", "Communications Equipment": "Technology",
}
FACTOR_SYMBOLS = {"china": "FXI", "oil": "CL=F", "usd": "DX-Y.NYB", "rates": "^TNX", "copper": "HG=F"}

# business-cycle phase -> sectors that historically lead
CYCLE_TILT = {
    "early": ["Financial Services", "Consumer Cyclical", "Industrials", "Basic Materials", "Real Estate", "Technology"],
    "mid": ["Technology", "Communication Services", "Industrials"],
    "late": ["Energy", "Basic Materials", "Healthcare", "Consumer Defensive"],
    "recession": ["Consumer Defensive", "Utilities", "Healthcare"],
}


def normalize_sector(s: str | None) -> str | None:
    if not s:
        return None
    s = str(s).strip()
    if s in SECTOR_TO_ETF:
        return s
    for k, v in sorted(SECTOR_ALIASES.items(), key=lambda kv: -len(kv[0])):   # most specific first
        if k.lower() in s.lower():
            return v
    return s


def market_breadth(snap: pd.DataFrame, frames: dict[str, pd.DataFrame], symbols: list[str]) -> dict:
    """Breadth on liquid common stocks."""
    s = snap.loc[snap.index.intersection(symbols)]
    if s.empty:
        return {}
    close = frames["close"][s.index]
    adv = (close.diff().iloc[-1] > 0).sum()
    dec = (close.diff().iloc[-1] < 0).sum()
    ad_line = (np.sign(close.diff()).sum(axis=1)).tail(60).cumsum()
    nh = (s.dist_52w_high >= -0.005).sum()
    nl = (s.dist_52w_low <= 0.005).sum()
    c50, m50 = frames["close"][s.index], frames["sma50"][s.index]
    ok = c50.notna() & m50.notna()   # rows without prices (e.g. a holiday) are not counted as "below"
    hist50 = (((c50 > m50) & ok).sum(axis=1) / ok.sum(axis=1).replace(0, np.nan)).dropna().tail(60)
    return {
        "n": int(len(s)),
        "pct_above_200dma": round(float((s.dist_sma200 > 0).mean()), 3),
        "pct_above_50dma": round(float((s.dist_sma50 > 0).mean()), 3),
        "advancers": int(adv), "decliners": int(dec),
        "ad_ratio": round(float(adv / max(dec, 1)), 2),
        "ad_line_20d_change": int(ad_line.iloc[-1] - ad_line.iloc[-21]) if len(ad_line) > 21 else None,
        "new_highs": int(nh), "new_lows": int(nl),
        "pct_above_50dma_history": [round(float(x), 3) for x in hist50.values],
    }


def sector_rotation(snap: pd.DataFrame, macro_px: pd.DataFrame, trend: str) -> dict:
    rows = []
    for etf, name in list(US_SECTORS.items()) + list(CA_SECTORS.items()):
        if etf not in snap.index:
            continue
        r = snap.loc[etf]
        score = 0.2 * r.get("ret21", 0) + 0.4 * r.get("ret63", 0) + 0.4 * r.get("ret126", 0)
        rows.append({"etf": etf, "sector": name, "market": "CA" if etf.endswith(".TO") else "US",
                     "ret_1m": round(float(r.ret21) * 100, 2), "ret_3m": round(float(r.ret63) * 100, 2),
                     "ret_6m": round(float(r.ret126) * 100, 2), "above_200dma": bool(r.dist_sma200 > 0),
                     "score": float(score) if pd.notna(score) else -9})
    rows.sort(key=lambda x: -x["score"])
    for i, r in enumerate([r for r in rows if r["market"] == "US"]):
        r["rank"] = i + 1
    for i, r in enumerate([r for r in rows if r["market"] == "CA"]):
        r["rank"] = i + 1
    # business cycle: curve slope trend + copper/gold + market trend
    phase = "mid"
    try:
        cg = (macro_px["HG=F"] / macro_px["GC=F"]).dropna()
        cg_up = cg.iloc[-1] > cg.tail(126).mean()
        tnx = macro_px["^TNX"].dropna()
        irx = macro_px["^IRX"].dropna()
        curve = (tnx - irx).dropna()
        steepening = curve.iloc[-1] > curve.iloc[-63]
        if trend == "bear" and not cg_up:
            phase = "recession"
        elif steepening and cg_up:
            phase = "early"
        elif not steepening and cg_up:
            phase = "late"
        else:
            phase = "mid" if trend == "bull" else "late"
    except Exception:
        pass
    favored = CYCLE_TILT[phase]
    us_rank = {r["sector"]: r["rank"] for r in rows if r["market"] == "US"}
    for r in rows:
        r["score"] = round(r["score"] * 100, 2)
    return {"sectors": rows, "cycle_phase": phase, "favored": favored, "us_rank": us_rank}


def factor_betas(close: pd.DataFrame, macro_px: pd.DataFrame, market_for: dict[str, str],
                 window: int = 120) -> pd.DataFrame:
    """Betas of each symbol to market and (market-orthogonalised) global factors + best-fit sector ETF."""
    rets = close.pct_change(fill_method=None).iloc[-window:]
    idx = rets.index
    mp = macro_px.reindex(idx.union(macro_px.index)).ffill().reindex(idx)
    fac = {}
    for k, s in FACTOR_SYMBOLS.items():
        if s in mp:
            fac[k] = mp[s].diff() / 10 if k == "rates" else mp[s].pct_change(fill_method=None)
    if "SPY" in close:
        fac_mkt_us = close["SPY"].pct_change(fill_method=None).iloc[-window:]
    else:
        fac_mkt_us = mp["SPY"].pct_change(fill_method=None) if "SPY" in mp else None
    ca_mkt = close["XIU.TO"].pct_change(fill_method=None).iloc[-window:] if "XIU.TO" in close else (
        mp["^GSPTSE"].pct_change(fill_method=None) if "^GSPTSE" in mp else fac_mkt_us)
    R = rets.fillna(0.0)
    out = pd.DataFrame(index=close.columns)

    def beta(Y: pd.DataFrame, x: pd.Series) -> pd.Series:
        x = x.reindex(Y.index).fillna(0.0)
        xc = x - x.mean()
        Yc = Y - Y.mean()
        v = (xc ** 2).sum()
        return (Yc.mul(xc, axis=0).sum() / v) if v > 0 else pd.Series(np.nan, index=Y.columns)

    ca_cols = [c for c in R.columns if market_for.get(c) == "CA"]
    us_cols = [c for c in R.columns if c not in ca_cols]
    resid = pd.DataFrame(index=R.index, columns=R.columns, dtype=float)
    for cols, m in ((us_cols, fac_mkt_us), (ca_cols, ca_mkt)):
        if not cols or m is None:
            continue
        b = beta(R[cols], m)
        out.loc[cols, "beta_mkt"] = b
        m0 = m.reindex(R.index).fillna(0.0)
        resid[cols] = R[cols] - np.outer(m0.values, b.reindex(cols).fillna(0).values)
        for k, x in fac.items():
            x = x.reindex(R.index).fillna(0.0)
            bx = beta(pd.DataFrame({"x": x}), m0)["x"]
            xperp = x - bx * m0
            out.loc[cols, f"beta_{k}"] = beta(resid[cols], xperp)
    # sector by residual correlation with sector ETFs (fallback when fundamentals lack a sector)
    sect_cols = [e for e in US_SECTORS if e in R.columns]
    if sect_cols and fac_mkt_us is not None:
        m0 = fac_mkt_us.reindex(R.index).fillna(0.0)
        bs = beta(R[sect_cols], m0)
        sres = R[sect_cols] - np.outer(m0.values, bs.values)
        rz = (resid - resid.mean()) / resid.std().replace(0, np.nan)
        sz = (sres - sres.mean()) / sres.std().replace(0, np.nan)
        corr = (rz.T.fillna(0) @ sz.fillna(0)) / (len(R) - 1)
        out["sector_guess"] = corr.idxmax(axis=1).map(US_SECTORS)
        out["sector_corr"] = corr.max(axis=1)
        # sector beta for each name to its guessed ETF residual
        out["beta_sector"] = [float((resid[c].fillna(0) * sres[e]).sum() / (sres[e] ** 2).sum()) if isinstance(e, str) and e in sres else np.nan
                              for c, e in zip(out.index, corr.idxmax(axis=1).reindex(out.index))]
    return out
