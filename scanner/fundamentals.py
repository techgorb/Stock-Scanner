"""Pass 2 fundamentals for the top candidates.

Sources (first that works wins, others fill gaps): Yahoo (yfinance) -> SEC XBRL company facts (US, keyless)
-> Finnhub basic metrics -> FMP. Output: one flat dict per symbol with standard keys, plus
Piotroski F-score, Altman Z, Beneish M and share dilution computed from annual statements.
"""
from __future__ import annotations

import json
import logging
import math
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from . import http
from .config import CACHE_DIR, FINNHUB_KEY, FMP_KEY

log = logging.getLogger(__name__)
FUND_CACHE = CACHE_DIR / "fundamentals"
FUND_CACHE.mkdir(parents=True, exist_ok=True)
_yahoo_fail = {"n": 0, "ok": 0, "streak": 0, "cooldowns": 0}
_ylock = __import__("threading").Lock()
MAX_COOLDOWNS = 4


def _yahoo_gate() -> bool:
    """Back off when Yahoo rate-limits (several failures in a row): pause, then retry.
    Only give up for the run after repeated cool-downs fail."""
    with _ylock:
        if _yahoo_fail["cooldowns"] >= MAX_COOLDOWNS:
            return False
        if _yahoo_fail["streak"] < 8:
            return True
        _yahoo_fail["cooldowns"] += 1
        _yahoo_fail["streak"] = 0
        n = _yahoo_fail["cooldowns"]
        log.warning("Yahoo is rate-limiting; cooling down %ds (%d/%d)", 30 * n, n, MAX_COOLDOWNS)
        time.sleep(30 * n)
        return _yahoo_fail["cooldowns"] < MAX_COOLDOWNS


def _num(x):
    try:
        x = float(x)
        return None if math.isnan(x) or math.isinf(x) else x
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ statements -> quality scores
def quality_scores(st: list[dict], market_cap: float | None) -> dict:
    """st: annual statements newest first, each a dict of standard keys."""
    out: dict = {}
    if not st:
        return out
    cur = st[0]
    prev = st[1] if len(st) > 1 else {}
    g = lambda d, k: _num(d.get(k)) if d else None  # noqa: E731

    # Piotroski F-score (0-9); counts only tests with data, rescaled to 9
    tests = []
    ta, ta0 = g(cur, "total_assets"), g(prev, "total_assets")
    ni, ni0, cfo = g(cur, "net_income"), g(prev, "net_income"), g(cur, "cfo")
    if ni is not None:
        tests.append(ni > 0)
    if cfo is not None:
        tests.append(cfo > 0)
    if None not in (ni, ni0, ta, ta0) and ta and ta0:
        tests.append(ni / ta > ni0 / ta0)
    if None not in (cfo, ni):
        tests.append(cfo > ni)
    ld, ld0 = g(cur, "lt_debt"), g(prev, "lt_debt")
    if None not in (ld, ld0, ta, ta0) and ta and ta0:
        tests.append(ld / ta <= ld0 / ta0)
    ca, cl, ca0, cl0 = g(cur, "current_assets"), g(cur, "current_liabilities"), g(prev, "current_assets"), g(prev, "current_liabilities")
    if None not in (ca, cl, ca0, cl0) and cl and cl0:
        tests.append(ca / cl > ca0 / cl0)
    sh, sh0 = g(cur, "shares"), g(prev, "shares")
    if None not in (sh, sh0) and sh0:
        tests.append(sh <= sh0 * 1.01)
        out["dilution_1y"] = sh / sh0 - 1
    if len(st) > 3 and g(st[3], "shares") and sh:
        out["dilution_3y"] = sh / g(st[3], "shares") - 1
    rev, rev0 = g(cur, "revenue"), g(prev, "revenue")
    gp, gp0 = g(cur, "gross_profit"), g(prev, "gross_profit")
    if gp is None and rev is not None and g(cur, "cogs") is not None:
        gp = rev - g(cur, "cogs")
    if gp0 is None and rev0 is not None and g(prev, "cogs") is not None:
        gp0 = rev0 - g(prev, "cogs")
    if None not in (gp, gp0, rev, rev0) and rev and rev0:
        tests.append(gp / rev > gp0 / rev0)
    if None not in (rev, rev0, ta, ta0) and ta and ta0:
        tests.append(rev / ta > rev0 / ta0)
    if len(tests) >= 6:
        out["piotroski"] = round(sum(tests) * 9 / len(tests), 1)

    # Altman Z
    tl, re_, ebit = g(cur, "total_liabilities"), g(cur, "retained_earnings"), g(cur, "ebit")
    if None not in (ta, ca, cl, tl, ebit, rev) and ta and tl and market_cap:
        re_ = re_ or 0.0
        out["altman_z"] = round(1.2 * (ca - cl) / ta + 1.4 * re_ / ta + 3.3 * ebit / ta + 0.6 * market_cap / tl + rev / ta, 2)

    # Beneish M-score (8 variable); needs two years of fairly complete data
    try:
        rec, rec0 = g(cur, "receivables"), g(prev, "receivables")
        ppe, ppe0 = g(cur, "ppe"), g(prev, "ppe")
        dep, dep0 = g(cur, "depreciation"), g(prev, "depreciation")
        sga, sga0 = g(cur, "sga"), g(prev, "sga")
        need = (rec, rec0, rev, rev0, gp, gp0, ca, ca0, ppe, ppe0, ta, ta0, dep, dep0, ni, cfo)
        if None not in need and all(x != 0 for x in (rev, rev0, rec0, ta, ta0, gp)):
            dsri = (rec / rev) / (rec0 / rev0)
            gmi = (gp0 / rev0) / (gp / rev)
            aqi = (1 - (ca + ppe) / ta) / (1 - (ca0 + ppe0) / ta0)
            sgi = rev / rev0
            depi = (dep0 / (dep0 + ppe0)) / (dep / (dep + ppe))
            sgai = ((sga or 0) / rev) / ((sga0 or 1e-9) / rev0) if sga and sga0 else 1.0
            lvgi = ((tl or 0) / ta) / ((g(prev, "total_liabilities") or 1e-9) / ta0) if tl else 1.0
            tata = (ni - cfo) / ta
            m = (-4.84 + 0.92 * dsri + 0.528 * gmi + 0.404 * aqi + 0.892 * sgi + 0.115 * depi
                 - 0.172 * sgai + 4.679 * tata - 0.327 * lvgi)
            out["beneish_m"] = round(m, 2)
    except (ZeroDivisionError, TypeError):
        pass

    # growth / profitability from statements (used when a source lacks ratios)
    if rev and rev0:
        out.setdefault("rev_growth", rev / rev0 - 1)
    if ni is not None and ni0 and ni0 > 0:
        out.setdefault("eps_growth", ni / ni0 - 1)
    if rev and gp is not None:
        out.setdefault("gross_margin", gp / rev)
    if rev and ni is not None:
        out.setdefault("net_margin", ni / rev)
    eq = g(cur, "equity")
    if eq and eq > 0 and ni is not None:
        out.setdefault("roe", ni / eq)
    if eq and eq > 0 and tl is not None:
        out.setdefault("debt_to_equity", (ld or 0) / eq)
    if ca and cl:
        out.setdefault("current_ratio", ca / cl)
    capex = g(cur, "capex")
    if cfo is not None:
        out.setdefault("fcf", cfo - abs(capex or 0))
    return out


# ------------------------------------------------------------------ Yahoo
_Y_MAP = {
    "revenue": ["Total Revenue", "Operating Revenue"], "cogs": ["Cost Of Revenue"], "gross_profit": ["Gross Profit"],
    "net_income": ["Net Income", "Net Income Common Stockholders"], "ebit": ["EBIT", "Operating Income"],
    "sga": ["Selling General And Administration"], "depreciation": ["Reconciled Depreciation", "Depreciation And Amortization"],
    "total_assets": ["Total Assets"], "current_assets": ["Current Assets"], "current_liabilities": ["Current Liabilities"],
    "total_liabilities": ["Total Liabilities Net Minority Interest"], "lt_debt": ["Long Term Debt"],
    "retained_earnings": ["Retained Earnings"], "receivables": ["Accounts Receivable", "Receivables"],
    "ppe": ["Net PPE"], "equity": ["Stockholders Equity", "Common Stock Equity"], "shares": ["Ordinary Shares Number", "Share Issued"],
    "cfo": ["Operating Cash Flow"], "capex": ["Capital Expenditure"],
}


def _yahoo_statements(t) -> list[dict]:
    frames = []
    for attr in ("financials", "balance_sheet", "cashflow"):
        try:
            df = getattr(t, attr)
            if df is not None and not df.empty:
                frames.append(df)
        except Exception:
            pass
    if not frames:
        return []
    full = pd.concat(frames)
    full = full[~full.index.duplicated()]
    out = []
    for col in sorted(full.columns, reverse=True)[:4]:
        d = {"end": str(pd.Timestamp(col).date())}
        for k, names in _Y_MAP.items():
            for nm in names:
                if nm in full.index and _num(full.at[nm, col]) is not None:
                    d[k] = _num(full.at[nm, col])
                    break
        out.append(d)
    return out


def _from_yahoo(sym: str) -> dict:
    if not _yahoo_gate():
        return {}
    import yfinance as yf
    t = yf.Ticker(sym)
    info = {}
    for attempt in range(2):
        try:
            info = t.info or {}
        except Exception:
            info = {}
        if len(info) >= 8:
            break
        time.sleep(2 + 3 * attempt)
    if len(info) < 8:
        with _ylock:
            _yahoo_fail["n"] += 1
            _yahoo_fail["streak"] += 1
        return {}
    with _ylock:
        _yahoo_fail["ok"] += 1
        _yahoo_fail["streak"] = 0
    r = {
        "name": info.get("longName") or info.get("shortName"), "sector": info.get("sector"), "industry": info.get("industry"),
        "quote_type": info.get("quoteType"), "market_cap": _num(info.get("marketCap")),
        "pe": _num(info.get("trailingPE")), "fwd_pe": _num(info.get("forwardPE")), "peg": _num(info.get("trailingPegRatio") or info.get("pegRatio")),
        "pb": _num(info.get("priceToBook")), "ps": _num(info.get("priceToSalesTrailing12Months")), "ev_ebitda": _num(info.get("enterpriseToEbitda")),
        "rev_growth": _num(info.get("revenueGrowth")), "eps_growth": _num(info.get("earningsQuarterlyGrowth") or info.get("earningsGrowth")),
        "roe": _num(info.get("returnOnEquity")), "gross_margin": _num(info.get("grossMargins")), "net_margin": _num(info.get("profitMargins")),
        "op_margin": _num(info.get("operatingMargins")), "current_ratio": _num(info.get("currentRatio")),
        "debt_to_equity": (_num(info.get("debtToEquity")) / 100) if _num(info.get("debtToEquity")) is not None else None,
        "fcf": _num(info.get("freeCashflow")), "target_mean": _num(info.get("targetMeanPrice")),
        "target_high": _num(info.get("targetHighPrice")), "rec_mean": _num(info.get("recommendationMean")),
        "n_analysts": _num(info.get("numberOfAnalystOpinions")), "short_pct_float": _num(info.get("shortPercentOfFloat")),
        "short_ratio": _num(info.get("shortRatio")), "inst_pct": _num(info.get("heldPercentInstitutions")),
        "insider_pct": _num(info.get("heldPercentInsiders")), "shares_out": _num(info.get("sharesOutstanding")),
        "float_shares": _num(info.get("floatShares")), "beta": _num(info.get("beta")), "div_yield": _num(info.get("dividendYield")),
        "bid": _num(info.get("bid")), "ask": _num(info.get("ask")), "total_assets_etf": _num(info.get("totalAssets")),
        "summary": (info.get("longBusinessSummary") or "")[:300], "source": "yahoo",
    }
    r["statements"] = _yahoo_statements(t)
    # smart money: 13F-derived institutional holders with % change, mutual funds (N-PORT based)
    for attr, key in (("institutional_holders", "inst"), ("mutualfund_holders", "mf")):
        try:
            h = getattr(t, attr)
            if h is not None and not h.empty and "pctChange" in h.columns:
                pc = pd.to_numeric(h["pctChange"], errors="coerce")
                w = pd.to_numeric(h.get("Value", pd.Series(1, index=h.index)), errors="coerce").fillna(1)
                r[f"{key}_holder_change"] = _num((pc * w).sum() / w.sum()) if w.sum() else None
                r[f"{key}_holders_adding"] = int((pc > 0).sum())
                r[f"{key}_holders_cutting"] = int((pc < 0).sum())
        except Exception:
            pass
    # estimate revisions (EPS trend: current vs 30/90 days ago)
    try:
        et = t.eps_trend
        if et is not None and not et.empty and "0y" in et.index:
            cur, d30, d90 = (_num(et.at["0y", c]) for c in ("current", "30daysAgo", "90daysAgo"))
            if cur is not None and d30:
                r["eps_rev_30d"] = cur / d30 - 1 if d30 > 0 else None
            if cur is not None and d90:
                r["eps_rev_90d"] = cur / d90 - 1 if d90 > 0 else None
    except Exception:
        pass
    try:
        eh = t.earnings_history
        if eh is not None and not eh.empty and "surprisePercent" in eh.columns:
            sp = pd.to_numeric(eh["surprisePercent"], errors="coerce").dropna()
            if len(sp):
                r["last_surprise"] = _num(sp.iloc[-1])
                r["surprise_avg4"] = _num(sp.tail(4).mean())
    except Exception:
        pass
    try:
        cal = t.calendar
        if isinstance(cal, dict) and cal.get("Earnings Date"):
            r["next_earnings"] = str(cal["Earnings Date"][0])
    except Exception:
        pass
    return r


# ------------------------------------------------------------------ SEC XBRL (US, keyless)
_SEC_TAGS = {
    "revenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"],
    "cogs": ["CostOfRevenue", "CostOfGoodsAndServicesSold"], "gross_profit": ["GrossProfit"],
    "net_income": ["NetIncomeLoss"], "ebit": ["OperatingIncomeLoss"], "sga": ["SellingGeneralAndAdministrativeExpense"],
    "depreciation": ["DepreciationDepletionAndAmortization", "DepreciationAndAmortization", "Depreciation"],
    "total_assets": ["Assets"], "current_assets": ["AssetsCurrent"], "current_liabilities": ["LiabilitiesCurrent"],
    "total_liabilities": ["Liabilities"], "lt_debt": ["LongTermDebtNoncurrent", "LongTermDebt"],
    "retained_earnings": ["RetainedEarningsAccumulatedDeficit"], "receivables": ["AccountsReceivableNetCurrent"],
    "ppe": ["PropertyPlantAndEquipmentNet"], "equity": ["StockholdersEquity"],
    "cfo": ["NetCashProvidedByUsedInOperatingActivities"], "capex": ["PaymentsToAcquirePropertyPlantAndEquipment"],
    "eps": ["EarningsPerShareDiluted", "EarningsPerShareBasic"],
}
_FLOW = {"revenue", "cogs", "gross_profit", "net_income", "ebit", "sga", "depreciation", "cfo", "capex", "eps"}
_cik_map: dict | None = None


def sec_cik(symbol: str) -> str | None:
    global _cik_map
    hdr = http.sec_headers()
    if hdr is None:
        return None
    if _cik_map is None:
        js = http.get("https://www.sec.gov/files/company_tickers.json", headers=hdr, ttl=7 * 86400) or {}
        _cik_map = {v["ticker"].upper().replace(".", "-"): str(v["cik_str"]).zfill(10) for v in js.values()}
    return _cik_map.get(symbol.upper())


def _from_sec(sym: str) -> dict:
    cik = sec_cik(sym)
    if not cik:
        return {}
    js = http.get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json", headers=http.sec_headers(), ttl=5 * 86400, timeout=60)
    if not js:
        return {}
    facts = js.get("facts", {})
    gaap = facts.get("us-gaap", {})
    years: dict[str, dict] = {}
    for key, tags in _SEC_TAGS.items():
        for tag in tags:
            node = gaap.get(tag)
            if not node:
                continue
            units = node.get("units", {})
            vals = units.get("USD") or units.get("USD/shares") or []
            got = False
            for v in vals:
                if v.get("form") not in ("10-K", "10-K/A", "20-F", "40-F") or v.get("fp") not in ("FY", None):
                    continue
                if key in _FLOW and v.get("start"):
                    days = (pd.Timestamp(v["end"]) - pd.Timestamp(v["start"])).days
                    if not 340 <= days <= 380:
                        continue
                yr = years.setdefault(v["end"], {"end": v["end"]})
                if key not in yr or v.get("filed", "") >= yr.get(f"_{key}_filed", ""):
                    yr[key] = v["val"]
                    yr[f"_{key}_filed"] = v.get("filed", "")
                    got = True
            if got:
                break
    sh = facts.get("dei", {}).get("EntityCommonStockSharesOutstanding", {}).get("units", {}).get("shares", [])
    for v in sh:
        # attach shares to nearest fiscal year end
        for end, yr in years.items():
            if abs((pd.Timestamp(v["end"]) - pd.Timestamp(end)).days) < 120:
                yr["shares"] = v["val"]
    st = [{k: v for k, v in y.items() if not k.startswith("_")} for _, y in sorted(years.items(), reverse=True)]
    st = [s for s in st if len(s) > 5][:4]
    r = {"statements": st, "source": "sec", "name": js.get("entityName")}
    if sh:
        r["shares_out"] = _num(sorted(sh, key=lambda v: v["end"])[-1]["val"])
    if st and st[0].get("eps"):
        r["eps_ttm"] = _num(st[0]["eps"])
    return r


# ------------------------------------------------------------------ Finnhub / FMP
def _from_finnhub(sym: str) -> dict:
    if not FINNHUB_KEY or sym.endswith((".TO", ".V")):
        return {}
    m = http.get("https://finnhub.io/api/v1/stock/metric", {"symbol": sym, "metric": "all", "token": FINNHUB_KEY}, ttl=86400)
    r: dict = {}
    if m and m.get("metric"):
        mm = m["metric"]
        pct = lambda k: (_num(mm.get(k)) / 100) if _num(mm.get(k)) is not None else None  # noqa: E731
        r.update({"pe": _num(mm.get("peTTM") or mm.get("peBasicExclExtraTTM")), "pb": _num(mm.get("pbAnnual")),
                  "ps": _num(mm.get("psTTM")), "roe": pct("roeTTM"), "gross_margin": pct("grossMarginTTM"),
                  "net_margin": pct("netProfitMarginTTM"), "op_margin": pct("operatingMarginTTM"),
                  "current_ratio": _num(mm.get("currentRatioAnnual")), "debt_to_equity": _num(mm.get("totalDebt/totalEquityAnnual")),
                  "rev_growth": pct("revenueGrowthTTMYoy"), "eps_growth": pct("epsGrowthTTMYoy"),
                  "beta": _num(mm.get("beta")), "market_cap": (_num(mm.get("marketCapitalization")) or 0) * 1e6 or None,
                  "div_yield": pct("dividendYieldIndicatedAnnual")})
    p = http.get("https://finnhub.io/api/v1/stock/profile2", {"symbol": sym, "token": FINNHUB_KEY}, ttl=7 * 86400)
    if p:
        r["industry"] = p.get("finnhubIndustry")
        r["name"] = p.get("name")
    rec = http.get("https://finnhub.io/api/v1/stock/recommendation", {"symbol": sym, "token": FINNHUB_KEY}, ttl=86400)
    if rec:
        a = rec[0]
        tot = sum(a.get(k, 0) for k in ("strongBuy", "buy", "hold", "sell", "strongSell"))
        if tot:
            r["rec_mean"] = (1 * a["strongBuy"] + 2 * a["buy"] + 3 * a["hold"] + 4 * a["sell"] + 5 * a["strongSell"]) / tot
            r["n_analysts"] = tot
        if len(rec) > 1:
            b = rec[1]
            tot0 = sum(b.get(k, 0) for k in ("strongBuy", "buy", "hold", "sell", "strongSell"))
            if tot0 and tot:
                r["rec_change"] = (a["strongBuy"] + a["buy"]) / tot - (b["strongBuy"] + b["buy"]) / tot0
    ern = http.get("https://finnhub.io/api/v1/stock/earnings", {"symbol": sym, "token": FINNHUB_KEY}, ttl=86400)
    if ern:
        sp = [_num(e.get("surprisePercent")) for e in ern if _num(e.get("surprisePercent")) is not None]
        if sp:
            r["last_surprise"] = sp[0] / 100
            r["surprise_avg4"] = float(np.mean(sp[:4])) / 100
    return {k: v for k, v in r.items() if v is not None}


def _from_fmp(sym: str) -> dict:
    if not FMP_KEY:
        return {}
    base = "https://financialmodelingprep.com/stable/"
    r: dict = {}
    sc = http.get(base + "financial-scores", {"symbol": sym, "apikey": FMP_KEY}, ttl=5 * 86400)
    if sc and isinstance(sc, list) and sc:
        r["piotroski"] = _num(sc[0].get("piotroskiScore"))
        r["altman_z"] = _num(sc[0].get("altmanZScore"))
    pt = http.get(base + "price-target-consensus", {"symbol": sym, "apikey": FMP_KEY}, ttl=86400)
    if pt and isinstance(pt, list) and pt:
        r["target_mean"] = _num(pt[0].get("targetConsensus"))
        r["target_high"] = _num(pt[0].get("targetHigh"))
    prof = http.get(base + "profile", {"symbol": sym, "apikey": FMP_KEY}, ttl=7 * 86400)
    if prof and isinstance(prof, list) and prof:
        r["sector"] = prof[0].get("sector")
        r["industry"] = prof[0].get("industry")
        r["market_cap"] = _num(prof[0].get("marketCap") or prof[0].get("mktCap"))
    return {k: v for k, v in r.items() if v is not None}


def sector_lookup(sym: str) -> str | None:
    """Last resort for stocks no other source covers (many Canadian names, new listings): Yahoo's search
    box lists a sector for most of them. Cached for 30 days."""
    try:
        d = http.get("https://query2.finance.yahoo.com/v1/finance/search", {"q": sym, "quotesCount": 3, "newsCount": 0}, ttl=30 * 86400)
    except Exception as e:  # never let this stop a scan
        log.debug("sector lookup %s failed: %s", sym, e)
        return None
    for q in (d or {}).get("quotes", []) if isinstance(d, dict) else []:
        if str(q.get("symbol", "")).upper() == sym.upper() and q.get("sector"):
            return q["sector"]
    return None


# ------------------------------------------------------------------ public
def get_fundamentals(sym: str, price: float | None, use_fmp: bool = False) -> dict:
    cp = FUND_CACHE / (sym.replace("^", "_") + ".json")
    if cp.exists() and time.time() - cp.stat().st_mtime < 2 * 86400:
        try:
            return json.loads(cp.read_text())
        except ValueError:
            pass
    rec: dict = {}
    sources = []
    for fn in (_from_yahoo, _from_finnhub, _from_sec):
        # Finnhub's free plan allows 60 calls/minute: only use it to fill in when Yahoo had nothing
        if fn is _from_finnhub and rec.get("sector") and rec.get("pe") is not None:
            continue
        try:
            got = fn(sym)
        except Exception as e:  # never let one source kill the scan
            log.debug("%s %s failed: %s", fn.__name__, sym, e)
            got = {}
        if got:
            sources.append(got.get("source", fn.__name__.replace("_from_", "")))
            for k, v in got.items():
                if rec.get(k) in (None, [], "") and v not in (None, [], ""):
                    rec[k] = v
    if use_fmp:
        got = _from_fmp(sym)
        for k, v in got.items():
            if rec.get(k) is None:
                rec[k] = v
        if got:
            sources.append("fmp")
    if price and not rec.get("market_cap") and rec.get("shares_out"):
        rec["market_cap"] = price * rec["shares_out"]
    if price and rec.get("pe") is None and rec.get("eps_ttm") and rec["eps_ttm"] > 0:
        rec["pe"] = price / rec["eps_ttm"]
    if price and rec.get("pb") is None and rec.get("statements") and rec["statements"][0].get("equity") and rec.get("shares_out"):
        bvps = rec["statements"][0]["equity"] / rec["shares_out"]
        rec["pb"] = price / bvps if bvps > 0 else None
    qs = quality_scores(rec.get("statements", []), rec.get("market_cap"))
    for k, v in qs.items():
        if rec.get(k) is None:
            rec[k] = v
    rec.pop("statements", None)
    rec["sources"] = sources
    if not sources:
        return rec          # do not cache failures
    try:
        cp.write_text(json.dumps(rec, default=str))
    except OSError:
        pass
    return rec


def fetch_many(symbols: list[str], prices: dict[str, float], fmp_budget: int = 60, workers: int = 6) -> dict[str, dict]:
    out: dict[str, dict] = {}
    fmp_set = set(symbols[:fmp_budget])

    def job(s):
        return s, get_fundamentals(s, prices.get(s), use_fmp=s in fmp_set)

    with ThreadPoolExecutor(workers) as ex:
        for i, (s, rec) in enumerate(ex.map(job, symbols)):
            out[s] = rec
            if i % 50 == 49:
                log.info("  fundamentals %d/%d", i + 1, len(symbols))
    n_ok = sum(1 for r in out.values() if r.get("sources"))
    log.info("Fundamentals: %d/%d symbols with data (yahoo ok=%d fail=%d)", n_ok, len(symbols), _yahoo_fail["ok"], _yahoo_fail["n"])
    return out
