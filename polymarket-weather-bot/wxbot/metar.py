"""METAR observations from aviationweather.gov, read exactly the way the market rules read them."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from statistics import median

from .http import Http, RateGate

log = logging.getLogger(__name__)

METAR_URL = "https://aviationweather.gov/api/data/metar"
STATION_URL = "https://aviationweather.gov/api/data/stationinfo"

_ICAO = re.compile(r"^[A-Z][A-Z0-9]{3}$")
_TIME = re.compile(r"^(\d{2})(\d{2})(\d{2})Z$")
_TGROUP = re.compile(r"^T(\d{8})$")
_BODY_TEMP = re.compile(r"^(M)?(\d{2})/(?:M?\d{2}|/{2}|XX)?$")


@dataclass(frozen=True)
class Obs:
    station: str
    time: datetime  # UTC, from the report's DDHHMMZ stamp
    tenths: int | None  # temperature in tenths of °C (None = no temperature reported)
    has_tgroup: bool
    routine: bool  # False only for lines starting with SPECI
    corrected: bool
    raw: str
    body_tenths: int | None = None  # whole-degree body temperature x10, if present

    @property
    def inconsistent(self) -> bool:
        """T-group and body temperature disagree by more than 1 degree: a corrupted report."""
        return self.has_tgroup and self.body_tenths is not None and self.tenths is not None and abs(self.tenths - self.body_tenths) > 10


def _resolve_time(day: int, hour: int, minute: int, now: datetime) -> datetime | None:
    if not (1 <= day <= 31 and hour < 24 and minute < 60):
        return None
    y, m = now.year, now.month
    for _ in range(3):
        try:
            dt = datetime(y, m, day, hour, minute, tzinfo=UTC)
            if dt <= now + timedelta(hours=2):
                return dt
        except ValueError:
            pass
        m -= 1
        if m == 0:
            m, y = 12, y - 1
    return None


def parse_metar_line(line: str, now: datetime) -> Obs | None:
    """Parse one raw METAR/SPECI line. Returns None for unparseable lines."""
    text = line.strip()
    if not text:
        return None
    tokens = text.split()
    i = 1 if tokens[0] in ("METAR", "SPECI") else 0
    routine = not text.startswith("SPECI")
    if len(tokens) < i + 2 or not _ICAO.match(tokens[i]):
        return None
    station = tokens[i]
    mt = _TIME.match(tokens[i + 1])
    if not mt:
        return None
    t = _resolve_time(int(mt.group(1)), int(mt.group(2)), int(mt.group(3)), now)
    if t is None:
        return None
    rest = tokens[i + 2:]
    corrected = "COR" in rest[:2]
    if "RMK" in rest:
        k = rest.index("RMK")
        body, remarks = rest[:k], rest[k + 1:]
    else:
        body, remarks = rest, []

    tenths: int | None = None
    has_tgroup = False
    for tok in remarks:
        m = _TGROUP.match(tok)
        if m and m.group(1)[0] in "01":
            d = m.group(1)
            tenths = int(d[1:4]) * (-1 if d[0] == "1" else 1)
            has_tgroup = True
            break
    body_tenths: int | None = None
    for tok in body:
        m = _BODY_TEMP.match(tok)
        if m:
            body_tenths = int(m.group(2)) * (-1 if m.group(1) else 1) * 10
            break
    if tenths is None:
        tenths = body_tenths
    return Obs(station, t, tenths, has_tgroup, routine, corrected, text, body_tenths)


def parse_metar_text(text: str, now: datetime) -> list[Obs]:
    out = []
    for line in text.splitlines():
        ob = parse_metar_line(line, now)
        if ob is not None:
            out.append(ob)
    return out


def local_day_bounds(day: date, tz: tzinfo) -> tuple[datetime, datetime]:
    start = datetime(day.year, day.month, day.day, tzinfo=tz)
    nxt = day + timedelta(days=1)
    end = datetime(nxt.year, nxt.month, nxt.day, tzinfo=tz)
    return start.astimezone(UTC), end.astimezone(UTC)


@dataclass
class DayObs:
    readings: list[tuple[datetime, int]]  # (time, tenths) routine, deduplicated, sorted
    extreme: int | None  # max (high) or min (low) in tenths
    extreme_time: datetime | None
    conflict: bool  # two routine reports for one time stamp with different temperatures
    outlier: bool  # the extreme reading disagrees wildly with its neighbours
    last_time: datetime | None
    corrupt: bool = False  # a routine report whose T-group and body temperature disagree

    @property
    def suspect(self) -> bool:
        return self.conflict or self.outlier or self.corrupt


def day_observations(obs: list[Obs], day: date, tz: tzinfo, kind: str) -> DayObs:
    start, end = local_day_bounds(day, tz)
    by_time: dict[datetime, set[int]] = {}
    corrupt = False
    for ob in obs:
        if not ob.routine or ob.tenths is None:
            continue
        if start <= ob.time < end:
            by_time.setdefault(ob.time, set()).add(ob.tenths)
            corrupt = corrupt or ob.inconsistent
    conflict = any(len(v) > 1 for v in by_time.values())
    readings: list[tuple[datetime, int]] = []
    for t in sorted(by_time):
        vals = by_time[t]
        # On conflicting duplicates use the value that is worse for certainty
        # (the event is flagged and lock-in trades are disabled anyway).
        readings.append((t, max(vals) if kind == "high" else min(vals)))
    if not readings:
        return DayObs([], None, None, conflict, False, None, corrupt)
    pick = max if kind == "high" else min
    ext_time, ext = pick(readings, key=lambda r: r[1])
    neighbours = [v for (t, v) in readings if t != ext_time and abs((t - ext_time).total_seconds()) <= 3 * 3600]
    outlier = len(neighbours) >= 2 and abs(ext - median(neighbours)) > 50  # > 5 °C jump
    return DayObs(readings, ext, ext_time, conflict, outlier, readings[-1][0], corrupt)


MAX_ROWS = 400  # the API silently truncates every response at 400 lines


class MetarClient:
    def __init__(self, http: Http):
        self.http = http
        self.gate = RateGate(0.7)  # aviationweather.gov asks for <= 100 requests/min

    def _window(self, ids: list[str], end: datetime, hours: int, now: datetime) -> list[Obs]:
        self.gate.wait()
        text = self.http.get_text(METAR_URL, params={
            "ids": ",".join(ids), "format": "raw", "hours": hours, "date": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
        lines = [ln for ln in text.splitlines() if ln.strip()]
        if len(lines) >= MAX_ROWS:
            # Truncated: split by station first, then by time, until every piece is complete.
            if len(ids) > 1:
                half = len(ids) // 2
                return self._window(ids[:half], end, hours, now) + self._window(ids[half:], end, hours, now)
            if hours > 1:
                h1 = hours // 2
                return self._window(ids, end, h1, now) + self._window(ids, end - timedelta(hours=h1), hours - h1, now)
            log.warning("METAR window still truncated for %s at %s", ids, end)
        return [ob for ob in (parse_metar_line(ln, now) for ln in lines) if ob is not None]

    def fetch(self, stations: list[str], hours: int, now: datetime | None = None) -> dict[str, list[Obs]]:
        """All reports in the last ``hours`` for each station, complete despite the 400-row cap."""
        now = now or datetime.now(UTC)
        end = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
        stations = sorted(set(stations))
        out: dict[str, list[Obs]] = {s: [] for s in stations}
        span = min(hours, 48)
        per_batch = max(1, int(MAX_ROWS * 0.9 // (3 * span)))  # ~3 reports/hour/station; truncation splits anyway
        seen: set[str] = set()
        for k in range(0, len(stations), per_batch):
            chunk = stations[k:k + per_batch]
            done = 0
            while done < hours:
                h = min(span, hours - done)
                for ob in self._window(chunk, end - timedelta(hours=done), h, now):
                    if ob.station in out and ob.raw not in seen:
                        seen.add(ob.raw)
                        out[ob.station].append(ob)
                done += h
        for s in out:
            out[s].sort(key=lambda o: o.time)
        return out

    def station_info(self, stations: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        stations = sorted(set(stations))
        for k in range(0, len(stations), 20):
            chunk = stations[k:k + 20]
            self.gate.wait()
            data = self.http.get_json(STATION_URL, params={"ids": ",".join(chunk), "format": "json"})
            for row in data or []:
                icao = row.get("icaoId")
                if icao and row.get("lat") is not None and row.get("lon") is not None:
                    out[icao] = {
                        "lat": float(row["lat"]),
                        "lon": float(row["lon"]),
                        "elev": float(row.get("elev") or 0.0),
                        "name": row.get("site") or icao,
                    }
        return out
