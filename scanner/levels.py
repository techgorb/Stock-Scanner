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
