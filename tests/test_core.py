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
    # bought at the next opening price; a stock that opens beyond its plan is not bought; a gap through the stop sells at the open
    from scanner.levels import simulate_fill
    op = np.array([101.0, 103.0, 90.0])
    hi, lo, cl = np.array([104.0, 105.0, 92.0]), np.array([100.0, 102.0, 88.0]), np.array([103.0, 104.0, 91.0])
    st, ret, n = simulate_fill(op, hi, lo, cl, 95, 120, 10)
    assert st == "stop" and n == 3 and abs(ret - (90 / 101 - 1)) < 1e-9
    assert simulate_fill(op, hi, lo, cl, 95, 101, 10)[0] == "skipped" and simulate_fill(op, hi, lo, cl, 80, 105, 10)[:1] == ("target",)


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
    monkeypatch.setattr(paper, "now_et", lambda: pd.Timestamp("2027-01-05 10:00", tz=paper.ET).to_pydatetime())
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
         "fx_at_buy": 1.4, "cost_cad": 140.0, "source": "auto", "tab": "steady", "exit_rule": "plan", "stop": 8.0, "stop0": 8.0}]}
    q = {s: {"price": p, "session": "regular", "time": "2026-12-31 10:00 ET"} for s, p in
         (("LOSE", 9.5), ("WIN", 11.0), ("NEW", 9.0), ("LISTED", 9.0), ("CAD=X", 1.4))}
    notes = watch.rotate_stale(pf, q, date(2026, 12, 31))          # LISTED is from a proven list: its plan needs patience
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


def test_saved_prices_follow_splits_and_dividends():
    import pandas as pd
    from scanner.prices import rescale_history
    days = pd.date_range("2026-12-01", periods=10, freq="B")
    def rows(sym, closes, d):
        return pd.DataFrame({"date": d, "symbol": sym, "Open": closes, "High": closes, "Low": closes, "Close": closes, "Volume": 1000.0})
    cache = pd.concat([rows("SPLIT", [1.0] * 10, days), rows("DIV", [100.0] * 10, days), rows("SAME", [50.0] * 10, days)], ignore_index=True)
    new = days[-5:].append(pd.DatetimeIndex(["2026-12-15"]))
    fresh = pd.concat([rows("SPLIT", [10.0] * 6, new), rows("DIV", [99.0] * 5 + [98.5], new), rows("SAME", [50.0] * 6, new)], ignore_index=True)
    out, redo = rescale_history(cache, fresh)
    assert redo == ["SPLIT"]                                         # 1-for-10 reverse split: download again
    d = out[out.symbol == "DIV"].set_index("date").Close
    assert abs(d.iloc[0] - 99.0) < 1e-6 and (out[out.symbol == "SAME"].Close == 50.0).all()   # dividend: the past is scaled by 0.99


def _panel(rows: dict, days):
    import pandas as pd
    return {k: pd.DataFrame({s: v[j] for s, v in rows.items()}, index=days, dtype=float) for j, k in enumerate(("Open", "High", "Low", "Close"))}


def test_picks_are_scored_from_the_next_open(tmp_path, monkeypatch):
    import pandas as pd
    from scanner import learning
    monkeypatch.setattr(learning, "PICKS_FILE", tmp_path / "picks.csv")
    days = pd.DatetimeIndex(["2026-12-29", "2026-12-30", "2026-12-31"])
    #            open             high             low              close
    rows = {"GAP": ([10, 16, 20], [10, 21, 30], [10, 11, 15], [10.8, 19, 20]),      # opened far above its target: nobody could buy it there
            "EARLY": ([100, 100, 100], [101, 106, 101], [99, 99, 99], [100, 101, 100]),   # hits the +5% goal on the very first day
            "LATE": ([100, 100, 102], [101, 106, 103], [99, 99, 101], [100, 101, 103]),   # scanned after the close: first day is the 31st
            "SPY": ([100, 100, 110], [1, 1, 1], [1, 1, 1], [100, 110, 121])}
    learning.record_picks([{"id": s, "date": "2026-12-30", "tab": "short" if s == "GAP" else "steady", "symbol": s, "entry": e, "target": t, "stop": st, "hold_days": 252,
                            "scan_time": f"2026-12-30 {hm} ET", "exit_rule": "plan", "strategy": "steady", "horizon": "long"}
                           for s, e, t, st, hm in (("GAP", 10.8, 13.0, 8.6, "07:30"), ("EARLY", 100, 105, 80, "07:30"), ("LATE", 101, 106, 81, "16:40"))])
    h = learning.evaluate_open(_panel(rows, days)).set_index("id")
    assert h.at["GAP", "status"] == "skipped" and pd.isna(h.at["GAP", "return_pct"])
    assert h.at["EARLY", "status"] == "target" and h.at["EARLY", "return_pct"] == 5.0 and h.at["EARLY", "fill_date"] == "2026-12-30"
    assert h.at["EARLY", "bench_return_pct"] == 10.0                 # the market over the same day (open to close)
    assert h.at["LATE", "status"] == "open" and h.at["LATE", "fill_price"] == 102 and h.at["LATE", "return_pct"] == round(100 * (103 / 102 - 1), 2)
    assert "skipped" not in {*learning.closed_samples(h.reset_index()).status}
    # tested lists: goal and stop keep their % distance from the price really paid (102, not 101), also when checked again
    for _ in range(3):
        late = learning.evaluate_open(_panel(rows, days)).set_index("id").loc["LATE"]
    assert (late.entry, late.target, late.stop) == (102.0, round(102 * 106 / 101, 4), round(102 * 81 / 101, 4))


def test_selling_plan():
    import numpy as np
    from scanner.proven import simulate_plan
    f = lambda *x: np.array(x, float)  # noqa: E731
    assert simulate_plan(f(100, 101), f(101, 106), f(99, 100), f(101, 104), .05, .20, 252)[2] == "target"
    r, n, st = simulate_plan(f(100, 70), f(101, 75), f(99, 65), f(100, 72), .05, .20, 252)      # gap through the stop: sold at the open
    assert st == "stop" and abs(r + 0.30) < 1e-9 and n == 2
    assert simulate_plan(f(100, 100), f(106, 101), f(79, 99), f(100, 100), .05, .20, 252)[2] == "stop"    # both on one day counts as the stop
    assert simulate_plan(f(100, 100), f(101, 101), f(99, 99), f(100, 101), .05, .20, 2)[2] == "expired"


def test_learning_is_fair_and_repeatable(tmp_path, monkeypatch):
    import pandas as pd
    from scanner import learning
    monkeypatch.setattr(learning, "WEIGHTS_FILE", tmp_path / "w.json")
    base = {c: None for c in learning.PICK_COLS}
    mk = lambda i, st, ret, **k: {**base, "id": str(i), "date": "2026-11-02", "fill_date": "2026-11-02", "tab": "short", "strategy": "momentum_breakout",  # noqa: E731
                                  "regime": "bull_low", "entry": 100.0, "stop": 90.0, "target": 120.0, "hold_days": 20, "status": st, "return_pct": ret, "last_checked": "2026-12-31", **k}
    h = pd.DataFrame([mk(i, "stop", -10.0) for i in range(20)] + [mk(100 + i, "open", 8.0) for i in range(20)] + [mk(200, "skipped", None), mk(201, "open", 1.0, fill_date="2026-12-30", date="2026-12-30")])
    s = learning.learning_samples(h)
    assert len(s) == 40                                   # the running winners count too; skipped and brand-new picks do not
    assert 0.4 < s.success.mean() < 0.6
    a = learning.update_weights(s, None)["reward_r"]["short"]
    assert learning.update_weights(s, None)["reward_r"]["short"] == a      # scanning again with the same picks changes nothing


def test_test_portfolio_follows_the_plan(tmp_path, monkeypatch):
    from scanner import paper, watch
    monkeypatch.setattr(paper, "PORTFOLIO_FILE", tmp_path / "p.json")
    clock = lambda t: monkeypatch.setattr(paper, "now_et", lambda: pd.Timestamp(t, tz=paper.ET).to_pydatetime())  # noqa: E731
    pf = paper.load()
    row = lambda s: {"symbol": s, "price": 100.0, "entry": 100.0, "target": 105.0, "stop": 80.0, "hold_days": 252, "strategy": "steady"}  # noqa: E731
    q = {"CAD=X": {"price": 1.0}, **{s: {"price": p, "time": "2027-01-04 10:00 ET", "session": "regular"} for s, p in
                                     (("A", 100.0), ("B", 102.0), ("C", 120.0), ("D", 100.0), ("E", 100.0))}}
    g1 = {"generated": "g1", "tabs": {"steady": [row(s) for s in "ACBDE"], "short": [row("Z")]}}
    for closed in ("2027-01-01 10:00", "2027-01-02 12:00", "2027-01-03 21:00", "2026-12-28 10:00"):      # holiday, weekend, Boxing Day in Canada
        clock(closed)
        assert "Markets are closed" in watch.auto_trade(pf, g1, q)[0] and not pf["positions"]
    clock("2027-01-04 10:00")
    notes = watch.auto_trade(pf, g1, q)                     # the same scan is used once the markets are open
    held = {p["symbol"]: p for p in pf["positions"]}
    assert set(held) == {"A", "B"}                          # 2 Steady a week; C ran away since the scan; lagging lists are not bought
    assert any("Did not buy C" in n for n in notes)
    assert abs(held["B"]["target"] - 107.1) < 1e-6          # the plan is measured from the price really paid
    watch.auto_trade(pf, {"generated": "g2", "tabs": {"steady": [row("E")]}}, q)
    assert len(pf["positions"]) == 2                         # the weekly limit also holds for the next scan
    watch.auto_trade(pf, {}, {**q, "A": {**q["A"], "price": 104.0}, "B": {**q["B"], "price": 85.0}})
    assert held["A"]["stop"] == 80.0 and len(pf["positions"]) == 2      # no trailing stop, no panic selling
    watch.auto_trade(pf, {}, {**q, "A": {**q["A"], "price": 105.5}})
    assert {p["symbol"] for p in pf["positions"]} == {"B"}               # everything sold at the goal
    # Leaders: no target; sold only after a week that closed below the 200-day average, and only a week after the purchase
    clock("2027-01-12 10:00")
    ride = {**row("D"), "target": None, "hold_days": None, "stop": 88.0, "exit_rule": "trend", "strategy": "leaders"}
    watch.auto_trade(pf, {"generated": "g3", "tabs": {"leaders": [ride]}}, q)
    d = next(p for p in pf["positions"] if p["symbol"] == "D")
    assert d["exit_rule"] == "trend" and d["tab"] == "leaders" and "target" not in d
    far = {**q, "D": {**q["D"], "price": 300.0}}
    watch.auto_trade(pf, {}, far, {"D": {"line": 91.0, "week_end": "2027-01-01", "below": True}})         # that week ended before the purchase
    assert d in pf["positions"] and d["stop"] == 91.0
    watch.auto_trade(pf, {}, far, {"D": {"line": 92.0, "week_end": "2027-01-15", "below": False}})
    assert d in pf["positions"]                                          # +200% and still held
    notes = watch.auto_trade(pf, {}, far, {"D": {"line": 93.0, "week_end": "2027-01-22", "below": True}})
    assert d not in pf["positions"] and "uptrend ended" in notes[0]


def test_your_own_automatic_sales_follow_the_form(tmp_path, monkeypatch):
    """"Sell automatically at the target or stop": the whole position at the target, no raised stops; without the tick nothing is sold."""
    from scanner import paper, watch
    monkeypatch.setattr(paper, "PORTFOLIO_FILE", tmp_path / "p.json")
    monkeypatch.setattr(paper, "now_et", lambda: pd.Timestamp("2027-01-05 10:00", tz=paper.ET).to_pydatetime())
    pf = paper.load()
    q = {"CAD=X": {"price": 1.0}, **{s: {"price": 100.0, "time": "2027-01-04 10:00 ET", "session": "regular"} for s in ("AUTO", "HAND")}}
    for s, tick in (("AUTO", True), ("HAND", False)):
        paper.buy(pf, s, 5000, q, source="manual", target=105.0, stop=95.0, auto_exit=tick)
    up = lambda p: {**q, **{s: {**q[s], "price": p} for s in ("AUTO", "HAND")}}  # noqa: E731
    watch.auto_trade(pf, {}, up(104.9))
    assert [p["stop"] for p in pf["positions"]] == [95.0, 95.0]
    watch.auto_trade(pf, {}, up(106.0))
    assert [p["symbol"] for p in pf["positions"]] == ["HAND"]
    # a Leaders pick in your own portfolio: no target, sold when its uptrend ends (only with the tick)
    from scanner import proven
    for s, tick in (("AUTO", True), ("KEEP", False)):
        rule = paper._own_rule(proven.LABELS["leaders"] + " pick", None)
        paper.buy(pf, s, 5000, {**q, "KEEP": q["AUTO"]}, source="manual", stop=95.0, auto_exit=tick, exit_rule=rule)
    q3 = {**q, "KEEP": {**q["AUTO"], "price": 300.0}, "AUTO": {**q["AUTO"], "price": 300.0}}
    watch.auto_trade(pf, {}, q3, {s: {"line": 90.0, "week_end": "2027-01-08", "below": True} for s in ("AUTO", "KEEP")})
    assert sorted(p["symbol"] for p in pf["positions"]) == ["HAND", "KEEP"] and paper._own_rule("added by you", None) is None


def test_proven_lists_choose_calm_uptrends():
    from scanner import proven
    n = 400
    rng = np.random.default_rng(2)
    df = pd.DataFrame({"ivol120": rng.uniform(.15, .8, n), "maxret21": rng.uniform(.01, .2, n), "upshare126": rng.uniform(-.2, .2, n), "smooth126": rng.normal(0, 1, n),
                       "dist_52w_high": rng.uniform(-.5, 0, n), "dist_sma200": rng.uniform(-.2, .3, n), "slope200": rng.uniform(-.05, .05, n), "drawdown20": rng.uniform(-.2, 0, n),
                       "dollar_vol": rng.uniform(3e6, 5e9, n)}, index=[f"S{i}" for i in range(n)])
    s = proven.score(df)
    a = df.loc[s.steady.dropna().index]
    assert len(a) and a.drawdown20.between(-.08, -.03).all() and (a.dist_sma200 > 0).all() and (a.slope200 > 0).all() and a.ivol120.mean() < df.ivol120.mean()
    top = proven.choose(s.leaders, pd.Series("Tech", index=df.index), 15, 4)
    assert len(top) == 4                                                  # sector limit
    assert top[0] == s.leaders.idxmax()
    L = {"lists": {"steady": {"win_rate": 0.9, "by_mood": {"bear_low": {"n": 100, "win_rate": 0.8}}}}, "plans": {"steady": {"goal": 0.04, "stop": 9}}}
    assert abs(proven.success_rate("steady", "bear_low", L) - 0.85) < 1e-9 and proven.success_rate("steady", "bull_low", L) == 0.9
    assert proven.plan("steady", L) == {"goal": 0.04, "stop": 0.20, "days": 252}          # nonsense values are ignored


def test_splits_payouts_and_gaps_are_not_losses(tmp_path, monkeypatch):
    import pandas as pd
    from scanner import learning, paper
    monkeypatch.setattr(learning, "PICKS_FILE", tmp_path / "picks.csv")
    monkeypatch.setattr(learning, "PAYOUTS_FILE", tmp_path / "payouts.json")
    (tmp_path / "payouts.json").write_text('{"PAY.TO": {"2026-12-09": 2.0}}')
    days = pd.bdate_range("2026-12-07", periods=3)
    def panel(extra=0):
        d = pd.bdate_range("2026-12-07", periods=3 + extra)
        f = lambda *x: list(x) + [x[-1]] * extra  # noqa: E731
        p = {k: pd.DataFrame({"SPLIT": f(25, 25, 25), "PAY.TO": f(10, 10, 8.1), "CRASH": f(10, 10, 7), "SPY": f(1, 1, 1), "XIU.TO": f(1, 1, 1)}, index=d, dtype=float) for k in ("Open", "High", "Low", "Close", "Adj Close")}
        p["Volume"] = p["Open"] * 0 + 1000
        p["Stock Splits"] = p["Open"] * 0
        p["Stock Splits"].loc[days[1], "SPLIT"] = 4.0        # 4-for-1 on the 8th: the whole history is already re-scaled
        return p
    learning.record_picks([{"id": s, "date": "2026-12-07", "tab": "steady", "symbol": s, "entry": e, "target": t, "stop": st, "hold_days": 252,
                            "scan_time": "2026-12-07 07:30 ET", "strategy": "steady", "horizon": "medium"}
                           for s, e, t, st in (("SPLIT", 100.0, 105.0, 80.0), ("PAY.TO", 10.0, 10.5, 8.5), ("CRASH", 10.0, 10.5, 8.0))])
    h = learning.evaluate_open(panel()).set_index("id")
    assert h.at["SPLIT", "status"] == "open" and h.at["SPLIT", "target"] == 26.25 and abs(h.at["SPLIT", "return_pct"]) < 0.01
    assert h.at["PAY.TO", "status"] == "open" and h.at["PAY.TO", "return_pct"] > 0        # 8.10 + 2.00 paid out is a small gain
    assert h.at["CRASH", "status"] == "open" and h.at["CRASH", "return_pct"] == -30.0     # wait three days before booking a gap...
    h = learning.evaluate_open(panel(3)).set_index("id")
    assert h.at["CRASH", "status"] == "stop" and h.at["CRASH", "return_pct"] == -30.0     # ...then it is a real loss
    assert h.at["SPLIT", "target"] == 26.25                                                # the split is applied only once
    pf = {"positions": [{"symbol": "X", "qty": 10.0, "buy_time": "2026-12-01 10:00 ET", "buy_price": 100.0, "stop": 80.0, "target": 105.0}]}
    q = {"X": {"price": 25.0, "splits": [["2026-12-08", 4.0]]}}
    paper.apply_splits(pf, q)
    paper.apply_splits(pf, q)
    assert pf["positions"][0]["qty"] == 40 and pf["positions"][0]["buy_price"] == 25 and pf["positions"][0]["stop"] == 20


def test_running_picks_always_stay_on_the_site():
    """However many picks there are: a pick that is still running is never cut off; only old finished ones are."""
    from scanner import learning
    days = pd.bdate_range("2026-01-02", periods=100).strftime("%Y-%m-%d")
    h = pd.DataFrame([{"id": f"{d}-{i}", "date": d, "symbol": f"S{i}", "status": "open" if (k + i) % 3 == 0 else "stop", "features": "{}", "return_pct": np.nan}
                      for k, d in enumerate(days) for i in range(12)])
    rows = learning.site_picks(h, finished=100)
    assert sum(r["status"] == "open" for r in rows) == (h.status == "open").sum() and sum(r["status"] == "stop" for r in rows) == 100
    assert rows[0]["date"] == days[-1] and "features" not in rows[0] and rows[0]["return_pct"] is None
    newest_cut = max(set(h[h.status == "stop"].id) - {r["id"] for r in rows})[:10]
    assert newest_cut <= min(r["date"] for r in rows if r["status"] == "stop")


def test_published_picks_are_never_removed(tmp_path, monkeypatch):
    from scanner import learning
    monkeypatch.setattr(learning, "PICKS_FILE", tmp_path / "picks.csv")
    mk = lambda s, **k: {"id": f"2027-01-04-short-{s}", "date": "2027-01-04", "tab": "short", "symbol": s, "entry": 10.0, "target": 12.0, "stop": 9.0, "hold_days": 20, "scan_time": "2027-01-04 07:30 ET", **k}  # noqa: E731
    learning.record_picks([mk("A"), mk("B")])
    h = learning.record_picks([mk("B", entry=11.0, scan_time="2027-01-04 13:00 ET"), mk("C")])       # a second scan the same day
    assert list(h.symbol) == ["A", "B", "C"] and float(h[h.symbol == "B"].entry.iloc[0]) == 10.0     # A stays, B keeps its first plan


def test_movers_report_knows_what_was_held():
    """The winners / fallers reports count a pick from the price it could be bought at, and know stocks picked before the period."""
    from scanner.market_learning import PICKED_COLS, _picks_during, _since_pick
    days = pd.bdate_range("2026-12-21", periods=6)
    close = pd.Series([10.0, 10.5, 19.0, 18.0, 17.0, 17.6], index=days)
    opens = pd.Series([9.9, 10.1, 16.0, 19.0, 18.0, 17.0], index=days)
    h = pd.DataFrame([["A", "2026-12-23", "short", 10.5, "2026-12-23", 16.0, "open", np.nan],        # jumped before the open: paid 16, not 10.5 or 19
                      ["B", "2026-12-15", "short", 5.0, "2026-12-16", 5.1, "stop", "2026-12-24"],
                      ["C", "2026-12-15", "short", 5.0, "2026-12-16", 5.1, "stop", "2026-12-18"],
                      ["D", "2026-12-28", "short", 7.0, np.nan, np.nan, "open", np.nan],
                      ["E", "2026-12-23", "short", 1.0, "2026-12-24", 2.0, "skipped", "2026-12-24"]], columns=PICKED_COLS)
    paid, chg = _since_pick(h.iloc[0], close, opens)
    assert paid == 16.0 and abs(chg - 0.10) < 1e-9
    assert _since_pick(h.iloc[3], close, opens) == (7.0, 0.0)                                         # not traded yet
    held = {s: len(_picks_during(h, s, "2026-12-21")) for s in "ABCDE"}
    assert held == {"A": 1, "B": 1, "C": 0, "D": 1, "E": 0}


def test_weekly_learning_has_a_control_group():
    """Random stocks with the same plan: repeatable, and a plan with a small goal wins often even without any choice."""
    from scanner import learn10 as L, proven
    days = pd.bdate_range("2021-01-04", periods=700)
    rng = np.random.default_rng(3)
    px = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0.0006, 0.012, (700, 42)), axis=0)), index=days, columns=[f"S{i}" for i in range(40)] + ["SPY", "XIU.TO"])
    paths = L.Paths()
    paths.add("US", {"Open": px, "High": px * 1.004, "Low": px * 0.996, "Close": px})
    paths.finish()
    mk = L.Market(px, px)
    W = pd.DataFrame([(d, f"S{i}", "Tech" if i % 2 else "Energy", 1e9 - i) for d in days[300:420:5] for i in range(40)], columns=["date", "symbol", "sector", "dollar_vol"])
    g = L.control_group(W, "steady", paths, mk, proven.PLANS["steady"], draws=2)
    assert g == L.control_group(W, "steady", paths, mk, proven.PLANS["steady"], draws=2)
    assert 0.6 < g["win_rate"] <= 1 and g["avg_pct"] < 5
    # a whole account: the same buying and selling rule as a single pick, never more money spent than there is
    plans = {"steady": {"goal": .05, "stop": .2, "days": 100}}
    value, trades = L.account({days[300]: {"steady": ["S1", "S2", "S3"]}}, paths, mk, plans, {"steady": 4}, {"steady": 2})
    want = []
    for s_ in ("S1", "S2"):                                               # two a week, so S3 is not bought
        o, h, l, c, _ = paths.after(s_, days[300], 100)
        want.append(proven.simulate_plan(o, h, l, c, .05, .2, 100)[0] - proven.COST)
    assert np.allclose(sorted(trades), sorted(want), atol=1e-4) and value.iloc[0] == 1.0
    assert abs(value.iloc[-1] - (1 + 0.25 * sum(want))) < 0.01
    o, h, l, c, full = paths.after("S1", days[300], 20)                   # bought at the next open, never the same day
    assert full and len(c) == 20 and abs(o[0] - px["S1"].iloc[301]) < 1e-3


def test_reasons_are_kept_for_shown_picks_only(tmp_path, monkeypatch):
    import json
    from datetime import date
    from scanner import pick_updates as pu
    monkeypatch.setattr(pu, "REASONS_FILE", tmp_path / "r.json")
    (tmp_path / "r.json").write_text(json.dumps({"2020-01-02-long-OLD": {"reason": "a"}, "2020-01-02-long-RUNS": {"reason": "b"}}))
    today = date.today().isoformat()
    n = pu.save_reasons({"steady": [{"symbol": "NEW", "reason": "c", "picked_on": today}]}, {"2020-01-02-long-RUNS"})
    assert n == 1 and set(json.loads((tmp_path / "r.json").read_text())) == {"2020-01-02-long-RUNS", f"{today}-steady-NEW"}


def test_one_company_one_listing(tmp_path, monkeypatch):
    """Toronto + New York, second share classes and Canadian receipts of US stocks are the same company; equal names alone are not enough."""
    from scanner import learning
    from scanner.universe import company_ids, main_listing
    rows = [("CNR.TO", "Canadian National Railway Company", 250), ("CNI", "Canadian National Railway Company Common Stock", 150),
            ("SHOP.TO", "Shopify Inc.", 300), ("SHOP", "Shopify Inc. - Class A Subordinate Voting Shares", 1500),
            ("GOOG", "Alphabet Inc. - Class C Capital Stock", 4000), ("GOOGL", "Alphabet Inc. - Class A Common Stock", 6000),
            ("RCI-B.TO", "Rogers Communications Inc.", 90), ("RCI", "Rogers Communication, Inc. Common Stock", 30),
            ("AAPL", "Apple Inc. - Common Stock", 9000), ("AAPL.TO", "Apple Inc. CDR (CAD Hedged)", 5),
            ("FBNC", "First Bancorp - Common Stock", 20), ("FBP", "First BanCorp. New Common Stock", 30),
            ("OWL", "Blue Owl Capital Inc. Class A Common Stock", 90), ("OBDC", "Blue Owl Capital Corporation Common Stock", 40), ("MSFT", "Microsoft Corporation - Common Stock", 8000)]
    sym, name, vol = zip(*rows)
    keep = main_listing(sym, name, vol)
    assert set(keep.index[~keep]) == {"CNI", "SHOP.TO", "GOOG", "RCI", "AAPL.TO"}
    assert company_ids(sym, name)["CNI"] == company_ids(sym, name)["CNR.TO"]
    assert main_listing(["A.TO", "A"], ["Same Co", "Same Co"], [138.0, 100.0]).sum() == 1              # a tie still leaves one
    monkeypatch.setattr(learning, "PICKS_FILE", tmp_path / "p.csv")
    pick = lambda s, n, d: {"id": f"{d}-steady-{s}", "date": d, "tab": "steady", "symbol": s, "name": n, "entry": 1.0, "target": 1.05, "stop": 0.8}  # noqa: E731
    learning.record_picks([pick("CNR.TO", "Canadian National Railway Company", "2027-01-04")])
    h = learning.record_picks([pick("CNI", "Canadian National Railway Co", "2027-01-05"), pick("KO", "Coca-Cola Company", "2027-01-05")])
    assert list(h.symbol) == ["CNR.TO", "KO"]                                                            # the same company is still running


def test_missing_evening_prices_are_rebuilt(monkeypatch):
    """After 8 pm Yahoo lists the finished day without prices: the day is rebuilt from half-hour bars, never silently skipped."""
    import yfinance
    from scanner import prices
    days = pd.DatetimeIndex([pd.Timestamp.utcnow().tz_localize(None).normalize() - pd.Timedelta(days=k) for k in (2, 1)])
    calls = []

    def fake(batch, interval="1d", **k):
        calls.append((interval, list(batch)))
        if interval == "30m":
            t = pd.date_range(days[1] + pd.Timedelta(hours=9.5), periods=3, freq="30min", tz="America/New_York")
            one = {"Open": [10.0, 11.0, 12.0], "High": [11.0, 12.5, 12.2], "Low": [9.5, 10.5, 11.0], "Close": [11.0, 12.0, 11.5], "Volume": [5, 5, 5]}
            return pd.concat({s: pd.DataFrame(one, index=t) for s in batch if s != "HALT"}, axis=1)
        nan = float("nan")
        bar = lambda last, v: pd.DataFrame({c: [9.0, last] for c in ("Open", "High", "Low", "Close", "Adj Close")} | {"Volume": [100, v], "Stock Splits": [0, 0]}, index=days)  # noqa: E731
        return pd.concat({s: bar(nan if s in ("US", "HALT", "^VIX") else 8.0, 0 if s == "^VIX" else 777) for s in batch}, axis=1)
    monkeypatch.setattr(yfinance, "download", fake)
    monkeypatch.setattr(prices, "NO_CLOSE", {})
    d = prices._download(["US", "RY.TO", "HALT", "^VIX"], period="5d", pause=0, auto_adjust=False).set_index(["symbol", "date"])
    last = d.loc[("US", days[1])]
    assert (last.Open, last.High, last.Low, last.Close, last.Volume, last["Adj Close"]) == (10.0, 12.5, 9.5, 11.5, 777, 11.5)
    assert d.loc[("^VIX", days[1])].Close == 11.5 and d.loc[("RY.TO", days[1])].Close == 8.0 and ("HALT", days[1]) not in d.index
    assert calls[1] == ("30m", ["HALT", "US", "^VIX"])
    monkeypatch.setattr(prices, "NO_CLOSE", {})
    prices._download(["RY.TO", "AB.TO"], period="5d", pause=0)
    assert len(calls) == 3                                                       # nothing missing: no extra requests


def test_leaders_are_held_while_the_uptrend_lasts(tmp_path, monkeypatch):
    """Bought at the next open, sold at the open after the first week that closes below the 200-day average; the tracker and the
    10-year test give the same result."""
    from scanner import learning, learn10 as L, proven
    monkeypatch.setattr(learning, "PICKS_FILE", tmp_path / "picks.csv")
    days = pd.bdate_range("2025-01-06", periods=420)
    up = np.r_[np.linspace(50, 100, 300), np.linspace(100, 180, 60), np.linspace(178, 90, 60)]
    close = pd.DataFrame({"UP": up, "SPY": np.linspace(100, 130, 420)}, index=days)
    opens = close.shift(1).fillna(close.iloc[0]) * 1.001
    day = days[310]
    pick = {"id": "x", "date": str(day.date()), "tab": "leaders", "symbol": "UP", "name": "Up Inc", "entry": close.UP[day], "target": None, "stop": 80.0, "hold_days": None,
            "exit_rule": "trend", "scan_time": f"{day.date()} 20:00 ET", "strategy": "leaders", "horizon": "long"}

    def score(n):
        learning.PICKS_FILE.unlink(missing_ok=True)
        learning.record_picks([pick])
        p = {"Open": opens[:n], "High": close[:n] + 1, "Low": close[:n] - 1, "Close": close[:n], "Volume": close[:n] * 0 + 1e6}
        return learning.evaluate_open(p).iloc[0]
    r = score(400)
    line = close.UP.rolling(200).mean()
    assert r.status == "open" and r.fill_price == round(opens.UP.iloc[311], 4) and abs(r.stop_now - line.iloc[399]) < 1e-3 and pd.isna(r.target)
    r = score(420)
    fri = [d for d in days[311:] if d.weekday() == 4 and close.UP[d] < line[d]][0]
    out = days[days.get_loc(fri) + 1]
    assert r.status == "sold" and r.exit_date == str(out.date()) and r.return_pct == round(100 * (opens.UP[out] / opens.UP.iloc[311] - 1), 2)
    paths = L.Paths()
    paths.add("US", {"Open": opens, "High": close + 1, "Low": close - 1, "Close": close})
    paths.finish()
    ret, held, st = L.plan_rule(paths, proven.PLANS["leaders"])("UP", day)
    assert st == "sold" and held == r.days_held and abs(100 * ret - r.return_pct) < 0.01
    assert learning.track_record(pd.DataFrame([r]))["n_closed"] == 1 and learning.site_picks(pd.DataFrame([r]))[0]["target"] is None


def test_week_ends_know_holidays():
    from datetime import date
    from scanner.guard import more_trading_this_week
    from scanner.proven import week_ends
    assert not more_trading_this_week(date(2026, 12, 31), False)                       # Friday Jan 1 is a holiday: Thursday closes the week
    assert more_trading_this_week(date(2026, 12, 30), False) and not more_trading_this_week(date(2027, 1, 8), True)
    d = pd.DatetimeIndex(["2026-12-29", "2026-12-30", "2026-12-31", "2027-01-04", "2027-01-05"])
    assert list(week_ends(d, True)) == [False, False, True, False, False] and list(week_ends(d[:3], False)) == [False, False, True]
