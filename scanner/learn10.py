"""Weekly learning from 10 years of the whole market.

Every weekend this downloads ~11 years of daily prices for every US and Canadian stock and the liquid stock ETFs, replays
every list of the app week by week exactly as it works live (only information known that evening; bought at the NEXT day's
open; a stock that is still held is not bought again; 0.2% costs) and writes data/learning10.json:

  lists   report card per list: share of winners, average gain / loss, vs the market, by year, by market mood -> status
          'proven', 'mixed' or 'lagging'. Lagging lists are shown as experimental and never bought by the test portfolio.
          The proven lists are also compared with randomly chosen large stocks under the same plan (the control group).
  plans   the selling plan per proven list. The steady list's goal is re-tuned: the biggest goal that ~9 of 10 picks reached.
  account 10 years of whole accounts with the test portfolio's rules, against the S&P 500 and random large stocks.
  market  10 years of the market itself: every year, big drops, how often stocks and the index rose.

Limits (also shown on the site): only stocks that are still listed today are known, which flatters every test a little, and
company fundamentals / news cannot be tested this way.

    python -m scanner.learn10                     full run (about 20-30 minutes, needs ~6 GB of memory)
    python -m scanner.learn10 --symbols 600       quick trial, not saved unless --save"""
from __future__ import annotations

import argparse
import json
import logging
import os
import time
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from . import proven
from .backtest import _regime_series
from .config import CACHE_DIR, DATA_DIR
from .indicators import compute_frames
from .levels import HOLD_DAYS, compute_levels, simulate
from .strategies import STRATEGIES, factor_scores, strategy_signals

log = logging.getLogger("scanner.learn10")
START = "2015-11-01"             # one extra year so that 2017 already has 200-day averages and 12-month momentum
FIRST = pd.Timestamp("2016-12-28")
STEP = 5                         # one list per week
SECTORS = ["XLB", "XLC", "XLE", "XLF", "XLI", "XLK", "XLP", "XLRE", "XLU", "XLV", "XLY"]
REF = ["SPY", "XIU.TO", "QQQ", "RSP", "IWM", "^VIX"] + SECTORS
OHLC = ["Open", "High", "Low", "Close"]
SIGNAL_COLS = ["dist_sma50", "dist_sma200", "rsi14", "rsi2", "breakout55", "breakout20", "adx", "vol_surge", "rs63", "rs21", "gap10", "gap_held",
               "slope200", "mom_12_1", "vol60", "di_diff", "macd_hist", "obv_slope", "ad_slope", "dist_52w_high", "accum_footprint"]
DIP_COLS = ["drop_atr", "was_above200", "reversal_candle", "higher_low", "close_gt_prev_high", "reclaim_sma5", "above_sma10", "low10", "sma50",
            "pre_drop_level", "ret5"]
KEEP = sorted(set(SIGNAL_COLS + DIP_COLS + proven.NEED + ["close", "atr", "support20", "resist60", "n_days", "ret21", "ret126", "spread_proxy", "zero_vol_days"]))
LEVEL_COLS = ["close", "atr", "support20", "resist60", "vol60"]
OLD_LISTS = {"momentum_breakout": ("short", "Breakouts on heavy volume"), "post_earnings_drift": ("short", "Jumps after earnings / news"),
             "oversold_bounce": ("short", "Oversold bounces"), "momentum_12_1": ("medium", "12-month momentum"),
             "low_vol_defensive": ("long", "Low-volatility defensive")}
STEADY_GOALS = (0.08, 0.07, 0.06, 0.05, 0.04, 0.03)
NINE_OF_TEN = 0.885              # rounds to 9 of 10


# ------------------------------------------------------------------ data
def _fetch(batch: list[str]) -> pd.DataFrame:
    import yfinance as yf
    for attempt in range(4):
        try:
            d = yf.download(batch, start=START, auto_adjust=False, actions=True, threads=True, progress=False, timeout=40)
            if d is not None and len(d):
                break
        except Exception as e:  # network / rate limit
            log.warning("download failed (%s), try %d", e, attempt + 1)
            d = None
        time.sleep(15 * (attempt + 1))
    if d is None or d.empty:
        return pd.DataFrame()
    L = d.stack(level=1, future_stack=True).reset_index()
    L.columns = ["date", "symbol"] + list(L.columns[2:])
    L = L.dropna(subset=["Close"])
    L["date"] = pd.to_datetime(L["date"]).dt.tz_localize(None).dt.normalize()
    for c in OHLC + ["Adj Close", "Volume", "Stock Splits"]:
        L[c] = pd.to_numeric(L[c] if c in L else np.nan, errors="coerce").astype("float32")
    return L[["date", "symbol"] + OHLC + ["Adj Close", "Volume", "Stock Splits"]]


def chunks(symbols: list[str], size: int = 100):
    """Yield raw daily bars per batch. SCANNER_H10_DIR (optional) keeps the batches on disk for repeated trials."""
    store = os.environ.get("SCANNER_H10_DIR")
    if store and sorted(Path(store).glob("c*.parquet")):
        want = set(symbols)
        for f in sorted(Path(store).glob("c*.parquet")):
            L = pd.read_parquet(f)
            L = L[L.symbol.isin(want)]
            if len(L):
                yield L
        return
    for i in range(0, len(symbols), size):
        L = _fetch(symbols[i:i + size])
        if len(L):
            yield L
        if (i // size) % 10 == 9:
            log.info("  %d / %d symbols", min(i + size, len(symbols)), len(symbols))
        time.sleep(0.6)


class Paths:
    """Daily total-return prices per country, to replay any selling rule."""

    def __init__(self):
        self.parts = {c: {k: [] for k in OHLC} for c in ("US", "CA")}

    def add(self, country: str, p: dict[str, pd.DataFrame]) -> None:
        for k in OHLC:
            self.parts[country][k].append(p[k].astype("float32"))

    def finish(self) -> None:
        self.data, self.where = {}, {}
        for c, d in self.parts.items():
            if not d["Close"]:
                continue
            m = {k: pd.concat(v, axis=1).sort_index() for k, v in d.items()}
            cols = m["Close"].columns
            self.data[c] = (m["Close"].index, *[m[k][cols].values.T.copy() for k in OHLC])
            self.where.update({s: (c, j) for j, s in enumerate(cols)})
        self.parts, self.lines = {}, {}
        self.friday = {c: proven.week_ends(d[0]) for c, d in self.data.items()}          # last trading day of each week

    def line(self, country: str, n: int) -> np.ndarray:
        """n-day average of every stock (stocks x days), the trend line of the leaders' plan."""
        if (country, n) not in self.lines:
            cl = self.data[country][4]
            ok = ~np.isnan(cl)
            tot, cnt = np.cumsum(np.where(ok, cl, 0.0).astype("float64"), axis=1), np.cumsum(ok, axis=1)
            k = cnt[:, n:] - cnt[:, :-n]
            out = np.full(cl.shape, np.nan, "float32")
            out[:, n:] = np.where(k >= 0.95 * n, (tot[:, n:] - tot[:, :-n]) / np.maximum(k, 1), np.nan)
            self.lines[(country, n)] = out
        return self.lines[(country, n)]

    def after(self, sym: str, day: pd.Timestamp, n: int):
        """Open, high, low, close from the first trading day after `day`; plus whether all n days exist already."""
        c, j = self.where[sym]
        idx, o, h, l, cl = self.data[c]
        s = idx.searchsorted(day, side="right")
        return o[j, s:s + n], h[j, s:s + n], l[j, s:s + n], cl[j, s:s + n], s + n <= len(idx)


def panel_of(X: pd.DataFrame) -> tuple[dict, pd.DataFrame] | None:
    """Total-return OHLCV (wide) + the price as it was traded that day (before later splits)."""
    w = {k: X.pivot(index="date", columns="symbol", values=k).sort_index().astype("float64") for k in OHLC + ["Adj Close", "Volume", "Stock Splits"]}
    raw = w["Close"]
    raw = raw.loc[:, raw.notna().sum() > 260]
    if raw.shape[1] == 0:
        return None
    w = {k: v[raw.columns] for k, v in w.items()}
    sp = w["Stock Splits"].fillna(0.0)
    sp = sp.where(sp > 0, 1.0)
    traded = raw * sp[::-1].cumprod()[::-1].shift(-1).fillna(1.0)
    f = (w["Adj Close"] / raw).where(lambda x: (x > 0.005) & (x < 1.2)).ffill().fillna(1.0)
    p = {k: w[k] * f for k in OHLC}
    c0 = p["Close"]
    started = c0.notna().cummax()
    p["Close"] = c0.ffill(limit=5).where(started)
    for k in ("Open", "High", "Low"):
        p[k] = p[k].fillna(p["Close"])
    p["Volume"] = w["Volume"].fillna(0).where(started)
    return p, traded.where(c0.notna())


def snapshots(L: pd.DataFrame, ref: pd.DataFrame, weeks: pd.DatetimeIndex, paths: Paths) -> list[pd.DataFrame]:
    """One row per stock and week with every measurement the lists use."""
    out = []
    ca = L.symbol.str.endswith((".TO", ".V"))
    for country, X in (("US", L[~ca]), ("CA", L[ca])):
        if X.empty:
            continue
        got = panel_of(X)
        if got is None:
            continue
        p, traded = got
        bench = ref["SPY" if country == "US" else "XIU.TO"]
        fr = compute_frames(p, bench)
        fr.update(proven.extra_frames(p["Close"], fr["vol60"], bench))
        paths.add(country, p)
        idx = p["Close"].index
        pos = idx.searchsorted(weeks, side="right") - 1
        ok = pos >= 255
        pos, days = pos[ok], weeks[ok]
        # sector guess: strongest correlation of market-relative returns with the sector funds over the last year
        sec = [s for s in SECTORS if s in ref]
        sr = ref[sec].pct_change(fill_method=None).sub(ref["SPY"].pct_change(fill_method=None), axis=0).reindex(idx).fillna(0).values
        br = bench.pct_change(fill_method=None).reindex(idx).ffill().fillna(0)
        rr = fr["ret1"].sub(br, axis=0).clip(-0.3, 0.3).fillna(0).values
        guess = np.zeros((len(pos), rr.shape[1]), dtype="int8")
        for a, i in enumerate(pos):
            A, B = rr[i - 251:i + 1], sr[i - 251:i + 1]
            A, B = A - A.mean(0), B - B.mean(0)
            guess[a] = ((A.T @ B) / (np.sqrt((A ** 2).sum(0))[:, None] * np.sqrt((B ** 2).sum(0))[None, :] + 1e-12)).argmax(1)
        v = {k: fr[k].values for k in KEEP}
        x1 = p["Close"].pct_change(fill_method=None).clip(-0.5, 0.5).fillna(0.0)          # market sensitivity (one rule needs it)
        cov = x1.mul(br, axis=0).rolling(120).mean() - x1.rolling(120).mean().mul(br.rolling(120).mean(), axis=0)
        beta = cov.div((br ** 2).rolling(120).mean() - br.rolling(120).mean() ** 2, axis=0).values
        below = (fr["dist_sma200"] <= 0).astype(float).rolling(20).max().values
        volr = (p["Volume"].rolling(20).mean() / p["Volume"].rolling(100).mean()).values
        cols = np.array(p["Close"].columns)
        v = {k: x[pos] for k, x in v.items()}                     # weeks x stocks
        tv = traded.values[pos]
        m = ((tv >= 0.5) & (v["n_days"] > proven.MIN_AGE_DAYS) & (v["dollar_vol"] >= (3e5 if country == "CA" else 7.5e5)) & (v["vol60"] >= 0.07)
             & (v["ret21"] < 9) & (v["maxret21"] < 4) & (v["mom_12_1"] < 30))                # the last three: broken price data
        a, b = np.nonzero(m)
        if not len(a):
            continue
        d = {k: x[a, b].astype("float32") for k, x in v.items()}
        d.update(date=days.values[a], symbol=cols[b], sector=np.array(sec)[guess[a, b]], traded=tv[a, b].astype("float32"),
                 beta_mkt=beta[pos][a, b].astype("float32"), below20=below[pos][a, b].astype("float32"), volr=volr[pos][a, b].astype("float32"))
        out.append(pd.DataFrame(d))
    return out


# ------------------------------------------------------------------ replay
class Market:
    def __init__(self, ref: pd.DataFrame, opens: pd.DataFrame):
        self.s = {}
        for k, sym in (("US", "SPY"), ("CA", "XIU.TO")):
            c = ref[sym].dropna()
            self.s[k] = (c.index, c.values, opens[sym].reindex(c.index).values)

    def days_since(self, day: pd.Timestamp) -> int:
        idx = self.s["US"][0]
        return len(idx) - int(idx.searchsorted(day, side="right"))

    def ret(self, day: pd.Timestamp, n: int, ca: bool) -> float:
        """The market over the same days: next open -> close n trading days later."""
        idx, c, o = self.s["CA" if ca else "US"]
        i = idx.searchsorted(day, side="right")
        if i >= len(c) or n <= 0:
            return np.nan
        return float(c[min(i + n - 1, len(c) - 1)] / o[i] - 1)


def replay(weekly: list[tuple[pd.Timestamp, list[str]]], paths: Paths, mk: Market, rule, window: int) -> pd.DataFrame:
    """weekly: the list of every week in order. rule(sym, day) -> (return, days, status) from the next open.
    A stock that is still held from an earlier list is not a new pick.

    Recent picks: winners finish fast and losers slowly, so judging young picks would flatter the result. A week is "old" (counts in the
    report card) only when its picks have had their full time or at least 6 months; whatever is still running then counts at today's price."""
    rows, busy = [], {}
    for w, (day, syms) in enumerate(weekly):
        old_enough = mk.days_since(day) >= min(window, 126)
        for sym in syms:
            if busy.get(sym, -1) > w:
                continue
            r, n, st = rule(sym, day)
            if r != r or n <= 0:
                continue
            busy[sym] = w + int(np.ceil(n / STEP))
            m = mk.ret(day, n, sym.endswith((".TO", ".V")))
            rows.append((day, sym, r - proven.COST, n, st, r - proven.COST - m, old_enough))
    return pd.DataFrame(rows, columns=["date", "symbol", "r", "days", "status", "x", "old"])


def plan_rule(paths: Paths, p: dict):
    if "trend" in p:
        def ride(sym, day):
            c, j = paths.where[sym]
            idx, o, _, _, cl = paths.data[c]
            k = idx.searchsorted(day, side="right")
            return proven.simulate_trend(o[j, k:], cl[j, k:], paths.line(c, p["trend"])[j, k:], paths.friday[c][k:])
        return ride

    def rule(sym, day):
        o, h, l, c, _ = paths.after(sym, day, p["days"])
        return proven.simulate_plan(o, h, l, c, p["goal"], p["stop"], p["days"]) if len(c) else (np.nan, 0, "open")
    return rule


def atr_rule(paths: Paths, rows: dict, horizon: str):
    """The older lists' own plan: stop and target from the stock's daily swings (levels.py), sold in full at either one."""
    def rule(sym, day):
        r = rows[(day, sym)]
        lv = compute_levels(r.close, r.atr, horizon, r.support20, r.resist60, None, r.vol60)
        if not lv:
            return np.nan, 0, "open"
        o, h, l, c, _ = paths.after(sym, day, lv["hold_days"])
        if not len(c) or not (lv["stop"] < o[0] < lv["target"]):      # opened beyond its stop or target: nobody buys that
            return np.nan, 0, "open"
        st, _, n = simulate(h, l, c, float(o[0]), lv["stop"], lv["target"], lv["hold_days"])
        px = {"stop": min(lv["stop"], float(o[n - 1])) if n > 1 else lv["stop"], "target": lv["target"]}.get(st, float(c[n - 1]) if n else np.nan)
        return px / float(o[0]) - 1, n, st
    return rule


def dip_rule(paths: Paths, rows: dict):
    """Dip & Reversal as in dip.py: stop under the recent low, target at the 50-day average (or the level before the drop), 40 days."""
    def rule(sym, day):
        r = rows[(day, sym)]
        stop = min(r.low10, r.close - r.atr) * 0.99
        t = r.sma50 if r.sma50 > r.close else r.close + 2 * r.atr
        risk = r.close - stop
        if risk <= 0:
            return np.nan, 0, "open"
        if (t - r.close) / risk < 1.2:
            t = max(r.pre_drop_level, r.close + 1.5 * risk)
        o, h, l, c, _ = paths.after(sym, day, 40)
        if not len(c) or not (stop < o[0] < t):
            return np.nan, 0, "open"
        return proven.simulate_plan(o, h, l, c, t / o[0] - 1, 1 - stop / o[0], 40)
    return rule


def turnaround_picks(g: pd.DataFrame, paths: Paths, day: pd.Timestamp) -> list[str]:
    """The turnaround rule of turnaround.py: crashed 40%+, 1-year low at least 40 days old, just back above its 200-day average, volume up."""
    c = g[(g.dist_sma200 > 0) & (g.below20 > 0) & (g.volr >= 1.2) & (g.traded >= 5)]
    out = []
    for sym in c.index:
        k, j = paths.where[sym]
        idx, _, _, _, cl = paths.data[k]
        i = idx.searchsorted(day, side="right")
        w = cl[j, max(0, i - 252):i]
        if len(w) < 200 or np.isnan(w).all():
            continue
        lo = int(np.nanargmin(w))
        before = cl[j, max(0, i - len(w) + lo - 251):i - len(w) + lo + 1]
        if len(w) - 1 - lo >= 40 and w[lo] / np.nanmax(before) - 1 <= -0.40:
            out.append((sym, c.at[sym, "volr"]))
    return [s for s, _ in sorted(out, key=lambda x: -x[1])[:10]]


def hold_all(T: pd.DataFrame, paths: Paths, mk: Market) -> dict:
    """What holding EVERY pick of a list in equal parts would have made per year. An account with 20 places depends on which picks it got;
    this does not, so it is the fairest single number for the quality of a list."""
    cal = mk.s["US"][0]
    tot, cnt = np.zeros(len(cal)), np.zeros(len(cal))
    for r in T.itertuples():
        c, j = paths.where[r.symbol]
        idx, o, _, _, cl = paths.data[c]
        a = idx.searchsorted(r.date, side="right")
        px = pd.Series(cl[j, a:a + r.days]).ffill().values.astype("float64")
        px[-1] = o[j, a] * (1 + r.r + proven.COST)                      # the real selling price on the last day
        move = px / np.r_[o[j, a], px[:-1]] - 1
        move[-1] -= proven.COST
        at = cal.searchsorted(idx[a:a + r.days])
        ok = (at < len(cal)) & ~np.isnan(move)
        np.add.at(tot, at[ok], move[ok])
        np.add.at(cnt, at[ok], 1)
    i0 = int(np.flatnonzero(cnt)[0])
    day = pd.Series(np.where(cnt > 0, tot / np.maximum(cnt, 1), 0.0), index=cal)[i0:]
    spy = pd.Series(mk.s["US"][1], index=cal).pct_change()[i0:]
    per = lambda x: round(100 * (float((1 + x).prod()) ** (252 / max(len(x), 1)) - 1), 1)  # noqa: E731
    v = (1 + day).cumprod()
    return {"per_year_pct": per(day), "sp500_pct": per(spy), "first_half": [per(day[:"2021"]), per(spy[:"2021"])], "second_half": [per(day["2022":]), per(spy["2022":])],
            "worst_drop_pct": round(100 * float((v / v.cummax() - 1).min()), 1), "held": round(float(cnt[i0:].mean())),
            "by_year": {int(k.year): round(100 * float(x), 1) for k, x in ((1 + day).resample("YE").prod() - 1).items()}}


def card(T: pd.DataFrame, moods: pd.Series, label: str, p: dict | None = None, book: tuple | None = None) -> dict:
    """Report card of one list."""
    everything, T = T, T[T.old]
    if len(T) < 30:
        return {"label": label, "picks": int(len(T)), "status": None}
    y = T.date.dt.year
    win = T.r > 0
    by = T.groupby(y).agg(n=("r", "size"), win=("r", lambda v: (v > 0).mean()), avg=("r", "mean"), x=("x", "mean"))
    by = by[(by.index >= 2017) & (by.n >= 5)]
    mood = moods.reindex(T.date, method="ffill").values
    bm = {str(k): {"n": int(len(g)), "win_rate": round(float((g > 0).mean()), 3), "avg_pct": round(100 * float(g.mean()), 2)} for k, g in T.r.groupby(mood)}
    month = T.groupby(T.date.dt.to_period("M")).r.agg(["size", lambda v: (v > 0).mean()])
    month = month[month["size"] >= 8].iloc[:, 1]
    half = y <= 2021
    last = T[T.date >= T.date.max() - pd.Timedelta(days=730)]
    ahead = int((by.x > 0).sum())
    d = {"label": label, "picks": int(len(T)), "per_year": round(len(T) / max(len(by), 1)), "win_rate": round(float(win.mean()), 4),
         "win_rate_first_half": round(float(win[half].mean()), 3), "win_rate_second_half": round(float(win[~half].mean()), 3),
         "win_rate_last_2y": round(float((last.r > 0).mean()), 3) if len(last) >= 20 else None,
         "avg_pct": round(100 * float(T.r.mean()), 2), "median_pct": round(100 * float(T.r.median()), 2),
         "avg_win_pct": round(100 * float(T.r[win].mean()), 1), "avg_loss_pct": round(100 * float(T.r[~win].mean()), 1) if (~win).any() else 0.0,
         "vs_market_pct": round(100 * float(T.x.mean()), 2), "days": round(float(T.days.mean())), "years_ahead": ahead, "years": int(len(by)),
         "worst_year": {"year": int(by.win.idxmin()), "win_rate": round(float(by.win.min()), 3)},
         "worst_month": {"month": str(month.idxmin()), "win_rate": round(float(month.min()), 2)} if len(month) else None,
         "by_year": [{"year": int(k), "n": int(r.n), "win_rate": round(float(r.win), 3), "avg_pct": round(100 * float(r.avg), 2), "vs_market_pct": round(100 * float(r.x), 2)}
                     for k, r in by.iterrows()], "by_mood": bm}
    if book:
        d["hold_all"] = hold_all(everything, *book)
    if p:
        d["plan"] = p
    if p and "trend" in p:          # judged by its yearly return against the market and its control group (see run)
        d["big_winners"] = round(float((T.r >= 1.0).mean()), 3)
        d["status"] = "mixed"
        return d
    positive_years = float((by.avg > 0).mean())
    # proven: most picks win, nearly every year makes money, and it keeps up with the market (Steady swings half as much as the
    # market, so "about level" is a good result there)
    d["status"] = ("proven" if d["win_rate"] >= 0.6 and d["avg_pct"] > 0 and positive_years >= 0.7 and d["vs_market_pct"] > -1.0
                   else "lagging" if d["vs_market_pct"] < 0 and ahead <= len(by) / 2 and d["win_rate"] < 0.5 else "mixed")
    return d


def control_group(W: pd.DataFrame, tab: str, paths: Paths, mk: Market, p: dict, draws: int = 3) -> dict:
    """Randomly chosen stocks from the same pool, in the same weeks, with the same plan: what the plan alone achieves.
    Only the difference to this group is the merit of the app's choice."""
    size = W.groupby("date")["dollar_vol"].rank(ascending=False)
    weeks = [(d, x.set_index("symbol").sector) for d, x in W.loc[size <= proven.POOL[tab], ["date", "symbol", "sector"]].groupby("date", sort=True)]
    res = []
    for seed in range(draws):
        rng = np.random.default_rng(seed)
        T = replay([(d, proven.choose(pd.Series(rng.random(len(s)), index=s.index), s, *proven.SIZE[tab])) for d, s in weeks], paths, mk, plan_rule(paths, p), p.get("days", 252))
        o = T[T.old]
        res.append(((o.r > 0).mean(), 100 * o.r.mean(), 100 * o.x.mean(), hold_all(T, paths, mk)["per_year_pct"]))
    win, avg, x, year = np.mean(res, axis=0)
    return {"win_rate": round(float(win), 3), "avg_pct": round(float(avg), 2), "vs_market_pct": round(float(x), 2), "per_year_pct": round(float(year), 1), "draws": draws}


# ------------------------------------------------------------------ a whole account
def account(weekly: dict, paths: Paths, mk: Market, plans: dict, slots: dict, per_week: dict) -> tuple[pd.Series, np.ndarray]:
    """One account that follows the rules of the app's test portfolio day by day: every week's lists are bought at the next open, each stock
    for an equal share of the account; every position is sold at its goal, its stop or its time limit. Cash earns nothing.
    weekly: {day: {list: [symbols]}}. Returns the value of the account per day and the result of every finished trade."""
    cal = mk.s["US"][0]
    at = {c: d[0].get_indexer(cal) for c, d in paths.data.items()}                # where each day is in each country's prices (-1 = closed)
    i0 = int(cal.get_loc(min(weekly)))
    cash, pos, value, trades, n_all = 1.0, [], [1.0], [], sum(slots.values())
    for i in range(i0 + 1, len(cal)):
        share = value[-1] / n_all
        for tab, syms in weekly.get(cal[i - 1], {}).items():                         # at the open: buy from last evening's lists
            new = 0
            for sym in syms:
                if new >= per_week.get(tab, 0) or sum(p["tab"] == tab for p in pos) >= slots.get(tab, 0) or min(share, cash) < 0.5 * share:
                    break
                ct, j = paths.where[sym]
                k = at[ct][i]
                if k < 0 or any(p["sym"] == sym for p in pos) or not paths.data[ct][1][j, k] > 0:
                    continue
                paid, amount, g = float(paths.data[ct][1][j, k]), min(share, cash), plans[tab]
                pos.append({"sym": sym, "tab": tab, "c": ct, "j": j, "k0": k, "paid": paid, "n": amount / paid, "last": paid, "trend": g.get("trend"), "sell": False,
                            "days": g.get("days", 10 ** 6), "goal": paid * (1 + g.get("goal", 10 ** 6)), "stop": paid * (1 - g.get("stop", 1.0))})
                cash -= amount
                new += 1
        for p in list(pos):                                                          # during the day: goal, stop or time limit
            k = at[p["c"]][i]
            if k < 0:
                continue
            _, o, h, l, c = paths.data[p["c"]]
            j, px = p["j"], np.nan
            if p["sell"]:                                                            # last week closed below the trend line: sold at the open
                px = o[j, k] if o[j, k] == o[j, k] else p["last"]
            elif p["trend"]:
                p["sell"] = bool(paths.friday[p["c"]][k] and c[j, k] < paths.line(p["c"], p["trend"])[j, k])
            elif l[j, k] <= p["stop"]:
                px = min(p["stop"], o[j, k])
            elif h[j, k] >= p["goal"]:
                px = max(p["goal"], o[j, k])
            elif k - p["k0"] >= p["days"] - 1:
                px = c[j, k]
            if px == px:
                cash += p["n"] * px * (1 - proven.COST)
                trades.append(px / p["paid"] - 1 - proven.COST)
                pos.remove(p)
            elif c[j, k] == c[j, k]:
                p["last"] = c[j, k]
        value.append(cash + sum(p["n"] * p["last"] for p in pos))
    return pd.Series(value, index=cal[i0:]), np.array(trades)


def account_report(wk: dict, W: pd.DataFrame, paths: Paths, mk: Market, plans: dict, draws: int = 30) -> dict:
    """What an account would have made with the app's own rules (paper.py), against the S&P 500, each list alone and random large stocks.

    An account holds only 20 stocks, so a single replay is partly luck (the yearly return of one replay varies by several %). The order
    inside a list says nothing about later returns (tested: every rank group did equally well), so each figure is the average over
    replays that buy the week's picks in a different random order."""
    from .paper import AUTO_PER_WEEK, AUTO_SLOTS
    lists = {d: {"steady": s} for d, s in wk["steady"]}
    for d, s in wk["leaders"]:
        lists.setdefault(d, {})["leaders"] = s
    size = W.groupby("date")["dollar_vol"].rank(ascending=False)
    pool = {d: {"leaders": list(x)} for d, x in W[size <= proven.POOL["leaders"]].groupby("date", sort=True).symbol}
    n = sum(AUTO_SLOTS.values())
    runs = {"portfolio": (lists, AUTO_SLOTS, AUTO_PER_WEEK), "steady_only": (lists, {"steady": n}, {"steady": 6}),
            "leaders_only": (lists, {"leaders": n}, {"leaders": 5}), "random": (pool, {"leaders": n}, {"leaders": 5})}

    def figures(vals: list[pd.Series]) -> dict:
        grow = [(float(v.iloc[-1] / v.iloc[0]) ** (365.25 / (v.index[-1] - v.index[0]).days) - 1) * 100 for v in vals]
        end = [v.resample("YE").last() for v in vals]
        years = pd.DataFrame([(e / e.shift(1).fillna(v.iloc[0]) - 1).rename(lambda k: k.year) for e, v in zip(end, vals)]).mean() * 100
        q = np.concatenate([(v.resample("QE").last().pct_change().dropna().iloc[:-1] * 100).values for v in vals])          # full quarters only
        # the median: a few huge quarters would make the plain average look better than what an account really compounds to
        quarter = {"typical_pct": round(float(np.median(q)), 1), "over_10": round(float((q >= 10).mean()), 3), "negative": round(float((q < 0).mean()), 3),
                   "best_pct": round(float(q.max()), 0), "worst_pct": round(float(q.min()), 0)}
        return {"per_year_pct": round(float(np.mean(grow)), 1), "quarter": quarter, "range_pct": [round(float(x), 1) for x in np.percentile(grow, [10, 90])],
                "worst_drop_pct": round(100 * float(np.mean([(v / v.cummax() - 1).min() for v in vals])), 1),
                "by_year": {int(y): round(float(r), 1) for y, r in years.items() if y >= 2017}}
    out = {"slots": AUTO_SLOTS, "per_week": AUTO_PER_WEEK, "draws": draws}
    for name, (weekly, slots, per_week) in runs.items():
        res = []
        for seed in range(draws):
            rng = np.random.default_rng(seed)
            res.append(account({d: {t: list(rng.permutation(x)) for t, x in v.items()} for d, v in weekly.items()}, paths, mk, plans, slots, per_week))
        out[name] = {**figures([v for v, _ in res]), "won": round(float(np.mean([(t > 0).mean() for _, t in res if len(t)])), 3)}
    idx, c, _ = mk.s["US"]
    out["sp500"] = figures([pd.Series(c, index=idx)[min(lists):]])
    return out


# ------------------------------------------------------------------ the market itself
def market_report(ref: pd.DataFrame, W: pd.DataFrame, paths: Paths) -> dict:
    spy = ref["SPY"].dropna()
    yr = lambda s: {int(k.year): round(100 * float(v), 1) for k, v in s.dropna().resample("YE").last().pct_change().dropna().items() if k.year >= 2017}  # noqa: E731
    dd = spy / spy.cummax() - 1
    drops, start = [], None
    for d, v in dd.items():
        if v < 0 and start is None:
            start = d
        elif v == 0 and start is not None:
            s = dd.loc[start:d]
            if s.min() <= -0.095 and start >= pd.Timestamp("2016-12-01"):
                drops.append({"from": str(start.date()), "low": str(s.idxmin().date()), "drop_pct": round(100 * float(s.min()), 1), "recovered": str(d.date())})
            start = None
    if start is not None and dd.loc[start:].min() <= -0.095:
        s = dd.loc[start:]
        drops.append({"from": str(start.date()), "low": str(s.idxmin().date()), "drop_pct": round(100 * float(s.min()), 1), "recovered": None})
    since = spy.loc["2016-12-30":]
    yrs = (since.index[-1] - since.index[0]).days / 365.25
    up = {k: round(float(((spy.shift(-n) / spy - 1).dropna().loc["2017":] > 0).mean()), 3) for k, n in (("1m", 21), ("3m", 63), ("12m", 252))}
    sect = {s: yr(ref[s]) for s in SECTORS if s in ref}
    # an ordinary stock: a random sample bought at the next open and held 3 months
    smp = W.sample(min(20000, len(W)), random_state=4)
    f = []
    for day, sym in zip(smp.date, smp.symbol):
        o, h, l, c, full = paths.after(sym, day, 63)
        if full and len(c) and o[0] > 0 and c[-1] == c[-1]:
            f.append(c[-1] / o[0] - 1)
    return {"sp500_by_year": yr(spy), "tsx_by_year": yr(ref["XIU.TO"]), "nasdaq_by_year": yr(ref["QQQ"]), "equal_weight_by_year": yr(ref["RSP"]),
            "sp500_per_year_pct": round(100 * (float(since.iloc[-1] / since.iloc[0]) ** (1 / yrs) - 1), 1), "drops": drops, "sp500_up_share": up,
            "sectors_by_year": sect, "ordinary_stock_up_3m": round(float(np.mean(np.array(f) > 0)), 3) if f else None}


def live_results() -> dict:
    """The app's own picks on the proven lists. Only picks old enough that winners AND losers had time to finish count:
    winners finish fast, losers slowly, so counting only 'finished' picks would look far too good at first."""
    from .learning import load_picks
    h = load_picks()
    out = {}
    if h.empty:
        return out
    age = (pd.Timestamp(date.today()) - pd.to_datetime(h.date)).dt.days
    for tab in ("steady", "leaders", "etf"):
        d = h[(h.tab == tab) & (age >= 180) & h.return_pct.notna() & (h.status != "skipped")]
        if len(d):
            out[tab] = {"n": int(len(d)), "wins": int((d.return_pct > 0).sum())}
    return out


# ------------------------------------------------------------------ run
def run(limit: int = 0, save: bool = True) -> dict:
    t0 = time.time()
    from .run import INCOME_ETF, NONSTOCK_ETF
    from .universe import company_ids, load_universe
    u = load_universe()
    stocks = u[~u.etf & ~u.spac & ~u.cef].symbol.tolist()
    nm = u.name.astype(str)
    etfs = u[u.etf & ~u.leveraged & ~nm.str.contains(INCOME_ETF.pattern, case=False, regex=True) & ~nm.str.contains(NONSTOCK_ETF.pattern, case=False, regex=True)].symbol.tolist()
    if limit:
        rng = np.random.default_rng(5)
        stocks = sorted(rng.choice(stocks, min(limit, len(stocks)), replace=False))
        etfs = sorted(rng.choice(etfs, min(limit // 4, len(etfs)), replace=False))
    etf_set = set(etfs)
    log.info("10-year learning: %d stocks, %d stock ETFs", len(stocks), len(etfs))
    R = pd.concat([x for x in chunks(REF)])
    f = R["Adj Close"] / R["Close"]
    ref = R.assign(v=R["Adj Close"]).pivot(index="date", columns="symbol", values="v").sort_index().astype("float64")
    opens = R.assign(v=R["Open"] * f).pivot(index="date", columns="symbol", values="v").sort_index().astype("float64")
    cal = ref["SPY"].dropna().index
    weeks = cal[range(255, len(cal), STEP)]
    weeks = weeks[weeks >= FIRST]
    vix = R[R.symbol == "^VIX"].set_index("date")["Close"].astype("float64")
    moods = _regime_series(ref["SPY"].dropna(), vix)
    mk = Market(ref, opens)
    paths, rows = Paths(), []
    todo = [s for s in stocks + etfs if s not in ("SPY", "XIU.TO")]
    for L in chunks(todo):
        try:
            rows += snapshots(L, ref, weeks, paths)
        except Exception as e:  # one broken batch must not stop the weekly learning
            log.warning("batch failed: %s", e)
    paths.finish()
    W = pd.concat(rows, ignore_index=True)
    del rows
    is_etf = W.symbol.isin(etf_set)
    ca = W.symbol.str.endswith((".TO", ".V"))
    E = W[is_etf & (W.dollar_vol >= np.where(ca, 5e5, 2e6))].reset_index(drop=True)
    W = W[~is_etf & (W.vol60 >= 0.10)]
    penny = W[(W.traded < 5) & (W.spread_proxy < 0.09) & (W.zero_vol_days == 0)].reset_index(drop=True)
    W = W[(W.traded >= 5) & (W.dollar_vol >= np.where(W.symbol.str.endswith((".TO", ".V")), 1e6, 3e6))].reset_index(drop=True)
    company = company_ids(u.symbol[~u.etf], u["name"][~u.etf])

    def one_listing(X: pd.DataFrame) -> pd.DataFrame:          # every company once per week, with its most traded listing (as in the live scan)
        v = X.dollar_vol * np.where(X.symbol.str.endswith((".TO", ".V")), 1.0, 1.38)
        return X[v == v.groupby([X.date, X.symbol.map(company)]).transform("max")].reset_index(drop=True)
    penny, W = one_listing(penny), one_listing(W)
    log.info("%s stock-weeks, %d stocks, %.0f s", f"{len(W):,}", W.symbol.nunique(), time.time() - t0)

    # ---- every week's lists, with the app's own code
    wk = {k: [] for k in ("steady", "leaders", "etf", "turnaround", "dip", "speculative", *OLD_LISTS)}
    need, dipn, pen = {}, {}, {}
    for day, g in W.groupby("date", sort=True):
        g = g.set_index("symbol")
        for tab, syms in proven.pick_lists(g, g.sector).items():
            wk[tab].append((day, syms))
        sig = strategy_signals(g)
        tech = factor_scores(g)["technical"]
        for s in OLD_LISTS:
            comp = (0.55 * sig[s] + 0.45 * (0.25 * tech + 0.375)).where(sig[s] > 0.25)
            top = proven.choose(comp, g.sector, 8, 3)
            wk[s].append((day, top))
            need.update({(day, r.Index): r for r in g.loc[top, LEVEL_COLS].itertuples()})
        wk["turnaround"].append((day, turnaround_picks(g, paths, day)))
        confirm = ((g.reversal_candle > 0).astype(int) + (g.higher_low > 0) + (g.close_gt_prev_high > 0) + ((g.reclaim_sma5 > 0) | (g.above_sma10 > 0))
                   + (g.ret5 > 0.01))
        dips = g[(g.drop_atr >= 2) & (g.drawdown20 <= -0.06) & (g.was_above200 > 0) & (confirm >= 3)]
        top = proven.choose(dips.drop_atr, g.sector, 8, 5)
        wk["dip"].append((day, top))
        dipn.update({(day, r.Index): r for r in g.loc[top, LEVEL_COLS + ["low10", "sma50", "pre_drop_level"]].itertuples()})
    for day, g in E.groupby("date", sort=True):
        g = g.set_index("symbol")
        wk["etf"].append((day, list(g.mom_12_1.where(g.dist_sma200 > 0).dropna().nlargest(9).index)))
    for day, g in penny.groupby("date", sort=True):
        g = g.set_index("symbol")
        sig = strategy_signals(g)[["momentum_breakout", "post_earnings_drift", "oversold_bounce"]].max(axis=1)
        top = proven.choose((0.55 * sig + 0.45 * (0.25 * factor_scores(g)["technical"] + 0.375)).where(sig > 0.25), g.sector, 15, 4)
        wk["speculative"].append((day, top))
        pen.update({(day, r.Index): r for r in g.loc[top, LEVEL_COLS].itertuples()})

    lists, plans, book = {}, {}, (paths, mk)
    # the steady list's goal: the biggest one that about 9 of 10 picks reached, over all years and in both halves
    for goal in STEADY_GOALS:
        p = {**proven.PLANS["steady"], "goal": goal}
        T = replay(wk["steady"], paths, mk, plan_rule(paths, p), p["days"])
        c = card(T, moods, "Steady", p)
        if c.get("win_rate", 0) >= NINE_OF_TEN and min(c["win_rate_first_half"], c["win_rate_second_half"]) >= NINE_OF_TEN - 0.02:
            break
    lists["steady"], plans["steady"] = card(T, moods, "Steady", p, book), p
    for tab, label in (("leaders", "Leaders"), ("etf", "ETFs")):
        p = dict(proven.PLANS[tab])
        lists[tab] = card(replay(wk[tab], paths, mk, plan_rule(paths, p), p.get("days", 252)), moods, label, p, book)
        plans[tab] = p
    for tab in proven.TABS:
        c, g = lists[tab], control_group(W, tab, paths, mk, plans[tab])
        c["random"], h = g, c["hold_all"]
        if "trend" in plans[tab]:
            # a list built for return must beat the S&P 500 in both halves of the decade, and clearly beat random stocks with the same plan
            good = h["per_year_pct"] > h["sp500_pct"] + 1 and h["per_year_pct"] > g["per_year_pct"] + 1 and all(h[x][0] > h[x][1] for x in ("first_half", "second_half"))
            c["status"] = "proven" if good else "lagging" if h["per_year_pct"] < h["sp500_pct"] else "mixed"
        elif c["status"] == "proven" and not (c["win_rate"] > g["win_rate"] and c["avg_pct"] > g["avg_pct"]):
            c["status"] = "mixed"             # the plan works, but the choice adds nothing to it
        log.info("%s: %.1f%% winners, %+.2f%% per pick, all picks held %+.1f%% a year (S&P 500 %+.1f%%); random stocks with the same plan %.1f%%, %+.2f%%, %+.1f%%",
                 c["label"], 100 * c["win_rate"], c["avg_pct"], h["per_year_pct"], h["sp500_pct"], 100 * g["win_rate"], g["avg_pct"], g["per_year_pct"])
    for s, (hz, label) in OLD_LISTS.items():
        lists[s] = {**card(replay(wk[s], paths, mk, atr_rule(paths, need, hz), HOLD_DAYS[hz]), moods, label, None, book), "tab": hz}
    lists["turnaround"] = {**card(replay(wk["turnaround"], paths, mk, plan_rule(paths, {"goal": 0.30, "stop": 0.18, "days": 90}), 90), moods, "Turnarounds", None, book), "tab": "turnaround"}
    lists["dip"] = {**card(replay(wk["dip"], paths, mk, dip_rule(paths, dipn), 40), moods, "Dip & Reversal (price rules only)", None, book), "tab": "dip"}
    lists["speculative"] = {**card(replay(wk["speculative"], paths, mk, atr_rule(paths, pen, "short"), HOLD_DAYS["short"]), moods, "Penny stocks", None, book), "tab": "speculative"}
    # the older tabs are mixes of those strategies
    for tab in ("short", "medium", "long"):
        part = [lists[s] for s, (hz, _) in OLD_LISTS.items() if hz == tab and lists[s].get("win_rate") is not None]
        n = sum(x["picks"] for x in part)
        if n:
            mean = lambda k: sum(x[k] * x["picks"] for x in part) / n  # noqa: E731
            lists[tab] = {"label": tab, "picks": n, "win_rate": round(mean("win_rate"), 4), "avg_pct": round(mean("avg_pct"), 2), "vs_market_pct": round(mean("vs_market_pct"), 2),
                          "avg_win_pct": round(mean("avg_win_pct"), 1), "avg_loss_pct": round(mean("avg_loss_pct"), 1),
                          "status": "lagging" if all(x["status"] == "lagging" for x in part) else "mixed", "parts": [x["label"] for x in part]}
    lv = live_results()
    for k, v in lv.items():
        lists[k]["live"] = v
    acc = account_report(wk, W, paths, mk, plans)
    log.info("accounts, %% per year / worst drop: %s", ", ".join(f"{k} {v['per_year_pct']:+.1f} / {v['worst_drop_pct']:.0f}" for k, v in acc.items() if isinstance(v, dict) and "per_year_pct" in v))
    out = {"updated": date.today().isoformat(), "version": 2, "runtime_sec": round(time.time() - t0), "stocks": int(W.symbol.nunique()), "stock_weeks": int(len(W)),
           "first_week": str(W.date.min().date()), "last_week": str(W.date.max().date()), "lists": lists, "plans": plans, "account": acc, "market": market_report(ref, W, paths),
           "limits": "Only stocks still listed today are included, which flatters every result a little. Costs of 0.2% per trade are included; taxes are not. Past results do not guarantee future ones."}
    for k in ("steady", "leaders", "etf", *OLD_LISTS, "turnaround", "dip", "speculative"):
        c = lists[k]
        log.info("%-20s %5d picks  win %.0f%%  avg %+.1f%%  vs market %+.1f%%  ahead %s/%s years  all held %+.1f%% a year  -> %s", k, c["picks"], 100 * (c.get("win_rate") or 0),
                 c.get("avg_pct", 0), c.get("vs_market_pct", 0), c.get("years_ahead"), c.get("years"), (c.get("hold_all") or {}).get("per_year_pct", 0), c["status"])
    log.info("Steady goal chosen: %+.0f%%. Done in %.0f s", 100 * plans["steady"]["goal"], time.time() - t0)
    if save and W.symbol.nunique() >= 1500 and lists["steady"]["picks"] >= 500:          # never replace good learning with a broken download
        proven.FILE.write_text(json.dumps(out, separators=(",", ":"), default=float))
    elif save:
        log.warning("not saved: too little data (%d stocks)", W.symbol.nunique())
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", type=int, default=0, help="only this many random stocks (trial run, not saved)")
    ap.add_argument("--no-save", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("yfinance", "urllib3", "peewee"):
        logging.getLogger(noisy).setLevel(logging.CRITICAL)
    run(limit=a.symbols, save=not a.no_save and not a.symbols)


if __name__ == "__main__":
    main()
