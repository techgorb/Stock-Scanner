"""What moved the market (and single stocks) in the past, and what happened next.

Market: every big S&P 500 day of the last ~2 years, the day's headlines (GDELT news archive, free, no key),
an automatic cause label (Fed, inflation/jobs data, tariffs/trade, government/politics, war/geopolitics,
earnings/CEO, oil, banking, AI/tech), the sector winners/losers, and whether the move continued or reversed.
Lessons are then aggregated per cause, plus the typical reaction on scheduled Fed / CPI / jobs days.

Stock: the biggest daily moves of the last year with that day's company news (Finnhub), the cause, and
the drift over the following week / month. Used by "Analyze a stock"."""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from . import http
from .breadth import US_SECTORS
from .config import CACHE_DIR, DATA_DIR, FINNHUB_KEY

log = logging.getLogger(__name__)
OUT = DATA_DIR / "event_history.json"
NEWS_CACHE = CACHE_DIR / "gdelt"
NEWS_CACHE.mkdir(parents=True, exist_ok=True)

MARKET_CAUSES = [
    ("Fed / interest rates", r"\bfed\b|federal reserve|powell|fomc|rate cut|rate hike|interest rates?|central bank|bond yields?|treasury yields?"),
    ("Inflation / jobs data", r"\bcpi\b|inflation|consumer prices|jobs report|payrolls|unemployment|jobless|\bpce\b|retail sales|\bgdp\b"),
    ("Tariffs / trade", r"tariff|trade war|trade deal|import dut|export (ban|control)|trade talks"),
    ("Government / politics", r"white house|president|congress|senate|shutdown|debt ceiling|election|executive order|regulat|antitrust|stimulus|budget|tax (cut|bill|plan)"),
    ("War / geopolitics", r"\bwar\b|missile|military|attack|invasion|ceasefire|israel|iran|russia|ukraine|taiwan|sanction|middle east|strike on"),
    ("Earnings / CEO news", r"earnings (beat|miss|season|report)|quarterly results|cuts? guidance|raises? guidance|\bceo\b|chief executive|profit warning"),
    ("Oil / energy", r"\boil\b|crude|opec|gasoline|natural gas"),
    ("Banking / credit stress", r"bank (run|failure|collapse)|banking crisis|credit (crunch|crisis)|default|bankrupt|regional banks?"),
    ("AI / tech", r"\bai (stocks|trade|bubble|spending|sell-?off|rally)|artificial intelligence|chip stocks|semiconductor|data cent|tech (stocks|sell-?off|rally|rout)"),
    ("IPO / big listing", r"\bipo\b|trading debut|goes public|listing"),
    ("China economy", r"china'?s economy|chinese (economy|stocks)|yuan|beijing stimulus|property crisis|evergrande"),
]
STOCK_CAUSES = [
    ("Earnings / guidance", r"earnings|results|quarter|revenue|profit|eps|guidance|forecast|outlook|beat|miss"),
    ("CEO / management comments", r"\bceo\b|chief executive|founder|cfo|management|said in an interview|told investors|conference|keynote|investor day|remarks|speech"),
    ("Government / regulation / policy", r"government|regulat|fda|approval|ftc|doj|antitrust|tariff|sanction|white house|president|congress|ban|subsid|contract award|department of"),
    ("Analyst rating change", r"upgrade|downgrade|price target|initiat|rating|overweight|underweight|outperform"),
    ("Deal / product / contract", r"acqui|merger|deal|partnership|contract|launch|unveil|agreement|order|buyout|takeover"),
    ("Lawsuit / investigation", r"lawsuit|sued|probe|investigation|subpoena|fraud|settlement|class action"),
    ("Share offering / dilution", r"offering|dilut|private placement|convertible|at-the-market"),
    ("Short-seller / accounting", r"short[- ]seller|short report|accounting|restat"),
]


def classify(titles: list[str], table) -> list[str]:
    # headlines that are about the market as a whole count three times
    broad = [t for t in titles if re.search(r"stock market|wall street|s&p 500|dow|nasdaq|stocks (fall|rise|slide|jump|tumble|rally|sink|surge|end)|futures", t, re.I)]
    text = " | ".join(titles + broad * 2).lower()
    hits = [(name, len(re.findall(pat, text))) for name, pat in table]
    hits = [h for h in hits if h[1] > 0]
    hits.sort(key=lambda h: -h[1])
    return [h[0] for h in hits[:2]]


# ------------------------------------------------------------------ market-level news (GDELT)
_gdelt_fail = {"n": 0}


def gdelt_headlines(day: date, n: int = 12) -> list[dict]:
    cp = NEWS_CACHE / f"{day.isoformat()}.json"
    if cp.exists():
        try:
            return json.loads(cp.read_text())
        except ValueError:
            pass
    if _gdelt_fail["n"] >= 3:          # archive unreachable this run: do not keep waiting on it
        return []
    q = '("stock market" OR "wall street" OR "s&p 500" OR "dow jones" OR nasdaq) sourcelang:english'
    js = http.get("https://api.gdeltproject.org/api/v2/doc/doc",
                  {"query": q, "mode": "artlist", "maxrecords": n, "format": "json", "sort": "hybridrel",
                   "startdatetime": day.strftime("%Y%m%d") + "000000", "enddatetime": (day + timedelta(days=1)).strftime("%Y%m%d") + "060000"},
                  timeout=40, retries=2)
    arts = (js or {}).get("articles", []) if isinstance(js, dict) else []
    out, seen = [], set()
    for a in arts:
        t = (a.get("title") or "").strip()
        k = t.lower()[:60]
        if t and k not in seen:
            seen.add(k)
            out.append({"title": t[:160], "url": a.get("url"), "source": a.get("domain")})
    if js is not None:
        cp.write_text(json.dumps(out))
        _gdelt_fail["n"] = 0
    else:
        _gdelt_fail["n"] += 1
    if "api.gdeltproject.org" not in http._disabled_hosts:
        time.sleep(5.5)   # GDELT asks for at most one request every 5 seconds
    return out


MARKET_WORDS = re.compile(r"stock|market|dow|nasdaq|s&p|wall street|futures|investors|sell-?off|rally|fed\b|powell|tariff|"
                          r"inflation|jobs|yield|treasur|recession|white house|president|trump|congress|war|oil|china|"
                          r"rate cut|rate hike|earnings season|ai\b", re.I)
MEGACAPS = ["AAPL", "NVDA", "MSFT", "JPM", "AMZN", "XOM"]


def finnhub_market_headlines(day: date, n: int = 12) -> list[dict]:
    """Backup source: market-wide stories are filed under the biggest companies too (1 year of history)."""
    if not FINNHUB_KEY:
        return []
    seen, out = set(), []
    for sym in MEGACAPS:
        js = http.get("https://finnhub.io/api/v1/company-news",
                      {"symbol": sym, "from": day.isoformat(), "to": day.isoformat(), "token": FINNHUB_KEY}, ttl=365 * 86400)
        for x in js or []:
            t = (x.get("headline") or "").strip()
            k = t.lower()[:60]
            if t and k not in seen and MARKET_WORDS.search(t):
                seen.add(k)
                out.append({"title": t[:160], "url": x.get("url"), "source": x.get("source")})
        if len(out) >= n:
            break
    return out[:n]


def market_event_study(px: pd.DataFrame, days_back: int = 520, threshold: float = 0.015, max_days: int = 45) -> dict:
    """px: closes incl. SPY and sector ETFs (date index)."""
    spy = px["SPY"].dropna() if "SPY" in px else pd.Series(dtype=float)
    if len(spy) < 60:
        return {}
    r = spy.pct_change().dropna().tail(days_back)
    big = r[r.abs() >= threshold]
    big = big.reindex(big.abs().sort_values(ascending=False).index).head(max_days).sort_index()
    sect = {e: n for e, n in US_SECTORS.items() if e in px}
    rows = []
    for d, mv in big.items():
        i = spy.index.get_loc(d)
        nxt5 = float(spy.iloc[min(i + 5, len(spy) - 1)] / spy.iloc[i] - 1) if i + 1 < len(spy) else None
        nxt20 = float(spy.iloc[min(i + 20, len(spy) - 1)] / spy.iloc[i] - 1) if i + 1 < len(spy) else None
        srets = {}
        for e, n in sect.items():
            s = px[e].dropna()
            if d in s.index:
                j = s.index.get_loc(d)
                if j > 0:
                    srets[n] = float(s.iloc[j] / s.iloc[j - 1] - 1)
        heads = gdelt_headlines(d.date()) or finnhub_market_headlines(d.date())
        causes = classify([h["title"] for h in heads], MARKET_CAUSES) or ["Unclear from headlines"]
        rev5 = nxt5 is not None and np.sign(nxt5) == -np.sign(mv) and abs(nxt5) >= 0.5 * abs(mv)
        best = sorted(srets.items(), key=lambda kv: -kv[1])
        rows.append({"date": str(d.date()), "move_pct": round(mv * 100, 2), "next5_pct": None if nxt5 is None else round(nxt5 * 100, 2),
                     "next20_pct": None if nxt20 is None else round(nxt20 * 100, 2), "reversed_5d": bool(rev5),
                     "causes": causes, "headlines": heads[:4],
                     "best_sectors": [{"sector": k, "pct": round(v * 100, 1)} for k, v in best[:2]],
                     "worst_sectors": [{"sector": k, "pct": round(v * 100, 1)} for k, v in best[-2:][::-1]]})
    # lessons per cause and direction
    lessons = []
    df = pd.DataFrame(rows)
    if len(df):
        ex = df.explode("causes")
        for (cause, up), g in ex.groupby([ex["causes"], ex["move_pct"] > 0]):
            done = g[g["next5_pct"].notna()]
            lessons.append({"cause": cause, "direction": "up" if up else "down", "count": int(len(g)),
                            "avg_move_pct": round(float(g.move_pct.mean()), 2),
                            "reversed_5d": int(done.reversed_5d.sum()), "with_5d": int(len(done)),
                            "avg_next20_pct": round(float(g.next20_pct.dropna().mean()), 2) if g.next20_pct.notna().any() else None})
        lessons.sort(key=lambda x: (-x["count"], x["cause"]))
    return {"days": rows[::-1], "lessons": lessons, "threshold_pct": threshold * 100, "period_days": days_back,
            "normal_abs_move_pct": round(float(r.abs().mean() * 100), 2)}


def scheduled_event_reaction(px: pd.DataFrame, fomc: list[date]) -> list[dict]:
    """Average S&P 500 move on Fed-decision, CPI and jobs-report days vs a normal day (CPI / jobs dates approximate)."""
    spy = px["SPY"].dropna() if "SPY" in px else pd.Series(dtype=float)
    if len(spy) < 60:
        return []
    r = spy.pct_change().dropna()
    idx = set(r.index.date)

    def first_fri(y, m):
        d = date(y, m, 1)
        d += timedelta(days=(4 - d.weekday()) % 7)
        return d + timedelta(days=7) if d.day <= 2 else d

    months = sorted({(d.year, d.month) for d in idx})
    jobs = [first_fri(y, m) for y, m in months]
    cpi = [date(y, m, 1) + timedelta(days=(2 - date(y, m, 1).weekday()) % 7 + 7) for y, m in months]
    out = []
    for name, days in (("Fed rate decision (FOMC)", fomc), ("US inflation report (CPI, approx. dates)", cpi), ("US jobs report (approx. dates)", jobs)):
        sel = r[[d in set(days) for d in r.index.date]]
        if len(sel) >= 3:
            out.append({"event": name, "count": int(len(sel)), "avg_abs_move_pct": round(float(sel.abs().mean() * 100), 2),
                        "up_days": int((sel > 0).sum()), "normal_abs_move_pct": round(float(r.abs().mean() * 100), 2)})
    return out


def _lessons(rows: list[dict]) -> list[dict]:
    lessons = []
    df = pd.DataFrame(rows)
    if not len(df):
        return lessons
    ex = df.explode("causes")
    for (cause, up), g in ex.groupby([ex["causes"], ex["move_pct"] > 0]):
        done = g[g["next5_pct"].notna()]
        lessons.append({"cause": cause, "direction": "up" if up else "down", "count": int(len(g)),
                        "avg_move_pct": round(float(g.move_pct.mean()), 2),
                        "reversed_5d": int(done.reversed_5d.sum()), "with_5d": int(len(done)),
                        "avg_next20_pct": round(float(g.next20_pct.dropna().mean()), 2) if g.next20_pct.notna().any() else None})
    lessons.sort(key=lambda x: (x["cause"] == "Unclear from headlines", -x["count"], x["cause"]))
    return lessons


def relabel(res: dict) -> dict:
    for d in res.get("days", []):
        d["causes"] = classify([h["title"] for h in d.get("headlines", [])], MARKET_CAUSES) or ["Unclear from headlines"]
    res["lessons"] = _lessons(res.get("days", []))
    return res


def update(px: pd.DataFrame, fomc: list[date], force: bool = False) -> dict:
    """Refresh at most once every 6 days (past days never change; their headlines are cached)."""
    try:
        old = json.loads(OUT.read_text())
        has_news = any(d.get("headlines") for d in old.get("days", []))
        if not force and has_news and (date.today() - date.fromisoformat(old.get("updated", "2000-01-01"))).days < 6:
            old = relabel(old)
            OUT.write_text(json.dumps(old, separators=(",", ":")))
            return old
    except (OSError, ValueError):
        pass
    res = market_event_study(px)
    if not res:
        return {}
    res = relabel(res)
    res["scheduled"] = scheduled_event_reaction(px, fomc)
    res["updated"] = date.today().isoformat()
    res["source"] = "Headlines: GDELT global news archive, or market stories from Finnhub. Causes are assigned automatically from headline keywords."
    OUT.write_text(json.dumps(res, separators=(",", ":")))
    log.info("Event history: %d big market days, %d lessons", len(res["days"]), len(res["lessons"]))
    return res


# ------------------------------------------------------------------ single stock (Analyze a stock)
def _about(title: str, sym: str, name: str | None) -> bool:
    t = title.lower()
    base = sym.split(".")[0].lower()
    if re.search(rf"\b{re.escape(base)}\b", t) and len(base) >= 2:
        return True
    if name:
        words = [w for w in re.findall(r"[a-z0-9]+", name.lower()) if len(w) >= 3 and w not in
                 {"inc", "corp", "corporation", "company", "ltd", "limited", "holdings", "group", "the", "class", "plc", "trust", "common", "shares", "ordinary"}]
        if words and words[0] in t:
            return True
    return False


def stock_big_moves(sym: str, close: pd.Series, market: pd.Series | None = None, n: int = 8, name: str | None = None) -> dict:
    c = close.dropna().tail(260)
    if len(c) < 40:
        return {}
    r = c.pct_change().dropna()
    vol = float(r.std())
    mk = market.reindex(c.index).pct_change() if market is not None else None
    big = r[r.abs() >= max(2.5 * vol, 0.04)]
    big = big.reindex(big.abs().sort_values(ascending=False).index).head(n).sort_index()
    rows = []
    for d, mv in big.items():
        i = c.index.get_loc(d)
        n5 = float(c.iloc[min(i + 5, len(c) - 1)] / c.iloc[i] - 1) if i + 1 < len(c) else None
        n20 = float(c.iloc[min(i + 20, len(c) - 1)] / c.iloc[i] - 1) if i + 1 < len(c) else None
        heads = []
        if FINNHUB_KEY and not sym.endswith((".TO", ".V")):
            js = http.get("https://finnhub.io/api/v1/company-news",
                          {"symbol": sym, "from": (d - timedelta(days=1)).date().isoformat(), "to": d.date().isoformat(), "token": FINNHUB_KEY},
                          ttl=30 * 86400)
            allh = [{"title": x.get("headline", "")[:160], "url": x.get("url")} for x in (js or []) if x.get("headline")]
            heads = [h for h in allh if _about(h["title"], sym, name)][:6]      # only news actually about this company
        mkt = float(mk.loc[d]) if mk is not None and d in mk.index and pd.notna(mk.loc[d]) else None
        causes = classify([h["title"] for h in heads], STOCK_CAUSES)
        if not causes:
            causes = (["Market-wide move"] if mkt is not None and abs(mkt) > 0.015 and np.sign(mkt) == np.sign(mv)
                      else ["No headline found"])
        rows.append({"date": str(d.date()), "move_pct": round(mv * 100, 1), "market_pct": None if mkt is None else round(mkt * 100, 1),
                     "next5_pct": None if n5 is None else round(n5 * 100, 1), "next20_pct": None if n20 is None else round(n20 * 100, 1),
                     "causes": causes, "headlines": heads[:3]})
    ups = [x for x in rows if x["move_pct"] > 0 and x["next20_pct"] is not None]
    downs = [x for x in rows if x["move_pct"] < 0 and x["next20_pct"] is not None]
    summary = []
    cc = pd.Series([c for x in rows for c in x["causes"]]).value_counts()
    if len(cc):
        summary.append("Biggest drivers: " + ", ".join(f"{k} ({v})" for k, v in cc.head(3).items()) + ".")
    if ups:
        summary.append(f"After big UP days it kept rising over the next month {sum(1 for x in ups if x['next20_pct'] > 0)} of {len(ups)} times.")
    if downs:
        summary.append(f"After big DOWN days it recovered within a month {sum(1 for x in downs if x['next20_pct'] > 0)} of {len(downs)} times.")
    return {"rows": rows[::-1], "summary": " ".join(summary), "typical_daily_move_pct": round(vol * 100, 2)}
