"""On-demand analysis of one ticker (started from the dashboard's "Analyze a stock" tab).

Runs the same layers as the full scan on a single symbol: technicals, fundamentals and quality scores,
news / insiders, factor sensitivities, strategy signals, dip check, ETF look-through, and a plan per
horizon (entry, target, stop, confidence). Writes data/analysis/<SYMBOL>.json.

Run: python -m scanner.analyze IONQ"""
from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from . import breadth, dip, etf, events, fundamentals, learning
from .config import DATA_DIR, DISCLAIMER
from .indicators import compute_frames, snapshot
from .levels import compute_levels
from .prices import _download, fetch_series, to_panel
from .strategies import STRATEGIES, factor_scores, reasons, strategy_signals

log = logging.getLogger("scanner.analyze")
OUT_DIR = DATA_DIR / "analysis"


def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        return None if (np.isnan(o) or np.isinf(o)) else round(float(o), 4)
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.bool_):
        return bool(o)
    if isinstance(o, pd.Timestamp):
        return o.isoformat()[:10]
    return o


_last_seen: dict = {}


def resolve(sym: str) -> tuple[str, pd.DataFrame]:
    sym = sym.strip().upper().replace(" ", "")
    tries = [sym] if "." in sym and not sym.endswith((".A", ".B")) else [sym.replace(".", "-"), sym + ".TO", sym + ".V"]
    _last_seen.clear()
    for s in tries:
        d = _download([s], period="2y")
        if len(d) > 30 and (pd.Timestamp.now() - pd.to_datetime(d["date"]).max()).days < 15:
            return s, d
        if len(d):
            _last_seen[s] = (str(pd.to_datetime(d["date"]).max().date()), float(d["Close"].iloc[-1]))
    # delisted? look for the over-the-counter / bankruptcy ("Q") or foreign ("F") versions of the ticker
    if "." not in sym:
        for s in (sym + "Q", sym + "F"):
            d = _download([s], period="3mo")
            if len(d):
                _last_seen[s] = (str(pd.to_datetime(d["date"]).max().date()), float(d["Close"].iloc[-1]))
    return sym, pd.DataFrame()


def not_found_message(raw: str) -> str:
    sym = raw.upper()
    old = _last_seen.get(sym) or _last_seen.get(sym.replace(".", "-"))
    msg = f"No current price data for '{raw}'."
    if old:
        msg = (f"{sym} no longer trades on a major exchange: its last trade there was on {old[0]} at ${old[1]:.4g}. "
               "It was most likely delisted.")
    for alt in (sym + "Q", sym + "F"):
        if alt in _last_seen:
            d, px = _last_seen[alt]
            meaning = ("The 'Q' means the company is in bankruptcy; shares in bankruptcy usually end up worthless."
                       if alt.endswith("Q") else "The 'F' marks a foreign company's over-the-counter listing.")
            msg += f" It now trades over-the-counter as {alt} (last ${px:.4g} on {d}). {meaning}"
    if not old and not any(a in _last_seen for a in (sym + "Q", sym + "F")):
        msg += " Check the spelling (Canadian stocks: add .TO or .V)."
    msg += " The scanner only covers stocks listed on Nasdaq, NYSE, TSX and TSX Venture."
    return msg


def verdict(best: float, warnings: list[str], trend_up: bool) -> tuple[str, str]:
    flags = [w for w in warnings if any(k in w for k in ("distress", "manipulation", "company-specific"))]
    if flags:
        why = "; ".join(flags)
        if best >= 0.45:
            return "Avoid for now", f"The price setup scores well, but a red flag keeps it off the buy list: {why}."
        return "Avoid for now", f"Weak setup and a red flag: {why}."
    if best >= 0.45 and trend_up:
        return "Buy candidate", "Strong setup on our checks for at least one time horizon, in a rising trend."
    if best >= 0.45:
        return "Watch", "The setup scores well but the stock is still in a downtrend (below its 200-day average). Wait for the trend to turn."
    if best >= 0.32:
        return "Watch", "Some positives, but not strong enough yet. Worth watching for a better entry or confirmation."
    return "Avoid for now", "The checks do not support buying at the moment."


def proven_verdict(sym: str, close: float, old: str, old_text: str, warnings: list[str], line: float | None = None) -> tuple[str, str, dict | None]:
    """The verdict follows the two lists that passed the 10-year test. The older strategies lag the market, so a good score
    there is no longer enough to call a stock a buy candidate."""
    from . import proven
    try:
        st = json.loads(proven.STANDING_FILE.read_text())
    except (OSError, ValueError):
        return old, old_text, None
    learned = proven.load()
    x = st.get("stocks", {}).get(sym)
    info = {"date": st.get("date"), "steady": x[0] if x else None, "below_high_pct": x[1] if x else None, "leader_rank": x[2] if x else None}
    flags = [w for w in warnings if any(k in w for k in ("manipulation", "company-specific"))]
    if flags:
        return "Avoid for now", f"A red flag keeps it off the buy list: {'; '.join(flags)}.", info
    def plan(tab):
        p, wins = proven.plan(tab, learned), round(100 * proven.success_rate(tab, None, learned))
        if "trend" in p:
            t = (learned.get("lists") or {}).get(tab) or {}
            size = f": {t['avg_win_pct']:+.0f}% on average when right, {t['avg_loss_pct']:+.0f}% when wrong" if t.get("avg_win_pct") else ""
            return (f"Tested plan: buy around {close:.2f}, no fixed target, hold as long as the uptrend lasts and sell when a week closes below the 200-day average"
                    f"{f' (now {line:.2f})' if line else ''}. About {wins}% of such picks ended as winners in the 10-year test{size}.")
        return (f"Tested plan: buy around {close:.2f}, sell at {close * (1 + p['goal']):.2f} ({100 * p['goal']:+.0f}%), stop at {close * (1 - p['stop']):.2f} "
                f"(-{100 * p['stop']:.0f}%), up to 12 months; about {wins}% of such picks ended as winners in the 10-year test.")
    if x and x[2] is not None and x[2] <= proven.SIZE["leaders"][0]:
        return "Buy candidate", f"It is number {x[2]} among the Leaders today: one of the smoothest strong uptrends among the most traded stocks. {plan('leaders')}", info
    if x and x[0] is not None and x[0] >= 80 and 3 <= x[1] <= 8:
        return "Buy candidate", f"It fits the Steady list today: a calm, large company in a long uptrend, {x[1]:.0f}% below its recent high. {plan('steady')}", info
    if x and x[0] is not None and x[0] >= 80:
        why = "wait for a small dip: the Steady list buys 3-8% below the recent high" if x[1] < 3 else "the dip is deeper than the 3-8% the Steady list looks for, so let it settle first"
        return "Watch", f"A calm, steady uptrend (better than {x[0]}% of large stocks in uptrends), but {why}. It is {x[1]:.0f}% below its high now.", info
    if x and x[2] is not None and x[2] <= 60:
        return "Watch", f"A strong uptrend (number {x[2]} among the leaders), but outside the top {proven.SIZE['leaders'][0]} the app buys.", info
    if old == "Avoid for now":
        return old, old_text, info
    return "Watch", "It does not fit either list that passed the 10-year test (Steady or Leaders). Some older checks look fine, but strategies based on them lagged the market, so this is not a buy signal.", info


def run(raw: str) -> dict:
    sym, d = resolve(raw)
    now = datetime.now(ZoneInfo("America/New_York"))
    if d.empty:
        out = {"symbol": raw.upper(), "ok": False, "error": not_found_message(raw),
               "generated_et": now.strftime("%Y-%m-%d %H:%M ET")}
        return save(out)
    is_ca = sym.endswith((".TO", ".V"))
    bench = "XIU.TO" if is_ca else "SPY"
    peers = [bench, "SPY"] + list(breadth.US_SECTORS)
    long = pd.concat([d, _download([p for p in peers if p != sym], period="2y", chunk=50)], ignore_index=True)
    panel = to_panel(long)
    frames = compute_frames(panel, panel["Close"][bench] if bench in panel["Close"] else None)
    snap = snapshot(frames)
    macro_px = fetch_series(["SPY", "^GSPTSE", "FXI", "CL=F", "DX-Y.NYB", "^TNX", "HG=F", "^VIX"])
    betas = breadth.factor_betas(panel["Close"], macro_px, {c: ("CA" if c.endswith((".TO", ".V")) else "US") for c in panel["Close"].columns})
    row = snap.loc[[sym]].join(betas, how="left")
    f = fundamentals.get_fundamentals(sym, float(row.close.iloc[0]))
    ev = {**events.news(sym), **events.insider_activity(sym)}
    for k, v in {**f, **ev}.items():
        if k not in row.columns and not isinstance(v, (list, dict)):
            row[k] = v
    row["sector"] = breadth.normalize_sector(f.get("sector") or f.get("industry")) or row.get("sector_guess", pd.Series([None])).iloc[0]
    row["analyst_upside"] = (f.get("target_mean") / float(row.close.iloc[0]) - 1) if f.get("target_mean") else np.nan
    row["pe_rel_sector"] = np.nan
    row["rs5_sector"] = np.nan
    r = row.iloc[0]
    latest = {}
    try:
        latest = json.loads((DATA_DIR / "latest.json").read_text())
    except (OSError, ValueError):
        pass
    mkt = latest.get("market", {})
    regime = mkt.get("regime", "sideways_low")
    weights = learning.load_weights()
    model = learning.load_model()
    sig = strategy_signals(row).iloc[0]
    fs = factor_scores(row).iloc[0]

    # ETF look-through
    is_etf = (f.get("quote_type") == "ETF") or bool(re.search(r"\b(etf|fund|trust|ishares|spdr|vanguard)\b", str(f.get("name") or ""), re.I))
    etf_info = None
    prof = etf.profile(sym)
    if prof.get("holdings"):
        is_etf = True
        hsyms = [h["symbol"].replace(".", "-") if not re.search(r"\.[A-Z]{1,2}$", h["symbol"] or "") else h["symbol"]
                 for h in prof["holdings"][:15] if h.get("symbol")]
        hs = _download(hsyms + ([s + ".TO" for s in hsyms] if is_ca else []), period="1y", chunk=50)
        if not hs.empty:
            hp = to_panel(pd.concat([hs, long[long.symbol == bench]]))
            hsnap = snapshot(compute_frames(hp, hp["Close"][bench] if bench in hp["Close"] else None))
        else:
            hsnap = pd.DataFrame()
        etf_info = etf.analyze(sym, f.get("name") or sym, prof, hsnap, None)

    # warnings (same rules as the scan)
    warns = []
    if (r.get("beneish_m") or -9) > -1.78:
        warns.append("Beneish M-score warns of possible earnings manipulation")
    if pd.notna(r.get("altman_z")) and r["altman_z"] < 1.8:
        warns.append("Altman Z in distress zone (bankruptcy-risk model)")
    if (r.get("dilution_1y") or 0) > 0.10:
        warns.append(f"share count up {r['dilution_1y'] * 100:.0f}% in a year (dilution)")
    if (r.get("short_pct_float") or 0) > 0.2:
        warns.append(f"high short interest ({r['short_pct_float'] * 100:.0f}% of float)")
    if r.close < 5:
        warns.append("penny stock: high risk of large moves")
    if (r.get("rsi14") or 50) > 80:
        warns.append("very overbought right now (RSI above 80)")
    if f.get("next_earnings"):
        warns.append(f"next earnings around {str(f['next_earnings'])[:10]}")

    # plan per horizon
    from . import proven
    learned = proven.load()
    plans = []
    for hz in ("short", "medium", "long"):
        strats = [s for s, v in STRATEGIES.items() if hz in v["horizons"]]
        w = weights["strategy"].get(regime, {})
        vals = {s: float(sig[s]) * w.get(s, 1.0) for s in strats}
        best = max(vals, key=vals.get)
        sp = min(vals[best], 1.5) / 1.5
        fw = weights["factor"].get(hz, {})
        fp = sum(fw.get(g, 0.25) * float(fs[g]) for g in fs.index)
        comp = 0.55 * sp + 0.45 * fp
        lv = compute_levels(r.close, r.atr, hz, r.support20, r.resist60, f.get("target_mean"), r.vol60,
                            reward_r=weights.get("reward_r", {}).get(hz))
        if not lv:
            continue
        mdf = pd.DataFrame([{**{k: r.get(k) for k in learning.ML_FEATURES if k in r}, "risk_reward": lv["risk_reward"],
                             "upside": lv["upside_pct"] / 100, "horizon": hz, "strategy": best, "regime": regime}])
        pm = learning.predict(model, mdf).iloc[0]
        hr = weights["hit_rate"].get(regime, {}).get(best) or 0.45
        conf = int(np.clip(round(100 * ((0.6 * pm + 0.4 * hr) if pd.notna(pm) else hr)), 5, 95))
        if proven.status(best, learned):          # tested over 10 years: show the real share of winners
            conf = int(round(100 * proven.success_rate(best, regime, learned)))
        plans.append({"horizon": hz, "score": round(comp * 100, 1), "strategy": best, "strategy_label": STRATEGIES[best]["label"],
                      "signal": round(float(sig[best]) * 100), "confidence": conf, **lv,
                      "fit": "good" if comp >= 0.45 else ("ok" if comp >= 0.32 else "weak")})
    best_score = max((p["score"] for p in plans), default=0) / 100
    v, vtxt = verdict(best_score, warns, bool((r.dist_sma200 or -1) > 0))
    fit = None
    if not is_etf:
        d200 = float(r.dist_sma200) if pd.notna(r.dist_sma200) else None
        v, vtxt, fit = proven_verdict(sym, float(r.close), v, vtxt, warns, line=float(r.close) / (1 + d200) if d200 is not None else None)

    # dip check
    dip_out = None
    rowd = row.copy()
    rowd["causes"] = [ev.get("causes") or []]
    dd = dip.analyze(rowd, panel["Close"], macro_px, mkt) if (r.drop_atr >= 2 and r.drawdown20 <= -0.06) else pd.DataFrame()
    if not dd.empty:
        x = dd.iloc[0]
        dip_out = {"stage": x.stage, "cause_label": x.cause_label, "drop_pct": round(x.drop_total * 100, 1),
                   "external_share": round(x.external_share * 100), "checks": x.checks, "confirmations": x.confirmations}

    # plain-English findings
    g = lambda k: r.get(k) if pd.notna(r.get(k, np.nan)) else None  # noqa: E731
    find = []
    trend = ("uptrend: above its 50- and 200-day averages" if (g("dist_sma50") or 0) > 0 and (g("dist_sma200") or 0) > 0 else
             "downtrend: below its 50- and 200-day averages" if (g("dist_sma50") or 0) < 0 and (g("dist_sma200") or 0) < 0 else "mixed trend")
    find.append(("Trend", f"{trend.capitalize()}. {pct(g('ret63'))} over 3 months, {pct(g('ret252'))} over 12 months; "
                          f"{pct(g('rs63'))} vs the market over 3 months."))
    find.append(("Momentum", f"RSI {g('rsi14') or 0:.0f} ({'overbought' if (g('rsi14') or 50) > 70 else 'oversold' if (g('rsi14') or 50) < 30 else 'neutral'}); "
                             f"ADX {g('adx') or 0:.0f} ({'strong' if (g('adx') or 0) > 25 else 'weak'} trend); {(g('dist_52w_high') or 0) * 100:.0f}% from its 52-week high."))
    val = []
    for k, lab, fmt in (("pe", "P/E", "{:.1f}"), ("fwd_pe", "forward P/E", "{:.1f}"), ("pb", "P/B", "{:.1f}"), ("ev_ebitda", "EV/EBITDA", "{:.1f}")):
        if f.get(k):
            val.append(f"{lab} {fmt.format(f[k])}")
    if f.get("target_mean"):
        val.append(f"analyst target {f['target_mean']:.2f} ({(f['target_mean'] / r.close - 1) * 100:+.0f}%)")
    find.append(("Valuation", "; ".join(val) + "." if val else "Valuation data not available."))
    q = []
    for k, lab, fmt in (("rev_growth", "revenue growth", "{:+.0%}"), ("eps_growth", "earnings growth", "{:+.0%}"), ("net_margin", "net margin", "{:.0%}"),
                        ("roe", "ROE", "{:.0%}"), ("debt_to_equity", "debt/equity", "{:.2f}"), ("piotroski", "Piotroski F-score", "{:.0f}/9"),
                        ("altman_z", "Altman Z", "{:.1f}")):
        if f.get(k) is not None:
            q.append(f"{lab} {fmt.format(f[k])}")
    find.append(("Business quality", "; ".join(q) + "." if q else "Company financials not available (common for ETFs and some Canadian names)."))
    sm = []
    if ev.get("insider_buys"):
        sm.append(f"{ev['insider_buys']} insider(s) bought shares in the last 90 days")
    if f.get("inst_pct"):
        sm.append(f"institutions own {f['inst_pct'] * 100:.0f}%")
    if f.get("inst_holder_change") is not None:
        sm.append(f"big holders {'adding' if f['inst_holder_change'] > 0 else 'trimming'} ({f['inst_holder_change'] * 100:+.1f}%)")
    if g("accum_footprint"):
        sm.append("quiet accumulation (volume rising while price is flat)")
    find.append(("Smart money", "; ".join(sm) + "." if sm else "No notable insider or institutional activity found."))
    find.append(("News", (f"{ev.get('n_news', 0)} recent headlines, tone {'positive' if ev.get('sentiment', 0) > 0.2 else 'negative' if ev.get('sentiment', 0) < -0.2 else 'neutral'}"
                          + (f"; topics: {', '.join(ev['causes'])}" if ev.get("causes") else "") + ".")))
    sens = [f"{k} {r.get('beta_' + k):+.2f}" for k in ("mkt", "china", "oil", "usd", "rates", "copper") if pd.notna(r.get("beta_" + k))]
    find.append(("Sensitivities", "Moves with: " + ", ".join(sens) + " (1.0 = moves one-for-one with the market)." if sens else "n/a"))

    if not f.get("name"):
        try:
            from .universe import load_universe
            u = load_universe()
            nm = u.loc[u.symbol == sym, "name"]
            if len(nm):
                f["name"] = str(nm.iloc[0])
        except Exception:
            pass
    try:
        from .event_history import stock_big_moves
        big_moves = stock_big_moves(sym, panel["Close"][sym], panel["Close"][bench] if bench in panel["Close"] else None,
                                    name=f.get("name"))
    except Exception as e:
        log.warning("big moves failed: %s", e)
        big_moves = {}
    history_out = {}
    try:   # 5-year history: this stock's own story + the tested rules it matches today
        from . import history as mh
        hres = mh.load()
        history_out = mh.lookup(sym, hres)
        _, notes = mh.apply_rules(row, hres.get("rules") or [])
        history_out["rule_notes"] = [x for v in notes.values() for x in v]
        if history_out["rule_notes"]:
            find.append(("5-year history", "; ".join(history_out["rule_notes"]).capitalize() + "."))
        if history_out.get("cases"):
            c0 = history_out["cases"][0]
            find.append(("Its own history", f"{c0['start'][:7]} to {c0['end'][:7]}: {c0['headline']} Lesson: {c0['lesson']}"))
    except Exception as e:
        log.warning("history lookup failed: %s", e)
    hist = panel["Close"][sym].dropna().tail(130)
    out = {"ok": True, "symbol": sym, "name": f.get("name") or sym, "sector": r.get("sector"), "is_etf": is_etf,
           "currency": "CAD" if is_ca else "USD", "price": float(r.close), "generated_et": now.strftime("%Y-%m-%d %H:%M ET"),
           "verdict": v, "verdict_text": vtxt, "market_regime": regime, "market_risk": mkt.get("risk_score"),
           "plans": plans, "proven_fit": fit, "findings": [{"title": t, "text": x} for t, x in find], "warnings": warns,
           "factor_scores": {k: round(float(x) * 100) for k, x in fs.items()},
           "best_reason": reasons(r, max(plans, key=lambda p: p["score"])["strategy"]) if plans else "",
           "dip": dip_out, "etf": etf_info, "big_moves": big_moves, "history": history_out, "headlines": ev.get("headlines", []),
           "chart": {"dates": [str(x.date()) for x in hist.index], "close": [round(float(x), 4) for x in hist.values]},
           "disclaimer": DISCLAIMER}
    return save(out)


def pct(x):
    return "n/a" if x is None else f"{x * 100:+.1f}%"


def save(out: dict) -> dict:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^A-Z0-9.\-]", "", out["symbol"].upper()) or "UNKNOWN"
    (OUT_DIR / f"{name}.json").write_text(json.dumps(_clean(out), separators=(",", ":")))
    idx_path = OUT_DIR / "index.json"
    try:
        idx = json.loads(idx_path.read_text())
    except (OSError, ValueError):
        idx = []
    idx = [i for i in idx if i.get("symbol") != name]
    idx.insert(0, {"symbol": name, "name": out.get("name"), "verdict": out.get("verdict"), "generated_et": out["generated_et"],
                   "requested": out.get("requested")})
    idx_path.write_text(json.dumps(idx[:60], indent=0))
    log.info("Analysis saved: %s -> %s", name, out.get("verdict") or out.get("error"))
    return out


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("yfinance", "urllib3", "peewee"):
        logging.getLogger(noisy).setLevel(logging.CRITICAL)
    raw = (sys.argv[1] if len(sys.argv) > 1 else "").strip()
    if not re.fullmatch(r"[A-Za-z0-9.\-^=]{1,15}", raw):
        raise SystemExit("Please give a valid ticker, e.g. IONQ or SHOP.TO")
    out = run(raw)
    print(json.dumps({k: out.get(k) for k in ("symbol", "verdict", "verdict_text", "error")}, indent=1))
    for p in out.get("plans", []):
        print(p["horizon"], p["strategy_label"], p["score"], p["entry"], p["target"], p["stop"], p["confidence"])
    for fnd in out.get("findings", []):
        print("-", fnd["title"], ":", fnd["text"])


if __name__ == "__main__":
    main()
