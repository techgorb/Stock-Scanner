"""Walk-forward historical backtest used to bootstrap strategy weights and the success model.

Only information available on each snapshot date is used: indicators are computed from past prices,
picks are made, and outcomes are simulated on later bars. Fundamental/event inputs are not available
historically, so those strategies are tested on their technical component only (noted in the output)."""
from __future__ import annotations

import json
import logging
from datetime import date

import numpy as np
import pandas as pd

from .config import DATA_DIR
from .indicators import compute_frames, snapshot
from .learning import BT_SAMPLES, load_model, train_model, update_weights
from .levels import compute_levels, simulate_fill
from .prices import _download, to_panel
from .strategies import STRATEGIES, factor_scores, strategy_signals

log = logging.getLogger(__name__)
BT_SUMMARY = DATA_DIR / "backtest_summary.json"
BT_VERSION = 4          # bump when the rules change so stored results are rebuilt (4: bought at the next open, sold at target / stop / time limit)
MIN_UPSIDE = {"short": 4.0, "medium": 8.0, "long": 12.0}
HZ_OF = {s: v["horizons"][0] for s, v in STRATEGIES.items()}


def _regime_series(spy: pd.Series, vix: pd.Series) -> pd.Series:
    sma50, sma200 = spy.rolling(50).mean(), spy.rolling(200).mean()
    slope = sma200 / sma200.shift(20) - 1
    trend = np.where((spy > sma200) & (sma50 > sma200) & (slope > 0), "bull",
                     np.where((spy < sma200) & (sma50 < sma200), "bear", "sideways"))
    v = vix.reindex(spy.index).ffill()
    vol = np.where(v >= 22, "high", "low")
    return pd.Series([f"{t}_{x}" for t, x in zip(trend, vol)], index=spy.index)


def run_backtest(symbols: list[str], years: int = 6, step: int = 5, per_strategy: int = 8) -> dict:
    log.info("Backtest: downloading %dy history for %d symbols", years, len(symbols))
    syms = sorted(set(symbols) | {"SPY", "XIU.TO"})
    long = _download(syms, period=f"{years}y", chunk=100)
    if long.empty:
        return {}
    vix = _download(["^VIX"], period=f"{years}y")
    vix = vix.set_index("date")["Close"] if not vix.empty else pd.Series(dtype=float)
    panel = to_panel(long)
    close = panel["Close"]
    frames = compute_frames(panel, close["SPY"] if "SPY" in close else None)
    regimes = _regime_series(close["SPY"].dropna(), vix)
    O, H, L, C = panel["Open"].values, panel["High"].values, panel["Low"].values, close.values
    cols = {c: i for i, c in enumerate(close.columns)}
    dates = close.index
    samples = []
    for ti in range(260, len(dates) - 5, step):
        d = dates[ti]
        snap = snapshot(frames, ti)
        # same filters as the live scan: liquid, not cash-like, real upside
        snap = snap[(snap.dollar_vol > 3e6) & (snap.close > 3) & (snap.n_days > 252) & (snap.vol60 >= 0.10)]
        if len(snap) < 30:
            continue
        sig = strategy_signals(snap)
        fs = factor_scores(snap)
        reg = regimes.get(d, "sideways_low")
        for strat in STRATEGIES:
            hz = HZ_OF[strat]
            top = sig[strat][sig[strat] > 0.25].nlargest(per_strategy)
            for sym, sv in top.items():
                r = snap.loc[sym]
                lv = compute_levels(r.close, r.atr, hz, r.support20, r.resist60, None, r.vol60)
                if not lv or lv["upside_pct"] < MIN_UPSIDE[hz]:
                    continue
                j = cols[sym]
                # same buying and selling rule as the live picks
                st, ret, days = simulate_fill(O[ti + 1:, j], H[ti + 1:, j], L[ti + 1:, j], C[ti + 1:, j], lv["stop"], lv["target"], lv["hold_days"])
                if st in ("open", "skipped"):
                    continue
                succ = 1.0 if st == "target" else (0.0 if st == "stop" else float(np.clip(0.5 + ret / (2 * (lv["entry"] - lv["stop"]) / lv["entry"]), 0, 1)))
                row = {"date": d, "symbol": sym, "strategy": strat, "horizon": hz, "tab": hz, "regime": reg, "status": st,
                       "ret": ret, "days": days, "success": succ, "signal": float(sv),
                       "risk_reward": lv["risk_reward"], "upside": lv["upside_pct"] / 100, "source": "bt"}
                for k in ("dist_sma20", "dist_sma50", "dist_sma200", "slope50", "slope200", "rsi14", "rsi2", "macd_hist", "ret5",
                          "ret21", "ret63", "ret126", "mom_12_1", "atr_pct", "adx", "di_diff", "vol_surge", "obv_slope", "ad_slope",
                          "dist_52w_high", "dist_52w_low", "vol20", "vol60", "drawdown20", "drop_atr", "rs21", "rs63"):
                    row[k] = float(r.get(k, np.nan))
                for g in fs.columns:
                    row[g] = float(fs.at[sym, g])
                samples.append(row)
    bt = pd.DataFrame(samples)
    if bt.empty:
        return {}
    bt.to_parquet(BT_SAMPLES, index=False)
    summ = {"run_date": date.today().isoformat(), "version": BT_VERSION, "years": years, "n_symbols": int(close.shape[1]), "n_trades": int(len(bt)),
            "note": "Technical-only walk-forward test; fundamental/news inputs are not available historically.",
            "by_strategy": {}, "by_regime": {}}
    for s, g in bt.groupby("strategy"):
        summ["by_strategy"][s] = {"n": int(len(g)), "target_rate": round(float((g.status == "target").mean()), 3),
                                  "stop_rate": round(float((g.status == "stop").mean()), 3),
                                  "avg_return_pct": round(float(g.ret.mean() * 100), 2),
                                  "win_rate": round(float((g.ret > 0).mean()), 3)}
    for (s, r), g in bt.groupby(["strategy", "regime"]):
        summ["by_regime"].setdefault(r, {})[s] = {"n": int(len(g)), "target_rate": round(float((g.status == "target").mean()), 3),
                                                  "avg_return_pct": round(float(g.ret.mean() * 100), 2)}
    BT_SUMMARY.write_text(json.dumps(summ, indent=1))
    log.info("Backtest done: %d simulated trades", len(bt))
    return summ


def bootstrap(liquid_symbols: list[str], force: bool = False, max_symbols: int = 700) -> dict:
    """Run the backtest when missing or older than ~30 days, then seed weights and the ML model."""
    if BT_SUMMARY.exists() and BT_SAMPLES.exists() and not force:
        try:
            s = json.loads(BT_SUMMARY.read_text())
            if s.get("version") == BT_VERSION and (date.today() - date.fromisoformat(s["run_date"])).days < 30:
                return s
        except Exception:
            pass
    summ = run_backtest(liquid_symbols[:max_symbols])
    if summ:
        bt = pd.read_parquet(BT_SAMPLES)
        update_weights(pd.DataFrame(), bt)
        train_model(bt, None)
    elif BT_SAMPLES.exists() and not load_model():
        train_model(pd.read_parquet(BT_SAMPLES), None)
    return summ
