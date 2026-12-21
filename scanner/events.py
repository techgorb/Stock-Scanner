"""Event & sentiment layer: earnings calendar, news (sentiment + drop-cause labels), insider buying,
FINRA short volume, options put/call. Every function degrades gracefully when a source is missing."""
from __future__ import annotations

import io
import logging
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from . import http
from .config import ALPHAVANTAGE_KEY, FINNHUB_KEY
from .fundamentals import sec_cik

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------- earnings calendar
def earnings_calendar(days: int = 100) -> dict[str, str]:
    """symbol -> next earnings date (ISO). One bulk call (Finnhub, else Alpha Vantage)."""
    out: dict[str, str] = {}
    today = date.today()
    if FINNHUB_KEY:
        # the free calendar truncates long ranges, so ask two weeks at a time
        for k in range(0, days, 14):
            a, b = today + timedelta(days=k), today + timedelta(days=min(k + 13, days))
            js = http.get("https://finnhub.io/api/v1/calendar/earnings",
                          {"from": a.isoformat(), "to": b.isoformat(), "token": FINNHUB_KEY}, ttl=12 * 3600, timeout=60)
            for e in (js or {}).get("earningsCalendar", []):
                s = (e.get("symbol") or "").replace(".", "-")
                if s and e.get("date") and (s not in out or e["date"] < out[s]):
                    out[s] = e["date"]
    if ALPHAVANTAGE_KEY:   # full 3-month list in one call: fills what Finnhub missed
        txt = http.get("https://www.alphavantage.co/query",
                       {"function": "EARNINGS_CALENDAR", "horizon": "3month", "apikey": ALPHAVANTAGE_KEY},
                       as_json=False, ttl=24 * 3600, timeout=60)
        if txt and txt.startswith("symbol"):
            df = pd.read_csv(io.StringIO(txt))
            for r in df.itertuples():
                s = str(r.symbol).replace(".", "-")
                if s not in out or r.reportDate < out[s]:
                    out[s] = r.reportDate
    log.info("Earnings calendar: %d upcoming reports", len(out))
    return out


def recent_reporters(days: int = 21) -> dict[str, str]:
    """symbol -> date of an earnings report in the last `days` days (one bulk call)."""
    out: dict[str, str] = {}
    if not FINNHUB_KEY:
        return out
    today = date.today()
    js = http.get("https://finnhub.io/api/v1/calendar/earnings",
                  {"from": (today - timedelta(days=days)).isoformat(), "to": today.isoformat(), "token": FINNHUB_KEY},
                  ttl=12 * 3600, timeout=60)
    for e in (js or {}).get("earningsCalendar", []):
        s = (e.get("symbol") or "").replace(".", "-")
        if s and e.get("date"):
            out[s] = max(out.get(s, ""), e["date"])
    log.info("Recent earnings reports: %d companies in the last %d days", len(out), days)
    return out


# --------------------------------------------------------------------------- news
POS = set("beat beats beating surge surges soar soars record upgrade upgraded raises raised outperform strong growth "
          "profit wins win approval approved partnership buyback expands expansion bullish rally jumps gains tops "
          "exceeds accelerat breakthrough contract award".split())
NEG = set("miss misses missed plunge plunges plummet falls fall drop drops slump downgrade downgraded cut cuts lowers "
          "lowered weak warning warns lawsuit sued probe investigation fraud recall bankruptcy default delay delayed "
          "loss losses offering dilution resign resigns halt halted bearish layoffs subpoena restatement short-seller "
          "disappoint disappointing guidance-cut".split())
CAUSES = [
    ("earnings miss / weak guidance", r"miss(es|ed)? (estimates|expectations)|weak (guidance|outlook)|(cuts?|lowers?|slashes) (guidance|outlook|forecast)|disappointing (results|quarter)|revenue (fell|declin)"),
    ("share offering / dilution", r"(public |secondary |stock |share )offering|prices? offering|at-the-market|dilut|private placement|convertible notes"),
    ("lawsuit / investigation", r"lawsuit|class action|sued|investigation|probe|subpoena|sec charges|doj|fraud"),
    ("analyst downgrade", r"downgrad"),
    ("regulatory / FDA setback", r"fda (rejects|declines)|complete response letter|crl|clinical hold|trial (fails|failed|misses)|recall"),
    ("management change", r"ceo (resigns|steps down|departs|exits)|cfo (resigns|steps down|departs)"),
    ("short-seller report", r"short[- ]seller|short report"),
    ("index deletion / rebalancing", r"(removed|dropped|deleted) from (the )?(s&p|index|russell|tsx)|index rebalanc|rebalancing"),
    ("tax-loss selling", r"tax[- ]loss"),
    ("sector / macro selloff", r"(sector|market|stocks?) (sell-?off|slump|rout)|tariff|rate (hike|fears)|recession|china (slow|tension)"),
]


def _sentiment(headlines: list[str]) -> float:
    if not headlines:
        return 0.0
    sc = []
    for h in headlines:
        words = re.findall(r"[a-z\-]+", h.lower())
        p = sum(any(w.startswith(x) for x in POS) for w in words)
        n = sum(any(w.startswith(x) for x in NEG) for w in words)
        if p or n:
            sc.append((p - n) / (p + n))
    return float(np.mean(sc)) if sc else 0.0


def classify_cause(headlines: list[str]) -> list[str]:
    text = " | ".join(headlines).lower()
    return [name for name, pat in CAUSES if re.search(pat, text)]


def news(sym: str, days: int = 10, use_finnhub: bool = True) -> dict:
    heads: list[dict] = []
    if use_finnhub and FINNHUB_KEY and not sym.endswith((".TO", ".V")):
        js = http.get("https://finnhub.io/api/v1/company-news",
                      {"symbol": sym, "from": (date.today() - timedelta(days=days)).isoformat(), "to": date.today().isoformat(),
                       "token": FINNHUB_KEY}, ttl=6 * 3600)
        for n in (js or [])[:30]:
            heads.append({"title": n.get("headline", ""), "url": n.get("url"),
                          "date": datetime.utcfromtimestamp(n.get("datetime", 0)).date().isoformat()})
    if not heads:
        try:
            import yfinance as yf
            for n in (yf.Ticker(sym).news or [])[:20]:
                c = n.get("content", n)
                title = c.get("title") or ""
                url = (c.get("canonicalUrl") or {}).get("url") if isinstance(c.get("canonicalUrl"), dict) else c.get("link")
                pub = c.get("pubDate") or ""
                heads.append({"title": title, "url": url, "date": str(pub)[:10]})
        except Exception:
            pass
    titles = [h["title"] for h in heads if h["title"]]
    return {"sentiment": round(_sentiment(titles), 3), "n_news": len(titles), "causes": classify_cause(titles),
            "headlines": heads[:5]}


# --------------------------------------------------------------------------- insiders
def insider_activity(sym: str, use_finnhub: bool = True) -> dict:
    """Net insider open-market purchases over ~90 days."""
    if use_finnhub and FINNHUB_KEY and not sym.endswith((".TO", ".V")):
        js = http.get("https://finnhub.io/api/v1/stock/insider-transactions", {"symbol": sym, "token": FINNHUB_KEY}, ttl=86400)
        if js and js.get("data") is not None:
            cutoff = (date.today() - timedelta(days=90)).isoformat()
            buys = [d for d in js["data"] if d.get("transactionCode") == "P" and d.get("transactionDate", "") >= cutoff]
            sells = [d for d in js["data"] if d.get("transactionCode") == "S" and d.get("transactionDate", "") >= cutoff]
            bv = sum(abs(d.get("change", 0)) * (d.get("transactionPrice") or 0) for d in buys)
            sv = sum(abs(d.get("change", 0)) * (d.get("transactionPrice") or 0) for d in sells)
            recent = [d for d in buys if d.get("transactionDate", "") >= (date.today() - timedelta(days=15)).isoformat()]
            return {"insider_buys": len({d.get("name") for d in buys}), "insider_buy_value": bv, "insider_sell_value": sv,
                    "insider_recent_buy": bool(recent), "insider_source": "finnhub"}
    return _sec_form4(sym)


def _sec_form4(sym: str, max_docs: int = 8) -> dict:
    hdr = http.sec_headers()
    cik = sec_cik(sym) if hdr else None
    if not cik:
        return {}
    sub = http.get(f"https://data.sec.gov/submissions/CIK{cik}.json", headers=hdr, ttl=86400)
    if not sub:
        return {}
    rec = sub.get("filings", {}).get("recent", {})
    cutoff = (date.today() - timedelta(days=90)).isoformat()
    rows = [(f, d, a, p) for f, d, a, p in zip(rec.get("form", []), rec.get("filingDate", []),
                                                 rec.get("accessionNumber", []), rec.get("primaryDocument", []))
            if f == "4" and d >= cutoff]
    buyers, bv, sv, recent = set(), 0.0, 0.0, False
    for f, d, acc, doc in rows[:max_docs]:
        doc = doc.split("/")[-1]
        url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{doc}"
        xml = http.get(url, headers=hdr, as_json=False, ttl=30 * 86400)
        if not xml or "<ownershipDocument" not in xml:
            continue
        try:
            root = ET.fromstring(xml[xml.index("<ownershipDocument"):xml.rindex("</ownershipDocument>") + 20])
        except (ET.ParseError, ValueError):
            continue
        owner = root.findtext(".//rptOwnerName") or "?"
        for t in root.iter("nonDerivativeTransaction"):
            code = t.findtext(".//transactionCode")
            sh = float(t.findtext(".//transactionShares/value") or 0)
            px = float(t.findtext(".//transactionPricePerShare/value") or 0)
            if code == "P":
                buyers.add(owner)
                bv += sh * px
                recent |= d >= (date.today() - timedelta(days=15)).isoformat()
            elif code == "S":
                sv += sh * px
    return {"insider_buys": len(buyers), "insider_buy_value": bv, "insider_sell_value": sv,
            "insider_recent_buy": recent, "insider_filings_90d": len(rows), "insider_source": "sec"}


# --------------------------------------------------------------------------- FINRA short volume
def finra_short_volume(days: int = 20) -> pd.DataFrame:
    """Daily short-sale volume ratio for all US symbols (FINRA Reg SHO consolidated file)."""
    frames = []
    d = date.today()
    tries = 0
    while len(frames) < days and tries < days * 2:
        tries += 1
        d -= timedelta(days=1)
        if d.weekday() >= 5:
            continue
        txt = http.get(f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{d:%Y%m%d}.txt", as_json=False,
                       ttl=30 * 86400, retries=1, timeout=30)
        if not txt or "ShortVolume" not in txt:
            if tries > 4 and not frames:
                break
            continue
        df = pd.read_csv(io.StringIO(txt), sep="|")
        df = df[pd.to_numeric(df["Date"], errors="coerce").notna()]
        df["date"] = d
        frames.append(df[["date", "Symbol", "ShortVolume", "TotalVolume"]])
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames)
    df["ratio"] = df.ShortVolume / df.TotalVolume.replace(0, np.nan)
    df["Symbol"] = df.Symbol.str.replace(".", "-", regex=False)
    g = df.sort_values("date").groupby("Symbol")["ratio"]
    out = pd.DataFrame({"short_vol_5d": g.apply(lambda s: s.tail(5).mean()), "short_vol_20d": g.mean()})
    out["short_vol_trend"] = out.short_vol_5d - out.short_vol_20d
    log.info("FINRA short volume: %d symbols, %d days", len(out), len(frames))
    return out


# --------------------------------------------------------------------------- options
def put_call(sym: str) -> dict:
    try:
        import yfinance as yf
        t = yf.Ticker(sym)
        exps = t.options
        if not exps:
            return {}
        ch = t.option_chain(exps[0])
        pv, cv = ch.puts["volume"].fillna(0).sum(), ch.calls["volume"].fillna(0).sum()
        po, co = ch.puts["openInterest"].fillna(0).sum(), ch.calls["openInterest"].fillna(0).sum()
        return {"put_call_vol": float(pv / cv) if cv else None, "put_call_oi": float(po / co) if co else None}
    except Exception:
        return {}


def gather(symbols: list[str], with_options: list[str] | None = None, workers: int = 4,
           finnhub_top: int = 150) -> dict[str, dict]:
    """News + insiders for each candidate. Finnhub (60 calls/min on the free plan) is used for the top
    `finnhub_top` names; the rest use Yahoo news and SEC Form 4 filings."""
    with_options = set(with_options or [])
    fh = set(symbols[:finnhub_top])

    def job(s):
        r = {}
        r.update(news(s, use_finnhub=s in fh))
        r.update(insider_activity(s, use_finnhub=s in fh))
        if s in with_options:
            r.update(put_call(s))
        return s, r

    out = {}
    with ThreadPoolExecutor(workers) as ex:
        for s, r in ex.map(job, symbols):
            out[s] = r
    return out
