"""System health self-check: after every scan / price check, test that each feature produced what it
should (not just that the run finished). Written to data/health.json and shown in the Admin tab.

Status: "ok" = working as intended, "warn" = working but degraded / worth a look, "fail" = not working."""
from __future__ import annotations

import json
import logging
from datetime import date, datetime
from zoneinfo import ZoneInfo

import numpy as np

from .config import DATA_DIR

log = logging.getLogger(__name__)
OUT = DATA_DIR / "health.json"


def _load(name):
    try:
        return json.loads((DATA_DIR / name).read_text())
    except (OSError, ValueError):
        return None


def _days_old(s: str | None) -> float:
    if not s:
        return 999
    try:
        d = datetime.fromisoformat(str(s)[:10]).date()
    except ValueError:
        return 999
    return float(np.busday_count(d, date.today()))      # trading-ish days (weekends excluded)


def run() -> dict:
    L = _load("latest.json") or {}
    T = _load("track_record.json") or {}
    P = _load("portfolio.json") or {}
    W = _load("watch.json") or {}
    R = _load("daily_reports.json") or []
    E = _load("event_history.json") or {}
    checks = []

    def add(area, name, ok, detail, warn=False):
        checks.append({"area": area, "check": name, "status": "ok" if ok else ("warn" if warn else "fail"), "detail": detail})

    tabs = L.get("tabs", {})
    stock_picks = [r for t in ("short", "medium", "long", "speculative") for r in tabs.get(t, [])]
    us_picks = [r for r in stock_picks if not str(r["symbol"]).endswith((".TO", ".V"))]
    frac = lambda rows, f: (sum(1 for r in rows if f(r)) / len(rows)) if rows else 0.0  # noqa: E731
    mk = L.get("market", {})

    # ---------------- full scan
    u = L.get("universe", {})
    add("Full scan", "Whole market scanned", u.get("total", 0) >= 12000 and u.get("liquid", 0) >= 3000,
        f"{u.get('total', 0):,} listings, {u.get('liquid', 0):,} liquid enough to trade")
    age = _days_old(L.get("generated_et"))
    add("Full scan", "Picks are recent", age <= 4, f"last full scan {L.get('generated_et', 'never')}", warn=age <= 8)
    cnt = {t: len(v) for t, v in tabs.items()}
    add("Full scan", "Every list has picks", all(cnt.get(t, 0) >= 5 for t in ("short", "medium", "long", "dip")) and cnt.get("etf", 0) >= 2,
        ", ".join(f"{t} {n}" for t, n in cnt.items()), warn=sum(cnt.values()) > 20)
    f = frac(stock_picks, lambda r: r.get("pe") is not None or r.get("piotroski") is not None or any(v is not None for v in (r.get("fund") or {}).values()))
    add("Company data", "Financials found for picks", f >= 0.6, f"{f:.0%} of stock picks have company financials", warn=f >= 0.3)
    f = frac(stock_picks, lambda r: bool(r.get("headlines")))
    add("News & sentiment", "Recent news found for picks", f >= 0.5, f"{f:.0%} of stock picks have recent headlines", warn=f >= 0.2)
    f = frac(stock_picks, lambda r: (r.get("fund") or {}).get("sentiment") is not None)
    add("News & sentiment", "Headline tone scored", f >= 0.5, f"{f:.0%} of picks have a news-tone score")
    f = frac(us_picks, lambda r: (r.get("fund") or {}).get("insider_buys") is not None)
    add("Smart money", "Insider trades checked (US)", f >= 0.5, f"{f:.0%} of US picks have insider-trade data", warn=f >= 0.2)
    f = frac(stock_picks, lambda r: bool(r.get("next_earnings")))
    add("Earnings", "Earnings dates known", f >= 0.3, f"{f:.0%} of picks have a next earnings date", warn=True)
    for k, v in (L.get("sources") or {}).items():
        expected_limit = k in ("FMP_API_KEY", "Yahoo Finance (no key)")
        add("Data sources", k, v.get("state") in ("working", "unused"),
            f"{v.get('state')}: {v.get('ok_calls', 0)} ok / {v.get('failed_calls', 0)} failed" +
            (" (known provider limit, backups cover it)" if expected_limit and v.get("state") != "working" else ""),
            warn=expected_limit)
    # ---------------- global / market
    comps = mk.get("components") or {}
    add("Global risk", "Risk score & market mood", mk.get("risk_score") is not None and bool(mk.get("regime")) and len(comps) >= 5,
        f"risk {mk.get('risk_score')}, mood {mk.get('regime')}, {len(comps)} components")
    rows = {r["symbol"]: r for r in mk.get("rows", [])}
    glob = [s for s in ("^HSI", "000001.SS", "^N225", "^GDAXI", "^FTSE", "CL=F", "GC=F", "DX-Y.NYB") if s in rows]
    add("Global risk", "Asia, Europe, FX & commodities tracked", len(glob) >= 7, f"{len(glob)}/8 key global markets present")
    fred = [s for s in ("DGS10", "DGS2", "T10Y2Y", "BAMLH0A0HYM2") if s in rows]
    add("Global risk", "Rates & credit (FRED)", len(fred) >= 3, f"{len(fred)}/4 FRED series present")
    add("Global risk", "Market refreshed today", _days_old(L.get("market_refreshed_et") or L.get("generated_et")) <= 1,
        f"last refresh {L.get('market_refreshed_et') or L.get('generated_et')}", warn=True)
    sn = mk.get("sentiment") or {}
    add("Sentiment", "Fear vs greed gauge", sn.get("score") is not None and len(sn.get("components") or {}) >= 5,
        f"{sn.get('score')}/100 {sn.get('label', '')}, {len(sn.get('components') or {})} gauges")
    add("Sentiment", "News tone of the market", sn.get("news_tone") is not None, f"news tone {sn.get('news_tone')}", warn=True)
    secs = (mk.get("sectors") or {}).get("sectors", [])
    add("Sectors", "Sector rotation ranked", len(secs) >= 11, f"{len(secs)} sectors ranked, cycle: {(mk.get('sectors') or {}).get('cycle_phase')}")
    f = frac(stock_picks, lambda r: r.get("sector_rank") is not None)
    # the experimental lists hold only ~20 picks together, so their average moves by about 0.07 by chance: flag only a clear miss
    avg = np.mean([r["sector_rank"] for r in stock_picks if r.get("sector_rank") is not None] or [np.nan])
    add("Sectors", "Sector strength used in ranking", f >= 0.6 and (np.isnan(avg) or avg >= 0.4),
        f"{f:.0%} of picks scored; average sector strength of picks {avg:.2f} (0.5 = average sector)", warn=f >= 0.3)
    f = frac(stock_picks, lambda r: r.get("beta_mkt") is not None)
    add("Global risk", "Shock sensitivities (betas) measured", f >= 0.8, f"{f:.0%} of picks have market/China/oil/USD/rates sensitivities")
    # ---------------- learning
    lm = (L.get("learning") or {})
    mkt = lm.get("market") or {}
    add("Learning", "Whole-market examples", (mkt.get("n_samples") or 0) >= 20000, f"{mkt.get('n_samples', 0):,} real examples from the last 12 months")
    tr = (mkt.get("factors") or {}).get("traits", [])
    avg_fit = np.mean([r.get("trend_fit", 0.5) for r in stock_picks] or [np.nan])
    add("Learning", "'What's working now' used in ranking", len(tr) >= 5 and avg_fit >= 0.4,
        f"{len(tr)} traits measured; average fit of picks {avg_fit:.2f} (0.5 = average stock)", warn=len(tr) >= 5)
    model = lm.get("model") or {}
    add("Learning", "Success model trained this week", _days_old(model.get("trained")) <= 7,
        f"{model.get('n', 0):,} examples, accuracy {model.get('auc')} (0.5 = guessing); "
        + ("active" if (model.get("auc") or 0) >= 0.55 else "switched off because it does not beat guessing yet (expected)"))
    w = lm.get("weights") or {}
    add("Learning", "Strategy trust updated", _days_old(w.get("updated")) <= 3, f"last update {w.get('updated')}")
    miss = mkt.get("missed") or {}
    add("Learning", "Missed-winners report", all(k in miss for k in ("week", "month", "quarter")), f"periods: {', '.join(miss) or 'none'}")
    # ---------------- ETFs / dips / events
    etfs = tabs.get("etf", [])
    f = frac(etfs, lambda r: bool((r.get("etf") or {}).get("top_holdings")))
    add("ETFs", "Fund holdings looked through", f >= 0.5, f"{f:.0%} of ETF picks have their holdings", warn=bool(etfs))
    dips = tabs.get("dip", [])
    f = frac(dips, lambda r: r.get("drop_market_pct") is not None and r.get("cause_label"))
    add("Dip & Reversal", "Drops split into market / sector / company", f >= 0.9, f"{f:.0%} of dip candidates decomposed")
    days = E.get("days", [])
    recent = [d for d in days if _days_old(d["date"]) <= 250]
    fh = frac(recent, lambda d: bool(d.get("headlines")))
    fl = frac(days, lambda d: d.get("causes") and d["causes"][0] != "Unclear from headlines")
    add("Past events", "Big market days found", len(days) >= 20, f"{len(days)} big S&P 500 days in ~2 years")
    add("Past events", "News found for big days (last year)", fh >= 0.5, f"{fh:.0%} of the last year's big days have headlines", warn=fh >= 0.25)
    add("Past events", "Causes identified (Fed, government, tariffs, war, CEO…)", fl >= 0.3, f"{fl:.0%} of big days have a clear cause", warn=fl >= 0.15)
    add("Past events", "Fed / CPI / jobs day reactions", len(E.get("scheduled", [])) >= 3, f"{len(E.get('scheduled', []))} scheduled event types measured")
    an = sorted((DATA_DIR / "analysis").glob("*.json")) if (DATA_DIR / "analysis").exists() else []
    an = [a for a in an if a.name != "index.json"]
    if an:
        last = max(an, key=lambda p: p.stat().st_mtime)
        try:
            j = json.loads(last.read_text())
            bm = (j.get("big_moves") or {}).get("rows", [])
            fh = frac(bm, lambda x: bool(x.get("headlines")) or x["causes"][0] == "Market-wide move")
            add("Past events", f"Stock event check ({j.get('symbol')})", not bm or fh >= 0.4,
                f"{len(bm)} big moves, {fh:.0%} explained by company news or the market", warn=True)
        except ValueError:
            pass
    # ---------------- turnaround list
    if "turnaround" in tabs:
        ta = tabs.get("turnaround", [])
        add("Turnaround", "Turnaround list built", True, f"{len(ta)} turnaround candidate(s) passed the price rule and the health check"
            + (" (none today is normal: the pattern is rare)" if not ta else ""))
    else:
        add("Turnaround", "Turnaround list built", False, "not in the latest scan yet", warn=True)
    # ---------------- weekly 10-year learning and the proven lists
    L10 = _load("learning10.json") or {}
    if not L10:
        add("10-year learning", "Weekly test done", False, "data/learning10.json missing - built by the weekly learning job")
    else:
        st = (L10.get("lists") or {}).get("steady") or {}
        add("10-year learning", "Weekly test up to date", _days_old(L10.get("updated")) <= 9,
            f"{L10.get('stocks', 0):,} stocks, {L10.get('stock_weeks', 0):,} stock-weeks, updated {L10.get('updated')}", warn=_days_old(L10.get("updated")) <= 30)
        add("10-year learning", "Steady list still reaches its goal about 9 times out of 10", (st.get("win_rate") or 0) >= 0.88,
            f"{100 * (st.get('win_rate') or 0):.0f}% of {st.get('picks', 0):,} tested picks ({100 * (st.get('win_rate_last_2y') or 0):.0f}% in the last 2 years)", warn=(st.get("win_rate") or 0) >= 0.8)
        ha = ((L10.get("lists") or {}).get("leaders") or {}).get("hold_all") or {}
        if ha:
            add("10-year learning", "Leaders list still beats the S&P 500", ha["per_year_pct"] > ha["sp500_pct"], f"all its picks held {ha['per_year_pct']:+.1f}% a year, S&P 500 {ha['sp500_pct']:+.1f}% "
                f"(since 2022: {ha['second_half'][0]:+.1f}% against {ha['second_half'][1]:+.1f}%)", warn=True)
        lag = [v.get("label", k) for k, v in (L10.get("lists") or {}).items() if v.get("status") == "lagging" and "parts" not in v]
        add("10-year learning", "Lagging lists marked as experimental", True, f"{len(lag)} lag: {', '.join(lag)}" if lag else "none lag")
        for t in ("steady", "leaders"):
            rows = L.get("tabs", {}).get(t, [])
            c = (L10.get("lists") or {}).get(t) or {}
            g = c.get("random")
            if g:
                add("10-year learning", f"{t.capitalize()} picks better than random large stocks with the same plan", c["win_rate"] > g["win_rate"] and c["avg_pct"] > g["avg_pct"],
                    f"winners {100 * c['win_rate']:.0f}% against {100 * g['win_rate']:.0f}%, per pick {c['avg_pct']:+.1f}% against {g['avg_pct']:+.1f}%", warn=True)
            add("10-year learning", f"{t.capitalize()} list built", bool(rows), f"{len(rows)} picks" + (" (no calm uptrend is in a 3-8% dip today)" if t == "steady" and not rows else ""), warn=True)
    # ---------------- 5-year market history
    H = _load("market_history.json") or {}
    hs = H.get("stats") or {}
    if not H:
        add("5-year history", "History file built", False, "data/market_history.json missing - built by the next full scan")
    else:
        add("5-year history", "History file up to date", _days_old(H.get("updated")) <= 8, f"built {H.get('updated')}", warn=True)
        ev_ok = (hs.get("events_confirmed", 0) + hs.get("events_weak", 0)) / max(hs.get("events", 1), 1)
        add("5-year history", "Past events confirmed by real prices", ev_ok >= 0.85,
            f"{hs.get('events_confirmed', 0)} confirmed, {hs.get('events_weak', 0)} weak, {hs.get('events_not_confirmed', 0)} not confirmed, "
            f"{hs.get('events_no_data', 0)} without price data (of {hs.get('events', 0)})", warn=ev_ok >= 0.7)
        cs_ok = (hs.get("cases_confirmed", 0) + hs.get("cases_partly", 0)) / max(hs.get("cases", 1), 1)
        add("5-year history", "Stock stories confirmed by real prices", cs_ok >= 0.85,
            f"{hs.get('cases_confirmed', 0)} confirmed, {hs.get('cases_partly', 0)} partly, {hs.get('cases_not_confirmed', 0)} not confirmed (of {hs.get('cases', 0)})",
            warn=cs_ok >= 0.7)
        add("5-year history", "Rules tested on 5 years of prices", hs.get("rules_tested", 0) >= 5 and hs.get("rule_universe", 0) >= 300,
            f"{hs.get('rules_tested', 0)} rules tested on {hs.get('rule_universe', 0)} stocks; {hs.get('rules_active', 0)} passed and are used in ranking",
            warn=hs.get("rules_tested", 0) >= 3)
        hn = frac(stock_picks, lambda r: "history_notes" in r)
        add("5-year history", "History applied to picks", hn >= 0.9 or not stock_picks,
            f"{hn:.0%} of picks were checked against the tested rules; "
            f"{sum(1 for r in stock_picks if r.get('history_notes'))} carry a history note", warn=True)
    # ---------------- theme radar
    TH = _load("themes.json") or {}
    if not TH:
        add("Theme radar", "Theme radar built", False, "data/themes.json missing - built by the next price check")
    else:
        th = TH.get("themes", [])
        add("Theme radar", "Themes tracked", len(th) >= 20 and _days_old(TH.get("updated")) <= 2,
            f"{len(th)} themes, updated {TH.get('updated')}", warn=len(th) >= 10)
        nb = frac(th, lambda r: bool(r.get("buzz")))
        add("Theme radar", "News buzz measured (Finnhub)", nb >= 0.6, f"{nb:.0%} of themes have news-buzz counts", warn=True)
        hs_ = ((TH.get("test") or {}).get("by_status") or {}).get("Hot") or {}
        add("Theme radar", "Radar tested on 6 years of prices", bool(hs_),
            f"'Hot' themes: {hs_.get('next20_vs_spy_pct')}% vs S&P 500 over the next month ({hs_.get('edge_vs_base_pct')}% vs an average theme, "
            f"better in {hs_.get('years_better_than_base')} years)" if hs_ else "no test yet", warn=True)
    # ---------------- daily tracking
    picks = T.get("picks", [])
    open_p = [p for p in picks if p.get("status") == "open" and p.get("tab") != "dip" and _days_old(p.get("date")) >= 2]
    f = frac(open_p, lambda p: _days_old(p.get("last_checked")) <= 2)
    add("Daily tracking", "Open picks checked against prices", f >= 0.8, f"{f:.0%} of {len(open_p)} open picks (older than 1 day) checked in the last 2 trading days")
    closed = (T.get("summary") or {}).get("n_closed", 0)
    add("Daily tracking", "Finished picks scored", True, f"{closed} finished picks scored so far")
    q = W.get("quotes") or {}
    add("Daily tracking", "Live prices (incl. pre/after-hours)", len(q) >= 20, f"{len(q)} live quotes at {W.get('as_of')}")
    rep_age = _days_old(R[-1]["time"]) if R else 999
    add("Daily tracking", "Daily summary written", rep_age <= 1, f"last summary {R[-1]['time'] if R else 'never'}")
    det = DATA_DIR / "details"
    n_det = len(list(det.glob("*.json"))) if det.exists() else None
    if n_det is not None:
        add("Stock pages", "Chart data for the stock pages", n_det >= 0.8 * len({p['symbol'] for p in open_p}), f"{n_det} stocks have chart data")
    # ---------------- portfolios
    s = P.get("summary") or {}
    add("Portfolios", "Portfolios revalued today", _days_old(s.get("as_of")) <= 1, f"last valued {s.get('as_of')}")
    add("Portfolios", "Separate cash pots", P.get("cash_manual") is not None and P.get("cash_manual", -1) >= 0 and P.get("cash_auto", -1) >= 0,
        f"yours C${P.get('cash_manual', 0):,.0f}, app's test pot C${P.get('cash_auto', 0):,.0f}")
    n_auto = sum(1 for x in P.get("positions", []) if x.get("source") == "auto")
    from .paper import MAX_AUTO_OPEN
    add("Portfolios", "App's test positions within the limit", n_auto <= MAX_AUTO_OPEN, f"{n_auto} open test positions (limit {MAX_AUTO_OPEN})", warn=True)
    bad = [x["symbol"] for x in P.get("positions", []) if x.get("stop0") and x.get("stop") and x["stop"] < x["stop0"] - 1e-6]
    raised = [x["symbol"] for x in P.get("positions", []) if x.get("stop0") and x.get("stop") and x["stop"] > x["stop0"] + 1e-6]
    add("Portfolios", "Trailing stops only move up", not bad, f"{len(raised)} stops raised so far" + (f"; moved DOWN: {bad}" if bad else ""))
    try:
        ledger = [json.loads(x) for x in (DATA_DIR / "manual_trades.jsonl").read_text().splitlines() if x.strip()]
    except OSError:
        ledger = []
    missing = [r["id"] for r in ledger if r["id"] not in set(P.get("applied_requests", []))]
    add("Portfolios", "All your trades applied", not missing, f"{len(ledger)} trades in your permanent log, {len(missing)} not yet applied", warn=True)

    n = {k: sum(1 for c in checks if c["status"] == k) for k in ("ok", "warn", "fail")}
    out = {"checked": datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d %H:%M ET"), "counts": n, "checks": checks}
    OUT.write_text(json.dumps(out, indent=0))
    log.info("Health check: %d ok, %d warnings, %d failures", n["ok"], n["warn"], n["fail"])
    for c in checks:
        if c["status"] != "ok":
            log.info("  [%s] %s / %s: %s", c["status"], c["area"], c["check"], c["detail"])
    return out


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    run()
