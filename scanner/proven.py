"""The lists that passed the 10-year test (2017-2026, every US + Canadian stock, bought at the NEXT day's open, costs included).

  steady   calm, large companies in a long uptrend, bought after a small 3-8% dip. Small goal, wide stop, patience:
           about 9 of 10 reached the goal. The 1 in 10 that fail lose several times more than a winner makes.
  leaders  the smoothest, strongest uptrends among the 300 most traded stocks. Big goal, wide stop: about 2 of 3 win and
           the winners are larger than the losers.

The live scan (run.py) and the weekly 10-year test (learn10.py) both call the functions below, so what is tested is
exactly what is picked. Results, goals and success rates live in data/learning10.json and are refreshed every week.

Much of the high share of winners comes from the plan itself: randomly chosen large stocks with the steady plan win about 85% of
the time. The choice adds the rest (fewer losers, about twice the average gain). The weekly test measures that control group too,
and a list that is no better than random stocks loses its "proven" status."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from .config import DATA_DIR

FILE = DATA_DIR / "learning10.json"
STANDING_FILE = DATA_DIR / "proven_ranks.json"
COST = 0.002                     # 0.2% per round trip (spread + slippage), used in every test
MIN_AGE_DAYS = 252               # at least a year of trading history
TABS = ("steady", "leaders")
# plan = sell everything at the goal, at the stop, or after `days` trading days (whichever comes first)
PLANS = {"steady": {"goal": 0.05, "stop": 0.20, "days": 252}, "leaders": {"goal": 0.25, "stop": 0.25, "days": 252},
         "etf": {"goal": 0.25, "stop": 0.25, "days": 252}}
SIZE = {"steady": (10, 3), "leaders": (15, 4)}          # picks on the list, max per sector
POOL = {"steady": 1000, "leaders": 300}                  # chosen from this many most traded stocks
BASE_RATE = {"steady": 0.89, "leaders": 0.65, "etf": 0.68}          # used only until the first weekly test has run
LABELS = {"steady": "Steady uptrend after a small dip", "leaders": "Market leader in a smooth uptrend"}


# ------------------------------------------------------------------ measurements (wide frames: date x symbol)
def extra_frames(close: pd.DataFrame, vol60: pd.DataFrame, bench: pd.Series) -> dict[str, pd.DataFrame]:
    """Measurements the proven lists need on top of indicators.compute_frames."""
    r1 = close.pct_change(fill_method=None)
    x = r1.clip(-0.5, 0.5).fillna(0.0)
    b = bench.pct_change(fill_method=None).reindex(close.index).ffill().fillna(0.0)
    n = 120
    mb = b.rolling(n).mean()
    vb = (b ** 2).rolling(n).mean() - mb ** 2
    mx = x.rolling(n).mean()
    beta = (x.mul(b, axis=0).rolling(n).mean() - mx.mul(mb, axis=0)).div(vb, axis=0)
    own = ((x ** 2).rolling(n).mean() - mx ** 2) - (beta ** 2).mul(vb, axis=0)
    lc = np.log(close)
    t = np.arange(126) - 62.5
    slope = sum(t[q] * lc.shift(125 - q) for q in range(0, 126, 5)) / (t[::5] ** 2).sum() * 252
    return {"ivol120": np.sqrt(own.clip(lower=0)) * np.sqrt(252),             # its own swings, market moves taken out
            "maxret21": r1.rolling(21).max(),                                  # biggest one-day jump in a month
            "upshare126": (r1 > 0).astype(float).rolling(126).mean() - (r1 < 0).astype(float).rolling(126).mean(),
            "smooth126": slope / (vol60 + 0.05)}                               # 6-month trend divided by its bumpiness


NEED = ["ivol120", "maxret21", "upshare126", "smooth126", "dist_52w_high", "dist_sma200", "slope200", "drawdown20", "dollar_vol"]


# ------------------------------------------------------------------ scoring (one day's cross-section of liquid stocks)
def score(df: pd.DataFrame) -> pd.DataFrame:
    """df: every liquid stock of the day (price >= 5, normal volume, a year of history). Returns the score for each list
    (NaN = not eligible). All ranks compare a stock with all other liquid stocks that day."""
    r = lambda c, up=True: pd.to_numeric(df[c], errors="coerce").rank(pct=True, ascending=up)  # noqa: E731
    up = (df.dist_sma200 > 0) & (df.slope200 > 0)
    size = pd.to_numeric(df.dollar_vol, errors="coerce").rank(ascending=False)
    st = (r("ivol120", False) + r("dist_52w_high") + r("upshare126") + r("dollar_vol") + r("maxret21", False)) / 5
    q = st.where(up & (size <= POOL["steady"])).rank(pct=True)
    ld = (r("smooth126") + r("dist_52w_high") + r("dollar_vol")) / 3
    return pd.DataFrame({"steady": q.where((q >= 0.8) & df.drawdown20.between(-0.08, -0.03)),
                         "leaders": ld.where(up & (size <= POOL["leaders"]))}, index=df.index)


def standing(df: pd.DataFrame) -> dict:
    """Where every eligible stock stands today on both lists, for the "Analyze a stock" page:
    {symbol: [steady score 0-100 (top 20% = 80+), % below its recent high, rank among the leaders]}"""
    up = (df.dist_sma200 > 0) & (df.slope200 > 0)
    size = pd.to_numeric(df.dollar_vol, errors="coerce").rank(ascending=False)
    r = lambda c, x=True: pd.to_numeric(df[c], errors="coerce").rank(pct=True, ascending=x)  # noqa: E731
    q = ((r("ivol120", False) + r("dist_52w_high") + r("upshare126") + r("dollar_vol") + r("maxret21", False)) / 5).where(up & (size <= POOL["steady"])).rank(pct=True)
    ld = score(df)["leaders"].rank(ascending=False)
    out = {}
    for s in df.index[q.notna() | ld.notna()]:
        out[s] = [round(100 * float(q[s])) if pd.notna(q[s]) else None, round(-100 * float(df.at[s, "drawdown20"]), 1), int(ld[s]) if pd.notna(ld[s]) else None]
    return out


def choose(scores: pd.Series, sector: pd.Series, n: int, cap: int) -> list[str]:
    """Best n by score with at most `cap` per sector."""
    out, used = [], {}
    for sym in scores.dropna().sort_values(ascending=False, kind="stable").index:
        s = sector.get(sym)
        s = s if isinstance(s, str) and s else "Unknown"
        if used.get(s, 0) >= cap:
            continue
        used[s] = used.get(s, 0) + 1
        out.append(sym)
        if len(out) >= n:
            break
    return out


def pick_lists(df: pd.DataFrame, sector: pd.Series) -> dict[str, list[str]]:
    """Today's lists. A stock that is on the Steady list is not repeated among the Leaders (it would get two different plans)."""
    s = score(df)
    steady = choose(s["steady"], sector, *SIZE["steady"])
    return {"steady": steady, "leaders": choose(s["leaders"].drop(steady), sector, *SIZE["leaders"])}


# ------------------------------------------------------------------ selling rule
def simulate_plan(o, h, l, c, goal: float, stop: float, days: int) -> tuple[float, int, str]:
    """Buy at o[0]; sell everything at goal / stop / time limit. A day that touches both counts as the stop.
    A gap through the stop sells at the open. Returns (return without costs, days held, status)."""
    n = min(days, len(c))
    if n == 0 or not o[0] > 0:
        return np.nan, 0, "open"
    e = o[0]
    lo, hi, op = np.asarray(l[:n], float), np.asarray(h[:n], float), np.asarray(o[:n], float)
    s, g = e * (1 - stop), e * (1 + goal)
    a = np.flatnonzero(lo <= s)
    b = np.flatnonzero(hi >= g)
    ia, ib = (a[0] if len(a) else n), (b[0] if len(b) else n)
    if ia < n and ia <= ib:
        px = min(s, op[ia]) if ia > 0 and op[ia] == op[ia] else s
        return px / e - 1, int(ia) + 1, "stop"
    if ib < n:
        px = max(g, op[ib]) if ib > 0 and op[ib] == op[ib] else g
        return px / e - 1, int(ib) + 1, "target"
    last = np.asarray(c[:n], float)
    last = last[~np.isnan(last)]
    if not len(last):
        return np.nan, 0, "open"
    return last[-1] / e - 1, n, ("expired" if n >= days else "open")


# ------------------------------------------------------------------ what the weekly test learned
def load() -> dict:
    try:
        return json.loads(FILE.read_text())
    except (OSError, ValueError):
        return {}


def plan(tab: str, learned: dict | None = None) -> dict:
    p = dict(PLANS[tab])
    got = ((learned or {}).get("plans") or {}).get(tab) or {}
    for k, lo, hi in (("goal", 0.03, 0.40), ("stop", 0.10, 0.35), ("days", 60, 260)):
        v = got.get(k)
        if isinstance(v, (int, float)) and lo <= v <= hi:
            p[k] = v
    return p


def success_rate(tab: str, regime: str | None, learned: dict | None = None) -> float:
    """Tested chance that a pick ends as a winner, in this kind of market (few cases -> pulled towards the overall rate)."""
    L = ((learned or {}).get("lists") or {}).get(tab) or {}
    base = L.get("win_rate")
    if base is None:
        return BASE_RATE.get(tab, 0.5)
    m = (L.get("by_mood") or {}).get(regime or "") or {}
    n, w = m.get("n", 0), m.get("win_rate", base)
    p = (w * n + base * 100) / (n + 100)
    live = L.get("live") or {}            # the app's own finished picks (whole age groups only, see learn10.live_results)
    if live.get("n"):
        p = (p * 100 + live["wins"]) / (100 + live["n"])
    return float(p)


def status(name: str, learned: dict | None = None) -> str | None:
    """'proven' / 'lagging' / 'mixed' from the weekly report card (None = not tested)."""
    return (((learned or {}).get("lists") or {}).get(name) or {}).get("status")


# ------------------------------------------------------------------ rows for the site
def reason(tab: str, r: pd.Series, L: dict, p: dict, wins: float) -> str:
    g = lambda k: float(r[k]) if k in r and pd.notna(r[k]) else 0.0  # noqa: E731
    test = (L.get("lists") or {}).get(tab) or {}
    n = test.get("picks")
    proof = (f" In the 10-year test, {round(100 * test['win_rate'])}% of {n:,} picks like this ended as winners"
             f" (average {test['avg_win_pct']:+.0f}% when right, {test['avg_loss_pct']:+.0f}% when wrong).") if n else ""
    if tab == "steady":
        return (f"Calm, large company in a steady uptrend ({100 * g('dist_sma200'):+.0f}% above its 200-day average), now {abs(100 * g('drawdown20')):.0f}% "
                f"below its recent high: a small dip inside the trend. Plan: sell at {100 * p['goal']:+.0f}%, be patient (up to 12 months), "
                f"stop at -{100 * p['stop']:.0f}%.{proof}")
    return (f"One of the smoothest strong uptrends among the most traded stocks: {100 * g('ret126'):+.0f}% in 6 months, "
            f"{abs(100 * g('dist_52w_high')):.0f}% below its 1-year high. Plan: let it run to {100 * p['goal']:+.0f}% (up to 12 months), "
            f"stop at -{100 * p['stop']:.0f}%.{proof}")


def levels(price: float, p: dict) -> dict:
    return {"price": round(price, 4), "entry": round(price, 4), "stop": round(price * (1 - p["stop"]), 4), "target": round(price * (1 + p["goal"]), 4),
            "upside_pct": round(100 * p["goal"], 2), "downside_pct": round(-100 * p["stop"], 2), "risk_reward": round(p["goal"] / p["stop"], 2),
            "hold": "up to 12 months", "hold_days": int(p["days"])}
