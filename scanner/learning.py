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
from .levels import simulate_trail
from .strategies import FACTOR_GROUPS, STRATEGIES

log = logging.getLogger(__name__)
PICKS_FILE = DATA_DIR / "picks_history.csv"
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
             "stop_now", "half_taken"]
TEXT_COLS = ["id", "date", "tab", "horizon", "symbol", "name", "strategy", "regime", "features", "status", "exit_date",
             "bench", "cause_label", "last_checked", "high_date", "low_date", "half_taken"]
HALF_LIFE_DAYS = 180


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
    # Learn how far targets should be, per list: if picks keep running out of time without reaching
    # the target, bring targets closer; if they reach them easily, aim a little further. Bounded.
    from .levels import REWARD_R
    rr = w.setdefault("reward_r", {})
    if samples is not None and len(samples) and "tab" in samples:
        for tab, g in samples.groupby("tab"):
            if len(g) < 15:
                continue
            hz = {"etf": "medium", "income": "medium", "speculative": "short", "dip": "short", "turnaround": "medium"}.get(tab, tab)
            base = rr.get(tab, REWARD_R.get(hz, 2.0))
            hit = float((g["status"] == "target").mean())
            flat = float(((g["status"] == "expired") & (g["return_pct"].abs() < 2)).mean())
            if hit < 0.25 or flat > 0.4:
                base *= 0.93
            elif hit > 0.5:
                base *= 1.05
            rr[tab] = round(float(np.clip(base, 1.5, 3.5)), 2)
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
    """Append today's picks (one row per symbol+tab per day; re-runs on the same day overwrite)."""
    hist = load_picks()
    if not new:
        return hist
    nd = pd.DataFrame(new)
    for c in PICK_COLS:
        if c not in nd:
            nd[c] = np.nan
    nd = nd[PICK_COLS]
    nd["status"] = "open"
    today = nd["date"].iloc[0]
    # if the same symbol is already open in the same tab from an earlier day, keep the earlier record
    still_open = hist[(hist.status == "open") & (hist.date != today)][["symbol", "tab"]]
    key = set(zip(still_open.symbol, still_open.tab))
    nd = nd[[(s, t) not in key for s, t in zip(nd.symbol, nd.tab)]]
    hist = hist[~((hist.date == today) & (hist.status == "open"))]
    out = pd.concat([hist, nd], ignore_index=True)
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
        start = pd.Timestamp(r.date)
        end = pd.Timestamp(r.exit_date) if r.status != "open" and isinstance(r.exit_date, str) and r.exit_date else H.index[-1]
        win = (H.index > start) & (H.index <= end)
        hi, lo = H.loc[win, sym].dropna(), L.loc[win, sym].dropna()
        if hi.empty or lo.empty:
            continue
        hist.loc[i, ["high_since", "high_date", "low_since", "low_date"]] = [
            round(float(hi.max()), 4), str(hi.idxmax().date()), round(float(lo.min()), 4), str(lo.idxmin().date())]
        n += 1
    return n


def _ex_dividend_day(sym: str, day) -> bool:
    """True if Yahoo lists `day` as the stock's ex-dividend date (it often knows the date a day or two before it
    has the amount and adjusts the price history)."""
    try:
        import yfinance as yf
        cal = yf.Ticker(sym).calendar or {}
        ex = cal.get("Ex-Dividend Date")
        return ex is not None and pd.Timestamp(ex).date() == pd.Timestamp(day).date()
    except Exception:  # never let this stop the evaluation
        return False


def evaluate_open(panel: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Close out open picks that hit target / stop / expiry. Uses bars AFTER the pick date."""
    hist = load_picks()
    if hist.empty:
        return hist
    H, L, C = panel["High"], panel["Low"], panel["Close"]
    if "Adj Close" in panel:
        # put every bar on today's total-return scale (dividends / special distributions reinvested);
        # each pick's levels are then scaled by the same factor as of its pick date
        F = (panel["Adj Close"] / C).where(lambda f: (f > 0.2) & (f <= 1.0001)).ffill().fillna(1.0)
        H, L, C = H * F, L * F, C * F
        O = panel["Open"] * F if "Open" in panel else None
    else:
        F = None
        O = panel.get("Open")
    changed = 0
    for i, r in hist[hist.status == "open"].iterrows():
        sym = r.symbol
        if sym not in C:
            continue
        after = C.index > pd.Timestamp(r.date)
        if not after.any():
            continue
        f0 = 1.0
        if F is not None and sym in F:
            before = F[sym].loc[:pd.Timestamp(r.date)].dropna()
            f0 = float(before.iloc[-1]) if len(before) else 1.0
        sim = simulate_trail(H.loc[after, sym].values, L.loc[after, sym].values, C.loc[after, sym].values,
                             float(r.entry) * f0, float(r.stop) * f0, float(r.target) * f0, int(r.hold_days),
                             opens=O.loc[after, sym].values if O is not None and sym in O else None)
        st, ret, days = sim["status"], sim["ret"], sim["days"]
        hist.loc[i, ["stop_now", "half_taken"]] = [round(sim["stop_now"] / f0, 4), "yes" if sim["half_taken"] else ""]
        bench = "XIU.TO" if str(sym).endswith((".TO", ".V")) else "SPY"
        if st in ("stop", "target") and days < int(r.hold_days):
            # a payout (e.g. a REIT's special distribution) drops the price without a loss: if the stop came on a
            # 12%+ drop on the ex-dividend day, wait until Yahoo has adjusted the history
            k = np.where(after)[0][days - 1]
            prev = C[sym].iloc[:k].dropna()
            if len(prev) and C[sym].iloc[k] < prev.iloc[-1] * 0.88 and _ex_dividend_day(sym, C.index[k]):
                log.info("%s: big drop on its ex-dividend day %s; not closing the pick until prices are adjusted", sym, C.index[k].date())
                continue

        def bench_ret(idx):
            if bench not in C:
                return np.nan
            b0 = C[bench].loc[:pd.Timestamp(r.date)].dropna()
            b1 = C[bench].iloc[: idx + 1].dropna()
            return b1.iloc[-1] / b0.iloc[-1] - 1 if len(b0) and len(b1) else np.nan

        if st == "open":
            # still open: mark to market so the dashboard shows how it is doing today
            last = C[sym].dropna()
            if len(last):
                px = float(last.iloc[-1])
                ret_now = sim["ret"]          # both halves: the half sold at the target counts at the target price
                bret = bench_ret(len(C) - 1)
                span = float(r.target) - float(r.stop)
                hist.loc[i, ["last_price", "last_checked", "return_pct", "bench", "bench_return_pct", "excess_pct",
                             "days_held", "progress_pct"]] = [
                    round(px, 4), str(last.index[-1].date()), round(ret_now * 100, 2), bench,
                    round(bret * 100, 2) if pd.notna(bret) else np.nan,
                    round((ret_now - bret) * 100, 2) if pd.notna(bret) else np.nan, int(after.sum()),
                    round(100 * (px - float(r.stop) * f0) / (span * f0), 1) if span > 0 else np.nan]
                changed += 1
            continue
        idx = np.where(after)[0][days - 1]
        bret = bench_ret(idx)
        hist.loc[i, ["status", "exit_date", "exit_price", "return_pct", "bench", "bench_return_pct", "excess_pct", "days_held"]] = [
            st, str(C.index[idx].date()), round(float(r.entry) * (1 + ret), 4), round(ret * 100, 2), bench,
            round(bret * 100, 2) if pd.notna(bret) else np.nan,
            round((ret - bret) * 100, 2) if pd.notna(bret) else np.nan, days]
        hist.loc[i, ["last_price", "last_checked", "progress_pct"]] = [round(float(r.entry) * (1 + ret), 4), str(C.index[idx].date()),
                                                                       100.0 if st == "target" else (0.0 if st == "stop" and ret <= 0 else np.nan)]
        changed += 1
    changed += _high_low(hist, panel["High"], panel["Low"])   # raw prices: shown as prices on the site
    if changed:
        hist.to_csv(PICKS_FILE, index=False)
    log.info("Evaluated picks: %d closed, %d still open", int(hist.status.isin(["target", "stop", "expired"]).sum()),
             int((hist.status == "open").sum()))
    return hist


def closed_samples(hist: pd.DataFrame) -> pd.DataFrame:
    d = hist[hist.status.isin(["target", "stop", "expired"])].copy()
    if d.empty:
        return d
    d["success"] = [success_value(s, r / 100, e, st) for s, r, e, st in zip(d.status, d.return_pct, d.entry, d["stop"])]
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
    out = {"n_open": int((hist.status == "open").sum()), "n_closed": int(len(d))}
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
