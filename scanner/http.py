"""HTTP helper: polite throttling per host, retries with backoff, and a simple disk cache."""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

from .config import CACHE_DIR

log = logging.getLogger(__name__)

_HTTP_CACHE = CACHE_DIR / "http"
_HTTP_CACHE.mkdir(parents=True, exist_ok=True)

# minimum seconds between calls per host (free-tier friendly)
_MIN_INTERVAL = {
    "finnhub.io": 1.1,            # 60/min
    "financialmodelingprep.com": 0.4,
    "www.alphavantage.co": 13.0,  # 5/min, 25/day
    "www.sec.gov": 0.12,          # SEC: max 10/s
    "data.sec.gov": 0.12,
    "efts.sec.gov": 0.12,
    "api.stlouisfed.org": 0.6,
    "fred.stlouisfed.org": 0.3,
}
_last_call: dict[str, float] = {}
_lock = threading.Lock()
_session = requests.Session()
_session.headers["User-Agent"] = "Mozilla/5.0 (compatible; StockScanner/1.0)"
_disabled_hosts: dict[str, str] = {}   # host -> reason (e.g. quota exhausted)
STATS: dict[str, dict] = {}            # host -> {"ok": n, "fail": n} for the dashboard's data-source status


def _stat(host: str, ok: bool) -> None:
    d = STATS.setdefault(host, {"ok": 0, "fail": 0})
    d["ok" if ok else "fail"] += 1


def host_status(host: str) -> dict:
    d = dict(STATS.get(host, {"ok": 0, "fail": 0}))
    if host in _disabled_hosts:
        d["disabled"] = _disabled_hosts[host]
    return d


def _throttle(host: str) -> None:
    gap = _MIN_INTERVAL.get(host, 0.05)
    with _lock:
        now = time.monotonic()
        wait = _last_call.get(host, 0) + gap - now
        _last_call[host] = max(now, _last_call.get(host, 0) + gap)
    if wait > 0:
        time.sleep(wait)


def _cache_path(url: str, params: dict | None) -> Path:
    key = url + "?" + json.dumps(params or {}, sort_keys=True)
    return _HTTP_CACHE / (hashlib.sha1(key.encode()).hexdigest() + ".json")


def disable_host(host: str, reason: str) -> None:
    if host not in _disabled_hosts:
        log.warning("Disabling %s for this run: %s", host, reason)
    _disabled_hosts[host] = reason


def get(url: str, params: dict | None = None, *, headers: dict | None = None, ttl: float = 0,
        retries: int = 3, timeout: float = 30, as_json: bool = True, raw: bool = False, redact: tuple = ("token", "apikey", "api_key")):
    """GET with throttle/retry and optional on-disk cache (ttl seconds). Returns None on failure."""
    host = urlparse(url).netloc
    if host in _disabled_hosts:
        return None
    cp = _cache_path(url, {k: v for k, v in (params or {}).items() if k not in redact})
    if ttl and cp.exists() and time.time() - cp.stat().st_mtime < ttl:
        try:
            payload = json.loads(cp.read_text())
            return payload["data"]
        except Exception:
            pass
    for attempt in range(retries):
        _throttle(host)
        try:
            r = _session.get(url, params=params, headers=headers, timeout=timeout)
        except requests.RequestException as e:
            log.debug("GET %s failed: %s", host, e)
            time.sleep(1.5 * (attempt + 1))
            continue
        if r.status_code == 429:
            time.sleep(5 * (attempt + 1))
            continue
        if r.status_code in (401, 402, 403):
            _stat(host, False)
            if host not in ("www.sec.gov", "data.sec.gov"):
                disable_host(host, f"HTTP {r.status_code} (missing/invalid key or plan limit)")
            return None
        if r.status_code >= 500:
            time.sleep(2 * (attempt + 1))
            continue
        if r.status_code != 200:
            _stat(host, False)
            return None
        _stat(host, True)
        if raw:
            return r.content
        if as_json:
            try:
                data = r.json()
            except ValueError:
                return None
            # Alpha Vantage / FMP signal limits inside a 200 response
            if isinstance(data, dict) and any(k in data for k in ("Note", "Information")) and "alphavantage" in host:
                _stat(host, False)
                disable_host(host, "rate limit reached")
                return None
            if isinstance(data, dict) and "Error Message" in data and "financialmodelingprep" in host:
                if "limit" in str(data["Error Message"]).lower():
                    disable_host(host, "daily limit reached")
                return None
        else:
            data = r.text
        if ttl:
            try:
                cp.write_text(json.dumps({"url": url, "data": data}))
            except (TypeError, OSError):
                pass
        return data
    return None


def sec_headers() -> dict | None:
    from .config import SEC_USER_AGENT
    if not SEC_USER_AGENT:
        return None
    return {"User-Agent": SEC_USER_AGENT, "Accept-Encoding": "gzip, deflate"}
