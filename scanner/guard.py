"""Decide whether a scheduled run should go ahead, using config/settings.json (editable from the
dashboard's Admin panel): which weekdays the full scan runs, before the open or after the close,
which daily price checks run, or pause everything. Manual runs always go ahead.

GitHub cron runs in UTC and sometimes skips runs, so the workflows fire at several times and this
guard lets exactly one scan through per chosen day."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from .config import DATA_DIR, ROOT

SETTINGS_FILE = ROOT / "config" / "settings.json"
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DEFAULTS = {"paused": False, "scan_days": ["mon", "thu"], "scan_session": "after_close",
            "watch_sessions": ["pre_market", "midday", "after_close", "after_hours"]}
SCAN_WINDOWS = {"pre_market": ((7, 0), (9, 25)), "after_close": ((16, 25), (21, 0))}
SESSION_LABEL = {"pre_market": "pre-market", "after_close": "after close"}


def settings() -> dict:
    try:
        s = json.loads(SETTINGS_FILE.read_text())
    except (OSError, ValueError):
        s = {}
    return {**DEFAULTS, **{k: v for k, v in s.items() if k in DEFAULTS}}


def _now():
    return datetime.now(ZoneInfo("America/New_York"))


def _ran_today(now, session: str) -> bool:
    try:
        last = json.loads((DATA_DIR / "latest.json").read_text())
    except (OSError, ValueError):
        return False
    return last.get("generated_et", "")[:10] == now.strftime("%Y-%m-%d") and last.get("session") == SESSION_LABEL[session]


def scan_now() -> bool:
    """Scheduled full scan: a chosen day, inside the chosen window, not yet run today."""
    if os.environ.get("GITHUB_EVENT_NAME", "schedule") != "schedule":
        return True
    s, now = settings(), _now()
    if s["paused"] or DAYS[now.weekday()] not in s["scan_days"]:
        return False
    a, b = SCAN_WINDOWS[s["scan_session"]]
    return a <= (now.hour, now.minute) <= b and not _ran_today(now, s["scan_session"])


def scan_due() -> bool:
    """Backup used by the Daily watch: the chosen window has started today but no scan ran yet."""
    s, now = settings(), _now()
    if s["paused"] or DAYS[now.weekday()] not in s["scan_days"]:
        return False
    a, _ = SCAN_WINDOWS[s["scan_session"]]
    return (now.hour, now.minute) >= a and not _ran_today(now, s["scan_session"])


def watch_session(now=None) -> str:
    now = now or _now()
    hm = (now.hour, now.minute)
    return "pre_market" if hm < (9, 30) else "midday" if hm < (16, 0) else "after_close" if hm < (18, 0) else "after_hours"


def watch_now() -> bool:
    if os.environ.get("GITHUB_EVENT_NAME", "schedule") != "schedule":
        return True
    s, now = settings(), _now()
    return not s["paused"] and now.weekday() < 5 and watch_session(now) in s["watch_sessions"]


def decide() -> bool:      # kept for compatibility
    return scan_now()


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "--scan"
    ok = {"--scan": scan_now, "--scan-due": scan_due, "--watch": watch_now}[mode]()
    print("run" if ok else "skip")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"run={'true' if ok else 'false'}\n")
