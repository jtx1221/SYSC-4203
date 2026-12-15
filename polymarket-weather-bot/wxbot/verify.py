"""Replay resolved markets through our rule engine and compare with Polymarket's official result.

This is the end-to-end check that parsing, local-day handling, SPECI exclusion,
T-group precision and rounding all match how markets actually resolve.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from .http import Http
from .metar import MetarClient, day_observations
from .polymarket import Polymarket
from .rules import RuleError, bucket_index, parse_event, tenths_to_unit

TZ_URL = "https://api.open-meteo.com/v1/forecast"


@dataclass
class VerifyResult:
    checked: int
    matched: int
    mismatches: list[str]
    skipped: dict[str, int]
    flagged: list[str]  # days our data checks flag as suspect: the bot never trades these


def _timezone(http: Http, lat: float, lon: float) -> str:
    d = http.get_json(TZ_URL, params={"latitude": f"{lat:.4f}", "longitude": f"{lon:.4f}", "hourly": "temperature_2m",
                                      "forecast_days": 1, "timezone": "auto"})
    return d["timezone"]


def verify(days: int = 10, verbose: bool = True) -> VerifyResult:
    http = Http()
    pm = Polymarket(http)
    metar = MetarClient(http)
    now = datetime.now(UTC)
    raw = pm.list_events(closed=True, end_date_min=now - timedelta(days=days + 1))
    specs = []
    skipped: dict[str, int] = {}
    for e in raw:
        try:
            ev = parse_event(e)
        except (RuleError, KeyError, TypeError, ValueError):
            skipped["rules not METAR-based / unparsable"] = skipped.get("rules not METAR-based / unparsable", 0) + 1
            continue
        if ev.winner_index() is None:
            skipped["not cleanly resolved"] = skipped.get("not cleanly resolved", 0) + 1
            continue
        if (now.date() - ev.day).days > 13:
            skipped["older than METAR archive"] = skipped.get("older than METAR archive", 0) + 1
            continue
        specs.append(ev)
    stations = sorted({ev.station for ev in specs})
    info = metar.station_info(stations)
    tzs: dict[str, ZoneInfo] = {}
    for s in stations:
        if s in info:
            tzs[s] = ZoneInfo(_timezone(http, info[s]["lat"], info[s]["lon"]))
    obs = metar.fetch(stations, hours=24 * 15, now=now)
    checked = matched = 0
    mismatches: list[str] = []
    flagged: list[str] = []
    for ev in sorted(specs, key=lambda x: (x.day, x.title)):
        tz = tzs.get(ev.station)
        if tz is None:
            skipped["no station metadata"] = skipped.get("no station metadata", 0) + 1
            continue
        dob = day_observations(obs.get(ev.station, []), ev.day, tz, ev.kind)
        if dob.extreme is None:
            skipped["no observations"] = skipped.get("no observations", 0) + 1
            continue
        value = tenths_to_unit(dob.extreme, ev.unit)
        ours = bucket_index(ev.buckets, value)
        official = ev.winner_index()
        if dob.suspect:
            why = ", ".join(k for k, v in (("conflict", dob.conflict), ("outlier", dob.outlier), ("corrupt report", dob.corrupt)) if v)
            flagged.append(f"{ev.title} [{ev.station}] flagged ({why}); ours={ev.buckets[ours].label} official={ev.buckets[official].label}")
            continue
        checked += 1
        if ours == official:
            matched += 1
        else:
            msg = (f"{ev.title} [{ev.station}] ours={ev.buckets[ours].label} (max/min {dob.extreme / 10:.1f}C -> {value}{ev.unit}, "
                   f"{len(dob.readings)} reports{', CONFLICT' if dob.conflict else ''}) official={ev.buckets[official].label}")
            mismatches.append(msg)
        if verbose and checked % 50 == 0:
            print(f"  ...{checked} checked")
    return VerifyResult(checked, matched, mismatches, skipped, flagged)
