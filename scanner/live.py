"""Near-live prices for the website: every ~15 minutes during market hours (incl. pre/after-market).

Only fetches quotes (no learning, no trading, no commits): the prices of every running pick, every holding,
the latest lists and the benchmarks, written to live/quotes.json and published to the "live" branch.
The website re-reads that file every minute and updates "Price now", "Since picked" and portfolio values."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from .config import DATA_DIR
from .paper import live_quotes, now_et

log = logging.getLogger(__name__)
OUT = Path("live") / "quotes.json"
BENCH = ["SPY", "QQQ", "IWM", "XIU.TO", "^VIX"]


def _load(name, default):
    try:
        return json.loads((DATA_DIR / name).read_text())
    except (OSError, ValueError):
        return default


def symbols() -> list[str]:
    syms = set(BENCH)
    tr = _load("track_record.json", {})
    syms |= {p["symbol"] for p in tr.get("picks", []) if p.get("status") == "open"}
    latest = _load("latest.json", {})
    for rows in latest.get("tabs", {}).values():
        syms |= {r["symbol"] for r in rows}
    pf = _load("portfolio.json", {})
    syms |= {p["symbol"] for p in pf.get("positions", [])} | {o["symbol"] for o in pf.get("orders", [])}
    return sorted(s for s in syms if s)


def run() -> dict:
    syms = symbols()
    q = live_quotes(syms)
    out = {"as_of": now_et().strftime("%Y-%m-%d %H:%M ET"), "n": len(q), "quotes": q}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, separators=(",", ":")))
    log.info("Live quotes: %d of %d symbols", len(q), len(syms))
    return out


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    run()
