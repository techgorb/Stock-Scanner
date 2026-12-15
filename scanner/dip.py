"""Dip & Reversal: separate market/sector/global-factor driven drops from company-specific ones,
check quality, and stage each candidate Watch -> Setting up -> Buy signal."""
from __future__ import annotations

import logging
from datetime import date

import numpy as np
import pandas as pd

from .breadth import FACTOR_SYMBOLS, SECTOR_TO_ETF

log = logging.getLogger(__name__)
COMPANY_SPECIFIC = {"earnings miss / weak guidance", "share offering / dilution", "lawsuit / investigation",
                    "regulatory / FDA setback", "management change", "short-seller report"}
FORCED = {"index deletion / rebalancing", "tax-loss selling"}


def _window_ret(series: pd.Series, start: pd.Timestamp) -> float:
    s = series.dropna()
    s0 = s.loc[:start]
    if s0.empty or s.empty:
        return np.nan
    return float(s.iloc[-1] / s0.iloc[-1] - 1)


def decompose(sym: str, row: pd.Series, close: pd.DataFrame, macro_px: pd.DataFrame) -> dict:
    """Split the drop since the 20-day high into market / sector / factor / company-specific parts."""
    c = close[sym].dropna().tail(21)
    if len(c) < 5:
        return {}
    hi_date = c.idxmax()
    total = float(c.iloc[-1] / c.loc[hi_date] - 1)
    mkt_sym = "XIU.TO" if sym.endswith((".TO", ".V")) else "SPY"
    mkt = _window_ret(close[mkt_sym], hi_date) if mkt_sym in close else _window_ret(macro_px.get("SPY", pd.Series(dtype=float)), hi_date)
    parts = {"market": (row.get("beta_mkt") if pd.notna(row.get("beta_mkt")) else 1.0) * (mkt if pd.notna(mkt) else 0)}
    sect_etf = SECTOR_TO_ETF.get(row.get("sector"))
    if sect_etf and sect_etf in close and pd.notna(row.get("beta_sector")):
        sret = _window_ret(close[sect_etf], hi_date)
        spy = _window_ret(close["SPY"], hi_date) if "SPY" in close else 0
        parts["sector"] = float(row["beta_sector"]) * ((sret or 0) - (spy or 0))
    fac_total = 0.0
    for k, s in FACTOR_SYMBOLS.items():
        b = row.get(f"beta_{k}")
        if s in macro_px and pd.notna(b):
            if k == "rates":
                ser = macro_px[s].dropna()
                chg = float(ser.iloc[-1] - ser.loc[:hi_date].iloc[-1]) / 10 if len(ser.loc[:hi_date]) else 0
            else:
                chg = _window_ret(macro_px[s], hi_date)
            fac_total += float(b) * (chg if pd.notna(chg) else 0)
    parts["global_factors"] = fac_total
    explained = sum(parts.values())
    resid = total - explained
    ext_share = float(np.clip(explained / total, 0, 1)) if total < -0.005 else 0.0
    return {"drop_total": total, "drop_market": parts["market"], "drop_sector": parts.get("sector", 0.0),
            "drop_factors": fac_total, "drop_company": resid, "external_share": ext_share,
            "drop_days": int((c.index > hi_date).sum())}


def analyze(feat: pd.DataFrame, close: pd.DataFrame, macro_px: pd.DataFrame, macro: dict) -> pd.DataFrame:
    """feat: merged feature table for pass-2 candidates. Returns dip candidates with stage + labels."""
    base = feat[(feat.drop_atr >= 2.0) & (feat.drawdown20 <= -0.06) & (feat.was_above200 > 0)].copy()
    if base.empty:
        return base
    rows = []
    vix_peaking = False
    vx = macro_px.get("^VIX", pd.Series(dtype=float)).dropna()
    if len(vx) > 6:
        vix_peaking = bool(vx.tail(6).max() > 20 and vx.iloc[-1] < 0.9 * vx.tail(6).max())
    month = date.today().month
    for sym, r in base.iterrows():
        d = decompose(sym, r, close, macro_px)
        if not d:
            continue
        causes = set(r.get("causes") or [])
        if month in (11, 12) and (r.get("ret252") or 0) < -0.2 and not (causes & COMPANY_SPECIFIC):
            causes.add("tax-loss selling")
        company_bad = bool(causes & COMPANY_SPECIFIC) or (d["external_share"] < 0.3 and d["drop_company"] < -0.08)
        forced = bool(causes & FORCED)
        if company_bad and not forced:
            label = "company-specific drop (avoid)"
        elif forced:
            label = "forced selling (strong candidate)"
        elif d["external_share"] >= 0.6:
            label = "mostly market/sector driven"
        else:
            label = "mixed"
        checks = {
            "no_estimate_cuts": not (pd.notna(r.get("eps_rev_30d")) and r["eps_rev_30d"] < -0.01),
            "healthy_fscore": (r.get("piotroski") or 5) >= 5,
            "healthy_zscore": not (pd.notna(r.get("altman_z")) and r["altman_z"] < 1.8),
            "was_above_200dma": True,
            "drop_2_3_atr": r.drop_atr >= 2.0,
            "rsi_below_30": (r.get("rsi_min5") or 50) < 30,
            "near_support": (r.get("dist_support") or 1) < 0.05,
            "insider_buying": bool(r.get("insider_recent_buy")) or (r.get("insider_buys") or 0) > 0,
        }
        setting = [k for k, v in {"capitulation volume": r.capitulation > 0, "bullish RSI divergence": r.bull_divergence > 0,
                                  "VIX peaking": vix_peaking}.items() if v]
        confirm = [k for k, v in {"reversal candle on volume": r.reversal_candle > 0, "higher low": r.higher_low > 0,
                                  "close above prior day high": r.close_gt_prev_high > 0,
                                  "reclaimed 5/10-day average": (r.reclaim_sma5 > 0) or (r.above_sma10 > 0),
                                  "relative strength turning up": (r.get("rs5_sector") or 0) > 0.01}.items() if v]
        if len(confirm) >= 3 and not company_bad:
            stage = "Buy signal"
        elif setting or len(confirm) >= 1:
            stage = "Setting up"
        else:
            stage = "Watch"
        q = sum(checks.values()) / len(checks)
        score = (0.35 * q + 0.25 * d["external_share"] + 0.2 * min(len(confirm) / 3, 1) + 0.1 * (len(setting) > 0)
                 + 0.1 * forced) * (0.3 if company_bad else 1.0)
        entry = float(r.close)
        stop = float(min(r.low10, r.close - 1.0 * r.atr) * 0.99)
        t1 = float(r.sma50) if pd.notna(r.sma50) and r.sma50 > entry else entry + 2 * r.atr
        t2 = float(r.pre_drop_level)
        rows.append({"symbol": sym, **d, "cause_label": label, "causes": sorted(causes), "checks": checks,
                     "quality_pass": round(q, 2), "setting_up": setting, "confirmations": confirm, "stage": stage,
                     "dip_score": round(float(score), 3), "entry": entry, "stop": stop, "target1": t1, "target2": t2,
                     "company_bad": company_bad})
    out = pd.DataFrame(rows).set_index("symbol") if rows else pd.DataFrame()
    return out


def panic_etfs(snap: pd.DataFrame, macro: dict) -> list[dict]:
    """Broad ETF opportunities when the whole market panics (VIX > 30 then falling, weak breadth)."""
    if not macro.get("panic_opportunity"):
        return []
    out = []
    for etf in ("SPY", "QQQ", "IWM", "XIU.TO", "VTI", "XLK", "XLF", "XLI", "XLY", "XLE"):
        if etf in snap.index:
            r = snap.loc[etf]
            out.append({"symbol": etf, "close": float(r.close), "drawdown20": float(r.drawdown20),
                        "rsi14": float(r.rsi14), "stop": float(r.low10 * 0.98), "target": float(r.sma50)})
    return out
