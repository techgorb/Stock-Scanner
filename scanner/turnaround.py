"""Turnaround detector: stocks that crashed, stopped falling, and are now climbing back into an uptrend.

The rule (tested on 6 years of daily prices for ~1,300 randomly chosen liquid US stocks, weekly samples):
  * at its 1-year low it was 40%+ below its 1-year high (a real crash that led INTO the low, not a spike that faded)
  * the 1-year low is at least 40 trading days old (it stopped making new lows: a base)
  * it just climbed back above its 200-day average (was below it within the last 20 days)
  * volume is picking up (20-day average >= 1.2x the 100-day average)

First test result (6 years, 1,300 stocks): +3.4% vs the market over 3 months. The full 10-year test on every stock, bought at
the next open, did NOT confirm that: about 41% winners and behind the market in most years (ahead only in the big rebounds of
2020 and 2025). The list is therefore an experiment: see data/learning10.json for the current numbers."""
from __future__ import annotations

import numpy as np
import pandas as pd


def features(close: pd.DataFrame, volume: pd.DataFrame, syms: list[str]) -> pd.DataFrame:
    """Turnaround measurements on the latest day for the given symbols."""
    syms = [s for s in syms if s in close.columns and s in volume.columns]
    if not syms:
        return pd.DataFrame()
    C = close[syms].iloc[-504:].ffill(limit=5)
    V = volume[syms].iloc[-504:]
    hi = C.rolling(252, min_periods=200).max()
    dd = C / hi - 1
    sma200 = C.rolling(200).mean()
    sma50 = C.rolling(50).mean()
    last = C.iloc[-252:]
    days_since_low, dd_low = {}, {}
    for s in syms:
        ser = last[s]
        if ser.notna().sum() <= 200:
            days_since_low[s] = dd_low[s] = np.nan
            continue
        low_date = ser.idxmin()
        days_since_low[s] = len(last.loc[low_date:]) - 1                  # trading days since the 1-year low
        dd_low[s] = float(dd.at[low_date, s])                            # how far below its 1-year high it was at the low
    days_since_low, dd_low = pd.Series(days_since_low, dtype=float), pd.Series(dd_low, dtype=float)
    out = pd.DataFrame({
        "ta_worst_dd": dd_low,
        "ta_days_since_low": days_since_low,
        "ta_above200": (C.iloc[-1] > sma200.iloc[-1]),
        "ta_below_recent": (C.iloc[-20:] <= sma200.iloc[-20:]).any(),
        "ta_vol_ratio": V.iloc[-20:].mean() / V.iloc[-100:].mean(),
        "ta_slope50": sma50.iloc[-1] / sma50.iloc[-11] - 1,
        "ta_up_from_low": C.iloc[-1] / last.min() - 1,
        "ta_base_low": C.iloc[-60:].min(),
        "ta_high_1y": hi.iloc[-1],
    })
    return out


def signal(f: pd.DataFrame) -> pd.Series:
    if f.empty:
        return pd.Series(dtype=bool)
    return ((f.ta_worst_dd <= -0.40) & f.ta_above200.astype(bool) & f.ta_below_recent.astype(bool)
            & (f.ta_days_since_low >= 40) & (f.ta_vol_ratio >= 1.2)).fillna(False)


def health(r: pd.Series) -> tuple[bool, list[str], list[str]]:
    """Financial checks the price test could not do. Returns (ok, good signs, warnings)."""
    good, warn = [], []
    z = r.get("altman_z")
    if pd.notna(z):
        if z < 1.1:
            return False, good, ["high bankruptcy risk (Altman Z below 1.1)"]
        if z < 1.8:
            warn.append(f"weak balance sheet (Altman Z {z:.1f})")
        else:
            good.append(f"balance sheet OK (Altman Z {z:.1f})")
    dil = r.get("dilution_1y")
    if pd.notna(dil) and dil >= 0.25:
        return False, good, [f"heavy share dilution ({dil * 100:.0f}% more shares in a year)"]
    if pd.notna(r.get("insider_buys")) and (r.get("insider_buys") or 0) > 0:
        good.append(f"{int(r['insider_buys'])} insider purchase(s) recently")
    if pd.notna(r.get("last_surprise")):
        (good if r["last_surprise"] > 0 else warn).append(f"last earnings {'beat' if r['last_surprise'] > 0 else 'missed'} estimates")
    if pd.notna(r.get("eps_rev_30d")) and r.get("eps_rev_30d"):
        (good if r["eps_rev_30d"] > 0 else warn).append(f"analysts {'raising' if r['eps_rev_30d'] > 0 else 'cutting'} estimates")
    if pd.notna(r.get("rev_growth")):
        (good if r["rev_growth"] > 0 else warn).append(f"revenue {'growing' if r['rev_growth'] > 0 else 'shrinking'} ({r['rev_growth'] * 100:+.0f}%)")
    return True, good, warn


def levels(r: pd.Series) -> dict | None:
    px = float(r.close)
    base = float(r.ta_base_low) if pd.notna(r.ta_base_low) else px * 0.8
    stop = min(px * 0.88, max(px * 0.80, base * 0.97))          # below the base, 12-20% away
    target = px * 1.30
    hi = r.get("ta_high_1y")
    if pd.notna(hi) and hi > px * 1.15:
        target = min(max(target, px + 0.5 * (hi - px)), px * 1.6)     # halfway back to the old high, capped
    risk = px - stop
    if risk <= 0:
        return None
    return {"price": round(px, 4), "entry": round(px, 4), "stop": round(stop, 4), "target": round(target, 4),
            "upside_pct": round((target / px - 1) * 100, 2), "downside_pct": round((stop / px - 1) * 100, 2),
            "risk_reward": round((target - px) / risk, 2), "hold": "2-6 months", "hold_days": 90}


def score(r: pd.Series, n_good: int, n_warn: int) -> float:
    s = 0.4
    s += 0.15 * min(1.0, (-(r.ta_worst_dd or 0) - 0.4) / 0.3)      # deeper crash: stronger in the test
    s += 0.15 * min(1.0, ((r.ta_vol_ratio or 1) - 1.2) / 0.6)        # stronger volume: stronger in the test
    s += 0.10 * min(1.0, ((r.ta_days_since_low or 40) - 40) / 80)    # older base: stronger in the test
    s += 0.05 * n_good - 0.05 * n_warn
    return float(np.clip(s, 0, 1))


def reason(r: pd.Series, good: list[str]) -> str:
    t = (f"Crashed {abs(r.ta_worst_dd) * 100:.0f}% from its 1-year high, stopped making new lows {int(r.ta_days_since_low)} trading days ago, "
         f"and just climbed back above its 200-day average with volume {r.ta_vol_ratio:.1f}x normal "
         f"(now {r.ta_up_from_low * 100:+.0f}% from the low).")
    if good:
        t += " Business signs: " + ", ".join(good) + "."
    from . import proven
    c = (proven.load().get("lists") or {}).get("turnaround") or {}
    if c.get("win_rate") is not None:
        t += (f" In the 10-year test only {round(100 * c['win_rate'])}% of such stocks ended as winners ({c['vs_market_pct']:+.1f}% vs the market per pick): "
              "a few big comebacks, many losses. Speculative; keep the position small.")
    return t
