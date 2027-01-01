"""Learning engine: record picks, evaluate outcomes, update per-regime strategy and factor weights,
and train a gradient-boosting success model on backtest + live samples."""
from __future__ import annotations

import json
import logging
import pickle
from datetime import date, datetime

import numpy as np
import pandas as pd

from .config import CACHE_DIR, DATA_DIR
from .levels import simulate, simulate_trail
from .strategies import FACTOR_GROUPS, STRATEGIES
from .universe import company_ids

log = logging.getLogger(__name__)
PICKS_FILE = DATA_DIR / "picks_history.csv"
PAYOUTS_FILE = DATA_DIR / "payouts.json"
WEIGHTS_FILE = DATA_DIR / "weights.json"
MODEL_FILE = CACHE_DIR / "model.pkl"              # rebuilt automatically if the cache is lost
BT_SAMPLES = CACHE_DIR / "backtest_samples.parquet"
REGIMES = ["bull_low", "bull_high", "sideways_low", "sideways_high", "bear_low", "bear_high"]
ML_FEATURES = ["dist_sma20", "dist_sma50", "dist_sma200", "slope50", "slope200", "rsi14", "rsi2", "macd_hist", "ret5",
               "ret21", "ret63", "ret126", "mom_12_1", "atr_pct", "adx", "di_diff", "vol_surge", "obv_slope", "ad_slope",
               "dist_52w_high", "dist_52w_low", "vol20", "vol60", "drawdown20", "drop_atr", "rs21", "rs63",
               "risk_reward", "upside", "horizon_code", "strategy_code", "regime_code",
               # market context (added so the model can learn when setups work, not only what they look like)
               "sector_rs63", "sector_rs21", "mkt_breadth50", "mkt_spy200", "vix_level"]
PICK_COLS = ["id", "date", "tab", "horizon", "symbol", "name", "strategy", "regime", "entry", "target", "stop",
             "hold_days", "score", "confidence", "features", "status", "exit_date", "exit_price", "return_pct",
             "bench", "bench_return_pct", "excess_pct", "days_held", "cause_label",
             "last_price", "last_checked", "progress_pct", "high_since", "high_date", "low_since", "low_date",
             "stop_now", "half_taken",
             # how the result is measured: first trading day after the scan, bought at its opening price
             "scan_time", "exit_rule", "fill_date", "fill_price", "split_factor"]
TEXT_COLS = ["id", "date", "tab", "horizon", "symbol", "name", "strategy", "regime", "features", "status", "exit_date",
             "bench", "cause_label", "last_checked", "high_date", "low_date", "half_taken",
             "scan_time", "exit_rule", "fill_date"]
HALF_LIFE_DAYS = 180
GAP_WAIT_DAYS = 3
DONE = ("target", "stop", "expired", "sold")      # finished picks; "sold" = the uptrend ended (Leaders), with a gain or a loss
PLAN_TABS = ("steady", "etf", "turnaround")      # lists whose plan is a % of the price really paid


# ---------------------------------------------------------------------------------- weights
def default_weights() -> dict:
    return {"strategy": {r: {s: 1.0 for s in STRATEGIES} for r in REGIMES},
            "hit_rate": {r: {s: None for s in STRATEGIES} for r in REGIMES},
            "factor": {h: {g: 0.25 for g in FACTOR_GROUPS} for h in ("short", "medium", "long", "etf", "speculative")},
            "counts": {}, "updated": None, "source": "default"}


def load_weights() -> dict:
    if WEIGHTS_FILE.exists():
        try:
            w = json.loads(WEIGHTS_FILE.read_text())
            base = default_weights()
            for k, v in base.items():
                w.setdefault(k, v)
            for r in REGIMES:
                w["strategy"].setdefault(r, {s: 1.0 for s in STRATEGIES})
                for s in STRATEGIES:
                    w["strategy"][r].setdefault(s, 1.0)
            return w
        except ValueError:
            pass
    return default_weights()


def save_weights(w: dict) -> None:
    w["updated"] = datetime.utcnow().isoformat(timespec="minutes") + "Z"
    WEIGHTS_FILE.write_text(json.dumps(w, indent=1, default=float))


def success_value(status: str, ret: float, entry: float, stop: float) -> float:
    """1 = target hit, 0 = stopped out, expired = partial credit by R-multiple."""
    if status == "target":
        return 1.0
    if status == "stop" and not ret > 0:      # a trailing stop can close a pick with a profit: partial credit then
        return 0.0
    risk = (entry - stop) / entry if entry and stop else 0.05
    return float(np.clip(0.5 + ret / (2 * max(risk, 1e-3)), 0, 1))


def update_weights(samples: pd.DataFrame, prior: pd.DataFrame | None = None, prior_strength: float = 25.0,
                   recent: pd.DataFrame | None = None, recent_strength: float = 40.0) -> dict:
    """samples: closed live picks [date, strategy, regime, success, factor scores...].
    prior: backtest samples with the same columns (down-weighted so live results dominate over time)."""
    w = load_weights()
    today = pd.Timestamp(date.today())

    def stats(df: pd.DataFrame, decay: bool) -> pd.DataFrame:
        if df is None or df.empty:
            return pd.DataFrame(columns=["strategy", "regime", "a", "n"])
        d = df.copy()
        age = (today - pd.to_datetime(d["date"])).dt.days.clip(lower=0)
        d["wt"] = 0.5 ** (age / HALF_LIFE_DAYS) if decay else 1.0
        if "w" in d:                              # picks that are still running count less than finished ones
            d["wt"] = d["wt"] * d["w"]
        d["ws"] = d["wt"] * d["success"]
        return d.groupby(["strategy", "regime"]).agg(a=("ws", "sum"), n=("wt", "sum")).reset_index()

    live = stats(samples, True)
    bt = stats(prior, False)
    mk = stats(recent, True)      # last ~12 months of the whole market (recency-weighted)
    glob_bt = prior.groupby("strategy")["success"].mean().to_dict() if prior is not None and len(prior) else {}
    glob_live = samples.groupby("strategy")["success"].mean().to_dict() if samples is not None and len(samples) else {}
    # "neutral" = the average success rate across tested strategies, so untested strategies are not favoured
    if recent is not None and len(recent):
        glob_mk = recent.groupby("strategy")["success"].mean().to_dict()
        glob_bt = {k: 0.5 * glob_bt.get(k, v) + 0.5 * v for k, v in glob_mk.items()} | {k: v for k, v in glob_bt.items() if k not in glob_mk}
    neutral = float(np.mean(list(glob_bt.values()))) if glob_bt else 0.45
    w["neutral_rate"] = round(neutral, 4)
    counts = {}
    for r in REGIMES:
        for s in STRATEGIES:
            # shrink toward the long-run (backtest) rate; live results only move the anchor once there are many
            n_live_s = int((samples["strategy"] == s).sum()) if samples is not None and len(samples) else 0
            base = glob_bt.get(s, neutral)
            if n_live_s >= 30:
                base = 0.5 * base + 0.5 * glob_live.get(s, base)
            a, n = 0.0, 0.0
            b_row = bt[(bt.strategy == s) & (bt.regime == r)]
            if len(b_row):   # backtest prior, capped at prior_strength effective samples
                bn = float(b_row.n.iloc[0])
                scale = min(1.0, prior_strength / bn) if bn else 0
                a += float(b_row.a.iloc[0]) * scale
                n += bn * scale
            m_row = mk[(mk.strategy == s) & (mk.regime == r)]
            if len(m_row):   # what actually happened in the real market recently, capped so it informs but does not dominate
                mn = float(m_row.n.iloc[0])
                scale = min(1.0, recent_strength / mn) if mn else 0
                a += float(m_row.a.iloc[0]) * scale
                n += mn * scale
            l_row = live[(live.strategy == s) & (live.regime == r)]
            if len(l_row):
                a += float(l_row.a.iloc[0])
                n += float(l_row.n.iloc[0])
            k = 25.0  # strong shrinkage: it takes dozens of results, not one lucky pick, to change trust
            p = (a + k * base) / (n + k)
            w["hit_rate"][r][s] = round(p, 4)
            # weight multiplier: 1.0 = as good as the average strategy, bounded
            w["strategy"][r][s] = round(float(np.clip(0.3 + (p / max(neutral, 0.05)) * 0.7, 0.3, 1.8)), 3)
            counts[f"{r}|{s}"] = round(n, 1)
    w["counts"] = counts
    # factor group weights per horizon: correlation of group score with success (live first, else prior)
    src = samples if samples is not None and len(samples) >= 40 else prior
    if src is not None and len(src) >= 40:
        for h in w["factor"]:
            d = src[src["tab"] == h] if "tab" in src else src
            if len(d) < 40:
                continue
            raw = {}
            for g in FACTOR_GROUPS:
                if g in d and d[g].nunique() > 3:
                    c = np.corrcoef(d[g].astype(float), d["success"].astype(float))[0, 1]
                    raw[g] = max(0.05, 0.25 + (0 if np.isnan(c) else 2 * c))
                else:
                    raw[g] = 0.25
            tot = sum(raw.values())
            w["factor"][h] = {g: round(v / tot, 3) for g, v in raw.items()}
    # How far targets should be, per list: worked out afresh every time, and only from picks that had their full time.
    # (Never from the previous value: the same picks must not pull the targets closer again at every scan.)
    from .levels import REWARD_R
    rr = {}
    if samples is not None and len(samples) and "tab" in samples:
        for tab, g in samples.groupby("tab"):
            if "full" in g:
                g = g[g["full"] >= 1]
            if len(g) < 30:
                continue
            hz = {"etf": "medium", "income": "medium", "speculative": "short", "dip": "short", "turnaround": "medium"}.get(tab, tab)
            hit = float((g["status"] == "target").mean())
            flat = float(((g["status"] == "expired") & (g["return_pct"].abs() < 2)).mean())
            k = 0.85 if hit < 0.25 or flat > 0.4 else 1.1 if hit > 0.5 else 1.0
            rr[tab] = round(float(np.clip(REWARD_R.get(hz, 2.0) * k, 1.5, 3.5)), 2)
    w["reward_r"] = rr
    w["source"] = "live+backtest" if samples is not None and len(samples) else "backtest"
    save_weights(w)
    return w


# ---------------------------------------------------------------------------------- pick history
def load_picks() -> pd.DataFrame:
    if PICKS_FILE.exists():
        df = pd.read_csv(PICKS_FILE, dtype={"id": str})
        for c in PICK_COLS:
            if c not in df:
                df[c] = np.nan
        for c in TEXT_COLS:     # empty text columns would otherwise load as float and reject dates/labels
            df[c] = df[c].astype(object)
        return df[PICK_COLS]
    return pd.DataFrame(columns=PICK_COLS)


def record_picks(new: list[dict]) -> pd.DataFrame:
    """Append new picks. Every published pick stays on the record: a later scan never removes or replaces one, and a stock
    that is still open in the same list (also from this morning) is not a new pick."""
    hist = load_picks()
    if not new:
        return hist
    nd = pd.DataFrame(new)
    for c in PICK_COLS:
        if c not in nd:
            nd[c] = np.nan
    nd = nd[PICK_COLS]
    nd["status"] = "open"
    still_open = hist[hist.status == "open"][["symbol", "name", "tab"]]
    both = pd.concat([still_open, nd[["symbol", "name", "tab"]]])
    company = company_ids(both["symbol"], both["name"].fillna(""))                # CNI is not new while CNR.TO is still running
    key = set(zip(still_open.symbol.map(company), still_open.tab))
    nd = nd[[(company[s], t) not in key for s, t in zip(nd.symbol, nd.tab)]]
    nd = nd[~nd.id.isin(hist.id)]                 # picked and already finished today
    out = pd.concat([hist, nd], ignore_index=True) if len(nd) else hist
    out.to_csv(PICKS_FILE, index=False)
    return out


def _high_low(hist: pd.DataFrame, H: pd.DataFrame, L: pd.DataFrame) -> int:
    """Highest and lowest price since each pick was made (until it finished), with the dates.
    Open picks are refreshed every check; finished picks are filled in once."""
    n = 0
    for i, r in hist.iterrows():
        sym = r.symbol
        if sym not in H or sym not in L:
            continue
        if r.status != "open" and pd.notna(r.get("high_since")):
            continue
        if r.status == "skipped":
            continue
        start = pd.Timestamp(r.fill_date) if isinstance(r.get("fill_date"), str) and r.get("fill_date") else pd.Timestamp(r.date) + pd.Timedelta(days=1)
        end = pd.Timestamp(r.exit_date) if r.status != "open" and isinstance(r.exit_date, str) and r.exit_date else H.index[-1]
        win = (H.index >= start) & (H.index <= end)
        hi, lo = H.loc[win, sym].dropna(), L.loc[win, sym].dropna()
        if hi.empty or lo.empty:
            continue
        hist.loc[i, ["high_since", "high_date", "low_since", "low_date"]] = [
            round(float(hi.max()), 4), str(hi.idxmax().date()), round(float(lo.min()), 4), str(lo.idxmin().date())]
        n += 1
    return n


def _known_payouts() -> dict:
    """Big special payouts checked by hand that Yahoo's price history does not (yet) show: {symbol: {ex-date: amount per share}}."""
    try:
        return json.loads(PAYOUTS_FILE.read_text())
    except (OSError, ValueError):
        return {}


def _apply_payouts(F: pd.DataFrame, C: pd.DataFrame, payouts: dict) -> pd.DataFrame:
    """Put hand-checked payouts into the total-return factor unless Yahoo has adjusted for them by now."""
    for sym, days in payouts.items():
        if sym not in C:
            continue
        for day, amount in days.items():
            d = pd.Timestamp(day)
            before, since = C[sym].loc[C.index < d].dropna(), C.index >= d
            if before.empty or not since.any():
                continue
            step = 1 - float(amount) / float(before.iloc[-1])
            have = float(F.loc[before.index[-1], sym] / F.loc[since, sym].iloc[0])
            if 0 < step < 1 and have > 1 - 0.5 * (1 - step):
                F.loc[C.index < d, sym] *= step
    return F


def first_day_after(scan_time: str | None, day: str) -> tuple[pd.Timestamp, bool]:
    """The first day a pick could be bought: the scan's own day when it ran before the 9:30 open, otherwise a later day.
    Returns (date, whether that date itself counts)."""
    t = str(scan_time)[11:16] if isinstance(scan_time, str) and len(scan_time) >= 16 else ""
    return pd.Timestamp(day), bool(t) and t < "09:30"


def trend_line(close: pd.Series, n: int) -> pd.Series:
    """The n-day average the Leaders plan follows (needs almost all of the n days)."""
    return close.rolling(n, min_periods=int(0.95 * n)).mean()


def _ride(hist: pd.DataFrame, i, r: pd.Series, sym: str, k0: int, O: pd.DataFrame, C: pd.DataFrame, F, traded: pd.Series) -> None:
    """One pick with the plan "hold as long as the uptrend lasts" (proven.simulate_trend, the same function as in the 10-year test)."""
    from . import proven
    from .guard import more_trading_this_week
    ca = str(sym).endswith((".TO", ".V"))
    days = C.index[traded.values]                         # this stock's own trading days (the table also holds the other country's)
    c, o = C.loc[days, sym], O.loc[days, sym]
    line = trend_line(c, proven.PLANS["leaders"]["trend"])
    a = days.get_loc(C.index[k0])
    friday = proven.week_ends(days, more_trading_this_week(days[-1].date(), ca))
    ret, held, st = proven.simulate_trend(o.values[a:], c.values[a:], line.values[a:], friday[a:])
    if not held:
        return
    raw = lambda d: float(F.at[d, sym]) if F is not None else 1.0  # noqa: E731
    d1 = days[a + held - 1]
    k1 = C.index.get_loc(d1)
    bench = "XIU.TO" if ca else "SPY"
    b = C[bench].iloc[k0:k1 + 1].dropna() if bench in C else pd.Series(dtype=float)
    b0 = O[bench].iloc[k0] if bench in C and pd.notna(O[bench].iloc[k0]) else (b.iloc[0] if len(b) else np.nan)
    bret = float(b.iloc[-1] / b0 - 1) if len(b) and b0 > 0 else np.nan
    last, now = float(c.iloc[-1]), float(line.iloc[-1])
    hist.loc[i, ["fill_date", "fill_price"]] = [str(days[a].date()), round(float(o.iloc[a]) / raw(days[a]), 4)]
    hist.loc[i, ["return_pct", "bench", "bench_return_pct", "excess_pct", "days_held", "half_taken"]] = [
        round(ret * 100, 2), bench, round(bret * 100, 2) if bret == bret else np.nan, round((ret - bret) * 100, 2) if bret == bret else np.nan, int(held), ""]
    if st == "open":                                      # progress = how far the price is above its trend line (below 0: sold if the week closes there)
        hist.loc[i, ["last_price", "last_checked", "stop_now", "progress_pct"]] = [
            round(last / raw(days[-1]), 4), str(days[-1].date()), round(now / raw(days[-1]), 4) if now == now else np.nan, round(100 * (last / now - 1), 1) if now == now else np.nan]
        return
    px = round(float(o.iloc[a]) * (1 + ret) / raw(d1), 4)
    hist.loc[i, ["status", "exit_date", "exit_price", "last_price", "last_checked", "progress_pct"]] = ["sold", str(d1.date()), px, px, str(d1.date()), np.nan]


def trend_signals(panel: dict[str, pd.DataFrame], symbols) -> dict[str, dict]:
    """For holdings that follow the Leaders plan: today's trend line and whether the last finished week closed below it."""
    from . import proven
    from .guard import more_trading_this_week
    out = {}
    C, V = panel["Close"], panel.get("Volume")
    A = panel.get("Adj Close")
    for sym in symbols:
        if sym not in C:
            continue
        c = (A[sym] if A is not None else C[sym])[(V[sym] > 0) if V is not None and sym in V else slice(None)].dropna()
        if len(c) < 200:
            continue
        line = trend_line(c, proven.PLANS["leaders"]["trend"])
        fr = np.flatnonzero(proven.week_ends(c.index, more_trading_this_week(c.index[-1].date(), sym.endswith((".TO", ".V")))))
        if len(fr):
            k = int(fr[-1])
            out[sym] = {"line": round(float(line.iloc[-1]), 4), "week_end": str(c.index[k].date()), "below": bool(c.iloc[k] < line.iloc[k])}
    return out


def evaluate_open(panel: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Score the open picks the way a person would experience them: bought at the opening price of the first trading day after
    the scan, then the pick's own selling rule day by day (that first day included). The market is measured over the same days.
    A pick that opens beyond its stop or target is not bought at all ("skipped")."""
    hist = load_picks()
    if hist.empty:
        return hist
    H, L, C = panel["High"], panel["Low"], panel["Close"]
    O = panel.get("Open")
    if O is None:
        O = C
    F = None
    if "Adj Close" in panel:
        # put every bar on today's total-return scale (dividends / special distributions reinvested);
        # each pick's levels are then scaled by the same factor as of its pick date
        F = (panel["Adj Close"] / C).where(lambda f: (f > 0.2) & (f <= 1.0001)).ffill().fillna(1.0)
        F = _apply_payouts(F, C, _known_payouts())
        H, L, C, O = H * F, L * F, C * F, O * F
    splits = panel.get("Stock Splits")
    V = panel.get("Volume")
    changed = 0
    for i, r in hist[hist.status == "open"].iterrows():
        sym = r.symbol
        if sym not in C:
            continue
        day, same = first_day_after(r.get("scan_time"), r.date)
        after = (C.index >= day) if same else (C.index > day)
        traded = O[sym].notna() & C[sym].notna()
        if V is not None and sym in V:            # a holiday of the other country is filled with yesterday's price and no volume
            traded &= V[sym] > 0
        after &= (traded & after).cummax().values
        if not after.any():
            continue
        k0 = int(np.flatnonzero(after)[0])
        f0 = float(F[sym].iloc[max(k0 - 1, 0)]) if F is not None else 1.0
        if splits is not None and sym in splits:  # a split re-scales the whole price history: the plan must follow (once)
            x = splits[sym].iloc[k0:]
            k = float(x[x > 0].prod()) / (float(r.split_factor) if pd.notna(r.get("split_factor")) else 1.0)
            if abs(k - 1) > 0.001 and k > 0:
                log.info("%s: %g-for-1 split, plan re-scaled", sym, k)
                for col in ("entry", "stop", "target"):
                    r[col] = round(float(r[col]) / k, 4)
                hist.loc[i, ["entry", "stop", "target", "split_factor"]] = [r.entry, r.stop, r.target, float(x[x > 0].prod())]
        if r.get("exit_rule") == "trend":         # Leaders: no goal, no fixed stop; held as long as the uptrend lasts
            _ride(hist, i, r, sym, k0, O, C, F, traded)
            changed += 1
            continue
        entry, stop, target = float(r.entry) * f0, float(r.stop) * f0, float(r.target) * f0
        o, h, l, c = (x[sym].values[k0:] for x in (O, H, L, C))
        fill = float(o[0])
        if r.get("exit_rule") == "plan" and r.tab in PLAN_TABS and abs(fill / entry - 1) > 1e-4:
            # as in the 10-year test: goal and stop are measured from the price really paid, not from the evening before
            stop, target, entry = stop * fill / entry, target * fill / entry, fill
            hist.loc[i, ["entry", "stop", "target"]] = [round(x / f0, 4) for x in (entry, stop, target)]
        hist.loc[i, ["fill_date", "fill_price"]] = [str(C.index[k0].date()), round(fill / (float(F[sym].iloc[k0]) if F is not None else 1.0), 4)]
        changed += 1
        if fill <= stop or fill >= target:
            hist.loc[i, ["status", "exit_date", "last_checked"]] = ["skipped", str(C.index[k0].date()), str(C.index[k0].date())]
            hist.loc[i, ["return_pct", "bench_return_pct", "excess_pct", "days_held", "progress_pct"]] = np.nan
            continue
        hold = int(r.hold_days)
        if r.get("exit_rule") == "trail":
            sim = simulate_trail(h, l, c, fill, stop, target, hold, opens=np.r_[np.nan, o[1:]])
            st, ret, days = sim["status"], sim["ret"], sim["days"]
            hist.loc[i, ["stop_now", "half_taken"]] = [round(sim["stop_now"] / f0, 4), "yes" if sim["half_taken"] else ""]
        else:                                     # sell everything at the target, the stop or the time limit
            st, _, days = simulate(h, l, c, fill, stop, target, hold)
            px = float(c[max(days - 1, 0)])
            if st == "stop":                      # a gap through the stop sells at the open
                px = min(stop, float(o[days - 1])) if days > 1 and o[days - 1] == o[days - 1] else stop
            elif st == "target":
                px = max(target, float(o[days - 1])) if days > 1 and o[days - 1] == o[days - 1] else target
            ret = px / fill - 1
            hist.loc[i, ["stop_now", "half_taken"]] = [np.nan, ""]
        bench = "XIU.TO" if str(sym).endswith((".TO", ".V")) else "SPY"
        k1 = k0 + max(days - 1, 0)
        if st == "stop" and len(C) - 1 - k1 < GAP_WAIT_DAYS:
            # a big overnight gap can be a special payout, not a loss. Yahoo needs a day or two to adjust its history,
            # so the pick stays open (shown at today's price) for three trading days before the loss is booked
            prev = C[sym].iloc[:k1].dropna()
            if len(prev) and O[sym].iloc[k1] < prev.iloc[-1] * 0.88:
                log.info("%s: %.0f%% overnight gap on %s; waiting for adjusted prices before closing the pick", sym,
                         100 * (O[sym].iloc[k1] / prev.iloc[-1] - 1), C.index[k1].date())
                last = c[~np.isnan(c)]
                st, ret, days = "open", float(last[-1]) / fill - 1, len(c)
                k1 = k0 + days - 1
        bret = np.nan
        if bench in C:
            b0 = O[bench].iloc[k0] if pd.notna(O[bench].iloc[k0]) else C[bench].iloc[k0]
            b1 = C[bench].iloc[k0:k1 + 1].dropna()
            bret = float(b1.iloc[-1] / b0 - 1) if len(b1) and pd.notna(b0) else np.nan
        ex = round((ret - bret) * 100, 2) if pd.notna(bret) else np.nan
        hist.loc[i, ["return_pct", "bench", "bench_return_pct", "excess_pct", "days_held"]] = [
            round(ret * 100, 2), bench, round(bret * 100, 2) if pd.notna(bret) else np.nan, ex, int(days)]
        raw = float(F[sym].iloc[k1]) if F is not None else 1.0
        if st == "open":                          # still running: where it stands today
            hist.loc[i, ["last_price", "last_checked", "progress_pct"]] = [
                round(float(c[~np.isnan(c)][-1]) / raw, 4), str(C.index[-1].date()),
                round(100 * (float(c[~np.isnan(c)][-1]) - stop) / (target - stop), 1) if target > stop else np.nan]
            continue
        exit_px = round(fill * (1 + ret) / raw, 4)
        hist.loc[i, ["status", "exit_date", "exit_price", "last_price", "last_checked", "progress_pct"]] = [
            st, str(C.index[k1].date()), exit_px, exit_px, str(C.index[k1].date()), 100.0 if st == "target" else (0.0 if st == "stop" and ret <= 0 else np.nan)]
    changed += _high_low(hist, panel["High"], panel["Low"])   # raw prices: shown as prices on the site
    if changed:
        hist.to_csv(PICKS_FILE, index=False)
    log.info("Evaluated picks: %d closed, %d still open, %d never bought (opened past their stop or target)",
             int(hist.status.isin(DONE).sum()), int((hist.status == "open").sum()), int((hist.status == "skipped").sum()))
    return hist


def closed_samples(hist: pd.DataFrame) -> pd.DataFrame:
    d = hist[hist.status.isin(DONE)].copy()
    if d.empty:
        return d
    d["success"] = [success_value(s, r / 100, e, st) for s, r, e, st in zip(d.status, d.return_pct, d.entry, d["stop"])]
    feats = d["features"].apply(lambda x: json.loads(x) if isinstance(x, str) and x.startswith("{") else {})
    fdf = pd.DataFrame(list(feats.values), index=d.index)
    return pd.concat([d, fdf[[c for c in fdf.columns if c not in d.columns]]], axis=1)


def learning_samples(hist: pd.DataFrame, min_days: int = 5) -> pd.DataFrame:
    """What the app learns from: every pick that has had at least a week, finished OR still running.

    Learning only from finished picks is misleading: stops are hit within days while winners need weeks, so the first
    finished picks are mostly losers. A running pick counts with where it stands today, and with less weight while young."""
    d = hist[hist.status.isin([*DONE, "open"]) & hist.return_pct.notna()].copy()
    if d.empty:
        return d
    end = pd.to_datetime(hist.last_checked, errors="coerce").max()
    start = pd.to_datetime(d.fill_date.where(d.fill_date.notna() & (d.fill_date != ""), d.date), errors="coerce").fillna(pd.to_datetime(d.date))
    age = np.busday_count(start.values.astype("datetime64[D]"), np.datetime64(end if pd.notna(end) else pd.Timestamp(date.today()), "D"))
    hold = pd.to_numeric(d.hold_days, errors="coerce").fillna(20).clip(lower=5).values
    d["w"] = np.clip(age / hold, 0.1, 1.0)
    d["full"] = (age >= hold).astype(float)
    d = d[age >= min_days]
    if d.empty:
        return d
    d["success"] = [success_value("expired" if s == "open" else s, r / 100, e, st) for s, r, e, st in zip(d.status, d.return_pct, d.entry, d["stop"])]
    feats = d["features"].apply(lambda x: json.loads(x) if isinstance(x, str) and x.startswith("{") else {})
    fdf = pd.DataFrame(list(feats.values), index=d.index)
    return pd.concat([d, fdf[[c for c in fdf.columns if c not in d.columns]]], axis=1)


def outcome(status: str, ret_pct: float) -> str:
    """Plain-English outcome of a finished pick."""
    if status == "target":
        return "hit_target"
    r = ret_pct if pd.notna(ret_pct) else 0.0
    if r > 2:
        return "gained"
    if r >= -2:
        return "flat"
    if r >= -8:
        return "small_loss"
    return "big_loss"


def track_record(hist: pd.DataFrame) -> dict:
    d = closed_samples(hist)
    out = {"n_open": int((hist.status == "open").sum()), "n_closed": int(len(d)), "n_skipped": int((hist.status == "skipped").sum())}
    op = hist[(hist.status == "open") & hist.return_pct.notna()]
    if len(op):
        out["open_now"] = {"n": int(len(op)), "avg_return": round(float(op.return_pct.mean()), 2),
                           "avg_excess": round(float(op.excess_pct.mean()), 2) if op.excess_pct.notna().any() else None,
                           "beating_market": round(float((op.excess_pct > 0).mean()), 3) if op.excess_pct.notna().any() else None,
                           "in_profit": round(float((op.return_pct > 0).mean()), 3)}
    if d.empty:
        return out
    d["win"] = (d.return_pct > 0).astype(int)
    d["target_hit"] = (d.status == "target").astype(int)

    def agg(g):
        return {"n": int(len(g)), "hit_rate": round(float(g.target_hit.mean()), 3), "win_rate": round(float(g.win.mean()), 3),
                "avg_return": round(float(g.return_pct.mean()), 2), "avg_excess": round(float(g.excess_pct.mean()), 2)
                if g.excess_pct.notna().any() else None}

    out["overall"] = agg(d)
    d["outcome"] = [outcome(st, r) for st, r in zip(d.status, d.return_pct)]
    out["outcomes"] = {k: int(v) for k, v in d["outcome"].value_counts().items()}
    out["outcomes_by_tab"] = {t: {k: int(v) for k, v in g["outcome"].value_counts().items()} for t, g in d.groupby("tab")}
    for key in ("strategy", "tab", "regime", "cause_label"):
        sub = d[d[key].notna()] if key in d else d.iloc[0:0]
        out[f"by_{key}"] = {str(k): agg(g) for k, g in sub.groupby(key)}
    return out


def site_picks(hist: pd.DataFrame, finished: int = 600) -> list[dict]:
    """The picks the site shows, newest first: every pick that is still running (none may silently vanish) and the newest finished ones."""
    h = hist.drop(columns=["features"], errors="ignore").sort_values("date", ascending=False, kind="stable")
    done = h[h.status != "open"]
    return h.drop(index=done.index[finished:]).replace({np.nan: None}).to_dict(orient="records")


# ---------------------------------------------------------------------------------- ML model
def _codes(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    d["horizon_code"] = d.get("horizon", pd.Series("short", index=d.index)).map({"short": 0, "medium": 1, "long": 2}).fillna(0)
    d["strategy_code"] = d.get("strategy", pd.Series("", index=d.index)).map({s: i for i, s in enumerate(STRATEGIES)}).fillna(-1)
    d["regime_code"] = d.get("regime", pd.Series("", index=d.index)).map({r: i for i, r in enumerate(REGIMES)}).fillna(-1)
    for c in ML_FEATURES:
        if c not in d:
            d[c] = np.nan
    return d


def train_model(bt: pd.DataFrame | None, live: pd.DataFrame | None, market: pd.DataFrame | None = None) -> dict:
    """Gradient boosting on backtest + whole-market (last 12 months) + live pick samples.
    Walk-forward: train on the older 75%, test on the newest 25% (never on data it trained on)."""
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.metrics import roc_auc_score

    parts = [p for p in (bt, live, market) if p is not None and len(p)]
    if not parts:
        return {}
    d = _codes(pd.concat(parts, ignore_index=True))
    d["date"] = pd.to_datetime(d["date"], errors="coerce")       # picks store text dates, market samples timestamps
    d = d[d["success"].notna() & d["date"].notna()].sort_values("date")
    if len(d) < 300:
        return {"status": f"not enough samples ({len(d)})"}
    y = (d["success"] >= 0.5).astype(int)
    src = d.get("source", pd.Series("bt", index=d.index))
    age = (pd.Timestamp(date.today()) - pd.to_datetime(d["date"])).dt.days.clip(lower=0)
    wts = np.where(src.eq("live"), 3.0, np.where(src.eq("market"), 1.5 * 0.5 ** (age / 120), 1.0)).astype(float)
    X = d[ML_FEATURES].astype(float)
    cut = int(len(d) * 0.75)
    m = HistGradientBoostingClassifier(max_iter=200, learning_rate=0.05, max_leaf_nodes=15, l2_regularization=1.0,
                                       min_samples_leaf=40)
    m.fit(X.iloc[:cut], y.iloc[:cut], sample_weight=wts[:cut])
    try:
        auc = float(roc_auc_score(y.iloc[cut:], m.predict_proba(X.iloc[cut:])[:, 1]))
    except ValueError:
        auc = float("nan")
    m.fit(X, y, sample_weight=wts)
    MODEL_FILE.write_bytes(pickle.dumps({"model": m, "features": ML_FEATURES, "auc": auc, "n": len(d),
                                         "n_market": int(src.eq("market").sum()), "n_live": int(src.eq("live").sum()),
                                         "base_rate": float(y.mean()), "trained": date.today().isoformat()}))
    log.info("Success model trained on %d samples, walk-forward AUC %.3f", len(d), auc)
    return {"status": "ok", "n": len(d), "auc": round(auc, 3), "base_rate": round(float(y.mean()), 3)}


def load_model():
    if MODEL_FILE.exists():
        try:
            return pickle.loads(MODEL_FILE.read_bytes())
        except Exception:
            return None
    return None


def predict(model_blob, df: pd.DataFrame) -> pd.Series:
    if not model_blob:
        return pd.Series(np.nan, index=df.index)
    d = _codes(df)
    try:
        p = model_blob["model"].predict_proba(d[model_blob["features"]].astype(float))[:, 1]
    except Exception as e:
        log.warning("model predict failed: %s", e)
        return pd.Series(np.nan, index=df.index)
    # do not trust a model that does not beat chance out of sample
    auc = model_blob.get("auc") or 0.5
    shrink = float(np.clip((auc - 0.5) / 0.1, 0, 1))
    base = model_blob.get("base_rate", 0.45)
    return pd.Series(base + shrink * (p - base), index=df.index)
