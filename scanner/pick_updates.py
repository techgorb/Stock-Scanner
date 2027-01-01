"""Running picks: keep each pick's original "why it was picked", and write a short "Latest update" note at every price check.

The note only COMMENTS; it never changes a pick (stops and targets stay as planned). It combines:
  1. today's move vs the stock's normal daily move, split into market / sector / the company itself
  2. new headlines about the stock since it was picked, sorted into types (earnings, analyst rating, legal, deal, dilution...)
  3. exposure to today's market-moving news (war, oil, tariffs, rates, chips...) through the pick's sector and themes
  4. a plan check: distance to the stop and the target -> on plan / watch closely / near target
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from . import http
from .breadth import SECTOR_TO_ETF
from .config import DATA_DIR, FINNHUB_KEY

log = logging.getLogger(__name__)
REASONS_FILE = DATA_DIR / "pick_reasons.json"
UPDATES_FILE = DATA_DIR / "pick_updates.json"

# which sectors / themes a kind of market news usually touches (word "exposed": the direction depends on the news)
EXPOSURE = {
    "War / geopolitics": {"down": {"Travel & airlines"}, "up": {"Defence", "Oil & gas", "Energy", "Gold & silver"}},
    "Oil / energy": {"down": {"Travel & airlines"}, "up": {"Energy", "Oil & gas"}},
    "Tariffs / trade": {"down": {"Consumer Cyclical", "Industrials", "Shoppers & retail", "China stocks", "AI chips", "Technology"}, "up": set()},
    "Fed / interest rates": {"down": {"Real Estate", "Utilities", "Housing & homebuilders", "Regional banks"}, "up": set()},
    "Inflation / jobs data": {"down": {"Real Estate", "Utilities", "Housing & homebuilders"}, "up": set()},
    "AI / tech": {"down": set(), "up": {"Technology", "AI chips", "AI software", "AI data centres", "Memory & storage", "Communication Services"}},
    "Banking / credit stress": {"down": {"Financial Services", "Regional banks", "Big banks & brokers"}, "up": {"Gold & silver"}},
    "China economy": {"down": {"China stocks", "Basic Materials"}, "up": set()},
    "Government / politics": {"down": set(), "up": set()},
}


def _load(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


# ---------------------------------------------------------------- reasons kept forever
def save_reasons(out_tabs: dict, shown: set[str] | None = None) -> int:
    """Store the reason of every listed pick under its pick id (first time only: the ORIGINAL reason is kept).
    shown: ids of the picks the site still shows; everything else is forgotten after 3 weeks, so the page stays fast."""
    store = _load(REASONS_FILE, {})
    n = 0
    for tab, rows in out_tabs.items():
        for r in rows:
            key = f"{r.get('picked_on') or date.today().isoformat()}-{tab}-{r['symbol']}"
            if key in store or not r.get("reason"):
                continue
            store[key] = {"reason": r.get("reason"), "strategy_label": r.get("strategy_label") or r.get("stage"),
                          "sector": r.get("sector"), "name": r.get("name"), "warnings": (r.get("warnings") or [])[:4],
                          "history_notes": (r.get("history_notes") or [])[:2],
                          "headlines": [{"title": h.get("title"), "url": h.get("url")} for h in (r.get("headlines") or [])[:3]]}
            n += 1
    if shown is not None:
        cut = (date.today() - timedelta(days=21)).isoformat()
        store = {k: v for k, v in store.items() if k in shown or k[:10] >= cut}
    REASONS_FILE.write_text(json.dumps(store, separators=(",", ":")))
    return n


# ---------------------------------------------------------------- news
def _company_news(sym: str, since: date) -> list[dict]:
    if not FINNHUB_KEY or sym.endswith((".TO", ".V")):
        return []
    js = http.get("https://finnhub.io/api/v1/company-news",
                  {"symbol": sym, "from": since.isoformat(), "to": date.today().isoformat(), "token": FINNHUB_KEY}, ttl=6 * 3600, timeout=30) or []
    out = []
    for n in js[:40]:
        t = n.get("headline") or ""
        if t:
            out.append({"title": t, "url": n.get("url"), "date": datetime.utcfromtimestamp(n.get("datetime", 0)).date().isoformat()})
    return out


def _market_causes() -> list[str]:
    """Kinds of news driving the market today, from general market headlines."""
    if not FINNHUB_KEY:
        return []
    from .event_history import MARKET_CAUSES, classify
    js = http.get("https://finnhub.io/api/v1/news", {"category": "general", "token": FINNHUB_KEY}, ttl=2 * 3600, timeout=30) or []
    cut = datetime.utcnow() - timedelta(hours=30)
    titles = [n.get("headline") or "" for n in js if datetime.utcfromtimestamp(n.get("datetime", 0)) >= cut]
    if len(titles) < 5:
        return []
    import re
    counts = {name: sum(1 for t in titles if re.search(pat, t, re.I)) for name, pat in MARKET_CAUSES}
    return [k for k, v in sorted(counts.items(), key=lambda x: -x[1]) if v >= max(3, 0.08 * len(titles))][:3]


# ---------------------------------------------------------------- the note
def _pct(v, d=1):
    return f"{v:+.{d}f}%"


def build(hist: pd.DataFrame, quotes: dict, themes: dict | None = None) -> dict:
    reasons = _load(REASONS_FILE, {})
    themes = themes or _load(DATA_DIR / "themes.json", {})
    sym_themes = themes.get("symbol_themes") or {}
    theme_status = {t["theme"]: t["status"] for t in themes.get("themes", [])}
    causes = _market_causes()
    out = {}
    op = hist[hist.status == "open"] if len(hist) else hist
    for _, p in op.iterrows():
        sym = p.symbol
        q = quotes.get(sym) or {}
        px = q.get("price")
        if not px:
            continue
        info = reasons.get(p.id) or {}
        sector = info.get("sector")
        try:
            feat = json.loads(p.features) if isinstance(p.features, str) else {}
        except ValueError:
            feat = {}
        normal = (feat.get("atr_pct") or 0) * 100 or None
        chg = q.get("change_pct")
        bench = "XIU.TO" if sym.endswith((".TO", ".V")) else "SPY"
        mkt = (quotes.get(bench) or {}).get("change_pct")
        setf = SECTOR_TO_ETF.get(sector) if sector else None
        sec = (quotes.get(setf) or {}).get("change_pct") if setf and not sym.endswith((".TO", ".V")) else None
        parts, level = [], "ok"
        # 1) today's move
        quiet = chg is not None and abs(chg) < 0.05 and (mkt is None or abs(mkt) < 0.05)     # market closed (holiday) or no trades yet
        if chg is not None and not quiet:
            unusual = (abs(chg) >= 1.5 * normal and abs(chg) >= 2) if normal else abs(chg) >= 5
            m = f"{'Up' if chg >= 0 else 'Down'} {abs(chg):.1f}% today"
            ctx = []
            if mkt is not None:
                ctx.append(f"market {_pct(mkt)}")
            if sec is not None:
                ctx.append(f"its sector {_pct(sec)}")
            m += f" ({', '.join(ctx)})" if ctx else ""
            if unusual:
                own = chg - (sec if sec is not None else (mkt or 0))
                m += f": an unusual move (a normal day is about ±{normal:.1f}%)" if normal else ": an unusual move"
                m += ", mostly the company itself" if abs(own) >= 0.6 * abs(chg) else ", mostly the market or its sector"
                if chg < 0:
                    level = "watch"
            parts.append(m + ".")
        # 2) news since the pick
        try:
            since = max(date.fromisoformat(str(p.date)), date.today() - timedelta(days=5))
        except ValueError:
            since = date.today() - timedelta(days=5)
        from .event_history import _about
        # with hundreds of running picks the free news service (60 requests a minute) would slow every check down:
        # then news is only looked up for the proven lists and for experimental picks that moved unusually
        ask = len(op) <= 300 or p.tab in ("steady", "leaders") or level != "ok"
        news = [n for n in _company_news(sym, since) if _about(n["title"], sym, info.get("name") or getattr(p, "name", None))] if ask else []
        if news:
            from .event_history import STOCK_CAUSES, classify
            kinds = [k for k in classify([n["title"] for n in news], STOCK_CAUSES) if k != "Other"][:3]
            parts.append(f"{len(news)} new headline(s) since {since:%b %d}" + (f" ({', '.join(kinds).lower()})" if kinds else "")
                         + f": \u201c{news[0]['title'][:110]}\u201d.")
            if any(k in ("Lawsuit / investigation", "Share offering / dilution", "Short-seller / accounting") for k in kinds):
                level = "watch"
        # 3) exposure to today's market news
        groups = set(sym_themes.get(sym, [])) | ({sector} if sector else set())
        for c in causes:
            ex = EXPOSURE.get(c) or {}
            dn, up = groups & ex.get("down", set()), groups & ex.get("up", set())
            if dn:
                parts.append(f"Exposed to today's {c.lower()} news: {', '.join(sorted(dn))} stocks usually fall on news like this.")
            if up:
                parts.append(f"Exposed to today's {c.lower()} news: {', '.join(sorted(up))} stocks often gain on news like this.")
        for t in sym_themes.get(sym, []):
            st = theme_status.get(t)
            if st in ("Hot", "Cooling", "Weak"):
                parts.append(f"Its theme {t} is {st.lower()} on the theme radar.")
                break
        # 4) plan check
        if getattr(p, "exit_rule", None) == "trend":
            line = p.stop_now if pd.notna(p.stop_now) else p.stop
            away = (px / float(line) - 1) * 100 if pd.notna(line) and float(line) > 0 else None
            if away is None:
                plan = "Plan: hold as long as the uptrend lasts."
            elif away < 0:
                plan, level = f"{-away:.1f}% below its 200-day average ({float(line):.2f}): the uptrend is breaking. It is sold if the week closes below that line.", "warn"
            elif away < 3:
                plan = f"Only {away:.1f}% above its 200-day average ({float(line):.2f}): it is sold if a week closes below that line."
                level = "watch" if level == "ok" else level
            else:
                plan = f"Uptrend intact: {away:.0f}% above its 200-day average ({float(line):.2f}). Plan: hold, no fixed target."
        else:
            stop, target = float(p.stop), float(p.target)
            to_stop = (px / stop - 1) * 100
            to_tgt = (target / px - 1) * 100
            if px <= stop:
                plan, level = f"Below its stop ({stop:.2f}): the pick ends at the next check.", "warn"
            elif to_stop <= 3:
                plan, level = f"Only {to_stop:.1f}% above its stop ({stop:.2f}): watch closely; the plan says sell if it falls to the stop.", "warn"
            elif to_tgt <= 0:
                plan, level = f"At or above its target ({target:.2f}): the plan says sell.", "good"
            elif to_tgt <= 2:
                plan = f"Only {to_tgt:.1f}% below its target ({target:.2f}): the plan says sell there."
                level = "good" if level == "ok" else level
            else:
                plan = f"Plan unchanged: {to_stop:.0f}% above the stop, {to_tgt:.0f}% to the target."
        parts.append(plan)
        out[p.id] = {"symbol": sym, "text": " ".join(parts), "level": level, "price": px, "change_pct": chg,
                     "market_pct": mkt, "sector_pct": sec, "news": news[:3], "causes": causes, "time": q.get("time")}
    res = {"as_of": datetime.now().strftime("%Y-%m-%d %H:%M"), "market_causes": causes, "updates": out}
    UPDATES_FILE.write_text(json.dumps(res, separators=(",", ":"), default=str))
    log.info("Pick updates: %d notes (%d to watch)", len(out), sum(1 for v in out.values() if v["level"] in ("watch", "warn")))
    return res
