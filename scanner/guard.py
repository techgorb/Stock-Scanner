"""Decide whether a scheduled run should scan now (handles daylight-saving time and duplicate crons).

GitHub cron runs in UTC, so the workflow fires twice and this guard lets exactly one through:
~5:15 PM ET on Mondays and Thursdays. Manual runs always pass."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from .config import DATA_DIR

# Full market scan: twice a week (Monday and Thursday) after the close.
# (Daily price watching / portfolio tracking is a separate, lighter job: scanner.watch.)
SCAN_DAYS = {0, 3}          # Monday=0 ... Sunday=6
WINDOWS = {"after close": ((16, 30), (20, 30))}


def scan_due() -> bool:
    """Backup trigger used by the Daily watch: a scan day, after the close, and no scan saved yet today.
    (GitHub sometimes skips scheduled runs, so the watch starts the scan if it did not happen.)"""
    now = datetime.now(ZoneInfo("America/New_York"))
    if now.weekday() not in SCAN_DAYS or (now.hour, now.minute) < (16, 25):
        return False
    try:
        last = json.loads((DATA_DIR / "latest.json").read_text())
        return last.get("generated_et", "")[:10] != now.strftime("%Y-%m-%d")
    except (OSError, ValueError):
        return True


def decide() -> bool:
    if os.environ.get("GITHUB_EVENT_NAME", "schedule") != "schedule":
        return True
    now = datetime.now(ZoneInfo("America/New_York"))
    if now.weekday() not in SCAN_DAYS:
        return False
    hm = (now.hour, now.minute)
    session = next((s for s, (a, b) in WINDOWS.items() if a <= hm <= b), None)
    if not session:
        return False
    try:
        last = json.loads((DATA_DIR / "latest.json").read_text())
        if last.get("generated_et", "")[:10] == now.strftime("%Y-%m-%d") and last.get("session") == session:
            return False      # this session already ran today
    except (OSError, ValueError):
        pass
    return True


if __name__ == "__main__":
    ok = scan_due() if "--scan-due" in sys.argv else decide()
    print("run" if ok else "skip")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"run={'true' if ok else 'false'}\n")
    sys.exit(0)
