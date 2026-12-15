"""Vectorised technical indicators on wide panels (index=date, columns=symbol).

compute_frames() returns a dict of wide indicator frames so that the live scan uses the last row
and the backtest can take snapshots at any historical date with identical logic.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def _ema(df: pd.DataFrame, n: int) -> pd.DataFrame:
    return df.ewm(span=n, adjust=False, min_periods=n).mean()


def _wilder(df: pd.DataFrame, n: int) -> pd.DataFrame:
    return df.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def rsi(close: pd.DataFrame, n: int = 14) -> pd.DataFrame:
    d = close.diff()
    up, dn = d.clip(lower=0), (-d).clip(lower=0)
    rs = _wilder(up, n) / _wilder(dn, n).replace(0, np.nan)
    return 100 - 100 / (1 + rs)


def compute_frames(p: dict[str, pd.DataFrame], bench: pd.Series | None = None) -> dict[str, pd.DataFrame]:
    c, h, l, o, v = p["Close"], p["High"], p["Low"], p["Open"], p["Volume"]
    c = c.ffill(limit=3)
    f: dict[str, pd.DataFrame] = {}
    f["close"] = c
    f["n_days"] = c.notna().cumsum()
    for n in (5, 10, 20, 50, 200):
        f[f"sma{n}"] = c.rolling(n, min_periods=n).mean()
    f["dist_sma20"] = c / f["sma20"] - 1
    f["dist_sma50"] = c / f["sma50"] - 1
    f["dist_sma200"] = c / f["sma200"] - 1
    f["slope50"] = f["sma50"] / f["sma50"].shift(10) - 1
    f["slope200"] = f["sma200"] / f["sma200"].shift(20) - 1
    f["rsi14"] = rsi(c, 14)
    f["rsi2"] = rsi(c, 2)
    macd = _ema(c, 12) - _ema(c, 26)
    sig = _ema(macd, 9)
    f["macd_hist"] = (macd - sig) / c
    f["macd_cross_up"] = ((macd > sig) & (macd.shift(1) <= sig.shift(1))).astype(float)
    for n in (1, 5, 10, 21, 63, 126, 252):
        f[f"ret{n}"] = c / c.shift(n) - 1
    f["mom_12_1"] = c.shift(21) / c.shift(252) - 1
    # ATR / ADX
    prev_c = c.shift(1)
    tr = pd.concat([(h - l), (h - prev_c).abs(), (l - prev_c).abs()]).groupby(level=0).max()
    tr = tr.reindex(c.index)
    atr = _wilder(tr, 14)
    f["atr"] = atr
    f["atr_pct"] = atr / c
    up_move, dn_move = h.diff(), -l.diff()
    plus_dm = up_move.where((up_move > dn_move) & (up_move > 0), 0.0)
    minus_dm = dn_move.where((dn_move > up_move) & (dn_move > 0), 0.0)
    plus_di = 100 * _wilder(plus_dm, 14) / atr
    minus_di = 100 * _wilder(minus_dm, 14) / atr
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    f["adx"] = _wilder(dx, 14)
    f["di_diff"] = plus_di - minus_di
    # volume
    vol50 = v.rolling(50, min_periods=20).mean()
    f["vol_surge"] = v / vol50
    f["vol_surge5"] = v.rolling(5).max() / vol50
    f["dollar_vol"] = (c * v).rolling(20, min_periods=10).mean()
    f["zero_vol_days"] = (v.fillna(0) <= 0).astype(float).rolling(20).sum()
    direction = np.sign(c.diff()).fillna(0)
    obv = (direction * v.fillna(0)).cumsum()
    f["obv_slope"] = (obv - obv.shift(20)) / (v.rolling(20).mean() * 20)
    clv = ((c - l) - (h - c)) / (h - l).replace(0, np.nan)
    ad = (clv.fillna(0) * v.fillna(0)).cumsum()
    f["ad_slope"] = (ad - ad.shift(20)) / (v.rolling(20).mean() * 20)
    # ranges / breakouts
    hi52, lo52 = h.rolling(252, min_periods=120).max(), l.rolling(252, min_periods=120).min()
    f["dist_52w_high"] = c / hi52 - 1
    f["dist_52w_low"] = c / lo52 - 1
    prior_hi20 = h.shift(1).rolling(20).max()
    prior_hi55 = h.shift(1).rolling(55).max()
    f["breakout20"] = ((c > prior_hi20) & (f["vol_surge"] > 1.3)).astype(float)
    f["breakout55"] = ((c > prior_hi55) & (f["vol_surge"] > 1.3)).astype(float)
    f["support20"] = l.rolling(20).min()
    f["support60"] = l.rolling(60).min()
    f["resist60"] = h.rolling(60).max()
    f["dist_support"] = c / f["support60"] - 1
    # volatility
    lr = np.log(c / c.shift(1))
    f["vol20"] = lr.rolling(20).std() * np.sqrt(252)
    f["vol60"] = lr.rolling(60).std() * np.sqrt(252)
    f["spread_proxy"] = ((h - l) / c).rolling(20).median()
    # dip & reversal building blocks
    hi20 = c.rolling(20).max()
    f["drawdown20"] = c / hi20 - 1
    f["drop_atr"] = (hi20 - c) / atr
    f["pre_drop_level"] = hi20
    f["was_above200"] = (c.shift(15) > f["sma200"].shift(15)).astype(float)
    f["low10"] = l.rolling(10).min()
    f["higher_low"] = ((l > l.rolling(5).min().shift(1)) & (l.shift(1) <= l.rolling(10).min().shift(1) * 1.01)).astype(float)
    f["close_gt_prev_high"] = (c > h.shift(1)).astype(float)
    f["reclaim_sma5"] = ((c > f["sma5"]) & (c.shift(1) <= f["sma5"].shift(1))).astype(float)
    f["above_sma10"] = (c > f["sma10"]).astype(float)
    body = (c - o)
    rng = (h - l).replace(0, np.nan)
    lower_wick = (np.minimum(c, o) - l)
    hammer = (lower_wick / rng > 0.55) & (c > o - 0.1 * rng)
    engulf = (c > o) & (c.shift(1) < o.shift(1)) & (c > o.shift(1)) & (o < c.shift(1))
    f["reversal_candle"] = ((hammer | engulf) & (f["vol_surge"] > 1.2)).astype(float)
    r = f["rsi14"]
    f["bull_divergence"] = ((c < c.shift(10).rolling(10).min()) & (r > r.shift(10).rolling(10).min())).astype(float)
    f["capitulation"] = (f["vol_surge5"] > 2.5).astype(float)
    # relative strength vs benchmark
    if bench is not None and len(bench):
        b = bench.reindex(c.index).ffill()
        for n in (21, 63, 126):
            f[f"rs{n}"] = f[f"ret{n}"].sub(b / b.shift(n) - 1, axis=0)
    day_gap = (o / c.shift(1) - 1).where(f["vol_surge"] > 2.5, 0.0)
    f["gap10"] = day_gap.rolling(10, min_periods=1).max()
    f["gap_held"] = (f["ret10"] > 0.5 * f["gap10"]).astype(float)
    f["rsi_min5"] = f["rsi14"].rolling(5).min()
    f["accum_footprint"] = ((f["ret21"].abs() < 0.03) & (f["obv_slope"] > 0.15)).astype(float)
    # forward-looking labels are NOT computed here (backtest computes them separately)
    return f


def snapshot(frames: dict[str, pd.DataFrame], at: int | pd.Timestamp = -1) -> pd.DataFrame:
    """One row per symbol with all indicator values at a given date (default: last)."""
    cols = {}
    for k, df in frames.items():
        if isinstance(at, int):
            row = df.iloc[at]
        else:
            row = df.loc[:at].iloc[-1]
        cols[k] = row
    return pd.DataFrame(cols)
