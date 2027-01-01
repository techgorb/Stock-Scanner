"""Decide whether a scheduled run should go ahead, using config/settings.json (editable from the
dashboard's Admin panel): which weekdays the full scan runs, before the open or after the close,
which daily price checks run, or pause everything. Manual runs always go ahead.

GitHub cron runs in UTC and sometimes skips runs, so the workflows fire at several times and this
guard lets exactly one scan through per chosen day."""
from __future__ import annotations

import json
import os
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .config import DATA_DIR, ROOT

SETTINGS_FILE = ROOT / "config" / "settings.json"
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DEFAULTS = {"paused": False, "scan_days": ["mon", "thu"], "scan_session": "after_close",
            "watch_sessions": ["pre_market", "midday", "after_close", "after_hours"], "live_quotes": True}
SCAN_WINDOWS = {"pre_market": ((7, 0), (9, 25)), "after_close": ((16, 25), (21, 0))}
SESSION_LABEL = {"pre_market": "pre-market", "after_close": "after close"}


# ------------------------------------------------------------------ market holidays (NYSE and TSX)
def _easter(y: int) -> date:
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    j, k = c // 4, c % 4
    m = (a + 11 * h) // 319
    r = (2 * e + 2 * j - k - h + m + 32) % 7
    n = (h - m + r + 90) // 25
    return date(y, n, (h - m + r + n + 19) % 32)


def _nth(y: int, mon: int, wd: int, n: int) -> date:
    """n-th weekday (0 = Monday) of a month; n = -1 for the last one."""
    if n > 0:
        d = date(y, mon, 1)
        return d + timedelta(days=(wd - d.weekday()) % 7 + 7 * (n - 1))
    d = date(y, mon + 1, 1) - timedelta(days=1) if mon < 12 else date(y, 12, 31)
    return d - timedelta(days=(d.weekday() - wd) % 7)


def _obs(d: date, sat_to_fri: bool = True) -> date:
    if d.weekday() == 5:
        return d - timedelta(days=1) if sat_to_fri else d + timedelta(days=2)
    return d + timedelta(days=1) if d.weekday() == 6 else d


def us_holidays(y: int) -> set[date]:
    gf = _easter(y) - timedelta(days=2)
    out = {gf, _nth(y, 1, 0, 3), _nth(y, 2, 0, 3), _nth(y, 5, 0, -1), _nth(y, 9, 0, 1), _nth(y, 11, 3, 4),
           _obs(date(y, 6, 19)), _obs(date(y, 7, 4)), _obs(date(y, 12, 25))}
    ny = date(y, 1, 1)
    if ny.weekday() != 5:            # NYSE does not close the Friday before a Saturday New Year
        out.add(_obs(ny))
    return out


def ca_holidays(y: int) -> set[date]:
    gf = _easter(y) - timedelta(days=2)
    vic = date(y, 5, 24) - timedelta(days=date(y, 5, 24).weekday())   # Monday on or before May 24
    xmas, box = date(y, 12, 25), date(y, 12, 26)
    if xmas.weekday() >= 5:          # Christmas on a weekend: Mon + Tue off
        xmas_o, box_o = xmas + timedelta(days=7 - xmas.weekday()), xmas + timedelta(days=8 - xmas.weekday())
    else:
        xmas_o, box_o = xmas, (box if box.weekday() < 5 else box + timedelta(days=7 - box.weekday()))
    return {gf, _obs(date(y, 1, 1), False), _nth(y, 2, 0, 3), vic, _obs(date(y, 7, 1), False), _nth(y, 8, 0, 1),
            _nth(y, 9, 0, 1), _nth(y, 10, 0, 2), xmas_o, box_o}


def market_closed(d: date | None = None) -> dict:
    """Which of the two markets are closed on a weekday: {'us': bool, 'ca': bool}."""
    d = d or _now().date()
    return {"us": d in us_holidays(d.year), "ca": d in ca_holidays(d.year)}


def more_trading_this_week(d: date, ca: bool) -> bool:
    """Does this market open again after day d in the same week (Monday to Friday)?"""
    k = "ca" if ca else "us"
    return any(not market_closed(d + timedelta(days=i))[k] for i in range(1, 5 - d.weekday()))


def settings() -> dict:
    try:
        s = json.loads(SETTINGS_FILE.read_text())
    except (OSError, ValueError):
        s = {}
    return {**DEFAULTS, **{k: v for k, v in s.items() if k in DEFAULTS}}


def _now():
    return datetime.now(ZoneInfo("America/New_York"))


def _ran_today(now, session: str | None = None) -> bool:
    """True if a full scan already finished today (at any time of day: a manual scan counts too)."""
    try:
        last = json.loads((DATA_DIR / "latest.json").read_text())
    except (OSError, ValueError):
        return False
    return last.get("generated_et", "")[:10] == now.strftime("%Y-%m-%d")


def scan_now() -> bool:
    """Scheduled full scan: a chosen day, inside the chosen window, not yet run today."""
    event = os.environ.get("GITHUB_EVENT_NAME", "schedule")
    if event != "schedule":
        # a person pressed "Run" -> always scan; the Daily watch's backup trigger -> only if still needed
        return os.environ.get("SCAN_REASON", "manual") != "backup" or not _ran_today(_now())
    s, now = settings(), _now()
    if s["paused"] or DAYS[now.weekday()] not in s["scan_days"] or market_closed(now.date())["us"]:
        return False
    a, b = SCAN_WINDOWS[s["scan_session"]]
    return a <= (now.hour, now.minute) <= b and not _ran_today(now)


def scan_due() -> bool:
    """Backup used by the Daily watch: well past the start of the chosen window and no scan finished today.
    (The 90-minute margin avoids starting a second scan while the scheduled one is still running.)"""
    s, now = settings(), _now()
    if s["paused"] or DAYS[now.weekday()] not in s["scan_days"] or market_closed(now.date())["us"]:
        return False
    a, _ = SCAN_WINDOWS[s["scan_session"]]
    start = a[0] * 60 + a[1] + 90
    return now.hour * 60 + now.minute >= start and not _ran_today(now)


def watch_session(now=None) -> str:
    now = now or _now()
    hm = (now.hour, now.minute)
    return "pre_market" if hm < (9, 30) else "midday" if hm < (16, 0) else "after_close" if hm < (18, 0) else "after_hours"


def watch_now() -> bool:
    if os.environ.get("GITHUB_EVENT_NAME", "schedule") != "schedule":
        return True
    s, now = settings(), _now()
    return (not s["paused"] and now.weekday() < 5 and not all(market_closed(now.date()).values())
            and watch_session(now) in s["watch_sessions"])


def live_now(now=None) -> bool:
    """Near-live price refresh: weekdays 7:00 AM - 8:00 PM ET, unless paused or switched off in Admin."""
    s = settings()
    now = now or _now()
    return (not s["paused"] and s.get("live_quotes", True) and now.weekday() < 5
            and not all(market_closed(now.date()).values()) and (7, 0) <= (now.hour, now.minute) < (20, 0))


def decide() -> bool:      # kept for compatibility
    return scan_now()


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "--scan"
    ok = {"--scan": scan_now, "--scan-due": scan_due, "--watch": watch_now, "--live": live_now}[mode]()
    print("run" if ok else "skip")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"run={'true' if ok else 'false'}\n")
