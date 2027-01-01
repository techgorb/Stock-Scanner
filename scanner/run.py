"""Main entry point: python -m scanner.run  (runs the full daily scan and writes data/*.json)."""
from __future__ import annotations

import argparse
import json
import logging
import re
import time
from datetime import date, datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from . import backtest, breadth, dip, etf, events, fundamentals, learning, macro, portfolio, proven
from .config import (ALPHAVANTAGE_KEY, DATA_DIR, DISCLAIMER, FINNHUB_KEY, FMP_KEY, FRED_KEY, MIN_DOLLAR_VOL,
                     MIN_DOLLAR_VOL_CA, MIN_DOLLAR_VOL_ETF, MIN_DOLLAR_VOL_PENNY, MIN_DOLLAR_VOL_PENNY_CA, MIN_HISTORY_DAYS, MIN_PRICE_PENNY,
                     PASS2_CANDIDATES, PENNY_PRICE, SEC_USER_AGENT, TOP_N)
from .indicators import compute_frames, snapshot
from .levels import REWARD_R as REWARD_R_DEF, compute_levels
from .prices import complete_last_day, load_prices, to_panel
from .strategies import STRATEGIES, factor_scores, reasons, strategy_signals
from .universe import company_ids, load_universe, main_listing

log = logging.getLogger("scanner")
MIN_UPSIDE = {"short": 4.0, "medium": 8.0, "long": 12.0}
TABS = {"leaders": "Leaders", "steady": "Steady", "short": "Short term", "medium": "Medium term", "long": "Long term", "etf": "ETFs", "income": "Income ETFs",
        "speculative": "Speculative", "dip": "Dip & Reversal", "turnaround": "Turnaround"}
# Income-type funds (covered-call, bond, dividend, utilities, low-volatility...) go to their own "Income ETFs" list.
# A 6-year test showed the main ETF list does much better ranked by 12-month momentum among stock ETFs above their
# 200-day average (+1.6% vs the S&P 500 every 3 months, ahead in 5 of 6 years) than with income funds mixed in (+0.15%).
INCOME_ETF = re.compile(r"covered call|premium|income|yield|bond|treasury|t-bill|money market|aggregate|corporate|municipal|preferred|"
                        r"utilit|low vol|minimum vol|min vol|dividend|infrastructure|cash|short term|ultra.?short|floating", re.I)
# not stock funds: single-stock / weekly-pay products, futures-based commodity funds, crypto, bullion, volatility products
NONSTOCK_ETF = re.compile(r"weekly ?pay|single.?stock|\b\d(\.\d+)?x\b|commodit|futures|oil fund|gas fund|\blp\b|bitcoin|ethereum|ether\b|crypto|"
                          r"gold trust|silver trust|physical|bullion|freight|breakwave|volatility|vix|"
                          # inverse / bear funds and option-income funds built on one stock (YieldMax-style)
                          r"inverse|\bbear\b|\bshort (?!term|duration|maturity|treasur|bond|-)|option income strategy|yieldmax", re.I)
EXPERIMENTAL_N = 5      # lists that lag in the weekly 10-year test stay visible (and keep being measured) but only with a few picks
DIP_SECTOR_CAP = 5      # at most 5 Dip & Reversal stocks from one sector (same returns in a 6-year test, far less concentration)


def _s(v):
    """First usable string (pandas NaN is truthy, so check explicitly)."""
    return v if isinstance(v, str) and v else None


def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        return None if (np.isnan(o) or np.isinf(o)) else round(float(o), 4)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, (pd.Timestamp, date, datetime)):
        return o.isoformat()[:10]
    return o


def etf_flows(total_assets: dict, prices: dict) -> dict:
    """Track ETF net assets each run; flow = asset growth beyond the price change over ~1 month."""
    path = DATA_DIR / "etf_assets.csv"
    today = date.today().isoformat()
    hist = pd.read_csv(path) if path.exists() else pd.DataFrame(columns=["date", "symbol", "total_assets", "close"])
    new = pd.DataFrame([{"date": today, "symbol": s, "total_assets": v, "close": prices.get(s)}
                        for s, v in total_assets.items() if v and prices.get(s)])
    hist = pd.concat([hist[hist.date != today], new], ignore_index=True)
    hist = hist[pd.to_datetime(hist.date) >= pd.Timestamp(today) - pd.Timedelta(days=120)]
    hist.to_csv(path, index=False)
    out = {}
    cutoff = (pd.Timestamp(today) - pd.Timedelta(days=28)).date().isoformat()
    for s, g in hist.groupby("symbol"):
        old = g[g.date <= cutoff]
        now = g[g.date == today]
        if len(old) and len(now):
            o, n = old.iloc[-1], now.iloc[0]
            if o.total_assets and o.close:
                out[s] = (n.total_assets / o.total_assets) / (n.close / o.close) - 1
    return out


def prefilter(long: pd.DataFrame, uni: pd.DataFrame) -> pd.DataFrame:
    g = long.sort_values("date").groupby("symbol")
    last = g.tail(20).assign(dv=lambda d: d.Close * d.Volume).groupby("symbol").agg(
        price=("Close", "last"), dv=("dv", "mean"), zero=("Volume", lambda v: int((v.fillna(0) <= 0).sum())))
    last["n"] = g.size()
    m = uni.set_index("symbol").join(last, how="inner")
    if "cef" not in m:
        m["cef"] = False
    m = m[(m.n >= MIN_HISTORY_DAYS) & (m.zero <= 3) & (~m.leveraged) & (~m.cef.fillna(False).astype(bool))]
    is_ca = m.country == "CA"
    etf_ok = m.etf & (m.dv >= MIN_DOLLAR_VOL_ETF * np.where(is_ca, 0.25, 1))
    penny_ok = (~m.etf) & (m.price < PENNY_PRICE) & (m.price >= MIN_PRICE_PENNY) & (m.dv >= np.where(is_ca, MIN_DOLLAR_VOL_PENNY_CA, MIN_DOLLAR_VOL_PENNY)) & (~m.spac) & (~m.deficient)
    main_ok = (~m.etf) & (m.price >= PENNY_PRICE) & (m.dv >= np.where(is_ca, MIN_DOLLAR_VOL_CA, MIN_DOLLAR_VOL)) & (~m.spac)
    m["bucket"] = np.select([etf_ok, penny_ok, main_ok], ["etf", "speculative", "main"], "drop")
    stock = m.bucket.isin(["main", "speculative"])
    only = main_listing(m.index[stock], m["name"][stock], m.dv[stock])
    m.loc[only.index[~only], "bucket"] = "drop"          # CNI is CNR.TO, GOOG is GOOGL: every company only once, with its most traded listing
    m = m[m.bucket != "drop"]
    log.info("Pass 1 prefilter: %d liquid (%d main, %d ETF, %d speculative); %d second listings left out", len(m), (m.bucket == "main").sum(),
             (m.bucket == "etf").sum(), (m.bucket == "speculative").sum(), int((~only).sum()))
    return m


def build_features(long, meta):
    """Indicators per market (US and CA calendars differ), combined into one snapshot."""
    snaps, closes, panels = [], [], []
    for country, bench in (("US", "SPY"), ("CA", "XIU.TO")):
        syms = list(meta.index[meta.country == country])
        if bench not in syms and bench in long.symbol.values:
            syms.append(bench)
        if not syms:
            continue
        p = to_panel(long[long.symbol.isin(syms)])
        fr = compute_frames(p, p["Close"][bench] if bench in p["Close"] else None)
        if bench in p["Close"]:
            fr.update(proven.extra_frames(p["Close"], fr["vol60"], p["Close"][bench]))
        snap = snapshot(fr)
        snap["rs5"] = fr["ret5"].iloc[-1]
        snaps.append(snap)
        closes.append(p["Close"])
        panels.append((p, fr))
    snap = pd.concat(snaps)
    snap = snap[~snap.index.duplicated()]
    close = pd.concat(closes, axis=1).sort_index()
    close = close.loc[:, ~close.columns.duplicated()]
    panel = {k: pd.concat([pp[k] for pp, _ in panels], axis=1).sort_index() for k in ("Open", "High", "Low", "Close", "Volume")}
    panel = {k: v.loc[:, ~v.columns.duplicated()] for k, v in panel.items()}
    return snap, close, panel, panels


def _adjust(feat: pd.DataFrame, horizon: str, mac: dict, earn: dict) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Risk adjustments: earnings proximity, global shocks via factor betas, events, accounting flags."""
    mult = pd.Series(1.0, index=feat.index)
    tighten = pd.Series(1.0, index=feat.index)
    flags = pd.Series([[] for _ in range(len(feat))], index=feat.index, dtype=object)
    today = date.today()

    def flag(mask, text, m=1.0, t=1.0):
        nonlocal mult, tighten
        mask = mask.fillna(False) if hasattr(mask, "fillna") else mask
        mult[mask] *= m
        tighten[mask] *= t
        for s in feat.index[mask]:
            flags[s] = flags[s] + [text]

    days_to_earn = pd.Series({s: (date.fromisoformat(str(earn.get(s) or feat.at[s, "next_earnings"])[:10]) - today).days
                              for s in feat.index if (earn.get(s) or (isinstance(feat.at[s, "next_earnings"], str) if "next_earnings" in feat else False))},
                             dtype=float).reindex(feat.index)
    feat["days_to_earnings"] = days_to_earn
    soon = (days_to_earn >= 0) & (days_to_earn <= (10 if horizon == "short" else 5))
    flag(soon, "earnings within 10 days" if horizon == "short" else "earnings soon", 0.45 if horizon == "short" else 0.9)
    sh = mac.get("shocks", {})
    b = lambda k: feat.get(f"beta_{k}", pd.Series(np.nan, index=feat.index))  # noqa: E731
    if sh.get("china", 0) < 0:
        flag(b("china") > 0.25, "sensitive to China sell-off", 0.8, 0.8)
    if sh.get("oil", 0) < 0:
        flag(b("oil") > 0.15, "sensitive to falling oil", 0.85, 0.85)
    if sh.get("oil", 0) > 0:
        flag(b("oil") < -0.15, "hurt by rising oil", 0.85, 0.85)
    if sh.get("usd", 0) > 0:
        flag(b("usd") < -0.3, "hurt by stronger US dollar", 0.85, 0.85)
    if sh.get("rates", 0) > 0:
        flag(b("rates") < -0.5, "sensitive to rising yields", 0.85, 0.85)
    if sh.get("copper", 0) < 0:
        flag(b("copper") > 0.2, "sensitive to copper drop", 0.85, 0.85)
    snt = (mac.get("sentiment") or {}).get("score")
    if snt is not None and horizon == "short":
        # contrarian tilt: in extreme greed demand more (chasing is riskier); in extreme fear oversold bounces work better
        if snt >= 78:
            mult *= 0.93
        elif snt <= 22:
            mult[feat.rsi14 < 35] *= 1.08
    if horizon == "short" and mac.get("events_near"):
        mult *= 0.92
    if horizon == "short" and mac.get("risk_score", 0) >= 60:
        mult *= 0.85
        tighten *= 0.9
    flag(feat.get("beneish_m", pd.Series(np.nan, index=feat.index)) > -1.78, "Beneish M-score warns of possible earnings manipulation", 0.8)
    # the Altman score was made for industrial companies: banks, REITs and utilities always look "distressed" on it
    industrial = ~feat.get("sector", pd.Series("", index=feat.index)).isin(["Financial Services", "Real Estate", "Utilities"])
    flag((feat.get("altman_z", pd.Series(np.nan, index=feat.index)) < 1.8) & industrial, "Altman Z in distress zone", 0.85 if horizon != "short" else 0.95)
    flag(feat.get("dilution_1y", pd.Series(np.nan, index=feat.index)) > 0.10, "share count up >10% in a year (dilution)", 0.85)
    crowded = (feat.get("inst_pct", pd.Series(np.nan, index=feat.index)) > 0.95) | ((feat.rsi14 > 80) & (feat.dist_sma50 > 0.25))
    flag(crowded, "crowded / extended (over-owned or far above trend)", 0.9)
    flag(feat.get("short_pct_float", pd.Series(np.nan, index=feat.index)) > 0.2, "high short interest (volatile, squeeze risk)", 0.95)
    if today.month == 12 and horizon == "short":
        flag((feat.ret252 < -0.25), "December tax-loss selling pressure", 0.85)
    if today.month == 1 and today.day <= 20 and horizon == "short":
        mult[(feat.ret252 < -0.25) & (feat.dist_sma20 > 0)] *= 1.05   # January effect rebound
    return mult, tighten, flags


def _context_reason(r, fit_w, labels) -> str:
    out = []
    sr = r.get("sector_rank")
    if pd.notna(sr) and isinstance(r.get("sector"), str):
        if sr >= 0.75:
            out.append(f"its sector ({r['sector']}) is one of the strongest right now")
        elif sr <= 0.25:
            out.append(f"note: its sector ({r['sector']}) is one of the weakest right now")
    if fit_w:
        from .context import fit_reasons
        fr = fit_reasons(r, fit_w, labels or {})
        if fr and (r.get("trend_fit") or 0) >= 0.6:
            out.append("matches what is working in the market now (" + ", ".join(fr) + ")")
    return (" " + "; ".join(out)[0].upper() + "; ".join(out)[1:] + ".") if out else ""


def _details(sym: str, r: pd.Series, fsc: pd.DataFrame, earn: dict) -> dict:
    """Everything the site shows about a pick besides its plan."""
    return {"factor_scores": {g: round(float(fsc.at[sym, g]) * 100) for g in fsc.columns},
            "pe": r.get("pe"), "fwd_pe": r.get("fwd_pe"), "piotroski": r.get("piotroski"), "altman_z": r.get("altman_z"),
            "fund": {k: r.get(k) for k in ("rev_growth", "eps_growth", "net_margin", "roe", "debt_to_equity", "current_ratio", "pb",
                                           "ev_ebitda", "peg", "market_cap", "target_mean", "rec_mean", "n_analysts", "inst_pct",
                                           "inst_holder_change", "insider_buys", "insider_recent_buy", "short_pct_float", "div_yield",
                                           "sentiment", "eps_rev_30d", "last_surprise", "beneish_m", "dilution_1y")
                     if not isinstance(r.get(k), (list, dict))},
            "headlines": (r.get("headlines") or [])[:4] if isinstance(r.get("headlines"), list) else [],
            "rsi14": round(float(r.rsi14), 1) if pd.notna(r.rsi14) else None, "ret_3m_pct": round(float(r.ret63) * 100, 1) if pd.notna(r.ret63) else None,
            "dollar_volume_m": round(float(r.dollar_vol) / 1e6, 1), "next_earnings": earn.get(sym) or r.get("next_earnings"),
            "beta_mkt": r.get("beta_mkt"), "beta_china": r.get("beta_china")}


def proven_rows(tab: str, syms: list[str], feat: pd.DataFrame, fsc: pd.DataFrame, learned: dict, regime: str, mac: dict, earn: dict) -> list[dict]:
    """The lists that passed the 10-year test, with their tested plan. Order and choice come from proven.py only: news and
    fundamentals could not be tested, so they add warnings but never change the ranking."""
    syms = [s for s in syms if s in feat.index]          # all among the 1,000 most traded stocks: no extra spread check needed
    if not syms:
        return []
    p = proven.plan(tab, learned)
    rate = proven.success_rate(tab, regime, learned)
    f = feat.loc[syms].copy()
    _, _, flags = _adjust(f, "long", mac, earn)
    out = []
    for i, sym in enumerate(syms):
        r = f.loc[sym]
        lv = proven.levels(float(r.close), p, line=float(r.close) / (1 + float(r.dist_sma200)))
        out.append({"symbol": sym, "name": _s(r.get("name")) or _s(r.get("uname")), "exchange": r.get("exchange"), "country": r.get("country"),
                    "sector": r.get("sector"), **lv, "confidence": int(round(100 * rate)), "score": round(100 - i * 100 / (2 * len(syms)), 1),
                    "strategy": tab, "strategy_label": proven.LABELS[tab], "reason": proven.reason(tab, r, learned, p, rate), "history_notes": [],
                    "sector_rank": None if pd.isna(r.get("sector_rank")) else round(float(r.get("sector_rank")), 2), "sector_etf": r.get("sector_etf"),
                    "trend_fit": round(float(r.get("trend_fit", 0.5)), 2), "warnings": list(flags[sym]),
                    "position_size_pct": 5.0, **_details(sym, r, fsc, earn)})          # 20 equal places, as in the 10-year replay
    return out


def score_tab(feat, sig, fsc, tab, horizon, strategies, weights, regime, mac, earn, model, close, n=TOP_N, sector_cap=3,
              etf_info=None, fit_w=None, trait_labels=None, hist_rules=None, learned=None):
    wts = weights["strategy"].get(regime, {})
    fw = weights["factor"].get(tab, weights["factor"].get(horizon, {}))
    strat_mat = pd.DataFrame({s: sig[s] * wts.get(s, 1.0) for s in strategies})
    best = strat_mat.idxmax(axis=1)
    strat_part = strat_mat.max(axis=1).clip(0, 1.5) / 1.5
    fac_part = sum(fw.get(g, 0.25) * fsc[g] for g in fsc.columns)
    comp = 0.55 * strat_part + 0.45 * fac_part
    if tab == "etf":      # tested: 12-month momentum among stock ETFs above their 200-day average
        mom = pd.to_numeric(feat.get("mom_12_1", pd.Series(np.nan, index=feat.index)), errors="coerce")
        comp = (0.3 + 0.7 * mom.rank(pct=True)).where((feat.dist_sma200 > 0) & mom.notna(), 0.0)
        best = pd.Series("momentum_12_1", index=feat.index)
        strat_part = pd.Series(1.0, index=feat.index)
    mult, tighten, flags = _adjust(feat, horizon, mac, earn)
    comp = comp * mult * (strat_part > 0.05)
    # sector strength: stocks in leading sectors tend to keep leading (rank 1 = best sector, 0 = worst)
    srank = pd.to_numeric(feat.get("sector_rank", pd.Series(np.nan, index=feat.index)), errors="coerce").fillna(0.5)
    sfav = pd.to_numeric(feat.get("sector_favored", pd.Series(0.0, index=feat.index)), errors="coerce").fillna(0)
    comp = comp * (0.85 + 0.30 * srank) * (1 + 0.03 * sfav)
    # what's working now: traits that led the whole market over the last 3 months
    tfit = pd.to_numeric(feat.get("trend_fit", pd.Series(0.5, index=feat.index)), errors="coerce").fillna(0.5)
    comp = comp * (0.90 + 0.20 * tfit)
    # 5-year history: patterns that kept failing (or working) across years nudge the score; risky patterns get a note
    hist_notes = {}
    if hist_rules and tab not in ("etf", "income"):
        from .history import apply_rules
        try:
            hmult, hist_notes = apply_rules(feat, hist_rules)
            comp = comp * hmult.reindex(comp.index).fillna(1.0)
        except Exception as e:
            log.warning("history rules failed: %s", e)
    if tab in ("etf", "income") and etf_info:
        # what the fund holds matters as much as its chart: fees, size, concentration and the health of its holdings
        q = pd.Series({k: v.get("quality", 0.5) for k, v in etf_info.items()}).reindex(comp.index).fillna(0.45)
        # main ETF list: momentum leads (tested); fund quality only breaks near-ties. Income list: quality matters more.
        comp = comp * ((0.85 + 0.3 * q) if tab == "etf" else (0.4 + 1.2 * q))
        lev = [k for k, v in etf_info.items() if v.get("leveraged")]
        comp[comp.index.isin(lev)] = 0
    ranked = feat.assign(score=comp, strategy=best, warn_flags=flags, tighten=tighten).sort_values("score", ascending=False)
    # learned success model re-ranks candidates (only as far as it has proven better than chance out of sample)
    if model and model.get("auc", 0.5) >= 0.55 and len(ranked):
        top = ranked.head(n * 8)
        mfe = top.assign(risk_reward=REWARD_R_DEF.get(horizon, 2.0), upside=0.1, horizon=horizon, strategy=top.strategy, regime=regime)
        p = learning.predict(model, mfe)
        ranked.loc[top.index, "score"] = top.score * (0.7 + 0.6 * p.fillna(model.get("base_rate", 0.5)))
        ranked = ranked.sort_values("score", ascending=False)
    ranked = ranked[ranked.score > 0.15]
    if tab not in ("etf", "income") and "quote_type" in ranked:
        ranked = ranked[ranked.quote_type.isna() | (ranked.quote_type == "EQUITY")]
    if tab in ("etf", "income"):
        ranked = ranked[ranked.vol60 >= 0.07]          # skip cash / short-bond funds
    else:
        ranked = ranked[ranked.vol60 >= 0.10]
    ranked = ranked[[portfolio.liquidity_ok(r, tab == "speculative") for _, r in ranked.iterrows()]]
    ov = (lambda a, b: etf.overlap(etf_info.get(a, {}), etf_info.get(b, {}))) if (tab in ("etf", "income") and etf_info) else None
    chosen = portfolio.select(ranked.head(n * 8), close, n, sector_cap,
                              max_corr=0.92 if tab in ("etf", "income") else 0.85, sector_col="sector", overlap=ov,
                              max_per_strategy=max(3, int(n * 0.6)))
    rows = []
    for sym, r in chosen.iterrows():
        lv = compute_levels(r.close, r.atr, horizon, r.support20, r.resist60, r.get("target_mean"), r.vol60,
                            stop_tighten=float(r.tighten), reward_r=weights.get("reward_r", {}).get(tab))
        if tab == "etf":                 # plan from the weekly 10-year test
            lv = proven.levels(float(r.close), proven.plan("etf", learned))
        if not lv or lv["upside_pct"] < MIN_UPSIDE[horizon] * (0.6 if tab in ("etf", "income") else 1):
            continue
        rows.append((sym, r, lv))
    if not rows:
        return []
    # confidence: success model + learned hit rate for strategy/regime, nudged by rank
    mdf = pd.DataFrame([{**{k: r.get(k) for k in learning.ML_FEATURES if k in r}, "risk_reward": lv["risk_reward"],
                         "upside": lv["upside_pct"] / 100, "horizon": horizon, "strategy": r.strategy, "regime": regime}
                        for sym, r, lv in rows], index=[s for s, _, _ in rows])
    pm = learning.predict(model, mdf)
    out = []
    for i, (sym, r, lv) in enumerate(rows):
        hr = weights["hit_rate"].get(regime, {}).get(r.strategy) or weights.get("neutral_rate", 0.45)
        p = (0.6 * pm[sym] + 0.4 * hr) if pd.notna(pm[sym]) else hr
        p *= 0.9 + 0.2 * (1 - i / max(len(rows), 1))
        # confidence = how often such picks ended as winners in the 10-year test (the model's guess only where there is no test)
        key = "etf" if tab == "etf" else tab if tab == "speculative" else None if tab == "income" else r.strategy
        if key and (((learned or {}).get("lists") or {}).get(key) or {}).get("win_rate") is not None:
            p = proven.success_rate(key, regime, learned)
        conf = int(np.clip(round(p * 100), 5, 95))
        spec = tab == "speculative"
        out.append({
            "symbol": sym, "name": _s(r.get("name")) or _s(r.get("uname")), "exchange": r.get("exchange"), "country": r.get("country"),
            "sector": r.get("sector"), "price": round(float(r.close), 4), **lv,
            "confidence": conf, "score": round(float(r.score) * 100, 1), "strategy": r.strategy,
            "strategy_label": STRATEGIES[r.strategy]["label"],
            "reason": ((etf.describe(etf_info[sym]) + " ") if (etf_info and sym in etf_info) else "") + reasons(r, r.strategy)
                      + _context_reason(r, fit_w, trait_labels)
                      + ((" " + "; ".join(hist_notes[sym])[0].upper() + "; ".join(hist_notes[sym])[1:] + ".") if sym in hist_notes else ""),
            "history_notes": hist_notes.get(sym, []),
            "sector_rank": None if pd.isna(r.get("sector_rank")) else round(float(r.get("sector_rank")), 2),
            "sector_etf": r.get("sector_etf"), "trend_fit": round(float(r.get("trend_fit", 0.5)), 2),
            "warnings": list(r.warn_flags), "position_size_pct": portfolio.position_size(lv["entry"], lv["stop"], mac["risk_score"], spec),
            **_details(sym, r, fsc, earn),
            "etf": etf_info.get(sym) if etf_info else None,
            "_ml": {k: (None if pd.isna(v) else float(v)) for k, v in mdf.loc[sym].items() if k in learning.ML_FEATURES},
        })
    return out


def run(skip_backtest: bool = False, force_backtest: bool = False) -> dict:
    t0 = time.time()
    now_et = datetime.now(ZoneInfo("America/New_York"))
    hm = (now_et.hour, now_et.minute)
    session = "pre-market" if hm < (9, 30) else ("intraday" if hm < (16, 0) else "after close")
    keys = {"FINNHUB_API_KEY": bool(FINNHUB_KEY), "FMP_API_KEY": bool(FMP_KEY), "ALPHAVANTAGE_API_KEY": bool(ALPHAVANTAGE_KEY),
            "FRED_API_KEY": bool(FRED_KEY), "SEC_USER_AGENT": bool(SEC_USER_AGENT)}
    log.info("Keys present: %s", {k: v for k, v in keys.items()})

    # ---------------- pass 1: universe + bulk prices + technicals
    uni = load_universe()
    long = load_prices(list(uni.symbol))
    meta = prefilter(long, uni)
    keep = set(meta.index) | {"SPY", "XIU.TO"} | set(breadth.US_SECTORS) | set(breadth.CA_SECTORS)
    long = complete_last_day(long[long.symbol.isin(keep)])
    meta = uni.set_index("symbol").loc[[s for s in uni.symbol if s in keep]].join(meta[["bucket"]], how="left")
    meta["bucket"] = meta["bucket"].fillna("ref")
    snap, close, panel, market_panels = build_features(long, meta)
    snap = snap.join(meta[["name", "exchange", "country", "etf", "bucket"]].rename(columns={"name": "uname"}))

    # ---------------- layer 1/2: macro, breadth, sectors, betas
    common_us = list(meta.index[(meta.bucket == "main") & (meta.country == "US")])
    br = breadth.market_breadth(snap, {"close": close, "sma50": close.rolling(50).mean()}, common_us)
    mac = macro.analyze(br)
    macro_px = mac.pop("_px")
    rot = breadth.sector_rotation(snap, macro_px, mac["trend"])
    betas = breadth.factor_betas(close[[c for c in close.columns if c in snap.index]], macro_px,
                                 meta["country"].to_dict())
    snap = snap.join(betas)
    regime = mac["regime"]
    weights = learning.load_weights()
    learned = proven.load()            # weekly 10-year test: success rates, plans, which lists lag
    size = lambda tab, n=TOP_N: EXPERIMENTAL_N if proven.status(tab, learned) == "lagging" else n  # noqa: E731

    # ---------------- whole-market learning, part 1 (before ranking, so "what's working now" can shape the picks)
    from . import context
    from . import market_learning as ml
    mkt_samples, mkt_info = None, {}
    vix_series = macro_px["^VIX"] if "^VIX" in macro_px else pd.Series(dtype=float)
    sector_map = {sym: breadth.SECTOR_TO_ETF.get(g) for sym, g in snap.get("sector_guess", pd.Series(dtype=object)).items()
                  if isinstance(g, str)}
    try:
        us_p, us_f = market_panels[0]
        main_us = [c for c in us_f["close"].columns if meta.get("bucket", pd.Series()).get(c) == "main"]
        mkt_samples = ml.build_samples(us_f, us_p, main_us, us_p["Close"]["SPY"], vix_series, sector_map=sector_map)
        mkt_info = {"n_samples": int(len(mkt_samples)), "factors": ml.factor_leadership(mkt_samples)}
    except Exception as e:
        log.warning("whole-market learning failed: %s", e)
    traits = (mkt_info.get("factors") or {}).get("traits", [])
    mctx = context.market_features(br, snap, mac.get("vix"))

    # ---------------- pass 1 ranking -> pass 2 candidate list
    sig1 = strategy_signals(snap)
    fs1 = factor_scores(snap)
    pre = 0.6 * sig1.max(axis=1) + 0.4 * fs1["technical"]
    sec1 = context.sector_strength(snap, snap, rot.get("favored"))
    pre = pre * (0.9 + 0.2 * sec1["sector_rank"].reindex(pre.index).fillna(0.5))
    main = snap[snap.bucket == "main"]
    dipc = main[(main.drop_atr >= 2) & (main.was_above200 > 0) & (main.drawdown20 <= -0.06)]
    cand = list(pre.loc[main.index].nlargest(PASS2_CANDIDATES - 60).index)
    cand += [s for s in dipc.sort_values("drop_atr", ascending=False).index[:60] if s not in cand]
    # turnarounds: crashed stocks climbing back above their 200-day average (tested rule, see turnaround.py)
    from . import turnaround
    ta_feat = pd.DataFrame()
    try:
        liq_main = main[(main.dollar_vol > MIN_DOLLAR_VOL) & (main.close > 3)]
        ta_feat = turnaround.features(close, panel["Volume"], list(liq_main.index))
        ta_hit = ta_feat[turnaround.signal(ta_feat)].sort_values("ta_vol_ratio", ascending=False)
        cand += [s for s in ta_hit.index[:40] if s not in cand]
        log.info("Turnaround: %d stocks match the rule", len(ta_hit))
    except Exception as e:
        log.warning("turnaround scan failed: %s", e)
    # the lists that passed the 10-year test: chosen from every liquid stock with at least a year of history
    psyms = {t: [] for t in proven.TABS}
    try:
        aged = main[(main.n_days > proven.MIN_AGE_DAYS) & (main.vol60 >= 0.10)]
        psyms = proven.pick_lists(aged, aged["sector_guess"] if "sector_guess" in aged else pd.Series(index=aged.index, dtype=object))
        cand += [x for t in proven.TABS for x in psyms[t] if x not in cand]
        ranks = proven.standing(aged)
        ids = company_ids(uni.symbol[~uni.etf], uni["name"][~uni.etf])
        by_company = {ids[x]: v for x, v in ranks.items()}
        ranks.update({x: by_company[c] for x, c in ids.items() if x not in ranks and c in by_company})       # CNI stands where CNR.TO stands
        proven.STANDING_FILE.write_text(json.dumps({"date": now_et.strftime("%Y-%m-%d"), "stocks": ranks}, separators=(",", ":")))
        log.info("Proven lists: %s (from %d stocks)", {t: len(v) for t, v in psyms.items()}, len(aged))
    except Exception as e:
        log.warning("proven lists failed: %s", e)
    spec_c = list(pre.loc[snap.index[snap.bucket == "speculative"]].nlargest(40).index)
    etf_all = snap[snap.bucket == "etf"]
    is_inc = etf_all.uname.astype(str).str.contains(INCOME_ETF)
    non_stock = etf_all.uname.astype(str).str.contains(NONSTOCK_ETF) | etf_all.get("name", pd.Series("", index=etf_all.index)).astype(str).str.contains(NONSTOCK_ETF)
    eq = etf_all[~is_inc & ~non_stock & (etf_all.dist_sma200 > 0)]
    etf_c = list(eq.mom_12_1.dropna().nlargest(45).index)
    etf_c += [x for x in pre.loc[etf_all.index[is_inc & ~non_stock]].nlargest(20).index if x not in etf_c]
    pass2 = cand + spec_c
    log.info("Pass 2: %d stock candidates (+%d ETFs)", len(pass2), len(etf_c))

    # ---------------- pass 2: fundamentals, events, smart money
    fund = fundamentals.fetch_many(pass2, snap.close.to_dict())
    earn = events.earnings_calendar()
    reported = events.recent_reporters()
    ev = events.gather(pass2, with_options=cand[:40])
    shortvol = events.finra_short_volume()
    efund = fundamentals.fetch_many(etf_c, snap.close.to_dict(), fmp_budget=0)
    fund.update(efund)
    flows = etf_flows({s: (efund.get(s) or {}).get("total_assets_etf") for s in etf_c}, snap.close.to_dict())
    try:   # average tone of recent headlines across the candidates = news sentiment of the market
        tones = [float(v["sentiment"]) for v in ev.values() if v.get("n_news") and isinstance(v.get("sentiment"), (int, float))]
        if tones and mac.get("sentiment") is not None:
            mac["sentiment"]["news_tone"] = round(float(np.mean(tones)), 3)
    except Exception as e:
        log.warning("news tone failed: %s", e)
    fdf = pd.DataFrame.from_dict(fund, orient="index")
    edf = pd.DataFrame.from_dict(ev, orient="index")
    feat = snap.loc[pass2 + etf_c].copy()
    for extra in (fdf, edf):
        if not extra.empty:
            feat = feat.join(extra[[c for c in extra.columns if c not in feat.columns]], how="left")
    if not shortvol.empty:
        feat = feat.join(shortvol, how="left")
    feat["etf_flow"] = pd.Series(flows, dtype=float).reindex(feat.index)
    if reported:
        feat["reported_recently"] = [1.0 if s in reported else (0.0 if not s.endswith((".TO", ".V")) else np.nan) for s in feat.index]
    for c in ("sector", "name", "pe", "target_mean", "next_earnings", "inst_pct"):
        if c not in feat:
            feat[c] = np.nan
    if "industry" in feat:   # Finnhub / SEC give an industry only: translate it into a sector
        feat["sector"] = [s if isinstance(s, str) and s else (breadth.normalize_sector(i) if isinstance(i, str) and i else None)
                          for s, i in zip(feat.sector, feat.industry)]
    feat["sector"] = [breadth.normalize_sector(s) if isinstance(s, str) and s else
                      ("ETF" if e else (g if isinstance(g, str) and gc > 0.2 else "Unknown"))
                      for s, e, g, gc in zip(feat.sector, feat.etf, feat.sector_guess, feat.sector_corr.fillna(0))]
    feat.loc[feat.etf == True, "sector"] = "ETF"  # noqa: E712
    unknown = [sym for sym in feat.index[feat.sector == "Unknown"]][:150]
    for sym in unknown:
        sec = fundamentals.sector_lookup(sym)
        if sec:
            feat.loc[sym, "sector"] = breadth.normalize_sector(sec)
    if unknown:
        log.info("sector lookup: filled %d of %d stocks without a sector", int((feat.loc[unknown, "sector"] != "Unknown").sum()), len(unknown))
    pe = pd.to_numeric(feat.pe, errors="coerce").where(lambda x: x > 0)
    sector_pe = pe.groupby(feat.sector).transform("median").fillna(pe.median())
    feat["pe_rel_sector"] = pe / sector_pe
    feat["analyst_upside"] = pd.to_numeric(feat.target_mean, errors="coerce") / feat.close - 1
    if "bid" in feat and "ask" in feat:
        b, a = pd.to_numeric(feat.bid, errors="coerce"), pd.to_numeric(feat.ask, errors="coerce")
        feat["spread_est"] = ((a - b) / ((a + b) / 2)).where((a > 0) & (b > 0) & (a >= b))
    sect_ret5 = {breadth.US_SECTORS[e]: snap.at[e, "ret5"] for e in breadth.US_SECTORS if e in snap.index}
    feat["rs5_sector"] = feat.ret5 - feat.sector.map(sect_ret5).fillna(snap.at["SPY", "ret5"] if "SPY" in snap.index else 0)
    # sector strength, "what's working now" fit and market context for every candidate
    feat = feat.join(context.sector_strength(feat, snap, rot.get("favored")), how="left")
    for k, v in mctx.items():
        feat[k] = v
    fit, fit_w = context.fit_score(feat, traits)
    feat["trend_fit"] = fit
    for k in fit_w:
        x = pd.to_numeric(feat[k], errors="coerce")
        feat[f"_z_{k}"] = ((x - x.mean()) / x.std()).clip(-3, 3) if x.std() > 0 else 0.0
    trait_labels = {t["key"]: t["trait"] for t in traits}
    sig = strategy_signals(feat)
    fsc = factor_scores(feat)
    model = learning.load_model()

    # ---------------- 5-year market history (events, stock stories, rules tested on real prices)
    hist_rules = None
    try:
        from . import history
        liq = snap[(snap.bucket == "main") & (snap.close > 3) & (snap.dollar_vol > 1e6) & (snap.etf != True)]  # noqa: E712
        pool = list(liq.index)
        rng = np.random.default_rng(11)          # a random spread of liquid stocks, not only today's biggest winners
        pool = sorted(rng.choice(pool, min(1500, len(pool)), replace=False)) if len(pool) else []
        hres = history.update(pool)
        hist_rules = hres.get("rules")
    except Exception as e:
        log.warning("market history failed: %s", e)

    # ---------------- tabs
    stocks = feat.loc[[s for s in cand if s in feat.index]]
    out_tabs = {t: proven_rows(t, psyms[t], feat, fsc, learned, regime, mac, earn) for t in proven.TABS}
    used: set[str] = {r["symbol"] for rows in out_tabs.values() for r in rows}
    # tested 2021-2025: 12-month momentum stocks lagged the market by ~1.8% while the S&P 500 was below its
    # 200-day average; leaving them out then helped in all 5 years -> paused in that market (ETF list unaffected)
    spy_row = next((r for r in mac.get("rows", []) if r.get("symbol") == "SPY"), {})
    pause_mom = spy_row.get("above_200d") is False
    if pause_mom:
        log.info("S&P 500 below its 200-day average: 12-month momentum stock picks paused")
    for hz in ("short", "medium", "long"):
        strats = [s for s, v in STRATEGIES.items() if hz in v["horizons"] and not (pause_mom and s == "momentum_12_1")]
        pool = stocks.loc[[s for s in stocks.index if s not in used]]      # each stock in one horizon tab only
        out_tabs[hz] = score_tab(pool, sig.loc[pool.index], fsc.loc[pool.index], hz, hz, strats, weights, regime, mac, earn, model, close,
                                 n=size(hz), fit_w=fit_w, trait_labels=trait_labels, hist_rules=hist_rules, learned=learned)
        used |= {r["symbol"] for r in out_tabs[hz]}
    etfs = feat.loc[etf_c]
    fav = set(rot["favored"])
    sig_e = sig.loc[etf_c].copy()
    profs = etf.fetch_profiles(etf_c)
    etf_info = {s: etf.analyze(s, _s(feat.at[s, "uname"]) or s, profs.get(s) or {}, snap, fs1["technical"]) for s in etf_c}
    inc_c = [x for x in etf_c if INCOME_ETF.search(str(feat.at[x, "uname"]))]
    eq_c = [x for x in etf_c if x not in inc_c and not NONSTOCK_ETF.search(str(feat.at[x, "uname"]) + " " + str(feat.at[x, "name"]))]
    out_tabs["etf"] = score_tab(etfs.loc[eq_c], sig_e.loc[eq_c], fsc.loc[eq_c], "etf", "medium",
                                ["momentum_12_1"], weights, regime, mac, earn, model, close,
                                sector_cap=TOP_N, etf_info=etf_info, fit_w=fit_w, trait_labels=trait_labels, learned=learned)
    out_tabs["income"] = score_tab(etfs.loc[inc_c], sig_e.loc[inc_c], fsc.loc[inc_c], "income", "medium",
                                   ["momentum_12_1", "low_vol_defensive", "momentum_breakout"], weights, regime, mac, earn, model, close,
                                   n=6, sector_cap=6, etf_info=etf_info, fit_w=fit_w, trait_labels=trait_labels)
    spec = feat.loc[spec_c]
    spec = spec[(spec.get("altman_z", pd.Series(np.nan, index=spec.index)).fillna(2) >= 1.1)
                & (spec.get("dilution_1y", pd.Series(np.nan, index=spec.index)).fillna(0) < 0.25)
                & (spec.spread_proxy < 0.09) & (spec.zero_vol_days == 0)]
    out_tabs["speculative"] = score_tab(spec, sig.loc[spec.index], fsc.loc[spec.index], "speculative", "short",
                                        ["momentum_breakout", "post_earnings_drift", "oversold_bounce", "revisions_insider"],
                                        weights, regime, mac, earn, model, close, n=size("speculative"), sector_cap=4,
                                        fit_w=fit_w, trait_labels=trait_labels, hist_rules=hist_rules, learned=learned)
    for r in out_tabs["speculative"]:
        r["warnings"] = ["SPECULATIVE: penny stock, high risk of large losses"] + r["warnings"]
    # dip & reversal
    dips = dip.analyze(feat.loc[[s for s in cand if s in feat.index]], close, macro_px, mac)
    dip_rows = []
    if not dips.empty:
        order = {"Buy signal": 0, "Setting up": 1, "Watch": 2}
        dips["o"] = dips.stage.map(order)
        dips = dips.sort_values(["company_bad", "o", "dip_score"], ascending=[True, True, False])
        for sym, d in dips.iterrows():
            if len(dip_rows) >= (12 if size("dip") == EXPERIMENTAL_N else 25):
                break
            r = feat.loc[sym]
            if sum(1 for x in dip_rows if x["sector"] == r.sector) >= DIP_SECTOR_CAP:
                continue
            risk = d.entry - d.stop
            if risk <= 0:
                continue
            if (d.target1 - d.entry) / risk < 1.2:      # 50-day average too close: aim for pre-drop level
                d = d.copy()
                d["target1"] = max(d.target2, d.entry + 1.5 * risk)
            if (d.target1 - d.entry) / risk < 1.2:
                continue
            parts = [f"Fell {abs(d.drop_total) * 100:.0f}% in {d.drop_days} days ({r.drop_atr:.1f}x ATR)",
                     f"~{d.external_share * 100:.0f}% of the drop explained by market/sector/global moves"]
            if d.causes:
                parts.append("news: " + ", ".join(d.causes))
            if d.confirmations:
                parts.append("confirmations: " + ", ".join(d.confirmations))
            elif d.setting_up:
                parts.append("setting up: " + ", ".join(d.setting_up))
            reason_txt = "; ".join(parts) + "."
            dip_rows.append({"symbol": sym, "name": _s(r.get("name")) or _s(r.get("uname")), "sector": r.sector, "country": r.country,
                             "price": d.entry, "entry": d.entry, "stop": round(d.stop, 4), "target": round(d.target1, 4),
                             "target2": round(d.target2, 4), "upside_pct": round((d.target1 / d.entry - 1) * 100, 2),
                             "upside2_pct": round((d.target2 / d.entry - 1) * 100, 2),
                             "risk_reward": round((d.target1 - d.entry) / risk, 2) if risk > 0 else None,
                             "stage": d.stage, "cause_label": d.cause_label, "causes": d.causes,
                             "drop_pct": round(d.drop_total * 100, 1), "drop_market_pct": round(d.drop_market * 100, 1),
                             "drop_sector_pct": round(d.drop_sector * 100, 1), "drop_factors_pct": round(d.drop_factors * 100, 1),
                             "drop_company_pct": round(d.drop_company * 100, 1), "external_share": round(d.external_share, 2),
                             "checks": d.checks, "setting_up": d.setting_up, "confirmations": d.confirmations,
                             "confidence": int(round(100 * proven.success_rate("dip", regime, learned))) if proven.status("dip", learned)
                             else int(np.clip(round(100 * (0.3 + 0.45 * d.dip_score)), 5, 90)),
                             "score": round(d.dip_score * 100, 1), "hold": "2-8 weeks", "hold_days": 40, "strategy": "dip_reversal",
                             "position_size_pct": portfolio.position_size(d.entry, d.stop, mac["risk_score"]),
                             "headlines": r.get("headlines") if isinstance(r.get("headlines"), list) else [],
                             "rsi14": round(float(r.rsi14), 1), "drop_atr": round(float(r.drop_atr), 1), "reason": reason_txt,
                             "warnings": ["company-specific problem: avoid until it stabilises"] if d.company_bad else []})
    out_tabs["dip"] = dip_rows
    # turnaround list
    ta_rows = []
    try:
        if len(ta_feat):
            tf = ta_feat[turnaround.signal(ta_feat)]
            tf = tf[tf.index.isin(feat.index)]
            for sym in tf.index:
                r = pd.concat([feat.loc[sym], tf.loc[sym]])
                ok, good, warn = turnaround.health(r)
                if not ok:
                    continue
                lv = turnaround.levels(r)
                if not lv:
                    continue
                sc = turnaround.score(r, len(good), len(warn))
                ta_rows.append({"symbol": sym, "name": _s(r.get("name")) or _s(r.get("uname")), "sector": r.get("sector"),
                                "country": r.get("country"), "exchange": r.get("exchange"), **lv,
                                "confidence": int(round(100 * proven.success_rate("turnaround", regime, learned))) if proven.status("turnaround", learned)
                                else int(np.clip(round(100 * (0.38 + 0.15 * sc)), 30, 60)),
                                "score": round(sc * 100, 1), "strategy": "turnaround", "strategy_label": "Turnaround",
                                "reason": turnaround.reason(r, good), "warnings": warn,
                                "position_size_pct": round(0.5 * portfolio.position_size(lv["entry"], lv["stop"], mac["risk_score"], True), 2),
                                "crash_pct": round(float(r.ta_worst_dd) * 100, 1), "days_since_low": int(r.ta_days_since_low),
                                "volume_ratio": round(float(r.ta_vol_ratio), 2), "up_from_low_pct": round(float(r.ta_up_from_low) * 100, 1),
                                "rsi14": round(float(r.rsi14), 1) if pd.notna(r.get("rsi14")) else None,
                                "headlines": (r.get("headlines") or [])[:4] if isinstance(r.get("headlines"), list) else [],
                                "pe": r.get("pe"), "piotroski": r.get("piotroski"), "altman_z": r.get("altman_z"),
                                "dollar_volume_m": round(float(r.dollar_vol) / 1e6, 1)})
            ta_rows = sorted(ta_rows, key=lambda x: -x["score"])[:size("turnaround", 10)]
    except Exception as e:
        log.warning("turnaround list failed: %s", e)
    out_tabs["turnaround"] = ta_rows
    panic = dip.panic_etfs(snap, mac)

    # ---------------- learning: evaluate, record, update
    # picks are scored by the price check (watch.py), which runs right after every scan: it uses prices as traded plus
    # payouts and splits. The scan's own dividend-adjusted prices do not fit the picks' price levels.
    hist = learning.load_picks()
    today = now_et.date().isoformat()          # New York date: an evening scan belongs to that evening, not to tomorrow
    new = []
    for tab, rows in out_tabs.items():
        for r in rows:
            if tab == "dip" and r["stage"] != "Buy signal":
                continue
            fs = dict(r.get("_ml", {}))
            fs.update({g: v / 100 for g, v in (r.get("factor_scores") or {}).items()})
            new.append({"id": f"{today}-{tab}-{r['symbol']}", "date": today, "tab": tab,
                        "scan_time": now_et.strftime("%Y-%m-%d %H:%M ET"), "exit_rule": r.get("exit_rule") or "plan",
                        "horizon": {"steady": "medium", "leaders": "long", "etf": "medium", "income": "medium", "speculative": "short", "dip": "short", "turnaround": "medium"}.get(tab, tab),
                        "symbol": r["symbol"], "name": r.get("name"), "strategy": r["strategy"], "regime": regime,
                        "entry": r["entry"], "target": r["target"], "stop": r["stop"], "hold_days": r["hold_days"],
                        "score": r["score"], "confidence": r["confidence"], "features": json.dumps(_clean(fs)),
                        "cause_label": r.get("cause_label")})
    hist = learning.record_picks(new)
    # date each pick was first made (a pick can stay on the list across several scans)
    first = hist[hist.status == "open"].groupby(["symbol", "tab"])["date"].min().to_dict()
    for tab, rows in out_tabs.items():
        for r in rows:
            r["picked_on"] = first.get((r["symbol"], tab), today)
    try:      # keep each pick's ORIGINAL reason as long as the site shows it (the lists change every scan)
        from .pick_updates import save_reasons
        log.info("Pick reasons saved: %d new", save_reasons(out_tabs, {p["id"] for p in learning.site_picks(hist)}))
    except Exception as e:
        log.warning("saving pick reasons failed: %s", e)
    live = learning.learning_samples(hist[~hist.tab.isin(proven.TABS)])      # the proven lists learn through the weekly 10-year test
    if len(live):
        live["source"] = "live"
        for g in ("technical", "fundamental", "sentiment", "smart_money"):
            if g not in live:
                live[g] = np.nan
    bt = pd.read_parquet(learning.BT_SAMPLES) if learning.BT_SAMPLES.exists() else None
    if not skip_backtest:
        liquid = list(snap[(snap.bucket.isin(["main", "etf"]))].sort_values("dollar_vol", ascending=False).index)
        bsum = backtest.bootstrap(liquid, force=force_backtest)
        if learning.BT_SAMPLES.exists():
            bt = pd.read_parquet(learning.BT_SAMPLES)
    # ---------------- what moved the market in the past (news events: Fed, government, tariffs, CEOs, wars...)
    try:
        from . import event_history
        cols = [c for c in ["SPY"] + list(breadth.US_SECTORS) if c in close.columns]
        event_history.update(close[cols], macro.fomc_dates())
    except Exception as e:
        log.warning("event history failed: %s", e)
    # ---------------- whole-market learning, part 2: missed winners (needs the pick history)
    try:
        from . import market_learning as ml
        names = meta["name"].to_dict() if "name" in meta else {}
        missed = {}
        for pp, ff in market_panels:
            liq = [c for c in ff["close"].columns if meta.get("bucket", pd.Series()).get(c) == "main"]
            part = ml.missed_winners(pp["Close"], ff, liq, hist, names, opens=pp.get("Open"))
            for k, v in part.items():
                if k not in missed:
                    missed[k] = v
                else:
                    missed[k]["rows"] = sorted(missed[k]["rows"] + v["rows"], key=lambda r: -r["gain_pct"])[:12]
        for v in missed.values():
            v["kinds"] = {k: int(n) for k, n in pd.Series([r["kind"] for r in v["rows"]]).value_counts().items()}
        mkt_info["missed"] = missed
    except Exception as e:
        log.warning("missed-winners report failed: %s", e)
    try:      # the other side: biggest fallers, did we avoid them?
        losers = {}
        for pp, ff in market_panels:
            liq = [c for c in ff["close"].columns if meta.get("bucket", pd.Series()).get(c) == "main"]
            part = ml.biggest_losers(pp["Close"], ff, liq, hist, names, opens=pp.get("Open"))
            for k, v in part.items():
                if k not in losers:
                    losers[k] = v
                else:
                    losers[k]["rows"] = sorted(losers[k]["rows"] + v["rows"], key=lambda r: r["change_pct"])[:12]
        for v in losers.values():
            v["kinds"] = {k: int(n) for k, n in pd.Series([r["kind"] for r in v["rows"]]).value_counts().items()}
        mkt_info["losers"] = losers
    except Exception as e:
        log.warning("biggest-losers report failed: %s", e)
    live_s = live if len(live) else pd.DataFrame()
    evidence = ml.strategy_evidence(mkt_samples) if mkt_samples is not None and len(mkt_samples) else None
    if bt is not None or len(live_s) or evidence is not None:
        try:      # a learning problem must never stop the scan from publishing picks
            weights = learning.update_weights(live_s, bt, recent=evidence)
        except Exception as e:
            log.warning("weight update failed: %s", e)
        try:
            learning.train_model(bt, live_s if len(live_s) else None, mkt_samples)
        except Exception as e:
            log.warning("model training failed: %s", e)
    weights = learning.load_weights()          # show the weights as updated by this run's learning step
    tr = learning.track_record(hist)
    hist_view = learning.site_picks(hist)

    for rows in out_tabs.values():
        for r in rows:
            r.pop("_ml", None)
    try:     # chart + technical files for the in-app stock page
        from . import details
        open_syms = list(hist.loc[hist.status == "open", "symbol"]) if len(hist) else []
        details.build([r["symbol"] for rows in out_tabs.values() for r in rows] + open_syms, panel)
    except Exception as e:
        log.warning("detail files failed: %s", e)
    from . import http as _http
    src = {}
    for key, host, what in (("FINNHUB_API_KEY", "finnhub.io", "news, insider trades, earnings dates, analyst ratings"),
                            ("FMP_API_KEY", "financialmodelingprep.com", "Piotroski/Altman scores, analyst price targets"),
                            ("ALPHAVANTAGE_API_KEY", "www.alphavantage.co", "backup earnings calendar"),
                            ("FRED_API_KEY", "api.stlouisfed.org", "interest rates, credit spreads"),
                            ("SEC_USER_AGENT", "data.sec.gov", "SEC filings: insider Form 4s, company financials")):
        st = _http.host_status(host)
        if key == "SEC_USER_AGENT":
            st2 = _http.host_status("www.sec.gov")
            st = {"ok": st["ok"] + st2["ok"], "fail": st["fail"] + st2["fail"], **({"disabled": st["disabled"]} if "disabled" in st else {})}
        if not keys[key]:
            state = "missing"
        elif st.get("disabled") or (st["ok"] == 0 and st["fail"] > 0):
            state = "rejected"
        elif st["ok"] > 0:
            state = "working"
        else:
            state = "unused"
        src[key] = {"state": state, "used_for": what, "ok_calls": st["ok"], "failed_calls": st["fail"],
                    "note": st.get("disabled")}
    yst = fundamentals._yahoo_fail
    src["Yahoo Finance (no key)"] = {"state": "working" if yst["ok"] else ("rejected" if yst["n"] else "unused"),
                                     "used_for": "prices, fundamentals, holders", "ok_calls": yst["ok"], "failed_calls": yst["n"]}
    log.info("Data sources: %s", {k: v["state"] for k, v in src.items()})
    blob = learning.load_model()
    bsum = json.loads(backtest.BT_SUMMARY.read_text()) if backtest.BT_SUMMARY.exists() else None
    result = {
        "generated": datetime.utcnow().isoformat(timespec="minutes") + "Z",
        "generated_et": now_et.strftime("%Y-%m-%d %H:%M ET"), "session": session,
        "disclaimer": DISCLAIMER, "keys_present": keys, "sources": src,
        "universe": {"total": int(len(uni)), "liquid": int(len(meta[meta.bucket != "ref"])),
                     "pass2": int(len(pass2) + len(etf_c))},
        "market": {**mac, "breadth": br, "sectors": rot, "panic_etfs": panic, "momentum_paused": pause_mom},
        "tabs": out_tabs, "tab_labels": TABS,
        "list_test": {k: {x: v.get(x) for x in ("status", "label", "picks", "win_rate", "avg_pct", "avg_win_pct", "avg_loss_pct", "vs_market_pct", "years_ahead", "years", "plan", "random", "hold_all", "live")}
                      for k, v in (learned.get("lists") or {}).items()},
        "learning": {"market": mkt_info, "weights": weights, "model": {k: blob.get(k) for k in ("auc", "n", "n_market", "n_live", "base_rate", "trained")} if blob else None,
                     "backtest": bsum},
        "runtime_sec": round(time.time() - t0),
    }
    (DATA_DIR / "latest.json").write_text(json.dumps(_clean(result), separators=(",", ":")))
    (DATA_DIR / "track_record.json").write_text(json.dumps(_clean({"summary": tr, "picks": hist_view}), separators=(",", ":")))
    log.info("Done in %.0fs. Picks: %s", time.time() - t0, {k: len(v) for k, v in out_tabs.items()})
    try:
        from . import health
        health.run()
    except Exception as e:
        log.warning("health check failed: %s", e)
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-backtest", action="store_true")
    ap.add_argument("--force-backtest", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("yfinance", "urllib3", "peewee"):
        logging.getLogger(noisy).setLevel(logging.CRITICAL)
    run(skip_backtest=a.skip_backtest, force_backtest=a.force_backtest)


if __name__ == "__main__":
    main()
