"""Build the tradable universe: all US listings (nasdaqtrader) + TSX/TSXV (tsx.com)."""
from __future__ import annotations

import io
import logging
import re
import time

import pandas as pd

from . import http
from .config import CACHE_DIR, MAX_TICKERS

log = logging.getLogger(__name__)

NASDAQ_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
OTHER_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"
TSX_URL = "https://www.tsx.com/json/company-directory/search/{board}/%5E*"

_EXCLUDE_NAME = re.compile(
    r"\b(?:warrants?|rights?|units?|preferred|pfd|notes? due|debentures?|subordinated|"
    r"perpetual|depositary shares,? each representing (?:a )?1/|when issued|contingent value|"
    r"%\s|senior notes|trust preferred|beneficial interest in.*notes)\b",
    re.I,
)
_SPAC = re.compile(r"\b(?:acquisition corp|acquisition co\b|acquisition inc|blank check|capital pool|"
                   r"spac\b|merger corp|acquisition holdings|acquisition limited|acquisition ltd)", re.I)
_CEF = re.compile(r"\b(?:fund|term trust|municipal|closed[- ]end|income trust|capital trust|opportunit(?:y|ies) trust|"
                  r"strategic income|premium income|dividend (?:income )?trust|equity trust|bond trust|split corp)\b", re.I)
_ETF_NAME = re.compile(r"\b(?:etf|etn|fund|index|ishares|spdr|vanguard|invesco|proshares|direxion|"
                       r"global x|wisdomtree|horizons|bmo .*(?:index|etf)|trust units)\b", re.I)
_LEVERAGED = re.compile(r"\b(?:2x|3x|-1x|-2x|-3x|1\.5x|ultra|ultrashort|leveraged|inverse|bull|bear|daily|short|yieldmax|option income|covered call strategy)\b", re.I)


def _read_pipe(text: str) -> pd.DataFrame:
    lines = [ln for ln in text.splitlines() if ln and not ln.startswith("File Creation Time")]
    return pd.read_csv(io.StringIO("\n".join(lines)), sep="|", dtype=str, keep_default_na=False)


def _us() -> pd.DataFrame:
    rows = []
    nas = http.get(NASDAQ_URL, as_json=False, ttl=20 * 3600)
    oth = http.get(OTHER_URL, as_json=False, ttl=20 * 3600)
    if nas:
        df = _read_pipe(nas)
        for r in df.itertuples(index=False):
            rows.append(dict(raw=r.Symbol, name=r._1, exchange="NASDAQ", etf=r.ETF == "Y",
                             test=r._3 == "Y", status=r._4))
    if oth:
        df = _read_pipe(oth)
        exch = {"N": "NYSE", "A": "NYSE American", "P": "NYSE Arca", "Z": "Cboe BZX", "V": "IEX"}
        for r in df.itertuples(index=False):
            rows.append(dict(raw=r._0, name=r._1, exchange=exch.get(r.Exchange, r.Exchange), etf=r.ETF == "Y",
                             test=r._6 == "Y", status="N"))
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    out = out[~out.test]
    out = out[out.status.isin(["N", "D", ""])]
    out = out[~out.raw.str.contains(r"[\$\^#]", regex=True)]
    out = out[~out.name.str.contains(_EXCLUDE_NAME)]
    # Yahoo uses '-' for share classes: BRK.B -> BRK-B
    out["symbol"] = out.raw.str.replace(".", "-", regex=False)
    out = out[out.symbol.str.len() <= 6]
    out["country"] = "US"
    out["currency"] = "USD"
    out["deficient"] = out.status == "D"
    return out


def _tsx() -> pd.DataFrame:
    rows = []
    for board, suffix in (("tsx", ".TO"), ("tsxv", ".V")):
        js = http.get(TSX_URL.format(board=board), ttl=20 * 3600)
        if not js:
            log.warning("TSX directory %s unavailable", board)
            continue
        for comp in js.get("results", []):
            for ins in comp.get("instruments", []) or [{"symbol": comp["symbol"], "name": comp["name"]}]:
                sym = ins["symbol"]
                parts = sym.split(".")
                # skip USD-traded lines, preferreds, warrants, debentures, notes, rights, capital pool cos.
                if any(p in ("U", "PR", "WT", "DB", "NT", "RT", "P", "H", "NO", "R", "SB") for p in parts[1:]):
                    continue
                if len(parts) > 2:
                    continue
                name = comp.get("name", "")
                if _EXCLUDE_NAME.search(ins.get("name", "")) and "unit" not in ins.get("name", "").lower():
                    continue
                ysym = sym.replace(".", "-") + suffix
                is_etf = bool(re.search(r"\betf\b", name, re.I)) or bool(re.search(r"\betf\b", ins.get("name", ""), re.I))
                rows.append(dict(raw=sym, name=name, exchange=board.upper(), etf=is_etf, symbol=ysym,
                                 country="CA", currency="CAD", deficient=False))
    return pd.DataFrame(rows)


def load_universe(refresh: bool = False) -> pd.DataFrame:
    path = CACHE_DIR / "universe.parquet"
    if path.exists() and not refresh and time.time() - path.stat().st_mtime < 20 * 3600:
        df = pd.read_parquet(path)
    else:
        us, ca = _us(), _tsx()
        df = pd.concat([us, ca], ignore_index=True)
        if df.empty and path.exists():
            log.warning("Universe download failed; using stale cache")
            df = pd.read_parquet(path)
        else:
            df["spac"] = df.name.str.contains(_SPAC)
            df["leveraged"] = df.etf & df.name.str.contains(_LEVERAGED)
            df["cef"] = (~df.etf) & df.name.str.contains(_CEF)
            df = df.drop_duplicates("symbol").reset_index(drop=True)
            df = df[["symbol", "raw", "name", "exchange", "country", "currency", "etf", "spac",
                     "leveraged", "deficient", "cef"]]
            df.to_parquet(path)
    if MAX_TICKERS:
        # deterministic sample that always keeps some big names for testing
        core = df[df.symbol.isin(["AAPL", "MSFT", "NVDA", "SPY", "QQQ", "XLE", "SHOP.TO", "RY.TO", "ENB.TO", "XIU.TO"])]
        rest = df.drop(core.index).sample(frac=1, random_state=7).head(max(0, MAX_TICKERS - len(core)))
        df = pd.concat([core, rest]).reset_index(drop=True)
    log.info("Universe: %d symbols (%d US, %d CA, %d ETFs)", len(df), (df.country == "US").sum(),
             (df.country == "CA").sum(), df.etf.sum())
    return df


# ------------------------------------------------------------------ one company, one listing
_NOISE = re.compile(r"\(.*?\)|\b(?:class|series) [a-z]\b|\bcad[ -]hedged\b|\b(?:common|ordinary|capital) (?:stock|shares?)\b|\bamerican depositary\b|"
                    r"\b(?:subordinate|restricted|limited|multiple|variable|non)?[ -]?voting\b|"
                    r"\b(?:common|registered|new|stock|shares?|receipts?|units?|cdr|ads|adr|reit)\b", re.I)
_LEGAL = re.compile(r"\b(?:the|inc|incorporated|corp|corporation|ltd|limited|company|co|plc|sa|nv|ag|se|lp|llc|trust)\b")


def company_key(name: str) -> str:
    """A short form of the company name that is the same for all its listings: "Canadian National Railway Company Common Stock" (New York)
    and "Canadian National Railway Company" (Toronto) -> "canadian national railway"."""
    t = _NOISE.sub(" ", str(name).split(" - ")[0]).lower().replace("&", " and ")
    t = _LEGAL.sub(" ", re.sub(r"[^a-z0-9 ]", " ", t.replace("'", "").replace(".", "")))
    return " ".join(w.rstrip("s") if len(w) > 3 else w for w in t.split())


def _same_company(a: str, b: str) -> bool:
    """Two tickers with the same company name: really one company? Toronto + New York: yes. In the same country only when the tickers
    belong together (GOOG / GOOGL, BRK-A / BRK-B, FWONA / FWONK): several banks, for example, are simply called "First Bancorp"."""
    ca, cb = a.endswith((".TO", ".V")), b.endswith((".TO", ".V"))
    a, b = re.sub(r"\.(TO|V)$", "", a), re.sub(r"\.(TO|V)$", "", b)
    ra, rb = a.split("-")[0], b.split("-")[0]
    return ca != cb or ra == rb or ra.startswith(rb) or rb.startswith(ra) or (len(ra) == len(rb) > 2 and ra[:-1] == rb[:-1])


def company_ids(symbols, names) -> pd.Series:
    """symbol -> a label that is the same for all listings and share classes of one company."""
    d = pd.DataFrame({"s": [str(x) for x in symbols], "key": [company_key(x) for x in names]})
    out = {s: s for s in d.s}
    for _, g in d[d.key.str.len() >= 3].groupby("key", sort=False):
        groups: list[list[str]] = []
        for s in sorted(g.s, key=lambda x: (x.endswith((".TO", ".V")), x)) if len(g) > 1 else ():
            home = next((c for c in groups if any(_same_company(s, q) for q in c)), None)
            if home is None:
                groups.append([s])
            else:
                home.append(s)
        for c in groups:
            out.update({s: c[0] for s in c})
    return pd.Series(out, dtype=object)


def main_listing(symbols, names, dollar_vol, usd_cad: float = 1.38) -> pd.Series:
    """True for the most traded listing of every company, False for its other listings (Toronto + New York, or a second share class).
    Otherwise one company could fill two places of a list."""
    s = [str(x) for x in symbols]
    v = pd.to_numeric(pd.Series(list(dollar_vol), index=s), errors="coerce").fillna(0.0)
    v = v.where(v.index.str.endswith((".TO", ".V")), v * usd_cad)
    ids = company_ids(s, names).reindex(s)
    best = v.groupby(ids.values).transform("max")
    first = ~pd.Series(ids.values, index=range(len(s))).where((v == best).values).duplicated() & (v == best).values       # one per company, also on a tie
    return pd.Series(first.values, index=s)
