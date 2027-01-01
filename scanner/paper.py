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
# the app's own test portfolio is built for return: mostly Leaders (held as long as their uptrend lasts) plus a few Steady picks.
# learn10.account_report replays exactly these rules every week.
AUTO_PER_WEEK = {"leaders": 5, "steady": 2}
AUTO_SLOTS = {"leaders": 15, "steady": 5}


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
                            actions=True, progress=False, threads=True)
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
        try:
            sp = daily[s]["Stock Splits"].dropna()
            sp = [[str(pd.Timestamp(k).date()), float(v)] for k, v in sp[sp > 0].items()]
            if sp:
                out[s]["splits"] = sp
        except KeyError:
            pass
        if out[s]["today_close"]:
            out[s]["ext_move_pct"] = round((last / out[s]["today_close"] - 1) * 100, 2)
        elif sess == "pre-market" and prev_close:
            out[s]["ext_move_pct"] = out[s]["change_pct"]
    return out


def apply_splits(pf: dict, quotes: dict) -> list[str]:
    """A stock split changes the number of shares and every price level of a holding, not its value."""
    notes = []
    for pos in pf.get("positions", []):
        for day, ratio in (quotes.get(pos["symbol"]) or {}).get("splits", []):
            if day <= str(pos.get("buy_time", ""))[:10] or day in pos.get("splits_done", []) or not ratio > 0:
                continue
            pos["qty"] = round(pos["qty"] * ratio, 4)
            for k in ("buy_price", "stop", "stop0", "target", "target_hit", "high"):
                if pos.get(k):
                    pos[k] = round(pos[k] / ratio, 4)
            pos.setdefault("splits_done", []).append(day)
            notes.append(f"{pos['symbol']} split its shares {ratio:g}-for-1 on {day}: you now hold {pos['qty']:g} shares at the same total value.")
    return notes


def fx_rate(quotes: dict) -> float:
    q = quotes.get("CAD=X")
    return float(q["price"]) if q and q.get("price") else 1.37    # USD->CAD fallback


# ------------------------------------------------------------------ state
POT = {"manual": "cash_manual", "auto": "cash_auto"}
MAX_AUTO_OPEN = 20          # the app's own test trades: at most 20 open positions (C$100,000)
# Test positions from the older lists (which lag in the 10-year test) make room for the proven lists: after this many calendar
# days they are sold unless they are working (stop already raised, or up 5%+). Positions from the proven lists are never
# rotated out: their plan needs patience.
ROTATE_AFTER_DAYS = 5
ROTATE_KEEP_GAIN_PCT = 5.0
ROTATE_MAX_PER_SCAN = 6


def _migrate(pf: dict) -> dict:
    """Give your portfolio and the app's test portfolio separate C$100,000 pots (older files shared one)."""
    if "cash_manual" in pf and "cash_auto" in pf:
        return pf
    flow = {"manual": 0.0, "auto": 0.0}
    for t in pf.get("trades", []):
        k = "auto" if t.get("source") == "auto" else "manual"
        flow[k] += (t.get("value_cad") or 0) * (-1 if t.get("action") == "BUY" else 1)
    pf["cash_manual"] = round(START_CASH + flow["manual"], 2)
    pf["cash_auto"] = round(START_CASH + flow["auto"], 2)
    pf["start_cash_each"] = START_CASH
    return pf


def cash(pf: dict, source: str) -> float:
    return pf.get(POT["auto" if source == "auto" else "manual"], 0.0)


def load() -> dict:
    if PORTFOLIO_FILE.exists():
        try:
            return _migrate(json.loads(PORTFOLIO_FILE.read_text()))
        except ValueError:
            pass
    return {"base_currency": "CAD", "start_cash": START_CASH, "cash": START_CASH, "cash_manual": START_CASH, "cash_auto": START_CASH,
            "start_cash_each": START_CASH, "positions": [], "trades": [],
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
    pot = POT["auto" if source == "auto" else "manual"]
    if cad_amount > pf[pot] + 1e-6:
        log.warning("Not enough paper cash for %s (have C$%.0f)", symbol, pf[pot])
        return None
    fx = fx_rate(quotes)
    px = float(q["price"])
    px_cad = _to_cad(px, symbol, fx)
    qty = round(cad_amount / px_cad, 4)
    pos = {"id": uuid.uuid4().hex[:8], "symbol": symbol, "qty": qty, "currency": "CAD" if is_cad(symbol) else "USD",
           "buy_time": q["time"], "buy_session": q["session"], "buy_price": px, "fx_at_buy": 1.0 if is_cad(symbol) else fx,
           "cost_cad": round(qty * px_cad, 2), "source": source, **{k: v for k, v in meta.items() if v is not None}}
    pf["positions"].append(pos)
    pf[pot] = round(pf[pot] - pos["cost_cad"], 2)
    pf["cash"] = round(pf["cash_manual"] + pf["cash_auto"], 2)
    pf["trades"].append({"time": q["time"], "action": "BUY", "symbol": symbol, "qty": qty, "price": px,
                         "currency": pos["currency"], "value_cad": pos["cost_cad"], "source": source,
                         "reason": meta.get("reason") or ("manual paper trade" if source == "manual" else "")})
    log.info("PAPER BUY %s %.4f @ %.4f (C$%.2f, %s)", symbol, qty, px, pos["cost_cad"], q["session"])
    return pos


def _own_rule(note: str | None, target) -> str | None:
    """Your own purchase of a Leaders pick follows its plan: no target, sold (if you ticked "automatically") when the uptrend ends."""
    from .proven import LABELS
    return "trend" if not target and str(note or "").startswith(LABELS["leaders"]) else None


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
                      auto_exit=o.get("auto_exit", False), exit_rule=_own_rule(o.get("note"), o.get("target")), bench_at_buy=quotes.get(b, {}).get("price"))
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
    pot = POT["auto" if pos.get("source") == "auto" else "manual"]
    pf[pot] = round(pf[pot] + value, 2)
    pf["cash"] = round(pf["cash_manual"] + pf["cash_auto"], 2)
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
            "cash_manual": round(pf.get("cash_manual", 0), 2), "cash_auto": round(pf.get("cash_auto", 0), 2),
            "invested_cad": round(invested, 2), "total_cad": round(total, 2),
            "total_return_pct": round((total / (2 * pf.get("start_cash_each", START_CASH)) - 1) * 100, 2),
            "open_pnl_cad": round(sum(r["pnl_cad"] for r in rows), 2),
            "realized_pnl_cad": round(sum(t.get("pnl_cad") or 0 for t in closed), 2),
            "closed_trades": len(closed), "winning_trades": sum(1 for t in closed if (t.get("pnl_cad") or 0) > 0),
            "holdings": rows}


LEDGER_FILE = DATA_DIR / "manual_trades.jsonl"     # permanent log of every trade you make (never rewritten)


def _ledger() -> list[dict]:
    if not LEDGER_FILE.exists():
        return []
    out = []
    for line in LEDGER_FILE.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def execute_request(pf: dict, req: dict, quotes: dict) -> str:
    """Apply one manual request to the portfolio at the price recorded in the request (deterministic)."""
    sym, act = req["symbol"], req["action"]
    b = "XIU.TO" if is_cad(sym) else "SPY"
    if act == "buy":
        meta = dict(reason=req.get("note") or "manual paper trade", target=req.get("target"), stop=req.get("stop"),
                    auto_exit=bool(req.get("auto_exit")), exit_rule=_own_rule(req.get("note"), req.get("target")), req_id=req["id"])
        if req.get("limit") and req.get("price") and not (req.get("exec_price") and req["exec_price"] <= req["price"]):
            pf.setdefault("orders", []).append({"symbol": sym, "limit": req["price"], "amount_cad": req["amount"],
                                                "placed": req["time"], "expires": req["expires"], "target": req.get("target"),
                                                "stop": req.get("stop"), "auto_exit": bool(req.get("auto_exit")), "note": req.get("note"),
                                                "req_id": req["id"]})
            return f"limit order placed for {sym} at {req['price']}"
        q = {**quotes, sym: {"price": req["exec_price"], "time": req["time"], "session": req.get("session", "")}}
        pos = buy(pf, sym, req["amount"], q, source="manual", price=req["exec_price"] if req.get("price") else None,
                  bench_at_buy=req.get("bench_price"), **meta)
        return f"bought {sym}" if pos else f"could not buy {sym} (not enough cash)"
    if act == "cancel":
        pf["orders"] = [o for o in pf.get("orders", []) if o["symbol"] != sym]
        return f"cancelled orders for {sym}"
    if act == "sell":
        poss = [p for p in pf["positions"] if p["symbol"] == sym and p.get("source") != "auto"]
        if not poss:
            return f"{sym} is not in your portfolio"
        q = {**quotes, sym: {"price": req["exec_price"], "time": req["time"], "session": req.get("session", "")}}
        for p in poss:
            qty = req["amount"] / _to_cad(req["exec_price"], sym, fx_rate(quotes)) if req.get("amount") else None
            sell(pf, p, q, "manual sell" + (" at your price" if req.get("price") else ""), qty=qty, price=req["exec_price"])
        return f"sold {sym}"
    return "unknown action"


def apply_pending(pf: dict, quotes: dict) -> list[str]:
    """Apply any logged manual trade that is not in the portfolio yet (e.g. lost when two jobs saved at once)."""
    done = set(pf.setdefault("applied_requests", []))
    notes = []
    for req in _ledger():
        if req.get("id") in done:
            continue
        msg = execute_request(pf, req, quotes)
        pf["applied_requests"].append(req["id"])
        notes.append(f"Your trade: {msg}.")
    pf["applied_requests"] = pf["applied_requests"][-500:]
    return notes


def make_request(a, sym: str, quotes: dict) -> dict:
    live = (quotes.get(sym) or {})
    b = "XIU.TO" if is_cad(sym) else "SPY"
    return {"id": uuid.uuid4().hex[:12], "action": a.action, "symbol": sym, "amount": a.amount or (POSITION_CAD if a.action == "buy" else None),
            "price": a.price, "limit": bool(a.limit), "target": a.target or None, "stop": a.stop or None,
            "auto_exit": bool(a.auto_exit), "note": a.note, "time": live.get("time") or now_et().strftime("%Y-%m-%d %H:%M ET"),
            "session": "your price" if (a.price and not a.limit) else live.get("session", ""),
            "exec_price": (a.price if (a.price and not a.limit) else live.get("price")),
            "bench_price": (quotes.get(b) or {}).get("price"),
            "expires": (date.today() + timedelta(days=a.days)).isoformat()}


def main():
    ap = argparse.ArgumentParser(description="Paper trade with pretend money at real prices")
    ap.add_argument("action", choices=["buy", "sell", "cancel", "show", "apply"])
    ap.add_argument("symbol", nargs="?", help="ticker (or, for 'apply', the saved request file)")
    ap.add_argument("amount", nargs="?", type=float, help="C$ amount (buy) or C$ amount to sell (default: all)")
    ap.add_argument("--price", type=float, help="price per share (stock's own currency); default = live price")
    ap.add_argument("--limit", action="store_true", help="place a limit order: buy only when price falls to --price")
    ap.add_argument("--target", type=float)
    ap.add_argument("--stop", type=float)
    ap.add_argument("--auto-exit", action="store_true", help="sell automatically at target / stop")
    ap.add_argument("--note", default="")
    ap.add_argument("--days", type=int, default=30, help="limit order lifetime in days")
    ap.add_argument("--save-request", help="write the request to this file (so it can be re-applied if needed)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    pf = load()
    if a.action == "apply":
        # re-apply a saved request on top of the newest data (used when another job saved first)
        req = json.loads(open(a.symbol).read())
        if req["id"] not in {r.get("id") for r in _ledger()}:
            with open(LEDGER_FILE, "a") as f:
                f.write(json.dumps(req) + "\n")
        quotes = live_quotes([p["symbol"] for p in pf["positions"]] + [req["symbol"], "SPY", "XIU.TO"])
    else:
        sym = (a.symbol or "").upper().strip()
        if not sym:
            raise SystemExit("symbol required")
        held = [p["symbol"] for p in pf["positions"]]
        quotes = live_quotes([s for s in [sym] + held + ["SPY", "XIU.TO"] if s])
        req = make_request(a, sym, quotes)
        if req["action"] in ("buy", "sell") and not req.get("exec_price") and not req.get("limit"):
            raise SystemExit(f"No price available for {sym}")
        if a.save_request:
            open(a.save_request, "w").write(json.dumps(req))
        with open(LEDGER_FILE, "a") as f:
            f.write(json.dumps(req) + "\n")
    for n in apply_pending(pf, quotes):
        log.info(n)
    pf["summary"] = mark_to_market(pf, quotes, quotes)
    save(pf)
    print(json.dumps({k: v for k, v in pf["summary"].items() if k != "holdings"}, indent=1))


if __name__ == "__main__":
    main()
