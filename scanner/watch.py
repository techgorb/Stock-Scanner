"""Daily watch (runs several times every weekday, including pre-market and after-hours):

1. Real-time-ish prices for every open pick, every paper holding and the current watch list
   (including pre-market / after-hours trades for US stocks).
2. Evaluates every open pick (target / stop / time limit) and marks the rest to market vs the index.
3. Runs the paper portfolio: buys new top picks after a scan, sells at target / stop / time limit.
4. Refreshes the global risk dashboard (overnight Asia/Europe, VIX, credit, FX, commodities).
5. Writes a plain-English daily summary: what changed, what gained, what lost.

Run: python -m scanner.watch"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from . import learning, macro, paper
from .context import trailing_stop
from .config import DATA_DIR
from .guard import market_closed
from .prices import _download, to_panel

log = logging.getLogger("scanner.watch")
WATCH_FILE = DATA_DIR / "watch.json"
REPORTS_FILE = DATA_DIR / "daily_reports.json"
LATEST_FILE = DATA_DIR / "latest.json"
BENCH = ["SPY", "XIU.TO", "QQQ", "^VIX"]


def _load(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def _f(v, d=2, sign=True):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "n/a"
    return f"{v:+.{d}f}" if sign else f"{v:.{d}f}"


def rotate_stale(pf: dict, quotes: dict, today: date) -> list[str]:
    """Make room for the proven lists: sell test positions from the older, lagging lists that are not working. Winners are kept."""
    cands = []
    for pos in pf["positions"]:
        if pos.get("source") != "auto" or pos.get("tab") in paper.AUTO_SLOTS:
            continue
        q = quotes.get(pos["symbol"])
        if not q or not q.get("price"):
            continue
        try:
            held = (today - date.fromisoformat(pos["buy_time"][:10])).days
        except (KeyError, ValueError):
            continue
        gain = (q["price"] / pos["buy_price"] - 1) * 100 if pos.get("buy_price") else 0.0
        raised = pos.get("stop0") and pos.get("stop") and pos["stop"] > pos["stop0"] + 1e-9
        if held >= paper.ROTATE_AFTER_DAYS and gain < paper.ROTATE_KEEP_GAIN_PCT and not raised and not pos.get("half_taken"):
            cands.append((gain, held, pos))
    notes = []
    for gain, held, pos in sorted(cands, key=lambda c: c[0])[:paper.ROTATE_MAX_PER_SCAN]:   # weakest first
        why = f"from an older list that lags in the 10-year test, and not working after {held} days"
        tr = paper.sell(pf, pos, quotes, why)
        if tr:
            notes.append(f"SOLD {pos['symbol']} ({why}): {'gain' if tr['pnl_cad'] >= 0 else 'loss'} of C${abs(tr['pnl_cad']):,.0f} "
                         f"({_f(tr['pnl_pct'], 1)}%). The money goes to the proven lists.")
    return notes


def tradable(now: datetime) -> bool:
    """Can shares change hands right now? A trading day in both countries, from pre-market (4:00) to after-hours (20:00 New York time)."""
    return now.weekday() < 5 and 4 <= now.hour < 20 and not any(market_closed(now.date()).values())


def auto_trade(pf: dict, latest: dict, quotes: dict, signals: dict | None = None) -> list[str]:
    """Buy the picks of a new scan; sell auto positions at target / stop / time limit, or (Leaders) when their uptrend has ended."""
    notes = []
    now = paper.now_et()
    today = now.date()
    if not tradable(now):            # a scan started at night, on a weekend or holiday: nobody could buy or sell at these prices
        if latest.get("generated") and latest["generated"] != pf.get("last_auto_scan"):
            notes.append("Markets are closed: the app's test portfolio trades at the next check while they are open.")
        return notes
    # exits first
    for pos in list(pf["positions"]):
        q = quotes.get(pos["symbol"])
        if not q or not q.get("price") or not (pos.get("source") == "auto" or pos.get("auto_exit")):
            continue
        px = q["price"]
        if pos.get("exit_rule") == "trend":                # held as long as the uptrend lasts; "stop" shows today's trend line
            sig = (signals or {}).get(pos["symbol"]) or {}
            if sig.get("line"):
                pos["stop"] = sig["line"]
            if sig.get("below") and sig["week_end"] >= str(pos.get("buy_time", ""))[:10]:
                tr = paper.sell(pf, pos, quotes, "its uptrend ended: the week closed below the 200-day average")
                if tr:
                    notes.append(f"SOLD {pos['symbol']} at {px:.2f}: its uptrend ended (the week closed below the 200-day average). "
                                 f"{'Gain' if tr['pnl_cad'] >= 0 else 'Loss'} of C${abs(tr['pnl_cad']):,.0f} ({_f(tr['pnl_pct'], 1)}%).")
            continue
        # trailing stop: break-even after +1R, then 1.5R below the highest price once +2R (never moves down)
        stop0 = pos.setdefault("stop0", pos.get("stop"))
        pos["high"] = max(pos.get("high") or pos["buy_price"], px)
        # proven lists and your own trades with "sell automatically": everything is sold at the target or the stop, as the page says
        planned = pos.get("exit_rule") == "plan" or pos.get("source") != "auto"
        if stop0 and not planned:
            new_stop, note = trailing_stop(pos["buy_price"], stop0, pos["high"])
            if note and new_stop > (pos.get("stop") or 0) + 1e-9:
                notes.append(f"Raised the stop on {pos['symbol']} to {new_stop:.2f}: {note}.")
                pos["stop"] = new_stop
                pos["stop_note"] = note
        why = None
        if pos.get("stop") and px <= pos["stop"]:
            trailed = stop0 and pos["stop"] > stop0
            why = f"hit {'trailing ' if trailed else ''}stop ({pos['stop']:.2f})"
        elif planned and pos.get("target") and px >= pos["target"]:
            why = f"reached its goal ({pos['target']:.2f})"
        elif pos.get("target") and px >= pos["target"] and not pos.get("half_taken"):
            # take half the profit at the target, let the rest run with the trailing stop
            tr = paper.sell(pf, pos, quotes, f"took half profit at target ({pos['target']:.2f})", qty=pos["qty"] / 2)
            if tr:
                pos["half_taken"] = True
                pos["target_hit"] = pos.pop("target")
                pos["stop"] = max(pos.get("stop") or 0, pos["buy_price"])
                notes.append(f"SOLD HALF of {pos['symbol']} at the target {px:.2f} (+C${tr['pnl_cad']:,.0f}); the rest keeps running "
                             f"with its stop raised to {pos['stop']:.2f}.")
            continue
        elif pos.get("hold_until") and today > date.fromisoformat(pos["hold_until"]):
            why = "holding period ended"
        if why:
            tr = paper.sell(pf, pos, quotes, why)
            if tr:
                notes.append(f"SOLD {pos['symbol']} ({why}) during {q['session']} at {px:.2f}: "
                             f"{'gain' if tr['pnl_cad'] >= 0 else 'loss'} of C${abs(tr['pnl_cad']):,.0f} ({_f(tr['pnl_pct'], 1)}%).")
    # entries after each new full scan
    gen = latest.get("generated")
    if gen and gen != pf.get("last_auto_scan"):
        notes += rotate_stale(pf, quotes, today)
        held = {p["symbol"] for p in pf["positions"]}
        week_ago = (today - timedelta(days=6)).isoformat()
        for tab, per_week in paper.AUTO_PER_WEEK.items():
            if ((latest.get("list_test") or {}).get(tab) or {}).get("status") == "lagging":
                notes.append(f"No new {tab} test purchases: the list fell behind the market in the latest 10-year test.")
                continue
            auto = [p for p in pf["positions"] if p.get("source") == "auto"]
            bought = sum(1 for p in auto if p.get("tab") == tab and str(p.get("buy_time", ""))[:10] >= week_ago)
            n_tab = sum(1 for p in auto if p.get("tab") == tab)
            for r in latest.get("tabs", {}).get(tab, []):
                if bought >= per_week or n_tab >= paper.AUTO_SLOTS[tab]:
                    break
                s = r["symbol"]
                if s in held:
                    continue
                n_open = sum(1 for p in pf["positions"] if p.get("source") == "auto")
                if n_open >= paper.MAX_AUTO_OPEN or paper.cash(pf, "auto") < paper.POSITION_CAD:
                    notes.append(f"App's test portfolio is full ({n_open} positions); new picks are bought only after others are sold.")
                    break
                q = quotes.get(s) or {}
                if not q.get("price") or not r.get("price"):
                    continue
                k = float(q["price"]) / float(r["price"])             # the plan is a % of the price really paid
                if not 0.95 <= k <= 1.05:
                    notes.append(f"Did not buy {s}: its price moved {100 * (k - 1):+.0f}% since the scan.")
                    continue
                b = "XIU.TO" if paper.is_cad(s) else "SPY"
                ride = r.get("exit_rule") == "trend"
                meta = ({"exit_rule": "trend", "stop": r.get("stop")} if ride else
                        {"exit_rule": "plan", "target": round(r["target"] * k, 4), "stop": round(r["stop"] * k, 4),
                         "hold_until": (today + timedelta(days=int(int(r.get("hold_days") or 252) * 1.45))).isoformat()})
                pos = paper.buy(pf, s, paper.POSITION_CAD, quotes, source="auto", tab=tab, strategy=r.get("strategy"),
                                reason=f"{tab} pick: {r.get('reason', '')[:160]}", bench_at_buy=quotes.get(b, {}).get("price"), **meta)
                if pos:
                    held.add(s)
                    bought += 1
                    n_tab += 1
                    plan = "held as long as its uptrend lasts" if ride else f"goal {pos['target']:.2f}, stop {pos['stop']:.2f}"
                    notes.append(f"BOUGHT {s} (C$5,000, {r.get('strategy_label') or tab}) at {pos['buy_price']:.2f} {pos['currency']}; {plan}.")
        pf["last_auto_scan"] = gen
    return notes


def evaluate_picks(pf: dict | None = None) -> tuple[pd.DataFrame, list[str], dict]:
    """Scores the open picks; also returns the trend signals of holdings that follow the Leaders plan."""
    hist_before = learning.load_picks()
    op = hist_before[hist_before.status == "open"]
    rides = [p for p in (pf or {}).get("positions", []) if p.get("exit_rule") == "trend"]
    syms = sorted(set(op.symbol) | {p["symbol"] for p in rides})
    if not syms:
        return hist_before, [], {}
    span = {"period": "1y"}
    bought = [str(d)[:10] for d in op.date[op.exit_rule == "trend"]] + [str(p["buy_time"])[:10] for p in rides]
    if bought:                       # the 200-day average needs most of a year of prices before the first purchase
        first = min(pd.Timestamp(min(bought)), pd.Timestamp(date.today()) - pd.Timedelta(days=365))
        span = {"start": f"{first - pd.Timedelta(days=330):%Y-%m-%d}"}
    # raw prices + adjusted close: pick levels are in raw prices, and a big payout (e.g. a REIT's special
    # distribution) must not look like a loss or trigger the stop
    long = _download(syms + ["SPY", "XIU.TO"], chunk=150, pause=0.5, auto_adjust=False, **span)
    if long.empty:
        return hist_before, [], {}
    panel = to_panel(long)
    hist = learning.evaluate_open(panel)
    signals = learning.trend_signals(panel, sorted({p["symbol"] for p in rides}))
    notes = []
    before = hist_before.set_index("id")["status"]
    for _, r in hist.iterrows():
        if before.get(r.id) == "open" and r.status != "open":
            if r.status == "skipped":
                notes.append(f"{r.symbol} ({r.tab}, picked {r.date}) was not bought: it opened at {r.fill_price}, already past its target or stop.")
                continue
            if r.status == "target":
                word = "reached its TARGET"
            elif r.status == "stop" and (r.return_pct or 0) >= 0:
                word = "was sold at its raised stop (it had moved up first, so the gain was protected)"
            else:
                word = {"stop": "hit its STOP", "expired": "reached its time limit", "sold": "was sold: its uptrend ended (the week closed below the 200-day average)"}[r.status]
            notes.append(f"{r.symbol} ({r.tab}, picked {r.date}) {word}: {_f(r.return_pct, 1)}% "
                         f"({_f(r.excess_pct, 1)}% vs market).")
    return hist, notes, signals


def build_report(pf_sum: dict, prev: dict | None, quotes: dict, hist: pd.DataFrame, trade_notes: list[str],
                 pick_notes: list[str], mac: dict | None, prev_mac: dict | None) -> dict:
    now = paper.now_et()
    sess = paper.session_of(pd.Timestamp(now))
    lines: dict[str, list[str]] = {"headline": [], "market": [], "portfolio": [], "gainers": [], "losers": [],
                                   "picks": [], "trades": trade_notes, "alerts": []}
    # market
    for s, name in (("SPY", "S&P 500 (SPY)"), ("XIU.TO", "TSX 60 (XIU)"), ("QQQ", "Nasdaq 100 (QQQ)"), ("^VIX", "VIX fear index")):
        q = quotes.get(s)
        if q and q.get("change_pct") is not None:
            ext = f", {q['session']} move {_f(q.get('ext_move_pct'), 1)}%" if q.get("ext_move_pct") is not None and q["session"] != "regular" else ""
            lines["market"].append(f"{name}: {_f(q['change_pct'], 1)}% vs previous close ({q['price']:.2f}{ext}).")
    if mac:
        lines["market"].append(f"Risk score {mac['risk_score']:.0f}/100 ({mac['risk_level']}), regime {mac['regime'].replace('_', ' / ')} vol.")
        sn = mac.get("sentiment") or {}
        if sn.get("score") is not None:
            lines["market"].append(f"Fear vs greed: {sn['score']}/100 ({sn['label']}).")
        if prev_mac and prev_mac.get("risk_score") is not None:
            d = mac["risk_score"] - prev_mac["risk_score"]
            if abs(d) >= 3:
                lines["market"].append(f"Risk score {'rose' if d > 0 else 'fell'} {abs(d):.0f} points since the last check.")
            if prev_mac.get("regime") and prev_mac["regime"] != mac["regime"]:
                lines["alerts"].append(f"Market regime changed from {prev_mac['regime']} to {mac['regime']}.")
        for k, v in (mac.get("shocks") or {}).items():
            lines["alerts"].append(f"Overnight shock: {k} {_f(v * 100 if k != 'rates' else v, 1)}{'%' if k != 'rates' else ' pt'}.")
    # portfolio: yours (stocks you added) and the app's own test trades, reported separately
    tot = pf_sum["total_cad"]
    for label, grp in (("Your portfolio", [h for h in pf_sum["holdings"] if h.get("source") != "auto"]),
                       ("App's test portfolio", [h for h in pf_sum["holdings"] if h.get("source") == "auto"])):
        if not grp:
            continue
        cost = sum(h["cost_cad"] for h in grp)
        val = sum(h["value_cad"] for h in grp)
        day = sum(h["value_cad"] * (h["day_change_pct"] or 0) / (100 + (h["day_change_pct"] or 0)) for h in grp)
        lines["portfolio"].append(f"{label}: {len(grp)} holding(s) worth C${val:,.0f}; {'+' if val >= cost else '-'}C${abs(val - cost):,.0f} "
                                  f"({_f((val / cost - 1) * 100 if cost else 0, 1)}%) since bought; today {'+' if day >= 0 else '-'}C${abs(day):,.0f}.")
    if prev and prev.get("portfolio_total"):
        d = tot - prev["portfolio_total"]
        lines["portfolio"].append(f"Change since last check ({prev.get('time')}): {'+' if d >= 0 else '-'}C${abs(d):,.0f} "
                                  f"({_f(d / prev['portfolio_total'] * 100, 2)}%).")
    hold = pf_sum["holdings"]
    movers = sorted([h for h in hold if h.get("day_change_pct") is not None], key=lambda h: h["day_change_pct"], reverse=True)
    prev_px = {h["symbol"]: h.get("price") for h in (prev or {}).get("holdings", [])}
    for h in movers:
        since = ""
        if prev_px.get(h["symbol"]) and h.get("price"):
            since = f", {_f((h['price'] / prev_px[h['symbol']] - 1) * 100, 1)}% since last check"
        txt = (f"{h['symbol']}{' (app test)' if h.get('source') == 'auto' else ''}: {_f(h['day_change_pct'], 1)}% today ({h.get('session')}){since}; "
               f"position {_f(h['pnl_pct'], 1)}% / {'+' if h['pnl_cad'] >= 0 else '-'}C${abs(h['pnl_cad']):,.0f} since bought.")
        (lines["gainers"] if h["day_change_pct"] >= 0 else lines["losers"]).append(txt)
        if h.get("ext_move_pct") is not None and abs(h["ext_move_pct"]) >= 3:
            lines["alerts"].append(f"{h['symbol']} moved {_f(h['ext_move_pct'], 1)}% in {h['session']} trading.")
        if h.get("progress_pct") is not None and h["progress_pct"] < 15:
            lines["alerts"].append(f"{h['symbol']} is close to its stop-loss ({h.get('stop')}).")
        if h.get("progress_pct") is not None and h["progress_pct"] > 85:
            lines["alerts"].append(f"{h['symbol']} is close to its target ({h.get('target')}).")
    # picks
    lines["picks"] += pick_notes
    op = hist[(hist.status == "open") & hist.return_pct.notna()]
    if len(op):
        new = op.tab.isin(paper.AUTO_SLOTS)
        for name, g in (("picks on the proven lists (Steady, Leaders)", op[new]), ("older and experimental picks", op[~new])):
            if len(g):
                lines["picks"].append(f"{len(g)} open {name}: average {_f(g.return_pct.mean(), 1)}% since bought, "
                                      f"{_f(g.excess_pct.mean(), 1)}% vs market; {int((g.return_pct > 0).sum())} in profit.")
        uniq = op.drop_duplicates("symbol")
        best, worst = uniq.nlargest(3, "return_pct"), uniq.nsmallest(3, "return_pct")
        lines["picks"].append("Best open picks: " + ", ".join(f"{r.symbol} {_f(r.return_pct, 1)}%" for r in best.itertuples()) + ".")
        lines["picks"].append("Weakest open picks: " + ", ".join(f"{r.symbol} {_f(r.return_pct, 1)}%" for r in worst.itertuples()) + ".")
    # big extended-hours moves among open picks
    for s in set(op[op.tab.isin(paper.AUTO_SLOTS)].symbol) if len(op) else []:
        q = quotes.get(s, {})
        if q.get("ext_move_pct") is not None and abs(q["ext_move_pct"]) >= 4 and q.get("session") != "regular":
            lines["alerts"].append(f"Pick {s} moved {_f(q['ext_move_pct'], 1)}% in {q['session']} trading.")
    # headline
    spy = quotes.get("SPY", {}).get("change_pct")
    head = f"{now.strftime('%a %b %d, %I:%M %p ET')} ({sess}). "
    if spy is not None:
        head += f"US market {_f(spy, 1)}%. "
    if prev and prev.get("portfolio_total"):
        d = tot - prev["portfolio_total"]
        head += f"Portfolio {'up' if d >= 0 else 'down'} C${abs(d):,.0f} since last check. "
    if trade_notes:
        head += f"{len(trade_notes)} paper trade(s). "
    if pick_notes:
        head += f"{len(pick_notes)} pick(s) closed. "
    if lines["alerts"]:
        head += f"{len(lines['alerts'])} alert(s)."
    lines["headline"].append(head.strip())
    return {"time": now.strftime("%Y-%m-%d %H:%M ET"), "session": sess, "portfolio_total": tot,
            "holdings": [{"symbol": h["symbol"], "price": h.get("price")} for h in hold],
            "risk_score": (mac or {}).get("risk_score"), "regime": (mac or {}).get("regime"), "sections": lines}


def run() -> dict:
    latest = _load(LATEST_FILE, {})
    pf = paper.load()
    if not pf.get("positions") and not pf.get("trades"):
        paper.save(pf)
    # 1) evaluate picks on daily bars
    hist, pick_notes, signals = evaluate_picks(pf)
    # 2) live quotes incl. pre/post market
    watch_syms = {p["symbol"] for p in pf["positions"]} | {o["symbol"] for o in pf.get("orders", [])}
    watch_syms |= set(hist.loc[hist.status == "open", "symbol"])
    for tab, rows in latest.get("tabs", {}).items():
        watch_syms |= {r["symbol"] for r in rows[:15]}
    from .breadth import US_SECTORS
    quotes = paper.live_quotes(sorted(watch_syms | set(BENCH) | set(US_SECTORS)))
    log.info("Live quotes for %d symbols", len(quotes))
    # 3) paper trading
    trade_notes = paper.apply_splits(pf, quotes) + paper.apply_pending(pf, quotes) + paper.fill_orders(pf, quotes) + auto_trade(pf, latest, quotes, signals)
    pf_sum = paper.mark_to_market(pf, quotes, quotes)
    pf["summary"] = pf_sum
    pf.setdefault("equity_history", []).append({"time": pf_sum["as_of"], "total_cad": pf_sum["total_cad"],
                                                "spy": quotes.get("SPY", {}).get("price"), "xiu": quotes.get("XIU.TO", {}).get("price")})
    pf["equity_history"] = pf["equity_history"][-1500:]
    paper.save(pf)
    # 4) refresh global risk (keeps breadth/sectors from the last full scan)
    prev_mac = latest.get("market", {})
    mac = None
    try:
        mac = macro.analyze(prev_mac.get("breadth"))
        mac.pop("_px", None)
        if latest:
            keep = {k: prev_mac.get(k) for k in ("breadth", "sectors", "panic_etfs", "momentum_paused")}
            if isinstance(mac.get("sentiment"), dict) and (prev_mac.get("sentiment") or {}).get("news_tone") is not None:
                mac["sentiment"]["news_tone"] = prev_mac["sentiment"]["news_tone"]     # measured by the full scan
            latest["market"] = {**mac, **keep}
            latest["market_refreshed_et"] = paper.now_et().strftime("%Y-%m-%d %H:%M ET")
            LATEST_FILE.write_text(json.dumps(latest, separators=(",", ":"), default=str))
    except Exception as e:
        log.warning("macro refresh failed: %s", e)
    # 4b) refresh chart/technical files for the in-app stock page
    try:
        from . import details
        syms = sorted(watch_syms - set(BENCH))
        dl = _download(syms + [b for b in details.BENCHES if b not in syms], period="1y", chunk=150, pause=0.5)
        if not dl.empty:
            details.build(syms, to_panel(dl))
    except Exception as e:
        log.warning("detail files failed: %s", e)
    # 4c) market event history (news that moved the market and what followed): refreshed at most every 6 days
    try:
        from . import event_history
        from .breadth import US_SECTORS
        ev = _download(["SPY"] + list(US_SECTORS), period="2y", chunk=50, pause=0.3)
        if not ev.empty:
            event_history.update(ev.pivot(index="date", columns="symbol", values="Close"), macro.fomc_dates())
    except Exception as e:
        log.warning("event history failed: %s", e)
    # 4d) theme radar (AI chips, nuclear, GLP-1, gold...): at most every 6 hours
    theme_lines = []
    try:
        from . import themes
        tj = _load(themes.OUT, {})
        fresh = tj.get("version") == themes.VERSION and tj.get("updated") and (datetime.now() - datetime.strptime(tj["updated"], "%Y-%m-%d %H:%M")).total_seconds() < 6 * 3600
        if not fresh:
            tj = themes.run() or tj
        h = tj.get("history", [])
        if len(h) >= 2:
            a, b = h[-2]["status"], h[-1]["status"]
            for t, st in b.items():
                if a.get(t) and a[t] != st and st in ("Hot", "Emerging", "Cooling"):
                    theme_lines.append(f"Theme radar: {t} changed from {a[t]} to {st}.")
        hot = [r["theme"] for r in tj.get("themes", []) if r["status"] == "Hot"]
        if hot:
            theme_lines.append("Leading themes now: " + ", ".join(hot[:6]) + ".")
    except Exception as e:
        log.warning("theme radar failed: %s", e)
    # 4e) "Latest update" note for every running pick (comments only; picks are not changed)
    update_lines = []
    try:
        from . import pick_updates
        pu = pick_updates.build(hist, quotes, _load(DATA_DIR / "themes.json", {}))
        # alerts only for what matters: your holdings and the picks of the proven lists (the notes themselves cover every pick)
        tab_of = dict(zip(hist.id, hist.tab))
        held = {p["symbol"] for p in pf["positions"]}
        for pid, v in pu["updates"].items():
            if tab_of.get(pid) not in paper.AUTO_SLOTS and v["symbol"] not in held:
                continue
            if v["level"] == "warn" or (v["level"] == "watch" and len(update_lines) < 8):
                update_lines.append(f"{v['symbol']}: {v['text']}")
    except Exception as e:
        log.warning("pick updates failed: %s", e)
    # 5) watch list file + daily report
    alerts_by_sym = {}
    for p in latest.get("tabs", {}).values():
        for r in p:
            alerts_by_sym.setdefault(r["symbol"], r)
    WATCH_FILE.write_text(json.dumps({"as_of": paper.now_et().strftime("%Y-%m-%d %H:%M ET"), "quotes": quotes},
                                     separators=(",", ":"), default=str))
    reports = _load(REPORTS_FILE, [])
    prev = reports[-1] if reports else None
    rep = build_report(pf_sum, prev, quotes, hist, trade_notes, pick_notes, mac, prev_mac)
    if theme_lines:
        rep["sections"].setdefault("market", []).extend(theme_lines)
    if update_lines:
        rep["sections"].setdefault("alerts", []).extend(update_lines[:10])
    reports.append(rep)
    REPORTS_FILE.write_text(json.dumps(reports[-120:], indent=0, default=str))
    tr = learning.track_record(hist)
    hv = learning.site_picks(hist)
    (DATA_DIR / "track_record.json").write_text(json.dumps({"summary": tr, "picks": hv}, separators=(",", ":"), default=str))
    log.info("Report: %s", rep["sections"]["headline"][0])
    try:
        from . import health
        health.run()
    except Exception as e:
        log.warning("health check failed: %s", e)
    return rep


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("yfinance", "urllib3", "peewee"):
        logging.getLogger(noisy).setLevel(logging.CRITICAL)
    rep = run()
    for sec, items in rep["sections"].items():
        if items:
            print(f"\n## {sec}")
            for it in items:
                print(" -", it)


if __name__ == "__main__":
    main()
