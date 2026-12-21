"""Theme radar: spot investment themes (AI chips, nuclear power, GLP-1, quantum, gold...) as they heat up or cool down.

Two signals per theme, refreshed by the daily price check:
  1. Price: an equal-weight basket of the theme's stocks vs the S&P 500 - 1-month and 3-month relative strength,
     how many of them are above their 50-day average, and whether the move is speeding up.
  2. News buzz (Finnhub): how many recent headlines about the basket's stocks mention the theme's words,
     last 2 weeks vs the 6 weeks before. A theme that is suddenly talked about much more is "getting attention".

Status: Emerging (starting to move and to be talked about - an early warning, no proven edge) / Hot (leading - in testing
leaders tended to keep leading over the next month) / Cooling (was leading,
now lagging) / Weak / Quiet. Every day's status is stored so the radar's own calls can be checked later, and the
price part is replayed since 2020 to test how each status did over the following month.

The radar does NOT change pick scores yet: it is shown as context until its own track record proves it helps."""
from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from . import http
from .config import DATA_DIR, FINNHUB_KEY

log = logging.getLogger(__name__)
OUT = DATA_DIR / "themes.json"
VERSION = 2            # bump when the radar's logic changes so a fresh file is rebuilt at once

THEMES = [
    ("AI chips", r"\bai\b|artificial intelligence|gpu|ai chip|accelerator|\bhbm\b|nvidia|blackwell", ["NVDA", "AMD", "AVGO", "TSM", "MRVL", "ARM", "SMH"]),
    ("AI data centres", r"data cent|hyperscal|liquid cooling|ai infrastructure|ai server|networking", ["VRT", "ETN", "ANET", "DELL", "SMCI", "CRWV"]),
    ("AI power & nuclear", r"nuclear|uranium|small modular|reactor|power demand|electricity demand|power grid", ["VST", "CEG", "TLN", "OKLO", "SMR", "CCJ", "URA"]),
    ("AI software", r"ai agent|copilot|generative ai|\bai\b|software|saas", ["PLTR", "NOW", "SNOW", "CRM", "ADBE", "IGV"]),
    ("Memory & storage", r"memory|dram|nand|\bhbm\b|storage|flash", ["MU", "WDC", "STX", "SNDK"]),
    ("Quantum computing", r"quantum|qubit", ["IONQ", "RGTI", "QBTS", "QUBT"]),
    ("Cybersecurity", r"cyber|hack|breach|ransomware|security", ["CRWD", "PANW", "ZS", "FTNT", "NET", "CIBR"]),
    ("Weight-loss drugs (GLP-1)", r"glp-?1|obesity|weight[- ]loss|ozempic|wegovy|zepbound|mounjaro|orforglipron", ["LLY", "NVO", "VKTX", "HIMS"]),
    ("Biotech", r"fda|clinical trial|phase 3|phase iii|approval|biotech|drug", ["XBI", "IBB", "VRTX", "REGN", "ALNY"]),
    ("Crypto", r"bitcoin|crypto|ethereum|stablecoin|blockchain|\betf inflow", ["COIN", "MSTR", "HOOD", "IBIT", "MARA"]),
    ("Defence", r"defen[cs]e|pentagon|military|missile|nato|weapons|munitions", ["LMT", "NOC", "RTX", "GD", "KTOS", "ITA"]),
    ("Space & drones", r"space|satellite|rocket|launch|drone|evtol|air taxi", ["RKLB", "ASTS", "LUNR", "JOBY", "ACHR"]),
    ("Robotics & automation", r"robot|humanoid|automation|surgical system", ["ISRG", "ROK", "SYM", "TER", "BOTZ"]),
    ("Gold & silver", r"\bgold\b|silver|precious metal|bullion", ["GLD", "SLV", "NEM", "AEM", "GDX", "WPM"]),
    ("Rare earths & critical minerals", r"rare earth|critical mineral|lithium|magnet|antimony|uranium", ["MP", "USAR", "UUUU", "ALB"]),
    ("Oil & gas", r"\boil\b|crude|opec|natural gas|\blng\b|drilling", ["XLE", "XOM", "CVX", "COP", "CNQ.TO", "SU.TO"]),
    ("Solar & clean energy", r"solar|clean energy|renewable|wind|tax credit|inflation reduction act", ["FSLR", "ENPH", "NEE", "RUN", "TAN"]),
    ("EVs & self-driving", r"electric vehicle|\bevs?\b|robotaxi|autonomous|self-driving|battery", ["TSLA", "RIVN", "LCID", "UBER"]),
    ("Big banks & brokers", r"investment banking|trading revenue|dealmaking|\bipo|bank earnings|net interest", ["JPM", "GS", "MS", "SCHW", "XLF"]),
    ("Regional banks", r"regional bank|deposits?|loan loss|credit quality|commercial real estate", ["KRE", "ZION", "WAL", "CFG", "KEY"]),
    ("Housing & homebuilders", r"mortgage|housing|home sales|homebuilder|home prices", ["XHB", "DHI", "LEN", "TOL", "PHM"]),
    ("China stocks", r"china|chinese|beijing|stimulus|hong kong", ["KWEB", "BABA", "PDD", "JD", "BIDU"]),
    ("Consumer staples (FMCG)", r"consumer staples|grocery|packaged food|household|snack|beverage|price increases", ["XLP", "PG", "KO", "PEP", "WMT", "COST"]),
    ("Shoppers & retail", r"consumer spending|retail sales|holiday sales|shoppers|tariff", ["XRT", "AMZN", "TGT", "TJX", "NKE"]),
    ("Travel & airlines", r"airline|travel|bookings|flights|cruise", ["JETS", "DAL", "UAL", "BKNG", "RCL"]),
    ("Canadian banks", r"bank|dividend|mortgage", ["RY.TO", "TD.TO", "BMO.TO", "BNS.TO", "CM.TO"]),
    ("Cannabis", r"cannabis|marijuana|reschedul", ["TLRY", "CGC", "MSOS"]),
]


def _basket_stats(C: pd.DataFrame, syms: list[str], spy: pd.Series) -> pd.DataFrame | None:
    s = [x for x in syms if x in C.columns and C[x].notna().sum() > 80]
    if len(s) < 2:
        return None
    px = C[s].ffill()
    r21, r63 = px / px.shift(21) - 1, px / px.shift(63) - 1
    s21, s63 = spy / spy.shift(21) - 1, spy / spy.shift(63) - 1
    d = pd.DataFrame({"rs21": r21.median(axis=1) - s21, "rs63": r63.median(axis=1) - s63,
                      "breadth": (px > px.rolling(50).mean()).where(px.notna()).mean(axis=1)})
    d["accel"] = d.rs21 - d.rs63 / 3
    d["index"] = (1 + px.pct_change(fill_method=None).mean(axis=1).fillna(0)).cumprod() * 100
    d["fwd20_vs_spy"] = (d["index"].shift(-20) / d["index"] - 1) - (spy.shift(-20) / spy - 1)
    return d


def price_status(rs21, rs63, breadth, accel) -> str:
    if any(pd.isna(x) for x in (rs21, rs63, breadth)):
        return "Quiet"
    if rs63 > 0.05 and rs21 > 0 and breadth >= 0.6:
        return "Hot"
    if rs21 > 0.05 and rs63 < -0.05:
        return "Rebounding"          # bouncing inside a downtrend (the "bear-market rally" trap from the 5-year history)
    if rs21 > 0.03 and accel > 0.02 and -0.05 <= rs63 <= 0.10 and breadth >= 0.5:
        return "Emerging"
    if rs63 > 0.05 and rs21 < -0.03:
        return "Cooling"
    if rs63 < -0.05 and rs21 < 0:
        return "Weak"
    return "Quiet"


def _window(sym: str, start: date, end: date) -> tuple[list, float]:
    """Headlines for one stock between two dates, and how many days they really cover (Finnhub cuts off busy stocks)."""
    js = http.get("https://finnhub.io/api/v1/company-news",
                  {"symbol": sym, "from": start.isoformat(), "to": end.isoformat(), "token": FINNHUB_KEY}, ttl=20 * 3600, timeout=30) or []
    items = [(datetime.utcfromtimestamp(n.get("datetime", 0)).date(), n.get("headline") or "", n.get("url")) for n in js if n.get("headline")]
    if not items:
        return [], float((end - start).days + 1)
    oldest = min(d for d, _, _ in items)
    span = (end - start).days + 1
    cut = len(items) >= 50 and (oldest - start).days > 2      # many items and nothing from the early days = cut off
    covered = (end - oldest).days + 1 if cut else span
    return items, float(max(covered, 1))


def buzz(syms: list[str], pattern: str) -> dict:
    """How often the basket's news mentions the theme: headlines per day in the last 14 days vs the 42 days before,
    each window fetched separately and adjusted for the days it really covers."""
    if not FINNHUB_KEY:
        return {}
    rx = re.compile(pattern, re.I)
    today = date.today()
    rate_recent = rate_before = 0.0
    recent = earlier = 0
    examples, seen, any_news = [], set(), False
    for s in [x for x in syms if not x.endswith((".TO", ".V"))][:4]:
        for (a, b), is_recent in (((today - timedelta(days=13), today), True), ((today - timedelta(days=55), today - timedelta(days=14)), False)):
            items, days = _window(s, a, b)
            any_news |= bool(items)
            hits = 0
            for d, t, u in items:
                if t in seen or not rx.search(t):
                    continue
                seen.add(t)
                hits += 1
                if is_recent and len(examples) < 3:
                    examples.append({"title": t, "url": u, "date": d.isoformat()})
            if is_recent:
                recent += hits
                rate_recent += hits / days
            else:
                earlier += hits
                rate_before += hits / days
    if not any_news:
        return {}
    ratio = (rate_recent * 7 + 1) / (rate_before * 7 + 1)          # per week, smoothed
    return {"recent_14d": recent, "before_42d": earlier, "per_week_recent": round(rate_recent * 7, 1), "per_week_before": round(rate_before * 7, 1),
            "ratio": round(ratio, 2), "examples": examples,
            "level": "surging" if ratio >= 1.8 and recent >= 6 else "rising" if ratio >= 1.3 else "fading" if ratio <= 0.7 else "steady"}


def market_mentions() -> dict:
    """How often each theme shows up in today's general market headlines (one Finnhub call)."""
    if not FINNHUB_KEY:
        return {}
    js = http.get("https://finnhub.io/api/v1/news", {"category": "general", "token": FINNHUB_KEY}, ttl=3 * 3600, timeout=30) or []
    titles = [(n.get("headline") or "") + " " + (n.get("summary") or "")[:200] for n in js]
    return {name: sum(1 for t in titles if re.search(pat, t, re.I)) for name, pat, _ in THEMES} if titles else {}


def run() -> dict:
    from .prices import _download, to_panel
    syms = sorted({s for _, _, b in THEMES for s in b} | {"SPY"})
    long = _download(syms, start="2020-01-01", chunk=80)
    if long.empty:
        log.warning("Theme radar: no prices")
        return {}
    C = to_panel(long)["Close"]
    spy = C["SPY"]
    mm = market_mentions()
    old = {}
    try:
        old = json.loads(OUT.read_text())
    except (OSError, ValueError):
        pass
    rows, samples = [], []
    for name, pat, basket in THEMES:
        st = _basket_stats(C, basket, spy)
        if st is None:
            continue
        last = st.dropna(subset=["rs21", "rs63"]).iloc[-1]
        status = price_status(last.rs21, last.rs63, last.breadth, last.accel)
        bz = buzz(basket, pat)
        # news can upgrade a quiet theme to "getting attention", or confirm an emerging one
        attention = bz.get("level") in ("surging", "rising")
        if status == "Quiet" and bz.get("level") == "surging" and last.rs21 > 0 and last.rs63 >= -0.05:
            status = "Emerging"
        # history of this theme's status (weekly samples since 2020) for the 6-year test
        full = st.dropna(subset=["rs21", "rs63", "breadth"])
        sts = pd.Series([price_status(a, b, c, d) for a, b, c, d in zip(full.rs21, full.rs63, full.breadth, full.accel)], index=full.index)
        smp = pd.DataFrame({"status": sts, "fwd": full.fwd20_vs_spy}).iloc[::5].dropna()
        smp["theme"] = name
        samples.append(smp)
        since = None
        if status in ("Emerging", "Hot"):
            run_start = sts[sts.isin(["Emerging", "Hot"])]
            brk = sts[~sts.isin(["Emerging", "Hot"])]
            first = run_start[run_start.index > brk.index[-1]].index[0] if len(brk) and len(run_start[run_start.index > brk.index[-1]]) else (run_start.index[0] if len(run_start) else None)
            if first is not None:
                since = {"date": str(first.date()), "basket_pct": round(float(st["index"].iloc[-1] / st["index"].loc[first] - 1) * 100, 1),
                         "spy_pct": round(float(spy.iloc[-1] / spy.loc[first] - 1) * 100, 1)}
        members = []
        for s in basket:
            if s in C and C[s].notna().sum() > 63:
                p = C[s].dropna()
                members.append({"symbol": s, "ret_1m_pct": round(float(p.iloc[-1] / p.iloc[-22] - 1) * 100, 1),
                                "ret_3m_pct": round(float(p.iloc[-1] / p.iloc[-64] - 1) * 100, 1)})
        rows.append({"theme": name, "status": status, "rs_1m_pct": round(float(last.rs21) * 100, 1), "rs_3m_pct": round(float(last.rs63) * 100, 1),
                     "breadth_pct": round(float(last.breadth) * 100), "speeding_up": bool(last.accel > 0.02), "buzz": bz,
                     "attention": attention, "market_headlines": mm.get(name), "since": since, "members": members,
                     "hot_weeks": int((smp.status == "Hot").sum()),
                     "hot_avg_next20_vs_spy_pct": round(float(smp.fwd[smp.status == "Hot"].mean()) * 100, 1) if (smp.status == "Hot").any() else None,
                     "note": _note(name, status, last, bz)})
    order = {"Hot": 0, "Emerging": 1, "Rebounding": 2, "Cooling": 3, "Quiet": 4, "Weak": 5}
    rows.sort(key=lambda r: (order[r["status"]], -r["rs_1m_pct"]))
    hist_log = [h for h in old.get("history", []) if h.get("date") != str(date.today())]
    hist_log.append({"date": str(date.today()), "status": {r["theme"]: r["status"] for r in rows}})
    res = {"updated": datetime.now().strftime("%Y-%m-%d %H:%M"), "version": VERSION, "themes": rows,
           "test": _test(samples),
           "symbol_themes": {s: [n for n, _, b in THEMES if s in b] for s in syms if s != "SPY"},
           "history": hist_log[-400:]}
    OUT.write_text(json.dumps(res, indent=1, default=str))
    log.info("Theme radar: %s", ", ".join(f"{r['theme']}={r['status']}" for r in rows[:8]))
    return res


def _test(samples: list[pd.DataFrame]) -> dict:
    """6-year test: after each status, how did the theme's basket do vs the S&P 500 over the next 20 trading days?"""
    if not samples:
        return {}
    D = pd.concat(samples)
    base = float(D.fwd.mean())
    out = {"base_next20_vs_spy_pct": round(base * 100, 2), "n": int(len(D)), "from": str(D.index.min().date()),
           "note": "Weekly samples since 2020 across all themes. The themes were chosen knowing which became big, which flatters "
                   "every number - so compare each status with the average theme ('base'), not with zero.", "by_status": {}}
    for k, g in D.groupby("status"):
        by_year = g.groupby(g.index.year).fwd.mean()
        out["by_status"][k] = {"n": int(len(g)), "next20_vs_spy_pct": round(float(g.fwd.mean()) * 100, 2),
                               "edge_vs_base_pct": round(float(g.fwd.mean() - base) * 100, 2), "beat_spy_pct": round(100 * float((g.fwd > 0).mean())),
                               "years_better_than_base": f"{int((by_year > D.groupby(D.index.year).fwd.mean().reindex(by_year.index)).sum())} of {len(by_year)}"}
    return out


def _note(name, status, last, bz) -> str:
    b = ""
    if bz.get("level") in ("surging", "rising"):
        b = f" News about it is {bz['level']} (about {bz['per_week_recent']:.0f} theme headlines a week lately vs {bz['per_week_before']:.0f} before)."
    elif bz.get("level") == "fading":
        b = " News attention is fading."
    txt = {"Emerging": f"{name} stocks are starting to beat the market ({last.rs21 * 100:+.1f}% vs S&P 500 in a month) and the move is speeding up, but it is not stretched yet.",
           "Hot": f"{name} is one of the market's leading themes ({last.rs63 * 100:+.1f}% vs S&P 500 over 3 months; {last.breadth * 100:.0f}% of its stocks in uptrends).",
           "Rebounding": f"{name} jumped in the last month ({last.rs21 * 100:+.1f}% vs S&P 500) but is still down over 3 months ({last.rs63 * 100:+.1f}%): a bounce inside a downtrend until it holds.",
           "Cooling": f"{name} led over 3 months but has lagged in the last month ({last.rs21 * 100:+.1f}%): leadership may be fading.",
           "Weak": f"{name} is lagging the market ({last.rs63 * 100:+.1f}% vs S&P 500 over 3 months).",
           "Quiet": f"{name} is moving roughly with the market."}[status]
    return txt + b
