"""Entry / target / stop rules shared by the live scan and the backtest."""
from __future__ import annotations

import numpy as np

STOP_ATR = {"short": 2.0, "medium": 2.75, "long": 3.5}
REWARD_R = {"short": 2.0, "medium": 2.5, "long": 3.0}
HOLD_TEXT = {"short": "1-4 weeks", "medium": "1-6 months", "long": "6-12+ months"}
HOLD_DAYS = {"short": 20, "medium": 90, "long": 250}


def compute_levels(close: float, atr: float, horizon: str, support: float | None = None,
                   resist: float | None = None, analyst_target: float | None = None, vol: float | None = None,
                   stop_tighten: float = 1.0, reward_r: float | None = None) -> dict:
    """Return entry, stop, target, upside, risk/reward.

    stop = k*ATR below entry (k by horizon), moved up to just under nearby support for short trades;
    target = entry + R*risk, sanity-capped by a volatility-based expected move and blended with analyst
    targets for medium/long horizons."""
    if not close or not atr or np.isnan(close) or np.isnan(atr) or atr <= 0:
        return {}
    entry = float(close)
    k = STOP_ATR[horizon] * stop_tighten
    stop = entry - k * atr
    if horizon == "short" and support and not np.isnan(support) and entry - 3 * atr < support * 0.99 < entry - 0.8 * atr:
        stop = max(stop, support * 0.99)
    stop = max(stop, entry * (0.5 if horizon == "long" else 0.7))
    risk = entry - stop
    target = entry + (reward_r or REWARD_R[horizon]) * risk     # reward_r is learned from past outcomes
    if vol and not np.isnan(vol) and vol > 0:
        cap = entry * (1 + 1.6 * vol * np.sqrt(HOLD_DAYS[horizon] / 252))
        target = min(target, cap)
    if horizon != "short" and analyst_target and not np.isnan(analyst_target) and analyst_target > entry:
        target = 0.6 * target + 0.4 * min(analyst_target, entry * 2)
    if horizon == "short" and resist and not np.isnan(resist) and entry + 1.2 * risk < resist < target:
        target = max(resist, entry + 1.5 * risk)
    target = max(target, entry + 1.2 * risk)
    return {"entry": round(entry, 4), "stop": round(stop, 4), "target": round(target, 4),
            "upside_pct": round((target / entry - 1) * 100, 2), "downside_pct": round((stop / entry - 1) * 100, 2),
            "risk_reward": round((target - entry) / risk, 2) if risk > 0 else None,
            "hold": HOLD_TEXT[horizon], "hold_days": HOLD_DAYS[horizon]}


def simulate_trail(high, low, close, entry: float, stop: float, target: float, max_days: int, opens=None) -> dict:
    """The selling rule the app uses for its picks (tested 2021-2025: closer to the market than selling everything
    at the target, ahead in all 5 years): stop to break-even once the price is 1R up, then trails 1.5R below the
    highest price once 2R up; half is sold at the target and the rest runs until the trailing stop or the time limit.
    Same-bar stop + target counts as stop (conservative). Returns status (target / stop / expired / open), return
    (both halves together), days, half_taken, current stop and the highest price."""
    R = entry - stop
    n = min(max_days, len(close))
    cur, hi, half, banked = stop, entry, False, 0.0
    res = lambda st, last, d: {"status": st, "ret": (banked + 0.5 * (last / entry - 1)) if half else last / entry - 1,
                                "days": d, "half_taken": half, "stop_now": cur, "high": hi}
    for i in range(n):
        lo, h = low[i], high[i]
        if np.isnan(lo) or np.isnan(h):
            continue
        if lo <= cur:
            o = opens[i] if opens is not None else np.nan
            px = min(cur, o) if not np.isnan(o) else cur
            return res("target" if half else "stop", px, i + 1)
        if not half and h >= target:
            half, banked = True, 0.5 * (target / entry - 1)
            cur = max(cur, entry)
        hi = max(hi, h)
        if R > 0:
            if hi >= entry + R:
                cur = max(cur, entry)
            if hi >= entry + 2 * R:
                cur = max(cur, hi - 1.5 * R)
    if n == 0:
        return res("open", entry, 0)
    j = n - 1
    while j > 0 and np.isnan(close[j]):
        j -= 1
    st = ("target" if half else "expired") if n >= max_days else "open"
    return res(st, float(close[j]), n)


def simulate(high, low, close, entry: float, stop: float, target: float, max_days: int) -> tuple[str, float, int]:
    """Walk forward bar by bar. Same-bar stop+target counts as stop (conservative)."""
    n = min(max_days, len(close))
    for i in range(n):
        lo, hi = low[i], high[i]
        if np.isnan(lo) or np.isnan(hi):
            continue
        if lo <= stop:
            return "stop", stop / entry - 1, i + 1
        if hi >= target:
            return "target", target / entry - 1, i + 1
    if n == 0:
        return "open", 0.0, 0
    last = close[n - 1]
    j = n - 1
    while np.isnan(last) and j > 0:
        j -= 1
        last = close[j]
    return ("expired" if n >= max_days else "open"), float(last / entry - 1), n


def simulate_fill(opens, high, low, close, stop: float, target: float, max_days: int) -> tuple[str, float, int]:
    """simulate() as a person would trade it: bought at the first opening price ("skipped" when that is already beyond the
    stop or the target), and a gap through the stop sells at that day's open."""
    fill = float(opens[0]) if len(opens) else np.nan
    if not stop < fill < target:
        return "skipped", np.nan, 0
    st, ret, n = simulate(high, low, close, fill, stop, target, max_days)
    if st == "stop" and n > 1 and opens[n - 1] < stop:
        ret = float(opens[n - 1]) / fill - 1
    return st, ret, n
