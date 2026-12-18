"""Strategy ensemble. Each strategy returns a 0..1 signal per symbol from a feature table.

The same functions run on live data (technical + fundamental + event columns) and in the historical
backtest (technical columns only; missing columns are treated as neutral)."""
from __future__ import annotations

import numpy as np
import pandas as pd

STRATEGIES = {
    "momentum_breakout": {"label": "Momentum breakout", "horizons": ["short"]},
    "post_earnings_drift": {"label": "Post-earnings drift", "horizons": ["short", "medium"]},
    "oversold_bounce": {"label": "Oversold quality bounce", "horizons": ["short"]},
    "momentum_12_1": {"label": "12-1 month momentum", "horizons": ["medium"]},
    "revisions_insider": {"label": "Estimate revisions + insider buying", "horizons": ["medium"]},
    "quality_value": {"label": "Quality + value", "horizons": ["long"]},
    "low_vol_defensive": {"label": "Low-volatility defensive", "horizons": ["long"]},
}
FACTOR_GROUPS = ["technical", "fundamental", "sentiment", "smart_money"]


def lin(x, lo, hi):
    """Linear 0..1 scaling, NaN -> 0.5 (neutral)."""
    x = pd.to_numeric(x, errors="coerce")
    return ((x - lo) / (hi - lo)).clip(0, 1).fillna(0.5)


def col(df: pd.DataFrame, name: str, default=np.nan) -> pd.Series:
    return pd.to_numeric(df[name], errors="coerce") if name in df else pd.Series(default, index=df.index, dtype=float)


def pct_rank(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s, errors="coerce").rank(pct=True).fillna(0.5)


# ------------------------------------------------------------------------- strategy signals
def strategy_signals(df: pd.DataFrame) -> pd.DataFrame:
    s = pd.DataFrame(index=df.index)
    trend_ok = (col(df, "dist_sma50") > 0) & (col(df, "dist_sma200") > 0)
    rsi = col(df, "rsi14")

    # 1. Momentum breakout (short)
    brk = np.maximum(col(df, "breakout55", 0), 0.7 * col(df, "breakout20", 0))
    s["momentum_breakout"] = (brk * (0.35 + 0.2 * lin(col(df, "adx"), 15, 35) + 0.15 * lin(col(df, "vol_surge"), 1.2, 3)
                                     + 0.15 * lin(col(df, "rs63"), 0, 0.25) + 0.15 * ((rsi > 55) & (rsi < 78)))
                              * trend_ok)

    # 2. Post-earnings drift: big gap on heavy volume in last ~10 days that held, plus positive surprise
    gap = col(df, "gap10", 0)
    held = col(df, "gap_held", 0)
    surprise = col(df, "last_surprise")
    # a real post-earnings move needs an earnings report: full credit when one is confirmed in the last
    # ~3 weeks, half credit when we know there was none, 0.7 when unknown (e.g. no data for Canada)
    rep = col(df, "reported_recently")
    earn_ok = rep.map(lambda x: 1.0 if x == 1 else (0.5 if x == 0 else 0.7))
    s["post_earnings_drift"] = ((gap > 0.04) * held * (0.5 + 0.25 * lin(gap, 0.04, 0.15) + 0.25 * lin(surprise, 0, 0.15))
                                * (col(df, "dist_sma50") > -0.02) * earn_ok)

    # 3. Oversold quality bounce (short): pullback inside long-term uptrend
    oversold = np.maximum(lin(35 - rsi, 0, 15), lin(10 - col(df, "rsi2"), 0, 8))
    quality = lin(col(df, "piotroski"), 4, 8)
    s["oversold_bounce"] = oversold * (col(df, "dist_sma200") > 0) * (col(df, "slope200") > 0) * (0.6 + 0.4 * quality)

    # 4. 12-1 momentum (medium)
    mom = col(df, "mom_12_1")
    s["momentum_12_1"] = (pct_rank(mom) * (mom > 0.10) * trend_ok * (0.7 + 0.3 * (1 - lin(col(df, "vol60"), 0.25, 0.9))))

    # 5. Estimate revisions + insider buying (medium)
    rev = col(df, "eps_rev_30d")
    ins = col(df, "insider_buys", 0)
    recchg = col(df, "rec_change", 0)
    s["revisions_insider"] = ((0.45 * lin(rev, 0, 0.05) * rev.notna() + 0.35 * lin(ins, 0, 3) + 0.2 * lin(recchg, 0, 0.1))
                              * (col(df, "dist_sma200") > -0.05) * ((rev > 0) | (ins > 0)))

    # 6. Quality + value (long)
    val = 1 - pct_rank(col(df, "pe_rel_sector"))      # cheaper vs sector = better
    q = (0.35 * lin(col(df, "piotroski"), 4, 9) + 0.2 * lin(col(df, "roe"), 0.05, 0.25) +
         0.15 * lin(col(df, "altman_z"), 1.8, 4) + 0.15 * (col(df, "fcf") > 0) + 0.15 * lin(col(df, "net_margin"), 0, 0.2))
    has_f = col(df, "piotroski").notna() | col(df, "roe").notna()
    s["quality_value"] = (0.55 * q + 0.45 * val) * has_f * (col(df, "dist_sma200") > -0.1) * (col(df, "pe") > 0).where(col(df, "pe").notna(), True)

    # 7. Low-volatility defensive (long; favoured in bear / high-VIX)
    lowvol = 1 - pct_rank(col(df, "vol60"))
    s["low_vol_defensive"] = (lowvol * (col(df, "dist_sma200") > -0.03) * (0.75 + 0.25 * lin(col(df, "div_yield"), 0, 0.04))
                              * (col(df, "beta_mkt").fillna(0.8) < 1.0))
    return s.fillna(0).clip(0, 1)


# ------------------------------------------------------------------------- factor group scores
def factor_scores(df: pd.DataFrame) -> pd.DataFrame:
    f = pd.DataFrame(index=df.index)
    f["technical"] = (0.2 * lin(col(df, "dist_sma200"), -0.1, 0.25) + 0.15 * lin(col(df, "adx"), 15, 35) * (col(df, "di_diff") > 0)
                      + 0.15 * pct_rank(col(df, "rs63")) + 0.1 * lin(col(df, "macd_hist"), -0.01, 0.01)
                      + 0.1 * lin(col(df, "obv_slope"), -0.3, 0.5) + 0.1 * lin(col(df, "dist_52w_high"), -0.3, 0)
                      + 0.1 * (1 - lin(abs(col(df, "rsi14") - 60), 0, 30)) + 0.1 * pct_rank(col(df, "rs21")))
    fund_parts = [
        (0.2, lin(col(df, "piotroski"), 3, 9)), (0.12, lin(col(df, "altman_z"), 1.8, 4)),
        (0.12, lin(col(df, "rev_growth"), -0.05, 0.3)), (0.1, lin(col(df, "eps_growth"), -0.1, 0.4)),
        (0.1, lin(col(df, "roe"), 0, 0.3)), (0.08, lin(col(df, "net_margin"), -0.05, 0.25)),
        (0.08, 1 - lin(col(df, "debt_to_equity"), 0.3, 2.5)), (0.1, 1 - pct_rank(col(df, "pe_rel_sector"))),
        (0.1, lin(col(df, "analyst_upside"), 0, 0.3)),
    ]
    f["fundamental"] = sum(w * x for w, x in fund_parts)
    f["sentiment"] = (0.35 * lin(col(df, "sentiment"), -0.5, 0.5) + 0.25 * lin(col(df, "last_surprise"), -0.1, 0.15)
                      + 0.2 * lin(-col(df, "short_vol_trend"), -0.1, 0.1) + 0.2 * lin(-col(df, "put_call_vol"), -1.5, -0.5))
    f["smart_money"] = (0.25 * lin(col(df, "inst_holder_change"), -0.05, 0.1) + 0.1 * lin(col(df, "mf_holder_change"), -0.05, 0.1)
                        + 0.25 * lin(col(df, "insider_buys"), 0, 3) + 0.15 * col(df, "accum_footprint", 0)
                        + 0.1 * lin(col(df, "ad_slope"), -0.3, 0.5) + 0.15 * lin(col(df, "etf_flow"), -0.05, 0.08))
    return f.clip(0, 1)


def reasons(row: pd.Series, strategy: str) -> str:
    """Short plain-English justification from the strongest evidence."""
    out = []
    g = lambda k: row.get(k) if pd.notna(row.get(k, np.nan)) else None  # noqa: E731
    if strategy == "momentum_breakout":
        out.append(f"Breaking out to a {'55' if g('breakout55') else '20'}-day high on {g('vol_surge') or 0:.1f}x normal volume")
    elif strategy == "post_earnings_drift":
        out.append(f"Gapped up {100 * (g('gap10') or 0):.0f}% on heavy volume recently and is holding the gain"
                   + (" after its earnings report" if g("reported_recently") == 1 else " (no earnings report confirmed: news-driven jump)" if g("reported_recently") == 0 else ""))
        if g("last_surprise"):
            out.append(f"last earnings surprise {100 * g('last_surprise'):+.0f}%")
    elif strategy == "oversold_bounce":
        out.append(f"Short-term oversold (RSI {g('rsi14') or 0:.0f}) inside a rising long-term uptrend")
    elif strategy == "momentum_12_1":
        out.append(f"Strong 12-month momentum ({100 * (g('mom_12_1') or 0):+.0f}% excl. last month)")
    elif strategy == "revisions_insider":
        if g("eps_rev_30d") and g("eps_rev_30d") > 0:
            out.append(f"analysts raised EPS estimates {100 * g('eps_rev_30d'):+.1f}% in 30 days")
        if g("insider_buys"):
            out.append(f"{int(g('insider_buys'))} insider(s) bought shares in the last 90 days")
    elif strategy == "quality_value":
        out.append("High-quality business at a reasonable price")
    elif strategy == "low_vol_defensive":
        out.append(f"Low-volatility defensive name ({100 * (g('vol60') or 0):.0f}% annual vol)")
    if g("dist_sma200") is not None and g("dist_sma50") is not None and g("dist_sma200") > 0 and g("dist_sma50") > 0:
        out.append("uptrend (above 50- and 200-day averages)")
    if (g("rs63") or 0) > 0.08:
        out.append(f"outperforming the market by {100 * g('rs63'):.0f}% over 3 months")
    if g("piotroski") is not None and g("piotroski") >= 7:
        out.append(f"Piotroski {g('piotroski'):.0f}/9")
    if (g("rev_growth") or 0) > 0.15:
        out.append(f"revenue growth {100 * g('rev_growth'):.0f}%")
    if g("pe_rel_sector") is not None and g("pe_rel_sector") < 0.8 and (g("pe") or 0) > 0:
        out.append(f"P/E {g('pe'):.1f} is below sector peers")
    if (g("analyst_upside") or 0) > 0.15:
        out.append(f"analyst target {100 * g('analyst_upside'):.0f}% above price")
    if g("insider_recent_buy"):
        out.append("recent insider buying")
    if (g("inst_holder_change") or 0) > 0.03:
        out.append("institutions adding")
    if (g("etf_flow") or 0) > 0.03:
        out.append(f"fund inflows ({100 * g('etf_flow'):+.0f}% net assets beyond price change, ~1 month)")
    if g("accum_footprint"):
        out.append("quiet accumulation (volume rising while price is flat)")
    if (g("sentiment") or 0) > 0.3:
        out.append("positive news flow")
    txt = "; ".join(dict.fromkeys(out))
    return txt[:1].upper() + txt[1:] + "." if txt else ""
