"""Paper (pretend-money) portfolio in CAD with real market prices.

* Manual trades:  python -m scanner.paper buy AAPL 5000      (C$ amount)
                  python -m scanner.paper sell AAPL           (whole position) / sell AAPL 2000
* Auto trades:    after each full scan the app 'buys' C$5,000 of its top picks and 'sells' them at the
                  target, the stop or the time limit (see watch.py).
Prices include pre-market and after-hours trading when Yahoo has them (US stocks)."""
from __future__ import annotations

import argparse
import json
import logging
import uuid
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .config import DATA_DIR

log = logging.getLogger(__name__)
PORTFOLIO_FILE = DATA_DIR / "portfolio.json"
ET = ZoneInfo("America/New_York")
START_CASH = 100_000.0
POSITION_CAD = 5_000.0
AUTO_PER_TAB = {"short": 2, "medium": 2, "long": 2, "etf": 2, "dip": 2}


def now_et() -> datetime:
    return datetime.now(ET)


def session_of(ts: pd.Timestamp) -> str:
    t = ts.tz_convert(ET) if ts.tzinfo else ts.tz_localize(ET)
    hm = (t.hour, t.minute)
    if t.weekday() >= 5:
        return "closed"
    if hm < (9, 30):
        return "pre-market"
    if hm < (16, 0):
        return "regular"
    return "after-hours"


def is_cad(symbol: str) -> bool:
    return symbol.endswith((".TO", ".V"))


def live_quotes(symbols: list[str]) -> dict[str, dict]:
    """Latest trade price including extended hours, previous regular close, and session label."""
    import yfinance as yf

    symbols = sorted(set(symbols) | {"CAD=X"})
    out: dict[str, dict] = {}
    try:
        intr = yf.download(symbols, period="5d", interval="5m", prepost=True, group_by="ticker",
                           auto_adjust=False, progress=False, threads=True)
        daily = yf.download(symbols, period="10d", interval="1d", group_by="ticker", auto_adjust=False,
                            progress=False, threads=True)
    except Exception as e:
        log.warning("quote download failed: %s", e)
        return out
    today = now_et().date()
    for s in symbols:
        try:
            x = intr[s]["Close"].dropna() if s in intr.columns.get_level_values(0) else pd.Series(dtype=float)
            d = daily[s]["Close"].dropna() if s in daily.columns.get_level_values(0) else pd.Series(dtype=float)
        except KeyError:
            continue
        if x.empty and d.empty:
            continue
        last_ts = x.index[-1] if len(x) else d.index[-1]
        last = float(x.iloc[-1]) if len(x) else float(d.iloc[-1])
        # previous regular-session close = last daily close before today's date
        d_dates = [ts.date() for ts in d.index]
        prev = [v for v, dt in zip(d.values, d_dates) if dt < today]
        prev_close = float(prev[-1]) if prev else (float(d.iloc[-2]) if len(d) > 1 else np.nan)
        reg_today = [v for v, dt in zip(d.values, d_dates) if dt == today]
        sess = session_of(pd.Timestamp(last_ts))
        out[s] = {"price": round(last, 4), "time": pd.Timestamp(last_ts).tz_convert(ET).strftime("%Y-%m-%d %H:%M ET")
                  if pd.Timestamp(last_ts).tzinfo else str(last_ts), "session": sess,
                  "prev_close": round(prev_close, 4) if pd.notna(prev_close) else None,
                  "change_pct": round((last / prev_close - 1) * 100, 2) if prev_close else None,
                  "today_close": round(float(reg_today[-1]), 4) if reg_today and sess == "after-hours" else None}
        if out[s]["today_close"]:
            out[s]["ext_move_pct"] = round((last / out[s]["today_close"] - 1) * 100, 2)
        elif sess == "pre-market" and prev_close:
            out[s]["ext_move_pct"] = out[s]["change_pct"]
    return out


def fx_rate(quotes: dict) -> float:
    q = quotes.get("CAD=X")
    return float(q["price"]) if q and q.get("price") else 1.37    # USD->CAD fallback


# ------------------------------------------------------------------ state
def load() -> dict:
    if PORTFOLIO_FILE.exists():
        try:
            return json.loads(PORTFOLIO_FILE.read_text())
        except ValueError:
            pass
    return {"base_currency": "CAD", "start_cash": START_CASH, "cash": START_CASH, "positions": [], "trades": [],
            "equity_history": [], "last_auto_scan": None, "created": date.today().isoformat()}


def save(pf: dict) -> None:
    PORTFOLIO_FILE.write_text(json.dumps(pf, indent=1, default=str))


def _to_cad(amount_native: float, symbol: str, fx: float) -> float:
    return amount_native if is_cad(symbol) else amount_native * fx


def buy(pf: dict, symbol: str, cad_amount: float, quotes: dict, source: str = "manual", price: float | None = None,
        **meta) -> dict | None:
    q = dict(quotes.get(symbol) or {})
    if price:
        q.update({"price": float(price), "time": q.get("time") or now_et().strftime("%Y-%m-%d %H:%M ET"),
                  "session": "your price"})
    if not q or not q.get("price"):
        log.warning("No price for %s; buy skipped", symbol)
        return None
    if cad_amount > pf["cash"] + 1e-6:
        log.warning("Not enough paper cash for %s (have C$%.0f)", symbol, pf["cash"])
        return None
    fx = fx_rate(quotes)
    px = float(q["price"])
    px_cad = _to_cad(px, symbol, fx)
    qty = round(cad_amount / px_cad, 4)
    pos = {"id": uuid.uuid4().hex[:8], "symbol": symbol, "qty": qty, "currency": "CAD" if is_cad(symbol) else "USD",
           "buy_time": q["time"], "buy_session": q["session"], "buy_price": px, "fx_at_buy": 1.0 if is_cad(symbol) else fx,
           "cost_cad": round(qty * px_cad, 2), "source": source, **{k: v for k, v in meta.items() if v is not None}}
    pf["positions"].append(pos)
    pf["cash"] = round(pf["cash"] - pos["cost_cad"], 2)
    pf["trades"].append({"time": q["time"], "action": "BUY", "symbol": symbol, "qty": qty, "price": px,
                         "currency": pos["currency"], "value_cad": pos["cost_cad"], "source": source,
                         "reason": meta.get("reason") or ("manual paper trade" if source == "manual" else "")})
    log.info("PAPER BUY %s %.4f @ %.4f (C$%.2f, %s)", symbol, qty, px, pos["cost_cad"], q["session"])
    return pos


def fill_orders(pf: dict, quotes: dict) -> list[str]:
    """Limit orders placed from the dashboard: buy when the price trades at or below the limit."""
    notes, keep = [], []
    today = date.today()
    for o in pf.get("orders", []):
        q = quotes.get(o["symbol"]) or {}
        if q.get("price") and q["price"] <= o["limit"]:
            b = "XIU.TO" if is_cad(o["symbol"]) else "SPY"
            pos = buy(pf, o["symbol"], o["amount_cad"], quotes, source="manual", price=min(q["price"], o["limit"]),
                      reason=o.get("note") or "limit order filled", target=o.get("target"), stop=o.get("stop"),
                      auto_exit=o.get("auto_exit", False), bench_at_buy=quotes.get(b, {}).get("price"))
            if pos:
                notes.append(f"LIMIT ORDER FILLED: bought {o['symbol']} C${o['amount_cad']:,.0f} at {pos['buy_price']:.2f} "
                             f"(limit {o['limit']:.2f}, {q.get('session')}).")
                continue
        if date.fromisoformat(o["expires"]) < today:
            notes.append(f"Limit order for {o['symbol']} at {o['limit']:.2f} expired unfilled.")
            continue
        keep.append(o)
    pf["orders"] = keep
    return notes


def sell(pf: dict, pos: dict, quotes: dict, reason: str, qty: float | None = None, price: float | None = None) -> dict | None:
    q = quotes.get(pos["symbol"])
    if price is None:
        if not q or not q.get("price"):
            return None
        price = float(q["price"])
    fx = fx_rate(quotes)
    qty = pos["qty"] if qty is None or qty >= pos["qty"] else qty
    value = round(qty * _to_cad(price, pos["symbol"], fx), 2)
    cost = round(pos["cost_cad"] * qty / pos["qty"], 2)
    tr = {"time": (q or {}).get("time") or now_et().strftime("%Y-%m-%d %H:%M ET"), "action": "SELL", "symbol": pos["symbol"],
          "qty": qty, "price": price, "currency": pos["currency"], "value_cad": value, "pnl_cad": round(value - cost, 2),
          "pnl_pct": round((value / cost - 1) * 100, 2) if cost else None, "source": pos["source"], "reason": reason,
          "bought": pos["buy_time"], "buy_price": pos["buy_price"]}
    pf["trades"].append(tr)
    pf["cash"] = round(pf["cash"] + value, 2)
    if qty >= pos["qty"]:
        pf["positions"] = [p for p in pf["positions"] if p["id"] != pos["id"]]
    else:
        pos["qty"] = round(pos["qty"] - qty, 4)
        pos["cost_cad"] = round(pos["cost_cad"] - cost, 2)
    log.info("PAPER SELL %s %.4f @ %.4f (%s) P/L C$%.2f", pos["symbol"], qty, price, reason, tr["pnl_cad"])
    return tr


def mark_to_market(pf: dict, quotes: dict, bench: dict | None = None) -> dict:
    fx = fx_rate(quotes)
    invested = 0.0
    rows = []
    for p in pf["positions"]:
        q = quotes.get(p["symbol"], {})
        px = q.get("price")
        val = p["qty"] * _to_cad(px, p["symbol"], fx) if px else p["cost_cad"]
        invested += val
        row = {**p, "price": px, "price_time": q.get("time"), "session": q.get("session"), "day_change_pct": q.get("change_pct"),
               "ext_move_pct": q.get("ext_move_pct"), "value_cad": round(val, 2), "pnl_cad": round(val - p["cost_cad"], 2),
               "pnl_pct": round((val / p["cost_cad"] - 1) * 100, 2) if p["cost_cad"] else None}
        if p.get("target") and p.get("stop") and px:
            row["progress_pct"] = round(100 * (px - p["stop"]) / (p["target"] - p["stop"]), 1)
        # benchmark over the holding period
        b = "XIU.TO" if is_cad(p["symbol"]) else "SPY"
        if bench and b in bench and p.get("bench_at_buy"):
            bq = quotes.get(b, {}).get("price")
            if bq:
                row["bench_return_pct"] = round((bq / p["bench_at_buy"] - 1) * 100, 2)
                row["excess_pct"] = round((row["pnl_pct"] or 0) - row["bench_return_pct"], 2)
        rows.append(row)
    total = pf["cash"] + invested
    closed = [t for t in pf["trades"] if t["action"] == "SELL"]
    return {"as_of": now_et().strftime("%Y-%m-%d %H:%M ET"), "usd_cad": round(fx, 4), "cash_cad": round(pf["cash"], 2),
            "invested_cad": round(invested, 2), "total_cad": round(total, 2),
            "total_return_pct": round((total / pf["start_cash"] - 1) * 100, 2),
            "open_pnl_cad": round(sum(r["pnl_cad"] for r in rows), 2),
            "realized_pnl_cad": round(sum(t.get("pnl_cad") or 0 for t in closed), 2),
            "closed_trades": len(closed), "winning_trades": sum(1 for t in closed if (t.get("pnl_cad") or 0) > 0),
            "holdings": rows}


def main():
    ap = argparse.ArgumentParser(description="Paper trade with pretend money at real prices")
    ap.add_argument("action", choices=["buy", "sell", "cancel", "show"])
    ap.add_argument("symbol", nargs="?")
    ap.add_argument("amount", nargs="?", type=float, help="C$ amount (buy) or C$ amount to sell (default: all)")
    ap.add_argument("--price", type=float, help="price per share (stock's own currency); default = live price")
    ap.add_argument("--limit", action="store_true", help="place a limit order: buy only when price falls to --price")
    ap.add_argument("--target", type=float)
    ap.add_argument("--stop", type=float)
    ap.add_argument("--auto-exit", action="store_true", help="sell automatically at target / stop")
    ap.add_argument("--note", default="")
    ap.add_argument("--days", type=int, default=30, help="limit order lifetime in days")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    pf = load()
    sym = (a.symbol or "").upper().strip()
    if sym and "." not in sym and sym.endswith(("-TO", "-V")):
        sym = sym.replace("-TO", ".TO").replace("-V", ".V")
    held = [p["symbol"] for p in pf["positions"]]
    quotes = live_quotes([s for s in [sym] + held + ["SPY", "XIU.TO"] if s])
    if a.action == "buy":
        if not sym:
            raise SystemExit("symbol required")
        b = "XIU.TO" if is_cad(sym) else "SPY"
        meta = dict(reason=a.note or "manual paper trade", target=a.target or None, stop=a.stop or None,
                    auto_exit=bool(a.auto_exit))
        if a.limit and a.price:
            live = (quotes.get(sym) or {}).get("price")
            if live and live <= a.price:
                pos = buy(pf, sym, a.amount or POSITION_CAD, quotes, source="manual", price=live,
                          bench_at_buy=quotes.get(b, {}).get("price"), **meta)
            else:
                pf.setdefault("orders", []).append({"symbol": sym, "limit": a.price, "amount_cad": a.amount or POSITION_CAD,
                                                    "placed": now_et().strftime("%Y-%m-%d %H:%M ET"),
                                                    "expires": (date.today() + timedelta(days=a.days)).isoformat(),
                                                    "target": a.target, "stop": a.stop, "auto_exit": bool(a.auto_exit),
                                                    "note": a.note})
                log.info("Limit order placed: %s at %.2f (now %s)", sym, a.price, live)
                pos = True
        else:
            pos = buy(pf, sym, a.amount or POSITION_CAD, quotes, source="manual", price=a.price,
                      bench_at_buy=quotes.get(b, {}).get("price"), **meta)
        if not pos:
            raise SystemExit(f"Could not buy {sym} (no price or not enough cash)")
    elif a.action == "cancel":
        pf["orders"] = [o for o in pf.get("orders", []) if o["symbol"] != sym]
    elif a.action == "sell":
        poss = [p for p in pf["positions"] if p["symbol"] == sym]
        if not poss:
            raise SystemExit(f"{sym} is not in the paper portfolio")
        for p in poss:
            qty = None
            if a.amount:
                px_cad = _to_cad(a.price or quotes[sym]["price"], sym, fx_rate(quotes))
                qty = a.amount / px_cad
            sell(pf, p, quotes, "manual sell" + (f" at your price {a.price}" if a.price else ""), qty=qty, price=a.price)
    pf["summary"] = mark_to_market(pf, quotes, quotes)
    save(pf)
    print(json.dumps({k: v for k, v in pf["summary"].items() if k != "holdings"}, indent=1))


if __name__ == "__main__":
    main()
