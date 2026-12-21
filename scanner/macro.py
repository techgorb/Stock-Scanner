"""Layer 1: global / macro risk, market regime, event calendar, overnight shocks."""
from __future__ import annotations

import io
import logging
import re
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from . import http
from .config import FRED_KEY
from .prices import fetch_series

log = logging.getLogger(__name__)

MACRO_SYMBOLS = {
    "SPY": "S&P 500 (SPY)", "QQQ": "Nasdaq 100 (QQQ)", "IWM": "Russell 2000 (IWM)", "^GSPTSE": "TSX Composite",
    "^VIX": "VIX", "^VIX3M": "VIX 3-month", "^VVIX": "VVIX",
    "^HSI": "Hang Seng", "000001.SS": "Shanghai Composite", "FXI": "China large-cap (FXI)", "^N225": "Nikkei 225",
    "^GDAXI": "DAX", "^FTSE": "FTSE 100", "^STOXX50E": "Euro Stoxx 50",
    "DX-Y.NYB": "US Dollar index", "CNY=X": "USD/CNY", "JPY=X": "USD/JPY", "CAD=X": "USD/CAD",
    "CL=F": "WTI crude", "GC=F": "Gold", "HG=F": "Copper", "NG=F": "Natural gas",
    "^TNX": "US 10y yield", "^IRX": "US 3m yield", "TLT": "20y Treasuries (TLT)", "HYG": "High yield bonds (HYG)",
}
FRED_SERIES = {"DGS10": "10y yield", "DGS2": "2y yield", "T10Y2Y": "10y-2y spread",
               "BAMLH0A0HYM2": "High-yield credit spread", "VIXCLS": "VIX close"}

# Fallback FOMC decision days (second day of each meeting). Scraped list is preferred.
FOMC_FALLBACK = ["2024-01-31", "2024-03-20", "2024-05-01", "2024-06-12", "2024-07-31", "2024-09-18", "2024-11-07", "2024-12-18",
                 "2025-01-29", "2025-03-19", "2025-05-07", "2025-06-18", "2025-07-30", "2025-09-17", "2025-10-29", "2025-12-10",
                 "2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29", "2026-09-16",
                 "2026-10-28", "2026-12-09"]


def fred(series: str) -> pd.Series:
    if FRED_KEY:
        js = http.get("https://api.stlouisfed.org/fred/series/observations",
                      {"series_id": series, "api_key": FRED_KEY, "file_type": "json",
                       "observation_start": (date.today() - timedelta(days=800)).isoformat()}, ttl=6 * 3600)
        if js and js.get("observations"):
            s = pd.Series({pd.Timestamp(o["date"]): o["value"] for o in js["observations"]})
            return pd.to_numeric(s, errors="coerce").dropna()
    txt = http.get("https://fred.stlouisfed.org/graph/fredgraph.csv", {"id": series, "cosd": (date.today() - timedelta(days=800)).isoformat()},
                   headers={"User-Agent": "python-requests/2 StockScanner"}, as_json=False, ttl=6 * 3600, timeout=45, retries=2)
    if not txt:
        return pd.Series(dtype=float)
    try:
        df = pd.read_csv(io.StringIO(txt))
        df.columns = ["date", "value"]
        s = pd.Series(pd.to_numeric(df["value"], errors="coerce").values, index=pd.to_datetime(df["date"]))
        return s.dropna().loc[str(date.today() - timedelta(days=800)):]
    except Exception:
        return pd.Series(dtype=float)


def gpr_index() -> dict | None:
    """Caldara-Iacoviello Geopolitical Risk index (daily), best effort."""
    raw = http.get("https://www.matteoiacoviello.com/gpr_files/data_gpr_daily_recent.xls", raw=True,
                   timeout=60, retries=1)
    if not raw:
        return None
    try:
        df = pd.read_excel(io.BytesIO(raw))
        col = [c for c in df.columns if str(c).upper() in ("GPRD", "GPRD_MA7")][0]
        s = df[col].dropna()
        return {"value": round(float(s.iloc[-1]), 1), "pct_rank_1y": round(float((s.tail(365) <= s.iloc[-1]).mean()), 2)}
    except Exception:
        return None


def fomc_dates() -> list[date]:
    html = http.get("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm", as_json=False, ttl=7 * 86400, retries=1)
    out: list[date] = []
    if html:
        months = {m: i for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August",
                                                "September", "October", "November", "December"], 1)}
        for yblock in re.split(r"(?=<h4[^>]*>\s*<a[^>]*>\s*20\d\d FOMC Meetings)|(?=20\d\d FOMC Meetings)", html):
            y = re.search(r"(20\d\d) FOMC Meetings", yblock)
            if not y:
                continue
            year = int(y.group(1))
            for m, d in re.findall(r'fomc-meeting__month[^>]*>\s*<strong>([A-Za-z/]+)</strong>.*?fomc-meeting__date[^>]*>([^<]+)<',
                                   yblock, re.S):
                mname = m.split("/")[-1]
                days = re.findall(r"\d+", d)
                if mname in months and days:
                    try:
                        out.append(date(year, months[mname], int(days[-1])))
                    except ValueError:
                        pass
    out += [date.fromisoformat(x) for x in FOMC_FALLBACK]      # past meetings are needed for the event history
    return sorted(set(out))


def _first_friday(y: int, m: int) -> date:
    d = date(y, m, 1)
    return d + timedelta(days=(4 - d.weekday()) % 7)


def event_calendar(days_ahead: int = 21) -> list[dict]:
    today = date.today()
    ev = []
    for d in fomc_dates():
        if today <= d <= today + timedelta(days=days_ahead):
            ev.append({"date": d.isoformat(), "event": "FOMC rate decision", "importance": "high"})
    for k in range(0, 3):
        y, m = (today.year + (today.month - 1 + k) // 12), ((today.month - 1 + k) % 12) + 1
        jobs = _first_friday(y, m)
        if jobs.day <= 2:   # BLS usually moves the release when the 1st Friday is the 1st/2nd
            jobs += timedelta(days=7)
        # CPI is usually released between the 10th and 15th; we approximate with the 2nd Wednesday
        d1 = date(y, m, 1)
        cpi = d1 + timedelta(days=(2 - d1.weekday()) % 7 + 7)
        for d, name in ((jobs, "US jobs report (approx.)"), (cpi, "US CPI inflation (approx.)")):
            if today <= d <= today + timedelta(days=days_ahead):
                ev.append({"date": d.isoformat(), "event": name, "importance": "high"})
    return sorted(ev, key=lambda e: e["date"])


def _chg(s: pd.Series, n: int) -> float:
    s = s.dropna()
    if len(s) <= n:
        return np.nan
    return float(s.iloc[-1] / s.iloc[-1 - n] - 1)


def fear_greed(px: pd.DataFrame, breadth: dict | None, vix: float, term: float) -> dict:
    """Market-wide sentiment 0 (extreme fear) .. 100 (extreme greed) from seven market-based gauges."""
    comp = {}
    clip = lambda x: float(np.clip(x, 0, 100))  # noqa: E731
    spy = px.get("SPY", pd.Series(dtype=float)).dropna()
    if len(spy) > 130:
        comp["Stock momentum (S&P 500 vs its 125-day average)"] = clip(50 + (spy.iloc[-1] / spy.tail(125).mean() - 1) * 500)
    vx = px.get("^VIX", pd.Series(dtype=float)).dropna()
    if len(vx) > 200 and not np.isnan(vix):
        med = float(vx.tail(252).median())
        comp["Volatility (VIX vs its 1-year normal)"] = clip(50 + (med - vix) / med * 150)
    if not np.isnan(term):
        comp["Fear of the next weeks (VIX term structure)"] = clip(50 + (0.95 - term) * 400)
    if breadth:
        if breadth.get("pct_above_50dma") is not None:
            comp["Breadth (stocks above their 50-day average)"] = clip(breadth["pct_above_50dma"] * 100)
        nh, nl = breadth.get("new_highs"), breadth.get("new_lows")
        if nh is not None and nl is not None and nh + nl > 0:
            comp["New 52-week highs vs lows"] = clip(nh / (nh + nl) * 100)
    r20 = lambda s: (px[s].dropna().iloc[-1] / px[s].dropna().iloc[-21] - 1) if s in px and px[s].dropna().size > 21 else None  # noqa: E731
    hyg, tlt, spy20 = r20("HYG"), r20("TLT"), r20("SPY")
    if hyg is not None and tlt is not None:
        comp["Junk-bond demand (HYG vs Treasuries, 1 month)"] = clip(50 + (hyg - tlt) * 1000)
    if spy20 is not None and tlt is not None:
        comp["Safe-haven demand (stocks vs Treasuries, 1 month)"] = clip(50 + (spy20 - tlt) * 500)
    if not comp:
        return {}
    score = float(np.mean(list(comp.values())))
    label = ("Extreme fear" if score < 25 else "Fear" if score < 45 else "Neutral" if score <= 55 else "Greed" if score <= 75 else "Extreme greed")
    note = {"Extreme fear": "Investors are very scared. Historically good long-term entry points, but expect big swings.",
            "Fear": "Investors are cautious. Pullback buying tends to work better than chasing breakouts.",
            "Neutral": "No strong emotion in the market.",
            "Greed": "Investors are confident. Trends work, but avoid chasing stocks that already ran a lot.",
            "Extreme greed": "Investors are euphoric. Rallies can continue, but the risk of a sharp pullback is higher: tighter stops."}[label]
    return {"score": round(score), "label": label, "note": note, "components": {k: round(v) for k, v in comp.items()}}


def analyze(breadth: dict | None = None) -> dict:
    """Return regime, risk score, shocks, dashboard rows and the raw macro price frame."""
    px = fetch_series(list(MACRO_SYMBOLS))
    fr = {k: fred(k) for k in FRED_SERIES}
    rows, shocks, comp = [], {}, {}

    def last(sym):
        return float(px[sym].dropna().iloc[-1]) if sym in px and px[sym].notna().any() else np.nan

    for sym, name in MACRO_SYMBOLS.items():
        if sym not in px:
            continue
        s = px[sym].dropna()
        if len(s) < 5:
            continue
        rows.append({"symbol": sym, "name": name, "last": round(float(s.iloc[-1]), 4),
                     "chg_1d": round(_chg(s, 1) * 100, 2), "chg_5d": round(_chg(s, 5) * 100, 2),
                     "chg_21d": round(_chg(s, 21) * 100, 2),
                     "above_200d": bool(s.iloc[-1] > s.tail(200).mean()) if len(s) >= 200 else None})
    for k, name in FRED_SERIES.items():
        s = fr[k]
        if len(s):
            rows.append({"symbol": k, "name": name + " (FRED)", "last": round(float(s.iloc[-1]), 3),
                         "chg_1d": round(float(s.iloc[-1] - s.iloc[-2]), 3) if len(s) > 1 else None,
                         "chg_5d": round(float(s.iloc[-1] - s.iloc[-6]), 3) if len(s) > 5 else None,
                         "chg_21d": round(float(s.iloc[-1] - s.iloc[-22]), 3) if len(s) > 21 else None,
                         "above_200d": None})

    # ---- regime -----------------------------------------------------------------
    spy = px.get("SPY", pd.Series(dtype=float)).dropna()
    trend = "sideways"
    if len(spy) >= 200:
        sma50, sma200 = spy.tail(50).mean(), spy.tail(200).mean()
        slope200 = spy.tail(200).mean() / spy.iloc[-220:-20].mean() - 1 if len(spy) >= 220 else 0
        if spy.iloc[-1] > sma200 and sma50 > sma200 and slope200 > 0:
            trend = "bull"
        elif spy.iloc[-1] < sma200 and sma50 < sma200:
            trend = "bear"
    vix = last("^VIX")
    if np.isnan(vix) and len(fr["VIXCLS"]):
        vix = float(fr["VIXCLS"].iloc[-1])
    vix3m = last("^VIX3M")
    vol = "high" if (not np.isnan(vix) and vix >= 22) else "low"
    regime = f"{trend}_{vol}"

    # ---- risk components (each 0..1) ---------------------------------------------
    term = vix / vix3m if vix3m and not np.isnan(vix3m) else np.nan
    comp["vix_level"] = float(np.clip((vix - 13) / 22, 0, 1)) if not np.isnan(vix) else 0.3
    comp["vix_backwardation"] = float(np.clip((term - 0.9) / 0.2, 0, 1)) if not np.isnan(term) else 0.0
    comp["spy_trend"] = 0.0 if trend == "bull" else (0.5 if trend == "sideways" else 1.0)
    hy = fr["BAMLH0A0HYM2"]
    if len(hy) > 30:
        comp["credit_spread"] = float(np.clip((hy.iloc[-1] - 3.0) / 3.0, 0, 1) * 0.6 +
                                      np.clip((hy.iloc[-1] - hy.iloc[-22]) / 1.0, 0, 1) * 0.4)
    curve = fr["T10Y2Y"]
    comp["curve_inversion"] = float(np.clip(-curve.iloc[-1] / 0.8, 0, 1)) if len(curve) else 0.0
    asia = np.nanmean([_chg(px[s], 1) for s in ("^HSI", "000001.SS", "FXI", "^N225") if s in px] or [np.nan])
    europe = np.nanmean([_chg(px[s], 1) for s in ("^GDAXI", "^FTSE", "^STOXX50E") if s in px] or [np.nan])
    comp["overnight_global"] = float(np.clip(-(np.nan_to_num(asia) + np.nan_to_num(europe)) / 0.04, 0, 1))
    if breadth:
        comp["breadth"] = float(np.clip((0.6 - breadth.get("pct_above_50dma", 0.5)) / 0.4, 0, 1))
    weights = {"vix_level": 0.22, "vix_backwardation": 0.15, "spy_trend": 0.18, "credit_spread": 0.12,
               "curve_inversion": 0.05, "overnight_global": 0.13, "breadth": 0.15}
    tot = sum(weights[k] for k in comp)
    risk = 100 * sum(comp[k] * weights[k] for k in comp) / tot

    # ---- overnight shocks (used to demote sensitive names / tighten stops) --------
    def shock(name, val, thr):
        if not np.isnan(val) and abs(val) >= thr:
            shocks[name] = round(float(val), 4)

    china = np.nanmean([_chg(px[s], 1) for s in ("^HSI", "000001.SS", "FXI") if s in px] or [np.nan])
    shock("china", china, 0.025)
    shock("oil", _chg(px["CL=F"], 1) if "CL=F" in px else np.nan, 0.04)
    shock("usd", _chg(px["DX-Y.NYB"], 1) if "DX-Y.NYB" in px else np.nan, 0.008)
    shock("copper", _chg(px["HG=F"], 1) if "HG=F" in px else np.nan, 0.035)
    tnx = px.get("^TNX", pd.Series(dtype=float)).dropna()
    if len(tnx) > 1:
        shock("rates", float(tnx.iloc[-1] - tnx.iloc[-2]) / 10 if tnx.iloc[-1] > 20 else float(tnx.iloc[-1] - tnx.iloc[-2]), 0.12)
    shock("europe", europe, 0.02)

    # ---- market-wide panic (broad ETF buy opportunity) ----------------------------
    vix_s = px.get("^VIX", pd.Series(dtype=float)).dropna()
    panic = False
    if len(vix_s) > 10:
        peak = vix_s.tail(10).max()
        panic = bool(peak > 30 and vix_s.iloc[-1] < peak * 0.9 and
                     (breadth or {}).get("pct_above_50dma", 1) < 0.25)
    sentiment = fear_greed(px, breadth, vix, term)
    gpr = gpr_index()
    events = event_calendar()
    near = [e for e in events if (date.fromisoformat(e["date"]) - date.today()).days <= 2]
    level = "high" if risk >= 60 else ("elevated" if risk >= 45 else "normal")
    banner = None
    if level != "normal" or shocks:
        msgs = []
        if level != "normal":
            msgs.append(f"Market risk is {level.upper()} ({risk:.0f}/100)")
        if shocks:
            msgs.append("Overnight moves: " + ", ".join(f"{k} {v*100:+.1f}%" if k != 'rates' else f"rates {v:+.2f}pt"
                                                         for k, v in shocks.items()))
        if near:
            msgs.append("Upcoming: " + ", ".join(f"{e['event']} {e['date']}" for e in near))
        banner = ". ".join(msgs) + ". Smaller positions and tighter stops suggested."
    return {
        "as_of": datetime.utcnow().isoformat(timespec="minutes") + "Z",
        "regime": regime, "trend": trend, "volatility": vol, "risk_score": round(risk, 1), "risk_level": level,
        "components": {k: round(v, 3) for k, v in comp.items()},
        "vix": None if np.isnan(vix) else round(vix, 2), "vix_term_ratio": None if np.isnan(term) else round(term, 3),
        "shocks": shocks, "panic_opportunity": panic, "sentiment": sentiment, "gpr": gpr, "events": events, "events_near": near,
        "banner": banner, "rows": rows, "_px": px,
    }
