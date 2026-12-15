"""Polymarket daily-temperature market rules.

Everything that decides *what wins* lives here and is implemented with exact
integer arithmetic, mirroring the market descriptions:

* the qualifying value is the max (or min) temperature over routine METARs
  (lines not starting with ``SPECI``) whose time stamp falls on the station's
  local calendar date;
* each report contributes its ``Tsnnnsnnn`` remark (tenths of °C) or, if absent,
  the whole-degree body temperature;
* the value is rounded half-up to a whole °C, or converted with
  °F = °C × 9/5 + 32 and then rounded half-up to a whole °F.

An event is only tradable if its description still contains the rule phrases
this code implements. If Polymarket changes the wording, the bot refuses the
event instead of guessing.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date

# --------------------------------------------------------------------------
# Exact official rounding
# --------------------------------------------------------------------------


def tenths_to_unit(tenths: int, unit: str) -> int:
    """Official whole-degree value for a temperature given in tenths of °C.

    Celsius: round half up of t/10           -> floor((t + 5) / 10)
    Fahrenheit: round half up of 9t/50 + 32  -> floor((9t + 1625) / 50)
    Python's // is floor division, so this is exact for negatives too.
    """
    if not isinstance(tenths, int):
        raise TypeError("tenths must be an int")
    if unit == "C":
        return (tenths + 5) // 10
    if unit == "F":
        return (9 * tenths + 1625) // 50
    raise ValueError(f"unknown unit {unit!r}")


# --------------------------------------------------------------------------
# Buckets
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Bucket:
    lo: int | None  # inclusive; None = -infinity
    hi: int | None  # inclusive; None = +infinity
    label: str

    def contains(self, v: int) -> bool:
        return (self.lo is None or v >= self.lo) and (self.hi is None or v <= self.hi)


class RuleError(ValueError):
    """The event does not match rules this bot implements. Never trade it."""


_MINUS = str.maketrans({"−": "-", "–": "-", "—": "-", " ": " "})
_DEG = r"\s*°\s*([CF])"
_RE_BELOW = re.compile(rf"^(-?\d+){_DEG}\s+or\s+(?:below|lower)$", re.I)
_RE_ABOVE = re.compile(rf"^(-?\d+){_DEG}\s+or\s+(?:higher|above)$", re.I)
_RE_RANGE = re.compile(rf"^(-?\d+)\s*-\s*(-?\d+){_DEG}$", re.I)
_RE_SINGLE = re.compile(rf"^(-?\d+){_DEG}$", re.I)


def parse_bucket(label: str) -> tuple[Bucket, str]:
    s = " ".join(label.translate(_MINUS).split())
    if m := _RE_BELOW.match(s):
        return Bucket(None, int(m.group(1)), label), m.group(2).upper()
    if m := _RE_ABOVE.match(s):
        return Bucket(int(m.group(1)), None, label), m.group(2).upper()
    if m := _RE_RANGE.match(s):
        lo, hi = int(m.group(1)), int(m.group(2))
        if lo > hi:
            raise RuleError(f"inverted range {label!r}")
        return Bucket(lo, hi, label), m.group(3).upper()
    if m := _RE_SINGLE.match(s):
        v = int(m.group(1))
        return Bucket(v, v, label), m.group(2).upper()
    raise RuleError(f"unrecognised bucket label {label!r}")


def validate_partition(buckets: list[Bucket]) -> None:
    """Buckets must tile the integers exactly: (-inf, a], [a+1, b], ..., [z, +inf)."""
    if len(buckets) < 2:
        raise RuleError("need at least two buckets")
    if buckets[0].lo is not None or buckets[0].hi is None:
        raise RuleError("first bucket must be 'X or below'")
    if buckets[-1].hi is not None or buckets[-1].lo is None:
        raise RuleError("last bucket must be 'X or higher'")
    for prev, cur in zip(buckets, buckets[1:]):
        if prev.hi is None or cur.lo is None:
            raise RuleError("open-ended bucket in the middle")
        if cur.lo != prev.hi + 1:
            raise RuleError(f"gap/overlap between {prev.label!r} and {cur.label!r}")
        if cur.hi is not None and cur.hi < cur.lo:
            raise RuleError(f"bad bucket {cur.label!r}")


def bucket_index(buckets: list[Bucket], v: int) -> int:
    for i, b in enumerate(buckets):
        if b.contains(v):
            return i
    raise RuleError(f"value {v} not covered")  # impossible after validate_partition


# --------------------------------------------------------------------------
# Event specification
# --------------------------------------------------------------------------


@dataclass
class MarketSpec:
    market_id: str
    condition_id: str
    bucket: Bucket
    yes_token: str
    no_token: str
    tick: float
    min_size: float
    fee_rate: float
    fee_exponent: float
    accepting_orders: bool
    closed: bool
    yes_price_final: float | None  # set once resolved (1.0 / 0.0 / 0.5)
    question: str = ""


@dataclass
class EventSpec:
    event_id: str
    slug: str
    title: str
    city: str
    kind: str  # "high" | "low"
    unit: str  # "C" | "F"
    station: str  # ICAO
    day: date  # station-local observation date
    markets: list[MarketSpec] = field(default_factory=list)
    closed: bool = False

    @property
    def buckets(self) -> list[Bucket]:
        return [m.bucket for m in self.markets]

    def winner_index(self) -> int | None:
        """Index of the resolved winning bucket, if Polymarket has resolved all buckets."""
        if not self.markets or not all(m.closed and m.yes_price_final is not None for m in self.markets):
            return None
        winners = [i for i, m in enumerate(self.markets) if m.yes_price_final == 1.0]
        return winners[0] if len(winners) == 1 else None


_MONTHS = ("January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December")
_TITLE = re.compile(r"^(Highest|Lowest) temperature in (.+?) on ([A-Z][a-z]+ \d{1,2})\?$")
_SOURCE = re.compile(r"^https://aviationweather\.gov/api/data/metar\?ids=([A-Z0-9]{4})(?:&|$)")

# Phrases the description must contain for our rule implementation to apply.
_REQUIRED_PHRASES = (
    "routine (METAR) observation",
    "A report whose line begins with SPECI is a special observation and does not count.",
    "The hourly temperature remark is the group beginning with the letter T followed by exactly eight digits.",
    "If a routine observation does not carry the hourly temperature remark, the temperature group in the body of that observation governs",
    "rounded to the nearest whole degree, with a value ending in exactly half rounded up to the next higher whole degree",
    "An observation counts if its time stamp, converted to the station's local time (including any daylight-saving shift in effect), falls on the observation date.",
)


def _loads(v):
    if isinstance(v, str):
        return json.loads(v)
    return v


def _final_price(m: dict) -> float | None:
    if not m.get("closed"):
        return None
    prices = [float(x) for x in _loads(m.get("outcomePrices") or "[]")]
    outcomes = _loads(m.get("outcomes") or "[]")
    if len(prices) != 2 or outcomes != ["Yes", "No"]:
        return None
    yes = prices[0]
    if yes in (0.0, 0.5, 1.0) and abs(prices[0] + prices[1] - 1.0) < 1e-9:
        return yes
    return None  # closed but not (yet) cleanly resolved


def parse_event(e: dict) -> EventSpec:
    """Turn a Gamma event into an EventSpec, or raise RuleError."""
    title = (e.get("title") or "").strip()
    mt = _TITLE.match(title)
    if not mt:
        raise RuleError(f"title not recognised: {title!r}")
    kind = "high" if mt.group(1) == "Highest" else "low"
    city = mt.group(2)

    source = (e.get("resolutionSource") or "").strip()
    ms = _SOURCE.match(source)
    if not ms:
        raise RuleError(f"unsupported resolution source: {source[:80]!r}")
    station = ms.group(1)

    desc = e.get("description") or ""
    for phrase in _REQUIRED_PHRASES:
        if phrase not in desc:
            raise RuleError(f"rules text changed (missing: {phrase[:60]}...)")
    want = "highest temperature reported" if kind == "high" else "lowest temperature reported"
    if want not in desc:
        raise RuleError("description kind does not match title")
    if f"({station})" not in desc:
        raise RuleError("station in description does not match resolution source")
    if "range in whole degrees Fahrenheit" in desc:
        desc_unit = "F"
        if "°F = °C × 9/5 + 32" not in desc:
            raise RuleError("Fahrenheit conversion text changed")
    elif "range in whole degrees Celsius" in desc:
        desc_unit = "C"
    else:
        raise RuleError("unit not stated")

    try:
        day = date.fromisoformat(e.get("eventDate") or "")
    except ValueError as exc:
        raise RuleError(f"bad eventDate {e.get('eventDate')!r}") from exc
    month_day = f"{_MONTHS[day.month - 1]} {day.day}"
    if mt.group(3) != month_day:
        raise RuleError(f"title date {mt.group(3)!r} != eventDate {day}")

    markets: list[MarketSpec] = []
    for m in e.get("markets") or []:
        label = (m.get("groupItemTitle") or "").strip()
        bucket, unit = parse_bucket(label)
        if unit != desc_unit:
            raise RuleError(f"bucket unit {unit} != description unit {desc_unit}")
        outcomes = _loads(m.get("outcomes") or "[]")
        tokens = _loads(m.get("clobTokenIds") or "[]")
        if outcomes != ["Yes", "No"] or len(tokens) != 2:
            raise RuleError(f"unexpected outcomes/tokens for {label!r}")
        if m.get("resolutionSource") and m.get("resolutionSource") != source:
            raise RuleError("market resolution source differs from event")
        fee = m.get("feeSchedule") or {}
        fees_enabled = bool(m.get("feesEnabled"))
        fee_rate = float(fee.get("rate", 0.0)) if fees_enabled else 0.0
        fee_exp = float(fee.get("exponent", 1.0)) if fees_enabled else 1.0
        if fees_enabled and not fee:
            raise RuleError("fees enabled but no fee schedule published")
        markets.append(
            MarketSpec(
                market_id=str(m["id"]),
                condition_id=str(m.get("conditionId") or ""),
                bucket=bucket,
                yes_token=str(tokens[0]),
                no_token=str(tokens[1]),
                tick=float(m.get("orderPriceMinTickSize") or 0.01),
                min_size=float(m.get("orderMinSize") or 5),
                fee_rate=fee_rate,
                fee_exponent=fee_exp,
                accepting_orders=bool(m.get("acceptingOrders")),
                closed=bool(m.get("closed")),
                yes_price_final=_final_price(m),
                question=m.get("question") or "",
            )
        )
    markets.sort(key=lambda x: (-10**9 if x.bucket.lo is None else x.bucket.lo))
    validate_partition([m.bucket for m in markets])

    return EventSpec(
        event_id=str(e["id"]),
        slug=e.get("slug") or "",
        title=title,
        city=city,
        kind=kind,
        unit=desc_unit,
        station=station,
        day=day,
        markets=markets,
        closed=bool(e.get("closed")),
    )


def taker_fee_per_share(price: float, rate: float, exponent: float) -> float:
    """Polymarket platform fee per share for a taker fill at ``price``.

    fee = shares * rate * (p * (1 - p)) ** exponent
    (same formula as Polymarket's SDK: (amount/price) * rate * (p(1-p))^exp).
    """
    if rate <= 0:
        return 0.0
    return rate * (price * (1.0 - price)) ** exponent
