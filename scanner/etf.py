"""ETF look-through: what a fund holds, which markets/sectors it gives exposure to, fund quality,
and the health of its holdings (using the scanner's own analysis of those stocks).

Sources: Yahoo fund data (US + Canadian ETFs) -> Alpha Vantage ETF_PROFILE (US, uses the key).
Profiles are cached for 30 days (holdings change slowly)."""
from __future__ import annotations

import json
import logging
import math
import re
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from . import http
from .config import ALPHAVANTAGE_KEY, CACHE_DIR

log = logging.getLogger(__name__)
ETF_CACHE = CACHE_DIR / "etf"
ETF_CACHE.mkdir(parents=True, exist_ok=True)

SUFFIX_MARKET = {".TO": "Canada", ".V": "Canada", ".NE": "Canada", ".HK": "China / Hong Kong", ".SS": "China / Hong Kong",
                 ".SZ": "China / Hong Kong", ".T": "Japan", ".L": "UK", ".DE": "Europe", ".PA": "Europe", ".AS": "Europe",
                 ".MI": "Europe", ".MC": "Europe", ".SW": "Europe", ".ST": "Europe", ".CO": "Europe", ".HE": "Europe",
                 ".BR": "Europe", ".KS": "South Korea", ".KQ": "South Korea", ".TW": "Taiwan", ".NS": "India", ".BO": "India",
                 ".AX": "Australia", ".SA": "Latin America", ".MX": "Latin America", ".SI": "Asia (other)", ".JK": "Asia (other)"}
NAME_MARKET = [
    (r"\bchina|chinese|hong kong|\bcsi\b", "China / Hong Kong"), (r"\bjapan|nikkei", "Japan"), (r"\bindia|nifty", "India"),
    (r"\beurope|euro\b|eurozone|stoxx|germany|france|\buk\b|united kingdom", "Europe"),
    (r"emerging|\bem\b", "Emerging markets"), (r"latin|brazil|mexico", "Latin America"), (r"korea", "South Korea"),
    (r"taiwan", "Taiwan"), (r"australia", "Australia"), (r"canad|tsx", "Canada"),
    (r"international|ex[- ]?us|eafe|world ex|developed markets", "International (ex-US)"), (r"global|world|all[- ]country|acwi", "Global"),
    (r"gold|silver|precious", "Gold / precious metals"), (r"bitcoin|ether|crypto|solana", "Crypto"),
    (r"oil|crude|natural gas|commodit", "Commodities"), (r"treasur|bond|aggregate|income|t-bill|duration|credit|municipal", "Bonds"),
]
SECTOR_NAMES = {"technology": "Technology", "information technology": "Technology", "financial_services": "Financials",
                "financials": "Financials", "healthcare": "Health care", "health care": "Health care", "energy": "Energy",
                "industrials": "Industrials", "consumer_cyclical": "Consumer discretionary", "consumer discretionary": "Consumer discretionary",
                "consumer_defensive": "Consumer staples", "consumer staples": "Consumer staples", "utilities": "Utilities",
                "basic_materials": "Materials", "materials": "Materials", "realestate": "Real estate", "real estate": "Real estate",
                "communication_services": "Communication", "communication services": "Communication"}


def _f(x):
    try:
        x = float(x)
        return None if math.isnan(x) or math.isinf(x) else x
    except (TypeError, ValueError):
        return None


def _from_yahoo(sym: str) -> dict:
    import yfinance as yf
    try:
        fd = yf.Ticker(sym).funds_data
        top = fd.top_holdings
    except Exception:
        return {}
    if top is None or top.empty:
        return {}
    out = {"source": "yahoo", "holdings": [{"symbol": str(s), "name": str(r.get("Name", ""))[:60],
                                            "weight": _f(r.get("Holding Percent"))} for s, r in top.iterrows()]}
    try:
        out["sectors"] = {SECTOR_NAMES.get(k, k): _f(v) for k, v in (fd.sector_weightings or {}).items() if _f(v)}
    except Exception:
        pass
    try:
        ac = fd.asset_classes or {}
        out["asset_classes"] = {k.replace("Position", ""): _f(v) for k, v in ac.items() if _f(v)}
    except Exception:
        pass
    try:
        ov = fd.fund_overview or {}
        out["category"], out["family"] = ov.get("categoryName"), ov.get("family")
    except Exception:
        pass
    try:
        ops = fd.fund_operations
        if ops is not None and not ops.empty:
            col = ops.columns[0]
            out["expense_ratio"] = _f(ops.at["Annual Report Expense Ratio", col]) if "Annual Report Expense Ratio" in ops.index else None
            out["net_assets"] = _f(ops.at["Total Net Assets", col]) if "Total Net Assets" in ops.index else None
    except Exception:
        pass
    return out


def _from_alphavantage(sym: str) -> dict:
    if not ALPHAVANTAGE_KEY or sym.endswith((".TO", ".V")):
        return {}
    js = http.get("https://www.alphavantage.co/query", {"function": "ETF_PROFILE", "symbol": sym, "apikey": ALPHAVANTAGE_KEY},
                  ttl=30 * 86400, timeout=45)
    if not js or not js.get("holdings"):
        return {}
    return {"source": "alphavantage",
            "holdings": [{"symbol": h.get("symbol"), "name": (h.get("description") or "")[:60], "weight": _f(h.get("weight"))}
                         for h in js["holdings"][:25]],
            "sectors": {SECTOR_NAMES.get(s["sector"].lower(), s["sector"].title()): _f(s["weight"]) for s in js.get("sectors", []) if _f(s.get("weight"))},
            "expense_ratio": _f(js.get("net_expense_ratio")), "net_assets": _f(js.get("net_assets")),
            "leveraged": js.get("leveraged") == "YES", "dividend_yield": _f(js.get("dividend_yield"))}


def profile(sym: str) -> dict:
    cp = ETF_CACHE / (sym.replace("^", "_") + ".json")
    if cp.exists() and time.time() - cp.stat().st_mtime < 30 * 86400:
        try:
            return json.loads(cp.read_text())
        except ValueError:
            pass
    p = {}
    for fn in (_from_yahoo, _from_alphavantage):
        try:
            p = fn(sym)
        except Exception as e:
            log.debug("etf %s %s: %s", fn.__name__, sym, e)
            p = {}
        if p:
            break
    if p:
        cp.write_text(json.dumps(p))
    return p


def _market_of(sym: str, fund_is_cad: bool, known: set) -> str:
    s = sym.upper()
    for suf, m in SUFFIX_MARKET.items():
        if s.endswith(suf):
            return m
    if re.fullmatch(r"\d{4,6}", s):          # numeric codes: Hong Kong / China / Korea / Taiwan / Japan listings
        return "Asia"
    if fund_is_cad and (s.replace(".", "-") + ".TO") in known:
        return "Canada"
    return "US"


def analyze(sym: str, name: str, prof: dict, snap: pd.DataFrame, tech: pd.Series | None) -> dict:
    """Exposure + quality + look-through health for one ETF."""
    hold = [h for h in prof.get("holdings", []) if h.get("weight")]
    text = f"{name} {prof.get('category') or ''}"
    out: dict = {"family": prof.get("family"), "category": prof.get("category"), "expense_ratio": prof.get("expense_ratio"),
                 "net_assets": prof.get("net_assets"), "source": prof.get("source"), "leveraged": prof.get("leveraged", False)}
    out["top_holdings"] = [{"symbol": h["symbol"], "name": h["name"], "weight": round(h["weight"] * 100, 2)} for h in hold[:10]]
    out["top10_weight"] = round(sum(h["weight"] for h in hold[:10]) * 100, 1) if hold else None
    sect = sorted(((k, v) for k, v in (prof.get("sectors") or {}).items() if v), key=lambda kv: -kv[1])
    out["sectors"] = [{"name": k, "weight": round(v * 100, 1)} for k, v in sect[:6]]
    ac = prof.get("asset_classes") or {}
    out["asset_classes"] = {k: round(v * 100, 1) for k, v in ac.items() if v and v > 0.005}
    # markets: from the name/category first (covers bonds, gold, regions), then from holdings' listing venue
    markets: dict[str, float] = {}
    for pat, m in NAME_MARKET:
        if re.search(pat, text, re.I):
            markets[m] = 1.0
            break
    if not markets and hold:
        w = {}
        known = set(snap.index)
        for h in hold:
            mk = _market_of(h["symbol"] or "", sym.endswith((".TO", ".V")), known)
            w[mk] = w.get(mk, 0) + h["weight"]
        tot = sum(w.values()) or 1
        markets = {k: v / tot for k, v in w.items()}
    if not markets:
        markets = {"Canada" if sym.endswith((".TO", ".V")) else "US": 1.0}
    out["markets"] = [{"name": k, "weight": round(v * 100)} for k, v in sorted(markets.items(), key=lambda kv: -kv[1])]
    # look-through: use the scanner's own analysis of the stocks inside
    covered, up, rs, techs = 0.0, 0.0, 0.0, 0.0
    for h in hold:
        s = (h["symbol"] or "").upper()
        cand = ([s.replace(".", "-") + ".TO"] if sym.endswith((".TO", ".V")) else []) + [s, s.replace(".", "-"), s + ".TO"]
        hit = next((c for c in cand if c in snap.index), None)
        if not hit:
            continue
        r = snap.loc[hit]
        w = h["weight"]
        covered += w
        up += w * (1.0 if (r.get("dist_sma200") or -1) > 0 else 0.0)
        rs += w * (r.get("rs63") or 0.0)
        if tech is not None and hit in tech.index:
            techs += w * float(tech[hit])
    if covered > 0.05:
        out["lookthrough"] = {"coverage_pct": round(covered * 100), "uptrend_pct": round(up / covered * 100),
                              "rs_3m_pct": round(rs / covered * 100, 1), "tech_score": round(techs / covered * 100) if techs else None}
    # quality score 0..1
    lin = lambda x, a, b: float(np.clip((x - a) / (b - a), 0, 1)) if x is not None else 0.5  # noqa: E731
    er = out["expense_ratio"]
    q_cost = 1 - lin(er, 0.001, 0.0095)
    q_size = lin(math.log10(out["net_assets"]) if out["net_assets"] else None, 7.7, 10.0)
    q_div = 1 - lin((out["top10_weight"] or 50) / 100, 0.35, 0.9)
    lt = out.get("lookthrough")
    q_hold = (0.6 * lt["uptrend_pct"] / 100 + 0.4 * lin(lt["rs_3m_pct"] / 100, -0.1, 0.1)) if lt else 0.5
    out["quality"] = round(0.2 * q_cost + 0.2 * q_size + 0.15 * q_div + 0.45 * q_hold, 3)
    out["has_holdings"] = bool(hold)
    return out


def overlap(a: dict, b: dict) -> float:
    """Share of holdings two funds have in common (sum of the smaller weight of each shared stock)."""
    wa = {h["symbol"]: h["weight"] for h in a.get("top_holdings", [])}
    wb = {h["symbol"]: h["weight"] for h in b.get("top_holdings", [])}
    common = set(wa) & set(wb)
    if not common:
        return 0.0
    return sum(min(wa[s], wb[s]) for s in common) / max(1e-9, min(sum(wa.values()), sum(wb.values())))


def describe(x: dict) -> str:
    """One plain-English line: what the fund gives you."""
    parts = []
    mk = x.get("markets") or []
    if mk:
        parts.append("Exposure: " + ", ".join(f"{m['name']}" + (f" {m['weight']}%" if m["weight"] < 100 else "") for m in mk[:3]))
    if x.get("sectors"):
        parts.append("mostly " + ", ".join(f"{s['name']} {s['weight']:.0f}%" for s in x["sectors"][:2]))
    if x.get("top_holdings"):
        parts.append("top holdings " + ", ".join(h["symbol"] for h in x["top_holdings"][:4]))
    lt = x.get("lookthrough")
    if lt:
        parts.append(f"{lt['uptrend_pct']}% of its top holdings are in uptrends")
    if x.get("expense_ratio") is not None:
        parts.append(f"fee {x['expense_ratio'] * 100:.2f}%/yr")
    return "; ".join(parts) + "." if parts else ""


def fetch_profiles(symbols: list[str], workers: int = 4) -> dict[str, dict]:
    with ThreadPoolExecutor(workers) as ex:
        res = dict(zip(symbols, ex.map(profile, symbols)))
    log.info("ETF profiles: %d/%d with holdings", sum(1 for v in res.values() if v.get("holdings")), len(symbols))
    return res
