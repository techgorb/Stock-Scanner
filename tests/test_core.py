"""Offline tests (no network) for the core math."""
import numpy as np
import pandas as pd

from scanner.fundamentals import quality_scores
from scanner.indicators import compute_frames, snapshot
from scanner.levels import compute_levels, simulate
from scanner.strategies import STRATEGIES, factor_scores, strategy_signals


def synthetic_panel(n=400, k=5, seed=1):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2024-01-01", periods=n)
    rets = rng.normal(0.0005, 0.015, size=(n, k))
    close = pd.DataFrame(100 * np.exp(np.cumsum(rets, axis=0)), index=idx, columns=[f"S{i}" for i in range(k)])
    high, low = close * 1.01, close * 0.99
    return {"Open": close.shift(1).fillna(close), "High": high, "Low": low, "Close": close,
            "Volume": pd.DataFrame(1e6, index=idx, columns=close.columns)}


def test_indicators_and_strategies():
    p = synthetic_panel()
    fr = compute_frames(p, p["Close"]["S0"])
    snap = snapshot(fr)
    assert {"rsi14", "atr", "adx", "mom_12_1", "drop_atr"} <= set(snap.columns)
    assert snap.rsi14.between(0, 100).all()
    sig = strategy_signals(snap)
    assert set(sig.columns) == set(STRATEGIES)
    assert ((sig >= 0) & (sig <= 1)).all().all()
    fs = factor_scores(snap)
    assert ((fs >= 0) & (fs <= 1)).all().all()


def test_levels():
    lv = compute_levels(100, 2, "short", support=97, resist=120, vol=0.3)
    assert lv["stop"] < 100 < lv["target"]
    assert lv["risk_reward"] >= 1.2
    lv2 = compute_levels(100, 2, "long", analyst_target=150, vol=0.3)
    assert lv2["target"] > lv["target"]


def test_simulate():
    hi = np.array([101, 102, 111])
    lo = np.array([99, 98, 100])
    cl = np.array([100, 101, 110])
    assert simulate(hi, lo, cl, 100, 95, 110, 10)[0] == "target"
    assert simulate(hi, lo, cl, 100, 98.5, 110, 10)[0] == "stop"
    assert simulate(hi, lo, cl, 100, 90, 130, 3)[0] == "expired"


def test_quality_scores():
    cur = dict(revenue=120, cogs=60, net_income=12, cfo=15, total_assets=100, current_assets=50, current_liabilities=25,
               total_liabilities=40, lt_debt=10, retained_earnings=30, ebit=16, shares=10, equity=60, receivables=10,
               ppe=30, depreciation=5, sga=20, capex=4)
    prev = dict(revenue=100, cogs=55, net_income=8, cfo=10, total_assets=95, current_assets=45, current_liabilities=25,
                total_liabilities=42, lt_debt=12, retained_earnings=20, ebit=12, shares=10, equity=53, receivables=9,
                ppe=28, depreciation=5, sga=18, capex=4)
    q = quality_scores([cur, prev], market_cap=200)
    assert q["piotroski"] >= 7
    assert q["altman_z"] > 3
    assert "beneish_m" in q
    assert abs(q["rev_growth"] - 0.2) < 1e-9
