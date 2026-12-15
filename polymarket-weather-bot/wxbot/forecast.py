"""Numerical weather prediction inputs from Open-Meteo (deterministic models + ensembles)."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import numpy as np

from .http import Http, HttpError, RateGate

log = logging.getLogger(__name__)

FREE_HOSTS = {
    "forecast": "https://api.open-meteo.com/v1/forecast",
    "ensemble": "https://ensemble-api.open-meteo.com/v1/ensemble",
}
CUSTOMER_HOSTS = {
    "forecast": "https://customer-api.open-meteo.com/v1/forecast",
    "ensemble": "https://customer-ensemble-api.open-meteo.com/v1/ensemble",
}

_KEY = re.compile(r"^temperature_2m(?:_member(\d+))?(?:_([a-z0-9_]+))?$")


class RateLimited(RuntimeError):
    def __init__(self, until: datetime, msg: str):
        super().__init__(msg)
        self.until = until


@dataclass
class Series:
    name: str  # "det:gfs_seamless" / "ens:ecmwf_ifs025:m07"
    system: str  # model name as requested
    kind: str  # "det" | "ens"
    times: np.ndarray  # int64 unix seconds, hourly
    temps: np.ndarray  # float64 °C, NaN where missing


@dataclass
class ForecastSet:
    fetched_at: datetime
    timezone: str
    series: list[Series]


def parse_response(data: dict, models: list[str], kind: str) -> ForecastSet:
    if data.get("error"):
        raise RuntimeError(f"Open-Meteo error: {data.get('reason')}")
    units = (data.get("hourly_units") or {})
    hourly = data.get("hourly") or {}
    times = np.asarray(hourly.get("time") or [], dtype=np.int64)
    if times.size == 0:
        raise RuntimeError("Open-Meteo returned no hourly data")
    out: list[Series] = []
    for key, values in hourly.items():
        if key == "time":
            continue
        m = _KEY.match(key)
        if not m:
            continue
        unit = units.get(key, "°C")
        if unit != "°C":
            raise RuntimeError(f"unexpected unit {unit!r} for {key}")
        member = m.group(1)
        system = m.group(2) or (models[0] if len(models) == 1 else None)
        if system is None or system not in models:
            continue
        temps = np.array([np.nan if v is None else float(v) for v in values], dtype=np.float64)
        if np.all(np.isnan(temps)):
            continue
        if kind == "det":
            name = f"det:{system}"
        else:
            name = f"ens:{system}:m{int(member) if member else 0:02d}"
        out.append(Series(name, system, kind, times, temps))
    tz = data.get("timezone") or "GMT"
    return ForecastSet(datetime.now(UTC), tz, out)


class OpenMeteo:
    def __init__(self, http: Http, api_key: str | None = None):
        self.http = http
        self.api_key = api_key
        self.hosts = CUSTOMER_HOSTS if api_key else FREE_HOSTS
        self.gate = RateGate(0.35)
        self.bad_models: set[str] = set()
        self.blocked_until: dict[str, datetime] = {}

    def _get(self, which: str, params: dict) -> dict:
        until = self.blocked_until.get(which)
        if until and datetime.now(UTC) < until:
            raise RateLimited(until, f"Open-Meteo {which} rate-limited until {until:%H:%M} UTC")
        if self.api_key:
            params = {**params, "apikey": self.api_key}
        self.gate.wait()
        try:
            return self.http.get_json(self.hosts[which], params=params)
        except HttpError as exc:
            if exc.status == 429:
                now = datetime.now(UTC)
                if exc.retry_after is not None:
                    until = now + timedelta(seconds=min(exc.retry_after, 86400) + 60)
                elif "daily" in exc.body.lower():
                    until = (now + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
                else:
                    until = now + timedelta(minutes=30)
                self.blocked_until[which] = until
                raise RateLimited(until, f"Open-Meteo {which} limit hit: {exc.body[:120]}") from exc
            raise

    def _fetch(self, which: str, lat: float, lon: float, models: list[str], extra: dict, kind: str) -> ForecastSet:
        models = [m for m in models if m not in self.bad_models]
        if not models:
            raise RuntimeError(f"no usable {which} models")
        base = {
            "latitude": f"{lat:.4f}",
            "longitude": f"{lon:.4f}",
            "hourly": "temperature_2m",
            "timezone": "auto",
            "timeformat": "unixtime",
            "models": ",".join(models),
            **extra,
        }
        try:
            return parse_response(self._get(which, base), models, kind)
        except HttpError as exc:
            if exc.status != 400 or len(models) == 1:
                raise
        # A 400 on a multi-model request: find and drop the invalid model(s).
        good: list[str] = []
        for m in models:
            try:
                parse_response(self._get(which, {**base, "models": m, "forecast_days": 1, "past_days": 0}), [m], kind)
                good.append(m)
            except HttpError as exc:
                if exc.status == 400:
                    log.warning("Open-Meteo rejected model %s; disabling it", m)
                    self.bad_models.add(m)
                else:
                    raise
        if not good:
            raise RuntimeError("all requested models rejected")
        return parse_response(self._get(which, {**base, "models": ",".join(good)}), good, kind)

    def deterministic(self, lat: float, lon: float, models: list[str], past_days: int, forecast_days: int = 4) -> ForecastSet:
        return self._fetch("forecast", lat, lon, models, {"past_days": past_days, "forecast_days": forecast_days}, "det")

    def ensemble(self, lat: float, lon: float, models: list[str], forecast_days: int = 4) -> ForecastSet:
        return self._fetch("ensemble", lat, lon, models, {"forecast_days": forecast_days, "past_days": 1}, "ens")
