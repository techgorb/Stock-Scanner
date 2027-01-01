"""Learning from the whole market, not only from the app's own picks.

Every full scan looks back over the last ~12 months of ALL liquid stocks:
  * samples: what each stock looked like on a date (the same features the picks use) and what happened
    over the next 20 trading days (target-before-stop outcome with the same ATR rules, and raw return).
    These train the success model (recent months weigh more) and feed strategy trust per market mood.
  * factor leadership: which traits led the winners over the last 3 months vs 12 months.
  * missed winners: the biggest gainers of the last week / month / 3 months that were NOT picked, with the
    reason (illiquid, downtrend before the jump, one-day news jump, ranked just outside the list...)."""
from __future__ import annotations

import logging
from datetime import date

import numpy as np
import pandas as pd

from .config import MIN_DOLLAR_VOL
from .indicators import snapshot
from .learning import ML_FEATURES
from .levels import compute_levels, simulate_fill
from .strategies import STRATEGIES, factor_scores, strategy_signals

log = logging.getLogger(__name__)
HZ_OF = {s: v["horizons"][0] for s, v in STRATEGIES.items()}
FEATURE_LABELS = {
    "mom_12_1": "12-month momentum", "ret21": "1-month momentum", "rs63": "beating the market (3 months)",
    "dist_52w_high": "close to 52-week high", "vol60": "high volatility", "dist_sma200": "above 200-day average",
    "rsi14": "high RSI (strong recent buying)", "vol_surge": "volume surge", "obv_slope": "accumulation (OBV rising)",
    "drawdown20": "recent pullback depth", "adx": "strong trend (ADX)", "atr_pct": "big daily swings",
}


def _regimes(spy: pd.Series, vix: pd.Series) -> pd.Series:
    from .backtest import _regime_series
    return _regime_series(spy.dropna(), vix)


def build_samples(frames: dict[str, pd.DataFrame], panel: dict[str, pd.DataFrame], symbols: list[str],
                  spy: pd.Series, vix: pd.Series, lookback: int = 260, step: int = 5, per_date: int = 1200,
                  fwd: int = 20, seed: int = 7, sector_map: dict | None = None) -> pd.DataFrame:
    close = frames["close"]
    syms = [s for s in symbols if s in close.columns]
    if len(close) < lookback + fwd + 5 or not syms:
        return pd.DataFrame()
    O, H, L, C = (panel[k].reindex(index=close.index, columns=close.columns) for k in ("Open", "High", "Low", "Close"))
    col = {c: i for i, c in enumerate(close.columns)}
    Ov, Hv, Lv, Cv = O.values, H.values, L.values, C.values
    regimes = _regimes(spy, vix)
    rng = np.random.default_rng(seed)
    sector_map = sector_map or {}
    vix_d = vix.reindex(close.index).ffill() if len(vix) else pd.Series(np.nan, index=close.index)
    r63, r21 = frames["ret63"], frames["ret21"]
    above50 = (frames["close"][syms] > frames["sma50"][syms])
    rows = []
    for ti in range(len(close) - lookback, len(close) - fwd - 1, step):
        d = close.index[ti]
        snap = snapshot({k: v[syms] for k, v in frames.items() if isinstance(v, pd.DataFrame) and set(syms) <= set(v.columns)}, ti)
        snap = snap[(snap.dollar_vol > MIN_DOLLAR_VOL) & (snap.close > 3) & (snap.n_days > 200) & (snap.vol60 >= 0.1)]
        if len(snap) < 50:
            continue
        if len(snap) > per_date:
            snap = snap.loc[rng.choice(snap.index, per_date, replace=False)]
        sig = strategy_signals(snap)
        fs = factor_scores(snap)
        best = sig.idxmax(axis=1)
        reg = regimes.get(d, "sideways_low")
        ctx = {"mkt_breadth50": float(above50.iloc[ti].mean()),
               "mkt_spy200": float(frames["dist_sma200"]["SPY"].iloc[ti]) if "SPY" in frames["dist_sma200"] else np.nan,
               "vix_level": float(vix_d.iloc[ti]) if pd.notna(vix_d.iloc[ti]) else np.nan}
        spy63 = float(r63["SPY"].iloc[ti]) if "SPY" in r63 else 0.0
        spy21 = float(r21["SPY"].iloc[ti]) if "SPY" in r21 else 0.0
        for sym, r in snap.iterrows():
            lv = compute_levels(r.close, r.atr, "short", r.support20, r.resist60, None, r.vol60)
            if not lv:
                continue
            j = col[sym]
            st, ret, days = simulate_fill(Ov[ti + 1:, j], Hv[ti + 1:, j], Lv[ti + 1:, j], Cv[ti + 1:, j], lv["stop"], lv["target"], fwd)
            if st in ("open", "skipped"):
                continue
            c_fwd = Cv[min(ti + fwd, len(close) - 1), j]
            succ = 1.0 if st == "target" else (0.0 if st == "stop" else float(np.clip(0.5 + ret / (2 * (lv["entry"] - lv["stop"]) / lv["entry"]), 0, 1)))
            row = {"date": d, "symbol": sym, "strategy": best[sym], "signal": float(sig.at[sym, best[sym]]), "horizon": "short",
                   "tab": "market", "regime": reg, "status": st, "ret": ret, "fwd20": float(c_fwd / r.close - 1),
                   "success": succ, "risk_reward": lv["risk_reward"], "upside": lv["upside_pct"] / 100, "source": "market"}
            for k in ML_FEATURES:
                if k in r.index:
                    row[k] = float(r[k])
            row.update(ctx)
            etf = sector_map.get(sym)
            if etf and etf in r63:
                row["sector_rs63"] = float(r63[etf].iloc[ti]) - spy63
                row["sector_rs21"] = float(r21[etf].iloc[ti]) - spy21
            for g in fs.columns:
                row[g] = float(fs.at[sym, g])
            rows.append(row)
    out = pd.DataFrame(rows)
    log.info("Whole-market learning: %d real examples from %d dates", len(out), out["date"].nunique() if len(out) else 0)
    return out


def factor_leadership(samples: pd.DataFrame) -> dict:
    """Rank correlation of each trait with the next-20-day return: last 3 months vs last 12 months."""
    if samples.empty:
        return {}
    d = samples.copy()
    d["date"] = pd.to_datetime(d["date"])
    recent = d[d["date"] >= d["date"].max() - pd.Timedelta(days=92)]
    out = []
    for k, label in FEATURE_LABELS.items():
        if k not in d:
            continue
        def ic(x):
            g = x[[k, "fwd20"]].dropna()
            if len(g) < 200:
                return np.nan
            return float(g.groupby(x.loc[g.index, "date"]).apply(lambda z: z[k].rank().corr(z["fwd20"].rank()) if len(z) > 30 else np.nan).mean())
        out.append({"trait": label, "key": k, "ic_3m": round(ic(recent), 3), "ic_12m": round(ic(d), 3)})
    out = [o for o in out if not np.isnan(o["ic_3m"])]
    out.sort(key=lambda o: -o["ic_3m"])
    return {"traits": out, "note": "Correlation between each trait and the next 20 days' return across all liquid stocks "
                                   "(+ = stocks with more of it did better). 0.05 is already meaningful in markets."}


def strategy_evidence(samples: pd.DataFrame) -> pd.DataFrame:
    """Samples where a strategy fired strongly, i.e. what would have happened had the app picked them."""
    if samples.empty:
        return samples
    s = samples[samples["signal"] > 0.3].copy()
    s["horizon"] = s["strategy"].map(HZ_OF)
    s["tab"] = s["horizon"]
    return s


PICKED_COLS = ["symbol", "date", "tab", "entry", "fill_date", "fill_price", "status", "exit_date"]


def _picks_during(picked: pd.DataFrame, sym: str, d0: str) -> pd.DataFrame:
    """The picks of a stock that were alive at some point since d0 (first one first): made since then, or made earlier and still held."""
    p = picked[(picked.symbol == sym) & (picked.status != "skipped")]
    held = (p.status == "open") | (p.exit_date.astype(str) > d0)
    return p[(p.date >= d0) | held].sort_values("date")


def _since_pick(p0: pd.Series, c: pd.Series, o: pd.Series | None) -> tuple[float, float]:
    """(price paid, change since then), counted from the opening price the pick could really be bought at. That day's closing
    price would be wrong: it can already include the jump."""
    if not (isinstance(p0.fill_date, str) and p0.fill_date):
        return float(p0.entry), 0.0                          # picked just now, not traded yet
    day = pd.Timestamp(p0.fill_date)
    base = float(o.get(day, np.nan)) if o is not None else np.nan
    if not base > 0:
        later = c.loc[day:].dropna()
        base = float(later.iloc[0]) if len(later) else np.nan
    paid = float(p0.fill_price) if pd.notna(p0.fill_price) else base
    return paid, (float(c.iloc[-1] / base - 1) if base > 0 else np.nan)


def missed_winners(close: pd.DataFrame, frames: dict[str, pd.DataFrame], liquid: list[str], hist: pd.DataFrame,
                   names: dict[str, str], top: int = 12, opens: pd.DataFrame | None = None) -> dict:
    out = {}
    syms = [s for s in liquid if s in close.columns]
    picked = hist.reindex(columns=PICKED_COLS)
    first_scan = str(picked["date"].min()) if len(picked) else None
    for label, w in (("week", 5), ("month", 21), ("quarter", 63)):
        if len(close) <= w + 1:
            continue
        c = close[syms]
        gain = (c.iloc[-1] / c.iloc[-1 - w] - 1).dropna().sort_values(ascending=False).head(top)
        t0 = len(close) - 1 - w
        d0 = str(close.index[t0].date())
        snap0 = snapshot({k: v for k, v in frames.items()}, t0)
        sig0 = strategy_signals(snap0.loc[snap0.index.intersection(gain.index)])
        liq_all = snap0[(snap0.dollar_vol > MIN_DOLLAR_VOL) & (snap0.close > 3)]
        pre_all = 0.6 * strategy_signals(liq_all).max(axis=1) + 0.4 * factor_scores(liq_all)["technical"]
        rows = []
        for sym, g in gain.items():
            p = _picks_during(picked, sym, d0)
            daily = (c[sym].iloc[t0:] / c[sym].iloc[t0:].shift(1) - 1).dropna()
            big_day = float(daily.max()) if len(daily) else 0.0
            big_date = str(daily.idxmax().date()) if len(daily) else ""
            r0 = snap0.loc[sym] if sym in snap0.index else None
            extra = {}
            if len(p):
                p0 = p.iloc[0]
                pk_px, after = _since_pick(p0, c[sym], opens[sym] if opens is not None and sym in opens else None)
                before = float((1 + g) / (1 + after) - 1) if after == after else np.nan
                share = np.log1p(after) / np.log1p(g) if after == after and g > 0 else 0.0   # share of the move caught
                extra = {"picked_on": str(p0.date), "pick_price": round(pk_px, 4) if pk_px == pk_px else None,
                         "gain_after_pick_pct": round(after * 100, 1) if after == after else None,
                         "gain_before_pick_pct": round(before * 100, 1) if before == before else None}
                late_note = (" The app only started scanning on " + first_scan + ", so it could not have picked it earlier."
                             if first_scan and d0 < first_scan and str(p0.date) <= str(pd.Timestamp(first_scan).date() + pd.Timedelta(days=7)) else "")
                if p0.date < d0:
                    reason, kind = f"Picked ✅ ({p0.tab}) on {p0.date} at {pk_px:.2f}, before this move: {after * 100:+.0f}% since the pick.", "picked"
                elif share >= 0.5:
                    reason, kind = (f"Picked ✅ ({p0.tab}) on {p0.date} at {pk_px:.2f}: {after * 100:+.0f}% since the pick "
                                    f"(caught most of the {g * 100:+.0f}% move)."), "picked"
                else:
                    reason, kind = (f"Picked late ({p0.tab}) on {p0.date} at {pk_px:.2f}, after it had already risen {before * 100:+.0f}%; "
                                    f"{after * 100:+.0f}% since the pick, so most of the {g * 100:+.0f}% move was missed.{late_note}"), "picked_late"
            elif r0 is None or pd.isna(r0.get("dollar_vol")):
                reason, kind = "Not enough price history at the time.", "data"
            elif r0.dollar_vol < MIN_DOLLAR_VOL or r0.close < 3:
                reason, kind = "Too small or too thinly traded at the time to pass the safety filters.", "illiquid"
            elif big_day > 0.08 and big_day >= 0.6 * g:
                reason, kind = (f"Most of the gain came in one day ({big_day * 100:+.0f}% on {big_date}): a news or earnings jump "
                                "that could not be seen in advance on the chart."), "news_jump"
            else:
                ms = float(sig0.loc[sym].max()) if sym in sig0.index else 0.0
                if ms < 0.15:
                    reason = ("It was in a downtrend before it rose; the strategies avoid falling stocks." if (r0.get("dist_sma200") or 0) < 0
                              else "No strategy setup at the time (no breakout, pullback or momentum signal yet).")
                    kind = "no_setup"
                else:
                    pre = 0.6 * ms + 0.4 * float(factor_scores(snap0.loc[[sym]])["technical"].iloc[0])
                    pct = float((pre_all < pre).mean())
                    reason, kind = f"Had a setup and ranked in the top {100 - pct * 100:.0f}% of the market, but outside the final short-list.", "ranked_out"
            if first_scan and d0 < first_scan and kind not in ("picked", "picked_late"):
                reason += " (This was before the app started scanning.)"
            rows.append({"symbol": sym, "name": names.get(sym, ""), "gain_pct": round(float(g) * 100, 1), "kind": kind, "reason": reason, **extra})
        kinds = pd.Series([r["kind"] for r in rows]).value_counts().to_dict()
        out[label] = {"since": d0, "rows": rows, "kinds": {k: int(v) for k, v in kinds.items()}}
    return out


def biggest_losers(close: pd.DataFrame, frames: dict[str, pd.DataFrame], liquid: list[str], hist: pd.DataFrame,
                   names: dict[str, str], top: int = 12, opens: pd.DataFrame | None = None) -> dict:
    """The biggest fallers among tradable stocks: did the app avoid them, or did it pick them? And why did they fall?"""
    out = {}
    syms = [s for s in liquid if s in close.columns]
    picked = hist.reindex(columns=PICKED_COLS)
    spy = close["SPY"] if "SPY" in close.columns else (close["XIU.TO"] if "XIU.TO" in close.columns else None)
    for label, w in (("week", 5), ("month", 21), ("quarter", 63)):
        if len(close) <= w + 1:
            continue
        t0 = len(close) - 1 - w
        d0 = str(close.index[t0].date())
        snap0 = snapshot({k: v for k, v in frames.items()}, t0)
        ok = snap0[(snap0.dollar_vol > MIN_DOLLAR_VOL) & (snap0.close > 3)].index.intersection(syms)   # tradable at the time
        c = close[list(ok)]
        chg = (c.iloc[-1] / c.iloc[t0] - 1).dropna().sort_values().head(top)
        mkt = float(spy.iloc[-1] / spy.iloc[t0] - 1) if spy is not None else 0.0
        rows = []
        for sym, g in chg.items():
            r0 = snap0.loc[sym]
            p = _picks_during(picked, sym, d0)
            daily = (c[sym].iloc[t0:] / c[sym].iloc[t0:].shift(1) - 1).dropna()
            worst = float(daily.min()) if len(daily) else 0.0
            worst_date = str(daily.idxmin().date()) if len(daily) else ""
            extra = {}
            if len(p):
                p0 = p.iloc[0]
                _, after = _since_pick(p0, c[sym], opens[sym] if opens is not None and sym in opens else None)
                extra = {"picked_on": str(p0.date), "loss_since_pick_pct": round(after * 100, 1) if after == after else None}
                reason, kind = (f"Picked ({p0.tab}) on {p0.date}: {after * 100:+.0f}% since the pick. The stop limits the damage; "
                                "this pick counts against the strategy that chose it, so it is trusted less in this kind of market."), "picked"
            elif (r0.get("dist_sma200") or 0) < 0:
                reason, kind = "Already in a downtrend (below its 200-day average) before it fell: the strategies avoid falling stocks.", "avoided_downtrend"
            elif (r0.get("ret63") or 0) > 0.8 and (r0.get("dist_sma200") or 0) > 0.6 or (r0.get("rsi14") or 50) > 80:
                reason, kind = (f"Was overheated before the fall (RSI {r0.get('rsi14', 0):.0f}, {r0.get('ret63', 0) * 100:+.0f}% in 3 months): "
                                "the history caution rules flag stocks like this."), "avoided_overheated"
            elif worst <= -0.08 and worst <= 0.6 * g:
                reason, kind = (f"Most of the fall came in one day ({worst * 100:.0f}% on {worst_date}): a news or earnings shock "
                                "that could not be seen in advance on the chart."), "news_drop"
            elif mkt <= -0.05 and g <= 0 and mkt / g >= 0.4:
                reason, kind = f"Mostly a market-wide fall (the market moved {mkt * 100:+.0f}%).", "market"
            else:
                reason, kind = "Fell from an uptrend without a clear warning sign beforehand.", "no_warning"
            rows.append({"symbol": sym, "name": names.get(sym, ""), "change_pct": round(float(g) * 100, 1), "kind": kind,
                         "reason": reason, **extra})
        kinds = pd.Series([r["kind"] for r in rows]).value_counts().to_dict()
        out[label] = {"since": d0, "rows": rows, "kinds": {k: int(v) for k, v in kinds.items()},
                      "market_pct": round(mkt * 100, 1)}
    return out
