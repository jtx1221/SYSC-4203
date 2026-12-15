import json
from pathlib import Path

import pytest

from wxbot.rules import (
    Bucket,
    RuleError,
    bucket_index,
    parse_bucket,
    parse_event,
    taker_fee_per_share,
    tenths_to_unit,
    validate_partition,
)

FIX = Path(__file__).parent / "fixtures"


def events():
    return json.loads((FIX / "events.json").read_text(encoding="utf-8"))


# Every worked example printed in the market rules.
@pytest.mark.parametrize("tenths,expected", [(139, 14), (174, 17), (165, 17), (-17, -2), (-85, -8), (0, 0), (-5, 0), (5, 1), (-4, 0), (-6, -1)])
def test_celsius_rounding_matches_rule_examples(tenths, expected):
    assert tenths_to_unit(tenths, "C") == expected


@pytest.mark.parametrize("tenths,expected", [(183, 65), (178, 64), (190, 66), (-225, -8), (0, 32), (-178, 0), (-183, -1)])
def test_fahrenheit_rounding_matches_rule_examples(tenths, expected):
    # 18.3C=64.94F->65, 17.8C=64.04F->64, 19C=66.2F->66, -22.5C=-8.5F->-8 (half up)
    assert tenths_to_unit(tenths, "F") == expected


def test_fahrenheit_rounding_exhaustive_against_exact_fractions():
    from fractions import Fraction
    import math

    for t in range(-600, 600):
        f = Fraction(t, 10) * Fraction(9, 5) + 32
        assert tenths_to_unit(t, "F") == math.floor(f + Fraction(1, 2))
        c = Fraction(t, 10)
        assert tenths_to_unit(t, "C") == math.floor(c + Fraction(1, 2))


@pytest.mark.parametrize("label,lo,hi,unit", [
    ("2°C or below", None, 2, "C"),
    ("12°C or higher", 12, None, "C"),
    ("-3°C", -3, -3, "C"),
    ("64-65°F", 64, 65, "F"),
    ("−5°C or below", None, -5, "C"),
    ("-5--4°F", -5, -4, "F"),
    ("-1-0°F", -1, 0, "F"),
    ("55°F or below", None, 55, "F"),
])
def test_parse_bucket(label, lo, hi, unit):
    b, u = parse_bucket(label)
    assert (b.lo, b.hi, u) == (lo, hi, unit)


def test_parse_bucket_rejects_garbage():
    with pytest.raises(RuleError):
        parse_bucket("between 3 and 4 degrees")


def test_partition_checks():
    good = [Bucket(None, 2, "a"), Bucket(3, 3, "b"), Bucket(4, 5, "c"), Bucket(6, None, "d")]
    validate_partition(good)
    assert bucket_index(good, -40) == 0 and bucket_index(good, 3) == 1 and bucket_index(good, 5) == 2 and bucket_index(good, 99) == 3
    with pytest.raises(RuleError):
        validate_partition([Bucket(None, 2, "a"), Bucket(4, None, "b")])  # gap
    with pytest.raises(RuleError):
        validate_partition([Bucket(None, 2, "a"), Bucket(2, None, "b")])  # overlap
    with pytest.raises(RuleError):
        validate_partition([Bucket(1, 2, "a"), Bucket(3, None, "b")])  # no lower tail


def test_parse_real_fahrenheit_event():
    nyc = [e for e in events() if "NYC" in e["title"]][0]
    ev = parse_event(nyc)
    assert ev.kind == "high" and ev.unit == "F" and ev.station == "KLGA" and str(ev.day) == "2026-12-15"
    assert len(ev.markets) == 11
    assert ev.markets[0].bucket.lo is None and ev.markets[-1].bucket.hi is None
    m = ev.markets[5]
    assert m.fee_rate == 0.01 and m.fee_exponent == 1
    assert m.yes_token != m.no_token
    # tokens follow outcomes ["Yes","No"]
    raw = [x for x in nyc["markets"] if x["id"] == m.market_id][0]
    assert json.loads(raw["clobTokenIds"]) == [m.yes_token, m.no_token]


def test_parse_real_celsius_low_event():
    lon = [e for e in events() if e["title"].startswith("Lowest temperature in London")][0]
    ev = parse_event(lon)
    assert ev.kind == "low" and ev.unit == "C" and ev.station == "EGLC"
    seoul = [e for e in events() if "Seoul" in e["title"]][0]
    ev2 = parse_event(seoul)
    assert ev2.city == "Seoul (Incheon)" and ev2.station == "RKSI"


def test_non_metar_event_is_refused():
    hk = [e for e in events() if "Hong Kong" in e["title"]][0]
    with pytest.raises(RuleError):
        parse_event(hk)


def test_changed_rule_text_is_refused():
    nyc = [e for e in events() if "NYC" in e["title"]][0]
    nyc = json.loads(json.dumps(nyc))
    nyc["description"] = nyc["description"].replace("does not count", "counts")
    with pytest.raises(RuleError):
        parse_event(nyc)


def test_station_mismatch_is_refused():
    nyc = json.loads(json.dumps([e for e in events() if "NYC" in e["title"]][0]))
    nyc["resolutionSource"] = nyc["resolutionSource"].replace("KLGA", "KJFK")
    with pytest.raises(RuleError):
        parse_event(nyc)


def test_resolved_event_winner():
    ev = parse_event(json.loads((FIX / "closed_event.json").read_text(encoding="utf-8")))
    assert ev.winner_index() == 0
    assert ev.markets[0].yes_price_final == 1.0


def test_fee_formula_matches_sdk():
    # SDK: fee = (amount/price) * rate * (p(1-p))^exp ; per share = rate * (p(1-p))^exp
    assert taker_fee_per_share(0.5, 0.25, 2) == pytest.approx(0.015625)
    assert taker_fee_per_share(0.5, 0.01, 1) == pytest.approx(0.0025)
    assert taker_fee_per_share(0.9, 0.0, 1) == 0.0
