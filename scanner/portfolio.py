"""Layer 4: portfolio sanity — sector caps, correlation filter, liquidity check, position sizing."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .config import MAX_PAIR_CORR, MAX_PER_SECTOR


def select(ranked: pd.DataFrame, close: pd.DataFrame, n: int, max_per_sector: int = MAX_PER_SECTOR,
           max_corr: float = MAX_PAIR_CORR, sector_col: str = "sector", overlap=None,
           max_per_strategy: int | None = None) -> pd.DataFrame:
    """Greedy pick in score order honouring sector caps and pairwise correlation."""
    rets = close.pct_change(fill_method=None).iloc[-60:]
    chosen: list[str] = []
    per_sector: dict[str, int] = {}
    per_strat: dict[str, int] = {}
    for sym, row in ranked.iterrows():
        if len(chosen) >= n:
            break
        sec = row.get(sector_col) or "Unknown"
        if sec != "ETF" and per_sector.get(sec, 0) >= max_per_sector:
            continue
        if chosen and sym in rets:
            c = rets[chosen].corrwith(rets[sym]).abs()
            if (c > max_corr).any():
                continue
        if overlap and any(overlap(sym, o) > 0.3 for o in chosen):    # ETFs owning largely the same stocks
            continue
        st = row.get("strategy")
        if max_per_strategy and st and per_strat.get(st, 0) >= max_per_strategy:   # keep the list diversified
            continue
        chosen.append(sym)
        if st:
            per_strat[st] = per_strat.get(st, 0) + 1
        per_sector[sec] = per_sector.get(sec, 0) + 1
    return ranked.loc[chosen]


def position_size(entry: float, stop: float, risk_score: float, speculative: bool = False,
                  risk_per_trade: float = 0.01) -> float:
    """% of account so that hitting the stop loses ~1% of the account (balanced risk)."""
    if not entry or not stop or entry <= stop:
        return 0.0
    dist = (entry - stop) / entry
    size = risk_per_trade / dist
    if risk_score >= 60:
        size *= 0.5
    elif risk_score >= 45:
        size *= 0.75
    cap = 0.04 if speculative else 0.10
    return round(float(np.clip(size, 0.005, cap)) * 100, 1)


def liquidity_ok(row: pd.Series, speculative: bool = False) -> bool:
    spread = row.get("spread_est")
    if pd.notna(spread) and spread > (0.03 if speculative else 0.01):
        return False
    return (row.get("zero_vol_days") or 0) <= 1
