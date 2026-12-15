"""Shared HTTP session: timeouts, gzip, bounded retries."""
from __future__ import annotations

import logging
import time
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 25


class HttpError(RuntimeError):
    def __init__(self, url: str, status: int | None, body: str = "", retry_after: float | None = None):
        super().__init__(f"HTTP {status} for {url}: {body[:300]}")
        self.url = url
        self.status = status
        self.body = body
        self.retry_after = retry_after  # seconds, from a Retry-After header


def _retry_after(r: requests.Response) -> float | None:
    v = r.headers.get("Retry-After")
    try:
        return max(0.0, float(v)) if v is not None else None
    except ValueError:
        return None  # HTTP-date form: callers fall back to their own back-off


def make_session() -> requests.Session:
    s = requests.Session()
    retry = Retry(
        total=3,
        connect=3,
        read=2,
        backoff_factor=1.0,
        status_forcelist=(500, 502, 503, 504),
        allowed_methods=frozenset({"GET", "POST"}),  # our POSTs (book batches) are read-only
        raise_on_status=False,
        # Never sleep inside a request for a server's Retry-After: a rate-limited API can ask
        # for hours (Open-Meteo sends ~4 h when its daily quota is spent) and that would freeze
        # the whole trading loop. A 429 is raised at once and each caller backs off on its own.
        respect_retry_after_header=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=16, pool_maxsize=16)
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    s.headers.update({"User-Agent": "wxbot/1.0", "Accept-Encoding": "gzip, deflate", "Accept": "application/json"})
    return s


class Http:
    def __init__(self, session: requests.Session | None = None, timeout: float = DEFAULT_TIMEOUT):
        self.session = session or make_session()
        self.timeout = timeout

    def get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        r = self.session.get(url, params=params, timeout=self.timeout)
        if r.status_code != 200:
            raise HttpError(r.url, r.status_code, r.text, _retry_after(r))
        return r.json()

    def get_text(self, url: str, params: dict[str, Any] | None = None) -> str:
        r = self.session.get(url, params=params, timeout=self.timeout)
        if r.status_code != 200:
            raise HttpError(r.url, r.status_code, r.text, _retry_after(r))
        return r.text

    def post_json(self, url: str, payload: Any) -> Any:
        r = self.session.post(url, json=payload, timeout=self.timeout)
        if r.status_code != 200:
            raise HttpError(r.url, r.status_code, r.text, _retry_after(r))
        return r.json()


class RateGate:
    """Spaces out calls to one host (simple, thread-unsafe by design: one bot loop)."""

    def __init__(self, min_interval_s: float):
        self.min_interval_s = min_interval_s
        self._last = 0.0

    def wait(self) -> None:
        dt = time.monotonic() - self._last
        if dt < self.min_interval_s:
            time.sleep(self.min_interval_s - dt)
        self._last = time.monotonic()
