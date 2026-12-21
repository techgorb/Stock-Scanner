"""Five-year market history: check the written history against real prices and turn it into lessons.

1. Events (history_data.EVENTS): did the proxy really move the expected way on that date? What happened after
   (bounced, kept falling, rose then reversed...) and how long did recovery take? Sector/stock reactions too.
2. Stock stories (history_data.CASES): the real path (peak, trough, total), the measured technical picture at the
   start and at the turning point (RSI, distance from 200-day average, 3-month run, volume), and what came next.
3. Playbooks per event type and per stock pattern, built only from entries the prices confirmed.
4. Rules (history_data.RULES): each one is tested on 5+ years of hundreds of liquid stocks. Only rules that held
   up in most years nudge the scanner's ranking (small, capped effect) and are quoted in pick reasons.

Writes data/market_history.json. Prices are cached in .cache for a week."""
from __future__ import annotations

import json
import logging
import time
from datetime import date

import numpy as np
import pandas as pd

from .config import CACHE_DIR, DATA_DIR
from .history_data import CASES, EVENTS, RULES

log = logging.getLogger(__name__)
OUT = DATA_DIR / "market_history.json"
PX_CACHE = CACHE_DIR / "history_prices.parquet"
START = "2020-01-01"
SECTOR_ETFS = ["XLK", "XLE", "XLF", "XLV", "XLY", "XLP", "XLI", "XLU", "XLB", "XLRE", "XLC", "SOXX", "IGV", "KRE", "IWM", "QQQ"]


def _symbols_needed() -> list[str]:
    s = {"SPY", "QQQ", "^VIX", "XIU.TO"} | set(SECTOR_ETFS)
    for e in EVENTS:
        s |= {e["proxy"], *e.get("hit", []), *e.get("helped", [])}
    s |= {c["symbol"] for c in CASES}
    return sorted(s)


def load_prices(extra: list[str] | None = None, max_age_days: float = 7) -> dict[str, pd.DataFrame]:
    from .prices import _download, to_panel
    want = sorted(set(_symbols_needed()) | set(extra or []))
    long = None
    if PX_CACHE.exists() and time.time() - PX_CACHE.stat().st_mtime < max_age_days * 86400:
        long = pd.read_parquet(PX_CACHE)
        have = set(long.symbol.unique())
        missing = [s for s in want if s not in have]
        if len(missing) > 0.2 * len(want):          # the list grew a lot: download only the new names
            add = _download(missing, start=START, chunk=100)
            long = pd.concat([long, add], ignore_index=True)
            long.to_parquet(PX_CACHE, index=False)
    if long is None:
        log.info("History: downloading prices since %s for %d symbols", START, len(want))
        long = _download(want, start=START, chunk=100)
        if long.empty:
            return {}
        long.to_parquet(PX_CACHE, index=False)
    return to_panel(long[long.symbol.isin(want)])


# ------------------------------------------------------------------ events
def _typical_move(s: pd.Series, i: int) -> float:
    r = s.pct_change().iloc[max(1, i - 250):i].abs()
    return float(r.median()) if len(r.dropna()) > 20 else 0.01


def _two_day(C: pd.DataFrame, sym: str, d: pd.Timestamp) -> float | None:
    if sym not in C:
        return None
    s = C[sym].dropna()
    i = s.index.searchsorted(d)
    if i < 1 or i + 1 >= len(s) or (s.index[i] - d).days > 5:
        return None
    return float(s.iloc[i + 1] / s.iloc[i - 1] - 1)


def check_event(e: dict, C: pd.DataFrame) -> dict:
    out = {k: (v if k != "global_" else None) for k, v in e.items() if k != "global_"}
    out["global"] = e.get("global_")
    p = e["proxy"]
    if p not in C or C[p].dropna().empty:
        return {**out, "check": "no price data", "confirmed": False}
    s = C[p].dropna()
    d = pd.Timestamp(e["date"])
    i0 = int(s.index.searchsorted(d))
    if i0 < 1 or i0 >= len(s) - 1 or (s.index[i0] - d).days > 5:
        return {**out, "check": "no price data for that date", "confirmed": False}
    sgn = 1 if e["expect"] == "up" else -1
    base = float(s.iloc[i0 - 1])
    r0 = float(s.iloc[i0] / base - 1)
    r1 = float(s.iloc[i0 + 1] / s.iloc[i0] - 1)
    r2 = float(s.iloc[i0 + 1] / base - 1)
    cands = [(r0, i0), (r1, i0 + 1), (r2, i0 + 1)]
    move, iE = max(cands, key=lambda x: sgn * x[0])
    typ = _typical_move(s, i0)
    if sgn * move >= 1.5 * typ and sgn * move >= 0.008:
        check = "confirmed"
    elif sgn * move > 0:
        check = "weak"
    else:
        check = "not confirmed"
    after = {}
    for n in (5, 20, 60):
        if iE + n < len(s):
            after[f"after{n}_pct"] = round(float(s.iloc[iE + n] / s.iloc[iE] - 1) * 100, 1)
    path = s.iloc[iE:iE + 61]
    # recovery / give-back measured against the close before the event
    if sgn < 0:
        back = np.where(path.values[1:] >= base)[0]
        rec = int(back[0]) + 1 if len(back) else None
        if rec is not None and rec <= 20:
            pattern = "fell, then bounced back within a month"
        elif rec is not None:
            pattern = "fell, recovered within 3 months"
        else:
            pattern = "fell and stayed down for 3+ months"
        extra = {"days_to_recover": rec, "worst_after_pct": round(float(path.min() / base - 1) * 100, 1)}
    else:
        back = np.where(path.values[1:] <= base)[0]
        give = int(back[0]) + 1 if len(back) else None
        r60 = float(path.iloc[-1] / base - 1) if len(path) > 1 else 0.0
        if give is not None and give <= 20:
            pattern = "rose, then fully reversed within a month"
        elif r60 > move:
            pattern = "rose and kept rising"
        elif give is not None:
            pattern = "rose, then reversed within 3 months"
        else:
            pattern = "rose, then partly faded"
        extra = {"days_to_give_back": give, "best_after_pct": round(float(path.max() / base - 1) * 100, 1)}
    spy_day = _two_day(C, "SPY", d)
    reactions = []
    for grp, sg in (("hit", -1), ("helped", 1)):
        for sym in e.get(grp, []):
            r = _two_day(C, sym, d)
            if r is None:
                continue
            rel = r - (spy_day or 0) if sym != "SPY" else r
            reactions.append({"symbol": sym, "group": grp, "move_pct": round(r * 100, 1),
                              "vs_market_pct": round(rel * 100, 1), "as_expected": bool(sg * (rel if sym != "SPY" else r) > 0)})
    return {**out, "scope": scope_of(e), "check": check, "confirmed": check != "not confirmed", "trade_date": str(s.index[iE].date()),
            "move_pct": round(move * 100, 2), "typical_day_pct": round(typ * 100, 2), "pattern_measured": pattern,
            **after, **extra, "market_2day_pct": None if spy_day is None else round(spy_day * 100, 1), "reactions": reactions}


# ------------------------------------------------------------------ stock stories
TECH = {"rsi14": "RSI", "dist_sma200": "vs 200-day avg", "ret63": "3-month change", "vol_surge": "volume vs normal",
        "dist_52w_high": "vs 52-week high"}


def _tech_at(F: dict, sym: str, d: pd.Timestamp) -> dict:
    out = {}
    for k in TECH:
        fr = F.get(k)
        if fr is None or sym not in fr:
            continue
        s = fr[sym].loc[:d].dropna()
        if len(s):
            v = float(s.iloc[-1])
            out[k] = round(v, 1) if k in ("rsi14", "vol_surge") else round(v * 100, 1)
    return out


def classify_path(s: pd.Series) -> tuple[str, dict]:
    s = s.dropna()
    a, z = float(s.iloc[0]), float(s.iloc[-1])
    hi, lo = float(s.max()), float(s.min())
    ip, it = s.values.argmax(), s.values.argmin()
    up, dd = hi / a - 1, z / hi - 1
    down, reb = lo / a - 1, z / lo - 1
    total = z / a - 1
    if up >= 0.3 and dd <= -0.25 and ip < len(s) - 1:
        pat = "rose then reversed"
    elif down <= -0.2 and reb >= 0.25 and it < len(s) - 1 and (total > -0.4 or reb >= 0.5):
        pat = "fell then bounced"
    elif total >= 0.2:
        pat = "rose and kept rising"
    elif total <= -0.2:
        pat = "fell and kept falling"
    else:
        pat = "mostly sideways"
    return pat, {"total_pct": round(total * 100, 1), "peak_gain_pct": round(up * 100, 1), "from_peak_pct": round(dd * 100, 1),
                 "worst_pct": round(down * 100, 1), "from_low_pct": round(reb * 100, 1),
                 "peak_date": str(s.index[ip].date()), "low_date": str(s.index[it].date())}


def check_case(c: dict, C: pd.DataFrame, F: dict) -> dict:
    out = {k: v for k, v in c.items() if k != "global_"}
    out["global"] = c.get("global_")
    sym = c["symbol"]
    if sym not in C or C[sym].dropna().empty:
        return {**out, "check": "no price data", "confirmed": False}
    s = C[sym].dropna()
    w = s.loc[pd.Timestamp(c["start"]):pd.Timestamp(c["end"])]
    if len(w) < 10:
        return {**out, "check": "no price data for that period", "confirmed": False}
    pat, m = classify_path(w)
    exp = c["pattern"]
    if pat == exp:
        check = "confirmed"
    elif (exp.startswith("rose") and m["peak_gain_pct"] >= 20) or (exp.startswith("fell") and m["worst_pct"] <= -20):
        check = "partly"
    else:
        check = "not confirmed"
    turn = pd.Timestamp(m["peak_date"] if exp == "rose then reversed" else m["low_date"] if exp == "fell then bounced" else c["start"])
    nxt = s.loc[pd.Timestamp(c["end"]):]
    after = round(float(nxt.iloc[min(60, len(nxt) - 1)] / nxt.iloc[0] - 1) * 100, 1) if len(nxt) > 20 else None
    return {**out, "check": check, "confirmed": check != "not confirmed", "pattern_measured": pat, **m,
            "tech_start": _tech_at(F, sym, pd.Timestamp(c["start"])), "tech_turn": _tech_at(F, sym, turn),
            "turn_date": str(turn.date()), "after_end_60d_pct": after}


# ------------------------------------------------------------------ playbooks
MARKET_PROXIES = {"SPY", "QQQ", "IWM", "XIU.TO", "EWU", "EWJ", "EWC", "KWEB", "FXI", "USO", "GLD", "SLV", "TLT"} | set(SECTOR_ETFS)


def scope_of(e: dict) -> str:
    return "market" if e["proxy"] in MARKET_PROXIES else "single stock"


def playbooks(events: list[dict]) -> list[dict]:
    out = []
    ok = [e for e in events if e.get("check") == "confirmed"]
    for t, sc in sorted({(e["type"], scope_of(e)) for e in ok}):
        g = [e for e in ok if e["type"] == t and scope_of(e) == sc]
        down = [e for e in g if e["expect"] == "down"]
        up = [e for e in g if e["expect"] == "up"]
        row = {"type": t, "scope": sc, "n": len(g), "n_down": len(down), "n_up": len(up)}
        if down:
            rec = [e.get("days_to_recover") for e in down]
            fast = sum(1 for r in rec if r is not None and r <= 20)
            row.update({"down_median_move_pct": round(float(np.median([e["move_pct"] for e in down])), 1),
                        "down_bounced_1m_pct": round(100 * fast / len(down)),
                        "down_stayed_down_3m_pct": round(100 * sum(1 for r in rec if r is None) / len(down)),
                        "down_median_days_to_recover": (int(np.median([r for r in rec if r is not None]))
                                                        if any(r is not None for r in rec) else None),
                        "down_after60_median_pct": (round(float(np.median([e["after60_pct"] for e in down if "after60_pct" in e])), 1)
                                                    if any("after60_pct" in e for e in down) else None)})
        if up:
            rev = [e.get("days_to_give_back") for e in up]
            row.update({"up_median_move_pct": round(float(np.median([e["move_pct"] for e in up])), 1),
                        "up_reversed_1m_pct": round(100 * sum(1 for r in rev if r is not None and r <= 20) / len(up)),
                        "up_after60_median_pct": (round(float(np.median([e["after60_pct"] for e in up if "after60_pct" in e])), 1)
                                                  if any("after60_pct" in e for e in up) else None)})
        row["summary"] = _pb_text(row)
        out.append(row)
    return sorted(out, key=lambda r: -r["n"])


def _pb_text(r: dict) -> str:
    parts = []
    if r.get("n_down"):
        t = f"{r['n_down']} {'sell-off day(s)' if r.get('scope') == 'market' else 'big drop(s)'}, median {r['down_median_move_pct']}%: {r['down_bounced_1m_pct']}% were fully recovered within a month"
        if r.get("down_median_days_to_recover") is not None:
            t += f" (median {r['down_median_days_to_recover']} trading days to recover)"
        if r.get("down_stayed_down_3m_pct"):
            t += f", {r['down_stayed_down_3m_pct']}% were still below the pre-event price 3 months later"
        parts.append(t)
    if r.get("n_up"):
        parts.append(f"{r['n_up']} jump(s), median +{r['up_median_move_pct']}%: {r['up_reversed_1m_pct']}% were fully given back within a month")
    return "; ".join(parts) + "."


def pattern_lessons(cases: list[dict]) -> list[dict]:
    """What the technical picture looked like at the turning points, measured from prices."""
    out = []
    ok = [c for c in cases if c.get("confirmed") and c.get("tech_turn")]
    for pat, where in (("rose then reversed", "at the peak"), ("fell then bounced", "at the low"),
                       ("rose and kept rising", "at the start"), ("fell and kept falling", "at the start")):
        g = [c for c in ok if c["pattern"] == pat]
        if len(g) < 2:
            continue
        row = {"pattern": pat, "where": where, "n": len(g), "examples": [c["symbol"] for c in g][:8]}
        for k in TECH:
            v = [c["tech_turn"][k] for c in g if k in c["tech_turn"]]
            if v:
                row[k] = round(float(np.median(v)), 1)
        nxt = [c["after_end_60d_pct"] for c in g if c.get("after_end_60d_pct") is not None]
        row["next_60d_median_pct"] = round(float(np.median(nxt)), 1) if nxt else None
        row["text"] = _pl_text(row)
        out.append(row)
    return out


def _pl_text(r):
    bits = []
    if "rsi14" in r:
        bits.append(f"RSI {r['rsi14']:.0f}")
    if "dist_sma200" in r:
        bits.append(f"{r['dist_sma200']:+.0f}% vs the 200-day average")
    if "ret63" in r:
        bits.append(f"{r['ret63']:+.0f}% over the prior 3 months")
    if "dist_52w_high" in r:
        bits.append(f"{r['dist_52w_high']:+.0f}% from the 52-week high")
    return f"Stocks that {r['pattern']} ({r['n']} cases) typically showed, {r['where']}: " + ", ".join(bits) + "."


# ------------------------------------------------------------------ rules tested on 5+ years
def test_rules(F: dict, C: pd.DataFrame, symbols: list[str], step: int = 5) -> list[dict]:
    syms = [s for s in symbols if s in C.columns]
    if len(syms) < 50:
        return []
    need = {"ret63", "dist_sma200", "rsi14", "ret21", "slope200", "dist_52w_high", "rs63", "vol_surge", "ret5", "dollar_vol"}
    if not need <= set(F):
        return []
    idx = C.index
    dates = idx[260:len(idx) - 61:step]
    fwd60 = (C[syms].shift(-60) / C[syms] - 1)
    fwd20 = (C[syms].shift(-20) / C[syms] - 1)
    cols = {k: F[k][syms].loc[dates].stack() for k in need}
    df = pd.DataFrame(cols)
    df["fwd60"] = fwd60.loc[dates].stack()
    df["fwd20"] = fwd20.loc[dates].stack()
    df["close"] = C[syms].loc[dates].stack()
    df = df.dropna(subset=["fwd60", "ret63", "dist_sma200"])
    df = df[(df.dollar_vol > 3e6) & (df.close > 3)]
    if len(df) < 5000:
        return []
    d = df.index.get_level_values(0)
    df["x60"] = df.fwd60 - df.groupby(level=0).fwd60.transform("mean")
    df["x20"] = df.fwd20 - df.groupby(level=0).fwd20.transform("mean")
    df["year"] = d.year
    base_blow = float((df.fwd60 < -0.3).mean())
    out = []
    for r in RULES:
        try:
            m = r["cond"](df).fillna(False)
        except Exception as e:
            log.warning("rule %s failed: %s", r["key"], e)
            continue
        g = df[m]
        n = int(len(g))
        row = {"key": r["key"], "label": r["label"], "from_cases": r["from_cases"], "n": n}
        if n < 30:
            out.append({**row, "active": False, "verdict": "too few examples to judge"})
            continue
        mean60, mean20 = float(g.x60.mean()), float(g.x20.mean())
        by_year = g.groupby("year").x60.agg(["mean", "count"])
        by_year = by_year[by_year["count"] >= 10]
        same = int((np.sign(by_year["mean"]) == np.sign(mean60)).sum())
        consist = same / len(by_year) if len(by_year) else 0
        # The test pool holds only stocks that still trade today, which flatters "buy it" rules (the losers that
        # vanished are missing). So warnings (negative) need 75% of years to agree; boosts need 85% and stay small.
        if mean60 < 0:
            active = n >= 100 and len(by_year) >= 3 and consist >= 0.75 and mean60 <= -0.02
        else:
            active = n >= 300 and len(by_year) >= 4 and consist >= 0.85 and mean60 >= 0.02
        row.update({"excess_60d_pct": round(mean60 * 100, 1), "excess_20d_pct": round(mean20 * 100, 1),
                    "beat_market_pct": round(float((g.x60 > 0).mean()) * 100), "blowup_rate_pct": round(float((g.fwd60 < -0.3).mean()) * 100, 1),
                    "blowup_rate_all_pct": round(base_blow * 100, 1), "years_tested": int(len(by_year)), "years_same_direction": same,
                    "by_year": {str(y): round(float(v) * 100, 1) for y, v in by_year["mean"].items()},
                    "active": bool(active), "tilt": round(float(np.clip(mean60, -0.12, 0.03)), 3) if active else 0.0})
        direction = "beat" if mean60 > 0 else "lagged"
        risk = float((g.fwd60 < -0.3).mean())
        row["verdict"] = (f"Over 5 years these stocks {direction} the average stock by {abs(mean60) * 100:.1f}% over the next 60 days "
                          f"(same direction in {same} of {len(by_year)} years). "
                          + (f"{risk * 100:.0f}% of them fell 30%+ within 60 days (all stocks: {base_blow * 100:.0f}%). " if risk > 2 * base_blow and risk > 0.05 else "")
                          + ("Used in ranking." if active else "Not consistent enough to use in ranking - shown for information."))
        out.append(row)
    return out


def apply_rules(feat: pd.DataFrame, rules: list[dict]) -> tuple[pd.Series, dict]:
    """Multiplier for each candidate from the rules that passed the 5-year test, and the matching labels."""
    mult = pd.Series(1.0, index=feat.index)
    notes: dict[str, list[str]] = {}
    by_key = {r["key"]: r for r in rules or [] if "excess_60d_pct" in r}
    for spec in RULES:
        r = by_key.get(spec["key"])
        if not r:
            continue
        risky = (r.get("blowup_rate_pct") or 0) >= max(5.0, 2 * (r.get("blowup_rate_all_pct") or 0))
        if not r.get("active") and not risky:
            continue
        try:
            m = spec["cond"](feat).fillna(False).astype(bool)
        except Exception:
            continue
        if r.get("active"):
            mult[m] *= 1 + r["tilt"]
        name = spec["label"].split(":")[0].lower()
        for s in m[m].index:
            if r.get("active"):
                txt = ("history warns: " if r["tilt"] < 0 else "history favours: ") + name + \
                      f" - such stocks did {r['excess_60d_pct']:+.1f}% vs the average stock over 60 days in a 5-year test"
            else:
                txt = f"history caution: {name} - {r['blowup_rate_pct']:.0f}% of such stocks fell 30%+ within 60 days (all stocks: {r['blowup_rate_all_pct']:.0f}%)"
            notes.setdefault(s, []).append(txt)
    return mult.clip(0.85, 1.08), notes


# ------------------------------------------------------------------ main entry
def update(universe: list[str] | None = None, force: bool = False) -> dict:
    """Run the whole check (called from the full scan). universe = liquid stocks to test the rules on."""
    if OUT.exists() and not force:
        try:
            old = json.loads(OUT.read_text())
            n_uni = len(universe or [])
            if old.get("updated") == str(date.today()) and old.get("rules") and \
                    (old.get("stats") or {}).get("rule_universe", 0) >= 0.8 * min(n_uni, 1000):
                return old
        except ValueError:
            pass
    from .indicators import compute_frames
    panel = load_prices(universe)
    if not panel:
        log.warning("History: no prices")
        return {}
    C = panel["Close"]
    F = compute_frames(panel, C["SPY"] if "SPY" in C else None)
    events = [check_event(e, C) for e in EVENTS]
    cases = [check_case(c, C, F) for c in CASES]
    rules = test_rules(F, C, universe or [])
    res = {
        "updated": str(date.today()),
        "source": "Events and stock stories written from the assistant's knowledge (2021 - early 2026); every one is checked "
                  "against real prices here. Rules are tested on 5+ years of daily prices for the most-traded stocks "
                  "(note: only stocks that still trade are included, which flatters rules that buy beaten-down stocks).",
        "stats": {"events": len(events), "events_confirmed": sum(e.get("check") == "confirmed" for e in events),
                  "events_weak": sum(e.get("check") == "weak" for e in events),
                  "events_not_confirmed": sum(e.get("check") in ("not confirmed",) for e in events),
                  "events_no_data": sum(str(e.get("check", "")).startswith("no price") for e in events),
                  "cases": len(cases), "cases_confirmed": sum(c.get("check") == "confirmed" for c in cases),
                  "cases_partly": sum(c.get("check") == "partly" for c in cases),
                  "cases_not_confirmed": sum(c.get("check") == "not confirmed" for c in cases),
                  "rules_tested": sum(1 for r in rules if "excess_60d_pct" in r), "rules_active": sum(1 for r in rules if r.get("active")),
                  "rule_universe": len([s for s in (universe or []) if s in C.columns])},
        "playbooks": playbooks(events),
        "pattern_lessons": pattern_lessons(cases),
        "rules": rules,
        "events": sorted(events, key=lambda e: e["date"], reverse=True),
        "cases": cases,
    }
    OUT.write_text(json.dumps(res, indent=1, default=lambda o: None if isinstance(o, float) and np.isnan(o) else str(o)))
    log.info("History: %d/%d events confirmed, %d/%d stories confirmed, %d/%d rules active",
             res["stats"]["events_confirmed"], len(events), res["stats"]["cases_confirmed"], len(cases),
             res["stats"]["rules_active"], res["stats"]["rules_tested"])
    return res


def load() -> dict:
    try:
        return json.loads(OUT.read_text())
    except (OSError, ValueError):
        return {}


def lookup(symbol: str, res: dict | None = None) -> dict:
    """History entries about one stock (for the stock page / single-ticker analysis)."""
    res = res or load()
    sym = symbol.upper()
    base = sym.split(".")[0]
    cases = [c for c in res.get("cases", []) if c["symbol"] in (sym, base) and c.get("check") != "not confirmed"]
    events = [{k: e.get(k) for k in ("date", "title", "type", "lesson", "move_pct", "pattern_measured", "check")}
              | {"stock_move_pct": next((r["move_pct"] for r in e.get("reactions", []) if r["symbol"] in (sym, base)),
                                        e.get("move_pct") if e["proxy"] in (sym, base) else None)}
              for e in res.get("events", [])
              if (sym in {e["proxy"], *e.get("hit", []), *e.get("helped", [])} or base in {e["proxy"], *e.get("hit", []), *e.get("helped", [])})
              and e.get("check") != "not confirmed"]
    return {"cases": cases, "events": events}
