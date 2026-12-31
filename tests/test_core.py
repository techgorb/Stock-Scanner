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


def test_pick_tracking(tmp_path, monkeypatch):
    from scanner import learning
    monkeypatch.setattr(learning, "PICKS_FILE", tmp_path / "picks.csv")
    p = synthetic_panel(n=60, k=2)
    p["Close"]["SPY"] = p["Close"]["S0"]
    for f in ("Open", "High", "Low"):
        p[f]["SPY"] = p["Close"]["SPY"]
    p["Volume"]["SPY"] = 1e6
    d0 = str(p["Close"].index[10].date())
    e = float(p["Close"]["S1"].iloc[10])
    learning.record_picks([
        {"id": "a", "date": d0, "tab": "short", "horizon": "short", "symbol": "S1", "strategy": "oversold_bounce",
         "regime": "bull_low", "entry": e, "target": e * 1.001, "stop": e * 0.5, "hold_days": 20},
        {"id": "b", "date": d0, "tab": "long", "horizon": "long", "symbol": "S0", "strategy": "quality_value",
         "regime": "bull_low", "entry": e, "target": e * 10, "stop": e * 0.01, "hold_days": 250},
    ])
    h = learning.evaluate_open(p)
    h = learning.evaluate_open(p)          # second pass must not fail on reloaded text columns
    assert h.loc[h.id == "a", "status"].iloc[0] == "target"
    assert h.loc[h.id == "b", "status"].iloc[0] == "open"
    assert h.loc[h.id == "b", "last_price"].notna().all()
    tr = learning.track_record(h)
    assert tr["n_closed"] == 1 and tr["open_now"]["n"] == 1


def test_learning_updates(tmp_path, monkeypatch):
    from scanner import learning
    monkeypatch.setattr(learning, "WEIGHTS_FILE", tmp_path / "w.json")
    rng = np.random.default_rng(0)
    n = 60
    live = pd.DataFrame({"date": ["2026-12-01"] * n, "tab": ["short"] * n, "strategy": ["momentum_breakout"] * n,
                         "regime": ["bull_low"] * n, "status": rng.choice(["expired", "stop"], n),
                         "return_pct": rng.normal(0, 1, n), "technical": rng.random(n)})
    live["success"] = (live.status == "target").astype(float)
    w = learning.update_weights(live, None)
    assert w["strategy"]["bull_low"]["momentum_breakout"] < 1.0      # a failing strategy is trusted less
    assert w["reward_r"]["short"] < 2.0                              # targets come closer when never reached


def test_train_model_mixed_dates(tmp_path, monkeypatch):
    from scanner import learning
    monkeypatch.setattr(learning, "MODEL_FILE", tmp_path / "m.pkl")
    rng = np.random.default_rng(1)
    def mk(n, src, dates):
        d = pd.DataFrame({c: rng.normal(size=n) for c in learning.ML_FEATURES})
        d["success"] = rng.integers(0, 2, n).astype(float)
        d["date"], d["source"], d["strategy"], d["regime"], d["horizon"] = dates, src, "momentum_breakout", "bull_low", "short"
        return d
    bt = mk(300, "bt", pd.Timestamp("2025-01-01"))
    live = mk(20, "live", "2026-12-01")                    # text dates, like the picks file
    mkt = mk(300, "market", pd.Timestamp("2026-11-01"))
    out = learning.train_model(bt, live, mkt)
    assert out["status"] == "ok"


def test_trailing_and_half_profit(tmp_path, monkeypatch):
    from scanner import paper, watch
    monkeypatch.setattr(paper, "PORTFOLIO_FILE", tmp_path / "p.json")
    pf = paper.load()
    q = {"XYZ": {"price": 100.0, "time": "t", "session": "regular"}, "CAD=X": {"price": 1.0}}
    paper.buy(pf, "XYZ", 5000, q, source="auto", target=120.0, stop=90.0, hold_until="2099-01-01")
    pos = pf["positions"][0]
    # +1.1R -> break-even stop, no sale
    watch.auto_trade(pf, {}, {**q, "XYZ": {**q["XYZ"], "price": 111.0}})
    assert pos["stop"] == 100.0 and pos["qty"] > 0
    # target -> half sold, target removed, rest kept
    qty0 = pos["qty"]
    watch.auto_trade(pf, {}, {**q, "XYZ": {**q["XYZ"], "price": 121.0}})
    assert pos.get("half_taken") and abs(pos["qty"] - qty0 / 2) < 1e-6 and pos.get("target") is None
    # new high 130 -> trailing stop 130 - 15 = 115; drop to 114 -> sold with a gain
    watch.auto_trade(pf, {}, {**q, "XYZ": {**q["XYZ"], "price": 130.0}})
    assert abs(pos["stop"] - 115.0) < 1e-6
    notes = watch.auto_trade(pf, {}, {**q, "XYZ": {**q["XYZ"], "price": 114.0}})
    assert not [p for p in pf["positions"] if p["symbol"] == "XYZ"]
    assert any("trailing stop" in n for n in notes)
    sells = [t for t in pf["trades"] if t["action"] == "SELL"]
    assert len(sells) == 2 and all(t["pnl_cad"] > 0 for t in sells)


def test_sector_strength_and_fit():
    from scanner import context
    snap = pd.DataFrame({"ret63": [0.05, 0.20, -0.10, 0.04], "ret21": [0.01, 0.05, -0.03, 0.01]},
                        index=["SPY", "XLK", "XLE", "XIU.TO"])
    df = pd.DataFrame({"sector": ["Technology", "Energy", "Unknown"]}, index=["AAA", "BBB", "CCC"])
    s = context.sector_strength(df, snap)
    assert s.at["AAA", "sector_rank"] > s.at["BBB", "sector_rank"]
    assert abs(s.at["AAA", "sector_rs63"] - 0.15) < 1e-9 and pd.isna(s.at["CCC", "sector_rank"])
    d = pd.DataFrame({"dist_52w_high": [-0.01, -0.3, -0.1], "adx": [40, 10, 20]}, index=list("abc"))
    fit, w = context.fit_score(d, [{"key": "dist_52w_high", "ic_3m": 0.08}, {"key": "adx", "ic_3m": 0.05}])
    assert fit["a"] > fit["c"] > fit["b"] and set(w) == {"dist_52w_high", "adx"}


def test_context_reason_mentions_working_traits():
    from scanner.run import _context_reason
    r = pd.Series({"sector": "Healthcare", "sector_rank": 0.9, "trend_fit": 0.85, "_z_dist_52w_high": 1.4, "_z_adx": 0.1})
    txt = _context_reason(r, {"dist_52w_high": 0.08, "adx": 0.05}, {"dist_52w_high": "close to 52-week high", "adx": "strong trend (ADX)"})
    assert "strongest" in txt and "close to 52-week high" in txt and "strong trend" not in txt


def test_history_checks():
    from scanner import history
    idx = pd.bdate_range("2022-01-03", periods=200)
    # rise to 2x then fall back: rose then reversed
    s = pd.Series(np.r_[np.linspace(10, 20, 100), np.linspace(20, 11, 100)], index=idx)
    assert history.classify_path(s)[0] == "rose then reversed"
    s2 = pd.Series(np.r_[np.linspace(20, 10, 100), np.linspace(10, 16, 100)], index=idx)
    assert history.classify_path(s2)[0] == "fell then bounced"
    # a -5% day that is recovered within 10 days
    px = np.full(200, 100.0); px[50:] = 95.0; px[60:] = 101.0
    C = pd.DataFrame({"SPY": px, "QQQ": px}, index=idx)
    e = dict(date=str(idx[50].date()), title="t", type="Tariffs / trade", proxy="QQQ", expect="down", what="", why="",
              sentiment="", global_="", hit=[], helped=[], lesson="")
    r = history.check_event(e, C)
    assert r["check"] == "confirmed" and r["days_to_recover"] == 10 and "bounced" in r["pattern_measured"]
    e["expect"] = "up"
    assert history.check_event(e, C)["check"] == "not confirmed"
    feat = pd.DataFrame({"ret63": [1.0, 0.1], "dist_sma200": [0.9, 0.1], "rsi14": [70, 50], "ret21": [0.1, 0.0], "slope200": [0.1, 0.0],
                         "dist_52w_high": [-0.7, -0.1], "rs63": [0.5, 0.0], "vol_surge": [1, 1], "ret5": [0, 0]}, index=["A", "B"])
    rules = [{"key": "parabolic", "active": True, "tilt": -0.1, "excess_60d_pct": -8.0, "blowup_rate_pct": 20, "blowup_rate_all_pct": 3}]
    m, notes = history.apply_rules(feat, rules)
    assert m["A"] < 1 and m["B"] == 1 and "A" in notes and "B" not in notes


def test_theme_status():
    from scanner.themes import price_status
    assert price_status(0.02, 0.12, 0.8, 0.0) == "Hot"
    assert price_status(0.06, 0.01, 0.6, 0.05) == "Emerging"
    assert price_status(0.20, -0.20, 1.0, 0.25) == "Rebounding"
    assert price_status(-0.05, 0.10, 0.3, -0.08) == "Cooling"
    assert price_status(-0.02, -0.10, 0.2, 0.01) == "Weak"


def test_turnaround_rule():
    from scanner import turnaround
    idx = pd.bdate_range("2024-01-01", periods=500)
    # crash from 100 to 40 by day 250, base until day 440, then recovery above the 200-day on higher volume
    px = np.r_[np.full(150, 100.0), np.linspace(100, 40, 100), np.full(235, 41.0) + np.sin(np.arange(235)) * 0.5, np.linspace(42, 62, 15)]
    vol = np.r_[np.full(480, 1e6), np.full(20, 2e6)]
    # a spike that fades is NOT a turnaround: low first, then +300%, then -45%
    spike = np.r_[np.full(250, 10.0), np.linspace(10, 40, 20), np.linspace(40, 22, 230)]
    C = pd.DataFrame({"T": px, "S": spike}, index=idx)
    V = pd.DataFrame({"T": vol, "S": vol}, index=idx)
    f = turnaround.features(C, V, ["T", "S"])
    sig = turnaround.signal(f)
    assert bool(sig["T"]) and not bool(sig["S"])
    r = pd.concat([pd.Series({"close": 62.0, "altman_z": 0.8}), f.loc["T"]])
    assert turnaround.health(r)[0] is False                    # bankruptcy risk is filtered out
    lv = turnaround.levels(pd.concat([pd.Series({"close": 62.0}), f.loc["T"]]))
    assert lv["stop"] < 62 * 0.885 and lv["stop"] >= 62 * 0.8 - 1e-9 and lv["target"] > 62


def test_high_low_since_pick():
    from scanner.learning import _high_low
    idx = pd.bdate_range("2026-01-05", periods=10)
    H = pd.DataFrame({"A": [10, 11, 15, 12, 11, 10, 9, 13, 12, 11.0], "B": np.linspace(20, 29, 10)}, index=idx)
    L = H - 1
    hist = pd.DataFrame([
        {"symbol": "A", "date": str(idx[1].date()), "status": "open", "exit_date": np.nan, "high_since": np.nan},
        {"symbol": "B", "date": str(idx[0].date()), "status": "stop", "exit_date": str(idx[4].date()), "high_since": np.nan},
    ])
    for c in ("high_date", "low_since", "low_date"):
        hist[c] = np.nan
    hist[["high_date", "low_date"]] = hist[["high_date", "low_date"]].astype(object)
    assert _high_low(hist, H, L) == 2
    a, b = hist.iloc[0], hist.iloc[1]
    assert a.high_since == 15 and a.high_date == str(idx[2].date()) and a.low_since == 8 and a.low_date == str(idx[6].date())
    assert b.high_since == 24 and b.low_since == 20     # only bars after the pick, up to the exit date


def test_market_holidays():
    from datetime import date
    from scanner.guard import market_closed
    assert market_closed(date(2026, 12, 25)) == {"us": True, "ca": True}
    assert market_closed(date(2026, 12, 28)) == {"us": False, "ca": True}       # Boxing Day (Sat) observed
    assert market_closed(date(2027, 1, 18)) == {"us": True, "ca": False}        # Martin Luther King Day
    assert market_closed(date(2027, 3, 26))["us"] and market_closed(date(2027, 3, 26))["ca"]   # Good Friday
    assert market_closed(date(2026, 12, 31)) == {"us": False, "ca": False}


def test_rotation_keeps_winners():
    from datetime import date
    from scanner import watch
    pf = {"cash": 0.0, "cash_manual": 0.0, "cash_auto": 0.0, "trades": [], "positions": [
        {"id": "a", "symbol": "LOSE", "qty": 10, "currency": "USD", "buy_time": "2026-12-01 10:00 ET", "buy_price": 10.0,
         "fx_at_buy": 1.4, "cost_cad": 140.0, "source": "auto", "tab": "short", "stop": 8.0, "stop0": 8.0},
        {"id": "b", "symbol": "WIN", "qty": 10, "currency": "USD", "buy_time": "2026-12-01 10:00 ET", "buy_price": 10.0,
         "fx_at_buy": 1.4, "cost_cad": 140.0, "source": "auto", "tab": "short", "stop": 8.0, "stop0": 8.0},
        {"id": "c", "symbol": "NEW", "qty": 10, "currency": "USD", "buy_time": "2026-12-29 10:00 ET", "buy_price": 10.0,
         "fx_at_buy": 1.4, "cost_cad": 140.0, "source": "auto", "tab": "short", "stop": 8.0, "stop0": 8.0},
        {"id": "d", "symbol": "LISTED", "qty": 10, "currency": "USD", "buy_time": "2026-12-01 10:00 ET", "buy_price": 10.0,
         "fx_at_buy": 1.4, "cost_cad": 140.0, "source": "auto", "tab": "short", "stop": 8.0, "stop0": 8.0}]}
    q = {s: {"price": p, "session": "regular", "time": "2026-12-31 10:00 ET"} for s, p in
         (("LOSE", 9.5), ("WIN", 11.0), ("NEW", 9.0), ("LISTED", 9.0), ("CAD=X", 1.4))}
    notes = watch.rotate_stale(pf, {"tabs": {"short": [{"symbol": "LISTED"}]}}, q, date(2026, 12, 31))
    assert len(notes) == 1 and "LOSE" in notes[0]
    assert {p["symbol"] for p in pf["positions"]} == {"WIN", "NEW", "LISTED"}


def test_trailing_sell_rule():
    import numpy as np
    from scanner.levels import simulate_trail
    # entry 100, stop 90 (R = 10), target 130: rises to 135 (half sold at 130), then falls back to the trailing stop
    hi = np.array([105, 115, 125, 135, 133, 120.0]); lo = np.array([99, 104, 114, 124, 125, 110.0]); cl = (hi + lo) / 2
    r = simulate_trail(hi, lo, cl, 100, 90, 130, 60)
    assert r["half_taken"] and r["status"] == "target"
    assert abs(r["ret"] - (0.5 * 0.30 + 0.5 * 0.20)) < 1e-9      # second half out at 135 - 15 = 120
    # +1R then back down: stopped at break-even, not at the original stop
    r = simulate_trail(np.array([111, 100.0]), np.array([101, 95.0]), np.array([110, 96.0]), 100, 90, 130, 60)
    assert r["status"] == "stop" and abs(r["ret"]) < 1e-9
    # nothing happens: still open, original stop
    r = simulate_trail(np.array([101.0]), np.array([99.0]), np.array([100.0]), 100, 90, 130, 60)
    assert r["status"] == "open" and r["stop_now"] == 90
